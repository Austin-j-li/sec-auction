#!/usr/bin/env python3
"""Lean offline contract tests for security, isolation, real filings, and the native JSON cockpit.

Zero mocks, zero network calls, zero paid model runs. Uses only real repository
inputs (raw_filing/, ref/seed.csv) and temporary directories.

Run with either:
    pytest -q _dev/tools/verify_contracts.py
    python3 -m unittest _dev/tools/verify_contracts.py
"""
from __future__ import annotations

import contextlib
import copy
import csv
import hashlib
import http.client
import io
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
from typing import Any

import openpyxl

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import effort_sweep  # noqa: E402
import fetch_filing  # noqa: E402
import models  # noqa: E402
import repo_check  # noqa: E402
from cockpit import backup, data, export_repo, instructions, server, worker, workspace  # noqa: E402
from cockpit.workspace import WorkspaceError  # noqa: E402
from ledger import spec, validate  # noqa: E402
from sandbox import run_model  # noqa: E402

STEC_FILING = REPO_ROOT / "raw_filing/stec_2013-08-08_DEFM14A.htm"
SYNACOR_FILING = REPO_ROOT / "raw_filing/synacor_2021-03-03_SCTO-T.htm"

# Exact contiguous verbatim passages from raw_filing/stec_2013-08-08_DEFM14A.htm.
STEC_Q_BOARD = (
    "24",
    "On November 29, 2012, our board of directors held a regularly scheduled in-person board meeting, "
    "at which the board of directors further discussed, among other matters, potential strategic alternatives",
)
STEC_Q_MEETING = (
    "26",
    "Also on March 13, 2013, three independent directors, Dr. Daly and Messrs. Ball and Colpitts, "
    "held a conference call with Mr. Saman, representatives from Gibson Dunn",
)
STEC_Q_BID = (
    "35",
    "receipt of the merger consideration of $6.85 per share in cash was more favorable to the company's "
    "shareholders than the potential value that might result from sTec's other strategic alternatives",
)
STEC_Q_SIGNED = (
    "35",
    "On June 23, 2013, sTec, WDC, and Merger Sub executed the merger agreement",
)


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _build_stec_json_ledger() -> dict[str, Any]:
    """Build a minimal schema-valid ledger-json-v1 deal quoting real sTec filing text."""
    return {
        "schema_version": spec.SCHEMA_VERSION,
        "deal": {
            "slug": "stec",
            "target_name": "sTec, Inc.",
            "target_short_name": "sTec",
            "agreed_consideration": "$6.85 per share in cash",
            "agreed_upfront_price": 6.85,
            "agreed_stock_pct": 0,
            "advisers": [
                {"name": "Gibson Dunn", "role": "legal"},
            ],
            "filing_type": "DEFM14A",
            "filing_date": "2013-08-08",
            "background_pages": "23-35",
            "account": (
                "sTec's board reviewed strategic alternatives in November 2012. "
                "Western Digital submitted a formal all-cash offer of $6.85 per share and "
                "executed the definitive merger agreement on June 23, 2013."
            ),
        },
        "processes": [{"id": "p1", "process_num": 1}],
        "parties": [
            {
                "id": "b1",
                "name": "WDC",
                "role": "bidder",
                "bidder_type": "strategic",
                "ownership": "public",
            },
            {
                "id": "b2",
                "name": "Party B",
                "role": "bidder",
                "bidder_type": "financial",
                "ownership": "private",
            },
        ],
        "events": [
            {
                "id": "e1",
                "process_id": "p1",
                "stage": "pre",
                "party_id": "target",
                "event_type": "target_sale_decision",
                "date": "2012-11-29",
                "note": "Board reviews strategic alternatives at scheduled meeting.",
                "quote": STEC_Q_BOARD[1],
                "page": STEC_Q_BOARD[0],
            },
            {
                "id": "e2",
                "process_id": "p1",
                "round_id": "r1",
                "round_num": 1,
                "opening_trigger": "competitive_outreach",
                "finality": "announced_final",
                "party_id": "target",
                "event_type": "round_opened",
                "date": "2013-03-13",
                "invited_ids": ["b1", "b2"],
                "note": "Target initiates sale process discussions.",
                "quote": STEC_Q_MEETING[1],
                "page": STEC_Q_MEETING[0],
            },
            {
                "id": "e3",
                "process_id": "p1",
                "round_id": "r1",
                "party_id": "b1",
                "event_type": "nda_signed",
                "date": "2013-03-15",
                "quote": STEC_Q_MEETING[1],
                "page": STEC_Q_MEETING[0],
            },
            {
                "id": "e4",
                "process_id": "p1",
                "round_id": "r1",
                "party_id": "b2",
                "event_type": "nda_signed",
                "date": "2013-03-16",
                "quote": STEC_Q_MEETING[1],
                "page": STEC_Q_MEETING[0],
            },
            {
                "id": "e5",
                "process_id": "p1",
                "round_id": "r1",
                "party_id": "b1",
                "event_type": "bid",
                "date": "2013-06-20",
                "upfront": {"kind": "point", "val": 6.85},
                "stock": {"kind": "exact", "pct": 0},
                "has_agreement_markup": True,
                "conditions": {
                    "due_diligence": "complete",
                    "financing": "not_needed",
                    "regulatory": "no_concern",
                    "exclusivity": "not_stated",
                },
                "note": "Final all-cash offer at $6.85 per share.",
                "quote": STEC_Q_BID[1],
                "page": STEC_Q_BID[0],
            },
            {
                "id": "e6",
                "process_id": "p1",
                "round_id": "r1",
                "party_id": "b2",
                "event_type": "withdrew",
                "date": "2013-06-21",
                "exit_reason": "would_not_improve",
                "note": "Party B stopped pursuing the transaction.",
                "quote": STEC_Q_MEETING[1],
                "page": STEC_Q_MEETING[0],
            },
            {
                "id": "e7",
                "process_id": "p1",
                "round_id": "r1",
                "party_id": "b1",
                "event_type": "merger_agreement_signed",
                "date": "2013-06-23",
                "note": "Definitive merger agreement executed.",
                "quote": STEC_Q_SIGNED[1],
                "page": STEC_Q_SIGNED[0],
            },
        ],
        "questions": [],
    }


def _make_temp_repo_copy(tmp: Path, *, stec_doc: dict[str, Any] | None = None) -> Path:
    """Create a minimal isolated repo root pointing read-only at real filings & catalog."""
    root = tmp / "repo"
    (root / "_dev/cockpit").mkdir(parents=True)
    (root / "extraction").mkdir()
    (root / "ref").mkdir()
    shutil.copy2(
        REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md",
        root / "SEC_Deal_Ledger_Extraction_Instruction.md",
    )
    catalog = json.loads((REPO_ROOT / "_dev/cockpit/catalog.json").read_text(encoding="utf-8"))
    if stec_doc is not None:
        seed_rel = "_dev/seed_versions/stec-v1.json"
        seed_path = root / seed_rel
        seed_path.parent.mkdir(parents=True, exist_ok=True)
        seed_bytes = workspace.render_json(stec_doc)
        seed_path.write_bytes(seed_bytes)
        catalog["deals"]["stec"]["versions"] = [
            {
                "id": "v1",
                "label": "Gemini 4 Neon (xhigh)",
                "instruction_version": "v2.0",
                "kind": "original",
                "path": seed_rel,
                "sha256": _sha256_bytes(seed_bytes),
                "filing_sha256": catalog["deals"]["stec"]["filing"]["sha256"],
            }
        ]
    (root / "_dev/cockpit/catalog.json").write_text(
        json.dumps(catalog, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    os.symlink(REPO_ROOT / "raw_filing", root / "raw_filing")
    os.symlink(REPO_ROOT / "ref/seed.csv", root / "ref/seed.csv")
    return root


class _HttpTestCase(unittest.TestCase):
    def _start_server(self, repo_root: Path):
        ck = data.Cockpit(repo_root)
        httpd = server.make_server(0, ck)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        return httpd, thread, ck

    def _request(
        self,
        port: int,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, raw, dict(resp.getheaders())
        finally:
            conn.close()


class CockpitSecurityContracts(_HttpTestCase):
    def test_require_access_blocks_loopback_and_forged_headers(self) -> None:
        prev = os.environ.get("COCKPIT_REQUIRE_ACCESS")
        os.environ["COCKPIT_REQUIRE_ACCESS"] = "1"
        try:
            with tempfile.TemporaryDirectory(prefix="sec-auth-") as tmp:
                repo = _make_temp_repo_copy(Path(tmp))
                httpd, _, _ = self._start_server(repo)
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
                httpd, _, _ = self._start_server(repo)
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

        self.assertEqual(models.DEFAULT_ENGINE, "neon4")
        self.assertEqual(models.ENGINES["neon4"]["default_effort"], "xhigh")
        self.assertEqual(run_model.OUTPUT_FORMATS, ("json",))
        self.assertNotIn("auth.openai.com", run_model.NETWORK_HOSTS["sol"])
        self.assertEqual(run_model.CLAUDE_ENV.get("CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"), "1")
        for feat in ("multi_agent", "browser_use", "apps"):
            self.assertIn(feat, run_model.CODEX_DISABLED_FEATURES)
        for engine_spec in models.ENGINES.values():
            self.assertNotIn("ultra", engine_spec["efforts"])

        with tempfile.TemporaryDirectory(prefix="sec-bwrap-") as tmp:
            t = Path(tmp)
            run_dir = t / "run"
            prep_args = run_model.parser().parse_args([
                "prepare", "--run-dir", str(run_dir),
                "--deal", "stec", "--filing", STEC_FILING.name,
            ])
            with contextlib.redirect_stdout(io.StringIO()):
                run_model.prepare(prep_args)
            meta = json.loads((run_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["provider"], "agy")
            self.assertEqual(meta["model"], "gemini-4-neon")
            self.assertEqual(meta["effort"], "xhigh")
            self.assertEqual(meta["output_format"], "json")
            self.assertEqual(meta["instruction_name"], "SEC_Deal_Ledger_Extraction_Instruction.md")
            self.assertTrue((run_dir / "input/SEC_Deal_Ledger_Extraction_Instruction.md").is_file())
            self.assertTrue((run_dir / "input/schema.json").is_file())

            state = t / "state"
            scratch = t / "scratch"
            state.mkdir()
            scratch.mkdir()
            cmd = run_model.bwrap_base(run_dir, "agy", state, scratch)
            self.assertIn("--unshare-all", cmd)
            self.assertIn("--clearenv", cmd)
            self.assertIn("--die-with-parent", cmd)
            self.assertNotIn(str(REPO_ROOT / "ref"), " ".join(cmd))

            # Paid launch without --approve-paid must be refused.
            launch_args = run_model.parser().parse_args([
                "launch", "--provider", "agy", "--run-dir", str(run_dir),
            ])
            with self.assertRaises(SystemExit) as cm:
                run_model.launch(launch_args)
            self.assertIn("--approve-paid", str(cm.exception))

    def test_agy_hook_allowlist_and_fail_closed(self) -> None:
        hook = REPO_ROOT / "_dev/tools/sandbox/agy_hook.py"

        def invoke(raw: str) -> dict[str, Any]:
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

    def test_ledger_sweep_and_export_repo_write_guards(self) -> None:
        # 1. ledger.spec output path guards block protected repo directories and root instruction.
        for forbidden in ("extraction", "raw_filing", "ref"):
            with self.assertRaises(spec.UnsafeOutputPathError):
                spec.ensure_safe_output_path(REPO_ROOT / forbidden / "out")
        with self.assertRaises(spec.UnsafeOutputPathError):
            spec.ensure_safe_output_path(REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md")
        with tempfile.TemporaryDirectory(prefix="sec-out-") as tmp:
            spec.ensure_safe_output_path(Path(tmp) / "out")

        # 2. effort_sweep write/ref guards block protected folders and ref/.
        for forbidden in ("extraction", "raw_filing", "ref"):
            with self.assertRaises(SystemExit):
                effort_sweep._check_packet_path(REPO_ROOT / forbidden / "pkt")
        with self.assertRaises(SystemExit):
            effort_sweep._check_not_in_ref(REPO_ROOT / "ref/seed.csv", "--manifest")

        # 3. export_repo refuses --write without --out-root.
        with self.assertRaises(SystemExit) as ctx:
            export_repo.main(["instruction", "v2.0", "--write"])
        self.assertNotEqual(ctx.exception.code, 0)

        # 4. export_repo.check_targets blocks any JSON path protected by catalog.json.
        with tempfile.TemporaryDirectory(prefix="sec-exp-") as tmp:
            repo = _make_temp_repo_copy(Path(tmp))
            cat = json.loads((repo / "_dev/cockpit/catalog.json").read_text(encoding="utf-8"))
            cat["deals"]["stec"]["versions"] = [{"id": "orig", "path": "extraction/stec.json"}]
            (repo / "_dev/cockpit/catalog.json").write_text(json.dumps(cat), encoding="utf-8")
            ck = data.Cockpit(repo)
            with self.assertRaises(export_repo.Refused):
                export_repo.check_targets(ck, [("extraction/stec.json", b"{}\n")], repo)

    def test_instructions_sha256_and_readonly_helpers(self) -> None:
        h1 = "a" * 64
        h2 = "b" * 64
        self.assertTrue(instructions.same_instruction_text(h1, h1.upper()))
        self.assertFalse(instructions.same_instruction_text(h1, h2))
        for pair in ((None, h1), (h1, None), ("", h1), ("v2.0", "v2.0"), ("8cd20cbce6b0", "8cd20cbce6b0")):
            self.assertIsNone(instructions.same_instruction_text(*pair))

        with tempfile.TemporaryDirectory(prefix="sec-ro-") as tmp:
            repo = _make_temp_repo_copy(Path(tmp))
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
            self.assertEqual(default["name"], "v2.0")
            self.assertTrue(instructions.SHA_RE.fullmatch(default["sha256"]))

    def test_repo_check_catches_broken_markdown_link_and_bad_instruction(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-md-") as tmp:
            fake_root = Path(tmp)
            (fake_root / "_dev/tools").mkdir(parents=True)
            (fake_root / "AGENTS.md").write_text("See [missing](DOES_NOT_EXIST.md).\n", encoding="utf-8")
            errs: list[str] = []
            repo_check._check_hygiene(fake_root, errs)
            self.assertTrue(any("docs.links:" in e and "DOES_NOT_EXIST.md" in e for e in errs))

            (fake_root / "SEC_Deal_Ledger_Extraction_Instruction.md").write_bytes(
                "Header Version 1 \u2014 bad\r\n".encode("utf-8")
            )
            inst_errs: list[str] = []
            repo_check._check_instruction_doc(fake_root, inst_errs)
            joined = "\n".join(inst_errs)
            self.assertIn("CR/CRLF", joined)
            self.assertIn("em dash", joined)
            self.assertIn("Version 1", joined)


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

    def test_v20_instruction_document_hygiene(self) -> None:
        inst_path = REPO_ROOT / "SEC_Deal_Ledger_Extraction_Instruction.md"
        raw = inst_path.read_bytes()
        text = raw.decode("utf-8")
        self.assertEqual(raw.count(b"\r"), 0, msg="Instruction v2.0 must use LF line endings only")
        self.assertEqual(text.count("\u2014"), 0, msg="Instruction v2.0 must contain zero em dashes")
        self.assertEqual(instructions.header_version(text), "v2.0")
        self.assertNotIn("Version 1", text[:600])
        self.assertIn("from_cohorts", text)
        self.assertIn("ledger-json-v1", text)


class JsonCockpitRoundTripContracts(_HttpTestCase):
    def test_prune_sparse_boolean_polarity_guardrail(self) -> None:
        """Guardrail #1: strip False on all 19 true-only flags (incl. partial_signing, reaffirms_prior)."""
        self.assertEqual(workspace.FALSE_ONLY_FLAGS, frozenset())
        self.assertIn("partial_signing", workspace.TRUE_ONLY_FLAGS)
        self.assertIn("reaffirms_prior", workspace.TRUE_ONLY_FLAGS)

        probe_all_false = {flag: False for flag in workspace.TRUE_ONLY_FLAGS}
        self.assertEqual(workspace._prune_sparse(probe_all_false), {})

        probe_all_true = {flag: True for flag in workspace.TRUE_ONLY_FLAGS}
        pruned_keep_true = workspace._prune_sparse(probe_all_true)
        self.assertEqual(set(pruned_keep_true), set(workspace.TRUE_ONLY_FLAGS))

        # Exact date strips redundant when/date_from/date_to, blank strings, and empty arrays.
        ev_pruned = workspace._prune_sparse(
            {
                "id": "e1",
                "date": "2013-06-23",
                "when": "June 23, 2013",
                "date_from": "2013-06-23",
                "date_to": "2013-06-23",
                "note": "   ",
                "aliases": [],
            },
            is_event=True,
        )
        self.assertEqual(ev_pruned, {"id": "e1", "date": "2013-06-23"})

    def test_json_cockpit_api_edit_exports_export_repo_and_backup_rehearse(self) -> None:
        prev = os.environ.pop("COCKPIT_REQUIRE_ACCESS", None)
        try:
            stec_doc = _build_stec_json_ledger()
            self.assertTrue(validate.validate_ledger(stec_doc, filing_path=STEC_FILING).ok)

            with tempfile.TemporaryDirectory(prefix="sec-cockpit-json-") as tmp:
                t = Path(tmp)
                repo = _make_temp_repo_copy(t, stec_doc=stec_doc)
                httpd, _, ck = self._start_server(repo)
                try:
                    port = httpd.server_port
                    origin = f"http://127.0.0.1:{port}"

                    # 0. Session & CSRF token
                    status, raw, _ = self._request(port, "GET", "/api/session")
                    self.assertEqual(status, 200)
                    csrf = json.loads(raw)["csrf_token"]
                    post_headers = {
                        "Origin": origin,
                        "Content-Type": "application/json",
                        "X-Cockpit-CSRF": csrf,
                    }

                    # 1. GET /api/deals (read-only; stec loaded from catalog JSON version)
                    status, raw, _ = self._request(port, "GET", "/api/deals")
                    self.assertEqual(status, 200)
                    deals = json.loads(raw)
                    self.assertEqual(len(deals), 8)
                    stec_summary = next(d for d in deals if d["slug"] == "stec")
                    self.assertFalse(stec_summary.get("pending"))
                    self.assertFalse(stec_summary["blocked"])
                    self.assertEqual(stec_summary["rows"], 7)
                    self.assertEqual(stec_summary["parties"], 2)
                    self.assertEqual(stec_summary["rounds"], 1)
                    self.assertEqual(stec_summary["check"]["errors"], 0)
                    self.assertEqual(stec_summary["check"]["schema_version"], spec.SCHEMA_VERSION)

                    # 2. GET /api/deal/stec (in-memory validate + derive + real quote locator + spec choices)
                    status, raw, _ = self._request(port, "GET", "/api/deal/stec")
                    self.assertEqual(status, 200)
                    deal_payload = json.loads(raw)
                    self.assertEqual(deal_payload["slug"], "stec")
                    self.assertFalse(deal_payload["blocked"])
                    self.assertTrue(deal_payload["validation"]["ok"])
                    self.assertEqual(deal_payload["validation"]["quote_stats"]["unmatched"], 0)
                    self.assertEqual(len(deal_payload["event_quotes"]), 7)
                    for eid, q_info in deal_payload["event_quotes"].items():
                        self.assertTrue(q_info["located"], f"Real sTec quote for {eid} failed to locate")
                    self.assertIn("bid", deal_payload["choices"]["event_type"])
                    self.assertNotIn("bid_reaffirmed", deal_payload["choices"]["event_type"])
                    self.assertNotIn("due_date_status", deal_payload["choices"])
                    self.assertEqual(deal_payload["choices"]["adviser_role"], ["financial", "legal"])
                    self.assertEqual(deal_payload["derived"]["deal"]["acquirer_id"], "b1")
                    self.assertEqual(deal_payload["derived"]["deal"]["merger_signed"], "2013-06-23")
                    self.assertEqual(len(deal_payload["derived"]["rounds"]), 1)
                    self.assertEqual(deal_payload["workspace"]["revision"], 0)
                    base_sha = deal_payload["workspace"]["base_sha256"]
                    bid_before = next(b for b in deal_payload["derived"]["bids"] if b["event_id"] == "e5")
                    self.assertEqual((bid_before["T1"], bid_before["conditions"]), ("Formal", "None"))

                    # 3. POST /api/deal/stec/edit (Rev 1): _prune_sparse Guardrail #1 + live re-derivation
                    edit1_body = json.dumps({
                        "revision": 0,
                        "base_sha256": base_sha,
                        "reason": "Test sparse boolean polarity and live re-derivation",
                        "operations": [
                            {
                                "type": "update_deal",
                                "values": {
                                    "currency": "USD",
                                    "advisers": [
                                        {"name": "Gibson Dunn", "role": "legal", "note": ""},
                                        {"name": "BofA Merrill Lynch", "role": "financial", "engaged_date": "2013-01-10"},
                                    ],
                                },
                            },
                            {
                                "type": "update",
                                "section": "parties",
                                "id": "b1",
                                "values": {"non_us": False, "scope_only_partial": False, "note": "Public acquirer."},
                            },
                            {
                                "type": "update",
                                "section": "events",
                                "id": "e5",
                                "values": {
                                    "uninvited": False,
                                    "conditions": {
                                        "due_diligence": "complete",
                                        "financing": "contingent",
                                        "regulatory": "no_concern",
                                        "exclusivity": "not_stated",
                                        "antitrust": False,
                                    },
                                },
                            },
                            {
                                "type": "update",
                                "section": "events",
                                "id": "e7",
                                "values": {
                                    "partial_signing": True,
                                    "inferred": False,
                                    "note": "Temporary non-whole signing probe.",
                                },
                            },
                        ],
                    }).encode("utf-8")
                    status, raw, _ = self._request(
                        port, "POST", "/api/deal/stec/edit", headers=post_headers, body=edit1_body
                    )
                    self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))
                    rev1 = json.loads(raw)
                    self.assertEqual(rev1["workspace"]["revision"], 1)
                    self.assertNotIn("currency", rev1["doc"]["deal"])
                    self.assertEqual(len(rev1["doc"]["deal"]["advisers"]), 2)
                    self.assertNotIn("note", rev1["doc"]["deal"]["advisers"][0])
                    b1_r1 = next(p for p in rev1["doc"]["parties"] if p["id"] == "b1")
                    self.assertNotIn("non_us", b1_r1)
                    self.assertNotIn("scope_only_partial", b1_r1)
                    e5_r1 = next(e for e in rev1["doc"]["events"] if e["id"] == "e5")
                    self.assertNotIn("uninvited", e5_r1)
                    self.assertNotIn("antitrust", e5_r1["conditions"])
                    e7_r1 = next(e for e in rev1["doc"]["events"] if e["id"] == "e7")
                    self.assertIn("partial_signing", e7_r1)
                    self.assertIs(e7_r1["partial_signing"], True)
                    self.assertNotIn("inferred", e7_r1)
                    # Live re-derivation immediately reflects contingent financing -> Heavy / Informal T1
                    bid_r1 = next(b for b in rev1["derived"]["bids"] if b["event_id"] == "e5")
                    self.assertEqual((bid_r1["T1"], bid_r1["conditions"]), ("Informal", "Heavy"))

                    # Export rev:1 JSON still preserves partial_signing: true
                    status, rev1_json_bytes, _ = self._request(
                        port, "GET", "/api/deal/stec/export?version=rev:1&format=json"
                    )
                    self.assertEqual(status, 200)
                    rev1_exported = json.loads(rev1_json_bytes.decode("utf-8"))
                    e7_rev1_exp = next(e for e in rev1_exported["events"] if e["id"] == "e7")
                    self.assertIs(e7_rev1_exp["partial_signing"], True)

                    # FK guards: refusing to delete referenced party b1 or round_opened e2 -> 400
                    for bad_op in (
                        {"type": "delete", "section": "parties", "id": "b1"},
                        {"type": "delete", "section": "events", "id": "e2"},
                    ):
                        del_bad = json.dumps({
                            "revision": 1,
                            "base_sha256": base_sha,
                            "reason": "Attempt deleting referenced record",
                            "operations": [bad_op],
                        }).encode("utf-8")
                        status, raw, _ = self._request(
                            port, "POST", "/api/deal/stec/edit", headers=post_headers, body=del_bad
                        )
                        self.assertEqual(status, 400)
                        self.assertIn("referenced", json.loads(raw)["error"].lower())

                    # 4. POST /api/deal/stec/edit (Rev 2): strip partial_signing: False & restore Formal bid
                    edit2_body = json.dumps({
                        "revision": 1,
                        "base_sha256": base_sha,
                        "reason": "Restore whole-company signing and committed cash bid",
                        "operations": [
                            {
                                "type": "update",
                                "section": "events",
                                "id": "e5",
                                "values": {
                                    "conditions": {
                                        "due_diligence": "complete",
                                        "financing": "not_needed",
                                        "regulatory": "no_concern",
                                        "exclusivity": "not_stated",
                                    },
                                    "note": "Final all-cash offer at $6.85 per share (verified).",
                                },
                            },
                            {
                                "type": "update",
                                "section": "events",
                                "id": "e7",
                                "values": {
                                    "partial_signing": False,
                                    "note": "Definitive merger agreement executed.",
                                },
                            },
                        ],
                    }).encode("utf-8")
                    status, raw, _ = self._request(
                        port, "POST", "/api/deal/stec/edit", headers=post_headers, body=edit2_body
                    )
                    self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))
                    rev2 = json.loads(raw)
                    self.assertEqual(rev2["workspace"]["revision"], 2)
                    e7_r2 = next(e for e in rev2["doc"]["events"] if e["id"] == "e7")
                    self.assertNotIn("partial_signing", e7_r2)
                    bid_r2 = next(b for b in rev2["derived"]["bids"] if b["event_id"] == "e5")
                    self.assertEqual((bid_r2["T1"], bid_r2["conditions"]), ("Formal", "None"))
                    self.assertFalse(rev2["blocked"])

                    # Mark deal Reviewed & add a comment thread (used for Source sheet + backup rehearsal)
                    status, raw, _ = self._request(
                        port,
                        "POST",
                        "/api/deal/stec/review",
                        headers=post_headers,
                        body=json.dumps({"status": "reviewed", "revision": 2}).encode("utf-8"),
                    )
                    self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))
                    status, raw, _ = self._request(
                        port,
                        "POST",
                        "/api/deal/stec/comments",
                        headers=post_headers,
                        body=json.dumps({
                            "action": "create",
                            "target": {"kind": "deal"},
                            "body": "Verified all quotes and signing terms against DEFM14A.",
                        }).encode("utf-8"),
                    )
                    self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))

                    # 5. GET /api/deal/stec/export?format=json -> passes validate_ledger with real STEC_FILING
                    status, json_bytes, hdrs = self._request(
                        port, "GET", "/api/deal/stec/export?format=json"
                    )
                    self.assertEqual(status, 200)
                    self.assertIn("application/json", hdrs.get("Content-Type", ""))
                    self.assertIn(".json", hdrs.get("Content-Disposition", ""))
                    exported_doc = json.loads(json_bytes.decode("utf-8"))
                    val_rep = validate.validate_ledger(exported_doc, filing_path=STEC_FILING)
                    self.assertTrue(
                        val_rep.ok,
                        f"Exported JSON failed validate_ledger: {[i.to_dict() for i in val_rep.mechanical_errors]}",
                    )
                    self.assertEqual(val_rep.quote_stats.unmatched, 0)

                    # 6. GET /api/deal/stec/export?format=xlsx -> 5+1 sheet audit workbook with clickable EDGAR links
                    status, xlsx_bytes, hdrs = self._request(
                        port, "GET", "/api/deal/stec/export?format=xlsx"
                    )
                    self.assertEqual(status, 200)
                    self.assertIn(
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        hdrs.get("Content-Type", ""),
                    )
                    self.assertIn(".xlsx", hdrs.get("Content-Disposition", ""))
                    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
                    try:
                        self.assertEqual(
                            wb.sheetnames,
                            ["Deal ledger", "Rounds", "Parties", "Questions & Flags", "Deal facts", "Source"],
                        )
                        ws_ledger = wb["Deal ledger"]
                        headers = [ws_ledger.cell(1, c).value for c in range(1, ws_ledger.max_column + 1)]
                        who_col = headers.index("Who") + 1
                        who_vals = [
                            ws_ledger.cell(r, who_col).value
                            for r in range(2, ws_ledger.max_row + 1)
                        ]
                        self.assertIn("WDC", who_vals)
                        self.assertIn("Party B", who_vals)
                        self.assertTrue(all("Count:" not in str(w) for w in who_vals))

                        ws_src = wb["Source"]
                        src_map: dict[str, Any] = {}
                        edgar_links: list[str] = []
                        for r in range(2, ws_src.max_row + 1):
                            k = ws_src.cell(r, 1).value
                            c_val = ws_src.cell(r, 2)
                            src_map[str(k)] = c_val.value
                            if c_val.hyperlink is not None and c_val.hyperlink.target:
                                edgar_links.append(c_val.hyperlink.target)
                        self.assertGreaterEqual(len(edgar_links), 1)
                        self.assertTrue(all(u.startswith("https://www.sec.gov/Archives/edgar/") for u in edgar_links))
                        self.assertEqual(src_map.get("Schema version"), spec.SCHEMA_VERSION)
                        self.assertIn("Reviewed at revision 2", str(src_map.get("Review status")))
                    finally:
                        wb.close()

                    # 7. export_repo.py -> extraction/stec.json matches working JSON export byte-for-byte
                    out_repo = t / "out_repo"
                    (out_repo / "_dev/cockpit").mkdir(parents=True)
                    shutil.copy2(REPO_ROOT / "_dev/cockpit/catalog.json", out_repo / "_dev/cockpit/catalog.json")
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc_exp = export_repo.main([
                            "--repo-root", str(repo),
                            "--out-root", str(out_repo),
                            "deal", "stec",
                            "--version", "working",
                            "--write",
                        ])
                    self.assertEqual(rc_exp, 0, msg=buf.getvalue())
                    exported_file = out_repo / "extraction/stec.json"
                    self.assertTrue(exported_file.is_file())
                    self.assertEqual(exported_file.read_bytes(), json_bytes)
                    self.assertTrue(validate.validate_file(exported_file, filing_path=STEC_FILING).ok)

                    # 8. backup.py rehearse round-trip (seed instructions DB first, then create + restore + compare)
                    ck.instructions.list()
                    backup_dest = t / "backups"
                    rehearsal = backup.rehearse(repo_root=repo, dest=backup_dest)
                    self.assertEqual(rehearsal["differences"], [], msg=json.dumps(rehearsal, indent=2))
                    self.assertTrue(rehearsal["working_copies_equal"])
                    self.assertTrue(rehearsal["comments_equal"])
                    self.assertEqual(rehearsal["deals"], 8)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
        finally:
            if prev is not None:
                os.environ["COCKPIT_REQUIRE_ACCESS"] = prev

    def test_round_opened_edit_and_implicit_reaffirm_delete_guards(self) -> None:
        stec_doc = _build_stec_json_ledger()
        with tempfile.TemporaryDirectory(prefix="sec-cockpit-fk-") as tmp:
            repo = _make_temp_repo_copy(Path(tmp), stec_doc=stec_doc)
            ck = data.Cockpit(repo)
            initial = ck.workspace.deal("stec")
            rev = initial["workspace"]["revision"]
            base_sha = initial["workspace"]["base_sha256"]

            # A17: block all 3 reference-breaking edits on referenced round_opened e2 (r1)
            for label, values in (
                ("rename round_id", {"round_id": "r9"}),
                ("change event_type", {"event_type": "stage_admission"}),
                ("set stage (pops round_id)", {"stage": "pre"}),
                ("clear round_id", {"round_id": ""}),
            ):
                with self.assertRaises(workspace.WorkspaceError, msg=label) as cm:
                    ck.workspace.edit(
                        "stec",
                        {
                            "revision": rev,
                            "base_sha256": base_sha,
                            "reason": f"Attempt {label} on referenced round_opened",
                            "operations": [{"type": "update", "section": "events", "id": "e2", "values": values}],
                        },
                        "tester",
                    )
                self.assertIn("r1", str(cm.exception))
                self.assertIn("referenced", str(cm.exception).lower())

            # Non-breaking edit on referenced round_opened e2 still succeeds.
            r1 = ck.workspace.edit(
                "stec",
                {
                    "revision": rev,
                    "base_sha256": base_sha,
                    "reason": "Non-breaking note edit on round_opened",
                    "operations": [{"type": "update", "section": "events", "id": "e2", "values": {"note": "Updated note."}}],
                },
                "tester",
            )
            rev = r1["workspace"]["revision"]

            # Unreferenced round_opened can be renamed/changed freely.
            r2 = ck.workspace.edit(
                "stec",
                {
                    "revision": rev,
                    "base_sha256": base_sha,
                    "reason": "Insert unreferenced round_opened r2",
                    "operations": [
                        {
                            "type": "insert",
                            "section": "events",
                            "after_id": "e5",
                            "values": {
                                "process_id": "p1",
                                "round_id": "r2",
                                "date": "2013-06-15",
                                "party_id": "target",
                                "event_type": "round_opened",
                                "round_num": 2,
                                "opening_trigger": "formal_round",
                                "finality": "not_final",
                                "page": "24",
                                "quote": "submitted a final written proposal",
                            },
                        },
                    ],
                },
                "tester",
            )
            rev = r2["workspace"]["revision"]
            new_ro_id = next(e["id"] for e in r2["doc"]["events"] if e.get("round_id") == "r2")
            r3 = ck.workspace.edit(
                "stec",
                {
                    "revision": rev,
                    "base_sha256": base_sha,
                    "reason": "Rename unreferenced round_opened",
                    "operations": [
                        {"type": "update", "section": "events", "id": new_ro_id, "values": {"round_id": "r3"}},
                    ],
                },
                "tester",
            )
            rev = r3["workspace"]["revision"]
            self.assertTrue(any(e["id"] == new_ro_id and e.get("round_id") == "r3" for e in r3["doc"]["events"]))

            # F5b: block deleting standing bid e5 when implicitly referenced by reaffirms_prior (no same_offer_as)
            r4 = ck.workspace.edit(
                "stec",
                {
                    "revision": rev,
                    "base_sha256": base_sha,
                    "reason": "Insert implicit reaffirms_prior bid after e5",
                    "operations": [
                        {
                            "type": "insert",
                            "section": "events",
                            "after_id": "e5",
                            "values": {
                                "process_id": "p1",
                                "round_id": "r1",
                                "date": "2013-06-18",
                                "party_id": "b1",
                                "event_type": "bid",
                                "reaffirms_prior": True,
                                "formality": "formal",
                                "page": "24",
                                "quote": "submitted a final written proposal",
                            },
                        },
                    ],
                },
                "tester",
            )
            rev = r4["workspace"]["revision"]
            reaffirm_id = next(e["id"] for e in r4["doc"]["events"] if e.get("reaffirms_prior") is True)
            reaffirm_ev = next(e for e in r4["doc"]["events"] if e["id"] == reaffirm_id)
            self.assertNotIn("same_offer_as", reaffirm_ev)

            with self.assertRaises(workspace.WorkspaceError) as cm:
                ck.workspace.edit(
                    "stec",
                    {
                        "revision": rev,
                        "base_sha256": base_sha,
                        "reason": "Attempt deleting standing bid implicitly reaffirmed",
                        "operations": [{"type": "delete", "section": "events", "id": "e5"}],
                    },
                    "tester",
                )
            self.assertIn("e5", str(cm.exception))
            self.assertIn(reaffirm_id, str(cm.exception))

            # Removing the reaffirmation unblocks deleting e5.
            r5 = ck.workspace.edit(
                "stec",
                {
                    "revision": rev,
                    "base_sha256": base_sha,
                    "reason": "Remove reaffirmation then delete standing bid",
                    "operations": [
                        {"type": "delete", "section": "events", "id": reaffirm_id},
                        {"type": "delete", "section": "events", "id": "e5"},
                    ],
                },
                "tester",
            )
            self.assertFalse(any(e["id"] == "e5" for e in r5["doc"]["events"]))


