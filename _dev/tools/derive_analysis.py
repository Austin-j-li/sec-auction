#!/usr/bin/env python3
"""Turn one Version 1 ledger workbook into estimation tables.

    python3 _dev/tools/derive_analysis.py LEDGER.xlsx --out DIR [--deal SLUG]

The tool is mechanical: it never corrects the ledger. Settled econometric defaults are recorded in
SWITCHES and manifest.json, while robustness variants continue to be emitted as side-by-side columns.
It writes only into the --out folder, which must be new or empty, and never under `extraction/`,
`raw_filing/` or `ref/`.

Outputs: bids.csv, other_scope.csv, rounds.csv, participation.csv, deal.csv, questions.csv and
manifest.json. The manifest records the code that made them (commit and file hashes). Its "review"
list holds what a person should look at: disagreements with the Rounds sheet, partial-only parties,
counts that cannot be parsed, and the like.

The workbook must have the Version 1 29-column Deal ledger; any other header is an error. An exit's
Inferred = Y is an inferred exit, and Initiation is derived by Section 8's rule and checked against Deal
facts. Every bid gets upfront_price_kind (a blank or invalid price is no price observation) and
same_offer_of (a Note beginning "Same as #n"). A five-sheet cockpit download's Source sheet is read
for provenance.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import openpyxl

import check_lean
import schema
from schema import (
    BID_EVENTS,
    CONDITIONS,
    COUNT_QUALIFIER_RE,
    COUNT_RANGE_RE,
    COUNT_UNKNOWN_RE,
    EARLIER_APPROACHES_FIELDS,
    EXIT_EVENTS,
    LEDGER_COLUMNS,
    LEDGER_SCHEMA,
    NO_DEADLINE,
    QUESTION_COLUMNS as SCHEMA_QUESTION_COLUMNS,
    SAME_AS_RE,
    SHEETS,
    WHOLE_BIDS,
    WHOLE_COMPANY_FIELDS,
    as_integer,
    as_integer_or_text,
    derive_process_initiation,
    is_admit_entry,
    is_blank,
    is_cohort,
    partial_only_parties,
    text,
    unit_key,
)

TOOL_VERSION = "Version 1"
PROJECT = Path(__file__).resolve().parents[2]
FORBIDDEN_OUT = ("extraction", "raw_filing", "ref")

ENTRY_EVENTS = {"NDA signed", "Bid", "Bid reaffirmed"}
# A party's own contact row: after the cohort entries, it marks a new entrant, not a cohort member (Section 2).
CONTACT_EVENTS = {"Contact", "Bidder interest", "Target interest"}
# Entries whose unit takes back exactly what it added when it exits with the same inexact count.
OWN_ENTRIES = {"entry", "re-entry", "entry (late contact)"}
# Sentence/clause span that does not split on corporate abbreviations ("Inc.", "Co.", "L.P.", "H.I.G.")
# or name prefixes ("St.").
_CLAUSE_BODY = (
    r"(?:[^;.]"
    r"|\.(?!\s|$)"
    r"|\.(?=\s*(?:[,&(]|(?:and|or)\b))"
    r"|(?<=\.[A-Za-z])\.(?=\s+(?-i:[A-Z]))"
    r"|(?<=\b(?-i:St|Mt|Mr|Ms|Dr))\.(?=\s+(?-i:[A-Z])))*"
)
# A cohort Note's "less X" or "excluding X" clause names parties outside the cohort ("less than" is a count qualifier).
COHORT_EXCLUSION_RE = re.compile(
    rf"\b(?:less(?!\s+than\b)|excluding|except|other than|not including)\b\s*({_CLAUSE_BODY})",
    re.IGNORECASE,
)
_FIRST_CLAUSE_RE = re.compile(_CLAUSE_BODY, re.IGNORECASE)
_CORP_SUFFIX_RE = re.compile(
    r",\s*(?:Inc|Corp|Co|Ltd|LLC|LP|LLP|PLC)\.?\b|\s*&\s*Co\.?\b",
    re.IGNORECASE,
)
FINAL = {"Announced as final", "Inferred final"}
# One class per due date. Longest labels first for prefix matching.
DEADLINE_CLASSES = {
    "Extended (late bid accepted)": "extended",
    "Passed without action": "extended",
    NO_DEADLINE: "no deadline",
    "Enforced": "hard",
    "Extended": "extended",
    "Unclear": "missing",
}
EXIT_ACTOR = {"Dropped by target": "target", "Withdrew": "bidder", "Did not submit": "bidder", "Not selected at signing": "target"}
# Upfront price kinds, from validated values only.
USABLE_PRICE_KINDS = {"point", "range", "lower_bound", "upper_bound"}
# T2 (ruling of 12 October 2026): a bid expressed as a range or a one-sided bound is Informal; a blank
# price says nothing about that, so it keeps T0. An invalid price cell is not read as a single price.
T2_FORMAL_PRICE_KINDS = {"point", "not_available"}
# Section 5 leaves a Stock % range to the Note ("Part stock", the range in the Note); require stock/shares
# consideration context so premiums ("20-30% stock price premium") or fees ("3-4% fee") are not misread.
NOTE_STOCK_RANGE_RE = re.compile(
    r"(?:\bstock(?:\s+(?:component|consideration|portion|share|mix))?\s*[:=]?\s*(?:of\s+|at\s+)?"
    r"(\d+(?:\.\d+)?)\s*%?\s*(?:[-–]|to)\s*(\d+(?:\.\d+)?)\s*%"
    r"|(\d+(?:\.\d+)?)\s*%?\s*(?:[-–]|to)\s*(\d+(?:\.\d+)?)\s*%\s+"
    r"(?:of\s+(?:the\s+)?(?:upfront\s+)?(?:consideration|purchase\s+price|offer|price|value)\s+)?"
    r"(?:in\s+)?(?:(?:common|buyer|acquirer|parent)\s+)?(?:stock|shares)\b"
    r"(?!\s+(?:price|premium|discount|return|options?|awards?|vest)))",
    re.IGNORECASE,
)
NUMBER_WORDS = {word: n for n, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
NUMBER_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90})
_NUM_TOKEN = r"(?:\d+|[a-z]+(?:-[a-z]+)?)"
_UNIT_NOUN = (
    r"(?:independent\s+|joint\s+|live\s+|separate\s+|bidding\s+|competing\s+|whole-company\s+)*"
    r"(?:units?|bidders?|parties|party|groups?|consortia|consortium|members?)"
)
_BGC_SAME_RE = re.compile(rf"\b({_NUM_TOKEN})\s+{_UNIT_NOUN}\s+before\s+and\s+after\b", re.IGNORECASE)
_BGC_BECOMES_RE = re.compile(
    rf"\b({_NUM_TOKEN})\s+{_UNIT_NOUN}(?:\s*\([^()]*\))?\s+"
    r"(?:becomes?|became|merges?\s+into|merged\s+into|combines?\s+into|combined\s+into|forms?|formed|splits?\s+into|split\s+into)\s+"
    rf"({_NUM_TOKEN})(?:\s+{_UNIT_NOUN})?(?:\s*\(([^()]+)\))?",
    re.IGNORECASE,
)
# (lo, hi, point) for each qualifier COUNT_QUALIFIER_RE accepts, given the figure after it.
# "Approximately/about/around N" keeps honest open hard bounds [1, None] with point = N for sensitivity;
# "nearly N" is strictly below N ([1, max(1, N - 1)], point = max(1, N - 1) for sensitivity);
# "several" (>= 2) and "some" need no figure.
COUNT_QUALIFIER_BOUNDS = {
    "at least": lambda n: (n, None, None),
    "more than": lambda n: (n + 1, None, None), "over": lambda n: (n + 1, None, None),
    "at most": lambda n: (1, n, None), "up to": lambda n: (1, n, None),
    "fewer than": lambda n: (1, max(1, n - 1), None), "less than": lambda n: (1, max(1, n - 1), None),
    "approximately": lambda n: (1, None, n), "about": lambda n: (1, None, n), "around": lambda n: (1, None, n),
    "some": lambda n: (1, None, n),
    "nearly": lambda n: (1, max(1, n - 1), max(1, n - 1)),
    "several": lambda n: (2, None, None),
}

FORMALITY_READINGS = ("T0", "T1", "T1u", "T2", "T1_T2", "T3")
UPGRADE_READINGS = ("T0", "T1", "T1u", "T1_T2", "T3")
READINGS_MANIFEST = {
    "computed": list(FORMALITY_READINGS),
    "all_cash_from": "Stock %",
    "package": "Price + CVR/earnout value; package_basis says what each sum is (Section 5)",
    "default": "T1",
}

SWITCHES = [
    {"id": "count_ranges", "source": "Section 2", "default": "bounds",
     "question": "How estimation uses counts that are stated ranges or bounds. Under every variant, a party first seen bidding after "
                 "cohort entries counts inside the cohort (Section 2), unless a cohort Note excludes it, its own contact row follows "
                 "them, or no cohort remains open.",
     "variants": {"bounds": "live_lo, live_hi (and count_lo, count_hi): honest hard bounds; stated ranges and qualifiers stay ranges",
                  "point_approx": "live_point (sensitivity: approximately/about/around N read as N; nearly N read as N - 1)",
                  "one_bound": "live_lo or live_hi alone"}},
    {"id": "unclear", "source": "Section 4, Section 6", "default": "T1",
     "question": "How Unclear and Not stated values are treated.",
     "variants": {"T1": "Conditions Unclear stays Formal (baseline); Formality Unclear is missing; deadline Unclear has class missing",
                  "T1u": "Conditions Unclear downgraded to Informal (robustness)"}},
    {"id": "formality_reading", "source": "Section 5, Section 6", "default": "T1",
     "question": "Which Formality reading is primary.",
     "variants": {"T0": "T0", "T1": "T1", "T1u": "T1u", "T2": "T2",
                  "T1_T2": "T1_T2 (Heavy conditions and price ranges/bounds both downgraded to Informal)",
                  "T3": "T3"}},
    {"id": "deadline_outcomes", "source": "Section 4", "default": "de_facto_extended",
     "question": "How Deadline outcome labels map to deadline classes.",
     "variants": {"de_facto_extended": "Enforced -> hard; Extended, Extended (late bid accepted), Passed without action -> extended; Unclear -> missing; No deadline stated -> no deadline"}},
    {"id": "same_price_revisions", "source": "Section 5, Section 6", "default": "terms_dedup",
     "question": "Whether a same-price revision of terms is a new price observation.",
     "variants": {"terms_dedup": "price_obs__same_price_as_terms (deduplicates pure within-stage legal/terms tweaks at the same price while preserving primary T1 upgrades, formal_upgrade == 1; formal_upgrade_readings lists upgrades for all T0/T1/T1u/T1_T2/T3 specs)",
                  "new_observation": "price_obs__same_price_as_new (keeps every non-Same-offer priced bid plus primary T1 upgrades, formal_upgrade == 1)"}},
    {"id": "same_offer_restatements", "source": "Section 5, Section 6", "default": "upgrades_only",
     "question": "Whether a Same-offer row (the bidder says its offer stands or confirms it by documents) is kept as a bid observation.",
     "variants": {"upgrades_only": "Same-offer / Bid reaffirmed rows enter price_obs__* only on a primary T1 formal upgrade (formal_upgrade == 1), return to an older price, or fresh post-re-entry spell; formal_upgrade_readings tracks per-reading upgrades for robustness specs",
                  "all_kept": "every bids.csv row"}},
    {"id": "inferred_exits", "source": "Section 7", "default": "dropout",
     "question": "Whether bidder-side inferred exits enter as dropouts or as censoring (target exclusions are always target_exclusion).",
     "variants": {"dropout": "exit__inferred_as_dropout (C1 baseline: bidder-side Withdrew/Did not submit -> dropout; target-side Dropped by target/Not selected at signing -> target_exclusion)",
                  "censoring": "exit__inferred_as_censoring (C2 robustness: bidder-side inferred exits -> censored, reported bidder exits -> dropout; target-side exits -> target_exclusion)"}},
    {"id": "estimation_price", "source": "Section 5", "default": "upfront_plus_cvr_covariate",
     "question": "How upfront prices and contingent CVR/earnout payments enter estimation.",
     "variants": {"upfront_plus_cvr_covariate": "Option 3 baseline: upfront price_low/price_high paired with cvr_earnout and cvr_value for P_eff = P_upfront + lambda * CVR_max (preserves unquantified CVR bids)",
                  "upfront": "price_low, price_high (lambda = 0 robustness)",
                  "package": "package_low, package_high (lambda = 1 robustness, compared only within one package_basis)"}},
]


BID_COLUMNS = [
    "deal", "process", "round", "row", "when", "sort_date", "date_from", "date_to", "who", "unit", "type", "event",
    "count", "count_lo", "count_hi", "price_low", "price_high", "upfront_price_kind", "cvr_earnout", "cvr_value", "package_low",
    "package_high", "package_basis",
    "stock_pct", "stock_kind", "stock_lo", "stock_hi", "all_cash", "formality", "conditions", "due_diligence", "financing",
    "regulatory", "antitrust", "exclusivity", "inferred", "flag", "same_offer_of", "returns_to_older_price", "same_price_revision",
    "formal_upgrade", "formal_upgrade_readings", "price_obs__same_price_as_new", "price_obs__same_price_as_terms", "round_finality",
    "T0", "T1", "T1u", "T2", "T1_T2", "T3",
    "live_lo", "live_hi", "live_point", "note",
]
OTHER_COLUMNS = ["deal", "process", "round", "row", "when", "sort_date", "date_from", "date_to", "who", "type", "event",
                 "reason", "count", "price_low", "price_high", "stock_pct", "formality", "conditions", "flag", "note"]
ROUND_COLUMNS = [
    "deal", "process", "round", "opened", "how_opened", "finality", "who_was_in", "who_was_in_count",
    "due_dates", "due_dates_reached", "deadline_outcome", "deadline_values", "deadline_classes",
    "deadline_rows", "bids_received", "bids_received_count", "bidders_bid_lo", "bidders_bid_hi", "bidders_bid",
    "bids_received_check", "live_open_lo", "live_open_hi", "live_open_point", "live_max_hi", "admitted_hi", "how_it_ended",
]
PARTICIPATION_COLUMNS = [
    "deal", "process", "round", "row", "when", "sort_date", "date_from", "date_to", "who", "unit", "type", "event",
    "change", "inferred", "exit_inferred", "exit_actor", "exit_reason", "exit__inferred_as_dropout",
    "exit__inferred_as_censoring", "count_kind", "count_lo", "count_hi", "count_point", "delta_lo", "delta_hi",
    "delta_point", "live_lo", "live_hi", "live_point", "flag", "note",
]
QUESTION_COLUMNS = ["deal"] + [re.sub(r"\W+", "_", c.casefold()).strip("_") for c in SCHEMA_QUESTION_COLUMNS]
DEAL_COLUMNS = [
    "deal", "process", "target", "acquirer", "acquirer_type", "agreed_price", "merger_signed", "merger_announced",
    "filing", "background_pages", "number_of_processes", "earlier_approaches", "currency_units", "auction_screen",
    "auction_status", "auction_count_lo", "auction_count_hi", "auction_met", "whole_company_bids", "whole_company",
    "estimation_sample", "initiation_recorded", "initiation_first_event", "initiation_first_row",
    "initiation_check",
    "merger_of_equals_rows",
]
MANIFEST_KEYS = ("tool", "tool_version", "code", "generated_at", "deal", "input", "ledger_schema", "checker_version", "readings",
                 "switches", "deadline_outcomes", "outputs", "review", "warnings")


class DeriveError(ValueError):
    pass


# ---- values ------------------------------------------------------------------------------------

def number(value: Any) -> float | None:
    if isinstance(value, bool) or is_blank(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def cell(value: Any) -> Any:
    """A CSV cell: blank for None, ISO for dates, integers without a decimal point."""
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float):
        return int(value) if value.is_integer() else round(value, 6)
    return value


def as_date(value: Any) -> dt.date | None:
    return schema.as_date(value, parse_iso=True)


def _clause_names(clause: str, key: str, number: int | None) -> bool:
    """Whether a lowered clause names unit key, cites its row #, or covers it in a plural list/range."""
    if number is not None and "#" in clause and number in check_lean.parse_affected_rows(clause)[0]:
        return True
    if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", clause):
        return True
    m = re.fullmatch(r"(.+?)\s+(\w{1,3})", key)
    if not m:
        return False
    base, label = m.groups()
    plural = base[:-1] + "ies" if base.endswith("y") else base + "s"
    item = r"\w{1,3}(?:\s*(?:-|to)\s*\w{1,3})?"
    sep = r"(?:,\s*(?:&|\band\b|\bor\b)|,|&|\band\b|\bor\b)"
    mod = r"(?<!\bunnamed\s)(?<!\bfinancial\s)(?<!\bstrategic\s)(?<!\bother\s)(?<!\badditional\s)(?<!\bpotential\s)(?<!\bjoint\s)(?<!\bcompeting\s)"
    for found in re.finditer(rf"(?<!\w){mod}{re.escape(plural)}\s+({item}(?:\s*{sep}\s*{item})*)", clause):
        for part in re.split(rf"\s*{sep}\s*", found.group(1)):
            part = part.strip()
            if part == label:
                return True
            rm = re.fullmatch(r"([a-z])\s*(?:-|to)\s*([a-z])", part)
            if rm and len(label) == 1 and rm.group(1) <= label <= rm.group(2):
                return True
            nm = re.fullmatch(r"(\d+)\s*(?:-|to)\s*(\d+)", part)
            if nm and label.isdigit() and int(nm.group(1)) <= int(label) <= int(nm.group(2)):
                return True
    return False


