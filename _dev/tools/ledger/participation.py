"""Infer exits, then replay source and inferred events through one participation state.

A named bidder and a linked subset each draw from the live stock once. A
transfer changes identities, never the number of entrants or economic exits.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Callable

from . import spec
from .deadlines import (
    DeadlineScope, RoundAccess, covered, deadline_scopes, explicitly_excluded, link_parents, observe_entry,
)

Bounds = tuple[int, int | None, int | None]
_ZERO: Bounds = (0, 0, 0)
_ONE: Bounds = (1, 1, 1)


def _total(rows: list[Bounds]) -> Bounds:
    """Add independent counts. An open bound affects only that bound."""
    lo = sum(row[0] for row in rows)
    hi = None if any(row[1] is None for row in rows) else sum(row[1] for row in rows)
    pt = None if any(row[2] is None for row in rows) else sum(row[2] for row in rows)
    return lo, hi, pt


def _minus(stock: Bounds, removed: Bounds) -> Bounds:
    lo, hi, pt = stock
    n_lo, n_hi, n_pt = removed
    return (
        0 if n_hi is None else max(0, lo - n_hi),
        None if hi is None else max(0, hi - n_lo),
        None if pt is None or n_pt is None else max(0, pt - n_pt),
    )


def _loss(count: Bounds) -> tuple[int | None, int, int | None]:
    lo, hi, pt = count
    return None if hi is None else -hi, -lo, None if pt is None else -pt


def _joint_count(parts: list[Bounds], stock: Bounds) -> Bounds:
    """A subset and its remainder share a total. Their ranges are dependent."""
    lo, hi, pt = _total(parts)
    lo = max(lo, stock[0])
    if stock[1] is not None:
        hi = stock[1] if hi is None else min(hi, stock[1])
    if hi is not None and hi < lo:
        return _total(parts)  # A conflicting count is flagged at its debit.
    if lo == hi:
        return lo, hi, lo
    if pt is None:
        pt = stock[2]
    if pt is not None and (pt < lo or (hi is not None and pt > hi)):
        pt = None
    return lo, hi, pt


ENTRY_EVENT_TYPES = frozenset({"nda_signed", "bid", "stage_admission"})
CONTACT_EVENT_TYPES = frozenset({"contact", "bidder_interest", "target_interest"})
OWN_ENTRY_CHANGES = frozenset({"entry", "re-entry", "entry (late contact)"})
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
    """Gross count bounds ``(lo, hi, point, kind)`` from typed Layer-1 ``count``."""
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
@dataclass(eq=False)
class Population:
    """Joint bounds shared by the disjoint pieces of one population."""
    remaining: Bounds


@dataclass
class CohortState:
    cohort_id: str
    bidder_type: str
    entry_pos: int
    remaining: Bounds
    population: Population
    named_ids: set[str]
    already_counted_ids: set[str] = field(default_factory=set)
    # A residual pool retains its source IDs without allocating unknown shares.
    source_ids: frozenset[str] = frozenset()
    emerged: set[str] = field(default_factory=set)
    remainder_closed: bool = False

    def has_remaining(self) -> bool:
        return not self.remainder_closed and self.remaining[1] != 0

    def unnamed_capacity_hi(self, status: dict[tuple[str, str], str], proc_id: str) -> int | None:
        hi = self.remaining[1]
        if hi is None:
            return None
        pending = sum(status.get((proc_id, x)) != "live" for x in self.named_ids - self.emerged)
        return max(0, hi - pending)


@dataclass
class ParticipationResult:
    participation: list[dict[str, Any]]
    live_at: dict[str, tuple[int, int | None, int | None]]
    status_at: dict[str, str | None]
    changed_eids: set[str]
    event_count_meta: dict[str, tuple[int | None, int | None, int | None, int | None, str]]
    event_exit_meta: dict[str, dict[str, Any]]
    openings: dict[tuple[str, str], dict[str, Any]]
    admitted_at: dict[tuple[str, str], Bounds]
    member_of_cohort: dict[tuple[str, str], str]
    eligible_at: dict[str, bool]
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
        self.awaiting_detail: set[tuple[str, str]] = set()
        self.open_units: dict[str, set[str]] = defaultdict(set)
        self.open_cohorts: dict[str, dict[str, CohortState]] = defaultdict(dict)
        self.uncertain_cohort_hi: dict[str, dict[str, int | None]] = defaultdict(dict)
        self.member_of_cohort: dict[tuple[str, str], str] = {}
        self.origins: dict[tuple[str, str], set[frozenset[str]]] = defaultdict(set)
        self.access: dict[str, RoundAccess] = defaultdict(RoundAccess)
        self.request_round: dict[str, str] = {}
        self.eligible_at: dict[str, bool] = {}
        self.ancestors_at: dict[str, frozenset[str]] = {}
        self.closed_procs: set[str] = set()
        self.proc_has_prior_nda_or_bid: set[str] = set()

        # NDA screen state (computed inline to prevent double-subtraction under count.named_ids)
        self.nda_singles: dict[str, set[str]] = defaultdict(set)
        self.nda_cohorts: dict[str, dict[str, tuple[int, int | None, int | None]]] = defaultdict(dict)
        self.uncertain_nda_singles: dict[str, set[str]] = defaultdict(set)
        self.uncertain_nda_cohorts: dict[str, dict[str, int | None]] = defaultdict(dict)
        self.nda_cohort_members: dict[str, set[str]] = defaultdict(set)

        self.openings: dict[tuple[str, str], dict[str, Any]] = {}
        self.opened_on: dict[str, tuple[tuple[str, str], int, str, str]] = {}
        self.admissions: dict[tuple[str, str], dict[str, tuple[Bounds, set[str]]]] = {}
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
            "source_event_id": str(ev.get("_source_event_id") or ""),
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

    def _link_ancestor(self, proc_id: str, child: str, parents: str | Collection[str]) -> None:
        link_parents(self.origins, proc_id, child, [parents] if isinstance(parents, str) else parents)

    def ancestors_of(self, proc_id: str, pid: str) -> set[str]:
        return {a for group in self.origins.get((proc_id, pid), ()) for a in group}

    def covered_by(self, proc_id: str, pid: str, ids: Collection[str]) -> bool:
        return covered(self.origins.get((proc_id, pid), ()), ids)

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
        pieces: dict[Population, list[Bounds]] = defaultdict(list)
        for c in self.open_cohorts[proc_id].values():
            if c.has_remaining():
                pieces[c.population].append(c.remaining)
        for population, parts in pieces.items():
            lo, hi, pt = _joint_count(parts, population.remaining)
            s["lo"] += lo
            if hi is None:
                s["hi_open"].add(population)
            else:
                s["hi"] += hi
            if pt is None:
                s["point_open"].add(population)
            else:
                s["point"] += pt
        for cid, u_hi in self.uncertain_cohort_hi[proc_id].items():
            if u_hi is None:
                s["hi_open"].add(cid)
            else:
                s["hi"] += u_hi
        return s

    def live(self, proc_id: str) -> tuple[int, int | None, int | None]:
        return live_of(self.recount(proc_id))

    def _open_cohort(
        self, proc_id: str, cid: str, btype: str, pos: int, added: Bounds,
        named_ids: set[str], already_counted_ids: set[str], *, source_ids: frozenset[str] = frozenset(),
        population: Population | None = None,
    ) -> CohortState:
        self.status[(proc_id, cid)] = "live"
        self.open_units[proc_id].add(cid)
        cohort = CohortState(cid, btype or "unknown", pos, added, population or Population(added), named_ids, already_counted_ids, source_ids)
        self.open_cohorts[proc_id][cid] = cohort
        if not cohort.has_remaining():
            self._close_cohort(proc_id, cid)
        return cohort

    def _close_cohort(self, proc_id: str, cid: str, *, pooled: bool = False) -> None:
        c = self.open_cohorts[proc_id].get(cid)
        if c is None or c.remainder_closed:
            return
        c.remainder_closed = True
        self.status[(proc_id, cid)] = "exited"
        self.open_units[proc_id].discard(cid)
        if pooled:
            return  # These names still belong to the combined population.
        for named_id in c.named_ids - c.emerged:
            if self.status.get((proc_id, named_id)) is None:
                self.status[(proc_id, named_id)] = "exited"
                self._link_ancestor(proc_id, named_id, cid)

    def _sources(self, proc_id: str, ids: Collection[str]) -> list[CohortState]:
        """Find the remaining source stock, including sources already pooled."""
        return [
            c for c in self.open_cohorts[proc_id].values()
            if c.has_remaining() and (c.cohort_id in ids or not c.source_ids.isdisjoint(ids))
        ]

    def _pool(self, proc_id: str, sources: list[CohortState]) -> CohortState:
        if len(sources) == 1:
            return sources[0]
        roots = frozenset().union(*(c.source_ids or {c.cohort_id} for c in sources))
        cid = "pool:" + "+".join(sorted(roots))
        types = {c.bidder_type for c in sources}
        btype = types.pop() if len(types) == 1 else "unknown"
        name = "Remaining bidders from " + ", ".join(sorted(roots))
        self.party_by_id[cid] = {"id": cid, "name": name, "role": "cohort", "bidder_type": btype}
        self.party_names[cid] = name
        pending, counted = set(), set()
        populations = {c.population for c in sources}
        combined = Population(_total([p.remaining for p in populations]))
        for c in self.open_cohorts[proc_id].values():
            if c.population in populations:
                c.population = combined
        for c in sources:
            pending.update(c.named_ids - c.emerged)
            counted.update(c.already_counted_ids | c.emerged)
            self._close_cohort(proc_id, c.cohort_id, pooled=True)
        self._link_ancestor(proc_id, cid, roots)
        pool = self._open_cohort(
            proc_id, cid, btype, min(c.entry_pos for c in sources),
            _total([c.remaining for c in sources]), pending - counted, counted, source_ids=roots, population=combined,
        )
        self._constrain_pieces(proc_id, combined)
        return pool

    def _constrain_pieces(self, proc: str, population: Population) -> None:
        """Each piece must fit alongside the other live pieces of the same population."""
        live = [c for c in self.open_cohorts[proc].values() if c.population is population and c.has_remaining()]
        for c in live:
            other = _total([p.remaining for p in live if p is not c])
            c.remaining = _joint_count([c.remaining], _minus(population.remaining, other))
            if not c.has_remaining():
                self._close_cohort(proc, c.cohort_id)

    def _separate_sources(self, proc: str, ev: dict[str, Any]) -> None:
        """Later evidence about one source can narrow an earlier unsplit total."""
        groups = self.open_cohorts[proc]
        direct = {ev["party_id"], *ev.get("invited_ids", ()), *ev.get("excluded_ids", ()),
                  *ev.get("recipient_party_ids", ()), *ev.get("group_change", {}).get("from_party_ids", ())}
        linked = set(ev.get("from_cohorts", ()))
        for pool in groups.values():
            roots = pool.source_ids
            if not roots or not pool.has_remaining():
                continue
            if roots.isdisjoint(direct) and (roots.isdisjoint(linked) or roots <= linked):
                continue
            self._close_cohort(proc, pool.cohort_id, pooled=True)
            for cid in sorted(roots):
                source = groups[cid]
                # We know only the original capacity of each source. The
                # unallocated portion of the loss could come from any of them.
                source.remaining = (0, source.remaining[1], None)
                source.named_ids &= pool.named_ids - pool.emerged
                source.remainder_closed = False
                self.status[proc, cid] = "live"
                self.open_units[proc].add(cid)
            self._constrain_pieces(proc, pool.population)

    def _debit(
        self, proc_id: str, cohort: CohortState, count: Bounds, ev: dict[str, Any], row_num: int | None,
        *, keep: Bounds | None = None, transfer: bool = False,
    ) -> None:
        """Debit a transfer, a named emergence or an exit once, from its own stock."""
        capacity = cohort.remaining[1]
        total_hi = cohort.population.remaining[1]
        if total_hi is not None:
            capacity = total_hi if capacity is None else min(capacity, total_hi)
        if capacity is not None and count[0] > capacity:
            self._flag(
                "high", "block.cohort_overcount",
                f"{self._who(cohort.cohort_id)} has at most {capacity} units left, but {ev['id']} uses {count[0]}.",
                ev=ev, row_num=row_num,
            )
        if not transfer:
            cohort.population.remaining = _minus(cohort.population.remaining, count)
        cohort.remaining = keep if keep is not None else _minus(cohort.remaining, count)
        if not cohort.has_remaining():
            self._close_cohort(proc_id, cohort.cohort_id)
        if not transfer:
            self._constrain_pieces(proc_id, cohort.population)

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
        direct = self._sources(proc_id, from_cohorts)
        derived = [
            c for c in self.open_cohorts[proc_id].values()
            if c.has_remaining() and not c.source_ids
            and not self.ancestors_of(proc_id, c.cohort_id).isdisjoint(from_cohorts)
        ]
        for c in direct + derived:
            if pid in c.named_ids - c.emerged:
                return c
        for candidates in (direct, derived):
            eligible = [
                c for c in candidates if pid not in c.already_counted_ids | c.emerged
                and types_compatible(bidder_type, c.bidder_type)
                and c.unnamed_capacity_hi(self.status, proc_id) != 0
            ]
            if eligible:
                return self._pool(proc_id, eligible)
        return None

    def _find_cohort_for_unentered(
        self, proc_id: str, pid: str, bidder_type: str, *, from_cohorts: Collection[str] = (),
    ) -> CohortState | None:
        # An unlinked refusal after contact alone is not an exit from a random pool.
        direct = next(
            (c for c in self.open_cohorts[proc_id].values() if c.has_remaining() and pid in c.named_ids - c.emerged),
            None,
        )
        if direct is not None:
            return direct
        if from_cohorts:
            return self._match_from_cohorts_single(proc_id, pid, bidder_type, list(from_cohorts))
        return None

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
            if c.has_remaining() and pid in c.named_ids - c.emerged:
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
        return ("entry (late contact)", None) if has_late_contact else ("entry (presumed cohort member)", self._pool(proc_id, eligible).cohort_id)

    def _emerge_from_cohort(
        self, proc_id: str, pid: str, cohort: CohortState, ev: dict[str, Any], row_num: int | None,
    ) -> None:
        cohort.emerged.add(pid)
        self.member_of_cohort[(proc_id, pid)] = cohort.cohort_id
        self._link_ancestor(proc_id, pid, cohort.cohort_id)
        self._debit(proc_id, cohort, _ONE, ev, row_num)

    def _live_members(self, proc: str, cohort: CohortState) -> set[str]:
        """Named members still in this cohort's spell, counted separately from its remainder."""
        return {
            member for member in (cohort.already_counted_ids | cohort.emerged) & self.live_single[proc]
            if self.covered_by(proc, member, {cohort.cohort_id})
        }

    def _admit(self, key: tuple[str, str], pid: str, ev: dict[str, Any] | None = None) -> None:
        """Count invitations separately from live but uninvited participants."""
        admitted = self.admissions[key]
        proc_id = key[0]
        if ev is None and self.status.get((proc_id, pid)) in (None, "exited"):
            # Outreach is not admission. Fill this invitation only after an entry.
            admitted[pid] = (_ZERO, set())
            return
        if self.party_by_id.get(pid, {}).get("role") != "cohort":
            if not self.covered_by(proc_id, pid, admitted.keys()) and not any(pid in m for _, m in admitted.values()):
                admitted[pid] = (_ONE, {pid})
            return
        if ev is not None:
            if self.covered_by(proc_id, pid, admitted.keys()):
                return
            cnt = ev.get("count") or {}
            lo, hi, pt, _ = count_bounds(cnt)
            members = set(cnt.get("named_ids") or ())
            total = (max(lo or 0, len(members)), hi, pt)
        else:
            cohort = self.open_cohorts[proc_id].get(pid)
            if not cohort:
                return
            visible = self._live_members(proc_id, cohort)
            n = len(visible)
            members = visible | (cohort.named_ids - cohort.emerged)
            total = _total([cohort.remaining if cohort.has_remaining() else _ZERO, (n, n, n)])
        admitted[pid] = (total, members)

    def admitted_at(self) -> dict[tuple[str, str], Bounds]:
        out = {}
        for key, groups in self.admissions.items():
            counts, seen = [], set()
            for total, members in groups.values():
                n = len(seen & members)
                counts.append(_minus(total, (n, n, n)))
                seen.update(members)
            out[key] = _total(counts)
        return out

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
                or any(fc in self.nda_cohorts[proc_id] for fc in set(from_cohorts) | self.ancestors_of(proc_id, pid))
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
                self.ancestors_at[eid] = frozenset(self.ancestors_of(proc_id, pid))
            return

        self._separate_sources(proc_id, ev)
        for individual, links in ev.get("_identified", {}).items():
            if self.status.get((proc_id, individual)) is not None:
                continue
            btype = self.party_by_id[individual].get("bidder_type") or "unknown"
            source = self._match_from_cohorts_single(proc_id, individual, btype, list(links))
            if source is not None:
                self._emerge_from_cohort(proc_id, individual, source, ev, row_num)
                self.status[(proc_id, individual)] = "live"
                self.live_single[proc_id].add(individual)
                self.awaiting_detail.add((proc_id, individual))
                self.open_units[proc_id].add(individual)
        for links in ev.get("_pools", ()):
            sources = self._sources(proc_id, links)
            if len(sources) > 1:
                self._pool(proc_id, sources)

        # Process markers close the target process cleanly.
        if et in spec.PROCESS_MARKER_EVENT_TYPES:
            target_proc = proc_id if et == "process_terminated" else self.process_id_by_num.get(pnum - 1)
            if target_proc is not None and target_proc not in self.closed_procs:
                self.closed_procs.add(target_proc)
                before = self.live(target_proc)
                self.uncertain_cohort_hi[target_proc].clear()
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
                        delta=_loss(before),
                        live_now=(0, 0, 0), note=f"closes process {t_pnum}{restart_txt}; live before: {before}",
                    )
            if record:
                self.live_at[eid], self.status_at[eid] = self.live(proc_id), self.status.get((proc_id, pid))
            return

        if record and et == "deadline_set":
            self.request_round[eid] = rid
        if record and rid:
            self.access[rid] = self.access[rid].observe(ev, self.origins)
            if et in {"deadline_set", "deadline_revised"} and (proc_id, rid) in self.admissions:
                for invited in ev.get("recipient_party_ids", ()):
                    if invited not in self.admissions[(proc_id, rid)]:
                        self._admit((proc_id, rid), invited)

        if et == "round_opened":
            if record:
                self.openings[(proc_id, rid)] = self.recount(proc_id)
                if rid in self.round_by_id:
                    self.opened_on[proc_id] = ((proc_id, rid), int(self.round_by_id[rid]["round_num"]), spec.exact_date(ev), eid)
                self.admissions[(proc_id, rid)] = {}
                invitees = ev.get("invited_ids", ())
                if not invitees and self.access[rid].outreach:
                    invitees = [
                        unit for unit, _ in self.live_units_for_triggers(proc_id)
                        if self.access[rid].admits(unit, self.origins.get((proc_id, unit), ()))
                    ]
                for invited in invitees:
                    self._admit((proc_id, rid), invited)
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
        if et == "re_entered":
            self.origins.pop((proc_id, pid), None)
            self.awaiting_detail.discard((proc_id, pid))
        self._link_ancestor(proc_id, pid, from_cohorts)
        if is_cohort and et in ENTRY_EVENT_TYPES | {"re_entered"}:
            for member in (ev.get("count") or {}).get("named_ids") or ():
                key = (proc_id, member)
                if et == "re_entered" and self.status.get(key) == "exited":
                    self.status.pop(key)
                    self.origins.pop(key, None)
                    self.member_of_cohort.pop(key, None)
                    self.awaiting_detail.discard(key)
                if self.status.get(key) != "exited":
                    self._link_ancestor(proc_id, member, pid)

        count_obj = ev.get("count") if is_cohort else None
        lo, hi, pt, c_kind = count_bounds(count_obj)
        prior = self.status.get((proc_id, pid))
        names = set((count_obj or {}).get("named_ids") or ())
        fully_named = bool(names) and hi == len(names)
        live_members = set()
        if is_cohort and et in ENTRY_EVENT_TYPES and pid in self.open_cohorts[proc_id]:
            live_members = self._live_members(proc_id, self.open_cohorts[proc_id][pid])
            if prior == "exited" and live_members and names <= live_members:
                # The remainder can be empty while known members still participate.
                prior = "live"
        change = ""
        delta: tuple[int | None, int | None, int | None] | None = None
        extra_exit: dict[str, Any] = {}
        state_before = self.recount(proc_id)
        live_before = live_of(state_before)

        # ---- Entries & Re-entries ----
        if et in ENTRY_EVENT_TYPES or et == "re_entered":
            if et == "re_entered":
                if prior != "exited":
                    self._flag("high", "block.reentry_without_exit", f"Re-entry for {self._who(pid)} without a prior exit in process {pnum}.", ev=ev, row_num=row_num)
                if is_cohort:
                    net, pending, prior_live = self._split_named_overlap(
                        proc_id, pid, lo, hi, pt, count_obj, live_only=True, ev=ev, row_num=row_num,
                    )
                    change, delta = "re-entry", net
                    self._open_cohort(proc_id, pid, btype_raw, pos, net, pending, prior_live)
                else:
                    member = self._find_cohort_for_unentered(proc_id, pid, btype_raw, from_cohorts=from_cohorts)
                    if member is not None:
                        self._emerge_from_cohort(proc_id, pid, member, ev, row_num)
                        change, delta = "re-entry (cohort member)", _ZERO
                    else:
                        change, delta = "re-entry", _ONE
                        self.member_of_cohort.pop((proc_id, pid), None)
                    self.status[(proc_id, pid)] = "live"
                    self.open_units[proc_id].add(pid)
                    self.live_single[proc_id].add(pid)
            elif prior in ("live", "won"):
                if (proc_id, pid) in self.awaiting_detail:
                    self.awaiting_detail.remove((proc_id, pid))
                    change, delta = "entry (cohort member)", _ZERO
                if is_cohort and pid in self.open_cohorts[proc_id]:
                    c = self.open_cohorts[proc_id][pid]
                    named = set((count_obj or {}).get("named_ids") or ())
                    c.named_ids.update(x for x in named if self.status.get((proc_id, x)) is None)
                    net_min = max(0, (lo or 0) - len(live_members | (named & self.live_single[proc_id])))
                    if et != "nda_signed" and c.remaining[1] is not None and net_min > c.remaining[1]:
                        self._flag("high", "block.cohort_overcount", f"{self._who(pid)} reports {net_min} units from at most {c.remaining[1]} still in the cohort.", ev=ev, row_num=row_num)
            elif prior == "exited":
                if et == "bid" and ev.get("uninvited") and not ev.get("request_id"):
                    self._flag("medium", "participation.bid_after_exit", f"Uninvited offer from excluded {self._who(pid)} in process {pnum}. The bidder stays out.", ev=ev, row_num=row_num)
                elif et == "bid":
                    self._flag("high", "block.bid_after_exit", f"Bid from excluded {self._who(pid)} in process {pnum} without re-entry.", ev=ev, row_num=row_num)
                else:
                    self._flag("medium", "participation.activity_after_exit", f"{et} for excluded {self._who(pid)} without re-entry in process {pnum}.", ev=ev, row_num=row_num)
            elif (proc_id, pid) in self.scope_uncertain:
                change, delta = "entry (scope uncertain)", (0, hi, 0)
                self.status[(proc_id, pid)] = "live"
                self.open_units[proc_id].add(pid)
                if is_cohort:
                    self.uncertain_cohort_hi[proc_id][pid] = hi
                else:
                    self.live_single[proc_id].add(pid)
            elif is_cohort:
                net, pending, counted = self._split_named_overlap(
                    proc_id, pid, lo, hi, pt, count_obj, live_only=False, ev=ev, row_num=row_num,
                )
                sources = self._sources(proc_id, from_cohorts)
                if sources:
                    # The step is a transfer. Its source loses exactly what the step gains.
                    source = self._pool(proc_id, sources)
                    source.named_ids.difference_update(pending)
                    source.already_counted_ids.update(pending)
                    self._debit(proc_id, source, net, ev, row_num, transfer=True)
                    change, delta = "entry (from cohorts)", _ZERO
                else:
                    if net[0] and any((proc_id, c) not in self.contact_only_cohorts for c in from_cohorts):
                        self._flag("high", "block.cohort_overcount", f"{self._who(pid)} draws {net[0]} units from closed cohorts {from_cohorts}.", ev=ev, row_num=row_num)
                    if et == "bid" and not from_cohorts and self.has_open_cohort(proc_id):
                        self._flag("high", "cohort.unlinked_bid_cohort", f"Check whether {self._who(pid)} belongs to an open cohort in process {pnum}.", ev=ev, row_num=row_num)
                    change, delta = "entry", net
                self._open_cohort(
                    proc_id, pid, btype_raw, pos, net, pending, counted,
                    population=source.population if sources else None,
                )
                if c_kind == "range":
                    self._flag("medium", "count.range_cohort", f"Cohort {self._who(pid)} entered with range [{lo}, {hi}].", ev=ev, row_num=row_num)
            else:
                label, matched = self._classify_single_entry_cohort(
                    ev, pos, events, proc_id=proc_id, pid=pid, bidder_type=btype_raw or "unknown", from_cohorts=from_cohorts,
                )
                if matched is not None:
                    self._emerge_from_cohort(proc_id, pid, self.open_cohorts[proc_id][matched], ev, row_num)
                    change, delta = label, _ZERO
                    if label == "entry (presumed cohort member)":
                        self._flag("medium", "cohort.presumed_member", f"{self._who(pid)} entered after {self._who(matched)} without a source link. The count includes this bidder in that cohort.", ev=ev, row_num=row_num)
                elif label == "entry (late contact)":
                    change, delta = label, _ONE
                    self._flag("medium", "cohort.late_contact_entrant", f"{self._who(pid)} had a separate later contact and no cohort link. Counted as a new entrant.", ev=ev, row_num=row_num)
                else:
                    if label == "entry (from_cohort_closed)":
                        self._flag("high", "block.cohort_overcount", f"{self._who(pid)} claims an unavailable slot in {from_cohorts!r} in process {pnum}.", ev=ev, row_num=row_num)
                    change, delta = "entry", _ONE
                self.status[(proc_id, pid)] = "live"
                self.open_units[proc_id].add(pid)
                self.live_single[proc_id].add(pid)

            if et == "nda_signed":
                self._track_nda(proc_id, pid, is_cohort, lo, hi, pt, count_obj, from_cohorts)

        # ---- Exits & Whole-Company Signing ----
        elif et in spec.EXIT_EVENT_TYPES or (et == "merger_agreement_signed" and ev.get("partial_signing") is not True):
            signing = et == "merger_agreement_signed"
            member = (
                self._find_cohort_for_unentered(proc_id, pid, btype_raw or "unknown", from_cohorts=from_cohorts)
                if prior is None and not is_cohort else None
            )
            sources = self._sources(proc_id, from_cohorts) if is_cohort and prior is None else []
            if signing and prior is None and member is None:
                code = "block.signing_no_entry" if proc_id in self.proc_has_prior_nda_or_bid else "participation.signing_no_entry"
                self._flag("high", code, f"Signing acquirer {self._who(pid)} has no recorded entry in process {pnum}.", ev=ev, row_num=row_num)

            if fully_named and not signing:
                # Separate rows (reported or expanded below) carry all units.
                lo, hi, pt = _ZERO
            elif prior in ("exited", "won"):
                self._flag("high", "block.duplicate_exit", f"Second exit or signing for {self._who(pid)} without re-entry in process {pnum}.", ev=ev, row_num=row_num)
            elif is_cohort and (pid in self.open_cohorts[proc_id] or sources):
                c = self._pool(proc_id, sources) if sources else self.open_cohorts[proc_id][pid]
                if c_kind == "cohort_remainder":
                    lo, hi, pt = c.remaining
                    change = "exit (cohort remainder)"
                    self._debit(proc_id, c, c.remaining, ev, row_num, keep=_ZERO)
                else:
                    lo, hi, pt, c_kind, n_named = _exit_count_bounds(count_obj)
                    pt = ev.get("_count_point", pt)
                    raw_hi = count_bounds(count_obj)[1]
                    if raw_hi is not None and raw_hi < n_named:
                        self._flag("high", "block.cohort_overcount", f"Gross exit of {raw_hi} names {n_named} individuals.", ev=ev, row_num=row_num)
                    if live_before[1] is not None and (lo or 0) > live_before[1]:
                        self._flag("high", "block.participation_underflow", f"Exit of {lo} exceeds at most {live_before[1]} live bidders.", ev=ev, row_num=row_num)
                    change = "exit (from cohorts)" if sources else "exit"
                    self._debit(proc_id, c, (lo or 0, hi, pt), ev, row_num, keep=ev.get("_survivor_bounds"))
                if pid != c.cohort_id:
                    self.status[(proc_id, pid)] = "exited"
                delta = _loss((lo or 0, hi, pt))
            elif prior is None and member is None:
                if not signing:
                    self._flag("high", "block.exit_no_entry", f"{self._who(pid)} has no recorded entry or supported cohort membership in process {pnum}.", ev=ev, row_num=row_num)
                change = "win (no recorded entry)" if signing else "exit (no recorded entry)"
                self.status[(proc_id, pid)] = "won" if signing else "exited"
            else:
                change = "win" if signing else "exit"
                delta = _loss((lo or 0, hi, pt))
                self.status[(proc_id, pid)] = "won" if signing else "exited"
                self.open_units[proc_id].discard(pid)
                self.live_single[proc_id].discard(pid)
                if member is not None:
                    self._emerge_from_cohort(proc_id, pid, member, ev, row_num)

            if et in spec.EXIT_EVENT_TYPES and record:
                actor = spec.EXIT_ACTOR_BY_EVENT_TYPE[et]
                is_inf = ev.get("inferred") is True
                exit_reason_code = str(ev.get("exit_reason") or "not_stated")
                if exit_reason_code in {"would_not_improve", "value_at_earlier_offer", "value_below_earlier_offer"}:
                    self._flag(
                        "medium", "exit.valuation",
                        "Check who ended talks first. A refusal to raise a standing bid keeps it live. "
                        "For a departure, compare the valuation with the bidder’s own earlier offer. "
                        "A forecast of the target’s reaction alone cannot establish a target cut.",
                        ev=ev, row_num=row_num,
                    )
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
                            self._emerge_from_cohort(proc_id, fid, matched_c, ev, row_num)
                            live_sources.append(fid)

            for fid in from_ids:
                if fid in to_ids:
                    continue
                if fid in self.open_cohorts[proc_id] and not self.open_cohorts[proc_id][fid].remainder_closed:
                    source = self.open_cohorts[proc_id][fid]
                    self._debit(proc_id, source, source.remaining, ev, row_num, keep=_ZERO)
                else:
                    self.status[(proc_id, fid)] = "exited"
                    self.open_units[proc_id].discard(fid)
                    self.live_single[proc_id].discard(fid)

            for tid in to_ids:
                if tid not in from_ids and self.status.get((proc_id, tid)) != "live":
                    self.origins.pop((proc_id, tid), None)
                    self.member_of_cohort.pop((proc_id, tid), None)
                    self.awaiting_detail.discard((proc_id, tid))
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

        if delta is not None:
            state_after = self.recount(proc_id)
            opening_info = self.opened_on.get(proc_id)
            if opening_info is not None and self._at_opening(et, rval, opening_info[1]) and (
                ev.get("_source_event_id") == opening_info[3]
                or (opening_info[2] and (
                    spec.exact_date(ev) == opening_info[2] or (
                        ev.get("inferred_basis") == "not_invited" and ev.get("date_to") == opening_info[2]
                    )
                ))
            ):
                shift_live_state(self.openings[opening_info[0]], state_before, state_after)

        key = (proc_id, rid)
        earlier_request = et == "bid" and self.request_round.get(ev.get("request_id"), rid) != rid
        eligible = self.access[rid].admits(
            pid, self.origins.get((proc_id, pid), ()), require_invitation=earlier_request or et == "re_entered"
        )
        if et == "bid":
            self.eligible_at[eid] = eligible and not ev.get("uninvited")
        if key in self.admissions:
            invited = self.admissions[key].get(pid)
            if (
                et == "stage_admission" or (eligible and not ev.get("uninvited") and (
                    change in OWN_ENTRY_CHANGES or (et == "nda_signed" and self.access[rid].outreach)
                ))
                or (invited and invited[0] == _ZERO and (et in ENTRY_EVENT_TYPES or change == "win (no recorded entry)"))
            ):
                self._admit(key, pid, ev)

        if et in _PARTICIPATION_COUNT_EVENTS or (et == "merger_agreement_signed" and ev.get("partial_signing") is not True):
            ex_c = (lo if (lo is not None and hi is not None and lo == hi) else None) if et == "bidding_group_changed" else (1 if et == "merger_agreement_signed" else exact_count_cell(count_obj, lo=lo, hi=hi))
            self.event_count_meta[eid] = (ex_c, lo, hi, pt, c_kind)
        elif is_cohort and count_obj is not None:
            self.event_count_meta[eid] = (exact_count_cell(count_obj, lo=lo, hi=hi), lo, hi, pt, c_kind)

        live_now = self.live(proc_id)
        self.live_at[eid], self.status_at[eid] = live_now, self.status.get((proc_id, pid))
        if is_cohort and et in ENTRY_EVENT_TYPES and (
            prior == "live" or (fully_named and names <= self.live_single[proc_id])
        ):
            self.status_at[eid] = "live"
        self.ancestors_at[eid] = frozenset(self.ancestors_of(proc_id, pid))
        if change:
            self.changed_eids.add(eid)
            self._record_row(ev, row_num, dates, btype_excel=btype_excel, change=change, count_kind=c_kind, counts=(lo, hi, pt), delta=delta, live_now=live_now, exit_meta=extra_exit)


