"""Catalog-backed, transactional editable copies of JSON deal ledgers."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

from cockpit import data
from ledger import derive, normalize, spec, validate

SECTIONS = ("processes", "parties", "events", "questions")
SHEETS = SECTIONS
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
# A past working revision, read only: "rev:0" is the starting base, "rev:N" is saved revision N.
REV_ID = re.compile(r"rev:(0|[1-9][0-9]*)\Z")
VERSION_FIELDS = (
    "id",
    "label",
    "instruction_version",
    "kind",
    "sha256",
    "review_status",
    "engine",
    "effort",
    "started_by",
    "started_at",
    "hidden",
    "checker",
)

# Guardrail #1: sparse booleans sourced from ledger.spec (const:true / const:false SSOT).
TRUE_ONLY_FLAGS = spec.TRUE_ONLY_FLAGS
FALSE_ONLY_FLAGS = spec.FALSE_ONLY_FLAGS


class WorkspaceError(ValueError):
    status = 400


class Conflict(WorkspaceError):
    status = 409


class Missing(WorkspaceError):
    status = 404


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def render_json(doc: dict[str, Any]) -> bytes:
    """Canonical UTF-8 pretty-printed LF JSON bytes for JSON."""
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def has_column(conn: sqlite3.Connection | None, table: str, column: str) -> bool:
    """Return True iff ``table`` exists and already has ``column``."""
    if conn is None:
        return False
    return column in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def add_column(conn: sqlite3.Connection, table: str, column: str, kind: str) -> None:
    """Add a column once; two connections migrating a fresh database at the same moment must not fail."""
    if has_column(conn, table, column):
        return
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc):
            raise


def _schema_structure(raw: bytes) -> str:
    """Ignore annotation text, never a property whose name happens to be 'description'."""
    def without_description(node):
        if isinstance(node.get("description"), str):
            del node["description"]
        return node
    return json.dumps(json.loads(raw, object_hook=without_description), sort_keys=True)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _query_rows(conn: sqlite3.Connection | None, query: str, params: tuple = ()) -> list[sqlite3.Row]:
    if conn is None:
        return []
    try:
        return conn.execute(query, params).fetchall()
    except sqlite3.OperationalError:
        return []


def all_entity_ids(doc: dict[str, Any] | None) -> set[str]:
    """Every entity ID present across processes, parties, events, and questions."""
    if not isinstance(doc, dict):
        return set()
    ids: set[str] = set()
    for section in SECTIONS:
        for item in doc.get(section) or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
                ids.add(item["id"])
    return ids


def record_label(section: str, previous: dict[str, Any] | None, current: dict[str, Any] | None) -> str:
    """A readable label for a JSON ledger entity, used in change lists and comment targets."""
    record = current or previous
    if record is None:
        return section
    if section == "deal":
        return "Deal facts"
    ident = str(record.get("id") or "?")
    if section == "events":
        when = str(record.get("date") or record.get("when") or "")
        party = str(record.get("party_id") or "")
        ev_type = spec.EVENT_TYPE_TO_EXCEL.get(str(record.get("event_type") or ""), str(record.get("event_type") or ""))
        parts = [f"Event {ident}"] + [p for p in (when, party, ev_type) if p]
        return " · ".join(parts)
    if section == "parties":
        name = str(record.get("name") or "").strip()
        return f"Party {ident} · {name}" if name else f"Party {ident}"
    if section == "processes":
        num = record.get("process_num")
        return f"Process {ident} (#{num if num is not None else '?'})"
    if section == "questions":
        return f"Question {ident}"
    return f"{section} {ident}"


def _check_json_value(value: Any, depth: int = 0) -> None:
    if depth > 12:
        raise WorkspaceError("nested value too deep")
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WorkspaceError("non-finite number is not allowed")
        return
    if isinstance(value, list):
        for item in value:
            _check_json_value(item, depth + 1)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise WorkspaceError("object keys must be strings")
            _check_json_value(v, depth + 1)
        return
    raise WorkspaceError(f"unsupported value type: {type(value).__name__}")


def _clean_edit(record: dict[str, Any], *, is_event: bool = False) -> dict[str, Any]:
    """A date edit replaces the old date range. All other defaults use the ledger normalizer."""
    if is_event and isinstance(record.get("date"), str) and record["date"].strip():
        for key in ("when", "date_from", "date_to"):
            record.pop(key, None)
    return normalize({"events": [record]})["events"][0] if is_event else normalize(record)


def schema_choices() -> dict[str, Any]:
    """Controlled vocabularies and display labels sourced directly from ledger.spec."""
    return {
        "readings": list(spec.FORMALITY_READINGS),
        "price_unit": list(spec.PRICE_UNITS),
        "adviser_role": list(spec.ADVISER_ROLES),
        "restart_basis": list(spec.RESTART_BASES),
        "opening_trigger": list(spec.ROUND_OPENING_TRIGGERS),
        "finality": list(spec.FINALITIES),
        "role": list(spec.PARTY_ROLES),
        "bidder_type": list(spec.BIDDER_TYPES),
        "ownership": list(spec.OWNERSHIP_TYPES),
        "stage": list(spec.EVENT_STAGES),
        "event_type": list(spec.EVENT_TYPES),
        "count_kind": list(spec.COUNT_KINDS),
        "upfront_kind": list(spec.UPFRONT_KINDS),
        "unpriced_basis": list(spec.UNPRICED_BASES),
        "stock_kind": list(spec.STOCK_KINDS),
        "due_diligence": list(spec.DUE_DILIGENCE_VALUES),
        "financing": list(spec.FINANCING_VALUES),
        "regulatory": list(spec.REGULATORY_VALUES),
        "exclusivity": list(spec.EXCLUSIVITY_VALUES),
        "deadline_outcome": list(spec.DEADLINE_OUTCOMES),
        "exit_reason": list(spec.EXIT_REASONS),
        "inferred_basis": list(spec.INFERRED_BASES),
        "inferred_event_types": sorted(spec.INFERRED_EVENT_TYPES),
        "basis_event_type": {k: spec.INFERRED_BASIS_TO_EVENT_TYPE[k] for k in spec.INFERRED_BASES},
        "group_change_action": list(spec.GROUP_CHANGE_ACTIONS),
        "activist_stance": list(spec.ACTIVIST_STANCES),
        "exclusivity_action": list(spec.EXCLUSIVITY_ACTIONS),
        "info_kind": list(spec.INFO_KINDS),
        "material_kind": list(spec.MATERIAL_KINDS),
        "question_kind": list(spec.QUESTION_KINDS),
        "cohort_link_event_types": sorted(spec.COHORT_LINK_EVENT_TYPES),
        "outside_cohorts_event_types": sorted(spec.OUTSIDE_COHORTS_EVENT_TYPES),
        "aggregate_cohort_link_event_types": sorted(spec.AGGREGATE_COHORT_LINK_EVENT_TYPES),
        "event_type_labels": dict(spec.EVENT_TYPE_TO_EXCEL),
        "finality_labels": dict(spec.FINALITY_TO_EXCEL),
        "bidder_type_labels": dict(spec.BIDDER_TYPE_TO_EXCEL),
        "exit_reason_labels": dict(spec.EXIT_REASON_TO_EXCEL),
        "deadline_outcome_labels": dict(spec.DEADLINE_OUTCOME_TO_EXCEL),
        "due_diligence_labels": dict(spec.DUE_DILIGENCE_TO_EXCEL),
        "financing_labels": dict(spec.FINANCING_TO_EXCEL),
        "regulatory_labels": dict(spec.REGULATORY_TO_EXCEL),
        "exclusivity_labels": dict(spec.EXCLUSIVITY_TO_EXCEL),
    }


def _next_id(used: set[str], section: str, values: dict[str, Any]) -> str:
    """One past the highest number ever used with the prefix, so a deleted record's id is never handed out again."""
    if section == "parties":
        prefix = spec.PARTY_ROLE_PREFIXES.get(str(values.get("role") or ""), "b")
    else:
        prefix = {"processes": "p", "events": "e", "questions": "q"}[section]
    number = re.compile(re.escape(prefix) + r"([0-9]+)\Z")
    top = max((int(found.group(1)) for found in map(number.match, used) if found), default=0)
    return f"{prefix}{top + 1}"