def _excluded_name_count(clause: str) -> int:
    """Count excluded bidder names in a 'less ...' clause, expanding ranges like 'Parties A-C' or '1-3'."""
    cleaned = _CORP_SUFFIX_RE.sub("", clause.strip())
    sep = r"(?:,\s*(?:&|\band\b)|,|&|\band\b)"
    total = 0
    for part in re.split(rf"\s*{sep}\s*", cleaned):
        part = part.strip()
        if not part:
            continue
        rm = re.search(r"\b([A-Za-z])\s*(?:-|to)\s*([A-Za-z])$", part)
        if rm and rm.group(1).lower() <= rm.group(2).lower():
            total += ord(rm.group(2).lower()) - ord(rm.group(1).lower()) + 1
            continue
        nm = re.search(r"\b(\d+)\s*(?:-|to)\s*(\d+)$", part)
        if nm and int(nm.group(1)) <= int(nm.group(2)):
            total += int(nm.group(2)) - int(nm.group(1)) + 1
            continue
        total += 1
    return total


def _types_compatible(bidder_type: str, cohort_type: str) -> bool:
    """Whether a bidder of bidder_type could belong to a cohort of cohort_type."""
    return not (
        (bidder_type == "Strategic" and cohort_type == "Financial")
        or (bidder_type == "Financial" and cohort_type == "Strategic")
    )


def _split_group_members(record: dict[str, Any]) -> list[str]:
    """Resulting member keys when a Bidding group changed row splits one unit into several."""
    sep = r"\s*(?:/|,\s*(?:&|\band\b)|,|&|\band\b)\s*"
    who_parts = [unit_key(p) for p in re.split(sep, text(record.get("Who"))) if unit_key(p)]
    if len(who_parts) > 1:
        return who_parts
    for group in re.findall(r"\(([^()]+)\)", text(record.get("Note"))):
        parts = [unit_key(p) for p in re.split(sep, group) if unit_key(p)]
        if len(parts) > 1:
            return parts
    return []


def _count_clause(note_text: str) -> str:
    """The Count: clause of a cohort Note if present, else the whole Note."""
    m = re.search(r"\bCount:\s*", note_text, re.IGNORECASE)
    if not m:
        return note_text
    clause = _FIRST_CLAUSE_RE.match(note_text[m.end():])
    return clause.group(0) if clause else note_text[m.end():]


def cohort_includes(note: Any, key: str, number: int | None) -> bool:
    """Whether an entry-cohort Note counts this unit inside the cohort (Section 2): it names the unit or cites its row
    outside a "less ..." clause. A list or range after the plural also names it."""
    inside = COHORT_EXCLUSION_RE.sub(" ", text(note)).casefold()
    return _clause_names(inside, key, number)


def cohort_excludes(note: Any, key: str, number: int | None) -> bool:
    """Whether an entry-cohort Note's 'less ...' / 'excluding ...' Count clause explicitly excludes this unit."""
    source = _count_clause(text(note))
    return any(_clause_names(m.group(1).casefold(), key, number) for m in COHORT_EXCLUSION_RE.finditer(source))


def leading_figure(value: str) -> int | None:
    """The whole number at the start of value, in digits or words ("ten", "twenty-five"); else None."""
    m = re.match(r"\s*(?:(\d+)|([a-z]+)(?:-([a-z]+))?)\b", value.casefold())
    if not m:
        return None
    if m.group(1):
        return int(m.group(1))
    first, second = NUMBER_WORDS.get(m.group(2)), NUMBER_WORDS.get(m.group(3) or "")
    if m.group(3) is None:
        return first
    return first + second if first and first >= 20 and first % 10 == 0 and second and second < 10 else None


def _group_constituents(record: dict[str, Any], open_units_proc: dict[str, Any]) -> list[str]:
    """Open unit keys named in a Bidding group changed row's Who or opening Note clause."""
    who_str = text(record.get("Who")).casefold()
    matched = [k for k in open_units_proc if k and _clause_names(who_str, k, None)]
    if matched:
        return matched
    note = text(record.get("Note"))
    first_clause = (_FIRST_CLAUSE_RE.match(note).group(0) if _FIRST_CLAUSE_RE.match(note) else note).casefold()
    return [k for k in open_units_proc if k and _clause_names(first_clause, k, None)]


def _group_renamed_target(record: dict[str, Any]) -> str | None:
    """Resulting single unit key in a Note like '1 joint bidder becomes 1 unit (HGGC)', else None."""
    m = _BGC_BECOMES_RE.search(text(record.get("Note")))
    if not m or not m.group(3):
        return None
    parts = [unit_key(p) for p in re.split(r"\s*(?:/|,\s*(?:&|\band\b)|,|&|\band\b)\s*", m.group(3)) if unit_key(p)]
    return parts[0] if len(parts) == 1 else None


def group_change_delta(record: dict[str, Any], open_units_proc: dict[str, Any], prior: str | None) -> int | None:
    """Net change in live bidder units for a Bidding group changed row (Section 7), or None if unreadable."""
    note = text(record.get("Note"))
    if _BGC_SAME_RE.search(note):
        return 0
    if (m := _BGC_BECOMES_RE.search(note)):
        before, after = leading_figure(m.group(1)), leading_figure(m.group(2))
        if before is not None and after is not None:
            return after - before
    # Section 7: Count is the number of resulting live whole-company units.
    after = as_integer(record.get("Count"))
    if after is None:
        return None
    if prior == "live":
        return after - 1
    matched = _group_constituents(record, open_units_proc)
    if matched:
        return after - len(matched)
    return None