# ---------------------------------------------------------------------------
# Stage 1 helpers: spell-bounded read-only lookahead & bid consideration
# ---------------------------------------------------------------------------
def _bid_names(ev: dict[str, Any], pid: str) -> bool:
    return ev["party_id"] == pid or pid in ((ev.get("count") or {}).get("named_ids") or ())


def _reported_exit(row: dict[str, Any]) -> bool:
    """Distinguish a reported exit from an inferred or generated one."""
    return (
        row["event_type"] in spec.EXIT_EVENT_TYPES
        and not row.get("inferred") and not row.get("_synthetic")
    )


def _prev_round_for_opening(proc_id: str, round_num: int, rounds_by_proc_num: dict[tuple[str, int], str]) -> tuple[str | None, str | None]:
    if round_num <= 1:
        return None, "pre"
    prev_rid = rounds_by_proc_num.get((proc_id, round_num - 1))
    return (prev_rid, None) if prev_rid is not None else (None, "pre")


def _supports_trigger(trigger: dict[str, Any], row: dict[str, Any]) -> bool:
    """A shared sort date is not evidence that two events took place together."""
    if row.get("_source_event_id") == trigger["id"]:
        return True
    day = spec.exact_date(trigger)
    if day and day == spec.exact_date(row):
        return True
    if not row.get("inferred"):
        return False
    bases = {
        "round_opened": {"not_invited"},
        "exclusivity_changed": {"rival_exclusivity"},
        "deadline": {"missed_deadline", "cohort_non_submitter"},
        "merger_agreement_signed": {"open_at_signing"},
    }
    return (
        row.get("inferred_basis") in bases.get(trigger["event_type"], ())
        and bool(day) and row.get("date_to") == day
    )


