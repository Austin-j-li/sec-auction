"""Focused end-to-end tests for cockpit workspaces, v1 SQLite/.xlsx upgrade, Ask Claude, instructions, worker, and HTTP API."""

import hashlib
import io
import json
import os
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import openpyxl
import pytest

import repo_check
from cockpit import access, ask, backup, data, export_repo, provenance, runs, server, trace, worker
from cockpit.instructions import REPOSITORY_INSTRUCTION
from cockpit.workspace import Conflict, WorkspaceError, _now, render_json
from ledger import spec
from sandbox import run_model
from test_ledger_engine import bid, ledger, nda, opening, sign

QUOTE = "The parties discussed an offer."


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return hashlib.sha256(content).hexdigest()


def setup_cockpit(root, doc=None):
    doc = doc or ledger(opening(), nda(), nda("b2"), bid(), bid("b2"), sign(t=6, r=1))
    filing = root / "raw_filing/example_2020-12-01_DEFM14A.htm"
    digest = write(filing, f"<html><body><p>{QUOTE}</p></body></html>".encode())
    entry = dict(file=filing.name, deal="example", form_type="DEFM14A", date_filed="2020-12-01", sha256=digest)
    write(filing.parent / "MANIFEST.csv", (",".join(entry) + "\n" + ",".join(entry.values()) + "\n").encode())
    guide = write(root / REPOSITORY_INSTRUCTION, (spec.REPO_ROOT / REPOSITORY_INSTRUCTION).read_bytes())
    rel = "_dev/cockpit/versions/example.json"
    sha = write(root / rel, render_json(doc))
    base = dict(id="v1", kind="import", label="Original", path=rel, sha256=sha,
                instruction_version=spec.INSTRUCTION_VERSION, instruction_sha256=guide, filing_sha256=digest,
                schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256())
    record = dict(name="Example", versions=[base], filing=entry, default_base="v1")
    write(root / "_dev/cockpit/catalog.json", render_json(dict(schema_version=1, deals={"example": record})))
    return data.Cockpit(root)


def edit(app, *ops):
    ws = app.deal("example")["workspace"]
    return app.workspace.edit("example", dict(revision=ws["revision"], base_sha256=ws["base_sha256"],
                                              reason="Review update", operations=list(ops)), "editor")


def update(eid, **values):
    return dict(type="update", section="events", id=eid, values=values)


def approve(app):
    ws = app.deal("example")["workspace"]
    return app.trace.set_deal_review("example", dict(revision=ws["revision"], review_sha256=ws.get("review_sha256"),
                                                     status="reviewed"), "reviewer")["deal_review"]


# ── 1. End-to-end v1 SQLite + .xlsx Archive Upgrade (ledger-live shape) ──────


