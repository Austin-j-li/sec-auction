"""The ledger's rules on small made-up sales. Each test is one rule of the guide."""
import datetime as dt
import json
import re
import sqlite3

import pytest

import fetch_filing
from auction import check, store, tables
from auction import format as fmt
from auction.filing import Filing

TEXT = "The parties discussed a sale of the company."
FILING = Filing(f"<p>{TEXT}</p>".encode())


def day(n):
    return (dt.date(2020, 1, 1) + dt.timedelta(days=n)).isoformat()


def ev(kind, who=(), t=1, **fields):
    who = [who] if isinstance(who, str) else list(who)
    return {"type": kind, "date": day(t), "quote": TEXT, "page": "1", **({"who": who} if who else {}), **fields}


def nda(who=(), t=1, **fields):
    return ev("enters", who, t, **{"how": "agreement", **fields})


def offer(who, price, t=3, high=None, **fields):
    return ev("offer", who, t, price={"low": price, "high": high or price}, **fields)


def out(who, how="cut", t=20, **fields):
    return ev("out", who, t, how=how, **fields)


def final(who, price, t=3, high=None, **fields):
    return offer(who, price, t, high, formal="final_call", **fields)


def sign(who="b1", t=20, price=12, **fields):
    return ev("signed", who, t, price={"low": price, "high": price}, **fields)


def ledger(*events):
    names = sorted({b for e in events for b in (*e.get("who", ()), *e.get("members", ()))} or {"b1"})
    return {"format": fmt.FORMAT, "bidders": [{"id": b, "name": f"Bidder {b}", "type": "strategic" if b == "b2" else "financial"} for b in names], "questions": [],
            "deal": {"slug": "demo", "target": "Demo", "background_pages": "1-9", "advisers": []}, "events": [{"id": f"e{n}", **event} for n, event in enumerate(events, 1)]}


def read(*events):
    doc = ledger(*events)
    report = check.check(doc, FILING, "2021-01-01")
    assert not report.errors, report.errors
    found = tables.Reading(doc).tables()
    for sale in found["sales"]:  # every entrant wins, goes out or joins a team
        if sale["outcome"] == "signed":
            assert sale["entrants_low"] == 1 + sum(sale[f"{k}_low"] for k in ("left", "cut", "silent")) + sale["joined_teams"]
    return found


def errors(*events):
    return " | ".join(f"{e['where']} {e['message']}" for e in check.check(ledger(*events), FILING, "2021-01-01").errors)


def worth(*events):
    return [(e["value_low"], e["value_high"]) for e in read(*events)["exits"] if e["last_exit"]]


def formal(found):
    return [(o["bidder"], o["price_low"], o["still_open"]) for o in found["offers"] if o["first_formal"] and o["route"] != "signed"]


# ── Who competed ─────────────────────────────────────────────────────────────


def test_unnamed_bidders_are_counted_with_their_types():
    found = read(ev("contacts", t=0, count={"n": 50, "strategic": 15, "financial": 35}), nda(["b1", "b2"], count={"n": 20, "strategic": 2, "financial": 18}),
                 ev("round", ["b1", "b2"], 2, count={"n": 20}, due=day(5)), offer("b1", 10), offer("b2", 9), ev("offer", count={"n": 3}, t=3, price={"low": 7, "high": 8}),
                 out((), "silent", 5, count={"n": 15}), out((), "cut", 6, count={"n": 3}), ev("round", ["b1", "b2"], 6, final=True), offer("b1", 12, 8, formal="final_call"), sign(), out("b2", "silent"))
    sale, first, last = found["sales"][0], *found["rounds"]
    assert (sale["contacted_low"], sale["contacted_strategic"], sale["agreements_low"], sale["entrants_low"], sale["entrants_strategic"], sale["entrants_financial"]) == (50, 15, 20, 20, 2, 18)
    assert (sale["silent_low"], sale["cut_low"], first["offers_low"], last["asked_low"], last["offers_low"], sale["auction"]) == (16, 3, 5, 2, 1, "yes")


