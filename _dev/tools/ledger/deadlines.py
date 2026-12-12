"""Link requests, revisions, responses and reached deadlines in filing order."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Callable

from . import spec


def link_parents(origins, process: str, child: str, parents: Collection[str]) -> None:
    """An unsplit group belongs to the union of its sources, not to each one."""
    group = frozenset(parents) - {child}
    if group:
        links = origins[(process, child)]
        links.add(group)
        if len(group) == 1:
            links.update(origins.get((process, next(iter(group))), ()))


def covered(groups: Collection[frozenset[str]], ids: Collection[str]) -> bool:
    return any(group.issubset(ids) for group in groups)


@dataclass(frozen=True)
class RoundAccess:
    """Eligibility at one point in the filing. Mere entry need not confer admission."""
    invited: frozenset[str] = frozenset()
    excluded: frozenset[str] = frozenset()
    outreach: bool = False
    restricted: bool = False

    def observe(self, event: dict[str, Any]) -> RoundAccess:
        et = event["event_type"]
        if et == "round_opened":
            return RoundAccess(
                frozenset(event.get("invited_ids", ())),
                frozenset(event.get("excluded_ids", ())),
                event["opening_trigger"] in {"competitive_outreach", "go_shop"},
                bool(event.get("invited_ids")) or event["opening_trigger"] in {
                    "stage_admission", "selective_request", "definitive_negotiation",
                },
            )
        if et in {"deadline_set", "deadline_revised"}:
            add = frozenset(event.get("recipient_party_ids", ()))
        elif et == "stage_admission" or (et == "nda_signed" and self.outreach):
            add = frozenset([event["party_id"]])
        elif et == "re_entered" or (et == "bid" and event.get("uninvited")):
            # Participation alone cannot place a bidder on a general request.
            absent = {event["party_id"], *event.get("count", {}).get("named_ids", ())} - self.invited
            return RoundAccess(self.invited, self.excluded | absent, self.outreach, self.restricted)
        elif et in spec.EXIT_EVENT_TYPES and "count" not in event:
            gone = {event["party_id"]}
            return RoundAccess(self.invited - gone, self.excluded | gone, self.outreach, self.restricted)
        else:
            return self
        return RoundAccess(self.invited | add, self.excluded - add, self.outreach, self.restricted)

    def admits(self, pid: str, origins: Collection[frozenset[str]], *, require_invitation: bool = False) -> bool:
        if pid in self.excluded:
            return False
        if pid in self.invited:
            return True
        return not covered(origins, self.excluded) and (
            not (self.restricted or require_invitation) or covered(origins, self.invited)
        )


@dataclass
class DeadlineScope:
    request_id: str
    recipient_ids: frozenset[str] | None
    start_index: int
    setting_index: int
    reached_index: int | None = None
    superseded: bool = False
    extension_ids: frozenset[str] | None = frozenset()
    access: RoundAccess = field(default_factory=RoundAccess)
    response_ids: set[str] = field(default_factory=set)
    late_bid_ids: set[str] = field(default_factory=set)
    added_at: dict[str, int] = field(default_factory=dict)

    @property
    def roster(self) -> frozenset[str] | None:
        """Known recipients by the cutoff. None means all eligible bidders."""
        return None if self.recipient_ids is None else self.recipient_ids.union(self.added_at)


def request_schedule(
    events: list[dict[str, Any]],
    *,
    error: Callable[[int, str, str], None] | None = None,
    warn: Callable[[int, str, str], None] | None = None,
) -> list[DeadlineScope]:
    """A new request never cancels another. Only a revision can replace its due date."""
    schedule: list[DeadlineScope] = []
    active: list[DeadlineScope] = []
    response_names: dict[str, set[frozenset[str]]] = {}
    origins: dict[tuple[str, str], set[frozenset[str]]] = defaultdict(set)
    stages: dict[str, RoundAccess] = defaultdict(RoundAccess)
    starts: dict[tuple[str, str], int] = {}

    def problem(index: int, code: str, message: str) -> None:
        if error:
            error(index, code, message)

    def same_stage(setting: dict[str, Any], event: dict[str, Any]) -> bool:
        return all(setting.get(k) == event.get(k) for k in ("process_id", "round_id", "stage"))

    def open_for(scope: DeadlineScope, event: dict[str, Any]) -> bool:
        setting = events[scope.setting_index]
        early, due = event.get("date") or event.get("date_from"), setting.get("due_date")
        return (scope.reached_index is None and same_stage(setting, event)
                and not (due and early and early > due))

    for i, ev in enumerate(events):
        et, eid = ev["event_type"], ev["id"]
        proc, pid = ev["process_id"], ev["party_id"]
        rid = ev.get("round_id", "")
        access = stages[rid] = stages[rid].observe(ev)
        request = ev.get("request_id")
        recipients = frozenset(ev["recipient_party_ids"]) if "recipient_party_ids" in ev else None
        if et == "deadline_set":
            new = DeadlineScope(eid, recipients, i, i)
            schedule.append(new)
            active.append(new)
            continue
        if et in {"deadline_revised", "deadline"}:
            prior = ev.get("prior_due_date") if et == "deadline_revised" else ev.get("date")
            matches = []
            for scope in active:
                setting = events[scope.setting_index]
                if request and scope.request_id != request:
                    continue
                if not same_stage(setting, ev):
                    continue
                if et == "deadline" and scope.reached_index is not None:
                    continue
                if prior and setting.get("due_date") and prior != setting["due_date"]:
                    continue
                matches.append(scope)
            if len(matches) != 1:
                problem(i, "deadline.request", "Link this event to one earlier deadline_set in the same stage with the correct due date.")
                continue
            scope = matches[0]
            setting = events[scope.setting_index]
            if et == "deadline_revised":
                inherit = recipients is None
                if inherit:
                    recipients = scope.roster
                # A selective extension leaves the old cutoff in force for the others.
                before_due = scope.reached_index is None
                old_due = setting.get("due_date") or prior
                if before_due and old_due and (ev.get("date") or ev.get("date_from") or "") > old_due:
                    problem(i, "deadline.missing_outcome", "Record the earlier deadline before a later extension.")
                if not before_due and events[scope.reached_index]["deadline_outcome"] not in {"extended", "extended_late_bid"}:
                    problem(i, "deadline.extension", "A later date for the same reached request needs an extension or an accepted late response.")
                subset = bool(recipients) and (scope.roster is None or not scope.roster <= recipients)
                scope.superseded = before_due and not subset
                scope.extension_ids = (scope.extension_ids or frozenset()) | recipients if recipients else None
                new = DeadlineScope(scope.request_id, recipients, scope.start_index if before_due else i, i)
                if inherit and scope.recipient_ids == frozenset():
                    new.recipient_ids = frozenset()
                    new.added_at = dict.fromkeys(scope.added_at, i)
                if before_due:
                    for ref in list(scope.response_ids):
                        if recipients is None or covered(response_names[ref], recipients):
                            new.response_ids.add(ref)
                            scope.response_ids.remove(ref)
                if not (before_due and subset):
                    active.remove(scope)
                active.append(new)
                schedule.append(new)
            else:
                scope.reached_index = i
                scope.access = access
                due = setting.get("due_date")
                if due and (ev.get("date_from", due) > due or ev.get("date_to", due) < due):
                    problem(i, "deadline.date", "The reached deadline excludes its stated due date.")
                last = ev.get("last_late_bid_date")
                if last and last < (due or ev.get("date") or ev.get("date_from") or ""):
                    problem(i, "deadline.late_date", "The last late response precedes its deadline.")
                if ev["deadline_outcome"] == "extended" and not scope.extension_ids:
                    # A later revision can narrow this to the actual recipients.
                    scope.extension_ids = None
            continue

        if et == "re_entered":
            for party in (pid, *ev.get("count", {}).get("named_ids", ())):
                starts[(proc, party)] = i
                origins.pop((proc, party), None)
        if et == "bidding_group_changed":
            group = ev["group_change"]
            for party in set(group["to_party_ids"]) - set(group["from_party_ids"]):
                starts[(proc, party)] = i
                origins.pop((proc, party), None)
                link_parents(origins, proc, party, group["from_party_ids"])
        if et in {"nda_signed", "stage_admission", "bid", "re_entered"}:
            if et == "re_entered" or ev.get("outside_cohorts"):
                origins.pop((proc, pid), None)
            link_parents(origins, proc, pid, ev.get("from_cohorts", ()))
            for member in ev.get("count", {}).get("named_ids", ()):
                link_parents(origins, proc, member, (pid,))
        if et == "stage_admission" and request:
            # A later delivery changes this request only, from this event on.
            matches = [s for s in active if s.request_id == request and open_for(s, ev)]
            if len(matches) != 1:
                problem(i, "deadline.admission", "Link the new recipient to one open request in this stage before its deadline.")
            else:
                matches[0].added_at[pid] = i
            continue
        if et != "bid":
            continue
        if not request and (ev.get("uninvited") or ev.get("unpriced_basis") == "condition_only"):
            continue

        names = {frozenset([name]) for name in (pid, *ev.get("count", {}).get("named_ids", ()))}
        names.update(origins.get((proc, pid), ()))
        response_names[eid] = names
        matches = []
        unlinked = None
        for scope in active:
            setting = events[scope.setting_index]
            if setting["process_id"] != proc or (request and scope.request_id != request):
                continue
            # Uninvited describes the open round. An earlier solicitation can
            # still receive a response that the target accepts for consideration.
            if ev.get("uninvited") and setting.get("round_id") == ev.get("round_id"):
                continue
            sent = scope.added_at.get(pid, scope.setting_index)
            if starts.get((proc, pid), 0) > sent:
                continue
            if scope.extension_ids and covered(names, scope.extension_ids):
                continue
            if scope.recipient_ids is None:
                roster = scope.access if scope.reached_index is not None else access
                if not roster.admits(pid, names):
                    continue
            elif (scope.recipient_ids or not request) and not covered(names, scope.roster):
                if warn and not unlinked and open_for(scope, ev):
                    unlinked = next((
                        row for row in events[sent + 1:i]
                        if row["event_type"] == "stage_admission" and row["party_id"] == pid
                        and same_stage(setting, row) and not row.get("request_id")
                    ), None)
                continue
            if scope.reached_index is None:
                if open_for(scope, ev):
                    matches.append(scope)
                continue
            reached = events[scope.reached_index]
            if reached["deadline_outcome"] != "extended_late_bid":
                continue
            # A later-round bid needs a direct link. Never infer acceptance from a sort date.
            if not request and not same_stage(setting, ev):
                continue
            if any(
                row["process_id"] == proc and (
                    covered(names, row.get("excluded_ids", ()))
                    or (row["event_type"] == "exclusivity_changed" and row["exclusivity_action"] == "granted"
                        and not covered(names, {row["party_id"]}))
                    or (row["event_type"] in spec.EXIT_EVENT_TYPES and row.get("inferred_basis") != "not_invited"
                        and (("count" not in row and row["party_id"] == pid)
                             or pid in row.get("count", {}).get("named_ids", ())))
                )
                for row in events[sent + 1:i]
            ):
                continue
            last = reached.get("last_late_bid_date")
            lower, upper = ev.get("date", ev.get("date_from")), ev.get("date", ev.get("date_to"))
            due = setting.get("due_date") or spec.exact_date(reached)
            if (last and lower and lower > last) or (due and upper and upper < due):
                continue
            if request or (last and upper and upper <= last):
                matches.append(scope)
        if len(matches) > 1:
            problem(i, "deadline.ambiguous_response", "More than one request applies. Give the deadline_set event ID in request_id.")
        elif matches:
            scope = matches[0]
            if scope.reached_index is None:
                scope.response_ids.add(eid)
            else:
                scope.late_bid_ids.add(eid)
        elif request:
            problem(i, "deadline.response", "The bid does not match the request, its recipients or the accepted response window.")
        elif warn and unlinked:
            warn(i, "deadline.unlinked_admission", f"Check whether the later admission at {unlinked['id']} included the bid request. If so, link that admission with request_id.")
    return schedule


def deadline_scopes(events: list[dict[str, Any]]) -> dict[str, DeadlineScope]:
    return {
        events[s.reached_index]["id"]: s
        for s in request_schedule(events)
        if s.reached_index is not None
    }
