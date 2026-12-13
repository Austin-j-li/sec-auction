"""Claude, ChatGPT, and Antigravity accounts, extraction jobs and imported versions for the cockpit.

The HTTP server only reads and writes these rows; `worker.py` starts processes, runs
the isolated extraction, checks and imports the result. Credentials live outside the
repository, readable only by their owner, and never leave the server.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import models
from cockpit.workspace import SAFE_ID, Conflict, Missing, Workspace, WorkspaceError, _now, add_column
from ledger import spec, validate

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, slug TEXT, actor TEXT NOT NULL, created_at TEXT NOT NULL, state TEXT NOT NULL, params TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0, input TEXT, pid INTEGER, run_dir TEXT, started_at TEXT, ended_at TEXT, failure_reason TEXT, error TEXT, result TEXT, version_id TEXT, cancelled_by TEXT)",
    "CREATE INDEX IF NOT EXISTS jobs_state ON jobs (state, created_at)",
    "CREATE TABLE IF NOT EXISTS accounts (user TEXT NOT NULL, provider TEXT NOT NULL, connected_at TEXT NOT NULL, expires_at TEXT, PRIMARY KEY (user, provider))",
    "CREATE TABLE IF NOT EXISTS plan_usage (user TEXT NOT NULL, provider TEXT NOT NULL, at TEXT NOT NULL, info TEXT NOT NULL, PRIMARY KEY (user, provider))",
    "CREATE TABLE IF NOT EXISTS versions (slug TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, kind TEXT NOT NULL, engine TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL, instruction_version TEXT, instruction_sha256 TEXT NOT NULL, filing_sha256 TEXT NOT NULL, started_by TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL, receipts TEXT NOT NULL, checker TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, hidden_by TEXT, hidden_at TEXT, PRIMARY KEY (slug, id))",
)
USERS = ("austin", "alex", "local")
NAMES = {"austin": "Austin", "alex": "Alex", "local": "Local"}
EFFORTS = models.EFFORTS
AGY_EFFORTS = models.AGY_EFFORTS
ENGINES = models.ENGINES
DEFAULT_ENGINE = models.DEFAULT_ENGINE
DEFAULT_EFFORT = models.DEFAULT_EFFORT
CANCELLABLE = ("queued", "preparing", "running")
ACTIVE = (*CANCELLABLE, "checking", "importing")
TERMINAL = models.TERMINAL_STATES
CONNECT_ACTIVE = ("queued", "waiting_for_code", "completing")
CHATGPT_CONNECT_ACTIVE = ("queued", "waiting_for_approval")
AGY_CONNECT_ACTIVE = CONNECT_ACTIVE
TOKEN_RE = re.compile(r"sk-ant-oat\d\d-[A-Za-z0-9_-]{20,}")


def parallel_limit(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if not 1 <= value <= 32:
        raise ValueError(f"{name} must be between 1 and 32")
    return value


CAPS = {"total": parallel_limit("COCKPIT_PARALLEL_TOTAL", 4),
        "per_user": parallel_limit("COCKPIT_PARALLEL_PER_USER", 2)}
if CAPS["per_user"] > CAPS["total"]:
    raise ValueError("COCKPIT_PARALLEL_PER_USER must not exceed COCKPIT_PARALLEL_TOTAL")


def ensure_schema(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA:
        conn.execute(statement)
    add_column(conn, "jobs", "cancelled_by", "TEXT")
    add_column(conn, "versions", "instruction_id", "TEXT")
    conn.commit()


def token_root() -> Path:
    return Path(os.environ.get("COCKPIT_TOKEN_ROOT") or Path.home() / ".config/sec-extraction/users")


def token_path(user: str) -> Path:
    if user not in USERS:
        raise WorkspaceError("unknown user")
    return token_root() / user / "claude-oauth-token"


def save_token(user: str, token: str) -> None:
    """Write a token readable only by the service user (the runner refuses anything looser)."""
    path = token_path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(token.strip() + "\n")
    os.chmod(path, 0o600)


def codex_home(user: str) -> Path:
    """The user's own Codex login folder (CODEX_HOME), holding auth.json."""
    if user not in USERS:
        raise WorkspaceError("unknown user")
    return token_root() / user / "codex"


