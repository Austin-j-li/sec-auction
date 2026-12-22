#!/usr/bin/env python3
"""Compare a JSON deal ledger against Alex's workbook for human review.

    python3 _dev/tools/compare_alex.py LEDGER_JSON --out DIR [--deal SLUG] [--alex XLSX] [--seed CSV]

Red cells identify Alex's edits. Whole-company bids are aligned by bidder, price
(upfront or package), and nearest date. Keep these results out of blind extraction.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import hashlib
import json
import re
import sys
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import openpyxl

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from ledger import derive, spec  # noqa: E402
from ledger.derive import DeriveError, FORMALITY_READINGS, cell  # noqa: E402
from ledger.spec import REPO_ROOT, UnsafeOutputPathError, ensure_safe_output_path, text, unit_key  # noqa: E402

ALEX = REPO_ROOT / "ref/deal_details_Alex_2026.xlsx"
SEED = REPO_ROOT / "ref/seed.csv"
READINGS = FORMALITY_READINGS
EXIT_ACTOR = {spec.EVENT_TYPE_TO_EXCEL[et]: actor for et, actor in spec.EXIT_ACTOR_BY_EVENT_TYPE.items()}
EXIT_EVENTS = frozenset(EXIT_ACTOR)
WHOLE_BIDS = frozenset(spec.EVENT_TYPE_TO_EXCEL[et] for et in spec.WHOLE_BID_EVENT_TYPES)
EVENTS = frozenset(spec.EVENT_TYPE_TO_EXCEL.values())
FINAL = frozenset(spec.FINALITY_TO_EXCEL[f] for f in derive.FINAL_ROUND_FINALITIES)
TOLERANCE = 0.005
RED = {"FFFF0000", "FF9C0006"}
WHOLE_ROW_RED = 30
COMMENTS = {"comments_1", "comments_2", "comments_3"}

BID_COLUMNS = [
    "deal", "alex_row", "bidder_id", "bidder_name", "alex_date", "bid_type", "bid_value_lower",
    "bid_value_upper", "bid_value_pershare", "all_cash_alex", "bid_note", "provenance", "red_cells",
    "ledger_row", "ledger_who", "ledger_event", "ledger_round", "alignment", "price_basis", "date_gap_days",
    *READINGS, *(f"agree_{r}" for r in READINGS), "all_cash_ledger", "agree_all_cash",
    "ledger_upfront", "ledger_package", "ledger_package_basis", "per_share_match",
]
EVENT_COLUMNS = [
    "deal", "alex_row", "bidder_id", "bidder_name", "alex_date", "bid_note", "provenance", "red_cells",
    "expected", "status", "ledger_row", "ledger_who", "ledger_event", "ledger_exit_reason", "ledger_round",
    "ledger_exit_actor", "ledger_count", "ledger_inferred", "round_finality", "date_gap_days",
]
# Alex's bid_note codes and the corresponding whole-company ledger events.
CODES = {
    "NA": ({"Bid"}, None),
    "NDA": ({"NDA signed"}, None),
    "Bidder Interest": ({"Bidder interest"}, None),
    "Bidder Sale": ({"Bid"}, None),
    "Target Interest": ({"Target interest"}, None),
    "Target Sale": ({"Target sale decision"}, None),
    "Target Sale Public": ({"Target sale decision", "Sale process announced"}, None),
    "Sale Press Release": ({"Sale process announced"}, None),
    "Bid Press Release": ({"Bid announced"}, None),
    "Activist Sale": ({"Activist"}, None),
    "Terminated": ({"Process terminated"}, None),
    "Restarted": ({"Process restarted"}, None),
    "Drop": ({e for e, a in EXIT_ACTOR.items() if a == "bidder"}, None),
    "DropM": ({"Withdrew"}, None),
    "DropBelowM": ({"Withdrew"}, None),
    "DropBelowInf": ({"Withdrew"}, None),
    "DropAtInf": ({"Withdrew"}, None),
    "DropTarget": ({"Dropped by target"}, None),
    "Executed": ({"Merger agreement signed"}, None),
    "Final Round Ann": ({"Deadline set", "Round opened"}, True),
    "Final Round Inf Ann": ({"Deadline set", "Round opened"}, False),
    "Final Round": ({"Deadline"}, True),
    "Final Round Inf": ({"Deadline"}, False),
    "Final Round Ext Ann": ({"Deadline set", "Round opened", "Deadline revised"}, True),
    "Final Round Ext": ({"Deadline", "Deadline revised"}, True),
    "Final Round Inf Ext Ann": ({"Deadline set", "Round opened", "Deadline revised"}, False),
    "Final Round Inf Ext": ({"Deadline", "Deadline revised"}, False),
}
DROP_REASONS = {
    "DropM": {"Value below market price", "Value at or below market price"},
    "DropBelowM": {"Value below market price"},
    "DropBelowInf": {"Value below earlier offer"},
    "DropAtInf": {"Value at earlier offer"},
}


def na(v: Any) -> Any:
    return None if v is None or (isinstance(v, str) and v.strip() in ("", "NA")) else v


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _as_int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else None
    raw = text(v)
    return int(raw) if re.fullmatch(r"-?\d+", raw) else None


def _number(v: Any) -> float | None:
    if (c := na(v)) is None or isinstance(c, bool):
        return None
    if isinstance(c, (int, float)):
        return float(c)
    raw = text(c).replace("$", "").replace(",", "").replace("%", "").strip()
    with contextlib.suppress(ValueError):
        return float(raw) if raw else None
    return None


def _leading_integer(v: Any) -> int | None:
    m = re.match(r"^(\d+)(?=\s|$)(?!\s*(?:-|to\b|or\b))", text(v), re.I)
    return int(m.group(1)) if m else None


def as_date(v: Any) -> dt.date | None:
    if (c := na(v)) is None:
        return None
    if isinstance(c, dt.datetime):
        return c.date()
    if isinstance(c, dt.date):
        return c
    if not (raw := text(c)):
        return None
    iso = spec.parse_iso_date(raw[:10]) if len(raw) >= 10 else spec.parse_iso_date(raw)
    if iso is not None and (len(raw) == 10 or raw[10] in ("T", " ")):
        return iso
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y"):
        with contextlib.suppress(ValueError):
            return dt.datetime.strptime(raw, fmt).date()
    return None


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as h:
        w = csv.DictWriter(h, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({c: cell(r.get(c)) for c in columns})


def names(v: Any) -> list[str]:
    full = unit_key(v)
    parts = [p.strip() for p in full.split("/") if p.strip()]
    prefix = parts[0].rsplit(" ", 1)[0] + " " if parts and " " in parts[0] else ""
    return [full] + [prefix + p if len(p) <= 2 and prefix else p for p in parts]


def name_strength(alex: Any, who: Any, count: int | None = None) -> int:
    if na(alex) is None:
        return 0
    a, b = names(alex), names(who)
    if a[0] == b[0]:
        return 3
    if (set(a) & set(b)
            or any(len(x) >= 3 and re.search(rf"(?<!\w){re.escape(x)}(?!\w)", b[0]) for x in a)
            or any(len(x) >= 3 and re.search(rf"(?<!\w){re.escape(x)}(?!\w)", a[0]) for x in b)):
        return 2
    size = _leading_integer(a[0])
    return 1 if size is not None and size > 1 and size in (_leading_integer(b[0]), count) else 0


def close(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= TOLERANCE + 1e-9


def price_basis(alex: tuple[float | None, float | None], bid: dict[str, Any]) -> str | None:
    def fill(x: float | None, y: float | None) -> tuple[float | None, float | None]:
        return (x if x is not None else y, y if y is not None else x)

    lo, hi = fill(*alex)
    upfront = fill(bid["price_low"], bid["price_high"])
    package = fill(bid["package_low"], bid["package_high"])
    if lo is None:
        return "undisclosed" if upfront == (None, None) else None
    if close(lo, upfront[0]) and close(hi, upfront[1]):
        return "upfront"
    if close(lo, package[0]) and close(hi, package[1]):
        return "package"
    return None


def gap(day: dt.date | None, row: dict[str, Any]) -> int | None:
    ends = [d for k in ("date_from", "date_to") if (d := as_date(row.get(k)))]
    if day is None or not ends:
        return None
    lo = min(ends)
    hi = max(ends)
    return 0 if lo <= day <= hi else min(abs((day - lo).days), abs((day - hi).days))


def alex_date(row: dict[str, Any]) -> dt.date | None:
    rough = as_date(row.get("bid_date_rough"))
    return rough if rough and "bid_date_rough" in row.get("red", ()) else (as_date(row.get("bid_date_precise")) or rough)


def seed_number(seed: Path, deal: str) -> str:
    with seed.open(newline="", encoding="utf-8") as h:
        for r in csv.DictReader(h):
            if r.get("deal") == deal:
                return str(r["deal_number"]).strip()
    raise DeriveError(f"{deal}: not in {seed}")


def alex_rows(path: Path, number: str) -> list[dict[str, Any]]:
    st = path.stat()
    return _workbook_rows(path, st.st_mtime_ns, st.st_size).get(number, [])


@lru_cache(maxsize=1)
def _workbook_rows(path: Path, mtime_ns: int, size: int) -> dict[str, list[dict[str, Any]]]:
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        ws = wb["deal_details"] if "deal_details" in wb.sheetnames else wb.active
        header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        at = header.index("DealNumber")
        out: dict[str, list[dict[str, Any]]] = {}
        for excel_row, row in enumerate(ws.iter_rows(min_row=2), start=2):
            if (val := row[at].value) is None:
                continue
            red = [str(h) if h is not None else "(index)" for h, c in zip(header, row)
                   if c.font and c.font.color and c.font.color.type == "rgb" and c.font.color.rgb in RED]
            rec = {str(h): c.value for h, c in zip(header, row) if h is not None}
            rec.update(excel_row=excel_row, red=red)
            out.setdefault(str(int(val) if isinstance(val, float) else val).strip(), []).append(rec)
        return out
    finally:
        wb.close()


def provenance(has_corrections: bool, red: list[str]) -> str:
    if len(red) >= WHOLE_ROW_RED:
        return "Alex: whole row in red (added or rewritten)"
    if set(red) - COMMENTS:
        return "Alex: red-font correction"
    if red:
        return "Alex: red comments only (coding as Chicago)"
    return "Chicago coding" if has_corrections else "Chicago coding (deal has no corrections)"


def bid_type(v: Any) -> str | None:
    return {"formal": "Formal", "informal": "Informal", "informsl": "Informal"}.get(text(na(v)).casefold())


def alex_price(row: dict[str, Any]) -> tuple[float | None, float | None]:
    lo, hi = _number(na(row.get("bid_value_lower"))), _number(na(row.get("bid_value_upper")))
    if lo is None and hi is None:
        per = _number(na(row.get("bid_value_pershare")))
        return per, per
    return lo, hi


def align(bids: list[dict[str, Any]], labelled: list[dict[str, Any]]) -> dict[int, tuple[dict[str, Any], str, str, int | None]]:
    cands = []
    for i, row in enumerate(labelled):
        day = alex_date(row)
        rough = as_date(row.get("bid_date_rough"))
        for j, bid in enumerate(bids):
            if (basis := price_basis(alex_price(row), bid)) is None:
                continue
            strength = name_strength(row.get("BidderName"), bid["who"], bid.get("count"))
            days = gap(day, bid)
            if strength == 0 and (days is None or days > 7):
                continue
            cands.append((-strength, 10**6 if days is None else days, gap(rough, bid) or 0, i, j, basis, strength, days))
    done: dict[int, tuple[dict[str, Any], str, str, int | None]] = {}
    used: set[int] = set()
    labels = {3: "bidder, price, date", 2: "bidder (part of name), price, date", 1: "cohort size, price, date", 0: "price and date only"}
    for *_, i, j, basis, strength, days in sorted(cands):
        if i not in done and j not in used:
            done[i] = (bids[j], labels[strength], basis, days)
            used.add(j)
    return done


def code_mapping(code: str) -> tuple[set[str], bool | None] | None:
    return CODES.get(code) or (({"Exclusivity changed"}, None) if code.startswith("Exclusivity ") else None)


def match_code(row: dict[str, Any], code: str, ledger: list[dict[str, Any]], finality: dict[tuple, str]) -> dict[str, Any]:
    if (mapped := code_mapping(code)) is None:
        return {"expected": "(no code in the map)", "status": "not compared"}
    events, req_final = mapped
    expected = " or ".join(sorted(events))
    day = alex_date(row)
    name = na(row.get("BidderName"))
    is_exit = code.startswith("Drop")
    n = _leading_integer(name) if is_exit else None
    by_trigger: dict[tuple, list[dict[str, Any]]] = {}
    matches: list[list[dict[str, Any]]] = []
    for r in ledger:
        if r["event"] not in (EXIT_EVENTS if is_exit else events):
            continue
        if n and n > 1:
            if r.get("count") == n:
                matches.append([r])
            if src := r.get("source_event_id"):
                by_trigger.setdefault((r["process"], r["round"], src, r.get("exit_actor")), []).append(r)
        elif name is None or name_strength(name, r["who"], r.get("count")):
            matches.append([r])
    matches.extend(g for g in by_trigger.values() if len(g) > 1 and all(r.get("count") for r in g) and sum(r["count"] for r in g) == n)

    cands = []
    for g in matches:
        first = g[0]
        dist = gap(day, g[0])
        if dist is None or dist > 31:
            continue
        strength = 1 if n and n > 1 else name_strength(name, first["who"], first.get("count"))
        differs = any(r["event"] not in events or (r.get("exit_actor") and r["exit_actor"] != EXIT_ACTOR.get(r["event"])) for r in g)
        num = _as_int(first.get("row"))
        cands.append(((dist, -strength, differs, (0, num, "") if num is not None else (1, 0, str(first.get("row") or ""))), g))
    if not cands:
        return {"expected": expected, "status": "unaligned"}
    (dist, _, differs, _), g = min(cands, key=lambda p: p[0])
    first = g[0]
    fin = finality.get((first["process"], first["round"]), "")
    status = "agree"
    if req_final is not None and (fin in FINAL) != req_final:
        status = "event agrees, round finality differs"
    if differs or ((rs := DROP_REASONS.get(code)) and any(r.get("exit_reason") not in rs for r in g)):
        status = "exit, other label or reason"
    def joined(key: str) -> str:
        return "; ".join(dict.fromkeys(str(r.get(key) or "") for r in g))
    return {
        "expected": expected,
        "status": status,
        "ledger_row": first["row"] if len(g) == 1 else joined("row"),
        "ledger_who": joined("who"),
        "ledger_event": joined("event"),
        "ledger_exit_reason": joined("exit_reason"),
        "ledger_round": first["round"],
        "ledger_exit_actor": joined("exit_actor"),
        "ledger_count": first.get("count") if len(g) == 1 else sum(r["count"] for r in g),
        "ledger_inferred": joined("inferred"),
        "round_finality": fin,
        "date_gap_days": dist,
    }


def _compare_rows(deal, rows, bids, all_rows, finality):
    has_corr = any(r["red"] for r in rows)
    labelled = [r for r in rows if bid_type(r.get("bid_type"))]
    aligned = align(bids, labelled)
    def base_row(row: dict[str, Any], code: str) -> dict[str, Any]:
        return {
            "deal": deal,
            "alex_row": row["excel_row"],
            "bidder_id": cell(na(row.get("BidderID"))),
            "bidder_name": text(na(row.get("BidderName"))),
            "alex_date": cell(alex_date(row)),
            "bid_note": code,
            "provenance": provenance(has_corr, row["red"]),
            "red_cells": "; ".join(row["red"]),
        }

    bid_out = []
    event_out = []
    for i, row in enumerate(labelled):
        lo, hi = alex_price(row)
        rec = {
            **base_row(row, text(na(row.get("bid_note"))) or "NA"),
            "bid_type": bid_type(row.get("bid_type")), "bid_value_lower": lo, "bid_value_upper": hi,
            "bid_value_pershare": _number(na(row.get("bid_value_pershare"))), "all_cash_alex": _number(na(row.get("all_cash"))),
            "alignment": "unaligned",
        }
        if i in aligned:
            bid, how, basis, days = aligned[i]
            rec.update(ledger_row=bid["row"], ledger_who=bid["who"], ledger_event=bid["event"], ledger_round=bid["round"],
                       alignment=how, price_basis=basis, date_gap_days=days, all_cash_ledger=bid["all_cash"],
                       ledger_upfront=bid["price_low"], ledger_package=bid["package_low"], ledger_package_basis=bid["package_basis"])
            for rd in READINGS:
                val = bid.get(rd, "")
                rec[rd] = val
                rec[f"agree_{rd}"] = "" if not val else "Y" if val == rec["bid_type"] else "N"
            if rec["all_cash_alex"] is not None and bid["all_cash"] is not None:
                rec["agree_all_cash"] = "Y" if int(rec["all_cash_alex"]) == bid["all_cash"] else "N"
            per = rec["bid_value_pershare"]
            rec["per_share_match"] = ("" if per is None else "upfront" if close(per, bid["price_low"]) else
                                      "package" if close(per, bid["package_low"]) else "differs")
        bid_out.append(rec)

    labelled_idx = {id(r): i for i, r in enumerate(labelled)}
    for row in rows:
        code = text(na(row.get("bid_note"))) or "NA"
        rec = base_row(row, code)
        if code == "NA" and id(row) not in labelled_idx:
            rec.update(expected="(no event: an unlabelled row)", status="not compared")
        elif code != "Executed" and (i := labelled_idx.get(id(row))) is not None:
            bid = aligned.get(i, (None,))[0]
            events = WHOLE_BIDS if code == "NA" else (code_mapping(code) or (set(),))[0]
            rec.update(expected=" or ".join(sorted(events)) or "(no code in the map)",
                       status="unaligned" if not bid else "agree" if bid["event"] in events else "disagree",
                       **({"ledger_row": bid["row"], "ledger_who": bid["who"], "ledger_event": bid["event"],
                           "ledger_round": bid["round"], "round_finality": bid["round_finality"],
                           "date_gap_days": aligned[i][3]} if bid else {}))
        else:
            rec.update(match_code(row, code, all_rows, finality))
        event_out.append(rec)
    return bid_out, event_out


def review_rows(deal: str, derived: dict[str, Any], *, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Expose original workbook cells and candidate matches separately for human review."""
    try:
        ref = repo_root / "ref"
        rows = alex_rows(ref / ALEX.name, seed_number(ref / SEED.name, deal))
    except DeriveError:
        rows = []
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, openpyxl.utils.exceptions.InvalidFileException) as exc:
        return {"rows": [], "notice": f"Workbook unavailable ({type(exc).__name__})."}
    if not rows:
        return {"rows": [], "notice": "No workbook rows for this deal."}
    finality = {(r["process"], r["round"]): r["finality"] for r in derived["rounds"]}
    bids, events = _compare_rows(deal, rows, derived["bids"], derived["events"], finality)
    by_row = {str(r["row"]): r.get("source_event_id") or r["event_id"] for r in derived["events"]}
    by_excel = {r["alex_row"]: r for r in bids}
    out = []
    for row, match in zip(rows, events):
        num = row["excel_row"]
        comp = {**by_excel.get(num, {}), **match}
        if rs := DROP_REASONS.get(match["bid_note"]):
            comp["expected_exit_reason"] = " or ".join(sorted(rs))
        ids = list(dict.fromkeys(by_row[k] for k in str(match.get("ledger_row", "")).split("; ") if k in by_row))
        if not ids and comp.get("alignment") == "unaligned" and comp.get("alex_date"):
            cands = [b for b in derived["bids"] if b.get("date_from") == b.get("date_to") == comp["alex_date"]
                     and name_strength(row.get("BidderName"), b["who"]) == 3]
            if len(cands) == 1 and price_basis(alex_price(row), cands[0]) is None:
                ids = [cands[0]["event_id"]]
                comp.update(review_hint="Same bidder and date. Price not matched.",
                            ledger_upfront=cands[0]["price_low"], ledger_package_basis=cands[0]["package_basis"])
        cells = {k: cell(v) for k, v in row.items() if k not in {"excel_row", "red", "URL"} and na(v) is not None}
        out.append({"row": num, "cells": cells, "event_ids": ids, "comparison": comp})
    return {"rows": out, "notice": ""}


