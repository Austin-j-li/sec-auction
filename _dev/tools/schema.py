"""Canonical Version 1 deal-ledger schema constants and pure cell helpers."""

from __future__ import annotations

import datetime as dt
import math
import re
import unicodedata
from collections import defaultdict
from typing import Any


LEDGER_SCHEMA = "Version 1"

LEDGER_SHEET = "Deal ledger"
ROUNDS_SHEET = "Rounds"
QUESTIONS_SHEET = "Questions"
FACTS_SHEET = "Deal facts"
SHEETS = [LEDGER_SHEET, ROUNDS_SHEET, QUESTIONS_SHEET, FACTS_SHEET]

LEDGER_COLUMNS = [
    "#",
    "When",
    "Who",
    "Type",
    "Event",
    "Process",
    "Round",
    "Price low",
    "Price high",
    "Stock %",
    "CVR/earnout",
    "CVR/earnout value",
    "Formality",
    "Conditions",
    "Due diligence",
    "Financing",
    "Regulatory",
    "Antitrust",
    "Exclusivity",
    "Count",
    "Exit reason",
    "Inferred",
    "Note",
    "Quote and page",
    "Flag",
    "Reviewer note",
    "Sort date",
    "Date from",
    "Date to",
]

ROUND_COLUMNS = [
    "Process",
    "Round",
    "Opened",
    "How opened",
    "Who was in",
    "Due dates",
    "Deadline outcome",
    "Finality",
    "Bids received",
    "How it ended",
]

QUESTION_COLUMNS = [
    "Q",
    "Question",
    "Recommended answer",
    "Why, with page",
    "Rows affected",
    "What changes if answered differently",
    "Reviewer note",
]

FACT_COLUMNS = ["Field", "Value"]

FACT_FIELDS = [
    "Target",
    "Acquirer",
    "Acquirer type",
    "Agreed price and consideration",
    "Merger agreement signed",
    "Merger announced",
    "Filing type and date",
    "Background pages",
    "Initiation",
    "Number of processes",
    "Earlier approaches",
    "Auction screen",
    "Whole-company bids",
    "Currency and units of bid prices",
    "Target financial advisers",
    "Target legal advisers",
    "Account",
]
ACCOUNT_FIELDS = {"Account", "Account (five or six plain sentences)"}
EARLIER_APPROACHES_FIELDS = {
    "Earlier approaches",
    "Earlier approaches (E5)",
    "Earlier approaches (E5; \u201cNone reported\u201d if none)",
    'Earlier approaches (E5; "None reported" if none)',
}
WHOLE_COMPANY_FIELDS = {
    "Whole-company bids",
    "Whole-company bids (Yes, or No with what was bid for)",
}
FACT_FIELD_OPTIONS = [{field} for field in FACT_FIELDS]
FACT_FIELD_OPTIONS[10] = EARLIER_APPROACHES_FIELDS
FACT_FIELD_OPTIONS[12] = WHOLE_COMPANY_FIELDS
FACT_FIELD_OPTIONS[16] = ACCOUNT_FIELDS

DATE_COLUMNS = ("Sort date", "Date from", "Date to")

EVENTS = {
    "Target interest",
    "Bidder interest",
    "Target sale decision",
    "Activist",
    "Adviser",
    "Adviser ended",
    "Contact",
    "NDA signed",
    "Round opened",
    "Deadline set",
    "Deadline revised",
    "Deadline",
    "Exclusivity changed",
    "Other material event",
    "Bid",
    "Bid reaffirmed",
    "Other-scope bid",
    "Bidding group changed",
    "Dropped by target",
    "Withdrew",
    "Did not submit",
    "Not selected at signing",
    "Re-entered",
    "Sale process announced",
    "Bid announced",
    "Merger announced",
    "Merger agreement signed",
    "Go-shop changed",
    "Process terminated",
    "Process restarted",
}

TYPES = {"Strategic", "Financial", "Mixed", "Unknown"}
WHOLE_BIDS = {"Bid", "Bid reaffirmed"}
BID_EVENTS = WHOLE_BIDS | {"Other-scope bid"}
EXIT_EVENTS = {
    "Dropped by target",
    "Withdrew",
    "Did not submit",
    "Not selected at signing",
}
NO_BIDDER_COUNT_EVENTS = {
    "Target sale decision",
    "Activist",
    "Adviser",
    "Adviser ended",
    "Round opened",
    "Deadline set",
    "Deadline revised",
    "Deadline",
    "Sale process announced",
    "Bid announced",
    "Merger announced",
    "Go-shop changed",
}
PROCESS_MARKERS = {"Process terminated", "Process restarted"}
# Inferred = Y marks only these row events (Section 1, Section 8).
INFERRED_EVENTS = EXIT_EVENTS | {"Round opened", "Process restarted"}
INITIATION_EVENTS = {
    "Target interest": "target-led",
    "Target sale decision": "target-led",
    "Bidder interest": "bidder-led",
    "Bid": "bidder-led",
    "Activist": "activist-influenced",
}

