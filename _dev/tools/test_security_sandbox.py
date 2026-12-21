"""Offline runner and sandbox isolation contracts. No provider binary or live run required."""

import gzip
import json

import pytest

import effort_sweep as sweep
import models
from ledger import spec, store, validate
from sandbox import run_model


def save(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def first_pass(root):
    meta = dict(mode="extract", repair_depth=0, deal="demo", expected_output="demo.json",
                schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256(),
                instruction_version=spec.INSTRUCTION_VERSION, instruction_sha256=spec.REPOSITORY_GUIDE_SHA256)
    save(root / "metadata.json", meta)
    path = save(root / "extraction" / "demo.json", {"deal": {"slug": "demo"}})
    save(root / "validation.json", run_model.validate_json_output(root))
    save(root / "status.json", dict(state="completed", exit_code=0, json_valid=True, usage={"cost_usd": 1.25}))
    return path


@pytest.mark.parametrize("name", ["../file", "dir/file", r"dir\file", ".", "schema.json"])
def test_sandbox_input_and_packet_path_guards(name):
    with pytest.raises(SystemExit):
        run_model._validate_bare_filename(name, "input", reserved=run_model.RESERVED_WORK_NAMES)
    for folder in sweep.FORBIDDEN_PACKET_DIRS:
        with pytest.raises(SystemExit):
            sweep._check_packet_path(sweep.PROJECT / "_dev" / ".." / folder / "packet")


def test_event_audit_and_usage_limit_detection(tmp_path):
    log = tmp_path / "events.jsonl"
    log.write_text("\n".join(map(json.dumps, [
        {"type": "item.completed", "item": {"type": "command_execution", "command": "cat report", "output": "hit your usage limit"}},
        {"type": "item.completed", "item": {"type": "web_search"}},
        {"message": {"content": [{"type": "tool_use", "name": "Agent"}]}},
    ])), encoding="utf-8")
    assert run_model.codex_usage_limit(tmp_path) is None
    assert sweep.audit_events(log) == {"network_commands": [], "web_or_delegation": ["web_search", "Agent"]}


@pytest.mark.parametrize("completed,rc,expected", [(False, 1, ("failed", "usage_limit")), (False, 0, ("failed", "usage_limit")), (True, 0, ("completed", None))])
def test_outcome_classification_with_prior_valid_draft(tmp_path, completed, rc, expected):
    meta = dict(expected_output="demo.json", model=models.default_model("sol"), effort="high")
    save(tmp_path / "metadata.json", meta)
    save(tmp_path / "extraction" / "demo.json", {"deal": {"slug": "demo"}})
    val = run_model.validate_json_output(tmp_path)
    assert val["valid_json"]
    assert run_model.classify_outcome(tmp_path, meta, "sol", validation=val,
                                      summary=dict(turn_completed=completed, served_models=[]),
                                      exit_code=rc, timed_out=False, cancelled=False, usage_limited=True) == expected


def test_repair_source_integrity_and_blind_error_report(tmp_path):
    folder = tmp_path / "demo-B-r2"
    src = first_pass(folder)
    run_model.check_repair_source(src, "demo")
    with pytest.raises(SystemExit):
        run_model.check_repair_source(src, "other")
    filing = folder / "demo_2026-01-01_DEFM14A.htm"
    filing.write_text("<p>The parties discussed an offer.</p>", encoding="utf-8")
    report = validate.validate_file(src, filing_path=filing)
    public = report.to_mechanical_errors_dict()
    audit = report.to_dict()
    assert public["errors"] == audit["mechanical_errors"] and public["error_count"] > 0 and folder.name not in json.dumps(public)
    src.write_bytes(b"{}")
    with pytest.raises(SystemExit, match="changed"):
        run_model.check_repair_source(src, "demo")


def test_budget_guards_and_repair_retry_accounting(tmp_path):
    packet = tmp_path / "packet"
    runs = tmp_path / "live"
    cell = dict(provider="sol", model=models.default_model("sol"), id="a", deal="demo")
    assert sweep.actual_cell_cost_usd(tmp_path, cell, {"usage": {"cost_usd": 0.35}}) == 0.35
    assert sweep.actual_cell_cost_usd(tmp_path, cell, {}) is None and sweep.actual_cell_cost_usd(tmp_path, cell, {"usage": {"cost_usd": -1}}) is None
    with pytest.raises(SystemExit, match="unpriced"):
        sweep.validate_budget([cell], max_cost_usd=10, max_cells=1)
    with pytest.raises(SystemExit, match="exceeding"):
        sweep.validate_budget([cell], max_cost_usd=None, max_cells=2, already_recorded_cells=2)

    src = first_pass(runs / "a")
    st = dict(state="failed", failure_reason="usage_limit", usage={"cost_usd": 0.3})
    dest = packet / "runs" / "a"
    save(runs / "a-repair" / "status.json", st)
    save(dest / "status.json", st)
    save(dest / "pass1" / "status.json", sweep.read_json(runs / "a" / "status.json"))
    receipt = dict(cell=cell, state="failed", cost_usd=1.55, failure_reason="usage_limit", recorded_at=sweep.now_iso(),
                   repair=dict(attempted=True, repair_depth=1, pre_repair_sha256=run_model.sha256(src), repair_state="failed"))
    save(dest / "receipt.json", receipt)

    def acct():
        return (
            sweep._launch_count(packet, runs, [cell]),
            sweep.packet_incurred_spend_usd(packet, runs, {"a": cell}),
        )
    assert acct() == (2, 1.55)
    sweep.check_repair_retry(receipt, runs)
    assert sweep.retry_failed(packet, runs, {"a"})["sol"] > sweep.now_utc() and (dest / "receipt.json").exists()
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt | {"network_commands": ["blocked"]}, runs)
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt | {"repair": receipt["repair"] | {"pre_repair_sha256": "bad"}}, runs)
    sweep._archive_cell_attempt("a", packet, runs, repair_only=True)
    assert src.is_file() and not (runs / "a-repair").exists() and acct() == (2, 1.55)
    save(runs / "a-repair" / "status.json", dict(state="running", usage={"cost_usd": 0.4}))
    assert acct() == (3, 1.95)
    src.write_bytes(b"{}")
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt, runs)


