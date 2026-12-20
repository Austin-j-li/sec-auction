"""Small, valid ledgers with independent expectations for the research rows."""

import datetime as dt
import io
import json
import re
import sqlite3

import duckdb
import openpyxl
import pytest

from ledger import deadlines, derive, project, spec, store, validate


def day(number):
    return (dt.date(2019, 1, 1) + dt.timedelta(days=number - 1)).isoformat()


def event(kind, party="target", t=1, r=1, *, n=None, names=(), parent=None, process=1, **values):
    row = dict(event_type=kind, party_id=party, process_id=f"p{process}",
               page="3", quote="The parties discussed an offer.", note="Illustrative communication.")
    if isinstance(r, int):
        row["round_id"] = f"r{r}"
    else:
        row["stage"] = r
    if isinstance(t, tuple):
        row["when"] = "during this period"
        if t[0]:
            row["date_from"] = day(t[0])
        if t[1]:
            row["date_to"] = day(t[1])
    elif t:
        row["date"] = day(t)
    else:
        row["when"] = "later"
    if n is not None:
        row["count"] = dict(kind="exact", n=n) if isinstance(n, int) else dict(kind=n)
        if names:
            row["count"]["named_ids"] = list(names)
    if parent:
        row["from_cohorts"] = [parent]
    if kind in spec.EXIT_EVENT_TYPES:
        row["exit_reason"] = "not_stated"
    return row | values


def opening(r=1, t=1, invited=(), trigger=None, finality=None, **values):
    trigger = trigger or ("competitive_outreach" if r == 1 else "stage_admission")
    if invited:
        values["invited_ids"] = list(invited)
    return event("round_opened", t=t, r=r, round_num=r, opening_trigger=trigger,
                 finality=finality or ("inferred_final" if trigger == "definitive_negotiation" else "not_final"),
                 **values)


def nda(party="b1", t=2, r=1, **values):
    return event("nda_signed", party, t, r, **values)


def bid(party="b1", t=3, r=1, *, price=10, conditions=None, **values):
    terms = dict.fromkeys(("due_diligence", "financing", "regulatory", "exclusivity"), "not_stated")
    terms.update(conditions or {})
    if not values.get("reaffirms_prior"):
        values.setdefault("stock", {"kind": "exact", "pct": 0})
        if "unpriced_basis" not in values:
            values.setdefault("upfront", dict(kind="point", val=price))
    return event("bid", party, t, r, conditions=terms, **values)


def request(t=3, due=5, r=1, **values):
    return event("deadline_set", t=t, r=r, due_date=day(due), **values)


def reached(t=5, outcome="enforced", r=1, **values):
    return event("deadline", t=t, r=r, deadline_outcome=outcome, **values)


def admission(party, t=4, r=2, **values):
    return event("stage_admission", party, t, r, **values)


def sign(party="b1", t=10, r=2, **values):
    return event("merger_agreement_signed", party, t, r, **values)


def ledger(*events):
    parties = sorted(set(re.findall(r'"([bc]\d+)"', json.dumps(events))))
    processes = [dict(id="p1", process_num=1)]
    if any(e["process_id"] == "p2" for e in events):
        processes.append(dict(id="p2", process_num=2, restart_basis="reported_termination"))
    return dict(
        schema_version=spec.SCHEMA_VERSION,
        deal=dict(slug="example", filing_date="2020-12-01", target_name="Example", filing_type="DEFM14A",
                  account="Several buyers discussed a sale.", agreed_consideration="Not reported.", background_pages="3"),
        processes=processes,
        parties=[dict(id=p, name=f"Buyer {p}", role="cohort" if p[0] == "c" else "bidder",
                      bidder_type="financial") for p in parties],
        events=[dict(row, id=f"e{i}") for i, row in enumerate(events, 1)], questions=[],
    )


def checked(*events):
    doc = ledger(*events)
    report = validate.validate_ledger(doc)
    assert report.ok, report.mechanical_errors
    expanded = derive.synthesize_exits(doc, "example").events
    assert derive.synthesize_exits(dict(doc, events=expanded), "example").events == expanded
    result = derive.derive_deal(doc)
    assert not result.blockers, result.blockers
    return result


def exits(result, party):
    return [row for row in result.participation
            if row["party_id"] == party and row["event_type"] in spec.EXIT_EVENT_TYPES]


def live(result):
    return [(row["live_lo"], row["live_hi"]) for row in result.bids if row["event_type"] == "bid"]


def test_providence_worcester_first_round_attrition():
    # DECISIONS.md, Competition. The two groups share the nine offers.
    result = checked(
        opening(), nda("c1", n=11), nda("c2", n=14), request(),
        reached(5, "extended_late_bid", request_id="e4"),
        bid("c3", (5, 6), n=9, from_cohorts=["c1", "c2"], request_id="e4",
            upfront=dict(kind="range", lo=17.93, hi=26.50)),
        opening(2, 6, ["c4"]), event("dropped_by_target", "c3", 6, n=2),
        admission("c4", 6, n=7, parent="c3"),
    )
    first, second = result.rounds
    assert (first["admitted_lo"], first["bids_received_count"], second["admitted_lo"]) == (25, 9, 7)
    assert [(r["count_lo"], r["exit__inferred_as_dropout"], r["exit__inferred_as_censoring"])
            for r in result.participation if r["exit_actor"]] == [
        (16, "dropout", "censored"), (2, "target_exclusion", "target_exclusion"),
    ]


def test_auction_needs_two_bidders_inside_the_process_before_signing():
    # DECISIONS.md, Competition. A stated total stands, with its named members inside.
    result = checked(
        opening(), nda(), nda("b2"), nda("c1", n=14, names=["b1", "b2"]), request(),
        bid(t=4), bid("b2", 4), reached(), opening(2, 6, ["b1"], "definitive_negotiation"), sign(),
    )
    assert result.processes[0]["auction_screen"] == "Met (process 1): 14 entered before signing"
    assert [(r["count_lo"], r["exit__inferred_as_censoring"]) for r in exits(result, "c1")] == [(12, "censored")]

    # Access or an offer puts a bidder inside without a reported NDA.
    admitted = checked(opening(), nda(), admission("c1", 3, 1, n=6), bid(t=4), sign(t=6, r=1))
    unsigned = checked(opening(), nda(), bid("b2", 3), bid(t=4), event("withdrew", "b2", 5), sign(t=6, r=1))
    assert [r.processes[0]["auction_count_lo"] for r in (admitted, unsigned)] == [7, 2]

    # A go-shop adds no rival to the contest that set the price.
    go_shop = checked(
        opening(trigger="single_bidder_launch"), nda(), bid(t=4), sign(t=6, r=1),
        opening(2, 7, trigger="go_shop"), nda("c1", 8, 2, n=3), event("withdrew", "c1", 9, 2, n=3),
    )
    process, = go_shop.processes
    assert (process["auction_screen"], process["estimation_sample"]) == (
        "Not met (process 1): 1 entered before signing, 3 after", 0)

    # A second party that offered only for a part, with no reported departure, leaves the answer open.
    terms = dict.fromkeys(("due_diligence", "financing", "regulatory", "exclusivity"), "not_stated")
    part = event("other_scope_bid", "b2", 4, conditions=terms, stock=dict(kind="not_stated"),
                 other_scope=dict(scope="One division", consideration="Cash"))
    process, = checked(opening(), nda(), nda("b2"), part, bid(t=4), event("process_terminated", t=6)).processes
    assert (process["auction_screen"], process["estimation_sample"]) == ("Undetermined (process 1): 1-2 entered", 0)


def test_exit_needs_entry_but_a_whole_company_offer_without_a_price_is_entry():
    start = [opening(), nda(), bid(), event("bidder_interest", "b2", 4)]
    departure = event("withdrew", "b2", 6)
    doc = ledger(*start, departure, sign(r=1))
    invalid = derive.derive_deal(doc)
    assert [f["code"] for f in invalid.blockers] == ["block.exit_no_entry"]
    error, = validate.validate_ledger(doc).to_mechanical_errors_dict()["errors"]
    assert (error["code"], error["event_id"], error["path"]) == ("block.exit_no_entry", "e5", "events[4]")
    result = checked(*start, bid("b2", 5, unpriced_basis="undisclosed"), departure, sign(r=1))
    assert result.processes[0]["auction_count_lo"] == result.rounds[0]["bidders_bid_lo"] == 2
    only, = exits(result, "b2")
    assert only["exit__inferred_as_censoring"] == "dropout"


def test_repair_reports_an_unsupported_exit_alongside_an_independent_error():
    doc = ledger(opening(), nda(), bid(), event("contact", "c1", 4, n=12),
                 event("withdrew", "c1", 5, n=2),
                 event("other_material_event", "b1", 7, material_kind="process_request", has_agreement_markup=True),
                 sign(r=1))
    errors = validate.validate_ledger(doc).mechanical_errors
    assert {(e.code, e.event_id) for e in errors} == {
        ("event.payload_forbidden_for_type", "e6"), ("block.exit_no_entry", "e5"),
    }
    # An unknown process prevents a meaningful count. Preserve the original error.
    doc["events"][4]["process_id"] = "p9"
    errors = validate.validate_ledger(doc).mechanical_errors
    assert any(e.code == "fk.process_id" for e in errors)
    assert not any(e.code.startswith("block.") for e in errors)


def test_repair_keeps_supported_members_and_flags_only_the_repeated_departure():
    start = [opening(), nda("c1", n=2, names=["b1", "b2"]), bid(), event("withdrew", "b2", 4)]
    checked(*start, sign(r=1))
    doc = ledger(*start, event("withdrew", "b2", 5), sign(r=1))
    error, = validate.validate_ledger(doc).mechanical_errors
    assert (error.code, error.event_id, error.path) == ("block.duplicate_exit", "e5", "events[4]")
    checked(*start, event("re_entered", "b2", 5), event("withdrew", "b2", 7), sign(r=1))


@pytest.mark.parametrize("lockout", [False, True])
def test_missing_group_size_is_a_repair_error_before_counting_exits(lockout):
    cutoff = [event("exclusivity_changed", "b1", 4, exclusivity_action="granted")] if lockout else []
    doc = ledger(opening(), nda(), nda("c1", n=3), bid(), *cutoff,
                 event("withdrew", "c1", 5), sign(t=6, r=1))
    error, = validate.validate_ledger(doc).mechanical_errors
    assert (error.code, error.event_id) == ("count.required", doc["events"][-2]["id"])


@pytest.mark.parametrize("cut", [
    None, opening(2, 4, ["b1"], excluded_ids=["c1"]),
    event("exclusivity_changed", "b1", 4, exclusivity_action="granted"),
])
@pytest.mark.parametrize("size", [1, 2])
def test_repair_links_a_named_members_missing_entry_to_the_reported_group_exit(cut, size):
    r = 2 if cut and cut["round_id"] == "r2" else 1
    doc = ledger(opening(), nda(), nda("c1", n=2), bid(), *([cut] if cut else []),
                 event("withdrew", "c1", 5, r, n=size, names=["b2"]), sign(t=6, r=r))
    parties = {p["id"]: p for p in doc["parties"]}
    parties["c1"]["bidder_type"] = "financial"
    parties["b2"]["bidder_type"] = "strategic"
    error, = validate.validate_ledger(doc).mechanical_errors
    assert (error.code, error.event_id, error.path) == (
        "block.exit_no_entry", doc["events"][-2]["id"], f"events[{len(doc['events']) - 2}]")
    assert [f["code"] for f in derive.derive_deal(doc).blockers] == ["block.exit_no_entry"]
    parties["b2"]["bidder_type"] = "financial"
    assert validate.validate_ledger(doc).ok
    result = derive.derive_deal(doc)
    assert not result.blockers
    assert sum(x["count_lo"] for p in ("c1", "b2") for x in exits(result, p)) == 2


@pytest.mark.parametrize("cut,departure,fields", [
    (event("exclusivity_changed", "b1", 4, exclusivity_action="granted"), "withdrew", {}),
    (event("exclusivity_changed", "b1", 4, exclusivity_action="granted"), "withdrew", dict(inferred=True)),
    (event("exclusivity_changed", "b1", 4, exclusivity_action="granted"), "dropped_by_target",
     dict(inferred=True, inferred_basis="rival_exclusivity", exit_reason="terms_or_process")),
    (opening(2, 4, ["b1"]), "withdrew", dict(inferred=True)),
    (opening(2, 4, ["b1"], excluded_ids=["c1"]), "dropped_by_target",
     dict(inferred=True, inferred_basis="not_invited", exit_reason="terms_or_process")),
])
def test_repair_attributes_excess_departures_to_the_report_not_the_earlier_cutoff(cut, departure, fields):
    r = 2 if cut["round_id"] == "r2" else 1
    doc = ledger(opening(), nda(), nda("c1", n=2), bid(), cut,
                 event(departure, "c1", 5, r, n=5, **fields), sign(t=6, r=r))
    errors = validate.validate_ledger(doc).to_mechanical_errors_dict()["errors"]
    assert {e["code"] for e in errors} == {"block.cohort_overcount", "block.participation_underflow"}
    assert {e["code"] for e in errors} == {f["code"] for f in derive.derive_deal(doc).blockers}
    assert {(e["event_id"], e["path"]) for e in errors} == {("e6", "events[5]")}
    assert "auto_" not in json.dumps(errors)
    doc["events"][5]["count"]["n"] = 2
    assert validate.validate_ledger(doc).ok
    result = derive.derive_deal(doc)
    assert not result.blockers
    only, = exits(result, "c1")
    assert (only["count_lo"], only["sort_date"]) == (2, day(4))


