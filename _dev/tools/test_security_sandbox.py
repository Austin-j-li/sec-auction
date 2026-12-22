"""One blind run, its outcome, its repair and the batch around it. No model is called."""

import contextlib
import hashlib
import json
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest

import batch
import fetch_filing
import models
from cockpit import runs, worker
from ledger import spec
from sandbox import run_model
from test_cockpit import setup_cockpit
from test_ledger_engine import bid, ledger, nda, opening, sign

OPUS, CODEX = models.default_model("opus"), models.default_model("sol")
GUIDE = spec.REPO_ROOT / run_model.GUIDE_NAME
QUOTE = "The parties discussed an offer."


def good_ledger():
    doc = ledger(opening(), nda(), nda("b2"), bid(), bid("b2"), sign(t=6, r=1))
    doc["deal"]["slug"] = "example"
    return doc


@pytest.fixture
def filings(tmp_path):
    folder = tmp_path / "filings"
    folder.mkdir()
    name, body = "example_2020-12-01_DEFM14A.htm", f"<html><p>{QUOTE}</p></html>".encode()
    (folder / name).write_bytes(body)
    (folder / "MANIFEST.csv").write_text("file,deal,document,date_filed,sha256\n"
                                         f"{name},example,{name},2020-12-01,{hashlib.sha256(body).hexdigest()}\n")
    return folder


def prepare(folder, filings, **changes):
    filing = next(filings.glob("*.htm"))
    return run_model.prepare(folder, **{**dict(deal="example", filing=filing, guide=GUIDE, model=OPUS, effort="high"), **changes})


