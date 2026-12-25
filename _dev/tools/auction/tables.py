"""The research tables that follow from a ledger, by adding up: sales, rounds, offers, exits, bidders, advisers and the events themselves.

The reader says who came, who offered what and how each bidder went. Nothing is inferred here except which stated
needs are still open. Every count is an interval (low, high), and high is None when the filing sets no upper bound.
"""
from __future__ import annotations

from dataclasses import dataclass, field

Count = tuple[int, int | None]
NONE: Count = (0, 0)
OPEN = {"diligence": "substantial", "financing": "open"}  # the answer that leaves each of the bidder's own needs open


def plus(a: Count, b: Count) -> Count:
    return a[0] + b[0], None if a[1] is None or b[1] is None else a[1] + b[1]


def minus(a: Count, b: Count) -> Count:
    return 0 if b[1] is None else max(0, a[0] - b[1]), None if a[1] is None else max(0, a[1] - b[0])


def dates(event: dict) -> tuple[str, str]:
    """The earliest and latest possible day. An open end is empty."""
    return event.get("date") or event.get("from", ""), event.get("date") or event.get("to", "")


def count(event: dict) -> Count:
    named, given = len(event.get("who", ())), event.get("count")
    if not given:
        return named, named
    n = max(named, given["n"])
    return n, None if "or_more" in given else max(n, given.get("up_to", n))


def unnamed(event: dict) -> Count:
    named = len(event.get("who", ()))
    return minus(count(event), (named, named))


@dataclass
class Sale:
    number: int
    steps: list[tuple[str, str, str]] = field(default_factory=list)  # (side, step, day)
    contacted: dict = field(default_factory=dict)
    live: dict[str, dict] = field(default_factory=dict)  # each named bidder that is in: its last offer and its open needs
    gone: dict[str, dict] = field(default_factory=dict)
    others: Count = NONE  # unnamed bidders that are in
    entrants: set = field(default_factory=set)  # every named bidder that came in on its own
    entrants_unnamed: Count = NONE
    unnamed_types: dict[str, int] = field(default_factory=lambda: {"strategic": 0, "financial": 0})
    signers: set = field(default_factory=set)
    signers_unnamed: Count = NONE
    later: set = field(default_factory=set)  # entrants after signing
    later_unnamed: Count = NONE
    came: tuple[list, list] = field(default_factory=lambda: ([], []))  # the events that brought bidders in, before and after signing
    teams: dict[str, tuple[dict, int]] = field(default_factory=dict)  # a team's named members as they stood, and how many it has unnamed
    round: int = 0
    signed: dict | None = None
    announced: str = ""
    outcome: str = "open"

    def inside(self) -> Count:
        return plus((len(self.live), len(self.live)), self.others)

    def joined(self) -> int:
        """How many bidders disappeared into a team."""
        return sum(len(members) + others - 1 for members, others in self.teams.values())

    def entered(self) -> Count:
        return plus((len(self.entrants), len(self.entrants)), self.entrants_unnamed)


