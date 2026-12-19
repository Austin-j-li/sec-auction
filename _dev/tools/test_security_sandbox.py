"""Offline runner contracts. No provider binary, account or live run required."""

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


@pytest.mark.parametrize("name", ["../file", "dir/file", r"dir\file", ".", "schema.json"])
def test_sandbox_input_is_one_non_reserved_file(name):
    with pytest.raises(SystemExit):
        run_model._validate_bare_filename(name, "input", reserved=run_model.RESERVED_WORK_NAMES)


def test_ignored_output_cannot_write_to_research_sources():
    for folder in sweep.FORBIDDEN_PACKET_DIRS:
        with pytest.raises(SystemExit):
            sweep._check_packet_path(sweep.PROJECT / "_dev" / ".." / folder / "packet")


def test_event_audit_distinguishes_tools_from_quoted_filing_text(tmp_path):
    log = tmp_path / "events.jsonl"
    log.write_text("\n".join(map(json.dumps, [
        {"type": "item.completed", "item": {"type": "command_execution", "command": "cat report",
                                             "output": "hit your usage limit"}},
        {"type": "item.completed", "item": {"type": "web_search"}},
        {"message": {"content": [{"type": "tool_use", "name": "Agent"}]}},
    ])), encoding="utf-8")
    assert run_model.codex_usage_limit(tmp_path) is None
    assert sweep.audit_events(log) == {"network_commands": [], "web_or_delegation": ["web_search", "Agent"]}


@pytest.mark.parametrize("completed,rc,expected", [
    (False, 1, ("failed", "usage_limit")),
    (False, 0, ("failed", "usage_limit")),
    (True, 0, ("completed", None)),
])
def test_provider_outcome_with_earlier_valid_draft(tmp_path, completed, rc, expected):
    meta = dict(expected_output="demo.json", model=models.default_model("sol"), effort="high")
    save(tmp_path / "metadata.json", meta)
    save(tmp_path / "extraction" / "demo.json", {"deal": {"slug": "demo"}})
    validation = run_model.validate_json_output(tmp_path)
    assert validation["valid_json"]
    outcome = run_model.classify_outcome(
        tmp_path, meta, "sol", validation=validation, summary=dict(turn_completed=completed, served_models=[]),
        exit_code=rc, timed_out=False, cancelled=False, usage_limited=True,
    )
    assert outcome == expected


def first_pass(root):
    meta = dict(mode="extract", repair_depth=0, deal="demo", expected_output="demo.json",
                schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.schema_sha256(),
                instruction_version=spec.INSTRUCTION_VERSION, instruction_sha256=spec.REPOSITORY_GUIDE_SHA256)
    save(root / "metadata.json", meta)
    path = save(root / "extraction" / "demo.json", {"deal": {"slug": "demo"}})
    save(root / "validation.json", run_model.validate_json_output(root))
    save(root / "status.json", dict(state="completed", exit_code=0, json_valid=True, usage={"cost_usd": 1.25}))
    return path


def test_first_pass_evidence_must_survive_repair(tmp_path):
    source = first_pass(tmp_path)
    run_model.check_repair_source(source, "demo")
    with pytest.raises(SystemExit):
        run_model.check_repair_source(source, "another")
    source.write_bytes(b"{}")
    with pytest.raises(SystemExit, match="changed"):
        run_model.check_repair_source(source, "demo")


def test_repair_report_keeps_the_assignment_blind(tmp_path):
    folder = tmp_path / "demo-B-r2"
    source = first_pass(folder)
    filing = folder / "demo_2026-01-01_DEFM14A.htm"
    filing.write_text("<p>The parties discussed an offer.</p>", encoding="utf-8")
    report = validate.validate_file(source, filing_path=filing)
    public = report.to_mechanical_errors_dict()
    audit = report.to_dict()
    assert public["errors"] == audit["mechanical_errors"] and public["error_count"] > 0
    assert folder.name not in json.dumps(public)
    assert audit["input_path"] == str(source) and audit["filing_path"] == str(filing)


def test_known_spend_does_not_require_a_price_estimate(tmp_path):
    cell = dict(provider="sol", id="a", model=models.default_model("sol"))
    assert sweep.repriced_cost(models.ENGINES["fable52"]["model"], {
        "input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000,
    }, 1_000_000, 1_000_000) == 74.20
    assert sweep.actual_cell_cost_usd(tmp_path, cell, {"usage": {"cost_usd": 0.35}}) == 0.35
    assert sweep.actual_cell_cost_usd(tmp_path, cell, {}) is None
    assert sweep.actual_cell_cost_usd(tmp_path, cell, {"usage": {"cost_usd": -1}}) is None
    with pytest.raises(SystemExit, match="unpriced"):
        sweep.validate_budget([cell], max_cost_usd=10, max_cells=1)
    with pytest.raises(SystemExit, match="exceeding"):
        sweep.validate_budget([cell], max_cost_usd=None, max_cells=2, already_recorded_cells=2)