@pytest.mark.parametrize("kind", ["contact", "bidder_interest"])
def test_one_repair_report_identifies_all_bad_cohort_and_partial_only_links(kind):
    doc = ledger(
        opening(), event("contact", "c1", n=12), nda("c2", n=9, parent="c1", names=["b1", "b2"]),
        bid(), event(kind, "c3", 4, n=3, parent="c1"), event("dropped_by_target", "b2", 5),
        opening(2, 5, ["b1"], excluded_ids=["b2"]), sign(),
    )
    next(p for p in doc["parties"] if p["id"] == "b2")["scope_only_partial"] = True
    report = validate.validate_ledger(doc).to_mechanical_errors_dict()
    assert {(e["code"], e["path"]) for e in report["errors"]} == {
        ("count.aggregate_cohort_link_role", "events[2].from_cohorts"),
        ("count.aggregate_cohort_link_role", "events[4].from_cohorts"),
        ("fk.party_id", "events[2].count.named_ids[1]"),
        ("domain.scope_only_partial", "events[5].party_id"),
        ("fk.party_id", "events[6].excluded_ids[0]"),
    }


def test_member_switching_to_a_division_leaves_the_whole_company_contest_once():
    terms = dict.fromkeys(("due_diligence", "financing", "regulatory", "exclusivity"), "not_stated")
    result = checked(
        opening(), nda("c1", n=3, names=["b1", "b2"]), bid(parent="c1"),
        event("other_scope_bid", "b2", 4, conditions=terms, stock=dict(kind="not_stated"),
              other_scope=dict(scope="One division", consideration="Cash")),
        event("withdrew", "b2", 4, parent="c1", scope_pivot_partial=True), sign(r=1),
    )
    assert result.processes[0]["auction_count_lo"] == 3
    assert result.rounds[0]["bidders_bid_lo"] == 1
    assert [(r["party_id"], r["count_lo"], r["exit__inferred_as_censoring"])
            for r in result.participation if r["exit_actor"]] == [("b2", 1, "dropout"), ("c1", 1, "censored")]


def test_synacor_possible_percentage_increase_adds_no_quoted_price():
    result = checked(
        opening(), nda(), bid(upfront=dict(kind="range", lo=1.35, hi=1.41)),
        bid(t=8, unpriced_basis="imprecise_words", conditions=dict(due_diligence="incomplete"),
            stock=dict(kind="not_stated"), quote="It would consider increasing its price by 10% to 25%."),
    )
    assert [(b["price_low"], b["price_high"], b["T1"], b["price_obs_terms__T1"]) for b in result.bids] == [
        (1.35, 1.41, "Informal", 1), (None, None, "Informal", 0),
    ]
    assert result.rounds[0]["bids_received_count"] == 1


def test_synacor_final_increase_is_formal_before_signing_and_counted_once():
    offers = [
        opening(), nda(), bid(price=2), opening(2, 4, ["b1"], "definitive_negotiation"),
        bid(t=5, r=2, reaffirms_prior=True, has_agreement_markup=True),
        bid(t=6, r=2, price=2.20,
            note="Higher termination fee, signing today and announcement before markets open tomorrow."),
    ]
    for result in (checked(*offers), checked(*offers, sign(t=6))):
        final, = [b for b in result.bids if b["price_point"] == 2.20]
        assert (final["h3_walkaway"], final["T1"], final["price_obs_terms__T1"]) == (0, "Formal", 1)


def test_open_signer_count_keeps_a_proven_unnamed_remainder():
    result = checked(
        opening(), nda(), nda("b2"),
        nda("c1", count=dict(kind="at_least", n=3, named_ids=["b1", "b2"])),
        bid(), bid("b2"), opening(2, 4, ["b1"], "definitive_negotiation"), sign(),
    )
    remaining, = exits(result, "c1")
    assert (remaining["count_lo"], remaining["count_hi"]) == (1, None)


def test_deal_signer_count_uses_the_signed_process_and_preserves_earlier_attempts():
    result = checked(
        nda("b1", 1, "pre"), event("withdrew", "b1", 2, "pre"),
        event("process_terminated", t=3, r="pre"), event("process_restarted", t=120, r="pre", process=2),
        opening(1, 121, process=2), nda("b2", 122, process=2), nda("b3", 122, process=2),
        nda("c1", 122, count=dict(kind="at_least", n=2, named_ids=["b2", "b3"]), process=2),
        bid("b2", 123, process=2), sign("b2", 124, 1, process=2),
    )
    assert [(p["auction_count_lo"], p["auction_count_hi"]) for p in result.processes] == [(1, 1), (2, None)]
    for field in ("auction_count_lo", "auction_count_hi", "auction_met", "auction_status"):
        assert result.deal[field] == result.processes[-1][field]


def test_stec_return_needs_a_fresh_invitation_and_markup_confirms_the_price_once():
    result = checked(
        opening(), nda(), bid(price=9.15, has_agreement_markup=True),
        opening(2, 4, ["b1"], "first_final_request", "announced_final"),
        event("withdrew", "b1", 5, 2), event("re_entered", "b1", 6, 2),
        bid(t=6, r=2, uninvited=True, upfront=dict(kind="range", lo=6.60, hi=7.10)),
        admission("b1", 7, 2), bid(t=8, r=2, price=6.85, conditions=dict(due_diligence="incomplete")),
        event("other_material_event", "b1", 9, 2, material_kind="preferred_bidder"),
        bid(t=10, r=2, reaffirms_prior=True, has_agreement_markup=True), sign(t=11),
    )
    assert [(b["price_point"], b["T1"], b["price_obs_terms__T1"]) for b in result.bids] == [
        (9.15, "Formal", 1), (None, "Informal", 1), (6.85, "Formal", 1), (6.85, "Formal", 0), (6.85, "Formal", 0),
    ]
    # Only the conservative reading waits for signing while diligence is open.
    assert [(b["event_type"], b["T1u"], b["price_obs_terms__T1u"]) for b in result.bids[-3:]] == [
        ("bid", "Informal", 1), ("bid", "Informal", 0), ("merger_agreement_signed", "Formal", 1),
    ]


def test_penford_selection_preserves_reported_withdrawal_and_one_formal_upgrade():
    # Only the chosen buyer negotiates. Party D withdraws after the revised draft.
    result = checked(
        opening(), nda(), nda("b2"), bid(price=19), opening(2, 4, ["b1"], "definitive_negotiation"),
        bid(t=5, r=2, reaffirms_prior=True, has_agreement_markup=True), event("withdrew", "b2", 5),
        bid(t=6, r=2, reaffirms_prior=True), sign(),
    )
    departure, = exits(result, "b2")
    assert (departure["event_id"], departure["exit__inferred_as_dropout"],
            departure["exit__inferred_as_censoring"]) == ("e7", "dropout", "dropout")
    assert [(b["live_lo"], b["price_point"], b["T1"], b["price_obs_terms__T1"]) for b in result.bids] == [
        (2, 19, "Informal", 1), (2, 19, "Formal", 1), (1, 19, "Formal", 0),
    ]


def test_penford_letter_for_board_review_keeps_party_a_active_outside_negotiations():
    result = checked(
        opening(), nda(), nda("b2"), bid(price=19), opening(2, 4, ["b1"], "definitive_negotiation"),
        bid("b2", 5, 2, uninvited=True, upfront=dict(kind="upper_bound", hi=18)),
        event("other_material_event", "b2", 5, 2, material_kind="target_requirement"),
        bid(t=6, r=2, reaffirms_prior=True, has_agreement_markup=True),
        bid("b2", 7, 2, upfront=dict(kind="range", lo=16, hi=18)), bid("b2", 8, 2, price=16),
        sign(t=8),
    )
    final = result.rounds[-1]
    assert (final["admitted_lo"], final["admitted_hi"], final["bids_received_count"]) == (1, 1, 2)
    assert [(b["T1"], b["price_obs_terms__T1"]) for b in result.bids if b["party_id"] == "b2"] == [
        ("Informal", 1), ("Informal", 1), ("Informal", 1),
    ]
    departure, = exits(result, "b2")
    assert (departure["event_type"], departure["date_from"]) == ("not_selected_at_signing", day(8))


@pytest.mark.parametrize("trigger,omitted,cutoff", [
    ("stage_admission", False, 4),
    ("definitive_negotiation", False, 10),
    ("definitive_negotiation", True, 10),
])
def test_penford_silence_is_distinct_from_a_cut_or_later_withdrawal(trigger, omitted, cutoff):
    inference = event("dropped_by_target", "b2", 4, inferred=True, inferred_basis="not_invited",
                      exit_reason="terms_or_process")
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), nda("b4"), nda("b5"), bid(), bid("b2"),
        opening(2, 4, ["b1"], trigger, excluded_ids=["b3"]),
        *([inference] if omitted else []), event("withdrew", "b5", 7), sign(),
    )
    silent, = exits(result, "b4")
    assert (silent["event_type"], silent["inferred"], silent["exit_reason"], silent["date_from"]) == (
        "did_not_submit", "Y", "Not stated", day(cutoff),
    )
    assert (silent["exit__inferred_as_dropout"], silent["exit__inferred_as_censoring"]) == ("dropout", "censored")
    assert {(r["party_id"], r["date_from"]) for r in result.participation if r["exit_actor"] == "target"} == {
        ("b2", day(cutoff)), ("b3", day(4)),
    }
    reported, = exits(result, "b5")
    assert (reported["event_type"], reported["date_from"], reported["exit__inferred_as_censoring"]) == (
        "withdrew", day(7), "dropout",
    )
    assert not any(f["code"] == "exit.target_without_bid" for f in result.audit_flags)


def test_silent_signer_at_signing_has_no_invented_deadline():
    result = checked(opening(), nda(), nda("b2"), bid(), sign(r=1))
    silent, = exits(result, "b2")
    assert (silent["event_type"], silent["inferred_basis"], silent["source_event_id"]) == (
        "did_not_submit", "no_current_bid", "e5",
    )
    assert [d["deadline_class"] for d in result.deadlines] == ["no_deadline"]


@pytest.mark.parametrize("party,n", [("b2", None), ("c1", 3)])
def test_inferred_withdrawal_after_a_shortlist_cannot_turn_silence_into_a_seller_cut(party, n):
    start = [opening(), nda(), nda(party, n=n), bid(), opening(2, 4, ["b1"])]
    inferred = event("withdrew", party, (2, 6), 2, n=n, inferred=True)
    for result in (checked(*start, sign()), checked(*start, inferred, sign())):
        silent, = exits(result, party)
        assert (silent["event_type"], silent["exit_actor"], silent["date_from"], silent["count_lo"]) == (
            "did_not_submit", "bidder", day(4), n or 1,
        )
        assert silent["exit__inferred_as_censoring"] == "censored"
        assert not any(f["code"] == "exit.target_without_bid" for f in result.audit_flags)


@pytest.mark.parametrize("names", [[], ["b2"]])
def test_an_inferred_group_cut_adds_no_evidence_against_a_silent_signer(names):
    result = checked(
        opening(), nda(), nda("c1", n=2), bid(), opening(2, 4, ["b1"]),
        event("dropped_by_target", "c1", 5, 2, n=2, names=names, inferred=True,
              inferred_basis="not_invited", exit_reason="terms_or_process"), sign(),
    )
    rows = [r for pid in ("c1", *names) for r in exits(result, pid)]
    assert sum(r["count_lo"] for r in rows) == 2
    assert {(r["event_type"], r["date_from"], r["exit_reason"]) for r in rows} == {
        ("did_not_submit", day(4), "Not stated"),
    }


@pytest.mark.parametrize("cutoff", [
    opening(2, 9, ["b1"]),
    event("exclusivity_changed", "b1", 9, exclusivity_action="granted"),
    sign(t=9, r=1),
])
@pytest.mark.parametrize("extended", [False, True])
def test_inferred_exit_actor_depends_on_answering_the_latest_request_to_that_bidder(cutoff, extended):
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), request(), bid(t=4), bid("b2", 4), bid("b3", 4), reached(),
        request(6, 7, recipient_party_ids=["b1", "b2"]), bid(t=7, request_id="e10", price=11),
        *([reached(7, "extended", request_id="e10")] if extended else []),
        request(8, 10, recipient_party_ids=[]), cutoff,
    )
    silent, = exits(result, "b2")
    assert (silent["event_type"], silent["inferred_basis"], silent["exit_actor"], silent["exit_reason"]) == (
        "did_not_submit", "no_current_bid", "bidder", "Not stated",
    )
    assert (silent["date_from"], silent["exit__inferred_as_dropout"], silent["exit__inferred_as_censoring"]) == (
        day(9), "dropout", "censored",
    )
    passed_over, = exits(result, "b3")
    assert (passed_over["exit_actor"], passed_over["date_from"]) == ("target", day(9))


@pytest.mark.parametrize("cutoff", [
    event("exclusivity_changed", "b1", 5, 2, exclusivity_action="granted"),
    sign("b1", 5, 2), opening(3, 5, ["b1"]),
])
@pytest.mark.parametrize("notice", [
    request(4, 25, r=2), event("deadline_set", t=4, r=2, due_date_text="late February"),
])
def test_ending_a_contest_before_offers_are_due_is_a_seller_cut(cutoff, notice):
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"),
        opening(2, 4, ["b1", "b2"], "first_final_request", "announced_final"),
        notice, bid(t=5, r=2), cutoff,
    )
    cut, = exits(result, "b2")
    assert (cut["exit_actor"], cut["exit__inferred_as_dropout"], cut["date_from"]) == (
        "target", "target_exclusion", day(5),
    )


