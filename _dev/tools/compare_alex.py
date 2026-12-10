#!/usr/bin/env python3
"""Set a ledger beside Alex's hand coding of the same deal: a review aid, never a target.

    python3 _dev/tools/compare_alex.py LEDGER_JSON_OR_LAYER3_DIR --out DIR [--deal SLUG] [--alex XLSX] [--seed CSV]

The deal is joined to `ref/deal_details_Alex_2026.xlsx` through `ref/seed.csv`'s deal_number. Each
of Alex's labelled bids (bid_type Formal or Informal) is aligned to one whole-company Bid or Bid
reaffirmed row by bidder, price (upfront, or upfront + CVR/earnout value) and nearest date. For
aligned bids the output reports agreement of bid_type with each Formality reading of
ledger.derive (T0, T1, T1u, T2, T1_T2, T3), of all_cash and of the per-share value. Input may
be either a `ledger-json-v1` deal file (.json) or a Layer 3 derived CSV folder (containing bids.csv,
deal.csv, participation.csv, rounds.csv, and optional deadlines.csv). Every other coded row
(bid_note) is checked against the ledger's Event and Exit reason through the code map below. Each
Alex row is marked as carrying his red-font correction or the earlier Chicago coding, detected
directly from the workbook's cell fonts.

Nothing here may reach an extraction run or be used to tune the instruction. On a
held-out deal, run it only at Austin's request. It writes only to the --out folder: alex_bids.csv,
alex_events.csv and summary.json.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

import openpyxl

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from ledger import derive, spec  # noqa: E402
from ledger.derive import DeriveError, FORMALITY_READINGS, cell  # noqa: E402
from ledger.spec import (  # noqa: E402
    REPO_ROOT,
    UnsafeOutputPathError,
    ensure_safe_output_path,
    is_blank,
    text,
    unit_key,
)

ALEX = REPO_ROOT / "ref/deal_details_Alex_2026.xlsx"
SEED = REPO_ROOT / "ref/seed.csv"
READINGS = FORMALITY_READINGS
EXIT_EVENTS = frozenset(spec.EVENT_TYPE_TO_EXCEL[et] for et in spec.EXIT_EVENT_TYPES)
WHOLE_BIDS = frozenset(spec.EVENT_TYPE_TO_EXCEL[et] for et in spec.WHOLE_BID_EVENT_TYPES)
EVENTS = frozenset(spec.EVENT_TYPE_TO_EXCEL.values())
EXIT_REASONS = frozenset(spec.EXIT_REASON_TO_EXCEL.values())
FINALITY = frozenset(spec.FINALITY_TO_EXCEL.values())
FINAL = frozenset(spec.FINALITY_TO_EXCEL[f] for f in derive.FINAL_ROUND_FINALITIES)
TOLERANCE = 0.005
RED = {"FFFF0000", "FF9C0006"}
WHOLE_ROW_RED = 30
COMMENTS = {"comments_1", "comments_2", "comments_3"}
BID_COLUMNS = [
    "deal", "alex_row", "bidder_id", "bidder_name", "alex_date", "bid_type", "bid_value_lower",
    "bid_value_upper", "bid_value_pershare", "all_cash_alex", "bid_note", "provenance", "red_cells",
    "ledger_row", "ledger_who", "ledger_event", "ledger_round", "alignment", "price_basis", "date_gap_days",
    *READINGS, *(f"agree_{reading}" for reading in READINGS), "all_cash_ledger", "agree_all_cash",
    "ledger_upfront", "ledger_package", "ledger_package_basis", "per_share_match",
]
EVENT_COLUMNS = [
    "deal", "alex_row", "bidder_id", "bidder_name", "alex_date", "bid_note", "provenance", "red_cells",
    "expected", "status", "ledger_row", "ledger_who", "ledger_event", "ledger_exit_reason", "ledger_round",
    "round_finality", "date_gap_days",
]
# Alex's bid_note codes and the corresponding whole-company ledger events.
CODES = {
    "NA": ({"Bid", "Bid reaffirmed"}, None),
    "IB": ({"Adviser"}, None), "IB Terminated": ({"Adviser ended"}, None),
    "NDA": ({"NDA signed"}, None),
    "Bidder Interest": ({"Bidder interest"}, None), "Bidder Sale": ({"Bid"}, None),
    "Target Interest": ({"Target interest"}, None), "Target Sale": ({"Target sale decision"}, None),
    "Target Sale Public": ({"Target sale decision", "Sale process announced"}, None),
    "Sale Press Release": ({"Sale process announced"}, None),
    "Bid Press Release": ({"Bid announced"}, None),
    "Activist Sale": ({"Activist"}, None),
    "Terminated": ({"Process terminated"}, None), "Restarted": ({"Process restarted"}, None),
    "Drop": ({"Withdrew"}, None), "DropM": ({"Withdrew"}, None),
    "DropBelowM": ({"Withdrew"}, None), "DropBelowInf": ({"Withdrew"}, None),
    "DropAtInf": ({"Withdrew"}, None), "DropTarget": ({"Dropped by target"}, None),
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


def na(value: Any) -> Any:
    return None if value is None or (isinstance(value, str) and value.strip() in ("", "NA")) else value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    raw = text(value)
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return None


def _number(value: Any) -> float | None:
    cleaned = na(value)
    if cleaned is None or isinstance(cleaned, bool):
        return None
    if isinstance(cleaned, (int, float)):
        return float(cleaned)
    raw = text(cleaned).replace("$", "").replace(",", "").replace("%", "").strip()
    if not raw:
        return None
    with contextlib.suppress(ValueError):
        return float(raw)
    return None


def _leading_integer(value: Any) -> int | None:
    m = re.match(r"^\s*(\d+)\b", text(value))
    return int(m.group(1)) if m else None


def as_date(value: Any) -> dt.date | None:
    cleaned = na(value)
    if cleaned is None:
        return None
    if isinstance(cleaned, dt.datetime):
        return cleaned.date()
    if isinstance(cleaned, dt.date):
        return cleaned
    raw = text(cleaned)
    if not raw:
        return None
    iso = spec.parse_iso_date(raw[:10]) if len(raw) >= 10 else spec.parse_iso_date(raw)
    if iso is not None and (len(raw) == 10 or raw[10] in ("T", " ")):
        return iso
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y"):
        with contextlib.suppress(ValueError):
            return dt.datetime.strptime(raw, fmt).date()
    return None


def _known_deals(seed: Path) -> set[str]:
    if not seed.is_file():
        return set()
    with seed.open(newline="", encoding="utf-8") as handle:
        return {str(row.get("deal") or "").strip() for row in csv.DictReader(handle) if row.get("deal")}


def _deal_from_name(path: Path, known: set[str]) -> tuple[str, str | None]:
    stem = path.stem if path.is_file() or path.suffix else path.name
    if stem in known:
        return stem, None
    matches = sorted((slug for slug in known if slug in stem), key=len, reverse=True)
    if matches:
        return matches[0], None
    return stem, f"deal slug {stem!r} inferred from path name"


def _check_out(out_dir: Path) -> None:
    ensure_safe_output_path(out_dir, option="--out")
    if out_dir.exists():
        if not out_dir.is_dir():
            raise DeriveError(f"{out_dir}: --out must be a directory")
        if any(out_dir.iterdir()):
            raise DeriveError(f"{out_dir}: --out directory must be empty")


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: cell(row.get(c)) for c in columns})


def names(value: Any) -> list[str]:
    """The name and its '/'-separated parts; "Party E/F" also gives "party f"."""
    full = unit_key(value)
    parts = [p.strip() for p in full.split("/") if p.strip()]
    prefix = parts[0].rsplit(" ", 1)[0] + " " if parts and " " in parts[0] else ""
    return [full] + [prefix + p if len(p) <= 2 and prefix else p for p in parts]


def name_strength(alex: Any, who: Any, count: int | None = None) -> int:
    """3 same name, 2 a shared part or one name inside the other, 1 cohorts of the same size, 0 none."""
    if na(alex) is None:
        return 0
    a, b = names(alex), names(who)
    if a[0] == b[0]:
        return 3
    if set(a) & set(b) or any(len(x) >= 3 and re.search(rf"(?<!\w){re.escape(x)}(?!\w)", b[0]) for x in a) \
            or any(len(x) >= 3 and re.search(rf"(?<!\w){re.escape(x)}(?!\w)", a[0]) for x in b):
        return 2
    size = _leading_integer(a[0])
    return 1 if size is not None and size > 1 and size in (_leading_integer(b[0]), count) else 0


def close(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= TOLERANCE + 1e-9


def price_basis(alex: tuple[float | None, float | None], bid: dict[str, Any]) -> str | None:
    lo, hi = alex
    lo, hi = lo if lo is not None else hi, hi if hi is not None else lo
    def fill(a, b): return (a if a is not None else b, b if b is not None else a)
    upfront, package = fill(bid["price_low"], bid["price_high"]), fill(bid["package_low"], bid["package_high"])
    if lo is None:
        return "undisclosed" if upfront == (None, None) else None
    if close(lo, upfront[0]) and close(hi, upfront[1]):
        return "upfront"
    if close(lo, package[0]) and close(hi, package[1]):
        return "package"
    return None


def gap(day: dt.date | None, row: dict[str, Any]) -> int | None:
    """Days from Alex's date to the ledger row's window (0 inside it)."""
    ends = [as_date(row.get(k)) for k in ("date_from", "sort_date", "date_to")]
    ends = [d for d in ends if d]
    if day is None or not ends:
        return None
    first, last = min(ends), max(ends)
    return 0 if first <= day <= last else min(abs((day - first).days), abs((day - last).days))


def seed_number(seed: Path, deal: str) -> str:
    with seed.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row.get("deal") == deal:
                return str(row["deal_number"]).strip()
    raise DeriveError(f"{deal}: not in {seed}")


def alex_rows(path: Path, number: str) -> list[dict[str, Any]]:
    """Alex's rows for one DealNumber, with the columns in red font."""
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        ws = wb["deal_details"] if "deal_details" in wb.sheetnames else wb.active
        header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        at = header.index("DealNumber")
        out = []
        for excel_row, row in enumerate(ws.iter_rows(min_row=2), start=2):
            value = row[at].value
            if value is None or str(int(value) if isinstance(value, float) else value).strip() != number:
                continue
            red = [str(h) if h is not None else "(index)" for h, c in zip(header, row)
                   if c.font is not None and c.font.color is not None and c.font.color.type == "rgb" and c.font.color.rgb in RED]
            record = {str(h): c.value for h, c in zip(header, row) if h is not None}
            record.update(excel_row=excel_row, red=red)
            out.append(record)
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