def test_v1_sqlite_and_xlsx_archive_upgrade_end_to_end(tmp_path, capsys):
    app = setup_cockpit(tmp_path)
    ws = app.workspace
    catalog = ws.catalog()
    fresh = catalog["deals"]["example"]["versions"].pop()
    del catalog["deals"]["example"]["default_base"]
    write(ws.catalog_path, render_json(catalog))

    # Recreate live ledger-live v1 SQLite shape: missing deal_review.review_sha256/base_id and threads.base_id,
    # holding an .xlsx version, deal_base, human-edited revision 1, pre-migration deal_review, thread, and activity.
    xlsx_rel = "_dev/cockpit/state/versions/example/old/example.xlsx"
    xlsx_sha = write(tmp_path / xlsx_rel, b"original workbook bytes")
    with ws.write() as db:
        db.execute("ALTER TABLE deal_review DROP COLUMN review_sha256")
        db.execute("ALTER TABLE deal_review DROP COLUMN base_id")
        db.execute("ALTER TABLE threads DROP COLUMN base_id")
        db.execute("""INSERT INTO versions (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,
                      instruction_sha256,filing_sha256,started_by,started_at,finished_at,receipts,checker)
                      VALUES ('example','old','Earlier Excel',?,?,'raw','A','A','high','v1.3','abc',?,
                              'austin','2026-10-10','2026-10-10','','{}')""", (xlsx_rel, xlsx_sha, fresh["filing_sha256"]))
        db.execute("INSERT INTO deal_bases VALUES ('example', 'old')")
        db.execute("""INSERT INTO revisions VALUES ('example',1,'old',?,'2026-10-11','austin','Excel edit',
                      '1 change','[]','{"sheets":{},"row_review":{"e1":"reviewed"}}')""", (xlsx_sha,))
        db.execute("INSERT INTO deal_review VALUES ('example','reviewed',1,'austin','2026-10-12')")
        db.execute("INSERT INTO threads VALUES ('t1','example','row','Events','e1','Old event','austin','2026-10-11',NULL,NULL)")
        db.execute("INSERT INTO comments VALUES ('m1','t1',NULL,'austin','2026-10-11','Check date.',NULL,NULL,NULL)")
        trace._activity(db, "example", "austin", "extraction", summary="Earlier run", version_id="old")
        before_rev1 = tuple(db.execute("SELECT * FROM revisions WHERE revision=1").fetchone())

    # Before any JSON reading exists: pending, non-blocked, read-only .xlsx & archive:1 downloadable, excluded from --all-pending.
    listed, = app.list_deals("local")
    assert listed["pending"] and listed["workbook_count"] == 1 and not listed["blocked"]
    payload = app.deal("example")
    book, = payload["workbooks"]
    assert payload["pending"] and not payload["workspace"]["editable"] and book["revisions"] == [1] and "path" not in book
    assert provenance.download(app, "example", "old", "xlsx") == (b"original workbook bytes", "example-old.xlsx", provenance.XLSX_MEDIA_TYPE)
    raw_arch, arch_name, _ = provenance.download(app, "example", "archive:1", "json")
    assert arch_name == "example-workbook-r1.json" and json.loads(raw_arch)["reason"] == "Excel edit"
    with pytest.raises(WorkspaceError):
        provenance.download(app, "example", "old", "json")
    with pytest.raises(WorkspaceError, match="read-only"):
        app.runs.version_action("example", "local", dict(action="hide", version_id="old"))
    assert app.trace.activity("local", account=True)["items"][0]["workbook"]
    assert app.trace.comments("example")["threads"][0]["target_missing"]
    assert backup.snapshot(app)["summary"]["example"]["comments"] == 1

    flags = ["enqueue", "--repo-root", str(tmp_path), "--user", "local", "--dry-run"]
    assert runs.main([*flags, "--all-pending"]) == 0 and json.loads(capsys.readouterr().out)["enqueued"] == []
    assert runs.main([*flags, "--deals", "example"]) == 0 and json.loads(capsys.readouterr().out)["enqueued"] == ["example"]

    # First JSON reading arrives (even if a second finishes out of order): pins first JSON base, isolates old .xlsx review & revision 1.
    checker = json.dumps(dict(schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256()))
    for ident, started in (("fast", "10:05"), ("slow", "10:00")):
        with ws.write() as db:
            db.execute("""INSERT INTO versions (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,
                          instruction_sha256,filing_sha256,started_by,started_at,finished_at,receipts,checker)
                          VALUES ('example',?,?,?,?,'raw','A','A','high',?,?,?,'local',?,'2026-12-19T10:20','',?)""",
                       (ident, ident, fresh["path"], fresh["sha256"], fresh["instruction_version"],
                        fresh["instruction_sha256"], fresh["filing_sha256"], f"2026-12-19T{started}", checker))
            ws.pin_first_ledger(db, "example", ident)
    cur = app.deal("example")
    assert cur["workspace"]["base_version"] == "fast" and cur["workspace"]["revision"] == 0 and cur["workspace"]["editable"]
    assert cur["deal_review"]["status"] == "unreviewed" and not cur["deal_review"]["actor"]
    with pytest.raises(WorkspaceError):
        ws.rebase_preview("example", "old")
    with pytest.raises(WorkspaceError):
        edit(app, {"type": "restore", "target_revision": 1})

    # Re-opening upgrades missing v1 columns on write; JSON edits start at rev 2 while archived rev 1 stays untouched.
    assert approve(app)["status"] == "reviewed"
    edited = edit(app, update("e4", note="JSON edit."))
    assert edited["workspace"]["revision"] == 2 and [r["revision"] for r in ws.history("example")["history"]] == [2, 0]
    with ws.read() as db:
        assert tuple(db.execute("SELECT * FROM revisions WHERE revision=1").fetchone()) == before_rev1
        cols = {r[1] for r in db.execute("PRAGMA table_info(deal_review)")}
        assert {"review_sha256", "base_id"} <= cols
    (tmp_path / xlsx_rel).write_bytes(b"tampered")
    with pytest.raises(WorkspaceError, match="hash"):
        provenance.download(app, "example", "old", "xlsx")


# ── 2. Workspace Editing, Filing Integrity & Sign-off Binding ────────────────


def test_filing_tamper_and_missing_quotes_block_even_with_warm_cache(tmp_path):
    app = setup_cockpit(tmp_path)
    assert app.list_deals()[0]["check"]["quotes_verified"] and not app.deal("example")["blocked"]
    _, filing, _ = app.resolve("example")
    st = filing.stat()
    filing.write_bytes(filing.read_bytes().replace(b"<p>", b"<b>"))
    os.utime(filing, ns=(st.st_atime_ns, st.st_mtime_ns))
    for view in (app.deal("example"), *app.list_deals(), *data.Cockpit(tmp_path).list_deals()):
        assert view["blocked"] and view["check"]["errors"]

    doc = app.deal("example")["doc"]
    doc["events"][3]["quote"] = "Not present in filing."
    app2 = setup_cockpit(tmp_path / "missing", doc)
    assert app2.list_deals()[0]["blocked"] and app2.list_deals()[0]["check"]["quotes_verified"] is False


def test_batch_edits_reference_guards_and_row_review_lifecycle(tmp_path):
    doc = ledger(opening(), nda(), bid(), bid(t=4, price=12), bid(t=5, reaffirms_prior=True))
    app = setup_cockpit(tmp_path, doc)
    with pytest.raises(WorkspaceError, match="still referenced"):
        edit(app, dict(type="delete", section="events", id="e1"))
    with pytest.raises(WorkspaceError, match="e5"):
        edit(app, dict(type="delete", section="events", id="e4"))
    edit(app, dict(type="delete", section="events", id="e4"), update("e5", same_offer_as="e3"))

    # Explicit review survives its batch; interrupted calculation marks review pending until restored.
    saved = edit(app, update("e3", note="Updated."), dict(type="review", id="e3", status="reviewed"))
    assert saved["row_review"]["e3"]["status"] == "reviewed"
    broken = edit(app, dict(type="update_deal", values={"slug": "other"}))
    assert broken["derived"]["error"] and broken["row_review"]["e3"]["pending"] is True
    fixed = edit(data.Cockpit(tmp_path), dict(type="update_deal", values={"slug": "example"}))
    assert fixed["row_review"]["e3"]["status"] == "reviewed"


