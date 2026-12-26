#!/usr/bin/env python3
"""One blind reading of a filing by Claude Code or Codex inside bubblewrap.

    python3 _dev/tools/sandbox/run_model.py RUN_DIR     # start a prepared run: this spends money

`prepare` creates the run folder and `run` fills it:

    metadata.json    what was asked: deal, model, effort, and hashes of the guide, schema and filing
    prompt.txt       the prompt
    input/           what the model can read
    checker/         the program it can check its ledger with
    extraction/      the one folder it can write to
    status.json      how it ended: state, failure reason, model served
    events.jsonl     the provider's full log; network.jsonl lists every connection it asked for
"""
from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

import bs4

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import fetch_filing  # noqa: E402
import models  # noqa: E402
from auction import check as checks, format as fmt  # noqa: E402
from sandbox import netbridge  # noqa: E402

GUIDE_NAME = "SEC_Deal_Ledger_Extraction_Instruction.md"
SCHEMA_NAME = "schema.json"
CHECKER = ("__init__.py", "format.py", "tables.py", "check.py", "filing.py")

HOME = Path.home()
SANDBOX_HOME = PurePosixPath("/home") / (os.environ.get("USER") or HOME.name)
WORK = SANDBOX_HOME / "work"
CLAUDE_BIN = Path(os.environ.get("SEC_CLAUDE_BIN") or shutil.which("claude") or "/missing/claude").resolve()
CODEX_BIN = Path(os.environ.get("SEC_CODEX_BIN") or shutil.which("codex") or "/missing/codex").resolve()
CLAUDE_SANDBOX, CODEX_SANDBOX = "/opt/claude", "/opt/codex"
# Claude's is a long-lived token from `claude setup-token`. Sharing the host's credentials file
# instead would let a sandboxed refresh rotate its refresh token and log the host out.
CLAUDE_TOKEN_FILE = Path(os.environ.get("SEC_CLAUDE_OAUTH_TOKEN_FILE")
                         or HOME / ".config/sec-extraction/claude-oauth-token")
CODEX_AUTH_FILE = Path(os.environ.get("SEC_CODEX_AUTH_FILE") or HOME / ".codex/auth.json")
CODEX_TOKEN_MARGIN_HOURS = 7  # longer than the longest run, so a sandboxed Codex never refreshes its login

CLAUDE_ENV = {
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",  # a refusal fails the run instead of switching models
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "128000",  # a CLI older than the model would cut replies at 32K
    "CLAUDE_CODE_PROMPT_CACHE_TTL": "1h",
    "CLAUDE_CODE_SILENT_TURN_REMINDER_TURNS": "1000000",  # nobody reads a run while it works
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}
# By default Codex offers mail and other connectors, a browser, image generation and subagents.
# Blindness needs shell commands and file patches only.
CODEX_DISABLED_FEATURES = (
    "apps", "plugins", "remote_plugin", "plugin_sharing", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "in_app_browser", "computer_use", "image_generation", "multi_agent",
    "goals", "sleep_tool", "tool_suggest", "view_image", "skill_search", "skill_mcp_dependency_install",
    "mentions_v2", "workspace_dependencies", "hooks", "multi_agent_v2", "memories",
)

# The sandbox has no network. Its one route out is netbridge.py, inside, to AllowlistProxy, outside,
# which connects only to these hosts. A run cannot look the deal up or send the login elsewhere.
# auth.openai.com is left out on purpose: a sandboxed Codex must not refresh the shared login.
NETWORK_HOSTS = {"claude": ("api.anthropic.com",), "codex": ("chatgpt.com", "api.openai.com")}
PROXY_PORT = 3128
PROXY_SOCKET = "/run/sec-net.sock"
BRIDGE = ["/usr/bin/python3", "-I", "-S", "/opt/sec-netbridge.py", PROXY_SOCKET, str(PROXY_PORT)]


class Cancelled(Exception):
    """SIGTERM asked this run to stop."""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    """Replace the file in one step, so that nobody reads half of it."""
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    partial.replace(path)


# ── The run folder ───────────────────────────────────────────────────────────


def guide_problem(guide: Path) -> str | None:
    return None if fmt.FORMAT in guide.read_text(encoding="utf-8") else f"{guide} is not a guide for {fmt.FORMAT}"


