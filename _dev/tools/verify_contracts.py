#!/usr/bin/env python3
"""Lean offline contract tests for security, isolation, real filings, and V1 workbook tools.

Zero mocks, zero network calls, zero paid model runs. Uses only real repository
inputs (raw_filing/, ref/seed.csv) and temporary directories.

Run with either:
    pytest -q _dev/tools/verify_contracts.py
    python3 -m unittest _dev/tools/verify_contracts.py
"""
from __future__ import annotations

import csv
import datetime as dt
import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_lean  # noqa: E402
import derive_analysis  # noqa: E402
import diff_workbooks  # noqa: E402
import fetch_filing  # noqa: E402
import models  # noqa: E402
import repo_check  # noqa: E402
import review_list  # noqa: E402
import schema  # noqa: E402
from cockpit import data, export_repo, instructions, provenance, server  # noqa: E402
from cockpit.workspace import WorkspaceError  # noqa: E402
from sandbox import run_model  # noqa: E402

STEC_FILING = REPO_ROOT / "raw_filing/stec_2013-08-08_DEFM14A.htm"
SYNACOR_FILING = REPO_ROOT / "raw_filing/synacor_2021-03-03_SCTO-T.htm"

# Exact contiguous verbatim passages from raw_filing/stec_2013-08-08_DEFM14A.htm.
STEC_QUOTE_BOARD = (
    '"On November 29, 2012, our board of directors held a regularly scheduled in-person board meeting, '
    'at which the board of directors further discussed, among other matters, potential strategic alternatives" (p. 24)'
)
STEC_QUOTE_MEETING = (
    '"Also on March 13, 2013, three independent directors, Dr. Daly and Messrs. Ball and Colpitts, '
    'held a conference call with Mr. Saman, representatives from Gibson Dunn" (p. 26)'
)
STEC_QUOTE_BID = (
    '"receipt of the merger consideration of $6.85 per share in cash was more favorable to the company\'s '
    'shareholders than the potential value that might result from sTec\'s other strategic alternatives" (p. 35)'
)
STEC_QUOTE_SIGNED = (
    '"On June 23, 2013, sTec, WDC, and Merger Sub executed the merger agreement" (p. 35)'
)


def _make_temp_repo_copy(tmp: Path) -> Path:
    """Create a minimal isolated repo root pointing read-only at real filings & catalog."""
    root = tmp / "repo"
    (root / "_dev/cockpit").mkdir(parents=True)
    (root / "extraction").mkdir()
    (root / "ref").mkdir()
    shutil.copy2(REPO_ROOT / "_dev/cockpit/catalog.json", root / "_dev/cockpit/catalog.json")
    os.symlink(REPO_ROOT / "raw_filing", root / "raw_filing")
    os.symlink(REPO_ROOT / "ref/seed.csv", root / "ref/seed.csv")
    return root


