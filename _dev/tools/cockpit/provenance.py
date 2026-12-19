"""Download endpoints for canonical JSON and read-only Excel audit exports.

- ``format=json``: the selected ledger's UTF-8 bytes, including historical versions.
- ``format=xlsx``: clean read-only Excel audit workbook projected on demand in memory
  from JSON via ``ledger.project.project_xlsx_bytes`` with a trailing ``Source`` sheet
  carrying clickable EDGAR links and run provenance.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import fetch_filing
from cockpit import data
from cockpit.trace import DEAL_STATUSES, _deal_review
from cockpit.workspace import REV_ID, SAFE_ID, Conflict, Missing, WorkspaceError, _now, render_json
from ledger import derive, project

NOT_RECORDED = "not recorded"
RAW_ONLY = "not applicable: a raw version, not the working copy"
JSON_MEDIA_TYPE = "application/json; charset=utf-8"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def download(
    cockpit: data.Cockpit,
    slug: str,
    version: str = "working",
    fmt: str = "json",
) -> tuple[bytes, str, str]:
    """Return ``(bytes, filename, content_type)`` for ``GET /api/deal/<slug>/export``."""
    if fmt not in ("json", "xlsx"):
        raise WorkspaceError("invalid format; expected 'json' or 'xlsx'")
    workspace = cockpit.workspace
    item = workspace.item(slug)
    archive = re.fullmatch(r"archive:([1-9]\d*)", version or "")
    if archive and fmt == "json":
        number = int(archive.group(1))
        return workspace.workbook_snapshot(slug, item, number), f"{slug}-workbook-r{number}.json", JSON_MEDIA_TYPE
    past = REV_ID.fullmatch(version or "")

    if version != "working" and not past:
        if not SAFE_ID.fullmatch(version or ""):
            raise Missing("unknown version")
        if fmt == "xlsx" and any(book["id"] == version for book in item["workbooks"]):
            book = workspace.version(item, version, workbook=True)
            return workspace._path(book["path"]).read_bytes(), f"{slug}-{version}.xlsx", XLSX_MEDIA_TYPE
        base = workspace.version(item, version)
        raw_bytes = workspace._path(base["path"]).read_bytes()
        if fmt == "json":
            return raw_bytes, f"{slug}-{version}.json", JSON_MEDIA_TYPE
        doc = json.loads(raw_bytes.decode("utf-8"))
        revision: int | None = None
        review: dict[str, Any] | None = None
        stem = f"{slug}-{version}"
    else:
        with workspace.read() as conn:
            if conn:
                conn.execute("BEGIN")  # one read snapshot so doc, revision, and review status agree
            if past:
                revision = int(past.group(1))
                state, base, _ = workspace._past(slug, item, conn, version)
                doc = state["doc"]
                raw_bytes = workspace._path(base["path"]).read_bytes() if revision == 0 else render_json(doc)
            else:
                state, row, base = workspace._state(slug, item, conn)
                doc = state["doc"]
                revision = row["revision"] if row else 0
                raw_bytes = render_json(doc) if row else workspace._path(base["path"]).read_bytes()
            review = _deal_review(conn, slug, workspace)
        stem = f"{slug}-working-r{revision}"
        if fmt == "json":
            return raw_bytes, f"{stem}.json", JSON_MEDIA_TYPE

    if not workspace.compatible(doc, base):
        raise Conflict("This version uses an earlier schema. Download its original JSON for review.")
    try:
        derived = derive.derive_deal(doc, slug=slug)
    except (derive.DeriveError, KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
        raise Conflict(f"cannot generate Excel audit workbook: {exc}") from exc

    source_rows = rows(cockpit, slug, item, base, doc, revision, review, past=bool(past))
    content = project.project_xlsx_bytes(derived, slug=slug, source_rows=source_rows)
    return content, f"{stem}.xlsx", XLSX_MEDIA_TYPE


def links(cockpit: data.Cockpit, slug: str, item: dict[str, Any], entry: dict[str, str]) -> tuple[str | None, str | None]:
    """Return ``(EDGAR filing index, complete submission .txt)`` as recorded for the deal."""
    submission = (entry.get("source_url") or "").strip()
    try:
        derived = fetch_filing.index_link(submission)
    except fetch_filing.FetchError:
        return None, None
    if item.get("added"):
        stated = item["added"].get("index_url")
    else:
        stated = next((seed["index_url"] for seed in cockpit.deals.seed() if seed["deal"] == slug), None)
    return (stated if stated == derived else None), submission


def review_text(review: dict[str, Any] | None, revision: int, past: bool = False) -> str:
    """The deal's review status as it relates to the working revision shown."""
    if review is None or review.get("revision") is None:
        return "not set"
    recorded = review.get("recorded_status") or review["status"]
    label = DEAL_STATUSES.get(recorded, recorded)
    if revision < review["revision"]:
        return f"{label} at revision {review['revision']} (set after this revision; the status at revision {revision} is not recorded here)"
    status = f"{label} at revision {review['revision']}"
    if review.get("outdated"):
        status += " (the evidence or calculations need fresh review)"
    if revision > review["revision"]:
        status += f"; edited since ({'this file is revision' if past else 'working revision'} {revision})"
    return status


