"""What follows from a ledger: who was in and when, how real each offer was and what each exit says about value.

The events are read once, in order. A bidder the filing only counts belongs to the unnamed pool, split
into those that are quiet in the current round and those that have made an offer in it. Every count is
an interval (low, high), and high is None when the filing sets no upper bound.
"""
from __future__ import annotations

from dataclasses import dataclass, field


Count = tuple[int, int | None]
NONE: Count = (0, 0)
OWN_NEEDS = ("money", "study", "approval")


def plus(a: Count, b: Count) -> Count:
    return a[0] + b[0], None if a[1] is None or b[1] is None else a[1] + b[1]


def minus(a: Count, b: Count) -> Count:
    low = 0 if b[1] is None else max(0, a[0] - b[1])
    return low, None if a[1] is None else max(0, a[1] - b[0])


def most(a: Count, b: Count) -> Count:
    """How many of the pool `a` a statement about `b` bidders can cover."""
    return min(a[0], b[0]), b[1] if a[1] is None else a[1] if b[1] is None else min(a[1], b[1])


def dates(event: dict) -> tuple[str, str]:
    """The earliest and latest possible day. An open end is empty."""
    return event.get("date") or event.get("from", ""), event.get("date") or event.get("to", "")


def total(event: dict) -> Count:
    named = len(event.get("who", ()))
    if "total" not in event:
        return named, named
    return max(named, event["total"]["low"]), event["total"].get("high")


def unnamed(event: dict) -> Count:
    named = len(event.get("who", ()))
    return minus(total(event), (named, named))


@dataclass
class Bidder:
    """One bidder's standing in the current sale."""

    offer: dict | None = None
    contract: bool = False
    needs: dict = field(default_factory=dict)
    limit: float | None = None
    asked: int = 0  # the last round it was asked in


@dataclass
class Sale:
    number: int
    started_by: str = ""
    started_who: str = ""
    started: str = ""
    round: int = 0
    signed: dict | None = None
    announced: str = ""
    outcome: str = "open"
    inside: dict[str, Bidder] = field(default_factory=dict)
    gone: dict[str, Bidder] = field(default_factory=dict)  # a bidder that comes back keeps its contract and its open needs
    entrants: set = field(default_factory=set)
    unnamed_entrants: Count = NONE
    later_entrants: Count = NONE
    later_named: set = field(default_factory=set)
    teams: set = field(default_factory=set)  # bidders that exist only because others regrouped
    absorbed: int = 0  # bidders that disappeared into a team
    quiet: Count = NONE
    offered: Count = NONE
    peak: Count = NONE

    def live(self) -> Count:
        named = len(self.inside)
        return plus((named, named), plus(self.quiet, self.offered))


