"""Comments, activity and 'since your last visit' state for shared JSON working copies.

Everything lives in the workspace SQLite file beside the revisions. Reads tolerate a
missing database or missing tables and never create either; writes run in one
transaction with their activity row.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any

from cockpit import data
from ledger import derive, spec, validate
from cockpit.workspace import (
    SECTIONS,
    SHEETS,
    Conflict,
    Missing,
    Workspace,
    WorkspaceError,
    _now,
    add_column,
    all_entity_ids,
    has_column,
    record_label,
)

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, slug TEXT NOT NULL, target_kind TEXT NOT NULL CHECK (target_kind IN ('deal','row')), target_sheet TEXT, target_uid TEXT, base_id TEXT, target_label TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL, resolved_by TEXT, resolved_at TEXT)",
    "CREATE TABLE IF NOT EXISTS comments (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES threads(id), parent_id TEXT, actor TEXT NOT NULL, at TEXT NOT NULL, body TEXT NOT NULL, edited_at TEXT, deleted_by TEXT, deleted_at TEXT)",
    "CREATE TABLE IF NOT EXISTS comment_edits (comment_id TEXT NOT NULL, at TEXT NOT NULL, previous_body TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL, kind TEXT NOT NULL, revision INTEGER, thread_id TEXT, comment_id TEXT, summary TEXT NOT NULL, version_id TEXT)",
    "CREATE TABLE IF NOT EXISTS seen (user TEXT NOT NULL, slug TEXT NOT NULL, activity_id INTEGER NOT NULL, at TEXT NOT NULL, PRIMARY KEY (user, slug))",
    "CREATE TABLE IF NOT EXISTS deal_review (slug TEXT PRIMARY KEY, status TEXT NOT NULL, revision INTEGER NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS activity_slug ON activity (slug, id)",
    "CREATE INDEX IF NOT EXISTS threads_slug ON threads (slug)",
    "CREATE INDEX IF NOT EXISTS comments_thread ON comments (thread_id)",
)
EDIT_KINDS = ("revision", "restore", "rebase")
RUN_KINDS = ("extraction", "extraction_failed")
COMMENT_KINDS = ("comment", "reply")
INSTRUCTION_KINDS = ("instruction_draft", "instruction_published", "instruction_default")
KINDS = (
    EDIT_KINDS
    + COMMENT_KINDS
    + RUN_KINDS
    + INSTRUCTION_KINDS
    + ("resolve", "reopen", "comment_edit", "comment_delete", "hide", "unhide", "deal_added", "hide_deal", "unhide_deal", "deal_review")
)
MAX_BODY = 20000
# Single shared deal review sign-off per deal (PRIMARY KEY (slug)).
DEAL_STATUSES = {"unreviewed": "Unreviewed", "in_review": "In review", "reviewed": "Reviewed"}


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the trace tables if absent. Called on every write connection."""
    for statement in SCHEMA:
        conn.execute(statement)
    add_column(conn, "deal_review", "review_sha256", "TEXT")
    add_column(conn, "activity", "version_id", "TEXT")
    add_column(conn, "threads", "base_id", "TEXT")
    conn.commit()


def record_revision(conn: sqlite3.Connection, slug: str, actor: str, revision: int, reason: str, kind: str, at: str) -> None:
    """Called by Workspace.edit inside its transaction, with the revision's own timestamp."""
    _activity(conn, slug, actor, kind, revision=revision, summary=_summary(reason), at=at)


