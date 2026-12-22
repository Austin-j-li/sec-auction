"""Read-only data layer for the native ledger JSON review cockpit.

Nothing here writes a file. Ledgers are read as UTF-8 JSON, filings are parsed in
memory, and validation + derivation run in-process via ``ledger.validate`` and
``ledger.derive``. Of ``ref/``, the cockpit reads only the identifying columns of
``seed.csv`` (deals.py).

The quote locator reproduces both filing renderings that ``ledger.validate`` accepts
(``soup.get_text(" ")`` and ``soup.get_text("")``, each normalized with
``ledger.spec.normalize_contiguous``) and maps every character of a match back to a
position in the displayed filing blocks, so a quote the validator accepts can be
highlighted.
"""

from __future__ import annotations

import bisect
from collections import OrderedDict
import csv
import hashlib
import json
import re
import sys
import threading
from array import array
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from cockpit import query_rows
from bs4 import BeautifulSoup, CData, NavigableString, Tag  # noqa: E402
import compare_alex  # noqa: E402
from ledger import derive, spec, validate  # noqa: E402

REPO_ROOT = TOOLS_DIR.parents[1]
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")

# Elements that start a new display block. Text directly inside any other
# element (font, span, b, a, ...) flows inline with its neighbours.
BLOCK_TAGS = frozenset(
    "address article aside blockquote body caption center dd div dl dt figcaption figure footer "
    "form h1 h2 h3 h4 h5 h6 header html li main nav ol p pre section table tbody td tfoot th thead "
    "title tr ul".split()
)
HEADING_TAGS = frozenset("h1 h2 h3 h4 h5 h6".split())
CELL_TAGS = frozenset(("td", "th"))
TEXT_TYPES = (NavigableString, CData)  # exactly the types Tag.get_text() yields
TOKEN_RE = re.compile(r"\S+")
INVISIBLE_RE = re.compile(r"[\s\u200b\u200c\u200d\u2060\ufeff]+")
LABEL_RE = re.compile(r"[\u2022\u25cf\u00b7\u25aa\u25a0\u25e6\u2219\u2023\u2043\u2013\u2014*-]|[QA]:")
GLUE_NEXT = frozenset(("$", "(", "($"))
GLUE_PREVIOUS = frozenset((")", "%", ")%"))
TOC_LINK_RE = re.compile(r"(?:back\s+to\s+)?table\s+of\s+contents", re.I)
BOLD_STYLE_RE = re.compile(r"font-weight:\s*(bold|[6-9]00)", re.I)
ROW_TEXT_LIMIT = 3000
PAGE_LABEL_RE = re.compile(
    r"(?:(?:Ex\.?|Annex)\s+)?(?:[A-Z]{1,2}\s?-\s?)?(?:\d{1,4}|[ivxlc]{1,7})(?:\s?-\s?[A-Z])?", re.I
)
ROMAN_IN_PARENS_RE = re.compile(r"\(\s*([ivxlc]{1,7})\s*\)", re.I)
BACKGROUND_RE = re.compile(
    r"^background\s+(?:of|to)\s+the\s+(?:proposed\s+)?(?:merger|mergers|offer|transaction|transactions|acquisition)\b",
    re.I,
)
PAGES_RELIABLE_SHARE = 0.9
MIN_MAIN_RUN = 10


class DealNotFound(LookupError):
    """Unknown or invalid deal slug."""


class DealUnavailable(LookupError):
    """A known deal whose ledger JSON or filing cannot be read right now."""


def visible(text: str) -> str:
    """Return text without whitespace and zero-width characters."""
    return INVISIBLE_RE.sub("", text)


def page_label(text: str) -> str | None:
    """Return the printed page label a short line spells, or None."""
    text = text.strip()
    if len(text) > 16:
        return None
    core = INVISIBLE_RE.sub(" ", text).strip(" -\u2013\u2014")
    roman = ROMAN_IN_PARENS_RE.fullmatch(core)
    if roman:
        core = roman.group(1)
    if core and PAGE_LABEL_RE.fullmatch(core):
        return re.sub(r"\s+", "", core)
    return None


# Filing parsing


def _style_flags(tag: Tag) -> tuple[bool, bool]:
    style = re.sub(r"\s+", "", str(tag.get("style") or "")).lower()
    before = "page-break-before:always" in style or "break-before:page" in style
    after = "page-break-after:always" in style or "break-after:page" in style
    return before, after


def _after_subtree(tag: Tag) -> Any:
    last: Any = tag
    while isinstance(last, Tag) and last.contents:
        last = last.contents[-1]
    return last.next_element


class _Block:
    __slots__ = ("kind", "parts", "length", "segment", "bold")

    def __init__(self, kind: str, segment: int) -> None:
        self.kind = kind
        self.parts: list[str] = []
        self.length = 0
        self.segment = segment
        self.bold = True

    def append(self, text: str) -> int:
        offset = self.length
        self.parts.append(text)
        self.length += len(text)
        return offset

    @property
    def text(self) -> str:
        return "".join(self.parts)


class _Rendering:
    """One validator rendering, built token by token with a map to blocks."""

    __slots__ = ("parts", "length", "pending", "starts", "blocks", "offsets")

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.pending = False
        self.starts: list[int] = []
        self.blocks: list[int] = []
        self.offsets: list[int] = []

    def token(self, token: str, block: int, offset: int) -> None:
        if self.pending and self.length:
            self.parts.append(" ")
            self.length += 1
        self.pending = False
        self.starts.append(self.length)
        self.blocks.append(block)
        self.offsets.append(offset)
        self.parts.append(token)
        self.length += len(token)

    def finish(self) -> tuple[str, array, array, array]:
        text = "".join(self.parts)
        self.parts = []
        return text, array("i", self.starts), array("i", self.blocks), array("i", self.offsets)


def _is_label_block(block: _Block) -> bool:
    return block.kind != "row" and block.length <= 12 and bool(LABEL_RE.fullmatch(visible(block.text)))


def is_toc_link(text: str) -> bool:
    """True for the 'Table of Contents' back-link EDGAR repeats on every page."""
    return bool(TOC_LINK_RE.fullmatch(INVISIBLE_RE.sub(" ", text).strip()))


def _promotable(text: str) -> bool:
    """A short bold paragraph reads as a heading, but not a lone label or TOC link."""
    return 3 < len(visible(text)) and len(text) <= 150 and not is_toc_link(text)


