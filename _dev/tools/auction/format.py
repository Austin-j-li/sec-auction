"""The deal ledger's format: what happened, in order. The schema below, descriptions included, is what the reader sees."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md"
FORMAT = "ledger-json-v4"
GUIDE_VERSION = "v3.0"


def _text(description: str) -> dict:
    return {"type": "string", "minLength": 1, "description": description}


def _choice(options: str, description: str) -> dict:
    return {"type": "string", "enum": options.split(), "description": description}


def _flag(description: str) -> dict:
    return {"const": True, "description": f"{description} Omit it otherwise."}


def _object(properties: dict, required: str = "", **more: Any) -> dict:
    return {"type": "object", "properties": properties, "required": required.split(), "additionalProperties": False, **more}


def _list(items: dict, description: str, **more: Any) -> dict:
    return {"type": "array", "items": items, "description": description, **more}


DATE = {"type": "string", "format": "date"}
BIDDER = {"type": "string", "pattern": r"^b[1-9]\d*$"}
EVENT = {"type": "string", "pattern": r"^e[1-9]\d*$"}
MONEY = {"type": "number", "exclusiveMinimum": 0}
NUMBER = {"type": "integer", "minimum": 0}

MONEY_TERMS = {
    "price": _object({"low": MONEY, "high": MONEY}, minProperties=1, description=(
        "Per share, without anything payable only later. A single price has low equal to high. For a group, give its lowest and highest price. "
        "'At least' has only low and 'at most' has only high.")),
    "later": _object({"max": MONEY, "terms": _text("What has to happen, and how much is then paid.")}, "terms", description=(
        "A payment due only if something happens later, such as an earnout. Give the most it could pay per share if the filing says.")),
    "payment": _choice("cash stock mixed", "How the price is paid. Omit it if the filing does not say."),
}
TERMS = MONEY_TERMS | {
    "no_price": _text("Why the offer has no price per share, with any other value it gives, such as an enterprise value or an exchange ratio."),
    "formal": _choice("final_call contract_talks", "What makes the offer formal, if anything does. final_call: it answers a call to this bidder for final offers. "
                      "contract_talks: it is the price on which the contract is being settled with this bidder, late in the process. Omit it if neither applies."),
    "contract": _flag("The bidder's draft or marked-up merger agreement came with this price."),
    "second": _choice("formal informal", "The other status, if a careful expert could defend it. Say why in the note."),
    "diligence": _choice("substantial confirmatory done", "What this offer says the bidder still has to study. confirmatory: the filing calls it that or shows it is minor. "
                         "substantial: the offer depends on any other study. done: finished, or the bidder is ready to sign."),
    "financing": _choice("open committed", "open: the offer depends on financing, or the bidder still has to find money or lacks commitments. "
                         "committed: the money is committed, or the bidder needs none or takes the risk. Omit it if this offer does not say."),
    "conditions": _list(_choice("exclusivity regulatory antitrust other", "One condition."),
                        "What else the bidder asks for or depends on. Say in the note what `other` is.", uniqueItems=True),
    "public": DATE | {"description": "The day the offer became public, if it did before signing."},
}

# What each event means, the fields it adds to the common ones and those it needs.
EVENTS: dict[str, tuple[str, dict, str]] = {
    "start": ("A first step toward a sale of the whole company, by either side. List each side's, in order.", {
        "by": _choice("bidder seller activist", "Who took it."),
        "step": _choice("interest review sale", "interest: it raises a sale, without a price (with a price it is an `offer`). "
                        "review: only a review of the company's options, even if a sale is one of them. sale: the board decides to seek a sale."),
        "name": _text("The activist's name."), "public": DATE | {"description": "The day it became public, if it did."}}, "by step"),
    "contacts": ("Possible buyers and the seller are in contact about a sale, whoever called. `count` gives each buyer once, however often they spoke.", {}, "count"),
    "enters": ("Bidders come in. A named bidder's first offer also brings it in, without this event.", {
        "how": _choice("agreement information price team returned", "agreement: a signed confidentiality agreement, even after an offer. information: confidential information without one. "
                       "price: unnamed bidders that named a price first. team: bidders already in combine, and `who` is the team, as a bidder of its own. "
                       "returned: a bidder that was out is back, without a new price."),
        "members": _list(BIDDER, "The bidders that formed the team.", uniqueItems=True),
        "members_unnamed": NUMBER | {"description": "How many of the team's members the filing does not name."}}, "how"),
    "round": ("A round opens. `who` and `count` give the bidders asked to bid, among those that have come in.", {
        "final": _flag("The seller asks for final offers, at once or before anyone bids again, or goes on to settle the contract with the one or few bidders it keeps."),
        "due": DATE | {"description": "When offers are due."}}, ""),
    "deadline": ("What the seller did about the current round's due date.", {
        "what": _choice("set extended enforced ignored", "set: named after the round had opened. extended: moved. enforced: late or missing offers were shut out. ignored: it passed without consequence."),
        "due": DATE | {"description": "The due date as it now stands."}}, "what"),
    "offer": ("Bidders name a price or terms for the whole company, for the first time, again or in confirmation.", TERMS, ""),
    "exclusivity": ("The seller grants a bidder exclusivity. A board's permission is not yet a grant.", {}, "who"),
    "out": ("A bidder's part ends. Every bidder that came in and did not win needs one.", {
        "how": _choice("left cut silent", "Whose step ended its part. left: it said it was out, took back its offer or could no longer support it, or was told to raise to stay in, said it would not, and nothing followed. "
                       "cut: its offer still stood and the seller turned to others, or it still wanted to go on and the seller ended the talks. silent: neither is reported to have acted."),
        "second": _choice("left cut silent", "Another reading that a careful expert could defend. Say why in the note."),
        "chance_to_raise": _choice("had_chance no_chance", "had_chance: it was asked for a better or final offer, or knew the price to beat, and went no further. "
                                   "no_chance: the seller closed the door without asking. Omit it if the filing does not show which."),
        "reason": _choice("below_market below_offer at_offer price financing strategy part_only other", "The reason the filing gives. Omit it if there is none. "
                          "below_market: the company is worth less to it than the market price. below_offer: it can no longer support its earlier offer. "
                          "at_offer: it will not go above its earlier offer. price: any other reason of price. part_only: it wants only a part."),
        "limit": MONEY | {"description": "The most it last said it would pay per share, or the price it refused to meet. Omit it if it named neither. An offer alone is not a limit."}}, "how"),
    "signed": ("The merger agreement is signed. A second one with the same bidder records changed terms.",
               MONEY_TERMS | {"part_only": _flag("It sells only a part of the company.")}, "who"),
    "announced": ("The signed deal is made public.", {}, ""),
    "ended": ("The attempt to sell ends without a deal, or a signed agreement is terminated. What follows is a new sale. "
              "If it lapses for want of contact, give the date and quotation of the last contact.", {}, ""),
}

COMMON = {
    "id": EVENT, "type": _choice(" ".join(EVENTS), "What happened."),
    "date": DATE | {"description": "The day, if known. Otherwise give `when`."},
    "when": _text("The filing's own words for an inexact time."),
    "from": DATE | {"description": "The earliest day an inexact time allows, read with the events around it."},
    "to": DATE | {"description": "The latest day an inexact time allows."},
    "who": _list(BIDDER, "The bidders concerned.", uniqueItems=True, minItems=1),
    "count": _object({
        "n": NUMBER | {"minimum": 1, "description": "The number. 'At least' in a filing is usually exact."}, "up_to": NUMBER | {"description": "The highest number possible, if the filing leaves it open."},
        "or_more": _flag("There is no upper bound."),
        "strategic": NUMBER | {"description": "How many are operating companies, if known."},
        "financial": NUMBER | {"description": "How many are investment firms, if known."},
    }, "n", description="How many bidders, including any in `who`. Omit it when `who` is everyone."),
    "quote": _text("One exact, unbroken quotation of at most 30 words that shows the event."),
    "page": _text("The printed page of the quotation."),
    "note": _text("At most 25 words, only for what the fields cannot say."),
}


def build_schema() -> dict:
    """Events are one list. Each type allows only its own fields, so a misplaced field is an error."""
    kinds = [{"title": name, **_object({**{k: True for k in COMMON}, "type": {"const": name}, **fields}, f"id type quote page {required}", description=meaning)}
             for name, (meaning, fields, required) in EVENTS.items()]
    bidder = _object({
        "id": BIDDER, "name": _text("The name the filing uses, or its real name if the filing gives one."),
        "type": _choice("strategic financial mixed unknown", "An operating company, an investment firm or a team of both. Look beyond the Background if needed."),
        "public": {"type": "boolean", "description": "Whether its shares are listed. Omit it if not stated."},
        "non_us": _flag("Based outside the United States."),
        "note": _text("Other names it goes by, and anyone who joined only as lender, co-investor or continuing shareholder."),
    }, "id name type")
    adviser = _object({"name": _text("One name per firm, even if it was renamed or merged."), "role": _choice("financial legal", "What it advised on."),
                       "client": _text("Whom it advised: the company, a committee or a named bidder."),
                       "date": DATE | {"description": "The first day the filing shows it at work, or the first of the month if it gives only the month."}}, "name role client")
    question = _object({"question": _text("What is unclear, and which count, round or offer it would change."), "recommendation": _text("Your reading, and why."),
                        "events": _list(EVENT, "The events concerned.")}, "question recommendation")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "title": f"Deal ledger ({FORMAT})",
        **_object({
            "format": {"const": FORMAT},
            "deal": _object({
                "slug": _text("The short name in the file name you were given."), "target": _text("The company that was sold."),
                "background_pages": _text("The printed pages of the Background section."),
                "price_unit": _text("Only if prices are not US dollars per share."),
                "advisers": _list(adviser, "Financial and legal advisers, each once."),
            }, "slug target background_pages advisers"),
            "bidders": _list(bidder, "Every bidder the filing identifies. Bidders it only counts appear in the events' counts.", minItems=1),
            "events": _list({"type": "object", "properties": COMMON, "required": ["id", "type", "quote", "page"],
                             "anyOf": [{"required": ["date"]}, {"required": ["when"]}], "oneOf": kinds},
                            "What happened, in order. The order decides which sale and which round an event belongs to.", minItems=1),
            "questions": _list(question, "What a person has to settle."),
        }, "format deal bidders events questions"),
    }


def schema_text() -> str:
    return json.dumps(build_schema(), indent=1, ensure_ascii=False) + "\n"


def schema_sha256() -> str:
    return hashlib.sha256(schema_text().encode()).hexdigest()
