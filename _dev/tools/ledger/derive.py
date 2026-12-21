"""Calculate the economic measures once for the store, workbook and cockpit."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import spec
from .bids import (
    FINAL_ROUND_FINALITIES, FORMALITY_READINGS, NON_SPLIT_PROPAGATE_ACTIONS, T2_FORMAL_PRICE_KINDS,
    USABLE_PRICE_KINDS, derive_bids, derive_conditions, reading, unpack_cvr_and_package, unpack_stock,
    unpack_upfront,
)
from .normalize import normalize
from .participation import AuditCollector, ParticipationState, synthesize_exits
from .tables import (
    AUDIT_FLAG_COLUMNS, BID_COLUMNS, DEADLINE_COLUMNS, DEAL_COLUMNS, EVENT_COLUMNS, INFO_ACCESS_COLUMNS,
    INITIATION_CODE_TO_EXCEL, OTHER_SCOPE_COLUMNS, PARTICIPATION_COLUMNS, PARTY_COLUMNS,
    PRICE_UNIT_DISPLAY, PROCESS_COLUMNS, QUESTION_COLUMNS, READINGS_MANIFEST, ROUND_COLUMNS,
    TABLE_SCHEMAS, build_deadlines_and_rounds, build_events_and_info_access, build_parties,
    build_processes_questions_and_deal,
)


DERIVE_VERSION = "ledger-derive-v2.7"
TOOL_VERSION = spec.INSTRUCTION_VERSION


class DeriveError(ValueError):
    """Raised when input ledger data cannot be deterministically derived."""


@dataclass
class DerivedDeal:
    """Complete deterministic Layer 3 derivation of one ``ledger-json-v2`` deal.

    Serves as the single source of truth for Layer 3 (``store.py``)
    and Layer 2 (``project.py``).
    """

    slug: str
    source_path: str | None
    schema_version: str
    deal: dict[str, Any]
    processes: list[dict[str, Any]] = field(default_factory=list)
    parties: list[dict[str, Any]] = field(default_factory=list)
    rounds: list[dict[str, Any]] = field(default_factory=list)
    deadlines: list[dict[str, Any]] = field(default_factory=list)
    bids: list[dict[str, Any]] = field(default_factory=list)
    other_scope: list[dict[str, Any]] = field(default_factory=list)
    participation: list[dict[str, Any]] = field(default_factory=list)
    info_access: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    audit_flags: list[dict[str, Any]] = field(default_factory=list)

    @property
    def blockers(self) -> list[dict[str, Any]]:
        """Hard stops shared by review, export and estimation."""
        return [flag for flag in self.audit_flags if flag["code"].startswith("block.")]

    def to_tables(self) -> dict[str, list[dict[str, Any]]]:
        """Return all canonical Layer 3 tables keyed by SQLite table name."""
        return {"deals": [self.deal], "deal_processes": self.processes, **self.detail_tables()}

    def detail_tables(self) -> dict[str, list[dict[str, Any]]]:
        return {name: getattr(self, name) for name in TABLE_SCHEMAS if name not in {"deals", "deal_processes"}}


def cell(value: Any) -> Any:
    """Format a scalar value for flat CSV export (blank for None, ISO dates, clean ints)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float):
        return int(value) if value.is_integer() else round(value, 6)
    return value


