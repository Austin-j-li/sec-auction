"""Build the research data: checked ledgers and their filings in, one SQLite database and flat CSV files out."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import fetch_filing
from . import derive, spec, validate
from .normalize import normalize


STORE_VERSION = "ledger-store-v3"

ESTIMATION_VIEWS = ("v_estimation_bids_t1", "v_estimation_bids_t1_t2", "v_bidder_exits_c1", "v_bidder_exits_c2")

# deal.csv has one row per sale process, with the deal's own columns beside it.
DEAL_CSV_COLUMNS = tuple(dict.fromkeys(derive.PROCESS_COLUMNS + derive.DEAL_COLUMNS))

# Columns that hold numbers. SQLite stores every other column as text.
_REAL_COLUMNS = frozenset("""
    agreed_cvr_max agreed_stock_pct agreed_upfront_price cvr_value package_high package_low
    price_high price_low price_point stock_hi stock_lo
""".split())
_INTEGER_COLUMNS = frozenset("""
    admitted_lo admitted_hi all_cash all_cash_persistent alternative_to_row any_process_auction_met
    auction_count_hi auction_count_lo auction_met audit_flag_count auto_exit_count basis_definitive_neg
    basis_documents basis_final_round bidders_bid_hi bidders_bid_lo bids_received_count count count_hi count_lo
    count_point cvr_cohort_partial cvr_unquantified deadline_rows delta_hi delta_lo delta_point
    docs_only_remaining estimation_sample event_count excluded_count exclusivity_days formal_bid_count_t1
    formal_upgrade formal_upgrade_any h1_financing h2_diligence_2wk h3_walkaway is_acquirer is_reached
    is_synthetic live_hi live_lo live_max_hi live_open_hi live_open_lo live_open_point live_point non_us
    number_of_processes other_scope_bid_count position process question_count recipient_count
    returns_to_older_price reused_nda round_count row same_offer_of scope_only_partial scope_pivot_partial
    who_was_in_count whole_bid_count whole_company whole_company_signing
""".split()) | {f"{prefix}__{reading}" for prefix in ("formal_upgrade", "price_obs_new", "price_obs_terms")
                for reading in spec.FORMALITY_READINGS}


class StoreError(ValueError):
    """The inputs cannot be built into research data."""


def _sql_type(table: str, column: str) -> str:
    if column == "round":  # a number in `rounds`, but "pre" or "post" on some events
        return "INTEGER" if table == "rounds" else "TEXT"
    return "REAL" if column in _REAL_COLUMNS else "INTEGER" if column in _INTEGER_COLUMNS else "TEXT"


def _sql_value(kind: str, value: Any) -> Any:
    if kind == "TEXT":
        return str(derive.cell(value))
    if value in (None, ""):
        return None
    return int(value) if kind == "INTEGER" else float(value)


def resolve_deal_json_inputs(inputs: Iterable[Path | str]) -> dict[str, Path]:
    """{deal: ledger} for the given files and every .json file in the given folders."""
    found: dict[str, Path] = {}
    for path in map(Path, inputs):
        ledgers = sorted(path.glob("*.json")) if path.is_dir() else [path]
        if not ledgers or not ledgers[0].is_file():
            raise StoreError(f"no ledger at {path}")
        for ledger in ledgers:
            if ledger.stem in found:
                raise StoreError(f"two ledgers for {ledger.stem}: {found[ledger.stem]} and {ledger}")
            found[ledger.stem] = ledger
    return found


def _derive(deal: str, ledger: Path, filings: dict) -> tuple[derive.DerivedDeal | None, dict[str, Any]]:
    """The deal's tables and the hashes behind them, or None and the reasons the deal is left out."""
    def blocked(reason, flags):
        return None, {"deal": deal, "ledger": str(ledger), "reason": reason, "codes": sorted({f["code"] for f in flags}),
                      "messages": [f["message"] for f in flags]}

    if deal not in filings:
        return blocked("unverified_source", [{"code": "source.unverified", "message": "no manifest lists its filing"}])
    filing, row = filings[deal]
    if trouble := fetch_filing.problem(filing, row):
        return blocked("unverified_source", [{"code": "source.unverified", "message": trouble}])
    raw = ledger.read_bytes()
    try:
        doc = normalize(json.loads(raw))
        report = validate.validate_ledger(doc, filing_path=filing, input_path=ledger)
        if not report.ok:
            return blocked("validation_error", [issue.to_dict() for issue in report.mechanical_errors])
        if report.quote_stats.unmatched or not report.quote_stats.total_events:
            return blocked("validation_error", [{"code": "filing.unverified", "message": "a quotation is not in the filing"}])
        result = derive.derive_deal(doc, slug=deal, source_path=str(ledger.resolve()))
    except derive.DeriveError as exc:
        return blocked("derive_error", [{"code": "derive.error", "message": str(exc)}])
    except ValueError as exc:
        return blocked("validation_error", [{"code": "json.invalid", "message": str(exc)}])
    if result.blockers:
        return blocked("hard_block", result.blockers)
    return result, {"deal": deal, "ledger": str(ledger), "ledger_sha256": hashlib.sha256(raw).hexdigest(),
                    "filing": str(filing), "filing_sha256": row["sha256"].strip().lower()}


