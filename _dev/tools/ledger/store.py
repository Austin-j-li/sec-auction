"""Layer 3 Multi-Deal Analysis Store (``deals.sqlite`` + CSV).

Compiles 1 to 389+ ``ledger-json-v2`` deal files via ``ledger.validate`` and
``ledger.derive.derive_deal`` into:
1. A relational ``deals.sqlite`` database (stdlib ``sqlite3``, ``PRAGMA foreign_keys = ON``,
   standard ``TEXT``/``INTEGER``/``REAL`` affinities for zero-friction DuckDB
   ``ATTACH 'deals.sqlite' (TYPE sqlite)``) with all 13 canonical tables, indexes,
   and 4 prebuilt SQL estimation views.
2. Canonical flat CSV tables in ``out_dir`` (strict LF ``\\n`` line endings) compatible
   with ``compare_alex.py``, plus ``manifest.json`` (including deduplicated ``blocked_deals``
   for any deal rejected by mechanical validation or ``block.*`` hard-block flags).
"""

from __future__ import annotations

import csv
import datetime as dt
import glob as glob_mod
import hashlib
import json
import sqlite3
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import models
from . import bids, derive, participation, spec, tables, validate
from .derive import DerivedDeal
from .normalize import normalize
from .spec import REPO_ROOT, ensure_safe_output_path


STORE_VERSION = "ledger-store-v2"
PLAN_VERSION = "sweep-plan-v4"

ESTIMATION_VIEWS: tuple[str, ...] = (
    "v_estimation_bids_t1",
    "v_estimation_bids_t1_t2",
    "v_bidder_exits_c1",
    "v_bidder_exits_c2",
)