class Reading:
    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.deal = doc["deal"]["slug"]
        self.names = {b["id"]: b["name"] for b in doc["bidders"]}
        self.types = {b["id"]: b["type"] for b in doc["bidders"]}
        self.problems: list[tuple[str, str]] = []
        self.sales: list[Sale] = [Sale(1)]
        self.offers: list[dict] = []
        self.exits: list[dict] = []
        self.rounds: list[dict] = []
        self.live_after: dict[str, Count] = {}
        self.sale_of = self._sales()
        for position, event in enumerate(doc["events"]):
            if self.sale_of[position] != self.sale.number:
                self.sales.append(Sale(self.sale_of[position]))
            self._read(position, event)
            self.live_after[event["id"]] = self.sale.live()
            if not self.sale.signed:
                self.sale.peak = max(self.sale.peak, self.sale.live(), key=lambda c: (c[0], c[1] is None, c[1] or 0))
        if not self.sale.signed:
            self.problems.append((doc["events"][-1]["id"], "The ledger does not end with a signed sale."))

    @property
    def sale(self) -> Sale:
        return self.sales[-1]

    def _sales(self) -> list[int]:
        """A sale ends when the seller stops, 90 days pass without contact or a signed deal is terminated. What follows is the next one."""
        number, over, found = 1, False, []
        for event in self.doc["events"]:
            if over and event["type"] not in ("announced", "leaves", "other"):
                number, over = number + 1, False
            found.append(number)
            over |= event["type"] == "terminated" or event.get("decides") == "stop"
        return found

    def _heard_later(self, position: int, bidder: str) -> bool:
        """Whether the filing reports anything more of this bidder in this sale."""
        return any(bidder in event.get("who", ()) or bidder in event.get("before", ())
                   for event, sale in zip(self.doc["events"][position + 1:], self.sale_of[position + 1:])
                   if sale == self.sale.number and event["type"] != "other")

    def _unnamed_later(self, position: int) -> Count:
        """How many unnamed bidders the filing later reports leaving this sale. They were still in until then."""
        counts = [unnamed(event) for event, sale in zip(self.doc["events"][position + 1:], self.sale_of[position + 1:])
                  if sale == self.sale.number and event["type"] == "leaves"]
        return max(counts, key=lambda count: count[0], default=NONE)

    def _missed_on(self, position: int, bidder: str = "") -> str:
        """The due date that a silent bidder, or the silent unnamed ones, let pass. Empty if they were heard of after it:
        then only the end is known."""
        due = self.rounds[-1]["due"] if self.sale.round else ""
        heard = [dates(event)[0] for event, sale in zip(self.doc["events"][:position], self.sale_of)
                 if sale == self.sale.number and event["type"] in ("enters", "offer", "limit", "still_in")
                 and (bidder in event.get("who", ()) if bidder else unnamed(event) != NONE)]
        return due if max(heard, default="") <= due else ""

    # ── Reading one event ────────────────────────────────────────────────────

    def _read(self, position: int, event: dict) -> None:
        sale, kind = self.sale, event["type"]
        if not sale.started_by:
            side = {"approach": event.get("by"), "offer": "bidder", "decision": "seller" if event.get("decides") != "stop" else "",
                    "activist": "activist" if event.get("demands_sale") else ""}.get(kind)
            if side:
                sale.started_by, sale.started = side, dates(event)[0]
                sale.started_who = ", ".join(self.names[b] for b in event.get("who", ())) if side == "bidder" else event.get("name", "")
        reader = getattr(self, f"_{kind}", None)
        if reader:
            reader(position, event)

    def _enter(self, event: dict) -> None:
        sale = self.sale
        for bidder in event.get("who", ()):
            if sale.signed:
                if bidder not in sale.entrants:
                    sale.later_named.add(bidder)
            elif bidder not in sale.inside:
                sale.inside[bidder] = sale.gone.pop(bidder, None) or Bidder()
                if bidder not in sale.teams:
                    sale.entrants.add(bidder)

    def _enters(self, position: int, event: dict) -> None:
        self._enter(event)
        if self.sale.signed:
            self.sale.later_entrants = plus(self.sale.later_entrants, unnamed(event))
        else:
            self.sale.unnamed_entrants = plus(self.sale.unnamed_entrants, unnamed(event))
            self.sale.quiet = plus(self.sale.quiet, unnamed(event))

    def _teams_up(self, position: int, event: dict) -> None:
        sale, before, after = self.sale, event["before"], event["who"]
        joined = [sale.inside.pop(b) for b in before if b in sale.inside]
        if not joined:
            self.problems.append((event["id"], "None of the bidders in `before` is in the sale."))
            return
        merged = len(after) == 1
        sale.absorbed += len(joined) - len(after)
        sale.teams |= set(after) - sale.entrants
        for bidder in after:
            sale.inside[bidder] = Bidder(asked=max(b.asked for b in joined))
            if merged:  # a team still needs what any of its members needed
                sale.inside[bidder].needs = {need: "needed" for b in joined for need, state in b.needs.items() if state == "needed"}

    def _round(self, position: int, event: dict) -> None:
        sale = self.sale
        if sale.round:
            self._close_round(position, event)
        sale.round += 1
        for bidder in event.get("who", ()):
            if sale.round > 1:
                self._enter(event | {"who": [bidder]})  # asking a bidder that had left brings it back
            if bidder in sale.inside:
                sale.inside[bidder].asked = sale.round
        asked = total(event) if event.get("who") or "total" in event else ((None, None))
        standing = {b for b, state in sale.inside.items() if state.offer} if sale.round == 1 else set()
        self.rounds.append({
            "deal": self.deal, "sale": sale.number, "round": sale.round, "event": event["id"], "opened": dates(event)[0],
            "final": bool(event.get("final")), "due": event.get("due", ""), "asked_low": asked[0], "asked_high": asked[1],
            "live_low": sale.live()[0], "live_high": sale.live()[1], "answered": standing, "answered_unnamed": NONE,
            "kept_to_date": "", "asked": set(event.get("who", ()))})

    def _close_round(self, position: int, event: dict) -> None:
        """The seller goes on. Those it did not ask are out, unless the filing says more about them."""
        sale = self.sale
        if not event.get("who") and "total" not in event:
            sale.quiet, sale.offered = plus(sale.quiet, sale.offered), NONE
            return
        for bidder, state in list(sale.inside.items()):
            if bidder not in event.get("who", ()) and not self._heard_later(position, bidder):
                self._out(bidder, event, "silent" if self._silent(position, bidder, state) else "seller", due=self._missed_on(position, bidder))
        stay = max(unnamed(event), self._unnamed_later(position), key=lambda count: count[0])
        offered = most(sale.offered, stay)
        quiet = most(sale.quiet, self._unnamed_later(position)) if offered == NONE else NONE
        self._pool_out(minus(sale.quiet, quiet), event, "silent", self._missed_on(position))
        self._pool_out(minus(sale.offered, offered), event, "seller")
        sale.quiet, sale.offered = plus(offered, quiet), NONE

    def _deadline(self, position: int, event: dict) -> None:
        if self.rounds and self.rounds[-1]["sale"] == self.sale.number:
            self.rounds[-1]["due"] = event.get("due") or self.rounds[-1]["due"]
            if event["seller"] != "set":
                self.rounds[-1]["kept_to_date"] = "yes" if event["seller"] == "enforced" else "no"

    def _offer(self, position: int, event: dict) -> None:
        sale = self.sale
        self._enter(event)
        for bidder in event.get("who", ()):
            self._price(event, bidder, self.sale.inside.get(bidder))
        others = unnamed(event)
        if others != NONE:
            self.offers.append(self._offer_row(event, "", others) | {"formal": 0, "firm": 0, "why_formal": "", "still_needs": ""})
            if not sale.signed:
                # Those not already inside enter by offering. No more can have offered than were in.
                new = 0 if sale.quiet[1] is None else max(0, others[0] - sale.quiet[1])
                if new and sale.round > 1:
                    self.problems.append((event["id"], f"{others[0]} unnamed bidders make an offer, but at most {sale.quiet[1]} are in "
                                                       "and have not offered. List the ones you know in `who`."))
                sale.unnamed_entrants = plus(sale.unnamed_entrants, (new, new))
                inside = plus(sale.quiet, (new, new))
                sale.quiet, sale.offered = minus(inside, others), plus(sale.offered, (others[0], most(inside, others)[1]))
        if sale.signed or not self.rounds or self.rounds[-1]["sale"] != sale.number:
            return
        answered = next((r for r in self.rounds if r["sale"] == sale.number and r["round"] == event.get("round", sale.round)), None)
        if answered:
            answered["answered"] |= set(event.get("who", ()))
            answered["answered_unnamed"] = plus(answered["answered_unnamed"], others)

    def _limit(self, position: int, event: dict) -> None:
        for bidder in event["who"]:
            if state := self.sale.inside.get(bidder):
                state.limit = event.get("limit") or event.get("refused")
            else:
                self.problems.append((event["id"], f"{self.names[bidder]} is not in the sale at this point."))

    def _negotiating(self, position: int, event: dict) -> None:
        self._enter(event)  # the seller can bring back a bidder it had ended
        for bidder in event["who"]:
            if state := self.sale.inside.get(bidder):
                state.contract = True

    def _exclusivity(self, position: int, event: dict) -> None:
        if event["now"] == "granted" and not self.sale.signed:
            self._negotiating(position, event)
            self._shut_out(position, event)

    def _still_in(self, position: int, event: dict) -> None:
        self._enter(event)

    def _leaves(self, position: int, event: dict) -> None:
        sale = self.sale
        limit = event.get("limit") or event.get("refused")
        for bidder in event.get("who", ()):
            if bidder in sale.inside:
                if limit:
                    sale.inside[bidder].limit = limit
                self._out(bidder, event, event["by"], reported=True)
            elif earlier := next((e for e in reversed(self.exits) if e["bidder"] == bidder and e["sale"] == sale.number), None):
                # It was already out. The later report can only explain why.
                earlier["reason"] = earlier["reason"] or event.get("reason", "")
                earlier["value_high"] = earlier["value_high"] or limit
            elif not sale.signed:
                self.problems.append((event["id"], f"{self.names[bidder]} leaves but never entered."))
        others = unnamed(event)
        if others != NONE and not sale.signed:
            pool = plus(sale.quiet, sale.offered)
            if pool[1] is not None and others[0] > pool[1]:
                self.problems.append((event["id"], f"{others[0]} unnamed bidders leave, but at most {pool[1]} are in."))
            first, second = ("offered", "quiet") if event["by"] == "seller" else ("quiet", "offered")
            taken = most(getattr(sale, first), others)
            setattr(sale, first, minus(getattr(sale, first), taken))
            setattr(sale, second, minus(getattr(sale, second), minus(others, taken)))
            self._pool_out(others, event, event["by"], reported=True)

    def _signed(self, position: int, event: dict) -> None:
        sale = self.sale
        winner = event["who"][0]
        if winner not in sale.inside:
            self.problems.append((event["id"], f"{self.names[winner]} signs but is not in the sale."))
            self._enter(event)
        self._price(event, winner, sale.inside[winner])
        self._shut_out(position, event)
        sale.signed, sale.outcome = event, "signed"

    def _announced(self, position: int, event: dict) -> None:
        self.sale.announced = dates(event)[0]

    def _terminated(self, position: int, event: dict) -> None:
        self.sale.outcome = "signed, then terminated"

    def _decision(self, position: int, event: dict) -> None:
        if event["decides"] == "stop" and not self.sale.signed:
            self.sale.outcome = "ended without a deal"

    # ── Leaving ──────────────────────────────────────────────────────────────

    def _shut_out(self, position: int, event: dict) -> None:
        """Exclusivity or signing closes the door on everyone else."""
        sale = self.sale
        for bidder, state in list(sale.inside.items()):
            if bidder not in event["who"]:
                self._out(bidder, event, "silent" if self._silent(position, bidder, state) else "seller", due=self._missed_on(position, bidder))
        self._pool_out(sale.quiet, event, "silent", self._missed_on(position))
        self._pool_out(sale.offered, event, "seller")
        sale.quiet = sale.offered = NONE

    def _silent(self, position: int, bidder: str, state: Bidder) -> bool:
        """It never made an offer, or it let the last due date pass and nothing more was said."""
        last = self.rounds[-1] if self.sale.round else {"due": ""}
        return not state.offer or bool(last["due"] and state.asked == self.sale.round and bidder not in last["answered"]
                                       and not self._spoke_since_asked(position, bidder))

    def _spoke_since_asked(self, position: int, bidder: str) -> bool:
        for event in reversed(self.doc["events"][:position]):
            if event["type"] == "round" and bidder in event.get("who", ()):
                return False
            if event["type"] in ("still_in", "limit") and bidder in event.get("who", ()):
                return True
        return False

    def _out(self, bidder: str, event: dict, by: str, *, reported: bool = False, due: str = "") -> None:
        state = self.sale.gone[bidder] = self.sale.inside.pop(bidder)
        price = (state.offer or {}).get("price_low")
        if price and state.limit and state.limit < price:
            price = None  # its later words replace its earlier price
        self._exit(event, by, reported, due if by == "silent" else "", {
            "bidder": bidder, "name": self.names[bidder], "type": self.types[bidder], "count_low": 1, "count_high": 1,
            "value_low": price, "value_high": state.limit, "had_offer": int(state.offer is not None)})

    def _pool_out(self, count: Count, event: dict, by: str, due: str = "", *, reported: bool = False) -> None:
        if count != NONE:
            self._exit(event, by, reported, due, {
                "bidder": "", "name": "", "type": "", "count_low": count[0], "count_high": count[1],
                "value_low": None, "value_high": event.get("limit") if reported else None, "had_offer": int(by == "seller")})

    def _exit(self, event: dict, by: str, reported: bool, due: str, who: dict) -> None:
        self.exits.append({
            "deal": self.deal, "sale": self.sale.number, "round": self.sale.round, "event": event["id"],
            "date_low": due or dates(event)[0], "date_high": due or dates(event)[1], "ended_by": by, "reported": int(reported),
            "reason": event.get("reason", "") if reported else "", **who})

    # ── Offers ───────────────────────────────────────────────────────────────

    def _offer_row(self, event: dict, bidder: str, count: Count) -> dict:
        price, live = event.get("price", {}), self.sale.live()
        return {
            "deal": self.deal, "sale": self.sale.number, "round": event.get("round", self.sale.round), "event": event["id"],
            "after_signing": int(self.sale.signed is not None), "signed": int(event["type"] == "signed"),
            "date_low": dates(event)[0], "date_high": dates(event)[1],
            "bidder": bidder, "name": self.names.get(bidder, ""), "type": self.types.get(bidder, ""),
            "count_low": count[0], "count_high": count[1],
            "price_low": price.get("low"), "price_high": price.get("high"),
            "later_max": event.get("later", {}).get("max"), "later_terms": event.get("later", {}).get("terms", ""),
            "stock_pct": event.get("stock_pct"), "mixed": int("mixed" in event), "repeats": int("repeats" in event),
            "contract": int("contract" in event), "asked_for": int("unasked" not in event),
            "conditions": "; ".join(event.get("conditions", ())), "live_low": live[0], "live_high": live[1],
            "new_price": 0, "first_formal": 0, "first_firm": 0}

    def _price(self, event: dict, bidder: str, state: Bidder | None) -> None:
        """Whether the seller could sign this offer, and whether the bidder could still walk away from it."""
        row, signing = self._offer_row(event, bidder, (1, 1)), event["type"] == "signed"
        before = (state.offer if state else None) or {}
        if "price" not in event and ("repeats" in event or signing):
            if not before and "repeats" in event:
                self.problems.append((event["id"], "The offer repeats a price, but no earlier offer is recorded."))
            row |= {key: before.get(key) for key in ("price_low", "price_high", "later_max", "stock_pct")}
        single = row["price_low"] is not None and row["price_low"] == row["price_high"]
        same = bool(before) and all(row[key] == before[key] for key in ("price_low", "price_high", "later_max"))
        why = ""
        if signing:
            why = "signed"
        elif single and state:
            state.contract |= "contract" in event
            current = self.rounds[-1] if self.sale.round else {}
            if "contract" in event:
                why = "contract"
            elif same:
                why = before["why_formal"]  # a repeated price keeps the standing it had
            elif state.contract:
                why = "contract under negotiation"
            elif current.get("final") and "unasked" not in event and (not current["asked"] or state.asked == self.sale.round):
                why = "final call"
        if state:
            state.needs |= {need: event[need] for need in OWN_NEEDS if need in event}
        needs = [] if signing or not state else [need for need in OWN_NEEDS if state.needs.get(need) == "needed"]
        if "can_reprice" in event:
            needs.append("can_reprice")
        row |= {"why_formal": why, "formal": int(bool(why)), "still_needs": "; ".join(needs), "firm": int(bool(why) and not needs)}
        if not self.sale.signed and row["price_low"] is not None:
            row["new_price"] = int(not same)
            for level in ("formal", "firm"):
                row[f"first_{level}"] = int(row[level] and not (same and before[level]))
        self.offers.append(row)
        if state and row["price_low"] is not None and not self.sale.signed:
            state.offer = row
            if state.limit and row["price_low"] > state.limit:
                state.limit = None  # it went past its own limit, so later words replace earlier ones


