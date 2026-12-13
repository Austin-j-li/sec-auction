"""Public values embedded by Vite, taken from the same modules as the server."""

import json

import models
from cockpit import data, deals, instructions, runs, trace
from ledger import spec

print(json.dumps({
    "exitTypes": sorted(spec.EXIT_EVENT_TYPES),
    "bidTypes": sorted(spec.BID_EVENT_TYPES),
    "wholeBidTypes": sorted(spec.WHOLE_BID_EVENT_TYPES),
    "slug": f"^{data.SLUG_RE.pattern}$",
    "lookup": deals.LOOKUP_ACTIVE,
    "reviews": trace.DEAL_STATUSES,
    "editKinds": trace.EDIT_KINDS,
    "runKinds": trace.RUN_KINDS,
    "commentKinds": trace.COMMENT_KINDS,
    "instructionKinds": trace.INSTRUCTION_KINDS,
    "activity": {k: k.replace("_", " ").capitalize() for k in trace.KINDS},
    "NAME_MAX": instructions.NAME_MAX,
    "NOTE_MAX": instructions.MAX_NOTE,
    "TEXT_MAX_BYTES": instructions.MAX_TEXT,
    "DEFAULT_TIMEOUT": models.TIMEOUT_MINUTES_DEFAULT,
    "TIMEOUT_RANGE": models.TIMEOUT_MINUTES_BOUNDS,
    "active": runs.ACTIVE,
    "cancel": runs.CANCELLABLE,
    "connect": runs.CONNECT_ACTIVE["claude"],
    "chatgpt": runs.CONNECT_ACTIVE["chatgpt"],
    "agy": runs.CONNECT_ACTIVE["antigravity"],
    "states": {k: k.replace("_", " ").capitalize() for k in (*runs.ACTIVE, *runs.TERMINAL)},
}))
