"""Single source of truth for ``ledger-json-v2`` schema, enum contracts, and text helpers.

Exports a valid Draft 2020-12 JSON Schema (``build_json_schema``,
``write_schema_file`` / ``export_schema``), deterministic date clamping
(``clamp_sort_date``, ``resolve_event_dates``, ``resolve_events_dates``),
bid-term inheritance (``resolve_bid_terms``), pure Unicode/quote text helpers,
and repository output-path guards with zero third-party dependencies.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[3]
FORBIDDEN_OUT: tuple[str, ...] = ("extraction", "raw_filing", "ref")
FORBIDDEN_FILES: tuple[str, ...] = ("SEC_Deal_Ledger_Extraction_Instruction.md",)


class UnsafeOutputPathError(ValueError):
    """Raised when an output path targets a protected repository directory or file."""


def ensure_safe_output_path(
    path: Path | str,
    *,
    option: str = "--out",
    repo_root: Path | None = None,
) -> Path:
    """Refuse writing inside repo ``extraction/``, ``raw_filing/``, ``ref/``, or root instruction."""
    raw_path = Path(path)
    resolved = raw_path.resolve()
    root = (repo_root or REPO_ROOT).resolve()

    for folder in FORBIDDEN_OUT:
        forbidden_dir = (root / folder).resolve()
        if resolved == forbidden_dir or forbidden_dir in resolved.parents:
            raise UnsafeOutputPathError(
                f"Refusing to write {option} inside protected repository directory {root / folder}/: {raw_path}"
            )

    for filename in FORBIDDEN_FILES:
        forbidden_file = (root / filename).resolve()
        if resolved == forbidden_file:
            raise UnsafeOutputPathError(
                f"Refusing to overwrite protected repository file {root / filename}: {raw_path}"
            )

    return raw_path


# Split into length-changing cleanup (nbsp/soft hyphen) and 1-to-1 punctuation folding so
# cockpit/data.py can preserve display characters and exact highlight offsets.
_SPACE_AND_INVISIBLE_TRANS = str.maketrans({
    "\u00a0": " ",
    "\u00ad": "",
})
_PUNCT_TRANS = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
})


def strip_invisible(value: str) -> str:
    """Apply NFC, map NBSP to space, and strip soft hyphens."""
    return unicodedata.normalize("NFC", value).translate(_SPACE_AND_INVISIBLE_TRANS)


def fold_punctuation(value: str) -> str:
    """Map typographic quotes and dashes 1-to-1 onto their ASCII equivalents."""
    return value.translate(_PUNCT_TRANS)


def normalize_contiguous(value: Any) -> str:
    """Normalize Unicode, smart quotes/dashes, soft hyphens, and whitespace."""
    cleaned = fold_punctuation(strip_invisible(str(value)))
    return re.sub(r"\s+", " ", cleaned).strip()


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def text(value: Any) -> str:
    return "" if is_blank(value) else normalize_contiguous(value)


def unit_key(who: Any) -> str:
    """The name a bidder unit is followed by: Who without parentheticals, case-folded."""
    name = re.sub(r"\([^()]*\)", " ", text(who))
    return re.sub(r"\s+", " ", name).strip(" .,;:").casefold()


SCHEMA_VERSION = "ledger-json-v2"
INSTRUCTION_VERSION = "v2.2"
REPOSITORY_GUIDE_SHA256 = "4298b7a73cd702da735f9559dc48842e7debde8bd03f9926a73cebe113e632e9"

# These already-issued ledgers can be checked under today's rules without
# changing their extraction history. Never use these hashes for dispatch.
ARCHIVED_SCHEMA_SHA256 = "c70b200ef96b3ac6a8a7daac715c23eae64da58833e3c46e75f58f4aa5377d9a"
ARCHIVED_GUIDE_SHA256 = "7ed8856dba97bc989f85e781f274bb06bcbeb66392c15b82c9b05eb537b2e256"
JSON_SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_ID = f"https://sec-auction.local/schemas/{SCHEMA_VERSION}.schema.json"


def header_version(text: str) -> str | None:
    """Read both archived and current instruction headers."""
    found = re.search(r"\bVersion\s+(\d+)\b", text[:600], re.I)
    if found:
        return f"Version {found.group(1)}"
    found = re.search(r"\bv(\d+\.\d+(?:\.\d+)?)\b", text[:600])
    return f"v{found.group(1)}" if found else None


def instruction_compatible(text: str, version: str = INSTRUCTION_VERSION) -> bool:
    """Check the explicit contract in the blind guide, independent of its revision hash."""
    declaration = f"**Instruction {version}** (`{SCHEMA_VERSION}`"
    return header_version(text) == version and declaration in text[:600]


TARGET_PARTY_ID = "target"
DEFAULT_TARGET_SHORT_NAME = "Target"
DEFAULT_CURRENCY = "USD"
DEFAULT_PRICE_UNIT = "per_share"

QUOTE_MIN_WORDS = 1
QUOTE_MAX_WORDS = 30
NOTE_WARN_WORDS = 25
NOTE_ERROR_WORDS = 50
SUBSTANTIVE_QUESTION_CAP = 5

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------
SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]*$"
ISO_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
CURRENCY_PATTERN = r"^[A-Z]{3}$"

PROCESS_ID_PATTERN = r"^p[1-9]\d*$"
ROUND_ID_PATTERN = r"^r[1-9]\d*$"
COHORT_ID_PATTERN = r"^c[1-9]\d*$"
PARTY_ID_PATTERN = r"^(?:b|c|act)[1-9]\d*$"
EVENT_PARTY_ID_PATTERN = r"^(?:target|(?:b|c|act)[1-9]\d*)$"
EVENT_ID_PATTERN = r"^e[1-9]\d*$"
QUESTION_ID_PATTERN = r"^q[1-9]\d*$"

SLUG_RE = re.compile(SLUG_PATTERN)
ISO_DATE_RE = re.compile(ISO_DATE_PATTERN)
CURRENCY_RE = re.compile(CURRENCY_PATTERN)
PROCESS_ID_RE = re.compile(PROCESS_ID_PATTERN)
ROUND_ID_RE = re.compile(ROUND_ID_PATTERN)
COHORT_ID_RE = re.compile(COHORT_ID_PATTERN)
PARTY_ID_RE = re.compile(PARTY_ID_PATTERN)
EVENT_PARTY_ID_RE = re.compile(EVENT_PARTY_ID_PATTERN)
EVENT_ID_RE = re.compile(EVENT_ID_PATTERN)
QUESTION_ID_RE = re.compile(QUESTION_ID_PATTERN)

EXACT_WHEN_DAY_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})$")


# ---------------------------------------------------------------------------
# Controlled vocabularies & canonical Excel SSOT mappings
# ---------------------------------------------------------------------------
PRICE_UNITS = (
    "per_share",
    "per_unit",
    "aggregate_equity",
    "aggregate_ev",
    "exchange_ratio",
    "other",
)

ADVISER_ROLES = ("financial", "legal")

RESTART_BASES = (
    "reported_termination",
    "lapse_inferred",
)

ROUND_OPENING_TRIGGERS = (
    "competitive_outreach",
    "single_bidder_launch",
    "stage_admission",
    "selective_request",
    "first_final_request",
    "definitive_negotiation",
    "pause_reopen",
    "ended_exclusivity_reopen",
    "inferred_opening",
    "go_shop",
)

PROCESS_QUESTION_TRIGGERS = frozenset({
    "pause_reopen",
    "ended_exclusivity_reopen",
    "inferred_opening",
})

FINALITY_TO_EXCEL: dict[str, str] = {
    "announced_final": "Announced as final",
    "inferred_final": "Inferred final",
    "not_final": "Not final",
}
FINALITIES = tuple(FINALITY_TO_EXCEL)

PARTY_ROLES = (
    "bidder",
    "cohort",
    "activist",
)
BIDDER_ROLES = frozenset({"bidder", "cohort"})
PARTY_ROLE_PREFIXES: dict[str, str] = {
    "bidder": "b",
    "cohort": "c",
    "activist": "act",
}

BIDDER_TYPE_TO_EXCEL: dict[str, str] = {
    "strategic": "Strategic",
    "financial": "Financial",
    "mixed": "Mixed",
    "unknown": "Unknown",
}
BIDDER_TYPES = tuple(BIDDER_TYPE_TO_EXCEL)

OWNERSHIP_TYPES = ("public", "private")

EVENT_STAGES = ("pre", "post")

# All 30 Layer-1 event_type values mapped explicitly onto canonical Excel display names.
EVENT_TYPE_TO_EXCEL: dict[str, str] = {
    # Governance / process (9)
    "target_sale_decision": "Target sale decision",
    "activist": "Activist",
    "sale_process_announced": "Sale process announced",
    "bid_announced": "Bid announced",
    "merger_announced": "Merger announced",
    "merger_agreement_signed": "Merger agreement signed",
    "go_shop_changed": "Go-shop changed",
    "process_terminated": "Process terminated",
    "process_restarted": "Process restarted",
    # Outreach & entry (6)
    "target_interest": "Target interest",
    "bidder_interest": "Bidder interest",
    "contact": "Contact",
    "nda_signed": "NDA signed",
    "stage_admission": "Other material event",
    "re_entered": "Re-entered",
    # Rounds & deadlines (4)
    "round_opened": "Round opened",
    "deadline_set": "Deadline set",
    "deadline_revised": "Deadline revised",
    "deadline": "Deadline",
    # Bids (2)
    "bid": "Bid",
    "other_scope_bid": "Other-scope bid",
    # Exits & group changes (5)
    "dropped_by_target": "Dropped by target",
    "withdrew": "Withdrew",
    "did_not_submit": "Did not submit",
    "not_selected_at_signing": "Not selected at signing",
    "bidding_group_changed": "Bidding group changed",
    # Material events (4)
    "exclusivity_changed": "Exclusivity changed",
    "differential_info": "Other material event",
    "merger_of_equals": "Other material event",
    "other_material_event": "Other material event",
}
EVENT_TYPES = tuple(EVENT_TYPE_TO_EXCEL)

WHOLE_BID_EVENT_TYPES = frozenset({"bid"})
BID_EVENT_TYPES = frozenset({"bid", "other_scope_bid"})
BIDDER_EXIT_EVENT_TYPES = frozenset({"withdrew", "did_not_submit"})
TARGET_EXIT_EVENT_TYPES = frozenset({"dropped_by_target", "not_selected_at_signing"})
EXIT_EVENT_TYPES = BIDDER_EXIT_EVENT_TYPES | TARGET_EXIT_EVENT_TYPES
EXIT_ACTOR_BY_EVENT_TYPE: dict[str, str] = {
    "dropped_by_target": "target",
    "withdrew": "bidder",
    "did_not_submit": "bidder",
    "not_selected_at_signing": "target",
}
PROCESS_MARKER_EVENT_TYPES = frozenset({"process_terminated", "process_restarted"})
REOPEN_TRIGGERS = frozenset({"pause_reopen", "ended_exclusivity_reopen"})


def sale_activity(event: dict[str, Any]) -> bool:
    """Only whole-company sale activity can bridge a sale-process gap."""
    return (event.get("stage") != "post" and not event.get("partial_signing")
            and not event.get("_synthetic") and event["event_type"] not in {
                "other_scope_bid", "merger_of_equals", "process_terminated", "merger_announced",
            })


INFERRED_EVENT_TYPES = (EXIT_EVENT_TYPES - {"did_not_submit"}) | {"round_opened", "process_restarted"}
NO_BIDDER_COUNT_EVENT_TYPES = frozenset({
    "target_sale_decision",
    "activist",
    "round_opened",
    "deadline_set",
    "deadline_revised",
    "deadline",
    "sale_process_announced",
    "bid_announced",
    "merger_announced",
    "go_shop_changed",
})
ANNOUNCING_EVENT_TYPES = frozenset({
    "sale_process_announced",
    "bid_announced",
    "merger_announced",
})
COUNT_REQUIRED_FOR_COHORT_EVENT_TYPES = (
    WHOLE_BID_EVENT_TYPES
    | EXIT_EVENT_TYPES
    | frozenset({"nda_signed", "stage_admission", "re_entered", "bidding_group_changed"})
)
COUNT_OPTIONAL_FOR_COHORT_EVENT_TYPES = frozenset({
    "contact",
    "target_interest",
    "bidder_interest",
    "other_scope_bid",
    "exclusivity_changed",
    "differential_info",
    "other_material_event",
    "merger_of_equals",
})
COUNT_ALLOWED_EVENT_TYPES = (
    COUNT_REQUIRED_FOR_COHORT_EVENT_TYPES | COUNT_OPTIONAL_FOR_COHORT_EVENT_TYPES
)
OUTSIDE_COHORTS_EVENT_TYPES = frozenset({
    "bid",
    "nda_signed",
    "stage_admission",
    "re_entered",
    "contact",
    "target_interest",
    "bidder_interest",
})
COHORT_LINK_EVENT_TYPES = (
    OUTSIDE_COHORTS_EVENT_TYPES
    | EXIT_EVENT_TYPES
    | frozenset({"bidding_group_changed"})
)
AGGREGATE_COHORT_LINK_EVENT_TYPES = frozenset({
    "bid",
    "stage_admission",
})

# Cohort count kinds
COUNT_KINDS = (
    "exact",
    "range",
    "at_least",
    "more_than",
    "at_most",
    "fewer_than",
    "approx",
    "nearly",
    "several",
    "some",
    "unknown",
    "cohort_remainder",
)
COUNT_N_KINDS = frozenset({
    "exact",
    "at_least",
    "more_than",
    "at_most",
    "fewer_than",
    "approx",
    "nearly",
})
COUNT_N_MIN_TWO_KINDS = frozenset({"nearly", "fewer_than"})

# Upfront price kinds (Decisions B.1 & D)
UPFRONT_KINDS = ("point", "range", "lower_bound", "upper_bound")

UNPRICED_BASES = (
    "undisclosed",
    "imprecise_words",
    "aggregate_value",
    "exchange_ratio",
    "unsplittable_package",
    "condition_only",
)

# Stock kinds -> Excel Stock % controlled strings (exact maps to numeric 0..100)
STOCK_KINDS = ("exact", "range", "part_unquantified", "not_stated", "varies")
STOCK_KIND_TO_EXCEL: dict[str, str] = {
    "range": "Part stock",
    "part_unquantified": "Part stock",
    "not_stated": "Not stated",
    "varies": "Varies",
}

# Condition primitive enums -> canonical Excel strings
DUE_DILIGENCE_TO_EXCEL: dict[str, str] = {
    "not_begun": "Not begun",
    "complete": "Complete",
    "confirmatory": "Confirmatory",
    "incomplete": "Incomplete",
    "not_stated": "Not stated",
    "varies": "Varies",
}
DUE_DILIGENCE_VALUES = tuple(DUE_DILIGENCE_TO_EXCEL)

FINANCING_TO_EXCEL: dict[str, str] = {
    "not_needed": "Not needed",
    "committed": "Committed",
    "contingent": "Contingent",
    "not_stated": "Not stated",
    "varies": "Varies",
}
FINANCING_VALUES = tuple(FINANCING_TO_EXCEL)

REGULATORY_TO_EXCEL: dict[str, str] = {
    "no_concern": "No concern",
    "concern": "Concern",
    "not_stated": "Not stated",
    "varies": "Varies",
}
REGULATORY_VALUES = tuple(REGULATORY_TO_EXCEL)

EXCLUSIVITY_TO_EXCEL: dict[str, str] = {
    "required": "Required",
    "requested": "Requested",
    "not_stated": "Not stated",
    "varies": "Varies",
}
EXCLUSIVITY_VALUES = tuple(EXCLUSIVITY_TO_EXCEL)

CONDITION_ENUM_FIELDS: dict[str, tuple[str, ...]] = {
    "due_diligence": DUE_DILIGENCE_VALUES,
    "financing": FINANCING_VALUES,
    "regulatory": REGULATORY_VALUES,
    "exclusivity": EXCLUSIVITY_VALUES,
}
CONDITION_BOOL_FIELDS = (
    "antitrust",
    "diligence_2wk_plus",
    "reprice_or_walkaway",
    "docs_only_remaining",
    "cohort_conditions_vary",
)

# Deadlines
DEADLINE_OUTCOME_TO_EXCEL: dict[str, str] = {
    "enforced": "Enforced",
    "extended": "Extended",
    "extended_late_bid": "Extended (late bid accepted)",
    "passed_without_action": "Passed without action",
    "unclear": "Unclear",
}
DEADLINE_OUTCOMES = tuple(DEADLINE_OUTCOME_TO_EXCEL)
DEADLINE_OUTCOME_TO_CLASS: dict[str, str] = {
    "enforced": "hard",
    "extended": "extended",
    "extended_late_bid": "extended",
    "passed_without_action": "extended",
    "unclear": "missing",
}
NO_DEADLINE_EXCEL = "No deadline stated"

# Exits
EXIT_REASON_TO_EXCEL: dict[str, str] = {
    "value_below_market": "Value below market price",
    "value_at_or_below_market": "Value at or below market price",
    "value_below_earlier_offer": "Value below earlier offer",
    "value_at_earlier_offer": "Value at earlier offer",
    "would_not_improve": "Would not improve earlier offer",
    "lower_than_rivals": "Lower offer than rivals",
    "terms_or_process": "Terms or process",
    "other_stated": "Other stated reason",
    "not_stated": "Not stated",
}
EXIT_REASONS = tuple(EXIT_REASON_TO_EXCEL)

INFERRED_BASIS_TO_EVENT_TYPE: dict[str, str] = {
    "not_invited": "dropped_by_target",
    "rival_exclusivity": "dropped_by_target",
    "missed_deadline": "did_not_submit",
    "cohort_non_submitter": "did_not_submit",
    "open_at_signing": "not_selected_at_signing",
}
INFERRED_BASES = tuple(k for k, et in INFERRED_BASIS_TO_EVENT_TYPE.items() if et in INFERRED_EVENT_TYPES)

# Other event payload enums
GROUP_CHANGE_ACTIONS = (
    "merge",
    "split",
    "member_joined_nonbidder",
    "member_left",
    "rename",
)

ACTIVIST_STANCE_TO_EXCEL_PREFIX: dict[str, str] = {
    "demands_sale": "Demands sale",
    "sale_one_option": "Sale one option",
}
ACTIVIST_STANCES = tuple(ACTIVIST_STANCE_TO_EXCEL_PREFIX)

EXCLUSIVITY_ACTIONS = (
    "requested",
    "granted",
    "extended",
    "ended",
    "refused",
)

INFO_KINDS = (
    "data_room",
    "management_presentation",
    "projections_selective",
    "projections_revised",
    "projections_withheld",
    "late_catchup",
    "other",
)

MATERIAL_KINDS = (
    "admission_refused",
    "price_feedback",
    "target_requirement",
    "bidder_response",
    "preferred_bidder",
    "process_request",
    "valuation_remark",
    "other",
)

QUESTION_KINDS = ("substantive", "process")

FORMALITY_READINGS = ("T0", "T1", "T1u", "T2", "T1_T2", "T3", "T1_fin_persist")


# ---------------------------------------------------------------------------
# Table field contracts (additionalProperties: false SSOT)
# ---------------------------------------------------------------------------
TOP_LEVEL_REQUIRED = frozenset({
    "schema_version",
    "deal",
    "processes",
    "parties",
    "events",
    "questions",
})
TOP_LEVEL_OPTIONAL: frozenset[str] = frozenset()
TOP_LEVEL_FIELDS = TOP_LEVEL_REQUIRED | TOP_LEVEL_OPTIONAL

DEAL_REQUIRED_FIELDS = frozenset({
    "target_name",
    "agreed_consideration",
    "filing_type",
    "filing_date",
    "background_pages",
    "account",
})
DEAL_OPTIONAL_FIELDS = frozenset({
    "slug",
    "target_short_name",
    "acquirer_type_note",
    "agreed_upfront_price",
    "agreed_stock_pct",
    "agreed_cvr_max",
    "advisers",
    "earlier_approaches",
    "non_whole_scope_note",
    "currency",
    "price_unit",
    "price_unit_note",
})
DEAL_FIELDS = DEAL_REQUIRED_FIELDS | DEAL_OPTIONAL_FIELDS

DEAL_ADVISER_REQUIRED_FIELDS = frozenset({"name", "role"})
DEAL_ADVISER_OPTIONAL_FIELDS = frozenset({"engaged_date", "note"})
DEAL_ADVISER_FIELDS = DEAL_ADVISER_REQUIRED_FIELDS | DEAL_ADVISER_OPTIONAL_FIELDS

PROCESS_REQUIRED_FIELDS = frozenset({"id", "process_num"})
PROCESS_OPTIONAL_FIELDS = frozenset({
    "restart_basis",
    "last_acquirer_contact_date",
    "initiation_note",
})
PROCESS_FIELDS = PROCESS_REQUIRED_FIELDS | PROCESS_OPTIONAL_FIELDS

PARTY_REQUIRED_FIELDS = frozenset({"id", "name", "role"})
PARTY_OPTIONAL_FIELDS = frozenset({
    "bidder_type",
    "scope_only_partial",
    "aliases",
    "ownership",
    "non_us",
    "advisers",
    "type_bound_note",
    "note",
})
PARTY_FIELDS = PARTY_REQUIRED_FIELDS | PARTY_OPTIONAL_FIELDS

EVENT_CORE_REQUIRED_FIELDS = frozenset({
    "id",
    "process_id",
    "party_id",
    "event_type",
    "quote",
    "page",
})
EVENT_CORE_FIELDS = EVENT_CORE_REQUIRED_FIELDS | frozenset({
    "round_id",
    "stage",
    "date",
    "when",
    "date_from",
    "date_to",
    "inferred",
    "also_pages",
    "note",
})

BID_COMMITMENT_CUE_FIELDS = frozenset({
    "has_agreement_markup",
    "uninvited",
    "markup_withdrawn",
    "mixed_cohort_formality",
})

# Payload fields allowed per event_type (beyond EVENT_CORE_FIELDS).
EVENT_PAYLOAD_FIELDS_BY_TYPE: dict[str, frozenset[str]] = {
    et: frozenset() for et in EVENT_TYPES
}
for _et in COUNT_ALLOWED_EVENT_TYPES:
    EVENT_PAYLOAD_FIELDS_BY_TYPE[_et] |= frozenset({"count"})
for _et in COHORT_LINK_EVENT_TYPES:
    EVENT_PAYLOAD_FIELDS_BY_TYPE[_et] |= frozenset({"from_cohorts"})
for _et in OUTSIDE_COHORTS_EVENT_TYPES:
    EVENT_PAYLOAD_FIELDS_BY_TYPE[_et] |= frozenset({"outside_cohorts"})

EVENT_PAYLOAD_FIELDS_BY_TYPE["round_opened"] |= frozenset({
    "round_num",
    "opening_trigger",
    "finality",
    "invited_ids",
    "excluded_ids",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["nda_signed"] |= frozenset({"reused_nda"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["stage_admission"] |= frozenset({"request_id"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["deadline_set"] |= frozenset({
    "due_date",
    "due_date_text",
    "recipient_party_ids",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["deadline_revised"] |= frozenset({
    "request_id",
    "recipient_party_ids",
    "due_date",
    "due_date_text",
    "prior_due_date",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["deadline"] |= frozenset({
    "request_id",
    "deadline_outcome",
    "last_late_bid_date",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["bid"] |= frozenset({
    "request_id",
    "reaffirms_prior",
    "same_offer_as",
    "alternative_to",
    "upfront",
    "unpriced_basis",
    "stock",
    "cvr",
    "has_agreement_markup",
    "uninvited",
    "markup_withdrawn",
    "mixed_cohort_formality",
    "conditions",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["other_scope_bid"] |= frozenset({
    "alternative_to",
    "other_scope",
    "stock",
    "cvr",
    "has_agreement_markup",
    "uninvited",
    "markup_withdrawn",
    "mixed_cohort_formality",
    "conditions",
})
for _et in EXIT_EVENT_TYPES:
    EVENT_PAYLOAD_FIELDS_BY_TYPE[_et] |= frozenset({"exit_reason", "inferred_basis"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["withdrew"] |= frozenset({"scope_pivot_partial"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["bidding_group_changed"] |= frozenset({"group_change"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["activist"] |= frozenset({"activist_stance"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["exclusivity_changed"] |= frozenset({
    "exclusivity_action",
    "exclusivity_days",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["differential_info"] |= frozenset({
    "info_kind",
    "recipient_party_ids",
    "excluded_party_ids",
})
EVENT_PAYLOAD_FIELDS_BY_TYPE["other_material_event"] |= frozenset({"material_kind"})
EVENT_PAYLOAD_FIELDS_BY_TYPE["merger_agreement_signed"] |= frozenset({"partial_signing"})

EVENT_ALL_PAYLOAD_FIELDS = frozenset().union(*EVENT_PAYLOAD_FIELDS_BY_TYPE.values())
EVENT_ALL_FIELDS = EVENT_CORE_FIELDS | EVENT_ALL_PAYLOAD_FIELDS

# Sparse boolean polarity SSOT (mirrors const:true / const:false in build_json_schema)
TRUE_ONLY_FLAGS: frozenset[str] = frozenset({
    "non_us",
    "scope_only_partial",
    "inferred",
    "reused_nda",
    "reaffirms_prior",
    "has_agreement_markup",
    "uninvited",
    "markup_withdrawn",
    "mixed_cohort_formality",
    "antitrust",
    "diligence_2wk_plus",
    "reprice_or_walkaway",
    "docs_only_remaining",
    "cohort_conditions_vary",
    "unquantified",
    "cohort_partial",
    "scope_pivot_partial",
    "outside_cohorts",
    "partial_signing",
})
FALSE_ONLY_FLAGS: frozenset[str] = frozenset()

COUNT_FIELDS = frozenset({
    "kind",
    "n",
    "lo",
    "hi",
    "named_ids",
    "raw_phrase",
})
UPFRONT_FIELDS = frozenset({"kind", "val", "lo", "hi"})
OTHER_SCOPE_FIELDS = frozenset({"scope", "consideration"})
STOCK_FIELDS = frozenset({"kind", "pct", "lo", "hi"})
CVR_FIELDS = frozenset({"max_value", "unquantified", "terms", "cohort_partial"})
CONDITIONS_FIELDS = frozenset(CONDITION_ENUM_FIELDS) | frozenset(CONDITION_BOOL_FIELDS)
GROUP_CHANGE_FIELDS = frozenset({"action", "from_party_ids", "to_party_ids"})

QUESTION_REQUIRED_FIELDS = frozenset({
    "id",
    "kind",
    "question",
    "recommended_answer",
    "rationale",
    "pages",
    "impact",
})
QUESTION_OPTIONAL_FIELDS = frozenset({"event_ids", "omitted_source_ref"})
QUESTION_FIELDS = QUESTION_REQUIRED_FIELDS | QUESTION_OPTIONAL_FIELDS


# ---------------------------------------------------------------------------
# Shared pure helpers for Layers 1, 2, and 3
# ---------------------------------------------------------------------------
def parse_iso_date(value: Any) -> dt.date | None:
    """Strictly parse a ``YYYY-MM-DD`` calendar date, else return ``None``."""
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def exact_date(event: dict[str, Any]) -> str:
    """Only a reported day or coincident bounds establish a day."""
    if event.get("date"):
        return event["date"]
    if event.get("date_from") and event.get("date_from") == event.get("date_to"):
        return event["date_from"]
    return ""


def clamp_sort_date(
    prev_sort: dt.date | None,
    date_from: dt.date | None,
    date_to: dt.date | None,
) -> dt.date | None:
    """Deterministic ``sort_date = clamp(prev_sort, date_from, date_to)`` handling None bounds."""
    if date_from is not None and date_to is not None:
        if prev_sort is None:
            return date_from
        return min(max(prev_sort, date_from), date_to)
    if date_from is not None:
        return date_from if prev_sort is None else max(prev_sort, date_from)
    if date_to is not None:
        return date_to if prev_sort is None else min(prev_sort, date_to)
    return prev_sort


def resolve_event_dates(
    event: dict[str, Any],
    *,
    prev_sort: dt.date | None = None,
) -> tuple[dt.date | None, dt.date | None, dt.date | None]:
    """Unpack exact-date shorthand or imprecise window into ``(sort_date, date_from, date_to)``."""
    exact = parse_iso_date(event.get("date"))
    if exact is not None:
        return exact, exact, exact
    d_from = parse_iso_date(event.get("date_from"))
    d_to = parse_iso_date(event.get("date_to"))
    return clamp_sort_date(prev_sort, d_from, d_to), d_from, d_to


def _as_integral_int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and math.isfinite(v) and v.is_integer():
        return int(v)
    return None


def _count_sig(cnt: dict[str, Any]) -> tuple[Any, ...]:
    n_named = len(set(x for x in (cnt.get("named_ids") or ()) if isinstance(x, str))) if isinstance(cnt.get("named_ids"), list) else 0
    return (
        cnt.get("kind"),
        _as_integral_int(cnt.get("n")),
        _as_integral_int(cnt.get("lo")),
        _as_integral_int(cnt.get("hi")),
        n_named,
    )


def _exit_net_exact(cnt: dict[str, Any]) -> int | None:
    if cnt.get("kind") != "exact":
        return None
    n_val = _as_integral_int(cnt.get("n"))
    if n_val is None:
        return None
    raw_named = cnt.get("named_ids")
    n_named = len({x for x in raw_named if isinstance(x, str)}) if isinstance(raw_named, list) else 0
    return max(0, n_val - n_named)


def resolve_events_dates(
    events: list[dict[str, Any]],
) -> list[tuple[dt.date | None, dt.date | None, dt.date | None]]:
    """Deterministically compute ``(sort_date, date_from, date_to)`` for every event in stream order."""
    raw_dates: list[tuple[dt.date | None, dt.date | None, dt.date | None]] = []
    for ev in events:
        if not isinstance(ev, dict):
            raw_dates.append((None, None, None))
            continue
        exact = parse_iso_date(ev.get("date"))
        if exact is not None:
            raw_dates.append((exact, exact, exact))
        else:
            raw_dates.append((None, parse_iso_date(ev.get("date_from")), parse_iso_date(ev.get("date_to"))))

    n = len(raw_dates)
    suffix_min_upper: list[dt.date | None] = [None] * n
    cur_min: dt.date | None = None
    for i in range(n - 1, -1, -1):
        ex, _, d_to = raw_dates[i]
        ub = ex if ex is not None else d_to
        if ub is not None:
            cur_min = ub if cur_min is None else min(cur_min, ub)
        suffix_min_upper[i] = cur_min

    out: list[tuple[dt.date | None, dt.date | None, dt.date | None]] = []
    prev_sort: dt.date | None = None
    for i, (ex, d_from, d_to) in enumerate(raw_dates):
        if ex is not None:
            sort_d = ex
        elif prev_sort is None and d_from is None and d_to is not None:
            smu = suffix_min_upper[i]
            sort_d = min(d_to, smu) if smu is not None else d_to
        else:
            sort_d = clamp_sort_date(prev_sort, d_from, d_to)
        out.append((sort_d, d_from, d_to))
        if sort_d is not None:
            prev_sort = sort_d
    return out


def extract_rounds_from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build derived round metadata dicts from ``round_opened`` events in chronological order."""
    rounds: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict) or ev.get("event_type") != "round_opened":
            continue
        rid = ev.get("round_id")
        pid = ev.get("process_id")
        rnum_int = _as_integral_int(ev.get("round_num"))
        if not isinstance(rid, str) or not isinstance(pid, str) or rnum_int is None:
            continue
        rounds.append({
            "id": rid,
            "process_id": pid,
            "round_num": rnum_int,
            "opening_trigger": str(ev.get("opening_trigger") or ""),
            "finality": str(ev.get("finality") or "not_final"),
            "how_opened_note": str(ev.get("note") or ""),
        })
    return rounds