def test_failed_repair_reuses_only_an_intact_first_pass_and_counts_each_launch_once(tmp_path):
    packet, runs = tmp_path / "packet", tmp_path / "live"
    cell = dict(provider="sol", model=models.default_model("sol"), id="a", deal="demo")
    source = first_pass(runs / "a")
    status = dict(state="failed", failure_reason="usage_limit", usage={"cost_usd": 0.3})
    save(runs / "a-repair" / "status.json", status)
    dest = packet / "runs" / "a"
    save(dest / "status.json", status)
    save(dest / "pass1" / "status.json", sweep.read_json(runs / "a" / "status.json"))
    receipt = dict(cell=cell, state="failed", cost_usd=1.55, failure_reason="usage_limit",
                   recorded_at=sweep.now_iso(), repair=dict(attempted=True, repair_depth=1,
                   pre_repair_sha256=run_model.sha256(source), repair_state="failed"))
    save(dest / "receipt.json", receipt)

    def accounting():
        return sweep._launch_count(packet, runs, [cell]), sweep.packet_incurred_spend_usd(packet, runs, {"a": cell})

    assert accounting() == (2, 1.55)
    sweep.check_repair_retry(receipt, runs)
    assert sweep.retry_failed(packet, runs, {"a"})["sol"] > sweep.now_utc()
    assert (dest / "receipt.json").exists()  # keep the failure through cooldown and budget checks
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt | {"network_commands": ["blocked"]}, runs)
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt | {"repair": receipt["repair"] | {"pre_repair_sha256": "bad"}}, runs)

    save(runs / "a-repair" / "status.json", {"state": "completed"})
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt, runs)
    save(runs / "a-repair" / "status.json", status)
    sweep._archive_cell_attempt("a", packet, runs, repair_only=True)
    assert source.is_file() and not (runs / "a-repair").exists()
    assert accounting() == (2, 1.55)
    save(runs / "a-repair" / "status.json", dict(state="running", usage={"cost_usd": 0.4}))
    assert accounting() == (3, 1.95)
    save(dest / "receipt.json", receipt | {"cost_usd": 1.65})
    assert accounting() == (3, 1.95)
    source.write_bytes(b"{}")
    with pytest.raises(SystemExit):
        sweep.check_repair_retry(receipt, runs)


def test_cli_and_config_plan_the_same_job_and_detect_changed_guide(tmp_path):
    guide = tmp_path / "guide.md"
    guide.write_bytes(sweep.INSTRUCTION.read_bytes())
    engine = models.ENGINES[models.DEFAULT_ENGINE]
    arm = dict(id=engine["model"].removeprefix("claude-") + "-" + engine["default_effort"],
               provider=engine["provider"], model=engine["model"], instruction_path=str(guide), default_enabled=True)
    config = save(tmp_path / "arms.json", {"arms": [arm]})

    def plan(name, *options):
        dest = tmp_path / name
        sweep.plan(sweep.parser().parse_args(["plan", "--deals", "penford", "--packet", str(dest), *options]))
        return sweep.read_json(dest / "plan.json")

    direct = plan("cli", "--instruction", str(guide))
    configured = plan("config", "--arm-config", str(config))
    a, b = direct["cells"][0], configured["cells"][0]
    assert a == dict(b, schema_path=a["schema_path"])
    guide.write_bytes(guide.read_bytes() + b"\n")
    for batch in (direct, configured):
        with pytest.raises(SystemExit, match="changed"):
            sweep.validate_sweep_inputs(batch)


def test_archived_assignment_cannot_be_launched_or_substitute_an_unverified_schema(tmp_path):
    arm = dict(arm_id="one", model=models.default_model("sol"), provider="sol")
    guide = dict(name=run_model.INSTRUCTION_NAME, sha256=spec.ARCHIVED_GUIDE_SHA256, path="guide.md")
    contract = dict(schema_version=spec.SCHEMA_VERSION, schema_sha256=spec.ARCHIVED_SCHEMA_SHA256,
                    instruction_version=spec.INSTRUCTION_VERSION, schema_path="schema.json")
    cell = dict(id="test-1", deal="demo", replicate=1, output_format="json", needs_schema_file=True,
                filing="demo.htm", filing_sha256="a" * 64, date_filed="2020-01-01",
                **arm, **contract, **{"instruction_" + key: value for key, value in guide.items()})
    plan = dict(plan_version=store.PLAN_VERSION, deals=["demo"], arms=[arm], replicates=1,
                cells=[cell], instructions={"one": guide}, **contract)
    assert store.planned_cells(plan, replay=True) == {"test-1": cell}
    with pytest.raises(SystemExit, match="new plan"):
        sweep.validate_sweep_inputs(plan)
    save(tmp_path / "schema.json", spec.build_json_schema())
    with pytest.raises(store.StoreError, match="original schema"):
        store.replay_plan(save(tmp_path / "plan.json", plan))
    cell["instruction_sha256"] = guide["sha256"] = "a" * 64
    with pytest.raises(store.StoreError, match="assignment"):
        store.planned_cells(plan, replay=True)


def test_provider_recording_preserves_an_unpriced_report_and_rejects_tampered_evidence(tmp_path):
    # No provider executable is invoked. Check a real archived log with its assigned model.
    import gzip

    model = models.default_model("sol")
    save(tmp_path / "status.json", {"provider": {"served_models": [model]}, "usage": {"cost_usd": 0.42}})
    (tmp_path / "prompt.txt").write_bytes(b"test prompt")
    save(tmp_path / "metadata.json", dict(provider="sol", model=model, effort="high",
                                         prompt_sha256=run_model.sha256(tmp_path / "prompt.txt")))
    for name in ["command.json", "validation.json"]:
        save(tmp_path / name, {"recorded": True})
    with gzip.open(tmp_path / "events.jsonl.gz", "wb") as log:
        log.write(b'{"type":"turn.completed"}')
    assert len(store.evidence_hashes(tmp_path, repaired=False)) == 6
    assert sweep.actual_cell_cost_usd(tmp_path, {"provider": "sol", "model": model}) == 0.42
    (tmp_path / "prompt.txt").write_bytes(b"different")
    with pytest.raises(store.StoreError, match="prompt"):
        store.evidence_hashes(tmp_path, repaired=False)
