#!/usr/bin/env python3
"""Extract a list of deals: a blind first pass each, then one repair if the ledger has errors.

    python3 _dev/tools/batch.py --out _dev/runs/NAME --deals penford stec --dry-run
    python3 _dev/tools/batch.py --out _dev/runs/NAME --deals penford stec --approve-paid --max-cost-usd 15

Run the same command again to continue. Finished passes are kept and the rest are started.

    NAME/penford-r1/extract-1/    one pass; see sandbox/run_model.py for what it records
    NAME/penford-r1/repair-1/     its repair; a retry after a failure becomes extract-2 or repair-2
    NAME/ledgers/r1/penford.json  the ledger, once it has no errors: the input for `ledger/cli.py build-store`
    NAME/summary.csv
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import fcntl
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading

import fetch_filing
import models
from ledger import spec
from sandbox import run_model

# Mean cost of the 32 Opus 5.5 runs at high effort recorded by December 2026, at USD 20 per million
# output tokens. The dearest cost 1.6 times as much. Only medium has been measured beside high.
HIGH_EFFORT_USD = 3.2
DEAREST = 1.6
EFFORT_SCALE = {"low": 0.6, "medium": 0.8, "high": 1.0, "xhigh": 1.25, "max": 1.5}
PROVIDER_FAILURES = ("provider_exit", "provider_error", "worker_error")
MAX_FAILURES_IN_A_ROW = 3


class Stopped(Exception):
    """The batch starts no more passes."""


def latest(cell: Path, mode: str) -> tuple[Path | None, dict]:
    """The newest pass of this kind in a deal's folder, and its status."""
    number = len(list(cell.glob(f"{mode}-*")))
    folder = cell / f"{mode}-{number}" if number else None
    recorded = folder is not None and (folder / "status.json").is_file()
    return folder, run_model.read_json(folder / "status.json") if recorded else {}


def following(cell: Path, mode: str) -> Path:
    return cell / f"{mode}-{len(list(cell.glob(f'{mode}-*'))) + 1}"