FORMALITY = {"Formal", "Informal", "Unclear"}
CONDITIONS = {"None", "Light", "Heavy", "Unclear"}
STOCK_CODES = {"Part stock", "Not stated", "Varies"}
STOCK_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-\u2013]\s*(\d+(?:\.\d+)?)")
MARKER = {"Y"}  # Section 8 cols 11 and 18: Y or blank; a cohort split goes in the Note.
DUE_DILIGENCE = {"Complete", "Incomplete", "Not begun", "Not stated", "Varies"}
FINANCING = {"Not needed", "Committed", "Contingent", "Not stated", "Varies"}
REGULATORY = {"No concern", "Concern", "Not stated", "Varies"}
EXCLUSIVITY = {"Required", "Requested", "Not stated", "Varies"}
CONDITION_COLUMNS = {
    "Due diligence": DUE_DILIGENCE,
    "Financing": FINANCING,
    "Regulatory": REGULATORY,
    "Exclusivity": EXCLUSIVITY,
}
TERM_COLUMNS = (
    "Stock %",
    "CVR/earnout",
    "CVR/earnout value",
    "Due diligence",
    "Financing",
    "Regulatory",
    "Antitrust",
    "Exclusivity",
)
EXIT_REASONS = {
    "Value below market price",
    "Value at or below market price",
    "Value below earlier offer",
    "Value at earlier offer",
    "Would not improve earlier offer",
    "Lower offer than rivals",
    "Terms or process",
    "Other stated reason",
    "Not stated",
}
FINALITY = {"Announced as final", "Inferred final", "Not final"}
INITIATION = {"target-led", "bidder-led", "activist-influenced", "mixed"}
DEADLINE_OUTCOMES = {
    "Enforced",
    "Extended",
    "Extended (late bid accepted)",
    "Passed without action",
    "Unclear",
}
NO_DEADLINE = "No deadline stated"

# Leading integer >= 2 (not an ordinal like "21st") or plural/collective bidder noun.
# Only consulted when Count is blank (exact Count == 1 is never a cohort).
COHORT_WHO_RE = re.compile(
    r"^\s*(?:[2-9]|\d{2,})\b(?!\s*(?:st|nd|rd|th)\b)"
    r"|\b(?:parties|bidders|signers|others|participants|buyers|sponsors|firms|companies|"
    r"acquirers|investors|recipients|members|cohort|group\s+of)\b",
    re.IGNORECASE,
)
SAME_AS_RE = re.compile(r"^\s*Same as #\s*(\d+)\b\.?\s*", re.IGNORECASE)
# The filing's own words may stand in quotation marks: Count: "several parties".
COUNT_QUALIFIER_RE = re.compile(
    r"\bCount:\s*[\"\u201c\u2018']?(?:at least|more than|over|at most|up to|fewer than|less than|approximately|about|"
    r"around|nearly|some|several)\b",
    re.IGNORECASE,
)
COUNT_UNKNOWN_RE = re.compile(r"\bCount:\s*[\"\u201c\u2018']?(?:unknown|not stated)\b", re.IGNORECASE)
COUNT_RANGE_RE = re.compile(
    r"\bCount:\s*[\"\u201c\u2018']?(?:between\s+\d+\s+and\s+\d+|\d+\s*(?:[-\u2013\u2014]|to)\s*\d+)\b",
    re.IGNORECASE,
)
ADMIT_NOTE_RE = re.compile(r"^(?:admit(?:s|ted)?|admission)\b", re.IGNORECASE)
ADMIT_REFUSED_RE = re.compile(
    r"^admission[^.;:]*\b(?:refus(?:ed|es|ing)|den(?:ied|ies|ying)|declin(?:ed|es|ing)|reject(?:ed|s|ing))\b",
    re.IGNORECASE,
)

# Split into length-changing cleanup (nbsp/soft hyphen) and 1-to-1 punctuation folding so
# cockpit/data.py can preserve display characters and exact highlight offsets.
_SPACE_AND_INVISIBLE_TRANS = str.maketrans({
    "\u00a0": " ",
    "\u00ad": "",
})
_PUNCT_TRANS = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
})


