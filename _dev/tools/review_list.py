#!/usr/bin/env python3
"""Build the switchable, cell-derived Version 1 human review queue.

This queue points a reviewer to ledger cells. It does not validate a coding against the filing.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import derive_analysis
import schema
from schema import (
    BID_EVENTS,
    COUNT_QUALIFIER_RE,
    COUNT_RANGE_RE,
    COUNT_UNKNOWN_RE,
    EXIT_EVENTS,
    NO_DEADLINE,
    WHOLE_BIDS,
    WHOLE_COMPANY_FIELDS,
    as_integer,
    as_integer_or_text,
    check_initiation,
    is_blank,
    is_cohort,
    text,
)


CATEGORIES = (
    "participation_reconciliation", "round_reconciliation",
    "multi_process", "initiation_differs", "deadline_outcome", "inferred_exit",
    "conditions_unclear", "none_on_silence", "round_opened", "non_per_share_price",
    "non_dollar_price", "partial_only", "unknown_type", "qualified_count",
    "unexplained_exit", "type_unsplit_count",
)
# Events that change the active whole-company bidder count (unlike Contact / Bidder interest).
COUNT_CHANGING_EVENTS = (
    {"NDA signed", "Re-entered", "Bidding group changed"}
    | set(WHOLE_BIDS)
    | set(EXIT_EVENTS)
    | set(schema.PROCESS_MARKERS)
)
_DERIVE_OVERLAP_MARKERS = (
    "Initiation is ",
    "the Note gives a numeric Count range",
    "Count is blank and the Note gives no parseable",
    "the Count qualifier bounds a total",
)
_DERIVE_LOW_MARKERS = (
    "(a residual or members of an earlier cohort); subtracted",
    "first seen bidding after cohort entries",
)


def _changes_live_count(record: dict[str, Any]) -> bool:
    event = text(record.get("Event"))
    return (
        event in COUNT_CHANGING_EVENTS
        or schema.is_admit_entry(record)
        or (event == "Merger agreement signed" and as_integer(record.get("Count")) == 1)
    )
# Condition columns that a Conditions None reading rests on.
CONDITION_COLUMNS = ("Due diligence", "Financing", "Regulatory")
NON_DOLLAR_RE = re.compile(
    r"\b(?:EUR|GBP|CAD|CNY|JPY|CHF|AUD|NZD|MXN|INR|BRL|SEK|NOK|DKK|HKD|SGD|ZAR|KRW|TWD|ILS|"
    r"euros?|pounds?|francs?|yen|yuan|rupees?|Canadian dollars?|Australian dollars?|"
    r"currency (?:not stated|unknown))\b|[€£¥]", re.I)
NON_SHARE_BASIS_RE = re.compile(
    r"\b(?:enterprise value|equity value|aggregate|total price|per unit|exchange ratio|"
    r"buyer shares? per target share|share exchange)\b", re.I)


def build_review_list(ledger: dict[str, Any], disabled: set[str] | None = None,
                      *, high_only: bool = False) -> list[dict[str, Any]]:
    """Return review items for enabled categories, using only workbook cells.

    Items that can move headline estimation moments carry priority 'high'; lower-impact
    checks (Round 1 start dates, unstated exit reasons, unsplit buyer-type cohorts, and
    qualified counts on non-entry rows) carry priority 'low' so the UI can hide them by
    default behind a toggle.
    """
    disabled = set(disabled or ())
    unknown = disabled - set(CATEGORIES)
    if unknown:
        raise ValueError(f"unknown review categories: {', '.join(sorted(unknown))}")
    rows = ledger["ledger"]
    facts = ledger["facts"]
    items: list[dict[str, Any]] = []

    def add(category: str, sheet: str, row: Any, who: Any, detail: str,
            priority: str = "high") -> None:
        if category not in disabled and (not high_only or priority == "high"):
            items.append({"category": category, "priority": priority, "sheet": sheet,
                          "row": row or "", "who": text(who), "detail": detail})

    all_bid_events = {r.get("Event") for r in rows if r.get("Event") in BID_EVENTS}
    partial_only = "Other-scope bid" in all_bid_events and (
        derive_analysis.fact(facts, WHOLE_COMPANY_FIELDS).startswith("No")
        or all_bid_events == {"Other-scope bid"})
    round_triggers = {(as_integer_or_text(r.get("Process")), as_integer_or_text(r.get("Round"))):
                      text(r.get("How opened")) for r in ledger["rounds"]}
    if text(facts.get("Acquirer type")).startswith("Unknown"):
        add("unknown_type", schema.FACTS_SHEET, "Acquirer type", facts.get("Acquirer"), "Winner type is Unknown")
    if partial_only:
        add("partial_only", schema.FACTS_SHEET, "Whole-company bids", "", "Deal has only Other-scope bids")
    for r in rows:
        number, event, who = r.get("#"), text(r.get("Event")), r.get("Who")
        note = text(r.get("Note"))
        if (r.get("Type") == "Unknown" and
                (event == "Merger agreement signed" and as_integer(r.get("Count")) == 1
                 or event in BID_EVENTS and r.get("Formality") == "Formal")):
            add("unknown_type", schema.LEDGER_SHEET, number, who, "Unknown type for a winner or Formal bidder")
        if is_blank(r.get("Count")) and (COUNT_QUALIFIER_RE.search(note)
                or COUNT_RANGE_RE.search(note) or COUNT_UNKNOWN_RE.search(note)):
            prio = "high" if _changes_live_count(r) else "low"
            add("qualified_count", schema.LEDGER_SHEET, number, who,
                "Count is qualified or unsized in the Note", priority=prio)
        if r.get("Type") == "Unknown" and (is_cohort(r) or "at least" in note.casefold()):
            add("type_unsplit_count", schema.LEDGER_SHEET, number, who,
                "Bidder types are not split in this count", priority="low")
        if event in EXIT_EVENTS:
            if r.get("Inferred") == "Y":
                add("inferred_exit", schema.LEDGER_SHEET, number, who, "Exit is inferred")
            if r.get("Exit reason") == "Not stated":
                add("unexplained_exit", schema.LEDGER_SHEET, number, who,
                    "Exit reason is Not stated", priority="low")
        if event == "Round opened":
            proc_val = as_integer_or_text(r.get("Process"))
            rnd_val = as_integer_or_text(r.get("Round"))
            key = (proc_val, rnd_val)
            prio = "low" if as_integer(r.get("Round")) == 1 else "high"
            prefix = f"Round {rnd_val} · " if rnd_val is not None else ""
            add("round_opened", schema.LEDGER_SHEET, number, who,
                f"{prefix}trigger: {round_triggers.get(key, '(missing)')}", priority=prio)
        # Formal whole-company bids, where Conditions decides the T1 and T1u readings.
        if event in WHOLE_BIDS and r.get("Formality") == "Formal":
            if r.get("Conditions") == "Unclear":
                add("conditions_unclear", schema.LEDGER_SHEET, number, who, "Formal bid with Conditions Unclear")
            elif r.get("Conditions") == "None" and all(r.get(c) == "Not stated" for c in CONDITION_COLUMNS):
                add("none_on_silence", schema.LEDGER_SHEET, number, who,
                    "Formal bid with Conditions None, but Due diligence, Financing and Regulatory are all Not stated")

    # Currency and price basis: one deal-level item each, from Deal facts and the bid rows' Notes.
    units = text(facts.get("Currency and units of bid prices"))
    bid_notes = [(derive_analysis.cell(r.get("#")), text(r.get("Note"))) for r in rows
                 if text(r.get("Event")) in BID_EVENTS]
    for category, pattern, label in (("non_per_share_price", NON_SHARE_BASIS_RE, "Price basis needs review"),
                                     ("non_dollar_price", NON_DOLLAR_RE, "Currency needs review")):
        in_notes = [f"#{number}" for number, note in bid_notes if pattern.search(note)]
        if bid_notes and (pattern.search(units) or in_notes):
            add(category, schema.FACTS_SHEET, "Currency and units of bid prices", "",
                f"{label}: Deal facts gives {units!r}"
                + (f"; bid Notes at {', '.join(in_notes)}" if in_notes else ""))

    for line in ledger["rounds"]:
        outcome = text(line.get("Deadline outcome"))
        if outcome and outcome != NO_DEADLINE:
            add("deadline_outcome", schema.ROUNDS_SHEET, f"{line.get('Process')}/{line.get('Round')}", "", outcome)
    processes = {as_integer_or_text(r.get("Process")) for r in rows}
    processes.discard(None)
    if len(processes) > 1:
        add("multi_process", schema.FACTS_SHEET, "Number of processes", "", f"{len(processes)} processes")
    if "initiation_differs" not in disabled:
        init = check_initiation(rows, facts)
        if init["check"] == "differs" and init["first"] is not None:
            first_row = f"#{derive_analysis.cell(init['first'].get('#'))} {text(init['first'].get('Event'))}"
            add("initiation_differs", schema.FACTS_SHEET, "Initiation", "",
                f"Initiation is {init['recorded']!r}, but first-event rule gives {init['derived']} from {first_row}")
    if "participation_reconciliation" not in disabled or "round_reconciliation" not in disabled:
        derived = derive_analysis.derive(
            {"ledger": rows, "rounds": ledger["rounds"], "questions": ledger.get("questions", []), "facts": facts},
            "",
        )
        for item in derived["review"]:
            issue = text(item.get("issue"))
            if not issue or any(marker in issue for marker in _DERIVE_OVERLAP_MARKERS):
                continue
            sheet = item.get("sheet") or schema.LEDGER_SHEET
            category = "round_reconciliation" if sheet == schema.ROUNDS_SHEET else "participation_reconciliation"
            prio = "low" if any(marker in issue for marker in _DERIVE_LOW_MARKERS) else "high"
            add(category, sheet, item.get("row"), item.get("who"), issue, priority=prio)
    cat_rank = {c: i for i, c in enumerate(CATEGORIES)}
    items.sort(key=lambda item: (0 if item["priority"] == "high" else 1, cat_rank.get(item["category"], 99)))
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--disable", action="append", choices=CATEGORIES, default=[], metavar="CATEGORY")
    parser.add_argument("--high-only", action="store_true",
                        help="Emit only high-impact review items (hiding Round 1 dates, unstated exit reasons, unsplit buyer-type cohorts, and non-entry counts)")
    parser.add_argument("--output", type=Path, help="JSON file; stdout when omitted")
    args = parser.parse_args(argv)
    try:
        if args.output:
            # As derive_analysis.py guards --out: never write into the data folders or over the input.
            derive_analysis.check_outside_data(args.output, "--output")
            if args.output.resolve() == args.workbook.resolve():
                raise derive_analysis.DeriveError("--output must not be the input workbook")
        items = build_review_list(derive_analysis.load(args.workbook), set(args.disable),
                                  high_only=args.high_only)
        result = json.dumps({"categories": list(CATEGORIES), "disabled": args.disable,
                             "high_only": args.high_only, "items": items}, indent=2) + "\n"
        if args.output:
            args.output.write_text(result, encoding="utf-8")
        else:
            print(result, end="")
    except (OSError, derive_analysis.DeriveError) as exc:
        parser.exit(2, f"review_list: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
