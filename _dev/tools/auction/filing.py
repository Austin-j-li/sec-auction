"""A filing as paragraphs with their printed pages, and where a quotation sits in them."""
from __future__ import annotations

from array import array
from functools import lru_cache
from pathlib import Path
import re
import unicodedata

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import CData

# Filings mix typographic and plain punctuation and hide characters inside words.
SAME = str.maketrans({"\u00a0": " ", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2212": "-"}
                     | dict.fromkeys("\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff", ""))
BLOCKS = set("address article blockquote body center dd div dl dt footer form h1 h2 h3 h4 h5 h6 header hr li main ol p pre section "
             "table tbody td tfoot th thead title tr ul".split())
LABEL = re.compile(r"[-–— ]*(?:([A-Z]{1,2})[-– ]?)?(\d{1,4}|[ivxl]{1,6})[-–— ]*")
BACKGROUND = re.compile(r"background\s+(?:of|to)\s+the\s+(?:proposed\s+)?(?:mergers?|offer|transactions?|acquisition)\b", re.I)
SKIPPED_PAGES = 3  # a page without a printed number does not end the count


class Filing:
    def __init__(self, raw: bytes) -> None:
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        self.texts: list[str] = []
        self._read(soup)
        self.pages = self._number()

    def _read(self, soup: BeautifulSoup) -> None:
        """One paragraph per block element, one per table row. Beside them, every visible character in order and its place,
        so that a quotation is found wherever the filing's tags put its spaces."""
        letters, self._paragraph, self._offset = [], array("i"), array("i")
        parts, length, place, cell = [], 0, None, None
        for node in soup.descendants:
            if isinstance(node, Tag):
                if node.name == "br" and parts:
                    parts.append(" ")
                    length += 1
                continue
            if type(node) not in (NavigableString, CData):
                continue
            around = list(node.parents)
            row = next((tag for tag in around if tag.name == "tr"), None)
            if row is not None and len(row.get_text()) > 3000:  # a table that only lays out the page
                row = None
            here = row or next((tag for tag in around if tag.name in BLOCKS), None)
            in_cell = next((tag for tag in around if tag.name in ("td", "th")), None) if row else None
            if here is not place and str(node).strip():
                if parts:
                    self.texts.append("".join(parts))
                parts, length, place, cell = [], 0, here, in_cell
            elif in_cell is not cell and str(node).strip():
                if any(part.strip() for part in parts):
                    parts.append(" | ")
                    length += 3
                cell = in_cell
            if here is not place:
                continue
            text = re.sub(r"\s", " ", str(node))
            for offset, character in enumerate(text, length):
                if character != " " and (folded := character.translate(SAME)).strip():
                    letters.append(folded)
                    self._paragraph.append(len(self.texts))
                    self._offset.append(offset)
            parts.append(text)
            length += len(text)
        self.texts.append("".join(parts))
        self._letters = "".join(letters)

    def _number(self) -> list[str]:
        """A page's number is printed at its foot: a line of its own that carries on the count."""
        pages, last, start = [""] * len(self.texts), {}, 0
        for index, text in enumerate(self.texts):
            label = LABEL.fullmatch(" ".join(text.split()))
            if not label:
                continue
            prefix, digits = label.group(1) or "", label.group(2)
            if digits.isdigit():
                before = last.get(prefix, 0)
                if not (int(digits) == 1 or before < int(digits) <= before + SKIPPED_PAGES):
                    continue
                last[prefix] = int(digits)
            pages[start:index + 1] = [f"{prefix}-{digits}" if prefix else digits] * (index + 1 - start)
            start = index + 1
        return pages

    def find(self, quote: str, page: str = "") -> list[int] | None:
        """[paragraph, offset, paragraph, offset] of a quotation, on its own page if it occurs more than once."""
        sought, found = "".join(unicodedata.normalize("NFC", quote).translate(SAME).split()), None
        at = self._letters.find(sought) if sought else -1
        while at >= 0:
            end = at + len(sought) - 1
            here = [self._paragraph[at], self._offset[at], self._paragraph[end], self._offset[end] + 1]
            if self.pages[here[0]] == page or self.pages[here[2]] == page:
                return here
            found = found or here
            at = self._letters.find(sought, at + 1)
        return found

    def background(self, pages: str) -> list[int]:
        """The first and last paragraph of the Background section, from the pages the ledger gives. All of it if they are not found."""
        first, _, last = (part.strip() for part in pages.replace("–", "-").partition("-"))
        on_first = [i for i, page in enumerate(self.pages) if page == first]
        heading = next((i for i in on_first if len(self.texts[i]) < 150 and BACKGROUND.match(self.texts[i].strip())), on_first[0] if on_first else 0)
        end = next((i for i, page in enumerate(self.pages) if i >= heading and page == (last or first) != "".join(self.pages[i + 1:i + 2])), None)  # an annex can have the same page numbers again
        return [heading, end] if on_first and end is not None else [0, len(self.texts) - 1]

    def paragraphs(self) -> list[dict]:
        """What to show: no blank lines, no page numbers and no link back to the contents."""
        return [{"i": i, "page": page, "text": text} for i, (text, page) in enumerate(zip(self.texts, self.pages))
                if text.strip() and not LABEL.fullmatch(" ".join(text.split())) and text.strip().lower() != "table of contents"]


@lru_cache(maxsize=16)
def load(path: Path) -> Filing:
    return Filing(path.read_bytes())
