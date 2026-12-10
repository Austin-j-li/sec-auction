"""Layer 3 Multi-Deal Analysis Store (``deals.sqlite`` + CSV + optional Parquet).

Compiles 1 to 389+ ``ledger-json-v1`` deal files via ``ledger.derive.derive_deal``
into:
1. A relational ``deals.sqlite`` database (stdlib ``sqlite3``, ``PRAGMA foreign_keys = ON``,
   standard ``TEXT``/``INTEGER``/``REAL`` affinities for zero-friction DuckDB
   ``ATTACH 'deals.sqlite' (TYPE sqlite)``) with all 13 canonical tables, indexes,
   and 4 prebuilt SQL estimation views.
2. Canonical flat CSV tables in ``out_dir`` (strict LF ``\\n`` line endings) compatible
   with ``derive_analysis.py`` and ``compare_alex.py``, plus ``manifest.json``.
3. Optional typed Parquet exports when ``parquet=True`` (lazy-importing ``pyarrow``
   or ``duckdb`` only on demand).
"""

from __future__ import annotations

import csv
import datetime as dt
import glob as glob_mod
import hashlib
import json
import sqlite3
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import derive, spec
from .derive import DerivedDeal
from .project import REPO_ROOT, ensure_safe_output_path


STORE_VERSION = "ledger-store-v1"

ESTIMATION_VIEWS: tuple[str, ...] = (
    "v_estimation_bids_t1",
    "v_estimation_bids_t1_t2",
    "v_bidder_exits_c1",
    "v_bidder_exits_c2",
)

# Non-ledger JSON filenames skipped automatically when scanning a directory.
_NON_LEDGER_JSON_NAMES: frozenset[str] = frozenset({
    "arm_comparison.json",
    "arms_pilot.json",
    "blind_key.json",
    "catalog.json",
    "check.json",
    "check_lean.json",
    "compare.json",
    "manifest.json",
    "mechanical_errors.json",
    "mechanical_report.json",
    "plan.json",
    "receipt.json",
    "review.json",
    "schema.json",
    "summary.json",
    "validation_report.json",
})

# deal.csv combines per-process rows (derive_analysis.py parity) with deal-level summary columns.
DEAL_CSV_COLUMNS: tuple[str, ...] = derive.PROCESS_COLUMNS + tuple(
    col for col in derive.DEAL_COLUMNS if col not in derive.PROCESS_COLUMNS
)

CSV_EXPORTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("deal.csv", DEAL_CSV_COLUMNS),
    ("parties.csv", derive.PARTY_COLUMNS),
    ("rounds.csv", derive.ROUND_COLUMNS),
    ("deadlines.csv", derive.DEADLINE_COLUMNS),
    ("bids.csv", derive.BID_COLUMNS),
    ("other_scope.csv", derive.OTHER_SCOPE_COLUMNS),
    ("participation.csv", derive.PARTICIPATION_COLUMNS),
    ("info_access.csv", derive.INFO_ACCESS_COLUMNS),
    ("questions.csv", derive.QUESTION_COLUMNS),
    ("audit_flags.csv", derive.AUDIT_FLAG_COLUMNS),
)

INGEST_MANIFEST_COLUMNS: tuple[str, ...] = (
    "deal",
    "source_path",
    "source_sha256",
    "filing_path",
    "filing_sha256",
    "schema_version",
    "derive_version",
    "ingested_at",
    "process_count",
    "round_count",
    "party_count",
    "event_count",
    "bid_count",
    "other_scope_count",
    "participation_count",
    "deadline_count",
    "info_access_count",
    "question_count",
    "audit_flag_count",
    "auto_exit_count",
)

_REAL_COLUMNS: frozenset[str] = frozenset({
    "agreed_cvr_max",
    "agreed_stock_pct",
    "agreed_upfront_price",
    "cvr_value",
    "package_high",
    "package_low",
    "price_high",
    "price_low",
    "price_point",
    "stock_hi",
    "stock_lo",
})

