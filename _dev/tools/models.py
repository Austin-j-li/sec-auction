"""The two readers and how they are run."""
from __future__ import annotations

EFFORT, TIMEOUT_MINUTES = "high", 90

# The first one's reading is the ledger. The second reads too, only to mark the deals where it has another headline number.
# Codex runs on a ChatGPT plan and reports no cost.
READERS = {
    "opus56": dict(provider="claude", model="claude-opus-5-6"),
    "astra63": dict(provider="codex", model="gpt-6.3-astra"),
}


def served_model_matches(provider: str, model: str, summary: dict) -> bool:
    """Whether the assigned model, and no other, answered. Some Codex releases do not report it."""
    served = summary["served_models"]
    return served == [model] or (provider == "codex" and not served)
