#!/usr/bin/env python3
"""Prepare, launch, and monitor isolated extraction runs (Claude, Codex, and Antigravity transports)."""

from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import hashlib
import importlib.metadata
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


BASE = Path(__file__).resolve().parent
PROJECT = BASE.parents[2]
if str(BASE.parent) not in sys.path:
    sys.path.insert(0, str(BASE.parent))

import models  # noqa: E402
from ledger import spec as ledger_spec, validate as ledger_validate  # noqa: E402
from sandbox import agy_hook  # noqa: E402

HOME_HOST = Path.home()
SANDBOX_USER = os.environ.get("USER") or HOME_HOST.name or "sandbox"
SANDBOX_HOME = PurePosixPath("/home") / SANDBOX_USER
WORK = SANDBOX_HOME / "work"
RDSS_FILINGS = Path("/mnt/rdss/austin/data/sec-auction/sec_filings")
INSTRUCTION_NAME = "SEC_Deal_Ledger_Extraction_Instruction.md"
SCHEMA_NAME = "schema.json"
OUTPUT_FORMATS = ("json",)
DEFAULT_PROVIDER = models.ENGINES[models.DEFAULT_ENGINE]["provider"]
TERMINAL_STATES = frozenset(models.TERMINAL_STATES)
CODEX_BIN = Path(os.environ.get("SEC_CODEX_BIN") or shutil.which("codex") or "/missing/codex").resolve()
CODEX_RELEASE = CODEX_BIN.parent.parent
CLAUDE_BIN = Path(os.environ.get("SEC_CLAUDE_BIN") or shutil.which("claude") or "/missing/claude").resolve()
AGY_BIN = Path(os.environ.get("SEC_AGY_BIN") or shutil.which("agy") or "/missing/agy").resolve()
# A long-lived subscription token from `claude setup-token`, readable only by its owner. It reaches
# the sandboxed CLI through an inherited pipe, never argv, environment or disk. The host login's
# credentials file is never shared: a sandboxed refresh would rotate its refresh token, which the
# read-only sandbox cannot write back, and so log the host out.
CLAUDE_TOKEN_FILE = Path(os.environ.get("SEC_CLAUDE_OAUTH_TOKEN_FILE")
                         or HOME_HOST / ".config/sec-extraction/claude-oauth-token")
# The Codex login bound read-only into a run: the cockpit names each user's own login.
# Unset means the host login, ~/.codex/auth.json.
CODEX_AUTH_FILE = Path(os.environ["SEC_CODEX_AUTH_FILE"]) if os.environ.get("SEC_CODEX_AUTH_FILE") else None
# The Antigravity OAuth token copied into ephemeral sandbox state for an agy run.
# Unset means the host login, ~/.gemini/antigravity-cli/antigravity-oauth-token.
AGY_AUTH_FILE = Path(os.environ["SEC_AGY_AUTH_FILE"]) if os.environ.get("SEC_AGY_AUTH_FILE") else None
# Canonical engine/model/effort/tier registry lives in _dev/tools/models.py.
MODELS = models.MODELS
EFFORTS = models.PROVIDER_EFFORTS
allowed_efforts = models.allowed_efforts
# Claude Code settings for every Opus run. A classifier refusal fails the run instead of switching
# models; the prompt-cache lifetime stays the subscription default; and the "user hasn't heard
# from you" reminder never fires, since no one reads a sandboxed run while it works. A response may
# use the models' full 128K output: a CLI that predates a model caps it at 32K and ends the run.
CLAUDE_ENV = {
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "128000",
    "CLAUDE_CODE_PROMPT_CACHE_TTL": "1h",
    "CLAUDE_CODE_SILENT_TURN_REMINDER_TURNS": "1000000",
    # No telemetry, error reports or update checks: the sandbox reaches only the model API (below).
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}
# The sandbox has no network of its own (bwrap unshares it). Its one route out is HTTPS to the
# provider's API hosts: netbridge.py, inside, relays 127.0.0.1:PROXY_PORT to a Unix socket, where
# AllowlistProxy, outside, opens a CONNECT tunnel only to these hosts on port 443. A run therefore
# cannot reach the cockpit or another service on the host, or send data anywhere else.
# Codex's login host auth.openai.com stays out, so a sandboxed Codex cannot refresh
# the read-only login (see CODEX_TOKEN_MARGIN_HOURS). Antigravity consumer OAuth access tokens expire
# hourly, so oauth2.googleapis.com stays open while the token file is copied into ephemeral state;
# www.googleapis.com serves OAuth userinfo eligibility and aicode.googleapis.com serves the AI Code Gateway.
NETWORK_HOSTS = {
    "opus": ("api.anthropic.com",),
    "sol": ("chatgpt.com", "api.openai.com"),
    "agy": (
        "daily-cloudcode-pa.googleapis.com",
        "cloudcode-pa.googleapis.com",
        "aicode.googleapis.com",
        "oauth2.googleapis.com",
        "www.googleapis.com",
    ),
}
PROXY_PORT = 3128
PROXY_SOCKET = "/run/sec-net.sock"
NETBRIDGE = BASE / "netbridge.py"
NETBRIDGE_SANDBOX = "/opt/sec-netbridge.py"
SANDBOX_PYTHON = "/usr/bin/python3"
# Codex features switched off for every run. By default `codex exec` offers the account's
# ChatGPT app connectors (mail, GitLab, site deploys, a remote shell), web browsing, image
# generation and subagents; a sandboxed extraction gets shell commands and file patches only.
# Code mode remains available to the sandboxed model.
CODEX_DISABLED_FEATURES = (
    "apps", "plugins", "remote_plugin", "plugin_sharing", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "in_app_browser", "computer_use", "image_generation", "multi_agent",
    "goals", "sleep_tool", "tool_suggest", "view_image", "skill_search", "skill_mcp_dependency_install",
    "mentions_v2", "workspace_dependencies", "hooks", "multi_agent_v2", "memories",
)
CODEX_TOKEN_MARGIN_HOURS = 7  # longer than the longest run, so a sandboxed Codex never refreshes its login
SAFEGUARD_BLOCK = "safeguards flagged"
CODEX_USAGE_LIMIT = "hit your usage limit"
AGY_USAGE_LIMIT_MARKERS = ("quota_exhausted", "resource_exhausted", "model_quota_exhausted", "quota exceeded", "usage limit")
MAX_CONTINUATIONS = 2  # providers can end a turn with a progress report before saving the JSON ledger
CODEX_SANDBOX = PurePosixPath("/opt/codex")
CLAUDE_SANDBOX = PurePosixPath("/opt/claude")
AGY_SANDBOX = PurePosixPath("/opt/agy")
AGY_HOOK = BASE / "agy_hook.py"
AGY_HOOK_SANDBOX = "/opt/sec-agy-hook.py"
AGY_SETTINGS_SANDBOX = "/opt/sec-agy-settings.json"
AGY_ALLOWED_TOOLS = agy_hook.ALLOWED_TOOLS
AGY_SETTINGS = {
    "disableSlashCommands": True,
    "enableTerminalSandbox": False,
    "allowNonWorkspaceAccess": False,
    "artifactReviewPolicy": "always-proceed",
    "permissions": {"deny": ["read_url(*)", "execute_url(*)", "mcp(*)"]},
}
import bs4 as _bs4
PYLIB_HOST = Path(_bs4.__file__).resolve().parents[1]  # site-packages that holds beautifulsoup4
PYLIB = PurePosixPath("/opt/pylib")
REPAIR_REPORT_NAME = "mechanical_errors.json"
TIMEOUT_SECONDS = models.TIMEOUT_MINUTES_DEFAULT * 60
TIMEOUT_BOUNDS = (models.TIMEOUT_MINUTES_BOUNDS[0] * 60, models.TIMEOUT_MINUTES_BOUNDS[1] * 60)
RUNS = PROJECT / "_dev" / "runs"
# The running provider's process group and whether SIGTERM asked the worker to cancel the run.
_PROVIDER = {"pgid": None, "cancelled": False}


def _filing_roots() -> list[Path]:
    roots = [(PROJECT / "raw_filing").resolve(), (PROJECT / "_dev/cockpit/state/filings").resolve()]
    env_dir = os.environ.get("SEC_FILINGS_DIR")
    if env_dir:
        roots.append(Path(env_dir).resolve())
    if RDSS_FILINGS.exists():
        roots.append(RDSS_FILINGS.resolve())
    return roots


def allowed_filing_dir(path: Path) -> bool:
    """True when `path` resolves to raw_filing/, state/filings/<deal>/, or an RDSS/SEC_FILINGS_DIR folder."""
    resolved = path.resolve()
    ref_root = (PROJECT / "ref").resolve()
    if resolved == ref_root or ref_root in resolved.parents:
        return False
    raw_root, cockpit_root, *extra_roots = _filing_roots()
    if resolved == raw_root or resolved.parent == cockpit_root:
        return True
    return any(resolved == root or root in resolved.parents for root in extra_roots)


def allowed_filing_file(path: Path) -> bool:
    """True when the resolved filing target stays inside an allowed filing root and outside ref/."""
    resolved = path.resolve()
    ref_root = (PROJECT / "ref").resolve()
    if resolved == ref_root or ref_root in resolved.parents:
        return False
    return any(root in resolved.parents for root in _filing_roots())


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def instruction_sha256(path: Path) -> str:
    """Pin the actual guide bytes only after matching their contract to this schema."""
    data = path.read_bytes()
    if not ledger_spec.instruction_compatible(data.decode("utf-8")):
        raise SystemExit(
            f"{path} must declare Instruction {ledger_spec.INSTRUCTION_VERSION} and {ledger_spec.SCHEMA_VERSION}"
        )
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def library_versions() -> dict[str, str | None]:
    """Installed versions of the pinned libraries the extracting agent can import."""
    versions: dict[str, str | None] = {}
    for name in ("beautifulsoup4",):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def events(events_path: Path):
    """JSON objects from a provider's event log, skipping lines that are not JSON objects."""
    with events_path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event