_INTEGER_COLUMNS: frozenset[str] = frozenset({
    "admitted_hi",
    "all_cash",
    "all_cash_persistent",
    "alternative_to_row",
    "any_process_auction_met",
    "auction_count_hi",
    "auction_count_lo",
    "auction_met",
    "audit_flag_count",
    "auto_exit_count",
    "basis_definitive_neg",
    "basis_documents",
    "basis_final_round",
    "bid_count",
    "bidders_bid_hi",
    "bidders_bid_lo",
    "bids_received_count",
    "count",
    "count_hi",
    "count_lo",
    "count_point",
    "cvr_cohort_partial",
    "cvr_unquantified",
    "deadline_count",
    "deadline_rows",
    "delta_hi",
    "delta_lo",
    "delta_point",
    "estimation_sample",
    "event_count",
    "excluded_count",
    "exclusivity_days",
    "formal_bid_count_t1",
    "formal_upgrade",
    "formal_upgrade__T0",
    "formal_upgrade__T1",
    "formal_upgrade__T1_T2",
    "formal_upgrade__T1u",
    "formal_upgrade__T2",
    "formal_upgrade__T3",
    "formal_upgrade_any",
    "h1_financing",
    "h2_diligence_2wk",
    "h3_walkaway",
    "info_access_count",
    "is_acquirer",
    "is_reached",
    "is_synthetic",
    "live_hi",
    "live_lo",
    "live_max_hi",
    "live_open_hi",
    "live_open_lo",
    "live_open_point",
    "live_point",
    "non_us",
    "number_of_processes",
    "other_scope_bid_count",
    "other_scope_count",
    "participation_count",
    "party_count",
    "position",
    "price_obs__same_price_as_new",
    "price_obs__same_price_as_terms",
    "price_obs_new__T0",
    "price_obs_new__T1",
    "price_obs_new__T1_T2",
    "price_obs_new__T1u",
    "price_obs_new__T2",
    "price_obs_new__T3",
    "price_obs_terms__T0",
    "price_obs_terms__T1",
    "price_obs_terms__T1_T2",
    "price_obs_terms__T1u",
    "price_obs_terms__T2",
    "price_obs_terms__T3",
    "process",
    "process_count",
    "question_count",
    "recipient_count",
    "returns_to_older_price",
    "reused_nda",
    "round_count",
    "row",
    "same_offer_of",
    "scope_only_partial",
    "scope_pivot_partial",
    "sort_date_raised",
    "who_was_in_count",
    "whole_bid_count",
    "whole_company",
    "whole_company_signing",
})

_TABLE_PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "deals": ("deal",),
    "deal_processes": ("deal", "process_id"),
    "parties": ("deal", "party_id"),
    "rounds": ("deal", "round_id"),
    "deadlines": ("deal", "process_id", "round_id", "position", "event_id"),
    "bids": ("deal", "event_id"),
    "other_scope": ("deal", "event_id"),
    "participation": ("deal", "event_id"),
    "info_access": ("deal", "event_id"),
    "events": ("deal", "row"),
    "questions": ("deal", "question_id"),
    "audit_flags": ("deal", "flag_id"),
    "ingest_manifest": ("deal",),
}


class StoreError(ValueError):
    """Raised when Layer 3 store inputs or outputs are invalid."""


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _col_sql_type(table_name: str, col_name: str) -> str:
    # `round` is strictly integer 1..R in `rounds`, and mixed int/'post'/'' TEXT elsewhere.
    if col_name == "round":
        return "INTEGER" if table_name == "rounds" else "TEXT"
    if col_name in _REAL_COLUMNS:
        return "REAL"
    if col_name in _INTEGER_COLUMNS:
        return "INTEGER"
    return "TEXT"


def _coerce_sql_value(table_name: str, col_name: str, value: Any) -> Any:
    sql_type = _col_sql_type(table_name, col_name)
    if sql_type == "INTEGER":
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return int(value)
        return int(value)
    if sql_type == "REAL":
        if value is None or value == "":
            return None
        return float(value)
    if value is None:
        return ""
    return str(derive.cell(value))


def _is_pre_repair_json(path: Path) -> bool:
    return path.name.lower().endswith(".pre_repair.json")


def _has_glob_magic(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "["))


