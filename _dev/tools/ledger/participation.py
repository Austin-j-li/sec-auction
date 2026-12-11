"""Unified ParticipationState & Two-Stage Participation Engine (Stage 1 + Stage 2).

Single Source of Truth for:
- ``ParticipationState``: ``status``, ``live_single``, ``open_units``,
  ``open_cohorts``, ``member_of_cohort``, one unified transitive ``ancestors`` DAG
  (covering cohort emergence, ``from_cohorts``, and ``bidding_group_changed``),
  per-process NDA screen state (``count.named_ids`` overlap-safe), and all 9
  ``block.*`` hard-block invariants.
- Stage 1 (``synthesize_exits``): single chronological walk driving
  ``ParticipationState.apply(...)`` inline with spell-bounded read-only lookahead,
  ``state.is_live()``-guarded ``deferred_after``, partial-cohort-bid remainder
  closure (``remaining - submitted_count``), AI-inferred exit undo/lockout checks,
  and same-day P1/P3 event-index chronological tie-breaking.
- Stage 2 (``derive_participation``): pure lookahead-free replay of the exact
  same ``ParticipationState`` over ``unified_events``, exporting the unified
  ``ancestors`` DAG to Pass 3 (``bids.py``) and NDA screen maps to Pass 4 (``tables.py``).
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from . import spec

ENTRY_EVENT_TYPES = frozenset({"nda_signed", "bid", "stage_admission"})
CONTACT_EVENT_TYPES = frozenset({"contact", "bidder_interest", "target_interest"})
OWN_ENTRY_CHANGES = frozenset({"entry", "re-entry", "entry (late contact)"})
_AI_BOILERPLATE_EXIT_TYPES = frozenset({"dropped_by_target", "did_not_submit", "not_selected_at_signing"})
_PARTICIPATION_COUNT_EVENTS = (
    spec.WHOLE_BID_EVENT_TYPES
    | spec.EXIT_EVENT_TYPES
    | frozenset({"nda_signed", "stage_admission", "re_entered", "bidding_group_changed"})
)


# ---------------------------------------------------------------------------
# Shared pure helpers & audit collector
# ---------------------------------------------------------------------------
def iso_str(d: dt.date | None) -> str:
    return d.isoformat() if d is not None else ""


def mmddyyyy(d: dt.date | None) -> str:
    return d.strftime("%m/%d/%Y") if d is not None else ""


def event_when_display(ev: dict[str, Any], sort_d: dt.date | None) -> str:
    if isinstance(ev.get("when"), str) and ev["when"].strip():
        return ev["when"].strip()
    exact = spec.parse_iso_date(ev.get("date"))
    return mmddyyyy(exact if exact is not None else sort_d)


def types_compatible(bidder_type: str, cohort_type: str) -> bool:
    return not (
        (bidder_type == "strategic" and cohort_type == "financial")
        or (bidder_type == "financial" and cohort_type == "strategic")
    )


def count_bounds(count_obj: dict[str, Any] | None) -> tuple[int | None, int | None, int | None, str]:
    """Decision A gross count bounds ``(lo, hi, point, kind)`` from typed Layer-1 ``count``."""
    if count_obj is None:
        return 1, 1, 1, "exact"
    kind = str(count_obj.get("kind", "unknown"))
    if kind == "cohort_remainder":
        return None, None, None, "cohort_remainder"
    if kind == "exact":
        n = int(count_obj["n"])
        return n, n, n, kind
    if kind == "range":
        return int(count_obj["lo"]), int(count_obj["hi"]), None, kind
    if kind == "at_least":
        return int(count_obj["n"]), None, None, kind
    if kind == "more_than":
        return int(count_obj["n"]) + 1, None, None, kind
    if kind == "at_most":
        return 1, int(count_obj["n"]), None, kind
    if kind == "fewer_than":
        return 1, max(1, int(count_obj["n"]) - 1), None, kind
    if kind == "nearly":
        upper = max(1, int(count_obj["n"]) - 1)
        return 1, upper, upper, kind
    if kind == "approx":
        return 1, None, int(count_obj["n"]), kind
    if kind == "several":
        return 2, None, None, kind
    return 1, None, None, kind


def _subtract_named_count(
    lo: int | None, hi: int | None, pt: int | None, kind: str, n_sub: int,
) -> tuple[int | None, int | None, int | None]:
    if n_sub <= 0 or kind == "cohort_remainder":
        return lo, hi, pt
    n_lo = max(0, (lo or 0) - n_sub)
    n_hi = None if hi is None else max(0, hi - n_sub)
    n_pt = None if pt is None else max(0, pt - n_sub)
    if kind == "exact":
        n_hi = n_pt = n_lo
    return n_lo, n_hi, n_pt


def _exit_count_bounds(count_obj: dict[str, Any] | None) -> tuple[int | None, int | None, int | None, str, int]:
    """Net cohort-exit bounds ``(lo, hi, pt, kind, n_named)`` subtracting ``count.named_ids``."""
    lo, hi, pt, kind = count_bounds(count_obj)
    n_named = len(set((count_obj or {}).get("named_ids") or ()))
    if kind != "cohort_remainder" and n_named > 0:
        lo, hi, pt = _subtract_named_count(lo, hi, pt, kind, n_named)
    return lo, hi, pt, kind, n_named


def exact_count_cell(count_obj: dict[str, Any] | None, lo: int | None, hi: int | None) -> int | None:
    if count_obj is None:
        return 1
    kind = str(count_obj.get("kind", "unknown"))
    if kind == "cohort_remainder":
        return lo if (lo is not None and hi is not None and lo == hi and lo > 0) else None
    if kind == "exact" and lo is not None and lo >= 1:
        return lo
    return None


@dataclass
class AuditCollector:
    deal: str
    flags: list[dict[str, Any]] = field(default_factory=list)

    def add(
        self,
        priority: str,
        code: str,
        message: str,
        *,
        process_id: str = "",
        process: int | None = None,
        round_id: str = "",
        round_val: Any = "",
        event_id: str = "",
        row: int | None = None,
        party_id: str = "",
        who: str = "",
    ) -> None:
        self.flags.append({
            "deal": self.deal, "flag_id": f"af{len(self.flags) + 1}",
            "priority": priority, "code": code,
            "process_id": process_id, "process": process,
            "round_id": round_id, "round": round_val,
            "event_id": event_id, "row": row,
            "party_id": party_id, "who": who, "message": message,
        })


def live_of(s: dict[str, Any]) -> tuple[int, int | None, int | None]:
    return (
        max(0, s["lo"]),
        None if s["hi_open"] else max(0, s["hi"]),
        None if s["point_open"] else max(0, s["point"]),
    )


def shift_live_state(s: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> None:
    for key in ("lo", "hi", "point"):
        s[key] += after[key] - before[key]
    for key in ("hi_open", "point_open"):
        s[key] = (s[key] - (before[key] - after[key])) | (after[key] - before[key])


def collect_contact_only_cohorts(
    events: list[dict[str, Any]],
    party_by_id: dict[str, dict[str, Any]],
) -> set[tuple[str, str]]:
    contacted, entered_c = set(), set()
    for ev in events:
        pid = ev.get("party_id")
        party = party_by_id.get(pid) if isinstance(pid, str) else None
        if not party or party.get("role") != "cohort":
            continue
        key, et = (ev["process_id"], pid), ev.get("event_type")
        if et in CONTACT_EVENT_TYPES:
            contacted.add(key)
        elif et in (ENTRY_EVENT_TYPES | {"re_entered"}):
            entered_c.add(key)
    return contacted - entered_c


# ---------------------------------------------------------------------------
# Unified CohortState & ParticipationState (SSOT for Stage 1 and Stage 2)
# ---------------------------------------------------------------------------
@dataclass
class CohortState:
    cohort_id: str
    bidder_type: str
    entry_pos: int
    added: tuple[int, int | None, int | None]
    named_ids: set[str]
    already_counted_ids: set[str] = field(default_factory=set)
    parent_cohort_ids: frozenset[str] = frozenset()
    pending_activation: bool = False
    emerged: set[str] = field(default_factory=set)
    emerged_pos: dict[str, int] = field(default_factory=dict)
    exited_while_open: set[str] = field(default_factory=set)
    partial_exits_lo: int = 0
    partial_exits_hi: int = 0
    partial_exits_point: int = 0
    partial_hi_open: bool = False
    partial_point_open: bool = False
    remainder_closed: bool = False

    def remaining_bounds(self) -> tuple[int, int | None, int | None]:
        a_lo, a_hi, a_pt = self.added
        k = len(self.emerged)
        rem_lo = max(0, a_lo - k - self.partial_exits_hi) if not self.partial_hi_open else 0
        rem_hi = None if a_hi is None else max(0, a_hi - k - self.partial_exits_lo)
        rem_pt = None if (a_pt is None or self.partial_point_open) else max(0, a_pt - k - self.partial_exits_point)
        return rem_lo, rem_hi, rem_pt

    def has_remaining(self) -> bool:
        if self.remainder_closed or self.pending_activation:
            return False
        _, rem_hi, _ = self.remaining_bounds()
        return rem_hi is None or rem_hi > 0

    def unnamed_capacity_hi(self, status: dict[tuple[str, str], str], proc_id: str) -> int | None:
        _, rem_hi, _ = self.remaining_bounds()
        if rem_hi is None:
            return None
        pending_named = sum(1 for x in self.named_ids if x not in self.emerged and status.get((proc_id, x)) != "live")
        return max(0, rem_hi - pending_named)


@dataclass
class PooledDebit:
    parents: set[str]
    lo: int
    hi: int | None
    point: int | None


@dataclass
class ParticipationResult:
    participation: list[dict[str, Any]]
    live_at: dict[str, tuple[int, int | None, int | None]]
    status_at: dict[str, str | None]
    changed_eids: set[str]
    event_count_meta: dict[str, tuple[int | None, int | None, int | None, int | None, str]]
    event_exit_meta: dict[str, dict[str, Any]]
    openings: dict[tuple[str, str], dict[str, Any]]
    opening_reentries: set[tuple[str, str, int]]
    member_of_cohort: dict[tuple[str, str], str]
    ancestors: dict[tuple[str, str], set[str]]
    ancestors_at: dict[str, frozenset[str]]
    nda_singles: dict[str, set[str]]
    nda_cohorts: dict[str, dict[str, tuple[int, int | None, int | None]]]
    uncertain_nda_singles: dict[str, set[str]]
    uncertain_nda_cohorts: dict[str, dict[str, int | None]]


class ParticipationState:
    """Single source of truth for participation & NDA accounting across Stage 1 and Stage 2."""

    def __init__(
        self,
        *,
        deal_slug: str,
        party_by_id: dict[str, dict[str, Any]],
        party_names: dict[str, str],
        process_num_by_id: dict[str, int],
        process_id_by_num: dict[int, str],
        round_by_id: dict[str, dict[str, Any]],
        scope_uncertain: set[tuple[str, str]] | frozenset[tuple[str, str]],
        contact_only_cohorts: set[tuple[str, str]] | frozenset[tuple[str, str]],
        audit: AuditCollector | None = None,
        flag_fn: Callable[[str], str] | None = None,
    ) -> None:
        self.deal_slug = deal_slug
        self.party_by_id = party_by_id
        self.party_names = party_names
        self.process_num_by_id = process_num_by_id
        self.process_id_by_num = process_id_by_num
        self.round_by_id = round_by_id
        self.scope_uncertain = scope_uncertain
        self.contact_only_cohorts = contact_only_cohorts
        self.audit = audit
        self._flag_fn = flag_fn or (lambda _eid: "")
        self._prev_sort: dt.date | None = None

        self.status: dict[tuple[str, str], str] = {}
        self.live_single: dict[str, set[str]] = defaultdict(set)
        self.open_units: dict[str, set[str]] = defaultdict(set)
        self.open_cohorts: dict[str, dict[str, CohortState]] = defaultdict(dict)
        self.pooled_debits: dict[str, list[PooledDebit]] = defaultdict(list)
        self.uncertain_cohort_hi: dict[str, dict[str, int | None]] = defaultdict(dict)
        self.member_of_cohort: dict[tuple[str, str], str] = {}
        self.ancestors: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.ancestors_at: dict[str, frozenset[str]] = {}
        self.entered: dict[tuple[str, str], tuple[int, int | None, int | None]] = {}
        self.closed_procs: set[str] = set()
        self.proc_has_prior_nda_or_bid: set[str] = set()

        # NDA screen state (computed inline to prevent double-subtraction under count.named_ids)
        self.nda_singles: dict[str, set[str]] = defaultdict(set)
        self.nda_cohorts: dict[str, dict[str, tuple[int, int | None, int | None]]] = defaultdict(dict)
        self.uncertain_nda_singles: dict[str, set[str]] = defaultdict(set)
        self.uncertain_nda_cohorts: dict[str, dict[str, int | None]] = defaultdict(dict)
        self.nda_cohort_members: dict[str, set[str]] = defaultdict(set)

        self.openings: dict[tuple[str, str], dict[str, Any]] = {}
        self.opened_on: dict[str, tuple[tuple[str, str], int, dt.date | None]] = {}
        self.opening_reentries: set[tuple[str, str, int]] = set()
        self.participation: list[dict[str, Any]] = []
        self.live_at: dict[str, tuple[int, int | None, int | None]] = {}
        self.status_at: dict[str, str | None] = {}
        self.changed_eids: set[str] = set()
        self.event_count_meta: dict[str, tuple[int | None, int | None, int | None, int | None, str]] = {}
        self.event_exit_meta: dict[str, dict[str, Any]] = {}

    def _who(self, pid: str) -> str:
        return self.party_names.get(pid, pid)

    def _round_val(self, ev: dict[str, Any]) -> Any:
        rid = ev.get("round_id")
        if rid is not None and rid in self.round_by_id:
            return int(self.round_by_id[rid]["round_num"])
        st = ev.get("stage")
        return 0 if st == "pre" else ("post" if st == "post" else "")

    def _flag(self, priority: str, code: str, message: str, *, ev: dict[str, Any], row_num: int | None, pid: str | None = None) -> None:
        if self.audit is None:
            return
        proc_id = ev["process_id"]
        use_pid = pid if pid is not None else ev["party_id"]
        self.audit.add(
            priority, code, message,
            process_id=proc_id, process=self.process_num_by_id[proc_id],
            round_id=ev.get("round_id") or "", round_val=self._round_val(ev),
            event_id=ev["id"], row=row_num, party_id=use_pid, who=self._who(use_pid),
        )

    def _record_row(
        self,
        ev: dict[str, Any],
        row_num: int | None,
        dates: tuple[dt.date | None, dt.date | None, dt.date | None],
        *,
        proc_id: str | None = None,
        rid: str | None = None,
        rval: Any = None,
        btype_excel: str = "",
        change: str,
        count_kind: str = "",
        counts: tuple[int | None, int | None, int | None] = (None, None, None),
        delta: tuple[int | None, int | None, int | None] | None = None,
        live_now: tuple[int, int | None, int | None] = (0, 0, 0),
        exit_meta: dict[str, Any] | None = None,
        note: str | None = None,
    ) -> None:
        use_proc = proc_id if proc_id is not None else ev["process_id"]
        sort_d, from_d, to_d = dates
        pid, et, ex = ev["party_id"], ev["event_type"], (exit_meta or {})
        self.participation.append({
            "deal": self.deal_slug, "process_id": use_proc, "process": self.process_num_by_id[use_proc],
            "round_id": (ev.get("round_id") or "") if rid is None else rid,
            "round": self._round_val(ev) if rval is None else rval,
            "event_id": ev["id"], "row": row_num,
            "when": event_when_display(ev, sort_d),
            "sort_date": iso_str(sort_d), "date_from": iso_str(from_d), "date_to": iso_str(to_d),
            "party_id": pid, "who": self._who(pid), "unit": spec.unit_key(self._who(pid)),
            "type": btype_excel, "event_type": et, "event": spec.EVENT_TYPE_TO_EXCEL[et],
            "change": change, "inferred": "Y" if ev.get("inferred") is True else "",
            "exit_inferred": ex.get("exit_inferred", ""), "exit_actor": ex.get("exit_actor", ""),
            "exit_source": ex.get("exit_source", ""), "inferred_basis": ex.get("inferred_basis", ""),
            "exit_reason": ex.get("exit_reason", ""),
            "exit__inferred_as_dropout": ex.get("exit__inferred_as_dropout", ""),
            "exit__inferred_as_censoring": ex.get("exit__inferred_as_censoring", ""),
            "count_kind": count_kind, "count_lo": counts[0], "count_hi": counts[1], "count_point": counts[2],
            "delta_lo": delta[0] if delta else None, "delta_hi": delta[1] if delta else None, "delta_point": delta[2] if delta else None,
            "live_lo": live_now[0], "live_hi": live_now[1], "live_point": live_now[2],
            "flag": self._flag_fn(ev["id"]), "note": str(ev.get("note") or "") if note is None else note,
        })

    def _link_ancestor(self, proc_id: str, child: str, parent: str) -> None:
        if child and parent and child != parent:
            self.ancestors[(proc_id, child)].add(parent)
            self.ancestors[(proc_id, child)] |= self.ancestors.get((proc_id, parent), set())

    def ancestors_of(self, proc_id: str, pid: str) -> set[str]:
        return self.ancestors.get((proc_id, pid), set())

    def _cohort_ancestors(self, proc_id: str, pid: str) -> list[str]:
        return sorted(
            a for a in self.ancestors_of(proc_id, pid)
            if self.party_by_id.get(a, {}).get("role") == "cohort"
        )

    def is_live(self, proc_id: str, pid: str) -> bool:
        if self.status.get((proc_id, pid)) != "live":
            return False
        party = self.party_by_id.get(pid)
        if party and party.get("role") == "cohort":
            c = self.open_cohorts[proc_id].get(pid)
            return c is not None and c.has_remaining()
        return pid in self.live_single[proc_id]

    def live_units_for_triggers(self, proc_id: str) -> list[tuple[str, bool]]:
        singles = [(pid, False) for pid in sorted(self.live_single[proc_id]) if (proc_id, pid) not in self.scope_uncertain]
        cohorts = [
            (cid, True) for cid in sorted(self.open_cohorts[proc_id])
            if self.open_cohorts[proc_id][cid].has_remaining() and (proc_id, cid) not in self.scope_uncertain
        ]
        return singles + cohorts

    def has_open_cohort(self, proc_id: str) -> bool:
        return any(c.has_remaining() for c in self.open_cohorts[proc_id].values())

    def recount(self, proc_id: str) -> dict[str, Any]:
        named = self.live_single[proc_id]
        certain = sum(1 for k in named if (proc_id, k) not in self.scope_uncertain)
        s: dict[str, Any] = {"lo": certain, "hi": len(named), "point": certain, "hi_open": set(), "point_open": set()}
        coh_lo, coh_hi, coh_pt = 0, 0, 0
        coh_hi_open: set[str] = set()
        coh_pt_open: set[str] = set()
        for cid, c in self.open_cohorts[proc_id].items():
            if c.remainder_closed or c.pending_activation:
                continue
            r_lo, r_hi, r_pt = c.remaining_bounds()
            coh_lo += r_lo
            if r_hi is None:
                coh_hi_open.add(cid)
            else:
                coh_hi += r_hi
            if r_pt is None:
                coh_pt_open.add(cid)
            else:
                coh_pt += r_pt
        for deb in self.pooled_debits[proc_id]:
            coh_lo = 0 if deb.hi is None else max(0, coh_lo - deb.hi)
            if not coh_hi_open:
                coh_hi = max(0, coh_hi - deb.lo)
            if deb.point is None:
                coh_pt_open.add("_pooled")
            elif not coh_pt_open:
                coh_pt = max(0, coh_pt - deb.point)
        s["lo"] += coh_lo
        if coh_hi_open:
            s["hi_open"].update(coh_hi_open)
        else:
            s["hi"] += coh_hi
        if coh_pt_open:
            s["point_open"].update(coh_pt_open)
        else:
            s["point"] += coh_pt
        for cid, u_hi in self.uncertain_cohort_hi[proc_id].items():
            if u_hi is None:
                s["hi_open"].add(cid)
            else:
                s["hi"] += u_hi
        return s

    def live(self, proc_id: str) -> tuple[int, int | None, int | None]:
        return live_of(self.recount(proc_id))

    def _open_cohort(
        self,
        proc_id: str,
        cid: str,
        btype: str,
        pos: int,
        added: tuple[int, int | None, int | None],
        named_ids: set[str],
        already_counted_ids: set[str],
        *,
        parent_cohort_ids: frozenset[str] = frozenset(),
        pending: bool = False,
    ) -> CohortState:
        self.status[(proc_id, cid)] = "live"
        self.open_units[proc_id].add(cid)
        if not pending:
            self.entered[(proc_id, cid)] = added
        c_state = CohortState(
            cohort_id=cid, bidder_type=btype or "unknown", entry_pos=pos, added=added,
            named_ids=named_ids, already_counted_ids=already_counted_ids,
            parent_cohort_ids=parent_cohort_ids, pending_activation=pending,
        )
        self.open_cohorts[proc_id][cid] = c_state
        if not pending and not c_state.has_remaining():
            self._close_cohort(proc_id, cid)
        return c_state

    def _split_named_overlap(
        self,
        proc_id: str,
        pid: str,
        lo: int | None,
        hi: int | None,
        pt: int | None,
        count_obj: dict[str, Any] | None,
        *,
        live_only: bool,
        ev: dict[str, Any],
        row_num: int | None,
    ) -> tuple[tuple[int, int | None, int | None], set[str], set[str]]:
        """Subtract already-counted ``count.named_ids`` from gross bounds -> ``(net, pending_named, already_counted)``."""
        raw_named = set((count_obj or {}).get("named_ids") or ())
        already = {
            x for x in raw_named
            if (self.status.get((proc_id, x)) == "live" if live_only else self.status.get((proc_id, x)) is not None)
        }
        n_raw, n_al = len(raw_named), len(already)
        if hi is not None and hi < n_raw:
            pnum = self.process_num_by_id[proc_id]
            self._flag(
                "high", "block.cohort_overcount",
                f"Cohort {self._who(pid)} has upper count {hi} smaller than {n_raw} named party(ies) in process {pnum}.",
                ev=ev, row_num=row_num,
            )
        gross_lo = max(lo or 0, n_raw)
        if hi is not None:
            gross_lo = min(hi, gross_lo)
        net = (
            max(0, gross_lo - n_al),
            None if hi is None else max(0, hi - n_al),
            None if pt is None else max(0, pt - n_al),
        )
        return net, raw_named - already, already

    def _find_eligible_cohorts(self, proc_id: str, *, pid: str, bidder_type: str) -> list[CohortState]:
        out: list[CohortState] = []
        for c in self.open_cohorts[proc_id].values():
            if not c.has_remaining() or pid in c.already_counted_ids or not types_compatible(bidder_type, c.bidder_type):
                continue
            u_hi = c.unnamed_capacity_hi(self.status, proc_id)
            if u_hi is None or u_hi > 0:
                out.append(c)
        return out

    def _match_from_cohorts_single(
        self, proc_id: str, pid: str, bidder_type: str, from_cohorts: list[str],
    ) -> CohortState | None:
        proc_cohorts = self.open_cohorts[proc_id]
        open_direct = [
            proc_cohorts[fc] for fc in from_cohorts
            if fc in proc_cohorts and not proc_cohorts[fc].remainder_closed and not proc_cohorts[fc].pending_activation
        ]
        for c in open_direct:
            if pid in c.named_ids:
                return c
        for c in open_direct:
            if c.has_remaining():
                return c
        if open_direct:
            return open_direct[0]

        fc_set = set(from_cohorts)
        derived = [
            dc for dc in proc_cohorts.values()
            if not dc.remainder_closed and not dc.pending_activation and bool(self.ancestors_of(proc_id, dc.cohort_id) & fc_set)
        ]
        for dc in derived:
            if pid in dc.named_ids:
                return dc
        for dc in derived:
            if dc.has_remaining() and pid not in dc.already_counted_ids and types_compatible(bidder_type, dc.bidder_type):
                u_hi = dc.unnamed_capacity_hi(self.status, proc_id)
                if u_hi is None or u_hi > 0:
                    return dc
        return None

    def _find_cohort_for_unentered(
        self, proc_id: str, pid: str, bidder_type: str, *, from_cohorts: list[str] = (),
    ) -> CohortState | None:
        if from_cohorts:
            matched = self._match_from_cohorts_single(proc_id, pid, bidder_type, list(from_cohorts))
            if matched is not None:
                return matched
        mem_fc = self._cohort_ancestors(proc_id, pid)
        if mem_fc:
            matched_mem = self._match_from_cohorts_single(proc_id, pid, bidder_type, mem_fc)
            if matched_mem is not None:
                return matched_mem
        direct = next(
            (c for c in self.open_cohorts[proc_id].values() if not c.remainder_closed and not c.pending_activation and pid in c.named_ids),
            None,
        )
        if direct is not None:
            return direct
        elig = self._find_eligible_cohorts(proc_id, pid=pid, bidder_type=bidder_type)
        return elig[0] if elig else None

    def _classify_single_entry_cohort(
        self,
        ev: dict[str, Any],
        pos: int,
        events: list[dict[str, Any]],
        *,
        proc_id: str,
        pid: str,
        bidder_type: str,
        from_cohorts: list[str],
    ) -> tuple[str, str | None]:
        """Stock-vs-step single-bidder cohort classification (consistent across nda_signed and bid)."""
        if from_cohorts:
            matched = self._match_from_cohorts_single(proc_id, pid, bidder_type, from_cohorts)
            if matched is not None:
                return "entry (cohort member)", matched.cohort_id
            all_contact_only = all((proc_id, fc) in self.contact_only_cohorts for fc in from_cohorts)
            return ("entry", None) if all_contact_only else ("entry (from_cohort_closed)", None)

        if ev.get("outside_cohorts") is not True:
            mem_fc = self._cohort_ancestors(proc_id, pid)
            if mem_fc:
                matched_mem = self._match_from_cohorts_single(proc_id, pid, bidder_type, mem_fc)
                if matched_mem is not None:
                    return "entry (cohort member)", matched_mem.cohort_id

        for cid, c in self.open_cohorts[proc_id].items():
            if not c.remainder_closed and not c.pending_activation and pid in c.named_ids:
                return "entry (cohort member)", cid

        eligible = self._find_eligible_cohorts(proc_id, pid=pid, bidder_type=bidder_type)
        if ev.get("outside_cohorts") is True or not eligible:
            return "entry", None

        earliest_pos = min(c.entry_pos for c in eligible)
        has_late_contact = any(
            events[j].get("process_id") == proc_id
            and events[j].get("party_id") == pid
            and events[j].get("event_type") in CONTACT_EVENT_TYPES
            for j in range(earliest_pos + 1, pos)
        )
        return ("entry (late contact)", None) if has_late_contact else ("entry (presumed cohort member)", eligible[0].cohort_id)

    def _activate_derived(self, proc_id: str, closed_parent_id: str) -> list[tuple[CohortState, tuple[int, int | None, int | None]]]:
        ready: list[tuple[CohortState, tuple[int, int | None, int | None]]] = []
        proc_cohorts = self.open_cohorts[proc_id]
        queue = [closed_parent_id]
        while queue:
            cid_closed = queue.pop(0)
            for c_agg in list(proc_cohorts.values()):
                if not c_agg.pending_activation or cid_closed not in c_agg.parent_cohort_ids:
                    continue
                if not all((p_id not in proc_cohorts or proc_cohorts[p_id].remainder_closed) for p_id in c_agg.parent_cohort_ids):
                    continue
                pre_emerged = {
                    x for x in c_agg.named_ids
                    if any(x in proc_cohorts[q].emerged for q in c_agg.parent_cohort_ids if q in proc_cohorts)
                }
                c_agg.pending_activation = False
                d_lo, d_hi, d_pt = c_agg.added
                k_pre = len(pre_emerged)
                c_agg.added = (max(0, d_lo - k_pre), None if d_hi is None else max(0, d_hi - k_pre), None if d_pt is None else max(0, d_pt - k_pre))
                c_agg.named_ids -= pre_emerged
                c_agg.already_counted_ids |= pre_emerged
                if not c_agg.has_remaining():
                    self._close_cohort(proc_id, c_agg.cohort_id, _enqueue=queue)
                else:
                    self.entered[(proc_id, c_agg.cohort_id)] = c_agg.added
                    ready.append((c_agg, c_agg.added))
        return ready

    def _close_cohort(
        self, proc_id: str, cid: str, *, _enqueue: list[str] | None = None, unknown_closed_hi: int | None = 0,
    ) -> list[tuple[CohortState, tuple[int, int | None, int | None]]]:
        proc_cohorts = self.open_cohorts[proc_id]
        c_state = proc_cohorts.get(cid)
        if c_state is None or c_state.remainder_closed:
            return []
        c_state.remainder_closed = True
        self.status[(proc_id, cid)] = "exited"
        self.open_units[proc_id].discard(cid)
        self.entered.pop((proc_id, cid), None)

        if self.pooled_debits[proc_id]:
            kept_debits: list[PooledDebit] = []
            for deb in self.pooled_debits[proc_id]:
                if cid not in deb.parents:
                    kept_debits.append(deb)
                    continue
                deb.parents.discard(cid)
                if not deb.parents:
                    continue
                if unknown_closed_hi is None or unknown_closed_hi > 0:
                    deb.lo = 0 if unknown_closed_hi is None else max(0, deb.lo - unknown_closed_hi)
                    deb.point = None
                rem_parents = [
                    proc_cohorts[p_id] for p_id in deb.parents
                    if p_id in proc_cohorts and not proc_cohorts[p_id].remainder_closed
                ]
                if not rem_parents:
                    continue
                rem_cap_hi = (
                    None
                    if any(p.remaining_bounds()[1] is None for p in rem_parents)
                    else sum(p.remaining_bounds()[1] or 0 for p in rem_parents)
                )
                if rem_cap_hi is not None:
                    deb.lo = min(deb.lo, rem_cap_hi)
                    deb.hi = rem_cap_hi if deb.hi is None else min(deb.hi, rem_cap_hi)
                    if deb.point is not None:
                        deb.point = min(deb.point, rem_cap_hi)
                if deb.hi is None or deb.hi > 0:
                    kept_debits.append(deb)
            self.pooled_debits[proc_id] = kept_debits

        child_cohorts = [dc for dc in proc_cohorts.values() if not dc.remainder_closed and cid in dc.parent_cohort_ids]
        for named_id in c_state.named_ids:
            if named_id in c_state.emerged or self.status.get((proc_id, named_id)) == "live":
                continue
            nb_type = str(self.party_by_id.get(named_id, {}).get("bidder_type", "unknown"))
            transferred = any(
                named_id in dc.named_ids
                or (
                    named_id not in dc.already_counted_ids
                    and types_compatible(nb_type, dc.bidder_type)
                    and (dc.unnamed_capacity_hi(self.status, proc_id) is None or (dc.unnamed_capacity_hi(self.status, proc_id) or 0) > 0)
                )
                for dc in child_cohorts
            )
            if not transferred:
                self.status[(proc_id, named_id)] = "exited"
                self._link_ancestor(proc_id, named_id, cid)

        if _enqueue is not None:
            _enqueue.append(cid)
            return []
        return self._activate_derived(proc_id, cid)

    def _emerge_from_cohort(
        self, proc_id: str, pid: str, c_obj: CohortState, pos: int, *, exiting: bool, ev: dict[str, Any], row_num: int | None,
    ) -> bool:
        over = c_obj.remaining_bounds()[1] == 0
        if over:
            pnum = self.process_num_by_id[proc_id]
            msg = (
                f"Exit of {self._who(pid)} from cohort {self._who(c_obj.cohort_id)} exceeds remaining cohort capacity in process {pnum}."
                if exiting
                else f"{self._who(pid)} emerged from cohort {self._who(c_obj.cohort_id)} which has 0 remaining capacity in process {pnum}."
            )
            self._flag("high", "block.cohort_overcount", msg, ev=ev, row_num=row_num, pid=pid)
        c_obj.emerged.add(pid)
        c_obj.emerged_pos[pid] = pos
        if exiting:
            c_obj.exited_while_open.add(pid)
        self.member_of_cohort[(proc_id, pid)] = c_obj.cohort_id
        self._link_ancestor(proc_id, pid, c_obj.cohort_id)
        for fc in ev.get("from_cohorts") or ():
            if isinstance(fc, str) and fc and fc != c_obj.cohort_id:
                self._link_ancestor(proc_id, pid, fc)
        return over

    def _track_nda(
        self, proc_id: str, pid: str, is_cohort: bool, lo: int | None, hi: int | None, pt: int | None,
        count_obj: dict[str, Any] | None, from_cohorts: list[str],
    ) -> None:
        if is_cohort:
            if (proc_id, pid) in self.scope_uncertain:
                prev_u = self.uncertain_nda_cohorts[proc_id].get(pid, 0)
                self.uncertain_nda_cohorts[proc_id][pid] = (
                    None if (pid in self.uncertain_nda_cohorts[proc_id] and prev_u is None) or hi is None else max(prev_u, hi)
                )
                return
            raw_named = set((count_obj or {}).get("named_ids") or ())
            confirmed_named = {x for x in raw_named if (proc_id, x) not in self.scope_uncertain}
            already_nda = raw_named & self.nda_singles[proc_id]
            n_an = len(already_nda)
            gross_lo = max(lo or 0, len(confirmed_named))
            if hi is not None:
                gross_lo = min(hi, gross_lo)
            n_lo = max(0, gross_lo - n_an)
            n_hi = None if hi is None else max(0, hi - n_an)
            n_pt = None if pt is None else max(0, pt - n_an)
            self.nda_cohort_members[proc_id].update(raw_named)
            self.uncertain_nda_singles[proc_id] -= raw_named
            if pid in self.nda_cohorts[proc_id]:
                p_lo, p_hi, p_pt = self.nda_cohorts[proc_id][pid]
                self.nda_cohorts[proc_id][pid] = (
                    max(p_lo, n_lo),
                    None if (p_hi is None or n_hi is None) else max(p_hi, n_hi),
                    None if (p_pt is None or n_pt is None) else max(p_pt, n_pt),
                )
            else:
                self.nda_cohorts[proc_id][pid] = (n_lo, n_hi, n_pt)
        else:
            parent_cid = self.member_of_cohort.get((proc_id, pid))
            in_nda_coh = (
                pid in self.nda_cohort_members[proc_id]
                or (parent_cid is not None and parent_cid in self.nda_cohorts[proc_id])
                or any(fc in self.nda_cohorts[proc_id] for fc in from_cohorts)
            )
            if not in_nda_coh:
                if (proc_id, pid) in self.scope_uncertain:
                    self.uncertain_nda_singles[proc_id].add(pid)
                else:
                    self.nda_singles[proc_id].add(pid)

    @staticmethod
    def _at_opening(et: str, ev_round: Any, open_round_num: int) -> bool:
        return isinstance(ev_round, int) and (
            (et in spec.EXIT_EVENT_TYPES and ev_round < open_round_num)
            or (et == "re_entered" and ev_round == open_round_num)
        )

    def apply(
        self,
        ev: dict[str, Any],
        pos: int,
        events: list[dict[str, Any]],
        *,
        row_num: int | None = None,
        record: bool = False,
        resolved_dates: tuple[dt.date | None, dt.date | None, dt.date | None] | None = None,
    ) -> None:
        """Apply one chronological event to ``ParticipationState`` (identical in Stage 1 & 2)."""
        eid, proc_id, pid, et = ev["id"], ev["process_id"], ev["party_id"], ev["event_type"]
        pnum = self.process_num_by_id[proc_id]
        rid, rval = ev.get("round_id") or "", self._round_val(ev)
        party = self.party_by_id.get(pid)
        role = party.get("role") if party else None
        is_cohort = role == "cohort"
        btype_raw = str(party.get("bidder_type", "")) if party and role in spec.BIDDER_ROLES else ""
        btype_excel = spec.BIDDER_TYPE_TO_EXCEL.get(btype_raw, "")
        dates = resolved_dates if resolved_dates is not None else spec.resolve_event_dates(ev, prev_sort=self._prev_sort)
        sort_d = dates[0]
        if sort_d is not None:
            self._prev_sort = sort_d

        # Partial-only / other_scope_bid never mutate whole-company live counts.
        if et == "other_scope_bid" or (party and party.get("scope_only_partial") is True):
            if record:
                if is_cohort and "count" in ev:
                    c_lo, c_hi, c_pt, c_kind = count_bounds(ev.get("count"))
                    self.event_count_meta[eid] = (exact_count_cell(ev.get("count"), lo=c_lo, hi=c_hi), c_lo, c_hi, c_pt, c_kind)
                elif role == "bidder":
                    self.event_count_meta[eid] = (1, 1, 1, 1, "exact")
                self.live_at[eid], self.status_at[eid] = self.live(proc_id), self.status.get((proc_id, pid))
                self.ancestors_at[eid] = frozenset(self.ancestors.get((proc_id, pid), ()))
            return

        # Process markers close the target process cleanly.
        if et in spec.PROCESS_MARKER_EVENT_TYPES:
            target_proc = proc_id if et == "process_terminated" else self.process_id_by_num.get(pnum - 1)
            if target_proc is not None and target_proc not in self.closed_procs:
                self.closed_procs.add(target_proc)
                before = self.live(target_proc)
                self.uncertain_cohort_hi[target_proc].clear()
                self.pooled_debits[target_proc].clear()
                for c_obj in list(self.open_cohorts[target_proc].values()):
                    if not c_obj.remainder_closed:
                        for named_id in c_obj.named_ids:
                            if named_id not in c_obj.emerged and self.status.get((target_proc, named_id)) is None:
                                self.status[(target_proc, named_id)] = "exited"
                                self._link_ancestor(target_proc, named_id, c_obj.cohort_id)
                for k in list(self.open_units[target_proc]):
                    self.status[(target_proc, k)] = "exited"
                self.open_units[target_proc].clear()
                self.live_single[target_proc].clear()
                self.open_cohorts[target_proc].clear()
                if record:
                    t_pnum = self.process_num_by_id[target_proc]
                    if before == (0, 0, 0):
                        ex_c, c_kind = None, "blank"
                    elif before[1] is not None and before[0] == before[1]:
                        ex_c, c_kind = before[0], "exact"
                    else:
                        ex_c, c_kind = None, ("range" if before[1] is not None else "at_least")
                    self.event_count_meta[eid] = (ex_c, before[0], before[1], before[2], c_kind)
                    restart_txt = f" (via process_restarted of process {pnum})" if target_proc != proc_id else ""
                    self._record_row(
                        ev, row_num, dates, proc_id=target_proc,
                        rid=rid if target_proc == proc_id else "", rval=rval if target_proc == proc_id else "",
                        btype_excel=btype_excel, change="process closure", count_kind=c_kind, counts=before,
                        delta=(-before[0], None if before[1] is None else -before[1], None if before[2] is None else -before[2]),
                        live_now=(0, 0, 0), note=f"closes process {t_pnum}{restart_txt}; live before: {before}",
                    )
            if record:
                self.live_at[eid], self.status_at[eid] = self.live(proc_id), self.status.get((proc_id, pid))
            return

        if et == "round_opened":
            if record:
                self.openings[(proc_id, rid)] = self.recount(proc_id)
                if rid in self.round_by_id:
                    self.opened_on[proc_id] = ((proc_id, rid), int(self.round_by_id[rid]["round_num"]), sort_d)
                live_now = self.live(proc_id)
                self.live_at[eid], self.status_at[eid] = live_now, None
                self._record_row(ev, row_num, dates, btype_excel=btype_excel, change="round opening", live_now=live_now)
            return

        if role not in spec.BIDDER_ROLES:
            if record:
                self.live_at[eid], self.status_at[eid] = self.live(proc_id), None
            return

        if et in (spec.WHOLE_BID_EVENT_TYPES | {"nda_signed"}):
            self.proc_has_prior_nda_or_bid.add(proc_id)

        from_cohorts = [fc for fc in (ev.get("from_cohorts") or ()) if isinstance(fc, str) and fc]
        for parent_cid in from_cohorts:
            self._link_ancestor(proc_id, pid, parent_cid)

        count_obj = ev.get("count") if is_cohort else None
        lo, hi, pt, c_kind = count_bounds(count_obj)
        prior = self.status.get((proc_id, pid))
        change = ""
        delta: tuple[int | None, int | None, int | None] | None = None
        cohort_closed = False
        pending_activations: list[tuple[CohortState, tuple[int, int | None, int | None]]] = []
        extra_exit: dict[str, Any] = {}
        state_before = self.recount(proc_id)
        live_before = live_of(state_before)

        # ---- Entries & Re-entries ----
        if et in ENTRY_EVENT_TYPES or et == "re_entered":
            if et == "re_entered":
                if prior != "exited":
                    self._flag("high", "block.reentry_without_exit", f"re_entered for {self._who(pid)} without a prior recorded exit in process {pnum}.", ev=ev, row_num=row_num)
                if is_cohort:
                    # On re_entered cohorts subtract ONLY status == "live" (not previously exited members!)
                    net, pend_named, already_live = self._split_named_overlap(
                        proc_id, pid, lo, hi, pt, count_obj, live_only=True, ev=ev, row_num=row_num,
                    )
                    change, delta = "re-entry", net
                    self._open_cohort(proc_id, pid, btype_raw, pos, net, pend_named, already_live)
                else:
                    if from_cohorts:
                        re_coh = self._match_from_cohorts_single(proc_id, pid, btype_raw or "unknown", from_cohorts)
                    else:
                        re_coh = None
                        if ev.get("outside_cohorts") is not True:
                            mem_fc = self._cohort_ancestors(proc_id, pid)
                            if mem_fc:
                                cand_coh = self._match_from_cohorts_single(proc_id, pid, btype_raw or "unknown", mem_fc)
                                if cand_coh is not None and pid not in cand_coh.emerged:
                                    re_coh = cand_coh
                        if re_coh is None:
                            re_coh = next(
                                (c for c in self.open_cohorts[proc_id].values() if not c.remainder_closed and not c.pending_activation and pid in c.named_ids),
                                None,
                            )
                    if re_coh is not None:
                        self._emerge_from_cohort(proc_id, pid, re_coh, pos, exiting=False, ev=ev, row_num=row_num)
                        change, delta = "re-entry (cohort member)", (0, 0, 0)
                        if not re_coh.has_remaining():
                            pending_activations = self._close_cohort(proc_id, re_coh.cohort_id)
                            if re_coh.added[1] is None or len(re_coh.emerged) + re_coh.partial_exits_lo <= re_coh.added[1]:
                                cohort_closed, delta = True, None
                    else:
                        change, delta = "re-entry", (lo, hi, pt)
                        self.entered[(proc_id, pid)] = (lo or 0, hi, pt)
                    self.status[(proc_id, pid)] = "live"
                    self.open_units[proc_id].add(pid)
                    self.live_single[proc_id].add(pid)
            elif prior in ("live", "won"):
                pass
            elif prior == "exited":
                re_coh = (
                    next((c for c in self.open_cohorts[proc_id].values() if not c.remainder_closed and not c.pending_activation and pid in c.named_ids), None)
                    if not is_cohort else None
                )
                if re_coh is not None:
                    self._emerge_from_cohort(proc_id, pid, re_coh, pos, exiting=False, ev=ev, row_num=row_num)
                    change, delta = "entry (cohort member)", (0, 0, 0)
                    if not re_coh.has_remaining():
                        pending_activations = self._close_cohort(proc_id, re_coh.cohort_id)
                        if re_coh.added[1] is None or len(re_coh.emerged) + re_coh.partial_exits_lo <= re_coh.added[1]:
                            cohort_closed, delta = True, None
                    self.status[(proc_id, pid)] = "live"
                    self.open_units[proc_id].add(pid)
                    self.live_single[proc_id].add(pid)
                elif et in spec.WHOLE_BID_EVENT_TYPES and ev.get("uninvited") is True:
                    self._flag("medium", "participation.bid_after_exit", f"Uninvited whole-company {et} from exited {self._who(pid)} in process {pnum} (kept non-live).", ev=ev, row_num=row_num)
                elif et in spec.WHOLE_BID_EVENT_TYPES:
                    self._flag("high", "block.bid_after_exit", f"Whole-company {et} from exited {self._who(pid)} with no re_entered in process {pnum}.", ev=ev, row_num=row_num)
                else:
                    self._flag("medium", "participation.activity_after_exit", f"{et} from already-exited {self._who(pid)} with no re_entered in process {pnum}.", ev=ev, row_num=row_num)
            elif (proc_id, pid) in self.scope_uncertain:
                change, delta = "entry (scope uncertain)", (0, hi, 0)
                self.status[(proc_id, pid)] = "live"
                self.open_units[proc_id].add(pid)
                if is_cohort:
                    self.uncertain_cohort_hi[proc_id][pid] = hi
                else:
                    self.live_single[proc_id].add(pid)
            elif is_cohort:
                net, pend_named, already_c = self._split_named_overlap(
                    proc_id, pid, lo, hi, pt, count_obj, live_only=False, ev=ev, row_num=row_num,
                )
                if from_cohorts:
                    open_parents = [
                        self.open_cohorts[proc_id][p_id] for p_id in from_cohorts
                        if p_id in self.open_cohorts[proc_id] and not self.open_cohorts[proc_id][p_id].remainder_closed
                    ]
                    if open_parents:
                        cap_hi = None if any(p.remaining_bounds()[1] is None for p in open_parents) else sum(p.remaining_bounds()[1] or 0 for p in open_parents)
                        if cap_hi is not None and net[0] > cap_hi:
                            self._flag("high", "block.cohort_overcount", f"Aggregate cohort {self._who(pid)} draws {net[0]} net unit(s) from parent cohorts {from_cohorts}, exceeding remaining capacity {cap_hi}.", ev=ev, row_num=row_num)
                        change, delta = "entry (from cohorts)", (0, 0, 0)
                        self._open_cohort(proc_id, pid, btype_raw, pos, net, pend_named, already_c, parent_cohort_ids=frozenset(p.cohort_id for p in open_parents), pending=True)
                    else:
                        if not all((proc_id, p_id) in self.contact_only_cohorts for p_id in from_cohorts) and net[0] > 0:
                            self._flag("high", "block.cohort_overcount", f"Aggregate cohort {self._who(pid)} references closed parent cohort(s) {from_cohorts} while drawing {net[0]} unit(s) in process {pnum}.", ev=ev, row_num=row_num)
                        change, delta = "entry", net
                        self._open_cohort(proc_id, pid, btype_raw, pos, net, pend_named, already_c)
                else:
                    if et in spec.WHOLE_BID_EVENT_TYPES and self.has_open_cohort(proc_id):
                        self._flag("high", "cohort.unlinked_bid_cohort", f"Cohort {self._who(pid)} entered on {et} while another cohort is already open in process {pnum} without from_cohorts; verify no double-counting.", ev=ev, row_num=row_num)
                    change, delta = "entry", net
                    self._open_cohort(proc_id, pid, btype_raw, pos, net, pend_named, already_c)
                if c_kind == "range":
                    self._flag("medium", "count.range_cohort", f"Cohort {self._who(pid)} entered with honest range [{lo}, {hi}].", ev=ev, row_num=row_num)
            else:
                cls_label, matched_cid = self._classify_single_entry_cohort(
                    ev, pos, events, proc_id=proc_id, pid=pid, bidder_type=btype_raw or "unknown", from_cohorts=from_cohorts,
                )
                if cls_label in ("entry (cohort member)", "entry (presumed cohort member)") and matched_cid is not None:
                    c_obj = self.open_cohorts[proc_id][matched_cid]
                    self._emerge_from_cohort(proc_id, pid, c_obj, pos, exiting=False, ev=ev, row_num=row_num)
                    change, delta = cls_label, (0, 0, 0)
                    if cls_label == "entry (presumed cohort member)":
                        self._flag("medium", "cohort.presumed_member", f"{self._who(pid)} first entered on {et} after open cohort {self._who(matched_cid)} without from_cohorts/outside_cohorts; counted inside cohort (delta=0).", ev=ev, row_num=row_num)
                    if not c_obj.has_remaining():
                        pending_activations = self._close_cohort(proc_id, matched_cid)
                        if c_obj.added[1] is None or len(c_obj.emerged) + c_obj.partial_exits_lo <= c_obj.added[1]:
                            cohort_closed, delta = True, None
                elif cls_label == "entry (late contact)":
                    change, delta = "entry (late contact)", (1, 1, 1)
                    self.entered[(proc_id, pid)] = (1, 1, 1)
                    self._flag("medium", "cohort.late_contact_entrant", f"{self._who(pid)} had its own post-cohort contact event and no cohort link; counted as a new entrant (+1).", ev=ev, row_num=row_num)
                else:
                    if cls_label == "entry (from_cohort_closed)":
                        self._flag("medium", "cohort.from_cohort_not_open", f"{self._who(pid)} references from_cohorts={from_cohorts!r}, which has no open cohort in this process; counted as a new entrant (+1).", ev=ev, row_num=row_num)
                    change, delta = "entry", (1, 1, 1)
                    self.entered[(proc_id, pid)] = (1, 1, 1)
                self.status[(proc_id, pid)] = "live"
                self.open_units[proc_id].add(pid)
                self.live_single[proc_id].add(pid)

            if et == "nda_signed":
                self._track_nda(proc_id, pid, is_cohort, lo, hi, pt, count_obj, from_cohorts)

        # ---- Exits & Whole-Company Signing ----
        elif et in spec.EXIT_EVENT_TYPES or (et == "merger_agreement_signed" and ev.get("partial_signing") is not True):
            signing = et == "merger_agreement_signed"
            pool_cohort = (
                self._find_cohort_for_unentered(proc_id, pid, btype_raw or "unknown", from_cohorts=from_cohorts)
                if (prior is None and not is_cohort) else None
            )
            if signing and prior is None:
                code_s = "block.signing_no_entry" if proc_id in self.proc_has_prior_nda_or_bid else "participation.signing_no_entry"
                self._flag("high", code_s, f"Signing acquirer {self._who(pid)} has no recorded entry in process {pnum}.", ev=ev, row_num=row_num)

            if prior in ("exited", "won"):
                self._flag("high", "block.duplicate_exit", f"Second exit/signing for {self._who(pid)} (already {prior}) with no re_entered in process {pnum}; not subtracted again.", ev=ev, row_num=row_num)
            elif is_cohort and (pid in self.open_cohorts[proc_id] or (prior is None and from_cohorts)):
                direct_cohort: CohortState | None = self.open_cohorts[proc_id].get(pid)
                open_parents: list[CohortState] = []
                if direct_cohort is None:
                    open_parents = [
                        self.open_cohorts[proc_id][p_id] for p_id in from_cohorts
                        if p_id in self.open_cohorts[proc_id] and not self.open_cohorts[proc_id][p_id].remainder_closed
                    ]
                    if len(open_parents) == 1:
                        direct_cohort = open_parents[0]

                if direct_cohort is not None:
                    c_state = direct_cohort
                    target_cid = c_state.cohort_id
                    if c_kind == "cohort_remainder":
                        lo, hi, pt = c_state.remaining_bounds()
                        change, cohort_closed = "exit (cohort remainder)", True
                        pending_activations = self._close_cohort(proc_id, target_cid, unknown_closed_hi=hi)
                    else:
                        n_named_ex = len(set((count_obj or {}).get("named_ids") or ()))
                        if n_named_ex > 0:
                            if hi is not None and hi < n_named_ex:
                                self._flag(
                                    "high", "block.cohort_overcount",
                                    f"Cohort {self._who(pid)} exit has upper count {hi} smaller than {n_named_ex} named_ids party(ies) in process {pnum}.",
                                    ev=ev, row_num=row_num,
                                )
                            lo, hi, pt = _subtract_named_count(lo, hi, pt, c_kind, n_named_ex)
                        surv_bounds = ev.get("_survivor_bounds")
                        if surv_bounds is not None:
                            s_lo, s_hi, s_pt = surv_bounds
                            change, cohort_closed = "exit", True
                            k_em = len(c_state.emerged)
                            c_state.added = (
                                k_em + s_lo,
                                None if s_hi is None else k_em + s_hi,
                                None if s_pt is None else k_em + s_pt,
                            )
                            c_state.partial_exits_lo = c_state.partial_exits_hi = c_state.partial_exits_point = 0
                            c_state.partial_hi_open = c_state.partial_point_open = False
                            if not c_state.has_remaining():
                                pending_activations = self._close_cohort(proc_id, target_cid)
                        elif len(c_state.emerged) == 0 and (lo, hi, pt) == c_state.added and (lo != hi or pt is None):
                            change, cohort_closed = "exit (takes back its entry)", True
                            pending_activations = self._close_cohort(proc_id, target_cid)
                        else:
                            change = "exit"
                            delta = (None if hi is None else -hi, -(lo or 0), None if pt is None else -pt)
                            if live_before[1] is not None and (lo or 0) > live_before[1]:
                                self._flag("high", "block.participation_underflow", f"{change} for {self._who(pid)} underflows live count below zero in process {pnum} (before: {live_before}); clamped to 0.", ev=ev, row_num=row_num)
                            c_state.partial_exits_lo += lo or 0
                            if hi is None:
                                c_state.partial_hi_open = True
                            else:
                                c_state.partial_exits_hi += hi
                            if pt is None:
                                c_state.partial_point_open = True
                            else:
                                c_state.partial_exits_point += pt
                            over_exited = c_state.added[1] is not None and len(c_state.emerged) + c_state.partial_exits_lo > c_state.added[1]
                            if over_exited:
                                self._flag("high", "block.cohort_overcount", f"Cohort {self._who(pid)} exits/emergences ({len(c_state.emerged) + c_state.partial_exits_lo}) exceed entered upper bound {c_state.added[1]} in process {pnum}.", ev=ev, row_num=row_num)
                            if not c_state.has_remaining():
                                pending_activations = self._close_cohort(proc_id, target_cid)
                                if not over_exited:
                                    cohort_closed = True
                    if pid != target_cid:
                        self.status[(proc_id, pid)] = "exited"
                elif not open_parents:
                    self._flag("high", "block.exit_no_entry", f"Exit of {self._who(pid)} with no recorded entry and no open parent cohort in {from_cohorts} in process {pnum}; not subtracted.", ev=ev, row_num=row_num)
                    change = "exit (no recorded entry)"
                    self.status[(proc_id, pid)] = "exited"
                elif c_kind == "cohort_remainder":
                    change, cohort_closed = "exit (cohort remainder)", True
                    tot_lo = tot_hi = tot_pt = 0
                    hi_open_r = pt_open_r = False
                    for p_c in open_parents:
                        pr_lo, pr_hi, pr_pt = p_c.remaining_bounds()
                        tot_lo += pr_lo
                        if pr_hi is None:
                            hi_open_r = True
                        else:
                            tot_hi += pr_hi
                        if pr_pt is None:
                            pt_open_r = True
                        else:
                            tot_pt += pr_pt
                        pending_activations.extend(self._close_cohort(proc_id, p_c.cohort_id, unknown_closed_hi=pr_hi))
                    lo, hi, pt = tot_lo, (None if hi_open_r else tot_hi), (None if pt_open_r else tot_pt)
                    self.status[(proc_id, pid)] = "exited"
                else:
                    n_named_ex = len(set((count_obj or {}).get("named_ids") or ()))
                    if n_named_ex > 0:
                        if hi is not None and hi < n_named_ex:
                            self._flag(
                                "high", "block.cohort_overcount",
                                f"Cohort {self._who(pid)} exit has upper count {hi} smaller than {n_named_ex} named_ids party(ies) in process {pnum}.",
                                ev=ev, row_num=row_num,
                            )
                        lo, hi, pt = _subtract_named_count(lo, hi, pt, c_kind, n_named_ex)
                    sum_cap_hi = (
                        None
                        if any(p_c.remaining_bounds()[1] is None for p_c in open_parents)
                        else sum(p_c.remaining_bounds()[1] or 0 for p_c in open_parents)
                    )
                    change, cohort_closed = "exit (from cohorts)", True
                    if sum_cap_hi is not None and (lo or 0) > sum_cap_hi:
                        self._flag(
                            "high", "block.cohort_overcount",
                            f"Cohort {self._who(pid)} exit ({lo}) exceeds combined remaining capacity ({sum_cap_hi}) of parent cohorts {[p.cohort_id for p in open_parents]} in process {pnum}.",
                            ev=ev, row_num=row_num,
                        )
                    if sum_cap_hi is not None and (lo or 0) >= sum_cap_hi:
                        for p_c in open_parents:
                            pending_activations.extend(self._close_cohort(proc_id, p_c.cohort_id, unknown_closed_hi=0))
                    elif hi is None or hi > 0:
                        self.pooled_debits[proc_id].append(
                            PooledDebit(parents={p_c.cohort_id for p_c in open_parents}, lo=lo or 0, hi=hi, point=pt)
                        )
                    self.status[(proc_id, pid)] = "exited"
            elif prior is None and pool_cohort is None:
                if not signing:
                    self._flag("high", "block.exit_no_entry", f"Exit of {self._who(pid)} with no recorded entry and no open cohort it could belong to in process {pnum}; not subtracted.", ev=ev, row_num=row_num)
                change = "win (no recorded entry)" if signing else "exit (no recorded entry)"
                self.status[(proc_id, pid)] = "won" if signing else "exited"
            else:
                if pool_cohort is not None and not signing and pid not in pool_cohort.named_ids:
                    self._flag("medium", "participation.exit_from_cohort_pool", f"Exit of {self._who(pid)} with no individual entry (treated as exiting from open cohort pool).", ev=ev, row_num=row_num)
                change = "win" if signing else "exit"
                delta = (None if hi is None else -hi, -(lo or 0), None if pt is None else -pt)
                self.status[(proc_id, pid)] = "won" if signing else "exited"
                self.open_units[proc_id].discard(pid)
                self.live_single[proc_id].discard(pid)
                self.entered.pop((proc_id, pid), None)
                if pool_cohort is not None:
                    over_exited_s = self._emerge_from_cohort(proc_id, pid, pool_cohort, pos, exiting=True, ev=ev, row_num=row_num)
                    if not pool_cohort.has_remaining():
                        pending_activations = self._close_cohort(proc_id, pool_cohort.cohort_id)
                        if not over_exited_s:
                            cohort_closed = True
                else:
                    cid = self.member_of_cohort.get((proc_id, pid))
                    if cid and cid in self.open_cohorts[proc_id] and not self.open_cohorts[proc_id][cid].remainder_closed:
                        self.open_cohorts[proc_id][cid].exited_while_open.add(pid)

            if et in spec.EXIT_EVENT_TYPES and record:
                actor = spec.EXIT_ACTOR_BY_EVENT_TYPE[et]
                is_inf = ev.get("inferred") is True
                exit_reason_code = str(ev.get("exit_reason") or "not_stated")
                extra_exit = {
                    "exit_inferred": "inferred exit" if is_inf else "",
                    "exit_actor": actor,
                    "exit_source": str(ev.get("_exit_source") or ("ai_inferred" if is_inf else "ai_reported")),
                    "inferred_basis": str(ev.get("inferred_basis") or ""),
                    "exit_reason_code": exit_reason_code,
                    "exit_reason": spec.EXIT_REASON_TO_EXCEL.get(exit_reason_code, "Not stated"),
                    "exit__inferred_as_dropout": "dropout" if actor == "bidder" else "target_exclusion",
                    "exit__inferred_as_censoring": ("censored" if is_inf else "dropout") if actor == "bidder" else "target_exclusion",
                }
                self.event_exit_meta[eid] = extra_exit

        # ---- Bidding group changed ----
        elif et == "bidding_group_changed":
            gc = ev.get("group_change") or {}
            from_ids = list(gc.get("from_party_ids") or ())
            to_ids = list(gc.get("to_party_ids") or ())
            live_sources: list[str] = []
            prior_statuses: dict[str, str | None] = {}
            for fid in from_ids:
                pf = self.status.get((proc_id, fid))
                prior_statuses[fid] = pf
                if pf == "live":
                    live_sources.append(fid)
                elif pf is None:
                    f_party = self.party_by_id.get(fid)
                    if f_party and f_party.get("role") == "bidder":
                        matched_c = self._find_cohort_for_unentered(proc_id, fid, str(f_party.get("bidder_type", "unknown")), from_cohorts=from_cohorts)
                        if matched_c is not None:
                            self._emerge_from_cohort(proc_id, fid, matched_c, pos, exiting=(fid not in to_ids), ev=ev, row_num=row_num)
                            live_sources.append(fid)
                            if not matched_c.has_remaining():
                                pending_activations.extend(self._close_cohort(proc_id, matched_c.cohort_id))
                                cohort_closed = True

            for fid in from_ids:
                if fid in to_ids:
                    continue
                if fid in self.open_cohorts[proc_id] and not self.open_cohorts[proc_id][fid].remainder_closed:
                    gc_rem_hi = self.open_cohorts[proc_id][fid].remaining_bounds()[1]
                    pending_activations.extend(self._close_cohort(proc_id, fid, unknown_closed_hi=gc_rem_hi))
                    cohort_closed = True
                else:
                    self.status[(proc_id, fid)] = "exited"
                    self.open_units[proc_id].discard(fid)
                    self.live_single[proc_id].discard(fid)
                    self.entered.pop((proc_id, fid), None)
                    cid_f = self.member_of_cohort.get((proc_id, fid))
                    if cid_f and cid_f in self.open_cohorts[proc_id] and not self.open_cohorts[proc_id][cid_f].remainder_closed:
                        self.open_cohorts[proc_id][cid_f].exited_while_open.add(fid)

            for tid in to_ids:
                for fid in from_ids:
                    self._link_ancestor(proc_id, tid, fid)

            if live_sources:
                for tid in to_ids:
                    if tid in prior_statuses and prior_statuses[tid] in ("exited", "won"):
                        continue
                    t_party = self.party_by_id.get(tid)
                    t_role = t_party.get("role") if t_party else None
                    if t_role == "cohort":
                        if tid not in self.open_cohorts[proc_id] or self.open_cohorts[proc_id][tid].remainder_closed:
                            t_cnt = ev.get("count") or {}
                            t_lo, t_hi, t_pt, _ = count_bounds(t_cnt)
                            t_net, t_pend, t_al = self._split_named_overlap(
                                proc_id, tid, t_lo, t_hi, t_pt, t_cnt, live_only=True, ev=ev, row_num=row_num,
                            )
                            self._open_cohort(proc_id, tid, str(t_party.get("bidder_type", "unknown")), pos, t_net, t_pend, t_al)
                    else:
                        self.status[(proc_id, tid)] = "live"
                        self.open_units[proc_id].add(tid)
                        if t_role == "bidder":
                            self.live_single[proc_id].add(tid)
                            self.entered[(proc_id, tid)] = (1, 1, 1)
            elif any(prior_statuses.get(f) in ("exited", "won") for f in from_ids):
                self._flag("high", "block.reentry_without_exit", f"bidding_group_changed for {self._who(pid)} has no live from_party_ids (all already exited/won) in process {pnum}; not re-entered.", ev=ev, row_num=row_num)

            change = "group change"
            live_after_gc = self.live(proc_id)
            delta = (
                live_after_gc[0] - live_before[0],
                None if (live_before[1] is None or live_after_gc[1] is None) else live_after_gc[1] - live_before[1],
                None if (live_before[2] is None or live_after_gc[2] is None) else live_after_gc[2] - live_before[2],
            )
            if not is_cohort:
                lo, hi, pt, c_kind = len(to_ids), len(to_ids), len(to_ids), "exact"

        if not record:
            return

        applied_delta: tuple[int | None, int | None, int | None] | None = None
        if cohort_closed or delta is not None or pending_activations:
            state_after = self.recount(proc_id)
            opening_info = self.opened_on.get(proc_id)
            if opening_info is not None and sort_d is not None and sort_d == opening_info[2] and self._at_opening(et, rval, opening_info[1]):
                shift_live_state(self.openings[opening_info[0]], state_before, state_after)
                if et == "re_entered" and row_num is not None:
                    self.opening_reentries.add((proc_id, opening_info[0][1], row_num))
            if cohort_closed or pending_activations:
                la = live_of(state_after)
                applied_delta = (la[0] - live_before[0], None if (live_before[1] is None or la[1] is None) else la[1] - live_before[1], None if (live_before[2] is None or la[2] is None) else la[2] - live_before[2])
            else:
                applied_delta = delta

        if et in _PARTICIPATION_COUNT_EVENTS or (et == "merger_agreement_signed" and ev.get("partial_signing") is not True):
            ex_c = (lo if (lo is not None and hi is not None and lo == hi) else None) if et == "bidding_group_changed" else (1 if et == "merger_agreement_signed" else exact_count_cell(count_obj, lo=lo, hi=hi))
            self.event_count_meta[eid] = (ex_c, lo, hi, pt, c_kind)
        elif is_cohort and count_obj is not None:
            self.event_count_meta[eid] = (exact_count_cell(count_obj, lo=lo, hi=hi), lo, hi, pt, c_kind)

        live_now = self.live(proc_id)
        self.live_at[eid], self.status_at[eid] = live_now, self.status.get((proc_id, pid))
        self.ancestors_at[eid] = frozenset(self.ancestors.get((proc_id, pid), ()))
        if change:
            self.changed_eids.add(eid)
            self._record_row(ev, row_num, dates, btype_excel=btype_excel, change=change, count_kind=c_kind, counts=(lo, hi, pt), delta=applied_delta, live_now=live_now, exit_meta=extra_exit)


# ---------------------------------------------------------------------------
# Stage 1 helpers: spell-bounded read-only lookahead & bid consideration
# ---------------------------------------------------------------------------
def _bid_names(ev: dict[str, Any], pid: str) -> bool:
    return ev["party_id"] == pid or pid in ((ev.get("count") or {}).get("named_ids") or ())


def _prev_round_for_opening(proc_id: str, round_num: int, rounds_by_proc_num: dict[tuple[str, int], str]) -> tuple[str | None, str | None]:
    if round_num <= 1:
        return None, "pre"
    prev_rid = rounds_by_proc_num.get((proc_id, round_num - 1))
    return (prev_rid, None) if prev_rid is not None else (None, "pre")


def _is_bid_considered_by_target(
    events: list[dict[str, Any]],
    ev_sort_dates: list[dt.date | None],
    bid_idx: int,
    *,
    proc_id: str,
    pid: str,
    window_end: int,
    spell_end: int,
    next_open_ev: dict[str, Any] | None = None,
    ext_late_deadlines: list[tuple[int, str | None, dt.date | None]] = (),
    party_by_id: dict[str, dict[str, Any]] | None = None,
    ancestors_of_pid: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """Return True iff the bid at ``bid_idx`` was considered by the target."""
    bid_ev = events[bid_idx]
    is_uninv = bid_ev.get("uninvited") is True
    bid_sort, bid_rid = ev_sort_dates[bid_idx], bid_ev.get("round_id")
    affirmative = explicit_drop = rival_locked = False
    scan_end = min(len(events), max(window_end, spell_end + 1))

    for j in range(bid_idx + 1, scan_end):
        other = events[j]
        if other.get("process_id") != proc_id:
            continue
        et, opid = other.get("event_type"), other.get("party_id")
        if (
            et == "exclusivity_changed"
            and other.get("exclusivity_action") == "granted"
            and opid not in (spec.TARGET_PARTY_ID, pid)
            and not ((party_by_id or {}).get(opid, {}).get("role") == "cohort" and opid in ancestors_of_pid)
        ):
            rival_locked = True
            continue
        if not rival_locked:
            if opid == pid and et == "other_material_event" and other.get("material_kind") == "admission_refused":
                return False
            if (j <= window_end and opid == pid and et == "merger_agreement_signed") or (
                j < window_end
                and (
                    (et == "differential_info" and pid in (other.get("recipient_party_ids") or ()))
                    or (
                        opid == pid
                        and (
                            et in {"stage_admission", "contact", "target_interest", "deadline_revised", "deadline_set"}
                            or (et in spec.WHOLE_BID_EVENT_TYPES and other.get("uninvited") is not True)
                            or (et == "exclusivity_changed" and other.get("exclusivity_action") in {"granted", "extended"})
                            or (et == "other_material_event" and other.get("material_kind") in {"price_feedback", "target_requirement", "preferred_bidder"})
                        )
                    )
                )
            ):
                affirmative = True
                break
        if (
            opid == pid
            and et == "dropped_by_target"
            and (other.get("inferred") is not True or other.get("_superseded_explicit_drop") is True)
            and (not is_uninv or j < window_end)
        ):
            explicit_drop = True
            break
        if opid == pid and (et in spec.EXIT_EVENT_TYPES or et == "re_entered"):
            if et in spec.EXIT_EVENT_TYPES and isinstance(other.get("count"), dict) and other["count"].get("kind") != "cohort_remainder" and j < spell_end:
                continue
            break

    next_inv = set((next_open_ev or {}).get("invited_ids") or ())
    next_excl = set((next_open_ev or {}).get("excluded_ids") or ())
    if affirmative or explicit_drop or (not rival_locked and pid in next_inv and pid not in next_excl):
        return True
    if not is_uninv:
        for dl_idx, dl_rid, llbd in ext_late_deadlines:
            if dl_idx >= bid_idx:
                break
            if (llbd is not None and bid_sort is not None and llbd >= bid_sort) or (llbd is None and dl_rid is not None and dl_rid == bid_rid):
                return True
    return False


def _bid_considered_for(
    events: list[dict[str, Any]],
    ev_sort_dates: list[dt.date | None],
    bid_idx: int,
    pid: str,
    *,
    ancestors_fn: Callable[[str], set[str] | frozenset[str]] | None = None,
    **kwargs: Any,
) -> bool:
    bidder = events[bid_idx]["party_id"]
    ids = [bidder] if (bidder == pid or not _bid_names(events[bid_idx], pid)) else [bidder, pid]
    return any(
        _is_bid_considered_by_target(
            events, ev_sort_dates, bid_idx, pid=x,
            ancestors_of_pid=ancestors_fn(x) if ancestors_fn is not None else frozenset(),
            **kwargs,
        )
        for x in ids
    )


def _partial_cohort_non_submitters(rem: tuple[int, int | None, int | None], sub: tuple[int, int | None, int | None]) -> dict[str, Any] | None:
    rem_lo, rem_hi, _ = rem
    sub_lo, sub_hi, _ = sub
    if sub_hi is None or (rem_hi is not None and rem_hi <= sub_hi):
        return None
    ex_lo = max(0, rem_lo - sub_hi)
    ex_hi = None if rem_hi is None else max(0, rem_hi - sub_lo)
    if ex_hi is not None:
        if ex_hi == 0:
            return None
        return {"kind": "exact", "n": ex_lo} if ex_lo == ex_hi else {"kind": "range", "lo": ex_lo, "hi": ex_hi}
    return {"kind": "at_least", "n": ex_lo}


def _subtract_same_date_exits(
    rem: tuple[int, int | None, int | None],
    events: list[dict[str, Any]],
    ev_sort_dates: list[dt.date | None],
    indices: list[int],
    *,
    after_idx: int,
    end_idx: int,
    pid: str,
    target_date: dt.date | None,
) -> tuple[int, int | None, int | None]:
    if target_date is None:
        return rem
    r_lo, r_hi, r_pt = rem
    for j in indices:
        if j <= after_idx:
            continue
        if j >= end_idx:
            break
        ev_j = events[j]
        if ev_j["party_id"] != pid or ev_j["event_type"] not in {"did_not_submit", "withdrew"} or ev_sort_dates[j] != target_date:
            continue
        e_lo, e_hi, e_pt, e_kind, _ = _exit_count_bounds(ev_j.get("count"))
        if e_kind == "cohort_remainder":
            return 0, 0, 0
        r_lo = max(0, r_lo - (e_hi if e_hi is not None else r_lo))
        r_hi = None if r_hi is None else max(0, r_hi - (e_lo or 0))
        r_pt = None if (r_pt is None or e_pt is None) else max(0, r_pt - e_pt)
    return r_lo, r_hi, r_pt


# ---------------------------------------------------------------------------
# Stage 1: Single Chronological Walk Driving ParticipationState Inline
# ---------------------------------------------------------------------------
def synthesize_exits(
    events: list[dict[str, Any]],
    *,
    deal_slug: str,
    process_num_by_id: dict[str, int],
    process_id_by_num: dict[int, str],
    round_by_id: dict[str, dict[str, Any]],
    rounds_by_proc_num: dict[tuple[str, int], str],
    party_by_id: dict[str, dict[str, Any]],
    party_names: dict[str, str],
    scope_uncertain: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> tuple[list[dict[str, Any]], list[tuple[int, str, dict[str, Any]]], dict[str, str]]:
    """Stage 1: single chronological walk driving ``ParticipationState`` inline."""
    ev_dates_all = spec.resolve_events_dates(events)
    ev_sort_dates = [d[0] for d in ev_dates_all]
    events_by_proc: dict[str, list[int]] = defaultdict(list)
    proc_term_idx: dict[str, int] = {}
    ext_late_deadlines: dict[str, list[tuple[int, str | None, dt.date | None]]] = defaultdict(list)
    spell_start_idx: dict[tuple[str, str], int] = {}

    for idx, ev in enumerate(events):
        p_id, et = ev["process_id"], ev["event_type"]
        events_by_proc[p_id].append(idx)
        if et == "process_terminated":
            proc_term_idx.setdefault(p_id, idx)
        elif et == "process_restarted":
            prev_p = process_id_by_num.get(process_num_by_id[p_id] - 1)
            if prev_p is not None:
                proc_term_idx.setdefault(prev_p, idx)
        elif et == "deadline" and ev.get("deadline_outcome") == "extended_late_bid":
            ext_late_deadlines[p_id].append((idx, ev.get("round_id"), spec.parse_iso_date(ev.get("last_late_bid_date"))))

    state = ParticipationState(
        deal_slug=deal_slug, party_by_id=party_by_id, party_names=party_names,
        process_num_by_id=process_num_by_id, process_id_by_num=process_id_by_num,
        round_by_id=round_by_id, scope_uncertain=scope_uncertain,
        contact_only_cohorts=collect_contact_only_cohorts(events, party_by_id), audit=None,
    )

    superseded_ai_indices: set[int] = set()
    superseded_eid_map: dict[str, str] = {}
    undo_records: list[tuple[int, str, dict[str, Any]]] = []
    deferred_after: dict[int, list[tuple[int, str, str, dict[str, Any]]]] = defaultdict(list)
    unified: list[dict[str, Any]] = []
    auto_seq = 0

    def _emit_and_apply(
        ev_item: dict[str, Any],
        *,
        resolved_dates: tuple[dt.date | None, dt.date | None, dt.date | None] | None = None,
    ) -> None:
        nonlocal auto_seq
        if ev_item.get("_synthetic") and not ev_item.get("id"):
            auto_seq += 1
            ev_item["id"] = f"auto_{auto_seq}"
            sup_idx = ev_item.pop("_superseded_ai_idx", None)
            sup_eid = ev_item.get("_superseded_event_id")
            if sup_idx is not None:
                superseded_ai_indices.add(sup_idx)
            if sup_eid:
                superseded_eid_map[sup_eid] = ev_item["id"]
        unified.append(ev_item)
        state.apply(ev_item, len(unified) - 1, unified, record=False, resolved_dates=resolved_dates)

    def _next_round_or_end(proc_id: str, after_idx: int, hard_end: int) -> tuple[int, dict[str, Any] | None]:
        limit = min(hard_end, proc_term_idx.get(proc_id, len(events)))
        for j in events_by_proc[proc_id]:
            if j <= after_idx:
                continue
            if j >= limit:
                return limit, None
            ev_j = events[j]
            et_j = ev_j["event_type"]
            if et_j == "round_opened":
                return j, ev_j
            if (et_j == "merger_agreement_signed" and ev_j.get("partial_signing") is not True) or et_j in spec.PROCESS_MARKER_EVENT_TYPES:
                return j, None
        return limit, None

    def _find_spell_end(
        proc_id: str, pid: str, after_idx: int, is_cohort: bool, *, skip_inferred_exit: bool = False,
    ) -> tuple[int, tuple[int, dict[str, Any]] | None]:
        hard_end = proc_term_idx.get(proc_id, len(events))
        rem_hi_sim = state.open_cohorts[proc_id][pid].remaining_bounds()[1] if (is_cohort and pid in state.open_cohorts[proc_id]) else None
        for j in events_by_proc[proc_id]:
            if j <= after_idx or j in superseded_ai_indices:
                continue
            if j >= hard_end:
                return hard_end, None
            ev_j = events[j]
            et_j, p_j = ev_j["event_type"], ev_j["party_id"]
            if (et_j == "re_entered" and p_j == pid) or (et_j == "merger_agreement_signed" and ev_j.get("partial_signing") is not True and p_j == pid):
                return j, None
            if et_j == "bidding_group_changed":
                gc = ev_j.get("group_change") or {}
                if pid in (gc.get("from_party_ids") or ()) and pid not in (gc.get("to_party_ids") or ()):
                    return j, None
            if et_j in spec.EXIT_EVENT_TYPES and p_j == pid:
                is_full = True
                if is_cohort:
                    e_lo, e_hi, e_pt, e_kind, _ = _exit_count_bounds(ev_j.get("count"))
                    c_st = state.open_cohorts[proc_id].get(pid)
                    if e_kind == "cohort_remainder" or (c_st is not None and len(c_st.emerged) == 0 and (e_lo, e_hi, e_pt) == c_st.added):
                        is_full = True
                    elif rem_hi_sim is not None:
                        rem_hi_sim = max(0, rem_hi_sim - (e_lo or 0))
                        is_full = rem_hi_sim == 0
                    else:
                        is_full = False
                if is_full:
                    if skip_inferred_exit and ev_j.get("inferred") is True:
                        continue
                    return j, (j, ev_j)
        return hard_end, None

    def _submitted_single_on_or_before(proc_id: str, pid: str, rid: str, cut_idx: int, cut_sort: dt.date | None, end_idx: int) -> bool:
        unit_anc = state.ancestors_of(proc_id, pid)
        pid_start = spell_start_idx.get((proc_id, pid), 0)
        for j in events_by_proc[proc_id]:
            if j >= end_idx:
                break
            ev_j = events[j]
            if j < max(pid_start, spell_start_idx.get((proc_id, ev_j["party_id"]), 0)):
                continue
            if ev_j.get("round_id") != rid or ev_j["event_type"] not in spec.WHOLE_BID_EVENT_TYPES:
                continue
            ev_j_sort = ev_sort_dates[j]
            if ((j <= cut_idx) or (cut_sort is not None and ev_j_sort is not None and ev_j_sort <= cut_sort)) and (_bid_names(ev_j, pid) or ev_j["party_id"] in unit_anc):
                return True
        return False

    def _option_a_later_bid(proc_id: str, pid: str, *, is_cohort: bool, t_idx: int, end_idx: int, is_p1: bool) -> dict[str, Any] | None:
        ext_dls = ext_late_deadlines[proc_id]
        for j in events_by_proc[proc_id]:
            if j <= t_idx or j >= end_idx:
                continue
            ev_j = events[j]
            if ev_j["event_type"] not in spec.WHOLE_BID_EVENT_TYPES or ev_j.get("uninvited") is True:
                continue
            if is_cohort:
                if not (
                    ev_j["party_id"] == pid
                    or (is_p1 and pid in (ev_j.get("from_cohorts") or ()) and party_by_id.get(ev_j["party_id"], {}).get("role") != "cohort")
                ):
                    continue
            elif not _bid_names(ev_j, pid):
                continue
            bid_win_end, bid_next_open = _next_round_or_end(proc_id, j, end_idx)
            if _bid_considered_for(
                events, ev_sort_dates, j, pid,
                ancestors_fn=lambda x: state.ancestors_of(proc_id, x),
                proc_id=proc_id, window_end=bid_win_end, spell_end=end_idx,
                next_open_ev=bid_next_open, ext_late_deadlines=ext_dls, party_by_id=party_by_id,
            ):
                return ev_j
        return None

    def _make_synth(
        *,
        proc_id: str, pid: str, is_cohort: bool, exit_et: str, basis: str,
        trig_ev: dict[str, Any], exit_rid: str | None, exit_stage: str | None,
        ai_exit_info: tuple[int, dict[str, Any]] | None = None,
        count_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        rnum_disp = round_by_id[trig_ev["round_id"]]["round_num"] if trig_ev.get("round_id") in round_by_id else None
        note_by_basis = {
            "not_invited": f"Auto-closed (not invited to Round {rnum_disp})." if rnum_disp else "Auto-closed (not invited to next stage).",
            "rival_exclusivity": "Auto-closed (rival granted exclusivity).",
            "missed_deadline": f"Auto-closed (did not submit by Round {rnum_disp} deadline)." if rnum_disp else "Auto-closed (did not submit by deadline).",
            "cohort_non_submitter": f"Auto-closed (non-submitting cohort remainder at Round {rnum_disp} deadline)." if rnum_disp else "Auto-closed (non-submitting cohort remainder).",
            "open_at_signing": "Auto-closed (not selected at signing).",
        }
        synth_reason, synth_quote, synth_page, synth_note = "not_stated", trig_ev["quote"], trig_ev["page"], note_by_basis[basis]
        if ai_exit_info is not None:
            ai_idx, ai_ev = ai_exit_info
            if str(ai_ev.get("exit_reason") or "not_stated") != "not_stated":
                synth_reason = str(ai_ev["exit_reason"])
            if not ai_ev.get("inferred"):
                synth_quote, synth_page = ai_ev["quote"], ai_ev["page"]
            ai_sort = ev_sort_dates[ai_idx]
            ai_date = ai_sort.isoformat() if ai_sort is not None else str(ai_ev.get("when") or ai_ev.get("date") or "later")
            ai_orig = str(ai_ev.get("note") or "").strip()
            ai_lbl = ai_ev["event_type"].replace("_", " ")
            synth_note = f"{note_by_basis[basis]} Later {ai_lbl} on {ai_date}: {ai_orig}" if ai_orig else f"{note_by_basis[basis]} Later {ai_lbl} on {ai_date} supplies exit reason (no second exit)."

        synth: dict[str, Any] = {
            "id": "", "process_id": proc_id, "party_id": pid, "event_type": exit_et,
            "inferred": True, "inferred_basis": basis, "exit_reason": synth_reason,
            "quote": synth_quote, "page": synth_page, "note": synth_note,
            "_synthetic": True, "_exit_source": "layer3_auto", "_source_event_id": trig_ev["id"],
        }
        if ai_exit_info is not None:
            ai_idx, ai_ev = ai_exit_info
            synth["_superseded_event_id"] = ai_ev["id"]
            synth["_superseded_ai_idx"] = ai_idx
            if not ai_ev.get("inferred"):
                synth["_superseded_explicit"] = True
                if ai_ev.get("event_type") == "dropped_by_target":
                    synth["_superseded_explicit_drop"] = True
        if exit_rid is not None:
            synth["round_id"] = exit_rid
        else:
            synth["stage"] = exit_stage or "pre"
        for df in ("date", "when", "date_from", "date_to"):
            if df in trig_ev:
                synth[df] = trig_ev[df]
        if is_cohort:
            synth["count"] = count_override if count_override is not None else {"kind": "cohort_remainder"}
        return synth

    def _p1_undone(proc_id: str, pid: str, is_cohort: bool, t_idx: int, eff_end: int) -> tuple[bool, dict[str, Any] | None]:
        win_end, next_open_ev = _next_round_or_end(proc_id, t_idx, eff_end)
        ext_dls = ext_late_deadlines[proc_id]
        for j in events_by_proc[proc_id]:
            if j <= t_idx or j >= win_end:
                continue
            ev_j = events[j]
            et_j, p_j = ev_j["event_type"], ev_j["party_id"]
            in_fc = is_cohort and pid in (ev_j.get("from_cohorts") or ()) and party_by_id.get(p_j, {}).get("role") != "cohort"
            if et_j in {"stage_admission", "contact", "target_interest"} and (p_j == pid or in_fc):
                return True, None
            if et_j in spec.WHOLE_BID_EVENT_TYPES and (_bid_names(ev_j, pid) or in_fc):
                if _bid_considered_for(
                    events, ev_sort_dates, j, pid,
                    ancestors_fn=lambda x: state.ancestors_of(proc_id, x),
                    proc_id=proc_id, window_end=win_end, spell_end=eff_end,
                    next_open_ev=next_open_ev, ext_late_deadlines=ext_dls, party_by_id=party_by_id,
                ):
                    return True, None
        opt_a = _option_a_later_bid(proc_id, pid, is_cohort=is_cohort, t_idx=t_idx, end_idx=eff_end, is_p1=True)
        return (True, opt_a) if opt_a is not None else (False, None)

    def _p3_undone_and_late_anchor(
        proc_id: str, pid: str, is_cohort: bool, t_idx: int, rid: str | None, outcome: str | None, eff_end: int,
    ) -> tuple[bool, dict[str, Any] | None, int, dict[str, Any]]:
        win_end, next_open_ev = _next_round_or_end(proc_id, t_idx, eff_end)
        ext_dls = ext_late_deadlines[proc_id]
        late_anchor_idx, late_trigger = t_idx, events[t_idx]
        if outcome == "extended":
            return True, None, late_anchor_idx, late_trigger
        if next_open_ev is not None:
            next_inv = set(next_open_ev.get("invited_ids") or ())
            next_excl = set(next_open_ev.get("excluded_ids") or ())
            p_anc = state.ancestors_of(proc_id, pid)
            if pid not in next_excl and (pid in next_inv or (bool(p_anc & next_inv) and not bool(p_anc & next_excl))):
                return True, None, late_anchor_idx, late_trigger

        c_state = state.open_cohorts[proc_id].get(pid) if is_cohort else None
        for j in events_by_proc[proc_id]:
            if j <= t_idx or j >= win_end:
                continue
            ev_j = events[j]
            et_j, p_j = ev_j["event_type"], ev_j["party_id"]
            if is_cohort:
                if et_j == "stage_admission" and p_j == pid:
                    return True, None, late_anchor_idx, late_trigger
                if et_j in spec.WHOLE_BID_EVENT_TYPES and p_j == pid:
                    if _is_bid_considered_by_target(
                        events, ev_sort_dates, j, proc_id=proc_id, pid=pid,
                        window_end=win_end, spell_end=eff_end, next_open_ev=next_open_ev,
                        ext_late_deadlines=ext_dls, party_by_id=party_by_id,
                        ancestors_of_pid=state.ancestors_of(proc_id, pid),
                    ):
                        return True, None, late_anchor_idx, late_trigger
                if (
                    et_j in spec.WHOLE_BID_EVENT_TYPES
                    and rid is not None
                    and ev_j.get("round_id") == rid
                    and (pid in (ev_j.get("from_cohorts") or ()) or state.member_of_cohort.get((proc_id, p_j)) == pid or (c_state is not None and p_j in c_state.named_ids))
                ):
                    late_anchor_idx, late_trigger = j, ev_j
            else:
                if et_j in spec.WHOLE_BID_EVENT_TYPES and _bid_names(ev_j, pid):
                    if _bid_considered_for(
                        events, ev_sort_dates, j, pid,
                        ancestors_fn=lambda x: state.ancestors_of(proc_id, x),
                        proc_id=proc_id, window_end=win_end, spell_end=eff_end,
                        next_open_ev=next_open_ev, ext_late_deadlines=ext_dls, party_by_id=party_by_id,
                    ):
                        return True, None, late_anchor_idx, late_trigger
                if p_j == pid and (
                    et_j in {"stage_admission", "deadline_revised", "deadline_set"}
                    or (et_j == "exclusivity_changed" and ev_j.get("exclusivity_action") in {"granted", "extended"})
                ):
                    return True, None, late_anchor_idx, late_trigger
                if outcome in {"passed_without_action", "extended_late_bid"} and (
                    (p_j == pid and et_j in {"contact", "target_interest"})
                    or (p_j == pid and et_j == "other_material_event" and ev_j.get("material_kind") != "admission_refused")
                    or (et_j == "differential_info" and pid in (ev_j.get("recipient_party_ids") or ()))
                ):
                    return True, None, late_anchor_idx, late_trigger

        opt_a = _option_a_later_bid(proc_id, pid, is_cohort=is_cohort, t_idx=t_idx, end_idx=eff_end, is_p1=False)
        return (True, opt_a, late_anchor_idx, late_trigger) if opt_a is not None else (False, None, late_anchor_idx, late_trigger)

    def _find_nearby(proc_id: str, idx: int, ev_sort: dt.date | None, pred: Callable[[dict[str, Any]], bool], *, same_day_only: bool) -> tuple[int, dict[str, Any]] | None:
        for k in reversed(events_by_proc[proc_id]):
            if k >= idx:
                continue
            ek_sort = ev_sort_dates[k]
            if same_day_only and ek_sort is not None and ev_sort is not None and ek_sort < ev_sort:
                break
            if pred(events[k]) and (not same_day_only or ek_sort == ev_sort):
                return k, events[k]
        if ev_sort is not None:
            for k in events_by_proc[proc_id]:
                if k <= idx:
                    continue
                ek_sort = ev_sort_dates[k]
                if ek_sort is not None and ek_sort > ev_sort:
                    break
                if pred(events[k]) and ek_sort == ev_sort:
                    return k, events[k]
        return None

    def _check_ai_inferred_exit_undo(idx: int, ev: dict[str, Any]) -> bool:
        proc_id, pid, et = ev["process_id"], ev["party_id"], ev["event_type"]
        basis, party = ev.get("inferred_basis") or "", party_by_id.get(pid)
        if basis == "rival_exclusivity" or et not in _AI_BOILERPLATE_EXIT_TYPES or not party or party.get("role") not in spec.BIDDER_ROLES or not state.is_live(proc_id, pid):
            return False
        is_cohort = party["role"] == "cohort"
        if is_cohort:
            c_st = state.open_cohorts[proc_id].get(pid)
            e_lo, e_hi, e_pt, e_kind, _ = _exit_count_bounds(ev.get("count"))
            if not (e_kind == "cohort_remainder" or (c_st is not None and len(c_st.emerged) == 0 and (e_lo, e_hi, e_pt) == c_st.added)):
                return False

        ev_sort = ev_sort_dates[idx]
        if ev_sort is not None:
            for k in events_by_proc[proc_id]:
                ek = events[k]
                if (
                    ek["event_type"] == "exclusivity_changed"
                    and ek.get("exclusivity_action") == "granted"
                    and ek["party_id"] not in (spec.TARGET_PARTY_ID, pid)
                    and ev_sort_dates[k] == ev_sort
                ):
                    e_pid = ek["party_id"]
                    if not (party_by_id.get(e_pid, {}).get("role") == "cohort" and e_pid in state.ancestors_of(proc_id, pid)):
                        return False

        eff_end, _ = _find_spell_end(proc_id, pid, idx, is_cohort, skip_inferred_exit=True)
        ev_rid = ev.get("round_id")
        if et == "did_not_submit":
            found = _find_nearby(proc_id, idx, ev_sort, lambda ek: ek["event_type"] == "deadline" and ek.get("round_id") == ev_rid, same_day_only=False)
            dl_idx, dl_ev = found if found else (idx, ev)
            dl_outcome = dl_ev.get("deadline_outcome") if found else None
            if not is_cohort and ev_rid is not None and _submitted_single_on_or_before(proc_id, pid, ev_rid, max(idx, dl_idx), ev_sort_dates[dl_idx], eff_end):
                undo_records.append((dl_idx, "missed_deadline", {"proc_id": proc_id, "party_id": pid, "trigger": dl_ev}))
                return True
            undone, opt_a, _, _ = _p3_undone_and_late_anchor(proc_id, pid, is_cohort, idx, ev_rid, dl_outcome, eff_end)
            if undone:
                undo_records.append((dl_idx, "cohort_non_submitter" if is_cohort else "missed_deadline", {"proc_id": proc_id, "party_id": pid, "trigger": dl_ev, **({"option_a_bid": opt_a} if opt_a else {})}))
                return True
        elif et == "dropped_by_target":
            found = _find_nearby(proc_id, idx, ev_sort, lambda ek: ek["event_type"] == "round_opened", same_day_only=True)
            open_idx, open_ev = found if found else (idx, None)
            if open_ev is not None:
                excl = set(open_ev.get("excluded_ids") or ())
                inv = set(open_ev.get("invited_ids") or ())
                p_anc = state.ancestors_of(proc_id, pid)
                if pid in excl:
                    return False
                if pid in inv:
                    if basis == "not_invited":
                        undo_records.append((open_idx, "not_invited", {"proc_id": proc_id, "party_id": pid, "trigger": open_ev}))
                        return True
                elif bool(p_anc & excl):
                    return False
                elif basis == "not_invited" and inv and bool(p_anc & inv):
                    undo_records.append((open_idx, "not_invited", {"proc_id": proc_id, "party_id": pid, "trigger": open_ev}))
                    return True
            undone, opt_a = _p1_undone(proc_id, pid, is_cohort, idx, eff_end)
            if undone:
                undo_records.append((open_idx, "not_invited", {"proc_id": proc_id, "party_id": pid, "trigger": open_ev or ev, **({"option_a_bid": opt_a} if opt_a else {})}))
                return True
        return False

    # ---- Single chronological walk over input events ----
    for idx, ev in enumerate(events):
        if idx in superseded_ai_indices:
            continue
        proc_id, et, t_sort = ev["process_id"], ev["event_type"], ev_sort_dates[idx]

        # 1. Priority 5 (BEFORE whole-company signing): close silent open rivals
        if et == "merger_agreement_signed" and ev.get("partial_signing") is not True:
            winner_pid = ev["party_id"]
            checked_p5: set[str] = set()
            while True:
                emitted = False
                for u, u_is_cohort in state.live_units_for_triggers(proc_id):
                    if u == winner_pid or u in checked_p5:
                        continue
                    checked_p5.add(u)
                    if _find_spell_end(proc_id, u, idx, u_is_cohort)[1] is not None:
                        continue
                    _emit_and_apply(
                        _make_synth(proc_id=proc_id, pid=u, is_cohort=u_is_cohort, exit_et="not_selected_at_signing", basis="open_at_signing", trig_ev=ev, exit_rid=ev.get("round_id"), exit_stage=ev.get("stage")),
                        resolved_dates=ev_dates_all[idx],
                    )
                    emitted = True
                if not emitted:
                    break

        # 2. Check AI-written inferred exit against never-left undo & lockout before applying
        if ev.get("inferred") is True and not ev.get("_synthetic") and et in _AI_BOILERPLATE_EXIT_TYPES and _check_ai_inferred_exit_undo(idx, ev):
            superseded_ai_indices.add(idx)
            continue

        # 3. Emit & apply the current event inline
        _emit_and_apply(ev, resolved_dates=ev_dates_all[idx])
        if et == "re_entered":
            spell_start_idx[(proc_id, ev["party_id"])] = idx

        # 3b. A10: Expand named_ids on gross cohort exits into individual exits if not already exited / same-day
        if (
            et in spec.EXIT_EVENT_TYPES
            and party_by_id.get(ev["party_id"], {}).get("role") == "cohort"
            and isinstance(ev.get("count"), dict)
            and ev["count"].get("named_ids")
        ):
            for x in sorted(set(ev["count"]["named_ids"])):
                if state.status.get((proc_id, x)) in ("exited", "won"):
                    continue
                has_same_day_indiv = any(
                    events[k]["party_id"] == x and events[k]["event_type"] in spec.EXIT_EVENT_TYPES and ev_sort_dates[k] == t_sort
                    for k in events_by_proc[proc_id] if k != idx
                )
                if has_same_day_indiv:
                    continue
                synth_x: dict[str, Any] = {
                    "id": "", "process_id": proc_id, "party_id": x, "event_type": et,
                    "exit_reason": str(ev.get("exit_reason") or "not_stated"),
                    "quote": ev["quote"], "page": ev["page"],
                    "note": f"Auto-expanded individual exit from cohort exit {ev['id']} ({party_names.get(ev['party_id'], ev['party_id'])}).",
                    "_synthetic": True, "_exit_source": "layer3_auto", "_source_event_id": ev["id"],
                }
                if ev.get("inferred") is True:
                    synth_x["inferred"] = True
                if ev.get("inferred_basis"):
                    synth_x["inferred_basis"] = ev["inferred_basis"]
                if ev.get("round_id") is not None:
                    synth_x["round_id"] = ev["round_id"]
                else:
                    synth_x["stage"] = ev.get("stage") or "pre"
                for df in ("date", "when", "date_from", "date_to"):
                    if df in ev:
                        synth_x[df] = ev[df]
                if state.status.get((proc_id, x)) is None and ev.get("from_cohorts"):
                    synth_x["from_cohorts"] = list(ev["from_cohorts"])
                _emit_and_apply(synth_x, resolved_dates=ev_dates_all[idx])

        # 4. Drain deferred_after exits anchored on idx (guarded by state.is_live())
        if idx in deferred_after:
            for _, d_proc, d_pid, d_synth in sorted(deferred_after.pop(idx), key=lambda x: (x[0], x[2])):
                if state.is_live(d_proc, d_pid):
                    _emit_and_apply(d_synth, resolved_dates=ev_dates_all[idx])

        # 5. AFTER-triggers: P1 round_opened, P2 exclusivity_changed(granted), P3/P4 deadline
        if et == "round_opened" and (ev.get("invited_ids") or ev.get("excluded_ids")):
            invited = set(ev.get("invited_ids") or ())
            explicit_excl = set(ev.get("excluded_ids") or ())
            rnum = int(round_by_id.get(ev.get("round_id", ""), {}).get("round_num", 1))
            exit_rid, exit_stage = _prev_round_for_opening(proc_id, rnum, rounds_by_proc_num)
            checked_p1: set[str] = set()
            while True:
                emitted = False
                for u, u_is_cohort in state.live_units_for_triggers(proc_id):
                    if u in checked_p1:
                        continue
                    checked_p1.add(u)
                    u_anc = state.ancestors_of(proc_id, u)
                    if u in explicit_excl:
                        is_excluded_explicit = True
                    elif u in invited:
                        continue
                    elif bool(u_anc & explicit_excl):
                        is_excluded_explicit = True
                    elif bool(u_anc & invited):
                        continue
                    elif invited:
                        is_excluded_explicit = False
                    else:
                        continue
                    spell_end, ai_info = _find_spell_end(proc_id, u, idx, u_is_cohort)
                    if ai_info is not None:
                        ai_idx_1, ai_ev = ai_info
                        ai_sort = ev_sort_dates[ai_idx_1]
                        if (t_sort is not None and ai_sort is not None and t_sort > ai_sort) or (t_sort == ai_sort and ai_ev["event_type"] == "dropped_by_target"):
                            continue
                    if u_is_cohort and t_sort is not None and any(
                        events[k]["party_id"] == u and events[k]["event_type"] in spec.EXIT_EVENT_TYPES and ev_sort_dates[k] == t_sort
                        for k in events_by_proc[proc_id] if idx < k < proc_term_idx.get(proc_id, len(events))
                    ):
                        continue
                    eff_end = (
                        _find_spell_end(proc_id, u, idx, u_is_cohort, skip_inferred_exit=True)[0]
                        if (ai_info and ai_info[1].get("inferred") is True and not ai_info[1].get("_superseded_explicit"))
                        else spell_end
                    )
                    if not is_excluded_explicit:
                        undone, opt_a = _p1_undone(proc_id, u, u_is_cohort, idx, eff_end)
                        if undone:
                            undo_records.append((idx, "not_invited", {"proc_id": proc_id, "party_id": u, "trigger": ev, **({"option_a_bid": opt_a} if opt_a else {})}))
                            continue
                    defer_idx = None
                    if u_is_cohort and t_sort is not None:
                        for k in events_by_proc[proc_id]:
                            if k <= idx:
                                continue
                            if k >= spell_end or ev_sort_dates[k] != t_sort:
                                break
                            if (
                                u in (events[k].get("from_cohorts") or ())
                                and party_by_id.get(events[k]["party_id"], {}).get("role") == "cohort"
                                and events[k]["event_type"] in spec.AGGREGATE_COHORT_LINK_EVENT_TYPES
                            ):
                                defer_idx = k
                    synth = _make_synth(proc_id=proc_id, pid=u, is_cohort=u_is_cohort, exit_et="dropped_by_target", basis="not_invited", trig_ev=ev, exit_rid=exit_rid, exit_stage=exit_stage, ai_exit_info=ai_info)
                    if defer_idx is not None:
                        deferred_after[defer_idx].append((1, proc_id, u, synth))
                    else:
                        _emit_and_apply(synth, resolved_dates=ev_dates_all[idx])
                        emitted = True
                if not emitted:
                    break

        elif et == "exclusivity_changed" and ev.get("exclusivity_action") == "granted" and ev["party_id"] != spec.TARGET_PARTY_ID:
            excl_pid = ev["party_id"]
            excl_is_cohort = party_by_id.get(excl_pid, {}).get("role") == "cohort"
            checked_p2: set[str] = set()
            while True:
                emitted = False
                for u, u_is_cohort in state.live_units_for_triggers(proc_id):
                    if u in checked_p2:
                        continue
                    checked_p2.add(u)
                    if u == excl_pid or (excl_is_cohort and excl_pid in state.ancestors_of(proc_id, u)):
                        continue
                    _, ai_info = _find_spell_end(proc_id, u, idx, u_is_cohort)
                    if ai_info is not None:
                        ai_idx_2, ai_ev = ai_info
                        ai_sort = ev_sort_dates[ai_idx_2]
                        if (t_sort is not None and ai_sort is not None and t_sort > ai_sort) or (t_sort == ai_sort and ai_ev["event_type"] == "dropped_by_target"):
                            continue
                    _emit_and_apply(
                        _make_synth(proc_id=proc_id, pid=u, is_cohort=u_is_cohort, exit_et="dropped_by_target", basis="rival_exclusivity", trig_ev=ev, exit_rid=ev.get("round_id"), exit_stage=ev.get("stage"), ai_exit_info=ai_info),
                        resolved_dates=ev_dates_all[idx],
                    )
                    emitted = True
                if not emitted:
                    break

        elif et == "deadline" and ev.get("round_id") and ev.get("deadline_outcome") != "extended":
            rid, outcome = ev["round_id"], ev.get("deadline_outcome")
            checked_p3: set[str] = set()
            while True:
                emitted = False
                for u, u_is_cohort in state.live_units_for_triggers(proc_id):
                    if u in checked_p3:
                        continue
                    checked_p3.add(u)
                    spell_end, ai_info = _find_spell_end(proc_id, u, idx, u_is_cohort)
                    if ai_info is not None:
                        ai_idx_3, ai_ev = ai_info
                        if not ai_ev.get("inferred") or ai_ev.get("_superseded_explicit"):
                            continue
                        if t_sort == ev_sort_dates[ai_idx_3] and ai_ev["event_type"] in {"did_not_submit", "dropped_by_target"}:
                            continue
                    eff_end = (
                        _find_spell_end(proc_id, u, idx, u_is_cohort, skip_inferred_exit=True)[0]
                        if (ai_info and ai_info[1].get("inferred") is True and not ai_info[1].get("_superseded_explicit"))
                        else spell_end
                    )
                    if not u_is_cohort:
                        if _submitted_single_on_or_before(proc_id, u, rid, idx, t_sort, spell_end):
                            continue
                    else:
                        unit_anc = state.ancestors_of(proc_id, u)
                        win_end_c, next_open_c = _next_round_or_end(proc_id, idx, eff_end)
                        own_bids: list[tuple[int, dict[str, Any]]] = []
                        anc_submitted = False
                        u_spell_start = spell_start_idx.get((proc_id, u), 0)
                        for j in events_by_proc[proc_id]:
                            if j < u_spell_start:
                                continue
                            if j >= spell_end:
                                break
                            ev_j = events[j]
                            if ev_j.get("round_id") != rid or ev_j["event_type"] not in spec.WHOLE_BID_EVENT_TYPES:
                                continue
                            ev_j_sort = ev_sort_dates[j]
                            on_or_before = (j <= idx) or (t_sort is not None and ev_j_sort is not None and ev_j_sort <= t_sort)
                            if ev_j["party_id"] == u:
                                if on_or_before or (
                                    j < win_end_c
                                    and _is_bid_considered_by_target(
                                        events, ev_sort_dates, j, proc_id=proc_id, pid=u,
                                        window_end=win_end_c, spell_end=eff_end, next_open_ev=next_open_c,
                                        ext_late_deadlines=ext_late_deadlines[proc_id],
                                        party_by_id=party_by_id, ancestors_of_pid=unit_anc,
                                    )
                                ):
                                    own_bids.append((j, ev_j))
                            elif on_or_before and ev_j["party_id"] in unit_anc:
                                anc_submitted = True
                        if anc_submitted:
                            continue
                        if own_bids:
                            c_u = state.open_cohorts[proc_id][u]
                            sub_lo, sub_hi, sub_pt, hi_open, pt_open = 0, 0, 0, False, False
                            for _, ob in own_bids:
                                b_lo, b_hi, b_pt, b_kind = count_bounds(ob.get("count"))
                                ob_named = set((ob.get("count") or {}).get("named_ids") or ())
                                n_ob_al = sum(
                                    1 for x in ob_named
                                    if state.status.get((proc_id, x)) is not None
                                    and not (x in c_u.named_ids and x not in c_u.emerged)
                                )
                                if n_ob_al > 0:
                                    b_lo, b_hi, b_pt = _subtract_named_count(b_lo, b_hi, b_pt, b_kind, n_ob_al)
                                sub_lo = max(sub_lo, b_lo or 0)
                                hi_open = hi_open or (b_hi is None)
                                pt_open = pt_open or (b_pt is None)
                                if b_hi is not None:
                                    sub_hi = max(sub_hi, b_hi)
                                if b_pt is not None:
                                    sub_pt = max(sub_pt, b_pt)
                            last_bid_idx, last_bid_ev = own_bids[-1]
                            is_late_partial = last_bid_idx > idx
                            anchor_k = last_bid_idx if is_late_partial else idx
                            anchor_ev = last_bid_ev if is_late_partial else ev
                            anchor_date = ev_sort_dates[anchor_k]
                            if any(
                                events[k]["party_id"] == u
                                and events[k]["event_type"] == "did_not_submit"
                                and events[k].get("inferred_basis") == "cohort_non_submitter"
                                and events[k].get("round_id") == rid
                                and ev_sort_dates[k] == anchor_date
                                for k in events_by_proc[proc_id]
                                if k < win_end_c
                            ):
                                continue
                            rem_adj = _subtract_same_date_exits(
                                state.open_cohorts[proc_id][u].remaining_bounds(),
                                events, ev_sort_dates, events_by_proc[proc_id],
                                after_idx=anchor_k, end_idx=win_end_c, pid=u, target_date=anchor_date,
                            )
                            r_lo_eff, r_hi_eff, r_pt_eff = rem_adj
                            for deb in state.pooled_debits[proc_id]:
                                if u in deb.parents:
                                    r_lo_eff = 0 if deb.hi is None else max(0, r_lo_eff - deb.hi)
                                    r_pt_eff = None if (r_pt_eff is None or deb.point is None) else max(0, r_pt_eff - deb.point)
                            rem_eff = (r_lo_eff, r_hi_eff, r_pt_eff)
                            sub_hi_eff = None if hi_open else sub_hi
                            sub_pt_eff = None if pt_open else sub_pt
                            partial_cnt = _partial_cohort_non_submitters(rem_eff, (sub_lo, sub_hi_eff, sub_pt_eff))
                            if partial_cnt is None:
                                continue
                            s_lo = sub_lo
                            s_hi = sub_hi_eff if r_hi_eff is None else (min(r_hi_eff, sub_hi_eff) if sub_hi_eff is not None else r_hi_eff)
                            s_pt = s_lo if (s_hi is not None and s_lo == s_hi) else sub_pt_eff
                            synth_part = _make_synth(
                                proc_id=proc_id, pid=u, is_cohort=True, exit_et="did_not_submit",
                                basis="cohort_non_submitter", trig_ev=anchor_ev, exit_rid=rid, exit_stage=None,
                                count_override=partial_cnt,
                            )
                            synth_part["_survivor_bounds"] = (s_lo, s_hi, s_pt)
                            if is_late_partial:
                                deferred_after[anchor_k].append((1, proc_id, u, synth_part))
                            else:
                                _emit_and_apply(synth_part, resolved_dates=ev_dates_all[idx])
                                emitted = True
                            continue

                    undone, opt_a, late_anchor_idx, late_trig = _p3_undone_and_late_anchor(proc_id, u, u_is_cohort, idx, rid, outcome, eff_end)
                    if undone:
                        undo_records.append((idx, "cohort_non_submitter" if u_is_cohort else "missed_deadline", {"proc_id": proc_id, "party_id": u, "trigger": ev, **({"option_a_bid": opt_a} if opt_a else {})}))
                        continue

                    same_day_defer: int | None = None
                    if u_is_cohort and t_sort is not None:
                        c_named = state.open_cohorts[proc_id][u].named_ids if u in state.open_cohorts[proc_id] else set()
                        for k in events_by_proc[proc_id]:
                            if k <= idx:
                                continue
                            if k >= spell_end or ev_sort_dates[k] != t_sort:
                                break
                            ek = events[k]
                            if (ek["party_id"] == u and ek["event_type"] in spec.EXIT_EVENT_TYPES) or (
                                ek["party_id"] != u and (ek["party_id"] in c_named or u in (ek.get("from_cohorts") or ())) and ek["event_type"] in (ENTRY_EVENT_TYPES | spec.EXIT_EVENT_TYPES)
                            ):
                                same_day_defer = k

                    if u_is_cohort and (late_anchor_idx > idx or same_day_defer is not None):
                        anchor_k = max(late_anchor_idx, same_day_defer or idx)
                        use_trig = late_trig if late_anchor_idx >= (same_day_defer or idx) else ev
                        use_sort = ev_sort_dates[late_anchor_idx] if late_anchor_idx >= (same_day_defer or idx) else t_sort
                        if ai_info is not None and use_sort == ev_sort_dates[ai_info[0]] and ai_info[1]["event_type"] in {"did_not_submit", "dropped_by_target"}:
                            continue
                        deferred_after[anchor_k].append((1, proc_id, u, _make_synth(proc_id=proc_id, pid=u, is_cohort=True, exit_et="did_not_submit", basis="cohort_non_submitter", trig_ev=use_trig, exit_rid=rid, exit_stage=None, ai_exit_info=ai_info)))
                    else:
                        _emit_and_apply(
                            _make_synth(proc_id=proc_id, pid=u, is_cohort=u_is_cohort, exit_et="did_not_submit", basis="cohort_non_submitter" if u_is_cohort else "missed_deadline", trig_ev=ev, exit_rid=rid, exit_stage=None, ai_exit_info=ai_info),
                            resolved_dates=ev_dates_all[idx],
                        )
                        emitted = True
                if not emitted:
                    break

    return unified, undo_records, superseded_eid_map


# ---------------------------------------------------------------------------
# Stage 2: Pure Lookahead-Free Replay of ParticipationState over unified_events
# ---------------------------------------------------------------------------
def derive_participation(
    unified_events: list[dict[str, Any]],
    *,
    deal_slug: str,
    raw_processes: list[dict[str, Any]],
    process_num_by_id: dict[str, int],
    process_id_by_num: dict[int, str],
    round_by_id: dict[str, dict[str, Any]],
    party_by_id: dict[str, dict[str, Any]],
    party_names: dict[str, str],
    eid_to_row: dict[str, int],
    audit: AuditCollector,
    flag_fn: Callable[[str], str],
    scope_uncertain: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> ParticipationResult:
    """Stage 2: pure lookahead-free replay of ``ParticipationState`` over ``unified_events``."""
    ev_dates = spec.resolve_events_dates(unified_events)
    state = ParticipationState(
        deal_slug=deal_slug, party_by_id=party_by_id, party_names=party_names,
        process_num_by_id=process_num_by_id, process_id_by_num=process_id_by_num,
        round_by_id=round_by_id, scope_uncertain=scope_uncertain,
        contact_only_cohorts=collect_contact_only_cohorts(unified_events, party_by_id),
        audit=audit, flag_fn=flag_fn,
    )

    signing_checkpoints: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for s_pos, s_ev in enumerate(unified_events):
        if s_ev["event_type"] == "merger_agreement_signed" and s_ev.get("partial_signing") is not True:
            s_proc, s_date = s_ev["process_id"], ev_dates[s_pos][0]
            chk = s_pos
            for k in range(s_pos + 1, len(unified_events)):
                ev_k = unified_events[k]
                if ev_k["process_id"] != s_proc:
                    continue
                if ev_k.get("stage") == "post" or ev_dates[k][0] != s_date:
                    break
                et_k = ev_k["event_type"]
                if et_k in (ENTRY_EVENT_TYPES | {"re_entered", "merger_agreement_signed"} | spec.PROCESS_MARKER_EVENT_TYPES):
                    break
                p_k = party_by_id.get(ev_k["party_id"])
                if et_k in spec.EXIT_EVENT_TYPES and not (p_k and p_k.get("scope_only_partial") is True):
                    chk = k
            signing_checkpoints[chk].append(s_ev)

    for pos, ev in enumerate(unified_events):
        state.apply(ev, pos, unified_events, row_num=eid_to_row[ev["id"]], record=True, resolved_dates=ev_dates[pos])
        for s_ev in signing_checkpoints.get(pos, ()):
            s_proc = s_ev["process_id"]
            end_lo, end_hi, end_pt = state.live(s_proc)
            if (end_lo, end_hi, end_pt) != (0, 0, 0) or bool(state.open_units[s_proc]):
                open_names = ", ".join(sorted(state._who(u) for u in state.open_units[s_proc])) or "unnamed cohort members"
                state._flag(
                    "high", "block.live_after_signing",
                    f"Process {process_num_by_id[s_proc]} still has live rivals [{end_lo}, {end_hi if end_hi is not None else 'open'}] "
                    f"(point {end_pt if end_pt is not None else 'open'}) after signing {s_ev['id']} (#{eid_to_row[s_ev['id']]}); open units: {open_names}.",
                    ev=s_ev, row_num=eid_to_row[s_ev["id"]],
                )

    for proc in raw_processes:
        proc_id, pnum = proc["id"], process_num_by_id[proc["id"]]
        end_lo, end_hi, end_pt = state.live(proc_id)
        if proc_id not in state.closed_procs and ((end_lo, end_hi, end_pt) != (0, 0, 0) or bool(state.open_units[proc_id])):
            open_names = ", ".join(sorted(state._who(u) for u in state.open_units[proc_id])) or "unnamed cohort members"
            audit.add(
                "medium", "participation.open_at_end",
                f"Process {pnum} ends with live bounds [{end_lo}, {end_hi if end_hi is not None else 'open'}] (point {end_pt if end_pt is not None else 'open'}); open units: {open_names}.",
                process_id=proc_id, process=pnum,
            )

    return ParticipationResult(
        participation=state.participation, live_at=state.live_at, status_at=state.status_at,
        changed_eids=state.changed_eids, event_count_meta=state.event_count_meta, event_exit_meta=state.event_exit_meta,
        openings=state.openings, opening_reentries=state.opening_reentries,
        member_of_cohort=state.member_of_cohort, ancestors=state.ancestors, ancestors_at=state.ancestors_at,
        nda_singles=dict(state.nda_singles), nda_cohorts={k: dict(v) for k, v in state.nda_cohorts.items()},
        uncertain_nda_singles=dict(state.uncertain_nda_singles),
        uncertain_nda_cohorts={k: dict(v) for k, v in state.uncertain_nda_cohorts.items()},
    )


__all__ = [
    "AuditCollector", "CONTACT_EVENT_TYPES", "CohortState", "ENTRY_EVENT_TYPES",
    "OWN_ENTRY_CHANGES", "ParticipationResult", "ParticipationState",
    "collect_contact_only_cohorts", "count_bounds", "derive_participation",
    "event_when_display", "exact_count_cell", "iso_str", "live_of",
    "mmddyyyy", "shift_live_state", "synthesize_exits", "types_compatible",
]
