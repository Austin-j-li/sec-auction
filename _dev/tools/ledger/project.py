"""Write the read-only Excel audit workbook from the same tables used for estimation."""

from __future__ import annotations

import datetime as dt
import io
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from . import derive
from .derive import DerivedDeal
from .spec import FORMALITY_READINGS, ensure_safe_output_path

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

_LEDGER_COLUMNS = (
    ("#", "row", (5, 7)),
    ("When", "when", (12, 18)),
    ("Who", "who", (14, 30)),
    ("Type", "type", (11, 14)),
    ("Event", "event", (16, 24)),
    ("Process", "process", (8, 10)),
    ("Round", "round", (8, 10)),
    ("Price low", "price_low", (10, 14)),
    ("Price high", "price_high", (10, 14)),
    ("Stock %", "stock_pct", (10, 14)),
    ("CVR/earnout", "cvr_earnout", (12, 14)),
    ("CVR/earnout value", "cvr_value", (16, 18)),
    ("Formality (T0)", "formality", (13, 15)),
    ("T1", "T1", (10, 12)),
    ("T1_T2", "T1_T2", (10, 12)),
    ("Conditions", "conditions", (11, 14)),
    ("Due diligence", "due_diligence", (13, 16)),
    ("Financing", "financing", (12, 16)),
    ("Regulatory", "regulatory", (12, 16)),
    ("Antitrust", "antitrust", (10, 12)),
    ("Exclusivity", "exclusivity", (12, 16)),
    ("Target or third-party condition", "third_party_condition", (16, 28)),
    ("Count", "count", (8, 12)),
    ("Live bidders", "live", (11, 14)),
    ("Exit reason", "exit_reason", (18, 28)),
    ("Inferred", "inferred", (9, 11)),
    ("Note", "note", (28, 56)),
    ("Quote and page", "source", (34, 60)),
    ("Flag", "flag", (8, 14)),
    ("Sort date", "sort_date", (12, 14)),
    ("Date from", "date_from", (12, 14)),
    ("Date to", "date_to", (12, 14)),
    ("Event ID", "event_id", (12, 48)),
    ("Basis for T0", "basis", (17, 32)),
    ("Basis for Conditions", "conditions_basis", (20, 45)),
    ("Heavy triggers", "heavy_triggers", (12, 48)),
    ("Formal upgrades", "formal_upgrade_readings", (12, 48)),
    ("Other readings vs T1", "differences", (20, 38)),
    ("Participation", "participation_status", (12, 48)),
    ("Request", "request_id", (12, 48)),
    ("Response timing", "response_timing", (12, 48)),
    ("Contingent terms", "cvr_terms", (18, 46)),
    ("Exit by", "exit_actor", (12, 48)),
    ("C1", "exit__inferred_as_dropout", (12, 48)),
    ("C2", "exit__inferred_as_censoring", (12, 48)),
    ("T1 price observation", "price_obs_terms__T1", (12, 48)),
    ("T1_T2 price observation", "price_obs_terms__T1_T2", (12, 48)),
    ("Diligence on this offer", "due_diligence_alone", (12, 22)),
    ("Diligence period ends", "diligence_until", (12, 22)),
    ("Financing on this offer", "financing_alone", (12, 48)),
    ("Conditions on this offer", "conditions_alone", (12, 48)),
    ("T1_alone", "T1_alone", (12, 48)),
    ("T1_alone price observation", "price_obs_terms__T1_alone", (12, 48)),
)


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
    cell_obj.value = ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value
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
    headers, fields, widths = zip(*_LEDGER_COLUMNS)
    ws.append(headers)

    bids = {bid["event_id"]: bid for bid in derived.bids}
    for event in derived.events:
        ev = {**event, **bids.get(event["event_id"], {})}
        basis = ", ".join(label for key, label in (
            ("basis_documents", "Documents"), ("basis_final_round", "Final round"),
            ("basis_definitive_neg", "Definitive negotiation"),
        ) if ev.get(key))
        differences = ", ".join(f"{key} {ev[key]}" for key in FORMALITY_READINGS
                                if ev.get(key) and ev[key] != ev.get("T1"))
        values = {
            **ev, "basis": basis, "differences": differences, "count": _fmt_count(event),
            "live": _fmt_range(event.get("live_lo"), event.get("live_hi")), "note": _fmt_note(ev),
            "source": _fmt_quote_and_page(ev),
        }
        synthetic = ev.get("is_synthetic")
        _append_styled_row(ws, [values.get(field) for field in fields],
                           font=_SYNTHETIC_FONT if synthetic else _BODY_FONT,
                           fill=_SYNTHETIC_FILL if synthetic else None)

    _style_sheet(ws, headers, width_caps=dict(zip(headers, widths)))
    ws.freeze_panes = "D2"


def _write_rounds_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = (
        "Process", "Round", "Opened", "How opened", "Finality", "Who was in", "Due dates",
        "Deadline outcome", "Bids received", "At opening", "Admitted", "Requests and responses",
    )
    ws = wb.create_sheet("Rounds")
    ws.append(headers)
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
    _style_sheet(ws, headers)


def _write_parties_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = (
        "Party ID", "Name", "Role", "Type", "Partial only", "Whole bids", "Formal bids (T1)", "Advisers",
        "Note",
    )
    ws = wb.create_sheet("Parties")
    ws.append(headers)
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
    _style_sheet(ws, headers)


def _write_questions_and_flags_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = (
        "Kind", "Severity / Type", "ID / Code", "Rows affected", "Question / Message",
        "Recommended answer", "Impact / Rationale",
    )
    ws = wb.create_sheet("Questions & Flags")
    ws.append(headers)

    def flag_row(flag, *, block=False):
        level = "block" if block else flag["priority"]
        row = f"#{flag['row']}" if flag.get("row") else ""
        values = ["HARD BLOCK" if block else "Audit flag", level, flag["code"], row,
                  flag.get("message"), "", flag.get("who")]
        _append_styled_row(ws, values, font=_BLOCK_FONT if block else _BODY_FONT,
                           fill=_BLOCK_FILL if block else _HIGH_FILL if level == "high" else None)

    for flag in derived.blockers:
        flag_row(flag, block=True)
    for q in derived.questions:
        rationale = str(q.get("why_with_page") or "").strip()
        impact = str(q.get("what_changes_if_answered_differently") or "").strip()
        detail = f"{rationale} | If different: {impact}" if rationale and impact else rationale or impact
        _append_styled_row(ws, ["Question", q.get("kind"), q.get("q"), q.get("rows_affected"),
                                q.get("question"), q.get("recommended_answer"), detail])
    warnings = (f for f in derived.audit_flags if f["priority"] in ("high", "medium") and not f["code"].startswith("block."))
    for flag in sorted(warnings, key=lambda f: (f["priority"] != "high", f.get("row") or 0)):
        flag_row(flag)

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
    )


def _write_deal_facts_sheet(wb: openpyxl.Workbook, derived: DerivedDeal) -> None:
    headers = ("Field", "Value")
    ws = wb.create_sheet("Deal facts")
    ws.append(headers)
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
        ("Any process eligible", "Yes" if d.get("any_process_auction_met") else "No"),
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
    ws.append(headers)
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
