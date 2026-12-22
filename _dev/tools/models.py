"""The extraction engines, their effort levels and their prices."""
from __future__ import annotations

from typing import Any

EFFORTS = ("low", "medium", "high", "xhigh", "max")
TERMINAL_STATES = ("completed", "failed", "timed_out", "cancelled")
TIMEOUT_MINUTES_DEFAULT = 90
TIMEOUT_MINUTES_BOUNDS = (10, 360)
DEFAULT_ENGINE = "opus56"
ASSISTANT_ENGINE = "opus56"  # cockpit/ask.py drives the Claude CLI, so this must be a Claude engine


def _engine(provider: str, model: str, label: str) -> dict[str, Any]:
    """`provider` names the command-line tool: "opus" is Claude Code and "sol" is Codex, as saved records call them."""
    claude = provider == "opus"
    account = "claude" if claude else "chatgpt"
    return dict(label=label, name=f"Claude {label}" if claude else label, provider=provider, model=model,
                account=account, group=account, efforts=EFFORTS, default_effort="high",
                fast_mode=None if claude else "optional")


ENGINES = {
    DEFAULT_ENGINE: _engine("opus", "claude-opus-5-6", "Opus 5.6"),
    "fable52": _engine("opus", "claude-fable-5-2", "Fable 5.2"),
    "astra63": _engine("sol", "gpt-6.3-astra", "GPT-6.3-Astra"),
}
DEFAULT_EFFORT = {ident: engine["default_effort"] for ident, engine in ENGINES.items()}
BY_MODEL = {engine["model"]: engine for engine in ENGINES.values()}

# USD per million tokens, https://platform.claude.com/docs/en/about-claude/pricing (2026-12-21).
# Codex runs on a ChatGPT plan and reports no cost.
PRICES = {
    "claude-opus-5-6": dict(input=4.0, output=20.0, cache_read=0.20, cache_write_1h=8.0, cache_write_5m=5.0),
    "claude-fable-5-2": dict(input=8.0, output=40.0, cache_read=0.20, cache_write_1h=16.0, cache_write_5m=10.0),
}


def default_model(provider: str) -> str:
    return next(engine["model"] for engine in ENGINES.values() if engine["provider"] == provider)


def served_model_matches(provider: str, model: str, summary: dict[str, Any]) -> bool:
    """Whether the assigned model, and no other, answered. Some Codex releases do not report it."""
    served = summary["served_models"]
    return served == [model] or (provider == "sol" and not served)


def normalize_service_tier(provider: str, requested: str | None) -> str | None:
    """Codex's Fast tier is "priority". Its standard tier, and every Claude run, is None."""
    if requested is None or (provider == "sol" and requested == "standard"):
        return None
    if provider != "sol" or requested != "priority":
        raise ValueError("service tier 'priority' or 'standard' applies only to Codex engines")
    return requested