def _net_step(ev: dict[str, Any], state: ParticipationState) -> Bounds:
    """Return the part of a gross step still represented by anonymous slots."""
    count = ev.get("count")
    lo, hi, pt, _ = count_bounds(count)
    names = set((count or {}).get("named_ids") or ())
    n = sum(state.status.get((ev["process_id"], member)) is not None for member in names)
    return _minus((max(lo or 0, len(names)), hi, pt), (n, n, n))


def _largest(rows: list[Bounds]) -> Bounds:
    """Repeated offers by the same group do not create additional respondents."""
    lo = max((row[0] for row in rows), default=0)
    hi = None if any(row[1] is None for row in rows) else max((row[1] for row in rows), default=0)
    pt = None if any(row[2] is None for row in rows) else max((row[2] for row in rows), default=0)
    return lo, hi, pt


def _exit_count(stock: Bounds, keep: Bounds) -> dict[str, Any] | None:
    if keep == _ZERO:
        return {"kind": "cohort_remainder"}
    lo, hi, _ = _minus(stock, keep)
    if hi == 0 or keep[1] is None:
        return None
    if hi is None:
        return {"kind": "at_least", "n": lo}
    return {"kind": "exact", "n": lo} if lo == hi else {"kind": "range", "lo": lo, "hi": hi}


