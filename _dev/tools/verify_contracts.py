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
                    # Payload exceeding MAX_JSON (>1MB) -> 413 (declare oversized Content-Length
                    # without flooding an unread 1MB body after early 413 close, avoiding Windows RST)
                    status, _, _ = self._request(
                        port, "POST", "/api/deals",
                        headers={
                            "Origin": origin,
                            "Content-Type": "application/json",
                            "X-Cockpit-CSRF": csrf,
                            "Content-Length": str(server.MAX_JSON + 1),
                        },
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

            # 4. derive_analysis produces all 7 files with T0-T3 + T1_T2, formal_upgrade, and settled switch defaults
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
            for reading in ("T0", "T1", "T1u", "T2", "T1_T2", "T3"):
                self.assertIn(reading, bids[0])
            self.assertIn("formal_upgrade", bids[0])
            self.assertIn("formal_upgrade_readings", bids[0])
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["readings"]["computed"], ["T0", "T1", "T1u", "T2", "T1_T2", "T3"])
            self.assertEqual(manifest["readings"]["default"], "T1")
            expected_defaults = {
                "count_ranges": "bounds",
                "unclear": "T1",
                "formality_reading": "T1",
                "deadline_outcomes": "de_facto_extended",
                "same_price_revisions": "terms_dedup",
                "same_offer_restatements": "upgrades_only",
                "inferred_exits": "dropout",
                "estimation_price": "upfront_plus_cvr_covariate",
            }
            switches_by_id = {sw["id"]: sw for sw in manifest["switches"]}
            self.assertEqual(set(switches_by_id), set(expected_defaults))
            for sw_id, expected_default in expected_defaults.items():
                self.assertEqual(switches_by_id[sw_id].get("default"), expected_default)
                self.assertIn(expected_default, switches_by_id[sw_id]["variants"])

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