def test_unnamed_bidders_that_confirm_their_offers_are_not_counted_again():
    """Allied Healthcare: eighteen buyers named a price, and fourteen of them confirmed or revised it in the same round."""
    group = lambda n, t: ev("offer", count={"n": n}, t=t, price={"low": 7, "high": 8})  # noqa: E731
    rounds = read(ev("round", t=1), nda(["b1", "b2"], 2, count={"n": 18}), group(16, 3), offer("b1", 9), offer("b2", 8), group(12, 5), offer("b1", 10, 5), sign(), out("b2"), out((), "cut", 20, count={"n": 16}))["rounds"]
    assert (rounds[0]["offers_low"], rounds[0]["offers_high"]) == (18, 18)


def test_a_rival_that_overtakes_a_signed_agreement_wins_an_auction():
    """Quest Software: Insight signed, Dell offered more, and Dell signed on the day that Insight's agreement was terminated."""
    first = [nda(["b1", "b2"]), offer("b1", 10), sign("b1", 5), out("b2", t=5), offer("b2", 12, 6), out("b1", "left", 7), ev("ended", t=8)]
    found = read(*first, sign("b2", 8))["sales"]
    assert [(s["auction"], s["winner"]) for s in found] == [("yes", "Bidder b1"), ("yes", "Bidder b2")] and not errors(*first, sign("b2", 8))
    assert read(*first, nda("b3", 9), sign("b3", 9))["sales"][1]["auction"] == "no"


def test_an_open_count_stays_open():
    sale = read(nda("b1", count={"n": 3, "or_more": True}), offer("b1", 10), out((), "silent", 5, count={"n": 2, "or_more": True}), sign())["sales"][0]
    assert (sale["entrants_low"], sale["entrants_high"], sale["silent_low"], sale["silent_high"]) == (3, None, 2, None)
    sale = read(nda("b1", count={"n": 7, "up_to": 18}), offer("b1", 10), out((), "silent", 5, count={"n": 6, "up_to": 17}), sign())["sales"][0]
    assert (sale["entrants_low"], sale["entrants_high"]) == (7, 18)


def test_a_bidder_that_offers_before_signing_an_agreement_counts_once():
    sale = read(offer("b1", 9, 1), nda(["b1", "b2"], 2, count={"n": 5, "strategic": 1, "financial": 4}), out((), "silent", 5, count={"n": 3}), sign(), out("b2"))["sales"][0]
    assert (sale["entrants_low"], sale["agreements_low"], sale["entrants_strategic"], sale["entrants_financial"]) == (5, 5, 1, 4)


def test_being_asked_or_called_is_not_coming_in():
    sale = read(ev("contacts", ["b1", "b3"], 0, count={"n": 20}), nda("b1"), ev("round", ["b1", "b3"], 2), offer("b1", 10), sign(t=5), ev("round", "b2", 6), ev("contacts", t=6, count={"n": 90}))["sales"][0]
    assert (sale["entrants_low"], sale["auction"], sale["contacted_low"]) == (1, "no", 20)


def test_a_signer_counts_once_however_often_it_signs():
    sale = read(nda(["b1", "b2"], count={"n": 4}), nda("b1", 2), nda("b2", 3), out((), "silent", 4, count={"n": 2}), sign(), out("b2"))["sales"][0]
    assert (sale["agreements_low"], sale["entrants_low"]) == (4, 4)