def _fake_run(run_dir: Path, status: dict[str, Any], ledger: bytes | None) -> None:
    """A finished run folder as run_model.py leaves it: metadata, frozen filing, status and the JSON ledger."""
    (run_dir / "input/raw_filing").mkdir(parents=True)
    shutil.copy2(STEC_FILING, run_dir / "input/raw_filing" / STEC_FILING.name)
    metadata = {
        "filing_name": STEC_FILING.name,
        "filing_sha256": _sha256_bytes(STEC_FILING.read_bytes()),
        "model": "gemini-4-neon",
        "effort": "xhigh",
        "instruction_sha256": "0" * 64,
    }
    (run_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    if ledger is not None:
        (run_dir / "extraction").mkdir()
        (run_dir / "extraction/stec.json").write_bytes(ledger)


class RepairFallbackContracts(unittest.TestCase):
    def test_worker_imports_pass1_when_repair_pass_fails(self) -> None:
        pass1_bytes = workspace.render_json(_build_stec_json_ledger())
        cases = {
            "failed_run": ({"state": "failed", "failure_reason": "provider_error", "error": "boom", "usage": {"cost_usd": 0.5}}, None, 0),
            "unreadable_json": ({"state": "completed", "json_valid": True}, b"{not json", 0),
            "cancelled": ({"state": "cancelled"}, None, 1),
        }
        with tempfile.TemporaryDirectory(prefix="sec-repair-") as tmp:
            repo = _make_temp_repo_copy(Path(tmp))
            w = worker.Worker(repo)
            for n, (case, (repair_status, repair_ledger, cancel)) in enumerate(cases.items()):
                job_id = f"{n:08d}" + "f" * 24
                pass1_dir = repo / "_dev/runs" / f"cockpit-{job_id}"
                repair_dir = repo / "_dev/runs" / f"cockpit-{job_id}-repair"
                started = "2026-12-01T10:00:00+00:00"
                _fake_run(pass1_dir, {"state": "completed", "json_valid": True, "started_at": started, "usage": {"cost_usd": 1.0}}, pass1_bytes)
                _fake_run(repair_dir, repair_status, repair_ledger)
                params = {
                    "effort": "xhigh",
                    "repaired": True,
                    "repair_pass1": {"run_dir": str(pass1_dir), "usage": {"cost_usd": 1.0}, "pass1_errors": 2, "started_at": started},
                }
                conn = w.connect()
                conn.execute(
                    "INSERT INTO jobs (id, kind, slug, actor, created_at, state, params, cancel_requested, run_dir, started_at) "
                    "VALUES (?, 'extract', 'stec', 'austin', ?, 'running', ?, ?, ?, ?)",
                    (job_id, started, json.dumps(params), cancel, str(repair_dir), started),
                )
                conn.commit()
                conn.close()

                w.finish(w.job(job_id))
                job = w.job(job_id)
                self.assertFalse(pass1_dir.exists() or repair_dir.exists(), case)
                if case == "cancelled":
                    self.assertEqual((job["state"], job["version_id"]), ("cancelled", None))
                    continue
                self.assertEqual(job["state"], "completed", case)
                result = json.loads(job["result"])
                self.assertEqual(result["repair_failed"]["reason"], "provider_error" if case == "failed_run" else "invalid_output")
                version_dir = repo / "_dev/cockpit/state/versions/stec" / job["version_id"]
                self.assertEqual((version_dir / "stec.json").read_bytes(), pass1_bytes, case)
                check = json.loads((version_dir / "check.json").read_text(encoding="utf-8"))
                self.assertEqual(check["repair_failed"], result["repair_failed"])
                self.assertFalse(check["repaired"])
                self.assertEqual(check["pass1_errors"], check["errors"])
                if case == "failed_run":
                    self.assertEqual(result["usage"]["cost_usd"], 1.5)
            conn = w.connect()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 2)
            conn.close()

    def test_sweep_keeps_staged_pass1_when_repair_hits_usage_limit(self) -> None:
        pass1_bytes = workspace.render_json(_build_stec_json_ledger())
        cell = {"id": "stec-neon", "arm": "a", "deal": "stec", "filing": STEC_FILING.name, "provider": "agy",
                "model": "gemini-4-neon", "effort": "xhigh", "timeout_minutes": 30}
        with tempfile.TemporaryDirectory(prefix="sec-sweep-repair-") as tmp:
            packet, runs_dir = Path(tmp) / "packet", Path(tmp) / "runs"
            pass1_dir, repair_dir = runs_dir / cell["id"], runs_dir / f"{cell['id']}-repair"
            _fake_run(pass1_dir, {"state": "completed", "json_valid": True}, pass1_bytes)
            _fake_run(repair_dir, {"state": "failed", "failure_reason": "usage_limit",
                                   "usage_limit_resets_at": "2099-01-01T00:00:00+00:00"}, None)
            receipt = effort_sweep.record(cell, repair_dir, packet, {"runner_sha256": "x"}, pass1_run_dir=pass1_dir)
            self.assertEqual((receipt["state"], receipt["failure_reason"]), ("completed", None))
            self.assertTrue(receipt["repair"]["fallback_to_pass1"])
            self.assertFalse(receipt["repair"]["repaired"])
            self.assertEqual(receipt["repair"]["repair_failure_reason"], "usage_limit")
            staged = packet / "runs" / cell["id"] / "extraction/stec.json"
            self.assertEqual(staged.read_bytes(), pass1_bytes)

            self.assertEqual(effort_sweep.retry_failed(packet, runs_dir), {})
            self.assertTrue(staged.is_file())
            self.assertFalse((packet / "retried").exists() or (runs_dir / "retried").exists())