class InstructionV14EconometricContracts(unittest.TestCase):
    """Real-input regression tests for Instruction v1.4 and locked-in econometric rules A-F."""

    @staticmethod
    def _row(num: int, day: dt.date, who: str, event: str, **extra: object) -> dict[str, object]:
        base: dict[str, object] = {
            "#": num,
            "When": day.strftime("%m/%d/%Y"),
            "Who": who,
            "Type": extra.pop("Type", None),
            "Event": event,
            "Process": extra.pop("Process", 1),
            "Round": extra.pop("Round", 1),
            "Quote and page": extra.pop("Quote and page", STEC_QUOTE_MEETING),
            "Sort date": day,
            "Date from": day,
            "Date to": day,
        }
        base.update(extra)
        return {col: base.get(col) for col in schema.LEDGER_COLUMNS}

    @staticmethod
    def _bid(
        num: int,
        day: dt.date,
        who: str,
        *,
        event: str = "Bid",
        rnd: object = 1,
        low: object = 20.0,
        high: object = 20.0,
        formality: str = "Formal",
        conditions: str = "None",
        dd: str = "Complete",
        fin: str = "Committed",
        reg: str = "No concern",
        antitrust: object = None,
        excl: str = "Not stated",
        cvr: object = None,
        cvr_val: object = None,
        note: str = "Offer.",
    ) -> dict[str, object]:
        return InstructionV14EconometricContracts._row(
            num,
            day,
            who,
            event,
            Type="Strategic",
            Round=rnd,
            **{
                "Price low": low,
                "Price high": high,
                "Stock %": 0,
                "CVR/earnout": cvr,
                "CVR/earnout value": cvr_val,
                "Formality": formality,
                "Conditions": conditions,
                "Due diligence": dd,
                "Financing": fin,
                "Regulatory": reg,
                "Antitrust": antitrust,
                "Exclusivity": excl,
                "Count": 1,
                "Note": note,
                "Quote and page": STEC_QUOTE_BID,
            },
        )

    @staticmethod
    def _write_workbook(
        path: Path,
        ledger_rows: list[dict[str, object]],
        rounds_rows: list[list[object]],
        questions_rows: list[list[object]] | None = None,
        fact_overrides: dict[str, object] | None = None,
        whole_company_field_name: str = "Whole-company bids",
    ) -> None:
        wb = openpyxl.Workbook()
        ws_ledger = wb.active
        ws_ledger.title = schema.LEDGER_SHEET
        ws_ledger.append(schema.LEDGER_COLUMNS)
        for rec in ledger_rows:
            ws_ledger.append([rec.get(c) for c in schema.LEDGER_COLUMNS])
        date_cols = [schema.LEDGER_COLUMNS.index(c) + 1 for c in schema.DATE_COLUMNS]
        for r_idx in range(2, ws_ledger.max_row + 1):
            for c_idx in date_cols:
                if ws_ledger.cell(r_idx, c_idx).value is not None:
                    ws_ledger.cell(r_idx, c_idx).number_format = "mm/dd/yyyy"

        ws_rounds = wb.create_sheet(schema.ROUNDS_SHEET)
        ws_rounds.append(schema.ROUND_COLUMNS)
        for r in rounds_rows:
            ws_rounds.append(r)
        for r_idx in range(2, ws_rounds.max_row + 1):
            ws_rounds.cell(r_idx, schema.ROUND_COLUMNS.index("Opened") + 1).number_format = "mm/dd/yyyy"

        ws_questions = wb.create_sheet(schema.QUESTIONS_SHEET)
        ws_questions.append(schema.QUESTION_COLUMNS)
        for q in (questions_rows or []):
            ws_questions.append(q)

        ws_facts = wb.create_sheet(schema.FACTS_SHEET)
        ws_facts.append(schema.FACT_COLUMNS)
        facts = {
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
            "Auction screen": "Met (process 1): 3 parties",
            "Whole-company bids": "Yes",
            "Currency and units of bid prices": "USD per share",
            "Target financial advisers": "BofA Merrill Lynch",
            "Target legal advisers": "Gibson, Dunn & Crutcher LLP",
            "Account": "Synthetic test ledger using real sTec quotes.",
        }
        if fact_overrides:
            facts.update(fact_overrides)
        for field in schema.FACT_FIELDS:
            label = whole_company_field_name if field == "Whole-company bids" else field
            ws_facts.append([label, facts[field]])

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

    def test_a_count_ranges_and_qualifiers(self) -> None:
        self.assertEqual(derive_analysis.count_bounds(None, "Count: 10-12 parties"), (10, 12, None, "range"))
        self.assertEqual(derive_analysis.count_bounds(None, "Count: between 10 and 12 parties"), (10, 12, None, "range"))
        self.assertEqual(
            derive_analysis.count_bounds(None, "Count: 10-12 signers less Parties A and B"),
            (8, 10, None, "residual of a stated range"),
        )
        self.assertEqual(
            derive_analysis.count_bounds(None, "Count: between 5 and 7 signers excluding Party A"),
            (4, 6, None, "residual of a stated range"),
        )
        self.assertEqual(derive_analysis.count_bounds(None, "Count: 12-10 parties"), (1, None, None, "unknown (invalid Count: range)"))
        self.assertEqual(derive_analysis.count_bounds(None, "Count: approximately 20 parties"), (1, None, 20, "approximately"))
        self.assertEqual(derive_analysis.count_bounds(None, "Count: nearly 20 parties"), (1, 19, 19, "nearly"))
        self.assertEqual(derive_analysis.count_bounds(None, "Count: nearly 1 parties"), (1, 1, 1, "nearly"))
        self.assertEqual(derive_analysis.count_bounds(None, "Count: fewer than 1 parties"), (1, 1, None, "fewer than"))
        self.assertIsNone(schema.COUNT_RANGE_RE.search("Count: 10 and 12 parties"))

    def test_b1_b2_c_d_f_econometric_rules(self) -> None:
        d1 = dt.date(2013, 3, 13)
        d2 = dt.date(2013, 4, 1)
        d3 = dt.date(2013, 4, 15)
        d4 = dt.date(2013, 5, 1)
        d5 = dt.date(2013, 5, 10)
        d6 = dt.date(2013, 5, 20)
        d7 = dt.date(2013, 6, 1)
        d8 = dt.date(2013, 6, 10)
        d9 = dt.date(2013, 6, 20)
        d10 = dt.date(2013, 6, 23)

        rows = [
            self._row(1, d1, "sTec", "Round opened", Round=1, Note="Target outreach."),
            # B.2 deadlines in Round 1: Passed without action -> extended, Unclear -> missing
            self._row(2, d2, "sTec", "Deadline", Round=1, Note="First due date passed without action."),
            self._row(3, d3, "sTec", "Deadline", Round=1, Note="Second due date with silence after."),
            # Party A (Penford/Providence style): Informal $19 -> Bid reaffirmed Formal $19 -> unchanged reiteration
            self._bid(4, d2, "Party A", low=19.0, high=19.0, formality="Informal", conditions="Light", dd="Incomplete", note="Initial informal bid."),
            self._bid(5, d3, "Party A", event="Bid reaffirmed", low=19.0, high=19.0, formality="Formal", conditions="None", dd="Complete", note="Same as #4; confirmation by documents."),
            self._bid(6, d4, "Party A", event="Bid reaffirmed", low=19.0, high=19.0, formality="Formal", conditions="None", dd="Complete", note="Same as #5; phone reiteration."),
            # Party B (Zep style): Formal Heavy $20 -> Formal None $20 (condition-clearing) -> within-stage legal tweak $20
            self._bid(7, d2, "Party B", low=20.0, high=20.0, formality="Formal", conditions="Heavy", fin="Contingent", note="H1: financing contingent."),
            self._bid(8, d3, "Party B", low=20.0, high=20.0, formality="Formal", conditions="None", fin="Committed", note="Financing committed."),
            self._bid(9, d4, "Party B", low=20.0, high=20.0, formality="Formal", conditions="None", fin="Committed", note="Termination fee tweak."),
            # Party C: Formal Unclear (T1 vs T1u), Formal Range (T1 vs T2/T1_T2), $24 cash -> $24 + unquantified CVR -> legal tweak -> $24 + quantified CVR
            self._bid(10, d2, "Party C", low=21.0, high=21.0, formality="Formal", conditions="Unclear", dd="Not stated", fin="Not stated", reg="Concern", note="Regulatory concern; conditions unclear."),
            self._bid(11, d3, "Party C", low=21.0, high=23.0, formality="Formal", conditions="None", note="Range offer."),
            self._bid(12, d4, "Party C", low=24.0, high=24.0, formality="Formal", conditions="None", note="Upfront cash offer."),
            self._bid(13, d4, "Party C", low=24.0, high=24.0, formality="Formal", conditions="None", cvr="Y", cvr_val=None, note="Added unquantified earnout."),
            self._bid(14, d5, "Party C", low=24.0, high=24.0, formality="Formal", conditions="None", cvr="Y", cvr_val=None, note="Legal tweak on unquantified earnout."),
            self._bid(15, d5, "Party C", low=24.0, high=24.0, formality="Formal", conditions="None", cvr="Y", cvr_val=2.5, note="Quantified CVR up to $2.50."),
            # Party D: Withdrawal + Re-entry resets price streak, then Informal -> Formal upgrade
            self._bid(16, d2, "Party D", low=25.0, high=25.0, formality="Formal", conditions="None", note="Pre-exit formal offer."),
            self._row(17, d3, "Party D", "Withdrew", Type="Strategic", Round=1, Count=1, **{"Exit reason": "Other stated reason"}, Note="Withdrew."),
            self._row(18, d4, "Party D", "Re-entered", Type="Strategic", Round=1, Count=1, Note="Returned."),
            self._bid(19, d5, "Party D", low=25.0, high=25.0, formality="Informal", conditions="Light", dd="Incomplete", note="Post-reentry informal offer."),
            self._bid(20, d6, "Party D", low=25.0, high=25.0, formality="Formal", conditions="None", note="Post-reentry formal upgrade."),
            # Party E + Party F: pre-merge Informal -> Bidding group changed -> Bid reaffirmed Formal
            self._bid(21, d2, "Party E", low=22.0, high=22.0, formality="Informal", conditions="Light", dd="Incomplete", note="Solo informal bid."),
            self._row(22, d2, "Party F", "NDA signed", Type="Financial", Round=1, Count=1, Note="Signed NDA."),
            self._row(23, d3, "Party E / Party F", "Bidding group changed", Type="Mixed", Round=1, Count=1, Note="2 independent units become 1 joint bidder."),
            self._bid(24, d4, "Party E / Party F", event="Bid reaffirmed", low=22.0, high=22.0, formality="Formal", conditions="None", note="Same as #21; joint formal confirmation."),
            # Exits testing C (bidder-only guardrail vs target_exclusion)
            self._row(25, d7, "Party A", "Did not submit", Type="Strategic", Round=1, Count=1, Inferred="Y", **{"Exit reason": "Not stated"}, Note="Missed due date."),
            self._row(26, d8, "Party B", "Dropped by target", Type="Strategic", Round=1, Count=1, Inferred="Y", **{"Exit reason": "Lower offer than rivals"}, Note="Not invited to next stage."),
            self._row(27, d9, "Party E / Party F", "Dropped by target", Type="Mixed", Round=1, Count=1, **{"Exit reason": "Terms or process"}, Note="Excluded by target."),
            self._row(28, d10, "Party D", "Not selected at signing", Type="Strategic", Round=1, Count=1, Inferred="Y", **{"Exit reason": "Not stated"}, Note="Not selected."),
            self._row(29, d10, "Party C", "Merger agreement signed", Type="Strategic", Round=1, Count=1, Note="Signed at $24 + $2.50 CVR.", **{"Quote and page": STEC_QUOTE_SIGNED}),
        ]
        rounds_rows = [[
            1, 1, d1, "Target outreach", "6 bidders",
            "04/01/2013; 04/15/2013", "Passed without action; Unclear", "Not final",
            "6 bidders", "Merger agreement signed",
        ]]
        derived = derive_analysis.derive(
            {"ledger": rows, "rounds": [dict(zip(schema.ROUND_COLUMNS, rounds_rows[0]))], "questions": [], "facts": {
                "Target": "sTec, Inc.", "Acquirer": "Party C", "Acquirer type": "Strategic",
                "Initiation": "target-led", "Number of processes": 1,
                "Auction screen": "Met (process 1): 6 parties", "Whole-company bids": "Yes",
            }},
            "stec",
        )
        bids = {b["row"]: b for b in derived["bids"]}
        parts = {p["row"]: p for p in derived["participation"]}

        # (B.2) Deadlines: Passed without action -> extended, Unclear -> missing
        self.assertEqual(derived["rounds"][0]["deadline_classes"], "extended; missing")
        self.assertEqual([d["class"] for d in derived["deadline_outcomes"]], ["extended", "missing"])

        # (B.1) Formality readings: T1, T1u, T2, T1_T2
        self.assertEqual((bids[7]["T0"], bids[7]["T1"], bids[7]["T2"], bids[7]["T1_T2"]), ("Formal", "Informal", "Formal", "Informal"))
        self.assertEqual((bids[10]["T0"], bids[10]["T1"], bids[10]["T1u"], bids[10]["T1_T2"]), ("Formal", "Formal", "Informal", "Formal"))
        self.assertEqual((bids[11]["T0"], bids[11]["T1"], bids[11]["T2"], bids[11]["T1_T2"]), ("Formal", "Formal", "Informal", "Informal"))
        self.assertEqual((bids[8]["T0"], bids[8]["T1"], bids[8]["T1u"], bids[8]["T1_T2"]), ("Formal", "Formal", "Formal", "Formal"))

        # (C) Bidder-only dropout/censoring guardrail; target exclusions are target_exclusion & still reduce live count
        self.assertEqual((parts[17]["exit_actor"], parts[17]["exit__inferred_as_dropout"], parts[17]["exit__inferred_as_censoring"]), ("bidder", "dropout", "dropout"))
        self.assertEqual((parts[25]["exit_actor"], parts[25]["exit__inferred_as_dropout"], parts[25]["exit__inferred_as_censoring"]), ("bidder", "dropout", "censored"))
        self.assertEqual((parts[26]["exit_actor"], parts[26]["exit__inferred_as_dropout"], parts[26]["exit__inferred_as_censoring"]), ("target", "target_exclusion", "target_exclusion"))
        self.assertEqual((parts[27]["exit_actor"], parts[27]["exit__inferred_as_dropout"], parts[27]["exit__inferred_as_censoring"]), ("target", "target_exclusion", "target_exclusion"))
        self.assertEqual((parts[28]["exit_actor"], parts[28]["exit__inferred_as_dropout"], parts[28]["exit__inferred_as_censoring"]), ("target", "target_exclusion", "target_exclusion"))
        self.assertEqual((parts[29]["live_lo"], parts[29]["live_hi"], parts[29]["live_point"]), (0, 0, 0))

        # (D + F) Option 3 estimation price: adding an unquantified CVR at the same upfront price is a new observation,
        # while a subsequent legal tweak on the same unquantified CVR is deduplicated; quantified CVR computes package.
        self.assertEqual((bids[13]["price_low"], bids[13]["price_high"], bids[13]["cvr_earnout"], bids[13]["cvr_value"]), (24.0, 24.0, "Y", None))
        self.assertIsNone(bids[13]["package_low"])
        self.assertEqual((bids[13]["same_price_revision"], bids[13]["price_obs__same_price_as_new"], bids[13]["price_obs__same_price_as_terms"]), ("", 1, 1))
        self.assertEqual((bids[14]["same_price_revision"], bids[14]["price_obs__same_price_as_new"], bids[14]["price_obs__same_price_as_terms"]), ("Y", 1, 0))
        self.assertEqual((bids[15]["price_low"], bids[15]["cvr_value"], bids[15]["package_low"], bids[15]["package_high"], bids[15]["same_price_revision"], bids[15]["price_obs__same_price_as_terms"]), (24.0, 2.5, 26.5, 26.5, "", 1))

        # (F) Deduplication guard: T1 formal upgrades kept, pure reiterations & within-stage legal tweaks dropped
        self.assertEqual((bids[5]["formal_upgrade"], bids[5]["formal_upgrade_readings"], bids[5]["price_obs__same_price_as_new"], bids[5]["price_obs__same_price_as_terms"]), (1, "T0;T1;T1u;T1_T2", 1, 1))
        self.assertEqual((bids[6]["formal_upgrade"], bids[6]["formal_upgrade_readings"], bids[6]["price_obs__same_price_as_new"], bids[6]["price_obs__same_price_as_terms"]), (0, "", 0, 0))
        self.assertEqual((bids[8]["formal_upgrade"], bids[8]["formal_upgrade_readings"], bids[8]["same_price_revision"], bids[8]["price_obs__same_price_as_new"], bids[8]["price_obs__same_price_as_terms"]), (1, "T1;T1u;T1_T2", "Y", 1, 1))
        self.assertEqual((bids[9]["formal_upgrade"], bids[9]["formal_upgrade_readings"], bids[9]["same_price_revision"], bids[9]["price_obs__same_price_as_new"], bids[9]["price_obs__same_price_as_terms"]), (0, "", "Y", 1, 0))
        self.assertEqual((bids[19]["formal_upgrade"], bids[19]["same_price_revision"], bids[19]["price_obs__same_price_as_terms"]), (0, "", 1))
        self.assertEqual((bids[20]["formal_upgrade"], bids[20]["formal_upgrade_readings"], bids[20]["same_price_revision"], bids[20]["price_obs__same_price_as_terms"]), (1, "T0;T1;T1u;T1_T2", "Y", 1))
        self.assertEqual((bids[24]["formal_upgrade"], bids[24]["formal_upgrade_readings"], bids[24]["price_obs__same_price_as_new"], bids[24]["price_obs__same_price_as_terms"]), (1, "T0;T1;T1u;T1_T2", 1, 1))

        # compare_derived tracks formal_upgrades and T1_T2_formal
        cmp_self = derive_analysis.compare_derived(derived, derived)
        self.assertEqual(cmp_self["diffs"], [])
        self.assertEqual(cmp_self["summary"]["left"]["bids"]["formal_upgrades"], 4)
        self.assertIn("T1_T2_formal", cmp_self["summary"]["left"]["bids"])

    def test_f_per_reading_upgrades_and_post_reentry_same_as(self) -> None:
        d1 = dt.date(2013, 3, 13)
        d2 = dt.date(2013, 4, 1)
        d3 = dt.date(2013, 4, 15)
        d4 = dt.date(2013, 5, 1)
        d5 = dt.date(2013, 5, 15)

        rows = [
            self._row(1, d1, "sTec", "Round opened", Round=1, Note="Target outreach."),
            # Party G: T3-only flip (Formal None in non-final Round 1 -> Same as in Announced as final Round 2)
            self._bid(2, d2, "Party G", rnd=1, low=30.0, high=30.0, formality="Formal", conditions="None", note="Non-final formal offer."),
            # Party H: T1u-only flip (Formal Unclear -> Same as Formal Light)
            self._bid(3, d2, "Party H", rnd=1, low=31.0, high=31.0, formality="Formal", conditions="Unclear", dd="Incomplete", fin="Committed", note="Diligence ongoing."),
            self._bid(4, d3, "Party H", rnd=1, low=31.0, high=31.0, formality="Formal", conditions="Light", dd="Incomplete", fin="Committed", note="Same as #3; only confirmatory diligence left."),
            # Party I: T0-only flip (Informal Heavy -> Same as Formal Heavy, still Informal under T1)
            self._bid(5, d2, "Party I", rnd=1, low=32.0, high=32.0, formality="Informal", conditions="Heavy", fin="Contingent", note="H1: financing contingent."),
            self._bid(6, d3, "Party I", rnd=1, low=32.0, high=32.0, formality="Formal", conditions="Heavy", fin="Contingent", note="Same as #5; H1: markup sent but financing still contingent."),
            # Party J: Post-re-entry Same as #pre_exit starts a new participation spell and stays a fresh price obs
            self._bid(7, d2, "Party J", rnd=1, low=33.0, high=33.0, formality="Formal", conditions="None", note="Pre-exit offer."),
            self._row(8, d3, "Party J", "Withdrew", Type="Strategic", Round=1, Count=1, **{"Exit reason": "Other stated reason"}, Note="Withdrew."),
            self._row(9, d4, "sTec", "Round opened", Round=2, Note="Trigger 3: first final request."),
            self._bid(10, d4, "Party G", event="Bid reaffirmed", rnd=2, low=30.0, high=30.0, formality="Formal", conditions="None", note="Same as #2; reiterated in final round."),
            self._row(11, d4, "Party J", "Re-entered", Type="Strategic", Round=2, Count=1, Note="Invited back."),
            self._bid(12, d5, "Party J", rnd=2, low=33.0, high=33.0, formality="Formal", conditions="None", note="Same as #7; returned at same price."),
        ]
        rounds = [
            dict(zip(schema.ROUND_COLUMNS, [1, 1, d1, "Target outreach", "4 bidders", "none stated", schema.NO_DEADLINE, "Not final", "4 bidders", "Final round opened"])),
            dict(zip(schema.ROUND_COLUMNS, [1, 2, d4, "Trigger 3: first final request", "2 bidders", "none stated", schema.NO_DEADLINE, "Announced as final", "2 bidders", "Ended"])),
        ]
        derived = derive_analysis.derive(
            {"ledger": rows, "rounds": rounds, "questions": [], "facts": {
                "Target": "sTec, Inc.", "Acquirer": "Party G", "Acquirer type": "Strategic",
                "Initiation": "target-led", "Number of processes": 1,
                "Auction screen": "Met (process 1): 4 parties", "Whole-company bids": "Yes",
            }},
            "stec",
        )
        bids = {b["row"]: b for b in derived["bids"]}

        # Non-T1 flips are recorded in formal_upgrade_readings without leaking into baseline T1 price_obs__*
        self.assertEqual((bids[10]["formal_upgrade"], bids[10]["formal_upgrade_readings"], bids[10]["price_obs__same_price_as_new"], bids[10]["price_obs__same_price_as_terms"]), (0, "T3", 0, 0))
        self.assertEqual((bids[4]["formal_upgrade"], bids[4]["formal_upgrade_readings"], bids[4]["price_obs__same_price_as_new"], bids[4]["price_obs__same_price_as_terms"]), (0, "T1u", 0, 0))
        self.assertEqual((bids[6]["formal_upgrade"], bids[6]["formal_upgrade_readings"], bids[6]["price_obs__same_price_as_new"], bids[6]["price_obs__same_price_as_terms"]), (0, "T0", 0, 0))

        # Post-re-entry Same as pointing before exit counts as a fresh price observation and raises a review note
        self.assertEqual((bids[12]["formal_upgrade"], bids[12]["formal_upgrade_readings"], bids[12]["price_obs__same_price_as_new"], bids[12]["price_obs__same_price_as_terms"]), (0, "", 1, 1))
        self.assertTrue(any(item["row"] == 12 and "intervening exit or re-entry" in item["issue"] for item in derived["review"]))

    def test_e_f8_regulatory_trigger5_target_count_and_review_list(self) -> None:
        d1 = dt.date(2013, 3, 13)
        d2 = dt.date(2013, 4, 10)
        d3 = dt.date(2013, 5, 10)
        d4 = dt.date(2013, 6, 23)

        rows = [
            self._row(1, d1, "sTec", "Round opened", Round=1, Note="Target outreach."),
            # (A) Stated range -> warning ledger.count_range citing Section 2 (not error)
            self._row(2, d1, "10-12 NDA signers", "NDA signed", Type="Financial", Round=1, Count=None, Note="Count: between 10 and 12 signers."),
            # (E) Regulatory = Concern blocks None (error), lands silent Formal in Light (0 warnings, Formal under T1 & T1u),
            # warns conditions.light_expected if silent Formal + Concern is left Unclear, and allows Informal + Concern as Unclear
            self._bid(3, d2, "WDC", rnd=1, low=6.85, high=6.85, formality="Formal", conditions="None", dd="Complete", fin="Not needed", reg="Concern", note="Bad None with Concern."),
            self._bid(4, d2, "Party B", rnd=1, low=6.50, high=6.50, formality="Formal", conditions="Light", dd="Not stated", fin="Not stated", reg="Concern", antitrust="Y", note="Silent Formal + Concern gives Light."),
            self._bid(5, d2, "Party L", rnd=1, low=6.60, high=6.60, formality="Formal", conditions="Light", dd="Complete", fin="Not needed", reg="Concern", antitrust="Y", note="Concern + Complete diligence gives Light."),
            self._bid(6, d2, "Party U", rnd=1, low=6.40, high=6.40, formality="Formal", conditions="Unclear", dd="Not stated", fin="Not stated", reg="Concern", note="Silent Formal + Concern left Unclear warns."),
            self._bid(7, d2, "Party I", rnd=1, low=6.30, high=6.30, formality="Informal", conditions="Unclear", dd="Not stated", fin="Not stated", reg="Concern", note="Informal + Concern stays Unclear."),
            # Target-side Other material event & Exclusivity changed with Count filled -> warning ledger.count_target_event
            self._row(8, d2, "sTec", "Other material event", Round=1, Count=1, Note="Board set price feedback."),
            self._row(9, d2, "sTec board", "Exclusivity changed", Round=1, Count=1, Note="Board ended exclusivity."),
            # Bidder-side Other material event with Count filled (incl. "Company A") -> NO target-event warning
            self._row(10, d2, "Company A", "Other material event", Type="Strategic", Round=1, Count=1, Note="Admit Company A to diligence."),
            # Partial-only candidate with NDA + Other-scope bid (for review_list per-bidder surfacing)
            self._row(11, d2, "Party P", "NDA signed", Type="Financial", Round=1, Count=1, Note="Signed NDA."),
            self._row(12, d2, "Party P", "Other-scope bid", Type="Financial", Round=1, Count=1, Formality="Informal", Conditions="Unclear", **{"Stock %": 0, "Due diligence": "Not stated", "Financing": "Not stated", "Regulatory": "Not stated", "Exclusivity": "Not stated"}, Note="Asset carve-out offer of $50M."),
            # Trigger 5 Round 2 without a Process: Question -> warning questions.process_missing
            self._row(13, d3, "sTec", "Round opened", Round=2, Note="Trigger 5: renewed outreach after exclusivity ended."),
            self._row(14, d4, "WDC", "Merger agreement signed", Type="Strategic", Round=2, Count=1, Note="Signed.", **{"Quote and page": STEC_QUOTE_SIGNED}),
        ]
        rounds_rows = [
            [1, 1, d1, "Target outreach", "12 parties", "none stated", schema.NO_DEADLINE, "Not final", "5 (WDC, Party B, Party L, Party U, Party I)", "Exclusivity ended"],
            [1, 2, d3, "Trigger 5: ended exclusivity", "2 parties", "none stated", schema.NO_DEADLINE, "Inferred final", "0", "Signed"],
        ]

        with tempfile.TemporaryDirectory(prefix="sec-v14-") as tmp:
            t = Path(tmp)
            wb_path = t / "v14.xlsx"
            self._write_workbook(wb_path, rows, rounds_rows)
            report = check_lean.LeanChecker(wb_path, STEC_FILING).run()
            by_code = {i["code"]: [x for x in report["issues"] if x["code"] == i["code"]] for i in report["issues"]}

            # (E) Regulatory = Concern blocks None (row #3 -> Excel row 4), allows silent Formal Light (#4) & Complete Light (#5)
            # with 0 warnings, warns conditions.light_expected on silent Formal Unclear (#6 -> Excel row 7), and allows Informal Unclear (#7)
            self.assertIn("conditions.none_support", by_code)
            self.assertEqual([i["row"] for i in by_code["conditions.none_support"]], [4])
            self.assertIn("conditions.light_expected", by_code)
            self.assertEqual([i["row"] for i in by_code["conditions.light_expected"]], [7])
            self.assertEqual(by_code["conditions.light_expected"][0]["severity"], "warning")
            self.assertNotIn("conditions.none_expected", by_code)
            self.assertNotIn("conditions.light_support", by_code)
            self.assertNotIn("conditions.financing_heavy", by_code)
            # Zero stale v1.2 E1-E14/D1-D5/Part B/Part F citations in checker output or derive SWITCHES
            stale_re = check_lean.re.compile(r"\b(?:E\d{1,2}|D[1-5]|Part [BF])\b")
            for issue in report["issues"]:
                self.assertIsNone(stale_re.search(issue["message"]), msg=issue["message"])
            for sw in derive_analysis.SWITCHES:
                self.assertIsNone(stale_re.search(json.dumps(sw)), msg=sw)

            # (A) Stated range -> warning ledger.count_range (not error)
            self.assertIn("ledger.count_range", by_code)
            self.assertEqual(by_code["ledger.count_range"][0]["severity"], "warning")
            self.assertIn("Section 2", by_code["ledger.count_range"][0]["message"])

            # Target-side Count warning on rows #8 & #9 (Excel rows 9 & 10), NOT on Company A (#10 -> Excel row 11)
            self.assertIn("ledger.count_target_event", by_code)
            self.assertEqual([i["row"] for i in by_code["ledger.count_target_event"]], [9, 10])
            self.assertTrue(all(i["severity"] == "warning" for i in by_code["ledger.count_target_event"]))

            # Trigger 5 missing Process: Question warning (exclusivity phrasings, pause, and negated pause guard)
            self.assertIn("questions.process_missing", by_code)
            self.assertIn("Trigger 5", by_code["questions.process_missing"][0]["message"])
            for phrase in (
                "Trigger 5: 30-day pause",
                "Renewed outreach after 30-day pause",
                "Renewed approach after end of exclusivity",
                "Expiration of exclusivity",
                "Lapse of exclusivity",
                "Termination of exclusivity",
                "Terminated exclusivity",
                "Exclusivity period ended",
            ):
                self.assertIsNotNone(check_lean.TRIGGER_5_RE.search(phrase), msg=phrase)
            for non_trigger in (
                "Stage admission (no pause)",
                "Stage admission (without pause)",
                "Stage admission (without a pause)",
                "Stage admission (not a pause)",
                "Definitive negotiation (exclusivity granted)",
                "Target outreach",
            ):
                self.assertIsNone(check_lean.TRIGGER_5_RE.search(non_trigger), msg=non_trigger)

            # Adding a Process: Question clears questions.process_missing
            wb_with_q = t / "v14-with-q.xlsx"
            self._write_workbook(
                wb_with_q,
                rows,
                rounds_rows,
                questions_rows=[[
                    "Q1",
                    "Process: Why did Round 2 reopen under Trigger 5?",
                    "Renewed outreach after exclusivity ended.",
                    "p. 26",
                    "#13",
                    "Round count changes.",
                    None,
                ]],
            )
            report_q = check_lean.LeanChecker(wb_with_q, STEC_FILING).run()
            self.assertNotIn("questions.process_missing", {i["code"] for i in report_q["issues"]})

            # review_list surfaces per-bidder partial-only candidate AND honors schema.WHOLE_COMPANY_FIELDS
            loaded = derive_analysis.load(wb_path)
            derived_e = derive_analysis.derive(loaded, "stec")
            bids_e = {b["row"]: b for b in derived_e["bids"]}
            self.assertEqual((bids_e[4]["T1"], bids_e[4]["T1u"]), ("Formal", "Formal"))
            self.assertEqual((bids_e[5]["T1"], bids_e[5]["T1u"]), ("Formal", "Formal"))
            rev_items = review_list.build_review_list(loaded)
            self.assertTrue(
                any(i["category"] == "participation_reconciliation" and "partial-only candidate" in i["detail"] for i in rev_items),
                msg=f"expected per-bidder partial-only candidate in review_list, got {rev_items!r}",
            )

            wb_partial_label = t / "v14-partial-label.xlsx"
            self._write_workbook(
                wb_partial_label,
                [
                    self._row(1, d1, "sTec", "Round opened", Round=1, Note="Target outreach."),
                    self._row(2, d2, "Party P", "Other-scope bid", Type="Financial", Round=1, Count=1, Formality="Informal", Conditions="Unclear", **{"Stock %": 0, "Due diligence": "Not stated", "Financing": "Not stated", "Regulatory": "Not stated", "Exclusivity": "Not stated"}, Note="Asset offer $50M."),
                ],
                [[1, 1, d1, "Target outreach", "1 party", "none stated", schema.NO_DEADLINE, "Not final", "0 (1 Other-scope)", "Ended"]],
                fact_overrides={"Whole-company bids": "No — division only"},
                whole_company_field_name="Whole-company bids (Yes, or No with what was bid for)",
            )
            rev_partial = review_list.build_review_list(derive_analysis.load(wb_partial_label))
            self.assertTrue(any(i["category"] == "partial_only" for i in rev_partial))

    def test_v14_instruction_document_hygiene_and_schema_parity(self) -> None:
        raw = (REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md").read_bytes()
        text = raw.decode("utf-8")
        self.assertEqual(raw.count(b"\r"), 0, msg="Instruction file must use LF line endings only")
        self.assertEqual(text.count("\u2014"), 0, msg="Instruction v1.4 must contain zero em dashes")
        self.assertEqual(instructions.header_version(text), "v1.4")
        self.assertNotIn("Version 1", text[:600])
        self.assertIsNone(check_lean.re.search(r"\b(?:E\d{1,2}|D[1-5]|Part [BF])\b", text))
        for vocab in (
            [schema.LEDGER_SHEET, schema.ROUNDS_SHEET, schema.QUESTIONS_SHEET, schema.FACTS_SHEET],
            schema.LEDGER_COLUMNS,
            schema.ROUND_COLUMNS,
            schema.QUESTION_COLUMNS,
            schema.FACT_FIELDS,
            schema.EVENTS,
            schema.TYPES,
            schema.FORMALITY,
            schema.CONDITIONS,
            schema.STOCK_CODES,
            schema.DUE_DILIGENCE,
            schema.FINANCING,
            schema.REGULATORY,
            schema.EXCLUSIVITY,
            schema.FINALITY,
            schema.DEADLINE_OUTCOMES,
            schema.EXIT_REASONS,
            schema.INITIATION,
        ):
            for token in vocab:
                self.assertIn(token, text, msg=f"Missing controlled token {token!r} in instruction")


if __name__ == "__main__":
    unittest.main()