@pytest.mark.parametrize("rival,n,exit_count", [
    ("b2", None, None), ("c1", 2, 2), ("c1", 3, 1), ("c1", 2, "cohort_remainder"),
])
@pytest.mark.parametrize("recorded_deadline", [False, True])
@pytest.mark.parametrize("cutoff", ["signing", "next_round"])
def test_inferred_seller_cut_cannot_erase_an_unanswered_final_request(rival, n, exit_count, recorded_deadline, cutoff):
    guess = dict(inferred=True, exit_reason="terms_or_process", n=exit_count)
    if cutoff == "signing":
        close = [event("not_selected_at_signing", rival, 10, 2, inferred_basis="open_at_signing", **guess), sign()]
    else:
        close = [opening(3, 10, ["b1"]), event("dropped_by_target", rival, 10, 2, inferred_basis="not_invited", **guess),
                 sign(t=11, r=3)]
    result = checked(
        opening(), nda(), nda(rival, n=n), bid(), bid(rival, n=n),
        opening(2, 4, ["b1", rival], "first_final_request", "announced_final"),
        *([event("deadline_set", t=4, r=2, due_date_text="early January")] if recorded_deadline else []),
        bid(t=5, r=2), *([reached(6, r=2)] if recorded_deadline else []), *close,
    )
    silent, = exits(result, rival)
    assert (silent["event_type"], silent["exit_actor"], silent["exit_reason"]) == (
        "did_not_submit", "bidder", "Not stated",
    )
    assert (silent["count_lo"], silent["count_hi"]) == (n or 1, n or 1)
    assert (silent["exit__inferred_as_dropout"], silent["exit__inferred_as_censoring"]) == ("dropout", "censored")
    basis = "cohort_non_submitter" if n else "missed_deadline"
    assert (silent["inferred_basis"], silent["date_from"]) == (
        (basis, day(6)) if recorded_deadline else ("no_current_bid", day(10))
    )


@pytest.mark.parametrize("after_signing", [True, False])
def test_disregarding_an_exit_inference_cannot_hide_excess_departures(after_signing):
    overcount = event("not_selected_at_signing", "c1", 10, 2, n=5, inferred=True,
                      inferred_basis="open_at_signing", exit_reason="terms_or_process")
    doc = ledger(
        opening(), nda(), nda("c1", n=3), bid(), bid("c1", n=3),
        opening(2, 4, ["b1", "c1"], "first_final_request", "announced_final"),
        request(4, 6, 2), bid(t=5, r=2), reached(6, r=2),
        *([sign(), overcount] if after_signing else [overcount, sign()]),
    )
    # A submitted excess departure must be visible in the one repair pass as well as at export.
    errors = validate.validate_ledger(doc).mechanical_errors
    assert {e.event_id for e in errors} == {"e11" if after_signing else "e10"}
    assert {"block.cohort_overcount", "block.duplicate_exit"} & {e.code for e in errors}
    assert {e.code for e in errors} <= {r["code"] for r in derive.derive_deal(doc).blockers}


def test_reported_departure_and_actual_response_outrank_an_inferred_signing_cut():
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), bid(), bid("b2"), bid("b3"),
        opening(2, 4, ["b1", "b2", "b3"], "first_final_request", "announced_final"),
        request(4, 6, 2), bid(t=5, r=2), bid("b2", 5, 2), reached(6, r=2),
        event("withdrew", "b3", 8, 2), sign(),
        *(event("not_selected_at_signing", p, 10, 2, inferred=True, inferred_basis="open_at_signing",
                exit_reason="terms_or_process") for p in ("b2", "b3")),
    )
    cut, = exits(result, "b2")
    left, = exits(result, "b3")
    assert (cut["exit_actor"], cut["date_from"]) == ("target", day(10))
    assert (left["event_type"], left["date_from"], left["exit__inferred_as_censoring"]) == (
        "withdrew", day(8), "dropout",
    )


@pytest.mark.parametrize("later_request", [False, True])
def test_non_submission_in_a_final_round_without_a_stated_deadline(later_request):
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), request(), bid(t=4), bid("b2", 4), bid("b3", 4), reached(),
        opening(2, 6, ["b1", "b2", "b3"], "stage_admission", "announced_final"),
        *([request(7, 9, 2, recipient_party_ids=["b1", "b3"])] if later_request else []),
        bid(t=8, r=2), bid("b3", 8, 2), *([reached(9, r=2)] if later_request else []), sign(),
    )
    assert [(r["party_id"], r["exit_actor"]) for r in result.participation if r["exit_actor"]] == [
        ("b2", "bidder"), ("b3", "target"),
    ]
    if not later_request:
        assert result.rounds[-1]["due_dates"] == "none stated"


def test_silent_non_bidders_include_diligence_admissions_and_returning_bidders():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"), event("withdrew", "b2", 4),
        opening(2, 5, ["b1", "b2", "c1"]), event("re_entered", "b2", 5, 2),
        admission("c1", 6, n=3), bid(t=7, r=2), sign(),
    )
    assert {(r["party_id"], r["count_lo"]) for r in result.participation
            if r["event_type"] == "did_not_submit"} == {("b2", 1), ("c1", 3)}
    assert not any(f["code"] == "exit.target_without_bid" for f in result.audit_flags)


def test_respondents_retain_their_answers_across_a_rename_or_merger():
    renamed = checked(
        opening(), nda(), nda("b2"), request(), bid(t=4), bid("b2", 4), reached(5, "passed_without_action"),
        event("bidding_group_changed", "b3", 6, group_change=dict(
            action="rename", from_party_ids=["b2"], to_party_ids=["b3"])),
        bid("b3", 7, price=11), sign(r=1),
    )
    assert exits(renamed, "b3")[0]["exit_actor"] == "target"
    assert renamed.rounds[0]["bids_received_count"] == 2
    merged = checked(
        opening(), nda(), nda("b2"), nda("b3"), request(3, 8), bid(t=4), bid("b2", 4), bid("b3", 5),
        event("bidding_group_changed", "b4", 6, group_change=dict(
            action="merge", from_party_ids=["b2", "b3"], to_party_ids=["b4"])),
        bid("b4", 7, price=11), reached(8), sign(r=1),
    )
    assert merged.rounds[0]["bids_received_count"] == 3
    cut, = exits(merged, "b4")
    assert (cut["date_from"], cut["exit_actor"]) == (day(10), "target")


def test_reported_non_submission_and_silence_have_distinct_censoring():
    # Knology C spoke. Esterline I did not. Both had earlier offers.
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), bid(), bid("b2"), bid("b3"),
        opening(2, 4, ["b1", "b2", "b3"], "first_final_request", "announced_final"),
        request(4, 6, 2), bid(t=6, r=2),
        event("did_not_submit", "b2", 6, 2, quote="It could not submit for at least two weeks."),
        reached(6, r=2), sign(),
    )
    spoke, = exits(result, "b2")
    silent, = exits(result, "b3")
    assert [r["exit__inferred_as_dropout"] for r in (spoke, silent)] == ["dropout", "dropout"]
    assert [r["exit__inferred_as_censoring"] for r in (spoke, silent)] == ["dropout", "censored"]
    assert result.rounds[1]["bidders_bid_lo"] == 1


def test_hypothetical_valuation_before_non_submission_is_not_a_final_offer():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2", upfront=dict(kind="range", lo=9, hi=11)),
        opening(2, 4, ["b1", "b2"], "first_final_request", "announced_final"),
        request(4, 6, 2),
        event("other_material_event", "b2", 5, 2, material_kind="valuation_remark",
              quote="If it made an offer, it would likely fall within the original range."),
        bid(t=6, r=2), event("did_not_submit", "b2", 6, 2), reached(6, r=2), sign(),
    )
    assert [r["T1"] for r in result.bids if r["party_id"] == "b2"] == ["Informal"]
    assert result.rounds[1]["bidders_bid_lo"] == result.rounds[1]["bidders_bid_hi"] == 1
    departure, = exits(result, "b2")
    assert (departure["exit_actor"], departure["exit_source"]) == ("bidder", "ai_reported")


def test_explicit_cut_and_reported_actor_prevail_over_a_missing_response():
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), request(), bid(t=4), reached(5, "extended"),
        opening(2, 6, ["b1"], excluded_ids=["b2"]), event("dropped_by_target", "b3", 7), sign(),
    )
    assert [(row["party_id"], row["exit_actor"], row["exit_source"]) for row in result.participation
            if row["exit_actor"]] == [("b2", "target", "layer3_auto"), ("b3", "target", "ai_reported")]


def test_extending_an_older_request_does_not_replace_the_latest_request_for_exit_attribution():
    result = checked(
        opening(), nda(), nda("b2"), nda("b3"), request(3, 8), bid("b2", 4, request_id="e5"),
        request(5, 9), event("deadline_revised", t=6, request_id="e5", prior_due_date=day(8), due_date=day(11)),
        bid("b3", 7, request_id="e7"), bid(t=7, request_id="e7"), sign(r=1),
    )
    assert [(row["party_id"], row["exit_actor"]) for row in result.participation
            if row["exit_actor"]] == [("b2", "bidder"), ("b3", "target")]


@pytest.mark.parametrize("close", [False, True])
def test_a_renamed_bidder_keeps_its_answer_to_the_latest_request(close):
    result = checked(
        opening(), nda(), nda("b2"), request(), bid("b2", 4),
        event("bidding_group_changed", "b3", 4,
              group_change=dict(action="rename", from_party_ids=["b2"], to_party_ids=["b3"])),
        bid(t=4), *([reached()] if close else []), sign(r=1),
    )
    passed_over, = exits(result, "b3")
    assert (passed_over["exit_actor"], passed_over["date_from"]) == ("target", day(10))


def test_definitive_negotiation_alone_leaves_unselected_bidders_live_until_a_real_cutoff():
    start = [
        opening(), nda(), nda("b2"), nda("b3"), bid(), bid("b2"),
        opening(2, 4, ["b1"], "definitive_negotiation"), bid(t=5, r=2),
    ]
    assert not any(row["exit_actor"] for row in checked(*start).participation)
    for cutoff in (sign(), event("exclusivity_changed", "b1", 10, 2, exclusivity_action="granted"),
                   opening(3, 10, ["b1"])):
        result = checked(*start, cutoff)
        assert (result.rounds[1]["admitted_lo"], result.bids[2]["live_lo"]) == (1, 3)
        assert [(row["party_id"], row["date_from"]) for row in result.participation if row["exit_actor"]] == [
            ("b2", day(10)), ("b3", day(10)),
        ]


def test_datalink_earlier_offer_and_non_submitters_are_counted_once_with_or_without_a_residual_row():
    start = [
        bid("b1", 1, "pre", price=10.30), opening(t=2), nda("c1", n=10, names=["b1"]), nda("c2", n=13),
        request(due=5, recipient_party_ids=[]), request(due=6, recipient_party_ids=[]),
        bid("c3", 4, n=9, from_cohorts=["c1", "c2"]), reached(5, request_id="e5"), reached(6, request_id="e6"),
    ]
    next_round = [opening(2, 7, ["c4"]), admission("c4", 7, n=5, parent="c3")]
    residual = event("withdrew", "c5", 6, n=13, from_cohorts=["c1", "c2"], inferred=True)
    for result in (checked(*start, *next_round), checked(*start, residual, *next_round)):
        assert not any(f["code"] == "exit.target_without_bid" for f in result.audit_flags)
        assert (result.rounds[0]["bids_received_count"], result.rounds[1]["admitted_lo"]) == (10, 5)
        assert sum(r["count_lo"] for r in result.participation if r["exit_actor"] == "target") == 5
        silent, = [r for r in result.participation if r["exit_actor"] == "bidder"]
        assert (silent["count_lo"], silent["exit__inferred_as_dropout"],
                silent["exit__inferred_as_censoring"]) == (13, "dropout", "censored")


def test_bidder_right_to_withdraw_dropped_at_the_standing_price_is_one_upgrade():
    result = checked(
        opening(), nda(), opening(2, 3, ["b1"], "first_final_request", "announced_final"),
        bid(t=4, r=2, price=11.75, has_agreement_markup=True,
            conditions=dict(due_diligence="incomplete", financing="not_needed", reprice_or_walkaway=True)),
        bid(t=(4, 5), r=2, reaffirms_prior=True, same_offer_as="e4",
            conditions=dict(due_diligence="incomplete", financing="committed")),
        bid(t=5, r=2, price=12),
    )
    assert [(b["price_point"], b["T0"], b["T1"], b["price_obs_terms__T0"], b["formal_upgrade__T1"])
            for b in result.bids] == [
        (11.75, "Formal", "Informal", 1, 0),
        (11.75, "Formal", "Formal", 0, 1),
        (12, "Formal", "Formal", 1, 0),
    ]
    assert [b["price_obs_terms__T1"] for b in result.bids] == [1, 1, 1]
    assert result.rounds[-1]["bids_received_count"] == 1


def test_signing_makes_the_executed_price_formal_once_dated_at_signing():
    # DECISIONS.md, Commitment. The signer still had financing to arrange when it last offered.
    offer = bid(t=4, price=9.5, has_agreement_markup=True, conditions=dict(financing="contingent"))
    result = checked(opening(), nda(), offer, sign(t=6, r=1))
    assert [(b["event_type"], b["sort_date"], b["price_point"], b["T1"], b["price_obs_terms__T1"], b["live_lo"])
            for b in result.bids] == [
        ("bid", day(4), 9.5, "Informal", 1, 1), ("merger_agreement_signed", day(6), 9.5, "Formal", 1, 1),
    ]
    assert (result.processes[0]["whole_bid_count"], result.rounds[0]["bids_received_count"]) == (1, 1)
    # Two standing alternatives leave the executed one unknown.
    choice = checked(opening(), nda(), offer, bid(t=4, price=9, alternative_to="e3"), sign(t=6, r=1))
    assert [b["event_type"] for b in choice.bids] == ["bid", "bid"]
    # The agreement's own price governs when the last recorded offer differs.
    doc = ledger(opening(), nda(), offer, sign(t=6, r=1))
    doc["deal"]["agreed_upfront_price"] = 10
    assert [(b["event_type"], b["price_point"], b["T1"], b["price_obs_new__T1"], b["same_offer_as"])
            for b in derive.derive_deal(doc).bids] == [
        ("bid", 9.5, "Informal", 1, ""), ("merger_agreement_signed", 10, "Formal", 1, ""),
    ]


