"""What a person checks: the ten numbers of a deal, and what each loser was willing to pay, with the events behind them."""
from __future__ import annotations

from auction import derive


def span(low: int | None, high: int | None) -> str:
    if low is None:
        return "not known"
    return str(low) if low == high else f"{low} or more" if high is None else f"{low} to {high}"


def money(low: float | None, high: float | None) -> str:
    if low is None and high is None:
        return "not known"
    if high is None:
        return f"{low:.2f} or more"
    if low is None:
        return f"up to {high:.2f}"
    return f"{low:.2f}" if low == high else f"{low:.2f} to {high:.2f}"


def entries(reading: derive.Reading, number: int) -> tuple[list[str], list[str]]:
    """The events that brought a bidder into this sale, before and after signing."""
    seen, before, after, signed = set(), [], [], False
    for event, sale in zip(reading.doc["events"], reading.sale_of):
        if sale != number:
            continue
        new = set(event.get("who", ())) - seen if event["type"] in ("enters", "offer", "still_in", "round") else set()
        if new or (event["type"] == "enters" and "total" in event):
            (after if signed else before).append(event["id"])
        seen |= new
        signed |= event["type"] == "signed"
    return before, after


def picked(reading: derive.Reading, rounds: list[dict]) -> dict | None:
    """The exclusivity or signing by which the seller settled on one bidder, if that came before any second round."""
    opened = [event["id"] for event in reading.doc["events"]].index(rounds[0]["event"]) if rounds else 0
    for event, sale in zip(reading.doc["events"][opened + 1:], reading.sale_of[opened + 1:]):
        if rounds and sale == rounds[0]["sale"] and (event["type"] in ("round", "signed") or event.get("now") == "granted"):
            return event if event["type"] != "round" else None
    return None


def numbers(doc: dict, tables: dict, reading: derive.Reading) -> list[dict]:
    sale = tables["sales"][-1]
    mine = {name: [row for row in tables[name] if row["sale"] == sale["sale"]] for name in ("rounds", "offers", "exits")}
    rounds, exits = mine["rounds"], [row for row in mine["exits"] if row["final"]]
    offers = [row for row in mine["offers"] if not row["after_signing"]]
    inside, later = entries(reading, sale["sale"])
    names = {bidder["id"]: bidder["name"] for bidder in doc["bidders"]}
    found = []

    def add(key: str, label: str, value: str, events: list[str], detail: str = "") -> None:
        found.append({"key": key, "label": label, "value": value, "detail": detail, "events": list(dict.fromkeys(events))})

    def answered(row: dict) -> tuple[str, list[str], str]:
        events = [o["event"] for o in offers if o["round"] == row["round"] and not o["signed"]]
        named = next(r["answered"] for r in reading.rounds if (r["sale"], r["round"]) == (row["sale"], row["round"]))
        events += [o["event"] for o in offers if o["round"] < row["round"] and o["bidder"] in named and row["round"] == 1]
        return span(row["offers_low"], row["offers_high"]), events, ", ".join(names[b] for b in sorted(named))

    add("entered", "Entered before signing", span(sale["entrants_low"], sale["entrants_high"]), inside)
    add("after", "Entered after signing", span(sale["after_signing_low"], sale["after_signing_high"]), later)
    add("auction", "Auction", sale["auction"], inside, "At least two bidders came in before signing")
    if rounds:
        value, events, who = answered(rounds[0])
        add("first", "First-round bidders", value, events, who)
    else:
        add("first", "First-round bidders", "no round", [])
    asked = [span(row["asked_low"], row["asked_high"]) for row in rounds[1:]]
    if winner := picked(reading, rounds):
        add("advanced", "Advanced", "1", [winner["id"]], f"The seller went straight to {names[winner['who'][0]]}")
    else:
        add("advanced", "Advanced", asked[0] if asked else "none", [row["event"] for row in rounds[1:]],
            f"Asked in later rounds: {', '.join(asked[1:])}" if asked[1:] else "")
    if final := [row for row in rounds if row["final"]]:
        value, events, who = answered(final[-1])
        add("final", "Final-round bidders", value, [final[-1]["event"], *events], who)
    else:
        add("final", "Final-round bidders", "no final call", [])
    firm = [row for row in offers if row["first_firm"]]
    add("firm", "Firm prices", str(len(firm)), [row["event"] for row in firm],
        "; ".join(f"{row['name'] or 'unnamed'} {money(row['price_low'], row['price_high'])}" for row in firm))
    ways = [f"{span(sale['dropped_low'], sale['dropped_high'])} dropped out", f"{span(sale['cut_low'], sale['cut_high'])} cut"]
    said = derive.NONE
    for row in exits:
        if row["ended_by"] == "bidder" and row["reported"]:
            said = derive.plus(said, (row["count_low"], row["count_high"]))
    quiet = derive.minus((sale["dropped_low"], sale["dropped_high"]), said)
    add("exits", "Exits before signing", ", ".join(ways + [f"{sale['joined_teams']} joined a team"] * bool(sale["joined_teams"])), [row["event"] for row in exits],
        f"Of those that dropped out, {span(*quiet)} went quiet" if quiet != derive.NONE else "")
    end = [row["event"] for row in offers if row["signed"]]
    add("winner", "Winner and price", f"{sale['winner']}, {money(sale['price'], sale['price'])}" if sale["winner"] else "none", end)
    add("signed", "Signing date", sale["signed"] or "none", end)
    return found


def view(doc: dict) -> dict:
    """Everything the page shows that follows from the ledger."""
    tables, reading = derive.tables(doc)[0], derive.Reading(doc)
    worth = [{"bidder": row["bidder"], "name": row["name"], "sale": row["sale"], "event": row["event"], "value": money(row["value_low"], row["value_high"])}
             for row in tables["exits"] if row["final"] and row["bidder"]]
    return {"numbers": numbers(doc, tables, reading), "worth": worth, **tables, "live": reading.live_after,
            "sale_of": {event["id"]: sale for event, sale in zip(doc["events"], reading.sale_of)}}
