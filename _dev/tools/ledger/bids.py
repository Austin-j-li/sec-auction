"""Pass 3 Bid Derivation: Formality (T0-T3), Conditions (H1-H3), CVR/Package, and Price Obs.

Consumes the unified ``ancestors`` DAG exported by Stage 2 (``participation.py``),
wires whole-company ``merger_agreement_signed`` into ``in_def_neg_state``, and
isolates ``other_scope_bid`` rows from whole-company bid state.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Callable

from . import spec
from .participation import AuditCollector, event_when_display, iso_str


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
    """Decision D upfront vs. CVR separation and package calculation."""
    if cvr is None:
        cvr_earnout = ""
        cvr_unquantified = 0
        cvr_value: float | None = None
        cvr_terms = ""
        cvr_cohort_partial = 0
    else:
        cvr_cohort_partial = 1 if cvr.get("cohort_partial") is True else 0
        cvr_unquantified = 1 if cvr.get("unquantified") is True else 0
        raw_cvr_val = valid_pos_num(cvr.get("max_value")) if not cvr_unquantified else None
        raw_terms = str(cvr.get("terms") or "").strip()
        if cvr_cohort_partial:
            cvr_earnout = ""
            cvr_value = None
            if raw_cvr_val is not None:
                val_txt = f"{int(raw_cvr_val) if raw_cvr_val.is_integer() else round(raw_cvr_val, 6)}"
                if raw_terms and val_txt not in raw_terms:
                    cvr_terms = f"up to {val_txt}; {raw_terms}"
                elif raw_terms:
                    cvr_terms = raw_terms
                else:
                    cvr_terms = f"up to {val_txt}"
            else:
                cvr_terms = raw_terms
        else:
            cvr_earnout = "Y"
            cvr_value = raw_cvr_val
            cvr_terms = raw_terms

    if price_low is None and price_high is None:
        return (
            cvr_earnout, cvr_unquantified, cvr_value, cvr_terms, cvr_cohort_partial,
            None, None, "missing: no upfront price",
        )
    if price_kind == "invalid":
        return (
            cvr_earnout, cvr_unquantified, cvr_value, cvr_terms, cvr_cohort_partial,
            None, None, "missing: the price range is reversed",
        )
    if cvr_cohort_partial:
        return (
            cvr_earnout, cvr_unquantified, cvr_value, cvr_terms, cvr_cohort_partial,
            None, None,
            "unresolved: CVR/earnout applies only to a subset of the cohort (cannot match terms to individual bidders)",
        )
    if cvr_earnout == "Y" and cvr_value is None:
        return (
            cvr_earnout, cvr_unquantified, cvr_value, cvr_terms, cvr_cohort_partial,
            None, None, "missing: CVR/earnout marked without a value",
        )
    if cvr_value is None:
        return (
            cvr_earnout, cvr_unquantified, cvr_value, cvr_terms, cvr_cohort_partial,
            price_low, price_high, "upfront only (no CVR/earnout)",
        )
    pkg_lo = None if price_low is None else round(price_low + cvr_value, 6)
    pkg_hi = None if price_high is None else round(price_high + cvr_value, 6)
    return (
        cvr_earnout, cvr_unquantified, cvr_value, cvr_terms, cvr_cohort_partial,
        pkg_lo, pkg_hi,
        "upfront + CVR/earnout value (the stated per-share amount, the maximum where several; Section 5)",
    )


def derive_conditions(
    cond: dict[str, Any],
    *,
    t0: str,
    is_cohort: bool,
) -> tuple[str, int, int, int]:
    """Derive summary ``Conditions`` and H1-H3 triggers (Decisions B.1 & E).

    Regulatory/antitrust risk NEVER triggers ``Heavy`` and blocks ``None``.
    """
    dd = cond.get("due_diligence", "not_stated")
    fin = cond.get("financing", "not_stated")
    reg = cond.get("regulatory", "not_stated")
    excl = cond.get("exclusivity", "not_stated")

    h1_financing = int(fin == "contingent")
    h2_diligence_2wk = int(bool(cond.get("diligence_2wk_plus")))
    h3_walkaway = int(bool(cond.get("reprice_or_walkaway")))

    if is_cohort and bool(cond.get("cohort_conditions_vary")):
        return "Unclear", h1_financing, h2_diligence_2wk, h3_walkaway
    if h1_financing or h2_diligence_2wk or h3_walkaway:
        return "Heavy", h1_financing, h2_diligence_2wk, h3_walkaway
    if (
        excl != "required"
        and reg in {"no_concern", "not_stated"}
        and (
            (dd == "complete" and fin in {"committed", "not_needed"})
            or (
                t0 == "Formal"
                and dd in {"complete", "not_stated"}
                and fin in {"committed", "not_needed", "not_stated"}
            )
        )
    ):
        return "None", h1_financing, h2_diligence_2wk, h3_walkaway
    if (
        dd in {"confirmatory", "complete"}
        or excl == "required"
        or bool(cond.get("docs_only_remaining"))
        or (
            t0 == "Formal"
            and dd in {"complete", "not_stated"}
            and fin in {"committed", "not_needed", "not_stated"}
            and reg == "concern"
        )
    ):
        return "Light", h1_financing, h2_diligence_2wk, h3_walkaway
    return "Unclear", h1_financing, h2_diligence_2wk, h3_walkaway


def reading(t0: str, formal_if: bool) -> str:
    """Compute a formality reading refinement of ``T0``."""
    if not t0:
        return ""
    return "Formal" if t0 == "Formal" and formal_if else "Informal"


def derive_bids(
    unified_events: list[dict[str, Any]],
    *,
    deal_slug: str,
    process_num_by_id: dict[str, int],
    process_id_by_num: dict[int, str],
    round_by_id: dict[str, dict[str, Any]],
    party_by_id: dict[str, dict[str, Any]],
    party_names: dict[str, str],
    eid_to_row: dict[str, int],
    live_at: dict[str, tuple[int, int | None, int | None]],
    status_at: dict[str, str | None],
    event_count_meta: dict[str, tuple[int | None, int | None, int | None, int | None, str]],
    ancestors: dict[tuple[str, str], set[str]],
    partial_only_candidates: set[tuple[str, str]],
    audit: AuditCollector,
    flag_fn: Callable[[str], str],
    round_val_fn: Callable[[dict[str, Any]], Any],
    ancestors_at: dict[str, frozenset[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Run Pass 3 over ``unified_events`` and return ``(bids, other_scope, event_bid_meta)``."""
    ev_dates = spec.resolve_events_dates(unified_events)
    resolved_terms = spec.resolve_bid_terms(unified_events, status_at=status_at)

    def _who(pid: str) -> str:
        return party_names.get(pid, pid)

    active_markup: dict[tuple[str, str], bool] = {}
    in_def_neg_state: dict[tuple[str, str], bool] = {}
    active_fin_contingent: dict[tuple[str, str], bool] = {}
    active_all_cash: dict[tuple[str, str], int] = {}
    price_streak: dict[tuple[str, str], tuple[tuple[Any, ...], set[str]]] = {}
    previous_price_key: dict[tuple[str, str], tuple[Any, ...]] = {}
    seen_price_keys: dict[tuple[str, str], set[tuple[Any, ...]]] = defaultdict(set)
    last_priced: dict[tuple[str, str], tuple[int, tuple[Any, ...]]] = {}
    spell_reset: dict[tuple[str, str], int] = {}

    bid_by_eid: dict[str, dict[str, Any]] = {}
    bid_price_key_by_eid: dict[str, tuple[Any, ...]] = {}
    bid_readings_by_eid: dict[str, set[str]] = {}
    event_bid_meta: dict[str, dict[str, Any]] = {}

    round_has_explicit_invite: dict[str, bool] = {}
    round_invited_or_admitted: dict[str, set[str]] = defaultdict(set)
    round_excluded: dict[str, set[str]] = defaultdict(set)
    for ev in unified_events:
        if ev["event_type"] == "round_opened" and ev.get("round_id"):
            rid = ev["round_id"]
            inv = list(ev.get("invited_ids") or ())
            exc = list(ev.get("excluded_ids") or ())
            round_has_explicit_invite[rid] = bool(inv)
            if inv:
                round_invited_or_admitted[rid].update(inv)
            if exc:
                round_excluded[rid].update(exc)

    def _clear_party_bid_state(proc_id: str, pid: str, *, reset_row: int | None = None) -> None:
        key = (proc_id, pid)
        active_markup.pop(key, None)
        in_def_neg_state.pop(key, None)
        active_fin_contingent.pop(key, None)
        active_all_cash.pop(key, None)
        price_streak.pop(key, None)
        previous_price_key.pop(key, None)
        seen_price_keys.pop(key, None)
        last_priced.pop(key, None)
        if reset_row is not None:
            spell_reset[key] = reset_row

    def _clear_process_bid_state(proc_id: str) -> None:
        for d in (
            active_markup,
            in_def_neg_state,
            active_fin_contingent,
            active_all_cash,
            price_streak,
            previous_price_key,
            seen_price_keys,
            last_priced,
            spell_reset,
        ):
            for k in [k for k in d if k[0] == proc_id]:
                d.pop(k, None)

    bids: list[dict[str, Any]] = []
    other_scope: list[dict[str, Any]] = []

    for ev_idx, ev in enumerate(unified_events):
        eid = ev["id"]
        row_num = eid_to_row[eid]
        proc_id = ev["process_id"]
        pnum = process_num_by_id[proc_id]
        rid = ev.get("round_id") or ""
        rval = round_val_fn(ev)
        pid = ev["party_id"]
        et = ev["event_type"]
        party = party_by_id.get(pid)
        role = party.get("role") if party else None
        is_cohort = role == "cohort"
        btype_excel = spec.BIDDER_TYPE_TO_EXCEL.get(str(party.get("bidder_type", "")), "") if party else ""
        sort_d, from_d, to_d = ev_dates[ev_idx]
        when_disp = event_when_display(ev, sort_d)

        # ---- State transitions on non-bid events ----
        if et in spec.PROCESS_MARKER_EVENT_TYPES:
            target_proc = proc_id if et == "process_terminated" else process_id_by_num.get(pnum - 1)
            if target_proc is not None:
                _clear_process_bid_state(target_proc)
            continue

        if et == "re_entered" or (et in spec.EXIT_EVENT_TYPES and status_at.get(eid) != "live"):
            _clear_party_bid_state(proc_id, pid, reset_row=row_num)
            continue
        if et in spec.EXIT_EVENT_TYPES:
            continue

        if et == "bidding_group_changed":
            gc = ev.get("group_change") or {}
            action = str(gc.get("action") or "")
            from_ids = list(gc.get("from_party_ids") or ())
            to_ids = list(gc.get("to_party_ids") or ())
            if action in NON_SPLIT_PROPAGATE_ACTIONS:
                had_markup = any(active_markup.get((proc_id, f), False) for f in from_ids)
                had_def_neg = any(in_def_neg_state.get((proc_id, f), False) for f in from_ids)
                had_fin_cont = any(active_fin_contingent.get((proc_id, f), False) for f in from_ids)
                prior_cash_vals = {
                    active_all_cash[(proc_id, f)]
                    for f in from_ids
                    if (proc_id, f) in active_all_cash
                }
                inherited_cash = next(iter(prior_cash_vals)) if len(prior_cash_vals) == 1 else None
                for tid in to_ids:
                    if had_markup:
                        active_markup[(proc_id, tid)] = True
                    if had_def_neg:
                        in_def_neg_state[(proc_id, tid)] = True
                    if had_fin_cont:
                        active_fin_contingent[(proc_id, tid)] = True
                    if inherited_cash is not None:
                        active_all_cash[(proc_id, tid)] = inherited_cash
                    elif len(prior_cash_vals) > 1:
                        active_all_cash.pop((proc_id, tid), None)
                if action == "rename" and len(from_ids) == 1 and len(to_ids) == 1:
                    src_k, dst_k = (proc_id, from_ids[0]), (proc_id, to_ids[0])
                    if src_k in price_streak:
                        price_streak[dst_k] = (price_streak[src_k][0], set(price_streak[src_k][1]))
                    if src_k in previous_price_key:
                        previous_price_key[dst_k] = previous_price_key[src_k]
                    if src_k in seen_price_keys:
                        seen_price_keys[dst_k] = set(seen_price_keys[src_k])
                    if src_k in last_priced:
                        last_priced[dst_k] = last_priced[src_k]
                    if src_k in spell_reset:
                        spell_reset[dst_k] = spell_reset[src_k]
            for fid in from_ids:
                if fid not in to_ids:
                    _clear_party_bid_state(proc_id, fid)
            continue

        if et == "exclusivity_changed" and ev.get("exclusivity_action") in {"granted", "extended"} and pid != spec.TARGET_PARTY_ID:
            in_def_neg_state[(proc_id, pid)] = True
            continue

        if et == "merger_agreement_signed" and pid != spec.TARGET_PARTY_ID and ev.get("partial_signing") is not True:
            in_def_neg_state[(proc_id, pid)] = True
            continue

        if et == "other_material_event" and ev.get("material_kind") == "preferred_bidder" and pid != spec.TARGET_PARTY_ID:
            in_def_neg_state[(proc_id, pid)] = True
            continue

        if et == "round_opened" and rid in round_by_id:
            if round_by_id[rid].get("opening_trigger") == "definitive_negotiation":
                for inv_pid in ev.get("invited_ids") or ():
                    in_def_neg_state[(proc_id, inv_pid)] = True
            continue

        if et == "stage_admission":
            if rid and pid != spec.TARGET_PARTY_ID:
                round_invited_or_admitted[rid].add(pid)
                round_excluded[rid].discard(pid)
            if rid in round_by_id and round_by_id[rid].get("opening_trigger") == "definitive_negotiation":
                if pid != spec.TARGET_PARTY_ID:
                    in_def_neg_state[(proc_id, pid)] = True
            continue

        # Record non-partial rows of partial-only candidates into other_scope
        if et != "other_scope_bid" and (proc_id, pid) in partial_only_candidates and not (
            party and party.get("scope_only_partial") is True
        ):
            ex_c, _, _, _, _ = event_count_meta.get(eid, (None, None, None, None, ""))
            other_scope.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rval,
                "event_id": eid,
                "row": row_num,
                "when": when_disp,
                "sort_date": iso_str(sort_d),
                "date_from": iso_str(from_d),
                "date_to": iso_str(to_d),
                "party_id": pid,
                "who": _who(pid),
                "unit": spec.unit_key(_who(pid)),
                "type": btype_excel,
                "event_type": et,
                "event": spec.EVENT_TYPE_TO_EXCEL[et],
                "reason": "partial-only candidate (also in participation)",
                "scope": "",
                "consideration": "",
                "count": ex_c,
                "price_low": None,
                "price_high": None,
                "stock_pct": "",
                "stock_kind": "",
                "all_cash": None,
                "cvr_earnout": "",
                "formality": "",
                "conditions": "",
                "due_diligence": "",
                "financing": "",
                "regulatory": "",
                "antitrust": "",
                "exclusivity": "",
                "flag": flag_fn(eid),
                "note": str(ev.get("note") or ""),
                "quote": str(ev.get("quote") or ""),
                "page": str(ev.get("page") or ""),
            })
            continue

        if et not in spec.BID_EVENT_TYPES:
            continue

        # ---- Other-scope bid (isolated from whole-company state) ----
        if et == "other_scope_bid":
            cond = ev.get("conditions") or {}
            basis_doc = bool(ev.get("has_agreement_markup") is True and ev.get("markup_withdrawn") is not True)
            basis_def = False
            if is_cohort and ev.get("mixed_cohort_formality") is True:
                t0 = ""
                formality_excel = "Unclear"
            else:
                t0 = "Formal" if basis_doc else "Informal"
                formality_excel = t0
            cond_level, h1, h2, h3 = derive_conditions(cond, t0=t0, is_cohort=is_cohort)
            heavy_triggers = "; ".join(tag for tag, flag in (("H1", h1), ("H2", h2), ("H3", h3)) if flag)
            stock_pct, stock_kind, stock_lo, stock_hi, ac = unpack_stock(ev.get("stock"))
            cvr_earnout, cvr_unq, cvr_val, cvr_terms, cvr_cp, _, _, _ = unpack_cvr_and_package(
                ev.get("cvr"), None, None, "not_available"
            )
            dd_ex = spec.DUE_DILIGENCE_TO_EXCEL.get(cond.get("due_diligence", "not_stated"), "Not stated")
            fin_ex = spec.FINANCING_TO_EXCEL.get(cond.get("financing", "not_stated"), "Not stated")
            reg_ex = spec.REGULATORY_TO_EXCEL.get(cond.get("regulatory", "not_stated"), "Not stated")
            anti_ex = "Y" if cond.get("antitrust") is True else ""
            excl_ex = spec.EXCLUSIVITY_TO_EXCEL.get(cond.get("exclusivity", "not_stated"), "Not stated")
            os_obj = ev.get("other_scope") or {}
            ex_c, _, _, _, _ = event_count_meta.get(eid, (1 if role == "bidder" else None, 1, 1, 1, "exact"))

            event_bid_meta[eid] = {
                "price_low": None,
                "price_high": None,
                "price_point": None,
                "upfront_price_kind": "not_available",
                "unpriced_basis": "",
                "stock_pct": stock_pct,
                "stock_kind": stock_kind,
                "stock_lo": stock_lo,
                "stock_hi": stock_hi,
                "all_cash": ac,
                "cvr_earnout": cvr_earnout,
                "cvr_unquantified": cvr_unq,
                "cvr_value": cvr_val,
                "cvr_terms": cvr_terms,
                "cvr_cohort_partial": cvr_cp,
                "package_low": None,
                "package_high": None,
                "package_basis": "missing: other-scope bid",
                "formality": formality_excel,
                "t0": t0,
                "basis_documents": int(basis_doc),
                "basis_final_round": 0,
                "basis_definitive_neg": int(basis_def),
                "conditions": cond_level,
                "h1_financing": h1,
                "h2_diligence_2wk": h2,
                "h3_walkaway": h3,
                "heavy_triggers": heavy_triggers,
                "due_diligence": dd_ex,
                "financing": fin_ex,
                "regulatory": reg_ex,
                "antitrust": anti_ex,
                "exclusivity": excl_ex,
                "other_scope_text": str(os_obj.get("scope") or ""),
                "other_scope_consideration": str(os_obj.get("consideration") or ""),
            }
            other_scope.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rval,
                "event_id": eid,
                "row": row_num,
                "when": when_disp,
                "sort_date": iso_str(sort_d),
                "date_from": iso_str(from_d),
                "date_to": iso_str(to_d),
                "party_id": pid,
                "who": _who(pid),
                "unit": spec.unit_key(_who(pid)),
                "type": btype_excel,
                "event_type": et,
                "event": spec.EVENT_TYPE_TO_EXCEL[et],
                "reason": "Other-scope bid",
                "scope": str(os_obj.get("scope") or ""),
                "consideration": str(os_obj.get("consideration") or ""),
                "count": ex_c,
                "price_low": None,
                "price_high": None,
                "stock_pct": stock_pct,
                "stock_kind": stock_kind,
                "all_cash": ac,
                "cvr_earnout": cvr_earnout,
                "formality": formality_excel,
                "conditions": cond_level,
                "due_diligence": dd_ex,
                "financing": fin_ex,
                "regulatory": reg_ex,
                "antitrust": anti_ex,
                "exclusivity": excl_ex,
                "flag": flag_fn(eid),
                "note": str(ev.get("note") or ""),
                "quote": str(ev.get("quote") or ""),
                "page": str(ev.get("page") or ""),
            })
            continue

        # ---- Whole-company bid ----
        terms = resolved_terms.get(eid, {})
        price_low, price_high, price_point, price_kind = unpack_upfront(terms.get("upfront"))
        usable = price_kind in USABLE_PRICE_KINDS
        unpriced_basis = str(terms.get("unpriced_basis") or "")
        stock_pct, stock_kind, stock_lo, stock_hi, ac = unpack_stock(terms.get("stock"))
        if ac in (0, 1):
            active_all_cash[(proc_id, pid)] = ac
            ac_persist: int | None = ac
        elif stock_kind == "varies":
            active_all_cash.pop((proc_id, pid), None)
            ac_persist = None
        elif ac is None and stock_kind in {"not_stated", "blank"}:
            ac_persist = active_all_cash.get((proc_id, pid))
        else:
            ac_persist = ac
        (
            cvr_earnout,
            cvr_unq,
            cvr_val,
            cvr_terms,
            cvr_cp,
            pkg_lo,
            pkg_hi,
            pkg_basis,
        ) = unpack_cvr_and_package(terms.get("cvr"), price_low, price_high, price_kind)

        # Route 1: basis_documents
        if ev.get("markup_withdrawn") is True:
            active_markup[(proc_id, pid)] = False
        has_markup = (ev.get("has_agreement_markup") is True) and (ev.get("markup_withdrawn") is not True)
        basis_documents = has_markup or active_markup.get((proc_id, pid), False)
        if has_markup:
            active_markup[(proc_id, pid)] = True

        # Route 2: basis_final_round (uses time-scoped ancestors_at from Stage 2!)
        rnd_obj = round_by_id.get(rid) if rid else None
        rnd_finality_code = str(rnd_obj.get("finality", "")) if rnd_obj else ""
        rnd_finality_excel = spec.FINALITY_TO_EXCEL.get(rnd_finality_code, "")
        unit_anc = ancestors_at.get(eid, frozenset()) if ancestors_at is not None else ancestors.get((proc_id, pid), set())
        invited_ok = True
        if rid:
            inv_set = round_invited_or_admitted[rid]
            excl_set = round_excluded[rid]
            if pid in excl_set:
                invited_ok = False
            elif pid in inv_set:
                invited_ok = True
            elif bool(unit_anc & excl_set):
                invited_ok = False
            elif bool(unit_anc & inv_set):
                invited_ok = True
            elif round_has_explicit_invite.get(rid, False):
                invited_ok = False
        basis_final_round = (
            bool(rid)
            and rnd_finality_code == "announced_final"
            and ev.get("uninvited") is not True
            and invited_ok
        )

        # Route 3: basis_definitive_neg (persists within unbroken spell until exit; pure structural triggers)
        basis_definitive_neg = in_def_neg_state.get((proc_id, pid), False) or any(
            in_def_neg_state.get((proc_id, a), False) for a in unit_anc
        )

        if is_cohort and ev.get("mixed_cohort_formality") is True:
            t0 = ""
            formality_excel = "Unclear"
        else:
            t0 = "Formal" if (basis_documents or basis_final_round or basis_definitive_neg) else "Informal"
            formality_excel = t0

        cond = ev.get("conditions") or {}
        cond_level, h1, h2, h3 = derive_conditions(cond, t0=t0, is_cohort=is_cohort)
        heavy_triggers = "; ".join(tag for tag, flag in (("H1", h1), ("H2", h2), ("H3", h3)) if flag)
        dd_ex = spec.DUE_DILIGENCE_TO_EXCEL.get(cond.get("due_diligence", "not_stated"), "Not stated")
        raw_fin = str(cond.get("financing", "not_stated"))
        fin_ex = spec.FINANCING_TO_EXCEL.get(raw_fin, "Not stated")
        reg_ex = spec.REGULATORY_TO_EXCEL.get(cond.get("regulatory", "not_stated"), "Not stated")
        anti_ex = "Y" if cond.get("antitrust") is True else ""
        excl_ex = spec.EXCLUSIVITY_TO_EXCEL.get(cond.get("exclusivity", "not_stated"), "Not stated")

        if raw_fin == "contingent":
            active_fin_contingent[(proc_id, pid)] = True
            fin_persist_code = "contingent"
        elif raw_fin in {"committed", "not_needed"}:
            active_fin_contingent[(proc_id, pid)] = False
            fin_persist_code = raw_fin
        elif raw_fin == "not_stated" and active_fin_contingent.get((proc_id, pid), False):
            fin_persist_code = "contingent"
        else:
            fin_persist_code = raw_fin
        fin_persist_ex = spec.FINANCING_TO_EXCEL.get(fin_persist_code, "Not stated")
        cond_fin_persist, _, _, _ = derive_conditions(
            {**cond, "financing": fin_persist_code}, t0=t0, is_cohort=is_cohort
        )
        t1_fin_persist = reading(t0, cond_fin_persist != "Heavy")

        t1 = reading(t0, cond_level != "Heavy")
        t1u = reading(t0, cond_level in {"None", "Light"})
        t2 = reading(t0, price_kind in T2_FORMAL_PRICE_KINDS)
        t1_t2 = reading(t0, cond_level != "Heavy" and price_kind in T2_FORMAL_PRICE_KINDS)
        t3 = reading(t0, isinstance(rval, int) and rval >= 1 and rnd_finality_code in FINAL_ROUND_FINALITIES)
        reading_map = {"T0": t0, "T1": t1, "T1u": t1u, "T2": t2, "T1_T2": t1_t2, "T3": t3}
        current_formal = {r_name for r_name in FORMALITY_READINGS if reading_map[r_name] == "Formal"}

        price_key = (price_low, price_high, cvr_earnout, cvr_val)
        has_price = (price_low, price_high) != (None, None)

        same_offer_as: str | None = terms.get("effective_same_offer_as") or ev.get("same_offer_as")
        same_offer_of: int | None = eid_to_row.get(same_offer_as) if same_offer_as else None
        returns_to_older = False
        after_reentry = False
        same_offer_valid = False
        source_ev: dict[str, Any] | None = None
        source_pid = ""
        source_pk: tuple[Any, ...] | None = None

        if ev.get("reaffirms_prior") is True and same_offer_as is None:
            audit.add(
                "high",
                "bid.same_offer_invalid",
                f"reaffirms_prior on {eid} has no prior standing whole-company bid of {_who(pid)} in process {pnum}.",
                process_id=proc_id,
                process=pnum,
                round_id=rid,
                round_val=rval,
                event_id=eid,
                row=row_num,
                party_id=pid,
                who=_who(pid),
            )

        if same_offer_as is not None:
            source_ev = bid_by_eid.get(same_offer_as)
            source_pid = source_ev["party_id"] if source_ev is not None else ""
            same_unit = (source_pid == pid) or (source_pid in unit_anc)
            source_row = eid_to_row.get(same_offer_as)
            if (
                source_ev is None
                or source_ev["process_id"] != proc_id
                or not same_unit
                or source_row is None
                or source_row >= row_num
            ):
                audit.add(
                    "high",
                    "bid.same_offer_invalid",
                    f"same_offer_as={same_offer_as!r} does not point to an earlier whole-company bid of {_who(pid)} in process {pnum}.",
                    process_id=proc_id,
                    process=pnum,
                    round_id=rid,
                    round_val=rval,
                    event_id=eid,
                    row=row_num,
                    party_id=pid,
                    who=_who(pid),
                )
            else:
                same_offer_valid = True
                source_pk = bid_price_key_by_eid.get(same_offer_as)
                reset_rows = [
                    r
                    for r in (
                        spell_reset.get((proc_id, pid)),
                        spell_reset.get((proc_id, source_pid)) if source_pid else None,
                    )
                    if r is not None
                ]
                latest_reset = max(reset_rows) if reset_rows else None
                if latest_reset is not None and source_row < latest_reset:
                    after_reentry = True
                    audit.add(
                        "medium",
                        "bid.same_offer_across_reentry",
                        f"same_offer_as={same_offer_as!r} (#{source_row}) precedes exit/re-entry spell reset at #{latest_reset}; "
                        "treated as a fresh post-re-entry price observation.",
                        process_id=proc_id,
                        process=pnum,
                        round_id=rid,
                        round_val=rval,
                        event_id=eid,
                        row=row_num,
                        party_id=pid,
                        who=_who(pid),
                    )
                else:
                    between = last_priced.get((proc_id, pid)) or (
                        last_priced.get((proc_id, source_pid)) if source_pid else None
                    )
                    if between is not None and between[0] > source_row and between[1] != price_key:
                        returns_to_older = True
                        audit.add(
                            "high",
                            "bid.returns_to_older_via_same_offer",
                            f"same_offer_as={same_offer_as!r} follows #{between[0]} at a different price; "
                            "counted as a return to an older price (new price observation).",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )

        prior_pk = previous_price_key.get((proc_id, pid))
        same_price_revision = (
            "Y"
            if (
                et == "bid"
                and same_offer_as is None
                and prior_pk is not None
                and has_price
                and price_key == prior_pk
            )
            else ""
        )

        formal_upgrade_by_r: dict[str, int] = {r_name: 0 for r_name in FORMALITY_READINGS}
        if usable:
            streak = price_streak.get((proc_id, pid))
            source_matches_price = same_offer_valid and source_pk is not None and source_pk == price_key
            if streak is None and source_matches_price and source_pid in unit_anc:
                streak = (price_key, set(bid_readings_by_eid.get(same_offer_as or "", set())))
            same_price_streak = (not returns_to_older) and (not after_reentry) and (
                (streak is not None and streak[0] == price_key) or source_matches_price
            )
            if same_price_streak:
                seen_formal = (
                    set(streak[1])
                    if (streak is not None and streak[0] == price_key)
                    else set(bid_readings_by_eid.get(same_offer_as or "", set()))
                )
                for r_name in FORMALITY_READINGS:
                    if reading_map[r_name] == "Formal" and r_name not in seen_formal:
                        formal_upgrade_by_r[r_name] = 1
                price_streak[(proc_id, pid)] = (price_key, seen_formal | current_formal)
            else:
                price_streak[(proc_id, pid)] = (price_key, set(current_formal))

        if has_price:
            previous_price_key[(proc_id, pid)] = price_key
            seen_price_keys[(proc_id, pid)].add(price_key)
            last_priced[(proc_id, pid)] = (row_num, price_key)
        bid_by_eid[eid] = ev
        bid_price_key_by_eid[eid] = price_key
        bid_readings_by_eid[eid] = set(current_formal)

        price_obs_terms_by_r: dict[str, int] = {}
        price_obs_new_by_r: dict[str, int] = {}
        for r_name in FORMALITY_READINGS:
            fu_r = formal_upgrade_by_r[r_name]
            price_obs_terms_by_r[r_name] = int(
                usable
                and (
                    (same_offer_as is None and not same_price_revision)
                    or returns_to_older
                    or after_reentry
                    or fu_r == 1
                )
            )
            price_obs_new_by_r[r_name] = int(
                usable and (same_offer_as is None or returns_to_older or after_reentry or fu_r == 1)
            )

        formal_upgrade_any = int(any(formal_upgrade_by_r.values()))
        formal_upgrade_readings = ";".join(
            r_name for r_name in FORMALITY_READINGS if formal_upgrade_by_r[r_name] == 1
        )
        live_lo, live_hi, live_pt = live_at.get(eid, (None, None, None))
        if (
            rval != "post"
            and status_at.get(eid) != "won"
            and not (ev.get("uninvited") is True and status_at.get(eid) == "exited")
            and (live_lo == 0 or live_hi == 0 or live_pt == 0)
        ):
            audit.add(
                "high",
                "block.zero_live_units",
                f"Pre-signing whole-company bid by {_who(pid)} with zero live units "
                f"(live [{live_lo}, {live_hi}], point {live_pt}).",
                process_id=proc_id,
                process=pnum,
                round_id=rid,
                round_val=rval,
                event_id=eid,
                row=row_num,
                party_id=pid,
                who=_who(pid),
            )

        ex_c, c_lo, c_hi, _, _ = event_count_meta.get(eid, (1, 1, 1, 1, "exact"))
        event_bid_meta[eid] = {
            "price_low": price_low,
            "price_high": price_high,
            "price_point": price_point,
            "upfront_price_kind": price_kind,
            "unpriced_basis": unpriced_basis,
            "stock_pct": stock_pct,
            "stock_kind": stock_kind,
            "stock_lo": stock_lo,
            "stock_hi": stock_hi,
            "all_cash": ac,
            "cvr_earnout": cvr_earnout,
            "cvr_unquantified": cvr_unq,
            "cvr_value": cvr_val,
            "cvr_terms": cvr_terms,
            "cvr_cohort_partial": cvr_cp,
            "package_low": pkg_lo,
            "package_high": pkg_hi,
            "package_basis": pkg_basis,
            "formality": formality_excel,
            "t0": t0,
            "basis_documents": int(basis_documents),
            "basis_final_round": int(basis_final_round),
            "basis_definitive_neg": int(basis_definitive_neg),
            "conditions": cond_level,
            "h1_financing": h1,
            "h2_diligence_2wk": h2,
            "h3_walkaway": h3,
            "heavy_triggers": heavy_triggers,
            "due_diligence": dd_ex,
            "financing": fin_ex,
            "regulatory": reg_ex,
            "antitrust": anti_ex,
            "exclusivity": excl_ex,
            "other_scope_text": "",
            "other_scope_consideration": "",
            "effective_same_offer_as": same_offer_as or "",
        }

        bids.append({
            "deal": deal_slug,
            "process_id": proc_id,
            "process": pnum,
            "round_id": rid,
            "round": rval,
            "event_id": eid,
            "row": row_num,
            "when": when_disp,
            "sort_date": iso_str(sort_d),
            "date_from": iso_str(from_d),
            "date_to": iso_str(to_d),
            "party_id": pid,
            "who": _who(pid),
            "unit": spec.unit_key(_who(pid)),
            "type": btype_excel,
            "event_type": et,
            "event": spec.EVENT_TYPE_TO_EXCEL[et],
            "count": ex_c,
            "count_lo": c_lo,
            "count_hi": c_hi,
            "price_low": price_low,
            "price_high": price_high,
            "price_point": price_point,
            "upfront_price_kind": price_kind,
            "unpriced_basis": unpriced_basis,
            "cvr_earnout": cvr_earnout,
            "cvr_unquantified": cvr_unq,
            "cvr_value": cvr_val,
            "cvr_terms": cvr_terms,
            "cvr_cohort_partial": cvr_cp,
            "package_low": pkg_lo,
            "package_high": pkg_hi,
            "package_basis": pkg_basis,
            "stock_pct": stock_pct,
            "stock_kind": stock_kind,
            "stock_lo": stock_lo,
            "stock_hi": stock_hi,
            "all_cash": ac,
            "all_cash_persistent": ac_persist,
            "formality": formality_excel,
            "basis_documents": int(basis_documents),
            "basis_final_round": int(basis_final_round),
            "basis_definitive_neg": int(basis_definitive_neg),
            "conditions": cond_level,
            "h1_financing": h1,
            "h2_diligence_2wk": h2,
            "h3_walkaway": h3,
            "due_diligence": dd_ex,
            "financing": fin_ex,
            "regulatory": reg_ex,
            "antitrust": anti_ex,
            "exclusivity": excl_ex,
            "inferred": "Y" if ev.get("inferred") is True else "",
            "flag": flag_fn(eid),
            "same_offer_as": same_offer_as or "",
            "same_offer_of": same_offer_of,
            "alternative_to": str(ev.get("alternative_to") or ""),
            "returns_to_older_price": int(returns_to_older),
            "same_price_revision": same_price_revision,
            **{f"formal_upgrade__{r_name}": formal_upgrade_by_r[r_name] for r_name in FORMALITY_READINGS},
            "formal_upgrade": formal_upgrade_by_r["T1"],
            "formal_upgrade_any": formal_upgrade_any,
            "formal_upgrade_readings": formal_upgrade_readings,
            **{f"price_obs_terms__{r_name}": price_obs_terms_by_r[r_name] for r_name in FORMALITY_READINGS},
            **{f"price_obs_new__{r_name}": price_obs_new_by_r[r_name] for r_name in FORMALITY_READINGS},
            "price_obs__same_price_as_new": price_obs_new_by_r["T1"],
            "price_obs__same_price_as_terms": price_obs_terms_by_r["T1"],
            "round_finality": rnd_finality_excel,
            "T0": t0,
            "T1": t1,
            "T1u": t1u,
            "T2": t2,
            "T1_T2": t1_t2,
            "T3": t3,
            "financing_persistent": fin_persist_ex,
            "conditions_fin_persist": cond_fin_persist,
            "T1_fin_persist": t1_fin_persist,
            "live_lo": live_lo,
            "live_hi": live_hi,
            "live_point": live_pt,
            "note": str(ev.get("note") or ""),
            "quote": str(ev.get("quote") or ""),
            "page": str(ev.get("page") or ""),
        })

    return bids, other_scope, event_bid_meta


__all__ = [
    "FINAL_ROUND_FINALITIES",
    "FORMALITY_READINGS",
    "NON_SPLIT_PROPAGATE_ACTIONS",
    "T2_FORMAL_PRICE_KINDS",
    "USABLE_PRICE_KINDS",
    "derive_bids",
    "derive_conditions",
    "reading",
    "unpack_cvr_and_package",
    "unpack_stock",
    "unpack_upfront",
    "valid_pos_num",
]