def test_workbook_shows_each_readings_first_formal_observation_including_signing():
    result = checked(
        opening(), nda(), bid(has_agreement_markup=True, conditions=dict(financing="contingent")),
        bid(t=4, reaffirms_prior=True), sign(t=5, r=1),
    )
    book = openpyxl.load_workbook(io.BytesIO(project.project_xlsx_bytes(result)), read_only=True)
    rows = book["Deal ledger"].values
    headers = next(rows)
    fields = ("T1", "T1 price observation", "T1_alone", "T1_alone price observation")
    assert [tuple(row[headers.index(field)] for field in fields) for row in rows][-2:] == [
        ("Informal", 0, "Formal", 1), ("Formal", 1, "Formal", 0),
    ]
    book.close()


def test_previous_spell_does_not_explain_a_cut_at_signing():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"), event("withdrew", "b2", 4),
        event("re_entered", "b2", 5), admission("b2", 6, 1),
        event("not_selected_at_signing", "b2", 10, inferred=True, inferred_basis="open_at_signing",
              exit_reason="terms_or_process"), sign(r=1),
    )
    assert [f["party_id"] for f in result.audit_flags if f["code"] == "exit.target_without_bid"] == ["b2"]


@pytest.mark.parametrize("subset,repeat", [("c1", False), ("c2", True), ("c2", False)])
def test_admission_then_departure_never_creates_additional_members(subset, repeat):
    for total in range(2, 11):
        for advanced in range(1, total):
            result = checked(
                opening(), nda(), nda("c1", n=total), opening(2, 3, ["b1"]),
                admission(subset, 3, n=advanced, parent="c1" if subset == "c2" else None),
                event("withdrew", subset, 5, 2, n=advanced, parent="c1" if repeat else None),
                bid(t=6, r=2), sign(),
            )
            assert live(result) == [(1, 1)], (total, advanced)
            assert not any(row["inferred_basis"] == "open_at_signing" for row in result.participation)


def test_disjoint_departures_and_admissions_require_separate_places():
    result = checked(
        opening(), nda(), nda("c1", n=5), opening(2, 3, ["b1"]),
        admission("c2", 3, n=2, parent="c1"), bid(t=4, r=2),
        event("withdrew", "c3", 5, 1, n=2, parent="c1"), bid(t=6, r=2), sign(),
    )
    assert live(result) == [(5, 5), (3, 3)]


def test_reported_exit_survives_omission_and_multiple_openings():
    result = checked(
        opening(), nda(), nda("c1", n=5), nda("b2", outside_cohorts=True),
        opening(2, 3, ["b1"]), opening(3, 5, ["b1"]), bid(t=6, r=3),
        event("withdrew", "c1", 7, 1, n=2), event("withdrew", "b2", 7, 1),
        bid(t=8, r=3), sign(r=3),
    )
    assert live(result) == [(4, 4), (1, 1)]
    assert [e["event_id"] for e in exits(result, "b2")] == ["e9"]


@pytest.mark.parametrize("kind", ["withdrew", "did_not_submit", "dropped_by_target"])
@pytest.mark.parametrize("gap", [0, 1])
def test_reported_departure_after_rival_grant_closes_once_at_grant(kind, gap):
    result = checked(
        opening(), nda(), nda("b2"), opening(2, 4, ["b1"], "definitive_negotiation"),
        event("exclusivity_changed", "b1", 4 + gap, 2, exclusivity_action="granted"),
        event(kind, "b2", 4 + 2 * gap, 1), bid(t=8, r=2), sign(),
    )
    only, = exits(result, "b2")
    assert only["event_type"] == "dropped_by_target"
    assert only["source_event_id"] == "e5" or only["event_id"] == "e6"


@pytest.mark.parametrize("when, blocked", [(4, False), (5, True), ((3, 5), True), (None, True)])
def test_only_a_linked_exit_can_close_the_remaining_rival_at_signing(when, blocked):
    doc = ledger(opening(), nda(), nda("b2"), bid(), sign(t=4, r=1), event("withdrew", "b2", when))
    result = derive.derive_deal(doc)
    assert [row["live_lo"] for row in result.participation[-2:]] == [1, 0]
    assert [f["code"] for f in result.blockers] == (["block.live_after_signing"] if blocked else [])


def test_range_dated_rival_cut_is_not_reassigned_to_opening():
    result = checked(
        opening(), nda(), nda("b2"), opening(2, 4, ["b1"], "definitive_negotiation"),
        event("exclusivity_changed", "b1", 4, 2, exclusivity_action="granted"),
        event("dropped_by_target", "b2", (3, 4), inferred=True, inferred_basis="rival_exclusivity",
              exit_reason="terms_or_process"), bid(t=8, r=2), sign(),
    )
    only, = exits(result, "b2")
    assert only["inferred_basis"] == "rival_exclusivity"


@pytest.mark.parametrize("inference_first", [False, True])
def test_inferred_omission_never_overrides_reported_departure(inference_first):
    inferred = event("dropped_by_target", "b2", 5 if inference_first else 7, inferred=True,
                     inferred_basis="not_invited", exit_reason="terms_or_process")
    reported = event("withdrew", "b2", 6)
    result = checked(
        opening(), nda(), nda("b2"), opening(2, 4, ["b1"]),
        *([inferred, reported] if inference_first else [reported, inferred]), bid(t=8, r=2), sign(),
    )
    only, = exits(result, "b2")
    assert only["event_type"] == "withdrew"


def test_invited_cohort_has_no_omission_flag():
    result = checked(opening(), nda(), nda("c1", n=5), opening(2, 3, ["b1", "c1"]),
                     event("withdrew", "c1", 6, 2, n=5), bid(t=8, r=2), sign())
    assert not any(f["code"] == "auto_exit.undo_not_invited" for f in result.audit_flags)


def test_named_member_does_not_duplicate_full_gross_exit():
    result = checked(opening(), nda("c1", n=5, names=["b2"]), nda(outside_cohorts=True),
                     opening(2, 4, ["b1"]), event("dropped_by_target", "c1", 4, n=5),
                     bid(t=8, r=2), sign())
    assert live(result) == [(1, 1)]
    assert sum(e["count_lo"] for e in exits(result, "c1")) == 5


def test_live_named_group_can_make_an_unidentified_condition_only_offer():
    result = checked(
        opening(), nda(), nda("b2"), opening(2, 4, ["b1", "b2"]),
        admission("c1", n=2, names=["b1", "b2"]),
        bid("c1", 5, 2, n=1, unpriced_basis="condition_only"),
        bid(t=6, r=2), sign(),
    )
    assert live(result) == [(2, 2), (2, 2)]
    assert result.bids[0]["participation_status"] == "live"
    assert not result.bids[0]["price_obs_terms__T1"]


def test_later_admission_does_not_backdate_receipt_of_an_earlier_request():
    result = checked(
        opening(), nda(), request(), nda("b2", 4, outside_cohorts=True), admission("b2", 4, 1),
        bid(t=4, request_id="e3"), reached(), bid("b2", (4, 8), price=19.30),
        opening(2, 8, ["b1"], excluded_ids=["b2"]), event("dropped_by_target", "b2", 8), sign(),
    )
    assert live(result)[-1] == (2, 2)
    assert [e["event_id"] for e in exits(result, "b2")] == ["e10"]


def test_pre_stage_exclusion_cannot_leak_into_a_new_process():
    result = checked(
        nda("b1", 1, "pre"), event("withdrew", "b1", 2, "pre"),
        event("process_terminated", t=3, r="pre"), event("process_restarted", t=120, r="pre", process=2),
        nda("b1", 121, "pre", process=2), nda("b2", 121, "pre", process=2), request(122, 125, "pre", process=2),
        bid("b2", 124, "pre", process=2), reached(125, r="pre", process=2),
        opening(1, 126, ["b2"], process=2), sign("b2", 128, 1, process=2),
    )
    assert exits(result, "b1")[-1]["inferred_basis"] == "missed_deadline"


@pytest.mark.parametrize("late", [False, True])
def test_reached_extension_preserves_a_response_to_the_same_request(late):
    first = bid(t=6 if late else 4, request_id="e4")
    cutoff = reached(5, "extended_late_bid" if late else "extended", request_id="e4",
                     **({"last_late_bid_date": day(6)} if late else {}))
    result = checked(
        opening(), nda(), nda("b2"), request(),
        *([cutoff, first] if late else [first, cutoff]),
        event("deadline_revised", t=6, due_date=day(8), request_id="e4", prior_due_date=day(5)),
        bid("b2", 7, request_id="e4"), reached(8, request_id="e4"), opening(2, 9, ["b2"]), sign("b2"),
    )
    assert [e["inferred_basis"] for e in exits(result, "b1")] == ["not_invited"]


def test_a_second_unknown_request_does_not_cancel_the_known_one():
    result = checked(opening(), nda(), nda("b2"), request(), request(4, 7, recipient_party_ids=[]),
                     bid(t=4, request_id="e4"), reached(request_id="e4"), reached(7, request_id="e5"))
    assert [e["inferred_basis"] for e in exits(result, "b2")] == ["missed_deadline"]


def test_unknown_extension_keeps_the_old_outcome_without_inventing_misses():
    result = checked(
        opening(), nda(), nda("b2"), request(recipient_party_ids=["b1", "b2"]),
        event("deadline_revised", t=4, request_id="e4", due_date=day(7), recipient_party_ids=[]),
        bid(t=4, request_id="e4"), reached(request_id="e4"), reached(7, request_id="e4"),
    )
    assert not exits(result, "b2")


def test_selective_extension_matches_members_and_range_dates():
    result = checked(
        opening(), nda(), nda("b2"), request(recipient_party_ids=["b1", "b2"]),
        event("deadline_revised", t=4, request_id="e4", due_date=day(9), recipient_party_ids=["b2"]),
        admission("b2", 4, 1, request_id="e4"), bid(t=4),
        reached((5, 6), request_id="e4"), bid("b2", 8), reached((9, 9), request_id="e4"),
    )
    assert not exits(result, "b1") and not exits(result, "b2")


def test_successive_selective_extensions_exhaust_old_roster():
    doc = ledger(
        opening(), nda(), nda("b2"), request(recipient_party_ids=["b1", "b2"]),
        event("deadline_revised", t=4, request_id="e4", prior_due_date=day(5),
              due_date=day(8), recipient_party_ids=["b1"]),
        event("deadline_revised", t=4, request_id="e4", prior_due_date=day(5),
              due_date=day(9), recipient_party_ids=["b2"]),
        bid(t=6), bid("b2", 7), reached(8, request_id="e4"), reached(9, request_id="e4"),
    )
    report = validate.validate_ledger(doc)
    assert report.ok and "deadline.unresolved" not in [e.code for e in report.issues]


@pytest.mark.parametrize("destination", ["b2", "b3"])
def test_group_keeps_the_solicited_members_request(destination):
    result = checked(
        opening(), nda(), nda("b2"), request(recipient_party_ids=["b1"]),
        event("bidding_group_changed", destination, 4,
              group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=[destination])),
        bid(destination, 4), reached(), sign(destination, 6, 1),
    )
    assert result.bids[0]["request_id"] == "e4"
    assert not exits(result, destination)


@pytest.mark.parametrize("group,partners", [("b3", ["b1", "b2"]), ("b1", ["b2", "b1"]), ("b3", ["b4", "b5"])])
@pytest.mark.parametrize("cutoff", ["open_at_signing", "rival_exclusivity", "not_invited"])
def test_separate_bidders_do_not_share_a_later_selection(group, partners, cutoff):
    winner, rival = partners
    selection = []
    if cutoff == "rival_exclusivity":
        selection.append(event("exclusivity_changed", winner, 8, exclusivity_action="granted"))
    elif cutoff == "not_invited":
        selection.append(opening(2, 8, [winner]))
    result = checked(
        opening(), nda(), nda("b2"),
        event("bidding_group_changed", group, 4,
              group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=[group])),
        event("bidding_group_changed", winner, 6,
              group_change=dict(action="split", from_party_ids=[group], to_party_ids=partners)),
        bid(winner, 7), bid(rival, 7), *selection, sign(winner, 10, 2 if cutoff == "not_invited" else 1),
    )
    cut, = exits(result, rival)
    assert cut["exit_actor"] == "target" and cut["inferred_basis"] == cutoff
    assert not exits(result, winner)


def test_after_a_split_a_bid_cannot_answer_the_other_bidders_new_request():
    doc = ledger(
        opening(), nda(), nda("b2"),
        event("bidding_group_changed", "b3", 3,
              group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=["b3"])),
        event("bidding_group_changed", "b1", 4,
              group_change=dict(action="split", from_party_ids=["b3"], to_party_ids=["b1", "b2"])),
        request(5, 7, recipient_party_ids=["b1"]), bid("b2", 6, request_id="e6"),
    )
    assert "deadline.response" in {issue.code for issue in validate.validate_ledger(doc).mechanical_errors}


@pytest.mark.parametrize("group", ["b1", "b3"])
def test_a_request_delivered_to_the_joint_bidder_survives_its_split(group):
    result = checked(
        opening(), nda(), nda("b2"),
        event("bidding_group_changed", group, 3,
              group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=[group])),
        request(4, 7, recipient_party_ids=[group]),
        event("bidding_group_changed", "b1", 5,
              group_change=dict(action="split", from_party_ids=[group], to_party_ids=["b1", "b2"])),
        bid("b2", 6, request_id="e5"), reached(7, request_id="e5"),
    )
    assert result.bids[0]["request_id"] == "e5"
    assert not exits(result, "b2")