def compare(workbook: Path, deal: str, alex: Path, seed: Path) -> dict[str, Any]:
    if workbook.suffix.lower() != ".json":
        raise DeriveError(f"{workbook}: compare_alex expects a <deal>.json file")
    derived = derive.derive_file(workbook, slug=deal)
    finality = {(r["process"], r["round"]): r["finality"] for r in derived.rounds}
    number = seed_number(seed, deal)
    if not (rows := alex_rows(alex, number)):
        raise DeriveError(f"{deal}: no rows for DealNumber {number} in {alex}")
    bid_out, event_out = _compare_rows(deal, rows, derived.bids, derived.events, finality)
    has_corr = any(r["red"] for r in rows)
    labelled = [r for r in rows if bid_type(r.get("bid_type"))]

    def tally(col: str) -> dict[str, int]:
        values = [r.get(col, "") for r in bid_out if r["alignment"] != "unaligned"]
        return {
            "agree": values.count("Y"),
            "compared": values.count("Y") + values.count("N"),
            "missing": values.count("") + values.count(None),
        }
    statuses: dict[str, int] = {}
    for r in event_out:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    provs = [provenance(has_corr, r["red"]) for r in rows]
    summary = {
        "note": "Review aid only: never a target for the instruction, and never shown to an extraction run.",
        "deal": deal,
        "deal_number": number,
        "input_kind": "json",
        "workbook": str(workbook),
        "workbook_sha256": _sha256(workbook),
        "ledger_schema": derived.schema_version,
        "alex_file": str(alex),
        "alex_sha256": _sha256(alex),
        "deal_has_alex_corrections": has_corr,
        "alex_rows": len(rows),
        "alex_labelled_bids": len(labelled),
        "aligned": sum(r["alignment"] != "unaligned" for r in bid_out),
        "alignment": {
            k: sum(r["alignment"] == k for r in bid_out)
            for k in sorted({r["alignment"] for r in bid_out})
        },
        "readings": {rd: tally(f"agree_{rd}") for rd in READINGS},
        "all_cash": tally("agree_all_cash"),
        "per_share": {
            k: sum(r.get("per_share_match") == k for r in bid_out)
            for k in ("upfront", "package", "differs")
        },
        "bid_note_codes": statuses,
        "provenance": {k: provs.count(k) for k in sorted(set(provs))},
        "labelled_bids_with_red_bid_type": sum("bid_type" in r["red"] for r in labelled),
    }
    return {"bids": bid_out, "events": event_out, "summary": summary}


