#!/usr/bin/env python3
"""Plan, run, and summarise batch JSON extractions.

Defaults to the canonical engine from ``models.py``
and the root ``SEC_Deal_Ledger_Extraction_Instruction.md`` alongside ``schema.json``.
Every cell is an isolated blind run prepared and launched through ``sandbox/run_model.py``,
pinned by SHA-256 across the batch, with budget caps, usage-limit cooldowns, external
validation via ``ledger/validate.py``, and 1-pass bounded mechanical auto-repair
(``--repair-from``).
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import datetime as dt
import gzip
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from ledger import spec as ledger_spec  # noqa: E402
from ledger import store as ledger_store  # noqa: E402
from ledger import validate as ledger_validate  # noqa: E402
import models  # noqa: E402
from sandbox import run_model  # noqa: E402
from sandbox.run_model import TERMINAL_STATES, audit_events, count_agy_subagents  # noqa: E402

PROJECT = TOOLS_DIR.parents[1]
RUNNER = Path(run_model.__file__).resolve()
INSTRUCTION = PROJECT / run_model.INSTRUCTION_NAME
DEFAULT_ENGINE_SPEC = models.ENGINES[models.DEFAULT_ENGINE]
PLAN_VERSION = ledger_store.PLAN_VERSION
DEFAULT_ARM_SPEC = (
    f"{DEFAULT_ENGINE_SPEC['provider']}:{DEFAULT_ENGINE_SPEC['model']}:{DEFAULT_ENGINE_SPEC['default_effort']}"
)
FORBIDDEN_PACKET_DIRS = ("extraction", "raw_filing", "ref")
BINARY_ENV = {"opus": "SEC_CLAUDE_BIN", "sol": "SEC_CODEX_BIN", "agy": "SEC_AGY_BIN"}
RECEIPT_FILES = (
    "metadata.json",
    "prompt.txt",
    "launch.json",
    "command.json",
    "status.json",
    "validation.json",
    "provider-results.json",
    "stderr.log",
    "launcher.log",
    "network.jsonl",
)
# Single source of truth imported directly from sandbox.run_model.
FINISHED = TERMINAL_STATES
# Failures of the provider, quota, or worker rather than of the extraction; they can be retried,
# and a run of them stops the batch.
RETRYABLE = ("provider_exit", "provider_error", "worker_error", "usage_limit")
MAX_CONSECUTIVE_RETRYABLE = 3
MAX_USAGE_LIMIT_RETRIES = 2
USAGE_LIMIT_RESET_BUFFER_SECONDS = 30.0
USAGE_LIMIT_FALLBACK_COOLDOWN_SECONDS = 300.0
USAGE_LIMIT_MAX_FALLBACK_SECONDS = 3600.0

# USD per million tokens, https://platform.claude.com/docs/en/about-claude/pricing (2026-12-13).
# Subscription/unpriced providers (Codex, Antigravity) stay None and use --allow-unpriced-provider + --max-cells.
PRICES: dict[str, dict[str, float]] = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write_1h": 8.0, "cache_write_5m": 5.0},
    "claude-fable-5-2": {"input": 8.0, "output": 40.0, "cache_read": 0.20, "cache_write_1h": 16.0, "cache_write_5m": 10.0},
}
# Reconstruct older receipts using the rates under which those jobs were planned.
HISTORICAL_PRICES = {
    "claude-opus-5": {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write_1h": 10.0, "cache_write_5m": 6.25},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.20, "cache_write_1h": 4.0, "cache_write_5m": 2.50},
}
EFFORT_OUTPUT_MULTIPLIER: dict[str, float] = {
    "low": 0.6,
    "medium": 0.8,
    "high": 1.0,
    "xhigh": 1.25,
    "max": 1.5,
}
ARM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    """Atomically write UTF-8 JSON with LF line endings."""
    run_model.write_json(path, value)


def _check_not_in_ref(path: Path, label: str) -> Path:
    resolved = path.resolve()
    ref_root = (PROJECT / "ref").resolve()
    if resolved == ref_root or ref_root in resolved.parents:
        raise SystemExit(f"{label} must never point inside ref/: {resolved}")
    return resolved


def _check_packet_path(packet: Path) -> Path:
    resolved = packet.resolve()
    for name in FORBIDDEN_PACKET_DIRS:
        guarded = (PROJECT / name).resolve()
        if resolved == guarded or guarded in resolved.parents:
            raise SystemExit(f"--packet must be outside {name}/: {resolved}")
    return resolved


def _split_csv_tokens(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    return [part.strip() for item in items for part in str(item).split(",") if part.strip()]


# ---------------------------------------------------------------------------
# Usage-limit reset parsing & cooldown calculation
# ---------------------------------------------------------------------------
def parse_iso_utc(value: object) -> dt.datetime | None:
    """Parse an ISO-8601 timestamp string (including trailing 'Z') or datetime into UTC."""
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc) if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _extract_resets_at(source: object) -> object:
    if isinstance(source, dict):
        if source.get("usage_limit_resets_at") is not None:
            return source.get("usage_limit_resets_at")
        nested_status = source.get("status")
        if isinstance(nested_status, dict) and nested_status.get("usage_limit_resets_at") is not None:
            return nested_status.get("usage_limit_resets_at")
        plan_usage = source.get("plan_usage")
        if isinstance(plan_usage, dict) and isinstance(plan_usage.get("resetsAt"), (int, float)):
            return dt.datetime.fromtimestamp(plan_usage["resetsAt"], dt.timezone.utc)
        return None
    return source


def usage_limit_cooldown_until(
    resets_at_or_record: object = None,
    *,
    now: dt.datetime | str | None = None,
    buffer_seconds: float = USAGE_LIMIT_RESET_BUFFER_SECONDS,
    fallback_seconds: float = USAGE_LIMIT_FALLBACK_COOLDOWN_SECONDS,
) -> dt.datetime:
    """Compute UTC datetime until which a usage-limited provider must cool down."""
    now_dt = parse_iso_utc(now) or now_utc()
    resets_dt = parse_iso_utc(_extract_resets_at(resets_at_or_record))
    if resets_dt is not None:
        return resets_dt + dt.timedelta(seconds=max(0.0, float(buffer_seconds)))
    bounded_fallback = min(max(0.0, float(fallback_seconds)), USAGE_LIMIT_MAX_FALLBACK_SECONDS)
    return now_dt + dt.timedelta(seconds=bounded_fallback)


def compute_usage_limit_wait(
    resets_at_or_record: object = None,
    *,
    now: dt.datetime | str | None = None,
    buffer_seconds: float = USAGE_LIMIT_RESET_BUFFER_SECONDS,
    fallback_seconds: float = USAGE_LIMIT_FALLBACK_COOLDOWN_SECONDS,
) -> float:
    """Return non-negative seconds to wait before retrying after a ``usage_limit`` failure."""
    now_dt = parse_iso_utc(now) or now_utc()
    until_dt = usage_limit_cooldown_until(
        resets_at_or_record,
        now=now_dt,
        buffer_seconds=buffer_seconds,
        fallback_seconds=fallback_seconds,
    )
    return max(0.0, (until_dt - now_dt).total_seconds())


# ---------------------------------------------------------------------------
# Filings & manifest resolution
# ---------------------------------------------------------------------------
def _register_deal(catalog: dict[str, dict[str, Any]], deal: str, entry: dict[str, Any], source: str) -> None:
    if deal in catalog:
        raise SystemExit(
            f"duplicate deal {deal!r} found across filing sources: {catalog[deal]['source']} and {source}"
        )
    catalog[deal] = {**entry, "source": source}


def _ingest_manifest_file(manifest_path: Path, base_dir: Path, catalog: dict[str, dict[str, Any]]) -> None:
    _check_not_in_ref(manifest_path, "--manifest")
    _check_not_in_ref(base_dir, "--filings-root")
    if not manifest_path.is_file():
        raise SystemExit(f"manifest file is missing: {manifest_path}")
    with manifest_path.open(newline="", encoding="utf-8") as stream:
        for idx, row in enumerate(csv.DictReader(stream), 2):
            deal = (row.get("deal") or "").strip()
            raw_file = (row.get("file") or "").strip()
            if not deal or not raw_file:
                raise SystemExit(f"malformed row {idx} in {manifest_path}: expected 'deal' and 'file'")
            bare_name = Path(raw_file).name
            resolved_file: Path | None = None
            for cand in (base_dir / raw_file, base_dir / deal / bare_name, base_dir / bare_name):
                if cand.is_file():
                    resolved_file = _check_not_in_ref(cand, "filing")
                    break
            manifest_bytes: int | None = None
            if row.get("bytes") not in (None, ""):
                try:
                    manifest_bytes = int(str(row["bytes"]).strip())
                except ValueError as exc:
                    raise SystemExit(f"invalid byte count for {deal!r} in {manifest_path}: {row.get('bytes')!r}") from exc
            manifest_sha = (row.get("sha256") or "").strip().lower() or None
            fallback_dir = (base_dir / deal) if (base_dir / deal).is_dir() else base_dir
            _register_deal(
                catalog,
                deal,
                {
                    "filing": resolved_file.name if resolved_file else bare_name,
                    "filing_dir": str(resolved_file.parent) if resolved_file else str(fallback_dir),
                    "resolved_path": resolved_file,
                    "manifest_sha256": manifest_sha,
                    "manifest_bytes": manifest_bytes,
                    "date_filed": (row.get("date_filed") or "").strip() or None,
                },
                str(manifest_path),
            )


def _discover_filings_dir(root: Path, catalog: dict[str, dict[str, Any]]) -> None:
    for entry in sorted(root.iterdir()):
        if entry.is_dir():
            candidates = [
                p for p in sorted(entry.iterdir())
                if p.is_file() and p.suffix.lower() in (".htm", ".html", ".txt")
            ]
            if len(candidates) > 1:
                raise SystemExit(f"ambiguous filings in {entry}: {[c.name for c in candidates]}")
            if len(candidates) == 1:
                f = _check_not_in_ref(candidates[0], "filing")
                _register_deal(
                    catalog,
                    entry.name,
                    {
                        "filing": f.name,
                        "filing_dir": str(f.parent),
                        "resolved_path": f,
                        "manifest_sha256": None,
                        "manifest_bytes": None,
                    },
                    str(entry),
                )
        elif entry.is_file() and entry.suffix.lower() in (".htm", ".html", ".txt"):
            f = _check_not_in_ref(entry, "filing")
            slug = f.stem.split("_", 1)[0] if "_" in f.stem else f.stem
            _register_deal(
                catalog,
                slug,
                {
                    "filing": f.name,
                    "filing_dir": str(f.parent),
                    "resolved_path": f,
                    "manifest_sha256": None,
                    "manifest_bytes": None,
                },
                str(f),
            )


def resolve_filings_catalog(
    *,
    filings_roots: list[str] | tuple[str, ...] = (),
    manifests: list[str] | tuple[str, ...] = (),
    extra_dirs: list[str] | tuple[str, ...] = (),
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """Resolve deals across repeatable ``--filings-root``, ``--manifest``, and ``--filing-dir``."""
    catalog: dict[str, dict[str, Any]] = {}
    recorded_roots: list[str] = []
    recorded_manifests: list[str] = []

    roots_to_use = [Path(r) for r in filings_roots] if (filings_roots or manifests) else [PROJECT / "raw_filing"]
    for raw_root in roots_to_use:
        root = _check_not_in_ref(Path(raw_root), "--filings-root")
        if not root.is_dir():
            raise SystemExit(f"filings root directory does not exist: {root}")
        recorded_roots.append(str(root))
        mpath = root / "MANIFEST.csv"
        if mpath.is_file():
            recorded_manifests.append(str(mpath))
            _ingest_manifest_file(mpath, root, catalog)
        else:
            _discover_filings_dir(root, catalog)

    for raw_manifest in manifests:
        mpath = _check_not_in_ref(Path(raw_manifest), "--manifest")
        if not mpath.is_file():
            raise SystemExit(f"manifest file does not exist: {mpath}")
        recorded_manifests.append(str(mpath))
        _ingest_manifest_file(mpath, mpath.parent, catalog)

    for directory in extra_dirs:
        folder = _check_not_in_ref(Path(directory), "--filing-dir")
        if not folder.is_dir():
            raise SystemExit(f"--filing-dir does not exist: {folder}")
        candidates = [
            path for path in sorted(folder.iterdir())
            if path.is_file() and path.suffix.lower() in (".htm", ".html", ".txt")
        ]
        if len(candidates) != 1 or folder.name in catalog:
            raise SystemExit(f"--filing-dir must contain exactly one filing for a new deal: {folder}")
        f = _check_not_in_ref(candidates[0], "filing")
        _register_deal(
            catalog,
            folder.name,
            {
                "filing": f.name,
                "filing_dir": str(folder),
                "resolved_path": f,
                "manifest_sha256": None,
                "manifest_bytes": None,
            },
            str(folder),
        )

    return catalog, recorded_roots, recorded_manifests


def filings(extra_dirs=(), *, filings_roots=(), manifests=()) -> dict[str, dict[str, Any]]:
    """Return deal -> filing metadata dict across configured filing sources."""
    catalog, _, _ = resolve_filings_catalog(
        filings_roots=filings_roots,
        manifests=manifests,
        extra_dirs=extra_dirs,
    )
    default_raw = str((PROJECT / "raw_filing").resolve())
    out: dict[str, dict[str, Any]] = {}
    for deal, info in catalog.items():
        entry: dict[str, Any] = {"filing": info["filing"]}
        if info["filing_dir"] != default_raw:
            entry["filing_dir"] = info["filing_dir"]
        out[deal] = entry
    return out


def filing_path(cell: dict[str, Any]) -> Path:
    return Path(cell["filing_dir"]) / cell["filing"] if cell.get("filing_dir") else PROJECT / "raw_filing" / cell["filing"]


def cell_needs_filing_dir(cell: dict[str, Any]) -> bool:
    if not cell.get("filing_dir"):
        return False
    return Path(cell["filing_dir"]).resolve() != (PROJECT / "raw_filing").resolve()


def cell_instruction_path(cell: dict[str, Any], sweep: dict[str, Any] | None = None) -> Path:
    if cell.get("instruction_path"):
        return Path(cell["instruction_path"]).resolve()
    if sweep and sweep.get("instruction"):
        return Path(sweep["instruction"]["path"]).resolve()
    return INSTRUCTION.resolve()


def instruction_path(sweep: dict[str, Any]) -> Path:
    """Validate single or multi-arm instruction paths recorded on a sweep plan."""
    instructions_map = sweep.get("instructions")
    if isinstance(instructions_map, dict) and instructions_map:
        first_path: Path | None = None
        for arm_id, rec in instructions_map.items():
            path = Path(rec["path"]).resolve()
            if not path.is_file():
                raise SystemExit(f"planned instruction for {arm_id} is missing: {path}")
            if run_model.instruction_sha256(path) != rec["sha256"]:
                raise SystemExit(f"planned instruction for {arm_id} changed: {path}")
            if first_path is None:
                first_path = path
        assert first_path is not None
        return first_path
    instruction = sweep.get("instruction")
    path = Path(instruction["path"]).resolve() if instruction else INSTRUCTION.resolve()
    if not path.is_file():
        raise SystemExit(f"planned instruction is missing: {path}")
    if instruction and run_model.sha256(path) != instruction["sha256"]:
        raise SystemExit(f"planned instruction changed: {path}")
    return path


# ---------------------------------------------------------------------------
# Arm configuration & batch planning (JSON-only)
# ---------------------------------------------------------------------------
def _resolve_config_instruction(raw_path: str, config_path: Path) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    elif (PROJECT / candidate).is_file():
        resolved = (PROJECT / candidate).resolve()
    else:
        resolved = (config_path.parent / candidate).resolve()
    _check_not_in_ref(resolved, "instruction_path")
    if not resolved.is_file():
        raise SystemExit(f"arm instruction file is missing: {raw_path} (resolved to {resolved})")
    return resolved


def _validate_arm_id(arm_id: object) -> str:
    if not isinstance(arm_id, str) or not ARM_ID_RE.fullmatch(arm_id):
        raise SystemExit(f"invalid arm id {arm_id!r}; expected alphanumeric/._- identifier")
    return arm_id


def _parse_arm_spec(spec: str) -> tuple[str, str, str] | None:
    """Parse ``engine_id``, ``engine_id:effort``, or ``provider:model:effort``."""
    if spec in models.ENGINES:
        eng = models.ENGINES[spec]
        return eng["provider"], eng["model"], eng["default_effort"]
    if spec.count(":") == 1:
        eng_id, effort = spec.split(":", 1)
        if eng_id in models.ENGINES:
            eng = models.ENGINES[eng_id]
            if effort in models.allowed_efforts(eng["provider"], eng["model"]):
                return eng["provider"], eng["model"], effort
        return None
    provider, sep1, rest = spec.partition(":")
    model, sep2, effort = rest.rpartition(":")
    if (
        not sep1
        or not sep2
        or provider not in BINARY_ENV
        or model not in models.MODELS[provider]
        or effort not in models.allowed_efforts(provider, model)
    ):
        return None
    return provider, model, effort


def _load_arms_from_config(
    config_path: Path,
    selected_ids: list[str],
    *,
    cli_service_tier: str | None,
    cli_timeout_minutes: int | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    _check_not_in_ref(config_path, "--arm-config")
    if not config_path.is_file():
        raise SystemExit(f"--arm-config file is missing: {config_path}")
    config = read_json(config_path)
    if not isinstance(config, dict) or not isinstance(config.get("arms"), list) or not config["arms"]:
        raise SystemExit(f"--arm-config must define a non-empty 'arms' list: {config_path}")
    defaults = config.get("defaults") if isinstance(config.get("defaults"), dict) else {}

    by_id: dict[str, dict[str, Any]] = {}
    ordered_entries: list[dict[str, Any]] = []
    for raw_entry in config["arms"]:
        if not isinstance(raw_entry, dict):
            raise SystemExit(f"arm entry in {config_path} must be a JSON object")
        arm_id = _validate_arm_id(raw_entry.get("id"))
        if arm_id in by_id:
            raise SystemExit(f"duplicate arm id {arm_id!r} in {config_path}")
        by_id[arm_id] = raw_entry
        ordered_entries.append(raw_entry)

    if selected_ids:
        unknown = [aid for aid in selected_ids if aid not in by_id]
        if unknown:
            raise SystemExit(f"unknown arm id(s) in {config_path}: {', '.join(unknown)} (available: {', '.join(by_id)})")
        chosen_entries = []
        seen: set[str] = set()
        for aid in selected_ids:
            if aid in seen:
                raise SystemExit(f"duplicate arm id in --arms: {aid}")
            seen.add(aid)
            chosen_entries.append(by_id[aid])
    else:
        chosen_entries = [entry for entry in ordered_entries if entry.get("default_enabled") is True]
        if not chosen_entries:
            raise SystemExit(f"no arms have default_enabled=true in {config_path}; pass --arms explicitly")

    min_minutes, max_minutes = models.TIMEOUT_MINUTES_BOUNDS
    arms: list[dict[str, Any]] = []
    for entry in chosen_entries:
        arm_id = entry["id"]
        arm_label = str(entry.get("label") or arm_id)
        provider = str(entry.get("provider") or defaults.get("provider") or DEFAULT_ENGINE_SPEC["provider"])
        if provider not in BINARY_ENV:
            raise SystemExit(f"invalid provider on arm {arm_id!r}: {provider}")
        model = str(entry.get("model") or defaults.get("model") or models.default_model(provider))
        if model not in models.MODELS[provider]:
            raise SystemExit(f"invalid model on arm {arm_id!r}: {provider}:{model}")
        effort = str(entry.get("effort") or defaults.get("effort") or models.default_effort(provider, model))
        if effort not in models.allowed_efforts(provider, model):
            raise SystemExit(f"invalid provider/model/effort on arm {arm_id!r}: {provider}:{model}:{effort}")

        output_format = str(entry.get("output_format") or "json")
        if output_format not in run_model.OUTPUT_FORMATS:
            raise SystemExit(f"invalid output_format {output_format!r} on arm {arm_id!r}; only 'json' is supported")

        raw_inst = entry.get("instruction_path")
        inst_path = _resolve_config_instruction(raw_inst.strip(), config_path) if isinstance(raw_inst, str) and raw_inst.strip() else INSTRUCTION.resolve()
        if not inst_path.is_file():
            raise SystemExit(f"arm {arm_id!r} instruction file is missing: {inst_path}")
        inst_name = str(entry.get("instruction_name") or run_model.INSTRUCTION_NAME)
        run_model._validate_bare_filename(
            inst_name,
            f"arm {arm_id} instruction_name",
            reserved=run_model.RESERVED_WORK_NAMES,
        )

        arm_tier = entry.get("service_tier")
        if arm_tier is not None and provider != "sol":
            raise SystemExit(f"arm {arm_id!r} sets service_tier on non-Codex provider {provider!r}")
        requested_tier = arm_tier if arm_tier is not None else (cli_service_tier if provider == "sol" else None)
        try:
            service_tier = models.normalize_service_tier(provider, requested_tier) if provider == "sol" else None
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

        timeout_minutes = (
            cli_timeout_minutes
            if cli_timeout_minutes is not None
            else int(entry.get("timeout_minutes") or defaults.get("timeout_minutes") or models.TIMEOUT_MINUTES_DEFAULT)
        )
        if not min_minutes <= timeout_minutes <= max_minutes:
            raise SystemExit(f"--timeout-minutes must be between {min_minutes} and {max_minutes}")

        arms.append({
            "arm": arm_id,
            "arm_id": arm_id,
            "arm_label": arm_label,
            "role": entry.get("role") or "primary",
            "provider": provider,
            "model": model,
            "effort": effort,
            "service_tier": service_tier,
            "output_format": "json",
            "instruction_path": str(inst_path),
            "instruction_name": inst_name,
            "instruction_sha256": run_model.instruction_sha256(inst_path),
            "needs_schema_file": True,
            "timeout_minutes": timeout_minutes,
        })

    meta = {
        "path": str(config_path),
        "sha256": run_model.sha256(config_path),
        "config_version": config.get("config_version"),
    }
    return arms, meta


def plan(args: argparse.Namespace) -> None:
    packet = _check_packet_path(Path(args.packet))
    if (packet / "plan.json").exists():
        raise SystemExit(f"refusing to overwrite {packet / 'plan.json'}")
    if getattr(args, "replicates", 1) < 1:
        raise SystemExit("--replicates must be >= 1")

    arm_config_arg = getattr(args, "arm_config", None)
    instruction_arg = getattr(args, "instruction", None)
    if arm_config_arg and instruction_arg:
        raise SystemExit("--arm-config and --instruction are mutually exclusive")

    catalog, filings_roots, manifests = resolve_filings_catalog(
        filings_roots=getattr(args, "filings_root", None) or (),
        manifests=getattr(args, "manifest", None) or (),
        extra_dirs=getattr(args, "filing_dir", None) or (),
    )

    if getattr(args, "all_deals", False):
        if getattr(args, "deals", None):
            raise SystemExit("--all-deals and --deals are mutually exclusive")
        deals = sorted(catalog)
        if not deals:
            raise SystemExit("no deals discovered under configured filings roots/manifests")
    else:
        deals = _split_csv_tokens(getattr(args, "deals", None))
        if not deals:
            raise SystemExit("pass --deals SLUG ... or --all-deals")
        seen_deals: set[str] = set()
        for d in deals:
            if d in seen_deals:
                raise SystemExit(f"duplicate deal in --deals: {d}")
            seen_deals.add(d)

    missing_deals = [deal for deal in deals if deal not in catalog]
    raw_arms = _split_csv_tokens(getattr(args, "arms", None))
    cli_timeout = getattr(args, "timeout_minutes", None)
    cli_tier = getattr(args, "service_tier", None)
    arm_config_meta: dict[str, Any] | None = None

    if arm_config_arg:
        if missing_deals:
            raise SystemExit(f"missing deal(s) not found in filings roots/manifests: {', '.join(missing_deals)}")
        arms, arm_config_meta = _load_arms_from_config(
            Path(arm_config_arg).resolve(),
            raw_arms,
            cli_service_tier=cli_tier,
            cli_timeout_minutes=cli_timeout,
        )
        explicit_instruction_field = None
    else:
        if not raw_arms:
            raw_arms = [DEFAULT_ARM_SPEC]
        explicit_inst = _check_not_in_ref(Path(instruction_arg), "--instruction") if instruction_arg else None
        inst_path = explicit_inst if explicit_inst else INSTRUCTION.resolve()
        if not inst_path.is_file():
            raise SystemExit(f"instruction is missing: {inst_path}")
        inst_name = run_model.INSTRUCTION_NAME
        inst_sha = run_model.instruction_sha256(inst_path)

        timeout_minutes = cli_timeout if cli_timeout is not None else models.TIMEOUT_MINUTES_DEFAULT
        min_minutes, max_minutes = models.TIMEOUT_MINUTES_BOUNDS
        if not min_minutes <= timeout_minutes <= max_minutes:
            raise SystemExit(f"--timeout-minutes must be between {min_minutes} and {max_minutes}")

        unknown = list(missing_deals)
        arms = []
        seen_arm_ids: set[str] = set()
        for spec in raw_arms:
            parsed = _parse_arm_spec(spec)
            if parsed is None:
                unknown.append(spec)
                continue
            provider, model, effort = parsed
            try:
                service_tier = models.normalize_service_tier(provider, cli_tier) if provider == "sol" else None
            except ValueError as exc:
                raise SystemExit(str(exc)) from exc
            arm_id = f"{model.removeprefix('claude-')}-{effort}"
            if arm_id in seen_arm_ids:
                raise SystemExit(f"duplicate arm in --arms: {spec}")
            seen_arm_ids.add(arm_id)
            arms.append({
                "arm": arm_id,
                "arm_id": arm_id,
                "arm_label": arm_id,
                "role": "primary",
                "provider": provider,
                "model": model,
                "effort": effort,
                "service_tier": service_tier,
                "output_format": "json",
                "instruction_path": str(inst_path),
                "instruction_name": inst_name,
                "instruction_sha256": inst_sha,
                "needs_schema_file": True,
                "timeout_minutes": timeout_minutes,
            })
        if unknown or not arms:
            raise SystemExit(
                f"not an available deal or arm (engine, engine:effort, or provider:model:effort): "
                f"{', '.join(unknown) or 'no arms'}"
            )
        explicit_instruction_field = (
            {"path": str(explicit_inst), "sha256": run_model.sha256(explicit_inst)} if explicit_inst else None
        )

    # Verify every selected deal's physical filing file and SHA-256 before writing plan.json.
    default_raw = str((PROJECT / "raw_filing").resolve())
    verified_deals: dict[str, dict[str, Any]] = {}
    for deal in deals:
        info = catalog[deal]
        resolved_file = info["resolved_path"]
        if resolved_file is None or not resolved_file.is_file():
            raise SystemExit(
                f"filing file missing on disk for deal {deal!r}: {info['filing']} under {info['filing_dir']}"
            )
        raw_size = resolved_file.stat().st_size
        actual_sha = run_model.sha256(resolved_file)
        if info["manifest_bytes"] is not None and raw_size != info["manifest_bytes"]:
            raise SystemExit(
                f"filing byte count mismatch for deal {deal!r} ({resolved_file}): "
                f"disk={raw_size} != manifest={info['manifest_bytes']}"
            )
        if info["manifest_sha256"] is not None and actual_sha != info["manifest_sha256"]:
            raise SystemExit(
                f"filing SHA-256 mismatch for deal {deal!r} ({resolved_file}): "
                f"disk={actual_sha} != manifest={info['manifest_sha256']}"
            )
        try:
            date_filed = ledger_validate.assigned_filing_date(
                resolved_file, info.get("date_filed"), deal=deal, sha256=actual_sha,
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        deal_entry: dict[str, Any] = {
            "filing": resolved_file.name,
            "date_filed": date_filed,
            "filing_sha256": actual_sha,
            "filing_bytes": raw_size,
        }
        if str(resolved_file.parent) != default_raw:
            deal_entry["filing_dir"] = str(resolved_file.parent)
        verified_deals[deal] = deal_entry

    packet.mkdir(parents=True, exist_ok=True)
    schema_file = (packet / run_model.SCHEMA_NAME).resolve()
    ledger_spec.write_schema_file(schema_file)
    schema_path_str = str(schema_file)
    schema_sha = run_model.sha256(schema_file)

    for arm in arms:
        arm["instruction_version"] = ledger_spec.INSTRUCTION_VERSION
        arm["schema_version"] = ledger_spec.SCHEMA_VERSION
        arm["schema_path"] = schema_path_str
        arm["schema_sha256"] = schema_sha

    cells: list[dict[str, Any]] = []
    for replicate in range(1, args.replicates + 1):
        block = [(deal, arm) for deal in deals for arm in arms]
        random.Random(f"{args.seed}-{replicate}").shuffle(block)
        for deal, arm in block:
            cells.append({
                "id": f"{deal}-{arm['arm_id']}-r{replicate}",
                "deal": deal,
                **verified_deals[deal],
                **arm,
                "replicate": replicate,
            })

    instructions_by_arm = {
        arm["arm_id"]: {
            "path": arm["instruction_path"],
            "name": arm["instruction_name"],
            "sha256": arm["instruction_sha256"],
        }
        for arm in arms
    }
    sweep = {
        "plan_version": PLAN_VERSION,
        "runner_sha256": run_model.sha256(RUNNER),
        "instruction_version": ledger_spec.INSTRUCTION_VERSION,
        "created_at": now_iso(),
        "deals": deals,
        "arms": arms,
        "replicates": args.replicates,
        "seed": args.seed,
        "filings_roots": filings_roots,
        "manifests": manifests,
        "arm_config": arm_config_meta,
        "instruction": explicit_instruction_field,
        "instructions": instructions_by_arm,
        "schema_version": ledger_spec.SCHEMA_VERSION,
        "schema_path": schema_path_str,
        "schema_sha256": schema_sha,
        "cells": cells,
    }
    validate_sweep_inputs(sweep)
    write_json(packet / "plan.json", sweep)
    print(f"{len(cells)} cells planned in {packet / 'plan.json'}")


# ---------------------------------------------------------------------------
# Pinning, integrity validation, and budget estimation
# ---------------------------------------------------------------------------
def validate_sweep_inputs(sweep: dict[str, Any]) -> dict[str, Any]:
    """Verify all planned instructions, schema file, and cell filings exist and match SHA-256."""
    schema_sha_expected = ledger_spec.schema_sha256()
    try:
        planned = ledger_store.planned_cells(sweep)
    except ledger_store.StoreError as exc:
        raise SystemExit(str(exc)) from exc
    if sweep.get("runner_sha256") != run_model.sha256(RUNNER):
        raise SystemExit("this plan uses another runner, instruction or schema revision; create a new packet")
    spath = Path(sweep["schema_path"]).resolve()
    if not spath.is_file() or run_model.sha256(spath) != schema_sha_expected:
        raise SystemExit(f"planned schema file is missing or changed: {spath}")
    instruction_path(sweep)
    verified_filings: dict[str, dict[str, Any]] = {}
    for cid, cell in planned.items():
        _validate_arm_id(cid)
        fpath = _check_not_in_ref(filing_path(cell), f"filing for {cell['id']}")
        if not fpath.is_file():
            raise SystemExit(f"filing missing for cell {cell['id']}: {fpath}")
        fkey = str(fpath)
        if fkey not in verified_filings:
            digest = run_model.sha256(fpath)
            try:
                date_filed = ledger_validate.assigned_filing_date(
                    fpath, cell.get("date_filed"), deal=cell["deal"], sha256=digest,
                )
            except ValueError as exc:
                raise SystemExit(str(exc)) from exc
            verified_filings[fkey] = {
                "path": fkey,
                "deal": cell["deal"],
                "sha256": digest,
                "date_filed": date_filed,
                "bytes": fpath.stat().st_size,
            }
        if verified_filings[fkey]["deal"] != cell["deal"]:
            raise SystemExit(f"filing assigned to different deals: {fpath}")
        if verified_filings[fkey]["sha256"] != cell.get("filing_sha256"):
            raise SystemExit(f"filing SHA-256 changed for cell {cell['id']}: {fpath}")
        if verified_filings[fkey]["date_filed"] != cell.get("date_filed"):
            raise SystemExit(f"SEC filing date changed for cell {cell['id']}: {fpath}")
    return {
        "runner_sha256": run_model.sha256(RUNNER),
        "schema_sha256": schema_sha_expected,
        "verified_filings": len(verified_filings),
    }


def _sweep_instructions_pin(sweep: dict[str, Any] | None, fallback_instruction: Path = INSTRUCTION) -> tuple[str, dict[str, dict[str, str]]]:
    if sweep and isinstance(sweep.get("instructions"), dict) and sweep["instructions"]:
        by_arm: dict[str, dict[str, str]] = {}
        shas: list[str] = []
        for arm_id, rec in sorted(sweep["instructions"].items()):
            path = Path(rec["path"]).resolve()
            sha = run_model.sha256(path)
            by_arm[arm_id] = {"path": str(path), "sha256": sha}
            shas.append(sha)
        unique_shas = sorted(set(shas))
        top_sha = unique_shas[0] if len(unique_shas) == 1 else "multi:" + ",".join(f"{k}={v['sha256'][:12]}" for k, v in sorted(by_arm.items()))
        return top_sha, by_arm
    return run_model.sha256(fallback_instruction), {}


def current_pin(providers, instruction: Path = INSTRUCTION, *, sweep: dict[str, Any] | None = None) -> dict[str, Any]:
    """Each provider's binary, planned instruction(s)/schema, and the runner, as they are now."""
    binaries = {}
    for provider in sorted(providers):
        if not os.environ.get(BINARY_ENV[provider]):
            raise SystemExit(f"set {BINARY_ENV[provider]} to a pinned binary for the whole sweep")
        binary = Path(os.environ[BINARY_ENV[provider]]).resolve()
        if not binary.is_file():
            raise SystemExit(f"{BINARY_ENV[provider]} does not exist: {binary}")
        binaries[provider] = {"path": str(binary), "sha256": run_model.sha256(binary)}
    inst_sha, by_arm = _sweep_instructions_pin(sweep, instruction)
    out: dict[str, Any] = {
        "binaries": binaries,
        "instruction_sha256": inst_sha,
        "runner_sha256": run_model.sha256(RUNNER),
    }
    if by_arm:
        out["instructions"] = by_arm
    if sweep and sweep.get("schema_path"):
        out["schema_sha256"] = run_model.sha256(Path(sweep["schema_path"]))
    return out


