"""Ledger schema, text normalization, dates and standing offer terms."""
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


def ensure_safe_output_path(path: Path | str, *, option: str = "--out", repo_root: Path | None = None) -> Path:
    """Refuse writing inside protected repository directories or the root guide."""
    raw = Path(path)
    resolved = raw.resolve()
    root = (repo_root or REPO_ROOT).resolve()
    for folder in FORBIDDEN_OUT:
        fdir = (root / folder).resolve()
        if resolved == fdir or fdir in resolved.parents:
            raise UnsafeOutputPathError(f"Refusing to write {option} inside protected repository directory {root / folder}/: {raw}")
    for fname in FORBIDDEN_FILES:
        if resolved == (root / fname).resolve():
            raise UnsafeOutputPathError(f"Refusing to overwrite protected repository file {root / fname}: {raw}")
    return raw


# Keep length-changing cleanup separate from 1-to-1 punctuation folding so cockpit/data.py preserves highlight offsets.
_SPACE_AND_INVISIBLE_TRANS = str.maketrans({"\u00a0": " "} | dict.fromkeys("\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff", ""))
_PUNCT_TRANS = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2212": "-"})

def strip_invisible(value: str) -> str:
    return unicodedata.normalize("NFC", value).translate(_SPACE_AND_INVISIBLE_TRANS)


def fold_punctuation(value: str) -> str:
    return value.translate(_PUNCT_TRANS)


def normalize_contiguous(value: Any) -> str:
    return re.sub(r"\s+", " ", fold_punctuation(strip_invisible(str(value)))).strip()


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def text(value: Any) -> str:
    return "" if is_blank(value) else normalize_contiguous(value)


def unit_key(who: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\([^()]*\)", " ", text(who))).strip(" .,;:").casefold()


SCHEMA_VERSION = "ledger-json-v2"
INSTRUCTION_VERSION = "v2.4"
REPOSITORY_GUIDE_SHA256 = "35aa99a50bb9302f9d3a25a7886426ddef10061f57ca844bc55d1114e20d10ab"
JSON_SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_ID = f"https://sec-auction.local/schemas/{SCHEMA_VERSION}.schema.json"


def header_version(value: str) -> str | None:
    if m := re.search(r"\bVersion\s+(\d+)\b", value[:600], re.I):
        return f"Version {m[1]}"
    return f"v{m[1]}" if (m := re.search(r"\bv(\d+\.\d+(?:\.\d+)?)\b", value[:600])) else None


def instruction_compatible(value: str, version: str = INSTRUCTION_VERSION) -> bool:
    return header_version(value) == version and f"**Instruction {version}** (`{SCHEMA_VERSION}`" in value[:600]


TARGET_PARTY_ID = "target"
DEFAULT_TARGET_SHORT_NAME = "Target"
DEFAULT_CURRENCY = "USD"
DEFAULT_PRICE_UNIT = "per_share"
QUOTE_MIN_WORDS = 1
QUOTE_MAX_WORDS = 30
NOTE_WARN_WORDS = 25
SUBSTANTIVE_QUESTION_CAP = 5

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
EXACT_WHEN_DAY_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})$")

PRICE_UNITS = ("per_share", "per_unit", "aggregate_equity", "aggregate_ev", "exchange_ratio", "other")
ADVISER_ROLES = ("financial", "legal")
RESTART_BASES = ("reported_termination", "lapse_inferred")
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
PROCESS_QUESTION_TRIGGERS = frozenset({"pause_reopen", "ended_exclusivity_reopen", "inferred_opening"})
FINALITY_TO_EXCEL = {
    "announced_final": "Announced as final",
    "inferred_final": "Inferred final",
    "not_final": "Not final",
}
FINALITIES = tuple(FINALITY_TO_EXCEL)
PARTY_ROLES = ("bidder", "cohort", "activist")
BIDDER_ROLES = frozenset({"bidder", "cohort"})
PARTY_ROLE_PREFIXES = {"bidder": "b", "cohort": "c", "activist": "act"}
BIDDER_TYPE_TO_EXCEL = {"strategic": "Strategic", "financial": "Financial", "mixed": "Mixed", "unknown": "Unknown"}
BIDDER_TYPES = tuple(BIDDER_TYPE_TO_EXCEL)
OWNERSHIP_TYPES = ("public", "private")
EVENT_STAGES = ("pre", "post")

