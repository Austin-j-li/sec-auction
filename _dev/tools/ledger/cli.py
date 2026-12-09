#!/usr/bin/env python3
"""Unified End Result C CLI (``validate`` | ``project`` | ``build-store`` | ``compare``).

Enforces ``FORBIDDEN_OUT`` repository write guards before touching disk so CLI runs
can never write into ``extraction/``, ``raw_filing/``, ``ref/``, or overwrite root
``SEC_Deal_Ledger_Extraction_Instruction.md``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

if __package__:
    from . import derive, project, store, validate
    from .project import FORBIDDEN_OUT, UnsafeOutputPathError, ensure_safe_output_path
else:
    from ledger import derive, project, store, validate  # type: ignore[no-redef]
    from ledger.project import (  # type: ignore[no-redef]
        FORBIDDEN_OUT,
        UnsafeOutputPathError,
        ensure_safe_output_path,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ledger/cli.py",
        description="End Result C deal-ledger pipeline CLI (validate, project, build-store, compare).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. validate
    p_val = sub.add_parser(
        "validate",
        help="Validate a Layer 1 ledger-json-v1 file and optionally verify verbatim filing quotes.",
    )
    p_val.add_argument("--input", required=True, type=Path, help="Input <deal>.json path")
    p_val.add_argument("--filing", type=Path, default=None, help="Optional SEC filing HTML path")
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
        help="Compile a Layer 1 <deal>.json into Layer 2 Version 1 .xlsx and/or standalone _review.html.",
    )
    p_proj.add_argument("--input", required=True, type=Path, help="Input <deal>.json path")
    p_proj.add_argument("--xlsx", type=Path, default=None, help="Output <deal>.xlsx path")
    p_proj.add_argument("--html", type=Path, default=None, help="Output <deal>_review.html path")
    p_proj.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional output directory when --xlsx / --html are omitted",
    )
    p_proj.add_argument("--slug", default=None, help="Optional deal slug override")

    # 3. build-store
    p_store = sub.add_parser(
        "build-store",
        help="Compile 1..N deal JSON files into Layer 3 deals.sqlite, flat CSVs, and optional Parquet.",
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
        "--parquet",
        action="store_true",
        help="Also export typed Parquet tables alongside CSVs",
    )
    p_store.add_argument(
        "--plan",
        type=Path,
        default=None,
        help="Optional sweep plan.json to carry SEC filing paths and SHA-256 fingerprints",
    )
    p_store.add_argument(
        "--filings-root",
        dest="filings_roots",
        action="append",
        type=Path,
        default=[],
        help="Optional SEC filings root directory (repeatable) to populate filing SHA-256 fingerprints",
    )

    # 4. compare
    p_cmp = sub.add_parser(
        "compare",
        help="Run format-neutral Layer 3 cross-arm and Alex ground-truth evaluation.",
    )
    p_cmp.add_argument("--packet", type=Path, default=None, help="Sweep packet directory (<packet>/plan.json)")
    p_cmp.add_argument("--left", type=Path, default=None, help="Direct comparison left source (.json/.xlsx/dir)")
    p_cmp.add_argument("--right", type=Path, default=None, help="Direct comparison right source (.json/.xlsx/dir)")
    p_cmp.add_argument("--deal", default=None, help="Optional deal slug for direct --left/--right comparison")
    p_cmp.add_argument("--left-label", default="arm_a", help="Label for --left source (default: arm_a)")
    p_cmp.add_argument("--right-label", default="arm_c", help="Label for --right source (default: arm_c)")
    p_cmp.add_argument("--out", required=True, type=Path, help="Evaluation output directory")
    p_cmp.add_argument("--alex", type=Path, default=None, help="Optional Alex ground-truth workbook path")
    p_cmp.add_argument(
        "--seed",
        type=int,
        default=20261209,
        help="Deterministic seed for blinded Model X / Model Y coin flips (default: 20261209)",
    )
    p_cmp.add_argument(
        "--no-blind",
        action="store_true",
        help="Disable blinded disagreement adjudication output",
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
    if args.html is not None:
        ensure_safe_output_path(args.html, option="--html")

    derived = derive.derive_file(args.input, slug=args.slug)
    written: list[str] = []

    if args.xlsx is None and args.html is None:
        base_dir = Path(args.out) if args.out is not None else args.input.parent
        xlsx_target = ensure_safe_output_path(base_dir / f"{derived.slug}.xlsx", option="--xlsx")
        html_target = ensure_safe_output_path(base_dir / f"{derived.slug}_review.html", option="--html")
        project.project_xlsx(derived, xlsx_target)
        project.project_html(derived, html_target)
        written.extend([f"xlsx={xlsx_target}", f"html={html_target}"])
    else:
        if args.xlsx is not None:
            out_x = project.project_xlsx(derived, args.xlsx)
            written.append(f"xlsx={out_x}")
        if args.html is not None:
            out_h = project.project_html(derived, args.html)
            written.append(f"html={out_h}")

    print(f"project [{derived.slug}]: {', '.join(written)}")
    return 0


def _cmd_build_store(args: argparse.Namespace) -> int:
    ensure_safe_output_path(args.out, option="--out")
    if args.sqlite is not None:
        ensure_safe_output_path(args.sqlite, option="--sqlite")

    manifest = store.build_store(
        args.inputs,
        args.out,
        sqlite_path=args.sqlite,
        parquet=bool(args.parquet),
        plan_path=args.plan,
        filings_roots=args.filings_roots,
    )
    pq_note = f", parquet={len(manifest['parquet_files'])}" if manifest.get("parquet_exported") else ""
    print(
        f"build-store: {manifest['deal_count']} deal(s) -> "
        f"sqlite={manifest['sqlite_path']}, csvs={len(manifest['outputs'])}{pq_note}"
    )
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    ensure_safe_output_path(args.out, option="--out")

    has_packet = args.packet is not None
    has_pair = args.left is not None or args.right is not None
    if has_packet and has_pair:
        raise ValueError("Pass either --packet <dir> or --left/--right, not both.")
    if not has_packet and not (args.left is not None and args.right is not None):
        raise ValueError("Pass either --packet <dir> or both --left <path> and --right <path>.")

    try:
        if __package__:
            from . import compare as ledger_compare  # type: ignore[attr-defined]
        else:
            from ledger import compare as ledger_compare  # type: ignore[attr-defined,no-redef]
    except ImportError as exc:
        raise RuntimeError(f"ledger.compare is not available: {exc}") from exc

    blind = not bool(args.no_blind)
    result: dict[str, Any]
    if has_packet:
        result = ledger_compare.compare_packet(
            args.packet,
            args.out,
            alex_path=args.alex,
            seed=int(args.seed),
            blind_adjudication=blind,
        )
        mode_desc = f"packet={args.packet}"
    else:
        result = ledger_compare.compare_sources(
            args.left,
            args.right,
            args.out,
            deal=args.deal,
            left_label=str(args.left_label),
            right_label=str(args.right_label),
            alex_path=args.alex,
            seed=int(args.seed),
            blind_adjudication=blind,
        )
        mode_desc = f"left={args.left}, right={args.right}"

    gates = result.get("gates") if isinstance(result.get("gates"), dict) else {}
    rec = gates.get("recommendation") or result.get("recommendation") or result.get("decision") or "done"
    print(f"compare [{rec}]: {mode_desc} -> out={args.out}")
    return 0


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
        if args.command == "compare":
            return _cmd_compare(args)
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
