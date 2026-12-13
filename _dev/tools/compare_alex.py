#!/usr/bin/env python3
"""Compare one deal with Alex's workbook for review.

    python3 _dev/tools/compare_alex.py LEDGER_JSON_OR_LAYER3_DIR --out DIR [--deal SLUG] [--alex XLSX] [--seed CSV]

Use a current JSON ledger or the exported store folder. The store includes the full
event history in deals.sqlite. A CSV-only copy permits a partial comparison.
The seed deal number links to Alex's workbook. Red cells identify Alex's edits.
Compare whole-company bids by bidder, price (upfront or package) and nearest date.
Compare other events by event type and any specified exit reason.

Keep these results out of blind extraction. Use a held-out deal only at Austin's request.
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
from ledger.spec import (  # noqa: E402
    REPO_ROOT,
    UnsafeOutputPathError,
    ensure_safe_output_path,
    text,
    unit_key,
)

ALEX = REPO_ROOT / "ref/deal_details_Alex_2026.xlsx"
SEED = REPO_ROOT / "ref/seed.csv"
READINGS = FORMALITY_READINGS
EXIT_ACTOR = {spec.EVENT_TYPE_TO_EXCEL[et]: actor for et, actor in spec.EXIT_ACTOR_BY_EVENT_TYPE.items()}
EXIT_EVENTS = frozenset(EXIT_ACTOR)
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
    "ledger_exit_actor", "ledger_count", "ledger_inferred", "round_finality", "date_gap_days",
]
# Alex's bid_note codes and the corresponding whole-company ledger events.
CODES = {
    "NA": ({"Bid"}, None),
    "NDA": ({"NDA signed"}, None),
    "Bidder Interest": ({"Bidder interest"}, None), "Bidder Sale": ({"Bid"}, None),
    "Target Interest": ({"Target interest"}, None), "Target Sale": ({"Target sale decision"}, None),
    "Target Sale Public": ({"Target sale decision", "Sale process announced"}, None),
    "Sale Press Release": ({"Sale process announced"}, None),
    "Bid Press Release": ({"Bid announced"}, None),
    "Activist Sale": ({"Activist"}, None),
    "Terminated": ({"Process terminated"}, None), "Restarted": ({"Process restarted"}, None),
    "Drop": ({event for event, actor in EXIT_ACTOR.items() if actor == "bidder"}, None),
    "DropM": ({"Withdrew"}, None),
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
DROP_REASONS = {
    "DropM": {"Value below market price", "Value at or below market price"},
    "DropBelowM": {"Value below market price"},
    "DropBelowInf": {"Value below earlier offer"},
    "DropAtInf": {"Value at earlier offer"},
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
    m = re.match(r"^(\d+)(?=\s|$)(?!\s*(?:-|to\b|or\b))", text(value), re.IGNORECASE)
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
    """Use only actual bounds. The sort date may come from an unrelated event."""
    ends = [as_date(row.get(k)) for k in ("date_from", "date_to")]
    ends = [d for d in ends if d]
    if day is None or not ends:
        return None
    first, last = min(ends), max(ends)
    return 0 if first <= day <= last else min(abs((day - first).days), abs((day - last).days))


def alex_date(row: dict[str, Any]) -> dt.date | None:
    """Alex edited the rough column and sometimes left the original precise date in place."""
    rough = as_date(row.get("bid_date_rough"))
    if rough and "bid_date_rough" in row.get("red", ()):
        return rough
    return as_date(row.get("bid_date_precise")) or rough


def seed_number(seed: Path, deal: str) -> str:
    with seed.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row.get("deal") == deal:
                return str(row["deal_number"]).strip()
    raise DeriveError(f"{deal}: not in {seed}")


def alex_rows(path: Path, number: str) -> list[dict[str, Any]]:
    """Alex's rows for one DealNumber, with the columns in red font."""
    stat = path.stat()
    return _workbook_rows(path, stat.st_mtime_ns, stat.st_size).get(number, [])


