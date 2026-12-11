"""Pass 4 Canonical Layer-3 Table Schemas & Builders (SSOT for ``store.py`` / ``project.py``)."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Callable

from . import spec
from .bids import FORMALITY_READINGS, valid_pos_num
from .participation import (
    AuditCollector,
    count_bounds,
    event_when_display,
    iso_str,
    live_of,
    mmddyyyy,
)


INITIATION_CODE_TO_EXCEL: dict[str, str] = {
    "target": "target-led",
    "bidder": "bidder-led",
    "mixed": "mixed",
    "activist": "activist-influenced",
}
INITIATION_EXCEL_TO_CODE: dict[str, str] = {v: k for k, v in INITIATION_CODE_TO_EXCEL.items()}

PRICE_UNIT_DISPLAY: dict[str, str] = {
    "per_share": "per share",
    "per_unit": "per unit",
    "aggregate_equity": "aggregate equity value",
    "aggregate_ev": "aggregate enterprise value",
    "exchange_ratio": "exchange ratio",
    "other": "other",
}

READINGS_MANIFEST: dict[str, Any] = {
    "computed": list(FORMALITY_READINGS),
    "all_cash_from": "stock",
    "package": "upfront + CVR/earnout max_value; package_basis documents each sum (Decision D)",
    "default": "T1",
}

SWITCHES: list[dict[str, Any]] = [
    {
        "id": "count_ranges",
        "source": "Decision A",
        "default": "bounds",
        "question": "How estimation uses counts that are stated ranges or bounds.",
        "variants": {
            "bounds": "live_lo, live_hi (and count_lo, count_hi): honest hard bounds; stated ranges and qualifiers stay ranges",
            "point_approx": "live_point (sensitivity: approx N read as N; nearly N read as max(1, N - 1))",
            "one_bound": "live_lo or live_hi alone",
        },
    },
    {
        "id": "unclear",
        "source": "Decision B.1",
        "default": "T1",
        "question": "How Unclear and Not stated values are treated.",
        "variants": {
            "T1": "Conditions Unclear stays Formal (baseline); mixed cohort Formality is missing; deadline Unclear has class missing",
            "T1u": "Conditions Unclear downgraded to Informal (robustness)",
        },
    },
    {
        "id": "formality_reading",
        "source": "Decision B.1",
        "default": "T1",
        "question": "Which Formality reading is primary.",
        "variants": {
            "T0": "T0 (observable commitment cues)",
            "T1": "T1 (Conditions != Heavy)",
            "T1u": "T1u (Conditions in {None, Light})",
            "T2": "T2 (upfront_price_kind in {point, not_available})",
            "T1_T2": "T1_T2 (T1 AND T2)",
            "T3": "T3 (T0 AND numbered final round)",
        },
    },
    {
        "id": "deadline_outcomes",
        "source": "Decision B.2",
        "default": "de_facto_extended",
        "question": "How Deadline outcome labels map to deadline classes.",
        "variants": {
            "de_facto_extended": "enforced -> hard; extended, extended_late_bid, passed_without_action -> extended; unclear -> missing; none -> no_deadline",
        },
    },
    {
        "id": "same_price_revisions",
        "source": "Decision F",
        "default": "terms_dedup",
        "question": "Whether a same-price revision of terms is a new price observation.",
        "variants": {
            "terms_dedup": "price_obs_terms__R (deduplicates within-stage legal/terms tweaks at same price_key while preserving formal_upgrade__R == 1)",
            "new_observation": "price_obs_new__R (keeps every non-same_offer priced bid plus formal_upgrade__R == 1)",
        },
    },
    {
        "id": "same_offer_restatements",
        "source": "Decision F",
        "default": "upgrades_only",
        "question": "Whether a same_offer_as row enters price observations.",
        "variants": {
            "upgrades_only": "same_offer_as / reaffirms_prior rows enter price_obs_*__R only when formal_upgrade__R == 1 or returns_to_older_price == 1",
            "all_kept": "every bids row",
        },
    },
    {
        "id": "inferred_exits",
        "source": "Decision C",
        "default": "dropout",
        "question": "Whether bidder-side inferred exits enter as dropouts or as censoring (target exclusions are always target_exclusion).",
        "variants": {
            "dropout": "exit__inferred_as_dropout (C1 baseline: bidder withdrew/did_not_submit -> dropout; target exclusions -> target_exclusion)",
            "censoring": "exit__inferred_as_censoring (C2 robustness: bidder inferred exits -> censored, reported -> dropout; target exclusions -> target_exclusion)",
        },
    },
    {
        "id": "estimation_price",
        "source": "Decision D",
        "default": "upfront_plus_cvr_covariate",
        "question": "How upfront prices and contingent CVR/earnout payments enter estimation.",
        "variants": {
            "upfront_plus_cvr_covariate": "Option 3 baseline: upfront price_low/price_high paired with cvr_earnout, cvr_unquantified, and cvr_value",
            "upfront": "price_low, price_high (lambda = 0 robustness)",
            "package": "package_low, package_high (lambda = 1 robustness, compared within one package_basis)",
        },
    },
    {
        "id": "financing_persistence",
        "source": "Decision B.1 / Step 2 robustness",
        "default": "contemporaneous",
        "question": "Whether an earlier uncommitted/contingent financing disclosure persists across later silent revisions within an unbroken participation spell.",
        "variants": {
            "contemporaneous": "financing, conditions, T1 (baseline v1.4: strictly per-communication disclosure; silence stays Not stated)",
            "persistent_contingent": "financing_persistent, conditions_fin_persist, T1_fin_persist (robustness: carries Contingent forward across Not stated revisions until Committed/Not needed or exit/re-entry)",
        },
    },
    {
        "id": "all_cash_persistence",
        "source": "Decision 3 / Policy 1B robustness",
        "default": "contemporaneous",
        "question": "Whether an earlier explicit cash/stock consideration disclosure persists across later silent revisions within an unbroken participation spell.",
        "variants": {
            "contemporaneous": "all_cash (baseline Policy 1A: strictly per-communication disclosure from stock; Not stated stays missing)",
            "persistent_spell": "all_cash_persistent (robustness Policy 1B: carries the most recent explicit all_cash 1/0 forward across Not stated whole-company bids within an unbroken spell until revised or exit/re-entry)",
        },
    },
]


# ---------------------------------------------------------------------------
# Canonical Layer 3 table column schemas (SSOT for store.py / project.py)
# ---------------------------------------------------------------------------
DEAL_COLUMNS: tuple[str, ...] = (
    "deal",
    "schema_version",
    "source_path",
    "target",
    "target_short_name",
    "acquirer_id",
    "acquirer",
    "acquirer_type",
    "agreed_price",
    "agreed_upfront_price",
    "agreed_stock_pct",
    "agreed_cvr_max",
    "merger_signed",
    "merger_announced",
    "filing_type",
    "filing_date",
    "filing",
    "background_pages",
    "number_of_processes",
    "earlier_approaches",
    "currency",
    "price_unit",
    "currency_units",
    "target_financial_advisers",
    "target_legal_advisers",
    "initiation",
    "initiation_excel",
    "initiation_recorded",
    "initiation_first_event",
    "initiation_first_row",
    "initiation_first_event_id",
    "initiation_check",
    "auction_screen",
    "auction_status",
    "auction_count_lo",
    "auction_count_hi",
    "auction_met",
    "any_process_auction_met",
    "whole_company_bids",
    "whole_company",
    "estimation_sample",
    "merger_of_equals_rows",
    "whole_bid_count",
    "other_scope_bid_count",
    "formal_bid_count_t1",
    "round_count",
    "event_count",
    "auto_exit_count",
    "question_count",
    "audit_flag_count",
    "account",
)

PROCESS_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "restart_basis",
    "last_acquirer_contact_date",
    "target",
    "acquirer_id",
    "acquirer",
    "acquirer_type",
    "agreed_price",
    "merger_signed",
    "merger_announced",
    "filing",
    "background_pages",
    "number_of_processes",
    "earlier_approaches",
    "currency_units",
    "auction_screen",
    "auction_status",
    "auction_count_lo",
    "auction_count_hi",
    "auction_met",
    "whole_company_bids",
    "whole_company",
    "estimation_sample",
    "initiation",
    "initiation_excel",
    "initiation_recorded",
    "initiation_first_event",
    "initiation_first_row",
    "initiation_first_event_id",
    "initiation_check",
    "merger_of_equals_rows",
)

PARTY_COLUMNS: tuple[str, ...] = (
    "deal",
    "party_id",
    "name",
    "unit",
    "role",
    "bidder_type",
    "bidder_type_excel",
    "scope_only_partial",
    "is_acquirer",
    "aliases",
    "ownership",
    "non_us",
    "advisers",
    "type_bound_note",
    "adviser_client_note",
    "note",
    "whole_bid_count",
    "other_scope_bid_count",
    "formal_bid_count_t1",
    "entered_processes",
)

ROUND_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "round_id",
    "round",
    "opened",
    "opening_trigger",
    "how_opened",
    "finality_code",
    "finality",
    "who_was_in",
    "who_was_in_count",
    "invited_party_ids",
    "due_dates",
    "due_dates_reached",
    "deadline_outcome",
    "deadline_values",
    "deadline_classes",
    "deadline_rows",
    "bids_received",
    "bids_received_count",
    "bidders_bid_lo",
    "bidders_bid_hi",
    "bidders_bid",
    "bids_received_check",
    "live_open_lo",
    "live_open_hi",
    "live_open_point",
    "live_max_hi",
    "admitted_hi",
    "how_it_ended",
    "reported_admitted_note",
)

DEADLINE_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "round_id",
    "round",
    "position",
    "event_id",
    "row",
    "due_date",
    "when",
    "is_reached",
    "due_date_status",
    "deadline_outcome",
    "deadline_outcome_excel",
    "deadline_class",
    "last_late_bid_date",
    "note",
    "quote",
    "page",
)

BID_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "round_id",
    "round",
    "event_id",
    "row",
    "when",
    "sort_date",
    "date_from",
    "date_to",
    "party_id",
    "who",
    "unit",
    "type",
    "event_type",
    "event",
    "count",
    "count_lo",
    "count_hi",
    "price_low",
    "price_high",
    "price_point",
    "upfront_price_kind",
    "unpriced_basis",
    "cvr_earnout",
    "cvr_unquantified",
    "cvr_value",
    "cvr_terms",
    "cvr_cohort_partial",
    "package_low",
    "package_high",
    "package_basis",
    "stock_pct",
    "stock_kind",
    "stock_lo",
    "stock_hi",
    "all_cash",
    "all_cash_persistent",
    "formality",
    "basis_documents",
    "basis_final_round",
    "basis_definitive_neg",
    "conditions",
    "h1_financing",
    "h2_diligence_2wk",
    "h3_walkaway",
    "due_diligence",
    "financing",
    "regulatory",
    "antitrust",
    "exclusivity",
    "inferred",
    "flag",
    "same_offer_as",
    "same_offer_of",
    "alternative_to",
    "returns_to_older_price",
    "same_price_revision",
    "formal_upgrade__T0",
    "formal_upgrade__T1",
    "formal_upgrade__T1u",
    "formal_upgrade__T2",
    "formal_upgrade__T1_T2",
    "formal_upgrade__T3",
    "formal_upgrade",
    "formal_upgrade_any",
    "formal_upgrade_readings",
    "price_obs_terms__T0",
    "price_obs_terms__T1",
    "price_obs_terms__T1u",
    "price_obs_terms__T2",
    "price_obs_terms__T1_T2",
    "price_obs_terms__T3",
    "price_obs_new__T0",
    "price_obs_new__T1",
    "price_obs_new__T1u",
    "price_obs_new__T2",
    "price_obs_new__T1_T2",
    "price_obs_new__T3",
    "price_obs__same_price_as_new",
    "price_obs__same_price_as_terms",
    "round_finality",
    "T0",
    "T1",
    "T1u",
    "T2",
    "T1_T2",
    "T3",
    "financing_persistent",
    "conditions_fin_persist",
    "T1_fin_persist",
    "live_lo",
    "live_hi",
    "live_point",
    "note",
    "quote",
    "page",
)

OTHER_SCOPE_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "round_id",
    "round",
    "event_id",
    "row",
    "when",
    "sort_date",
    "date_from",
    "date_to",
    "party_id",
    "who",
    "unit",
    "type",
    "event_type",
    "event",
    "reason",
    "scope",
    "consideration",
    "count",
    "price_low",
    "price_high",
    "stock_pct",
    "stock_kind",
    "all_cash",
    "cvr_earnout",
    "formality",
    "conditions",
    "due_diligence",
    "financing",
    "regulatory",
    "antitrust",
    "exclusivity",
    "flag",
    "note",
    "quote",
    "page",
)

PARTICIPATION_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "round_id",
    "round",
    "event_id",
    "row",
    "when",
    "sort_date",
    "date_from",
    "date_to",
    "party_id",
    "who",
    "unit",
    "type",
    "event_type",
    "event",
    "change",
    "inferred",
    "exit_inferred",
    "exit_actor",
    "exit_source",
    "inferred_basis",
    "exit_reason",
    "exit__inferred_as_dropout",
    "exit__inferred_as_censoring",
    "count_kind",
    "count_lo",
    "count_hi",
    "count_point",
    "delta_lo",
    "delta_hi",
    "delta_point",
    "live_lo",
    "live_hi",
    "live_point",
    "flag",
    "note",
)

INFO_ACCESS_COLUMNS: tuple[str, ...] = (
    "deal",
    "process_id",
    "process",
    "round_id",
    "round",
    "event_id",
    "row",
    "when",
    "sort_date",
    "date_from",
    "date_to",
    "party_id",
    "who",
    "info_kind",
    "recipient_party_ids",
    "recipient_names",
    "recipient_count",
    "excluded_party_ids",
    "excluded_names",
    "excluded_count",
    "live_lo",
    "live_hi",
    "live_point",
    "note",
    "quote",
    "page",
)

EVENT_COLUMNS: tuple[str, ...] = (
    "deal",
    "event_id",
    "row",
    "is_synthetic",
    "source_event_id",
    "process_id",
    "process",
    "round_id",
    "round",
    "stage",
    "when",
    "sort_date",
    "date_from",
    "date_to",
    "sort_date_raised",
    "party_id",
    "who",
    "unit",
    "party_role",
    "type",
    "event_type",
    "event",
    "price_low",
    "price_high",
    "price_point",
    "upfront_price_kind",
    "unpriced_basis",
    "stock_pct",
    "stock_kind",
    "stock_lo",
    "stock_hi",
    "all_cash",
    "cvr_earnout",
    "cvr_unquantified",
    "cvr_value",
    "cvr_terms",
    "cvr_cohort_partial",
    "package_low",
    "package_high",
    "package_basis",
    "formality",
    "t0",
    "basis_documents",
    "basis_final_round",
    "basis_definitive_neg",
    "conditions",
    "h1_financing",
    "h2_diligence_2wk",
    "h3_walkaway",
    "heavy_triggers",
    "due_diligence",
    "financing",
    "regulatory",
    "antitrust",
    "exclusivity",
    "count",
    "count_kind",
    "count_lo",
    "count_hi",
    "count_point",
    "exit_reason_code",
    "exit_reason",
    "exit_actor",
    "exit_source",
    "inferred",
    "inferred_basis",
    "exit__inferred_as_dropout",
    "exit__inferred_as_censoring",
    "same_offer_as",
    "same_offer_of",
    "alternative_to",
    "alternative_to_row",
    "other_scope_text",
    "other_scope_consideration",
    "activist_stance",
    "exclusivity_action",
    "exclusivity_days",
    "material_kind",
    "info_kind",
    "deadline_outcome",
    "due_date",
    "due_date_text",
    "due_date_status",
    "last_late_bid_date",
    "sets_due_date",
    "sets_due_date_text",
    "reused_nda",
    "scope_pivot_partial",
    "whole_company_signing",
    "live_lo",
    "live_hi",
    "live_point",
    "flag",
    "note",
    "quote",
    "page",
    "also_pages",
)

QUESTION_COLUMNS: tuple[str, ...] = (
    "deal",
    "question_id",
    "q",
    "kind",
    "question",
    "recommended_answer",
    "why_with_page",
    "rows_affected",
    "what_changes_if_answered_differently",
    "reviewer_note",
    "rationale",
    "pages",
    "event_ids",
    "omitted_source_ref",
)

AUDIT_FLAG_COLUMNS: tuple[str, ...] = (
    "deal",
    "flag_id",
    "priority",
    "code",
    "process_id",
    "process",
    "round_id",
    "round",
    "event_id",
    "row",
    "party_id",
    "who",
    "message",
)

TABLE_SCHEMAS: dict[str, tuple[str, ...]] = {
    "deals": DEAL_COLUMNS,
    "deal_processes": PROCESS_COLUMNS,
    "parties": PARTY_COLUMNS,
    "rounds": ROUND_COLUMNS,
    "deadlines": DEADLINE_COLUMNS,
    "bids": BID_COLUMNS,
    "other_scope": OTHER_SCOPE_COLUMNS,
    "participation": PARTICIPATION_COLUMNS,
    "info_access": INFO_ACCESS_COLUMNS,
    "events": EVENT_COLUMNS,
    "questions": QUESTION_COLUMNS,
    "audit_flags": AUDIT_FLAG_COLUMNS,
}


# ---------------------------------------------------------------------------
# Pass 4a-4f builders
# ---------------------------------------------------------------------------
def build_events_and_info_access(
    unified_events: list[dict[str, Any]],
    *,
    deal_slug: str,
    process_num_by_id: dict[str, int],
    party_by_id: dict[str, dict[str, Any]],
    party_names: dict[str, str],
    eid_to_row: dict[str, int],
    live_at: dict[str, tuple[int, int | None, int | None]],
    event_bid_meta: dict[str, dict[str, Any]],
    event_count_meta: dict[str, tuple[int | None, int | None, int | None, int | None, str]],
    event_exit_meta: dict[str, dict[str, Any]],
    flag_fn: Callable[[str], str],
    round_val_fn: Callable[[dict[str, Any]], Any],
    due_status_by_eid: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Pass 4a: build unified ``events`` and ``info_access`` tables."""
    ev_dates = spec.resolve_events_dates(unified_events)
    due_st_map = due_status_by_eid or {}
    derived_events: list[dict[str, Any]] = []
    info_access: list[dict[str, Any]] = []

    def _who(pid: str) -> str:
        return party_names.get(pid, pid)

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
        role = party.get("role") if party else "target"
        btype_excel = (
            spec.BIDDER_TYPE_TO_EXCEL.get(str(party.get("bidder_type", "")), "")
            if party and role in spec.BIDDER_ROLES
            else ""
        )
        sort_d, from_d, to_d = ev_dates[ev_idx]
        when_disp = event_when_display(ev, sort_d)
        live_lo, live_hi, live_pt = live_at.get(eid, (None, None, None))

        bmeta = event_bid_meta.get(eid, {})
        ex_c, c_lo, c_hi, c_pt, c_kind = event_count_meta.get(eid, (None, None, None, None, ""))
        emeta = event_exit_meta.get(eid, {})

        if et == "differential_info":
            recips = list(ev.get("recipient_party_ids") or ())
            excls = list(ev.get("excluded_party_ids") or ())
            info_access.append({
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
                "info_kind": str(ev.get("info_kind") or "other"),
                "recipient_party_ids": "; ".join(recips),
                "recipient_names": "; ".join(_who(x) for x in recips),
                "recipient_count": len(recips),
                "excluded_party_ids": "; ".join(excls),
                "excluded_names": "; ".join(_who(x) for x in excls),
                "excluded_count": len(excls),
                "live_lo": live_lo,
                "live_hi": live_hi,
                "live_point": live_pt,
                "note": str(ev.get("note") or ""),
                "quote": str(ev.get("quote") or ""),
                "page": str(ev.get("page") or ""),
            })

        same_ref = bmeta.get("effective_same_offer_as") or ev.get("same_offer_as")
        alt_ref = ev.get("alternative_to")
        derived_events.append({
            "deal": deal_slug,
            "event_id": eid,
            "row": row_num,
            "is_synthetic": int(bool(ev.get("_synthetic"))),
            "source_event_id": str(ev.get("_source_event_id") or ""),
            "process_id": proc_id,
            "process": pnum,
            "round_id": rid,
            "round": rval,
            "stage": str(ev.get("stage") or ""),
            "when": when_disp,
            "sort_date": iso_str(sort_d),
            "date_from": iso_str(from_d),
            "date_to": iso_str(to_d),
            "sort_date_raised": 0,
            "party_id": pid,
            "who": _who(pid),
            "unit": spec.unit_key(_who(pid)),
            "party_role": role,
            "type": btype_excel,
            "event_type": et,
            "event": spec.EVENT_TYPE_TO_EXCEL[et],
            "price_low": bmeta.get("price_low"),
            "price_high": bmeta.get("price_high"),
            "price_point": bmeta.get("price_point"),
            "upfront_price_kind": bmeta.get("upfront_price_kind", ""),
            "unpriced_basis": bmeta.get("unpriced_basis", ""),
            "stock_pct": bmeta.get("stock_pct", ""),
            "stock_kind": bmeta.get("stock_kind", ""),
            "stock_lo": bmeta.get("stock_lo"),
            "stock_hi": bmeta.get("stock_hi"),
            "all_cash": bmeta.get("all_cash"),
            "cvr_earnout": bmeta.get("cvr_earnout", ""),
            "cvr_unquantified": bmeta.get("cvr_unquantified", 0) if bmeta else None,
            "cvr_value": bmeta.get("cvr_value"),
            "cvr_terms": bmeta.get("cvr_terms", ""),
            "cvr_cohort_partial": bmeta.get("cvr_cohort_partial", 0) if bmeta else None,
            "package_low": bmeta.get("package_low"),
            "package_high": bmeta.get("package_high"),
            "package_basis": bmeta.get("package_basis", ""),
            "formality": bmeta.get("formality", ""),
            "t0": bmeta.get("t0", ""),
            "basis_documents": bmeta.get("basis_documents"),
            "basis_final_round": bmeta.get("basis_final_round"),
            "basis_definitive_neg": bmeta.get("basis_definitive_neg"),
            "conditions": bmeta.get("conditions", ""),
            "h1_financing": bmeta.get("h1_financing"),
            "h2_diligence_2wk": bmeta.get("h2_diligence_2wk"),
            "h3_walkaway": bmeta.get("h3_walkaway"),
            "heavy_triggers": bmeta.get("heavy_triggers", ""),
            "due_diligence": bmeta.get("due_diligence", ""),
            "financing": bmeta.get("financing", ""),
            "regulatory": bmeta.get("regulatory", ""),
            "antitrust": bmeta.get("antitrust", ""),
            "exclusivity": bmeta.get("exclusivity", ""),
            "count": ex_c,
            "count_kind": c_kind,
            "count_lo": c_lo,
            "count_hi": c_hi,
            "count_point": c_pt,
            "exit_reason_code": emeta.get("exit_reason_code", ""),
            "exit_reason": emeta.get("exit_reason", ""),
            "exit_actor": emeta.get("exit_actor", ""),
            "exit_source": emeta.get("exit_source", ""),
            "inferred": "Y" if ev.get("inferred") is True else "",
            "inferred_basis": emeta.get("inferred_basis", ""),
            "exit__inferred_as_dropout": emeta.get("exit__inferred_as_dropout", ""),
            "exit__inferred_as_censoring": emeta.get("exit__inferred_as_censoring", ""),
            "same_offer_as": str(same_ref or ""),
            "same_offer_of": eid_to_row.get(same_ref) if same_ref else None,
            "alternative_to": str(alt_ref or ""),
            "alternative_to_row": eid_to_row.get(alt_ref) if alt_ref else None,
            "other_scope_text": bmeta.get("other_scope_text", ""),
            "other_scope_consideration": bmeta.get("other_scope_consideration", ""),
            "activist_stance": str(ev.get("activist_stance") or ""),
            "exclusivity_action": str(ev.get("exclusivity_action") or ""),
            "exclusivity_days": ev.get("exclusivity_days"),
            "material_kind": str(ev.get("material_kind") or ""),
            "info_kind": str(ev.get("info_kind") or ""),
            "deadline_outcome": str(ev.get("deadline_outcome") or ""),
            "due_date": str(ev.get("due_date") or ""),
            "due_date_text": str(ev.get("due_date_text") or ""),
            "due_date_status": due_st_map.get(eid, ""),
            "last_late_bid_date": str(ev.get("last_late_bid_date") or ""),
            "sets_due_date": "",
            "sets_due_date_text": "",
            "reused_nda": int(ev.get("reused_nda") is True),
            "scope_pivot_partial": int(ev.get("scope_pivot_partial") is True),
            "whole_company_signing": (
                None
                if et != "merger_agreement_signed"
                else (0 if ev.get("partial_signing") is True else 1)
            ),
            "live_lo": live_lo,
            "live_hi": live_hi,
            "live_point": live_pt,
            "flag": flag_fn(eid),
            "note": str(ev.get("note") or ""),
            "quote": str(ev.get("quote") or ""),
            "page": str(ev.get("page") or ""),
            "also_pages": "; ".join(ev.get("also_pages") or ()),
        })

    return derived_events, info_access


