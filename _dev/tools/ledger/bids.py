"""Calculate conditions, formality and price observations within bidder spells."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, NamedTuple

from . import spec
from .participation import AuditCollector, ParticipationState


FORMALITY_READINGS = spec.FORMALITY_READINGS
USABLE_PRICE_KINDS = frozenset({"point", "range", "lower_bound", "upper_bound"})
T2_FORMAL_PRICE_KINDS = frozenset({"point", "not_available"})
FINAL_ROUND_FINALITIES = frozenset({"announced_final", "inferred_final"})
NON_SPLIT_PROPAGATE_ACTIONS = frozenset({"rename", "merge", "member_joined_nonbidder", "member_left"})


def valid_pos_num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and f > 0 else None


def unpack_upfront(
    upfront: dict[str, Any] | None,
) -> tuple[float | None, float | None, float | None, str]:
    """Return ``(price_low, price_high, price_point, upfront_price_kind)``."""
    if upfront is None:
        return None, None, None, "not_available"
    kind = upfront.get("kind")
    if kind == "point":
        val = valid_pos_num(upfront.get("val"))
        return (val, val, val, "point") if val is not None else (None, None, None, "invalid")
    if kind == "range":
        lo, hi = valid_pos_num(upfront.get("lo")), valid_pos_num(upfront.get("hi"))
        if lo is None or hi is None or lo > hi:
            return lo, hi, None, "invalid"
        if lo == hi:
            return lo, hi, lo, "point"
        return lo, hi, None, "range"
    if kind == "lower_bound":
        lo = valid_pos_num(upfront.get("lo"))
        return (lo, None, None, "lower_bound") if lo is not None else (None, None, None, "invalid")
    if kind == "upper_bound":
        hi = valid_pos_num(upfront.get("hi"))
        return (None, hi, None, "upper_bound") if hi is not None else (None, None, None, "invalid")
    return None, None, None, "invalid"


def unpack_stock(
    stock: dict[str, Any] | None,
) -> tuple[Any, str, float | None, float | None, int | None]:
    """Return ``(stock_pct_excel, stock_kind, stock_lo, stock_hi, all_cash)``."""
    if stock is None:
        return "", "blank", None, None, None
    kind = str(stock.get("kind", ""))
    if kind == "exact":
        pct = float(stock["pct"])
        pct_cell: int | float = int(pct) if pct.is_integer() else round(pct, 6)
        ac = 1 if pct == 0.0 else (0 if 0.0 < pct <= 100.0 else None)
        return pct_cell, "exact", pct, pct, ac
    if kind == "range":
        lo, hi = float(stock["lo"]), float(stock["hi"])
        return spec.STOCK_KIND_TO_EXCEL["range"], "range", lo, hi, 0
    if kind == "part_unquantified":
        return spec.STOCK_KIND_TO_EXCEL["part_unquantified"], "part_unquantified", None, None, 0
    if kind == "not_stated":
        return spec.STOCK_KIND_TO_EXCEL["not_stated"], "not_stated", None, None, None
    if kind == "varies":
        return spec.STOCK_KIND_TO_EXCEL["varies"], "varies", None, None, None
    return "", "unparsed", None, None, None


def unpack_cvr_and_package(
    cvr: dict[str, Any] | None,
    price_low: float | None,
    price_high: float | None,
    price_kind: str,
) -> tuple[str, int, float | None, str, int, float | None, float | None, str]:
    """Separate upfront and contingent value and calculate the package."""
    terms = cvr or {}
    partial = int(terms.get("cohort_partial") is True)
    unknown = int(terms.get("unquantified") is True)
    value = None if unknown else valid_pos_num(terms.get("max_value"))
    text = str(terms.get("terms") or "").strip()
    if partial and value is not None:
        amount = str(int(value) if value.is_integer() else round(value, 6))
        if amount not in text:
            text = f"up to {amount}; {text}" if text else f"up to {amount}"
        value = None
    flag = "Y" if cvr is not None and not partial else ""
    fields = flag, unknown, value, text, partial

    if price_low is None and price_high is None:
        return *fields, None, None, "missing: no upfront price"
    if price_kind == "invalid":
        return *fields, None, None, "missing: the price range is reversed"
    if partial:
        return (*fields, None, None,
                "unresolved: CVR/earnout applies only to a subset of the cohort (cannot match terms to individual bidders)")
    if flag and value is None:
        return *fields, None, None, "missing: CVR/earnout marked without a value"
    if value is None:
        return *fields, price_low, price_high, "upfront only (no CVR/earnout)"
    lo = None if price_low is None else round(price_low + value, 6)
    hi = None if price_high is None else round(price_high + value, 6)
    return *fields, lo, hi, "upfront + CVR/earnout value (the stated per-share amount, the maximum where several; Section 5)"


def _condition_assessment(
    cond: dict[str, Any],
    *,
    t0: str,
    is_cohort: bool,
) -> tuple[str, int, int, int, str]:
    """Apply the agreed precedence and retain the reason for the result."""
    dd = cond.get("due_diligence", "not_stated")
    fin = cond.get("financing", "not_stated")
    reg = cond.get("regulatory", "not_stated")
    excl = cond.get("exclusivity", "not_stated")

    h1 = int(fin == "contingent")
    h2 = int(cond.get("diligence_2wk_plus") is True)
    h3 = int(cond.get("reprice_or_walkaway") is True)
    clean = dd == "complete" and fin in {"committed", "not_needed"}
    formal_silence = (
        t0 == "Formal"
        and dd in {"complete", "not_stated"}
        and fin in {"committed", "not_needed", "not_stated"}
    )
    terms = [label for applies, label in (
        (excl == "required", "Exclusivity required"),
        (reg == "concern", "Regulatory concern"),
        (cond.get("third_party_condition"), "Term the target or a third party must meet"),
    ) if applies and (clean or formal_silence)]
    if is_cohort and cond.get("cohort_conditions_vary"):
        level, basis = "Unclear", "Condition levels differ within the group"
    elif h1 or h2 or h3:
        level = "Heavy"
        basis = " / ".join(label for flag, label in (
            (h1, "Financing contingency"),
            (h2, "At least two weeks of substantive diligence"),
            (h3, "Bidder's right to reprice or withdraw"),
        ) if flag)
    elif not terms and reg != "varies" and (clean or formal_silence):
        level = "None"
        basis = (
            "Diligence complete and funds committed or unnecessary"
            if clean else "Formal offer convention for undisclosed diligence or financing"
        )
    else:
        reasons = [
            label for applies, label in (
                (dd == "confirmatory", "Confirmatory diligence"),
                (dd == "complete", "Diligence complete"),
                (cond.get("docs_only_remaining"), "Only documents remain"),
            ) if applies
        ]
        reasons.extend(terms)
        if reasons:
            level, basis = "Light", " / ".join(reasons)
        else:
            level, basis = "Unclear", "Insufficient evidence to assess the remaining conditions"
    return level, h1, h2, h3, basis


def derive_conditions(
    cond: dict[str, Any],
    *,
    t0: str,
    is_cohort: bool,
) -> tuple[str, int, int, int]:
    """Return the summary and the three material condition flags."""
    return _condition_assessment(cond, t0=t0, is_cohort=is_cohort)[:4]


def _commitment(
    ev: dict[str, Any],
    *,
    is_cohort: bool,
    documents: bool,
    price_kind: str = "",
    final_round: bool = False,
    definitive_negotiation: bool = False,
) -> dict[str, Any]:
    """Assess observable commitment and the conditions still outstanding."""
    if price_kind == "upper_bound":
        t0 = "Informal"
    elif is_cohort and ev.get("mixed_cohort_formality"):
        t0 = ""
    else:
        t0 = "Formal" if documents or final_round or definitive_negotiation else "Informal"
    cond = ev.get("conditions") or {}
    level, h1, h2, h3, basis = _condition_assessment(cond, t0=t0, is_cohort=is_cohort)
    return {
        "formality": t0 or "Unclear",
        "T0": t0,
        "basis_documents": int(documents),
        "basis_final_round": int(final_round),
        "basis_definitive_neg": int(definitive_negotiation),
        "conditions": level,
        "conditions_basis": basis,
        "h1_financing": h1,
        "h2_diligence_2wk": h2,
        "h3_walkaway": h3,
        "heavy_triggers": "; ".join(tag for tag, flag in (("H1", h1), ("H2", h2), ("H3", h3)) if flag),
        "docs_only_remaining": int(cond.get("docs_only_remaining") is True),
        "due_diligence": spec.DUE_DILIGENCE_TO_EXCEL.get(cond.get("due_diligence"), "Not stated"),
        "financing": spec.FINANCING_TO_EXCEL.get(cond.get("financing"), "Not stated"),
        "regulatory": spec.REGULATORY_TO_EXCEL.get(cond.get("regulatory"), "Not stated"),
        "antitrust": "Y" if cond.get("antitrust") is True else "",
        "third_party_condition": "Y" if cond.get("third_party_condition") is True else "",
        "exclusivity": spec.EXCLUSIVITY_TO_EXCEL.get(cond.get("exclusivity"), "Not stated"),
    }


def reading(t0: str, formal_if: bool) -> str:
    """Compute a formality reading refinement of T0."""
    if not t0:
        return ""
    return "Formal" if t0 == "Formal" and formal_if else "Informal"


def _readings(
    t0: str, level: str, alone: str, price_kind: str, final_round: bool,
) -> dict[str, str]:
    allowed_price = price_kind in T2_FORMAL_PRICE_KINDS
    return {
        "T0": t0,
        "T1": reading(t0, level != "Heavy"),
        "T1u": reading(t0, level in {"None", "Light"}),
        "T2": reading(t0, allowed_price),
        "T1_T2": reading(t0, level != "Heavy" and allowed_price),
        "T3": reading(t0, final_round),
        "T1_alone": reading(t0, alone != "Heavy"),
    }


class _Evidence(NamedTuple):
    """Facts that can persist within one participation spell."""

    documents: bool = False
    contingent: bool = False
    cash: int | None = None
    # Only outstanding diligence carries. A stated last day is inclusive.
    diligence: str = ""
    diligence_2wk_plus: bool = False
    diligence_until: str = ""

    def updated(self, event: dict[str, Any], stock_kind: str, cash: int | None) -> "_Evidence":
        cond = event["conditions"]
        financing = cond["financing"]
        amendment = event.get("unpriced_basis") == "condition_only"
        dd, long, until = self.diligence, self.diligence_2wk_plus, self.diligence_until
        earliest = event.get("date") or event.get("date_from") or ""
        if (until and earliest > until) or cond["due_diligence"] in {"complete", "confirmatory"} or cond.get("docs_only_remaining"):
            dd, long, until = "", False, ""
        if cond["due_diligence"] in {"not_begun", "incomplete"}:
            dd = cond["due_diligence"]
            if cond.get("diligence_2wk_plus") or cond.get("diligence_until"):
                long, until = bool(cond.get("diligence_2wk_plus")), cond.get("diligence_until", "")
        return _Evidence(
            documents=not event.get("markup_withdrawn") and (
                self.documents or (event.get("has_agreement_markup") is True and not amendment)
            ),
            contingent=not cond.get("docs_only_remaining") and (
                self.contingent if financing == "not_stated" else financing == "contingent"
            ),
            cash=self.cash if amendment or stock_kind == "not_stated" else cash,
            diligence=dd, diligence_2wk_plus=long, diligence_until=until,
        )

    @classmethod
    def combine(cls, rows: list["_Evidence"], *, alternatives: bool) -> "_Evidence":
        # An unspecified revision inherits only what all alternatives share.
        # A joint bidder inherits the outstanding requirements of each member.
        applies = all if alternatives else any
        cash = {r.cash for r in rows if alternatives or r.cash is not None}
        needs = [r for r in rows if r.diligence]
        dd = ""
        if needs and (not alternatives or len(needs) == len(rows)):
            dd = "not_begun" if all(r.diligence == "not_begun" for r in needs) else "incomplete"
        dates = [r.diligence_until for r in needs if r.diligence_until]
        until = ""
        if dd and dates and (alternatives or len(dates) == len(needs)):
            until = min(dates) if alternatives else max(dates)
        return cls(
            documents=applies(r.documents for r in rows),
            contingent=applies(r.contingent for r in rows),
            cash=next(iter(cash)) if len(cash) == 1 else None,
            diligence=dd, diligence_2wk_plus=applies(r.diligence_2wk_plus for r in rows), diligence_until=until,
        )


def _price_observations(
    readings: dict[str, str],
    *,
    usable: bool,
    reaffirmed: bool,
    prior_formal: set[str] | None,
) -> dict[str, Any]:
    """Only the first upgrade at a standing price enters each reading's sample."""
    repeated_price = prior_formal is not None
    upgrades = {
        name: int(usable and prior_formal is not None and readings[name] == "Formal" and name not in prior_formal)
        for name in FORMALITY_READINGS
    }
    terms = {name: int(usable and (not repeated_price or up)) for name, up in upgrades.items()}
    new = {name: int(usable and (not reaffirmed or up)) for name, up in upgrades.items()}
    return {
        "same_price_revision": "Y" if repeated_price and not reaffirmed else "",
        **{f"formal_upgrade__{name}": value for name, value in upgrades.items()},
        "formal_upgrade": upgrades["T1"],
        "formal_upgrade_any": int(any(upgrades.values())),
        "formal_upgrade_readings": ";".join(name for name, value in upgrades.items() if value),
        **{f"price_obs_terms__{name}": value for name, value in terms.items()},
        **{f"price_obs_new__{name}": value for name, value in new.items()},
        "price_obs__same_price_as_new": new["T1"],
        "price_obs__same_price_as_terms": terms["T1"],
    }