def run_usage(events_path: Path) -> dict[str, object] | None:
    """Tokens and cost from the provider's event log; None if it reports none.

    Claude ends each invocation with one "result" event. Its usage covers that invocation, so
    usage is summed over a run and its continuations; total_cost_usd is cumulative for the
    session, so the last one is the run's cost.
    Codex reports usage per "turn.completed" event and no cost; turns are summed.
    Antigravity emits {"event": "result", "result": {"usage": ..., "num_turns": ...}}; across
    --conversation continuations, a cumulative report replaces the earlier total while separate
    invocations are summed.
    """
    totals: dict[str, float] = {}
    cost = None
    found = False
    agy_prev_total: float | None = None
    agy_prev_turns: float | None = None
    for event in events(events_path):
        if event.get("event") == "result" and isinstance(event.get("result"), dict):
            res = event["result"]
            usage = res.get("usage")
            if not isinstance(usage, dict):
                continue
            found = True
            cur_total = usage.get("total_tokens")
            cur_turns = res.get("num_turns")
            cumulative = (
                agy_prev_total is not None
                and isinstance(cur_total, (int, float))
                and cur_total >= agy_prev_total
                and isinstance(cur_turns, (int, float))
                and isinstance(agy_prev_turns, (int, float))
                and cur_turns > agy_prev_turns
            )
            if cumulative:
                totals = {k: v for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, (int, float))}
            else:
                for key, value in usage.items():
                    if key.endswith("_tokens") and isinstance(value, (int, float)):
                        totals[key] = totals.get(key, 0) + value
            if isinstance(cur_total, (int, float)):
                agy_prev_total = cur_total
            if isinstance(cur_turns, (int, float)):
                agy_prev_turns = cur_turns
            continue
        if event.get("type") not in ("result", "turn.completed"):
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            continue
        found = True
        if event["type"] == "result":
            cost = event.get("total_cost_usd")
        for key, value in usage.items():
            if key.endswith("_tokens") and isinstance(value, (int, float)):
                totals[key] = totals.get(key, 0) + value
    if not found:
        return None
    return {"tokens": totals, "cost_usd": cost}


def claude_results(events_path: Path) -> list[dict]:
    """The Claude CLI's result events, one per invocation."""
    return [event for event in events(events_path) if event.get("type") == "result"]


def agy_results(events_path: Path) -> list[dict]:
    """The Antigravity CLI's result payloads, one per invocation."""
    return [event["result"] for event in events(events_path)
            if event.get("event") == "result" and isinstance(event.get("result"), dict)]


def agy_usage_limit(run_dir: Path) -> str | None:
    """Any quota or usage-limit message from an Antigravity result event or stderr; None if absent."""
    found: list[str] = []
    if (run_dir / "events.jsonl").is_file():
        for res in agy_results(run_dir / "events.jsonl"):
            if res.get("error"):
                found.extend(_strings(res["error"]))
            if res.get("status") not in (None, "SUCCESS") and res.get("response"):
                found.extend(_strings(res["response"]))
    if (run_dir / "stderr.log").is_file():
        found += (run_dir / "stderr.log").read_text(encoding="utf-8", errors="replace").splitlines()
    for value in found:
        lower = value.lower()
        if any(marker in lower for marker in AGY_USAGE_LIMIT_MARKERS):
            return " ".join(value.split())[:300]
    return None


def count_agy_subagents(sub_info: object) -> int:
    """Count spawned Antigravity subagents from a step_update/subagent_info payload.

    Empty structures such as {"subagents": []} return 0 rather than triggering a false violation.
    """
    if not sub_info:
        return 0
    if isinstance(sub_info, list):
        return len(sub_info)
    if isinstance(sub_info, int) and not isinstance(sub_info, bool):
        return max(0, sub_info)
    if not isinstance(sub_info, dict):
        return 0
    if "step_update" in sub_info and isinstance(sub_info["step_update"], dict) and "subagents" not in sub_info and "subagent_info" not in sub_info:
        sub_info = sub_info["step_update"]
    if "subagent_info" in sub_info and "subagents" not in sub_info:
        return count_agy_subagents(sub_info["subagent_info"])
    if "subagents" in sub_info:
        subs = sub_info["subagents"]
        if isinstance(subs, (list, dict)):
            return len(subs)
        if isinstance(subs, int) and not isinstance(subs, bool):
            return max(0, subs)
        return 1 if subs else 0
    for key in ("spawned", "count"):
        val = sub_info.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return max(0, val)
    return 1 if any(bool(v) for v in sub_info.values()) else 0


NETWORK = re.compile(r"\b(curl|wget|urllib|requests\.|http\.client|socket\.|pip3? install)\b|https?://", re.I)


def audit_events(events_path: Path) -> dict[str, list[str]]:
    """Shell commands that look able to reach the network, and any web or delegation tool use."""
    found: dict[str, list[str]] = {"network_commands": [], "web_or_delegation": []}
    for event in events(events_path):
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else []
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if block.get("name") == "Bash":
                command = str((block.get("input") or {}).get("command", ""))
                if NETWORK.search(command):
                    found["network_commands"].append(command[:500])
            elif block.get("name") in ("WebFetch", "WebSearch", "Agent", "Task"):
                found["web_or_delegation"].append(str(block.get("name")))
        item = event.get("item") if event.get("type") == "item.completed" else None
        if isinstance(item, dict):
            if item.get("type") == "command_execution" and NETWORK.search(str(item.get("command", ""))):
                found["network_commands"].append(str(item.get("command"))[:500])
            elif item.get("type") in ("web_search", "collab_tool_call", "mcp_tool_call"):
                found["web_or_delegation"].append(str(item.get("type")))
        if event.get("event") == "step_update" and isinstance(event.get("step_update"), dict):
            su = event["step_update"]
            if count_agy_subagents(su.get("subagent_info")) > 0:
                found["web_or_delegation"].append("subagent_info")
            if su.get("step_type") == "tool" and su.get("state") == "DONE":
                tool_name = str(su.get("tool_name") or "")
                tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                if tool_name == "run_command" and not tool_info.get("error"):
                    command = str((tool_info.get("parameters") or {}).get("CommandLine", ""))
                    if NETWORK.search(command):
                        found["network_commands"].append(command[:500])
                elif tool_name and tool_name not in AGY_ALLOWED_TOOLS and not tool_info.get("error"):
                    found["web_or_delegation"].append(tool_name)
    return found


def agy_summary(events_path: Path) -> dict[str, object] | None:
    """What the Antigravity CLI reported about a run and its continuations; None if empty."""
    init: dict | None = None
    conversation_id: str | None = None
    served_models: list[str] = []
    results: list[dict] = []
    subagents_spawned = 0
    forbidden_tools: set[str] = set()
    denied_tools: set[str] = set()
    for event in events(events_path):
        kind = event.get("event")
        if kind == "init":
            payload = event.get("init") if isinstance(event.get("init"), dict) else {}
            if init is None:
                init = payload
                conversation_id = event.get("conversation_id")
            model = payload.get("model")
            if isinstance(model, str) and model and model not in served_models:
                served_models.append(model)
        elif kind == "step_update":
            su = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
            subagents_spawned += count_agy_subagents(su.get("subagent_info"))
            if su.get("step_type") == "tool" and su.get("state") == "DONE":
                tool_name = str(su.get("tool_name") or "")
                if tool_name and tool_name not in AGY_ALLOWED_TOOLS:
                    tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    if tool_info.get("error"):
                        denied_tools.add(tool_name)
                    else:
                        forbidden_tools.add(tool_name)
        elif kind == "result" and isinstance(event.get("result"), dict):
            results.append(event["result"])
    if init is None and not results and not forbidden_tools and not subagents_spawned:
        return None
    init = init or {}
    last = results[-1] if results else {}
    last_usage = last.get("usage") if isinstance(last.get("usage"), dict) else {}
    return {
        "init_model": init.get("model"),
        "served_models": served_models,
        "conversation_id": last.get("conversation_id") or conversation_id,
        "tools": init.get("tools"),
        "permission_mode": init.get("permission_mode"),
        "invocations": len(results),
        "status": last.get("status"),
        "error": last.get("error"),
        "num_turns": last.get("num_turns"),
        "duration_seconds": last.get("duration_seconds"),
        "thinking_tokens": last_usage.get("thinking_tokens"),
        "subagents_spawned": subagents_spawned,
        "forbidden_tools": sorted(forbidden_tools),
        "denied_tools": sorted(denied_tools),
    }


def codex_summary(events_path: Path) -> dict[str, object]:
    """Keep reported model IDs distinct from the requested --model argument."""
    served = set()
    completed = False
    for event in events(events_path):
        kind = event.get("type")
        if kind in {"turn.completed", "turn.failed"}:
            completed = kind == "turn.completed"
        # Some Codex releases omit the served model from the JSON event stream.
        if kind in {"thread.started", "turn.started", "turn.completed", "model.rerouted", "model_rerouted"}:
            name = event.get("to_model") or event.get("model")
            if isinstance(name, str) and name:
                served.add(name)
    return {"turn_completed": completed, "served_models": sorted(served)}


def codex_usage_limit(run_dir: Path) -> str | None:
    """The Codex CLI's "hit your usage limit" sentence, from an error event or stderr; None if absent.

    Only error and failed-turn events are read, so filing text echoed by a command cannot match.
    """
    found = []
    if (run_dir / "events.jsonl").is_file():
        found = [value for event in events(run_dir / "events.jsonl") if event.get("type") in ("error", "turn.failed")
                 for value in _strings(event)]
    if (run_dir / "stderr.log").is_file():
        found += (run_dir / "stderr.log").read_text(encoding="utf-8", errors="replace").splitlines()
    for value in found:
        if CODEX_USAGE_LIMIT in value.lower():
            return " ".join(value.split())[:300]
    return None


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def rate_limits(events_path: Path) -> tuple[dict | None, dict | None]:
    """The last rate-limit report in a Claude event log, and the last rejected one (plan limit hit)."""
    last = rejected = None
    for event in events(events_path):
        info = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
        if isinstance(info, dict):
            last = info
            if info.get("status") == "rejected":
                rejected = info
    return last, rejected