def _index_members(
    events: list[dict[str, Any]], i: int, state: ParticipationState,
    indices: list[int], scope: DeadlineScope | None,
    selections: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Expose already-counted members at a decision, before inferring who left.

    Only use a name actually linked to the cohort. A late response preserves
    that member at the deadline without keeping the whole residual alive.
    The replay uses these recorded links and needs no lookahead.
    """
    ev = events[i]
    proc = ev["process_id"]
    if "_identified" in ev or "_pools" in ev or not state.has_open_cohort(proc):
        return ev
    pools = set()
    # A gross group departure can cover a named person who never appears
    # individually. Separate that person only when the evidence requires it.
    pending = {
        name: (c.cohort_id,) for c in state.open_cohorts[proc].values() if c.has_remaining()
        for name in sorted(c.named_ids - c.emerged) if state.status.get((proc, name)) is None
    }

    required = {ev["party_id"], *ev.get("invited_ids", ()), *ev.get("excluded_ids", ())}
    if scope:
        required.update(scope.roster or ())
    members = {p: links for p, links in pending.items() if p in required}
    gross_exits = set()
    stopped: set[str] = set()
    stage = ev.get("round_id")
    next_stage = None
    for j in indices:
        if j <= i:
            continue
        other = events[j]
        et, pid = other["event_type"], other["party_id"]
        if et in spec.PROCESS_MARKER_EVENT_TYPES or (et == "merger_agreement_signed" and not other.get("partial_signing")):
            break
        if et == "re_entered" or other.get("outside_cohorts"):
            stopped.add(pid)
            stopped.update(other.get("count", {}).get("named_ids", ()))
        for member in (*other.get("invited_ids", ()), *other.get("excluded_ids", ()),
                       *other.get("recipient_party_ids", ()), *other.get("group_change", {}).get("from_party_ids", ())):
            if member in pending and member not in stopped:
                members.setdefault(member, pending[member])
        if et == "bidding_group_changed":
            stopped.update(other.get("group_change", {}).get("from_party_ids", ()))
        if et == "round_opened":
            if not next_stage:
                next_stage = other["round_id"]
            stopped.update(other.get("excluded_ids", ()))
        if et == "exclusivity_changed" and other.get("exclusivity_action") == "granted":
            break
        if pid in stopped or other.get("_synthetic"):
            continue
        parents = tuple(sorted(other.get("from_cohorts") or ()))
        if not stopped.isdisjoint(parents):
            continue  # A later return cannot identify members of an earlier spell.
        if state.party_by_id.get(pid, {}).get("role") == "cohort":
            rid = other.get("round_id")
            admitted = et == "stage_admission" and (
                rid == stage or (scope and rid == next_stage and pid in selections.get(rid, {}))
            )
            reported = et in spec.EXIT_EVENT_TYPES and (
                _supports_trigger(ev, other) or (scope and rid == stage)
                or (ev["event_type"] in {"round_opened", "exclusivity_changed"} and _reported_exit(other))
            )
            if admitted or reported or (scope and other["id"] in scope.late_bid_ids):
                if len(parents) > 1 and state.status.get((proc, pid)) is None:
                    pools.add(parents)
                links = parents or (pid,)
                if reported and other.get("count", {}).get("kind") != "cohort_remainder":
                    gross_exits.update(c.cohort_id for c in state._sources(proc, links))
                if state._sources(proc, links):
                    for name in other.get("count", {}).get("named_ids", ()):
                        if name not in stopped and state.status.get((proc, name)) is None:
                            members.setdefault(name, links)
            continue
        if state.status.get((proc, pid)) is not None:
            continue
        if et in ENTRY_EVENT_TYPES | spec.EXIT_EVENT_TYPES:
            links = parents or pending.get(pid)
            if links and state._sources(proc, links):
                members.setdefault(pid, links)
        if et in spec.EXIT_EVENT_TYPES:
            stopped.add(pid)
    for name, links in pending.items():
        if links[0] not in gross_exits:
            members.setdefault(name, links)
    if not members and not pools:
        return ev
    return {**ev, "_identified": members, "_pools": sorted(pools)}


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
    exit_status: dict[str, str | None] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[int, str, dict[str, Any]]], dict[str, str]]:
    """Close silent participations in event order, bounded by each participation spell."""
    scopes = deadline_scopes(events)
    linked = {eid: s for s in scopes.values() for eid in s.response_ids | s.late_bid_ids}
    accepted_late = {eid for s in scopes.values() for eid in s.late_bid_ids}
    by_proc: dict[str, list[int]] = defaultdict(list)
    existing = set()
    starts: dict[tuple[str, str], int] = {}
    openings = {ev["round_id"]: ev for ev in events if ev["event_type"] == "round_opened"}
    selections: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for i, ev in enumerate(events):
        by_proc[ev["process_id"]].append(i)
        if ev["event_type"] == "stage_admission" and "count" in ev:
            opening = openings.get(ev.get("round_id"))
            # One late admission does not prove that unrelated parties were cut.
            if opening and (
                ev["party_id"] in opening.get("invited_ids", ())
                or (opening.get("opening_trigger") == "stage_admission" and _supports_trigger(opening, ev))
            ):
                selections[ev["round_id"]].setdefault(ev["party_id"], ev)
        if ev.get("_synthetic"):
            existing.add((ev.get("_source_event_id"), ev["party_id"]))

    state = ParticipationState(
        deal_slug=deal_slug, party_by_id=party_by_id, party_names=party_names,
        process_num_by_id=process_num_by_id, process_id_by_num=process_id_by_num,
        round_by_id=round_by_id, scope_uncertain=scope_uncertain,
        contact_only_cohorts=collect_contact_only_cohorts(events, party_by_id),
    )
    superseded: set[int] = set()
    superseded_eid_map: dict[str, str] = {}
    undo_records: list[tuple[int, str, dict[str, Any]]] = []
    unified: list[dict[str, Any]] = []
    auto_seq = 0

    def emit(ev: dict[str, Any]) -> None:
        nonlocal auto_seq
        if ev.get("_synthetic") and not ev.get("id"):
            auto_seq += 1
            ev["id"] = f"auto_{auto_seq}"
            sup = ev.pop("_superseded_ai_idx", None)
            if sup is not None:
                superseded.add(sup)
                superseded_eid_map[events[sup]["id"]] = ev["id"]
        unified.append(ev)
        state.apply(ev, len(unified) - 1, unified)
        if exit_status is not None and ev["event_type"] in spec.EXIT_EVENT_TYPES:
            exit_status[ev["id"]] = state.status.get((ev["process_id"], ev["party_id"]))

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
            ai_date = str(ai_ev.get("date") or ai_ev.get("when") or "later")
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
            if ai_ev["party_id"] == pid or is_cohort:
                synth["_superseded_event_id"] = ai_ev["id"]
                synth["_superseded_ai_idx"] = ai_idx
        pool = state.open_cohorts[proc_id].get(pid)
        if is_cohort and pool and pool.source_ids:
            synth["from_cohorts"] = sorted(pool.source_ids)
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

    def matches(proc: str, pid: str, ids: set[str] | frozenset[str] | None) -> bool:
        if ids is None or pid in ids:
            return True
        return state.covered_by(proc, pid, ids)

    def invited_at(opening: dict[str, Any], pid: str) -> bool:
        invited = set(opening.get("invited_ids", ()))
        steps = selections.get(opening["round_id"], {})
        if pid in invited or any(_bid_names(row, pid) for row in steps.values()):
            return True
        # A selective admission of a subset supersedes the parent invitation.
        parents = {x for row in steps.values() for x in row.get("from_cohorts", ())}
        return matches(opening["process_id"], pid, invited - parents - steps.keys())

    def locks_out(row: dict[str, Any], pid: str) -> bool:
        proc = row["process_id"]
        if row["event_type"] == "round_opened":
            return explicitly_excluded(row, pid, state.origins.get((proc, pid), ()))
        return (row["event_type"] == "exclusivity_changed" and row.get("exclusivity_action") == "granted"
                and not matches(proc, pid, {row["party_id"]}))

    def later(i: int, pid: str) -> list[int]:
        """Later facts in this spell. Never borrow evidence from a return."""
        proc = events[i]["process_id"]
        rows = []
        locked = False
        for j in by_proc[proc]:
            if j <= i or j in superseded:
                continue
            row = events[j]
            who, et = row["party_id"], row["event_type"]
            if et in spec.PROCESS_MARKER_EVENT_TYPES or (et == "re_entered" and _bid_names(row, pid)):
                break
            if et == "bidding_group_changed":
                group = row["group_change"]
                if pid in group["from_party_ids"] and pid not in group["to_party_ids"]:
                    break
            if et == "merger_agreement_signed" and not row.get("partial_signing"):
                if not locked and who == pid:
                    rows.append(j)
                break
            if locks_out(row, pid):
                if locked:
                    break
                # A later report may explain this cut. No subsequent bid or
                # invitation can carry participation through the cut.
                locked = True
                rows.append(j)
                continue
            if locked and et not in spec.EXIT_EVENT_TYPES:
                continue
            rows.append(j)
            if et in spec.EXIT_EVENT_TYPES and row.get("inferred_basis") != "not_invited" and (
                (who == pid and "count" not in row) or pid in row.get("count", {}).get("named_ids", ())
            ):
                break
        return rows

    def considered(j: int, pid: str, following: list[int]) -> bool:
        """A target response or a subsequent recorded exit can refute a silent exit."""
        bid = events[j]
        if bid["id"] in accepted_late:
            return True
        if bid.get("uninvited"):
            return False
        for k in following:
            if k <= j:
                continue
            row = events[k]
            et, p = row["event_type"], row["party_id"]
            if locks_out(row, pid):
                return et == "round_opened"  # Explicit cut following an invited response.
            if et == "round_opened" and invited_at(row, pid):
                return True
            if pid in row.get("recipient_party_ids", ()) and et in {"differential_info", "deadline_set", "deadline_revised"}:
                return True
            if p != pid and not (et in spec.EXIT_EVENT_TYPES and _bid_names(row, pid)):
                continue
            if et == "other_material_event" and row.get("material_kind") == "admission_refused":
                return False
            if et in {"stage_admission", "target_interest"} or (et == "merger_agreement_signed" and not row.get("partial_signing")):
                return True
            if et == "exclusivity_changed" and row.get("exclusivity_action") in {"granted", "extended"}:
                return True
            if et == "other_material_event" and row.get("material_kind") in {"price_feedback", "target_requirement", "preferred_bidder"}:
                return True
            if (
                et == "bid" and not row.get("uninvited")
                and not row.get("alternative_to") and row.get("unpriced_basis") != "condition_only"
            ):
                # A second invited communication is evidence of continued dealings.
                return True
            if et in spec.EXIT_EVENT_TYPES:
                return not row.get("_synthetic") and et != "not_selected_at_signing"
        return False

    def answered(i: int, pid: str, j: int, scope: DeadlineScope) -> bool:
        bid = events[j]
        if bid["id"] not in scope.response_ids | scope.late_bid_ids | scope.prior_responses:
            return False
        proc = events[i]["process_id"]
        start = max(scope.start_index, starts.get((proc, pid), 0), starts.get((proc, bid["party_id"]), 0))
        return j >= start and _bid_names(bid, pid)

    def continuation(i: int, pid: str, after: list[int], scope: DeadlineScope | None) -> tuple[bool, dict[str, Any] | None]:
        trigger = events[i]
        proc = trigger["process_id"]
        if scope:
            if matches(proc, pid, scope.extension_ids):
                return True, None
            if any(answered(i, pid, j, scope) for j in by_proc[proc] if j < i):
                return True, None
        first_stage = True
        for j in after:
            row = events[j]
            et, other = row["event_type"], row["party_id"]
            if locks_out(row, pid):
                break
            if et == "round_opened":
                if first_stage and scope and invited_at(row, pid):
                    return True, None
                first_stage = False
            if first_stage:
                if et == "stage_admission" and _bid_names(row, pid):
                    return True, None
                if et == "deadline_set" or (not scope and et == "deadline_revised"):
                    if matches(proc, pid, set(row.get("recipient_party_ids", ()))):
                        return True, None
                if other == pid and et == "exclusivity_changed" and row.get("exclusivity_action") in {"granted", "extended"}:
                    return True, None
                if scope and trigger.get("deadline_outcome") in {"passed_without_action", "extended_late_bid"} and (
                    (et == "differential_info" and pid in row.get("recipient_party_ids", ()))
                    or (other == pid and et == "other_material_event" and row.get("material_kind") in {"price_feedback", "target_requirement", "preferred_bidder"})
                ):
                    return True, None
            if et != "bid" or not _bid_names(row, pid):
                continue
            if row.get("unpriced_basis") == "condition_only" and row["id"] not in linked:
                continue
            if scope:
                if answered(i, pid, j, scope):
                    return True, row
                if row.get("request_id") not in (None, scope.request_id) or (
                    row["id"] in linked and linked[row["id"]] is not scope
                ):
                    continue
            if considered(j, pid, after):
                return True, row
        return False, None

    def record_undo(i: int, pid: str, basis: str, evidence: dict[str, Any] | None) -> None:
        trigger = events[i]
        info = {"proc_id": trigger["process_id"], "party_id": pid, "trigger": trigger}
        if evidence:
            info["later_bid" if evidence["event_type"] == "bid" else "later_exit"] = evidence
        undo_records.append((i, basis, info))

    def cancel_inference(i: int, ev: dict[str, Any]) -> bool:
        """An inferred omission cannot overrule a documented invitation, response or exit."""
        pid, proc = ev["party_id"], ev["process_id"]
        if (
            ev.get("_synthetic") or not ev.get("inferred") or ev.get("inferred_basis") != "not_invited"
            or ("count" in ev and ev["count"]["kind"] != "cohort_remainder")
        ):
            return False
        for j in reversed(by_proc[proc]):
            if j >= i:
                continue
            row = events[j]
            if row["event_type"] == "re_entered" and _bid_names(row, pid):
                break
            if _reported_exit(row) and _bid_names(row, pid) and not state.is_live(proc, pid):
                return True
            if locks_out(row, pid):
                break
            if row["event_type"] != "round_opened":
                continue
            if invited_at(row, pid):
                return True
            after = later(i, pid)
            report = covering_exit(pid, state.open_cohorts[proc].get(pid), after)
            if report and _reported_exit(report[1]):
                return True
            between = [k for k in later(j, pid) if k < i]
            keep, bid = continuation(j, pid, between + after, None)
            if keep:
                record_undo(j, pid, "not_invited", bid)
                return True
            return False
        return False

    def draws_from(c: CohortState, row: dict[str, Any]) -> bool:
        """A new alias can describe part of this stock, even on its exit row."""
        proc, other = row["process_id"], row["party_id"]
        return other == c.cohort_id or (
            party_by_id.get(other, {}).get("role") == "cohort"
            and state.status.get((proc, other)) is None
            and c in state._sources(proc, row.get("from_cohorts", ()))
        )

    def covering_exit(
        pid: str, c: CohortState | None, after: list[int],
    ) -> tuple[int, dict[str, Any]] | None:
        """Prefer a direct report over a redundant inferred omission."""
        inferred = None
        for j in after:
            row = events[j]
            if row["event_type"] not in spec.EXIT_EVENT_TYPES:
                continue
            if not (_bid_names(row, pid) or (c and draws_from(c, row))):
                continue
            if c:
                lo, _, _, kind, _ = _exit_count_bounds(row.get("count"))
                if kind != "cohort_remainder" and (c.remaining[1] is None or (lo or 0) < c.remaining[1]):
                    continue
            if row.get("inferred_basis") == "not_invited" and not row.get("_synthetic"):
                inferred = j, row
                continue
            return j, row
        return inferred

    def cohort_keep(
        i: int, c: CohortState, after: list[int], basis: str, scope: DeadlineScope | None,
    ) -> Bounds:
        """Reserve separate exits, responses and later steps of the same bidders."""
        ev = events[i]
        pid, proc = c.cohort_id, ev["process_id"]
        pending = c.named_ids - c.emerged
        reserved = pending & {ev["party_id"]} if basis == "open_at_signing" else set()
        responses: dict[str, list[Bounds]] = defaultdict(list)
        admissions: dict[str, list[Bounds]] = defaultdict(list)
        reported: list[Bounds] = []
        cuts: list[Bounds] = []
        departed: dict[str, Bounds] = defaultdict(lambda: _ZERO)
        if scope:
            for j in by_proc[proc]:
                if j >= i:
                    break
                row = events[j]
                if row["party_id"] == pid and answered(i, pid, j, scope):
                    responses[pid].append(_net_step(row, state))

        can_advance = basis in {"not_invited", "cohort_non_submitter"} and not locks_out(ev, pid)
        next_opening = None
        for j in after:
            row = events[j]
            et, other = row["event_type"], row["party_id"]
            if et == "round_opened":
                if scope and next_opening:
                    break
                next_opening = row
                continue
            preserve = basis == "not_invited" and can_advance and _reported_exit(row)
            if et in spec.EXIT_EVENT_TYPES and pending and (preserve or _supports_trigger(ev, row)):
                reserved.update(pending & {other, *row.get("count", {}).get("named_ids", ())})
            if et in spec.EXIT_EVENT_TYPES and draws_from(c, row):
                if row.get("_source_event_id") == ev["id"]:
                    continue
                if scope:
                    if row.get("round_id") != ev.get("round_id"):
                        continue
                    if et == "withdrew" and responses and not _supports_trigger(ev, row):
                        continue
                elif not preserve and not _supports_trigger(ev, row):
                    continue
                lo, hi, pt, kind, _ = _exit_count_bounds(row.get("count"))
                if kind == "cohort_remainder":
                    return c.remaining
                amount = (lo or 0, hi, pt)
                if preserve and row.get("round_id") in {ev.get("round_id"), (next_opening or {}).get("round_id")}:
                    # Those leaving the opened round occupied seats already
                    # reserved at admission. Consecutive departures accumulate.
                    departed[other] = _total([departed[other], amount])
                    admissions[other].append(departed[other])
                else:
                    destination = cuts if et not in spec.BIDDER_EXIT_EVENT_TYPES else reported
                    destination.append(amount)
                continue
            if et == "deadline_set" and not next_opening and can_advance:
                if matches(proc, pid, set(row.get("recipient_party_ids", ()))):
                    return c.remaining
            late = scope and row["id"] in scope.late_bid_ids
            admitted = et == "stage_admission" and can_advance and (
                row.get("round_id") == ev.get("round_id")
                or (next_opening and row is selections.get(next_opening["round_id"], {}).get(other))
            )
            if not (late or admitted):
                continue
            if draws_from(c, row):
                step = _net_step(row, state)
                if late:
                    responses[other].append(step)
                else:
                    admissions[other].append(_total([departed[other], step]))

        invited = next_opening if scope else ev if basis == "not_invited" else None
        if can_advance and invited and invited_at(invited, pid) and not admissions and not responses:
            return c.remaining
        # Admissions and target cuts are later observations of respondents,
        # not extra bids. Reported non-submitters remain until their own rows.
        answered_count = _total([_largest(rows) for rows in responses.values()])
        advanced = _total([_largest(rows) for rows in admissions.values()] + cuts)
        n = len(reserved)
        keep = _total([_largest([answered_count, advanced]), *reported, (n, n, n)])
        if c.remaining[1] is not None:
            keep = _joint_count([keep], (0, c.remaining[1], None))
        return keep

    def infer(i: int, ev: dict[str, Any], basis: str, scope: DeadlineScope | None = None) -> None:
        proc, rid, stage = ev["process_id"], ev.get("round_id"), ev.get("stage")
        invited = set(ev.get("invited_ids", ()))
        if basis == "not_invited":
            rid, stage = _prev_round_for_opening(proc, ev["round_num"], rounds_by_proc_num)
        for pid, group in state.live_units_for_triggers(proc):
            if (ev["id"], pid) in existing or not state.is_live(proc, pid):
                continue
            why = "cohort_non_submitter" if group and scope else basis
            c = state.open_cohorts[proc].get(pid) if group else None
            explicit = basis == "not_invited" and locks_out(ev, pid)
            if scope:
                names = {frozenset([pid]), *state.origins.get((proc, pid), ())}
                if scope.extension_ids is None or not scope.includes(pid, names, starts.get((proc, pid), 0), events):
                    continue
            elif basis == "not_invited" and not explicit:
                if invited_at(ev, pid):
                    # A counted admission may narrow a parent invitation.
                    steps = selections.get(ev["round_id"], {})
                    if not group or not any(draws_from(c, step) for step in steps.values()):
                        continue
                if not invited:
                    # Without a list, a counted admission establishes a cut
                    # only within the linked source population.
                    steps = selections.get(ev["round_id"], {})
                    parents = {x for row in steps.values() for x in row.get("from_cohorts", ())}
                    if not matches(proc, pid, parents | steps.keys()):
                        continue
            elif basis in {"rival_exclusivity", "open_at_signing"} and matches(proc, pid, {ev["party_id"]}):
                continue
            after = later(i, pid)
            if c and (explicit or basis == "rival_exclusivity"):
                # A later report explains only its share of a locked-out group.
                # Debit that share at the cut, then close any unexplained remainder.
                for j in after:
                    row = events[j]
                    if not _reported_exit(row) or not draws_from(c, row):
                        continue
                    if row["event_type"] == "dropped_by_target" and _supports_trigger(ev, row):
                        continue
                    emit(_make_synth(
                        proc_id=proc, pid=pid, is_cohort=True, exit_et="dropped_by_target",
                        basis=why, trig_ev=ev, exit_rid=rid, exit_stage=stage,
                        ai_exit_info=(j, row), count_override=row["count"],
                    ))
                if not c.has_remaining():
                    continue
                after = [j for j in after if j not in superseded]
            ai_info = covering_exit(pid, c, after)
            if ai_info:
                row = ai_info[1]
                if basis == "not_invited" and not explicit and any(
                    locks_out(events[j], pid) for j in after if j < ai_info[0]
                ):
                    # Let the actual lockout retain the reason and source.
                    continue
                if scope or basis == "open_at_signing" or (
                    row["event_type"] == "dropped_by_target" and _supports_trigger(ev, row)
                ):
                    continue
                # The roster identifies who advanced. An omitted bidder can
                # still leave the earlier round on its own reported date.
                if basis == "not_invited" and not explicit and _reported_exit(row):
                    if not invited_at(ev, pid):
                        record_undo(i, pid, why, row)
                    continue

            count = hold = None
            if c is not None:
                hold = cohort_keep(i, c, after, why, scope)
                count = _exit_count(c.remaining, hold)
                if count is None:
                    continue
                if count["kind"] != "cohort_remainder":
                    ai_info = None
            elif (scope or basis == "not_invited") and not explicit:
                keep, bid = continuation(i, pid, after, scope)
                if keep:
                    if bid or not scope or not any(answered(i, pid, j, scope) for j in by_proc[proc] if j < i):
                        record_undo(i, pid, why, bid)
                    continue
            synth = _make_synth(
                proc_id=proc, pid=pid, is_cohort=group, exit_et=spec.INFERRED_BASIS_TO_EVENT_TYPE[why],
                basis=why, trig_ev=ev, exit_rid=rid, exit_stage=stage,
                ai_exit_info=ai_info, count_override=count,
            )
            if c and hold is not None and count and count["kind"] != "cohort_remainder":
                # The stock immediately after the trigger still includes later
                # reported exits. Their own rows will deduct them exactly once.
                synth["_survivor_bounds"] = hold
                synth["_count_point"] = _minus(c.remaining, hold)[2]
            emit(synth)

    def expand_names(i: int, ev: dict[str, Any]) -> None:
        proc = ev["process_id"]
        for name in sorted(set(ev.get("count", {}).get("named_ids", ()))):
            if state.status.get((proc, name)) in ("exited", "won") or (ev["id"], name) in existing:
                continue
            if any(
                events[j]["party_id"] == name and events[j]["event_type"] in spec.EXIT_EVENT_TYPES
                and (
                    _supports_trigger(ev, events[j]) or (
                        events[j]["event_type"] == ev["event_type"] and events[j].get("round_id") == ev.get("round_id")
                        and (not spec.exact_date(ev) or not spec.exact_date(events[j]))
                    )
                ) for j in later(i, name)
            ):
                continue
            individual = {
                k: ev[k] for k in ("process_id", "event_type", "round_id", "stage", "date", "when", "date_from", "date_to",
                                      "exit_reason", "inferred", "inferred_basis", "quote", "page", "also_pages") if k in ev
            }
            individual.update({
                "id": "", "party_id": name,
                "note": f"Named member of the gross exit in {ev['id']}.",
                "_synthetic": True, "_exit_source": "layer3_auto", "_source_event_id": ev["id"],
            })
            if state.status.get((proc, name)) is None:
                individual["from_cohorts"] = ev.get("from_cohorts") or [ev["party_id"]]
            emit(individual)

    for i, ev in enumerate(events):
        if i in superseded or cancel_inference(i, ev):
            continue
        proc, pid, et = ev["process_id"], ev["party_id"], ev["event_type"]
        scope = scopes.get(ev["id"])
        opening = et == "round_opened" and (
            ev.get("invited_ids") or ev.get("excluded_ids") or selections.get(ev["round_id"])
        )
        lock = et == "exclusivity_changed" and ev.get("exclusivity_action") == "granted"
        signing = et == "merger_agreement_signed" and not ev.get("partial_signing")
        if scope or opening or lock:
            ev = _index_members(events, i, state, by_proc[proc], scope, selections)
        if signing:
            infer(i, ev, "open_at_signing")
        emit(ev)
        observe_entry(starts, ev, i)
        if et in spec.EXIT_EVENT_TYPES and "count" in ev:
            expand_names(i, ev)
        if opening:
            infer(i, ev, "not_invited")
        elif lock:
            infer(i, ev, "rival_exclusivity")
        elif scope:
            infer(i, ev, "missed_deadline", scope)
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
            s_proc = s_ev["process_id"]
            chk = s_pos
            for k in range(s_pos + 1, len(unified_events)):
                ev_k = unified_events[k]
                if ev_k["process_id"] != s_proc:
                    continue
                if ev_k.get("stage") == "post" or not _supports_trigger(s_ev, ev_k):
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
        openings=state.openings, admitted_at=state.admitted_at(),
        member_of_cohort=state.member_of_cohort, ancestors_at=state.ancestors_at,
        eligible_at=state.eligible_at,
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
