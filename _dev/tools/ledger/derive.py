"""Deterministic Layer 3 Econometric Derivation Engine for ``ledger-json-v1``.

Single Source of Truth for BOTH Layer 3 analysis storage (``store.py``) and
Layer 2 deterministic audit projections (``project.py``) as well as the cockpit UI.
Neither ``project.py`` nor ``store.py`` should re-derive econometric quantities.

Implements all locked-in econometric rules (Decisions A-F & Dec 2026 Rulings):
- Observable-primitive ``Formality (T0)`` (Routes 1-3 with markup persistence
  and withdrawal reset), summary ``Conditions`` (H1-H3, regulatory/exclusivity
  guardrails), and all 6 readings (``T0``, ``T1``, ``T1u``, ``T2``, ``T1_T2``, ``T3``).
- Per-reading ``formal_upgrade__R`` and spec-indexed ``price_obs_terms__R`` /
  ``price_obs_new__R`` (Decision F fix) plus unquantified CVR price_key guard
  and Option 3 upfront vs. package separation (Decision D).
- Honest rival count bounds (Decision A), zero-regex stock-vs-step cohort
  membership, cross-cohort ``from_cohort_ids`` transfer algebra, coupled
  ``cohort_remainder`` cancellation, Priority 1-5 deterministic silent-exit
  auto-closure with Ruling 4.1 + Option A undo, strict Decision C actor
  separation, and 9 hard-block rival-count accounting checks (``block.*``).
- Deadlines (Decision B.2), ``Initiation``, ``Auction screen``, and full
  canonical Layer 3 estimation tables.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import spec


DERIVE_VERSION = "ledger-derive-v1"
TOOL_VERSION = "Version 1"

FORMALITY_READINGS = spec.FORMALITY_READINGS
USABLE_PRICE_KINDS = frozenset({"point", "range", "lower_bound", "upper_bound"})
T2_FORMAL_PRICE_KINDS = frozenset({"point", "not_available"})
FINAL_ROUND_FINALITIES = frozenset({"announced_final", "inferred_final"})

ENTRY_EVENT_TYPES = frozenset({"nda_signed", "bid", "bid_reaffirmed", "stage_admission"})
CONTACT_EVENT_TYPES = frozenset({"contact", "bidder_interest", "target_interest"})
OWN_ENTRY_CHANGES = frozenset({"entry", "re-entry", "entry (late contact)"})
NON_SPLIT_PROPAGATE_ACTIONS = frozenset({"rename", "merge", "member_joined_nonbidder", "member_left"})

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
            "upgrades_only": "same_offer_as / bid_reaffirmed rows enter price_obs_*__R only when formal_upgrade__R == 1 or returns_to_older_price == 1",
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


class DeriveError(ValueError):
    """Raised when input ledger data cannot be deterministically derived."""


@dataclass
class DerivedDeal:
    """Complete deterministic Layer 3 derivation of one ``ledger-json-v1`` deal.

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


# ---------------------------------------------------------------------------
# Pure econometric helper primitives (zero regex scraping of notes)
# ---------------------------------------------------------------------------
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


def _iso_str(d: dt.date | None) -> str:
    return d.isoformat() if d is not None else ""


def _mmddyyyy(d: dt.date | None) -> str:
    return d.strftime("%m/%d/%Y") if d is not None else ""


def _event_when_display(ev: dict[str, Any], sort_d: dt.date | None) -> str:
    if isinstance(ev.get("when"), str) and ev["when"].strip():
        return ev["when"].strip()
    exact = spec.parse_iso_date(ev.get("date"))
    if exact is not None:
        return _mmddyyyy(exact)
    return _mmddyyyy(sort_d)


def _types_compatible(bidder_type: str, cohort_type: str) -> bool:
    """Return True iff a bidder of ``bidder_type`` can belong to a cohort of ``cohort_type``."""
    return not (
        (bidder_type == "strategic" and cohort_type == "financial")
        or (bidder_type == "financial" and cohort_type == "strategic")
    )


def count_bounds(count_obj: dict[str, Any] | None) -> tuple[int | None, int | None, int | None, str]:
    """Decision A exact count bounds ``(lo, hi, point, kind)`` from typed Layer-1 ``count``.

    Returns ``(1, 1, 1, "exact")`` when ``count_obj is None`` (single bidder default).
    For ``cohort_remainder``, returns ``(None, None, None, "cohort_remainder")``.
    Subtracts ``len(excluding_ids)`` floored at 0 from lo, bounded hi, and point.
    """
    if count_obj is None:
        return 1, 1, 1, "exact"

    kind = str(count_obj.get("kind", "unknown"))
    if kind == "cohort_remainder":
        return None, None, None, "cohort_remainder"

    excl = len(count_obj.get("excluding_ids") or ())
    lo: int | None
    hi: int | None
    point: int | None

    if kind == "exact":
        n = int(count_obj["n"])
        lo, hi, point = n, n, n
    elif kind == "range":
        lo, hi, point = int(count_obj["lo"]), int(count_obj["hi"]), None
    elif kind == "at_least":
        lo, hi, point = int(count_obj["n"]), None, None
    elif kind == "more_than":
        lo, hi, point = int(count_obj["n"]) + 1, None, None
    elif kind == "at_most":
        lo, hi, point = 1, int(count_obj["n"]), None
    elif kind == "fewer_than":
        lo, hi, point = 1, max(1, int(count_obj["n"]) - 1), None
    elif kind == "nearly":
        upper = max(1, int(count_obj["n"]) - 1)
        lo, hi, point = 1, upper, upper
    elif kind == "approx":
        lo, hi, point = 1, None, int(count_obj["n"])
    elif kind == "several":
        lo, hi, point = 2, None, None
    elif kind in ("some", "unknown"):
        lo, hi, point = 1, None, None
    else:
        lo, hi, point = 1, None, None

    if excl > 0:
        lo = max(0, (lo or 0) - excl)
        hi = None if hi is None else max(0, hi - excl)
        point = None if point is None else max(0, point - excl)
        if kind == "exact":
            point = lo
            hi = lo

    return lo, hi, point, kind


def _exact_count_cell(
    count_obj: dict[str, Any] | None,
    lo: int | None,
    hi: int | None,
) -> int | None:
    """Return an exact positive integer count for display/CSV cells, else None."""
    if count_obj is None:
        return 1
    kind = str(count_obj.get("kind", "unknown"))
    if kind == "cohort_remainder":
        return lo if (lo is not None and hi is not None and lo == hi and lo > 0) else None
    if kind == "exact" and lo is not None and lo >= 1:
        return lo
    return None


def _valid_pos_num(v: Any) -> float | None:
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
        val = _valid_pos_num(upfront.get("val"))
        return (val, val, val, "point") if val is not None else (None, None, None, "invalid")
    if kind == "range":
        lo, hi = _valid_pos_num(upfront.get("lo")), _valid_pos_num(upfront.get("hi"))
        if lo is None or hi is None or lo > hi:
            return lo, hi, None, "invalid"
        if lo == hi:
            return lo, hi, lo, "point"
        return lo, hi, None, "range"
    if kind == "lower_bound":
        lo = _valid_pos_num(upfront.get("lo"))
        return (lo, None, None, "lower_bound") if lo is not None else (None, None, None, "invalid")
    if kind == "upper_bound":
        hi = _valid_pos_num(upfront.get("hi"))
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
    """Decision D upfront vs. CVR separation and package calculation.

    Returns ``(cvr_earnout, cvr_unquantified, cvr_value, cvr_terms,
    cvr_cohort_partial, package_low, package_high, package_basis)``.
    """
    if cvr is None:
        cvr_earnout = ""
        cvr_unquantified = 0
        cvr_value: float | None = None
        cvr_terms = ""
        cvr_cohort_partial = 0
    else:
        cvr_cohort_partial = 1 if cvr.get("cohort_partial") is True else 0
        cvr_unquantified = 1 if cvr.get("unquantified") is True else 0
        raw_cvr_val = _valid_pos_num(cvr.get("max_value")) if not cvr_unquantified else None
        raw_terms = str(cvr.get("terms") or "").strip()
        if cvr_cohort_partial:
            # v1.4 Section 5: on cohort rows, mark CVR/earnout='Y' only if every member carries it;
            # else leave CVR/earnout & CVR/earnout value blank, preserve subgroup details in terms/Note,
            # and leave package_low/package_high unresolved so partial CVRs never inflate group floors.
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
    """Derive summary ``Conditions`` and H1-H3 triggers (Section 4.1, Decisions B.1 & E).

    Regulatory/antitrust risk NEVER triggers ``Heavy`` and blocks ``None``.
    """
    dd = cond.get("due_diligence", "not_stated")
    fin = cond.get("financing", "not_stated")
    reg = cond.get("regulatory", "not_stated")
    excl = cond.get("exclusivity", "not_stated")

    h1_financing = int(fin == "contingent")
    h2_diligence_2wk = int(bool(cond.get("diligence_2wk_plus")))
    h3_walkaway = int(bool(cond.get("reprice_or_walkaway")))

    # Priority 1: varying cohort conditions
    if is_cohort and bool(cond.get("cohort_conditions_vary")):
        return "Unclear", h1_financing, h2_diligence_2wk, h3_walkaway

    # Priority 2: any Heavy trigger H1-H3
    if h1_financing or h2_diligence_2wk or h3_walkaway:
        return "Heavy", h1_financing, h2_diligence_2wk, h3_walkaway

    # Priority 3: None (strictly requires regulatory in {no_concern, not_stated} and exclusivity != required)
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

    # Priority 4: Light (including clean silent Formal bids with regulatory concern)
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

    # Priority 5: Unclear
    return "Unclear", h1_financing, h2_diligence_2wk, h3_walkaway


def reading(t0: str, formal_if: bool) -> str:
    """Compute a formality reading refinement of ``T0``."""
    if not t0:
        return ""
    return "Formal" if t0 == "Formal" and formal_if else "Informal"


# ---------------------------------------------------------------------------
# Internal stateful structures for cohort algebra & silent-exit auto-closure
# ---------------------------------------------------------------------------
@dataclass
class _CohortState:
    cohort_id: str
    bidder_type: str
    entry_pos: int
    added: tuple[int, int | None, int | None]
    includes_ids: set[str]
    excluding_ids: set[str]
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
    # Pass 2 only: remaining size of the parent pool an open-ended linked cohort was drawn from.
    pool_hi: int | None = None

    def remaining_bounds(self, *, as_of_pos: int | None = None) -> tuple[int, int | None, int | None]:
        """Remaining silent non-emerged cohort members (optionally restricted to ``<= as_of_pos``)."""
        a_lo, a_hi, a_pt = self.added
        if as_of_pos is None:
            k = len(self.emerged)
        else:
            k = sum(1 for m_pos in self.emerged_pos.values() if m_pos <= as_of_pos)
        # Subtract emerged count and partial exits already recorded on this cohort.
        rem_lo = max(0, a_lo - k - self.partial_exits_hi) if not self.partial_hi_open else 0
        rem_hi = None if a_hi is None else max(0, a_hi - k - self.partial_exits_lo)
        rem_pt = (
            None
            if (a_pt is None or self.partial_point_open)
            else max(0, a_pt - k - self.partial_exits_point)
        )
        return rem_lo, rem_hi, rem_pt

    def has_remaining(self, *, as_of_pos: int | None = None) -> bool:
        if self.remainder_closed or self.pending_activation:
            return False
        _, rem_hi, _ = self.remaining_bounds(as_of_pos=as_of_pos)
        return rem_hi is None or rem_hi > 0

    def reported_bounds(self) -> tuple[int, int | None, int | None]:
        """``remaining_bounds()`` for the live-rival count, with an open upper bound held to ``pool_hi``."""
        r_lo, r_hi, r_pt = self.remaining_bounds()
        if r_hi is None and self.pool_hi is not None:
            r_hi = max(r_lo, self.pool_hi - len(self.emerged) - self.partial_exits_lo)
            if (r_pt is not None and r_pt > r_hi) or r_lo == r_hi:
                r_pt = r_hi
        return r_lo, r_hi, r_pt


@dataclass
class _AuditCollector:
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
            "deal": self.deal,
            "flag_id": f"af{len(self.flags) + 1}",
            "priority": priority,
            "code": code,
            "process_id": process_id,
            "process": process,
            "round_id": round_id,
            "round": round_val,
            "event_id": event_id,
            "row": row,
            "party_id": party_id,
            "who": who,
            "message": message,
        })


def _live_of(s: dict[str, Any]) -> tuple[int, int | None, int | None]:
    """Collapse a decomposed live state into ``(lo, hi, point)``; ``None`` marks an open-ended bound."""
    return (
        max(0, s["lo"]),
        None if s["hi_open"] else max(0, s["hi"]),
        None if s["point_open"] else max(0, s["point"]),
    )