def _participation_audit(part: ParticipationState) -> AuditCollector:
    audit = AuditCollector(part.deal_slug)
    for proc, pid in sorted(part.scope_uncertain):
        audit.add("high", "scope.partial_only_unclosed",
                  f"{part.who(pid)} has only other_scope_bid rows plus non-partial rows with no pivot exit; "
                  "counted as [0, 1] with point 0 in participation.",
                  process_id=proc, process=part.process_num_by_id[proc], party_id=pid, who=part.who(pid))

    def note(ev, pid, level, code, message):
        proc = ev["process_id"]
        audit.add(level, code, message, process_id=proc, process=part.process_num_by_id[proc],
                  round_id=ev.get("round_id") or "", round_val=part.round_val(ev), event_id=ev["id"],
                  row=part.eid_to_row.get(ev["id"]), party_id=pid, who=part.who(pid))

    for ev in part.events:
        if not ev.get("_synthetic"):
            continue
        pid, source = ev["party_id"], ev["_source_event_id"]
        if prior := ev.get("_superseded_event_id"):
            if ev.get("_preserved_reason") and ev.get("_preserved_quote"):
                detail = f"superseded later AI exit {prior} while preserving its exit reason and quote."
            elif ev.get("_preserved_quote"):
                detail = f"superseded later AI exit {prior} while preserving its quote."
            elif ev.get("_preserved_reason"):
                detail = f"superseded later AI exit {prior} while preserving its exit reason."
            else:
                detail = f"replaced later inferred exit {prior}."
            note(ev, pid, "medium", "exit.superseded_by_earlier_trigger",
                 f"Anchored exit for {part.who(pid)} at earliest trigger {source} "
                 f"(#{part.eid_to_row.get(source)}, {ev['inferred_basis']}); {detail}")
        else:
            basis = ev.get("inferred_basis") or "named_cohort_exit"
            note(ev, pid, "low", f"auto_exit.{basis}",
                 f"Synthesized {ev['event_type']} ({basis}) for {part.who(pid)} "
                 f"anchored on {source} (#{part.eid_to_row.get(source)}).")
    for trigger, pid, basis, evidence in part.kept:
        if evidence and evidence["event_type"] == "other_material_event":
            message = (f"The seller continued considering {part.who(pid)}’s offer at {evidence['id']}. "
                       f"Omission from the invitation list at {trigger['id']} did not establish exclusion.")
        elif evidence and evidence["event_type"] != "bid":
            message = (f"Retained the reported exit for {part.who(pid)} at {evidence['id']}. "
                       f"Omission from the invitation list at {trigger['id']} did not establish exclusion.")
        else:
            message = f"{part.who(pid)} remained active at {trigger['id']}. No exit for {basis.replace('_', ' ')}."
            if evidence:
                message += f" Later bid {evidence['id']} gives evidence of continued participation."
        note(trigger, pid, "low", f"auto_exit.undo_{basis}", message)
    for flag in part.audit.flags:
        audit.flags.append(dict(flag, flag_id=f"af{len(audit.flags) + 1}"))
    for proc, number in part.process_num_by_id.items():
        lo, hi, point = part.live(proc)
        if proc in part.closed_procs or ((lo, hi, point) == (0, 0, 0) and not part.open_units[proc]):
            continue
        names = ", ".join(sorted(part.who(u) for u in part.open_units[proc])) or "unnamed cohort members"
        audit.add("medium", "participation.open_at_end",
                  f"Process {number} ends with live bounds [{lo}, {hi if hi is not None else 'open'}] "
                  f"(point {point if point is not None else 'open'}); open units: {names}.",
                  process_id=proc, process=number)
    return audit


