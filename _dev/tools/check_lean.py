#!/usr/bin/env python3
"""Mechanical validator for the Version 1 deal-ledger workbook.

This checker intentionally does not decide whether events, bidders, rounds, or
classifications are substantively correct. In particular, it does not sum
``Count`` into a bidder population. It checks workbook structure and internal
consistency, then tests each quoted passage as one contiguous normalized
substring of the full filing parsed by BeautifulSoup.

The checker knows one 29-column Deal ledger. A workbook whose ledger
header differs fails with a schema.columns error.

Mechanical readings of rules the instruction states in words:

- A cohort row is a row whose Count is above 1, or (when Count is blank) whose Who
  names a group (starts with an integer >= 2, or names parties, bidders, signers and the
  like in the plural).
- The process Question (Section 8) is the first Question whose Question text begins
  "Process:" or whose Rows affected cites a Process terminated or Process restarted row
  by #. It does not count toward the five-Question cap; one is expected when the ledger
  has more than one process, a round opened under Trigger 5 (Section 4), or a Round opened
  row with Inferred = Y.
- A bidder unit is followed by its Who without parentheticals, case-folded (unit_key),
  as derive_analysis.py follows it.
- The target's first sale step (Section 8) is its first Target interest or Target sale decision
  row, or the first round-1 Round opened row unless that row shares its Sort date with an
  NDA signed or Bid row of a party that approached the target before it (Section 4's bilateral
  fallback), whatever the opening row's Who.
- On Merger agreement signed, Count is blank or 1. Who is live at signing is not
  reconstructed: a blank Count beside a Bid or Bid reaffirmed row of the signer's unit,
  or a Count of 1 where every bid row of that unit is an Other-scope bid, is a warning (Section 8).
- Count is required on whole-company Bid, Bid reaffirmed, NDA signed, Re-entered,
  Bidding group changed, and exit rows (unless qualified in the Note). A blank Count on a
  Process terminated or Process restarted marker warns only when the marker closes an
  unclosed process that still has open participations.

Usage:
    python3 check_lean.py --workbook candidate.xlsx --filing filing.htm \
        --output mechanical_report.json [--markdown findings.md]

Exit status is 0 when there are no errors, 1 when validation errors are found,
and 2 when an input cannot be opened or the JSON report cannot be written.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import openpyxl
from bs4 import BeautifulSoup
from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries

from schema import (
    BID_EVENTS,
    COHORT_WHO_RE,
    CONDITIONS,
    CONDITION_COLUMNS,
    COUNT_QUALIFIER_RE,
    COUNT_RANGE_RE,
    COUNT_UNKNOWN_RE,
    DATE_COLUMNS,
    DEADLINE_OUTCOMES,
    DUE_DILIGENCE,
    EARLIER_APPROACHES_FIELDS,
    EVENTS,
    EXCLUSIVITY,
    EXIT_EVENTS,
    EXIT_REASONS,
    FACT_COLUMNS,
    FACT_FIELDS,
    FACT_FIELD_OPTIONS,
    FINALITY,
    FINANCING,
    FORMALITY,
    INFERRED_EVENTS,
    INITIATION,
    LEDGER_COLUMNS,
    LEDGER_SCHEMA,
    MARKER,
    NO_BIDDER_COUNT_EVENTS,
    NO_DEADLINE,
    PROCESS_MARKERS,
    QUESTION_COLUMNS,
    REGULATORY,
    ROUND_COLUMNS,
    SAME_AS_RE,
    SHEETS,
    STOCK_CODES,
    STOCK_RANGE_RE,
    TERM_COLUMNS,
    TYPES,
    WHOLE_BIDS,
    WHOLE_COMPANY_FIELDS,
    as_date,
    as_integer,
    as_integer_or_text,
    choice_lists,
    first_target_step,
    is_admit_entry,
    is_blank,
    is_cohort,
    is_integer,
    normalize_contiguous,
    row_event,
    target_opened_round_one,
    text,
    unit_key,
)


CHECKER_VERSION = "Version 1"
CHECKER_REVISION = "Checks the Version 1 ledger rules."

COUNT_REQUIRED_EVENTS = WHOLE_BIDS | {"NDA signed", "Re-entered", "Bidding group changed"} | EXIT_EVENTS
HEAVY_TRIGGER_RE = re.compile(r"\bH[123]:")
SORT_RAISED_RE = re.compile(
    r"\bsort\s+date\b"
    r"|\b(?:raised|moved|adjusted|placed|kept)\b.*\b(?:order|follow|after\b|prior|previous|non-?decreasing)\b"
    r"|\b(?:preserve|keep|filing|event|chronological)\s+order\b",
    re.IGNORECASE,
)
TRIGGER_5_RE = re.compile(
    r"\btrigger\s*5\b"
    r"|(?<!\bno\s)(?<!\bwithout\s)(?<!\bwithout\sa\s)(?<!\bnot\s)(?<!\bnot\sa\s)\b(?:\d+[- ]day\s+)?pause\b"
    r"|\bexclusivity(?:\s+period)?\s+(?:end(?:ed|s|ing)?|expir(?:ed|es|ing)|laps(?:ed|es|ing)|terminat(?:ed|es|ing))\b"
    r"|\b(?:end(?:ed|ing)?|expir(?:ed|ation|y)|laps(?:ed|e)|terminat(?:ed|ion))\s+(?:of\s+)?exclusivity\b",
    re.IGNORECASE,
)
_TARGET_SUFFIX_RE = re.compile(
    r"(?:,\s*|\s+)(?:inc|corp|corporation|co|company|ltd|limited|llc|l\.?p\.?|l\.?l\.?p\.?|plc)\.?$",
    re.IGNORECASE,
)
TARGET_ACTOR_RE = re.compile(
    r"\b(?:target|the\s+company|board(?:\s+of\s+directors)?|special\s+committee|"
    r"transaction\s+committee|independent\s+directors?|committee|management)\b",
    re.IGNORECASE,
)
ONE_SIDED_PRICE_MARKERS = (
    "at least",
    "no more than",
    "at most",
    "up to",
    "minimum",
    "maximum",
    "below",
    "above",
    "lower than",
    "greater than",
    "higher than",
    "less than",
    "more than",
    "floor",
    "ceiling",
    "one-sided",
    "\u2265",
    "\u2264",
    ">=",
    "<=",
)
QUESTION_CAP = 5
NOTE_WARN_WORDS = 50
NOTE_ERROR_WORDS = 75

PAGE_REF_RE = re.compile(
    r"(?:\(\s*pp?\.\s*(?P<paren>[^()]+?)\s*\)|pp?\.\s*(?P<bare>[A-Za-z0-9]+(?:\s*[-\u2013,]\s*[A-Za-z0-9]+)*))\s*$",
    re.IGNORECASE,
)
REVIEW_ID_RE = re.compile(r"[QR][1-9]\d*")


def word_count(value: Any) -> int:
    cleaned = text(value)
    return len(cleaned.split()) if cleaned else 0


def strip_outer_quotes(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and (cleaned[0], cleaned[-1]) == ('"', '"'):
        return cleaned[1:-1].strip()
    return cleaned


def parse_quote_and_page(value: Any) -> tuple[str, str] | None:
    """Separate one passage from its terminal p./pp. reference.

    Outer quotation marks are optional and may surround the passage alone or
    the passage plus its page reference. The returned passage remains whole;
    no ellipsis/bracket splitting or piecewise matching is performed.
    """

    if is_blank(value):
        return None
    cleaned = normalize_contiguous(value)
    text_without_outer_quotes = strip_outer_quotes(cleaned)
    match = PAGE_REF_RE.search(text_without_outer_quotes)
    if match is None:
        return None
    passage = strip_outer_quotes(text_without_outer_quotes[: match.start()].strip())
    page = normalize_contiguous(match.group("paren") or match.group("bare"))
    return passage, page


def starts_with_canonical(value: Any, allowed: set[str]) -> bool:
    cleaned = text(value)
    if not cleaned:
        return False
    folded = cleaned.casefold()
    return any(
        folded == label.casefold()
        or (
            folded.startswith(label.casefold())
            and len(cleaned) > len(label)
            and not cleaned[len(label)].isalnum()
        )
        for label in allowed
    )


def parse_flag_ids(value: Any) -> set[str] | None:
    """Parse one or more Q or R ids; return None if other content is present."""

    if is_blank(value):
        return set()
    cleaned = text(value)
    ids = REVIEW_ID_RE.findall(cleaned)
    remainder = REVIEW_ID_RE.sub("", cleaned)
    remainder = re.sub(r"\band\b", "", remainder, flags=re.IGNORECASE)
    if not ids or re.fullmatch(r"[\s,;/&]*", remainder) is None:
        return None
    return set(ids)


def date_has_time(value: Any) -> bool:
    return isinstance(value, dt.datetime) and value.time() != dt.time()


def has_mmddyyyy_format(cell: Any) -> bool:
    return str(cell.number_format or "").strip().lower() == "mm/dd/yyyy"


def nonempty_rows(ws: Any, width: int) -> list[int]:
    scan_width = max(width, ws.max_column)
    return [
        row
        for row in range(2, ws.max_row + 1)
        if any(not is_blank(ws.cell(row, col).value) for col in range(1, scan_width + 1))
    ]


_MAX_ROW_REF = 999
_MAX_ROW_SPAN = 500
_RANGE_TAIL_RE = re.compile(r"^\s*(?:$|[,;).:\]]|(?:and|or)\s+#?\s*\d+)", re.IGNORECASE)


def _valid_row_range(start: int, end: int, *, has_second_hash: bool = False) -> bool:
    if start <= 0 or end < start or (end - start) > _MAX_ROW_SPAN:
        return False
    if not has_second_hash and end > _MAX_ROW_REF:
        return False
    return True


def parse_affected_rows(value: Any) -> tuple[set[int], bool]:
    """Return explicit ledger row references and whether the syntax was parseable.

    Accepted forms include ``#2, #4-#6`` and ``Rows 2, 4-6``. Without ``#``, semicolons separate
    segments, and a segment that is not a row list (a source event the ledger omits, Section 8) is skipped,
    so ``Rows 4, 6; June 5 board meeting, omitted`` cites rows 4 and 6. Narrative/global
    descriptions with no row list are left unparsed so the checker does not invent references.
    """

    if is_blank(value):
        return set(), False
    cleaned = text(value)
    hash_refs = {int(number) for number in re.findall(r"#\s*(\d+)", cleaned)}
    for match in re.finditer(r"#\s*(\d+)(\s*-\s*)(#?)\s*(\d+)(?![\w./%-])", cleaned):
        start, sep, hash2, end = int(match.group(1)), match.group(2), match.group(3), int(match.group(4))
        if not _valid_row_range(start, end, has_second_hash=bool(hash2)):
            continue
        if not hash2 and " " in sep and not _RANGE_TAIL_RE.match(cleaned[match.end():]):
            continue
        hash_refs.update(range(start, end + 1))
    if "#" in cleaned:
        return hash_refs, bool(hash_refs)

    refs: set[int] = set()
    parsed = False
    for segment in cleaned.split(";"):
        stripped = re.sub(r"(?i)^\s*rows?\s*:?\s*", "", segment).strip()
        if not re.fullmatch(r"\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*", stripped):
            continue
        seg_refs: set[int] = set()
        seg_valid = True
        for token in re.split(r"\s*,\s*", stripped):
            if "-" in token:
                start, end = (int(part.strip()) for part in token.split("-", 1))
                if not _valid_row_range(start, end):
                    seg_valid = False
                    break
                seg_refs.update(range(start, end + 1))
            else:
                num = int(token)
                if num <= 0 or num > _MAX_ROW_REF:
                    seg_valid = False
                    break
                seg_refs.add(num)
        if seg_valid:
            parsed = True
            refs.update(seg_refs)
    return refs, parsed


def is_process_question(question: Any, rows_affected: Any, marker_rows: set[int]) -> bool:
    """Section 8's process Question: its Question begins "Process:" or its Rows affected cites, by #, a
    Process terminated or Process restarted row (marker_rows holds those rows' numbers)."""
    cleaned = text(question).lower()
    refs, _ = parse_affected_rows(rows_affected)
    return cleaned.startswith("process:") or bool(refs & marker_rows)


class LeanChecker:
    def __init__(self, workbook_path: Path, filing_path: Path) -> None:
        self.workbook_path = workbook_path
        self.filing_path = filing_path
        self.issues: list[dict[str, Any]] = []
        self.fatal = False
        self.wb: Any = None
        self.filing_texts: tuple[str, ...] = ()

    def add(
        self,
        severity: str,
        code: str,
        message: str,
        *,
        sheet: str | None = None,
        row: int | None = None,
        column: str | None = None,
    ) -> None:
        self.issues.append(
            {
                "severity": severity,
                "code": code,
                "sheet": sheet,
                "row": row,
                "column": column,
                "message": message,
            }
        )

    def load_inputs(self) -> bool:
        try:
            self.wb = openpyxl.load_workbook(self.workbook_path, data_only=False)
        except Exception as exc:  # openpyxl exposes several format/XML exceptions
            self.fatal = True
            self.add(
                "error",
                "input.workbook_unreadable",
                f"Could not open workbook: {type(exc).__name__}: {exc}",
            )
            return False

        try:
            raw = self.filing_path.read_bytes()
            soup = BeautifulSoup(raw, "html.parser")
            for element in soup(["script", "style", "noscript"]):
                element.decompose()
            # SEC HTML frequently divides a visually contiguous phrase among
            # inline FONT/SPAN nodes. Both renderings preserve DOM order and
            # contiguous matching; neither permits excerpt-by-excerpt splicing.
            renderings = (
                normalize_contiguous(soup.get_text(" ")),
                normalize_contiguous(soup.get_text("")),
            )
            self.filing_texts = tuple(dict.fromkeys(text for text in renderings if text))
            if not self.filing_texts:
                raise ValueError("parsed filing contains no text")
        except Exception as exc:
            self.fatal = True
            self.add(
                "error",
                "input.filing_unreadable",
                f"Could not parse filing: {type(exc).__name__}: {exc}",
            )
            return False
        return True

    def check_schema(self, ws: Any, expected: list[str]) -> bool:
        width = max(ws.max_column, len(expected))
        actual = [ws.cell(1, col).value for col in range(1, width + 1)]
        while actual and is_blank(actual[-1]):
            actual.pop()
        if actual != expected:
            self.add(
                "error",
                "schema.columns",
                f"Expected columns {expected!r}; found {actual!r}."
                + (" The checker reads only the current ledger." if ws.title == "Deal ledger" else ""),
                sheet=ws.title,
                row=1,
            )
            return False
        return True

    def check_presentation(self, ws: Any, expected_width: int) -> None:
        if ws.sheet_state != "visible":
            self.add(
                "error",
                "presentation.hidden_sheet",
                "Required sheet is not visible.",
                sheet=ws.title,
            )

        if ws.merged_cells.ranges:
            self.add(
                "error",
                "presentation.merged_cells",
                "Merged cells are prohibited: "
                + ", ".join(str(item) for item in list(ws.merged_cells.ranges)[:10]),
                sheet=ws.title,
            )

        freeze = ws.freeze_panes
        try:
            coordinate = freeze.coordinate if hasattr(freeze, "coordinate") else str(freeze)
            freeze_row, _ = coordinate_to_tuple(coordinate)
        except Exception:
            freeze_row = None
        if freeze_row != 2:
            self.add(
                "error",
                "presentation.freeze_header",
                f"Header row is not frozen at row 1 (freeze_panes={freeze!r}).",
                sheet=ws.title,
                row=1,
            )

        filter_refs: list[str] = []
        if ws.auto_filter.ref:
            filter_refs.append(str(ws.auto_filter.ref))
        filter_refs.extend(str(table.ref) for table in ws.tables.values())
        covered = False
        for ref in filter_refs:
            try:
                min_col, min_row, max_col, _ = range_boundaries(ref)
                covered = covered or (min_col == 1 and min_row == 1 and max_col >= expected_width)
            except ValueError:
                continue
        if not covered:
            self.add(
                "error",
                "presentation.filters",
                "No filter range starts at A1 and covers every prescribed column.",
                sheet=ws.title,
                row=1,
            )

        unwrapped: list[str] = []
        for row in range(1, ws.max_row + 1):
            for col in range(1, expected_width + 1):
                cell = ws.cell(row, col)
                if not is_blank(cell.value) and cell.alignment.wrap_text is not True:
                    unwrapped.append(cell.coordinate)
        if unwrapped:
            self.add(
                "error",
                "presentation.wrap_text",
                f"{len(unwrapped)} nonempty prescribed cells do not have wrap text enabled; "
                f"first: {', '.join(unwrapped[:12])}.",
                sheet=ws.title,
                row=ws[unwrapped[0]].row,
            )

    def check_bid_terms(self, ws: Any, excel_row: int, record: dict[str, Any]) -> None:
        """Consideration and condition columns on one bid row (Section 5, Section 6)."""

        def issue(severity: str, code: str, message: str, column: str) -> None:
            self.add(severity, code, message, sheet=ws.title, row=excel_row, column=column)

        stock = record["Stock %"]
        stock_ok = False
        reported = False
        if isinstance(stock, bool) or is_blank(stock):
            pass
        elif isinstance(stock, (int, float)):
            stock_ok = math.isfinite(float(stock)) and 0 <= float(stock) <= 100
        elif isinstance(stock, str):
            stock_text = stock.strip()
            match = STOCK_RANGE_RE.fullmatch(stock_text)
            if stock_text in STOCK_CODES:
                stock_ok = True
            elif match:
                issue("error", "controlled.stock_pct", f"Stock % {stock!r} is a range; a stated range is Part stock, "
                      "with the range in the Note (Section 5).", "Stock %")
                reported = True
            else:
                try:
                    float(stock_text)
                except ValueError:
                    pass
                else:
                    issue("error", "controlled.stock_pct", f"Stock % {stock!r} is text; store a single figure as a number.", "Stock %")
                    reported = True
        if not stock_ok and not reported:
            issue(
                "error",
                "controlled.stock_pct",
                f"Stock % must be a number from 0 to 100, or Part stock, Not stated or Varies (Section 5); found {stock!r}.",
                "Stock %",
            )

        for marker in ("CVR/earnout", "Antitrust"):
            if not is_blank(record[marker]) and record[marker] not in MARKER:
                code = "controlled." + marker.lower().replace("/", "_")
                issue("error", code, f"{marker} must be Y or blank; a cohort's split goes in the Note (Section 5, Section 6); "
                      f"found {record[marker]!r}.", marker)

        cvr_value = record["CVR/earnout value"]
        if not is_blank(cvr_value):
            if isinstance(cvr_value, bool) or not isinstance(cvr_value, (int, float)) or not math.isfinite(float(cvr_value)) or float(cvr_value) <= 0:
                issue("error", "bid.cvr_value_type", f"CVR/earnout value must be a positive number or blank; found {cvr_value!r}.", "CVR/earnout value")
            if record["CVR/earnout"] != "Y":
                issue("error", "bid.cvr_value_marker", "CVR/earnout value is filled, so CVR/earnout must be Y.", "CVR/earnout value")

        if record["Event"] == "Other-scope bid":
            for column in ("Price low", "Price high", "CVR/earnout value"):
                if not is_blank(record[column]):
                    issue(
                        "error",
                        "bid.other_scope_per_share",
                        f"{column} must be blank on Other-scope bid rows; give the amount, units and scope in the Note (Section 2).",
                        column,
                    )
            if is_blank(record["Note"]):
                issue("warning", "bid.other_scope_note", "Other-scope bid row has no Note; give the amount, units and scope there (Section 2).", "Note")

        if record["Antitrust"] == "Y" and record["Regulatory"] != "Concern":
            issue(
                "error",
                "conditions.antitrust_regulatory",
                f"Antitrust is Y but Regulatory is {record['Regulatory']!r}; Antitrust Y needs Regulatory Concern (Section 6).",
                "Antitrust",
            )

        if as_integer(record["Count"]) == 1:
            for column in TERM_COLUMNS:
                if record[column] == "Varies":
                    issue("error", "bid.varies_single", f"{column} is Varies on a row for one bidder; Varies is for cohort rows whose members differ or for which the filing reports the term for only some members (Section 2, Section 6).", column)

        level = record["Conditions"]
        diligence, financing, regulatory = record["Due diligence"], record["Financing"], record["Regulatory"]
        note = text(record["Note"])
        after_same = SAME_AS_RE.sub("", note, count=1)
        stated_heavy_trigger = bool(HEAVY_TRIGGER_RE.search(after_same))
        if financing == "Contingent" and level in CONDITIONS and level != "Heavy":
            issue("error", "conditions.financing_heavy", f"Financing is Contingent, so Conditions must be Heavy (Section 6, H1); found {level!r}.", "Conditions")
        if (stated_heavy_trigger and level in CONDITIONS and level != "Heavy"
                and not (level == "Unclear" and is_cohort(record))):
            issue("error", "conditions.heavy_trigger_level",
                  "The Note states an H1, H2 or H3 trigger, so Conditions must be Heavy (Section 6).", "Conditions")
        fully_supported = (diligence == "Complete" and financing in {"Committed", "Not needed"}
                           and regulatory in {"No concern", "Not stated"})
        silent_formal = (record["Formality"] == "Formal"
                         and diligence in {"Complete", "Not stated"}
                         and financing in {"Committed", "Not needed", "Not stated"}
                         and regulatory in {"No concern", "Not stated"})
        silent_formal_reg_light = (record["Formality"] == "Formal"
                                   and diligence in {"Complete", "Not stated"}
                                   and financing in {"Committed", "Not needed", "Not stated"}
                                   and regulatory == "Concern")
        if level == "None" and (not (fully_supported or silent_formal) or record["Exclusivity"] == "Required"):
            issue(
                "error",
                "conditions.none_support",
                "Conditions None needs supported absence of remaining conditions (a Formal bid may be silent), "
                "and Exclusivity must not be Required (Section 6); found "
                f"{diligence!r}, {financing!r}, {regulatory!r}, {record['Exclusivity']!r}.",
                "Conditions",
            )
        if (level == "Unclear" and (fully_supported or silent_formal) and record["Exclusivity"] != "Required"
                and not stated_heavy_trigger and not is_cohort(record)):
            # Section 6 takes None before Light and Unclear; a silent Formal bid with no H trigger meets it.
            issue(
                "warning",
                "conditions.none_expected",
                "Conditions is Unclear, but Section 6 gives None: no H trigger, Exclusivity not Required, and Due diligence, "
                "Financing and Regulatory meet None's tests (a Formal bid may be silent on them); found "
                f"{record['Formality']!r}, {diligence!r}, {financing!r}, {regulatory!r}, {record['Exclusivity']!r}.",
                "Conditions",
            )
        if (level == "Unclear" and silent_formal_reg_light and record["Exclusivity"] != "Required"
                and not stated_heavy_trigger and not is_cohort(record)):
            # Section 6 steps an otherwise clean silent Formal bid with Regulatory Concern down one notch to Light.
            issue(
                "warning",
                "conditions.light_expected",
                "Conditions is Unclear, but Section 6 gives Light: a Formal bid meeting every None test except "
                "Regulatory Concern lands in Light so Regulatory Concern does not push clean Formal bids into Unclear; found "
                f"{record['Formality']!r}, {diligence!r}, {financing!r}, {regulatory!r}, {record['Exclusivity']!r}.",
                "Conditions",
            )
        if (level == "Light" and diligence not in {"Complete", "Incomplete"}
                and record["Exclusivity"] != "Required" and not silent_formal_reg_light):
            # A warning: Section 6's "only documentation remains" route can be read with diligence Not stated.
            issue(
                "warning",
                "conditions.light_support",
                "Conditions Light needs Due diligence Complete or Incomplete, Exclusivity Required, or a silent Formal bid "
                f"with Regulatory Concern (Section 6); found {diligence!r}.",
                "Conditions",
            )
        if record["Exclusivity"] == "Required" and level == "Unclear" and not is_cohort(record):
            issue("error", "conditions.exclusivity_level",
                  "Required exclusivity makes Conditions at least Light for a single bidder (Section 6).", "Conditions")
        if record["Formality"] == "Unclear" and not is_cohort(record):
            issue(
                "error",
                "bid.formality_unclear",
                "Formality Unclear is only for a cohort row whose members differ; code Formal or Informal (Section 6).",
                "Formality",
            )
        if level == "Heavy" and not HEAVY_TRIGGER_RE.search(after_same):
            issue(
                "warning",
                "conditions.heavy_trigger",
                "A Heavy row's Note should name its trigger ('H1:', 'H2:' or 'H3:').",
                "Note",
            )
        if record["Event"] == "Bid reaffirmed":
            if record["Formality"] != "Formal":
                issue("error", "bid.reaffirmed_formal", f"Bid reaffirmed is Formal (Section 6 route 3); found {record['Formality']!r}.", "Formality")
            if not SAME_AS_RE.match(note):
                issue("error", "bid.reaffirmed_same_as", "Bid reaffirmed is a Same-offer row; its Note begins 'Same as #n' (Section 5).", "Note")

    def check_review_sequences(self, ws: Any, rows: list[tuple[int, dict[str, Any]]]) -> None:
        """Review warnings that compare ledger rows (Section 5, Section 7)."""

        def who(record: dict[str, Any]) -> str:
            return unit_key(record["Who"])

        requests: dict[tuple[Any, str, dt.date], Any] = {}
        for _, record in rows:
            sort_date = as_date(record["Sort date"])
            if record["Event"] in BID_EVENTS and record["Exclusivity"] in {"Requested", "Required"} and sort_date and who(record):
                requests.setdefault((as_integer(record["Process"]), who(record), sort_date), record["#"])
        for excel_row, record in rows:
            if record["Event"] != "Exclusivity changed":
                continue
            bid_number = requests.get((as_integer(record["Process"]), who(record), as_date(record["Sort date"])))
            if bid_number is not None:
                self.add(
                    "warning",
                    "ledger.exclusivity_duplicate",
                    f"Exclusivity changed has the same Who and Sort date as bid row #{bid_number}, which codes an "
                    "exclusivity request; if this row repeats the bid's own request, remove it (Section 5); a grant, "
                    "execution or extension is its own event.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Event",
                )

        def numbered_round(record: dict[str, Any]) -> int | None:
            return None if record["Round"] == "post" else as_integer(record["Round"])

        def day(record: dict[str, Any]) -> dt.date | None:
            return as_date(record["Date to"]) or as_date(record["Sort date"])

        # Section 7: a bidder asked to bid by a due date that has not bid by then exits at the due date.
        due_days: dict[tuple[Any, Any], set[dt.date]] = defaultdict(set)
        for _, record in rows:
            if record["Event"] == "Deadline" and numbered_round(record) is not None and day(record):
                due_days[(as_integer(record["Process"]), numbered_round(record))].add(day(record))
        for excel_row, record in rows:
            key = (as_integer(record["Process"]), numbered_round(record))
            exit_day = day(record)
            if record["Event"] == "Did not submit" and exit_day and due_days.get(key) and exit_day not in due_days[key]:
                self.add(
                    "warning",
                    "exit.did_not_submit_date",
                    f"Did not submit is dated {exit_day:%m/%d/%Y}, but no Deadline row of Process {key[0]} Round "
                    f"{key[1]} falls on that day; a bidder asked to bid by a due date that has not bid by then exits "
                    "at the due date (Section 7).",
                    sheet=ws.title,
                    row=excel_row,
                    column="Date to",
                )

        # Rounds whose Deadline outcome records that the target considered a late bid (Section 4).
        late_bid_rounds: set[tuple[Any, Any]] = set()
        if "Rounds" in self.wb:
            summary = self.wb["Rounds"]
            outcome_column = ROUND_COLUMNS.index("Deadline outcome") + 1
            for summary_row in nonempty_rows(summary, len(ROUND_COLUMNS)):
                outcome = summary.cell(summary_row, outcome_column).value
                if not is_blank(outcome) and "Extended (late bid accepted)" in [
                        part.strip() for part in text(outcome).split(";")]:
                    late_bid_rounds.add((as_integer(summary.cell(summary_row, 1).value),
                                         as_integer(summary.cell(summary_row, 2).value)))

        exited: dict[tuple[Any, str], tuple[Any, Any, int | None]] = {}
        for excel_row, record in rows:
            key = (as_integer(record["Process"]), who(record))
            event = record["Event"]
            if not key[1]:
                continue
            if event in EXIT_EVENTS:
                exited[key] = (record["#"], event, numbered_round(record))
            elif event in {"Re-entered", "Bid", "Bid reaffirmed", "NDA signed", "Bidding group changed"} and key in exited:
                number, exit_event, exit_round = exited.pop(key)
                same_round_late_bid = (event in {"Re-entered", "Bid", "Bid reaffirmed"} and exit_event == "Did not submit"
                                       and exit_round is not None and numbered_round(record) == exit_round)
                if same_round_late_bid and (event == "Re-entered" or (key[0], exit_round) in late_bid_rounds):
                    self.add(
                        "warning",
                        "exit.late_bid_in_round",
                        f"{record['Who']} did not submit at #{number}, and this {event} row follows in the same round"
                        + ("" if event == "Re-entered" else ", whose Deadline outcome includes Extended (late bid accepted)")
                        + "; review the exit against the rules for a late bid (Section 7 closing events; Section 4).",
                        sheet=ws.title,
                        row=excel_row,
                        column="Event",
                    )
                elif event != "Re-entered" and not same_round_late_bid:
                    self.add(
                        "warning",
                        "exit.activity_without_reentry",
                        f"{record['Who']} left at #{number}, and this {event} row follows in the same process "
                        "with no Re-entered between them; add Re-entered if the bidder came back, or review the exit (Section 7).",
                        sheet=ws.title,
                        row=excel_row,
                        column="Event",
                    )

    def check_same_as_and_round_zero(self, ws: Any, rows: list[tuple[int, dict[str, Any]]]) -> None:
        """Checks that compare ledger rows: 'Same as #n' (Section 5) and Round 0 (Section 4)."""

        def who(record: dict[str, Any]) -> str:
            return unit_key(record["Who"])

        by_number = {as_integer(record["#"]): record for _, record in rows if as_integer(record["#"]) is not None}
        for excel_row, record in rows:
            match = SAME_AS_RE.match(text(record["Note"]))
            if not match:
                continue
            target_num = int(match.group(1))
            target, number = by_number.get(target_num), as_integer(record["#"])
            record_process = as_integer(record["Process"])
            problem = None
            if record["Event"] not in BID_EVENTS:
                problem = "only a bid row is a Same-offer row"
            elif target is None or number is None or target_num >= number:
                problem = f"#{target_num} is not an earlier row"
            elif target["Event"] not in BID_EVENTS:
                problem = f"#{target_num} is a {target['Event']!r} row, not a bid row"
            elif as_integer(target["Process"]) != record_process:
                problem = f"#{target_num} is in Process {target['Process']!r}, not Process {record['Process']!r}"
            elif who(target) != who(record):
                problem = f"#{target_num} is {target['Who']!r}'s row, not this bidder's"
            if problem:
                self.add("error", "ledger.same_as", f"'Same as #{target_num}' must point to an earlier bid row with the "
                         f"same Who and Process (Section 5); {problem}.", sheet=ws.title, row=excel_row, column="Note")
                continue
            # Section 5: a return to an older price is a revision. The latest stated price of this bidder in the same
            # process before this row should be the price it copies.
            price = (record["Price low"], record["Price high"])
            later = [(as_integer(r["#"]), (r["Price low"], r["Price high"])) for _, r in rows
                     if r["Event"] in BID_EVENTS and as_integer(r["Process"]) == record_process
                     and who(r) == who(record) and as_integer(r["#"]) is not None
                     and target_num < as_integer(r["#"]) < number
                     and not (is_blank(r["Price low"]) and is_blank(r["Price high"]))]
            latest = max(later, default=None)
            if latest and latest[1] != price:
                self.add("warning", "ledger.same_as_after_revision",
                         f"'Same as #{target_num}' follows #{latest[0]}, a different price from this bidder. "
                         "A return to an older price is a revision (Section 5): make it a Bid row without 'Same as', "
                         f"or check that the offer of #{target_num} still stood.",
                         sheet=ws.title, row=excel_row, column="Note")

        opened: set[int] = set()
        for excel_row, record in rows:
            process = as_integer(record["Process"])
            if record["Event"] == "Round opened" and as_integer(record["Round"]) == 1 and record["Round"] != "post":
                opened.add(process)
            elif (process in opened and as_integer(record["Round"]) == 0 and record["Round"] != "post"
                  and record["Event"] not in EXIT_EVENTS):
                # An exit row carries the round being left (Section 3, Section 4), and the exits an opening causes
                # follow its Round opened row (Section 3, Section 7), so a round-0 bidder's exit may follow round 1's opening.
                self.add("error", "round.zero_after_opening", f"Round 0 is only for rows before round 1 of Process {process} "
                         "opens (Section 4, Section 8); this row follows its Round opened row.", sheet=ws.title, row=excel_row, column="Round")

    def check_ledger(self) -> dict[str, Any]:
        ws = self.wb["Deal ledger"]
        ledger_columns = LEDGER_COLUMNS
        schema_ok = self.check_schema(ws, ledger_columns)
        self.check_presentation(ws, len(ledger_columns))
        if not schema_ok:
            return {
                "rows": [],
                "by_number": {},
                "rounds": defaultdict(list),
                "round_openings": defaultdict(list),
                "trigger_5_rounds": set(),
                "deadlines": Counter(),
                "deadline_rows": defaultdict(list),
                "flags": {},
                "processes": set(),
            }

        columns = {name: index + 1 for index, name in enumerate(ledger_columns)}
        rows = nonempty_rows(ws, len(ledger_columns))
        records: list[dict[str, Any]] = []
        by_number: dict[int, int] = {}
        round_rows: dict[tuple[int, int], list[int]] = defaultdict(list)
        round_openings: dict[tuple[int, int], list[tuple[int, dt.date | None]]] = defaultdict(list)
        trigger_5_rounds: set[tuple[int, int]] = set()
        deadline_counts: Counter[tuple[int, int]] = Counter()
        deadline_rows: dict[tuple[int, int], list[tuple[str, dt.date | None]]] = defaultdict(list)
        flags: dict[int, set[str]] = {}
        processes: set[int] = set()
        closed_processes: set[int] = set()
        open_units: dict[int, dict[str, int | None]] = defaultdict(dict)
        pool_exits: Counter[int] = Counter()
        previous_sort: tuple[dt.date, int] | None = None

        # Section 7: On Merger agreement signed, Who is the signing acquirer, never the target.
        # Section 3: Count is blank on target-side Other material event and Exclusivity changed rows.
        target_names = {"target", "the target", "company", "the company"}
        if "Deal facts" in self.wb:
            facts_sheet = self.wb["Deal facts"]
            for fact_row in nonempty_rows(facts_sheet, len(FACT_COLUMNS)):
                if facts_sheet.cell(fact_row, 1).value == "Target" and unit_key(facts_sheet.cell(fact_row, 2).value):
                    full_target = unit_key(facts_sheet.cell(fact_row, 2).value)
                    target_names.add(full_target)
                    short_target = _TARGET_SUFFIX_RE.sub("", full_target).strip(" .,;:")
                    if short_target:
                        target_names.add(short_target)

        def value(row: int, column: str) -> Any:
            return ws.cell(row, columns[column]).value

        for ordinal, excel_row in enumerate(rows, start=1):
            record = {name: value(excel_row, name) for name in ledger_columns}
            records.append(record)
            row_number = as_integer(record["#"])
            if row_number != ordinal:
                self.add(
                    "error",
                    "ledger.sequence",
                    f"Event number must be {ordinal}; found {record['#']!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="#",
                )
            elif row_number in by_number:
                self.add(
                    "error",
                    "ledger.duplicate_number",
                    f"Duplicate event number {row_number}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="#",
                )
            else:
                by_number[row_number] = excel_row

            if is_blank(record["Who"]):
                self.add(
                    "error",
                    "ledger.who_blank",
                    "Who must never be blank.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Who",
                )

            type_value = record["Type"]
            if not is_blank(type_value) and type_value not in TYPES:
                self.add(
                    "error",
                    "controlled.type",
                    f"Type {type_value!r} is not allowed.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Type",
                )

            event = record["Event"]
            if event not in EVENTS:
                self.add(
                    "error",
                    "controlled.event",
                    f"Event {event!r} is not an allowed label.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Event",
                )
            if event == "Activist" and not str(record["Note"] or "").startswith(("Demands sale", "Sale one option")):
                self.add("warning", "activist.note_prefix",
                         "An Activist Note begins 'Demands sale' or 'Sale one option' (Section 2, Section 3).",
                         sheet=ws.title, row=excel_row, column="Note")

            process = as_integer(record["Process"])
            if process is None or process < 1:
                self.add(
                    "error",
                    "ledger.process",
                    f"Process must be a positive integer; found {record['Process']!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Process",
                )
            else:
                processes.add(process)

            round_value = record["Round"]
            numbered_round = as_integer(round_value)
            if round_value == "post":
                numbered_round = None
            elif numbered_round is None or numbered_round < 0:
                self.add(
                    "error",
                    "ledger.round",
                    f"Round must be a nonnegative integer or 'post'; found {round_value!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Round",
                )

            if process is not None and process >= 1 and numbered_round is not None and numbered_round > 0:
                key = (process, numbered_round)
                round_rows[key].append(excel_row)
                if event == "Round opened":
                    round_openings[key].append((excel_row, as_date(record["Sort date"])))
                    if numbered_round > 1 and TRIGGER_5_RE.search(text(record["Note"])):
                        trigger_5_rounds.add(key)
                if event == "Deadline":
                    deadline_counts[key] += 1
                if event in {"Deadline", "Deadline set", "Deadline revised"}:
                    deadline_rows[key].append((event, as_date(record["Sort date"])))
            elif event == "Round opened":
                self.add(
                    "error",
                    "round.opening_key",
                    "Round opened must carry a positive numbered round.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Round",
                )

            count = record["Count"]
            if not is_blank(count) and (not is_integer(count) or int(count) <= 0):
                self.add(
                    "error",
                    "ledger.count",
                    f"Count must be a positive integer or blank; found {count!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Count",
                )
            if event in NO_BIDDER_COUNT_EVENTS and not is_blank(count):
                self.add(
                    "error",
                    "ledger.count_nonbidder",
                    f"Count must be blank on {event} rows.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Count",
                )
            if event in {"Other material event", "Exclusivity changed"} and not is_blank(count):
                who_key = unit_key(record["Who"])
                if who_key in target_names or (is_blank(type_value) and bool(TARGET_ACTOR_RE.search(who_key))):
                    self.add(
                        "warning",
                        "ledger.count_target_event",
                        f"Count should be blank on target-side {event} rows (Section 3); found {count!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Count",
                    )
            if event in PROCESS_MARKERS:
                target_proc = process if event == "Process terminated" else (process - 1 if process is not None else None)
                proc_units = open_units.get(target_proc, {}) if target_proc is not None else {}
                has_open = bool(proc_units) and (
                    any(c is None for c in proc_units.values())
                    or sum(c for c in proc_units.values() if c is not None) > pool_exits[target_proc]
                )
                if is_blank(count) and target_proc is not None and target_proc not in closed_processes and has_open:
                    self.add(
                        "warning",
                        "ledger.count_marker",
                        f"Count is blank on a {event} row; it holds the number of open participations the marker "
                        "closes, and stays blank only when it closes none (Section 4).",
                        sheet=ws.title,
                        row=excel_row,
                        column="Count",
                    )
                if target_proc is not None:
                    closed_processes.add(target_proc)
                    open_units.pop(target_proc, None)
                    pool_exits.pop(target_proc, None)
            elif process is not None and unit_key(record["Who"]):
                who_key = unit_key(record["Who"])
                c_int = as_integer(count)
                if event in WHOLE_BIDS | {"NDA signed", "Re-entered"} or is_admit_entry(record):
                    open_units[process].setdefault(who_key, c_int)
                elif event in EXIT_EVENTS or (event == "Merger agreement signed" and c_int == 1):
                    if who_key in open_units[process]:
                        open_units[process].pop(who_key)
                    elif c_int is not None and c_int > 0:
                        pool_exits[process] += c_int
            if event in COUNT_REQUIRED_EVENTS and is_blank(count):
                count_note = text(record["Note"])
                if COUNT_QUALIFIER_RE.search(count_note):
                    pass  # a qualified figure keeps its qualifier, with Count blank (Section 2)
                elif COUNT_RANGE_RE.search(count_note) or COUNT_UNKNOWN_RE.search(count_note):
                    self.add(
                        "warning",
                        "ledger.count_range",
                        "Count is blank and the Note gives a numeric range or unknown population; verify the filing "
                        "truly states that range or omits the count rather than an exact integer or qualifier (Section 2).",
                        sheet=ws.title,
                        row=excel_row,
                        column="Count",
                    )
                else:
                    self.add(
                        "error",
                        "ledger.count_bidder",
                        f"Count is required on {event} rows unless the filing states a qualifier, range, or unknown "
                        "count in the Note (e.g., 'Count: more than ten' or 'Count: 10-12') (Section 2, Section 7).",
                        sheet=ws.title,
                        row=excel_row,
                        column="Count",
                    )

            for price_column in ("Price low", "Price high"):
                price = record[price_column]
                if not is_blank(price) and (
                    isinstance(price, bool)
                    or not isinstance(price, (int, float))
                    or not math.isfinite(float(price))
                    or float(price) <= 0
                ):
                    self.add(
                        "error",
                        "bid.price_type",
                        f"{price_column} must be a positive number or blank; found {price!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column=price_column,
                    )
            low, high = record["Price low"], record["Price high"]
            if isinstance(low, (int, float)) and not isinstance(low, bool) and isinstance(high, (int, float)) and not isinstance(high, bool) and low > high:
                self.add(
                    "error",
                    "bid.price_order",
                    f"Price low {low!r} exceeds Price high {high!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Price low",
                )
            if event in BID_EVENTS:
                controlled = [("Formality", FORMALITY), ("Conditions", CONDITIONS), *CONDITION_COLUMNS.items()]
                for field, allowed in controlled:
                    field_value = record[field]
                    if field_value not in allowed:
                        self.add(
                            "error",
                            f"controlled.{field.lower().replace(' ', '_')}",
                            f"{field} must be filled with an allowed value on {event} rows; found {field_value!r}.",
                            sheet=ws.title,
                            row=excel_row,
                            column=field,
                        )
                self.check_bid_terms(ws, excel_row, record)
                if is_blank(low) != is_blank(high):
                    note = text(record["Note"]).lower()
                    if not any(marker in note for marker in ONE_SIDED_PRICE_MARKERS):
                        self.add(
                            "warning",
                            "bid.one_sided_price",
                            "Only one price endpoint is filled, but the Note does not visibly identify a floor or ceiling.",
                            sheet=ws.title,
                            row=excel_row,
                            column="Note",
                        )
            else:
                bid_fields = ("Price low", "Price high", "Formality", "Conditions", *TERM_COLUMNS)
                for field in bid_fields:
                    if not is_blank(record[field]):
                        self.add(
                            "error",
                            "bid.fields_on_nonbid",
                            f"{field} must be blank because {event!r} is not a bid row.",
                            sheet=ws.title,
                            row=excel_row,
                            column=field,
                        )

            exit_reason = record["Exit reason"]
            if event in EXIT_EVENTS:
                if exit_reason not in EXIT_REASONS:
                    self.add(
                        "error",
                        "controlled.exit_reason",
                        f"Exit reason must be filled with an allowed value on {event} rows; found {exit_reason!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Exit reason",
                    )
            elif not is_blank(exit_reason):
                self.add(
                    "error",
                    "ledger.exit_reason_nonexit",
                    "Exit reason is permitted only on exit rows.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Exit reason",
                )

            inferred = record["Inferred"]
            if inferred not in (None, "", "Y"):
                self.add(
                    "error",
                    "controlled.inferred",
                    f"Inferred must be 'Y' or blank; found {inferred!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Inferred",
                )
            if inferred == "Y" and event not in INFERRED_EVENTS:
                self.add(
                    "error",
                    "ledger.inferred_event",
                    f"Inferred = Y marks only an inferred exit, Round opened or Process restarted row (Section 1); "
                    f"this is a {event!r} row. Coding a column is never an inference.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Inferred",
                )
            needs_note = event == "Process restarted" or (event == "Did not submit" and is_cohort(record))
            if inferred == "Y" and needs_note and is_blank(record["Note"]):
                self.add(
                    "warning",
                    "ledger.inference_note",
                    "An inferred Process restarted row gives the last reported acquirer contact in its Note (Section 4), and "
                    "an inferred cohort Did not submit row gives its Count arithmetic (Section 2, Section 7).",
                    sheet=ws.title,
                    row=excel_row,
                    column="Note",
                )

            note_words = word_count(record["Note"])
            if note_words > NOTE_ERROR_WORDS:
                self.add(
                    "error",
                    "ledger.note_length",
                    f"Note has {note_words} words; keep notes concise (target <=40 words, hard limit {NOTE_ERROR_WORDS}).",
                    sheet=ws.title,
                    row=excel_row,
                    column="Note",
                )
            elif note_words > NOTE_WARN_WORDS:
                self.add(
                    "warning",
                    "ledger.note_length",
                    f"Note has {note_words} words; aim for <=40 words.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Note",
                )

            quote_cell = record["Quote and page"]
            parsed_quote = parse_quote_and_page(quote_cell)
            if parsed_quote is None:
                self.add(
                    "error",
                    "quote.format",
                    "Quote and page must end with a p. or pp. printed-page reference.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Quote and page",
                )
            else:
                quote, _ = parsed_quote
                if not quote:
                    self.add(
                        "error",
                        "quote.empty",
                        "The quoted passage is empty.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Quote and page",
                    )
                elif word_count(quote) > 30:
                    self.add(
                        "error",
                        "quote.length",
                        f"Quotation has {word_count(quote)} words; maximum is 30.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Quote and page",
                    )
                if quote and not any(quote in filing_text for filing_text in self.filing_texts):
                    self.add(
                        "error",
                        "quote.not_contiguous_in_filing",
                        "Normalized quotation does not occur as one contiguous passage in the parsed full filing.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Quote and page",
                    )

            flag = record["Flag"]
            if not is_blank(flag):
                flag_ids = parse_flag_ids(flag)
                if flag_ids is None:
                    self.add(
                        "error",
                        "controlled.flag",
                        f"Flag must contain only Question or Review ids such as Q1, R1; found {flag!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Flag",
                    )
                elif row_number is not None:
                    flags[row_number] = flag_ids

            if not is_blank(record["Reviewer note"]):
                self.add(
                    "error",
                    "reviewer_note.not_empty",
                    "Reviewer note must be empty.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Reviewer note",
                )

            parsed_dates: dict[str, dt.date | None] = {}
            for date_column in DATE_COLUMNS:
                date_value = record[date_column]
                parsed = as_date(date_value)
                parsed_dates[date_column] = parsed
                cell = ws.cell(excel_row, columns[date_column])
                if date_column == "Sort date" and is_blank(date_value):
                    self.add(
                        "error",
                        "date.sort_blank",
                        "Sort date must always be filled.",
                        sheet=ws.title,
                        row=excel_row,
                        column=date_column,
                    )
                elif not is_blank(date_value) and parsed is None:
                    self.add(
                        "error",
                        "date.not_excel_date",
                        f"{date_column} must be a real Excel date; found {date_value!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column=date_column,
                    )
                elif parsed is not None:
                    if date_has_time(date_value):
                        self.add(
                            "error",
                            "date.has_time",
                            f"{date_column} contains a time component.",
                            sheet=ws.title,
                            row=excel_row,
                            column=date_column,
                        )
                    if not has_mmddyyyy_format(cell):
                        self.add(
                            "error",
                            "date.format",
                            f"{date_column} must use Excel format MM/DD/YYYY; found {cell.number_format!r}.",
                            sheet=ws.title,
                            row=excel_row,
                            column=date_column,
                        )

            sort_date = parsed_dates["Sort date"]
            date_from = parsed_dates["Date from"]
            date_to = parsed_dates["Date to"]
            if date_from and date_to and date_from > date_to:
                self.add(
                    "error",
                    "date.window_reversed",
                    "Date from is later than Date to.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Date from",
                )
            note_text = text(record["Note"])
            sort_raised_for_order = (
                sort_date is not None
                and previous_sort is not None
                and sort_date == previous_sort[0]
            )
            sort_raised_noted = bool(SORT_RAISED_RE.search(note_text))
            raised_unnoted_warned = False
            when = record["When"]
            if isinstance(when, str) and re.fullmatch(r"\d{2}/\d{2}/\d{4}", when.strip()):
                try:
                    reported_day = dt.datetime.strptime(when.strip(), "%m/%d/%Y").date()
                except ValueError:
                    reported_day = None
                for date_column in DATE_COLUMNS:
                    if reported_day and parsed_dates[date_column] not in (None, reported_day):
                        if date_column == "Sort date" and sort_date and sort_date > reported_day and sort_raised_for_order:
                            if not sort_raised_noted:
                                raised_unnoted_warned = True
                                self.add(
                                    "warning",
                                    "date.sort_raised_unnoted",
                                    f"Sort date equals the prior row to preserve order above {when.strip()}; note briefly that Sort date was raised for order.",
                                    sheet=ws.title,
                                    row=excel_row,
                                    column="Note",
                                )
                            continue
                        self.add(
                            "error",
                            "date.exact_day_mismatch",
                            f"When reports the day {when.strip()}, so {date_column} must equal it.",
                            sheet=ws.title,
                            row=excel_row,
                            column=date_column,
                        )
            if sort_date and date_from and sort_date < date_from:
                self.add(
                    "error",
                    "date.sort_outside_window",
                    "Sort date falls before Date from.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Sort date",
                )
            if sort_date and date_to and sort_date > date_to:
                if sort_raised_for_order:
                    if not sort_raised_noted and not raised_unnoted_warned:
                        self.add(
                            "warning",
                            "date.sort_raised_unnoted",
                            "Sort date equals the prior row to preserve order above Date to; note briefly that Sort date was raised for order.",
                            sheet=ws.title,
                            row=excel_row,
                            column="Note",
                        )
                else:
                    self.add(
                        "error",
                        "date.sort_outside_window",
                        "Sort date falls after Date to.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Sort date",
                    )
            if sort_date and previous_sort and sort_date < previous_sort[0]:
                self.add(
                    "error",
                    "date.sort_decreases",
                    f"Sort date {sort_date:%m/%d/%Y} is earlier than the prior populated row's "
                    f"{previous_sort[0]:%m/%d/%Y} (Excel row {previous_sort[1]}).",
                    sheet=ws.title,
                    row=excel_row,
                    column="Sort date",
                )
            if sort_date:
                previous_sort = (sort_date, excel_row)

        # Section 7: on Merger agreement signed, Count is 1 for a whole-company signer, otherwise blank. Only the
        # signer's bid rows are compared; who is live at signing is not reconstructed.
        bid_events_of: dict[str, set[str]] = defaultdict(set)
        for record in records:
            if record["Event"] in BID_EVENTS and unit_key(record["Who"]):
                bid_events_of[unit_key(record["Who"])].add(record["Event"])
        for excel_row, record in zip(rows, records):
            if record["Event"] != "Merger agreement signed":
                continue
            signer = unit_key(record["Who"])
            if signer in target_names:
                self.add("warning", "ledger.signing_who",
                         "On Merger agreement signed, Who is the signing acquirer, not the target (Section 7).",
                         sheet=ws.title, row=excel_row, column="Who")
            count, signer_bids = record["Count"], bid_events_of.get(signer, set())
            if not is_blank(count) and as_integer(count) != 1:
                self.add("error", "ledger.count_signing",
                         f"Count on Merger agreement signed is 1 or blank (Section 7); found {count!r}.",
                         sheet=ws.title, row=excel_row, column="Count")
            elif is_blank(count) and signer_bids & {"Bid", "Bid reaffirmed"}:
                self.add("warning", "ledger.count_signing_scope",
                         "Count is blank, but the signer has a whole-company Bid row; a whole-company signer has "
                         "Count 1 (Section 7).", sheet=ws.title, row=excel_row, column="Count")
            elif as_integer(count) == 1 and signer_bids == {"Other-scope bid"}:
                self.add("warning", "ledger.count_signing_scope",
                         "Count is 1, but every bid row of the signer is an Other-scope bid; a signer outside the "
                         "whole-company contest has blank Count (Section 7).", sheet=ws.title, row=excel_row, column="Count")

        self.check_review_sequences(ws, list(zip(rows, records)))
        self.check_same_as_and_round_zero(ws, list(zip(rows, records)))

        expected_processes = list(range(1, max(processes) + 1)) if processes else []
        if sorted(processes) != expected_processes:
            self.add(
                "error",
                "ledger.process_sequence",
                f"Processes must be consecutive from 1; found {sorted(processes)}.",
                sheet=ws.title,
            )
        for process in sorted(processes):
            used = sorted(round_number for proc, round_number in round_rows if proc == process)
            if used and used != list(range(1, max(used) + 1)):
                self.add(
                    "error",
                    "round.sequence",
                    f"Numbered rounds for Process {process} must be consecutive from 1; found {used}.",
                    sheet=ws.title,
                )
        for key, key_rows in round_rows.items():
            openings = round_openings.get(key, [])
            if len(openings) != 1:
                self.add(
                    "error",
                    "round.opening_count",
                    f"Process {key[0]} Round {key[1]} has {len(openings)} Round opened rows; expected exactly one.",
                    sheet=ws.title,
                    row=key_rows[0],
                    column="Event",
                )
            elif openings[0][0] != min(key_rows):
                self.add(
                    "error",
                    "round.opening_order",
                    f"Round opened is not the first ledger row assigned to Process {key[0]} Round {key[1]}.",
                    sheet=ws.title,
                    row=openings[0][0],
                    column="Event",
                )

        return {
            "rows": rows,
            "records": records,
            "by_number": by_number,
            "rounds": round_rows,
            "round_openings": round_openings,
            "trigger_5_rounds": trigger_5_rounds,
            "deadlines": deadline_counts,
            "deadline_rows": deadline_rows,
            "flags": flags,
            "processes": processes,
        }

    def check_rounds(self, ledger: dict[str, Any]) -> None:
        ws = self.wb["Rounds"]
        schema_ok = self.check_schema(ws, ROUND_COLUMNS)
        self.check_presentation(ws, len(ROUND_COLUMNS))
        if not schema_ok:
            return

        rows = nonempty_rows(ws, len(ROUND_COLUMNS))
        keys: list[tuple[int, int]] = []
        opened: dict[tuple[int, int], tuple[int, dt.date | None]] = {}

        def none_stated(text: str) -> bool:
            # Compared by prefix, so "none stated (…)" still reads as no due date.
            return text.lower().startswith("none stated")

        for excel_row in rows:
            values = {name: ws.cell(excel_row, col + 1).value for col, name in enumerate(ROUND_COLUMNS)}
            process, round_number = as_integer(values["Process"]), as_integer(values["Round"])
            if process is None or process < 1 or round_number is None or round_number < 1:
                self.add(
                    "error",
                    "rounds.key",
                    f"Process and Round must be positive integers; found {values['Process']!r}, {values['Round']!r}.",
                    sheet=ws.title,
                    row=excel_row,
                )
                continue
            key = (process, round_number)
            keys.append(key)
            if round_number > 1 and TRIGGER_5_RE.search(text(values["How opened"])):
                ledger.setdefault("trigger_5_rounds", set()).add(key)
            if key in opened:
                self.add(
                    "error",
                    "rounds.duplicate",
                    f"Duplicate Process {process} Round {round_number} summary row.",
                    sheet=ws.title,
                    row=excel_row,
                )

            for field in ROUND_COLUMNS[2:]:
                if field == "Deadline outcome":
                    # Future or superseded deadlines can leave this cell blank;
                    # validate it against the reached Deadline rows below.
                    continue
                if is_blank(values[field]):
                    self.add(
                        "error",
                        "rounds.required",
                        f"{field} must be filled on every Rounds row.",
                        sheet=ws.title,
                        row=excel_row,
                        column=field,
                    )

            opened_date = as_date(values["Opened"])
            opened[key] = (excel_row, opened_date)
            opened_cell = ws.cell(excel_row, ROUND_COLUMNS.index("Opened") + 1)
            if opened_date is None and not is_blank(values["Opened"]):
                self.add(
                    "error",
                    "rounds.opened_type",
                    f"Opened must be a real Excel date; found {values['Opened']!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Opened",
                )
            elif opened_date is not None and not has_mmddyyyy_format(opened_cell):
                self.add(
                    "error",
                    "date.format",
                    f"Opened must use Excel format MM/DD/YYYY; found {opened_cell.number_format!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Opened",
                )

            if values["Finality"] not in FINALITY:
                self.add(
                    "error",
                    "controlled.finality",
                    f"Finality {values['Finality']!r} is not allowed.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Finality",
                )

            due_dates = text(values["Due dates"])
            outcome = text(values["Deadline outcome"])
            deadline_count = ledger["deadlines"].get(key, 0)
            if outcome == "No deadline stated":
                if due_dates and not none_stated(due_dates):
                    self.add(
                        "error",
                        "rounds.no_deadline_pair",
                        "Deadline outcome is 'No deadline stated' but Due dates is not 'none stated'.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Due dates",
                    )
                if deadline_count:
                    self.add(
                        "error",
                        "rounds.deadline_count",
                        f"Rounds says no deadline, but the ledger has {deadline_count} Deadline row(s) for this round.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Deadline outcome",
                    )
            elif outcome:
                outcomes = [part.strip() for part in outcome.split(";")]
                bad = [part for part in outcomes if part not in DEADLINE_OUTCOMES]
                if bad:
                    self.add(
                        "error",
                        "controlled.deadline_outcome",
                        f"Unallowed deadline outcome value(s): {bad!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Deadline outcome",
                    )
                if deadline_count != len(outcomes):
                    self.add(
                        "error",
                        "rounds.deadline_count",
                        f"Ledger has {deadline_count} Deadline row(s), but Rounds lists {len(outcomes)} outcome(s).",
                        sheet=ws.title,
                        row=excel_row,
                        column="Deadline outcome",
                    )
                else:
                    # Outcomes follow the round's Deadline rows in ledger order.
                    round_rows = ledger["deadline_rows"].get(key, [])
                    reached = [day for event, day in round_rows if event == "Deadline"]
                    new_dates = [day for event, day in round_rows if event != "Deadline" and day]
                    for position, (part, day) in enumerate(zip(outcomes, reached, strict=True), start=1):
                        if part == "Extended" and day and not any(new_day >= day for new_day in new_dates):
                            self.add(
                                "warning",
                                "rounds.extended_without_new_date",
                                f"Outcome {position} is Extended, but the ledger has no Deadline set or Deadline revised "
                                f"row in this round on or after that deadline ({day:%m/%d/%Y}); record the new due date "
                                "or review the outcome (Section 4).",
                                sheet=ws.title,
                                row=excel_row,
                                column="Deadline outcome",
                            )
                        elif (part in ("Passed without action", "Enforced") and day
                              and any(new_day >= day for new_day in new_dates)
                              and any(later and later > day for later in reached[position:])):
                            self.add(
                                "warning",
                                "rounds.new_date_not_extended",
                                f"Outcome {position} is {part}, but the ledger sets a later due date in this round on or "
                                f"after that deadline ({day:%m/%d/%Y}) and reaches it; check whether the outcome is "
                                "Extended (Section 4).",
                                sheet=ws.title,
                                row=excel_row,
                                column="Deadline outcome",
                            )
            elif deadline_count:
                self.add(
                    "error",
                    "rounds.deadline_count",
                    f"Ledger has {deadline_count} Deadline row(s), but Deadline outcome is blank.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Deadline outcome",
                )
            elif none_stated(due_dates):
                self.add(
                    "error",
                    "rounds.no_deadline_pair",
                    "Due dates is 'none stated', so Deadline outcome must be 'No deadline stated'.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Deadline outcome",
                )

        if keys != sorted(keys):
            self.add(
                "error",
                "rounds.order",
                "Rounds rows must be ordered by Process and Round.",
                sheet=ws.title,
            )
        ledger_keys = set(ledger["rounds"])
        sheet_keys = set(keys)
        for key in sorted(ledger_keys - sheet_keys):
            self.add(
                "error",
                "rounds.missing_summary",
                f"Process {key[0]} Round {key[1]} appears in the ledger but not in Rounds.",
                sheet=ws.title,
            )
        for key in sorted(sheet_keys - ledger_keys):
            row = opened[key][0] if key in opened else None
            self.add(
                "error",
                "rounds.orphan_summary",
                f"Process {key[0]} Round {key[1]} appears in Rounds but not in the ledger.",
                sheet=ws.title,
                row=row,
            )
        for key in sorted(ledger_keys & sheet_keys):
            ledger_openings = ledger["round_openings"].get(key, [])
            if len(ledger_openings) == 1 and key in opened:
                ledger_date = ledger_openings[0][1]
                summary_date = opened[key][1]
                if ledger_date is not None and summary_date is not None and ledger_date != summary_date:
                    self.add(
                        "error",
                        "rounds.opened_mismatch",
                        f"Opened {summary_date:%m/%d/%Y} does not equal the Round opened row's Sort date "
                        f"{ledger_date:%m/%d/%Y}.",
                        sheet=ws.title,
                        row=opened[key][0],
                        column="Opened",
                    )

    def check_questions(self, ledger: dict[str, Any]) -> None:
        ws = self.wb["Questions"]
        schema_ok = self.check_schema(ws, QUESTION_COLUMNS)
        self.check_presentation(ws, len(QUESTION_COLUMNS))
        if not schema_ok:
            return

        rows = nonempty_rows(ws, len(QUESTION_COLUMNS))
        review_rows: dict[str, int] = {}
        marker_rows = {
            as_integer(record["#"]) for record in ledger.get("records", [])
            if record.get("Event") in PROCESS_MARKERS and as_integer(record.get("#")) is not None
        }
        process_question: int | None = None
        q_count = r_count = 0
        for excel_row in rows:
            values = {name: ws.cell(excel_row, col + 1).value for col, name in enumerate(QUESTION_COLUMNS)}
            qid = str(values["Q"]).strip() if not is_blank(values["Q"]) else ""
            is_review = qid.startswith("R")
            if is_review:
                r_count += 1
            else:
                q_count += 1
            expected = f"R{r_count}" if is_review else f"Q{q_count}"
            if qid != expected:
                self.add(
                    "error",
                    "questions.sequence",
                    f"Question id must be {expected}; found {values['Q']!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Q",
                )
            if qid in review_rows:
                self.add(
                    "error",
                    "questions.duplicate",
                    f"Duplicate question id {qid!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Q",
                )
            elif REVIEW_ID_RE.fullmatch(qid):
                review_rows[qid] = excel_row

            required_fields = QUESTION_COLUMNS[1:-1] if not is_review else QUESTION_COLUMNS[1:-2]
            for field in required_fields:
                if is_blank(values[field]):
                    self.add(
                        "error",
                        "questions.required",
                        f"{field} must be filled.",
                        sheet=ws.title,
                        row=excel_row,
                        column=field,
                    )
            if not is_blank(values["Reviewer note"]):
                self.add(
                    "error",
                    "reviewer_note.not_empty",
                    "Reviewer note must be empty.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Reviewer note",
                )

            refs, parseable = parse_affected_rows(values["Rows affected"])
            if not is_review and not is_blank(values["Rows affected"]) and not parseable:
                self.add(
                    "warning",
                    "questions.rows_unparsed",
                    "Rows affected is narrative/global, so its row links could not be checked mechanically.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Rows affected",
                )
            for ref in sorted(refs):
                if ref not in ledger["by_number"]:
                    self.add(
                        "error",
                        "questions.unknown_row",
                        f"Rows affected cites nonexistent ledger row #{ref}.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Rows affected",
                    )
                elif qid not in ledger["flags"].get(ref, set()):
                    self.add(
                        "warning",
                        "questions.flag_mismatch",
                        f"Rows affected cites #{ref}, but that ledger row's focused Flag does not include {qid!r}.",
                        sheet=ws.title,
                        row=excel_row,
                        column="Rows affected",
                    )

            if not is_review and process_question is None and is_process_question(values["Question"], values["Rows affected"], marker_rows):
                process_question = excel_row

        for row_number, qids in ledger["flags"].items():
            excel_row = ledger["by_number"].get(row_number)
            for qid in sorted(qids):
                if qid not in review_rows:
                    self.add(
                        "error",
                        "questions.unknown_flag",
                        f"Flag {qid} has no Questions row.",
                        sheet="Deal ledger",
                        row=excel_row,
                        column="Flag",
                    )

        counted = q_count - (process_question is not None)
        if counted > QUESTION_CAP:
            self.add(
                "warning",
                "questions.count",
                f"{counted} Questions besides the process Question; raise at most {QUESTION_CAP} (Section 8).",
                sheet=ws.title,
            )
        inferred_openings = [record.get("#") for record in ledger.get("records", [])
                             if record.get("Event") == "Round opened" and record.get("Inferred") == "Y"]
        trigger_5_rounds = sorted(ledger.get("trigger_5_rounds", set()))
        reasons = (
            (["the ledger has more than one process"] if len(ledger["processes"]) > 1 else [])
            + ([f"a round opened under Trigger 5 ({', '.join(f'Process {p} Round {r}' for p, r in trigger_5_rounds)})"]
               if trigger_5_rounds else [])
            + ([f"a round opened by inference (#{', #'.join(str(n) for n in inferred_openings)})"]
               if inferred_openings else [])
        )
        if reasons and process_question is None:
            because = " and ".join(reasons)
            self.add(
                "warning",
                "questions.process_missing",
                f"{because[0].upper() + because[1:]}, but no Question is recognisably the process Question "
                "(its Question begins 'Process:' or its Rows affected cites a Process terminated or restarted row) (Section 8).",
                sheet=ws.title,
            )

    def check_facts(self, ledger: dict[str, Any]) -> None:
        ws = self.wb["Deal facts"]
        schema_ok = self.check_schema(ws, FACT_COLUMNS)
        self.check_presentation(ws, len(FACT_COLUMNS))
        if not schema_ok:
            return

        rows = nonempty_rows(ws, len(FACT_COLUMNS))
        field_options = FACT_FIELD_OPTIONS
        actual_fields = [ws.cell(row, 1).value for row in rows]
        fields_match = len(actual_fields) == len(field_options) and all(
            actual in allowed for actual, allowed in zip(actual_fields, field_options, strict=True)
        )
        if not fields_match:
            self.add(
                "error",
                "facts.fields",
                f"Deal facts fields must appear exactly in the prescribed order; found {actual_fields!r}.",
                sheet=ws.title,
                row=rows[0] if rows else 2,
                column="Field",
            )
        values: dict[str, Any] = {}
        for excel_row in rows:
            field = ws.cell(excel_row, 1).value
            value = ws.cell(excel_row, 2).value
            if isinstance(field, str):
                values[field] = value
            if is_blank(value):
                self.add(
                    "error",
                    "facts.value_blank",
                    f"Value is blank for field {field!r}.",
                    sheet=ws.title,
                    row=excel_row,
                    column="Value",
                )

        acquirer_type = values.get("Acquirer type")
        if not is_blank(acquirer_type) and not starts_with_canonical(acquirer_type, TYPES):
            self.add(
                "error",
                "controlled.acquirer_type",
                f"Acquirer type {acquirer_type!r} is not allowed.",
                sheet=ws.title,
                row=self._fact_row(rows, ws, "Acquirer type"),
                column="Value",
            )
        initiation = values.get("Initiation")
        if not is_blank(initiation) and not starts_with_canonical(initiation, INITIATION):
            self.add(
                "error",
                "controlled.initiation",
                f"Initiation {initiation!r} is not allowed.",
                sheet=ws.title,
                row=self._fact_row(rows, ws, "Initiation"),
                column="Value",
            )
        elif not is_blank(initiation) and starts_with_canonical(initiation, {"activist-influenced"}):
            ledger_rows = [record for record in ledger.get("records", []) if as_integer(record.get("Process")) == 1]
            first_target = first_target_step(ledger_rows)
            if not any(i < first_target and record.get("Event") == "Activist"
                       and str(record.get("Note") or "").startswith("Demands sale")
                       for i, record in enumerate(ledger_rows)):
                self.add("error", "initiation.activist_support",
                         "Activist-influenced needs a 'Demands sale' Activist row before the target's first sale step (Section 8).",
                         sheet=ws.title, row=self._fact_row(rows, ws, "Initiation"), column="Value")
        process_count = values.get("Number of processes")
        expected_process_count = len(ledger["processes"])
        parsed_process_count = as_integer_or_text(process_count)
        if not is_blank(process_count) and parsed_process_count != expected_process_count:
            self.add(
                "error",
                "facts.process_count",
                f"Number of processes must equal the ledger's {expected_process_count}; found {process_count!r}.",
                sheet=ws.title,
                row=self._fact_row(rows, ws, "Number of processes"),
                column="Value",
            )
        auction = text(values.get("Auction screen"))
        auction_body = re.sub(r"\(\s*process\s*\d+\s*\)", "", auction, flags=re.IGNORECASE)
        if auction and (re.match(r"^(Met|Not met)(?:\b|:)", auction) is None or re.search(r"\b\d+\b", auction_body) is None):
            self.add(
                "error",
                "facts.auction_screen",
                "Auction screen entries start with Met or Not met and give the number of parties (Section 2), "
                "for example 'Met (process 1): 3 parties'.",
                sheet=ws.title,
                row=self._fact_row(rows, ws, "Auction screen"),
                column="Value",
            )
        whole_company_field = next((field for field in WHOLE_COMPANY_FIELDS if field in values), None)
        whole_company = text(values.get(whole_company_field)) if whole_company_field else ""
        if whole_company and not starts_with_canonical(whole_company, {"Yes", "No"}):
            self.add(
                "error",
                "facts.whole_company_bids",
                "Whole-company bids must be 'Yes', or start with 'No' and say what was bid for.",
                sheet=ws.title,
                row=self._fact_row(rows, ws, whole_company_field),
                column="Value",
            )

    @staticmethod
    def _fact_row(rows: list[int], ws: Any, field: str) -> int | None:
        return next((row for row in rows if ws.cell(row, 1).value == field), None)

    def run(self) -> dict[str, Any]:
        if self.load_inputs():
            try:
                actual_sheets = self.wb.sheetnames
                if actual_sheets not in (SHEETS, [*SHEETS, "Source"]):
                    self.add(
                        "error",
                        "schema.sheets",
                        f"Workbook must contain {SHEETS!r} in that order (with an optional trailing 'Source' sheet); found {actual_sheets!r}.",
                    )
                available = set(actual_sheets)
                ledger: dict[str, Any] = {
                    "rows": [],
                    "by_number": {},
                    "rounds": defaultdict(list),
                    "round_openings": defaultdict(list),
                    "trigger_5_rounds": set(),
                    "deadlines": Counter(),
                    "deadline_rows": defaultdict(list),
                    "flags": {},
                    "processes": set(),
                }
                if "Deal ledger" in available:
                    ledger = self.check_ledger()
                if "Rounds" in available:
                    self.check_rounds(ledger)
                if "Questions" in available:
                    self.check_questions(ledger)
                if "Deal facts" in available:
                    self.check_facts(ledger)
            finally:
                if self.wb is not None:
                    self.wb.close()

        counts = Counter(issue["severity"] for issue in self.issues)
        if self.fatal:
            status = "error"
        elif counts["error"]:
            status = "fail"
        elif counts["warning"]:
            status = "pass_with_warnings"
        else:
            status = "pass"
        return {
            "checker": "lean-mechanical",
            "checker_version": CHECKER_VERSION,
            "checker_revision": CHECKER_REVISION,
            "ledger_schema": LEDGER_SCHEMA,
            "workbook": str(self.workbook_path),
            "filing": str(self.filing_path),
            "status": status,
            "scope_note": (
                "Mechanical checks only. Quote occurrence proves source occurrence, not semantic support. "
                "No bidder-population arithmetic or substantive extraction grading is performed."
            ),
            "summary": {
                "errors": counts["error"],
                "warnings": counts["warning"],
                "total_issues": len(self.issues),
            },
            "issues": [{**issue, "basis": "mechanical"} for issue in self.issues],
        }


def format_markdown(report: dict[str, Any]) -> str:
    """Format a checker report as plain-text numbered findings for a revision pass."""
    order = {"error": 0, "warning": 1}
    issues = sorted(report["issues"], key=lambda i: order.get(i.get("severity", ""), 9))
    checker = f"Checker {report['checker_version']}" if report.get("checker_version") else "Checker version not recorded"
    rules = f"{report['ledger_schema']} ledger rules" if report.get("ledger_schema") else "ledger rules not recorded"
    lines = [
        f"# Checker findings ({checker}; {rules})",
        "",
        f"{len(issues)} finding(s). Numbered for reference in revision_notes.md.",
        "",
    ]
    for n, issue in enumerate(issues, 1):
        where = issue.get("sheet") or ""
        if issue.get("row"):
            where += f", row {issue['row']}"
        if issue.get("column"):
            where += f", column {issue['column']}"
        basis = "mechanical error" if issue.get("severity") == "error" else "mechanical review lead"
        prefix = f"{where}: " if where else ""
        lines.append(f"{n}. [{issue.get('severity')}; {basis}] {prefix}{issue['message']}")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", required=True, type=Path, help="Workbook to check")
    parser.add_argument("--filing", required=True, type=Path, help="Full SEC filing in HTML")
    parser.add_argument("--output", required=True, type=Path, help="JSON report path")
    parser.add_argument("--markdown", type=Path, help="Optional plain-text findings path for a revision pass")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    checker = LeanChecker(args.workbook, args.filing)
    report = checker.run()
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.markdown:
            args.markdown.parent.mkdir(parents=True, exist_ok=True)
            args.markdown.write_text(format_markdown(report), encoding="utf-8")
    except Exception as exc:
        print(f"Could not write report: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(
        f"{report['status']}: {report['summary']['errors']} error(s), "
        f"{report['summary']['warnings']} warning(s)"
        + f"; report={args.output}"
    )
    if report["status"] == "error":
        return 2
    return 1 if report["summary"]["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