def _find_references(doc: dict[str, Any], section: str, target_id: str) -> list[str]:
    """Return sorted referencing IDs blocking deletion of target_id across all schema FK fields."""
    refs: set[str] = set()
    events = [ev for ev in (doc.get("events") or []) if isinstance(ev, dict)]
    if section == "parties":
        for ev in events:
            eid = str(ev.get("id") or "event")
            if ev.get("party_id") == target_id:
                refs.add(eid)
                continue
            hit = False
            for list_field in (
                "from_cohorts",
                "invited_ids",
                "excluded_ids",
                "recipient_party_ids",
                "excluded_party_ids",
            ):
                val = ev.get(list_field)
                if isinstance(val, list) and target_id in val:
                    hit = True
                    break
            if not hit:
                count_obj = ev.get("count")
                if isinstance(count_obj, dict):
                    val = count_obj.get("named_ids")
                    if isinstance(val, list) and target_id in val:
                        hit = True
            if not hit:
                gc = ev.get("group_change")
                if isinstance(gc, dict):
                    for list_field in ("from_party_ids", "to_party_ids"):
                        val = gc.get(list_field)
                        if isinstance(val, list) and target_id in val:
                            hit = True
                            break
            if hit:
                refs.add(eid)
    elif section == "processes":
        for ev in events:
            if ev.get("process_id") == target_id:
                refs.add(str(ev.get("id") or "event"))
    elif section == "events":
        target_ev = next((ev for ev in events if ev.get("id") == target_id), None)
        opened_round_id = (
            target_ev.get("round_id")
            if isinstance(target_ev, dict)
            and target_ev.get("event_type") == "round_opened"
            and isinstance(target_ev.get("round_id"), str)
            and target_ev.get("round_id")
            else None
        )
        other_opener = (
            any(
                ev.get("id") != target_id
                and ev.get("event_type") == "round_opened"
                and ev.get("round_id") == opened_round_id
                for ev in events
            )
            if opened_round_id
            else False
        )
        resolved = spec.resolve_bid_terms(events)
        for ev in events:
            if ev.get("id") == target_id:
                continue
            eid = str(ev.get("id") or "event")
            if (
                ev.get("same_offer_as") == target_id
                or ev.get("alternative_to") == target_id
                or ev.get("request_id") == target_id
                or resolved.get(str(ev.get("id") or ""), {}).get("effective_same_offer_as") == target_id
            ):
                refs.add(eid)
            if opened_round_id and not other_opener and ev.get("round_id") == opened_round_id:
                refs.add(eid)
        for q in doc.get("questions") or []:
            if not isinstance(q, dict):
                continue
            ev_ids = q.get("event_ids")
            if isinstance(ev_ids, list) and target_id in ev_ids:
                refs.add(str(q.get("id") or "question"))
    return sorted(refs)


