"""Drop empty fields and implicit defaults without changing the submitted ledger."""

from __future__ import annotations

import copy
from typing import Any

from . import spec

_DEFAULTS = {"currency": spec.DEFAULT_CURRENCY, "price_unit": spec.DEFAULT_PRICE_UNIT}
_INTEGERS = {"processes": {"process_num"}, "events": {"round_num", "exclusivity_days"}, "count": {"n", "lo", "hi"}}


def _single(count):
    if isinstance(count, dict):
        return (count.keys() <= {"kind", "n", "raw_phrase"} and count.get("kind") == "exact"
                and spec.integral_int(count.get("n")) == 1)
    return spec.integral_int(count) == 1


def normalize(raw: Any) -> Any:
    """Keep the empty question list and unknown request recipients. Both carry meaning."""
    if not isinstance(raw, dict):
        return copy.deepcopy(raw)
    parties = raw.get("parties")
    singles = {
        p["id"] for p in (parties if isinstance(parties, list) else ())
        if isinstance(p, dict) and p.get("role") == "bidder" and isinstance(p.get("id"), str) and p["id"].strip()
    }

    def clean(node, section=None):
        if isinstance(node, list):
            items = (clean(value, section if isinstance(value, dict) else None) for value in node)
            return [item for item in items if item is not None and item != {} and item != []]
        if not isinstance(node, dict):
            return None if isinstance(node, str) and not node.strip() else node
        out = {}
        for key, value in node.items():
            if isinstance(value, str) and section == "deal" and _DEFAULTS.get(key) == value.strip():
                continue
            if (value is False and key in spec.TRUE_ONLY_FLAGS) or (value is True and key in spec.FALSE_ONLY_FLAGS):
                continue
            if isinstance(value, float) and key in _INTEGERS.get(section, ()) and value.is_integer():
                value = int(value)
            child = None
            if section == "root":
                if (key == "deal" and isinstance(value, dict)) or (key in ("processes", "events") and isinstance(value, list)):
                    child = key
            elif section == "events" and key == "count" and isinstance(value, dict):
                child = key
            keep_empty = (section, key) in {("root", "questions"), ("events", "recipient_party_ids")}
            item = clean(value, child)
            if item is None or item == {} or (item == [] and not keep_empty):
                continue
            out[key] = item
        party = out.get("party_id")
        if section == "events" and isinstance(party, str) and party in singles and _single(out.get("count")):
            del out["count"]
        return out

    return clean(raw, "root")