def count_bounds(count: Any, note: Any) -> tuple[int | None, int | None, int | None, str]:
    """(lo, hi, point, kind) for a row's bidder units: Count, else the Note's "Count: ..." prefix, read with the
    checker's patterns (a range, a qualifier in COUNT_QUALIFIER_RE, unknown or not stated, a figure)."""
    exact = as_integer(count)
    if exact is not None and exact > 0:
        return exact, exact, exact, "exact"
    note = text(note)
    found = re.search(r"\bCount:\s*[\"']?", note, re.IGNORECASE)
    if not found:
        return 1, None, None, "unknown (no Count: prefix)"
    if (m := COUNT_RANGE_RE.search(note)):
        lo, hi = (int(n) for n in re.findall(r"\d+", m.group(0)))
        if lo <= 0 or lo > hi:
            return 1, None, None, "unknown (invalid Count: range)"
        rest_clause = _FIRST_CLAUSE_RE.match(note[m.end():])
        if rest_clause and (excluded := COHORT_EXCLUSION_RE.search(rest_clause.group(0))):
            excluded_n = _excluded_name_count(excluded.group(1))
            return max(0, lo - excluded_n), max(0, hi - excluded_n), None, "residual of a stated range"
        return lo, hi, None, "range"
    if (m := COUNT_QUALIFIER_RE.search(note)):
        word = re.sub(r"(?i)^Count:\s*[\"']?", "", m.group(0)).casefold()
        n = leading_figure(note[m.end():])
        if n is None and word not in ("several", "some"):
            return 1, None, None, "unknown (unparsed Count: prefix)"
        # "Count: several parties ... less X and Y": the qualifier bounds the total, and the total may include every
        # named party, so subtract excluded_n from lo, hi (when bounded), and point (when present).
        rest_clause = _FIRST_CLAUSE_RE.match(note[m.end():])
        if rest_clause and (excluded := COHORT_EXCLUSION_RE.search(rest_clause.group(0))):
            total_lo, total_hi, total_point = COUNT_QUALIFIER_BOUNDS[word](n)
            excluded_n = _excluded_name_count(excluded.group(1))
            res_lo = max(0, total_lo - excluded_n)
            res_hi = None if total_hi is None else max(0, total_hi - excluded_n)
            res_point = None if total_point is None else max(0, total_point - excluded_n)
            return res_lo, res_hi, res_point, f"residual of a qualified total ({word})"
        return COUNT_QUALIFIER_BOUNDS[word](n) + (word,)
    if COUNT_UNKNOWN_RE.search(note):
        return 1, None, None, "unknown"
    if (n := leading_figure(note[found.end():])) is not None:
        return 1, None, n, "figure in Note"
    return 1, None, None, "unknown (unparsed Count: prefix)"


def stock_bounds(value: Any, note: Any = None) -> tuple[str, float | None, float | None]:
    """(kind, lo, hi) for a Stock % cell. Section 5 records a stated range as Part stock with the range in the Note, so a
    Part stock row takes its bounds from a stock-context percentage range in the Note."""
    if is_blank(value):
        return "blank", None, None
    if (n := number(value)) is not None:
        return "exact", n, n
    raw = text(value)
    if raw == "Part stock" and (m := NOTE_STOCK_RANGE_RE.search(text(note))):
        lo, hi = (float(m.group(1)), float(m.group(2))) if m.group(1) is not None else (float(m.group(3)), float(m.group(4)))
        if 0 <= lo <= hi <= 100:
            return "part stock (range in the Note)", lo, hi
    return {"Part stock": "part stock", "Not stated": "not stated", "Varies": "varies"}.get(raw, "unparsed"), None, None


def all_cash(record: dict[str, Any]) -> int | None:
    """1 if all cash (Stock % 0), 0 if any stock, None if unknown."""
    stock = record.get("Stock %")
    if isinstance(stock, bool) or is_blank(stock):
        return None
    if isinstance(stock, (int, float)):
        return 1 if stock == 0 else 0 if 0 < stock <= 100 else None
    return 0 if str(stock).strip() == "Part stock" else None


def valid_price(value: Any) -> float | None:
    """A price cell the checker accepts as a price (bid.price_type): a finite number above 0; else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def upfront_price_kind(record: dict[str, Any]) -> str:
    """What Price low and Price high give, from validated values only. A point needs two valid equal prices, a
    range two valid ordered unequal ones; a filled cell that is not a valid price, or a reversed range, is invalid."""
    cells = [record.get("Price low"), record.get("Price high")]
    filled = [not is_blank(c) for c in cells]
    low, high = (valid_price(c) for c in cells)
    if (filled[0] and low is None) or (filled[1] and high is None):
        return "invalid"
    if low is not None and high is not None:
        return "point" if low == high else "range" if low < high else "invalid"
    return "lower_bound" if low is not None else "upper_bound" if high is not None else "not_available"


def package_basis(record: dict[str, Any], low: float | None, high: float | None,
                  cvr: float | None) -> tuple[str, str | None]:
    """(what package_low and package_high are, a review issue or None). Section 5 fixes the basis: the CVR/earnout value is
    the stated per-share amount, the maximum where several, and a package stated only as a whole leaves the price
    cells blank."""
    marker = text(record.get("CVR/earnout"))
    if low is None and high is None:
        return "missing: no upfront price", None
    if any(not is_blank(record.get(c)) and valid_price(record.get(c)) is None for c in ("Price low", "Price high")):
        return "missing: a price cell is not a valid price", None
    if upfront_price_kind(record) == "invalid":
        return "missing: the price range is reversed", None
    if marker == "Y" and cvr is None:
        return "missing: CVR/earnout marked without a value", None
    if cvr is None:
        return "upfront only (no CVR/earnout)", None
    if marker != "Y":
        return ("upfront + CVR/earnout value, with CVR/earnout not marked Y",
                "a CVR/earnout value without CVR/earnout Y: the package adds it anyway; check the row")
    return "upfront + CVR/earnout value (the stated per-share amount, the maximum where several; Section 5)", None


def deadline_class(value: str) -> str | None:
    """The class of one Deadline outcome value; None if it matches no label."""
    folded = value.casefold()
    for label, klass in DEADLINE_CLASSES.items():
        if folded == label.casefold() or (folded.startswith(label.casefold()) and not value[len(label)].isalnum()):
            return klass
    return None


def split_outcomes(value: Any) -> list[str]:
    return [part.strip() for part in text(value).split(";") if part.strip()]


def leading_integer(value: Any) -> int | None:
    m = re.match(r"\s*(\d+)\b", text(value))
    return int(m.group(1)) if m else None


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- workbook ----------------------------------------------------------------------------------

def read_sheet(ws: Any) -> list[dict[str, Any]]:
    rows = ws.iter_rows(values_only=True)
    header = [text(h) for h in next(rows, ())]
    out = []
    for values in rows:
        if all(is_blank(v) for v in values):
            continue
        out.append({h: v for h, v in zip(header, values) if h})
    return out


def read_source(ws: Any) -> dict[str, Any]:
    """A Source sheet's label/value pairs, with any hyperlink targets, whatever its layout."""
    found: dict[str, Any] = {}
    for row in ws.iter_rows():
        cells = [c for c in row if not is_blank(c.value)]
        if len(cells) < 2:
            continue
        label, value = text(cells[0].value), cells[1]
        found[label] = cell(value.value) if not isinstance(value.value, str) else text(value.value)
        if value.hyperlink is not None and value.hyperlink.target:
            found[label + " (link)"] = value.hyperlink.target
    return found


def load(path: Path) -> dict[str, Any]:
    """Read the current ledger workbook; any other Deal ledger header is an error."""
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:
        raise DeriveError(f"{path}: not a readable workbook ({type(exc).__name__}: {exc})") from exc
    try:
        missing = [s for s in SHEETS if s not in wb.sheetnames]
        if missing:
            raise DeriveError(f"{path}: missing sheets {', '.join(missing)}")
        header = [text(h) for h in next(wb["Deal ledger"].iter_rows(max_row=1, values_only=True), ())]
        while header and not header[-1]:
            header.pop()
        if header != LEDGER_COLUMNS:
            raise DeriveError(f"{path}: the Deal ledger header is not the Version 1 ledger's {len(LEDGER_COLUMNS)} columns")
        return {"schema": LEDGER_SCHEMA, "sheets": list(wb.sheetnames), "header": header,
                "ledger": read_sheet(wb["Deal ledger"]), "rounds": read_sheet(wb["Rounds"]), "questions": read_sheet(wb["Questions"]),
                "facts": {text(r.get("Field")): r.get("Value") for r in read_sheet(wb["Deal facts"])},
                "source": read_source(wb["Source"]) if "Source" in wb.sheetnames else None}
    finally:
        wb.close()


def fact(facts: dict[str, Any], options: set[str] | str) -> str:
    options = {options} if isinstance(options, str) else options
    return next((text(facts[k]) for k in facts if k in options), "")


_SCREEN_ADJ = (
    r"(?:(?:independent|prospective|potential|whole[- ]company|strategic|financial|separate|named|confirmed|distinct)\s+)*"
)
_SCREEN_RANGE_RE = re.compile(r"(?<!\d[/-])(?<![><≥=])\b(\d{1,3})\s*[-–]\s*(\d{1,3})\b(?![/-]\d)")
_SCREEN_GT_RE = re.compile(r"(?:>|more\s+than\s+|over\s+)\s*(\d+)\b", re.IGNORECASE)
_SCREEN_GE_RE = re.compile(r"(?:>=|≥|at\s+least\s+)\s*(\d+)\b", re.IGNORECASE)
_SCREEN_EXACT_RE = re.compile(
    rf"(?<![><≥=])\b(\d+)\s+{_SCREEN_ADJ}(?:parties|party|acquirers?|bidders?|buyers?|signers?)\b",
    re.IGNORECASE,
)


def auction_screen(value: str) -> dict[int, dict[str, Any]]:
    """Per process: status (Met or Not met; Section 2 has no Uncertain) and the supported count as bounds."""
    marks = list(re.finditer(r"\b(Met|Not met)\b\s*(?:\(\s*process\s*(\d+)\s*\))?\s*:?", value, re.IGNORECASE))
    out: dict[int, dict[str, Any]] = {}
    for i, m in enumerate(marks):
        body = value[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(value)]
        process = int(m.group(2)) if m.group(2) else (1 if len(marks) == 1 else None)
        if process is None or process in out:
            continue
        status = {"met": "Met", "not met": "Not met"}[m.group(1).casefold()]
        candidates: list[tuple[int, int, int | None, int | None]] = []
        if (r := _SCREEN_RANGE_RE.search(body)):
            candidates.append((r.start(), 0, int(r.group(1)), int(r.group(2))))
        if (r := _SCREEN_GT_RE.search(body)):
            candidates.append((r.start(), 1, int(r.group(1)) + 1, None))
        if (r := _SCREEN_GE_RE.search(body)):
            candidates.append((r.start(), 2, int(r.group(1)), None))
        if (r := _SCREEN_EXACT_RE.search(body)):
            n = int(r.group(1))
            candidates.append((r.start(), 3, n, n))
        lo, hi = min(candidates)[2:] if candidates else (None, None)
        out[process] = {"status": status, "lo": lo, "hi": hi, "text": text(m.group(0) + body).strip("; ")}
    return out


# ---- derivation --------------------------------------------------------------------------------

def reading(t0: str, formal_if: bool) -> str:
    """Formal where T0 is Formal and the reading's test holds, otherwise Informal; missing only where T0 is (Section 6)."""
    if not t0:
        return ""
    return "Formal" if t0 == "Formal" and formal_if else "Informal"


