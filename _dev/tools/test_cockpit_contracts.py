"""Real cockpit workspaces in isolated temporary folders."""

import hashlib
import io
import json
import sqlite3

import openpyxl
import pytest

from cockpit import backup, data, export_repo, provenance, trace
from cockpit.instructions import REPOSITORY_INSTRUCTION
from cockpit.workspace import Conflict, _now, render_json
from ledger import spec
from test_ledger_engine import bid, ledger, nda, opening, sign


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return sha(content)


def setup_cockpit(root, doc=None):
    doc = doc or ledger(opening(), nda(), nda("b2"), bid(), bid("b2"), sign(t=6, r=1))
    filing = root / "raw_filing" / "example_2020-12-01_DEFM14A.htm"
    digest = write(filing, b"<html><body><p>The parties discussed an offer.</p></body></html>")
    entry = dict(file=filing.name, deal="example", date_filed="2020-12-01", form_type="DEFM14A", sha256=digest)
    write(filing.parent / "MANIFEST.csv", (",".join(entry) + "\n" + ",".join(entry.values()) + "\n").encode())
    guide = write(root / REPOSITORY_INSTRUCTION, (spec.REPO_ROOT / REPOSITORY_INSTRUCTION).read_bytes())
    relative = "_dev/cockpit/versions/example.json"
    raw = write(root / relative, render_json(doc))
    base = dict(id="v1", kind="import", label="Original", path=relative, sha256=raw,
                instruction_version=spec.INSTRUCTION_VERSION, instruction_sha256=guide, filing_sha256=digest,
                schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256())
    record = dict(name="Example", versions=[base], filing=entry, default_base="v1")
    write(root / "_dev/cockpit/catalog.json", render_json(dict(schema_version=1, deals={"example": record})))
    return data.Cockpit(root)


def approve(app):
    ws = app.deal("example")["workspace"]
    request = dict(revision=ws["revision"], review_sha256=ws.get("review_sha256"), status="reviewed")
    return app.trace.set_deal_review("example", request, "reviewer")["deal_review"]


@pytest.mark.parametrize("action", ["cancel", "disconnect", "connect"])
def test_cancelled_sign_in_cannot_replace_or_restore_an_account(tmp_path, monkeypatch, action):
    from cockpit import runs, worker

    monkeypatch.setenv("COCKPIT_TOKEN_ROOT", str(tmp_path / "accounts"))
    app = setup_cockpit(tmp_path)
    service = worker.Worker(tmp_path)
    path = runs.token_path("local")
    write(path, b"original")
    job_id = app.runs.account_action("local", {"action": "connect"}, "claude")["connect"]["job_id"]

    def finish_after_cancel(job_id, staging, provider):
        service.update(job_id, state="completing")
        app.runs.account_action("local", dict(action=action, job_id=job_id), provider)
        return "replacement"

    monkeypatch.setattr(service, "code_login", finish_after_cancel)
    service.sign_in(service.job(job_id))
    assert service.job(job_id)["state"] == "cancelled"
    if action == "disconnect":
        assert not path.exists()
    else:
        assert path.read_bytes() == b"original"
    assert not app.runs.account("local")["claude"]["connected"]


def test_external_filing_error_rolls_back_the_deal_and_allows_retry(tmp_path, monkeypatch):
    external = tmp_path / "filings"
    monkeypatch.setenv("SEC_FILINGS_DIR", str(external))
    app = setup_cockpit(tmp_path)
    raw = b"<DOCUMENT>\n<TYPE>DEFM14A\n<FILENAME>offer.htm\n<TEXT>Sale</TEXT>\n</DOCUMENT>\n"
    digest = write(app.deals.lookup_path("found"), raw)
    result = dict(sha256=digest, documents=[dict(filename="offer.htm", html=True)], form_type="DEFM14A",
                  date_filed="2020-12-01", index_url="index", source_url="source")
    with app.workspace.write() as db:
        db.execute(
            "INSERT INTO jobs(id,kind,actor,created_at,ended_at,state,params,result) "
            "VALUES ('found','lookup','local',?,?,'completed','{}',?)", (_now(), _now(), json.dumps(result)))
    request = dict(lookup_id="found", document="offer.htm", slug="sample", name="Sample")
    manifest = external / "MANIFEST.csv"
    manifest.mkdir()
    with pytest.raises(OSError):
        app.deals.add("local", request)
    assert not app.deals.added("sample") and not (external / "sample").exists()
    manifest.rmdir()
    assert app.deals.add("local", request) == {"slug": "sample"}
    row, = app.deals.added("sample")
    assert app.deals.filing_path(row).read_bytes() == raw
    assert row["sha256"] in manifest.read_text()
    assert app.workspace.history("sample") == {"history": []}
    assert not backup.rehearse(tmp_path, tmp_path / "backups", None)["differences"]


def test_approval_is_bound_to_the_evidence_and_computed_results(tmp_path):
    app = setup_cockpit(tmp_path)
    assert approve(app)["status"] == "reviewed"
    assert app.list_deals("local")[0]["deal_review"]["status"] == "reviewed"
    # Assemble the release plan only. Nothing is exported.
    assert export_repo.deal_plan(app, "example", "working")[0][0] == "extraction/example.json"
    with sqlite3.connect(app.workspace.db_path) as db:
        db.execute("UPDATE deal_review SET review_sha256='old-engine-output'")
    status = app.trace.deal_review("example")
    assert status["status"] == "in_review" and status["outdated"] and not status["edited_since"]
    assert (status["actor"], status["revision"]) == ("reviewer", 0)
    with pytest.raises(export_repo.Refused, match="human review"):
        export_repo.deal_plan(app, "example", "working")
    assert approve(app)["status"] == "reviewed"
    _, path, _ = app.resolve("example")
    path.write_bytes(path.read_bytes() + b" ")
    assert app.trace.deal_review("example")["status"] != "reviewed"
    assert app.list_deals("local")[0]["deal_review"]["outdated"]
    with pytest.raises(Conflict):
        approve(app)


