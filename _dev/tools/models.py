"""The extraction engines, their effort levels and their prices."""
from __future__ import annotations

EFFORTS = ("low", "medium", "high", "xhigh", "max")
TIMEOUT_MINUTES = 90
DEFAULT_ENGINE, DEFAULT_EFFORT = "opus56", "high"

# `provider` names the command-line tool: "opus" is Claude Code and "sol" is Codex, as saved records call them.
ENGINES = {
    "opus56": dict(label="Opus 5.6", provider="opus", model="claude-opus-5-6"),
    "fable52": dict(label="Fable 5.2", provider="opus", model="claude-fable-5-2"),
    "astra63": dict(label="GPT-6.3-Astra", provider="sol", model="gpt-6.3-astra"),
}
BY_MODEL = {engine["model"]: engine for engine in ENGINES.values()}

# USD per million tokens, https://platform.claude.com/docs/en/about-claude/pricing (2026-12-21).
# Codex runs on a ChatGPT plan and reports no cost.
PRICES = {
    "claude-opus-5-6": dict(input=4.0, output=20.0, cache_read=0.20, cache_write_1h=8.0, cache_write_5m=5.0),
    "claude-fable-5-2": dict(input=8.0, output=40.0, cache_read=0.20, cache_write_1h=16.0, cache_write_5m=10.0),
}


def default_model(provider: str) -> str:
    return next(engine["model"] for engine in ENGINES.values() if engine["provider"] == provider)


def served_model_matches(provider: str, model: str, summary: dict) -> bool:
    """Whether the assigned model, and no other, answered. Some Codex releases do not report it."""
    served = summary["served_models"]
    return served == [model] or (provider == "sol" and not served)