def _shift_live_state(s: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> None:
    """Apply one event's change (``before`` -> ``after``) to another decomposed live state."""
    for key in ("lo", "hi", "point"):
        s[key] += after[key] - before[key]
    for key in ("hi_open", "point_open"):
        s[key] = (s[key] - (before[key] - after[key])) | (after[key] - before[key])


def _collect_contact_only_cohorts(
    events: list[dict[str, Any]],
    party_by_id: dict[str, dict[str, Any]],
) -> set[tuple[str, str]]:
    """Return ``(proc_id, cohort_id)`` pairs that have only contact events and no participation entry."""
    contacted: set[tuple[str, str]] = set()
    entered_c: set[tuple[str, str]] = set()
    for ev in events:
        pid = ev.get("party_id")
        party = party_by_id.get(pid) if isinstance(pid, str) else None
        if not party or party.get("role") != "cohort":
            continue
        key = (ev["process_id"], pid)
        et = ev.get("event_type")
        if et in CONTACT_EVENT_TYPES:
            contacted.add(key)
        elif et in (ENTRY_EVENT_TYPES | {"re_entered"}):
            entered_c.add(key)
    return contacted - entered_c


def _activate_ready_derived_cohorts(
    proc_id: str,
    closed_parent_id: str,
    open_cohorts_proc: dict[str, _CohortState],
    member_of_cohort: dict[tuple[str, str], str],
) -> list[tuple[_CohortState, tuple[int, int | None, int | None]]]:
    """Activate any pending derived cohort whose last open parent just closed."""
    activations: list[tuple[_CohortState, tuple[int, int | None, int | None]]] = []
    for c_agg in open_cohorts_proc.values():
        if not c_agg.pending_activation or closed_parent_id not in c_agg.parent_cohort_ids:
            continue
        all_parents_closed = all(
            (p_id not in open_cohorts_proc or open_cohorts_proc[p_id].remainder_closed)
            for p_id in c_agg.parent_cohort_ids
        )
        if not all_parents_closed:
            continue
        pre_emerged = {
            x
            for x in c_agg.includes_ids
            if any(
                x in open_cohorts_proc[q].emerged
                for q in c_agg.parent_cohort_ids
                if q in open_cohorts_proc
            )
        }
        c_agg.pending_activation = False
        d_lo, d_hi, d_pt = c_agg.added
        k_pre = len(pre_emerged)
        rest_lo = max(0, d_lo - k_pre)
        rest_hi = None if d_hi is None else max(0, d_hi - k_pre)
        rest_pt = None if d_pt is None else max(0, d_pt - k_pre)
        c_agg.added = (rest_lo, rest_hi, rest_pt)
        if c_agg.pool_hi is not None:
            c_agg.pool_hi = max(0, c_agg.pool_hi - k_pre)
        activations.append((c_agg, (rest_lo, rest_hi, rest_pt)))
    return activations


# ---------------------------------------------------------------------------
# Pass 1: Deterministic Silent-Exit Auto-Closure Engine (Priorities 1-5 + Undo)
# ---------------------------------------------------------------------------
def _find_eligible_cohorts(
    open_cohorts: dict[str, _CohortState],
    *,
    pid: str,
    bidder_type: str,
) -> list[_CohortState]:
    return [
        c
        for c in open_cohorts.values()
        if c.has_remaining()
        and pid not in c.excluding_ids
        and _types_compatible(bidder_type, c.bidder_type)
    ]


def _classify_single_entry_cohort(
    ev: dict[str, Any],
    pos: int,
    *,
    proc_id: str,
    pid: str,
    bidder_type: str,
    open_cohorts: dict[str, _CohortState],
    events: list[dict[str, Any]],
    contact_only_cohorts: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> tuple[str, str | None]:
    """Determine zero-regex stock-vs-step entry classification for a single bidder.

    Returns ``(change_label, matched_cohort_id_or_None)``.
    """
    # 1. Explicit from_cohort_id (direct open cohort, active derived descendant, or contact-only)
    from_cid = ev.get("from_cohort_id")
    if isinstance(from_cid, str) and from_cid:
        c = open_cohorts.get(from_cid)
        if c is not None and not c.remainder_closed and not c.pending_activation:
            return "entry (cohort member)", from_cid
        # Follow transferred parent -> active derived cohort (from_cohort_ids)
        derived_matches = [
            dc
            for dc in open_cohorts.values()
            if not dc.remainder_closed
            and not dc.pending_activation
            and from_cid in dc.parent_cohort_ids
        ]
        for dc in derived_matches:
            if pid in dc.includes_ids:
                return "entry (cohort member)", dc.cohort_id
        for dc in derived_matches:
            if dc.has_remaining() and pid not in dc.excluding_ids and _types_compatible(bidder_type, dc.bidder_type):
                return "entry (cohort member)", dc.cohort_id
        if (proc_id, from_cid) in contact_only_cohorts:
            return "entry", None
        return "entry (from_cohort_closed)", None

    # 2. Cohort includes_ids on any active open cohort
    for cid, c in open_cohorts.items():
        if not c.remainder_closed and not c.pending_activation and pid in c.includes_ids:
            return "entry (cohort member)", cid

    # 3. nda_signed / outside_cohorts / no type-compatible open cohort -> new entrant
    eligible = _find_eligible_cohorts(open_cohorts, pid=pid, bidder_type=bidder_type)
    if ev.get("event_type") == "nda_signed" or ev.get("outside_cohorts") is True or not eligible:
        return "entry", None

    # 4. Late post-cohort contact -> new entrant + audit flag
    earliest_cohort_pos = min(c.entry_pos for c in eligible)
    has_late_contact = any(
        events[j].get("process_id") == proc_id
        and events[j].get("party_id") == pid
        and events[j].get("event_type") in CONTACT_EVENT_TYPES
        for j in range(earliest_cohort_pos + 1, pos)
    )
    if has_late_contact:
        return "entry (late contact)", None

    # 5. Presumed cohort member
    return "entry (presumed cohort member)", eligible[0].cohort_id


def _is_bid_considered_by_target(
    events: list[dict[str, Any]],
    bid_idx: int,
    *,
    proc_id: str,
    pid: str,
    window_end: int,
    next_open_ev: dict[str, Any] | None = None,
    deadline_outcome: str | None = None,
) -> bool:
    """Return True iff target engagement shows the bid at ``bid_idx`` was considered (v1.4 Sec. 7).

    Silence after an unsolicited / uninvited bid is NOT evidence of target consideration.
    On Priority 3 with ``deadline_outcome == "extended_late_bid"``, a late bid that is not
    immediately refused counts as considered.
    """
    for j in range(bid_idx + 1, window_end):
        other = events[j]
        if other.get("process_id") != proc_id:
            continue
        et = other.get("event_type")
        opid = other.get("party_id")
        if et == "differential_info" and pid in (other.get("recipient_party_ids") or ()):
            return True
        if et == "stage_admission" and (opid == pid or pid in (other.get("invited_party_ids") or ())):
            return True
        if opid != pid:
            continue
        if et == "other_material_event" and other.get("material_kind") == "admission_refused":
            return False
        if et == "dropped_by_target":
            return False
        if et in {"contact", "target_interest", "merger_agreement_signed", "deadline_revised", "deadline_set"}:
            return True
        if et == "exclusivity_changed" and other.get("exclusivity_action") in {"granted", "extended"}:
            return True
        if et == "other_material_event" and other.get("material_kind") in {
            "price_feedback",
            "target_requirement",
            "preferred_bidder",
        }:
            return True
        if et in {"bid", "bid_reaffirmed"} and other.get("uninvited") is not True:
            return True

    if next_open_ev is not None:
        next_inv = set(next_open_ev.get("invited_party_ids") or ())
        if pid in next_inv:
            return True

    if deadline_outcome == "extended_late_bid":
        return True

    return False


def _bid_names(ev: dict[str, Any], pid: str) -> bool:
    """True iff ``ev`` is ``pid``'s own bid or an aggregate cohort bid naming ``pid`` in ``count.includes_ids``."""
    return ev["party_id"] == pid or pid in ((ev.get("count") or {}).get("includes_ids") or ())


def _bid_considered_for(events: list[dict[str, Any]], bid_idx: int, pid: str, **window: Any) -> bool:
    """Target consideration of the bid at ``bid_idx`` as it concerns ``pid``.

    When the bid is an aggregate cohort bid naming ``pid``, the target's answer may
    address either the cohort or the named bidder.
    """
    bidder = events[bid_idx]["party_id"]
    ids = [bidder] if (bidder == pid or not _bid_names(events[bid_idx], pid)) else [bidder, pid]
    return any(_is_bid_considered_by_target(events, bid_idx, pid=x, **window) for x in ids)


def _prev_round_for_opening(
    proc_id: str,
    round_num: int,
    rounds_by_proc_num: dict[tuple[str, int], str],
) -> tuple[str | None, str | None]:
    """Return ``(round_id, stage)`` for the round left when Round ``round_num`` opens."""
    if round_num <= 1:
        return None, "pre"
    prev_rid = rounds_by_proc_num.get((proc_id, round_num - 1))
    if prev_rid is not None:
        return prev_rid, None
    return None, "pre"


def _synthesize_auto_exits(
    events: list[dict[str, Any]],
    *,
    process_num_by_id: dict[str, int],
    process_id_by_num: dict[int, str],
    round_by_id: dict[str, dict[str, Any]],
    rounds_by_proc_num: dict[tuple[str, int], str],
    party_by_id: dict[str, dict[str, Any]],
    audit: _AuditCollector,
    scope_uncertain: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
    known_closures: frozenset[tuple[str, str, int, int, int]] = frozenset(),
    tried_closures: frozenset[frozenset[tuple[str, str, int, int, int]]] = frozenset(),
) -> tuple[list[dict[str, Any]], list[tuple[int, str, dict[str, Any]]], dict[str, str]]:
    """Run Pass 1 per process to synthesize Priority 1-5 silent exits (with undo).

    Reported exits are kept as reported, except after a target-side lockout: if a later
    reported exit follows a non-undone stage-opening exclusion (Priority 1) or a rival's
    executed exclusivity (Priority 2), the exit is anchored at the lockout date as
    ``dropped_by_target`` while preserving the later report's exit reason and quote,
    with no second exit. A reported exit is never moved back to a missed due date
    (Priority 3).

    ``known_closures`` holds ``(proc_id, cohort_id, anchor_idx, placement, cohort_tie)`` for
    synthetic cohort-remainder exits (automatic, or recorded exits re-anchored at a lockout)
    found by an earlier run. Step 1 treats each such cohort as closed where its exit lands,
    in the unified stream's order, for linked cohort activation and member emergence only.
    The function reruns itself with the closures each run finds until a run finds exactly
    the closures it was given; ``tried_closures`` holds the sets already given, and a set
    found again (a cycle) ends the reruns with the current run's exits.

    Returns ``(unified_events, undo_notes, superseded_eid_map)``.
    """
    # Step 1a: Precompute per-process spell structure & cohort emergence on AI events.
    # A spell is an open interval [entry_idx, end_idx) for (proc_id, pid).
    # `ai_closed=True` iff closed by an AI-authored exit, bidding_group_changed,
    # or whole-company signing as the winner (so auto-closure skips that spell).
    open_cohorts: dict[str, dict[str, _CohortState]] = defaultdict(dict)
    contact_only_cohorts = _collect_contact_only_cohorts(events, party_by_id)
    member_of_cohort: dict[tuple[str, str], str] = {}
    group_ancestors: dict[tuple[str, str], set[str]] = defaultdict(set)

    # Active spell info: (proc_id, pid) -> dict
    active_spell: dict[tuple[str, str], dict[str, Any]] = {}
    spells: list[dict[str, Any]] = []
    # Track which process index closed a process via process_terminated / process_restarted.
    proc_term_idx: dict[str, int] = {}

    def _pass1_activate_derived(proc_id: str, closed_parent_id: str, act_idx: int) -> None:
        acts = _activate_ready_derived_cohorts(
            proc_id, closed_parent_id, open_cohorts[proc_id], member_of_cohort
        )
        for c_agg, _ in acts:
            c_agg_sp = active_spell.get((proc_id, c_agg.cohort_id))
            if c_agg_sp is not None:
                c_agg_sp["activated_idx"] = act_idx
            if not c_agg.has_remaining():
                c_agg.remainder_closed = True
                if c_agg_sp is not None:
                    active_spell.pop((proc_id, c_agg.cohort_id), None)
                    c_agg_sp["end_idx"] = act_idx
                    c_agg_sp["ai_closed"] = True
                    spells.append(c_agg_sp)
                _pass1_activate_derived(proc_id, c_agg.cohort_id, act_idx)

    # Apply closures in the order the merge below emits their exits, so a parent closes before its child.
    closures_at: dict[int, list[tuple[str, str, int]]] = defaultdict(list)
    for c_proc, c_id, c_anchor, c_placement, _ in sorted(known_closures, key=lambda c: (c[2], c[3], c[4], c[1])):
        closures_at[c_anchor if c_placement < 0 else c_anchor + 1].append((c_proc, c_id, c_anchor))
    # Nesting level of cohorts activated by a known closure, so a child's exit follows
    # its parent's exit at a shared anchor.
    auto_depth: dict[tuple[str, str], int] = {}

    def _apply_known_closures(pos: int) -> None:
        for c_proc, c_id, c_anchor in closures_at.get(pos, ()):
            state = open_cohorts[c_proc].get(c_id)
            if state is None or state.remainder_closed:
                continue
            # Close a copy: activation and emergence see the parent closed, while its own
            # spell keeps the original state and re-derives the same automatic exit.
            open_cohorts[c_proc][c_id] = replace(state, remainder_closed=True)
            pending = [c for c in open_cohorts[c_proc].values() if c.pending_activation]
            # The child's members were inside the parent at the anchor, so the child's
            # trigger scan starts at the anchor itself.
            _pass1_activate_derived(c_proc, c_id, c_anchor - 1)
            for c in pending:
                if not c.pending_activation:
                    auto_depth[(c_proc, c.cohort_id)] = 1 + max(
                        auto_depth.get((c_proc, p_id), 0) for p_id in c.parent_cohort_ids
                    )

    for idx, ev in enumerate(events):
        _apply_known_closures(idx)
        proc_id = ev["process_id"]
        pid = ev["party_id"]
        et = ev["event_type"]
        party = party_by_id.get(pid)
        role = party.get("role") if party else None
        is_partial_only = bool(party and party.get("scope_only_partial") is True)
        if is_partial_only or et == "other_scope_bid" or (proc_id, pid) in scope_uncertain:
            continue

        if et in {"process_terminated", "process_restarted"}:
            target_proc = (
                proc_id
                if et == "process_terminated"
                else process_id_by_num.get(process_num_by_id[proc_id] - 1)
            )
            if target_proc is not None and target_proc not in proc_term_idx:
                proc_term_idx[target_proc] = idx
                for key in list(active_spell):
                    if key[0] == target_proc:
                        sp = active_spell.pop(key)
                        sp["end_idx"] = idx
                        sp["closed_by_process_end"] = True
                        spells.append(sp)
                open_cohorts[target_proc].clear()
            continue

        if role not in spec.BIDDER_ROLES:
            continue

        key = (proc_id, pid)
        is_cohort = role == "cohort"

        if et in ENTRY_EVENT_TYPES:
            if key not in active_spell:
                if is_cohort:
                    lo, hi, pt, _ = count_bounds(ev.get("count"))
                    cnt = ev.get("count") or {}
                    raw_incl = set(cnt.get("includes_ids") or ())
                    from_cids = list(ev.get("from_cohort_ids") or ())
                    if from_cids:
                        already_live = {x for x in raw_incl if (proc_id, x) in active_spell}
                        n_al = len(already_live)
                        drawn_lo = max(0, (lo or 0) - n_al)
                        drawn_hi = None if hi is None else max(0, hi - n_al)
                        drawn_pt = None if pt is None else max(0, pt - n_al)
                        open_parents = [
                            p_id
                            for p_id in from_cids
                            if p_id in open_cohorts[proc_id]
                            and not open_cohorts[proc_id][p_id].remainder_closed
                        ]
                        c_state = _CohortState(
                            cohort_id=pid,
                            bidder_type=str(party.get("bidder_type", "unknown")),
                            entry_pos=idx,
                            added=(drawn_lo, drawn_hi, drawn_pt),
                            includes_ids=raw_incl - already_live,
                            excluding_ids=set(cnt.get("excluding_ids") or ()),
                            parent_cohort_ids=frozenset(open_parents),
                            pending_activation=bool(open_parents),
                        )
                    else:
                        c_state = _CohortState(
                            cohort_id=pid,
                            bidder_type=str(party.get("bidder_type", "unknown")),
                            entry_pos=idx,
                            added=(lo or 0, hi, pt),
                            includes_ids=raw_incl,
                            excluding_ids=set(cnt.get("excluding_ids") or ()),
                        )
                    open_cohorts[proc_id][pid] = c_state
                    if not c_state.pending_activation and not c_state.has_remaining():
                        c_state.remainder_closed = True
                    else:
                        active_spell[key] = {
                            "proc_id": proc_id,
                            "party_id": pid,
                            "is_cohort": True,
                            "entry_idx": idx,
                            "activated_idx": None if c_state.pending_activation else idx,
                            "end_idx": len(events),
                            "ai_closed": False,
                            "closed_by_process_end": False,
                            "cohort_state": c_state,
                        }
                else:
                    _, matched_cid = _classify_single_entry_cohort(
                        ev,
                        idx,
                        proc_id=proc_id,
                        pid=pid,
                        bidder_type=str(party.get("bidder_type", "unknown")),
                        open_cohorts=open_cohorts[proc_id],
                        events=events,
                        contact_only_cohorts=contact_only_cohorts,
                    )
                    if matched_cid is not None:
                        c_obj = open_cohorts[proc_id][matched_cid]
                        c_obj.emerged.add(pid)
                        c_obj.emerged_pos[pid] = idx
                        member_of_cohort[key] = matched_cid
                        if not c_obj.has_remaining():
                            c_obj.remainder_closed = True
                            c_sp = active_spell.pop((proc_id, matched_cid), None)
                            if c_sp is not None:
                                c_sp["end_idx"] = idx
                                c_sp["ai_closed"] = True
                                spells.append(c_sp)
                            _pass1_activate_derived(proc_id, matched_cid, idx)
                    active_spell[key] = {
                        "proc_id": proc_id,
                        "party_id": pid,
                        "is_cohort": False,
                        "entry_idx": idx,
                        "end_idx": len(events),
                        "ai_closed": False,
                        "closed_by_process_end": False,
                        "cohort_id": matched_cid,
                    }
        elif et == "re_entered":
            # If still open (missing prior exit), close the earlier spell as UNCLOSED at idx!
            if key in active_spell:
                prev_sp = active_spell.pop(key)
                prev_sp["end_idx"] = idx
                prev_sp["ai_closed"] = False
                spells.append(prev_sp)
            if is_cohort:
                lo, hi, pt, _ = count_bounds(ev.get("count"))
                cnt = ev.get("count") or {}
                c_state = _CohortState(
                    cohort_id=pid,
                    bidder_type=str(party.get("bidder_type", "unknown")),
                    entry_pos=idx,
                    added=(lo or 0, hi, pt),
                    includes_ids=set(cnt.get("includes_ids") or ()),
                    excluding_ids=set(cnt.get("excluding_ids") or ()),
                )
                open_cohorts[proc_id][pid] = c_state
                active_spell[key] = {
                    "proc_id": proc_id,
                    "party_id": pid,
                    "is_cohort": True,
                    "entry_idx": idx,
                    "activated_idx": idx,
                    "end_idx": len(events),
                    "ai_closed": False,
                    "closed_by_process_end": False,
                    "cohort_state": c_state,
                }
            else:
                active_spell[key] = {
                    "proc_id": proc_id,
                    "party_id": pid,
                    "is_cohort": False,
                    "entry_idx": idx,
                    "end_idx": len(events),
                    "ai_closed": False,
                    "closed_by_process_end": False,
                    "cohort_id": None,
                }
        elif et in spec.EXIT_EVENT_TYPES:
            if key in active_spell:
                sp = active_spell[key]
                if is_cohort:
                    c_state = sp["cohort_state"]
                    lo, hi, pt, c_kind = count_bounds(ev.get("count"))
                    is_full_close = (
                        c_kind == "cohort_remainder"
                        or (len(c_state.emerged) == 0 and (lo, hi, pt) == c_state.added)
                    )
                    if is_full_close:
                        c_state.remainder_closed = True
                        active_spell.pop(key)
                        sp["end_idx"] = idx
                        sp["ai_closed"] = True
                        sp["closed_by_ai_exit"] = True
                        sp["ai_exit_idx"] = idx
                        sp["ai_exit_ev"] = ev
                        spells.append(sp)
                        _pass1_activate_derived(proc_id, pid, idx)
                    else:
                        # Partial cohort exit: update remaining capacity
                        c_state.partial_exits_lo += lo or 0
                        if hi is None:
                            c_state.partial_hi_open = True
                        else:
                            c_state.partial_exits_hi += hi
                        if pt is None:
                            c_state.partial_point_open = True
                        else:
                            c_state.partial_exits_point += pt
                        if not c_state.has_remaining():
                            c_state.remainder_closed = True
                            active_spell.pop(key)
                            sp["end_idx"] = idx
                            sp["ai_closed"] = True
                            spells.append(sp)
                            _pass1_activate_derived(proc_id, pid, idx)
                else:
                    active_spell.pop(key)
                    sp["end_idx"] = idx
                    sp["ai_closed"] = True
                    sp["closed_by_ai_exit"] = True
                    sp["ai_exit_idx"] = idx
                    sp["ai_exit_ev"] = ev
                    spells.append(sp)
                    cid = member_of_cohort.get(key)
                    if cid and cid in open_cohorts[proc_id]:
                        open_cohorts[proc_id][cid].exited_while_open.add(pid)
            elif not is_cohort:
                # Single bidder emerging directly at an exit from an active open cohort (e.g. via includes_ids)
                matched_c: _CohortState | None = next(
                    (
                        c
                        for c in open_cohorts[proc_id].values()
                        if not c.remainder_closed and not c.pending_activation and pid in c.includes_ids
                    ),
                    None,
                )
                if matched_c is None:
                    elig = _find_eligible_cohorts(
                        open_cohorts[proc_id],
                        pid=pid,
                        bidder_type=str(party.get("bidder_type", "unknown")),
                    )
                    matched_c = elig[0] if elig else None
                if matched_c is not None:
                    matched_c.emerged.add(pid)
                    matched_c.emerged_pos[pid] = idx
                    matched_c.exited_while_open.add(pid)
                    member_of_cohort[key] = matched_c.cohort_id
                    if not matched_c.has_remaining():
                        matched_c.remainder_closed = True
                        c_sp = active_spell.pop((proc_id, matched_c.cohort_id), None)
                        if c_sp is not None:
                            c_sp["end_idx"] = idx
                            c_sp["ai_closed"] = True
                            spells.append(c_sp)
                        _pass1_activate_derived(proc_id, matched_c.cohort_id, idx)
        elif et == "merger_agreement_signed" and ev.get("whole_company_signing") is not False:
            if key in active_spell:
                sp = active_spell.pop(key)
                sp["end_idx"] = idx
                sp["ai_closed"] = True
                spells.append(sp)
        elif et == "bidding_group_changed":
            gc = ev.get("group_change") or {}
            from_ids = list(gc.get("from_party_ids") or ())
            to_ids = list(gc.get("to_party_ids") or ())
            inherited = set(from_ids)
            for fid in from_ids:
                inherited |= group_ancestors.get((proc_id, fid), set())
            for tid in to_ids:
                group_ancestors[(proc_id, tid)] |= inherited
            for fid in from_ids:
                if fid not in to_ids and (proc_id, fid) in active_spell:
                    sp = active_spell.pop((proc_id, fid))
                    sp["end_idx"] = idx
                    sp["ai_closed"] = True
                    spells.append(sp)
            for tid in to_ids:
                if (proc_id, tid) not in active_spell and (proc_id, tid) not in scope_uncertain:
                    t_party = party_by_id.get(tid)
                    active_spell[(proc_id, tid)] = {
                        "proc_id": proc_id,
                        "party_id": tid,
                        "is_cohort": bool(t_party and t_party.get("role") == "cohort"),
                        "entry_idx": idx,
                        "end_idx": len(events),
                        "ai_closed": False,
                        "closed_by_process_end": False,
                        "cohort_id": None,
                    }

    _apply_known_closures(len(events))
    # Flush remaining open spells at end of filing.
    for sp in active_spell.values():
        spells.append(sp)

    # Precompute helper indices per process for fast window queries.
    events_by_proc: dict[str, list[int]] = defaultdict(list)
    for idx, ev in enumerate(events):
        events_by_proc[ev["process_id"]].append(idx)

    # Identify round boundaries per process: index of next round_opened / signing / term.
    def _next_round_or_end(proc_id: str, after_idx: int, hard_end: int) -> tuple[int, dict[str, Any] | None]:
        next_open_ev: dict[str, Any] | None = None
        for j in events_by_proc[proc_id]:
            if j <= after_idx:
                continue
            if j >= hard_end:
                return hard_end, None
            et = events[j]["event_type"]
            if et == "round_opened":
                next_open_ev = events[j]
                return j, next_open_ev
            if et == "merger_agreement_signed" and events[j].get("whole_company_signing") is not False:
                return j, None
            if et in {"process_terminated", "process_restarted"}:
                return j, None
        return hard_end, None

    def _option_a_later_bid(
        proc_id: str,
        pid: str,
        *,
        is_cohort: bool,
        t_idx: int,
        end_idx: int,
        is_p1: bool,
        is_ai_exit_spell: bool,
        ai_exit_ev: dict[str, Any] | None,
        ai_exit_idx: int | None,
        deadline_outcome: str | None = None,
        win_end: int = 0,
    ) -> dict[str, Any] | None:
        """Option A later-bid suppression strictly inside current spell ``(t_idx, end_idx)``.

        Applies only to Priority 1 (when not explicitly excluded) and Priority 3/4
        (never Priority 2 rival_exclusivity). Requires a non-uninvited whole-company
        bid that is either considered by the target or followed in the same spell by
        a non-Priority-5 exit (``!= "not_selected_at_signing"``).
        """
        for j in events_by_proc[proc_id]:
            if j <= t_idx or j >= end_idx:
                continue
            ev_j = events[j]
            if ev_j["event_type"] not in spec.WHOLE_BID_EVENT_TYPES:
                continue
            if ev_j.get("uninvited") is True:
                continue
            p_j = ev_j["party_id"]
            if is_cohort:
                if not (p_j == pid or (is_p1 and ev_j.get("from_cohort_id") == pid)):
                    continue
            elif not _bid_names(ev_j, pid):
                continue
            bid_win_end, bid_next_open = _next_round_or_end(proc_id, j, end_idx)
            considered = _bid_considered_for(
                events,
                j,
                pid,
                proc_id=proc_id,
                window_end=bid_win_end,
                next_open_ev=bid_next_open,
                deadline_outcome=(deadline_outcome if (not is_p1 and j < win_end) else None),
            )
            has_non_p5_exit_after = (
                is_ai_exit_spell
                and ai_exit_ev is not None
                and ai_exit_ev.get("event_type") != "not_selected_at_signing"
                and ai_exit_idx is not None
                and ai_exit_idx > j
            )
            if considered or has_non_p5_exit_after:
                return ev_j
        return None

    # Step 1b: For every unclosed spell (and every spell closed by an AI exit, to enforce
    # Ruling 4.1 stage-opening exclusions while preserving reported exits over Priority 3),
    # find the earliest non-undone trigger.
    # Insertions: list of (anchor_idx, placement_order, cohort_tie, synthetic_event_dict)
    # placement_order: -1 = immediately BEFORE anchor_idx (Priority 5 signing), +1 = immediately AFTER anchor_idx (P1-P4)
    insertions: list[tuple[int, int, int, dict[str, Any]]] = []
    undo_records: list[tuple[int, str, dict[str, Any]]] = []
    superseded_ai_indices: set[int] = set()
    superseded_eid_map: dict[str, str] = {}
    auto_seq = 0

    for sp in spells:
        is_ai_exit_spell = bool(sp.get("closed_by_ai_exit"))
        if sp["ai_closed"] and not is_ai_exit_spell:
            continue
        proc_id: str = sp["proc_id"]
        pid: str = sp["party_id"]
        is_cohort: bool = sp["is_cohort"]
        entry_idx: int = sp["entry_idx"]
        end_idx: int = sp["end_idx"]
        cohort_state: _CohortState | None = sp.get("cohort_state")
        ai_exit_ev: dict[str, Any] | None = sp.get("ai_exit_ev") if is_ai_exit_spell else None
        ai_exit_idx: int | None = int(sp["ai_exit_idx"]) if is_ai_exit_spell and "ai_exit_idx" in sp else None
        ai_exit_sort: dt.date | None = (
            spec.resolve_event_dates(ai_exit_ev)[0] if ai_exit_ev is not None else None
        )
        ai_exit_is_explicit = bool(ai_exit_ev is not None and not ai_exit_ev.get("inferred"))

        if not is_ai_exit_spell and is_cohort and cohort_state is not None:
            if cohort_state.remainder_closed or cohort_state.pending_activation:
                continue

        min_trigger_idx = entry_idx
        if is_cohort and sp.get("activated_idx") is not None:
            min_trigger_idx = max(min_trigger_idx, int(sp["activated_idx"]))

        unit_cohort_id: str | None = sp.get("cohort_id") or member_of_cohort.get((proc_id, pid))
        unit_ancestors: set[str] = group_ancestors.get((proc_id, pid), set())

        # Scan candidate triggers strictly inside (min_trigger_idx, end_idx) in chronological order.
        chosen: tuple[int, int, str, str, dict[str, Any], str | None, str | None] | None = None
        # tuple: (anchor_idx, placement, event_type, inferred_basis, trigger_ev, round_id, stage)

        for t_idx in events_by_proc[proc_id]:
            if t_idx <= min_trigger_idx or t_idx >= end_idx:
                continue
            if not is_ai_exit_spell and is_cohort and cohort_state is not None and not cohort_state.has_remaining(as_of_pos=t_idx):
                break
            trig = events[t_idx]
            tet = trig["event_type"]
            t_sort, t_from, t_to = spec.resolve_event_dates(trig)

            # ---- Priority 1: round_opened with explicit invited_party_ids omitting u ----
            if tet == "round_opened" and trig.get("invited_party_ids"):
                if is_ai_exit_spell and ai_exit_ev is not None:
                    if t_sort is not None and ai_exit_sort is not None:
                        if t_sort > ai_exit_sort:
                            continue
                        if t_sort == ai_exit_sort and ai_exit_ev["event_type"] == "dropped_by_target":
                            continue
                # Prevent Priority 1 cohort_remainder auto-exit from colliding with a same-date
                # explicit partial cohort exit (e.g. dropping 2 low bidders on round-opening date).
                if is_cohort and t_sort is not None:
                    has_same_date_cohort_exit = any(
                        events[k]["party_id"] == pid
                        and events[k]["event_type"] in spec.EXIT_EVENT_TYPES
                        and spec.resolve_event_dates(events[k])[0] == t_sort
                        for k in events_by_proc[proc_id]
                        if entry_idx < k < end_idx
                    )
                    if has_same_date_cohort_exit:
                        continue
                invited = set(trig["invited_party_ids"])
                explicit_excl = set(trig.get("explicit_exclusion_ids") or ())
                is_invited = (
                    pid in invited
                    or (unit_cohort_id is not None and unit_cohort_id in invited)
                    or bool(unit_ancestors & invited)
                )
                if is_invited:
                    continue

                is_explicitly_excluded = (
                    pid in explicit_excl
                    or (unit_cohort_id is not None and unit_cohort_id in explicit_excl)
                )

                # Check "never-left" undo before this round ends (unless explicitly excluded).
                win_end, next_open_ev = _next_round_or_end(proc_id, t_idx, end_idx)
                undone = False
                option_a_bid: dict[str, Any] | None = None
                if not is_explicitly_excluded:
                    for j in events_by_proc[proc_id]:
                        if j <= t_idx or j >= win_end:
                            continue
                        ev_j = events[j]
                        et_j = ev_j["event_type"]
                        p_j = ev_j["party_id"]
                        # Stage admission of u (or new member of cohort u)
                        if et_j == "stage_admission" and (
                            p_j == pid
                            or pid in (ev_j.get("invited_party_ids") or ())
                            or (is_cohort and ev_j.get("from_cohort_id") == pid)
                        ):
                            undone = True
                            break
                        # Target solicitation (contact / target_interest)
                        if et_j in {"contact", "target_interest"} and (
                            p_j == pid or (is_cohort and ev_j.get("from_cohort_id") == pid)
                        ):
                            undone = True
                            break
                        # Target-considered whole-company bid (requires positive engagement, never silence)
                        if et_j in spec.WHOLE_BID_EVENT_TYPES and (
                            _bid_names(ev_j, pid) or (is_cohort and ev_j.get("from_cohort_id") == pid)
                        ):
                            if _bid_considered_for(
                                events,
                                j,
                                pid,
                                proc_id=proc_id,
                                window_end=win_end,
                                next_open_ev=next_open_ev,
                            ):
                                undone = True
                                break
                    if not undone:
                        option_a_bid = _option_a_later_bid(
                            proc_id,
                            pid,
                            is_cohort=is_cohort,
                            t_idx=t_idx,
                            end_idx=end_idx,
                            is_p1=True,
                            is_ai_exit_spell=is_ai_exit_spell,
                            ai_exit_ev=ai_exit_ev,
                            ai_exit_idx=ai_exit_idx,
                            win_end=win_end,
                        )
                        if option_a_bid is not None:
                            undone = True
                if undone:
                    rec_info: dict[str, Any] = {"proc_id": proc_id, "party_id": pid, "trigger": trig}
                    if option_a_bid is not None:
                        rec_info["option_a_bid"] = option_a_bid
                    undo_records.append((t_idx, "not_invited", rec_info))
                    continue

                rnd_info = round_by_id.get(trig.get("round_id", ""), {})
                rnum = int(rnd_info.get("round_num", 1))
                exit_rid, exit_stage = _prev_round_for_opening(proc_id, rnum, rounds_by_proc_num)
                chosen = (t_idx, 1, "dropped_by_target", "not_invited", trig, exit_rid, exit_stage)
                break

            # ---- Priority 2: rival exclusivity_changed(granted) (no undo, never Option A) ----
            if (
                tet == "exclusivity_changed"
                and trig.get("exclusivity_action") == "granted"
                and trig["party_id"] != "target"
                and trig["party_id"] != pid
            ):
                if is_ai_exit_spell and ai_exit_ev is not None:
                    if t_sort is not None and ai_exit_sort is not None:
                        if t_sort > ai_exit_sort:
                            continue
                        if t_sort == ai_exit_sort and ai_exit_ev["event_type"] == "dropped_by_target":
                            continue
                chosen = (
                    t_idx,
                    1,
                    "dropped_by_target",
                    "rival_exclusivity",
                    trig,
                    trig.get("round_id"),
                    trig.get("stage"),
                )
                break

            # ---- Priority 3 & 4: reached deadline in round r ----
            if tet == "deadline" and trig.get("round_id"):
                if is_ai_exit_spell and ai_exit_ev is not None:
                    # Ruling 4.1: keep explicit reported exits as reported; never move
                    # a reported exit back to an earlier missed due date (Priority 3).
                    if ai_exit_is_explicit:
                        continue
                    if t_sort is not None and ai_exit_sort is not None and not (t_sort < ai_exit_sort):
                        continue
                rid = trig["round_id"]
                outcome = trig.get("deadline_outcome")

                # Did u submit a whole-company bid in round r on or before T (or same day)?
                submitted = False
                for j in events_by_proc[proc_id]:
                    if j >= end_idx:
                        break
                    ev_j = events[j]
                    if ev_j.get("round_id") != rid or ev_j["event_type"] not in spec.WHOLE_BID_EVENT_TYPES:
                        continue
                    ev_j_sort, _, _ = spec.resolve_event_dates(ev_j)
                    on_or_before = (j <= t_idx) or (
                        t_sort is not None and ev_j_sort is not None and ev_j_sort <= t_sort
                    )
                    if not on_or_before:
                        continue
                    if _bid_names(ev_j, pid) or ev_j["party_id"] in unit_ancestors:
                        submitted = True
                        break
                if submitted:
                    continue

                win_end, next_open_ev = _next_round_or_end(proc_id, t_idx, end_idx)

                # Undo ("never left") check for Priority 3 & 4
                undone = outcome == "extended"
                option_a_bid_p3: dict[str, Any] | None = None

                # For cohort Priority 4 under extended_late_bid: check if a named member of this cohort
                # submits a late bid in round r after T so we place cohort_remainder after that late bid.
                late_cohort_anchor_idx = t_idx
                late_cohort_trigger = trig

                if not undone:
                    # Check if next round explicitly invites u
                    if next_open_ev is not None:
                        next_inv = set(next_open_ev.get("invited_party_ids") or ())
                        if pid in next_inv or (unit_cohort_id and unit_cohort_id in next_inv):
                            undone = True

                if not undone:
                    for j in events_by_proc[proc_id]:
                        if j <= t_idx or j >= win_end:
                            continue
                        ev_j = events[j]
                        et_j = ev_j["event_type"]
                        p_j = ev_j["party_id"]
                        if is_cohort:
                            # Cohort itself submitting a late cohort bid or being admitted
                            if et_j in spec.WHOLE_BID_EVENT_TYPES and p_j == pid:
                                if _is_bid_considered_by_target(
                                    events,
                                    j,
                                    proc_id=proc_id,
                                    pid=pid,
                                    window_end=win_end,
                                    next_open_ev=next_open_ev,
                                    deadline_outcome=outcome,
                                ):
                                    undone = True
                                    break
                            if et_j == "stage_admission" and (
                                p_j == pid or pid in (ev_j.get("invited_party_ids") or ())
                            ):
                                undone = True
                                break
                            # If an individual member of this cohort bids late in round r, advance anchor
                            # so that member emerges before cohort_remainder closes the non-submitters.
                            if (
                                et_j in spec.WHOLE_BID_EVENT_TYPES
                                and ev_j.get("round_id") == rid
                                and (
                                    ev_j.get("from_cohort_id") == pid
                                    or pid in (ev_j.get("from_cohort_ids") or ())
                                    or member_of_cohort.get((proc_id, p_j)) == pid
                                )
                            ):
                                late_cohort_anchor_idx = j
                                late_cohort_trigger = ev_j
                        else:
                            # Single bidder u: late bid considered, admitted, or granted more time
                            if et_j in spec.WHOLE_BID_EVENT_TYPES and _bid_names(ev_j, pid):
                                if _bid_considered_for(
                                    events,
                                    j,
                                    pid,
                                    proc_id=proc_id,
                                    window_end=win_end,
                                    next_open_ev=next_open_ev,
                                    deadline_outcome=outcome,
                                ):
                                    undone = True
                                    break
                            if et_j == "stage_admission" and (
                                p_j == pid or pid in (ev_j.get("invited_party_ids") or ())
                            ):
                                undone = True
                                break
                            if p_j == pid and et_j in {"deadline_revised", "deadline_set"}:
                                undone = True
                                break
                            if p_j == pid and et_j == "exclusivity_changed" and ev_j.get("exclusivity_action") in {
                                "granted",
                                "extended",
                            }:
                                undone = True
                                break
                            if (
                                outcome in {"passed_without_action", "extended_late_bid"}
                                and (
                                    (p_j == pid and et_j in {"contact", "target_interest", "other_material_event"})
                                    or (
                                        et_j == "differential_info"
                                        and pid in (ev_j.get("recipient_party_ids") or ())
                                    )
                                )
                            ):
                                if not (
                                    et_j == "other_material_event"
                                    and ev_j.get("material_kind") == "admission_refused"
                                ):
                                    undone = True
                                    break

                if not undone:
                    option_a_bid_p3 = _option_a_later_bid(
                        proc_id,
                        pid,
                        is_cohort=is_cohort,
                        t_idx=t_idx,
                        end_idx=end_idx,
                        is_p1=False,
                        is_ai_exit_spell=is_ai_exit_spell,
                        ai_exit_ev=ai_exit_ev,
                        ai_exit_idx=ai_exit_idx,
                        deadline_outcome=outcome,
                        win_end=win_end,
                    )
                    if option_a_bid_p3 is not None:
                        undone = True

                if undone:
                    rec_info_p3: dict[str, Any] = {"proc_id": proc_id, "party_id": pid, "trigger": trig}
                    if option_a_bid_p3 is not None:
                        rec_info_p3["option_a_bid"] = option_a_bid_p3
                    undo_records.append(
                        (
                            t_idx,
                            "cohort_non_submitter" if is_cohort else "missed_deadline",
                            rec_info_p3,
                        )
                    )
                    continue

                if is_cohort:
                    # Re-check if cohort still has remaining silent members at the anchor position
                    if not is_ai_exit_spell and cohort_state is not None and not cohort_state.has_remaining(as_of_pos=late_cohort_anchor_idx):
                        continue
                    chosen = (
                        late_cohort_anchor_idx,
                        1,
                        "did_not_submit",
                        "cohort_non_submitter",
                        late_cohort_trigger,
                        rid,
                        None,
                    )
                else:
                    chosen = (t_idx, 1, "did_not_submit", "missed_deadline", trig, rid, None)
                break

            # ---- Priority 5: still open at whole-company merger_agreement_signed ----
            if (
                not is_ai_exit_spell
                and tet == "merger_agreement_signed"
                and trig.get("whole_company_signing") is not False
                and trig["party_id"] != pid
            ):
                chosen = (
                    t_idx,
                    -1,
                    "not_selected_at_signing",
                    "open_at_signing",
                    trig,
                    trig.get("round_id"),
                    trig.get("stage"),
                )
                break

        if chosen is None:
            continue

        anchor_idx, placement, exit_et, basis, trig_ev, exit_rid, exit_stage = chosen
        auto_seq += 1
        rnum_disp = round_by_id[trig_ev["round_id"]]["round_num"] if trig_ev.get("round_id") in round_by_id else None
        note_by_basis = {
            "not_invited": f"Auto-closed (not invited to Round {rnum_disp})." if rnum_disp else "Auto-closed (not invited to next stage).",
            "rival_exclusivity": "Auto-closed (rival granted exclusivity).",
            "missed_deadline": f"Auto-closed (did not submit by Round {rnum_disp} deadline)." if rnum_disp else "Auto-closed (did not submit by deadline).",
            "cohort_non_submitter": f"Auto-closed (non-submitting cohort remainder at Round {rnum_disp} deadline)." if rnum_disp else "Auto-closed (non-submitting cohort remainder).",
            "open_at_signing": "Auto-closed (not selected at signing).",
        }
        synth_exit_reason = "not_stated"
        synth_quote = trig_ev["quote"]
        synth_page = trig_ev["page"]
        synth_note = note_by_basis[basis]
        if is_ai_exit_spell and ai_exit_ev is not None:
            ai_reason = str(ai_exit_ev.get("exit_reason") or "not_stated")
            if ai_reason != "not_stated":
                synth_exit_reason = ai_reason
            if ai_exit_is_explicit:
                synth_quote = ai_exit_ev["quote"]
                synth_page = ai_exit_ev["page"]
            ai_date_disp = (
                ai_exit_sort.isoformat()
                if ai_exit_sort is not None
                else str(ai_exit_ev.get("when") or ai_exit_ev.get("date") or "later")
            )
            ai_ev_label = ai_exit_ev["event_type"].replace("_", " ")
            ai_orig_note = str(ai_exit_ev.get("note") or "").strip()
            later_detail = f" Later {ai_ev_label} on {ai_date_disp} supplies exit reason (no second exit)."
            if ai_orig_note:
                later_detail = f" Later {ai_ev_label} on {ai_date_disp}: {ai_orig_note}"
            synth_note = f"{note_by_basis[basis]}{later_detail}"

        synth: dict[str, Any] = {
            "id": f"auto_{auto_seq}",
            "process_id": proc_id,
            "party_id": pid,
            "event_type": exit_et,
            "inferred": True,
            "inferred_basis": basis,
            "exit_reason": synth_exit_reason,
            "quote": synth_quote,
            "page": synth_page,
            "note": synth_note,
            "_synthetic": True,
            "_exit_source": "layer3_auto",
            "_source_event_id": trig_ev["id"],
        }
        if is_ai_exit_spell and ai_exit_ev is not None:
            synth["_superseded_event_id"] = ai_exit_ev["id"]
            superseded_ai_indices.add(int(sp["ai_exit_idx"]))
            superseded_eid_map[ai_exit_ev["id"]] = synth["id"]
        if exit_rid is not None:
            synth["round_id"] = exit_rid
        else:
            synth["stage"] = exit_stage or "pre"

        # Copy exact date structure from trigger event so sort_date / date_from / date_to stay aligned.
        for df in ("date", "when", "sort_date", "date_from", "date_to", "sort_date_raised"):
            if df in trig_ev:
                synth[df] = trig_ev[df]

        if is_cohort:
            synth["count"] = {"kind": "cohort_remainder"}

        # Order cohort_remainder AFTER single-bidder exits at the same anchor so single exits run first cleanly.
        cohort_tie = 1 + auto_depth.get((proc_id, pid), 0) if is_cohort else 0
        insertions.append((anchor_idx, placement, cohort_tie, synth))

    # Rerun with every cohort closed where its exit lands in the unified stream (including a
    # recorded exit re-anchored earlier by a lockout), so linked cohorts activate there and
    # unlinked named bidders emerge only from cohorts still open, as in Pass 2.
    found = frozenset(
        (synth["process_id"], synth["party_id"], anchor_idx, placement, cohort_tie)
        for anchor_idx, placement, cohort_tie, synth in insertions
        if (synth.get("count") or {}).get("kind") == "cohort_remainder"
    )
    # A set already tried means the closures cycle; stop there so the reruns always end.
    if found != known_closures and found not in tried_closures:
        return _synthesize_auto_exits(
            events,
            process_num_by_id=process_num_by_id,
            process_id_by_num=process_id_by_num,
            round_by_id=round_by_id,
            rounds_by_proc_num=rounds_by_proc_num,
            party_by_id=party_by_id,
            audit=audit,
            scope_uncertain=scope_uncertain,
            known_closures=found,
            tried_closures=tried_closures | {known_closures},
        )

    # Merge synthetic exits into unified chronological event stream (dropping superseded duplicate exits).
    before_map: dict[int, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    after_map: dict[int, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for anchor_idx, placement, cohort_tie, synth in insertions:
        if placement < 0:
            before_map[anchor_idx].append((cohort_tie, synth))
        else:
            after_map[anchor_idx].append((cohort_tie, synth))

    unified: list[dict[str, Any]] = []
    for idx, ev in enumerate(events):
        if idx in before_map:
            for _, synth in sorted(before_map[idx], key=lambda x: (x[0], x[1]["party_id"])):
                unified.append(synth)
        if idx not in superseded_ai_indices:
            unified.append(ev)
        if idx in after_map:
            for _, synth in sorted(after_map[idx], key=lambda x: (x[0], x[1]["party_id"])):
                unified.append(synth)

    return unified, undo_records, superseded_eid_map


# ---------------------------------------------------------------------------
# Main deterministic derivation entrypoint
# ---------------------------------------------------------------------------
def derive_deal(
    data: dict[str, Any],
    *,
    slug: str | None = None,
    source_path: str | None = None,
) -> DerivedDeal:
    """Deterministically derive all Layer 3 estimation tables & Layer 2 fields from one JSON ledger."""
    if not isinstance(data, dict):
        raise DeriveError("Ledger JSON root must be an object.")
    raw_deal = data.get("deal")
    if not isinstance(raw_deal, dict):
        raise DeriveError("Ledger JSON missing 'deal' object.")

    deal_slug = slug or raw_deal.get("slug") or (Path(source_path).stem if source_path else "unknown-deal")
    raw_processes = list(data.get("processes") or ())
    raw_rounds = list(data.get("rounds") or ())
    raw_parties = list(data.get("parties") or ())
    raw_events = list(data.get("events") or ())
    raw_questions = list(data.get("questions") or ())

    if not raw_processes:
        raise DeriveError("Ledger JSON must contain at least one process.")

    process_by_id: dict[str, dict[str, Any]] = {p["id"]: p for p in raw_processes}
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

    audit = _AuditCollector(deal=deal_slug)

    # Identify unflagged partial-only candidates BEFORE Pass 1 auto-closure so synthetic
    # auto-exits cannot mask unclosed partial-only parties or leak them into whole-company counts.
    bid_types_by_proc_party: dict[tuple[str, str], set[str]] = defaultdict(set)
    non_partial_by_proc_party: set[tuple[str, str]] = set()
    exit_by_proc_party: set[tuple[str, str]] = set()
    for ev in raw_events:
        proc_id, pid, et = ev["process_id"], ev["party_id"], ev["event_type"]
        if pid == spec.TARGET_PARTY_ID:
            continue
        if et in spec.BID_EVENT_TYPES:
            bid_types_by_proc_party[(proc_id, pid)].add(et)
        if et != "other_scope_bid":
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

    # -----------------------------------------------------------------------
    # Pass 1: Synthesize Priority 1-5 silent exits with "never-left" undo
    # -----------------------------------------------------------------------
    unified_events, undo_records, superseded_eid_map = _synthesize_auto_exits(
        raw_events,
        process_num_by_id=process_num_by_id,
        process_id_by_num=process_id_by_num,
        round_by_id=round_by_id,
        rounds_by_proc_num=rounds_by_proc_num,
        party_by_id=party_by_id,
        audit=audit,
        scope_uncertain=scope_uncertain,
    )

    # Assign final unified sequential row numbers 1..M (mapping superseded AI exit IDs to their earliest trigger)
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

    # Emit audit flags for every accepted auto-exit and undo.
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
                audit.add(
                    "low",
                    f"auto_exit.{ev['inferred_basis']}",
                    f"Synthesized {ev['event_type']} ({ev['inferred_basis']}) for {_who(pid)} "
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

    # -----------------------------------------------------------------------
    # Pass 2: Participation & Live Rival Bounds on unified chronological stream
    # -----------------------------------------------------------------------
    # Scope-uncertain cohorts add only an upper bound (None = open-ended) and never exit.
    uncertain_cohort_hi: dict[str, dict[str, int | None]] = defaultdict(dict)
    status: dict[tuple[str, str], str] = {}
    open_cohorts: dict[str, dict[str, _CohortState]] = defaultdict(dict)
    contact_only_cohorts = _collect_contact_only_cohorts(unified_events, party_by_id)
    member_of_cohort: dict[tuple[str, str], str] = {}
    entered: dict[tuple[str, str], tuple[int, int | None, int | None]] = {}
    closed_procs: set[str] = set()
    open_units: dict[str, set[str]] = defaultdict(set)
    live_single: dict[str, set[str]] = defaultdict(set)
    group_ancestors: dict[tuple[str, str], set[str]] = defaultdict(set)
    proc_has_prior_nda_or_bid: set[str] = set()

    # Precompute per-signing checkpoint positions for block.live_after_signing:
    # after same-day closing exits prior to any stage=="post" go-shop or new entry.
    signing_checkpoints: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for s_pos, s_ev in enumerate(unified_events):
        if (
            s_ev["event_type"] == "merger_agreement_signed"
            and s_ev.get("whole_company_signing") is not False
        ):
            s_proc = s_ev["process_id"]
            s_date = spec.resolve_event_dates(s_ev)[0]
            chk = s_pos
            for k in range(s_pos + 1, len(unified_events)):
                ev_k = unified_events[k]
                if ev_k["process_id"] != s_proc:
                    continue
                if ev_k.get("stage") == "post":
                    break
                if spec.resolve_event_dates(ev_k)[0] != s_date:
                    break
                et_k = ev_k["event_type"]
                if et_k in (
                    ENTRY_EVENT_TYPES
                    | {"re_entered", "merger_agreement_signed"}
                    | spec.PROCESS_MARKER_EVENT_TYPES
                ):
                    break
                p_k = party_by_id.get(ev_k["party_id"])
                if et_k in spec.EXIT_EVENT_TYPES and not (p_k and p_k.get("scope_only_partial") is True):
                    chk = k
            signing_checkpoints[chk].append(s_ev)

    # Round opening snapshots (updated for same-day prior-round exits & same-day re-entries)
    openings: dict[tuple[str, str], dict[str, Any]] = {}
    opened_on: dict[str, tuple[tuple[str, str], int, dt.date | None]] = {}
    opening_reentries: set[tuple[str, str, int]] = set()

    participation: list[dict[str, Any]] = []
    live_at: dict[str, tuple[int, int | None, int | None]] = {}
    status_at: dict[str, str | None] = {}
    changed_eids: set[str] = set()
    # Store computed (exact_count, lo, hi, point, kind) per event_id for events/bids tables
    event_count_meta: dict[str, tuple[int | None, int | None, int | None, int | None, str]] = {}
    # Store Decision C exit meta per event_id
    event_exit_meta: dict[str, dict[str, Any]] = {}

    def _has_open_cohort(proc_id: str) -> bool:
        return any(c.has_remaining() for c in open_cohorts[proc_id].values())

    def _recount(proc_id: str) -> dict[str, Any]:
        """Live rivals counted from the units themselves: named bidders plus each open cohort's remainder.

        Every unit carries its own bounds, so one cohort's open-ended partial exit lowers
        only that cohort's lower bound and can never erase another unit's contribution.
        """
        named = live_single[proc_id]
        certain = sum(1 for k in named if (proc_id, k) not in scope_uncertain)
        s: dict[str, Any] = {"lo": certain, "hi": len(named), "point": certain, "hi_open": set(), "point_open": set()}
        for cid, c in open_cohorts[proc_id].items():
            if c.remainder_closed or c.pending_activation:
                continue
            r_lo, r_hi, r_pt = c.reported_bounds()
            s["lo"] += r_lo
            if r_hi is None:
                s["hi_open"].add(cid)
            else:
                s["hi"] += r_hi
            if r_pt is None:
                s["point_open"].add(cid)
            else:
                s["point"] += r_pt
        for cid, u_hi in uncertain_cohort_hi[proc_id].items():
            if u_hi is None:
                s["hi_open"].add(cid)
            else:
                s["hi"] += u_hi
        return s

    def _live(proc_id: str) -> tuple[int, int | None, int | None]:
        return _live_of(_recount(proc_id))

    def _at_opening(et: str, ev_round: Any, open_round_num: int) -> bool:
        return (
            isinstance(ev_round, int)
            and (
                (et in spec.EXIT_EVENT_TYPES and ev_round < open_round_num)
                or (et == "re_entered" and ev_round == open_round_num)
            )
        )

    def _activate_derived_pass2(
        proc_id: str,
        closed_parent_id: str,
    ) -> list[tuple[_CohortState, tuple[int, int | None, int | None]]]:
        ready: list[tuple[_CohortState, tuple[int, int | None, int | None]]] = []
        queue = [closed_parent_id]
        while queue:
            cid_closed = queue.pop(0)
            acts = _activate_ready_derived_cohorts(
                proc_id, cid_closed, open_cohorts[proc_id], member_of_cohort
            )
            for c_agg, rest in acts:
                if not c_agg.has_remaining():
                    c_agg.remainder_closed = True
                    status[(proc_id, c_agg.cohort_id)] = "exited"
                    open_units[proc_id].discard(c_agg.cohort_id)
                    entered.pop((proc_id, c_agg.cohort_id), None)
                    queue.append(c_agg.cohort_id)
                else:
                    entered[(proc_id, c_agg.cohort_id)] = c_agg.added
                    ready.append((c_agg, rest))
        return ready

    def _check_signing_checkpoints(pos_idx: int) -> None:
        for s_ev in signing_checkpoints.get(pos_idx, ()):
            s_proc = s_ev["process_id"]
            s_pnum = process_num_by_id[s_proc]
            end_lo, end_hi, end_pt = _live(s_proc)
            if (end_lo, end_hi, end_pt) != (0, 0, 0) or bool(open_units[s_proc]):
                open_names = ", ".join(sorted(_who(u) for u in open_units[s_proc])) or "unnamed cohort members"
                audit.add(
                    "high",
                    "block.live_after_signing",
                    f"Process {s_pnum} still has live rivals [{end_lo}, {end_hi if end_hi is not None else 'open'}] "
                    f"(point {end_pt if end_pt is not None else 'open'}) after signing {s_ev['id']} "
                    f"(#{eid_to_row[s_ev['id']]}); open units: {open_names}.",
                    process_id=s_proc,
                    process=s_pnum,
                    round_id=s_ev.get("round_id") or "",
                    round_val=_round_val(s_ev),
                    event_id=s_ev["id"],
                    row=eid_to_row[s_ev["id"]],
                    party_id=s_ev["party_id"],
                    who=_who(s_ev["party_id"]),
                )

    for pos, ev in enumerate(unified_events):
        eid = ev["id"]
        row_num = eid_to_row[eid]
        proc_id = ev["process_id"]
        pnum = process_num_by_id[proc_id]
        rid = ev.get("round_id") or ""
        rval = _round_val(ev)
        pid = ev["party_id"]
        et = ev["event_type"]
        party = party_by_id.get(pid)
        role = party.get("role") if party else None
        is_cohort = role == "cohort"
        btype_raw = str(party.get("bidder_type", "")) if party and role in spec.BIDDER_ROLES else ""
        btype_excel = spec.BIDDER_TYPE_TO_EXCEL.get(btype_raw, "")
        sort_d, from_d, to_d = spec.resolve_event_dates(ev)
        when_disp = _event_when_display(ev, sort_d)
        inferred_str = "Y" if ev.get("inferred") is True else ""

        # Partial-only / other_scope_bid never mutate whole-company live counts.
        if et == "other_scope_bid" or (party and party.get("scope_only_partial") is True):
            if is_cohort and "count" in ev:
                c_lo, c_hi, c_pt, c_kind = count_bounds(ev.get("count"))
                ex_c = _exact_count_cell(ev.get("count"), lo=c_lo, hi=c_hi)
                event_count_meta[eid] = (ex_c, c_lo, c_hi, c_pt, c_kind)
            elif role == "bidder":
                event_count_meta[eid] = (1, 1, 1, 1, "exact")
            live_at[eid] = _live(proc_id)
            status_at[eid] = status.get((proc_id, pid))
            _check_signing_checkpoints(pos)
            continue

        # Process markers close the target process cleanly.
        if et in spec.PROCESS_MARKER_EVENT_TYPES:
            target_proc = (
                proc_id
                if et == "process_terminated"
                else process_id_by_num.get(pnum - 1)
            )
            if target_proc is not None and target_proc not in closed_procs:
                closed_procs.add(target_proc)
                before = _live(target_proc)
                uncertain_cohort_hi[target_proc].clear()
                for k in list(open_units[target_proc]):
                    status[(target_proc, k)] = "exited"
                open_units[target_proc].clear()
                live_single[target_proc].clear()
                open_cohorts[target_proc].clear()
                t_pnum = process_num_by_id[target_proc]
                if before == (0, 0, 0):
                    ex_c, c_kind = None, "blank"
                elif before[1] is not None and before[0] == before[1]:
                    ex_c, c_kind = before[0], "exact"
                elif before[1] is not None:
                    ex_c, c_kind = None, "range"
                else:
                    ex_c, c_kind = None, "at_least"
                event_count_meta[eid] = (ex_c, before[0], before[1], before[2], c_kind)
                restart_txt = f" (via process_restarted of process {pnum})" if target_proc != proc_id else ""
                participation.append({
                    "deal": deal_slug,
                    "process_id": target_proc,
                    "process": t_pnum,
                    "round_id": rid if target_proc == proc_id else "",
                    "round": rval if target_proc == proc_id else "",
                    "event_id": eid,
                    "row": row_num,
                    "when": when_disp,
                    "sort_date": _iso_str(sort_d),
                    "date_from": _iso_str(from_d),
                    "date_to": _iso_str(to_d),
                    "party_id": pid,
                    "who": _who(pid),
                    "unit": spec.unit_key(_who(pid)),
                    "type": btype_excel,
                    "event_type": et,
                    "event": spec.EVENT_TYPE_TO_EXCEL[et],
                    "change": "process closure",
                    "inferred": inferred_str,
                    "exit_inferred": "",
                    "exit_actor": "",
                    "exit_source": "",
                    "inferred_basis": "",
                    "exit_reason": "",
                    "exit__inferred_as_dropout": "",
                    "exit__inferred_as_censoring": "",
                    "count_kind": c_kind,
                    "count_lo": before[0],
                    "count_hi": before[1],
                    "count_point": before[2],
                    "delta_lo": -before[0],
                    "delta_hi": None if before[1] is None else -before[1],
                    "delta_point": None if before[2] is None else -before[2],
                    "live_lo": 0,
                    "live_hi": 0,
                    "live_point": 0,
                    "flag": _flag_str(eid),
                    "note": f"closes process {t_pnum}{restart_txt}; live before: {before}",
                })
            live_at[eid] = _live(proc_id)
            status_at[eid] = status.get((proc_id, pid))
            _check_signing_checkpoints(pos)
            continue

        if et == "round_opened":
            # Snapshot opening state for this round.
            openings[(proc_id, rid)] = _recount(proc_id)
            if rid in round_by_id:
                opened_on[proc_id] = ((proc_id, rid), int(round_by_id[rid]["round_num"]), sort_d)
            live_lo, live_hi, live_pt = _live(proc_id)
            live_at[eid] = (live_lo, live_hi, live_pt)
            status_at[eid] = None
            participation.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rval,
                "event_id": eid,
                "row": row_num,
                "when": when_disp,
                "sort_date": _iso_str(sort_d),
                "date_from": _iso_str(from_d),
                "date_to": _iso_str(to_d),
                "party_id": pid,
                "who": _who(pid),
                "unit": spec.unit_key(_who(pid)),
                "type": btype_excel,
                "event_type": et,
                "event": spec.EVENT_TYPE_TO_EXCEL[et],
                "change": "round opening",
                "inferred": inferred_str,
                "exit_inferred": "",
                "exit_actor": "",
                "exit_source": "",
                "inferred_basis": "",
                "exit_reason": "",
                "exit__inferred_as_dropout": "",
                "exit__inferred_as_censoring": "",
                "count_kind": "",
                "count_lo": None,
                "count_hi": None,
                "count_point": None,
                "delta_lo": None,
                "delta_hi": None,
                "delta_point": None,
                "live_lo": live_lo,
                "live_hi": live_hi,
                "live_point": live_pt,
                "flag": _flag_str(eid),
                "note": str(ev.get("note") or ""),
            })
            _check_signing_checkpoints(pos)
            continue

        # Default count metadata for non-participation bidder events
        if role not in spec.BIDDER_ROLES:
            live_at[eid] = _live(proc_id)
            status_at[eid] = None
            _check_signing_checkpoints(pos)
            continue

        if et in (spec.WHOLE_BID_EVENT_TYPES | {"nda_signed"}):
            proc_has_prior_nda_or_bid.add(proc_id)

        count_obj = ev.get("count") if is_cohort else None
        lo, hi, pt, c_kind = count_bounds(count_obj)
        prior = status.get((proc_id, pid))
        change = ""
        delta: tuple[int | None, int | None, int | None] | None = None
        cohort_closed = False  # this event closed a cohort and collapsed its remainder
        pending_activations: list[tuple[_CohortState, tuple[int, int | None, int | None]]] = []
        extra_exit: dict[str, Any] = {}
        state_before = _recount(proc_id)
        live_before = _live_of(state_before)

        # ---- Entries & Re-entries ----
        if et in ENTRY_EVENT_TYPES or et == "re_entered":
            if et == "re_entered":
                if prior != "exited":
                    audit.add(
                        "high",
                        "block.reentry_without_exit",
                        f"re_entered for {_who(pid)} without a prior recorded exit in process {pnum}.",
                        process_id=proc_id,
                        process=pnum,
                        round_id=rid,
                        round_val=rval,
                        event_id=eid,
                        row=row_num,
                        party_id=pid,
                        who=_who(pid),
                    )
                change = "re-entry"
                delta = (lo, hi, pt)
                status[(proc_id, pid)] = "live"
                entered[(proc_id, pid)] = (lo or 0, hi, pt)
                open_units[proc_id].add(pid)
                if is_cohort:
                    cnt = count_obj or {}
                    open_cohorts[proc_id][pid] = _CohortState(
                        cohort_id=pid,
                        bidder_type=btype_raw or "unknown",
                        entry_pos=pos,
                        added=(lo or 0, hi, pt),
                        includes_ids=set(cnt.get("includes_ids") or ()),
                        excluding_ids=set(cnt.get("excluding_ids") or ()),
                    )
                else:
                    live_single[proc_id].add(pid)
            elif prior in ("live", "won"):
                pass
            elif prior == "exited":
                if et in spec.WHOLE_BID_EVENT_TYPES:
                    if ev.get("uninvited") is True:
                        audit.add(
                            "high",
                            "participation.bid_after_exit",
                            f"Uninvited {et} for {_who(pid)} after exit with no re_entered event in process {pnum}.",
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
                        audit.add(
                            "high",
                            "block.bid_after_exit",
                            f"{et} for {_who(pid)} after exit with no re_entered event in process {pnum}.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
            elif (proc_id, pid) in scope_uncertain:
                change = "entry (scope uncertain)"
                delta = (0, hi, 0)
                status[(proc_id, pid)] = "live"
                open_units[proc_id].add(pid)
                if is_cohort:
                    uncertain_cohort_hi[proc_id][pid] = hi
                else:
                    live_single[proc_id].add(pid)
            elif is_cohort:
                cnt = count_obj or {}
                raw_incl = set(cnt.get("includes_ids") or ())
                excl_ids = set(cnt.get("excluding_ids") or ())
                from_cids = list(ev.get("from_cohort_ids") or ())
                if from_cids:
                    already_live = {x for x in raw_incl if status.get((proc_id, x)) == "live"}
                    n_al = len(already_live)
                    if hi is not None and hi < n_al:
                        audit.add(
                            "high",
                            "block.cohort_overcount",
                            f"Aggregate cohort {_who(pid)} has upper count {hi} smaller than "
                            f"{n_al} already-live included party(ies) in process {pnum}.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    drawn_lo = max(0, (lo or 0) - n_al)
                    drawn_hi = None if hi is None else max(0, hi - n_al)
                    drawn_pt = None if pt is None else max(0, pt - n_al)
                    open_parents = [
                        open_cohorts[proc_id][p_id]
                        for p_id in from_cids
                        if p_id in open_cohorts[proc_id] and not open_cohorts[proc_id][p_id].remainder_closed
                    ]
                    if open_parents:
                        cap_hi = (
                            None
                            if any(p.remaining_bounds()[1] is None for p in open_parents)
                            else sum(p.remaining_bounds()[1] or 0 for p in open_parents)
                        )
                        if cap_hi is not None and drawn_lo > cap_hi:
                            audit.add(
                                "high",
                                "block.cohort_overcount",
                                f"Aggregate cohort {_who(pid)} draws {drawn_lo} net unit(s) from "
                                f"parent cohorts {from_cids}, exceeding remaining capacity {cap_hi}.",
                                process_id=proc_id,
                                process=pnum,
                                round_id=rid,
                                round_val=rval,
                                event_id=eid,
                                row=row_num,
                                party_id=pid,
                                who=_who(pid),
                            )
                        change = "entry (from cohorts)"
                        delta = (0, 0, 0)
                        c_state = _CohortState(
                            cohort_id=pid,
                            bidder_type=btype_raw or "unknown",
                            entry_pos=pos,
                            added=(drawn_lo, drawn_hi, drawn_pt),
                            includes_ids=raw_incl - already_live,
                            excluding_ids=excl_ids,
                            parent_cohort_ids=frozenset(p.cohort_id for p in open_parents),
                            pending_activation=True,
                            pool_hi=(
                                cap_hi
                                if drawn_hi is None
                                and cap_hi is not None
                                and drawn_lo <= cap_hi
                                and {p.cohort_id for p in open_parents} == set(from_cids)
                                else None
                            ),
                        )
                        status[(proc_id, pid)] = "live"
                        open_units[proc_id].add(pid)
                        open_cohorts[proc_id][pid] = c_state
                    elif all((proc_id, p_id) in contact_only_cohorts for p_id in from_cids):
                        change = "entry"
                        delta = (drawn_lo, drawn_hi, drawn_pt)
                        status[(proc_id, pid)] = "live"
                        entered[(proc_id, pid)] = (drawn_lo, drawn_hi, drawn_pt)
                        open_units[proc_id].add(pid)
                        open_cohorts[proc_id][pid] = _CohortState(
                            cohort_id=pid,
                            bidder_type=btype_raw or "unknown",
                            entry_pos=pos,
                            added=(drawn_lo, drawn_hi, drawn_pt),
                            includes_ids=raw_incl - already_live,
                            excluding_ids=excl_ids,
                        )
                    else:
                        if drawn_lo > 0:
                            audit.add(
                                "high",
                                "block.cohort_overcount",
                                f"Aggregate cohort {_who(pid)} references closed parent cohort(s) "
                                f"{from_cids} while drawing {drawn_lo} unit(s) in process {pnum}.",
                                process_id=proc_id,
                                process=pnum,
                                round_id=rid,
                                round_val=rval,
                                event_id=eid,
                                row=row_num,
                                party_id=pid,
                                who=_who(pid),
                            )
                        change = "entry"
                        delta = (drawn_lo, drawn_hi, drawn_pt)
                        status[(proc_id, pid)] = "live"
                        entered[(proc_id, pid)] = (drawn_lo, drawn_hi, drawn_pt)
                        open_units[proc_id].add(pid)
                        open_cohorts[proc_id][pid] = _CohortState(
                            cohort_id=pid,
                            bidder_type=btype_raw or "unknown",
                            entry_pos=pos,
                            added=(drawn_lo, drawn_hi, drawn_pt),
                            includes_ids=raw_incl - already_live,
                            excluding_ids=excl_ids,
                        )
                else:
                    if et in spec.WHOLE_BID_EVENT_TYPES and _has_open_cohort(proc_id):
                        audit.add(
                            "high",
                            "cohort.unlinked_bid_cohort",
                            f"Cohort {_who(pid)} entered on {et} while another cohort is already open "
                            f"in process {pnum} without from_cohort_ids; verify no double-counting.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    overlap_live = sorted(
                        x
                        for x in raw_incl
                        if status.get((proc_id, x)) == "live" and x not in excl_ids
                    )
                    if overlap_live:
                        audit.add(
                            "high",
                            "block.cohort_overcount",
                            f"Unlinked cohort {_who(pid)} includes already-live party(ies) "
                            f"{', '.join(_who(x) for x in overlap_live)} without from_cohort_ids "
                            f"or excluding_ids in process {pnum}.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    change = "entry"
                    delta = (lo, hi, pt)
                    status[(proc_id, pid)] = "live"
                    entered[(proc_id, pid)] = (lo or 0, hi, pt)
                    open_units[proc_id].add(pid)
                    c_state = _CohortState(
                        cohort_id=pid,
                        bidder_type=btype_raw or "unknown",
                        entry_pos=pos,
                        added=(lo or 0, hi, pt),
                        includes_ids=raw_incl,
                        excluding_ids=excl_ids,
                    )
                    open_cohorts[proc_id][pid] = c_state
                if c_kind == "range":
                    audit.add(
                        "medium",
                        "count.range_cohort",
                        f"Cohort {_who(pid)} entered with honest range [{lo}, {hi}].",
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
                # Single bidder entry: zero-regex stock-vs-step cohort membership
                cls_label, matched_cid = _classify_single_entry_cohort(
                    ev,
                    pos,
                    proc_id=proc_id,
                    pid=pid,
                    bidder_type=btype_raw or "unknown",
                    open_cohorts=open_cohorts[proc_id],
                    events=unified_events,
                    contact_only_cohorts=contact_only_cohorts,
                )
                if cls_label in ("entry (cohort member)", "entry (presumed cohort member)") and matched_cid is not None:
                    c_obj = open_cohorts[proc_id][matched_cid]
                    if c_obj.remaining_bounds()[1] == 0:
                        audit.add(
                            "high",
                            "block.cohort_overcount",
                            f"{_who(pid)} emerged from cohort {_who(matched_cid)} which has 0 remaining capacity "
                            f"in process {pnum}.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    change = cls_label
                    delta = (0, 0, 0)
                    c_obj.emerged.add(pid)
                    member_of_cohort[(proc_id, pid)] = matched_cid
                    if cls_label == "entry (presumed cohort member)":
                        audit.add(
                            "medium",
                            "cohort.presumed_member",
                            f"{_who(pid)} first entered on {et} after open cohort {_who(matched_cid)} "
                            "without from_cohort_id/outside_cohorts; counted inside cohort (delta=0).",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    # Bug #3 fix: if emergence exhausts cohort capacity to 0, close cohort cleanly.
                    if not c_obj.has_remaining():
                        c_obj.remainder_closed = True
                        status[(proc_id, matched_cid)] = "exited"
                        open_units[proc_id].discard(matched_cid)
                        entered.pop((proc_id, matched_cid), None)
                        pending_activations = _activate_derived_pass2(proc_id, matched_cid)
                        if c_obj.added[1] is None or len(c_obj.emerged) + c_obj.partial_exits_lo <= c_obj.added[1]:
                            cohort_closed = True
                            delta = None
                elif cls_label == "entry (late contact)":
                    change = "entry (late contact)"
                    delta = (1, 1, 1)
                    entered[(proc_id, pid)] = (1, 1, 1)
                    audit.add(
                        "medium",
                        "cohort.late_contact_entrant",
                        f"{_who(pid)} had its own post-cohort contact event and no cohort link; "
                        "counted as a new entrant (+1).",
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
                    if cls_label == "entry (from_cohort_closed)":
                        audit.add(
                            "medium",
                            "cohort.from_cohort_not_open",
                            f"{_who(pid)} references from_cohort_id={ev.get('from_cohort_id')!r}, "
                            "which is not an open cohort in this process; counted as a new entrant (+1).",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    change = "entry"
                    delta = (1, 1, 1)
                    entered[(proc_id, pid)] = (1, 1, 1)
                status[(proc_id, pid)] = "live"
                open_units[proc_id].add(pid)
                live_single[proc_id].add(pid)

        # ---- Exits & Whole-Company Signing ----
        elif et in spec.EXIT_EVENT_TYPES or (
            et == "merger_agreement_signed" and ev.get("whole_company_signing") is not False
        ):
            signing = et == "merger_agreement_signed"
            # An unentered single bidder can only leave through an open cohort it could belong to:
            # one naming it in includes_ids, else one of a compatible type that does not exclude it.
            pool_cohort: _CohortState | None = None
            if prior is None and not is_cohort:
                pool_cohort = next(
                    (
                        c
                        for c in open_cohorts[proc_id].values()
                        if not c.remainder_closed and not c.pending_activation and pid in c.includes_ids
                    ),
                    None,
                )
                if pool_cohort is None:
                    pool_cohort = next(
                        iter(_find_eligible_cohorts(open_cohorts[proc_id], pid=pid, bidder_type=btype_raw or "unknown")),
                        None,
                    )
            if signing and prior is None:
                code_s = (
                    "block.signing_no_entry"
                    if proc_id in proc_has_prior_nda_or_bid
                    else "participation.signing_no_entry"
                )
                audit.add(
                    "high",
                    code_s,
                    f"Signing acquirer {_who(pid)} has no recorded entry in process {pnum}.",
                    process_id=proc_id,
                    process=pnum,
                    round_id=rid,
                    round_val=rval,
                    event_id=eid,
                    row=row_num,
                    party_id=pid,
                    who=_who(pid),
                )

            if prior in ("exited", "won"):
                audit.add(
                    "high",
                    "block.duplicate_exit",
                    f"Second exit/signing for {_who(pid)} (already {prior}) with no re_entered in process {pnum}; not subtracted again.",
                    process_id=proc_id,
                    process=pnum,
                    round_id=rid,
                    round_val=rval,
                    event_id=eid,
                    row=row_num,
                    party_id=pid,
                    who=_who(pid),
                )
            elif prior is None and pool_cohort is None:
                if not signing:
                    audit.add(
                        "high",
                        "block.exit_no_entry",
                        f"Exit of {_who(pid)} with no recorded entry and no open cohort it could belong to "
                        f"in process {pnum}; not subtracted.",
                        process_id=proc_id,
                        process=pnum,
                        round_id=rid,
                        round_val=rval,
                        event_id=eid,
                        row=row_num,
                        party_id=pid,
                        who=_who(pid),
                    )
                change = "win (no recorded entry)" if signing else "exit (no recorded entry)"
                status[(proc_id, pid)] = "won" if signing else "exited"
            elif is_cohort and pid in open_cohorts[proc_id]:
                c_state = open_cohorts[proc_id][pid]
                if c_kind == "cohort_remainder":
                    rem_lo, rem_hi, rem_pt = c_state.remaining_bounds()
                    lo, hi, pt = rem_lo, rem_hi, rem_pt
                    change = "exit (cohort remainder)"
                    cohort_closed = True
                    c_state.remainder_closed = True
                    status[(proc_id, pid)] = "exited"
                    open_units[proc_id].discard(pid)
                    entered.pop((proc_id, pid), None)
                    pending_activations = _activate_derived_pass2(proc_id, pid)
                elif len(c_state.emerged) == 0 and (lo, hi, pt) == c_state.added and (lo != hi or pt is None):
                    change = "exit (takes back its entry)"
                    cohort_closed = True
                    c_state.remainder_closed = True
                    status[(proc_id, pid)] = "exited"
                    open_units[proc_id].discard(pid)
                    entered.pop((proc_id, pid), None)
                    pending_activations = _activate_derived_pass2(proc_id, pid)
                else:
                    # Exact full exit or partial cohort exit
                    change = "exit"
                    delta = (None if hi is None else -hi, -(lo or 0), None if pt is None else -pt)
                    if live_before[1] is not None and (lo or 0) > live_before[1]:
                        audit.add(
                            "high",
                            "block.participation_underflow",
                            f"{change} for {_who(pid)} underflows live count below zero in process {pnum} "
                            f"(before: {live_before}); clamped to 0.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    c_state.partial_exits_lo += lo or 0
                    if hi is None:
                        c_state.partial_hi_open = True
                    else:
                        c_state.partial_exits_hi += hi
                    if pt is None:
                        c_state.partial_point_open = True
                    else:
                        c_state.partial_exits_point += pt
                    over_exited = (
                        c_state.added[1] is not None
                        and len(c_state.emerged) + c_state.partial_exits_lo > c_state.added[1]
                    )
                    if over_exited:
                        audit.add(
                            "high",
                            "block.cohort_overcount",
                            f"Cohort {_who(pid)} exits/emergences ({len(c_state.emerged) + c_state.partial_exits_lo}) "
                            f"exceed entered upper bound {c_state.added[1]} in process {pnum}.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    if not c_state.has_remaining():
                        c_state.remainder_closed = True
                        status[(proc_id, pid)] = "exited"
                        open_units[proc_id].discard(pid)
                        entered.pop((proc_id, pid), None)
                        pending_activations = _activate_derived_pass2(proc_id, pid)
                        if not over_exited:
                            cohort_closed = True
            else:
                if pool_cohort is not None and not signing and pid not in pool_cohort.includes_ids:
                    audit.add(
                        "medium",
                        "participation.exit_from_cohort_pool",
                        f"Exit of {_who(pid)} with no individual entry (treated as exiting from open cohort pool).",
                        process_id=proc_id,
                        process=pnum,
                        round_id=rid,
                        round_val=rval,
                        event_id=eid,
                        row=row_num,
                        party_id=pid,
                        who=_who(pid),
                    )
                change = "win" if signing else "exit"
                delta = (None if hi is None else -hi, -(lo or 0), None if pt is None else -pt)
                status[(proc_id, pid)] = "won" if signing else "exited"
                open_units[proc_id].discard(pid)
                live_single[proc_id].discard(pid)
                entered.pop((proc_id, pid), None)
                if pool_cohort is not None:
                    over_exited_s = pool_cohort.remaining_bounds()[1] == 0
                    if over_exited_s:
                        audit.add(
                            "high",
                            "block.cohort_overcount",
                            f"Exit of {_who(pid)} from cohort {_who(pool_cohort.cohort_id)} "
                            f"exceeds remaining cohort capacity in process {pnum}.",
                            process_id=proc_id,
                            process=pnum,
                            round_id=rid,
                            round_val=rval,
                            event_id=eid,
                            row=row_num,
                            party_id=pid,
                            who=_who(pid),
                        )
                    pool_cohort.emerged.add(pid)
                    pool_cohort.exited_while_open.add(pid)
                    member_of_cohort[(proc_id, pid)] = pool_cohort.cohort_id
                    if not pool_cohort.has_remaining():
                        pool_cohort.remainder_closed = True
                        status[(proc_id, pool_cohort.cohort_id)] = "exited"
                        open_units[proc_id].discard(pool_cohort.cohort_id)
                        entered.pop((proc_id, pool_cohort.cohort_id), None)
                        pending_activations = _activate_derived_pass2(proc_id, pool_cohort.cohort_id)
                        if not over_exited_s:
                            cohort_closed = True
                else:
                    cid = member_of_cohort.get((proc_id, pid))
                    if cid and cid in open_cohorts[proc_id] and not open_cohorts[proc_id][cid].remainder_closed:
                        open_cohorts[proc_id][cid].exited_while_open.add(pid)

            if et in spec.EXIT_EVENT_TYPES:
                # Strict Decision C actor separation
                actor = spec.EXIT_ACTOR_BY_EVENT_TYPE[et]
                is_inf = ev.get("inferred") is True
                exit_src = str(ev.get("_exit_source") or ("ai_inferred" if is_inf else "ai_reported"))
                if actor == "bidder":
                    c1_label = "dropout"
                    c2_label = "censored" if is_inf else "dropout"
                else:
                    c1_label = "target_exclusion"
                    c2_label = "target_exclusion"
                exit_reason_code = str(ev.get("exit_reason") or "not_stated")
                extra_exit = {
                    "exit_inferred": "inferred exit" if is_inf else "",
                    "exit_actor": actor,
                    "exit_source": exit_src,
                    "inferred_basis": str(ev.get("inferred_basis") or ""),
                    "exit_reason_code": exit_reason_code,
                    "exit_reason": spec.EXIT_REASON_TO_EXCEL.get(exit_reason_code, "Not stated"),
                    "exit__inferred_as_dropout": c1_label,
                    "exit__inferred_as_censoring": c2_label,
                }
                event_exit_meta[eid] = extra_exit

        # ---- Bidding group changed (typed group_change object, zero regex) ----
        elif et == "bidding_group_changed":
            gc = ev.get("group_change") or {}
            from_ids = list(gc.get("from_party_ids") or ())
            to_ids = list(gc.get("to_party_ids") or ())
            live_from = [fid for fid in from_ids if status.get((proc_id, fid)) == "live"]
            before_n = len(live_from)
            after_n = len(to_ids)
            d = after_n - before_n
            change = "group change"
            delta = (d, d, d)
            lo, hi, pt, c_kind = after_n, after_n, after_n, "exact"

            inherited = set(from_ids)
            for fid in from_ids:
                inherited |= group_ancestors.get((proc_id, fid), set())
            for fid in from_ids:
                if fid not in to_ids:
                    status[(proc_id, fid)] = "exited"
                    open_units[proc_id].discard(fid)
                    live_single[proc_id].discard(fid)
                    entered.pop((proc_id, fid), None)
            for tid in to_ids:
                group_ancestors[(proc_id, tid)] |= inherited
                status[(proc_id, tid)] = "live"
                open_units[proc_id].add(tid)
                t_party = party_by_id.get(tid)
                if t_party and t_party.get("role") == "bidder":
                    live_single[proc_id].add(tid)
                entered[(proc_id, tid)] = (1, 1, 1)

        # Recount after the event; carry its change into a same-day round-opening snapshot.
        applied_delta: tuple[int | None, int | None, int | None] | None = None
        if cohort_closed or delta is not None or pending_activations:
            state_after = _recount(proc_id)
            opening_info = opened_on.get(proc_id)
            if (
                opening_info is not None
                and sort_d is not None
                and sort_d == opening_info[2]
                and _at_opening(et, rval, opening_info[1])
            ):
                _shift_live_state(openings[opening_info[0]], state_before, state_after)
                if et == "re_entered":
                    opening_reentries.add((proc_id, opening_info[0][1], row_num))
            if cohort_closed or pending_activations:
                live_after = _live_of(state_after)
                applied_delta = (
                    live_after[0] - live_before[0],
                    None if (live_before[1] is None or live_after[1] is None) else live_after[1] - live_before[1],
                    None if (live_before[2] is None or live_after[2] is None) else live_after[2] - live_before[2],
                )
            else:
                applied_delta = delta

        # Record exact count & bounds for events/bids/project.py
        if et in (
            spec.WHOLE_BID_EVENT_TYPES
            | spec.EXIT_EVENT_TYPES
            | frozenset({"nda_signed", "stage_admission", "re_entered", "bidding_group_changed"})
        ) or (et == "merger_agreement_signed" and ev.get("whole_company_signing") is not False):
            if et == "bidding_group_changed":
                ex_c = lo
            elif et == "merger_agreement_signed":
                ex_c = 1
            else:
                ex_c = _exact_count_cell(count_obj, lo=lo, hi=hi)
            event_count_meta[eid] = (ex_c, lo, hi, pt, c_kind)
        elif is_cohort and count_obj is not None:
            ex_c = _exact_count_cell(count_obj, lo=lo, hi=hi)
            event_count_meta[eid] = (ex_c, lo, hi, pt, c_kind)

        live_now = _live(proc_id)
        live_at[eid] = live_now
        status_at[eid] = status.get((proc_id, pid))

        if change:
            changed_eids.add(eid)
            participation.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rval,
                "event_id": eid,
                "row": row_num,
                "when": when_disp,
                "sort_date": _iso_str(sort_d),
                "date_from": _iso_str(from_d),
                "date_to": _iso_str(to_d),
                "party_id": pid,
                "who": _who(pid),
                "unit": spec.unit_key(_who(pid)),
                "type": btype_excel,
                "event_type": et,
                "event": spec.EVENT_TYPE_TO_EXCEL[et],
                "change": change,
                "inferred": inferred_str,
                "exit_inferred": extra_exit.get("exit_inferred", ""),
                "exit_actor": extra_exit.get("exit_actor", ""),
                "exit_source": extra_exit.get("exit_source", ""),
                "inferred_basis": extra_exit.get("inferred_basis", ""),
                "exit_reason": extra_exit.get("exit_reason", ""),
                "exit__inferred_as_dropout": extra_exit.get("exit__inferred_as_dropout", ""),
                "exit__inferred_as_censoring": extra_exit.get("exit__inferred_as_censoring", ""),
                "count_kind": c_kind,
                "count_lo": lo,
                "count_hi": hi,
                "count_point": pt,
                "delta_lo": applied_delta[0] if applied_delta else None,
                "delta_hi": applied_delta[1] if applied_delta else None,
                "delta_point": applied_delta[2] if applied_delta else None,
                "live_lo": live_now[0],
                "live_hi": live_now[1],
                "live_point": live_now[2],
                "flag": _flag_str(eid),
                "note": str(ev.get("note") or ""),
            })

        _check_signing_checkpoints(pos)

    # Post-pass check: flag any unclosed process ending with open units (e.g., filing cutoff without signing).
    for proc in raw_processes:
        proc_id = proc["id"]
        pnum = process_num_by_id[proc_id]
        end_lo, end_hi, end_pt = _live(proc_id)
        if proc_id not in closed_procs and (end_lo != 0 or end_hi != 0 or end_pt != 0 or bool(open_units[proc_id])):
            open_names = ", ".join(sorted(_who(u) for u in open_units[proc_id])) or "unnamed cohort members"
            audit.add(
                "medium",
                "participation.open_at_end",
                f"Process {pnum} ends with live bounds [{end_lo}, {end_hi if end_hi is not None else 'open'}] "
                f"(point {end_pt if end_pt is not None else 'open'}); open units: {open_names}.",
                process_id=proc_id,
                process=pnum,
            )

    # -----------------------------------------------------------------------
    # Pass 3: Observable-Primitive Formality (T0), Conditions, 6 Readings,
    #         Per-Reading formal_upgrade__R & Price Observations (Decisions B.1, D, E, F)
    # -----------------------------------------------------------------------
    resolved_terms = spec.resolve_bid_terms(unified_events)

    # Track per-(proc_id, party_id) continuous-participation state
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

    # Track explicit round invitations & dynamic stage admissions per round_id
    round_has_explicit_invite: dict[str, bool] = {}
    round_invited_or_admitted: dict[str, set[str]] = defaultdict(set)

    # Pre-scan round_opened invited_party_ids so we know which rounds have explicit invite lists
    for ev in unified_events:
        if ev["event_type"] == "round_opened" and ev.get("round_id"):
            rid = ev["round_id"]
            inv = list(ev.get("invited_party_ids") or ())
            round_has_explicit_invite[rid] = bool(inv)
            if inv:
                round_invited_or_admitted[rid].update(inv)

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
    ancestors_p3: dict[tuple[str, str], set[str]] = defaultdict(set)

    for ev in unified_events:
        eid = ev["id"]
        row_num = eid_to_row[eid]
        proc_id = ev["process_id"]
        pnum = process_num_by_id[proc_id]
        rid = ev.get("round_id") or ""
        rval = _round_val(ev)
        pid = ev["party_id"]
        et = ev["event_type"]
        party = party_by_id.get(pid)
        role = party.get("role") if party else None
        is_cohort = role == "cohort"
        btype_excel = spec.BIDDER_TYPE_TO_EXCEL.get(str(party.get("bidder_type", "")), "") if party else ""
        sort_d, from_d, to_d = spec.resolve_event_dates(ev)
        when_disp = _event_when_display(ev, sort_d)

        # ---- State transitions on non-bid events ----
        if et in spec.PROCESS_MARKER_EVENT_TYPES:
            target_proc = proc_id if et == "process_terminated" else process_id_by_num.get(pnum - 1)
            if target_proc is not None:
                _clear_process_bid_state(target_proc)
            continue

        if et in spec.EXIT_EVENT_TYPES or et == "re_entered":
            _clear_party_bid_state(proc_id, pid, reset_row=row_num)
            continue

        if et == "bidding_group_changed":
            gc = ev.get("group_change") or {}
            action = str(gc.get("action") or "")
            from_ids = list(gc.get("from_party_ids") or ())
            to_ids = list(gc.get("to_party_ids") or ())
            inherited_anc = set(from_ids)
            for fid in from_ids:
                inherited_anc |= ancestors_p3.get((proc_id, fid), set())
            for tid in to_ids:
                ancestors_p3[(proc_id, tid)] |= inherited_anc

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

        if et == "exclusivity_changed" and ev.get("exclusivity_action") == "granted" and pid != spec.TARGET_PARTY_ID:
            in_def_neg_state[(proc_id, pid)] = True
            continue

        if et == "other_material_event" and ev.get("material_kind") == "preferred_bidder" and pid != spec.TARGET_PARTY_ID:
            in_def_neg_state[(proc_id, pid)] = True
            continue

        if et == "round_opened" and rid in round_by_id:
            rnd_obj = round_by_id[rid]
            if rnd_obj.get("opening_trigger") == "definitive_negotiation":
                for inv_pid in ev.get("invited_party_ids") or ():
                    in_def_neg_state[(proc_id, inv_pid)] = True
            continue

        if et == "stage_admission":
            if rid:
                if pid != spec.TARGET_PARTY_ID:
                    round_invited_or_admitted[rid].add(pid)
                for inv_pid in ev.get("invited_party_ids") or ():
                    round_invited_or_admitted[rid].add(inv_pid)
            if rid in round_by_id and round_by_id[rid].get("opening_trigger") == "definitive_negotiation":
                if pid != spec.TARGET_PARTY_ID:
                    in_def_neg_state[(proc_id, pid)] = True
                for inv_pid in ev.get("invited_party_ids") or ():
                    in_def_neg_state[(proc_id, inv_pid)] = True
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
                "sort_date": _iso_str(sort_d),
                "date_from": _iso_str(from_d),
                "date_to": _iso_str(to_d),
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
                "flag": _flag_str(eid),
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
            basis_def = bool(ev.get("in_definitive_negotiation") is True)
            if is_cohort and ev.get("mixed_cohort_formality") is True:
                t0 = ""
                formality_excel = "Unclear"
            else:
                t0 = "Formal" if (basis_doc or basis_def) else "Informal"
                formality_excel = t0
            cond_level, h1, h2, h3 = derive_conditions(cond, t0=t0, is_cohort=is_cohort)
            heavy_triggers = "; ".join(
                tag for tag, flag in (("H1", h1), ("H2", h2), ("H3", h3)) if flag
            )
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
                "sort_date": _iso_str(sort_d),
                "date_from": _iso_str(from_d),
                "date_to": _iso_str(to_d),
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
                "flag": _flag_str(eid),
                "note": str(ev.get("note") or ""),
                "quote": str(ev.get("quote") or ""),
                "page": str(ev.get("page") or ""),
            })
            continue

        # ---- Whole-company bid (`bid` or `bid_reaffirmed`) ----
        terms = resolved_terms.get(eid, {})
        price_low, price_high, price_point, price_kind = unpack_upfront(terms.get("upfront"))
        usable = price_kind in USABLE_PRICE_KINDS
        unpriced_basis = str(terms.get("unpriced_basis") or "")
        stock_pct, stock_kind, stock_lo, stock_hi, ac = unpack_stock(terms.get("stock"))
        # Policy 1B robustness switch: carry most recent explicit all_cash (1/0) across silent revisions in an unbroken spell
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

        # Route 1: basis_documents (clear active_markup BEFORE checking persistence if markup_withdrawn)
        if ev.get("markup_withdrawn") is True:
            active_markup[(proc_id, pid)] = False
        has_markup = (ev.get("has_agreement_markup") is True) and (ev.get("markup_withdrawn") is not True)
        basis_documents = has_markup or active_markup.get((proc_id, pid), False)
        if has_markup:
            active_markup[(proc_id, pid)] = True

        # Route 2: basis_final_round
        rnd_obj = round_by_id.get(rid) if rid else None
        rnd_finality_code = str(rnd_obj.get("finality", "")) if rnd_obj else ""
        rnd_finality_excel = spec.FINALITY_TO_EXCEL.get(rnd_finality_code, "")
        unit_cid = member_of_cohort.get((proc_id, pid))
        unit_anc = ancestors_p3.get((proc_id, pid), set())
        invited_ok = True
        if rid and round_has_explicit_invite.get(rid, False):
            inv_set = round_invited_or_admitted[rid]
            invited_ok = (
                pid in inv_set
                or (unit_cid is not None and unit_cid in inv_set)
                or bool(unit_anc & inv_set)
            )
        basis_final_round = (
            bool(rid)
            and rnd_finality_code == "announced_final"
            and ev.get("uninvited") is not True
            and invited_ok
        )

        # Route 3: basis_definitive_neg
        basis_definitive_neg = (
            ev.get("in_definitive_negotiation") is True
            or et == "bid_reaffirmed"
            or in_def_neg_state.get((proc_id, pid), False)
        )

        # Formality T0
        if is_cohort and ev.get("mixed_cohort_formality") is True:
            t0 = ""
            formality_excel = "Unclear"
        else:
            t0 = "Formal" if (basis_documents or basis_final_round or basis_definitive_neg) else "Informal"
            formality_excel = t0

        # Conditions & H1-H3 (strictly per-communication baseline) + deterministic financing persistence switch
        cond = ev.get("conditions") or {}
        cond_level, h1, h2, h3 = derive_conditions(cond, t0=t0, is_cohort=is_cohort)
        heavy_triggers = "; ".join(
            tag for tag, flag in (("H1", h1), ("H2", h2), ("H3", h3)) if flag
        )
        dd_ex = spec.DUE_DILIGENCE_TO_EXCEL.get(cond.get("due_diligence", "not_stated"), "Not stated")
        raw_fin = str(cond.get("financing", "not_stated"))
        fin_ex = spec.FINANCING_TO_EXCEL.get(raw_fin, "Not stated")
        reg_ex = spec.REGULATORY_TO_EXCEL.get(cond.get("regulatory", "not_stated"), "Not stated")
        anti_ex = "Y" if cond.get("antitrust") is True else ""
        excl_ex = spec.EXCLUSIVITY_TO_EXCEL.get(cond.get("exclusivity", "not_stated"), "Not stated")

        # Robustness switch: carry Contingent financing forward across silent revisions within an unbroken spell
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

        # All 6 Formality Readings
        t1 = reading(t0, cond_level != "Heavy")
        t1u = reading(t0, cond_level in {"None", "Light"})
        t2 = reading(t0, price_kind in T2_FORMAL_PRICE_KINDS)
        t1_t2 = reading(t0, cond_level != "Heavy" and price_kind in T2_FORMAL_PRICE_KINDS)
        t3 = reading(t0, isinstance(rval, int) and rval >= 1 and rnd_finality_code in FINAL_ROUND_FINALITIES)
        reading_map = {"T0": t0, "T1": t1, "T1u": t1u, "T2": t2, "T1_T2": t1_t2, "T3": t3}
        current_formal = {r_name for r_name in FORMALITY_READINGS if reading_map[r_name] == "Formal"}

        # Price key (includes cvr_earnout & cvr_val so unquantified CVR at same upfront is a new price obs)
        price_key = (price_low, price_high, cvr_earnout, cvr_val)
        has_price = (price_low, price_high) != (None, None)

        # same_offer_as validation & returns_to_older detection
        same_offer_as: str | None = ev.get("same_offer_as")
        same_offer_of: int | None = eid_to_row.get(same_offer_as) if same_offer_as else None
        returns_to_older = False
        after_reentry = False
        same_offer_valid = False
        source_ev: dict[str, Any] | None = None
        source_pid = ""
        source_pk: tuple[Any, ...] | None = None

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

        # Per-reading formal_upgrade__R (Decision F fix — independent per reading R!)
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

        # Update tracking histories after computing upgrade flags
        if has_price:
            previous_price_key[(proc_id, pid)] = price_key
            seen_price_keys[(proc_id, pid)].add(price_key)
            last_priced[(proc_id, pid)] = (row_num, price_key)
        bid_by_eid[eid] = ev
        bid_price_key_by_eid[eid] = price_key
        bid_readings_by_eid[eid] = set(current_formal)

        # Per-reading price_obs_terms__R and price_obs_new__R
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
        }

        bid_row: dict[str, Any] = {
            "deal": deal_slug,
            "process_id": proc_id,
            "process": pnum,
            "round_id": rid,
            "round": rval,
            "event_id": eid,
            "row": row_num,
            "when": when_disp,
            "sort_date": _iso_str(sort_d),
            "date_from": _iso_str(from_d),
            "date_to": _iso_str(to_d),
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
            "flag": _flag_str(eid),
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
        }
        bids.append(bid_row)

    # -----------------------------------------------------------------------
    # Pass 4a: Unified Events Stream (SSOT for SQLite `events` and Layer 2 `project.py`)
    # -----------------------------------------------------------------------
    derived_events: list[dict[str, Any]] = []
    info_access: list[dict[str, Any]] = []

    for ev in unified_events:
        eid = ev["id"]
        row_num = eid_to_row[eid]
        proc_id = ev["process_id"]
        pnum = process_num_by_id[proc_id]
        rid = ev.get("round_id") or ""
        rval = _round_val(ev)
        pid = ev["party_id"]
        et = ev["event_type"]
        party = party_by_id.get(pid)
        role = party.get("role") if party else "target"
        btype_excel = (
            spec.BIDDER_TYPE_TO_EXCEL.get(str(party.get("bidder_type", "")), "")
            if party and role in spec.BIDDER_ROLES
            else ""
        )
        sort_d, from_d, to_d = spec.resolve_event_dates(ev)
        when_disp = _event_when_display(ev, sort_d)
        live_lo, live_hi, live_pt = live_at.get(eid, (None, None, None))

        bmeta = event_bid_meta.get(eid, {})
        ex_c, c_lo, c_hi, c_pt, c_kind = event_count_meta.get(eid, (None, None, None, None, ""))
        emeta = event_exit_meta.get(eid, {})

        if et == "differential_info":
            recips = list(ev.get("recipient_party_ids") or ())
            excls = list(ev.get("excluded_party_ids") or ())
            r_names = [_who(x) for x in recips]
            e_names = [_who(x) for x in excls]
            ik = str(ev.get("info_kind") or "other")
            info_access.append({
                "deal": deal_slug,
                "process_id": proc_id,
                "process": pnum,
                "round_id": rid,
                "round": rval,
                "event_id": eid,
                "row": row_num,
                "when": when_disp,
                "sort_date": _iso_str(sort_d),
                "date_from": _iso_str(from_d),
                "date_to": _iso_str(to_d),
                "party_id": pid,
                "who": _who(pid),
                "info_kind": ik,
                "recipient_party_ids": "; ".join(recips),
                "recipient_names": "; ".join(r_names),
                "recipient_count": len(recips),
                "excluded_party_ids": "; ".join(excls),
                "excluded_names": "; ".join(e_names),
                "excluded_count": len(excls),
                "live_lo": live_lo,
                "live_hi": live_hi,
                "live_point": live_pt,
                "note": str(ev.get("note") or ""),
                "quote": str(ev.get("quote") or ""),
                "page": str(ev.get("page") or ""),
            })

        same_ref = ev.get("same_offer_as")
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
            "sort_date": _iso_str(sort_d),
            "date_from": _iso_str(from_d),
            "date_to": _iso_str(to_d),
            "sort_date_raised": int(ev.get("sort_date_raised") is True),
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
            "due_date_status": str(ev.get("due_date_status") or ""),
            "last_late_bid_date": str(ev.get("last_late_bid_date") or ""),
            "sets_due_date": str(ev.get("sets_due_date") or ""),
            "sets_due_date_text": str(ev.get("sets_due_date_text") or ""),
            "reused_nda": int(ev.get("reused_nda") is True),
            "scope_pivot_partial": int(ev.get("scope_pivot_partial") is True),
            "whole_company_signing": (
                None
                if et != "merger_agreement_signed"
                else (0 if ev.get("whole_company_signing") is False else 1)
            ),
            "live_lo": live_lo,
            "live_hi": live_hi,
            "live_point": live_pt,
            "flag": _flag_str(eid),
            "note": str(ev.get("note") or ""),
            "quote": str(ev.get("quote") or ""),
            "page": str(ev.get("page") or ""),
            "also_pages": "; ".join(ev.get("also_pages") or ()),
        })

    # -----------------------------------------------------------------------
    # Pass 4b: Deadlines (Decision B.2) & Rounds Summary
    # -----------------------------------------------------------------------
    opening_live: dict[tuple[str, str], tuple[int, int | None, int | None]] = {
        k: _live_of(s) for k, s in openings.items()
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

    # Pre-index events by round_id
    events_by_rid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in unified_events:
        if ev.get("round_id"):
            events_by_rid[ev["round_id"]].append(ev)

    def _fmt_due_item(iso_str: str | None, txt: str | None, status_str: str | None) -> str:
        d_obj = spec.parse_iso_date(iso_str) if iso_str else None
        base = _mmddyyyy(d_obj) if d_obj is not None else str(txt or "")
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
        open_sort_d = spec.resolve_event_dates(open_ev)[0] if open_ev else None
        invited_ids = list(open_ev.get("invited_party_ids") or ()) if open_ev else []

        # Collect due dates set & reached deadlines in chronological order
        due_date_parts: list[str] = []
        due_date_seen_iso: set[str] = set()
        unreached_statuses: list[tuple[str, str]] = []  # (due_date_iso_or_txt, status)
        reached_evs: list[dict[str, Any]] = []

        for ev in r_evs:
            et = ev["event_type"]
            if et == "round_opened" and ("sets_due_date" in ev or "sets_due_date_text" in ev):
                d_iso = ev.get("sets_due_date")
                d_txt = ev.get("sets_due_date_text")
                st = ev.get("due_date_status")
                part = _fmt_due_item(d_iso, d_txt, st)
                if part:
                    due_date_parts.append(part)
                if d_iso:
                    due_date_seen_iso.add(d_iso)
                if st in ("superseded", "future_at_filing"):
                    unreached_statuses.append((d_iso or d_txt or "", st))
            elif et in {"deadline_set", "deadline_revised"}:
                d_iso = ev.get("due_date")
                d_txt = ev.get("due_date_text")
                st = ev.get("due_date_status")
                part = _fmt_due_item(d_iso, d_txt, st)
                if part:
                    due_date_parts.append(part)
                if d_iso:
                    due_date_seen_iso.add(d_iso)
                if st in ("superseded", "future_at_filing"):
                    unreached_statuses.append((d_iso or d_txt or "", st))
            elif et == "deadline":
                reached_evs.append(ev)
                d_sort, _, _ = spec.resolve_event_dates(ev)
                if d_sort is not None and d_sort.isoformat() not in due_date_seen_iso:
                    due_date_parts.append(_mmddyyyy(d_sort))
                    due_date_seen_iso.add(d_sort.isoformat())

        reached_dates_mmdd: list[str] = []
        outcome_excels: list[str] = []
        outcome_classes: list[str] = []

        for d_pos, d_ev in enumerate(reached_evs, start=1):
            d_sort, _, _ = spec.resolve_event_dates(d_ev)
            out_code = str(d_ev.get("deadline_outcome") or "unclear")
            out_excel = spec.DEADLINE_OUTCOME_TO_EXCEL.get(out_code, "Unclear")
            out_cls = spec.DEADLINE_OUTCOME_TO_CLASS.get(out_code, "missing")
            if d_sort is not None:
                reached_dates_mmdd.append(_mmddyyyy(d_sort))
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
                "due_date": _iso_str(d_sort),
                "when": _event_when_display(d_ev, d_sort),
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

        # Bids received reconciliation
        bid_units: dict[str, tuple[int, int | None]] = {}
        bid_unit_names: dict[str, str] = {}
        for b in bids:
            if b["process_id"] == proc_id and b["round_id"] == rid:
                u = b["unit"]
                prev_lo, prev_hi = bid_units.get(u, (0, 0))
                b_lo = b["count_lo"] or 0
                b_hi = b["count_hi"]
                bid_units[u] = (
                    max(prev_lo, b_lo),
                    None if (b_hi is None or prev_hi is None) else max(prev_hi, b_hi),
                )
                bid_unit_names[u] = b["who"]
        bid_lo = sum(lo for lo, _ in bid_units.values())
        bid_hi = None if any(hi is None for _, hi in bid_units.values()) else sum(hi for _, hi in bid_units.values())
        sorted_bidders = [bid_unit_names[u] for u in sorted(bid_units)]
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

        # Who was in reconciliation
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
            "opened": _iso_str(open_sort_d),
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

    # Also capture any reached deadline outside a numbered round, or deal with zero deadlines at all.
    for ev in unified_events:
        if ev["event_type"] == "deadline" and not ev.get("round_id"):
            d_sort, _, _ = spec.resolve_event_dates(ev)
            out_code = str(ev.get("deadline_outcome") or "unclear")
            deadlines.append({
                "deal": deal_slug,
                "process_id": ev["process_id"],
                "process": process_num_by_id[ev["process_id"]],
                "round_id": "",
                "round": _round_val(ev),
                "position": 1,
                "event_id": ev["id"],
                "row": eid_to_row[ev["id"]],
                "due_date": _iso_str(d_sort),
                "when": _event_when_display(ev, d_sort),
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

    # -----------------------------------------------------------------------
    # Pass 4c: Parties Summary
    # -----------------------------------------------------------------------
    whole_bid_counts = Counter(b["party_id"] for b in bids)
    formal_bid_counts_t1 = Counter(b["party_id"] for b in bids if b["T1"] == "Formal")
    other_bid_counts = Counter(o["party_id"] for o in other_scope if o["event_type"] == "other_scope_bid")
    entered_procs_by_party: dict[str, set[int]] = defaultdict(set)
    for p_row in participation:
        if p_row["change"].startswith("entry") or p_row["change"] == "re-entry":
            entered_procs_by_party[p_row["party_id"]].add(int(p_row["process"]))

    acquirer_id = str(raw_deal.get("acquirer_id") or "")
    parties_out: list[dict[str, Any]] = []
    for p in raw_parties:
        pid = p["id"]
        role = p["role"]
        btype = str(p.get("bidder_type") or "")
        parties_out.append({
            "deal": deal_slug,
            "party_id": pid,
            "name": str(p["name"]),
            "unit": spec.unit_key(p["name"]),
            "role": role,
            "bidder_type": btype,
            "bidder_type_excel": spec.BIDDER_TYPE_TO_EXCEL.get(btype, ""),
            "scope_only_partial": int(p.get("scope_only_partial") is True),
            "is_acquirer": int(bool(acquirer_id) and pid == acquirer_id),
            "aliases": "; ".join(p.get("aliases") or ()),
            "ownership": str(p.get("ownership") or ""),
            "non_us": int(p.get("non_us") is True),
            "advisers": "; ".join(p.get("advisers") or ()),
            "type_bound_note": str(p.get("type_bound_note") or ""),
            "adviser_client_note": str(p.get("adviser_client_note") or ""),
            "note": str(p.get("note") or ""),
            "whole_bid_count": whole_bid_counts.get(pid, 0),
            "other_scope_bid_count": other_bid_counts.get(pid, 0),
            "formal_bid_count_t1": formal_bid_counts_t1.get(pid, 0),
            "entered_processes": "; ".join(str(x) for x in sorted(entered_procs_by_party.get(pid, ()))),
        })

    # -----------------------------------------------------------------------
    # Pass 4d: Process Initiation & Auction Screen + Deal Summary
    # -----------------------------------------------------------------------
    def _derive_proc_initiation(proc_id: str) -> dict[str, Any]:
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

        # target_opened_round_one: bilateral opening does not count as target-initiated
        approached: set[str] = set()
        target_opening: int | None = None
        for i, ev in enumerate(proc_evs):
            et = ev["event_type"]
            if (
                et == "round_opened"
                and ev.get("round_id") in round_by_id
                and int(round_by_id[ev["round_id"]]["round_num"]) == 1
            ):
                day = spec.resolve_event_dates(ev)[0]
                bilateral = day is not None and any(
                    other["party_id"] in approached
                    and spec.resolve_event_dates(other)[0] == day
                    and other["event_type"] in {"nda_signed", "bid", "bid_reaffirmed"}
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
            ev
            for i, ev in enumerate(proc_evs)
            if ev["event_type"] in init_types or i == target_opening
        ]
        if activist_ev is not None:
            first_ev = activist_ev
        else:
            first_ev = next((ev for ev in initiating if ev["party_id"] not in proc_uncertain), None)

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

    def _derive_proc_auction_screen(proc_id: str, pnum: int) -> dict[str, Any]:
        # Count distinct whole-company nda_signed units in this process, accounting for cohorts & bounds cleanly.
        nda_cohorts: dict[str, tuple[int, int | None, int | None]] = {}
        uncertain_nda_cohorts: dict[str, int | None] = {}
        nda_cohort_includes: set[str] = set()
        nda_singles: set[str] = set()
        uncertain_nda_singles: set[str] = set()
        emerged_by_cid: dict[str, set[str]] = defaultdict(set)
        for (p_i, pid), cid in member_of_cohort.items():
            if p_i == proc_id:
                emerged_by_cid[cid].add(pid)

        # First collect NDA cohorts
        for ev in unified_events:
            if ev["process_id"] != proc_id or ev["event_type"] != "nda_signed":
                continue
            pid = ev["party_id"]
            party = party_by_id.get(pid)
            if not party or party.get("scope_only_partial") is True:
                continue
            if party["role"] == "cohort":
                cnt = ev.get("count") or {}
                lo, hi, pt, _ = count_bounds(cnt)
                if (proc_id, pid) in scope_uncertain:
                    if pid in uncertain_nda_cohorts:
                        prev_hi = uncertain_nda_cohorts[pid]
                        uncertain_nda_cohorts[pid] = (
                            None if (prev_hi is None or hi is None) else max(prev_hi, hi)
                        )
                    else:
                        uncertain_nda_cohorts[pid] = hi
                    continue
                nda_cohort_includes.update(cnt.get("includes_ids") or ())
                if pid in nda_cohorts:
                    prev_lo, prev_hi, prev_pt = nda_cohorts[pid]
                    nda_cohorts[pid] = (
                        max(prev_lo, lo or 0),
                        None if (prev_hi is None or hi is None) else max(prev_hi, hi),
                        None if (prev_pt is None or pt is None) else max(prev_pt, pt),
                    )
                else:
                    nda_cohorts[pid] = (lo or 0, hi, pt)

        # Then collect distinct single NDA signers not already counted inside an NDA cohort
        for ev in unified_events:
            if ev["process_id"] != proc_id or ev["event_type"] != "nda_signed":
                continue
            pid = ev["party_id"]
            party = party_by_id.get(pid)
            if not party or party.get("scope_only_partial") is True or party["role"] != "bidder":
                continue
            fcid = ev.get("from_cohort_id")
            if (fcid and fcid in nda_cohorts) or pid in nda_cohort_includes:
                continue
            if member_of_cohort.get((proc_id, pid)) in nda_cohorts:
                continue
            if (proc_id, pid) in scope_uncertain:
                uncertain_nda_singles.add(pid)
            else:
                nda_singles.add(pid)

        total_lo = len(nda_singles)
        hi_open = False
        total_hi = len(nda_singles) + len(uncertain_nda_singles)
        pt_open = False
        total_pt = len(nda_singles)

        for cid, (c_lo, c_hi, c_pt) in nda_cohorts.items():
            eff_lo = max(c_lo, len(emerged_by_cid.get(cid, ())))
            eff_hi = c_hi if (c_hi is None or c_hi >= eff_lo) else eff_lo
            total_lo += eff_lo
            if eff_hi is None:
                hi_open = True
            else:
                total_hi += eff_hi
            if c_pt is None:
                pt_open = True
            else:
                total_pt += max(c_pt, len(emerged_by_cid.get(cid, ())))

        for u_hi in uncertain_nda_cohorts.values():
            if u_hi is None:
                hi_open = True
            else:
                total_hi += u_hi

        final_hi: int | None = None if hi_open else total_hi
        final_pt: int | None = None if pt_open else total_pt

        # v1.4 Section 2: Auction screen is Met strictly when the supported lower bound > 1;
        # assumed sensitivity point estimates (nearly N, approx N) never decide sample eligibility.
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

    acq_party = party_by_id.get(acquirer_id) if acquirer_id else None
    acquirer_name = str(acq_party["name"]) if acq_party else "None"
    acq_type_base = (
        spec.BIDDER_TYPE_TO_EXCEL.get(str(acq_party.get("bidder_type", "")), "Unknown")
        if acq_party
        else "Unknown"
    )
    acq_type_note = str(raw_deal.get("acquirer_type_note") or "")
    acquirer_type_disp = f"{acq_type_base} ({acq_type_note})" if (acq_party and acq_type_note) else (acq_type_base if acq_party else "")

    fin_advisers = [str(p["name"]) for p in raw_parties if p.get("role") == "financial_adviser"]
    leg_advisers = [str(p["name"]) for p in raw_parties if p.get("role") == "legal_adviser"]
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
    moe_rows = "; ".join(
        f"#{ev['row']}" for ev in derived_events if ev["event_type"] == "merger_of_equals"
    )

    processes_out: list[dict[str, Any]] = []
    for proc in sorted(raw_processes, key=lambda x: int(x["process_num"])):
        proc_id = proc["id"]
        pnum = int(proc["process_num"])
        init_res = _derive_proc_initiation(proc_id)
        scr_res = _derive_proc_auction_screen(proc_id, pnum)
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
            "merger_signed": str(raw_deal.get("signed_date") or ""),
            "merger_announced": str(raw_deal.get("announced_date") or ""),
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

    # -----------------------------------------------------------------------
    # Pass 4e: Questions Table (mapped to post-auto-closure #row numbers)
    # -----------------------------------------------------------------------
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

    # -----------------------------------------------------------------------
    # Pass 4f: Single Deal-Level Summary Dict
    # -----------------------------------------------------------------------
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
        "agreed_upfront_price": _valid_pos_num(raw_deal.get("agreed_upfront_price")),
        "agreed_stock_pct": (
            float(raw_deal["agreed_stock_pct"])
            if raw_deal.get("agreed_stock_pct") is not None
            else None
        ),
        "agreed_cvr_max": _valid_pos_num(raw_deal.get("agreed_cvr_max")),
        "merger_signed": str(raw_deal.get("signed_date") or ""),
        "merger_announced": str(raw_deal.get("announced_date") or ""),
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
        participation=participation,
        info_access=info_access,
        events=derived_events,
        questions=questions_out,
        audit_flags=audit.flags,
    )


def derive_file(path: Path | str, *, slug: str | None = None) -> DerivedDeal:
    """Load a ``ledger-json-v1`` JSON file from disk and run ``derive_deal``."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DeriveError(f"{p}: failed to read JSON ({type(exc).__name__}: {exc})") from exc
    return derive_deal(data, slug=slug, source_path=str(p))
