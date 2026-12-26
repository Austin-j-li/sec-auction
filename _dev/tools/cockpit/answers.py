"""What a person checks: the nine numbers of a deal, and what each loser would have paid, with the events behind them."""
from __future__ import annotations

from auction.tables import Reading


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


def numbers(reading: Reading, tables: dict) -> list[dict]:
    """Every number concerns the sale that was signed."""
    sale = tables["sales"][-1]
    rounds, offers, exits = ([row for row in tables[name] if row["sale"] == sale["sale"]] for name in ("rounds", "offers", "exits"))
    came, came_later = reading.sale.came
    found = []

    def add(key: str, label: str, value: str, events: list[str], detail: str = "") -> None:
        found.append({"key": key, "label": label, "value": value, "detail": detail, "events": list(dict.fromkeys(events))})

    def answered(key: str, label: str, row: dict | None, without: str) -> None:
        if row is None:
            return add(key, label, without, [])
        who = next(r["answered"] for r in reading.rounds if r["event"] == row["event"])
        here = [o["event"] for o in offers if not o["after_signing"] and (o["round"] == row["round"] or o["round"] < row["round"] == 1 and o["bidder"] in who)]
        add(key, label, span(row["offers_low"], row["offers_high"]), [row["event"], *here], ", ".join(sorted(reading.names[b] for b in who)))

    kinds = [f"{sale[f'entrants_{kind}']} {kind}" for kind in ("strategic", "financial") if sale[f"entrants_{kind}"]]
    if (unstated := sale["entrants_low"] - sale["entrants_strategic"] - sale["entrants_financial"]) > 0:
        kinds.append(f"{unstated} of unstated type")
    add("entered", "Entered before signing", span(sale["entrants_low"], sale["entrants_high"]), came, ", ".join(kinds))
    add("after", "Entered after signing", span(sale["after_signing_low"], sale["after_signing_high"]), came_later)
    add("auction", "Auction", sale["auction"], came, "At least two bidders came in before signing")
    answered("first", "First-round bidders", rounds[0] if rounds else None, "no round")
    asked = [span(row["asked_low"], row["asked_high"]) for row in rounds[1:]]
    add("advanced", "Advanced", asked[0] if asked else "none", [row["event"] for row in rounds[1:]], f"Asked in later rounds: {', '.join(asked[1:])}" if asked[1:] else "")
    answered("final", "Final-round bidders", next((row for row in reversed(rounds) if row["final"]), None), "no final round")
    ways = [f"{span(sale[f'{way}_low'], sale[f'{way}_high'])} {way}" for way in ("left", "cut", "silent")]
    add("exits", "How the losers went", ", ".join(ways + [f"{sale['joined_teams']} joined a team"] * bool(sale["joined_teams"])),
        [row["event"] for row in exits if row["last_exit"] and not row["after_signing"]])
    end = [row["event"] for row in offers if row["route"] == "signed"]
    add("winner", "Winner and price", f"{sale['winner']}, {money(sale['price'], sale['price_high'])}" if sale["winner"] else "none", end, sale["winner_type"])
    add("signed", "Signing date", sale["signed"] or "none", end)
    return found


def view(doc: dict) -> dict:
    """Everything the page shows that follows from the ledger."""
    reading = Reading(doc)
    tables = reading.tables()
    several = len(tables["sales"]) > 1
    worth = [{"key": f"{row['sale']} {row['after_signing']} {row['bidder']}", "bidder": row["bidder"], "sale": row["sale"], "event": row["event"], "value": money(row["value_low"], row["value_high"]),
              "name": row["name"] + f" (sale {row['sale']})" * several + " (after signing)" * row["after_signing"]}  # a bidder can lose more than once
             for row in tables["exits"] if row["last_exit"] and row["bidder"]]
    return {"numbers": numbers(reading, tables), "worth": worth, **tables, "sale_of": {row["event"]: row["sale"] for row in tables["events"]}}
