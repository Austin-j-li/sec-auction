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
ACCOUNTS: dict[Provider, Account] = {"sol": "chatgpt", "opus": "claude", "agy": "antigravity"}
PROVIDER_EFFORTS: dict[Provider, tuple[Effort, ...]] = {"sol": EFFORTS, "opus": EFFORTS, "agy": AGY_EFFORTS}
ASTRA_ENGINE = "astra63"


def _engine(provider: Provider, model: str, label: str, *, legacy: bool = False, default: Effort = "high",
            efforts: tuple[Effort, ...] | None = None, note: str | None = None) -> EngineSpec:
    account = ACCOUNTS[provider]
    return EngineSpec(
        label=label, name=f"Claude {label}" if provider == "opus" else label,
        provider=provider, model=model, account=account, group=account,
        efforts=efforts or PROVIDER_EFFORTS[provider], default_effort=default,
        fast_mode="optional" if provider == "sol" else None, legacy=legacy, experimental=False, note=note,
    )


# The first current model per provider is its CLI default, unless DEFAULT_ENGINE overrides it.
ENGINES = {
    "opus55": _engine("opus", "claude-opus-5-5", "Opus 5.5"),
    "fable52": _engine("opus", "claude-fable-5-2", "Fable 5.2"),
    ASTRA_ENGINE: _engine("sol", "gpt-6.3-astra", "GPT-6.3-Astra"),
    "sol62": _engine("sol", "gpt-6.2-sol", "GPT-6.2-Sol", legacy=True),
    "astra62": _engine("sol", "gpt-6.2-astra", "GPT-6.2-Astra", legacy=True),
    "neon4": _engine("agy", "gemini-4-neon", "Gemini 4 Neon", default="xhigh"),
    "carbon4": _engine("agy", "gemini-4-carbon", "Gemini 4 Carbon", efforts=("low", "medium", "high"),
                       note="Requires a Google AI Ultra or Enterprise plan."),
    "hydrogen4": _engine("agy", "gemini-4-hydrogen", "Gemini 4 Hydrogen"),
    "sol61": _engine("sol", "gpt-6.1-sol", "GPT-6.1-Sol", legacy=True),
    "astra6": _engine("sol", "gpt-6-astra", "GPT-6-Astra", legacy=True),
}

DEFAULT_ENGINE = ASTRA_ENGINE
DEFAULT_EFFORT: dict[str, Effort] = {ident: spec["default_effort"] for ident, spec in ENGINES.items()}
BY_MODEL: dict[str, EngineSpec] = {spec["model"]: spec for spec in ENGINES.values()}
MODELS: dict[Provider, tuple[str, ...]] = {
    provider: tuple(spec["model"] for spec in ENGINES.values() if spec["provider"] == provider)
    for provider in ACCOUNTS
}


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