def claude_summary(events_path: Path) -> dict[str, object] | None:
    """What the Claude CLI reported about a run and its continuations; None if it reported nothing.

    modelUsage and duration_api_ms are cumulative for the session, like total_cost_usd.
    """
    init, results, refusal = None, [], False
    for event in events(events_path):
        if event.get("type") == "system" and event.get("subtype") == "init" and init is None:
            init = event
        elif event.get("type") == "assistant" and ((event.get("message") or {}).get("stop_reason") == "refusal"
                                                   or SAFEGUARD_BLOCK in json.dumps(event.get("message") or {})):
            refusal = True
        elif event.get("type") == "result":
            results.append(event)
            refusal = refusal or SAFEGUARD_BLOCK in str(event.get("result") or "")
    if init is None and not results and not refusal:
        return None
    init, last = init or {}, results[-1] if results else {}

    def total(field) -> int:
        return sum(field(result.get("usage") or {}) or 0 for result in results)

    return {
        "claude_code_version": init.get("claude_code_version"),
        "session_model": init.get("model"),
        "tools": init.get("tools"),
        "invocations": len(results),
        "served_models": sorted({model for result in results for model in result.get("modelUsage") or {}}),
        "subtype": last.get("subtype"),
        "is_error": last.get("is_error"),
        "stop_reason": last.get("stop_reason"),
        "stop_details": last.get("stop_details"),
        "terminal_reason": last.get("terminal_reason"),
        "api_error_status": last.get("api_error_status"),
        "refusal": refusal or any(result.get("stop_reason") == "refusal" for result in results),
        "num_turns": sum(result.get("num_turns") or 0 for result in results),
        "duration_api_ms": last.get("duration_api_ms"),
        "thinking_tokens": total(lambda usage: (usage.get("output_tokens_details") or {}).get("thinking_tokens")),
        "cache_write_1h_tokens": total(lambda usage: (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens")),
        "cache_write_5m_tokens": total(lambda usage: (usage.get("cache_creation") or {}).get("ephemeral_5m_input_tokens")),
        "permission_denials": sum(len(result.get("permission_denials") or []) for result in results),
        "subagents_spawned": sum((result.get("subagent_stats") or {}).get("spawned") or 0 for result in results),
    }


RESERVED_WORK_NAMES = frozenset({"raw_filing", "extraction", SCHEMA_NAME, REPAIR_REPORT_NAME})


def _validate_bare_filename(value: object, label: str, *, reserved: frozenset[str] = frozenset()) -> str:
    if (
        not isinstance(value, str)
        or value in ("", ".", "..")
        or "/" in value
        or "\\" in value
        or Path(value).name != value
        or PurePosixPath(value).name != value
    ):
        raise SystemExit(f"{label} must be a bare name, not a path")
    if value in reserved:
        raise SystemExit(f"{label} cannot use reserved sandbox name: {value}")
    return value


def _load_json_object(path: Path, label: str) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {label} as JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise SystemExit(f"{label} must be a JSON object")
    return doc


def check_repair_source(repair_src: Path, deal: str) -> dict:
    """Only an intact, completed first pass of this deal can enter repair."""
    if repair_src.name != f"{deal}.json" or not repair_src.is_file() or repair_src.is_symlink():
        raise SystemExit(f"expected the original first-pass output for {deal}: {repair_src}")
    folder = repair_src.parent
    if folder.name == "extraction":
        folder = folder.parent
    meta = _load_json_object(folder / "metadata.json", "first-pass metadata")
    status = _load_json_object(folder / "status.json", "first-pass status")
    validation = _load_json_object(folder / "validation.json", "first-pass output record")
    if meta.get("mode") != "extract" or meta.get("repair_depth") != 0 or meta.get("deal") != deal:
        raise SystemExit("refusing a chained repair or a first pass for another deal")
    if (status.get("state") != "completed" or status.get("failure_reason") or status.get("exit_code") != 0
            or not status.get("json_valid") or validation.get("sha256") != sha256(repair_src)):
        raise SystemExit("first pass did not complete or its output changed")
    if (meta.get("schema_version") != ledger_spec.SCHEMA_VERSION
            or validation.get("schema_version", ledger_spec.SCHEMA_VERSION) != ledger_spec.SCHEMA_VERSION
            or meta.get("schema_sha256") != ledger_spec.schema_sha256()
            or meta.get("instruction_version") != ledger_spec.INSTRUCTION_VERSION):
        raise SystemExit("first pass predates the current instruction or schema; extract again")
    return meta


def _extract_mounts(bwrap_cmd: list[str]) -> dict[str, list[dict[str, str]]]:
    ro_bind: list[dict[str, str]] = []
    bind: list[dict[str, str]] = []
    idx = 0
    while idx < len(bwrap_cmd):
        flag = bwrap_cmd[idx]
        if flag == "--ro-bind" and idx + 2 < len(bwrap_cmd):
            ro_bind.append({"source": bwrap_cmd[idx + 1], "target": bwrap_cmd[idx + 2]})
            idx += 3
        elif flag == "--bind" and idx + 2 < len(bwrap_cmd):
            bind.append({"source": bwrap_cmd[idx + 1], "target": bwrap_cmd[idx + 2]})
            idx += 3
        else:
            idx += 1
    return {"ro_bind": ro_bind, "bind": bind}


def prepare_argv(
    cell: dict,
    run_dir: Path,
    schema_file: str | Path | None = None,
    *,
    repair_from: Path | None = None,
    report_path: Path | None = None,
) -> list[str]:
    """Build exact ``run_model.py prepare`` arguments for a JSON cell (extract or 1-pass repair)."""
    inst_name = cell.get("instruction_name", INSTRUCTION_NAME)
    argv = [
        "prepare",
        "--provider", cell["provider"],
        "--run-dir", str(run_dir),
        "--deal", cell["deal"],
        "--filing", cell["filing"],
        "--output-format", "json",
        "--model", cell["model"],
        "--effort", cell["effort"],
        "--timeout-minutes", str(cell["timeout_minutes"]),
        "--instruction", str(Path(cell["instruction_path"]).resolve()),
    ]
    if inst_name != INSTRUCTION_NAME:
        argv += ["--instruction-name", inst_name]
    if cell.get("date_filed"):
        argv += ["--date-filed", cell["date_filed"]]
    if schema_file:
        argv += ["--schema-file", str(Path(schema_file).resolve())]
    if cell["provider"] == "sol":
        argv += ["--service-tier", cell.get("service_tier") or "standard"]
    if cell.get("filing_dir") and Path(cell["filing_dir"]).resolve() != (PROJECT / "raw_filing").resolve():
        argv += ["--filing-dir", str(Path(cell["filing_dir"]).resolve())]
    if repair_from is not None:
        argv += ["--repair-from", str(repair_from.absolute())]
    if report_path is not None:
        argv += ["--report", str(report_path.resolve())]
    return argv


def prepare(args: argparse.Namespace) -> None:
    repair_from = getattr(args, "repair_from", None)
    report_arg = getattr(args, "report", None)
    schema_arg = getattr(args, "schema_file", None)
    dry_run = bool(getattr(args, "dry_run", False))

    if bool(repair_from) != bool(report_arg):
        raise SystemExit("--repair-from and --report must be supplied together")

    output_format = getattr(args, "output_format", "json") or "json"
    if output_format not in OUTPUT_FORMATS:
        raise SystemExit(f"--output-format must be one of {', '.join(OUTPUT_FORMATS)}")

    _validate_bare_filename(args.filing, "--filing")
    _validate_bare_filename(args.deal, "--deal")
    instruction_name = getattr(args, "instruction_name", None) or INSTRUCTION_NAME
    _validate_bare_filename(instruction_name, "--instruction-name", reserved=RESERVED_WORK_NAMES)

    repair_src: Path | None = None
    if repair_from:
        repair_src = Path(repair_from).absolute()
        pass1 = check_repair_source(repair_src, args.deal)
        report_src = Path(report_arg).resolve()
        if not report_src.is_file():
            raise SystemExit(f"mechanical errors report is missing: {report_src}")
        parsed_report = _load_json_object(report_src, "mechanical errors report")

    schema_src: Path | None = None
    if schema_arg:
        schema_src = Path(schema_arg).resolve()
        if not schema_src.is_file():
            raise SystemExit(f"schema file is missing: {schema_src}")
        if sha256(schema_src) != ledger_spec.schema_sha256():
            raise SystemExit(f"schema file differs from the current {ledger_spec.SCHEMA_VERSION} schema")

    model = args.model or models.default_model(args.provider)
    if model not in MODELS[args.provider]:
        raise SystemExit(f"Unknown model for {args.provider}: {model}")
    effort = args.effort or models.default_effort(args.provider, model)
    efforts = allowed_efforts(args.provider, model)
    if effort not in efforts:
        raise SystemExit(f"{args.provider} runs one of {', '.join(MODELS[args.provider])} "
                         f"(effort {', '.join(efforts)} for {model})")
    try:
        service_tier = models.normalize_service_tier(args.provider, getattr(args, "service_tier", None))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    timeout = TIMEOUT_SECONDS if args.timeout_minutes is None else args.timeout_minutes * 60
    if not TIMEOUT_BOUNDS[0] <= timeout <= TIMEOUT_BOUNDS[1]:
        raise SystemExit("--timeout-minutes must be between 10 and 360")
    run_dir = Path(args.run_dir).resolve()
    if run_dir.exists() and any(run_dir.iterdir()):
        raise SystemExit(f"refusing to overwrite non-empty run directory: {run_dir}")

    if args.instruction:
        instruction_src = Path(args.instruction).resolve()
        instruction_source = str(instruction_src)
    else:
        instruction_src = PROJECT / INSTRUCTION_NAME
        instruction_source = "working instruction"

    filing_dir_input = Path(args.filing_dir) if args.filing_dir else (PROJECT / "raw_filing")
    if not allowed_filing_dir(filing_dir_input):
        raise SystemExit("--filing-dir must be raw_filing/, a deal folder in _dev/cockpit/state/filings/, or an RDSS/SEC_FILINGS_DIR folder")
    filing_src = filing_dir_input.resolve() / args.filing
    if filing_src.parent.parent in _filing_roots() and filing_src.parent.name != args.deal:
        raise SystemExit(f"The filing folder identifies {filing_src.parent.name}. The assignment is for {args.deal}.")
    if not instruction_src.is_file() or not filing_src.is_file():
        raise SystemExit("instruction or filing source is missing")
    if not allowed_filing_file(filing_src):
        raise SystemExit("filing symlink target is outside allowed filing directories")
    filing_sha = sha256(filing_src)
    try:
        date_filed = ledger_validate.assigned_filing_date(filing_src, args.date_filed, deal=args.deal, sha256=filing_sha)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    guide_hash = instruction_sha256(instruction_src)
    if repair_src:
        if (pass1.get("filing_sha256") != filing_sha or pass1.get("date_filed") != date_filed
                or pass1.get("instruction_sha256") != guide_hash
                or pass1.get("provider") != args.provider or pass1.get("model") != model):
            raise SystemExit("repair must use the first pass filing, instruction and model")
        actual_report = ledger_validate.validate_file(
            repair_src, filing_path=filing_src, date_filed=date_filed
        ).to_mechanical_errors_dict()
        if not actual_report["errors"] or parsed_report.keys() != actual_report.keys() or any(
            parsed_report.get(key) != value for key, value in actual_report.items() if key not in ("input_path", "filing_path")
        ):
            raise SystemExit("the report does not identify this ledger's current mechanical errors")

    mode = "repair" if repair_from else "extract"
    expected_output = f"{args.deal}.json"
    pre_repair_name = f"{args.deal}.pre_repair.json" if mode == "repair" else None
    report_name = REPAIR_REPORT_NAME if mode == "repair" else None

    if mode == "repair":
        prompt = (
            f"extraction/{pre_repair_name} is a Pass 1 JSON ledger for the filing in raw_filing/, made by following "
            f"{instruction_name} and {SCHEMA_NAME} in this folder. {REPAIR_REPORT_NAME} lists the mechanical validation "
            f"errors found in it. Read {instruction_name}, {SCHEMA_NAME}, and {REPAIR_REPORT_NAME}, then fix only "
            f"the reported mechanical errors against the filing without altering unrelated economic facts or "
            f"discarding valid evidence. Save the repaired JSON ledger to extraction/{expected_output} and leave "
            f"extraction/{pre_repair_name} untouched. Work only from {instruction_name}, {SCHEMA_NAME}, the filing, "
            f"extraction/{pre_repair_name}, and {REPAIR_REPORT_NAME}."
        )
    else:
        prompt = (
            f"Read {instruction_name} and {SCHEMA_NAME} in this folder and follow them strictly. "
            f"Extract the deal whose filing is in raw_filing/ and save the finished JSON ledger "
            f"in extraction/ as {expected_output} conforming strictly to {SCHEMA_NAME}. "
            f"Work only from this instruction, {SCHEMA_NAME}, and this filing."
        )
    if date_filed:
        prompt += f" The assigned SEC filing date is {date_filed}."

    if dry_run:
        inst_hash_path = instruction_src
        filing_hash_path = filing_src
        if schema_src:
            schema_sha = sha256(schema_src)
            schema_source = str(schema_src)
        else:
            schema_sha = ledger_spec.schema_sha256()
            schema_source = "canonical ledger.spec"
        pre_repair_hash_path = repair_src
        report_hash_path = Path(report_arg).resolve() if report_arg else None
    else:
        input_dir = run_dir / "input"
        raw_dir = input_dir / "raw_filing"
        output_dir = run_dir / "extraction"
        raw_dir.mkdir(parents=True)
        output_dir.mkdir()
        shutil.copy2(instruction_src, input_dir / instruction_name)
        shutil.copy2(filing_src, raw_dir / args.filing)
        staged_schema = input_dir / SCHEMA_NAME
        if schema_src:
            shutil.copy2(schema_src, staged_schema)
            schema_source = str(schema_src)
        else:
            ledger_spec.write_schema_file(staged_schema)
            schema_source = "canonical ledger.spec"
        schema_sha = sha256(staged_schema)
        if repair_src and pre_repair_name:
            # 1-pass bounded mechanical repair: preserve Pass 1 JSON untouched alongside repaired output.
            pre_repair_dst = output_dir / pre_repair_name
            if pre_repair_dst.exists():
                raise SystemExit(f"refusing to overwrite existing pre-repair backup: {pre_repair_dst}")
            shutil.copy2(repair_src, pre_repair_dst)
            shutil.copy2(report_arg, input_dir / REPAIR_REPORT_NAME)
        (run_dir / "prompt.txt").write_text(prompt + "\n", encoding="utf-8", newline="\n")
        inst_hash_path = input_dir / instruction_name
        filing_hash_path = raw_dir / args.filing
        pre_repair_hash_path = output_dir / pre_repair_name if pre_repair_name else None
        report_hash_path = input_dir / report_name if report_name else None

    if schema_sha != ledger_spec.schema_sha256() or sha256(inst_hash_path) != guide_hash:
        raise SystemExit("schema or instruction changed during preparation")
    pre_repair_hash = sha256(pre_repair_hash_path) if pre_repair_hash_path else None
    if sha256(filing_hash_path) != filing_sha or (repair_src and pre_repair_hash != sha256(repair_src)):
        raise SystemExit("first-pass output or filing changed during preparation")
    metadata = {
        "prepared_at": now_iso(),
        "provider": args.provider,
        "deal": args.deal,
        "filing_name": args.filing,
        "date_filed": date_filed,
        "output_format": output_format,
        "instruction_name": instruction_name,
        "instruction_version": ledger_spec.INSTRUCTION_VERSION,
        "instruction_sha256": guide_hash,
        "instruction_source": instruction_source,
        "schema_name": SCHEMA_NAME,
        "schema_version": ledger_spec.SCHEMA_VERSION,
        "schema_sha256": schema_sha,
        "schema_source": schema_source,
        "filing_sha256": filing_sha,
        "prompt_sha256": hashlib.sha256((prompt + "\n").encode()).hexdigest(),
        "expected_output": expected_output,
        "mode": mode,
        "repair_depth": 1 if mode == "repair" else 0,
        "repaired_from_sha256": pre_repair_hash,
        "repaired_from_source": str(repair_src) if repair_src else None,
        "pre_repair_output": pre_repair_name,
        "pre_repair_sha256": pre_repair_hash,
        "report_name": report_name,
        "report_sha256": sha256(report_hash_path) if report_hash_path else None,
        "model": model,
        "effort": effort,
        "service_tier": service_tier,
        "timeout_seconds": timeout,
        "runner_sha256": sha256(Path(__file__)),
        "python_version": sys.version,
        "library_versions": library_versions(),
        "sandbox": ("bubblewrap fresh home/state/tmp; no network except HTTPS to the provider's API hosts "
                    "through an allowlist proxy; one instruction; one schema; one filing; one output directory"),
    }
    if dry_run:
        ro_mounts = [
            {"source": str(instruction_src), "target": str(WORK / instruction_name)},
            {"source": str(schema_src) if schema_src else "<canonical ledger.spec>", "target": str(WORK / SCHEMA_NAME)},
            {"source": str(filing_src), "target": str(WORK / "raw_filing" / args.filing)},
        ]
        if report_name and report_hash_path:
            ro_mounts.append({"source": str(report_hash_path), "target": str(WORK / report_name)})
        if pre_repair_name and repair_src:
            ro_mounts.append({"source": str(repair_src), "target": str(WORK / "extraction" / pre_repair_name)})
        print(json.dumps({
            "dry_run": True,
            "action": "prepare",
            "executed": False,
            "run_dir": str(run_dir),
            "metadata": metadata,
            "mounts": {
                "ro_bind": ro_mounts,
                "bind": [{"source": str(run_dir / "extraction"), "target": str(WORK / "extraction")}],
            },
            "planned_provider_argv": provider_command(run_dir, args.provider, metadata, prompt=prompt),
        }, sort_keys=True))
        return
    write_json(run_dir / "metadata.json", metadata)
    print(json.dumps(metadata, sort_keys=True))


def sandbox_base(scratch: Path) -> list[str]:
    """Isolated home and network, without any credentials, deal files or output mounts."""
    for name in ("home", "tmp"):
        (scratch / name).mkdir(parents=True, exist_ok=True)
    h = str(SANDBOX_HOME)
    work = str(WORK)

    command = [
        "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/sbin", "/sbin",
        "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64",
        "--ro-bind", "/etc/ssl", "/etc/ssl",
        "--ro-bind", "/etc/resolv.conf", "/etc/resolv.conf",
        "--ro-bind", "/etc/hosts", "/etc/hosts",
        "--ro-bind", "/etc/nsswitch.conf", "/etc/nsswitch.conf",
        "--ro-bind", "/etc/alternatives", "/etc/alternatives",
        "--ro-bind", "/etc/passwd", "/etc/passwd",
        "--ro-bind", "/etc/group", "/etc/group",
        "--ro-bind", "/etc/localtime", "/etc/localtime",
        "--proc", "/proc", "--dev", "/dev", "--bind", str(scratch / "tmp"), "/tmp", "--tmpfs", "/run",
        "--dir", "/home", "--bind", str(scratch / "home"), h,
        "--dir", work,
        "--setenv", "HOME", h,
        "--setenv", "USER", SANDBOX_USER,
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "TMPDIR", "/tmp",
        "--ro-bind", str(PYLIB_HOST), str(PYLIB),
        "--setenv", "PYTHONPATH", str(PYLIB),
        "--ro-bind", str(NETBRIDGE), NETBRIDGE_SANDBOX,
        "--bind", str(scratch / "net.sock"), PROXY_SOCKET,
    ]
    proxy = f"http://127.0.0.1:{PROXY_PORT}"
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        command += ["--setenv", name, proxy]
    for name in ("NO_PROXY", "no_proxy"):
        command += ["--setenv", name, "127.0.0.1,localhost,::1"]
    for certs in ["/etc/ca-certificates", "/etc/pki", "/etc/crypto-policies"]:  # Debian and Red Hat layouts
        if Path(certs).exists():
            command += ["--ro-bind", certs, certs]
    command += ["--setenv", "PATH", "/usr/bin:/bin"]
    return command


def codex_mounts(state: Path, auth: Path) -> list[str]:
    return [
        "--dir", str(SANDBOX_HOME / ".codex"),
        "--bind", str(state), str(SANDBOX_HOME / ".codex"),
        "--ro-bind", str(CODEX_RELEASE), str(CODEX_SANDBOX),
        "--ro-bind", str(auth), str(SANDBOX_HOME / ".codex/auth.json"),
        "--setenv", "CODEX_HOME", str(SANDBOX_HOME / ".codex"),
    ]


def bwrap_base(run_dir: Path, provider: str, state: Path, scratch: Path) -> list[str]:
    """Blind extraction mounts. Only a repair adds its original output and error report."""
    metadata = prepared_metadata(run_dir, provider)
    instruction_name = metadata["instruction_name"]
    instruction = run_dir / "input" / instruction_name
    filings = list((run_dir / "input" / "raw_filing").glob("*"))
    if len(filings) != 1:
        raise SystemExit(f"expected exactly one filing in {run_dir}")
    filing = filings[0]
    output = run_dir / "extraction"
    command = sandbox_base(scratch) + [
        "--dir", str(WORK / "raw_filing"),
        "--dir", str(WORK / "extraction"),
        "--ro-bind", str(instruction), str(WORK / instruction_name),
        "--ro-bind", str(filing), str(WORK / "raw_filing" / filing.name),
        "--bind", str(output), str(WORK / "extraction"),
    ]

    schema_name = metadata.get("schema_name")
    if schema_name:
        schema_path = run_dir / "input" / schema_name
        if not schema_path.is_file():
            raise SystemExit(f"staged schema file is missing: {schema_path}")
        command += ["--ro-bind", str(schema_path), str(WORK / schema_name)]

    mode = metadata.get("mode", "extract")
    if mode == "repair":
        report_name = metadata.get("report_name") or REPAIR_REPORT_NAME
        report = run_dir / "input" / report_name
        if not report.is_file():
            raise SystemExit(f"mechanical errors report is missing: {report}")
        command += ["--ro-bind", str(report), str(WORK / report_name)]
        pre_repair_name = metadata.get("pre_repair_output")
        pre_repair = run_dir / "extraction" / pre_repair_name if pre_repair_name else None
        if not pre_repair or not pre_repair.is_file():
            raise SystemExit(f"pre-repair JSON backup is missing: {pre_repair}")
        # Overmount Pass 1 JSON read-only inside {work}/extraction so the sandbox cannot modify or unlink it.
        command += ["--ro-bind", str(pre_repair), str(WORK / "extraction" / pre_repair_name)]

    if provider == "sol":
        command += codex_mounts(state, codex_auth_file())
    elif provider == "agy":
        hooks_cfg = {
            "sec-extraction-isolation": {
                "PreToolUse": [{
                    "matcher": "*",
                    "hooks": [{
                        "type": "command",
                        "command": f"{SANDBOX_PYTHON} -I -S {AGY_HOOK_SANDBOX}",
                        "timeout": 10,
                    }],
                }]
            }
        }
        settings_cfg = {**AGY_SETTINGS, "trustedWorkspaces": [str(WORK)]}
        (scratch / "agy-hooks.json").write_text(json.dumps(hooks_cfg, indent=2) + "\n", encoding="utf-8", newline="\n")
        (scratch / "agy-settings.json").write_text(json.dumps(settings_cfg, indent=2) + "\n", encoding="utf-8", newline="\n")
        command += [
            "--ro-bind", str(AGY_BIN), str(AGY_SANDBOX),
            "--ro-bind", str(AGY_HOOK), AGY_HOOK_SANDBOX,
            "--ro-bind", str(scratch / "agy-settings.json"), AGY_SETTINGS_SANDBOX,
            "--dir", str(SANDBOX_HOME / ".gemini"),
            "--dir", str(SANDBOX_HOME / ".gemini/config"),
            "--ro-bind", str(scratch / "agy-hooks.json"), str(SANDBOX_HOME / ".gemini/config/hooks.json"),
            "--dir", str(SANDBOX_HOME / ".gemini/antigravity-cli"),
            "--bind", str(state), str(SANDBOX_HOME / ".gemini/antigravity-cli"),
        ]
    else:
        command += [
            "--ro-bind", str(CLAUDE_BIN), str(CLAUDE_SANDBOX),
            "--bind", str(state), str(SANDBOX_HOME / ".claude"),
        ]
        for name, value in CLAUDE_ENV.items():
            command += ["--setenv", name, value]
    command += ["--chdir", str(WORK)]
    return command


def _relay(source: socket.socket, sink: socket.socket) -> None:
    """Copy bytes one way until the source closes, then pass the close on."""
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass
    with contextlib.suppress(OSError):
        sink.shutdown(socket.SHUT_WR)


class AllowlistProxy:
    """Outside the sandbox: HTTPS CONNECT tunnels to the provider's API hosts on port 443, and nothing else.

    It listens on a Unix socket that only the sandbox's netbridge.py reaches. Each request, allowed
    or refused, is logged to network.jsonl in the run directory.
    """

    def __init__(self, path: Path, hosts: tuple[str, ...], log: Path):
        self.hosts, self.log, self.lock = frozenset(hosts), log, threading.Lock()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(64)
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.server.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self.server.close()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _record(self, request: str, allowed: bool) -> None:
        with self.lock, self.log.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps({"at": now_iso(), "request": request[:200], "allowed": allowed}) + "\n")

    def _refuse(self, client: socket.socket, status: bytes) -> None:
        with contextlib.suppress(OSError):
            client.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    def _serve(self, client: socket.socket) -> None:
        with client:
            client.settimeout(30)
            head = b""
            try:
                while b"\r\n\r\n" not in head and len(head) < 8192:
                    data = client.recv(4096)
                    if not data:
                        return
                    head += data
            except OSError:
                return
            header, _, rest = head.partition(b"\r\n\r\n")
            line = header.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split()
            host, _, port = parts[1].rpartition(":") if len(parts) == 3 else ("", "", "")
            allowed = parts[0] == "CONNECT" and port == "443" and host.lower() in self.hosts if parts else False
            self._record(line, allowed)
            if not allowed:
                return self._refuse(client, b"403 Forbidden")
            try:
                upstream = socket.create_connection((host, 443), timeout=30)
            except OSError:
                return self._refuse(client, b"502 Bad Gateway")
            with upstream:
                client.settimeout(None)
                upstream.settimeout(None)
                try:
                    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    if rest:
                        upstream.sendall(rest)
                except OSError:
                    return
                back = threading.Thread(target=_relay, args=(upstream, client), daemon=True)
                back.start()
                _relay(client, upstream)
                back.join()


def provider_command(run_dir: Path, provider: str, metadata: dict,
                     prompt: str | None = None, resume: str | None = None, *, output_schema: str | None = None) -> list[str]:
    """The provider's argv, built from the verified prepared model and effort.

    A continuation resumes the Claude or Antigravity session with a new prompt; the session lives
    in the temporary provider state, so it is deleted with it.
    """
    prompt = prompt or (run_dir / "prompt.txt").read_text(encoding="utf-8").strip()
    model, effort = metadata["model"], metadata["effort"]
    if provider == "sol":
        codex = CODEX_SANDBOX / "bin/codex"
        disabled = [part for feature in CODEX_DISABLED_FEATURES for part in ("--disable", feature)]
        tier = metadata.get("service_tier")
        fast = ["-c", f'service_tier="{tier}"', "--enable", "fast_mode"] if tier else []
        return [
            str(codex), "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
            "--json", "--color", "never", "--model", model,
            "-c", f'model_reasoning_effort="{effort}"', "-c", 'web_search="disabled"', *fast, *disabled,
            *(["--output-schema", output_schema] if output_schema else []), "-C", str(WORK), prompt,
        ]
    if provider == "agy":
        model_slug = f"{model}-{effort}"
        command = [
            str(AGY_SANDBOX), f"--print={prompt}", "--output-format", "stream-json",
            "--model", model_slug, "--disable-slash-commands",
            "--dangerously-skip-permissions", "--settings", AGY_SETTINGS_SANDBOX,
        ]
        if resume:
            command += ["--conversation", resume]
        return command
    command = [
        str(CLAUDE_SANDBOX), "--print", "--output-format", "stream-json", "--verbose",
        "--model", model, "--effort", effort, "--safe-mode",
        "--disable-slash-commands", "--no-chrome", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{}}', "--tools", "Bash,Read,Write", "--allowedTools", "Bash,Read,Write",
        "--disallowedTools", "WebFetch,WebSearch,Agent", "--dangerously-skip-permissions",
    ]
    if resume:
        command += ["--resume", resume]
    return command + [prompt]