# Non-ledger JSON filenames skipped automatically when scanning a directory.
_NON_LEDGER_JSON_NAMES: frozenset[str] = frozenset({
    "catalog.json",
    "check.json",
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

# deal.csv combines per-process rows with deal-level summary columns.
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
    "cell_id",
    "instruction_sha256",
    "schema_sha256",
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
    "admitted_lo",
    "admitted_hi",
    "docs_only_remaining",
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
    *(f"{prefix}__{r}" for prefix in ("formal_upgrade", "price_obs_new", "price_obs_terms") for r in spec.FORMALITY_READINGS),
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

    found: set[Path] = set()

    def include(path: Path) -> None:
        if path.is_symlink():
            raise StoreError(f"Use the original ledger so its job records can be verified: {path}")
        found.add(path.resolve())

    for item in raw_items:
        item_str = str(item)
        if _has_glob_magic(item_str):
            matches = [Path(m) for m in glob_mod.glob(item_str, recursive=True)]
            for m in matches:
                if m.is_file() and m.suffix.lower() == ".json" and not _is_pre_repair_json(m):
                    if m.name not in _NON_LEDGER_JSON_NAMES:
                        include(m)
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
                    include(child)
        elif p.is_file():
            if _is_pre_repair_json(p):
                continue
            include(p)
        else:
            raise StoreError(f"Unsupported input path: {p}")

    resolved_list = sorted(found, key=lambda x: (x.stem.casefold(), x.as_posix()))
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

    # Preserve the established estimation column positions. Append new audit fields.
    identity = """deal process_id process round_id round event_id row when sort_date date_from date_to
                  party_id who unit type event_type event"""

    def projection(alias, columns, order, expressions):
        names = dict.fromkeys((identity + " " + order).split() + list(columns))
        return ", ".join(f'{expressions[name]} AS "{name}"' if name in expressions else f'{alias}."{name}"'
                         for name in names)

    process = {k: f"dp.{k}" for k in ("initiation", "auction_status", "auction_met", "estimation_sample")}
    for reading in ("T1", "T1_T2"):
        fields = projection("b", derive.BID_COLUMNS, f"""
            count count_lo count_hi price_low price_high price_point upfront_price_kind
            cvr_earnout cvr_unquantified cvr_value cvr_terms cvr_cohort_partial package_low package_high package_basis
            stock_pct stock_kind stock_lo stock_hi all_cash all_cash_persistent formality_reading formal_upgrade_reading
            price_obs_terms__{reading} price_obs_new__{reading} T0 T1 T1u T2 T1_T2 T3
            financing_persistent conditions_fin_persist T1_fin_persist conditions h1_financing h2_diligence_2wk
            h3_walkaway due_diligence financing regulatory antitrust exclusivity round_finality returns_to_older_price
            same_offer_as same_offer_of live_lo live_hi live_point initiation auction_status auction_met estimation_sample
        """, {**process, "formality_reading": f"b.{reading}", "formal_upgrade_reading": f"b.formal_upgrade__{reading}"})
        conn.execute(f"""
            CREATE VIEW v_estimation_bids_{reading.lower()} AS
            SELECT {fields}, dp.process_outcome, e.from_cohorts, e.named_ids, e.also_pages
            FROM bids b JOIN deal_processes dp USING (deal, process_id)
            JOIN events e ON e.deal = b.deal AND e.event_id = b.event_id
            WHERE dp.estimation_sample = 1 AND b.price_obs_terms__{reading} = 1
        """)
    for name, treatment, other in (("c1", "dropout", "censoring"), ("c2", "censoring", "dropout")):
        fields = projection("p", derive.PARTICIPATION_COLUMNS, f"""
            change inferred exit_inferred exit_actor exit_source inferred_basis exit_reason exit_coding
            exit__inferred_as_{treatment} exit__inferred_as_{other} count_kind count_lo count_hi count_point
            delta_lo delta_hi delta_point live_lo live_hi live_point flag note
        """, {"exit_coding": f"p.exit__inferred_as_{treatment}"})
        conn.execute(f"""
            CREATE VIEW v_bidder_exits_{name} AS
            SELECT {fields}, {", ".join(process.values())}, dp.process_outcome,
                   e.from_cohorts, e.named_ids, e.quote, e.page, e.also_pages
            FROM participation p JOIN deal_processes dp USING (deal, process_id)
            JOIN events e ON e.deal = p.deal AND e.event_id = p.event_id
            WHERE dp.estimation_sample = 1 AND p.exit_actor = 'bidder'
        """)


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

    ledger_dir = Path(__file__).resolve().parent
    return {
        "git_commit": commit,
        "models_sha256": _sha256_file(Path(models.__file__).resolve()),
        "spec_sha256": _sha256_file(Path(spec.__file__).resolve()),
        "deadlines_sha256": _sha256_file(ledger_dir / "deadlines.py"),
        "normalize_sha256": _sha256_file(ledger_dir / "normalize.py"),
        "validate_sha256": _sha256_file(Path(validate.__file__).resolve()),
        "participation_sha256": _sha256_file(Path(participation.__file__).resolve()),
        "bids_sha256": _sha256_file(Path(bids.__file__).resolve()),
        "tables_sha256": _sha256_file(Path(tables.__file__).resolve()),
        "derive_sha256": _sha256_file(Path(derive.__file__).resolve()),
        "store_sha256": _sha256_file(Path(__file__).resolve()),
    }


def evidence_hashes(folder: Path, *, repaired: bool) -> dict[str, str]:
    """Bind both passes to the files retained after the run directory goes away."""
    hashes = {}
    for prefix in ("", "pass1/") if repaired else ("",):
        for name in ("metadata.json", "command.json", "prompt.txt", "status.json", "validation.json", "events.jsonl.gz"):
            path = folder / (prefix + name)
            if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise StoreError(f"Missing run evidence: {prefix}{name}")
            hashes[prefix + name] = _sha256_file(path)
        meta = _read_object(folder / prefix / "metadata.json")
        status = _read_object(folder / prefix / "status.json")
        if hashes[prefix + "prompt.txt"] != meta.get("prompt_sha256"):
            raise StoreError(f"The recorded prompt differs from the assignment: {prefix}prompt.txt")
        if not models.served_model_matches(meta.get("provider"), meta.get("model"), meta.get("effort"), status.get("provider")):
            raise StoreError(f"The served model differs from the assignment: {prefix}status.json")
    return hashes


def receipt_issues(
    receipt: Mapping[str, Any], cell: Mapping[str, Any], json_sha256: str | None,
    *, folder: Path,
) -> list[str]:
    """One decision for the sweep summary and the research store."""
    issues: list[str] = []
    if receipt.get("cell") != cell:
        issues.append("receipt.cell")
    if receipt.get("state") != "completed" or receipt.get("failure_reason"):
        issues.append("receipt.incomplete")
    for key in ("mismatches", "network_commands", "web_or_delegation"):
        if receipt.get(key) != []:
            issues.append(f"receipt.{key}")
    if not json_sha256 or receipt.get("json_sha256") != json_sha256:
        issues.append("receipt.json_sha256")
    if receipt.get("ledger_schema") != spec.SCHEMA_VERSION:
        issues.append("receipt.ledger_schema")
    archived = (cell.get("schema_sha256") == spec.ARCHIVED_SCHEMA_SHA256
                and cell.get("instruction_sha256") == spec.ARCHIVED_GUIDE_SHA256)
    schema_sha = spec.ARCHIVED_SCHEMA_SHA256 if archived else spec.schema_sha256()
    for key, expected in (
        ("schema_version", spec.SCHEMA_VERSION), ("schema_sha256", schema_sha),
        ("instruction_version", spec.INSTRUCTION_VERSION), ("instruction_sha256", cell.get("instruction_sha256")),
        ("filing_sha256", cell.get("filing_sha256")),
    ):
        if not expected or cell.get(key) != expected or receipt.get(key) != expected:
            issues.append(f"receipt.{key}")
    if not spec.parse_iso_date(cell.get("date_filed")) or receipt.get("date_filed") != cell.get("date_filed"):
        issues.append("receipt.date_filed")
    check = receipt.get("check_summary")
    checker = "ledger.validate.v2.2" if archived else validate.CHECKER_VERSION
    if (receipt.get("checker_version") != checker or not isinstance(check, dict)
            or check.get("ok") is not True or check.get("errors") != 0 or check.get("mechanical_errors") != 0):
        issues.append("receipt.validation")
    quotes = receipt.get("quote_stats")
    if (not isinstance(quotes, dict) or quotes.get("checked") is not True or not quotes.get("total_events")
            or quotes.get("matched") != quotes.get("total_events") or quotes.get("unmatched") != 0):
        issues.append("receipt.quotes")
    repair = receipt.get("repair")
    if (not isinstance(repair, dict) or repair.get("fallback_to_pass1") is not False
            or type(repair.get("attempted")) is not bool
            or repair.get("attempted") is not repair.get("repaired")
            or repair.get("final_mechanical_errors") != 0
            or repair.get("repair_failure_reason")
            or (not repair["attempted"] and (repair.get("repair_depth") != 0 or repair.get("repair_state") is not None))
            or (repair.get("attempted") and (repair.get("repair_state") != "completed"
                or not repair.get("pre_repair_sha256") or repair.get("repair_depth") != 1))):
        issues.append("receipt.repair")
    if not issues:
        try:
            if evidence_hashes(folder, repaired=repair["attempted"]) != receipt.get("evidence_sha256"):
                issues.append("receipt.evidence_changed")
            passes = [(folder, "repair" if repair["attempted"] else "extract", json_sha256)]
            if repair["attempted"]:
                backup = folder / f"{cell['deal']}.pre_repair.json"
                if backup.is_symlink() or not backup.is_file() or _sha256_file(backup) != repair["pre_repair_sha256"]:
                    issues.append("receipt.repair_source")
                passes.append((folder / "pass1", "extract", repair["pre_repair_sha256"]))
            for directory, mode, digest in passes:
                status = _read_object(directory / "status.json")
                metadata = _read_object(directory / "metadata.json")
                output = _read_object(directory / "validation.json")
                if (status.get("state") != "completed" or status.get("failure_reason")
                        or status.get("exit_code") != 0 or status.get("json_valid") is not True):
                    issues.append(f"{mode}.incomplete")
                if (metadata.get("mode") != mode or metadata.get("filing_name") != cell.get("filing")
                        or any(metadata.get(key) != cell.get(key) for key in (
                            "deal", "provider", "model", "effort", "service_tier", "filing_sha256", "date_filed",
                            "schema_version", "schema_sha256", "instruction_version", "instruction_sha256",
                        ))):
                    issues.append(f"{mode}.assignment")
                if output.get("sha256") != digest:
                    issues.append(f"{mode}.output")
                if mode == "repair" and metadata.get("repaired_from_sha256") != repair["pre_repair_sha256"]:
                    issues.append("repair.input")
        except StoreError as exc:
            issues.append(str(exc))
        except OSError:
            issues.append("receipt.missing_evidence")
    return issues


def _read_object(path: Path) -> dict[str, Any]:
    try:
        result = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise StoreError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(result, dict):
        raise StoreError(f"Expected an object in {path}")
    return result


def planned_cells(plan: dict[str, Any], *, replay: bool = False) -> dict[str, dict[str, Any]]:
    """Dispatch requires the current schema. Replay additionally accepts a verified prior release."""
    records = plan.get("cells")
    archived = replay and plan.get("schema_sha256") == spec.ARCHIVED_SCHEMA_SHA256
    if (plan.get("plan_version") != PLAN_VERSION or not isinstance(records, list) or not records
            or plan.get("schema_version") != spec.SCHEMA_VERSION
            or (not archived and plan.get("schema_sha256") != spec.schema_sha256())
            or plan.get("instruction_version") != spec.INSTRUCTION_VERSION):
        raise StoreError("The plan does not match the current ledger and guide. Prepare a new plan.")
    try:
        arms = {arm["arm_id"]: arm for arm in plan["arms"]}
        requests = {(deal, arm, n) for deal in plan["deals"] for arm in arms
                    for n in range(1, plan["replicates"] + 1)}
    except (KeyError, TypeError) as exc:
        raise StoreError("Invalid arms, deals or replicates in the plan.") from exc
    if not requests or len(arms) != len(plan["arms"]):
        raise StoreError("Empty or duplicate sweep requests.")
    cells = {}
    for cell in records:
        if not isinstance(cell, dict) or not cell.get("id") or cell["id"] in cells or not cell.get("deal"):
            raise StoreError("The plan has an invalid or duplicate cell.")
        key = (cell["deal"], cell.get("arm_id"), cell.get("replicate"))
        if key not in requests:
            raise StoreError(f"Unexpected or duplicate planned job {cell['id']}.")
        requests.remove(key)
        guide = (plan.get("instructions") or {}).get(cell.get("arm_id"))
        if (not isinstance(guide, dict) or not cell.get("filing") or not cell.get("filing_sha256")
                or not spec.parse_iso_date(cell.get("date_filed"))
                or any(cell.get(k) != v for k, v in arms[cell["arm_id"]].items())
                or cell.get("output_format") != "json" or not cell.get("needs_schema_file")
                or not cell.get("instruction_sha256")
                or (archived and cell["instruction_sha256"] != spec.ARCHIVED_GUIDE_SHA256)
                or any(guide.get(k) != cell.get(f"instruction_{k}") for k in ("sha256", "path", "name"))
                or any(plan.get(k) != cell.get(k) for k in (
                    "schema_path", "schema_sha256", "schema_version", "instruction_version",
                ))):
            raise StoreError("The assignment differs from the plan.")
        cells[cell["id"]] = cell
    if requests:
        raise StoreError(f"The plan omits {len(requests)} requested jobs.")
    return cells


def replay_plan(path: Path) -> dict[str, dict[str, Any]]:
    plan = _read_object(path)
    if plan.get("schema_sha256") == spec.ARCHIVED_SCHEMA_SHA256:
        schema = path.with_name("schema.json")
        if not schema.is_file() or _sha256_file(schema) != spec.ARCHIVED_SCHEMA_SHA256:
            raise StoreError("The original schema is missing or differs from the archived assignment.")
    return planned_cells(plan, replay=True)


def _filing_candidates(root: Path, slug: str) -> list[Path]:
    """Prefer the assigned filename or SEC document over directory conventions."""
    root = root.resolve()
    manifest = root / "MANIFEST.csv"
    if manifest.is_file():
        with manifest.open(encoding="utf-8-sig", newline="") as handle:
            records = [r for r in csv.DictReader(handle) if r.get("deal") == slug]
        if len(records) > 1:
            raise StoreError(f"Multiple manifest entries for {slug}.")
        if records:
            names = [records[0].get(key) for key in ("file", "document")]
            found = [directory / name for directory in (root, root / slug)
                     for name in names if name and (directory / name).is_file()]
            if any(not path.resolve().is_relative_to(root) for path in found):
                raise StoreError(f"Manifest path for {slug} is outside the filing directory.")
            if found:
                return found
    return [
        path for directory in (root, root / slug) if directory.is_dir()
        for path in directory.iterdir() if path.suffix.lower() in {".htm", ".html", ".txt"}
        and (directory != root or path.stem == slug or path.stem.startswith(slug + "_"))
    ]


def _assigned_filing(
    slug: str, jpath: Path, digest: str, *,
    filing_map: Mapping[str, Path | str] | None,
    roots: list[Path], plan: dict[str, dict[str, Any]] | None,
    plan_cache: dict[Path, dict[str, dict[str, Any]]],
) -> tuple[Path, str, dict[str, Any]]:
    """A standalone ledger needs fresh filing checks. A job must also prove success."""
    if not spec.SLUG_RE.fullmatch(slug) or jpath.stem != slug:
        raise StoreError("Use the assigned <deal>.json filename and matching deal slug.")
    folder = jpath.parent.parent if jpath.parent.name == "extraction" else jpath.parent
    receipt_path = folder / "receipt.json"
    cell: dict[str, Any] = {}
    nearby = folder.parent.parent / "plan.json"
    is_job = (folder.parent.name == "runs" and (nearby.is_file() or jpath.parent.name == "extraction")) or any(
        (folder / name).exists() for name in ("metadata.json", "launch.json", "status.json", "receipt.json")
    )
    if is_job or plan is not None:
        receipt = _read_object(receipt_path)
        if plan is None:
            if nearby not in plan_cache:
                plan_cache[nearby] = replay_plan(nearby)
            plan = plan_cache[nearby]
        cell = plan.get(folder.name, {})
        if not cell or cell.get("deal") != slug:
            raise StoreError("No matching assignment in the plan.")
        issues = receipt_issues(receipt, cell, digest, folder=folder)
        if issues:
            raise StoreError(", ".join(issues))
    if filing_map and slug in filing_map:
        filing = Path(filing_map[slug])
    else:
        candidates = []
        if cell:
            candidates.append(Path(cell.get("filing_dir") or REPO_ROOT / "raw_filing") / cell["filing"])
        for root in roots:
            candidates.extend(_filing_candidates(root, slug))
        matches = {fp.resolve() for fp in candidates if fp.is_file() and (
            not cell or _sha256_file(fp) == cell["filing_sha256"]
        )}
        if len(matches) > 1 and len({_sha256_file(fp) for fp in matches}) == 1:
            matches = {min(matches)}
        if len(matches) != 1:
            raise StoreError(f"Expected one assigned SEC filing for {slug}, found {len(matches)}.")
        filing = matches.pop()
    sha = _sha256_file(filing)
    if cell and sha != cell["filing_sha256"]:
        raise StoreError("The assigned filing differs from the plan.")
    try:
        assigned = validate.assigned_filing_date(filing, cell.get("date_filed"), deal=slug, sha256=sha)
    except (ValueError, csv.Error) as exc:
        raise StoreError(str(exc)) from exc
    if cell and assigned != cell.get("date_filed"):
        raise StoreError("The SEC filing date differs from the plan.")
    return filing.resolve(), sha, cell


def build_store(
    inputs: Iterable[Path | str] | Path | str,
    out_dir: Path | str,
    *,
    sqlite_path: Path | str | None = None,
    filing_map: Mapping[str, Path | str] | None = None,
    plan_path: Path | str | None = None,
    filings_roots: Iterable[Path | str] = (),
) -> dict[str, Any]:
    """Compile 1..N ``ledger-json-v2`` deal files into ``deals.sqlite`` and flat CSVs.

    Every input is validated via ``validate.validate_ledger`` before derivation.
    Schema-invalid deals, derivation failures, and any deal carrying one or more
    ``block.*`` hard-block audit flags are excluded from SQLite and CSV tables and
    recorded once (deduplicated by slug) under ``manifest["blocked_deals"]``.
    """
    out_root = ensure_safe_output_path(out_dir, option="--out")
    db_path = (
        ensure_safe_output_path(sqlite_path, option="--sqlite")
        if sqlite_path is not None
        else ensure_safe_output_path(out_root / "deals.sqlite", option="--sqlite")
    )

    json_paths = resolve_deal_json_inputs(inputs)
    plan = replay_plan(Path(plan_path)) if plan_path else None
    plan_cache: dict[Path, dict[str, dict[str, Any]]] = {}
    roots = [Path(root) for root in filings_roots] or [REPO_ROOT / "raw_filing"]
    seen: dict[str, Path] = {}
    derived_by_slug: dict[str, tuple[DerivedDeal, Path, str]] = {}
    provenance: dict[str, dict[str, str]] = {}
    blocked_by_slug: dict[str, dict[str, Any]] = {}

    for jpath in json_paths:
        slug = jpath.stem
        if slug in seen:
            raise StoreError(f"Duplicate deal {slug!r}: {seen[slug]} and {jpath}")
        seen[slug] = jpath
        raw = jpath.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        reason = "validation_error"
        flags: list[dict[str, Any]] = []
        try:
            doc = normalize(json.loads(raw))
            if not isinstance(doc, dict) or doc.get("schema_version") != spec.SCHEMA_VERSION:
                raise ValueError(f"Expected {spec.SCHEMA_VERSION}. Review historical ledgers separately.")
            if isinstance(doc.get("deal"), dict) and doc["deal"].get("slug", slug) != slug:
                raise ValueError("The ledger slug differs from the assigned filename.")
            filing, filing_sha, assignment = _assigned_filing(
                slug, jpath, digest, filing_map=filing_map, roots=roots, plan=plan, plan_cache=plan_cache,
            )
            report = validate.validate_ledger(doc, filing_path=filing, input_path=jpath,
                                              date_filed=assignment.get("date_filed"))
            if not report.ok:
                flags = [issue.to_dict() for issue in report.mechanical_errors]
            elif not report.quote_stats.checked or not report.quote_stats.total_events or report.quote_stats.unmatched:
                flags = [{"code": "filing.unverified", "message": "The filing did not verify every event quote."}]
            else:
                result = derive.derive_deal(doc, slug=slug, source_path=str(jpath))
                if result.blockers:
                    reason, flags = "hard_block", result.blockers
                else:
                    derived_by_slug[slug] = (result, jpath, digest)
                    provenance[slug] = {
                        "filing_path": str(filing), "filing_sha256": filing_sha,
                        "cell_id": assignment.get("id", ""), "instruction_sha256": assignment.get("instruction_sha256", ""),
                        "schema_version": result.schema_version,
                        "schema_sha256": assignment.get("schema_sha256", spec.schema_sha256()),
                    }
                    continue
        except (OSError, StoreError) as exc:
            reason = "unverified_source"
            flags = [{"code": "source.unverified", "message": str(exc)}]
        except derive.DeriveError as exc:
            reason = "derive_error"
            flags = [{"code": "derive.error", "message": str(exc)}]
        except ValueError as exc:
            flags = [{"code": "json.invalid", "message": str(exc)}]
        blocked_by_slug[slug] = {
            "slug": slug, "deal": slug, "path": str(jpath), "sha256": digest,
            "reason": reason, "codes": sorted({flag["code"] for flag in flags}), "flags": flags,
        }

    if plan is not None:
        for missing in {cell["deal"] for cell in plan.values()} - seen.keys():
            blocked_by_slug[missing] = {
                "slug": missing, "deal": missing, "reason": "missing_planned_deal",
                "codes": ["plan.missing"], "flags": [{"code": "plan.missing", "message": "No ledger supplied for this planned deal."}],
            }
    ordered_slugs = sorted(derived_by_slug)
    blocked_deals = [blocked_by_slug[s] for s in sorted(blocked_by_slug)]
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

        auto_exits = int(d_obj.deal.get("auto_exit_count") or 0)
        ingest_rec = {
            "deal": slug,
            "source_path": str(jpath),
            "source_sha256": src_sha,
            **provenance[slug],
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
            **provenance[slug],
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
    outputs = [(out_root / name).resolve() for name in [*csv_source_map, "manifest.json"]]
    if db_path.resolve() in {*json_paths, *outputs} or set(outputs).intersection(json_paths):
        raise StoreError("The SQLite path must be separate from the inputs and other outputs.")
    with (tempfile.TemporaryDirectory(dir=db_path.parent) as db_stage,
          tempfile.TemporaryDirectory(dir=out_root) as csv_stage):
        staged_db, staged = Path(db_stage) / "deals.sqlite", Path(csv_stage)
        conn = sqlite3.connect(staged_db)
        try:
            with conn:
                _create_sqlite_schema(conn)
                for t_name, cols in derive.TABLE_SCHEMAS.items():
                    _insert_table_rows(conn, t_name, cols, stacked[t_name])
                _insert_table_rows(conn, "ingest_manifest", INGEST_MANIFEST_COLUMNS, ingest_rows)
        finally:
            conn.close()

        outputs_counts: dict[str, int] = {}
        output_hashes: dict[str, str] = {}
        for csv_name, cols in CSV_EXPORTS:
            csv_path = staged / csv_name
            rows_for_csv = csv_source_map[csv_name]
            _write_csv_lf(csv_path, cols, rows_for_csv)
            outputs_counts[csv_name] = len(rows_for_csv)
            output_hashes[csv_name] = _sha256_file(csv_path)

        sqlite_sha = _sha256_file(staged_db)

        manifest: dict[str, Any] = {
            "tool": "ledger/store.py",
            "tool_version": derive.TOOL_VERSION,
            "store_version": STORE_VERSION,
            "status": "partial" if blocked_deals else "complete",
            "schema_sha256": spec.schema_sha256(),
            "schema_version": spec.SCHEMA_VERSION,
            "ledger_schema": spec.SCHEMA_VERSION,
            "derive_version": derive.DERIVE_VERSION,
            "checker_version": validate.CHECKER_VERSION,
            "code": _code_identity(),
            "generated_at": generated_at,
            **({"deal": ordered_slugs[0]} if len(ordered_slugs) == 1 else {}),
            "deals": ordered_slugs,
            "deal_count": len(ordered_slugs),
            "blocked_deals": blocked_deals,
            "blocked_deal_count": len(blocked_deals),
            "sqlite_path": str(db_path),
            "sqlite_sha256": sqlite_sha,
            "views": list(ESTIMATION_VIEWS),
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

        manifest_path = staged / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, default=derive.cell) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        staged_db.replace(db_path)
        for name, _ in CSV_EXPORTS:
            (staged / name).replace(out_root / name)
        manifest_path.replace(out_root / "manifest.json")
    return manifest
