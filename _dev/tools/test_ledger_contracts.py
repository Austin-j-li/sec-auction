#!/usr/bin/env python3
"""Zero-mock real-input contract suite for the native JSON ledger pipeline.

Covers:
- Suite 1: Real-filing ``stec`` end-to-end round-trip (``validate`` ->
  ``project`` 5-sheet & 6-sheet audit workbooks -> ``build-store`` + DuckDB
  ATTACH & 4 SQL views -> ``compare_alex`` direct JSON & Layer 3 CSV dir),
  negative mechanical validation (including ``from_cohort_ids``), and
  ``FORBIDDEN_OUT`` path safety guards.
- Suite 2: Per-reading ``formal_upgrade__R`` truth table (T1u-only, T3-only,
  T0-only with zero cross-spec double-counting into baseline T1), Decision D/F
  CVR non-contamination + new price observation, Route 1 markup persistence &
  withdrawal reset, Decision E regulatory concern, post-re-entry spell reset,
  and financing/all-cash persistence switches.
- Suite 3: Decision A count bounds, coupled ``cohort_remainder`` exact collapse,
  ``from_cohort_ids`` cross-cohort transfer algebra reproducing P&W exact
  ``25 -> 8 -> 6 -> 2 -> 3 -> 4 -> 3 -> 0``, Priority 1-5 auto-closure, clean
  Option A & Ruling 4.1 guardrails, Decision C bidder vs target exit separation,
  all 9 ``block.*`` codes (plus CPI 0-NDA historical signing exemption), and
  ``store.build_store()`` rejection of schema-invalid and blocked deals.
- Suite 4: ``run_model.py``, ``effort_sweep.py``, ``fetch_filing.py``, and
  ``repo_check.py`` P0 regressions (zero network calls, zero paid launches).

Run with either pytest or unittest:
    python -m pytest -q _dev/tools/verify_contracts.py _dev/tools/test_ledger_contracts.py
    python -m unittest _dev/tools/test_ledger_contracts.py
"""

from __future__ import annotations

import contextlib
import copy
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from typing import Any

import duckdb
import openpyxl

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import compare_alex  # noqa: E402
import effort_sweep  # noqa: E402
import fetch_filing  # noqa: E402
import repo_check  # noqa: E402
from ledger import cli as ledger_cli  # noqa: E402
from ledger import derive as ledger_derive  # noqa: E402
from ledger import normalize as ledger_normalize  # noqa: E402
from ledger import project as ledger_project  # noqa: E402
from ledger import spec as ledger_spec  # noqa: E402
from ledger import store as ledger_store  # noqa: E402
from ledger import validate as ledger_validate  # noqa: E402
from sandbox import run_model  # noqa: E402

STEC_FILING = REPO_ROOT / "raw_filing" / "stec_2013-08-08_DEFM14A.htm"

# Verified verbatim contiguous quotes from raw_filing/stec_2013-08-08_DEFM14A.htm
STEC_Q1 = ("24", "On November 29, 2012, our board of directors held a regularly scheduled in-person board meeting")
STEC_Q2 = ("26", "Also on March 13, 2013, three independent directors, Dr. Daly and Messrs. Ball and Colpitts")
STEC_Q3 = ("35", "receipt of the merger consideration of $6.85 per share in cash was more favorable")
STEC_Q4 = ("35", "On June 23, 2013, sTec, WDC, and Merger Sub executed the merger agreement")

DEFAULT_COND = {
    "due_diligence": "not_stated",
    "financing": "not_stated",
    "regulatory": "not_stated",
    "exclusivity": "not_stated",
}


