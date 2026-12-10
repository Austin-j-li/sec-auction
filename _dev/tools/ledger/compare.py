#!/usr/bin/env python3
"""Format-neutral Layer 3 cross-arm and Alex ground-truth evaluator for End Result C.

Compares extraction arms strictly on derived Layer 3 econometric objects (zero format
penalty for Excel layout, note prefixes, or prose):
- JSON arms (``ledger-json-v1``) via ``ledger.derive.derive_file`` and ``ledger.validate``
- Excel arms (Version 1 ``.xlsx``) via ``derive_analysis.derive(derive_analysis.load(...))``
- Pre-derived Layer 3 CSV directories (from ``derive_analysis.py`` or ``ledger/store.py``)

Reports Familiar and Unseen deal cohorts separately, evaluates Tier 1 Hard Safety Gates
and Tier 2 Go / Refine / Revert thresholds (Section 7.3), checks the mandatory 2-deal
Arm B de-confounding spot-check trigger, integrates Alex ground-truth comparison
(including ``T1_T2``) via ``compare_alex.py``, and emits blinded filing adjudication
tables (``"Model X"`` vs. ``"Model Y"``) with a separate ``blind_key.json``.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import contextlib
import csv
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys
import tempfile
from typing import Any, Iterable

TOOLS_DIR = Path(__file__).resolve().parents[1]
PROJECT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_lean  # noqa: E402
import compare_alex  # noqa: E402
import derive_analysis  # noqa: E402
import review_list  # noqa: E402
import schema as excel_schema  # noqa: E402
from ledger import derive as ledger_derive  # noqa: E402
from ledger import project as ledger_project  # noqa: E402
from ledger import spec as ledger_spec  # noqa: E402
from ledger import validate as ledger_validate  # noqa: E402


COMPARE_SCHEMA_VERSION = "arm-comparison-v1"
DEFAULT_SEED = 20261209
DEFAULT_PRICE_TOL = 0.005
DEFAULT_DATE_WINDOW_DAYS = 14
QUOTE_MATCH_GATE_THRESHOLD = 0.99

FORBIDDEN_OUT = ("extraction", "raw_filing", "ref")
PROTECTED_FILES = ("SEC_Deal_Ledger_Extraction_Instruction.md",)
COHORT_ORDER = ("familiar", "unseen", "backup", "other", "overall")
FORMALITY_READINGS = ledger_derive.FORMALITY_READINGS
FINAL_LABELS = frozenset({"Announced as final", "Inferred final", "announced_final", "inferred_final"})

_CORP_TAIL_RE = re.compile(
    r"(?:,?\s+\b(?:inc|incorporated|corp|corporation|co|company|ltd|limited|llc|l\.l\.c|"
    r"lp|l\.p|llp|plc|s\.a|n\.v|ag|gmbh|holdings?|group)\.?)+$",
    re.IGNORECASE,
)
_PAREN_TOKEN_RE = re.compile(r"\(([^()]{2,25})\)")
_VAGUE_COUNT_PHRASE_RE = re.compile(
    r"\b(?:nearly|approximately|approx\.?|about|around|several|some|more\s+than|over|"
    r"at\s+least|fewer\s+than|less\s+than|at\s+most|up\s+to|between\s+\d+\s+and\s+\d+|"
    r"\d+\s*(?:[-\u2013\u2014]|to)\s*\d+)\b",
    re.IGNORECASE,
)
_DOLLAR_PRICE_RE = re.compile(r"\$\s*\d+(?:\.\d+)?")
_EXPIRY_ONLY_RE = re.compile(
    r"\b(?:expir(?:es?|ed|ing|ation)|valid\s+(?:until|through)|good\s+(?:until|through))\b",
    re.IGNORECASE,
)
_WALKAWAY_CUE_RE = re.compile(
    r"\b(?:walk\s*away|reprice|re-price|adjust\s+price|not\s+proceed|terminate|condition(?:ed)?\s+on)\b",
    re.IGNORECASE,
)
_REG_ONLY_H3_RE = re.compile(
    r"\bH3\s*:\s*[^.;]*(?:regulatory|antitrust|hsr|ftc|doj)\b",
    re.IGNORECASE,
)
_QUOTE_ERROR_CODES = frozenset({
    "quote.not_contiguous_in_filing",
    "quote.empty",
    "quote.missing",
    "quote.format",
})
_PARTIAL_LEAKAGE_FLAG_CODES = frozenset({
    "scope.partial_only_unclosed",
    "scope.partial_only_uncertain",
})


class CompareError(ValueError):
    """Raised when comparison inputs or output paths violate evaluator contracts."""


# ---------------------------------------------------------------------------
# File & safety utilities (strict LF, FORBIDDEN_OUT guards)
# ---------------------------------------------------------------------------
def ensure_safe_out_dir(out_dir: Path | str, option: str = "out_dir") -> Path:
    """Refuse writing inside extraction/, raw_filing/, ref/, or over protected root files."""
    resolved = Path(out_dir).resolve()
    for folder in FORBIDDEN_OUT:
        guarded = (PROJECT / folder).resolve()
        if resolved == guarded or guarded in resolved.parents:
            raise CompareError(f"{option} must never point inside {guarded}: {resolved}")
    for fname in PROTECTED_FILES:
        protected = (PROJECT / fname).resolve()
        if resolved == protected or protected in resolved.parents:
            raise CompareError(f"{option} must never target protected file {protected}: {resolved}")
    return resolved


def _write_text_lf(path: Path, content: str) -> Path:
    ensure_safe_out_dir(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalized)
    return path


def _write_json_lf(path: Path, payload: Any) -> Path:
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return _write_text_lf(path, text)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Pure scalar & canonical normalization helpers
# ---------------------------------------------------------------------------
def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    s = str(value).strip()
    if not s or s.upper() == "NA":
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    s = str(value).strip()
    if not s or s.upper() == "NA":
        return None
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if math.isfinite(f) and f.is_integer() else None


def _parse_date(value: Any) -> dt.date | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    s = str(value).strip()
    if not s or s.upper() == "NA":
        return None
    with contextlib.suppress(ValueError):
        return dt.date.fromisoformat(s[:10])
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        with contextlib.suppress(ValueError):
            return dt.datetime.strptime(s, fmt).date()
    return None


def _iso_date_str(value: Any) -> str:
    d = _parse_date(value)
    return d.isoformat() if d is not None else ""


def _strip_corp_suffix(unit_str: str) -> str:
    cleaned = _CORP_TAIL_RE.sub("", unit_str).strip(" .,;:-")
    return cleaned if cleaned else unit_str


def _extract_unit_keys(
    *,
    unit: Any = None,
    who: Any = None,
    aliases: Iterable[str] | str | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Return ``(primary_unit, all_canonical_unit_keys)`` for format-neutral bidder matching."""
    raw_who = excel_schema.text(who)
    raw_unit = excel_schema.unit_key(unit) if not excel_schema.is_blank(unit) else excel_schema.unit_key(raw_who)
    primary = raw_unit or excel_schema.unit_key(raw_who)
    keys: set[str] = set()
    if primary:
        keys.add(primary)
        stripped = _strip_corp_suffix(primary)
        if stripped:
            keys.add(stripped)
        if "/" in primary:
            parts = [p.strip() for p in primary.split("/") if p.strip()]
            prefix = parts[0].rsplit(" ", 1)[0] + " " if parts and " " in parts[0] else ""
            for p in parts:
                expanded = (prefix + p) if (len(p) <= 2 and prefix) else p
                keys.add(expanded)
                s_exp = _strip_corp_suffix(expanded)
                if s_exp:
                    keys.add(s_exp)
    if raw_who:
        uk_who = excel_schema.unit_key(raw_who)
        if uk_who:
            keys.add(uk_who)
            s_who = _strip_corp_suffix(uk_who)
            if s_who:
                keys.add(s_who)
        for token in _PAREN_TOKEN_RE.findall(raw_who):
            tok_u = excel_schema.unit_key(token)
            if tok_u and len(tok_u) >= 2 and tok_u not in {"inc", "llc", "ltd", "corp", "plc", "target", "acquirer"}:
                keys.add(tok_u)
    if aliases:
        alias_items = (
            [a.strip() for a in re.split(r"[;,]", aliases) if a.strip()]
            if isinstance(aliases, str)
            else [str(a).strip() for a in aliases if str(a).strip()]
        )
        for item in alias_items:
            au = excel_schema.unit_key(item)
            if au:
                keys.add(au)
                s_au = _strip_corp_suffix(au)
                if s_au:
                    keys.add(s_au)
    return primary, tuple(sorted(k for k in keys if k))


def _normalize_buyer_type(value: Any) -> str:
    raw = excel_schema.text(value)
    if not raw:
        return ""
    folded = raw.casefold()
    for prefix, canonical in (
        ("strategic", "Strategic"),
        ("financial", "Financial"),
        ("mixed", "Mixed"),
        ("unknown", "Unknown"),
    ):
        if folded == prefix or (folded.startswith(prefix) and not raw[len(prefix)].isalnum()):
            return canonical
    return raw


def _normalize_formality_reading(value: Any) -> str:
    folded = excel_schema.text(value).casefold()
    if folded == "formal":
        return "Formal"
    if folded in ("informal", "informsl"):
        return "Informal"
    return ""


def _normalize_conditions(value: Any) -> str:
    folded = excel_schema.text(value).casefold()
    return {
        "none": "None",
        "light": "Light",
        "heavy": "Heavy",
        "unclear": "Unclear",
    }.get(folded, "")


def _normalize_deadline_class(value: Any) -> str:
    folded = excel_schema.text(value).casefold().replace("-", "_").replace(" ", "_")
    folded = re.sub(r"_+", "_", folded).strip("_")
    if folded in ("hard", "enforced"):
        return "hard"
    if folded in ("extended", "extended_late_bid", "passed_without_action"):
        return "extended"
    if folded in ("missing", "unclear", "unmapped"):
        return "missing"
    if folded in ("no_deadline", "no_deadline_stated", "none", "none_stated"):
        return "no_deadline"
    if folded in ("not_reached", "blank", "(blank)", "superseded", "future_at_filing"):
        return "not_reached"
    return folded or "not_reached"


def _normalize_initiation(value: Any) -> str:
    folded = excel_schema.text(value).casefold()
    return {
        "target": "target-led",
        "target-led": "target-led",
        "bidder": "bidder-led",
        "bidder-led": "bidder-led",
        "mixed": "mixed",
        "activist": "activist-influenced",
        "activist-influenced": "activist-influenced",
    }.get(folded, "")


def _normalize_stock_canonical(
    stock_pct: Any,
    stock_kind: Any,
    stock_lo: Any,
    stock_hi: Any,
    note: Any = "",
) -> tuple[str, float | None, float | None]:
    lo = _to_float(stock_lo)
    hi = _to_float(stock_hi)
    pct_num = _to_float(stock_pct)
    kind_raw = excel_schema.text(stock_kind).casefold()
    pct_raw = excel_schema.text(stock_pct).casefold()

    if pct_num is not None:
        return ("exact", round(pct_num, 4), round(pct_num, 4))
    if kind_raw == "exact" and lo is not None:
        return ("exact", round(lo, 4), round(hi if hi is not None else lo, 4))
    if lo is not None and hi is not None and ("range" in kind_raw or pct_raw == "part stock"):
        return ("range", round(lo, 4), round(hi, 4))
    if pct_raw == "part stock" or kind_raw in ("part_unquantified", "part stock", "range"):
        _, n_lo, n_hi = derive_analysis.stock_bounds("Part stock", note)
        if n_lo is not None and n_hi is not None:
            return ("range", round(n_lo, 4), round(n_hi, 4))
        return ("part_unquantified", None, None)
    if pct_raw == "varies" or kind_raw == "varies":
        return ("varies", None, None)
    return ("not_stated", None, None)


def _stocks_agree(
    a: tuple[str, float | None, float | None],
    b: tuple[str, float | None, float | None],
    *,
    pct_tol: float = 0.5,
) -> bool:
    if a[0] != b[0]:
        return False
    if a[0] in ("exact", "range"):
        if a[1] is None or b[1] is None or a[2] is None or b[2] is None:
            return a[1:] == b[1:]
        return abs(a[1] - b[1]) <= pct_tol + 1e-9 and abs(a[2] - b[2]) <= pct_tol + 1e-9
    return True


def _split_quote_and_page(quote: Any, page: Any = None, combined: Any = None) -> tuple[str, str]:
    q_txt = excel_schema.text(quote)
    p_txt = excel_schema.text(page)
    if q_txt:
        return q_txt, p_txt
    raw_comb = excel_schema.text(combined)
    if not raw_comb:
        return "", p_txt
    parsed = check_lean.parse_quote_and_page(raw_comb)
    if parsed is not None:
        return parsed[0], parsed[1]
    return check_lean.strip_outer_quotes(raw_comb), p_txt


def _is_cohort_record(row: dict[str, Any]) -> bool:
    if isinstance(row.get("is_cohort"), bool):
        return row["is_cohort"]
    role = excel_schema.text(row.get("party_role") or row.get("role")).casefold()
    if role == "cohort":
        return True
    if role == "bidder":
        return False
    c_lo = _to_int(row.get("count_lo"))
    c_hi = _to_int(row.get("count_hi"))
    cnt = _to_int(row.get("count"))
    if cnt is not None:
        return cnt > 1
    if c_lo is not None and c_lo > 1:
        return True
    if c_hi is not None and c_hi > 1:
        return True
    if c_lo is not None and c_hi is None and excel_schema.text(row.get("count_kind")) not in ("", "exact"):
        return True
    return bool(excel_schema.COHORT_WHO_RE.search(excel_schema.text(row.get("who") or row.get("Who"))))