def test_counted_exits_revoke_only_the_covered_invitations():
    roster = deadlines.RoundAccess(invited=frozenset({"c1", "b1", "b2"}))
    roster = roster.observe(event("withdrew", "c1", n=1, names=["b1"]))
    assert roster.invited == {"c1", "b2"}
    roster = roster.observe(event("withdrew", "c1", n="cohort_remainder"))
    assert roster.invited == {"b2"}


def test_mixed_conditions_keep_heavy_evidence_separate_from_the_group_classification():
    result = checked(opening(), nda("c1", n=4), bid("c1", n=4, has_agreement_markup=True,
                     conditions=dict(cohort_conditions_vary=True, reprice_or_walkaway=True)))
    row, = result.bids
    assert (row["conditions"], row["h3_walkaway"], row["T1"], row["T1u"]) == ("Unclear", 1, "Formal", "Informal")


def test_stated_needs_carry_across_silent_offers_only_in_the_same_spell():
    needs = dict(financing="contingent", due_diligence="incomplete", diligence_2wk_plus=True,
                 reprice_or_walkaway=True)
    result = checked(
        opening(), nda(), bid(has_agreement_markup=True, conditions=needs),
        bid(t=4, reaffirms_prior=True), bid(t=5, price=11, conditions=dict(financing="committed")),
        bid(t=6, reaffirms_prior=True, conditions=dict(due_diligence="complete")),
        bid(t=7, conditions=needs), event("withdrew", "b1", 8), event("re_entered", "b1", 9),
        bid(t=10, has_agreement_markup=True),
    )
    _, silent, financed, revised, _, returned = result.bids
    assert (silent["financing"], silent["financing_alone"], silent["conditions"], silent["conditions_alone"]) == (
        "Contingent", "Not stated", "Heavy", "None",
    )
    assert [row["heavy_triggers"] for row in result.bids] == ["H1; H2; H3", "H1; H2", "H2", "", "H1; H2; H3", ""]
    for row in (silent, financed):
        assert (row["T1"], row["T1u"], row["T1_T2"], row["T1_alone"]) == (
            "Informal", "Informal", "Informal", "Formal",
        )
    assert (silent["price_obs_terms__T1"], silent["price_obs_terms__T1_alone"]) == (0, 1)
    assert (revised["formal_upgrade__T1"], revised["formal_upgrade__T1_alone"]) == (1, 0)
    assert returned["T1"] == "Formal"
    assert [(f["event_id"], f["priority"]) for f in result.audit_flags
            if f["code"] == "commitment.diligence_period"] == [("e4", "medium"), ("e5", "medium")]


@pytest.mark.parametrize("status", ["incomplete", "not_begun"])
def test_saying_diligence_is_still_open_does_not_resolve_a_stated_need(status):
    result = checked(
        opening(), nda(), bid(has_agreement_markup=True, conditions=dict(due_diligence=status)),
        bid(t=4, price=11),
        bid(t=5, price=12, conditions=dict(due_diligence=status, diligence_2wk_plus=True)),
        bid(t=7, price=13, conditions=dict(due_diligence="incomplete")),
        bid(t=21, price=14), bid(t=22, price=15, conditions=dict(due_diligence="confirmatory")),
        bid(t=23, price=16),
    )
    _, silent, heavy, update, later, resolved, final = result.bids
    assert (silent["conditions"], silent["conditions_alone"], silent["T1"], silent["T1u"]) == (
        "Unclear", "None", "Formal", "Informal",
    )
    assert (silent["due_diligence"], silent["due_diligence_alone"]) == (
        spec.DUE_DILIGENCE_TO_EXCEL[status], "Not stated",
    )
    assert [row["h2_diligence_2wk"] for row in (heavy, update, later, resolved, final)] == [1, 1, 1, 0, 0]
    assert (update["T1"], update["T1_alone"], later["T1"], resolved["T1u"]) == (
        "Informal", "Formal", "Informal", "Formal",
    )


def test_only_a_stated_end_or_resolution_can_retire_a_diligence_period():
    need = dict(due_diligence="incomplete", diligence_2wk_plus=True, diligence_until=day(24))
    result = checked(
        opening(), nda(), bid(has_agreement_markup=True, conditions=need),
        bid(t=18, price=11), bid(t=(23, 25), price=12), bid(t=26, price=13),
        bid(t=27, price=14, conditions=dict(due_diligence="incomplete", diligence_2wk_plus=True)),
        bid(t=28, price=15, conditions=dict(docs_only_remaining=True)),
    )
    assert [row["h2_diligence_2wk"] for row in result.bids] == [1, 1, 1, 0, 1, 0]
    assert result.bids[3]["conditions"] == "None"
    assert not validate.validate_ledger(ledger(opening(), nda(), bid(conditions=dict(need, diligence_until=day(1))))).ok


@pytest.mark.parametrize("selected,expected", [("e3", "Formal"), ("e4", "Informal")])
def test_an_amendment_can_apply_to_only_one_standing_alternative(selected, expected):
    result = checked(
        opening(), nda(), bid(price=21.25, has_agreement_markup=True, conditions=dict(financing="committed")),
        bid(price=20, alternative_to="e3", has_agreement_markup=True, conditions=dict(financing="committed")),
        bid(t=5, unpriced_basis="condition_only", same_offer_as="e4", conditions=dict(financing="contingent")),
        bid(t=6, reaffirms_prior=True, same_offer_as=selected),
    )
    update, chosen = result.bids[-2:]
    assert (update["price_point"], update["price_obs_terms__T1"], update["same_offer_as"]) == (None, 0, "e4")
    assert (chosen["T1"], chosen["price_point"]) == (expected, 21.25 if selected == "e3" else 20)
    assert chosen["all_cash_persistent"] == 1


def test_silent_price_revisions_carry_financing_until_an_explicit_resolution():
    result = checked(
        opening(), nda(), bid(conditions=dict(financing="contingent"), has_agreement_markup=True),
        bid(t=4, price=11), bid(t=5, price=12),
        bid(t=6, unpriced_basis="condition_only", conditions=dict(financing="not_needed")),
        bid(t=7, reaffirms_prior=True),
    )
    for row in result.bids[1:3]:
        assert (row["T1"], row["T1u"], row["T1_T2"], row["T1_alone"]) == (
            "Informal", "Informal", "Informal", "Formal",
        )
    last = result.bids[-1]
    assert (last["T1"], last["price_obs_terms__T1"], last["price_obs_terms__T1_alone"]) == ("Formal", 1, 0)
    assert [f["event_id"] for f in result.audit_flags if f["code"] == "commitment.financing_evidence"] == ["e4", "e5"]


def test_a_price_ceiling_is_informal_in_every_reading_but_a_range_can_be_formal():
    result = checked(
        opening(finality="announced_final"), nda(),
        bid(upfront=dict(kind="upper_bound", hi=11), has_agreement_markup=True),
        bid(t=4, reaffirms_prior=True), bid(t=5, upfront=dict(kind="range", lo=10, hi=11)),
    )
    for row in result.bids[:2]:
        assert row["formality"] == "Informal"
        assert {row[name] for name in spec.FORMALITY_READINGS} == {"Informal"}
    assert (result.bids[-1]["T1"], result.bids[-1]["T1_T2"]) == ("Formal", "Informal")


def test_a_third_party_closing_condition_is_light_and_preserves_formality():
    result = checked(
        opening(), nda(), bid(has_agreement_markup=True, conditions=dict(third_party_condition=True)),
        bid(t=4, conditions=dict(third_party_condition=True, financing="contingent")),
        bid(t=5, conditions=dict(third_party_condition=True, due_diligence="incomplete", financing="committed")),
    )
    term, heavy, unclear = result.bids
    assert (term["conditions"], term["heavy_triggers"], term["T1"], term["T1u"]) == ("Light", "", "Formal", "Formal")
    assert "third party" in term["conditions_basis"]
    assert [b["third_party_condition"] for b in result.bids] == ["Y", "Y", "Y"]
    assert [e["third_party_condition"] for e in result.events if e["event_type"] == "bid"] == ["Y", "Y", "Y"]
    assert (heavy["conditions"], heavy["T1"]) == ("Heavy", "Informal")
    assert (unclear["conditions"], unclear["T1u"]) == ("Unclear", "Informal")


def test_an_exclusivity_requirement_cannot_make_an_incomplete_bid_cleaner():
    result = checked(opening(), nda(),
                     bid(has_agreement_markup=True, conditions=dict(due_diligence="incomplete")),
                     bid(t=4, conditions=dict(due_diligence="incomplete", exclusivity="required")))
    assert [(b["conditions"], b["T1u"]) for b in result.bids] == [("Unclear", "Informal")] * 2


def test_regulatory_concern_is_explained_even_on_a_clean_informal_bid():
    result = checked(opening(), nda(), bid(conditions=dict(
        due_diligence="complete", financing="committed", regulatory="concern")))
    row, = result.bids
    assert row["conditions"] == "Light" and "Regulatory concern" in row["conditions_basis"]


def test_simultaneous_reaffirmation_and_revision_do_not_share_branch_evidence():
    prefix = [opening(), nda(), bid(has_agreement_markup=True, conditions={"financing": "contingent"}),
              bid(price=11, alternative_to="e3")]
    reaffirm = bid(t=5, reaffirms_prior=True, same_offer_as="e3")
    fresh = bid(t=5, price=12)
    for first, second in ((reaffirm, fresh), (fresh, reaffirm)):
        result = checked(*prefix, first, dict(second, alternative_to="e5"))
        offers = {b["price_point"]: b for b in result.bids[-2:]}
        assert offers[10]["basis_documents"] == 1
        assert offers[12]["basis_documents"] == 0
        assert offers[10]["financing"] == "Contingent"
        assert offers[12]["financing"] == "Not stated"


def test_exclusivity_expiry_without_other_evidence_ends_its_formality_basis():
    result = checked(
        opening(), nda(), event("exclusivity_changed", "b1", 3, exclusivity_action="granted"),
        bid(t=4), event("exclusivity_changed", "b1", 5, exclusivity_action="ended"), bid(t=6),
    )
    assert [b["T0"] for b in result.bids] == ["Formal", "Informal"]


@pytest.mark.parametrize("trigger", ["pause_reopen", "ended_exclusivity_reopen"])
def test_reopening_retires_old_round_inferences_but_keeps_document_evidence(trigger):
    for documents in (False, True):
        result = checked(
            opening(), nda(), opening(2, 3, ["b1"], "definitive_negotiation"),
            event("exclusivity_changed", "b1", 3, 2, exclusivity_action="granted"),
            bid(t=4, r=2, **({"has_agreement_markup": True} if documents else {})),
            event("exclusivity_changed", "b1", 6, 2, exclusivity_action="ended"),
            opening(3, 40, ["b1"], trigger), bid(t=41, r=3),
        )
        assert result.bids[-1]["basis_definitive_neg"] == 0
        assert result.bids[-1]["T0"] == ("Formal" if documents else "Informal")


def test_rename_keeps_negotiations_inherited_from_a_cohort():
    result = checked(
        opening(), nda("c1", n=3, names=["b1"]), opening(2, 4, ["c1"], "definitive_negotiation"),
        bid("b1", 5, 2, parent="c1"),
        event("bidding_group_changed", "b2", 6, 2,
              group_change=dict(action="rename", from_party_ids=["b1"], to_party_ids=["b2"])),
        bid("b2", 7, 2),
    )
    assert [b["basis_definitive_neg"] for b in result.bids] == [1, 1]


def test_fresh_negotiation_evidence_after_return_can_reach_a_member():
    result = checked(
        opening(), nda(), event("withdrew", "b1", 3), event("re_entered", "b1", 4),
        nda("c1", 5, n=2, names=["b1"]), opening(2, 6, ["c1"], "definitive_negotiation"),
        bid(t=7, r=2),
    )
    assert result.bids[-1]["basis_definitive_neg"] == 1


def test_reaffirmation_cannot_cross_a_silent_lockout():
    doc = ledger(opening(), nda(), nda("b2"), bid("b2"),
                 opening(2, 5, ["b1"], excluded_ids=["b2"]),
                 bid("b2", 6, 2, reaffirms_prior=True, uninvited=True))
    report = validate.validate_ledger(doc)
    assert ("e6", "bid.reaffirms_without_standing_offer") in [(e.event_id, e.code) for e in report.mechanical_errors]


def test_partial_departure_preserves_the_remaining_members_standing_offer():
    for n in range(1, 5):
        result = checked(opening(), nda("c1", n=5), bid("c1", n=5),
                         event("withdrew", "c1", 4, n=n), bid("c1", 5, n=5 - n, reaffirms_prior=True))
        assert live(result)[-1] == (5 - n, 5 - n)


@pytest.mark.parametrize("documents", [False, True])
def test_a_late_answer_counts_in_its_requested_round_and_gains_no_later_finality(documents):
    result = checked(
        opening(), nda(), nda("b2"), request(), bid(t=4), reached(5, "extended_late_bid"),
        opening(2, 6, ["b1", "b2"], "first_final_request", "announced_final"),
        bid("b2", 7, 2, request_id="e4", **({"has_agreement_markup": True} if documents else {})),
        bid(t=8, r=2), sign(),
    )
    assert [r["bids_received_count"] for r in result.rounds] == [2, 1]
    late = result.bids[1]
    assert (late["request_id"], late["response_timing"], late["basis_final_round"]) == ("e4", "accepted late", 0)
    assert (late["round_finality"], late["T0"], late["T3"]) == (
        "Not final", "Formal" if documents else "Informal", "Informal",
    )
    assert (late["round_id"], late["round"]) == ("r1", 1)
    assert next(row for row in result.events if row["event_id"] == late["event_id"])["round"] == 2


