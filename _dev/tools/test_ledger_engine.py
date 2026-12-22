"""Focused invariant and regression tests for the ledger validation, derivation, store, and projection engine."""

import csv
import datetime as dt
import hashlib
import io
import json
import re
import sqlite3

import openpyxl
import pytest

from ledger import derive, project, spec, store, validate

EXPECTED_SCHEMA_SHA256 = "8e1126df2417386c7b36e283e953b4e0ecc8e11722b7de34dc59da17fbe35c06"


def day(n):
    return (dt.date(2019, 1, 1) + dt.timedelta(days=n - 1)).isoformat()


def event(kind, party="target", t=1, r=1, *, n=None, names=(), parent=None, process=1, **values):
    row = dict(event_type=kind, party_id=party, process_id=f"p{process}",
               page="3", quote="The parties discussed an offer.", note="Illustrative communication.")
    row["round_id" if isinstance(r, int) else "stage"] = f"r{r}" if isinstance(r, int) else r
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
                 finality=finality or ("inferred_final" if trigger == "definitive_negotiation" else "not_final"), **values)


def nda(party="b1", t=2, r=1, **values):
    return event("nda_signed", party, t, r, **values)


def bid(party="b1", t=3, r=1, *, price=10, conditions=None, **values):
    terms = dict.fromkeys(("due_diligence", "financing", "regulatory", "exclusivity"), "not_stated") | (conditions or {})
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


def ledger(*events, deal_extra=None):
    parties = sorted(set(re.findall(r'"([bc]\d+)"', json.dumps(events))))
    processes = [dict(id="p1", process_num=1)]
    if any(e["process_id"] == "p2" for e in events):
        processes.append(dict(id="p2", process_num=2, restart_basis="reported_termination"))
    deal = dict(slug="example", filing_date="2020-12-01", target_name="Example", filing_type="DEFM14A",
                account="Several buyers discussed a sale.", agreed_consideration="Not reported.", background_pages="3")
    if deal_extra:
        deal.update(deal_extra)
    return dict(schema_version=spec.SCHEMA_VERSION, deal=deal, processes=processes,
                parties=[dict(id=p, name=f"Buyer {p}", role="cohort" if p[0] == "c" else "bidder",
                              bidder_type="financial") for p in parties],
                events=[dict(row, id=f"e{i}") for i, row in enumerate(events, 1)], questions=[])


def checked(*events, deal_extra=None):
    doc = ledger(*events, deal_extra=deal_extra)
    report = validate.validate_ledger(doc)
    assert report.ok, report.mechanical_errors
    result = derive.derive_deal(doc)
    assert not result.blockers, result.blockers
    return result


def exits(result, party):
    return [r for r in result.participation if r["party_id"] == party and r["event_type"] in spec.EXIT_EVENT_TYPES]


def live(result):
    return [(r["live_lo"], r["live_hi"]) for r in result.bids if r["event_type"] == "bid"]


# ── 1. Schema contract & Validator (incl. Bugs D & E) ────────────────────────