def test_a_team_is_one_bidder_and_joining_is_not_leaving():
    team = ev("enters", "b4", 5, how="team", members=["b2", "b3"])
    sale = read(nda(["b1", "b2", "b3"]), offer("b2", 9), team, offer("b4", 10, 6), sign(), out("b4"))["sales"][0]
    assert (sale["entrants_low"], sale["joined_teams"], sale["cut_low"]) == (3, 1, 1)
    unnamed = read(nda("b1", count={"n": 4}), ev("enters", "b4", 5, how="team", members_unnamed=2), out("b4", "left", 6), out((), "silent", 7, count={"n": 1}), sign())["sales"][0]
    assert (unnamed["entrants_low"], unnamed["joined_teams"], unnamed["left_low"]) == (4, 1, 1)


def test_a_member_that_acts_alone_ends_the_team():
    """Ancestry.com: two bidders team up and part, one of them wins and the other is cut."""
    found = read(nda(["b1", "b2", "b3"]), final("b3", 9), ev("enters", "b4", 5, how="team", members=["b1", "b3"]), offer("b4", 10, 6), offer("b1", 11, 7), sign(), out(["b2", "b3"]))
    sale = found["sales"][0]
    assert (sale["entrants_low"], sale["joined_teams"], sale["cut_low"]) == (3, 0, 2) and [(e["bidder"], e["value_low"]) for e in found["exits"]] == [("b2", None), ("b3", 9)]


def test_a_bidder_that_left_and_came_back_into_a_team_is_no_loser():
    found = read(nda(["b1", "b2", "b3"]), out("b2", "left", 2), ev("enters", "b2", 3, how="returned"), ev("enters", "b4", 5, how="team", members=["b2", "b3"]), sign("b4"), out("b1"))
    assert (found["sales"][0]["left_low"], found["sales"][0]["cut_low"], found["sales"][0]["joined_teams"]) == (0, 1, 1)


def test_entrants_after_signing_are_kept_apart():
    found = read(nda("b1"), sign(t=2), nda("b2", 3, count={"n": 8}), out("b2", "left", 4))
    sale = found["sales"][0]
    assert (sale["entrants_low"], sale["after_signing_low"], sale["auction"], sale["left_low"], found["exits"][0]["after_signing"]) == (1, 8, "no", 0, 1)


def test_a_loser_that_returns_after_signing_stays_a_loser_and_is_no_new_entrant():
    found = read(nda(["b1", "b2"]), offer("b2", 9), sign(t=5), out("b2", t=5), offer("b2", 13, 7), offer("b3", 12, 8), out(["b2", "b3"], "left", 9), sign(t=10, price=14))
    sale = found["sales"][0]
    assert (sale["cut_low"], sale["left_low"], sale["after_signing_low"], sale["price"], sale["signed"]) == (1, 0, 1, 12, day(5))


def test_a_bidder_that_tops_a_signed_deal_wins_the_next_sale():
    found = read(nda("b1"), sign(t=2), offer("b2", 13, 4), ev("ended", t=5), sign("b2", 5, price=13))
    assert [(s["outcome"], s["winner"]) for s in found["sales"]] == [("signed, then terminated", "Bidder b1"), ("signed", "Bidder b2")]


def test_a_bidder_that_tops_the_signed_deal_and_loses_keeps_its_price():
    exits = read(nda("b1"), offer("b1", 10), sign(t=5), final("b3", 18, 7), out("b3", "cut", 8, limit=19))["exits"]
    assert [(e["after_signing"], e["value_low"], e["value_high"]) for e in exits] == [(1, 18, 19)]


def test_a_team_is_not_counted_on_top_of_a_member_that_has_answered():
    rounds = read(nda(["b1", "b2", "b3"]), offer("b2", 9, 2), ev("round", t=2), offer("b1", 10), ev("enters", "b4", 4, how="team", members=["b2", "b3"]), offer("b4", 11, 5), sign(), out("b4"))["rounds"]
    assert rounds[0]["offers_low"] == 2


def test_two_bidders_before_signing_make_an_auction_even_if_they_never_overlap():
    assert read(nda("b1"), out("b1", "left", 2), offer("b2", 10, 3), sign("b2"))["sales"][0]["auction"] == "yes"