def test_signoff_binding_provenance_and_excel_review_metadata(tmp_path):
    app = setup_cockpit(tmp_path)
    old = approve(app)
    assert old["status"] == "reviewed" and export_repo.deal_plan(app, "example", "working")[0][0] == "extraction/example.json"

    # Tampered review hash invalidates approval and blocks export_repo.
    with sqlite3.connect(app.workspace.db_path) as db:
        db.execute("UPDATE deal_review SET review_sha256='stale'")
    assert app.trace.deal_review("example")["outdated"]
    with pytest.raises(export_repo.Refused, match="human review"):
        export_repo.deal_plan(app, "example", "working")

    # Re-approve, then edit -> Excel Source sheet preserves last approval metadata.
    old = approve(app)
    edit(app, update("e4", note="Revised note."))
    raw, _, _ = provenance.download(app, "example", fmt="xlsx")
    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True)
    rows = {r[0]: r[1] for r in book["Source"].values if len(r) > 1}
    book.close()
    assert rows["Review set by"] == "reviewer" and "edited since" in rows["Review status"]

    # Verified wording-only schema change stays draft-editable with provenance_warning, unapprovable; structural change locks read-only.
    ws = app.workspace
    cat = ws.catalog()
    ver = cat["deals"]["example"]["versions"][0]
    ver["receipts"] = "_dev/cockpit/versions"
    schema = spec.build_json_schema()
    schema["description"] = "Wording tweak."
    ver["schema_sha256"] = write(tmp_path / ver["receipts"] / "schema.json", render_json(schema))
    write(ws.catalog_path, render_json(cat))
    p = ws.deal("example")
    assert p["workspace"]["editable"] and p["workspace"]["provenance_warning"]
    with pytest.raises(Conflict):
        approve(app)
    schema["required"].append("invented")
    ver["schema_sha256"] = write(tmp_path / ver["receipts"] / "schema.json", render_json(schema))
    write(ws.catalog_path, render_json(cat))
    p2 = ws.deal("example")
    assert not p2["workspace"]["editable"] and not p2["compatible"] and not p2["blocked"]


# ── 3. Ask Claude, Instructions & Export Repo ─────────────────────────────────


def test_ask_preview_assess_sandbox_and_acceptance(tmp_path):
    app = setup_cockpit(tmp_path)
    deal = app.deal("example")
    _, path, _ = app.resolve("example")
    filing = app.filing(path)
    cite = dict(source="filing.txt", line=1, quote=QUOTE)
    op = dict(type="update", section="events", id="e4", values=[dict(field="upfront", value=dict(kind="point", val=12, hi=None, lo=None))])
    reply = dict(answer="Update price.", reason="Check amount", evidence=[cite], operations=[op])
    assessed = ask.assess_reply(app, deal, "local", reply, {"filing.txt": [QUOTE]}, filing)
    assert assessed["proposal"]["operations"] == [update("e4", upfront=dict(kind="point", val=12))]
    assert "proposal" not in ask.assess_reply(app, deal, "local", dict(reply, evidence=[]), {"filing.txt": [QUOTE]}, filing)

    # Preview human draft with errors stays separate and does not mutate saved revision.
    bad_ins = dict(type="insert", section="events", after_id="e1", client_id="new-1",
                   values=dict(deal["doc"]["events"][1], event_type="other_material_event", party_id="target",
                               material_kind="other", quote="Missing quote"))
    bad_ins["values"].pop("id")
    with pytest.raises(WorkspaceError, match="quote.not_found"):
        ask.preview(app, deal, "local", [bad_ins])
    human = ask.request(app, "example", "local", dict(action="preview", human=True, operations=[bad_ins], **deal["workspace"]))
    assert human["remaining_errors"] == 1 and app.deal("example")["workspace"]["revision"] == 0

    # The packet is mounted read-only and the reader gets no write or web tools.
    (tmp_path / "review").mkdir()
    cmd = ask._review_command(tmp_path, tmp_path / "review")
    mount = cmd.index(str(tmp_path / "review"))
    assert cmd[0] == "bwrap" and "--unshare-all" in cmd and cmd[mount - 1] == "--ro-bind"
    argv = run_model.provider_command({"provider": ask.PROVIDER, "model": ask.MODEL, "effort": ask.EFFORT}, ask.PROMPT,
                                      output_schema=json.dumps(ask.REPLY_SCHEMA))
    assert argv[argv.index("--tools") + 1] == "Bash,Read" and argv[argv.index("--model") + 1] == ask.MODEL
    assert json.loads(argv[argv.index("--json-schema") + 1]) == ask.REPLY_SCHEMA

    # Only a finished answer from the requested model is used.
    svc = worker.Worker(tmp_path)

    def answered(*events, code=0, **result):
        done = dict(type="result", subtype="success", is_error=False, stop_reason="tool_use",
                    modelUsage={ask.MODEL: {}}, structured_output={"answer": "OK"}) | result
        write(tmp_path / "events.jsonl", "".join(json.dumps(e) + "\n" for e in (*events, done)).encode())
        return ask._read_answer(tmp_path, code, svc, "local")

    assert answered() == {"answer": "OK"}
    web = {"message": {"content": [{"type": "tool_use", "name": "WebFetch"}]}}
    for match, events, result in [
        ("safety filter", (), dict(stop_reason="refusal")),
        ("different model", (), dict(modelUsage={"claude-other": {}})),
        ("outside the supplied evidence", (web,), {}),
        ("usable answer", (), dict(structured_output=None)),
        ("did not finish", (), dict(subtype="error_max_structured_output_retries", is_error=True)),
    ]:
        with pytest.raises(WorkspaceError, match=match):
            answered(*events, **result)
    limit = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 4102444800}}
    assert not svc.in_cooldown("local", "claude")
    with pytest.raises(WorkspaceError, match="usage limit"):
        answered(limit, code=1, subtype="error_during_execution", is_error=True)
    assert svc.in_cooldown("local", "claude") and not svc.in_cooldown("local", "chatgpt")

    # A question queued for an earlier review model is closed. It never runs on another account.
    with app.workspace.write() as db:
        db.execute("INSERT INTO jobs(id,kind,slug,actor,created_at,state,params) VALUES ('old','ask','example','local',?,'queued',?)",
                   (_now(), json.dumps(dict(engine="astra63", model="gpt-6.3-astra", account="chatgpt"))))
    ask.dispatch(svc, [])
    assert svc.job("old")["state"] == "failed" and "Ask again" in svc.job("old")["error"]

    # Proposal acceptance binds actor and exact operations.
    params = dict(revision=0, base_sha256=deal["workspace"]["base_sha256"], derive_version=deal["derived"]["derive_version"])
    accept_op = update("e4", note="Accepted note.")
    with app.workspace.write() as db:
        db.execute("INSERT INTO jobs(id,kind,slug,actor,created_at,state,params,result) VALUES ('j1','ask','example','local','2026-10-15','completed',?,?)",
                   (json.dumps(params), json.dumps(dict(proposal=dict(operations=[accept_op], reason="Agreed.")))))
    req = dict(params, proposal_id="j1", operations=[accept_op], reason="Agreed.")
    with pytest.raises(WorkspaceError):
        app.workspace.edit("example", req, "alex")
    app.workspace.edit("example", req, "local")
    assert app.runs.ask_turns("example", "local")[-1]["result"]["accepted_revision"] == 1


def test_instructions_publish_and_export_repo_plan(tmp_path):
    app = setup_cockpit(tmp_path / "src")
    dst = tmp_path / "dst"
    cur_guide = (spec.REPO_ROOT / REPOSITORY_INSTRUCTION).read_bytes()
    write(dst / REPOSITORY_INSTRUCTION, cur_guide)
    write(dst / "_dev/tools/ledger/spec.py", Path(spec.__file__).read_bytes())

    inst = app.instructions
    draft = inst.request("local", {"action": "draft", "from": inst.list()["default_id"]})
    item = draft["item"]
    updated = draft["text"] + "\nUse the assigned filing.\n"
    saved = inst.request("local", dict(action="save", id=item["id"], base_sha256=item["sha256"], text=updated))
    with pytest.raises(export_repo.Refused, match="draft"):
        export_repo.instruction_plan(app, item["id"], dst)
    sha = saved["item"]["sha256"]
    inst.request("local", dict(action="publish", id=item["id"], base_sha256=sha, name="Revised", note="Clarify."))
    plan = export_repo.instruction_plan(app, "Revised", dst)
    assert "dry run" in export_repo.run(app, plan, False, dst)[-1] and (dst / REPOSITORY_INSTRUCTION).read_bytes() == cur_guide
    export_repo.run(app, plan, True, dst)
    assert (dst / REPOSITORY_INSTRUCTION).read_bytes() == updated.encode() and sha in (dst / "_dev/tools/ledger/spec.py").read_text()


# ── 4. Worker Sign-in Safety, Add-Deal Rollback, HTTP API & Repo Checks ──────


@pytest.mark.parametrize("action", ["cancel", "disconnect", "connect"])
def test_cancelled_sign_in_cannot_replace_token(tmp_path, monkeypatch, action):
    monkeypatch.setenv("COCKPIT_TOKEN_ROOT", str(tmp_path / "accounts"))
    app = setup_cockpit(tmp_path)
    svc = worker.Worker(tmp_path)
    tok = runs.token_path("local")
    write(tok, b"original")
    job_id = app.runs.account_action("local", {"action": "connect"}, "claude")["connect"]["job_id"]

    def race(jid, staging, prov):
        svc.update(jid, state="completing")
        app.runs.account_action("local", dict(action=action, job_id=jid), prov)
        return "replacement"

    monkeypatch.setattr(svc, "code_login", race)
    svc.sign_in(svc.job(job_id))
    assert svc.job(job_id)["state"] == "cancelled"
    assert (not tok.exists()) if action == "disconnect" else (tok.read_bytes() == b"original")