def test_schema_sha256_is_byte_identical_and_all_enums_described():
    assert spec.schema_sha256() == EXPECTED_SCHEMA_SHA256
    schema = spec.build_json_schema()
    missing = [
        f"{d}.{p}" for d, obj in schema["$defs"].items()
        for p, prop in obj.get("properties", {}).items()
        if "enum" in prop and not prop.get("description")
    ]
    assert not missing
    guide = (spec.REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md").read_text(encoding="utf-8")
    assert spec.INSTRUCTION_VERSION == "v2.4" and spec.instruction_compatible(guide)


@pytest.mark.parametrize("bad", [
    opening(trigger="first_final_request", finality="not_final"),
    opening(invited=["b1"], trigger="definitive_negotiation", finality="not_final"),
    opening(finality="inferred_final"), opening(trigger="inferred_opening"),
    opening(2, 2, trigger="competitive_outreach"), opening(2, 2, trigger="single_bidder_launch"),
    event("bid_announced", "c1", 4), bid("target"),
    bid(stock=dict(kind="exact", pct=33.333)), bid(stock=dict(kind="range", lo=33.33, hi=50)),
])
def test_generated_schema_rejects_impossible_combinations(bad):
    schema = spec.build_json_schema()
    assert not validate._check_schema(dict(bad, id="e1"), schema["$defs"]["event"], schema["$defs"], "$", None)


def test_bug_d_long_note_warns_without_blocking_and_misplaced_terms_still_error():
    doc = ledger(
        opening(), nda(), bid(),
        event("other_material_event", "b1", 4, material_kind="process_request", has_agreement_markup=True,
              note="word " * 52),
        sign(r=1, conditions=bid()["conditions"], note="word " * 60),
    )
    report = validate.validate_ledger(doc)
    assert [(w.code, w.event_id) for w in report.semantic_warnings] == [
        ("note.word_count", "e4"), ("note.word_count", "e5"),
    ]
    assert {(e["code"], e["path"]) for e in report.to_mechanical_errors_dict()["errors"]} == {
        ("event.payload_forbidden_for_type", "events[3].has_agreement_markup"),
        ("event.payload_forbidden_for_type", "events[4].conditions"),
    }
    clean = ledger(opening(), nda(), bid(), sign(r=1, note="word " * 52))
    r_clean = validate.validate_ledger(clean)
    assert r_clean.ok and [(w.code, w.event_id) for w in r_clean.semantic_warnings] == [("note.word_count", "e4")]
    assert not derive.derive_deal(clean).blockers


def test_bug_e_signing_price_exempt_when_matching_agreed_price():
    text = "The parties discussed an offer. On May 10, the board executed the definitive merger agreement."
    doc = ledger(opening(), nda(), bid(price=10),
                 sign(t=5, r=1, upfront=dict(kind="point", val=12), quote="board executed the definitive merger agreement"),
                 deal_extra={"agreed_upfront_price": 12})
    report = validate.validate_ledger(doc, filing_texts=(text,))
    assert report.ok and [w.code for w in report.semantic_warnings if w.event_id == "e4"] == []
    doc["events"][3]["upfront"]["val"] = 13
    warned = validate.validate_ledger(doc, filing_texts=(text,))
    assert [w.code for w in warned.semantic_warnings if w.event_id == "e4"] == ["bid.price_not_near_quote"]


def test_price_near_quote_endpoints_multiples_and_following_sentence():
    # Range endpoints must appear near the same passage; multiples (7.7x) are not prices; following sentence counts.
    doc = ledger(opening(), nda(), bid(upfront=dict(kind="range", lo=10, hi=11.5)))
    q = doc["events"][-1]["quote"]
    bad_text = f"{q} $10.00 to $111.50, an 11.5% premium." + " filler" * 120 + f" {q} offered $11.50 per share ($10 million fee)."
    assert [w.code for w in validate.validate_ledger(doc, filing_texts=(bad_text,)).semantic_warnings] == ["bid.price_not_near_quote"]
    assert not validate.validate_ledger(doc, filing_texts=(bad_text + " Range starts at $10.",)).semantic_warnings

    table_snippet = "Valuation summary: Merger consideration 7.7x $ 11.25 per share."
    for price, expected in ((7.7, ["bid.price_not_near_quote"]), (11.25, [])):
        d = ledger(bid(r="pre", price=price, quote="Merger consideration 7.7x $ 11.25"))
        r = validate.validate_ledger(d, filing_texts=(table_snippet,))
        assert r.ok and [w.code for w in r.semantic_warnings] == expected

    next_sentence = "Buyer submitted an LOI to acquire the Company for $21.15 per share. The consideration comprised $20.02 cash."
    for price, expected in ((20.02, []), (9.99, ["bid.price_not_near_quote"])):
        d = ledger(bid(r="pre", price=price, quote="Buyer submitted an LOI to acquire the Company for $21.15 per share"))
        assert [w.code for w in validate.validate_ledger(d, filing_texts=(next_sentence,)).semantic_warnings] == expected


def test_validator_catches_structural_errors_and_timing_warnings():
    # Unsupported exit + independent error, missing cohort size, excess departures, restart lapse, quote citation.
    doc = ledger(opening(), nda("c1"), event("withdrew", "c1", 3))
    assert any(e.code == "count.required" for e in validate.validate_ledger(doc).mechanical_errors)

    doc2 = ledger(opening(), nda(), event("withdrew", "b1", 3), event("withdrew", "b1", 4),
                  bid("b2", 5, quote="An offer was made (p. 24)"))
    r2 = validate.validate_ledger(doc2)
    assert any(e.code == "block.duplicate_exit" for e in r2.mechanical_errors)
    assert any(w.code == "quote.page_citation" for w in r2.semantic_warnings)

    doc3 = ledger(opening(), nda(), event("withdrew", "b1", 3), event("bidder_interest", "b2", 50, "pre", process=2),
                  event("process_restarted", t=120, r="pre", process=2, inferred=True),
                  opening(1, 121, process=2) | {"round_id": "r2"}, bid("b2", 122, 2, process=2))
    doc3["processes"][1].update(restart_basis="lapse_inferred", last_acquirer_contact_date=day(3))
    assert ("process.lapse_under_90_days", "e4") in [(e.code, e.event_id) for e in validate.validate_ledger(doc3).mechanical_errors]

    doc4 = ledger(opening(), nda(), event("contact", "b2", (3, None)), request(42, 43), bid(t=42),
                  event("other_material_event", "b1", 44, material_kind="preferred_bidder"))
    warn_codes = {w.code for w in validate.validate_ledger(doc4).semantic_warnings}
    assert {"round.deadline_set_gap_30d", "round.exclusivity_without_final_round"} <= warn_codes

    # Whole-company signing in stage="pre" must error; partial signing in stage="pre" is allowed.
    doc_pre = ledger(nda(), sign(t=3, r="pre"))
    assert any(e.code == "round.signing_in_pre" for e in validate.validate_ledger(doc_pre).mechanical_errors)
    doc_partial = ledger(nda(), sign(t=3, r="pre", partial_signing=True))
    assert not any(e.code == "round.signing_in_pre" for e in validate.validate_ledger(doc_partial).mechanical_errors)


def test_reader_is_told_about_activity_after_its_own_recorded_departure():
    def codes(*events):
        return {e.code for e in validate.validate_ledger(ledger(*events)).mechanical_errors}

    left = [opening(), nda(), event("withdrew", "b1", 3)]
    assert "block.bid_after_exit" in codes(*left, bid(t=4))
    assert not codes(*left, event("re_entered", "b1", 4), bid(t=5))
    assert "block.reentry_without_exit" in codes(opening(), nda(), event("re_entered", "b1", 3), bid(t=4))
    # The program inferred this departure, so the reader has nothing to repair.
    inferred = [opening(), nda(), nda("b2"), request(3, 5), bid("b2", 5), reached(5), bid("b1", 7)]
    assert "block.bid_after_exit" in {f["code"] for f in derive.derive_deal(ledger(*inferred)).blockers}
    assert "block.bid_after_exit" not in codes(*inferred)


def test_schema_error_names_the_choices_and_does_not_hide_an_invented_quote():
    doc = ledger(opening(), nda(), bid())
    del doc["events"][1]["date"]
    doc["events"][2]["quote"] = "words the filing never used"
    errors = validate.validate_ledger(doc, filing_texts=("The parties discussed an offer.",)).mechanical_errors
    assert {e.code for e in errors} == {"schema.constraint", "quote.not_found"}
    assert any("Give exactly one of" in e.message and "date" in e.message for e in errors)


def test_invisible_characters_do_not_break_quotes_or_the_excel_export():
    assert validate.quote_in_filing("The parties discussed", (spec.normalize_contiguous("The\u200b parties\ufeff discussed"),))
    doc = ledger(opening(), nda(note="A form\x0cfeed"), bid(), sign(r=1))
    assert project.project_xlsx_bytes(doc)


# ── 2. Participation, Silent Exits & Consortium Mechanics (Bugs A, B, C) ─────


def test_synthesize_exits_is_idempotent():
    doc = ledger(opening(), nda(), nda("b2"), request(3, 5), bid(t=4), reached(5), opening(2, 6, ["b1"]), sign())
    first = derive.synthesize_exits(doc, "example").events
    assert derive.synthesize_exits(dict(doc, events=first), "example").events == first


def test_bug_a_consortium_merge_and_joint_bids_prevent_false_missed_deadline_exit():
    # Party b4 misses solo deadline ONLY because it merged into consortium b14 with b2 and bid jointly.
    result = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"),
        request(3, 5), bid("b1", 5), bid("b2", 5), bid("b4", 5), reached(5),
        opening(2, 6, ["b1", "b2", "b4"]),
        request(6, 8, r=2), bid("b1", 8, 2), bid("b2", 8, 2), reached(8, r=2),
        event("bidding_group_changed", "b14", 9, 2,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        bid("b14", 10, 2, price=15),
        event("other_material_event", "b14", 11, 2, material_kind="price_feedback"),
        sign("b1", 12, 2),
    )
    assert not any(e["inferred_basis"] == "missed_deadline" for e in exits(result, "b4"))
    assert not any(f["code"] == "block.bid_after_exit" for f in result.audit_flags)
    # Also verify wording fix: bidder exit uses "exited", target exclusion uses "excluded".
    doc_post = ledger(opening(), nda(), event("withdrew", "b1", 3), bid("b1", 4),
                      nda("b2"), event("dropped_by_target", "b2", 3), bid("b2", 4))
    msgs = {f["party_id"]: f["message"] for f in derive.derive_deal(doc_post).audit_flags if f["code"] == "block.bid_after_exit"}
    assert "exited" in msgs["b1"] and "excluded" in msgs["b2"]

    # member_left: if b4 misses deadline, merges into b14, then leaves (to=['b2']), b2's later bid must NOT keep b4 alive.
    left = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"),
        request(3, 5), bid("b1", 5), bid("b2", 5), reached(5),
        event("bidding_group_changed", "b14", 6,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        event("bidding_group_changed", "b2", 7,
              group_change=dict(action="member_left", from_party_ids=["b14"], to_party_ids=["b2"])),
        bid("b2", 8, price=15), sign("b2", 9, 1),
    )
    assert [e["inferred_basis"] for e in exits(left, "b4")] == ["missed_deadline"]
    assert not left.blockers


def test_bug_b_consortium_split_restores_only_contributing_live_members():
    # Case 1: b4 already withdrew before b2+b4 are listed in a merge into b14 -> split must NOT resurrect b4.
    r1 = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"),
        event("withdrew", "b4", 3),
        event("bidding_group_changed", "b14", 4,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        bid("b14", 5, price=11),
        event("bidding_group_changed", "b2", 6,
              group_change=dict(action="split", from_party_ids=["b14"], to_party_ids=["b2", "b4"])),
        bid("b1", 7, price=12), sign("b1", 8, 1),
    )
    assert [e["event_id"] for e in exits(r1, "b4")] == ["e5"]
    assert live(r1) == [(2, 2), (2, 2)]

    # Case 2: Both b2 and b4 are live when merging into b14 -> split cleanly restores both live members (net 0).
    r2 = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"),
        event("bidding_group_changed", "b14", 3,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        bid("b14", 4, price=11),
        event("bidding_group_changed", "b2", 5,
              group_change=dict(action="split", from_party_ids=["b14"], to_party_ids=["b2", "b4"])),
        bid("b1", 6, price=12), sign("b1", 7, 1),
    )
    assert live(r2) == [(2, 2), (3, 3)]

    # Case 3: member_left drops departed b4 so neither a later merge/split nor b4 re-entering to win conflates b2 with b4.
    r3 = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"), nda("b5"),
        event("bidding_group_changed", "b14", 3,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        event("bidding_group_changed", "b2", 4,
              group_change=dict(action="member_left", from_party_ids=["b14"], to_party_ids=["b2"])),
        event("bidding_group_changed", "b16", 5,
              group_change=dict(action="merge", from_party_ids=["b2", "b5"], to_party_ids=["b16"])),
        event("bidding_group_changed", "b2", 6,
              group_change=dict(action="split", from_party_ids=["b16"], to_party_ids=["b2", "b4", "b5"])),
        bid("b1", 7, price=12), sign("b1", 8, 1),
    )
    assert live(r3) == [(3, 3)] and not r3.blockers
    r3b = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"),
        event("bidding_group_changed", "b14", 3,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        event("bidding_group_changed", "b2", 4,
              group_change=dict(action="member_left", from_party_ids=["b14"], to_party_ids=["b2"])),
        event("re_entered", "b4", 5), bid("b4", 6, price=15), sign("b4", 7, 1),
    )
    assert not r3b.blockers and [e["inferred_basis"] for e in exits(r3b, "b2")] == ["no_current_bid"]

    # Case 4: Multi-hop merge+split restores intermediate consortium b14 and remembers its live sub-members only.
    r4 = checked(
        opening(), nda("b1"), nda("b2"), nda("b4"), nda("b5"),
        event("withdrew", "b4", 3),
        event("bidding_group_changed", "b14", 4,
              group_change=dict(action="merge", from_party_ids=["b2", "b4"], to_party_ids=["b14"])),
        event("bidding_group_changed", "b15", 5,
              group_change=dict(action="merge", from_party_ids=["b14", "b5"], to_party_ids=["b15"])),
        event("bidding_group_changed", "b14", 6,
              group_change=dict(action="split", from_party_ids=["b15"], to_party_ids=["b14", "b5"])),
        bid("b14", 7, price=12),
        event("bidding_group_changed", "b2", 8,
              group_change=dict(action="split", from_party_ids=["b14"], to_party_ids=["b2", "b4"])),
        bid("b2", 9, price=13), sign("b2", 10, 1),
    )
    assert not r4.blockers and live(r4) == [(3, 3), (3, 3)]
    assert [e["event_id"] for e in exits(r4, "b4")] == ["e6"]

    # Case 5: split sibling-ancestry isolation (deadlines.py link_group_member):
    # b1 from c1 and b2 from c2 merge into b12 then split; a deadline to c1 binds b1 only, not b2.
    r5 = checked(
        opening(), nda("c1", n=2), nda("c2", n=2),
        bid("b1", 2, parent="c1"), bid("b2", 2, parent="c2"),
        event("bidding_group_changed", "b12", 3,
              group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=["b12"])),
        event("bidding_group_changed", "b1", 4,
              group_change=dict(action="split", from_party_ids=["b12"], to_party_ids=["b1", "b2"])),
        request(5, 7, recipient_party_ids=["c1"]),
        reached(7, request_id="e8"),
        bid("b2", 8, price=15), sign("b2", 9, 1),
    )
    assert [e["inferred_basis"] for e in exits(r5, "b1")] == ["missed_deadline"]
    assert not any(e["inferred_basis"] == "missed_deadline" for e in exits(r5, "b2"))
    assert not r5.blockers