def write_log(folder, *events):
    folder.mkdir(exist_ok=True)
    (folder / "stderr.log").touch()
    (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
    return folder / "events.jsonl"


# ── Outcomes ─────────────────────────────────────────────────────────────────

DONE = dict(type="result", subtype="success", is_error=False, stop_reason="end_turn", session_id="s", modelUsage={OPUS: {}})


@pytest.mark.parametrize("change, run, expected", [
    ({}, {}, ("completed", None)),
    (dict(stop_reason="refusal"), {}, ("failed", "provider_refusal")),
    (dict(result="our safeguards flagged this"), {}, ("failed", "provider_refusal")),
    (dict(stop_reason="max_tokens"), {}, ("failed", "provider_error")),
    (dict(subtype="error_during_execution", is_error=True), {}, ("failed", "provider_error")),
    (dict(modelUsage={"claude-other": {}}), {}, ("failed", "model_mismatch")),
    (dict(modelUsage={OPUS: {}, "claude-other": {}}), {}, ("failed", "model_mismatch")),
    ({}, dict(exit_code=1), ("failed", "provider_exit")),
    ({}, dict(misused=True), ("failed", "isolation_violation")),
    ({}, dict(limited=True), ("completed", None)),  # it recovered from the limit
    ({}, dict(limited=True, exit_code=1), ("failed", "usage_limit")),
    ({}, dict(stopped="timed_out"), ("timed_out", "timeout")),
    ({}, dict(stopped="cancelled"), ("cancelled", "cancelled")),
    ({}, dict(problem="json_missing"), ("failed", "json_missing")),
])
def test_only_a_finished_run_by_the_assigned_model_counts(tmp_path, change, run, expected):
    summary = run_model.claude_summary(write_log(tmp_path, DONE | change))
    facts = dict(stopped=None, exit_code=0, misused=False, limited=False, problem=None) | run
    assert run_model.outcome(dict(provider="opus", model=OPUS), summary, **facts) == expected


def test_codex_outcomes_and_its_own_usage_limit(tmp_path):
    def result(*events, **run):
        log = write_log(tmp_path, *events)
        facts = dict(stopped=None, exit_code=0, misused=False, problem=None, limited=bool(run_model.codex_usage_limit(tmp_path)))
        return run_model.outcome(dict(provider="sol", model=CODEX), run_model.codex_summary(log), **facts | run)

    echo = {"type": "item.completed", "item": {"type": "command_execution", "command": "cat f", "output": "hit your usage limit"}}
    assert result(echo, {"type": "turn.completed"}) == ("completed", None)
    assert result({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}) == ("failed", "usage_limit")
    assert result({"type": "turn.failed", "error": {"message": "stream lost"}}) == ("failed", "provider_error")
    assert result({"type": "model.rerouted", "to_model": "gpt-other"}, {"type": "turn.completed"}) == ("failed", "model_mismatch")


def test_lookups_are_found_and_filing_text_is_not_mistaken_for_one(tmp_path):
    def found(command):
        block = {"type": "tool_use", "name": "Bash", "input": {"command": command}}
        return run_model.audit_events(write_log(tmp_path, {"message": {"content": [block]}}))["network_commands"]

    assert found("curl https://www.sec.gov") and found("python3 -c 'import urllib3'") and found("python3 -c 'import requests'")
    assert not found("grep 'http://www.sec.gov' raw_filing/a.htm") and not found("echo 'answered such requests. Party A'")
    log = write_log(tmp_path, {"type": "item.completed", "item": {"type": "web_search"}},
                    {"message": {"content": [{"type": "tool_use", "name": "Agent"}]}})
    assert run_model.audit_events(log)["web_or_delegation"] == ["web_search", "Agent"]


def test_an_interrupted_run_is_still_charged(tmp_path):
    messages = [{"type": "assistant", "message": {"id": i, "usage": {"output_tokens": n}}} for i, n in (("a", 50_000), ("b", 200_000))]
    assert run_model.usage(write_log(tmp_path, *messages), OPUS)["cost_usd"] == 5.0
    assert run_model.usage(write_log(tmp_path, DONE | {"total_cost_usd": 1.0}, *messages), OPUS)["cost_usd"] == 5.0
    assert run_model.usage(write_log(tmp_path, DONE | {"total_cost_usd": 6.0}, *messages), OPUS)["cost_usd"] == 6.0
    assert run_model.usage(write_log(tmp_path, {"type": "turn.completed", "usage": {"input_tokens": 7}}), CODEX) == {
        "tokens": {"input_tokens": 7}, "cost_usd": None}


# ── Blindness ────────────────────────────────────────────────────────────────


def visible(run_dir):
    return sorted(str(path.relative_to(run_dir / "input")) for path in (run_dir / "input").rglob("*") if path.is_file())


def test_a_run_holds_one_filing_and_a_repair_adds_only_its_first_pass_and_errors(tmp_path, filings):
    first, repair = tmp_path / "first", tmp_path / "repair"
    request = prepare(first, filings)
    blind = [run_model.GUIDE_NAME, "raw_filing/example_2020-12-01_DEFM14A.htm", "schema.json"]
    assert visible(first) == blind and request["instruction_sha256"] == spec.REPOSITORY_GUIDE_SHA256
    assert request["schema_sha256"] == spec.schema_sha256() and request["date_filed"] == "2020-12-01"
    assert run_model.blind_mounts(first) == [
        "--ro-bind", str(first / "input"), str(run_model.WORK),
        "--bind", str(first / "extraction"), str(run_model.WORK / "extraction"), "--chdir", str(run_model.WORK)]

    doc = good_ledger()
    doc["events"][3]["party_id"] = "nobody"
    run_model.write_json(first / "extraction/example.json", doc)
    assert run_model.check(first).error_count
    with pytest.raises(FileNotFoundError):
        run_model.prepare_repair(repair, first)  # the first pass has not finished
    run_model.write_json(first / "status.json", {"state": "completed"})
    assert run_model.prepare_repair(repair, first)["repaired_from_sha256"] == run_model.sha256(first / "extraction/example.json")
    assert visible(repair) == sorted([*blind, "first_pass.json", "mechanical_errors.json"])
    assert str(tmp_path) not in (repair / "input/mechanical_errors.json").read_text()  # host paths can name the arm
    run_model.write_json(repair / "status.json", {"state": "completed"})
    with pytest.raises(ValueError, match="only a finished first pass"):
        run_model.prepare_repair(tmp_path / "second", repair)


def test_a_wrong_filing_or_guide_is_refused(tmp_path, filings):
    with pytest.raises(ValueError, match="assigned deal"):
        prepare(tmp_path / "a", filings, deal="other")
    old = tmp_path / "old.md"
    old.write_text("**Instruction v1.0**")
    with pytest.raises(ValueError, match="must declare"):
        prepare(tmp_path / "b", filings, guide=old)
    filing = next(filings.glob("*.htm"))
    filing.write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash"):
        prepare(tmp_path / "c", filings)


def test_the_proxy_reaches_only_the_provider(tmp_path):
    with contextlib.closing(run_model.AllowlistProxy(tmp_path / "s", ("api.anthropic.com",), tmp_path / "log")):
        for request in ("CONNECT www.sec.gov:443 HTTP/1.1", "CONNECT api.anthropic.com:80 HTTP/1.1",
                        "CONNECT api.anthropic.com.evil.org:443 HTTP/1.1", "GET http://127.0.0.1:8778/ HTTP/1.1"):
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(tmp_path / "s"))
                client.sendall(request.encode() + b"\r\n\r\n")
                assert client.recv(100).startswith(b"HTTP/1.1 403")
    assert not any(json.loads(line)["allowed"] for line in (tmp_path / "log").read_text().splitlines())