def _create_views(db: sqlite3.Connection) -> None:
    """The estimation samples: price observations under each reading of formality, and bidder exits under each coding."""
    process = "dp.initiation, dp.auction_status, dp.auction_met, dp.estimation_sample, dp.process_outcome"
    for reading in ("T1", "T1_T2"):
        db.execute(f"""
            CREATE VIEW v_estimation_bids_{reading.lower()} AS
            SELECT b.*, b.{reading} AS formality_reading, b.formal_upgrade__{reading} AS formal_upgrade_reading,
                   {process}, e.from_cohorts, e.named_ids, e.also_pages
            FROM bids b JOIN deal_processes dp USING (deal, process_id) JOIN events e USING (deal, event_id)
            WHERE dp.estimation_sample = 1 AND b.price_obs_terms__{reading} = 1""")
    for name, treatment in (("c1", "dropout"), ("c2", "censoring")):
        db.execute(f"""
            CREATE VIEW v_bidder_exits_{name} AS
            SELECT p.*, p.exit__inferred_as_{treatment} AS exit_coding,
                   {process}, e.from_cohorts, e.named_ids, e.quote, e.page, e.also_pages
            FROM participation p JOIN deal_processes dp USING (deal, process_id) JOIN events e USING (deal, event_id)
            WHERE dp.estimation_sample = 1 AND p.exit_actor = 'bidder'""")


def _write_sqlite(path: Path, rows: dict[str, list[dict[str, Any]]]) -> None:
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    with db:
        for table, columns in derive.TABLE_SCHEMAS.items():
            kinds = {column: _sql_type(table, column) for column in columns}
            columns_sql = ", ".join(f'"{column}" {kind}' for column, kind in kinds.items())
            db.execute(f"CREATE TABLE {table} ({columns_sql})")
            db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(columns))})",
                           ([_sql_value(kind, row.get(column)) for column, kind in kinds.items()] for row in rows[table]))
        _create_views(db)
    db.close()


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows([derive.cell(row.get(column)) for column in columns] for row in rows)


def build_store(inputs: Iterable[Path | str], out_dir: Path | str, *, filings_roots: Iterable[Path | str] = ()) -> dict[str, Any]:
    """Write deals.sqlite, the CSV files and manifest.json, and return the manifest.

    A ledger with validation errors, an unmatched quotation, an unverified filing or a blocking audit
    flag is left out of every table and listed under "blocked_deals".
    """
    out = spec.ensure_safe_output_path(out_dir)
    filings = fetch_filing.filings(list(filings_roots) or [fetch_filing.RAW])
    rows: dict[str, list[dict[str, Any]]] = {table: [] for table in derive.TABLE_SCHEMAS}
    used, blocked = [], []
    for deal, ledger in sorted(resolve_deal_json_inputs(inputs).items()):
        result, record = _derive(deal, ledger, filings)
        if result is None:
            blocked.append(record)
            continue
        used.append(record)
        for table, new in result.to_tables().items():
            rows[table] += new

    out.mkdir(parents=True, exist_ok=True)
    _write_sqlite(out / "deals.sqlite", rows)
    deals = {row["deal"]: row for row in rows["deals"]}
    _write_csv(out / "deal.csv", DEAL_CSV_COLUMNS, [{**deals[row["deal"]], **row} for row in rows["deal_processes"]])
    for table, columns in derive.TABLE_SCHEMAS.items():
        if table not in ("deals", "deal_processes", "events"):  # the first two are deal.csv; events repeat the ledgers
            _write_csv(out / f"{table}.csv", columns, rows[table])
    manifest = {
        "store_version": STORE_VERSION, "derive_version": derive.DERIVE_VERSION, "checker_version": validate.CHECKER_VERSION,
        "schema_version": spec.SCHEMA_VERSION, "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "readings": derive.READINGS_MANIFEST, "inputs": used, "blocked_deals": blocked,
        "row_counts": {table: len(found) for table, found in rows.items()},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest
