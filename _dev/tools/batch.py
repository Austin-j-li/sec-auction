#!/usr/bin/env python3
"""Read a list of deals. Opus's reading is the ledger. Astra reads each deal too, and the summary marks where it has another headline number.

    python3 _dev/tools/batch.py --out _dev/runs/NAME --deals penford stec                      # what it would do and cost
    python3 _dev/tools/batch.py --out _dev/runs/NAME --deals penford stec --max-cost-usd 5     # do it

Run the same command again to continue. Finished readings are kept and the rest are started.

    NAME/penford/opus56/1/      one reading; see sandbox/run_model.py for what it records. After a failure the next is 2
    NAME/ledgers/penford.json   Opus's ledger, for the audit site and the data
    NAME/summary.csv            how each deal went. `readers_differ` names the headline numbers on which Astra disagrees
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import csv
import fcntl
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading

from auction import check, format as fmt
from cockpit import answers
import fetch_filing
import models
from sandbox import run_model

READER, SECOND = models.READERS
EXPECTED_USD = 1.25  # one Claude reading. The five of December 23, 2026 cost USD 0.90 to 1.27
PROVIDER_FAILURES = ("provider_exit", "provider_error", "worker_error")
MAX_FAILURES_IN_A_ROW = 3


def latest(cell: Path) -> tuple[int, Path]:
    """The number and the folder of one reader's newest run of a deal. Number 0 means none."""
    number = max((int(path.name) for path in cell.glob("*") if path.name.isdigit()), default=0)
    return number, cell / str(number)


def trouble(folder: Path) -> str:
    """Why this run gives no ledger, or nothing if it does."""
    status = run_model.read_json(folder / "status.json") if (folder / "status.json").is_file() else {}
    if status.get("state") != "completed":
        return status.get("failure_reason") or "interrupted"
    try:
        report = check.check(run_model.read_json(run_model.ledger_path(folder)))
    except ValueError:
        return "the ledger is not readable JSON"
    return "" if report.formed else f"the ledger does not fit the format: {report.errors[0]['message']}"


def errors(folder: Path) -> int:
    """How many errors the ledger still has when each quotation is looked up in the filing."""
    return len(run_model.check(folder).errors)


def cost(folder: Path) -> float:
    """What a run cost. A Claude run that was stopped never said, so it counts as an expected one."""
    log = folder / "events.jsonl"
    if folder.parent.name != READER or not log.is_file() or not log.stat().st_size:  # the provider never started
        return 0.0
    reported = run_model.cost(log)
    return EXPECTED_USD if reported is None else reported


def headline(ledger: Path) -> dict[str, str]:
    """The nine numbers of a deal. Two readers can write the winner's name in two ways, so only its price counts."""
    return {n["label"]: n["value"].rsplit(", ", 1)[-1] if n["key"] == "winner" else n["value"] for n in answers.view(run_model.read_json(ledger))["numbers"]}