def test_bug_c_r2_admitted_excludes_late_denovo_and_reentered_entrants():
    # De-novo NDA during r2 (AS&E pattern) and post-exclusion re_entered during r2 (Apollo pattern) do not inflate r2.admitted.
    res = checked(
        opening(), nda("b1"), nda("b2"), nda("b3"), bid("b1", 3), bid("b2", 3),
        event("dropped_by_target", "b3", 4),
        opening(2, 5, ["b1", "b2"]),
        nda("b4", 6, 2),                  # de-novo mid-round entrant
        event("re_entered", "b3", 7, 2),  # post-exclusion re-entry
        bid("b1", 8, 2), bid("b4", 8, 2), sign("b1", 9, 2),
    )
    r2 = res.rounds[1]
    assert (r2["admitted_lo"], r2["admitted_hi"]) == (2, 2)
    assert (res.bids[-2]["live_lo"], res.bids[-2]["live_hi"]) == (4, 4)


def test_cohort_attrition_pooled_subsets_and_conservation():
    # Pooled cohorts (from_cohorts=["c1", "c2"]) share bids and exits accurately.
    res = checked(
        opening(), nda("c1", n=11), nda("c2", n=14), request(),
        reached(5, "extended_late_bid", request_id="e4"),
        bid("c3", (5, 6), n=9, from_cohorts=["c1", "c2"], request_id="e4", upfront=dict(kind="range", lo=17.93, hi=26.50)),
        opening(2, 6, ["c4"]), event("dropped_by_target", "c3", 6, n=2), admission("c4", 6, n=7, parent="c3"),
    )
    r1, r2 = res.rounds
    assert (r1["admitted_lo"], r1["bids_received_count"], r2["admitted_lo"]) == (25, 9, 7)
    assert [(r["count_lo"], r["exit__inferred_as_dropout"], r["exit__inferred_as_censoring"])
            for r in res.participation if r["exit_actor"]] == [
        (16, "dropout", "censored"), (2, "target_exclusion", "target_exclusion"),
    ]


