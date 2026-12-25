"""Build the research data: checked ledgers and their filings in, one SQLite database and its CSV files out."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import fetch_filing
from . import check, tables
from . import format as fmt

VIEWS = {
    # Every auction, also one that failed: `outcome` tells them apart. A failed one need not say how each bidder went.
    # Formal prices, each once. `range`, `contract`, `still_open` and `conditionality` say how firm each is, and `second` whether its status is arguable.
    "formal_prices": "SELECT o.*, s.outcome, s.price_unit FROM offers o JOIN sales s USING (deal, sale) WHERE s.auction = 'yes' AND NOT s.part_only AND o.first_formal AND NOT o.after_signing",
    # How each loser went. In the main reading its value lies between value_low and value_high, and an empty one is open.
    "loser_values": "SELECT e.*, s.outcome, s.price_unit FROM exits e JOIN sales s USING (deal, sale) WHERE s.auction = 'yes' AND NOT s.part_only AND e.last_exit AND NOT e.after_signing",
}


def trouble(ledger: Path, filing: tuple[Path, dict] | None) -> str:
    """Why this ledger cannot go into the data, or nothing if it can."""
    if not filing:
        return "no manifest lists its filing"
    return fetch_filing.problem(*filing) or "; ".join(f"{e['where']}: {e['message']}" for e in check.check_file(ledger, filing[0], filing[1]["date_filed"]).errors)


def build(ledgers: list[Path], out: Path, filings: dict) -> dict:
    """`filings` maps a deal to its file and manifest row. A ledger that fails a check is left out and listed."""
    rows: dict[str, list[dict]] = {}
    used, left_out = [], []
    ledgers = sorted(ledgers)
    with ProcessPoolExecutor() as pool:  # looking up the quotations takes most of the time
        found = list(pool.map(trouble, ledgers, [filings.get(ledger.stem) for ledger in ledgers]))
    for ledger, why in zip(ledgers, found):
        deal = ledger.stem
        if why:
            left_out.append({"deal": deal, "why": why})
            continue
        raw = ledger.read_bytes()
        for name, new in tables.Reading(json.loads(raw)).tables().items():
            rows.setdefault(name, []).extend(new)
        used.append({"deal": deal, "ledger_sha256": hashlib.sha256(raw).hexdigest(), "filing_sha256": filings[deal][1]["sha256"]})
    out.mkdir(parents=True, exist_ok=True)
    (out / "deals.sqlite").unlink(missing_ok=True)
    db = sqlite3.connect(out / "deals.sqlite")
    with db:
        for name, found in rows.items():
            columns = list(found[0]) if found else ["deal", "sale"]
            db.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
            db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(columns))})", ([row[c] for c in columns] for row in found))
        views = {name: query for name, query in VIEWS.items() if rows.get("exits" if name == "loser_values" else "offers")}  # an empty table has no columns
        for name, query in views.items():
            db.execute(f"CREATE VIEW {name} AS {query}")
        for name in [*rows, *views]:
            cursor = db.execute(f"SELECT * FROM {name}")
            with (out / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow([column[0] for column in cursor.description])
                writer.writerows(cursor)
    db.close()
    manifest = {"format": fmt.FORMAT, "built": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "deals": used, "left_out": left_out}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str]) -> int:
    """python3 -m auction.store LEDGER_FOLDER OUT_FOLDER [FILINGS_FOLDER ...]"""
    source, out, *folders = map(Path, argv)
    if not (ledgers := sorted(source.glob("*.json"))):
        raise SystemExit(f"no ledgers in {source}")
    manifest = build(ledgers, out, fetch_filing.filings(folders or [fetch_filing.RAW]))
    print(f"{len(manifest['deals'])} deals in {out}")
    for deal in manifest["left_out"]:
        print(f"left out {deal['deal']}: {deal['why']}")
    return 1 if manifest["left_out"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
