"""Layer 2 Deterministic Human Review Views (``<deal>.xlsx`` and ``<deal>_review.html``).

Consumes ``DerivedDeal`` directly from ``_dev/tools/ledger/derive.py`` with zero
recomputation of econometric quantities (formality, conditions, live rival counts,
initiation, auction screen, or synthetic silent exits).

Every valid ``ledger-json-v1`` deal compiles deterministically to:
1. A strict Version 1 4-sheet, 29-column Excel workbook passing ``check_lean.py``
   with 0 errors and compatible with ``derive_analysis.py`` and ``compare_alex.py``.
2. A standalone static HTML review page (zero external CSS/JS/CDN dependencies)
   presenting deal context, genuine questions with inline verbatim quotes,
   priority-sorted audit flags, and chronological bid/formality/rival progression.
"""

from __future__ import annotations

import datetime as dt
import html
import re
import sys
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

TOOLS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import schema as excel_schema  # noqa: E402
from . import derive, spec  # noqa: E402
from .derive import DerivedDeal  # noqa: E402


FORBIDDEN_OUT: tuple[str, ...] = ("extraction", "raw_filing", "ref")
FORBIDDEN_FILES: tuple[str, ...] = ("SEC_Deal_Ledger_Extraction_Instruction.md",)

_ONE_SIDED_PRICE_MARKERS: tuple[str, ...] = (
    "at least",
    "no more than",
    "at most",
    "up to",
    "minimum",
    "maximum",
    "below",
    "above",
    "lower than",
    "greater than",
    "higher than",
    "less than",
    "more than",
    "floor",
    "ceiling",
    "one-sided",
    "\u2265",
    "\u2264",
    ">=",
    "<=",
)

_SORT_RAISED_RE = re.compile(
    r"\bsort\s+date\b"
    r"|\b(?:raised|moved|adjusted|placed|kept)\b.*\b(?:order|follow|after\b|prior|previous|non-?decreasing)\b"
    r"|\b(?:preserve|keep|filing|event|chronological)\s+order\b",
    re.IGNORECASE,
)

_GROUP_SUMMARY_RE = re.compile(
    r"^\d+\s+unit\(s\)\s+\((?P<from_names>.*)\)\s+->\s+\d+\s+unit\(s\)\s+\((?P<to_names>.*)\)\s+\[(?P<action>[a-z_]+)\]$"
)

_LEADING_PAGE_PREFIX_RE = re.compile(r"^\s*pp?\.\s*", re.IGNORECASE)

_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="1F2937")
_BODY_FONT = Font(name="Calibri", size=11, bold=False, color="111827")
_HEADER_FILL = PatternFill(fill_type="solid", start_color="E5E7EB", end_color="E5E7EB")
_HEADER_BORDER = Border(bottom=Side(style="thin", color="9CA3AF"))
_HEADER_ALIGN = Alignment(wrap_text=True, vertical="center", horizontal="left")
_BODY_ALIGN = Alignment(wrap_text=True, vertical="top")

_LEDGER_WIDTH_CAPS: dict[str, tuple[int, int]] = {
    "#": (5, 7),
    "When": (12, 18),
    "Who": (14, 28),
    "Type": (11, 14),
    "Event": (16, 24),
    "Process": (8, 10),
    "Round": (8, 10),
    "Price low": (10, 14),
    "Price high": (10, 14),
    "Stock %": (10, 14),
    "CVR/earnout": (12, 14),
    "CVR/earnout value": (16, 18),
    "Formality": (11, 14),
    "Conditions": (11, 14),
    "Due diligence": (13, 16),
    "Financing": (12, 16),
    "Regulatory": (12, 16),
    "Antitrust": (10, 12),
    "Exclusivity": (12, 16),
    "Count": (8, 10),
    "Exit reason": (18, 28),
    "Inferred": (10, 12),
    "Note": (28, 52),
    "Quote and page": (34, 58),
    "Flag": (8, 14),
    "Reviewer note": (14, 22),
    "Sort date": (12, 14),
    "Date from": (12, 14),
    "Date to": (12, 14),
}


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


def _coerce_derived(
    data_or_derived: DerivedDeal | dict[str, Any] | Path | str,
    *,
    slug: str | None = None,
) -> DerivedDeal:
    if isinstance(data_or_derived, DerivedDeal):
        return data_or_derived
    if isinstance(data_or_derived, dict):
        return derive.derive_deal(data_or_derived, slug=slug)
    if isinstance(data_or_derived, (Path, str)):
        return derive.derive_file(data_or_derived, slug=slug)
    raise TypeError(
        f"Expected DerivedDeal, dict, or file path; got {type(data_or_derived).__name__}."
    )


def _format_quote_and_page(quote: Any, page: Any) -> str:
    q_text = str(quote or "").strip()
    raw_page = _LEADING_PAGE_PREFIX_RE.sub("", str(page or "").strip()).strip()
    raw_page = raw_page.replace("(", "[").replace(")", "]") or "1"
    prefix = "pp." if ("," in raw_page or "-" in raw_page or "\u2013" in raw_page) else "p."
    return f'"{q_text}" ({prefix} {raw_page})'


_COHORT_ACTIVE_EVENT_TYPES: frozenset[str] = (
    spec.WHOLE_BID_EVENT_TYPES
    | frozenset({"nda_signed", "stage_admission", "bidding_group_changed"})
)


def _excel_who(ev: dict[str, Any]) -> str:
    who = str(ev.get("who") or "").strip()
    if ev.get("party_role") == "cohort" and not excel_schema.COHORT_WHO_RE.search(who):
        return f"{who} (cohort)"
    return who