def _signed_terms(deal: dict, offers: list[dict]) -> dict:
    """The agreement controls. Fall back only to an unambiguous standing point offer."""
    price = valid_pos_num(deal.get("agreed_upfront_price"))
    if price is None:
        if len(offers) != 1 or unpack_upfront(offers[0].get("upfront"))[3] != "point":
            return {}
        if not {"agreed_stock_pct", "agreed_cvr_max"}.intersection(deal):
            return offers[0]
        price = unpack_upfront(offers[0].get("upfront"))[2]
    stock = deal.get("agreed_stock_pct")
    cvr = valid_pos_num(deal.get("agreed_cvr_max"))
    return {
        "upfront": {"kind": "point", "val": price},
        "stock": {"kind": "exact", "pct": stock} if stock is not None else {"kind": "not_stated"},
        "cvr": {"max_value": cvr} if cvr is not None else None,
    }


def derive_bids(part: ParticipationState, audit: AuditCollector) -> tuple[list[dict], list[dict], list[dict]]:
    resolved_terms = spec.resolve_bid_terms(part.events, status_at=part.status_at)

    # Price history follows the actual offer links, including simultaneous choices.
    # Unpriced amendments can change the evidence for a standing offer.
    evidence: dict[tuple[str, str], _Evidence] = {}
    before_offer: dict[str, _Evidence] = {}
    after_offer: dict[str, _Evidence] = {}
    price_history: dict[str, tuple[tuple[Any, ...], set[str]]] = {}
    seen_prices: dict[tuple[str, str], set[tuple[Any, ...]]] = defaultdict(set)
    # Sources end independently. Closing a spell invalidates only evidence
    # that predates the return, including facts inherited through a cohort.
    negotiating: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    reset_at: dict[tuple[str, str], int] = {}
    # Final deal terms cannot date an earlier signing or a later price amendment.
    last_process = part.data["processes"][-1]["id"]
    final_signing = next((
        ev for ev in reversed(part.events) if ev["process_id"] == last_process
        and ev["event_type"] in {"process_terminated", "merger_agreement_signed"} and not ev.get("partial_signing")
    ), None)
    if final_signing and any(
        row["event_type"] == "bid" and row["party_id"] == final_signing["party_id"]
        and row["process_id"] == last_process and row.get("upfront")
        and unpack_upfront(row["upfront"])[2] == part.data["deal"].get("agreed_upfront_price")
        for row in part.events[part.eid_to_row[final_signing["id"]]:]
    ):
        final_signing = None

    def negotiation_bases(unit: tuple[str, str], parents: frozenset[str]) -> set[str]:
        bases = set(negotiating.get(unit, ()))
        for parent in parents:
            for source, since in negotiating.get((unit[0], parent), {}).items():
                if since > reset_at.get(unit, -1):
                    bases.add(source)
        return bases

    def clear_unit(key: tuple[str, str]) -> None:
        evidence.pop(key, None)
        seen_prices.pop(key, None)
        negotiating.pop(key, None)
        reset_at[key] = ev_idx

    bids: list[dict[str, Any]] = []
    other_scope: list[dict[str, Any]] = []
    signed: list[dict[str, Any]] = []
    for ev_idx, ev in enumerate(part.events):
        eid, proc_id, pid, et = ev["id"], ev["process_id"], ev["party_id"], ev["event_type"]
        key = (proc_id, pid)
        row_num, pnum = part.eid_to_row[eid], part.process_num_by_id[proc_id]
        rid = ev.get("round_id") or ""
        rnd = part.round_by_id.get(rid, {})
        rval = part.round_val(ev)
        party = part.party_by_id.get(pid, {})
        role = party.get("role")
        is_cohort = role == "cohort"

        # Carry evidence only within a process and an uninterrupted spell.
        if et in spec.PROCESS_MARKER_EVENT_TYPES:
            closed_proc = proc_id if et == "process_terminated" else part.process_id_by_num.get(pnum - 1)
            for unit in set(evidence) | set(negotiating):
                if unit[0] == closed_proc:
                    clear_unit(unit)
            continue
        if et in spec.EXIT_EVENT_TYPES:
            if part.status_at.get(eid) != "live":
                clear_unit(key)
            continue
        if et == "re_entered":
            clear_unit(key)
            continue
        if et == "bidding_group_changed":
            gc = ev["group_change"]
            sources = [(proc_id, p) for p in gc["from_party_ids"]]
            targets = [(proc_id, p) for p in gc["to_party_ids"]]
            prior = [evidence[src] for src in sources if src in evidence]
            parents = part.ancestors_at.get(eid, frozenset())
            carry_bases = set().union(*(negotiation_bases(src, parents) for src in sources))
            past = set().union(*(seen_prices.get(src, set()) for src in sources))
            for unit in set(sources + targets):
                clear_unit(unit)
            if gc["action"] in NON_SPLIT_PROPAGATE_ACTIONS:
                carry = _Evidence.combine(prior, alternatives=False)
                for unit in targets:
                    evidence[unit] = carry
                    if carry_bases:
                        negotiating[unit] = dict.fromkeys(carry_bases, ev_idx)
                    if gc["action"] == "rename":
                        seen_prices[unit] = past.copy()
            continue

        if et == "round_opened":
            if rnd.get("opening_trigger") in spec.REOPEN_TRIGGERS:
                for (proc, _), sources in negotiating.items():
                    if proc == proc_id:
                        sources.pop("round", None)
                        sources.pop("grant", None)
            elif rnd.get("opening_trigger") == "definitive_negotiation":
                for invited in ev.get("invited_ids", ()):
                    negotiating[proc_id, invited]["round"] = ev_idx
            continue
        if et == "stage_admission":
            if rnd.get("opening_trigger") == "definitive_negotiation":
                negotiating[key]["round"] = ev_idx
            continue
        if et == "exclusivity_changed" and ev.get("exclusivity_action") == "ended":
            for unit, sources in negotiating.items():
                if unit == key or (pid == spec.TARGET_PARTY_ID and unit[0] == proc_id):
                    sources.pop("grant", None)
            continue
        signing = et == "merger_agreement_signed" and not ev.get("partial_signing")
        if pid != spec.TARGET_PARTY_ID and (
            (et == "exclusivity_changed" and ev.get("exclusivity_action") in {"granted", "extended"})
            or signing
            or (et == "other_material_event" and ev.get("material_kind") == "preferred_bidder")
        ):
            negotiating[key]["grant" if et == "exclusivity_changed" else "selection"] = ev_idx
            if not signing:
                continue

        candidate = key in part.partial_only_candidates and not party.get("scope_only_partial")
        if not signing and et not in spec.BID_EVENT_TYPES and not candidate:
            continue

        count, count_lo, count_hi, _, _ = part.event_count_meta.get(eid, (None, None, None, None, ""))
        common = {
            **part.event_context(ev_idx),
            "unit": spec.unit_key(part.who(pid)),
            "type": spec.BIDDER_TYPE_TO_EXCEL.get(str(party.get("bidder_type", "")), ""),
            "event_type": et,
            "event": spec.EVENT_TYPE_TO_EXCEL[et],
            "alternative_to": ev.get("alternative_to") or "",
            "count": count,
            "flag": part.flag_text(eid),
            "note": ev.get("note") or "",
            "quote": ev.get("quote") or "",
            "page": ev.get("page") or "",
        }
        if not signing and et not in spec.BID_EVENT_TYPES:
            other_scope.append({**common, "reason": "partial-only candidate (also in participation)"})
            continue

        whole = et == "bid" or signing
        terms = resolved_terms[eid] if whole else ev
        if signing:
            previous = terms["previous_offer_ids"]
            terms = _signed_terms(part.data["deal"] if ev is final_signing else {},
                                  [resolved_terms[ref] for ref in previous])
            if not terms:
                continue
        if terms.get("error"):
            audit.add(
                "high", "block.invalid_standing_offer", terms["message"],
                process_id=proc_id, process=pnum, round_id=rid, round_val=rval,
                event_id=eid, row=row_num, party_id=pid, who=part.who(pid),
            )

        price_low, price_high, price_point, price_kind = unpack_upfront(terms.get("upfront"))
        stock_pct, stock_kind, stock_lo, stock_hi, ac = unpack_stock(terms.get("stock"))
        cvr_flag, cvr_unknown, cvr_value, cvr_terms, cvr_partial, pkg_lo, pkg_hi, pkg_basis = unpack_cvr_and_package(
            terms.get("cvr"), price_low, price_high, price_kind,
        )
        offer = {
            "price_low": price_low,
            "price_high": price_high,
            "price_point": price_point,
            "upfront_price_kind": price_kind,
            "unpriced_basis": terms.get("unpriced_basis") or "",
            "stock_pct": stock_pct,
            "stock_kind": stock_kind,
            "stock_lo": stock_lo,
            "stock_hi": stock_hi,
            "all_cash": ac,
            "cvr_earnout": cvr_flag,
            "cvr_unquantified": cvr_unknown,
            "cvr_value": cvr_value,
            "cvr_terms": cvr_terms,
            "cvr_cohort_partial": cvr_partial,
            "package_low": pkg_lo,
            "package_high": pkg_hi,
            "package_basis": pkg_basis if whole else "missing: other-scope bid",
        }

        price_key = (price_low, price_high, cvr_flag, cvr_value, cvr_partial)
        if signing:
            # Signing supplies a formal observation only for readings in which
            # this standing price (including contingent value) was not yet formal.
            refs = [ref for ref in previous if ref in price_history and price_history[ref][0] == price_key]
            prior = set().union(*(price_history[ref][1] for ref in refs)) if refs else None
            formal = dict.fromkeys(FORMALITY_READINGS, "Formal")
            first = _price_observations(formal, usable=True, reaffirmed=bool(refs), prior_formal=prior)
            if not refs or first["formal_upgrade_any"]:
                live_lo, live_hi, live_pt = part.live_at.get(part.events[ev_idx - 1]["id"], (None, None, None))
                same = refs[0] if len(refs) == 1 else ""
                signed.append({
                    **common, **offer, **_commitment({}, is_cohort=False, documents=True), **formal, **first,
                    "conditions_basis": "Executed agreement", "conditions_alone": "None",
                    "due_diligence_alone": "Not stated", "financing_alone": "Not stated", "participation_status": part.status_at.get(eid),
                    "same_offer_as": same, "same_offer_of": part.eid_to_row.get(same),
                    "round_finality": spec.FINALITY_TO_EXCEL.get(rnd.get("finality"), ""),
                    "all_cash_persistent": ac, "returns_to_older_price": int(not refs and price_key in seen_prices[key]),
                    "inferred": "", "count_lo": count_lo, "count_hi": count_hi,
                    "live_lo": live_lo, "live_hi": live_hi, "live_point": live_pt,
                })
            continue

        has_documents = ev.get("has_agreement_markup") is True and not ev.get("markup_withdrawn")
        if not whole:
            # A partial proposal cannot alter the bidder's whole-company offer or spell.
            assessment = _commitment(ev, is_cohort=is_cohort, documents=has_documents)
            partial = ev.get("other_scope") or {}
            scope = partial.get("scope") or ""
            consideration = partial.get("consideration") or ""
            other_scope.append({
                **common, **offer, **assessment,
                "reason": "Other-scope bid",
                "scope": scope,
                "consideration": consideration,
            })
            continue

        # Evaluate alternatives against the same prior communication. A later
        # confirmation selects the evidence on its own branch.
        same_as = terms["effective_same_offer_as"]
        previous = terms["previous_offer_ids"]
        sibling = terms["parallel_to"]
        shared = before_offer[sibling] if sibling else evidence.get(key, _Evidence())
        before_offer[eid] = shared
        before = after_offer[same_as] if same_as else shared

        cond = ev["conditions"]
        fin = cond["financing"]
        after = after_offer[eid] = before.updated(ev, stock_kind, ac)
        amendment = ev.get("unpriced_basis") == "condition_only"
        if amendment:
            for ref in ((same_as,) if same_as else previous):
                after_offer[ref] = after_offer[ref].updated(ev, stock_kind, ac)
        unit_anc = part.ancestors_at.get(eid, frozenset())
        bid_round = part.bid_round(ev)
        finality = part.round_by_id.get(bid_round, {}).get("finality", "")
        negotiation = negotiation_bases(key, unit_anc)
        if bid_round != rid:
            negotiation.discard("round")
            # Preserve the arrival in events. Bids and round totals use the original
            # numbered request. Pre-round requests belong to the first contest.
            if bid_round:
                common.update(round_id=bid_round, round=part.round_val({"round_id": bid_round}))
        dd = cond["due_diligence"]
        outstanding = {**cond, "financing": "contingent" if after.contingent else fin,
                       "due_diligence": after.diligence if dd == "not_stated" and after.diligence else dd,
                       "diligence_2wk_plus": after.diligence_2wk_plus}
        assessment = _commitment(
            {**ev, "conditions": outstanding}, is_cohort=is_cohort, documents=after.documents, price_kind=price_kind,
            final_round=finality == "announced_final" and part.eligible_at.get(eid, False),
            definitive_negotiation=bool(negotiation),
        )
        if amendment and previous:
            evidence[key] = _Evidence.combine([after_offer[ref] for ref in previous], alternatives=True)
        elif sibling:
            evidence[key] = _Evidence.combine([evidence[key], after], alternatives=True)
        else:
            evidence[key] = after

        t0, level = assessment["T0"], assessment["conditions"]
        alone = derive_conditions(cond, t0=t0, is_cohort=is_cohort)[0]
        readings = _readings(t0, level, alone, price_kind, finality in FINAL_ROUND_FINALITIES)

        # A new price starts a fresh sequence. Track upgrades separately on
        # each path, even when an intervening amendment changes only conditions.
        # Keep ignored post-exit approaches in the evidence, outside the live price sample.
        usable = price_kind in USABLE_PRICE_KINDS and part.status_at.get(eid) != "exited"
        prior_formal = None
        returns_to_older = False
        if usable:
            refs = (same_as,) if same_as else previous
            prior_prices = [price_history[ref] for ref in refs if ref in price_history]
            matches = [formal for price, formal in prior_prices if price == price_key]
            if matches:
                prior_formal = set().union(*matches)
            elif prior_prices and price_key in seen_prices[key] and not sibling:
                returns_to_older = True
            formal_now = {name for name, value in readings.items() if value == "Formal"}
            price_history[eid] = (price_key, (prior_formal or set()) | formal_now)
            seen_prices[key].add(price_key)
        selection = _price_observations(
            readings, usable=usable, reaffirmed=bool(same_as), prior_formal=prior_formal,
        )
        if before.contingent and (fin == "not_stated" or (same_as and fin == "contingent")):
            message = (
                "Check for fresh evidence of a shortfall on this confirmation. If silent, use Not stated."
                if fin == "contingent" else
                "T1 carries forward the earlier financing shortfall. Check whether the bidder resolved it."
            )
            audit.add(
                "medium", "commitment.financing_evidence",
                f"{message} T1 {readings['T1']}, price observation {selection['price_obs_terms__T1']}. "
                f"T1_alone {readings['T1_alone']}, price observation {selection['price_obs_terms__T1_alone']}.",
                process_id=proc_id, process=pnum, round_id=rid, round_val=rval,
                event_id=eid, row=row_num, party_id=pid, who=part.who(pid),
            )
        if after.diligence_2wk_plus and not after.diligence_until and not cond.get("diligence_2wk_plus"):
            audit.add(
                "medium", "commitment.diligence_period",
                "T1 carries forward the diligence requirement. Had the stated period run by this offer?",
                process_id=proc_id, process=pnum, round_id=rid, round_val=rval,
                event_id=eid, row=row_num, party_id=pid, who=part.who(pid),
            )

        live_lo, live_hi, live_pt = part.live_at.get(eid, (None, None, None))
        status = part.status_at.get(eid)
        if (
            rval != "post"
            and status != "won"
            and not (ev.get("uninvited") and status == "exited")
            and (live_lo == 0 or live_hi == 0 or live_pt == 0)
        ):
            audit.add(
                "high",
                "block.zero_live_units",
                f"Pre-signing whole-company bid by {part.who(pid)} with zero live units "
                f"(live [{live_lo}, {live_hi}], point {live_pt}).",
                process_id=proc_id,
                process=pnum,
                round_id=rid,
                round_val=rval,
                event_id=eid,
                row=row_num,
                party_id=pid,
                who=part.who(pid),
            )

        result = {
            **offer,
            **assessment,
            **readings,
            **selection,
            "all_cash_persistent": after.cash,
            "inferred": "Y" if ev.get("inferred") is True else "",
            "same_offer_as": same_as or "",
            "same_offer_of": part.eid_to_row.get(same_as),
            "returns_to_older_price": int(returns_to_older),
            "round_finality": spec.FINALITY_TO_EXCEL.get(finality, ""),
            "due_diligence_alone": spec.DUE_DILIGENCE_TO_EXCEL[dd],
            "diligence_until": after.diligence_until,
            "financing_alone": spec.FINANCING_TO_EXCEL[fin],
            "conditions_alone": alone,
            "participation_status": status,
        }
        bids.append({
            **common, **result,
            "count_lo": count_lo,
            "count_hi": count_hi,
            "live_lo": live_lo,
            "live_hi": live_hi,
            "live_point": live_pt,
        })

    return bids, other_scope, signed