def test_answer_to_a_pre_round_request_counts_in_round_one_without_its_finality():
    result = checked(
        nda("b1", 1, "pre"), request(2, 3, "pre"), reached(3, "extended_late_bid", "pre"),
        opening(1, 4, ["b1"], "first_final_request", "announced_final"),
        bid(t=5, request_id="e2"), sign(r=1),
    )
    assert result.rounds[0]["bids_received_count"] == 1
    assert result.bids[0]["basis_final_round"] == 0


def test_a_link_to_a_request_with_unknown_recipients_does_not_prove_an_invitation():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"),
        opening(2, 4, ["b1"], "first_final_request", "announced_final"),
        request(4, 5, 2, recipient_party_ids=[]), reached(5, "extended_late_bid", 2),
        opening(3, 6, ["b1", "b2"], "pause_reopen"),
        bid("b2", 7, 3, request_id="e7", uninvited=True), sign(r=3),
    )
    late = next(b for b in result.bids if b["event_id"] == "e10")
    assert (late["basis_final_round"], late["T0"], late["T1"], late["T3"]) == (
        0, "Informal", "Informal", "Informal",
    )


def test_opening_cuts_and_partial_revisions_change_only_the_affected_standing_offers():
    cut = checked(
        bid("b1", 1, "pre"), bid("b2", 1, "pre"), opening(1, 4, ["b1"]),
        event("dropped_by_target", "b2", 4, "pre"), sign(r=1),
    )
    assert cut.rounds[0]["bids_received_count"] == 1
    revised = checked(bid("c1", 1, "pre", n=4), bid("c1", 2, "pre", n=2, price=11), opening(t=3))
    assert revised.rounds[0]["bids_received_count"] == 4


def test_round_one_counts_only_standing_pre_round_offers_once_in_the_same_process():
    result = checked(
        bid("b1", 1, "pre"), bid("b2", 1, "pre"), bid("b3", 1, "pre"), bid("b4", 1, "pre"),
        bid("b1", 2, "pre", reaffirms_prior=True), event("withdrew", "b2", 2, "pre"),
        event("withdrew", "b3", 2, "pre"), event("re_entered", "b3", 3, "pre"),
        bid("b5", 3, "pre", unpriced_basis="condition_only"),
        opening(t=4), bid("b4", 5), bid("b6", 5),
    )
    assert result.rounds[0]["bids_received"] == "3 (Buyer b1, Buyer b4, Buyer b6)"
    assert len(result.bids) == 8
    restarted = checked(
        bid("b1", 1, "pre"), event("process_terminated", t=2, r="pre"),
        event("process_restarted", t=120, r="pre", process=2), nda("b1", 121, "pre", process=2),
        opening(t=122, process=2), bid("b2", 123, process=2),
    )
    assert restarted.rounds[0]["bidders_bid"] == "Buyer b2"


def test_standing_offers_count_the_bidders_still_live_at_the_first_opening():
    result = checked(
        bid("b1", 1, "pre"), bid("c1", 1, "pre", n=6, names=["b3"]),
        event("bidding_group_changed", "b2", 2, "pre",
              group_change=dict(action="rename", from_party_ids=["b1"], to_party_ids=["b2"])),
        event("withdrew", "b3", 2, "pre"), event("withdrew", "c1", 2, "pre", n=2),
        opening(t=3),
    )
    assert result.rounds[0]["bids_received"] == "4 (Buyer b2, Buyer c1)"


def test_only_live_members_of_a_pre_round_bidding_subset_count_at_the_first_opening():
    group = nda("c1", 1, "pre", n=6)
    offer = bid("c1", 2, "pre", n=3)
    assert checked(group, offer, opening(t=3)).rounds[0]["bids_received_count"] == 3
    uncertain = checked(group, offer, event("withdrew", "c1", 3, "pre", n=2), opening(t=4))
    assert (uncertain.rounds[0]["bidders_bid_lo"], uncertain.rounds[0]["bidders_bid_hi"]) == (1, 3)
    named = checked(
        group, bid("c1", 2, "pre", n=3, names=["b1", "b2", "b3"]),
        event("withdrew", "b1", 3, "pre"), opening(t=4),
    )
    assert named.rounds[0]["bids_received_count"] == 2


def test_a_pre_round_group_offer_does_not_stand_after_the_group_splits():
    result = checked(
        bid("b1", 1, "pre"),
        event("bidding_group_changed", "b2", 2, "pre",
              group_change=dict(action="split", from_party_ids=["b1"], to_party_ids=["b2", "b3"])),
        opening(t=3),
    )
    assert result.rounds[0]["bids_received_count"] == 0


@pytest.mark.parametrize("amendment", [False, True])
def test_round_count_ignores_excluded_communications_and_condition_only_updates(amendment):
    events = [bid(unpriced_basis="condition_only")] if amendment else [
        event("withdrew", "b1", 3), bid(t=4, uninvited=True)]
    result = checked(opening(), nda(), *events)
    assert result.rounds[0]["bidders_bid_hi"] == 0


@pytest.mark.parametrize("subset", [bid("b1", 4, parent="c1"), bid("c2", 4, n=2, parent="c1")])
def test_round_counts_an_entire_reporting_group_once(subset):
    result = checked(opening(), nda("c1", n=4), bid("c1", n=4), subset)
    assert result.rounds[0]["bidders_bid_lo"] == result.rounds[0]["bidders_bid_hi"] == 4


def test_round_partial_overlap_is_an_interval():
    result = checked(opening(), nda("c1", n=6), bid("c1", n=3), bid("b1", 4, parent="c1"))
    assert (result.rounds[0]["bidders_bid_lo"], result.rounds[0]["bidders_bid_hi"]) == (3, 4)


@pytest.mark.parametrize("bad", [
    opening(trigger="first_final_request", finality="not_final"),
    opening(invited=["b1"], trigger="definitive_negotiation", finality="not_final"),
    opening(finality="inferred_final"), opening(trigger="inferred_opening"),
    opening(2, 2, trigger="competitive_outreach"), opening(2, 2, trigger="single_bidder_launch"),
    event("bid_announced", "c1", 4), bid("target"),
    bid(stock=dict(kind="exact", pct=33.333)), bid(stock=dict(kind="range", lo=33.33, hi=50)),
])
def test_generated_schema_itself_rejects_impossible_combinations(bad):
    schema = spec.build_json_schema()
    assert not validate._check_schema(dict(bad, id="e1"), schema["$defs"]["event"], schema["$defs"], "$", None)


def test_repair_reports_misplaced_offer_terms_and_only_notes_over_the_hard_limit():
    doc = ledger(
        opening(), nda(), bid(),
        event("other_material_event", "b1", 4, material_kind="process_request", has_agreement_markup=True,
              note="word " * 50),
        sign(r=1, conditions=bid()["conditions"], note="word " * 51),
    )
    report = validate.validate_ledger(doc)
    assert [(w.code, w.event_id) for w in report.semantic_warnings] == [("note.word_count", "e4")]
    assert {(e["code"], e["path"]) for e in report.to_mechanical_errors_dict()["errors"]} == {
        ("event.payload_forbidden_for_type", "events[3].has_agreement_markup"),
        ("event.payload_forbidden_for_type", "events[4].conditions"),
        ("note.too_long", "events[4].note"),
    }


def test_decimal_precision_and_trailing_page_citation():
    checked(opening(), nda(), bid(stock=dict(kind="exact", pct=33.3)))
    doc = ledger(opening(), nda(), bid(quote="An offer was made (p. 24)"))
    report = validate.validate_ledger(doc)
    assert any(i.code == "quote.page_citation" and i.event_id == "e3" for i in report.semantic_warnings)


def test_price_warning_checks_both_endpoints_in_one_passage_without_requesting_repair():
    doc = ledger(opening(), nda(), bid(upfront=dict(kind="range", lo=10, hi=11.5)))
    quote = doc["events"][-1]["quote"]
    first = f"{quote} $10.00 to $111.50, an 11.5% premium."
    separate = first + " unrelated" * 120 + f" {quote} On May 10 the buyer offered $11.50 per share with a $10 million fee."
    report = validate.validate_ledger(doc, filing_texts=(separate,))
    assert report.ok and report.quote_stats.matched == 3 and not report.to_mechanical_errors_dict()["errors"]
    assert [(w.code, w.event_id) for w in report.semantic_warnings] == [("bid.price_not_near_quote", "e3")]
    assert not validate.validate_ledger(doc, filing_texts=(separate + " Range starts at $10.",)).semantic_warnings
    assert not validate.validate_ledger(doc).semantic_warnings


def test_quoted_package_can_have_a_different_upfront_amount_in_the_following_sentence():
    filing = spec.REPO_ROOT / "raw_filing/providence-worcester_2016-09-20_DEFM14A.htm"
    quote = "G&W submitted an LOI on July 21, 2016 to acquire the Company for a price of $21.15 per share"
    doc = ledger(bid(r="pre", quote=quote, price=20.02))
    texts = validate.load_filing_texts(filing)
    report = validate.validate_ledger(doc, filing_texts=texts)
    assert report.ok and report.quote_stats.matched == 1 and not report.semantic_warnings
    doc["events"][0]["upfront"]["val"] = 9.99
    assert [w.code for w in validate.validate_ledger(doc, filing_texts=texts).semantic_warnings] == [
        "bid.price_not_near_quote",
    ]


def test_unknown_dates_and_merger_of_equals_do_not_replace_last_known_contact():
    result = checked(opening(), nda(), event("withdrew", "b1", 4),
                     event("merger_of_equals", t=100), event("contact", "b2", None), bid("b2", 130))
    assert [f["event_id"] for f in result.audit_flags if f["code"] == "process.zero_live_gap_90d"] == ["e6"]
    doc = ledger(opening(), nda(), event("contact", "b2", (3, None)), request(42, 43), bid(t=42))
    assert "round.deadline_set_gap_30d" in [e.code for e in validate.validate_ledger(doc).semantic_warnings]


def test_restart_lapse_is_measured_to_first_relevant_contact():
    doc = ledger(
        opening(), nda(), event("withdrew", "b1", 3),
        event("bidder_interest", "b2", 50, "pre", process=2),
        event("process_restarted", t=120, r="pre", process=2, inferred=True),
        opening(1, 121, process=2) | {"round_id": "r2"}, bid("b2", 122, 2, process=2),
    )
    doc["processes"][1].update(restart_basis="lapse_inferred", last_acquirer_contact_date=day(3))
    report = validate.validate_ledger(doc)
    assert ("process.lapse_under_90_days", "e4") in [(e.code, e.event_id) for e in report.mechanical_errors]


def test_finality_warning_uses_only_the_current_period():
    doc = ledger(opening(), nda(), event("other_material_event", "b1", 3, material_kind="preferred_bidder"),
                 opening(2, 10, ["b1"], "definitive_negotiation"), bid(t=11, r=2),
                 opening(3, 50, ["b1"], "pause_reopen"),
                 event("other_material_event", "b1", 51, 3, material_kind="preferred_bidder"))
    report = validate.validate_ledger(doc)
    assert [e.event_id for e in report.semantic_warnings if e.code == "round.exclusivity_without_final_round"] == ["e3", "e7"]


def test_round_follows_the_membership_chain_through_a_group_without_its_own_bid():
    result = checked(opening(), nda("c1", n=6), bid("c1", n=6),
                     admission("c2", 4, 1, n=2, parent="c1"), bid("c3", 5, n=2, parent="c2"))
    assert result.rounds[0]["bidders_bid_lo"] == result.rounds[0]["bidders_bid_hi"] == 6


@pytest.mark.parametrize("pooled_first", [True, False])
def test_round_handles_pooled_and_single_source_members_in_either_order(pooled_first):
    subset = bid("c3", 4, n=2, from_cohorts=["c1", "c2"])
    member = bid("b1", 4, parent="c2")
    result = checked(opening(), nda("c1", n=3), nda("c2", n=4), bid("c1", n=3), bid("c2", n=4),
                     *((subset, member) if pooled_first else (member, subset)))
    assert result.rounds[0]["bidders_bid_lo"] == result.rounds[0]["bidders_bid_hi"] == 7


def test_distinct_and_shared_named_respondents_tighten_the_round_interval():
    for names, later, bounds in [
        (["b1"], bid("c2", 4, n=2, names=["b1"], parent="c1"), (3, 4)),
        (["b1", "b2", "b3"], bid("b4", 4, parent="c1"), (4, 4)),
    ]:
        result = checked(opening(), nda("c1", n=6), bid("c1", n=3, names=names), later)
        assert (result.rounds[0]["bidders_bid_lo"], result.rounds[0]["bidders_bid_hi"]) == bounds


def test_departures_accumulate_but_do_not_enlarge_the_admitted_group():
    result = checked(opening(), nda(), nda("c1", n=5), opening(2, 3, ["b1"]), admission("c1", 4, n=2),
                     bid(t=5, r=2), event("withdrew", "c1", 6, 2, n=1), bid(t=7, r=2),
                     event("withdrew", "c1", 8, 2, n=1), bid(t=9, r=2), sign())
    assert live(result) == [(3, 3), (2, 2), (1, 1)]