@lru_cache(maxsize=1)
def _workbook_rows(path: Path, mtime_ns: int, size: int) -> dict[str, list[dict[str, Any]]]:
    """Read this workbook revision once. Recompute matches for every ledger revision."""
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        ws = wb["deal_details"] if "deal_details" in wb.sheetnames else wb.active
        header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        at = header.index("DealNumber")
        out: dict[str, list[dict[str, Any]]] = {}
        for excel_row, row in enumerate(ws.iter_rows(min_row=2), start=2):
            value = row[at].value
            if value is None:
                continue
            red = [str(h) if h is not None else "(index)" for h, c in zip(header, row)
                   if c.font is not None and c.font.color is not None and c.font.color.type == "rgb" and c.font.color.rgb in RED]
            record = {str(h): c.value for h, c in zip(header, row) if h is not None}
            record.update(excel_row=excel_row, red=red)
            number = str(int(value) if isinstance(value, float) else value).strip()
            out.setdefault(number, []).append(record)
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
        day = alex_date(row)
        rough = as_date(row.get("bid_date_rough"))
        for j, bid in enumerate(bids):
            basis = price_basis(alex_price(row), bid)
            if basis is None:
                continue
            strength = name_strength(row.get("BidderName"), bid["who"], bid.get("count"))
            days = gap(day, bid)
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
    day = alex_date(row)
    name = na(row.get("BidderName"))

    # Compare anonymous totals at one trigger. A cohort's name can describe its
    # original size even after only a subset exits. Never use a point estimate.
    is_exit = code.startswith("Drop")
    n = _leading_integer(name) if is_exit else None
    by_trigger: dict[tuple, list[dict[str, Any]]] = {}
    matches = []
    for r in ledger:
        if r["event"] not in (EXIT_EVENTS if is_exit else events):
            continue
        if n and n > 1:
            if r.get("count") == n:
                matches.append([r])
            if source := r.get("source_event_id"):
                key = (r["process"], r["round"], source, r.get("exit_actor"))
                by_trigger.setdefault(key, []).append(r)
        elif name is None or name_strength(name, r["who"], r.get("count")):
            matches.append([r])
    for group in by_trigger.values():
        if len(group) > 1 and all(r.get("count") for r in group) and sum(r["count"] for r in group) == n:
            matches.append(group)

    # Match the occurrence before comparing labels. A later withdrawal cannot
    # explain away a target exclusion from a different participation spell.
    candidates = []
    for group in matches:
        first = group[0]
        distance = gap(day, first)
        if distance is None or distance > 31:
            continue
        strength = 1 if n and n > 1 else name_strength(name, first["who"], first.get("count"))
        differs = any(r["event"] not in events or (
            r.get("exit_actor") and r["exit_actor"] != EXIT_ACTOR.get(r["event"])
        ) for r in group)
        candidates.append(((distance, -strength, differs, _row_sort_key(first.get("row"))), group))
    if not candidates:
        return {"expected": expected, "status": "unaligned"}
    (distance, _, differs, _), group = min(candidates, key=lambda pair: pair[0])
    first = group[0]
    recorded_finality = finality.get((first["process"], first["round"]), "")
    status = "agree"
    if required_final is not None and (recorded_finality in FINAL) != required_final:
        status = "event agrees, round finality differs"
    reasons = DROP_REASONS.get(code)
    if differs or (reasons and any(r.get("exit_reason") not in reasons for r in group)):
        status = "exit, other label or reason"

    def joined(key):
        return "; ".join(dict.fromkeys(str(r.get(key) or "") for r in group))

    return {"expected": expected, "status": status, "ledger_row": first["row"] if len(group) == 1 else joined("row"),
            "ledger_who": joined("who"), "ledger_event": joined("event"), "ledger_exit_reason": joined("exit_reason"),
            "ledger_round": first["round"], "ledger_exit_actor": joined("exit_actor"),
            "ledger_count": first.get("count") if len(group) == 1 else sum(r["count"] for r in group),
            "ledger_inferred": joined("inferred"), "round_finality": recorded_finality, "date_gap_days": distance}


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
    "audit_flags.csv", "events.csv", "deals.sqlite", "manifest.json",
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
    """Read the engine's own tables. Never reconstruct prices, dates or exits from summaries."""
    if not (folder / "bids.csv").is_file():
        raise DeriveError(f"{folder}: Layer 3 CSV directory is missing bids.csv")

    def read_table(name: str) -> list[dict[str, Any]]:
        path = folder / name
        if not path.is_file():
            return []
        with path.open(newline="", encoding="utf-8") as handle:
            return [r for r in csv.DictReader(handle) if r.get("deal") == deal]

    deal_rows = read_table("deal.csv")
    bids = read_table("bids.csv")
    rounds = read_table("rounds.csv")
    if not (deal_rows or bids or rounds):
        raise DeriveError(f"{deal}: no rows found in Layer 3 directory {folder}")

    # The standard store puts the complete event history in deals.sqlite.
    # For a CSV-only copy, compare just the actual rows that are present.
    events = read_table("events.csv")
    db = folder / "deals.sqlite"
    if not events and db.is_file():
        with contextlib.closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            events = [dict(r) for r in conn.execute('SELECT * FROM events WHERE deal = ? ORDER BY "row"', (deal,))]
    complete_events = bool(events)
    if not complete_events:
        events = read_table("participation.csv")
        for r in read_table("deadlines.csv"):
            if _as_int(r.get("is_reached")) == 1 and as_date(r.get("due_date")):
                events.append({**r, "event": "Deadline", "date_from": r["due_date"], "date_to": r["due_date"]})

    def process_round(r: dict[str, Any]) -> tuple[int | None, int | str | None]:
        return _as_int(r["process"]), "post" if r["round"] == "post" else _as_int(r["round"])

    finality = {process_round(r): _canonical_finality(r["finality"]) for r in rounds}
    for r in events + bids:
        r["process"], r["round"] = process_round(r)
        r["row"] = _as_int(r.get("row"))
        r["who"] = text(r.get("who"))
        r["event"] = _canonical_event(r.get("event") or r.get("event_type"))
        r["exit_reason"] = _canonical_exit_reason(r.get("exit_reason"))
        r["exit_actor"] = text(r.get("exit_actor")) or EXIT_ACTOR.get(r["event"], "")
        lo, hi = _as_int(r.get("count_lo")), _as_int(r.get("count_hi"))
        r["count"] = lo if lo is not None and lo == hi else _as_int(r.get("count"))

    for b in bids:
        for col in ("price_low", "price_high", "package_low", "package_high"):
            b[col] = _number(b.get(col))
        b["package_basis"] = text(b.get("package_basis"))
        b["all_cash"] = _as_int(b.get("all_cash"))
        b["round_finality"] = finality.get(process_round(b), _canonical_finality(b.get("round_finality")))
        for reading in READINGS:
            b[reading] = _canonical_formality(b.get(reading))

    if not complete_events:
        events.extend(bids)
    schema = deal_rows[0].get("schema_version") if deal_rows else None
    manifest = folder / "manifest.json"
    if manifest.is_file():
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        declared = payload.get("ledger_schema") or payload.get("schema_version")
        if schema and declared and declared != schema:
            raise DeriveError(f"{folder}: schema version differs between deal.csv and manifest.json")
        schema = declared or schema
    return {
        "bids": [b for b in bids if b["event"] in WHOLE_BIDS],
        "finality": finality,
        "all_rows": events,
        "ledger_schema": schema or "layer3-csv",
        "input_sha256": _layer3_dir_sha256(folder),
        "input_kind": "layer3_csv",
        "complete_events": complete_events,
    }