EVENT_TYPE_TO_EXCEL = {
    "target_sale_decision": "Target sale decision",
    "activist": "Activist",
    "sale_process_announced": "Sale process announced",
    "bid_announced": "Bid announced",
    "merger_announced": "Merger announced",
    "merger_agreement_signed": "Merger agreement signed",
    "go_shop_changed": "Go-shop changed",
    "process_terminated": "Process terminated",
    "process_restarted": "Process restarted",
    "target_interest": "Target interest",
    "bidder_interest": "Bidder interest",
    "contact": "Contact",
    "nda_signed": "NDA signed",
    "stage_admission": "Other material event",
    "re_entered": "Re-entered",
    "round_opened": "Round opened",
    "deadline_set": "Deadline set",
    "deadline_revised": "Deadline revised",
    "deadline": "Deadline",
    "bid": "Bid",
    "other_scope_bid": "Other-scope bid",
    "dropped_by_target": "Dropped by target",
    "withdrew": "Withdrew",
    "did_not_submit": "Did not submit",
    "not_selected_at_signing": "Not selected at signing",
    "bidding_group_changed": "Bidding group changed",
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
EXIT_ACTOR_BY_EVENT_TYPE = {
    "dropped_by_target": "target",
    "withdrew": "bidder",
    "did_not_submit": "bidder",
    "not_selected_at_signing": "target",
}
PROCESS_MARKER_EVENT_TYPES = frozenset({"process_terminated", "process_restarted"})
REOPEN_TRIGGERS = frozenset({"pause_reopen", "ended_exclusivity_reopen"})


def sale_activity(event: dict[str, Any]) -> bool:
    return (
        event.get("stage") != "post"
        and not event.get("partial_signing")
        and not event.get("_synthetic")
        and event["event_type"] not in {
            "other_scope_bid",
            "merger_of_equals",
            "process_terminated",
            "merger_announced",
        }
    )


INFERRED_EVENT_TYPES = (EXIT_EVENT_TYPES - {"did_not_submit"}) | {"round_opened", "process_restarted"}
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
COUNT_ALLOWED_EVENT_TYPES = COUNT_REQUIRED_FOR_COHORT_EVENT_TYPES | COUNT_OPTIONAL_FOR_COHORT_EVENT_TYPES
OUTSIDE_COHORTS_EVENT_TYPES = frozenset({
    "bid",
    "nda_signed",
    "stage_admission",
    "re_entered",
    "contact",
    "target_interest",
    "bidder_interest",
})
COHORT_LINK_EVENT_TYPES = OUTSIDE_COHORTS_EVENT_TYPES | EXIT_EVENT_TYPES | frozenset({"bidding_group_changed"})
AGGREGATE_COHORT_LINK_EVENT_TYPES = frozenset({"bid", "stage_admission"})
COHORT_SOURCE_EVENT_TYPES = AGGREGATE_COHORT_LINK_EVENT_TYPES | EXIT_EVENT_TYPES | {"bidding_group_changed"}

COUNT_KINDS = (
    "exact", "range", "at_least", "more_than", "at_most", "fewer_than",
    "approx", "nearly", "several", "some", "unknown", "cohort_remainder",
)
COUNT_N_KINDS = frozenset({"exact", "at_least", "more_than", "at_most", "fewer_than", "approx", "nearly"})
COUNT_N_MIN_TWO_KINDS = frozenset({"nearly", "fewer_than"})
UPFRONT_KINDS = ("point", "range", "lower_bound", "upper_bound")
UNPRICED_BASES = (
    "undisclosed", "imprecise_words", "aggregate_value",
    "exchange_ratio", "unsplittable_package", "condition_only",
)
STOCK_KINDS = ("exact", "range", "part_unquantified", "not_stated", "varies")
STOCK_KIND_TO_EXCEL = {
    "range": "Part stock",
    "part_unquantified": "Part stock",
    "not_stated": "Not stated",
    "varies": "Varies",
}

DUE_DILIGENCE_VALUES = ("not_begun", "complete", "confirmatory", "incomplete", "not_stated", "varies")
FINANCING_VALUES = ("not_needed", "committed", "contingent", "not_stated", "varies")
REGULATORY_VALUES = ("no_concern", "concern", "not_stated", "varies")
EXCLUSIVITY_VALUES = ("required", "requested", "not_stated", "varies")


def _condition_labels(values: tuple[str, ...]) -> dict[str, str]:
    return {v: v.replace("_", " ").capitalize() for v in values}


DUE_DILIGENCE_TO_EXCEL = _condition_labels(DUE_DILIGENCE_VALUES)
FINANCING_TO_EXCEL = _condition_labels(FINANCING_VALUES)
REGULATORY_TO_EXCEL = _condition_labels(REGULATORY_VALUES)
EXCLUSIVITY_TO_EXCEL = _condition_labels(EXCLUSIVITY_VALUES)
CONDITION_ENUM_FIELDS = {
    "due_diligence": DUE_DILIGENCE_VALUES,
    "financing": FINANCING_VALUES,
    "regulatory": REGULATORY_VALUES,
    "exclusivity": EXCLUSIVITY_VALUES,
}

DEADLINE_OUTCOME_TO_EXCEL = {
    "enforced": "Enforced",
    "extended": "Extended",
    "extended_late_bid": "Extended (late bid accepted)",
    "passed_without_action": "Passed without action",
    "unclear": "Unclear",
}
DEADLINE_OUTCOMES = tuple(DEADLINE_OUTCOME_TO_EXCEL)
DEADLINE_OUTCOME_TO_CLASS = {
    "enforced": "hard",
    "extended": "extended",
    "extended_late_bid": "extended",
    "passed_without_action": "extended",
    "unclear": "missing",
}
NO_DEADLINE_EXCEL = "No deadline stated"

EXIT_REASON_TO_EXCEL = {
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
INFERRED_BASIS_TO_EVENT_TYPE = {
    "not_invited": "dropped_by_target",
    "rival_exclusivity": "dropped_by_target",
    "missed_deadline": "did_not_submit",
    "cohort_non_submitter": "did_not_submit",
    "no_current_bid": "did_not_submit",
    "open_at_signing": "not_selected_at_signing",
}
INFERRED_BASES = tuple(k for k, et in INFERRED_BASIS_TO_EVENT_TYPE.items() if et in INFERRED_EVENT_TYPES)
GROUP_CHANGE_ACTIONS = ("merge", "split", "member_joined_nonbidder", "member_left", "rename")
ACTIVIST_STANCE_TO_EXCEL_PREFIX = {"demands_sale": "Demands sale", "sale_one_option": "Sale one option"}
ACTIVIST_STANCES = tuple(ACTIVIST_STANCE_TO_EXCEL_PREFIX)
EXCLUSIVITY_ACTIONS = ("requested", "granted", "extended", "ended", "refused")
INFO_KINDS = (
    "data_room", "management_presentation", "projections_selective",
    "projections_revised", "projections_withheld", "late_catchup", "other",
)
MATERIAL_KINDS = (
    "admission_refused", "offer_review", "price_feedback", "target_requirement",
    "bidder_response", "preferred_bidder", "process_request", "valuation_remark", "other",
)
QUESTION_KINDS = ("substantive", "process")
FORMALITY_READINGS = ("T0", "T1", "T1u", "T2", "T1_T2", "T3", "T1_alone")

TOP_LEVEL_REQUIRED = ("schema_version", "deal", "processes", "parties", "events", "questions")
DEAL_REQUIRED_FIELDS = (
    "target_name", "agreed_consideration", "filing_type",
    "filing_date", "background_pages", "account",
)
DEAL_ADVISER_REQUIRED_FIELDS = ("name", "role")
PROCESS_REQUIRED_FIELDS = ("id", "process_num")
PARTY_REQUIRED_FIELDS = ("id", "name", "role")
QUESTION_REQUIRED_FIELDS = ("id", "kind", "question", "recommended_answer", "rationale", "pages", "impact")
EVENT_CORE_REQUIRED_FIELDS = frozenset({"id", "process_id", "party_id", "event_type", "quote", "page"})
EVENT_CORE_FIELDS = EVENT_CORE_REQUIRED_FIELDS | {
    "round_id", "stage", "date", "when", "date_from", "date_to", "inferred", "also_pages", "note",
}

_BID_FIELDS = {
    "alternative_to", "stock", "cvr", "has_agreement_markup",
    "uninvited", "markup_withdrawn", "mixed_cohort_formality", "conditions",
}
_REQ_FIELDS = {"due_date", "due_date_text", "recipient_party_ids"}
_EVENT_FIELDS: dict[str, set[str]] = {
    "round_opened": {"round_num", "opening_trigger", "finality", "invited_ids", "excluded_ids"},
    "nda_signed": {"reused_nda"},
    "stage_admission": {"request_id"},
    "deadline_set": set(_REQ_FIELDS),
    "deadline_revised": _REQ_FIELDS | {"request_id", "prior_due_date"},
    "deadline": {"request_id", "deadline_outcome", "last_late_bid_date"},
    "bid": _BID_FIELDS | {"request_id", "reaffirms_prior", "same_offer_as", "upfront", "unpriced_basis"},
    "other_scope_bid": _BID_FIELDS | {"other_scope"},
    "withdrew": {"scope_pivot_partial"},
    "bidding_group_changed": {"group_change"},
    "activist": {"activist_stance"},
    "exclusivity_changed": {"exclusivity_action", "exclusivity_days"},
    "differential_info": {"info_kind", "recipient_party_ids", "excluded_party_ids"},
    "other_material_event": {"material_kind"},
    "merger_agreement_signed": {"partial_signing", "upfront", "stock", "cvr"},
}
for _kinds, _flds in (
    (COUNT_ALLOWED_EVENT_TYPES, {"count"}), (COHORT_LINK_EVENT_TYPES, {"from_cohorts"}),
    (OUTSIDE_COHORTS_EVENT_TYPES, {"outside_cohorts"}), (EXIT_EVENT_TYPES, {"exit_reason", "inferred_basis"}),
):
    for _k in _kinds:
        _EVENT_FIELDS[_k] = _EVENT_FIELDS.get(_k, set()) | _flds
EVENT_PAYLOAD_FIELDS_BY_TYPE = {k: frozenset(_EVENT_FIELDS.get(k, ())) for k in EVENT_TYPES}
EVENT_ALL_PAYLOAD_FIELDS = frozenset().union(*EVENT_PAYLOAD_FIELDS_BY_TYPE.values())


def parse_iso_date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def exact_date(event: dict[str, Any]) -> str:
    if event.get("date"):
        return event["date"]
    return event["date_from"] if event.get("date_from") and event["date_from"] == event.get("date_to") else ""


def clamp_sort_date(prev: dt.date | None, d_from: dt.date | None, d_to: dt.date | None) -> dt.date | None:
    if d_from and d_to:
        return d_from if prev is None else min(max(prev, d_from), d_to)
    if d_from:
        return d_from if prev is None else max(prev, d_from)
    if d_to:
        return d_to if prev is None else min(prev, d_to)
    return prev


def integral_int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    return int(v) if isinstance(v, float) and math.isfinite(v) and v.is_integer() else None


def resolve_events_dates(events: list[dict[str, Any]]) -> list[tuple[dt.date | None, dt.date | None, dt.date | None]]:
    raw = [
        ((ex, ex, ex) if (ex := parse_iso_date(ev.get("date"))) is not None
         else (None, parse_iso_date(ev.get("date_from")), parse_iso_date(ev.get("date_to"))))
        if isinstance(ev, dict) else (None, None, None)
        for ev in events
    ]
    n = len(raw)
    suffix: list[dt.date | None] = [None] * n
    cur: dt.date | None = None
    for i in range(n - 1, -1, -1):
        ub = raw[i][0] or raw[i][2]
        if ub is not None:
            cur = ub if cur is None else min(cur, ub)
        suffix[i] = cur
    out = []
    prev = None
    for i, (ex, d_from, d_to) in enumerate(raw):
        if ex is not None:
            sd = ex
        elif prev is None and d_from is None and d_to is not None:
            sd = min(d_to, suffix[i]) if suffix[i] is not None else d_to
        else:
            sd = clamp_sort_date(prev, d_from, d_to)
        out.append((sd, d_from, d_to))
        if sd is not None:
            prev = sd
    return out


def extract_rounds_from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": ev["round_id"], "process_id": ev["process_id"], "round_num": rnum,
         "opening_trigger": str(ev.get("opening_trigger") or ""), "finality": str(ev.get("finality") or "not_final"),
         "how_opened_note": str(ev.get("note") or "")}
        for ev in events
        if isinstance(ev, dict) and ev.get("event_type") == "round_opened"
        and isinstance(ev.get("round_id"), str) and isinstance(ev.get("process_id"), str)
        and (rnum := integral_int(ev.get("round_num"))) is not None
    ]