def pin_drift(pin: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """What in ``now`` differs from the recorded pin."""
    changed = [key for key in ("instruction_sha256", "runner_sha256") if pin.get(key) != now.get(key)]
    if "schema_sha256" in now and pin.get("schema_sha256") != now.get("schema_sha256"):
        changed.append("schema_sha256")
    for arm_id, rec in (now.get("instructions") or {}).items():
        recorded_arm = (pin.get("instructions") or {}).get(arm_id, {})
        if recorded_arm.get("sha256") != rec.get("sha256"):
            changed.append(f"{arm_id} instruction_sha256")
    for provider, binary in now["binaries"].items():
        recorded = pin.get("binaries", {}).get(provider, {})
        if any(recorded.get(key) != value for key, value in binary.items()):
            changed.append(f"{provider} binary")
    return changed


def pin_sweep(packet: Path, providers, instruction: Path = INSTRUCTION, *, sweep: dict[str, Any] | None = None) -> dict[str, Any]:
    """Record the pin at the first live run; afterwards refuse anything that differs from it."""
    now, recorded = current_pin(providers, instruction, sweep=sweep), packet / "pin.json"
    if recorded.exists():
        changed = pin_drift(read_json(recorded), now)
        if changed:
            raise SystemExit(
                f"{', '.join(changed)} differ from {recorded}; the sweep must use one set of "
                f"binaries, pinned instructions, and one runner"
            )
        return read_json(recorded)
    for binary in now["binaries"].values():
        binary["version"] = subprocess.run(
            [binary["path"], "--version"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    pin = {**now, "recorded_at": now_iso()}
    write_json(recorded, pin)
    return pin


def cell_mismatches(cell: dict[str, Any], run_dir: Path, pin: dict[str, Any], *, expected_mode: str = "extract") -> list[str]:
    """Ways a run folder differs from its planned cell or from the sweep's pin."""
    expected: dict[str, Any] = {
        "mode": expected_mode,
        "filing_name": cell["filing"],
        "date_filed": cell.get("date_filed"),
        "timeout_seconds": cell["timeout_minutes"] * 60,
        "runner_sha256": pin["runner_sha256"],
        **{key: cell[key] for key in (
            "provider", "deal", "model", "effort", "service_tier", "output_format", "filing_sha256",
            "instruction_name", "instruction_sha256", "instruction_version", "schema_sha256", "schema_version",
        )},
    }
    problems = []
    if ((pin.get("instructions") or {}).get(cell["arm_id"], {}).get("sha256") != cell["instruction_sha256"]
            or pin.get("schema_sha256") != cell["schema_sha256"]):
        problems.append("instruction or schema differs from pin")
    status_path = run_dir / "status.json"
    completed = status_path.is_file() and read_json(status_path).get("state") == "completed"
    try:
        run_model.verify_pass(run_dir, expected, completed=completed)
    except ValueError as exc:
        problems.append(str(exc))
    if (run_dir / "command.json").is_file():
        command = read_json(run_dir / "command.json")
        binary = pin.get("binaries", {}).get(cell["provider"], {}).get("sha256")
        problems += [
            f"command {key}"
            for key, value in (("provider_binary_sha256", binary), ("runner_sha256", pin["runner_sha256"]))
            if value is not None and command.get(key) != value
        ]
    return problems


# ---------------------------------------------------------------------------
# Cost estimation & budget cap enforcement
# ---------------------------------------------------------------------------
def is_usd_priced_model(provider: str, model: str) -> bool:
    return provider == "opus" and model in PRICES


def is_usd_priced_cell(cell: dict[str, Any]) -> bool:
    return is_usd_priced_model(str(cell.get("provider", "")), str(cell.get("model", "")))


def assistant_usage(events_path: Path) -> dict[str, int]:
    """Claude token usage from per-message records, for a run ended before its final usage report."""
    by_message: dict[str, dict[str, Any]] = {}
    opener = (
        (lambda p: gzip.open(p, "rt", encoding="utf-8", errors="replace"))
        if events_path.suffix == ".gz"
        else (lambda p: p.open("r", encoding="utf-8", errors="replace"))
    )
    with opener(events_path) as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            message = event.get("message") if isinstance(event, dict) and event.get("type") == "assistant" else None
            if isinstance(message, dict) and message.get("id") and isinstance(message.get("usage"), dict):
                by_message[message["id"]] = message["usage"]
    totals: Counter[str] = Counter()
    for usage in by_message.values():
        totals.update({key: value for key, value in usage.items() if key.endswith("_tokens") and isinstance(value, int)})
        cache = usage.get("cache_creation") or {}
        totals.update({
            "cache_write_1h_tokens": cache.get("ephemeral_1h_input_tokens") or 0,
            "cache_write_5m_tokens": cache.get("ephemeral_5m_input_tokens") or 0,
        })
    return dict(totals)


def repriced_cost(model: str, tokens: dict[str, Any], write_1h: int, write_5m: int) -> float | None:
    prices = PRICES.get(model) or HISTORICAL_PRICES.get(model)
    if not prices or not tokens:
        return None
    unsplit = max((tokens.get("cache_creation_input_tokens") or 0) - write_1h - write_5m, 0)
    cost = (
        (tokens.get("input_tokens") or 0) * prices["input"]
        + (tokens.get("output_tokens") or 0) * prices["output"]
        + (tokens.get("cache_read_input_tokens") or 0) * prices["cache_read"]
        + (write_1h + unsplit) * prices["cache_write_1h"]
        + write_5m * prices["cache_write_5m"]
    )
    return round(cost / 1e6, 4)


def estimate_cell_cost_usd(cell: dict[str, Any], *, is_repair: bool = False) -> float | None:
    """Pre-launch conservative USD cost estimate for one priced JSON cell; ``None`` if unpriced."""
    if not is_usd_priced_cell(cell):
        return None
    prices = PRICES[cell["model"]]
    fpath = filing_path(cell)
    filing_bytes = cell.get("filing_bytes") or (fpath.stat().st_size if fpath.is_file() else 1_300_000)
    inst_path = Path(cell["instruction_path"]) if cell.get("instruction_path") else INSTRUCTION
    inst_bytes = inst_path.stat().st_size if inst_path.is_file() else 35_000
    spath = Path(cell["schema_path"]) if cell.get("schema_path") else None
    schema_bytes = spath.stat().st_size if (spath and spath.is_file()) else 48_000

    prompt_tokens = (inst_bytes + schema_bytes) / 4.0 + max(15_000.0, min(float(filing_bytes) * 0.25, 400_000.0) / 4.0)
    effort_mult = EFFORT_OUTPUT_MULTIPLIER.get(str(cell.get("effort", "high")), 1.0)
    repair_mult = 0.55 if is_repair else 1.0

    usd = (
        (8_000.0 * repair_mult) * prices["input"]
        + (22_000.0 * effort_mult * repair_mult) * prices["output"]
        + (prompt_tokens * (7.0 if is_repair else 12.0)) * prices["cache_read"]
        + (prompt_tokens * (0.6 if is_repair else 1.0)) * prices["cache_write_1h"]
    ) / 1e6
    return round(usd, 4)


def _single_attempt_cost(folder: Path, cell: dict[str, Any], status: dict[str, Any] | None = None) -> dict[str, Any]:
    if status is None:
        status = read_json(folder / "status.json") if (folder / "status.json").is_file() else {}
    provider_info = status.get("provider") or {}
    usage = status.get("usage") or {}
    tokens = dict(usage.get("tokens") or {})
    write_1h = int(provider_info.get("cache_write_1h_tokens") or 0)
    write_5m = int(provider_info.get("cache_write_5m_tokens") or 0)
    partial = cell.get("provider") == "opus" and (
        status.get("state") in ("timed_out", "cancelled") or not tokens
    )
    if partial:
        ev_src = next((p for p in (folder / "events.jsonl.gz", folder / "events.jsonl") if p.is_file()), None)
        if ev_src is not None:
            recovered = assistant_usage(ev_src)
            if recovered:
                tokens = recovered
                write_1h = int(tokens.pop("cache_write_1h_tokens", 0))
                write_5m = int(tokens.pop("cache_write_5m_tokens", 0))
    reported_raw = usage.get("cost_usd")
    reported = (float(reported_raw) if type(reported_raw) in (int, float)
                and math.isfinite(reported_raw) and reported_raw >= 0 else None)
    repriced = repriced_cost(cell["model"], tokens, write_1h, write_5m)
    candidates = [c for c in (reported, repriced) if c is not None]
    effective = round(max(candidates), 4) if candidates else None
    return {
        "cost_reported": round(reported, 4) if reported is not None else None,
        "cost_repriced": repriced,
        "cost_usd": effective,
        "partial": bool(partial),
        "tokens": tokens,
        "write_1h": write_1h,
        "write_5m": write_5m,
    }


def actual_cell_cost_usd(folder: Path, cell: dict[str, Any], status: dict[str, Any] | None = None) -> float | None:
    """Sum known spend, preserving unknown when neither pass has any cost evidence."""
    costs = [_single_attempt_cost(folder, cell, status)["cost_usd"]]
    if (folder / "pass1" / "status.json").is_file():
        costs.append(_single_attempt_cost(folder / "pass1", cell)["cost_usd"])
    known = [c for c in costs if c is not None]
    return round(sum(known), 4) if known else None


def packet_incurred_spend_usd(
    packet: Path,
    runs_dir: Path | None = None,
    cells_by_id: dict[str, dict[str, Any]] | None = None,
) -> float:
    """Cumulative actual USD spend across recorded runs, archived retries, and unrecorded run folders."""
    total = 0.0
    recorded_ids: set[str] = set()
    for sub in ("runs", "retried", "retried-repairs"):
        for receipt_path in sorted((packet / sub).glob("*/receipt.json")):
            rec = read_json(receipt_path)
            cell = rec.get("cell") or {}
            if sub == "runs" and cell.get("id"):
                recorded_ids.add(cell["id"])
            if sub == "retried-repairs":
                # The shared first pass is charged to the active cell exactly once.
                total += _single_attempt_cost(receipt_path.parent, cell)["cost_usd"] or 0.0
            elif isinstance(rec.get("cost_usd"), (int, float)):
                total += float(rec["cost_usd"])
            else:
                total += actual_cell_cost_usd(receipt_path.parent, cell) or 0.0
    if runs_dir and runs_dir.is_dir() and cells_by_id:
        for cid, cell in cells_by_id.items():
            if cid in recorded_ids:
                continue
            for suffix in ("", "-repair"):
                rdir = runs_dir / f"{cid}{suffix}"
                if (rdir / "status.json").is_file():
                    total += actual_cell_cost_usd(rdir, cell) or 0.0
    return round(total, 4)


def validate_budget(
    pending_cells: list[dict[str, Any]],
    *,
    max_cost_usd: float | None,
    allow_unpriced_provider: bool = False,
    max_cells: int | None = None,
    incurred_usd: float = 0.0,
    active_cells: list[dict[str, Any]] | None = None,
    already_recorded_cells: int = 0,
    repair_retries: set[str] | None = None,
) -> dict[str, Any]:
    """Enforce pre-launch spend ceiling, unpriced-provider guard, and ``--max-cells`` cap."""
    if max_cost_usd is not None and (not math.isfinite(max_cost_usd) or max_cost_usd <= 0):
        raise SystemExit("--max-cost-usd must be a positive finite number")
    if max_cells is not None and max_cells < 1:
        raise SystemExit("--max-cells must be >= 1")

    in_scope = [*(active_cells or []), *pending_cells]
    unpriced_cells = [c for c in in_scope if not is_usd_priced_cell(c)]
    priced_cells = [c for c in in_scope if is_usd_priced_cell(c)]
    unpriced_providers = sorted({c["provider"] for c in unpriced_cells})

    if max_cost_usd is not None and unpriced_cells and (not allow_unpriced_provider or max_cells is None):
        raise SystemExit(
            f"unpriced provider(s) ({', '.join(unpriced_providers)}) lack USD cost telemetry under "
            f"--max-cost-usd {max_cost_usd:.2f}; pass both --allow-unpriced-provider and --max-cells N "
            f"to explicitly bound unpriced cell launches"
        )

    total_cells_required = already_recorded_cells + len(in_scope)
    if max_cells is not None and total_cells_required > max_cells:
        raise SystemExit(
            f"planned sweep requires {total_cells_required} cell(s) "
            f"(recorded={already_recorded_cells}, pending={len(in_scope)}), exceeding --max-cells {max_cells}"
        )

    per_cell_estimates = {
        c["id"]: estimate_cell_cost_usd(c, is_repair=c["id"] in (repair_retries or ())) for c in in_scope
    }
    estimated_pending_usd = round(sum(est for est in per_cell_estimates.values() if est is not None), 4)
    projected_total_usd = round(incurred_usd + estimated_pending_usd, 4)

    if max_cost_usd is not None:
        if incurred_usd >= max_cost_usd and in_scope:
            raise SystemExit(
                f"incurred spend ${incurred_usd:.4f} has already reached --max-cost-usd ${max_cost_usd:.2f}; "
                f"refusing to launch {len(in_scope)} remaining cell(s)"
            )
        if projected_total_usd > max_cost_usd:
            raise SystemExit(
                f"estimated total spend ${projected_total_usd:.4f} "
                f"(incurred ${incurred_usd:.4f} + estimated pending ${estimated_pending_usd:.4f}) "
                f"exceeds --max-cost-usd ${max_cost_usd:.2f}"
            )

    return {
        "max_cost_usd": max_cost_usd,
        "allow_unpriced_provider": bool(allow_unpriced_provider),
        "max_cells": max_cells,
        "already_recorded_cells": already_recorded_cells,
        "priced_pending_cells": len(priced_cells),
        "unpriced_pending_cells": len(unpriced_cells),
        "unpriced_providers": unpriced_providers,
        "incurred_usd": round(incurred_usd, 4),
        "estimated_pending_usd": estimated_pending_usd,
        "projected_total_usd": projected_total_usd,
        "per_cell_estimates_usd": per_cell_estimates,
    }


# ---------------------------------------------------------------------------
# Event auditing, command building, recording, and 1-pass auto-repair
# ---------------------------------------------------------------------------
def build_prepare_argv(
    cell: dict[str, Any],
    run_dir: Path,
    sweep: dict[str, Any],
    *,
    repair_from: Path | None = None,
    report_path: Path | None = None,
) -> list[str]:
    """Build exact ``run_model.py prepare`` arguments for a JSON cell (extract or 1-pass repair)."""
    inst = cell_instruction_path(cell, sweep)
    inst_name = cell.get("instruction_name") or run_model.INSTRUCTION_NAME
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
        "--instruction", str(inst),
    ]
    if inst_name != run_model.INSTRUCTION_NAME:
        argv += ["--instruction-name", inst_name]
    if cell.get("date_filed"):
        argv += ["--date-filed", cell["date_filed"]]
    schema_src = cell.get("schema_path") or sweep.get("schema_path")
    if schema_src:
        argv += ["--schema-file", str(Path(schema_src).resolve())]
    elif cell.get("needs_schema_file"):
        raise SystemExit(f"cell {cell['id']} requires schema_path but none is recorded in plan")
    if cell["provider"] == "sol" and "service_tier" in cell:
        argv += ["--service-tier", cell["service_tier"] or "standard"]
    if cell_needs_filing_dir(cell):
        argv += ["--filing-dir", str(Path(cell["filing_dir"]).resolve())]
    if repair_from is not None:
        if report_path is None:
            raise SystemExit("repair_from requires report_path")
        argv += ["--repair-from", str(repair_from.resolve()), "--report", str(report_path.resolve())]
    return argv


def build_launch_argv(
    cell: dict[str, Any],
    run_dir: Path,
    *,
    approve_paid: bool = False,
    dry_run: bool = False,
) -> list[str]:
    """Build exact ``run_model.py launch`` arguments for a cell."""
    argv = ["launch", "--provider", cell["provider"], "--run-dir", str(run_dir)]
    if dry_run:
        argv.append("--dry-run")
    if approve_paid:
        argv.append("--approve-paid")
    return argv


def _copy_run_artifacts(src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for name in RECEIPT_FILES:
        if (src_dir / name).is_file():
            shutil.copy2(src_dir / name, dst_dir / name)
    events = src_dir / "events.jsonl"
    if events.is_file():
        with events.open("rb") as source, gzip.open(dst_dir / "events.jsonl.gz", "wb") as target:
            shutil.copyfileobj(source, target)


def needs_auto_repair(
    cell: dict[str, Any],
    run_dir: Path,
    status: dict[str, Any],
    validation_report: ledger_validate.ValidationReport | None,
    *,
    auto_repair_once: bool,
    repair_attempted: bool,
) -> bool:
    """True iff a Pass 1 JSON cell completed with mechanical errors and is eligible for 1 repair pass."""
    if not auto_repair_once or repair_attempted:
        return False
    if status.get("state") != "completed" or not status.get("json_valid"):
        return False
    if validation_report is None or validation_report.error_count == 0:
        return False
    deal = cell["deal"]
    json_src = run_dir / "extraction" / f"{deal}.json"
    if not json_src.is_file() or (run_dir / "extraction" / f"{deal}.pre_repair.json").exists():
        return False
    try:
        run_model.check_repair_source(json_src, deal)
    except SystemExit:
        return False
    return True


def record(
    cell: dict[str, Any],
    run_dir: Path,
    packet: Path,
    pin: dict[str, Any],
    *,
    pass1_run_dir: Path | None = None,
    pass1_report: ledger_validate.ValidationReport | None = None,
) -> dict[str, Any]:
    """Copy a finished run into the packet and validate its JSON ledger outside the sandbox."""
    dest = packet / "runs" / cell["id"]
    dest.mkdir(parents=True, exist_ok=True)
    deal = cell["deal"]
    is_repaired_run = pass1_run_dir is not None

    if pass1_run_dir is not None:
        pass1_dest = dest / "pass1"
        _copy_run_artifacts(pass1_run_dir, pass1_dest)
        pass1_json = pass1_run_dir / "extraction" / f"{deal}.json"
        if pass1_json.is_file() and not pass1_json.is_symlink():
            shutil.copy2(pass1_json, dest / f"{deal}.pre_repair.json")
            if pass1_report is None:
                pass1_report = ledger_validate.validate_file(
                    pass1_json, filing_path=pass1_run_dir / "input" / "raw_filing" / cell["filing"],
                    date_filed=cell.get("date_filed"),
                )
        if pass1_report is not None:
            pass1_report.write_report(pass1_dest / "validation_report.json")
            pass1_report.write_mechanical_errors(pass1_dest / "mechanical_errors.json")

    _copy_run_artifacts(run_dir, dest)
    status = read_json(run_dir / "status.json")
    metadata = read_json(run_dir / "metadata.json") if (run_dir / "metadata.json").is_file() else {}

    events_main = run_dir / "events.jsonl"
    audited = audit_events(events_main) if events_main.is_file() else {"network_commands": [], "web_or_delegation": []}
    if pass1_run_dir is not None and (pass1_run_dir / "events.jsonl").is_file():
        p1_audit = audit_events(pass1_run_dir / "events.jsonl")
        audited = {
            "network_commands": [*p1_audit["network_commands"], *audited["network_commands"]],
            "web_or_delegation": [*p1_audit["web_or_delegation"], *audited["web_or_delegation"]],
        }

    mismatches = cell_mismatches(cell, run_dir, pin, expected_mode="repair" if is_repaired_run else "extract")
    if pass1_run_dir is not None:
        mismatches = [
            *(f"pass1 {m}" for m in cell_mismatches(cell, pass1_run_dir, pin, expected_mode="extract")),
            *mismatches,
        ]
        if (read_json(pass1_run_dir / "status.json").get("state") != "completed" or pass1_json.is_symlink()
                or not pass1_json.is_file() or metadata.get("repaired_from_sha256") != run_model.sha256(pass1_json)):
            mismatches.append("repair source differs from the completed first pass")

    json_candidate = run_dir / "extraction" / f"{deal}.json"
    # Keep the first pass as evidence. A failed repair never becomes a completed first pass.
    completed = status.get("state") == "completed" and not status.get("failure_reason")
    use_json = json_candidate if completed and not mismatches and not any(audited.values()) else None
    evidence = {}
    if use_json:
        try:
            evidence = ledger_store.evidence_hashes(dest, repaired=is_repaired_run)
        except (OSError, ledger_store.StoreError) as exc:
            mismatches.append(str(exc))
            use_json = None

    pre_repair_dest = dest / f"{deal}.pre_repair.json"
    receipt: dict[str, Any] = {
        "cell": cell,
        "output_format": "json",
        "state": status.get("state"),
        "failure_reason": status.get("failure_reason"),
        "usage_limit_resets_at": status.get("usage_limit_resets_at"),
        "usage_limit_message": status.get("usage_limit_message"),
        **{key: metadata.get(key) for key in (
            "schema_version", "schema_sha256", "instruction_version", "instruction_sha256", "filing_sha256", "date_filed"
        )},
        "mismatches": mismatches,
        "evidence_sha256": evidence,
        **audited,
        "json_sha256": None,
        "output_path": None,
        "check_summary": None,
        "checker_version": None,
        "ledger_schema": None,
        "quote_stats": None,
        "repair": {
            "attempted": bool(is_repaired_run),
            "repaired": bool(is_repaired_run and use_json == json_candidate),
            "fallback_to_pass1": False,
            "repair_depth": 1 if is_repaired_run else 0,
            "pass1_mechanical_errors": pass1_report.error_count if pass1_report is not None else None,
            "final_mechanical_errors": None,
            "pre_repair_path": str(pre_repair_dest) if pre_repair_dest.is_file() else None,
            "pre_repair_sha256": run_model.sha256(pre_repair_dest) if pre_repair_dest.is_file() else None,
            "repair_state": status.get("state") if is_repaired_run else None,
            "repair_failure_reason": status.get("failure_reason") if is_repaired_run else None,
        },
        "cost_usd": None,
        "recorded_at": now_iso(),
    }

    ext_dest = dest / "extraction"
    if use_json is not None:
        ext_dest.mkdir(parents=True, exist_ok=True)
        output = ext_dest / f"{deal}.json"
        shutil.copy2(use_json, output)
        validation = read_json(run_dir / "validation.json")
        receipt["json_sha256"] = run_model.sha256(output)
        if receipt["json_sha256"] != validation.get("sha256"):
            mismatches.append("output changed during recording")
        receipt["output_path"] = str(output)
        val_report = ledger_validate.validate_file(
            output, filing_path=run_dir / "input" / "raw_filing" / cell["filing"],
            date_filed=cell.get("date_filed"), out_dir=dest
        )
        receipt["check_summary"] = {
            "errors": val_report.error_count,
            "warnings": val_report.warning_count,
            "mechanical_errors": val_report.error_count,
            "semantic_warnings": val_report.warning_count,
            "ok": val_report.ok,
            "quote_match_rate": val_report.quote_stats.match_rate,
        }
        receipt["checker_version"] = ledger_validate.CHECKER_VERSION
        receipt["ledger_schema"] = validation.get("schema_version")
        receipt["quote_stats"] = val_report.quote_stats.to_dict()
        receipt["repair"]["final_mechanical_errors"] = val_report.error_count

    receipt["cost_usd"] = actual_cell_cost_usd(dest, cell, status)
    write_json(dest / "receipt.json", receipt)
    return receipt


def check_repair_retry(receipt: dict[str, Any], runs_dir: Path) -> None:
    """Never turn a failed repair into a new extraction or a repair of a repair."""
    cell, repair = receipt["cell"], receipt["repair"]
    source = runs_dir / cell["id"] / "extraction" / f"{cell['deal']}.json"
    run_model.check_repair_source(source, cell["deal"])
    repair_dir = runs_dir / f"{cell['id']}-repair"
    status_file = repair_dir / "status.json"
    status = read_json(status_file) if status_file.is_file() else {}
    if (source.parent.is_symlink() or source.parent.parent.is_symlink() or repair_dir.is_symlink()
            or not repair.get("attempted") or repair.get("repair_state") != "failed"
            or status.get("state") != "failed" or status.get("failure_reason") != receipt.get("failure_reason")
            or receipt.get("state") != "failed" or receipt.get("failure_reason") not in RETRYABLE
            or repair.get("repair_depth") != 1 or repair.get("repaired")
            or repair.get("pre_repair_sha256") != run_model.sha256(source)
            or any(receipt.get(key) for key in ("mismatches", "network_commands", "web_or_delegation"))):
        raise SystemExit(f"cannot safely retry repair of {cell['id']}: check the failed receipt and first pass")


def _archive_cell_attempt(cell_id: str, packet: Path, runs_dir: Path, *, repair_only: bool = False) -> int:
    archive = "retried-repairs" if repair_only else "retried"
    attempt = 1 + len(list((packet / archive).glob(f"{cell_id}-attempt*")))
    receipt_dir = packet / "runs" / cell_id
    for suffix in (("-repair",) if repair_only else ("", "-repair")):
        rdir = runs_dir / f"{cell_id}{suffix}"
        if rdir.exists():
            (runs_dir / archive).mkdir(parents=True, exist_ok=True)
            rdir.rename(runs_dir / archive / f"{cell_id}{suffix}-attempt{attempt}")
    if receipt_dir.exists():
        (packet / archive).mkdir(parents=True, exist_ok=True)
        receipt_dir.rename(packet / archive / f"{cell_id}-attempt{attempt}")
    return attempt


def _started(folder: Path) -> bool:
    return (folder / "launch.json").is_file() or (folder / "status.json").is_file()


def _launch_count(packet: Path, runs_dir: Path, cells: list[dict[str, Any]]) -> int:
    """Count each provider launch once, including repairs, retries and work in progress."""
    launches = sum(1 for _ in (packet / "retried-repairs").glob("*/receipt.json"))
    for path in (packet / "retried").glob("*/receipt.json"):
        launches += 1 + int(bool((read_json(path).get("repair") or {}).get("attempted")))
    for cell in cells:
        cid = cell["id"]
        path = packet / "runs" / cid / "receipt.json"
        if path.exists():
            launches += 1 + int(bool((read_json(path).get("repair") or {}).get("attempted")))
        else:
            launches += int(_started(runs_dir / cid)) + int(_started(runs_dir / f"{cid}-repair"))
    return launches


def retry_failed(packet: Path, runs_dir: Path, selected: set[str]) -> dict[str, dt.datetime]:
    """Move retryable failures aside so their cells run again; return active usage-limit cooldowns."""
    cooldowns: dict[str, dt.datetime] = {}
    now = now_utc()
    for receipt_path in sorted((packet / "runs").glob("*/receipt.json")):
        receipt = read_json(receipt_path)
        if receipt_path.parent.name not in selected:
            continue
        cell = receipt["cell"]
        cell_id = cell["id"]
        if receipt.get("failure_reason") == "usage_limit":
            anchor = receipt.get("recorded_at") or now
            until_dt = usage_limit_cooldown_until(receipt, now=anchor)
            if until_dt > now:
                prev = cooldowns.get(cell["provider"])
                cooldowns[cell["provider"]] = max(prev, until_dt) if prev else until_dt
        if (receipt.get("repair") or {}).get("attempted"):
            # Leave this receipt in place until the replacement repair is ready.
            check_repair_retry(receipt, runs_dir)
            continue
        attempt = _archive_cell_attempt(cell_id, packet, runs_dir)
        print(f"retrying {cell_id} (earlier attempt kept as attempt {attempt})", flush=True)
    return cooldowns


def run_command(pin: dict[str, Any], *argv: str) -> None:
    env = {**os.environ, **{BINARY_ENV[provider]: binary["path"] for provider, binary in pin["binaries"].items()}}
    subprocess.run([sys.executable, str(RUNNER), *argv], check=True, stdout=subprocess.DEVNULL, env=env)


def worker_alive(run_dir: Path) -> bool:
    try:
        pid = read_json(run_dir / "launch.json")["launcher_pid"]
        if not isinstance(pid, int) or pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, SystemError, KeyError, ValueError, TypeError):
        return False


def _dry_run_summary(
    packet: Path,
    runs_dir: Path,
    sweep: dict[str, Any],
    pending: list[dict[str, Any]],
    budget: dict[str, Any],
    *,
    auto_repair_once: bool,
) -> dict[str, Any]:
    providers = sorted({cell["provider"] for cell in sweep["cells"]})
    binaries_info: dict[str, Any] = {}
    for prov in providers:
        env_var = BINARY_ENV[prov]
        raw_bin = os.environ.get(env_var)
        if raw_bin:
            bpath = Path(raw_bin).resolve()
            if not bpath.is_file():
                raise SystemExit(f"{env_var} points to missing binary: {bpath}")
            binaries_info[prov] = {"env": env_var, "path": str(bpath), "sha256": run_model.sha256(bpath), "pinned": True}
        else:
            binaries_info[prov] = {"env": env_var, "path": None, "sha256": None, "pinned": False}

    if (packet / "pin.json").is_file() and all(info["pinned"] for info in binaries_info.values()):
        inst = instruction_path(sweep)
        changed = pin_drift(read_json(packet / "pin.json"), current_pin(providers, inst, sweep=sweep))
        if changed:
            raise SystemExit(f"pin drift detected against {packet / 'pin.json'}: {', '.join(changed)}")

    planned_cells = []
    for cell in pending:
        rdir = runs_dir / cell["id"]
        receipt = packet / "runs" / cell["id"] / "receipt.json"
        retry = receipt.exists()
        retry_repair = retry and (read_json(receipt).get("repair") or {}).get("attempted")
        resume = not retry and _started(rdir)
        phase = "repair" if retry_repair or (resume and _started(runs_dir / f"{cell['id']}-repair")) else "extract"
        prepared = not retry and (rdir / "metadata.json").is_file()
        planned_cells.append({
            "id": cell["id"],
            "action": "resume" if resume else "retry" if retry else "start",
            "phase": phase,
            "deal": cell["deal"],
            "arm_id": cell.get("arm_id") or cell["arm"],
            "output_format": "json",
            "provider": cell["provider"],
            "model": cell["model"],
            "effort": cell["effort"],
            "filing": str(filing_path(cell)),
            "filing_sha256": cell.get("filing_sha256") or run_model.sha256(filing_path(cell)),
            "instruction": str(cell_instruction_path(cell, sweep)),
            "instruction_name": cell.get("instruction_name") or run_model.INSTRUCTION_NAME,
            "instruction_version": cell["instruction_version"],
            "instruction_sha256": cell.get("instruction_sha256") or run_model.sha256(cell_instruction_path(cell, sweep)),
            "needs_schema_file": True,
            "schema_version": cell["schema_version"],
            "schema_sha256": cell.get("schema_sha256") or sweep.get("schema_sha256"),
            "estimated_cost_usd": budget["per_cell_estimates_usd"].get(cell["id"]),
            "prepare_command": None if prepared or resume or retry_repair else [sys.executable, str(RUNNER), *build_prepare_argv(cell, rdir, sweep)],
            "launch_command": None if resume or retry_repair else [sys.executable, str(RUNNER), *build_launch_argv(cell, rdir, approve_paid=True)],
        })

    return {
        "dry_run": True,
        "executed": False,
        "spend_incurred_usd": budget["incurred_usd"],
        "packet": str(packet),
        "runs_dir": str(runs_dir),
        "runner_sha256": run_model.sha256(RUNNER),
        "schema_path": sweep.get("schema_path"),
        "schema_sha256": sweep.get("schema_sha256"),
        "auto_repair_once": bool(auto_repair_once),
        "binaries": binaries_info,
        "total_planned_cells": len(sweep["cells"]),
        "pending_cells": len(pending),
        "budget": budget,
        "cells": planned_cells,
    }


def run(args: argparse.Namespace) -> None:
    dry_run = bool(getattr(args, "dry_run", False))
    approve_paid = bool(getattr(args, "approve_paid", False))
    auto_repair_once = bool(getattr(args, "auto_repair_once", True))
    max_cost_usd = getattr(args, "max_cost_usd", None)
    allow_unpriced = bool(getattr(args, "allow_unpriced_provider", False))
    max_cells = getattr(args, "max_cells", None)

    if getattr(args, "concurrency", 1) < 1:
        raise SystemExit("--concurrency must be >= 1")

    packet = _check_packet_path(Path(args.packet))
    if not (packet / "plan.json").is_file():
        raise SystemExit(f"plan.json is missing in {packet}")
    sweep = read_json(packet / "plan.json")
    validate_sweep_inputs(sweep)
    runs_dir = Path(args.runs_dir or run_model.RUNS / packet.name).resolve()

    cells_by_id = {c["id"]: c for c in sweep["cells"]}
    wanted = set(_split_csv_tokens(args.only)) if args.only else None

    def _matches_filter(cell: dict[str, Any]) -> bool:
        if wanted is None:
            return True
        tags = {cell["id"], cell["arm"], cell.get("arm_id"), cell["deal"], cell["provider"]}
        return bool(wanted & {t for t in tags if t})

    if wanted is not None and not any(map(_matches_filter, sweep["cells"])):
        raise SystemExit("--only matches no planned jobs")
    retried_eligible = set()
    repair_retries: set[str] = set()
    for path in (packet / "runs").glob("*/receipt.json"):
        receipt = read_json(path)
        cell = cells_by_id.get(path.parent.name)
        if not cell or receipt.get("cell") != cell:
            raise SystemExit(f"receipt differs from the plan: {path}")
        if args.retry_failed and _matches_filter(cell) and receipt.get("failure_reason") in RETRYABLE:
            if (receipt.get("repair") or {}).get("attempted"):
                if not auto_repair_once:
                    continue
                check_repair_retry(receipt, runs_dir)
                repair_retries.add(cell["id"])
            retried_eligible.add(cell["id"])
    launched_cells = _launch_count(packet, runs_dir, sweep["cells"])
    pending = [
        cell for cell in sweep["cells"]
        if (not (packet / "runs" / cell["id"] / "receipt.json").exists() or cell["id"] in retried_eligible)
        and _matches_filter(cell)
    ]
    new_cells = [c for c in pending if c["id"] in retried_eligible or not _started(runs_dir / c["id"])]
    incurred_usd = packet_incurred_spend_usd(packet, runs_dir, cells_by_id)
    budget = validate_budget(
        new_cells,
        max_cost_usd=max_cost_usd,
        allow_unpriced_provider=allow_unpriced,
        max_cells=max_cells,
        incurred_usd=incurred_usd,
        already_recorded_cells=launched_cells,
        repair_retries=repair_retries,
    )

    if dry_run:
        summary = _dry_run_summary(
            packet,
            runs_dir,
            sweep,
            pending,
            budget,
            auto_repair_once=auto_repair_once,
        )
        print(json.dumps(summary, indent=2, sort_keys=True))
        return

    if not approve_paid:
        raise SystemExit(
            "refusing paid sweep run without --approve-paid "
            "(explicit approval is required; pass --dry-run to validate plan and budget without launching)"
        )

    inst = instruction_path(sweep)
    providers = {cell["provider"] for cell in sweep["cells"]}
    pin = pin_sweep(packet, providers, inst, sweep=sweep)
    provider_cooldowns = retry_failed(packet, runs_dir, retried_eligible) if retried_eligible else {}

    pending.sort(key=lambda cell: not _started(runs_dir / cell["id"]))
    versions = ", ".join(binary.get("version", provider) for provider, binary in pin["binaries"].items())
    print(f"{len(pending)} cells to run with concurrency {args.concurrency}; binaries {versions}", flush=True)

    active: dict[str, dict[str, Any]] = {}
    repair_attempted_ids: set[str] = set()
    usage_limit_retries: Counter[str] = Counter()
    consecutive_retryable = 0
    budget_stopped = False

    while pending or active:
        now = now_utc()
        idx = 0
        while idx < len(pending) and len(active) < args.concurrency:
            cell = pending[idx]
            prov = cell["provider"]
            cooldown_until = provider_cooldowns.get(prov)
            run_dir = runs_dir / cell["id"]
            already_started = _started(run_dir)
            repair_dir = runs_dir / f"{cell['id']}-repair"
            retry_repair = cell["id"] in repair_retries
            if retry_repair and not already_started:
                raise SystemExit(f"missing completed first pass for {cell['id']}")
            if not already_started and _started(repair_dir):
                raise SystemExit(f"repair without a first pass: {repair_dir}")

            if (retry_repair or not already_started) and cooldown_until is not None and now < cooldown_until:
                idx += 1
                continue

            if not already_started:
                if max_cells is not None and launched_cells >= max_cells:
                    print(f"reached --max-cells {max_cells}; starting no more cells.", flush=True)
                    pending.clear()
                    budget_stopped = True
                    break
                if max_cost_usd is not None:
                    cur_spend = packet_incurred_spend_usd(packet, runs_dir, cells_by_id)
                    active_est = sum(
                        estimate_cell_cost_usd(entry["cell"], is_repair=entry["is_repair"]) or 0.0
                        for entry in active.values()
                    )
                    next_est = estimate_cell_cost_usd(cell) or 0.0
                    if cur_spend >= max_cost_usd or (cur_spend + active_est + next_est) > max_cost_usd:
                        print(
                            f"spend ceiling --max-cost-usd ${max_cost_usd:.2f} reached "
                            f"(incurred=${cur_spend:.4f}, active_est=${active_est:.4f}, next_est=${next_est:.4f}); "
                            f"starting no more cells.",
                            flush=True,
                        )
                        pending.clear()
                        budget_stopped = True
                        break

                changed = pin_drift(pin, current_pin(providers, inst, sweep=sweep))
                if changed:
                    raise SystemExit(f"{', '.join(changed)} changed during the sweep; stopping before {cell['id']}")
                if not (run_dir / "metadata.json").exists():
                    run_command(pin, *build_prepare_argv(cell, run_dir, sweep))
                problems = cell_mismatches(cell, run_dir, pin, expected_mode="extract")
                if problems:
                    raise SystemExit(
                        f"{run_dir} does not match its planned cell ({', '.join(problems)}); "
                        f"move it aside and run again"
                    )
                run_command(pin, *build_launch_argv(cell, run_dir, approve_paid=True))
                launched_cells += 1

            pending.pop(idx)
            if not retry_repair and _started(repair_dir):
                repair_attempted_ids.add(cell["id"])
                active[cell["id"]] = {
                    "cell": cell,
                    "run_dir": repair_dir,
                    "is_repair": True,
                    "pass1_run_dir": run_dir,
                    "pass1_report": None,
                }
            else:
                active[cell["id"]] = {
                    "cell": cell,
                    "run_dir": run_dir,
                    "is_repair": False,
                    "pass1_run_dir": None,
                    "pass1_report": None,
                }
            print(f"{now_iso()} started {cell['id']}", flush=True)

        if not active and pending:
            waits = [
                compute_usage_limit_wait(provider_cooldowns[c["provider"]], now=now_utc())
                for c in pending
                if c["provider"] in provider_cooldowns
            ]
            time.sleep(min(args.poll, max(0.1, min(waits))) if waits else args.poll)
            continue

        if active:
            time.sleep(args.poll)

        for cell_id, entry in list(active.items()):
            cell = entry["cell"]
            run_dir = entry["run_dir"]
            status_path = run_dir / "status.json"
            status_doc = read_json(status_path) if status_path.exists() else {}
            state = status_doc.get("state")
            if state not in TERMINAL_STATES:
                if worker_alive(run_dir):
                    continue
                time.sleep(5)
                status_doc = read_json(status_path) if status_path.exists() else {}
                state = status_doc.get("state")
                if state not in TERMINAL_STATES:
                    raise SystemExit(f"worker for {cell_id} exited without a final status; inspect {run_dir}")

            # Reattaching to a job incurs no new charge. Its next launch still needs a budget.
            may_follow_up = max_cost_usd is None or is_usd_priced_cell(cell) or (allow_unpriced and max_cells is not None)
            if may_follow_up and not entry["is_repair"] and state == "completed" and status_doc.get("json_valid"):
                pass1_json = run_dir / "extraction" / f"{cell['deal']}.json"
                val_report = None
                if auto_repair_once and pass1_json.is_file() and not pass1_json.is_symlink():
                    val_report = ledger_validate.validate_file(
                        pass1_json, filing_path=run_dir / "input" / "raw_filing" / cell["filing"],
                        date_filed=cell.get("date_filed"),
                    )
                if val_report is not None and needs_auto_repair(
                    cell,
                    run_dir,
                    status_doc,
                    val_report,
                    auto_repair_once=auto_repair_once,
                    repair_attempted=(cell_id in repair_attempted_ids),
                ):
                    can_launch_repair = not cell_mismatches(cell, run_dir, pin)
                    if can_launch_repair and any(audit_events(run_dir / "events.jsonl").values()):
                        can_launch_repair = False
                    if max_cells is not None:
                        reserved = sum(not _started(runs_dir / c["id"]) for c in pending)
                        if launched_cells + reserved >= max_cells:
                            can_launch_repair = False
                            print(f"{now_iso()} no launch left under --max-cells for repair of {cell_id}", flush=True)
                    if max_cost_usd is not None:
                        cur_spend = packet_incurred_spend_usd(packet, runs_dir, cells_by_id)
                        other_active_est = sum(
                            estimate_cell_cost_usd(other["cell"], is_repair=other["is_repair"]) or 0.0
                            for oid, other in active.items()
                            if oid != cell_id
                        )
                        repair_est = estimate_cell_cost_usd(cell, is_repair=True) or 0.0
                        if cur_spend >= max_cost_usd or (cur_spend + other_active_est + repair_est) > max_cost_usd:
                            can_launch_repair = False
                            print(
                                f"{now_iso()} skipping auto-repair for {cell_id}: would breach --max-cost-usd ${max_cost_usd:.2f}",
                                flush=True,
                            )
                    if can_launch_repair:
                        cooldown = provider_cooldowns.get(cell["provider"])
                        if cooldown and now_utc() < cooldown:
                            continue
                        changed = pin_drift(pin, current_pin(providers, inst, sweep=sweep))
                        if changed:
                            raise SystemExit(f"{', '.join(changed)} changed before repair of {cell_id}")
                        repair_attempted_ids.add(cell_id)
                        mech_path = run_dir / run_model.REPAIR_REPORT_NAME
                        val_report.write_mechanical_errors(mech_path)
                        repair_dir = runs_dir / f"{cell_id}-repair"
                        if cell_id in repair_retries:
                            check_repair_retry(read_json(packet / "runs" / cell_id / "receipt.json"), runs_dir)
                            _archive_cell_attempt(cell_id, packet, runs_dir, repair_only=True)
                            repair_retries.remove(cell_id)
                        if not (repair_dir / "metadata.json").exists():
                            run_command(
                                pin, *build_prepare_argv(cell, repair_dir, sweep, repair_from=pass1_json, report_path=mech_path)
                            )
                        problems = cell_mismatches(cell, repair_dir, pin, expected_mode="repair")
                        repair_meta = read_json(repair_dir / "metadata.json")
                        if (repair_meta.get("repaired_from_sha256") != run_model.sha256(pass1_json)
                                or repair_meta.get("report_sha256") != run_model.sha256(mech_path)):
                            problems.append("first-pass output or validation report changed")
                        if problems:
                            raise SystemExit(f"{repair_dir} does not match repair contract ({', '.join(problems)})")
                        run_command(pin, *build_launch_argv(cell, repair_dir, approve_paid=True))
                        launched_cells += 1
                        active[cell_id] = {
                            "cell": cell,
                            "run_dir": repair_dir,
                            "is_repair": True,
                            "pass1_run_dir": run_dir,
                            "pass1_report": val_report,
                        }
                        print(
                            f"{now_iso()} auto-repair (1-pass) started for {cell_id} "
                            f"({val_report.error_count} mechanical error(s))",
                            flush=True,
                        )
                        continue

            if cell_id in repair_retries:
                raise SystemExit(f"cannot retry repair of {cell_id} under the current checks or budget")
            receipt = record(
                cell,
                run_dir,
                packet,
                pin,
                pass1_run_dir=entry["pass1_run_dir"],
                pass1_report=entry["pass1_report"],
            )
            del active[cell_id]
            print(
                f"{now_iso()} finished {cell_id}: {receipt['state']} {receipt['failure_reason'] or ''} "
                f"checker={receipt['check_summary']}",
                flush=True,
            )

            if receipt["state"] == "cancelled":
                continue

            # A failed repair never restarts the paid first pass.
            run_failure = status_doc.get("failure_reason")
            if run_failure == "usage_limit":
                until_dt = usage_limit_cooldown_until(status_doc)
                prev_cd = provider_cooldowns.get(cell["provider"])
                provider_cooldowns[cell["provider"]] = max(prev_cd, until_dt) if prev_cd else until_dt
                wait_s = compute_usage_limit_wait(until_dt)
                print(
                    f"{now_iso()} usage_limit on {cell['provider']} ({cell_id}); "
                    f"cooldown until {until_dt.isoformat()} ({wait_s:.1f}s)",
                    flush=True,
                )

            consecutive_retryable = consecutive_retryable + 1 if run_failure in RETRYABLE else 0
            if (
                receipt["failure_reason"] == "usage_limit"
                and may_follow_up
                and not entry["is_repair"]
                and (max_cells is None or launched_cells + sum(not _started(runs_dir / c["id"]) for c in pending) < max_cells)
                and consecutive_retryable < MAX_CONSECUTIVE_RETRYABLE
                and usage_limit_retries[cell_id] < MAX_USAGE_LIMIT_RETRIES
            ):
                usage_limit_retries[cell_id] += 1
                attempt = _archive_cell_attempt(cell_id, packet, runs_dir)
                pending.append(cell)
                print(
                    f"{now_iso()} queued {cell_id} for post-cooldown retry (attempt {attempt} archived)",
                    flush=True,
                )
                continue

            if consecutive_retryable >= MAX_CONSECUTIVE_RETRYABLE:
                pending.clear()
                print(
                    f"{consecutive_retryable} provider or worker failures in a row: starting no more cells. "
                    f"Fix the cause, then run again with --retry-failed.",
                    flush=True,
                )

    if budget_stopped:
        raise SystemExit("sweep stopped early because budget cap (--max-cost-usd / --max-cells) was reached")
    progress = packet_status(packet, runs_dir)
    unresolved = [c for c in progress["cells"] if _matches_filter(cells_by_id[c["id"]]) and not c["verified"]]
    if unresolved:
        raise SystemExit(f"{len(unresolved)} selected jobs are incomplete or unverified. See effort_sweep.py status.")


# ---------------------------------------------------------------------------
# Summary & status reporting (JSON-only)
# ---------------------------------------------------------------------------
def words(value: object) -> int:
    return len(str(value).split()) if value not in (None, "") else 0


def json_ledger_stats(path: Path) -> dict[str, Any]:
    """Basic counts and note lengths of an original ledger; empty if malformed."""
    try:
        doc = read_json(path)
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict) or not isinstance(doc.get("events"), list):
        return {}
    events = [ev for ev in doc["events"] if isinstance(ev, dict)]
    rounds = [ev for ev in events if ev.get("event_type") == "round_opened"]
    questions = [q for q in (doc.get("questions") or []) if isinstance(q, dict)]
    bids = [ev for ev in events if ev.get("event_type") in ledger_spec.WHOLE_BID_EVENT_TYPES]
    other_scope = [ev for ev in events if ev.get("event_type") == "other_scope_bid"]
    notes = [words(ev.get("note")) for ev in events]
    has_proc_q = any(q.get("kind") == "process" for q in questions)
    substantive_qs = sum(1 for q in questions if q.get("kind") != "process")
    return {
        "events": len(events),
        "bids": len(bids),
        "other_scope_bids": len(other_scope),
        "rounds": len(rounds),
        "questions": len(questions),
        "process_question": has_proc_q,
        "questions_counted": substantive_qs,
        "note_words_mean": round(statistics.mean(notes), 1) if notes else 0,
        "note_words_max": max(notes, default=0),
        "notes_over_40": sum(count > 40 for count in notes),
    }


def packet_status(packet: Path, runs_dir: Path | None = None) -> dict[str, Any]:
    """Report every planned job. Distinguish execution from a verified receipt."""
    packet = Path(packet).resolve()
    sweep = read_json(packet / "plan.json")
    runs_root = Path(runs_dir or run_model.RUNS / packet.name).resolve()
    try:
        ledger_store.replay_plan(packet / "plan.json")
        plan_issue = None
    except ledger_store.StoreError as exc:
        # Historical plans remain readable with their original labels and outcomes.
        plan_issue = str(exc)
    by_state: Counter[str] = Counter()
    cells_out: list[dict[str, Any]] = []
    planned = set()
    for cell in sweep.get("cells") or []:
        cid = _validate_arm_id(cell["id"])
        if cid in planned:
            raise SystemExit(f"duplicate planned cell {cid}")
        planned.add(cid)
        rpath = packet / "runs" / cid / "receipt.json"
        repair_dir = runs_root / f"{cid}-repair"
        repair = _started(repair_dir) or (repair_dir / "metadata.json").is_file()
        if rpath.is_file():
            rec = read_json(rpath)
            repair_record = rec.get("repair") if isinstance(rec.get("repair"), dict) else {}
            repair = repair or bool(repair_record.get("attempted"))
            st = rec.get("state")
            reason = rec.get("failure_reason")
            if repair_record.get("attempted"):
                st = repair_record.get("repair_state") or st
                reason = repair_record.get("repair_failure_reason") or reason
            ledger = rpath.parent / "extraction" / f"{cell['deal']}.json"
            digest = run_model.sha256(ledger) if ledger.is_file() and not ledger.is_symlink() else None
            issues = ledger_store.receipt_issues(rec, cell, digest, folder=rpath.parent)
            if repair and not repair_record.get("attempted"):
                issues.append("Repair has no receipt")
        else:
            phase_dir = repair_dir if repair else runs_root / cid
            status_path = phase_dir / "status.json"
            status = read_json(status_path) if status_path.is_file() else {}
            st = status.get("state") or ("running" if _started(phase_dir) else "pending")
            reason = status.get("failure_reason")
            issues = ["No receipt"]
            if st == "completed":
                st = "pending"
        if st not in TERMINAL_STATES and st not in ("running", "pending"):
            issues.append("Unknown run state")
            st = "failed"
        if plan_issue:
            issues.append("plan.incompatible")
        by_state[st] += 1
        cells_out.append({
            "id": cid,
            "deal": cell["deal"],
            "arm_id": cell.get("arm_id") or cell["arm"],
            "output_format": cell.get("output_format"),
            "model": cell.get("model"),
            "phase": "repair" if repair else "extract",
            "state": st,
            "failure_reason": reason,
            "verified": not issues,
            "issues": issues,
        })
    return {
        "packet": str(packet),
        "total_cells": len(cells_out),
        "plan_issue": plan_issue,
        "verified_cells": sum(c["verified"] for c in cells_out),
        "unplanned_receipts": sorted(p.parent.name for p in (packet / "runs").glob("*/receipt.json") if p.parent.name not in planned),
        "counts": {
            **{st: by_state.get(st, 0) for st in sorted(TERMINAL_STATES)},
            "running": by_state.get("running", 0),
            "pending": by_state.get("pending", 0),
        },
        "incurred_spend_usd": packet_incurred_spend_usd(packet, runs_root, {c["id"]: c for c in sweep.get("cells") or []}),
        "cells": cells_out,
    }


def status_cmd(args: argparse.Namespace) -> None:
    report = packet_status(Path(args.packet), Path(args.runs_dir) if getattr(args, "runs_dir", None) else None)
    print(json.dumps(report, indent=2, sort_keys=True))


def summarize(args: argparse.Namespace) -> None:
    packet = Path(args.packet)
    retried = Counter(read_json(path)["cell"]["arm"] for sub in ("retried", "retried-repairs")
                      for path in (packet / sub).glob("*/receipt.json"))
    rows = []
    progress = packet_status(packet, args.runs_dir)
    cells_by_id = {c["id"]: c for c in read_json(packet / "plan.json")["cells"]}
    for observed in progress["cells"]:
        cell = cells_by_id[observed["id"]]
        folder = packet / "runs" / cell["id"]
        receipt = read_json(folder / "receipt.json") if (folder / "receipt.json").is_file() else {}
        status = read_json(folder / "status.json") if (folder / "status.json").is_file() else {}
        provider = status.get("provider") or {}

        main_cost = _single_attempt_cost(folder, cell, status)
        tokens = dict(main_cost["tokens"])
        cost_reported = main_cost["cost_reported"]
        cost_repriced_val = main_cost["cost_repriced"]
        partial = main_cost["partial"]
        continuations = status.get("continuations") or 0
        turns = provider.get("num_turns")
        api_ms = provider.get("duration_api_ms") or 0
        elapsed = status.get("elapsed_seconds")
        thinking = provider.get("thinking_tokens", tokens.get("reasoning_output_tokens"))

        if (folder / "pass1" / "status.json").is_file():
            p1_status = read_json(folder / "pass1" / "status.json")
            p1_provider = p1_status.get("provider") or {}
            p1_cost = _single_attempt_cost(folder / "pass1", cell, p1_status)
            for k, v in p1_cost["tokens"].items():
                if isinstance(v, (int, float)):
                    tokens[k] = (tokens.get(k) or 0) + v
            if cost_reported is not None or p1_cost["cost_reported"] is not None:
                cost_reported = round((cost_reported or 0.0) + (p1_cost["cost_reported"] or 0.0), 4)
            if cost_repriced_val is not None or p1_cost["cost_repriced"] is not None:
                cost_repriced_val = round((cost_repriced_val or 0.0) + (p1_cost["cost_repriced"] or 0.0), 4)
            partial = partial or p1_cost["partial"]
            continuations += p1_status.get("continuations") or 0
            if isinstance(turns, int) and isinstance(p1_provider.get("num_turns"), int):
                turns += p1_provider["num_turns"]
            api_ms += p1_provider.get("duration_api_ms") or 0
            if isinstance(elapsed, (int, float)) and isinstance(p1_status.get("elapsed_seconds"), (int, float)):
                elapsed = round(elapsed + p1_status["elapsed_seconds"], 3)
            p1_think = p1_provider.get("thinking_tokens", p1_cost["tokens"].get("reasoning_output_tokens"))
            if isinstance(thinking, (int, float)) and isinstance(p1_think, (int, float)):
                thinking += p1_think

        row: dict[str, Any] = {
            **observed,
            "arm": cell["arm"],
            "arm_label": cell.get("arm_label") or cell["arm"],
            "provider": cell["provider"],
            "replicate": cell["replicate"],
            "usage_limit_resets_at": receipt.get("usage_limit_resets_at"),
            "mismatches": receipt.get("mismatches", []),
            "continuations": continuations,
            "network_commands": len(receipt.get("network_commands") or []),
            "web_or_delegation": len(receipt.get("web_or_delegation") or []),
            "served_models": provider.get("served_models"),
            "cost_reported": cost_reported,
            "cost_repriced": cost_repriced_val,
            "cost_is_partial": partial,
            "output_tokens": tokens.get("output_tokens"),
            "thinking_tokens": thinking,
            "turns": turns,
            "api_seconds": round(api_ms / 1000, 1) or None,
            "elapsed_seconds": elapsed,
            "checker_version": receipt.get("checker_version"),
            "ledger_schema": receipt.get("ledger_schema"),
            "checker_errors": (receipt.get("check_summary") or {}).get("errors"),
            "checker_warnings": (receipt.get("check_summary") or {}).get("warnings"),
            "repair": receipt.get("repair"),
        }
        if observed["verified"]:
            row.update(json_ledger_stats(folder / "extraction" / f"{cell['deal']}.json"))
        if (folder / "validation_report.json").is_file():
            vdoc = read_json(folder / "validation_report.json")
            row["checker_error_codes"] = dict(
                Counter(issue["code"] for issue in (vdoc.get("mechanical_errors") or []))
            )
        rows.append(row)

    by_arm: dict[str, dict[str, Any]] = {}
    for arm in dict.fromkeys(row["arm"] for row in rows):
        cells = [row for row in rows if row["arm"] == arm]
        done = [row for row in cells if row["verified"]]
        completed = sum(1 for row in cells if row["state"] == "completed")

        def mean(key: str):
            values = [row[key] for row in done if isinstance(row.get(key), (int, float))]
            return round(statistics.mean(values), 3) if values else None

        priced = [row["cost_repriced"] for row in cells if row["cost_repriced"] is not None]
        by_arm[arm] = {
            "cells": len(cells),
            "completed": completed,
            "verified": len(done),
            "pending": sum(1 for row in cells if row["state"] == "pending"),
            "running": sum(1 for row in cells if row["state"] == "running"),
            "failed": sum(1 for row in cells if row["state"] == "failed"),
            "timed_out": sum(1 for row in cells if row["state"] == "timed_out"),
            "cancelled": sum(1 for row in cells if row["state"] == "cancelled"),
            "retried_attempts": retried.get(arm, 0),
            "repaired_cells": sum(1 for row in cells if (row.get("repair") or {}).get("repaired")),
            "excluded_mismatched": sum(1 for row in rows if row["arm"] == arm and row["mismatches"]),
            "failures": {
                row["id"]: row["failure_reason"]
                for row in cells
                if row["state"] in ("failed", "timed_out")
            },
            "cancelled_runs": [row["id"] for row in cells if row["state"] == "cancelled"],
            "continuations": sum(row.get("continuations") or 0 for row in cells),
            "total_spend_repriced": round(sum(priced), 2) if priced else None,
            "spend_per_completed": round(sum(priced) / completed, 3) if priced and completed else None,
            **{
                f"mean_{key}": mean(key)
                for key in (
                    "cost_repriced",
                    "cost_reported",
                    "output_tokens",
                    "thinking_tokens",
                    "turns",
                    "api_seconds",
                    "elapsed_seconds",
                    "checker_errors",
                    "checker_warnings",
                    "events",
                    "note_words_mean",
                    "note_words_max",
                    "questions_counted",
                )
            },
            "max_note_words": max((row.get("note_words_max") or 0 for row in done), default=None) if done else None,
        }

    write_json(packet / "summary.json", {"generated_at": now_iso(), "runs": rows, "by_arm": by_arm,
                                         "unplanned_receipts": progress["unplanned_receipts"]})
    columns = [
        "cells",
        "pending",
        "running",
        "completed",
        "verified",
        "failed",
        "timed_out",
        "cancelled",
        "repaired_cells",
        "spend_per_completed",
        "mean_output_tokens",
        "mean_thinking_tokens",
        "mean_elapsed_seconds",
        "mean_checker_errors",
        "mean_checker_warnings",
        "mean_events",
        "mean_note_words_mean",
        "max_note_words",
        "mean_questions_counted",
        "continuations",
    ]
    lines = ["| arm | " + " | ".join(columns) + " |", "|---" * (len(columns) + 1) + "|"]
    for arm, values in by_arm.items():
        lines.append(f"| {arm} | " + " | ".join(str(values.get(column)) for column in columns) + " |")
    print("\n".join(lines))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan", help="write a seeded batch plan for JSON extractions")
    p.add_argument("--packet", required=True, help="packet directory for the batch")
    p.add_argument(
        "--deals",
        nargs="+",
        action="extend",
        help="comma-separated and/or space-separated deal slugs across the configured filings roots/manifests",
    )
    p.add_argument(
        "--all-deals",
        action="store_true",
        help="plan all deals discovered across the configured filings roots/manifests",
    )
    p.add_argument(
        "--filings-root",
        action="append",
        help="filings root directory (repeatable, e.g. raw_filing and $SEC_FILINGS_DIR)",
    )
    p.add_argument("--manifest", action="append", help="explicit MANIFEST.csv file path (repeatable)")
    p.add_argument("--filing-dir", action="append", help="added single-deal filing folder (repeatable)")
    p.add_argument("--arm-config", help="optional declarative JSON arm configuration file")
    p.add_argument(
        "--arms",
        nargs="+",
        action="extend",
        help=f"arm ids (with --arm-config) or engine / engine:effort / provider:model:effort specs (default: {DEFAULT_ARM_SPEC})",
    )
    p.add_argument("--instruction", help="instruction file override when --arm-config is not used; pinned by hash")
    p.add_argument(
        "--service-tier",
        choices=["priority", "standard"],
        help="service tier for every Codex arm ('priority' for Fast, 'standard' for normal speed)",
    )
    p.add_argument("--replicates", type=int, default=1, help="passes per deal-arm pair (default: 1)")
    p.add_argument("--seed", type=int, default=42, help="shuffle seed for cell ordering (default: 42)")
    p.add_argument(
        "--timeout-minutes",
        type=int,
        default=None,
        help=f"wall-clock timeout per cell (10-360; default: arm config or {models.TIMEOUT_MINUTES_DEFAULT})",
    )
    p.set_defaults(func=plan)

    p = sub.add_parser("run", help="prepare, launch, and record planned JSON cells (authorized runs only)")
    p.add_argument("--packet", required=True)
    p.add_argument("--runs-dir", help="run root (default: _dev/runs/<packet name>)")
    p.add_argument("--concurrency", type=int, default=3)
    p.add_argument("--only", help="comma-separated cell ids, arm ids, deals, or providers to run now")
    p.add_argument("--retry-failed", action="store_true", help="run provider, usage-limit, and worker failures again")
    p.add_argument("--poll", type=float, default=30)
    p.add_argument("--max-cost-usd", type=float, default=None, help="pre-launch and runtime USD spend ceiling")
    p.add_argument(
        "--allow-unpriced-provider",
        action="store_true",
        help="explicitly permit unpriced subscription providers (sol/agy) under --max-cost-usd (requires --max-cells)",
    )
    p.add_argument("--max-cells", type=int, default=None, help="maximum provider launches in this packet, including repairs and retries")
    p.add_argument(
        "--auto-repair-once",
        dest="auto_repair_once",
        action="store_true",
        default=True,
        help="automatically run at most 1 bounded mechanical repair pass on completed Pass-1 cells with mechanical errors (default: enabled)",
    )
    p.add_argument(
        "--no-auto-repair",
        dest="auto_repair_once",
        action="store_false",
        help="disable automatic 1-pass mechanical repair",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="validate plan, filings, hashes, budget caps, and planned commands without launching or spending",
    )
    p.add_argument(
        "--approve-paid",
        action="store_true",
        help="explicitly authorize paid extraction launches (mandatory unless --dry-run)",
    )
    p.set_defaults(func=run)

    p = sub.add_parser("status", help="report cell state counts across terminal, running, and pending cells")
    p.add_argument("--packet", required=True)
    p.add_argument("--runs-dir", help="run root (default: _dev/runs/<packet name>)")
    p.set_defaults(func=status_cmd)

    p = sub.add_parser("summarize", help="per-run and per-arm metrics from recorded JSON receipts")
    p.add_argument("--packet", required=True)
    p.add_argument("--runs-dir", help="run root to inspect for unrecorded jobs")
    p.set_defaults(func=summarize)
    return root


def main(argv: list[str] | None = None) -> int:
    parsed = parser().parse_args(argv)
    parsed.func(parsed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