def prepare(run_dir: Path, *, filing: Path, row: dict, guide: Path, provider: str, model: str) -> dict:
    """A run folder with the guide, the schema and one filing."""
    if trouble := guide_problem(guide) or fetch_filing.problem(filing, row):  # a blind reading of the wrong filing would look sound
        raise ValueError(trouble)
    deal, date_filed = row["deal"], row["date_filed"]
    source, checker = run_dir / "input", run_dir / "checker/auction"
    for folder in (source / "raw_filing", source / "extraction", run_dir / "extraction", checker):  # the sandbox mounts the output folder on input/extraction
        folder.mkdir(parents=True)
    shutil.copyfile(filing, source / "raw_filing" / filing.name)
    shutil.copyfile(guide, source / GUIDE_NAME)
    (source / SCHEMA_NAME).write_text(fmt.schema_text(), encoding="utf-8")
    for name in CHECKER:
        shutil.copyfile(TOOLS / "auction" / name, checker / name)
    (run_dir / "prompt.txt").write_text(
        f"Read {GUIDE_NAME} and {SCHEMA_NAME} in this folder. Following them, extract the deal whose filing is in raw_filing/ and save the "
        f"finished JSON ledger as extraction/{deal}.json. Work only from these three files. The SEC filing date is {date_filed}. "
        f"Before you finish, check the ledger with `python3 -m auction.check extraction/{deal}.json raw_filing/{filing.name} {date_filed}`. "
        f"Nobody will answer questions while you work.\n", encoding="utf-8")
    request = {
        "deal": deal, "date_filed": date_filed, "provider": provider, "model": model, "effort": models.EFFORT, "timeout_seconds": models.TIMEOUT_MINUTES * 60,
        "filing_name": filing.name, "filing_sha256": sha256(filing), "instruction_sha256": sha256(source / GUIDE_NAME),
        "schema_sha256": sha256(source / SCHEMA_NAME)}
    write_json(run_dir / "metadata.json", request)
    return request


def ledger_path(run_dir: Path) -> Path:
    return run_dir / "extraction" / f"{read_json(run_dir / 'metadata.json')['deal']}.json"


def check(run_dir: Path) -> checks.Report:
    """Check a finished run's ledger outside the sandbox."""
    request = read_json(run_dir / "metadata.json")
    return checks.check_file(ledger_path(run_dir), run_dir / "input/raw_filing" / request["filing_name"], request["date_filed"])


# ── What the provider's log says ─────────────────────────────────────────────

SAFEGUARD_BLOCK = "safeguards flagged"
CUT_SHORT = ("max_tokens", "model_context_window_exceeded")  # the reply ended before the model did
CODEX_USAGE_LIMIT = "hit your usage limit"


def events(log: Path):
    """JSON objects from an event log. A run that was stopped can leave half a line."""
    with log.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            with contextlib.suppress(ValueError):
                event = json.loads(line)
                if isinstance(event, dict):
                    yield event


def claude_summary(log: Path) -> dict:
    refusal, results = False, [event for event in events(log) if event.get("type") == "result"]
    for event in events(log):
        if event.get("type") == "assistant":
            refusal |= event["message"].get("stop_reason") == "refusal" or SAFEGUARD_BLOCK in json.dumps(event["message"])
    refusal |= any(result.get("stop_reason") == "refusal" or SAFEGUARD_BLOCK in str(result.get("result")) for result in results)
    last = results[-1] if results else {}
    return {"served_models": sorted({model for result in results for model in result.get("modelUsage") or {}}), "refusal": refusal,
            "finished": last.get("subtype") == "success" and not last.get("is_error") and last.get("stop_reason") not in CUT_SHORT}


def claude_usage_limit(log: Path) -> dict | None:
    """The last report of Claude's plan that rejected a request."""
    reports = [event["rate_limit_info"] for event in events(log) if event.get("type") == "rate_limit_event"]
    return next((report for report in reversed(reports) if report.get("status") == "rejected"), None)


def codex_summary(log: Path) -> dict:
    served, finished = set(), False
    for event in events(log):
        kind = event.get("type")
        if kind in ("turn.completed", "turn.failed"):
            finished = kind == "turn.completed"
        if kind in ("thread.started", "turn.started", "turn.completed", "model.rerouted", "model_rerouted"):
            served.add(event.get("to_model") or event.get("model"))
    return {"served_models": sorted(served - {None}), "finished": finished, "refusal": False}


def codex_usage_limit(run_dir: Path) -> bool:
    """Whether Codex reported its usage limit. Only its own errors are read: a filing could contain the same words."""
    lines = [str(event.get("message") or event.get("error")) for event in events(run_dir / "events.jsonl")
             if event.get("type") in ("error", "turn.failed")]
    return any(CODEX_USAGE_LIMIT in text.lower() for text in (*lines, (run_dir / "stderr.log").read_text(encoding="utf-8", errors="replace")))


def misuse(log: Path) -> list[str]:
    """Any use of a web or delegation tool. The provider would run one on its own side, where the proxy cannot see it."""
    found = []
    for event in events(log):
        said = event["message"]["content"] if event.get("type") == "assistant" else []  # in Codex's errors `message` is text
        found += [block["name"] for block in said if block.get("type") == "tool_use" and block["name"] in ("WebFetch", "WebSearch", "Agent", "Task")]
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") in ("web_search", "collab_tool_call", "mcp_tool_call"):
            found.append(item["type"])
    return found


def cost(log: Path) -> float | None:
    """What the run cost in USD, as Claude Code reports it when it ends. Codex reports no cost, and a run that was stopped neither."""
    return next((event["total_cost_usd"] for event in reversed(list(events(log))) if "total_cost_usd" in event), None)


# ── The sandbox ──────────────────────────────────────────────────────────────


def sandbox_base(scratch: Path) -> list[str]:
    """An isolated home and network, with no credentials, deal files or output folder."""
    for name in ("home", "tmp"):
        (scratch / name).mkdir()
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--ro-bind", "/usr", "/usr"]
    for name in ("bin", "sbin", "lib", "lib64"):
        command += ["--symlink", f"usr/{name}", f"/{name}"]
    for name in ("ssl", "resolv.conf", "hosts", "nsswitch.conf", "alternatives", "passwd", "group", "localtime",
                 "ca-certificates", "pki", "crypto-policies"):
        command += ["--ro-bind-try", f"/etc/{name}", f"/etc/{name}"]
    command += [
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/run", "--bind", str(scratch / "tmp"), "/tmp",
        "--dir", "/home", "--bind", str(scratch / "home"), str(SANDBOX_HOME),
        "--ro-bind", str(Path(bs4.__file__).resolve().parents[1]), "/opt/pylib",
        "--ro-bind", netbridge.__file__, BRIDGE[3], "--bind", str(scratch / "net.sock"), PROXY_SOCKET,
    ]
    proxy = f"http://127.0.0.1:{PROXY_PORT}"
    for name, value in {
        "HOME": str(SANDBOX_HOME), "USER": SANDBOX_HOME.name, "LANG": "C.UTF-8", "TMPDIR": "/tmp",
        "PATH": "/usr/bin:/bin", "PYTHONPATH": "/opt/checker:/opt/pylib", "PYTHONDONTWRITEBYTECODE": "1",
        "HTTPS_PROXY": proxy, "https_proxy": proxy, "HTTP_PROXY": proxy, "http_proxy": proxy,
        "NO_PROXY": "127.0.0.1,localhost,::1", "no_proxy": "127.0.0.1,localhost,::1",
    }.items():
        command += ["--setenv", name, value]
    return command


def claude_mounts(state: Path) -> list[str]:
    """Claude Code, its temporary state and its settings. The token arrives through `claude_token`."""
    command = ["--ro-bind", str(CLAUDE_BIN), CLAUDE_SANDBOX, "--bind", str(state), str(SANDBOX_HOME / ".claude")]
    for name, value in CLAUDE_ENV.items():
        command += ["--setenv", name, value]
    return command


def codex_mounts(state: Path) -> list[str]:
    cache = HOME / ".codex/models_cache.json"
    if cache.is_file():
        shutil.copyfile(cache, state / cache.name)
    codex_home = str(SANDBOX_HOME / ".codex")
    return ["--ro-bind", str(CODEX_BIN.parents[1]), CODEX_SANDBOX, "--bind", str(state), codex_home,
            "--ro-bind", str(CODEX_AUTH_FILE), f"{codex_home}/auth.json", "--setenv", "CODEX_HOME", codex_home]


def blind_mounts(run_dir: Path) -> list[str]:
    """The model reads input/, runs checker/ and writes extraction/. Nothing else of the project exists for it."""
    return ["--ro-bind", str(run_dir / "checker"), "/opt/checker", "--ro-bind", str(run_dir / "input"), str(WORK),
            "--bind", str(run_dir / "extraction"), str(WORK / "extraction"), "--chdir", str(WORK)]


@contextlib.contextmanager
def claude_token(provider: str):
    """Hand Claude Code its token through an inherited pipe, so it is never in argv, the environment or a file."""
    if provider != "claude":
        yield [], ()
        return
    read, write = os.pipe()
    try:
        os.write(write, CLAUDE_TOKEN_FILE.read_bytes().strip())  # far below the pipe buffer
        os.close(write)
        yield ["--setenv", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", str(read)], (read,)
    finally:
        os.close(read)


class AllowlistProxy:
    """Outside the sandbox: HTTPS tunnels to the provider's hosts and nothing else. It logs every request."""

    def __init__(self, path: Path, hosts: tuple[str, ...], log: Path):
        self.hosts, self.log = hosts, log
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(64)
        threading.Thread(target=netbridge.serve, args=(self.server, self._tunnel), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown(socket.SHUT_RDWR)  # wakes the thread that waits for connections
        self.server.close()

    def _tunnel(self, client: socket.socket) -> None:
        with client, contextlib.suppress(OSError):
            client.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 8192:
                if not (data := client.recv(4096)):
                    return
                head += data
            header, _, rest = head.partition(b"\r\n\r\n")
            request = header.split(b"\r\n")[0].decode("latin-1")
            target = re.fullmatch(r"CONNECT ([^ :]+):443 HTTP/1\.[01]", request)
            allowed = bool(target) and target[1].lower() in self.hosts
            with self.log.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"at": now_iso(), "request": request[:200], "allowed": allowed}) + "\n")
            if not allowed:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            with socket.create_connection((target[1], 443), timeout=30) as upstream:
                client.settimeout(None)
                upstream.settimeout(None)
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                upstream.sendall(rest)
                netbridge.join(client, upstream)


def provider_command(request: dict, prompt: str) -> list[str]:
    model, effort = request["model"], request["effort"]
    if request["provider"] == "codex":
        return [
            f"{CODEX_SANDBOX}/bin/codex", "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "--json", "--color", "never",
            "--model", model, "-c", f'model_reasoning_effort="{effort}"', "-c", 'web_search="disabled"',
            *(part for feature in CODEX_DISABLED_FEATURES for part in ("--disable", feature)),
            "-C", str(WORK), prompt,
        ]
    tools = "Bash,Read,Write"
    return [
        CLAUDE_SANDBOX, "--print", "--output-format", "stream-json", "--verbose", "--model", model, "--effort", effort,
        "--safe-mode", "--disable-slash-commands", "--no-chrome", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--tools", tools, "--allowedTools", tools, "--disallowedTools", "WebFetch,WebSearch,Agent",
        "--dangerously-skip-permissions", prompt,
    ]


def codex_token_hours_left(auth: Path) -> float | None:
    """Hours until the Codex login expires; None for a login without a readable expiry, such as an API key."""
    try:
        payload = read_json(auth)["tokens"]["access_token"].split(".")[1]
        return (json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"] - time.time()) / 3600
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None


def preflight(provider: str) -> None:
    """Refuse to start without the sandbox, the provider's program and a safe login."""
    binary, login = (CODEX_BIN, CODEX_AUTH_FILE) if provider == "codex" else (CLAUDE_BIN, CLAUDE_TOKEN_FILE)
    if not shutil.which("bwrap"):
        raise SystemExit("bubblewrap (bwrap) is required")
    if not binary.is_file():
        raise SystemExit(f"provider program not found: {binary}; set SEC_CLAUDE_BIN or SEC_CODEX_BIN")
    if not login.is_file():
        raise SystemExit(f"no login at {login}; save a `claude setup-token` token there (chmod 600) or run `codex login`")
    if login.stat().st_mode & 0o077:  # a login that others can read is a leaked login
        raise SystemExit(f"{login} must be readable by its owner only (chmod 600)")
    # A sandboxed refresh would rotate the refresh token and log the host out.
    if provider == "codex" and (hours := codex_token_hours_left(login)) is not None and hours < CODEX_TOKEN_MARGIN_HOURS:
        raise SystemExit(f"the Codex login {login} expires in {hours:.1f} h; renew it with codex before a sandboxed run")


# ── Running ──────────────────────────────────────────────────────────────────


def outcome(request: dict, summary: dict, *, stopped: str | None, exit_code: int | None, misused: bool,
            limited: bool, saved: bool) -> tuple[str, str | None]:
    """The final state and failure reason. A saved ledger never outweighs a failure, for it may be a draft. A broken one is a finished run."""
    finished = exit_code == 0 and summary["finished"]
    if stopped:
        return stopped, "timeout" if stopped == "timed_out" else stopped
    if summary["refusal"]:
        return "failed", "provider_refusal"
    if misused:
        return "failed", "isolation_violation"
    if limited and not (saved and finished):  # a run can also recover from a passing limit
        return "failed", "usage_limit"
    if not finished:
        return "failed", "provider_error" if exit_code == 0 else "provider_exit"
    if not models.served_model_matches(request["provider"], request["model"], summary):
        return "failed", "model_mismatch"
    return ("completed", None) if saved else ("failed", "json_missing")


def _wait(command: list[str], run_dir: Path, seconds: float, pass_fds: tuple[int, ...]) -> int:
    """Run the provider. However the wait ends, no provider process outlives it."""
    with (run_dir / "events.jsonl").open("ab") as out, (run_dir / "stderr.log").open("ab") as err:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True, pass_fds=pass_fds)
        try:
            return process.wait(timeout=seconds)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


def _execute(run_dir: Path, request: dict, status: dict) -> None:
    """Start the provider, wait for it and record in `status` how the run ended."""
    provider, claude = request["provider"], request["provider"] == "claude"
    log, ledger = run_dir / "events.jsonl", ledger_path(run_dir)
    prompt = (run_dir / "prompt.txt").read_text(encoding="utf-8").strip()
    exit_code = stopped = None
    for name in ("events.jsonl", "stderr.log"):
        (run_dir / name).touch()
    preflight(provider)
    with tempfile.TemporaryDirectory(prefix="sec-extraction-") as folder:
        scratch, state = Path(folder), Path(folder, "state")
        state.mkdir()
        with contextlib.closing(AllowlistProxy(scratch / "net.sock", NETWORK_HOSTS[provider], run_dir / "network.jsonl")):
            sandbox = sandbox_base(scratch) + (claude_mounts if claude else codex_mounts)(state) + blind_mounts(run_dir)
            try:
                with claude_token(provider) as (token_args, fds):
                    exit_code = _wait([*sandbox, *token_args, *BRIDGE, *provider_command(request, prompt)], run_dir, request["timeout_seconds"], fds)
            except Cancelled:
                stopped = "cancelled"
            except subprocess.TimeoutExpired:
                stopped = "timed_out"
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # from here a cancellation could only lose the record

    summary, misused = (claude_summary if claude else codex_summary)(log), misuse(log)
    limited = claude_usage_limit(log) if claude else codex_usage_limit(run_dir)
    state, reason = outcome(request, summary, stopped=stopped, exit_code=exit_code, misused=bool(misused), limited=bool(limited),
                            saved=ledger.is_file() and not ledger.is_symlink())  # a link could bring a host file into the results
    status.update(state=state, failure_reason=reason, exit_code=exit_code, provider=summary)
    if misused:
        status["error"] = "; ".join(misused)[:1000]
    if reason == "usage_limit" and claude and limited.get("resetsAt"):
        status["usage_limit_resets_at"] = dt.datetime.fromtimestamp(limited["resetsAt"], dt.timezone.utc).isoformat()


def _cancel(*_) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise Cancelled


def run(run_dir: Path) -> dict:
    """Run a prepared folder once and leave a final status there, whatever happens."""
    request = read_json(run_dir / "metadata.json")
    path = run_dir / "status.json"
    status = {"state": "running", "started_at": now_iso()}
    path.touch(exist_ok=False)  # one folder is one paid run
    write_json(path, status)
    start = time.monotonic()
    signal.signal(signal.SIGTERM, _cancel)
    try:
        _execute(run_dir, request, status)
    except Cancelled:
        status.update(state="cancelled", failure_reason="cancelled")
    except (Exception, SystemExit) as exc:
        status.update(state="failed", failure_reason="worker_error", error=f"{type(exc).__name__}: {exc}")
    status.update(ended_at=now_iso(), elapsed_seconds=round(time.monotonic() - start, 1))
    write_json(path, status)
    return status


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(0 if run(Path(sys.argv[1]).resolve())["state"] == "completed" else 1)