class Filing:
    """Display blocks, printed pages and the two validator renderings of one filing."""

    def __init__(self, raw: bytes) -> None:
        self.sha256 = hashlib.sha256(raw).hexdigest()
        soup = BeautifulSoup(raw, "html.parser")
        for element in soup(["script", "style", "noscript"]):
            element.decompose()
        self._row_ok: dict[int, bool] = {}
        self._build(soup)
        self._detect_pages()
        self.background_block = self._find_background()
        if self.background_block is not None:
            segment = self.blocks_raw[self.background_block].segment
            if not self._main_run[0] <= segment <= self._main_run[1]:
                self.pages_reliable = False

    def _context(self, node: Any) -> tuple[Any, str, Any, Any, bool]:
        inner = None
        cell = None
        bold = False
        heading = False
        for parent in node.parents:
            name = parent.name
            if name in ("b", "strong"):
                bold = True
            elif inner is None and parent.get("style") and BOLD_STYLE_RE.search(str(parent.get("style"))):
                bold = True
            if name in HEADING_TAGS and inner is None:
                heading = True
            if name in CELL_TAGS and cell is None:
                cell = parent
            if name == "tr":
                if self._row_is_data(parent):
                    return id(parent), "row", id(cell), id(inner), bold
                cell = None
            if name in BLOCK_TAGS and inner is None:
                inner = parent
                if parent.get("style") and BOLD_STYLE_RE.search(str(parent.get("style"))):
                    bold = True
        if inner is None:
            return None, "p", None, None, bold
        return id(inner), ("h" if heading else "p"), None, id(inner), bold

    def _row_is_data(self, tr: Tag) -> bool:
        key = id(tr)
        ok = self._row_ok.get(key)
        if ok is None:
            ok = len(tr.get_text()) <= ROW_TEXT_LIMIT
            self._row_ok[key] = ok
        return ok

    def _build(self, soup: BeautifulSoup) -> None:
        break_before: set[int] = set()
        break_after: set[int] = set()
        for tag in soup.find_all(style=True):
            before, after = _style_flags(tag)
            if before:
                break_before.add(id(tag))
            if after:
                marker = _after_subtree(tag)
                if marker is not None:
                    break_after.add(id(marker))
        if not break_before and not break_after:
            break_before = {id(tag) for tag in soup.find_all("hr")}
        breaks = break_before | break_after

        blocks: list[_Block] = []
        spaced = _Rendering()  # soup.get_text(" ")
        joined = _Rendering()  # soup.get_text("")
        segment = 0
        current: _Block | None = None
        current_key: Any = object()
        current_cell: Any = None
        cell_text = ""
        current_inner: Any = None
        display_pending = False
        first_string = True

        for node in soup.descendants:
            if id(node) in breaks:
                segment += 1
                current = None
                current_key = object()
            if isinstance(node, Tag):
                if node.name == "br":
                    display_pending = True
                continue
            if type(node) not in TEXT_TYPES:
                continue
            text = spec.strip_invisible(str(node))
            if not first_string:
                spaced.pending = True
            first_string = False
            tokens = list(TOKEN_RE.finditer(text))
            if not tokens:
                if text:
                    joined.pending = True
                    display_pending = True
                continue
            if tokens[0].start() > 0:
                joined.pending = True
                display_pending = True
            key, kind, cell, inner, bold = self._context(node)
            shown = visible(text)
            if current is None or key != current_key or key is None:
                if current is not None and _is_label_block(current) and kind != "row":
                    separator = " " if shown else ""
                else:
                    current = _Block(kind, segment)
                    blocks.append(current)
                    separator = ""
                    current_cell = None
                    cell_text = ""
                current_key = key
                if kind == "row" and shown:
                    current_cell = cell
            elif kind == "row" and cell != current_cell:
                if not shown:
                    separator = ""
                elif not visible(current.text):
                    separator = ""
                elif cell_text in GLUE_NEXT or shown in GLUE_PREVIOUS:
                    separator = ""
                elif LABEL_RE.fullmatch(cell_text):
                    separator = " "
                else:
                    separator = " | "
                if shown:
                    current_cell = cell
                    cell_text = ""
            elif display_pending or inner != current_inner:
                separator = " "
            else:
                separator = ""
            current_inner = inner
            if kind == "row" and cell == current_cell:
                cell_text += shown
            if separator and current.length:
                current.append(separator)
            index = len(blocks) - 1
            previous_end = None
            for match in tokens:
                if previous_end is not None:
                    current.append(" ")
                    joined.pending = True
                    spaced.pending = True
                word = match.group()
                offset = current.append(word)
                norm_word = spec.fold_punctuation(word)
                spaced.token(norm_word, index, offset)
                joined.token(norm_word, index, offset)
                previous_end = match.end()
            if shown:
                current.bold = current.bold and bold
            display_pending = False
            if previous_end is not None and previous_end < len(text):
                joined.pending = True
                display_pending = True

        self.blocks_raw = blocks
        self.texts = [block.text for block in blocks]
        self.kinds = []
        for block, text in zip(blocks, self.texts):
            block.parts = []
            kind = block.kind
            if kind == "h" and is_toc_link(text):
                kind = "p"
            elif kind == "p" and block.bold and _promotable(text):
                kind = "h"
            self.kinds.append(kind)
        self.renderings: dict[str, tuple[str, array, array, array]] = {
            sep: rendering.finish() for sep, rendering in ((" ", spaced), ("", joined))
        }

    def _detect_pages(self) -> None:
        by_segment: dict[int, list[int]] = {}
        for index, block in enumerate(self.blocks_raw):
            by_segment.setdefault(block.segment, []).append(index)
        labels: dict[int, str] = {}
        for segment, indexes in by_segment.items():
            for index in indexes[::-1][:3]:
                label = page_label(self.texts[index])
                if label is not None:
                    labels[segment] = label
                    break
        self.page_of_block: list[str | None] = [labels.get(block.segment) for block in self.blocks_raw]
        self.pages: list[dict[str, Any]] = [
            {"page": labels[segment], "block": by_segment[segment][0]}
            for segment in sorted(by_segment)
            if segment in labels
        ]

        ordered = sorted(by_segment)
        best = (0, -1, -1)
        run_start = None
        previous: int | None = None
        for position, segment in enumerate(ordered):
            label = labels.get(segment, "")
            number = int(label) if label.isdigit() else None
            continues = number is not None and previous is not None and number == previous + 1
            if not (continues and run_start is not None):
                run_start = position if number is not None else None
            previous = number
            if run_start is not None and position - run_start + 1 > best[0]:
                best = (position - run_start + 1, ordered[run_start], segment)
        numbers = [int(labels[s]) for s in ordered if labels.get(s, "").isdigit()]
        steps = list(zip(numbers, numbers[1:]))
        unit_steps = sum(1 for a, b in steps if b == a + 1)
        self._main_run = (best[1], best[2])
        self.pages_reliable = bool(
            best[0] >= MIN_MAIN_RUN and steps and unit_steps >= PAGES_RELIABLE_SHARE * len(steps)
        )

    def _find_background(self) -> int | None:
        candidates = [
            index
            for index, (kind, text) in enumerate(zip(self.kinds, self.texts))
            if kind != "row" and len(text) <= 120 and BACKGROUND_RE.match(text.strip())
        ]
        if not candidates:
            return None

        def narrative(index: int) -> int:
            total = 0
            for following in range(index + 1, min(index + 400, len(self.texts))):
                if self.kinds[following] == "h" and total > 2000:
                    break
                total += len(self.texts[following])
            return total

        headings = [index for index in candidates if self.kinds[index] == "h"] or candidates
        return max(headings, key=lambda index: (narrative(index), -index))

    def blocks_payload(self) -> list[dict[str, Any]]:
        """The /api/filing blocks: kind, displayed text and printed page."""
        return [
            {"kind": kind, "text": text, "page": page}
            for kind, text, page in zip(self.kinds, self.texts, self.page_of_block)
        ]

    def _position(self, sep: str, char: int) -> tuple[int, int]:
        _, starts, blocks, offsets = self.renderings[sep]
        token = bisect.bisect_right(starts, char) - 1
        return blocks[token], offsets[token] + (char - starts[token])

    def _pages_between(self, start_block: int, end_block: int) -> list[str]:
        pages: list[str] = []
        for index in range(start_block, end_block + 1):
            page = self.page_of_block[index]
            if page is not None and page not in pages:
                pages.append(page)
        return pages

    def locate(self, passage: str, cited_page: str | None) -> dict[str, Any]:
        """Locate a normalized passage exactly as ledger.validate tests it."""
        result: dict[str, Any] = {
            "text": passage,
            "cited_page": cited_page,
            "located": False,
            "rendering": None,
            "start": None,
            "end": None,
            "found_page": None,
            "occurrences": 0,
        }
        if not passage:
            return result
        cited = cited_pages(cited_page)
        for sep in (" ", ""):
            text = self.renderings[sep][0]
            hits: list[int] = []
            at = text.find(passage)
            while at >= 0:
                hits.append(at)
                at = text.find(passage, at + 1)
            if not hits:
                continue
            chosen = None
            for hit in hits:
                start = self._position(sep, hit)
                end_block, end_offset = self._position(sep, hit + len(passage) - 1)
                pages = self._pages_between(start[0], end_block)
                candidate = (start, (end_block, end_offset + 1), pages)
                if chosen is None:
                    chosen = candidate
                if cited and cited.intersection(pages):
                    chosen = candidate
                    break
            assert chosen is not None
            (start_block, start_offset), (end_block, end_offset), pages = chosen
            result.update(
                located=True,
                rendering=sep,
                start={"block": start_block, "offset": start_offset},
                end={"block": end_block, "offset": end_offset},
                found_page=("–".join((pages[0], pages[-1])) if len(pages) > 1 else (pages[0] if pages else None)),
                occurrences=len(hits),
                _pages=pages,
            )
            return result
        return result