def test_pre_migration_review_is_readable_but_needs_confirmation(tmp_path):
    app = setup_cockpit(tmp_path)
    db_path = app.workspace.db_path
    with app.workspace.write() as db:
        db.execute("ALTER TABLE deal_review DROP COLUMN review_sha256")
        db.execute("ALTER TABLE deal_review DROP COLUMN base_id")
        db.execute("INSERT INTO deal_review VALUES('example','reviewed',0,'alex','then')")
    status = app.trace.deal_review("example")
    assert status["outdated"] and status["status"] == "in_review"
    assert status["actor"] == "alex" and status["at"] == "then"
    with sqlite3.connect(db_path) as db:
        assert len(db.execute("PRAGMA table_info(deal_review)").fetchall()) == 5
    assert approve(app)["status"] == "reviewed"


def edit(app, operations, revision=0):
    ws = app.workspace
    base = ws.base(ws.item("example"))
    return ws.edit("example", dict(revision=revision, base_sha256=base["sha256"], reason="Review the evidence",
                                   operations=operations), "editor")


def test_excel_and_working_copy_preserve_the_last_review_after_an_edit(tmp_path):
    app = setup_cockpit(tmp_path)
    old = approve(app)
    edit(app, [dict(type="update", section="events", id="e4", values={"note": "A revised note."})])
    status = app.trace.deal_review("example")
    assert status["edited_since"] and status["status"] == "in_review" and status["recorded_status"] == "reviewed"
    assert (status["actor"], status["revision"], status["at"]) == ("reviewer", 0, old["at"])
    raw, _, _ = provenance.download(app, "example", fmt="xlsx")
    with io.BytesIO(raw) as source:
        book = openpyxl.load_workbook(source, read_only=True)
        rows = {row[0]: row[1] for row in book["Source"].values if len(row) > 1}
        book.close()
    assert rows["Review set by"] == "reviewer"
    assert rows["Review set at"] == old["at"]
    assert "Reviewed at revision 0" in rows["Review status"] and "edited since" in rows["Review status"]


def test_restored_revision_with_different_content_needs_review(tmp_path):
    app = setup_cockpit(tmp_path)
    edit(app, [dict(type="update", section="events", id="e4", values={"note": "First."})])
    approve(app)
    assert app.list_deals("local")[0]["deal_review"]["status"] == "reviewed"
    with app.workspace.write() as db:
        db.execute("UPDATE revisions SET snapshot=replace(snapshot,'First.','Other.')")
    assert app.list_deals("local")[0]["deal_review"]["outdated"]
    assert app.deal("example")["deal_review"]["outdated"]


def test_identical_ledger_with_a_changed_calculation_needs_new_approval(tmp_path):
    app = setup_cockpit(tmp_path)
    ws = app.workspace
    base = ws.base(ws.item("example"))
    payload = ws.deal("example")
    _, _, entry = app.resolve("example")
    before = payload["workspace"]["review_sha256"]
    stale = trace._review_hash("example", payload["doc"], dict(base, sha256="earlier"), entry, payload["derived"])
    payload["derived"]["bids"][0]["live_lo"] += 1
    changed = trace._review_hash("example", payload["doc"], base, entry, payload["derived"])
    for digest in (stale, changed):
        assert digest != before
        with pytest.raises(Conflict, match="Reload before sign-off"):
            app.trace.set_deal_review("example", dict(status="reviewed", revision=0, review_sha256=digest), "reviewer")


def test_only_verified_wording_changes_can_be_edited_as_drafts(tmp_path):
    app = setup_cockpit(tmp_path)
    ws = app.workspace
    catalog = ws.catalog()
    version = catalog["deals"]["example"]["versions"][0]
    version["receipts"] = "_dev/cockpit/versions"
    schema = spec.build_json_schema()
    schema["description"] = "Different wording for reviewers."
    path = tmp_path / version["receipts"] / "schema.json"
    version["schema_sha256"] = write(path, render_json(schema))
    write(ws.catalog_path, render_json(catalog))
    payload = ws.deal("example")
    assert payload["workspace"]["editable"] and payload["workspace"]["provenance_warning"]
    with pytest.raises(Conflict):
        approve(app)
    path.write_bytes(path.read_bytes() + b" ")
    assert not ws.deal("example")["workspace"]["editable"]
    schema["required"].append("invented")
    version["schema_sha256"] = write(path, render_json(schema))
    write(ws.catalog_path, render_json(catalog))
    assert not ws.deal("example")["workspace"]["editable"]


def test_missing_catalog_hash_needs_corroboration_and_conflicts_fail_closed(tmp_path):
    app = setup_cockpit(tmp_path)
    ws = app.workspace
    base = ws.base(ws.item("example"))
    doc = ws.deal("example")["doc"]
    current = base.pop("schema_sha256")
    assert not ws.compatible(doc, base)
    base["checker"] = {"schema_sha256": current, "schema_version": spec.SCHEMA_VERSION}
    assert ws.compatible(doc, base)
    base["schema_sha256"] = "bad"
    assert not ws.compatible(doc, base)