def _partial_cohort_exit_rows(events: list[dict[str, Any]]) -> set[int]:
    """Return ledger row numbers of non-closing cohort exit events.

    Within a single spell of a cohort unit (delimited by process closure or
    ``re_entered``), any cohort exit followed by another exit or active
    participation event for the same cohort unit is a partial exit and must not
    close the parent cohort's ``unit_key`` in the Excel projection.
    """
    partial_rows: set[int] = set()
    spells: dict[tuple[int, str], list[tuple[bool, int]]] = {}
    proc_has_multi_cohort: set[int] = set()

    def _flush_spell(key: tuple[int, str]) -> None:
        items = spells.pop(key, None)
        if not items:
            return
        has_later_event = False
        for is_exit, row_num in reversed(items):
            if is_exit:
                if has_later_event:
                    partial_rows.add(row_num)
                has_later_event = True
            else:
                has_later_event = True

    def _flush_process(proc_num: int) -> None:
        for key in [k for k in spells if k[0] == proc_num]:
            _flush_spell(key)
        proc_has_multi_cohort.discard(proc_num)

    for ev in events:
        proc_num = int(ev["process"])
        et = str(ev.get("event_type") or "")
        if et == "process_terminated":
            _flush_process(proc_num)
            continue
        if et == "process_restarted":
            _flush_process(proc_num - 1)
            continue
        if ev.get("party_role") != "cohort":
            continue

        ukey = excel_schema.unit_key(_excel_who(ev))
        if not ukey:
            continue
        skey = (proc_num, ukey)
        row_num = int(ev["row"])

        if et == "re_entered":
            _flush_spell(skey)
            if (ev.get("count_lo"), ev.get("count_hi")) != (1, 1):
                proc_has_multi_cohort.add(proc_num)
            spells[skey] = [(False, row_num)]
        elif et in _COHORT_ACTIVE_EVENT_TYPES:
            if (ev.get("count_lo"), ev.get("count_hi")) != (1, 1):
                proc_has_multi_cohort.add(proc_num)
            spells.setdefault(skey, []).append((False, row_num))
        elif et in spec.EXIT_EVENT_TYPES:
            if proc_num in proc_has_multi_cohort:
                spells.setdefault(skey, []).append((True, row_num))

    for key in list(spells):
        _flush_spell(key)

    return partial_rows


def _partial_cohort_exit_who(
    ev: dict[str, Any],
    count_cell: int | None,
    used_keys: set[str],
) -> str:
    """Build a distinct, cohort-recognisable Excel ``Who`` label for a partial cohort exit.

    ``derive_analysis.py`` marks each Excel ``unit_key(Who)`` as ``exited`` on its first
    exit row and ignores subsequent exits for that same ``unit_key``. Giving non-closing
    partial cohort exits a distinct non-parenthetical subset label keeps the parent cohort
    live until its closing exit while allowing every partial exit to subtract cleanly.
    """
    base = str(ev.get("who") or "").strip()
    if count_cell == 1:
        suffix = "1 exiting member"
    elif count_cell is not None and count_cell > 1:
        suffix = f"{count_cell} exiting members"
    else:
        suffix = "exiting members"

    candidate = f"{base} - {suffix}"
    seq = 2
    while excel_schema.unit_key(candidate) in used_keys:
        candidate = f"{base} - {suffix} {seq}"
        seq += 1
    used_keys.add(excel_schema.unit_key(candidate))
    return candidate


def _excel_count_and_clause(ev: dict[str, Any]) -> tuple[int | None, str]:
    raw_count = ev.get("count")
    count_val: int | None = (
        int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) else None
    )
    clause = str(ev.get("count_note_clause") or "").strip()
    if (
        ev.get("party_role") == "cohort"
        and count_val == 1
        and ev.get("event_type") in spec.BID_EVENT_TYPES
        and (
            ev.get("formality") == "Unclear"
            or "Varies"
            in {
                ev.get("stock_pct"),
                ev.get("due_diligence"),
                ev.get("financing"),
                ev.get("regulatory"),
                ev.get("exclusivity"),
            }
        )
    ):
        return None, clause or "Count: at most 1 party."
    return count_val, clause


def _trim_words(value: str, max_words: int) -> str:
    words = value.split()
    if len(words) <= max_words:
        return value
    return " ".join(words[:max_words]).rstrip(",;:") + "."