@pytest.mark.parametrize("filename", ["d821011ddefm14a.HTM", "submission.txt", "original.htm"])
def test_store_verifies_the_assigned_document_and_emits_the_same_observations(tmp_path, filename):
    import hashlib

    # A standalone analyst folder named 'runs' is not itself a provider receipt.
    src = tmp_path / "runs" / "case" / "example.json"
    src.parent.mkdir(parents=True)
    doc = ledger(opening(), nda(), nda("b2"), bid(conditions={"third_party_condition": True}),
                 bid("b2"), event("withdrew", "b2", 5), sign(t=6, r=1))
    doc["deal"]["slug"] = " "
    src.write_text(json.dumps(doc), encoding="utf-8")
    root = tmp_path / "raw_filing"
    filing = root / "example" / filename
    filing.parent.mkdir(parents=True)
    filing.write_bytes(b"<html><body>The parties discussed an offer.</body></html>")
    digest = hashlib.sha256(filing.read_bytes()).hexdigest()
    (root / "MANIFEST.csv").write_text(
        "deal,file,document,date_filed,sha256\n"
        f"example,example_2020-12-01_DEFM14A.htm,{filename},2020-12-01, {digest.upper()} \n",
        encoding="utf-8",
    )
    out = tmp_path / "output"
    manifest = store.build_store([src], out, filings_roots=[root])
    assert not manifest["blocked_deals"]
    db = sqlite3.connect(manifest["sqlite_path"])
    try:
        assert db.execute("SELECT filing_sha256 FROM ingest_manifest").fetchall() == [(digest,)]
        for view in store.ESTIMATION_VIEWS:
            ids = db.execute(f"SELECT event_id FROM {view} ORDER BY event_id").fetchall()
            assert ids == ([("e4",), ("e5",), ("e7",)] if "bids" in view else [("e6",)])
        assert db.execute("SELECT event_id FROM v_estimation_bids_t1 WHERE third_party_condition = 'Y'").fetchall() == [("e4",)]
        rows = db.execute("SELECT event_id,live_lo,live_hi FROM bids ORDER BY event_id").fetchall()
    finally:
        db.close()
    with duckdb.connect() as csv_db:
        assert csv_db.execute("SELECT event_id,live_lo,live_hi FROM read_csv(?) ORDER BY event_id",
                              [str(out / "bids.csv")]).fetchall() == rows == [("e4", 2, 2), ("e5", 2, 2), ("e7", 1, 1)]

    filing.write_bytes(filing.read_bytes() + b"<!-- changed while all quotes still match -->")
    blocked = store.build_store([src], tmp_path / "blocked", filings_roots=[root])
    assert blocked["blocked_deals"][0]["reason"] == "unverified_source"
    assert blocked["sqlite_tables"]["ingest_manifest"] == 0


def test_a_directly_addressed_request_can_precede_the_first_bid():
    result = checked(opening(), request(2, 5, recipient_party_ids=["b1"]),
                     bid("b1", 4, request_id="e2"), reached())
    assert result.bids[0]["request_id"] == "e2"
    general = checked(opening(), request(2, 5), bid("b1", 4), reached())
    assert not general.bids[0].get("request_id")


@pytest.mark.parametrize("roster,add_group,valid", [
    (None, True, True), (["b1", "c1"], True, True), (["b1"], True, False), (None, False, False),
])
def test_pooled_respondents_need_delivery_to_each_possible_source(roster, add_group, valid):
    # Knology. Early and later signers received the same request on different days.
    events = [
        opening(), nda(), nda("c1", n=3), request(3, 6, **({} if roster is None else {"recipient_party_ids": roster})),
        nda("c2", 4, n=2), admission("c2", 4, 1, n=2, **({"request_id": "e4"} if add_group else {})),
        bid(t=5), bid("b2", 5, request_id="e4", from_cohorts=["c1", "c2"]),
        reached(6, "extended_late_bid"), opening(2, 7, ["b1", "b2"]),
        bid("b3", 8, 2, request_id="e4", from_cohorts=["c1", "c2"], uninvited=True),
        bid(t=9, r=2), sign(),
    ]
    if not valid:
        report = validate.validate_ledger(ledger(*events))
        assert {(e.event_id, e.code) for e in report.mechanical_errors} == {
            ("e8", "deadline.response"), ("e11", "deadline.response"),
        }
        return
    result = checked(*events)
    assert [r["bidders_bid_lo"] for r in result.rounds] == [3, 1]
    assert result.processes[0]["auction_count_lo"] == 6


def test_explicit_delivery_to_a_late_admittee_uses_their_selective_extension():
    result = checked(
        opening(), nda(), request(3, 8),
        event("deadline_revised", t=4, request_id="e3", prior_due_date=day(8), due_date=day(9),
              recipient_party_ids=["b2"]),
        admission("b2", 5, 1, request_id="e3"), bid("b2", 6), reached(8), reached(9),
    )
    assert result.bids[0]["request_id"] == "e3" and not exits(result, "b2")


@pytest.mark.parametrize("roster", [["b1"], []])
def test_a_previous_spell_cannot_supply_a_request_for_a_returning_bidder(roster):
    doc = ledger(opening(), nda(), request(3, 8, recipient_party_ids=roster),
                 event("withdrew", "b1", 4), event("re_entered", "b1", 5),
                 bid("b1", 6, request_id="e3"), reached(8))
    report = validate.validate_ledger(doc)
    assert ("e6", "deadline.response") in [(e.event_id, e.code) for e in report.mechanical_errors]


def test_parent_remainder_can_leave_without_revoking_a_live_subgroups_final_invitation():
    result = checked(
        opening(), nda(), nda("c1", n=4),
        opening(2, 4, ["b1", "c1"], finality="announced_final"),
        bid("b1", 5, 2), bid("c2", 5, 2, n=2, parent="c1"),
        event("withdrew", "c1", 5, 2, n="cohort_remainder"),
        bid("b2", 6, 2, parent="c2"), sign(),
    )
    assert [(row["basis_final_round"], row["T1"]) for row in result.bids] == [(1, "Formal")] * 3
    assert live(result)[-1] == (3, 3)


def test_round_labels_do_not_repeat_a_group_entirely_listed_by_name():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"),
        bid("c1", n=2, names=["b1", "b2"]), sign(r=1),
    )
    assert result.rounds[0]["bids_received"] == "2 (Buyer b1, Buyer b2)"


def test_direct_final_round_decisions_take_priority_over_parent_lists():
    result = checked(
        opening(), nda(), nda("c1", n=2), nda("c2", n=2),
        bid("b2", parent="c1"), bid("b3", parent="c2"),
        opening(2, 4, ["b1", "c1", "b3"], "first_final_request", "announced_final",
                excluded_ids=["b2", "c2"]),
        bid("b3", 5, 2), bid("b1", 6, 2), sign(),
    )
    assert result.bids[-2]["basis_final_round"] == 1
    assert [row["inferred_basis"] for row in exits(result, "b2")] == ["not_invited"]
    assert [row["inferred_basis"] for row in exits(result, "b3")] == ["open_at_signing"]
    assert live(result)[-1] == (3, 3)


@pytest.mark.parametrize("first,expected", [("cohort_remainder", (2, 5, None)), (4, (2, 2, 2))])
@pytest.mark.parametrize("reverse", [False, True])
def test_unsplit_departures_preserve_the_original_groups_and_the_joint_total(first, expected, reverse):
    a, b = ("c2", "c1") if reverse else ("c1", "c2")
    result = checked(
        opening(), nda(), nda("c1", n=4), nda("c2", n=4),
        event("withdrew", "c3", 3, n=3, from_cohorts=["c1", "c2"]),
        event("withdrew", a, 4, n=first), event("withdrew", b, 5, n="cohort_remainder"),
        bid(t=6), sign(r=1),
    )
    by_id = {row["event_id"]: row for row in result.participation}
    assert [(by_id[k]["live_lo"], by_id[k]["live_hi"], by_id[k]["live_point"])
            for k in ("e5", "e6", "e7", "e9")] == [(6, 6, 6), expected, (1, 1, 1), (0, 0, 0)]
    assert (by_id["e7"]["count_lo"], by_id["e7"]["count_hi"]) == (1, expected[1] - 1)


def test_pooled_subset_and_original_groups_stay_disjoint_until_each_leaves():
    result = checked(
        opening(), nda(), nda("c1", n=4), nda("c2", n=4),
        bid("c3", 3, n=3, from_cohorts=["c1", "c2"]),
        event("withdrew", "c1", 4, n=4), bid(t=5),
        event("withdrew", "c2", 6, n="cohort_remainder"), bid(t=7),
        event("withdrew", "c3", 8, n="cohort_remainder"), bid(t=9), sign(r=1),
    )
    assert live(result) == [(9, 9), (5, 5), (4, 4), (1, 1)]


@pytest.mark.parametrize("remaining", [2, "cohort_remainder"])
def test_members_of_a_returning_group_do_not_borrow_the_first_invitation(remaining):
    result = checked(
        opening(), nda(), nda("c1", n=4), opening(2, 4, ["b1", "c1"], finality="announced_final"),
        bid("c2", 5, 2, n=2, parent="c1"), event("withdrew", "c1", 6, 2, n=remaining),
        event("re_entered", "c1", 7, 2, n=2), request(8, 10, 2),
        bid("b2", 8, 2, parent="c1"), bid("b3", 9, 2, parent="c2"),
        bid("b1", 9, 2), reached(10, r=2), sign(t=11),
    )
    assert live(result) == [(5, 5)] * 4
    assert [row["basis_final_round"] for row in result.bids] == [1, 0, 1, 1]
    assert [row.get("request_id") for row in result.bids] == [None, None, "e8", "e8"]
    assert [(row["inferred_basis"], row["date_from"]) for row in exits(result, "c1")] == [
        ("", day(6)), ("no_current_bid", day(11)),
    ]


@pytest.mark.parametrize("cut", [
    opening(2, 4, ["b1"], excluded_ids=["c1"]),
    event("exclusivity_changed", "b1", 4, exclusivity_action="granted"),
])
@pytest.mark.parametrize("day_of_report", [4, 7])
def test_lockout_preserves_only_the_reported_groups_reason(cut, day_of_report):
    r = 2 if cut["round_id"] == "r2" else 1
    result = checked(
        opening(), nda(), nda("c1", n=5), cut, bid(t=4, r=r),
        event("withdrew", "c1", day_of_report, n=2, exit_reason="would_not_improve"),
        bid(t=8, r=r), sign(r=r),
    )
    assert live(result) == [(1, 1), (1, 1)]
    departures = [row for row in result.events if row["party_id"] == "c1" and row["exit_actor"]]
    assert {(row["source_event_id"], row["exit_actor"], row["count_lo"], row["exit_reason_code"])
            for row in departures} == {("e4", "target", 2, "would_not_improve"), ("e4", "target", 3, "not_stated")}


def test_named_entrants_tighten_a_cohort_before_signing_without_adding_to_its_ceiling():
    for upper in (3, None):
        count = dict(kind="range", lo=1, hi=upper) if upper else dict(kind="at_least", n=1)
        result = checked(
            opening(), nda("c1", count=count), bid(parent="c1"), event("withdrew", "b1", 4),
            bid("b2", 5, parent="c1"), bid("b2", 6, price=12), sign("b2", 7, 1),
        )
        p, = result.processes
        assert (p["auction_count_lo"], p["auction_count_hi"], p["auction_status"]) == (2, upper, "Met")
        assert p["estimation_sample"] == 1


@pytest.mark.parametrize("offers", [
    [bid(parent="c1"), bid("b2", 4, parent="c1")],
    [bid("c1", n=2, names=["b1", "b2"])],
    [bid("c2", n=2, names=["b1", "b2"], parent="c1")],
])
def test_two_members_can_be_reported_together_or_separately_even_without_a_signing(offers):
    result = checked(opening(), nda("c1", count=dict(kind="range", lo=1, hi=3)),
                     *offers, event("process_terminated", t=6))
    process, = result.processes
    assert (process["auction_count_lo"], process["auction_count_hi"], process["auction_met"]) == (2, 3, 1)
    assert live(result)[-1] == (2, 3)


def test_no_auction_without_a_whole_company_offer():
    doc = ledger(opening(), nda(), nda("b2"), event("process_terminated", t=6))
    doc["deal"]["non_whole_scope_note"] = "The process ended without an offer."
    assert validate.validate_ledger(doc).ok
    p, = derive.derive_deal(doc).processes
    assert (p["auction_count_lo"], p["auction_status"], p["estimation_sample"]) == (2, "Not met", 0)
    p, = checked(opening(), nda(), nda("b2"), bid(), event("process_terminated", t=6)).processes
    assert p["auction_met"] == 1


def test_omission_preserves_a_later_explicit_cut_or_a_considered_uninvited_offer():
    start = [opening(), nda(), nda("b2"), bid(), opening(2, 4, ["b1"])]
    explicit = checked(*start, opening(3, 7, ["b1"], excluded_ids=["b2"]), sign(r=3))
    cut, = exits(explicit, "b2")
    assert (cut["date_from"], cut["exit_actor"]) == (day(7), "target")
    approach = bid("b2", 5, 2, uninvited=True)
    for evidence in ("price_feedback", "offer_review"):
        considered = checked(*start, approach, event("other_material_event", "b2", 6, 2, material_kind=evidence), sign())
        assert [(b["participation_status"], b["basis_final_round"], b["price_obs_terms__T1"])
                for b in considered.bids if b["party_id"] == "b2"] == [("live", 0, 1)]
        assert considered.rounds[-1]["admitted_lo"] == 1
        assert [(r["date_from"], r["exit_actor"]) for r in exits(considered, "b2")] == [(day(10), "target")]
    ignored = checked(*start, approach, sign())
    assert [r["date_from"] for r in exits(ignored, "b2")] == [day(4)]


@pytest.mark.parametrize("evidence", ["offer_review", "price_feedback"])
def test_later_consideration_keeps_a_standing_bid_live_without_inviting_it_to_a_new_call(evidence):
    start = [opening(), nda(), nda("b2"), bid(), bid("b2"), opening(2, 4, ["b2"], "selective_request")]
    review = event("other_material_event", "b1", 6, 2, material_kind=evidence)
    result = checked(*start, bid("b2", 5, 2), review, sign())
    assert not exits(result, "b1")
    assert any("continued considering" in flag["message"] and "e8" in flag["message"]
               for flag in result.audit_flags if flag["code"] == "auto_exit.undo_not_invited")
    assert live(result)[-1] == (2, 2)
    assert result.rounds[1]["admitted_lo"] == result.rounds[1]["admitted_hi"] == 1
    assert result.rounds[1]["bids_received_count"] == 1
    cut, = exits(checked(*start, review, sign("b2")), "b1")
    assert (cut["date_from"], cut["exit_actor"]) == (day(10), "target")
    cut, = exits(checked(*start, sign("b2")), "b1")
    assert cut["date_from"] == day(4)