def rows(
    cockpit: data.Cockpit,
    slug: str,
    item: dict[str, Any],
    base: dict[str, Any],
    doc: dict[str, Any],
    revision: int | None,
    review: dict[str, Any] | None,
    past: bool = False,
) -> list[tuple[str, str, bool]]:
    """Build ``(field, value, is_hyperlink)`` rows for the projected Excel ``Source`` sheet."""
    _, filing_path, entry = cockpit.resolve(slug)
    pinned = base.get("filing_sha256")
    if pinned and (
        (entry.get("sha256") and entry["sha256"] != pinned)
        or hashlib.sha256(filing_path.read_bytes()).hexdigest() != pinned
    ):
        raise Conflict("version filing hash does not match the current filing")
    index, submission = links(cockpit, slug, item, entry)
    deal_obj = doc.get("deal") if isinstance(doc.get("deal"), dict) else {}
    pages = str(deal_obj.get("background_pages") or "").strip()
    checker = base.get("checker") or {}
    instruction = checker.get("instruction_label") or base.get("instruction_version")
    if base.get("instruction_id"):
        instruction = f"{instruction} (cockpit instruction {base['instruction_id']})" if instruction else base["instruction_id"]
    if revision is None:
        revision_text = status = RAW_ONLY
    else:
        revision_text = str(revision)
        current = (review or {}).get("current_revision")
        if past and current is not None and revision < current:
            revision_text += f" (a past revision; the working copy is at revision {current})"
        status = review_text(review, revision, past)
    return [
        ("EDGAR filing index", index or NOT_RECORDED, bool(index)),
        ("Complete submission (.txt)", submission or NOT_RECORDED, bool(submission)),
        ("Background pages", pages or NOT_RECORDED, False),
        ("Filing SHA-256", pinned or entry.get("sha256") or NOT_RECORDED, False),
        ("Instruction", instruction or NOT_RECORDED, False),
        ("Guide revision", checker.get("instruction_version") or NOT_RECORDED, False),
        ("Instruction SHA-256", cockpit.workspace.instruction_hash(base) or NOT_RECORDED, False),
        ("Schema version", str(doc.get("schema_version") or NOT_RECORDED), False),
        ("Schema SHA-256 at extraction", cockpit.workspace.schema_hash(base) or NOT_RECORDED, False),
        ("Requested model", base.get("model") or NOT_RECORDED, False),
        ("Model reported by provider", ", ".join(checker.get("served_models") or []) or NOT_RECORDED, False),
        ("Effort", base.get("effort") or NOT_RECORDED, False),
        ("Derive version", derive.DERIVE_VERSION, False),
        (
            "Version ID" if revision is None else f"Version ID (base of revision {revision})" if past else "Version ID (working-copy base)",
            base.get("id") or NOT_RECORDED,
            False,
        ),
        ("Base ledger SHA-256", base.get("sha256") or NOT_RECORDED, False),
        ("Working revision", revision_text, False),
        ("Review status", status, False),
        ("Review set by", (review or {}).get("actor") or NOT_RECORDED, False),
        ("Review set at", (review or {}).get("at") or NOT_RECORDED, False),
        ("Exported at", _now(), False),
    ]