def resolve_deal_json_inputs(inputs: Iterable[Path | str] | Path | str) -> list[Path]:
    """Expand globs, directories, and file paths into a deduplicated, sorted list of deal JSON paths."""
    raw_items: list[Path | str]
    if isinstance(inputs, (Path, str)):
        raw_items = [inputs]
    else:
        raw_items = list(inputs)

    if not raw_items:
        raise StoreError("At least one deal JSON path or glob pattern is required.")

    found: dict[Path, Path] = {}
    for item in raw_items:
        item_str = str(item)
        if _has_glob_magic(item_str):
            matches = [Path(m) for m in glob_mod.glob(item_str, recursive=True)]
            for m in matches:
                if m.is_file() and m.suffix.lower() == ".json" and not _is_pre_repair_json(m):
                    if m.name not in _NON_LEDGER_JSON_NAMES:
                        found.setdefault(m.resolve(), m.resolve())
            continue

        p = Path(item)
        if not p.exists():
            raise StoreError(f"Input path does not exist: {p}")
        if p.is_dir():
            for child in sorted(p.glob("*.json")):
                if (
                    child.is_file()
                    and not _is_pre_repair_json(child)
                    and child.name not in _NON_LEDGER_JSON_NAMES
                ):
                    found.setdefault(child.resolve(), child.resolve())
        elif p.is_file():
            if _is_pre_repair_json(p):
                continue
            found.setdefault(p.resolve(), p.resolve())
        else:
            raise StoreError(f"Unsupported input path: {p}")

    resolved_list = sorted(found.values(), key=lambda x: (x.stem.casefold(), x.as_posix()))
    if not resolved_list:
        raise StoreError(f"No valid deal JSON files matched inputs: {raw_items!r}")
    return resolved_list