def derive_deal(
    data: dict[str, Any],
    *,
    slug: str | None = None,
    source_path: str | None = None,
) -> DerivedDeal:
    """Deterministically derive all Layer 3 estimation tables & Layer 2 fields from one JSON ledger."""
    if not isinstance(data, dict):
        raise DeriveError("Ledger JSON root must be an object.")
    if data.get("schema_version") != spec.SCHEMA_VERSION:
        raise DeriveError(f"Expected {spec.SCHEMA_VERSION}. Historical ledgers must be reviewed against the current schema.")
    data = normalize(data)
    raw_deal = data.get("deal")
    if not isinstance(raw_deal, dict):
        raise DeriveError("Ledger JSON missing 'deal' object.")
    if slug and raw_deal.get("slug") and slug != raw_deal["slug"]:
        raise DeriveError(f"Requested deal {slug!r} differs from ledger deal {raw_deal['slug']!r}.")

    deal_slug = slug or raw_deal.get("slug") or (Path(source_path).stem if source_path else "unknown-deal")
    raw_processes = list(data.get("processes") or ())
    raw_questions = list(data.get("questions") or ())

    if not raw_processes:
        raise DeriveError("Ledger JSON must contain at least one process.")

    part = synthesize_exits(data, deal_slug)
    part.annotate(raw_questions)
    audit = _participation_audit(part)

    # Use the same reconstructed population as the research tables for lapse warnings.
    previous = {}
    for event in part.events:
        if not spec.sale_activity(event):
            continue
        pid, eid = event["process_id"], event["id"]
        before = previous.get(pid)
        lo = spec.parse_iso_date(event.get("date") or event.get("date_from"))
        if before and lo and before[0] and before[1] == 0 and (lo - before[0]).days >= 90:
            audit.add("medium", "process.zero_live_gap_90d", "No active bidders across a gap of at least 90 days. Check for a restart.",
                      process_id=pid, process=part.process_num_by_id[pid], event_id=eid, row=part.eid_to_row[eid])
        end = spec.parse_iso_date(event.get("date") or event.get("date_to"))
        if end is not None or before:
            previous[pid] = (end or before[0], part.live_at[eid][1])

    bids, other_scope, signed = derive_bids(part, audit)
    deadlines, rounds_out, requests = build_deadlines_and_rounds(
        part, bids, spec.parse_iso_date(raw_deal.get("filing_date")),
    )
    # Preserve the executed mix on the event even if this price was already formal.
    derived_events, info_access = build_events_and_info_access(part, [*bids, *signed], other_scope, requests)
    signing_prices = [s for s in signed if s["price_obs_terms__T1"] or s["formal_upgrade_any"]]

    # A terminated agreement remains evidence about its own process only.
    outcomes = {p["id"]: {"process_outcome": "open", "acquirer_id": "", "merger_signed": "",
                          "merger_announced": "", "signing_event_id": "", "announcement_event_id": ""}
                for p in raw_processes}
    for ev in part.events:
        pid, et = ev["process_id"], ev["event_type"]
        local = outcomes[pid]
        day = spec.exact_date(ev)
        if et == "merger_agreement_signed" and not ev.get("partial_signing"):
            local.update(process_outcome="signed", acquirer_id=ev["party_id"], merger_signed=day,
                         merger_announced="", signing_event_id=ev["id"], announcement_event_id="")
        elif et == "merger_announced" and local["process_outcome"] == "signed" and not local.get("announcement_event_id"):
            local.update(merger_announced=day, announcement_event_id=ev["id"])
        elif et == "process_terminated":
            local["process_outcome"] = "terminated"
    for proc in raw_processes[:-1]:
        local = outcomes[proc["id"]]
        if local["process_outcome"] != "terminated":
            local["process_outcome"] = "lapsed" if local["process_outcome"] == "open" else "terminated"
    final = outcomes[raw_processes[-1]["id"]]
    if final["process_outcome"] != "signed":
        final = {}
    parties_out = build_parties(part, final.get("acquirer_id", ""), bids, other_scope)
    processes_out, questions_out, deal_summary = build_processes_questions_and_deal(
        part, derived_events, bids, other_scope, rounds_out, outcomes, final, source_path, audit,
    )

    return DerivedDeal(
        slug=deal_slug,
        source_path=source_path,
        schema_version=str(data.get("schema_version") or spec.SCHEMA_VERSION),
        deal=deal_summary,
        processes=processes_out,
        parties=parties_out,
        rounds=rounds_out,
        deadlines=deadlines,
        # Counts above cover bids. A signing that first makes its price formal joins the price rows.
        bids=sorted([*bids, *signing_prices], key=lambda row: row["row"]),
        other_scope=other_scope,
        participation=part.participation,
        info_access=info_access,
        events=derived_events,
        questions=questions_out,
        audit_flags=audit.flags,
    )


def derive_file(path: Path | str, *, slug: str | None = None) -> DerivedDeal:
    """Load a ``ledger-json-v2`` JSON file from disk and run ``derive_deal``."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DeriveError(f"{p}: failed to read JSON ({type(exc).__name__}: {exc})") from exc
    from .validate import validate_ledger

    report = validate_ledger(data, input_path=p)
    if not report.ok:
        issue = report.mechanical_errors[0]
        raise DeriveError(f"{p}: {issue.path}: {issue.message}")
    return derive_deal(data, slug=slug, source_path=str(p))