def test_a_bidder_that_comes_back_has_one_final_exit():
    found = read(nda(["b1", "b2"]), offer("b2", 9), out("b2", "left", 5), offer("b2", 11, 7), sign(), out("b2"))
    assert [(e["how"], e["last_exit"]) for e in found["exits"]] == [("left", 0), ("cut", 1)] and found["sales"][0]["left_low"] == 0


# ── The sale and its rounds ──────────────────────────────────────────────────


def test_the_first_steps_are_listed_and_a_review_does_not_start_a_sale():
    found = read(ev("start", t=0, by="seller", step="review"), ev("start", t=0, by="activist", step="review", name="Fund", public=day(0)), ev("start", "b2", 1, by="bidder", step="interest", public=day(3)), nda(["b1", "b2"], 2), sign(), out("b2", "silent"))
    assert (found["sales"][0]["started_by"], found["sales"][0]["public"]) == ("bidder", day(3))
    assert [(e["type"], e["by"], e["detail"], e["who"]) for e in found["events"][:4]] == [
        ("start", "seller", "review", ""), ("start", "activist", "review", "Fund"), ("start", "bidder", "interest", "Bidder b2"), ("enters", "", "agreement", "Bidder b1, Bidder b2")]
    assert read(ev("start", t=0, by="seller", step="review"), offer("b1", 9, 1), sign())["sales"][0]["started_by"] == "bidder"


def test_a_contact_starts_a_sale_only_if_the_filing_says_who_called():
    """Carmike: two sponsors asked first, and the seller had not called anyone."""
    called, sale = ev("contacts", t=0, count={"n": 2}), [nda(["b1", "b2"], 4), sign(), out("b2", "silent")]
    started = lambda *events: read(called, *events, *sale)["sales"][0]["started_by"]  # noqa: E731
    assert started(ev("start", "b1", 2, by="bidder", step="interest"), ev("round", t=3)) == "bidder"
    assert started(ev("round", t=2), ev("start", "b1", 3, by="bidder", step="interest")) == "seller"  # it went out to buyers
    assert started() == "" and "who took the first step" in check.check(ledger(called, *sale), FILING).warnings[0]["message"]


def test_an_unnamed_bidders_offer_can_start_a_sale():
    unnamed = [nda((), 0, how="price", count={"n": 1}), ev("offer", t=1, count={"n": 1}, price={"low": 7}), ev("start", t=2, by="seller", step="sale")]
    assert read(*unnamed, nda("b1", 3), out((), "silent", 5, count={"n": 1}), sign())["sales"][0]["started_by"] == "bidder"


def test_a_new_sale_starts_after_the_old_one_ends():
    found = read(ev("start", t=0, by="seller", step="sale"), nda("b1"), offer("b1", 9), ev("ended", t=4), ev("start", "b2", 5, by="bidder", step="interest"),
                 nda(["b1", "b2"], 6), offer("b2", 10, 7), sign("b2", 9), out("b1", "silent", 9))
    assert [(s["sale"], s["started_by"], s["outcome"], s["entrants_low"]) for s in found["sales"]] == [(1, "seller", "ended without a deal", 1), (2, "bidder", "signed", 2)]


def test_the_first_round_counts_a_standing_offer():
    assert read(offer("b1", 9, 1), ev("round", ["b1", "b2"], 2), offer("b2", 10), sign(), out("b2"))["rounds"][0]["offers_low"] == 2


def test_a_late_answer_counts_in_the_round_it_is_listed_under():
    """Informatica: a first offer that arrives after the call for final offers."""
    rounds = read(nda(["b1", "b2"]), ev("round", t=2), offer("b1", 10), offer("b2", 9, 8), ev("round", "b1", 6, final=True), offer("b1", 11, 7, formal="final_call"), sign(), out("b2"))["rounds"]
    assert [r["offers_low"] for r in rounds] == [2, 1]