def cited_pages(value: str | None) -> set[str]:
    """Expand a cited page reference such as ``24``, ``30-31`` or ``30, 32``."""
    pages: set[str] = set()
    if not value:
        return pages
    for part in re.split(r"\s*,\s*", value):
        bounds = [piece.strip() for piece in re.split(r"\s*[-–—]\s*", part) if piece.strip()]
        if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
            low, high = int(bounds[0]), int(bounds[1])
            if high < low and len(bounds[1]) < len(bounds[0]):
                high = int(bounds[0][: len(bounds[0]) - len(bounds[1])] + bounds[1])
            if 0 <= high - low <= 50:
                pages.update(str(page) for page in range(low, high + 1))
                continue
        if bounds:
            pages.add(re.sub(r"\s+", "", part))
            pages.update(bounds)
    return pages


def page_hint(quote: dict[str, Any] | None, filing: Filing) -> str | None:
    """A cockpit hint when a located quote sits on a page other than the one cited."""
    if not quote or not quote.get("located") or not filing.pages_reliable:
        return None
    cited = cited_pages(quote.get("cited_page"))
    found = quote.get("_pages") or []
    if not cited or not found or cited.intersection(found):
        return None
    return f"page hint: quote found on p. {quote['found_page']}, cited p. {quote['cited_page']}"


# ---------------------------------------------------------------------------
# Repository access with caches


def _reason(exc: BaseException) -> str:
    """A short, path-free description of why a file could not be read."""
    if isinstance(exc, OSError):
        return f"{type(exc).__name__}: {exc.strerror or 'cannot read file'}"
    message = str(exc)
    for text in (str(REPO_ROOT), str(Path.home())):
        message = message.replace(text, ".")
    return f"{type(exc).__name__}: {message}"[:200]


READ_ERRORS = (OSError, KeyError, ValueError, EOFError)

MAX_CACHED_FILINGS = 24
MAX_CACHED_PAYLOADS = 32
MAX_CACHED_OVERVIEW = 1024


def _lru_get(cache: OrderedDict, key: Any) -> Any:
    value = cache.get(key)
    if value is not None:
        cache.move_to_end(key)
    return value


def _lru_put(cache: OrderedDict, key: Any, value: Any, limit: int) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)


def is_blocked(check: dict[str, Any]) -> bool:
    return bool(check.get("errors") or check.get("block_flags") or check.get("derive_error")
                or check.get("quotes_verified") is not True)


def _counts(doc, derived):
    events = doc.get("events") if isinstance(doc.get("events"), list) else []
    deal = doc.get("deal") if isinstance(doc.get("deal"), dict) else {}
    return {
        "target": deal.get("target_name"),
        "rows": len(events), "parties": len(doc.get("parties") or []), "questions": len(doc.get("questions") or []),
        "rounds": len(derived["rounds"]) if not derived["error"] else sum(
            1 for ev in events if isinstance(ev, dict) and ev.get("event_type") == "round_opened"
        ),
    }


def _listing(slug, name, entry):
    return {
        "slug": slug, "target": slug, "name": name, "filing": entry.get("file", ""),
        "form_type": entry.get("form_type", ""), "date_filed": entry.get("date_filed", ""),
    }


def _unreadable(slug, exc, *, workspace=False):
    check = {"status": "unreadable", "errors": 0, "warnings": 0, "block_flags": 0, "high_flags": 0}
    if workspace:
        check.update(schema_version=None, derive_version=None, source=None)
    return {
        "rows": 0, "parties": 0, "rounds": 0, "questions": 0, "quotes_located": 0, "quotes_total": 0,
        "check": check, "blocked": True,
        "error": str(exc) if isinstance(exc, DealUnavailable) else f"{slug}: {_reason(exc)}",
    }


