#!/usr/bin/env python3
"""Check a ledger, print it as an Excel audit workbook, or build the research data."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import fetch_filing  # noqa: E402
from ledger import derive, project, store, validate  # noqa: E402
from ledger.spec import ensure_safe_output_path  # noqa: E402


def cmd_validate(args: argparse.Namespace) -> int:
    out = ensure_safe_output_path(args.out) if args.out else None
    report = validate.validate_file(args.input, filing_path=args.filing, date_filed=args.date_filed, out_dir=out)
    quotes = report.quote_stats
    print(f"validate [{report.status}]: {report.error_count} mechanical error(s), {report.warning_count} semantic warning(s), "
          f"quotes={f'{quotes.matched}/{quotes.total_events}' if quotes.checked else 'unchecked'}")
    for issue in report.mechanical_errors:
        print(f"  ERROR [{issue.code}] {issue.path}: {issue.message}", file=sys.stderr)
    return 0 if report.ok else 1


def cmd_project(args: argparse.Namespace) -> int:
    target = ensure_safe_output_path(args.xlsx or args.input.with_suffix(".xlsx"))
    print(f"project: {project.project_xlsx(derive.derive_file(args.input), target)}")
    return 0


def cmd_build_store(args: argparse.Namespace) -> int:
    manifest = store.build_store(args.inputs, args.out, filings_roots=args.filings_roots)
    print(f"build-store: {len(manifest['inputs'])} deal(s) compiled into {args.out}, {len(manifest['blocked_deals'])} blocked")
    for deal in manifest["blocked_deals"]:
        print(f"  BLOCKED {deal['deal']} ({deal['reason']}): {', '.join(deal['codes'])}", file=sys.stderr)
    return 1 if manifest["blocked_deals"] else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    one = commands.add_parser("validate", help="check a ledger, and its quotations if you name the filing")
    one.add_argument("--input", required=True, type=Path, help="<deal>.json")
    one.add_argument("--filing", type=Path, help="the SEC filing")
    one.add_argument("--date-filed", help="SEC filing date, if no manifest or file name states it")
    one.add_argument("--out", type=Path, help="folder for validation_report.json and mechanical_errors.json")
    one.set_defaults(func=cmd_validate)

    one = commands.add_parser("project", help="write a ledger as an Excel audit workbook")
    one.add_argument("--input", required=True, type=Path, help="<deal>.json")
    one.add_argument("--xlsx", type=Path, help="output path (default: beside the ledger)")
    one.set_defaults(func=cmd_project)

    one = commands.add_parser("build-store", help="compile ledgers into SQLite and CSV files")
    one.add_argument("--inputs", required=True, nargs="+", help="<deal>.json files, or folders of them")
    one.add_argument("--out", required=True, type=Path)
    one.add_argument("--filings-root", dest="filings_roots", action="append", default=[],
                     help="folder with filings and their MANIFEST.csv (repeatable, default raw_filing)")
    one.set_defaults(func=cmd_build_store)

    args = parser.parse_args()
    try:
        return args.func(args)
    except (ValueError, OSError, fetch_filing.FetchError) as exc:
        print(f"ledger/cli.py {args.command}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