@pytest.mark.parametrize("subset,repeat", [("c1", False), ("c2", True), ("c2", False)])
@pytest.mark.parametrize("total,advanced", [(3, 1), (6, 4)])
def test_cohort_admission_then_departure_never_creates_phantom_members(subset, repeat, total, advanced):
    res = checked(
        opening(), nda(), nda("c1", n=total), opening(2, 3, ["b1"]),
        admission(subset, 3, n=advanced, parent="c1" if subset == "c2" else None),
        event("withdrew", subset, 5, 2, n=advanced, parent="c1" if repeat else None),
        bid(t=6, r=2), sign(),
    )
    assert live(res) == [(1, 1)]
    assert not any(r["inferred_basis"] == "open_at_signing" for r in res.participation)


def test_cohort_overlap_bounds_disjoint_subsets_and_scope_pivot():
    r_overlap = checked(opening(), nda("c1", n=6), bid("c1", n=3), bid("b1", 4, parent="c1"))
    assert (r_overlap.rounds[0]["bidders_bid_lo"], r_overlap.rounds[0]["bidders_bid_hi"]) == (3, 4)

    r_disjoint = checked(opening(), nda(), nda("c1", n=5), opening(2, 3, ["b1"]),
                         admission("c2", 3, n=2, parent="c1"), bid(t=4, r=2),
                         event("withdrew", "c3", 5, 1, n=2, parent="c1"), bid(t=6, r=2), sign())
    assert live(r_disjoint) == [(5, 5), (3, 3)]

    r_pivot = checked(opening(), nda(), nda("b2"),
                      event("withdrew", "b2", 3, scope_pivot_partial=True),
                      event("other_scope_bid", "b2", 3, other_scope=dict(scope="division", consideration="$5M"),
                            stock=dict(kind="exact", pct=0), conditions=bid()["conditions"]),
                      bid(t=4), sign(t=5, r=1))
    assert live(r_pivot) == [(1, 1)] and len(exits(r_pivot, "b2")) == 1