def test_a_later_review_cannot_revive_a_bidder_explicitly_excluded():
    result = checked(
        opening(), nda(), nda("b2"), bid("b2"), opening(2, 4, ["b1"], excluded_ids=["b2"]),
        event("other_material_event", "b2", 6, 2, material_kind="offer_review"), sign(),
    )
    cut, = exits(result, "b2")
    assert cut["date_from"] == day(4)


def test_review_of_a_stale_offer_does_not_excuse_an_unanswered_final_request():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"),
        opening(2, 4, ["b1", "b2"], "first_final_request", "announced_final"), bid("b1", 5, 2),
        opening(3, 6, ["b1"], "selective_request"),
        event("other_material_event", "b2", 7, 3, material_kind="offer_review"), sign(r=3),
    )
    exit_row, = exits(result, "b2")
    assert (exit_row["date_from"], exit_row["exit_actor"]) == (day(6), "bidder")


def test_signed_terms_replace_estimates_and_do_not_inherit_old_package_components():
    for prior in (bid(upfront=dict(kind="range", lo=9, hi=11)), bid(price=9, stock=dict(kind="exact", pct=100)),
                  bid(unpriced_basis="imprecise_words")):
        doc = ledger(opening(), nda(), prior, sign(r=1))
        doc["deal"].update(agreed_upfront_price=10, agreed_stock_pct=0, agreed_cvr_max=2)
        assert validate.validate_ledger(doc).ok
        last = derive.derive_deal(doc).bids[-1]
        assert (last["event_type"], last["upfront_price_kind"], last["price_point"], last["stock_pct"],
                last["all_cash"], last["cvr_value"], last["package_high"], last["T1"]) == (
            "merger_agreement_signed", "point", 10, 0, 1, 2, 12, "Formal",
        )


def test_later_amendment_does_not_reprice_the_original_signing():
    doc = ledger(opening(), nda(), bid(price=10), sign(r=1), bid(t=12, r="post", price=12))
    doc["deal"].update(agreed_upfront_price=12, agreed_stock_pct=0)
    assert validate.validate_ledger(doc).ok
    result = derive.derive_deal(doc)
    assert [(b["price_point"], b["T1"]) for b in result.bids] == [(10, "Informal"), (10, "Formal"), (12, "Formal")]
    assert result.deal["agreed_upfront_price"] == 12


def test_decimal_valuation_multiple_is_not_a_price():
    quote = "The parties discussed an offer."
    for multiple in ("7.7x", "7.7 X", "7.7 times", "7.7×"):
        report = validate.validate_ledger(ledger(opening(), nda(), bid(price=7.7)),
                                          filing_texts=(f"{quote} {multiple} EBITDA implied $11.25 per share.",))
        assert [w.code for w in report.semantic_warnings] == ["bid.price_not_near_quote"]


def test_agreement_selects_one_of_two_alternatives_without_counting_an_upgrade_twice():
    doc = ledger(opening(), nda(), bid(price=10, has_agreement_markup=True),
                 bid(price=12, alternative_to="e3"), sign(r=1))
    doc["deal"].update(agreed_upfront_price=10, agreed_stock_pct=0)
    assert validate.validate_ledger(doc).ok
    result = derive.derive_deal(doc)
    assert [(row["event_type"], row["price_point"]) for row in result.bids
            if row["T1"] == "Formal" and row["price_obs_terms__T1"]] == [("bid", 10)]
    doc["deal"]["agreed_upfront_price"] = 12
    assert [(row["event_type"], row["price_point"]) for row in derive.derive_deal(doc).bids
            if row["T1"] == "Formal" and row["price_obs_terms__T1"]] == [("bid", 10), ("merger_agreement_signed", 12)]


def test_valuation_table_supports_datalink_price_but_not_the_multiple():
    texts = validate.load_filing_texts(spec.REPO_ROOT / "raw_filing/datalink_2016-11-29_DEFM14A.htm")
    for price, expected in ((7.7, ["bid.price_not_near_quote"]), (11.25, [])):
        report = validate.validate_ledger(
            ledger(bid(r="pre", price=price, page="45", quote="Merger consideration 7.7x $ 11.25")), filing_texts=texts,
        )
        assert report.ok and report.quote_stats.matched == 1
        assert [w.code for w in report.semantic_warnings] == expected


def test_signing_sets_the_terms_of_later_confirmations_without_a_second_upgrade():
    doc = ledger(opening(), nda(), bid(price=9), sign(r=1),
                 bid(t=11, r="post", reaffirms_prior=True))
    doc["deal"].update(agreed_upfront_price=10, agreed_stock_pct=0)
    assert validate.validate_ledger(doc).ok
    rows = derive.derive_deal(doc).bids
    assert [(b["price_point"], b["price_obs_terms__T1"]) for b in rows] == [(9, 1), (10, 1), (10, 0)]
    assert rows[2]["same_offer_as"] == "e4"
    repeat = checked(opening(), nda(), bid(price=10), sign(r=1), bid(t=12, r="post", price=10))
    assert [b["price_obs_terms__T1"] for b in repeat.bids] == [1, 1, 0]


def test_original_signing_terms_are_separate_from_the_final_amendment():
    original = sign(r=1, upfront=dict(kind="point", val=10), stock=dict(kind="exact", pct=50),
                    cvr=dict(terms="On approval", max_value=1))
    doc = ledger(opening(), nda(), bid(upfront=dict(kind="range", lo=9, hi=11)), original,
                 bid(t=12, r="post", price=12))
    doc["deal"].update(agreed_upfront_price=12, agreed_stock_pct=0)
    assert validate.validate_ledger(doc).ok
    result = derive.derive_deal(doc)
    assert [(b["sort_date"], b["price_point"], b["stock_pct"], b["cvr_value"], b["package_high"])
            for b in result.bids if b["T1"] == "Formal" and b["price_obs_terms__T1"]] == [
        (day(10), 10, 50, 1, 11), (day(12), 12, 0, None, 12),
    ]
    assert result.processes[0]["whole_bid_count"] == 2


def test_undisclosed_revision_cannot_supply_a_price_or_duplicate_a_formal_agreement_price():
    doc = ledger(opening(), nda(), bid(price=10, has_agreement_markup=True),
                 bid(t=4, unpriced_basis="undisclosed"), sign(r=1))
    assert validate.validate_ledger(doc).ok
    assert not any(b["event_type"] == "merger_agreement_signed" for b in derive.derive_deal(doc).bids)
    doc["deal"].update(agreed_upfront_price=10, agreed_stock_pct=0)
    assert [b["price_point"] for b in derive.derive_deal(doc).bids
            if b["T1"] == "Formal" and b["price_obs_terms__T1"]] == [10]


def test_later_admission_or_explicit_cohort_exclusion_survives_an_earlier_omission():
    result = checked(
        opening(), nda(), nda("b2"), nda("c1", n=2), bid(), opening(2, 4, ["b1"]),
        opening(3, 6, ["b1", "b2"], excluded_ids=["c1"]), admission("b2", 6, 3),
        bid("b2", 7, 3), sign(r=3),
    )
    assert [(r["exit_actor"], r["date_from"], r["count_lo"]) for r in exits(result, "c1")] == [
        ("target", day(6), 2),
    ]
    assert [(r["exit_actor"], r["date_from"]) for r in exits(result, "b2")] == [("target", day(10))]
    assert result.rounds[-1]["admitted_lo"] == 2


def test_selecting_a_negotiator_does_not_date_a_silent_signers_departure():
    start = [opening(), nda(), nda("b2"), bid(), opening(2, 4, ["b1"], "definitive_negotiation")]
    at_signing = checked(*start, sign())
    locked = checked(*start, event("exclusivity_changed", "b1", 7, 2, exclusivity_action="granted"), sign())
    assert [(r["date_from"], r["exit_actor"], r["inferred_basis"]) for s in (at_signing, locked)
            for r in exits(s, "b2")] == [
        (day(10), "bidder", "no_current_bid"), (day(7), "target", "rival_exclusivity"),
    ]
    assert at_signing.rounds[-1]["admitted_lo"] == 1


def test_failed_auction_and_late_offer_do_not_qualify_the_signed_process():
    result = checked(
        nda("b1", 1, "pre"), bid("b2", 2, "pre"),
        event("process_terminated", t=3, r="pre"), event("process_restarted", t=120, r="pre", process=2),
        opening(1, 121, process=2), nda("b3", 122, process=2), nda("b4", 122, process=2),
        sign("b3", 124, 1, process=2), bid("b3", 125, "post", price=12, process=2),
    )
    assert [(p["auction_count_lo"], p["auction_met"]) for p in result.processes] == [(2, 1), (2, 0)]
    assert (result.deal["any_process_auction_met"], result.deal["estimation_sample"]) == (1, 0)


def test_signing_keeps_the_executed_mix_without_repeating_a_formal_price():
    doc = ledger(opening(), nda(), bid(stock=dict(kind="exact", pct=100), has_agreement_markup=True), sign(r=1))
    doc["deal"].update(agreed_upfront_price=10, agreed_stock_pct=0)
    result = derive.derive_deal(doc)
    assert [(b["price_point"], b["stock_pct"]) for b in result.bids if b["price_obs_terms__T1"]] == [(10, 100)]
    signed = result.events[-1]
    assert (signed["price_point"], signed["stock_pct"], signed["same_offer_as"]) == (10, 0, "")


def test_signing_without_known_original_price_cannot_borrow_a_later_amendment():
    doc = ledger(opening(), nda(), bid(upfront=dict(kind="range", lo=9, hi=11)), sign(r=1),
                 bid(t=12, r="post", price=12))
    doc["deal"].update(agreed_upfront_price=12, agreed_stock_pct=0)
    assert validate.validate_ledger(doc).ok
    assert [(b["sort_date"], b["price_point"]) for b in derive.derive_deal(doc).bids] == [
        (day(3), None), (day(12), 12),
    ]
    signing = doc["events"][3]
    signing["upfront"] = dict(kind="range", lo=9, hi=11)
    assert not validate.validate_ledger(doc).ok
    signing.update(upfront=dict(kind="point", val=10), partial_signing=True)
    assert not validate.validate_ledger(doc).ok


def test_esterline_requested_confirmation_upgrades_the_returning_price_once():
    result = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"),
        opening(2, 4, ["b1", "b2"], "first_final_request", "announced_final"),
        bid(t=5, r=2, price=120.50), bid("b2", 5, 2, price=118), event("dropped_by_target", "b2", 6, 2),
        event("re_entered", "b2", 6, 2), bid("b2", 6, 2, price=120, uninvited=True),
        admission("b2", 6, 2, quote="They asked whether the increased price was its best and final offer."),
        bid("b2", 6, 2, reaffirms_prior=True), bid(t=6, r=2, price=122.50), sign(t=6),
    )
    assert [(r["T1"], r["price_obs_terms__T1"]) for r in result.bids if r["price_point"] == 120] == [
        ("Informal", 1), ("Formal", 1),
    ]
    assert result.rounds[1]["bidders_bid_lo"] == 2


def test_final_round_feedback_without_readmission_leaves_a_returning_offer_informal():
    result = checked(
        opening(), nda(), bid(), opening(2, 4, ["b1"], "first_final_request", "announced_final"),
        event("withdrew", "b1", 5, 2), event("re_entered", "b1", 6, 2),
        bid(t=6, r=2, uninvited=True, upfront=dict(kind="range", lo=8, hi=10)),
        event("other_material_event", "b1", 7, 2, material_kind="price_feedback"),
        bid(t=8, r=2, price=9, uninvited=True), sign(),
    )
    assert [(b["basis_final_round"], b["T1"]) for b in result.bids if b["event_type"] == "bid"][-2:] == [
        (0, "Informal"), (0, "Informal"),
    ]


def test_only_the_considered_subset_survives_an_omitted_cohort_invitation():
    start = [opening(), nda(), nda("c1", n=3), bid(),
             opening(2, 4, ["b1"], "first_final_request", "announced_final"),
             bid("c2", 5, 2, n=2, parent="c1", uninvited=True)]
    considered = checked(*start, event("other_material_event", "c2", 6, 2, material_kind="offer_review"), sign())
    assert [(r["party_id"], r["exit_actor"], r["count_lo"], r["date_from"])
            for r in considered.participation if r["exit_actor"]] == [
        ("c1", "bidder", 1, day(4)), ("c2", "target", 2, day(10)),
    ]
    assert considered.rounds[-1]["admitted_lo"] == 1
    ignored = checked(*start, sign())
    assert [(r["count_lo"], r["date_from"]) for r in exits(ignored, "c1")] == [(3, day(4))]
    assert [(b["participation_status"], b["price_obs_terms__T1"], b["basis_final_round"])
            for result in (considered, ignored) for b in result.bids if b["party_id"] == "c2"] == [
        ("live", 1, 0), ("exited", 0, 0),
    ]


def test_stock_agreement_with_no_stated_base_cannot_borrow_an_earlier_cash_price():
    for offer in (bid(price=10), bid(unpriced_basis="undisclosed")):
        doc = ledger(opening(), nda(), offer, sign(r=1))
        doc["deal"].update(agreed_consideration="Fixed exchange ratio plus a contingent payment.",
                           agreed_stock_pct=100, agreed_cvr_max=2)
        assert validate.validate_ledger(doc).ok
        result = derive.derive_deal(doc)
        signed = result.events[-1]
        assert (signed["price_point"], signed["stock_pct"], signed["cvr_value"]) == (None, 100, 2)
        assert [b["event_type"] for b in result.bids] == ["bid"]
