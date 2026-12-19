"""Exercise the browser's workspace and proposal APIs without a model or a deployment."""

import hashlib
import json
import os

import pytest

from cockpit import ask, data
from cockpit.instructions import REPOSITORY_INSTRUCTION
from cockpit.workspace import WorkspaceError, render_json
from ledger import spec

QUOTE = "The committee invited the buyers to participate in the sale process."


def save(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def example():
    shared = dict(process_id="p1", round_id="r1", party_id="b1", quote=QUOTE, page="3", note="Buyer A participated.")
    events = [
        dict(shared, id="e1", event_type="round_opened", party_id="target", date="2019-01-01",
             opening_trigger="competitive_outreach", finality="not_final", round_num=1),
        dict(shared, id="e2", event_type="nda_signed", date="2019-01-02"),
        dict(shared, id="e3", event_type="bid", date="2019-01-03", upfront=dict(kind="point", val=10),
             stock=dict(kind="exact", pct=0),
             conditions=dict.fromkeys(("due_diligence", "financing", "regulatory", "exclusivity"), "not_stated")),
    ]
    return dict(schema_version=spec.SCHEMA_VERSION, questions=[], events=events,
                deal=dict(slug="example", target_name="Example", filing_date="2020-12-01", filing_type="DEFM14A",
                          account="The target invited buyers.", agreed_consideration="Not reported.", background_pages="3"),
                parties=[dict(id="b1", role="bidder", name="Buyer A", bidder_type="financial")],
                processes=[dict(id="p1", process_num=1)])


def workspace(root, doc=None):
    filing = root / "raw_filing/example_2020-12-01_DEFM14A.htm"
    digest = save(filing, f"<html><p>{QUOTE}</p></html>".encode())
    entry = dict(file=filing.name, deal="example", form_type="DEFM14A", date_filed="2020-12-01", sha256=digest)
    save(filing.parent / "MANIFEST.csv", (",".join(entry) + "\n" + ",".join(entry.values()) + "\n").encode())
    guide = save(root / REPOSITORY_INSTRUCTION, (spec.REPO_ROOT / REPOSITORY_INSTRUCTION).read_bytes())
    path = "_dev/cockpit/original/example.json"
    sha = save(root / path, render_json(doc or example()))
    version = dict(id="v1", kind="import", label="Original", path=path, sha256=sha,
                   filing_sha256=digest, instruction_sha256=guide, instruction_version=spec.INSTRUCTION_VERSION,
                   schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256())
    record = dict(name="Example", versions=[version], filing=entry, default_base="v1")
    save(root / "_dev/cockpit/catalog.json", render_json(dict(schema_version=1, deals={"example": record})))
    return data.Cockpit(root)


def edit(app, *ops):
    state = app.deal("example")["workspace"]
    return app.workspace.edit("example", dict(revision=state["revision"], base_sha256=state["base_sha256"],
                                              reason="Check the source", operations=list(ops)), "editor")


def update(eid, **values):
    return dict(type="update", section="events", id=eid, values=values)


def test_overview_and_deal_recheck_the_bytes_even_with_a_warm_cache(tmp_path):
    app = workspace(tmp_path)
    first, = app.list_deals()
    assert first["check"]["quotes_verified"] and not first["blocked"]
    assert not app.deal("example")["blocked"]
    _, filing, _ = app.resolve("example")
    before = filing.stat()
    filing.write_bytes(filing.read_bytes().replace(b"<p>", b"<b>"))
    os.utime(filing, ns=(before.st_atime_ns, before.st_mtime_ns))
    for item in [app.deal("example"), *app.list_deals(), *data.Cockpit(tmp_path).list_deals()]:
        assert item["blocked"] and item["check"]["errors"]


def test_missing_quotes_are_detected_on_first_overview(tmp_path):
    doc = example()
    doc["events"][2]["quote"] = "The filing does not contain this sentence."
    app = workspace(tmp_path, doc)
    first, = app.list_deals()
    assert first["blocked"] and first["check"]["quotes_verified"] is False
    assert app.deal("example")["blocked"]


def delete(eid, section="events"):
    return dict(type="delete", section=section, id=eid)


def reviewed(eid):
    return dict(type="review", id=eid, status="reviewed")


def test_edits_follow_the_requested_order_and_validate_final_references(tmp_path):
    app = workspace(tmp_path)
    with pytest.raises(WorkspaceError, match="after_id"):
        edit(app, delete("e2"), dict(type="move", section="events", id="e3", after_id="e2"))
    with pytest.raises(WorkspaceError, match="still referenced"):
        edit(app, update("e1", round_id="r2"))
    with pytest.raises(WorkspaceError, match="still referenced"):
        edit(app, delete("e1"))
    assert app.deal("example")["workspace"]["revision"] == 0
    changed = edit(app, delete("e2"), delete("e3"), update("e1", round_id="r2"))
    assert [ev["round_id"] for ev in changed["doc"]["events"]] == ["r2"]


def test_edits_can_repair_a_later_reference_in_the_same_batch(tmp_path):
    app = workspace(tmp_path)
    with pytest.raises(WorkspaceError, match="still referenced"):
        edit(app, delete("b1", "parties"))
    changed = edit(app, update("e1", round_id="r2"), update("e2", round_id="r2"), update("e3", round_id="r2"))
    assert not changed["blocked"]


def test_delete_cannot_silently_redirect_an_implicit_reaffirmation(tmp_path):
    doc = example()
    bid = doc["events"][-1]
    doc["events"] += [dict(bid, id="e4", date="2019-01-04", upfront=dict(kind="point", val=12)),
                      dict(bid, id="e5", date="2019-01-05", reaffirms_prior=True)]
    del doc["events"][-1]["upfront"]
    del doc["events"][-1]["stock"]
    app = workspace(tmp_path, doc)
    with pytest.raises(WorkspaceError, match="e5"):
        edit(app, delete("e4"))
    edit(app, delete("e4"), update("e5", same_offer_as="e3"))


def test_explicit_review_after_an_edit_survives_the_batch(tmp_path):
    app = workspace(tmp_path)
    edit(app, reviewed("e3"))
    saved = edit(app, update("e3", upfront=dict(kind="point", val=11)), reviewed("e3"))
    assert saved["row_review"]["e3"]["status"] == "reviewed"
    assert not edit(app, update("e3", note="Fresh note."))["row_review"]


@pytest.mark.parametrize("change", [True, False])
def test_interrupted_calculations_preserve_evidence_until_they_can_be_compared(tmp_path, change):
    app = workspace(tmp_path)
    edit(app, reviewed("e2"), reviewed("e3"))
    broken = edit(app, dict(type="update_deal", values={"slug": "other"}))
    assert broken["derived"]["error"]
    assert broken["row_review"]["e3"]["pending"] is True
    # Simulate another editor opening the saved draft after the interruption.
    app = data.Cockpit(tmp_path)
    if change:
        edit(app, dict(type="insert", section="parties", values=dict(id="b2", role="bidder", name="Buyer B")),
             dict(type="insert", section="events", after_id="e2", values=dict(example()["events"][1], id="e4", party_id="b2")))
    fixed = edit(app, dict(type="update_deal", values={"slug": "example"}))
    assert fixed["row_review"]["e2"]["status"] == "reviewed"
    assert ("e3" in fixed["row_review"]) == (not change)


def material_event():
    values = dict(example()["events"][1], event_type="other_material_event", party_id="target", material_kind="other")
    values.pop("id")
    return dict(type="insert", section="events", after_id="e1", client_id="new-other", values=values)


def test_previews_compare_issues_by_record_and_keep_human_drafts_separate(tmp_path):
    doc = example()
    doc["events"][2]["quote"] = "Missing from the filing."
    app = workspace(tmp_path, doc)
    deal = app.deal("example")
    insert = material_event()
    assert ask.preview(app, deal, "local", [insert])["remaining_errors"] == 1
    insert["values"]["quote"] = doc["events"][2]["quote"]
    with pytest.raises(WorkspaceError, match="quote.not_found"):
        ask.preview(app, deal, "local", [insert])
    result = ask.request(app, "example", "local", dict(action="preview", human=True, operations=[insert],
                                                       **deal["workspace"]))
    assert result["remaining_errors"] == len(result["issues"]) == 2
    unable = ask.preview(app, deal, "local", [dict(type="update_deal", values={"slug": "other"})], human=True)
    assert unable["calculation_error"] and not unable["effects"]
    assert app.deal("example")["workspace"]["revision"] == 0


def test_proposals_need_verified_evidence_and_only_change_explicit_fields(tmp_path):
    app = workspace(tmp_path)
    deal = app.deal("example")
    _, path, _ = app.resolve("example")
    filing = app.filing(path)
    sources = {"filing.txt": [QUOTE]}
    citation = dict(source="filing.txt", line=1, quote=QUOTE)
    value = dict(kind="point", val=12, hi=None, lo=None)
    fields = [dict(field="upfront", value=value)]
    op = dict(type="update", section="events", id="e3", values=fields)
    reply = dict(answer="Review the amount.", reason="Check the amount", evidence=[citation], operations=[op])
    assert "operations" in ask.REPLY_SCHEMA["properties"]
    result = ask.assess_reply(app, deal, "local", reply, sources, filing)
    assert result["proposal"]["operations"] == [update("e3", upfront=dict(kind="point", val=12))]
    for invalid in (dict(reply, evidence=[]), dict(reply, evidence=[dict(citation, line=2)]),
                    dict(reply, reason=""), dict(reply, operations=[dict(op, values=fields * 2)])):
        rejected = ask.assess_reply(app, deal, "local", invalid, sources, filing)
        assert rejected["warning"] and "proposal" not in rejected
    assert app.deal("example")["workspace"]["revision"] == 0


def test_ask_packet_is_bound_to_selected_repo_even_without_optional_sources(tmp_path):
    app = workspace(tmp_path)
    deal = app.deal("example")
    _, path, _ = app.resolve("example")
    folder = tmp_path / "packet"
    folder.mkdir()
    sources = ask.review_files(app, folder, deal, app.filing(path), dict(
        event_id="e3", revision=0, question="What is recorded?", base_sha256=deal["workspace"]["base_sha256"]), [])
    assert not any(sources[k] for k in ("voice.txt", "decisions.md", "collection.txt", "workbook.txt"))
    assert str(tmp_path) not in (folder / "calculations.json").read_text(encoding="utf-8")
    assert "decisions.md" in json.loads((folder / "question.json").read_text())["unavailable"]


def test_voice_notes_follow_exact_case_headings_and_general_summary():
    notes = spec.REPO_ROOT / "ref/alex_voice_notes_2026-08.docx"
    if not notes.is_file():
        pytest.skip("Optional source document is absent")
    specific = ask._voice_notes(notes, "providence-worcester")
    general = ask._voice_notes(notes, "datalink")
    assert any("I. Providence" in line for line in specific)
    assert any("Alex's summary" in line for line in general)
    assert general == ask._voice_notes(notes, "providence-worcester-2024")
    assert not any("II. Mac Gray" in line for line in specific + general)


def test_review_command_mounts_only_the_packet_as_read_only_and_uses_json(tmp_path):
    from sandbox import run_model

    auth = tmp_path / "actor" / "auth.json"
    folder = tmp_path / "review"
    folder.mkdir()
    save(auth.parent / "models_cache.json", b"{}")
    cmd = ask._review_command(tmp_path, folder, auth)
    assert cmd[0] == "bwrap" and "--die-with-parent" in cmd and "--unshare-all" in cmd
    index = cmd.index(str(folder))
    assert cmd[index - 1:index + 2] == ["--ro-bind", str(folder), str(run_model.WORK)]
    assert cmd[cmd.index(str(auth)) - 1] == "--ro-bind"
    assert (tmp_path / "codex/models_cache.json").read_bytes() == b"{}"
    assert cmd[cmd.index("--output-schema") + 1] == "reply.json"
    assert "--json" in cmd and "--ignore-rules" in cmd and "--ignore-user-config" in cmd
    assert all(not part.endswith("/extraction") for part in cmd)


def test_review_uses_only_the_completed_answer_and_rejects_unverified_activity(tmp_path):
    from cockpit.worker import Worker

    worker = Worker(tmp_path)

    def answer(*events, code=0, stderr=b""):
        save(tmp_path / "events.jsonl", b"".join(json.dumps(e).encode() + b"\n" for e in events))
        save(tmp_path / "stderr.log", stderr)
        return ask._read_answer(tmp_path, code, worker, "local")

    finished = {"type": "turn.completed", "model": ask.MODEL}
    reply = {"type": "item.completed", "item": {"type": "agent_message", "text": '{"answer":"OK"}'}}
    assert answer(reply, finished) == {"answer": "OK"}
    for events in [(reply,), (reply, dict(finished, model="unexpected")),
                   (reply, finished, {"type": "turn.failed"}),
                   ({"type": "item.completed", "item": {"type": "web_search"}}, reply, finished)]:
        with pytest.raises(WorkspaceError):
            answer(*events)
    assert not worker.in_cooldown("local", "chatgpt")
    with pytest.raises(WorkspaceError, match="usage limit"):
        answer(reply, {"type": "turn.failed"}, code=1, stderr=b"You hit your usage limit.")
    assert worker.in_cooldown("local", "chatgpt")


def test_save_links_only_the_exact_proposal_to_the_accepting_revision(tmp_path):
    app = workspace(tmp_path)
    deal = app.deal("example")
    params = dict(revision=0, base_sha256=deal["workspace"]["base_sha256"], derive_version=deal["derived"]["derive_version"])
    op = update("e3", note="The filing describes this bid.")
    job = dict(proposal=dict(operations=[op], reason="Check the bid."))
    with app.workspace.write() as db:
        db.execute(
            """INSERT INTO jobs(id, kind, slug, actor, created_at, state, params, result)
               VALUES ('job1', 'ask', 'example', 'local', '2026-10-15', 'completed', ?, ?)""",
            (json.dumps(params), json.dumps(job)))
    request = dict(params, proposal_id="job1", operations=[op], reason="Agreed.")
    with pytest.raises(WorkspaceError):
        app.workspace.edit("example", request, "alex")
    with pytest.raises(WorkspaceError):
        app.workspace.edit("example", dict(request, operations=[update("e3", note="Different.")]), "local")
    app.workspace.edit("example", request, "local")
    after = data.Cockpit(tmp_path)
    assert after.runs.ask_turns("example", "local")[0]["result"]["accepted_revision"] == 1
    assert not after.runs.ask_turns("example", "alex")


def test_signoff_checks_what_the_open_tab_actually_displayed(tmp_path):
    app = workspace(tmp_path)
    ws = app.workspace
    request = dict(status="reviewed", revision=0)
    with pytest.raises(WorkspaceError, match="Reload before sign-off"):
        app.trace.set_deal_review("example", request, "local")
    request["review_sha256"] = app.deal("example")["workspace"]["review_sha256"]
    # Same revision, ledger, schema and engine label, different extraction guide.
    guide = tmp_path / REPOSITORY_INSTRUCTION
    catalog = ws.catalog()
    version = catalog["deals"]["example"]["versions"][0]
    version["instruction_sha256"] = save(guide, guide.read_bytes() + b"\n")
    save(ws.catalog_path, render_json(catalog))
    with pytest.raises(WorkspaceError, match="Reload before sign-off"):
        app.trace.set_deal_review("example", request, "local")
    request["review_sha256"] = app.deal("example")["workspace"]["review_sha256"]
    assert app.trace.set_deal_review("example", request, "local")["deal_review"]["status"] == "reviewed"


def test_history_reports_compatibility_for_each_revisions_own_base(tmp_path):
    app = workspace(tmp_path)
    edit(app, update("e2", note="A revised note."))
    versions = app.workspace.catalog()
    item = versions["deals"]["example"]
    current = item["versions"][0]
    item["versions"].append(dict(current, id="old", schema_version="previous"))
    item["default_base"] = "old"
    save(app.workspace.catalog_path, render_json(versions))
    latest, original = app.workspace.history("example")["history"]
    assert latest["revision"] == 1 and latest["compatible"]
    assert original["revision"] == 0 and not original["compatible"]


def workbook_workspace(root):
    app = workspace(root)
    ws = app.workspace
    catalog = ws.catalog()
    item = catalog["deals"]["example"]
    fresh = item["versions"].pop()
    del item["default_base"]
    save(ws.catalog_path, render_json(catalog))
    path = "_dev/cockpit/state/versions/example/old/example.xlsx"
    digest = save(root / path, b"original workbook")
    with ws.write() as db:
        db.execute("""INSERT INTO versions
            (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,instruction_sha256,
             filing_sha256,started_by,started_at,finished_at,receipts,checker)
            VALUES ('example','old','Earlier run',?,?,'raw','A','A','high','v1.3','abc',?,
                    'local','2026-10-10','2026-10-10','','{}')""", (path, digest, fresh["filing_sha256"]))
        db.execute("INSERT INTO deal_bases VALUES ('example', 'old')")
        db.execute("""INSERT INTO revisions VALUES ('example',1,'old',?,'2026-10-11','local',
                   'Previous review','One change','[]','{"sheets":{},"row_review":{"e1":"reviewed"}}')""", (digest,))
    return app, fresh


def add_reading(db, fresh, ident, started):
    checker = dict(schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256())
    db.execute("""INSERT INTO versions
        (slug,id,label,path,sha256,kind,engine,model,effort,instruction_version,instruction_sha256,
         filing_sha256,started_by,started_at,finished_at,receipts,checker)
        VALUES ('example',?,?,?,?,'raw','A','A','high',?,?,?,'local',?,'2026-12-19T10:20','',?)""",
        (ident, ident, fresh["path"], fresh["sha256"], fresh["instruction_version"], fresh["instruction_sha256"],
         fresh["filing_sha256"], f"2026-12-19T{started}", json.dumps(checker)))


def test_workbook_rereads_require_selection_in_a_bulk_run(tmp_path, capsys):
    from cockpit import runs

    app, _ = workbook_workspace(tmp_path)
    flags = ["enqueue", "--repo-root", str(tmp_path), "--user", "local", "--dry-run"]
    assert runs.main([*flags, "--all-pending"]) == 0
    assert json.loads(capsys.readouterr().out)["enqueued"] == []
    assert runs.main([*flags, "--deals", "example"]) == 0
    assert json.loads(capsys.readouterr().out)["enqueued"] == ["example"]
    assert not app.runs.jobs("example")["jobs"]


def test_workbook_history_in_catalog_does_not_mask_first_ledger(tmp_path):
    app, fresh = workbook_workspace(tmp_path)
    ws = app.workspace
    catalog = ws.catalog()
    book, = ws.item("example")["workbooks"]
    catalog["deals"]["example"].update(versions=[book, fresh], default_base=book["id"])
    save(ws.catalog_path, render_json(catalog))
    with ws.write() as db:
        db.execute("DELETE FROM versions")
    assert app.deal("example")["workspace"]["base_version"] == fresh["id"]
    assert not app.list_deals("local")[0]["blocked"]
    assert [r["revision"] for r in ws.history("example")["history"]] == [0]
    assert edit(app, update("e2", note="First ledger edit."))["workspace"]["revision"] == 2


@pytest.mark.parametrize("catalogued", [False, True])
def test_workbook_keeps_first_completed_ledger_when_runs_finish_out_of_order(tmp_path, catalogued):
    app, fresh = workbook_workspace(tmp_path)
    ws = app.workspace
    if catalogued:
        book, = ws.item("example")["workbooks"]
        catalog = ws.catalog()
        catalog["deals"]["example"].update(versions=[book], default_base=book["id"])
        save(ws.catalog_path, render_json(catalog))
        with ws.write() as db:
            db.execute("DELETE FROM versions")
    for ident, started in (("fast", "10:05"), ("slow", "10:00")):
        with ws.write() as db:
            add_reading(db, fresh, ident, started)
            ws.pin_first_ledger(db, "example", ident)
        assert app.deal("example")["workspace"]["base_version"] == "fast"
        if ident == "fast":
            app.trace.set_deal_review("example", dict(status="in_review", revision=0), "reviewer")
    assert app.trace.deal_review("example")["status"] == "in_review"


def test_catalog_ledger_keeps_saved_edits_without_imported_runs_table(tmp_path):
    app = workspace(tmp_path)
    edit(app, update("e2", note="First edit."))
    with app.workspace.write() as db:
        db.execute("DROP TABLE versions")
    assert app.deal("example")["workspace"]["revision"] == 1
    assert app.list_deals("local")[0]["working_revision"] == 1
    assert [r["revision"] for r in app.workspace.history("example")["history"]] == [1, 0]


def test_archived_comments_survive_backup_before_the_first_ledger(tmp_path):
    from cockpit import backup

    app, _ = workbook_workspace(tmp_path)
    with app.workspace.write() as db:
        db.execute("""INSERT INTO threads VALUES ('t','example','row','Events','e1','old',
                   'Old event','local','2026-10-11',NULL,NULL)""")
        db.execute("""INSERT INTO comments VALUES ('m','t',NULL,'local','2026-10-11',
                   'Check the earlier date.',NULL,NULL,NULL)""")
    note, = app.trace.comments("example")["threads"]
    assert note["target_missing"] and note["comments"][0]["body"] == "Check the earlier date."
    assert backup.snapshot(app)["summary"]["example"]["comments"] == 1


def test_archived_edits_and_activity_link_to_the_correct_original(tmp_path):
    from cockpit import provenance, trace

    app, fresh = workbook_workspace(tmp_path)
    ws = app.workspace
    with ws.write() as db:
        trace._activity(db, "example", "local", "extraction", summary="Earlier run", version_id="old")
    activity, = app.trace.activity("local", account=True)["items"]
    assert activity["workbook"] and activity["version_id"] == "old"
    with pytest.raises(WorkspaceError, match="read-only"):
        app.runs.version_action("example", "local", dict(action="hide", version_id="old"))
    book, = app.deal("example")["workbooks"]
    assert book["revisions"] == [1]
    content, name, kind = provenance.download(app, "example", "archive:1", "json")
    assert name == "example-workbook-r1.json" and kind == provenance.JSON_MEDIA_TYPE
    audit = json.loads(content)
    assert audit["base_id"] == book["id"] and audit["reason"] == "Previous review"
    assert audit["snapshot"]["row_review"] == {"e1": "reviewed"}
    assert audit["changes"] == []
    with pytest.raises(WorkspaceError):
        provenance.download(app, "example", "archive:1", "xlsx")
    catalog = ws.catalog()
    catalog["deals"]["example"]["versions"].append(fresh)
    save(ws.catalog_path, render_json(catalog))
    edited = edit(app, update("e2", note="First edit."))
    assert edited["workspace"]["prior_revisions"] == [0]
    assert edited["workbooks"] == [book]
    assert provenance.download(app, "example", "archive:1", "json")[0] == content
    with pytest.raises(WorkspaceError):
        provenance.download(app, "example", "archive:2", "json")
    with pytest.raises(WorkspaceError):
        app.workspace.compare("example", "rev:1", "working")
    saved = edit(app, update("e2", note="Second edit."))
    assert saved["workspace"]["prior_revisions"] == [2, 0]
    assert ws.compare("example", "rev:2", "working")["changes"]


@pytest.mark.parametrize(("status", "revision"), [("reviewed", 0), ("in_review", 0), ("reviewed", 1)])
def test_workbook_review_does_not_follow_the_first_ledger(tmp_path, status, revision):
    app, fresh = workbook_workspace(tmp_path)
    ws = app.workspace
    with ws.write() as db:
        db.execute("""INSERT INTO deal_review (slug,status,revision,actor,at)
                   VALUES ('example',?,?,'old-reviewer','2026-10-12')""", (status, revision))
    catalog = ws.catalog()
    catalog["deals"]["example"]["versions"].append(fresh)
    save(ws.catalog_path, render_json(catalog))
    current = app.deal("example")
    for review in (current["deal_review"], app.trace.deal_review("example"), app.list_deals("local")[0]["deal_review"]):
        assert review["status"] == "unreviewed" and not review["edited_since"]
        assert not review["recorded_status"] and not review["actor"]
    with ws.read() as db:
        assert db.execute("SELECT actor FROM deal_review").fetchone()[0] == "old-reviewer"
    app.trace.set_deal_review("example", dict(status="in_review", revision=0), "new-reviewer")
    assert app.list_deals("local")[0]["deal_review"]["status"] == "in_review"
    app.trace.set_deal_review("example", dict(status="reviewed", revision=0,
                              review_sha256=current["workspace"]["review_sha256"]), "new-reviewer")
    assert app.trace.deal_review("example")["status"] == "reviewed"
    assert app.deal("example")["deal_review"]["actor"] == "new-reviewer"


def test_workbooks_stay_available_for_audit_and_out_of_working_ledgers(tmp_path):
    from cockpit import provenance

    app, fresh = workbook_workspace(tmp_path)
    ws = app.workspace
    old, = app.list_deals("local")
    assert old["pending"] and old["workbook_count"] == 1 and not old["blocked"]
    payload = app.deal("example")
    assert payload["pending"] and not payload["workspace"]["editable"] and not payload["versions"]
    book, = payload["workbooks"]
    assert book["id"] == "old" and "path" not in book
    assert provenance.download(app, "example", "old", "xlsx") == (
        b"original workbook", "example-old.xlsx", provenance.XLSX_MEDIA_TYPE)
    with pytest.raises(WorkspaceError):
        provenance.download(app, "example", "old", "json")
    with pytest.raises(WorkspaceError):
        ws.export("example", "rev:1")
    with ws.read() as db:
        before = tuple(db.execute("SELECT * FROM revisions").fetchone())

    # A fresh extraction starts at its own original. Earlier reviews never approve it.
    with ws.write() as db:
        add_reading(db, fresh, "new", "10:00")
    current = app.deal("example")
    assert current["workspace"]["base_version"] == "new" and current["workspace"]["revision"] == 0
    assert current["workspace"]["editable"] and not current["row_review"]
    assert current["deal_review"]["status"] == "unreviewed"
    assert current["workbooks"] == [book] and not app.list_deals("local")[0]["blocked"]
    with pytest.raises(WorkspaceError):
        ws.rebase_preview("example", "old")
    with pytest.raises(WorkspaceError):
        edit(app, {"type": "restore", "target_revision": 1})
    edited = edit(app, update("e2", note="An edit to the new ledger."))
    assert edited["workspace"]["revision"] == 2
    assert [r["revision"] for r in ws.history("example")["history"]] == [2, 0]
    assert app.list_deals("local")[0]["working_revision"] == 2
    with ws.read() as db:
        assert tuple(db.execute("SELECT * FROM revisions WHERE revision=1").fetchone()) == before
        original = db.execute("SELECT path FROM versions WHERE id='old'").fetchone()[0]
    (tmp_path / original).write_bytes(b"changed")
    with pytest.raises(WorkspaceError, match="hash"):
        provenance.download(app, "example", "old", "xlsx")


def test_instruction_plan_verifies_both_files_before_replacing_the_pair(tmp_path):
    from pathlib import Path
    from cockpit import export_repo

    app = workspace(tmp_path / "source")
    destination = tmp_path / "other"
    guide = destination / REPOSITORY_INSTRUCTION
    contract = destination / "_dev/tools/ledger/spec.py"
    current = (spec.REPO_ROOT / REPOSITORY_INSTRUCTION).read_bytes()
    save(guide, current)
    save(contract, Path(spec.__file__).read_bytes())
    versions = app.instructions
    draft = versions.request("local", {"action": "draft", "from": versions.list()["default_id"]})
    item = draft["item"]
    updated_text = draft["text"] + "\nUse the assigned filing.\n"
    saved = versions.request("local", dict(action="save", id=item["id"], base_sha256=item["sha256"], text=updated_text))
    with pytest.raises(export_repo.Refused, match="draft"):
        export_repo.instruction_plan(app, item["id"], destination)
    digest = saved["item"]["sha256"]
    versions.request("local", dict(action="publish", id=item["id"], base_sha256=digest, name="Revised", note="Clarify."))
    plan = export_repo.instruction_plan(app, "Revised", destination)
    assert len(plan) == 2 and digest.encode() in dict(plan)["_dev/tools/ledger/spec.py"]
    assert "dry run" in export_repo.run(app, plan, False, destination)[-1]
    assert guide.read_bytes() == current
    # Do not overwrite other work between planning and writing.
    previous = contract.read_bytes()
    contract.write_bytes(previous + b"\n")
    with pytest.raises(export_repo.Refused):
        export_repo.run(app, plan, True, destination)
    assert guide.read_bytes() == current
    contract.write_bytes(previous)
    export_repo.run(app, plan, True, destination)
    assert guide.read_bytes() == updated_text.encode()
    assert contract.read_bytes() == previous.replace(spec.REPOSITORY_GUIDE_SHA256.encode(), digest.encode(), 1)
    assert (app.repo_root / REPOSITORY_INSTRUCTION).read_bytes() == current
    guide.write_bytes(b"unsaved draft")
    with pytest.raises(export_repo.Refused):
        export_repo.instruction_plan(app, "Revised", destination)


def test_release_checks_service_versions_before_stopping_services():
    from pathlib import Path
    import subprocess
    import sys

    tools = Path(__file__).parent
    script = (tools / "cockpit/deploy/release.sh").read_text()
    start = script.index('/usr/bin/python3 - "$REQUIREMENTS"')
    assert start < script.index("systemctl --user stop")
    check = script[start:].split("\n", 1)[1].split("\nPY\n", 1)[0]
    pins = (tools / "requirements.txt").read_text()
    for requirements, ok in [(pins, True), (pins + "\npypdf==0.0.0", False)]:
        result = subprocess.run([sys.executable, "-B", "-c", check, requirements], capture_output=True, text=True)
        assert (result.returncode == 0) == ok, result.stderr
        if not ok:
            assert "pypdf" in result.stderr


def test_document_checks_cover_decisions_anchors_and_ignore_run_artifacts(tmp_path):
    import repo_check

    decisions = "_dev/alignment_sprint/DECISIONS.md"
    save(tmp_path / decisions, b"# Current decisions\n[Source](../../missing.md)\n")
    save(tmp_path / "AGENTS.md", f"[Rules]({decisions}#changed-heading)\n".encode())
    save(tmp_path / "_dev/runs/packet/draft.md", b"[Temporary](absent.md)")
    errors = []
    repo_check._check_hygiene(tmp_path, errors)
    assert len(errors) == 2
    assert any("changed-heading" in e for e in errors) and any("missing.md" in e for e in errors)
    assert not any("packet" in e for e in errors)


def test_blind_guide_rejects_named_examples_without_blocking_ordinary_words(tmp_path):
    import repo_check

    save(tmp_path / "raw_filing/MANIFEST.csv", b"deal\nprovidence-worcester\npetsmart\n")
    save(tmp_path / "ref/seed.csv", b"deal,target_name\nanswers,ANSWERS CORP\n")
    assert not repo_check.guide_examples(tmp_path, "Record answers to the questions.")
    assert repo_check.guide_examples(tmp_path, "Providence & Worcester, PETSMART and Answers Corp.") == [
        "answers corp", "petsmart", "providence worcester",
    ]


def test_read_only_version_is_distinct_from_a_calculation_error(tmp_path):
    app = workspace(tmp_path)
    catalog = app.workspace.catalog()
    catalog["deals"]["example"]["versions"][0]["schema_sha256"] = "a" * 64
    save(app.workspace.catalog_path, render_json(catalog))
    payload = app.deal("example")
    assert not payload["workspace"]["editable"]
    for view in (payload, *app.list_deals()):
        assert not view["compatible"] and not view["blocked"]
    with pytest.raises(WorkspaceError):
        app.trace.set_deal_review("example", dict(status="reviewed", revision=0), "local")
    assert payload["choices"]["event_type_labels"]["stage_admission"] == "Stage admission"
    assert spec.EVENT_TYPE_TO_EXCEL["stage_admission"] == "Other material event"
