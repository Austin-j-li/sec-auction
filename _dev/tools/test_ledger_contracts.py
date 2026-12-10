#!/usr/bin/env python3
"""Zero-mock real-input contract suite for the End Result C ledger pipeline.

Covers:
- Suite 1: Real-filing ``stec`` end-to-end round-trip (validate -> project ->
  check_lean -> build-store + Parquet + DuckDB ATTACH & 4 SQL views -> Layer 3
  parity with ``derive_analysis.py`` + ``compare_alex._load_layer3_dir``),
  negative mechanical validation, and ``FORBIDDEN_OUT`` path safety guards.
- Suite 2: Per-reading ``formal_upgrade__R`` truth table (T1u-only, T3-only,
  T0-only with zero cross-spec double-counting into baseline T1), Decision D/F
  CVR non-contamination + new price observation, Route 1 markup persistence &
  withdrawal reset, Decision E regulatory concern, and post-re-entry spell reset.
- Suite 3: Decision A count bounds, coupled ``cohort_remainder`` exact collapse,
  Priority 1-5 auto-closure, "never-left" undo + ``explicit_exclusion_ids``,
  and Decision C bidder vs target exit separation across C1/C2 views.
- Suite 4: ``run_model.py``, ``effort_sweep.py``, ``ledger/compare.py``,
  ``compare_alex.py``, ``fetch_filing.py``, ``check_lean.py``, and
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
import pyarrow.parquet as pq

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_lean  # noqa: E402
import compare_alex  # noqa: E402
import derive_analysis  # noqa: E402
import effort_sweep  # noqa: E402
import fetch_filing  # noqa: E402
import repo_check  # noqa: E402
import schema as excel_schema  # noqa: E402
from ledger import cli as ledger_cli  # noqa: E402
from ledger import compare as ledger_compare  # noqa: E402
from ledger import derive as ledger_derive  # noqa: E402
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
    date: str,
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
        "date": date,
        "quote": quote,
        "page": page,
    }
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
    filing_date: str = "2013-08-08",
    background_pages: str = "24-36",
    account: str = "Target board ran a sale process culminating in the $6.85 cash merger with WDC.",
    processes: list[dict[str, Any]] | None = None,
    rounds: list[dict[str, Any]] | None = None,
    parties: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    questions: list[dict[str, Any]] | None = None,
    deal_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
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
    """Schema-valid STEC deal using real verbatim quotes and clean Excel parity."""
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
            conditions={
                "due_diligence": "not_stated",
                "financing": "not_stated",
                "regulatory": "not_stated",
                "exclusivity": "not_stated",
            },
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


def _norm_csv_num(val: Any) -> float | None:
    if val in (None, ""):
        return None
    return round(float(val), 6)


def _norm_csv_int(val: Any) -> int | None:
    if val in (None, ""):
        return None
    return int(float(val))


# ===========================================================================
# SUITE 1: Real-Filing STEC End-to-End Round-Trip & Negative Validation
# ===========================================================================
class TestSuite1RealFilingRoundTripAndValidation(unittest.TestCase):
    def test_stec_end_to_end_validate_project_check_store_duckdb_and_parity(self) -> None:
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
                    "--input",
                    str(json_path),
                    "--filing",
                    str(STEC_FILING),
                    "--report",
                    str(val_report_path),
                    "--mechanical-errors",
                    str(mech_errors_path),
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

            # 2. cli.py project (V1 4-sheet .xlsx + standalone _review.html)
            proj_dir = root / "projected"
            xlsx_path = proj_dir / "stec.xlsx"
            html_path = proj_dir / "stec_review.html"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_proj = ledger_cli.main([
                    "project",
                    "--input",
                    str(json_path),
                    "--xlsx",
                    str(xlsx_path),
                    "--html",
                    str(html_path),
                ])
            self.assertEqual(rc_proj, 0)
            self.assertTrue(xlsx_path.is_file())
            self.assertTrue(html_path.is_file())

            wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=False)
            try:
                self.assertEqual(wb.sheetnames, list(excel_schema.SHEETS))
                header = list(next(wb["Deal ledger"].iter_rows(min_row=1, max_row=1, values_only=True)))
                self.assertEqual(header, list(excel_schema.LEDGER_COLUMNS))
            finally:
                wb.close()

            html_bytes = html_path.read_bytes()
            self.assertNotIn(b"\r", html_bytes, "_review.html must use strict LF")
            html_text = html_bytes.decode("utf-8")
            self.assertNotIn("http://", html_text.lower())
            self.assertNotIn("https://", html_text.lower())
            self.assertIn("sTec", html_text)
            self.assertIn("WDC", html_text)

            # 3. check_lean.py on projected .xlsx (MUST have 0 errors!)
            lean_report = check_lean.LeanChecker(xlsx_path, STEC_FILING).run()
            self.assertEqual(
                lean_report["summary"]["errors"],
                0,
                f"check_lean reported errors on projected STEC workbook: {lean_report['issues']}",
            )

            # 4. cli.py build-store (deals.sqlite + 10 CSVs + --parquet, skipping *.pre_repair.json)
            store_dir = root / "store"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_store = ledger_cli.main([
                    "build-store",
                    "--inputs",
                    str(inputs_dir),
                    "--out",
                    str(store_dir),
                    "--parquet",
                ])
            self.assertEqual(rc_store, 0)
            manifest = json.loads((store_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["deal_count"], 1, "stec.pre_repair.json must be skipped")
            self.assertEqual(manifest["deals"], ["stec"])
            self.assertTrue(manifest["parquet_exported"])

            sqlite_path = store_dir / "deals.sqlite"
            self.assertTrue(sqlite_path.is_file())
            expected_csvs = {
                "deal.csv",
                "parties.csv",
                "rounds.csv",
                "deadlines.csv",
                "bids.csv",
                "other_scope.csv",
                "participation.csv",
                "info_access.csv",
                "questions.csv",
                "audit_flags.csv",
            }
            for fname in expected_csvs:
                self.assertTrue((store_dir / fname).is_file(), f"Missing Layer 3 CSV {fname}")
            for table_name in ("deals", "parties", "rounds", "deadlines", "bids", "other_scope",
                               "participation", "info_access", "questions", "audit_flags", "events", "deal"):
                pq_path = store_dir / f"{table_name}.parquet"
                self.assertTrue(pq_path.is_file(), f"Missing Parquet table {pq_path.name}")
                pq_tbl = pq.read_table(pq_path)
                self.assertIsNotNone(pq_tbl.schema)

            # PRAGMA foreign_key_check empty
            conn = sqlite3.connect(str(sqlite_path))
            try:
                fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                self.assertEqual(fk_violations, [])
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

            # 5. Layer 3 SQLite/CSV parity with derive_analysis.py on projected .xlsx
            da_out = derive_analysis.derive(derive_analysis.load(xlsx_path), "stec")
            csv_bids = _read_csv_rows(store_dir / "bids.csv")
            csv_rounds = _read_csv_rows(store_dir / "rounds.csv")
            csv_deadlines = _read_csv_rows(store_dir / "deadlines.csv")
            csv_other = _read_csv_rows(store_dir / "other_scope.csv")
            csv_part = _read_csv_rows(store_dir / "participation.csv")
            csv_qs = _read_csv_rows(store_dir / "questions.csv")

            self.assertEqual(len(csv_bids), len(da_out["bids"]))
            self.assertEqual(len(csv_rounds), len(da_out["rounds"]))
            self.assertEqual(len(csv_deadlines), len(da_out["deadline_outcomes"]))
            self.assertEqual(len(csv_other), len(da_out["other_scope"]))
            self.assertEqual(len(csv_qs), len(da_out["questions"]))
            self.assertEqual(len(csv_part), len(da_out["participation"]))

            for cb, db in zip(csv_bids, da_out["bids"]):
                self.assertEqual(cb["who"], db["who"])
                self.assertEqual(_norm_csv_num(cb["price_low"]), _norm_csv_num(db["price_low"]))
                self.assertEqual(_norm_csv_num(cb["price_high"]), _norm_csv_num(db["price_high"]))
                self.assertEqual(
                    _norm_csv_int(cb["price_obs__same_price_as_terms"]),
                    _norm_csv_int(db["price_obs__same_price_as_terms"]),
                )
                self.assertEqual(
                    _norm_csv_int(cb["price_obs__same_price_as_new"]),
                    _norm_csv_int(db["price_obs__same_price_as_new"]),
                )
                self.assertEqual(_norm_csv_int(cb["formal_upgrade"]), _norm_csv_int(db["formal_upgrade"]))
                for rdg in ledger_spec.FORMALITY_READINGS:
                    self.assertEqual(cb[rdg], db[rdg], f"Reading {rdg} diverged on {cb['who']}")

            for cp, dp in zip(csv_part, da_out["participation"]):
                self.assertEqual(cp["event"], dp["event"])
                self.assertEqual(cp["who"], dp["who"])
                self.assertEqual(_norm_csv_int(cp["live_lo"]), _norm_csv_int(dp["live_lo"]))
                self.assertEqual(_norm_csv_int(cp["live_hi"]), _norm_csv_int(dp["live_hi"]))
                self.assertEqual(_norm_csv_int(cp["live_point"]), _norm_csv_int(dp["live_point"]))
                for opt_col in ("exit_actor", "exit__inferred_as_dropout", "exit__inferred_as_censoring"):
                    if opt_col in dp:
                        self.assertEqual(cp[opt_col], dp[opt_col])
            withdrew_csv = [cp for cp in csv_part if cp["event"] == "Withdrew"]
            self.assertEqual(len(withdrew_csv), 1)
            self.assertEqual(withdrew_csv[0]["exit_actor"], "bidder")
            self.assertEqual(withdrew_csv[0]["exit__inferred_as_dropout"], "dropout")
            self.assertEqual(withdrew_csv[0]["exit__inferred_as_censoring"], "dropout")

            # 6. compare_alex._load_layer3_dir compatibility + multi-deal --deal check
            loaded = compare_alex._load_layer3_dir(store_dir, "stec")
            self.assertEqual(len(loaded["bids"]), 3)
            self.assertEqual(loaded["finality"][(1, 1)], "Not final")
            self.assertEqual(loaded["finality"][(1, 2)], "Announced as final")
            for b in loaded["bids"]:
                for rdg in compare_alex.READINGS:
                    self.assertIn(rdg, b)
                    self.assertIn(b[rdg], ("Formal", "Informal"))

            # Multi-deal Layer 3 store requires explicit --deal when auto-detecting
            doc2 = copy.deepcopy(doc)
            doc2["deal"]["slug"] = "stec-two"
            doc2_path = _write_json_lf(root / "stec-two.json", doc2)
            multi_store = root / "multi_store"
            ledger_store.build_store([json_path, doc2_path], multi_store)
            with self.assertRaises(derive_analysis.DeriveError):
                compare_alex._infer_deal_from_layer3(multi_store)
            loaded_two = compare_alex._load_layer3_dir(multi_store, "stec-two")
            self.assertEqual(len(loaded_two["bids"]), 3)

    def test_validate_ledger_negative_mechanical_cases_and_report_separation(self) -> None:
        base = _make_stec_roundtrip_ledger()

        # 1. Bad FK (party_id, round_id, process_id, same_offer_as)
        bad_fk = copy.deepcopy(base)
        bad_fk["events"][2]["party_id"] = "b999"
        bad_fk["events"][2]["round_id"] = "r99"
        bad_fk["events"][2]["process_id"] = "p9"
        bad_fk["events"][4]["same_offer_as"] = "e999"
        rep_fk = ledger_validate.validate_ledger(bad_fk)
        self.assertFalse(rep_fk.ok)
        fk_codes = {i.code for i in rep_fk.mechanical_errors}
        self.assertTrue(any(c.startswith("fk.") for c in fk_codes), f"Expected fk.* errors, got {fk_codes}")

        # 2. Explicit null value
        bad_null = copy.deepcopy(base)
        bad_null["events"][0]["note"] = None
        rep_null = ledger_validate.validate_ledger(bad_null)
        self.assertFalse(rep_null.ok)
        self.assertTrue(any("null" in i.code or "null" in i.message.lower() for i in rep_null.mechanical_errors))

        # 3. Empty string ""
        bad_empty_str = copy.deepcopy(base)
        bad_empty_str["events"][0]["note"] = ""
        rep_estr = ledger_validate.validate_ledger(bad_empty_str)
        self.assertFalse(rep_estr.ok)
        self.assertTrue(
            any("empty" in i.code or "empty" in i.message.lower() for i in rep_estr.mechanical_errors)
        )

        # 4. Empty array [] on non-questions field (whereas questions=[] is valid)
        valid_empty_q = copy.deepcopy(base)
        valid_empty_q["questions"] = []
        self.assertTrue(ledger_validate.validate_ledger(valid_empty_q).ok)

        bad_empty_arr = copy.deepcopy(base)
        bad_empty_arr["parties"][0]["aliases"] = []
        rep_earr = ledger_validate.validate_ledger(bad_empty_arr)
        self.assertFalse(rep_earr.ok)
        self.assertTrue(
            any("empty" in i.code or "empty" in i.message.lower() for i in rep_earr.mechanical_errors)
        )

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
            self.assertTrue(
                any(i.code == "domain.scope_only_partial" for i in rep_p.mechanical_errors),
                f"Expected domain.scope_only_partial, got {[i.code for i in rep_p.mechanical_errors]}",
            )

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
            self.assertTrue(
                any("diligence" in i.code or "diligence" in i.message.lower() for i in rep_dd.mechanical_errors)
            )

        # 9. count on single bidder party
        bad_cnt = copy.deepcopy(base)
        bad_cnt["events"][2]["count"] = {"kind": "exact", "n": 1}
        rep_cnt = ledger_validate.validate_ledger(bad_cnt)
        self.assertFalse(rep_cnt.ok)
        self.assertTrue(any("count" in i.code or "cohort" in i.message.lower() for i in rep_cnt.mechanical_errors))

        # 10. mechanical_errors.json cleanly separates mechanical errors from semantic warnings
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

    def test_forbidden_output_paths_refused_on_cli_and_compare(self) -> None:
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
                with self.assertRaises(ledger_project.UnsafeOutputPathError):
                    ledger_project.ensure_safe_output_path(target)
                with self.assertRaises(ledger_compare.CompareError):
                    ledger_compare.ensure_safe_out_dir(target)

                # cli.py validate --report / project --out / build-store --out / compare --out
                for argv in (
                    ["validate", "--input", str(json_path), "--report", str(target)],
                    ["project", "--input", str(json_path), "--out", str(target)],
                    ["build-store", "--inputs", str(json_path), "--out", str(target)],
                    ["compare", "--left", str(json_path), "--right", str(json_path), "--out", str(target)],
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
        #    T1 stays Formal -> Formal (no upgrade!); T1u transitions Informal -> Formal.
        doc_t1u = _base_ledger(
            slug="upgrade-t1u",
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "single_bidder_launch",
                "finality": "not_final",
                "how_opened_note": "Opened.",
                "how_ended_note": "Signed.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev(
                    "e2",
                    "bid",
                    "b1",
                    "2013-03-10",
                    round_id="r1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={
                        "due_diligence": "incomplete",
                        "financing": "not_stated",
                        "regulatory": "not_stated",
                        "exclusivity": "not_stated",
                    },
                ),
                _ev(
                    "e3",
                    "bid_reaffirmed",
                    "b1",
                    "2013-03-20",
                    round_id="r1",
                    same_offer_as="e2",
                    conditions={
                        "due_diligence": "confirmatory",
                        "financing": "not_stated",
                        "regulatory": "not_stated",
                        "exclusivity": "not_stated",
                    },
                ),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_t1u).ok)
        d_t1u = ledger_derive.derive_deal(doc_t1u, slug="upgrade-t1u")
        b1, b2 = d_t1u.bids
        self.assertEqual((b1["T0"], b1["conditions"], b1["T1"], b1["T1u"]), ("Formal", "Unclear", "Formal", "Informal"))
        self.assertEqual((b2["T0"], b2["conditions"], b2["T1"], b2["T1u"]), ("Formal", "Light", "Formal", "Formal"))
        self.assertEqual(b2["formal_upgrade__T1u"], 1)
        self.assertEqual(b2["price_obs_terms__T1u"], 1)
        # ZERO cross-spec double-counting into baseline T1!
        self.assertEqual(b2["formal_upgrade__T1"], 0)
        self.assertEqual(b2["price_obs_terms__T1"], 0)
        self.assertEqual(b2["formal_upgrade"], 0)
        self.assertEqual(b2["price_obs__same_price_as_terms"], 0)
        self.assertEqual(b2["formal_upgrade_readings"], "T1u")

        # 2. T3-only upgrade: Formal None in non-final Round 1 -> Same offer in announced-final Round 2
        doc_t3 = _base_ledger(
            slug="upgrade-t3",
            rounds=[
                {
                    "id": "r1",
                    "process_id": "p1",
                    "round_num": 1,
                    "opening_trigger": "single_bidder_launch",
                    "finality": "not_final",
                    "how_opened_note": "Round 1.",
                    "how_ended_note": "Advanced to Round 2.",
                },
                {
                    "id": "r2",
                    "process_id": "p1",
                    "round_num": 2,
                    "opening_trigger": "first_final_request",
                    "finality": "announced_final",
                    "how_opened_note": "Final round.",
                    "how_ended_note": "Signed.",
                },
            ],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev(
                    "e2",
                    "bid",
                    "b1",
                    "2013-03-10",
                    round_id="r1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
                _ev("e3", "round_opened", "target", "2013-03-15", round_id="r2", invited_party_ids=["b1"]),
                _ev(
                    "e4",
                    "bid_reaffirmed",
                    "b1",
                    "2013-03-20",
                    round_id="r2",
                    same_offer_as="e2",
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_t3).ok)
        d_t3 = ledger_derive.derive_deal(doc_t3, slug="upgrade-t3")
        r1_bid, r2_bid = d_t3.bids
        self.assertEqual((r1_bid["T1"], r1_bid["T3"]), ("Formal", "Informal"))
        self.assertEqual((r2_bid["T1"], r2_bid["T3"]), ("Formal", "Formal"))
        self.assertEqual(r2_bid["formal_upgrade__T3"], 1)
        self.assertEqual(r2_bid["price_obs_terms__T3"], 1)
        self.assertEqual(r2_bid["formal_upgrade__T1"], 0)
        self.assertEqual(r2_bid["price_obs_terms__T1"], 0)
        self.assertEqual(r2_bid["formal_upgrade__T1u"], 0)
        self.assertEqual(r2_bid["formal_upgrade__T1_T2"], 0)
        self.assertEqual(r2_bid["formal_upgrade_readings"], "T3")

        # 3. T0-only upgrade: Informal Heavy -> Formal Heavy (range upfront keeps T2 Informal too!)
        doc_t0 = _base_ledger(
            slug="upgrade-t0",
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "single_bidder_launch",
                "finality": "not_final",
                "how_opened_note": "Round 1.",
                "how_ended_note": "Ended.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev(
                    "e2",
                    "bid",
                    "b1",
                    "2013-03-10",
                    round_id="r1",
                    upfront={"kind": "range", "lo": 24.0, "hi": 26.0},
                    stock={"kind": "exact", "pct": 0},
                    conditions={
                        "due_diligence": "incomplete",
                        "financing": "contingent",
                        "regulatory": "not_stated",
                        "exclusivity": "not_stated",
                    },
                ),
                _ev(
                    "e3",
                    "bid_reaffirmed",
                    "b1",
                    "2013-03-20",
                    round_id="r1",
                    same_offer_as="e2",
                    has_agreement_markup=True,
                    conditions={
                        "due_diligence": "incomplete",
                        "financing": "contingent",
                        "regulatory": "not_stated",
                        "exclusivity": "not_stated",
                    },
                ),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_t0).ok)
        d_t0 = ledger_derive.derive_deal(doc_t0, slug="upgrade-t0")
        h1_b, h2_b = d_t0.bids
        self.assertEqual((h1_b["T0"], h1_b["conditions"], h1_b["T1"]), ("Informal", "Heavy", "Informal"))
        self.assertEqual((h2_b["T0"], h2_b["conditions"], h2_b["T1"]), ("Formal", "Heavy", "Informal"))
        self.assertEqual(h2_b["formal_upgrade__T0"], 1)
        self.assertEqual(h2_b["price_obs_terms__T0"], 1)
        for other_r in ("T1", "T1u", "T2", "T1_T2", "T3"):
            self.assertEqual(h2_b[f"formal_upgrade__{other_r}"], 0, f"Unexpected upgrade on {other_r}")
            self.assertEqual(h2_b[f"price_obs_terms__{other_r}"], 0, f"Unexpected price_obs_terms on {other_r}")
        self.assertEqual(h2_b["formal_upgrade_readings"], "T0")

    def test_decision_d_and_f_cvr_never_contaminates_upfront_and_triggers_new_price_obs(self) -> None:
        doc = _base_ledger(
            slug="cvr-guard",
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "single_bidder_launch",
                "finality": "not_final",
                "how_opened_note": "Round 1.",
                "how_ended_note": "Ended.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1"]),
                _ev(
                    "e2",
                    "bid",
                    "b1",
                    "2013-03-10",
                    round_id="r1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
                # Same upfront $10.00 + unquantified CVR -> MUST count as new price_obs and keep upfront $10.00!
                _ev(
                    "e3",
                    "bid",
                    "b1",
                    "2013-03-15",
                    round_id="r1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    cvr={"unquantified": True, "terms": "Contingent value right tied to future patent recovery"},
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
                # Same upfront $10.00 + quantified $1.50 CVR -> upfront stays $10.00, package is $11.50
                _ev(
                    "e4",
                    "bid",
                    "b1",
                    "2013-03-20",
                    round_id="r1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    cvr={"max_value": 1.5, "terms": "Up to $1.50 cash CVR upon FDA milestone"},
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="cvr-guard")
        b_base, b_unq, b_quant = derived.bids

        self.assertEqual(
            (b_base["price_low"], b_base["price_high"], b_base["price_obs__same_price_as_terms"]),
            (10.0, 10.0, 1),
        )
        self.assertEqual((b_base["package_low"], b_base["package_high"]), (10.0, 10.0))

        # Unquantified CVR at same upfront price: upfront preserved, package blank, new price_obs=1
        self.assertEqual((b_unq["price_low"], b_unq["price_high"]), (10.0, 10.0))
        self.assertEqual(b_unq["cvr_earnout"], "Y")
        self.assertEqual(b_unq["cvr_unquantified"], 1)
        self.assertIsNone(b_unq["cvr_value"])
        self.assertIsNone(b_unq["package_low"])
        self.assertIsNone(b_unq["package_high"])
        self.assertEqual(b_unq["same_price_revision"], "")
        self.assertEqual(b_unq["price_obs__same_price_as_terms"], 1)
        self.assertEqual(b_unq["price_obs_terms__T1"], 1)

        # Quantified CVR: upfront NEVER contaminated by $1.50 CVR; package adds $1.50
        self.assertEqual((b_quant["price_low"], b_quant["price_high"]), (10.0, 10.0))
        self.assertEqual(b_quant["cvr_earnout"], "Y")
        self.assertEqual(b_quant["cvr_unquantified"], 0)
        self.assertEqual(b_quant["cvr_value"], 1.5)
        self.assertEqual((b_quant["package_low"], b_quant["package_high"]), (11.5, 11.5))
        self.assertEqual(b_quant["price_obs__same_price_as_terms"], 1)
        self.assertEqual(b_quant["price_obs_terms__T1"], 1)

    def test_t0_route1_markup_persistence_withdrawal_decision_e_and_reentry_spell_reset(self) -> None:
        doc = _base_ledger(
            slug="route1-dec-e-reentry",
            parties=[
                {"id": "b1", "name": "Bidder One", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Bidder Two", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "not_final",
                "how_opened_note": "Opened.",
                "how_ended_note": "Ended.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1", "b2"]),
                # Bidder 1: Bid 1 with markup + silent conditions + regulatory concern + antitrust -> Decision E => Light
                _ev(
                    "e2",
                    "bid",
                    "b1",
                    "2013-03-05",
                    round_id="r1",
                    upfront={"kind": "point", "val": 12.0},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={
                        "due_diligence": "not_stated",
                        "financing": "not_stated",
                        "regulatory": "concern",
                        "antitrust": True,
                        "exclusivity": "not_stated",
                    },
                ),
                # Bidder 2: Bid -> Withdrew -> Re-entered -> Reaffirmed same_offer_as across exit => spell reset!
                _ev(
                    "e5",
                    "bid",
                    "b2",
                    "2013-03-06",
                    round_id="r1",
                    upfront={"kind": "point", "val": 11.0},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
                # Bidder 1: Bid 2 without repeating markup flag -> persists Route 1 Formal!
                _ev(
                    "e3",
                    "bid",
                    "b1",
                    "2013-03-10",
                    round_id="r1",
                    upfront={"kind": "point", "val": 12.5},
                    stock={"kind": "exact", "pct": 0},
                    conditions={
                        "due_diligence": "not_stated",
                        "financing": "not_stated",
                        "regulatory": "not_stated",
                        "exclusivity": "not_stated",
                    },
                ),
                _ev("e6", "withdrew", "b2", "2013-03-12", round_id="r1", exit_reason="other_stated"),
                # Bidder 1: Bid 3 withdraws markup -> resets T0 to Informal!
                _ev(
                    "e4",
                    "bid",
                    "b1",
                    "2013-03-15",
                    round_id="r1",
                    upfront={"kind": "point", "val": 13.0},
                    stock={"kind": "exact", "pct": 0},
                    markup_withdrawn=True,
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
                _ev("e7", "re_entered", "b2", "2013-03-18", round_id="r1"),
                _ev(
                    "e8",
                    "bid_reaffirmed",
                    "b2",
                    "2013-03-20",
                    round_id="r1",
                    same_offer_as="e5",
                    has_agreement_markup=True,
                    conditions={
                        "due_diligence": "complete",
                        "financing": "not_needed",
                        "regulatory": "no_concern",
                        "exclusivity": "not_stated",
                    },
                ),
            ],
        )
        # 1. Layer-1 validator strictly rejects same_offer_as across an intervening exit / re_entered (v1.4 3a5f8c9)
        rep_reentry = ledger_validate.validate_ledger(doc)
        self.assertFalse(rep_reentry.ok)
        self.assertEqual(
            [err.code for err in rep_reentry.mechanical_errors],
            ["bid.same_offer_across_reentry"],
        )

        # Fresh post-re-entry spell omitting same_offer_as (recording explicit terms) validates cleanly!
        clean_doc = copy.deepcopy(doc)
        clean_e8 = clean_doc["events"][-1]
        clean_e8["event_type"] = "bid"
        clean_e8.pop("same_offer_as", None)
        clean_e8["upfront"] = {"kind": "point", "val": 11.0}
        clean_e8["stock"] = {"kind": "exact", "pct": 0}
        rep_clean = ledger_validate.validate_ledger(clean_doc)
        self.assertTrue(
            rep_clean.ok,
            f"Fresh post-re-entry bid should validate cleanly; got {[e.code for e in rep_clean.mechanical_errors]}",
        )
        der_clean = ledger_derive.derive_deal(clean_doc, slug="route1-dec-e-reentry-clean")
        clean_e8_bid = {b["event_id"]: b for b in der_clean.bids}["e8"]
        self.assertEqual(clean_e8_bid["same_price_revision"], "")
        self.assertEqual(clean_e8_bid["price_obs_terms__T1"], 1)
        self.assertFalse(any(af["code"] == "bid.same_offer_across_reentry" for af in der_clean.audit_flags))

        # 2. Layer-3 derive_deal still defensively handles cross-reentry same_offer_as as a fresh spell + audit flag
        derived = ledger_derive.derive_deal(doc, slug="route1-dec-e-reentry")
        by_eid = {b["event_id"]: b for b in derived.bids}

        # Decision E: silent Formal + regulatory=concern + antitrust=True -> Light (blocks None, never Heavy, keeps T0 Formal)
        e2 = by_eid["e2"]
        self.assertEqual(e2["T0"], "Formal")
        self.assertEqual(e2["conditions"], "Light")
        self.assertEqual((e2["h1_financing"], e2["h2_diligence_2wk"], e2["h3_walkaway"]), (0, 0, 0))
        self.assertEqual((e2["T1"], e2["T1u"]), ("Formal", "Formal"))

        # Route 1 persistence: e3 has no markup flag, inherits Formal; silent conditions without concern -> None
        e3 = by_eid["e3"]
        self.assertEqual(e3["T0"], "Formal")
        self.assertEqual(e3["conditions"], "None")

        # Markup withdrawal reset: e4 drops back to T0=Informal
        e4 = by_eid["e4"]
        self.assertEqual(e4["T0"], "Informal")
        self.assertEqual(e4["T1"], "Informal")

        # Decision F post-re-entry spell reset: e8 reaffirms e5 AFTER exit -> fresh price_obs=1 + audit flag!
        e8 = by_eid["e8"]
        self.assertEqual(e8["same_price_revision"], "")
        self.assertEqual(e8["price_obs__same_price_as_terms"], 1)
        self.assertEqual(e8["price_obs_terms__T1"], 1)
        self.assertEqual(e8["formal_upgrade__T1"], 0)
        self.assertEqual(e8["formal_upgrade_readings"], "")
        self.assertTrue(
            any(af["code"] == "bid.same_offer_across_reentry" for af in derived.audit_flags),
            f"Expected bid.same_offer_across_reentry audit flag, got {[af['code'] for af in derived.audit_flags]}",
        )


# ===========================================================================
# SUITE 3: Coupled cohort_remainder, Decision A, Priorities 1-5 & Decision C
# ===========================================================================
class TestSuite3CoupledCohortsDecisionAPrioritiesAndDecisionC(unittest.TestCase):
    def test_decision_a_count_bounds_and_coupled_cohort_remainder_collapse(self) -> None:
        # Part A: Decision A bounds (range, nearly N, approx, several, excluding_ids floored at 0)
        self.assertEqual(
            ledger_derive.count_bounds({"kind": "range", "lo": 10, "hi": 12})[:3],
            (10, 12, None),
        )
        self.assertEqual(
            ledger_derive.count_bounds({"kind": "nearly", "n": 10})[:3],
            (1, 9, 9),
        )
        self.assertEqual(
            ledger_derive.count_bounds({"kind": "nearly", "n": 2})[:3],
            (1, 1, 1),
        )
        self.assertEqual(
            ledger_derive.count_bounds({"kind": "approx", "n": 8})[:3],
            (1, None, 8),
        )
        self.assertEqual(
            ledger_derive.count_bounds({"kind": "several"})[:3],
            (2, None, None),
        )
        self.assertEqual(
            ledger_derive.count_bounds({"kind": "exact", "n": 1, "excluding_ids": ["b1", "b2"]})[:3],
            (0, 0, 0),
        )

        # Part B: End-to-end coupled cohort_remainder exact collapse ([10, 12] -> 2 emerge -> [2, 2] -> 2 exit -> [0, 0])
        doc = _base_ledger(
            slug="coupled-cohort",
            acquirer_id=None,
            signed_date=None,
            parties=[
                {"id": "c1", "name": "10 to 12 strategic parties", "role": "cohort", "bidder_type": "strategic"},
                {"id": "b1", "name": "Party A", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Party B", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "not_final",
                "how_opened_note": "Outreach to 10-12 strategic parties.",
                "how_ended_note": "Only Party A and Party B submitted bids; both later withdrew.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", sets_due_date="2013-04-01"),
                _ev(
                    "e2",
                    "nda_signed",
                    "c1",
                    "2013-03-05",
                    round_id="r1",
                    count={"kind": "range", "lo": 10, "hi": 12, "raw_phrase": "10 to 12 parties"},
                ),
                _ev(
                    "e3",
                    "bid",
                    "b1",
                    "2013-03-28",
                    round_id="r1",
                    from_cohort_id="c1",
                    upfront={"kind": "point", "val": 10.0},
                    stock={"kind": "exact", "pct": 0},
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev(
                    "e4",
                    "bid",
                    "b2",
                    "2013-03-29",
                    round_id="r1",
                    from_cohort_id="c1",
                    upfront={"kind": "point", "val": 10.5},
                    stock={"kind": "exact", "pct": 0},
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev("e5", "deadline", "target", "2013-04-01", round_id="r1", deadline_outcome="enforced"),
                _ev("e6", "withdrew", "b1", "2013-04-10", round_id="r1", exit_reason="other_stated"),
                _ev("e7", "withdrew", "b2", "2013-04-12", round_id="r1", exit_reason="other_stated"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc).ok)
        derived = ledger_derive.derive_deal(doc, slug="coupled-cohort")

        # After NDA signed: live bounds [10, 12]
        nda_row = next(p for p in derived.participation if p["event_id"] == "e2")
        self.assertEqual((nda_row["live_lo"], nda_row["live_hi"]), (10, 12))

        # Coupled cohort_remainder auto-exit at deadline MUST collapse live bounds EXACTLY to [2, 2, 2]!
        rem_rows = [
            p for p in derived.participation
            if p["event"] == "Did not submit" and p["party_id"] == "c1"
        ]
        self.assertEqual(len(rem_rows), 1)
        self.assertEqual((rem_rows[0]["live_lo"], rem_rows[0]["live_hi"], rem_rows[0]["live_point"]), (2, 2, 2))

        # After Party A and Party B withdraw: live bounds collapse cleanly to [0, 0, 0] with zero underflow!
        last_exit = next(p for p in derived.participation if p["event_id"] == "e7")
        self.assertEqual((last_exit["live_lo"], last_exit["live_hi"], last_exit["live_point"]), (0, 0, 0))
        self.assertFalse(any(af["code"] == "participation.underflow" for af in derived.audit_flags))

    def test_priorities_1_through_5_auto_closure_never_left_undo_and_explicit_exclusion(self) -> None:
        # Scenario A: Priority 1 + never-left undo (late bid + stage admission) + explicit_exclusion_ids + Priority 3 & 4 + Priority 5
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
                {
                    "id": "r1",
                    "process_id": "p1",
                    "round_num": 1,
                    "opening_trigger": "competitive_outreach",
                    "finality": "not_final",
                    "how_opened_note": "Round 1.",
                    "how_ended_note": "Deadline enforced with one late bid accepted.",
                },
                {
                    "id": "r2",
                    "process_id": "p1",
                    "round_num": 2,
                    "opening_trigger": "first_final_request",
                    "finality": "announced_final",
                    "how_opened_note": "Invited Winner and Finalist B7; explicitly excluded B4.",
                    "how_ended_note": "Signed with Winner.",
                },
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
                # Round 1 bids submitted on time by b1, b2, b3, b4, b7; b5 and b6 miss the April 1 deadline
                _ev("e10", "bid", "b1", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 10.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e11", "bid", "b2", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 9.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e12", "bid", "b3", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 9.5}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e13", "bid", "b4", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 8.5}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e14", "bid", "b7", "2013-03-30", round_id="r1", upfront={"kind": "point", "val": 10.2}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e15", "deadline", "target", "2013-04-01", round_id="r1", deadline_outcome="extended_late_bid", last_late_bid_date="2013-04-04"),
                # Late target-considered bid by b6 before Round 2 -> Priority 3 never-left undo!
                _ev("e16", "bid", "b6", "2013-04-04", round_id="r1", upfront={"kind": "point", "val": 10.1}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                # Round 2 invites ONLY b1, b6, b7; explicitly excludes b4
                _ev(
                    "e17",
                    "round_opened",
                    "target",
                    "2013-04-15",
                    round_id="r2",
                    invited_party_ids=["b1", "b6", "b7"],
                    explicit_exclusion_ids=["b4"],
                ),
                # b3 gets admitted later via stage_admission -> Priority 1 never-left undo!
                _ev("e18", "stage_admission", "b3", "2013-04-20", round_id="r2"),
                # b4 sends an uninvited bid despite explicit_exclusion_ids -> explicit exclusion BLOCKS undo!
                _ev("e19", "bid", "b4", "2013-04-22", round_id="r2", uninvited=True, upfront={"kind": "point", "val": 10.3}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                # Final bids by b1, b3, b6, b7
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

        # Priority 1: b2 not invited and never acted -> dropped_by_target (target)
        self.assertEqual([r["event"] for r in auto_by_party.get("b2", [])], ["Dropped by target"])
        self.assertEqual(auto_by_party["b2"][0]["exit_actor"], "target")

        # Priority 1 Never-Left Undo: b3 was admitted via stage_admission -> NO Priority 1 auto-exit!
        self.assertNotIn("b3", auto_by_party)

        # Priority 1 Explicit Exclusion blocks undo: b4 MUST keep Dropped by target even after uninvited bid!
        b4_events = [r["event"] for r in auto_by_party.get("b4", [])]
        self.assertIn("Dropped by target", b4_events)

        # Priority 3: b5 missed Round 1 deadline -> Did not submit (bidder, inferred=Y)
        self.assertEqual([r["event"] for r in auto_by_party.get("b5", [])], ["Did not submit"])
        self.assertEqual(auto_by_party["b5"][0]["exit_actor"], "bidder")
        self.assertEqual(auto_by_party["b5"][0]["inferred"], "Y")

        # Priority 3 Never-Left Undo: b6 submitted late target-considered bid -> NO Priority 3 auto-exit!
        self.assertNotIn("b6", auto_by_party)

        # Priority 4: Cohort c1 missed Round 1 deadline -> Did not submit (cohort_remainder, bidder)
        self.assertEqual([r["event"] for r in auto_by_party.get("c1", [])], ["Did not submit"])
        self.assertEqual(auto_by_party["c1"][0]["exit_actor"], "bidder")

        # Priority 5: Finalist b7 still open at signing -> Not selected at signing (target)
        self.assertEqual([r["event"] for r in auto_by_party.get("b7", [])], ["Not selected at signing"])
        self.assertEqual(auto_by_party["b7"][0]["exit_actor"], "target")

        # Scenario B: Priority 2 (rival exclusivity -> dropped_by_target, NO never-left undo!)
        doc_b = _base_ledger(
            slug="priority-2-exclusivity",
            acquirer_id="b1",
            signed_date="2013-06-20",
            parties=[
                {"id": "b1", "name": "Exclusive Winner", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b2", "name": "Rival B2", "role": "bidder", "bidder_type": "strategic"},
            ],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "not_final",
                "how_opened_note": "Round 1.",
                "how_ended_note": "Exclusivity granted to Winner.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2013-03-01", round_id="r1", invited_party_ids=["b1", "b2"]),
                _ev("e2", "nda_signed", "b1", "2013-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2013-03-02", round_id="r1"),
                _ev("e4", "bid", "b1", "2013-04-01", round_id="r1", upfront={"kind": "point", "val": 12.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e5", "bid", "b2", "2013-04-01", round_id="r1", upfront={"kind": "point", "val": 11.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e6", "exclusivity_changed", "b1", "2013-05-01", round_id="r1", exclusivity_action="granted", exclusivity_days=30),
                # Even if Rival B2 sends a bid during exclusivity, Priority 2 is NEVER undone!
                _ev("e7", "bid", "b2", "2013-05-15", round_id="r1", uninvited=True, upfront={"kind": "point", "val": 11.5}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e8", "merger_agreement_signed", "b1", "2013-06-20", round_id="r1"),
            ],
        )
        self.assertTrue(ledger_validate.validate_ledger(doc_b).ok)
        db = ledger_derive.derive_deal(doc_b, slug="priority-2-exclusivity")
        b2_autos = [p for p in db.participation if p["party_id"] == "b2" and p.get("exit_source") == "layer3_auto"]
        self.assertTrue(any(p["event"] == "Dropped by target" and p["exit_actor"] == "target" for p in b2_autos))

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
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "announced_final",
                "how_opened_note": "Final round.",
                "how_ended_note": "Signed with Winner.",
            }],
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
        exits_by_party = {
            p["party_id"]: p
            for p in derived.participation
            if p["event"] in excel_schema.EXIT_EVENTS
        }
        # Reported bidder dropout -> dropout in BOTH C1 and C2
        self.assertEqual(exits_by_party["b2"]["exit_actor"], "bidder")
        self.assertEqual(exits_by_party["b2"]["exit__inferred_as_dropout"], "dropout")
        self.assertEqual(exits_by_party["b2"]["exit__inferred_as_censoring"], "dropout")

        # Inferred bidder dropout (missed deadline) -> dropout in C1, censored in C2
        self.assertEqual(exits_by_party["b3"]["exit_actor"], "bidder")
        self.assertEqual(exits_by_party["b3"]["exit__inferred_as_dropout"], "dropout")
        self.assertEqual(exits_by_party["b3"]["exit__inferred_as_censoring"], "censored")

        # Target exclusions -> target_exclusion in BOTH C1 and C2
        for pid in ("b4", "b5"):
            self.assertEqual(exits_by_party[pid]["exit_actor"], "target")
            self.assertEqual(exits_by_party[pid]["exit__inferred_as_dropout"], "target_exclusion")
            self.assertEqual(exits_by_party[pid]["exit__inferred_as_censoring"], "target_exclusion")

        # Verify SQLite & DuckDB v_bidder_exits_c1 / v_bidder_exits_c2 NEVER leak target exclusions
        with tempfile.TemporaryDirectory(prefix="sec-dec-c-") as tmp:
            root = Path(tmp)
            jp = _write_json_lf(root / "decision-c-exits.json", doc)
            store_dir = root / "store"
            ledger_store.build_store([jp], store_dir)
            sqlite_path = store_dir / "deals.sqlite"

            con = duckdb.connect(":memory:")
            try:
                con.execute(f"ATTACH '{sqlite_path.as_posix()}' AS sec (TYPE sqlite, READ_ONLY)")
                c1_rows = con.execute(
                    "SELECT party_id, exit_actor, exit__inferred_as_dropout FROM sec.v_bidder_exits_c1 ORDER BY party_id"
                ).fetchall()
                c2_rows = con.execute(
                    "SELECT party_id, exit_actor, exit__inferred_as_censoring FROM sec.v_bidder_exits_c2 ORDER BY party_id"
                ).fetchall()
            finally:
                con.close()

            self.assertEqual(c1_rows, [("b2", "bidder", "dropout"), ("b3", "bidder", "dropout")])
            self.assertEqual(c2_rows, [("b2", "bidder", "dropout"), ("b3", "bidder", "censored")])


# ===========================================================================
# SUITE 4: Sandbox Runner, Sweep Harness, Comparator, Fetcher & Checker P0s
# ===========================================================================
class TestSuite4RunnerSweepComparatorFetcherAndCheckerRegressions(unittest.TestCase):
    def test_run_model_json_prepare_isolation_repair_cap_agy_subagents_and_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-runmodel-") as tmp:
            root = Path(tmp)
            schema_file = root / "schema.json"
            ledger_spec.write_schema_file(schema_file)
            schema_sha = run_model.sha256(schema_file)

            # 1. --dry-run prepare leaves target run_dir uncreated
            dry_dir = root / "dry-prepare"
            prep_dry_args = run_model.parser().parse_args([
                "prepare",
                "--provider", "opus",
                "--run-dir", str(dry_dir),
                "--deal", "stec",
                "--filing", STEC_FILING.name,
                "--output-format", "json",
                "--instruction", str(REPO_ROOT / "_dev/exp/brief_arm_c.md"),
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
                "--provider", "opus",
                "--run-dir", str(run_dir),
                "--deal", "stec",
                "--filing", STEC_FILING.name,
                "--output-format", "json",
                "--instruction", str(REPO_ROOT / "_dev/exp/brief_arm_c.md"),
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
            self.assertEqual(meta["instruction_name"], "EXTRACTION_BRIEF.md")
            self.assertEqual(meta["schema_name"], "schema.json")
            self.assertEqual(meta["schema_sha256"], schema_sha)
            self.assertEqual(meta["repair_depth"], 0)
            self.assertTrue((run_dir / "input" / "EXTRACTION_BRIEF.md").is_file())
            self.assertTrue((run_dir / "input" / "schema.json").is_file())

            state_dir = root / "state"
            scratch_dir = root / "scratch"
            state_dir.mkdir()
            scratch_dir.mkdir()
            bwrap_cmd = run_model.bwrap_base(run_dir, "opus", state_dir, scratch_dir)
            mounts = run_model._extract_mounts(bwrap_cmd)
            ro_targets = {m["target"] for m in mounts["ro_bind"]}
            rw_targets = {m["target"] for m in mounts["bind"]}
            work_root = str(run_model.WORK)
            self.assertIn(f"{work_root}/EXTRACTION_BRIEF.md", ro_targets)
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
                "launch", "--provider", "opus", "--run-dir", str(run_dir), "--dry-run",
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
                "launch", "--provider", "opus", "--run-dir", str(run_dir),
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
                "--provider", "opus",
                "--run-dir", str(repair_dir),
                "--deal", "stec",
                "--filing", STEC_FILING.name,
                "--output-format", "json",
                "--instruction", str(REPO_ROOT / "_dev/exp/brief_arm_c.md"),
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

            rep_bwrap = run_model.bwrap_base(repair_dir, "opus", state_dir, scratch_dir)
            rep_ro = {m["target"] for m in run_model._extract_mounts(rep_bwrap)["ro_bind"]}
            self.assertIn(f"{work_root}/extraction/stec.pre_repair.json", rep_ro)

            # Chained repair refusal (via repair output dir with pre_repair backup AND via .pre_repair.json directly)
            repaired_json = _write_json_lf(repair_dir / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            for bad_src in (repaired_json, pre_backup):
                with self.assertRaises(SystemExit) as rcm:
                    run_model.check_repair_source(bad_src, "stec")
                self.assertIn("refusing chained repair", str(rcm.exception))

            # Regression (dfa1b3b Bug #2): effort_sweep receipt.json-only repaired cells refused, Pass-1 allowed
            sweep_rep_cell = root / "sweep_repaired_cell"
            sweep_rep_json = _write_json_lf(sweep_rep_cell / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            _write_json_lf(sweep_rep_cell / "receipt.json", {
                "cell": {"id": "stec__arm_c", "deal": "stec"},
                "state": "completed",
                "repair": {
                    "attempted": True,
                    "repaired": True,
                    "repair_depth": 1,
                    "pre_repair_sha256": "a" * 64,
                },
            })
            with self.assertRaises(SystemExit) as rcm2:
                run_model.check_repair_source(sweep_rep_json, "stec")
            self.assertIn("refusing chained repair", str(rcm2.exception))

            # Non-extraction subdir matching via receipt.json cell.deal
            sweep_alt_cell = root / "sweep_alt_cell"
            sweep_alt_json = _write_json_lf(sweep_alt_cell / "sub" / "stec.json", _make_stec_roundtrip_ledger())
            _write_json_lf(sweep_alt_cell / "receipt.json", {
                "cell": {"id": "stec__arm_c", "deal": "stec"},
                "repair": {"attempted": True, "repaired": False, "repair_depth": 1},
            })
            with self.assertRaises(SystemExit) as rcm3:
                run_model.check_repair_source(sweep_alt_json, "stec")
            self.assertIn("refusing chained repair", str(rcm3.exception))

            # Unrepaired Pass-1 receipt.json must NOT trigger false chained-repair refusal
            sweep_pass1_cell = root / "sweep_pass1_cell"
            sweep_pass1_json = _write_json_lf(sweep_pass1_cell / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            _write_json_lf(sweep_pass1_cell / "receipt.json", {
                "cell": {"id": "stec__arm_c", "deal": "stec"},
                "state": "completed",
                "repair": {
                    "attempted": False,
                    "repaired": False,
                    "repair_depth": 0,
                    "pre_repair_sha256": None,
                },
            })
            run_model.check_repair_source(sweep_pass1_json, "stec")

            # 5. count_agy_subagents handles empty {"subagents": []} == 0
            self.assertEqual(run_model.count_agy_subagents({"subagents": []}), 0)
            self.assertEqual(run_model.count_agy_subagents({"step_update": {"subagent_info": {"subagents": []}}}), 0)
            self.assertEqual(run_model.count_agy_subagents({"subagents": [{"id": "child-1"}]}), 1)

            # 6. unfinished() and classify_outcome() on revise & repair quota failures
            # Repair pass: before repaired output exists, unfinished=True -> usage_limit classified properly
            repaired_json.unlink()
            self.assertTrue(run_model.unfinished(repair_dir, rep_meta))
            val_missing = run_model.validate_output(repair_dir)
            self.assertEqual(
                run_model.classify_outcome(
                    repair_dir,
                    rep_meta,
                    "opus",
                    validation=val_missing,
                    summary={"subtype": "success", "is_error": False, "served_models": [rep_meta["model"]]},
                    exit_code=0,
                    timed_out=False,
                    cancelled=False,
                    usage_limited=True,
                ),
                ("failed", "usage_limit"),
            )
            # Tampering with pre_repair backup triggers unfinished=True and pre_repair_modified failure
            _write_json_lf(repair_dir / "extraction" / "stec.json", _make_stec_roundtrip_ledger())
            pre_backup.write_text('{"tampered": true}\n', encoding="utf-8", newline="\n")
            self.assertTrue(run_model.unfinished(repair_dir, rep_meta))
            val_tampered = run_model.validate_output(repair_dir)
            self.assertEqual(
                run_model.classify_outcome(
                    repair_dir,
                    rep_meta,
                    "opus",
                    validation=val_tampered,
                    summary={"subtype": "success", "is_error": False, "served_models": [rep_meta["model"]]},
                    exit_code=0,
                    timed_out=False,
                    cancelled=False,
                    usage_limited=False,
                ),
                ("failed", "pre_repair_modified"),
            )

            # Revise pass: workbook exists but revision_notes.md missing -> unfinished=True -> usage_limit!
            rev_dir = root / "revise1"
            (rev_dir / "extraction").mkdir(parents=True)
            derived = ledger_derive.derive_deal(_make_stec_roundtrip_ledger(), slug="stec")
            ledger_project.project_xlsx(derived, rev_dir / "extraction" / "stec.xlsx")
            rev_meta = {
                "output_format": "xlsx",
                "mode": "revise",
                "expected_output": "stec.xlsx",
                "model": "claude-opus-5-5",
                "effort": "high",
            }
            _write_json_lf(rev_dir / "metadata.json", rev_meta)
            self.assertTrue(run_model.unfinished(rev_dir, rev_meta))
            rev_val = run_model.validate_output(rev_dir)
            self.assertEqual(
                run_model.classify_outcome(
                    rev_dir,
                    rev_meta,
                    "opus",
                    validation=rev_val,
                    summary={"subtype": "success", "is_error": False, "served_models": [rev_meta["model"]]},
                    exit_code=0,
                    timed_out=False,
                    cancelled=False,
                    usage_limited=True,
                ),
                ("failed", "usage_limit"),
            )

    def test_effort_sweep_plan_dry_run_budget_guards_cooldown_and_cancelled(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-sweep-") as tmp:
            root = Path(tmp)
            pkt = root / "pilot_pkt"
            runs_dir = root / "runs"

            # 1. Exact Section 6.3 plan + run --max-cost-usd 25.00 --dry-run (exit 0, zero spend)
            with contextlib.redirect_stdout(io.StringIO()):
                effort_sweep.main([
                    "plan",
                    "--packet", str(pkt),
                    "--arm-config", str(REPO_ROOT / "_dev/exp/arms_pilot.json"),
                    "--filings-root", str(REPO_ROOT / "raw_filing"),
                    "--deals", "mac-gray,kraton,providence-worcester",
                    "--replicates", "1",
                    "--seed", "42",
                ])
            plan_bytes = (pkt / "plan.json").read_bytes()
            self.assertNotIn(b"\r", plan_bytes)
            plan_doc = json.loads(plan_bytes.decode("utf-8"))
            self.assertEqual(len(plan_doc["cells"]), 6)
            self.assertEqual({c["arm_id"] for c in plan_doc["cells"]}, {"arm_a", "arm_c"})
            self.assertTrue((pkt / "schema.json").is_file())

            dry_out = io.StringIO()
            with contextlib.redirect_stdout(dry_out):
                effort_sweep.main([
                    "run",
                    "--packet", str(pkt),
                    "--runs-dir", str(runs_dir),
                    "--max-cost-usd", "25.00",
                    "--allow-unpriced-provider",
                    "--max-cells", "6",
                    "--dry-run",
                ])
            dry_doc = json.loads(dry_out.getvalue())
            self.assertTrue(dry_doc["dry_run"])
            self.assertFalse(dry_doc["executed"])
            self.assertEqual(dry_doc["pending_cells"], 6)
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
                    "--max-cells", "6",
                ])
            self.assertIn("--approve-paid", str(cm.exception))

            # 3. Unpriced provider (sol/agy) --allow-unpriced-provider + --max-cells gate
            unpriced_cells = [
                {"id": "c1", "provider": "sol", "model": "gpt-6.2-sol", "effort": "high", "deal": "stec", "filing": STEC_FILING.name},
                {"id": "c2", "provider": "agy", "model": "gemini-4-neon", "effort": "high", "deal": "stec", "filing": STEC_FILING.name},
            ]
            with self.assertRaises(SystemExit):
                effort_sweep.validate_budget(unpriced_cells, max_cost_usd=25.0)
            with self.assertRaises(SystemExit):
                effort_sweep.validate_budget(unpriced_cells, max_cost_usd=25.0, allow_unpriced_provider=True)
            with self.assertRaises(SystemExit):
                effort_sweep.validate_budget(
                    unpriced_cells, max_cost_usd=25.0, allow_unpriced_provider=True, max_cells=1
                )
            ok_budget = effort_sweep.validate_budget(
                unpriced_cells, max_cost_usd=25.0, allow_unpriced_provider=True, max_cells=2
            )
            self.assertEqual(ok_budget["unpriced_pending_cells"], 2)
            self.assertEqual(ok_budget["unpriced_providers"], ["agy", "sol"])

            # 4. usage_limit in RETRYABLE + usage_limit_resets_at + 30s cooldown math
            self.assertIn("usage_limit", effort_sweep.RETRYABLE)
            now_ref = dt.datetime(2026, 5, 1, 11, 50, 0, tzinfo=dt.timezone.utc)
            resets_iso = "2026-05-01T12:00:00Z"
            until_dt = effort_sweep.usage_limit_cooldown_until({"usage_limit_resets_at": resets_iso}, now=now_ref)
            self.assertEqual(until_dt, dt.datetime(2026, 5, 1, 12, 0, 30, tzinfo=dt.timezone.utc))
            self.assertEqual(
                effort_sweep.compute_usage_limit_wait({"usage_limit_resets_at": resets_iso}, now=now_ref),
                630.0,
            )
            fallback_until = effort_sweep.usage_limit_cooldown_until({}, now=now_ref)
            self.assertEqual(fallback_until, now_ref + dt.timedelta(seconds=effort_sweep.USAGE_LIMIT_FALLBACK_COOLDOWN_SECONDS))

            # 5. cancelled terminal handling (excluded from retry_failed, tracked in packet_status & summarize)
            c_cells = plan_doc["cells"][:3]
            c_pkt = root / "cancelled_pkt"
            c_runs = root / "cancelled_runs"
            _write_json_lf(c_pkt / "plan.json", {**plan_doc, "cells": c_cells})

            for idx, (state, reason) in enumerate([
                ("cancelled", "cancelled"),
                ("failed", "usage_limit"),
                ("completed", None),
            ]):
                cell = c_cells[idx]
                cdir = c_pkt / "runs" / cell["id"]
                cdir.mkdir(parents=True, exist_ok=True)
                _write_json_lf(cdir / "status.json", {
                    "state": state,
                    "failure_reason": reason,
                    "elapsed_seconds": 12.5,
                    "usage": {"tokens": {"input_tokens": 1000, "output_tokens": 500}, "cost_usd": 0.1},
                    "provider": {"served_models": [cell["model"]], "num_turns": 2},
                })
                _write_json_lf(cdir / "receipt.json", {
                    "cell": cell,
                    "state": state,
                    "failure_reason": reason,
                    "usage_limit_resets_at": "2099-01-01T00:00:00Z" if reason == "usage_limit" else None,
                    "recorded_at": "2026-05-01T12:00:00Z",
                    "mismatches": [],
                    "network_commands": [],
                    "web_or_delegation": [],
                    "check_summary": None,
                    "cost_usd": 0.1,
                })

            pstat_before = effort_sweep.packet_status(c_pkt, c_runs)
            self.assertEqual(pstat_before["counts"]["cancelled"], 1)
            self.assertEqual(pstat_before["counts"]["failed"], 1)
            self.assertEqual(pstat_before["counts"]["completed"], 1)

            with contextlib.redirect_stdout(io.StringIO()):
                cooldowns = effort_sweep.retry_failed(c_pkt, c_runs)
            self.assertIn(c_cells[1]["provider"], cooldowns)
            # cancelled cell MUST NOT be archived/retried; usage_limit cell MUST be archived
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

    def _build_packet(
        self,
        packet_dir: Path,
        deal_pairs: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any] | None]],
        *,
        filing_map: dict[str, Path] | None = None,
    ) -> None:
        """Create a real effort_sweep packet directory with arm_a (.xlsx) and arm_c (.json)."""
        cells: list[dict[str, Any]] = []
        arms_meta = [
            {"arm_id": "arm_a", "arm_label": "Arm A Excel", "output_format": "xlsx", "role": "primary"},
            {"arm_id": "arm_c", "arm_label": "Arm C JSON", "output_format": "json", "role": "primary"},
        ]
        for deal, doc_a, doc_c, extra_c in deal_pairs:
            filing = (filing_map or {}).get(deal)
            for arm_id, fmt, doc in (("arm_a", "xlsx", doc_a), ("arm_c", "json", doc_c)):
                cid = f"{deal}__{arm_id}"
                cell = {
                    "id": cid,
                    "deal": deal,
                    "arm": arm_id,
                    "arm_id": arm_id,
                    "output_format": fmt,
                    "replicate": 1,
                    "filing": filing.name if filing else "",
                    "filing_dir": str(filing.parent) if filing else "",
                }
                cells.append(cell)
                cdir = packet_dir / "runs" / cid
                ext = cdir / "extraction"
                ext.mkdir(parents=True, exist_ok=True)
                if fmt == "xlsx":
                    derived_a = ledger_derive.derive_deal(doc, slug=deal)
                    out_p = ledger_project.project_xlsx(derived_a, ext / f"{deal}.xlsx")
                    _write_json_lf(cdir / "receipt.json", {
                        "cell": cell,
                        "state": "completed",
                        "output_format": "xlsx",
                        "output_path": str(out_p),
                        "cost_usd": 2.50,
                    })
                    _write_json_lf(cdir / "status.json", {"state": "completed", "elapsed_seconds": 120.0})
                else:
                    out_p = _write_json_lf(ext / f"{deal}.json", doc)
                    rec: dict[str, Any] = {
                        "cell": cell,
                        "state": "completed",
                        "output_format": "json",
                        "output_path": str(out_p),
                        "cost_usd": 1.50,
                    }
                    if extra_c:
                        rec.update(extra_c)
                    _write_json_lf(cdir / "receipt.json", rec)
                    _write_json_lf(cdir / "status.json", {"state": "completed", "elapsed_seconds": 80.0})

        _write_json_lf(packet_dir / "plan.json", {"arms": arms_meta, "cells": cells})

    def test_ledger_compare_packet_zero_format_penalty_tier1_gates_blinding_spot_check_and_compare_alex(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-compare-") as tmp:
            root = Path(tmp)

            # 1. Zero format penalty: arm_a (.xlsx) vs arm_c (.json) with corporate suffix alias, stock range, no deadline
            doc_a = _base_ledger(
                slug="stec",
                parties=[{"id": "b1", "name": "Acme Corp.", "role": "bidder", "bidder_type": "strategic"}],
                rounds=[{
                    "id": "r1",
                    "process_id": "p1",
                    "round_num": 1,
                    "opening_trigger": "single_bidder_launch",
                    "finality": "announced_final",
                    "how_opened_note": "Opened with no formal deadline.",
                    "how_ended_note": "Signed.",
                }],
                events=[
                    _ev("e1", "round_opened", "target", "2013-03-13", round_id="r1", quote_pair=STEC_Q2, invited_party_ids=["b1"]),
                    _ev("e2", "nda_signed", "b1", "2013-03-15", round_id="r1", quote_pair=STEC_Q2),
                    _ev(
                        "e3",
                        "bid",
                        "b1",
                        "2013-04-10",
                        round_id="r1",
                        quote_pair=STEC_Q3,
                        upfront={"kind": "point", "val": 6.85},
                        stock={"kind": "range", "lo": 20, "hi": 30},
                        has_agreement_markup=True,
                        conditions={
                            "due_diligence": "complete",
                            "financing": "not_needed",
                            "regulatory": "no_concern",
                            "exclusivity": "not_stated",
                        },
                    ),
                    _ev("e4", "merger_agreement_signed", "b1", "2013-06-23", round_id="r1", quote_pair=STEC_Q4),
                ],
            )
            doc_c = copy.deepcopy(doc_a)
            doc_c["parties"][0]["name"] = "Acme"
            doc_c["parties"][0]["aliases"] = ["Acme Corp."]

            pkt_go = root / "pkt_go"
            out_go = root / "out_go"
            self._build_packet(pkt_go, [("stec", doc_a, doc_c, None)], filing_map={"stec": STEC_FILING})
            cmp_stdout = io.StringIO()
            with contextlib.redirect_stdout(cmp_stdout):
                rc_cmp = ledger_cli.main([
                    "compare", "--packet", str(pkt_go), "--out", str(out_go), "--seed", "12345",
                ])
            self.assertEqual(rc_cmp, 0)
            # Regression (dfa1b3b Bug #3): cli compare prints real recommendation [GO], never hardcoded [done]
            self.assertIn("compare [GO]:", cmp_stdout.getvalue())
            rep_go = json.loads((out_go / "arm_comparison.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_go["gates"]["tier1"]["status"], "PASS")
            self.assertEqual(rep_go["gates"]["recommendation"], "GO")
            self.assertEqual(rep_go["cohorts"]["overall"]["formality_conditions"]["T1_agreement"], 1.0)
            self.assertEqual(rep_go["cohorts"]["overall"]["formality_conditions"]["T1_T2_agreement"], 1.0)
            self.assertEqual(rep_go["discrepancies_count"], 0)

            # 2. Blinded adjudication ("Model X"/"Model Y", zero arm leaks) + Arm B spot-check top-2 selection
            disagree_pairs: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any] | None]] = []
            for slug, extra_rounds, flip_cond in [
                ("deal-small", False, True),
                ("deal-big-one", True, True),
                ("deal-big-two", True, True),
            ]:
                da_d = copy.deepcopy(doc_a)
                da_d["deal"]["slug"] = slug
                dc_d = copy.deepcopy(doc_a)
                dc_d["deal"]["slug"] = slug
                if flip_cond:
                    # Arm C codes financing contingent (Heavy -> Informal T1) whereas Arm A codes Formal T1
                    dc_d["events"][2]["conditions"]["financing"] = "contingent"
                if extra_rounds:
                    # Add a second round in Arm C to create larger material disagreement score
                    dc_d["rounds"].append({
                        "id": "r2",
                        "process_id": "p1",
                        "round_num": 2,
                        "opening_trigger": "definitive_negotiation",
                        "finality": "not_final",
                        "how_opened_note": "Extra round.",
                        "how_ended_note": "Signed.",
                    })
                    dc_d["events"].insert(
                        3,
                        _ev("e9", "round_opened", "target", "2013-05-01", round_id="r2", quote_pair=STEC_Q2, invited_party_ids=["b1"]),
                    )
                disagree_pairs.append((slug, da_d, dc_d, None))

            pkt_spot = root / "pkt_spot"
            out_spot = root / "out_spot"
            self._build_packet(
                pkt_spot,
                disagree_pairs,
                filing_map={d[0]: STEC_FILING for d in disagree_pairs},
            )
            rep_spot = ledger_compare.compare_packet(pkt_spot, out_spot, seed=77, blind_adjudication=True)
            blind_md = (out_spot / "blind_adjudication.md").read_text(encoding="utf-8")
            blind_key = json.loads((out_spot / "blind_key.json").read_text(encoding="utf-8"))
            self.assertIn("Model X", blind_md)
            self.assertIn("Model Y", blind_md)
            for forbidden_leak in ("arm_a", "arm_c", "Arm A", "Arm C", ".xlsx", ".json"):
                self.assertNotIn(forbidden_leak, blind_md, f"Blinded adjudication leaked {forbidden_leak!r}")
            self.assertEqual(len(blind_key["deals"]), 3)
            spot = rep_spot["gates"]["arm_b_spot_check"]
            self.assertTrue(spot["triggered"])
            self.assertEqual(len(spot["recommended_deals"]), 2)
            self.assertEqual(set(spot["recommended_deals"]), {"deal-big-one", "deal-big-two"})

            # 3. Tier 1 Hard Safety Gates blocking GO
            # 3a. Quote match < 99% (fabricated quote) + cli compare prints [REVERT]
            bad_quote_c = copy.deepcopy(doc_c)
            bad_quote_c["events"][0]["quote"] = "Fabricated quote absent from real sTec proxy HTML."
            pkt_t1q = root / "pkt_t1_quote"
            out_t1q = root / "out_t1_quote"
            self._build_packet(pkt_t1q, [("stec", doc_a, bad_quote_c, None)], filing_map={"stec": STEC_FILING})
            rev_stdout = io.StringIO()
            with contextlib.redirect_stdout(rev_stdout):
                rc_rev = ledger_cli.main(["compare", "--packet", str(pkt_t1q), "--out", str(out_t1q), "--no-blind"])
            self.assertEqual(rc_rev, 0)
            self.assertIn("compare [REVERT]:", rev_stdout.getvalue())
            rep_t1q = json.loads((out_t1q / "arm_comparison.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_t1q["gates"]["tier1"]["status"], "BLOCKED")
            self.assertFalse(rep_t1q["gates"]["tier1"]["gates"]["verbatim_quote_match"]["passed"])
            self.assertEqual(rep_t1q["gates"]["recommendation"], "REVERT")

            # 3b. Partial-buyer leakage: explicit scope_only_partial NDA AND unflagged partial-only NDA+other_scope_bid (dfa1b3b Bug #1a & #1b)
            bad_part_c = copy.deepcopy(doc_c)
            bad_part_c["parties"].append({
                "id": "b2", "name": "Partial Buyer", "role": "bidder", "bidder_type": "strategic", "scope_only_partial": True,
            })
            bad_part_c["events"].insert(2, _ev("e9", "nda_signed", "b2", "2013-03-16", round_id="r1", quote_pair=STEC_Q2))
            pkt_t1p = root / "pkt_t1_partial"
            self._build_packet(pkt_t1p, [("stec", doc_a, bad_part_c, None)], filing_map={"stec": STEC_FILING})
            rep_t1p = ledger_compare.compare_packet(pkt_t1p, root / "out_t1_partial", blind_adjudication=False)
            self.assertFalse(rep_t1p["gates"]["tier1"]["gates"]["partial_buyer_leakage"]["passed"])
            self.assertEqual(rep_t1p["gates"]["recommendation"], "REVERT")

            # Unflagged partial-only party with NDA + other_scope_bid + deadline + signing:
            # MUST NOT be masked by layer3_auto exit, MUST emit scope.partial_only_unclosed,
            # MUST NOT inflate auction_met, and MUST fail Tier 1 Gate #3 in both JSON and Layer 3 CSV comparisons!
            unflagged_part = copy.deepcopy(doc_c)
            unflagged_part["parties"].append({
                "id": "b2", "name": "Unflagged Partial Co", "role": "bidder", "bidder_type": "strategic",
            })
            unflagged_part["events"][0]["sets_due_date"] = "2013-04-15"
            unflagged_part["events"].insert(2, _ev("e9", "nda_signed", "b2", "2013-03-16", round_id="r1", quote_pair=STEC_Q2))
            unflagged_part["events"].insert(
                4,
                _ev(
                    "e10",
                    "other_scope_bid",
                    "b2",
                    "2013-04-12",
                    round_id="r1",
                    quote_pair=STEC_Q2,
                    other_scope={"scope": "Division X only", "consideration": "$10M cash"},
                    stock={"kind": "exact", "pct": 0},
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
            )
            unflagged_part["events"].insert(5, _ev("e11", "deadline", "target", "2013-04-15", round_id="r1", quote_pair=STEC_Q2, deadline_outcome="enforced"))
            self.assertTrue(ledger_validate.validate_ledger(unflagged_part).ok)
            der_unflagged = ledger_derive.derive_deal(unflagged_part, slug="stec")
            flag_codes = {af["code"] for af in der_unflagged.audit_flags}
            self.assertIn("scope.partial_only_unclosed", flag_codes)
            self.assertFalse(
                any(p["party_id"] == "b2" and p.get("exit_source") == "layer3_auto" for p in der_unflagged.participation),
                "Unflagged partial-only party must not be masked by a synthetic layer3_auto exit",
            )
            self.assertEqual(der_unflagged.deal["auction_met"], 0)
            b2_nda = next(p for p in der_unflagged.participation if p["event_id"] == "e9")
            self.assertEqual((b2_nda["live_lo"], b2_nda["live_hi"], b2_nda["live_point"]), (1, 2, 1))

            pkt_t1u = root / "pkt_t1_unflagged_partial"
            self._build_packet(pkt_t1u, [("stec", doc_a, unflagged_part, None)], filing_map={"stec": STEC_FILING})
            rep_t1u_json = ledger_compare.compare_packet(pkt_t1u, root / "out_t1_unflagged_json", blind_adjudication=False)
            self.assertFalse(rep_t1u_json["gates"]["tier1"]["gates"]["partial_buyer_leakage"]["passed"])
            self.assertGreaterEqual(rep_t1u_json["gates"]["tier1"]["gates"]["partial_buyer_leakage"]["count"], 1)
            self.assertEqual(rep_t1u_json["gates"]["recommendation"], "REVERT")

            # Also verify Layer 3 CSV directory comparison catches scope.partial_only_unclosed
            l3_clean = root / "l3_clean"
            l3_leaky = root / "l3_leaky"
            ledger_store.build_store([_write_json_lf(root / "clean_a.json", doc_a)], l3_clean)
            ledger_store.build_store([_write_json_lf(root / "leaky_c.json", unflagged_part)], l3_leaky)
            rep_t1u_csv = ledger_compare.compare_sources(
                l3_clean, l3_leaky, root / "out_t1_unflagged_csv", deal="stec", blind_adjudication=False
            )
            self.assertFalse(rep_t1u_csv["gates"]["tier1"]["gates"]["partial_buyer_leakage"]["passed"])
            self.assertEqual(rep_t1u_csv["gates"]["recommendation"], "REVERT")

            # 3c. Decision A/D/E violations: fabricated exact count ("several"), unquantified CVR dropping upfront, expiry H3
            bad_dec_c = copy.deepcopy(doc_c)
            bad_dec_c["parties"].append({"id": "c1", "name": "Several parties", "role": "cohort", "bidder_type": "strategic"})
            bad_dec_c["events"].insert(
                2,
                _ev("e9", "nda_signed", "c1", "2013-03-16", round_id="r1", quote_pair=STEC_Q2, count={"kind": "exact", "n": 4, "raw_phrase": "several parties"}),
            )
            bad_dec_c["events"].insert(
                4,
                _ev(
                    "e10",
                    "bid",
                    "b1",
                    "2013-04-12",
                    round_id="r1",
                    quote_pair=STEC_Q3,
                    unpriced_basis="imprecise_words",
                    cvr={"unquantified": True, "terms": "CVR"},
                    conditions={"reprice_or_walkaway": True},
                    note="Offer expired at 5:00 p.m. on April 15.",
                ),
            )
            pkt_t1d = root / "pkt_t1_dec"
            self._build_packet(pkt_t1d, [("stec", doc_a, bad_dec_c, None)], filing_map={"stec": STEC_FILING})
            rep_t1d = ledger_compare.compare_packet(pkt_t1d, root / "out_t1_dec", blind_adjudication=False)
            dec_gate = rep_t1d["gates"]["tier1"]["gates"]["decisions_a_d_e"]
            self.assertFalse(dec_gate["passed"])
            self.assertGreaterEqual(dec_gate["fabricated_point_counts"], 1)
            self.assertGreaterEqual(dec_gate["upfront_dropped_for_unquantified_cvr"], 1)
            self.assertGreaterEqual(dec_gate["heavy_from_regulatory_or_expiry"], 1)
            self.assertEqual(rep_t1d["gates"]["recommendation"], "REVERT")

            # 3d. 1-pass bounded repair caps recommendation at REFINE (never GO)
            pkt_t1r = root / "pkt_t1_repair"
            self._build_packet(
                pkt_t1r,
                [("stec", doc_a, doc_c, {"repair": {"attempted": True, "repaired": True, "repair_depth": 1}})],
                filing_map={"stec": STEC_FILING},
            )
            rep_t1r = ledger_compare.compare_packet(pkt_t1r, root / "out_t1_repair", blind_adjudication=False)
            self.assertEqual(rep_t1r["gates"]["tier1"]["status"], "ALLOWS_REFINE")
            self.assertEqual(rep_t1r["gates"]["recommendation"], "REFINE")

            # 4. compare_alex.py T1_T2 + Layer 3 CSV folder ingestion
            self.assertIn("T1_T2", compare_alex.READINGS)
            stec_json = _write_json_lf(root / "stec_alex.json", _make_stec_roundtrip_ledger())
            l3_dir = root / "l3_alex"
            ledger_store.build_store([stec_json], l3_dir)

            seed_csv = root / "seed.csv"
            seed_csv.write_text(
                "deal,deal_number,target\nstec,99999,sTec Inc.\n",
                encoding="utf-8",
                newline="\n",
            )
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

            alex_report = compare_alex.compare(l3_dir, "stec", alex_xlsx, seed_csv)
            self.assertEqual(alex_report["summary"]["input_kind"], "layer3_csv")
            self.assertIn("T1_T2", alex_report["summary"]["readings"])
            self.assertEqual(alex_report["summary"]["readings"]["T1"]["agree"], 3)
            self.assertEqual(alex_report["summary"]["readings"]["T1_T2"]["agree"], 3)

    def test_fetch_filing_crlf_decompression_sc_tot_and_manifest_lock(self) -> None:
        # 1. CRLF SGML parsing + document_bytes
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
        self.assertEqual(parsed["form_type"], "DEFM14A")
        self.assertEqual(parsed["date_filed"], "2013-08-08")
        self.assertEqual(parsed["subject_company"], "STEC INC")
        self.assertEqual(len(parsed["documents"]), 1)
        self.assertTrue(parsed["documents"][0]["background"])
        self.assertEqual(fetch_filing.default_document(parsed["documents"], "DEFM14A"), "proxy.htm")
        doc_raw = fetch_filing.document_bytes(sgml, "proxy.htm")
        self.assertIn(b"Background of the Merger", doc_raw)

        # 2. Decompression: identity, gzip, x-gzip, zlib-wrapped deflate, raw deflate
        payload = b"<html><body>Background of the Offer: $6.85 per share</body></html>" * 5
        self.assertEqual(fetch_filing._decompress_body(payload, ""), payload)
        self.assertEqual(fetch_filing._decompress_body(gzip.compress(payload), "gzip"), payload)
        self.assertEqual(fetch_filing._decompress_body(gzip.compress(payload), "x-gzip"), payload)
        self.assertEqual(fetch_filing._decompress_body(zlib.compress(payload), "deflate"), payload)
        raw_comp = zlib.compressobj(level=6, wbits=-zlib.MAX_WBITS)
        raw_deflate = raw_comp.compress(payload) + raw_comp.flush()
        self.assertEqual(fetch_filing._decompress_body(raw_deflate, "deflate"), payload)

        # 3. SC TO-T exhibit matcher variants
        sc_cases = [
            (
                "standard EX-99.(A)(1)(A)",
                [
                    {"type": "SC TO-T", "filename": "cover.htm", "description": "SC TO-T", "html": True, "background": False},
                    {"type": "EX-99.(A)(1)(A)", "filename": "otp.htm", "description": "Offer to Purchase", "html": True, "background": True},
                    {"type": "EX-99.(A)(1)(B)", "filename": "lot.htm", "description": "Letter of Transmittal", "html": True, "background": False},
                ],
                "otp.htm",
            ),
            (
                "dot-separated EX-99.A.1.A",
                [
                    {"type": "EX-99.A.1.A", "filename": "ex99a1a.htm", "description": "Offer to Purchase", "html": True, "background": True},
                    {"type": "EX-99.A.1.B", "filename": "ex99a1b.htm", "description": "Letter of Transmittal", "html": True, "background": False},
                ],
                "ex99a1a.htm",
            ),
            (
                "roman numeral EX-99.(a)(1)(i) excluding (ii)",
                [
                    {"type": "EX-99.(a)(1)(i)", "filename": "ex99a1i.htm", "description": "Offer to Purchase", "html": True, "background": True},
                    {"type": "EX-99.(a)(1)(ii)", "filename": "ex99a1ii.htm", "description": "Letter of Transmittal", "html": True, "background": False},
                ],
                "ex99a1i.htm",
            ),
            (
                "tier-2 EX-99.(A)(1) with Offer to Purchase",
                [
                    {"type": "EX-99.(A)(1)", "filename": "offer.htm", "description": "Offer to Purchase", "html": True, "background": True},
                    {"type": "EX-99.(A)(1)", "filename": "transmittal.htm", "description": "Letter of Transmittal", "html": True, "background": False},
                ],
                "offer.htm",
            ),
            (
                "tier-3 generic EX-99 with Offer to Purchase",
                [
                    {"type": "EX-99", "filename": "press.htm", "description": "Press Release", "html": True, "background": False},
                    {"type": "EX-99", "filename": "offer_to_purchase.htm", "description": "Offer to Purchase", "html": True, "background": True},
                ],
                "offer_to_purchase.htm",
            ),
        ]
        for label, docs, expected_fn in sc_cases:
            with self.subTest(sc_to_t_variant=label):
                self.assertEqual(fetch_filing.default_document(docs, "SC TO-T"), expected_fn)

        # 4. Cross-platform manifest_lock multi-thread concurrency (zero lost writes)
        with tempfile.TemporaryDirectory(prefix="sec-mlock-") as tmp:
            mpath = Path(tmp) / "MANIFEST.csv"
            errors: list[BaseException] = []

            def worker(idx: int) -> None:
                try:
                    fetch_filing.upsert_manifest(
                        mpath,
                        {
                            "file": f"deal-{idx}_2024-01-0{idx}_DEFM14A.htm",
                            "deal": f"deal-{idx}",
                            "form_type": "DEFM14A",
                            "date_filed": f"2024-01-0{idx}",
                            "source_url": f"https://www.sec.gov/Archives/edgar/data/{idx}/000000000{idx}-24-000001.txt",
                            "document": f"d{idx}.htm",
                            "fetched_utc": "2026-05-01T00:00:00Z",
                            "bytes": "1234",
                            "sha256": f"{idx:064x}",
                        },
                    )
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(1, 7)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            saved = fetch_filing.read_csv(mpath)
            self.assertEqual([r["deal"] for r in saved], [f"deal-{i}" for i in range(1, 7)])

    def test_check_lean_row_ref_non_expansion_and_blank_cell_regressions(self) -> None:
        # 1. parse_affected_rows non-expansion of years/dates/percentages vs valid ranges
        self.assertEqual(check_lean.parse_affected_rows("#5 - 2024 board meeting"), ({5}, True))
        self.assertEqual(check_lean.parse_affected_rows("#3 - 2024-06-15"), ({3}, True))
        self.assertEqual(check_lean.parse_affected_rows("#5 - 10% break fee"), ({5}, True))
        self.assertEqual(check_lean.parse_affected_rows("#5-#8"), ({5, 6, 7, 8}, True))
        self.assertEqual(check_lean.parse_affected_rows("#5 - #8"), ({5, 6, 7, 8}, True))
        self.assertEqual(
            check_lean.parse_affected_rows("Rows 2, 4-6; June 5 board meeting omitted"),
            ({2, 4, 5, 6}, True),
        )

        # 2. Blank Due dates / Initiation / None cell regressions without crashes
        with tempfile.TemporaryDirectory(prefix="sec-lean-reg-") as tmp:
            root = Path(tmp)
            doc = _make_stec_roundtrip_ledger()
            # Drop formal deadlines so Rounds sheet has blank Due dates
            doc["events"] = [ev for ev in doc["events"] if ev["event_type"] != "deadline"]
            for ev in doc["events"]:
                ev.pop("sets_due_date", None)
            derived = ledger_derive.derive_deal(doc, slug="stec")
            xlsx_path = ledger_project.project_xlsx(derived, root / "stec_blank_due.xlsx")

            # Blank Due dates / Initiation / None cells must NOT crash LeanChecker and emit structured issues
            rep_no_dl = check_lean.LeanChecker(xlsx_path, STEC_FILING).run()
            self.assertEqual(rep_no_dl["summary"]["errors"], 0, f"No-deadline workbook caused error: {rep_no_dl['issues']}")

            wb = openpyxl.load_workbook(xlsx_path)
            ws_rounds = wb["Rounds"]
            due_col = [ws_rounds.cell(1, c).value for c in range(1, ws_rounds.max_column + 1)].index("Due dates") + 1
            ws_rounds.cell(2, due_col).value = None
            xlsx_blank_due = root / "stec_blank_due_cell.xlsx"
            wb.save(xlsx_blank_due)
            wb.close()

            rep_due = check_lean.LeanChecker(xlsx_blank_due, STEC_FILING).run()
            due_codes = {iss["code"] for iss in rep_due["issues"]}
            self.assertIn("rounds.required", due_codes)

            # Blank Initiation + explicit None in optional Deal ledger cells must not crash LeanChecker
            wb2 = openpyxl.load_workbook(xlsx_path)
            ws_facts = wb2["Deal facts"]
            for r in range(2, ws_facts.max_row + 1):
                if ws_facts.cell(r, 1).value == "Initiation":
                    ws_facts.cell(r, 2).value = None
            ws_ledger = wb2["Deal ledger"]
            ws_ledger.cell(2, 29).value = None  # Note = None
            xlsx_blank_init = root / "stec_blank_init.xlsx"
            wb2.save(xlsx_blank_init)
            wb2.close()

            rep_init = check_lean.LeanChecker(xlsx_blank_init, STEC_FILING).run()
            self.assertIn("summary", rep_init)
            self.assertIn("issues", rep_init)
            self.assertTrue(any(iss.get("sheet") == "Deal facts" for iss in rep_init["issues"]))

    def test_repo_check_ssot_guards_catch_corrupted_pilot_and_crlf(self) -> None:
        # 1. Real repo passes all SSOT checks cleanly
        real_errors: list[str] = []
        repo_check._check_ssot(REPO_ROOT, real_errors)
        self.assertEqual(real_errors, [])
        self.assertIs(effort_sweep.TERMINAL_STATES, run_model.TERMINAL_STATES)
        self.assertIs(effort_sweep.count_agy_subagents, run_model.count_agy_subagents)
        self.assertEqual(
            tuple(compare_alex.READINGS),
            tuple(derive_analysis.FORMALITY_READINGS),
        )
        self.assertEqual(
            tuple(compare_alex.READINGS),
            tuple(ledger_spec.FORMALITY_READINGS),
        )
        self.assertIn("T1_T2", compare_alex.READINGS)
        for brief_name in ("brief_arm_b.md", "brief_arm_c.md"):
            brief_txt = (REPO_ROOT / "_dev" / "exp" / brief_name).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", brief_txt, f"_dev/exp/{brief_name} must be em-dash-free")

        # 2. Negative check on _check_exp_pilot: CRLF + em dash + invalid model + missing instruction caught
        with tempfile.TemporaryDirectory(prefix="sec-exp-neg-") as tmp:
            fake_root = Path(tmp)
            exp_dir = fake_root / "_dev" / "exp"
            exp_dir.mkdir(parents=True)
            (exp_dir / "note.md").write_bytes(b"line1\r\nline2\r\n")
            (exp_dir / "brief_arm_b.md").write_text("Arm B \u2014 em dash violation\n", encoding="utf-8", newline="\n")
            (exp_dir / "brief_arm_c.md").write_text("Arm C \u2014 em dash violation\n", encoding="utf-8", newline="\n")
            bad_cfg = {
                "defaults": {"engine": "nonexistent_engine"},
                "arms": [{
                    "id": "arm_bad",
                    "provider": "opus",
                    "model": "claude-does-not-exist",
                    "effort": "high",
                    "output_format": "csv",
                    "instruction_path": "_dev/exp/missing.md",
                }],
            }
            (exp_dir / "arms_pilot.json").write_text(json.dumps(bad_cfg) + "\n", encoding="utf-8", newline="\n")
            neg_errors: list[str] = []
            repo_check._check_exp_pilot(fake_root, neg_errors)
            joined = "\n".join(neg_errors)
            self.assertIn("CR/CRLF", joined)
            self.assertIn("_dev/exp/brief_arm_b.md contains em dash", joined)
            self.assertIn("_dev/exp/brief_arm_c.md contains em dash", joined)
            self.assertIn("nonexistent_engine", joined)
            self.assertIn("invalid model", joined)
            self.assertIn("invalid output_format", joined)
            self.assertIn("instruction_path does not exist", joined)

    def test_step1_audit_regressions_auction_screen_exits_partial_cvr_returns_and_scorecard(self) -> None:
        # 1. Auction screen uses supported lower bound ONLY (nearly 10 -> lo=1 -> Not met; live_point=9 preserved)
        doc_nearly = _base_ledger(
            slug="nearly-ten-nda",
            acquirer_id=None,
            signed_date=None,
            parties=[
                {"id": "c1", "name": "Nearly 10 financial parties", "role": "cohort", "bidder_type": "financial"},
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
                _ev("e1", "round_opened", "target", "2014-01-05", round_id="r1"),
                _ev(
                    "e2",
                    "nda_signed",
                    "c1",
                    "2014-01-10",
                    round_id="r1",
                    count={"kind": "nearly", "n": 10, "raw_phrase": "nearly ten parties"},
                ),
            ],
        )
        d_nearly = ledger_derive.derive_deal(doc_nearly, slug="nearly-ten-nda")
        self.assertEqual(d_nearly.processes[0]["auction_met"], 0)
        self.assertEqual(d_nearly.processes[0]["auction_status"], "Not met")
        self.assertEqual(d_nearly.processes[0]["auction_count_lo"], 1)
        self.assertEqual(d_nearly.processes[0]["auction_count_hi"], 9)
        e2_part = next(p for p in d_nearly.participation if p["event_id"] == "e2")
        self.assertEqual(e2_part["live_point"], 9)
        self.assertTrue(any(af["code"] == "auction_screen.uncertain_bound" for af in d_nearly.audit_flags))

        # 2. Earliest-event exit attribution (later withdrawal superseded by earlier P1 exclusion & P3 deadline)
        #    + silence after unsolicited bid does NOT trigger never-left undo!
        doc_exit = _base_ledger(
            slug="earliest-exit-audit",
            acquirer_id="b1",
            signed_date="2014-05-01",
            parties=[
                {"id": "b1", "name": "Bidder 1", "role": "bidder", "bidder_type": "financial"},
                {"id": "b2", "name": "Bidder 2", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b3", "name": "Bidder 3", "role": "bidder", "bidder_type": "strategic"},
                {"id": "b4", "name": "Bidder 4", "role": "bidder", "bidder_type": "financial"},
                {"id": "b5", "name": "Bidder 5", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[
                {
                    "id": "r1",
                    "process_id": "p1",
                    "round_num": 1,
                    "opening_trigger": "competitive_outreach",
                    "finality": "not_final",
                    "how_opened_note": "Round 1.",
                    "how_ended_note": "Deadline reached.",
                },
                {
                    "id": "r2",
                    "process_id": "p1",
                    "round_num": 2,
                    "opening_trigger": "stage_admission",
                    "finality": "announced_final",
                    "how_opened_note": "Round 2 invites b1 only.",
                    "how_ended_note": "Signed.",
                },
            ],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1", sets_due_date="2014-03-15"),
                _ev("e2", "nda_signed", "b1", "2014-03-02", round_id="r1"),
                _ev("e3", "nda_signed", "b2", "2014-03-02", round_id="r1"),
                _ev("e4", "nda_signed", "b3", "2014-03-02", round_id="r1"),
                _ev("e5", "nda_signed", "b4", "2014-03-02", round_id="r1"),
                _ev("e6", "nda_signed", "b5", "2014-03-02", round_id="r1"),
                # b1, b3, b4 bid in Round 1; b2 misses March 15 deadline and withdraws March 18; b5 withdraws ON March 15
                _ev("e7", "bid", "b1", "2014-03-15", round_id="r1", upfront={"kind": "point", "val": 20.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "incomplete", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e8", "bid", "b3", "2014-03-15", round_id="r1", upfront={"kind": "point", "val": 19.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "incomplete", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e9", "bid", "b4", "2014-03-15", round_id="r1", upfront={"kind": "point", "val": 18.5}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "incomplete", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e10", "deadline", "target", "2014-03-15", round_id="r1", deadline_outcome="enforced"),
                _ev("e11", "withdrew", "b5", "2014-03-15", round_id="r1", exit_reason="value_below_market", note="Explicit withdrawal on due date."),
                _ev("e12", "withdrew", "b2", "2014-03-18", round_id="r1", exit_reason="other_stated", note="Internal priorities."),
                # Round 2 invites ONLY b1; b3 later withdraws March 28; b4 sends unsolicited bid March 29 followed by silence
                _ev("e13", "round_opened", "target", "2014-03-25", round_id="r2", invited_party_ids=["b1"]),
                _ev("e14", "withdrew", "b3", "2014-03-28", round_id="r2", exit_reason="lower_than_rivals", note="Notified banker."),
                _ev("e15", "bid", "b4", "2014-03-29", round_id="r2", uninvited=True, upfront={"kind": "point", "val": 19.5}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "incomplete", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e16", "merger_agreement_signed", "b1", "2014-05-01", round_id="r2"),
            ],
            questions=[{
                "id": "q1",
                "kind": "substantive",
                "question": "Should b2 exit on March 15 or March 18?",
                "recommended_answer": "March 15 missed deadline.",
                "rationale": "Missed Round 1 due date before March 18 call.",
                "pages": ["p. 10"],
                "event_ids": ["e12"],
                "impact": "Exit date.",
            }],
        )
        d_exit = ledger_derive.derive_deal(doc_exit, slug="earliest-exit-audit")
        exits_by_pid = {
            p["party_id"]: p for p in d_exit.participation if p["event_type"] in ledger_spec.EXIT_EVENT_TYPES
        }
        # b2: missed March 15 deadline supersedes March 18 withdrawal, preserving exit_reason + single exit
        self.assertEqual(exits_by_pid["b2"]["event_type"], "did_not_submit")
        self.assertEqual(exits_by_pid["b2"]["sort_date"], "2014-03-15")
        self.assertEqual(exits_by_pid["b2"]["exit_reason"], "Other stated reason")
        self.assertEqual(sum(1 for p in d_exit.participation if p["party_id"] == "b2" and p["event_type"] in ledger_spec.EXIT_EVENT_TYPES), 1)
        # Question referencing superseded e12 resolves cleanly to anchored row
        self.assertTrue(d_exit.questions[0]["rows_affected"].startswith("#"))
        # b5: same-day explicit withdrawal on deadline day stays explicit withdrew
        self.assertEqual(exits_by_pid["b5"]["event_type"], "withdrew")
        self.assertEqual(exits_by_pid["b5"]["inferred"], "")
        # b3: earlier March 25 Round 2 exclusion supersedes March 28 withdrawal -> target exclusion, preserving reason
        self.assertEqual(exits_by_pid["b3"]["event_type"], "dropped_by_target")
        self.assertEqual(exits_by_pid["b3"]["exit_actor"], "target")
        self.assertEqual(exits_by_pid["b3"]["sort_date"], "2014-03-25")
        self.assertEqual(exits_by_pid["b3"]["exit_reason"], "Lower offer than rivals")
        # b4: silence after unsolicited bid does NOT reverse March 25 dropped_by_target
        self.assertEqual(exits_by_pid["b4"]["event_type"], "dropped_by_target")
        self.assertEqual(exits_by_pid["b4"]["sort_date"], "2014-03-25")

        # 3. Partial-group CVR does NOT mark CVR/earnout='Y' or inflate group price floor, AND fresh $40->$42->$40 keeps returns_to_older_price=0
        doc_cvr_ret = _base_ledger(
            slug="partial-cvr-and-price-return",
            acquirer_id="b1",
            signed_date="2014-06-01",
            parties=[
                {"id": "c1", "name": "3 financial bidders", "role": "cohort", "bidder_type": "financial"},
                {"id": "b1", "name": "Bidder 1", "role": "bidder", "bidder_type": "financial"},
            ],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "not_final",
                "how_opened_note": "Round 1.",
                "how_ended_note": "Signed.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2014-04-01", round_id="r1"),
                _ev("e2", "nda_signed", "c1", "2014-04-02", round_id="r1", count={"kind": "exact", "n": 3}),
                _ev(
                    "e3",
                    "bid",
                    "c1",
                    "2014-04-10",
                    round_id="r1",
                    count={"kind": "exact", "n": 3},
                    upfront={"kind": "range", "lo": 10.0, "hi": 12.0},
                    cvr={"max_value": 2.0, "terms": "one bidder included $2.00 CVR", "cohort_partial": True},
                    stock={"kind": "exact", "pct": 0},
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev("e4", "bid", "b1", "2014-04-15", round_id="r1", from_cohort_id="c1", upfront={"kind": "point", "val": 40.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e5", "bid", "b1", "2014-04-20", round_id="r1", upfront={"kind": "point", "val": 42.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e6", "bid", "b1", "2014-04-25", round_id="r1", upfront={"kind": "point", "val": 40.0}, stock={"kind": "exact", "pct": 0}, conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"}),
                _ev("e7", "merger_agreement_signed", "b1", "2014-06-01", round_id="r1"),
            ],
        )
        d_cr = ledger_derive.derive_deal(doc_cvr_ret, slug="partial-cvr-and-price-return")
        bids_cr = {b["event_id"]: b for b in d_cr.bids}
        self.assertEqual(bids_cr["e3"]["cvr_earnout"], "")
        self.assertIsNone(bids_cr["e3"]["cvr_value"])
        self.assertEqual(bids_cr["e3"]["cvr_cohort_partial"], 1)
        self.assertIsNone(bids_cr["e3"]["package_low"])
        self.assertIsNone(bids_cr["e3"]["package_high"])
        self.assertTrue(str(bids_cr["e3"]["package_basis"]).startswith("unresolved:"))
        # Fresh $40 -> $42 -> $40 retains e6 as fresh revision with returns_to_older_price == 0 (matching derive_analysis.py)
        self.assertEqual(bids_cr["e6"]["price_obs_terms__T1"], 1)
        self.assertEqual(bids_cr["e6"]["returns_to_older_price"], 0)

        # 4. Harmonized review items + insufficient_evidence on 0-example CVRs & missing telemetry + manifest filing sha256
        with tempfile.TemporaryDirectory(prefix="sec-step1-reg-") as tmp:
            root = Path(tmp)
            stec_doc = _make_stec_roundtrip_ledger()
            derived_stec = ledger_derive.derive_deal(stec_doc, slug="stec")
            xlsx_a = ledger_project.project_xlsx(derived_stec, root / "arm_a.xlsx")
            cell_dir = root / "runs" / "stec-arm_c-r1"
            ext_dir = cell_dir / "extraction"
            ext_dir.mkdir(parents=True)
            json_c = _write_json_lf(ext_dir / "stec.json", stec_doc)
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

            # build_store auto-carries filing_path and filing_sha256 from sibling receipt.json
            store_dir = root / "store"
            manifest = ledger_store.build_store([json_c], store_dir)
            self.assertEqual(manifest["inputs"][0]["filing_sha256"], expected_sha)
            self.assertTrue(manifest["inputs"][0]["filing_path"].endswith(STEC_FILING.name))

            # Direct compare_sources without telemetry -> harmonized review counts + insufficient_evidence for CVR & operational
            cmp_out = root / "cmp_out"
            rep = ledger_compare.compare_sources(xlsx_a, json_c, cmp_out, deal="stec", blind_adjudication=False)
            ovr = rep["cohorts"]["overall"]
            self.assertTrue(ovr["operational"]["review_metric_harmonized"])
            self.assertEqual(
                ovr["operational"]["reference_mean_high_priority_review_items"],
                ovr["operational"]["candidate_mean_high_priority_review_items"],
            )
            self.assertEqual(ovr["consideration"]["cvr_detection"]["status"], "insufficient_evidence")
            self.assertIsNone(ovr["consideration"]["cvr_detection"]["recall"])
            self.assertEqual(
                rep["gates"]["tier2_by_cohort"]["overall"]["domains"]["operational"]["verdict"],
                "INSUFFICIENT_EVIDENCE",
            )
            self.assertEqual(rep["gates"]["recommendation"], "INSUFFICIENT_EVIDENCE")

    def test_step2_brief_guardrails_and_layer3_financing_persistence_switch(self) -> None:
        # 1. Arm C brief restores v1.4 timing/round/finality guardrails + Policy 1A/2A (and stays em-dash-free)
        brief_c = (REPO_ROOT / "_dev" / "exp" / "brief_arm_c.md").read_text(encoding="utf-8")
        self.assertNotIn("\u2014", brief_c)
        self.assertIn(">=90", brief_c)
        self.assertIn(">=30", brief_c)
        self.assertIn("price negotiation", brief_c.lower())
        self.assertIn("private-equity fund equity commitment without explicit cash wording", brief_c.lower())
        self.assertIn("financing-persistence robustness", brief_c.lower())

        # 2. Layer 3 financing_persistence switch carries Contingent across silent revisions,
        #    clears on Committed/Not needed, and resets cleanly across exit + re_entered!
        doc = _base_ledger(
            slug="fin-persist-switch",
            acquirer_id="b1",
            signed_date="2015-04-07",
            parties=[{"id": "b1", "name": "New Mountain Capital", "role": "bidder", "bidder_type": "financial"}],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "single_bidder_launch",
                "finality": "not_final",
                "how_opened_note": "Single-bidder negotiation.",
                "how_ended_note": "Signed.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2015-02-19", round_id="r1"),
                # Bid 1: contingent financing ("highly confident" letter)
                _ev(
                    "e2", "bid", "b1", "2015-02-19", round_id="r1",
                    upfront={"kind": "point", "val": 19.25},
                    stock={"kind": "not_stated"},
                    conditions={"due_diligence": "not_begun", "financing": "contingent", "regulatory": "not_stated", "exclusivity": "requested"},
                ),
                # Bid 2: silent on financing, markup + exclusivity required -> baseline Light/Formal, persistent Heavy/Informal
                _ev(
                    "e3", "bid", "b1", "2015-02-26", round_id="r1",
                    upfront={"kind": "point", "val": 20.05},
                    stock={"kind": "not_stated"},
                    has_agreement_markup=True,
                    conditions={"due_diligence": "not_begun", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "required"},
                ),
                # Bid 3: financing becomes committed -> clears persistence!
                _ev(
                    "e4", "bid", "b1", "2015-03-15", round_id="r1",
                    upfront={"kind": "point", "val": 20.05},
                    stock={"kind": "exact", "pct": 0},
                    conditions={"due_diligence": "complete", "financing": "committed", "regulatory": "no_concern", "exclusivity": "not_stated"},
                ),
                # Bid 4: contingent again, followed by exit + re_entered + silent Bid 5 -> reset clears persistence!
                _ev(
                    "e5", "bid", "b1", "2015-03-20", round_id="r1",
                    upfront={"kind": "point", "val": 20.10},
                    stock={"kind": "exact", "pct": 0},
                    conditions={"due_diligence": "complete", "financing": "contingent", "regulatory": "no_concern", "exclusivity": "not_stated"},
                ),
                _ev("e6", "withdrew", "b1", "2015-03-22", round_id="r1", exit_reason="other_stated"),
                _ev("e7", "re_entered", "b1", "2015-03-28", round_id="r1"),
                _ev(
                    "e8", "bid", "b1", "2015-03-29", round_id="r1",
                    upfront={"kind": "point", "val": 20.25},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={"due_diligence": "complete", "financing": "not_stated", "regulatory": "no_concern", "exclusivity": "not_stated"},
                ),
                _ev("e9", "merger_agreement_signed", "b1", "2015-04-07", round_id="r1"),
            ],
        )
        derived = ledger_derive.derive_deal(doc, slug="fin-persist-switch")
        by_eid = {b["event_id"]: b for b in derived.bids}
        # e2: both Heavy
        self.assertEqual(by_eid["e2"]["conditions"], "Heavy")
        self.assertEqual(by_eid["e2"]["conditions_fin_persist"], "Heavy")
        # e3: baseline strictly per-communication (Light / Formal); persistence switch carries Contingent (Heavy / Informal)
        self.assertEqual(by_eid["e3"]["financing"], "Not stated")
        self.assertEqual(by_eid["e3"]["conditions"], "Light")
        self.assertEqual(by_eid["e3"]["T1"], "Formal")
        self.assertEqual(by_eid["e3"]["financing_persistent"], "Contingent")
        self.assertEqual(by_eid["e3"]["conditions_fin_persist"], "Heavy")
        self.assertEqual(by_eid["e3"]["T1_fin_persist"], "Informal")
        # e4: Committed clears persistence
        self.assertEqual(by_eid["e4"]["financing_persistent"], "Committed")
        self.assertEqual(by_eid["e4"]["conditions_fin_persist"], "None")
        self.assertEqual(by_eid["e4"]["T1_fin_persist"], "Formal")
        # e8: post-reentry spell reset clears prior e5 Contingent
        self.assertEqual(by_eid["e8"]["financing_persistent"], "Not stated")
        self.assertEqual(by_eid["e8"]["conditions_fin_persist"], "None")
        self.assertEqual(by_eid["e8"]["T1_fin_persist"], "Formal")

    def test_step2b_guardrails_cash_persistence_projection_and_term_revision(self) -> None:
        # 1. Strictly zero em dashes across ALL instruction and brief files; Step 2b guardrails in Arm C
        for rel in (
            Path("SEC_Deal_Ledger_Extraction_Instruction.md"),
            Path("_dev") / "exp" / "brief_arm_b.md",
            Path("_dev") / "exp" / "brief_arm_c.md",
        ):
            txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", txt, f"Forbidden em dash found in {rel}")
        brief_c = (REPO_ROOT / "_dev" / "exp" / "brief_arm_c.md").read_text(encoding="utf-8")
        self.assertNotIn("\u2013", brief_c)
        self.assertIn("with no final round yet", brief_c.lower())
        self.assertIn("exclusivity_changed", brief_c)
        self.assertIn("cash-carryover robustness", brief_c.lower())

        # 2. Policy 1B (all_cash_persistent) in derive.py + store.py (SQLite + both SQL views + manifest switches)
        doc_cash = _base_ledger(
            slug="cash-persist-switch",
            acquirer_id="b1",
            signed_date="2016-07-13",
            parties=[{"id": "b1", "name": "Sponsor One", "role": "bidder", "bidder_type": "financial"}],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "single_bidder_launch",
                "finality": "announced_final",
                "how_opened_note": "Single-bidder launch.",
                "how_ended_note": "Signed.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2016-07-01", round_id="r1"),
                _ev(
                    "e2", "bid", "b1", "2016-07-08", round_id="r1",
                    upfront={"kind": "point", "val": 19.00},
                    stock={"kind": "exact", "pct": 0},
                    has_agreement_markup=True,
                    conditions={"due_diligence": "complete", "financing": "committed", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev(
                    "e3", "bid", "b1", "2016-07-09", round_id="r1",
                    upfront={"kind": "point", "val": 19.25},
                    stock={"kind": "not_stated"},
                    has_agreement_markup=True,
                    conditions={"due_diligence": "not_stated", "financing": "committed", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev("e4", "withdrew", "b1", "2016-07-10", round_id="r1", exit_reason="other_stated"),
                _ev("e5", "re_entered", "b1", "2016-07-11", round_id="r1"),
                _ev(
                    "e6", "bid", "b1", "2016-07-12", round_id="r1",
                    upfront={"kind": "point", "val": 19.50},
                    stock={"kind": "not_stated"},
                    has_agreement_markup=True,
                    conditions={"due_diligence": "complete", "financing": "committed", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev("e7", "merger_agreement_signed", "b1", "2016-07-13", round_id="r1"),
            ],
        )
        d_cash = ledger_derive.derive_deal(doc_cash, slug="cash-persist-switch")
        by_eid = {b["event_id"]: b for b in d_cash.bids}
        self.assertEqual((by_eid["e2"]["all_cash"], by_eid["e2"]["all_cash_persistent"]), (1, 1))
        self.assertEqual((by_eid["e3"]["all_cash"], by_eid["e3"]["all_cash_persistent"]), (None, 1))
        self.assertEqual((by_eid["e6"]["all_cash"], by_eid["e6"]["all_cash_persistent"]), (None, None))
        with tempfile.TemporaryDirectory(prefix="sec-step2b-cash-") as tmp:
            root = Path(tmp)
            jp = _write_json_lf(root / "cash.json", doc_cash)
            manifest = ledger_store.build_store([jp], root / "store")
            self.assertIn("all_cash_persistence", {s["id"] for s in manifest["switches"]})
            con = sqlite3.connect(root / "store" / "deals.sqlite")
            try:
                for view in ("v_estimation_bids_t1", "v_estimation_bids_t1_t2"):
                    rows = con.execute(
                        f"SELECT event_id, all_cash, all_cash_persistent FROM {view} ORDER BY event_id"
                    ).fetchall()
                    self.assertEqual(rows, [("e2", 1, 1), ("e3", None, 1), ("e6", None, None)])
            finally:
                con.close()

        # 3. Partial cohort-exit Who projection avoids phantom participation_reconciliation review flags
        doc_coh = _base_ledger(
            slug="cohort-partial-exit",
            acquirer_id="b1",
            signed_date="2015-04-07",
            parties=[
                {"id": "b1", "name": "Winner PE", "role": "bidder", "bidder_type": "financial"},
                {"id": "c2", "name": "24 other NDA signers", "role": "cohort", "bidder_type": "mixed"},
            ],
            rounds=[{
                "id": "r1",
                "process_id": "p1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "not_final",
                "how_opened_note": "Broad outreach.",
                "how_ended_note": "Terminated.",
            }],
            events=[
                _ev("e1", "round_opened", "target", "2014-03-01", round_id="r1"),
                _ev("e2", "nda_signed", "c2", "2014-03-10", round_id="r1", count={"kind": "exact", "n": 24}),
                _ev(
                    "e3", "bid", "c2", "2014-04-14", round_id="r1",
                    count={"kind": "exact", "n": 5},
                    upfront={"kind": "range", "low": 20.0, "high": 22.0},
                    stock={"kind": "not_stated"},
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                ),
                _ev(
                    "e4", "did_not_submit", "c2", "2014-04-14", round_id="r1",
                    count={"kind": "exact", "n": 19},
                    exit_reason="not_stated",
                    inferred=True,
                ),
                _ev(
                    "e5", "withdrew", "c2", "2014-06-15", round_id="r1",
                    count={"kind": "exact", "n": 5},
                    exit_reason="price_too_low",
                ),
                _ev("e6", "process_terminated", "target", "2014-06-26", round_id="r1"),
            ],
        )
        d_coh = ledger_derive.derive_deal(doc_coh, slug="cohort-partial-exit")
        self.assertEqual(d_coh.audit_flags, [])
        wb_coh = ledger_project.build_workbook_dict(d_coh)
        import review_list as review_list_mod

        reconcil_flags = [
            it for it in review_list_mod.build_review_list(wb_coh, high_only=True)
            if it.get("category") == "participation_reconciliation"
        ]
        self.assertEqual(reconcil_flags, [])

        # 4. Decision 4: non-price term concession (unpriced condition_only Bid vs. inherited-price Bid reaffirmed)
        def _term_rev_doc(use_reaffirmed: bool) -> dict[str, Any]:
            if use_reaffirmed:
                rev_ev = _ev(
                    "e4", "bid_reaffirmed", "b1", "2015-04-07", round_id="r1",
                    same_offer_as="e2",
                    in_definitive_negotiation=True,
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                )
            else:
                rev_ev = _ev(
                    "e4", "bid", "b1", "2015-04-06", round_id="r1",
                    unpriced_basis="condition_only",
                    in_definitive_negotiation=True,
                    conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                )
            return _base_ledger(
                slug="term-rev-align",
                acquirer_id="b1",
                signed_date="2015-04-07",
                parties=[{"id": "b1", "name": "Buyer One", "role": "bidder", "bidder_type": "financial"}],
                rounds=[{
                    "id": "r1",
                    "process_id": "p1",
                    "round_num": 1,
                    "opening_trigger": "definitive_negotiation",
                    "finality": "inferred_final",
                    "how_opened_note": "Exclusivity granted.",
                    "how_ended_note": "Signed.",
                }],
                events=[
                    _ev("e1", "round_opened", "target", "2015-02-27", round_id="r1"),
                    _ev(
                        "e2", "bid", "b1", "2015-02-27", round_id="r1",
                        upfront={"kind": "point", "val": 20.05},
                        stock={"kind": "not_stated"},
                        in_definitive_negotiation=True,
                        conditions={"due_diligence": "not_stated", "financing": "not_stated", "regulatory": "not_stated", "exclusivity": "not_stated"},
                    ),
                    rev_ev,
                    _ev("e5", "merger_agreement_signed", "b1", "2015-04-07", round_id="r1"),
                ],
            )

        with tempfile.TemporaryDirectory(prefix="sec-step2b-d4-") as tmp:
            root = Path(tmp)
            j_left = _write_json_lf(root / "left.json", _term_rev_doc(use_reaffirmed=False))
            j_right = _write_json_lf(root / "right.json", _term_rev_doc(use_reaffirmed=True))
            rep = ledger_compare.compare_sources(j_left, j_right, root / "cmp", deal="term-rev-align", blind_adjudication=False)
            self.assertEqual(rep["discrepancies_count"], 0)
            ovr = rep["cohorts"]["overall"]
            self.assertEqual(ovr["distinct_upfront_bids"]["matched"], 1)
            self.assertEqual(ovr["all_whole_company_bids"]["matched"], 2)


if __name__ == "__main__":
    unittest.main()