def _build_stec_v1_workbook(path: Path) -> None:
    """Write a minimal valid Version 1 four-sheet workbook quoting real sTec filing text."""
    wb = openpyxl.Workbook()

    ws_ledger = wb.active
    ws_ledger.title = schema.LEDGER_SHEET
    ws_ledger.append(schema.LEDGER_COLUMNS)

    def ledger_row(overrides: dict[str, object]) -> list[object]:
        return [overrides.get(col) for col in schema.LEDGER_COLUMNS]

    d_board = dt.date(2012, 11, 29)
    d_open = dt.date(2013, 3, 13)
    d_sign = dt.date(2013, 6, 23)

    rows = [
        ledger_row({
            "#": 1, "When": "Nov 29, 2012", "Who": "sTec board", "Type": None,
            "Event": "Target sale decision", "Process": 1, "Round": 0,
            "Note": "Board reviews strategic alternatives at scheduled meeting.",
            "Quote and page": STEC_QUOTE_BOARD,
            "Sort date": d_board, "Date from": d_board, "Date to": d_board,
        }),
        ledger_row({
            "#": 2, "When": "Mar 13, 2013", "Who": "sTec", "Type": None,
            "Event": "Round opened", "Process": 1, "Round": 1,
            "Note": "Target initiates sale process discussions.",
            "Quote and page": STEC_QUOTE_MEETING,
            "Sort date": d_open, "Date from": d_open, "Date to": d_open,
        }),
        ledger_row({
            "#": 3, "When": "Jun 23, 2013", "Who": "WDC", "Type": "Strategic",
            "Event": "Bid", "Process": 1, "Round": 1,
            "Price low": 6.85, "Price high": 6.85, "Stock %": 0,
            "Formality": "Formal", "Conditions": "None",
            "Due diligence": "Complete", "Financing": "Not needed",
            "Regulatory": "No concern", "Exclusivity": "Not stated",
            "Count": 1,
            "Note": "Final all-cash offer at $6.85 per share.",
            "Quote and page": STEC_QUOTE_BID,
            "Sort date": d_sign, "Date from": d_sign, "Date to": d_sign,
        }),
        ledger_row({
            "#": 4, "When": "Jun 23, 2013", "Who": "WDC", "Type": "Strategic",
            "Event": "Merger agreement signed", "Process": 1, "Round": 1,
            "Count": 1,
            "Note": "Definitive merger agreement executed.",
            "Quote and page": STEC_QUOTE_SIGNED,
            "Sort date": d_sign, "Date from": d_sign, "Date to": d_sign,
        }),
    ]
    for r in rows:
        ws_ledger.append(r)

    date_cols = [schema.LEDGER_COLUMNS.index(c) + 1 for c in schema.DATE_COLUMNS]
    for r_idx in range(2, ws_ledger.max_row + 1):
        for c_idx in date_cols:
            ws_ledger.cell(r_idx, c_idx).number_format = "mm/dd/yyyy"

    ws_rounds = wb.create_sheet(schema.ROUNDS_SHEET)
    ws_rounds.append(schema.ROUND_COLUMNS)
    ws_rounds.append([
        1, 1, d_open, "Target outreach", "WDC",
        "none stated", schema.NO_DEADLINE, "Announced as final",
        "1 (WDC)", "Merger agreement signed with WDC at $6.85/share",
    ])
    ws_rounds.cell(2, schema.ROUND_COLUMNS.index("Opened") + 1).number_format = "mm/dd/yyyy"

    ws_questions = wb.create_sheet(schema.QUESTIONS_SHEET)
    ws_questions.append(schema.QUESTION_COLUMNS)

    ws_facts = wb.create_sheet(schema.FACTS_SHEET)
    ws_facts.append(schema.FACT_COLUMNS)
    fact_values = {
        "Target": "sTec, Inc.",
        "Acquirer": "Western Digital Corporation (WDC)",
        "Acquirer type": "Strategic",
        "Agreed price and consideration": "$6.85 per share in cash",
        "Merger agreement signed": "2013-06-23",
        "Merger announced": "2013-06-24",
        "Filing type and date": "DEFM14A, 2013-08-08",
        "Background pages": "pp. 23-35",
        "Initiation": "target-led",
        "Number of processes": 1,
        "Earlier approaches": "None reported",
        "Auction screen": "Not met (process 1): 1 party",
        "Whole-company bids": "Yes",
        "Currency and units of bid prices": "USD per share",
        "Target financial advisers": "BofA Merrill Lynch",
        "Target legal advisers": "Gibson, Dunn & Crutcher LLP",
        "Account": (
            "sTec's board reviewed strategic alternatives in November 2012. "
            "Independent directors and advisers coordinated sale discussions in 2013. "
            "Western Digital submitted a formal all-cash offer of $6.85 per share. "
            "The parties executed the definitive merger agreement on June 23, 2013."
        ),
    }
    for field in schema.FACT_FIELDS:
        ws_facts.append([field, fact_values[field]])

    for ws, cols in (
        (ws_ledger, schema.LEDGER_COLUMNS),
        (ws_rounds, schema.ROUND_COLUMNS),
        (ws_questions, schema.QUESTION_COLUMNS),
        (ws_facts, schema.FACT_COLUMNS),
    ):
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{ws.max_row}"
        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=len(cols)):
            for cell in row:
                if cell.value is not None:
                    cell.alignment = Alignment(wrap_text=True)

    wb.save(path)
    wb.close()