def choice_lists() -> dict[str, list[str]]:
    """The editor's controlled values for the current ledger format."""
    return {
        "Type": sorted(TYPES),
        "Event": sorted(EVENTS),
        "Formality": sorted(FORMALITY),
        "Conditions": sorted(CONDITIONS),
        "Exit reason": sorted(EXIT_REASONS),
        "Finality": sorted(FINALITY),
        "Deadline outcome": sorted(DEADLINE_OUTCOMES | {NO_DEADLINE}),
        "Initiation": sorted(INITIATION),
        "CVR/earnout": sorted(MARKER),
        "Antitrust": sorted(MARKER),
        **{field: sorted(values) for field, values in CONDITION_COLUMNS.items()},
    }


def strip_invisible(value: str) -> str:
    """Apply NFC, map NBSP to space, and strip soft hyphens."""
    return unicodedata.normalize("NFC", value).translate(_SPACE_AND_INVISIBLE_TRANS)


def fold_punctuation(value: str) -> str:
    """Map typographic quotes and dashes 1-to-1 onto their ASCII equivalents."""
    return value.translate(_PUNCT_TRANS)


def normalize_contiguous(value: Any) -> str:
    """Normalize Unicode, smart quotes/dashes, soft hyphens, and whitespace."""
    cleaned = fold_punctuation(strip_invisible(str(value)))
    return re.sub(r"\s+", " ", cleaned).strip()


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def text(value: Any) -> str:
    return "" if is_blank(value) else normalize_contiguous(value)


def is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) or (
        isinstance(value, float) and math.isfinite(value) and value.is_integer()
    )


def as_integer(value: Any) -> int | None:
    return int(value) if is_integer(value) else None


def as_integer_or_text(value: Any) -> int | None:
    integer = as_integer(value)
    if integer is not None:
        return integer
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        return int(value.strip())
    return None


def as_date(value: Any, *, parse_iso: bool = False) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if parse_iso and isinstance(value, str):
        try:
            return dt.date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def unit_key(who: Any) -> str:
    """The name a bidder unit is followed by: Who without parentheticals, case-folded."""
    name = re.sub(r"\([^()]*\)", " ", text(who))
    return re.sub(r"\s+", " ", name).strip(" .,;:").casefold()


def row_event(record: dict[str, Any]) -> str:
    return text(record.get("Event"))


def is_cohort(record: dict[str, Any]) -> bool:
    """A row standing for several bidders: Count > 1, or (with blank Count) a group Who."""
    count = as_integer(record.get("Count"))
    if count is not None:
        return count > 1
    return bool(COHORT_WHO_RE.search(text(record.get("Who"))))


def is_admit_entry(record: dict[str, Any]) -> bool:
    """Whether an Other material event row records a target admission of a bidder unit (Section 2, Section 3)."""
    note = text(record.get("Note"))
    return (
        row_event(record) == "Other material event"
        and not is_blank(record.get("Type"))
        and bool(ADMIT_NOTE_RE.match(note))
        and not bool(ADMIT_REFUSED_RE.match(note))
    )


def partial_only_parties(rows: list[dict[str, Any]]) -> set[tuple[Any, str]]:
    """(Process, unit_key) pairs whose every bid row in that process is an Other-scope bid (Section 2)."""
    bid_events: dict[tuple[Any, str], set[str]] = defaultdict(set)
    for row in rows:
        event = row_event(row)
        if event in BID_EVENTS:
            key = unit_key(row.get("Who"))
            if key:
                proc = as_integer_or_text(row.get("Process"))
                bid_events[(proc, key)].add(event)
    return {pair for pair, events in bid_events.items() if events == {"Other-scope bid"}}


def scope_uncertain_parties(
    rows: list[dict[str, Any]],
    partial_only: set[tuple[Any, str]] | None = None,
) -> set[tuple[Any, str]]:
    """Per-process partial-only candidates that have non-partial rows and no exit/re-entry in that process (Section 2)."""
    candidates = partial_only_parties(rows) if partial_only is None else partial_only
    if not candidates:
        return set()
    has_non_partial = {
        (as_integer_or_text(row.get("Process")), unit_key(row.get("Who")))
        for row in rows
        if row_event(row) != "Other-scope bid" and unit_key(row.get("Who"))
    }
    has_exit = {
        (as_integer_or_text(row.get("Process")), unit_key(row.get("Who")))
        for row in rows
        if row_event(row) in EXIT_EVENTS | {"Re-entered"} and unit_key(row.get("Who"))
    }
    return (candidates & has_non_partial) - has_exit