def _count_sig(cnt: dict[str, Any]) -> tuple[Any, ...]:
    n_named = len({x for x in cnt.get("named_ids") or () if isinstance(x, str)}) if isinstance(cnt.get("named_ids"), list) else 0
    return cnt.get("kind"), integral_int(cnt.get("n")), integral_int(cnt.get("lo")), integral_int(cnt.get("hi")), n_named


def _final_agreement(events: list[dict[str, Any]], deal: dict[str, Any]) -> dict[str, Any] | None:
    for i in range(len(events) - 1, -1, -1):
        ev = events[i]
        if ev["event_type"] in PROCESS_MARKER_EVENT_TYPES:
            break
        if ev["event_type"] != "merger_agreement_signed" or ev.get("partial_signing"):
            continue
        if ev.get("upfront") and "agreed_upfront_price" in deal and ev["upfront"]["val"] != deal["agreed_upfront_price"]:
            break
        if any(r["event_type"] == "bid" and r["party_id"] == ev["party_id"] and r.get("upfront", {}).get("kind") == "point"
               and ("agreed_upfront_price" not in deal or r["upfront"]["val"] == deal["agreed_upfront_price"]) for r in events[i + 1:]):
            break
        return ev
    return None


def resolve_bid_terms(
    events: list[dict[str, Any]], *, status_at: dict[str, str | None] | None = None, deal: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve standing whole-company offers for validation, review and derivation."""
    agreement = _final_agreement(events, deal) if deal else None
    standing: dict[tuple[str, str], tuple[str, ...]] = {}
    alt_group: dict[str, str] = {}
    resolved: dict[str, dict[str, Any]] = {}
    c_sig: dict[tuple[str, str], tuple[Any, ...]] = {}
    c_rem: dict[tuple[str, str], int] = {}
    seen: set[tuple[str, str]] = set()
    fields = ("upfront", "unpriced_basis", "stock", "cvr")

    for ev in events:
        if not isinstance(ev, dict):
            continue
        eid = ev.get("id")
        proc = ev.get("process_id")
        pid = ev.get("party_id")
        et = ev.get("event_type")
        if not isinstance(proc, str) or not isinstance(et, str):
            continue
        if et in PROCESS_MARKER_EVENT_TYPES:
            if et == "process_terminated":
                for m in (standing, c_sig, c_rem):
                    for k in [k for k in m if k[0] == proc]:
                        m.pop(k, None)
            continue
        if et == "re_entered":
            if isinstance(pid, str):
                standing.pop((proc, pid), None)
                seen.add((proc, pid))
                if isinstance(cnt := ev.get("count"), dict):
                    c_sig[(proc, pid)] = _count_sig(cnt)
                    if cnt.get("kind") == "exact" and (nv := integral_int(cnt.get("n"))) is not None:
                        c_rem[(proc, pid)] = nv
                    else:
                        c_rem.pop((proc, pid), None)
            continue
        if et in EXIT_EVENT_TYPES:
            if isinstance(pid, str):
                if status_at is not None and isinstance(eid, str) and eid in status_at:
                    pop = status_at.get(eid) != "live"
                elif isinstance(cnt := ev.get("count"), dict):
                    if cnt.get("kind") == "cohort_remainder":
                        pop = True
                    else:
                        nv = integral_int(cnt.get("n")) if cnt.get("kind") == "exact" else None
                        n_named = len({x for x in cnt.get("named_ids") or () if isinstance(x, str)}) if isinstance(cnt.get("named_ids"), list) else 0
                        if nv is not None and (proc, pid) in c_rem:
                            c_rem[(proc, pid)] -= max(0, nv - n_named)
                            pop = c_rem[(proc, pid)] <= 0
                        else:
                            pop = (proc, pid) in c_sig and _count_sig(cnt) == c_sig[(proc, pid)]
                else:
                    pop = True
                if pop:
                    for m in (standing, c_sig, c_rem):
                        m.pop((proc, pid), None)
            continue
        if et == "bidding_group_changed":
            if isinstance(gc := ev.get("group_change"), dict):
                f_ids = [x for x in gc.get("from_party_ids") or () if isinstance(x, str)]
                t_ids = [x for x in gc.get("to_party_ids") or () if isinstance(x, str)]
                refs = {standing[(proc, f)] for f in f_ids if (proc, f) in standing}
                for f in f_ids:
                    standing.pop((proc, f), None)
                if gc.get("action") != "split" and len(refs) == 1:
                    ref = next(iter(refs))
                    for t in t_ids:
                        standing[(proc, t)] = ref
                else:
                    for t in t_ids:
                        standing.pop((proc, t), None)
            continue
        if isinstance(pid, str) and et in {"nda_signed", "bid", "stage_admission"}:
            if isinstance(cnt := ev.get("count"), dict):
                if (proc, pid) not in c_sig:
                    c_sig[(proc, pid)] = _count_sig(cnt)
                    if cnt.get("kind") == "exact" and (nv := integral_int(cnt.get("n"))) is not None:
                        named = {x for x in cnt.get("named_ids") or () if isinstance(x, str)} if isinstance(cnt.get("named_ids"), list) else set()
                        c_rem[(proc, pid)] = max(0, nv - sum((proc, x) in seen for x in named))
            elif (proc, pid) not in seen and isinstance(fcs := ev.get("from_cohorts"), list) and len(fcs) == 1 and isinstance(fcs[0], str) and (proc, fcs[0]) in c_rem:
                c_rem[(proc, fcs[0])] = max(0, c_rem[(proc, fcs[0])] - 1)
            seen.add((proc, pid))

        signing = et == "merger_agreement_signed" and not ev.get("partial_signing")
        if not isinstance(eid, str) or not isinstance(pid, str) or (et not in BID_EVENT_TYPES and not signing):
            continue
        alt = ev.get("alternative_to")
        grp = alt_group.get(alt, eid) if isinstance(alt, str) else eid
        alt_group[eid] = grp
        if et == "other_scope_bid":
            continue
        key = (proc, pid)
        active = standing.get(key, ())
        sibs = tuple(r for r in active if alt_group[r] == grp)
        prev = resolved[sibs[0]]["previous_offer_ids"] if sibs else active
        terms = resolved[eid] = {
            "previous_offer_ids": prev, "parallel_to": sibs[0] if sibs else None,
            "root_offer_id": None, "effective_same_offer_as": None, **{k: ev.get(k) for k in fields},
        }
        if signing:
            if ev is agreement:
                if not terms["upfront"] and "agreed_upfront_price" in deal:
                    terms["upfront"] = {"kind": "point", "val": deal["agreed_upfront_price"]}
                if not terms["stock"] and "agreed_stock_pct" in deal:
                    terms["stock"] = {"kind": "exact", "pct": deal["agreed_stock_pct"]}
                if not terms["cvr"] and "agreed_cvr_max" in deal:
                    terms["cvr"] = {"max_value": deal["agreed_cvr_max"]}
            if not terms["upfront"] and len(prev) == 1:
                pr = resolved[prev[0]]
                if all(not terms[k] or terms[k] == pr[k] for k in ("stock", "cvr")) and (pr["upfront"] or {}).get("kind") == "point":
                    terms.update({k: pr[k] for k in fields})
            if terms["upfront"] and not terms["stock"]:
                terms["stock"] = {"kind": "not_stated"}
            standing[key] = (eid,)
            continue
        if isinstance(alt, str) and alt in resolved and not sibs:
            terms.update(error="fk.alternative_to", message=f"Alternative {alt!r} is no longer a standing offer.")
            continue
        explicit = ev.get("same_offer_as")
        if ev.get("reaffirms_prior") is True or isinstance(explicit, str):
            if isinstance(explicit, str):
                src = next((r for r in prev if r == explicit or resolved[r]["root_offer_id"] == explicit), None)
                if src is None:
                    terms.update(error="fk.same_offer_as", message=f"Offer {explicit!r} is no longer standing for {pid!r} in this spell.")
                    continue
            elif len(prev) > 1:
                terms.update(error="bid.reaffirms_ambiguous_alternative", message="Several offers stand. Specify same_offer_as.")
                continue
            elif not prev:
                terms.update(error="bid.reaffirms_without_standing_offer", message=f"No prior offer stands for {pid!r} in this spell.")
                continue
            else:
                src = prev[0]
            if ev.get("unpriced_basis") == "condition_only":
                terms["effective_same_offer_as"] = src
                continue
            pr = resolved[src]
            if mm := next((k for k in fields if k in ev and ev[k] != pr[k]), None):
                terms.update(error="bid.same_offer_mismatch", message=f"{mm} differs from the standing offer {src!r}.")
                continue
            terms.update(effective_same_offer_as=src, root_offer_id=pr["root_offer_id"] or src, **{k: pr[k] for k in fields})
        if ev.get("unpriced_basis") != "condition_only":
            standing[key] = (*sibs, eid)
    return resolved


# Draft 2020-12 JSON Schema builder (preserves canonical schema_sha256 byte-for-byte)
def _object(req, props, *, desc=None, **kw):
    schema = {"type": "object", "additionalProperties": False, "required": req}
    if desc:
        schema["description"] = desc
    return {**schema, "properties": props, **kw}


def _when(field, cond, then, *, otherwise=None):
    rule = {"if": {"properties": {field: cond}, "required": [field]}, "then": then}
    return {**rule, "else": otherwise} if otherwise is not None else rule


def _not_required(*fields):
    if len(fields) == 1:
        return {"not": {"required": [fields[0]]}}
    return {"not": {"anyOf": [{"required": [f]} for f in fields]}}


def _kind(kind, req, excl):
    matcher = {"const": kind} if isinstance(kind, str) else {"enum": kind}
    return _when("kind", matcher, {**({"required": req} if req else {}), **_not_required(*excl)})


def _choice(values, desc=None):
    return {"type": "string", "enum": list(values), **({"description": desc} if desc else {})}


def _pattern(pat, desc):
    return {"type": "string", "pattern": pat, "description": desc}


def _array(item, desc):
    return {"type": "array", "minItems": 1, "items": {"$ref": f"#/$defs/{item}"}, "description": desc}


def _nonempty_str(desc, **extra):
    return {"type": "string", "minLength": 1, "pattern": r"\S", "description": desc, **extra}


def _iso_date_ref(desc):
    return {"$ref": "#/$defs/isoDate", "description": desc}


def _true_flag(desc):
    return {"const": True, "description": desc}


def _id_array(pat, desc):
    return {
        "type": "array",
        "minItems": 1,
        "uniqueItems": True,
        "items": {"type": "string", "pattern": pat},
        "description": desc,
    }


def _str_array(desc, *, unique=False):
    return {**_array("nonEmptyString", desc), **({"uniqueItems": True} if unique else {})}


def _if_required(field, then):
    return {"if": {"required": [field]}, "then": then}


def _if_properties(props, then):
    return {"if": {"required": list(props), "properties": props}, "then": then}


def _event_constraints() -> list[dict[str, Any]]:
    target = PROCESS_MARKER_EVENT_TYPES | {
        "target_sale_decision",
        "round_opened",
        "deadline_set",
        "deadline_revised",
        "deadline",
        "sale_process_announced",
        "go_shop_changed",
        "merger_announced",
    }
    bidders = BID_EVENT_TYPES | EXIT_EVENT_TYPES | {
        "nda_signed",
        "stage_admission",
        "re_entered",
        "bidding_group_changed",
        "bidder_interest",
        "target_interest",
        "contact",
    }
    rules = [
        _if_properties({"event_type": {"enum": sorted(kinds)}}, {"properties": {"party_id": constraint}})
        for kinds, constraint in (
            (target, {"const": "target"}),
            (bidders, {"pattern": r"^[bc][1-9]\d*$"}),
            ({"activist"}, {"pattern": r"^act[1-9]\d*$"}),
            ({"bid_announced", "merger_agreement_signed"}, {"pattern": r"^b[1-9]\d*$"}),
            ({"exclusivity_changed", "differential_info"}, {"pattern": r"^(?:target|[bc][1-9]\d*)$"}),
        )
    ]
    for triggers, req in (
        (["first_final_request"], {"properties": {"finality": {"const": "announced_final"}}}),
        (["definitive_negotiation"], {"required": ["invited_ids"], "properties": {"finality": {"const": "inferred_final"}}}),
        (["competitive_outreach", "single_bidder_launch"], {"properties": {"round_num": {"const": 1}}}),
        (["inferred_opening"], {"required": ["inferred"]}),
    ):
        rules.append(_if_properties({"opening_trigger": {"enum": triggers}}, req))
    rules.append(
        _if_properties(
            {"finality": {"const": "inferred_final"}},
            {"properties": {"opening_trigger": {"const": "definitive_negotiation"}}},
        )
    )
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
            "schema_version": {"const": SCHEMA_VERSION, "description": f"Must equal {SCHEMA_VERSION!r}."},
            "deal": {"$ref": "#/$defs/deal"},
            "processes": _array("process", "Separate sale attempts (process_num consecutive 1..P)."),
            "parties": _array("party", "All non-target actors: bidders (b*), cohorts (c*), activists (act*)."),
            "events": _array("event", "Chronological event stream (array order = canonical # 1..N)."),
            "questions": {
                "type": "array",
                "items": {"$ref": "#/$defs/question"},
                "description": (
                    "Genuine unresolved ambiguities ([] if none; at most 5 substantive questions "
                    "plus an optional process question)."
                ),
            },
        },
        "$defs": {
            "nonEmptyString": {"type": "string", "minLength": 1, "pattern": r"\S"},
            "isoDate": {"type": "string", "pattern": ISO_DATE_PATTERN, "format": "date"},
            "dealAdviser": _object(sorted(DEAL_ADVISER_REQUIRED_FIELDS), {
                "name": _nonempty_str("Canonical name of the target/board/special-committee adviser."),
                "role": _choice(ADVISER_ROLES, "'financial' or 'legal'."),
                "engaged_date": _nonempty_str("Engagement date (YYYY-MM-DD or approximate date text)."),
                "note": _nonempty_str("Client/committee/prior-engagement detail if stated."),
            }),
            "deal": _object(sorted(DEAL_REQUIRED_FIELDS), {
                "slug": _nonempty_str("Optional deal slug.", pattern=SLUG_PATTERN),
                "target_name": _nonempty_str("Legal name of the target company."),
                "target_short_name": _nonempty_str("Short target name for display/prose (default 'Target')."),
                "acquirer_type_note": _nonempty_str("Optional extra context on acquirer type."),
                "agreed_consideration": _nonempty_str("Final agreed price and consideration. Keep earlier terms on their signing event."),
                "agreed_upfront_price": {"type": "number", "exclusiveMinimum": 0, "description": "Agreed guaranteed upfront per-share price if stated."},
                "agreed_stock_pct": {"type": "number", "minimum": 0, "maximum": 100, "description": "Agreed upfront stock percentage (0..100) if stated."},
                "agreed_cvr_max": {"type": "number", "exclusiveMinimum": 0, "description": "Agreed per-share CVR/earnout maximum if stated."},
                "advisers": _array("dealAdviser", "Target/board/special-committee financial and legal advisers."),
                "filing_type": _nonempty_str("SEC filing form, e.g. 'DEFM14A', 'SC TO-T', 'PREM14A', 'SC 14D-9'."),
                "filing_date": _iso_date_ref("Assigned SEC filing date (YYYY-MM-DD). Use the source metadata, never the agreement date."),
                "background_pages": _nonempty_str("Printed page span of Background section, e.g. '23-35'."),
                "earlier_approaches": _nonempty_str("Earlier approaches before Process 1; omit if none reported."),
                "non_whole_scope_note": _nonempty_str("What was bid for; required iff the deal has zero whole-company bids."),
                "currency": _pattern(CURRENCY_PATTERN, "ISO 4217 currency code; default 'USD' (omit when USD)."),
                "price_unit": _choice(PRICE_UNITS, "Unit of bid prices; default 'per_share' (omit when per_share)."),
                "price_unit_note": _nonempty_str("Clarification when price_unit is non-standard."),
                "account": _nonempty_str("4-6 plain-English sentences summarizing the sale process."),
            }),
            "process": _object(sorted(PROCESS_REQUIRED_FIELDS), {
                "id": _pattern(PROCESS_ID_PATTERN, "Unique process ID (p1, p2, ...)."),
                "process_num": {"type": "integer", "minimum": 1, "description": "Consecutive process number 1..P."},
                "restart_basis": _choice(RESTART_BASES, "Required iff process_num >= 2."),
                "last_acquirer_contact_date": _iso_date_ref("Required when restart_basis == 'lapse_inferred'."),
                "initiation_note": _nonempty_str("Optional factual context if initiation sequence is subtle."),
            }, allOf=[
                _when("process_num", {"minimum": 2}, {"required": ["restart_basis"]}),
                _when("process_num", {"const": 1}, _not_required("restart_basis", "last_acquirer_contact_date")),
                _when("restart_basis", {"const": "lapse_inferred"}, {"required": ["last_acquirer_contact_date"]}),
            ]),
            "party": _object(sorted(PARTY_REQUIRED_FIELDS), {
                "id": _pattern(PARTY_ID_PATTERN, "Unique party ID (b1 bidder, c1 cohort, act1 activist)."),
                "name": _nonempty_str("Canonical name (later resolved name if renamed; plural for cohorts)."),
                "role": _choice(PARTY_ROLES, "Actor role ('bidder', 'cohort', or 'activist')."),
                "bidder_type": _choice(BIDDER_TYPES, "Required iff role in {'bidder', 'cohort'}."),
                "scope_only_partial": _true_flag("Partial-only counterparty. Use only on other_scope_bid or a partial signing."),
                "aliases": _str_array("Earlier or alternate names for this canonical party.", unique=True),
                "ownership": _choice(OWNERSHIP_TYPES, "Public or private ownership if stated."),
                "non_us": _true_flag("Emit only when stated non-US."),
                "advisers": _str_array("Bidder's or activist's own advisers.", unique=True),
                "type_bound_note": _nonempty_str("For cohort with bidder_type=='unknown', e.g. 'at least 2 financial'."),
                "note": _nonempty_str("Concise factual descriptor."),
            }, allOf=[
                _when("role", {"enum": ["bidder", "cohort"]}, {"required": ["bidder_type"]}, otherwise=_not_required("bidder_type")),
                _if_required("scope_only_partial", {"properties": {"role": {"enum": ["bidder", "cohort"]}}}),
                _if_required(
                    "type_bound_note",
                    {"properties": {"role": {"const": "cohort"}, "bidder_type": {"const": "unknown"}}, "required": ["role", "bidder_type"]},
                ),
            ]),
            "count": _object(["kind"], {
                "kind": _choice(
                    COUNT_KINDS,
                    "Count precision kind; use 'cohort_remainder' on cohort exits to close all remaining members "
                    "of an imprecise or partially-emerged cohort.",
                ),
                **{k: {"type": "integer", "minimum": 1} for k in ("n", "lo", "hi")},
                "named_ids": _id_array(
                    PARTY_ID_PATTERN,
                    "All separately-tracked named bidders included inside this gross cohort count (regardless of timing).",
                ),
                "raw_phrase": _nonempty_str("Exact count phrase from filing, e.g. '10 to 12 parties'."),
            }, allOf=[
                _kind(sorted(COUNT_N_KINDS), ["n"], ["lo", "hi"]),
                _kind("range", ["lo", "hi"], ["n"]),
                _kind(["several", "some", "unknown", "cohort_remainder"], [], ["n", "lo", "hi"]),
            ], desc="Cohort count object (cohorts only; forbidden on single bidders and target)."),
            "upfront": _object(["kind"], {
                "kind": _choice(UPFRONT_KINDS, "Price precision: 'point', 'range', 'lower_bound' (at least), or 'upper_bound' (at most)."),
                **{k: {"type": "number", "exclusiveMinimum": 0} for k in ("val", "lo", "hi")},
            }, allOf=[
                _kind("point", ["val"], ["lo", "hi"]),
                _kind("range", ["lo", "hi"], ["val"]),
                _kind("lower_bound", ["lo"], ["val", "hi"]),
                _kind("upper_bound", ["hi"], ["val", "lo"]),
            ], desc="Strictly guaranteed upfront per-share value (never add CVRs/earnouts)."),
            "otherScope": _object(["scope", "consideration"], {
                "scope": _nonempty_str("Asset, segment, minority stake, or unresolved scope bid for."),
                "consideration": _nonempty_str("Reported consideration amount and units."),
            }),
            "stock": _object(["kind"], {
                "kind": _choice(STOCK_KINDS, "Upfront stock share form: 'exact' (0 for all cash), 'range', 'part_unquantified', 'not_stated', or 'varies'."),
                **{k: {"type": "number", "minimum": 0, "maximum": 100, "multipleOf": 0.1} for k in ("pct", "lo", "hi")},
            }, allOf=[
                _kind("exact", ["pct"], ["lo", "hi"]),
                _kind("range", ["lo", "hi"], ["pct"]),
                _kind(["part_unquantified", "not_stated", "varies"], [], ["pct", "lo", "hi"]),
            ], desc="Upfront stock share strictly from upfront consideration (excludes CVRs)."),
            "cvr": _object(["terms"], {
                "max_value": {"type": "number", "exclusiveMinimum": 0, "description": "Stated maximum per-share contingent payout."},
                "unquantified": _true_flag("Set true when no per-share CVR maximum is stated."),
                "terms": _nonempty_str("Brief factual description of contingent payout terms."),
                "cohort_partial": _true_flag("Cohort-only: only some cohort members included a CVR/earnout."),
            }, oneOf=[
                {"required": ["max_value"], **_not_required("unquantified")},
                {"required": ["unquantified"], **_not_required("max_value")},
            ], desc="Contingent CVR/earnout/milestone payment separate from upfront price."),
            "conditions": _object(list(CONDITION_ENUM_FIELDS), {
                "due_diligence": _choice(DUE_DILIGENCE_VALUES, "'not_begun'; 'incomplete' (substantive work remains); 'confirmatory' (only confirmatory or limited work remains); 'complete'; 'not_stated' (this communication is silent); or 'varies'."),
                "diligence_until": _iso_date_ref("Last day of a stated diligence period, only when fixed by the filing. Never assume a two-week end date."),
                "financing": _choice(FINANCING_VALUES, "'not_needed' (cash on hand, existing facilities or all stock); 'committed' (signed commitments, a parent or a sponsor cover it, or the offer has no financing condition); 'contingent' (not arranged); 'not_stated' (this communication is silent); or 'varies'."),
                "regulatory": _choice(REGULATORY_VALUES, "Regulatory or antitrust hurdle: 'no_concern', 'concern', 'not_stated', or 'varies'."),
                "exclusivity": _choice(EXCLUSIVITY_VALUES, "Exclusivity demand with the offer: 'required' (condition of bid), 'requested', 'not_stated', or 'varies'."),
                "antitrust": _true_flag("Set true only when regulatory=='concern' involves antitrust/HSR/DOJ/FTC."),
                "third_party_condition": _true_flag("Set true for a signing or closing condition the target or a third party must meet."),
                "diligence_2wk_plus": _true_flag("Set true only when >=2 weeks is tied to remaining non-confirmatory diligence."),
                "reprice_or_walkaway": _true_flag("Set true only for the bidder's own express right to reprice or withdraw."),
                "docs_only_remaining": _true_flag("Set true when only documentation remains."),
                "cohort_conditions_vary": _true_flag("Cohort-only: overall condition levels differ. A difference in one term alone does not establish this."),
            }, allOf=[
                _if_required("antitrust", {"properties": {"regulatory": {"const": "concern"}}}),
                {
                    "if": {"anyOf": [{"required": [k]} for k in ("diligence_2wk_plus", "diligence_until")]},
                    "then": {"properties": {"due_diligence": {"enum": ["not_begun", "incomplete"]}}},
                },
                _if_required(
                    "docs_only_remaining",
                    {
                        "properties": {
                            "due_diligence": {"enum": ["complete", "not_stated"]},
                            "financing": {"not": {"const": "contingent"}},
                        },
                        **_not_required("reprice_or_walkaway"),
                    },
                ),
            ], desc="Observable condition primitives at communication (downstream code derives summary Conditions)."),
            "groupChange": _object(["action", "from_party_ids", "to_party_ids"], {
                "action": _choice(GROUP_CHANGE_ACTIONS, "Regrouping type: 'merge', 'split', 'member_joined_nonbidder', 'member_left', or 'rename'."),
                "from_party_ids": _id_array(PARTY_ID_PATTERN, "Independent party ID(s) before group change."),
                "to_party_ids": _id_array(
                    PARTY_ID_PATTERN,
                    "Resulting party ID(s) after group change; event.party_id must equal to_party_ids[0].",
                ),
            }),
            "event": _object(sorted(EVENT_CORE_REQUIRED_FIELDS), {
                "id": _pattern(EVENT_ID_PATTERN, "Unique event ID (e1, e2, ...)."),
                "process_id": _pattern(PROCESS_ID_PATTERN, "FK to processes.id."),
                "round_id": _pattern(
                    ROUND_ID_PATTERN,
                    "Deal-unique round identifier (r1, r2, ...; never reuse across processes); mutually exclusive with stage.",
                ),
                "stage": _choice(EVENT_STAGES, "'pre' (before round 1) or 'post' (post-signing); mutually exclusive with round_id."),
                "date": _iso_date_ref("Exact-day shorthand (omit when/date_from/date_to)."),
                "when": _nonempty_str("Imprecise/ranged timing expression from filing (omit when exact 'date' is used)."),
                "date_from": _iso_date_ref("Lower calendar bound for imprecise/ranged event."),
                "date_to": _iso_date_ref("Upper calendar bound for imprecise/ranged event."),
                "party_id": _pattern(EVENT_PARTY_ID_PATTERN, "FK to parties.id or reserved literal 'target'."),
                "event_type": _choice(EVENT_TYPES, "Event category. The guide sets the boundaries."),
                "inferred": _true_flag("The filing does not report this event, but its own facts require it: an exact-arithmetic residual exit, a round opening or a restart."),
                "quote": _nonempty_str("Exact contiguous verbatim substring from filing (1-30 words)."),
                "page": _nonempty_str("Printed page number/reference for quote."),
                "also_pages": _str_array("Secondary supporting printed pages."),
                "note": _nonempty_str("Optional concise factual note (on round_opened, summarizes how the round opened and any stated admitted count)."),
                "count": {"$ref": "#/$defs/count"},
                "from_cohorts": _id_array(COHORT_ID_PATTERN, "Cohort party ID(s) (c*) this bidder, exit, group change, or subset cohort draws from."),
                "outside_cohorts": _true_flag("Single bidder entered outside all open cohorts (mutually exclusive with from_cohorts)."),
                "round_num": {"type": "integer", "minimum": 1, "description": "round_opened only: consecutive round number 1..R_p within process_id."},
                "opening_trigger": _choice(ROUND_OPENING_TRIGGERS, "round_opened only: observable target action opening the round."),
                "finality": _choice(FINALITIES, "round_opened only: substantive finality of the round."),
                "invited_ids": _id_array(
                    PARTY_ID_PATTERN,
                    "Complete opening roster or bidders selected for definitive negotiation. "
                    "Omission alone establishes no explicit exclusion. Record first or renewed admission with stage_admission.",
                ),
                "excluded_ids": _id_array(PARTY_ID_PATTERN, "Parties the target explicitly excluded at the opening."),
                "reaffirms_prior": _true_flag("Confirm a standing offer in this spell, inheriting price, stock and contingent consideration."),
                "same_offer_as": _pattern(
                    EVENT_ID_PATTERN,
                    "Identify the standing offer being reaffirmed or the one alternative affected by a condition_only amendment. "
                    "Omit for changes to all alternatives.",
                ),
                "alternative_to": _pattern(EVENT_ID_PATTERN, "FK to simultaneous alternative bid event."),
                "upfront": {"$ref": "#/$defs/upfront"},
                "unpriced_basis": _choice(UNPRICED_BASES, "Why per-share upfront price is absent: 'undisclosed', 'imprecise_words', 'aggregate_value', 'exchange_ratio', 'unsplittable_package', or 'condition_only' (stock is then 'not_stated' unless the mix is restated)."),
                "other_scope": {"$ref": "#/$defs/otherScope"},
                "stock": {"$ref": "#/$defs/stock"},
                "cvr": {"$ref": "#/$defs/cvr"},
                "has_agreement_markup": _true_flag(
                    "This communication delivers the bidder's draft or marked-up agreement, with an offer or as confirmation of its standing offer."
                ),
                "uninvited": _true_flag(
                    "Nobody asked this bidder for the offer. A late answer to a request is not uninvited. Give its request_id."
                ),
                "markup_withdrawn": _true_flag("Bidder withdrew/rescinded prior agreement markup."),
                "mixed_cohort_formality": _true_flag("Cohort only. Members differ in the commitment cues that establish formality."),
                "conditions": {"$ref": "#/$defs/conditions"},
                "reused_nda": _true_flag("nda_signed only: expressly reused earlier NDA."),
                "due_date": _iso_date_ref("deadline_set/deadline_revised only: exact bid due date."),
                "due_date_text": _nonempty_str("deadline_set/deadline_revised only: imprecise due date text."),
                "prior_due_date": _iso_date_ref("deadline_revised: previous exact due date for this request."),
                "request_id": _pattern(
                    EVENT_ID_PATTERN,
                    "Original deadline_set ID for a revision, deadline or bid. On stage_admission, link a later delivery of that request to this party. "
                    "A late response can answer an earlier round without admission to the open round.",
                ),
                "deadline_outcome": _choice(DEADLINE_OUTCOMES, "Target action at deadline: 'enforced', 'extended', 'extended_late_bid', 'passed_without_action', or 'unclear'."),
                "last_late_bid_date": _iso_date_ref("deadline only when deadline_outcome=='extended_late_bid'."),
                "exit_reason": _choice(
                    EXIT_REASONS,
                    "The reason the filing gives, else 'not_stated'. The two earlier_offer values compare the departing bidder's valuation with its own earlier offer. "
                    "'would_not_improve' is a bidder the target excluded after it declined to raise.",
                ),
                "inferred_basis": _choice(INFERRED_BASES, "Basis for an inferred exit."),
                "scope_pivot_partial": _true_flag("withdrew only: whole-company entrant pivoted to partial offer."),
                "group_change": {"$ref": "#/$defs/groupChange"},
                "activist_stance": _choice(ACTIVIST_STANCES, "Activist posture before sale start: 'demands_sale' (explicit sale demand) or 'sale_one_option' (broader strategic-options suggestion)."),
                "exclusivity_action": _choice(EXCLUSIVITY_ACTIONS, "Exclusivity step: 'requested', 'granted', 'extended', 'ended', or 'refused'."),
                "exclusivity_days": {"type": "integer", "minimum": 1, "description": "Stated exclusivity duration in calendar days (integer >= 1)."},
                "info_kind": _choice(INFO_KINDS, "Differential information step: 'data_room', 'management_presentation', 'projections_selective', 'projections_revised', 'projections_withheld', 'late_catchup', or 'other'."),
                "recipient_party_ids": {
                    **_id_array(
                        PARTY_ID_PATTERN,
                        "Information or bid request recipients. Omit for all eligible bidders on a new request or unchanged recipients on a revision. "
                        "Use [] for unknown bid request recipients.",
                    ),
                    "minItems": 0,
                },
                "excluded_party_ids": _id_array(PARTY_ID_PATTERN, "differential_info: live parties excluded."),
                "material_kind": _choice(
                    MATERIAL_KINDS,
                    "Use under the bidder for board/committee offer consideration without reply ('offer_review'), target price feedback ('price_feedback'), "
                    "target counter-terms ('target_requirement'), preferred-bidder status ('preferred_bidder'), denied access ('admission_refused'), "
                    "bidder response ('bidder_response'), process request ('process_request'), or exit valuation remark ('valuation_remark'). "
                    "Review alone confers no admission.",
                ),
                "partial_signing": _true_flag("merger_agreement_signed only: emit true for non-whole-company signing (omit for whole-company signing)."),
            }, allOf=[
                {"oneOf": [{"required": ["round_id"], **_not_required("stage")}, {"required": ["stage"], **_not_required("round_id")}]},
                {"oneOf": [{"required": ["date"], **_not_required("when", "date_from", "date_to")}, {"required": ["when"], **_not_required("date")}]},
                _if_required("inferred", {"properties": {"event_type": {"enum": sorted(INFERRED_EVENT_TYPES)}}}),
                _if_required("inferred_basis", {"required": ["inferred"]}),
                {
                    "if": {"required": ["inferred"], "properties": {"event_type": {"const": "withdrew"}}},
                    "then": {
                        "required": ["note"],
                        "properties": {
                            "exit_reason": {"const": "not_stated"},
                            "count": {"properties": {"kind": {"const": "exact"}}},
                        },
                    },
                },
                {
                    "if": {"required": ["inferred"], "properties": {"event_type": {"enum": ["dropped_by_target", "not_selected_at_signing"]}}},
                    "then": {"required": ["inferred_basis"], "properties": {"exit_reason": {"not": {"const": "not_stated"}}}},
                },
                _when("event_type", {"const": "round_opened"}, {"required": ["round_id", "round_num", "opening_trigger", "finality"]}),
                *_event_constraints(),
                _when("event_type", {"const": "merger_agreement_signed"}, {
                    "if": {"required": ["partial_signing"]},
                    "then": _not_required("upfront", "stock", "cvr"),
                    "else": {"properties": {"upfront": {"properties": {"kind": {"const": "point"}}}}},
                }),
                _when("event_type", {"const": "bid"}, {
                    "required": ["conditions"],
                    "if": {"required": ["reaffirms_prior"]},
                    "then": _not_required("upfront", "stock", "cvr", "unpriced_basis"),
                    "else": {"required": ["stock"], "oneOf": [{"required": ["upfront"]}, {"required": ["unpriced_basis"]}]},
                }),
                _if_required(
                    "same_offer_as",
                    {"anyOf": [{"required": ["reaffirms_prior"]}, {"required": ["unpriced_basis"], "properties": {"unpriced_basis": {"const": "condition_only"}}}]},
                ),
                _if_required("markup_withdrawn", _not_required("has_agreement_markup")),
                _when(
                    "event_type",
                    {"const": "other_scope_bid"},
                    {"required": ["other_scope", "stock", "conditions"], **_not_required("reaffirms_prior", "same_offer_as", "upfront", "unpriced_basis")},
                ),
                _when(
                    "event_type",
                    {"enum": ["deadline_set", "deadline_revised"]},
                    {"oneOf": [{"required": ["due_date"], **_not_required("due_date_text")}, {"required": ["due_date_text"], **_not_required("due_date")}]},
                ),
                _when("event_type", {"const": "deadline"}, {"required": ["deadline_outcome"]}),
                _when("event_type", {"enum": sorted(EXIT_EVENT_TYPES)}, {"required": ["exit_reason"]}),
                _when("event_type", {"const": "bidding_group_changed"}, {"required": ["group_change"]}),
                _when("event_type", {"const": "activist"}, {"required": ["activist_stance"]}),
                _when("event_type", {"const": "exclusivity_changed"}, {"required": ["exclusivity_action"]}),
                {
                    "if": {
                        "properties": {"event_type": {"const": "exclusivity_changed"}, "exclusivity_action": {"enum": ["granted", "extended"]}},
                        "required": ["event_type", "exclusivity_action"],
                    },
                    "then": {"properties": {"party_id": {"not": {"const": "target"}}}},
                },
                _when(
                    "event_type",
                    {"const": "differential_info"},
                    {"required": ["info_kind", "recipient_party_ids"], "properties": {"recipient_party_ids": {"minItems": 1}}},
                ),
                _when("event_type", {"const": "other_material_event"}, {"required": ["material_kind"]}),
                _if_required("from_cohorts", {"properties": {"event_type": {"enum": sorted(COHORT_LINK_EVENT_TYPES)}}, **_not_required("outside_cohorts")}),
                _if_required("outside_cohorts", {"properties": {"event_type": {"enum": sorted(OUTSIDE_COHORTS_EVENT_TYPES)}}, **_not_required("from_cohorts")}),
            ]),
            "question": _object(sorted(QUESTION_REQUIRED_FIELDS), {
                "id": _pattern(QUESTION_ID_PATTERN, "Unique question ID (q1, q2, ...)."),
                "kind": _choice(QUESTION_KINDS, "'substantive' (at most 5) or 'process'."),
                "question": _nonempty_str("Concise unresolved economic/coding question."),
                "recommended_answer": _nonempty_str("Recommended coding choice."),
                "rationale": _nonempty_str("Why, grounded in the filing text."),
                "pages": _str_array("Printed page reference(s) supporting the question."),
                "event_ids": _id_array(EVENT_ID_PATTERN, "Affected event IDs."),
                "omitted_source_ref": _nonempty_str("Optional reference to an omitted source event."),
                "impact": _nonempty_str("What changes econometrically if answered differently."),
            }),
        },
    }


def _sparse_flags(defs, polarity):
    return frozenset(f for n in defs.values() for f, r in n.get("properties", {}).items() if r.get("const") is polarity)


_definitions = build_json_schema()["$defs"]
DEAL_FIELDS = frozenset(_definitions["deal"]["properties"])
TRUE_ONLY_FLAGS = _sparse_flags(_definitions, True)
FALSE_ONLY_FLAGS = _sparse_flags(_definitions, False)


def render_schema_json() -> str:
    return json.dumps(build_json_schema(), indent=2, ensure_ascii=False) + "\n"


@cache
def schema_sha256() -> str:
    return hashlib.sha256(render_schema_json().encode("utf-8")).hexdigest()


def write_schema_file(out_path: Path | str, *, repo_root: Path | None = None) -> Path:
    target = ensure_safe_output_path(out_path, option="--out", repo_root=repo_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_schema_json(), encoding="utf-8", newline="\n")
    return target