def _compare_rows(deal, rows, bids, all_rows, finality):
    """Match the source rows to the current ledger, for both CSV and human review."""
    has_corrections = any(r["red"] for r in rows)
    labelled = [r for r in rows if bid_type(r.get("bid_type"))]
    aligned = align(bids, labelled)

    bid_out = []
    for i, row in enumerate(labelled):
        lo, hi = alex_price(row)
        record = {"deal": deal, "alex_row": row["excel_row"], "bidder_id": cell(na(row.get("BidderID"))),
                  "bidder_name": text(na(row.get("BidderName"))),
                  "alex_date": cell(alex_date(row)),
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
                  "alex_date": cell(alex_date(row)),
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
    return bid_out, event_out


def review_rows(deal: str, derived: dict[str, Any], *, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Expose original cells and candidate matches separately. Never treat an alignment as evidence."""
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
    result = []
    for row, match in zip(rows, events):
        number = row["excel_row"]
        comparison = {**by_excel.get(number, {}), **match}
        if reasons := DROP_REASONS.get(match["bid_note"]):
            comparison["expected_exit_reason"] = " or ".join(sorted(reasons))
        keys = str(match.get("ledger_row", "")).split("; ")
        ids = list(dict.fromkeys(by_row[k] for k in keys if k in by_row))
        # Price disagreement can itself be the reason to inspect a row. This
        # hint never turns an unaligned price into a match in the comparison.
        if not ids and comparison.get("alignment") == "unaligned" and comparison.get("alex_date"):
            candidates = [
                b for b in derived["bids"]
                if b.get("date_from") == b.get("date_to") == comparison["alex_date"]
                and name_strength(row.get("BidderName"), b["who"]) == 3
            ]
            if len(candidates) == 1 and price_basis(alex_price(row), candidates[0]) is None:
                bid = candidates[0]
                ids = [bid["event_id"]]
                comparison.update(review_hint="Same bidder and date. Price not matched.",
                                  ledger_upfront=bid["price_low"], ledger_package_basis=bid["package_basis"])
        cells = {k: cell(v) for k, v in row.items()
                 if k not in {"excel_row", "red", "URL"} and na(v) is not None}
        result.append({"row": number, "cells": cells, "event_ids": ids, "comparison": comparison})
    return {"rows": result, "notice": ""}


def compare(workbook: Path, deal: str, alex: Path, seed: Path) -> dict[str, Any]:
    complete_events = True
    if workbook.is_dir():
        loaded = _load_layer3_dir(workbook, deal)
        bids = loaded["bids"]
        finality = loaded["finality"]
        all_rows = loaded["all_rows"]
        ledger_schema = loaded["ledger_schema"]
        input_sha256 = loaded["input_sha256"]
        input_kind = loaded["input_kind"]
        complete_events = loaded["complete_events"]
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
    bid_out, event_out = _compare_rows(deal, rows, bids, all_rows, finality)
    has_corrections = any(r["red"] for r in rows)
    labelled = [r for r in rows if bid_type(r.get("bid_type"))]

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
    if not complete_events:
        summary["event_coverage"] = "Partial. No full event table was available in the CSV folder."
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
    except (DeriveError, UnsafeOutputPathError, OSError, KeyError, ValueError, sqlite3.Error) as exc:
        print(f"compare_alex: {exc}", file=sys.stderr)
        return 2
    s = result["summary"]
    print(f"{deal}: {s['aligned']} of {s['alex_labelled_bids']} labelled bids aligned; "
          + ", ".join(f"{k} {v['agree']}/{v['compared']}" for k, v in s["readings"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