class Batch:
    def __init__(self, args: argparse.Namespace, cells: dict[Path, tuple], lock_file) -> None:
        self.args, self.cells, self.lock_file = args, cells, lock_file
        self.model = models.ENGINES[args.engine]["model"]
        self.estimate = None
        if prices := models.PRICES.get(self.model):
            self.estimate = HIGH_EFFORT_USD * EFFORT_SCALE[args.effort] * prices["output"] / 20
        # Every pass counts against the cap, including failed and interrupted ones.
        self.spent = sum(self.cost(log.parent) for log in args.out.glob("*/*/events.jsonl"))
        self.reserved, self.failures, self.reason = 0.0, 0, ""
        self.running: set[subprocess.Popen] = set()
        self.lock = threading.Lock()

    def cost(self, folder: Path) -> float:
        log = folder / "events.jsonl"
        return run_model.usage(log, self.model)["cost_usd"] or 0.0 if log.is_file() else 0.0

    def ledger(self, cell: Path) -> Path:
        deal, _, _, replicate = self.cells[cell]
        return self.args.out / "ledgers" / f"r{replicate}" / f"{deal}.json"

    def refuse_mixture(self) -> None:
        """A batch compares like with like, so passes made from other inputs cannot be continued."""
        wanted = {"model": self.model, "effort": self.args.effort, "instruction_sha256": run_model.sha256(self.args.guide),
                  "schema_sha256": spec.schema_sha256()}
        for cell, (_, _, row, _) in self.cells.items():
            for request in cell.glob("extract-*/metadata.json"):
                found = run_model.read_json(request)
                for key, value in {**wanted, "filing_sha256": row["sha256"].strip().lower()}.items():
                    if found[key] != value:
                        raise SystemExit(f"{request.parent} used another {key.removesuffix('_sha256')}; choose a new --out")

    def start(self, folder: Path, prepare) -> str:
        """Prepare and run one pass in a process of its own, if the cap leaves room, and return its final state."""
        reserve = (self.estimate or 0) * DEAREST
        with self.lock:
            if self.args.max_cost_usd and not self.spent + self.reserved + reserve <= self.args.max_cost_usd:
                self.reason = self.reason or f"another pass could cost USD {reserve:.2f} and exceed the cap"
            if self.reason:
                raise Stopped
            self.reserved += reserve
        try:
            prepare(folder)
            with self.lock:
                if self.reason:
                    raise Stopped
                # The child holds the batch lock too, so a rerun cannot pay twice for a pass that outlived this script.
                process = subprocess.Popen([sys.executable, run_model.__file__, str(folder)], start_new_session=True,
                                           pass_fds=[self.lock_file.fileno()])
                self.running.add(process)
            process.wait()
        finally:
            with self.lock:
                self.reserved -= reserve
                self.spent += self.cost(folder)
        status = run_model.read_json(folder / "status.json")
        failure = status.get("failure_reason")
        with self.lock:
            self.failures = self.failures + 1 if failure in PROVIDER_FAILURES else 0
            if failure == "usage_limit":
                self.reason = f"the plan's usage limit was reached; it resets at {status.get('usage_limit_resets_at', 'an unstated time')}"
            elif self.failures == MAX_FAILURES_IN_A_ROW:
                self.reason = f"{self.failures} provider failures in a row, the last in {folder}"
        return status["state"]

    def extract(self, cell: Path) -> None:
        """Take one deal as far as it can go: first pass, check, repair, check, final ledger."""
        deal, filing, row, _ = self.cells[cell]
        if self.ledger(cell).is_file():
            return
        final, status = latest(cell, "extract")
        if status.get("state") != "completed":
            final = following(cell, "extract")
            if self.start(final, lambda folder: run_model.prepare(
                    folder, deal=deal, filing=filing, guide=self.args.guide, model=self.model, effort=self.args.effort,
                    date_filed=row["date_filed"])) != "completed":
                return
        report = run_model.check(final)
        if not report.ok:
            first = final
            final, status = latest(cell, "repair")
            if status.get("state") != "completed":
                final = following(cell, "repair")
                if self.start(final, lambda folder: run_model.prepare_repair(folder, first)) != "completed":
                    return
            report = run_model.check(final)
        if report.ok:
            self.ledger(cell).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(run_model.ledger_path(final), self.ledger(cell))

    def stop(self, reason: str) -> None:
        with self.lock:
            self.reason = reason
            for process in self.running:
                process.terminate()  # a finished process ignores this

    def run(self) -> None:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        with ThreadPoolExecutor(self.args.concurrency) as pool:
            jobs = {pool.submit(self.extract, cell): cell for cell in self.cells}
            try:
                for job in as_completed(jobs):
                    error = job.exception()
                    if not isinstance(error, Stopped):
                        print(f"{jobs[job].name}: {error or self.result(jobs[job])}", flush=True)
            except KeyboardInterrupt:
                self.stop("interrupted")

    def result(self, cell: Path) -> str:
        if self.ledger(cell).is_file():
            return "completed"
        folder, status = latest(cell, "repair")
        if folder is None:
            folder, status = latest(cell, "extract")
        if folder is None:
            return "not started"
        if status.get("state") == "completed":
            return "errors remain" if folder.name.startswith("repair") else "repair not started"
        return status.get("failure_reason") or "interrupted"

    def summary(self) -> list[dict]:
        rows = []
        for cell in self.cells:
            first, _ = latest(cell, "extract")
            errors = first / run_model.ERRORS_NAME if first else None
            passes = [run_model.read_json(path) for path in cell.glob("*/status.json")]
            rows.append({
                "run": cell.name, "result": self.result(cell),
                "first_pass_errors": run_model.read_json(errors)["error_count"] if errors and errors.is_file() else "",
                "passes": len(passes), "minutes": round(sum(p.get("elapsed_seconds", 0) for p in passes) / 60, 1),
                "usd": round(sum(self.cost(path.parent) for path in cell.glob("*/events.jsonl")), 2) if self.estimate else "",
            })
        return rows


def show(rows: list[dict]) -> None:
    widths = [max(len(str(value)) for value in (key, *(row[key] for row in rows))) for key in rows[0]]
    for line in (list(rows[0]), *(row.values() for row in rows)):
        print("  ".join(str(value).ljust(width) for value, width in zip(line, widths)).rstrip())


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path, help="the batch's folder")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--deals", nargs="+", metavar="DEAL")
    which.add_argument("--all", action="store_true", help="every deal in the filing manifests")
    parser.add_argument("--filings", action="append", help="folder with filings and their MANIFEST.csv (repeatable, default raw_filing)")
    parser.add_argument("--engine", choices=models.ENGINES, default=models.DEFAULT_ENGINE)
    parser.add_argument("--effort", choices=models.EFFORTS, help="default: the engine's own")
    parser.add_argument("--guide", type=Path, default=spec.REPO_ROOT / run_model.GUIDE_NAME, help="another version of the guide to test")
    parser.add_argument("--replicates", type=int, default=1, help="independent readings of each deal")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--max-cost-usd", type=float, help="start no pass that could take the batch past this")
    go = parser.add_mutually_exclusive_group(required=True)
    go.add_argument("--dry-run", action="store_true", help="check the inputs and estimate the cost")
    go.add_argument("--approve-paid", action="store_true", help="Austin has approved this paid batch")
    args = parser.parse_args(argv)
    args.effort = args.effort or models.DEFAULT_EFFORT[args.engine]
    priced = models.ENGINES[args.engine]["model"] in models.PRICES
    if args.approve_paid and priced and not args.max_cost_usd:
        parser.error("a paid batch needs --max-cost-usd")
    if args.max_cost_usd and not priced:
        parser.error("Codex reports no cost, so --max-cost-usd could not hold; limit --deals instead")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    args.out = spec.ensure_safe_output_path(args.out).resolve()
    filings = fetch_filing.filings(args.filings or [fetch_filing.RAW])
    deals = list(filings) if args.all else list(dict.fromkeys(args.deals))
    if unknown := [deal for deal in deals if deal not in filings]:
        raise SystemExit(f"no manifest lists {', '.join(unknown)}")
    if bad := [trouble for deal in deals if (trouble := fetch_filing.problem(*filings[deal]))]:
        raise SystemExit("\n".join(bad))
    if not spec.instruction_compatible(args.guide.read_text(encoding="utf-8")):
        raise SystemExit(f"{args.guide} is not guide {spec.INSTRUCTION_VERSION} for {spec.SCHEMA_VERSION}")
    cells = {args.out / f"{deal}-r{replicate}": (deal, *filings[deal], replicate)
             for replicate in range(1, args.replicates + 1) for deal in deals}
    if args.approve_paid:
        run_model.preflight(models.ENGINES[args.engine]["provider"])
        args.out.mkdir(parents=True, exist_ok=True)
    with open(args.out / "batch.lock" if args.approve_paid else "/dev/null", "w") as lock_file:
        batch = Batch(args, cells, lock_file)
        batch.refuse_mixture()
        if args.dry_run:
            owed = sum(latest(cell, "extract")[1].get("state") != "completed" for cell in cells)
            print(f"{owed} of {len(cells)} first passes to run with {batch.model} at {args.effort} effort")
            print(f"about USD {owed * batch.estimate:.2f}, and USD {batch.estimate:.2f} for each repair; USD {batch.spent:.2f} spent so far"
                  if batch.estimate else "cost unknown: Codex uses the ChatGPT plan and reports none")
            return 0
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"{args.out} is still running") from None
        batch.run()
        rows = batch.summary()
    with (args.out / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    show(rows)
    done = sum(row["result"] == "completed" for row in rows)
    print(f"{done} of {len(rows)} completed" + (f", USD {batch.spent:.2f} spent" if batch.estimate else "")
          + (f". Stopped: {batch.reason}." if batch.reason else ""))
    return 0 if done == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