def _create_sqlite_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys = ON;")

    all_schemas: dict[str, tuple[str, ...]] = {
        **derive.TABLE_SCHEMAS,
        "ingest_manifest": INGEST_MANIFEST_COLUMNS,
    }
    # Create parent `deals` table first, then dependent tables.
    ordered_tables = ["deals", *[t for t in all_schemas if t != "deals"]]

    for table_name in ordered_tables:
        cols = all_schemas[table_name]
        pk_cols = _TABLE_PRIMARY_KEYS[table_name]
        col_defs: list[str] = []
        for col in cols:
            sql_t = _col_sql_type(table_name, col)
            not_null = " NOT NULL" if col in pk_cols else ""
            col_defs.append(f'"{col}" {sql_t}{not_null}')

        pk_sql = ", ".join(f'"{c}"' for c in pk_cols)
        constraints = [f"PRIMARY KEY ({pk_sql})"]
        if table_name == "events":
            constraints.append('UNIQUE ("deal", "event_id")')
        if table_name != "deals":
            constraints.append('FOREIGN KEY ("deal") REFERENCES "deals"("deal") ON DELETE CASCADE')

        ddl = f'CREATE TABLE "{table_name}" (\n  ' + ",\n  ".join([*col_defs, *constraints]) + "\n);"
        conn.execute(ddl)

    # Helpful query indexes for multi-deal estimation & cross-deal queries
    index_ddls = (
        'CREATE INDEX "idx_deal_processes_deal" ON "deal_processes" ("deal", "process");',
        'CREATE INDEX "idx_parties_deal_role" ON "parties" ("deal", "role");',
        'CREATE INDEX "idx_rounds_deal_proc" ON "rounds" ("deal", "process", "round");',
        'CREATE INDEX "idx_deadlines_deal_proc" ON "deadlines" ("deal", "process", "round");',
        'CREATE INDEX "idx_bids_deal_proc" ON "bids" ("deal", "process", "row");',
        'CREATE INDEX "idx_bids_obs_t1" ON "bids" ("price_obs_terms__T1", "T1");',
        'CREATE INDEX "idx_bids_obs_t1_t2" ON "bids" ("price_obs_terms__T1_T2", "T1_T2");',
        'CREATE INDEX "idx_other_scope_deal" ON "other_scope" ("deal", "process");',
        'CREATE INDEX "idx_participation_deal_actor" ON "participation" ("deal", "exit_actor");',
        'CREATE INDEX "idx_info_access_deal" ON "info_access" ("deal", "process");',
        'CREATE INDEX "idx_events_deal_proc" ON "events" ("deal", "process", "row");',
        'CREATE INDEX "idx_questions_deal" ON "questions" ("deal", "q");',
        'CREATE INDEX "idx_audit_flags_deal_prio" ON "audit_flags" ("deal", "priority");',
    )
    for idx_sql in index_ddls:
        conn.execute(idx_sql)

    # 4 Prebuilt SQL Estimation Views (Section 4.4)
    conn.execute(
        """
        CREATE VIEW "v_estimation_bids_t1" AS
        SELECT
            b."deal",
            b."process_id",
            b."process",
            b."round_id",
            b."round",
            b."event_id",
            b."row",
            b."when",
            b."sort_date",
            b."date_from",
            b."date_to",
            b."party_id",
            b."who",
            b."unit",
            b."type",
            b."event_type",
            b."event",
            b."count",
            b."count_lo",
            b."count_hi",
            b."price_low",
            b."price_high",
            b."price_point",
            b."upfront_price_kind",
            b."cvr_earnout",
            b."cvr_unquantified",
            b."cvr_value",
            b."cvr_terms",
            b."cvr_cohort_partial",
            b."package_low",
            b."package_high",
            b."package_basis",
            b."stock_pct",
            b."stock_kind",
            b."stock_lo",
            b."stock_hi",
            b."all_cash",
            b."all_cash_persistent",
            b."T1" AS "formality_reading",
            b."formal_upgrade__T1" AS "formal_upgrade_reading",
            b."price_obs_terms__T1",
            b."price_obs_new__T1",
            b."T0",
            b."T1",
            b."T1u",
            b."T2",
            b."T1_T2",
            b."T3",
            b."financing_persistent",
            b."conditions_fin_persist",
            b."T1_fin_persist",
            b."conditions",
            b."h1_financing",
            b."h2_diligence_2wk",
            b."h3_walkaway",
            b."due_diligence",
            b."financing",
            b."regulatory",
            b."antitrust",
            b."exclusivity",
            b."round_finality",
            b."returns_to_older_price",
            b."same_offer_as",
            b."same_offer_of",
            b."live_lo",
            b."live_hi",
            b."live_point",
            dp."initiation",
            dp."auction_status",
            dp."auction_met",
            dp."estimation_sample"
        FROM "bids" b
        LEFT JOIN "deal_processes" dp
          ON dp."deal" = b."deal" AND dp."process_id" = b."process_id"
        WHERE b."price_obs_terms__T1" = 1;
        """
    )

    conn.execute(
        """
        CREATE VIEW "v_estimation_bids_t1_t2" AS
        SELECT
            b."deal",
            b."process_id",
            b."process",
            b."round_id",
            b."round",
            b."event_id",
            b."row",
            b."when",
            b."sort_date",
            b."date_from",
            b."date_to",
            b."party_id",
            b."who",
            b."unit",
            b."type",
            b."event_type",
            b."event",
            b."count",
            b."count_lo",
            b."count_hi",
            b."price_low",
            b."price_high",
            b."price_point",
            b."upfront_price_kind",
            b."cvr_earnout",
            b."cvr_unquantified",
            b."cvr_value",
            b."cvr_terms",
            b."cvr_cohort_partial",
            b."package_low",
            b."package_high",
            b."package_basis",
            b."stock_pct",
            b."stock_kind",
            b."stock_lo",
            b."stock_hi",
            b."all_cash",
            b."all_cash_persistent",
            b."T1_T2" AS "formality_reading",
            b."formal_upgrade__T1_T2" AS "formal_upgrade_reading",
            b."price_obs_terms__T1_T2",
            b."price_obs_new__T1_T2",
            b."T0",
            b."T1",
            b."T1u",
            b."T2",
            b."T1_T2",
            b."T3",
            b."financing_persistent",
            b."conditions_fin_persist",
            b."T1_fin_persist",
            b."conditions",
            b."h1_financing",
            b."h2_diligence_2wk",
            b."h3_walkaway",
            b."due_diligence",
            b."financing",
            b."regulatory",
            b."antitrust",
            b."exclusivity",
            b."round_finality",
            b."returns_to_older_price",
            b."same_offer_as",
            b."same_offer_of",
            b."live_lo",
            b."live_hi",
            b."live_point",
            dp."initiation",
            dp."auction_status",
            dp."auction_met",
            dp."estimation_sample"
        FROM "bids" b
        LEFT JOIN "deal_processes" dp
          ON dp."deal" = b."deal" AND dp."process_id" = b."process_id"
        WHERE b."price_obs_terms__T1_T2" = 1;
        """
    )

    conn.execute(
        """
        CREATE VIEW "v_bidder_exits_c1" AS
        SELECT
            p."deal",
            p."process_id",
            p."process",
            p."round_id",
            p."round",
            p."event_id",
            p."row",
            p."when",
            p."sort_date",
            p."date_from",
            p."date_to",
            p."party_id",
            p."who",
            p."unit",
            p."type",
            p."event_type",
            p."event",
            p."change",
            p."inferred",
            p."exit_inferred",
            p."exit_actor",
            p."exit_source",
            p."inferred_basis",
            p."exit_reason",
            p."exit__inferred_as_dropout" AS "exit_coding",
            p."exit__inferred_as_dropout",
            p."exit__inferred_as_censoring",
            p."count_kind",
            p."count_lo",
            p."count_hi",
            p."count_point",
            p."delta_lo",
            p."delta_hi",
            p."delta_point",
            p."live_lo",
            p."live_hi",
            p."live_point",
            p."flag",
            p."note"
        FROM "participation" p
        WHERE p."exit_actor" = 'bidder';
        """
    )

    conn.execute(
        """
        CREATE VIEW "v_bidder_exits_c2" AS
        SELECT
            p."deal",
            p."process_id",
            p."process",
            p."round_id",
            p."round",
            p."event_id",
            p."row",
            p."when",
            p."sort_date",
            p."date_from",
            p."date_to",
            p."party_id",
            p."who",
            p."unit",
            p."type",
            p."event_type",
            p."event",
            p."change",
            p."inferred",
            p."exit_inferred",
            p."exit_actor",
            p."exit_source",
            p."inferred_basis",
            p."exit_reason",
            p."exit__inferred_as_censoring" AS "exit_coding",
            p."exit__inferred_as_censoring",
            p."exit__inferred_as_dropout",
            p."count_kind",
            p."count_lo",
            p."count_hi",
            p."count_point",
            p."delta_lo",
            p."delta_hi",
            p."delta_point",
            p."live_lo",
            p."live_hi",
            p."live_point",
            p."flag",
            p."note"
        FROM "participation" p
        WHERE p."exit_actor" = 'bidder';
        """
    )