def target_opened_round_one(records: list[dict[str, Any]], *, parse_iso: bool = False) -> int | None:
    """Index of the first round-1 Round opened row in one process's rows when Section 8 reads it as the
    target's step (a round 'opened by the target's outreach'), else None."""
    approached: set[str] = set()
    for index, record in enumerate(records):
        if row_event(record) == "Round opened" and as_integer_or_text(record.get("Round")) == 1:
            day = as_date(record.get("Sort date"), parse_iso=parse_iso)
            bilateral = day is not None and any(
                unit_key(other.get("Who")) in approached
                and as_date(other.get("Sort date"), parse_iso=parse_iso) == day
                and row_event(other) in {"NDA signed", "Bid", "Bid reaffirmed"}
                for other in records
            )
            return None if bilateral else index
        if row_event(record) in {"Bidder interest", "Bid"} and unit_key(record.get("Who")):
            approached.add(unit_key(record.get("Who")))
    return None


def first_target_step(records: list[dict[str, Any]], *, parse_iso: bool = False) -> int:
    """Index of the target's first sale step (Section 8) in one process's rows, else len(records)."""
    opening = target_opened_round_one(records, parse_iso=parse_iso)
    return next(
        (
            index
            for index, record in enumerate(records)
            if row_event(record) in {"Target interest", "Target sale decision"} or index == opening
        ),
        len(records),
    )


def derive_process_initiation(
    process_rows: list[dict[str, Any]],
    scope_uncertain: set[str],
    recorded_initiation: str = "",
    *,
    check_recorded: bool = False,
) -> dict[str, Any]:
    """Derive Section 8 Initiation for one process's non-Other-scope rows and optionally check Deal facts."""
    opening_index = next(
        (
            i
            for i, row in enumerate(process_rows)
            if row_event(row) == "Round opened" and as_integer_or_text(row.get("Round")) == 1
        ),
        len(process_rows),
    )
    target_opening = target_opened_round_one(process_rows, parse_iso=True)
    initiating = [
        row
        for i, row in enumerate(process_rows)
        if row_event(row) in INITIATION_EVENTS or i == target_opening
    ]
    first_target_index = first_target_step(process_rows, parse_iso=True)
    activist = next(
        (
            row
            for row in process_rows[:first_target_index]
            if row_event(row) == "Activist" and text(row.get("Note")).startswith("Demands sale")
        ),
        None,
    )
    initiating = [activist] if activist else [row for row in initiating if row_event(row) != "Activist"]
    first = next((row for row in initiating if unit_key(row.get("Who")) not in scope_uncertain), None)
    skipped_partial = initiating[0] if initiating and initiating[0] is not first else None

    preopening = process_rows[:opening_index]
    start = next((i for i, row in enumerate(preopening) if row is first), None)
    own_bids = (
        []
        if start is None or row_event(first) not in {"Target interest", "Target sale decision"}
        else [
            row
            for row in preopening[start + 1 :]
            if row_event(row) == "Bid" and unit_key(row.get("Who")) not in scope_uncertain
        ]
    )
    derived = (
        "activist-influenced"
        if activist
        else "mixed"
        if own_bids
        else INITIATION_EVENTS.get(row_event(first), "target-led")
        if first
        else ""
    )
    check = ""
    if check_recorded:
        check = (
            "not recorded"
            if not recorded_initiation
            else "not derivable (no initiating row)"
            if not derived
            else "agrees"
            if recorded_initiation.casefold().startswith(derived)
            else "differs"
        )
    return {
        "derived": derived,
        "first": first,
        "skipped_partial": skipped_partial,
        "check": check,
    }


def check_initiation(rows: list[dict[str, Any]], facts: dict[str, Any]) -> dict[str, Any]:
    """Lightweight Process 1 Section 8 initiation check from raw ledger rows and Deal facts."""
    whole_p1 = [
        row
        for row in rows
        if row_event(row) != "Other-scope bid" and as_integer_or_text(row.get("Process")) == 1
    ]
    p1_uncertain = {key for proc, key in scope_uncertain_parties(rows) if proc == 1}
    recorded = text(facts.get("Initiation"))
    result = derive_process_initiation(
        whole_p1,
        p1_uncertain,
        recorded,
        check_recorded=True,
    )
    result["recorded"] = recorded
    return result
