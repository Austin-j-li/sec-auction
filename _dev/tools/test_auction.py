"""The ledger's rules on small made-up sales. Each test is one rule of the guide."""
import datetime as dt
import json
import sqlite3

import pytest

from auction import check, derive, store
from auction import format as fmt

TEXT = "The parties discussed a sale of the company."


def day(n):
    return (dt.date(2020, 1, 1) + dt.timedelta(days=n)).isoformat()


def ev(kind, who=(), t=1, **fields):
    who = [who] if isinstance(who, str) else list(who)
    return {"type": kind, "date": day(t), "quote": TEXT, "page": "1", **({"who": who} if who else {}), **fields}


def of(low, high=None):
    return {"low": low, "words": "several", **({"high": high} if high else {})}


def nda(who=(), t=1, **fields):
    return ev("enters", who, t, how="agreement", **fields)


def offer(who, price, t=3, high=None, **fields):
    return ev("offer", who, t, price={"low": price, "high": high or price}, **fields)


def sign(who="b1", t=20, price=12, **fields):
    return ev("signed", who, t, price={"low": price, "high": price}, **fields)


def ledger(*events):
    names = sorted({b for e in events for b in (*e.get("who", ()), *e.get("before", ()))} or {"b1"})
    return {"format": fmt.FORMAT, "bidders": [{"id": b, "name": f"Bidder {b}", "type": "financial"} for b in names], "questions": [],
            "deal": {"slug": "demo", "target": "Demo", "filing_type": "DEFM14A", "filing_date": "2021-01-01", "background_pages": "1-9",
                     "summary": "Several buyers discussed a sale.", "advisers": []},
            "events": [{"id": f"e{n}", **event} for n, event in enumerate(events, 1)]}


def read(*events):
    doc = ledger(*events)
    report = check.check(doc, texts=(TEXT,), filing_date="2021-01-01")
    assert report.ok, report.errors
    tables = derive.tables(doc)[0]
    for sale in tables["sales"]:  # every entrant wins, leaves, is cut, falls silent or joins a team
        if sale["outcome"] == "signed":
            assert sale["entrants_low"] == 1 + sum(sale[f"{k}_low"] for k in ("left", "cut", "silent")) + sale["joined_teams"]
    return tables


def errors(*events, texts=(TEXT,)):
    return " | ".join(f"{e['where']} {e['message']}" for e in check.check(ledger(*events), texts=texts).errors)


def exits(tables):
    return {e["bidder"] or "unnamed": (e["ended_by"], e["date_low"]) for e in tables["exits"] if e["final"]}


def formal(tables):
    return [(o["bidder"], o["price_low"], o["still_needs"]) for o in tables["offers"] if o["first_formal"] and not o["signed"]]


# ── Who is in ────────────────────────────────────────────────────────────────


def test_unnamed_bidders_are_counted_not_tracked():
    t = read(ev("round", t=0, due=day(5)), nda(["b1", "b2"], total=of(20, 20)), offer("b1", 10), offer("b2", 9),
             ev("offer", t=3, total=of(3, 3), price={"low": 7, "high": 8}), ev("round", ["b1", "b2"], 6, final=True), offer("b1", 12, 8), sign())
    sale, first, last = t["sales"][0], *t["rounds"]
    assert (sale["entrants_low"], sale["silent_low"], sale["cut_low"], sale["left_low"]) == (20, 15, 4, 0)
    assert (first["offers_low"], last["asked_low"], last["offers_low"], sale["auction"]) == (5, 2, 1, "yes")


def test_open_count_stays_open():
    sale = read(nda("b1", total=of(3)), offer("b1", 10), sign())["sales"][0]
    assert (sale["entrants_low"], sale["entrants_high"]) == (3, None) and (sale["silent_low"], sale["silent_high"]) == (2, None)


def test_team_is_one_bidder_and_joining_is_not_leaving():
    t = read(nda(["b1", "b2", "b3"]), offer("b2", 9), ev("teams_up", "b4", 5, before=["b2", "b3"]), offer("b4", 10, 6), sign(t=9))
    assert (t["sales"][0]["entrants_low"], t["sales"][0]["joined_teams"]) == (3, 1) and exits(t) == {"b4": ("seller", day(9))}


