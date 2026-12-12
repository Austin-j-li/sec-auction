"""Deterministic Layer 3 Econometric Derivation Engine for ``ledger-json-v2``.

Single Source of Truth for BOTH Layer 3 analysis storage (``store.py``) and
Layer 2 deterministic audit projections (``project.py``) as well as the cockpit UI.
Neither ``project.py`` nor ``store.py`` should re-derive econometric quantities.

Pipeline architecture:
1. Pre-validation normalization (``normalize.py``): pure, non-mutating cleanup of
   nulls, empty strings/containers, false optional flags, and trivial defaults.
2. Unified two-stage participation (``participation.py``):
   - Stage 1 (``synthesize_exits``): single chronological walk driving
     ``ParticipationState.apply(...)`` inline with spell-bounded read-only lookahead,
     ``state.is_live()``-guarded ``deferred_after``, partial-cohort-bid remainders,
     AI-inferred exit undo/lockout checks, and replay-idempotence enforcement.
   - Stage 2 (``derive_participation``): pure lookahead-free replay of the exact
     same ``ParticipationState`` over ``unified_events``, exporting the unified
     transitive ``ancestors`` DAG to Pass 3.
3. Pass 3 bid derivation (``bids.py``): Formality (T0-T3), Conditions (H1-H3),
   CVR/Package separation (Decision D), and per-reading price observations (Decision F).
4. Pass 4 canonical Layer-3 table builders (``tables.py``).
"""

from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import spec
from .bids import (
    FINAL_ROUND_FINALITIES,
    FORMALITY_READINGS,
    NON_SPLIT_PROPAGATE_ACTIONS,
    T2_FORMAL_PRICE_KINDS,
    USABLE_PRICE_KINDS,
    derive_bids,
    derive_conditions,
    reading,
    unpack_cvr_and_package,
    unpack_stock,
    unpack_upfront,
)
from .normalize import normalize
from .participation import (
    CONTACT_EVENT_TYPES,
    ENTRY_EVENT_TYPES,
    OWN_ENTRY_CHANGES,
    AuditCollector,
    CohortState,
    ParticipationResult,
    ParticipationState,
    count_bounds,
    derive_participation,
    synthesize_exits,
)
from .tables import (
    AUDIT_FLAG_COLUMNS,
    BID_COLUMNS,
    DEADLINE_COLUMNS,
    DEAL_COLUMNS,
    EVENT_COLUMNS,
    INFO_ACCESS_COLUMNS,
    INITIATION_CODE_TO_EXCEL,
    INITIATION_EXCEL_TO_CODE,
    OTHER_SCOPE_COLUMNS,
    PARTICIPATION_COLUMNS,
    PARTY_COLUMNS,
    PRICE_UNIT_DISPLAY,
    PROCESS_COLUMNS,
    QUESTION_COLUMNS,
    READINGS_MANIFEST,
    ROUND_COLUMNS,
    SWITCHES,
    TABLE_SCHEMAS,
    build_deadlines_and_rounds,
    build_events_and_info_access,
    build_parties,
    build_processes_questions_and_deal,
)