def _build_excel_event_and_note(
    ev: dict[str, Any],
    *,
    events_by_row: dict[int, dict[str, Any]],
    part_by_eid: dict[str, dict[str, Any]],
    proc_by_num: dict[int, dict[str, Any]],
) -> tuple[str, str | None]:
    et = str(ev.get("event_type") or "")
    excel_event = str(ev.get("event") or spec.EVENT_TYPE_TO_EXCEL.get(et, ""))
    raw_note = excel_schema.text(ev.get("note"))

    if et in spec.BID_EVENT_TYPES and ev.get("conditions") != "Heavy" and raw_note:
        raw_note = re.sub(r"\bH([123]):", r"H\1 -", raw_note)

    lead_parts: list[str] = []
    mid_parts: list[str] = []
    tail_parts: list[str] = []

    # 1. Same as #n (must stand at start of Note when present)
    same_of = ev.get("same_offer_of")
    if et in spec.WHOLE_BID_EVENT_TYPES and same_of is not None:
        ref_row = int(same_of)
        ref_ev = events_by_row.get(ref_row)
        if ref_ev is not None and ref_ev.get("unit") == ev.get("unit"):
            lead_parts.append(f"Same as #{ref_row}.")
        else:
            if et == "bid_reaffirmed":
                excel_event = "Bid"
            ref_who = str(ref_ev.get("who") or "").strip() if ref_ev else ""
            mid_parts.append(
                f"Reaffirms #{ref_row} ({ref_who})." if ref_who else f"Reaffirms #{ref_row}."
            )
        raw_note = excel_schema.SAME_AS_RE.sub("", raw_note, count=1).strip()

    # 2. Mandatory event-specific leading prefixes
    if et == "activist":
        prefix = spec.ACTIVIST_STANCE_TO_EXCEL_PREFIX.get(
            str(ev.get("activist_stance") or ""), "Demands sale"
        )
        if not raw_note.startswith(("Demands sale", "Sale one option")):
            lead_parts.append(f"{prefix}.")
    elif et == "stage_admission":
        if not (
            raw_note
            and excel_schema.ADMIT_NOTE_RE.match(raw_note)
            and not excel_schema.ADMIT_REFUSED_RE.match(raw_note)
        ):
            adm = str(ev.get("stage_admission_summary") or f"Admitted {ev.get('who', '')}").rstrip(".") + "."
            lead_parts.append(adm)
    elif et == "other_material_event":
        mk = str(ev.get("material_kind") or "other")
        if mk == "admission_refused":
            if not excel_schema.ADMIT_REFUSED_RE.match(raw_note):
                lead_parts.append("Admission refused.")
        elif (
            raw_note
            and excel_schema.ADMIT_NOTE_RE.match(raw_note)
            and not excel_schema.ADMIT_REFUSED_RE.match(raw_note)
        ):
            lead_parts.append(f"{mk.replace('_', ' ').capitalize()}:")
    elif et == "differential_info":
        di = str(ev.get("differential_info_summary") or "").strip()
        if di and di.casefold() not in raw_note.casefold():
            lead_parts.append(di.rstrip(".") + ".")
    elif et == "merger_of_equals":
        if not re.search(r"merger[- ]of[- ]equals", raw_note, re.IGNORECASE):
            lead_parts.append("Merger of equals.")
    elif et == "bidding_group_changed":
        p_row = part_by_eid.get(str(ev.get("event_id") or ""))
        after_n = int(ev.get("count") or 1)
        delta_n = int(p_row["delta_lo"]) if (p_row and p_row.get("delta_lo") is not None) else 0
        before_n = max(0, after_n - delta_n)
        m_gc = _GROUP_SUMMARY_RE.match(str(ev.get("group_change_summary") or "").strip())
        if m_gc:
            f_names = m_gc.group("from_names")
            t_names = m_gc.group("to_names")
            u_before = "unit" if before_n == 1 else "units"
            verb = "becomes" if before_n == 1 else "become"
            u_after = "unit" if after_n == 1 else "units"
            lead_parts.append(f"{before_n} {u_before} ({f_names}) {verb} {after_n} {u_after} ({t_names}).")
    elif et == "other_scope_bid":
        sc = str(ev.get("other_scope_text") or "").strip()
        cons = str(ev.get("other_scope_consideration") or "").strip()
        if sc or cons:
            mid_parts.append(f"Scope: {sc}; consideration: {cons}.".strip())

    # 3. Heavy condition triggers (strictly when Conditions == "Heavy")
    if et in spec.BID_EVENT_TYPES and ev.get("conditions") == "Heavy":
        h_tags: list[str] = []
        if ev.get("h1_financing") == 1 and "H1:" not in raw_note:
            h_tags.append("H1: financing contingent")
        if ev.get("h2_diligence_2wk") == 1 and "H2:" not in raw_note:
            h_tags.append("H2: >=2wk diligence")
        if ev.get("h3_walkaway") == 1 and "H3:" not in raw_note:
            h_tags.append("H3: reprice/walkaway")
        if h_tags:
            mid_parts.append("; ".join(h_tags) + ".")

    # 4. One-sided upfront bounds, stock range, CVR cues, alternative_to
    if et in spec.WHOLE_BID_EVENT_TYPES:
        pkind = str(ev.get("upfront_price_kind") or "")
        if pkind == "lower_bound" and not any(m in raw_note.lower() for m in _ONE_SIDED_PRICE_MARKERS):
            mid_parts.append(f"At least {derive.cell(ev.get('price_low'))}.")
        elif pkind == "upper_bound" and not any(m in raw_note.lower() for m in _ONE_SIDED_PRICE_MARKERS):
            mid_parts.append(f"Up to {derive.cell(ev.get('price_high'))}.")

    if et in spec.BID_EVENT_TYPES:
        if (
            ev.get("stock_kind") == "range"
            and ev.get("stock_lo") is not None
            and ev.get("stock_hi") is not None
        ):
            s_clause = f"Stock {derive.cell(ev['stock_lo'])}-{derive.cell(ev['stock_hi'])}%."
            if s_clause.lower().rstrip(".") not in raw_note.lower():
                mid_parts.append(s_clause)
        if ev.get("cvr_cohort_partial") == 1:
            terms_txt = str(ev.get("cvr_terms") or "").strip().rstrip(".")
            mid_parts.append(
                f"CVR for subset of cohort ({terms_txt})." if terms_txt else "CVR for subset of cohort."
            )
        elif ev.get("cvr_earnout") == "Y" and ev.get("cvr_terms") and not raw_note:
            mid_parts.append(f"CVR: {ev['cvr_terms']}".rstrip(".") + ".")
        if ev.get("alternative_to_row") is not None:
            mid_parts.append(f"Alternative to #{int(ev['alternative_to_row'])}.")

    # 5. Count: clause for non-integer / range / qualified cohort populations
    _, count_clause = _excel_count_and_clause(ev)
    if count_clause:
        mid_parts.append(count_clause)

    # 6. Trailing provenance (process restart, raised sort_date, also_pages) & user note
    if et == "process_restarted":
        pr = proc_by_num.get(int(ev.get("process") or 0), {})
        last_c = str(pr.get("last_acquirer_contact_date") or "").strip()
        if last_c and last_c not in raw_note:
            tail_parts.append(f"Last acquirer contact: {last_c}.")
        elif ev.get("inferred") == "Y" and not (lead_parts or mid_parts or raw_note):
            tail_parts.append("Inferred process restart.")

    if (
        et == "did_not_submit"
        and ev.get("inferred") == "Y"
        and ev.get("party_role") == "cohort"
        and not (lead_parts or mid_parts or raw_note or tail_parts)
    ):
        tail_parts.append("Inferred non-submitting cohort remainder.")

    sort_d = spec.parse_iso_date(ev.get("sort_date"))
    to_d = spec.parse_iso_date(ev.get("date_to"))
    if ev.get("sort_date_raised") == 1 or (sort_d is not None and to_d is not None and sort_d > to_d):
        combined_check = " ".join([*lead_parts, *mid_parts, raw_note, *tail_parts])
        if not _SORT_RAISED_RE.search(combined_check):
            tail_parts.append("Sort date raised to preserve order.")

    also_raw = str(ev.get("also_pages") or "").strip()
    if also_raw:
        apages = [
            _LEADING_PAGE_PREFIX_RE.sub("", p.strip()).strip()
            for p in also_raw.split(";")
            if p.strip()
        ]
        apages = [p for p in apages if p]
        if apages:
            apfx = (
                "pp."
                if (len(apages) > 1 or any("-" in p or "," in p or "\u2013" in p for p in apages))
                else "p."
            )
            tail_parts.append(f"Also {apfx} {', '.join(apages)}.")

    structural_words = len(" ".join([*lead_parts, *mid_parts, *tail_parts]).split())
    if raw_note:
        budget = max(8, 65 - structural_words)
        trimmed_raw = _trim_words(raw_note, budget)
        all_parts = [*lead_parts, *mid_parts, trimmed_raw, *tail_parts]
    else:
        all_parts = [*lead_parts, *mid_parts, *tail_parts]

    joined = " ".join(p for p in all_parts if p).strip()
    return excel_event, (joined if joined else None)