def test_entrant_after_signing_is_kept_apart():
    sale = read(nda("b1"), sign(t=2), nda(t=3, total=of(8, 8)))["sales"][0]
    assert (sale["entrants_low"], sale["after_signing_low"], sale["auction"]) == (1, 8, "no")


def test_two_bidders_before_signing_make_an_auction_even_if_they_never_overlap():
    t = read(nda("b1"), ev("leaves", "b1", 2, by="bidder"), offer("b2", 10, 3), sign("b2"))
    assert t["sales"][0]["auction"] == "yes"


# ── Who ended it ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("extra,expected", [
    ([], ("silent", day(6))),  # missed the final date and nothing more was said
    ([ev("still_in", "b2", 7)], ("seller", day(9))),  # the seller kept the door open until it signed
    ([ev("leaves", "b2", 7, by="bidder")], ("bidder", day(7))),
])
def test_missed_deadline(extra, expected):
    start = [nda(["b1", "b2"]), ev("round", ["b1", "b2"], 2), offer("b1", 10), offer("b2", 9),
             ev("round", ["b1", "b2"], 4, final=True, due=day(6)), offer("b1", 11, 6)]
    assert exits(read(*start, *extra, sign(t=9)))["b2"] == expected


def test_refusing_to_raise_is_not_leaving_and_sets_a_ceiling():
    t = read(nda(["b1", "b2"]), offer("b2", 9), ev("limit", "b2", 4, limit=9.5), offer("b1", 10, 5), sign(t=9))
    out = next(e for e in t["exits"] if e["bidder"] == "b2")
    assert (out["ended_by"], out["value_low"], out["value_high"]) == ("seller", 9, 9.5)


def test_later_words_replace_earlier_ones():
    t = read(nda(["b1", "b2"]), offer("b2", 9), ev("limit", "b2", 4, limit=9.5), offer("b2", 11, 5), sign(t=9))
    out = next(e for e in t["exits"] if e["bidder"] == "b2")
    assert (out["value_low"], out["value_high"]) == (11, None)


def test_a_limit_below_the_last_price_replaces_it():
    t = read(nda(["b1", "b2"]), offer("b2", 19), ev("leaves", "b2", 5, by="bidder", limit=18), sign(t=9))
    assert [(e["value_low"], e["value_high"]) for e in t["exits"]] == [(None, 18)]


def test_repeating_a_price_answers_a_final_call_and_silence_does_not():
    start = [nda(["b1", "b2"]), ev("round", ["b1", "b2"], 2), offer("b1", 10), offer("b2", 8, high=9),
             ev("round", ["b1", "b2"], 4, final=True, due=day(6)), offer("b1", 11, 6)]
    assert exits(read(*start, ev("offer", "b2", 6, repeats=True), sign(t=9)))["b2"] == ("seller", day(9))
    assert exits(read(*start, sign(t=9)))["b2"] == ("silent", day(6))
    assert exits(read(*start, ev("round", "b1", 7), sign(t=9)))["b2"] == ("silent", day(6))  # also when a round follows


def test_nobody_falls_silent_before_it_was_last_heard_of():
    start = [nda("b1"), ev("round", "b1", 2, due=day(5)), offer("b1", 10, 5)]
    assert exits(read(*start, nda("b2", 7), sign()))["b2"] == ("silent", day(20))
    assert exits(read(*start, nda(t=7, total=of(3, 3)), sign()))["unnamed"] == ("silent", day(20))


def test_unnamed_bidders_that_leave_later_were_still_in():
    t = read(nda(["b1"], total=of(6, 6)), ev("round", t=2), offer("b1", 10), ev("offer", t=3, total=of(4, 4), price={"low": 7, "high": 8}),
             ev("round", "b1", 5, final=True), ev("leaves", t=6, by="bidder", total=of(2, 2)), offer("b1", 11, 7), sign())
    assert [t["sales"][0][f"{way}_low"] for way in ("left", "cut", "silent")] == [2, 2, 1]