def antigravity_home(user: str) -> Path:
    """The user's own Antigravity folder, holding antigravity-oauth-token."""
    if user not in USERS:
        raise WorkspaceError("unknown user")
    return token_root() / user / "antigravity"


def antigravity_token_path(user: str) -> Path:
    return antigravity_home(user) / "antigravity-oauth-token"


def antigravity_login(auth: Path) -> dict[str, Any] | None:
    """Metadata of a saved Antigravity OAuth token JSON; None if missing or incomplete."""
    try:
        document = json.loads(auth.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    token = document.get("token")
    if not isinstance(token, dict):
        return None
    if not any(isinstance(token.get(k), str) and token[k].strip() for k in ("refresh_token", "access_token")):
        return None
    email = document.get("id_token_email")
    email = email.strip() if isinstance(email, str) and email.strip() else None
    raw_expiry = token.get("expiry")
    expires_at = None
    if isinstance(raw_expiry, str) and raw_expiry.strip():
        try:
            expires_at = dt.datetime.fromisoformat(raw_expiry.strip()).isoformat(timespec="seconds")
        except ValueError:
            expires_at = raw_expiry.strip()
    return {"email": email, "expires_at": expires_at, "has_refresh_token": bool(token.get("refresh_token"))}


def codex_login(auth: Path) -> dict[str, Any] | None:
    """Expiry, hours left and last refresh of a Codex login; None if there is no readable login."""
    try:
        document = json.loads(auth.read_text(encoding="utf-8"))
        payload = document["tokens"]["access_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        expires = dt.datetime.fromtimestamp(claims["exp"], dt.timezone.utc)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
    return {"expires_at": expires.isoformat(timespec="seconds"), "last_refresh": document.get("last_refresh"),
            "hours_left": (expires - dt.datetime.now(dt.timezone.utc)).total_seconds() / 3600}


def job_account(params: dict[str, Any] | None) -> str:
    """Resolve old and current jobs from recorded data, independent of today's default."""
    params = params or {}
    engine = ENGINES.get(params.get("engine")) or models.BY_MODEL.get(params.get("model"))
    return params.get("account") or (engine["account"] if engine else "")


def active_jobs_on(conn: sqlite3.Connection, user: str, account: str) -> bool:
    rows = conn.execute(f"SELECT params FROM jobs WHERE kind IN ('extract','ask') AND actor=? AND state IN ({','.join('?' * len(ACTIVE))})", (user, *ACTIVE)).fetchall()
    return any(job_account(_json(row["params"])) == account for row in rows)


def _json(value: str | None) -> Any:
    return json.loads(value) if value else None


def _rows(conn: sqlite3.Connection | None, query: str, params: tuple = ()) -> list[sqlite3.Row]:
    if conn is None:
        return []
    try:
        return conn.execute(query, params).fetchall()
    except sqlite3.OperationalError:
        return []


def version_json(row: sqlite3.Row) -> dict[str, Any]:
    checker = _json(row["checker"]) or {}
    return {"id": row["id"], "label": row["label"], "path": row["path"], "sha256": row["sha256"], "kind": row["kind"],
            "instruction_version": row["instruction_version"], "instruction_sha256": row["instruction_sha256"],
            "filing_sha256": row["filing_sha256"], "review_status": "unreviewed", "engine": row["engine"], "model": row["model"],
            "effort": row["effort"], "started_by": row["started_by"], "started_at": row["started_at"], "finished_at": row["finished_at"],
            "receipts": row["receipts"], "checker": checker, "hidden": bool(row["hidden"]),
            "schema_version": checker.get("schema_version"), "schema_sha256": checker.get("schema_sha256"),
            "instruction_id": row["instruction_id"] if "instruction_id" in row.keys() else None}


def imported_versions(workspace: Workspace, slug: str) -> list[dict[str, Any]]:
    """Versions imported from cockpit runs, oldest first. Reads never create the database."""
    conn = workspace.readonly_connection()
    try:
        return [version_json(row) for row in _rows(conn, "SELECT * FROM versions WHERE slug=? ORDER BY started_at, id", (slug,))]
    finally:
        if conn: conn.close()


def job_json(row: sqlite3.Row) -> dict[str, Any]:
    params = _json(row["params"]) or {}
    if not params.get("engine_label"):
        engine = models.BY_MODEL.get(params["model"]) if params.get("model") else ENGINES.get(params.get("engine"))
        if engine:
            params["engine_label"] = engine["label"]
    return {"id": row["id"], "kind": row["kind"], "slug": row["slug"], "state": row["state"], "actor": row["actor"],
            "created_at": row["created_at"], "started_at": row["started_at"], "ended_at": row["ended_at"],
            "params": params, "failure_reason": row["failure_reason"], "error": row["error"],
            "result": _json(row["result"]), "version_id": row["version_id"], "cancel_requested": bool(row["cancel_requested"]), "cancelled_by": row["cancelled_by"]}


class Runs:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def _write(self) -> sqlite3.Connection:
        conn = self.workspace._connect(write=True)
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        return conn

    def _transaction(self, action):
        conn = self._write()
        try:
            value = action(conn)
            conn.commit()
            return value
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- accounts --------------------------------------------------------------

    def account(self, user: str) -> dict[str, Any]:
        conn = self.workspace.readonly_connection()
        try:
            found = _rows(conn, "SELECT * FROM accounts WHERE user=? AND provider='claude'", (user,))
            connected = bool(found) and token_path(user).is_file() if user in USERS else False
            usage = _rows(conn, "SELECT at, info FROM plan_usage WHERE user=? AND provider='claude'", (user,))
            plan = None
            if usage:
                windows = (json.loads(usage[0]["info"]).get("unifiedWindows") or {})
                plan = {"at": usage[0]["at"], **{name: {"utilization": (windows.get(name) or {}).get("utilization"), "resets_at": (windows.get(name) or {}).get("resetsAt")} for name in ("five_hour", "seven_day")}}
            job = _rows(conn, "SELECT * FROM jobs WHERE kind='connect_claude' AND actor=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (user,))
            connect = None
            if job and (job[0]["state"] != "completed" or (job[0]["ended_at"] or "") >= _minutes_ago(10)):
                connect = {"job_id": job[0]["id"], "state": job[0]["state"], "link": (_json(job[0]["result"]) or {}).get("link"), "error": job[0]["error"]}
            chatgpt = _rows(conn, "SELECT * FROM accounts WHERE user=? AND provider='chatgpt'", (user,))
            login = codex_login(codex_home(user) / "auth.json") if user in USERS and chatgpt else None
            gpt = {"connected": bool(login), "connected_at": chatgpt[0]["connected_at"] if login else None,
                   "expires_at": login["expires_at"] if login else None, "last_refresh": login["last_refresh"] if login else None}
            job = _rows(conn, "SELECT * FROM jobs WHERE kind='connect_chatgpt' AND actor=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (user,))
            gpt_connect = None
            if job and (job[0]["state"] != "completed" or (job[0]["ended_at"] or "") >= _minutes_ago(10)):
                shown = _json(job[0]["result"]) or {}
                gpt_connect = {"job_id": job[0]["id"], "state": job[0]["state"], "link": shown.get("link"), "code": shown.get("code"), "error": job[0]["error"]}
            agy_rows = _rows(conn, "SELECT * FROM accounts WHERE user=? AND provider='antigravity'", (user,))
            agy_login = antigravity_login(antigravity_token_path(user)) if user in USERS and agy_rows else None
            agy = {"connected": bool(agy_login), "connected_at": agy_rows[0]["connected_at"] if agy_login else None,
                   "expires_at": agy_login["expires_at"] if agy_login else None, "email": agy_login["email"] if agy_login else None}
            job = _rows(conn, "SELECT * FROM jobs WHERE kind='connect_antigravity' AND actor=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (user,))
            agy_connect = None
            if job and (job[0]["state"] != "completed" or (job[0]["ended_at"] or "") >= _minutes_ago(10)):
                agy_connect = {"job_id": job[0]["id"], "state": job[0]["state"], "link": (_json(job[0]["result"]) or {}).get("link"), "error": job[0]["error"]}
            accounts = {"claude": connected, "chatgpt": gpt["connected"], "antigravity": agy["connected"]}
            engines = [{"id": ident, "label": engine["label"], "name": engine["name"], "account": engine["account"],
                        "group": engine["group"], "legacy": engine["legacy"], "fast_mode": engine["fast_mode"],
                        "efforts": list(engine["efforts"]), "default_effort": engine["default_effort"],
                        "experimental": engine["experimental"], "note": engine["note"], "connected": accounts[engine["account"]]}
                       for ident, engine in ENGINES.items()]
            return {"user": user, "claude": {"connected": connected, "connected_at": found[0]["connected_at"] if connected else None,
                                              "expires_at": found[0]["expires_at"] if connected else None, "plan_usage": plan}, "connect": connect,
                    "chatgpt": gpt, "chatgpt_connect": gpt_connect, "antigravity": agy, "antigravity_connect": agy_connect,
                    "engines": engines, "default_engine": DEFAULT_ENGINE, "parallel_limits": dict(CAPS)}
        finally:
            if conn: conn.close()

    def account_action(self, user: str, request: dict[str, Any]) -> dict[str, Any]:
        if user not in USERS:
            raise WorkspaceError("unknown user")
        action = request.get("action") if isinstance(request, dict) else None

        def run(conn: sqlite3.Connection) -> None:
            now = _now()
            if action == "connect":
                conn.execute("UPDATE jobs SET cancel_requested=1 WHERE kind='connect_claude' AND actor=? AND state IN ('queued','waiting_for_code','completing')", (user,))
                conn.execute("INSERT INTO jobs (id, kind, slug, actor, created_at, state, params) VALUES (?, 'connect_claude', NULL, ?, ?, 'queued', '{}')", (uuid.uuid4().hex, user, now))
            elif action in ("code", "cancel"):
                job = conn.execute("SELECT * FROM jobs WHERE id=? AND kind='connect_claude' AND actor=?", (request.get("job_id"), user)).fetchone()
                if job is None: raise Missing("unknown connect job")
                if action == "cancel":
                    if job["state"] not in CONNECT_ACTIVE: raise Conflict("connect is not in progress")
                    conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job["id"],))
                else:
                    code = request.get("code")
                    if job["state"] != "waiting_for_code": raise Conflict("not waiting for a code")
                    if not isinstance(code, str) or not code.strip() or len(code) > 500 or any(c in code for c in "\r\n\x00"):
                        raise WorkspaceError("invalid code")
                    conn.execute("UPDATE jobs SET input=? WHERE id=?", (code.strip(), job["id"]))
            elif action == "token":
                token = request.get("token")
                if not isinstance(token, str) or not TOKEN_RE.fullmatch(token.strip()):
                    raise WorkspaceError("that does not look like a token from `claude setup-token`")
                save_token(user, token)
                connected(conn, user)
            elif action == "disconnect":
                if active_jobs_on(conn, user, "claude"):
                    raise Conflict("your runs are still using this account; wait for them or cancel them first")
                token_path(user).unlink(missing_ok=True)
                conn.execute("DELETE FROM accounts WHERE user=? AND provider='claude'", (user,))
            else:
                raise WorkspaceError("unknown account action")
        self._transaction(run)
        return self.account(user)

    def chatgpt_action(self, user: str, request: dict[str, Any]) -> dict[str, Any]:
        if user not in USERS:
            raise WorkspaceError("unknown user")
        action = request.get("action") if isinstance(request, dict) else None

        def run(conn: sqlite3.Connection) -> None:
            if action == "connect":
                conn.execute("UPDATE jobs SET cancel_requested=1 WHERE kind='connect_chatgpt' AND actor=? AND state IN ('queued','waiting_for_approval')", (user,))
                conn.execute("INSERT INTO jobs (id, kind, slug, actor, created_at, state, params) VALUES (?, 'connect_chatgpt', NULL, ?, ?, 'queued', '{}')", (uuid.uuid4().hex, user, _now()))
            elif action == "cancel":
                job = conn.execute("SELECT * FROM jobs WHERE id=? AND kind='connect_chatgpt' AND actor=?", (request.get("job_id"), user)).fetchone()
                if job is None: raise Missing("unknown connect job")
                if job["state"] not in CHATGPT_CONNECT_ACTIVE: raise Conflict("connect is not in progress")
                conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job["id"],))
            elif action == "disconnect":
                if active_jobs_on(conn, user, "chatgpt"):
                    raise Conflict("your GPT runs are still using this account; wait for them or cancel them first")
                shutil.rmtree(codex_home(user), ignore_errors=True)
                conn.execute("DELETE FROM accounts WHERE user=? AND provider='chatgpt'", (user,))
            else:
                raise WorkspaceError("unknown account action")
        self._transaction(run)
        return self.account(user)

    def antigravity_action(self, user: str, request: dict[str, Any]) -> dict[str, Any]:
        if user not in USERS:
            raise WorkspaceError("unknown user")
        action = request.get("action") if isinstance(request, dict) else None

        def run(conn: sqlite3.Connection) -> None:
            if action == "connect":
                conn.execute("UPDATE jobs SET cancel_requested=1 WHERE kind='connect_antigravity' AND actor=? AND state IN ('queued','waiting_for_code','completing')", (user,))
                conn.execute("INSERT INTO jobs (id, kind, slug, actor, created_at, state, params) VALUES (?, 'connect_antigravity', NULL, ?, ?, 'queued', '{}')", (uuid.uuid4().hex, user, _now()))
            elif action in ("code", "cancel"):
                job = conn.execute("SELECT * FROM jobs WHERE id=? AND kind='connect_antigravity' AND actor=?", (request.get("job_id"), user)).fetchone()
                if job is None: raise Missing("unknown connect job")
                if action == "cancel":
                    if job["state"] not in AGY_CONNECT_ACTIVE: raise Conflict("connect is not in progress")
                    conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job["id"],))
                else:
                    code = request.get("code")
                    if job["state"] != "waiting_for_code": raise Conflict("not waiting for a code")
                    if not isinstance(code, str) or not code.strip() or len(code) > 2000 or any(c in code for c in "\r\n\x00"):
                        raise WorkspaceError("invalid authorization code or redirect URL")
                    conn.execute("UPDATE jobs SET input=? WHERE id=?", (code.strip(), job["id"]))
            elif action == "disconnect":
                if active_jobs_on(conn, user, "antigravity"):
                    raise Conflict("your Antigravity runs are still using this account; wait for them or cancel them first")
                shutil.rmtree(antigravity_home(user), ignore_errors=True)
                conn.execute("DELETE FROM accounts WHERE user=? AND provider='antigravity'", (user,))
            else:
                raise WorkspaceError("unknown account action")
        self._transaction(run)
        return self.account(user)

    # ---- jobs ------------------------------------------------------------------

    def ask_turns(self, slug: str, actor: str) -> list[dict[str, Any]]:
        self.workspace.item(slug)
        conn = self.workspace.readonly_connection()
        try:
            rows = _rows(conn, """SELECT * FROM jobs WHERE kind='ask' AND slug=? AND actor=?
                                  ORDER BY rowid DESC LIMIT 12""", (slug, actor))
            return [job_json(row) for row in reversed(rows)]
        finally:
            if conn:
                conn.close()

    def jobs(self, slug: str) -> dict[str, Any]:
        self.workspace.item(slug)
        conn = self.workspace.readonly_connection()
        try:
            jobs = [job_json(row) for row in _rows(conn, "SELECT * FROM jobs WHERE slug=? AND kind='extract' ORDER BY created_at DESC, rowid DESC LIMIT 30", (slug,))]
        finally:
            if conn: conn.close()
        versions = None
        for job in jobs:
            checker = (job["result"] or {}).get("checker")
            if isinstance(checker, dict) and not checker.get("schema_version") and job["version_id"]:
                if versions is None:
                    versions = {version["id"]: version for version in imported_versions(self.workspace, slug)}
                recorded = self.workspace.import_check(slug, versions[job["version_id"]]) if job["version_id"] in versions else None
                if recorded:
                    job["result"]["checker"] = {**checker, **recorded}
        return {"jobs": jobs}

    def active_jobs(self, slug: str) -> int:
        conn = self.workspace.readonly_connection()
        try:
            found = _rows(conn, f"SELECT COUNT(*) AS n FROM jobs WHERE slug=? AND kind='extract' AND state IN ({','.join('?' * len(ACTIVE))})", (slug, *ACTIVE))
            return found[0]["n"] if found else 0
        finally:
            if conn: conn.close()

    def active_jobs_all(self) -> dict[str, int]:
        """Active extraction count per deal slug in one query, for GET /api/deals."""
        conn = self.workspace.readonly_connection()
        try:
            rows = _rows(conn, f"SELECT slug, COUNT(*) AS n FROM jobs WHERE kind='extract' AND slug IS NOT NULL AND state IN ({','.join('?' * len(ACTIVE))}) GROUP BY slug", ACTIVE)
            return {row["slug"]: row["n"] for row in rows}
        finally:
            if conn: conn.close()

    def job_action(self, slug: str, user: str, request: dict[str, Any]) -> dict[str, Any]:
        self.workspace.item(slug)
        action = request.get("action") if isinstance(request, dict) else None
        instruction = None
        if action == "extract":
            # The run's instruction is frozen now: its text hash, whatever later happens to a draft.
            from cockpit.instructions import Instructions
            instruction = Instructions(self.workspace).resolve(request.get("instruction_id"))
            schema_sha = spec.schema_sha256()
            if request.get("instruction_sha256") != instruction["sha256"] or request.get("schema_sha256") != schema_sha:
                raise Conflict("The instruction or schema changed. Reload the page before you start a run.")
            _, filing, entry = self.workspace.cockpit.resolve(slug)
            filing_sha = hashlib.sha256(filing.read_bytes()).hexdigest()
            if filing_sha != entry.get("sha256"):
                raise Conflict("The filing does not match its manifest.")
            try:
                date_filed = validate.assigned_filing_date(filing, entry.get("date_filed"), deal=slug, sha256=filing_sha)
            except ValueError as exc:
                raise Conflict(str(exc)) from exc

        def run(conn: sqlite3.Connection) -> None:
            if action == "extract":
                if conn.execute("SELECT 1 FROM hidden_deals WHERE slug=?", (slug,)).fetchone(): raise Conflict("unhide the deal first")
                engine_id = request.get("engine", DEFAULT_ENGINE)
                if not isinstance(engine_id, str) or engine_id not in ENGINES:
                    raise WorkspaceError("unknown engine")
                engine = ENGINES[engine_id]
                effort, minutes = request.get("effort", DEFAULT_EFFORT[engine_id]), request.get("timeout_minutes", models.TIMEOUT_MINUTES_DEFAULT)
                if effort not in engine["efforts"]: raise WorkspaceError("invalid effort")
                min_minutes, max_minutes = models.TIMEOUT_MINUTES_BOUNDS
                if type(minutes) is not int or not min_minutes <= minutes <= max_minutes:
                    raise WorkspaceError(f"time limit must be {min_minutes} to {max_minutes} minutes")
                try:
                    service_tier = models.normalize_service_tier(engine["provider"], request.get("service_tier"))
                except ValueError as exc:
                    raise WorkspaceError("Fast service applies only to supported ChatGPT engines") from exc
                if engine["fast_mode"] == "always":
                    service_tier = "priority"
                if engine["account"] == "claude" and (not conn.execute("SELECT 1 FROM accounts WHERE user=? AND provider='claude'", (user,)).fetchone() or not token_path(user).is_file()):
                    raise Conflict("connect your Claude account in Settings first")
                if engine["account"] == "chatgpt" and (not conn.execute("SELECT 1 FROM accounts WHERE user=? AND provider='chatgpt'", (user,)).fetchone() or not (codex_home(user) / "auth.json").is_file()):
                    raise Conflict("connect your ChatGPT account in Settings first")
                if engine["account"] == "antigravity" and (not conn.execute("SELECT 1 FROM accounts WHERE user=? AND provider='antigravity'", (user,)).fetchone() or antigravity_login(antigravity_token_path(user)) is None):
                    raise Conflict("connect your Antigravity account in Settings first")
                params = {"engine": engine_id, "engine_label": engine["label"], "model": engine["model"], "provider": engine["provider"], "account": engine["account"],
                          "schema_version": spec.SCHEMA_VERSION, "schema_sha256": schema_sha, "filing_sha256": filing_sha,
                          "date_filed": date_filed,
                          "effort": effort, "timeout_minutes": minutes, "instruction": instruction, "service_tier": service_tier}
                conn.execute("INSERT INTO jobs (id, kind, slug, actor, created_at, state, params) VALUES (?, 'extract', ?, ?, ?, 'queued', ?)", (uuid.uuid4().hex, slug, user, _now(), json.dumps(params)))
            elif action == "cancel":
                job = conn.execute("SELECT * FROM jobs WHERE id=? AND slug=? AND kind='extract'", (request.get("job_id"), slug)).fetchone()
                if job is None: raise Missing("unknown job")
                if job["state"] not in CANCELLABLE:
                    raise Conflict("this job can no longer be cancelled")
                conn.execute("UPDATE jobs SET cancel_requested=1, cancelled_by=COALESCE(cancelled_by, ?) WHERE id=?", (user, job["id"]))
            else:
                raise WorkspaceError("unknown job action")
        self._transaction(run)
        return self.jobs(slug)

    # ---- versions --------------------------------------------------------------

    def version_action(self, slug: str, user: str, request: dict[str, Any]) -> dict[str, Any]:
        item = self.workspace.item(slug)
        action = request.get("action") if isinstance(request, dict) else None
        ident = request.get("version_id") if isinstance(request, dict) else None
        if action not in ("hide", "unhide"): raise WorkspaceError("unknown version action")
        if not isinstance(ident, str) or not SAFE_ID.fullmatch(ident): raise WorkspaceError("invalid version_id")
        if action == "hide" and self.workspace.working_base(slug, item)["id"] == ident:
            raise Conflict("the working copy's base cannot be hidden")

        def run(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT * FROM versions WHERE slug=? AND id=?", (slug, ident)).fetchone()
            if row is None: raise Missing("only versions made in the cockpit can be hidden")
            if bool(row["hidden"]) == (action == "hide"): raise Conflict(f"version already {'hidden' if row['hidden'] else 'shown'}")
            now = _now()
            conn.execute("UPDATE versions SET hidden=?, hidden_by=?, hidden_at=? WHERE slug=? AND id=?", (1 if action == "hide" else 0, user, now, slug, ident))
            from cockpit import trace
            trace._activity(conn, slug, user, action, summary=f"{'Hid' if action == 'hide' else 'Unhid'} {row['label']}", at=now)
        self._transaction(run)
        return {"versions": imported_versions(self.workspace, slug)}


def connected(conn: sqlite3.Connection, user: str) -> None:
    """Record a newly saved Claude token (valid for a year from setup-token)."""
    now = _now()
    expires = _days_ahead(365)
    conn.execute("INSERT INTO accounts VALUES (?, 'claude', ?, ?) ON CONFLICT(user, provider) DO UPDATE SET connected_at=excluded.connected_at, expires_at=excluded.expires_at", (user, now, expires))


def _minutes_ago(minutes: int) -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _days_ahead(days: int) -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days)).isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Batch-enqueue cockpit extraction jobs through Runs.job_action.")
    commands = parser.add_subparsers(dest="command", required=True)
    enq = commands.add_parser("enqueue", help="enqueue extraction jobs for selected or all pending deals")
    enq.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[3])
    enq.add_argument("--user", required=True, choices=USERS)
    enq.add_argument("--engine", default=DEFAULT_ENGINE, choices=tuple(ENGINES))
    enq.add_argument("--effort", help="effort level (default: engine default)")
    enq.add_argument("--instruction", dest="instruction_id", help="instruction id or published name (default: cockpit default)")
    enq.add_argument("--service-tier", choices=("standard", "priority"))
    enq.add_argument("--timeout-minutes", type=int, default=models.TIMEOUT_MINUTES_DEFAULT)
    enq.add_argument("--deals", nargs="*", help="deal slugs to enqueue")
    enq.add_argument("--all-pending", action="store_true", help="enqueue every visible deal with no extraction yet")
    enq.add_argument("--no-skip-active", action="store_true", help="enqueue even if the deal already has an active job")
    enq.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.deals and not args.all_pending:
        parser.error("pass --deals SLUG ... or --all-pending")
    engine = ENGINES[args.engine]
    if args.effort and args.effort not in engine["efforts"]:
        parser.error(f"{args.engine} supports {', '.join(engine['efforts'])}")
    lo, hi = models.TIMEOUT_MINUTES_BOUNDS
    if not lo <= args.timeout_minutes <= hi:
        parser.error(f"the time limit must be {lo} to {hi} minutes")
    try:
        models.normalize_service_tier(engine["provider"], args.service_tier)
    except ValueError as exc:
        parser.error(str(exc))
    from cockpit import data
    ck = data.Cockpit(args.repo_root.resolve())
    hidden = ck.deals.hidden()
    active = ck.runs.active_jobs_all()
    if args.all_pending:
        all_slugs = sorted(set(ck.workspace.catalog()["deals"]) | {r["slug"] for r in ck.deals.added()})
        targets = [s for s in all_slugs if s not in hidden and ck.workspace.item(s).get("pending")]
    else:
        targets = list(args.deals)
    req: dict[str, Any] = {"action": "extract", "engine": args.engine, "timeout_minutes": args.timeout_minutes}
    if args.effort: req["effort"] = args.effort
    if args.service_tier: req["service_tier"] = args.service_tier
    enqueued, skipped = [], []
    try:
        # A change to the default or a draft cannot silently split one batch in two.
        guide = ck.instructions.resolve(args.instruction_id, read_only=args.dry_run)
        req.update(instruction_id=guide["id"], instruction_sha256=guide["sha256"], schema_sha256=spec.schema_sha256())
        for slug in targets:
            if not args.no_skip_active and active.get(slug, 0) > 0:
                skipped.append(slug)
                continue
            if not args.dry_run:
                ck.runs.job_action(slug, args.user, req)
            else:
                ck.workspace.item(slug)
            enqueued.append(slug)
    except (WorkspaceError, data.DealNotFound) as exc:
        print(f"runs.py: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"enqueued": enqueued, "skipped_active": skipped, "dry_run": args.dry_run,
                      "engine": args.engine, "model": engine["model"],
                      "instruction_version": spec.INSTRUCTION_VERSION, "instruction_sha256": req.get("instruction_sha256"),
                      "schema_sha256": spec.schema_sha256(),
                      "effort": args.effort or DEFAULT_EFFORT[args.engine], "schema_version": spec.SCHEMA_VERSION}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