@pytest.mark.parametrize("kind", ["withdrew", "did_not_submit", "dropped_by_target"])
def test_silent_exits_respect_exclusivity_censoring_and_reentry_boundaries(kind):
    # Exclusivity grant closes non-exclusive rival once; later explicit departure does not double-close.
    res = checked(
        opening(), nda(), nda("b2"), opening(2, 4, ["b1"], "definitive_negotiation"),
        event("exclusivity_changed", "b1", 4, 2, exclusivity_action="granted"),
        event(kind, "b2", 6, 2), bid(t=7, r=2), sign(),
    )
    assert len(exits(res, "b2")) == 1

    # Re-entry starts a fresh spell and does not inherit prior-spell bids for exit.target_without_bid.
    r_re = checked(
        opening(), nda(), nda("b2"), bid(), bid("b2"), event("withdrew", "b2", 4),
        event("re_entered", "b2", 5), admission("b2", 6, 1),
        event("not_selected_at_signing", "b2", 10, inferred=True, inferred_basis="open_at_signing",
              exit_reason="terms_or_process"), sign(r=1),
    )
    assert [f["party_id"] for f in r_re.audit_flags if f["code"] == "exit.target_without_bid"] == ["b2"]

    # Deadlines: directly addressed request, late acceptance, and unanswered final request -> bidder dropout (C1) / censored (C2).
    r_dl = checked(
        opening(), nda(), nda("b2"), request(2, 5, recipient_party_ids=["b1", "b2"]),
        bid("b1", 4, request_id="e4"), reached(5, request_id="e4"), sign("b1", 7, 1),
    )
    b2_exit, = exits(r_dl, "b2")
    assert (b2_exit["inferred_basis"], b2_exit["exit__inferred_as_dropout"], b2_exit["exit__inferred_as_censoring"]) == (
        "missed_deadline", "dropout", "censored",
    )


