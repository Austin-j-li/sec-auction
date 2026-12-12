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
                bool(event.get("invited_ids")),
            )
        if et in {"deadline_set", "deadline_revised"}:
            add = frozenset(event.get("recipient_party_ids", ()))
        elif et in {"stage_admission", "re_entered"} or (et == "nda_signed" and self.outreach):
            add = frozenset([event["party_id"]])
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


def request_schedule(
    events: list[dict[str, Any]],
    *,
    error: Callable[[int, str, str], None] | None = None,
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
                if recipients is None:
                    recipients = scope.recipient_ids
                # A selective extension leaves the old cutoff in force for the others.
                before_due = scope.reached_index is None
                old_due = setting.get("due_date") or prior
                if before_due and old_due and (ev.get("date") or ev.get("date_from") or "") > old_due:
                    problem(i, "deadline.missing_outcome", "Record the earlier deadline before a later extension.")
                if not before_due and events[scope.reached_index]["deadline_outcome"] not in {"extended", "extended_late_bid"}:
                    problem(i, "deadline.extension", "A later date for the same reached request needs an extension or an accepted late response.")
                subset = bool(recipients) and (scope.recipient_ids is None or not scope.recipient_ids <= recipients)
                scope.superseded = before_due and not subset
                scope.extension_ids = (scope.extension_ids or frozenset()) | recipients if recipients else None
                new = DeadlineScope(scope.request_id, recipients, scope.start_index if before_due else i, i)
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
        if et != "bid":
            continue
        if not request and (ev.get("uninvited") or ev.get("unpriced_basis") == "condition_only"):
            continue

        names = {frozenset([name]) for name in (pid, *ev.get("count", {}).get("named_ids", ()))}
        names.update(origins.get((proc, pid), ()))
        response_names[eid] = names
        matches = []
        for scope in active:
            setting = events[scope.setting_index]
            if setting["process_id"] != proc or (request and scope.request_id != request):
                continue
            # Uninvited describes the open round. An earlier solicitation can
            # still receive a response that the target accepts for consideration.
            if ev.get("uninvited") and setting.get("round_id") == ev.get("round_id"):
                continue
            if starts.get((proc, pid), 0) > scope.setting_index:
                continue
            if scope.extension_ids and covered(names, scope.extension_ids):
                continue
            if scope.recipient_ids is None:
                roster = scope.access if scope.reached_index is not None else access
                if not roster.admits(pid, names):
                    continue
            elif not covered(names, scope.recipient_ids):
                if scope.recipient_ids or not request:
                    continue
            if scope.reached_index is None:
                due = setting.get("due_date")
                earliest = ev.get("date") or ev.get("date_from")
                if same_stage(setting, ev) and not (due and earliest and earliest > due):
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
                for row in events[scope.setting_index + 1:i]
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
    return schedule


def deadline_scopes(events: list[dict[str, Any]]) -> dict[str, DeadlineScope]:
    return {
        events[s.reached_index]["id"]: s
        for s in request_schedule(events)
        if s.reached_index is not None
    }