DERIVE_VERSION = "ledger-derive-v2"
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

    @property
    def deal_rows(self) -> list[dict[str, Any]]:
        """Per-process deal rows (used for ``deal.csv``)."""
        return self.processes

    def to_tables(self) -> dict[str, list[dict[str, Any]]]:
        """Return all canonical Layer 3 tables keyed by SQLite table name."""
        return {
            "deals": [self.deal],
            "deal_processes": self.processes,
            "parties": self.parties,
            "rounds": self.rounds,
            "deadlines": self.deadlines,
            "bids": self.bids,
            "other_scope": self.other_scope,
            "participation": self.participation,
            "info_access": self.info_access,
            "events": self.events,
            "questions": self.questions,
            "audit_flags": self.audit_flags,
        }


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
    raw_parties = list(data.get("parties") or ())
    raw_events = list(data.get("events") or ())
    raw_rounds = spec.extract_rounds_from_events(raw_events)
    raw_questions = list(data.get("questions") or ())

    if not raw_processes:
        raise DeriveError("Ledger JSON must contain at least one process.")

    process_num_by_id: dict[str, int] = {p["id"]: int(p["process_num"]) for p in raw_processes}
    process_id_by_num: dict[int, str] = {int(p["process_num"]): p["id"] for p in raw_processes}
    round_by_id: dict[str, dict[str, Any]] = {r["id"]: r for r in raw_rounds}
    rounds_by_proc_num: dict[tuple[str, int], str] = {
        (r["process_id"], int(r["round_num"])): r["id"] for r in raw_rounds
    }
    party_by_id: dict[str, dict[str, Any]] = {p["id"]: p for p in raw_parties}
    target_short = str(raw_deal.get("target_short_name") or spec.DEFAULT_TARGET_SHORT_NAME)
    party_names: dict[str, str] = {spec.TARGET_PARTY_ID: target_short}
    for p in raw_parties:
        party_names[p["id"]] = str(p["name"])

    def _who(pid: str) -> str:
        return party_names.get(pid, pid)

    def _round_val(ev: dict[str, Any]) -> Any:
        rid = ev.get("round_id")
        if rid is not None and rid in round_by_id:
            return int(round_by_id[rid]["round_num"])
        st = ev.get("stage")
        if st == "pre":
            return 0
        if st == "post":
            return "post"
        return ""

    audit = AuditCollector(deal=deal_slug)

    # Identify unflagged partial-only candidates BEFORE Stage 1 auto-closure
    bid_types_by_proc_party: dict[tuple[str, str], set[str]] = defaultdict(set)
    non_partial_by_proc_party: set[tuple[str, str]] = set()
    exit_by_proc_party: set[tuple[str, str]] = set()
    for ev in raw_events:
        proc_id, pid, et = ev["process_id"], ev["party_id"], ev["event_type"]
        if pid == spec.TARGET_PARTY_ID:
            continue
        if et in spec.BID_EVENT_TYPES:
            bid_types_by_proc_party[(proc_id, pid)].add(et)
        if et != "other_scope_bid" and not ev.get("partial_signing"):
            non_partial_by_proc_party.add((proc_id, pid))
        if et in spec.EXIT_EVENT_TYPES | {"re_entered"}:
            exit_by_proc_party.add((proc_id, pid))

    partial_only_candidates: set[tuple[str, str]] = {
        pair for pair, evs in bid_types_by_proc_party.items() if evs == {"other_scope_bid"}
    }
    scope_uncertain: set[tuple[str, str]] = set()
    for proc_id, pid in sorted(partial_only_candidates):
        party = party_by_id.get(pid, {})
        if party.get("scope_only_partial") is True:
            continue
        if (proc_id, pid) not in non_partial_by_proc_party:
            continue
        if (proc_id, pid) not in exit_by_proc_party:
            scope_uncertain.add((proc_id, pid))
            audit.add(
                "high",
                "scope.partial_only_unclosed",
                f"{_who(pid)} has only other_scope_bid rows plus non-partial rows with no pivot exit; "
                "counted as [0, 1] with point 0 in participation.",
                process_id=proc_id,
                process=process_num_by_id.get(proc_id),
                party_id=pid,
                who=_who(pid),
            )

    # Stage 1: Single chronological walk driving ParticipationState inline
    stage1_kw: dict[str, Any] = {
        "deal_slug": deal_slug,
        "process_num_by_id": process_num_by_id,
        "process_id_by_num": process_id_by_num,
        "round_by_id": round_by_id,
        "rounds_by_proc_num": rounds_by_proc_num,
        "party_by_id": party_by_id,
        "party_names": party_names,
        "scope_uncertain": scope_uncertain,
    }
    unified_events, undo_records, superseded_eid_map = synthesize_exits(raw_events, **stage1_kw)

    # Replay-idempotence invariant: Stage 1(unified_events) must produce the exact same stream
    replayed_events, _, _ = synthesize_exits(unified_events, **stage1_kw)
    if [ev["id"] for ev in replayed_events] != [ev["id"] for ev in unified_events]:
        audit.add(
            "high",
            "block.stage1_replay_mismatch",
            f"Stage 1 replay-idempotence mismatch on deal {deal_slug!r}: "
            f"len(unified)={len(unified_events)} vs len(replayed)={len(replayed_events)}.",
        )

    # Final unified sequential row numbers 1..M
    eid_to_row: dict[str, int] = {ev["id"]: row_num for row_num, ev in enumerate(unified_events, start=1)}
    for old_eid, new_eid in superseded_eid_map.items():
        if new_eid in eid_to_row:
            eid_to_row[old_eid] = eid_to_row[new_eid]

    # Invert questions[].event_ids -> Flag column on events
    event_flags: dict[str, list[str]] = defaultdict(list)
    for q_idx, q in enumerate(raw_questions, start=1):
        q_label = f"Q{q_idx}"
        for ref_eid in q.get("event_ids") or ():
            mapped_eid = superseded_eid_map.get(ref_eid, ref_eid)
            if q_label not in event_flags[mapped_eid]:
                event_flags[mapped_eid].append(q_label)

    def _flag_str(eid: str) -> str:
        return ", ".join(event_flags.get(eid, ()))

    # Emit audit flags for every accepted auto-exit and undo
    for ev in unified_events:
        if ev.get("_synthetic"):
            proc_id = ev["process_id"]
            rid = ev.get("round_id") or ""
            pid = ev["party_id"]
            superseded_id = ev.get("_superseded_event_id")
            if superseded_id:
                audit.add(
                    "medium",
                    "exit.superseded_by_earlier_trigger",
                    f"Anchored exit for {_who(pid)} at earliest trigger {ev['_source_event_id']} "
                    f"(#{eid_to_row.get(ev['_source_event_id'])}, {ev['inferred_basis']}); "
                    f"superseded later AI exit {superseded_id} while preserving its exit reason and quote.",
                    process_id=proc_id,
                    process=process_num_by_id.get(proc_id),
                    round_id=rid,
                    round_val=_round_val(ev),
                    event_id=ev["id"],
                    row=eid_to_row[ev["id"]],
                    party_id=pid,
                    who=_who(pid),
                )
            else:
                basis_lbl = ev.get("inferred_basis") or "named_cohort_exit"
                audit.add(
                    "low",
                    f"auto_exit.{basis_lbl}",
                    f"Synthesized {ev['event_type']} ({basis_lbl}) for {_who(pid)} "
                    f"anchored on {ev['_source_event_id']} (#{eid_to_row.get(ev['_source_event_id'])}).",
                    process_id=proc_id,
                    process=process_num_by_id.get(proc_id),
                    round_id=rid,
                    round_val=_round_val(ev),
                    event_id=ev["id"],
                    row=eid_to_row[ev["id"]],
                    party_id=pid,
                    who=_who(pid),
                )
    for _, basis, info in undo_records:
        trig = info["trigger"]
        proc_id = info["proc_id"]
        pid = info["party_id"]
        opt_a = info.get("option_a_bid")
        opt_a_eid = opt_a.get("id") if isinstance(opt_a, dict) else None
        opt_a_txt = (
            f" (Option A later bid {opt_a_eid} #{eid_to_row.get(opt_a_eid)})"
            if opt_a_eid
            else ""
        )
        audit.add(
            "low",
            f"auto_exit.undo_{basis}",
            f"Never-left undo cancelled tentative {basis} exit for {_who(pid)} "
            f"at {trig['id']} (#{eid_to_row.get(trig['id'])}){opt_a_txt}.",
            process_id=proc_id,
            process=process_num_by_id.get(proc_id),
            round_id=trig.get("round_id") or "",
            round_val=_round_val(trig),
            event_id=trig["id"],
            row=eid_to_row.get(trig["id"]),
            party_id=pid,
            who=_who(pid),
        )

    # Stage 2: Pure lookahead-free replay of ParticipationState over unified_events
    part = derive_participation(
        unified_events,
        deal_slug=deal_slug,
        raw_processes=raw_processes,
        process_num_by_id=process_num_by_id,
        process_id_by_num=process_id_by_num,
        round_by_id=round_by_id,
        party_by_id=party_by_id,
        party_names=party_names,
        eid_to_row=eid_to_row,
        audit=audit,
        flag_fn=_flag_str,
        scope_uncertain=scope_uncertain,
    )

    # Use the same reconstructed population as the research tables for lapse warnings.
    previous = {}
    for event in unified_events:
        if event.get("stage") == "post" or event.get("partial_signing") or event["event_type"] == "other_scope_bid":
            continue
        pid, eid = event["process_id"], event["id"]
        before = previous.get(pid)
        lo = spec.parse_iso_date(event.get("date") or event.get("date_from"))
        if before and lo and before[0] and before[1] == 0 and (lo - before[0]).days >= 90:
            audit.add("medium", "process.zero_live_gap_90d", "No active bidders across a gap of at least 90 days. Check for a restart.",
                      process_id=pid, process=process_num_by_id[pid], event_id=eid, row=eid_to_row[eid])
        previous[pid] = (spec.parse_iso_date(event.get("date") or event.get("date_to")), part.live_at[eid][1])

    # Pass 3: Bid derivation (consuming unified ancestors DAG from Stage 2)
    bids, other_scope, event_bid_meta = derive_bids(
        unified_events,
        deal_slug=deal_slug,
        process_num_by_id=process_num_by_id,
        process_id_by_num=process_id_by_num,
        round_by_id=round_by_id,
        party_by_id=party_by_id,
        party_names=party_names,
        eid_to_row=eid_to_row,
        live_at=part.live_at,
        status_at=part.status_at,
        event_count_meta=part.event_count_meta,
        eligible_at=part.eligible_at,
        partial_only_candidates=partial_only_candidates,
        audit=audit,
        flag_fn=_flag_str,
        round_val_fn=_round_val,
        ancestors_at=part.ancestors_at,
    )

    # Pass 4: Canonical Layer-3 table builders
    deadlines, rounds_out, due_status_by_eid = build_deadlines_and_rounds(
        unified_events,
        deal_slug=deal_slug,
        raw_processes=raw_processes,
        raw_rounds=raw_rounds,
        process_num_by_id=process_num_by_id,
        party_names=party_names,
        eid_to_row=eid_to_row,
        bids=bids,
        participation=part.participation,
        live_at=part.live_at,
        changed_eids=part.changed_eids,
        openings=part.openings,
        opening_reentries=part.opening_reentries,
        admitted_at=part.admitted_at,
        round_val_fn=_round_val,
        filing_date=spec.parse_iso_date(raw_deal.get("filing_date")),
    )
    derived_events, info_access = build_events_and_info_access(
        unified_events,
        deal_slug=deal_slug,
        process_num_by_id=process_num_by_id,
        party_by_id=party_by_id,
        party_names=party_names,
        eid_to_row=eid_to_row,
        live_at=part.live_at,
        event_bid_meta=event_bid_meta,
        event_count_meta=part.event_count_meta,
        event_exit_meta=part.event_exit_meta,
        flag_fn=_flag_str,
        round_val_fn=_round_val,
        due_status_by_eid=due_status_by_eid,
    )
    by_id = {e["event_id"]: e for e in derived_events}
    for deadline in deadlines:
        for event_id in (deadline.get("setting_event_id"), deadline.get("event_id")):
            if event_id:
                by_id[event_id].update(request_id=deadline["request_id"], recipient_party_ids=deadline["recipient_party_ids"])
    for bid in bids:
        for key in ("request_id", "response_timing", "live_lo", "live_hi", "live_point"):
            by_id[bid["event_id"]][key] = bid.get(key)

    # A terminated agreement remains evidence about its own process only.
    outcomes = {p["id"]: {"process_outcome": "open", "acquirer_id": "", "merger_signed": "",
                          "merger_announced": "", "signing_event_id": "", "announcement_event_id": ""}
                for p in raw_processes}
    for ev in unified_events:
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
    acquirer_id = final.get("acquirer_id", "")
    parties_out = build_parties(
        list(party_by_id.values()),
        deal_slug=deal_slug,
        events=unified_events,
        process_num_by_id=process_num_by_id,
        acquirer_id=acquirer_id,
        bids=bids,
        other_scope=other_scope,
        participation=part.participation,
    )
    processes_out, questions_out, deal_summary = build_processes_questions_and_deal(
        data=data,
        raw_deal=raw_deal,
        raw_processes=raw_processes,
        raw_parties=raw_parties,
        raw_questions=raw_questions,
        unified_events=unified_events,
        derived_events=derived_events,
        bids=bids,
        other_scope=other_scope,
        rounds_out=rounds_out,
        party_by_id=party_by_id,
        round_by_id=round_by_id,
        eid_to_row=eid_to_row,
        member_of_cohort=part.member_of_cohort,
        nda_singles=part.nda_singles,
        nda_cohorts=part.nda_cohorts,
        uncertain_nda_singles=part.uncertain_nda_singles,
        uncertain_nda_cohorts=part.uncertain_nda_cohorts,
        acquirer_id=acquirer_id,
        signed_date=final.get("merger_signed", ""),
        announced_date=final.get("merger_announced", ""),
        outcomes=outcomes,
        scope_uncertain=scope_uncertain,
        deal_slug=deal_slug,
        target_short=target_short,
        source_path=source_path,
        audit=audit,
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
        bids=bids,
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


__all__ = [
    "AUDIT_FLAG_COLUMNS",
    "AuditCollector",
    "BID_COLUMNS",
    "CONTACT_EVENT_TYPES",
    "CohortState",
    "DEADLINE_COLUMNS",
    "DEAL_COLUMNS",
    "DERIVE_VERSION",
    "DerivedDeal",
    "DeriveError",
    "ENTRY_EVENT_TYPES",
    "EVENT_COLUMNS",
    "FINAL_ROUND_FINALITIES",
    "FORMALITY_READINGS",
    "INFO_ACCESS_COLUMNS",
    "INITIATION_CODE_TO_EXCEL",
    "INITIATION_EXCEL_TO_CODE",
    "NON_SPLIT_PROPAGATE_ACTIONS",
    "OTHER_SCOPE_COLUMNS",
    "OWN_ENTRY_CHANGES",
    "PARTICIPATION_COLUMNS",
    "PARTY_COLUMNS",
    "PRICE_UNIT_DISPLAY",
    "PROCESS_COLUMNS",
    "ParticipationResult",
    "ParticipationState",
    "QUESTION_COLUMNS",
    "READINGS_MANIFEST",
    "ROUND_COLUMNS",
    "SWITCHES",
    "T2_FORMAL_PRICE_KINDS",
    "TABLE_SCHEMAS",
    "TOOL_VERSION",
    "USABLE_PRICE_KINDS",
    "cell",
    "count_bounds",
    "derive_conditions",
    "derive_deal",
    "derive_file",
    "derive_participation",
    "reading",
    "synthesize_exits",
    "unpack_cvr_and_package",
    "unpack_stock",
    "unpack_upfront",
]