def test_token_split_across_terminal_reads_is_saved_whole(tmp_path, monkeypatch):
    monkeypatch.setenv("COCKPIT_TOKEN_ROOT", str(tmp_path / "accounts"))
    app = setup_cockpit(tmp_path)
    token = "sk-ant-oat01-" + "a" * 95
    cli = tmp_path / "claude"
    cli.write_text(f"""#!{sys.executable}
import sys, time
print("https://claude.com/cai/oauth/authorize?x=1 Paste code", flush=True)
sys.stdin.readline()
print("{token[:60]}", end="", flush=True); time.sleep(0.8); print("{token[60:]}", flush=True); time.sleep(2)
""")
    cli.chmod(0o700)
    monkeypatch.setattr(worker, "CLAUDE", str(cli))
    svc = worker.Worker(tmp_path)
    job_id = app.runs.account_action("local", {"action": "connect"}, "claude")["connect"]["job_id"]
    svc.update(job_id, input="code", state="waiting_for_code")
    svc.sign_in(svc.job(job_id))
    assert svc.job(job_id)["state"] == "completed" and runs.token_path("local").read_text().strip() == token


def test_new_login_clears_an_old_usage_limit(tmp_path):
    app = setup_cockpit(tmp_path)
    svc = worker.Worker(tmp_path)

    def connect(at):
        with app.workspace.write() as db:
            db.execute("INSERT OR REPLACE INTO accounts VALUES ('local','claude',?,NULL)", (at,))

    connect("2020-01-01T00:00:00+00:00")
    svc.note_usage_limit("local", "claude", "2099-01-01T00:00:00Z")
    assert svc.in_cooldown("local", "claude")
    connect("2098-01-01T00:00:00+00:00")
    assert not svc.in_cooldown("local", "claude")


def test_unexpected_import_error_keeps_the_finished_run(tmp_path):
    app = setup_cockpit(tmp_path)
    run_dir = tmp_path / "_dev/runs/cockpit-j9"
    write(run_dir / "events.jsonl", b'{"type":"result"}\n')
    write(run_dir / "extraction/example.json", b"{}")
    with app.workspace.write() as db:
        db.execute("INSERT INTO jobs(id,kind,slug,actor,created_at,state,params,run_dir) VALUES ('j9','extract','example','local',?,'importing','{}',?)",
                   (_now(), str(run_dir)))
    svc = worker.Worker(tmp_path)

    def broken(job):
        raise sqlite3.OperationalError("database is locked")

    svc.guarded(svc.job("j9"), broken)
    kept = tmp_path / "_dev/cockpit/state/jobs/j9/attempt-1"
    assert svc.job("j9")["state"] == "failed" and (run_dir / "extraction/example.json").is_file()
    assert (kept / "events.jsonl.gz").is_file() and (kept / "example.json").is_file()


def test_ledger_from_an_earlier_guide_can_be_read_but_not_signed_off(tmp_path, monkeypatch):
    app = setup_cockpit(tmp_path)
    monkeypatch.setattr(spec, "INSTRUCTION_VERSION", "v9.9")
    deal = app.deal("example")
    assert deal["workspace"]["base_instruction_version"] != "v9.9"
    (tmp_path / "packet").mkdir()
    _, path, _ = app.resolve("example")
    params = dict(question="Why?", event_id=None, revision=0, base_sha256=deal["workspace"]["base_sha256"])
    assert ask.review_files(app, tmp_path / "packet", deal, app.filing(path), params, [])["guide.md"]
    with pytest.raises(Conflict, match="earlier guide"):
        app.trace.set_deal_review("example", dict(status="reviewed", revision=0, review_sha256=None), "local")


def test_add_deal_rolls_back_on_error_retries_and_survives_backup_rehearsal(tmp_path, monkeypatch):
    ext = tmp_path / "filings"
    monkeypatch.setenv("SEC_FILINGS_DIR", str(ext))
    app = setup_cockpit(tmp_path)
    raw = b"<DOCUMENT>\n<TYPE>DEFM14A\n<FILENAME>offer.htm\n<TEXT>Sale</TEXT>\n</DOCUMENT>\n"
    sha = write(app.deals.lookup_path("found"), raw)
    res = dict(sha256=sha, documents=[dict(filename="offer.htm", html=True)], form_type="DEFM14A",
               date_filed="2020-12-01", index_url="index", source_url="source")
    with app.workspace.write() as db:
        db.execute("INSERT INTO jobs(id,kind,actor,created_at,ended_at,state,params,result) VALUES ('found','lookup','local',?,?,'completed','{}',?)",
                   (_now(), _now(), json.dumps(res)))
    req = dict(lookup_id="found", document="offer.htm", slug="sample", name="Sample")
    manifest = ext / "MANIFEST.csv"
    manifest.mkdir()
    with pytest.raises(OSError):
        app.deals.add("local", req)
    assert not app.deals.added("sample") and not (ext / "sample").exists()
    manifest.rmdir()
    assert app.deals.add("local", req) == {"slug": "sample"}
    assert not backup.rehearse(tmp_path, tmp_path / "backups", None)["differences"]


