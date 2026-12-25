"""What a ledger must satisfy: its form, its quotations and its own arithmetic. The reader runs this before it finishes.

    python3 -m auction.check LEDGER.json FILING.htm FILING_DATE
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
import json
from pathlib import Path
import sys

import jsonschema

from . import format as fmt
from . import tables
from .filing import Filing, load


@dataclass
class Report:
    errors: list[dict] = field(default_factory=list)  # something here is wrong
    warnings: list[dict] = field(default_factory=list)  # a person should look at this
    formed: bool = True  # the schema holds, so the tables can be calculated and a person can repair the rest

    def error(self, where: str, message: str) -> None:
        self.errors.append({"where": where, "message": message})

    def warn(self, where: str, message: str) -> None:
        self.warnings.append({"where": where, "message": message})


@cache
def _validators() -> tuple:
    """One validator for the whole document and one per event type, so that an error names the field at fault."""
    schema, dates = fmt.build_schema(), jsonschema.FormatChecker(["date"])
    item = schema["properties"]["events"]["items"]
    kinds = {kind["title"]: kind | {"properties": item["properties"] | kind["properties"]} for kind in item.pop("oneOf")}
    return (jsonschema.Draft202012Validator(schema, format_checker=dates),
            {name: jsonschema.Draft202012Validator(kind, format_checker=dates) for name, kind in kinds.items()})


def check(doc: object, filing: Filing | None = None, filing_date: str = "") -> Report:
    report = Report()
    whole, kinds = _validators()
    for error in whole.iter_errors(doc):
        where = ".".join(map(str, error.absolute_path)) or "ledger"
        report.error(where, "give either `date` or `when`" if error.validator == "anyOf" else error.message[:300])
    found = doc.get("events") if isinstance(doc, dict) else None
    events = [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []
    for event in events:
        if validator := kinds.get(event.get("type")):
            for error in validator.iter_errors(event):
                name = ".".join(map(str, error.absolute_path))
                report.error(str(event.get("id")), f"{event['type']}{' ' + name if name else ''}: {error.message[:300]}")
    report.formed = not report.errors
    for event in events:
        if filing and isinstance(event.get("quote"), str) and not filing.find(event["quote"]):
            report.error(str(event.get("id")), f"The filing does not contain this quotation: {event['quote']!r}")
    if report.formed:
        _logic(doc, report, filing_date)
    return report


def _logic(doc: dict, report: Report, filing_date: str) -> None:
    types, ids, floor = {b["id"]: b["type"] for b in doc["bidders"]}, [e["id"] for e in doc["events"]], ""
    if len(types) != len(doc["bidders"]) or len(set(ids)) != len(ids):
        report.formed = False
        return report.error("ledger", "Two bidders or two events share an id.")
    for event in doc["events"]:
        here, price = event["id"], event.get("price", {})
        if unknown := {*event.get("who", ()), *event.get("members", ())} - types.keys():
            report.formed = False
            report.error(here, f"{', '.join(sorted(unknown))} is not in `bidders`.")
        (low, high), given, named = tables.dates(event), event.get("count", {}), len(event.get("who", ()))
        if high and high < max(floor, low):
            report.error(here, f"This happened by {high}, but it or an event before it is dated {max(floor, low)} or later. Put events in order.")
        if filing_date and low > filing_date:
            report.error(here, "This is dated after the filing.")
        if event["type"] not in ("offer", "out"):  # a late answer, and whoever did not go on, is listed under the earlier round
            floor = max(floor, low)
        most = None if "or_more" in given else given.get("up_to", given.get("n"))
        if given and (most is not None and max(named, given.get("strategic", 0) + given.get("financial", 0)) > most or given.get("up_to", given["n"]) < given["n"]):
            report.error(here, "The count is smaller than its parts: the bidders in `who`, or the strategic and financial ones.")
        if event["type"] in ("enters", "offer", "out") and not {"who", "count"} & event.keys():
            report.error(here, "Say which bidders in `who`, or how many in `count`.")
        if event["type"] == "offer" and not {"price", "no_price"} & event.keys():
            report.error(here, "Give the offer's `price`, or say why there is none in `no_price`.")
        if price.get("low", 0) > price.get("high", float("inf")):
            report.error(here, "The price's low exceeds its high.")
        if event["type"] == "signed" and len(event["who"]) != 1:
            report.error(here, "One bidder signs. Record a team with `enters` first.")
        if "second" in event and event["second"] == event.get("how", "formal" if "formal" in event else "informal"):
            report.error(here, "`second` is for another reading than the first.")
        if types.get((event.get("who") or [""])[0]) == "unknown" and (event["type"] == "signed" or "formal" in event):
            report.warn(here, "The type of the winner, or of a bidder with a formal offer, is unknown. Look beyond the Background.")
    if not report.formed:
        return
    reading = tables.Reading(doc)
    for where, message in reading.problems:
        report.error(where, message)
    result = reading.tables()
    for row in result["rounds"]:
        if row["offers_high"] == 0:
            report.warn(row["event"], f"No offer is recorded in round {row['round']}.")
    sale, end = result["sales"][-1], reading.sale.signed["id"] if reading.sale.signed else doc["events"][-1]["id"]
    if not sale["started_by"]:
        report.warn(doc["events"][0]["id"], "Nothing says who took the first step.")
    if (known := sale["entrants_strategic"] + sale["entrants_financial"]) < sale["entrants_low"]:
        report.warn(end, f"{sale['entrants_low'] - known} of {sale['entrants_low']} bidders have no type, strategic or financial.")
    if reading.sale.signed and sale["price"] is None:
        report.warn(end, "The signed price is unknown.")


def check_file(path: Path, filing: Path, filing_date: str) -> Report:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return Report([{"where": "ledger", "message": f"The file is not readable JSON: {error}"}], formed=False)
    report = check(doc, load(filing), filing_date)
    if report.formed and doc["deal"]["slug"] != path.stem:
        report.error("deal", f"The slug must be {path.stem}, the ledger's file name.")
    return report


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        raise SystemExit(__doc__)
    report = check_file(Path(argv[0]), Path(argv[1]), argv[2])
    for word, found in (("ERROR", report.errors), ("look again", report.warnings)):
        for item in found:
            print(f"{word} {item['where']}: {item['message']}")
    print(f"{len(report.errors)} errors")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
