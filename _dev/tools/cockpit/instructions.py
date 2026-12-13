"""Instruction versions for the cockpit: drafts, published versions and the default.

Texts are stored by SHA-256 under `_dev/cockpit/state/instructions/` and never replaced, so a
run that names a hash always finds the exact text it was given. Published versions never
change; a draft keeps a history of its saves. A schema cutover imports the new
repository guide and retires incompatible defaults without rewriting history.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from cockpit.workspace import Conflict, Missing, Workspace, WorkspaceError, _now
from ledger import spec

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS instructions (id TEXT PRIMARY KEY, name TEXT UNIQUE, status TEXT NOT NULL, parent_id TEXT, sha256 TEXT NOT NULL, note TEXT, created_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL, published_by TEXT, published_at TEXT)",
    "CREATE TABLE IF NOT EXISTS instruction_edits (instruction_id TEXT NOT NULL, seq INTEGER NOT NULL, sha256 TEXT NOT NULL, author TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (instruction_id, seq))",
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL)",
)
REPOSITORY_INSTRUCTION = "SEC_Deal_Ledger_Extraction_Instruction.md"
NAME_MAX = 40
NAME_RE = re.compile(rf"[A-Za-z0-9._ -]{{1,{NAME_MAX}}}\Z")
ID_RE = re.compile(r"[0-9a-f]{12}\Z")
SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
MAX_TEXT = 400 * 1024
MAX_NOTE = 2000
NAMES = {"austin": "Austin", "alex": "Alex", "local": "Local", "system": "System"}


def ensure_schema(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA:
        conn.execute(statement)
    conn.commit()


header_version = spec.header_version


def label(row: sqlite3.Row) -> str:
    if row["status"] == "published":
        return row["name"]
    return f"draft {row['sha256'][:7]} ({NAMES.get(row['created_by'], row['created_by'])})"


def same_instruction_text(a_sha256: str | None, b_sha256: str | None) -> bool | None:
    """Strict SHA-256 equality between two instruction texts; None if either hash is missing/invalid.

    Never falls back to instruction name, label, or id.
    """
    if not isinstance(a_sha256, str) or not isinstance(b_sha256, str):
        return None
    left = a_sha256.strip().lower()
    right = b_sha256.strip().lower()
    if not SHA_RE.fullmatch(left) or not SHA_RE.fullmatch(right):
        return None
    return left == right


def default_readonly(state_root: Path) -> dict[str, Any] | None:
    """Read-only lookup of the default published instruction from state_root/workspace.sqlite3.

    Returns None when the database, tables, or default published instruction do not exist,
    and never creates workspace.sqlite3 or any directory.
    """
    db_path = Path(state_root) / "workspace.sqlite3"
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        setting = conn.execute("SELECT value, updated_by FROM settings WHERE key='default_instruction'").fetchone()
        if setting is None:
            return None
        row = conn.execute(
            "SELECT * FROM instructions WHERE id=? AND status='published'",
            (setting["value"],),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "label": label(row),
            "status": row["status"],
            "sha256": row["sha256"],
            "note": row["note"],
            "published_by": row["published_by"],
            "published_at": row["published_at"],
            "is_default": True,
            "selected_by": setting["updated_by"],
        }
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


class Instructions:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.store = workspace.db_path.parent / "instructions"

    # ---- storage ------------------------------------------------------------------

    def path(self, sha: str) -> Path:
        if not SHA_RE.fullmatch(sha or ""):
            raise WorkspaceError("invalid instruction hash")
        return self.store / f"{sha}.md"

    def put(self, text: str) -> str:
        """Store a text under its hash (atomically, never replacing an existing copy)."""
        data = text.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        target = self.path(sha)
        if not target.is_file():
            self.store.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
            temporary.write_bytes(data)
            os.replace(temporary, target)
        return sha

    def text(self, sha: str) -> str:
        path = self.path(sha)
        # Imported catalogs can predate the first write that seeds this store.
        # Accept the repository copy only if its exact bytes match the recorded hash.
        source = path if path.is_file() else self.workspace.root / REPOSITORY_INSTRUCTION
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise WorkspaceError(f"stored instruction {sha[:7]} does not match its hash")
        return data.decode("utf-8")

    def _connect(self) -> sqlite3.Connection:
        conn = self.workspace._connect(write=True)
        assert conn is not None
        try:
            self._seed(conn)
        except Exception:
            conn.close()
            raise
        return conn

    def _compatible(self, sha: str) -> bool:
        try:
            return spec.instruction_compatible(self.text(sha))
        except (OSError, ValueError, WorkspaceError):
            return False

    def _seed(self, conn: sqlite3.Connection) -> None:
        """Refresh system defaults. Keep an explicit human choice if it is compatible."""
        source = self.workspace.root / REPOSITORY_INSTRUCTION
        if not source.is_file():
            return
        text = source.read_bytes().decode("utf-8")
        if not spec.instruction_compatible(text):
            return
        sha = self.put(text)

        def current():
            return conn.execute(
                "SELECT i.sha256, s.updated_by FROM settings s JOIN instructions i ON i.id=s.value "
                "WHERE s.key='default_instruction' AND i.status='published'"
            ).fetchone()

        default = current()
        if default and default["sha256"] == sha:
            return
        if (default and default["updated_by"] != "system" and self._compatible(default["sha256"])
                and conn.execute("SELECT 1 FROM instructions WHERE status='published' AND sha256=?", (sha,)).fetchone()):
            return
        now = _now()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT id FROM instructions WHERE status='published' AND sha256=?", (sha,)).fetchone()
            if row:
                ident = row["id"]
            else:
                ident = sha[:12]
                name = spec.INSTRUCTION_VERSION
                if conn.execute("SELECT 1 FROM instructions WHERE lower(name)=lower(?)", (name,)).fetchone():
                    name += f" {sha[:7]}"
                conn.execute("INSERT INTO instructions VALUES (?,?,'published',NULL,?,?,'system',?,'system',?,'system',?)",
                             (ident, name, sha, f"Imported from {REPOSITORY_INSTRUCTION} in the repository.", now, now, now))
                conn.execute("INSERT INTO instruction_edits VALUES (?,1,?,'system',?)", (ident, sha, now))
            default = current()
            if not default or default["updated_by"] == "system" or not self._compatible(default["sha256"]):
                conn.execute("INSERT OR REPLACE INTO settings VALUES ('default_instruction', ?, 'system', ?)", (ident, now))
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _transaction(self, action):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            value = action(conn)
            conn.commit()
            return value
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- reads --------------------------------------------------------------------

    def default_id(self, conn: sqlite3.Connection) -> str | None:
        row = conn.execute("SELECT value FROM settings WHERE key='default_instruction'").fetchone()
        return row["value"] if row else None

    def _row(self, conn: sqlite3.Connection, ident: Any) -> sqlite3.Row:
        if not isinstance(ident, str) or not ID_RE.fullmatch(ident):
            raise WorkspaceError("invalid instruction id")
        row = conn.execute("SELECT * FROM instructions WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise Missing("unknown instruction")
        return row

    def _item(self, conn: sqlite3.Connection, row: sqlite3.Row, default: str | None) -> dict[str, Any]:
        parent = conn.execute("SELECT * FROM instructions WHERE id=?", (row["parent_id"],)).fetchone() if row["parent_id"] else None
        edits = conn.execute("SELECT COUNT(*) AS n FROM instruction_edits WHERE instruction_id=?", (row["id"],)).fetchone()["n"]
        return {key: row[key] for key in ("id", "name", "status", "parent_id", "sha256", "note", "created_by", "created_at", "updated_by", "updated_at", "published_by", "published_at")} | {
            "label": label(row), "parent_label": label(parent) if parent else None, "is_default": row["id"] == default,
            "compatible": self._compatible(row["sha256"]), "edits": edits}

    def list(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            default = self.default_id(conn)
            rows = conn.execute("SELECT * FROM instructions ORDER BY status='draft', COALESCE(published_at, updated_at) DESC, rowid DESC").fetchall()
            return {"default_id": default, "schema_version": spec.SCHEMA_VERSION, "schema_sha256": spec.schema_sha256(),
                    "items": [self._item(conn, row, default) for row in rows]}
        finally:
            conn.close()

    def detail(self, ident: str, seq: int | None = None) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._row(conn, ident)
            history = [dict(edit) for edit in conn.execute("SELECT seq, sha256, author, at FROM instruction_edits WHERE instruction_id=? ORDER BY seq", (ident,))]
            sha = row["sha256"]
            if seq is not None:
                sha = next((edit["sha256"] for edit in history if edit["seq"] == seq), None)
                if sha is None:
                    raise Missing("unknown edit")
            parent = conn.execute("SELECT sha256 FROM instructions WHERE id=?", (row["parent_id"],)).fetchone() if row["parent_id"] else None
            return {"item": self._item(conn, row, self.default_id(conn)), "seq": seq, "text": self.text(sha),
                    "parent_text": self.text(parent["sha256"]) if parent else None, "history": history}
        finally:
            conn.close()

    def resolve(self, ident: Any, *, read_only: bool = False) -> dict[str, Any]:
        """The instruction a run will get, frozen now: id, label, published name and text hash."""
        if read_only and ident is None:
            preferred = default_readonly(self.workspace.db_path.parent)
            if preferred and preferred["selected_by"] != "system" and self._compatible(preferred["sha256"]):
                ident = preferred["id"]
        conn = self.workspace.readonly_connection() if read_only else self._connect()
        try:
            if ident is None and not read_only:
                ident = self.default_id(conn)
                if ident is None:
                    raise Conflict("no default instruction")
            row = None
            if conn and isinstance(ident, str):
                row = conn.execute("SELECT * FROM instructions WHERE id=?", (ident,)).fetchone()
                if not row:
                    row = conn.execute("SELECT * FROM instructions WHERE status='published' AND lower(name)=lower(?)", (ident,)).fetchone()
            if read_only and not row:
                # Preview the guide _seed would publish, without creating state or changing the default.
                path = self.workspace.root / REPOSITORY_INSTRUCTION
                source = path.read_bytes() if path.is_file() else b""
                sha = hashlib.sha256(source).hexdigest()
                if ident in (None, spec.INSTRUCTION_VERSION, sha[:12]) and spec.instruction_compatible(source.decode("utf-8")):
                    return {"id": sha[:12], "name": spec.INSTRUCTION_VERSION, "label": spec.INSTRUCTION_VERSION,
                            "status": "published", "sha256": sha, "version": spec.INSTRUCTION_VERSION}
            if not row:
                raise Missing("unknown instruction")
            if not self._compatible(row["sha256"]):
                raise Conflict(f"Choose an intact instruction for {spec.INSTRUCTION_VERSION} and {spec.SCHEMA_VERSION}.")
            return {"id": row["id"], "label": label(row), "name": row["name"], "status": row["status"],
                    "sha256": row["sha256"], "version": spec.INSTRUCTION_VERSION}
        finally:
            if conn:
                conn.close()

    # ---- writes -------------------------------------------------------------------

    def request(self, user: str, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkspaceError("invalid request")
        action = body.get("action")
        from cockpit import trace

        if action == "draft":
            source = body.get("from")

            def create(conn: sqlite3.Connection) -> str:
                parent = self._row(conn, source)
                ident = uuid.uuid4().hex[:12]
                now = _now()
                conn.execute("INSERT INTO instructions VALUES (?,NULL,'draft',?,?,NULL,?,?,?,?,NULL,NULL)", (ident, parent["id"], parent["sha256"], user, now, user, now))
                conn.execute("INSERT INTO instruction_edits VALUES (?,1,?,?,?)", (ident, parent["sha256"], user, now))
                draft = conn.execute("SELECT * FROM instructions WHERE id=?", (ident,)).fetchone()
                trace._activity(conn, "", user, "instruction_draft", summary=f"Started {label(draft)} from {label(parent)}", at=now)
                return ident
            return self.detail(self._transaction(create))

        if action == "save":
            text, base = body.get("text"), body.get("base_sha256")
            if not isinstance(text, str) or not text or len(text.encode("utf-8")) > MAX_TEXT:
                raise WorkspaceError(f"instruction text must be 1 character to {MAX_TEXT // 1024} KB")
            sha = self.put(text)

            def save(conn: sqlite3.Connection) -> None:
                row = self._row(conn, body.get("id"))
                if row["status"] != "draft":
                    raise Conflict("published instructions cannot be changed; start a draft from it")
                if base != row["sha256"]:
                    raise Conflict("someone saved this draft since you opened it")
                if sha == row["sha256"]:
                    return
                now = _now()
                seq = conn.execute("SELECT MAX(seq) AS n FROM instruction_edits WHERE instruction_id=?", (row["id"],)).fetchone()["n"] + 1
                conn.execute("UPDATE instructions SET sha256=?, updated_by=?, updated_at=? WHERE id=?", (sha, user, now, row["id"]))
                conn.execute("INSERT INTO instruction_edits VALUES (?,?,?,?,?)", (row["id"], seq, sha, user, now))
            self._transaction(save)
            return self.detail(body["id"])

        if action == "publish":
            base = body.get("base_sha256")
            name, note = body.get("name"), body.get("note")
            name = name.strip() if isinstance(name, str) else ""
            note = note.strip() if isinstance(note, str) else ""
            if not NAME_RE.fullmatch(name):
                raise WorkspaceError("name must be 1 to 40 letters, digits, spaces, dots, dashes or underscores")
            if not 1 <= len(note) <= MAX_NOTE:
                raise WorkspaceError(f"a change note of 1 to {MAX_NOTE} characters is required")

            def publish(conn: sqlite3.Connection) -> None:
                row = self._row(conn, body.get("id"))
                if row["status"] != "draft":
                    raise Conflict("already published")
                if base != row["sha256"]:
                    raise Conflict("someone saved this draft since you opened it; reload before publishing")
                if conn.execute("SELECT 1 FROM instructions WHERE lower(name)=lower(?)", (name,)).fetchone():
                    raise Conflict(f"the name {name} is already used")
                now = _now()
                conn.execute("UPDATE instructions SET name=?, status='published', note=?, published_by=?, published_at=?, updated_by=?, updated_at=? WHERE id=?",
                             (name, note, user, now, user, now, row["id"]))
                trace._activity(conn, "", user, "instruction_published", summary=f"Published {name}: {note}"[:500], at=now)
            self._transaction(publish)
            return self.detail(body["id"])

        if action == "default":
            def make_default(conn: sqlite3.Connection) -> None:
                row = self._row(conn, body.get("id"))
                if row["status"] != "published":
                    raise Conflict("only a published instruction can be the default; publish the draft first")
                if not self._compatible(row["sha256"]):
                    raise Conflict(f"The default instruction must match {spec.INSTRUCTION_VERSION} and {spec.SCHEMA_VERSION}.")
                if self.default_id(conn) == row["id"]:
                    raise Conflict(f"{row['name']} is already the default")
                now = _now()
                conn.execute("INSERT INTO settings VALUES ('default_instruction', ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                             (row["id"], user, now))
                trace._activity(conn, "", user, "instruction_default", summary=f"Made {row['name']} the default instruction", at=now)
            self._transaction(make_default)
            return self.list()

        raise WorkspaceError("unknown instruction action")
