"""Layer 2 Read-Only Excel Audit Export (``<deal>.xlsx``).

Projects a ``DerivedDeal`` (or raw ``ledger-json-v2`` dict / JSON file) into a
clean, readable audit workbook in a single ``openpyxl.Workbook()`` pass via
``io.BytesIO`` (zero temp files, zero resave, zero Excel-mangling hacks).

Sheets:
1. ``Deal ledger``: chronological event table with derived formality, conditions,
   and live bidder counts alongside clean un-mangled party names and notes.
2. ``Rounds``: round summary with requests.
3. ``Parties``: deduplicated party roster with bid counts.
4. ``Questions & Flags``: hard blocks (``block.*``), extraction questions, and
   non-blocking high/medium audit flags.
5. ``Deal facts``: deal summary fields and schema/derive/export metadata.
6. ``Source`` *(optional, when ``source_rows`` is provided)*: filing provenance
   and clickable EDGAR links.
"""

from __future__ import annotations

import datetime as dt
import io
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from . import derive
from .derive import DerivedDeal
from .spec import (
    FORMALITY_READINGS,
    FORBIDDEN_FILES,
    FORBIDDEN_OUT,
    REPO_ROOT,
    UnsafeOutputPathError,
    ensure_safe_output_path,
)

_LEADING_PAGE_PREFIX_RE = re.compile(r"^\s*pp?\.\s*", re.IGNORECASE)

_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="1F2937")
_BODY_FONT = Font(name="Calibri", size=11, bold=False, color="111827")
_SYNTHETIC_FONT = Font(name="Calibri", size=11, italic=True, color="4B5563")
_BLOCK_FONT = Font(name="Calibri", size=11, bold=True, color="991B1B")
_LINK_FONT = Font(name="Calibri", size=11, color="1D4ED8", underline="single")

_HEADER_FILL = PatternFill(fill_type="solid", start_color="E5E7EB", end_color="E5E7EB")
_SYNTHETIC_FILL = PatternFill(fill_type="solid", start_color="F9FAFB", end_color="F9FAFB")
_BLOCK_FILL = PatternFill(fill_type="solid", start_color="FEE2E2", end_color="FEE2E2")
_HIGH_FILL = PatternFill(fill_type="solid", start_color="FEF3C7", end_color="FEF3C7")

_HEADER_BORDER = Border(bottom=Side(style="thin", color="9CA3AF"))
_HEADER_ALIGN = Alignment(wrap_text=True, vertical="center", horizontal="left")
_BODY_ALIGN = Alignment(wrap_text=True, vertical="top", horizontal="left")

_LEDGER_HEADERS: tuple[str, ...] = (
    "#",
    "When",
    "Who",
    "Type",
    "Event",
    "Process",
    "Round",
    "Price low",
    "Price high",
    "Stock %",
    "CVR/earnout",
    "CVR/earnout value",
    "Formality (T0)",
    "T1",
    "T1_T2",
    "Conditions",
    "Due diligence",
    "Financing",
    "Regulatory",
    "Antitrust",
    "Exclusivity",
    "Count",
    "Live bidders",
    "Exit reason",
    "Inferred",
    "Note",
    "Quote and page",
    "Flag",
    "Sort date",
    "Date from",
    "Date to",
    "Event ID",
    "Basis for T0",
    "Basis for Conditions",
    "Heavy triggers",
    "Formal upgrades",
    "Other readings vs T1",
    "Participation",
    "Request",
    "Response timing",
    "Contingent terms",
    "Exit by",
    "C1",
    "C2",
    "T1 price observation",
    "T1_T2 price observation",
    "Financing with persistence",
    "T1 with persistence",
    "Price observation with persistence",
)

