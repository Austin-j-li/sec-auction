#!/usr/bin/env python3
"""Cockpit worker for sign-ins, filing lookups, blind extraction and Ask Astra.

Runs as `ledger-worker.service`. It polls the jobs table in the workspace database,
fetches filings from EDGAR for "add deal" lookups (one at a time, at SEC's pace),
starts `run_model.py` for queued extractions with the
chosen engine, the frozen instruction text and the starting user's own credential, validates
each finished JSON ledger outside the sandbox (running at most one automatic mechanical repair
pass when validation reports errors), derives audit flags, and imports it as an immutable version.
Ask Astra gets a separate review folder. Its proposed edits require a human decision.
Review and extraction jobs share the concurrency limits in runs.CAPS.
Claude connect jobs drive `claude setup-token` in a pseudo-terminal. ChatGPT connect jobs drive
`codex login --device-auth`, and the worker refreshes a login when a queued run needs it.
Runner processes live in their own session, so they survive a worker restart; a
restarted worker reattaches to them by pid.

    python3 _dev/tools/cockpit/worker.py            # run forever
    python3 _dev/tools/cockpit/worker.py --once     # one pass
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import select
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

if os.name != "nt":
    import fcntl
    import pty
    import termios
else:
    fcntl = pty = termios = None  # type: ignore[assignment]

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import fetch_filing  # noqa: E402
import models  # noqa: E402
from cockpit import ask, data, runs, trace  # noqa: E402
from cockpit.workspace import _now  # noqa: E402
from ledger import derive, normalize, spec, store, validate  # noqa: E402
from sandbox import run_model  # noqa: E402

REPO = HERE.parents[2]
RUNNER = Path(os.environ.get("COCKPIT_RUNNER") or HERE.parent / "sandbox/run_model.py")
CLAUDE = os.environ.get("COCKPIT_CLAUDE_BIN") or shutil.which("claude") or "claude"
CODEX = os.environ.get("COCKPIT_CODEX_BIN") or shutil.which("codex") or "codex"
AGY = os.environ.get("COCKPIT_AGY_BIN") or shutil.which("agy") or "agy"
LINK_RE = re.compile(r"https://claude\.com/cai/oauth/authorize\S+")
AGY_LINK_RE = re.compile(r"https://accounts\.google\.com/o/oauth2/auth\S+")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Za-z0-9]|\x1b[=>]")
CLAUDE_ERROR_RE = re.compile(r"(OAuth error:.*?)(?:Press Enter|$)", re.S)
CONNECT_TIMEOUT = 10 * 60
CHATGPT_CONNECT_TIMEOUT = 15 * 60
AGY_CONNECT_TIMEOUT = 10 * 60
DEVICE_LINK_RE = re.compile(r"https://auth\.openai\.com/\S+")
DEVICE_CODE_RE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,6}\b")
# A sandboxed run cannot write back a refreshed Codex login, so the runner refuses one within
# 7 hours of expiry. A queued run can request a refresh outside the sandbox.
RUN_MARGIN_HOURS = run_model.CODEX_TOKEN_MARGIN_HOURS
REFRESH_INTERVAL = 3600
REFRESH_COMMAND = ["exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-m", models.default_model("sol"),
                   "-c", 'model_reasoning_effort="low"', "Reply with OK."]
TERMINAL = {"completed", "failed", "timed_out", "cancelled"}
USAGE_LIMIT_BACKOFF_SECONDS = 900
USAGE_LIMIT_MAX_BACKOFF = 14400
USAGE_LIMIT_PAD_SECONDS = 30
USAGE_LIMIT_MAX_RETRIES = 6


def log(message: str) -> None:
    print(f"{_now()} {message}", flush=True)


def engine_of(params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Only dispatch the engine and model the researcher selected."""
    ident = params.get("engine")
    engine = runs.ENGINES.get(ident) if isinstance(ident, str) else None
    if (not engine or any(params.get(key) != engine[key] for key in ("provider", "model", "account"))
            or params.get("effort") not in engine["efforts"]):
        raise ValueError("The requested engine or effort changed. Select an engine and queue a new run.")
    return ident, engine


def verify_request(slug: str, params: dict[str, Any], folder: Path, *, repair: bool, completed: bool = False) -> dict:
    """Use the same dispatch contract for both passes and for jobs that survived a restart."""
    _, engine = engine_of(params)
    guide = params["instruction"]
    metadata = run_model.verify_pass(folder, {
        "provider": engine["provider"], "model": engine["model"], "effort": params["effort"],
        "service_tier": params.get("service_tier"), "timeout_seconds": params["timeout_minutes"] * 60,
        "deal": slug, "filing_sha256": params["filing_sha256"], "mode": "repair" if repair else "extract",
        "date_filed": params.get("date_filed"),
        "instruction_version": guide["version"], "instruction_sha256": guide["sha256"],
        "schema_version": params["schema_version"], "schema_sha256": params["schema_sha256"],
    }, completed=completed)
    if completed and any(run_model.audit_events(folder / "events.jsonl").values()):
        raise ValueError("The provider log contains an external lookup or delegation. Inspect the run before use.")
    return metadata


def _merge_usage(u1: Any, u2: Any) -> dict[str, Any] | None:
    if not isinstance(u1, dict) and not isinstance(u2, dict):
        return None
    if not isinstance(u1, dict):
        return dict(u2)
    if not isinstance(u2, dict):
        return dict(u1)
    merged: dict[str, Any] = {}
    t1 = u1.get("tokens") if isinstance(u1.get("tokens"), dict) else {}
    t2 = u2.get("tokens") if isinstance(u2.get("tokens"), dict) else {}
    if t1 or t2:
        tokens: dict[str, Any] = {}
        for key in t1.keys() | t2.keys():
            v1, v2 = t1.get(key), t2.get(key)
            if isinstance(v1, (int, float)) and isinstance(v2, (int, float)):
                tokens[key] = v1 + v2
            elif v2 is not None:
                tokens[key] = v2
            elif v1 is not None:
                tokens[key] = v1
        merged["tokens"] = tokens
    c1, c2 = u1.get("cost_usd"), u2.get("cost_usd")
    if isinstance(c1, (int, float)) and isinstance(c2, (int, float)):
        merged["cost_usd"] = round(float(c1) + float(c2), 6)
    elif isinstance(c2, (int, float)):
        merged["cost_usd"] = c2
    elif isinstance(c1, (int, float)):
        merged["cost_usd"] = c1
    return merged or None


def alive(pid: int | None, run_dir: str | None) -> bool:
    """True while `pid` is still this job's runner. After a reboot the pid may belong to something else."""
    if not pid:
        return False
    try:
        if Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] == "Z":
            return False  # a zombie child counts as finished
        command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return bool(run_dir) and run_dir.encode() in command