class BaseScopedTraceContracts(unittest.TestCase):
    """Comments, edit credit and new ids stay with the base they were made on."""

    def _two_bases(self, tmp: Path) -> data.Cockpit:
        doc_a = _build_stec_json_ledger()
        repo = _make_temp_repo_copy(tmp, stec_doc=doc_a)
        doc_b = copy.deepcopy(doc_a)
        doc_b["parties"][0].update(name="Another Buyer", bidder_type="financial", ownership="private")
        doc_b["deal"]["acquirer_type_note"] = "Financial sponsor"
        seed_b = workspace.render_json(doc_b)
        (repo / "_dev/seed_versions/stec-v2.json").write_bytes(seed_b)
        catalog = json.loads((repo / "_dev/cockpit/catalog.json").read_text(encoding="utf-8"))
        versions = catalog["deals"]["stec"]["versions"]
        versions.append({**versions[0], "id": "v2", "label": "Second run", "path": "_dev/seed_versions/stec-v2.json",
                         "sha256": _sha256_bytes(seed_b)})
        (repo / "_dev/cockpit/catalog.json").write_text(json.dumps(catalog), encoding="utf-8", newline="\n")
        return data.Cockpit(repo)

    @staticmethod
    def _save(ck: data.Cockpit, operations: list[dict[str, Any]]) -> dict[str, Any]:
        ws = ck.workspace
        conn = ws.readonly_connection()
        try:
            _, row, base = ws._state("stec", ws.item("stec"), conn)
        finally:
            if conn:
                conn.close()
        request = {"revision": row["revision"] if row else 0, "base_sha256": base["sha256"], "reason": "test", "operations": operations}
        return ws.edit("stec", request, "austin")

    def test_row_threads_and_counts_stay_on_their_base(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-threads-") as tmp:
            ck = self._two_bases(Path(tmp))
            for target in ({"kind": "row", "sheet": "parties", "uid": "b1"}, {"kind": "deal"}):
                ck.trace.comment("stec", {"action": "create", "target": target, "body": "Check this."}, "austin")
            self._save(ck, [{"type": "update", "section": "parties", "id": "b2", "values": {"note": "Edited on base A."}}])
            self.assertEqual(ck.workspace.rebase_preview("stec", "v2")["stops_applying"]["row_threads"]["total"], 1)
            self._save(ck, [{"type": "rebase", "target_version": "v2"}])

            threads = {t["target"]["kind"]: t for t in ck.trace.comments("stec")["threads"]}
            self.assertTrue(threads["row"]["target_missing"])
            self.assertEqual(threads["row"]["target_context"], "on an earlier base (revision 1)")
            self.assertFalse(threads["deal"]["target_missing"])
            counts = ck.trace.deal_extras("stec", "austin")["thread_counts"]
            self.assertEqual(counts.get("b1", {"open": 0, "resolved": 0}), {"open": 0, "resolved": 0})
            self.assertEqual(counts["deal"], {"open": 1, "resolved": 0})
            self.assertEqual(ck.workspace.rebase_preview("stec", "v1")["stops_applying"]["row_threads"]["total"], 0)

    def test_field_authors_reset_at_rebase(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-authors-") as tmp:
            ck = self._two_bases(Path(tmp))
            self._save(ck, [{"type": "update", "section": "events", "id": "e3", "values": {"note": "Edited on base A."}}])
            self.assertIn("note", ck.trace.deal_extras("stec", "austin")["field_authors"]["e3"])
            self._save(ck, [{"type": "rebase", "target_version": "v2"}])
            self.assertNotIn("e3", ck.trace.deal_extras("stec", "austin")["field_authors"])

    def test_new_ids_are_never_reused_on_a_base(self) -> None:
        event = {"process_id": "p1", "stage": "pre", "party_id": "target", "event_type": "target_sale_decision", "date": "2013-01-02"}

        def ids(payload: dict[str, Any], section: str) -> list[str]:
            return [record["id"] for record in payload["doc"][section]]

        with tempfile.TemporaryDirectory(prefix="sec-ids-") as tmp:
            ck = self._two_bases(Path(tmp))
            self._save(ck, [{"type": "delete", "section": "events", "id": "e7"}])
            saved = self._save(ck, [{"type": "insert", "section": "events", "client_id": "new-a", "values": event}])
            self.assertIn("e8", ids(saved, "events"))
            self.assertNotIn("e7", ids(saved, "events"))
            saved = self._save(ck, [
                {"type": "delete", "section": "events", "id": "e8"},
                {"type": "insert", "section": "events", "client_id": "new-b", "values": event},
            ])
            self.assertEqual(ids(saved, "events")[-1], "e9")
            saved = self._save(ck, [
                {"type": "insert", "section": "parties", "client_id": "new-x", "values": {"name": "Starboard", "role": "activist"}},
                {"type": "insert", "section": "events", "client_id": "new-y", "values": {**event, "party_id": "new-x"}},
            ])
            prefix = spec.PARTY_ROLE_PREFIXES["activist"]
            self.assertEqual(ids(saved, "parties")[-1], f"{prefix}1")
            self.assertEqual(saved["doc"]["events"][-1], {**event, "id": "e10", "party_id": f"{prefix}1"})

    def test_pre_migration_threads_table_without_base_id_reads_and_migrates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sec-migrate-") as tmp:
            ck = self._two_bases(Path(tmp))
            db_path = ck.workspace.db_path
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE threads (id TEXT PRIMARY KEY, slug TEXT NOT NULL, "
                    "target_kind TEXT NOT NULL CHECK (target_kind IN ('deal','row')), "
                    "target_sheet TEXT, target_uid TEXT, target_label TEXT NOT NULL, "
                    "created_by TEXT NOT NULL, created_at TEXT NOT NULL, resolved_by TEXT, resolved_at TEXT)"
                )
                conn.execute(
                    "CREATE TABLE comments (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, parent_id TEXT, "
                    "actor TEXT NOT NULL, at TEXT NOT NULL, body TEXT NOT NULL, edited_at TEXT, deleted_by TEXT, deleted_at TEXT)"
                )
                conn.execute("CREATE TABLE comment_edits (comment_id TEXT NOT NULL, at TEXT NOT NULL, previous_body TEXT NOT NULL)")
                conn.execute(
                    "INSERT INTO threads VALUES ('t-deal', 'stec', 'deal', NULL, NULL, 'Deal', 'austin', '2026-12-01T00:00:00+00:00', NULL, NULL)"
                )
                conn.execute(
                    "INSERT INTO threads VALUES ('t-row', 'stec', 'row', 'parties', 'b1', 'Party B1', 'austin', '2026-12-01T00:00:00+00:00', NULL, NULL)"
                )
                conn.commit()
            finally:
                conn.close()

            # Read-only endpoints must succeed before any write migrates threads.base_id.
            extras = ck.trace.deal_extras("stec", "austin")
            self.assertEqual(extras["thread_counts"], {"deal": {"open": 1, "resolved": 0}})
            threads = {t["id"]: t for t in ck.trace.comments("stec")["threads"]}
            self.assertFalse(threads["t-deal"]["target_missing"])
            self.assertTrue(threads["t-row"]["target_missing"])
            self.assertEqual(ck.workspace.rebase_preview("stec", "v2")["stops_applying"]["row_threads"]["total"], 0)

            # First write migrates threads.base_id and scopes new row threads to the active base.
            ck.trace.comment("stec", {"action": "create", "target": {"kind": "row", "sheet": "parties", "uid": "b1"}, "body": "Fresh note."}, "austin")
            extras_after = ck.trace.deal_extras("stec", "austin")
            self.assertEqual(extras_after["thread_counts"]["b1"], {"open": 1, "resolved": 0})
            self.assertEqual(ck.workspace.rebase_preview("stec", "v2")["stops_applying"]["row_threads"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