def _write_json_lf(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _ev(
    eid: str,
    event_type: str,
    party_id: str,
    date: str | None,
    *,
    process_id: str = "p1",
    round_id: str | None = None,
    stage: str | None = None,
    quote_pair: tuple[str, str] = STEC_Q1,
    **extra: Any,
) -> dict[str, Any]:
    page, quote = quote_pair
    rec: dict[str, Any] = {
        "id": eid,
        "process_id": process_id,
        "party_id": party_id,
        "event_type": event_type,
        "quote": quote,
        "page": page,
    }
    if date is not None:
        rec["date"] = date
    if round_id is not None:
        rec["round_id"] = round_id
    if stage is not None:
        rec["stage"] = stage
    rec.update(extra)
    return rec


def _base_ledger(
    *,
    slug: str = "stec",
    target_name: str = "sTec, Inc.",
    target_short_name: str = "sTec",
    acquirer_id: str | None = "b1",
    agreed_consideration: str = "$6.85 per share in cash",
    agreed_upfront_price: float | None = 6.85,
    agreed_stock_pct: float | None = 0.0,
    signed_date: str | None = "2013-06-23",
    filing_type: str = "DEFM14A",
    filing_date: str | None = None,
    background_pages: str = "24-36",
    account: str = "Target board ran a sale process culminating in the $6.85 cash merger with WDC.",
    processes: list[dict[str, Any]] | None = None,
    rounds: list[dict[str, Any]] | None = None,
    parties: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    questions: list[dict[str, Any]] | None = None,
    deal_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if filing_date is None:
        max_date = max(
            (
                str(e.get("date") or e.get("sort_date") or e.get("date_to") or "")
                for e in (events or ())
                if isinstance(e, dict)
            ),
            default="",
        )
        filing_date = "2013-08-08" if (not max_date or max_date <= "2013-08-08") else "2025-01-01"
    deal: dict[str, Any] = {
        "slug": slug,
        "target_name": target_name,
        "target_short_name": target_short_name,
        "agreed_consideration": agreed_consideration,
        "filing_type": filing_type,
        "filing_date": filing_date,
        "background_pages": background_pages,
        "account": account,
    }
    has_signing = any(
        isinstance(e, dict) and e.get("event_type") == "merger_agreement_signed"
        for e in (events or ())
    )
    if acquirer_id is not None and has_signing:
        deal["acquirer_id"] = acquirer_id
    if agreed_upfront_price is not None:
        deal["agreed_upfront_price"] = agreed_upfront_price
    if agreed_stock_pct is not None:
        deal["agreed_stock_pct"] = agreed_stock_pct
    if signed_date is not None and has_signing:
        deal["signed_date"] = signed_date
    if deal_extra:
        deal.update(deal_extra)

    doc: dict[str, Any] = {
        "schema_version": ledger_spec.SCHEMA_VERSION,
        "deal": deal,
        "processes": processes if processes is not None else [{"id": "p1", "process_num": 1}],
        "parties": parties if parties is not None else [
            {"id": "b1", "name": "WDC", "role": "bidder", "bidder_type": "strategic", "ownership": "public"},
        ],
        "events": events if events is not None else [],
        "questions": questions if questions is not None else [],
    }
    if rounds is not None:
        doc["rounds"] = rounds
    return doc


def _make_stec_roundtrip_ledger() -> dict[str, Any]:
    """Schema-valid STEC deal using real verbatim quotes."""
    parties = [
        {"id": "b1", "name": "WDC", "role": "bidder", "bidder_type": "strategic", "ownership": "public"},
        {"id": "b2", "name": "Party B", "role": "bidder", "bidder_type": "financial", "ownership": "private"},
        {
            "id": "b3",
            "name": "Party C",
            "role": "bidder",
            "bidder_type": "strategic",
            "scope_only_partial": True,
        },
    ]
    rounds = [
        {
            "id": "r1",
            "process_id": "p1",
            "round_num": 1,
            "opening_trigger": "competitive_outreach",
            "finality": "not_final",
            "how_opened_note": "Target invited WDC and Party B to submit Round 1 indications.",
            "how_ended_note": "Ended on Round 1 deadline with both bidders submitting indications.",
        },
        {
            "id": "r2",
            "process_id": "p1",
            "round_num": 2,
            "opening_trigger": "first_final_request",
            "finality": "announced_final",
            "how_opened_note": "Target requested final binding bids with agreement markup.",
            "how_ended_note": "Ended at signing with WDC after Party B withdrew.",
        },
    ]
    events = [
        _ev(
            "e1",
            "target_sale_decision",
            "target",
            "2012-11-29",
            stage="pre",
            quote_pair=STEC_Q1,
            note="Board initiated review of strategic alternatives.",
        ),
        _ev(
            "e2",
            "round_opened",
            "target",
            "2013-03-13",
            round_id="r1",
            quote_pair=STEC_Q2,
            invited_party_ids=["b1", "b2"],
            sets_due_date="2013-04-10",
            note="First-round process letter requested initial indications by April 10.",
        ),
        _ev("e3", "nda_signed", "b1", "2013-03-15", round_id="r1", quote_pair=STEC_Q2),
        _ev("e4", "nda_signed", "b2", "2013-03-16", round_id="r1", quote_pair=STEC_Q2),
        _ev(
            "e5",
            "bid",
            "b1",
            "2013-04-09",
            round_id="r1",
            quote_pair=STEC_Q3,
            upfront={"kind": "point", "val": 6.25},
            stock={"kind": "exact", "pct": 0},
            conditions={
                "due_diligence": "incomplete",
                "financing": "not_needed",
                "regulatory": "not_stated",
                "exclusivity": "not_stated",
            },
            note="Initial all-cash indication subject to customary due diligence.",
        ),
        _ev(
            "e6",
            "bid",
            "b2",
            "2013-04-10",
            round_id="r1",
            quote_pair=STEC_Q3,
            upfront={"kind": "point", "val": 6.00},
            stock={"kind": "exact", "pct": 0},
            conditions={
                "due_diligence": "incomplete",
                "financing": "contingent",
                "regulatory": "not_stated",
                "exclusivity": "not_stated",
            },
            note="Initial cash indication contingent on debt financing.",
        ),
        _ev(
            "e7",
            "other_scope_bid",
            "b3",
            "2013-04-10",
            round_id="r1",
            quote_pair=STEC_Q2,
            other_scope={"scope": "SSD patent portfolio only", "consideration": "$45 million cash"},
            stock={"kind": "exact", "pct": 0},
            conditions=dict(DEFAULT_COND),
            note="Partial asset-only proposal for patent portfolio.",
        ),
        _ev(
            "e8",
            "deadline",
            "target",
            "2013-04-10",
            round_id="r1",
            quote_pair=STEC_Q2,
            deadline_outcome="enforced",
        ),
        _ev(
            "e9",
            "round_opened",
            "target",
            "2013-05-01",
            round_id="r2",
            quote_pair=STEC_Q2,
            invited_party_ids=["b1", "b2"],
            sets_due_date="2013-06-15",
            note="Final round invited WDC and Party B with draft merger agreement.",
        ),
        _ev(
            "e10",
            "bid",
            "b1",
            "2013-06-14",
            round_id="r2",
            quote_pair=STEC_Q3,
            upfront={"kind": "point", "val": 6.85},
            stock={"kind": "exact", "pct": 0},
            has_agreement_markup=True,
            conditions={
                "due_diligence": "complete",
                "financing": "not_needed",
                "regulatory": "no_concern",
                "exclusivity": "not_stated",
            },
            note="Final binding cash offer with merger agreement markup.",
        ),
        _ev(
            "e11",
            "withdrew",
            "b2",
            "2013-06-15",
            round_id="r2",
            quote_pair=STEC_Q2,
            exit_reason="would_not_improve",
            note="Party B declined to submit a final bid above $6.00.",
        ),
        _ev(
            "e12",
            "deadline",
            "target",
            "2013-06-15",
            round_id="r2",
            quote_pair=STEC_Q2,
            deadline_outcome="enforced",
        ),
        _ev(
            "e13",
            "merger_agreement_signed",
            "b1",
            "2013-06-23",
            round_id="r2",
            quote_pair=STEC_Q4,
            note="Definitive cash merger agreement executed at $6.85 per share.",
        ),
    ]
    questions = [
        {
            "id": "q1",
            "kind": "substantive",
            "question": "Did Party B request an extension before withdrawing on June 15?",
            "recommended_answer": "No extension is disclosed; treat withdrawal as voluntary bidder dropout.",
            "rationale": "Proxy reports Party B declined to improve its indication at the Round 2 deadline.",
            "pages": ["26"],
            "impact": "Affects only optional withdrawal commentary, not bid counts or C1/C2 exit coding.",
            "event_ids": ["e11"],
        }
    ]
    return _base_ledger(
        slug="stec",
        parties=parties,
        rounds=rounds,
        events=events,
        questions=questions,
    )


# ===========================================================================
# SUITE 1: Real-Filing STEC End-to-End Round-Trip & Negative Validation
# ===========================================================================
class TestSuite1RealFilingRoundTripAndValidation(unittest.TestCase):
    def test_stec_end_to_end_validate_project_store_duckdb_and_compare_alex(self) -> None:
        self.assertTrue(STEC_FILING.is_file(), f"Missing real filing {STEC_FILING}")
        doc = _make_stec_roundtrip_ledger()

        with tempfile.TemporaryDirectory(prefix="sec-suite1-") as tmp:
            root = Path(tmp)
            inputs_dir = root / "inputs"
            inputs_dir.mkdir()
            json_path = _write_json_lf(inputs_dir / "stec.json", doc)

            # Decoy pre-repair backup MUST be skipped by build-store
            decoy_doc = copy.deepcopy(doc)
            decoy_doc["deal"]["slug"] = "stec-pre-repair-decoy"
            _write_json_lf(inputs_dir / "stec.pre_repair.json", decoy_doc)

            # 1. cli.py validate (0 mechanical errors, 100% verbatim quote match)
            val_report_path = root / "validation_report.json"
            mech_errors_path = root / "mechanical_errors.json"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_val = ledger_cli.main([
                    "validate",
                    "--input", str(json_path),
                    "--filing", str(STEC_FILING),
                    "--report", str(val_report_path),
                    "--mechanical-errors", str(mech_errors_path),
                ])
            self.assertEqual(rc_val, 0)
            vdoc = json.loads(val_report_path.read_text(encoding="utf-8"))
            mdoc = json.loads(mech_errors_path.read_text(encoding="utf-8"))
            self.assertTrue(vdoc["ok"])
            self.assertEqual(vdoc["summary"]["mechanical_errors"], 0)
            self.assertTrue(vdoc["quote_stats"]["checked"])
            self.assertEqual(vdoc["quote_stats"]["unmatched"], 0)
            self.assertEqual(vdoc["quote_stats"]["match_rate"], 1.0)
            self.assertEqual(mdoc["error_count"], 0)
            self.assertEqual(mdoc["errors"], [])

            # 2. cli.py project + project_xlsx_bytes() (5-sheet and 6-sheet with Source)
            proj_dir = root / "projected"
            xlsx_path = proj_dir / "stec.xlsx"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_proj = ledger_cli.main([
                    "project",
                    "--input", str(json_path),
                    "--xlsx", str(xlsx_path),
                ])
            self.assertEqual(rc_proj, 0)
            self.assertTrue(xlsx_path.is_file())

            wb5 = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=False)
            try:
                self.assertEqual(
                    wb5.sheetnames,
                    ["Deal ledger", "Rounds", "Parties", "Questions & Flags", "Deal facts"],
                )
                ledger_hdr = list(next(wb5["Deal ledger"].iter_rows(min_row=1, max_row=1, values_only=True)))
                self.assertEqual(len(ledger_hdr), 31)
                for col in ("Who", "Formality (T0)", "T1", "T1_T2", "Conditions", "Live rivals", "Quote and page"):
                    self.assertIn(col, ledger_hdr)
                parties_rows = list(wb5["Parties"].iter_rows(min_row=2, values_only=True))
                self.assertEqual(len(parties_rows), 3)
            finally:
                wb5.close()

            # 6-sheet audit workbook via project_xlsx_bytes(..., source_rows=...) + '=' formula guard
            source_rows = [
                ("EDGAR filing index", "https://www.sec.gov/Archives/edgar/data/1102741/000119312513325730/0001193125-13-325730-index.htm", True),
                ("Formula probe", "=SUM(A1:A5)", False),
                ("Schema version", ledger_spec.SCHEMA_VERSION, False),
            ]
            xlsx6_bytes = ledger_project.project_xlsx_bytes(doc, slug="stec", source_rows=source_rows)
            wb6 = openpyxl.load_workbook(io.BytesIO(xlsx6_bytes))
            try:
                self.assertEqual(
                    wb6.sheetnames,
                    ["Deal ledger", "Rounds", "Parties", "Questions & Flags", "Deal facts", "Source"],
                )
                ws_src = wb6["Source"]
                link_cell = ws_src.cell(2, 2)
                self.assertIsNotNone(link_cell.hyperlink)
                self.assertTrue(link_cell.hyperlink.target.startswith("https://www.sec.gov/Archives/edgar/"))
                formula_cell = ws_src.cell(3, 2)
                self.assertEqual(formula_cell.value, "=SUM(A1:A5)")
                self.assertEqual(formula_cell.data_type, "s")
            finally:
                wb6.close()

            # 3. cli.py build-store (deals.sqlite + 10 CSVs, skipping *.pre_repair.json)
            store_dir = root / "store"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_store = ledger_cli.main([
                    "build-store",
                    "--inputs", str(inputs_dir),
                    "--out", str(store_dir),
                ])
            self.assertEqual(rc_store, 0)
            manifest = json.loads((store_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["deal_count"], 1, "stec.pre_repair.json must be skipped")
            self.assertEqual(manifest["deals"], ["stec"])
            self.assertEqual(manifest["blocked_deal_count"], 0)
            self.assertEqual(manifest["blocked_deals"], [])

            sqlite_path = store_dir / "deals.sqlite"
            self.assertTrue(sqlite_path.is_file())
            expected_csvs = {
                "deal.csv", "parties.csv", "rounds.csv", "deadlines.csv", "bids.csv",
                "other_scope.csv", "participation.csv", "info_access.csv", "questions.csv", "audit_flags.csv",
            }
            for fname in expected_csvs:
                self.assertTrue((store_dir / fname).is_file(), f"Missing Layer 3 CSV {fname}")

            conn = sqlite3.connect(str(sqlite_path))
            try:
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                conn.close()

            # DuckDB ATTACH (TYPE sqlite, READ_ONLY) + all 4 SQL views
            con_duck = duckdb.connect(":memory:")
            try:
                con_duck.execute(f"ATTACH '{sqlite_path.as_posix()}' AS sec (TYPE sqlite, READ_ONLY)")
                for view_name in ledger_store.ESTIMATION_VIEWS:
                    rows = con_duck.execute(f"SELECT * FROM sec.{view_name}").fetchall()
                    cols = [desc[0] for desc in con_duck.description]
                    self.assertGreater(len(rows), 0, f"DuckDB view {view_name} returned zero rows")
                    if view_name == "v_estimation_bids_t1":
                        self.assertIn("T1", cols)
                        self.assertIn("formal_upgrade_reading", cols)
                        self.assertIn("price_obs_terms__T1", cols)
                        self.assertEqual(len(rows), 3)
                    elif view_name == "v_estimation_bids_t1_t2":
                        self.assertIn("T1_T2", cols)
                        self.assertIn("formal_upgrade_reading", cols)
                        self.assertIn("price_obs_terms__T1_T2", cols)
                        self.assertEqual(len(rows), 3)
                    elif view_name == "v_bidder_exits_c1":
                        self.assertIn("exit__inferred_as_dropout", cols)
                        actor_idx = cols.index("exit_actor")
                        self.assertTrue(all(r[actor_idx] == "bidder" for r in rows))
                    elif view_name == "v_bidder_exits_c2":
                        self.assertIn("exit__inferred_as_censoring", cols)
                        actor_idx = cols.index("exit_actor")
                        self.assertTrue(all(r[actor_idx] == "bidder" for r in rows))
            finally:
                con_duck.close()

            # 4. compare_alex.py direct JSON + Layer 3 CSV dir ingestion + multi-deal --deal check
            self.assertIn("T1_T2", compare_alex.READINGS)
            loaded = compare_alex._load_layer3_dir(store_dir, "stec")
            self.assertEqual(len(loaded["bids"]), 3)
            self.assertEqual(loaded["finality"][(1, 1)], "Not final")
            self.assertEqual(loaded["finality"][(1, 2)], "Announced as final")
            for b in loaded["bids"]:
                for rdg in compare_alex.READINGS:
                    self.assertIn(b[rdg], ("Formal", "Informal"))

            seed_csv = root / "seed.csv"
            seed_csv.write_text("deal,deal_number,target\nstec,99999,sTec Inc.\n", encoding="utf-8", newline="\n")
            alex_xlsx = root / "alex.xlsx"
            awb = openpyxl.Workbook()
            aws = awb.active
            aws.title = "deal_details"
            aws.append([
                "DealNumber", "BidderName", "bid_type", "bid_date_precise", "bid_date_rough",
                "bid_value_pershare", "bid_value_lower", "bid_value_upper", "code", "comment",
            ])
            aws.append([99999, "WDC", "Informal", dt.date(2013, 4, 9), None, 6.25, None, None, None, None])
            aws.append([99999, "Party B", "Informal", dt.date(2013, 4, 10), None, 6.00, None, None, None, None])
            aws.append([99999, "WDC", "Formal", dt.date(2013, 6, 14), None, 6.85, None, None, None, None])
            awb.save(alex_xlsx)
            awb.close()

            rep_json = compare_alex.compare(json_path, "stec", alex_xlsx, seed_csv)
            self.assertEqual(rep_json["summary"]["input_kind"], "json")
            self.assertEqual(rep_json["summary"]["readings"]["T1"]["agree"], 3)
            self.assertEqual(rep_json["summary"]["readings"]["T1_T2"]["agree"], 3)

            rep_csv = compare_alex.compare(store_dir, "stec", alex_xlsx, seed_csv)
            self.assertEqual(rep_csv["summary"]["input_kind"], "layer3_csv")
            self.assertEqual(rep_csv["summary"]["readings"]["T1"]["agree"], 3)
            self.assertEqual(rep_csv["summary"]["readings"]["T1_T2"]["agree"], 3)

            # Multi-deal Layer 3 store requires explicit --deal when auto-detecting
            doc2 = copy.deepcopy(doc)
            doc2["deal"]["slug"] = "stec-two"
            doc2_path = _write_json_lf(root / "stec-two.json", doc2)
            multi_store = root / "multi_store"
            ledger_store.build_store([json_path, doc2_path], multi_store)
            with self.assertRaises(ledger_derive.DeriveError):
                compare_alex._infer_deal_from_layer3(multi_store, seed_csv)
            self.assertEqual(len(compare_alex._load_layer3_dir(multi_store, "stec-two")["bids"]), 3)

    def test_validate_ledger_negative_mechanical_cases_from_cohort_ids_and_report_separation(self) -> None:
        base = _make_stec_roundtrip_ledger()

        # 1. Bad FK (party_id, round_id, process_id, same_offer_as)
        bad_fk = copy.deepcopy(base)
        bad_fk["events"][2]["party_id"] = "b999"
        bad_fk["events"][2]["round_id"] = "r99"
        bad_fk["events"][2]["process_id"] = "p9"
        bad_fk["events"][4]["same_offer_as"] = "e999"
        rep_fk = ledger_validate.validate_ledger(bad_fk)
        self.assertFalse(rep_fk.ok)
        self.assertTrue(any(i.code.startswith("fk.") for i in rep_fk.mechanical_errors))

        # 2-4. Optional nulls, empty strings, empty arrays, and trivial defaults are silently normalized
        noisy_opt = copy.deepcopy(base)
        noisy_opt["events"][0]["note"] = None
        noisy_opt["events"][1]["note"] = "   "
        noisy_opt["parties"][0]["aliases"] = []
        noisy_opt["deal"]["currency"] = "USD"
        noisy_opt["deal"]["price_unit"] = "per_share"
        noisy_opt["events"][2]["count"] = {"kind": "exact", "n": 1}
        noisy_before = copy.deepcopy(noisy_opt)
        rep_noisy = ledger_validate.validate_ledger(noisy_opt)
        self.assertTrue(rep_noisy.ok, [e.to_dict() for e in rep_noisy.mechanical_errors])
        self.assertEqual(noisy_opt, noisy_before, "validate_ledger/normalize must not mutate caller dict")

        # Required strings stripped by normalize() still fail mechanical validation
        bad_req_null = copy.deepcopy(base)
        bad_req_null["events"][0]["quote"] = None
        rep_null = ledger_validate.validate_ledger(bad_req_null)
        self.assertFalse(rep_null.ok)
        self.assertTrue(any(i.code == "schema.required" for i in rep_null.mechanical_errors))

        bad_req_empty = copy.deepcopy(base)
        bad_req_empty["parties"][0]["name"] = ""
        rep_estr = ledger_validate.validate_ledger(bad_req_empty)
        self.assertFalse(rep_estr.ok)
        self.assertTrue(any(i.code == "schema.required" for i in rep_estr.mechanical_errors))

        valid_empty_q = copy.deepcopy(base)
        valid_empty_q["questions"] = []
        self.assertTrue(ledger_validate.validate_ledger(valid_empty_q).ok)

        # 5. Fabricated quote against real STEC HTML
        bad_quote = copy.deepcopy(base)
        bad_quote["events"][0]["quote"] = "Totally fabricated sentence that never appeared anywhere in the sTec proxy."
        rep_q = ledger_validate.validate_ledger(bad_quote, filing_path=STEC_FILING)
        self.assertFalse(rep_q.ok)
        self.assertGreaterEqual(rep_q.quote_stats.unmatched, 1)
        self.assertTrue(any("quote" in i.code for i in rep_q.mechanical_errors))

        # 6. scope_only_partial party referenced in NDA or outreach (contact)
        for bad_ev_type in ("nda_signed", "contact"):
            bad_partial = copy.deepcopy(base)
            bad_partial["events"].insert(
                4,
                _ev("e99", bad_ev_type, "b3", "2013-03-17", round_id="r1", quote_pair=STEC_Q2),
            )
            rep_p = ledger_validate.validate_ledger(bad_partial)
            self.assertFalse(rep_p.ok, f"scope_only_partial {bad_ev_type} must fail validation")
            self.assertTrue(any(i.code == "domain.scope_only_partial" for i in rep_p.mechanical_errors))

        # 7. antitrust: true without regulatory == "concern"
        bad_antitrust = copy.deepcopy(base)
        bad_antitrust["events"][4]["conditions"]["antitrust"] = True
        bad_antitrust["events"][4]["conditions"]["regulatory"] = "not_stated"
        rep_at = ledger_validate.validate_ledger(bad_antitrust)
        self.assertFalse(rep_at.ok)
        self.assertTrue(any("antitrust" in i.code or "antitrust" in i.message.lower() for i in rep_at.mechanical_errors))

        # 8. diligence_2wk_plus: true with complete or confirmatory
        for dd_val in ("complete", "confirmatory"):
            bad_dd = copy.deepcopy(base)
            bad_dd["events"][4]["conditions"]["due_diligence"] = dd_val
            bad_dd["events"][4]["conditions"]["diligence_2wk_plus"] = True
            rep_dd = ledger_validate.validate_ledger(bad_dd)
            self.assertFalse(rep_dd.ok, f"diligence_2wk_plus with {dd_val} must fail")
            self.assertTrue(any("diligence" in i.code or "diligence" in i.message.lower() for i in rep_dd.mechanical_errors))

        # 9. Non-trivial count (>1) on single bidder party is rejected (while trivial count=1 is silently normalized)
        bad_cnt = copy.deepcopy(base)
        bad_cnt["events"][2]["count"] = {"kind": "exact", "n": 2}
        rep_cnt = ledger_validate.validate_ledger(bad_cnt)
        self.assertFalse(rep_cnt.ok)
        self.assertTrue(any("count" in i.code or "cohort" in i.message.lower() for i in rep_cnt.mechanical_errors))

        # 10. Cohort link validation: single-bidder from_cohort_id forbidden on exits;
        #     cohort-level from_cohort_ids restricted to cohort role & AGGREGATE_COHORT_LINK_EVENT_TYPES
        coh_base = _base_ledger(
            slug="cohort-link-val",
            acquirer_id=None,
            signed_date=None,
            parties=[
                {"id": "c1", "name": "Strategic NDAs", "role": "cohort", "bidder_type": "strategic"},
                {"id": "c2", "name": "Financial NDAs", "role": "cohort", "bidder_type": "financial"},
                {"id": "c3", "name": "IOI cohort", "role": "cohort", "bidder_type": "mixed"},
                {"id": "c4", "name": "Partial cohort", "role": "cohort", "bidder_type": "strategic", "scope_only_partial": True},
                {"id": "b1", "name": "Bidder 1", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "not_final",
                "how_opened_note": "Outreach.",
                "how_ended_note": "Ended.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2014-01-05", round_id="r1", count={"kind": "exact", "n": 4}),
                _ev("e3", "nda_signed", "c2", "2014-01-05", round_id="r1", count={"kind": "exact", "n": 4}),
                _ev(
                    "e4", "bid", "c3", "2014-01-20", round_id="r1",
                    count={"kind": "exact", "n": 5},
                    from_cohort_ids=["c1", "c2"],
                    upfront={"kind": "range", "lo": 10.0, "hi": 12.0},
                    stock={"kind": "exact", "pct": 0},
                    conditions=dict(DEFAULT_COND),
                ),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(coh_base).ok)

        # Forbidden on single bidder
        bad_single_fci = copy.deepcopy(coh_base)
        bad_single_fci["events"].append(
            _ev(
                "e5", "bid", "b1", "2014-01-21", round_id="r1",
                from_cohort_ids=["c1"],
                upfront={"kind": "point", "val": 11.0},
                stock={"kind": "exact", "pct": 0},
                conditions=dict(DEFAULT_COND),
            )
        )
        self.assertFalse(ledger_validate.validate_ledger(bad_single_fci).ok)

        # Forbidden on non-aggregate event type (nda_signed)
        bad_nda_fci = copy.deepcopy(coh_base)
        bad_nda_fci["events"][2]["from_cohort_ids"] = ["c1"]
        self.assertFalse(ledger_validate.validate_ledger(bad_nda_fci).ok)

        # Mutually exclusive with from_cohort_id and outside_cohorts
        for extra_k, extra_v in (("from_cohort_id", "c1"), ("outside_cohorts", True)):
            bad_mutex = copy.deepcopy(coh_base)
            bad_mutex["events"][3][extra_k] = extra_v
            self.assertFalse(ledger_validate.validate_ledger(bad_mutex).ok)

        # Self-reference, non-cohort, partial cohort, unknown ID, duplicates all rejected
        for bad_ids in (["c3"], ["b1"], ["c4"], ["c99"], ["c1", "c1"]):
            bad_ref = copy.deepcopy(coh_base)
            bad_ref["events"][3]["from_cohort_ids"] = bad_ids
            self.assertFalse(ledger_validate.validate_ledger(bad_ref).ok, f"from_cohort_ids={bad_ids} must fail")

        # Single-bidder from_cohort_id forbidden on exit event
        bad_exit_link = copy.deepcopy(coh_base)
        bad_exit_link["events"].append(
            _ev("e5", "did_not_submit", "b1", "2014-01-25", round_id="r1", from_cohort_id="c1", exit_reason="not_stated")
        )
        self.assertFalse(ledger_validate.validate_ledger(bad_exit_link).ok)

        # 11. mechanical_errors.json cleanly separates mechanical errors from semantic warnings
        with tempfile.TemporaryDirectory(prefix="sec-val-sep-") as tmp:
            root = Path(tmp)
            warn_only = copy.deepcopy(base)
            warn_only["events"][0]["note"] = " ".join(["word"] * 30)  # >25 words (warning), <=50 words (not error)
            rep_w = ledger_validate.validate_ledger(warn_only)
            self.assertTrue(rep_w.ok)
            self.assertEqual(rep_w.error_count, 0)
            self.assertGreaterEqual(rep_w.warning_count, 1)
            mech_w = root / "mech_warn_only.json"
            rep_w.write_mechanical_errors(mech_w)
            mw_doc = json.loads(mech_w.read_text(encoding="utf-8"))
            self.assertEqual(mw_doc["error_count"], 0)
            self.assertEqual(mw_doc["errors"], [])

            mixed = copy.deepcopy(warn_only)
            mixed["events"][2]["party_id"] = "b404"
            rep_m = ledger_validate.validate_ledger(mixed)
            self.assertFalse(rep_m.ok)
            self.assertGreaterEqual(rep_m.error_count, 1)
            self.assertGreaterEqual(rep_m.warning_count, 1)
            mech_m = root / "mech_mixed.json"
            rep_m.write_mechanical_errors(mech_m)
            mm_doc = json.loads(mech_m.read_text(encoding="utf-8"))
            self.assertEqual(mm_doc["error_count"], rep_m.error_count)
            self.assertTrue(all(err["category"] == "mechanical" for err in mm_doc["errors"]))
            self.assertTrue(all("note" not in err["code"] for err in mm_doc["errors"]))

    def test_forbidden_output_paths_refused_on_cli(self) -> None:
        doc = _make_stec_roundtrip_ledger()
        forbidden_targets = [
            REPO_ROOT / "extraction" / "forbidden_probe",
            REPO_ROOT / "raw_filing" / "forbidden_probe",
            REPO_ROOT / "ref" / "forbidden_probe",
            REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md",
        ]
        with tempfile.TemporaryDirectory(prefix="sec-forbid-") as tmp:
            root = Path(tmp)
            json_path = _write_json_lf(root / "stec.json", doc)

            for target in forbidden_targets:
                with self.assertRaises(ledger_spec.UnsafeOutputPathError):
                    ledger_spec.ensure_safe_output_path(target)

                for argv in (
                    ["validate", "--input", str(json_path), "--report", str(target)],
                    ["project", "--input", str(json_path), "--out", str(target)],
                    ["build-store", "--inputs", str(json_path), "--out", str(target)],
                ):
                    stderr_buf = io.StringIO()
                    with contextlib.redirect_stderr(stderr_buf):
                        rc = ledger_cli.main(argv)
                    self.assertEqual(rc, 2, f"Expected exit 2 refusing forbidden target {target} for {argv}")


# ===========================================================================
# SUITE 2: Per-Reading formal_upgrade__R Truth Table & Decisions B.1/D/E/F
# ===========================================================================
class TestSuite2FormalityTruthTableAndDecisionsBDEF(unittest.TestCase):
    def test_per_reading_formal_upgrade_t1u_t3_t0_no_cross_spec_double_counting(self) -> None:
        # 1. T1u-only upgrade: Formal Unclear -> Formal Light (same price, same_offer_as)
        doc_t1u = _base_ledger(
            slug="upgrade-t1u",
            rounds=[{
                "id": "r1", "process_id": "p1", "round_num": 1,
                "opening_trigger": "single_bidder_launch", "finality": "not_final",
                "how_opened_note": "Opened.", "how_ended_note": "Signed.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev(
                    "e2", "bid", "b1", "2013-03-10", round_id="r1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={"due_diligence": "incomplete", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev(
                    "e3", "bid_reaffirmed", "b1", "2013-03-20", round_id="r1",
                    same_offer_as="e2",
                    conditions={"due_diligence": "confirmatory", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_t1u).ok)
        d_t1u = ledger_derive.derive_deal(doc_t1u, slug="upgrade-t1u")
        b1, b2 = d_t1u.bids
        self.assertEqual((b1["T0"], b1["conditions"], b1["T1"], b1["T1u"]), ("Formal", "Unclear", "Formal", "Informal"))
        self.assertEqual((b2["T0"], b2["conditions"], b2["T1"], b2["T1u"]), ("Formal", "Light", "Formal", "Formal"))
        self.assertEqual((b2["formal_upgrade__T1u"], b2["price_obs_terms__T1u"]), (1, 1))
        self.assertEqual((b2["formal_upgrade__T1"], b2["price_obs_terms__T1"]), (0, 0))
        self.assertEqual((b2["formal_upgrade"], b2["price_obs__same_price_as_terms"]), (0, 0))
        self.assertEqual(b2["formal_upgrade_readings"], "T1u")

        # 2. T3-only upgrade: Formal None in non-final Round 1 -> Same offer in announced-final Round 2
        doc_t3 = _base_ledger(
            slug="upgrade-t3",
            rounds=[
                {"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "not_final", "how_opened_note": "Round 1.", "how_ended_note": "Advanced."},
                {"id": "r2", "process_id": "p1", "round_num": 2, "opening_trigger": "first_final_request", "finality": "announced_final", "how_opened_note": "Final round.", "how_ended_note": "Signed."},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev("e2", "bid", "b1", "2013-03-10", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e3", "round_opened", "target", "2013-03-15", round_id="r2", invited_party_ids=["b1"]),
                _ev("e4", "bid_reaffirmed", "b1", "2013-03-20", round_id="r2", same_offer_as="e2", conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_t3).ok)
        d_t3 = ledger_derive.derive_deal(doc_t3, slug="upgrade-t3")
        r1_bid, r2_bid = d_t3.bids
        self.assertEqual((r1_bid["T1"], r1_bid["T3"]), ("Formal", "Informal"))
        self.assertEqual((r2_bid["T1"], r2_bid["T3"]), ("Formal", "Formal"))
        self.assertEqual((r2_bid["formal_upgrade__T3"], r2_bid["price_obs_terms__T3"]), (1, 1))
        self.assertEqual((r2_bid["formal_upgrade__T1"], r2_bid["price_obs_terms__T1"]), (0, 0))
        self.assertEqual(r2_bid["formal_upgrade_readings"], "T3")

        # 3. T0-only upgrade: Informal Heavy -> Formal Heavy (range upfront keeps T2 Informal too!)
        doc_t0 = _base_ledger(
            slug="upgrade-t0",
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "not_final", "how_opened_note": "Round 1.", "how_ended_note": "Ended."}],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev("e2", "bid", "b1", "2013-03-10", round_id="r1", upfront={"kind": "range", "lo": 24.0, "hi": 26.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "incomplete", "financing": "contingent", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e3", "bid_reaffirmed", "b1", "2013-03-20", round_id="r1", same_offer_as="e2", has_agreement_markup=True, conditions={"due_diligence": "incomplete", "financing": "contingent", "regulatory": "not_stated", "exclusivity": "not_stated"}),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_t0).ok)
        d_t0 = ledger_derive.derive_deal(doc_t0, slug="upgrade-t0")
        h1_b, h2_b = d_t0.bids
        self.assertEqual((h1_b["T0"], h1_b["conditions"], h1_b["T1"]), ("Informal", "Heavy", "Informal"))
        self.assertEqual((h2_b["T0"], h2_b["conditions"], h2_b["T1"]), ("Formal", "Heavy", "Informal"))
        self.assertEqual((h2_b["formal_upgrade__T0"], h2_b["price_obs_terms__T0"]), (1, 1))
        for other_r in ("T1", "T1u", "T2", "T1_T2", "T3"):
            self.assertEqual(h2_b[f"formal_upgrade__{other_r}"], 0)
            self.assertEqual(h2_b[f"price_obs_terms__{other_r}"], 0)
        self.assertEqual(h2_b["formal_upgrade_readings"], "T0")

    def test_decision_d_and_f_cvr_never_contaminates_upfront_and_triggers_new_price_obs(self) -> None:
        doc = _base_ledger(
            slug="cvr-guard",
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "not_final", "how_opened_note": "Round 1.", "how_ended_note": "Ended."}],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev("e2", "bid", "b1", "2013-03-10", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e3", "bid", "b1", "2013-03-15", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, cvr={"unquantified": True, "terms": "CVR tied to patent recovery"}, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e4", "bid", "b1", "2013-03-20", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, cvr={"max_value": 1.5, "terms": "Up to $1.50 cash CVR upon FDA milestone"}, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="cvr-guard")
        b_base, b_unq, b_quant = derived.bids
        self.assertEqual((b_base["price_low"], b_base["price_high"], b_base["price_obs__same_price_as_terms"]), (10.0, 10.0, 1))
        self.assertEqual((b_unq["price_low"], b_unq["price_high"], b_unq["cvr_earnout"], b_unq["cvr_unquantified"]), (10.0, 10.0, "Y", 1))
        self.assertIsNone(b_unq["package_low"])
        self.assertEqual((b_unq["same_price_revision"], b_unq["price_obs_terms__T1"]), ("", 1))
        self.assertEqual((b_quant["price_low"], b_quant["price_high"], b_quant["cvr_value"]), (10.0, 10.0, 1.5))
        self.assertEqual((b_quant["package_low"], b_quant["package_high"], b_quant["price_obs_terms__T1"]), (11.5, 11.5, 1))

    def test_t0_route1_markup_persistence_withdrawal_decision_e_and_reentry_spell_reset(self) -> None:
        doc = _base_ledger(
            slug="route1-dec-e-reentry",
            parties=[
                {"id": "b1", "name": "Bidder One", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Bidder Two", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "Opened.", "how_ended_note": "Ended."}],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1", "b2"]),
                _ev("e2", "bid", "b1", "2013-03-05", round_id="r1", upfront={"kind": "point", "val": 12.0}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "concern", "antitrust": True, "exclusivity": "not_stated"}),
                _ev("e5", "bid", "b2", "2013-03-06", round_id="r1", upfront={"kind": "point", "val": 11.0}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e3", "bid", "b1", "2013-03-10", round_id="r1", upfront={"kind": "point", "val": 12.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e6", "withdrew", "b2", "2013-03-12", round_id="r1", exit_reason="other_stated"),
                _ev("e4", "bid", "b1", "2013-03-15", round_id="r1", upfront={"kind": "point", "val": 13.0}, stock={"kind": "exact", "pct": 0}, markup_withdrawn=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e7", "re_entered", "b2", "2013-03-18", round_id="r1"),
                _ev("e8", "bid_reaffirmed", "b2", "2013-03-20", round_id="r1", same_offer_as="e5", has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
            ],
        )
        rep_reentry = ledger_validate.validate_ledger(doc)
        self.assertFalse(rep_reentry.ok)
        self.assertEqual([err.code for err in rep_reentry.mechanical_errors], ["bid.same_offer_across_reentry"])

        clean_doc = copy.deepcopy(doc)
        clean_e8 = clean_doc["events"][-1]
        clean_e8["event_type"] = "bid"
        clean_e8.pop("same_offer_as", None)
        clean_e8["upfront"] = {"kind": "point", "val": 11.0}
        clean_e8["stock"] = {"kind": "exact", "pct": 0}
        self.assertTrue(ledger_validate.validate_ledger(clean_doc).ok)

        derived = ledger_derive.derive_deal(doc, slug="route1-dec-e-reentry")
        by_eid = {b["event_id"]: b for b in derived.bids}
        self.assertEqual((by_eid["e2"]["T0"], by_eid["e2"]["conditions"], by_eid["e2"]["T1"], by_eid["e2"]["T1u"]), ("Formal", "Light", "Formal", "Formal"))
        self.assertEqual((by_eid["e3"]["T0"], by_eid["e3"]["conditions"]), ("Formal", "None"))
        self.assertEqual((by_eid["e4"]["T0"], by_eid["e4"]["T1"]), ("Informal", "Informal"))
        self.assertEqual((by_eid["e8"]["same_price_revision"], by_eid["e8"]["price_obs_terms__T1"]), ("", 1))
        self.assertTrue(any(af["code"] == "bid.same_offer_across_reentry" for af in derived.audit_flags))

    def test_financing_and_all_cash_persistence_switches(self) -> None:
        # 1. financing_persistence switch carries Contingent across silent revisions, clears on Committed, resets after exit
        doc_fin = _base_ledger(
            slug="fin-persist-switch",
            acquirer_id="b1",
            signed_date="2015-04-07",
            parties=[{"id": "b1", "name": "Sponsor One", "role": "bidder", "bidder_type": "financial"}],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "not_final", "how_opened_note": "Negotiation.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2015-02-19", round_id="r1"),
                _ev("e2", "bid", "b1", "2015-02-19", round_id="r1", upfront={"kind": "point", "val": 19.25}, stock={"kind": "not_stated"}, conditions={"due_diligence": "not_begun", "financing": "contingent", "regulatory": "not_stated", "exclusivity": "requested"}),
                _ev("e3", "bid", "b1", "2015-02-26", round_id="r1", upfront={"kind": "point", "val": 20.05}, stock={"kind": "not_stated"}, has_agreement_markup=True, conditions={"due_diligence": "not_begun", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "required"}),
                _ev("e4", "bid", "b1", "2015-03-15", round_id="r1", upfront={"kind": "point", "val": 20.05}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "complete", "financing": "committed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e5", "bid", "b1", "2015-03-20", round_id="r1", upfront={"kind": "point", "val": 20.10}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "complete", "financing": "contingent", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e6", "withdrew", "b1", "2015-03-22", round_id="r1", exit_reason="other_stated"),
                _ev("e7", "re_entered", "b1", "2015-03-28", round_id="r1"),
                _ev("e8", "bid", "b1", "2015-03-29", round_id="r1", upfront={"kind": "point", "val": 20.25}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_stated", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e9", "merger_agreement_signed", "b1", "2015-04-07", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_fin).ok)
        d_fin = ledger_derive.derive_deal(doc_fin, slug="fin-persist-switch")
        bf = {b["event_id"]: b for b in d_fin.bids}
        self.assertEqual((bf["e3"]["conditions"], bf["e3"]["T1"], bf["e3"]["financing_persistent"], bf["e3"]["T1_fin_persist"]), ("Light", "Formal", "Contingent", "Informal"))
        self.assertEqual((bf["e4"]["financing_persistent"], bf["e4"]["T1_fin_persist"]), ("Committed", "Formal"))
        self.assertEqual((bf["e8"]["financing_persistent"], bf["e8"]["T1_fin_persist"]), ("Not stated", "Formal"))

        # 2. all_cash_persistent switch carries all-cash across silent revisions and resets after exit
        doc_cash = _base_ledger(
            slug="cash-persist-switch",
            acquirer_id="b1",
            signed_date="2016-07-13",
            parties=[{"id": "b1", "name": "Sponsor One", "role": "bidder", "bidder_type": "financial"}],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "announced_final", "how_opened_note": "Launch.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2016-07-01", round_id="r1"),
                _ev("e2", "bid", "b1", "2016-07-08", round_id="r1", upfront={"kind": "point", "val": 19.00}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "committed", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e3", "bid", "b1", "2016-07-09", round_id="r1", upfront={"kind": "point", "val": 19.25}, stock={"kind": "not_stated"}, has_agreement_markup=True, conditions={"due_diligence": "not_stated", "financing": "committed", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e4", "withdrew", "b1", "2016-07-10", round_id="r1", exit_reason="other_stated"),
                _ev("e5", "re_entered", "b1", "2016-07-11", round_id="r1"),
                _ev("e6", "bid", "b1", "2016-07-12", round_id="r1", upfront={"kind": "point", "val": 19.50}, stock={"kind": "not_stated"}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "committed", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e7", "merger_agreement_signed", "b1", "2016-07-13", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_cash).ok)
        d_cash = ledger_derive.derive_deal(doc_cash, slug="cash-persist-switch")
        bc = {b["event_id"]: b for b in d_cash.bids}
        self.assertEqual((bc["e2"]["all_cash"], bc["e2"]["all_cash_persistent"]), (1, 1))
        self.assertEqual((bc["e3"]["all_cash"], bc["e3"]["all_cash_persistent"]), (None, 1))
        self.assertEqual((bc["e6"]["all_cash"], bc["e6"]["all_cash_persistent"]), (None, None))
        with tempfile.TemporaryDirectory(prefix="sec-cash-") as tmp:
            root = Path(tmp)
            jp = _write_json_lf(root / "cash.json", doc_cash)
            manifest = ledger_store.build_store([jp], root / "store")
            self.assertIn("all_cash_persistence", {s["id"] for s in manifest["switches"]})
            con = sqlite3.connect(root / "store" / "deals.sqlite")
            try:
                for view in ("v_estimation_bids_t1", "v_estimation_bids_t1_t2"):
                    rows = con.execute(f"SELECT event_id, all_cash, all_cash_persistent FROM {view} ORDER BY event_id").fetchall()
                    self.assertEqual(rows, [("e2", 1, 1), ("e3", None, 1), ("e6", None, None)])
            finally:
                con.close()


# ===========================================================================
# SUITE 3: Cohorts, from_cohort_ids, Option A, All 9 block.* Codes & Store
# ===========================================================================
def _make_pw_transfer_ledger() -> dict[str, Any]:
    """Synthetic P&W-shaped ledger: two NDA cohorts, an aggregate IOI cohort drawing from both, three rounds."""
    parties = [
        {"id": "b1", "name": "Strategic 1", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b2", "name": "Winner Strategic", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b3", "name": "Strategic 3", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b4", "name": "Late Strategic", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b5", "name": "Financial D", "role": "bidder", "bidder_type": "financial"},
        {"id": "b6", "name": "Strategic E", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b7", "name": "Strategic F", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b8", "name": "Strategic G", "role": "bidder", "bidder_type": "strategic"},
        {"id": "b9", "name": "Financial H", "role": "bidder", "bidder_type": "financial"},
        {"id": "c1", "name": "11 strategic NDA signers", "role": "cohort", "bidder_type": "strategic"},
        {"id": "c2", "name": "14 financial NDA signers", "role": "cohort", "bidder_type": "financial"},
        {"id": "c4", "name": "9 written IOI bidders", "role": "cohort", "bidder_type": "mixed"},
    ]
    rounds = [
        {"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "Broad outreach.", "how_ended_note": "9 written IOIs received."},
        {"id": "r2", "process_id": "p1", "round_num": 2, "opening_trigger": "stage_admission", "finality": "not_final", "how_opened_note": "7 IOI bidders invited plus b4.", "how_ended_note": "6 Round 2 bids submitted."},
        {"id": "r3", "process_id": "p1", "round_num": 3, "opening_trigger": "first_final_request", "finality": "announced_final", "how_opened_note": "Invited b2 and b3; excluded b4-b7.", "how_ended_note": "Signed with b2."},
    ]
    bid_kw = {
        "upfront": {"kind": "point", "val": 20.0},
        "stock": {"kind": "exact", "pct": 0},
        "conditions": dict(DEFAULT_COND),
    }
    events = [
        _ev("e1", "round_opened", "target", "2016-03-24", round_id="r1", sets_due_date="2016-05-19"),
        _ev("e2", "nda_signed", "b1", "2016-04-01", round_id="r1"),
        _ev("e3", "nda_signed", "b2", "2016-04-01", round_id="r1"),
        _ev("e4", "nda_signed", "b3", "2016-04-01", round_id="r1"),
        _ev("e5", "nda_signed", "c1", "2016-04-10", round_id="r1", count={"kind": "exact", "n": 11, "excluding_ids": ["b1", "b2", "b3"], "includes_ids": ["b6", "b7", "b8"]}),
        _ev("e6", "nda_signed", "c2", "2016-04-10", round_id="r1", count={"kind": "exact", "n": 14, "includes_ids": ["b5", "b9"]}),
        # Aggregate IOI cohort draws net 7 (9 minus already-live b2, b3) from {c1, c2}
        _ev(
            "e7", "bid", "c4", "2016-05-19", round_id="r1",
            count={"kind": "exact", "n": 9, "includes_ids": ["b2", "b3", "b5", "b6", "b7", "b8", "b9"]},
            from_cohort_ids=["c1", "c2"],
            upfront={"kind": "range", "lo": 18.0, "hi": 23.0},
            stock={"kind": "exact", "pct": 0},
            conditions=dict(DEFAULT_COND),
        ),
        _ev("e8", "deadline", "target", "2016-05-19", round_id="r1", deadline_outcome="enforced"),
        # Round 2 opens; 2 low IOI bidders dropped from c4 (leaving 7), then b4 enters -> 8
        _ev("e12", "round_opened", "target", "2016-06-01", round_id="r2", invited_party_ids=["b2", "b3", "b5", "b6", "b7", "b8", "b9"], sets_due_date="2016-07-20"),
        _ev("e13", "dropped_by_target", "c4", "2016-06-01", round_id="r2", count={"kind": "exact", "n": 2}, exit_reason="lower_than_rivals"),
        _ev("e14", "nda_signed", "b4", "2016-07-10", round_id="r2"),
        _ev("e15", "bid", "b4", "2016-07-12", round_id="r2", **bid_kw),
        _ev("e16", "stage_admission", "b4", "2016-07-14", round_id="r2"),
        # Round 2 bids (b3, b6, b5, b4, b7; b2 late on 07-21); c4 remaining (b8, b9) auto-closed at deadline -> 6
        _ev("e17", "bid", "b3", "2016-07-19", round_id="r2", **bid_kw),
        _ev("e18", "bid", "b6", "2016-07-19", round_id="r2", from_cohort_id="c1", **bid_kw),
        _ev("e19", "bid", "b5", "2016-07-19", round_id="r2", from_cohort_id="c2", **bid_kw),
        _ev("e20", "bid", "b7", "2016-07-19", round_id="r2", from_cohort_id="c1", **bid_kw),
        _ev("e21", "deadline", "target", "2016-07-20", round_id="r2", deadline_outcome="extended_late_bid", last_late_bid_date="2016-07-21"),
        _ev("e24", "bid", "b2", "2016-07-21", round_id="r2", **bid_kw),
        # Round 3 invites b2, b3 and explicitly excludes b4-b7 -> 2
        _ev("e25", "round_opened", "target", "2016-07-27", round_id="r3", invited_party_ids=["b2", "b3"], explicit_exclusion_ids=["b4", "b5", "b6", "b7"]),
        _ev("e26", "dropped_by_target", "b4", "2016-07-27", round_id="r3", exit_reason="lower_than_rivals"),
        _ev("e27", "dropped_by_target", "b5", "2016-07-27", round_id="r3", exit_reason="lower_than_rivals"),
        _ev("e28", "dropped_by_target", "b6", "2016-07-27", round_id="r3", exit_reason="lower_than_rivals"),
        _ev("e29", "dropped_by_target", "b7", "2016-07-27", round_id="r3", exit_reason="lower_than_rivals"),
        # b5 re-enters (-> 3), b6 re-enters (-> 4), b5 withdraws (-> 3), signing closes all (-> 0)
        _ev("e30", "re_entered", "b5", "2016-08-01", round_id="r3"),
        _ev("e31", "bid", "b5", "2016-08-01", round_id="r3", **bid_kw),
        _ev("e32", "re_entered", "b6", "2016-08-01", round_id="r3"),
        _ev("e33", "bid", "b6", "2016-08-01", round_id="r3", **bid_kw),
        _ev("e34", "withdrew", "b5", "2016-08-04", round_id="r3", exit_reason="other_stated"),
        _ev("e35", "bid", "b2", "2016-08-12", round_id="r3", upfront={"kind": "point", "val": 25.0}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
        _ev("e36", "merger_agreement_signed", "b2", "2016-08-12", round_id="r3"),
        _ev("e37", "not_selected_at_signing", "b3", "2016-08-12", round_id="r3", exit_reason="lower_than_rivals"),
    ]
    return _base_ledger(
        slug="pw-transfer",
        acquirer_id="b2",
        signed_date="2016-08-12",
        agreed_upfront_price=25.0,
        parties=parties,
        rounds=rounds,
        events=events,
    )


class TestSuite3CoupledCohortsOptionABlocksAndStore(unittest.TestCase):
    def test_decision_a_count_bounds_and_coupled_cohort_remainder_collapse(self) -> None:
        self.assertEqual(ledger_derive.count_bounds({"kind": "range", "lo": 10, "hi": 12})[:3], (10, 12, None))
        self.assertEqual(ledger_derive.count_bounds({"kind": "nearly", "n": 10})[:3], (1, 9, 9))
        self.assertEqual(ledger_derive.count_bounds({"kind": "nearly", "n": 2})[:3], (1, 1, 1))
        self.assertEqual(ledger_derive.count_bounds({"kind": "approx", "n": 8})[:3], (1, None, 8))
        self.assertEqual(ledger_derive.count_bounds({"kind": "several"})[:3], (2, None, None))
        self.assertEqual(ledger_derive.count_bounds({"kind": "exact", "n": 1, "excluding_ids": ["b1", "b2"]})[:3], (0, 0, 0))

        doc = _base_ledger(
            slug="coupled-cohort",
            acquirer_id=None,
            signed_date=None,
            parties=[
                {"id": "c1", "name": "10 to 12 strategic parties", "role": "cohort", "bidder_type": "strategic"},
                {"id": "b1", "name": "Party A", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Party B", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "Outreach.", "how_ended_note": "Ended."}],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", sets_due_date="2013-04-01"),
                _ev("e2", "nda_signed", "c1", "2013-03-05", round_id="r1", count={"kind": "range", "lo": 10, "hi": 12, "raw_phrase": "10 to 12 parties"}),
                _ev("e3", "bid", "b1", "2013-03-28", round_id="r1", from_cohort_id="c1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e4", "bid", "b2", "2013-03-29", round_id="r1", from_cohort_id="c1", upfront={"kind": "point", "val": 10.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e5", "deadline", "target", "2013-04-01", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "withdrew", "b1", "2013-04-10", round_id="r1", exit_reason="other_stated"),
                _ev("e7", "withdrew", "b2", "2013-04-12", round_id="r1", exit_reason="other_stated"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="coupled-cohort")

        nda_row = next(p for p in derived.participation if p["event_id"] == "e2")
        self.assertEqual((nda_row["live_lo"], nda_row["live_hi"]), (10, 12))
        rem_rows = [p for p in derived.participation if p["event"] == "Did not submit" and p["party_id"] == "c1"]
        self.assertEqual(len(rem_rows), 1)
        self.assertEqual((rem_rows[0]["live_lo"], rem_rows[0]["live_hi"], rem_rows[0]["live_point"]), (2, 2, 2))
        last_exit = next(p for p in derived.participation if p["event_id"] == "e7")
        self.assertEqual((last_exit["live_lo"], last_exit["live_hi"], last_exit["live_point"]), (0, 0, 0))
        self.assertFalse(any(af["code"].startswith("block.") for af in derived.audit_flags))

    def test_from_cohort_ids_cross_cohort_transfer_reproduces_pw_exact_counts(self) -> None:
        """Cross-cohort transfer algebra via from_cohort_ids reproduces exact P&W counts: 25 -> 8 -> 6 -> 2 -> 3 -> 4 -> 3 -> 0."""
        bid_kw = {
            "upfront": {"kind": "point", "val": 20.0},
            "stock": {"kind": "exact", "pct": 0},
            "conditions": dict(DEFAULT_COND),
        }
        doc = _make_pw_transfer_ledger()
        rep = ledger_validate.validate_ledger(doc)
        self.assertTrue(rep.ok, f"P&W fixture validation failed: {[e.to_dict() for e in rep.mechanical_errors]}")
        derived = ledger_derive.derive_deal(doc, slug="pw-transfer")

        self.assertEqual([f for f in derived.audit_flags if f["code"].startswith("block.")], [])
        self.assertEqual([f for f in derived.audit_flags if f["priority"] in ("high", "medium")], [])
        live_by_eid = {e["event_id"]: (e["live_lo"], e["live_hi"], e["live_point"]) for e in derived.events}
        trajectory = [
            live_by_eid[eid]
            for eid in ("e6", "e12", "e14", "e24", "e29", "e30", "e32", "e34", "e37")
        ]
        self.assertEqual(
            trajectory,
            [(25, 25, 25), (9, 9, 9), (8, 8, 8), (6, 6, 6), (2, 2, 2), (3, 3, 3), (4, 4, 4), (3, 3, 3), (0, 0, 0)],
        )

        # Unlinked bid cohort while another cohort is open emits non-blocking high cohort.unlinked_bid_cohort
        doc_unlinked = copy.deepcopy(doc)
        doc_unlinked["events"][6].pop("from_cohort_ids", None)
        d_unlinked = ledger_derive.derive_deal(doc_unlinked, slug="pw-unlinked")
        self.assertTrue(any(f["code"] == "cohort.unlinked_bid_cohort" and f["priority"] == "high" for f in d_unlinked.audit_flags))

        # Contact-only cohort linked via from_cohort_id must NOT emit noisy cohort.from_cohort_not_open
        doc_contact_only = _base_ledger(
            slug="contact-only-cohort",
            acquirer_id="b1",
            signed_date="2014-05-01",
            parties=[
                {"id": "c1", "name": "10 contacted parties", "role": "cohort", "bidder_type": "strategic"},
                {"id": "b1", "name": "Buyer 1", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "announced_final", "how_opened_note": "Outreach.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1"),
                _ev("e2", "contact", "c1", "2014-03-02", round_id="r1", count={"kind": "exact", "n": 10}),
                _ev("e3", "nda_signed", "b1", "2014-03-05", round_id="r1", from_cohort_id="c1"),
                _ev("e4", "bid", "b1", "2014-04-01", round_id="r1", **bid_kw),
                _ev("e5", "merger_agreement_signed", "b1", "2014-05-01", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_contact_only).ok)
        d_co = ledger_derive.derive_deal(doc_contact_only, slug="contact-only-cohort")
        self.assertFalse(any(f["code"] == "cohort.from_cohort_not_open" for f in d_co.audit_flags))
        self.assertFalse(any(f["code"].startswith("block.") for f in d_co.audit_flags))

    def test_priorities_1_through_5_auto_closure_never_left_undo_and_explicit_exclusion(self) -> None:
        doc_a = _base_ledger(
            slug="priorities-1-3-4-5",
            acquirer_id="b1",
            signed_date="2013-06-20",
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Dropped B2", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b3", "name": "NeverLeft B3", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b4", "name": "ExplicitExcl B4", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b5", "name": "MissedDL B5", "role": "bidder", "bidder_type": "financial"},
                {"id": "b6", "name": "LateBid B6", "role": "bidder", "bidder_type": "financial"},
                {"id": "b7", "name": "Finalist B7", "role": "bidder", "bidder_type": "financial"},
                {"id": "c1", "name": "5 NDA parties", "role": "cohort", "bidder_type": "financial"},
            ],
            rounds=[
                {"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "Round 1.", "how_ended_note": "Deadline."},
                {"id": "r2", "process_id": "p1", "round_num": 2, "opening_trigger": "first_final_request", "finality": "announced_final", "how_opened_note": "Round 2.", "how_ended_note": "Signed."},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", sets_due_date="2013-04-01"),
                _ev("e2", "nda_signed", "b1", "2013-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2013-03-02", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2013-03-02", round_id="r1"),
                _ev("e5", "nda_signed", "b4", "2013-03-02", round_id="r1"),
                _ev("e6", "nda_signed", "b5", "2013-03-02", round_id="r1"),
                _ev("e7", "nda_signed", "b6", "2013-03-02", round_id="r1"),
                _ev("e8", "nda_signed", "b7", "2013-03-02", round_id="r1"),
                _ev("e9", "nda_signed", "c1", "2013-03-03", round_id="r1", count={"kind": "exact", "n": 5}),
                _ev("e10", "bid", "b1", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e11", "bid", "b2", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 9.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e12", "bid", "b3", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 9.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e13", "bid", "b4", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 8.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e14", "bid", "b7", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 10.2}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e15", "deadline", "target", "2013-04-01", round_id="r1", deadline_outcome="extended_late_bid", last_late_bid_date="2013-04-04"),
                _ev("e16", "bid", "b6", "2013-04-04", round_id="r1", upfront={"kind": "point", "val": 10.1}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e17", "round_opened", "target", "2013-04-15", round_id="r2", invited_party_ids=["b1", "b6", "b7"], explicit_exclusion_ids=["b4"]),
                _ev("e18", "stage_admission", "b3", "2013-04-20", round_id="r2"),
                _ev("e19", "bid", "b4", "2013-04-22", round_id="r2", uninvited=True, upfront={"kind": "point", "val": 10.3}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e20", "bid", "b1", "2013-06-10", round_id="r2", upfront={"kind": "point", "val": 12.0}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e21", "bid", "b7", "2013-06-10", round_id="r2", upfront={"kind": "point", "val": 11.5}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e22", "withdrew", "b3", "2013-06-12", round_id="r2", exit_reason="would_not_improve"),
                _ev("e23", "withdrew", "b6", "2013-06-12", round_id="r2", exit_reason="would_not_improve"),
                _ev("e24", "merger_agreement_signed", "b1", "2013-06-20", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_a).ok)
        da = ledger_derive.derive_deal(doc_a, slug="priorities-1-3-4-5")
        auto_by_party: dict[str, list[dict[str, Any]]] = {}
        for p in da.participation:
            if p.get("exit_source") == "layer3_auto":
                auto_by_party.setdefault(p["party_id"], []).append(p)

        self.assertEqual([r["event"] for r in auto_by_party.get("b2", [])], ["Dropped by target"])
        self.assertNotIn("b3", auto_by_party)
        self.assertIn("Dropped by target", [r["event"] for r in auto_by_party.get("b4", [])])
        self.assertEqual([r["event"] for r in auto_by_party.get("b5", [])], ["Did not submit"])
        self.assertNotIn("b6", auto_by_party)
        self.assertEqual([r["event"] for r in auto_by_party.get("c1", [])], ["Did not submit"])
        self.assertEqual([r["event"] for r in auto_by_party.get("b7", [])], ["Not selected at signing"])

    def test_clean_option_a_and_ruling_41_guardrails(self) -> None:
        """Ruling 4.1 (silent-only P3; P1 preserved) + clean Option A (non-uninvited, current-spell, no P2, no explicit_exclusion_ids)."""
        bid_kw = {"upfront": {"kind": "point", "val": 19.0}, "stock": {"kind": "exact", "pct": 0}, "conditions": dict(DEFAULT_COND)}

        # 1. Ruling 4.1: reported withdrew after missed P3 deadline stays reported (never moved back to deadline);
        #    P1 stage-opening exclusion DOES supersede later reported withdrew preserving exit_reason;
        #    uninvited bid after P1 does NOT revive b4 and stays non-blocking (no block.bid_after_exit).
        doc_r41 = _base_ledger(
            slug="ruling-41-exits",
            acquirer_id="b1",
            signed_date="2014-05-01",
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "financial"},
                {"id": "b2", "name": "Reported After DL", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b3", "name": "Uninvited Later Stopped", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b4", "name": "Uninvited Unsolicited", "role": "bidder", "bidder_type": "financial"},
                {"id": "b5", "name": "Withdrew On DL", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[
                {"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "R1.", "how_ended_note": "DL."},
                {"id": "r2", "process_id": "p1", "round_num": 2, "opening_trigger": "stage_admission", "finality": "announced_final", "how_opened_note": "R2 invites b1 only.", "how_ended_note": "Signed."},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1", sets_due_date="2014-03-15"),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-03-02", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2014-03-02", round_id="r1"),
                _ev("e5", "nda_signed", "b4", "2014-03-02", round_id="r1"),
                _ev("e6", "nda_signed", "b5", "2014-03-02", round_id="r1"),
                _ev("e7", "bid", "b1", "2014-03-15", round_id="r1", **bid_kw),
                _ev("e8", "bid", "b3", "2014-03-15", round_id="r1", **bid_kw),
                _ev("e9", "bid", "b4", "2014-03-15", round_id="r1", **bid_kw),
                _ev("e10", "deadline", "target", "2014-03-15", round_id="r1", deadline_outcome="enforced"),
                _ev("e11", "withdrew", "b5", "2014-03-15", round_id="r1", exit_reason="value_below_market"),
                _ev("e12", "withdrew", "b2", "2014-03-18", round_id="r1", exit_reason="other_stated"),
                _ev("e13", "round_opened", "target", "2014-03-25", round_id="r2", invited_party_ids=["b1"]),
                _ev("e14", "withdrew", "b3", "2014-03-28", round_id="r2", exit_reason="lower_than_rivals"),
                _ev("e15", "bid", "b4", "2014-03-29", round_id="r2", uninvited=True, **bid_kw),
                _ev("e16", "merger_agreement_signed", "b1", "2014-05-01", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_r41).ok)
        d_r41 = ledger_derive.derive_deal(doc_r41, slug="ruling-41-exits")
        exits_r41 = {p["party_id"]: p for p in d_r41.participation if p["event_type"] in ledger_spec.EXIT_EVENT_TYPES}

        # Ruling 4.1: b2 keeps its reported March 18 withdrew (NOT moved back to March 15 did_not_submit!)
        self.assertEqual((exits_r41["b2"]["event_type"], exits_r41["b2"]["sort_date"], exits_r41["b2"]["inferred"]), ("withdrew", "2014-03-18", ""))
        # b5 same-day withdrew stays explicit withdrew
        self.assertEqual((exits_r41["b5"]["event_type"], exits_r41["b5"]["inferred"]), ("withdrew", ""))
        # Ruling 4.1 exception: b3 P1 stage-opening exclusion supersedes later March 28 report preserving exit_reason
        self.assertEqual((exits_r41["b3"]["event_type"], exits_r41["b3"]["exit_actor"], exits_r41["b3"]["sort_date"], exits_r41["b3"]["exit_reason"]), ("dropped_by_target", "target", "2014-03-25", "Lower offer than rivals"))
        # b4 uninvited bid does NOT undo P1 dropped_by_target and is exempted from block.bid_after_exit
        self.assertEqual((exits_r41["b4"]["event_type"], exits_r41["b4"]["sort_date"]), ("dropped_by_target", "2014-03-25"))
        self.assertFalse(any(f["code"] == "block.bid_after_exit" for f in d_r41.audit_flags))
        self.assertTrue(any(f["code"] == "participation.bid_after_exit" for f in d_r41.audit_flags))

        # 2. Option A positive (Kraton Party J unbroken spell): non-uninvited bid after P3/P1 followed by
        #    explicit non-P5 exit suppresses auto-exit, records low undo audit trace, zero blocks.
        doc_opt_a = _base_ledger(
            slug="kraton-j-option-a",
            acquirer_id="b1",
            signed_date="2021-09-27",
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Party J", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[
                {"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "R1.", "how_ended_note": "DL."},
                {"id": "r2", "process_id": "p1", "round_num": 2, "opening_trigger": "stage_admission", "finality": "announced_final", "how_opened_note": "R2 invites b1.", "how_ended_note": "Signed."},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2021-05-28", round_id="r1", sets_due_date="2021-06-29"),
                _ev("e2", "nda_signed", "b1", "2021-06-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2021-06-05", round_id="r1"),
                _ev("e4", "bid", "b1", "2021-06-29", round_id="r1", **bid_kw),
                _ev("e5", "deadline", "target", "2021-06-29", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "round_opened", "target", "2021-07-06", round_id="r2", invited_party_ids=["b1"]),
                # Party J submits non-uninvited bid July 19 (not in explicit_exclusion_ids), dropped by target July 20
                _ev("e7", "bid", "b2", "2021-07-19", round_id="r2", **bid_kw),
                _ev("e8", "dropped_by_target", "b2", "2021-07-20", round_id="r2", exit_reason="lower_than_rivals"),
                _ev("e9", "merger_agreement_signed", "b1", "2021-09-27", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_opt_a).ok)
        d_oa = ledger_derive.derive_deal(doc_opt_a, slug="kraton-j-option-a")
        b2_exits = [p for p in d_oa.participation if p["party_id"] == "b2" and p["event_type"] in ledger_spec.EXIT_EVENT_TYPES]
        self.assertEqual(len(b2_exits), 1)
        self.assertEqual((b2_exits[0]["event_type"], b2_exits[0]["sort_date"]), ("dropped_by_target", "2021-07-20"))
        self.assertFalse(any(f["code"].startswith("block.") for f in d_oa.audit_flags))
        self.assertTrue(
            any(f["priority"] == "low" and f["code"] == "auto_exit.undo_not_invited" for f in d_oa.audit_flags)
        )

        # 3. Option A negative: Priority 2 (rival_exclusivity) is NEVER undone even by a non-uninvited bid!
        doc_p2 = _base_ledger(
            slug="no-p2-undo",
            acquirer_id="b1",
            signed_date="2014-06-20",
            parties=[
                {"id": "b1", "name": "Exclusive Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Rival B2", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "R1.", "how_ended_note": "Exclusivity."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1", invited_party_ids=["b1", "b2"]),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-03-02", round_id="r1"),
                _ev("e4", "bid", "b1", "2014-04-01", round_id="r1", **bid_kw),
                _ev("e5", "bid", "b2", "2014-04-01", round_id="r1", **bid_kw),
                _ev("e6", "exclusivity_changed", "b1", "2014-05-01", round_id="r1", exclusivity_action="granted", exclusivity_days=30),
                # Non-uninvited bid during exclusivity must NOT undo P2 dropped_by_target -> triggers block.bid_after_exit
                _ev("e7", "bid", "b2", "2014-05-15", round_id="r1", **bid_kw),
                _ev("e8", "dropped_by_target", "b2", "2014-05-16", round_id="r1", exit_reason="terms_or_process"),
                _ev("e9", "merger_agreement_signed", "b1", "2014-06-20", round_id="r1"),
            ],
        )
        d_p2 = ledger_derive.derive_deal(doc_p2, slug="no-p2-undo")
        self.assertTrue(any(f["code"] == "block.bid_after_exit" for f in d_p2.audit_flags))

        # 4. Option A negative: explicit_exclusion_ids on P1 is NEVER revived even by a non-uninvited bid!
        doc_excl = copy.deepcopy(doc_opt_a)
        doc_excl["deal"]["slug"] = "no-explicit-excl-revival"
        doc_excl["events"][5]["explicit_exclusion_ids"] = ["b2"]
        d_excl = ledger_derive.derive_deal(doc_excl, slug="no-explicit-excl-revival")
        self.assertTrue(any(f["code"] == "block.bid_after_exit" for f in d_excl.audit_flags))

        # 5. Option A negative: current-spell boundary — a bid in spell 2 after re_entered never undoes spell 1 P3 exit
        doc_spell = _base_ledger(
            slug="current-spell-only",
            acquirer_id="b1",
            signed_date="2014-06-20",
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Reentrant", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "announced_final", "how_opened_note": "R1.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1", sets_due_date="2014-04-01"),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-03-02", round_id="r1"),
                _ev("e4", "bid", "b1", "2014-03-30", round_id="r1", **bid_kw),
                _ev("e5", "deadline", "target", "2014-04-01", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "re_entered", "b2", "2014-05-01", round_id="r1"),
                _ev("e7", "bid", "b2", "2014-05-05", round_id="r1", **bid_kw),
                _ev("e8", "withdrew", "b2", "2014-05-10", round_id="r1", exit_reason="other_stated"),
                _ev("e9", "merger_agreement_signed", "b1", "2014-06-20", round_id="r1"),
            ],
        )
        d_spell = ledger_derive.derive_deal(doc_spell, slug="current-spell-only")
        b2_spell_exits = [p for p in d_spell.participation if p["party_id"] == "b2" and p["event_type"] in ledger_spec.EXIT_EVENT_TYPES]
        self.assertEqual([e["event_type"] for e in b2_spell_exits], ["did_not_submit", "withdrew"])
        self.assertFalse(any(f["code"].startswith("block.") for f in d_spell.audit_flags))

    def test_decision_c_strict_exit_separation_and_sql_views(self) -> None:
        doc = _base_ledger(
            slug="decision-c-exits",
            acquirer_id="b1",
            signed_date="2013-06-20",
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Reported Dropout", "role": "bidder", "bidder_type": "financial"},
                {"id": "b3", "name": "Inferred Dropout", "role": "bidder", "bidder_type": "financial"},
                {"id": "b4", "name": "Reported Target Drop", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b5", "name": "Not Selected At Signing", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "announced_final", "how_opened_note": "Final round.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", sets_due_date="2013-05-01"),
                _ev("e2", "nda_signed", "b1", "2013-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2013-03-02", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2013-03-02", round_id="r1"),
                _ev("e5", "nda_signed", "b4", "2013-03-02", round_id="r1"),
                _ev("e6", "nda_signed", "b5", "2013-03-02", round_id="r1"),
                _ev("e7", "withdrew", "b2", "2013-04-05", round_id="r1", exit_reason="other_stated"),
                _ev("e8", "dropped_by_target", "b4", "2013-04-10", round_id="r1", exit_reason="lower_than_rivals"),
                _ev("e9", "bid", "b1", "2013-04-30", round_id="r1", upfront={"kind": "point", "val": 12.0}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e10", "bid", "b5", "2013-04-30", round_id="r1", upfront={"kind": "point", "val": 11.5}, stock={"kind": "exact", "pct": 0}, has_agreement_markup=True, conditions={"due_diligence": "complete", "financing": "not_needed", "regulatory": "no_concern", "exclusivity": "not_stated"}),
                _ev("e11", "deadline", "target", "2013-05-01", round_id="r1", deadline_outcome="enforced"),
                _ev("e12", "merger_agreement_signed", "b1", "2013-06-20", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="decision-c-exits")
        exits_by_party = {p["party_id"]: p for p in derived.participation if p["event_type"] in ledger_spec.EXIT_EVENT_TYPES}

        self.assertEqual((exits_by_party["b2"]["exit_actor"], exits_by_party["b2"]["exit__inferred_as_dropout"], exits_by_party["b2"]["exit__inferred_as_censoring"]), ("bidder", "dropout", "dropout"))
        self.assertEqual((exits_by_party["b3"]["exit_actor"], exits_by_party["b3"]["exit__inferred_as_dropout"], exits_by_party["b3"]["exit__inferred_as_censoring"]), ("bidder", "dropout", "censored"))
        for pid in ("b4", "b5"):
            self.assertEqual((exits_by_party[pid]["exit_actor"], exits_by_party[pid]["exit__inferred_as_dropout"], exits_by_party[pid]["exit__inferred_as_censoring"]), ("target", "target_exclusion", "target_exclusion"))

        with tempfile.TemporaryDirectory(prefix="sec-dec-c-") as tmp:
            root = Path(tmp)
            jp = _write_json_lf(root / "decision-c-exits.json", doc)
            store_dir = root / "store"
            ledger_store.build_store([jp], store_dir)
            con = duckdb.connect(":memory:")
            try:
                con.execute(f"ATTACH '{(store_dir / 'deals.sqlite').as_posix()}' AS sec (TYPE sqlite, READ_ONLY)")
                c1_rows = con.execute("SELECT party_id, exit_actor, exit__inferred_as_dropout FROM sec.v_bidder_exits_c1 ORDER BY party_id").fetchall()
                c2_rows = con.execute("SELECT party_id, exit_actor, exit__inferred_as_censoring FROM sec.v_bidder_exits_c2 ORDER BY party_id").fetchall()
            finally:
                con.close()
            self.assertEqual(c1_rows, [("b2", "bidder", "dropout"), ("b3", "bidder", "dropout")])
            self.assertEqual(c2_rows, [("b2", "bidder", "dropout"), ("b3", "bidder", "censored")])

    def test_all_nine_block_codes_and_zero_nda_historical_signing(self) -> None:
        """Explicitly verify all 9 block.* hard-block codes plus CPI 0-NDA historical signing non-blocking high flag."""
        bid_kw = {"upfront": {"kind": "point", "val": 10.0}, "stock": {"kind": "exact", "pct": 0}, "conditions": dict(DEFAULT_COND)}
        r1 = [{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "R1.", "how_ended_note": "Ended."}]

        def _codes(doc: dict[str, Any]) -> set[str]:
            return {f["code"] for f in ledger_derive.derive_deal(doc, slug=doc["deal"]["slug"]).audit_flags}

        # 1 & 7: block.bid_after_exit AND block.zero_live_units (non-uninvited bid after exit with 0 live)
        d1 = _base_ledger(
            slug="blk-bid-after-exit", acquirer_id=None, signed_date=None, rounds=r1,
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-01-02", round_id="r1"),
                _ev("e3", "withdrew", "b1", "2014-01-05", round_id="r1", exit_reason="other_stated"),
                _ev("e4", "bid", "b1", "2014-01-10", round_id="r1", **bid_kw),
            ],
        )
        c1 = _codes(d1)
        self.assertIn("block.bid_after_exit", c1)
        self.assertIn("block.zero_live_units", c1)

        # 2: block.live_after_signing (rival exits after signing, leaving 1 unit live at signing checkpoint)
        d2 = _base_ledger(
            slug="blk-live-after-signing", acquirer_id="b1", signed_date="2014-02-01", rounds=r1,
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Unclosed Rival", "role": "bidder", "bidder_type": "financial"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-01-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-01-03", round_id="r1"),
                _ev("e4", "merger_agreement_signed", "b1", "2014-02-01", round_id="r1"),
                _ev("e5", "withdrew", "b2", "2014-02-05", round_id="r1", exit_reason="other_stated"),
            ],
        )
        self.assertIn("block.live_after_signing", _codes(d2))

        # 3: block.participation_underflow (cohort exits 3 units after entering 2)
        d3 = _base_ledger(
            slug="blk-underflow", acquirer_id=None, signed_date=None, rounds=r1,
            parties=[{"id": "c1", "name": "2 NDA signers", "role": "cohort", "bidder_type": "strategic"}],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2014-01-02", round_id="r1", count={"kind": "exact", "n": 2}),
                _ev("e3", "withdrew", "c1", "2014-01-10", round_id="r1", count={"kind": "exact", "n": 3}, exit_reason="other_stated"),
            ],
        )
        self.assertIn("block.participation_underflow", _codes(d3))

        # 4: block.duplicate_exit
        d4 = _base_ledger(
            slug="blk-dup-exit", acquirer_id=None, signed_date=None, rounds=r1,
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-01-02", round_id="r1"),
                _ev("e3", "withdrew", "b1", "2014-01-05", round_id="r1", exit_reason="other_stated"),
                _ev("e4", "withdrew", "b1", "2014-01-06", round_id="r1", exit_reason="other_stated"),
            ],
        )
        self.assertIn("block.duplicate_exit", _codes(d4))

        # 5: block.exit_no_entry
        d5 = _base_ledger(
            slug="blk-exit-no-entry", acquirer_id=None, signed_date=None, rounds=r1,
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "withdrew", "b1", "2014-01-05", round_id="r1", exit_reason="other_stated"),
            ],
        )
        self.assertIn("block.exit_no_entry", _codes(d5))

        # 6: block.reentry_without_exit
        d6 = _base_ledger(
            slug="blk-reentry-no-exit", acquirer_id=None, signed_date=None, rounds=r1,
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-01-02", round_id="r1"),
                _ev("e3", "re_entered", "b1", "2014-01-05", round_id="r1"),
            ],
        )
        self.assertIn("block.reentry_without_exit", _codes(d6))

        # 8: block.cohort_overcount (from_cohort_ids draws 5 units from parent cohort of size 2)
        d8 = _base_ledger(
            slug="blk-cohort-overcount", acquirer_id=None, signed_date=None, rounds=r1,
            parties=[
                {"id": "c1", "name": "2 NDA signers", "role": "cohort", "bidder_type": "strategic"},
                {"id": "c2", "name": "5 IOI bidders", "role": "cohort", "bidder_type": "strategic"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2014-01-02", round_id="r1", count={"kind": "exact", "n": 2}),
                _ev("e3", "bid", "c2", "2014-01-10", round_id="r1", count={"kind": "exact", "n": 5}, from_cohort_ids=["c1"], **bid_kw),
            ],
        )
        self.assertIn("block.cohort_overcount", _codes(d8))

        # 9: block.signing_no_entry (process HAS prior NDA/bid, then unentered acquirer signs)
        d9 = _base_ledger(
            slug="blk-signing-no-entry", acquirer_id="b1", signed_date="2014-02-01", rounds=r1,
            parties=[
                {"id": "b1", "name": "Unentered Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Prior Entrant", "role": "bidder", "bidder_type": "financial"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b2", "2014-01-02", round_id="r1"),
                _ev("e3", "withdrew", "b2", "2014-01-10", round_id="r1", exit_reason="other_stated"),
                _ev("e4", "merger_agreement_signed", "b1", "2014-02-01", round_id="r1"),
            ],
        )
        self.assertIn("block.signing_no_entry", _codes(d9))

        # CPI Process 1 style 0-NDA / 0-bid historical signing: stage="pre" is now rejected by round.signing_in_pre,
        # while assigning to a numbered round stays valid and keeps non-blocking high participation.signing_no_entry!
        d_cpi_pre = _base_ledger(
            slug="cpi-zero-nda-pre", acquirer_id="b1", signed_date="2010-05-08",
            processes=[{"id": "p1", "process_num": 1}],
            parties=[{"id": "b1", "name": "Comtech", "role": "bidder", "bidder_type": "strategic"}],
            events=[
                _ev("e1", "merger_agreement_signed", "b1", "2010-05-08", stage="pre"),
                _ev("e2", "process_terminated", "target", "2010-09-07", stage="post"),
            ],
            deal_extra={"non_whole_scope_note": "Historical pre-Background signing terminated before whole-company bids."},
        )
        rep_cpi_pre = ledger_validate.validate_ledger(d_cpi_pre)
        self.assertFalse(rep_cpi_pre.ok)
        self.assertTrue(any(i.code == "round.signing_in_pre" for i in rep_cpi_pre.mechanical_errors))

        d_cpi_hist = _base_ledger(
            slug="cpi-zero-nda-historical", acquirer_id="b1", signed_date="2010-05-08",
            processes=[{"id": "p1", "process_num": 1}],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "announced_final", "how_opened_note": "Historical signing.", "how_ended_note": "Terminated."}],
            parties=[{"id": "b1", "name": "Comtech", "role": "bidder", "bidder_type": "strategic"}],
            events=[
                _ev("e1", "round_opened", "target", "2010-05-08", round_id="r1"),
                _ev("e2", "merger_agreement_signed", "b1", "2010-05-08", round_id="r1"),
                _ev("e3", "process_terminated", "target", "2010-09-07", stage="post"),
            ],
            deal_extra={"non_whole_scope_note": "Historical pre-Background signing terminated before whole-company bids."},
        )
        self.assertTrue(ledger_validate.validate_ledger(d_cpi_hist).ok)
        cpi_flags = ledger_derive.derive_deal(d_cpi_hist, slug="cpi-zero-nda-historical").audit_flags
        cpi_codes = {f["code"] for f in cpi_flags}
        self.assertIn("participation.signing_no_entry", cpi_codes)
        self.assertFalse(any(c.startswith("block.") for c in cpi_codes))

    def test_store_build_store_rejects_schema_invalid_and_blocked_deals(self) -> None:
        good_doc = _make_stec_roundtrip_ledger()
        schema_bad_doc = copy.deepcopy(good_doc)
        schema_bad_doc["deal"]["slug"] = "bad-schema-deal"
        schema_bad_doc["events"][2]["party_id"] = "b999"

        blocked_doc = _base_ledger(
            slug="blocked-dup-exit",
            acquirer_id=None,
            signed_date=None,
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "R1.", "how_ended_note": "Ended."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-01-02", round_id="r1"),
                _ev("e3", "bid", "b1", "2014-01-04", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e4", "withdrew", "b1", "2014-01-05", round_id="r1", exit_reason="other_stated"),
                _ev("e5", "withdrew", "b1", "2014-01-06", round_id="r1", exit_reason="other_stated"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(blocked_doc).ok)

        with tempfile.TemporaryDirectory(prefix="sec-store-block-") as tmp:
            root = Path(tmp)
            in_dir = root / "inputs"
            in_dir.mkdir()
            _write_json_lf(in_dir / "stec.json", good_doc)
            _write_json_lf(in_dir / "bad-schema-deal.json", schema_bad_doc)
            _write_json_lf(in_dir / "blocked-dup-exit.json", blocked_doc)
            (in_dir / "corrupt-syntax.json").write_text("{not valid json\n", encoding="utf-8", newline="\n")

            out_dir = root / "store"
            manifest = ledger_store.build_store([in_dir], out_dir)
            self.assertEqual(manifest["deal_count"], 1)
            self.assertEqual(manifest["deals"], ["stec"])
            self.assertEqual(manifest["blocked_deal_count"], 3)

            blocked_by_slug = {b["slug"]: b for b in manifest["blocked_deals"]}
            self.assertEqual(set(blocked_by_slug), {"bad-schema-deal", "blocked-dup-exit", "corrupt-syntax"})
            self.assertEqual(blocked_by_slug["corrupt-syntax"]["reason"], "validation_error")
            self.assertIn("json.parse_error", blocked_by_slug["corrupt-syntax"]["codes"])
            self.assertEqual(blocked_by_slug["bad-schema-deal"]["reason"], "validation_error")
            self.assertTrue(any(c.startswith("fk.") for c in blocked_by_slug["bad-schema-deal"]["codes"]))
            self.assertEqual(blocked_by_slug["blocked-dup-exit"]["reason"], "hard_block")
            self.assertIn("block.duplicate_exit", blocked_by_slug["blocked-dup-exit"]["codes"])

            # None of the 3 blocked deals may appear in SQLite or CSV tables
            con = sqlite3.connect(out_dir / "deals.sqlite")
            try:
                db_deals = [r[0] for r in con.execute("SELECT deal FROM deals ORDER BY deal").fetchall()]
            finally:
                con.close()
            self.assertEqual(db_deals, ["stec"])
            csv_deals = [r["deal"] for r in _read_csv_rows(out_dir / "deal.csv")]
            self.assertEqual(csv_deals, ["stec"])

    def test_auction_screen_partial_cvr_returns_and_schema_valid_cohort_partial_exit(self) -> None:
        # 1. Auction screen uses supported lower bound ONLY (nearly 10 -> lo=1 -> Not met; live_point=9 preserved)
        doc_nearly = _base_ledger(
            slug="nearly-ten-nda",
            acquirer_id=None,
            signed_date=None,
            parties=[{"id": "c1", "name": "Nearly 10 financial parties", "role": "cohort", "bidder_type": "financial"}],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "Outreach.", "how_ended_note": "Ended."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-05", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2014-01-10", round_id="r1", count={"kind": "nearly", "n": 10, "raw_phrase": "nearly ten parties"}),
            ],
        )
        d_nearly = ledger_derive.derive_deal(doc_nearly, slug="nearly-ten-nda")
        self.assertEqual((d_nearly.processes[0]["auction_met"], d_nearly.processes[0]["auction_count_lo"], d_nearly.processes[0]["auction_count_hi"]), (0, 1, 9))
        self.assertEqual(next(p for p in d_nearly.participation if p["event_id"] == "e2")["live_point"], 9)
        self.assertTrue(any(af["code"] == "auction_screen.uncertain_bound" for af in d_nearly.audit_flags))

        # 2. Partial-group CVR does NOT mark CVR/earnout='Y' + $40->$42->$40 keeps returns_to_older_price=0
        doc_cvr_ret = _base_ledger(
            slug="partial-cvr-and-price-return",
            acquirer_id="b1",
            signed_date="2014-06-01",
            parties=[
                {"id": "c1", "name": "3 financial bidders", "role": "cohort", "bidder_type": "financial"},
                {"id": "b1", "name": "Bidder 1", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "R1.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-04-01", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2014-04-02", round_id="r1", count={"kind": "exact", "n": 3}),
                _ev("e3", "bid", "c1", "2014-04-10", round_id="r1", count={"kind": "exact", "n": 3}, upfront={"kind": "range", "lo": 10.0, "hi": 12.0}, cvr={"max_value": 2.0, "terms": "one bidder included $2.00 CVR", "cohort_partial": True}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e4", "bid", "b1", "2014-04-15", round_id="r1", from_cohort_id="c1", upfront={"kind": "point", "val": 40.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e5", "bid", "b1", "2014-04-20", round_id="r1", upfront={"kind": "point", "val": 42.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e6", "bid", "b1", "2014-04-25", round_id="r1", upfront={"kind": "point", "val": 40.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e7", "merger_agreement_signed", "b1", "2014-06-01", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_cvr_ret).ok)
        d_cr = ledger_derive.derive_deal(doc_cvr_ret, slug="partial-cvr-and-price-return")
        bids_cr = {b["event_id"]: b for b in d_cr.bids}
        self.assertEqual((bids_cr["e3"]["cvr_earnout"], bids_cr["e3"]["cvr_cohort_partial"]), ("", 1))
        self.assertIsNone(bids_cr["e3"]["package_low"])
        self.assertEqual((bids_cr["e6"]["price_obs_terms__T1"], bids_cr["e6"]["returns_to_older_price"]), (1, 0))

        # 3. Schema-valid partial cohort-bid (zep 24-5=19): Stage 1 auto-synthesizes the 19 non-submitter exit cleanly
        doc_coh = _base_ledger(
            slug="cohort-partial-exit",
            acquirer_id=None,
            signed_date=None,
            agreed_upfront_price=None,
            agreed_stock_pct=None,
            parties=[
                {"id": "c2", "name": "24 other NDA signers", "role": "cohort", "bidder_type": "mixed"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "competitive_outreach", "finality": "not_final", "how_opened_note": "Broad outreach.", "how_ended_note": "Terminated."}],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1", sets_due_date="2014-04-14"),
                _ev("e2", "nda_signed", "c2", "2014-03-10", round_id="r1", count={"kind": "exact", "n": 24}),
                _ev("e3", "bid", "c2", "2014-04-14", round_id="r1", count={"kind": "exact", "n": 5}, upfront={"kind": "range", "lo": 20.0, "hi": 22.0}, stock={"kind": "not_stated"}, conditions=dict(DEFAULT_COND)),
                _ev("e4", "deadline", "target", "2014-04-14", round_id="r1", deadline_outcome="enforced"),
                _ev("e5", "withdrew", "c2", "2014-06-15", round_id="r1", count={"kind": "exact", "n": 5}, exit_reason="value_below_market"),
                _ev("e6", "process_terminated", "target", "2014-06-26", round_id="r1"),
            ],
        )
        rep_coh = ledger_validate.validate_ledger(doc_coh)
        self.assertTrue(rep_coh.ok, f"doc_coh must be schema-valid: {[e.to_dict() for e in rep_coh.mechanical_errors]}")
        d_coh = ledger_derive.derive_deal(doc_coh, slug="cohort-partial-exit")
        self.assertEqual([f for f in d_coh.audit_flags if f["priority"] in ("high", "medium")], [])
        auto_19 = next(p for p in d_coh.participation if p["event_type"] == "did_not_submit" and p["party_id"] == "c2")
        self.assertEqual((auto_19["count_lo"], auto_19["count_hi"], auto_19["live_lo"], auto_19["live_hi"]), (19, 19, 5, 5))
        xlsx_coh = ledger_project.project_xlsx_bytes(d_coh)
        wb_coh = openpyxl.load_workbook(io.BytesIO(xlsx_coh), read_only=True)
        try:
            hdr = list(next(wb_coh["Deal ledger"].iter_rows(min_row=1, max_row=1, values_only=True)))
            who_idx = hdr.index("Who")
            who_vals = [row[who_idx] for row in wb_coh["Deal ledger"].iter_rows(min_row=2, values_only=True)]
            self.assertIn("24 other NDA signers", who_vals)
            self.assertTrue(all("remaining" not in str(w).lower() for w in who_vals))
        finally:
            wb_coh.close()

        # 4. Unflagged partial-only party with NDA + other_scope_bid emits scope.partial_only_unclosed
        #    and never inflates auction_met
        unflagged_part = _base_ledger(
            slug="unflagged-partial",
            acquirer_id="b1",
            signed_date="2013-06-23",
            parties=[
                {"id": "b1", "name": "WDC", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Unflagged Partial Co", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "announced_final", "how_opened_note": "R1.", "how_ended_note": "Signed."}],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-13", round_id="r1", sets_due_date="2013-04-15"),
                _ev("e2", "nda_signed", "b1", "2013-03-15", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2013-03-16", round_id="r1"),
                _ev("e4", "bid", "b1", "2013-04-10", round_id="r1", upfront={"kind": "point", "val": 6.85}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e5", "other_scope_bid", "b2", "2013-04-12", round_id="r1", other_scope={"scope": "Division X", "consideration": "$10M cash"}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e6", "deadline", "target", "2013-04-15", round_id="r1", deadline_outcome="enforced"),
                _ev("e7", "merger_agreement_signed", "b1", "2013-06-23", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(unflagged_part).ok)
        der_unflagged = ledger_derive.derive_deal(unflagged_part, slug="unflagged-partial")
        self.assertIn("scope.partial_only_unclosed", {af["code"] for af in der_unflagged.audit_flags})
        self.assertEqual(der_unflagged.deal["auction_met"], 0)
        self.assertFalse(any(p["party_id"] == "b2" and p.get("exit_source") == "layer3_auto" for p in der_unflagged.participation))

        # 5. build_store carries sibling receipt.json filing provenance
        with tempfile.TemporaryDirectory(prefix="sec-receipt-prov-") as tmp:
            root = Path(tmp)
            cell_dir = root / "runs" / "stec-neon4-r1"
            json_c = _write_json_lf(cell_dir / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            expected_sha = hashlib.sha256(STEC_FILING.read_bytes()).hexdigest()
            _write_json_lf(cell_dir / "receipt.json", {
                "cell": {
                    "deal": "stec",
                    "filing": STEC_FILING.name,
                    "filing_dir": str(STEC_FILING.parent),
                    "filing_sha256": expected_sha,
                },
                "state": "completed",
            })
            manifest = ledger_store.build_store([json_c], root / "store")
            self.assertEqual(manifest["inputs"][0]["filing_sha256"], expected_sha)
            self.assertTrue(manifest["inputs"][0]["filing_path"].endswith(STEC_FILING.name))


# ===========================================================================
# SUITE 4: Sandbox Runner, Sweep Harness, Fetcher & Repo Check Regressions
# ===========================================================================
class TestSuite4RunnerSweepFetcherAndCheckerRegressions(unittest.TestCase):
    def test_run_model_json_prepare_isolation_repair_cap_agy_subagents_and_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-runmodel-") as tmp:
            root = Path(tmp)
            schema_file = root / "schema.json"
            ledger_spec.write_schema_file(schema_file)
            schema_sha = run_model.sha256(schema_file)
            inst_path = REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md"

            # 1. --dry-run prepare leaves target run_dir uncreated
            dry_dir = root / "dry-prepare"
            prep_dry_args = run_model.parser().parse_args([
                "prepare",
                "--provider", "agy",
                "--run-dir", str(dry_dir),
                "--deal", "stec",
                "--filing", STEC_FILING.name,
                "--instruction", str(inst_path),
                "--schema-file", str(schema_file),
                "--dry-run",
            ])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                run_model.prepare(prep_dry_args)
            dry_payload = json.loads(buf.getvalue())
            self.assertTrue(dry_payload["dry_run"])
            self.assertFalse(dry_dir.exists(), "prepare --dry-run must not write run_dir")

            # 2. Real JSON prepare with --schema-file: hashes, LF, POSIX bwrap paths, blind isolation
            run_dir = root / "pass1"
            prep_args = run_model.parser().parse_args([
                "prepare",
                "--provider", "agy",
                "--run-dir", str(run_dir),
                "--deal", "stec",
                "--filing", STEC_FILING.name,
                "--instruction", str(inst_path),
                "--schema-file", str(schema_file),
            ])
            with contextlib.redirect_stdout(io.StringIO()):
                run_model.prepare(prep_args)

            meta_bytes = (run_dir / "metadata.json").read_bytes()
            prompt_bytes = (run_dir / "prompt.txt").read_bytes()
            self.assertNotIn(b"\r", meta_bytes)
            self.assertNotIn(b"\r", prompt_bytes)
            meta = json.loads(meta_bytes.decode("utf-8"))
            self.assertEqual(meta["output_format"], "json")
            self.assertEqual(meta["provider"], "agy")
            self.assertEqual(meta["model"], "gemini-4-neon")
            self.assertEqual(meta["effort"], "xhigh")
            self.assertEqual(meta["instruction_name"], "SEC_Deal_Ledger_Extraction_Instruction.md")
            self.assertEqual(meta["schema_name"], "schema.json")
            self.assertEqual(meta["schema_sha256"], schema_sha)
            self.assertEqual(meta["repair_depth"], 0)
            self.assertTrue((run_dir / "input" / "SEC_Deal_Ledger_Extraction_Instruction.md").is_file())
            self.assertTrue((run_dir / "input" / "schema.json").is_file())

            state_dir = root / "state"
            scratch_dir = root / "scratch"
            state_dir.mkdir()
            scratch_dir.mkdir()
            bwrap_cmd = run_model.bwrap_base(run_dir, "agy", state_dir, scratch_dir)
            mounts = run_model._extract_mounts(bwrap_cmd)
            ro_targets = {m["target"] for m in mounts["ro_bind"]}
            rw_targets = {m["target"] for m in mounts["bind"]}
            work_root = str(run_model.WORK)
            self.assertIn(f"{work_root}/SEC_Deal_Ledger_Extraction_Instruction.md", ro_targets)
            self.assertIn(f"{work_root}/schema.json", ro_targets)
            self.assertIn(f"{work_root}/raw_filing/{STEC_FILING.name}", ro_targets)
            self.assertIn(f"{work_root}/extraction", rw_targets)
            for m in mounts["ro_bind"] + mounts["bind"]:
                self.assertNotIn("\\", m["target"], f"Non-POSIX sandbox target: {m['target']}")
                src_norm = m["source"].replace("\\", "/")
                self.assertNotIn("/ref/", src_norm, f"Blind isolation leak: {src_norm}")
                self.assertNotIn("/extraction/", src_norm.replace(str(run_dir).replace("\\", "/"), ""))

            # 3. launch --dry-run succeeds cleanly; launch WITHOUT --approve-paid MUST refuse!
            launch_dry_args = run_model.parser().parse_args([
                "launch", "--provider", "agy", "--run-dir", str(run_dir), "--dry-run",
            ])
            lbuf = io.StringIO()
            with contextlib.redirect_stdout(lbuf):
                run_model.launch(launch_dry_args)
            lpayload = json.loads(lbuf.getvalue())
            self.assertTrue(lpayload["dry_run"])
            self.assertFalse(lpayload["executed"])
            self.assertFalse((run_dir / "status.json").exists())
            self.assertFalse((run_dir / "launch.json").exists())

            launch_no_approve = run_model.parser().parse_args([
                "launch", "--provider", "agy", "--run-dir", str(run_dir),
            ])
            with self.assertRaises(SystemExit) as cm:
                run_model.launch(launch_no_approve)
            self.assertIn("--approve-paid", str(cm.exception))

            # 4. 1-pass --repair-from cap + <deal>.pre_repair.json preservation + chained repair refusal
            pass1_json = _write_json_lf(run_dir / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            mech_report = _write_json_lf(root / "mechanical_errors.json", {"count": 1, "errors": [{"code": "fk.party_id"}]})
            repair_dir = root / "repair1"
            rep_args = run_model.parser().parse_args([
                "prepare",
                "--provider", "agy",
                "--run-dir", str(repair_dir),
                "--deal", "stec",
                "--filing", STEC_FILING.name,
                "--instruction", str(inst_path),
                "--schema-file", str(schema_file),
                "--repair-from", str(pass1_json),
                "--report", str(mech_report),
            ])
            with contextlib.redirect_stdout(io.StringIO()):
                run_model.prepare(rep_args)

            rep_meta = json.loads((repair_dir / "metadata.json").read_text(encoding="utf-8"))
            pre_backup = repair_dir / "extraction" / "stec.pre_repair.json"
            self.assertEqual(rep_meta["mode"], "repair")
            self.assertEqual(rep_meta["repair_depth"], 1)
            self.assertTrue(pre_backup.is_file())
            self.assertEqual(run_model.sha256(pre_backup), run_model.sha256(pass1_json))

            rep_bwrap = run_model.bwrap_base(repair_dir, "agy", state_dir, scratch_dir)
            rep_ro = {m["target"] for m in run_model._extract_mounts(rep_bwrap)["ro_bind"]}
            self.assertIn(f"{work_root}/extraction/stec.pre_repair.json", rep_ro)

            # Chained repair refusal
            repaired_json = _write_json_lf(repair_dir / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            for bad_src in (repaired_json, pre_backup):
                with self.assertRaises(SystemExit) as rcm:
                    run_model.check_repair_source(bad_src, "stec")
                self.assertIn("refusing chained repair", str(rcm.exception))

            # effort_sweep receipt.json-only repaired cells refused, Pass-1 allowed
            sweep_rep_cell = root / "sweep_repaired_cell"
            sweep_rep_json = _write_json_lf(sweep_rep_cell / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            _write_json_lf(sweep_rep_cell / "receipt.json", {
                "cell": {"id": "stec__neon4", "deal": "stec"},
                "state": "completed",
                "repair": {"attempted": True, "repaired": True, "repair_depth": 1, "pre_repair_sha256": "a" * 64},
            })
            with self.assertRaises(SystemExit) as rcm2:
                run_model.check_repair_source(sweep_rep_json, "stec")
            self.assertIn("refusing chained repair", str(rcm2.exception))

            sweep_pass1_cell = root / "sweep_pass1_cell"
            sweep_pass1_json = _write_json_lf(sweep_pass1_cell / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            _write_json_lf(sweep_pass1_cell / "receipt.json", {
                "cell": {"id": "stec__neon4", "deal": "stec"},
                "state": "completed",
                "repair": {"attempted": False, "repaired": False, "repair_depth": 0, "pre_repair_sha256": None},
            })
            run_model.check_repair_source(sweep_pass1_json, "stec")

            # 5. count_agy_subagents handles empty {"subagents": []} == 0
            self.assertEqual(run_model.count_agy_subagents({"subagents": []}), 0)
            self.assertEqual(run_model.count_agy_subagents({"step_update": {"subagent_info": {"subagents": []}}}), 0)
            self.assertEqual(run_model.count_agy_subagents({"subagents": [{"id": "child-1"}]}), 1)

            # 6. unfinished() and classify_outcome() on repair quota failure & tampered pre_repair backup
            agy_served = f"{rep_meta['model']}-{rep_meta['effort']}"
            repaired_json.unlink()
            self.assertTrue(run_model.unfinished(repair_dir, rep_meta))
            val_missing = run_model.validate_output(repair_dir)
            self.assertEqual(
                run_model.classify_outcome(
                    repair_dir, rep_meta, "agy",
                    validation=val_missing,
                    summary={"status": "SUCCESS", "served_models": [agy_served]},
                    exit_code=0, timed_out=False, cancelled=False, usage_limited=True,
                ),
                ("failed", "usage_limit"),
            )
            _write_json_lf(repair_dir / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            pre_backup.write_text('{"tampered": true}\n', encoding="utf-8", newline="\n")
            self.assertTrue(run_model.unfinished(repair_dir, rep_meta))
            val_tampered = run_model.validate_output(repair_dir)
            self.assertEqual(
                run_model.classify_outcome(
                    repair_dir, rep_meta, "agy",
                    validation=val_tampered,
                    summary={"status": "SUCCESS", "served_models": [agy_served]},
                    exit_code=0, timed_out=False, cancelled=False, usage_limited=False,
                ),
                ("failed", "pre_repair_modified"),
            )

    def test_effort_sweep_plan_dry_run_budget_guards_cooldown_and_cancelled(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-sweep-") as tmp:
            root = Path(tmp)
            pkt = root / "batch_pkt"
            runs_dir = root / "runs"

            # 1. Default neon4 JSON batch plan + run --dry-run (exit 0, zero spend)
            with contextlib.redirect_stdout(io.StringIO()):
                effort_sweep.main([
                    "plan",
                    "--packet", str(pkt),
                    "--filings-root", str(REPO_ROOT / "raw_filing"),
                    "--deals", "mac-gray,kraton,providence-worcester",
                    "--replicates", "1",
                    "--seed", "42",
                ])
            plan_bytes = (pkt / "plan.json").read_bytes()
            self.assertNotIn(b"\r", plan_bytes)
            plan_doc = json.loads(plan_bytes.decode("utf-8"))
            self.assertEqual(len(plan_doc["cells"]), 3)
            self.assertTrue(all(c["output_format"] == "json" for c in plan_doc["cells"]))
            self.assertTrue(all(c["model"] == "gemini-4-neon" and c["effort"] == "xhigh" for c in plan_doc["cells"]))
            self.assertTrue((pkt / "schema.json").is_file())

            dry_out = io.StringIO()
            with contextlib.redirect_stdout(dry_out):
                effort_sweep.main([
                    "run",
                    "--packet", str(pkt),
                    "--runs-dir", str(runs_dir),
                    "--max-cost-usd", "25.00",
                    "--allow-unpriced-provider",
                    "--max-cells", "3",
                    "--dry-run",
                ])
            dry_doc = json.loads(dry_out.getvalue())
            self.assertTrue(dry_doc["dry_run"])
            self.assertFalse(dry_doc["executed"])
            self.assertEqual(dry_doc["pending_cells"], 3)
            self.assertEqual(dry_doc["budget"]["incurred_usd"], 0.0)
            self.assertFalse(runs_dir.exists())

            # 2. Hard refusal without --approve-paid
            with self.assertRaises(SystemExit) as cm:
                effort_sweep.main([
                    "run",
                    "--packet", str(pkt),
                    "--runs-dir", str(runs_dir),
                    "--max-cost-usd", "25.00",
                    "--allow-unpriced-provider",
                    "--max-cells", "3",
                ])
            self.assertIn("--approve-paid", str(cm.exception))

            # 3. Unpriced provider (sol/agy) --allow-unpriced-provider + --max-cells gate
            unpriced_cells = [
                {"id": "c1", "provider": "sol", "model": "gpt-6.2-sol", "effort": "high", "deal": "stec", "filing": STEC_FILING.name},
                {"id": "c2", "provider": "agy", "model": "gemini-4-neon", "effort": "xhigh", "deal": "stec", "filing": STEC_FILING.name},
            ]
            with self.assertRaises(SystemExit):
                effort_sweep.validate_budget(unpriced_cells, max_cost_usd=25.0)
            with self.assertRaises(SystemExit):
                effort_sweep.validate_budget(unpriced_cells, max_cost_usd=25.0, allow_unpriced_provider=True)
            with self.assertRaises(SystemExit):
                effort_sweep.validate_budget(unpriced_cells, max_cost_usd=25.0, allow_unpriced_provider=True, max_cells=1)
            ok_budget = effort_sweep.validate_budget(unpriced_cells, max_cost_usd=25.0, allow_unpriced_provider=True, max_cells=2)
            self.assertEqual(ok_budget["unpriced_pending_cells"], 2)
            self.assertEqual(ok_budget["unpriced_providers"], ["agy", "sol"])

            # 4. usage_limit in RETRYABLE + usage_limit_resets_at + 30s cooldown math
            self.assertIn("usage_limit", effort_sweep.RETRYABLE)
            now_ref = dt.datetime(2026, 5, 1, 11, 50, 0, tzinfo=dt.timezone.utc)
            resets_iso = "2026-05-01T12:00:00Z"
            self.assertEqual(
                effort_sweep.usage_limit_cooldown_until({"usage_limit_resets_at": resets_iso}, now=now_ref),
                dt.datetime(2026, 5, 1, 12, 0, 30, tzinfo=dt.timezone.utc),
            )
            self.assertEqual(effort_sweep.compute_usage_limit_wait({"usage_limit_resets_at": resets_iso}, now=now_ref), 630.0)
            self.assertEqual(
                effort_sweep.usage_limit_cooldown_until({}, now=now_ref),
                now_ref + dt.timedelta(seconds=effort_sweep.USAGE_LIMIT_FALLBACK_COOLDOWN_SECONDS),
            )

            # 5. cancelled terminal handling (excluded from retry_failed, tracked in packet_status & summarize)
            c_cells = plan_doc["cells"][:3]
            c_pkt = root / "cancelled_pkt"
            c_runs = root / "cancelled_runs"
            _write_json_lf(c_pkt / "plan.json", {**plan_doc, "cells": c_cells})
            for idx, (state, reason) in enumerate([("cancelled", "cancelled"), ("failed", "usage_limit"), ("completed", None)]):
                cell = c_cells[idx]
                cdir = c_pkt / "runs" / cell["id"]
                cdir.mkdir(parents=True, exist_ok=True)
                _write_json_lf(cdir / "status.json", {
                    "state": state, "failure_reason": reason, "elapsed_seconds": 12.5,
                    "usage": {"tokens": {"input_tokens": 1000, "output_tokens": 500}, "cost_usd": 0.1},
                    "provider": {"served_models": [cell["model"]], "num_turns": 2},
                })
                _write_json_lf(cdir / "receipt.json", {
                    "cell": cell, "state": state, "failure_reason": reason,
                    "usage_limit_resets_at": "2099-01-01T00:00:00Z" if reason == "usage_limit" else None,
                    "recorded_at": "2026-05-01T12:00:00Z", "mismatches": [],
                    "network_commands": [], "web_or_delegation": [], "check_summary": None, "cost_usd": 0.1,
                })

            pstat_before = effort_sweep.packet_status(c_pkt, c_runs)
            self.assertEqual((pstat_before["counts"]["cancelled"], pstat_before["counts"]["failed"], pstat_before["counts"]["completed"]), (1, 1, 1))
            with contextlib.redirect_stdout(io.StringIO()):
                cooldowns = effort_sweep.retry_failed(c_pkt, c_runs)
            self.assertIn(c_cells[1]["provider"], cooldowns)
            self.assertTrue((c_pkt / "runs" / c_cells[0]["id"] / "receipt.json").is_file())
            self.assertFalse((c_pkt / "runs" / c_cells[1]["id"]).exists())
            self.assertTrue((c_pkt / "retried" / f"{c_cells[1]['id']}-attempt1" / "receipt.json").is_file())

            with contextlib.redirect_stdout(io.StringIO()):
                effort_sweep.summarize(effort_sweep.parser().parse_args(["summarize", "--packet", str(c_pkt)]))
            summary_doc = json.loads((c_pkt / "summary.json").read_text(encoding="utf-8"))
            arm_rec = summary_doc["by_arm"][c_cells[0]["arm"]]
            self.assertEqual(arm_rec["cancelled"], 1)
            self.assertEqual(arm_rec["cancelled_runs"], [c_cells[0]["id"]])
            self.assertNotIn(c_cells[0]["id"], arm_rec["failures"])

    def test_fetch_filing_crlf_decompression_sc_tot_and_manifest_lock(self) -> None:
        sgml = (
            b"CONFORMED SUBMISSION TYPE:\tDEFM14A\r\n"
            b"FILED AS OF DATE:\t\t20130808\r\n"
            b"\r\n"
            b"SUBJECT COMPANY:\r\n"
            b"\tCOMPANY CONFORMED NAME:\tSTEC INC\r\n"
            b"\r\n"
            b"FILER:\r\n"
            b"\tCOMPANY CONFORMED NAME:\tSTEC INC\r\n"
            b"\r\n"
            b"<DOCUMENT>\r\n"
            b"<TYPE>DEFM14A\r\n"
            b"<FILENAME>proxy.htm\r\n"
            b"<DESCRIPTION>DEFINITIVE PROXY STATEMENT\r\n"
            b"<TEXT>\r\n<html><body>Background of the Merger</body></html>\r\n</TEXT>\r\n"
            b"</DOCUMENT>\r\n"
        )
        parsed = fetch_filing.parse_submission(sgml)
        self.assertEqual((parsed["form_type"], parsed["date_filed"], parsed["subject_company"]), ("DEFM14A", "2013-08-08", "STEC INC"))
        self.assertEqual(fetch_filing.default_document(parsed["documents"], "DEFM14A"), "proxy.htm")
        self.assertIn(b"Background of the Merger", fetch_filing.document_bytes(sgml, "proxy.htm"))

        payload = b"<html><body>Background of the Offer: $6.85 per share</body></html>" * 5
        self.assertEqual(fetch_filing._decompress_body(payload, ""), payload)
        self.assertEqual(fetch_filing._decompress_body(gzip.compress(payload), "gzip"), payload)
        self.assertEqual(fetch_filing._decompress_body(gzip.compress(payload), "x-gzip"), payload)
        self.assertEqual(fetch_filing._decompress_body(zlib.compress(payload), "deflate"), payload)
        raw_comp = zlib.compressobj(level=6, wbits=-zlib.MAX_WBITS)
        self.assertEqual(fetch_filing._decompress_body(raw_comp.compress(payload) + raw_comp.flush(), "deflate"), payload)

        sc_cases = [
            ("standard EX-99.(A)(1)(A)", [{"type": "SC TO-T", "filename": "cover.htm", "description": "SC TO-T", "html": True, "background": False}, {"type": "EX-99.(A)(1)(A)", "filename": "otp.htm", "description": "Offer to Purchase", "html": True, "background": True}], "otp.htm"),
            ("dot-separated EX-99.A.1.A", [{"type": "EX-99.A.1.A", "filename": "ex99a1a.htm", "description": "Offer to Purchase", "html": True, "background": True}, {"type": "EX-99.A.1.B", "filename": "ex99a1b.htm", "description": "Letter of Transmittal", "html": True, "background": False}], "ex99a1a.htm"),
            ("roman numeral EX-99.(a)(1)(i)", [{"type": "EX-99.(a)(1)(i)", "filename": "ex99a1i.htm", "description": "Offer to Purchase", "html": True, "background": True}, {"type": "EX-99.(a)(1)(ii)", "filename": "ex99a1ii.htm", "description": "Letter of Transmittal", "html": True, "background": False}], "ex99a1i.htm"),
            ("tier-2 EX-99.(A)(1)", [{"type": "EX-99.(A)(1)", "filename": "offer.htm", "description": "Offer to Purchase", "html": True, "background": True}, {"type": "EX-99.(A)(1)", "filename": "transmittal.htm", "description": "Letter of Transmittal", "html": True, "background": False}], "offer.htm"),
            ("tier-3 generic EX-99", [{"type": "EX-99", "filename": "press.htm", "description": "Press Release", "html": True, "background": False}, {"type": "EX-99", "filename": "offer_to_purchase.htm", "description": "Offer to Purchase", "html": True, "background": True}], "offer_to_purchase.htm"),
        ]
        for label, docs, expected_fn in sc_cases:
            with self.subTest(sc_to_t_variant=label):
                self.assertEqual(fetch_filing.default_document(docs, "SC TO-T"), expected_fn)

        with tempfile.TemporaryDirectory(prefix="sec-mlock-") as tmp:
            mpath = Path(tmp) / "MANIFEST.csv"
            errors: list[BaseException] = []

            def worker(idx: int) -> None:
                try:
                    fetch_filing.upsert_manifest(mpath, {
                        "file": f"deal-{idx}_2024-01-0{idx}_DEFM14A.htm", "deal": f"deal-{idx}",
                        "form_type": "DEFM14A", "date_filed": f"2024-01-0{idx}",
                        "source_url": f"https://www.sec.gov/Archives/edgar/data/{idx}/000000000{idx}-24-000001.txt",
                        "document": f"d{idx}.htm", "fetched_utc": "2026-05-01T00:00:00Z",
                        "bytes": "1234", "sha256": f"{idx:064x}",
                    })
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(1, 7)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual([r["deal"] for r in fetch_filing.read_csv(mpath)], [f"deal-{i}" for i in range(1, 7)])

    def test_repo_check_ssot_guards_catch_corrupted_instruction_and_crlf(self) -> None:
        real_errors: list[str] = []
        repo_check._check_ssot(REPO_ROOT, real_errors)
        self.assertEqual(real_errors, [])
        self.assertIs(effort_sweep.TERMINAL_STATES, run_model.TERMINAL_STATES)
        self.assertIs(effort_sweep.count_agy_subagents, run_model.count_agy_subagents)
        self.assertEqual(tuple(compare_alex.READINGS), tuple(ledger_spec.FORMALITY_READINGS))
        self.assertEqual(tuple(compare_alex.READINGS), tuple(ledger_derive.FORMALITY_READINGS))
        self.assertIn("T1_T2", compare_alex.READINGS)

        with tempfile.TemporaryDirectory(prefix="sec-inst-neg-") as tmp:
            fake_root = Path(tmp)
            (fake_root / "_dev" / "alignment_sprint").mkdir(parents=True)
            (fake_root / "SEC_Deal_Ledger_Extraction_Instruction.md").write_bytes(
                "# Reading a merger filing (v1.4)\r\nVersion 1 \u2014 bad em dash\r\n".encode("utf-8")
            )
            (fake_root / "_dev" / "alignment_sprint" / "DECISIONS.md").write_text(
                f"Instruction SHA-256 `{'0' * 64}`\n",
                encoding="utf-8",
                newline="\n",
            )
            neg_errors: list[str] = []
            repo_check._check_instruction_doc(fake_root, neg_errors)
            joined = "\n".join(neg_errors)
            self.assertIn("CR/CRLF", joined)
            self.assertIn("em dash", joined)
            self.assertIn("Version 1", joined)
            self.assertIn("expected 'v2.0'", joined)
            self.assertIn("DECISIONS.md latest Instruction SHA-256", joined)


BID_KW = {
    "upfront": {"kind": "point", "val": 20.0},
    "stock": {"kind": "exact", "pct": 0},
    "conditions": dict(DEFAULT_COND),
}


def _rnd(num: int, trigger: str = "competitive_outreach", *, finality: str = "not_final") -> dict[str, Any]:
    return {
        "id": f"r{num}", "process_id": "p1", "round_num": num, "opening_trigger": trigger,
        "finality": finality, "how_opened_note": "Opened.", "how_ended_note": "Ended.",
    }


def _live_by_event(derived: Any) -> dict[str, tuple[int, int | None, int | None]]:
    return {p["event_id"]: (p["live_lo"], p["live_hi"], p["live_point"]) for p in derived.participation}


def _block_codes(derived: Any) -> list[str]:
    return sorted({f["code"] for f in derived.audit_flags if f["code"].startswith("block.")})


def _synthetic_exits(derived: Any, party_id: str) -> list[tuple[str, str, str]]:
    return [
        (e["event_type"], e["inferred_basis"], e["sort_date"])
        for e in derived.events
        if e["is_synthetic"] and e["party_id"] == party_id
    ]


class TestSuite5LiveRivalRecountAndMalformedInput(unittest.TestCase):
    """PR #35 fix round: direct live-rival recount, cohort-bid membership, unentered exits, rulings 6A/6B, wrong-typed input."""

    def test_open_ended_partial_cohort_exit_lowers_only_its_own_cohort(self) -> None:
        parties = [
            {"id": "b1", "name": "Buyer", "role": "bidder", "bidder_type": "strategic"},
            {"id": "c1", "name": "5 strategic parties", "role": "cohort", "bidder_type": "strategic"},
            {"id": "c2", "name": "10 financial parties", "role": "cohort", "bidder_type": "financial"},
        ]

        def derive(first_exit_n: int, with_remainder: bool) -> Any:
            events = [
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2013-03-04", round_id="r1"),
                _ev("e3", "nda_signed", "c1", "2013-03-05", round_id="r1", count={"kind": "exact", "n": 5}),
                _ev("e4", "nda_signed", "c2", "2013-03-06", round_id="r1", count={"kind": "exact", "n": 10}),
                _ev("e5", "withdrew", "c1", "2013-03-10", round_id="r1", count={"kind": "at_least", "n": first_exit_n}, exit_reason="not_stated"),
            ]
            if with_remainder:
                events.append(_ev("e6", "withdrew", "c1", "2013-03-12", round_id="r1", count={"kind": "cohort_remainder"}, exit_reason="not_stated"))
            events += [
                _ev("e7", "withdrew", "c2", "2013-03-20", round_id="r1", count={"kind": "cohort_remainder"}, exit_reason="not_stated"),
                _ev("e8", "bid", "b1", "2013-04-01", round_id="r1", **BID_KW),
                _ev("e9", "merger_agreement_signed", "b1", "2013-05-01", round_id="r1"),
            ]
            doc = _base_ledger(slug="open-ended-exit", signed_date="2013-05-01", parties=parties, rounds=[_rnd(1)], events=events)
            self.assertTrue(ledger_validate.validate_ledger(doc).ok)
            return ledger_derive.derive_deal(doc, slug="open-ended-exit")

        # "At least 1" of c1 leaves: c1's own lower bound falls to 0; b1 (1) and c2 (10) keep theirs.
        stepwise = derive(1, with_remainder=True)
        live = _live_by_event(stepwise)
        self.assertEqual(live["e4"], (16, 16, 16))
        self.assertEqual(live["e5"], (11, 15, None))
        self.assertEqual(live["e6"], (11, 11, 11))
        self.assertEqual(live["e7"], (1, 1, 1))
        self.assertEqual(live["e9"], (0, 0, 0))
        self.assertEqual(_block_codes(stepwise), [])

        # "At least 5" of an exact-5 cohort closes it in one step.
        single_step = derive(5, with_remainder=False)
        self.assertEqual(_live_by_event(single_step)["e5"], (11, 11, 11))
        self.assertEqual(_block_codes(single_step), [])

    def test_bidders_named_in_an_aggregate_cohort_bid_are_not_auto_exited(self) -> None:
        parties = [
            {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
            {"id": "b2", "name": "Rival Two", "role": "bidder", "bidder_type": "strategic"},
            {"id": "b3", "name": "Rival Three", "role": "bidder", "bidder_type": "strategic"},
            {"id": "c1", "name": "4 other NDA signers", "role": "cohort", "bidder_type": "strategic"},
            {"id": "c4", "name": "3 IOI bidders", "role": "cohort", "bidder_type": "strategic"},
        ]
        rounds = [_rnd(1), _rnd(2, "stage_admission")]
        ndas = [
            _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1", sets_due_date="2014-02-01"),
            _ev("e2", "nda_signed", "b1", "2014-01-05", round_id="r1"),
            _ev("e3", "nda_signed", "b2", "2014-01-05", round_id="r1"),
            _ev("e4", "nda_signed", "b3", "2014-01-05", round_id="r1"),
        ]
        nda_cohort = _ev("e5", "nda_signed", "c1", "2014-01-06", round_id="r1", count={"kind": "exact", "n": 4, "excluding_ids": ["b1", "b2", "b3"]})
        early_bids = [
            _ev("e6", "bid", "b1", "2014-01-20", round_id="r1", **BID_KW),
            _ev("e7", "bid", "b2", "2014-01-20", round_id="r1", **BID_KW),
        ]
        due = _ev("e9", "deadline", "target", "2014-02-01", round_id="r1", deadline_outcome="enforced")
        # Aggregate bid naming b2 and b3; the target answers the cohort, not b3 by name.
        cohort_bid = {"count": {"kind": "exact", "n": 3, "includes_ids": ["b2", "b3"]}, "from_cohort_ids": ["c1"], **BID_KW}
        closing = [
            _ev("e20", "bid", "b1", "2014-03-20", round_id="r2", **BID_KW),
            _ev("e21", "merger_agreement_signed", "b1", "2014-04-01", round_id="r2"),
            _ev("e22", "not_selected_at_signing", "c4", "2014-04-01", round_id="r2", count={"kind": "cohort_remainder"}, exit_reason="lower_than_rivals"),
        ]

        def feedback(date: str, round_id: str) -> dict[str, Any]:
            return _ev("e12", "other_material_event", "c4", date, round_id=round_id, material_kind="price_feedback")

        cases = {
            # b3 is left off the Round 2 invite list, then bids inside the cohort bid.
            "not_invited_undo": ndas + [nda_cohort] + early_bids + [
                _ev("e8", "bid", "b3", "2014-01-20", round_id="r1", **BID_KW),
                due,
                _ev("e10", "round_opened", "target", "2014-03-01", round_id="r2", invited_party_ids=["b1", "b2", "c1"]),
                _ev("e11", "bid", "c4", "2014-03-10", round_id="r2", **cohort_bid),
                feedback("2014-03-12", "r2"),
            ] + closing,
            # b3 misses the due date, then bids late inside the cohort bid before the next round.
            "late_bid_undo": ndas + [nda_cohort] + early_bids + [
                due,
                _ev("e11", "bid", "c4", "2014-02-05", round_id="r1", **cohort_bid),
                feedback("2014-02-06", "r1"),
                _ev("e13", "round_opened", "target", "2014-03-01", round_id="r2"),
            ] + closing,
            # b3 misses the due date, then bids inside the cohort bid in a later round of the same spell.
            "later_round_bid": ndas + [
                _ev("e5", "contact", "c1", "2014-01-06", round_id="r1", count={"kind": "exact", "n": 4}),
            ] + early_bids + [
                due,
                _ev("e13", "round_opened", "target", "2014-03-01", round_id="r2"),
                _ev("e11", "bid", "c4", "2014-03-10", round_id="r2", **cohort_bid),
                feedback("2014-03-12", "r2"),
            ] + closing,
        }
        for name, events in cases.items():
            with self.subTest(case=name):
                doc = _base_ledger(slug=name.replace("_", "-"), signed_date="2014-04-01", agreed_upfront_price=20.0, parties=parties, rounds=rounds, events=events)
                rep = ledger_validate.validate_ledger(doc)
                self.assertTrue(rep.ok, [e.to_dict() for e in rep.mechanical_errors])
                derived = ledger_derive.derive_deal(doc, slug=doc["deal"]["slug"])
                self.assertEqual(_synthetic_exits(derived, "b3"), [("not_selected_at_signing", "open_at_signing", "2014-04-01")])
                self.assertEqual(_block_codes(derived), [])

        # A late aggregate bid drawing on c1 keeps c1 open until that bid, not the earlier due date.
        late_draw = _base_ledger(
            slug="late-cohort-draw", signed_date="2014-04-01", agreed_upfront_price=20.0, rounds=rounds,
            parties=[p for p in parties if p["id"] in ("b1", "c1", "c4")],
            events=[
                _ev("e1", "round_opened", "target", "2014-01-01", round_id="r1", sets_due_date="2014-02-01"),
                _ev("e2", "nda_signed", "b1", "2014-01-05", round_id="r1"),
                _ev("e5", "nda_signed", "c1", "2014-01-06", round_id="r1", count={"kind": "exact", "n": 4, "excluding_ids": ["b1"]}),
                _ev("e6", "bid", "b1", "2014-01-20", round_id="r1", **BID_KW),
                _ev("e9", "deadline", "target", "2014-02-01", round_id="r1", deadline_outcome="extended_late_bid", last_late_bid_date="2014-02-03"),
                _ev("e11", "bid", "c4", "2014-02-03", round_id="r1", count={"kind": "exact", "n": 2}, from_cohort_ids=["c1"], **BID_KW),
                _ev("e13", "round_opened", "target", "2014-03-01", round_id="r2", invited_party_ids=["b1", "c4"]),
            ] + closing,
        )
        self.assertTrue(ledger_validate.validate_ledger(late_draw).ok)
        d_late = ledger_derive.derive_deal(late_draw, slug="late-cohort-draw")
        self.assertEqual(_synthetic_exits(d_late, "c1"), [("did_not_submit", "cohort_non_submitter", "2014-02-03")])
        self.assertEqual(_block_codes(d_late), [])

        # P&W shape without the Round 2 invite list: b3's Round 1 bid sits inside the c4 aggregate bid.
        pw = _make_pw_transfer_ledger()
        pw["events"] = [e for e in pw["events"] if e["id"] not in ("e17", "e37")]
        next(e for e in pw["events"] if e["id"] == "e12").pop("invited_party_ids")
        self.assertTrue(ledger_validate.validate_ledger(pw).ok)
        d_pw = ledger_derive.derive_deal(pw, slug="pw-no-invite-list")
        self.assertNotIn(("did_not_submit", "missed_deadline", "2016-05-19"), _synthetic_exits(d_pw, "b3"))
        self.assertEqual(_live_by_event(d_pw)["e12"], (9, 9, 9))
        self.assertEqual(_block_codes(d_pw), [])

    def test_unentered_exit_needs_an_open_cohort_it_could_belong_to(self) -> None:
        def derive(cohort_type: str, excluding: list[str]) -> Any:
            count: dict[str, Any] = {"kind": "exact", "n": 10}
            if excluding:
                count["excluding_ids"] = excluding
            doc = _base_ledger(
                slug="unentered-exit", signed_date="2013-05-01", rounds=[_rnd(1)],
                parties=[
                    {"id": "b1", "name": "Buyer", "role": "bidder", "bidder_type": "strategic"},
                    {"id": "b2", "name": "Fund X", "role": "bidder", "bidder_type": "financial"},
                    {"id": "c1", "name": "10 parties", "role": "cohort", "bidder_type": cohort_type},
                ],
                events=[
                    _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1"),
                    _ev("e2", "nda_signed", "c1", "2013-03-05", round_id="r1", count=count),
                    _ev("e3", "nda_signed", "b1", "2013-03-06", round_id="r1", outside_cohorts=True),
                    _ev("e4", "withdrew", "b2", "2013-03-10", round_id="r1", exit_reason="not_stated"),
                    _ev("e5", "bid", "b1", "2013-04-01", round_id="r1", **BID_KW),
                    _ev("e6", "withdrew", "c1", "2013-04-10", round_id="r1", count={"kind": "cohort_remainder"}, exit_reason="not_stated"),
                    _ev("e7", "merger_agreement_signed", "b1", "2013-05-01", round_id="r1"),
                ],
            )
            self.assertTrue(ledger_validate.validate_ledger(doc).ok)
            return ledger_derive.derive_deal(doc, slug="unentered-exit")

        # No eligible cohort (wrong bidder type, or the cohort excludes b2 by name): blocked, nothing subtracted.
        for name, cohort_type, excluding in (("wrong_type", "strategic", []), ("excluded_by_name", "financial", ["b2"])):
            with self.subTest(case=name):
                derived = derive(cohort_type, excluding)
                live = _live_by_event(derived)
                self.assertEqual(live["e4"], live["e3"])
                self.assertEqual(_block_codes(derived), ["block.exit_no_entry"])
                self.assertEqual(live["e7"], (0, 0, 0))

        # An eligible cohort absorbs the exit: one fewer live rival, flagged for review, no block.
        absorbed = derive("financial", [])
        live = _live_by_event(absorbed)
        self.assertEqual((live["e3"], live["e4"]), ((11, 11, 11), (10, 10, 10)))
        self.assertEqual(_block_codes(absorbed), [])
        self.assertTrue(any(f["code"] == "participation.exit_from_cohort_pool" for f in absorbed.audit_flags))

    def test_rulings_6a_stage_admission_party_and_6b_rival_exclusivity_lockout(self) -> None:
        instruction = (REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md").read_text(encoding="utf-8")

        # 6A: stage_admission is recorded under the admitted bidder or cohort, never the target.
        row = next(line for line in instruction.splitlines() if line.startswith("| `stage_admission` |"))
        self.assertNotIn("target", row.split("|")[3])
        doc = _make_stec_roundtrip_ledger()
        round_id = next(e["round_id"] for e in doc["events"] if e.get("round_id"))
        doc["events"].insert(3, _ev("e90", "stage_admission", "target", doc["events"][2]["date"], round_id=round_id, invited_party_ids=["b1"]))
        rep = ledger_validate.validate_ledger(doc)
        self.assertTrue(any(i.code == "event.party_role" and i.event_id == "e90" for i in rep.mechanical_errors))

        # 6B: a rival's executed exclusivity is a lockout date for a later reported exit.
        paragraph = next(line for line in instruction.splitlines() if line.startswith("Close each continuous participation once."))
        self.assertIn("(Priority 1)", paragraph)
        self.assertIn("(Priority 2)", paragraph)
        lockout = _base_ledger(
            slug="rival-exclusivity-lockout", signed_date="2014-06-20", rounds=[_rnd(1)],
            parties=[
                {"id": "b1", "name": "Exclusive Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Rival B2", "role": "bidder", "bidder_type": "strategic"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1", invited_party_ids=["b1", "b2"]),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-03-02", round_id="r1"),
                _ev("e4", "bid", "b1", "2014-04-01", round_id="r1", **BID_KW),
                _ev("e5", "bid", "b2", "2014-04-01", round_id="r1", **BID_KW),
                _ev("e6", "exclusivity_changed", "b1", "2014-05-01", round_id="r1", exclusivity_action="granted", exclusivity_days=30),
                _ev("e7", "withdrew", "b2", "2014-05-16", round_id="r1", exit_reason="other_stated"),
                _ev("e8", "merger_agreement_signed", "b1", "2014-06-20", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(lockout).ok)
        d_lock = ledger_derive.derive_deal(lockout, slug="rival-exclusivity-lockout")
        b2_exits = [p for p in d_lock.participation if p["party_id"] == "b2" and p["event_type"] in ledger_spec.EXIT_EVENT_TYPES]
        self.assertEqual(len(b2_exits), 1)
        self.assertEqual(
            (b2_exits[0]["event_type"], b2_exits[0]["sort_date"], b2_exits[0]["exit_actor"], b2_exits[0]["inferred_basis"]),
            ("dropped_by_target", "2014-05-01", "target", "rival_exclusivity"),
        )
        self.assertEqual(b2_exits[0]["exit_reason"], ledger_spec.EXIT_REASON_TO_EXCEL["other_stated"])
        self.assertEqual(_block_codes(d_lock), [])

    def test_wrong_typed_fields_are_reported_never_raised_and_do_not_abort_a_store_build(self) -> None:
        base = _make_pw_transfer_ledger()
        base["parties"].append({"id": "adv1", "name": "Bank", "role": "financial_adviser"})
        events = {e["id"]: e for e in base["events"]}
        events["e15"]["conditions"]["diligence_2wk_plus"] = True
        events["e17"]["alternative_to"] = "e18"
        base["events"] += [
            _ev("e40", "adviser_engaged", "adv1", "2016-03-20", round_id="r1"),
            _ev("e41", "bid_reaffirmed", "b2", "2016-08-12", round_id="r3", same_offer_as="e35", conditions=dict(DEFAULT_COND)),
        ]

        def text_leaves(node: Any, path: tuple[Any, ...] = ()) -> Any:
            if isinstance(node, dict):
                for key, value in node.items():
                    yield from text_leaves(value, path + (key,))
            elif isinstance(node, list):
                for idx, value in enumerate(node):
                    yield from text_leaves(value, path + (idx,))
            elif isinstance(node, str):
                yield path, node

        checked = 0
        for path, value in list(text_leaves(base)):
            for wrong in ([value], {"x": value}):
                doc = copy.deepcopy(base)
                holder = doc
                for key in path[:-1]:
                    holder = holder[key]
                holder[path[-1]] = wrong
                try:
                    rep = ledger_validate.validate_ledger(doc)
                except Exception as exc:  # the validator must report, never raise
                    self.fail(f"validate_ledger raised {type(exc).__name__} for {path} = {type(wrong).__name__}: {exc}")
                self.assertFalse(rep.ok, f"{path} = {type(wrong).__name__} passed validation")
                checked += 1
        self.assertGreater(checked, 500)

        # One wrong-typed ledger is blocked on its own; the good one still compiles.
        bad_doc = _make_stec_roundtrip_ledger()
        bad_doc["deal"]["slug"] = "wrong-typed-role"
        bad_doc["parties"][0]["role"] = ["bidder"]
        with tempfile.TemporaryDirectory(prefix="sec-store-wrongtype-") as tmp:
            in_dir = Path(tmp) / "inputs"
            in_dir.mkdir()
            _write_json_lf(in_dir / "stec.json", _make_stec_roundtrip_ledger())
            _write_json_lf(in_dir / "wrong-typed-role.json", bad_doc)
            manifest = ledger_store.build_store([in_dir], Path(tmp) / "store")
        self.assertEqual(manifest["deals"], ["stec"])
        self.assertEqual([(b["slug"], b["reason"]) for b in manifest["blocked_deals"]], [("wrong-typed-role", "validation_error")])

    def test_linked_cohort_inherits_announced_final_invitation_for_route2(self) -> None:
        doc = _base_ledger(
            slug="linked-cohort-final-round",
            signed_date="2014-06-20",
            rounds=[_rnd(1), {**_rnd(2, "stage_admission"), "finality": "announced_final"}],
            parties=[
                {"id": "b1", "name": "Buyer One", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Named From Subset", "role": "bidder", "bidder_type": "strategic"},
                {"id": "c1", "name": "Round 1 Strategic Cohort", "role": "cohort", "bidder_type": "strategic"},
                {"id": "c2", "name": "Round 2 Final Bidders", "role": "cohort", "bidder_type": "strategic"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "c1", "2014-03-03", round_id="r1", count={"kind": "exact", "n": 4}),
                _ev("e4", "round_opened", "target", "2014-04-01", round_id="r2", invited_party_ids=["b1", "c1"]),
                _ev("e5", "bid", "b1", "2014-04-15", round_id="r2", **BID_KW),
                _ev("e6", "bid", "c2", "2014-04-15", round_id="r2", count={"kind": "exact", "n": 2}, from_cohort_ids=["c1"], **BID_KW),
                _ev("e7", "withdrew", "c1", "2014-04-15", round_id="r2", count={"kind": "cohort_remainder"}, exit_reason="not_stated"),
                _ev("e8", "bid", "b2", "2014-04-20", round_id="r2", from_cohort_id="c2", **BID_KW),
                _ev("e9", "merger_agreement_signed", "b1", "2014-06-20", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="linked-cohort-final-round")
        self.assertEqual(_block_codes(derived), [])
        by_eid = {b["event_id"]: b for b in derived.bids}
        for eid in ("e6", "e8"):
            self.assertEqual(by_eid[eid]["basis_final_round"], 1, eid)
            self.assertEqual(by_eid[eid]["T0"], "Formal", eid)
            self.assertEqual(by_eid[eid]["T1"], "Formal", eid)
            self.assertEqual(by_eid[eid]["T1_T2"], "Formal", eid)
            self.assertEqual(by_eid[eid]["T3"], "Formal", eid)

    def test_route3_in_definitive_negotiation_persists_until_exit(self) -> None:
        doc = _base_ledger(
            slug="route3-persistence",
            signed_date="2014-06-20",
            rounds=[_rnd(1)],
            parties=[
                {"id": "b1", "name": "Buyer One", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Buyer Two", "role": "bidder", "bidder_type": "strategic"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-03-02", round_id="r1"),
                _ev("e4", "bid", "b1", "2014-04-01", round_id="r1", in_definitive_negotiation=True, **BID_KW),
                _ev("e5", "bid", "b1", "2014-04-10", round_id="r1", upfront={"kind": "point", "val": 11.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e6", "withdrew", "b1", "2014-04-15", round_id="r1", exit_reason="other_stated"),
                _ev("e7", "re_entered", "b1", "2014-05-01", round_id="r1"),
                _ev("e8", "bid", "b1", "2014-05-02", round_id="r1", upfront={"kind": "point", "val": 12.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e9", "bid", "b2", "2014-05-05", round_id="r1", **BID_KW),
                _ev("e10", "merger_agreement_signed", "b2", "2014-06-20", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="route3-persistence")
        self.assertEqual(_block_codes(derived), [])
        by_eid = {b["event_id"]: b for b in derived.bids}
        self.assertEqual((by_eid["e4"]["basis_definitive_neg"], by_eid["e4"]["T1"]), (1, "Formal"))
        self.assertEqual((by_eid["e5"]["basis_definitive_neg"], by_eid["e5"]["T1"]), (1, "Formal"))
        # Exit + re-entry resets Route 3 so e8 requires fresh qualification.
        self.assertEqual((by_eid["e8"]["basis_definitive_neg"], by_eid["e8"]["T1"]), (0, "Informal"))


class TestSuite6Phase1EngineAndLints(unittest.TestCase):
    """Zero-mock real-world contract fixtures for Phase 1 unified engine, bug fixes, normalize(), and lints."""

    def test_petsmart_finalist_merge_uninvited_partner_and_all_five_group_cohort_bugs(self) -> None:
        # 1. PetSmart finalist merge from open cohort: b1 (live single) + b2 (un-emerged in c1) -> b3 (consortium)
        doc_ps = _base_ledger(
            slug="petsmart-merge",
            acquirer_id="b3",
            signed_date="2014-12-14",
            agreed_upfront_price=83.0,
            parties=[
                {"id": "b1", "name": "BC Partners", "role": "bidder", "bidder_type": "financial"},
                {"id": "b2", "name": "La Caisse", "role": "bidder", "bidder_type": "financial"},
                {"id": "b3", "name": "BC Partners Consortium", "role": "bidder", "bidder_type": "financial"},
                {"id": "c1", "name": "3 financial NDA signers", "role": "cohort", "bidder_type": "financial"},
            ],
            rounds=[
                _rnd(1),
                _rnd(2, "stage_admission", finality="announced_final"),
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-08-01", round_id="r1", sets_due_date="2014-10-01"),
                _ev("e2", "nda_signed", "b1", "2014-08-10", round_id="r1"),
                _ev("e3", "nda_signed", "c1", "2014-08-12", round_id="r1", count={"kind": "exact", "n": 3, "includes_ids": ["b2"]}),
                _ev("e4", "bid", "b1", "2014-09-25", round_id="r1", has_agreement_markup=True, in_definitive_negotiation=True, **BID_KW),
                # Merge BEFORE deadline: b2 emerges from c1 (decrementing c1 3->2), live drops 4 -> 3 (b3 + 2 in c1)
                _ev("e5", "bidding_group_changed", "b3", "2014-09-28", round_id="r1", group_change={"action": "merge", "from_party_ids": ["b1", "b2"], "to_party_ids": ["b3"]}),
                _ev("e6", "deadline", "target", "2014-10-01", round_id="r1", deadline_outcome="enforced"),
                # Round 2 invites b1 (pre-merge ancestor of b3): transitive ancestors keeps b3 live!
                _ev("e7", "round_opened", "target", "2014-10-10", round_id="r2", invited_party_ids=["b1"]),
                # Post-merge bid without new markup inherits Route 1 markup & Route 3 def-neg from b1!
                _ev("e8", "bid", "b3", "2014-11-15", round_id="r2", upfront={"kind": "point", "val": 83.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e9", "merger_agreement_signed", "b3", "2014-12-14", round_id="r2"),
            ],
        )
        rep_ps = ledger_validate.validate_ledger(doc_ps)
        self.assertTrue(rep_ps.ok, [e.to_dict() for e in rep_ps.mechanical_errors])
        d_ps = ledger_derive.derive_deal(doc_ps, slug="petsmart-merge")
        self.assertEqual(_block_codes(d_ps), [])
        live_ps = _live_by_event(d_ps)
        self.assertEqual(live_ps["e3"], (4, 4, 4))
        self.assertEqual(live_ps["e5"], (3, 3, 3))  # Bug 1: c1 decremented 3->2, b1 exited, b3 entered => 3
        self.assertEqual(live_ps["e7"], (1, 1, 1))  # Bug 3 (P1): b3 stays live via ancestor b1
        self.assertEqual(_synthetic_exits(d_ps, "b3"), [])
        self.assertEqual(_synthetic_exits(d_ps, "c1"), [("did_not_submit", "cohort_non_submitter", "2014-10-01")])
        e8_bid = next(b for b in d_ps.bids if b["event_id"] == "e8")
        # Bug 3 (Pass 3): b3 inherits markup (Route 1), final-round invite (Route 2), and def-neg (Route 3)
        self.assertEqual((e8_bid["basis_documents"], e8_bid["basis_final_round"], e8_bid["basis_definitive_neg"], e8_bid["T0"]), (1, 1, 1, "Formal"))

        # 2. Uninvited-partner merge case (Bug 4: pre-merge P1/P3 triggers NOT swallowed by later merge)
        doc_uninv = _base_ledger(
            slug="petsmart-uninvited-partner",
            acquirer_id="b3",
            signed_date="2014-12-14",
            agreed_upfront_price=83.0,
            parties=[
                {"id": "b1", "name": "Finalist A", "role": "bidder", "bidder_type": "financial"},
                {"id": "b2", "name": "Dropped Partner B", "role": "bidder", "bidder_type": "financial"},
                {"id": "b3", "name": "Joint BidCo", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2014-08-01", round_id="r1", sets_due_date="2014-10-01"),
                _ev("e2", "nda_signed", "b1", "2014-08-10", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-08-10", round_id="r1"),
                _ev("e4", "bid", "b1", "2014-09-25", round_id="r1", **BID_KW),
                _ev("e5", "deadline", "target", "2014-10-01", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "round_opened", "target", "2014-10-10", round_id="r2", invited_party_ids=["b1"]),
                # b2 missed R1 deadline BEFORE merging with b1 -> pre-merge P3 trigger must fire (not be swallowed)
                _ev("e7", "bidding_group_changed", "b3", "2014-11-01", round_id="r2", group_change={"action": "merge", "from_party_ids": ["b1", "b2"], "to_party_ids": ["b3"]}),
                _ev("e8", "bid", "b3", "2014-11-15", round_id="r2", upfront={"kind": "point", "val": 83.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e9", "merger_agreement_signed", "b3", "2014-12-14", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_uninv).ok)
        d_uninv = ledger_derive.derive_deal(doc_uninv, slug="petsmart-uninvited-partner")
        self.assertEqual(_synthetic_exits(d_uninv, "b2"), [("did_not_submit", "missed_deadline", "2014-10-01")])
        self.assertEqual(_live_by_event(d_uninv)["e7"], (1, 1, 1))
        self.assertEqual(_block_codes(d_uninv), [])

        # 3. Bug 2: already-exited from_party_ids cannot silently re-enter via bidding_group_changed + cohort to_party_ids recounts
        doc_exited_gc = _base_ledger(
            slug="exited-group-change",
            acquirer_id=None,
            signed_date=None,
            rounds=[_rnd(1)],
            parties=[
                {"id": "b1", "name": "Exited A", "role": "bidder", "bidder_type": "financial"},
                {"id": "b2", "name": "New Shell", "role": "bidder", "bidder_type": "financial"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-08-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-08-05", round_id="r1"),
                _ev("e3", "withdrew", "b1", "2014-08-10", round_id="r1", exit_reason="other_stated"),
                _ev("e4", "bidding_group_changed", "b2", "2014-08-15", round_id="r1", group_change={"action": "rename", "from_party_ids": ["b1"], "to_party_ids": ["b2"]}),
            ],
        )
        d_ex_gc = ledger_derive.derive_deal(doc_exited_gc, slug="exited-group-change")
        self.assertIn("block.reentry_without_exit", _block_codes(d_ex_gc))
        self.assertEqual(_live_by_event(d_ex_gc)["e4"], (0, 0, 0))

        # Cohort to_party_ids in bidding_group_changed recounts properly
        doc_coh_gc = _base_ledger(
            slug="cohort-to-party-gc",
            acquirer_id=None,
            signed_date=None,
            rounds=[_rnd(1)],
            parties=[
                {"id": "b1", "name": "Bidder A", "role": "bidder", "bidder_type": "financial"},
                {"id": "c2", "name": "2 split bidders", "role": "cohort", "bidder_type": "financial"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-08-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2014-08-05", round_id="r1"),
                _ev("e3", "bidding_group_changed", "c2", "2014-08-15", round_id="r1", count={"kind": "exact", "n": 2}, group_change={"action": "split", "from_party_ids": ["b1"], "to_party_ids": ["c2"]}),
                _ev("e4", "withdrew", "c2", "2014-08-20", round_id="r1", count={"kind": "cohort_remainder"}, exit_reason="other_stated"),
            ],
        )
        d_cgc = ledger_derive.derive_deal(doc_coh_gc, slug="cohort-to-party-gc")
        self.assertEqual(_live_by_event(d_cgc)["e3"], (2, 2, 2))
        self.assertEqual(_live_by_event(d_cgc)["e4"], (0, 0, 0))
        self.assertEqual(_block_codes(d_cgc), [])

        # 4. Bug 5: un-emerged pending_named_ids are marked exited when their cohort closes
        doc_closed_named = _base_ledger(
            slug="closed-cohort-named",
            acquirer_id=None,
            signed_date=None,
            rounds=[_rnd(1), _rnd(2, "stage_admission")],
            parties=[
                {"id": "c1", "name": "3 NDA signers", "role": "cohort", "bidder_type": "strategic"},
                {"id": "b1", "name": "Other Finalist", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Named Member", "role": "bidder", "bidder_type": "strategic"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-08-01", round_id="r1", sets_due_date="2014-08-15"),
                _ev("e2", "nda_signed", "b1", "2014-08-04", round_id="r1"),
                _ev("e3", "nda_signed", "c1", "2014-08-05", round_id="r1", count={"kind": "exact", "n": 3, "includes_ids": ["b2"]}),
                _ev("e4", "bid", "b1", "2014-08-15", round_id="r1", **BID_KW),
                _ev("e5", "deadline", "target", "2014-08-15", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "round_opened", "target", "2014-08-20", round_id="r2", invited_party_ids=["b1"]),
                # c1 closed at e5 with b2 un-emerged -> b2 is marked exited, so non-uninvited R2 bid without re_entered blocks!
                _ev("e7", "bid", "b2", "2014-08-25", round_id="r2", **BID_KW),
            ],
        )
        d_cn = ledger_derive.derive_deal(doc_closed_named, slug="closed-cohort-named")
        self.assertIn("block.bid_after_exit", _block_codes(d_cn))

    def test_datalink_three_level_nda_ioi_stage_admission_funnel(self) -> None:
        doc = _base_ledger(
            slug="datalink-3-level-funnel",
            acquirer_id="b1",
            signed_date="2016-11-06",
            agreed_upfront_price=11.25,
            parties=[
                {"id": "c1", "name": "10 NDA signers", "role": "cohort", "bidder_type": "mixed"},
                {"id": "c2", "name": "4 IOI bidders", "role": "cohort", "bidder_type": "mixed"},
                {"id": "c3", "name": "2 Round 2 finalists", "role": "cohort", "bidder_type": "mixed"},
                {"id": "b1", "name": "Insight", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2016-06-01", round_id="r1", sets_due_date="2016-07-15"),
                _ev("e2", "nda_signed", "c1", "2016-06-15", round_id="r1", count={"kind": "exact", "n": 10}),
                _ev("e3", "bid", "c2", "2016-07-15", round_id="r1", count={"kind": "exact", "n": 4}, from_cohort_ids=["c1"], upfront={"kind": "range", "lo": 9.5, "hi": 10.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e4", "deadline", "target", "2016-07-15", round_id="r1", deadline_outcome="enforced"),
                _ev("e5", "round_opened", "target", "2016-08-01", round_id="r2", invited_party_ids=["c3"], sets_due_date="2016-09-15"),
                _ev("e6", "stage_admission", "c3", "2016-08-01", round_id="r2", count={"kind": "exact", "n": 2}, from_cohort_ids=["c2"]),
                # b1 emerges in R2 citing 2-hop grandparent c1 -> resolves transitively to active c3 (delta=0) & inherits R2 finality!
                _ev("e7", "bid", "b1", "2016-09-15", round_id="r2", from_cohort_id="c1", upfront={"kind": "point", "val": 11.25}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e8", "deadline", "target", "2016-09-15", round_id="r2", deadline_outcome="enforced"),
                _ev("e9", "merger_agreement_signed", "b1", "2016-11-06", round_id="r2"),
            ],
        )
        rep = ledger_validate.validate_ledger(doc)
        self.assertTrue(rep.ok, [e.to_dict() for e in rep.mechanical_errors])
        derived = ledger_derive.derive_deal(doc, slug="datalink-3-level-funnel")
        self.assertEqual(_block_codes(derived), [])
        live = _live_by_event(derived)
        self.assertEqual(live["e2"], (10, 10, 10))
        self.assertEqual(live["e5"], (4, 4, 4))
        self.assertEqual(live["e7"], (2, 2, 2))  # c2 closed after e6 activating c3(2); b1 emerged from c3 (delta=0)
        self.assertEqual(live["e9"], (0, 0, 0))
        b1_bid = next(b for b in derived.bids if b["event_id"] == "e7")
        self.assertEqual((b1_bid["basis_final_round"], b1_bid["T0"], b1_bid["T3"]), (1, "Formal", "Formal"))

    def test_penford_party_a_uninvited_but_solicited_bids(self) -> None:
        doc = _base_ledger(
            slug="penford-party-a",
            acquirer_id="b1",
            signed_date="2014-10-14",
            agreed_upfront_price=19.0,
            parties=[
                {"id": "b1", "name": "Ingredion", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Party A", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1), _rnd(2, "first_final_request", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2014-07-01", round_id="r1", sets_due_date="2014-08-01"),
                _ev("e2", "nda_signed", "b1", "2014-07-05", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-07-06", round_id="r1"),
                _ev("e4", "bid", "b1", "2014-08-01", round_id="r1", **BID_KW),
                _ev("e5", "bid", "b2", "2014-08-01", round_id="r1", **BID_KW),
                _ev("e6", "deadline", "target", "2014-08-01", round_id="r1", deadline_outcome="enforced"),
                # R2 final round invites ONLY b1; target still contacts Party A (b2) and engages its non-uninvited bid
                _ev("e7", "round_opened", "target", "2014-08-15", round_id="r2", invited_party_ids=["b1"]),
                _ev("e8", "contact", "b2", "2014-08-20", round_id="r2"),
                _ev("e9", "bid", "b2", "2014-09-01", round_id="r2", upfront={"kind": "point", "val": 18.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e10", "bid", "b1", "2014-09-10", round_id="r2", upfront={"kind": "point", "val": 19.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e11", "merger_agreement_signed", "b1", "2014-10-14", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="penford-party-a")
        self.assertEqual(_block_codes(derived), [])
        self.assertTrue(any(f["code"] == "auto_exit.undo_not_invited" and f["party_id"] == "b2" for f in derived.audit_flags))
        # Party A stayed live (never-left undo), closing only at signing, while its R2 bid stays Informal (basis_final_round=0)
        self.assertEqual(_synthetic_exits(derived, "b2"), [("not_selected_at_signing", "open_at_signing", "2014-10-14")])
        b2_r2 = next(b for b in derived.bids if b["event_id"] == "e9")
        b1_r2 = next(b for b in derived.bids if b["event_id"] == "e10")
        self.assertEqual((b2_r2["basis_final_round"], b2_r2["T0"], b2_r2["T1"]), (0, "Informal", "Informal"))
        self.assertEqual((b1_r2["basis_final_round"], b1_r2["T0"], b1_r2["T1"]), (1, "Formal", "Formal"))

    def test_kraton_party_j_without_e43_and_ignored_late_bid_after_enforced_deadline(self) -> None:
        # 1. Kraton Party J without e43: clause (b) extended_late_bid with last_late_bid_date >= bid_sort_date
        #    keeps b2 live; b3 bidding AFTER last_late_bid_date and b4 followed by admission_refused are NOT considered.
        doc_k = _base_ledger(
            slug="kraton-no-e43",
            acquirer_id="b1",
            signed_date="2021-09-27",
            agreed_upfront_price=46.5,
            parties=[
                {"id": "b1", "name": "DL Chemical", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Party J", "role": "bidder", "bidder_type": "financial"},
                {"id": "b3", "name": "Too Late Party", "role": "bidder", "bidder_type": "financial"},
                {"id": "b4", "name": "Refused Party", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2021-05-28", round_id="r1", sets_due_date="2021-06-29"),
                _ev("e2", "nda_signed", "b1", "2021-06-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2021-06-05", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2021-06-05", round_id="r1"),
                _ev("e5", "nda_signed", "b4", "2021-06-05", round_id="r1"),
                _ev("e6", "bid", "b1", "2021-06-29", round_id="r1", **BID_KW),
                _ev("e7", "deadline", "target", "2021-06-29", round_id="r1", deadline_outcome="extended_late_bid", last_late_bid_date="2021-07-02"),
                _ev("e8", "bid", "b4", "2021-07-01", round_id="r1", **BID_KW),
                _ev("e9", "other_material_event", "b4", "2021-07-01", round_id="r1", material_kind="admission_refused"),
                # Party J bids on last_late_bid_date with ZERO e43 engagement or explicit drop -> Clause (b) keeps Party J live!
                _ev("e10", "bid", "b2", "2021-07-02", round_id="r1", **BID_KW),
                # b3 bids AFTER last_late_bid_date with zero engagement -> NOT considered
                _ev("e11", "bid", "b3", "2021-07-05", round_id="r1", **BID_KW),
                _ev("e12", "round_opened", "target", "2021-07-10", round_id="r2", invited_party_ids=["b1", "b2"]),
                _ev("e13", "bid", "b1", "2021-09-20", round_id="r2", upfront={"kind": "point", "val": 46.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e14", "merger_agreement_signed", "b1", "2021-09-27", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_k).ok)
        dk = ledger_derive.derive_deal(doc_k, slug="kraton-no-e43")
        self.assertEqual(_synthetic_exits(dk, "b2"), [("not_selected_at_signing", "open_at_signing", "2021-09-27")])
        self.assertEqual(_synthetic_exits(dk, "b3"), [("did_not_submit", "missed_deadline", "2021-06-29")])
        self.assertEqual(_synthetic_exits(dk, "b4"), [("did_not_submit", "missed_deadline", "2021-06-29")])

        # 2. Ignored late bid after enforced deadline (verifies has_non_p5_exit_after hack is deleted!):
        #    Even with a later explicit withdrew after the late bid, an unengaged late bid after enforced deadline does NOT undo P1!
        doc_ign = _base_ledger(
            slug="ignored-late-enforced",
            acquirer_id="b1",
            signed_date="2021-09-27",
            agreed_upfront_price=46.5,
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Ignored Late Bidder", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2021-05-28", round_id="r1", sets_due_date="2021-06-29"),
                _ev("e2", "nda_signed", "b1", "2021-06-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2021-06-05", round_id="r1"),
                _ev("e4", "bid", "b1", "2021-06-29", round_id="r1", **BID_KW),
                _ev("e5", "deadline", "target", "2021-06-29", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "round_opened", "target", "2021-07-06", round_id="r2", invited_party_ids=["b1"]),
                # Unengaged late bid followed only by withdrew (NOT explicit dropped_by_target!) -> must NOT undo P1!
                _ev("e7", "bid", "b2", "2021-07-19", round_id="r2", **BID_KW),
                _ev("e8", "withdrew", "b2", "2021-07-20", round_id="r2", exit_reason="other_stated"),
                _ev("e9", "merger_agreement_signed", "b1", "2021-09-27", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_ign).ok)
        d_ign = ledger_derive.derive_deal(doc_ign, slug="ignored-late-enforced")
        self.assertEqual(_synthetic_exits(d_ign, "b2"), [("dropped_by_target", "not_invited", "2021-07-06")])
        self.assertIn("block.bid_after_exit", _block_codes(d_ign))

    def test_zep_pw_partial_cohort_remainders_and_same_day_p1_p3_tiebreak(self) -> None:
        # 1. pw 25-9=16 single-cohort partial bid remainder + range cohort (10-12 minus 4 = 6-8)
        doc_pw_part = _base_ledger(
            slug="pw-partial-16",
            acquirer_id=None,
            signed_date=None,
            rounds=[_rnd(1)],
            parties=[
                {"id": "c1", "name": "25 NDA signers", "role": "cohort", "bidder_type": "mixed"},
                {"id": "c2", "name": "10 to 12 strategic NDAs", "role": "cohort", "bidder_type": "strategic"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2016-03-24", round_id="r1", sets_due_date="2016-05-19"),
                _ev("e2", "nda_signed", "c1", "2016-04-10", round_id="r1", count={"kind": "exact", "n": 25}),
                _ev("e3", "nda_signed", "c2", "2016-04-11", round_id="r1", count={"kind": "range", "lo": 10, "hi": 12}),
                _ev("e4", "bid", "c1", "2016-05-19", round_id="r1", count={"kind": "exact", "n": 9}, **BID_KW),
                _ev("e5", "bid", "c2", "2016-05-19", round_id="r1", count={"kind": "exact", "n": 4}, **BID_KW),
                _ev("e6", "deadline", "target", "2016-05-19", round_id="r1", deadline_outcome="enforced"),
                _ev("e7", "process_terminated", "target", "2016-06-01", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_pw_part).ok)
        dp = ledger_derive.derive_deal(doc_pw_part, slug="pw-partial-16")
        self.assertEqual(_block_codes(dp), [])
        ex_c1 = next(p for p in dp.participation if p["party_id"] == "c1" and p["event_type"] == "did_not_submit")
        ex_c2 = next(p for p in dp.participation if p["party_id"] == "c2" and p["event_type"] == "did_not_submit")
        self.assertEqual((ex_c1["count_lo"], ex_c1["count_hi"]), (16, 16))
        self.assertEqual((ex_c2["count_lo"], ex_c2["count_hi"]), (6, 8))
        # After both partial non-submitter exits: c1 has exact 9 left; c2 has honest Decision A interval [10-8, 12-6]=[2, 6] => [11, 15]
        self.assertEqual(_live_by_event(dp)[ex_c2["event_id"]], (11, 15, None))

        # 2. Same-day P1 (round_opened) vs P3 (deadline) event-index chronological tie-breaking
        doc_same_day = _base_ledger(
            slug="same-day-p1-p3",
            acquirer_id="b1",
            signed_date="2020-06-01",
            agreed_upfront_price=30.0,
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Submitter Cut At R2", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b3", "name": "Non-Submitter At DL", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2020-04-01", round_id="r1", sets_due_date="2020-05-01"),
                _ev("e2", "nda_signed", "b1", "2020-04-05", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2020-04-05", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2020-04-05", round_id="r1"),
                _ev("e5", "bid", "b1", "2020-05-01", round_id="r1", **BID_KW),
                _ev("e6", "bid", "b2", "2020-05-01", round_id="r1", **BID_KW),
                # Same date 2020-05-01: deadline FIRST (P3 catches non-submitter b3), round_opened SECOND (P1 catches submitter b2)
                _ev("e7", "deadline", "target", "2020-05-01", round_id="r1", deadline_outcome="enforced"),
                _ev("e8", "round_opened", "target", "2020-05-01", round_id="r2", invited_party_ids=["b1"]),
                _ev("e9", "bid", "b1", "2020-05-20", round_id="r2", upfront={"kind": "point", "val": 30.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e10", "merger_agreement_signed", "b1", "2020-06-01", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_same_day).ok)
        dsd = ledger_derive.derive_deal(doc_same_day, slug="same-day-p1-p3")
        self.assertEqual(_block_codes(dsd), [])
        ex_by_p = {p["party_id"]: p for p in dsd.participation if p["event_type"] in ledger_spec.EXIT_EVENT_TYPES}
        self.assertEqual((ex_by_p["b3"]["event_type"], ex_by_p["b3"]["exit_actor"], ex_by_p["b3"]["inferred_basis"]), ("did_not_submit", "bidder", "missed_deadline"))
        self.assertEqual((ex_by_p["b2"]["event_type"], ex_by_p["b2"]["exit_actor"], ex_by_p["b2"]["inferred_basis"]), ("dropped_by_target", "target", "not_invited"))

    def test_unlinked_nda_absorption_ai_undo_signing_def_neg_and_schema_bans(self) -> None:
        # 1. Unlinked single-bidder nda_signed absorbed into compatible open cohort (+0, cohort.presumed_member, auction_screen=5),
        #    while incompatible type & late-contact entrant add +1
        doc_nda = _base_ledger(
            slug="unlinked-nda-absorb",
            acquirer_id="b1",
            signed_date="2019-06-01",
            agreed_upfront_price=20.0,
            parties=[
                {"id": "c1", "name": "5 financial NDAs", "role": "cohort", "bidder_type": "financial"},
                {"id": "b1", "name": "Unlinked Financial", "role": "bidder", "bidder_type": "financial"},
                {"id": "b2", "name": "Strategic Outsider", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b3", "name": "Late Contact Financial", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1)],
            events=[
                _ev("e1", "round_opened", "target", "2019-03-01", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2019-03-10", round_id="r1", count={"kind": "exact", "n": 5}),
                _ev("e3", "nda_signed", "b1", "2019-03-12", round_id="r1"),  # absorbed into c1 (delta=0)
                _ev("e4", "nda_signed", "b2", "2019-03-15", round_id="r1"),  # incompatible type -> +1 (total 6)
                _ev("e5", "contact", "b3", "2019-03-18", round_id="r1"),
                _ev("e6", "nda_signed", "b3", "2019-03-20", round_id="r1"),  # post-cohort contact -> +1 (total 7)
                _ev("e7", "bid", "b1", "2019-05-01", round_id="r1", **BID_KW),
                _ev("e8", "merger_agreement_signed", "b1", "2019-06-01", round_id="r1"),
                # 2. merger_agreement_signed wires into in_def_neg_state -> post-signing matching bid stays Route 3 Formal!
                _ev("e9", "bid", "b1", "2019-06-10", stage="post", upfront={"kind": "point", "val": 21.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_nda).ok)
        dn = ledger_derive.derive_deal(doc_nda, slug="unlinked-nda-absorb")
        self.assertEqual(_block_codes(dn), [])
        live_n = _live_by_event(dn)
        self.assertEqual(live_n["e2"], (5, 5, 5))
        self.assertEqual(live_n["e3"], (5, 5, 5))  # NOT 6!
        self.assertEqual(live_n["e4"], (6, 6, 6))
        self.assertEqual(live_n["e6"], (7, 7, 7))
        self.assertTrue(any(f["code"] == "cohort.presumed_member" and f["party_id"] == "b1" for f in dn.audit_flags))
        self.assertTrue(any(f["code"] == "cohort.late_contact_entrant" and f["party_id"] == "b3" for f in dn.audit_flags))
        self.assertEqual((dn.processes[0]["auction_count_lo"], dn.processes[0]["auction_count_hi"], dn.processes[0]["auction_met"]), (7, 7, 1))
        e9_bid = next(b for b in dn.bids if b["event_id"] == "e9")
        self.assertEqual((e9_bid["basis_definitive_neg"], e9_bid["T0"]), (1, "Formal"))

        # 3. AI-written inferred exits undergo the exact same never-left undo / lockout checks as auto-exits
        doc_ai_undo = _base_ledger(
            slug="ai-inferred-undo",
            acquirer_id="b1",
            signed_date="2019-06-01",
            agreed_upfront_price=20.0,
            parties=[
                {"id": "b1", "name": "Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Submitted On Time", "role": "bidder", "bidder_type": "financial"},
                {"id": "b3", "name": "Locked Out Rival", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1)],
            events=[
                _ev("e1", "round_opened", "target", "2019-03-01", round_id="r1", sets_due_date="2019-04-01"),
                _ev("e2", "nda_signed", "b1", "2019-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2019-03-02", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2019-03-02", round_id="r1"),
                _ev("e5", "bid", "b1", "2019-04-01", round_id="r1", **BID_KW),
                _ev("e6", "bid", "b2", "2019-04-01", round_id="r1", **BID_KW),
                _ev("e7", "deadline", "target", "2019-04-01", round_id="r1", deadline_outcome="enforced"),
                # Erroneous AI-written inferred did_not_submit on b2 (who DID bid on time) -> undone!
                _ev("e8", "did_not_submit", "b2", "2019-04-01", round_id="r1", inferred=True, inferred_basis="missed_deadline", exit_reason="not_stated"),
                # Same-day rival exclusivity granted to b1 locks out b3 -> AI inferred dropped_by_target NOT undone even if b3 later contacts
                _ev("e9", "exclusivity_changed", "b1", "2019-05-01", round_id="r1", exclusivity_action="granted", exclusivity_days=14),
                _ev("e10", "dropped_by_target", "b3", "2019-05-01", round_id="r1", inferred=True, inferred_basis="not_invited", exit_reason="lower_than_rivals"),
                _ev("e11", "merger_agreement_signed", "b1", "2019-06-01", round_id="r1"),
            ],
        )
        d_ai = ledger_derive.derive_deal(doc_ai_undo, slug="ai-inferred-undo")
        self.assertEqual(_block_codes(d_ai), [])
        self.assertNotIn("e8", [e["event_id"] for e in d_ai.events])  # erroneous AI did_not_submit undone!
        # b2's erroneous April 1 did_not_submit was undone, so b2 stayed live until b1's May 1 rival exclusivity lockout!
        self.assertEqual(_synthetic_exits(d_ai, "b2"), [("dropped_by_target", "rival_exclusivity", "2019-05-01")])

        # 4. exclusivity_changed(granted/extended) bans party_id == "target" (validate + JSON Schema)
        schema = ledger_spec.build_json_schema()
        ev_all_of = schema["$defs"]["event"]["allOf"]
        self.assertTrue(
            any(
                clause.get("if", {}).get("properties", {}).get("event_type", {}).get("const") == "exclusivity_changed"
                and set(clause.get("if", {}).get("properties", {}).get("exclusivity_action", {}).get("enum") or ()) == {"granted", "extended"}
                and clause.get("then", {}).get("properties", {}).get("party_id", {}).get("not", {}).get("const") == "target"
                for clause in ev_all_of
            ),
            "JSON Schema must forbid party_id=='target' on exclusivity_changed(granted/extended)",
        )
        for act in ("granted", "extended"):
            bad_excl = _base_ledger(
                slug=f"excl-target-{act}",
                acquirer_id=None,
                signed_date=None,
                rounds=[_rnd(1)],
                events=[
                    _ev("e1", "round_opened", "target", "2019-03-01", round_id="r1"),
                    _ev("e2", "exclusivity_changed", "target", "2019-04-01", round_id="r1", exclusivity_action=act),
                ],
            )
            rep_ex = ledger_validate.validate_ledger(bad_excl)
            self.assertFalse(rep_ex.ok)
            self.assertTrue(any(i.code == "event.party_role" for i in rep_ex.mechanical_errors))

        # 5. Dead stage_admission.invited_party_ids / explicit_exclusion_ids rejected (validate + JSON Schema)
        self.assertNotIn("invited_party_ids", ledger_spec.EVENT_PAYLOAD_FIELDS_BY_TYPE["stage_admission"])
        self.assertNotIn("explicit_exclusion_ids", ledger_spec.EVENT_PAYLOAD_FIELDS_BY_TYPE["stage_admission"])
        for dead_field in ("invited_party_ids", "explicit_exclusion_ids"):
            bad_sa = _base_ledger(
                slug=f"dead-sa-{dead_field}",
                acquirer_id=None,
                signed_date=None,
                rounds=[_rnd(1)],
                events=[
                    _ev("e1", "round_opened", "target", "2019-03-01", round_id="r1"),
                    _ev("e2", "stage_admission", "b1", "2019-03-05", round_id="r1", **{dead_field: ["b1"]}),
                ],
            )
            rep_sa = ledger_validate.validate_ledger(bad_sa)
            self.assertFalse(rep_sa.ok)
            self.assertTrue(any(i.code == "event.payload_forbidden_for_type" for i in rep_sa.mechanical_errors))

    def test_stage1_replay_idempotence_with_and_without_synthetic_markers(self) -> None:
        pw = _make_pw_transfer_ledger()
        derived = ledger_derive.derive_deal(pw, slug="pw-replay")
        self.assertEqual(_block_codes(derived), [])

        # Directly run synthesize_exits twice AND with all internal '_' keys stripped from unified_events
        doc = ledger_normalize(pw)
        p_num = {p["id"]: int(p["process_num"]) for p in doc["processes"]}
        p_id = {int(p["process_num"]): p["id"] for p in doc["processes"]}
        r_by_id = {r["id"]: r for r in doc["rounds"]}
        r_by_pn = {(r["process_id"], int(r["round_num"])): r["id"] for r in doc["rounds"]}
        pt_by_id = {p["id"]: p for p in doc["parties"]}
        pt_names = {ledger_spec.TARGET_PARTY_ID: "Target", **{p["id"]: p["name"] for p in doc["parties"]}}
        kw = dict(deal_slug="pw-replay", process_num_by_id=p_num, process_id_by_num=p_id, round_by_id=r_by_id, rounds_by_proc_num=r_by_pn, party_by_id=pt_by_id, party_names=pt_names)

        u1, _, _ = ledger_derive.synthesize_exits(doc["events"], **kw)
        u2, _, _ = ledger_derive.synthesize_exits(u1, **kw)
        stripped = [{k: v for k, v in ev.items() if not k.startswith("_")} for ev in u1]
        u3, _, _ = ledger_derive.synthesize_exits(stripped, **kw)
        self.assertEqual([e["id"] for e in u2], [e["id"] for e in u1])
        self.assertEqual([e["id"] for e in u3], [e["id"] for e in u1])

    def test_normalize_and_all_phase1_validation_lints(self) -> None:
        # 1. normalize(): pure, non-mutating, idempotent, preserves whole_company_signing: false & questions: []
        raw = _base_ledger(
            slug="norm-check",
            acquirer_id="b1",
            signed_date="2020-06-01",
            rounds=[_rnd(1)],
            parties=[
                {"id": "b1", "name": "Buyer One", "role": "bidder", "bidder_type": "strategic", "aliases": [], "non_us": False, "note": "   "},
                {"id": "c1", "name": "3 NDA signers", "role": "cohort", "bidder_type": "financial"},
            ],
            events=[
                _ev("e1", "merger_agreement_signed", "b1", "2020-02-15", stage="pre", whole_company_signing=False),
                _ev("e2", "round_opened", "target", "2020-03-01", round_id="r1", inferred=False, note=None),
                _ev("e3", "nda_signed", "b1", "2020-03-02", round_id="r1", count=1, outside_cohorts=False),
                _ev("e4", "nda_signed", "c1", "2020-03-02", round_id="r1", count={"kind": "exact", "n": 3}),
                _ev("e5", "bid", "b1", "2020-04-01", round_id="r1", count={"kind": "exact", "n": 1}, uninvited=False, **BID_KW),
                _ev("e6", "merger_agreement_signed", "b1", "2020-06-01", round_id="r1", whole_company_signing=True),
            ],
            deal_extra={"currency": "USD", "price_unit": "per_share", "earlier_approaches": ""},
        )
        raw["questions"] = []
        raw_snap = copy.deepcopy(raw)
        norm = ledger_normalize(raw)
        self.assertEqual(raw, raw_snap, "normalize() must never mutate raw input")
        self.assertEqual(ledger_normalize(norm), norm, "normalize() must be idempotent")
        self.assertNotIn("currency", norm["deal"])
        self.assertNotIn("price_unit", norm["deal"])
        self.assertNotIn("earlier_approaches", norm["deal"])
        self.assertEqual(norm["questions"], [])
        self.assertNotIn("aliases", norm["parties"][0])
        self.assertNotIn("non_us", norm["parties"][0])
        self.assertNotIn("note", norm["parties"][0])
        self.assertIs(norm["events"][0]["whole_company_signing"], False)  # const: false preserved!
        self.assertNotIn("count", norm["events"][2])
        self.assertIn("count", norm["events"][3])  # cohort count preserved
        self.assertNotIn("count", norm["events"][4])
        self.assertNotIn("whole_company_signing", norm["events"][5])  # true default stripped!
        # Validating norm passes (non-whole-company signing in stage="pre" is allowed; whole-company signing in r1 is allowed)
        rep_norm = ledger_validate.validate_ledger(raw)
        self.assertTrue(rep_norm.ok, [e.to_dict() for e in rep_norm.mechanical_errors])

        # 2. Hard arithmetic check: process.lapse_under_90_days (89 days fails; 90 days passes)
        def _lapse_doc(restart_date: str) -> dict[str, Any]:
            return _base_ledger(
                slug="lapse-check",
                acquirer_id="b1",
                signed_date="2020-12-01",
                processes=[
                    {"id": "p1", "process_num": 1},
                    {"id": "p2", "process_num": 2, "restart_basis": "lapse_inferred", "last_acquirer_contact_date": "2020-03-01"},
                ],
                rounds=[
                    {"id": "r1", "process_id": "p1", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "not_final", "how_opened_note": "P1.", "how_ended_note": "Lapsed."},
                    {"id": "r2", "process_id": "p2", "round_num": 1, "opening_trigger": "single_bidder_launch", "finality": "announced_final", "how_opened_note": "P2.", "how_ended_note": "Signed."},
                ],
                events=[
                    _ev("e1", "round_opened", "target", "2020-02-01", round_id="r1"),
                    _ev("e2", "nda_signed", "b1", "2020-02-10", round_id="r1"),
                    _ev("e3", "contact", "b1", "2020-03-01", round_id="r1"),
                    _ev("e4", "process_restarted", "target", restart_date, process_id="p2", stage="pre"),
                    _ev("e5", "round_opened", "target", restart_date, process_id="p2", round_id="r2"),
                    _ev("e6", "bid", "b1", "2020-11-01", process_id="p2", round_id="r2", **BID_KW),
                    _ev("e7", "merger_agreement_signed", "b1", "2020-12-01", process_id="p2", round_id="r2"),
                ],
                questions=[{
                    "id": "q1", "kind": "process", "question": "Was P2 a restart?", "recommended_answer": "Yes",
                    "rationale": "90-day lapse.", "impact": "Process boundary.", "pages": ["p. 10"], "event_ids": ["e4"],
                }],
            )

        rep_89 = ledger_validate.validate_ledger(_lapse_doc("2020-05-29"))  # 89 days from 2020-03-01
        self.assertFalse(rep_89.ok)
        self.assertTrue(any(i.code == "process.lapse_under_90_days" for i in rep_89.mechanical_errors))
        rep_90 = ledger_validate.validate_ledger(_lapse_doc("2020-05-30"))  # 90 days from 2020-03-01
        self.assertTrue(rep_90.ok, [e.to_dict() for e in rep_90.mechanical_errors])

        # 3. Boilerplate exit ban (exit.silent_auto_closure_boilerplate) vs allowed exits
        for et_ban in ("dropped_by_target", "did_not_submit", "not_selected_at_signing"):
            bad_bp = _base_ledger(
                slug=f"bp-{et_ban}",
                acquirer_id=None,
                signed_date=None,
                rounds=[_rnd(1)],
                events=[
                    _ev("e1", "round_opened", "target", "2020-03-01", round_id="r1"),
                    _ev("e2", "nda_signed", "b1", "2020-03-02", round_id="r1"),
                    _ev("e3", et_ban, "b1", "2020-04-01", round_id="r1", inferred=True, inferred_basis="missed_deadline", exit_reason="not_stated"),
                ],
            )
            rep_bp = ledger_validate.validate_ledger(bad_bp)
            self.assertFalse(rep_bp.ok, et_ban)
            self.assertTrue(any(i.code == "exit.silent_auto_closure_boilerplate" for i in rep_bp.mechanical_errors), et_ban)

        # Allowed: AI-authored dropped_by_target with stated exit_reason != "not_stated" AND arithmetic-inferred withdrew (adept 20-5=15)
        ok_exits = _base_ledger(
            slug="allowed-exits",
            acquirer_id=None,
            signed_date=None,
            rounds=[_rnd(1)],
            parties=[
                {"id": "b1", "name": "Party A", "role": "bidder", "bidder_type": "financial"},
                {"id": "c1", "name": "20 NDA signers", "role": "cohort", "bidder_type": "mixed"},
            ],
            events=[
                _ev("e1", "round_opened", "target", "2020-03-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2020-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "c1", "2020-03-02", round_id="r1", count={"kind": "exact", "n": 20}),
                _ev("e4", "bid", "b1", "2020-03-25", round_id="r1", **BID_KW),
                _ev("e5", "dropped_by_target", "b1", "2020-04-01", round_id="r1", inferred=True, inferred_basis="not_invited", exit_reason="lower_than_rivals"),
                _ev("e6", "withdrew", "c1", "2020-04-05", round_id="r1", count={"kind": "exact", "n": 15}, inferred=True, exit_reason="not_stated"),
                _ev("e7", "withdrew", "c1", "2020-04-10", round_id="r1", count={"kind": "exact", "n": 5}, exit_reason="not_stated"),
            ],
        )
        rep_ok_ex = ledger_validate.validate_ledger(ok_exits)
        self.assertTrue(rep_ok_ex.ok, [e.to_dict() for e in rep_ok_ex.mechanical_errors])

        # 4. All 4 non-blocking advisory warnings (must keep report.ok == True!)
        warn_doc = _base_ledger(
            slug="four-warnings",
            acquirer_id="b1",
            signed_date="2020-12-01",
            parties=[
                {"id": "b1", "name": "Bidder One", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Bidder Two", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[_rnd(1, finality="not_final")],  # No final round -> exclusivity warning!
            events=[
                _ev("e1", "round_opened", "target", "2020-01-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2020-01-05", round_id="r1"),
                _ev("e3", "withdrew", "b1", "2020-01-10", round_id="r1", exit_reason="other_stated"),
                # >=90-day zero-live gap (2020-01-10 -> 2020-05-01 = 112 days)
                _ev("e4", "re_entered", "b1", "2020-05-01", round_id="r1"),
                # >=30-day gap before deadline_set (2020-05-01 -> 2020-06-15 = 45 days)
                _ev("e5", "deadline_set", "target", "2020-06-15", round_id="r1", due_date="2020-07-01"),
                _ev("e6", "bid", "b1", "2020-07-01", round_id="r1", **BID_KW),
                _ev("e7", "exclusivity_changed", "b1", "2020-07-10", round_id="r1", exclusivity_action="granted", exclusivity_days=14),
                _ev("e8", "exclusivity_changed", "b1", "2020-07-24", round_id="r1", exclusivity_action="ended"),
                # Post-exclusivity outreach to another bidder (b2) in the SAME round r1
                _ev("e9", "contact", "b2", "2020-08-01", round_id="r1"),
                _ev("e10", "merger_agreement_signed", "b1", "2020-12-01", round_id="r1"),
            ],
        )
        rep_w = ledger_validate.validate_ledger(warn_doc)
        self.assertTrue(rep_w.ok, [e.to_dict() for e in rep_w.mechanical_errors])
        warn_codes = {w.code for w in rep_w.semantic_warnings}
        self.assertIn("process.zero_live_gap_90d", warn_codes)
        self.assertIn("round.exclusivity_without_final_round", warn_codes)
        self.assertIn("round.post_exclusivity_outreach_same_round", warn_codes)
        self.assertIn("round.deadline_set_gap_30d", warn_codes)

    def test_adept_followup_bids_and_pw_late_partial_cohort_remainder(self) -> None:
        # 1. Adept Technology regression: Party A omitted from R2 invited_party_ids, then submits two
        #    non-uninvited bids before signing + not_selected_at_signing -> follow-up bid keeps Party A live (zero blocks!)
        doc_adept = _base_ledger(
            slug="adept-followup-bids",
            acquirer_id="b1",
            signed_date="2015-09-16",
            agreed_upfront_price=13.0,
            parties=[
                {"id": "b1", "name": "Omron", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Party A", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2015-06-01", round_id="r1"),
                _ev("e2", "nda_signed", "b1", "2015-06-05", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2015-06-06", round_id="r1"),
                _ev("e4", "bid", "b1", "2015-07-10", round_id="r1", **BID_KW),
                _ev("e5", "bid", "b2", "2015-07-10", round_id="r1", **BID_KW),
                _ev("e6", "round_opened", "target", "2015-07-24", round_id="r2", invited_party_ids=["b1"]),
                # Two follow-up non-uninvited bids by Party A before signing
                _ev("e7", "bid", "b2", "2015-09-08", round_id="r2", upfront={"kind": "point", "val": 11.5}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e8", "bid", "b2", "2015-09-13", round_id="r2", upfront={"kind": "point", "val": 12.25}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e9", "bid", "b1", "2015-09-15", round_id="r2", upfront={"kind": "point", "val": 13.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e10", "merger_agreement_signed", "b1", "2015-09-16", round_id="r2"),
                _ev("e11", "not_selected_at_signing", "b2", "2015-09-16", round_id="r2", exit_reason="lower_than_rivals"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_adept).ok)
        da = ledger_derive.derive_deal(doc_adept, slug="adept-followup-bids")
        self.assertEqual(_block_codes(da), [])
        self.assertEqual(_synthetic_exits(da, "b2"), [])
        self.assertTrue(any(f["code"] == "auto_exit.undo_not_invited" and f["party_id"] == "b2" for f in da.audit_flags))
        e7_live = next((e["live_lo"], e["live_hi"]) for e in da.events if e["event_id"] == "e7")
        self.assertEqual(e7_live, (2, 2))

        # 2. P&W Arm C regression: formal extended deadline stays quiet, then late partial cohort bid (n=9 of 25)
        #    on 2016-06-01 (same date as R2 opening + n=2 drop!) synthesizes exact -16 on 2016-06-01 with dense auto_1 ID!
        doc_pwc = _base_ledger(
            slug="pw-arm-c-late-partial",
            acquirer_id="b1",
            signed_date="2016-08-12",
            agreed_upfront_price=25.0,
            parties=[
                {"id": "c4", "name": "25 NDA signers", "role": "cohort", "bidder_type": "mixed"},
                {"id": "b1", "name": "G&W", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[_rnd(1), _rnd(2, "stage_admission", finality="announced_final")],
            events=[
                _ev("e1", "round_opened", "target", "2016-03-24", round_id="r1", sets_due_date="2016-05-10"),
                _ev("e2", "nda_signed", "c4", "2016-04-10", round_id="r1", count={"kind": "exact", "n": 25}),
                _ev("e3", "deadline", "target", "2016-05-10", round_id="r1", deadline_outcome="extended"),
                _ev("e4", "deadline", "target", "2016-05-19", round_id="r1", deadline_outcome="extended_late_bid", last_late_bid_date="2016-06-01"),
                _ev("e5", "bid", "c4", "2016-06-01", round_id="r1", count={"kind": "exact", "n": 9}, **BID_KW),
                # Same-day dropped_by_target cutting 2 of the 9 SUBMITTERS in r1 BEFORE round_opened r2 must NOT reduce the 25-9=16 non-submitter remainder!
                _ev("e6", "dropped_by_target", "c4", "2016-06-01", round_id="r1", count={"kind": "exact", "n": 2}, exit_reason="lower_than_rivals"),
                _ev("e7", "round_opened", "target", "2016-06-01", round_id="r2"),
                _ev("e8", "bid", "b1", "2016-07-19", round_id="r2", from_cohort_id="c4", upfront={"kind": "point", "val": 25.0}, stock={"kind": "exact", "pct": 0}, conditions=dict(DEFAULT_COND)),
                _ev("e9", "merger_agreement_signed", "b1", "2016-08-12", round_id="r2"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_pwc).ok)
        dpwc = ledger_derive.derive_deal(doc_pwc, slug="pw-arm-c-late-partial")
        self.assertEqual(_block_codes(dpwc), [])
        # Quiet on formal extended deadline e3
        self.assertFalse(any(f["code"] == "auto_exit.undo_cohort_non_submitter" and f["event_id"] == "e3" for f in dpwc.audit_flags))
        # Exact -16 synthesized right after e5 on 2016-06-01 (BEFORE e6 -2 cut of submitters!), dense auto_1, auto_2 IDs
        synth_evs = [e for e in dpwc.events if e["is_synthetic"] == 1]
        self.assertEqual([e["event_id"] for e in synth_evs], ["auto_1", "auto_2"])
        self.assertEqual((synth_evs[0]["event_type"], synth_evs[0]["party_id"], synth_evs[0]["sort_date"], synth_evs[0]["count_lo"], synth_evs[0]["count_hi"]), ("did_not_submit", "c4", "2016-06-01", 16, 16))
        ev_live = {e["event_id"]: (e["live_lo"], e["live_hi"]) for e in dpwc.events}
        self.assertEqual((ev_live["auto_1"], ev_live["e6"], ev_live["e7"], ev_live["e9"]), ((9, 9), (7, 7), (7, 7), (0, 0)))

        # Legacy compatibility: if boilerplate e16 (-16) IS present in an unmodified pilot JSON, derive_deal emits no duplicate!
        doc_pwc_legacy = copy.deepcopy(doc_pwc)
        doc_pwc_legacy["events"].insert(
            5,
            _ev("e16", "did_not_submit", "c4", "2016-06-01", round_id="r1", count={"kind": "exact", "n": 16}, inferred=True, inferred_basis="missed_deadline", exit_reason="not_stated"),
        )
        dpwc_leg = ledger_derive.derive_deal(doc_pwc_legacy, slug="pw-arm-c-legacy")
        self.assertEqual(_block_codes(dpwc_leg), [])
        self.assertEqual([e["event_id"] for e in dpwc_leg.events if e["is_synthetic"] == 1], ["auto_1"])
        ev_live_leg = {e["event_id"]: (e["live_lo"], e["live_hi"]) for e in dpwc_leg.events}
        self.assertEqual((ev_live_leg["e16"], ev_live_leg["e6"], ev_live_leg["e7"], ev_live_leg["e9"]), ((9, 9), (7, 7), (7, 7), (0, 0)))


if __name__ == "__main__":
    unittest.main()