class Reading:
    def __init__(self, doc: dict) -> None:
        self.doc, self.deal = doc, doc["deal"]["slug"]
        self.names = {b["id"]: b["name"] for b in doc["bidders"]}
        self.types = {b["id"]: b["type"] for b in doc["bidders"]}
        self.problems: list[tuple[str, str]] = []
        self.sales, self.rounds, self.offers, self.exits, self.log = [Sale(1)], [], [], [], []
        self.moves: list[tuple[int, dict, Count]] = []  # (sale, event, by how much it changed the number of bidders in)
        over = False
        for event in doc["events"]:
            if over and event["type"] not in ("announced", "out"):
                self.sales.append(Sale(self.sale.number + 1))
                over = False
            sale, before, inside = self.sale, (self.sale.entered(), len(self.sale.later), self.sale.later_unnamed), self.sale.inside()
            getattr(self, f"_{event['type']}")(event)
            if before != (sale.entered(), len(sale.later), sale.later_unnamed):
                sale.came[sale.signed is not None].append(event["id"])
            if inside != (now := sale.inside()):
                self.moves.append((sale.number, event, (now[0] - inside[0], 0 if None in (now[1], inside[1]) else now[1] - inside[1])))
            self._note(event)
            over |= event["type"] == "ended"
        self._by_date()
        self._finish()

    @property
    def sale(self) -> Sale:
        return self.sales[-1]

    def _say(self, bidders) -> str:
        return ", ".join(self.names[b] for b in bidders)

    def _note(self, event: dict) -> None:
        """The event as a row, so that every date, step and entry can be read in order."""
        number = count(event) if "who" in event or "count" in event else (None, None)
        self.log.append({
            "deal": self.deal, "sale": self.sale.number, "round": self.sale.round, "event": event["id"], "type": event["type"],
            "detail": next((event[k] for k in ("step", "how", "what", "formal") if k in event), ""), "by": event.get("by", ""),
            "bidders": "; ".join(event.get("who", ())), "who": self._say(event.get("who", ())) or event.get("name", ""), "members": "; ".join(event.get("members", ())), "count_low": number[0], "count_high": number[1],
            **{k: event.get("count", {}).get(k) for k in ("strategic", "financial")}, "date_low": dates(event)[0], "date_high": dates(event)[1],
            "due": event.get("due", ""), "public": event.get("public", ""), "no_price": event.get("no_price", ""), "note": event.get("note", ""), "quote": event["quote"], "page": event["page"]})

    def _by_date(self) -> None:
        """Count who was in on the day of each offer. A late answer, and whoever did not go on, is listed under the earlier
        round, so the list is not always in the order of time. Where the dates leave it open, the list decides."""
        place = {event["id"]: n for n, event in enumerate(self.doc["events"])}
        for row in (o for o in self.offers if not o["after_signing"]):
            for sale, event, (low, high) in self.moves:
                (first, last), listed = dates(event), place[event["id"]] - place[row["event"]]
                if sale == row["sale"] and listed < 0 and first and row["date_high"] and first > row["date_high"]:
                    low, high = -low, -high  # listed before the offer, but it came later
                elif not (sale == row["sale"] and listed > 0 and last and row["date_low"] and last < row["date_low"]):
                    continue
                row["live_low"] += low
                if row["live_high"] is not None:
                    row["live_high"] += high

    def _finish(self) -> None:
        """Everyone who came in wins, goes out or joins a team, and each bidder that lost has one final exit."""
        for sale in self.sales:
            winner = sale.signed["who"][0] if sale.signed else ""
            final = {(e["after_signing"], e["bidder"]): e for e in self.exits if e["sale"] == sale.number and e["bidder"]}
            joined = {b for members, _ in sale.teams.values() for b in members}
            total = (sale.joined() + 1,) * 2
            for row in (e for e in self.exits if e["sale"] == sale.number):
                row["last_exit"] = int(not row["bidder"] or final[row["after_signing"], row["bidder"]] is row and row["bidder"] != winner and row["bidder"] not in joined)
                if row["last_exit"] and not row["after_signing"]:
                    total = plus(total, (row["count_low"], row["count_high"]))
            if not sale.signed:
                continue
            end, entered = sale.signed["id"], sale.entered()
            if left := [b for b in sale.live if b != winner]:
                self.problems.append((end, f"{self._say(left)} came in and did not win. Say with `out` how it went."))
            elif entered[1] is not None and total[0] > entered[1] or total[1] is not None and total[1] < entered[0]:
                self.problems.append((end, f"{entered[0]} bidders came in, but the winner, the exits and the teams account for {total[0]}. Check the unnamed ones."))
        if not self.sale.signed:
            self.problems.append((self.doc["events"][-1]["id"], "The ledger does not end with a signed sale."))

    # ── Coming in ────────────────────────────────────────────────────────────

    def _come(self, bidders) -> None:
        """Bring named bidders in, or back in."""
        sale = self.sale
        for bidder in bidders:
            self._split(bidder)
            if bidder not in sale.live:
                sale.live[bidder] = sale.gone.pop(bidder, None) or {"offer": None, "open": set()}
                if bidder not in sale.teams:
                    sale.entrants.add(bidder)

    def _come_later(self, bidders, others: Count = NONE) -> None:
        """Bidders that come in once the agreement is signed are counted apart, and an earlier entrant is not new."""
        sale = self.sale
        sale.later |= {b for b in bidders if b not in sale.entrants and b not in sale.teams}
        sale.later_unnamed = plus(sale.later_unnamed, others)

    def _split(self, bidder: str) -> None:
        """A member that acts on its own ends the team, and its members stand as they did before."""
        sale = self.sale
        if team := next((t for t, (members, _) in sale.teams.items() if bidder in members and t in sale.live), None):
            members, others = sale.teams.pop(team)
            del sale.live[team]
            sale.live |= members
            sale.others = plus(sale.others, (others, others))

    def _start(self, event: dict) -> None:
        self.sale.steps.append((event["by"], event["step"], dates(event)[0]))

    def _contacts(self, event: dict) -> None:
        sale = self.sale
        if sale.signed:
            return
        now = {"low": count(event)[0], "high": count(event)[1], **{k: event["count"].get(k) for k in ("strategic", "financial")}}
        sale.contacted = {k: None if sale.contacted[k] is None or v is None else sale.contacted[k] + v for k, v in now.items()} if sale.contacted else now

    def _enters(self, event: dict) -> None:
        sale, who, others = self.sale, event.get("who", ()), unnamed(event)
        if sale.signed:
            return self._come_later(who, others)
        if event["how"] == "team":
            return self._team(event)
        self._come(who)
        sale.entrants_unnamed, sale.others = plus(sale.entrants_unnamed, others), plus(sale.others, others)
        if sale.round:
            self.rounds[-1]["answered_most"] = plus(self.rounds[-1]["answered_most"], others)
        for kind in sale.unnamed_types:
            sale.unnamed_types[kind] += self._unnamed_of(event, kind) or 0
        if event["how"] == "agreement":
            sale.signers |= set(who)
            sale.signers_unnamed = plus(sale.signers_unnamed, others)

    def _unnamed_of(self, event: dict, kind: str) -> int | None:
        """How many of the bidders an event counts without naming are of this type, if the filing says."""
        given = event.get("count", {}).get(kind)
        return None if given is None else max(0, given - sum(self.types[b] == kind for b in event.get("who", ())))

    def _team(self, event: dict) -> None:
        sale, team, members, others = self.sale, event.get("who", ()), event.get("members", ()), event.get("members_unnamed", 0)
        for bidder in members:
            self._split(bidder)
        if len(team) != 1 or team[0] in sale.entrants or len(members) + others < 2 or any(b not in sale.live for b in members):
            return self.problems.append((event["id"], "A team is one new bidder in `who`, formed by at least two bidders that are in the sale."))
        joined = {b: sale.live.pop(b) for b in members}
        sale.teams[team[0]] = joined, others
        sale.live[team[0]] = {"offer": None, "open": set().union(*(state["open"] for state in joined.values()))}
        sale.others = minus(sale.others, (others, others))

    # ── Rounds ───────────────────────────────────────────────────────────────

    def _round(self, event: dict) -> None:
        sale = self.sale
        if sale.signed:  # it looks for a better buyer and is none of the auction's rounds
            return
        sale.round += 1
        sale.steps.append(("seller", "round", dates(event)[0]))  # it goes out to buyers. A contact alone does not say who called
        known = "who" in event or "count" in event
        self._come(b for b in event.get("who", ()) if b in sale.gone)  # being asked again brings a bidder back; being asked does not bring one in
        asked = count(event) if known else (None, None)
        self.rounds.append({
            "deal": self.deal, "sale": sale.number, "round": sale.round, "event": event["id"], "opened": dates(event)[0], "final": int("final" in event),
            "due": event.get("due", ""), "extensions": 0, "extended_to": "", "enforced": "", "asked_low": asked[0], "asked_high": asked[1],
            # The first round counts a standing offer that the seller still considered.
            "answered": {b for b, state in sale.live.items() if state["offer"]} if sale.round == 1 else set(), "answered_unnamed": NONE, "answered_most": sale.others})

    def _deadline(self, event: dict) -> None:
        if self.sale.signed:
            return
        if not self.sale.round:
            return self.problems.append((event["id"], "No round is open. Record the round before its due date."))
        row, what = self.rounds[-1], event["what"]
        if what == "extended":
            row["extensions"], row["extended_to"] = row["extensions"] + 1, event.get("due", "")
        elif what == "set" or not row["due"]:
            row["due"] = event.get("due", "")
        if what in ("enforced", "ignored"):
            row["enforced"] = "yes" if what == "enforced" else "no"

    # ── Offers ───────────────────────────────────────────────────────────────

    def _offer(self, event: dict) -> None:
        sale, who, others = self.sale, event.get("who", ()), unnamed(event)
        if not sale.signed:
            sale.steps.append(("bidder", "offer", dates(event)[0]))
            self._come(who)
            if sale.others[1] is not None and others[0] > sale.others[1]:
                self.problems.append((event["id"], f"{others[0]} unnamed bidders make an offer, but only {sale.others[1]} are in. Name the ones you know in `who`, or record how the others came in."))
            if sale.round:
                answered = self.rounds[-1]["answered"]
                answered |= {b for b in who if not answered & {*sale.teams.get(b, ({}, 0))[0]}}  # a team is not counted on top of a member that has answered
                self.rounds[-1]["answered_unnamed"] = plus(self.rounds[-1]["answered_unnamed"], others)
        else:
            self._come_later(who)
        for bidder in who:
            self._price(event, bidder, (1, 1))
        if others != NONE:
            self._price(event, "", others)

    def _price(self, event: dict, bidder: str, many: Count) -> None:
        """One offer: its terms, what makes it formal and which stated needs are still open."""
        sale, signing, price, later = self.sale, event["type"] == "signed", event.get("price", {}), event.get("later", {})
        state = sale.live.get(bidder) or {"offer": None, "open": set()}
        before = state["offer"] or {}
        terms = {"price_low": price.get("low"), "price_high": price.get("high"), "later_max": later.get("max"), "later_terms": later.get("terms", ""), "payment": event.get("payment", ""), "no_price": event.get("no_price", "")}
        if signing and not price:  # the filing gives no price again, so the standing offer was signed
            terms = {key: before.get(key, terms[key]) for key in terms}
        alike = lambda offer: all(terms[key] == offer[key] for key in ("price_low", "price_high", "later_max"))  # noqa: E731
        same = bool(before) and alike(before)
        named = [o for o in self.offers if bidder and (o["bidder"], o["sale"]) == (bidder, sale.number) and alike(o)]
        for need, answer in OPEN.items():
            if need in event:
                (state["open"].add if event[need] == answer else state["open"].discard)(need)
        if signing:
            state["open"].clear()
        route, conditions, priced = "signed" if signing else event.get("formal") or (before["route"] if same else ""), event.get("conditions", []), terms["price_low"] is not None
        row = {
            "deal": self.deal, "sale": sale.number, "round": sale.round, "event": event["id"], "after_signing": int(sale.signed is not None),
            "date_low": dates(event)[0], "date_high": dates(event)[1], "bidder": bidder, "name": self.names.get(bidder, ""), "type": self.types.get(bidder, ""),
            "count_low": many[0], "count_high": many[1], **terms, "range": int(priced and terms["price_low"] != terms["price_high"] and count(event) == (1, 1)),  # a group's low and high are different bidders' prices
            
            "formal": int(bool(route) and priced), "route": route, "second": event.get("second", ""), "contract": int("contract" in event), "public": event.get("public", ""),
            "diligence": event.get("diligence", ""), "financing": event.get("financing", ""), "still_open": "; ".join(sorted(state["open"])), "conditions": "; ".join(conditions),
            "conditionality": "heavy" if state["open"] else "light" if conditions or event.get("diligence") == "confirmatory" else "none",
            "live_low": sale.inside()[0], "live_high": sale.inside()[1], "new_price": int(priced and not named)}
        row["first_formal"] = int(row["formal"] and not any(o["formal"] for o in named))
        self.offers.append(row)
        if priced:  # a bidder that only names a limit keeps its standing offer
            state["offer"] = row

    # ── Going ────────────────────────────────────────────────────────────────

    def _exclusivity(self, event: dict) -> None:
        if not self.sale.signed and (missing := [b for b in event["who"] if b not in self.sale.live]):
            self.problems.append((event["id"], f"{self._say(missing)} is not in the sale at this point."))

    def _out(self, event: dict) -> None:
        sale, others = self.sale, unnamed(event)
        for bidder in event.get("who", ()):
            self._split(bidder)
            if bidder in sale.live:
                state = sale.gone[bidder] = sale.live.pop(bidder)
                self._exit(event, bidder, (1, 1), state["offer"])
            elif sale.signed and (bidder in sale.later or bidder in sale.gone):
                said = [o for o in self.offers if o["bidder"] == bidder and o["sale"] == sale.number and o["after_signing"] and o["price_low"] is not None]
                self._exit(event, bidder, (1, 1), said[-1] if said else None, after=1)
            elif bidder in sale.gone:
                self.problems.append((event["id"], f"{self.names[bidder]} is already out. If it came back, record that first with `enters`, `returned`."))
            else:
                self.problems.append((event["id"], f"{self.names[bidder]} is out, but it never came in. If an earlier count includes it, list it in that event's `who`."))
        if others == NONE:
            return
        after = int(sale.signed is not None and not sale.others[0])
        if not after and sale.others[1] is not None and others[0] > sale.others[1]:
            self.problems.append((event["id"], f"{others[0]} unnamed bidders are out, but only {sale.others[1]} are in. Check which of them you have named."))
        if not after:
            sale.others = minus(sale.others, others)
        # The filing gave a price for a group of this size, and only for one such group.
        priced = [o for o in self.offers if not o["bidder"] and o["sale"] == sale.number and (o["count_low"], o["count_high"]) == others and event["how"] != "silent"]
        self._exit(event, "", others, priced[0] if len(priced) == 1 else None, after)

    def _exit(self, event: dict, bidder: str, many: Count, offer: dict | None, after: int = 0) -> None:
        """How a bidder went, what it said, and the bounds that this puts on what it would have paid in the main reading."""
        reason, limit = event.get("reason", ""), event.get("limit")
        last = (offer["price_low"], offer["price_high"]) if offer else (None, None)
        # Only a formal price that still stood is a minimum. An informal one can be cheap talk, and the estimation decides what it says.
        stood = offer and offer["formal"] and (event["how"] != "left" or reason == "at_offer")
        low, high = last[0] if stood else None, limit
        if reason == "at_offer" and not limit:
            high = last[1]
        elif reason == "below_offer":
            low, high = None, limit or last[0 if offer and offer["range"] else 1]
        elif reason in ("below_market", "part_only") or (low and limit and limit < low):
            low = None  # its later words replace its earlier price
        if before := next((e for e in reversed(self.exits) if bidder and (e["bidder"], e["sale"], e["after_signing"]) == (bidder, self.sale.number, after)), None):
            if high is None and before["value_high"] and (last[1] or 0) <= before["value_high"]:  # the limit it named when it first went holds until it offers more
                high = before["value_high"]
                low = low if last != (before["last_low"], before["last_high"]) else before["value_low"]
        if offer and offer["later_terms"] and high is not None and high == last[1]:  # its last price came with a payment due later
            high = high + offer["later_max"] if offer["later_max"] else None
        self.exits.append({
            "deal": self.deal, "sale": self.sale.number, "round": self.sale.round, "event": event["id"], "after_signing": after,
            "date_low": dates(event)[0], "date_high": dates(event)[1], "bidder": bidder, "name": self.names.get(bidder, ""), "type": self.types.get(bidder, ""),
            "count_low": many[0], "count_high": many[1], **{kind: None if bidder else self._unnamed_of(event, kind) for kind in ("strategic", "financial")},
            "how": event["how"], "second": event.get("second", ""), "chance_to_raise": event.get("chance_to_raise", ""), "reason": reason,
            "last_low": last[0], "last_high": last[1], "limit_said": event.get("limit"), "value_low": low, "value_high": high})

    def _overtook(self, sale: Sale, winner: str) -> bool:
        """Whether the winner overtook a signed agreement, so that it won the contest that began in the sale before."""
        before = self.sales[sale.number - 2] if sale.number > 1 else sale
        return before.signed is not None and winner in (before.entrants | before.later) - {before.signed["who"][0]}

    def _signed(self, event: dict) -> None:
        sale, winner = self.sale, event["who"][0]
        if sale.signed and sale.signed["who"][0] != winner:
            return self.problems.append((event["id"], "Another bidder has signed. Record with `ended` that its agreement was terminated."))
        if not sale.signed and winner not in sale.live:
            if not self._overtook(sale, winner):  # it comes in with its own signature
                self.problems.append((event["id"], f"{self.names[winner]} signs, but it is not in the sale at this point."))
            self._come([winner])
        if sale.round and not sale.signed:  # whoever signs has answered the round it signed in
            self.rounds[-1]["answered"].add(winner)
        self._price(event, winner, (1, 1))
        sale.signed, sale.outcome = sale.signed or event, "signed"

    def _announced(self, event: dict) -> None:
        self.sale.announced = self.sale.announced or dates(event)[0]

    def _ended(self, event: dict) -> None:
        self.sale.outcome = "signed, then terminated" if self.sale.signed else "ended without a deal"

    # ── The tables ───────────────────────────────────────────────────────────

    def tables(self) -> dict[str, list[dict]]:
        rounds = []
        for row in self.rounds:  # unnamed bidders that confirm or revise their offers are counted once, so no more can answer than are in
            (low, high), most = row["answered_unnamed"], row["answered_most"][1]
            offers = plus((len(row["answered"]),) * 2, (low, high) if most is None else (min(low, most), most if high is None else min(high, most)))
            rounds.append({k: v for k, v in row.items() if not k.startswith("answered")} | {"offers_low": offers[0], "offers_high": offers[1]})
        bidders = [{"deal": self.deal, "bidder": b["id"], "name": b["name"], "type": b["type"], "listed": b.get("public"), "non_us": int("non_us" in b)} for b in self.doc["bidders"]]
        advisers = [{"deal": self.deal, "name": a["name"], "role": a["role"], "client": a["client"], "date": a.get("date", "")} for a in self.doc["deal"]["advisers"]]
        return {"sales": [self._sale(sale) for sale in self.sales], "rounds": rounds, "offers": self.offers, "exits": self.exits,
                "bidders": bidders, "advisers": advisers, "events": self.log}

    def _sale(self, sale: Sale) -> dict:
        entered, signers, later = sale.entered(), plus((len(sale.signers),) * 2, sale.signers_unnamed), plus((len(sale.later),) * 2, sale.later_unnamed)
        raised = next((step for step in sale.steps if step[1] != "review"), ("", "", ""))
        price = next((o for o in self.offers if o["sale"] == sale.number and o["route"] == "signed"), {})
        winner = sale.signed["who"][0] if sale.signed else ""
        row = {"deal": self.deal, "target": self.doc["deal"]["target"], "sale": sale.number, "last_sale": int(sale is self.sale), "outcome": sale.outcome,
               "started_by": raised[0], "started": raised[2], "public": min((e["public"] for e in self.log if e["sale"] == sale.number and e["public"] and e["by"] != "activist"), default=""),
               **{f"contacted_{k}": sale.contacted.get(k) for k in ("low", "high", "strategic", "financial")},
               "agreements_low": signers[0], "agreements_high": signers[1], "entrants_low": entered[0], "entrants_high": entered[1],
               **{f"entrants_{kind}": n + sum(self.types[b] == kind for b in sale.entrants) for kind, n in sale.unnamed_types.items()},
               "auction": "yes" if entered[0] >= 2 or winner and self._overtook(sale, winner) else "no" if entered[1] is not None and entered[1] < 2 else "unclear", "rounds": sale.round}
        for how in ("left", "cut", "silent"):
            total = NONE
            for exit_ in self.exits:
                if exit_["sale"] == sale.number and exit_["how"] == how and exit_["last_exit"] and not exit_["after_signing"]:
                    total = plus(total, (exit_["count_low"], exit_["count_high"]))
            row[f"{how}_low"], row[f"{how}_high"] = total
        return row | {
            "joined_teams": sale.joined(), "after_signing_low": later[0], "after_signing_high": later[1],
            "winner": self.names.get(winner, ""), "winner_type": self.types.get(winner, ""), "price": price.get("price_low"), "price_high": price.get("price_high"), "later_max": price.get("later_max"),
            "payment": price.get("payment", ""), "price_unit": self.doc["deal"].get("price_unit", "USD per share"), "part_only": int("part_only" in (sale.signed or {})),
            "signed": dates(sale.signed)[0] if sale.signed else "", "announced": sale.announced}
