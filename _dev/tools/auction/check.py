"""What a ledger must satisfy before anyone relies on it: its form, its quotations and its own logic."""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from functools import cache
import json
from pathlib import Path
import unicodedata

from bs4 import BeautifulSoup
import jsonschema

from . import derive
from . import format as fmt

QUOTE_WORDS, NOTE_WORDS = 30, 25
# Filings mix typographic and plain punctuation and hide characters inside words.
SAME = str.maketrans({"\u00a0": " ", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2212": "-"}
                     | dict.fromkeys("\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff", ""))


def plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).translate(SAME).split())


def filing_texts(path: Path) -> tuple[str, ...]:
    """The filing's text with and without a space at each tag, because tags split words in some filings and join them in others."""
    soup = BeautifulSoup(path.read_bytes(), "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return plain(soup.get_text(" ")), plain(soup.get_text(""))


@dataclass
class Report:
    errors: list[dict] = field(default_factory=list)  # the reader must fix these
    warnings: list[dict] = field(default_factory=list)  # a person should look at these
    quotes: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, where: str, message: str) -> None:
        self.errors.append({"where": where, "message": message})

    def warn(self, where: str, message: str) -> None:
        self.warnings.append({"where": where, "message": message})

    def as_dict(self) -> dict:
        return {"ok": self.ok, "error_count": len(self.errors), "quotes_checked": self.quotes, "errors": self.errors, "warnings": self.warnings}


@cache
def _validators() -> tuple[jsonschema.Draft202012Validator, dict[str, jsonschema.Draft202012Validator]]:
    """One validator for the whole document and one per event type, so that an error names the field at fault."""
    schema = fmt.build_schema()
    kinds = schema["properties"]["events"]["items"].pop("oneOf")
    common = schema["properties"]["events"]["items"]
    return (jsonschema.Draft202012Validator(schema),
            {kind["title"]: jsonschema.Draft202012Validator(
                kind | {"properties": common["properties"] | kind["properties"]}) for kind in kinds})


def _day(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def check(doc: object, *, texts: tuple[str, ...] = (), filing_date: str | None = None) -> Report:
    report = Report()
    whole, kinds = _validators()
    for error in whole.iter_errors(doc):
        where = ".".join(map(str, error.absolute_path)) or "ledger"
        report.error(where, "give either `date` or `when`" if error.validator == "anyOf" else error.message[:300])
    events = [e for e in doc.get("events", ()) if isinstance(e, dict)] if isinstance(doc, dict) and isinstance(doc.get("events"), list) else []
    for event in events:
        if validator := kinds.get(event.get("type")):
            for error in validator.iter_errors(event):
                field_name = ".".join(map(str, error.absolute_path))
                report.error(str(event.get("id")), f"{event['type']}{' ' + field_name if field_name else ''}: {error.message[:300]}")
    formed = report.ok
    for event in events:
        quote = event.get("quote")
        if isinstance(quote, str) and texts:
            report.quotes += 1
            if not any(plain(quote) in text for text in texts):
                report.error(str(event.get("id")), f"The filing does not contain this quotation: {quote!r}")
    if formed:  # there is one repair, so every kind of error that can be found is reported at once
        _logic(doc, report, filing_date)
    return report


def _logic(doc: dict, report: Report, filing_date: str | None) -> None:
    deal, events, before = doc["deal"], doc["events"], len(report.errors)
    known, used, seen = {b["id"] for b in doc["bidders"]}, set(), {}
    if len(known) != len(doc["bidders"]):
        report.error("bidders", "Two bidders share an id.")
    if filing_date and deal["filing_date"] != filing_date:
        report.error("deal", f"The assigned filing date is {filing_date}.")
    floor = ""
    for event in events:
        here = event["id"]
        if here in seen:
            report.error(here, "Two events share this id.")
        for name in ("date", "from", "to", "due"):
            if name in event and _day(event[name]) is None:
                report.error(here, f"{name} is not a calendar date.")
        low, high = derive.dates(event)
        if low and high and low > high:
            report.error(here, "`from` is later than `to`.")
        if high and floor and high < floor:
            report.error(here, f"This happened by {high}, but an earlier event in the list is dated {floor} or later. Put events in order.")
        floor = max(floor, low)
        if low > deal["filing_date"]:
            report.error(here, "This is dated after the filing.")
        members = [*event.get("who", ()), *event.get("before", ())]
        used |= set(members)
        for bidder in set(members) - known:
            report.error(here, f"{bidder} is not in `bidders`.")
        count = event.get("total")
        if count and count.get("high") is not None and not max(count["low"], len(event.get("who", ()))) <= count["high"]:
            report.error(here, "`total` must have low no greater than high and cover everyone in `who`.")
        if event["type"] in ("enters", "offer", "leaves") and not (event.get("who") or count):
            report.error(here, "Say which bidders in `who`, or how many in `total`.")
        price = event.get("price", {})
        if price.get("low", 0) > price.get("high", float("inf")):
            report.error(here, "The price's low exceeds its high.")
        if event["type"] == "offer" and not {"price", "no_price", "repeats"} & event.keys():
            report.error(here, "Give the offer's `price`, or say why there is none in `no_price`. If it confirms the standing price, use `repeats`.")
        if event["type"] == "signed" and len(event["who"]) != 1:
            report.error(here, "One bidder signs. Record a team with `teams_up` first.")
        if (other := event.get("alternative_to")) and seen.get(other, {}).get("who") != event.get("who"):
            report.error(here, "`alternative_to` must name an earlier offer by the same bidder.")
        if len(event["quote"].split()) > QUOTE_WORDS:
            report.error(here, f"The quotation is longer than {QUOTE_WORDS} words.")
        if len(event.get("note", "").split()) > NOTE_WORDS:
            report.warn(here, f"The note is longer than {NOTE_WORDS} words.")
        if event.get("inferred") and not event.get("note"):
            report.error(here, "Say in the note why the filing's facts require this inferred event.")
        seen[here] = event
    for bidder in known - used:
        report.warn(bidder, "No event mentions this bidder.")
    for question in doc["questions"]:
        for missing in set(question.get("events", ())) - seen.keys():
            report.error("questions", f"{missing} is not an event.")
    if len(report.errors) == before:
        for where, message in derive.tables(doc)[1]:
            report.error(where, message)


def check_file(path: Path, *, filing: Path | None = None, filing_date: str | None = None) -> Report:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report = Report()
        report.error("ledger", f"The file is not readable JSON: {exc}")
        return report
    report = check(doc, texts=filing_texts(filing) if filing else (), filing_date=filing_date)
    if report.ok and doc["deal"]["slug"] != path.stem:
        report.error("deal", f"The slug must be {path.stem}, the ledger's file name.")
    return report