def derive(ledger: dict[str, Any], deal: str) -> dict[str, Any]:
    review: list[dict[str, Any]] = []
    warnings: list[str] = []
    rows = ledger["ledger"]

    def note_review(row: dict[str, Any] | None, issue: str, sheet: str = "Deal ledger") -> None:
        row_ref = (
            f"{cell(row.get('Process'))}/{cell(row.get('Round'))}"
            if row and sheet == "Rounds"
            else cell(row.get("#")) if row else ""
        )
        review.append({"sheet": sheet, "row": row_ref, "who": text(row.get("Who")) if row else "", "issue": issue})

    # Scope: Other-scope bid rows leave the whole-company contest. A (process, Who) whose every bid row in that
    # process is Other-scope is only a candidate for a partial-only party: a bidder may enter the whole-company
    # contest and switch to a partial offer, which closes its participation at the switch with an exit row (Section 2).
    # Parties whose only rows in that process are Other-scope bids stay cleanly in other_scope.csv with no warning.
    partial_only = partial_only_parties(rows)
    other_scope, whole = [], []
    for r in rows:
        proc = row_round(r)[0]
        event, key = text(r.get("Event")), unit_key(r.get("Who"))
        if event == "Other-scope bid":
            other_scope.append((r, "Other-scope bid"))
            continue
        if (proc, key) in partial_only:
            other_scope.append((r, "partial-only candidate (also in participation.csv)"))
        whole.append(r)
    scope_uncertain: set[tuple[Any, str]] = set()
    for proc, key in sorted(partial_only, key=lambda pair: (str(pair[0]), pair[1])):
        own = [r for r in rows if row_round(r)[0] == proc and unit_key(r.get("Who")) == key]
        if not any(text(r.get("Event")) != "Other-scope bid" for r in own):
            continue
        numbers = ", ".join(f"#{cell(r.get('#'))}" for r in own)
        first_partial = next(r for r in own if text(r.get("Event")) == "Other-scope bid")
        exits = [r for r in own if text(r.get("Event")) in EXIT_EVENTS | {"Re-entered"}]
        if exits:
            issue = (f"partial-only candidate in process {proc} (every bid row is Other-scope), but the ledger records whole-company participation "
                     f"ending at #{cell(exits[0].get('#'))} {text(exits[0].get('Event'))}: read as a switch to a partial offer (Section 2); "
                     "its entry and exit stay in the whole-company counts")
            if (as_date(exits[0].get("Sort date")) or dt.date.min) > (as_date(first_partial.get("Sort date")) or dt.date.max):
                issue += f"; the exit follows its first partial offer #{cell(first_partial.get('#'))}, and Section 2 closes participation at the switch"
        else:
            scope_uncertain.add((proc, key))
            issue = (f"partial-only candidate in process {proc} (every bid row is Other-scope) with no exit row: partial from the start (no entry, Section 2) "
                     "or a switch to a partial offer whose exit row is missing; its entry counts as [0, n] with point 0 in participation.csv")
        review.append({"sheet": "Deal ledger", "row": numbers, "who": key, "issue": issue})

    rounds = {}
    for line in ledger["rounds"]:
        key = (as_integer_or_text(line.get("Process")), as_integer_or_text(line.get("Round")))
        rounds[key] = line

    # Participation: Section 7's formula, per process, as bounds and a presumed point.
    participation, live_at, status_at, changed = [], {}, {}, set()
    # hi_open and point_open hold what leaves a bound unknown: the key of a unit's own entry, or "" for any other row.
    state = defaultdict(lambda: {"lo": 0, "hi": 0, "point": 0, "hi_open": set(), "point_open": set()})
    status: dict[tuple[Any, str], str] = {}
    cohort_seen: set[Any] = set()
    cohort_notes: dict[Any, list[tuple[str, int, Any, str]]] = defaultdict(list)
    last_cohort_at: dict[Any, int] = {}
    entered: dict[tuple[Any, str], tuple[int, int | None, int | None]] = {}
    closed: set[Any] = set()
    open_units: dict[Any, dict[str, int]] = defaultdict(dict)
    live_single: dict[Any, set[str]] = defaultdict(set)
    cohort_members: dict[Any, set[str]] = defaultdict(set)
    group_ancestors: dict[tuple[Any, str], set[str]] = defaultdict(set)
    # A round's opening state: live at its Round opened row, plus same-day exits from the round before and
    # same-day re-entries into it, wherever the ledger places those rows.
    openings: dict[tuple[Any, Any], dict[str, Any]] = {}
    opened_on: dict[Any, tuple[tuple[Any, Any], dt.date | None]] = {}
    opening_reentries: set[tuple[Any, Any, Any]] = set()

    def apply(s: dict[str, Any], d_lo: int | None, d_hi: int | None, d_point: int | None,
              unit: str = "", lo_floor: int = 0) -> bool:
        """Add a signed change in live units; None is unbounded (d_lo below, d_hi above) or unknown.
        Returns True if lo, hi, or point underflowed below 0 before clamping."""
        raw_lo = None if d_lo is None else s["lo"] + d_lo
        raw_hi = None if (d_hi is None or s["hi_open"]) else s["hi"] + d_hi
        raw_point = None if (d_point is None or s["point_open"]) else s["point"] + d_point
        underflow = any(v is not None and v < 0 for v in (raw_lo, raw_hi, raw_point))
        if d_hi is None:
            s["hi_open"].add(unit)
        s["hi"] = max(0, s["hi"] + (d_hi or 0))
        if d_lo is None:
            s["lo"] = lo_floor if s["hi_open"] else min(lo_floor, s["hi"])
        else:
            s["lo"] = max(0, s["lo"] + d_lo)
        if d_point is None:
            s["point_open"].add(unit)
        s["point"] = max(0, s["point"] + (d_point or 0))
        return underflow

    def take_back(s: dict[str, Any], unit: str, added: tuple[int, int | None, int | None]) -> bool:
        """Remove exactly what a unit's own entry added; its exit repeats the entry's inexact count.
        Returns True if lo, hi, or point underflowed below 0 before clamping."""
        a_lo, a_hi, a_point = added
        raw_lo = s["lo"] - a_lo
        raw_hi = None if (a_hi is None or bool(s["hi_open"] - {unit})) else s["hi"] - (a_hi or 0)
        raw_point = None if (a_point is None or bool(s["point_open"] - {unit})) else s["point"] - (a_point or 0)
        underflow = any(v is not None and v < 0 for v in (raw_lo, raw_hi, raw_point))
        s["lo"] = max(0, s["lo"] - a_lo)
        if a_hi is None:
            s["hi_open"].discard(unit)
        s["hi"] = max(0, s["hi"] - (a_hi or 0))
        if a_point is None:
            s["point_open"].discard(unit)
        s["point"] = max(0, s["point"] - (a_point or 0))
        return underflow

    def live_of(s: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
        return s["lo"], None if s["hi_open"] else s["hi"], None if s["point_open"] else max(0, s["point"])

    def live(process: Any) -> tuple[int | None, int | None, int | None]:
        return live_of(state[process])

    def at_opening(event: str, row_round: Any, opening_round: Any) -> bool:
        return (isinstance(row_round, int) and isinstance(opening_round, int)
                and (event in EXIT_EVENTS and row_round < opening_round
                     or event == "Re-entered" and row_round == opening_round))

    for position, r in enumerate(whole):
        process, rnd = row_round(r)
        event, key = text(r.get("Event")), unit_key(r.get("Who"))
        admit = is_admit_entry(r)
        lo, hi, point, kind = count_bounds(r.get("Count"), r.get("Note"))
        change, delta, extra, own, full_cohort_exit = "", None, {}, None, False
        prior = status.get((process, key))
        if event in ENTRY_EVENTS or admit or event == "Re-entered":
            if event == "Re-entered":
                if prior != "exited":
                    note_review(r, "Re-entered without a recorded exit for this unit")
                change, delta = "re-entry", (lo, hi, point)
                status[(process, key)] = "live"
            elif prior == "live" or prior == "won":
                pass
            elif prior == "exited":
                if event in WHOLE_BIDS:
                    note_review(r, "bid after this unit's exit with no Re-entered row")
            elif (process, key) in scope_uncertain:
                change, delta = "entry (scope uncertain)", (0, hi, 0)
                status[(process, key)] = "live"
            elif event == "NDA signed" or process not in cohort_seen:
                change, delta = "entry", (lo, hi, point)
                status[(process, key)] = "live"
            else:
                # A party first seen bidding or admitted after cohort entries may belong to an open cohort (Section 2).
                # If no cohort remains open it is a new entrant; otherwise a cohort Note naming it settles
                # membership, a later contact row or explicit "less ..." exclusion makes it a new entrant.
                row_num = as_integer(r.get("#"))
                bidder_type = text(r.get("Type"))
                s = state[process]
                has_open_cohort = bool(cohort_notes[process]) and (bool(s["hi_open"]) or s["hi"] > len(live_single[process]))
                cohort_since = min((pos for _, pos, _, _ in cohort_notes[process]), default=last_cohort_at.get(process, position))
                contact = next((c for c in whole[cohort_since + 1:position]
                                if text(c.get("Event")) in CONTACT_EVENTS and unit_key(c.get("Who")) == key
                                and row_round(c)[0] == process), None)
                compatible = [note for _, _, note, ctype in cohort_notes[process] if _types_compatible(bidder_type, ctype)]
                if not has_open_cohort:
                    change, delta = "entry", (lo, hi, point)
                elif any(cohort_includes(note, key, row_num) for _, _, note, _ in cohort_notes[process]):
                    change, delta = "entry (cohort member)", (0, 0, 0)
                elif contact is not None:
                    change, delta = "entry (late contact)", (lo, hi, point)
                    note_review(r, f"first seen bidding after cohort entries; its own {text(contact.get('Event'))} row "
                                f"#{cell(contact.get('#'))} follows them and no cohort Note names it: counted as a new entrant (Section 2)")
                elif compatible and all(cohort_excludes(note, key, row_num) for note in compatible):
                    change, delta = "entry", (lo, hi, point)
                else:
                    # Section 2: a party that may belong to an earlier total counts inside it, in every bound.
                    change, delta = "entry (presumed cohort member)", (0, 0, 0)
                    note_review(r, "first seen bidding after cohort entries, and no cohort Note names it or cites its row: "
                                "counted inside the cohort (Section 2)")
                status[(process, key)] = "live"
            if change in OWN_ENTRIES:
                entered[(process, key)] = (lo, hi, point)
            is_cohort_entry = is_cohort(r) or (kind not in ("exact", "unknown (no Count: prefix)") and (lo, hi) != (1, 1))
            if change in OWN_ENTRIES and (lo, hi) != (1, 1) and is_cohort_entry:
                cohort_seen.add(process)
                cohort_notes[process].append((key, position, r.get("Note"), text(r.get("Type"))))
                last_cohort_at.setdefault(process, position)
            if change:
                open_units[process][key] = r.get("#")
                if (lo, hi) == (1, 1):
                    live_single[process].add(key)
                if change in ("entry (cohort member)", "entry (presumed cohort member)"):
                    cohort_members[process].add(key)
                else:
                    cohort_members[process].discard(key)
        elif event in EXIT_EVENTS or (event == "Merger agreement signed"
                                      and as_integer(r.get("Count")) == 1):
            signing = event == "Merger agreement signed"
            if signing and prior is None:
                note_review(r, "the signing party has no recorded entry")
            if prior in ("exited", "won"):
                note_review(r, ("an exit after this unit's signing" if prior == "won" else "a second exit for this unit")
                            + " with no Re-entered row; not subtracted again")
            elif prior is None and process not in cohort_seen:
                # No entry of its own and no earlier cohort to belong to: it was never counted, so nothing is subtracted.
                if not signing:
                    note_review(r, "exit of a Who with no recorded entry and no earlier cohort entry in its process; not subtracted")
                change = "win (no recorded entry)" if signing else "exit (no recorded entry)"
                status[(process, key)] = "won" if signing else "exited"
            else:
                if prior is None and not signing:
                    note_review(r, "exit of a Who with no recorded entry (a residual or members of an earlier cohort); subtracted")
                change, delta = ("win" if signing else "exit"), (lo, hi, point)
                status[(process, key)] = "won" if signing else "exited"
                open_units[process].pop(key, None)
                live_single[process].discard(key)
                own = entered.pop((process, key), None)
                full_cohort_exit = own is not None and own == (lo, hi, point)
                if full_cohort_exit and (lo != hi or point is None):
                    # The same inexact count as its own entry ("several"): the whole unit leaves.
                    change += " (takes back its entry)"
                else:
                    own = None
            if event in EXIT_EVENTS:
                # Inferred = Y marks an inferred event (Section 1), so on an exit it is an inferred exit.
                # Dropout (C1 baseline) vs. censoring (C2 robustness) applies strictly to bidder-side exits
                # (Withdrew / Did not submit); target exclusions are never labeled bidder dropouts or censored.
                inference = "inferred exit" if text(r.get("Inferred")) == "Y" else ""
                actor = EXIT_ACTOR[event]
                if actor == "bidder":
                    as_dropout = "dropout"
                    as_censoring = "censored" if inference else "dropout"
                else:
                    as_dropout = "target_exclusion"
                    as_censoring = "target_exclusion"
                extra = {
                    "exit_inferred": inference,
                    "exit_actor": actor,
                    "exit_reason": text(r.get("Exit reason")),
                    "exit__inferred_as_dropout": as_dropout,
                    "exit__inferred_as_censoring": as_censoring,
                }
        elif event == "Bidding group changed":
            d = group_change_delta(r, open_units[process], prior)
            if d is not None:
                change, delta = "group change", (d, d, d)
            else:
                change, delta = "group change", (-1, 1, None)
                note_review(r, "group change whose units before and after cannot be read from Count or Note; live counts widened by one each way")
            constituents = _group_constituents(r, open_units[process])
            if d is not None and d > 0:
                # Split into separate live units: pop the prior unit(s) and register each resulting member.
                split_members = _split_group_members(r)
                popped = {k for k in ([key] if prior == "live" else []) + constituents if k not in split_members}
                for m in popped:
                    status[(process, m)] = "exited"
                    open_units[process].pop(m, None)
                    live_single[process].discard(m)
                    entered.pop((process, m), None)
                if split_members:
                    for member in split_members:
                        status[(process, member)] = "live"
                        open_units[process][member] = r.get("#")
                        live_single[process].add(member)
                        group_ancestors[(process, member)].update(popped)
                elif prior is None:
                    status[(process, key)] = "live"
                    open_units[process][key] = r.get("#")
                    if as_integer(r.get("Count")) == 1:
                        live_single[process].add(key)
            else:
                renamed = _group_renamed_target(r) if d == 0 and prior == "live" else None
                target_unit = renamed if renamed and renamed != key else key
                popped = {k for k in constituents if k != target_unit}
                if target_unit != key and prior == "live":
                    popped.add(key)
                for m in popped:
                    status[(process, m)] = "exited"
                    open_units[process].pop(m, None)
                    live_single[process].discard(m)
                    entered.pop((process, m), None)
                if popped:
                    group_ancestors[(process, target_unit)].update(popped)
                if status.get((process, target_unit)) != "live":
                    # Section 7: this row counts the resulting unit, so its later bids are not new entries.
                    status[(process, target_unit)] = "live"
                    open_units[process][target_unit] = r.get("#")
                    if as_integer(r.get("Count")) == 1:
                        live_single[process].add(target_unit)
        elif event in ("Process terminated", "Process restarted"):
            target = process if event == "Process terminated" else (process - 1 if isinstance(process, int) else None)
            if target is not None and target not in closed:
                closed.add(target)
                before = live(target)
                state[target].update(lo=0, hi=0, point=0, hi_open=set(), point_open=set())
                for k in list(open_units[target]):
                    status[(target, k)] = "exited"
                open_units[target].clear()
                live_single[target].clear()
                cohort_members[target].clear()
                cohort_notes[target].clear()
                cohort_seen.discard(target)
                last_cohort_at.pop(target, None)
                recorded = as_integer(r.get("Count"))
                if recorded is None and kind == "unknown (no Count: prefix)":
                    # A marker that closes no participation leaves Count blank (column 20): it records nothing closed.
                    lo, hi, point, kind = None, None, None, "blank"
                    if before[2] != 0:
                        open_now = before[2] if before[2] is not None else "an unknown number of"
                        note_review(r, f"closure Count is blank, but the ledger leaves {open_now} unit(s) open in process {target}")
                elif recorded is not None and before[2] is not None and recorded != before[2]:
                    note_review(r, f"closure Count {recorded} differs from the {before[2]} units the ledger leaves open in process {target}")
                # The closure takes the closed process's live counts to zero. Its row carries that process and the change,
                # so the changes of each process sum to its live counts.
                restart = f" (a Process restarted row of process {process})" if target != process else ""
                participation.append({**base_cols(deal, r, target, rnd if target == process else ""), "change": "process closure",
                                      "inferred": text(r.get("Inferred")),
                                      "count_kind": kind, "count_lo": lo, "count_hi": hi, "count_point": point,
                                      "delta_lo": -before[0], "delta_hi": None if before[1] is None else -before[1],
                                      "delta_point": None if before[2] is None else -before[2],
                                      "live_lo": 0, "live_hi": 0, "live_point": 0, "flag": text(r.get("Flag")),
                                      "note": f"closes process {target}{restart}; live before: {before}"})
            live_at[id(r)] = live(process)
            status_at[id(r)] = status.get((process, key))
            continue
        elif event == "Round opened":
            change, (lo, hi, point, kind) = "round opening", (None, None, None, "")
        if delta is not None:
            if own is not None:
                delta = (-own[0], None if own[1] is None else -own[1], None if own[2] is None else -own[2])
            elif change in ("exit", "win"):
                lo_, hi_, point_ = delta
                delta = (None if hi_ is None else -hi_, -(lo_ or 0), None if point_ is None else -point_)
            targets = [state[process]]
            opening = opened_on.get(process)
            if opening and as_date(r.get("Sort date")) == opening[1] and at_opening(event, rnd, opening[0][1]):
                targets.append(openings[opening[0]])
                if event == "Re-entered":
                    opening_reentries.add((process, rnd, cell(r.get("#"))))
            before_live = live(process)
            lo_floor = sum(1 for k in live_single[process] if (process, k) not in scope_uncertain)
            for s in targets:
                if own is not None:
                    underflow = take_back(s, key, own)
                else:
                    underflow = apply(s, *delta, unit=key if change in OWN_ENTRIES else "", lo_floor=lo_floor)
                if underflow and s is state[process]:
                    note_review(
                        r,
                        f"{change} underflows live count below zero in process {process} "
                        f"(before: {before_live[0]}-{before_live[1] if before_live[1] is not None else 'open'}, "
                        f"point {before_live[2] if before_live[2] is not None else 'open'}); clamped to 0",
                    )
            if full_cohort_exit:
                cohort_notes[process] = [entry for entry in cohort_notes[process] if entry[0] != key]
            s = state[process]
            if not (bool(s["hi_open"]) or s["hi"] > len(live_single[process])):
                for ck in list(open_units[process]):
                    if ck not in live_single[process]:
                        open_units[process].pop(ck, None)
                cohort_notes[process].clear()
                last_cohort_at.pop(process, None)
            if not s["hi_open"] and s["hi"] == 0:
                for ck in list(cohort_members[process]):
                    open_units[process].pop(ck, None)
                    live_single[process].discard(ck)
                cohort_members[process].clear()
        if change:
            if event != "Round opened":
                changed.add(id(r))
            live_lo, live_hi, live_point = live(process)
            participation.append({
                **base_cols(deal, r, process, rnd), "change": change, "inferred": text(r.get("Inferred")), **extra,
                "count_kind": kind, "count_lo": lo, "count_hi": hi, "count_point": point,
                **(dict(zip(("delta_lo", "delta_hi", "delta_point"), delta)) if delta else {}),
                "live_lo": live_lo, "live_hi": live_hi, "live_point": live_point, "flag": text(r.get("Flag")),
                "note": text(r.get("Note"))})
        live_at[id(r)] = live(process)
        status_at[id(r)] = status.get((process, key))
        if event == "Round opened":
            s = state[process]
            openings[(process, rnd)] = {**s, "hi_open": set(s["hi_open"]), "point_open": set(s["point_open"])}
            opened_on[process] = ((process, rnd), as_date(r.get("Sort date")))
        if kind == "range":
            note_review(r, "the Note gives a numeric Count range: read as honest [lo, hi] bounds (Section 2); verify the filing states this range")
        if kind.startswith("unknown (") and (event in ENTRY_EVENTS | EXIT_EVENTS | {"Re-entered"} or admit):
            note_review(r, f"Count is blank and the Note gives no parseable 'Count: ...' ({kind})")
        if kind == "residual of a stated range" and (event in ENTRY_EVENTS | EXIT_EVENTS | {"Re-entered"} or admit):
            note_review(r, f"the Note gives a numeric Count range less named parties it may include, so the residual is "
                        f"read as [{lo}, {hi}]" + (" (it may be empty)" if lo == 0 else ""))
        elif kind.startswith("residual of a qualified total") and (event in ENTRY_EVENTS | EXIT_EVENTS | {"Re-entered"} or admit):
            note_review(r, f"the Count qualifier bounds a total less named parties it may include, so the residual's size is "
                        f"unknown: read as at least {lo}" + (" (it may be empty)" if lo == 0 else ""))
    for process in sorted(set(open_units) | set(state), key=str):
        units = open_units.get(process, {})
        end_lo, end_hi, end_point = live(process)
        if process not in closed and (end_point != 0 or end_hi != 0 or bool(units)):
            names = ", ".join(sorted(units)) or "none under their own names"
            review.append({"sheet": "Deal ledger", "row": "", "who": "", "issue": f"process {process} ends with {end_point if end_point is not None else 'an unknown number of'} live unit(s) "
                           f"(bounds {end_lo}-{end_hi if end_hi is not None else 'open'}): open at the filing cutoff, or an exit is missing. Open under their own names: {names}"})

    # Bids.
    bids, previous, bid_rows, last_priced = [], {}, {}, {}
    price_streak: dict[tuple[Any, str], tuple[tuple[float | None, float | None, str, float | None], set[str]]] = {}
    bid_readings: dict[int, set[str]] = {}
    spell_reset: dict[tuple[Any, str], int] = {}
    for r in whole:
        event = text(r.get("Event"))
        process, rnd = row_round(r)
        key = unit_key(r.get("Who"))
        if event in EXIT_EVENTS | {"Re-entered"}:
            # Withdrawal / re-entry clears the bidder's active price streak and prior formality qualification (Section 5, Section 6).
            price_streak.pop((process, key), None)
            previous.pop((process, key), None)
            last_priced.pop((process, key), None)
            reset_num = as_integer(r.get("#"))
            if reset_num is not None:
                spell_reset[(process, key)] = reset_num
            continue
        if event not in WHOLE_BIDS:
            continue
        low, high = number(r.get("Price low")), number(r.get("Price high"))
        cvr_flag = text(r.get("CVR/earnout"))
        cvr = number(r.get("CVR/earnout value"))
        price_key = (low, high, cvr_flag, cvr)
        # A Same-offer row (Section 5: "Same as #n") copies #n's price; it is a restatement, never a same-price revision.
        same_as = SAME_AS_RE.match(text(r.get("Note")))
        same_offer_of = int(same_as.group(1)) if same_as else None
        # Section 5: a return to an older price is a revision, so a "Same as #n" row after a different stated price
        # of this bidder in the same process is a price observation. A post-re-entry bid starts a new participation spell.
        returns_to_older, after_reentry = False, False
        source, source_key, same_unit, same_offer_valid = None, "", False, False
        if same_offer_of is not None:
            source, number_here = bid_rows.get(same_offer_of), as_integer(r.get("#"))
            source_key = unit_key(source.get("Who")) if source is not None else ""
            same_unit = source_key == key or source_key in group_ancestors.get((process, key), ())
            between = last_priced.get((process, key)) or (last_priced.get((process, source_key)) if source_key else None)
            if (source is None or row_round(source)[0] != process or not same_unit
                    or number_here is None or same_offer_of >= number_here):
                note_review(r, f"'Same as #{same_offer_of}' does not point to an earlier whole-company bid row of this bidder in the same process (Section 5)")
            elif same_offer_of < spell_reset.get((process, key), -1):
                after_reentry = True
                note_review(r, f"'Same as #{same_offer_of}' points across an intervening exit or re-entry: a post-re-entry bid starts "
                            "a new participation spell and is counted as a fresh price observation (Section 5)")
            else:
                same_offer_valid = True
                if (number(source.get("Price low")), number(source.get("Price high"))) != (low, high):
                    note_review(r, f"a Same-offer row whose prices differ from #{same_offer_of}'s (Section 5 copies the price)")
                elif between and between[0] > same_offer_of and between[1:] != (low, high):
                    returns_to_older = True
                    note_review(r, f"'Same as #{same_offer_of}' follows #{between[0]} at a different price: a return to an older "
                                "price is a revision (Section 5), so the row is counted as a price observation")
        same = ""
        prior = previous.get((process, key))
        if event == "Bid" and same_offer_of is None and prior and (low, high) != (None, None) and price_key == prior:
            same = "Y"
        if (low, high) != (None, None):
            previous[(process, key)] = price_key
        if (low, high) != (None, None) and as_integer(r.get("#")) is not None:
            last_priced[(process, key)] = (as_integer(r.get("#")), low, high)
        if as_integer(r.get("#")) is not None:
            bid_rows[as_integer(r.get("#"))] = r
        # A blank or invalid price is no price observation under either variant.
        price_kind = upfront_price_kind(r)
        usable = price_kind in USABLE_PRICE_KINDS
        if price_kind == "invalid" and not any(not is_blank(r.get(c)) and valid_price(r.get(c)) is None
                                               for c in ("Price low", "Price high")):
            note_review(r, "Price low is above Price high (a reversed range): upfront_price_kind invalid, no price observation")
        kind, s_lo, s_hi = stock_bounds(r.get("Stock %"), r.get("Note"))
        lo, hi, point, _ = count_bounds(r.get("Count"), r.get("Note"))
        formality, level = text(r.get("Formality")), text(r.get("Conditions"))
        t0 = formality if formality in ("Formal", "Informal") else ""
        finality = text(rounds.get((process, rnd), {}).get("Finality"))
        if isinstance(rnd, int) and rnd >= 1 and (process, rnd) not in rounds:
            note_review(r, f"bid in process {process} round {rnd}, which has no Rounds line (T3 reads it as not final)")
        if t0 == "Formal" and level not in CONDITIONS:
            note_review(r, (f"Conditions {level!r} is not a listed value" if level else "Conditions is blank")
                        + " on a Formal bid: T1 reads it as not Heavy (Formal), T1u as not None or Light (Informal)")
        t1 = reading(t0, level != "Heavy")
        t1u = reading(t0, level in ("None", "Light"))
        # T2 removes Formal from a range, a one-sided bound or an invalid price; a blank price (no stated price, or an
        # unsplittable package, Section 5) keeps T0. T1_T2 applies both T1 and T2. Round 0, post and a round with no
        # Rounds line are not final.
        t2 = reading(t0, price_kind in T2_FORMAL_PRICE_KINDS)
        t1_t2 = reading(t0, level != "Heavy" and price_kind in T2_FORMAL_PRICE_KINDS)
        t3 = reading(t0, finality in FINAL and isinstance(rnd, int) and rnd >= 1)
        reading_map = {"T0": t0, "T1": t1, "T1u": t1u, "T2": t2, "T1_T2": t1_t2, "T3": t3}
        current_formal = {name for name in UPGRADE_READINGS if reading_map[name] == "Formal"}
        upgraded_readings: list[str] = []
        if usable:
            streak = price_streak.get((process, key))
            source_matches_price = (
                same_offer_valid
                and source is not None
                and (number(source.get("Price low")), number(source.get("Price high")),
                     text(source.get("CVR/earnout")), number(source.get("CVR/earnout value"))) == price_key
            )
            if (streak is None and source_matches_price
                    and source_key in group_ancestors.get((process, key), ())):
                streak = (price_key, set(bid_readings.get(same_offer_of, set())))
            same_price_streak = not returns_to_older and not after_reentry and (
                (streak is not None and streak[0] == price_key) or source_matches_price
            )
            if same_price_streak:
                seen_formal = (
                    streak[1]
                    if (streak is not None and streak[0] == price_key)
                    else set(bid_readings.get(same_offer_of, set()))
                )
                upgraded_readings = [name for name in UPGRADE_READINGS if name in (current_formal - seen_formal)]
                price_streak[(process, key)] = (price_key, seen_formal | current_formal)
            else:
                price_streak[(process, key)] = (price_key, set(current_formal))
        formal_upgrade = int("T1" in upgraded_readings)
        formal_upgrade_readings = ";".join(upgraded_readings)
        fresh_offer = same_offer_of is None or after_reentry
        if as_integer(r.get("#")) is not None:
            bid_readings[as_integer(r.get("#"))] = set(current_formal)
        # Package = upfront + CVR/earnout value; missing where a CVR is marked but its value is not given. package_basis
        # says what the sum is, so packages on different bases are not read as comparable (Section 5).
        # A price cell the checker rejects gives no package (price_low/high still show the cell as read).
        cvr_unvalued = cvr_flag == "Y" and cvr is None
        invalid = [c for c in ("Price low", "Price high") if not is_blank(r.get(c)) and valid_price(r.get(c)) is None]
        package = (lambda p: None if p is None or cvr_unvalued or invalid or price_kind == "invalid" else p + (cvr or 0))
        basis, basis_issue = package_basis(r, low, high, cvr)
        if basis_issue:
            note_review(r, basis_issue)
        for column in invalid:
            note_review(r, f"{column} {r.get(column)!r} is not a positive number: T2 reads it as not a single price, and there "
                        "is no package; price_low/price_high show the cell as read")
        live_lo, live_hi, live_point = live_at.get(id(r), (None, None, None))
        if rnd != "post" and status_at.get(id(r)) != "won" and (live_lo == 0 or live_hi == 0 or live_point == 0):
            note_review(r, f"pre-signing whole-company bid with zero live units "
                        f"(live {live_lo}-{live_hi if live_hi is not None else 'open'}, "
                        f"point {live_point if live_point is not None else 'open'})")
        bids.append({
            **base_cols(deal, r, process, rnd), "count": cell(r.get("Count")), "count_lo": lo, "count_hi": hi,
            "price_low": low, "price_high": high, "upfront_price_kind": price_kind, "cvr_earnout": text(r.get("CVR/earnout")), "cvr_value": cvr,
            "package_low": package(low), "package_high": package(high), "package_basis": basis,
            "stock_pct": cell(r.get("Stock %")), "stock_kind": kind, "stock_lo": s_lo, "stock_hi": s_hi,
            "all_cash": all_cash(r), "formality": formality, "conditions": level,
            **{c.lower().replace(" ", "_"): text(r.get(c)) for c in ("Due diligence", "Financing", "Regulatory", "Antitrust", "Exclusivity")},
            "inferred": text(r.get("Inferred")), "flag": text(r.get("Flag")), "same_offer_of": same_offer_of,
            "returns_to_older_price": int(returns_to_older),
            "same_price_revision": same,
            "formal_upgrade": formal_upgrade,
            "formal_upgrade_readings": formal_upgrade_readings,
            # Section 5 & Section 6: pure Same-offer reiterations and within-stage legal tweaks are deduplicated
            # for the baseline T1 price sample, while T1 Informal -> Formal / condition-clearing upgrades
            # (formal_upgrade == 1), returns to an older price, and post-re-entry bids are preserved.
            # Robustness specs (T0, T1u, T1_T2, T3) read formal_upgrade_readings without leaking into baseline T1.
            "price_obs__same_price_as_new": 1 if usable and (fresh_offer or returns_to_older or formal_upgrade) else 0,
            "price_obs__same_price_as_terms": 1 if usable and ((fresh_offer and not same) or returns_to_older or formal_upgrade) else 0,
            "round_finality": finality, "T0": t0, "T1": t1, "T1u": t1u, "T2": t2, "T1_T2": t1_t2, "T3": t3,
            "live_lo": live_lo, "live_hi": live_hi, "live_point": live_point, "note": text(r.get("Note"))})

    # Rounds.
    deadline_log, round_rows = [], []
    deadline_rows = Counter(row_round(r) for r in whole if text(r.get("Event")) == "Deadline")
    opening_live = {key: live_of(s) for key, s in openings.items()}
    # The most live units at any point in a round: its opening state, then the state after each row that changes a
    # count. A row placed before a same-day exit at the opening would overstate it, and other rows change nothing.
    max_hi = defaultdict(int, {key: live[1] for key, live in opening_live.items()})
    for r in whole:
        key = row_round(r)
        if key in opening_live and id(r) not in changed:
            continue
        hi_now = live_at.get(id(r), (None, None, None))[1]
        max_hi[key] = None if hi_now is None or max_hi[key] is None else max(max_hi[key], hi_now)
    # Who was in counts the bidders admitted to a round or entering it (Section 8): the units live at its opening, plus each
    # entry and re-entry not already included in that opening. A unit that later leaves and re-enters counts twice,
    # so this is an upper bound. It differs from live_max_hi, the most units present at one time.
    admitted_most: dict[tuple[Any, Any], int | None] = {key: live[1] for key, live in opening_live.items()}
    opened_rounds = set()
    for record in participation:
        key = (record["process"], record["round"])
        if record["change"] == "round opening":
            opened_rounds.add(key)
        elif key in opened_rounds and (
            record["change"].startswith("entry")
            or record["change"] == "re-entry"
            or (record["change"] == "group change" and (record.get("delta_hi") or 0) > 0)
        ):
            if (*key, record["row"]) in opening_reentries:
                continue
            added = record.get("delta_hi")
            admitted_most[key] = None if added is None or admitted_most[key] is None else admitted_most[key] + added
    for (process, rnd), line in rounds.items():
        values = split_outcomes(line.get("Deadline outcome"))
        classes = []
        if not values:
            deadline_log.append({"process": process, "round": rnd, "position": 1, "value": "", "class": "not reached"})
        for i, value in enumerate(values, 1):
            found = deadline_class(value)
            if found is None:
                note_review(line, f"Deadline outcome value {value!r} matches no label; class missing", "Rounds")
                found = "unmapped"
            classes.append(found)
            deadline_log.append({"process": process, "round": rnd, "position": i, "value": value, "class": found})
        reached = []
        for part in re.split(r"\s*(?:→|->|;(?![^()]*\)))\s*", text(line.get("Due dates"))):
            if re.search(r"superseded|future at filing", part, re.IGNORECASE):
                continue
            reached += re.findall(r"\d{1,2}/\d{1,2}/\d{4}", part)[:1]
        dated = [c for c in classes if c not in ("no deadline",)]
        if len(dated) != deadline_rows[(process, rnd)]:
            note_review(line, f"process {process} round {rnd}: {len(dated)} deadline outcome(s) but {deadline_rows[(process, rnd)]} Deadline row(s) in the ledger", "Rounds")
        units = defaultdict(lambda: (0, 0))
        for b in bids:
            if (b["process"], b["round"]) == (process, rnd):
                lo, hi = units[b["unit"]]
                units[b["unit"]] = (max(lo, b["count_lo"] or 0), None if b["count_hi"] is None or hi is None else max(hi, b["count_hi"]))
        bid_lo = sum(lo for lo, _ in units.values())
        bid_hi = None if any(hi is None for _, hi in units.values()) else sum(hi for _, hi in units.values())
        received = leading_integer(line.get("Bids received"))
        if received is None:
            check = "not compared"
        elif received >= bid_lo and (bid_hi is None or received <= bid_hi):
            check = "ok"
        else:
            check = "mismatch"
            note_review(line, f"process {process} round {rnd}: Bids received says {received}; the ledger's whole-company bid rows give {bid_lo}-{bid_hi if bid_hi is not None else 'open'}", "Rounds")
        admitted = leading_integer(line.get("Who was in"))
        open_lo, open_hi, open_point = opening_live.get((process, rnd)) or (None, None, None)
        admitted_hi = admitted_most.get((process, rnd))
        if admitted is not None and admitted_hi is not None and admitted > admitted_hi:
            note_review(line, f"process {process} round {rnd}: Who was in says {admitted}, more than the bidders the ledger admits to "
                        f"the round or enters in it (at most {admitted_hi}); Section 8 counts admitted bidders, not contacts", "Rounds")
        if admitted is not None and open_lo is not None and admitted < open_lo:
            note_review(line, f"process {process} round {rnd}: Who was in says {admitted}, fewer than the {open_lo} unit(s) "
                        f"live at round opening (may reflect an uninvited/undo carryover under Section 7, or a missing exit before opening)", "Rounds")
        round_rows.append({
            "deal": deal, "process": process, "round": rnd, "opened": cell(as_date(line.get("Opened"))),
            "how_opened": text(line.get("How opened")), "finality": text(line.get("Finality")),
            "who_was_in": text(line.get("Who was in")), "who_was_in_count": admitted,
            "due_dates": text(line.get("Due dates")), "due_dates_reached": "; ".join(reached),
            "deadline_outcome": text(line.get("Deadline outcome")), "deadline_values": "; ".join(values) or "(blank)",
            "deadline_classes": "; ".join(classes) or "not reached",
            "deadline_rows": deadline_rows[(process, rnd)], "bids_received": text(line.get("Bids received")),
            "bids_received_count": received, "bidders_bid_lo": bid_lo, "bidders_bid_hi": bid_hi,
            "bidders_bid": "; ".join(sorted(units)), "bids_received_check": check,
            "live_open_lo": open_lo, "live_open_hi": open_hi, "live_open_point": open_point,
            "live_max_hi": max_hi.get((process, rnd)), "admitted_hi": admitted_hi, "how_it_ended": text(line.get("How it ended"))})
    ledger_rounds = {row_round(r) for r in whole if isinstance(row_round(r)[1], int) and row_round(r)[1] >= 1}
    for key in sorted(ledger_rounds - set(rounds), key=str):
        review.append({"sheet": "Rounds", "row": "", "who": "", "issue": f"process {key[0]} round {key[1]} has ledger rows but no Rounds line"})

    # Deal facts, per process.
    facts = ledger["facts"]
    screen = auction_screen(fact(facts, "Auction screen"))
    whole_bids = fact(facts, WHOLE_COMPANY_FIELDS)
    processes = sorted({p for p, _ in rounds} | {row_round(r)[0] for r in whole} | set(screen), key=str)
    moe = [r for r in rows if re.search(r"merger[- ]of[- ]equals", text(r.get("Note")), re.IGNORECASE)]
    recorded_initiation = fact(facts, "Initiation")
    deal_rows = []
    for process in processes:
        s = screen.get(process, {})
        process_rows = [r for r in whole if row_round(r)[0] == process]
        proc_uncertain = {k for p, k in scope_uncertain if p == process}
        init = derive_process_initiation(process_rows, proc_uncertain, recorded_initiation, check_recorded=(process == 1))
        first, derived, check = init["first"], init["derived"], init["check"]
        if init["skipped_partial"] is not None:
            note_review(init["skipped_partial"], f"process {process}: the first initiating row belongs to a partial-only candidate with no exit row; "
                        "initiation_first_event uses " + (f"#{cell(first.get('#'))} {text(first.get('Event'))}" if first else "no row"))
        if check == "differs":
            review.append({"sheet": "Deal facts", "row": "", "who": "", "issue":
                           f"Initiation is {recorded_initiation!r}, but Section 8's rule gives {derived} from "
                           f"#{cell(first.get('#'))} {text(first.get('Event'))} in process 1"})
        met = {"Met": 1, "Not met": 0}.get(s.get("status"))
        whole_flag = 1 if whole_bids.startswith("Yes") else 0 if whole_bids.startswith("No") else None
        deal_rows.append({
            "deal": deal, "process": process, "target": fact(facts, "Target"), "acquirer": fact(facts, "Acquirer"),
            "acquirer_type": fact(facts, "Acquirer type"), "agreed_price": fact(facts, "Agreed price and consideration"),
            "merger_signed": fact(facts, "Merger agreement signed"), "merger_announced": fact(facts, "Merger announced"),
            "filing": fact(facts, "Filing type and date"), "background_pages": fact(facts, "Background pages"),
            "number_of_processes": fact(facts, "Number of processes"),
            "earlier_approaches": fact(facts, EARLIER_APPROACHES_FIELDS),
            "currency_units": fact(facts, "Currency and units of bid prices"),
            "auction_screen": s.get("text", ""), "auction_status": s.get("status", ""),
            "auction_count_lo": s.get("lo"), "auction_count_hi": s.get("hi"), "auction_met": met,
            "whole_company_bids": whole_bids, "whole_company": whole_flag,
            "estimation_sample": None if met is None or whole_flag is None else int(met == 1 and whole_flag == 1),
            "initiation_recorded": recorded_initiation, "initiation_first_event": derived,
            "initiation_first_row": f"#{cell(first.get('#'))} {text(first.get('Event'))}" if first else "",
            "initiation_check": check,
            "merger_of_equals_rows": "; ".join(f"#{cell(r.get('#'))}" for r in moe)})
        if not s:
            warnings.append(f"process {process}: no Auction screen entry could be parsed")

    others = [{**base_cols(deal, r, *row_round(r)), "reason": reason, "count": cell(r.get("Count")),
               "price_low": number(r.get("Price low")), "price_high": number(r.get("Price high")),
               "stock_pct": cell(r.get("Stock %")), "formality": text(r.get("Formality")),
               "conditions": text(r.get("Conditions")), "flag": text(r.get("Flag")), "note": text(r.get("Note"))}
              for r, reason in other_scope]
    # The Questions sheet as it stands: the open source questions a reviewer answers (Section 8 traceability).
    questions = [{"deal": deal, **dict(zip(QUESTION_COLUMNS[1:], (text(q.get(c)) for c in SCHEMA_QUESTION_COLUMNS)))}
                 for q in ledger["questions"]]
    return {"bids": bids, "other_scope": others, "rounds": round_rows, "participation": participation,
            "deal": deal_rows, "questions": questions, "deadline_outcomes": deadline_log, "review": review, "warnings": warnings}


def row_round(r: dict[str, Any]) -> tuple[Any, Any]:
    """(Process, Round) as integers where they are integers; Round may be "post"."""
    rnd = as_integer_or_text(r.get("Round"))
    return as_integer_or_text(r.get("Process")), rnd if rnd is not None else text(r.get("Round"))


def base_cols(deal: str, r: dict[str, Any], process: Any, rnd: Any) -> dict[str, Any]:
    return {"deal": deal, "process": process, "round": rnd, "row": cell(r.get("#")), "when": text(r.get("When")),
            "sort_date": cell(as_date(r.get("Sort date"))), "date_from": cell(as_date(r.get("Date from"))),
            "date_to": cell(as_date(r.get("Date to"))), "who": text(r.get("Who")), "unit": unit_key(r.get("Who")),
            "type": text(r.get("Type")), "event": text(r.get("Event"))}


# ---- output ------------------------------------------------------------------------------------

def check_outside_data(path: Path, option: str = "--out") -> None:
    """Refuse an output path in or under extraction/, raw_filing/ or ref/."""
    path = path.resolve()
    for part in FORBIDDEN_OUT:
        forbidden = (PROJECT / part).resolve()
        if path == forbidden or forbidden in path.parents:
            raise DeriveError(f"{option} must not be under {PROJECT / part}/")


def check_out(out: Path) -> None:
    check_outside_data(out)
    out = out.resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise DeriveError(f"--out {out} exists and is not an empty folder; choose a new one")


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: cell(row.get(c)) for c in columns})