def test_whoever_signs_has_answered_and_a_round_after_signing_is_none_of_the_auctions():
    found = read(nda(["b1", "b2"]), ev("round", t=2), offer("b1", 10), offer("b2", 9), out("b2", t=4), ev("round", "b1", 4, final=True), sign(t=6), ev("round", t=8, due=day(12)), ev("deadline", t=12, what="ignored"))
    assert [(r["round"], r["offers_low"]) for r in found["rounds"]] == [(1, 2), (2, 1)] and found["sales"][0]["rounds"] == 2


def test_an_extended_date_and_whether_it_was_kept_are_both_reported():
    row = read(nda("b1"), ev("round", "b1", 2, due=day(5)), ev("deadline", t=5, what="extended", due=day(7)), ev("deadline", t=7, what="enforced"), offer("b1", 9, 7), sign())["rounds"][0]
    assert (row["due"], row["extensions"], row["extended_to"], row["enforced"]) == (day(5), 1, day(7), "yes")


# ── What an offer is ─────────────────────────────────────────────────────────


def test_a_final_range_is_formal_and_marked_as_a_range():
    found = read(nda("b1"), offer("b1", 10, high=11, formal="final_call", second="informal"), offer("b1", 11, 4, formal="contract_talks", contract=True), sign())
    assert [(o["formal"], o["range"], o["contract"], o["second"]) for o in found["offers"][:2]] == [(1, 1, 0, "informal"), (1, 0, 1, "")]


def test_a_draft_contract_alone_does_not_make_an_offer_formal():
    assert read(nda("b1"), offer("b1", 10, contract=True), sign())["offers"][0]["formal"] == 0


def test_a_formal_price_repeated_without_a_reason_stays_formal_and_counts_once():
    offers = read(nda("b1"), offer("b1", 12, formal="final_call"), offer("b1", 12, 5), sign())["offers"]
    assert [(o["formal"], o["first_formal"]) for o in offers] == [(1, 1), (1, 0), (1, 0)]


def test_a_price_a_bidder_goes_back_to_counts_once():
    """Checkpoint Systems: 10.10, 10.15, back to 10.10 and again 10.15."""
    offers = read(nda("b1"), *(offer("b1", price, t, formal="contract_talks") for t, price in enumerate((10.1, 10.15, 10.1, 10.15), 3)), sign(price=10.15))["offers"]
    assert [(o["new_price"], o["first_formal"]) for o in offers] == [(1, 1), (1, 1), (0, 0), (0, 0), (0, 0)]


def test_rivals_are_in_until_the_day_they_go_and_from_the_day_they_come():
    """Cephalon: the winner raised to get exclusivity, and the others went when it was granted. Rofin-Sinar: a rival's late first offer came after the winner's."""
    start = [nda(["b1", "b2", "b3"]), offer("b2", 9)]
    live = lambda *events: [(o["live_low"], o["live_high"]) for o in read(*start, *events, sign())["offers"] if o["route"] == "final_call"]  # noqa: E731
    last = ev("round", "b1", 5, final=True), final("b1", 12, 6)
    assert live(out(["b2", "b3"], t=8), *last) == [(3, 3)] and live(out(["b2", "b3"], t=5), *last) == [(1, 1)]
    assert live(offer("b4", 8, 7), out(["b2", "b3"], t=5), out("b4", t=9), *last) == [(1, 1)]
    assert live(*last, final("b2", 13, 9), out("b3", "left", 7), out("b2", t=20)) == [(3, 3), (2, 2)]


def test_naming_a_limit_leaves_the_standing_offer():
    limit = ev("offer", "b2", 4, price={"high": 9.5})
    assert worth(nda(["b1", "b2"]), final("b2", 9), limit, sign(), out("b2", limit=9.5)) == [(9, 9.5)]