# ── 3. Bid Formality, Pricing, Upgrades & Auction Screen ─────────────────────


def test_bid_formality_upgrades_reaffirmations_and_signing_terms():
    # Markup with contingent financing -> T1 Informal, T1_alone Formal; reaffirmation stays Informal; signing formalizes once.
    res = checked(
        opening(), nda(), bid(has_agreement_markup=True, conditions=dict(financing="contingent")),
        bid(t=4, reaffirms_prior=True), sign(t=5, r=1),
    )
    assert [(b["T1"], b["price_obs_terms__T1"], b["T1_alone"], b["price_obs_terms__T1_alone"]) for b in res.bids] == [
        ("Informal", 1, "Informal", 1), ("Informal", 0, "Formal", 1), ("Formal", 1, "Formal", 0),
    ]
    # Excel projection matches the exact same formal-observation columns.
    book = openpyxl.load_workbook(io.BytesIO(project.project_xlsx_bytes(res)), read_only=True)
    rows = book["Deal ledger"].values
    headers = next(rows)
    cols = ("T1", "T1 price observation", "T1_alone", "T1_alone price observation")
    assert [tuple(r[headers.index(c)] for c in cols) for r in rows][-2:] == [
        ("Informal", 0, "Formal", 1), ("Formal", 1, "Formal", 0),
    ]
    book.close()

    # Signing price supersedes earlier estimate and does not borrow later amendments or stale cash prices.
    doc = ledger(
        opening(), nda(), bid(price=9.5), sign(t=5, r=1, upfront=dict(kind="point", val=10)),
        bid(t=6, r="post", reaffirms_prior=True),
        deal_extra={"agreed_upfront_price": 10, "agreed_stock_pct": 0},
    )
    bids = derive.derive_deal(doc).bids
    assert [(b["event_type"], b["price_point"], b["T1"], b["price_obs_new__T1"]) for b in bids] == [
        ("bid", 9.5, "Informal", 1), ("merger_agreement_signed", 10, "Formal", 1), ("bid", 10, "Formal", 0),
    ]


def test_auction_screen_requires_two_whole_company_bidders_before_signing():
    single = checked(opening(trigger="single_bidder_launch"), nda(), bid(), sign(r=1))
    assert single.processes[0]["auction_screen"].startswith("Not met") and not single.deal["estimation_sample"]
    dual = checked(opening(), nda(), nda("b2"), bid(), bid("b2"), sign(r=1))
    assert dual.processes[0]["auction_screen"].startswith("Met") and dual.deal["estimation_sample"] == 1


# ── 4. Store Compilation, SQLite Views & Source Verification ─────────────────


def test_store_verifies_filing_and_populates_sqlite_views_and_csv(tmp_path):
    src = tmp_path / "runs" / "case" / "example.json"
    src.parent.mkdir(parents=True)
    doc = ledger(opening(), nda(), nda("b2"), bid(conditions={"third_party_condition": True}),
                 bid("b2"), event("withdrew", "b2", 5), sign(t=6, r=1))
    doc["deal"]["slug"] = " "
    src.write_text(json.dumps(doc), encoding="utf-8")

    root = tmp_path / "raw_filing"
    filing = root / "example" / "d821011ddefm14a.HTM"
    filing.parent.mkdir(parents=True)
    filing.write_bytes(b"<html><body>The parties discussed an offer.</body></html>")
    digest = hashlib.sha256(filing.read_bytes()).hexdigest()
    (root / "MANIFEST.csv").write_text(
        f"deal,file,document,date_filed,sha256\nexample,example_2020-12-01_DEFM14A.htm,{filing.name},2020-12-01, {digest.upper()} \n",
        encoding="utf-8",
    )

    out = tmp_path / "output"
    manifest = store.build_store([src], out, filings_roots=[root])
    assert not manifest["blocked_deals"]
    assert [row["filing_sha256"] for row in manifest["inputs"]] == [digest]
    with sqlite3.connect(out / "deals.sqlite") as db:
        for view in store.ESTIMATION_VIEWS:
            ids = db.execute(f"SELECT event_id FROM {view} ORDER BY event_id").fetchall()
            assert ids == ([("e4",), ("e5",), ("e7",)] if "bids" in view else [("e6",)])
        assert db.execute("SELECT event_id FROM v_estimation_bids_t1 WHERE third_party_condition = 'Y'").fetchall() == [("e4",)]
        rows = db.execute("SELECT event_id,live_lo,live_hi FROM bids ORDER BY event_id").fetchall()

    with (out / "bids.csv").open(newline="", encoding="utf-8") as fh:
        csv_rows = sorted(
            ((r["event_id"], int(r["live_lo"]), int(r["live_hi"])) for r in csv.DictReader(fh)),
            key=lambda r: r[0],
        )
    assert csv_rows == rows == [("e4", 2, 2), ("e5", 2, 2), ("e7", 1, 1)]

    # Plain-text submission filenames resolve cleanly through MANIFEST.csv; tampering blocks ingestion.
    txt_root = tmp_path / "txt_filing"
    txt_filing = txt_root / "example" / "submission.txt"
    txt_filing.parent.mkdir(parents=True)
    txt_filing.write_bytes(filing.read_bytes())
    (txt_root / "MANIFEST.csv").write_text(
        f"deal,file,document,date_filed,sha256\nexample,example_2020-12-01_DEFM14A.htm,submission.txt,2020-12-01,{digest}\n",
        encoding="utf-8",
    )
    used, = store.build_store([src], tmp_path / "txt", filings_roots=[txt_root])["inputs"]
    assert used["filing"] == str(txt_filing) and used["filing_sha256"] == digest

    filing.write_bytes(filing.read_bytes() + b"<!-- tampered -->")
    blocked = store.build_store([src], tmp_path / "blocked", filings_roots=[root])
    assert blocked["blocked_deals"][0]["reason"] == "unverified_source" and blocked["row_counts"]["deals"] == 0


