#!/usr/bin/env python3
"""Unified deal-ledger pipeline CLI (``validate`` | ``project`` | ``build-store``).

Enforces ``FORBIDDEN_OUT`` repository write guards before touching disk so CLI runs
can never write into ``extraction/``, ``raw_filing/``, ``ref/``, or overwrite root
``SEC_Deal_Ledger_Extraction_Instruction.md``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from ledger import derive, project, store, validate  # noqa: E402
from ledger.spec import (  # noqa: E402
    FORBIDDEN_OUT,
    UnsafeOutputPathError,
    ensure_safe_output_path,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ledger/cli.py",
        description="Deal-ledger pipeline CLI (validate, project, build-store).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. validate
    p_val = sub.add_parser(
        "validate",
        help="Validate a Layer 1 ledger-json-v2 file and optionally verify verbatim filing quotes.",
    )
    p_val.add_argument("--input", required=True, type=Path, help="Input <deal>.json path")
    p_val.add_argument("--filing", type=Path, default=None, help="Optional SEC filing HTML path")
    p_val.add_argument("--date-filed", help="SEC date for an undated assignment, checked against any source metadata")
    p_val.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional directory to write validation_report.json and mechanical_errors.json",
    )
    p_val.add_argument("--report", type=Path, default=None, help="Optional validation_report.json path")
    p_val.add_argument(
        "--mechanical-errors",
        type=Path,
        default=None,
        help="Optional mechanical_errors.json path",
    )

    # 2. project
    p_proj = sub.add_parser(
        "project",
        help="Project a Layer 1 <deal>.json into a clean read-only audit .xlsx workbook.",
    )
    p_proj.add_argument("--input", required=True, type=Path, help="Input <deal>.json path")
    p_proj.add_argument("--xlsx", type=Path, default=None, help="Output <deal>.xlsx path")
    p_proj.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional output directory when --xlsx is omitted",
    )
    p_proj.add_argument("--slug", default=None, help="Optional deal slug override")

    # 3. build-store
    p_store = sub.add_parser(
        "build-store",
        help="Compile 1..N deal JSON files into Layer 3 deals.sqlite and flat CSVs.",
    )
    p_store.add_argument(
        "--inputs",
        required=True,
        nargs="+",
        help="One or more <deal>.json paths, directories, or glob patterns",
    )
    p_store.add_argument("--out", required=True, type=Path, help="Output directory for CSVs and manifest.json")
    p_store.add_argument(
        "--sqlite",
        type=Path,
        default=None,
        help="Optional SQLite output path (default: <out>/deals.sqlite)",
    )
    p_store.add_argument(
        "--plan",
        type=Path,
        default=None,
        help="Require a completed receipt and assigned filing per input. Report any missing deals from this plan.",
    )
    p_store.add_argument(
        "--filings-root",
        dest="filings_roots",
        action="append",
        type=Path,
        default=[],
        help="SEC filings root for source verification (repeatable, default raw_filing)",
    )

    return parser


def _cmd_validate(args: argparse.Namespace) -> int:
    if args.out is not None:
        ensure_safe_output_path(args.out, option="--out")
    if args.report is not None:
        ensure_safe_output_path(args.report, option="--report")
    if args.mechanical_errors is not None:
        ensure_safe_output_path(args.mechanical_errors, option="--mechanical-errors")

    report = validate.validate_file(
        args.input,
        filing_path=args.filing,
        date_filed=args.date_filed,
        out_dir=args.out,
        report_path=args.report,
        mechanical_errors_path=args.mechanical_errors,
    )
    qs = report.quote_stats
    quote_msg = (
        f", quotes={qs.matched}/{qs.total_events}"
        if qs.checked
        else ", quotes=unchecked"
    )
    print(
        f"validate [{report.status}]: {report.error_count} mechanical error(s), "
        f"{report.warning_count} semantic warning(s){quote_msg}"
    )
    if not report.ok:
        for issue in report.mechanical_errors[:20]:
            print(f"  ERROR [{issue.code}] {issue.path}: {issue.message}", file=sys.stderr)
        return 2 if report.fatal else 1
    return 0


def _cmd_project(args: argparse.Namespace) -> int:
    if args.out is not None:
        ensure_safe_output_path(args.out, option="--out")
    if args.xlsx is not None:
        ensure_safe_output_path(args.xlsx, option="--xlsx")

    derived = derive.derive_file(args.input, slug=args.slug)
    if args.xlsx is not None:
        xlsx_target = args.xlsx
    else:
        base_dir = Path(args.out) if args.out is not None else args.input.parent
        xlsx_target = ensure_safe_output_path(base_dir / f"{derived.slug}.xlsx", option="--xlsx")

    out_x = project.project_xlsx(derived, xlsx_target)
    print(f"project [{derived.slug}]: xlsx={out_x}")
    return 0


def _cmd_build_store(args: argparse.Namespace) -> int:
    ensure_safe_output_path(args.out, option="--out")
    if args.sqlite is not None:
        ensure_safe_output_path(args.sqlite, option="--sqlite")

    manifest = store.build_store(
        args.inputs,
        args.out,
        sqlite_path=args.sqlite,
        plan_path=args.plan,
        filings_roots=args.filings_roots,
    )
    blocked = manifest.get("blocked_deals") or []
    print(
        f"build-store: {manifest['deal_count']} deal(s) compiled, "
        f"{len(blocked)} blocked -> sqlite={manifest['sqlite_path']}, "
        f"csvs={len(manifest['outputs'])}"
    )
    for b in blocked:
        codes = ", ".join(b.get("codes") or ())
        print(
            f"  BLOCKED [{b.get('slug', '?')}] ({b.get('reason', 'blocked')}): {codes}",
            file=sys.stderr,
        )
    return 1 if blocked else 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "project":
            return _cmd_project(args)
        if args.command == "build-store":
            return _cmd_build_store(args)
        parser.error(f"Unknown command {args.command!r}")
    except (
        UnsafeOutputPathError,
        derive.DeriveError,
        store.StoreError,
        ValueError,
        RuntimeError,
        OSError,
    ) as exc:
        print(f"ledger/cli.py {args.command}: {exc}", file=sys.stderr)
        return 2
    return 0


__all__ = [
    "FORBIDDEN_OUT",
    "UnsafeOutputPathError",
    "build_parser",
    "ensure_safe_output_path",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
