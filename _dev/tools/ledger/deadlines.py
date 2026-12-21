"""Link requests, revisions, responses and reached deadlines in filing order."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field, replace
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


def link_group_member(
    origins,
    process: str,
    party: str,
    change: dict[str, Any],
    prior_origins: dict[str, set[frozenset[str]]] | None = None,
) -> None:
    for source in change["from_party_ids"]:
        link_parents(origins, process, party, (source,))
    if change["action"] == "split":
        # Returning partners may reuse pre-merger IDs. Neither speaks for the other
        # after the split, even when one keeps the bidding group's name.
        key = (process, party)
        own = {ancestor for group in (prior_origins or {}).get(party, ()) for ancestor in group}
        siblings = set(change["to_party_ids"]) - {party}
        sibling_ancestors = {
            ancestor
            for sibling in siblings
            for group in (prior_origins or {}).get(sibling, ())
            for ancestor in group
        }
        drop = set(change["to_party_ids"]) | (sibling_ancestors - own)
        origins[key] = {group for group in origins[key] if group.isdisjoint(drop)}
    elif change["action"] == "member_left" and any(
        frozenset([party]) in origins.get((process, source), ())
        for source in change["from_party_ids"]
    ):
        key = (process, party)
        own = (prior_origins or {}).get(party, set())
        from_set = set(change["from_party_ids"])
        kept: set[frozenset[str]] = set()
        for group in origins[key]:
            if group in own:
                kept.add(group)
            elif len(group) == 1:
                ancestor = next(iter(group))
                if ancestor in from_set or frozenset([party]) in origins.get((process, ancestor), ()):
                    kept.add(group)
        origins[key] = kept


def covered(groups: Collection[frozenset[str]], ids: Collection[str]) -> bool:
    return any(group.issubset(ids) for group in groups)


def explicitly_excluded(opening: dict[str, Any], pid: str, origins: Collection[frozenset[str]]) -> bool:
    """A direct decision about a bidder takes precedence over its parent's roster."""
    excluded = opening.get("excluded_ids", ())
    return pid in excluded or (pid not in opening.get("invited_ids", ()) and covered(origins, excluded))


@dataclass(frozen=True)
class RoundAccess:
    """Eligibility at one point in the filing. Mere entry need not confer admission."""
    invited: frozenset[str] = frozenset()
    excluded: frozenset[str] = frozenset()
    outreach: bool = False
    restricted: bool = False
    lapsed: frozenset[str] = frozenset()
    counted_exits: frozenset[str] = frozenset()

    def observe(
        self, event: dict[str, Any],
        origins: dict[tuple[str, str], set[frozenset[str]]] | None = None,
    ) -> RoundAccess:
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
        elif (et == "re_entered" and event["party_id"] not in self.counted_exits) or (
            et == "bid" and event.get("uninvited")
        ):
            # Participation alone cannot place a bidder on a general request.
            absent = {event["party_id"], *event.get("count", {}).get("named_ids", ())} - self.invited
            return replace(self, lapsed=self.lapsed | absent)
        elif et in spec.EXIT_EVENT_TYPES or et == "re_entered":
            # A numbered exit can leave some members live. A return confirms
            # that the old spell ended, without revoking a subgroup's rights.
            count = event.get("count")
            gone = set((count or {}).get("named_ids", ()))
            retained = set()
            closed = count and (et == "re_entered" or count["kind"] == "cohort_remainder")
            exits = self.counted_exits
            if not count or closed:
                gone.add(event["party_id"])
            else:
                exits = exits | {event["party_id"]}
            if closed:
                # Only members already separated from the remainder inherit
                # this invitation. Do not invite a later return by the same ID.
                retained = {
                    name for (proc, name), links in (origins or {}).items()
                    if proc == event["process_id"] and covered(links, {event["party_id"]})
                    and self.admits(name, links, require_invitation=True)
                }
            return replace(self, invited=(self.invited | retained) - gone, lapsed=self.lapsed | gone,
                           counted_exits=exits - gone)
        else:
            return self
        return replace(self, invited=self.invited | add, excluded=self.excluded - add,
                       lapsed=self.lapsed - add, counted_exits=self.counted_exits - add)

    def admits(self, pid: str, origins: Collection[frozenset[str]], *, require_invitation: bool = False) -> bool:
        if pid in self.excluded or pid in self.lapsed:
            return False
        if pid in self.invited:
            return True
        if covered(origins, self.excluded):
            return False
        return covered(origins, self.invited) or not (
            self.restricted or require_invitation or covered(origins, self.lapsed)
        )