def bwrap_works():
    probe = ["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/lib", "/lib", "/usr/bin/true"]
    return bool(shutil.which("bwrap")) and subprocess.run(probe, capture_output=True).returncode == 0


FAKE_CLAUDE = """#!/usr/bin/python3
import json, os, pathlib, sys, time
mode = pathlib.Path("/opt/claude").read_text().rsplit("# ", 1)[1].strip()
seen = sorted(str(p) for root in ("/home", "/mnt", "/root", "/srv") for p in pathlib.Path(root).rglob("*") if p.is_file())
token = os.read(int(os.environ["CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"]), 100).decode()
leaked = token in str(os.environ) + str(sys.argv)
try:
    open("schema.json", "w"); writable = True
except OSError:
    writable = False
print(json.dumps({"type": "probe", "seen": seen, "token": token, "leaked": leaked, "writable": writable}), flush=True)
if mode == "hang":
    time.sleep(60)
if mode == "write" or "--resume" in sys.argv:
    pathlib.Path("extraction/example.json").write_text("{}")
print(json.dumps(%r))
# """ % DONE


@pytest.fixture
def sandboxed(tmp_path, filings, monkeypatch):
    """Runs the real runner and the real sandbox around a stand-in for Claude Code."""
    if not bwrap_works():
        pytest.skip("needs bubblewrap")
    (tmp_path / "token").write_text("secret-token\n")
    (tmp_path / "token").chmod(0o600)
    monkeypatch.setenv("SEC_CLAUDE_OAUTH_TOKEN_FILE", str(tmp_path / "token"))
    monkeypatch.setenv("SEC_CLAUDE_BIN", str(tmp_path / "claude"))

    def start(mode, **changes):
        (tmp_path / "claude").write_text(FAKE_CLAUDE + mode)
        (tmp_path / "claude").chmod(0o755)
        run_dir = tmp_path / "run"
        prepare(run_dir, filings)
        if changes:
            run_model.write_json(run_dir / "metadata.json", run_model.read_json(run_dir / "metadata.json") | changes)
        return run_dir, subprocess.Popen([sys.executable, run_model.__file__, str(run_dir)], stderr=subprocess.PIPE)
    return start


def finish(run_dir, process):
    process.communicate(timeout=60)
    status = run_model.read_json(run_dir / "status.json")
    assert (process.returncode == 0) == (status["state"] == "completed")
    return status


def test_the_model_sees_its_inputs_and_nothing_else(sandboxed):
    run_dir, process = sandboxed("write")
    assert finish(run_dir, process)["state"] == "completed"
    probe = next(run_model.events(run_dir / "events.jsonl"))
    work = str(run_model.WORK)
    assert probe["seen"] == [f"{work}/{name}" for name in visible(run_dir)]
    assert probe["token"] == "secret-token" and not probe["leaked"] and not probe["writable"]
    assert not any(b"secret-token" in path.read_bytes() for path in run_dir.rglob("*") if path.is_file() and path.name != "events.jsonl")
    again = subprocess.run([sys.executable, run_model.__file__, str(run_dir)], capture_output=True, text=True)
    assert again.returncode and "FileExistsError" in again.stderr  # one folder is one paid run


def test_an_unfinished_run_is_continued_until_the_ledger_is_saved(sandboxed):
    run_dir, process = sandboxed("stop early")
    status = finish(run_dir, process)
    assert (status["state"], status["continuations"]) == ("completed", 1)