# ── 5. December 20 Rulings & Pre-Merge Regressions ───────────────────────────


def test_decision_1_and_bug_4_only_heavy_hurdles_carry_and_merge_expiry_holds():
    # Ordinary incomplete diligence does not carry onto later silent formal offers;
    # a dated 2-week diligence need merged with short diligence still expires on diligence_until.
    merge = event("bidding_group_changed", "b3", 5, group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=["b3"]))
    two_wk = dict(due_diligence="incomplete", diligence_2wk_plus=True, diligence_until=day(10))
    short = dict(due_diligence="incomplete")
    r_short = checked(
        opening(), nda(), nda("b2"), bid("b1", 3, conditions=short),
        opening(2, 10, ["b1", "b2"], "first_final_request", "announced_final"),
        bid("b1", 12, 2, price=12), sign("b1", 15, 2),
    )
    final_b1 = [b for b in r_short.bids if b["event_id"] == "e6"][0]
    assert final_b1["T1"] == "Formal" and final_b1["T1u"] == "Formal" and final_b1["conditions"] == "None"

    r_merge = checked(
        opening(), nda(), nda("b2"), bid("b1", 3, conditions=two_wk), bid("b2", 3, conditions=short),
        merge, opening(2, 15, ["b3"], "first_final_request", "announced_final"),
        bid("b3", 20, 2, price=12), sign("b3", 25, 2),
    )
    b3_bid = [b for b in r_merge.bids if b["party_id"] == "b3" and b["event_type"] == "bid"][0]
    assert b3_bid["T1"] == "Formal" and b3_bid["T1u"] == "Formal" and b3_bid["conditions"] == "None"

    # Carried financing flag fires once per bidder spell and only when T1 != T1_alone.
    r_fin = checked(
        opening(), nda(), nda("b2"),
        bid("b1", 2, conditions=dict(financing="contingent")),
        bid("b1", 3, price=11),  # informal even alone (no markup/final) -> must not fire
        opening(2, 4, ["b1", "b2"], "first_final_request", "announced_final"),
        bid("b1", 5, 2, price=12),  # T1 Informal vs T1_alone Formal -> fires once
        bid("b1", 6, 2, price=13),  # repeat in same spell -> deduplicated
        sign("b1", 8, 2),
    )
    fin_flags = [f for f in r_fin.audit_flags if f["code"] == "commitment.financing_evidence"]
    assert [f["event_id"] for f in fin_flags] == ["e7"]


@pytest.mark.parametrize("cid", ["b3", "b1"])
def test_decision_2_dissolved_consortium_split_is_label_independent_dropout(cid):
    merge = event("bidding_group_changed", cid, 3, group_change=dict(action="merge", from_party_ids=["b1", "b2"], to_party_ids=[cid]))
    split = event("bidding_group_changed", "b1", 6, group_change=dict(action="split", from_party_ids=[cid], to_party_ids=["b1", "b2"]))
    r_enf = checked(opening(), nda(), nda("b2"), nda("b4"), merge, request(4, 8), bid(cid, 5), bid("b4", 5), split, reached(8), sign("b4", 10, 1))
    assert any(b["event_id"] == "e7" and b["party_id"] == cid for b in r_enf.bids)
    for partner in ("b1", "b2"):
        ex = exits(r_enf, partner)
        assert len(ex) == 1 and ex[0]["event_type"] == "did_not_submit" and ex[0]["date_from"] == day(8)

    r_unrec = checked(opening(), nda(), nda("b2"), nda("b4"), merge, request(4, 8), bid(cid, 5), bid("b4", 5), split, sign("b4", 10, 1))
    for partner in ("b1", "b2"):
        ex = exits(r_unrec, partner)
        assert len(ex) == 1 and ex[0]["event_type"] == "did_not_submit"


