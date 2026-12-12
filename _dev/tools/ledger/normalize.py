"""Silent pre-validation normalizer for ``ledger-json-v2`` documents.

Strips redundant sparsity noise and trivial defaults from a deep copy of raw input
without mutating the caller's object:
- ``None`` values, empty/whitespace-only strings, empty dicts, and empty lists
  (preserve top-level ``questions: []`` and empty recipient lists on requests).
- ``False`` on optional true-only boolean flags (``spec.TRUE_ONLY_FLAGS``), and
  ``True`` on any false-only flags (``spec.FALSE_ONLY_FLAGS``).
- Trivial deal defaults: ``deal.currency == "USD"`` and
  ``deal.price_unit == "per_share"``.
- Trivial single-bidder count defaults: ``count: 1`` or
  ``count: {"kind": "exact", "n": 1}`` on events whose ``party_id`` has
  ``role == "bidder"``.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from . import spec

_TRIVIAL_SINGLE_COUNT_KEYS = frozenset({"kind", "n", "raw_phrase"})


def _as_integral_int(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float) and math.isfinite(val) and val.is_integer():
        return int(val)
    return None


def _is_trivial_single_count(val: Any) -> bool:
    """Return True iff ``val`` is a trivial count-of-1 payload on a single bidder."""
    if _as_integral_int(val) == 1:
        return True
    if not isinstance(val, dict):
        return False
    return (
        val.get("kind") == "exact"
        and _as_integral_int(val.get("n")) == 1
        and set(val).issubset(_TRIVIAL_SINGLE_COUNT_KEYS)
    )


def _clean_node(
    node: Any,
    *,
    is_root: bool = False,
    is_deal: bool = False,
    is_process: bool = False,
    is_event: bool = False,
    is_count: bool = False,
    single_bidder_ids: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if value is None:
                continue
            if isinstance(value, str):
                if not value.strip():
                    continue
                if is_deal and key == "currency" and value.strip() == spec.DEFAULT_CURRENCY:
                    continue
                if is_deal and key == "price_unit" and value.strip() == spec.DEFAULT_PRICE_UNIT:
                    continue
                out[key] = value
                continue
            if isinstance(value, bool):
                if key in spec.TRUE_ONLY_FLAGS:
                    if value is True:
                        out[key] = True
                    continue
                if key in spec.FALSE_ONLY_FLAGS:
                    if value is False:
                        out[key] = False
                    continue
                out[key] = value
                continue
            if isinstance(value, float):
                if (
                    (is_process and key == "process_num")
                    or (is_event and key in {"round_num", "exclusivity_days"})
                    or (is_count and key in {"n", "lo", "hi"})
                ):
                    int_v = _as_integral_int(value)
                    if int_v is not None:
                        out[key] = int_v
                        continue
                out[key] = value
                continue
            if isinstance(value, dict):
                sub = _clean_node(
                    value,
                    is_deal=(is_root and key == "deal"),
                    is_count=(is_event and key == "count"),
                    single_bidder_ids=single_bidder_ids,
                )
                if sub:
                    out[key] = sub
                continue
            if isinstance(value, list):
                child_is_process = is_root and key == "processes"
                child_is_event = is_root and key == "events"
                cleaned_items: list[Any] = []
                for item in value:
                    if item is None:
                        continue
                    if isinstance(item, str):
                        if not item.strip():
                            continue
                        cleaned_items.append(item)
                    elif isinstance(item, dict):
                        sub = _clean_node(
                            item,
                            is_process=child_is_process,
                            is_event=child_is_event,
                            single_bidder_ids=single_bidder_ids,
                        )
                        if sub:
                            cleaned_items.append(sub)
                    elif isinstance(item, list):
                        sub = _clean_node(item, single_bidder_ids=single_bidder_ids)
                        if sub:
                            cleaned_items.append(sub)
                    else:
                        cleaned_items.append(item)
                if cleaned_items or (is_root and key == "questions") or (is_event and key == "recipient_party_ids"):
                    out[key] = cleaned_items
                continue
            out[key] = value

        if is_event:
            pid = out.get("party_id")
            if isinstance(pid, str) and pid in single_bidder_ids and "count" in out:
                if _is_trivial_single_count(out["count"]):
                    out.pop("count", None)
        return out

    if isinstance(node, list):
        cleaned_list: list[Any] = []
        for item in node:
            if item is None:
                continue
            if isinstance(item, str):
                if not item.strip():
                    continue
                cleaned_list.append(item)
            elif isinstance(item, (dict, list)):
                sub = _clean_node(item, single_bidder_ids=single_bidder_ids)
                if sub:
                    cleaned_list.append(sub)
            else:
                cleaned_list.append(item)
        return cleaned_list

    return copy.deepcopy(node)


def normalize(raw: Any) -> Any:
    """Return a normalized deep copy of a raw ``ledger-json-v2`` payload.

    Never mutates ``raw`` in place. Non-dict inputs are returned deep-copied so
    validation can report ``schema.root_type`` cleanly.
    """
    if not isinstance(raw, dict):
        return copy.deepcopy(raw)

    single_ids: set[str] = set()
    parties = raw.get("parties")
    if isinstance(parties, list):
        for p in parties:
            if (
                isinstance(p, dict)
                and isinstance(p.get("id"), str)
                and p["id"].strip()
                and p.get("role") == "bidder"
            ):
                single_ids.add(p["id"])

    return _clean_node(raw, is_root=True, single_bidder_ids=frozenset(single_ids))


__all__ = ["normalize"]