def bid_type(value: Any) -> str | None:
    value = text(na(value))
    return {"formal": "Formal", "informal": "Informal", "informsl": "Informal"}.get(value.casefold())


def alex_price(row: dict[str, Any]) -> tuple[float | None, float | None]:
    lo, hi = _number(na(row.get("bid_value_lower"))), _number(na(row.get("bid_value_upper")))
    if lo is None and hi is None:
        per = _number(na(row.get("bid_value_pershare")))
        return per, per
    return lo, hi


def align(bids: list[dict[str, Any]], labelled: list[dict[str, Any]]) -> dict[int, tuple[dict[str, Any], str, str, int | None]]:
    """Alex row index -> (bid, alignment, price basis, days); one ledger row per Alex row."""
    candidates = []
    for i, row in enumerate(labelled):
        day = as_date(row.get("bid_date_precise")) or as_date(row.get("bid_date_rough"))
        rough = as_date(row.get("bid_date_rough"))
        for j, bid in enumerate(bids):
            basis = price_basis(alex_price(row), bid)
            if basis is None:
                continue
            strength, days = name_strength(row.get("BidderName"), bid["who"]), gap(day, bid)
            if strength == 0 and (days is None or days > 7):
                continue
            candidates.append((-strength, 10**6 if days is None else days, gap(rough, bid) or 0, i, j, basis, strength, days))
    done: dict[int, tuple[dict[str, Any], str, str, int | None]] = {}
    used: set[int] = set()
    labels = {3: "bidder, price, date", 2: "bidder (part of name), price, date", 1: "cohort size, price, date", 0: "price and date only"}
    for *_, i, j, basis, strength, days in sorted(candidates):
        if i in done or j in used:
            continue
        done[i] = (bids[j], labels[strength], basis, days)
        used.add(j)
    return done