def _infer_deal(path: Path, seed: Path) -> tuple[str, str | None]:
    if path.is_file() and path.suffix.lower() == ".json":
        with contextlib.suppress(OSError, ValueError):
            if isinstance(d := json.loads(path.read_text(encoding="utf-8")).get("deal"), dict) and (slug := text(d.get("slug"))):
                return slug, None
    known = set()
    if seed.is_file():
        with seed.open(newline="", encoding="utf-8") as h:
            known = {str(r.get("deal") or "").strip() for r in csv.DictReader(h) if r.get("deal")}
    stem = path.stem if path.is_file() or path.suffix else path.name
    if stem in known:
        return stem, None
    if matches := sorted((s for s in known if s in stem), key=len, reverse=True):
        return matches[0], None
    return stem, f"deal slug {stem!r} inferred from path name"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("workbook", type=Path, help="Deal ledger (.json)")
    ap.add_argument("--deal", help="deal slug (default: from JSON or filename)")
    ap.add_argument("--out", type=Path, required=True, help="new or empty output folder")
    ap.add_argument("--alex", type=Path, default=ALEX)
    ap.add_argument("--seed", type=Path, default=SEED)
    args = ap.parse_args(argv)
    try:
        target = args.workbook.resolve()
        deal, guessed = (args.deal, None) if args.deal else _infer_deal(target, args.seed)
        ensure_safe_output_path(args.out, option="--out")
        if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
            raise DeriveError(f"{args.out}: --out must be a new or empty directory")
        res = compare(target, deal, args.alex, args.seed)
        if guessed:
            res["summary"]["warning"] = guessed
        args.out.mkdir(parents=True, exist_ok=True)
        _write_csv(args.out / "alex_bids.csv", BID_COLUMNS, res["bids"])
        _write_csv(args.out / "alex_events.csv", EVENT_COLUMNS, res["events"])
        (args.out / "summary.json").write_text(json.dumps(res["summary"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (DeriveError, UnsafeOutputPathError, OSError, KeyError, ValueError) as exc:
        print(f"compare_alex: {exc}", file=sys.stderr)
        return 2
    s = res["summary"]
    print(f"{deal}: {s['aligned']} of {s['alex_labelled_bids']} labelled bids aligned; "
          + ", ".join(f"{k} {v['agree']}/{v['compared']}" for k, v in s["readings"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