def test_new_contract_talks_bring_a_bidder_back():
    t = read(nda(["b1", "b2"]), offer("b2", 9), ev("exclusivity", "b1", 5, now="granted"), ev("negotiating", "b2", 7),
             ev("leaves", "b2", 8, by="bidder"), sign())
    assert exits(t) == {"b2": ("bidder", day(8))}


def test_rival_exclusivity_ends_it_and_a_later_report_only_explains():
    t = read(nda(["b1", "b2"]), offer("b2", 9), ev("exclusivity", "b1", 5, now="granted"),
             ev("leaves", "b2", 7, by="bidder", reason="price", limit=9), sign(t=9))
    out = [e for e in t["exits"] if e["bidder"] == "b2"]
    assert len(out) == 1 and (out[0]["ended_by"], out[0]["date_low"], out[0]["reason"], out[0]["value_high"]) == ("seller", day(5), "price", 9)


def test_bidder_that_comes_back_has_one_final_exit_and_keeps_its_contract():
    t = read(nda(["b1", "b2"]), offer("b2", 9, contract=True), ev("exclusivity", "b1", 5, now="granted"), offer("b2", 11, 7), sign(t=9))
    assert exits(t) == {"b2": ("seller", day(9))} and ("b2", 11, "") in formal(t)


# ── How real an offer is ─────────────────────────────────────────────────────


def test_three_routes_to_a_formal_offer_and_no_range():
    start = [nda(["b1", "b2"]), ev("round", ["b1", "b2"], 2)]
    assert formal(read(*start, offer("b1", 10), sign())) == []
    assert formal(read(*start, offer("b1", 10, contract=True), sign())) == [("b1", 10, "")]
    assert formal(read(*start, offer("b1", 10, high=11, contract=True), sign())) == []
    assert formal(read(*start, ev("negotiating", "b1", 3), offer("b1", 10, 4), sign())) == [("b1", 10, "")]
    assert formal(read(*start, ev("round", ["b1", "b2"], 3, final=True), offer("b1", 10, 4), sign())) == [("b1", 10, "")]


def test_repeated_price_keeps_its_standing_until_a_contract_joins_it():
    start = [nda(["b1", "b2"]), ev("round", ["b1", "b2"], 2), offer("b2", 10), ev("round", ["b1", "b2"], 4, final=True)]
    again = ev("offer", "b2", 5, repeats=True)
    assert formal(read(*start, again, sign())) == []
    assert formal(read(*start, again | {"contract": True}, sign())) == [("b2", 10, "")]


def test_open_need_survives_silence_and_ends_with_money():
    start = [nda(["b1", "b2"]), offer("b1", 10, contract=True, money="needed"), offer("b1", 11, 4)]
    assert formal(read(*start, sign())) == [("b1", 10, "money"), ("b1", 11, "money")]
    assert formal(read(*start, offer("b1", 9, 5, money="found"), sign()))[-1] == ("b1", 9, "")


def test_signing_at_the_standing_price_closes_every_need_and_adds_no_price():
    t = read(nda("b1"), offer("b1", 12, contract=True, money="needed"), sign())
    signed = t["offers"][-1]
    assert (signed["new_price"], signed["first_formal"], signed["still_needs"]) == (0, 0, "")


def test_conditions_in_other_hands_do_not_soften_a_price():
    assert formal(read(nda("b1"), offer("b1", 10, contract=True, conditions=["regulator", "seller"]), sign())) == [("b1", 10, "")]


# ── The sale ─────────────────────────────────────────────────────────────────


def test_new_sale_starts_after_the_old_one_ends_whoever_acts_first():
    t = read(ev("decision", t=0, decides="sell"), nda("b1"), offer("b1", 9), ev("decision", t=4, decides="stop"),
             ev("approach", "b2", 5, by="bidder"), nda(["b1", "b2"], 6), offer("b2", 10, 7), sign("b2", 9))
    assert [(s["sale"], s["started_by"], s["outcome"], s["entrants_low"]) for s in t["sales"]] == [
        (1, "seller", "ended without a deal", 1), (2, "bidder", "signed", 2)]