class CockpitSecurityContracts(unittest.TestCase):
    def _start_server(self, repo_root: Path):
        ck = data.Cockpit(repo_root)
        httpd = server.make_server(0, ck)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        return httpd, thread

    def _request(self, port: int, method: str, path: str, *, headers: dict[str, str] | None = None, body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, raw, dict(resp.getheaders())
        finally:
            conn.close()

    def test_require_access_blocks_loopback_and_forged_headers(self) -> None:
        prev = os.environ.get("COCKPIT_REQUIRE_ACCESS")
        os.environ["COCKPIT_REQUIRE_ACCESS"] = "1"
        try:
            with tempfile.TemporaryDirectory(prefix="sec-auth-") as tmp:
                repo = _make_temp_repo_copy(Path(tmp))
                httpd, _ = self._start_server(repo)
                try:
                    port = httpd.server_port
                    status, raw, _ = self._request(port, "GET", "/api/session")
                    self.assertEqual(status, 200)
                    session = json.loads(raw)
                    self.assertEqual(session, {"user": "unknown", "can_edit": False, "csrf_token": None})

                    status, _, _ = self._request(port, "GET", "/api/deals")
                    self.assertEqual(status, 401)

                    forged = {"Cf-Access-Authenticated-User-Email": "junyu.li.24@ucl.ac.uk"}
                    status, raw, _ = self._request(port, "GET", "/api/session", headers=forged)
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw)["user"], "unknown")

                    status, _, _ = self._request(port, "GET", "/api/deals", headers=forged)
                    self.assertEqual(status, 401)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
        finally:
            if prev is None:
                os.environ.pop("COCKPIT_REQUIRE_ACCESS", None)
            else:
                os.environ["COCKPIT_REQUIRE_ACCESS"] = prev

    def test_local_readonly_get_post_gates_and_asset_traversal(self) -> None:
        prev = os.environ.pop("COCKPIT_REQUIRE_ACCESS", None)
        try:
            with tempfile.TemporaryDirectory(prefix="sec-local-") as tmp:
                repo = _make_temp_repo_copy(Path(tmp))
                httpd, _ = self._start_server(repo)
                try:
                    port = httpd.server_port
                    origin = f"http://127.0.0.1:{port}"

                    status, raw, _ = self._request(port, "GET", "/api/session")
                    self.assertEqual(status, 200)
                    session = json.loads(raw)
                    self.assertEqual(session["user"], "local")
                    self.assertTrue(session["can_edit"])
                    csrf = session["csrf_token"]
                    self.assertTrue(csrf)

                    # Read-only GET must list deals without creating workspace.sqlite3.
                    status, raw, _ = self._request(port, "GET", "/api/deals")
                    self.assertEqual(status, 200)
                    deals = json.loads(raw)
                    self.assertEqual(len(deals), 8)
                    self.assertFalse((repo / "_dev/cockpit/state/workspace.sqlite3").exists())

                    payload = b'{"action":"lookup","url":"https://example.com"}'
                    # Missing Origin -> 403
                    status, _, _ = self._request(
                        port, "POST", "/api/deals",
                        headers={"Content-Type": "application/json", "X-Cockpit-CSRF": csrf},
                        body=payload,
                    )
                    self.assertEqual(status, 403)
                    # Bad Origin -> 403
                    status, _, _ = self._request(
                        port, "POST", "/api/deals",
                        headers={"Origin": "https://evil.example", "Content-Type": "application/json", "X-Cockpit-CSRF": csrf},
                        body=payload,
                    )
                    self.assertEqual(status, 403)
                    # Bad CSRF -> 403
                    status, _, _ = self._request(
                        port, "POST", "/api/deals",
                        headers={"Origin": origin, "Content-Type": "application/json", "X-Cockpit-CSRF": "wrong"},
                        body=payload,
                    )
                    self.assertEqual(status, 403)
                    # Wrong Content-Type -> 415
                    status, _, _ = self._request(
                        port, "POST", "/api/deals",
                        headers={"Origin": origin, "Content-Type": "text/plain", "X-Cockpit-CSRF": csrf},
                        body=payload,
                    )
                    self.assertEqual(status, 415)
                    # Payload exceeding MAX_JSON (>1MB) -> 413
                    oversized = b'{"x":"' + (b"a" * server.MAX_JSON) + b'"}'
                    status, _, _ = self._request(
                        port, "POST", "/api/deals",
                        headers={"Origin": origin, "Content-Type": "application/json", "X-Cockpit-CSRF": csrf},
                        body=oversized,
                    )
                    self.assertEqual(status, 413)
                    # Disallowed HTTP method -> 405
                    status, _, _ = self._request(port, "PUT", "/api/deals")
                    self.assertEqual(status, 405)

                    # Path traversal under /assets/ -> 404
                    for bad_path in ("/assets/../../AGENTS.md", "/assets/%2e%2e/%2e%2e/AGENTS.md"):
                        status, _, _ = self._request(port, "GET", bad_path)
                        self.assertEqual(status, 404)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
        finally:
            if prev is not None:
                os.environ["COCKPIT_REQUIRE_ACCESS"] = prev