@pytest.mark.parametrize("how", ["timed_out", "cancelled"])
def test_a_stopped_run_is_recorded_and_leaves_no_process(sandboxed, how):
    run_dir, process = sandboxed("hang", **({"timeout_seconds": 2} if how == "timed_out" else {}))
    if how == "cancelled":
        while not (run_dir / "events.jsonl").is_file() or not (run_dir / "events.jsonl").stat().st_size:
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)
    assert finish(run_dir, process)["state"] == how
    assert subprocess.run(["pgrep", "-f", str(run_dir)], capture_output=True).returncode == 1


# ── A batch ──────────────────────────────────────────────────────────────────

FAKE_RUNNER = """
import json, pathlib, sys
run = pathlib.Path(sys.argv[1]); plan = pathlib.Path(__file__).with_suffix(".json")
mode = json.loads((run / "metadata.json").read_text())["mode"]
steps = json.loads(plan.read_text()); step = steps.pop(0); plan.write_text(json.dumps(steps))
assert step["mode"] == mode, (step, mode)
if "doc" in step:
    (run / "extraction/example.json").write_text(json.dumps(step["doc"]))
(run / "events.jsonl").write_text(json.dumps({"type": "result", "total_cost_usd": 2.0}) + "\\n")
(run / "status.json").write_text(json.dumps({"state": step["state"], "failure_reason": step.get("reason")}))
"""


@pytest.fixture
def run_batch(tmp_path, filings, monkeypatch, capsys):
    runner = tmp_path / "runner.py"
    runner.write_text(FAKE_RUNNER)
    monkeypatch.setattr(run_model, "__file__", str(runner))
    monkeypatch.setattr(run_model, "preflight", lambda provider: None)
    monkeypatch.setattr(signal, "signal", lambda *_: None)

    def go(*steps, cap="100", options=()):
        runner.with_suffix(".json").write_text(json.dumps(steps))
        code = batch.main(["--out", str(tmp_path / "out"), "--deals", "example", "--filings", str(filings), "--concurrency", "1",
                           "--approve-paid", "--max-cost-usd", cap, *options])
        assert json.loads(runner.with_suffix(".json").read_text()) == [], "a planned pass did not start"
        return code, capsys.readouterr().out
    return go


def passes(tmp_path):
    return sorted(path.parent.name for path in (tmp_path / "out").glob("example-r1/*/status.json"))


def test_a_batch_repairs_once_and_continues_where_it_stopped(tmp_path, run_batch):
    bad = good_ledger()
    bad["events"][3]["party_id"] = "nobody"
    final = tmp_path / "out/ledgers/r1/example.json"
    code, out = run_batch(dict(mode="extract", state="failed", reason="usage_limit"))
    assert code == 1 and "usage limit was reached" in out and passes(tmp_path) == ["extract-1"]
    code, out = run_batch(dict(mode="extract", state="completed", doc=bad), dict(mode="repair", state="failed", reason="provider_exit"))
    assert code == 1 and not final.exists() and passes(tmp_path) == ["extract-1", "extract-2", "repair-1"]
    code, out = run_batch(dict(mode="repair", state="completed", doc=good_ledger()))  # the first pass is not paid for again
    assert code == 0 and json.loads(final.read_text()) == good_ledger() and "USD 8.00 spent" in out
    assert run_batch()[0] == 0  # nothing is left to run


def test_a_repair_that_leaves_errors_is_final_and_never_delivered(tmp_path, run_batch):
    bad = good_ledger()
    bad["events"][3]["party_id"] = "nobody"
    code, out = run_batch(dict(mode="extract", state="completed", doc=bad), dict(mode="repair", state="completed", doc=bad))
    assert code == 1 and "errors remain" in out and not (tmp_path / "out/ledgers").exists()
    assert run_batch()[0] == 1


def test_the_cap_counts_failures_and_stops_before_it_is_passed(tmp_path, run_batch):
    reserve = batch.HIGH_EFFORT_USD * batch.DEAREST
    assert "exceed the cap" in run_batch(cap=str(reserve - 0.01))[1] and "exceed the cap" in run_batch(cap="nan")[1]
    assert not passes(tmp_path)
    run_batch(dict(mode="extract", state="failed", reason="provider_exit"), cap=str(reserve))
    assert "exceed the cap" in run_batch(cap=str(reserve + 1.99))[1]
    assert passes(tmp_path) == ["extract-1"]