def test_a_confirmed_price_becomes_formal_when_a_contract_is_being_negotiated():
    found = read(nda("b1"), offer("b1", 12), offer("b1", 12, 5, formal="contract_talks"), sign())
    assert formal(found) == [("b1", 12, "")] and [o["new_price"] for o in found["offers"]] == [1, 0, 0]


def test_signing_without_a_restated_price_signs_the_standing_offer():
    later = {"max": 2, "terms": "USD 2 if a drug is approved"}
    signed = read(nda("b1"), offer("b1", 12, formal="contract_talks", later=later, payment="cash"), ev("signed", "b1", 20))["offers"][-1]
    assert (signed["price_low"], signed["later_max"], signed["later_terms"], signed["payment"], signed["new_price"]) == (12, 2, later["terms"], "cash", 0)


def test_a_stated_need_stays_open_through_silence_and_signing_closes_it():
    start = [nda("b1"), offer("b1", 10, formal="contract_talks", financing="open"), offer("b1", 11, 4, formal="contract_talks")]
    found = read(*start, sign())
    assert formal(found) == [("b1", 10, "financing"), ("b1", 11, "financing")] and [o["financing"] for o in found["offers"]] == ["open", "", ""]
    assert (found["offers"][-1]["still_open"], found["offers"][-1]["conditionality"]) == ("", "none")
    assert formal(read(*start, offer("b1", 9, 5, formal="contract_talks", financing="committed"), sign()))[-1] == ("b1", 9, "")


@pytest.mark.parametrize("terms,load", [({}, "none"), ({"financing": "committed", "diligence": "done"}, "none"), ({"diligence": "confirmatory"}, "light"),
                                        ({"conditions": ["exclusivity"]}, "light"), ({"diligence": "substantial"}, "heavy"), ({"financing": "open", "conditions": ["regulatory"]}, "heavy")])
def test_conditions_are_none_light_or_heavy(terms, load):
    assert read(nda("b1"), offer("b1", 10, formal="contract_talks", **terms), sign())["offers"][0]["conditionality"] == load


# ── What a loser would have paid ─────────────────────────────────────────────


@pytest.mark.parametrize("exit_,bounds", [
    ({}, (9, None)), ({"limit": 9.5}, (9, 9.5)), ({"limit": 8}, (None, 8)),  # later words replace the earlier price
    ({"reason": "at_offer"}, (9, 10)), ({"reason": "below_offer"}, (None, 9)), ({"reason": "below_market"}, (None, None)),
    ({"reason": "part_only", "limit": 9}, (None, 9))])  # it took back its offer for the whole
def test_a_loser_is_worth_at_least_its_formal_price_and_at_most_its_limit(exit_, bounds):
    """An informal price can be cheap talk, so it sets no minimum. What the bidder says about it still sets a maximum."""
    assert worth(nda(["b1", "b2"]), final("b2", 9, high=10), out("b2", "cut", 5, **exit_), sign()) == [bounds]
    assert worth(nda(["b1", "b2"]), offer("b2", 9, high=10), out("b2", "cut", 5, **exit_), sign()) == [(None, bounds[1])]


def test_a_bidder_that_left_stood_by_its_formal_price_only_if_it_said_so():
    left = lambda **why: worth(nda(["b1", "b2"]), final("b2", 9), out("b2", "left", 5, **why), sign())  # noqa: E731
    assert left() == [(None, None)] and left(reason="other") == [(None, None)] and left(reason="at_offer") == [(9, 9)]


def test_a_groups_low_and_high_are_not_a_range_and_its_highest_price_is_the_cap():
    """Zep: five bidders at 20 to 22 who could not pay what they had indicated."""
    found = read(nda("b1", count={"n": 6}), offer("b1", 23), ev("offer", count={"n": 5}, t=3, price={"low": 20, "high": 22}), out((), "left", 5, count={"n": 5}, reason="below_offer"), sign())
    assert (found["offers"][1]["range"], found["offers"][1]["price_high"]) == (0, 22)


