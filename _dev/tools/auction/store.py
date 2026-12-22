"""Build the research data: checked ledgers and their filings in, one SQLite database and its CSV files out."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import fetch_filing
from . import check, derive
from . import format as fmt

VIEWS = {
    # Prices the seller could have signed, and among them those the bidder could not walk away from.
    "formal_prices": "SELECT o.* FROM offers o JOIN sales s USING (deal, sale) WHERE s.last_sale AND s.auction = 'yes' AND o.first_formal",
    "firm_prices": "SELECT o.* FROM offers o JOIN sales s USING (deal, sale) WHERE s.last_sale AND s.auction = 'yes' AND o.first_firm",
    # What each loser's exit says: its value lies between value_low and value_high, and an empty value_high is open.
    "loser_values": "SELECT e.* FROM exits e JOIN sales s USING (deal, sale) WHERE s.last_sale AND s.auction = 'yes' AND e.final",
}


def build(ledgers: list[Path], out: Path, filings: dict) -> dict:
    """`filings` maps a deal to its file and manifest row. A ledger that fails a check is left out and listed."""
    rows: dict[str, list[dict]] = {}
    used, left_out = [], []
    for ledger in sorted(ledgers):
        deal = ledger.stem
        trouble = "no manifest lists its filing" if deal not in filings else fetch_filing.problem(*filings[deal])
        if not trouble:
            filing, row = filings[deal]
            report = check.check_file(ledger, filing=filing, filing_date=row["date_filed"])
            trouble = "; ".join(f"{e['where']}: {e['message']}" for e in report.errors)
        if trouble:
            left_out.append({"deal": deal, "why": trouble})
            continue
        raw = ledger.read_bytes()
        for name, new in derive.tables(json.loads(raw))[0].items():
            rows.setdefault(name, []).extend(new)
        used.append({"deal": deal, "ledger_sha256": hashlib.sha256(raw).hexdigest(), "filing_sha256": row["sha256"]})
    out.mkdir(parents=True, exist_ok=True)
    (out / "deals.sqlite").unlink(missing_ok=True)
    db = sqlite3.connect(out / "deals.sqlite")
    with db:
        for name, found in rows.items():
            columns = list(found[0]) if found else ["deal", "sale"]
            db.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
            db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(columns))})", ([row[c] for c in columns] for row in found))
        if rows:
            views = {name: query for name, query in VIEWS.items() if rows["exits" if name == "loser_values" else "offers"]}  # an empty table has no columns
            for name, query in views.items():
                db.execute(f"CREATE VIEW {name} AS {query}")
        for name in [*rows, *(views if rows else ())]:
            cursor = db.execute(f"SELECT * FROM {name}")
            with (out / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow([column[0] for column in cursor.description])
                writer.writerows(cursor)
    db.close()
    manifest = {"format": fmt.FORMAT, "guide": fmt.GUIDE_VERSION, "built": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "deals": used, "left_out": left_out}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str]) -> int:
    """python3 -m auction.store LEDGER_FOLDER OUT_FOLDER [FILINGS_FOLDER ...]"""
    source, out, *folders = map(Path, argv)
    if any(out.resolve().is_relative_to(fmt.ROOT / name) for name in ("raw_filing", "ref", "extraction")):
        raise SystemExit("choose an output folder outside the source data")
    manifest = build(sorted(source.glob("*.json")), out, fetch_filing.filings(folders or [fetch_filing.RAW]))
    print(f"{len(manifest['deals'])} deals in {out}")
    for deal in manifest["left_out"]:
        print(f"left out {deal['deal']}: {deal['why']}")
    return 1 if manifest["left_out"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