def resolve_bid_terms(
    events: list[dict[str, Any]],
    *,
    status_at: dict[str, str | None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve the standing whole-company offer once for validation, review and derivation.

    Simultaneous alternatives share the offers that preceded their communication.
    A condition-only amendment reports no price and leaves those offers in force.
    """
    standing_bid: dict[tuple[str, str], tuple[str, ...]] = {}
    alternative_group: dict[str, str] = {}
    resolved: dict[str, dict[str, Any]] = {}
    cohort_entry_cnt: dict[tuple[str, str], tuple[Any, ...]] = {}
    cohort_exact_rem: dict[tuple[str, str], int] = {}
    seen_parties: set[tuple[str, str]] = set()

    for ev in events:
        if not isinstance(ev, dict):
            continue
        eid = ev.get("id")
        proc_id = ev.get("process_id")
        pid = ev.get("party_id")
        et = ev.get("event_type")
        if not isinstance(proc_id, str) or not isinstance(et, str):
            continue

        if et in PROCESS_MARKER_EVENT_TYPES:
            if et == "process_terminated":
                for d_map in (standing_bid, cohort_entry_cnt, cohort_exact_rem):
                    for k in [k for k in d_map if k[0] == proc_id]:
                        d_map.pop(k, None)
            continue

        if et == "re_entered":
            if isinstance(pid, str):
                standing_bid.pop((proc_id, pid), None)
                seen_parties.add((proc_id, pid))
                cnt = ev.get("count")
                if isinstance(cnt, dict):
                    cohort_entry_cnt[(proc_id, pid)] = _count_sig(cnt)
                    n_val = _as_integral_int(cnt.get("n")) if cnt.get("kind") == "exact" else None
                    if n_val is not None:
                        cohort_exact_rem[(proc_id, pid)] = n_val
                    else:
                        cohort_exact_rem.pop((proc_id, pid), None)
            continue

        if et in EXIT_EVENT_TYPES:
            if isinstance(pid, str):
                if status_at is not None and isinstance(eid, str) and eid in status_at:
                    should_pop = status_at.get(eid) != "live"
                elif isinstance(ev.get("count"), dict):
                    cnt = ev["count"]
                    if cnt.get("kind") == "cohort_remainder":
                        should_pop = True
                    else:
                        ex_n = _exit_net_exact(cnt)
                        if ex_n is not None and (proc_id, pid) in cohort_exact_rem:
                            cohort_exact_rem[(proc_id, pid)] -= ex_n
                            should_pop = cohort_exact_rem[(proc_id, pid)] <= 0
                        else:
                            should_pop = (proc_id, pid) in cohort_entry_cnt and _count_sig(cnt) == cohort_entry_cnt[(proc_id, pid)]
                else:
                    should_pop = True
                if should_pop:
                    standing_bid.pop((proc_id, pid), None)
                    cohort_entry_cnt.pop((proc_id, pid), None)
                    cohort_exact_rem.pop((proc_id, pid), None)
            continue

        if et == "bidding_group_changed":
            gc = ev.get("group_change")
            if isinstance(gc, dict):
                raw_f = gc.get("from_party_ids")
                raw_t = gc.get("to_party_ids")
                f_ids = [x for x in raw_f if isinstance(x, str)] if isinstance(raw_f, list) else []
                t_ids = [x for x in raw_t if isinstance(x, str)] if isinstance(raw_t, list) else []
                prior_refs = {standing_bid[(proc_id, fid)] for fid in f_ids if (proc_id, fid) in standing_bid}
                for fid in f_ids:
                    standing_bid.pop((proc_id, fid), None)
                if gc.get("action") != "split" and len(prior_refs) == 1:
                    inherited_ref = next(iter(prior_refs))
                    for tid in t_ids:
                        standing_bid[(proc_id, tid)] = inherited_ref
                else:
                    for tid in t_ids:
                        standing_bid.pop((proc_id, tid), None)
            continue

        if isinstance(pid, str) and et in {"nda_signed", "bid", "stage_admission"}:
            cnt = ev.get("count")
            if isinstance(cnt, dict):
                if (proc_id, pid) not in cohort_entry_cnt:
                    cohort_entry_cnt[(proc_id, pid)] = _count_sig(cnt)
                    n_val = _as_integral_int(cnt.get("n")) if cnt.get("kind") == "exact" else None
                    if n_val is not None:
                        raw_n = cnt.get("named_ids")
                        named_strs = {x for x in raw_n if isinstance(x, str)} if isinstance(raw_n, list) else set()
                        al_n = sum(1 for x in named_strs if (proc_id, x) in seen_parties)
                        cohort_exact_rem[(proc_id, pid)] = max(0, n_val - al_n)
            elif (proc_id, pid) not in seen_parties:
                fcs = ev.get("from_cohorts")
                if isinstance(fcs, list) and len(fcs) == 1 and isinstance(fcs[0], str) and (proc_id, fcs[0]) in cohort_exact_rem:
                    cohort_exact_rem[(proc_id, fcs[0])] = max(0, cohort_exact_rem[(proc_id, fcs[0])] - 1)
            seen_parties.add((proc_id, pid))

        if not isinstance(eid, str) or et not in BID_EVENT_TYPES or not isinstance(pid, str):
            continue

        alt = ev.get("alternative_to")
        group = alternative_group.get(alt, eid) if isinstance(alt, str) else eid
        alternative_group[eid] = group
        if et == "other_scope_bid":
            continue

        key = (proc_id, pid)
        active = standing_bid.get(key, ())
        siblings = tuple(ref for ref in active if alternative_group[ref] == group)
        previous = resolved[siblings[0]]["previous_offer_ids"] if siblings else active
        fields = ("upfront", "unpriced_basis", "stock", "cvr")
        terms = resolved[eid] = {
            "previous_offer_ids": previous,
            "parallel_to": siblings[0] if siblings else None,
            "root_offer_id": None,
            "effective_same_offer_as": None,
            **{name: ev.get(name) for name in fields},
        }
        if isinstance(alt, str) and alt in resolved and not siblings:
            terms.update(error="fk.alternative_to", message=f"Alternative {alt!r} is no longer a standing offer.")
            continue
        explicit = ev.get("same_offer_as")
        if ev.get("reaffirms_prior") is True or isinstance(explicit, str):
            if isinstance(explicit, str):
                source = next((ref for ref in previous if ref == explicit or resolved[ref]["root_offer_id"] == explicit), None)
                if source is None:
                    terms.update(error="fk.same_offer_as", message=f"Offer {explicit!r} is no longer standing for {pid!r} in this spell.")
                    continue
            elif len(previous) > 1:
                terms.update(error="bid.reaffirms_ambiguous_alternative", message="Several offers stand. Specify same_offer_as.")
                continue
            elif not previous:
                terms.update(error="bid.reaffirms_without_standing_offer", message=f"No prior offer stands for {pid!r} in this spell.")
                continue
            else:
                source = previous[0]
            prior = resolved[source]
            mismatch = next((name for name in fields if name in ev and ev[name] != prior[name]), None)
            if mismatch:
                terms.update(error="bid.same_offer_mismatch", message=f"{mismatch} differs from the standing offer {source!r}.")
                continue
            terms.update(
                effective_same_offer_as=source,
                root_offer_id=prior["root_offer_id"] or source,
                **{name: prior[name] for name in fields},
            )
        if ev.get("unpriced_basis") != "condition_only":
            standing_bid[key] = (*siblings, eid)

    return resolved


# ---------------------------------------------------------------------------
# Draft 2020-12 JSON Schema builder & exporter
# ---------------------------------------------------------------------------
def _nonempty_str(description: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "string", "minLength": 1, "pattern": r"\S", "description": description}
    out.update(extra)
    return out


def _iso_date_ref(description: str) -> dict[str, Any]:
    return {"$ref": "#/$defs/isoDate", "description": description}


def _true_flag(description: str) -> dict[str, Any]:
    return {"const": True, "description": description}


def _id_array(pattern: str, description: str) -> dict[str, Any]:
    return {
        "type": "array",
        "minItems": 1,
        "uniqueItems": True,
        "items": {"type": "string", "pattern": pattern},
        "description": description,
    }


def _str_array(description: str, *, unique: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "array",
        "minItems": 1,
        "items": {"$ref": "#/$defs/nonEmptyString"},
        "description": description,
    }
    if unique:
        out["uniqueItems"] = True
    return out


def _event_constraints() -> list[dict[str, Any]]:
    """Encode event-specific actor and round rules once for authoring and validation."""
    target = PROCESS_MARKER_EVENT_TYPES | {
        "target_sale_decision", "round_opened", "deadline_set", "deadline_revised", "deadline",
        "sale_process_announced", "go_shop_changed", "merger_announced",
    }
    bidders = BID_EVENT_TYPES | EXIT_EVENT_TYPES | {
        "nda_signed", "stage_admission", "re_entered", "bidding_group_changed",
        "bidder_interest", "target_interest", "contact",
    }
    roles = (
        (target, {"const": "target"}),
        (bidders, {"pattern": r"^[bc][1-9]\d*$"}),
        ({"activist"}, {"pattern": r"^act[1-9]\d*$"}),
        ({"bid_announced", "merger_agreement_signed"}, {"pattern": r"^b[1-9]\d*$"}),
        ({"exclusivity_changed", "differential_info"}, {"pattern": r"^(?:target|[bc][1-9]\d*)$"}),
    )
    rules = [
        {"if": {"required": ["event_type"], "properties": {"event_type": {"enum": sorted(kinds)}}},
         "then": {"properties": {"party_id": constraint}}}
        for kinds, constraint in roles
    ]
    for triggers, required in (
        (["first_final_request"], {"properties": {"finality": {"const": "announced_final"}}}),
        (["definitive_negotiation"], {"required": ["invited_ids"], "properties": {"finality": {"const": "inferred_final"}}}),
        (["competitive_outreach", "single_bidder_launch"], {"properties": {"round_num": {"const": 1}}}),
        (["inferred_opening"], {"required": ["inferred"]}),
    ):
        rules.append({
            "if": {"required": ["opening_trigger"], "properties": {"opening_trigger": {"enum": triggers}}},
            "then": required,
        })
    rules.append({
        "if": {"required": ["finality"], "properties": {"finality": {"const": "inferred_final"}}},
        "then": {"properties": {"opening_trigger": {"const": "definitive_negotiation"}}},
    })
    return rules


def build_json_schema() -> dict[str, Any]:
    """Build the canonical Draft 2020-12 JSON Schema for ``ledger-json-v2``."""
    return {
        "$schema": JSON_SCHEMA_DRAFT,
        "$id": SCHEMA_ID,
        "title": f"SEC Deal Ledger Schema ({SCHEMA_VERSION})",
        "description": (
            "Flat, sparse relational JSON schema capturing observable takeover sale-process facts. "
            "Top-level sections: deal, processes, parties, events, questions. Round metadata lives on "
            "round_opened events; sort_date, acquirer_id, signed_date, and announced_date are derived "
            "deterministically downstream. Single-bidder events omit count; bids with reaffirms_prior: true "
            "inherit standing offer terms automatically (use same_offer_as only to disambiguate alternatives). "
            "Never author downstream derived labels (Formality, summary Conditions, Initiation, Auction screen, "
            "live bidder counts or silent exits inferred by the engine)."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": sorted(TOP_LEVEL_REQUIRED),
        "properties": {
            "schema_version": {
                "const": SCHEMA_VERSION,
                "description": f"Must equal {SCHEMA_VERSION!r}.",
            },
            "deal": {"$ref": "#/$defs/deal"},
            "processes": {
                "type": "array",
                "minItems": 1,
                "items": {"$ref": "#/$defs/process"},
                "description": "Separate sale attempts (process_num consecutive 1..P).",
            },
            "parties": {
                "type": "array",
                "minItems": 1,
                "items": {"$ref": "#/$defs/party"},
                "description": "All non-target actors: bidders (b*), cohorts (c*), activists (act*).",
            },
            "events": {
                "type": "array",
                "minItems": 1,
                "items": {"$ref": "#/$defs/event"},
                "description": "Chronological event stream (array order = canonical # 1..N).",
            },
            "questions": {
                "type": "array",
                "items": {"$ref": "#/$defs/question"},
                "description": (
                    "Genuine unresolved ambiguities ([] if none; at most 5 substantive "
                    "questions plus an optional process question)."
                ),
            },
        },
        "$defs": {
            "nonEmptyString": {
                "type": "string",
                "minLength": 1,
                "pattern": r"\S",
            },
            "isoDate": {
                "type": "string",
                "pattern": ISO_DATE_PATTERN,
                "format": "date",
            },
            "dealAdviser": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(DEAL_ADVISER_REQUIRED_FIELDS),
                "properties": {
                    "name": _nonempty_str("Canonical name of the target/board/special-committee adviser."),
                    "role": {"type": "string", "enum": list(ADVISER_ROLES), "description": "'financial' or 'legal'."},
                    "engaged_date": _nonempty_str("Engagement date (YYYY-MM-DD or approximate date text)."),
                    "note": _nonempty_str("Client/committee/prior-engagement detail if stated."),
                },
            },
            "deal": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(DEAL_REQUIRED_FIELDS),
                "properties": {
                    "slug": _nonempty_str("Optional deal slug.", pattern=SLUG_PATTERN),
                    "target_name": _nonempty_str("Legal name of the target company."),
                    "target_short_name": _nonempty_str("Short target name for display/prose (default 'Target')."),
                    "acquirer_type_note": _nonempty_str("Optional extra context on acquirer type."),
                    "agreed_consideration": _nonempty_str("Plain-English agreed price and consideration."),
                    "agreed_upfront_price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "Agreed guaranteed upfront per-share price if stated.",
                    },
                    "agreed_stock_pct": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 100,
                        "description": "Agreed upfront stock percentage (0..100) if stated.",
                    },
                    "agreed_cvr_max": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "Agreed per-share CVR/earnout maximum if stated.",
                    },
                    "advisers": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"$ref": "#/$defs/dealAdviser"},
                        "description": "Target/board/special-committee financial and legal advisers.",
                    },
                    "filing_type": _nonempty_str("SEC filing form, e.g. 'DEFM14A', 'SC TO-T', 'PREM14A', 'SC 14D-9'."),
                    "filing_date": _iso_date_ref("Assigned SEC filing date (YYYY-MM-DD). Use the source metadata, never the agreement date."),
                    "background_pages": _nonempty_str("Printed page span of Background section, e.g. '23-35'."),
                    "earlier_approaches": _nonempty_str("Earlier approaches before Process 1; omit if none reported."),
                    "non_whole_scope_note": _nonempty_str(
                        "What was bid for; required iff the deal has zero whole-company bids."
                    ),
                    "currency": {
                        "type": "string",
                        "pattern": CURRENCY_PATTERN,
                        "description": "ISO 4217 currency code; default 'USD' (omit when USD).",
                    },
                    "price_unit": {
                        "type": "string",
                        "enum": list(PRICE_UNITS),
                        "description": "Unit of bid prices; default 'per_share' (omit when per_share).",
                    },
                    "price_unit_note": _nonempty_str("Clarification when price_unit is non-standard."),
                    "account": _nonempty_str("4-6 plain-English sentences summarizing the sale process."),
                },
            },
            "process": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(PROCESS_REQUIRED_FIELDS),
                "properties": {
                    "id": {"type": "string", "pattern": PROCESS_ID_PATTERN, "description": "Unique process ID (p1, p2, ...)."},
                    "process_num": {"type": "integer", "minimum": 1, "description": "Consecutive process number 1..P."},
                    "restart_basis": {"type": "string", "enum": list(RESTART_BASES), "description": "Required iff process_num >= 2."},
                    "last_acquirer_contact_date": _iso_date_ref("Required when restart_basis == 'lapse_inferred'."),
                    "initiation_note": _nonempty_str("Optional factual context if initiation sequence is subtle."),
                },
                "allOf": [
                    {
                        "if": {"properties": {"process_num": {"minimum": 2}}, "required": ["process_num"]},
                        "then": {"required": ["restart_basis"]},
                    },
                    {
                        "if": {"properties": {"process_num": {"const": 1}}, "required": ["process_num"]},
                        "then": {
                            "not": {"anyOf": [{"required": ["restart_basis"]}, {"required": ["last_acquirer_contact_date"]}]}
                        },
                    },
                    {
                        "if": {"properties": {"restart_basis": {"const": "lapse_inferred"}}, "required": ["restart_basis"]},
                        "then": {"required": ["last_acquirer_contact_date"]},
                    },
                ],
            },
            "party": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(PARTY_REQUIRED_FIELDS),
                "properties": {
                    "id": {"type": "string", "pattern": PARTY_ID_PATTERN, "description": "Unique party ID (b1 bidder, c1 cohort, act1 activist)."},
                    "name": _nonempty_str("Canonical name (later resolved name if renamed; plural for cohorts)."),
                    "role": {"type": "string", "enum": list(PARTY_ROLES), "description": "Actor role ('bidder', 'cohort', or 'activist')."},
                    "bidder_type": {"type": "string", "enum": list(BIDDER_TYPES), "description": "Required iff role in {'bidder', 'cohort'}."},
                    "scope_only_partial": _true_flag("Partial-only counterparty. Use only on other_scope_bid or a partial signing."),
                    "aliases": _str_array("Earlier or alternate names for this canonical party.", unique=True),
                    "ownership": {"type": "string", "enum": list(OWNERSHIP_TYPES), "description": "Public or private ownership if stated."},
                    "non_us": _true_flag("Emit only when stated non-US."),
                    "advisers": _str_array("Bidder's or activist's own advisers.", unique=True),
                    "type_bound_note": _nonempty_str("For cohort with bidder_type=='unknown', e.g. 'at least 2 financial'."),
                    "note": _nonempty_str("Concise factual descriptor."),
                },
                "allOf": [
                    {
                        "if": {"properties": {"role": {"enum": ["bidder", "cohort"]}}, "required": ["role"]},
                        "then": {"required": ["bidder_type"]},
                        "else": {"not": {"required": ["bidder_type"]}},
                    },
                    {
                        "if": {"required": ["scope_only_partial"]},
                        "then": {"properties": {"role": {"enum": ["bidder", "cohort"]}}},
                    },
                    {
                        "if": {"required": ["type_bound_note"]},
                        "then": {
                            "properties": {"role": {"const": "cohort"}, "bidder_type": {"const": "unknown"}},
                            "required": ["role", "bidder_type"],
                        },
                    },
                ],
            },
            "count": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind"],
                "description": "Cohort count object (cohorts only; forbidden on single bidders and target).",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": list(COUNT_KINDS),
                        "description": "Count precision kind; use 'cohort_remainder' on cohort exits to close all remaining members of an imprecise or partially-emerged cohort.",
                    },
                    "n": {"type": "integer", "minimum": 1},
                    "lo": {"type": "integer", "minimum": 1},
                    "hi": {"type": "integer", "minimum": 1},
                    "named_ids": _id_array(
                        PARTY_ID_PATTERN,
                        "All separately-tracked named bidders included inside this gross cohort count (regardless of timing).",
                    ),
                    "raw_phrase": _nonempty_str("Exact count phrase from filing, e.g. '10 to 12 parties'."),
                },
                "allOf": [
                    {
                        "if": {"properties": {"kind": {"enum": sorted(COUNT_N_KINDS)}}, "required": ["kind"]},
                        "then": {"required": ["n"], "not": {"anyOf": [{"required": ["lo"]}, {"required": ["hi"]}]}},
                    },
                    {
                        "if": {"properties": {"kind": {"const": "range"}}, "required": ["kind"]},
                        "then": {"required": ["lo", "hi"], "not": {"required": ["n"]}},
                    },
                    {
                        "if": {"properties": {"kind": {"enum": ["several", "some", "unknown", "cohort_remainder"]}}, "required": ["kind"]},
                        "then": {"not": {"anyOf": [{"required": ["n"]}, {"required": ["lo"]}, {"required": ["hi"]}]}},
                    },
                ],
            },
            "upfront": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind"],
                "description": "Strictly guaranteed upfront per-share value (never add CVRs/earnouts).",
                "properties": {
                    "kind": {"type": "string", "enum": list(UPFRONT_KINDS)},
                    "val": {"type": "number", "exclusiveMinimum": 0},
                    "lo": {"type": "number", "exclusiveMinimum": 0},
                    "hi": {"type": "number", "exclusiveMinimum": 0},
                },
                "allOf": [
                    {"if": {"properties": {"kind": {"const": "point"}}, "required": ["kind"]}, "then": {"required": ["val"], "not": {"anyOf": [{"required": ["lo"]}, {"required": ["hi"]}]}}},
                    {"if": {"properties": {"kind": {"const": "range"}}, "required": ["kind"]}, "then": {"required": ["lo", "hi"], "not": {"required": ["val"]}}},
                    {"if": {"properties": {"kind": {"const": "lower_bound"}}, "required": ["kind"]}, "then": {"required": ["lo"], "not": {"anyOf": [{"required": ["val"]}, {"required": ["hi"]}]}}},
                    {"if": {"properties": {"kind": {"const": "upper_bound"}}, "required": ["kind"]}, "then": {"required": ["hi"], "not": {"anyOf": [{"required": ["val"]}, {"required": ["lo"]}]}}},
                ],
            },
            "otherScope": {
                "type": "object",
                "additionalProperties": False,
                "required": ["scope", "consideration"],
                "properties": {
                    "scope": _nonempty_str("Asset, segment, minority stake, or unresolved scope bid for."),
                    "consideration": _nonempty_str("Reported consideration amount and units."),
                },
            },
            "stock": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind"],
                "description": "Upfront stock share strictly from upfront consideration (excludes CVRs).",
                "properties": {
                    "kind": {"type": "string", "enum": list(STOCK_KINDS)},
                    **{key: {"type": "number", "minimum": 0, "maximum": 100, "multipleOf": 0.1}
                       for key in ("pct", "lo", "hi")},
                },
                "allOf": [
                    {"if": {"properties": {"kind": {"const": "exact"}}, "required": ["kind"]}, "then": {"required": ["pct"], "not": {"anyOf": [{"required": ["lo"]}, {"required": ["hi"]}]}}},
                    {"if": {"properties": {"kind": {"const": "range"}}, "required": ["kind"]}, "then": {"required": ["lo", "hi"], "not": {"required": ["pct"]}}},
                    {"if": {"properties": {"kind": {"enum": ["part_unquantified", "not_stated", "varies"]}}, "required": ["kind"]}, "then": {"not": {"anyOf": [{"required": ["pct"]}, {"required": ["lo"]}, {"required": ["hi"]}]}}},
                ],
            },
            "cvr": {
                "type": "object",
                "additionalProperties": False,
                "required": ["terms"],
                "description": "Contingent CVR/earnout/milestone payment separate from upfront price.",
                "properties": {
                    "max_value": {"type": "number", "exclusiveMinimum": 0, "description": "Stated maximum per-share contingent payout."},
                    "unquantified": _true_flag("Set true when no per-share CVR maximum is stated."),
                    "terms": _nonempty_str("Brief factual description of contingent payout terms."),
                    "cohort_partial": _true_flag("Cohort-only: only some cohort members included a CVR/earnout."),
                },
                "oneOf": [
                    {"required": ["max_value"], "not": {"required": ["unquantified"]}},
                    {"required": ["unquantified"], "not": {"required": ["max_value"]}},
                ],
            },
            "conditions": {
                "type": "object",
                "additionalProperties": False,
                "required": list(CONDITION_ENUM_FIELDS),
                "description": "Observable condition primitives at communication (downstream code derives summary Conditions).",
                "properties": {
                    "due_diligence": {"type": "string", "enum": list(DUE_DILIGENCE_VALUES)},
                    "financing": {"type": "string", "enum": list(FINANCING_VALUES), "description": "Evidence for this communication. Use not_stated on a silent confirmation even after a prior shortfall."},
                    "regulatory": {"type": "string", "enum": list(REGULATORY_VALUES)},
                    "exclusivity": {"type": "string", "enum": list(EXCLUSIVITY_VALUES)},
                    "antitrust": _true_flag("Set true only when regulatory=='concern' involves antitrust/HSR/DOJ/FTC."),
                    "diligence_2wk_plus": _true_flag("Set true only when >=2 weeks is tied to remaining non-confirmatory diligence."),
                    "reprice_or_walkaway": _true_flag("Set true only for stated right to reprice or non-standard walkaway condition."),
                    "docs_only_remaining": _true_flag("Set true when only documentation remains."),
                    "cohort_conditions_vary": _true_flag("Cohort-only: overall condition levels differ. A difference in one term alone does not establish this."),
                },
                "allOf": [
                    {"if": {"required": ["antitrust"]}, "then": {"properties": {"regulatory": {"const": "concern"}}}},
                    {"if": {"required": ["diligence_2wk_plus"]}, "then": {"properties": {"due_diligence": {"enum": ["not_begun", "incomplete"]}}}},
                    {
                        "if": {"required": ["docs_only_remaining"]},
                        "then": {
                            "properties": {
                                "due_diligence": {"enum": ["complete", "not_stated"]},
                                "financing": {"not": {"const": "contingent"}},
                            },
                            "not": {"required": ["reprice_or_walkaway"]},
                        },
                    },
                ],
            },
            "groupChange": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "from_party_ids", "to_party_ids"],
                "properties": {
                    "action": {"type": "string", "enum": list(GROUP_CHANGE_ACTIONS)},
                    "from_party_ids": _id_array(PARTY_ID_PATTERN, "Independent party ID(s) before group change."),
                    "to_party_ids": _id_array(PARTY_ID_PATTERN, "Resulting party ID(s) after group change; event.party_id must equal to_party_ids[0]."),
                },
            },
            "event": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(EVENT_CORE_REQUIRED_FIELDS),
                "properties": {
                    "id": {"type": "string", "pattern": EVENT_ID_PATTERN, "description": "Unique event ID (e1, e2, ...)."},
                    "process_id": {"type": "string", "pattern": PROCESS_ID_PATTERN, "description": "FK to processes.id."},
                    "round_id": {"type": "string", "pattern": ROUND_ID_PATTERN, "description": "Deal-unique round identifier (r1, r2, ...; never reuse across processes); mutually exclusive with stage."},
                    "stage": {"type": "string", "enum": list(EVENT_STAGES), "description": "'pre' (before round 1) or 'post' (post-signing); mutually exclusive with round_id."},
                    "date": _iso_date_ref("Exact-day shorthand (omit when/date_from/date_to)."),
                    "when": _nonempty_str("Imprecise/ranged timing expression from filing (omit when exact 'date' is used)."),
                    "date_from": _iso_date_ref("Lower calendar bound for imprecise/ranged event."),
                    "date_to": _iso_date_ref("Upper calendar bound for imprecise/ranged event."),
                    "party_id": {"type": "string", "pattern": EVENT_PARTY_ID_PATTERN, "description": "FK to parties.id or reserved literal 'target'."},
                    "event_type": {"type": "string", "enum": list(EVENT_TYPES)},
                    "inferred": _true_flag("Use for exact residual withdrawals, supported target exclusions, round openings and restarts."),
                    "quote": _nonempty_str("Exact contiguous verbatim substring from filing (1-30 words)."),
                    "page": _nonempty_str("Printed page number/reference for quote."),
                    "also_pages": _str_array("Secondary supporting printed pages."),
                    "note": _nonempty_str("Optional concise factual note (on round_opened, summarizes how the round opened and any stated admitted count)."),
                    # Payload 1: Cohort count & cohort links
                    "count": {"$ref": "#/$defs/count"},
                    "from_cohorts": _id_array(
                        COHORT_ID_PATTERN,
                        "Cohort party ID(s) (c*) this bidder, exit, group change, or subset cohort draws from.",
                    ),
                    "outside_cohorts": _true_flag("Single bidder entered outside all open cohorts (mutually exclusive with from_cohorts)."),
                    # Payload 2: round_opened metadata (absorbs rounds[])
                    "round_num": {"type": "integer", "minimum": 1, "description": "round_opened only: consecutive round number 1..R_p within process_id."},
                    "opening_trigger": {"type": "string", "enum": list(ROUND_OPENING_TRIGGERS), "description": "round_opened only: observable target action opening the round."},
                    "finality": {"type": "string", "enum": list(FINALITIES), "description": "round_opened only: substantive finality of the round."},
                    "invited_ids": _id_array(PARTY_ID_PATTERN, "round_opened only: invitation roster. Omission of a party from this list can imply exclusion. For definitive negotiation, list the selected bidders."),
                    "excluded_ids": _id_array(PARTY_ID_PATTERN, "round_opened only: parties explicitly told they were excluded."),
                    # Payload 3: Bid payload
                    "reaffirms_prior": _true_flag("bid only: confirms a standing offer in the same spell. Inherit price, stock and contingent consideration. Assess conditions afresh."),
                    "same_offer_as": {"type": "string", "pattern": EVENT_ID_PATTERN, "description": "bid only: optional FK to disambiguate which standing offer is reaffirmed (e.g. simultaneous alternatives)."},
                    "alternative_to": {"type": "string", "pattern": EVENT_ID_PATTERN, "description": "FK to simultaneous alternative bid event."},
                    "upfront": {"$ref": "#/$defs/upfront"},
                    "unpriced_basis": {"type": "string", "enum": list(UNPRICED_BASES)},
                    "other_scope": {"$ref": "#/$defs/otherScope"},
                    "stock": {"$ref": "#/$defs/stock"},
                    "cvr": {"$ref": "#/$defs/cvr"},
                    "has_agreement_markup": _true_flag("Agreement draft or markup delivered with the bid, in response to a joint request, or as a qualifying document confirmation under Section 5."),
                    "uninvited": _true_flag("No invitation to the open round, or unsolicited outside a round. A considered late response to an earlier round also carries the original request_id. An ignored offer has no request_id."),
                    "markup_withdrawn": _true_flag("Bidder withdrew/rescinded prior agreement markup."),
                    "mixed_cohort_formality": _true_flag("Cohort only. Members differ in the commitment cues that establish formality."),
                    "conditions": {"$ref": "#/$defs/conditions"},
                    # Payload 4: Deadlines, exits & other payloads
                    "reused_nda": _true_flag("nda_signed only: expressly reused earlier NDA."),
                    "due_date": _iso_date_ref("deadline_set/deadline_revised only: exact bid due date."),
                    "due_date_text": _nonempty_str("deadline_set/deadline_revised only: imprecise due date text."),
                    "prior_due_date": _iso_date_ref("deadline_revised: previous exact due date for this request."),
                    "request_id": {"type": "string", "pattern": EVENT_ID_PATTERN, "description": "Original deadline_set ID for a revision, deadline or bid. On stage_admission, link a later delivery of that request to this party. A late response can answer an earlier round without admission to the open round."},
                    "deadline_outcome": {"type": "string", "enum": list(DEADLINE_OUTCOMES)},
                    "last_late_bid_date": _iso_date_ref("deadline only when deadline_outcome=='extended_late_bid'."),
                    "exit_reason": {"type": "string", "enum": list(EXIT_REASONS), "description": "Compare a departing bidder’s valuation with its own earlier offer. A refusal to raise a standing bid alone does not establish departure."},
                    "inferred_basis": {"type": "string", "enum": list(INFERRED_BASES), "description": "Basis for an inferred exit."},
                    "scope_pivot_partial": _true_flag("withdrew only: whole-company entrant pivoted to partial offer."),
                    "group_change": {"$ref": "#/$defs/groupChange"},
                    "activist_stance": {"type": "string", "enum": list(ACTIVIST_STANCES)},
                    "exclusivity_action": {"type": "string", "enum": list(EXCLUSIVITY_ACTIONS)},
                    "exclusivity_days": {"type": "integer", "minimum": 1, "description": "Stated exclusivity duration in calendar days (integer >= 1)."},
                    "info_kind": {"type": "string", "enum": list(INFO_KINDS)},
                    "recipient_party_ids": {
                        **_id_array(PARTY_ID_PATTERN, "Information or bid request recipients. Omit for all eligible bidders on a new request or unchanged recipients on a revision. Use [] for unknown bid request recipients."),
                        "minItems": 0,
                    },
                    "excluded_party_ids": _id_array(PARTY_ID_PATTERN, "differential_info: live parties excluded."),
                    "material_kind": {"type": "string", "enum": list(MATERIAL_KINDS)},
                    "partial_signing": _true_flag("merger_agreement_signed only: emit true for non-whole-company signing (omit for whole-company signing)."),
                },
                "allOf": [
                    {
                        "oneOf": [
                            {"required": ["round_id"], "not": {"required": ["stage"]}},
                            {"required": ["stage"], "not": {"required": ["round_id"]}},
                        ]
                    },
                    {
                        "oneOf": [
                            {
                                "required": ["date"],
                                "not": {"anyOf": [{"required": ["when"]}, {"required": ["date_from"]}, {"required": ["date_to"]}]},
                            },
                            {
                                "required": ["when"],
                                "not": {"required": ["date"]},
                            },
                        ]
                    },
                    {
                        "if": {"required": ["inferred"]},
                        "then": {"properties": {"event_type": {"enum": sorted(INFERRED_EVENT_TYPES)}}},
                    },
                    {"if": {"required": ["inferred_basis"]}, "then": {"required": ["inferred"]}},
                    {
                        "if": {"required": ["inferred"], "properties": {"event_type": {"const": "withdrew"}}},
                        "then": {"required": ["note"], "properties": {
                            "exit_reason": {"const": "not_stated"},
                            "count": {"properties": {"kind": {"const": "exact"}}},
                        }},
                    },
                    {
                        "if": {"required": ["inferred"], "properties": {"event_type": {"enum": ["dropped_by_target", "not_selected_at_signing"]}}},
                        "then": {"required": ["inferred_basis"], "properties": {"exit_reason": {"not": {"const": "not_stated"}}}},
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "round_opened"}}, "required": ["event_type"]},
                        "then": {"required": ["round_id", "round_num", "opening_trigger", "finality"]},
                    },
                    *_event_constraints(),
                    {
                        "if": {"properties": {"event_type": {"const": "bid"}}, "required": ["event_type"]},
                        "then": {
                            "required": ["conditions"],
                            "if": {"required": ["reaffirms_prior"]},
                            "then": {"not": {"anyOf": [{"required": [k]} for k in ("upfront", "stock", "cvr", "unpriced_basis")]}},
                            "else": {"required": ["stock"], "oneOf": [{"required": ["upfront"]}, {"required": ["unpriced_basis"]}]},
                        },
                    },
                    {"if": {"required": ["same_offer_as"]}, "then": {"required": ["reaffirms_prior"]}},
                    {"if": {"required": ["markup_withdrawn"]}, "then": {"not": {"required": ["has_agreement_markup"]}}},
                    {
                        "if": {"properties": {"event_type": {"const": "other_scope_bid"}}, "required": ["event_type"]},
                        "then": {
                            "required": ["other_scope", "stock", "conditions"],
                            "not": {"anyOf": [{"required": ["reaffirms_prior"]}, {"required": ["same_offer_as"]}, {"required": ["upfront"]}, {"required": ["unpriced_basis"]}]},
                        },
                    },
                    {
                        "if": {"properties": {"event_type": {"enum": ["deadline_set", "deadline_revised"]}}, "required": ["event_type"]},
                        "then": {
                            "oneOf": [
                                {"required": ["due_date"], "not": {"required": ["due_date_text"]}},
                                {"required": ["due_date_text"], "not": {"required": ["due_date"]}},
                            ]
                        },
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "deadline"}}, "required": ["event_type"]},
                        "then": {"required": ["deadline_outcome"]},
                    },
                    {
                        "if": {"properties": {"event_type": {"enum": sorted(EXIT_EVENT_TYPES)}}, "required": ["event_type"]},
                        "then": {"required": ["exit_reason"]},
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "bidding_group_changed"}}, "required": ["event_type"]},
                        "then": {"required": ["group_change"]},
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "activist"}}, "required": ["event_type"]},
                        "then": {"required": ["activist_stance"]},
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "exclusivity_changed"}}, "required": ["event_type"]},
                        "then": {"required": ["exclusivity_action"]},
                    },
                    {
                        "if": {
                            "properties": {
                                "event_type": {"const": "exclusivity_changed"},
                                "exclusivity_action": {"enum": ["granted", "extended"]},
                            },
                            "required": ["event_type", "exclusivity_action"],
                        },
                        "then": {"properties": {"party_id": {"not": {"const": "target"}}}},
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "differential_info"}}, "required": ["event_type"]},
                        "then": {"required": ["info_kind", "recipient_party_ids"],
                                 "properties": {"recipient_party_ids": {"minItems": 1}}},
                    },
                    {
                        "if": {"properties": {"event_type": {"const": "other_material_event"}}, "required": ["event_type"]},
                        "then": {"required": ["material_kind"]},
                    },
                    {
                        "if": {"required": ["from_cohorts"]},
                        "then": {
                            "properties": {"event_type": {"enum": sorted(COHORT_LINK_EVENT_TYPES)}},
                            "not": {"required": ["outside_cohorts"]},
                        },
                    },
                    {
                        "if": {"required": ["outside_cohorts"]},
                        "then": {
                            "properties": {"event_type": {"enum": sorted(OUTSIDE_COHORTS_EVENT_TYPES)}},
                            "not": {"required": ["from_cohorts"]},
                        },
                    },
                ],
            },
            "question": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(QUESTION_REQUIRED_FIELDS),
                "properties": {
                    "id": {"type": "string", "pattern": QUESTION_ID_PATTERN, "description": "Unique question ID (q1, q2, ...)."},
                    "kind": {"type": "string", "enum": list(QUESTION_KINDS), "description": "'substantive' (at most 5) or 'process'."},
                    "question": _nonempty_str("Concise unresolved economic/coding question."),
                    "recommended_answer": _nonempty_str("Recommended coding choice."),
                    "rationale": _nonempty_str("Why, grounded in the filing text."),
                    "pages": _str_array("Printed page reference(s) supporting the question."),
                    "event_ids": _id_array(EVENT_ID_PATTERN, "Affected event IDs."),
                    "omitted_source_ref": _nonempty_str("Optional reference to an omitted source event."),
                    "impact": _nonempty_str("What changes econometrically if answered differently."),
                },
            },
        },
    }


def render_schema_json() -> str:
    """Return canonical pretty-printed LF JSON text for ``ledger-json-v2``."""
    return json.dumps(build_json_schema(), indent=2, ensure_ascii=False) + "\n"


@cache
def schema_sha256() -> str:
    """Return SHA-256 hex digest of the canonical schema JSON bytes."""
    return hashlib.sha256(render_schema_json().encode("utf-8")).hexdigest()


def write_schema_file(out_path: Path | str, *, repo_root: Path | None = None) -> Path:
    """Export canonical ``schema.json`` with strict LF endings (guarded against protected paths)."""
    target = ensure_safe_output_path(out_path, option="--out", repo_root=repo_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_schema_json(), encoding="utf-8", newline="\n")
    return target


export_schema = write_schema_file
