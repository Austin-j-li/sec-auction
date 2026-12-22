"""The deal ledger's format. The schema below, descriptions included, is what the reader sees."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md"
FORMAT = "ledger-json-v3"
GUIDE_VERSION = "v2.5"
GUIDE_SHA256 = "97a18b6f1ebc7245322c42f12a731c9793f85b6fdca614cb8c9f52508f4587f7"


def guide_matches(text: str) -> bool:
    return f"**Instruction {GUIDE_VERSION}** (`{FORMAT}`" in text[:600]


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


DATE = {"type": "string", "format": "date", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
BIDDER = {"type": "string", "pattern": r"^b[1-9]\d*$"}
EVENT = {"type": "string", "pattern": r"^e[1-9]\d*$"}
MONEY = {"type": "number", "exclusiveMinimum": 0}

PRICE = _object({"low": MONEY, "high": MONEY}, minProperties=1, description=(
    "Per share, without anything payable only later. A single price has low equal to high. "
    "'At least' has only low and 'at most' has only high."))
LATER = _object({"max": MONEY, "terms": _text("What has to happen, and how much is then paid.")}, "terms", description=(
    "A payment due only if something happens later. Give the most it could pay per share if the filing says."))
STOCK_PCT = {"type": "number", "minimum": 0, "maximum": 100, "description": "Share of the price paid in stock. 0 is all cash. Omit it if unknown."}
MONEY_TERMS = {
    "price": PRICE, "later": LATER, "stock_pct": STOCK_PCT,
    "mixed": _flag("The price is part cash and part stock in unknown shares."),
    "no_price": _text("Why the offer has no price per share, with any other value it gives, such as a total or an exchange ratio."),
}
TERMS = MONEY_TERMS | {
    "contract": _flag("The bidder's own draft or marked-up merger agreement came with this communication."),
    "repeats": _flag("The bidder repeats or confirms its standing price."),
    "unasked": _flag("Nobody had asked this bidder for an offer."),
    "round": {"type": "integer", "minimum": 1, "description": "Only for a late answer: the number of the earlier round it answers."},
    "alternative_to": EVENT | {"description": "The first of several offers the bidder made at the same time as alternatives."},
    "money": _choice("needed found", "needed: the offer has a financing condition, the bidder is still looking for money or the filing says it lacks commitments. "
                     "found: lenders and investors have committed, the bidder needs none or it accepts the risk. Omit it if this offer does not say."),
    "study": _choice("needed done", "needed: the bidder makes this offer depend on more study of the company. done: no study remains, or only confirmatory or minor work. "
                     "Omit it if the bidder does not say, even if someone else mentions open work."),
    "approval": _choice("needed done", "The bidder's own internal approval, such as its investment committee's. Omit it if this offer does not say."),
    "can_reprice": _flag("The bidder expressly keeps the right to change its price or withdraw."),
    "conditions": _list(_choice("exclusivity regulator antitrust seller third_party", "Who or what else must act."),
                        "Conditions in other hands: the bidder requires exclusivity, or a regulator, antitrust clearance, the seller or a third party must act.", uniqueItems=True),
}

# What each event means and the fields it adds to the common ones.
EVENTS: dict[str, tuple[str, dict, str]] = {
    "approach": ("Someone raises a sale of the whole company, or the seller contacts possible buyers.",
                 {"by": _choice("bidder seller", "Who made the approach.")}, "by"),
    "activist": ("An activist investor presses the company.",
                 {"name": _text("The activist."), "demands_sale": _flag("It asks for a sale, not only for a review of options.")}, "name"),
    "decision": ("The board decides something about selling the company, or an attempt to sell it ends.",
                 {"decides": _choice("sell explore stop", "sell: to seek a sale. explore: to review options. stop: the attempt is over, by decision or because 90 days passed without contact with any possible buyer. After such a gap, quote the last contact and mark it inferred."),
                  "public": _flag("The company announced it.")}, "decides"),
    "enters": ("Bidders come inside, other than by making an offer.",
               {"how": _choice("agreement information", "A signed confidentiality agreement, or confidential information without one.")}, "how"),
    "teams_up": ("Separate bidders become one bidder, or a team splits again. `who` lists the bidders that exist afterwards.",
                 {"before": _list(BIDDER, "The bidders that existed before.", minItems=1)}, "before who"),
    "round": ("A new round opens. `who` and `total` give the bidders the seller asked.",
              {"final": _flag("The seller told bidders that this is the last call: final, best and final, or binding offers."),
               "due": DATE | {"description": "When offers are due."}}, ""),
    "deadline": ("A due date is set, moved or reached.",
                 {"due": DATE | {"description": "The due date as it now stands."},
                  "seller": _choice("set moved enforced took_late let_pass", "What the seller did: set or moved the date, or once it was reached held to it, accepted late offers or simply let it pass.")}, "seller"),
    "offer": ("Bidders state a price or terms for the whole company.", TERMS, ""),
    "limit": ("A bidder that is still in says how far it will go, without a new offer.",
              {"limit": MONEY | {"description": "The most it says it would pay per share."},
               "refused": MONEY | {"description": "The price it was asked to meet and declined."}}, "who"),
    "negotiating": ("The seller starts negotiating the merger agreement with a bidder.", {}, "who"),
    "exclusivity": ("A bidder's exclusivity begins or ends. A board's permission to grant it is not yet a grant.",
                    {"now": _choice("granted ended", "What happened.")}, "who now"),
    "still_in": ("The seller keeps a bidder in although it missed a date or was not asked.", {}, "who"),
    "leaves": ("The filing reports that a bidder is out.", {
        "by": _choice("bidder seller", "Who ended it."),
        "reason": _choice("price money time terms strategy part_only regulator other", "The reason the filing gives. Omit it if there is none."),
        "limit": MONEY | {"description": "The most the bidder said it would pay per share."},
        "refused": MONEY | {"description": "The price it was asked to meet and declined."}}, "by"),
    "signed": ("The merger agreement is signed.", MONEY_TERMS | {"part_only": _flag("It sells only part of the company.")}, "who"),
    "amended": ("A signed agreement's price or payment changes.", MONEY_TERMS, "who"),
    "announced": ("The signed deal is made public.", {}, ""),
    "terminated": ("A signed agreement is ended.", {}, ""),
    "other": ("Anything else a reader needs in order to follow the sale, such as unequal access to information or an offer for part of the company.", {}, "note"),
}

COMMON = {
    "id": EVENT, "type": _choice(" ".join(EVENTS), "What happened."),
    "date": DATE | {"description": "The day, if known. Otherwise give `when`."},
    "when": _text("The filing's own words for an inexact time."),
    "from": DATE | {"description": "The earliest day an inexact time allows."},
    "to": DATE | {"description": "The latest day an inexact time allows."},
    "who": _list(BIDDER, "The bidders concerned.", uniqueItems=True, minItems=1),
    "total": _object({"low": {"type": "integer", "minimum": 0}, "high": {"type": "integer", "minimum": 1},
                      "words": _text("The filing's words for the count.")}, "low words", description=(
        "How many bidders the filing counts here, including any listed in `who`. Omit it when `who` is everyone. "
        "Omit high when the number has no upper bound.")),
    "quote": _text("One exact, unbroken quotation of at most 30 words that states the event."),
    "page": _text("The printed page of the quotation."),
    "note": _text("At most 25 words, only for what the fields cannot say."),
    "inferred": _flag("The filing does not report this event, but its own facts require it. Say why in the note."),
}


def build_schema() -> dict:
    """Events are one list. Each type allows only its own fields, so a misplaced field is an error."""
    kinds = []
    for name, (meaning, fields, required) in EVENTS.items():
        kinds.append({"title": name, **_object(
            {**{k: True for k in COMMON}, "type": {"const": name}, **fields}, f"id type quote page {required}", description=meaning)})
    adviser = _object({"name": _text("One name per firm, even if it was renamed or merged."), "role": _choice("financial legal", "What it advised on."),
                       "client": _text("Whom it advised: the company, a committee or a named bidder."), "date": DATE}, "name role client")
    bidder = _object({
        "id": BIDDER, "name": _text("The name the filing uses, or its real name if the filing gives one."),
        "type": _choice("strategic financial mixed unknown", "An operating company, an investment firm or a team of both. Look beyond the Background if needed."),
        "public": {"type": "boolean", "description": "Whether its shares are listed. Omit it if not stated."},
        "non_us": _flag("Based outside the United States."),
        "note": _text("Other names it goes by, and anyone who joined only as lender, co-investor or continuing shareholder."),
    }, "id name type")
    question = _object({"question": _text("What is unclear."), "recommendation": _text("Your reading, and why."),
                        "changes": _text("The count, round or offer it would change."), "events": _list(EVENT, "The events concerned.")},
                       "question recommendation changes")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "title": f"Deal ledger ({FORMAT})",
        **_object({
            "format": {"const": FORMAT},
            "deal": _object({
                "slug": _text("The short name in the file name you were given."), "target": _text("The company that was sold."),
                "filing_type": _text("The SEC form, such as DEFM14A."), "filing_date": DATE,
                "background_pages": _text("The printed pages of the Background section."),
                "summary": _text("The sale in four to six plain sentences."),
                "price_unit": _text("Only if prices are not US dollars per share."),
                "advisers": _list(adviser, "Financial and legal advisers, each once."),
            }, "slug target filing_type filing_date background_pages summary advisers"),
            "bidders": _list(bidder, "Every bidder the filing identifies. Bidders it only counts appear in the events' totals.", minItems=1),
            "events": _list({"type": "object", "properties": COMMON, "required": ["id", "type", "quote", "page"],
                             "anyOf": [{"required": ["date"]}, {"required": ["when"]}], "oneOf": kinds},
                            "What happened, in order. The order decides which sale and which round an event belongs to.", minItems=1),
            "questions": _list(question, "At most five.", maxItems=5),
        }, "format deal bidders events questions"),
    }


def schema_text() -> str:
    return json.dumps(build_schema(), indent=1, ensure_ascii=False) + "\n"


def schema_sha256() -> str:
    return hashlib.sha256(schema_text().encode()).hexdigest()