_LEDGER_WIDTH_CAPS: dict[str, tuple[int, int]] = {
    "#": (5, 7),
    "When": (12, 18),
    "Who": (14, 30),
    "Type": (11, 14),
    "Event": (16, 24),
    "Process": (8, 10),
    "Round": (8, 10),
    "Price low": (10, 14),
    "Price high": (10, 14),
    "Stock %": (10, 14),
    "CVR/earnout": (12, 14),
    "CVR/earnout value": (16, 18),
    "Formality (T0)": (13, 15),
    "T1": (10, 12),
    "T1_T2": (10, 12),
    "Conditions": (11, 14),
    "Due diligence": (13, 16),
    "Financing": (12, 16),
    "Regulatory": (12, 16),
    "Antitrust": (10, 12),
    "Exclusivity": (12, 16),
    "Count": (8, 12),
    "Live bidders": (11, 14),
    "Exit reason": (18, 28),
    "Inferred": (9, 11),
    "Note": (28, 56),
    "Quote and page": (34, 60),
    "Flag": (8, 14),
    "Sort date": (12, 14),
    "Date from": (12, 14),
    "Date to": (12, 14),
    "Basis for Conditions": (20, 45),
    "Basis for T0": (17, 32),
    "Other readings vs T1": (20, 38),
    "Contingent terms": (18, 46),
}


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


def _set_safe_cell(cell_obj: Any, value: Any) -> None:
    if value is None:
        cell_obj.value = ""
        return
    cell_obj.value = value
    if isinstance(value, str) and value.startswith("="):
        cell_obj.data_type = "s"


def _fmt_range(lo: int | None, hi: int | None) -> str:
    if lo is None:
        return ""
    if hi is None:
        return f"{lo}+"
    if lo == hi:
        return str(lo)
    return f"{lo}-{hi}"


def _fmt_count(ev: dict[str, Any]) -> Any:
    if ev.get("count") is not None:
        return ev["count"]
    lo = ev.get("count_lo")
    hi = ev.get("count_hi")
    if lo is None:
        return ""
    if hi is None:
        return f"{lo}+"
    if lo == hi:
        return lo
    return f"{lo}-{hi}"


def _fmt_note(ev: dict[str, Any]) -> str:
    parts: list[str] = []
    raw_note = str(ev.get("note") or "").strip()
    if raw_note:
        parts.append(raw_note)
    if ev.get("source_event_id"):
        parts.append(f"[From {ev['source_event_id']}]")
    if ev.get("unpriced_basis"):
        parts.append(f"[{ev['unpriced_basis'].replace('_', ' ')}]")
    if ev.get("same_offer_of") is not None:
        parts.append(f"[Same offer as #{ev['same_offer_of']}]")
    if ev.get("alternative_to_row") is not None:
        parts.append(f"[Alternative to #{ev['alternative_to_row']}]")
    os_scope = str(ev.get("other_scope_text") or "").strip()
    if os_scope:
        os_cons = str(ev.get("other_scope_consideration") or "").strip()
        suffix = f"{os_scope}; {os_cons}" if os_cons else os_scope
        parts.append(f"[Other scope: {suffix}]")
    return " ".join(parts)


def _fmt_quote_and_page(ev: dict[str, Any]) -> str:
    q_text = str(ev.get("quote") or "").strip()
    if not q_text:
        return ""
    raw_page = _LEADING_PAGE_PREFIX_RE.sub("", str(ev.get("page") or "").strip()).strip()
    raw_page = raw_page.replace("(", "[").replace(")", "]")
    also = str(ev.get("also_pages") or "").strip()
    if raw_page:
        prefix = "pp." if ("," in raw_page or "-" in raw_page or "\u2013" in raw_page) else "p."
        loc = f"{prefix} {raw_page}" + (f"; also {also}" if also else "")
        return f'"{q_text}" ({loc})'
    return f'"{q_text}"'