class IsolationAndWriteGuardContracts(unittest.TestCase):
    def test_workspace_path_blocks_traversal_and_ref(self) -> None:
        ck = data.Cockpit(REPO_ROOT)
        ws = ck.workspace
        self.assertEqual(ws._path("raw_filing/MANIFEST.csv"), (REPO_ROOT / "raw_filing/MANIFEST.csv").resolve())
        for bad in ("/etc/passwd", "../AGENTS.md", "ref/seed.csv", "ref/deal_details_Alex_2026.xlsx"):
            with self.assertRaises(WorkspaceError):
                ws._path(bad)

    def test_run_model_isolation_and_filing_root_guards(self) -> None:
        self.assertTrue(run_model.allowed_filing_dir(REPO_ROOT / "raw_filing"))
        self.assertTrue(run_model.allowed_filing_file(STEC_FILING))
        self.assertFalse(run_model.allowed_filing_dir(REPO_ROOT / "ref"))
        self.assertFalse(run_model.allowed_filing_file(REPO_ROOT / "ref/seed.csv"))
        self.assertFalse(run_model.allowed_filing_dir(Path("/etc")))

        self.assertNotIn("auth.openai.com", run_model.NETWORK_HOSTS["sol"])
        self.assertEqual(run_model.CLAUDE_ENV.get("CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"), "1")
        for feat in ("multi_agent", "browser_use", "apps"):
            self.assertIn(feat, run_model.CODEX_DISABLED_FEATURES)
        for spec in models.ENGINES.values():
            self.assertNotIn("ultra", spec["efforts"])

        with tempfile.TemporaryDirectory(prefix="sec-bwrap-") as tmp:
            t = Path(tmp)
            run_dir = t / "run"
            prep_args = run_model.parser().parse_args([
                "prepare", "--provider", "opus", "--run-dir", str(run_dir),
                "--deal", "stec", "--filing", STEC_FILING.name,
            ])
            run_model.prepare(prep_args)
            state = t / "state"
            scratch = t / "scratch"
            state.mkdir()
            scratch.mkdir()
            cmd = run_model.bwrap_base(run_dir, "opus", state, scratch)
            self.assertIn("--unshare-all", cmd)
            self.assertIn("--clearenv", cmd)
            self.assertIn("--die-with-parent", cmd)
            self.assertNotIn(str(REPO_ROOT / "ref"), " ".join(cmd))

    def test_agy_hook_allowlist_and_fail_closed(self) -> None:
        hook = REPO_ROOT / "_dev/tools/sandbox/agy_hook.py"

        def invoke(raw: str) -> dict:
            res = subprocess.run([sys.executable, str(hook)], input=raw, capture_output=True, text=True, check=True)
            return json.loads(res.stdout)

        for allowed in ("read_file", "run_command", "write_file"):
            out = invoke(json.dumps({"toolCall": {"name": allowed}}))
            self.assertEqual(out["decision"], "allow")

        for denied in ("search_web", "read_url_content", "invoke_subagent", "mcp_test_tool"):
            out = invoke(json.dumps({"toolCall": {"name": denied}}))
            self.assertEqual(out["decision"], "deny")

        for malformed in ("not json", "{}", "[]"):
            out = invoke(malformed)
            self.assertEqual(out["decision"], "deny")

    def test_derive_analysis_and_export_repo_write_guards(self) -> None:
        for forbidden in ("extraction", "raw_filing", "ref"):
            with self.assertRaises(derive_analysis.DeriveError):
                derive_analysis.check_outside_data(REPO_ROOT / forbidden / "out")
        with tempfile.TemporaryDirectory(prefix="sec-out-") as tmp:
            derive_analysis.check_outside_data(Path(tmp) / "out")

        # export_repo refuses --write without --out-root
        with self.assertRaises(SystemExit) as ctx:
            export_repo.main(["instruction", "v1", "--write"])
        self.assertNotEqual(ctx.exception.code, 0)

        # export_repo.check_targets blocks any path protected by catalog.json
        with tempfile.TemporaryDirectory(prefix="sec-exp-") as tmp:
            repo = _make_temp_repo_copy(Path(tmp))
            cat = json.loads((repo / "_dev/cockpit/catalog.json").read_text(encoding="utf-8"))
            cat["deals"]["stec"]["versions"] = [{"id": "orig", "path": "extraction/stec.xlsx"}]
            (repo / "_dev/cockpit/catalog.json").write_text(json.dumps(cat), encoding="utf-8")
            ck = data.Cockpit(repo)
            with self.assertRaises(export_repo.Refused):
                export_repo.check_targets(ck, [("extraction/stec.xlsx", b"x")], repo)

    def test_instructions_sha256_and_readonly_helpers(self) -> None:
        h1 = "a" * 64
        h2 = "b" * 64
        self.assertTrue(instructions.same_instruction_text(h1, h1.upper()))
        self.assertFalse(instructions.same_instruction_text(h1, h2))
        # Missing, blank, or non-SHA label/id values never fall back to name matching.
        for pair in ((None, h1), (h1, None), ("", h1), ("v1.3", "v1.3"), ("8cd20cbce6b0", "8cd20cbce6b0")):
            self.assertIsNone(instructions.same_instruction_text(*pair))

        with tempfile.TemporaryDirectory(prefix="sec-ro-") as tmp:
            repo = _make_temp_repo_copy(Path(tmp))
            shutil.copy2(
                REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md",
                repo / "SEC_Deal_Ledger_Extraction_Instruction.md",
            )
            state_dir = repo / "_dev/cockpit/state"
            ck = data.Cockpit(repo)

            # Fresh checkout: both read-only helpers return None and create zero files.
            self.assertIsNone(ck.workspace.readonly_connection())
            self.assertIsNone(instructions.default_readonly(state_dir))
            self.assertFalse(state_dir.exists())

            # After seeding instructions DB: readonly_connection enforces query_only and default_readonly succeeds.
            listed = ck.instructions.list()
            self.assertTrue(listed["default_id"])
            conn = ck.workspace.readonly_connection()
            self.assertIsNotNone(conn)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("CREATE TABLE should_fail (x INTEGER)")
            finally:
                conn.close()

            default = instructions.default_readonly(state_dir)
            self.assertIsNotNone(default)
            self.assertEqual(default["id"], listed["default_id"])
            self.assertEqual(default["status"], "published")
            self.assertTrue(default["is_default"])
            self.assertTrue(instructions.SHA_RE.fullmatch(default["sha256"]))

    def test_repo_check_catches_broken_markdown_link(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-md-") as tmp:
            fake_root = Path(tmp)
            (fake_root / "_dev/tools").mkdir(parents=True)
            (fake_root / "AGENTS.md").write_text("See [missing](DOES_NOT_EXIST.md).\n", encoding="utf-8")
            errs: list[str] = []
            repo_check._check_hygiene(fake_root, errs)
            self.assertTrue(any("docs.links:" in e and "DOES_NOT_EXIST.md" in e for e in errs))


class RealFilingAndSeedContracts(unittest.TestCase):
    def test_cockpit_resolves_and_parses_real_filings(self) -> None:
        ck = data.Cockpit(REPO_ROOT)
        deals = ck.list_deals()
        self.assertEqual(len(deals), 8)
        for deal in deals:
            _, filing_path, entry = ck.resolve(deal["slug"])
            self.assertTrue(filing_path.is_file())
            self.assertEqual(entry["deal"], deal["slug"])

        for path in (STEC_FILING, SYNACOR_FILING):
            parsed = ck.filing(path)
            self.assertGreater(len(parsed.blocks_raw), 100)
            self.assertIsNotNone(parsed.background_block)

    def test_fetch_filing_rules_on_real_seed_and_manifest(self) -> None:
        with (REPO_ROOT / "ref/seed.csv").open(newline="", encoding="utf-8") as handle:
            ok_rows = [r for r in csv.DictReader(handle) if r["status"] == "ok"]
        self.assertGreater(len(ok_rows), 300)
        for row in ok_rows[:10]:
            sub, doc = fetch_filing.submission_link(row["index_url"])
            self.assertIsNone(doc)
            self.assertTrue(sub.endswith(".txt"))
            self.assertEqual(fetch_filing.index_link(sub), row["index_url"])

        with self.assertRaises(fetch_filing.FetchError):
            fetch_filing.submission_link("https://example.com/not-edgar.htm")

        docs = [
            {"type": "SC TO-T", "filename": "cover.htm", "html": True},
            {"type": "EX-99.(A)(1)(A)", "filename": "offer.htm", "html": True},
        ]
        self.assertEqual(fetch_filing.default_document(docs, "SC TO-T"), "offer.htm")
        self.assertEqual(fetch_filing.default_document([{"type": "DEFM14A", "filename": "p.htm", "html": True}], "DEFM14A"), "p.htm")


class Version1WorkbookRoundTripContracts(unittest.TestCase):
    def test_v1_workbook_passes_checker_derive_review_and_diff(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-v1-") as tmp:
            t = Path(tmp)
            wb_path = t / "stec.xlsx"
            _build_stec_v1_workbook(wb_path)

            # 1. check_lean on 4-sheet workbook -> 0 errors
            report_4 = t / "check4.json"
            rc = check_lean.main(["--workbook", str(wb_path), "--filing", str(STEC_FILING), "--output", str(report_4)])
            self.assertEqual(rc, 0, msg=report_4.read_text(encoding="utf-8"))
            data_4 = json.loads(report_4.read_text(encoding="utf-8"))
            self.assertEqual(data_4["summary"]["errors"], 0)

            # 2. check_lean on 5-sheet workbook with trailing Source sheet -> 0 errors
            wb5_path = t / "stec-with-source.xlsx"
            wb5_bytes = provenance.add_sheet(
                wb_path.read_bytes(),
                [("Filing SHA-256", "abc123", False), ("Instruction", "v1.3", False)],
            )
            wb5_path.write_bytes(wb5_bytes)
            report_5 = t / "check5.json"
            rc5 = check_lean.main(["--workbook", str(wb5_path), "--filing", str(STEC_FILING), "--output", str(report_5)])
            self.assertEqual(rc5, 0, msg=report_5.read_text(encoding="utf-8"))

            # 3a. Corrupted column header fails with schema.columns
            bad_header = t / "stec-bad-header.xlsx"
            wb = openpyxl.load_workbook(wb_path)
            wb[schema.LEDGER_SHEET].cell(1, 2).value = "WrongCol"
            wb.save(bad_header)
            wb.close()
            report_hdr = t / "check-bad-header.json"
            self.assertEqual(
                check_lean.main(["--workbook", str(bad_header), "--filing", str(STEC_FILING), "--output", str(report_hdr)]),
                1,
            )
            hdr_codes = {i["code"] for i in json.loads(report_hdr.read_text(encoding="utf-8"))["issues"]}
            self.assertIn("schema.columns", hdr_codes)

            # 3b. Non-contiguous / fabricated quote fails with quote.not_contiguous_in_filing
            bad_quote = t / "stec-bad-quote.xlsx"
            wb = openpyxl.load_workbook(wb_path)
            wb[schema.LEDGER_SHEET].cell(2, schema.LEDGER_COLUMNS.index("Quote and page") + 1).value = (
                '"This sentence does not appear anywhere in the sTec proxy filing." (p. 24)'
            )
            wb.save(bad_quote)
            wb.close()
            report_q = t / "check-bad-quote.json"
            self.assertEqual(
                check_lean.main(["--workbook", str(bad_quote), "--filing", str(STEC_FILING), "--output", str(report_q)]),
                1,
            )
            q_codes = {i["code"] for i in json.loads(report_q.read_text(encoding="utf-8"))["issues"]}
            self.assertIn("quote.not_contiguous_in_filing", q_codes)

            # 4. derive_analysis produces all 7 files with T0-T3 columns and no forced switch default
            out_dir = t / "derived"
            self.assertEqual(derive_analysis.main([str(wb5_path), "--out", str(out_dir), "--deal", "stec"]), 0)
            expected_files = {
                "bids.csv", "other_scope.csv", "rounds.csv", "participation.csv",
                "deal.csv", "questions.csv", "manifest.json",
            }
            self.assertEqual({p.name for p in out_dir.iterdir()}, expected_files)
            with (out_dir / "bids.csv").open(newline="", encoding="utf-8") as handle:
                bids = list(csv.DictReader(handle))
            self.assertEqual(len(bids), 1)
            for reading in ("T0", "T1", "T1u", "T2", "T3"):
                self.assertIn(reading, bids[0])
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(manifest["switches"])
            for sw in manifest["switches"]:
                self.assertIsNone(sw.get("default"))

            # 5. review_list runs cleanly
            review_out = t / "review.json"
            self.assertEqual(review_list.main([str(wb_path), "--output", str(review_out)]), 0)
            review_payload = json.loads(review_out.read_text(encoding="utf-8"))
            self.assertEqual(review_payload["categories"], list(review_list.CATEGORIES))

            # 6. diff_workbooks detects zero diff against self and detects change on modified copy
            wb_mod = t / "stec-mod.xlsx"
            wb = openpyxl.load_workbook(wb_path)
            wb[schema.LEDGER_SHEET].cell(4, schema.LEDGER_COLUMNS.index("Price low") + 1).value = 7.00
            wb.save(wb_mod)
            wb.close()
            wb_a = openpyxl.load_workbook(wb_path)
            wb_b = openpyxl.load_workbook(wb_mod)
            try:
                self.assertEqual(diff_workbooks.compare_sheet(wb_a[schema.LEDGER_SHEET], wb_a[schema.LEDGER_SHEET]), [])
                self.assertTrue(diff_workbooks.compare_sheet(wb_a[schema.LEDGER_SHEET], wb_b[schema.LEDGER_SHEET]))
            finally:
                wb_a.close()
                wb_b.close()


if __name__ == "__main__":
    unittest.main()