def code_mapping(code: str) -> tuple[set[str], bool | None] | None:
    return CODES.get(code) or (({"Exclusivity changed"}, None) if code.startswith("Exclusivity ") else None)


def _row_sort_key(value: Any) -> tuple[int, int, str]:
    num = _as_int(value)
    return (0, num, "") if num is not None else (1, 0, str(value or ""))


def match_code(row: dict[str, Any], code: str, ledger: list[dict[str, Any]], finality: dict[tuple, str]) -> dict[str, Any]:
    """Match a coded non-bid row to a nearby source event; keep disagreements visible."""
    mapped = code_mapping(code)
    if mapped is None:
        return {"expected": "(no code in the map)", "status": "not compared"}
    events, required_final = mapped
    expected = " or ".join(sorted(events))
    days = [as_date(row.get(key)) for key in ("bid_date_precise", "bid_date_rough")]
    days = [day for day in days if day is not None]
    name = na(row.get("BidderName"))

    def date_gap(r):
        gaps = [distance for day in days if (distance := gap(day, r)) is not None]
        return min(gaps) if gaps else None

    def candidates(test):
        found = []
        for idx, r in enumerate(ledger):
            if not test(r): continue
            strength = name_strength(name, r["who"], r.get("count_point")) if name is not None else 0
            if name is not None and not strength: continue
            distance = date_gap(r)
            if distance is None or distance > 31: continue
            found.append((distance, -strength, _row_sort_key(r.get("row")), idx, r))
        return [x[-1] for x in sorted(found)]

    def describe(r, status):
        return {"expected": expected, "status": status, "ledger_row": r["row"], "ledger_who": r["who"],
                "ledger_event": r["event"], "ledger_exit_reason": r["exit_reason"], "ledger_round": r["round"],
                "round_finality": finality.get((r["process"], r["round"]), ""), "date_gap_days": date_gap(r)}

    matched = candidates(lambda r: r["event"] in events)
    if matched:
        r=matched[0]
        if required_final is not None:
            recorded_finality = finality.get((r["process"], r["round"]), "")
            is_final = recorded_finality in FINAL
            if is_final != required_final:
                return describe(r, "event agrees, round finality differs")
        reason = r["exit_reason"]
        desired = {"DropM": {"Value below market price", "Value at or below market price"},
                   "DropBelowM": {"Value below market price", "Value at or below market price"},
                   "DropBelowInf": {"Value below earlier offer"}, "DropAtInf": {"Value at earlier offer"}}
        if code in desired and reason not in desired[code]:
            return describe(r, "exit, other label or reason")
        return describe(r, "agree")
    if code.startswith("Drop"):
        found=candidates(lambda r: r["event"] in EXIT_EVENTS)
        if found:
            return describe(found[0], "exit, other label or reason")
    return {"expected": expected, "status": "unaligned"}