def observe_entry(starts: dict[tuple[str, str], int], event: dict[str, Any], index: int) -> None:
    """Discovery of an existing member is different from entry after a request."""
    proc, pid, kind = event["process_id"], event["party_id"], event["event_type"]
    if kind == "bidding_group_changed":
        group = event["group_change"]
        # A newly formed unit can respond on behalf of a solicited constituent.
        since = min((starts.get((proc, p), index) for p in group["from_party_ids"]), default=index)
        for name in group["to_party_ids"]:
            starts[proc, name] = since
    elif kind in {"nda_signed", "bid", "stage_admission", "re_entered"}:
        sources = event.get("from_cohorts", ())
        since = max((starts.get((proc, p), index) for p in sources), default=index)
        if kind == "re_entered":
            starts[proc, pid] = index
        elif event.get("outside_cohorts"):
            starts.setdefault((proc, pid), index)
        else:
            starts.setdefault((proc, pid), since)
        for name in event.get("count", {}).get("named_ids", ()):
            if kind == "re_entered":
                starts[proc, name] = index
            else:
                starts.setdefault((proc, name), starts[proc, pid])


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
    # When a group separates, retain delivery of the earlier joint letter only.
    split_at: dict[str, int] = field(default_factory=dict)
    # Already counted at a reached cutoff. Satisfy the extension without
    # reclassifying the response as a second bid in the deadline table.
    prior_responses: set[str] = field(default_factory=set)

    def includes(
        self, pid: str, names: Collection[frozenset[str]], starts: dict[tuple[str, str], int],
        events: list[dict[str, Any]], *, linked: bool = False, before: int | None = None,
    ) -> bool:
        proc = events[self.start_index]["process_id"]
        start = starts.get((proc, pid), 0)
        if self.extension_ids and covered(names, self.extension_ids):
            return False
        limit = len(events) if before is None else before
        if start <= self.split_at.get(pid, -1) < limit:
            return True
        if any(start <= sent < limit and covered(names, {party}) for party, sent in self.added_at.items()):
            return True
        # An unnamed member of pooled groups received the request if every
        # possible group received it, even when their letters went out separately.
        if self.added_at and not (start > self.start_index and events[start]["event_type"] == "re_entered"):
            for group in names:
                if len(group) > 1 and not group.isdisjoint(self.added_at) and all(
                    (proc, member) in starts and self.includes(member, (frozenset([member]),), starts, events, before=before)
                    for member in group
                ):
                    return True
        if self.recipient_ids is None:
            return start <= self.start_index and self.access.admits(pid, names)
        # Direct delivery can precede the first NDA or bid. An old notice
        # cannot follow a bidder into a fresh spell without another delivery.
        if start > self.start_index and events[start]["event_type"] == "re_entered":
            return False
        if not self.recipient_ids:
            return linked  # An explicit response can identify an otherwise unknown recipient.
        return pid in self.recipient_ids or (start <= self.setting_index and covered(names, self.recipient_ids))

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
    stages: dict[tuple[str, str | None, str | None], RoundAccess] = defaultdict(RoundAccess)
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
        stage = proc, ev.get("round_id"), ev.get("stage")
        access = stages[stage] = stages[stage].observe(ev, origins)
        observe_entry(starts, ev, i)
        request = ev.get("request_id")
        recipients = frozenset(ev["recipient_party_ids"]) if "recipient_party_ids" in ev else None
        if et == "deadline_set":
            new = DeadlineScope(eid, recipients, i, i, access=access)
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
            if et == "deadline" and len(matches) > 1:
                # Only an unambiguous match can settle one selective extension.
                lower, upper = ev.get("date_from"), ev.get("date_to")
                matches = [s for s in matches if not (due := events[s.setting_index].get("due_date"))
                           or ((not lower or lower <= due) and (not upper or due <= upper))]
                if label := ev.get("when"):
                    same_label = [s for s in matches if events[s.setting_index].get("due_date_text", "").casefold()
                                  == label.casefold()]
                    if same_label:
                        matches = same_label
            if len(matches) != 1:
                problem(i, "deadline.request", "Link this event to one earlier deadline_set in the same stage with the correct due date.")
                continue
            scope = matches[0]
            setting = events[scope.setting_index]
            if et == "deadline_revised":
                inherit = recipients is None
                if inherit:
                    recipients = scope.recipient_ids
                # A selective extension leaves the old cutoff in force for the others.
                before_due = scope.reached_index is None
                old_due = setting.get("due_date") or prior
                if before_due and old_due and (ev.get("date") or ev.get("date_from") or "") > old_due:
                    problem(i, "deadline.missing_outcome", "Record the earlier deadline before a later extension.")
                if not before_due and events[scope.reached_index]["deadline_outcome"] not in {"extended", "extended_late_bid"}:
                    problem(i, "deadline.extension", "A later date for the same reached request needs an extension or an accepted late response.")
                # Keep disjoint effective windows for the same original request.
                # An unknown extension cannot prove a miss on either date.
                unknown = not inherit and not recipients
                previous = scope.extension_ids or frozenset()
                if inherit or unknown:
                    scope.extension_ids = None
                else:
                    scope.extension_ids = previous | recipients
                remaining = not inherit and (
                    unknown or scope.roster is None or not scope.roster <= scope.extension_ids
                )
                scope.superseded = before_due and (not remaining or unknown)
                new = DeadlineScope(scope.request_id, recipients, scope.start_index, i,
                                    access=scope.access, added_at=dict(scope.added_at) if inherit else {})
                if inherit:
                    new.extension_ids = previous
                    new.split_at = scope.split_at.copy()
                for ref in scope.response_ids | scope.late_bid_ids | scope.prior_responses:
                    if inherit or (recipients and covered(response_names[ref], recipients)):
                        if before_due and ref in scope.response_ids:
                            scope.response_ids.remove(ref)
                            new.response_ids.add(ref)
                        else:
                            new.prior_responses.add(ref)
                if not (before_due and remaining):
                    active.remove(scope)
                active.append(new)
                schedule.append(new)
            else:
                scope.reached_index = i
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
                origins.pop((proc, party), None)
        if et == "bidding_group_changed":
            group = ev["group_change"]
            if group["action"] == "split":
                # Preserve the old request's recipients without changing its
                # reported roster or passing a new letter between former partners.
                for scope in active:
                    if events[scope.start_index]["process_id"] != proc:
                        continue
                    for source in group["from_party_ids"]:
                        names = {frozenset([source]), *origins.get((proc, source), ())}
                        if scope.includes(source, names, starts, events, before=i):
                            scope.split_at.update(dict.fromkeys(group["to_party_ids"], i))
                            break
            prior_origins = {party: set(origins.get((proc, party), ())) for party in group["to_party_ids"]}
            for party in group["to_party_ids"]:
                if party not in group["from_party_ids"]:
                    origins.pop((proc, party), None)
                link_group_member(origins, proc, party, group, prior_origins)
        if et in {"nda_signed", "stage_admission", "bid", "re_entered"}:
            if et == "re_entered" or ev.get("outside_cohorts"):
                origins.pop((proc, pid), None)
            link_parents(origins, proc, pid, ev.get("from_cohorts", ()))
            for member in ev.get("count", {}).get("named_ids", ()):
                link_parents(origins, proc, member, (pid,))
        names = {frozenset([name]) for name in (pid, *ev.get("count", {}).get("named_ids", ()))}
        names.update(origins.get((proc, pid), ()))
        if et == "stage_admission" and request:
            # A later delivery changes this request only, from this event on.
            matches = [s for s in active if s.request_id == request and open_for(s, ev)]
            if len(matches) > 1:
                matches = [s for s in matches if s.includes(pid, names, starts, events)]
            if len(matches) != 1:
                problem(i, "deadline.admission", "Link the new recipient to one open request in this stage before its deadline.")
            else:
                matches[0].added_at[pid] = i
            continue
        if et != "bid":
            continue
        if not request and (ev.get("uninvited") or ev.get("unpriced_basis") == "condition_only"):
            continue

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
            if not scope.includes(pid, names, starts, events, linked=bool(request)):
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
                    explicitly_excluded(row, pid, names)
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
        if len(matches) > 1 and request:
            known = [s for s in matches if s.recipient_ids != frozenset() or pid in s.added_at]
            matches = known or matches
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