class Worker:
    def __init__(self, repo: Path = REPO):
        self.cockpit = data.Cockpit(repo)
        self.workspace = self.cockpit.workspace
        self.repo = repo
        self.children: dict[str, subprocess.Popen] = {}
        self.signalled: set[str] = set()
        self.connects: dict[str, threading.Thread] = {}
        self.lookup_lock = threading.Lock()
        self.pruned = 0.0
        # ChatGPT login refreshes, per user: the running thread and the last attempt's time.
        self.refreshing: dict[str, threading.Thread] = {}
        self.refreshed: dict[str, float] = {}
        # Usage-limit cooldowns, per (actor, account): epoch seconds until next eligible launch, and strike count.
        self.cooldowns: dict[tuple[str, str], float] = {}
        self.limit_strikes: dict[tuple[str, str], int] = {}

    def in_cooldown(self, actor: str, account: str, now: float | None = None) -> bool:
        return (time.time() if now is None else now) < self.cooldowns.get((actor, account), 0.0)

    def note_usage_limit(self, actor: str, account: str, resets_at: str | None, now: float | None = None) -> float:
        """Record a cooldown for (actor, account): honor explicit resets_at or use exponential fallback backoff."""
        current = time.time() if now is None else now
        until = None
        if isinstance(resets_at, str) and resets_at.strip():
            try:
                parsed = dt.datetime.fromisoformat(resets_at.strip().replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.timezone.utc)
                candidate = parsed.timestamp() + USAGE_LIMIT_PAD_SECONDS
                if candidate > current:
                    until = candidate
            except ValueError:
                pass
        if until is None:
            strikes = self.limit_strikes.get((actor, account), 0) + 1
            self.limit_strikes[(actor, account)] = strikes
            wait = min(USAGE_LIMIT_MAX_BACKOFF, USAGE_LIMIT_BACKOFF_SECONDS * (2 ** (strikes - 1)))
            until = current + wait
        self.cooldowns[(actor, account)] = max(self.cooldowns.get((actor, account), 0.0), until)
        return self.cooldowns[(actor, account)]

    # ---- database helpers -------------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        conn = self.workspace._connect(write=True)
        assert conn is not None
        return conn

    def update(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        conn = self.connect()
        try:
            conn.execute(f"UPDATE jobs SET {', '.join(f'{key}=?' for key in fields)} WHERE id=?", (*fields.values(), job_id))
            conn.commit()
        finally:
            conn.close()

    def jobs(self, where: str, params: tuple = ()) -> list[sqlite3.Row]:
        conn = self.connect()
        try:
            return conn.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY created_at, rowid", params).fetchall()
        finally:
            conn.close()

    def job(self, job_id: str) -> sqlite3.Row:
        return self.jobs("id=?", (job_id,))[0]

    # ---- main loop ----------------------------------------------------------------

    def recover(self) -> None:
        """After a restart: jobs cut off between steps are finished or failed."""
        for job in self.jobs("kind='ask' AND state='running'"):
            # Ask uses bwrap --die-with-parent. Never attach to (or signal) a potentially reused pid.
            self.update(job["id"], state="cancelled" if job["cancel_requested"] else "failed", pid=None,
                        error=None if job["cancel_requested"] else "The worker restarted. Send the question again.",
                        ended_at=_now())
        for job in self.jobs("kind='extract' AND state IN ('preparing')"):
            self.fail(job, "worker_restart", "The worker restarted while preparing this run.")
        for job in self.jobs("kind='extract' AND state IN ('checking','importing')"):
            self.guarded(job, self.finish)
        for job in self.jobs("kind='connect_claude' AND (state IN ('waiting_for_code','completing') OR (state='queued' AND started_at IS NOT NULL))"):
            self.update(job["id"], state="failed", input=None, error="Interrupted by a server restart; connect again.", ended_at=_now())
        for job in self.jobs("kind='connect_chatgpt' AND (state='waiting_for_approval' OR (state='queued' AND started_at IS NOT NULL))"):
            self.update(job["id"], state="failed", error="Interrupted by a server restart; connect again.", ended_at=_now())
        for job in self.jobs("kind='connect_antigravity' AND (state IN ('waiting_for_code','completing') OR (state='queued' AND started_at IS NOT NULL))"):
            self.update(job["id"], state="failed", input=None, error="Interrupted by a server restart; connect again.", ended_at=_now())
        for job in self.jobs("kind='lookup' AND (state='running' OR (state='queued' AND started_at IS NOT NULL))"):
            self.update(job["id"], state="failed", error="Interrupted by a server restart; look the filing up again.", ended_at=_now())
        for job in self.jobs("kind='extract' AND state='queued' AND result IS NOT NULL"):
            requeued = (json.loads(job["result"]) or {}).get("requeued_until")
            if isinstance(requeued, str):
                try:
                    until = dt.datetime.fromisoformat(requeued.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    continue
                if until > time.time():
                    account = runs.job_account(json.loads(job["params"]))
                    key = (job["actor"], account)
                    self.cooldowns[key] = max(self.cooldowns.get(key, 0.0), until)

    def guarded(self, job: sqlite3.Row, step) -> Any:
        """Run one job's step; an unexpected error fails that job instead of stopping every later job."""
        try:
            return step(job)
        except Exception as exc:  # noqa: BLE001
            log(f"extraction {job['id']}: {step.__name__} failed: {type(exc).__name__}: {exc}")
            current = self.job(job["id"])
            if current["state"] in TERMINAL:
                return False
            self.keep_receipts(current, Path(current["run_dir"]) if current["run_dir"] else None)
            self.fail(current, "worker_error", f"{type(exc).__name__}: {exc}"[:500])
            return False

    def tick(self) -> None:
        for job in self.jobs("kind='extract' AND state='running'"):
            child = self.children.get(job["id"])
            finished = child.poll() is not None if child else not alive(job["pid"], job["run_dir"])
            if job["cancel_requested"] and not finished and job["id"] not in self.signalled:
                try:
                    os.kill(job["pid"], signal.SIGTERM)
                except ProcessLookupError:
                    pass
                self.signalled.add(job["id"])
            if finished:
                self.children.pop(job["id"], None)
                self.guarded(job, self.finish)
        for job in self.jobs("kind='extract' AND state='queued' AND cancel_requested=1"):
            self.update(job["id"], state="cancelled", failure_reason="cancelled", ended_at=_now())
            self.activity(job, "extraction_failed", "Extraction cancelled before it started")
        running = self.jobs("kind IN ('extract','ask') AND state='running'")
        ask.dispatch(self, running)
        schema_sha = spec.schema_sha256()
        for job in self.jobs("kind='extract' AND state='queued' AND cancel_requested=0"):
            params = json.loads(job["params"])
            try:
                account = engine_of(params)[1]["account"]
                if (params.get("schema_version") != spec.SCHEMA_VERSION or params.get("schema_sha256") != schema_sha
                        or (params.get("instruction") or {}).get("version") != spec.INSTRUCTION_VERSION
                        or not params.get("filing_sha256") or not spec.parse_iso_date(params.get("date_filed"))):
                    raise ValueError("These inputs predate the current schema. Queue a new run.")
            except ValueError as exc:
                self.fail(job, "stale_request", str(exc))
                continue
            if self.in_cooldown(job["actor"], account):
                continue
            mine = sum(
                1 for other in running
                if other["actor"] == job["actor"]
                and runs.job_account(json.loads(other["params"])) == account
            )
            if len(running) >= runs.CAPS["total"] or mine >= runs.CAPS["per_user"]:
                continue
            if account == "chatgpt" and not self.chatgpt_ready(job):
                continue
            if self.guarded(job, self.start):
                running = self.jobs("kind IN ('extract','ask') AND state='running'")
        for job in self.jobs("kind='connect_claude' AND state='queued' AND started_at IS NULL"):
            if job["cancel_requested"]:
                self.update(job["id"], state="cancelled", ended_at=_now())
                continue
            thread = threading.Thread(target=self.sign_in, args=(job["id"], job["actor"]), daemon=True)
            self.update(job["id"], started_at=_now())
            self.connects[job["id"]] = thread
            thread.start()
        for job in self.jobs("kind='connect_chatgpt' AND state='queued' AND started_at IS NULL"):
            if job["cancel_requested"]:
                self.update(job["id"], state="cancelled", ended_at=_now())
                continue
            self.update(job["id"], started_at=_now())
            threading.Thread(target=self.chatgpt_sign_in, args=(job["id"], job["actor"]), daemon=True).start()
        for job in self.jobs("kind='connect_antigravity' AND state='queued' AND started_at IS NULL"):
            if job["cancel_requested"]:
                self.update(job["id"], state="cancelled", ended_at=_now())
                continue
            self.update(job["id"], started_at=_now())
            threading.Thread(target=self.antigravity_sign_in, args=(job["id"], job["actor"]), daemon=True).start()
        for job in self.jobs("kind='lookup' AND state='queued' AND started_at IS NULL"):
            self.update(job["id"], started_at=_now())
            threading.Thread(target=self.lookup, args=(job["id"],), daemon=True).start()
        if time.monotonic() - self.pruned > 3600:
            self.pruned = time.monotonic()
            self.cockpit.deals.prune_lookups()

    # ---- add-deal lookups -----------------------------------------------------------

    def lookup(self, job_id: str) -> None:
        """Fetch one filing's submission from EDGAR and describe it. Lookups run one at a time."""
        with self.lookup_lock:
            self.update(job_id, state="running")
            job = self.job(job_id)
            try:
                result = self.cockpit.deals.run_lookup(job)
            except fetch_filing.FetchError as exc:
                self.update(job_id, state="failed", error=str(exc)[:500], ended_at=_now())
                log(f"lookup {job_id} failed: {exc}")
            except Exception as exc:  # noqa: BLE001 - report every lookup failure to the page
                self.update(job_id, state="failed", error=f"{type(exc).__name__}: {exc}"[:500], ended_at=_now())
                log(f"lookup {job_id} failed: {type(exc).__name__}: {exc}")
            else:
                self.update(job_id, state="completed", result=json.dumps(result), ended_at=_now())
                log(f"lookup {job_id} by {job['actor']}: {len(result['documents'])} documents from {result['source_url']}")

    # ---- extraction ---------------------------------------------------------------

    @staticmethod
    def _credentials_for(actor: str, engine: dict[str, Any]) -> tuple[dict[str, str], bool]:
        if engine["account"] == "claude":
            credential = runs.token_path(actor)
            return {**os.environ, "SEC_CLAUDE_OAUTH_TOKEN_FILE": str(credential)}, credential.is_file()
        if engine["account"] == "antigravity":
            credential = runs.antigravity_token_path(actor)
            return {**os.environ, "SEC_AGY_AUTH_FILE": str(credential)}, runs.antigravity_login(credential) is not None
        credential = runs.codex_home(actor) / "auth.json"
        return {**os.environ, "SEC_CODEX_AUTH_FILE": str(credential)}, credential.is_file()

    def _prepare_json_run(
        self,
        *,
        engine: dict[str, Any],
        params: dict[str, Any],
        slug: str,
        filing: Path,
        instruction: Path,
        run_dir: Path,
        repair_from: Path | None = None,
        report_path: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        tier_args = ["--service-tier", params.get("service_tier") or "standard"] if engine["provider"] == "sol" else []
        repair_args: list[str] = []
        if repair_from is not None and report_path is not None:
            repair_args = ["--repair-from", str(repair_from), "--report", str(report_path)]
        with tempfile.TemporaryDirectory(prefix="cockpit-schema-") as tmp_dir:
            schema_file = spec.write_schema_file(Path(tmp_dir) / "schema.json")
            return subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "prepare",
                    "--provider",
                    engine["provider"],
                    "--run-dir",
                    str(run_dir),
                    "--deal",
                    slug,
                    "--filing",
                    filing.name,
                    "--filing-dir",
                    str(filing.parent),
                    *(["--date-filed", params["date_filed"]] if params.get("date_filed") else []),
                    "--output-format",
                    "json",
                    "--schema-file",
                    str(schema_file),
                    "--model",
                    engine["model"],
                    "--effort",
                    params["effort"],
                    "--timeout-minutes",
                    str(params["timeout_minutes"]),
                    "--instruction",
                    str(instruction),
                    *tier_args,
                    *repair_args,
                ],
                cwd=self.repo,
                capture_output=True,
                text=True,
            )

    def start(self, job: sqlite3.Row) -> bool:
        params = json.loads(job["params"])
        _, engine = engine_of(params)
        environment, has_cred = self._credentials_for(job["actor"], engine)
        if not has_cred:
            account_name = {"claude": "Claude", "chatgpt": "ChatGPT", "antigravity": "Antigravity"}[engine["account"]]
            self.fail(job, "not_connected", f"No {account_name} account is connected for this user.")
            return False
        try:
            _, filing, entry = self.cockpit.resolve(job["slug"])
        except data.DealNotFound:
            self.fail(job, "unknown_deal", "The deal's filing is not available.")
            return False
        if (not filing.is_file() or entry.get("sha256") != params["filing_sha256"]
                or validate.assigned_filing_date(filing, entry.get("date_filed"), deal=job["slug"]) != params.get("date_filed")
                or hashlib.sha256(filing.read_bytes()).hexdigest() != params["filing_sha256"]):
            self.fail(job, "filing_corrupt", "The SEC filing or its date differs from the assignment.")
            return False
        frozen = params.get("instruction")
        if frozen:
            instruction = self.cockpit.instructions.path(frozen["sha256"])
            if not instruction.is_file() or hashlib.sha256(instruction.read_bytes()).hexdigest() != frozen["sha256"]:
                self.fail(job, "instruction_missing", f"The stored instruction {frozen['sha256'][:7]} is missing or altered.")
                return False
        else:
            self.fail(job, "instruction_missing", "The job names no instruction version.")
            return False
        run_dir = self.repo / "_dev/runs" / f"cockpit-{job['id']}"
        conn = self.connect()
        try:
            claimed = conn.execute(
                "UPDATE jobs SET state='preparing', started_at=?, run_dir=?, failure_reason=NULL, error=NULL "
                "WHERE id=? AND state='queued' AND cancel_requested=0",
                (_now(), str(run_dir), job["id"]),
            ).rowcount
            conn.commit()
        finally:
            conn.close()
        if not claimed:
            return False
        prepare = self._prepare_json_run(
            engine=engine,
            params=params,
            slug=job["slug"],
            filing=filing,
            instruction=instruction,
            run_dir=run_dir,
        )
        if prepare.returncode != 0:
            self.fail(self.job(job["id"]), "prepare_failed", (prepare.stderr or prepare.stdout).strip()[-500:])
            return False
        return self._launch_prepared(job["id"], environment)

    def _launch_prepared(self, job_id: str, environment: dict[str, str]) -> bool:
        """Use the stored request for both passes. Honor a cancellation during preparation."""
        job = self.job(job_id)
        if job["cancel_requested"]:
            self.finish(job)
            return False
        run_dir = Path(job["run_dir"])
        params = json.loads(job["params"])
        metadata = verify_request(job["slug"], params, run_dir, repair=bool(params.get("repaired")))
        with (run_dir / "cockpit-worker.log").open("ab") as output:
            child = subprocess.Popen(
                [sys.executable, str(RUNNER), "worker", "--provider", metadata["provider"], "--run-dir", str(run_dir)],
                cwd=self.repo,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                start_new_session=True,
                close_fds=True,
            )
        self.children[job["id"]] = child
        self.update(job["id"], state="running", pid=child.pid)
        log(f"started {metadata['mode']} {job_id} for {job['slug']} by {job['actor']} (pid {child.pid})")
        return True

    def _start_repair(
        self,
        job: sqlite3.Row,
        params: dict[str, Any],
        pass1_dir: Path,
        ledger_json: Path,
        mech_errors_path: Path,
        pass1_result: dict[str, Any],
        pass1_status: dict[str, Any],
        pass1_errors: int,
    ) -> bool:
        """Launch one bounded mechanical repair pass (--repair-from) when Pass 1 has validation errors."""
        _, engine = engine_of(params)
        environment, has_cred = self._credentials_for(job["actor"], engine)
        if not has_cred:
            return False
        _, filing, entry = self.cockpit.resolve(job["slug"])
        if (entry.get("sha256") != params["filing_sha256"]
                or validate.assigned_filing_date(filing, entry.get("date_filed"), deal=job["slug"]) != params.get("date_filed")):
            raise ValueError("The manifest changed after the first pass.")
        instruction = self.cockpit.instructions.path(params["instruction"]["sha256"])
        repair_dir = self.repo / "_dev/runs" / f"cockpit-{job['id']}-repair"
        if repair_dir.exists():
            raise ValueError("A repair already exists for this job. Its files were kept for review.")
        prepare = self._prepare_json_run(
            engine=engine,
            params=params,
            slug=job["slug"],
            filing=filing,
            instruction=instruction,
            run_dir=repair_dir,
            repair_from=ledger_json,
            report_path=mech_errors_path,
        )
        if prepare.returncode != 0:
            log(f"extraction {job['id']}: repair prepare failed: {(prepare.stderr or prepare.stdout).strip()[-300:]}")
            shutil.rmtree(repair_dir, ignore_errors=True)
            return False
        next_params = {
            **params,
            "repaired": True,
            "repair_pass1": {
                "run_dir": str(pass1_dir),
                "elapsed_seconds": pass1_result.get("elapsed_seconds"),
                "usage": pass1_result.get("usage"),
                "continuations": pass1_result.get("continuations", 0),
                "pass1_errors": pass1_errors,
                "started_at": pass1_status.get("started_at") or job["started_at"],
            },
        }
        self.update(job["id"], state="preparing", pid=None, run_dir=str(repair_dir), params=json.dumps(next_params))
        self._launch_prepared(job["id"], environment)
        return True

    def finish(self, job: sqlite3.Row) -> None:
        params = json.loads(job["params"])
        repaired = bool(params.get("repaired"))
        pass1 = params.get("repair_pass1") if isinstance(params.get("repair_pass1"), dict) else None
        pass1_dir = Path(pass1["run_dir"]) if pass1 and pass1.get("run_dir") else None
        run_dir = Path(job["run_dir"]) if job["run_dir"] else None
        status_path = run_dir / "status.json" if run_dir else None
        status = json.loads(status_path.read_text()) if status_path and status_path.is_file() else {}
        if status.get("plan_usage") and runs.job_account(params) == "claude":
            self.plan_usage(job["actor"], status["plan_usage"])
        result = {
            key: status.get(key)
            for key in ("usage", "plan_usage", "continuations", "elapsed_seconds", "usage_limit_resets_at", "usage_limit_message")
            if status.get(key) is not None
        }
        if pass1:
            if isinstance(pass1.get("elapsed_seconds"), (int, float)):
                result["elapsed_seconds"] = round(float(pass1["elapsed_seconds"]) + float(result.get("elapsed_seconds") or 0), 3)
            merged_usage = _merge_usage(pass1.get("usage"), result.get("usage"))
            if merged_usage is not None:
                result["usage"] = merged_usage
            result["continuations"] = int(pass1.get("continuations") or 0) + int(result.get("continuations") or 0)
        state = status.get("state")
        if state != "completed" or job["cancel_requested"] or params.get("repair_failed"):
            reason = status.get("failure_reason") or ("worker_restart" if state in (None, "running") else state)
            if state in (None, "running"):
                error = "The run stopped without recording an outcome."
            else:
                error = status.get("error")
            final = "cancelled" if job["cancel_requested"] else state if state in ("timed_out", "cancelled") else "failed"
            reason = "cancelled" if final == "cancelled" else reason
            if params.get("repair_failed"):
                reason = "repair_failed"
            self.keep_receipts(job, run_dir)
            if final == "failed" and reason == "usage_limit":
                account = engine_of(params)[1]["account"]
                retries = int(params.get("usage_limit_retries") or 0)
                until = self.note_usage_limit(job["actor"], account, status.get("usage_limit_resets_at"))
                if not repaired and retries < USAGE_LIMIT_MAX_RETRIES:
                    until_iso = dt.datetime.fromtimestamp(until, dt.timezone.utc).isoformat(timespec="seconds")
                    params["usage_limit_retries"] = retries + 1
                    result["requeued_until"] = until_iso
                    self.update(
                        job["id"], state="queued", params=json.dumps(params), pid=None, run_dir=None,
                        started_at=None, ended_at=None, failure_reason="usage_limit",
                        error=f"Hit {account} usage limit; requeued ({retries + 1}/{USAGE_LIMIT_MAX_RETRIES}) after {until_iso}",
                        result=json.dumps(result),
                    )
                    log(f"extraction {job['id']} hit {account} usage limit; cooling down ({job['actor']}, {account}) until {until_iso} and requeuing")
                    return
            self.update(job["id"], state=final, failure_reason=reason, error=error, result=json.dumps(result), ended_at=_now())
            self.activity(job, "extraction_failed", self.describe(job, f"extraction {'cancelled' if final == 'cancelled' else 'failed'} ({reason})"))
            log(f"extraction {job['id']} ended: {final} / {reason}")
            return

        self.update(job["id"], state="checking")
        if run_dir is None:
            raise ValueError("The job has no run directory.")
        ledger_json = run_dir / "extraction" / f"{job['slug']}.json"
        if not self._is_regular_inside(run_dir, ledger_json):
            raise ValueError("The JSON ledger output is missing or is a symbolic link.")
        metadata = verify_request(job["slug"], params, run_dir, repair=repaired, completed=True)
        if repaired:
            if not pass1_dir:
                raise ValueError("The repair has no recorded first pass.")
            verify_request(job["slug"], params, pass1_dir, repair=False, completed=True)
            if run_model.sha256(pass1_dir / "extraction" / ledger_json.name) != metadata["repaired_from_sha256"]:
                raise ValueError("The repair did not start from the recorded first pass.")
        frozen_filing = run_dir / "input" / "raw_filing" / metadata["filing_name"]

        report_path = run_dir / "validation_report.json"
        mech_errors_path = run_dir / "mechanical_errors.json"
        report = validate.validate_file(
            ledger_json,
            filing_path=frozen_filing,
            date_filed=metadata.get("date_filed"),
            report_path=report_path,
            mechanical_errors_path=mech_errors_path,
        )
        if report.error_count:
            if not repaired and self._start_repair(job, params, run_dir, ledger_json, mech_errors_path, result, status, report.error_count):
                return
            self.keep_receipts(job, run_dir)
            self.update(job["id"], result=json.dumps(result))
            self.fail(job, "validation_failed", f"{report.error_count} mechanical errors remain. The original files are kept for review.")
            return

        doc = normalize(json.loads(ledger_json.read_text(encoding="utf-8")))
        if doc.get("deal", {}).get("slug", job["slug"]) != job["slug"]:
            raise ValueError("This ledger belongs to a different deal.")

        derive_error: str | None = None
        block_flags = 0
        high_flags = 0
        try:
            derived = derive.derive_deal(doc, slug=job["slug"])
            blockers = derived.blockers
            block_flags = len(blockers)
            high_flags = sum(flag.get("priority") == "high" and flag not in blockers for flag in derived.audit_flags)
        except (derive.DeriveError, KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
            derive_error = str(exc)
            block_flags = 1

        pass1_errors = int(pass1["pass1_errors"]) if pass1 and "pass1_errors" in pass1 else report.error_count
        checker = {
            "schema_version": metadata["schema_version"],
            "schema_sha256": metadata["schema_sha256"],
            "instruction_version": metadata["instruction_version"],
            "instruction_label": params["instruction"]["label"],
            "served_models": (status.get("provider") or {}).get("served_models") or [],
            "derive_version": derive.DERIVE_VERSION,
            "errors": report.error_count,
            "warnings": report.warning_count,
            "block_flags": block_flags,
            "high_flags": high_flags,
            "repaired": repaired,
            "pass1_errors": pass1_errors,
        }
        check_receipt = {
            **checker,
            "derive_error": derive_error,
            "summary": report.to_dict()["summary"],
            "quote_stats": report.quote_stats.to_dict(),
        }
        (run_dir / "check.json").write_text(json.dumps(check_receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        result["checker"] = checker
        self.update(job["id"], state="importing", result=json.dumps(result))
        started_override = pass1.get("started_at") if pass1 else None
        version_id = self.import_version(job, run_dir, ledger_json, status, checker, started_override=started_override)
        account = engine_of(params)[1]["account"]
        self.limit_strikes.pop((job["actor"], account), None)
        repaired_tag = " (auto-repaired)" if repaired else ""
        block_note = f", {block_flags} hard blocks" if block_flags else ""
        self.activity(
            job,
            "extraction",
            self.describe(job, f"extraction finished{repaired_tag}: {checker['errors']} errors, {checker['warnings']} warnings{block_note}"),
            version_id,
        )
        shutil.rmtree(run_dir, ignore_errors=True)
        if pass1_dir:
            shutil.rmtree(pass1_dir, ignore_errors=True)
        log(f"extraction {job['id']} imported as {version_id}")

    def describe(self, job: sqlite3.Row, what: str) -> str:
        params = json.loads(job["params"])
        instruction = (params.get("instruction") or {}).get("label") or "instruction not recorded"
        label = params.get("engine_label") or params.get("model") or params.get("engine") or "model not recorded"
        return f"{label} · {params.get('effort')} · {instruction} {what}"

    def import_version(
        self,
        job: sqlite3.Row,
        run_dir: Path,
        ledger_json: Path,
        status: dict[str, Any],
        checker: dict[str, Any],
        *,
        started_override: str | None = None,
    ) -> str:
        if not self._is_regular_inside(run_dir, ledger_json):
            raise RuntimeError("the JSON ledger output is not a regular file inside the run directory")
        metadata = json.loads((run_dir / "metadata.json").read_text())
        digest = hashlib.sha256(ledger_json.read_bytes()).hexdigest()
        started_raw = started_override or status.get("started_at") or job["started_at"]
        started = dt.datetime.fromisoformat(started_raw)
        params = json.loads(job["params"])
        engine_id, engine = engine_of(params)
        version_id = f"{engine_id}-{metadata['effort']}-{started:%Y%m%d-%H%M}-{job['id']}"
        destination = self.repo / "_dev/cockpit/state/versions" / job["slug"] / version_id
        frozen = params["instruction"]
        if frozen["sha256"] != metadata["instruction_sha256"]:
            raise RuntimeError("the run's instruction hash differs from the one it was requested with")
        version = metadata["instruction_version"]
        shown = frozen["label"]
        name = runs.NAMES.get(job["actor"], job["actor"])
        speed = " · Fast" if metadata.get("service_tier") == "priority" else ""
        day = started.day
        label = f"{engine['label']}{speed} · {metadata['effort']} · {shown} — {name}, {day} {started:%b %H:%M}"
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM versions WHERE slug=? AND id=?", (job["slug"], version_id)).fetchone():
                raise RuntimeError(f"version {version_id} is already recorded for {job['slug']}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging = destination.parent / f".import-{job['id']}"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir()
            try:
                self._copy_receipts(job, run_dir, staging)
                checker["evidence_sha256"] = store.evidence_hashes(staging, repaired=checker["repaired"])
                original = json.loads((staging / "validation.json").read_text(encoding="utf-8"))
                if run_model.sha256(staging / ledger_json.name) != digest or original.get("sha256") != digest:
                    raise ValueError("The ledger changed during import.")
                if destination.exists():
                    if (run_model.sha256(destination / ledger_json.name) != digest
                            or store.evidence_hashes(destination, repaired=checker["repaired"]) != checker["evidence_sha256"]):
                        raise ValueError(f"An unrecorded version has different contents: {version_id}")
                else:
                    staging.rename(destination)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
            conn.execute(
                "INSERT INTO versions (slug, id, label, path, sha256, kind, engine, model, effort, instruction_version, "
                "instruction_sha256, filing_sha256, started_by, started_at, finished_at, receipts, checker, instruction_id) "
                "VALUES (?,?,?,?,?,'raw',?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job["slug"],
                    version_id,
                    label,
                    str((destination / f"{job['slug']}.json").relative_to(self.repo)),
                    digest,
                    engine["label"],
                    metadata["model"],
                    metadata["effort"],
                    version,
                    metadata["instruction_sha256"],
                    metadata["filing_sha256"],
                    job["actor"],
                    started_raw,
                    status.get("ended_at") or _now(),
                    str(destination.relative_to(self.repo)),
                    json.dumps(checker),
                    frozen["id"],
                ),
            )
            conn.execute("INSERT OR IGNORE INTO deal_bases (slug, version_id) VALUES (?,?)", (job["slug"], version_id))
            conn.execute("UPDATE jobs SET state='completed', version_id=?, ended_at=? WHERE id=?", (version_id, _now(), job["id"]))
            conn.commit()
        finally:
            conn.close()
        return version_id

    @staticmethod
    def _is_regular_inside(root: Path, path: Path) -> bool:
        if path.is_symlink() or not path.is_file():
            return False
        root_resolved = root.resolve()
        current = path.parent
        while current != root and root in current.parents:
            if current.is_symlink():
                return False
            current = current.parent
        return root_resolved in path.resolve().parents

    def _copy_receipts(self, job: sqlite3.Row, run_dir: Path, destination: Path, *, failed: bool = False) -> None:
        """Retain first-pass evidence separately, even when its repair fails."""
        destination.mkdir(parents=True, exist_ok=True)
        files = (
            "metadata.json",
            "command.json",
            "status.json",
            "validation.json",
            "validation_report.json",
            "input/schema.json",
            "mechanical_errors.json",
            "provider-results.json",
            "network.jsonl",
            "check.json",
            "prompt.txt",
            f"extraction/{job['slug']}.json",
            f"extraction/{job['slug']}.pre_repair.json",
        )
        if failed:
            files += ("stderr.log", "cockpit-worker.log")
        folders = [(run_dir, destination)]
        first = (json.loads(job["params"]).get("repair_pass1") or {}).get("run_dir")
        if first:
            folders.append((Path(first), destination / "pass1"))
        for root, target in folders:
            target.mkdir(parents=True, exist_ok=True)
            events = root / "events.jsonl"
            if not failed and self._is_regular_inside(root, events):
                with events.open("rb") as source, gzip.GzipFile(target / "events.jsonl.gz", "wb", mtime=0) as log:
                    shutil.copyfileobj(source, log)
            for name in files:
                source = root / name
                if self._is_regular_inside(root, source):
                    shutil.copy2(source, target / source.name)

    def keep_receipts(self, job: sqlite3.Row, run_dir: Path | None) -> None:
        if not run_dir or not run_dir.is_dir():
            return
        params = json.loads(job["params"])
        attempt = int(params.get("usage_limit_retries") or 0) + 1
        destination = self.repo / "_dev/cockpit/state/jobs" / job["id"] / f"attempt-{attempt}"
        self._copy_receipts(job, run_dir, destination, failed=True)
        shutil.rmtree(run_dir, ignore_errors=True)
        first = (params.get("repair_pass1") or {}).get("run_dir")
        if first:
            shutil.rmtree(first, ignore_errors=True)

    def fail(self, job: sqlite3.Row, reason: str, error: str) -> None:
        self.update(job["id"], state="failed", failure_reason=reason, error=error, ended_at=_now())
        if job["kind"] == "ask":
            return
        self.activity(job, "extraction_failed", self.describe(job, f"extraction failed ({reason})"))
        log(f"extraction {job['id']} failed: {reason}")

    def activity(self, job: sqlite3.Row, kind: str, summary: str, version_id: str | None = None) -> None:
        conn = self.connect()
        try:
            trace._activity(conn, job["slug"], job["actor"], kind, summary=summary, version_id=version_id)
            conn.commit()
        finally:
            conn.close()

    def plan_usage(self, user: str, info: dict[str, Any]) -> None:
        conn = self.connect()
        try:
            conn.execute("INSERT INTO plan_usage VALUES (?, 'claude', ?, ?) ON CONFLICT(user, provider) DO UPDATE SET at=excluded.at, info=excluded.info", (user, _now(), json.dumps(info)))
            conn.commit()
        finally:
            conn.close()

    # ---- Claude sign-in -------------------------------------------------------------

    def sign_in(self, job_id: str, user: str) -> None:
        """Drive `claude setup-token`: publish its link, feed the pasted code, save the token."""
        home = Path(tempfile.mkdtemp(prefix="cockpit-signin-"))
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 500, 0, 0))
        process = None
        try:
            process = subprocess.Popen([CLAUDE, "setup-token"], stdin=slave, stdout=slave, stderr=slave, cwd=home, start_new_session=True, close_fds=True,
                                       env={"HOME": str(home), "PATH": os.environ.get("PATH", ""), "TERM": "xterm-256color", "BROWSER": "/bin/false"})
            os.close(slave)
            slave = -1
            output = ""
            deadline = time.monotonic() + CONNECT_TIMEOUT

            def read(seconds: float) -> bool:
                nonlocal output
                ready, _, _ = select.select([master], [], [], seconds)
                if not ready:
                    return True
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    return False
                if not chunk:
                    return False
                output = ANSI_RE.sub("", output + chunk.decode("utf-8", "replace"))
                return True

            link = None
            while link is None:
                if time.monotonic() > deadline or self.job(job_id)["cancel_requested"]:
                    raise TimeoutError("cancelled" if self.job(job_id)["cancel_requested"] else "Claude did not offer a sign-in link.")
                if not read(0.5) and process.poll() is not None:
                    raise RuntimeError("Claude exited before offering a sign-in link.")
                found = LINK_RE.search(output)
                if found and "Paste" in output[found.end():]:
                    link = found.group(0)
            self.update(job_id, state="waiting_for_code", result=json.dumps({"link": link}))
            while True:
                job = self.job(job_id)
                if job["cancel_requested"]:
                    raise TimeoutError("cancelled")
                if job["input"]:
                    code = job["input"]
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("No code was entered within ten minutes.")
                read(1.0)
            self.update(job_id, state="completing", input=None)
            output_before = len(output)
            # Claude's input reads a multi-character write as a paste, so an Enter in the same
            # write never submits. Let the pasted code settle, then press Enter on its own.
            os.write(master, code.encode())
            read(0.5)
            os.write(master, b"\r")
            finish = time.monotonic() + 90
            token = None
            refused = None
            while token is None and refused is None and time.monotonic() < finish:
                if not read(0.5) and process.poll() is not None:
                    break
                after = output[output_before:]
                found = runs.TOKEN_RE.search(after)
                if found:
                    token = found.group(0)
                elif "Press Enter to retry" in after:
                    message = CLAUDE_ERROR_RE.search(after)
                    refused = " ".join(message.group(1).split()) if message else "an error"
            if token is None:
                tail = " ".join(runs.TOKEN_RE.sub("[token]", output[output_before:]).replace(code, "[code]").split())[-400:]
                log(f"sign-in {job_id} for {user}: no token; Claude printed: {tail!r}")
                raise RuntimeError(f"Claude refused the code ({refused or 'no token returned'}). Codes expire within minutes and must be copied whole; connect again and paste the new code.")
            runs.save_token(user, token)
            conn = self.connect()
            try:
                runs.connected(conn, user)
                conn.execute("UPDATE jobs SET state='completed', ended_at=?, error=NULL WHERE id=?", (_now(), job_id))
                conn.commit()
            finally:
                conn.close()
            log(f"Claude account connected for {user}")
        except TimeoutError as exc:
            cancelled = str(exc) == "cancelled"
            self.update(job_id, state="cancelled" if cancelled else "failed", input=None, error=None if cancelled else str(exc), ended_at=_now())
        except Exception as exc:  # noqa: BLE001 - report every sign-in failure to the page
            self.update(job_id, state="failed", input=None, error=str(exc) or type(exc).__name__, ended_at=_now())
        finally:
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            for descriptor in (master, slave):
                if descriptor >= 0:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
            shutil.rmtree(home, ignore_errors=True)
            self.connects.pop(job_id, None)


    # ---- ChatGPT sign-in and refresh --------------------------------------------------

    def chatgpt_sign_in(self, job_id: str, user: str) -> None:
        """Drive `codex login --device-auth` in a fresh folder; on approval it becomes the user's Codex login."""
        home = runs.codex_home(user)
        home.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(home.parent, 0o700)
        staging = Path(tempfile.mkdtemp(prefix="codex-signin-", dir=home.parent))
        process = None
        try:
            process = subprocess.Popen([CODEX, "login", "--device-auth"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       cwd=staging, start_new_session=True, close_fds=True,
                                       env={"HOME": os.environ.get("HOME", str(Path.home())), "PATH": os.environ.get("PATH", ""), "CODEX_HOME": str(staging), "NO_COLOR": "1"})
            output, shown, ended = "", False, False
            deadline = time.monotonic() + CHATGPT_CONNECT_TIMEOUT
            os.set_blocking(process.stdout.fileno(), False)
            while not ended:
                ready, _, _ = select.select([process.stdout], [], [], 0.5)
                if ready:
                    chunk = process.stdout.read()
                    if chunk == b"":
                        ended = True  # end of output: the login finished or failed
                    elif chunk:
                        output = ANSI_RE.sub("", output + chunk.decode("utf-8", "replace"))
                if not shown:
                    link, code = DEVICE_LINK_RE.search(output), DEVICE_CODE_RE.search(output.split("one-time code", 1)[-1]) if "one-time code" in output else None
                    if link and code:
                        self.update(job_id, state="waiting_for_approval", result=json.dumps({"link": link.group(0), "code": code.group(0)}))
                        shown = True
                if self.job(job_id)["cancel_requested"]:
                    raise TimeoutError("cancelled")
                if time.monotonic() > deadline:
                    raise TimeoutError("The sign-in was not approved within fifteen minutes.")
            process.wait(timeout=30)
            auth = staging / "auth.json"
            if process.returncode != 0 or runs.codex_login(auth) is None:
                last = " ".join(output.strip().splitlines()[-1:]).strip() if output.strip() else ""
                raise RuntimeError(f"ChatGPT sign-in did not complete{': ' + last[:300] if last else '.'}")
            os.chmod(staging, 0o700)
            os.chmod(auth, 0o600)
            old = home.with_name(f"codex-old-{job_id}")
            if home.exists():
                os.replace(home, old)
            os.replace(staging, home)
            shutil.rmtree(old, ignore_errors=True)
            login = runs.codex_login(home / "auth.json")
            conn = self.connect()
            try:
                conn.execute("INSERT INTO accounts VALUES (?, 'chatgpt', ?, ?) ON CONFLICT(user, provider) DO UPDATE SET connected_at=excluded.connected_at, expires_at=excluded.expires_at",
                             (user, _now(), login["expires_at"]))
                conn.execute("UPDATE jobs SET state='completed', ended_at=?, error=NULL WHERE id=?", (_now(), job_id))
                conn.commit()
            finally:
                conn.close()
            self.refreshed.pop(user, None)
            log(f"ChatGPT account connected for {user}")
        except TimeoutError as exc:
            cancelled = str(exc) == "cancelled"
            self.update(job_id, state="cancelled" if cancelled else "failed", error=None if cancelled else str(exc), ended_at=_now())
        except Exception as exc:  # noqa: BLE001 - report every sign-in failure to the page
            self.update(job_id, state="failed", error=str(exc) or type(exc).__name__, ended_at=_now())
        finally:
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            shutil.rmtree(staging, ignore_errors=True)

    # ---- Antigravity sign-in -------------------------------------------------------

    def antigravity_sign_in(self, job_id: str, user: str) -> None:
        """Drive `agy acp --login`: publish the Google OAuth URL, feed the pasted code/URL, save the token."""
        staging = Path(tempfile.mkdtemp(prefix="cockpit-agy-signin-"))
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 500, 0, 0))
        process = None
        try:
            env = {
                "HOME": str(staging),
                "PATH": os.environ.get("PATH", ""),
                "TERM": "xterm-256color",
                "NO_COLOR": "1",
                "BROWSER": "/bin/false",
                "SSH_CONNECTION": "1 2 3 4",
                "ANTIGRAVITY_REMOTE_OOB_AUTH": "1",
            }
            process = subprocess.Popen(
                [AGY, "acp", "--login"],
                stdin=slave, stdout=slave, stderr=slave, cwd=staging,
                start_new_session=True, close_fds=True, env=env,
            )
            os.close(slave)
            slave = -1
            output = ""
            deadline = time.monotonic() + AGY_CONNECT_TIMEOUT

            def read(seconds: float) -> bool:
                nonlocal output
                ready, _, _ = select.select([master], [], [], seconds)
                if not ready:
                    return True
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    return False
                if not chunk:
                    return False
                output = ANSI_RE.sub("", output + chunk.decode("utf-8", "replace"))
                return True

            link = None
            while link is None:
                if time.monotonic() > deadline or self.job(job_id)["cancel_requested"]:
                    raise TimeoutError("cancelled" if self.job(job_id)["cancel_requested"] else "Antigravity did not offer a sign-in link.")
                if not read(0.5) and process.poll() is not None:
                    raise RuntimeError("Antigravity exited before offering a sign-in link.")
                found = AGY_LINK_RE.search(output)
                if found and "paste the authorization code" in output.lower():
                    link = found.group(0)
            self.update(job_id, state="waiting_for_code", result=json.dumps({"link": link}))
            while True:
                job = self.job(job_id)
                if job["cancel_requested"]:
                    raise TimeoutError("cancelled")
                if job["input"]:
                    code = job["input"]
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("No authorization code was entered within ten minutes.")
                read(1.0)
            self.update(job_id, state="completing", input=None)
            output_before = len(output)
            os.write(master, code.encode())
            read(0.5)
            os.write(master, b"\r")
            finish = time.monotonic() + 90
            while process.poll() is None and time.monotonic() < finish:
                read(0.5)
            if process.poll() is None:
                raise RuntimeError("Antigravity timed out while completing the sign-in.")
            while read(0.1):
                pass
            token_file = staging / ".gemini/antigravity-cli/antigravity-oauth-token"
            login = runs.antigravity_login(token_file)
            if process.returncode != 0 or login is None:
                after = output[output_before:].replace(code, "[code]")
                lines = [ln.strip() for ln in after.splitlines() if ln.strip()]
                detail = lines[-1][:240] if lines else f"exit {process.returncode}"
                log(f"Antigravity sign-in {job_id} for {user} failed: {detail!r}")
                raise RuntimeError(f"Antigravity sign-in did not complete ({detail}). Connect again and paste a fresh code or callback URL.")
            dest = runs.antigravity_token_path(user)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(dest.parent, 0o700)
            tmp = dest.with_name(f".tmp-{job_id}")
            descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(token_file.read_bytes())
            os.chmod(tmp, 0o600)
            os.replace(tmp, dest)
            conn = self.connect()
            try:
                conn.execute(
                    "INSERT INTO accounts VALUES (?, 'antigravity', ?, ?) ON CONFLICT(user, provider) "
                    "DO UPDATE SET connected_at=excluded.connected_at, expires_at=excluded.expires_at",
                    (user, _now(), login["expires_at"]),
                )
                conn.execute("UPDATE jobs SET state='completed', ended_at=?, error=NULL WHERE id=?", (_now(), job_id))
                conn.commit()
            finally:
                conn.close()
            log(f"Antigravity account connected for {user}")
        except TimeoutError as exc:
            cancelled = str(exc) == "cancelled"
            self.update(job_id, state="cancelled" if cancelled else "failed", input=None, error=None if cancelled else str(exc), ended_at=_now())
        except Exception as exc:  # noqa: BLE001 - report every sign-in failure to the page
            self.update(job_id, state="failed", input=None, error=str(exc) or type(exc).__name__, ended_at=_now())
        finally:
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            for descriptor in (master, slave):
                if descriptor >= 0:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
            shutil.rmtree(staging, ignore_errors=True)

    def gpt_running(self, user: str) -> bool:
        jobs = self.jobs("kind IN ('extract','ask') AND actor=? AND state IN ('preparing','running','checking','importing')", (user,))
        return any(runs.job_account(json.loads(job["params"])) == "chatgpt" for job in jobs)

    def refresh_login(self, user: str) -> None:
        """One short Codex call outside the sandbox with the user's writable login, so Codex renews it."""
        home = runs.codex_home(user)
        before = runs.codex_login(home / "auth.json") or {}
        try:
            with tempfile.TemporaryDirectory(prefix="codex-refresh-") as folder:
                done = subprocess.run([CODEX, *REFRESH_COMMAND], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
                                      env={"HOME": os.environ.get("HOME", str(Path.home())), "PATH": os.environ.get("PATH", ""), "CODEX_HOME": str(home), "NO_COLOR": "1"})
            after = runs.codex_login(home / "auth.json") or {}
            renewed = bool(after) and (after.get("last_refresh") != before.get("last_refresh") or after.get("expires_at") != before.get("expires_at"))
            log(f"ChatGPT login refresh for {user}: exit {done.returncode}, {'renewed until ' + after['expires_at'] if renewed else 'not renewed'}")
            if renewed:
                conn = self.connect()
                try:
                    conn.execute("UPDATE accounts SET expires_at=? WHERE user=? AND provider='chatgpt'", (after["expires_at"], user))
                    conn.commit()
                finally:
                    conn.close()
        except Exception as exc:  # noqa: BLE001 - a failed refresh is retried later
            log(f"ChatGPT login refresh for {user} failed: {type(exc).__name__}: {exc}")
        finally:
            self.refreshed[user] = time.monotonic()
            self.refreshing.pop(user, None)

    def chatgpt_ready(self, job: sqlite3.Row) -> bool:
        """Whether a queued GPT job may start now; a login too close to expiry waits for one refresh, then fails."""
        user = job["actor"]
        if user in self.refreshing:
            return False
        login = runs.codex_login(runs.codex_home(user) / "auth.json")
        if login is None or login["hours_left"] >= RUN_MARGIN_HOURS:
            return True  # a missing login fails in start() as not_connected
        if self.gpt_running(user):
            return False  # refresh only between this user's GPT runs
        last = self.refreshed.get(user)
        if last is None or time.monotonic() - last >= REFRESH_INTERVAL:
            thread = threading.Thread(target=self.refresh_login, args=(user,), daemon=True)
            self.refreshing[user] = thread
            thread.start()
            return False
        self.fail(job, "login_expired", "The ChatGPT login is too close to expiry and a refresh did not renew it; reconnect in Settings.")
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="run one pass and exit")
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args(argv)
    worker = Worker()
    worker.workspace.db_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(worker.workspace.db_path.parent / "worker.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another cockpit worker is running; exiting")
        return 0
    try:
        worker.recover()
    except Exception as exc:  # noqa: BLE001
        log(f"recovery failed: {type(exc).__name__}: {exc}")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    log("cockpit worker started")
    while True:
        try:
            worker.tick()
        except Exception as exc:  # noqa: BLE001 - one bad pass must not stop the service
            log(f"worker pass failed: {type(exc).__name__}: {exc}")
        if args.once or stop.wait(args.interval):
            break
    log("cockpit worker stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