def test_what_a_bidder_said_when_it_first_went_holds_until_it_offers_more():
    """SeraCare: Company F would not go above its 4.26, came back, named no new price and was cut again."""
    back, start = ev("enters", "b2", 6, how="returned"), [nda(["b1", "b2"]), final("b2", 9)]
    again = lambda *more, **why: worth(*start, out("b2", "cut", 5, **why), back, *more, out("b2", "cut", 9), sign())  # noqa: E731
    assert again(reason="at_offer") == [(9, 9)] and again(reason="below_offer") == [(None, 9)] and again(reason="other") == [(9, None)]
    assert again(final("b2", 8, 7), reason="at_offer") == [(8, 9)] and again(final("b2", 11, 7), reason="at_offer") == [(11, None)]


def test_a_cut_group_keeps_the_price_the_filing_gave_for_it():
    """PetSmart: two bidders below the USD 80 that the board asked for."""
    found = read(nda("b1", count={"n": 3}), offer("b1", 82), ev("offer", count={"n": 2}, t=3, price={"high": 80}), out((), "cut", 5, count={"n": 2}, reason="at_offer"), sign())
    assert (found["exits"][0]["value_low"], found["exits"][0]["value_high"]) == (None, 80)


def test_a_payment_due_later_lifts_the_cap_of_a_best_and_final_offer():
    later = {"terms": "More if earnings grow"}
    assert worth(nda(["b1", "b2"]), final("b2", 44, later=later), sign(), out("b2", limit=44)) == [(44, None)]
    assert worth(nda(["b1", "b2"]), final("b2", 44, later=later | {"max": 2}), sign(), out("b2", limit=44)) == [(44, 46)]


def test_an_exit_keeps_what_was_said_beside_the_label():
    row = read(nda(["b1", "b2"]), offer("b2", 9, high=10), sign(), out("b2", second="left", chance_to_raise="had_chance", reason="at_offer"))["exits"][0]
    assert (row["how"], row["second"], row["chance_to_raise"], row["last_low"], row["last_high"], row["limit_said"]) == ("cut", "left", "had_chance", 9, 10, None)


# ── Checks ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("events,message", [
    ([nda("b1"), out("b2", "left", 2), sign()], "Bidder b2 is out, but it never came in"),
    ([nda(["b1", "b2"]), out("b2", "left", 2), out("b2", "cut", 3), sign()], "already out"),
    ([nda(["b1", "b2"]), offer("b2", 9), sign()], "Bidder b2 came in and did not win"),
    ([nda("b1", count={"n": 3}), out((), "silent", 2, count={"n": 1}), sign()], "3 bidders came in, but the winner, the exits and the teams account for 2"),
    ([nda("b1", count={"n": 3}), out((), "left", 2, count={"n": 4}), sign()], "only 2 are in"),
    ([nda("b1"), ev("offer", t=3, count={"n": 2}, price={"low": 7}), sign()], "only 0 are in"),
    ([nda("b1"), ev("offer", "b1"), sign()], "no_price"),
    ([nda("b1", 5), offer("b1", 10, 3), sign()], "Put events in order"),
    ([nda("b1"), sign(t=400)], "after the filing"),
    ([nda("b1"), offer("b1", 10)], "does not end with a signed sale"),
    ([nda("b1", financing="open"), sign()], "financing"),
    ([nda("b1") | {"date": "2020-02-30"}, sign()], "2020-02-30"),
    ([nda("b1", count={"n": 3, "strategic": 3, "financial": 2}), sign()], "smaller than its parts"),
    ([nda(["b1", "b2"]), sign(), out("b2", "cut", second="cut")], "another reading"),
    ([nda("b1"), ev("enters", "b2", how="team", members=["b1", "b1"]), sign("b2")], "non-unique"),
    ([nda(["b1", "b2"]), sign(t=5), sign("b2", 6), out("b2", t=6)], "Another bidder has signed"),
])
def test_contradictions_are_named(events, message):
    assert message in errors(*events)