def _read_json_doc(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("ledger JSON root must be an object")
    return doc


class Cockpit:
    """Deals under one repository root. Source checks are keyed on the actual bytes."""

    def __init__(self, repo_root: Path = REPO_ROOT) -> None:
        self.repo_root = Path(repo_root)
        self.extraction_dir = self.repo_root / "extraction"
        self.filing_dir = self.repo_root / "raw_filing"
        self._lock = threading.Lock()
        self._path_locks: dict[str, threading.Lock] = {}
        self._filings: OrderedDict[Path, Filing] = OrderedDict()
        self._payloads: OrderedDict[str, tuple[tuple[Any, ...], dict[str, Any]]] = OrderedDict()
        self._overview_stats: OrderedDict[tuple, tuple[dict, str | None]] = OrderedDict()
        from cockpit.workspace import Workspace

        self.workspace = Workspace(self)
        from cockpit.trace import Trace

        self.trace = Trace(self.workspace)
        from cockpit.runs import Runs

        self.runs = Runs(self.workspace)
        from cockpit.deals import Deals

        self.deals = Deals(self.workspace)
        from cockpit.instructions import Instructions

        self.instructions = Instructions(self.workspace)

    def _path_lock(self, key: str) -> threading.Lock:
        with self._lock:
            return self._path_locks.setdefault(key, threading.Lock())

    # -- inputs -----------------------------------------------------------

    def manifest(self, added=None) -> dict[str, dict[str, str]]:
        path = self.filing_dir / "MANIFEST.csv"
        entries: dict[str, dict[str, str]] = {}
        if path.is_file():
            with path.open(newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    deal = (row.get("deal") or "").strip()
                    name = (row.get("file") or "").strip()
                    if not SLUG_RE.fullmatch(deal) or not name or "/" in name or "\\" in name or name.startswith("."):
                        continue
                    if (self.filing_dir / name).is_file():
                        entries[deal] = row
        if self.workspace.available:
            for row in (self.deals.added() if added is None else added):
                fpath = self.deals.filing_path(row)
                if row["slug"] not in entries and fpath.is_file():
                    entries[row["slug"]] = {
                        **{
                            key: str(row[key])
                            for key in ("file", "form_type", "date_filed", "source_url", "document", "fetched_utc", "bytes", "sha256")
                        },
                        "deal": row["slug"],
                        "path": str(fpath),
                    }
        return entries

    def catalog_deals(self) -> dict[str, dict[str, Any]]:
        """The deals catalog.json lists; none without a readable catalog."""
        from cockpit.workspace import WorkspaceError

        if not self.workspace.available:
            return {}
        try:
            deals = self.workspace.catalog()["deals"]
        except WorkspaceError:
            return {}
        return {slug: item for slug, item in deals.items() if SLUG_RE.fullmatch(slug) and isinstance(item, dict)}

    def catalog_ledger(self, item: dict[str, Any]) -> Path | None:
        """A catalog deal's starting base JSON path, if present."""
        from cockpit.workspace import WorkspaceError

        base = next(
            (v for v in item.get("versions") or [] if isinstance(v, dict) and v.get("id") == item.get("default_base")),
            None,
        )
        try:
            return self.workspace._path(base.get("path")) if base else None
        except WorkspaceError:
            return None

    def resolve(
        self, slug: str, manifest: dict[str, dict[str, str]] | None = None
    ) -> tuple[Path | None, Path, dict[str, str]]:
        """Return (ledger_json, filing, manifest row) for a valid slug, else DealNotFound."""
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            raise DealNotFound(f"unknown deal {slug!r}")
        if manifest is None:
            manifest = self.manifest()
        ledger_path = self.extraction_dir / f"{slug}.json"
        entry = manifest.get(slug)
        if entry and entry.get("path"):
            return None, Path(entry["path"]), entry
        item = self.catalog_deals().get(slug)
        if entry is not None and item is not None:
            return self.catalog_ledger(item) or ledger_path, self.filing_dir / entry["file"], entry
        if entry is not None and not ledger_path.is_file() and self.workspace.available and self.deals.added(slug):
            return None, self.filing_dir / entry["file"], entry  # its filing was exported before its ledger
        if entry is None or not ledger_path.is_file():
            raise DealNotFound(f"unknown deal {slug!r}")
        return ledger_path, self.filing_dir / entry["file"], entry

    def filing(self, path: Path) -> Filing:
        with self._path_lock(str(path)):
            raw = path.read_bytes()
            with self._lock:
                cached = _lru_get(self._filings, path)
            if cached and cached.sha256 == hashlib.sha256(raw).hexdigest():
                return cached
            filing = Filing(raw)
            with self._lock:
                _lru_put(self._filings, path, filing, MAX_CACHED_FILINGS)
            return filing

    @staticmethod
    def _file_sha256(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def deal(self, slug: str, manifest: dict[str, dict[str, str]] | None = None, version: str = "working") -> dict[str, Any]:
        """The /api/deal payload (without the reader). DealUnavailable if an input cannot be read."""
        if self.workspace.available:
            return self.workspace.deal(slug, version)

        ledger_path, filing_path, entry = self.resolve(slug, manifest)
        try:
            filing = self.filing(filing_path)
        except READ_ERRORS as exc:
            raise DealUnavailable(f"{slug}: the filing could not be read ({_reason(exc)})") from exc
        if ledger_path is None:
            raise DealUnavailable(f"{slug}: ledger JSON path is unavailable")
        try:
            doc = _read_json_doc(ledger_path)
            key = (self._file_sha256(ledger_path), filing.sha256, entry.get("sha256"), entry.get("date_filed"),
                   spec.SCHEMA_VERSION, derive.DERIVE_VERSION)
        except READ_ERRORS as exc:
            raise DealUnavailable(f"{slug}: the ledger JSON could not be read ({_reason(exc)})") from exc
        with self._lock:
            cached = _lru_get(self._payloads, slug)
        if cached and cached[0] == key:
            return cached[1]
        from cockpit.workspace import schema_choices

        payload = build_deal_payload(slug, entry, doc, filing, filing_path, self.repo_root)
        payload["choices"] = schema_choices()
        with self._lock:
            _lru_put(self._payloads, slug, (key, payload), MAX_CACHED_PAYLOADS)
        return payload

    def filing_payload(self, slug: str) -> dict[str, Any]:
        """The /api/filing payload: display blocks and page starts."""
        _, filing_path, _ = self.resolve(slug)
        try:
            filing = self.filing(filing_path)
        except READ_ERRORS as exc:
            raise DealUnavailable(f"{slug}: the filing could not be read ({_reason(exc)})") from exc
        return {"blocks": filing.blocks_payload(), "pages": filing.pages}

    def _overview(self, slug, item, entry, row, last_rebase):
        """Cache the counts and review evidence from the same analysis, never the approval."""
        from cockpit import trace

        base = self.workspace._revision_base(item, row)
        filing_path = Path(entry["path"]) if entry.get("path") else self.filing_dir / entry["file"]
        digest = self._file_sha256(filing_path)
        revision = row["revision"] if row else 0
        key = (
            slug, hashlib.sha256(row["snapshot"].encode()).digest() if row else None,
            base["id"], base["sha256"], base.get("filing_sha256"),
            base.get("instruction_sha256"), self.workspace.schema_hash(base), entry.get("sha256"), digest,
            entry.get("date_filed"), spec.SCHEMA_VERSION, derive.DERIVE_VERSION, validate.CHECKER_VERSION,
        )
        with self._lock:
            cached = _lru_get(self._overview_stats, key)
        if cached is None:
            doc = json.loads(row["snapshot"])["doc"] if row else _read_json_doc(self.workspace._path(base["path"]))
            report, derived, check, _ = _analyze(
                slug, entry, doc, filing_path, digest, base.get("filing_sha256"), self.repo_root,
            )
            stats = {
                **_counts(doc, derived), "check": check, "blocked": is_blocked(check),
                "quotes_total": report.quote_stats.total_events, "quotes_located": report.quote_stats.matched,
            }
            evidence = None
            if not stats["blocked"] and base.get("instruction_sha256"):
                evidence = trace._review_hash(slug, doc, base, entry, derived)
            cached = stats, evidence
            with self._lock:
                _lru_put(self._overview_stats, key, cached, MAX_CACHED_OVERVIEW)
        stats, evidence = cached
        compatible = self.workspace.compatible(stats["check"], base)
        if not compatible or not self.workspace.current_contract(base):
            evidence = None
        return {
            **stats, "target": stats["target"] or slug, "compatible": compatible,
            "instruction_version": base.get("instruction_version"), "working_revision": revision,
            "review_status": "in_review" if revision > last_rebase else base.get("review_status", "unreviewed"),
            "base_label": base.get("label"),
        }, evidence

    def list_deals(self, actor=None) -> list[dict[str, Any]]:
        """Batch the overview reads. One unreadable deal must not hide the others."""
        from cockpit import runs, trace
        from cockpit.workspace import LEDGER_REBASE_ALL, LEDGER_REVISIONS

        if not self.workspace.available:
            return self._read_only_deals()
        catalog = self.catalog_deals()
        added = {row["slug"]: row for row in self.deals.added()}
        manifest = self.manifest(added.values())
        hidden = self.deals.hidden()
        versions = {}
        with self.workspace.read() as conn:
            if conn:
                conn.execute("BEGIN")
            for row in query_rows(conn, "SELECT * FROM versions ORDER BY started_at, id"):
                versions.setdefault(row["slug"], []).append(runs.version_json(row))
            bases = {r["slug"]: r["version_id"] for r in query_rows(conn, "SELECT slug, version_id FROM deal_bases")}
            revisions = {r["slug"]: r for r in query_rows(conn, f"""
                SELECT r.* FROM revisions r JOIN (SELECT slug, MAX(revision) AS revision FROM ({LEDGER_REVISIONS}) GROUP BY slug) latest
                USING (slug, revision)
            """)}
            rebases = {r["slug"]: r["rev"] or 0 for r in query_rows(conn, LEDGER_REBASE_ALL)}
            if actor is not None:
                reviews = {r["slug"]: r for r in query_rows(conn, "SELECT * FROM deal_review")}
        if actor is not None:
            unseen, active = self.trace.unseen_all(actor), self.runs.active_jobs_all()

        deals = []
        for slug in dict.fromkeys([*sorted(catalog), *added]):
            if slug not in manifest:
                continue
            entry = manifest[slug]
            item = self.workspace.combine(catalog.get(slug), added.get(slug), versions.get(slug, []), bases.get(slug))
            name = item.get("name") or slug
            deal = _listing(slug, name, entry)
            if item["pending"]:
                filing = added.get(slug) or item.get("filing") or entry
                deal = {
                    **_listing(slug, name, filing), "target": name, "pending": True,
                    "review_status": "No current ledger" if item["workbooks"] else "no extraction yet",
                    "rows": None, "parties": None, "rounds": None, "questions": None, "check": None, "blocked": False,
                    "quotes_located": None, "quotes_total": None, "added_by": added.get(slug, {}).get("added_by"),
                }
            else:
                row, rebase = revisions.get(slug), rebases.get(slug, 0)
                try:
                    stats, evidence = self._overview(slug, item, entry, row, rebase)
                    deal.update(stats)
                except Exception as exc:
                    evidence = None
                    deal.update(_unreadable(slug, exc, workspace=True))
                if actor is not None:
                    review = trace._ledger_review(reviews.get(slug), item)
                    deal["deal_review"] = trace._review_status(row["revision"] if row else 0, rebase, review, evidence)
            deal["workbook_count"] = len(item["workbooks"])
            if actor is not None:
                deal["unseen"] = unseen.get(slug, {"since": None, "by": {}, "latest_activity_id": 0})
                deal["active_jobs"] = active.get(slug, 0)
            deal.update(self.deals.visibility_of(slug, hidden))
            deals.append(deal)
        return deals

    def _read_only_deals(self):
        manifest = self.manifest()
        deals = []
        for slug in sorted(path.stem for path in self.extraction_dir.glob("*.json") if path.is_file() and path.stem in manifest):
            deal = _listing(slug, slug, manifest[slug])
            try:
                payload = self.deal(slug, manifest)
                counts = _counts(payload["doc"], payload["derived"])
                quotes = [q for q in payload["event_quotes"].values() if q is not None]
                deal.update(counts, target=counts["target"] or slug, check=payload["check"], blocked=payload["blocked"],
                            quotes_located=sum(1 for q in quotes if q.get("located")), quotes_total=len(quotes),
                            instruction_version=None, review_status=None, working_revision=0, base_label=None)
            except DealNotFound:
                continue
            except Exception as exc:
                deal.update(_unreadable(slug, exc))
            deals.append(deal)
        return deals


def economic_rows(derived):
    """Compare economic fields by record ID. Row numbers can shift after a single insertion."""
    yield ("Deal", ""), derived.get("deal") or {}
    for row in derived.get("participation") or []:
        yield ("Participation", row["event_id"]), {
            field: row.get(field) for field in ("change", "delta_lo", "delta_hi", "delta_point")
        }
    for table, key in [("bids", "event_id"), ("events", "event_id"), ("rounds", "round_id"),
                       ("processes", "process_id"), ("deadlines", "event_id"), ("parties", "party_id"),
                       ("other_scope", "event_id"), ("info_access", "event_id")]:
        for row in derived.get(table) or []:
            if table == "events" and row.get("event_type") == "bid":
                continue
            yield (table.replace("_", " ").title(), row[key] or row.get("round_id") or row.get("process_id")), {
                k: v for k, v in row.items()
                if k not in ("deal", "row", "flag", "note", "page", "quote", "same_offer_of", "alternative_to_row", "deadline_rows")
            }


def review_values(doc: dict[str, Any], slug: str) -> dict[str, dict[str, Any]] | None:
    """The same economic effects drive the edit preview and the review marks."""
    try:
        result = derive.derive_deal(doc, slug=slug)
    except (derive.DeriveError, KeyError, ValueError, TypeError, IndexError, AttributeError):
        return None
    return review_rows(vars(result))


def review_rows(derived):
    values: dict[str, dict[str, Any]] = {}
    for (section, eid), fields in economic_rows(derived):
        values.setdefault(eid, {}).setdefault(section, []).append(fields)
    for deadline in derived.get("deadlines") or []:
        if deadline.get("setting_event_id"):
            key = deadline["event_id"] or deadline.get("round_id") or deadline.get("process_id")
            values.setdefault(deadline["setting_event_id"], {}).setdefault("Request", {})[key] = values[key]["Deadlines"]
    for ev in derived.get("events") or []:
        if ev.get("event_type") == "round_opened":
            values.setdefault(ev["event_id"], {})["Round"] = values.get(ev.get("round_id"), {}).get("Rounds")
    return values


def _analyze(slug, entry, doc, filing_path, digest, base_digest, repo_root, filing_texts=None):
    """Use the same source, validation, and blocking rules for summaries and open records."""
    val_report = validate.validate_ledger(doc, filing_texts=filing_texts, filing_path=filing_path.resolve(),
                                          date_filed=entry.get("date_filed"), repo_root=repo_root)
    verified = digest == (entry.get("sha256") or "").strip().lower() and (not base_digest or digest == base_digest)
    if not verified and not any(i.code == "input.filing_metadata" for i in val_report.mechanical_errors):
        val_report.mechanical_errors.append(validate.ValidationIssue(
            "error", "mechanical", "input.filing_metadata", "deal.filing_date",
            "The filing differs from the assigned source. Verify the original document.",
        ))
        val_report.ok = False
        val_report.status = "fail"

    try:
        derived = derive.derive_deal(doc, slug=slug)
        derived_dict = dict(derived.detail_tables(), deal=derived.deal, processes=derived.processes)
        block_flags = derived.blockers
        derive_error = None
    except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
        derive_error = str(exc)
        derived_dict = {name: [] for name in derive.TABLE_SCHEMAS if name not in ("deals", "deal_processes")}
        derived_dict.update(deal=None, processes=[])
        block_flags = []
    derived_dict.update(derive_version=derive.DERIVE_VERSION, error=derive_error)
    non_block = [flag for flag in derived_dict["audit_flags"] if not flag["code"].startswith("block.")]
    high_count = sum(flag["priority"] == "high" for flag in non_block)
    medium_count = sum(flag["priority"] == "medium" for flag in non_block)
    editorial_codes = {"note.word_count", "exclusivity.duplicate_request"}
    editorial_warnings = sum(w.code in editorial_codes for w in val_report.semantic_warnings)
    substantive_warnings = val_report.warning_count - editorial_warnings
    questions_count = len(doc.get("questions") or []) if isinstance(doc.get("questions"), list) else 0

    check_summary = {
        "status": val_report.status,
        "errors": val_report.error_count,
        "warnings": val_report.warning_count,
        "substantive_warnings": substantive_warnings,
        "editorial_warnings": editorial_warnings,
        "block_flags": len(block_flags),
        "high_flags": high_count,
        "medium_flags": medium_count,
        "decisions": high_count + medium_count + questions_count,
        "derive_error": derive_error,
        "schema_version": doc.get("schema_version"),
        "quotes_verified": verified and val_report.quote_stats.match_rate == 1,
        "derive_version": derive.DERIVE_VERSION,
        "source": "live",
    }
    return val_report, derived_dict, check_summary, block_flags


def build_deal_payload(
    slug: str,
    entry: dict[str, str],
    doc: dict[str, Any],
    filing: Filing,
    filing_path: Path,
    repo_root: Path,
    base_digest: str | None = None,
) -> dict[str, Any]:
    """Assemble the native ledger and locate the checked passages in the same filing."""
    texts = (filing.renderings[" "][0], filing.renderings[""][0])
    val_report, derived_dict, check_summary, block_flags = _analyze(
        slug, entry, doc, filing_path, filing.sha256, base_digest, repo_root, texts,
    )
    event_quotes: dict[str, dict[str, Any] | None] = {}
    for ev in doc.get("events") or []:
        if not isinstance(ev, dict):
            continue
        eid = ev.get("id")
        if not isinstance(eid, str) or not eid:
            continue
        raw_quote = ev.get("quote")
        raw_page = ev.get("page")
        if not spec.is_blank(raw_quote):
            quote = filing.locate(
                spec.normalize_contiguous(str(raw_quote)),
                str(raw_page) if isinstance(raw_page, str) and raw_page.strip() else None,
            )
            hint = page_hint(quote, filing)
            cleaned = {k: v for k, v in quote.items() if not k.startswith("_")}
            cleaned["page_hint"] = hint
            event_quotes[eid] = cleaned
        else:
            event_quotes[eid] = None

    blocked = is_blocked(check_summary)
    return {
        "slug": slug,
        "schema_version": doc.get("schema_version"),
        "filing": {
            "file": entry.get("file", ""),
            "form_type": entry.get("form_type", ""),
            "date_filed": entry.get("date_filed", ""),
            "source_url": entry.get("source_url", ""),
        },
        "doc": doc,
        "derived": derived_dict,
        "workbook": compare_alex.review_rows(slug, derived_dict, repo_root=repo_root) if not derived_dict["error"] else {
            "rows": [], "notice": "Resolve the ledger errors before comparison.",
        },
        "blocked": blocked,
        "block_flags": block_flags,
        "validation": {**val_report.to_dict(), "filing_path": entry.get("file")},
        "check": check_summary,
        "event_quotes": event_quotes,
        "background_block": filing.background_block,
        "pages_reliable": filing.pages_reliable,
    }


_DEFAULT: Cockpit | None = None


def default() -> Cockpit:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Cockpit()
    return _DEFAULT