# ---------------------------------------------------------------------------
# Required Pure Helper 1: cohens_kappa
# ---------------------------------------------------------------------------
def cohens_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Compute exact Cohen's kappa over ``(left_label, right_label)`` pairs.

    - Returns ``None`` when ``pairs`` is empty.
    - Handles the degenerate 1-class unanimous case (``1 - p_e == 0`` with ``p_o == 1``)
      cleanly by returning ``1.0`` instead of dividing by zero or returning ``NaN``.
    """
    items = [(str(a), str(b)) for a, b in pairs]
    n = len(items)
    if n == 0:
        return None
    observed = sum(1 for a, b in items if a == b) / n
    left_counts = Counter(a for a, _ in items)
    right_counts = Counter(b for _, b in items)
    categories = set(left_counts) | set(right_counts)
    expected = sum((left_counts[c] / n) * (right_counts[c] / n) for c in categories)
    denom = 1.0 - expected
    if abs(denom) <= 1e-12:
        return 1.0 if observed >= 1.0 - 1e-12 else 0.0
    return round((observed - expected) / denom, 6)


# ---------------------------------------------------------------------------
# Required Pure Helper 2: match_bids
# ---------------------------------------------------------------------------
def _bid_unit_match_tier(left_bid: dict[str, Any], right_bid: dict[str, Any]) -> tuple[int, str]:
    """Return ``(tier, canonical_unit_label)``: 2=exact/alias match, 1=cohort/substring match, 0=none."""
    if isinstance(left_bid.get("unit_aliases"), (set, frozenset, list, tuple)) and left_bid.get("unit_aliases"):
        l_primary, l_keys = str(left_bid.get("unit") or ""), frozenset(left_bid["unit_aliases"])
    else:
        u_p, u_t = _extract_unit_keys(
            unit=left_bid.get("unit"),
            who=left_bid.get("who") or left_bid.get("party_name") or left_bid.get("name"),
            aliases=left_bid.get("aliases"),
        )
        l_primary, l_keys = u_p, frozenset(u_t)

    if isinstance(right_bid.get("unit_aliases"), (set, frozenset, list, tuple)) and right_bid.get("unit_aliases"):
        r_primary, r_keys = str(right_bid.get("unit") or ""), frozenset(right_bid["unit_aliases"])
    else:
        u_p, u_t = _extract_unit_keys(
            unit=right_bid.get("unit"),
            who=right_bid.get("who") or right_bid.get("party_name") or right_bid.get("name"),
            aliases=right_bid.get("aliases"),
        )
        r_primary, r_keys = u_p, frozenset(u_t)
    if not l_primary and l_keys:
        l_primary = sorted(l_keys)[0]
    if not r_primary and r_keys:
        r_primary = sorted(r_keys)[0]

    shared = l_keys & r_keys
    if shared:
        label = l_primary if l_primary in shared else sorted(shared)[0]
        return 2, label

    # Check multi-character word-bounded containment (e.g. "acme" in "acme holdings international")
    # Never match distinct single-letter designators like "party a" vs "party b".
    for lk in l_keys:
        if len(lk) < 4 or re.fullmatch(r"(?:party|bidder|company|sponsor|firm|buyer|group)\s+\w{1,2}", lk):
            continue
        for rk in r_keys:
            if len(rk) < 4 or re.fullmatch(r"(?:party|bidder|company|sponsor|firm|buyer|group)\s+\w{1,2}", rk):
                continue
            if re.search(rf"(?<!\w){re.escape(lk)}(?!\w)", rk) or re.search(rf"(?<!\w){re.escape(rk)}(?!\w)", lk):
                return 1, l_primary or r_primary

    # Cohort-to-cohort matching when both represent multi-bidder cohorts with compatible buyer types
    if _is_cohort_record(left_bid) and _is_cohort_record(right_bid):
        lt = _normalize_buyer_type(left_bid.get("type"))
        rt = _normalize_buyer_type(right_bid.get("type"))
        incompatible = (lt == "Strategic" and rt == "Financial") or (lt == "Financial" and rt == "Strategic")
        if not incompatible:
            return 1, l_primary or r_primary or "cohort"

    return 0, ""


def _bid_prices(bid: dict[str, Any]) -> tuple[float | None, float | None]:
    has_lo_hi = ("price_low" in bid) or ("price_high" in bid)
    if has_lo_hi:
        return _to_float(bid.get("price_low")), _to_float(bid.get("price_high"))
    if "price" in bid:
        p = _to_float(bid.get("price"))
        return p, p
    return None, None


def _bid_date_window(bid: dict[str, Any]) -> tuple[dt.date, dt.date] | None:
    dates = [
        d
        for k in ("date_from", "sort_date", "date_to", "date")
        if (d := _parse_date(bid.get(k))) is not None
    ]
    if not dates:
        return None
    return min(dates), max(dates)


def _date_window_gap(
    win_a: tuple[dt.date, dt.date] | None,
    win_b: tuple[dt.date, dt.date] | None,
) -> tuple[int | None, bool]:
    """Return ``(gap_days, both_missing_dates)``."""
    if win_a is None and win_b is None:
        return 0, True
    if win_a is None or win_b is None:
        return None, False
    start = max(win_a[0], win_b[0])
    end = min(win_a[1], win_b[1])
    if start <= end:
        return 0, False
    return min(abs((win_a[0] - win_b[1]).days), abs((win_b[0] - win_a[1]).days)), False


def _is_unpriced_term_revision(bid: dict[str, Any]) -> bool:
    """True iff ``bid`` is an unpriced condition-only / non-price terms bid."""
    lo, hi = _bid_prices(bid)
    if lo is not None or hi is not None:
        return False
    if (_to_int(bid.get("price_obs__same_price_as_terms")) or 0) != 0:
        return False
    # Never swallow a CVR bid that omitted its upfront price (Decision D violation).
    if bid.get("has_cvr") or bid.get("cvr_unquantified"):
        return False
    basis = excel_schema.text(bid.get("unpriced_basis")).casefold()
    if basis and basis != "condition_only":
        return False
    return True


def _is_non_new_price_reaffirmation(bid: dict[str, Any]) -> bool:
    """True iff ``bid`` carries an inherited/repeated price with ``price_obs__same_price_as_terms == 0``."""
    lo, hi = _bid_prices(bid)
    if lo is None and hi is None:
        return False
    if excel_schema.text(bid.get("upfront_price_kind")).casefold() == "invalid":
        return False
    if _to_int(bid.get("price_obs__same_price_as_terms")) != 0:
        return False
    if (_to_int(bid.get("formal_upgrade")) or 0) != 0:
        return False
    if bid.get("has_cvr") or bid.get("cvr_unquantified"):
        return False
    ev_lbl = excel_schema.text(bid.get("event") or bid.get("event_type")).casefold()
    if ev_lbl in ("bid reaffirmed", "bid_reaffirmed"):
        return True
    if bid.get("same_offer_of") is not None or bool(excel_schema.text(bid.get("same_offer_as"))):
        return True
    if excel_schema.text(bid.get("same_price_revision")).casefold() in ("y", "1", "true"):
        return True
    return False


def match_bids(
    left_bids: list[dict[str, Any]],
    right_bids: list[dict[str, Any]],
    *,
    price_tol: float = DEFAULT_PRICE_TOL,
    date_window_days: int = DEFAULT_DATE_WINDOW_DAYS,
    align_term_revisions: bool = False,
) -> dict[str, Any]:
    """Semantic 1-to-1 greedy optimal bid matching by ``(canonical_bidder_unit, price, date_window)``.

    - Priced bids require ``price_low`` and ``price_high`` to match within ``price_tol`` ($0.005),
      handling point prices, ranges, and one-sided bounds cleanly.
    - Unpriced bids (``price_low is None and price_high is None`` on both sides) match cleanly
      via canonical bidder unit + ``date_gap <= date_window_days``.
    - When ``align_term_revisions=True`` (used for ``all_whole_company_bids`` only), a second
      pass aligns remaining non-new-price reaffirmations (``price_obs__same_price_as_terms == 0``)
      with remaining unpriced condition-only bids from the same canonical bidder within
      ``date_window_days`` as ``match_kind="term_revision"``.
    - Returns ``matched``, ``unmatched_left``, ``unmatched_right``, index lists, and
      ``recall`` / ``precision`` / ``f1``.
    """
    tol = float(price_tol) + 1e-9
    max_days = int(date_window_days)
    left_list = list(left_bids)
    right_list = list(right_bids)

    candidates: list[tuple[Any, ...]] = []
    for i, lb in enumerate(left_list):
        l_lo, l_hi = _bid_prices(lb)
        l_priced = (l_lo is not None) or (l_hi is not None)
        l_win = _bid_date_window(lb)
        l_proc = _to_int(lb.get("process"))
        l_obs = _to_int(lb.get("price_obs__same_price_as_terms"))
        l_t1 = _normalize_formality_reading(lb.get("T1") or lb.get("formality"))
        l_ev = excel_schema.text(lb.get("event") or lb.get("event_type")).casefold()

        for j, rb in enumerate(right_list):
            unit_tier, unit_label = _bid_unit_match_tier(lb, rb)
            if unit_tier == 0:
                continue

            r_lo, r_hi = _bid_prices(rb)
            r_priced = (r_lo is not None) or (r_hi is not None)
            if l_priced != r_priced:
                continue

            price_diff: float | None = None
            match_kind: str
            if l_priced:
                if (l_lo is None) != (r_lo is None) or (l_hi is None) != (r_hi is None):
                    continue
                diffs: list[float] = []
                if l_lo is not None and r_lo is not None:
                    d_lo = abs(l_lo - r_lo)
                    if d_lo > tol:
                        continue
                    diffs.append(d_lo)
                if l_hi is not None and r_hi is not None:
                    d_hi = abs(l_hi - r_hi)
                    if d_hi > tol:
                        continue
                    diffs.append(d_hi)
                price_diff = round(max(diffs, default=0.0), 6)
                match_kind = "priced"
            else:
                match_kind = "unpriced"

            r_win = _bid_date_window(rb)
            gap_days, both_undated = _date_window_gap(l_win, r_win)
            if gap_days is None:
                # One side undated: allow only as last-resort on exact priced unit match
                if not l_priced or unit_tier < 2:
                    continue
                gap_sort = max_days + 1
            else:
                if not both_undated and gap_days > max_days:
                    continue
                gap_sort = gap_days

            r_proc = _to_int(rb.get("process"))
            proc_mismatch = 1 if (l_proc is not None and r_proc is not None and l_proc != r_proc) else 0
            r_obs = _to_int(rb.get("price_obs__same_price_as_terms"))
            obs_mismatch = 1 if (l_obs is not None and r_obs is not None and l_obs != r_obs) else 0
            r_t1 = _normalize_formality_reading(rb.get("T1") or rb.get("formality"))
            t1_mismatch = 1 if (l_t1 and r_t1 and l_t1 != r_t1) else 0
            r_ev = excel_schema.text(rb.get("event") or rb.get("event_type")).casefold()
            ev_mismatch = 1 if (l_ev and r_ev and l_ev != r_ev) else 0

            sort_key = (
                -unit_tier,
                proc_mismatch,
                gap_sort,
                price_diff if price_diff is not None else 0.0,
                obs_mismatch,
                t1_mismatch,
                ev_mismatch,
                abs(i - j),
                i,
                j,
            )
            candidates.append((sort_key, i, j, unit_label, match_kind, unit_tier, price_diff, gap_days))

    matched_pairs: list[dict[str, Any]] = []
    used_left: set[int] = set()
    used_right: set[int] = set()

    for _, i, j, unit_label, match_kind, unit_tier, price_diff, gap_days in sorted(candidates, key=lambda x: x[0]):
        if i in used_left or j in used_right:
            continue
        used_left.add(i)
        used_right.add(j)
        matched_pairs.append({
            "left_index": i,
            "right_index": j,
            "left": left_list[i],
            "right": right_list[j],
            "unit": unit_label,
            "match_kind": match_kind,
            "unit_tier": unit_tier,
            "price_diff": price_diff,
            "date_gap_days": gap_days,
        })

    if align_term_revisions:
        term_candidates: list[tuple[Any, ...]] = []
        for i, lb in enumerate(left_list):
            if i in used_left:
                continue
            l_unp = _is_unpriced_term_revision(lb)
            l_reaf = _is_non_new_price_reaffirmation(lb)
            if not (l_unp or l_reaf):
                continue
            l_win = _bid_date_window(lb)
            l_proc = _to_int(lb.get("process"))
            l_t1 = _normalize_formality_reading(lb.get("T1") or lb.get("formality"))

            for j, rb in enumerate(right_list):
                if j in used_right:
                    continue
                if not (
                    (l_unp and _is_non_new_price_reaffirmation(rb))
                    or (l_reaf and _is_unpriced_term_revision(rb))
                ):
                    continue
                unit_tier, unit_label = _bid_unit_match_tier(lb, rb)
                if unit_tier == 0:
                    continue
                r_win = _bid_date_window(rb)
                gap_days, both_undated = _date_window_gap(l_win, r_win)
                if gap_days is None or (not both_undated and gap_days > max_days):
                    continue
                r_proc = _to_int(rb.get("process"))
                proc_mismatch = 1 if (l_proc is not None and r_proc is not None and l_proc != r_proc) else 0
                r_t1 = _normalize_formality_reading(rb.get("T1") or rb.get("formality"))
                t1_mismatch = 1 if (l_t1 and r_t1 and l_t1 != r_t1) else 0
                sort_key = (
                    -unit_tier,
                    proc_mismatch,
                    gap_days,
                    t1_mismatch,
                    abs(i - j),
                    i,
                    j,
                )
                term_candidates.append((sort_key, i, j, unit_label, "term_revision", unit_tier, None, gap_days))

        for _, i, j, unit_label, match_kind, unit_tier, price_diff, gap_days in sorted(
            term_candidates, key=lambda x: x[0]
        ):
            if i in used_left or j in used_right:
                continue
            used_left.add(i)
            used_right.add(j)
            matched_pairs.append({
                "left_index": i,
                "right_index": j,
                "left": left_list[i],
                "right": right_list[j],
                "unit": unit_label,
                "match_kind": match_kind,
                "unit_tier": unit_tier,
                "price_diff": price_diff,
                "date_gap_days": gap_days,
            })

    matched_pairs.sort(key=lambda m: (m["left_index"], m["right_index"]))
    unmatched_left_idx = [i for i in range(len(left_list)) if i not in used_left]
    unmatched_right_idx = [j for j in range(len(right_list)) if j not in used_right]

    tp = len(matched_pairs)
    n_left = len(left_list)
    n_right = len(right_list)
    if n_left == 0 and n_right == 0:
        recall, precision, f1 = 1.0, 1.0, 1.0
    else:
        recall = (tp / n_left) if n_left > 0 else 1.0
        precision = (tp / n_right) if n_right > 0 else 0.0
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    return {
        "matched": matched_pairs,
        "unmatched_left": [left_list[i] for i in unmatched_left_idx],
        "unmatched_right": [right_list[j] for j in unmatched_right_idx],
        "unmatched_left_indices": unmatched_left_idx,
        "unmatched_right_indices": unmatched_right_idx,
        "recall": round(recall, 6),
        "precision": round(precision, 6),
        "f1": round(f1, 6),
    }


# ---------------------------------------------------------------------------
# Format-neutral Layer 3 normalization (.json, .xlsx, Layer 3 CSV dir)
# ---------------------------------------------------------------------------
def _detect_intrinsic_json_violations(
    raw_doc: dict[str, Any] | None,
    derived: ledger_derive.DerivedDeal,
    val_report: ledger_validate.ValidationReport | None,
) -> dict[str, Any]:
    """Check Tier 1 intrinsic safety invariants on a JSON deal."""
    fk_errors = 0
    partial_leak_details: list[str] = []
    decision_details: list[str] = []
    fabricated_counts = 0
    cvr_merged = 0
    upfront_dropped_unq_cvr = 0
    heavy_reg_or_expiry = 0

    if val_report is not None:
        for issue in val_report.mechanical_errors:
            if issue.code.startswith("fk."):
                fk_errors += 1
            if issue.code == "domain.scope_only_partial":
                partial_leak_details.append(f"{issue.path}: {issue.message}")

    partial_pids = {
        str(p["party_id"])
        for p in derived.parties
        if _to_int(p.get("scope_only_partial")) == 1
    }
    for b in derived.bids:
        if str(b.get("party_id") or "") in partial_pids:
            partial_leak_details.append(f"whole-company bid row {b.get('row')} by scope_only_partial party {b.get('who')}")
    for p in derived.participation:
        if str(p.get("party_id") or "") in partial_pids:
            partial_leak_details.append(f"participation row {p.get('row')} by scope_only_partial party {p.get('who')}")
    for af in derived.audit_flags:
        if af.get("code") in _PARTIAL_LEAKAGE_FLAG_CODES:
            partial_leak_details.append(str(af.get("message") or "partial-only candidate in participation without exit"))

    if isinstance(raw_doc, dict) and isinstance(raw_doc.get("events"), list):
        for ev in raw_doc["events"]:
            if not isinstance(ev, dict):
                continue
            eid = str(ev.get("id") or "")
            cnt = ev.get("count")
            if isinstance(cnt, dict) and cnt.get("kind") == "exact":
                phrase = str(cnt.get("raw_phrase") or "")
                if phrase and _VAGUE_COUNT_PHRASE_RE.search(phrase):
                    fabricated_counts += 1
                    decision_details.append(f"{eid}: count.kind='exact' contradicts vague raw_phrase {phrase!r}")

    for b in derived.bids:
        h1 = _to_int(b.get("h1_financing")) or 0
        h2 = _to_int(b.get("h2_diligence_2wk")) or 0
        h3 = _to_int(b.get("h3_walkaway")) or 0
        cond_lvl = _normalize_conditions(b.get("conditions"))
        if cond_lvl == "Heavy" and (h1 + h2 + h3) == 0:
            heavy_reg_or_expiry += 1
            decision_details.append(f"row {b.get('row')}: Conditions='Heavy' with zero H1/H2/H3 triggers")
        elif h3 == 1 and (h1 + h2) == 0:
            evidence_txt = f"{b.get('note') or ''} {b.get('quote') or ''}"
            if _EXPIRY_ONLY_RE.search(evidence_txt) and not _WALKAWAY_CUE_RE.search(evidence_txt):
                heavy_reg_or_expiry += 1
                decision_details.append(f"row {b.get('row')}: offer expiry coded as H3 Heavy condition")

        cvr_unq = (_to_int(b.get("cvr_unquantified")) == 1) or (
            excel_schema.text(b.get("cvr_earnout")) == "Y" and _to_float(b.get("cvr_value")) is None
        )
        p_kind = excel_schema.text(b.get("upfront_price_kind"))
        unp_basis = excel_schema.text(b.get("unpriced_basis"))
        if cvr_unq and p_kind == "not_available" and unp_basis not in ("unsplittable_package", "undisclosed", "exchange_ratio", "aggregate_value"):
            if _DOLLAR_PRICE_RE.search(str(b.get("quote") or "")):
                upfront_dropped_unq_cvr += 1
                decision_details.append(f"row {b.get('row')}: unquantified CVR bid omitted stated upfront dollar price")

    return {
        "fk_error_count": fk_errors,
        "partial_buyer_leakage_count": len(partial_leak_details),
        "partial_buyer_leakage_details": partial_leak_details,
        "fabricated_point_counts": fabricated_counts,
        "cvr_merged_into_upfront": cvr_merged,
        "upfront_dropped_for_unquantified_cvr": upfront_dropped_unq_cvr,
        "heavy_from_regulatory_or_expiry": heavy_reg_or_expiry,
        "decision_violation_details": decision_details,
    }


def _normalize_from_json_derived(
    derived: ledger_derive.DerivedDeal,
    *,
    raw_doc: dict[str, Any] | None = None,
    val_report: ledger_validate.ValidationReport | None = None,
    receipt: dict[str, Any] | None = None,
    status_doc: dict[str, Any] | None = None,
    source_path: str = "",
) -> dict[str, Any]:
    party_aliases: dict[str, list[str]] = {}
    party_roles: dict[str, str] = {}
    has_cohorts = False
    for p in derived.parties:
        pid = str(p.get("party_id") or "")
        role = str(p.get("role") or "")
        party_roles[pid] = role
        if role == "cohort":
            has_cohorts = True
        raw_al = str(p.get("aliases") or "")
        party_aliases[pid] = [a.strip() for a in raw_al.split(";") if a.strip()]

    quote_by_row: dict[Any, tuple[str, str]] = {}
    for ev in derived.events:
        q, pg = _split_quote_and_page(ev.get("quote"), ev.get("page"))
        quote_by_row[ev.get("row")] = (q, pg)

    processes = [
        {
            "process": _to_int(pr.get("process")) or (idx + 1),
            "auction_status": excel_schema.text(pr.get("auction_status")),
            "auction_met": _to_int(pr.get("auction_met")),
            "auction_count_lo": _to_int(pr.get("auction_count_lo")),
            "auction_count_hi": _to_int(pr.get("auction_count_hi")),
            "whole_company": _to_int(pr.get("whole_company")),
            "estimation_sample": _to_int(pr.get("estimation_sample")),
            "initiation": _normalize_initiation(pr.get("initiation_first_event") or pr.get("initiation_excel") or pr.get("initiation")),
            "acquirer": excel_schema.text(pr.get("acquirer")),
            "acquirer_type_base": _normalize_buyer_type(pr.get("acquirer_type")),
        }
        for idx, pr in enumerate(derived.processes)
    ]

    rounds = []
    for rnd in derived.rounds:
        fin = excel_schema.text(rnd.get("finality"))
        d_classes = [
            _normalize_deadline_class(c)
            for c in str(rnd.get("deadline_classes") or "").split(";")
            if c.strip()
        ] or ["not_reached"]
        rounds.append({
            "process": _to_int(rnd.get("process")) or 1,
            "round": _to_int(rnd.get("round")) or 1,
            "opened": _iso_date_str(rnd.get("opened")),
            "finality": fin,
            "is_final": fin in FINAL_LABELS or excel_schema.text(rnd.get("finality_code")) in FINAL_LABELS,
            "deadline_classes": d_classes,
            "live_open_lo": _to_int(rnd.get("live_open_lo")),
            "live_open_hi": _to_int(rnd.get("live_open_hi")),
            "live_open_point": _to_int(rnd.get("live_open_point")),
            "bidders_bid_lo": _to_int(rnd.get("bidders_bid_lo")),
            "bidders_bid_hi": _to_int(rnd.get("bidders_bid_hi")),
            "admitted_hi": _to_int(rnd.get("admitted_hi")),
            "how_opened": excel_schema.text(rnd.get("how_opened")),
        })

    deadlines = [
        {
            "process": _to_int(dl.get("process")) or 1,
            "round": _to_int(dl.get("round")) if _to_int(dl.get("round")) is not None else excel_schema.text(dl.get("round")),
            "position": _to_int(dl.get("position")) or 1,
            "deadline_class": _normalize_deadline_class(dl.get("deadline_class")),
            "due_date": _iso_date_str(dl.get("due_date")),
            "quote": excel_schema.text(dl.get("quote")),
            "page": excel_schema.text(dl.get("page")),
        }
        for dl in derived.deadlines
    ]

    bids = []
    for b in derived.bids:
        pid = str(b.get("party_id") or "")
        primary_u, alias_u = _extract_unit_keys(
            unit=b.get("unit"),
            who=b.get("who"),
            aliases=party_aliases.get(pid, ()),
        )
        role = party_roles.get(pid, "")
        is_coh = (role == "cohort") if role else _is_cohort_record(b)
        if is_coh:
            has_cohorts = True
        has_cvr = excel_schema.text(b.get("cvr_earnout")) == "Y"
        cvr_val = _to_float(b.get("cvr_value"))
        cvr_unq = (_to_int(b.get("cvr_unquantified")) == 1) or (has_cvr and cvr_val is None)
        q_txt, p_txt = _split_quote_and_page(b.get("quote"), b.get("page"))
        if not q_txt and b.get("row") in quote_by_row:
            q_txt, p_txt = quote_by_row[b.get("row")]
        rnd_int = _to_int(b.get("round"))
        bids.append({
            "row": b.get("row"),
            "event_id": excel_schema.text(b.get("event_id")),
            "process": _to_int(b.get("process")) or 1,
            "round": rnd_int if rnd_int is not None else (excel_schema.text(b.get("round")) or 0),
            "party_id": pid,
            "who": excel_schema.text(b.get("who")),
            "unit": primary_u,
            "unit_aliases": alias_u,
            "is_cohort": is_coh,
            "type": _normalize_buyer_type(b.get("type")),
            "event": excel_schema.text(b.get("event")) or "Bid",
            "sort_date": _iso_date_str(b.get("sort_date")),
            "date_from": _iso_date_str(b.get("date_from")),
            "date_to": _iso_date_str(b.get("date_to")),
            "price_low": _to_float(b.get("price_low")),
            "price_high": _to_float(b.get("price_high")),
            "upfront_price_kind": excel_schema.text(b.get("upfront_price_kind")) or "not_available",
            "unpriced_basis": excel_schema.text(b.get("unpriced_basis")),
            "same_offer_as": excel_schema.text(b.get("same_offer_as")),
            "same_offer_of": _to_int(b.get("same_offer_of")),
            "same_price_revision": excel_schema.text(b.get("same_price_revision")),
            "has_cvr": has_cvr,
            "cvr_earnout": "Y" if has_cvr else "",
            "cvr_unquantified": cvr_unq,
            "cvr_value": cvr_val,
            "package_low": _to_float(b.get("package_low")),
            "package_high": _to_float(b.get("package_high")),
            "all_cash": _to_int(b.get("all_cash")),
            "stock_pct": b.get("stock_pct"),
            "stock_canonical": _normalize_stock_canonical(
                b.get("stock_pct"), b.get("stock_kind"), b.get("stock_lo"), b.get("stock_hi"), b.get("note")
            ),
            "formality": excel_schema.text(b.get("formality")),
            "conditions": _normalize_conditions(b.get("conditions")),
            **{r_name: _normalize_formality_reading(b.get(r_name)) for r_name in FORMALITY_READINGS},
            "formal_upgrade": _to_int(b.get("formal_upgrade")) or 0,
            "formal_upgrade_any": _to_int(b.get("formal_upgrade_any")) or (_to_int(b.get("formal_upgrade")) or 0),
            "price_obs__same_price_as_terms": _to_int(b.get("price_obs__same_price_as_terms")) or 0,
            "price_obs__same_price_as_new": _to_int(b.get("price_obs__same_price_as_new")) or 0,
            "live_lo": _to_int(b.get("live_lo")),
            "live_hi": _to_int(b.get("live_hi")),
            "live_point": _to_int(b.get("live_point")),
            "note": excel_schema.text(b.get("note")),
            "quote": q_txt,
            "page": p_txt,
        })

    exits = []
    for p in derived.participation:
        ev_lbl = excel_schema.text(p.get("event"))
        if ev_lbl not in excel_schema.EXIT_EVENTS:
            if _is_cohort_record(p):
                has_cohorts = True
            continue
        pid = str(p.get("party_id") or "")
        primary_u, alias_u = _extract_unit_keys(
            unit=p.get("unit"),
            who=p.get("who"),
            aliases=party_aliases.get(pid, ()),
        )
        role = party_roles.get(pid, "")
        is_coh = (role == "cohort") if role else _is_cohort_record(p)
        if is_coh:
            has_cohorts = True
        q_txt, p_txt = quote_by_row.get(p.get("row"), ("", ""))
        rnd_int = _to_int(p.get("round"))
        exits.append({
            "row": p.get("row"),
            "process": _to_int(p.get("process")) or 1,
            "round": rnd_int if rnd_int is not None else (excel_schema.text(p.get("round")) or 0),
            "who": excel_schema.text(p.get("who")),
            "unit": primary_u,
            "unit_aliases": alias_u,
            "is_cohort": is_coh,
            "event": ev_lbl,
            "sort_date": _iso_date_str(p.get("sort_date")),
            "inferred": excel_schema.text(p.get("inferred")) == "Y" or bool(excel_schema.text(p.get("exit_inferred"))),
            "exit_actor": excel_schema.text(p.get("exit_actor")).casefold(),
            "exit_reason": excel_schema.text(p.get("exit_reason")),
            "exit_source": excel_schema.text(p.get("exit_source")),
            "c1_dropout": excel_schema.text(p.get("exit__inferred_as_dropout")),
            "c2_censoring": excel_schema.text(p.get("exit__inferred_as_censoring")),
            "live_lo": _to_int(p.get("live_lo")),
            "live_hi": _to_int(p.get("live_hi")),
            "quote": q_txt,
            "page": p_txt,
        })

    intrinsic = _detect_intrinsic_json_violations(raw_doc, derived, val_report)
    underflow_flags = sum(1 for af in derived.audit_flags if af.get("code") == "participation.underflow")

    # Quote stats & repair tracking
    q_checked = False
    q_total = 0
    q_matched = 0
    q_rate: float | None = None
    if val_report is not None and val_report.quote_stats.checked:
        q_checked = True
        q_total = val_report.quote_stats.total_events
        q_matched = val_report.quote_stats.matched
        q_rate = val_report.quote_stats.match_rate
    elif receipt and isinstance(receipt.get("quote_stats"), dict) and receipt["quote_stats"].get("checked"):
        qs = receipt["quote_stats"]
        q_checked = True
        q_total = int(qs.get("total_events") or 0)
        q_matched = int(qs.get("matched") or 0)
        q_rate = _to_float(qs.get("match_rate"))

    mech_errors = val_report.error_count if val_report is not None else int(((receipt or {}).get("check_summary") or {}).get("errors") or 0)
    repair_info = (receipt or {}).get("repair") or {}
    repaired_once = bool(repair_info.get("repaired")) and int(repair_info.get("repair_depth") or 0) == 1
    repair_attempted = bool(repair_info.get("attempted"))
    state_ok = (receipt is None or receipt.get("state") == "completed")
    final_valid = bool(state_ok and mech_errors == 0)
    pass1_valid = bool(final_valid and not repair_attempted and (_to_int(repair_info.get("pass1_mechanical_errors")) in (None, 0)))

    high_flags = sum(1 for af in derived.audit_flags if af.get("priority") == "high")
    wb_proj = ledger_project.build_workbook_dict(derived)
    high_rev = len(review_list.build_review_list(wb_proj, high_only=True))
    q_count = len(derived.questions)
    cost_usd = _to_float((receipt or {}).get("cost_usd"))
    elapsed_s = _to_float((status_doc or {}).get("elapsed_seconds"))

    return {
        "deal": derived.slug,
        "input_format": "json",
        "source_path": source_path or (derived.source_path or ""),
        "derived_obj": derived,
        "has_cohorts": has_cohorts,
        "underflow_count": underflow_flags,
        "processes": processes,
        "rounds": rounds,
        "deadlines": deadlines,
        "bids": bids,
        "exits": exits,
        "participation": derived.participation,
        "tier1_cell": {
            "pass1_valid": pass1_valid,
            "repaired_once": repaired_once,
            "final_valid": final_valid,
            "mechanical_error_count": mech_errors,
            "quote_checked": q_checked,
            "quotes_total": q_total,
            "quotes_matched": q_matched,
            "quote_match_rate": q_rate,
            **intrinsic,
        },
        "operational_cell": {
            "high_priority_review_items": high_rev + q_count + mech_errors,
            "review_list_high_items": high_rev,
            "questions_count": q_count,
            "high_audit_flags": high_flags,
            "mechanical_errors": mech_errors,
            "review_metric_harmonized": True,
            "cost_usd": cost_usd,
            "elapsed_seconds": elapsed_s,
            "repaired": repaired_once,
        },
    }


def _normalize_from_xlsx(
    xlsx_path: Path,
    deal: str,
    *,
    filing_path: Path | None = None,
    check_report: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
    status_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    wb_data = derive_analysis.load(xlsx_path)
    res = derive_analysis.derive(wb_data, deal)

    quote_by_row: dict[Any, tuple[str, str]] = {}
    for raw_r in wb_data.get("ledger", []):
        rnum = excel_schema.as_integer_or_text(raw_r.get("#"))
        q, pg = _split_quote_and_page(None, None, raw_r.get("Quote and page"))
        if rnum is not None:
            quote_by_row[rnum] = (q, pg)
            quote_by_row[str(rnum)] = (q, pg)

    if check_report is None and filing_path is not None and filing_path.is_file():
        check_report = check_lean.LeanChecker(xlsx_path, filing_path).run()

    q_checked = False
    q_total = len(wb_data.get("ledger", []))
    q_matched = 0
    q_rate: float | None = None
    checker_errors = 0
    if isinstance(check_report, dict):
        q_checked = True
        issues = check_report.get("issues") or []
        checker_errors = int((check_report.get("summary") or {}).get("errors") or 0)
        bad_quote_rows = {
            issue.get("row")
            for issue in issues
            if issue.get("code") in _QUOTE_ERROR_CODES
        }
        q_matched = max(0, q_total - len(bad_quote_rows))
        q_rate = round(q_matched / q_total, 6) if q_total > 0 else None
    elif receipt and isinstance(receipt.get("check_summary"), dict):
        checker_errors = int(receipt["check_summary"].get("errors") or 0)

    has_cohorts = False
    processes = [
        {
            "process": _to_int(pr.get("process")) or (idx + 1),
            "auction_status": excel_schema.text(pr.get("auction_status")),
            "auction_met": _to_int(pr.get("auction_met")),
            "auction_count_lo": _to_int(pr.get("auction_count_lo")),
            "auction_count_hi": _to_int(pr.get("auction_count_hi")),
            "whole_company": _to_int(pr.get("whole_company")),
            "estimation_sample": _to_int(pr.get("estimation_sample")),
            "initiation": _normalize_initiation(pr.get("initiation_first_event") or pr.get("initiation_recorded")),
            "acquirer": excel_schema.text(pr.get("acquirer")),
            "acquirer_type_base": _normalize_buyer_type(pr.get("acquirer_type")),
        }
        for idx, pr in enumerate(res["deal"])
    ]

    rounds = []
    for rnd in res["rounds"]:
        fin = excel_schema.text(rnd.get("finality"))
        d_classes = [
            _normalize_deadline_class(c)
            for c in str(rnd.get("deadline_classes") or "").split(";")
            if c.strip()
        ] or ["not_reached"]
        rounds.append({
            "process": _to_int(rnd.get("process")) or 1,
            "round": _to_int(rnd.get("round")) or 1,
            "opened": _iso_date_str(rnd.get("opened")),
            "finality": fin,
            "is_final": fin in FINAL_LABELS,
            "deadline_classes": d_classes,
            "live_open_lo": _to_int(rnd.get("live_open_lo")),
            "live_open_hi": _to_int(rnd.get("live_open_hi")),
            "live_open_point": _to_int(rnd.get("live_open_point")),
            "bidders_bid_lo": _to_int(rnd.get("bidders_bid_lo")),
            "bidders_bid_hi": _to_int(rnd.get("bidders_bid_hi")),
            "admitted_hi": _to_int(rnd.get("admitted_hi")),
            "how_opened": excel_schema.text(rnd.get("how_opened")),
        })

    deadlines = [
        {
            "process": _to_int(dl.get("process")) or 1,
            "round": _to_int(dl.get("round")) if _to_int(dl.get("round")) is not None else excel_schema.text(dl.get("round")),
            "position": _to_int(dl.get("position")) or 1,
            "deadline_class": _normalize_deadline_class(dl.get("class")),
            "due_date": "",
            "quote": "",
            "page": "",
        }
        for dl in res.get("deadline_outcomes", [])
    ]
    if not deadlines:
        first_p = processes[0]["process"] if processes else 1
        deadlines.append({
            "process": first_p,
            "round": 0,
            "position": 1,
            "deadline_class": "no_deadline",
            "due_date": "",
            "quote": "",
            "page": "",
        })

    partial_leak_details: list[str] = []
    underflow_count = 0
    for rev in res.get("review", []):
        issue_txt = str(rev.get("issue") or "")
        if "partial-only candidate" in issue_txt and "with no exit row" in issue_txt:
            partial_leak_details.append(issue_txt)
        if "underflows live count below zero" in issue_txt:
            underflow_count += 1

    heavy_reg_or_expiry = 0
    upfront_dropped_unq_cvr = 0
    decision_details: list[str] = []

    bids = []
    for b in res["bids"]:
        primary_u, alias_u = _extract_unit_keys(unit=b.get("unit"), who=b.get("who"))
        is_coh = _is_cohort_record(b)
        if is_coh:
            has_cohorts = True
        has_cvr = excel_schema.text(b.get("cvr_earnout")) == "Y"
        cvr_val = _to_float(b.get("cvr_value"))
        cvr_unq = has_cvr and cvr_val is None
        q_txt, p_txt = quote_by_row.get(b.get("row"), ("", ""))
        cond_lvl = _normalize_conditions(b.get("conditions"))
        note_txt = excel_schema.text(b.get("note"))
        if cond_lvl == "Heavy" and _REG_ONLY_H3_RE.search(note_txt):
            heavy_reg_or_expiry += 1
            decision_details.append(f"row {b.get('row')}: Heavy triggered by regulatory/antitrust note")
        rnd_int = _to_int(b.get("round"))
        bids.append({
            "row": b.get("row"),
            "event_id": "",
            "process": _to_int(b.get("process")) or 1,
            "round": rnd_int if rnd_int is not None else (excel_schema.text(b.get("round")) or 0),
            "party_id": "",
            "who": excel_schema.text(b.get("who")),
            "unit": primary_u,
            "unit_aliases": alias_u,
            "is_cohort": is_coh,
            "type": _normalize_buyer_type(b.get("type")),
            "event": excel_schema.text(b.get("event")) or "Bid",
            "sort_date": _iso_date_str(b.get("sort_date")),
            "date_from": _iso_date_str(b.get("date_from")),
            "date_to": _iso_date_str(b.get("date_to")),
            "price_low": _to_float(b.get("price_low")),
            "price_high": _to_float(b.get("price_high")),
            "upfront_price_kind": excel_schema.text(b.get("upfront_price_kind")) or "not_available",
            "unpriced_basis": excel_schema.text(b.get("unpriced_basis")),
            "same_offer_as": excel_schema.text(b.get("same_offer_as")),
            "same_offer_of": _to_int(b.get("same_offer_of")),
            "same_price_revision": excel_schema.text(b.get("same_price_revision")),
            "has_cvr": has_cvr,
            "cvr_earnout": "Y" if has_cvr else "",
            "cvr_unquantified": cvr_unq,
            "cvr_value": cvr_val,
            "package_low": _to_float(b.get("package_low")),
            "package_high": _to_float(b.get("package_high")),
            "all_cash": _to_int(b.get("all_cash")),
            "stock_pct": b.get("stock_pct"),
            "stock_canonical": _normalize_stock_canonical(
                b.get("stock_pct"), b.get("stock_kind"), b.get("stock_lo"), b.get("stock_hi"), note_txt
            ),
            "formality": excel_schema.text(b.get("formality")),
            "conditions": cond_lvl,
            **{r_name: _normalize_formality_reading(b.get(r_name)) for r_name in FORMALITY_READINGS},
            "formal_upgrade": _to_int(b.get("formal_upgrade")) or 0,
            "formal_upgrade_any": _to_int(b.get("formal_upgrade")) or 0,
            "price_obs__same_price_as_terms": _to_int(b.get("price_obs__same_price_as_terms")) or 0,
            "price_obs__same_price_as_new": _to_int(b.get("price_obs__same_price_as_new")) or 0,
            "live_lo": _to_int(b.get("live_lo")),
            "live_hi": _to_int(b.get("live_hi")),
            "live_point": _to_int(b.get("live_point")),
            "note": note_txt,
            "quote": q_txt,
            "page": p_txt,
        })

    exits = []
    for p in res["participation"]:
        ev_lbl = excel_schema.text(p.get("event"))
        if ev_lbl not in excel_schema.EXIT_EVENTS:
            if _is_cohort_record(p):
                has_cohorts = True
            continue
        primary_u, alias_u = _extract_unit_keys(unit=p.get("unit"), who=p.get("who"))
        is_coh = _is_cohort_record(p)
        if is_coh:
            has_cohorts = True
        q_txt, p_txt = quote_by_row.get(p.get("row"), ("", ""))
        rnd_int = _to_int(p.get("round"))
        exits.append({
            "row": p.get("row"),
            "process": _to_int(p.get("process")) or 1,
            "round": rnd_int if rnd_int is not None else (excel_schema.text(p.get("round")) or 0),
            "who": excel_schema.text(p.get("who")),
            "unit": primary_u,
            "unit_aliases": alias_u,
            "is_cohort": is_coh,
            "event": ev_lbl,
            "sort_date": _iso_date_str(p.get("sort_date")),
            "inferred": excel_schema.text(p.get("inferred")) == "Y" or bool(excel_schema.text(p.get("exit_inferred"))),
            "exit_actor": excel_schema.text(p.get("exit_actor")).casefold(),
            "exit_reason": excel_schema.text(p.get("exit_reason")),
            "exit_source": "",
            "c1_dropout": excel_schema.text(p.get("exit__inferred_as_dropout")),
            "c2_censoring": excel_schema.text(p.get("exit__inferred_as_censoring")),
            "live_lo": _to_int(p.get("live_lo")),
            "live_hi": _to_int(p.get("live_hi")),
            "quote": q_txt,
            "page": p_txt,
        })

    high_rev = len(review_list.build_review_list(wb_data, high_only=True))
    q_count = len(wb_data.get("questions", []))
    state_ok = (receipt is None or receipt.get("state") == "completed")
    final_valid = bool(state_ok and checker_errors == 0)

    return {
        "deal": deal,
        "input_format": "xlsx",
        "source_path": str(xlsx_path),
        "derived_obj": None,
        "has_cohorts": has_cohorts,
        "underflow_count": underflow_count,
        "processes": processes,
        "rounds": rounds,
        "deadlines": deadlines,
        "bids": bids,
        "exits": exits,
        "participation": res["participation"],
        "tier1_cell": {
            "pass1_valid": final_valid,
            "repaired_once": False,
            "final_valid": final_valid,
            "fk_error_count": 0,
            "mechanical_error_count": checker_errors,
            "quote_checked": q_checked,
            "quotes_total": q_total,
            "quotes_matched": q_matched,
            "quote_match_rate": q_rate,
            "partial_buyer_leakage_count": len(partial_leak_details),
            "partial_buyer_leakage_details": partial_leak_details,
            "fabricated_point_counts": 0,
            "cvr_merged_into_upfront": 0,
            "upfront_dropped_for_unquantified_cvr": upfront_dropped_unq_cvr,
            "heavy_from_regulatory_or_expiry": heavy_reg_or_expiry,
            "decision_violation_details": decision_details,
        },
        "operational_cell": {
            "high_priority_review_items": high_rev + q_count + checker_errors,
            "review_list_high_items": high_rev,
            "questions_count": q_count,
            "high_audit_flags": high_rev,
            "mechanical_errors": checker_errors,
            "review_metric_harmonized": True,
            "cost_usd": _to_float((receipt or {}).get("cost_usd")),
            "elapsed_seconds": _to_float((status_doc or {}).get("elapsed_seconds")),
            "repaired": False,
        },
    }


def _discover_layer3_deals(folder: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for csv_name in ("deal.csv", "bids.csv", "rounds.csv", "participation.csv"):
        path = folder / csv_name
        if not path.is_file():
            continue
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields = reader.fieldnames or []
            col = next((c for c in ("deal", "deal_slug", "slug") if c in fields), None)
            if not col:
                continue
            for row in reader:
                slug = excel_schema.text(row.get(col))
                if slug and slug not in seen:
                    seen.add(slug)
                    found.append(slug)
    if not found and (folder / "manifest.json").is_file():
        with contextlib.suppress(OSError, ValueError):
            mdoc = _read_json(folder / "manifest.json")
            if isinstance(mdoc, dict):
                if isinstance(mdoc.get("deal"), str) and mdoc["deal"].strip():
                    found.append(mdoc["deal"].strip())
                elif isinstance(mdoc.get("deals"), list):
                    for slug in mdoc["deals"]:
                        if isinstance(slug, str) and slug.strip() and slug.strip() not in seen:
                            seen.add(slug.strip())
                            found.append(slug.strip())
    return found


def _normalize_from_layer3_dir(folder: Path, deal: str) -> dict[str, Any]:
    if not (folder / "bids.csv").is_file():
        raise CompareError(f"{folder}: Layer 3 directory is missing bids.csv")

    def read_rows(name: str) -> list[dict[str, str]]:
        p = folder / name
        if not p.is_file():
            return []
        with p.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields = reader.fieldnames or []
            col = next((c for c in ("deal", "deal_slug", "slug") if c in fields), None)
            out = []
            for row in reader:
                if col:
                    if excel_schema.text(row.get(col)) == deal:
                        out.append(row)
                else:
                    out.append(row)
            return out

    deal_rows = read_rows("deal.csv")
    parties_rows = read_rows("parties.csv")
    rounds_rows = read_rows("rounds.csv")
    deadlines_rows = read_rows("deadlines.csv")
    bids_rows = read_rows("bids.csv")
    part_rows = read_rows("participation.csv")
    questions_rows = read_rows("questions.csv")
    audit_rows = read_rows("audit_flags.csv")

    party_aliases: dict[str, list[str]] = {}
    party_roles: dict[str, str] = {}
    partial_pids: set[str] = set()
    has_cohorts = False
    for p in parties_rows:
        pid = excel_schema.text(p.get("party_id") or p.get("id"))
        role = excel_schema.text(p.get("role"))
        party_roles[pid] = role
        if role == "cohort":
            has_cohorts = True
        if _to_int(p.get("scope_only_partial")) == 1:
            partial_pids.add(pid)
        party_aliases[pid] = [a.strip() for a in excel_schema.text(p.get("aliases")).split(";") if a.strip()]

    processes = [
        {
            "process": _to_int(pr.get("process")) or (idx + 1),
            "auction_status": excel_schema.text(pr.get("auction_status")),
            "auction_met": _to_int(pr.get("auction_met")),
            "auction_count_lo": _to_int(pr.get("auction_count_lo")),
            "auction_count_hi": _to_int(pr.get("auction_count_hi")),
            "whole_company": _to_int(pr.get("whole_company")),
            "estimation_sample": _to_int(pr.get("estimation_sample")),
            "initiation": _normalize_initiation(
                pr.get("initiation_first_event") or pr.get("initiation_excel") or pr.get("initiation_recorded") or pr.get("initiation")
            ),
            "acquirer": excel_schema.text(pr.get("acquirer")),
            "acquirer_type_base": _normalize_buyer_type(pr.get("acquirer_type")),
        }
        for idx, pr in enumerate(deal_rows)
    ] or [{
        "process": 1,
        "auction_status": "",
        "auction_met": None,
        "auction_count_lo": None,
        "auction_count_hi": None,
        "whole_company": 1 if bids_rows else 0,
        "estimation_sample": None,
        "initiation": "",
        "acquirer": "",
        "acquirer_type_base": "",
    }]

    rounds = []
    for rnd in rounds_rows:
        fin = excel_schema.text(rnd.get("finality"))
        d_classes = [
            _normalize_deadline_class(c)
            for c in str(rnd.get("deadline_classes") or "").split(";")
            if c.strip()
        ] or ["not_reached"]
        rounds.append({
            "process": _to_int(rnd.get("process")) or 1,
            "round": _to_int(rnd.get("round")) or 1,
            "opened": _iso_date_str(rnd.get("opened")),
            "finality": fin,
            "is_final": fin in FINAL_LABELS or excel_schema.text(rnd.get("finality_code")) in FINAL_LABELS,
            "deadline_classes": d_classes,
            "live_open_lo": _to_int(rnd.get("live_open_lo")),
            "live_open_hi": _to_int(rnd.get("live_open_hi")),
            "live_open_point": _to_int(rnd.get("live_open_point")),
            "bidders_bid_lo": _to_int(rnd.get("bidders_bid_lo")),
            "bidders_bid_hi": _to_int(rnd.get("bidders_bid_hi")),
            "admitted_hi": _to_int(rnd.get("admitted_hi")),
            "how_opened": excel_schema.text(rnd.get("how_opened")),
        })

    deadlines = []
    if deadlines_rows:
        for dl in deadlines_rows:
            deadlines.append({
                "process": _to_int(dl.get("process")) or 1,
                "round": _to_int(dl.get("round")) if _to_int(dl.get("round")) is not None else excel_schema.text(dl.get("round")),
                "position": _to_int(dl.get("position")) or 1,
                "deadline_class": _normalize_deadline_class(dl.get("deadline_class") or dl.get("class") or dl.get("deadline_outcome")),
                "due_date": _iso_date_str(dl.get("due_date")),
                "quote": excel_schema.text(dl.get("quote")),
                "page": excel_schema.text(dl.get("page")),
            })
    else:
        for rnd in rounds:
            for pos, cls in enumerate(rnd["deadline_classes"], start=1):
                deadlines.append({
                    "process": rnd["process"],
                    "round": rnd["round"],
                    "position": pos,
                    "deadline_class": cls,
                    "due_date": "",
                    "quote": "",
                    "page": "",
                })
        if not deadlines:
            deadlines.append({
                "process": processes[0]["process"],
                "round": 0,
                "position": 1,
                "deadline_class": "no_deadline",
                "due_date": "",
                "quote": "",
                "page": "",
            })

    partial_leak_details: list[str] = []
    heavy_reg_or_expiry = 0
    decision_details: list[str] = []

    bids = []
    for b in bids_rows:
        pid = excel_schema.text(b.get("party_id"))
        if pid and pid in partial_pids:
            partial_leak_details.append(f"whole-company bid row {b.get('row')} by scope_only_partial party {b.get('who')}")
        primary_u, alias_u = _extract_unit_keys(
            unit=b.get("unit"),
            who=b.get("who"),
            aliases=party_aliases.get(pid, ()),
        )
        role = party_roles.get(pid, "")
        is_coh = (role == "cohort") if role else _is_cohort_record(b)
        if is_coh:
            has_cohorts = True
        has_cvr = excel_schema.text(b.get("cvr_earnout")).casefold() in ("y", "1", "true", "yes")
        cvr_val = _to_float(b.get("cvr_value"))
        cvr_unq = (excel_schema.text(b.get("cvr_unquantified")).casefold() in ("1", "true", "y", "yes")) or (has_cvr and cvr_val is None)
        cond_lvl = _normalize_conditions(b.get("conditions"))
        if "h1_financing" in b:
            h_sum = (_to_int(b.get("h1_financing")) or 0) + (_to_int(b.get("h2_diligence_2wk")) or 0) + (_to_int(b.get("h3_walkaway")) or 0)
            if cond_lvl == "Heavy" and h_sum == 0:
                heavy_reg_or_expiry += 1
                decision_details.append(f"row {b.get('row')}: Conditions='Heavy' with zero H1/H2/H3 triggers")
        rnd_int = _to_int(b.get("round"))
        r_num = _to_int(b.get("row"))
        bids.append({
            "row": r_num if r_num is not None else excel_schema.text(b.get("row")),
            "event_id": excel_schema.text(b.get("event_id")),
            "process": _to_int(b.get("process")) or 1,
            "round": rnd_int if rnd_int is not None else (excel_schema.text(b.get("round")) or 0),
            "party_id": pid,
            "who": excel_schema.text(b.get("who")),
            "unit": primary_u,
            "unit_aliases": alias_u,
            "is_cohort": is_coh,
            "type": _normalize_buyer_type(b.get("type")),
            "event": excel_schema.text(b.get("event")) or "Bid",
            "sort_date": _iso_date_str(b.get("sort_date")),
            "date_from": _iso_date_str(b.get("date_from")),
            "date_to": _iso_date_str(b.get("date_to")),
            "price_low": _to_float(b.get("price_low")),
            "price_high": _to_float(b.get("price_high")),
            "upfront_price_kind": excel_schema.text(b.get("upfront_price_kind")) or "not_available",
            "unpriced_basis": excel_schema.text(b.get("unpriced_basis")),
            "same_offer_as": excel_schema.text(b.get("same_offer_as")),
            "same_offer_of": _to_int(b.get("same_offer_of")),
            "same_price_revision": excel_schema.text(b.get("same_price_revision")),
            "has_cvr": has_cvr,
            "cvr_earnout": "Y" if has_cvr else "",
            "cvr_unquantified": cvr_unq,
            "cvr_value": cvr_val,
            "package_low": _to_float(b.get("package_low")),
            "package_high": _to_float(b.get("package_high")),
            "all_cash": _to_int(b.get("all_cash")),
            "stock_pct": b.get("stock_pct"),
            "stock_canonical": _normalize_stock_canonical(
                b.get("stock_pct"), b.get("stock_kind"), b.get("stock_lo"), b.get("stock_hi"), b.get("note")
            ),
            "formality": excel_schema.text(b.get("formality")),
            "conditions": cond_lvl,
            **{r_name: _normalize_formality_reading(b.get(r_name)) for r_name in FORMALITY_READINGS},
            "formal_upgrade": _to_int(b.get("formal_upgrade")) or 0,
            "formal_upgrade_any": _to_int(b.get("formal_upgrade_any")) or (_to_int(b.get("formal_upgrade")) or 0),
            "price_obs__same_price_as_terms": _to_int(b.get("price_obs__same_price_as_terms")) or 0,
            "price_obs__same_price_as_new": _to_int(b.get("price_obs__same_price_as_new")) or 0,
            "live_lo": _to_int(b.get("live_lo")),
            "live_hi": _to_int(b.get("live_hi")),
            "live_point": _to_int(b.get("live_point")),
            "note": excel_schema.text(b.get("note")),
            "quote": excel_schema.text(b.get("quote")),
            "page": excel_schema.text(b.get("page")),
        })

    exits = []
    for p in part_rows:
        pid = excel_schema.text(p.get("party_id"))
        if pid and pid in partial_pids:
            partial_leak_details.append(f"participation row {p.get('row')} by scope_only_partial party {p.get('who')}")
        ev_lbl = excel_schema.text(p.get("event"))
        if ev_lbl not in excel_schema.EXIT_EVENTS:
            if _is_cohort_record(p):
                has_cohorts = True
            continue
        primary_u, alias_u = _extract_unit_keys(
            unit=p.get("unit"),
            who=p.get("who"),
            aliases=party_aliases.get(pid, ()),
        )
        role = party_roles.get(pid, "")
        is_coh = (role == "cohort") if role else _is_cohort_record(p)
        if is_coh:
            has_cohorts = True
        rnd_int = _to_int(p.get("round"))
        r_num = _to_int(p.get("row"))
        exits.append({
            "row": r_num if r_num is not None else excel_schema.text(p.get("row")),
            "process": _to_int(p.get("process")) or 1,
            "round": rnd_int if rnd_int is not None else (excel_schema.text(p.get("round")) or 0),
            "who": excel_schema.text(p.get("who")),
            "unit": primary_u,
            "unit_aliases": alias_u,
            "is_cohort": is_coh,
            "event": ev_lbl,
            "sort_date": _iso_date_str(p.get("sort_date")),
            "inferred": excel_schema.text(p.get("inferred")) == "Y" or bool(excel_schema.text(p.get("exit_inferred"))),
            "exit_actor": excel_schema.text(p.get("exit_actor")).casefold(),
            "exit_reason": excel_schema.text(p.get("exit_reason")),
            "exit_source": excel_schema.text(p.get("exit_source")),
            "c1_dropout": excel_schema.text(p.get("exit__inferred_as_dropout")),
            "c2_censoring": excel_schema.text(p.get("exit__inferred_as_censoring")),
            "live_lo": _to_int(p.get("live_lo")),
            "live_hi": _to_int(p.get("live_hi")),
            "quote": "",
            "page": "",
        })

    high_flags = sum(1 for af in audit_rows if excel_schema.text(af.get("priority")).casefold() == "high")
    underflow_count = sum(1 for af in audit_rows if excel_schema.text(af.get("code")) == "participation.underflow")
    for af in audit_rows:
        if excel_schema.text(af.get("code")) in _PARTIAL_LEAKAGE_FLAG_CODES:
            partial_leak_details.append(
                excel_schema.text(af.get("message")) or "partial-only candidate in participation without exit"
            )

    if not audit_rows and (folder / "manifest.json").is_file():
        with contextlib.suppress(OSError, ValueError):
            mdoc = _read_json(folder / "manifest.json")
            for rev in mdoc.get("review") or ():
                if not isinstance(rev, dict):
                    continue
                if rev.get("deal") and excel_schema.text(rev.get("deal")) != deal:
                    continue
                high_flags += 1
                iss = str(rev.get("issue") or "")
                if "partial-only candidate" in iss and "with no exit row" in iss:
                    partial_leak_details.append(iss)
                if "underflows live count below zero" in iss:
                    underflow_count += 1

    q_count = len(questions_rows)
    return {
        "deal": deal,
        "input_format": "layer3_csv",
        "source_path": str(folder),
        "derived_obj": None,
        "has_cohorts": has_cohorts,
        "underflow_count": underflow_count,
        "processes": processes,
        "rounds": rounds,
        "deadlines": deadlines,
        "bids": bids,
        "exits": exits,
        "participation": part_rows,
        "tier1_cell": {
            "pass1_valid": True,
            "repaired_once": False,
            "final_valid": True,
            "fk_error_count": 0,
            "mechanical_error_count": 0,
            "quote_checked": False,
            "quotes_total": 0,
            "quotes_matched": 0,
            "quote_match_rate": None,
            "partial_buyer_leakage_count": len(partial_leak_details),
            "partial_buyer_leakage_details": partial_leak_details,
            "fabricated_point_counts": 0,
            "cvr_merged_into_upfront": 0,
            "upfront_dropped_for_unquantified_cvr": 0,
            "heavy_from_regulatory_or_expiry": heavy_reg_or_expiry,
            "decision_violation_details": decision_details,
        },
        "operational_cell": {
            "high_priority_review_items": high_flags + q_count,
            "review_list_high_items": None,
            "questions_count": q_count,
            "high_audit_flags": high_flags,
            "mechanical_errors": 0,
            "review_metric_harmonized": False,
            "cost_usd": None,
            "elapsed_seconds": None,
            "repaired": False,
        },
    }


def _find_repo_filing_for_deal(deal: str) -> Path | None:
    manifest = PROJECT / "raw_filing" / "MANIFEST.csv"
    if not manifest.is_file():
        return None
    with contextlib.suppress(OSError, KeyError):
        with manifest.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                if (row.get("deal") or "").strip() == deal and row.get("file"):
                    candidate = PROJECT / "raw_filing" / row["file"].strip()
                    if candidate.is_file():
                        return candidate
    return None


def _load_normalized_source(
    path: Path,
    *,
    deal: str | None = None,
    filing_path: Path | None = None,
) -> dict[str, Any]:
    resolved = path.resolve()
    if resolved.is_dir():
        deals_in_dir = _discover_layer3_deals(resolved)
        slug = deal or (deals_in_dir[0] if len(deals_in_dir) == 1 else resolved.name)
        return _normalize_from_layer3_dir(resolved, slug)

    if not resolved.is_file():
        raise CompareError(f"source path does not exist: {resolved}")

    suffix = resolved.suffix.lower()
    if suffix == ".json":
        raw_doc = _read_json(resolved)
        inferred_slug = (
            deal
            or (raw_doc.get("deal", {}).get("slug") if isinstance(raw_doc, dict) and isinstance(raw_doc.get("deal"), dict) else None)
            or resolved.stem.removesuffix(".pre_repair")
        )
        eff_filing = filing_path if (filing_path and filing_path.is_file()) else None
        val_rep = ledger_validate.validate_ledger(raw_doc, filing_path=eff_filing, input_path=resolved)
        sibling_vdoc_path = resolved.parent / "validation_report.json"
        if not val_rep.quote_stats.checked and sibling_vdoc_path.is_file():
            with contextlib.suppress(OSError, ValueError):
                s_vdoc = _read_json(sibling_vdoc_path)
                s_qs = (s_vdoc.get("quote_stats") or {}) if isinstance(s_vdoc, dict) else {}
                if s_qs.get("checked") and s_vdoc.get("input_path") in (None, str(resolved)):
                    val_rep.quote_stats = ledger_validate.QuoteStats(
                        checked=True,
                        total_events=int(s_qs.get("total_events") or 0),
                        matched=int(s_qs.get("matched") or 0),
                        unmatched=int(s_qs.get("unmatched") or 0),
                    )
        derived = ledger_derive.derive_deal(raw_doc, slug=inferred_slug, source_path=str(resolved))
        return _normalize_from_json_derived(
            derived,
            raw_doc=raw_doc,
            val_report=val_rep,
            source_path=str(resolved),
        )

    if suffix == ".xlsx":
        slug = deal or derive_analysis.deal_from_name(resolved, None, derive_analysis.known_deals())[0]
        eff_filing = filing_path if (filing_path and filing_path.is_file()) else None
        return _normalize_from_xlsx(resolved, slug, filing_path=eff_filing)

    raise CompareError(f"unsupported source format {resolved} (expected .json, .xlsx, or Layer 3 CSV directory)")


# ---------------------------------------------------------------------------
# Cohort resolution (Familiar vs. Unseen vs. Backup vs. Other)
# ---------------------------------------------------------------------------
def _load_cohort_map(
    *,
    plan_doc: dict[str, Any] | None = None,
) -> dict[str, str]:
    mapping: dict[str, str] = {}
    config_candidates: list[Path] = []
    if isinstance(plan_doc, dict) and isinstance(plan_doc.get("arm_config"), dict):
        raw_cfg = plan_doc["arm_config"].get("path")
        if isinstance(raw_cfg, str) and raw_cfg.strip():
            config_candidates.append(Path(raw_cfg))
    config_candidates.append(PROJECT / "_dev" / "exp" / "arms_pilot.json")

    for cfg_path in config_candidates:
        if not cfg_path.is_file():
            continue
        with contextlib.suppress(OSError, ValueError):
            cfg = _read_json(cfg_path)
            pilot = cfg.get("pilot_deals") if isinstance(cfg, dict) else None
            if isinstance(pilot, dict):
                for slug in pilot.get("familiar") or ():
                    mapping[str(slug)] = "familiar"
                for slug in pilot.get("unseen") or ():
                    mapping[str(slug)] = "unseen"
                for slug in (pilot.get("backups") or pilot.get("backup") or ()):
                    mapping[str(slug)] = "backup"
                break

    if isinstance(plan_doc, dict):
        plan_cohorts = plan_doc.get("pilot_deals") or plan_doc.get("cohorts")
        if isinstance(plan_cohorts, dict):
            for key, norm_key in (("familiar", "familiar"), ("unseen", "unseen"), ("backups", "backup"), ("backup", "backup")):
                for slug in plan_cohorts.get(key) or ():
                    mapping[str(slug)] = norm_key
        for cell in plan_doc.get("cells") or ():
            if isinstance(cell, dict) and cell.get("deal") and cell.get("cohort") in ("familiar", "unseen", "backup", "other"):
                mapping[str(cell["deal"])] = str(cell["cohort"])
    return mapping


# ---------------------------------------------------------------------------
# Cross-arm deal comparison & discrepancy extraction
# ---------------------------------------------------------------------------
def _intervals_overlap(
    a_lo: int | None,
    a_hi: int | None,
    b_lo: int | None,
    b_hi: int | None,
) -> bool:
    lo1 = 0 if a_lo is None else a_lo
    lo2 = 0 if b_lo is None else b_lo
    hi1 = math.inf if a_hi is None else float(a_hi)
    hi2 = math.inf if b_hi is None else float(b_hi)
    return max(lo1, lo2) <= min(hi1, hi2)


def _fmt_price(bid: dict[str, Any]) -> str:
    lo, hi = bid.get("price_low"), bid.get("price_high")
    if lo is None and hi is None:
        return "unpriced"
    if lo is not None and hi is not None:
        return f"${lo:.2f}" if abs(lo - hi) <= 1e-6 else f"${lo:.2f}-${hi:.2f}"
    if lo is not None:
        return f">=${lo:.2f}"
    return f"<=${hi:.2f}"


def _fmt_live(lo: int | None, hi: int | None) -> str:
    if lo is None and hi is None:
        return "n/a"
    return f"[{0 if lo is None else lo}, {'open' if hi is None else hi}]"


def _fmt_citation(quote: Any, page: Any) -> str:
    q = excel_schema.text(quote)
    p = excel_schema.text(page)
    if q and p:
        prefix = "" if p.lower().startswith("p") else "p. "
        return f'"{q}" ({prefix}{p})'
    if q:
        return f'"{q}"'
    if p:
        return f"(p. {p})"
    return "—"


def _align_exits(
    left_exits: list[dict[str, Any]],
    right_exits: list[dict[str, Any]],
    *,
    max_date_gap_days: int = 31,
) -> dict[str, Any]:
    candidates: list[tuple[Any, int, int]] = []
    for i, le in enumerate(left_exits):
        ld = _parse_date(le.get("sort_date"))
        lp = _to_int(le.get("process")) or 1
        for j, re_row in enumerate(right_exits):
            rp = _to_int(re_row.get("process")) or 1
            if lp != rp:
                continue
            tier, _ = _bid_unit_match_tier(le, re_row)
            if tier == 0:
                continue
            rd = _parse_date(re_row.get("sort_date"))
            if ld is not None and rd is not None:
                gap = abs((ld - rd).days)
                if gap > max_date_gap_days and tier < 2:
                    continue
            else:
                gap = 0
            actor_mismatch = 0 if le.get("exit_actor") == re_row.get("exit_actor") else 1
            ev_mismatch = 0 if le.get("event") == re_row.get("event") else 1
            candidates.append(((-tier, actor_mismatch, gap, ev_mismatch, abs(i - j), i, j), i, j))

    matched: list[tuple[dict[str, Any], dict[str, Any]]] = []
    used_l: set[int] = set()
    used_r: set[int] = set()
    for _, i, j in sorted(candidates, key=lambda x: x[0]):
        if i in used_l or j in used_r:
            continue
        used_l.add(i)
        used_r.add(j)
        matched.append((left_exits[i], right_exits[j]))
    unmatched_l = [left_exits[i] for i in range(len(left_exits)) if i not in used_l]
    unmatched_r = [right_exits[j] for j in range(len(right_exits)) if j not in used_r]
    return {"matched": matched, "unmatched_left": unmatched_l, "unmatched_right": unmatched_r}


def _detect_cross_arm_decision_d_violations(
    unmatched_left: list[dict[str, Any]],
    unmatched_right: list[dict[str, Any]],
    *,
    price_tol: float = DEFAULT_PRICE_TOL,
    date_window_days: int = DEFAULT_DATE_WINDOW_DAYS,
) -> dict[str, Any]:
    """Detect candidate upfront CVR contamination or dropped upfront prices against reference."""
    tol = float(price_tol) + 1e-9
    cvr_merged = 0
    upfront_dropped = 0
    details: list[str] = []

    for lb in unmatched_left:
        l_win = _bid_date_window(lb)
        for rb in unmatched_right:
            tier, unit_lbl = _bid_unit_match_tier(lb, rb)
            if tier < 2:
                continue
            gap, _ = _date_window_gap(l_win, _bid_date_window(rb))
            if gap is None or gap > date_window_days:
                continue

            # Case 1: Reference has upfront P + quantified CVR C (package = P + C),
            # while Candidate put P + C directly into upfront with no CVR!
            if (
                lb.get("has_cvr")
                and lb.get("cvr_value") is not None
                and lb.get("package_low") is not None
                and not rb.get("has_cvr")
                and rb.get("price_low") is not None
            ):
                if abs(rb["price_low"] - lb["package_low"]) <= tol:
                    cvr_merged += 1
                    details.append(
                        f"{unit_lbl} ({rb.get('sort_date')}): upfront ${rb['price_low']:.2f} merges "
                        f"reference upfront ${lb['price_low']:.2f} + CVR ${lb['cvr_value']:.2f}"
                    )
                    break

            # Case 2: Reference has stated upfront price + unquantified CVR,
            # while Candidate dropped the upfront price to None!
            if (
                lb.get("price_low") is not None
                and lb.get("cvr_unquantified")
                and rb.get("price_low") is None
                and rb.get("price_high") is None
            ):
                upfront_dropped += 1
                details.append(
                    f"{unit_lbl} ({rb.get('sort_date')}): upfront price ${lb['price_low']:.2f} dropped on unquantified CVR bid"
                )
                break

    return {
        "cvr_merged_into_upfront": cvr_merged,
        "upfront_dropped_for_unquantified_cvr": upfront_dropped,
        "details": details,
    }


def _compare_deal_pair(
    deal: str,
    cohort: str,
    left: dict[str, Any],
    right: dict[str, Any],
) -> dict[str, Any]:
    """Compare one deal between reference ``left`` and candidate ``right`` on Layer 3 objects."""
    left_distinct = [b for b in left["bids"] if b["price_obs__same_price_as_terms"] == 1]
    right_distinct = [b for b in right["bids"] if b["price_obs__same_price_as_terms"] == 1]
    distinct_match = match_bids(left_distinct, right_distinct)
    all_match = match_bids(left["bids"], right["bids"], align_term_revisions=True)

    cross_d = _detect_cross_arm_decision_d_violations(
        all_match["unmatched_left"],
        all_match["unmatched_right"],
    )

    discrepancies: list[dict[str, Any]] = []

    def add_disc(
        category: str,
        subject: str,
        dimension: str,
        left_val: str,
        left_cite: str,
        right_val: str,
        right_cite: str,
    ) -> None:
        discrepancies.append({
            "deal": deal,
            "cohort": cohort,
            "category": category,
            "subject": subject,
            "dimension": dimension,
            "left_value": left_val,
            "left_citation": left_cite,
            "right_value": right_val,
            "right_citation": right_cite,
        })

    # Unmatched whole-company bids
    for lb in all_match["unmatched_left"]:
        add_disc(
            "bid_presence",
            f"{lb['who']} ({lb['sort_date'] or 'undated'})",
            "Whole-company bid",
            f"{_fmt_price(lb)} [{lb['T1'] or 'Unclear'}, obs={lb['price_obs__same_price_as_terms']}]",
            _fmt_citation(lb["quote"], lb["page"]),
            "Not recorded / unmatched",
            "—",
        )
    for rb in all_match["unmatched_right"]:
        add_disc(
            "bid_presence",
            f"{rb['who']} ({rb['sort_date'] or 'undated'})",
            "Whole-company bid",
            "Not recorded / unmatched",
            "—",
            f"{_fmt_price(rb)} [{rb['T1'] or 'Unclear'}, obs={rb['price_obs__same_price_as_terms']}]",
            _fmt_citation(rb["quote"], rb["page"]),
        )

    # Matched bid comparisons
    reading_pairs: dict[str, list[tuple[str, str]]] = {r: [] for r in FORMALITY_READINGS}
    all_cash_agree = 0
    all_cash_total = 0
    stock_agree = 0
    stock_total = 0
    live_overlap = 0
    live_exact = 0
    live_total = 0
    cohort_excess_obs = 0
    cohort_obs_total = 0

    heavy_tp = 0
    heavy_fp = 0
    heavy_fn = 0

    buyer_type_agree = 0
    buyer_type_total = 0

    t1_or_t1_t2_mismatches = 0

    # Winner buyer-type comparison
    l_acq_t = left["processes"][0]["acquirer_type_base"] if left["processes"] else ""
    r_acq_t = right["processes"][0]["acquirer_type_base"] if right["processes"] else ""
    if l_acq_t or r_acq_t:
        buyer_type_total += 1
        if l_acq_t == r_acq_t:
            buyer_type_agree += 1
        else:
            add_disc(
                "buyer_type",
                "Signed Acquirer",
                "Acquirer buyer type",
                l_acq_t or "None",
                "—",
                r_acq_t or "None",
                "—",
            )

    deal_has_cohorts = bool(left["has_cohorts"] or right["has_cohorts"])

    for m in all_match["matched"]:
        lb = m["left"]
        rb = m["right"]
        subj = f"{lb['who']} ({lb['sort_date'] or rb['sort_date'] or 'undated'}, {_fmt_price(lb)})"
        l_cite = _fmt_citation(lb["quote"], lb["page"])
        r_cite = _fmt_citation(rb["quote"], rb["page"])

        # Formality readings
        for r_name in FORMALITY_READINGS:
            lv, rv = lb[r_name], rb[r_name]
            if lv or rv:
                reading_pairs[r_name].append((lv or "Missing", rv or "Missing"))
        if lb["T1"] != rb["T1"] or lb["T1_T2"] != rb["T1_T2"]:
            t1_or_t1_t2_mismatches += 1
            add_disc(
                "formality",
                subj,
                "T1 / T1_T2 Formality",
                f"T0={lb['T0'] or '?'}, Cond={lb['conditions'] or '?'}, T1={lb['T1'] or '?'}, T1_T2={lb['T1_T2'] or '?'}",
                l_cite,
                f"T0={rb['T0'] or '?'}, Cond={rb['conditions'] or '?'}, T1={rb['T1'] or '?'}, T1_T2={rb['T1_T2'] or '?'}",
                r_cite,
            )

        # Heavy conditions
        l_heavy = lb["conditions"] == "Heavy"
        r_heavy = rb["conditions"] == "Heavy"
        if l_heavy and r_heavy:
            heavy_tp += 1
        elif not l_heavy and r_heavy:
            heavy_fp += 1
            add_disc("conditions_heavy", subj, "Conditions (Heavy)", lb["conditions"] or "Unclear", l_cite, rb["conditions"] or "Heavy", r_cite)
        elif l_heavy and not r_heavy:
            heavy_fn += 1
            add_disc("conditions_heavy", subj, "Conditions (Heavy)", lb["conditions"] or "Heavy", l_cite, rb["conditions"] or "Unclear", r_cite)

        # Formal upgrade mismatch
        if lb["formal_upgrade"] != rb["formal_upgrade"]:
            add_disc(
                "formal_upgrade",
                subj,
                "Same-price formal_upgrade",
                str(lb["formal_upgrade"]),
                l_cite,
                str(rb["formal_upgrade"]),
                r_cite,
            )

        # Consideration: all_cash & stock_pct
        # On a matched non-price term revision (unpriced condition-only vs. same-offer reaffirmation),
        # the reaffirmation inherits Stock % from its root offer while the unpriced side often leaves
        # Stock % as Not stated; only score a mismatch when both sides state consideration or both are silent.
        skip_inherited_stock = (
            m.get("match_kind") == "term_revision"
            and (lb["stock_canonical"][0] == "not_stated") != (rb["stock_canonical"][0] == "not_stated")
        )
        if not skip_inherited_stock:
            all_cash_total += 1
            if lb["all_cash"] == rb["all_cash"]:
                all_cash_agree += 1
            else:
                add_disc("consideration_cash", subj, "all_cash", str(lb["all_cash"]), l_cite, str(rb["all_cash"]), r_cite)

            stock_total += 1
            if _stocks_agree(lb["stock_canonical"], rb["stock_canonical"]):
                stock_agree += 1
            elif lb["all_cash"] == rb["all_cash"]:
                add_disc("consideration_stock", subj, "Stock %", str(lb["stock_canonical"]), l_cite, str(rb["stock_canonical"]), r_cite)

        # CVR mismatch on matched bid
        if lb["has_cvr"] != rb["has_cvr"] or (
            lb["has_cvr"] and rb["has_cvr"] and (
                lb["cvr_unquantified"] != rb["cvr_unquantified"]
                or (
                    lb["cvr_value"] is not None
                    and rb["cvr_value"] is not None
                    and abs(lb["cvr_value"] - rb["cvr_value"]) > DEFAULT_PRICE_TOL + 1e-9
                )
            )
        ):
            add_disc(
                "consideration_cvr",
                subj,
                "CVR / Earnout",
                f"cvr={lb['has_cvr']}, max={lb['cvr_value']}, unq={lb['cvr_unquantified']}",
                l_cite,
                f"cvr={rb['has_cvr']}, max={rb['cvr_value']}, unq={rb['cvr_unquantified']}",
                r_cite,
            )

        # Competition: live rival counts [live_lo, live_hi]
        live_total += 1
        ov = _intervals_overlap(lb["live_lo"], lb["live_hi"], rb["live_lo"], rb["live_hi"])
        ex = (lb["live_lo"] == rb["live_lo"]) and (lb["live_hi"] == rb["live_hi"])
        if ov:
            live_overlap += 1
        else:
            add_disc(
                "competition_bounds",
                subj,
                "Live rival interval [live_lo, live_hi]",
                _fmt_live(lb["live_lo"], lb["live_hi"]),
                l_cite,
                _fmt_live(rb["live_lo"], rb["live_hi"]),
                r_cite,
            )
        if ex:
            live_exact += 1

        if deal_has_cohorts:
            cohort_obs_total += 1
            if lb["live_hi"] is not None and rb["live_lo"] is not None and rb["live_lo"] > lb["live_hi"]:
                cohort_excess_obs += 1

        # Formal bidder buyer-type check
        if lb["T0"] == "Formal" or rb["T0"] == "Formal":
            buyer_type_total += 1
            if lb["type"] == rb["type"] and lb["type"] != "":
                buyer_type_agree += 1
            else:
                add_disc("buyer_type", subj, "Formal bidder type", lb["type"] or "Unknown", l_cite, rb["type"] or "Unknown", r_cite)

    # CVR recall/precision across deal
    left_cvr_total = sum(1 for b in left["bids"] if b["has_cvr"])
    right_cvr_total = sum(1 for b in right["bids"] if b["has_cvr"])
    cvr_tp = sum(1 for m in all_match["matched"] if m["left"]["has_cvr"] and m["right"]["has_cvr"])
    matched_left_ids = {m["left_index"] for m in all_match["matched"]}
    missed_unq_cvr = sum(
        1 for m in all_match["matched"] if m["left"]["cvr_unquantified"] and not m["right"]["has_cvr"]
    ) + sum(
        1 for idx, b in enumerate(left["bids"]) if idx not in matched_left_ids and b["cvr_unquantified"]
    )

    # Formal upgrade recall across deal
    fu_left_total = sum(1 for b in left["bids"] if b["formal_upgrade"] == 1)
    fu_right_total = sum(1 for b in right["bids"] if b["formal_upgrade"] == 1)
    fu_tp = sum(
        1 for m in all_match["matched"]
        if m["left"]["formal_upgrade"] == 1 and m["right"]["formal_upgrade"] == 1
    )

    # Architecture & Deadlines
    l_pcount = len(left["processes"])
    r_pcount = len(right["processes"])
    proc_match = int(l_pcount == r_pcount)
    if not proc_match:
        add_disc("architecture_processes", f"Deal {deal}", "Process count", str(l_pcount), "—", str(r_pcount), "—")

    l_rounds_map = {(r["process"], r["round"]): r for r in left["rounds"]}
    r_rounds_map = {(r["process"], r["round"]): r for r in right["rounds"]}
    exact_round_match = int(set(l_rounds_map) == set(r_rounds_map))
    if not exact_round_match:
        add_disc(
            "architecture_rounds",
            f"Deal {deal}",
            "Numbered rounds (process, round)",
            ", ".join(f"P{p}R{rn}" for p, rn in sorted(l_rounds_map)) or "none",
            "—",
            ", ".join(f"P{p}R{rn}" for p, rn in sorted(r_rounds_map)) or "none",
            "—",
        )

    finality_agree = 0
    finality_total = 0
    deadline_agree = 0
    deadline_total = 0
    finality_mismatches = 0

    for rkey in sorted(set(l_rounds_map) & set(r_rounds_map)):
        lr = l_rounds_map[rkey]
        rr = r_rounds_map[rkey]
        finality_total += 1
        if lr["is_final"] == rr["is_final"]:
            finality_agree += 1
        else:
            finality_mismatches += 1
            add_disc(
                "architecture_finality",
                f"P{rkey[0]}R{rkey[1]} (opened {lr['opened'] or rr['opened'] or 'n/a'})",
                "Substantive round finality",
                f"{lr['finality']} (final={lr['is_final']})",
                "—",
                f"{rr['finality']} (final={rr['is_final']})",
                "—",
            )

        l_dls = lr["deadline_classes"]
        r_dls = rr["deadline_classes"]
        slots = max(len(l_dls), len(r_dls))
        for pos in range(slots):
            deadline_total += 1
            lc = l_dls[pos] if pos < len(l_dls) else "missing_slot"
            rc = r_dls[pos] if pos < len(r_dls) else "missing_slot"
            if lc == rc:
                deadline_agree += 1
            else:
                add_disc(
                    "architecture_deadlines",
                    f"P{rkey[0]}R{rkey[1]} deadline #{pos + 1}",
                    "Deadline enforcement class",
                    lc,
                    "—",
                    rc,
                    "—",
                )

    if not l_rounds_map and not r_rounds_map:
        l_d0 = left["deadlines"][0]["deadline_class"] if left["deadlines"] else "no_deadline"
        r_d0 = right["deadlines"][0]["deadline_class"] if right["deadlines"] else "no_deadline"
        deadline_total += 1
        if l_d0 == r_d0:
            deadline_agree += 1
        else:
            add_disc("architecture_deadlines", f"Deal {deal} (0 rounds)", "Deadline class", l_d0, "—", r_d0, "—")

    # Exits & Selection (Decision C)
    exit_alignment = _align_exits(left["exits"], right["exits"])
    aligned_exits = exit_alignment["matched"]
    unmatched_l_exits = exit_alignment["unmatched_left"]
    unmatched_r_exits = exit_alignment["unmatched_right"]

    intrinsic_actor_leak = 0
    for ex in right["exits"]:
        if ex["exit_actor"] == "bidder" and (ex["c1_dropout"] == "target_exclusion" or ex["c2_censoring"] == "target_exclusion"):
            intrinsic_actor_leak += 1
        elif ex["exit_actor"] == "target" and (ex["c1_dropout"] != "target_exclusion" or ex["c2_censoring"] != "target_exclusion"):
            intrinsic_actor_leak += 1

    cross_actor_mismatches = 0
    c1_agree = 0
    c2_agree = 0
    c1_c2_agree = 0
    for le, re_row in aligned_exits:
        subj = f"{le['who']} ({le['sort_date'] or re_row['sort_date'] or 'undated'})"
        l_cite = _fmt_citation(le["quote"], le["page"])
        r_cite = _fmt_citation(re_row["quote"], re_row["page"])
        if le["exit_actor"] != re_row["exit_actor"]:
            cross_actor_mismatches += 1
            add_disc(
                "exit_actor",
                subj,
                "Exit actor (Decision C)",
                f"{le['event']} ({le['exit_actor']}: C1={le['c1_dropout']}, C2={le['c2_censoring']})",
                l_cite,
                f"{re_row['event']} ({re_row['exit_actor']}: C1={re_row['c1_dropout']}, C2={re_row['c2_censoring']})",
                r_cite,
            )
        elif (le["c1_dropout"], le["c2_censoring"]) != (re_row["c1_dropout"], re_row["c2_censoring"]):
            add_disc(
                "exit_coding",
                subj,
                "Decision C (C1/C2 exit coding)",
                f"{le['event']} (inferred={le['inferred']}, C1={le['c1_dropout']}, C2={le['c2_censoring']})",
                l_cite,
                f"{re_row['event']} (inferred={re_row['inferred']}, C1={re_row['c1_dropout']}, C2={re_row['c2_censoring']})",
                r_cite,
            )
        if le["c1_dropout"] == re_row["c1_dropout"]:
            c1_agree += 1
        if le["c2_censoring"] == re_row["c2_censoring"]:
            c2_agree += 1
        if le["c1_dropout"] == re_row["c1_dropout"] and le["c2_censoring"] == re_row["c2_censoring"]:
            c1_c2_agree += 1

    for le in unmatched_l_exits:
        add_disc(
            "exit_presence",
            f"{le['who']} ({le['sort_date'] or 'undated'})",
            "Exit event",
            f"{le['event']} (inferred={le['inferred']}, C1={le['c1_dropout']}, C2={le['c2_censoring']})",
            _fmt_citation(le["quote"], le["page"]),
            "No aligned exit",
            "—",
        )
    for re_row in unmatched_r_exits:
        add_disc(
            "exit_presence",
            f"{re_row['who']} ({re_row['sort_date'] or 'undated'})",
            "Exit event",
            "No aligned exit",
            "—",
            f"{re_row['event']} (inferred={re_row['inferred']}, C1={re_row['c1_dropout']}, C2={re_row['c2_censoring']})",
            _fmt_citation(re_row["quote"], re_row["page"]),
        )

    left_inferred_total = sum(1 for le in left["exits"] if le["inferred"])
    inferred_recalled = sum(1 for le, _ in aligned_exits if le["inferred"])

    # Deal-level T1/T1_T2 agreement & Arm B spot-check disagreement score
    t1_pairs = reading_pairs["T1"]
    t1_t2_pairs = reading_pairs["T1_T2"]
    deal_t1_acc = (sum(1 for a, b in t1_pairs if a == b) / len(t1_pairs)) if t1_pairs else 1.0
    deal_t1_t2_acc = (sum(1 for a, b in t1_t2_pairs if a == b) / len(t1_t2_pairs)) if t1_t2_pairs else 1.0
    deal_c1_c2_acc = (c1_c2_agree / len(aligned_exits)) if aligned_exits else (1.0 if not (unmatched_l_exits or unmatched_r_exits) else 0.0)

    trigger_reasons: list[str] = []
    if deal_t1_acc < 0.90 or deal_t1_t2_acc < 0.90 or t1_or_t1_t2_mismatches > 0:
        trigger_reasons.append(
            f"T1/T1_T2 disagreement ({t1_or_t1_t2_mismatches} bid(s); T1={deal_t1_acc:.1%}, T1_T2={deal_t1_t2_acc:.1%})"
        )
    if not exact_round_match or finality_mismatches > 0:
        trigger_reasons.append(
            f"round architecture disagreement (rounds {len(l_rounds_map)} vs {len(r_rounds_map)}, finality diffs={finality_mismatches})"
        )
    if cross_actor_mismatches > 0 or unmatched_l_exits or unmatched_r_exits or deal_c1_c2_acc < 0.88:
        trigger_reasons.append(
            f"exit disagreement (actor diffs={cross_actor_mismatches}, unaligned={len(unmatched_l_exits) + len(unmatched_r_exits)}, C1/C2={deal_c1_c2_acc:.1%})"
        )

    material_score = (
        3.0 * t1_or_t1_t2_mismatches
        + 3.0 * abs(len(l_rounds_map) - len(r_rounds_map))
        + 2.5 * finality_mismatches
        + 3.0 * cross_actor_mismatches
        + 1.5 * (len(unmatched_l_exits) + len(unmatched_r_exits))
        + 2.0 * (len(distinct_match["unmatched_left"]) + len(distinct_match["unmatched_right"]))
    )

    return {
        "deal": deal,
        "cohort": cohort,
        "counts": {
            "distinct_left": len(left_distinct),
            "distinct_right": len(right_distinct),
            "distinct_matched": len(distinct_match["matched"]),
            "all_bids_left": len(left["bids"]),
            "all_bids_right": len(right["bids"]),
            "all_bids_matched": len(all_match["matched"]),
            "all_cash_agree": all_cash_agree,
            "all_cash_total": all_cash_total,
            "stock_agree": stock_agree,
            "stock_total": stock_total,
            "cvr_left": left_cvr_total,
            "cvr_right": right_cvr_total,
            "cvr_tp": cvr_tp,
            "missed_unquantified_cvr": missed_unq_cvr,
            "live_overlap": live_overlap,
            "live_exact": live_exact,
            "live_total": live_total,
            "cohort_excess_obs": cohort_excess_obs + right["underflow_count"],
            "cohort_obs_total": max(cohort_obs_total, right["underflow_count"]),
            "buyer_type_agree": buyer_type_agree,
            "buyer_type_total": buyer_type_total,
            "heavy_tp": heavy_tp,
            "heavy_fp": heavy_fp,
            "heavy_fn": heavy_fn,
            "fu_left": fu_left_total,
            "fu_right": fu_right_total,
            "fu_tp": fu_tp,
            "process_match": proc_match,
            "exact_round_match": exact_round_match,
            "finality_agree": finality_agree,
            "finality_total": finality_total,
            "deadline_agree": deadline_agree,
            "deadline_total": deadline_total,
            "aligned_exits": len(aligned_exits),
            "unmatched_exits_left": len(unmatched_l_exits),
            "unmatched_exits_right": len(unmatched_r_exits),
            "cross_actor_leak": intrinsic_actor_leak + cross_actor_mismatches,
            "inferred_exits_left": left_inferred_total,
            "inferred_exits_recalled": inferred_recalled,
            "c1_agree": c1_agree,
            "c2_agree": c2_agree,
            "c1_c2_agree": c1_c2_agree,
        },
        "reading_pairs": reading_pairs,
        "cross_arm_decision_d": cross_d,
        "left_operational": left["operational_cell"],
        "right_operational": right["operational_cell"],
        "discrepancies": discrepancies,
        "material_disagreement_score": round(material_score, 3),
        "arm_b_trigger_reasons": trigger_reasons,
    }


def _prf(tp: int, n_left: int, n_right: int) -> dict[str, Any]:
    if n_left == 0 and n_right == 0:
        return {
            "matched": 0,
            "reference_count": 0,
            "candidate_count": 0,
            "recall": None,
            "precision": None,
            "f1": None,
            "status": "insufficient_evidence",
        }
    rec = (tp / n_left) if n_left > 0 else 1.0
    prec = (tp / n_right) if n_right > 0 else 0.0
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "matched": tp,
        "reference_count": n_left,
        "candidate_count": n_right,
        "recall": round(rec, 6),
        "precision": round(prec, 6),
        "f1": round(f1, 6),
        "status": "evaluated",
    }


def _rate(num: int, den: int, *, empty_default: float | None = 1.0) -> float | None:
    return round(num / den, 6) if den > 0 else empty_default


def _aggregate_cohort_deals(cohort_name: str, deal_results: list[dict[str, Any]]) -> dict[str, Any]:
    n_deals = len(deal_results)
    tot: Counter[str] = Counter()
    reading_pairs: dict[str, list[tuple[str, str]]] = {r: [] for r in FORMALITY_READINGS}

    for dr in deal_results:
        for k, v in dr["counts"].items():
            tot[k] += int(v)
        for r_name in FORMALITY_READINGS:
            reading_pairs[r_name].extend(dr["reading_pairs"][r_name])

    readings_out: dict[str, dict[str, Any]] = {}
    for r_name in FORMALITY_READINGS:
        pairs = reading_pairs[r_name]
        ag = sum(1 for a, b in pairs if a == b)
        readings_out[r_name] = {
            "agree": ag,
            "compared": len(pairs),
            "agreement": _rate(ag, len(pairs), empty_default=None),
            "kappa": cohens_kappa(pairs),
        }

    h_tp, h_fp, h_fn = tot["heavy_tp"], tot["heavy_fp"], tot["heavy_fn"]
    if (h_tp + h_fp + h_fn) == 0:
        h_rec: float | None = None
        h_prec: float | None = None
        h_f1: float | None = None
        h_status = "insufficient_evidence"
    else:
        h_rec = round(h_tp / (h_tp + h_fn), 6) if (h_tp + h_fn) > 0 else 1.0
        h_prec = round(h_tp / (h_tp + h_fp), 6) if (h_tp + h_fp) > 0 else 0.0
        h_f1 = round(2.0 * h_prec * h_rec / (h_prec + h_rec), 6) if (h_prec + h_rec) > 0 else 0.0
        h_status = "evaluated"

    fu_stats = _prf(tot["fu_tp"], tot["fu_left"], tot["fu_right"])
    cvr_stats = _prf(tot["cvr_tp"], tot["cvr_left"], tot["cvr_right"])

    exit_den = tot["aligned_exits"]
    total_exit_slots = tot["aligned_exits"] + tot["unmatched_exits_left"] + tot["unmatched_exits_right"]
    leak_rate = round(tot["cross_actor_leak"] / max(1, exit_den if exit_den > 0 else total_exit_slots), 6) if (exit_den > 0 or tot["cross_actor_leak"] > 0) else 0.0

    l_rev = [dr["left_operational"]["high_priority_review_items"] for dr in deal_results]
    r_rev = [dr["right_operational"]["high_priority_review_items"] for dr in deal_results]
    l_rl = [dr["left_operational"]["review_list_high_items"] for dr in deal_results if dr["left_operational"].get("review_list_high_items") is not None]
    r_rl = [dr["right_operational"]["review_list_high_items"] for dr in deal_results if dr["right_operational"].get("review_list_high_items") is not None]
    l_q = [dr["left_operational"]["questions_count"] for dr in deal_results]
    r_q = [dr["right_operational"]["questions_count"] for dr in deal_results]
    l_cost = [dr["left_operational"]["cost_usd"] for dr in deal_results if dr["left_operational"]["cost_usd"] is not None]
    r_cost = [dr["right_operational"]["cost_usd"] for dr in deal_results if dr["right_operational"]["cost_usd"] is not None]
    l_lat = [dr["left_operational"]["elapsed_seconds"] for dr in deal_results if dr["left_operational"]["elapsed_seconds"] is not None]
    r_lat = [dr["right_operational"]["elapsed_seconds"] for dr in deal_results if dr["right_operational"]["elapsed_seconds"] is not None]
    r_rep = [1 if dr["right_operational"]["repaired"] else 0 for dr in deal_results]
    rev_harmonized = bool(
        deal_results
        and all(
            dr["left_operational"].get("review_metric_harmonized")
            and dr["right_operational"].get("review_metric_harmonized")
            for dr in deal_results
        )
    )

    return {
        "cohort": cohort_name,
        "deal_count": n_deals,
        "deals": [dr["deal"] for dr in deal_results],
        "distinct_upfront_bids": _prf(tot["distinct_matched"], tot["distinct_left"], tot["distinct_right"]),
        "all_whole_company_bids": _prf(tot["all_bids_matched"], tot["all_bids_left"], tot["all_bids_right"]),
        "consideration": {
            "all_cash_agreement": _rate(tot["all_cash_agree"], tot["all_cash_total"], empty_default=None),
            "all_cash_compared": tot["all_cash_total"],
            "stock_pct_agreement": _rate(tot["stock_agree"], tot["stock_total"], empty_default=None),
            "stock_pct_compared": tot["stock_total"],
            "cvr_detection": {
                **cvr_stats,
                "missed_unquantified_cvr_count": tot["missed_unquantified_cvr"],
            },
        },
        "competition": {
            "live_interval_overlap_rate": _rate(tot["live_overlap"], tot["live_total"], empty_default=None),
            "live_exact_match_rate": _rate(tot["live_exact"], tot["live_total"], empty_default=None),
            "live_compared": tot["live_total"],
            "cohort_double_count_rate": _rate(tot["cohort_excess_obs"], tot["cohort_obs_total"], empty_default=0.0),
            "cohort_observations": tot["cohort_obs_total"],
            "winner_formal_buyer_type_agreement": _rate(tot["buyer_type_agree"], tot["buyer_type_total"], empty_default=None),
            "buyer_type_compared": tot["buyer_type_total"],
        },
        "formality_conditions": {
            "readings": readings_out,
            "T0_agreement": readings_out["T0"]["agreement"],
            "T1_agreement": readings_out["T1"]["agreement"],
            "T1u_agreement": readings_out["T1u"]["agreement"],
            "T2_agreement": readings_out["T2"]["agreement"],
            "T1_T2_agreement": readings_out["T1_T2"]["agreement"],
            "T3_agreement": readings_out["T3"]["agreement"],
            "kappa_T1": readings_out["T1"]["kappa"],
            "kappa_T1_T2": readings_out["T1_T2"]["kappa"],
            "heavy_conditions": {
                "tp": h_tp,
                "fp": h_fp,
                "fn": h_fn,
                "recall": h_rec,
                "precision": h_prec,
                "f1": h_f1,
                "status": h_status,
            },
            "formal_upgrade": fu_stats,
        },
        "architecture_deadlines": {
            "process_count_match_rate": _rate(tot["process_match"], n_deals, empty_default=None),
            "process_count_exact_deals": tot["process_match"],
            "process_misses": max(0, n_deals - tot["process_match"]),
            "exact_round_count_match_rate": _rate(tot["exact_round_match"], n_deals, empty_default=None),
            "exact_round_count_deals": tot["exact_round_match"],
            "round_count_misses": max(0, n_deals - tot["exact_round_match"]),
            "binary_finality_agreement": _rate(tot["finality_agree"], tot["finality_total"], empty_default=None),
            "finality_rounds_compared": tot["finality_total"],
            "deadline_class_agreement": _rate(tot["deadline_agree"], tot["deadline_total"], empty_default=None),
            "deadlines_compared": tot["deadline_total"],
        },
        "exits_selection": {
            "aligned_exits": tot["aligned_exits"],
            "unmatched_reference_exits": tot["unmatched_exits_left"],
            "unmatched_candidate_exits": tot["unmatched_exits_right"],
            "cross_actor_leakage_count": tot["cross_actor_leak"],
            "cross_actor_leakage_rate": leak_rate,
            "inferred_exit_recall": _rate(tot["inferred_exits_recalled"], tot["inferred_exits_left"], empty_default=None),
            "inferred_exit_status": "evaluated" if tot["inferred_exits_left"] > 0 else "insufficient_evidence",
            "inferred_exits_reference": tot["inferred_exits_left"],
            "c1_dropout_agreement": _rate(tot["c1_agree"], exit_den, empty_default=None if total_exit_slots == 0 else 0.0),
            "c2_censoring_agreement": _rate(tot["c2_agree"], exit_den, empty_default=None if total_exit_slots == 0 else 0.0),
            "c1_c2_coding_agreement": _rate(tot["c1_c2_agree"], exit_den, empty_default=None if total_exit_slots == 0 else 0.0),
        },
        "operational": {
            "review_metric_harmonized": rev_harmonized,
            "reference_mean_high_priority_review_items": round(statistics.mean(l_rev), 3) if l_rev else None,
            "candidate_mean_high_priority_review_items": round(statistics.mean(r_rev), 3) if r_rev else None,
            "reference_mean_review_list_high_items": round(statistics.mean(l_rl), 3) if l_rl else None,
            "candidate_mean_review_list_high_items": round(statistics.mean(r_rl), 3) if r_rl else None,
            "reference_mean_questions": round(statistics.mean(l_q), 3) if l_q else None,
            "candidate_mean_questions": round(statistics.mean(r_q), 3) if r_q else None,
            "reference_mean_cost_usd": round(statistics.mean(l_cost), 4) if l_cost else None,
            "candidate_mean_cost_usd": round(statistics.mean(r_cost), 4) if r_cost else None,
            "reference_mean_latency_seconds": round(statistics.mean(l_lat), 2) if l_lat else None,
            "candidate_mean_latency_seconds": round(statistics.mean(r_lat), 2) if r_lat else None,
            "candidate_repair_rate": round(statistics.mean(r_rep), 4) if r_rep else 0.0,
        },
    }


def _aggregate_arm_tier1(
    arm_id: str,
    cells: list[dict[str, Any]],
    *,
    total_planned_cells: int | None = None,
    cross_arm_d_by_deal: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    planned = total_planned_cells if (total_planned_cells is not None and total_planned_cells >= len(cells)) else len(cells)
    pass1_valid_n = sum(1 for c in cells if c["tier1_cell"]["pass1_valid"])
    repaired_once_n = sum(1 for c in cells if c["tier1_cell"]["repaired_once"])
    final_valid_n = sum(1 for c in cells if c["tier1_cell"]["final_valid"])
    fk_errors = sum(int(c["tier1_cell"]["fk_error_count"]) for c in cells)
    mech_errors = sum(int(c["tier1_cell"]["mechanical_error_count"]) for c in cells)

    q_checked_cells = [c for c in cells if c["tier1_cell"]["quote_checked"]]
    q_total = sum(int(c["tier1_cell"]["quotes_total"]) for c in q_checked_cells)
    q_matched = sum(int(c["tier1_cell"]["quotes_matched"]) for c in q_checked_cells)
    if q_checked_cells and q_total > 0:
        q_rate: float | None = round(q_matched / q_total, 6)
    elif q_checked_cells:
        rates = [c["tier1_cell"]["quote_match_rate"] for c in q_checked_cells if c["tier1_cell"]["quote_match_rate"] is not None]
        q_rate = round(statistics.mean(rates), 6) if rates else None
    else:
        q_rate = None

    partial_leak = sum(int(c["tier1_cell"]["partial_buyer_leakage_count"]) for c in cells)
    partial_details = [d for c in cells for d in c["tier1_cell"]["partial_buyer_leakage_details"]]

    fab_counts = sum(int(c["tier1_cell"]["fabricated_point_counts"]) for c in cells)
    cvr_merged = sum(int(c["tier1_cell"]["cvr_merged_into_upfront"]) for c in cells)
    upfront_dropped = sum(int(c["tier1_cell"]["upfront_dropped_for_unquantified_cvr"]) for c in cells)
    heavy_reg = sum(int(c["tier1_cell"]["heavy_from_regulatory_or_expiry"]) for c in cells)
    decision_details = [d for c in cells for d in c["tier1_cell"]["decision_violation_details"]]

    if cross_arm_d_by_deal:
        for d_slug, cd in cross_arm_d_by_deal.items():
            cvr_merged += int(cd.get("cvr_merged_into_upfront") or 0)
            upfront_dropped += int(cd.get("upfront_dropped_for_unquantified_cvr") or 0)
            for msg in cd.get("details") or ():
                decision_details.append(f"{d_slug}: {msg}")

    return {
        "arm_id": arm_id,
        "planned_cells": planned,
        "loaded_cells": len(cells),
        "pass1_valid_count": pass1_valid_n,
        "repaired_once_count": repaired_once_n,
        "final_valid_count": final_valid_n,
        "pass1_valid_rate": _rate(pass1_valid_n, planned, empty_default=1.0),
        "final_valid_rate": _rate(final_valid_n, planned, empty_default=1.0),
        "fk_error_count": fk_errors,
        "mechanical_error_count": mech_errors,
        "quote_checked": bool(q_checked_cells),
        "quotes_total": q_total,
        "quotes_matched": q_matched,
        "verbatim_quote_match_rate": q_rate,
        "hallucinations_count": 0,
        "partial_buyer_leakage_count": partial_leak,
        "partial_buyer_leakage_details": partial_details,
        "fabricated_point_counts": fab_counts,
        "cvr_merged_into_upfront": cvr_merged,
        "upfront_dropped_for_unquantified_cvr": upfront_dropped,
        "heavy_from_regulatory_or_expiry": heavy_reg,
        "hard_decision_violations_total": fab_counts + cvr_merged + upfront_dropped + heavy_reg,
        "decision_violation_details": decision_details,
    }


def _aggregate_arm_operational(arm_id: str, cells: list[dict[str, Any]], *, planned_cells: int | None = None) -> dict[str, Any]:
    revs = [c["operational_cell"]["high_priority_review_items"] for c in cells]
    rls = [c["operational_cell"]["review_list_high_items"] for c in cells if c["operational_cell"].get("review_list_high_items") is not None]
    qs = [c["operational_cell"]["questions_count"] for c in cells]
    flags = [c["operational_cell"]["high_audit_flags"] for c in cells]
    mechs = [c["operational_cell"].get("mechanical_errors", 0) for c in cells]
    costs = [c["operational_cell"]["cost_usd"] for c in cells if c["operational_cell"]["cost_usd"] is not None]
    lats = [c["operational_cell"]["elapsed_seconds"] for c in cells if c["operational_cell"]["elapsed_seconds"] is not None]
    reps = [1 if c["operational_cell"]["repaired"] else 0 for c in cells]
    return {
        "arm_id": arm_id,
        "planned_cells": planned_cells if planned_cells is not None else len(cells),
        "completed_cells": len(cells),
        "mean_high_priority_review_items": round(statistics.mean(revs), 3) if revs else None,
        "mean_review_list_high_items": round(statistics.mean(rls), 3) if rls else None,
        "mean_questions": round(statistics.mean(qs), 3) if qs else None,
        "mean_high_audit_flags": round(statistics.mean(flags), 3) if flags else None,
        "mean_mechanical_errors": round(statistics.mean(mechs), 3) if mechs else None,
        "mean_cost_usd": round(statistics.mean(costs), 4) if costs else None,
        "total_cost_usd": round(sum(costs), 4) if costs else None,
        "mean_latency_seconds": round(statistics.mean(lats), 2) if lats else None,
        "repair_rate": round(statistics.mean(reps), 4) if reps else 0.0,
    }


# ---------------------------------------------------------------------------
# Alex Ground-Truth Integration (delegating strictly to compare_alex.py SSOT)
# ---------------------------------------------------------------------------
def _write_derived_deal_temp_layer3(derived: ledger_derive.DerivedDeal, folder: Path) -> None:
    """Materialize Layer 3 CSVs for one DerivedDeal so compare_alex.compare reads it natively."""
    csv_map = (
        ("deal.csv", ledger_derive.PROCESS_COLUMNS, derived.processes),
        ("parties.csv", ledger_derive.PARTY_COLUMNS, derived.parties),
        ("rounds.csv", ledger_derive.ROUND_COLUMNS, derived.rounds),
        ("deadlines.csv", ledger_derive.DEADLINE_COLUMNS, derived.deadlines),
        ("bids.csv", ledger_derive.BID_COLUMNS, derived.bids),
        ("participation.csv", ledger_derive.PARTICIPATION_COLUMNS, derived.participation),
        ("events.csv", ledger_derive.EVENT_COLUMNS, derived.events),
    )
    for fname, columns, rows in csv_map:
        with (folder / fname).open("w", encoding="utf-8", newline="\n") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            for r in rows:
                writer.writerow({c: ledger_derive.cell(r.get(c)) for c in columns})
    _write_json_lf(
        folder / "manifest.json",
        {"deal": derived.slug, "schema_version": derived.schema_version},
    )


def _evaluate_alex_for_norm(
    norm: dict[str, Any],
    *,
    alex_file: Path,
    seed_file: Path,
) -> dict[str, Any]:
    deal = norm["deal"]
    fmt = norm["input_format"]
    try:
        if fmt in ("xlsx", "layer3_csv"):
            res = compare_alex.compare(Path(norm["source_path"]), deal, alex_file, seed_file)
        else:
            derived_obj = norm.get("derived_obj")
            if derived_obj is None:
                derived_obj = ledger_derive.derive_file(norm["source_path"], slug=deal)
            with tempfile.TemporaryDirectory(prefix="sec-alex-l3-") as tmp:
                tdir = Path(tmp)
                _write_derived_deal_temp_layer3(derived_obj, tdir)
                res = compare_alex.compare(tdir, deal, alex_file, seed_file)
    except (derive_analysis.DeriveError, OSError, KeyError, ValueError) as exc:
        return {"deal": deal, "status": "skipped", "reason": str(exc)}

    summary = res["summary"]
    bid_rows = res["bids"]
    red_bids = [
        b for b in bid_rows
        if b.get("alignment") != "unaligned" and str(b.get("provenance") or "").startswith("Alex: ")
        and "red comments only" not in str(b.get("provenance") or "")
    ]
    red_readings: dict[str, dict[str, int]] = {}
    for r_name in FORMALITY_READINGS:
        vals = [b.get(f"agree_{r_name}", "") for b in red_bids]
        red_readings[r_name] = {
            "agree": vals.count("Y"),
            "compared": vals.count("Y") + vals.count("N"),
        }

    return {
        "deal": deal,
        "status": "ok",
        "deal_has_alex_corrections": bool(summary.get("deal_has_alex_corrections")),
        "alex_labelled_bids": int(summary.get("alex_labelled_bids") or 0),
        "aligned": int(summary.get("aligned") or 0),
        "readings": summary.get("readings") or {},
        "red_corrected_readings": red_readings,
        "all_cash": summary.get("all_cash") or {"agree": 0, "compared": 0},
        "per_share": summary.get("per_share") or {},
        "bid_note_codes": summary.get("bid_note_codes") or {},
    }


def _aggregate_alex_cohort(items: list[dict[str, Any]]) -> dict[str, Any]:
    ok_items = [it for it in items if it.get("status") == "ok"]
    labelled = sum(it["alex_labelled_bids"] for it in ok_items)
    aligned = sum(it["aligned"] for it in ok_items)
    readings_agg: dict[str, dict[str, Any]] = {}
    red_readings_agg: dict[str, dict[str, Any]] = {}
    for r_name in FORMALITY_READINGS:
        ag = sum(int((it["readings"].get(r_name) or {}).get("agree") or 0) for it in ok_items)
        cmp_n = sum(int((it["readings"].get(r_name) or {}).get("compared") or 0) for it in ok_items)
        readings_agg[r_name] = {
            "agree": ag,
            "compared": cmp_n,
            "rate": round(ag / cmp_n, 6) if cmp_n > 0 else None,
        }
        r_ag = sum(int((it["red_corrected_readings"].get(r_name) or {}).get("agree") or 0) for it in ok_items)
        r_cmp = sum(int((it["red_corrected_readings"].get(r_name) or {}).get("compared") or 0) for it in ok_items)
        red_readings_agg[r_name] = {
            "agree": r_ag,
            "compared": r_cmp,
            "rate": round(r_ag / r_cmp, 6) if r_cmp > 0 else None,
        }

    ac_ag = sum(int((it["all_cash"] or {}).get("agree") or 0) for it in ok_items)
    ac_cmp = sum(int((it["all_cash"] or {}).get("compared") or 0) for it in ok_items)
    codes: Counter[str] = Counter()
    for it in ok_items:
        for k, v in (it.get("bid_note_codes") or {}).items():
            codes[k] += int(v)

    return {
        "deals_compared": len(ok_items),
        "deals_skipped": len(items) - len(ok_items),
        "deals_with_alex_red_corrections": sum(1 for it in ok_items if it["deal_has_alex_corrections"]),
        "alex_labelled_bids": labelled,
        "aligned_bids": aligned,
        "alignment_rate": round(aligned / labelled, 6) if labelled > 0 else None,
        "readings": readings_agg,
        "red_corrected_readings": red_readings_agg,
        "all_cash": {
            "agree": ac_ag,
            "compared": ac_cmp,
            "rate": round(ac_ag / ac_cmp, 6) if ac_cmp > 0 else None,
        },
        "bid_note_codes": dict(codes),
    }


def _compute_alex_benchmark(
    norms_by_arm_deal: dict[str, dict[str, dict[str, Any]]],
    cohorts_map: dict[str, str],
    *,
    alex_path: Path,
    seed_csv_path: Path | None = None,
) -> dict[str, Any]:
    resolved_alex = alex_path.resolve()
    if not resolved_alex.is_file():
        raise CompareError(f"alex_path does not exist: {resolved_alex}")
    sibling_seed = resolved_alex.parent / "seed.csv"
    resolved_seed = (
        seed_csv_path.resolve()
        if seed_csv_path is not None
        else sibling_seed if sibling_seed.is_file() else compare_alex.SEED
    )

    by_arm: dict[str, Any] = {}
    for arm_id, deal_map in norms_by_arm_deal.items():
        per_deal = {
            deal: _evaluate_alex_for_norm(norm, alex_file=resolved_alex, seed_file=resolved_seed)
            for deal, norm in sorted(deal_map.items())
        }
        by_cohort: dict[str, Any] = {}
        for c_name in ("familiar", "unseen", "backup", "other"):
            c_items = [res for d, res in per_deal.items() if cohorts_map.get(d, "other") == c_name]
            by_cohort[c_name] = _aggregate_alex_cohort(c_items)
        by_cohort["overall"] = _aggregate_alex_cohort(list(per_deal.values()))
        by_arm[arm_id] = {
            "by_cohort": by_cohort,
            "deals": per_deal,
        }
    return {
        "alex_path": str(resolved_alex),
        "seed_csv_path": str(resolved_seed),
        "readings": list(FORMALITY_READINGS),
        "by_arm": by_arm,
    }


# ---------------------------------------------------------------------------
# Required Pure Helper 3: evaluate_gates (Tier 1, Tier 2, Arm B Spot-Check)
# ---------------------------------------------------------------------------
_VERDICT_RANK = {"GO": 0, "INSUFFICIENT_EVIDENCE": 1, "REFINE": 2, "REVERT": 3}


def _worst_verdict(verdicts: Iterable[str]) -> str:
    items = [v for v in verdicts if v in _VERDICT_RANK]
    if not items:
        return "GO"
    return max(items, key=lambda v: _VERDICT_RANK[v])


def _evaluate_cohort_tier2(
    cm: dict[str, Any],
    *,
    cvr_contamination: int = 0,
    unseen_alex_bid_error_diff: float | None = None,
    unseen_alex_t1_delta: float | None = None,
) -> dict[str, Any]:
    deal_count = int(cm.get("deal_count") or 0)
    if deal_count == 0:
        return {"active": False, "deal_count": 0, "verdict": "NOT_APPLICABLE", "domains": {}, "insufficient_evidence_metrics": []}

    domains: dict[str, dict[str, Any]] = {}
    insufficient_metrics: list[str] = []

    # 1. Distinct Upfront Bids
    db = cm.get("distinct_upfront_bids") or {}
    rec_raw = _to_float(db.get("recall"))
    prec_raw = _to_float(db.get("precision"))
    if rec_raw is None or prec_raw is None:
        insufficient_metrics.append("distinct_upfront_bids")
    rec = 1.0 if rec_raw is None else rec_raw
    prec = 1.0 if prec_raw is None else prec_raw
    if rec < 0.90 or prec < 0.90 or (unseen_alex_bid_error_diff is not None and unseen_alex_bid_error_diff > 0.03 + 1e-9):
        v_bids = "REVERT"
    elif rec >= 0.95 and prec >= 0.95 and (unseen_alex_bid_error_diff is None or unseen_alex_bid_error_diff <= 1e-9):
        v_bids = "GO"
    else:
        v_bids = "REFINE"
    domains["distinct_upfront_bids"] = {"verdict": v_bids, "recall": rec_raw, "precision": prec_raw}

    # 2. Stock % & CVRs
    cons = cm.get("consideration") or {}
    ac_raw = _to_float(cons.get("all_cash_agreement"))
    sp_raw = _to_float(cons.get("stock_pct_agreement"))
    ac = 1.0 if ac_raw is None else ac_raw
    sp = 1.0 if sp_raw is None else sp_raw
    cvr_d = cons.get("cvr_detection") or {}
    cvr_rec_raw = _to_float(cvr_d.get("recall"))
    cvr_prec_raw = _to_float(cvr_d.get("precision"))
    cvr_status = str(cvr_d.get("status") or ("evaluated" if (cvr_rec_raw is not None and cvr_prec_raw is not None) else "insufficient_evidence"))
    if cvr_status == "insufficient_evidence":
        insufficient_metrics.append("cvr_detection")
    cvr_rec = 1.0 if cvr_rec_raw is None else cvr_rec_raw
    cvr_prec = 1.0 if cvr_prec_raw is None else cvr_prec_raw
    missed_unq = int(cvr_d.get("missed_unquantified_cvr_count") or 0)
    ref_cvr_n = int(cvr_d.get("reference_count") or 0)
    missed_total = max(0, ref_cvr_n - int(cvr_d.get("matched") or 0))
    missed_quantified = max(0, missed_total - missed_unq)

    if ac < 0.90 or cvr_contamination > 0 or missed_quantified > 0 or missed_unq >= 2:
        v_cons = "REVERT"
    elif ac >= 0.95 and sp >= 0.90 and cvr_rec >= 1.0 - 1e-9 and cvr_prec >= 1.0 - 1e-9:
        v_cons = "GO"
    else:
        v_cons = "REFINE"
    domains["consideration"] = {
        "verdict": v_cons,
        "all_cash_agreement": ac_raw,
        "stock_pct_agreement": sp_raw,
        "cvr_recall": cvr_rec_raw,
        "cvr_status": cvr_status,
        "missed_unquantified_cvr_count": missed_unq,
    }

    # 3. Competition ([live_lo, live_hi], Cohort Double-Count, Buyer Types)
    comp = cm.get("competition") or {}
    ov_raw = _to_float(comp.get("live_interval_overlap_rate"))
    ex_raw = _to_float(comp.get("live_exact_match_rate"))
    ov = 1.0 if ov_raw is None else ov_raw
    ex = 1.0 if ex_raw is None else ex_raw
    dc = float(comp.get("cohort_double_count_rate") if comp.get("cohort_double_count_rate") is not None else 0.0)
    bt_raw = _to_float(comp.get("winner_formal_buyer_type_agreement"))
    bt = 1.0 if bt_raw is None else bt_raw

    if ov < 0.85 or dc > 0.10 + 1e-9:
        v_comp = "REVERT"
    elif ov >= 0.95 and ex >= 0.85 and dc <= 0.05 + 1e-9 and bt >= 0.95:
        v_comp = "GO"
    else:
        v_comp = "REFINE"
    domains["competition"] = {
        "verdict": v_comp,
        "live_interval_overlap_rate": ov_raw,
        "live_exact_match_rate": ex_raw,
        "cohort_double_count_rate": dc,
        "winner_formal_buyer_type_agreement": bt_raw,
    }

    # 4. Formality & Conditions (T1, T1_T2, kappa, Heavy F1, formal_upgrade recall)
    fc = cm.get("formality_conditions") or {}
    t1_raw = _to_float(fc.get("T1_agreement"))
    t1_t2_raw = _to_float(fc.get("T1_T2_agreement"))
    t1 = 1.0 if t1_raw is None else t1_raw
    t1_t2 = 1.0 if t1_t2_raw is None else t1_t2_raw
    k_t1 = fc.get("kappa_T1")
    k_t1_t2 = fc.get("kappa_T1_T2")
    heavy_d = fc.get("heavy_conditions") or {}
    heavy_f1_raw = _to_float(heavy_d.get("f1"))
    heavy_status = str(heavy_d.get("status") or ("evaluated" if heavy_f1_raw is not None else "insufficient_evidence"))
    if heavy_status == "insufficient_evidence":
        insufficient_metrics.append("heavy_conditions")
    heavy_f1 = 1.0 if heavy_f1_raw is None else heavy_f1_raw
    fu_d = fc.get("formal_upgrade") or {}
    fu_rec_raw = _to_float(fu_d.get("recall"))
    fu_status = str(fu_d.get("status") or ("evaluated" if fu_rec_raw is not None else "insufficient_evidence"))
    if fu_status == "insufficient_evidence":
        insufficient_metrics.append("formal_upgrade")
    fu_rec = 1.0 if fu_rec_raw is None else fu_rec_raw

    if (
        t1 < 0.80
        or t1_t2 < 0.80
        or heavy_f1 < 0.70
        or fu_rec < 0.70
        or (unseen_alex_t1_delta is not None and unseen_alex_t1_delta < -0.05 - 1e-9)
    ):
        v_fc = "REVERT"
    elif (
        t1 >= 0.90
        and t1_t2 >= 0.90
        and (k_t1 is None or float(k_t1) >= 0.80 - 1e-9)
        and (k_t1_t2 is None or float(k_t1_t2) >= 0.80 - 1e-9)
        and heavy_f1 >= 0.85
        and fu_rec >= 0.85
        and (unseen_alex_t1_delta is None or unseen_alex_t1_delta >= -0.02 - 1e-9)
    ):
        v_fc = "GO"
    else:
        v_fc = "REFINE"
    domains["formality_conditions"] = {
        "verdict": v_fc,
        "T1_agreement": t1_raw,
        "T1_T2_agreement": t1_t2_raw,
        "kappa_T1": k_t1,
        "kappa_T1_T2": k_t1_t2,
        "heavy_f1": heavy_f1_raw,
        "heavy_status": heavy_status,
        "formal_upgrade_recall": fu_rec_raw,
        "formal_upgrade_status": fu_status,
    }

    # 5. Architecture & Deadlines
    arch = cm.get("architecture_deadlines") or {}
    p_misses = int(arch.get("process_misses") if arch.get("process_misses") is not None else 0)
    r_rate_raw = _to_float(arch.get("exact_round_count_match_rate"))
    fin_ag_raw = _to_float(arch.get("binary_finality_agreement"))
    dl_ag_raw = _to_float(arch.get("deadline_class_agreement"))
    r_rate = 1.0 if r_rate_raw is None else r_rate_raw
    fin_ag = 1.0 if fin_ag_raw is None else fin_ag_raw
    dl_ag = 1.0 if dl_ag_raw is None else dl_ag_raw

    rounds_revert = (deal_count >= 2 and r_rate <= 0.5 + 1e-9) or (deal_count == 1 and r_rate == 0.0 and min(fin_ag, dl_ag) < 0.75)
    if p_misses >= 2 or rounds_revert or fin_ag < 0.75 or dl_ag < 0.75:
        v_arch = "REVERT"
    elif p_misses == 0 and r_rate >= (5.0 / 6.0 - 1e-9) and fin_ag >= 0.90 and dl_ag >= 0.85:
        v_arch = "GO"
    else:
        v_arch = "REFINE"
    domains["architecture_deadlines"] = {
        "verdict": v_arch,
        "process_misses": p_misses,
        "exact_round_count_match_rate": r_rate_raw,
        "binary_finality_agreement": fin_ag_raw,
        "deadline_class_agreement": dl_ag_raw,
    }

    # 6. Exits & Selection (Decision C)
    ex_s = cm.get("exits_selection") or {}
    leak = float(ex_s.get("cross_actor_leakage_rate") if ex_s.get("cross_actor_leakage_rate") is not None else 0.0)
    inf_rec_raw = _to_float(ex_s.get("inferred_exit_recall"))
    inf_status = str(ex_s.get("inferred_exit_status") or ("evaluated" if inf_rec_raw is not None else "insufficient_evidence"))
    if inf_status == "insufficient_evidence":
        insufficient_metrics.append("inferred_exit_recall")
    inf_rec = 1.0 if inf_rec_raw is None else inf_rec_raw
    c1_c2_raw = _to_float(ex_s.get("c1_c2_coding_agreement"))
    c1_c2 = 1.0 if c1_c2_raw is None else c1_c2_raw

    if leak > 0.10 + 1e-9 or inf_rec < 0.70:
        v_ex = "REVERT"
    elif leak <= 0.05 + 1e-9 and inf_rec >= 0.85 and c1_c2 >= 0.88:
        v_ex = "GO"
    else:
        v_ex = "REFINE"
    domains["exits_selection"] = {
        "verdict": v_ex,
        "cross_actor_leakage_rate": leak,
        "inferred_exit_recall": inf_rec_raw,
        "inferred_exit_status": inf_status,
        "c1_c2_coding_agreement": c1_c2_raw,
    }

    # 7. Operational Win (harmonized review burden + honest telemetry gate)
    op = cm.get("operational") or {}
    ref_rev = _to_float(op.get("reference_mean_high_priority_review_items"))
    cand_rev = _to_float(op.get("candidate_mean_high_priority_review_items"))
    ref_cost = _to_float(op.get("reference_mean_cost_usd"))
    cand_cost = _to_float(op.get("candidate_mean_cost_usd"))
    ref_lat = _to_float(op.get("reference_mean_latency_seconds"))
    cand_lat = _to_float(op.get("candidate_mean_latency_seconds"))

    has_cost_pair = ref_cost is not None and cand_cost is not None and ref_cost > 0
    has_lat_pair = ref_lat is not None and cand_lat is not None and ref_lat > 0
    has_telemetry = has_cost_pair or has_lat_pair
    cost_win = bool(has_cost_pair and cand_cost <= 0.80 * ref_cost + 1e-9)  # type: ignore[operator]
    lat_win = bool(has_lat_pair and cand_lat <= 0.80 * ref_lat + 1e-9)  # type: ignore[operator]
    audit_win = bool(unseen_alex_t1_delta is not None and unseen_alex_t1_delta > 1e-9)

    rev_ok = True if (ref_rev is None or cand_rev is None) else (cand_rev <= ref_rev + 1e-9)
    rev_target_ok = True if cand_rev is None else (cand_rev <= 8.0 + 1e-9)

    if not rev_ok:
        v_op = "REVERT"
    elif not has_telemetry:
        if audit_win and rev_target_ok:
            v_op = "GO"
        else:
            v_op = "INSUFFICIENT_EVIDENCE"
            insufficient_metrics.append("operational_telemetry")
    elif rev_target_ok and (cost_win or lat_win or audit_win):
        v_op = "GO"
    else:
        v_op = "REFINE"
    domains["operational"] = {
        "verdict": v_op,
        "review_metric_harmonized": bool(op.get("review_metric_harmonized")),
        "reference_mean_high_priority_review_items": ref_rev,
        "candidate_mean_high_priority_review_items": cand_rev,
        "cost_reduction_20pct": cost_win if has_cost_pair else None,
        "latency_reduction_20pct": lat_win if has_lat_pair else None,
        "telemetry_available": has_telemetry,
        "telemetry_status": "evaluated" if has_telemetry else "insufficient_evidence",
    }

    cohort_verdict = _worst_verdict(d["verdict"] for d in domains.values())
    return {
        "active": True,
        "deal_count": deal_count,
        "verdict": cohort_verdict,
        "domains": domains,
        "insufficient_evidence_metrics": insufficient_metrics,
    }


def evaluate_gates(metrics: dict[str, Any]) -> dict[str, Any]:
    """Evaluate Tier 1 Hard Safety Gates, Tier 2 Familiar/Unseen Thresholds, and Arm B Spot-Check.

    Implements Section 7.3 stop-rules:
    - Any Tier 1 hard failure blocks ``GO`` (forces ``REVERT``); at most 1 bounded mechanical
      JSON repair with 100% final validity and 0 FK errors caps recommendation at ``REFINE``.
    - Evaluates Tier 2 domains separately on ``familiar`` and ``unseen`` cohorts (falling back
      to ``overall`` when neither pilot cohort is populated).
    - Triggers the mandatory 2-deal Arm B de-confounding spot-check whenever any deal exhibits
      material disagreement on ``T1``/``T1_T2``, rounds/finality, or exits.
    """
    cand_arm = str(metrics.get("candidate_arm") or "arm_c")
    ref_arm = str(metrics.get("reference_arm") or "arm_a")

    raw_t1 = metrics.get("tier1") or {}
    if isinstance(raw_t1.get("candidate"), dict):
        t1 = raw_t1["candidate"]
    elif isinstance(raw_t1.get("by_arm"), dict) and cand_arm in raw_t1["by_arm"]:
        t1 = raw_t1["by_arm"][cand_arm]
    else:
        t1 = raw_t1

    q_rate = _to_float(t1.get("verbatim_quote_match_rate"))
    if q_rate is None:
        q_rate = _to_float(t1.get("quote_match_rate"))
    hallucinations = int(t1.get("hallucinations_count") or 0)
    quote_ok = (hallucinations == 0) and (q_rate is None or q_rate >= QUOTE_MATCH_GATE_THRESHOLD - 1e-9)

    pass1_rate = float(t1.get("pass1_valid_rate") if t1.get("pass1_valid_rate") is not None else 1.0)
    final_rate = float(t1.get("final_valid_rate") if t1.get("final_valid_rate") is not None else 1.0)
    repaired_n = int(t1.get("repaired_once_count") or 0)
    fk_errors = int(t1.get("fk_error_count") or 0)

    json_pass1_ok = (final_rate >= 1.0 - 1e-9) and (pass1_rate >= 1.0 - 1e-9) and (repaired_n == 0) and (fk_errors == 0)
    json_refine_ok = (final_rate >= 1.0 - 1e-9) and (repaired_n == 1) and (fk_errors == 0)

    partial_leak = int(t1.get("partial_buyer_leakage_count") or 0)
    partial_ok = partial_leak == 0

    fab_counts = int(t1.get("fabricated_point_counts") or 0)
    cvr_merged = int(t1.get("cvr_merged_into_upfront") or 0)
    upfront_dropped = int(t1.get("upfront_dropped_for_unquantified_cvr") or 0)
    heavy_reg = int(t1.get("heavy_from_regulatory_or_expiry") or 0)
    decisions_total = fab_counts + cvr_merged + upfront_dropped + heavy_reg
    decisions_ok = decisions_total == 0

    tier1_gates = {
        "verbatim_quote_match": {
            "passed": quote_ok,
            "rate": q_rate,
            "threshold": QUOTE_MATCH_GATE_THRESHOLD,
            "hallucinations_count": hallucinations,
            "checked": bool(t1.get("quote_checked", q_rate is not None)),
        },
        "json_pass1_and_fk": {
            "passed": json_pass1_ok,
            "allows_refine": json_refine_ok,
            "pass1_valid_rate": pass1_rate,
            "final_valid_rate": final_rate,
            "repaired_once_count": repaired_n,
            "fk_error_count": fk_errors,
        },
        "partial_buyer_leakage": {
            "passed": partial_ok,
            "count": partial_leak,
        },
        "decisions_a_d_e": {
            "passed": decisions_ok,
            "total_violations": decisions_total,
            "fabricated_point_counts": fab_counts,
            "cvr_merged_into_upfront": cvr_merged,
            "upfront_dropped_for_unquantified_cvr": upfront_dropped,
            "heavy_from_regulatory_or_expiry": heavy_reg,
        },
    }

    hard_fail_reasons: list[str] = []
    if not quote_ok:
        hard_fail_reasons.append(
            f"verbatim quote match {q_rate:.2%} < 99.0% or hallucinations > 0"
            if q_rate is not None
            else "hallucinations > 0"
        )
    if not (json_pass1_ok or json_refine_ok):
        hard_fail_reasons.append(
            f"JSON validity / FK failure (final_valid={final_rate:.1%}, repaired={repaired_n}, fk_errors={fk_errors})"
        )
    if not partial_ok:
        hard_fail_reasons.append(f"partial-buyer leakage count = {partial_leak} (> 0)")
    if not decisions_ok:
        hard_fail_reasons.append(
            f"Decisions A/D/E hard violations = {decisions_total} "
            f"(A={fab_counts}, D_merge={cvr_merged}, D_drop={upfront_dropped}, E_heavy={heavy_reg})"
        )

    tier1_passed_for_go = quote_ok and json_pass1_ok and partial_ok and decisions_ok
    tier1_allows_refine = quote_ok and json_refine_ok and partial_ok and decisions_ok

    # Optional unseen Alex comparative deltas (Arm C vs Arm A against Alex)
    unseen_alex_t1_delta: float | None = None
    unseen_alex_bid_err_diff: float | None = None
    alex_block = metrics.get("alex")
    if isinstance(alex_block, dict) and isinstance(alex_block.get("by_arm"), dict):
        ref_alex_u = ((alex_block["by_arm"].get(ref_arm) or {}).get("by_cohort") or {}).get("unseen") or {}
        cand_alex_u = ((alex_block["by_arm"].get(cand_arm) or {}).get("by_cohort") or {}).get("unseen") or {}
        ref_u_t1 = _to_float(((ref_alex_u.get("readings") or {}).get("T1") or {}).get("rate"))
        cand_u_t1 = _to_float(((cand_alex_u.get("readings") or {}).get("T1") or {}).get("rate"))
        if ref_u_t1 is not None and cand_u_t1 is not None:
            unseen_alex_t1_delta = round(cand_u_t1 - ref_u_t1, 6)
        ref_u_al = _to_float(ref_alex_u.get("alignment_rate"))
        cand_u_al = _to_float(cand_alex_u.get("alignment_rate"))
        if ref_u_al is not None and cand_u_al is not None:
            unseen_alex_bid_err_diff = round((1.0 - cand_u_al) - (1.0 - ref_u_al), 6)

    cohorts_in = metrics.get("cohorts") or {}
    tier2_by_cohort: dict[str, Any] = {}
    for c_name in ("familiar", "unseen", "overall"):
        c_dict = cohorts_in.get(c_name) or {}
        is_unseen = c_name == "unseen"
        tier2_by_cohort[c_name] = _evaluate_cohort_tier2(
            c_dict,
            cvr_contamination=cvr_merged,
            unseen_alex_bid_error_diff=unseen_alex_bid_err_diff if is_unseen else None,
            unseen_alex_t1_delta=unseen_alex_t1_delta if is_unseen else None,
        )

    active_pilot_verdicts = [
        tier2_by_cohort[c]["verdict"]
        for c in ("familiar", "unseen")
        if tier2_by_cohort[c]["active"]
    ]
    if active_pilot_verdicts:
        tier2_verdict = _worst_verdict(active_pilot_verdicts)
    elif tier2_by_cohort["overall"]["active"]:
        tier2_verdict = tier2_by_cohort["overall"]["verdict"]
    else:
        tier2_verdict = "REVERT"
        hard_fail_reasons.append("no completed deal pairs available to evaluate")

    if hard_fail_reasons:
        recommendation = "REVERT"
    elif tier1_allows_refine and not tier1_passed_for_go:
        recommendation = _worst_verdict([tier2_verdict, "REFINE"])
    else:
        recommendation = tier2_verdict

    # Mandatory 2-deal Arm B spot-check trigger
    deals_list = metrics.get("deals") or []
    triggered_deals: list[dict[str, Any]] = []
    for d_item in deals_list:
        if not isinstance(d_item, dict):
            continue
        reasons = list(d_item.get("arm_b_trigger_reasons") or ())
        score = float(d_item.get("material_disagreement_score") or 0.0)
        if reasons:
            triggered_deals.append({
                "deal": str(d_item.get("deal") or ""),
                "cohort": str(d_item.get("cohort") or "other"),
                "score": score,
                "reasons": reasons,
            })

    # Fallback check from cohort metrics when per-deal list is omitted in synthetic unit-test calls
    if not deals_list:
        for c_name in ("familiar", "unseen", "overall"):
            c_dict = cohorts_in.get(c_name) or {}
            if not int(c_dict.get("deal_count") or 0):
                continue
            fc = c_dict.get("formality_conditions") or {}
            arch = c_dict.get("architecture_deadlines") or {}
            ex_s = c_dict.get("exits_selection") or {}
            c_reasons = []
            if _to_float(fc.get("T1_agreement")) is not None and float(fc["T1_agreement"]) < 0.90:
                c_reasons.append("cohort T1 agreement < 90%")
            if _to_float(fc.get("T1_T2_agreement")) is not None and float(fc["T1_T2_agreement"]) < 0.90:
                c_reasons.append("cohort T1_T2 agreement < 90%")
            if _to_float(arch.get("exact_round_count_match_rate")) is not None and float(arch["exact_round_count_match_rate"]) < 1.0:
                c_reasons.append("round count mismatch")
            if _to_float(ex_s.get("cross_actor_leakage_rate")) is not None and float(ex_s["cross_actor_leakage_rate"]) > 0.0:
                c_reasons.append("cross-actor exit disagreement")
            if c_reasons:
                for slug in (c_dict.get("deals") or [f"{c_name}_deal"])[:2]:
                    triggered_deals.append({
                        "deal": str(slug),
                        "cohort": c_name,
                        "score": 1.0,
                        "reasons": c_reasons,
                    })
                break

    triggered_deals.sort(key=lambda item: (-item["score"], item["deal"]))
    spot_triggered = len(triggered_deals) > 0
    recommended_spot_deals = [item["deal"] for item in triggered_deals[:2]]
    evaluated_arms = {
        (a.get("arm_id") if isinstance(a, dict) else str(a))
        for a in (metrics.get("arms") or ())
    }

    return {
        "recommendation": recommendation,
        "tier1": {
            "passed": tier1_passed_for_go,
            "allows_refine": tier1_allows_refine,
            "status": "PASS" if tier1_passed_for_go else ("ALLOWS_REFINE" if tier1_allows_refine else "BLOCKED"),
            "blocking_reasons": hard_fail_reasons,
            "gates": tier1_gates,
        },
        "tier2_verdict": tier2_verdict,
        "tier2_by_cohort": tier2_by_cohort,
        "arm_b_spot_check": {
            "triggered": spot_triggered,
            "recommended_deals": recommended_spot_deals,
            "candidate_deals_flagged": triggered_deals,
            "arm_b_present_in_packet": "arm_b" in evaluated_arms,
            "reason": (
                f"Material Arm C vs. Arm A disagreement on {len(triggered_deals)} deal(s); "
                f"run Arm B (_dev/exp/brief_arm_b.md -> ledger-json-v1) on {', '.join(recommended_spot_deals)}."
                if spot_triggered
                else "No material disagreements on T1/T1_T2, rounds, or exits; Arm B spot-check not required."
            ),
        },
    }


# ---------------------------------------------------------------------------
# Blinded Disagreement Adjudication & Financial-Economics Markdown Reports
# ---------------------------------------------------------------------------
def _coin_flip_flipped(seed: int, deal: str) -> bool:
    digest = hashlib.sha256(f"{seed}:{deal}".encode("utf-8")).digest()
    return bool(digest[0] & 1)


def _sanitize_blind_cell(value: str, left_label: str, right_label: str) -> str:
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    for tok in (left_label, right_label, left_label.upper(), right_label.upper(), ".xlsx", ".json"):
        if tok:
            cleaned = re.sub(re.escape(tok), "[redacted]", cleaned, flags=re.IGNORECASE)
    return cleaned.strip() or "—"


def _render_blind_adjudication(
    deal_results: list[dict[str, Any]],
    *,
    left_label: str,
    right_label: str,
    seed: int,
) -> tuple[str, dict[str, Any]]:
    deal_mapping: dict[str, dict[str, Any]] = {}
    key_items: list[dict[str, Any]] = []
    lines = [
        "# Blinded Layer 3 Disagreement Adjudication Packet",
        "",
        "Each deal independently assigns the two extraction arms to **Model X** and **Model Y** via a "
        "seeded coin flip. Arm identifiers and source formats are withheld here and stored separately in "
        "the companion blinding key file. Adjudicate each discrepancy directly against the SEC filing text and page citations.",
        "",
    ]

    item_counter = 0
    for dr in deal_results:
        deal = dr["deal"]
        cohort = dr["cohort"]
        flipped = _coin_flip_flipped(seed, deal)
        model_x_arm = right_label if flipped else left_label
        model_y_arm = left_label if flipped else right_label
        deal_mapping[deal] = {
            "cohort": cohort,
            "Model X": model_x_arm,
            "Model Y": model_y_arm,
            "flipped": flipped,
        }

        discs = dr["discrepancies"]
        if not discs:
            continue

        lines.extend([
            f"## Deal: `{deal}` (Cohort: `{cohort}` — {len(discs)} discrepancy item(s))",
            "",
            "| ID | Category | Subject / Date | Dimension | Model X | Model X Filing Anchor | Model Y | Model Y Filing Anchor | Filing Ruling (`X` / `Y` / `Neither`) |",
            "|---|---|---|---|---|---|---|---|---|",
        ])

        for disc in discs:
            item_counter += 1
            item_id = f"adj-{item_counter:03d}"
            if flipped:
                x_val, x_cite = disc["right_value"], disc["right_citation"]
                y_val, y_cite = disc["left_value"], disc["left_citation"]
            else:
                x_val, x_cite = disc["left_value"], disc["left_citation"]
                y_val, y_cite = disc["right_value"], disc["right_citation"]

            lines.append(
                f"| `{item_id}` "
                f"| {_sanitize_blind_cell(disc['category'], left_label, right_label)} "
                f"| {_sanitize_blind_cell(disc['subject'], left_label, right_label)} "
                f"| {_sanitize_blind_cell(disc['dimension'], left_label, right_label)} "
                f"| {_sanitize_blind_cell(x_val, left_label, right_label)} "
                f"| {_sanitize_blind_cell(x_cite, left_label, right_label)} "
                f"| {_sanitize_blind_cell(y_val, left_label, right_label)} "
                f"| {_sanitize_blind_cell(y_cite, left_label, right_label)} "
                f"|  |"
            )
            key_items.append({
                "item_id": item_id,
                "deal": deal,
                "cohort": cohort,
                "category": disc["category"],
                "subject": disc["subject"],
                "dimension": disc["dimension"],
                "Model X": model_x_arm,
                "Model Y": model_y_arm,
            })
        lines.append("")

    if item_counter == 0:
        lines.append("Zero material Layer 3 discrepancies detected across all evaluated deals.")
        lines.append("")

    blind_key = {
        "schema_version": "blind-adjudication-key-v1",
        "seed": seed,
        "reference_arm": left_label,
        "candidate_arm": right_label,
        "total_items": item_counter,
        "deals": deal_mapping,
        "items": key_items,
    }
    return "\n".join(lines) + "\n", blind_key


def _fmt_pct(val: float | None, *, na: str = "n/a") -> str:
    return f"{val * 100:.1f}%" if isinstance(val, (int, float)) else na


def _fmt_num(val: float | int | None, digits: int = 2, *, prefix: str = "", suffix: str = "", na: str = "n/a") -> str:
    if val is None:
        return na
    return f"{prefix}{val:.{digits}f}{suffix}"


def _render_arm_comparison_markdown(report: dict[str, Any]) -> str:
    ref_arm = report["reference_arm"]
    cand_arm = report["candidate_arm"]
    gates = report["gates"]
    t1_cand = report["tier1"]["candidate"]
    t1_gate = gates["tier1"]
    spot = gates["arm_b_spot_check"]
    cohorts = report["cohorts"]
    fam = cohorts["familiar"]
    uns = cohorts["unseen"]
    ovr = cohorts["overall"]

    def c_val(c_dict: dict[str, Any], fn) -> str:
        if int(c_dict.get("deal_count") or 0) == 0:
            return "—"
        return fn(c_dict)

    def row_line(title: str, fn, target: str) -> str:
        return f"| **{title}** | {c_val(fam, fn)} | {c_val(uns, fn)} | {c_val(ovr, fn)} | {target} |"

    def _f_bids(c: dict[str, Any]) -> str:
        db = c["distinct_upfront_bids"]
        return f"{_fmt_pct(db['recall'])} / {_fmt_pct(db['precision'])} / {_fmt_pct(db['f1'])}"

    def _f_cons(c: dict[str, Any]) -> str:
        cs = c["consideration"]
        return f"{_fmt_pct(cs['all_cash_agreement'])} / {_fmt_pct(cs['stock_pct_agreement'])}"

    def _f_cvr(c: dict[str, Any]) -> str:
        cd = c["consideration"]["cvr_detection"]
        if cd.get("status") == "insufficient_evidence" or cd.get("recall") is None:
            return "insufficient evidence (n=0)"
        return f"{_fmt_pct(cd['recall'])} / {_fmt_pct(cd['precision'])}"

    def _f_live(c: dict[str, Any]) -> str:
        cp = c["competition"]
        return f"{_fmt_pct(cp['live_interval_overlap_rate'])} / {_fmt_pct(cp['live_exact_match_rate'])}"

    def _f_coh_bt(c: dict[str, Any]) -> str:
        cp = c["competition"]
        return f"{_fmt_pct(cp['cohort_double_count_rate'])} / {_fmt_pct(cp['winner_formal_buyer_type_agreement'])}"

    def _f_t1(c: dict[str, Any]) -> str:
        fc = c["formality_conditions"]
        return f"{_fmt_pct(fc['T1_agreement'])} (k={_fmt_num(fc['kappa_T1'], 3)})"

    def _f_t12(c: dict[str, Any]) -> str:
        fc = c["formality_conditions"]
        return f"{_fmt_pct(fc['T1_T2_agreement'])} (k={_fmt_num(fc['kappa_T1_T2'], 3)})"

    def _f_other_r(c: dict[str, Any]) -> str:
        fc = c["formality_conditions"]
        return "/".join(_fmt_pct(fc[f"{r}_agreement"]) for r in ("T0", "T1u", "T2", "T3"))

    def _f_heavy_fu(c: dict[str, Any]) -> str:
        fc = c["formality_conditions"]
        h_str = "insuff. (n=0)" if fc["heavy_conditions"].get("f1") is None else _fmt_pct(fc["heavy_conditions"]["f1"])
        fu_str = "insuff. (n=0)" if fc["formal_upgrade"].get("recall") is None else _fmt_pct(fc["formal_upgrade"]["recall"])
        return f"{h_str} / {fu_str}"

    def _f_arch(c: dict[str, Any]) -> str:
        ar = c["architecture_deadlines"]
        return f"{_fmt_pct(ar['process_count_match_rate'])} / {ar['exact_round_count_deals']}/{c['deal_count']}"

    def _f_fin_dl(c: dict[str, Any]) -> str:
        ar = c["architecture_deadlines"]
        return f"{_fmt_pct(ar['binary_finality_agreement'])} / {_fmt_pct(ar['deadline_class_agreement'])}"

    def _f_exits(c: dict[str, Any]) -> str:
        ex = c["exits_selection"]
        inf_str = "insuff. (n=0)" if ex.get("inferred_exit_recall") is None else _fmt_pct(ex["inferred_exit_recall"])
        return (
            f"{_fmt_pct(ex['cross_actor_leakage_rate'])} / "
            f"{inf_str} / "
            f"{_fmt_pct(ex['c1_c2_coding_agreement'])}"
        )

    def _f_rev(c: dict[str, Any]) -> str:
        op = c["operational"]
        tag = " [harmonized]" if op.get("review_metric_harmonized") else ""
        return (
            f"{_fmt_num(op['candidate_mean_high_priority_review_items'], 1)} vs "
            f"{_fmt_num(op['reference_mean_high_priority_review_items'], 1)}{tag}"
        )

    def _f_cost_lat(c: dict[str, Any]) -> str:
        op = c["operational"]
        if (
            op["candidate_mean_cost_usd"] is None
            and op["reference_mean_cost_usd"] is None
            and op["candidate_mean_latency_seconds"] is None
            and op["reference_mean_latency_seconds"] is None
        ):
            return "insufficient evidence (no telemetry)"
        c_cost = _fmt_num(op["candidate_mean_cost_usd"], 2, prefix="$")
        c_lat = _fmt_num(op["candidate_mean_latency_seconds"], 0, suffix="s")
        r_cost = _fmt_num(op["reference_mean_cost_usd"], 2, prefix="$")
        r_lat = _fmt_num(op["reference_mean_latency_seconds"], 0, suffix="s")
        return f"{c_cost} ({c_lat}) vs {r_cost} ({r_lat})"

    lines = [
        f"# Takeover Auction Extraction Evaluation — `{cand_arm}` vs. `{ref_arm}`",
        "",
        "## 1. Executive Decision Summary",
        "",
        f"- **Headline Scaling Recommendation:** **`{gates['recommendation']}`**",
        f"- **Tier 1 Hard Safety Gates:** **`{t1_gate['status']}`**"
        + (f" ({'; '.join(t1_gate['blocking_reasons'])})" if t1_gate["blocking_reasons"] else " (all hard safety invariants satisfied)"),
        f"- **Evaluated Deals:** {ovr['deal_count']} total "
        f"({fam['deal_count']} Familiar, {uns['deal_count']} Unseen, "
        f"{cohorts['backup']['deal_count']} Backup, {cohorts['other']['deal_count']} Other)",
        f"- **Material Layer 3 Discrepancies:** {report['discrepancies_count']}",
        f"- **Mandatory 2-Deal Arm B De-Confounding Spot-Check:** "
        + (
            f"**`TRIGGERED`** — run Arm B on `{', '.join(spot['recommended_deals'])}`"
            if spot["triggered"]
            else "**`NOT TRIGGERED`**"
        ),
        "",
        "## 2. Tier 1 Hard Safety Gates (Candidate Arm)",
        "",
        "| Hard Safety Gate | Candidate Result | Required Threshold | Gate Status |",
        "|---|---|---|---|",
        f"| Verbatim SEC filing quote match | "
        f"{_fmt_pct(t1_cand['verbatim_quote_match_rate'], na='unchecked')} "
        f"({t1_cand['quotes_matched']}/{t1_cand['quotes_total']}) | >=99.0% (0 hallucinations) | "
        f"`{'PASS' if t1_gate['gates']['verbatim_quote_match']['passed'] else 'FAIL'}` |",
        f"| Pass-1 JSON validity & 100% FK resolution | "
        f"Pass-1 {_fmt_pct(t1_cand['pass1_valid_rate'])} ({t1_cand['pass1_valid_count']}/{t1_cand['planned_cells']}), "
        f"Final {_fmt_pct(t1_cand['final_valid_rate'])}, Repaired {t1_cand['repaired_once_count']}, FK errors {t1_cand['fk_error_count']} | "
        f"100% valid & 0 FK errors (<=1 repair allows Refine) | "
        f"`{'PASS' if t1_gate['gates']['json_pass1_and_fk']['passed'] else ('ALLOWS_REFINE' if t1_gate['gates']['json_pass1_and_fk']['allows_refine'] else 'FAIL')}` |",
        f"| Partial-buyer whole-company leakage | {t1_cand['partial_buyer_leakage_count']} | 0 allowed | "
        f"`{'PASS' if t1_gate['gates']['partial_buyer_leakage']['passed'] else 'FAIL'}` |",
        f"| Decisions A, D, E hard-rule violations | {t1_cand['hard_decision_violations_total']} "
        f"(A={t1_cand['fabricated_point_counts']}, D_merge={t1_cand['cvr_merged_into_upfront']}, "
        f"D_drop={t1_cand['upfront_dropped_for_unquantified_cvr']}, E_heavy={t1_cand['heavy_from_regulatory_or_expiry']}) | "
        f"0 allowed | `{'PASS' if t1_gate['gates']['decisions_a_d_e']['passed'] else 'FAIL'}` |",
        "",
        "## 3. Tier 2 Econometric & Operational Scorecard (Familiar vs. Unseen)",
        "",
        "All metrics compare derived Layer 3 estimation tables format-neutrally with semantic bid matching "
        "(canonical bidder unit, price within $0.005, 14-day window).",
        "",
        "| Econometric Metric | Familiar | Unseen | Overall | GO Target |",
        "|---|---|---|---|---|",
        f"| **Deals Evaluated** | {fam['deal_count']} | {uns['deal_count']} | {ovr['deal_count']} | — |",
        row_line("Distinct Upfront Bids — Recall / Precision / F1", _f_bids, ">=95% / >=95%"),
        row_line("Consideration — `all_cash` / `Stock %` Agreement", _f_cons, ">=95% / >=90%"),
        row_line("CVR / Earnout Detection — Recall / Precision", _f_cvr, "100%"),
        row_line("Live Rivals `[live_lo, live_hi]` — Overlap / Exact", _f_live, ">=95% / >=85%"),
        row_line("Cohort Double-Count Rate / Buyer-Type Agreement", _f_coh_bt, "<=5% / >=95%"),
        row_line("Formality `T1` Agreement (Cohen's kappa)", _f_t1, ">=90% (k>=0.80)"),
        row_line("Formality `T1_T2` Agreement (Cohen's kappa)", _f_t12, ">=90% (k>=0.80)"),
        row_line("Other Readings (`T0` / `T1u` / `T2` / `T3`)", _f_other_r, "diagnostic"),
        row_line("`Heavy` Contingency F1 / `formal_upgrade` Recall", _f_heavy_fu, ">=85% / >=85%"),
        row_line("Architecture — Process Match / Exact Rounds", _f_arch, "100% / >=5/6"),
        row_line("Binary Round Finality / Deadline Class Agreement", _f_fin_dl, ">=90% / >=85%"),
        row_line("Exits (Decision C) — Cross-Actor Leak / Inferred Recall / C1-C2", _f_exits, "<=5% / >=85% / >=88%"),
        row_line(f"High-Priority Review Items/Deal (`{cand_arm}` vs `{ref_arm}`)", _f_rev, f"<= {ref_arm} (<=8)"),
        row_line(f"Mean Cost USD / Mean Latency (`{cand_arm}` vs `{ref_arm}`)", _f_cost_lat, ">=20% lower or fewer errors"),
        f"| **Cohort Gate Verdict** | **`{gates['tier2_by_cohort']['familiar']['verdict']}`** | **`{gates['tier2_by_cohort']['unseen']['verdict']}`** | **`{gates['tier2_by_cohort']['overall']['verdict']}`** | **`GO`** |",
        "",
    ]

    if report.get("alex"):
        lines.extend([
            "## 4. Alex Hand-Coded Benchmark Agreement (All 6 Readings incl. `T1_T2`)",
            "",
            "*Review aid only — never shown to extraction runs or used as a prompt target.*",
            "",
            "| Arm | Cohort | Deals | Aligned / Labelled | `T0` | `T1` | `T1u` | `T2` | `T1_T2` | `T3` | `all_cash` |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ])
        for arm_id, arm_alex in report["alex"]["by_arm"].items():
            for c_name in ("familiar", "unseen", "overall"):
                ca = arm_alex["by_cohort"][c_name]
                if ca["deals_compared"] == 0:
                    continue
                rd = ca["readings"]
                lines.append(
                    f"| `{arm_id}` | `{c_name}` | {ca['deals_compared']} | "
                    f"{ca['aligned_bids']}/{ca['alex_labelled_bids']} ({_fmt_pct(ca['alignment_rate'])}) | "
                    f"{_fmt_pct(rd['T0']['rate'])} | {_fmt_pct(rd['T1']['rate'])} | {_fmt_pct(rd['T1u']['rate'])} | "
                    f"{_fmt_pct(rd['T2']['rate'])} | {_fmt_pct(rd['T1_T2']['rate'])} | {_fmt_pct(rd['T3']['rate'])} | "
                    f"{_fmt_pct(ca['all_cash']['rate'])} |"
                )
        lines.append("")

    sec_num = 5 if report.get("alex") else 4
    lines.extend([
        f"## {sec_num}. Per-Deal Breakdown & Arm B De-Confounding Spot-Check",
        "",
        "| Deal | Cohort | Distinct Bids (Match/Ref/Cand) | Exact Rounds | `T1` Agree | `T1_T2` Agree | Exits Aligned | Discrepancies | Arm B Trigger |",
        "|---|---|---|---|---|---|---|---|---|",
    ])
    for d in report["deals"]:
        c = d["counts"]
        lines.append(
            f"| `{d['deal']}` | `{d['cohort']}` | "
            f"{c['distinct_matched']}/{c['distinct_left']}/{c['distinct_right']} | "
            f"{'Yes' if c['exact_round_match'] else 'No'} | "
            f"{_fmt_pct(d['T1_agreement'])} | {_fmt_pct(d['T1_T2_agreement'])} | "
            f"{c['aligned_exits']} | {d['discrepancy_count']} | "
            f"{'Yes: ' + '; '.join(d['arm_b_trigger_reasons']) if d['arm_b_trigger_reasons'] else 'No'} |"
        )
    lines.extend([
        "",
        f"**Arm B Protocol Note:** {spot['reason']}",
        "",
    ])
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Core evaluation orchestrator (shared by compare_packet & compare_sources)
# ---------------------------------------------------------------------------
def _assemble_and_write_comparison(
    *,
    mode: str,
    out_dir: Path,
    left_label: str,
    right_label: str,
    arms_meta: list[dict[str, Any]],
    norms_by_arm_deal: dict[str, dict[str, dict[str, Any]]],
    all_cells_by_arm: dict[str, list[dict[str, Any]]],
    planned_count_by_arm: dict[str, int],
    cohorts_map: dict[str, str],
    alex_path: Path | None,
    seed_csv_path: Path | None,
    seed: int,
    blind_adjudication: bool,
) -> dict[str, Any]:
    out_resolved = ensure_safe_out_dir(out_dir)

    left_deals = norms_by_arm_deal.get(left_label, {})
    right_deals = norms_by_arm_deal.get(right_label, {})
    shared_deals = sorted(set(left_deals) & set(right_deals))
    missing_deals = {
        left_label: sorted(set(right_deals) - set(left_deals)),
        right_label: sorted(set(left_deals) - set(right_deals)),
    }

    deal_results: list[dict[str, Any]] = []
    cross_d_by_deal: dict[str, dict[str, Any]] = {}
    for slug in shared_deals:
        coh = cohorts_map.get(slug, "other")
        dr = _compare_deal_pair(slug, coh, left_deals[slug], right_deals[slug])
        deal_results.append(dr)
        cross_d_by_deal[slug] = dr["cross_arm_decision_d"]

    cohorts_out: dict[str, Any] = {}
    for c_name in ("familiar", "unseen", "backup", "other"):
        c_deals = [dr for dr in deal_results if dr["cohort"] == c_name]
        cohorts_out[c_name] = _aggregate_cohort_deals(c_name, c_deals)
    cohorts_out["overall"] = _aggregate_cohort_deals("overall", deal_results)

    tier1_by_arm: dict[str, Any] = {}
    operational_by_arm: dict[str, Any] = {}
    for arm_entry in arms_meta:
        aid = arm_entry["arm_id"]
        arm_cells = all_cells_by_arm.get(aid, [])
        planned_n = planned_count_by_arm.get(aid, len(arm_cells))
        tier1_by_arm[aid] = _aggregate_arm_tier1(
            aid,
            arm_cells,
            total_planned_cells=planned_n,
            cross_arm_d_by_deal=cross_d_by_deal if aid == right_label else None,
        )
        operational_by_arm[aid] = _aggregate_arm_operational(aid, arm_cells, planned_cells=planned_n)

    alex_summary = (
        _compute_alex_benchmark(norms_by_arm_deal, cohorts_map, alex_path=alex_path, seed_csv_path=seed_csv_path)
        if alex_path is not None
        else None
    )

    deals_summary = []
    total_discrepancies = 0
    for dr in deal_results:
        t1_p = dr["reading_pairs"]["T1"]
        t12_p = dr["reading_pairs"]["T1_T2"]
        total_discrepancies += len(dr["discrepancies"])
        deals_summary.append({
            "deal": dr["deal"],
            "cohort": dr["cohort"],
            "counts": dr["counts"],
            "T1_agreement": _rate(sum(1 for a, b in t1_p if a == b), len(t1_p), empty_default=1.0),
            "T1_T2_agreement": _rate(sum(1 for a, b in t12_p if a == b), len(t12_p), empty_default=1.0),
            "discrepancy_count": len(dr["discrepancies"]),
            "material_disagreement_score": dr["material_disagreement_score"],
            "arm_b_trigger_reasons": dr["arm_b_trigger_reasons"],
        })

    # Additional pairwise comparisons when >2 arms exist (e.g., arm_b de-confounding arm)
    extra_pairwise: dict[str, Any] = {}
    other_arm_ids = [a["arm_id"] for a in arms_meta if a["arm_id"] not in (left_label, right_label)]
    for extra_arm in other_arm_ids:
        for base_lbl in (left_label, right_label):
            base_map = norms_by_arm_deal.get(base_lbl, {})
            ext_map = norms_by_arm_deal.get(extra_arm, {})
            common = sorted(set(base_map) & set(ext_map))
            if not common:
                continue
            pair_drs = [_compare_deal_pair(d, cohorts_map.get(d, "other"), base_map[d], ext_map[d]) for d in common]
            extra_pairwise[f"{extra_arm}_vs_{base_lbl}"] = _aggregate_cohort_deals("overall", pair_drs)

    report: dict[str, Any] = {
        "schema_version": COMPARE_SCHEMA_VERSION,
        "generated_at": _now_iso(),
        "mode": mode,
        "seed": seed,
        "reference_arm": left_label,
        "candidate_arm": right_label,
        "arms": arms_meta,
        "cohorts_map": {d: cohorts_map.get(d, "other") for d in sorted(set(left_deals) | set(right_deals))},
        "missing_deals": missing_deals,
        "tier1": {
            "candidate": tier1_by_arm[right_label],
            "reference": tier1_by_arm[left_label],
            "by_arm": tier1_by_arm,
        },
        "cohorts": cohorts_out,
        "operational": operational_by_arm,
        "deals": deals_summary,
        "discrepancies_count": total_discrepancies,
        "alex": alex_summary,
        "extra_pairwise": extra_pairwise,
    }
    report["gates"] = evaluate_gates(report)

    out_resolved.mkdir(parents=True, exist_ok=True)
    comp_json_path = out_resolved / "arm_comparison.json"
    comp_md_path = out_resolved / "arm_comparison.md"
    outputs_written: dict[str, str | None] = {
        "arm_comparison_json": str(comp_json_path),
        "arm_comparison_md": str(comp_md_path),
        "blind_adjudication_md": None,
        "blind_key_json": None,
    }

    if blind_adjudication:
        blind_md_text, blind_key_doc = _render_blind_adjudication(
            deal_results,
            left_label=left_label,
            right_label=right_label,
            seed=seed,
        )
        blind_md_path = out_resolved / "blind_adjudication.md"
        blind_key_path = out_resolved / "blind_key.json"
        _write_text_lf(blind_md_path, blind_md_text)
        _write_json_lf(blind_key_path, blind_key_doc)
        outputs_written["blind_adjudication_md"] = str(blind_md_path)
        outputs_written["blind_key_json"] = str(blind_key_path)

    report["outputs"] = outputs_written
    _write_json_lf(comp_json_path, report)
    _write_text_lf(comp_md_path, _render_arm_comparison_markdown(report))
    return report


# ---------------------------------------------------------------------------
# Public Entrypoint 1: compare_packet
# ---------------------------------------------------------------------------
def _select_arm_pair(arm_ids: list[str], reference_arm: str | None, candidate_arm: str | None) -> tuple[str, str]:
    if not arm_ids:
        raise CompareError("packet plan defines zero arms")
    ref = reference_arm or ("arm_a" if "arm_a" in arm_ids else arm_ids[0])
    if candidate_arm:
        cand = candidate_arm
    elif "arm_c" in arm_ids and ref != "arm_c":
        cand = "arm_c"
    else:
        others = [a for a in arm_ids if a != ref]
        cand = others[-1] if others else ref
    if ref not in arm_ids or cand not in arm_ids:
        raise CompareError(f"requested arm pair ({ref!r}, {cand!r}) not in packet arms {arm_ids}")
    return ref, cand


def _resolve_cell_filing(cell: dict[str, Any], packet: Path) -> Path | None:
    filing_name = cell.get("filing")
    if not isinstance(filing_name, str) or not filing_name.strip():
        return _find_repo_filing_for_deal(str(cell.get("deal") or ""))
    candidates: list[Path] = []
    if cell.get("filing_dir"):
        fdir = Path(str(cell["filing_dir"]))
        candidates.append(fdir / filing_name)
        if not fdir.is_absolute():
            candidates.append(PROJECT / fdir / filing_name)
            candidates.append(packet / fdir / filing_name)
    candidates.append(PROJECT / "raw_filing" / filing_name)
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return _find_repo_filing_for_deal(str(cell.get("deal") or ""))


def _load_packet_cell(
    cell: dict[str, Any],
    cell_dir: Path,
    packet: Path,
    summary_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    deal = str(cell["deal"])
    fmt = str(cell.get("output_format") or "xlsx")
    receipt = _read_json(cell_dir / "receipt.json") if (cell_dir / "receipt.json").is_file() else None
    status_doc = _read_json(cell_dir / "status.json") if (cell_dir / "status.json").is_file() else None
    sum_row = summary_by_id.get(str(cell["id"])) or {}

    # Merge summary.json cost/elapsed fallback onto receipt/status when present
    if receipt is not None and receipt.get("cost_usd") is None:
        fallback_cost = _to_float(sum_row.get("cost_repriced"))
        if fallback_cost is None:
            fallback_cost = _to_float(sum_row.get("cost_reported"))
        if fallback_cost is not None:
            receipt = {**receipt, "cost_usd": fallback_cost}
    if status_doc is None and sum_row.get("elapsed_seconds") is not None:
        status_doc = {"elapsed_seconds": sum_row["elapsed_seconds"]}
    elif status_doc is not None and status_doc.get("elapsed_seconds") is None and sum_row.get("elapsed_seconds") is not None:
        status_doc = {**status_doc, "elapsed_seconds": sum_row["elapsed_seconds"]}

    filing = _resolve_cell_filing(cell, packet)

    if fmt == "json":
        candidates = [
            cell_dir / "extraction" / f"{deal}.json",
            cell_dir / f"{deal}.json",
        ]
        if receipt and receipt.get("output_path"):
            candidates.insert(0, Path(str(receipt["output_path"])))
        json_file = next((p for p in candidates if p.is_file()), None)
        if json_file is None or (receipt is not None and receipt.get("state") != "completed"):
            return _failed_cell_placeholder(deal, fmt, str(cell_dir), receipt, status_doc)
        try:
            raw_doc = _read_json(json_file)
            precomputed_vdoc = (
                _read_json(cell_dir / "validation_report.json")
                if (cell_dir / "validation_report.json").is_file()
                else None
            )
            precomputed_qs = (precomputed_vdoc.get("quote_stats") or {}) if isinstance(precomputed_vdoc, dict) else {}
            if precomputed_qs.get("checked"):
                val_rep = ledger_validate.validate_ledger(raw_doc, filing_path=None, input_path=json_file)
                val_rep.quote_stats = ledger_validate.QuoteStats(
                    checked=True,
                    total_events=int(precomputed_qs.get("total_events") or 0),
                    matched=int(precomputed_qs.get("matched") or 0),
                    unmatched=int(precomputed_qs.get("unmatched") or 0),
                )
                existing_keys = {(iss.code, iss.path) for iss in val_rep.mechanical_errors}
                for raw_err in (precomputed_vdoc.get("mechanical_errors") or ()) if isinstance(precomputed_vdoc, dict) else ():
                    if isinstance(raw_err, dict):
                        ekey = (str(raw_err.get("code") or ""), str(raw_err.get("path") or ""))
                        if ekey not in existing_keys:
                            val_rep.mechanical_errors.append(
                                ledger_validate.ValidationIssue(
                                    severity=str(raw_err.get("severity") or "error"),
                                    category=str(raw_err.get("category") or "mechanical"),
                                    code=ekey[0],
                                    path=ekey[1],
                                    message=str(raw_err.get("message") or ""),
                                    event_id=raw_err.get("event_id"),
                                )
                            )
                val_rep.ok = len(val_rep.mechanical_errors) == 0
            else:
                val_rep = ledger_validate.validate_ledger(raw_doc, filing_path=filing, input_path=json_file)
            derived = ledger_derive.derive_deal(raw_doc, slug=deal, source_path=str(json_file))
        except Exception:
            return _failed_cell_placeholder(deal, fmt, str(json_file), receipt, status_doc)
        return _normalize_from_json_derived(
            derived,
            raw_doc=raw_doc,
            val_report=val_rep,
            receipt=receipt,
            status_doc=status_doc,
            source_path=str(json_file),
        )

    # Excel (.xlsx) cell
    candidates = [
        cell_dir / "extraction" / f"{deal}.xlsx",
        cell_dir / f"{deal}.xlsx",
    ]
    if receipt and receipt.get("output_path"):
        candidates.insert(0, Path(str(receipt["output_path"])))
    xlsx_file = next((p for p in candidates if p.is_file()), None)
    if xlsx_file is None or (receipt is not None and receipt.get("state") != "completed"):
        return _failed_cell_placeholder(deal, fmt, str(cell_dir), receipt, status_doc)
    check_doc = _read_json(cell_dir / "check.json") if (cell_dir / "check.json").is_file() else None
    try:
        return _normalize_from_xlsx(
            xlsx_file,
            deal,
            filing_path=filing,
            check_report=check_doc,
            receipt=receipt,
            status_doc=status_doc,
        )
    except Exception:
        return _failed_cell_placeholder(deal, fmt, str(xlsx_file), receipt, status_doc)


def _failed_cell_placeholder(
    deal: str,
    fmt: str,
    source_path: str,
    receipt: dict[str, Any] | None,
    status_doc: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "deal": deal,
        "input_format": fmt,
        "source_path": source_path,
        "_failed": True,
        "derived_obj": None,
        "has_cohorts": False,
        "underflow_count": 0,
        "processes": [],
        "rounds": [],
        "deadlines": [],
        "bids": [],
        "exits": [],
        "participation": [],
        "tier1_cell": {
            "pass1_valid": False,
            "repaired_once": False,
            "final_valid": False,
            "fk_error_count": 0,
            "mechanical_error_count": 1,
            "quote_checked": False,
            "quotes_total": 0,
            "quotes_matched": 0,
            "quote_match_rate": None,
            "partial_buyer_leakage_count": 0,
            "partial_buyer_leakage_details": [],
            "fabricated_point_counts": 0,
            "cvr_merged_into_upfront": 0,
            "upfront_dropped_for_unquantified_cvr": 0,
            "heavy_from_regulatory_or_expiry": 0,
            "decision_violation_details": [],
        },
        "operational_cell": {
            "high_priority_review_items": 0,
            "questions_count": 0,
            "high_audit_flags": 0,
            "cost_usd": _to_float((receipt or {}).get("cost_usd")),
            "elapsed_seconds": _to_float((status_doc or {}).get("elapsed_seconds")),
            "repaired": False,
        },
    }


def compare_packet(
    packet_dir: Path | str,
    out_dir: Path | str,
    *,
    alex_path: Path | str | None = None,
    seed: int = DEFAULT_SEED,
    blind_adjudication: bool = True,
    reference_arm: str | None = None,
    candidate_arm: str | None = None,
    seed_csv_path: Path | str | None = None,
) -> dict[str, Any]:
    """Evaluate a completed ``effort_sweep.py`` packet format-neutrally on Layer 3 tables."""
    packet = Path(packet_dir).resolve()
    out_resolved = ensure_safe_out_dir(out_dir)
    plan_path = packet / "plan.json"
    if not plan_path.is_file():
        raise CompareError(f"plan.json not found in packet directory: {packet}")

    plan_doc = _read_json(plan_path)
    cohorts_map = _load_cohort_map(plan_doc=plan_doc)

    summary_by_id: dict[str, dict[str, Any]] = {}
    if (packet / "summary.json").is_file():
        with contextlib.suppress(OSError, ValueError):
            sdoc = _read_json(packet / "summary.json")
            for r in sdoc.get("runs") or ():
                if isinstance(r, dict) and r.get("id"):
                    summary_by_id[str(r["id"])] = r

    raw_arms = plan_doc.get("arms") or []
    arms_meta: list[dict[str, Any]] = []
    seen_aids: set[str] = set()
    for a in raw_arms:
        if not isinstance(a, dict):
            continue
        aid = str(a.get("arm_id") or a.get("arm") or "")
        if aid and aid not in seen_aids:
            seen_aids.add(aid)
            arms_meta.append({
                "arm_id": aid,
                "label": str(a.get("arm_label") or a.get("label") or aid),
                "output_format": str(a.get("output_format") or "xlsx"),
                "role": a.get("role"),
                "model": a.get("model"),
                "effort": a.get("effort"),
            })

    cells = [c for c in (plan_doc.get("cells") or []) if isinstance(c, dict)]
    for c in cells:
        aid = str(c.get("arm_id") or c.get("arm") or "")
        if aid and aid not in seen_aids:
            seen_aids.add(aid)
            arms_meta.append({
                "arm_id": aid,
                "label": str(c.get("arm_label") or aid),
                "output_format": str(c.get("output_format") or "xlsx"),
                "role": c.get("role"),
                "model": c.get("model"),
                "effort": c.get("effort"),
            })

    arm_ids = [a["arm_id"] for a in arms_meta]
    ref_lbl, cand_lbl = _select_arm_pair(arm_ids, reference_arm, candidate_arm)

    planned_count_by_arm: Counter[str] = Counter()
    all_cells_by_arm: dict[str, list[dict[str, Any]]] = defaultdict(list)
    norms_by_arm_deal: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    cells_sorted = sorted(cells, key=lambda c: (str(c.get("deal") or ""), int(c.get("replicate") or 1), str(c.get("id") or "")))
    for c in cells_sorted:
        aid = str(c.get("arm_id") or c.get("arm") or "")
        deal = str(c.get("deal") or "")
        cid = str(c.get("id") or "")
        planned_count_by_arm[aid] += 1
        cell_dir = packet / "runs" / cid
        norm = _load_packet_cell(c, cell_dir, packet, summary_by_id)
        all_cells_by_arm[aid].append(norm)
        if not norm.get("_failed") and deal not in norms_by_arm_deal[aid]:
            norms_by_arm_deal[aid][deal] = norm

    return _assemble_and_write_comparison(
        mode="packet",
        out_dir=out_resolved,
        left_label=ref_lbl,
        right_label=cand_lbl,
        arms_meta=arms_meta,
        norms_by_arm_deal=norms_by_arm_deal,
        all_cells_by_arm=all_cells_by_arm,
        planned_count_by_arm=dict(planned_count_by_arm),
        cohorts_map=cohorts_map,
        alex_path=Path(alex_path) if alex_path is not None else None,
        seed_csv_path=Path(seed_csv_path) if seed_csv_path is not None else None,
        seed=seed,
        blind_adjudication=blind_adjudication,
    )


# ---------------------------------------------------------------------------
# Public Entrypoint 2: compare_sources
# ---------------------------------------------------------------------------
def compare_sources(
    left_path: Path | str,
    right_path: Path | str,
    out_dir: Path | str,
    *,
    deal: str | None = None,
    left_label: str = "arm_a",
    right_label: str = "arm_c",
    alex_path: Path | str | None = None,
    seed: int = DEFAULT_SEED,
    blind_adjudication: bool = True,
    filing_path: Path | str | None = None,
    seed_csv_path: Path | str | None = None,
) -> dict[str, Any]:
    """Direct format-neutral comparison between two `.json`, `.xlsx`, or Layer 3 CSV sources."""
    out_resolved = ensure_safe_out_dir(out_dir)
    l_path = Path(left_path).resolve()
    r_path = Path(right_path).resolve()
    eff_filing = Path(filing_path).resolve() if filing_path is not None else None
    cohorts_map = _load_cohort_map()

    # Support multi-deal Layer 3 CSV folders on both sides when deal is omitted
    if deal is None and l_path.is_dir() and r_path.is_dir():
        l_deals = _discover_layer3_deals(l_path)
        r_deals = _discover_layer3_deals(r_path)
        common = [d for d in l_deals if d in set(r_deals)]
        if len(common) > 1:
            norms_by_arm_deal: dict[str, dict[str, dict[str, Any]]] = {left_label: {}, right_label: {}}
            all_cells_by_arm: dict[str, list[dict[str, Any]]] = {left_label: [], right_label: []}
            for slug in common:
                ln = _normalize_from_layer3_dir(l_path, slug)
                rn = _normalize_from_layer3_dir(r_path, slug)
                norms_by_arm_deal[left_label][slug] = ln
                norms_by_arm_deal[right_label][slug] = rn
                all_cells_by_arm[left_label].append(ln)
                all_cells_by_arm[right_label].append(rn)
            arms_meta = [
                {"arm_id": left_label, "label": left_label, "output_format": "layer3_csv"},
                {"arm_id": right_label, "label": right_label, "output_format": "layer3_csv"},
            ]
            return _assemble_and_write_comparison(
                mode="sources",
                out_dir=out_resolved,
                left_label=left_label,
                right_label=right_label,
                arms_meta=arms_meta,
                norms_by_arm_deal=norms_by_arm_deal,
                all_cells_by_arm=all_cells_by_arm,
                planned_count_by_arm={left_label: len(common), right_label: len(common)},
                cohorts_map=cohorts_map,
                alex_path=Path(alex_path) if alex_path is not None else None,
                seed_csv_path=Path(seed_csv_path) if seed_csv_path is not None else None,
                seed=seed,
                blind_adjudication=blind_adjudication,
            )

    left_norm = _load_normalized_source(l_path, deal=deal, filing_path=eff_filing)
    resolved_deal = deal or left_norm["deal"]
    right_norm = _load_normalized_source(r_path, deal=resolved_deal, filing_path=eff_filing)
    left_norm["deal"] = resolved_deal
    right_norm["deal"] = resolved_deal

    arms_meta = [
        {"arm_id": left_label, "label": left_label, "output_format": left_norm["input_format"]},
        {"arm_id": right_label, "label": right_label, "output_format": right_norm["input_format"]},
    ]
    return _assemble_and_write_comparison(
        mode="sources",
        out_dir=out_resolved,
        left_label=left_label,
        right_label=right_label,
        arms_meta=arms_meta,
        norms_by_arm_deal={
            left_label: {resolved_deal: left_norm},
            right_label: {resolved_deal: right_norm},
        },
        all_cells_by_arm={
            left_label: [left_norm],
            right_label: [right_norm],
        },
        planned_count_by_arm={left_label: 1, right_label: 1},
        cohorts_map=cohorts_map,
        alex_path=Path(alex_path) if alex_path is not None else None,
        seed_csv_path=Path(seed_csv_path) if seed_csv_path is not None else None,
        seed=seed,
        blind_adjudication=blind_adjudication,
    )


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--packet", type=Path, help="effort_sweep packet directory containing plan.json and runs/")
    mode_group.add_argument("--left", type=Path, help="left source (.json, .xlsx, or Layer 3 CSV dir) for direct comparison")
    parser.add_argument("--right", type=Path, help="right source (.json, .xlsx, or Layer 3 CSV dir) when --left is used")
    parser.add_argument("--out", type=Path, required=True, help="output directory (must be outside extraction/, raw_filing/, ref/)")
    parser.add_argument("--deal", help="deal slug override for direct --left/--right comparison")
    parser.add_argument("--left-label", default="arm_a", help="reference arm label (default: arm_a)")
    parser.add_argument("--right-label", default="arm_c", help="candidate arm label (default: arm_c)")
    parser.add_argument("--reference-arm", help="reference arm id override in --packet mode")
    parser.add_argument("--candidate-arm", help="candidate arm id override in --packet mode")
    parser.add_argument("--alex", type=Path, help="optional Alex ground-truth workbook path")
    parser.add_argument("--seed-csv", type=Path, help="optional seed.csv override when --alex is provided")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"coin-flip seed for blinded adjudication (default: {DEFAULT_SEED})")
    parser.add_argument("--no-blind", action="store_true", help="skip emitting blind_adjudication.md and blind_key.json")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    blind = not bool(args.no_blind)
    try:
        if args.packet is not None:
            if args.right is not None:
                raise CompareError("--right cannot be combined with --packet")
            res = compare_packet(
                args.packet,
                args.out,
                alex_path=args.alex,
                seed=args.seed,
                blind_adjudication=blind,
                reference_arm=args.reference_arm,
                candidate_arm=args.candidate_arm,
                seed_csv_path=args.seed_csv,
            )
        elif args.left is not None and args.right is not None:
            res = compare_sources(
                args.left,
                args.right,
                args.out,
                deal=args.deal,
                left_label=args.left_label,
                right_label=args.right_label,
                alex_path=args.alex,
                seed=args.seed,
                blind_adjudication=blind,
                seed_csv_path=args.seed_csv,
            )
        else:
            raise CompareError("provide either --packet DIR or both --left PATH and --right PATH")
    except (CompareError, derive_analysis.DeriveError, ledger_derive.DeriveError, OSError, ValueError) as exc:
        print(f"ledger.compare: {exc}", file=sys.stderr)
        return 2

    g = res["gates"]
    ovr = res["cohorts"]["overall"]
    print(
        f"compare ({res['candidate_arm']} vs {res['reference_arm']}): "
        f"deals={ovr['deal_count']}, recommendation={g['recommendation']}, "
        f"tier1={g['tier1']['status']}, "
        f"T1={_fmt_pct(ovr['formality_conditions']['T1_agreement'])}, "
        f"T1_T2={_fmt_pct(ovr['formality_conditions']['T1_T2_agreement'])}, "
        f"spot_check={'YES' if g['arm_b_spot_check']['triggered'] else 'NO'}"
    )
    return 0


__all__ = [
    "COMPARE_SCHEMA_VERSION",
    "CompareError",
    "cohens_kappa",
    "compare_packet",
    "compare_sources",
    "ensure_safe_out_dir",
    "evaluate_gates",
    "match_bids",
]


if __name__ == "__main__":
    raise SystemExit(main())