def test_paid_runs_need_approval_and_a_cap_and_cannot_mix_guides(tmp_path, filings, run_batch):
    base = ["--out", str(tmp_path / "out"), "--deals", "example", "--filings", str(filings)]
    for options in ([], ["--approve-paid"], ["--approve-paid", "--engine", "astra63", "--max-cost-usd", "5"]):
        with pytest.raises(SystemExit):
            batch.main([*base, *options])
    assert batch.main([*base, "--dry-run"]) == 0 and not (tmp_path / "out").exists()
    run_batch(dict(mode="extract", state="completed", doc=good_ledger()))
    other = tmp_path / "guide.md"
    other.write_bytes(GUIDE.read_bytes() + b"\nOne more sentence.\n")
    with pytest.raises(SystemExit, match="another instruction"):
        run_batch(options=["--guide", str(other)])


def test_the_cockpit_runs_repairs_and_imports_through_the_same_code(tmp_path, monkeypatch):
    app = setup_cockpit(tmp_path)
    monkeypatch.setenv("COCKPIT_TOKEN_ROOT", str(tmp_path / "accounts"))
    runs.save_private(runs.token_path("local"), b"token")
    with app.workspace.write() as db:
        runs.connected(db, "local", "claude")
    runner = tmp_path / "runner.py"
    runner.write_text(FAKE_RUNNER)
    monkeypatch.setattr(run_model, "__file__", str(runner))
    bad = good_ledger()
    bad["events"][3]["party_id"] = "nobody"
    runner.with_suffix(".json").write_text(json.dumps([
        dict(mode="extract", state="completed", doc=bad), dict(mode="repair", state="completed", doc=good_ledger())]))

    guide = app.instructions.resolve(None)
    app.runs.job_action("example", "local", dict(action="extract", instruction_id=guide["id"], instruction_sha256=guide["sha256"],
                                                 schema_sha256=spec.schema_sha256()))
    service = worker.Worker(tmp_path)
    for _ in range(200):
        service.tick()
        job, = service.jobs("kind='extract'")
        if job["state"] in runs.TERMINAL:
            break
        time.sleep(0.05)
    assert (job["state"], job["error"]) == ("completed", None)
    result = json.loads(job["result"])
    assert result["checker"]["repaired"] and result["checker"]["pass1_errors"] == 2 and result["checker"]["errors"] == 0
    saved = tmp_path / "_dev/cockpit/state/versions/example" / job["version_id"]
    assert json.loads((saved / "example.json").read_text()) == good_ledger()
    assert json.loads((saved / "pass1/example.json").read_text()) == bad
    version = runs.imported_versions(app.workspace, "example")[-1]
    assert run_model.evidence_hashes(saved, repaired=True) == version["checker"]["evidence_sha256"]


# ── Filings and prices ───────────────────────────────────────────────────────


def test_a_tender_offer_yields_its_offer_to_purchase():
    def block(kind, name, text):
        return f"<DOCUMENT>\n<TYPE>{kind}\n<FILENAME>{name}\n<TEXT>{text}</TEXT>\n</DOCUMENT>\n".encode()

    story = "<p>BACKGROUND OF</p><p>THE&nbsp;OFFER</p>"
    offer = block("EX-99.(A)(1)(A)", "offer.htm", story * 9)
    data = (b"<SEC-HEADER>\nCONFORMED SUBMISSION TYPE:\tSC TO-T\nFILED AS OF DATE:\t20210303\nSUBJECT COMPANY:\t\n"
            b"\tCOMPANY CONFORMED NAME:\tEXAMPLE INC\n" + block("SC TO-T", "cover.htm", story) + offer
            + block("EX-99.(A)(1)(B)", "letter.htm", "See " + story) + block("EX-99.(D)(1)", "merger.htm", story * 99))
    found = fetch_filing.parse_submission(data)
    assert (found["form_type"], found["date_filed"], found["subject_company"]) == ("SC TO-T", "2021-03-03", "EXAMPLE INC")
    assert fetch_filing.default_document(found["documents"], "SC TO-T") == "offer.htm"
    assert fetch_filing.document_bytes(data, "offer.htm") == offer
    assert fetch_filing.submission_link("https://www.sec.gov/Archives/edgar/data/1/000119312521066447/offer.htm") == (
        "https://www.sec.gov/Archives/edgar/data/1/0001193125-21-066447.txt", "offer.htm")