def tables(doc: dict) -> tuple[dict[str, list[dict]], list[tuple[str, str]]]:
    """The research tables, and the contradictions found on the way as (event, message)."""
    reading = Reading(doc)
    for row in reading.rounds:
        answered = plus((len(row["answered"]), len(row.pop("answered"))), row.pop("answered_unnamed"))
        row.pop("asked")
        row["offers_low"], row["offers_high"] = answered
    last = {(e["sale"], e["bidder"]): e for e in reading.exits if e["bidder"]}
    signed_out = {sale.number: set(sale.signed["who"]) if sale.signed else set() for sale in reading.sales}
    for row in reading.exits:  # a bidder that came back has one final exit, or none if it won
        row["final"] = int(not row["bidder"] or (last[row["sale"], row["bidder"]] is row and row["bidder"] not in signed_out[row["sale"]]))
    sales = []
    for sale in reading.sales:
        named, later = len(sale.entrants), len(sale.later_named)
        entrants = plus((named, named), sale.unnamed_entrants)
        after = plus((later, later), sale.later_entrants)
        row = {"deal": reading.deal, "target": doc["deal"]["target"], "sale": sale.number, "outcome": sale.outcome,
               "started": sale.started, "started_by": sale.started_by, "started_who": sale.started_who,
               "entrants_low": entrants[0], "entrants_high": entrants[1],
               "auction": "yes" if sale.peak[0] >= 2 else "no" if sale.peak[1] is not None and sale.peak[1] < 2 else "unclear"}
        for name, by in (("left", "bidder"), ("cut", "seller"), ("silent", "silent")):
            count = NONE
            for exit_ in reading.exits:
                if exit_["sale"] == sale.number and exit_["final"] and exit_["ended_by"] == by:
                    count = plus(count, (exit_["count_low"], exit_["count_high"]))
            row[f"{name}_low"], row[f"{name}_high"] = count
        price = next((o for o in reversed(reading.offers) if o["sale"] == sale.number and o["signed"]), {})
        winner = sale.signed["who"][0] if sale.signed else ""
        row |= {"joined_teams": sale.absorbed, "rounds": sale.round, "after_signing_low": after[0], "after_signing_high": after[1],
                "winner": reading.names.get(winner, ""), "winner_type": reading.types.get(winner, ""),
                "price": price.get("price_low"), "later_max": price.get("later_max"), "stock_pct": price.get("stock_pct"),
                "signed": dates(sale.signed)[0] if sale.signed else "", "announced": sale.announced,
                "filing_date": doc["deal"]["filing_date"], "last_sale": int(sale is reading.sales[-1])}
        sales.append(row)
    return {"sales": sales, "rounds": reading.rounds, "offers": reading.offers, "exits": reading.exits}, reading.problems