_EVENT_TYPE_MAP = {
    **{ev.casefold(): ev for ev in EVENTS},
    **{k: v for k, v in spec.EVENT_TYPE_TO_EXCEL.items()},
}
_EXIT_REASON_MAP = {
    **{er.casefold(): er for er in EXIT_REASONS},
    **{k: v for k, v in spec.EXIT_REASON_TO_EXCEL.items()},
}
_FINALITY_MAP = {
    **{fin.casefold(): fin for fin in FINALITY},
    **{k: v for k, v in spec.FINALITY_TO_EXCEL.items()},
}
_LAYER3_HASH_FILES = (
    "bids.csv", "deal.csv", "participation.csv", "rounds.csv", "deadlines.csv",
    "other_scope.csv", "parties.csv", "info_access.csv", "questions.csv",
    "audit_flags.csv", "events.csv", "manifest.json",
)


def _canonical_event(value: Any) -> str:
    cleaned = text(value)
    return _EVENT_TYPE_MAP.get(cleaned.casefold(), cleaned)


def _canonical_exit_reason(value: Any) -> str:
    cleaned = text(value)
    return _EXIT_REASON_MAP.get(cleaned.casefold(), cleaned)


def _canonical_finality(value: Any) -> str:
    cleaned = text(value)
    return _FINALITY_MAP.get(cleaned.casefold(), cleaned)


def _canonical_formality(value: Any) -> str:
    return {"formal": "Formal", "informal": "Informal"}.get(text(value).casefold(), "")


def _parse_id_int(value: Any, prefix: str) -> int | None:
    num = _as_int(value)
    if num is not None:
        return num
    cleaned = text(value)
    m = re.fullmatch(rf"{re.escape(prefix)}(\d+)", cleaned, re.IGNORECASE)
    return int(m.group(1)) if m else None


def _parse_any_date(value: Any) -> dt.date | None:
    return as_date(value)


def _layer3_dir_sha256(folder: Path) -> str:
    digest = hashlib.sha256()
    for name in _LAYER3_HASH_FILES:
        path = folder / name
        if path.is_file():
            digest.update(f"{name}:{_sha256(path)}\n".encode("utf-8"))
    return digest.hexdigest()


def _infer_deal_from_layer3(folder: Path, seed: Path) -> tuple[str, str | None]:
    manifest_path = folder / "manifest.json"
    deals_found: set[str] = set()
    if manifest_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("deal"), str) and payload["deal"].strip():
                deals_found.add(payload["deal"].strip())
    for csv_name in ("deal.csv", "bids.csv", "rounds.csv", "participation.csv"):
        csv_path = folder / csv_name
        if not csv_path.is_file():
            continue
        with csv_path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields = reader.fieldnames or []
            deal_col = next((c for c in ("deal", "deal_slug", "slug") if c in fields), None)
            if not deal_col:
                continue
            for row in reader:
                slug = text(row.get(deal_col))
                if slug:
                    deals_found.add(slug)
        if deals_found:
            break
    if len(deals_found) == 1:
        return next(iter(deals_found)), None
    if len(deals_found) > 1:
        raise DeriveError(
            f"{folder}: Layer 3 folder contains multiple deals ({', '.join(sorted(deals_found))}); pass --deal SLUG"
        )
    return _deal_from_name(folder, _known_deals(seed))


def _load_layer3_dir(folder: Path, deal: str) -> dict[str, Any]:
    bids_path = folder / "bids.csv"
    if not bids_path.is_file():
        raise DeriveError(f"{folder}: Layer 3 CSV directory is missing bids.csv")

    other_deals_seen: set[str] = set()
    deal_seen = False

    def read_table(name: str) -> list[dict[str, str]]:
        nonlocal deal_seen
        path = folder / name
        if not path.is_file():
            return []
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields = reader.fieldnames or []
            deal_col = next((c for c in ("deal", "deal_slug", "slug") if c in fields), None)
            rows = []
            for row in reader:
                if deal_col:
                    slug = text(row.get(deal_col))
                    if slug == deal:
                        deal_seen = True
                        rows.append(row)
                    elif slug:
                        other_deals_seen.add(slug)
                else:
                    rows.append(row)
            return rows

    deal_rows = read_table("deal.csv")
    parties_rows = read_table("parties.csv")
    rounds_rows = read_table("rounds.csv")
    bids_rows = read_table("bids.csv")
    part_rows = read_table("participation.csv")
    deadline_rows = read_table("deadlines.csv")
    events_rows = read_table("events.csv")

    if not deal_seen and other_deals_seen:
        raise DeriveError(f"{deal}: no rows found in Layer 3 directory {folder}")

    target_label = (
        text(deal_rows[0].get("target_short_name") or deal_rows[0].get("target") or deal_rows[0].get("target_name"))
        if deal_rows else ""
    ) or "Target"
    party_names: dict[str, str] = {"target": target_label}
    for p in parties_rows:
        pid = text(p.get("party_id") or p.get("id"))
        pname = text(p.get("name") or p.get("who"))
        if pid and pname:
            party_names[pid] = pname

    round_by_id: dict[str, tuple[Any, Any]] = {}
    finality: dict[tuple[Any, Any], str] = {}
    for r in rounds_rows:
        proc = _parse_id_int(r.get("process") or r.get("process_num") or r.get("process_id"), "p") or 1
        rnd_raw = r.get("round") if "round" in r and not is_blank(r.get("round")) else r.get("round_num")
        rnd = _parse_id_int(rnd_raw if not is_blank(rnd_raw) else r.get("round_id"), "r")
        if rnd is None:
            continue
        fin = _canonical_finality(r.get("finality"))
        finality[(proc, rnd)] = fin
        rid = text(r.get("round_id") or r.get("id"))
        if rid:
            round_by_id[rid] = (proc, rnd)

    def proc_round(r: dict[str, Any]) -> tuple[Any, Any]:
        rid = text(r.get("round_id"))
        if rid and rid in round_by_id:
            return round_by_id[rid]
        proc = _parse_id_int(r.get("process") or r.get("process_num") or r.get("process_id"), "p") or 1
        raw_rnd = (
            r.get("round") if not is_blank(r.get("round"))
            else r.get("round_num") if not is_blank(r.get("round_num"))
            else r.get("stage") if not is_blank(r.get("stage"))
            else r.get("round_id")
        )
        cleaned = text(raw_rnd)
        if cleaned.casefold() == "post":
            return proc, "post"
        if cleaned.casefold() in ("pre", "0", ""):
            return proc, 0
        parsed_r = _parse_id_int(cleaned, "r")
        return proc, (parsed_r if parsed_r is not None else cleaned)

    def row_id(r: dict[str, Any]) -> Any:
        for key in ("row", "event_num", "event_row", "event_id", "id"):
            val = r.get(key)
            if not is_blank(val):
                parsed = _parse_id_int(val, "e")
                return parsed if parsed is not None else text(val)
        return ""

    def who_of(r: dict[str, Any], default: str = "") -> str:
        pid = text(r.get("party_id"))
        return text(
            r.get("who") or r.get("party_name") or r.get("bidder_name") or r.get("name")
            or party_names.get(pid, "") or default
        )

    def date_fields(r: dict[str, Any], fallback_keys: tuple[str, ...] = ("date", "due_date", "opened")) -> dict[str, str]:
        sort_val = _parse_any_date(r.get("sort_date"))
        if sort_val is None:
            for k in fallback_keys:
                sort_val = _parse_any_date(r.get(k))
                if sort_val is not None:
                    break
        return {
            "sort_date": cell(sort_val),
            "date_from": cell(_parse_any_date(r.get("date_from"))),
            "date_to": cell(_parse_any_date(r.get("date_to"))),
        }

    bids: list[dict[str, Any]] = []
    for r in bids_rows:
        ev = _canonical_event(r.get("event") or r.get("event_type") or "Bid")
        if ev not in WHOLE_BIDS:
            continue
        proc, rnd = proc_round(r)
        p_lo = _number(na(r.get("price_low") if "price_low" in r else r.get("upfront_low")))
        p_hi = _number(na(r.get("price_high") if "price_high" in r else r.get("upfront_high")))
        cvr_val = _number(na(r.get("cvr_value") if "cvr_value" in r else r.get("cvr_max")))
        cvr_flag = text(r.get("cvr_earnout"))
        cvr_unq = text(r.get("cvr_unquantified")).casefold() in ("1", "true", "y", "yes") or (
            cvr_flag.casefold() in ("y", "1", "true", "yes") and cvr_val is None
        )
        pkg_lo = _number(na(r.get("package_low")))
        pkg_hi = _number(na(r.get("package_high")))
        if pkg_lo is None and pkg_hi is None and not cvr_unq and (p_lo is not None or p_hi is not None):
            pkg_lo = None if p_lo is None else p_lo + (cvr_val or 0.0)
            pkg_hi = None if p_hi is None else p_hi + (cvr_val or 0.0)
        ac = _as_int(na(r.get("all_cash")))
        if ac is None and not is_blank(r.get("stock_pct")):
            sp = _number(na(r.get("stock_pct")))
            if sp is not None:
                ac = 1 if sp == 0 else 0 if 0 < sp <= 100 else None
            elif text(r.get("stock_pct")) in ("Part stock", "part_unquantified", "range"):
                ac = 0
        bid_rec: dict[str, Any] = {
            "deal": deal,
            "process": proc,
            "round": rnd,
            "row": row_id(r),
            "who": who_of(r),
            "event": ev,
            **date_fields(r),
            "price_low": p_lo,
            "price_high": p_hi,
            "package_low": pkg_lo,
            "package_high": pkg_hi,
            "package_basis": text(r.get("package_basis")),
            "all_cash": ac,
            "round_finality": finality.get((proc, rnd), _canonical_finality(r.get("round_finality"))),
            "count_point": _as_int(na(r.get("count_point") or r.get("count"))),
        }
        for reading in READINGS:
            raw_rd = r.get(reading) if reading in r else r.get(reading.lower(), "")
            bid_rec[reading] = _canonical_formality(raw_rd)
        bids.append(bid_rec)

    all_rows: list[dict[str, Any]] = []
    seen_numbered: set[tuple[Any, int, str]] = set()

    def add_event_row(
        proc: Any, rnd: Any, r_id: Any, who: str, ev: str, dates: dict[str, str],
        exit_reason: str = "", count_point: int | None = None,
    ) -> None:
        if ev not in EVENTS:
            return
        if isinstance(r_id, int):
            key = (proc, r_id, ev)
            if key in seen_numbered:
                return
            seen_numbered.add(key)
        all_rows.append({
            "deal": deal,
            "process": proc,
            "round": rnd,
            "row": r_id,
            "who": who,
            "unit": unit_key(who),
            "event": ev,
            **dates,
            "exit_reason": exit_reason,
            "count_point": count_point,
        })

    if not events_rows and (folder / "deals.sqlite").is_file():
        sqlite_path = folder / "deals.sqlite"
        with contextlib.suppress(sqlite3.Error, OSError):
            conn = sqlite3.connect(f"file:{sqlite_path.as_posix()}?mode=ro", uri=True)
            try:
                conn.row_factory = sqlite3.Row
                cols = [row[1] for row in conn.execute("PRAGMA table_info(events)").fetchall()]
                if cols:
                    deal_col = next((c for c in ("deal", "deal_slug", "slug") if c in cols), None)
                    if deal_col:
                        cur = conn.execute(f"SELECT * FROM events WHERE {deal_col} = ?", (deal,))
                    else:
                        cur = conn.execute("SELECT * FROM events")
                    events_rows = [dict(row) for row in cur.fetchall()]
            finally:
                conn.close()

    for r in events_rows:
        proc, rnd = proc_round(r)
        add_event_row(
            proc, rnd, row_id(r), who_of(r, target_label),
            _canonical_event(r.get("event") or r.get("event_type")),
            date_fields(r),
            _canonical_exit_reason(r.get("exit_reason")),
            _as_int(na(r.get("count_point") or r.get("count"))),
        )

    for b in bids:
        add_event_row(
            b["process"], b["round"], b["row"], b["who"], b["event"],
            {"sort_date": b["sort_date"], "date_from": b["date_from"], "date_to": b["date_to"]},
            count_point=b.get("count_point"),
        )

    for r in part_rows:
        proc, rnd = proc_round(r)
        ev = _canonical_event(r.get("event") or r.get("event_type"))
        add_event_row(
            proc, rnd, row_id(r), who_of(r, target_label), ev,
            date_fields(r),
            _canonical_exit_reason(r.get("exit_reason")),
            _as_int(na(r.get("count_point") or r.get("count"))),
        )

    rounds_with_deadlines: set[tuple[Any, Any]] = set()
    for r in deadline_rows:
        proc, rnd = proc_round(r)
        raw_ev = text(r.get("event") or r.get("event_type"))
        if raw_ev:
            ev = _canonical_event(raw_ev)
            if ev == "Deadline":
                rounds_with_deadlines.add((proc, rnd))
            add_event_row(proc, rnd, row_id(r), who_of(r, target_label), ev, date_fields(r))
            continue
        status_val = text(r.get("due_date_status")).casefold()
        outcome_val = text(r.get("deadline_outcome") or r.get("outcome") or r.get("value") or r.get("class"))
        set_d = _parse_any_date(r.get("set_date") or r.get("announced_date"))
        due_d = _parse_any_date(r.get("sort_date") or r.get("due_date") or r.get("date"))
        if set_d is not None:
            d_str = cell(set_d)
            add_event_row(proc, rnd, "", who_of(r, target_label), "Deadline set",
                          {"sort_date": d_str, "date_from": d_str, "date_to": d_str})
        if due_d is not None:
            d_str = cell(due_d)
            is_reached = bool(outcome_val) and outcome_val.casefold() not in ("not reached", "no deadline", "no_deadline", "no deadline stated")
            if is_reached and status_val not in ("superseded", "future_at_filing"):
                rounds_with_deadlines.add((proc, rnd))
                add_event_row(proc, rnd, row_id(r), who_of(r, target_label), "Deadline",
                              {"sort_date": d_str, "date_from": d_str, "date_to": d_str})
            elif set_d is None:
                add_event_row(proc, rnd, row_id(r), who_of(r, target_label), "Deadline set",
                              {"sort_date": d_str, "date_from": d_str, "date_to": d_str})

    opened_seen = {(r["process"], r["round"]) for r in all_rows if r["event"] == "Round opened"}
    for r in rounds_rows:
        proc, rnd = proc_round(r)
        if not isinstance(rnd, int) or rnd < 1:
            continue
        opened_d = _parse_any_date(r.get("opened") or r.get("opened_date") or r.get("sort_date"))
        if (proc, rnd) not in opened_seen and opened_d is not None:
            d_str = cell(opened_d)
            add_event_row(proc, rnd, "", target_label, "Round opened",
                          {"sort_date": d_str, "date_from": d_str, "date_to": d_str})
        if (proc, rnd) not in rounds_with_deadlines and not deadline_rows:
            for part in text(r.get("due_dates_reached")).split(";"):
                reached_d = _parse_any_date(part.strip())
                if reached_d is not None:
                    d_str = cell(reached_d)
                    add_event_row(proc, rnd, "", target_label, "Deadline",
                                  {"sort_date": d_str, "date_from": d_str, "date_to": d_str})

    if not any(r["event"] == "Merger agreement signed" for r in all_rows):
        for r in deal_rows:
            signed_d = _parse_any_date(r.get("merger_signed") or r.get("signed_date"))
            acquirer = text(r.get("acquirer") or party_names.get(text(r.get("acquirer_id")), ""))
            if signed_d is not None and acquirer:
                proc = _parse_id_int(r.get("process") or r.get("process_num"), "p") or 1
                d_str = cell(signed_d)
                add_event_row(proc, "", "", acquirer, "Merger agreement signed",
                              {"sort_date": d_str, "date_from": d_str, "date_to": d_str}, count_point=1)
                break

    ledger_schema = "layer3-csv"
    manifest_path = folder / "manifest.json"
    if manifest_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("ledger_schema"):
                ledger_schema = str(payload["ledger_schema"])
            elif isinstance(payload, dict) and payload.get("schema_version"):
                ledger_schema = str(payload["schema_version"])

    return {
        "bids": bids,
        "finality": finality,
        "all_rows": all_rows,
        "ledger_schema": ledger_schema,
        "input_sha256": _layer3_dir_sha256(folder),
        "input_kind": "layer3_csv",
    }