def build_deadlines_and_rounds(
    unified_events: list[dict[str, Any]],
    *,
    deal_slug: str,
    raw_processes: list[dict[str, Any]],
    raw_rounds: list[dict[str, Any]],
    process_num_by_id: dict[str, int],
    party_names: dict[str, str],
    eid_to_row: dict[str, int],
    bids: list[dict[str, Any]],
    participation: list[dict[str, Any]],
    live_at: dict[str, tuple[int, int | None, int | None]],
    changed_eids: set[str],
    openings: dict[tuple[str, str], dict[str, Any]],
    opening_reentries: set[tuple[str, str, int]],
    round_val_fn: Callable[[dict[str, Any]], Any],
    filing_date: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Pass 4b: build ``deadlines`` (Decision B.2), ``rounds``, and derived ``due_date_status``."""
    ev_dates = spec.resolve_events_dates(unified_events)
    ev_sort_by_id = {ev["id"]: ev_dates[i][0] for i, ev in enumerate(unified_events)}
    due_status_by_eid: dict[str, str] = {}

    def _who(pid: str) -> str:
        return party_names.get(pid, pid)

    opening_live: dict[tuple[str, str], tuple[int, int | None, int | None]] = {
        k: live_of(s) for k, s in openings.items()
    }
    max_hi: dict[tuple[str, str], int | None] = {k: v[1] for k, v in opening_live.items()}
    for ev in unified_events:
        rid = ev.get("round_id")
        if not rid:
            continue
        rkey = (ev["process_id"], rid)
        if rkey in opening_live and ev["id"] not in changed_eids:
            continue
        hi_now = live_at.get(ev["id"], (None, None, None))[1]
        cur = max_hi.get(rkey, 0)
        max_hi[rkey] = None if (hi_now is None or cur is None) else max(cur, hi_now)

    admitted_most: dict[tuple[str, str], int | None] = {k: v[1] for k, v in opening_live.items()}
    opened_round_keys: set[tuple[str, str]] = set()
    for p_row in participation:
        rid = p_row["round_id"]
        if not rid:
            continue
        rkey = (p_row["process_id"], rid)
        if p_row["change"] == "round opening":
            opened_round_keys.add(rkey)
        elif rkey in opened_round_keys and (
            p_row["change"].startswith("entry")
            or p_row["change"] == "re-entry"
            or (p_row["change"] == "group change" and (p_row.get("delta_hi") or 0) > 0)
        ):
            if (p_row["process_id"], rid, p_row["row"]) in opening_reentries:
                continue
            added_hi = p_row.get("delta_hi")
            cur_adm = admitted_most.get(rkey)
            admitted_most[rkey] = None if (added_hi is None or cur_adm is None) else cur_adm + added_hi

    deadlines: list[dict[str, Any]] = []
    rounds_out: list[dict[str, Any]] = []
    events_by_rid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in unified_events:
        if ev.get("round_id"):
            events_by_rid[ev["round_id"]].append(ev)

    def _fmt_due_item(iso_s: str | None, txt: str | None, status_str: str | None) -> str:
        d_obj = spec.parse_iso_date(iso_s) if iso_s else None
        base = mmddyyyy(d_obj) if d_obj is not None else str(txt or "")
        if not base:
            return ""
        if status_str == "superseded":
            return f"{base} (superseded)"
        if status_str == "future_at_filing":
            return f"{base} (future at filing)"
        return base

    for rnd_obj in raw_rounds:
        rid = rnd_obj["id"]
        proc_id = rnd_obj["process_id"]
        pnum = process_num_by_id[proc_id]
        rnum = int(rnd_obj["round_num"])
        rkey = (proc_id, rid)
        r_evs = events_by_rid.get(rid, [])

        open_ev = next((e for e in r_evs if e["event_type"] == "round_opened"), None)
        open_sort_d = ev_sort_by_id.get(open_ev["id"]) if open_ev else None
        invited_ids = list(open_ev.get("invited_ids") or ()) if open_ev else []

        due_date_parts: list[str] = []
        due_date_seen_iso: set[str] = set()
        unreached_statuses: list[tuple[str, str]] = []
        reached_evs: list[dict[str, Any]] = []

        # Derive due_date_status automatically for deadline_set / deadline_revised events in r_evs
        reached_iso_dates = {
            ev_sort_by_id[e["id"]].isoformat()
            for e in r_evs
            if e["event_type"] == "deadline" and ev_sort_by_id.get(e["id"]) is not None
        }
        for r_i, ev in enumerate(r_evs):
            et = ev["event_type"]
            if et in {"deadline_set", "deadline_revised"}:
                d_iso, d_txt = ev.get("due_date"), ev.get("due_date_text")
                d_obj = spec.parse_iso_date(d_iso) if isinstance(d_iso, str) else None
                later_revised = any(
                    r_evs[k]["event_type"] in {"deadline_set", "deadline_revised"}
                    for k in range(r_i + 1, len(r_evs))
                )
                reached_before_next_set = bool(d_iso and d_iso in reached_iso_dates)
                if later_revised and not reached_before_next_set:
                    st: str | None = "superseded"
                elif filing_date is not None and d_obj is not None and d_obj > filing_date and not reached_before_next_set:
                    st = "future_at_filing"
                else:
                    st = None
                if st:
                    due_status_by_eid[ev["id"]] = st
                part = _fmt_due_item(d_iso, d_txt, st)
                if part:
                    due_date_parts.append(part)
                if d_iso:
                    due_date_seen_iso.add(d_iso)
                if d_iso or d_txt:
                    unreached_statuses.append((d_iso or d_txt or "", st or "not_reached"))
            elif et == "deadline":
                reached_evs.append(ev)
                d_sort = ev_sort_by_id.get(ev["id"])
                if d_sort is not None and d_sort.isoformat() not in due_date_seen_iso:
                    due_date_parts.append(mmddyyyy(d_sort))
                    due_date_seen_iso.add(d_sort.isoformat())

        reached_dates_mmdd: list[str] = []
        outcome_excels: list[str] = []
        outcome_classes: list[str] = []

        for d_pos, d_ev in enumerate(reached_evs, start=1):
            d_sort = ev_sort_by_id.get(d_ev["id"])
            out_code = str(d_ev.get("deadline_outcome") or "unclear")
            out_excel = spec.DEADLINE_OUTCOME_TO_EXCEL.get(out_code, "Unclear")
            out_cls = spec.DEADLINE_OUTCOME_TO_CLASS.get(out_code, "missing")
            if d_sort is not None:
                reached_dates_mmdd.append(mmddyyyy(d_sort))
            outcome_excels.append(out_excel)
            outcome_classes.append(out_cls)
            deadlines.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rnum,
                "position": d_pos,
                "event_id": d_ev["id"],
                "row": eid_to_row[d_ev["id"]],
                "due_date": iso_str(d_sort),
                "when": event_when_display(d_ev, d_sort),
                "is_reached": 1,
                "due_date_status": "reached",
                "deadline_outcome": out_code,
                "deadline_outcome_excel": out_excel,
                "deadline_class": out_cls,
                "last_late_bid_date": str(d_ev.get("last_late_bid_date") or ""),
                "note": str(d_ev.get("note") or ""),
                "quote": str(d_ev.get("quote") or ""),
                "page": str(d_ev.get("page") or ""),
            })

        if not due_date_parts and not reached_evs:
            due_dates_str = "none stated"
            deadline_outcome_excel = spec.NO_DEADLINE_EXCEL
            deadline_values_str = spec.NO_DEADLINE_EXCEL
            deadline_classes_str = "no_deadline"
            deadlines.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rnum,
                "position": 1,
                "event_id": "",
                "row": None,
                "due_date": "",
                "when": "",
                "is_reached": 0,
                "due_date_status": "none",
                "deadline_outcome": "",
                "deadline_outcome_excel": spec.NO_DEADLINE_EXCEL,
                "deadline_class": "no_deadline",
                "last_late_bid_date": "",
                "note": "",
                "quote": "",
                "page": "",
            })
        elif not reached_evs:
            due_dates_str = "; ".join(due_date_parts)
            deadline_outcome_excel = ""
            deadline_values_str = "(blank)"
            deadline_classes_str = "not_reached"
            st_last = unreached_statuses[-1][1] if unreached_statuses else "not_reached"
            d_last = unreached_statuses[-1][0] if unreached_statuses else ""
            deadlines.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rnum,
                "position": 1,
                "event_id": "",
                "row": None,
                "due_date": d_last,
                "when": "",
                "is_reached": 0,
                "due_date_status": st_last,
                "deadline_outcome": "",
                "deadline_outcome_excel": "",
                "deadline_class": "not_reached",
                "last_late_bid_date": "",
                "note": "",
                "quote": "",
                "page": "",
            })
        else:
            due_dates_str = "; ".join(due_date_parts)
            deadline_outcome_excel = "; ".join(outcome_excels)
            deadline_values_str = deadline_outcome_excel
            deadline_classes_str = "; ".join(outcome_classes)

        ev_by_id = {ev_i["id"]: ev_i for ev_i in unified_events}
        round_bids = [b for b in bids if b["process_id"] == proc_id and b["round_id"] == rid]
        round_single_pids = {
            b["party_id"] for b in round_bids
            if not isinstance((ev_by_id.get(b["event_id"]) or {}).get("count"), dict)
        }
        bid_units: dict[str, tuple[int, int | None]] = {}
        bid_unit_names: dict[str, str] = {}
        for b in round_bids:
            u = b["unit"]
            prev_lo, prev_hi = bid_units.get(u, (0, 0))
            b_lo = b["count_lo"] or 0
            b_hi = b["count_hi"]
            cnt_obj = (ev_by_id.get(b["event_id"]) or {}).get("count")
            if isinstance(cnt_obj, dict):
                raw_named = set(cnt_obj.get("named_ids") or ())
                gross_lo = max(b_lo, len(raw_named))
                if b_hi is not None:
                    gross_lo = min(b_hi, gross_lo)
                n_overlap = len(raw_named & round_single_pids)
                b_lo = max(0, gross_lo - n_overlap)
                b_hi = None if b_hi is None else max(0, b_hi - n_overlap)
            bid_units[u] = (
                max(prev_lo, b_lo),
                None if (b_hi is None or prev_hi is None) else max(prev_hi, b_hi),
            )
            bid_unit_names[u] = b["who"]
        bid_lo = sum(lo for lo, _ in bid_units.values())
        bid_hi = None if any(hi is None for _, hi in bid_units.values()) else sum(hi for _, hi in bid_units.values())
        sorted_bidders = [bid_unit_names[u] for u in sorted(bid_units) if bid_units[u][1] != 0]
        if bid_hi is not None and bid_lo == bid_hi:
            bids_rec_count: int | None = bid_lo
            if bid_lo == 0:
                bids_rec_str = "0"
            elif len(sorted_bidders) <= 6:
                bids_rec_str = f"{bid_lo} ({', '.join(sorted_bidders)})"
            else:
                bids_rec_str = f"{bid_lo} bidders"
        elif bid_hi is not None:
            bids_rec_count = bid_lo
            bids_rec_str = f"{bid_lo}-{bid_hi} bidders"
        else:
            bids_rec_count = None
            bids_rec_str = f"at least {bid_lo} bidders"

        open_lo, open_hi, open_pt = opening_live.get(rkey, (None, None, None))
        adm_hi = admitted_most.get(rkey)
        inv_names = [_who(x) for x in invited_ids]
        rep_note = str(rnd_obj.get("reported_admitted_note") or "")
        who_in_count: int | None = None
        if open_lo is not None and adm_hi is not None and open_lo == adm_hi:
            who_in_count = open_lo
            if inv_names and len(inv_names) <= 6:
                who_in_str = f"{open_lo} ({', '.join(inv_names)})"
            else:
                who_in_str = f"{open_lo} {'party' if open_lo == 1 else 'parties'}"
        elif open_lo is not None and adm_hi is not None and open_lo < adm_hi:
            who_in_count = open_lo
            who_in_str = f"{open_lo}-{adm_hi} parties"
        elif open_lo is not None and adm_hi is None:
            who_in_count = None
            who_in_str = f"at least {open_lo} {'party' if open_lo == 1 else 'parties'}"
        elif inv_names:
            who_in_count = len(inv_names)
            who_in_str = f"{len(inv_names)} ({', '.join(inv_names[:6])})"
        else:
            who_in_str = "Not stated"
        if rep_note:
            who_in_str = f"{who_in_str} ({rep_note})"

        rounds_out.append({
            "deal": deal_slug,
            "process_id": proc_id,
            "process": pnum,
            "round_id": rid,
            "round": rnum,
            "opened": iso_str(open_sort_d),
            "opening_trigger": str(rnd_obj.get("opening_trigger") or ""),
            "how_opened": str(rnd_obj.get("how_opened_note") or ""),
            "finality_code": str(rnd_obj.get("finality") or ""),
            "finality": spec.FINALITY_TO_EXCEL.get(str(rnd_obj.get("finality") or ""), ""),
            "who_was_in": who_in_str,
            "who_was_in_count": who_in_count,
            "invited_party_ids": "; ".join(invited_ids),
            "due_dates": due_dates_str,
            "due_dates_reached": "; ".join(reached_dates_mmdd),
            "deadline_outcome": deadline_outcome_excel,
            "deadline_values": deadline_values_str,
            "deadline_classes": deadline_classes_str,
            "deadline_rows": len(reached_evs),
            "bids_received": bids_rec_str,
            "bids_received_count": bids_rec_count,
            "bidders_bid_lo": bid_lo,
            "bidders_bid_hi": bid_hi,
            "bidders_bid": "; ".join(sorted(bid_units)),
            "bids_received_check": "ok" if bids_rec_count is not None else "not compared",
            "live_open_lo": open_lo,
            "live_open_hi": open_hi,
            "live_open_point": open_pt,
            "live_max_hi": max_hi.get(rkey),
            "admitted_hi": adm_hi,
            "how_it_ended": str(rnd_obj.get("how_ended_note") or ""),
            "reported_admitted_note": rep_note,
        })

    for ev in unified_events:
        if ev["event_type"] == "deadline" and not ev.get("round_id"):
            d_sort = ev_sort_by_id.get(ev["id"])
            out_code = str(ev.get("deadline_outcome") or "unclear")
            deadlines.append({
                "deal": deal_slug,
                "process_id": ev["process_id"],
                "process": process_num_by_id[ev["process_id"]],
                "round_id": "",
                "round": round_val_fn(ev),
                "position": 1,
                "event_id": ev["id"],
                "row": eid_to_row[ev["id"]],
                "due_date": iso_str(d_sort),
                "when": event_when_display(ev, d_sort),
                "is_reached": 1,
                "due_date_status": "reached",
                "deadline_outcome": out_code,
                "deadline_outcome_excel": spec.DEADLINE_OUTCOME_TO_EXCEL.get(out_code, "Unclear"),
                "deadline_class": spec.DEADLINE_OUTCOME_TO_CLASS.get(out_code, "missing"),
                "last_late_bid_date": str(ev.get("last_late_bid_date") or ""),
                "note": str(ev.get("note") or ""),
                "quote": str(ev.get("quote") or ""),
                "page": str(ev.get("page") or ""),
            })

    if not deadlines:
        first_proc = raw_processes[0]
        deadlines.append({
            "deal": deal_slug,
            "process_id": first_proc["id"],
            "process": int(first_proc["process_num"]),
            "round_id": "",
            "round": 0,
            "position": 1,
            "event_id": "",
            "row": None,
            "due_date": "",
            "when": "",
            "is_reached": 0,
            "due_date_status": "none",
            "deadline_outcome": "",
            "deadline_outcome_excel": spec.NO_DEADLINE_EXCEL,
            "deadline_class": "no_deadline",
            "last_late_bid_date": "",
            "note": "",
            "quote": "",
            "page": "",
        })

    return deadlines, rounds_out, due_status_by_eid


def build_parties(
    raw_parties: list[dict[str, Any]],
    *,
    deal_slug: str,
    acquirer_id: str,
    bids: list[dict[str, Any]],
    other_scope: list[dict[str, Any]],
    participation: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Pass 4c: build ``parties`` summary table."""
    whole_bid_counts = Counter(b["party_id"] for b in bids)
    formal_bid_counts_t1 = Counter(b["party_id"] for b in bids if b["T1"] == "Formal")
    other_bid_counts = Counter(o["party_id"] for o in other_scope if o["event_type"] == "other_scope_bid")
    entered_procs_by_party: dict[str, set[int]] = defaultdict(set)
    for p_row in participation:
        if p_row["change"].startswith("entry") or p_row["change"] == "re-entry":
            entered_procs_by_party[p_row["party_id"]].add(int(p_row["process"]))

    parties_out: list[dict[str, Any]] = []
    for p in raw_parties:
        pid = p["id"]
        btype = str(p.get("bidder_type") or "")
        parties_out.append({
            "deal": deal_slug,
            "party_id": pid,
            "name": str(p["name"]),
            "unit": spec.unit_key(p["name"]),
            "role": p["role"],
            "bidder_type": btype,
            "bidder_type_excel": spec.BIDDER_TYPE_TO_EXCEL.get(btype, ""),
            "scope_only_partial": int(p.get("scope_only_partial") is True),
            "is_acquirer": int(bool(acquirer_id) and pid == acquirer_id),
            "aliases": "; ".join(p.get("aliases") or ()),
            "ownership": str(p.get("ownership") or ""),
            "non_us": int(p.get("non_us") is True),
            "advisers": "; ".join(p.get("advisers") or ()),
            "type_bound_note": str(p.get("type_bound_note") or ""),
            "adviser_client_note": "",
            "note": str(p.get("note") or ""),
            "whole_bid_count": whole_bid_counts.get(pid, 0),
            "other_scope_bid_count": other_bid_counts.get(pid, 0),
            "formal_bid_count_t1": formal_bid_counts_t1.get(pid, 0),
            "entered_processes": "; ".join(str(x) for x in sorted(entered_procs_by_party.get(pid, ()))),
        })
    return parties_out


def derive_proc_initiation(
    proc_id: str,
    unified_events: list[dict[str, Any]],
    *,
    party_by_id: dict[str, dict[str, Any]],
    round_by_id: dict[str, dict[str, Any]],
    eid_to_row: dict[str, int],
    scope_uncertain: set[tuple[str, str]],
) -> dict[str, Any]:
    """Derive ``Initiation`` for one process."""
    ev_dates = spec.resolve_events_dates(unified_events)
    ev_sort_by_id = {ev["id"]: ev_dates[i][0] for i, ev in enumerate(unified_events)}
    proc_evs = [
        ev
        for ev in unified_events
        if ev["process_id"] == proc_id
        and ev["event_type"] != "other_scope_bid"
        and not (party_by_id.get(ev["party_id"], {}).get("scope_only_partial") is True)
    ]
    proc_uncertain = {pid for p_i, pid in scope_uncertain if p_i == proc_id}

    opening_idx = next(
        (
            i
            for i, ev in enumerate(proc_evs)
            if ev["event_type"] == "round_opened"
            and ev.get("round_id") in round_by_id
            and int(round_by_id[ev["round_id"]]["round_num"]) == 1
        ),
        len(proc_evs),
    )

    approached: set[str] = set()
    target_opening: int | None = None
    for i, ev in enumerate(proc_evs):
        et = ev["event_type"]
        if (
            et == "round_opened"
            and ev.get("round_id") in round_by_id
            and int(round_by_id[ev["round_id"]]["round_num"]) == 1
        ):
            day = ev_sort_by_id.get(ev["id"])
            bilateral = day is not None and any(
                other["party_id"] in approached
                and ev_sort_by_id.get(other["id"]) == day
                and other["event_type"] in {"nda_signed", "bid"}
                for other in proc_evs
            )
            target_opening = None if bilateral else i
            break
        if et in {"bidder_interest", "bid"} and ev["party_id"] != spec.TARGET_PARTY_ID:
            approached.add(ev["party_id"])

    first_target_idx = next(
        (
            i
            for i, ev in enumerate(proc_evs)
            if ev["event_type"] in {"target_interest", "target_sale_decision"} or i == target_opening
        ),
        len(proc_evs),
    )
    activist_ev = next(
        (
            ev
            for ev in proc_evs[:first_target_idx]
            if ev["event_type"] == "activist" and ev.get("activist_stance") == "demands_sale"
        ),
        None,
    )
    init_types = {"target_interest", "target_sale_decision", "bidder_interest", "bid"}
    initiating = [
        ev for i, ev in enumerate(proc_evs) if ev["event_type"] in init_types or i == target_opening
    ]
    first_ev = (
        activist_ev
        if activist_ev is not None
        else next((ev for ev in initiating if ev["party_id"] not in proc_uncertain), None)
    )

    preopening = proc_evs[:opening_idx]
    start_idx = next((i for i, ev in enumerate(preopening) if ev is first_ev), None)
    own_bids = (
        []
        if start_idx is None
        or first_ev is None
        or first_ev["event_type"] not in {"target_interest", "target_sale_decision"}
        else [
            ev
            for ev in preopening[start_idx + 1 :]
            if ev["event_type"] == "bid" and ev["party_id"] not in proc_uncertain
        ]
    )

    if activist_ev is not None:
        code = "activist"
    elif own_bids:
        code = "mixed"
    elif first_ev is None:
        code = ""
    elif first_ev["event_type"] in {"bidder_interest", "bid"}:
        code = "bidder"
    else:
        code = "target"

    excel_lbl = INITIATION_CODE_TO_EXCEL.get(code, "")
    first_row_str = (
        f"#{eid_to_row[first_ev['id']]} {spec.EVENT_TYPE_TO_EXCEL[first_ev['event_type']]}"
        if first_ev is not None
        else ""
    )
    return {
        "code": code,
        "excel": excel_lbl,
        "first_event_id": first_ev["id"] if first_ev is not None else "",
        "first_row": first_row_str,
    }


def derive_proc_auction_screen(
    proc_id: str,
    pnum: int,
    *,
    nda_singles: set[str],
    nda_cohorts: dict[str, tuple[int, int | None, int | None]],
    uncertain_nda_singles: set[str],
    uncertain_nda_cohorts: dict[str, int | None],
    member_of_cohort: dict[tuple[str, str], str],
    audit: AuditCollector,
) -> dict[str, Any]:
    """Derive ``Auction screen`` directly from ``ParticipationState`` NDA maps (zero double-subtraction)."""
    emerged_by_cid: dict[str, set[str]] = defaultdict(set)
    for (p_i, pid), cid in member_of_cohort.items():
        if p_i == proc_id and pid not in nda_singles:
            emerged_by_cid[cid].add(pid)

    total_lo = len(nda_singles)
    hi_open = False
    total_hi = len(nda_singles) + len(uncertain_nda_singles)

    for cid, (c_lo, c_hi, _) in nda_cohorts.items():
        eff_lo = max(c_lo, len(emerged_by_cid.get(cid, ())))
        eff_hi = c_hi if (c_hi is None or c_hi >= eff_lo) else eff_lo
        total_lo += eff_lo
        if eff_hi is None:
            hi_open = True
        else:
            total_hi += eff_hi

    for u_hi in uncertain_nda_cohorts.values():
        if u_hi is None:
            hi_open = True
        else:
            total_hi += u_hi

    final_hi: int | None = None if hi_open else total_hi
    met = total_lo >= 2
    if not met and total_lo == 1 and (final_hi is None or final_hi >= 2):
        audit.add(
            "medium",
            "auction_screen.uncertain_bound",
            f"Process {pnum} NDA count bounds [{total_lo}, {final_hi if final_hi is not None else 'open'}] "
            "do not confirm >1 NDA signer; conservatively coded Not met.",
            process_id=proc_id,
            process=pnum,
        )

    status_str = "Met" if met else "Not met"
    if final_hi is not None and total_lo == final_hi:
        noun = "party" if total_lo == 1 else "parties"
        screen_txt = f"{status_str} (process {pnum}): {total_lo} {noun} signed NDAs"
    elif final_hi is not None:
        screen_txt = f"{status_str} (process {pnum}): {total_lo}-{final_hi} parties signed NDAs"
    else:
        noun = "party" if total_lo == 1 else "parties"
        screen_txt = f"{status_str} (process {pnum}): at least {total_lo} {noun} signed NDAs"

    return {
        "status": status_str,
        "lo": total_lo,
        "hi": final_hi,
        "met": int(met),
        "text": screen_txt,
    }


def build_processes_questions_and_deal(
    *,
    data: dict[str, Any],
    raw_deal: dict[str, Any],
    raw_processes: list[dict[str, Any]],
    raw_parties: list[dict[str, Any]],
    raw_questions: list[dict[str, Any]],
    unified_events: list[dict[str, Any]],
    derived_events: list[dict[str, Any]],
    bids: list[dict[str, Any]],
    other_scope: list[dict[str, Any]],
    rounds_out: list[dict[str, Any]],
    party_by_id: dict[str, dict[str, Any]],
    round_by_id: dict[str, dict[str, Any]],
    eid_to_row: dict[str, int],
    member_of_cohort: dict[tuple[str, str], str],
    nda_singles: dict[str, set[str]],
    nda_cohorts: dict[str, dict[str, tuple[int, int | None, int | None]]],
    uncertain_nda_singles: dict[str, set[str]],
    uncertain_nda_cohorts: dict[str, dict[str, int | None]],
    acquirer_id: str,
    signed_date: str,
    announced_date: str,
    scope_uncertain: set[tuple[str, str]],
    deal_slug: str,
    target_short: str,
    source_path: str | None,
    audit: AuditCollector,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Pass 4d-4f: build ``processes``, ``questions``, and deal-level summary dict."""
    acq_party = party_by_id.get(acquirer_id) if acquirer_id else None
    acquirer_name = str(acq_party["name"]) if acq_party else "None"
    acq_type_base = (
        spec.BIDDER_TYPE_TO_EXCEL.get(str(acq_party.get("bidder_type", "")), "Unknown")
        if acq_party
        else "Unknown"
    )
    acq_type_note = str(raw_deal.get("acquirer_type_note") or "")
    acquirer_type_disp = f"{acq_type_base} ({acq_type_note})" if (acq_party and acq_type_note) else (acq_type_base if acq_party else "")

    raw_advisers = raw_deal.get("advisers") or ()
    fin_advisers = [str(a["name"]) for a in raw_advisers if isinstance(a, dict) and a.get("role") == "financial"]
    leg_advisers = [str(a["name"]) for a in raw_advisers if isinstance(a, dict) and a.get("role") == "legal"]
    fin_advisers_str = "; ".join(fin_advisers) if fin_advisers else "None reported"
    leg_advisers_str = "; ".join(leg_advisers) if leg_advisers else "None reported"

    currency = str(raw_deal.get("currency") or spec.DEFAULT_CURRENCY)
    price_unit = str(raw_deal.get("price_unit") or spec.DEFAULT_PRICE_UNIT)
    unit_disp = PRICE_UNIT_DISPLAY.get(price_unit, price_unit)
    unit_note = str(raw_deal.get("price_unit_note") or "")
    currency_units = f"{currency} {unit_disp}" + (f" ({unit_note})" if unit_note else "")

    filing_type = str(raw_deal["filing_type"])
    filing_date = str(raw_deal["filing_date"])
    filing_disp = f"{filing_type}, {filing_date}"
    earlier_approaches = str(raw_deal.get("earlier_approaches") or "None reported")
    whole_flag = 1 if len(bids) > 0 else 0
    whole_bids_disp = (
        "Yes"
        if whole_flag == 1
        else f"No — {raw_deal.get('non_whole_scope_note') or 'non-whole-company offers only'}"
    )
    moe_rows = "; ".join(f"#{ev['row']}" for ev in derived_events if ev["event_type"] == "merger_of_equals")

    processes_out: list[dict[str, Any]] = []
    for proc in sorted(raw_processes, key=lambda x: int(x["process_num"])):
        proc_id = proc["id"]
        pnum = int(proc["process_num"])
        init_res = derive_proc_initiation(
            proc_id,
            unified_events,
            party_by_id=party_by_id,
            round_by_id=round_by_id,
            eid_to_row=eid_to_row,
            scope_uncertain=scope_uncertain,
        )
        scr_res = derive_proc_auction_screen(
            proc_id,
            pnum,
            nda_singles=nda_singles.get(proc_id, set()),
            nda_cohorts=nda_cohorts.get(proc_id, {}),
            uncertain_nda_singles=uncertain_nda_singles.get(proc_id, set()),
            uncertain_nda_cohorts=uncertain_nda_cohorts.get(proc_id, {}),
            member_of_cohort=member_of_cohort,
            audit=audit,
        )
        est_sample = int(scr_res["met"] == 1 and whole_flag == 1)
        processes_out.append({
            "deal": deal_slug,
            "process_id": proc_id,
            "process": pnum,
            "restart_basis": str(proc.get("restart_basis") or ""),
            "last_acquirer_contact_date": str(proc.get("last_acquirer_contact_date") or ""),
            "target": str(raw_deal["target_name"]),
            "acquirer_id": acquirer_id,
            "acquirer": acquirer_name,
            "acquirer_type": acquirer_type_disp,
            "agreed_price": str(raw_deal["agreed_consideration"]),
            "merger_signed": signed_date,
            "merger_announced": announced_date,
            "filing": filing_disp,
            "background_pages": str(raw_deal["background_pages"]),
            "number_of_processes": len(raw_processes),
            "earlier_approaches": earlier_approaches,
            "currency_units": currency_units,
            "auction_screen": scr_res["text"],
            "auction_status": scr_res["status"],
            "auction_count_lo": scr_res["lo"],
            "auction_count_hi": scr_res["hi"],
            "auction_met": scr_res["met"],
            "whole_company_bids": whole_bids_disp,
            "whole_company": whole_flag,
            "estimation_sample": est_sample,
            "initiation": init_res["code"],
            "initiation_excel": init_res["excel"],
            "initiation_recorded": init_res["excel"],
            "initiation_first_event": init_res["excel"],
            "initiation_first_row": init_res["first_row"],
            "initiation_first_event_id": init_res["first_event_id"],
            "initiation_check": "agrees" if init_res["excel"] else "not derivable (no initiating row)",
            "merger_of_equals_rows": moe_rows,
        })

    questions_out: list[dict[str, Any]] = []
    for q_idx, q in enumerate(raw_questions, start=1):
        q_label = f"Q{q_idx}"
        q_eids = list(q.get("event_ids") or ())
        q_rows = [f"#{eid_to_row[eid]}" for eid in q_eids if eid in eid_to_row]
        omitted = str(q.get("omitted_source_ref") or "")
        rows_aff_parts = []
        if q_rows:
            rows_aff_parts.append(", ".join(q_rows))
        if omitted:
            rows_aff_parts.append(omitted)
        rows_affected = "; ".join(rows_aff_parts) if rows_aff_parts else "Deal-level"

        pages_list = list(q.get("pages") or ())
        page_prefix = "pp." if (len(pages_list) > 1 or any("-" in p or "," in p for p in pages_list)) else "p."
        pages_str = ", ".join(pages_list)
        rationale = str(q["rationale"])
        why_with_page = f"{rationale} ({page_prefix} {pages_str})" if pages_str else rationale

        questions_out.append({
            "deal": deal_slug,
            "question_id": str(q["id"]),
            "q": q_label,
            "kind": str(q["kind"]),
            "question": str(q["question"]),
            "recommended_answer": str(q["recommended_answer"]),
            "why_with_page": why_with_page,
            "rows_affected": rows_affected,
            "what_changes_if_answered_differently": str(q["impact"]),
            "reviewer_note": "",
            "rationale": rationale,
            "pages": "; ".join(pages_list),
            "event_ids": "; ".join(q_eids),
            "omitted_source_ref": omitted,
        })

    p1 = processes_out[0]
    combined_screen = "; ".join(pr["auction_screen"] for pr in processes_out)
    any_met = int(any(pr["auction_met"] == 1 for pr in processes_out))
    auto_exit_count = sum(1 for ev in derived_events if ev["is_synthetic"] == 1)

    deal_summary: dict[str, Any] = {
        "deal": deal_slug,
        "schema_version": str(data.get("schema_version") or spec.SCHEMA_VERSION),
        "source_path": source_path or "",
        "target": str(raw_deal["target_name"]),
        "target_short_name": target_short,
        "acquirer_id": acquirer_id,
        "acquirer": acquirer_name,
        "acquirer_type": acquirer_type_disp,
        "agreed_price": str(raw_deal["agreed_consideration"]),
        "agreed_upfront_price": valid_pos_num(raw_deal.get("agreed_upfront_price")),
        "agreed_stock_pct": (
            float(raw_deal["agreed_stock_pct"]) if raw_deal.get("agreed_stock_pct") is not None else None
        ),
        "agreed_cvr_max": valid_pos_num(raw_deal.get("agreed_cvr_max")),
        "merger_signed": signed_date,
        "merger_announced": announced_date,
        "filing_type": filing_type,
        "filing_date": filing_date,
        "filing": filing_disp,
        "background_pages": str(raw_deal["background_pages"]),
        "number_of_processes": len(raw_processes),
        "earlier_approaches": earlier_approaches,
        "currency": currency,
        "price_unit": price_unit,
        "currency_units": currency_units,
        "target_financial_advisers": fin_advisers_str,
        "target_legal_advisers": leg_advisers_str,
        "initiation": p1["initiation"],
        "initiation_excel": p1["initiation_excel"],
        "initiation_recorded": p1["initiation_excel"],
        "initiation_first_event": p1["initiation_first_event"],
        "initiation_first_row": p1["initiation_first_row"],
        "initiation_first_event_id": p1["initiation_first_event_id"],
        "initiation_check": p1["initiation_check"],
        "auction_screen": combined_screen,
        "auction_status": p1["auction_status"],
        "auction_count_lo": p1["auction_count_lo"],
        "auction_count_hi": p1["auction_count_hi"],
        "auction_met": p1["auction_met"],
        "any_process_auction_met": any_met,
        "whole_company_bids": whole_bids_disp,
        "whole_company": whole_flag,
        "estimation_sample": int(any_met == 1 and whole_flag == 1),
        "merger_of_equals_rows": moe_rows,
        "whole_bid_count": len(bids),
        "other_scope_bid_count": sum(1 for o in other_scope if o["event_type"] == "other_scope_bid"),
        "formal_bid_count_t1": sum(1 for b in bids if b["T1"] == "Formal"),
        "round_count": len(rounds_out),
        "event_count": len(derived_events),
        "auto_exit_count": auto_exit_count,
        "question_count": len(questions_out),
        "audit_flag_count": len(audit.flags),
        "account": str(raw_deal["account"]),
    }

    return processes_out, questions_out, deal_summary


__all__ = [
    "AUDIT_FLAG_COLUMNS",
    "BID_COLUMNS",
    "DEADLINE_COLUMNS",
    "DEAL_COLUMNS",
    "EVENT_COLUMNS",
    "INFO_ACCESS_COLUMNS",
    "INITIATION_CODE_TO_EXCEL",
    "INITIATION_EXCEL_TO_CODE",
    "OTHER_SCOPE_COLUMNS",
    "PARTICIPATION_COLUMNS",
    "PARTY_COLUMNS",
    "PRICE_UNIT_DISPLAY",
    "PROCESS_COLUMNS",
    "QUESTION_COLUMNS",
    "READINGS_MANIFEST",
    "ROUND_COLUMNS",
    "SWITCHES",
    "TABLE_SCHEMAS",
    "build_deadlines_and_rounds",
    "build_events_and_info_access",
    "build_parties",
    "build_processes_questions_and_deal",
    "derive_proc_auction_screen",
    "derive_proc_initiation",
]
