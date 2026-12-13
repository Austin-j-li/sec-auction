"""Canonical extraction engines, models, effort levels, and service tiers.

Imported by `sandbox/run_model.py`, `effort_sweep.py`, and `cockpit/runs.py`, and served to
the cockpit frontend via `GET /api/account`. Edit here to add, retire, or re-default models.
"""
from __future__ import annotations

import re
from typing import Literal, TypedDict

Provider = Literal["opus", "sol", "agy"]
Account = Literal["claude", "chatgpt", "antigravity"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
ServiceTier = Literal["standard", "priority"]
FastMode = Literal["optional", "always"] | None


class EngineSpec(TypedDict):
    label: str
    name: str
    provider: Provider
    model: str
    account: Account
    group: Account
    legacy: bool
    fast_mode: FastMode
    efforts: tuple[Effort, ...]
    default_effort: Effort
    experimental: bool
    note: str | None


EFFORTS: tuple[Effort, ...] = ("low", "medium", "high", "xhigh", "max")
AGY_EFFORTS: tuple[Effort, ...] = ("low", "medium", "high", "xhigh")
TERMINAL_STATES = ("completed", "failed", "timed_out", "cancelled")
TIMEOUT_MINUTES_DEFAULT = 90
TIMEOUT_MINUTES_BOUNDS: tuple[int, int] = (10, 360)
CARBON_NOTE = "Requires a Google AI Ultra or Enterprise plan."

# Ordered by provider group. First non-legacy model per provider is that provider's CLI default.
# "provider" is the sandbox transport ("opus" Claude Code, "sol" Codex, "agy" Antigravity CLI).
# "account" is whose subscription pays ("claude", "chatgpt", "antigravity").
# Codex's "ultra" level delegates to subagents automatically, so it is never offered.
# All Codex engines default to standard speed (service_tier=None) with optional Fast ("priority").
ASTRA_ENGINE = "astra63"
ENGINES: dict[str, EngineSpec] = {
    "opus55": {
        "label": "Opus 5.5",
        "name": "Claude Opus 5.5",
        "provider": "opus",
        "model": "claude-opus-5-5",
        "account": "claude",
        "group": "claude",
        "legacy": False,
        "fast_mode": None,
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    "fable52": {
        "label": "Fable 5.2",
        "name": "Claude Fable 5.2",
        "provider": "opus",
        "model": "claude-fable-5-2",
        "account": "claude",
        "group": "claude",
        "legacy": False,
        "fast_mode": None,
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    ASTRA_ENGINE: {
        "label": "GPT-6.3-Astra",
        "name": "GPT-6.3-Astra",
        "provider": "sol",
        "model": "gpt-6.3-astra",
        "account": "chatgpt",
        "group": "chatgpt",
        "legacy": False,
        "fast_mode": "optional",
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    "sol62": {
        "label": "GPT-6.2-Sol",
        "name": "GPT-6.2-Sol",
        "provider": "sol",
        "model": "gpt-6.2-sol",
        "account": "chatgpt",
        "group": "chatgpt",
        "legacy": True,
        "fast_mode": "optional",
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    "astra62": {
        "label": "GPT-6.2-Astra",
        "name": "GPT-6.2-Astra",
        "provider": "sol",
        "model": "gpt-6.2-astra",
        "account": "chatgpt",
        "group": "chatgpt",
        "legacy": True,
        "fast_mode": "optional",
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    "neon4": {
        "label": "Gemini 4 Neon",
        "name": "Gemini 4 Neon",
        "provider": "agy",
        "model": "gemini-4-neon",
        "account": "antigravity",
        "group": "antigravity",
        "legacy": False,
        "fast_mode": None,
        "efforts": AGY_EFFORTS,
        "default_effort": "xhigh",
        "experimental": False,
        "note": None,
    },
    "carbon4": {
        "label": "Gemini 4 Carbon",
        "name": "Gemini 4 Carbon",
        "provider": "agy",
        "model": "gemini-4-carbon",
        "account": "antigravity",
        "group": "antigravity",
        "legacy": False,
        "fast_mode": None,
        "efforts": ("low", "medium", "high"),
        "default_effort": "high",
        "experimental": False,
        "note": CARBON_NOTE,
    },
    "hydrogen4": {
        "label": "Gemini 4 Hydrogen",
        "name": "Gemini 4 Hydrogen",
        "provider": "agy",
        "model": "gemini-4-hydrogen",
        "account": "antigravity",
        "group": "antigravity",
        "legacy": False,
        "fast_mode": None,
        "efforts": AGY_EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    "sol61": {
        "label": "GPT-6.1-Sol",
        "name": "GPT-6.1-Sol",
        "provider": "sol",
        "model": "gpt-6.1-sol",
        "account": "chatgpt",
        "group": "chatgpt",
        "legacy": True,
        "fast_mode": "optional",
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
    "astra6": {
        "label": "GPT-6-Astra",
        "name": "GPT-6-Astra",
        "provider": "sol",
        "model": "gpt-6-astra",
        "account": "chatgpt",
        "group": "chatgpt",
        "legacy": True,
        "fast_mode": "optional",
        "efforts": EFFORTS,
        "default_effort": "high",
        "experimental": False,
        "note": None,
    },
}

DEFAULT_ENGINE = ASTRA_ENGINE
DEFAULT_EFFORT: dict[str, Effort] = {ident: spec["default_effort"] for ident, spec in ENGINES.items()}
BY_MODEL: dict[str, EngineSpec] = {spec["model"]: spec for spec in ENGINES.values()}
MODELS: dict[Provider, tuple[str, ...]] = {
    provider: tuple(spec["model"] for spec in ENGINES.values() if spec["provider"] == provider)
    for provider in ("sol", "opus", "agy")
}
PROVIDER_EFFORTS: dict[Provider, tuple[Effort, ...]] = {"sol": EFFORTS, "opus": EFFORTS, "agy": AGY_EFFORTS}


def served_model_matches(provider: str, model: str, effort: str, summary: object) -> bool:
    """Reject a conflicting report. Codex can omit the served ID from its event stream."""
    if not isinstance(summary, dict):
        return False
    served = summary.get("served_models")
    if not isinstance(served, list):
        return False
    if provider == "agy":
        def normalized(value: str) -> str:
            return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")

        expected = normalized(f"{model}-{effort}")
        names = served or [summary.get("init_model")]
        return all(isinstance(name, str) and normalized(name) == expected for name in names)
    return served == [model] or (provider == "sol" and not served and summary.get("turn_completed") is True)


def default_model(provider: Provider) -> str:
    primary = ENGINES[DEFAULT_ENGINE]
    if primary["provider"] == provider:
        return primary["model"]
    return next(s["model"] for s in ENGINES.values() if s["provider"] == provider and not s["legacy"])


def allowed_efforts(provider: Provider, model: str | None) -> tuple[Effort, ...]:
    spec = BY_MODEL.get(model or "")
    if spec and spec["provider"] == provider:
        return spec["efforts"]
    return PROVIDER_EFFORTS[provider]


def default_effort(provider: Provider, model: str | None) -> Effort:
    spec = BY_MODEL.get(model or default_model(provider))
    if not spec or spec["provider"] != provider:
        raise ValueError(f"Unknown model for {provider}: {model}")
    return spec["default_effort"]


def normalize_service_tier(provider: str, requested: str | None) -> str | None:
    """Validate and normalize a requested Codex service tier ('standard' -> None, 'priority' -> 'priority')."""
    if requested is None:
        return None
    if provider != "sol" or requested not in ("standard", "priority"):
        raise ValueError("service tier 'priority' or 'standard' applies only to Codex engines")
    return None if requested == "standard" else "priority"