class Batch:
    def __init__(self, out: Path, filings: dict[str, tuple[Path, dict]], guide: Path, cap: float, lock_file) -> None:
        self.out, self.filings, self.guide, self.cap, self.lock_file = out, filings, guide, cap, lock_file
        self.spent = sum(cost(log.parent) for log in out.glob(f"*/{READER}/*/events.jsonl"))  # failed and interrupted runs count too
        self.running: dict[subprocess.Popen, str] = {}
        self.failures: Counter = Counter()
        self.stopped: dict[str, str] = {}  # why a reader starts no more runs
        self.lock = threading.Lock()

    def missing(self, reader: str) -> list[str]:
        """The deals this reader still has to read."""
        return [deal for deal in self.filings if not (last := latest(self.out / deal / reader))[0] or trouble(last[1])]

    def refuse_mixture(self) -> None:
        """All deals of a batch are read under one guide."""
        now = {"instruction_sha256": run_model.sha256(self.guide), "schema_sha256": fmt.schema_sha256()}
        for request in self.out.glob("*/*/*/metadata.json"):
            if any(run_model.read_json(request)[key] != value for key, value in now.items()):
                raise SystemExit(f"{request.parent} was read under another guide; choose a new --out")

    def read(self, reader: str, deal: str) -> None:
        """One reading, in a process of its own."""
        cell = self.out / deal / reader
        folder, (filing, row) = cell / str(latest(cell)[0] + 1), self.filings[deal]
        with self.lock:
            if reader == READER and self.spent + EXPECTED_USD * (1 + list(self.running.values()).count(READER)) > self.cap:
                self.stopped.setdefault(reader, f"another reading could pass the cap of USD {self.cap:.2f}")
            if reader in self.stopped:
                return
            run_model.prepare(folder, filing=filing, row=row, guide=self.guide, **models.READERS[reader])
            # The child holds the batch lock too, so a rerun cannot pay twice for a run that outlived this script.
            process = subprocess.Popen([sys.executable, run_model.__file__, str(folder)], start_new_session=True, pass_fds=[self.lock_file.fileno()])
            self.running[process] = reader
        process.wait()
        why = trouble(folder)
        with self.lock:
            del self.running[process]
            self.spent += cost(folder)
            self.failures[reader] = self.failures[reader] + 1 if why in PROVIDER_FAILURES else 0
            if why == "usage_limit":
                self.stopped[reader] = f"its plan's usage limit was reached; it resets at {run_model.read_json(folder / 'status.json').get('usage_limit_resets_at', 'an unstated time')}"
            elif self.failures[reader] == MAX_FAILURES_IN_A_ROW:
                self.stopped[reader] = f"it failed {MAX_FAILURES_IN_A_ROW} times in a row, the last in {folder}"
            print(f"{deal}: {reader} {why or 'done'}, USD {self.spent:.2f} so far", flush=True)

    def run(self, concurrency: int) -> None:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        with ThreadPoolExecutor(concurrency) as first, ThreadPoolExecutor(concurrency) as second:
            jobs = [pool.submit(self.read, reader, deal) for reader, pool in ((READER, first), (SECOND, second)) for deal in self.missing(reader)]
            try:
                for job in jobs:
                    job.result()
            except KeyboardInterrupt:
                with self.lock:
                    self.stopped = dict.fromkeys(models.READERS, "interrupted")
                    for process in self.running:
                        process.terminate()  # a finished process ignores this

    def finish(self) -> int:
        """Hand on Opus's ledgers and write the summary. Returns how many deals have one."""
        rows = []
        (self.out / "ledgers").mkdir(exist_ok=True)
        for deal in self.filings:
            runs = {reader: latest(self.out / deal / reader) for reader in models.READERS}
            why = {reader: trouble(folder) if number else "not read" for reader, (number, folder) in runs.items()}
            row = {"deal": deal, "result": why[READER] or "read", "readers_differ": why[SECOND] and f"{SECOND}: {why[SECOND]}", "errors": "", "questions": ""}
            if not why[READER]:
                source, ledger = run_model.ledger_path(runs[READER][1]), self.out / "ledgers" / f"{deal}.json"
                shutil.copyfile(source, ledger)
                row |= {"errors": runs[READER][1], "questions": len(run_model.read_json(ledger)["questions"])}
                if not why[SECOND]:
                    one, two = headline(source), headline(run_model.ledger_path(runs[SECOND][1]))
                    row["readers_differ"] = "; ".join(f"{label}: {one[label]} or {two[label]}" for label in one if one[label] != two[label])
            rows.append(row | {"usd": round(sum(cost(log.parent) for log in (self.out / deal).glob("*/*/events.jsonl")), 2)})
        read = [row for row in rows if row["result"] == "read"]
        with ProcessPoolExecutor() as pool:
            for row, found in zip(read, pool.map(errors, [row["errors"] for row in read])):
                row["errors"] = found
        with (self.out / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        return len(read)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path, help="the batch's folder")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--deals", nargs="+", metavar="DEAL")
    which.add_argument("--all", action="store_true", help="every deal in the filing manifests")
    parser.add_argument("--filings", action="append", help="folder with filings and their MANIFEST.csv (repeatable, default raw_filing)")
    parser.add_argument("--guide", type=Path, default=fmt.GUIDE, help="another version of the guide to test")
    parser.add_argument("--concurrency", type=int, default=30, help="deals at a time; both readers work on their own")
    parser.add_argument("--max-cost-usd", type=float, metavar="N", help="start reading, and stop before Claude passes this. Austin approves it. Without it nothing runs")
    args = parser.parse_args(argv)
    out, filings, paid = args.out.resolve(), fetch_filing.filings(args.filings or [fetch_filing.RAW]), args.max_cost_usd is not None
    if not args.all:
        if unknown := [deal for deal in args.deals if deal not in filings]:
            raise SystemExit(f"no manifest lists {', '.join(unknown)}")
        filings = {deal: filings[deal] for deal in args.deals}
    if bad := [why for why in (run_model.guide_problem(args.guide), *(fetch_filing.problem(*filing) for filing in filings.values())) if why]:
        raise SystemExit("\n".join(bad))
    if paid:
        for reader in models.READERS.values():
            run_model.preflight(reader["provider"])
        out.mkdir(parents=True, exist_ok=True)
    with open(out / "batch.lock" if paid else "/dev/null", "w") as lock_file:
        batch = Batch(out, filings, args.guide, args.max_cost_usd or 0, lock_file)
        batch.refuse_mixture()
        if not paid:
            todo = {reader: len(batch.missing(reader)) for reader in models.READERS}
            print(f"{len(filings)} deals. Still to read: {todo[READER]} by {READER}, for about USD {todo[READER] * EXPECTED_USD:.2f}, and {todo[SECOND]} by {SECOND}, on a ChatGPT plan")
            return 0
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"{out} is still running") from None
        batch.run(args.concurrency)
        done = batch.finish()
    print(f"{done} of {len(filings)} deals read, USD {batch.spent:.2f} spent on Claude")
    for reader, why in batch.stopped.items():
        print(f"{reader} stopped: {why}")
    return 0 if done == len(filings) else 1


if __name__ == "__main__":
    sys.exit(main())
