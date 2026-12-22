#!/usr/bin/env python3
"""One blind extraction or repair pass by Claude Code or Codex, inside bubblewrap.

    python3 _dev/tools/sandbox/run_model.py RUN_DIR     # start a prepared run: this spends money

`prepare` and `prepare_repair` create the run folder, `run` fills it and `check` validates its ledger:

    metadata.json    what was asked: deal, model, effort, and hashes of the guide, schema and filing
    prompt.txt       the prompt
    input/           everything the model can read
    extraction/      the one folder it can write to
    status.json      how it ended: state, failure reason, model served, tokens and cost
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

import models  # noqa: E402
from ledger import spec, validate  # noqa: E402
from sandbox import netbridge  # noqa: E402

GUIDE_NAME = "SEC_Deal_Ledger_Extraction_Instruction.md"
SCHEMA_NAME = "schema.json"
FIRST_PASS_NAME = "first_pass.json"
ERRORS_NAME = "mechanical_errors.json"
MAX_CONTINUATIONS = 2  # Claude can end its turn with a progress report before it saves the ledger

HOME = Path.home()
SANDBOX_HOME = PurePosixPath("/home") / (os.environ.get("USER") or HOME.name)
WORK = SANDBOX_HOME / "work"
CLAUDE_BIN = Path(os.environ.get("SEC_CLAUDE_BIN") or shutil.which("claude") or "/missing/claude").resolve()
CODEX_BIN = Path(os.environ.get("SEC_CODEX_BIN") or shutil.which("codex") or "/missing/codex").resolve()
CLAUDE_SANDBOX, CODEX_SANDBOX = "/opt/claude", "/opt/codex"
# The cockpit names each user's own login. Without one, the host's login is used.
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
NETWORK_HOSTS = {"opus": ("api.anthropic.com",), "sol": ("chatgpt.com", "api.openai.com")}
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
    """Replace the file in one step: the cockpit can read a status while the run writes it."""
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    partial.replace(path)


# ── The run folder ───────────────────────────────────────────────────────────


def prepare(run_dir: Path, *, deal: str, filing: Path, guide: Path, model: str, effort: str,
            date_filed: str | None = None, service_tier: str | None = None,
            timeout_minutes: int = models.TIMEOUT_MINUTES_DEFAULT) -> dict:
    """Copy the guide, the schema and one filing into a new run folder and record what they are."""
    if not spec.instruction_compatible(guide.read_text(encoding="utf-8")):
        raise ValueError(f"{guide} must declare Instruction {spec.INSTRUCTION_VERSION} and {spec.SCHEMA_VERSION}")
    # Blindness starts with the right filing: its deal, bytes and date must match the manifest.
    digest = sha256(filing)
    date_filed = validate.assigned_filing_date(filing, date_filed, deal=deal, sha256=digest)
    source = run_dir / "input"
    (source / "raw_filing").mkdir(parents=True)
    shutil.copyfile(filing, source / "raw_filing" / filing.name)
    shutil.copyfile(guide, source / GUIDE_NAME)
    spec.write_schema_file(source / SCHEMA_NAME)
    return _write_request(run_dir, {
        "mode": "extract", "deal": deal, "filing_name": filing.name, "filing_sha256": digest, "date_filed": date_filed,
        "provider": models.BY_MODEL[model]["provider"], "model": model, "effort": effort, "service_tier": service_tier,
        "timeout_seconds": timeout_minutes * 60,
        "instruction_version": spec.INSTRUCTION_VERSION, "instruction_sha256": sha256(source / GUIDE_NAME),
        "schema_version": spec.SCHEMA_VERSION, "schema_sha256": sha256(source / SCHEMA_NAME),
    }, f"Read {GUIDE_NAME} and {SCHEMA_NAME} in this folder. Following them, extract the deal whose filing "
       f"is in raw_filing/ and save the finished JSON ledger as extraction/{deal}.json. "
       f"Work only from these three files. Nobody will answer questions while you work.")


def prepare_repair(run_dir: Path, first: Path) -> dict:
    """The one repair of a finished first pass: its own inputs, its ledger and the errors `check` found."""
    request = read_json(first / "metadata.json")
    if request["mode"] != "extract" or read_json(first / "status.json")["state"] != "completed":
        raise ValueError("only a finished first pass can be repaired")
    deal = request["deal"]
    ledger = first / "extraction" / f"{deal}.json"
    source = run_dir / "input"
    shutil.copytree(first / "input", source)
    shutil.copyfile(ledger, source / FIRST_PASS_NAME)
    shutil.copyfile(first / ERRORS_NAME, source / ERRORS_NAME)
    return _write_request(run_dir, {**request, "mode": "repair", "repaired_from_sha256": sha256(ledger)},
        f"{FIRST_PASS_NAME} is a first-pass JSON ledger of the filing in raw_filing/, made by following "
        f"{GUIDE_NAME} and {SCHEMA_NAME} in this folder. {ERRORS_NAME} lists the validation errors in it. "
        f"Fix those errors against the filing and save the repaired ledger as extraction/{deal}.json. "
        f"Leave every other fact as it is. Work only from the files named here.")


def _write_request(run_dir: Path, request: dict, prompt: str) -> dict:
    (run_dir / "input/extraction").mkdir(exist_ok=True)  # where the sandbox mounts the output folder
    (run_dir / "extraction").mkdir()
    prompt += f" The assigned SEC filing date is {request['date_filed']}."
    (run_dir / "prompt.txt").write_text(prompt + "\n", encoding="utf-8")
    request = {**request, "prepared_at": now_iso()}
    write_json(run_dir / "metadata.json", request)
    return request


def ledger_path(run_dir: Path) -> Path:
    return run_dir / "extraction" / f"{read_json(run_dir / 'metadata.json')['deal']}.json"


def check(run_dir: Path) -> validate.ValidationReport:
    """Validate a finished run's ledger outside the sandbox and save the error list a repair would see."""
    request = read_json(run_dir / "metadata.json")
    return validate.validate_file(
        ledger_path(run_dir), filing_path=run_dir / "input/raw_filing" / request["filing_name"],
        date_filed=request["date_filed"], report_path=run_dir / "validation_report.json",
        mechanical_errors_path=run_dir / ERRORS_NAME)


def evidence_hashes(folder: Path, *, repaired: bool) -> dict[str, str]:
    """Hashes that tie an imported ledger to the records of its run or runs. Older runs have more files."""
    names = ("metadata.json", "command.json", "prompt.txt", "status.json", "validation.json", "events.jsonl.gz")
    return {prefix + name: sha256(folder / prefix / name) for prefix in (("", "pass1/") if repaired else ("",))
            for name in names if (folder / prefix / name).is_file()}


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


def claude_results(log: Path) -> list[dict]:
    """Claude Code's closing reports, one per invocation."""
    return [event for event in events(log) if event.get("type") == "result"]


def claude_summary(log: Path) -> dict:
    version, refusal, results = None, False, claude_results(log)
    for event in events(log):
        message = event.get("message") or {}
        if event.get("subtype") == "init":
            version = event.get("claude_code_version")
        elif event.get("type") == "assistant":
            refusal |= message.get("stop_reason") == "refusal" or SAFEGUARD_BLOCK in json.dumps(message)
    refusal |= any(result.get("stop_reason") == "refusal" or SAFEGUARD_BLOCK in str(result.get("result")) for result in results)
    last = results[-1] if results else {}
    succeeded = last.get("subtype") == "success" and not last.get("is_error")
    return {
        "claude_code_version": version, "subtype": last.get("subtype"), "is_error": last.get("is_error"),
        "stop_reason": last.get("stop_reason"),
        "served_models": sorted({model for result in results for model in result.get("modelUsage") or {}}),
        "refusal": refusal,
        "finished": succeeded and last.get("stop_reason") not in CUT_SHORT,
        "session_id": last.get("session_id") if succeeded and not refusal else None,  # what a continuation resumes
    }


def rate_limits(log: Path) -> tuple[dict | None, dict | None]:
    """Claude's last plan-usage report, and the last one that rejected a request."""
    reports = [event["rate_limit_info"] for event in events(log) if event.get("type") == "rate_limit_event"]
    rejected = [report for report in reports if report.get("status") == "rejected"]
    return reports[-1] if reports else None, rejected[-1] if rejected else None


def codex_summary(log: Path) -> dict:
    served, finished = set(), False
    for event in events(log):
        kind = event.get("type")
        if kind in ("turn.completed", "turn.failed"):
            finished = kind == "turn.completed"
        if kind in ("thread.started", "turn.started", "turn.completed", "model.rerouted", "model_rerouted"):
            served.add(event.get("to_model") or event.get("model"))
    return {"served_models": sorted(served - {None}), "finished": finished, "refusal": False, "session_id": None}


def codex_usage_limit(run_dir: Path) -> str | None:
    """Codex's usage-limit sentence. Only its own errors are read: a filing could contain the same words."""
    lines = [str(event.get("message") or event.get("error")) for event in events(run_dir / "events.jsonl")
             if event.get("type") in ("error", "turn.failed")]
    lines += (run_dir / "stderr.log").read_text(encoding="utf-8", errors="replace").splitlines()
    return next((line[:300] for line in lines if CODEX_USAGE_LIMIT in line.lower()), None)


# The proxy blocks lookups. These patterns find a run that tried one. An address alone proves
# nothing, because filings contain them.
NETWORK = re.compile(r"\b(curl|wget|urllib3?|import requests|requests\.(get|post|Session)|http\.client"
                     r"|socket\.(socket|create_connection)|pip3? install)\b", re.I)


def audit_events(log: Path) -> dict[str, list[str]]:
    """Commands that look able to reach the network, and any use of a web or delegation tool."""
    found: dict[str, list[str]] = {"network_commands": [], "web_or_delegation": []}

    def command(text):
        if NETWORK.search(text):
            found["network_commands"].append(text[:500])

    for event in events(log):
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block["name"] == "Bash":
                command(str(block.get("input", {}).get("command")))
            elif block.get("type") == "tool_use" and block["name"] in ("WebFetch", "WebSearch", "Agent", "Task"):
                found["web_or_delegation"].append(block["name"])
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "command_execution":
            command(str(item.get("command")))
        elif event.get("type") == "item.completed" and item.get("type") in ("web_search", "collab_tool_call", "mcp_tool_call"):
            found["web_or_delegation"].append(item["type"])
    return found


def usage(log: Path, model: str) -> dict:
    """Tokens, and for Claude the cost in USD.

    Claude Code reports a session's running cost only when an invocation ends well. A run that was
    stopped still spent money, so its messages are priced too and the larger figure is kept.
    """
    tokens: dict[str, int] = {}
    reported, messages = 0.0, {}
    for event in events(log):
        if event.get("type") in ("result", "turn.completed"):
            reported = event.get("total_cost_usd") or reported
            for key, value in (event.get("usage") or {}).items():
                if key.endswith("_tokens") and isinstance(value, int):
                    tokens[key] = tokens.get(key, 0) + value
        elif event.get("type") == "assistant":
            messages[event["message"].get("id")] = event["message"].get("usage") or {}
    prices = models.PRICES.get(model)
    if not prices:
        return {"tokens": tokens, "cost_usd": None}
    priced = 0.0
    for message in messages.values():
        written = message.get("cache_creation_input_tokens") or 0
        short = (message.get("cache_creation") or {}).get("ephemeral_5m_input_tokens") or 0
        priced += ((message.get("input_tokens") or 0) * prices["input"]
                   + (message.get("output_tokens") or 0) * prices["output"]
                   + (message.get("cache_read_input_tokens") or 0) * prices["cache_read"]
                   + (written - short) * prices["cache_write_1h"] + short * prices["cache_write_5m"]) / 1e6
    return {"tokens": tokens, "cost_usd": round(max(reported, priced), 4)}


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
        "PATH": "/usr/bin:/bin", "PYTHONPATH": "/opt/pylib",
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
    """The model reads input/ and writes extraction/. Nothing else of the project exists for it."""
    return ["--ro-bind", str(run_dir / "input"), str(WORK),
            "--bind", str(run_dir / "extraction"), str(WORK / "extraction"), "--chdir", str(WORK)]


@contextlib.contextmanager
def claude_token(provider: str, token: Path | None = None):
    """Hand Claude Code its token through an inherited pipe, so it is never in argv, the environment or a file."""
    if provider != "opus":
        yield [], ()
        return
    read, write = os.pipe()
    try:
        os.write(write, (token or CLAUDE_TOKEN_FILE).read_bytes().strip())  # far below the pipe buffer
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


def provider_command(request: dict, prompt: str, *, resume: str | None = None, output_schema: str | None = None) -> list[str]:
    """The provider's command line. With `output_schema`, Claude returns one JSON answer and cannot write files."""
    model, effort = request["model"], request["effort"]
    if request["provider"] == "sol":
        tier = request.get("service_tier")
        return [
            f"{CODEX_SANDBOX}/bin/codex", "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "--json", "--color", "never",
            "--model", model, "-c", f'model_reasoning_effort="{effort}"', "-c", 'web_search="disabled"',
            *(["-c", f'service_tier="{tier}"', "--enable", "fast_mode"] if tier else []),
            *(part for feature in CODEX_DISABLED_FEATURES for part in ("--disable", feature)),
            "-C", str(WORK), prompt,
        ]
    tools = "Bash,Read" if output_schema else "Bash,Read,Write"
    return [
        CLAUDE_SANDBOX, "--print", "--output-format", "stream-json", "--verbose", "--model", model, "--effort", effort,
        "--safe-mode", "--disable-slash-commands", "--no-chrome", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--tools", tools, "--allowedTools", tools, "--disallowedTools", "WebFetch,WebSearch,Agent",
        "--dangerously-skip-permissions", *(["--resume", resume] if resume else []),
        *(["--json-schema", output_schema] if output_schema else []), prompt,
    ]


def codex_token_hours_left(auth: Path) -> float | None:
    """Hours until the Codex login expires; None for a login without a readable expiry, such as an API key."""
    try:
        payload = read_json(auth)["tokens"]["access_token"].split(".")[1]
        return (json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"] - time.time()) / 3600
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None


def preflight(provider: str, *, claude_login: Path | None = None) -> None:
    """Refuse to start without the sandbox, the provider's program and a safe login."""
    binary, login = (CODEX_BIN, CODEX_AUTH_FILE) if provider == "sol" else (CLAUDE_BIN, claude_login or CLAUDE_TOKEN_FILE)
    if not shutil.which("bwrap"):
        raise SystemExit("bubblewrap (bwrap) is required")
    if not binary.is_file():
        raise SystemExit(f"provider program not found: {binary}; set SEC_CLAUDE_BIN or SEC_CODEX_BIN")
    if not login.is_file():
        raise SystemExit(f"no login at {login}; save a `claude setup-token` token there (chmod 600) or run `codex login`")
    if login.stat().st_mode & 0o077:  # a login that others can read is a leaked login
        raise SystemExit(f"{login} must be readable by its owner only (chmod 600)")
    # A sandboxed refresh would rotate the refresh token and log the host out.
    if provider == "sol" and (hours := codex_token_hours_left(login)) is not None and hours < CODEX_TOKEN_MARGIN_HOURS:
        raise SystemExit(f"the Codex login {login} expires in {hours:.1f} h; renew it with codex before a sandboxed run")


# ── Running ──────────────────────────────────────────────────────────────────


def output_problem(ledger: Path) -> str | None:
    if not ledger.is_file() or ledger.is_symlink():  # a link could bring a host file into the results
        return "json_missing"
    try:
        return None if isinstance(read_json(ledger), dict) else "json_unreadable"
    except ValueError:
        return "json_unreadable"


def outcome(request: dict, summary: dict, *, stopped: str | None, exit_code: int | None, misused: bool,
            limited: bool, problem: str | None) -> tuple[str, str | None]:
    """The final state and failure reason. A saved ledger never outweighs a failure: it may be a draft."""
    finished = exit_code == 0 and summary["finished"]
    if stopped:
        return stopped, "timeout" if stopped == "timed_out" else stopped
    if summary["refusal"]:
        return "failed", "provider_refusal"
    if misused:
        return "failed", "isolation_violation"
    if limited and (problem or not finished):  # a run can also recover from a passing limit
        return "failed", "usage_limit"
    if not finished:
        return "failed", "provider_error" if exit_code == 0 else "provider_exit"
    if not models.served_model_matches(request["provider"], request["model"], summary):
        return "failed", "model_mismatch"
    return ("failed", problem) if problem else ("completed", None)


def _wait(command: list[str], run_dir: Path, deadline: float, pass_fds: tuple[int, ...]) -> int:
    """Run one invocation. However the wait ends, no provider process outlives it."""
    with (run_dir / "events.jsonl").open("ab") as out, (run_dir / "stderr.log").open("ab") as err:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True, pass_fds=pass_fds)
        try:
            return process.wait(timeout=max(deadline - time.monotonic(), 1))
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


def _execute(run_dir: Path, request: dict, status: dict) -> None:
    """Start the provider, resume it while it owes the ledger, and record how the run ended in `status`."""
    provider, claude = request["provider"], request["provider"] == "opus"
    log, ledger = run_dir / "events.jsonl", ledger_path(run_dir)
    summarize = claude_summary if claude else codex_summary
    deadline = time.monotonic() + request["timeout_seconds"]
    prompt, resume = (run_dir / "prompt.txt").read_text(encoding="utf-8").strip(), None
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
                for attempt in range(MAX_CONTINUATIONS + 1):
                    status["continuations"] = attempt
                    with claude_token(provider) as (token_args, fds):
                        exit_code = _wait([*sandbox, *token_args, *BRIDGE, *provider_command(request, prompt, resume=resume)],
                                          run_dir, deadline, fds)
                    resume = summarize(log)["session_id"]
                    if exit_code or not resume or not output_problem(ledger):
                        break
                    prompt = (f"The task is not finished: extraction/{ledger.name} is not yet saved as a valid JSON ledger. "
                              f"Continue until it is. If something blocks you, say what it is.")
            except Cancelled:
                stopped = "cancelled"
            except subprocess.TimeoutExpired:
                stopped = "timed_out"
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # from here a cancellation could only lose the record

    summary, misuse = summarize(log), [item for items in audit_events(log).values() for item in items]
    plan, rejected = rate_limits(log) if claude else (None, None)
    message = None if claude else codex_usage_limit(run_dir)
    problem = output_problem(ledger)
    state, reason = outcome(request, summary, stopped=stopped, exit_code=exit_code, misused=bool(misuse),
                            limited=bool(rejected or message), problem=problem)
    status.update(state=state, failure_reason=reason, exit_code=exit_code, provider=summary, plan_usage=plan,
                  usage=usage(log, request["model"]), output_sha256=None if problem else sha256(ledger))
    if misuse:
        status["error"] = "; ".join(misuse)[:1000]
    if reason == "usage_limit" and rejected and rejected.get("resetsAt"):
        status["usage_limit_resets_at"] = dt.datetime.fromtimestamp(rejected["resetsAt"], dt.timezone.utc).isoformat()
    elif reason == "usage_limit":
        status["usage_limit_message"] = message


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