def test_plan_parity_assignment_hash_guards_and_evidence_hashes(tmp_path):
    guide = tmp_path / "guide.md"
    guide.write_bytes(sweep.INSTRUCTION.read_bytes())
    eng = models.ENGINES[models.DEFAULT_ENGINE]
    arm = dict(id=eng["model"].removeprefix("claude-") + "-" + eng["default_effort"],
               provider=eng["provider"], model=eng["model"], instruction_path=str(guide), default_enabled=True)
    cfg = save(tmp_path / "arms.json", {"arms": [arm]})

    def make_plan(name, *opts):
        dst = tmp_path / name
        sweep.plan(sweep.parser().parse_args(["plan", "--deals", "penford", "--packet", str(dst), *opts]))
        return sweep.read_json(dst / "plan.json")

    direct = make_plan("cli", "--instruction", str(guide))
    configured = make_plan("cfg", "--arm-config", str(cfg))
    assert direct["cells"][0] == dict(configured["cells"][0], schema_path=direct["cells"][0]["schema_path"])
    guide.write_bytes(guide.read_bytes() + b"\n")
    with pytest.raises(SystemExit, match="changed"):
        sweep.validate_sweep_inputs(direct)

    # Mismatched schema/instruction hashes are rejected by replay_plan & planned_cells.
    bad_plan = dict(direct, schema_sha256="b" * 64)
    bad_plan["cells"] = [dict(direct["cells"][0], schema_sha256="b" * 64, instruction_sha256="a" * 64)]
    with pytest.raises(store.StoreError, match="new plan"):
        store.planned_cells(bad_plan, replay=True)

    # Evidence hash verification catches tampered prompt.
    ev = tmp_path / "ev"
    model = models.default_model("sol")
    save(ev / "status.json", {"provider": {"served_models": [model]}, "usage": {"cost_usd": 0.42}})
    (ev / "prompt.txt").write_bytes(b"test prompt")
    save(ev / "metadata.json", dict(provider="sol", model=model, effort="high", prompt_sha256=run_model.sha256(ev / "prompt.txt")))
    for name in ("command.json", "validation.json"):
        save(ev / name, {"recorded": True})
    with gzip.open(ev / "events.jsonl.gz", "wb") as log:
        log.write(b'{"type":"turn.completed"}')
    assert len(store.evidence_hashes(ev, repaired=False)) == 6
    (ev / "prompt.txt").write_bytes(b"tampered")
    with pytest.raises(store.StoreError, match="prompt"):
        store.evidence_hashes(ev, repaired=False)