def _style_sheet(
    ws: Any,
    columns: list[str],
    *,
    width_caps: dict[str, tuple[int, int]] | None = None,
) -> None:
    ws.sheet_state = "visible"
    ws.freeze_panes = "A2"
    max_row = max(1, ws.max_row)
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max_row}"

    for col_idx, col_name in enumerate(columns, start=1):
        hdr = ws.cell(1, col_idx)
        hdr.font = _HEADER_FONT
        hdr.fill = _HEADER_FILL
        hdr.border = _HEADER_BORDER
        hdr.alignment = _HEADER_ALIGN

        max_len = len(col_name) + 2
        for row_idx in range(2, max_row + 1):
            c = ws.cell(row_idx, col_idx)
            if c.value is not None and not (isinstance(c.value, str) and not c.value.strip()):
                c.font = _BODY_FONT
                c.alignment = _BODY_ALIGN
                val_str = c.value.strftime("%m/%d/%Y") if isinstance(c.value, dt.date) else str(c.value)
                first_line = max((len(line) for line in val_str.splitlines()), default=0)
                max_len = max(max_len, min(first_line + 2, 64))

        lo_w, hi_w = (width_caps or {}).get(col_name, (12, 48))
        ws.column_dimensions[get_column_letter(col_idx)].width = max(lo_w, min(hi_w, max_len))


def build_workbook_dict(
    data_or_derived: DerivedDeal | dict[str, Any] | Path | str,
    *,
    slug: str | None = None,
) -> dict[str, Any]:
    """Build in-memory Version 1 workbook sheets (SSOT for both ``project_xlsx`` and ``review_list``)."""
    derived = _coerce_derived(data_or_derived, slug=slug)

    events_by_row: dict[int, dict[str, Any]] = {int(ev["row"]): ev for ev in derived.events}
    part_by_eid: dict[str, dict[str, Any]] = {
        str(p["event_id"]): p for p in derived.participation if p.get("event_id")
    }
    proc_by_num: dict[int, dict[str, Any]] = {
        int(pr["process"]): pr for pr in derived.processes
    }
    partial_exit_rows = _partial_cohort_exit_rows(derived.events)
    used_who_keys_by_proc: dict[int, set[str]] = {}
    if partial_exit_rows:
        for ev in derived.events:
            uk = excel_schema.unit_key(_excel_who(ev))
            if uk:
                used_who_keys_by_proc.setdefault(int(ev["process"]), set()).add(uk)

    ledger_rows: list[dict[str, Any]] = []
    for ev in derived.events:
        et = str(ev.get("event_type") or "")
        is_bid = et in spec.BID_EVENT_TYPES
        is_whole_bid = et in spec.WHOLE_BID_EVENT_TYPES
        is_exit = et in spec.EXIT_EVENT_TYPES

        excel_event, excel_note = _build_excel_event_and_note(
            ev,
            events_by_row=events_by_row,
            part_by_eid=part_by_eid,
            proc_by_num=proc_by_num,
        )
        count_cell, _ = _excel_count_and_clause(ev)
        row_num = int(ev["row"])
        proc_num = int(ev["process"])
        who_cell = (
            _partial_cohort_exit_who(ev, count_cell, used_who_keys_by_proc.setdefault(proc_num, set()))
            if row_num in partial_exit_rows
            else _excel_who(ev)
        )

        rnd_raw = ev.get("round")
        if rnd_raw == "post":
            rnd_cell: Any = "post"
        elif isinstance(rnd_raw, int) and not isinstance(rnd_raw, bool):
            rnd_cell = rnd_raw
        elif isinstance(rnd_raw, str) and rnd_raw.isdigit():
            rnd_cell = int(rnd_raw)
        else:
            rnd_cell = 0

        sort_d = spec.parse_iso_date(ev.get("sort_date"))
        from_d = spec.parse_iso_date(ev.get("date_from"))
        to_d = spec.parse_iso_date(ev.get("date_to"))

        stock_val = ev.get("stock_pct") if is_bid else None
        if stock_val == "":
            stock_val = None

        cvr_flag = (ev.get("cvr_earnout") or None) if is_bid else None
        cvr_val = ev.get("cvr_value") if is_whole_bid else None
        price_low = ev.get("price_low") if is_whole_bid else None
        price_high = ev.get("price_high") if is_whole_bid else None

        ledger_rows.append({
            "#": row_num,
            "When": str(ev.get("when") or "") or None,
            "Who": who_cell,
            "Type": str(ev.get("type") or "") or None,
            "Event": excel_event,
            "Process": proc_num,
            "Round": rnd_cell,
            "Price low": price_low,
            "Price high": price_high,
            "Stock %": stock_val,
            "CVR/earnout": cvr_flag,
            "CVR/earnout value": cvr_val,
            "Formality": (str(ev.get("formality") or "") or None) if is_bid else None,
            "Conditions": (str(ev.get("conditions") or "") or None) if is_bid else None,
            "Due diligence": (str(ev.get("due_diligence") or "") or None) if is_bid else None,
            "Financing": (str(ev.get("financing") or "") or None) if is_bid else None,
            "Regulatory": (str(ev.get("regulatory") or "") or None) if is_bid else None,
            "Antitrust": (str(ev.get("antitrust") or "") or None) if is_bid else None,
            "Exclusivity": (str(ev.get("exclusivity") or "") or None) if is_bid else None,
            "Count": count_cell,
            "Exit reason": (str(ev.get("exit_reason") or "") or None) if is_exit else None,
            "Inferred": "Y" if ev.get("inferred") == "Y" else None,
            "Note": excel_note,
            "Quote and page": _format_quote_and_page(ev.get("quote"), ev.get("page")),
            "Flag": str(ev.get("flag") or "") or None,
            "Reviewer note": None,
            "Sort date": sort_d,
            "Date from": from_d,
            "Date to": to_d,
        })

    round_rows: list[dict[str, Any]] = []
    for rnd in derived.rounds:
        opened_d = spec.parse_iso_date(rnd.get("opened"))
        round_rows.append({
            "Process": int(rnd["process"]),
            "Round": int(rnd["round"]),
            "Opened": opened_d,
            "How opened": str(rnd.get("how_opened") or ""),
            "Who was in": str(rnd.get("who_was_in") or ""),
            "Due dates": str(rnd.get("due_dates") or "none stated"),
            "Deadline outcome": str(rnd.get("deadline_outcome") or "") or None,
            "Finality": str(rnd.get("finality") or ""),
            "Bids received": str(rnd.get("bids_received") or "0"),
            "How it ended": str(rnd.get("how_it_ended") or ""),
        })

    question_rows: list[dict[str, Any]] = []
    for q in derived.questions:
        q_text = str(q.get("question") or "").strip()
        if q.get("kind") == "process" and not q_text.lower().startswith("process:"):
            q_text = f"Process: {q_text}"
        question_rows.append({
            "Q": str(q["q"]),
            "Question": q_text,
            "Recommended answer": str(q.get("recommended_answer") or ""),
            "Why, with page": str(q.get("why_with_page") or ""),
            "Rows affected": str(q.get("rows_affected") or "Deal-level"),
            "What changes if answered differently": str(
                q.get("what_changes_if_answered_differently") or ""
            ),
            "Reviewer note": None,
        })

    d = derived.deal
    fact_values: dict[str, Any] = {
        "Target": str(d.get("target") or ""),
        "Acquirer": str(d.get("acquirer") or "None"),
        "Acquirer type": str(d.get("acquirer_type") or "") or "Unknown (no agreement signed)",
        "Agreed price and consideration": str(d.get("agreed_price") or ""),
        "Merger agreement signed": str(d.get("merger_signed") or "") or "Not signed",
        "Merger announced": str(d.get("merger_announced") or "") or "None reported",
        "Filing type and date": str(d.get("filing") or ""),
        "Background pages": str(d.get("background_pages") or ""),
        "Initiation": str(d.get("initiation_excel") or "") or "target-led",
        "Number of processes": int(d.get("number_of_processes") or 1),
        "Earlier approaches": str(d.get("earlier_approaches") or "None reported"),
        "Auction screen": str(d.get("auction_screen") or "Not met (process 1): 0 parties signed NDAs"),
        "Whole-company bids": str(d.get("whole_company_bids") or "No — none reported"),
        "Currency and units of bid prices": str(d.get("currency_units") or "USD per share"),
        "Target financial advisers": str(d.get("target_financial_advisers") or "None reported"),
        "Target legal advisers": str(d.get("target_legal_advisers") or "None reported"),
        "Account": str(d.get("account") or ""),
    }

    return {
        "ledger": ledger_rows,
        "rounds": round_rows,
        "questions": question_rows,
        "facts": fact_values,
    }