def compare(workbook: Path, deal: str, alex: Path, seed: Path) -> dict[str, Any]:
    if workbook.is_dir():
        loaded = _load_layer3_dir(workbook, deal)
        bids = loaded["bids"]
        finality = loaded["finality"]
        all_rows = loaded["all_rows"]
        ledger_schema = loaded["ledger_schema"]
        input_sha256 = loaded["input_sha256"]
        input_kind = loaded["input_kind"]
    elif workbook.suffix.lower() == ".json":
        derived = derive.derive_file(workbook, slug=deal)
        bids = derived.bids
        finality = {(r["process"], r["round"]): r["finality"] for r in derived.rounds}
        all_rows = derived.events
        ledger_schema = derived.schema_version
        input_sha256 = _sha256(workbook)
        input_kind = "json"
    else:
        raise DeriveError(
            f"{workbook}: compare_alex expects a <deal>.json file or Layer 3 CSV directory"
        )

    number = seed_number(seed, deal)
    rows = alex_rows(alex, number)
    if not rows:
        raise DeriveError(f"{deal}: no rows for DealNumber {number} in {alex}")
    has_corrections = any(r["red"] for r in rows)
    labelled = [r for r in rows if bid_type(r.get("bid_type"))]
    aligned = align(bids, labelled)

    bid_out = []
    for i, row in enumerate(labelled):
        lo, hi = alex_price(row)
        record = {"deal": deal, "alex_row": row["excel_row"], "bidder_id": cell(na(row.get("BidderID"))),
                  "bidder_name": text(na(row.get("BidderName"))),
                  "alex_date": cell(as_date(row.get("bid_date_precise")) or as_date(row.get("bid_date_rough"))),
                  "bid_type": bid_type(row.get("bid_type")), "bid_value_lower": lo, "bid_value_upper": hi,
                  "bid_value_pershare": _number(na(row.get("bid_value_pershare"))),
                  "all_cash_alex": _number(na(row.get("all_cash"))), "bid_note": text(na(row.get("bid_note"))) or "NA",
                  "provenance": provenance(has_corrections, row["red"]), "red_cells": "; ".join(row["red"]), "alignment": "unaligned"}
        if i in aligned:
            bid, how, basis, days = aligned[i]
            record.update(ledger_row=bid["row"], ledger_who=bid["who"], ledger_event=bid["event"], ledger_round=bid["round"],
                          alignment=how, price_basis=basis, date_gap_days=days, all_cash_ledger=bid["all_cash"],
                          ledger_upfront=bid["price_low"], ledger_package=bid["package_low"], ledger_package_basis=bid["package_basis"])
            for reading in READINGS:
                val = bid.get(reading, "")
                record[reading] = val
                record[f"agree_{reading}"] = "" if not val else "Y" if val == record["bid_type"] else "N"
            if record["all_cash_alex"] is not None and bid["all_cash"] is not None:
                record["agree_all_cash"] = "Y" if int(record["all_cash_alex"]) == bid["all_cash"] else "N"
            per = record["bid_value_pershare"]
            record["per_share_match"] = ("" if per is None else "upfront" if close(per, bid["price_low"]) else
                                         "package" if close(per, bid["package_low"]) else "differs")
        bid_out.append(record)

    event_out = []
    for row in rows:
        code = text(na(row.get("bid_note"))) or "NA"
        record = {"deal": deal, "alex_row": row["excel_row"], "bidder_id": cell(na(row.get("BidderID"))),
                  "bidder_name": text(na(row.get("BidderName"))),
                  "alex_date": cell(as_date(row.get("bid_date_precise")) or as_date(row.get("bid_date_rough"))),
                  "bid_note": code, "provenance": provenance(has_corrections, row["red"]), "red_cells": "; ".join(row["red"])}
        if code == "NA" and not bid_type(row.get("bid_type")):
            record.update(expected="(no event: an unlabelled row)", status="not compared")
        elif bid_type(row.get("bid_type")):
            # A labelled bid is checked on the ledger row it was aligned to.
            i = next(k for k, r in enumerate(labelled) if r is row)
            bid = aligned.get(i, (None,))[0]
            events = WHOLE_BIDS if code == "NA" else (code_mapping(code) or (set(),))[0]
            record.update(expected=" or ".join(sorted(events)) or "(no code in the map)",
                          status="unaligned" if not bid else "agree" if bid["event"] in events else "disagree",
                          **({"ledger_row": bid["row"], "ledger_who": bid["who"], "ledger_event": bid["event"],
                              "ledger_round": bid["round"], "round_finality": bid["round_finality"],
                              "date_gap_days": aligned[i][3]} if bid else {}))
        else:
            record.update(match_code(row, code, all_rows, finality))
        event_out.append(record)

    def tally(column: str) -> dict[str, int]:
        values = [r.get(column, "") for r in bid_out if r["alignment"] != "unaligned"]
        return {"agree": values.count("Y"), "compared": values.count("Y") + values.count("N"), "missing": values.count("") + values.count(None)}

    statuses: dict[str, int] = {}
    for r in event_out:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    summary = {
        "note": "Review aid only: never a target for the instruction, and never shown to an extraction run.",
        "deal": deal, "deal_number": number, "input_kind": input_kind,
        "workbook": str(workbook), "workbook_sha256": input_sha256,
        "ledger_schema": ledger_schema, "alex_file": str(alex), "alex_sha256": _sha256(alex),
        "deal_has_alex_corrections": has_corrections,
        "alex_rows": len(rows), "alex_labelled_bids": len(labelled),
        "aligned": sum(1 for r in bid_out if r["alignment"] != "unaligned"),
        "alignment": {k: sum(1 for r in bid_out if r["alignment"] == k) for k in sorted({r["alignment"] for r in bid_out})},
        "readings": {reading: tally(f"agree_{reading}") for reading in READINGS},
        "all_cash": tally("agree_all_cash"),
        "per_share": {k: sum(1 for r in bid_out if r.get("per_share_match") == k) for k in ("upfront", "package", "differs")},
        "bid_note_codes": statuses,
        "provenance": {k: sum(1 for r in rows if provenance(has_corrections, r["red"]) == k) for k in sorted({provenance(has_corrections, r["red"]) for r in rows})},
        "labelled_bids_with_red_bid_type": sum(1 for r in labelled if "bid_type" in r["red"]),
    }
    return {"bids": bid_out, "events": event_out, "summary": summary}