def test_http_server_routes_and_csrf_guard(tmp_path):
    app = setup_cockpit(tmp_path)
    httpd = server.make_server(0, app)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        sess = json.loads(urllib.request.urlopen(f"{base}/api/session").read())
        assert sess["can_edit"] and sess["csrf_token"]
        deals = json.loads(urllib.request.urlopen(f"{base}/api/deals").read())
        assert len(deals) == 1 and deals[0]["slug"] == "example"
        deal = json.loads(urllib.request.urlopen(f"{base}/api/deal/example").read())
        assert deal["workspace"]["editable"]
        assert "engines" in json.loads(urllib.request.urlopen(f"{base}/api/account").read())
        assert "items" in json.loads(urllib.request.urlopen(f"{base}/api/instructions").read())
        assert "items" in json.loads(urllib.request.urlopen(f"{base}/api/activity").read())
        assert "history" in json.loads(urllib.request.urlopen(f"{base}/api/deal/example/history").read())
        assert "changes" in json.loads(urllib.request.urlopen(f"{base}/api/deal/example/changes").read())
        assert "changes" in json.loads(urllib.request.urlopen(f"{base}/api/deal/example/compare").read())
        assert "turns" in json.loads(urllib.request.urlopen(f"{base}/api/deal/example/ask").read())
        exported = json.loads(urllib.request.urlopen(f"{base}/api/deal/example/export?format=json").read())
        assert exported["deal"]["slug"] == "example"
        assert urllib.request.urlopen(f"{base}/api/deal/example/export?format=xlsx").read()[:2] == b"PK"
        # Method guards and missing CSRF token are rejected cleanly.
        with pytest.raises(urllib.error.HTTPError) as get_edit:
            urllib.request.urlopen(f"{base}/api/deal/example/edit")
        assert get_edit.value.code == 405
        post_hist = urllib.request.Request(f"{base}/api/deal/example/history", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as bad_post:
            urllib.request.urlopen(post_hist)
        assert bad_post.value.code == 405
        req = urllib.request.Request(f"{base}/api/deal/example/edit", data=b"{}",
                                     headers={"Content-Type": "application/json"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 403
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_cloudflare_access_jwt_verification(monkeypatch):
    monkeypatch.delenv(access.TEAM_ENV, raising=False)
    monkeypatch.delenv(access.AUD_ENV, raising=False)
    assert access.settings() is None and access.Verifier().email("not-a-jwt") is None

    monkeypatch.setenv(access.TEAM_ENV, "team.cloudflareaccess.com")
    monkeypatch.setenv(access.AUD_ENV, "aud-tag")
    assert access.settings() == ("https://team.cloudflareaccess.com", "aud-tag")
    if access.jwt is None:
        assert not access.Verifier().configured and access.Verifier().email("not-a-jwt") is None
        return

    jwk, jwt = access.jwk, access.jwt
    key = jwk.JWK.generate(kty="RSA", size=2048, kid="k1", use="sig", alg="RS256")
    jwks = json.dumps({"keys": [json.loads(key.export_public())]})
    monkeypatch.setattr(access, "fetch_keys", lambda url: jwks)
    v = access.Verifier()
    now = int(access.wall_clock())

    def sign_tok(**claims):
        tok = jwt.JWT(header={"alg": "RS256", "kid": "k1"}, claims=claims)
        tok.make_signed_token(key)
        return tok.serialize()

    assert v.email(sign_tok(iss="https://team.cloudflareaccess.com", aud=["aud-tag"], exp=now + 300, email="Alice@Example.com")) == "alice@example.com"
    assert v.email(sign_tok(iss="https://team.cloudflareaccess.com", aud=["wrong"], exp=now + 300, email="a@b.com")) is None
    assert v.email(sign_tok(iss="https://team.cloudflareaccess.com", aud=["aud-tag"], exp=now - 300, email="a@b.com")) is None
    assert v.email(sign_tok(iss="https://team.cloudflareaccess.com", aud=["aud-tag"], exp=now + 300, nbf=now + 300, email="a@b.com")) is None
    assert v.email("not-a-jwt") is None


def test_repo_hygiene_and_release_dependency_check(tmp_path, monkeypatch):
    dec = "_dev/alignment_sprint/DECISIONS.md"
    write(tmp_path / dec, b"# Current decisions\n[Source](../../missing.md)\n")
    write(tmp_path / "AGENTS.md", f"[Rules]({dec}#bad-heading)\n".encode())
    write(tmp_path / "_dev/runs/packet/draft.md", b"[Tmp](absent.md)")
    errs = []
    repo_check._check_hygiene(tmp_path, errs)
    assert len(errs) == 2 and any("bad-heading" in e for e in errs) and any("missing.md" in e for e in errs)

    write(tmp_path / "raw_filing/MANIFEST.csv", b"deal\nprovidence-worcester\npetsmart\n")
    write(tmp_path / "ref/seed.csv", b"deal,target_name\nanswers,ANSWERS CORP\n")
    assert not repo_check.guide_examples(tmp_path, "Record answers to the questions.")
    assert repo_check.guide_examples(tmp_path, "Providence & Worcester, PETSMART and Answers Corp.") == [
        "answers corp", "petsmart", "providence worcester",
    ]

    tools = Path(__file__).parent
    script = (tools / "cockpit/deploy/release.sh").read_text()
    start = script.index('live_python - "$REQUIREMENTS"')
    assert start < script.index("systemctl --user stop")
    code = compile(script[start:].split("\n", 1)[1].split("\nPY\n", 1)[0], "release.sh", "exec")
    pins = (tools / "requirements.txt").read_text()
    monkeypatch.setattr(sys, "argv", ["release.sh", pins])
    exec(code, {})
    monkeypatch.setattr(sys, "argv", ["release.sh", pins + "\npypdf==0.0.0"])
    with pytest.raises(SystemExit, match="pypdf"):
        exec(code, {})


def test_workbook_rebase_does_not_suppress_edited_since_and_pin_preserves_catalog_base(tmp_path):
    # Bug 3: live workbook-era rebase rows must not hide edited_since on first JSON ledger rev-0 sign-off.
    app = setup_cockpit(tmp_path)
    ws = app.workspace
    catalog = ws.catalog()
    fresh = catalog["deals"]["example"]["versions"].pop()
    del catalog["deals"]["example"]["default_base"]
    write(ws.catalog_path, render_json(catalog))
    xlsx_rel = "_dev/cockpit/state/versions/example/old/example.xlsx"
    xlsx_sha = write(tmp_path / xlsx_rel, b"workbook bytes")
    with ws.write() as db:
        db.execute("""INSERT INTO versions (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,
                      instruction_sha256,filing_sha256,started_by,started_at,finished_at,receipts,checker)
                      VALUES ('example','old','Excel',?,?,'raw','A','A','high','v1.3','abc',?,'austin','2026-10-10','2026-10-10','','{}')""",
                   (xlsx_rel, xlsx_sha, fresh["filing_sha256"]))
        db.execute("INSERT INTO deal_bases VALUES ('example', 'old')")
        db.execute("""INSERT INTO revisions VALUES ('example',1,'old',?,'2026-10-11','austin','Rebase',
                      '1 change','[]','{"sheets":{}}')""", (xlsx_sha,))
        db.execute("""INSERT INTO revisions VALUES ('example',2,'old',?,'2026-10-12','austin','Rebase 2',
                      '1 change','[]','{"sheets":{}}')""", (xlsx_sha,))
        trace._activity(db, "example", "austin", "rebase", summary="Old workbook rebase", revision=2)
        checker = json.dumps(dict(schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256()))
        db.execute("""INSERT INTO versions (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,
                      instruction_sha256,filing_sha256,started_by,started_at,finished_at,receipts,checker)
                      VALUES ('example','v1','First JSON',?,?,'raw','A','A','high',?,?,?,'local','2026-12-20T10:00','2026-12-20T10:05','',?)""",
                   (fresh["path"], fresh["sha256"], fresh["instruction_version"], fresh["instruction_sha256"], fresh["filing_sha256"], checker))
        ws.pin_first_ledger(db, "example", "v1")
    assert approve(app)["status"] == "reviewed"
    edit(app, update("e4", note="Post-review edit."))
    assert app.trace.deal_review("example")["edited_since"] is True
    assert app.list_deals("local")[0]["deal_review"]["edited_since"] is True

    # Unified pin_first_ledger: an existing catalog JSON base must not be displaced when deal_bases holds a workbook.
    app2 = setup_cockpit(tmp_path / "hybrid")
    ws2 = app2.workspace
    with ws2.write() as db:
        db.execute("""INSERT INTO versions (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,
                      instruction_sha256,filing_sha256,started_by,started_at,finished_at,receipts,checker)
                      VALUES ('example','old','Excel',?,?,'raw','A','A','high','v1.3','abc',?,'austin','2026-10-10','2026-10-10','','{}')""",
                   (xlsx_rel, xlsx_sha, fresh["filing_sha256"]))
        db.execute("INSERT INTO deal_bases VALUES ('example', 'old')")
        ws2.pin_first_ledger(db, "example", "v2")
    assert app2.deal("example")["workspace"]["base_version"] == "v1"


def test_worker_import_version_end_to_end(tmp_path):
    # Exercises Worker.import_version (receipt copy, versions insert, pin_first_ledger, job completion).
    app = setup_cockpit(tmp_path)
    ws = app.workspace
    catalog = ws.catalog()
    fresh = catalog["deals"]["example"]["versions"].pop()
    del catalog["deals"]["example"]["default_base"]
    write(ws.catalog_path, render_json(catalog))

    run_dir = tmp_path / "_dev/runs/import-test"
    ledger_src = run_dir / "extraction/example.json"
    ledger_bytes = (tmp_path / fresh["path"]).read_bytes()
    write(ledger_src, ledger_bytes)
    prompt_sha = write(run_dir / "prompt.txt", b"blind prompt")
    write(run_dir / "metadata.json", render_json(dict(
        provider="sol", model="gpt-6.3-astra", effort="high",
        instruction_version=spec.INSTRUCTION_VERSION, instruction_sha256=fresh["instruction_sha256"],
        filing_sha256=fresh["filing_sha256"], prompt_sha256=prompt_sha,
    )))
    write(run_dir / "status.json", render_json({"provider": {"served_models": ["gpt-6.3-astra"]}, "usage": {"cost_usd": 0.1}}))
    write(run_dir / "events.jsonl", b'{"type":"turn.completed"}\n')
    job_params = dict(engine="astra63", provider="sol", model="gpt-6.3-astra", account="chatgpt", effort="high",
                      instruction=dict(id="repo", label=spec.INSTRUCTION_VERSION, sha256=fresh["instruction_sha256"]))
    with ws.write() as db:
        db.execute("""INSERT INTO jobs (id,kind,slug,actor,state,params,created_at,started_at)
                      VALUES ('j1','extract','example','local','running',?,?,?)""",
                   (json.dumps(job_params), _now(), "2026-12-20T12:00:00+00:00"))
        job = db.execute("SELECT * FROM jobs WHERE id='j1'").fetchone()

    w = worker.Worker(tmp_path)
    checker = dict(repaired=False, schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256())
    vid = w.import_version(job, run_dir, ledger_src, {"started_at": "2026-12-20T12:00:00+00:00", "ended_at": _now()}, checker)
    assert app.deal("example")["workspace"]["base_version"] == vid
    assert (tmp_path / "_dev/cockpit/state/versions/example" / vid / "example.json").read_bytes() == ledger_bytes
    with ws.read() as db:
        row = db.execute("SELECT state, version_id FROM jobs WHERE id='j1'").fetchone()
        assert (row["state"], row["version_id"]) == ("completed", vid)


def test_backup_completes_with_bad_external_filings_and_restore_needs_the_flag(tmp_path, monkeypatch, capsys):
    ext, dest, state = tmp_path / "ext", tmp_path / "backups", tmp_path / "_dev/cockpit/state"
    monkeypatch.setenv("SEC_FILINGS_DIR", str(ext))
    with setup_cockpit(tmp_path).workspace.write():
        pass  # creates the database
    lines = ["file,bytes,sha256"]
    for slug in ("gone", "good", "swapped", "unlisted"):
        sha = write(ext / slug / f"{slug}.htm", b"original")
        if slug != "unlisted":
            lines.append(f"{slug}.htm,8,{sha}")
        (state / "filings" / slug).mkdir(parents=True)
        (state / "filings" / slug / f"{slug}.htm").symlink_to(ext / slug / f"{slug}.htm")
    write(ext / "MANIFEST.csv", "\n".join(lines).encode())
    write(state / "versions/example/v2/example.json", b"local")

    def run(*args):
        code = backup.main([*map(str, args), "--repo-root", str(tmp_path)])
        return (code, *capsys.readouterr())

    code, out, err = run("create", "--dest", dest)
    good = Path(out.strip())
    assert (code, err) == (0, "")
    old = good.rename(dest / "20200101-000000Z")

    (ext / "gone/gone.htm").unlink()
    (ext / "unlisted/unlisted.htm").unlink()
    write(ext / "swapped/swapped.htm", b"tampered")
    code, out, err = run("create", "--dest", dest)
    made = Path(out.strip())
    assert code == 1 and all(f"filings/{slug}/{slug}.htm" in err for slug in ("gone", "swapped", "unlisted")) and "good.htm" not in err
    manifest = json.loads((made / "manifest.json").read_text())
    assert {Path(e["path"]).stem for e in manifest["external_filings"] if e.get("problem")} == {"gone", "swapped", "unlisted"}
    assert (made / backup.DB).is_file() and (made / "versions/example/v2/example.json").read_bytes() == b"local"
    assert old.is_dir()  # an expired backup may hold the last copy of a missing filing

    for number, source in enumerate((old, made)):
        target = tmp_path / f"restored-{number}"
        code, _, err = run("restore", source, "--state", target)
        assert code == 1 and "gone.htm" in err and "swapped.htm" in err and not target.exists()
        code, _, err = run("restore", source, "--state", target, "--allow-missing-filings")
        assert code == 0 and "gone.htm" in err and "swapped.htm" in err
        assert (target / "versions/example/v2/example.json").read_bytes() == b"local"
        assert (target / "filings/good/good.htm").read_bytes() == b"original" and (target / "filings/gone/gone.htm").is_symlink()

    for slug in ("gone", "swapped", "unlisted"):
        write(ext / slug / f"{slug}.htm", b"original")
    assert run("restore", old, "--state", tmp_path / "repaired")[0] == 0


def test_live_restore_fails_unfinished_jobs_and_other_restores_keep_them(tmp_path, monkeypatch):
    app = setup_cockpit(tmp_path)
    monkeypatch.setattr(backup, "services_active", lambda: [])
    unfinished = ("queued", "preparing", "running", "checking", "importing", "waiting_for_code")
    with app.workspace.write() as db:
        for state in (*unfinished, *runs.TERMINAL):
            db.execute("""INSERT INTO jobs (id,kind,slug,actor,state,params,created_at,pid,input,failure_reason,error)
                          VALUES (?,'extract','example','local',?,'{}',?,7,'code','usage_limit','earlier')""", (state, state, _now()))
    made = backup.create(tmp_path, tmp_path / "backups")

    aside = backup.restore(made, tmp_path / "aside", repo_root=tmp_path)
    assert not backup.compare_tables(made / backup.DB, aside / backup.DB)
    assert not backup.rehearse(tmp_path, tmp_path / "backups")["differences"]

    backup.restore(made, tmp_path / backup.STATE, replace=True, repo_root=tmp_path)
    rows = {row["id"]: row for row in worker.Worker(tmp_path).jobs("1")}
    for state in unfinished:
        row = rows[state]
        assert (row["state"], row["pid"], row["input"], row["failure_reason"]) == ("failed", None, None, None)
        assert row["error"].startswith("Restored from a backup.") and row["ended_at"]
    for state in runs.TERMINAL:
        assert (rows[state]["state"], rows[state]["error"], rows[state]["ended_at"]) == (state, "earlier", None)
