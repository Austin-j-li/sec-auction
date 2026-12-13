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