def _infer_deal_from_json(path: Path, seed: Path) -> tuple[str, str | None]:
    if path.is_file() and path.suffix.lower() == ".json":
        with contextlib.suppress(OSError, ValueError):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("deal"), dict):
                slug = text(payload["deal"].get("slug"))
                if slug:
                    return slug, None
    return _deal_from_name(path, _known_deals(seed))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("workbook", type=Path, help="Deal ledger (.json) or Layer 3 derived CSV folder")
    parser.add_argument("--deal", help="deal slug (default: from the JSON, Layer 3 folder, or file name)")
    parser.add_argument("--out", type=Path, required=True, help="new or empty output folder")
    parser.add_argument("--alex", type=Path, default=ALEX)
    parser.add_argument("--seed", type=Path, default=SEED)
    args = parser.parse_args(argv)
    try:
        target = args.workbook.resolve()
        if args.deal:
            deal, guessed = args.deal, None
        elif target.is_dir():
            deal, guessed = _infer_deal_from_layer3(target, args.seed)
        else:
            deal, guessed = _infer_deal_from_json(target, args.seed)
        _check_out(args.out)
        result = compare(target, deal, args.alex, args.seed)
        if guessed:
            result["summary"]["warning"] = guessed
        args.out.mkdir(parents=True, exist_ok=True)
        _write_csv(args.out / "alex_bids.csv", BID_COLUMNS, result["bids"])
        _write_csv(args.out / "alex_events.csv", EVENT_COLUMNS, result["events"])
        (args.out / "summary.json").write_text(json.dumps(result["summary"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (DeriveError, UnsafeOutputPathError, OSError, KeyError, ValueError) as exc:
        print(f"compare_alex: {exc}", file=sys.stderr)
        return 2
    s = result["summary"]
    print(f"{deal}: {s['aligned']} of {s['alex_labelled_bids']} labelled bids aligned; "
          + ", ".join(f"{k} {v['agree']}/{v['compared']}" for k, v in s["readings"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