def test_bug_1_bug_2_and_decision_4_exits_standing_offers_and_verbal_deadlines():
    # Bug 1: Zero-bid NDA signer cut before exact due date defaults to silent dropout,
    # whereas an earlier-round bidder cut before exact due date stays seller cut.
    for closing in (sign(t=5, r=1), opening(2, 5, ["b1"])):
        r_nda = checked(opening(), nda(), nda("b2"), request(3, 25), bid(t=4), closing)
        ex = exits(r_nda, "b2")
        assert len(ex) == 1 and ex[0]["event_type"] == "did_not_submit" and ex[0]["exit_actor"] == "bidder"
    r_preempt = checked(
        opening(), nda(), nda("b2"), bid("b1", 2), bid("b2", 2),
        opening(2, 3, ["b1", "b2"]), request(4, 25, r=2), bid("b1", 5, 2), sign("b1", 6, 2),
    )
    ex_p = exits(r_preempt, "b2")
    assert len(ex_p) == 1 and ex_p[0]["event_type"] == "not_selected_at_signing" and ex_p[0]["exit_actor"] == "target"

    # Bug 2: Pre-round offer cannot both count in Round-1 respondents and exit via Round-1 missed_deadline.
    r_b2 = checked(
        bid("b1", 1, "pre"), opening(t=2), nda("b1", 3), nda("b2", 3), nda("b3", 3),
        request(4, 6), bid("b2", 5), bid("b3", 5), reached(6), sign("b2", 10, 1),
    )
    assert (r_b2.rounds[0]["bidders_bid_lo"], r_b2.rounds[0]["bidders_bid_hi"]) == (2, 2)

    # Decision 4: Unclosed verbal deadline with a silent earlier bidder defaults to bidder dropout
    # and emits Trigger (c) flag with phrase and elapsed days; zero flag when all recipients acted.
    r_verbal = checked(
        opening(), nda("b1"), nda("b2"), bid("b1", 2), bid("b2", 2),
        opening(2, 3, ["b1", "b2"], finality="announced_final"),
        event("deadline_set", t=4, r=2, due_date_text="late February"),
        bid("b1", 10, 2), sign("b1", 144, 2),
    )
    ex_v = exits(r_verbal, "b2")
    assert len(ex_v) == 1 and ex_v[0]["event_type"] == "did_not_submit"
    vflags = [f for f in r_verbal.audit_flags if f["code"] == "deadline.verbal_unclosed"]
    assert len(vflags) == 1 and "late February" in vflags[0]["message"] and "140 days later" in vflags[0]["message"]

    r_quiet = checked(
        opening(), nda("b1"), nda("b2"), bid("b1", 2), bid("b2", 2),
        opening(2, 3, ["b1", "b2"], finality="announced_final"),
        event("deadline_set", t=4, r=2, due_date_text="late February"),
        event("withdrew", "b2", 6, 2), bid("b1", 10, 2), sign("b1", 144, 2),
    )
    assert not [f for f in r_quiet.audit_flags if f["code"] == "deadline.verbal_unclosed"]


# ── Calculation regressions ──────────────────────────────────────────────────


def test_later_split_does_not_erase_an_answer_to_an_earlier_deadline():
    def regroup(action, before, after, t):
        return event("bidding_group_changed", after[0], t,
                     group_change=dict(action=action, from_party_ids=before, to_party_ids=after))

    result = checked(opening(), nda(), nda("b2"), nda("b3"), regroup("merge", ["b1", "b2"], ["b1"], 3), request(3, 6),
                     bid(t=5), bid("b3", 5), reached(6), regroup("split", ["b1"], ["b1", "b2"], 7), bid(t=8), sign("b3", 10, 1))
    assert not any(e["inferred_basis"] == "missed_deadline" for e in exits(result, "b1"))


def test_rivals_at_signing_do_not_depend_on_who_recorded_their_exits():
    start = [opening(), nda(), nda("b2"), nda("b3"), bid(), bid("b2"), bid("b3")]
    price = dict(upfront=dict(kind="point", val=12), stock=dict(kind="exact", pct=0))
    inferred = checked(*start, sign(t=9, r=1, **price))
    recorded = checked(*start, sign(t=9, r=1, **price), event("not_selected_at_signing", "b2", 9),
                       event("not_selected_at_signing", "b3", 9))
    rows = [next(r for r in x.bids if r["event_type"] == "merger_agreement_signed") for x in (inferred, recorded)]
    assert [(r["live_lo"], r["live_hi"]) for r in rows] == [(3, 3), (3, 3)]


def test_undisclosed_revision_does_not_repeat_a_price_observation():
    result = checked(opening(), nda(), bid(t=3), bid(t=4, unpriced_basis="undisclosed", stock=dict(kind="not_stated")), bid(t=5))
    assert [b["price_obs_terms__T1"] for b in result.bids if b["event_type"] == "bid"] == [1, 0, 0]


def test_lapse_warning_follows_inferred_exits_and_open_ended_dates():
    def flagged(*events):
        return "process.zero_live_gap_90d" in {f["code"] for f in derive.derive_deal(ledger(*events)).audit_flags}

    assert flagged(opening(), nda(), request(3, 5), reached(5), nda("b2", 150))
    assert not flagged(opening(), nda(), event("withdrew", "b1", 5), event("contact", "b2", (85, None)), nda("b2", 100))