def project_xlsx(
    data_or_derived: DerivedDeal | dict[str, Any] | Path | str,
    xlsx_path: Path | str,
    *,
    slug: str | None = None,
) -> Path:
    """Compile a ``ledger-json-v1`` deal or ``DerivedDeal`` into a Version 1 4-sheet ``.xlsx``."""
    out_path = ensure_safe_output_path(xlsx_path, option="--xlsx")
    wb_data = build_workbook_dict(data_or_derived, slug=slug)

    wb = openpyxl.Workbook()

    # ------------------------------------------------------------------
    # Sheet 1: Deal ledger (29 columns from schema.LEDGER_COLUMNS)
    # ------------------------------------------------------------------
    ws_ledger = wb.active
    ws_ledger.title = excel_schema.LEDGER_SHEET
    ws_ledger.append(list(excel_schema.LEDGER_COLUMNS))

    for row_map in wb_data["ledger"]:
        ws_ledger.append([row_map[col] for col in excel_schema.LEDGER_COLUMNS])

    date_col_indices = [excel_schema.LEDGER_COLUMNS.index(c) + 1 for c in excel_schema.DATE_COLUMNS]
    price_col_indices = [
        excel_schema.LEDGER_COLUMNS.index(c) + 1
        for c in ("Price low", "Price high", "CVR/earnout value")
    ]
    for r_idx in range(2, ws_ledger.max_row + 1):
        for c_idx in date_col_indices:
            c = ws_ledger.cell(r_idx, c_idx)
            if isinstance(c.value, dt.date):
                c.number_format = "mm/dd/yyyy"
        for c_idx in price_col_indices:
            c = ws_ledger.cell(r_idx, c_idx)
            if isinstance(c.value, (int, float)) and not isinstance(c.value, bool):
                c.number_format = "#,##0.00##"

    _style_sheet(ws_ledger, list(excel_schema.LEDGER_COLUMNS), width_caps=_LEDGER_WIDTH_CAPS)

    # ------------------------------------------------------------------
    # Sheet 2: Rounds (10 columns from schema.ROUND_COLUMNS)
    # ------------------------------------------------------------------
    ws_rounds = wb.create_sheet(excel_schema.ROUNDS_SHEET)
    ws_rounds.append(list(excel_schema.ROUND_COLUMNS))

    opened_col_idx = excel_schema.ROUND_COLUMNS.index("Opened") + 1
    for rnd_map in wb_data["rounds"]:
        ws_rounds.append([rnd_map[col] for col in excel_schema.ROUND_COLUMNS])

    for r_idx in range(2, ws_rounds.max_row + 1):
        c = ws_rounds.cell(r_idx, opened_col_idx)
        if isinstance(c.value, dt.date):
            c.number_format = "mm/dd/yyyy"

    _style_sheet(
        ws_rounds,
        list(excel_schema.ROUND_COLUMNS),
        width_caps={
            "Process": (8, 10),
            "Round": (8, 10),
            "Opened": (12, 14),
            "How opened": (22, 42),
            "Who was in": (18, 36),
            "Due dates": (16, 30),
            "Deadline outcome": (18, 28),
            "Finality": (18, 22),
            "Bids received": (16, 34),
            "How it ended": (24, 44),
        },
    )

    # ------------------------------------------------------------------
    # Sheet 3: Questions (7 columns from schema.QUESTION_COLUMNS)
    # ------------------------------------------------------------------
    ws_questions = wb.create_sheet(excel_schema.QUESTIONS_SHEET)
    ws_questions.append(list(excel_schema.QUESTION_COLUMNS))

    for q_map in wb_data["questions"]:
        ws_questions.append([q_map[col] for col in excel_schema.QUESTION_COLUMNS])

    _style_sheet(
        ws_questions,
        list(excel_schema.QUESTION_COLUMNS),
        width_caps={
            "Q": (6, 8),
            "Question": (28, 48),
            "Recommended answer": (24, 42),
            "Why, with page": (28, 48),
            "Rows affected": (14, 24),
            "What changes if answered differently": (26, 46),
            "Reviewer note": (14, 22),
        },
    )

    # ------------------------------------------------------------------
    # Sheet 4: Deal facts (17 prescribed fields from schema.FACT_FIELDS)
    # ------------------------------------------------------------------
    ws_facts = wb.create_sheet(excel_schema.FACTS_SHEET)
    ws_facts.append(list(excel_schema.FACT_COLUMNS))

    fact_values = wb_data["facts"]
    for field_name in excel_schema.FACT_FIELDS:
        ws_facts.append([field_name, fact_values[field_name]])

    _style_sheet(
        ws_facts,
        list(excel_schema.FACT_COLUMNS),
        width_caps={"Field": (32, 38), "Value": (48, 84)},
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    wb.close()
    return out_path


# ---------------------------------------------------------------------------
# Standalone Static HTML Review Report (<deal>_review.html)
# ---------------------------------------------------------------------------
def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_price_span(low: Any, high: Any, kind: str, unpriced: str) -> str:
    if kind == "point" and low is not None:
        return f"${float(low):,.2f}"
    if kind == "range" and low is not None and high is not None:
        return f"${float(low):,.2f}\u2013${float(high):,.2f}"
    if kind == "lower_bound" and low is not None:
        return f"\u2265 ${float(low):,.2f}"
    if kind == "upper_bound" and high is not None:
        return f"\u2264 ${float(high):,.2f}"
    return f"Unpriced ({unpriced})" if unpriced else "Unpriced"


def _fmt_live_bounds(lo: Any, hi: Any, pt: Any) -> str:
    if lo is None and hi is None:
        return "\u2014"
    hi_str = "open" if hi is None else str(hi)
    base = f"{lo}" if (hi is not None and lo == hi) else f"[{lo}, {hi_str}]"
    if pt is not None and (hi is None or lo != hi):
        return f"{base} (pt {pt})"
    return base


def _reading_badge(val: str) -> str:
    if val == "Formal":
        return '<span class="badge badge-formal">F</span>'
    if val == "Informal":
        return '<span class="badge badge-informal">I</span>'
    return '<span class="badge badge-unclear">?</span>'


def project_html(
    data_or_derived: DerivedDeal | dict[str, Any] | Path | str,
    html_path: Path | str,
    *,
    slug: str | None = None,
) -> Path:
    """Compile a standalone, zero-dependency static HTML review report for one deal."""
    out_path = ensure_safe_output_path(html_path, option="--html")
    derived = _coerce_derived(data_or_derived, slug=slug)
    d = derived.deal

    events_by_eid: dict[str, dict[str, Any]] = {
        str(ev["event_id"]): ev for ev in derived.events if ev.get("event_id")
    }

    priority_rank = {"high": 0, "medium": 1, "low": 2}
    sorted_flags = sorted(
        derived.audit_flags,
        key=lambda f: (priority_rank.get(str(f.get("priority") or "low"), 3), f.get("row") or 0),
    )
    high_flags = [f for f in sorted_flags if f.get("priority") == "high"]
    med_flags = [f for f in sorted_flags if f.get("priority") == "medium"]
    low_flags = [f for f in sorted_flags if f.get("priority") == "low"]

    # 1. Questions HTML section (with inline verbatim quotes from referenced events)
    q_cards: list[str] = []
    for q in derived.questions:
        q_eids = [x.strip() for x in str(q.get("event_ids") or "").split(";") if x.strip()]
        quote_items: list[str] = []
        for eid in q_eids:
            ev = events_by_eid.get(eid)
            if ev is not None:
                quote_items.append(
                    f'<li><strong>#{_esc(ev["row"])} ({_esc(ev["when"])} &middot; {_esc(ev["who"])}):</strong> '
                    f'&ldquo;{_esc(ev["quote"])}&rdquo; <span class="muted">(p. {_esc(ev["page"])})</span></li>'
                )
        quotes_html = (
            f'<ul class="quote-list">{"".join(quote_items)}</ul>'
            if quote_items
            else ""
        )
        kind_cls = "badge-proc" if q.get("kind") == "process" else "badge-sub"
        q_cards.append(
            f'<article class="card q-card">'
            f'<div class="card-head">'
            f'<span class="q-id">{_esc(q["q"])}</span>'
            f'<span class="badge {kind_cls}">{_esc(q["kind"])}</span>'
            f'<span class="rows-chip">Rows: {_esc(q["rows_affected"])}</span>'
            f"</div>"
            f'<h3>{_esc(q["question"])}</h3>'
            f'<p><strong>Recommended answer:</strong> {_esc(q["recommended_answer"])}</p>'
            f'<p><strong>Why:</strong> {_esc(q["why_with_page"])}</p>'
            f"{quotes_html}"
            f'<p class="impact"><strong>If answered differently:</strong> '
            f'{_esc(q["what_changes_if_answered_differently"])}</p>'
            f"</article>"
        )
    questions_section = (
        "".join(q_cards)
        if q_cards
        else '<p class="empty-note">No open source ambiguities recorded in <code>questions[]</code>.</p>'
    )

    # 2. Priority-sorted audit flags HTML section (high/medium expanded, low collapsible)
    def _render_flag_rows(items: list[dict[str, Any]]) -> str:
        rows_html: list[str] = []
        for fl in items:
            prio = str(fl.get("priority") or "low")
            loc_parts: list[str] = []
            if fl.get("process"):
                loc_parts.append(f"P{fl['process']}")
            if fl.get("round") not in ("", None):
                loc_parts.append(f"R{fl['round']}")
            if fl.get("row") is not None:
                loc_parts.append(f"#{fl['row']}")
            loc_str = " ".join(loc_parts) or "Deal"
            rows_html.append(
                f"<tr>"
                f'<td><span class="badge badge-{_esc(prio)}">{_esc(prio.upper())}</span></td>'
                f"<td><code>{_esc(fl.get('code'))}</code></td>"
                f"<td>{_esc(loc_str)}</td>"
                f"<td>{_esc(fl.get('who') or '\u2014')}</td>"
                f"<td>{_esc(fl.get('message'))}</td>"
                f"</tr>"
            )
        return (
            '<div class="table-wrap"><table class="data-table">'
            "<thead><tr><th>Priority</th><th>Code</th><th>Ref</th><th>Actor</th><th>Detail</th></tr></thead>"
            f'<tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    flag_blocks: list[str] = []
    if high_flags:
        flag_blocks.append(
            f'<details open class="flag-group flag-high">'
            f"<summary>High-Priority Audit Flags ({len(high_flags)})</summary>"
            f"{_render_flag_rows(high_flags)}</details>"
        )
    if med_flags:
        flag_blocks.append(
            f'<details open class="flag-group flag-medium">'
            f"<summary>Medium-Priority Audit Flags ({len(med_flags)})</summary>"
            f"{_render_flag_rows(med_flags)}</details>"
        )
    if low_flags:
        flag_blocks.append(
            f'<details class="flag-group flag-low">'
            f"<summary>Low-Priority Mechanical &amp; Auto-Closure Logs ({len(low_flags)} &mdash; click to expand)</summary>"
            f"{_render_flag_rows(low_flags)}</details>"
        )
    audit_section = (
        "".join(flag_blocks)
        if flag_blocks
        else '<p class="empty-note">Zero automated audit flags triggered.</p>'
    )

    # 3. Chronological Bid / Formality / Conditions / CVR / Live-Rival Progression Table
    bid_rows_html: list[str] = []
    for b in derived.bids:
        upfront_disp = _fmt_price_span(
            b.get("price_low"),
            b.get("price_high"),
            str(b.get("upfront_price_kind") or ""),
            str(b.get("unpriced_basis") or ""),
        )
        stock_disp = (
            f"{b['stock_lo']}\u2013{b['stock_hi']}%"
            if b.get("stock_kind") == "range" and b.get("stock_lo") is not None
            else (f"{b['stock_pct']}%" if b.get("stock_kind") == "exact" else str(b.get("stock_pct") or "\u2014"))
        )
        if b.get("cvr_earnout") == "Y":
            if b.get("cvr_value") is not None:
                cvr_disp = f"+${float(b['cvr_value']):,.2f} max"
                if b.get("package_low") is not None and b.get("package_high") is not None:
                    pkg_lo, pkg_hi = float(b["package_low"]), float(b["package_high"])
                    pkg_s = f"${pkg_lo:,.2f}" if pkg_lo == pkg_hi else f"${pkg_lo:,.2f}\u2013${pkg_hi:,.2f}"
                    cvr_disp += f" (pkg {pkg_s})"
            else:
                cvr_disp = "Unquantified CVR"
        else:
            cvr_disp = "\u2014"

        h_list = [
            tag
            for tag, active in (
                ("H1", b.get("h1_financing")),
                ("H2", b.get("h2_diligence_2wk")),
                ("H3", b.get("h3_walkaway")),
            )
            if active == 1
        ]
        cond_label = str(b.get("conditions") or "")
        if cond_label == "Heavy" and h_list:
            cond_label = f"Heavy ({','.join(h_list)})"
        cond_detail = (
            f"DD: {b.get('due_diligence')} | Fin: {b.get('financing')} | "
            f"Reg: {b.get('regulatory')}{' [AT]' if b.get('antitrust') == 'Y' else ''} | "
            f"Excl: {b.get('exclusivity')}"
        )

        ev_tags: list[str] = [_esc(b.get("event"))]
        if b.get("same_offer_of") is not None:
            ev_tags.append(f'<span class="chip">Same as #{_esc(b["same_offer_of"])}</span>')
        if b.get("formal_upgrade_any") == 1:
            ev_tags.append(
                f'<span class="chip chip-up">Upgrade ({_esc(b.get("formal_upgrade_readings"))})</span>'
            )
        if b.get("returns_to_older_price") == 1:
            ev_tags.append('<span class="chip chip-up">Price return</span>')

        live_disp = _fmt_live_bounds(b.get("live_lo"), b.get("live_hi"), b.get("live_point"))
        readings_cells = "".join(_reading_badge(str(b.get(r) or "")) for r in derive.FORMALITY_READINGS)

        bid_rows_html.append(
            f"<tr>"
            f"<td><strong>#{_esc(b['row'])}</strong></td>"
            f"<td>P{_esc(b['process'])} R{_esc(b['round'])}</td>"
            f"<td>{_esc(b['when'])}</td>"
            f"<td><strong>{_esc(b['who'])}</strong><br><span class=\"muted\">{_esc(b['type'])}</span></td>"
            f'<td>{" ".join(ev_tags)}</td>'
            f"<td><strong>{_esc(upfront_disp)}</strong></td>"
            f"<td>{_esc(stock_disp)}</td>"
            f"<td>{_esc(cvr_disp)}</td>"
            f'<td class="readings-cell">{readings_cells}</td>'
            f'<td><strong>{_esc(cond_label)}</strong><br><span class="muted">{_esc(cond_detail)}</span></td>'
            f"<td>{_esc(live_disp)}</td>"
            f'<td>&ldquo;{_esc(b["quote"])}&rdquo; <span class="muted">(p. {_esc(b["page"])})</span>'
            + (f'<br><span class="note-txt">{_esc(b["note"])}</span>' if b.get("note") else "")
            + "</td></tr>"
        )

    bids_table_html = (
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr>"
        "<th>#</th><th>Stage</th><th>When</th><th>Bidder</th><th>Event</th>"
        "<th>Upfront</th><th>Stock %</th><th>CVR / Package</th>"
        "<th>T0 T1 T1u T2 T1_T2 T3</th><th>Conditions</th><th>Live Rivals</th><th>Provenance</th>"
        "</tr></thead>"
        f'<tbody>{"".join(bid_rows_html)}</tbody></table></div>'
        if bid_rows_html
        else '<p class="empty-note">Zero whole-company bids in this deal.</p>'
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(derived.slug)} &mdash; Deal Ledger Review</title>
<style>
  :root {{
    --bg: #f8fafc;
    --surface: #ffffff;
    --border: #cbd5e1;
    --text: #0f172a;
    --muted: #475569;
    --accent: #1d4ed8;
    --formal-bg: #dcfce7;
    --formal-fg: #166534;
    --informal-bg: #fef3c7;
    --informal-fg: #92400e;
    --high-bg: #fee2e2;
    --high-fg: #991b1b;
    --med-bg: #ffedd5;
    --med-fg: #9a3412;
    --low-bg: #e2e8f0;
    --low-fg: #334155;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    line-height: 1.5;
    color: var(--text);
    background: var(--bg);
  }}
  main {{ max-width: 1380px; margin: 0 auto; }}
  .banner {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 20px 24px;
    margin-bottom: 20px;
  }}
  .banner h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
  .meta-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 10px 18px;
    margin: 14px 0;
    padding: 12px 0;
    border-top: 1px solid var(--border);
    border-bottom: 1px solid var(--border);
  }}
  .meta-item span {{ display: block; font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em; }}
  .meta-item strong {{ font-size: 14px; }}
  .account {{ margin: 10px 0 0 0; color: var(--text); }}
  section {{ margin-bottom: 24px; }}
  section > h2 {{ font-size: 17px; margin: 0 0 10px 0; padding-bottom: 6px; border-bottom: 2px solid var(--border); }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 14px 18px;
    margin-bottom: 12px;
  }}
  .card-head {{ display: flex; align-items: center; gap: 8px; margin-bottom: 6px; flex-wrap: wrap; }}
  .q-id {{ font-weight: 700; color: var(--accent); }}
  .rows-chip {{ font-size: 12px; color: var(--muted); margin-left: auto; }}
  .card h3 {{ margin: 4px 0 8px 0; font-size: 15px; }}
  .card p {{ margin: 6px 0; }}
  .quote-list {{ margin: 8px 0; padding-left: 20px; color: var(--text); font-size: 13px; }}
  .quote-list li {{ margin-bottom: 4px; }}
  .impact {{ color: var(--muted); font-size: 13px; }}
  .flag-group {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 14px;
    margin-bottom: 10px;
  }}
  .flag-group summary {{ cursor: pointer; font-weight: 600; padding: 4px 0; }}
  .table-wrap {{ overflow-x: auto; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; }}
  .flag-group .table-wrap {{ border: none; margin-top: 8px; }}
  table.data-table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  table.data-table th, table.data-table td {{
    padding: 8px 10px;
    border-bottom: 1px solid #e2e8f0;
    text-align: left;
    vertical-align: top;
  }}
  table.data-table th {{ background: #f1f5f9; font-weight: 600; white-space: nowrap; }}
  .badge {{
    display: inline-block;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 700;
    margin-right: 2px;
  }}
  .badge-formal {{ background: var(--formal-bg); color: var(--formal-fg); }}
  .badge-informal {{ background: var(--informal-bg); color: var(--informal-fg); }}
  .badge-unclear {{ background: var(--low-bg); color: var(--low-fg); }}
  .badge-high {{ background: var(--high-bg); color: var(--high-fg); }}
  .badge-medium {{ background: var(--med-bg); color: var(--med-fg); }}
  .badge-low {{ background: var(--low-bg); color: var(--low-fg); }}
  .badge-proc {{ background: #dbeafe; color: #1e40af; }}
  .badge-sub {{ background: #ede9fe; color: #5b21b6; }}
  .chip {{
    display: inline-block;
    padding: 1px 5px;
    border-radius: 4px;
    background: #e2e8f0;
    font-size: 11px;
  }}
  .chip-up {{ background: #dbeafe; color: #1e40af; font-weight: 600; }}
  .readings-cell {{ white-space: nowrap; }}
  .muted {{ color: var(--muted); font-size: 12px; }}
  .note-txt {{ color: #334155; font-size: 12px; font-style: italic; }}
  .empty-note {{ color: var(--muted); font-style: italic; margin: 8px 0; }}
</style>
</head>
<body>
<main>
  <header class="banner">
    <h1>{_esc(d.get("target"))} <span class="muted">({_esc(derived.slug)})</span></h1>
    <div class="muted">Filing: <strong>{_esc(d.get("filing"))}</strong> &middot; Background pp. {_esc(d.get("background_pages"))} &middot; Schema: <code>{_esc(derived.schema_version)}</code></div>
    <div class="meta-grid">
      <div class="meta-item"><span>Acquirer</span><strong>{_esc(d.get("acquirer"))} ({_esc(d.get("acquirer_type") or "None")})</strong></div>
      <div class="meta-item"><span>Agreed Consideration</span><strong>{_esc(d.get("agreed_price"))}</strong></div>
      <div class="meta-item"><span>Processes &amp; Initiation</span><strong>{_esc(d.get("number_of_processes"))} process(es) &middot; {_esc(d.get("initiation_excel") or "not derivable")}</strong></div>
      <div class="meta-item"><span>Auction Screen</span><strong>{_esc(d.get("auction_screen"))}</strong></div>
      <div class="meta-item"><span>Whole-Company Bids</span><strong>{_esc(d.get("whole_bid_count"))} total ({_esc(d.get("formal_bid_count_t1"))} T1 Formal, {_esc(d.get("other_scope_bid_count"))} other-scope)</strong></div>
      <div class="meta-item"><span>Events &amp; Auto-Closures</span><strong>{_esc(d.get("event_count"))} events ({_esc(d.get("auto_exit_count"))} Layer-3 auto exits)</strong></div>
    </div>
    <p class="account"><strong>Account:</strong> {_esc(d.get("account"))}</p>
  </header>

  <section id="questions">
    <h2>Genuine Source Questions ({len(derived.questions)})</h2>
    {questions_section}
  </section>

  <section id="audit-flags">
    <h2>Automated Economic Audit Flags ({len(high_flags)} high, {len(med_flags)} medium, {len(low_flags)} low)</h2>
    {audit_section}
  </section>

  <section id="bid-progression">
    <h2>Chronological Bid, Formality (T0&ndash;T3 / T1_T2) &amp; Live-Rival Progression ({len(derived.bids)})</h2>
    {bids_table_html}
  </section>
</main>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8", newline="\n")
    return out_path


def project_deal(
    json_path: Path | str,
    *,
    xlsx_path: Path | str | None = None,
    html_path: Path | str | None = None,
    slug: str | None = None,
) -> dict[str, Path]:
    """Convenience wrapper compiling ``json_path`` into ``.xlsx`` and/or ``_review.html``."""
    src = Path(json_path)
    derived = derive.derive_file(src, slug=slug)
    target_xlsx = Path(xlsx_path) if xlsx_path is not None else src.with_name(f"{derived.slug}.xlsx")
    target_html = (
        Path(html_path)
        if html_path is not None
        else src.with_name(f"{derived.slug}_review.html")
    )
    ensure_safe_output_path(target_xlsx, option="--xlsx")
    ensure_safe_output_path(target_html, option="--html")
    return {
        "xlsx": project_xlsx(derived, target_xlsx),
        "html": project_html(derived, target_html),
    }