def _style_sheet(
    ws: Worksheet,
    headers: Sequence[str],
    *,
    width_caps: dict[str, tuple[int, int]] | None = None,
    autofilter: bool = True,
) -> None:
    ws.freeze_panes = "A2"
    if autofilter and ws.max_row >= 1 and len(headers) >= 1:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"

    for col_idx, header in enumerate(headers, start=1):
        hdr_cell = ws.cell(row=1, column=col_idx)
        hdr_cell.font = _HEADER_FONT
        hdr_cell.fill = _HEADER_FILL
        hdr_cell.border = _HEADER_BORDER
        hdr_cell.alignment = _HEADER_ALIGN

        min_w, max_w = (width_caps or {}).get(header, (12, 48))
        best = len(header) + 2
        for row_idx in range(2, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None or val == "":
                continue
            longest_line = max((len(line) for line in str(val).splitlines()), default=0)
            best = max(best, longest_line + 2)
        ws.column_dimensions[get_column_letter(col_idx)].width = max(min_w, min(max_w, best))

    ws.row_dimensions[1].height = 34


def _append_styled_row(
    ws: Worksheet,
    values: Sequence[Any],
    *,
    font: Font = _BODY_FONT,
    fill: PatternFill | None = None,
) -> int:
    row_idx = ws.max_row + 1
    for col_idx, val in enumerate(values, start=1):
        c = ws.cell(row=row_idx, column=col_idx)
        _set_safe_cell(c, val)
        c.font = font
        c.alignment = _BODY_ALIGN
        if fill is not None:
            c.fill = fill
    return row_idx


def _write_deal_ledger_sheet(ws: Worksheet, derived: DerivedDeal) -> None:
    ws.title = "Deal ledger"
    ws.append(list(_LEDGER_HEADERS))

    bids = {bid["event_id"]: bid for bid in derived.bids}
    for ev in derived.events:
        bid = bids.get(ev["event_id"], {})
        basis = ", ".join(label for key, label in (
            ("basis_documents", "Documents"), ("basis_final_round", "Final round"),
            ("basis_definitive_neg", "Definitive negotiation"),
        ) if ev.get(key))
        differences = ", ".join(f"{key} {ev[key]}" for key in FORMALITY_READINGS
                                if ev.get(key) and ev[key] != ev.get("T1"))
        row_vals = [
            ev.get("row"),
            ev.get("when", ""),
            ev.get("who", ""),
            ev.get("type", ""),
            ev.get("event", ""),
            ev.get("process"),
            ev.get("round", ""),
            ev.get("price_low"),
            ev.get("price_high"),
            ev.get("stock_pct", ""),
            ev.get("cvr_earnout", ""),
            ev.get("cvr_value"),
            ev.get("formality", ""),
            ev.get("T1", ""),
            ev.get("T1_T2", ""),
            ev.get("conditions", ""),
            ev.get("due_diligence", ""),
            ev.get("financing", ""),
            ev.get("regulatory", ""),
            ev.get("antitrust", ""),
            ev.get("exclusivity", ""),
            _fmt_count(ev),
            _fmt_range(ev.get("live_lo"), ev.get("live_hi")),
            ev.get("exit_reason", ""),
            ev.get("inferred", ""),
            _fmt_note(ev),
            _fmt_quote_and_page(ev),
            ev.get("flag", ""),
            ev.get("sort_date", ""),
            ev.get("date_from", ""),
            ev.get("date_to", ""),
            ev["event_id"],
            basis,
            ev.get("conditions_basis"),
            ev.get("heavy_triggers"),
            ev.get("formal_upgrade_readings"),
            differences,
            ev.get("participation_status"),
            ev.get("request_id"),
            ev.get("response_timing"),
            ev.get("cvr_terms"),
            ev.get("exit_actor"),
            ev.get("exit__inferred_as_dropout"),
            ev.get("exit__inferred_as_censoring"),
            bid.get("price_obs_terms__T1"),
            bid.get("price_obs_terms__T1_T2"),
            bid.get("financing_persistent"),
            bid.get("T1_fin_persist"),
            bid.get("price_obs_terms__T1_fin_persist"),
        ]
        is_syn = bool(ev.get("is_synthetic"))
        _append_styled_row(
            ws,
            row_vals,
            font=_SYNTHETIC_FONT if is_syn else _BODY_FONT,
            fill=_SYNTHETIC_FILL if is_syn else None,
        )

    _style_sheet(ws, _LEDGER_HEADERS, width_caps=_LEDGER_WIDTH_CAPS, autofilter=True)
    ws.freeze_panes = "D2"


def _write_rounds_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = (
        "Process",
        "Round",
        "Opened",
        "How opened",
        "Finality",
        "Who was in",
        "Due dates",
        "Deadline outcome",
        "Bids received",
        "At opening",
        "Admitted",
        "Requests and responses",
    )
    ws = wb.create_sheet("Rounds")
    ws.append(list(headers))
    for r in derived.rounds:
        requests = []
        for d in derived.deadlines:
            if d["round_id"] != r["round_id"] or not d.get("request_id"):
                continue
            due = d["due_date"] or d["due_date_text"]
            status = d["deadline_outcome_excel"] or d["due_date_status"].replace("_", " ")
            line = f"{d['request_id']} / {due} / {d['recipient_names']} / {status}"
            if d["response_ids"]:
                line += f" / on time {d['response_ids']}"
            if d["late_bid_ids"]:
                line += f" / accepted late {d['late_bid_ids']}"
            if d["uncertain_timing_ids"]:
                line += f" / timing uncertain {d['uncertain_timing_ids']}"
            if d["extended_party_ids"]:
                line += f" / extra time for {d['extended_party_ids']}"
            requests.append(line)
        _append_styled_row(
            ws,
            [
                r.get("process"),
                r.get("round"),
                r.get("opened", ""),
                r.get("how_opened", ""),
                r.get("finality", ""),
                r.get("who_was_in", ""),
                r.get("due_dates", ""),
                r.get("deadline_outcome", ""),
                r.get("bids_received", ""),
                _fmt_range(r["live_open_lo"], r["live_open_hi"]),
                _fmt_range(r["admitted_lo"], r["admitted_hi"]),
                "\n".join(requests),
            ],
        )
    _style_sheet(ws, headers, autofilter=True)


def _write_parties_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = (
        "Party ID",
        "Name",
        "Role",
        "Type",
        "Partial only",
        "Whole bids",
        "Formal bids (T1)",
        "Advisers",
        "Note",
    )
    ws = wb.create_sheet("Parties")
    ws.append(list(headers))
    for p in derived.parties:
        _append_styled_row(
            ws,
            [
                p.get("party_id", ""),
                p.get("name", ""),
                p.get("role", ""),
                p.get("bidder_type_excel", ""),
                "Y" if p.get("scope_only_partial") else "",
                p.get("whole_bid_count", 0),
                p.get("formal_bid_count_t1", 0),
                p.get("advisers", ""),
                p.get("note", ""),
            ],
        )
    _style_sheet(ws, headers, autofilter=True)


def _write_questions_and_flags_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = (
        "Kind",
        "Severity / Type",
        "ID / Code",
        "Rows affected",
        "Question / Message",
        "Recommended answer",
        "Impact / Rationale",
    )
    ws = wb.create_sheet("Questions & Flags")
    ws.append(list(headers))

    block_flags = [
        f for f in derived.audit_flags if str(f.get("code") or "").startswith("block.")
    ]
    non_block_flags = [
        f
        for f in derived.audit_flags
        if not str(f.get("code") or "").startswith("block.")
        and f.get("priority") in ("high", "medium")
    ]
    non_block_flags.sort(key=lambda f: (0 if f.get("priority") == "high" else 1, f.get("row") or 0))

    for f in block_flags:
        row_ref = f"#{f['row']}" if f.get("row") else ""
        _append_styled_row(
            ws,
            [
                "HARD BLOCK",
                "block",
                f.get("code", ""),
                row_ref,
                f.get("message", ""),
                "",
                f.get("who", ""),
            ],
            font=_BLOCK_FONT,
            fill=_BLOCK_FILL,
        )

    for q in derived.questions:
        rationale = str(q.get("why_with_page") or "").strip()
        impact = str(q.get("what_changes_if_answered_differently") or "").strip()
        detail = f"{rationale} | If different: {impact}" if (rationale and impact) else (rationale or impact)
        _append_styled_row(
            ws,
            [
                "Question",
                q.get("kind", ""),
                q.get("q", ""),
                q.get("rows_affected", ""),
                q.get("question", ""),
                q.get("recommended_answer", ""),
                detail,
            ],
        )

    for f in non_block_flags:
        row_ref = f"#{f['row']}" if f.get("row") else ""
        prio = str(f.get("priority") or "")
        _append_styled_row(
            ws,
            [
                "Audit flag",
                prio,
                f.get("code", ""),
                row_ref,
                f.get("message", ""),
                "",
                f.get("who", ""),
            ],
            fill=_HIGH_FILL if prio == "high" else None,
        )

    _style_sheet(
        ws,
        headers,
        width_caps={
            "Kind": (12, 16),
            "Severity / Type": (14, 18),
            "ID / Code": (14, 30),
            "Rows affected": (14, 24),
            "Question / Message": (36, 62),
            "Recommended answer": (24, 48),
            "Impact / Rationale": (30, 56),
        },
        autofilter=True,
    )


def _write_deal_facts_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = ("Field", "Value")
    ws = wb.create_sheet("Deal facts")
    ws.append(list(headers))
    d = derived.deal
    exported_utc = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    fact_rows = (
        ("Target", d.get("target", "")),
        ("Acquirer", d.get("acquirer", "")),
        ("Acquirer type", d.get("acquirer_type", "")),
        ("Agreed price", d.get("agreed_price", "")),
        ("Merger signed", d.get("merger_signed", "")),
        ("Merger announced", d.get("merger_announced", "")),
        ("Filing", d.get("filing", "")),
        ("Background pages", d.get("background_pages", "")),
        ("Number of processes", d.get("number_of_processes", "")),
        ("Initiation", d.get("initiation_excel", "")),
        ("Auction screen", d.get("auction_screen", "")),
        ("Whole-company bids", d.get("whole_company_bids", "")),
        ("Any process eligible", "Yes" if d.get("estimation_sample") else "No"),
        *((f"Process {p['process']}", " / ".join(filter(None, [
            p["process_outcome"], p["acquirer"], p["merger_signed"],
            f"Auction {p['auction_status'].lower()}", "Included" if p["estimation_sample"] else "Excluded",
        ]))) for p in derived.processes),
        ("Currency / units", d.get("currency_units", "")),
        ("Target financial advisers", d.get("target_financial_advisers", "")),
        ("Target legal advisers", d.get("target_legal_advisers", "")),
        ("Earlier approaches", d.get("earlier_approaches", "")),
        ("Account", d.get("account", "")),
        ("Schema version", derived.schema_version),
        ("Derive version", derive.DERIVE_VERSION),
        ("Exported UTC", exported_utc),
    )
    for field, value in fact_rows:
        _append_styled_row(ws, [field, value])
    _style_sheet(
        ws,
        headers,
        width_caps={"Field": (24, 30), "Value": (36, 90)},
        autofilter=False,
    )


def _write_source_sheet(
    wb: openpyxl.Workbook,
    source_rows: Sequence[tuple[str, str, bool]],
) -> None:
    headers = ("Field", "Value")
    ws = wb.create_sheet("Source")
    ws.append(list(headers))
    for field, value, is_hyperlink in source_rows:
        row_idx = ws.max_row + 1
        c_field = ws.cell(row=row_idx, column=1)
        _set_safe_cell(c_field, field)
        c_field.font = _BODY_FONT
        c_field.alignment = _BODY_ALIGN

        c_val = ws.cell(row=row_idx, column=2)
        val_str = str(value or "")
        if is_hyperlink and val_str.startswith(("http://", "https://")):
            c_val.value = val_str
            c_val.hyperlink = val_str
            c_val.font = _LINK_FONT
        else:
            _set_safe_cell(c_val, val_str)
            c_val.font = _BODY_FONT
        c_val.alignment = _BODY_ALIGN

    _style_sheet(
        ws,
        headers,
        width_caps={"Field": (28, 38), "Value": (40, 96)},
        autofilter=False,
    )


def project_xlsx_bytes(
    data_or_derived: DerivedDeal | dict[str, Any] | Path | str,
    *,
    slug: str | None = None,
    source_rows: Sequence[tuple[str, str, bool]] | None = None,
) -> bytes:
    """Compile a deal into read-only audit ``.xlsx`` bytes in one in-memory pass."""
    derived = _coerce_derived(data_or_derived, slug=slug)
    wb = openpyxl.Workbook()
    _write_deal_ledger_sheet(wb.active, derived)
    _write_rounds_sheet(wb, derived)
    _write_parties_sheet(wb, derived)
    _write_questions_and_flags_sheet(wb, derived)
    _write_deal_facts_sheet(wb, derived)
    if source_rows is not None:
        _write_source_sheet(wb, source_rows)

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def project_xlsx(
    data_or_derived: DerivedDeal | dict[str, Any] | Path | str,
    xlsx_path: Path | str,
    *,
    slug: str | None = None,
    source_rows: Sequence[tuple[str, str, bool]] | None = None,
) -> Path:
    """Write the read-only audit ``.xlsx`` workbook to ``xlsx_path``."""
    out_path = ensure_safe_output_path(xlsx_path, option="--xlsx")
    payload = project_xlsx_bytes(data_or_derived, slug=slug, source_rows=source_rows)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    return out_path


__all__ = [
    "FORBIDDEN_FILES",
    "FORBIDDEN_OUT",
    "REPO_ROOT",
    "UnsafeOutputPathError",
    "ensure_safe_output_path",
    "project_xlsx",
    "project_xlsx_bytes",
]