def manifest_complete(manifest: dict[str, Any]) -> list[str]:
    """The manifest keys that are missing or empty where a value is required."""
    missing = [k for k in MANIFEST_KEYS if k not in manifest]
    for key in ("path", "sha256", "kind"):
        if not manifest.get("input", {}).get(key):
            missing.append(f"input.{key}")
    if not manifest.get("ledger_schema"):
        missing.append("ledger_schema")
    if any(d.get("class") in (None, "", "unmapped") for d in manifest.get("deadline_outcomes", [])):
        missing.append("deadline_outcomes.class")
    return missing


def code_identity() -> dict[str, Any]:
    """The code that made the outputs: the checkout's commit, where git can read it, and the tools' file hashes,
    which also show a local change the commit does not."""
    try:
        done = subprocess.run(["git", "-C", str(PROJECT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        commit = done.stdout.strip() if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        commit = None
    return {"git_commit": commit, "derive_analysis_sha256": sha256(Path(__file__).resolve()),
            "check_lean_sha256": sha256(Path(check_lean.__file__).resolve()),
            "schema_sha256": sha256(Path(schema.__file__).resolve())}


def known_deals() -> set[str]:
    """Deal slugs of the seed, to read a slug from a file name."""
    known: set[str] = set()
    try:
        with (PROJECT / "ref/seed.csv").open(newline="", encoding="utf-8") as handle:
            known |= {row["deal"] for row in csv.DictReader(handle) if row.get("deal")}
    except (OSError, KeyError):
        pass
    return known


def deal_from_name(workbook: Path, source: dict[str, Any] | None, known: set[str]) -> tuple[str, str | None]:
    """The deal slug from a file name, as the cockpit names downloads, and a warning when it is a guess.

    Cockpit downloads are "{slug}-{version}.xlsx", "{slug}-{version}-with-source.xlsx" and
    "{slug}-working-r{N}.xlsx"; the Source sheet's version ID, when present, is stripped as well.
    """
    stem = re.sub(r"-with-source$", "", workbook.stem)
    stem = re.sub(r"-working(?:-r\d+)?$", "", stem)
    version = next((text(v) for k, v in (source or {}).items() if k.startswith("Version ID") and text(v)), "")
    if version and stem.endswith("-" + version):
        stem = stem[: -len(version) - 1]
    if stem in known:
        return stem, None
    prefixes = [k for k in known if stem.startswith(k + "-")]
    if prefixes:
        slug = max(prefixes, key=len)
        return slug, f"deal slug {slug!r} read from the file name {workbook.name}; give --deal if that is wrong"
    return stem, f"deal slug {stem!r} from the file name {workbook.name} is not a known deal (seed.csv); give --deal"


def run(workbook: Path, out: Path, deal: str | None = None) -> dict[str, Any]:
    ledger = load(workbook)
    guessed = None
    if not deal:
        deal, guessed = deal_from_name(workbook, ledger["source"], known_deals())
    result = derive(ledger, deal)
    if guessed:
        result["warnings"].insert(0, guessed)
    out.mkdir(parents=True, exist_ok=True)
    tables = {"bids.csv": (BID_COLUMNS, result["bids"]), "other_scope.csv": (OTHER_COLUMNS, result["other_scope"]),
              "rounds.csv": (ROUND_COLUMNS, result["rounds"]), "participation.csv": (PARTICIPATION_COLUMNS, result["participation"]),
              "deal.csv": (DEAL_COLUMNS, result["deal"]), "questions.csv": (QUESTION_COLUMNS, result["questions"])}
    for name, (columns, rows) in tables.items():
        write_csv(out / name, columns, rows)
    kind = "five-sheet cockpit download" if ledger["source"] is not None else "four-sheet workbook"
    manifest = {
        "tool": "derive_analysis.py", "tool_version": TOOL_VERSION, "code": code_identity(),
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "deal": deal,
        "input": {"path": str(workbook), "sha256": sha256(workbook), "kind": kind, "sheets": ledger["sheets"],
                  "source_sheet": ledger["source"]},
        "ledger_schema": ledger["schema"], "checker_version": check_lean.CHECKER_VERSION,
        "readings": dict(READINGS_MANIFEST),
        "switches": SWITCHES,
        "deadline_outcomes": result["deadline_outcomes"],
        "outputs": {name: len(rows) for name, (_, rows) in tables.items()},
        "review": result["review"], "warnings": result["warnings"],
    }
    manifest["incomplete"] = manifest_complete(manifest)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False, default=cell) + "\n", encoding="utf-8")
    return manifest


def compare_derived(
    left: dict[str, Any],
    right: dict[str, Any],
    labels: tuple[str, str] = ("left", "right"),
) -> dict[str, Any]:
    """Compare two derive() outputs on derived econometric moments (deal, rounds, bids, participation)."""
    a_lbl, b_lbl = labels
    diffs: list[dict[str, Any]] = []

    def rec(section: str, key: Any, field: str, a_val: Any, b_val: Any) -> None:
        if a_val != b_val:
            diffs.append({"section": section, "key": key, "field": field, a_lbl: a_val, b_lbl: b_val})

    def deal_map(res: dict[str, Any]) -> dict[Any, dict[str, Any]]:
        fields = ("auction_status", "auction_count_lo", "auction_count_hi", "estimation_sample", "initiation_recorded", "initiation_first_event")
        return {row["process"]: {f: row.get(f) for f in fields} for row in res["deal"]}

    def round_map(res: dict[str, Any]) -> dict[str, dict[str, Any]]:
        fields = ("opened", "finality", "who_was_in_count", "deadline_classes", "bids_received_count", "live_open_lo", "live_open_hi", "admitted_hi")
        return {f"P{row['process']}R{row['round']}": {f: row.get(f) for f in fields} for row in res["rounds"]}

    def bid_summary(res: dict[str, Any]) -> dict[str, Any]:
        bids = res["bids"]
        return {
            "total": len(bids),
            "price_obs_new": sum(b.get("price_obs__same_price_as_new", 0) for b in bids),
            "price_obs_terms": sum(b.get("price_obs__same_price_as_terms", 0) for b in bids),
            "formal_upgrades": sum(b.get("formal_upgrade", 0) for b in bids),
            **{f"{r}_formal": sum(1 for b in bids if b.get(r) == "Formal") for r in FORMALITY_READINGS},
        }

    def part_summary(res: dict[str, Any]) -> dict[Any, dict[str, Any]]:
        by_proc: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        for row in res["participation"]:
            by_proc[row["process"]].append(row)
        out = {}
        for proc, items in by_proc.items():
            last = items[-1]
            out[proc] = {
                "entries": sum(1 for r in items if r["change"].startswith("entry")),
                "reentries": sum(1 for r in items if r["change"] == "re-entry"),
                "exits": sum(1 for r in items if r["change"].startswith("exit")),
                "inferred_exits": sum(1 for r in items if r.get("exit_inferred")),
                "end_live": [last.get("live_lo"), last.get("live_hi"), last.get("live_point")],
            }
        return out

    for section, fn in (("deal", deal_map), ("rounds", round_map), ("participation", part_summary)):
        lm, rm = fn(left), fn(right)
        for key in sorted(lm.keys() | rm.keys(), key=str):
            la, rb = lm.get(key), rm.get(key)
            if la is None or rb is None:
                rec(section, key, "present", la is not None, rb is not None)
                continue
            for field in la:
                rec(section, key, field, la[field], rb[field])
    lb, rb = bid_summary(left), bid_summary(right)
    for field in lb:
        rec("bids", "all", field, lb[field], rb[field])
    return {
        "labels": [a_lbl, b_lbl],
        "summary": {a_lbl: {"bids": lb, "rounds": len(left["rounds"]), "review": len(left["review"])},
                    b_lbl: {"bids": rb, "rounds": len(right["rounds"]), "review": len(right["review"])}},
        "diffs": diffs,
    }


def run_stack(workbooks: list[Path], out: Path) -> dict[str, Any]:
    """Stack multiple Version 1 workbooks into one set of estimation CSVs plus one manifest.json."""
    if not workbooks:
        raise DeriveError("at least one workbook is required")
    known = known_deals()
    stacked: dict[str, list[dict[str, Any]]] = {
        "bids": [], "other_scope": [], "rounds": [], "participation": [], "deal": [], "questions": [],
    }
    inputs: list[dict[str, Any]] = []
    deadline_outcomes: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_deals: dict[str, Path] = {}
    for workbook in workbooks:
        ledger = load(workbook)
        deal, guessed = deal_from_name(workbook, ledger["source"], known)
        if deal in seen_deals:
            raise DeriveError(f"duplicate deal slug {deal!r} in stack ({seen_deals[deal].name} and {workbook.name})")
        seen_deals[deal] = workbook
        result = derive(ledger, deal)
        if guessed:
            warnings.append(f"{deal}: {guessed}")
        for w in result["warnings"]:
            warnings.append(f"{deal}: {w}")
        for table_key in stacked:
            stacked[table_key].extend(result[table_key])
        for item in result["deadline_outcomes"]:
            deadline_outcomes.append({"deal": deal, **item})
        for item in result["review"]:
            reviews.append({"deal": deal, **item})
        kind = "five-sheet cockpit download" if ledger["source"] is not None else "four-sheet workbook"
        inputs.append({
            "deal": deal, "path": str(workbook), "sha256": sha256(workbook), "kind": kind,
            "sheets": ledger["sheets"], "source_sheet": ledger["source"],
            "outputs": {f"{k}.csv": len(result[k]) for k in stacked}, "review_count": len(result["review"]),
        })
    out.mkdir(parents=True, exist_ok=True)
    tables = {
        "bids.csv": (BID_COLUMNS, stacked["bids"]), "other_scope.csv": (OTHER_COLUMNS, stacked["other_scope"]),
        "rounds.csv": (ROUND_COLUMNS, stacked["rounds"]), "participation.csv": (PARTICIPATION_COLUMNS, stacked["participation"]),
        "deal.csv": (DEAL_COLUMNS, stacked["deal"]), "questions.csv": (QUESTION_COLUMNS, stacked["questions"]),
    }
    for name, (columns, rows) in tables.items():
        write_csv(out / name, columns, rows)
    incomplete: list[str] = []
    if any(not item.get("sha256") or not item.get("path") for item in inputs):
        incomplete.append("inputs")
    if any(d.get("class") in (None, "", "unmapped") for d in deadline_outcomes):
        incomplete.append("deadline_outcomes.class")
    manifest = {
        "tool": "derive_analysis.py", "tool_version": TOOL_VERSION, "mode": "stack", "code": code_identity(),
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "deals": list(seen_deals), "deal_count": len(seen_deals), "inputs": inputs,
        "ledger_schema": LEDGER_SCHEMA, "checker_version": check_lean.CHECKER_VERSION,
        "readings": dict(READINGS_MANIFEST),
        "switches": SWITCHES, "deadline_outcomes": deadline_outcomes,
        "outputs": {name: len(rows) for name, (_, rows) in tables.items()},
        "review": reviews, "warnings": warnings, "incomplete": incomplete,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False, default=cell) + "\n", encoding="utf-8")
    return manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("workbook", nargs="+", type=Path, help="one or more Version 1 ledger workbooks (multiple workbooks emit stacked CSVs)")
    parser.add_argument("--deal", help="deal slug (single-workbook mode only; default: from the file name)")
    parser.add_argument("--compare", type=Path, help="second Version 1 workbook to compare derived moments against")
    parser.add_argument("--stack", action="store_true", help="emit stacked multi-workbook manifest format even for one workbook")
    parser.add_argument("--out", type=Path, help="new or empty output folder (required unless --compare is given)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.compare is not None:
        if len(args.workbook) != 1:
            print("derive_analysis: --compare takes exactly one positional workbook", file=sys.stderr)
            return 2
        try:
            left_wb, right_wb = args.workbook[0].resolve(), args.compare.resolve()
            left_led, right_led = load(left_wb), load(right_wb)
            known = known_deals()
            slug = args.deal or deal_from_name(left_wb, left_led["source"], known)[0]
            report = compare_derived(derive(left_led, slug), derive(right_led, slug), (left_wb.name, right_wb.name))
            text_out = json.dumps(report, indent=2, ensure_ascii=False, default=cell) + "\n"
            if args.out is not None:
                check_out(args.out)
                args.out.mkdir(parents=True, exist_ok=True)
                (args.out / "compare.json").write_text(text_out, encoding="utf-8")
            else:
                print(text_out, end="")
        except (DeriveError, OSError) as exc:
            print(f"derive_analysis: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.out is None:
        print("derive_analysis: --out is required unless --compare is given", file=sys.stderr)
        return 2
    if args.stack or len(args.workbook) > 1:
        if args.deal:
            print("derive_analysis: --deal applies only to a single workbook", file=sys.stderr)
            return 2
        try:
            check_out(args.out)
            args.out.mkdir(parents=True, exist_ok=True)
            manifest = run_stack([wb.resolve() for wb in args.workbook], args.out)
        except (DeriveError, OSError) as exc:
            print(f"derive_analysis: {exc}", file=sys.stderr)
            return 2
        print(f"stack ({manifest['deal_count']} deals, {manifest['ledger_schema']}): "
              + ", ".join(f"{k} {v}" for k, v in manifest["outputs"].items())
              + f"; {len(manifest['review'])} review item(s)")
        return 0 if not manifest["incomplete"] else 1
    try:
        check_out(args.out)
        args.out.mkdir(parents=True, exist_ok=True)
        manifest = run(args.workbook[0].resolve(), args.out, args.deal)
    except (DeriveError, OSError) as exc:
        print(f"derive_analysis: {exc}", file=sys.stderr)
        return 2
    print(f"{manifest['deal']} ({manifest['ledger_schema']}): " + ", ".join(f"{k} {v}" for k, v in manifest["outputs"].items())
          + f"; {len(manifest['review'])} review item(s)")
    return 0 if not manifest["incomplete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