def test_first_round_counts_a_standing_offer():
    t = read(offer("b1", 9, 1), ev("round", ["b1", "b2"], 2), offer("b2", 10), sign())
    assert t["rounds"][0]["offers_low"] == 2


# ── Checks ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("events,message", [
    ([nda("b1"), ev("leaves", "b2", 2, by="bidder"), sign()], "never entered"),
    ([nda(["b1"], total=of(3, 3)), ev("leaves", t=2, by="bidder", total=of(4, 4)), sign()], "at most 2 are in"),
    ([nda("b1"), offer("b1", 10, contract=True, leaves=1), sign()], "leaves"),
    ([nda("b1"), ev("offer", "b1"), sign()], "no_price"),
    ([nda("b1"), ev("offer", "b1", repeats=True), sign()], "no earlier offer"),
    ([nda("b1", 5), offer("b1", 10, 3), sign()], "Put events in order"),
    ([nda("b1"), sign(t=400)], "after the filing"),
    ([nda("b1"), offer("b1", 10)], "does not end with a signed sale"),
    ([nda("b1", contract=True), sign()], "contract"),
])
def test_contradictions_are_named(events, message):
    assert message in errors(*events)


def test_invented_quotation_is_caught_even_beside_a_format_error():
    found = errors(nda("b1") | {"quote": "words the filing never used"}, ev("offer", "b1", price={"low": "ten"}), sign())
    assert "does not contain this quotation" in found and "'ten'" in found


def test_invented_quotation_does_not_hide_an_unknown_bidder():
    doc = ledger(nda("b1") | {"quote": "words the filing never used"}, offer("b1", 10), sign())
    doc["events"][1]["who"] = ["b9"]
    found = " ".join(e["message"] for e in check.check(doc, texts=(TEXT,)).errors)
    assert "does not contain" in found and "b9 is not in `bidders`" in found


def test_typographic_and_hidden_characters_do_not_break_a_quotation(tmp_path):
    page = tmp_path / "f.htm"
    page.write_text("<p>The Company&#8217;s <b>bo</b>ard &#8203;met&nbsp;twice.</p>")
    assert any(check.plain("The Company's board met twice.") in text for text in check.filing_texts(page))


def test_data_build_accepts_a_sale_that_nobody_lost(tmp_path):
    page = tmp_path / "f.htm"
    page.write_text(f"<p>{TEXT}</p>", encoding="utf-8")
    row = {"file": "f.htm", "sha256": store.hashlib.sha256(page.read_bytes()).hexdigest(), "date_filed": "2021-01-01"}
    (tmp_path / "demo.json").write_text(json.dumps(ledger(nda("b1"), offer("b1", 12, contract=True), sign())), encoding="utf-8")
    assert [d["deal"] for d in store.build([tmp_path / "demo.json"], tmp_path / "out", {"demo": (page, row)})["deals"]] == ["demo"]


def test_data_build_leaves_out_what_fails_a_check(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    page = tmp_path / "f.htm"
    page.write_text(f"<p>{TEXT}</p>", encoding="utf-8")
    row = {"file": "f.htm", "sha256": store.hashlib.sha256(page.read_bytes()).hexdigest(), "date_filed": "2021-01-01"}
    good = ledger(nda(["b1", "b2"]), offer("b2", 9), offer("b1", 12, 4, contract=True), sign())
    for name, doc in (("good", good), ("bad", good | {"events": good["events"][:2]}), ("lost", good)):
        (folder / f"{name}.json").write_text(json.dumps(doc | {"deal": doc["deal"] | {"slug": name}}), encoding="utf-8")
    manifest = store.build(list(folder.glob("*.json")), tmp_path / "out", {"good": (page, row), "bad": (page, row)})
    assert [d["deal"] for d in manifest["deals"]] == ["good"] and [d["deal"] for d in manifest["left_out"]] == ["bad", "lost"]
    db = sqlite3.connect(tmp_path / "out/deals.sqlite")
    assert db.execute("SELECT price_low FROM formal_prices").fetchall() == [(12,)]
    assert db.execute("SELECT value_low, value_high FROM loser_values").fetchall() == [(9, None)]
    assert (tmp_path / "out/loser_values.csv").is_file()