def unfinished(run_dir: Path, metadata: dict) -> bool:
    """Whether a run still owes its valid JSON ledger (and untouched pre-repair backup on repair)."""
    validation = validate_json_output(run_dir)
    if not validation.get("valid_json"):
        return True
    if metadata.get("mode", "extract") == "repair" and not validation.get("pre_repair_intact"):
        return True
    return False


def continuation_prompt(metadata: dict) -> str:
    mode = metadata.get("mode", "extract")
    label = "repaired JSON ledger" if mode == "repair" else "finished JSON ledger"
    owed = f"extraction/{metadata['expected_output']} is not yet saved as a valid {label}. Continue until it is."
    return f"The task is not finished: {owed} If something blocks you, say what it is."


def validate_json_output(run_dir: Path) -> dict[str, object]:
    metadata = json.loads((run_dir / "metadata.json").read_text(encoding="utf-8"))
    target = run_dir / "extraction" / metadata["expected_output"]
    result: dict[str, object] = {
        "output_format": "json",
        "path": str(target),
        "exists": target.is_file() and not target.is_symlink(),
    }
    if metadata.get("mode") == "repair":
        pre_name = metadata.get("pre_repair_output")
        pre_path = run_dir / "extraction" / pre_name if isinstance(pre_name, str) and pre_name else None
        pre_exists = bool(pre_path and pre_path.is_file() and not pre_path.is_symlink())
        pre_intact = bool(pre_exists and pre_path is not None and sha256(pre_path) == metadata.get("pre_repair_sha256"))
        result["pre_repair_exists"] = pre_exists
        result["pre_repair_intact"] = pre_intact
    if not result["exists"]:
        result["valid_json"] = False
        result["error"] = "expected json output missing"
        return result
    try:
        raw = target.read_text(encoding="utf-8")
        result["bytes"] = target.stat().st_size
        result["sha256"] = sha256(target)
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            result["valid_json"] = False
            result["error"] = f"expected JSON object, got {type(parsed).__name__}"
        else:
            result["valid_json"] = True
            result["top_level_keys"] = sorted(parsed.keys())
            if isinstance(parsed.get("schema_version"), str):
                result["schema_version"] = parsed["schema_version"]
    except (OSError, UnicodeDecodeError, ValueError) as exc:  # validation evidence, not repair
        result["valid_json"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def validate_output(run_dir: Path) -> dict[str, object]:
    return validate_json_output(run_dir)


@contextlib.contextmanager
def claude_token(provider: str):
    """Sandbox arguments and inherited descriptors that hand the Claude CLI its OAuth token."""
    if provider != "opus":
        yield [], ()
        return
    read, write = os.pipe()
    try:
        os.write(write, CLAUDE_TOKEN_FILE.read_bytes().strip())  # far below the pipe buffer
        os.close(write)
        yield ["--setenv", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", str(read)], (read,)
    finally:
        os.close(read)


def codex_auth_file() -> Path:
    return CODEX_AUTH_FILE or HOME_HOST / ".codex/auth.json"


def agy_auth_file() -> Path:
    return AGY_AUTH_FILE or HOME_HOST / ".gemini/antigravity-cli/antigravity-oauth-token"


def agy_auth_valid(auth: Path) -> bool:
    """True when `auth` is a readable Antigravity OAuth token JSON holding an access or refresh token."""
    try:
        doc = json.loads(auth.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    token = doc.get("token") if isinstance(doc, dict) else None
    if not isinstance(token, dict):
        return False
    return any(isinstance(token.get(k), str) and token[k].strip() for k in ("refresh_token", "access_token"))


def codex_token_hours_left(auth: Path) -> float | None:
    """Hours until the host Codex login's access token expires; None if it has no readable expiry."""
    try:
        payload = json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return (claims["exp"] - time.time()) / 3600
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None


def preflight(provider: str, *, codex_login: Path | None = None) -> Path:
    if not shutil.which("bwrap"):
        raise SystemExit("bubblewrap (bwrap) is required")
    if not Path(SANDBOX_PYTHON).is_file():
        raise SystemExit(f"{SANDBOX_PYTHON} is required: it runs the sandbox's network bridge")
    binary = CODEX_BIN if provider == "sol" else AGY_BIN if provider == "agy" else CLAUDE_BIN
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit(f"provider executable not found: {binary}; set SEC_CODEX_BIN, SEC_CLAUDE_BIN, or SEC_AGY_BIN")
    if provider == "sol" and (binary.parent.name != "bin" or binary.name != "codex" or CODEX_RELEASE == CODEX_RELEASE.parent):
        raise SystemExit("SEC_CODEX_BIN must resolve to a standalone release's bin/codex")
    if provider == "opus":
        if not CLAUDE_TOKEN_FILE.is_file():
            raise SystemExit(f"no Claude token for the sandbox: run `claude setup-token` and save the token "
                             f"to {CLAUDE_TOKEN_FILE} (chmod 600), or set SEC_CLAUDE_OAUTH_TOKEN_FILE")
        if CLAUDE_TOKEN_FILE.stat().st_mode & 0o077:
            raise SystemExit(f"{CLAUDE_TOKEN_FILE} must be readable by its owner only (chmod 600)")
        return binary
    if provider == "agy":
        if not AGY_HOOK.is_file():
            raise SystemExit(f"Antigravity isolation hook missing: {AGY_HOOK}")
        credential = agy_auth_file()
        if not credential.is_file():
            raise SystemExit(f"Antigravity credential file is missing: {credential}; sign in with `agy` or set SEC_AGY_AUTH_FILE")
        if AGY_AUTH_FILE is not None and (credential.stat().st_mode & 0o077):
            raise SystemExit(f"{credential} must be readable by its owner only (chmod 600)")
        if not agy_auth_valid(credential):
            raise SystemExit(f"Antigravity credential is invalid or incomplete: {credential}")
        return binary
    credential = codex_login if codex_login is not None else codex_auth_file()
    if not credential.is_file():
        raise SystemExit(f"provider authentication file is missing: {credential}")
    # The Codex login is bound read-only. A sandboxed refresh would rotate its refresh token and
    # log the host out, so a run starts only while the access token outlasts any run.
    hours = codex_token_hours_left(credential)
    if hours is not None and hours < CODEX_TOKEN_MARGIN_HOURS:
        raise SystemExit(f"the Codex login {credential} expires in {hours:.1f} h; renew it outside the sandbox "
                         f"(codex login, or a call with its CODEX_HOME) so a sandboxed run never has to")
    return binary


def prepared_metadata(run_dir: Path, provider: str, *, before_launch: bool = False) -> dict:
    """Verify the prepared bytes before launch and again inside the worker."""
    path = run_dir / "metadata.json"
    if not path.is_file():
        raise SystemExit(f"run is not prepared: {run_dir}")
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read prepared metadata: {exc}") from exc
    if not isinstance(metadata, dict):
        raise SystemExit("prepared metadata must be a JSON object")
    if metadata.get("provider") != provider:
        raise SystemExit(f"prepared provider is {metadata.get('provider')}, not {provider}")
    if (metadata.get("schema_name") != SCHEMA_NAME
            or metadata.get("schema_version") != ledger_spec.SCHEMA_VERSION
            or metadata.get("schema_sha256") != ledger_spec.schema_sha256()
            or metadata.get("instruction_version") != ledger_spec.INSTRUCTION_VERSION
            or metadata.get("runner_sha256") != sha256(Path(__file__))):
        raise SystemExit("prepared inputs use another schema, guide revision or runner; prepare a new run")
    output_format = metadata.get("output_format")
    if output_format not in OUTPUT_FORMATS:
        raise SystemExit(f"unknown prepared output_format: {output_format}")
    instruction_name = _validate_bare_filename(
        metadata.get("instruction_name"), "prepared instruction_name", reserved=RESERVED_WORK_NAMES
    )
    model = metadata.get("model")
    efforts = allowed_efforts(provider, model) if model in MODELS[provider] else EFFORTS[provider]
    if model not in MODELS[provider] or metadata.get("effort") not in efforts:
        raise SystemExit("prepared model or effort is not allowed for this provider; prepare a new run directory")
    tier = metadata.get("service_tier")
    if tier not in (None, "priority") or (provider != "sol" and tier is not None):
        raise SystemExit("prepared service tier is not allowed for this provider; prepare a new run directory")
    timeout = metadata.get("timeout_seconds")
    if type(timeout) is not int or not TIMEOUT_BOUNDS[0] <= timeout <= TIMEOUT_BOUNDS[1]:
        raise SystemExit("prepared timeout_seconds is missing or out of range; prepare a new run directory")
    for key in ("deal", "filing_name", "expected_output"):
        _validate_bare_filename(metadata.get(key), f"prepared {key}")
    if metadata["expected_output"] != f"{metadata['deal']}.json":
        raise SystemExit("prepared output belongs to a different deal")
    mode = metadata.get("mode")
    if mode not in ("extract", "repair"):
        raise SystemExit(f"unknown prepared mode: {mode}")
    repair_depth = metadata.get("repair_depth")
    expected_depth = 1 if mode == "repair" else 0
    if type(repair_depth) is not int or repair_depth != expected_depth:
        raise SystemExit(f"prepared repair_depth {repair_depth!r} is invalid for mode {mode!r} (max 1)")
    filing = run_dir / "input" / "raw_filing" / metadata["filing_name"]
    if not filing.parent.is_dir() or list(filing.parent.iterdir()) != [filing]:
        raise SystemExit(f"expected exactly the recorded filing in {filing.parent}")
    try:
        date_filed = ledger_validate.assigned_filing_date(filing, metadata.get("date_filed"), deal=metadata["deal"])
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if date_filed != metadata.get("date_filed"):
        raise SystemExit("the prepared assignment lacks its SEC filing date")
    inputs = [
        ("instruction_sha256", run_dir / "input" / instruction_name),
        ("schema_sha256", run_dir / "input" / SCHEMA_NAME),
        ("filing_sha256", filing),
        ("prompt_sha256", run_dir / "prompt.txt"),
    ]
    if metadata.get("instruction_source") == "working instruction":
        inputs.append(("instruction_sha256", PROJECT / INSTRUCTION_NAME))
    if mode == "repair":
        report_name = _validate_bare_filename(metadata.get("report_name", REPAIR_REPORT_NAME), "prepared report_name")
        pre_repair_name = _validate_bare_filename(metadata.get("pre_repair_output"), "prepared pre_repair_output")
        if pre_repair_name != f"{metadata['deal']}.pre_repair.json" or report_name != REPAIR_REPORT_NAME:
            raise SystemExit("prepared repair inputs belong to a different request")
        if metadata.get("pre_repair_sha256") != metadata.get("repaired_from_sha256"):
            raise SystemExit("prepared pre_repair_sha256 disagrees with repaired_from_sha256")
        inputs += [
            ("pre_repair_sha256", run_dir / "extraction" / pre_repair_name),
            ("report_sha256", run_dir / "input" / report_name),
        ]
    outputs = run_dir / "extraction"
    if outputs.is_symlink() or not outputs.is_dir():
        raise SystemExit("the prepared output folder is missing or is a symbolic link")
    if before_launch:
        allowed = {metadata["pre_repair_output"]} if mode == "repair" else set()
        if {p.name for p in outputs.iterdir()} != allowed:
            raise SystemExit("the output folder contains prior work; prepare a fresh run")
    for key, source in inputs:
        if not metadata.get(key):
            raise SystemExit(f"prepared metadata lacks {key}; prepare a new run directory")
        if source.is_symlink():
            raise SystemExit(f"prepared input is a symbolic link: {source}")
        try:
            actual = instruction_sha256(source) if key == "instruction_sha256" else sha256(source)
        except OSError as exc:
            raise SystemExit(f"cannot read prepared input {source}: {exc}") from exc
        if actual != metadata[key]:
            raise SystemExit(f"prepared input hash mismatch: {source}; prepare a new run directory")
    return metadata


def verify_pass(run_dir: Path, expected: dict, *, completed: bool = False) -> dict:
    """Compare a prepared or completed run with its dispatch request, including after a restart."""
    provider = expected["provider"]
    try:
        meta = prepared_metadata(run_dir, provider)
        changed = [key for key, value in expected.items() if meta.get(key) != value]
        if changed:
            raise ValueError(f"Run differs from its request ({', '.join(changed)}).")
        if completed:
            status = _load_json_object(run_dir / "status.json", "run status")
            if (status.get("state") != "completed" or status.get("failure_reason")
                    or status.get("exit_code") != 0 or not status.get("json_valid")):
                raise ValueError("Run did not finish successfully.")
            if not models.served_model_matches(provider, meta["model"], meta["effort"], status.get("provider")):
                raise ValueError("Provider evidence differs from the assigned model.")
            command = _load_json_object(run_dir / "command.json", "command")
            if (command.get("provider_argv") != provider_command(run_dir, provider, meta)
                    or command.get("runner_sha256") != meta["runner_sha256"]):
                raise ValueError("Run command differs from the prepared request.")
            output = _load_json_object(run_dir / "validation.json", "run output record")
            path = run_dir / "extraction" / meta["expected_output"]
            if path.is_symlink() or not path.is_file() or output.get("sha256") != sha256(path):
                raise ValueError("The output changed after the run finished.")
            if not (run_dir / "events.jsonl").stat().st_size:
                raise ValueError("The run has no provider log.")
        return meta
    except (SystemExit, OSError) as exc:
        raise ValueError(str(exc)) from exc


def run_worker(args: argparse.Namespace, state: Path, scratch: Path) -> int:
    run_dir = Path(args.run_dir).resolve()
    metadata = prepared_metadata(run_dir, args.provider, before_launch=True)
    binary = preflight(args.provider)
    if args.provider == "sol":
        cache = HOME_HOST / ".codex/models_cache.json"
        if cache.is_file():
            shutil.copy2(cache, state / "models_cache.json")
    elif args.provider == "agy":
        token_copy = state / "antigravity-oauth-token"
        shutil.copy2(agy_auth_file(), token_copy)
        os.chmod(token_copy, 0o600)

    proxy = AllowlistProxy(scratch / "net.sock", NETWORK_HOSTS[args.provider], run_dir / "network.jsonl")
    try:
        return _run_in_sandbox(args, run_dir, metadata, binary, state, scratch)
    finally:
        proxy.close()


def classify_outcome(
    run_dir: Path,
    metadata: dict,
    provider: str,
    *,
    validation: dict[str, object],
    summary: dict[str, object] | None,
    exit_code: int,
    timed_out: bool,
    cancelled: bool,
    usage_limited: bool,
) -> tuple[str, str | None]:
    """Classify a JSON extraction or repair run's terminal state and failure_reason."""
    if cancelled:
        return "cancelled", "cancelled"
    if timed_out:
        return "timed_out", "timeout"
    if provider == "opus" and summary and summary.get("refusal"):
        return "failed", "provider_refusal"
    if provider == "agy" and summary and (summary.get("forbidden_tools") or summary.get("subagents_spawned")):
        return "failed", "isolation_violation"
    # The CLI can leave a valid draft before a failed turn, or recover from a
    # transient limit. A successful final turn with a complete output still wins.
    provider_error = (
        not summary
        or (provider == "opus" and (summary.get("subtype") != "success" or summary.get("is_error")))
        or (provider == "agy" and summary.get("status") != "SUCCESS")
        or (provider == "sol" and not summary.get("turn_completed"))
    )
    if usage_limited and (exit_code != 0 or provider_error or not validation.get("valid_json")):
        return "failed", "usage_limit"
    if exit_code != 0:
        return "failed", "provider_exit"
    if provider_error:
        return "failed", "provider_error"
    if not models.served_model_matches(provider, metadata["model"], metadata["effort"], summary):
        return "failed", "model_mismatch"
    if metadata.get("mode") == "repair" and not validation.get("pre_repair_intact"):
        return "failed", "pre_repair_modified"
    if not validation.get("exists"):
        return "failed", "json_missing"
    if not validation.get("valid_json"):
        return "failed", "json_unreadable"
    return "completed", None


def _run_in_sandbox(args: argparse.Namespace, run_dir: Path, metadata: dict, binary: Path,
                    state: Path, scratch: Path) -> int:
    base = bwrap_base(run_dir, args.provider, state, scratch)
    bridge = [SANDBOX_PYTHON, "-I", "-S", NETBRIDGE_SANDBOX, PROXY_SOCKET, str(PROXY_PORT)]
    started = time.monotonic()
    deadline = started + metadata["timeout_seconds"]
    started_at = now_iso()
    record = {
        "provider": args.provider,
        "provider_argv": None,
        "continuation_argv": [],
        **({"provider_environment": CLAUDE_ENV} if args.provider == "opus" else {}),
        "credential_delivery": ("long-lived OAuth token through an inherited pipe (CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR); "
                                "not in argv, environment or run directory" if args.provider == "opus" else
                                "per-run OAuth token copy in ephemeral state outside run directory" if args.provider == "agy" else
                                "read-only external credential bind; no credential copied to run directory"),
        "runtime_state": "temporary directory outside the run; removed after worker completion",
        "network": {"allowed_hosts": list(NETWORK_HOSTS[args.provider]), "port": 443, "log": "network.jsonl"},
        "provider_binary": str(binary),
        "provider_binary_sha256": sha256(binary),
        "runner_sha256": sha256(Path(__file__)),
        "started_at": started_at,
    }
    write_json(run_dir / "status.json", {
        "state": "running", "worker_pid": os.getpid(), "started_at": started_at,
    })

    stdout_path = run_dir / "events.jsonl"
    prompt = resume = None
    for attempt in range(MAX_CONTINUATIONS + 1):
        provider_argv = provider_command(run_dir, args.provider, metadata, prompt, resume)
        if attempt == 0:
            record["provider_argv"] = provider_argv
        else:
            record["continuation_argv"].append(provider_argv)
        write_json(run_dir / "command.json", record)
        with claude_token(args.provider) as (token_args, token_fds):
            exit_code, timed_out, client_pid = run_provider(
                base + token_args + bridge + provider_argv, run_dir, started_at, max(deadline - time.monotonic(), 1), token_fds)
        if _PROVIDER["cancelled"] or timed_out or exit_code != 0 or args.provider not in ("opus", "agy") or not unfinished(run_dir, metadata):
            break
        # A clean end of turn with the deliverable still owed is a progress report, not a finished
        # task: resume the session and ask for the rest, a bounded number of times.
        if args.provider == "opus":
            results = claude_results(stdout_path)
            last = results[-1] if results else {}
            if (last.get("subtype") != "success" or last.get("is_error")
                    or last.get("stop_reason") == "refusal" or not last.get("session_id")):
                break
            prompt, resume = continuation_prompt(metadata), last["session_id"]
        else:
            results = agy_results(stdout_path)
            last = results[-1] if results else {}
            if last.get("status") != "SUCCESS" or not last.get("conversation_id"):
                break
            prompt, resume = continuation_prompt(metadata), last["conversation_id"]

    validation = validate_output(run_dir)
    write_json(run_dir / "validation.json", validation)
    summary = None
    if args.provider == "opus":
        write_json(run_dir / "provider-results.json", claude_results(stdout_path))
        summary = claude_summary(stdout_path) or {}
    elif args.provider == "sol":
        summary = codex_summary(stdout_path)
    elif args.provider == "agy":
        write_json(run_dir / "provider-results.json", agy_results(stdout_path))
        summary = agy_summary(stdout_path) or {}
    ended_at = now_iso()
    plan_usage, rejected = rate_limits(stdout_path) if args.provider == "opus" else (None, None)
    codex_limit = codex_usage_limit(run_dir) if args.provider == "sol" else None
    agy_limit = agy_usage_limit(run_dir) if args.provider == "agy" else None
    output_format = metadata.get("output_format", "json")
    outcome, failure_reason = classify_outcome(
        run_dir,
        metadata,
        args.provider,
        validation=validation,
        summary=summary,
        exit_code=exit_code,
        timed_out=timed_out,
        cancelled=bool(_PROVIDER["cancelled"]),
        usage_limited=bool(rejected is not None or codex_limit or agy_limit),
    )
    result = {
        # Completion is execution success only; no checker or substantive review runs here.
        "state": outcome,
        "failure_reason": failure_reason,
        "output_format": output_format,
        "worker_pid": os.getpid(),
        "client_pid": client_pid,
        "started_at": started_at,
        "ended_at": ended_at,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "exit_code": exit_code,
        "timed_out": timed_out,
        "continuations": len(record["continuation_argv"]),
        "output_exists": validation.get("exists", False),
        "json_exists": validation.get("exists", False),
        "json_valid": validation.get("valid_json", False),
        "usage": run_usage(stdout_path),
        "plan_usage": plan_usage,
    }
    if failure_reason == "usage_limit" and (codex_limit or agy_limit):
        result["usage_limit_message"] = codex_limit or agy_limit
    if failure_reason == "usage_limit" and rejected is not None and isinstance(rejected.get("resetsAt"), (int, float)):
        result["usage_limit_resets_at"] = dt.datetime.fromtimestamp(rejected["resetsAt"], dt.timezone.utc).isoformat(timespec="seconds")
    if failure_reason == "isolation_violation" and summary:
        bits = []
        if summary.get("forbidden_tools"):
            bits.append(f"disallowed tools: {', '.join(summary['forbidden_tools'])}")
        if summary.get("subagents_spawned"):
            bits.append(f"subagents spawned: {summary['subagents_spawned']}")
        result["error"] = "; ".join(bits)
    elif failure_reason == "provider_error" and args.provider == "agy" and summary and summary.get("error"):
        result["error"] = str(summary["error"])[:500]
    if summary is not None:
        result["provider"] = summary
    write_json(run_dir / "status.json", result)
    return 0 if outcome == "completed" else 1


def run_provider(command: list[str], run_dir: Path, started_at: str, timeout: float,
                 pass_fds: tuple[int, ...] = ()) -> tuple[int, bool, int]:
    """Run one provider invocation, appending to the run's event and error logs."""
    with (run_dir / "events.jsonl").open("ab") as stdout, (run_dir / "stderr.log").open("ab") as stderr:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            close_fds=True,
            pass_fds=pass_fds,
        )
        _PROVIDER["pgid"] = proc.pid
        try:
            write_json(run_dir / "status.json", {
                "state": "running", "worker_pid": os.getpid(), "client_pid": proc.pid,
                "started_at": started_at,
            })
            if _PROVIDER["cancelled"]:
                _terminate(proc.pid)
            try:
                return proc.wait(timeout=timeout), False, proc.pid
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    return proc.wait(timeout=20), True, proc.pid
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    return proc.wait(), True, proc.pid
        finally:
            _PROVIDER["pgid"] = None


def _terminate(pgid: int) -> None:
    """Stop a provider process group: SIGTERM, then SIGKILL if it outlives a grace period."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    def kill_later() -> None:
        time.sleep(20)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
    threading.Thread(target=kill_later, daemon=True).start()


def _cancel(signum, frame) -> None:
    """SIGTERM to the worker cancels the run: stop the provider and record the outcome."""
    _PROVIDER["cancelled"] = True
    if _PROVIDER["pgid"]:
        _terminate(_PROVIDER["pgid"])


def worker(args: argparse.Namespace) -> int:
    _PROVIDER.update(pgid=None, cancelled=False)
    signal.signal(signal.SIGTERM, _cancel)
    path = Path(args.run_dir).resolve() / "status.json"
    if path.exists():
        raise SystemExit(f"refusing to overwrite prior run status: {path.parent}")
    try:
        with tempfile.TemporaryDirectory(prefix="sec-extraction-state-") as state, \
                tempfile.TemporaryDirectory(prefix="sec-extraction-scratch-") as scratch:
            return run_worker(args, Path(state), Path(scratch))
    except (Exception, SystemExit) as exc:
        # A detached worker must leave an outcome even if input verification or
        # provider startup fails before the normal completion record is written.
        previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        write_json(path, {
            **previous, "state": "failed", "worker_pid": os.getpid(),
            "failure_reason": "worker_error", "error": f"{type(exc).__name__}: {exc}",
            "ended_at": now_iso(),
        })
        raise


def launch(args: argparse.Namespace) -> None:
    dry_run = bool(getattr(args, "dry_run", False))
    approve_paid = bool(getattr(args, "approve_paid", False))
    if not dry_run and not approve_paid:
        raise SystemExit(
            "refusing paid extraction launch without --approve-paid "
            "(explicit approval is required; pass --dry-run to validate without launching)"
        )
    run_dir = Path(args.run_dir).resolve()
    if (run_dir / "status.json").exists() or (run_dir / "launch.json").exists():
        raise SystemExit(f"run already started: {run_dir}")
    metadata = prepared_metadata(run_dir, args.provider, before_launch=True)
    if dry_run:
        with tempfile.TemporaryDirectory(prefix="sec-dry-run-") as tmp:
            tmp_path = Path(tmp)
            state = tmp_path / "state"
            scratch = tmp_path / "scratch"
            state.mkdir()
            scratch.mkdir()
            planned_bwrap = bwrap_base(run_dir, args.provider, state, scratch)
        planned_provider = provider_command(run_dir, args.provider, metadata)
        hashes = {k: v for k, v in metadata.items() if k.endswith("_sha256") and v is not None}
        print(json.dumps({
            "dry_run": True,
            "action": "launch",
            "executed": False,
            "approved_paid": approve_paid,
            "run_dir": str(run_dir),
            "provider": args.provider,
            "mode": metadata.get("mode", "extract"),
            "output_format": metadata.get("output_format", "json"),
            "deal": metadata.get("deal"),
            "filing_name": metadata.get("filing_name"),
            "instruction_name": metadata.get("instruction_name"),
            "instruction_version": metadata["instruction_version"],
            "schema_name": metadata.get("schema_name"),
            "schema_version": metadata["schema_version"],
            "expected_output": metadata.get("expected_output"),
            "repair_depth": metadata.get("repair_depth", 0),
            "model": metadata.get("model"),
            "effort": metadata.get("effort"),
            "service_tier": metadata.get("service_tier"),
            "timeout_seconds": metadata.get("timeout_seconds"),
            "hashes": hashes,
            "mounts": _extract_mounts(planned_bwrap),
            "network_allowed_hosts": list(NETWORK_HOSTS[args.provider]),
            "planned_bwrap": planned_bwrap,
            "planned_provider_argv": planned_provider,
        }, sort_keys=True))
        return
    preflight(args.provider)
    launcher_log = (run_dir / "launcher.log").open("ab")
    argv = [sys.executable, str(Path(__file__).resolve()), "worker", "--provider", args.provider, "--run-dir", str(run_dir)]
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=launcher_log,
        stderr=launcher_log,
        start_new_session=True,
        close_fds=True,
        cwd=str(BASE),
    )
    launcher_log.close()
    write_json(run_dir / "launch.json", {
        "launcher_pid": proc.pid,
        "launched_at": now_iso(),
        "approved_paid": True,
        "argv": argv,
    })
    print(json.dumps({"run_dir": str(run_dir), "worker_pid": proc.pid, "provider": args.provider}, sort_keys=True))


def status(args: argparse.Namespace) -> None:
    for path in sorted(Path(args.runs_dir).glob("*")):
        if not path.is_dir():
            continue
        status_path = path / "status.json"
        payload = {"run": path.name, "state": "prepared"}
        if status_path.exists():
            payload.update(json.loads(status_path.read_text(encoding="utf-8")))
        print(json.dumps(payload, sort_keys=True))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    default_engine = models.ENGINES[models.DEFAULT_ENGINE]
    p.add_argument("--provider", choices=["sol", "opus", "agy"], default=DEFAULT_PROVIDER,
                   help=f"transport (default: {DEFAULT_PROVIDER}, for {default_engine['name']})")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--deal", required=True)
    p.add_argument("--filing", required=True)
    p.add_argument("--date-filed", help="SEC filing date from the assignment, checked against available source metadata")
    p.add_argument("--filing-dir", help="folder holding the filing: raw_filing/ (default), _dev/cockpit/state/filings/<deal>/, or an RDSS/SEC_FILINGS_DIR folder")
    p.add_argument("--instruction", help="candidate instruction file to test (default: the working instruction)")
    p.add_argument("--instruction-name", help=f"instruction filename inside sandbox (default: {INSTRUCTION_NAME})")
    p.add_argument("--output-format", choices=list(OUTPUT_FORMATS), default="json",
                   help="expected extraction output format (default: json)")
    p.add_argument("--schema-file", help=f"pinned copy of the current JSON schema, staged read-only as {SCHEMA_NAME}")
    p.add_argument("--model", help=f"model for this transport (default: {default_engine['model']} on {DEFAULT_PROVIDER})")
    p.add_argument("--effort", help=f"reasoning level supported by the selected model (default: {default_engine['default_effort']} on {default_engine['model']})")
    p.add_argument("--service-tier", choices=["priority", "standard"],
                   help="service tier for this Codex run ('standard' default, or 'priority' for Fast)")
    p.add_argument("--timeout-minutes", type=int, help="wall-clock limit for the run, 10-360 (default: 90)")
    p.add_argument("--repair-from", help="prior Pass 1 <deal>.json to mechanically repair (1-pass bounded JSON repair)")
    p.add_argument("--report", help="mechanical_errors.json report (required with --repair-from)")
    p.add_argument("--dry-run", action="store_true", help="validate arguments, hashes, mounts, and planned command without writing or executing")
    p.set_defaults(func=prepare)
    p = sub.add_parser("launch")
    p.add_argument("--provider", choices=["sol", "opus", "agy"], required=True)
    p.add_argument("--run-dir", required=True)
    p.add_argument("--dry-run", action="store_true", help="validate prepared inputs, hashes, mounts, and planned command without launching")
    p.add_argument("--approve-paid", action="store_true", help="explicitly approve paid CLI extraction launch (required unless --dry-run)")
    p.set_defaults(func=launch)
    p = sub.add_parser("worker")
    p.add_argument("--provider", choices=["sol", "opus", "agy"], required=True)
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=worker)
    p = sub.add_parser("status")
    p.add_argument("--runs-dir", type=Path, default=RUNS, help="run root to inspect (default: _dev/runs)")
    p.set_defaults(func=status)
    return root


if __name__ == "__main__":
    parsed = parser().parse_args()
    sys.exit(parsed.func(parsed))