class Workspace:
    def __init__(self, cockpit: data.Cockpit):
        self.cockpit = cockpit
        self.root = cockpit.repo_root.resolve()
        self.catalog_path = self.root / "_dev/cockpit/catalog.json"
        self.db_path = self.root / "_dev/cockpit/state/workspace.sqlite3"
        self._checks: dict[str, tuple[tuple, dict[str, Any]]] = {}  # slug -> (key, check summary)
        self._receipts: dict[tuple[str, int], Any] = {}

    @property
    def available(self) -> bool:
        return self.catalog_path.is_file()

    def catalog(self) -> dict[str, Any]:
        try:
            doc = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkspaceError("catalog cannot be read") from exc
        if doc.get("schema_version") != 1 or not isinstance(doc.get("deals"), dict):
            raise WorkspaceError("unsupported catalog")
        return doc

    def item(self, slug: str) -> dict[str, Any]:
        if not data.SLUG_RE.fullmatch(slug or ""):
            raise data.DealNotFound("unknown deal")
        item = self.catalog()["deals"].get(slug)
        from cockpit import runs  # imported here: runs builds on this module

        imported = runs.imported_versions(self, slug)
        first_import = self._first_import(slug)
        if item is None:
            added = self.cockpit.deals.added(slug)
            if not added:
                raise data.DealNotFound("unknown deal")
            return {
                "name": added[0]["name"],
                "added": added[0],
                "versions": imported,
                "pending": not imported,
                "default_base": first_import or (imported[0]["id"] if imported else None),
            }
        if not isinstance(item, dict):
            raise data.DealNotFound("unknown deal")
        versions = [*item.get("versions", []), *imported]
        return {
            **item,
            "versions": versions,
            "default_base": item.get("default_base") or first_import or (versions[0]["id"] if versions else None),
            "pending": not versions,
        }

    def _first_import(self, slug: str) -> str | None:
        conn = self.readonly_connection()
        try:
            row = conn.execute("SELECT version_id FROM deal_bases WHERE slug=?", (slug,)).fetchone() if conn else None
        except sqlite3.OperationalError:
            row = None
        finally:
            if conn:
                conn.close()
        return row["version_id"] if row else None

    def _path(self, relative: str) -> Path:
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise WorkspaceError("invalid catalog path")
        path = (self.root / relative).resolve()
        if self.root not in path.parents or "ref" in path.relative_to(self.root).parts:
            raise WorkspaceError("catalog path outside allowed repository")
        return path

    def version(self, item: dict[str, Any], ident: str) -> dict[str, Any]:
        found = next((v for v in item.get("versions", []) if v.get("id") == ident), None)
        if not isinstance(found, dict):
            raise Missing("unknown version")
        path = self._path(found.get("path"))
        if not path.is_file() or _hash(path) != found.get("sha256"):
            raise Conflict("catalog ledger hash does not match")
        return found

    def base(self, item: dict[str, Any]) -> dict[str, Any]:
        """The first successful run is the starting base of revision 0."""
        ident = item.get("default_base")
        if item.get("pending") or not isinstance(ident, str) or not ident:
            raise Conflict("this deal has no extraction yet")
        return self.version(item, ident)

    def _revision_base(self, item: dict[str, Any], row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            return self.base(item)
        base = self.version(item, row["base_id"])
        if base["sha256"] != row["base_sha256"]:
            raise Conflict("working base hash does not match its version")
        return base

    def working_base(self, slug: str, item: dict[str, Any]) -> dict[str, Any]:
        conn = self.readonly_connection()
        try:
            return self._revision_base(item, self._latest(conn, slug))
        finally:
            if conn:
                conn.close()

    def readonly_connection(self) -> sqlite3.Connection | None:
        """Return a read-only SQLite connection iff workspace.sqlite3 exists, never creating it."""
        if not self.db_path.is_file():
            return None
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _connect(self, write: bool = False) -> sqlite3.Connection | None:
        if not write and not self.db_path.is_file():
            return None
        if write:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        if write:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS revisions ("
                "slug TEXT NOT NULL, revision INTEGER NOT NULL, base_id TEXT NOT NULL, "
                "base_sha256 TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL, "
                "reason TEXT NOT NULL, summary TEXT NOT NULL, changes TEXT NOT NULL, "
                "snapshot TEXT NOT NULL, PRIMARY KEY (slug, revision))"
            )
            conn.execute("CREATE TABLE IF NOT EXISTS deal_bases (slug TEXT PRIMARY KEY, version_id TEXT NOT NULL)")
            from cockpit import deals, instructions, runs, trace

            try:
                trace.ensure_schema(conn)
                runs.ensure_schema(conn)
                deals.ensure_schema(conn)
                instructions.ensure_schema(conn)
            except Exception:
                conn.close()
                raise
        return conn

    def _latest(self, conn: sqlite3.Connection | None, slug: str, revision: int | None = None) -> sqlite3.Row | None:
        if conn is None:
            return None
        try:
            if revision is None:
                return conn.execute(
                    "SELECT * FROM revisions WHERE slug=? ORDER BY revision DESC LIMIT 1", (slug,)
                ).fetchone()
            return conn.execute(
                "SELECT * FROM revisions WHERE slug=? AND revision=?", (slug, revision)
            ).fetchone()
        except sqlite3.OperationalError:
            return None

    def _base_state(self, slug: str, item: dict[str, Any], ver: dict[str, Any]) -> dict[str, Any]:
        raw = self._path(ver["path"]).read_bytes()
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise Conflict(f"base ledger JSON cannot be parsed: {exc}") from exc
        if not isinstance(doc, dict):
            raise Conflict("base ledger JSON root must be an object")
        return {"doc": doc, "row_review": {}}

    def _state(
        self,
        slug: str,
        item: dict[str, Any],
        conn: sqlite3.Connection | None,
        revision: int | None = None,
    ) -> tuple[dict[str, Any], sqlite3.Row | None, dict[str, Any]]:
        row = self._latest(conn, slug, revision)
        if revision is not None and row is None and revision != 0:
            raise Missing("unknown revision")
        if row:
            state = json.loads(row["snapshot"])
            if not isinstance(state, dict) or not isinstance(state.get("doc"), dict):
                raise Conflict("saved revision snapshot is not a JSON ledger state")
            state.setdefault("row_review", {})
            return state, row, self._revision_base(item, row)
        base = self.base(item)
        if revision == 0 and self._latest(conn, slug):
            raise Missing("unknown revision")
        return self._base_state(slug, item, base), None, base

    def _past(
        self,
        slug: str,
        item: dict[str, Any],
        conn: sqlite3.Connection | None,
        ident: str,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """A past revision ('rev:N'), read only: its snapshot, its own base, and a label."""
        match = REV_ID.fullmatch(ident or "")
        if not match:
            raise Missing("unknown revision")
        number = int(match.group(1))
        if number == 0:
            base = self.base(item)
            return self._base_state(slug, item, base), base, "Revision 0 (starting base)"
        row = self._latest(conn, slug, number)
        if row is None:
            raise Missing("unknown revision")
        state = json.loads(row["snapshot"])
        state.setdefault("row_review", {})
        return state, self._revision_base(item, row), f"Revision {number}"

    def _payload(
        self,
        slug: str,
        item: dict[str, Any],
        state: dict[str, Any],
        row: sqlite3.Row | None,
        base: dict[str, Any],
        selected: str,
        conn: sqlite3.Connection | None,
        working_row: sqlite3.Row | None = None,
    ) -> dict[str, Any]:
        _, filing_path, entry = self.cockpit.resolve(slug)
        filing = self.cockpit.filing(filing_path)
        payload = data.build_deal_payload(slug, entry, state["doc"], filing)
        payload["name"] = item.get("name", slug)
        payload["compatible"] = self.compatible(state["doc"], base)
        if not payload["compatible"]:
            payload["blocked"] = True

        if selected == "working":
            check_key = (
                row["revision"] if row else 0,
                row["at"] if row else None,
                base["sha256"],
                data._stat_key(filing_path),
                entry.get("date_filed"),
                spec.SCHEMA_VERSION,
                derive.DERIVE_VERSION,
            )
            self._checks[slug] = (check_key, payload["check"])

        from cockpit import trace

        working_base = base if selected == "working" else self._revision_base(item, working_row)
        latest = row if selected == "working" else working_row
        payload["versions"] = [
            {
                "id": "working",
                "label": "Working copy",
                "instruction_version": working_base.get("instruction_version"),
                "kind": "working",
                "sha256": working_base["sha256"],
                "review_status": trace._deal_review(conn, slug, self)["status"],
            }
        ] + [
            {
                **{key: version.get(key) for key in VERSION_FIELDS},
                "is_base": version.get("id") == working_base["id"],
                "checker": self.import_check(slug, version),
            }
            for version in item.get("versions", [])
        ]
        payload["workspace"] = {
            "revision": latest["revision"] if latest else 0,
            "base_version": working_base["id"],
            "base_sha256": working_base["sha256"],
            "updated_at": latest["at"] if latest else None,
            "updated_by": latest["actor"] if latest else None,
            "editable": selected == "working" and payload["compatible"],
            "selected_version": selected,
            "base_schema_version": working_base.get("schema_version") or self._base_state(slug, item, working_base)["doc"].get("schema_version"),
            "base_derive_version": (self.import_check(slug, working_base) or {}).get("derive_version"),
            "base_instruction_version": working_base.get("instruction_version"),
            "base_instruction_sha256": self.instruction_hash(working_base),
        }
        if payload["compatible"] and not self.current_contract(base):
            payload["workspace"]["provenance_warning"] = (
                "This extraction used an earlier guide or schema. Draft edits are available. "
                "Sign-off and release require the current contract."
            )
        payload["row_review"] = state.get("row_review", {})
        payload["choices"] = schema_choices()
        return payload

    def import_check(self, slug: str, version: dict[str, Any]) -> dict[str, Any] | None:
        """The validation/derivation check summary stored with an imported run or its receipt."""
        stored = version.get("checker") if isinstance(version.get("checker"), dict) else {}
        if stored.get("schema_version"):
            return {
                "schema_version": stored.get("schema_version"),
                "derive_version": stored.get("derive_version"),
                "errors": stored.get("errors", 0),
                "warnings": stored.get("warnings", 0),
                "block_flags": stored.get("block_flags", 0),
                "high_flags": stored.get("high_flags", 0),
                "repaired": bool(stored.get("repaired", False)),
                "pass1_errors": stored.get("pass1_errors", 0),
            }
        receipt = None
        if isinstance(version.get("receipts"), str) and version["receipts"]:
            receipt = self._receipt(f"{version['receipts']}/check.json")
        if not receipt and "errors" not in stored:
            return None
        src = receipt if isinstance(receipt, dict) else stored
        return {
            "schema_version": src.get("schema_version") or version.get("schema_version"),
            "derive_version": src.get("derive_version"),
            "errors": src.get("errors", 0),
            "warnings": src.get("warnings", 0),
            "block_flags": src.get("block_flags", 0),
            "high_flags": src.get("high_flags", 0),
            "repaired": bool(src.get("repaired", False)),
            "pass1_errors": src.get("pass1_errors", 0),
        }

    def _receipt(self, relative: str) -> dict[str, Any] | None:
        try:
            path = self._path(relative)
            key = (str(path), path.stat().st_mtime_ns)
        except (WorkspaceError, OSError):
            return None
        if key not in self._receipts:
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            self._receipts[key] = value if isinstance(value, dict) else None
        return self._receipts[key]

    def pending_payload(self, slug: str, item: dict[str, Any]) -> dict[str, Any]:
        """A catalog or added deal before its first run: filing only, nothing editable."""
        added = item.get("added")
        filing_entry = added or item.get("filing")
        if not isinstance(filing_entry, dict):
            raise WorkspaceError("pending deal has no filing metadata")
        _, filing_path, _ = self.cockpit.resolve(slug)
        filing = self.cockpit.filing(filing_path)
        return {
            "slug": slug,
            "name": item["name"],
            "pending": True,
            "schema_version": None,
            "filing": {key: filing_entry.get(key, "") for key in ("file", "form_type", "date_filed", "source_url")},
            "added": {
                key: added.get(key)
                for key in ("added_by", "added_at", "source_kind", "seed_deal", "index_url", "document")
            }
            if added
            else None,
            "doc": None,
            "derived": None,
            "blocked": False,
            "block_flags": [],
            "validation": None,
            "check": {
                "status": "pending",
                "errors": 0,
                "warnings": 0,
                "block_flags": 0,
                "high_flags": 0,
                "schema_version": None,
                "derive_version": None,
                "source": None,
            },
            "event_quotes": {},
            "background_block": filing.background_block,
            "pages_reliable": filing.pages_reliable,
            "versions": [],
            "row_review": {},
            "choices": {},
            "workspace": {
                "revision": 0,
                "base_version": None,
                "base_sha256": None,
                "updated_at": None,
                "updated_by": None,
                "editable": False,
                "selected_version": "working",
            },
        }

    def deal(self, slug: str, version: str = "working") -> dict[str, Any]:
        item = self.item(slug)
        if item.get("pending"):
            if version != "working":
                raise Missing("unknown version")
            return self.pending_payload(slug, item)
        conn = self.readonly_connection()
        try:
            working_row = None
            if version == "working":
                state, row, base = self._state(slug, item, conn)
            elif SAFE_ID.fullmatch(version or ""):
                base = self.version(item, version)
                state = self._base_state(slug, item, base)
                working_row = self._latest(conn, slug)
                row = None
            else:
                raise Missing("unknown version")
            return self._payload(slug, item, state, row, base, version, conn, working_row)
        finally:
            if conn:
                conn.close()

    def export(self, slug: str, version: str = "working") -> bytes:
        """Pure JSON UTF-8 bytes for working, rev:N, or a stored version."""
        item = self.item(slug)
        if REV_ID.fullmatch(version or ""):
            conn = self.readonly_connection()
            try:
                state, base, _ = self._past(slug, item, conn, version)
            finally:
                if conn:
                    conn.close()
            return self._path(base["path"]).read_bytes() if version == "rev:0" else render_json(state["doc"])
        if version != "working":
            if not SAFE_ID.fullmatch(version or ""):
                raise Missing("unknown version")
            return self._path(self.version(item, version)["path"]).read_bytes()
        conn = self.readonly_connection()
        try:
            state, row, base = self._state(slug, item, conn)
            return render_json(state["doc"]) if row else self._path(base["path"]).read_bytes()
        finally:
            if conn:
                conn.close()

    def history(self, slug: str) -> dict[str, Any]:
        self.item(slug)
        conn = self.readonly_connection()
        try:
            rows = _query_rows(
                conn,
                "SELECT revision,at,actor,reason,summary,changes FROM revisions WHERE slug=? ORDER BY revision DESC",
                (slug,),
            )
            history = [
                {
                    "revision": r["revision"],
                    "at": r["at"],
                    "actor": r["actor"],
                    "reason": r["reason"],
                    "summary": r["summary"],
                    "changes": json.loads(r["changes"]),
                }
                for r in rows
            ]
            history.append(
                {
                    "revision": 0,
                    "at": None,
                    "actor": None,
                    "reason": "Original working base",
                    "summary": "Base ledger",
                    "changes": [],
                }
            )
            return {"history": history}
        finally:
            if conn:
                conn.close()

    def changes(self, slug: str) -> dict[str, Any]:
        item = self.item(slug)
        conn = self.readonly_connection()
        try:
            state, _, base = self._state(slug, item, conn)
            original = self._base_state(slug, item, base)
            return {"base_label": base.get("label", base["id"]), "changes": self._diff(original, state)}
        finally:
            if conn:
                conn.close()

    def compare(self, slug: str, left: str, right: str) -> dict[str, Any]:
        """JSON object diff between two versions (or working/past revisions) matched by stable entity ID."""
        item = self.item(slug)
        conn = self.readonly_connection()
        try:
            def load(ident: str) -> tuple[dict[str, Any], dict[str, Any], str]:
                if ident == "working":
                    state, _, base = self._state(slug, item, conn)
                    return state, base, "Working copy"
                if REV_ID.fullmatch(ident or ""):
                    return self._past(slug, item, conn, ident)
                if not SAFE_ID.fullmatch(ident or ""):
                    raise Missing("unknown version")
                ver = self.version(item, ident)
                return self._base_state(slug, item, ver), ver, ver.get("label", ident)

            before, before_base, before_label = load(left)
            after, after_base, after_label = load(right)
        finally:
            if conn:
                conn.close()
        before_clean = {"doc": before["doc"], "row_review": {}}
        after_clean = {"doc": after["doc"], "row_review": {}}
        hashes = (self.instruction_hash(before_base), self.instruction_hash(after_base))
        same = hashes[0] == hashes[1] if all(hashes) else None
        return {
            "from_label": before_label,
            "to_label": after_label,
            "same_instruction": same,
            "changes": self._diff(before_clean, after_clean),
        }

    def rebase_preview(self, slug: str, ident: str) -> dict[str, Any]:
        """What stops applying if the working copy is rebased onto a version, with counts. Nothing is saved."""
        item = self.item(slug)
        if not isinstance(ident, str) or not SAFE_ID.fullmatch(ident):
            raise WorkspaceError("invalid target_version")
        target = self.version(item, ident)
        from cockpit import trace

        conn = self.readonly_connection()
        try:
            state, row, base = self._state(slug, item, conn)
            revisions = 0
            for past in _query_rows(conn, "SELECT base_id FROM revisions WHERE slug=? ORDER BY revision DESC", (slug,)):
                if past["base_id"] != base["id"]:
                    break
                revisions += 1
            live = all_entity_ids(state["doc"])
            threads = {"total": 0, "open": 0, "resolved": 0}
            for thread in _query_rows(
                conn,
                "SELECT target_uid, resolved_at FROM threads WHERE slug=? AND target_kind='row' AND base_id=?",
                (slug, base["id"]),
            ):
                if thread["target_uid"] in live:
                    threads["total"] += 1
                    threads["resolved" if thread["resolved_at"] else "open"] += 1
            review = trace._deal_review(conn, slug, self)
        finally:
            if conn:
                conn.close()
        if not self.compatible(self._base_state(slug, item, target)["doc"], target):
            raise Conflict("The selected ledger uses an older schema. It is read-only.")
        if target.get("hidden"):
            raise WorkspaceError("a hidden version cannot become the base")
        if target["id"] == base["id"]:
            raise WorkspaceError("that version is already the base")
        edits = [
            change
            for change in self._diff(self._base_state(slug, item, base), state)
            if change["type"] != "decision"
        ]
        marks = {"total": 0, "reviewed": 0, "needs_decision": 0, "unreviewed": 0}
        for mark in state.get("row_review", {}).values():
            marks["total"] += 1
            status = (mark or {}).get("status")
            if status in marks:
                marks[status] += 1

        def describe(version: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": version["id"],
                "label": version.get("label", version["id"]),
                "instruction_version": version.get("instruction_version"),
                "schema_version": self._base_state(slug, item, version)["doc"].get("schema_version"),
            }

        return {
            "current": {**describe(base), "revision": row["revision"] if row else 0},
            "target": describe(target),
            "deal_review": review,
            "stops_applying": {"revisions": revisions, "edits": len(edits), "row_marks": marks, "row_threads": threads},
        }

    @staticmethod
    def schema_hash(base: dict[str, Any]) -> str | None:
        """A trusted import check can supply a missing catalog pin, never override it."""
        checker = base.get("checker") or {}
        recorded = checker.get("schema_sha256")
        pinned = base.get("schema_sha256") or recorded
        if (recorded and pinned != recorded) or checker.get("schema_version", spec.SCHEMA_VERSION) != spec.SCHEMA_VERSION:
            return None
        return pinned

    @classmethod
    def current_contract(cls, base: dict[str, Any]) -> bool:
        return (cls.schema_hash(base) == spec.schema_sha256()
                and base.get("instruction_version", spec.INSTRUCTION_VERSION) == spec.INSTRUCTION_VERSION)

    def compatible(self, doc: dict[str, Any], base: dict[str, Any]) -> bool:
        """Draft only against a proven schema, allowing changes to descriptions."""
        if (doc.get("schema_version") != spec.SCHEMA_VERSION
                or base.get("schema_version", spec.SCHEMA_VERSION) != spec.SCHEMA_VERSION):
            return False
        digest = self.schema_hash(base)
        if not digest or not base.get("instruction_sha256"):
            return False
        try:
            guide = self.cockpit.instructions.text(base["instruction_sha256"])
            if (spec.header_version(guide) != base.get("instruction_version", spec.INSTRUCTION_VERSION)
                    or f"`{spec.SCHEMA_VERSION}`" not in guide[:600]):
                return False
            if digest == spec.schema_sha256():
                return True
            if not base.get("receipts"):
                return False
            raw = self._path(f"{base['receipts']}/schema.json").read_bytes()
            return (hashlib.sha256(raw).hexdigest() == digest
                    and _schema_structure(raw) == _schema_structure(spec.render_schema_json().encode()))
        except (OSError, ValueError):
            return False

    @staticmethod
    def instruction_hash(version: dict[str, Any]) -> str | None:
        return version.get("instruction_sha256")

    _instruction_hash = instruction_hash

    def _diff(self, before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
        changes: list[dict[str, Any]] = []
        old_doc = before.get("doc") or {}
        new_doc = after.get("doc") or {}

        old_deal = old_doc.get("deal") if isinstance(old_doc.get("deal"), dict) else {}
        new_deal = new_doc.get("deal") if isinstance(new_doc.get("deal"), dict) else {}
        for field in sorted(old_deal.keys() | new_deal.keys()):
            if old_deal.get(field) != new_deal.get(field):
                changes.append({
                    "section": "deal",
                    "id": "deal",
                    "record_label": "Deal facts",
                    "field": field,
                    "before": old_deal.get(field),
                    "after": new_deal.get(field),
                    "type": "update",
                })

        entity_labels: dict[str, str] = {}
        for section in SECTIONS:
            old_list = [r for r in (old_doc.get(section) or []) if isinstance(r, dict) and r.get("id")]
            new_list = [r for r in (new_doc.get(section) or []) if isinstance(r, dict) and r.get("id")]
            old_map = {r["id"]: r for r in old_list}
            new_map = {r["id"]: r for r in new_list}
            ordered_ids = list(dict.fromkeys([r["id"] for r in new_list] + [r["id"] for r in old_list]))
            for eid in ordered_ids:
                a, b = old_map.get(eid), new_map.get(eid)
                label = record_label(section, a, b)
                entity_labels[eid] = label
                if a is None or b is None:
                    changes.append({
                        "section": section,
                        "id": eid,
                        "record_label": label,
                        "field": None,
                        "before": a,
                        "after": b,
                        "type": "insert" if a is None else "delete",
                    })
                else:
                    for field in sorted(a.keys() | b.keys()):
                        if a.get(field) != b.get(field):
                            changes.append({
                                "section": section,
                                "id": eid,
                                "record_label": label,
                                "field": field,
                                "before": a.get(field),
                                "after": b.get(field),
                                "type": "update",
                            })
            old_order = [r["id"] for r in old_list if r["id"] in new_map]
            new_order = [r["id"] for r in new_list if r["id"] in old_map]
            if old_order != new_order:
                changes.append({
                    "section": section,
                    "id": None,
                    "record_label": f"{section} order",
                    "field": "order",
                    "before": old_order,
                    "after": new_order,
                    "type": "move",
                })

        old_marks = before.get("row_review") or {}
        new_marks = after.get("row_review") or {}
        for eid in sorted(old_marks.keys() | new_marks.keys()):
            if old_marks.get(eid) != new_marks.get(eid):
                changes.append({
                    "section": "row_review",
                    "id": eid,
                    "record_label": entity_labels.get(eid, f"Record {eid}"),
                    "field": None,
                    "before": old_marks.get(eid),
                    "after": new_marks.get(eid),
                    "type": "decision",
                })
        return changes

    def _clear_reviewed_if_changed(self, state: dict[str, Any], entity_id: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        if before != after and state.get("row_review", {}).get(entity_id, {}).get("status") == "reviewed":
            state["row_review"].pop(entity_id, None)

    def _apply(self, state: dict[str, Any], op: dict[str, Any], actor: str, used: set[str]) -> str | None:
        typ = op.get("type")
        doc = state["doc"]
        if typ == "update_deal":
            values = op.get("values")
            if not isinstance(values, dict) or not values:
                raise WorkspaceError("values object required for update_deal")
            unknown = set(values) - spec.DEAL_FIELDS
            if unknown:
                raise WorkspaceError(f"unknown deal field(s): {', '.join(sorted(unknown))}")
            _check_json_value(values)
            deal = dict(doc.get("deal") or {})
            for k, v in values.items():
                deal[k] = copy.deepcopy(v)
            doc["deal"] = normalize(deal)
            return None

        if typ in ("update", "insert", "move", "delete"):
            section = op.get("section")
            if section not in SECTIONS:
                raise WorkspaceError("unknown section")
            items = doc.get(section)
            if not isinstance(items, list):
                items = []
                doc[section] = items

            if typ == "update":
                eid = op.get("id")
                values = op.get("values")
                if not isinstance(eid, str) or not eid:
                    raise WorkspaceError("entity id required")
                if not isinstance(values, dict) or not values:
                    raise WorkspaceError("values object required")
                if "id" in values and values["id"] != eid:
                    raise WorkspaceError("entity id cannot be renamed in place")
                _check_json_value(values)
                idx = next((i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == eid), None)
                if idx is None:
                    raise WorkspaceError(f"unknown {section} id {eid!r}")
                before_item = copy.deepcopy(items[idx])
                updated = copy.deepcopy(items[idx])
                for k, v in values.items():
                    updated[k] = copy.deepcopy(v)
                if section == "events":
                    if isinstance(values.get("round_id"), str) and values["round_id"].strip():
                        updated.pop("stage", None)
                    elif isinstance(values.get("stage"), str) and values["stage"].strip():
                        updated.pop("round_id", None)
                    if isinstance(values.get("when"), str) and values["when"].strip() and not (
                        isinstance(values.get("date"), str) and values["date"].strip()
                    ):
                        updated.pop("date", None)
                updated["id"] = eid
                cleaned = _clean_edit(updated, is_event=(section == "events"))
                if section == "events" and before_item.get("event_type") == "round_opened":
                    old_rid = before_item.get("round_id")
                    if (
                        isinstance(old_rid, str)
                        and old_rid
                        and (cleaned.get("event_type") != "round_opened" or cleaned.get("round_id") != old_rid)
                    ):
                        other_opener = any(
                            isinstance(ev, dict)
                            and ev.get("id") != eid
                            and ev.get("event_type") == "round_opened"
                            and ev.get("round_id") == old_rid
                            for ev in items
                        )
                        if not other_opener:
                            refs = sorted({
                                str(ev.get("id") or "event")
                                for ev in items
                                if isinstance(ev, dict) and ev.get("id") != eid and ev.get("round_id") == old_rid
                            })
                            if refs:
                                raise WorkspaceError(
                                    f"cannot rename or change round {old_rid!r}: still referenced by {', '.join(refs)}"
                                )
                items[idx] = cleaned
                self._clear_reviewed_if_changed(state, eid, before_item, cleaned)
                return None

            if typ == "insert":
                values = op.get("values")
                if not isinstance(values, dict):
                    raise WorkspaceError("values object required for insert")
                _check_json_value(values)
                record = copy.deepcopy(values)
                eid = record.get("id")
                if eid is None or (isinstance(eid, str) and not eid.strip()):
                    eid = _next_id(used, section, record)
                elif not isinstance(eid, str):
                    raise WorkspaceError("entity id must be a string")
                if any(isinstance(item, dict) and item.get("id") == eid for item in items):
                    raise WorkspaceError(f"duplicate {section} id {eid!r}")
                used.add(eid)
                record["id"] = eid
                cleaned = _clean_edit(record, is_event=(section == "events"))
                if "after_id" not in op:
                    items.append(cleaned)
                elif op["after_id"] is None:
                    items.insert(0, cleaned)
                else:
                    after_idx = next(
                        (i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == op["after_id"]),
                        None,
                    )
                    if after_idx is None:
                        raise WorkspaceError(f"unknown after_id {op['after_id']!r}")
                    items.insert(after_idx + 1, cleaned)
                return eid

            if typ == "move":
                eid = op.get("id")
                after_id = op.get("after_id")
                if eid == after_id:
                    return None
                idx = next((i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == eid), None)
                if idx is None:
                    raise WorkspaceError(f"unknown {section} id {eid!r}")
                if after_id is not None and not any(
                    isinstance(item, dict) and item.get("id") == after_id for item in items
                ):
                    raise WorkspaceError(f"unknown after_id {after_id!r}")
                record = items.pop(idx)
                if after_id is None:
                    items.insert(0, record)
                else:
                    after_idx = next(i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == after_id)
                    items.insert(after_idx + 1, record)
                return None

            # delete
            eid = op.get("id")
            idx = next((i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == eid), None)
            if idx is None:
                raise WorkspaceError(f"unknown {section} id {eid!r}")
            items.pop(idx)
            state.setdefault("row_review", {}).pop(eid, None)
            return None

        if typ == "review":
            eid = op.get("id") or op.get("uid")
            if not isinstance(eid, str) or eid not in all_entity_ids(doc):
                raise WorkspaceError("unknown entity id")
            status = op.get("status")
            if status not in ("unreviewed", "reviewed", "needs_decision"):
                raise WorkspaceError("invalid review status")
            state.setdefault("row_review", {})[eid] = {"status": status, "actor": actor, "at": _now()}
            return None

        raise WorkspaceError("unknown operation")

    @staticmethod
    def remap_ids(value: Any, ids: dict[str, str]) -> Any:
        if isinstance(value, str):
            return ids.get(value, value)
        if isinstance(value, list):
            return [Workspace.remap_ids(x, ids) for x in value]
        if isinstance(value, dict):
            return {k: Workspace.remap_ids(v, ids) for k, v in value.items()}
        return value

    def apply_operations(
        self, slug: str, item: dict[str, Any], conn: sqlite3.Connection | None,
        base: dict[str, Any], current: dict[str, Any], ops: list[dict[str, Any]], actor: str,
    ) -> dict[str, str]:
        """Apply record edits in memory for either a preview or a revision."""
        if not self.compatible(current["doc"], base):
            raise Conflict("The current ledger uses an older schema. Select a compatible base before you edit.")
        reviewed = {eid for eid, mark in current["row_review"].items() if mark.get("status") == "reviewed"}
        watch = reviewed and any(op.get("type") != "review" for op in ops)
        prior = data.review_values(current["doc"], slug) if watch else {}
        client_ids: dict[str, str] = {}

        # Every id ever held on this base: its document plus each record a revision on it inserted.
        used = all_entity_ids(self._base_state(slug, item, base)["doc"])
        for past in _query_rows(conn, "SELECT changes FROM revisions WHERE slug=? AND base_id=?", (slug, base["id"])):
            used.update(change["id"] for change in json.loads(past["changes"]) if change.get("type") == "insert")
        # A researcher can fix a reference after staging its deletion. Check the
        # full revision while the deleted offers and round openers still exist.
        deletions = []
        for source_op in ops:
            op = dict(source_op)
            if op.get("type") == "delete":
                deletions.append(op)
                continue
            for field in ("id", "uid", "after_id"):
                if isinstance(op.get(field), str) and op[field] in client_ids:
                    op[field] = client_ids[op[field]]
            if client_ids and isinstance(op.get("values"), dict):
                op["values"] = self.remap_ids(op["values"], client_ids)
            client_id = op.get("client_id")
            if op.get("type") == "insert" and client_id is not None:
                if (
                    not isinstance(client_id, str)
                    or not re.fullmatch(r"new-[a-zA-Z0-9-]{1,80}", client_id)
                    or client_id in client_ids
                ):
                    raise WorkspaceError("invalid or duplicate client_id")
            created = self._apply(current, op, actor, used)
            if created is not None and client_id is not None:
                client_ids[client_id] = created
        for op in deletions:
            if not isinstance(op.get("id"), str):
                raise WorkspaceError("record id required for deletion")
            op["id"] = self.remap_ids(op["id"], client_ids)
        removed = {op["id"] for op in deletions}
        for op in deletions:
            refs = [ref for ref in _find_references(current["doc"], op.get("section"), op["id"]) if ref not in removed]
            if refs:
                raise WorkspaceError(f"cannot delete {op['id']}: still referenced by {', '.join(refs)}")
        for op in deletions:
            self._apply(current, op, actor, used)
        current["doc"] = normalize(current["doc"])
        if watch:
            updated = data.review_values(current["doc"], slug)
            for eid in reviewed:
                if prior.get(eid) != updated.get(eid):
                    if current["row_review"].get(eid, {}).get("status") == "reviewed":
                        current["row_review"].pop(eid)
        return client_ids

    def edit(self, slug: str, request: dict[str, Any], actor: str) -> dict[str, Any]:
        item = self.item(slug)
        if (
            not isinstance(request, dict)
            or type(request.get("revision")) is not int
            or not isinstance(request.get("base_sha256"), str)
        ):
            raise WorkspaceError("revision and base_sha256 required")
        ops = request.get("operations")
        reason = request.get("reason")
        if not isinstance(ops, list) or not ops or len(ops) > 100 or any(not isinstance(op, dict) for op in ops):
            raise WorkspaceError("operations required")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise WorkspaceError("save reason required")
        conn = self._connect(write=True)
        assert conn is not None
        try:
            conn.execute("BEGIN IMMEDIATE")
            current, row, base = self._state(slug, item, conn)
            revision = row["revision"] if row else 0
            if request.get("derive_version", derive.DERIVE_VERSION) != derive.DERIVE_VERSION:
                raise Conflict("The calculations changed. Reload this deal before you save.")
            if request["revision"] != revision or request["base_sha256"] != base["sha256"]:
                raise Conflict("stale revision or base hash")
            before = copy.deepcopy(current)
            previous_base = base["id"]
            whole = next((op.get("type") for op in ops if op.get("type") in ("restore", "rebase")), None)
            if whole and len(ops) != 1:
                raise WorkspaceError(f"{whole} must be the only operation")
            if whole == "restore":
                target = ops[0].get("target_revision")
                if type(target) is not int or target < 0:
                    raise WorkspaceError("invalid target_revision")
                if target == 0:
                    base = self.base(item)
                    current = self._base_state(slug, item, base)
                else:
                    target_row = self._latest(conn, slug, target)
                    if target_row is None:
                        raise WorkspaceError("unknown target revision")
                    current = json.loads(target_row["snapshot"])
                    current.setdefault("row_review", {})
                    base = self._revision_base(item, target_row)
            elif whole == "rebase":
                ident = ops[0].get("target_version")
                if not isinstance(ident, str) or not SAFE_ID.fullmatch(ident):
                    raise WorkspaceError("invalid target_version")
                target_version = self.version(item, ident)
                if target_version.get("hidden"):
                    raise WorkspaceError("a hidden version cannot become the base")
                if target_version["id"] == base["id"]:
                    raise WorkspaceError("that version is already the base")
                base = target_version
                current = self._base_state(slug, item, base)
            else:
                self.apply_operations(slug, item, conn, base, current, ops, actor)
            if not self.compatible(current["doc"], base):
                raise Conflict("This historical version is read-only. Use a ledger with the current schema.")
            changes = self._diff(before, current)
            if base["id"] != previous_base:
                changes.insert(0, {"section": "version", "id": "base", "record_label": "Working copy base",
                                   "before": previous_base, "after": base["id"], "type": "update"})
            if not changes:
                raise WorkspaceError("no changes to save")
            at = _now()
            summary = f"{len(changes)} change{'s' if len(changes) != 1 else ''}"
            conn.execute(
                "INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                (slug, revision + 1, base["id"], base["sha256"], at, actor, reason.strip(), summary, _dump(changes), _dump(current)),
            )
            from cockpit import trace

            trace.record_revision(conn, slug, actor, revision + 1, reason.strip(), kind=whole or "revision", at=at)
            saved = self._latest(conn, slug)
            payload = self._payload(slug, item, current, saved, base, "working", conn)
            conn.commit()
            return payload
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