def test_an_invented_quotation_is_caught_beside_other_errors():
    invented = nda("b1") | {"quote": "words the filing never used"}
    found = errors(invented, ev("offer", "b1", price={"low": "ten"}), sign())
    assert "does not contain this quotation" in found and "'ten'" in found
    doc = ledger(invented, offer("b1", 10), sign())
    doc["events"][1]["who"] = ["b9"]
    found = " ".join(e["message"] for e in check.check(doc, FILING).errors)
    assert "does not contain" in found and "b9 is not in `bidders`" in found


def test_an_unknown_winner_and_an_empty_round_are_flagged_for_a_person():
    doc = ledger(nda("b1"), ev("round", "b1", 2), ev("round", "b1", 3), sign())
    doc["bidders"][0]["type"] = "unknown"
    report = check.check(doc, FILING)
    assert not report.errors and [w["where"] for w in report.warnings] == ["e4", "e2", "e4"]


def test_typographic_and_hidden_characters_do_not_break_a_quotation():
    assert Filing(b"<p>The Company&#8217;s <b>bo</b>ard &#8203;met&nbsp;twice.</p>").find("The Company's board met twice.")


# ── The research data ────────────────────────────────────────────────────────


def test_data_build_leaves_out_what_fails_a_check(tmp_path):
    folder, page = tmp_path / "in", tmp_path / "f.htm"
    folder.mkdir()
    page.write_text(f"<p>{TEXT}</p>", encoding="utf-8")
    row = {"file": "f.htm", "sha256": store.hashlib.sha256(page.read_bytes()).hexdigest(), "date_filed": "2021-01-01"}
    good = ledger(nda(["b1", "b2"]), final("b2", 9), offer("b1", 12, 4, formal="contract_talks"), sign(), out("b2"))
    alone = ledger(nda("b1"), sign())
    for name, doc in (("good", good), ("alone", alone), ("bad", good | {"events": good["events"][:2]}), ("lost", good)):
        (folder / f"{name}.json").write_text(json.dumps(doc | {"deal": doc["deal"] | {"slug": name}}), encoding="utf-8")
    manifest = store.build(list(folder.glob("*.json")), tmp_path / "out", {name: (page, row) for name in ("good", "alone", "bad")})
    assert [d["deal"] for d in manifest["deals"]] == ["alone", "good"] and [d["deal"] for d in manifest["left_out"]] == ["bad", "lost"]
    db = sqlite3.connect(tmp_path / "out/deals.sqlite")
    assert db.execute("SELECT price_low FROM formal_prices").fetchall() == [(9,), (12,)]
    assert db.execute("SELECT value_low, value_high FROM loser_values").fetchall() == [(9, None)]
    assert (tmp_path / "out/loser_values.csv").is_file()


def test_the_guide_matches_the_format_and_names_no_deal():
    """A deal named in the guide would give a blind reader an answer. A one-word target can be an ordinary word."""
    def words(value):
        return " ".join(re.findall(r"[a-z0-9]+", value.lower()))
    text = fmt.GUIDE.read_text(encoding="utf-8")
    assert f"**Instruction {fmt.GUIDE_VERSION}** (`{fmt.FORMAT}`" in text
    names = {words(row["deal"]) for row in fetch_filing.read_csv(fetch_filing.RAW / "MANIFEST.csv")}
    names |= {name for row in fetch_filing.read_csv(fetch_filing.SEED) if " " in (name := words(row["target_name"]))}
    assert not [name for name in names if f" {name} " in f" {words(text)} "]


def test_the_filings_kept_here_are_unchanged():
    assert not [trouble for path, row in fetch_filing.filings([fetch_filing.RAW]).values() if (trouble := fetch_filing.problem(path, row))]