def _summary(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= 140 else line[:139] + "…"


def _activity(
    conn: sqlite3.Connection,
    slug: str,
    actor: str,
    kind: str,
    *,
    revision: int | None = None,
    thread_id: str | None = None,
    comment_id: str | None = None,
    summary: str = "",
    at: str | None = None,
    version_id: str | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO activity (slug, at, actor, kind, revision, thread_id, comment_id, summary, version_id) VALUES (?,?,?,?,?,?,?,?,?)",
        (slug, at or _now(), actor, kind, revision, thread_id, comment_id, summary, version_id),
    )
    return int(cursor.lastrowid)


def _insert_thread(
    conn: sqlite3.Connection,
    slug: str,
    kind: str,
    sheet: str | None,
    uid: str | None,
    base_id: str | None,
    label: str,
    actor: str,
    at: str,
) -> str:
    ident = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO threads (id, slug, target_kind, target_sheet, target_uid, base_id, target_label, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (ident, slug, kind, sheet, uid, base_id, label, actor, at),
    )
    return ident


def _insert_comment(
    conn: sqlite3.Connection,
    thread: str,
    parent: str | None,
    actor: str,
    at: str,
    body: str,
) -> str:
    ident = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO comments (id, thread_id, parent_id, actor, at, body) VALUES (?,?,?,?,?,?)",
        (ident, thread, parent, actor, at, body),
    )
    return ident


def _body(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_BODY:
        raise WorkspaceError(f"comment must be 1 to {MAX_BODY} characters")
    return value.strip()


def _rows(conn: sqlite3.Connection | None, query: str, params: tuple = ()) -> list[sqlite3.Row]:
    if conn is None:
        return []
    try:
        return conn.execute(query, params).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc).startswith("no such table:"):
            return []
        raise


def _review_hash(ws: Workspace, slug: str, doc, base, derived=None) -> str:
    """Bind an approval to the actual assignment, ledger and calculated observations."""
    _, path, entry = ws.cockpit.resolve(slug)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != (entry.get("sha256") or "").strip().lower() or digest != (base.get("filing_sha256") or digest):
        raise Conflict("The filing differs from the source for this revision.")
    if not ws.current_contract(base) or not ws.compatible(doc, base):
        raise Conflict("Verify the original schema and instruction before review.")
    if not spec.instruction_compatible(ws.cockpit.instructions.text(base["instruction_sha256"])):
        raise Conflict("The extraction guide is incompatible with the current schema.")
    if derived is None:
        derived = vars(derive.derive_deal(doc, slug=slug))
    evidence = [
        slug, base["id"], base["sha256"], ws.schema_hash(base), base["instruction_sha256"],
        digest, entry.get("date_filed"), spec.schema_sha256(), validate.CHECKER_VERSION, derive.DERIVE_VERSION,
        doc, list(data.economic_rows(derived)),
    ]
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _review_status(current: int, last_rebase: int, row: sqlite3.Row | None, *, outdated: bool = False) -> dict[str, Any]:
    recorded = row and row["status"]
    changed = bool(recorded and current != row["revision"])
    status = recorded
    if not recorded or changed:
        status = "in_review" if current > last_rebase else "unreviewed"
    elif outdated:
        status = "in_review"
    return {
        "status": status,
        "recorded_status": recorded,
        "revision": row["revision"] if recorded else None,
        "actor": row["actor"] if recorded else None,
        "at": row["at"] if recorded else None,
        "current_revision": current,
        "edited_since": changed and recorded == "reviewed" and row["revision"] >= last_rebase,
        "outdated": outdated,
    }


def _deal_reviews(conn: sqlite3.Connection | None, workspace: Workspace, slug: str | None = None) -> dict[str, dict[str, Any]]:
    digest = "d.review_sha256" if has_column(conn, "deal_review", "review_sha256") else "NULL"
    slugs = "SELECT slug FROM revisions UNION SELECT slug FROM deal_review" if slug is None else "SELECT ? AS slug"
    rows = _rows(
        conn,
        f"""
        SELECT s.slug, d.status, d.revision, d.actor, d.at, {digest} AS review_sha256,
               (SELECT MAX(r.revision) FROM revisions r WHERE r.slug=s.slug) AS current_revision,
               (SELECT MAX(a.revision) FROM activity a WHERE a.slug=s.slug AND a.kind='rebase') AS last_rebase
        FROM ({slugs}) s LEFT JOIN deal_review d ON d.slug=s.slug
        """,
        () if slug is None else (slug,),
    )
    results = {}
    for row in rows:
        name, revision = row["slug"], row["current_revision"] or 0
        outdated = False
        if row["status"] == "reviewed" and row["revision"] == revision:
            try:
                state, _, base = workspace._state(name, workspace.item(name), conn)
                outdated = not row["review_sha256"] or row["review_sha256"] != _review_hash(workspace, name, state["doc"], base)
            except (OSError, LookupError, ValueError, TypeError, AttributeError, derive.DeriveError):
                outdated = True
        results[name] = _review_status(revision, row["last_rebase"] or 0, row, outdated=outdated)
    return results