def _insert_table_rows(
    conn: sqlite3.Connection,
    table_name: str,
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    if not rows:
        return
    quoted_cols = ", ".join(f'"{c}"' for c in columns)
    placeholders = ", ".join("?" for _ in columns)
    sql = f'INSERT INTO "{table_name}" ({quoted_cols}) VALUES ({placeholders});'
    payload = [
        tuple(_coerce_sql_value(table_name, c, row.get(c)) for c in columns)
        for row in rows
    ]
    conn.executemany(sql, payload)


def _write_csv_lf(
    path: Path,
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(columns),
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({c: derive.cell(row.get(c)) for c in columns})


def _export_parquet_files(
    out_dir: Path,
    parquet_tables: list[tuple[str, str, tuple[str, ...], list[dict[str, Any]]]],
    sqlite_path: Path,
) -> list[str]:
    """Export Parquet files using ``pyarrow`` (or ``duckdb`` fallback), lazy-imported only on demand."""
    try:
        import pyarrow as pa  # type: ignore[import-not-found]
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
    except ImportError:
        pa = None
        pq = None

    written: list[str] = []
    if pa is not None and pq is not None:
        for file_stem, sql_table_name, cols, rows in parquet_tables:
            fields = []
            arrays = []
            for col in cols:
                st = _col_sql_type(sql_table_name, col)
                if st == "INTEGER":
                    pa_type = pa.int64()
                elif st == "REAL":
                    pa_type = pa.float64()
                else:
                    pa_type = pa.string()
                fields.append(pa.field(col, pa_type))
                col_vals = [_coerce_sql_value(sql_table_name, col, r.get(col)) for r in rows]
                arrays.append(pa.array(col_vals, type=pa_type))
            table = pa.Table.from_arrays(arrays, schema=pa.schema(fields))
            pq_path = out_dir / f"{file_stem}.parquet"
            pq.write_table(table, pq_path)
            written.append(pq_path.name)
        return written

    try:
        import duckdb  # type: ignore[import-not-found]
    except ImportError as exc:
        raise StoreError(
            "Parquet export (--parquet) requires either 'pyarrow' or 'duckdb' to be installed."
        ) from exc

    con = duckdb.connect()
    try:
        escaped_db = sqlite_path.resolve().as_posix().replace("'", "''")
        con.execute(f"ATTACH '{escaped_db}' AS store_db (TYPE sqlite, READ_ONLY);")
        for file_stem, sql_table_name, _, _ in parquet_tables:
            pq_path = out_dir / f"{file_stem}.parquet"
            escaped_pq = pq_path.resolve().as_posix().replace("'", "''")
            if file_stem == "deal":
                # deal.parquet mirrors deal.csv (deal_processes enriched with deals metadata)
                extra_cols = [c for c in derive.DEAL_COLUMNS if c not in derive.PROCESS_COLUMNS]
                sel_parts = [f'dp."{c}"' for c in derive.PROCESS_COLUMNS] + [
                    f'd."{c}"' for c in extra_cols
                ]
                query = (
                    f'SELECT {", ".join(sel_parts)} '
                    f'FROM store_db."deal_processes" dp '
                    f'JOIN store_db."deals" d ON d."deal" = dp."deal"'
                )
            else:
                query = f'SELECT * FROM store_db."{sql_table_name}"'
            con.execute(f"COPY ({query}) TO '{escaped_pq}' (FORMAT PARQUET);")
            written.append(pq_path.name)
    finally:
        con.close()

    return written


def _code_identity() -> dict[str, Any]:
    commit: str | None = None
    try:
        res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0:
            commit = res.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        commit = None

    return {
        "git_commit": commit,
        "spec_sha256": _sha256_file(Path(spec.__file__).resolve()),
        "derive_sha256": _sha256_file(Path(derive.__file__).resolve()),
        "store_sha256": _sha256_file(Path(__file__).resolve()),
    }


def _filing_from_cell_record(rec: Mapping[str, Any]) -> tuple[str, str]:
    """Extract ``(filing_path, filing_sha256)`` from a sweep cell or receipt record."""
    f_path_str = ""
    f_sha = str(rec.get("filing_sha256") or "").strip()
    if rec.get("filing_path"):
        f_path_str = str(rec["filing_path"])
    elif rec.get("filing_dir") and rec.get("filing"):
        f_path_str = str(Path(str(rec["filing_dir"])) / str(rec["filing"]))
    elif rec.get("filing"):
        f_path_str = str(rec["filing"])
    if f_path_str and not f_sha:
        fp = Path(f_path_str)
        if fp.is_file():
            f_sha = _sha256_file(fp)
    return f_path_str, f_sha


def _resolve_filing_provenance(
    slug: str,
    jpath: Path,
    *,
    filing_map: Mapping[str, Path | str] | None = None,
    plan_index: Mapping[str, tuple[str, str]] | None = None,
    filings_roots: Iterable[Path] = (),
) -> tuple[str, str]:
    """Resolve ``(filing_path, filing_sha256)`` from explicit map, receipt, plan, or filing roots."""
    if filing_map and slug in filing_map:
        fp = Path(filing_map[slug])
        f_sha = _sha256_file(fp) if fp.is_file() else ""
        return str(fp), f_sha

    # Check sibling or parent cell receipt.json (e.g., runs/<cell>/extraction/<deal>.json -> runs/<cell>/receipt.json)
    for rec_path in (jpath.parent / "receipt.json", jpath.parent.parent / "receipt.json"):
        if rec_path.is_file():
            try:
                rec_doc = json.loads(rec_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rec_doc = None
            if isinstance(rec_doc, dict):
                cell = rec_doc.get("cell") if isinstance(rec_doc.get("cell"), dict) else rec_doc
                fp_str, f_sha = _filing_from_cell_record(cell)
                if not fp_str and not f_sha:
                    fp_str, f_sha = _filing_from_cell_record(rec_doc)
                if fp_str or f_sha:
                    return fp_str, f_sha

    # Check explicit plan.json or ancestor packet plan.json
    if plan_index and slug in plan_index:
        return plan_index[slug]
    for ancestor in (jpath.parent, jpath.parent.parent, *jpath.parents[2:5]):
        plan_candidate = ancestor / "plan.json"
        if plan_candidate.is_file():
            try:
                pdoc = json.loads(plan_candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(pdoc, dict):
                for cell in pdoc.get("cells") or ():
                    if isinstance(cell, dict) and str(cell.get("deal") or "") == slug:
                        fp_str, f_sha = _filing_from_cell_record(cell)
                        if fp_str or f_sha:
                            return fp_str, f_sha

    # Fallback: search optional filing roots for <root>/<slug>/*.htm* or <root>/<slug>_*.htm*
    for root in filings_roots:
        for pat in (f"{slug}/*.htm", f"{slug}/*.html", f"{slug}_*.htm", f"{slug}_*.html", f"{slug}.htm", f"{slug}.html"):
            matches = sorted(p for p in root.glob(pat) if p.is_file())
            if matches:
                return str(matches[0].resolve()), _sha256_file(matches[0])

    return "", ""


def _load_plan_filing_index(plan_path: Path | str | None) -> dict[str, tuple[str, str]]:
    if plan_path is None:
        return {}
    p = Path(plan_path)
    if not p.is_file():
        raise StoreError(f"Plan file does not exist: {p}")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StoreError(f"Failed to read plan file {p}: {exc}") from exc
    out: dict[str, tuple[str, str]] = {}
    if isinstance(doc, dict):
        for cell in doc.get("cells") or ():
            if not isinstance(cell, dict):
                continue
            slug = str(cell.get("deal") or "").strip()
            if not slug or slug in out:
                continue
            fp_str, f_sha = _filing_from_cell_record(cell)
            if fp_str or f_sha:
                out[slug] = (fp_str, f_sha)
    return out


def build_store(
    inputs: Iterable[Path | str] | Path | str,
    out_dir: Path | str,
    *,
    sqlite_path: Path | str | None = None,
    parquet: bool = False,
    filing_map: Mapping[str, Path | str] | None = None,
    plan_path: Path | str | None = None,
    filings_roots: Iterable[Path | str] = (),
) -> dict[str, Any]:
    """Compile 1..N ``ledger-json-v1`` deal files into ``deals.sqlite``, flat CSVs, and optional Parquet."""
    out_root = ensure_safe_output_path(out_dir, option="--out")
    db_path = (
        ensure_safe_output_path(sqlite_path, option="--sqlite")
        if sqlite_path is not None
        else ensure_safe_output_path(out_root / "deals.sqlite", option="--sqlite")
    )

    json_paths = resolve_deal_json_inputs(inputs)
    plan_index = _load_plan_filing_index(plan_path)
    resolved_filing_roots = [Path(r) for r in filings_roots if Path(r).is_dir()]

    # Derive all deals & enforce unique deal slugs
    derived_by_slug: dict[str, tuple[DerivedDeal, Path, str]] = {}
    for jpath in json_paths:
        src_sha = _sha256_file(jpath)
        try:
            derived = derive.derive_file(jpath)
        except derive.DeriveError as exc:
            msg = str(exc)
            raise derive.DeriveError(msg if str(jpath) in msg else f"{jpath}: {msg}") from exc
        if derived.slug in derived_by_slug:
            first_path = derived_by_slug[derived.slug][1]
            raise StoreError(
                f"Duplicate deal slug {derived.slug!r} across inputs: {first_path} and {jpath}"
            )
        derived_by_slug[derived.slug] = (derived, jpath, src_sha)

    ordered_slugs = sorted(derived_by_slug)
    generated_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    stacked: dict[str, list[dict[str, Any]]] = {name: [] for name in derive.TABLE_SCHEMAS}
    deal_csv_rows: list[dict[str, Any]] = []
    ingest_rows: list[dict[str, Any]] = []
    manifest_inputs: list[dict[str, Any]] = []

    for slug in ordered_slugs:
        d_obj, jpath, src_sha = derived_by_slug[slug]
        tables = d_obj.to_tables()
        for t_name, t_rows in tables.items():
            stacked[t_name].extend(t_rows)

        for pr_row in d_obj.processes:
            deal_csv_rows.append({**d_obj.deal, **pr_row})

        f_path_str, f_sha = _resolve_filing_provenance(
            slug,
            jpath,
            filing_map=filing_map,
            plan_index=plan_index,
            filings_roots=resolved_filing_roots,
        )

        auto_exits = int(d_obj.deal.get("auto_exit_count") or 0)
        ingest_rec = {
            "deal": slug,
            "source_path": str(jpath),
            "source_sha256": src_sha,
            "filing_path": f_path_str,
            "filing_sha256": f_sha,
            "schema_version": d_obj.schema_version,
            "derive_version": derive.DERIVE_VERSION,
            "ingested_at": generated_at,
            "process_count": len(d_obj.processes),
            "round_count": len(d_obj.rounds),
            "party_count": len(d_obj.parties),
            "event_count": len(d_obj.events),
            "bid_count": len(d_obj.bids),
            "other_scope_count": len(d_obj.other_scope),
            "participation_count": len(d_obj.participation),
            "deadline_count": len(d_obj.deadlines),
            "info_access_count": len(d_obj.info_access),
            "question_count": len(d_obj.questions),
            "audit_flag_count": len(d_obj.audit_flags),
            "auto_exit_count": auto_exits,
        }
        ingest_rows.append(ingest_rec)
        manifest_inputs.append({
            "deal": slug,
            "path": str(jpath),
            "sha256": src_sha,
            "filing_path": f_path_str,
            "filing_sha256": f_sha,
            "schema_version": d_obj.schema_version,
            "row_counts": {
                "processes": len(d_obj.processes),
                "parties": len(d_obj.parties),
                "rounds": len(d_obj.rounds),
                "deadlines": len(d_obj.deadlines),
                "bids": len(d_obj.bids),
                "other_scope": len(d_obj.other_scope),
                "participation": len(d_obj.participation),
                "info_access": len(d_obj.info_access),
                "events": len(d_obj.events),
                "questions": len(d_obj.questions),
                "audit_flags": len(d_obj.audit_flags),
            },
        })

    out_root.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        with conn:
            _create_sqlite_schema(conn)
            _insert_table_rows(conn, "deals", derive.DEAL_COLUMNS, stacked["deals"])
            for t_name, cols in derive.TABLE_SCHEMAS.items():
                if t_name == "deals":
                    continue
                _insert_table_rows(conn, t_name, cols, stacked[t_name])
            _insert_table_rows(conn, "ingest_manifest", INGEST_MANIFEST_COLUMNS, ingest_rows)
    finally:
        conn.close()

    # Write canonical flat CSV exports (strict LF newlines)
    csv_source_map: dict[str, list[dict[str, Any]]] = {
        "deal.csv": deal_csv_rows,
        "parties.csv": stacked["parties"],
        "rounds.csv": stacked["rounds"],
        "deadlines.csv": stacked["deadlines"],
        "bids.csv": stacked["bids"],
        "other_scope.csv": stacked["other_scope"],
        "participation.csv": stacked["participation"],
        "info_access.csv": stacked["info_access"],
        "questions.csv": stacked["questions"],
        "audit_flags.csv": stacked["audit_flags"],
    }
    outputs_counts: dict[str, int] = {}
    output_hashes: dict[str, str] = {}
    for csv_name, cols in CSV_EXPORTS:
        csv_path = out_root / csv_name
        rows_for_csv = csv_source_map[csv_name]
        _write_csv_lf(csv_path, cols, rows_for_csv)
        outputs_counts[csv_name] = len(rows_for_csv)
        output_hashes[csv_name] = _sha256_file(csv_path)

    parquet_files: list[str] = []
    if parquet:
        parquet_specs: list[tuple[str, str, tuple[str, ...], list[dict[str, Any]]]] = [
            ("deal", "deal_processes", DEAL_CSV_COLUMNS, deal_csv_rows),
            ("deals", "deals", derive.DEAL_COLUMNS, stacked["deals"]),
            ("parties", "parties", derive.PARTY_COLUMNS, stacked["parties"]),
            ("rounds", "rounds", derive.ROUND_COLUMNS, stacked["rounds"]),
            ("deadlines", "deadlines", derive.DEADLINE_COLUMNS, stacked["deadlines"]),
            ("bids", "bids", derive.BID_COLUMNS, stacked["bids"]),
            ("other_scope", "other_scope", derive.OTHER_SCOPE_COLUMNS, stacked["other_scope"]),
            ("participation", "participation", derive.PARTICIPATION_COLUMNS, stacked["participation"]),
            ("info_access", "info_access", derive.INFO_ACCESS_COLUMNS, stacked["info_access"]),
            ("events", "events", derive.EVENT_COLUMNS, stacked["events"]),
            ("questions", "questions", derive.QUESTION_COLUMNS, stacked["questions"]),
            ("audit_flags", "audit_flags", derive.AUDIT_FLAG_COLUMNS, stacked["audit_flags"]),
        ]
        parquet_files = _export_parquet_files(out_root, parquet_specs, db_path)
        for pq_name in parquet_files:
            output_hashes[pq_name] = _sha256_file(out_root / pq_name)

    sqlite_sha = _sha256_file(db_path)

    manifest: dict[str, Any] = {
        "tool": "ledger/store.py",
        "tool_version": derive.TOOL_VERSION,
        "store_version": STORE_VERSION,
        "schema_version": spec.SCHEMA_VERSION,
        "ledger_schema": spec.SCHEMA_VERSION,
        "derive_version": derive.DERIVE_VERSION,
        "code": _code_identity(),
        "generated_at": generated_at,
        **({"deal": ordered_slugs[0]} if len(ordered_slugs) == 1 else {}),
        "deals": ordered_slugs,
        "deal_count": len(ordered_slugs),
        "sqlite_path": str(db_path),
        "sqlite_sha256": sqlite_sha,
        "views": list(ESTIMATION_VIEWS),
        "parquet_exported": bool(parquet),
        "parquet_files": parquet_files,
        "readings": dict(derive.READINGS_MANIFEST),
        "switches": derive.SWITCHES,
        "inputs": manifest_inputs,
        "sqlite_tables": {
            **{t_name: len(stacked[t_name]) for t_name in derive.TABLE_SCHEMAS},
            "ingest_manifest": len(ingest_rows),
        },
        "outputs": outputs_counts,
        "output_sha256": output_hashes,
    }

    manifest_path = out_root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, default=derive.cell) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest
