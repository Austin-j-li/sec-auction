"""Blind readings and the batch around them. No model is called."""

import contextlib
import hashlib
import json
import re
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
from auction import format as fmt
from sandbox import run_model
from test_auction import TEXT as QUOTE, ledger, nda, offer, out, sign

OPUS, CODEX = (reader["model"] for reader in models.READERS.values())
GUIDE = fmt.GUIDE


def good_ledger(*more, price=9, how="cut"):
    doc = ledger(nda(["b1", "b2"]), offer("b2", price), *more, offer("b1", 12, 4, formal="contract_talks"), sign(), out("b2", how))
    doc["deal"]["slug"] = "example"
    return doc


NOT_FORMED = good_ledger() | {"events": []}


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
    filing, row = fetch_filing.filings([filings])["example"]
    return run_model.prepare(folder, **{**dict(filing=filing, row=row, guide=GUIDE, provider="claude", model=OPUS), **changes})


def write_log(folder, *events):
    folder.mkdir(exist_ok=True)
    (folder / "stderr.log").touch()
    (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
    return folder / "events.jsonl"


# ── Outcomes ─────────────────────────────────────────────────────────────────

DONE = dict(type="result", subtype="success", is_error=False, stop_reason="end_turn", modelUsage={OPUS: {}})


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
    ({}, dict(saved=False), ("failed", "json_missing")),
])
def test_only_a_finished_run_by_the_assigned_model_counts(tmp_path, change, run, expected):
    summary = run_model.claude_summary(write_log(tmp_path, DONE | change))
    facts = dict(stopped=None, exit_code=0, misused=False, limited=False, saved=True) | run
    assert run_model.outcome(dict(provider="claude", model=OPUS), summary, **facts) == expected


def test_codex_outcomes_and_its_own_usage_limit(tmp_path):
    def result(*events, **run):
        log = write_log(tmp_path, *events)
        facts = dict(stopped=None, exit_code=0, misused=False, saved=True, limited=bool(run_model.codex_usage_limit(tmp_path)))
        return run_model.outcome(dict(provider="codex", model=CODEX), run_model.codex_summary(log), **facts | run)

    echo = {"type": "item.completed", "item": {"type": "command_execution", "command": "cat f", "output": "hit your usage limit"}}
    assert result(echo, {"type": "turn.completed"}) == ("completed", None)
    assert result({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}) == ("failed", "usage_limit")
    assert result({"type": "turn.failed", "error": {"message": "stream lost"}}) == ("failed", "provider_error")
    assert result({"type": "model.rerouted", "to_model": "gpt-other"}, {"type": "turn.completed"}) == ("failed", "model_mismatch")


def test_web_and_delegation_tools_are_found(tmp_path):
    def uses(name):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name}]}}

    log = write_log(tmp_path, {"type": "error", "message": "Reconnecting... 1/5"}, {"type": "item.completed", "item": {"type": "web_search"}}, uses("Agent"), uses("Bash"))
    assert run_model.misuse(log) == ["web_search", "Agent"]


def test_a_stopped_claude_run_counts_as_an_expected_one(tmp_path):
    def cost(reader, *events):
        (tmp_path / reader).mkdir(exist_ok=True)
        return batch.cost(write_log(tmp_path / reader / "1", *events).parent)

    started = {"type": "system", "subtype": "init"}
    assert (cost("opus56", started), cost("astra63", started), cost("opus56")) == (batch.EXPECTED_USD, 0, 0)
    assert (cost("opus56", started, DONE | {"total_cost_usd": 1.2}), cost("opus56", started, DONE | {"total_cost_usd": 0})) == (1.2, 0)


# ── Blindness ────────────────────────────────────────────────────────────────


def visible(run_dir):
    return sorted(str(path.relative_to(run_dir / "input")) for path in (run_dir / "input").rglob("*") if path.is_file())


def test_a_run_holds_the_guide_the_schema_and_one_filing(tmp_path, filings):
    request = prepare(tmp_path / "run", filings)
    assert visible(tmp_path / "run") == [run_model.GUIDE_NAME, "raw_filing/example_2020-12-01_DEFM14A.htm", "schema.json"]
    assert request["schema_sha256"] == fmt.schema_sha256() and request["date_filed"] == "2020-12-01"
    names = re.compile(r"claude|anthropic|opus|openai|codex|gpt|astra", re.I)  # a reader is not told of another
    assert not [path for path in (tmp_path / "run").rglob("*") if path.is_file() and path.name != "metadata.json" and names.search(path.read_text())]
    assert sorted(path.name for path in (tmp_path / "run/checker/auction").iterdir()) == sorted(run_model.CHECKER)
    assert run_model.blind_mounts(tmp_path / "run") == [
        "--ro-bind", str(tmp_path / "run/checker"), "/opt/checker", "--ro-bind", str(tmp_path / "run/input"), str(run_model.WORK),
        "--bind", str(tmp_path / "run/extraction"), str(run_model.WORK / "extraction"), "--chdir", str(run_model.WORK)]


def test_a_wrong_filing_is_refused(tmp_path, filings):
    filing = next(filings.glob("*.htm"))
    filing.write_bytes(b"changed")
    with pytest.raises(ValueError, match="differ from the manifest"):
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
import json, os, pathlib, subprocess, sys, time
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
if mode == "broken":
    pathlib.Path("extraction/example.json").write_text("{")
if mode == "write":
    pathlib.Path("extraction/example.json").write_text(json.dumps(%r))
    command = sys.argv[-1].split("check the ledger with `")[1].split("`")[0]
    print(json.dumps({"type": "checked", "said": subprocess.run(command, shell=True, capture_output=True, text=True).stdout}), flush=True)
print(json.dumps(%r | {"modelUsage": {sys.argv[sys.argv.index("--model") + 1]: {}}}))
# """ % (good_ledger(), DONE)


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
    probe, checked = list(run_model.events(run_dir / "events.jsonl"))[:2]
    assert checked["said"] == "0 errors\n"  # the reader can check its own ledger
    work = str(run_model.WORK)
    assert probe["seen"] == [f"{work}/{name}" for name in visible(run_dir)]
    assert probe["token"] == "secret-token" and not probe["leaked"] and not probe["writable"]
    assert not any(b"secret-token" in path.read_bytes() for path in run_dir.rglob("*") if path.is_file() and path.name != "events.jsonl")
    again = subprocess.run([sys.executable, run_model.__file__, str(run_dir)], capture_output=True, text=True)
    assert again.returncode and "FileExistsError" in again.stderr  # one folder is one paid run


def test_a_run_without_a_ledger_fails(sandboxed):
    assert finish(*sandboxed("stop early"))["failure_reason"] == "json_missing"


def test_a_broken_ledger_is_no_reading(sandboxed):
    run_dir, process = sandboxed("broken")
    assert finish(run_dir, process)["state"] == "completed" and "not readable JSON" in batch.trouble(run_dir)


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
import json, pathlib, sys, time
run = pathlib.Path(sys.argv[1]); deal, cell = run.parts[-3:-1]
plan = pathlib.Path(__file__).parent / "plan" / f"{deal}-{cell}.json"
steps = json.loads(plan.read_text()); step = steps.pop(0); plan.write_text(json.dumps(steps))
time.sleep(0.2)
if "doc" in step:
    doc = step["doc"]; doc["deal"]["slug"] = deal
    (run / f"extraction/{deal}.json").write_text(json.dumps(doc))
(run / "events.jsonl").write_text(json.dumps({"type": "turn.completed"} if cell == "astra63" else {"type": "result", "total_cost_usd": 2.0}) + "\\n")
(run / "status.json").write_text(json.dumps({"state": step["state"], "failure_reason": step.get("reason")}))
"""


def done(doc=None):
    return dict(state="completed", doc=doc or good_ledger())


def failed(reason):
    return dict(state="failed", reason=reason)


@pytest.fixture
def run_batch(tmp_path, filings, monkeypatch, capsys):
    (tmp_path / "runner.py").write_text(FAKE_RUNNER)
    (tmp_path / "plan").mkdir()
    monkeypatch.setattr(run_model, "__file__", str(tmp_path / "runner.py"))
    monkeypatch.setattr(run_model, "preflight", lambda provider: None)
    monkeypatch.setattr(signal, "signal", lambda *_: None)

    def go(cap="100", options=(), deals=("example",), unused=False, **plan):
        """`plan` says how each run ends, by reader, for every deal alike."""
        for deal in deals:
            for reader in models.READERS:
                (tmp_path / f"plan/{deal}-{reader}.json").write_text(json.dumps(plan.get(reader, [])))
        code = batch.main(["--out", str(tmp_path / "out"), "--deals", *deals, "--filings", str(filings), "--max-cost-usd", cap, *options])
        left = [path.name for path in (tmp_path / "plan").iterdir() if json.loads(path.read_text())]
        assert unused or not left, f"planned runs did not start: {left}"
        return code, capsys.readouterr().out
    return go


@pytest.fixture
def three_deals(filings):
    rows = (filings / "MANIFEST.csv").read_text().splitlines()
    (filings / "MANIFEST.csv").write_text("\n".join([*rows, *(rows[1].replace(",example,", f",{deal},", 1) for deal in ("second", "third"))]) + "\n")
    return "example", "second", "third"


def runs(tmp_path):
    return sorted(str(path.parent.relative_to(tmp_path / "out")) for path in (tmp_path / "out").glob("*/*/*/status.json"))


def summary(tmp_path):
    return {row["deal"]: row for row in fetch_filing.read_csv(tmp_path / "out/summary.csv")}


def test_opus_makes_the_ledger_and_astra_marks_where_it_differs(tmp_path, run_batch):
    code, out = run_batch(opus56=[done()], astra63=[done(good_ledger(how="left"))])
    assert code == 0 and "1 of 1 deals read, USD 2.00 spent" in out
    assert json.loads((tmp_path / "out/ledgers/example.json").read_text()) == good_ledger()
    assert summary(tmp_path)["example"] == {"deal": "example", "result": "read", "errors": "0", "questions": "0", "usd": "2.0",
                                            "readers_differ": "How the losers went: 0 left, 1 cut, 0 silent or 1 left, 0 cut, 0 silent"}
    assert run_batch()[0] == 0 and len(runs(tmp_path)) == 2  # nothing is left to read


def test_another_spelling_of_the_winner_is_no_difference(tmp_path, run_batch):
    other = good_ledger()
    other["bidders"][0]["name"] = "Bidder One, Inc."
    run_batch(opus56=[done()], astra63=[done(other)])
    assert summary(tmp_path)["example"]["readers_differ"] == ""


def test_a_deal_needs_only_the_reading_by_opus(tmp_path, run_batch, three_deals):
    code, out = run_batch("100", ["--concurrency", "1"], three_deals, unused=True, opus56=[done()], astra63=[failed("usage_limit")])
    assert code == 0 and "astra63 stopped: its plan's usage limit was reached" in out and summary(tmp_path)["third"]["readers_differ"] == "astra63: not read"
    assert run_batch("100", (), three_deals, astra63=[done()])[0] == 0 and summary(tmp_path)["third"]["readers_differ"] == ""


@pytest.mark.parametrize("first, why", [(failed("timeout"), "timeout"), (done(NOT_FORMED), "the ledger does not fit the format")])
def test_a_failed_reading_is_made_again(tmp_path, run_batch, first, why):
    code, out = run_batch(opus56=[first], astra63=[done()])
    assert code == 1 and why in out and why in summary(tmp_path)["example"]["result"] and not (tmp_path / "out/ledgers/example.json").exists()
    code, out = run_batch(opus56=[done()])
    assert code == 0 and "USD 4.00 spent" in out and runs(tmp_path) == ["example/astra63/1", "example/opus56/1", "example/opus56/2"]


def test_a_ledger_with_errors_is_kept_and_counted(tmp_path, run_batch):
    doc = good_ledger()
    run_batch(opus56=[done(doc | {"events": doc["events"][:-1]})], astra63=[done()])
    assert summary(tmp_path)["example"]["errors"] == "1" and (tmp_path / "out/ledgers/example.json").is_file()


def test_the_cap_stops_opus_and_not_astra(tmp_path, run_batch, three_deals):
    code, out = run_batch("4", ["--concurrency", "1"], three_deals, unused=True, opus56=[done()], astra63=[done()])  # each costs 2, and 4 + 1.25 is too much
    assert code == 1 and "2 of 3 deals read, USD 4.00 spent" in out and "opus56 stopped: another reading could pass the cap" in out and len(runs(tmp_path)) == 5


def test_a_provider_that_keeps_failing_is_stopped(tmp_path, run_batch, three_deals):
    code, out = run_batch(deals=three_deals, opus56=[failed("provider_exit")], astra63=[done()])
    assert code == 1 and "opus56 stopped: it failed 3 times in a row" in out


def test_nothing_runs_without_a_cap_and_guides_are_not_mixed(tmp_path, filings, run_batch, capsys):
    assert batch.main(["--out", str(tmp_path / "out"), "--deals", "example", "--filings", str(filings)]) == 0 and not (tmp_path / "out").exists()
    assert "Still to read: 1 by opus56, for about USD 1.25, and 1 by astra63" in capsys.readouterr().out
    run_batch(opus56=[done()], astra63=[done()])
    other = tmp_path / "guide.md"
    other.write_bytes(GUIDE.read_bytes() + b"\nOne more sentence.\n")
    with pytest.raises(SystemExit, match="another guide"):
        run_batch(options=["--guide", str(other)])


# ── Filings and prices ───────────────────────────────────────────────────────


def test_a_tender_offer_yields_its_offer_to_purchase():
    def block(kind, name, text):
        return f"<DOCUMENT>\n<TYPE>{kind}\n<FILENAME>{name}\n<TEXT>{text}</TEXT>\n</DOCUMENT>\n".encode()

    story = "<p>BACKGROUND OF</p><p>THE&nbsp;OFFER</p>"
    offer = block("EX-99.(A)(1)(A)", "offer.htm", story * 9)
    data = (b"<SEC-HEADER>\nCONFORMED SUBMISSION TYPE:\tSC TO-T\nFILED AS OF DATE:\t20210303\nSUBJECT COMPANY:\t\n"
            b"\tCOMPANY CONFORMED NAME:\tEXAMPLE INC\n" + block("SC TO-T", "cover.htm", story) + offer
            + block("EX-99.(A)(1)(B)", "letter.htm", "See " + story) + block("EX-99.(D)(1)", "merger.htm", story * 99))
    assert fetch_filing.story(data, "SC TO-T") == ("offer.htm", offer)


def test_no_private_file_is_in_git():
    root = fmt.ROOT
    if not (root / ".git").exists():
        pytest.skip("not a Git checkout")
    tracked = subprocess.check_output(["git", "ls-files"], cwd=root, text=True).splitlines()
    private = re.compile(r"^_dev/runs/|(^|/)(state/|(\.env|auth\.json|\.credentials\.json|.*oauth-token|30-access\.conf)$)")
    assert not [path for path in tracked if private.search(path)]