def _deal_review(conn: sqlite3.Connection | None, slug: str, workspace: Workspace) -> dict[str, Any]:
    return _deal_reviews(conn, workspace, slug).get(slug, _review_status(0, 0, None))


class Trace:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    # ---- reads ---------------------------------------------------------------

    def _seen(self, conn: sqlite3.Connection | None, user: str, slug: str) -> dict[str, Any] | None:
        if user == "unknown":
            return None
        found = _rows(conn, "SELECT activity_id, at FROM seen WHERE user=? AND slug=?", (user, slug))
        if not found:
            return None
        activity_id = found[0]["activity_id"]
        revision = _rows(
            conn,
            "SELECT MAX(revision) AS r FROM activity WHERE slug=? AND id<=? AND revision IS NOT NULL",
            (slug, activity_id),
        )
        return {"activity_id": activity_id, "revision": (revision[0]["r"] if revision else None) or 0, "at": found[0]["at"]}

    def deal_extras(self, slug: str, user: str, version: str = "working") -> dict[str, Any]:
        """Additions to GET /api/deal: field authors, thread counts and the reader's seen marker."""
        conn = self.workspace.readonly_connection()
        try:
            # Credit and row threads belong to the working copy's current base; credit restarts after a rebase.
            latest = self.workspace._latest(conn, slug)
            base_id = latest["base_id"] if latest else self.workspace.item(slug).get("default_base")
            authors: dict[str, dict[str, Any]] = {}
            if version == "working":
                for row in _rows(
                    conn,
                    "SELECT revision, at, actor, changes FROM revisions WHERE slug=? AND base_id=? AND revision > "
                    "COALESCE((SELECT MAX(revision) FROM activity WHERE slug=? AND kind='rebase'), 0) ORDER BY revision",
                    (slug, base_id, slug),
                ):
                    for change in json.loads(row["changes"]):
                        eid = change.get("id") or change.get("uid")
                        sec = change.get("section") or change.get("sheet")
                        kind = change.get("type")
                        stamp = {"actor": row["actor"], "at": row["at"], "revision": row["revision"]}
                        if kind == "update" and (sec in SECTIONS or sec == "deal") and eid:
                            authors.setdefault(eid, {})[change["field"]] = stamp
                        elif kind == "insert" and eid:
                            authors[eid] = {field: stamp for field in (change.get("after") or {})}
                        elif kind == "delete" and eid:
                            authors.pop(eid, None)
            counts: dict[str, dict[str, int]] = {}
            thread_query = (
                "SELECT target_kind, target_uid, resolved_at FROM threads WHERE slug=? AND (target_kind='deal' OR base_id=?)"
                if has_column(conn, "threads", "base_id")
                else "SELECT target_kind, target_uid, resolved_at FROM threads WHERE slug=? AND target_kind='deal'"
            )
            thread_params = (slug, base_id) if has_column(conn, "threads", "base_id") else (slug,)
            for row in _rows(conn, thread_query, thread_params):
                key = row["target_uid"] if row["target_kind"] != "deal" else "deal"
                entry = counts.setdefault(key, {"open": 0, "resolved": 0})
                entry["resolved" if row["resolved_at"] else "open"] += 1
            return {
                "field_authors": authors,
                "thread_counts": counts,
                "seen": self._seen(conn, user, slug),
                "deal_review": _deal_review(conn, slug, self.workspace),
            }
        finally:
            if conn:
                conn.close()

    def _unseen(self, user: str, slug: str | None = None) -> dict[str, dict[str, Any]]:
        if user == "unknown":
            return {}
        conn = self.workspace.readonly_connection()
        try:
            slugs = "SELECT slug FROM activity WHERE slug<>'' UNION SELECT slug FROM seen WHERE user=?" if slug is None else "SELECT ? AS slug"
            rows = _rows(
                conn,
                f"""
                WITH deals AS ({slugs})
                SELECT d.slug, a.actor, a.kind, COALESCE(MAX(a.id), 0) AS latest, s.at AS since,
                       SUM(a.actor<>? AND a.id>COALESCE(s.activity_id, 0)) AS n
                FROM deals d LEFT JOIN seen s ON s.slug=d.slug AND s.user=?
                             LEFT JOIN activity a ON a.slug=d.slug
                GROUP BY d.slug, a.actor, a.kind
                """,
                (user if slug is None else slug, user, user),
            )
            result: dict[str, dict[str, Any]] = {}
            for row in rows:
                entry = result.setdefault(row["slug"], {"since": row["since"], "by": {}, "latest_activity_id": 0})
                entry["latest_activity_id"] = max(entry["latest_activity_id"], row["latest"])
                if not row["n"]:
                    continue
                kind = row["kind"]
                if kind in EDIT_KINDS:
                    category = "edits"
                elif kind in COMMENT_KINDS:
                    category = "comments"
                elif kind in RUN_KINDS:
                    category = "runs"
                else:
                    continue
                counts = entry["by"].setdefault(row["actor"], {"edits": 0, "comments": 0, "runs": 0})
                counts[category] += row["n"]
            return result
        finally:
            if conn:
                conn.close()

    def unseen_all(self, user: str) -> dict[str, dict[str, Any]]:
        return self._unseen(user)

    def unseen(self, slug: str, user: str) -> dict[str, Any] | None:
        if user == "unknown":
            return None
        return self._unseen(user, slug).get(slug, {"since": None, "by": {}, "latest_activity_id": 0})

    def deal_reviews_all(self) -> dict[str, dict[str, Any]]:
        conn = self.workspace.readonly_connection()
        try:
            return _deal_reviews(conn, self.workspace)
        finally:
            if conn:
                conn.close()

    def deal_review(self, slug: str) -> dict[str, Any]:
        conn = self.workspace.readonly_connection()
        try:
            return _deal_review(conn, slug, self.workspace)
        finally:
            if conn:
                conn.close()

    def comments(self, slug: str) -> dict[str, Any]:
        item = self.workspace.item(slug)
        conn = self.workspace.readonly_connection()
        try:
            return self._threads(conn, slug, item)
        finally:
            if conn:
                conn.close()

    def _threads(self, conn: sqlite3.Connection | None, slug: str, item: dict[str, Any]) -> dict[str, Any]:
        threads = _rows(conn, "SELECT * FROM threads WHERE slug=? ORDER BY created_at, rowid", (slug,))
        if not threads:
            return {"threads": []}
        state, _, base = self.workspace._state(slug, item, conn)
        live = all_entity_ids(state["doc"])
        last_on_base = {
            row["base_id"]: row["revision"]
            for row in _rows(conn, "SELECT base_id, MAX(revision) AS revision FROM revisions WHERE slug=? GROUP BY base_id", (slug,))
        }
        edits = {row["comment_id"]: row["n"] for row in _rows(conn, "SELECT comment_id, COUNT(*) AS n FROM comment_edits GROUP BY comment_id")}
        comments: dict[str, list[dict[str, Any]]] = {}
        for c in _rows(
            conn,
            "SELECT c.* FROM comments c JOIN threads t ON c.thread_id=t.id WHERE t.slug=? ORDER BY c.at, c.rowid",
            (slug,),
        ):
            deleted = {"by": c["deleted_by"], "at": c["deleted_at"]} if c["deleted_at"] else None
            comments.setdefault(c["thread_id"], []).append({
                "id": c["id"],
                "parent_id": c["parent_id"],
                "actor": c["actor"],
                "at": c["at"],
                "body": "" if deleted else c["body"],
                "edited_at": c["edited_at"],
                "deleted": deleted,
                "edit_count": edits.get(c["id"], 0),
            })
        return {"threads": [self._thread_json(t, comments.get(t["id"], []), live, base["id"], last_on_base) for t in threads]}

    @staticmethod
    def _target(t: sqlite3.Row) -> dict[str, Any]:
        target: dict[str, Any] = {"kind": t["target_kind"], "label": t["target_label"]}
        if t["target_kind"] == "row":
            target["sheet"] = t["target_sheet"]
        if t["target_kind"] != "deal":
            target["uid"] = t["target_uid"]
        return target

    def _thread_json(
        self,
        t: sqlite3.Row,
        comments: list[dict[str, Any]],
        live: set[str],
        base_id: str,
        last_on_base: dict[str, int],
    ) -> dict[str, Any]:
        """A row thread belongs to the record on the base it was written on; on another base it is not attached."""
        thread_base = t["base_id"] if "base_id" in t.keys() else None
        other_base = t["target_kind"] == "row" and thread_base != base_id
        missing = other_base or (t["target_kind"] == "row" and t["target_uid"] not in live)
        context = (
            f"on an earlier base (revision {last_on_base.get(thread_base, 0)})" if other_base else "record removed"
        ) if missing else None
        return {
            "id": t["id"],
            "target": self._target(t),
            "target_missing": missing,
            "target_context": context,
            "created_by": t["created_by"],
            "created_at": t["created_at"],
            "resolved": {"by": t["resolved_by"], "at": t["resolved_at"]} if t["resolved_at"] else None,
            "comments": comments,
        }

    def activity(
        self,
        user: str,
        slug: str | None = None,
        *,
        actor: str | None = None,
        kind: str | None = None,
        before: int | None = None,
        limit: int = 200,
        account: bool = False,
    ) -> dict[str, Any]:
        """A deal's feed, or with account=True the account-wide feed, newest first."""
        catalog = self.workspace.catalog()["deals"]
        if slug is not None:
            self.workspace.item(slug)
        conn = self.workspace.readonly_connection()
        try:
            clauses, params = [], []
            for column, value in (("a.slug", slug), ("a.actor", actor), ("a.kind", kind)):
                if value:
                    clauses.append(f"{column}=?")
                    params.append(value)
            if not slug:
                listed = [*catalog, *(row["slug"] for row in self.workspace.cockpit.deals.added())]
                clauses.append(f"(a.slug='' OR a.slug IN ({','.join('?' * len(listed))}))")
                params.extend(listed)
            if before is not None:
                clauses.append("a.id<?")
                params.append(before)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = _rows(
                conn,
                f"SELECT a.*, t.target_kind, t.target_sheet, t.target_uid, t.target_label "
                f"FROM activity a LEFT JOIN threads t ON a.thread_id=t.id {where} ORDER BY a.id DESC LIMIT ?",
                (*params, max(1, min(limit, 500))),
            )
            seen_cache: dict[str, dict[str, Any] | None] = {}
            items = []
            for row in rows:
                if row["slug"] not in seen_cache:
                    seen_cache[row["slug"]] = self._seen(conn, user, row["slug"])
                seen = seen_cache[row["slug"]]
                entry = {
                    "id": row["id"],
                    "at": row["at"],
                    "actor": row["actor"],
                    "kind": row["kind"],
                    "summary": row["summary"],
                    "revision": row["revision"],
                    "thread_id": row["thread_id"],
                    "comment_id": row["comment_id"],
                    "version_id": row["version_id"],
                    "unseen": user != "unknown" and row["actor"] != user and row["id"] > (seen["activity_id"] if seen else 0),
                }
                if row["target_kind"]:
                    entry["target"] = self._target(row)
                if account:
                    entry["slug"] = row["slug"]
                    entry["name"] = catalog.get(row["slug"], {}).get("name", row["slug"])
                items.append(entry)
            result: dict[str, Any] = {"items": items}
            if not account:
                result["seen"] = self._seen(conn, user, slug)
            return result
        finally:
            if conn:
                conn.close()

    # ---- writes --------------------------------------------------------------

    def _write(self) -> sqlite3.Connection:
        conn = self.workspace._connect(write=True)
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        return conn

    def comment(self, slug: str, request: dict[str, Any], actor: str) -> dict[str, Any]:
        item = self.workspace.item(slug)
        if item.get("pending"):
            raise Conflict("this deal has no extraction yet")
        if not isinstance(request, dict):
            raise WorkspaceError("comment action required")
        action = request.get("action")
        conn = self._write()
        try:
            now = _now()
            if action == "create":
                target = request.get("target")
                if not isinstance(target, dict):
                    raise WorkspaceError("target required")
                kind, body = target.get("kind"), _body(request.get("body"))
                sheet = uid = base_id = None
                if kind == "deal":
                    label = "Whole deal"
                elif kind == "row":
                    sheet = target.get("sheet") or target.get("section")
                    uid = target.get("uid") or target.get("id")
                    if sheet not in SHEETS:
                        raise WorkspaceError("unknown section")
                    state, _, base = self.workspace._state(slug, item, conn)
                    base_id = base["id"]
                    record = next(
                        (r for r in (state["doc"].get(sheet) or []) if isinstance(r, dict) and r.get("id") == uid),
                        None,
                    )
                    if record is None:
                        raise Missing("unknown entity id")
                    label = record_label(sheet, record, record)
                else:
                    raise WorkspaceError("invalid target kind")
                thread = _insert_thread(conn, slug, kind, sheet, uid, base_id, label, actor, now)
                comment = _insert_comment(conn, thread, None, actor, now, body)
                _activity(conn, slug, actor, "comment", thread_id=thread, comment_id=comment, summary=_summary(body), at=now)
            elif action in ("reply", "resolve", "reopen"):
                thread = conn.execute("SELECT * FROM threads WHERE id=? AND slug=?", (request.get("thread_id"), slug)).fetchone()
                if thread is None:
                    raise Missing("unknown thread")
                if action == "reply":
                    body = _body(request.get("body"))
                    first = conn.execute(
                        "SELECT id FROM comments WHERE thread_id=? AND parent_id IS NULL ORDER BY at, rowid LIMIT 1",
                        (thread["id"],),
                    ).fetchone()
                    if thread["resolved_at"]:
                        conn.execute("UPDATE threads SET resolved_by=NULL, resolved_at=NULL WHERE id=?", (thread["id"],))
                        _activity(conn, slug, actor, "reopen", thread_id=thread["id"], summary="Reopened by reply", at=now)
                    comment = _insert_comment(conn, thread["id"], first["id"] if first else None, actor, now, body)
                    _activity(conn, slug, actor, "reply", thread_id=thread["id"], comment_id=comment, summary=_summary(body), at=now)
                elif action == "resolve":
                    if thread["resolved_at"]:
                        raise Conflict("thread already resolved")
                    conn.execute("UPDATE threads SET resolved_by=?, resolved_at=? WHERE id=?", (actor, now, thread["id"]))
                    _activity(conn, slug, actor, "resolve", thread_id=thread["id"], summary="Resolved", at=now)
                else:
                    if not thread["resolved_at"]:
                        raise Conflict("thread is open")
                    conn.execute("UPDATE threads SET resolved_by=NULL, resolved_at=NULL WHERE id=?", (thread["id"],))
                    _activity(conn, slug, actor, "reopen", thread_id=thread["id"], summary="Reopened", at=now)
            elif action in ("edit", "delete"):
                comment = conn.execute(
                    "SELECT c.* FROM comments c JOIN threads t ON c.thread_id=t.id WHERE c.id=? AND t.slug=?",
                    (request.get("comment_id"), slug),
                ).fetchone()
                if comment is None:
                    raise Missing("unknown comment")
                if comment["actor"] != actor:
                    error = WorkspaceError("only the author may change a comment")
                    error.status = 403
                    raise error
                if comment["deleted_at"]:
                    raise Conflict("comment already deleted")
                if action == "edit":
                    body = _body(request.get("body"))
                    if body == comment["body"]:
                        raise WorkspaceError("no changes to save")
                    conn.execute("INSERT INTO comment_edits VALUES (?,?,?)", (comment["id"], now, comment["body"]))
                    conn.execute("UPDATE comments SET body=?, edited_at=? WHERE id=?", (body, now, comment["id"]))
                    _activity(conn, slug, actor, "comment_edit", thread_id=comment["thread_id"], comment_id=comment["id"], summary=_summary(body), at=now)
                else:
                    conn.execute("UPDATE comments SET deleted_by=?, deleted_at=? WHERE id=?", (actor, now, comment["id"]))
                    _activity(conn, slug, actor, "comment_delete", thread_id=comment["thread_id"], comment_id=comment["id"], summary="Comment deleted", at=now)
            else:
                raise WorkspaceError("unknown comment action")
            payload = self._threads(conn, slug, item)
            conn.commit()
            return payload
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def set_deal_review(self, slug: str, request: dict[str, Any], actor: str) -> dict[str, Any]:
        """Set the working copy's review status at the revision the person was looking at."""
        item = self.workspace.item(slug)
        if item.get("pending"):
            raise Conflict("this deal has no extraction yet")
        status = request.get("status") if isinstance(request, dict) else None
        revision = request.get("revision") if isinstance(request, dict) else None
        if status not in DEAL_STATUSES:
            raise WorkspaceError("invalid review status")
        if type(revision) is not int or revision < 0:
            raise WorkspaceError("revision required")
        conn = self._write()
        try:
            before = _deal_review(conn, slug, self.workspace)
            if revision != before["current_revision"]:
                raise Conflict("the working copy has changed; reload before setting its review status")
            review_sha = None
            if status == "reviewed":
                state, row, base = self.workspace._state(slug, item, conn)
                payload = self.workspace._payload(slug, item, state, row, base, "working", conn)
                if (request.get("base_sha256", base["sha256"]) != base["sha256"]
                        or request.get("derive_version", payload["derived"]["derive_version"]) != payload["derived"]["derive_version"]):
                    raise Conflict("The base or calculations changed. Reload before sign-off.")
                if not payload["compatible"]:
                    raise Conflict("Verify the original guide and schema before sign-off.")
                if payload["blocked"]:
                    raise Conflict("Resolve the ledger errors and verify the quotes before sign-off.")
                try:
                    review_sha = _review_hash(self.workspace, slug, state["doc"], base, payload["derived"])
                except (OSError, ValueError) as exc:
                    raise Conflict(f"Cannot verify the evidence for this review. {exc}") from exc
            if before["actor"] and before["status"] == status and before["revision"] == revision:
                raise WorkspaceError("no change to save")
            now = _now()
            conn.execute(
                "INSERT INTO deal_review (slug, status, revision, actor, at, review_sha256) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(slug) DO UPDATE SET status=excluded.status, revision=excluded.revision, "
                "actor=excluded.actor, at=excluded.at, review_sha256=excluded.review_sha256",
                (slug, status, revision, actor, now, review_sha),
            )
            _activity(conn, slug, actor, "deal_review", summary=f"Marked {DEAL_STATUSES[status].lower()} at revision {revision}", at=now)
            result = _deal_review(conn, slug, self.workspace)
            conn.commit()
            return {"deal_review": result}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark_seen(self, slug: str, request: dict[str, Any], user: str) -> dict[str, Any]:
        self.workspace.item(slug)
        activity_id = request.get("activity_id") if isinstance(request, dict) else None
        if type(activity_id) is not int or not 0 <= activity_id < 2**63:
            raise WorkspaceError("activity_id required")
        conn = self._write()
        try:
            if activity_id and not conn.execute("SELECT 1 FROM activity WHERE id=? AND slug=?", (activity_id, slug)).fetchone():
                raise Missing("unknown activity id")
            conn.execute(
                "INSERT INTO seen VALUES (?,?,?,?) ON CONFLICT(user, slug) DO UPDATE SET activity_id=excluded.activity_id, at=excluded.at",
                (user, slug, activity_id, _now()),
            )
            seen = self._seen(conn, user, slug)
            conn.commit()
            return {"seen": seen}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
