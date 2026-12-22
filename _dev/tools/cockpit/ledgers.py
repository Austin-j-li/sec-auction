"""The ledgers people audit. Every saved version stays, with who saved it and why. The page shows the current one.

    python3 -m cockpit.ledgers DATABASE import LEDGER.json ... [--filings FOLDER ...]
    python3 -m cockpit.ledgers DATABASE export FOLDER          # the ledgers signed off as they now stand
    python3 -m cockpit.ledgers DATABASE backup FOLDER [--keep DAYS]
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import copy
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys

from auction import check, derive
from auction import format as fmt
from cockpit import answers
from cockpit.filing import load
import fetch_filing

TABLES = """
CREATE TABLE IF NOT EXISTS versions (deal TEXT, n INTEGER, at TEXT, who TEXT, what TEXT, why TEXT, undo INTEGER, guide TEXT, doc TEXT, PRIMARY KEY (deal, n));
CREATE TABLE IF NOT EXISTS checks (deal TEXT, item TEXT, who TEXT, at TEXT, PRIMARY KEY (deal, item));
CREATE TABLE IF NOT EXISTS signoffs (deal TEXT, n INTEGER, who TEXT, at TEXT, checked INTEGER, events INTEGER, PRIMARY KEY (deal, n));
"""
# These follow the sale without deciding a count, an offer or an exit.
BACKGROUND = {"approach", "activist", "decision", "announced", "other"}


class Refused(Exception):
    """The request cannot be carried out. The message is for the person who asked."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ── Changing a ledger ────────────────────────────────────────────────────────

def _place(events: list[dict], event: dict, filing) -> None:
    """Put an event where its date belongs. On the same day, and without a date, it follows what the filing says before its passage ends."""
    def spot(item: dict) -> list[int]:
        return filing.find(item["quote"], item["page"]) or [len(filing.texts), 0] * 2

    day, here, position = derive.dates(event)[0] or derive.dates(event)[1], spot(event)[2:], 0
    for index, other in enumerate(events, 1):
        earliest = derive.dates(other)[0]
        if (earliest < day or (earliest == day and spot(other)[:2] < here)) if day and earliest else (not day and spot(other)[:2] < here):
            position = index
    events.insert(position, event)


def _in_order(events: list[dict], index: int) -> bool:
    low, high = derive.dates(events[index])
    return not (high and any(derive.dates(e)[0] > high for e in events[:index])
                or low and any(derive.dates(e)[1] and derive.dates(e)[1] < low for e in events[index + 1:]))


def changed(doc: dict, change: dict, filing) -> tuple[dict, str]:
    """The ledger after one change, and the change in words."""
    doc = copy.deepcopy(doc)
    events, kind = doc["events"], change["do"]
    if kind == "bidder":
        bidder, ids = dict(change["bidder"]), [b["id"] for b in doc["bidders"]]
        if bidder.get("id") in ids:
            old = doc["bidders"][ids.index(bidder["id"])]
            doc["bidders"][ids.index(bidder["id"])] = bidder
            return doc, f"{old['name']}: {_difference(old, bidder)}"
        bidder["id"] = f"b{max((int(i[1:]) for i in ids), default=0) + 1}"
        doc["bidders"].append(bidder)
        return doc, f"Added the bidder {bidder['name']}"
    names = {b["id"]: b["name"] for b in doc["bidders"]}
    if kind == "event" and not change["event"].get("id"):
        event = {"id": f"e{max((int(e['id'][1:]) for e in events), default=0) + 1}", **{k: v for k, v in change["event"].items() if k != "id"}}
        _place(events, event, filing)
        return doc, f"Added: {_title(event, names)}"
    index = next((i for i, e in enumerate(events) if e["id"] == (change.get("id") or change["event"]["id"])), None)
    if index is None:
        raise Refused("That event is no longer in the ledger.")
    old = events[index]
    if kind == "delete":
        del events[index]
        for question in doc["questions"]:
            question["events"] = [e for e in question.get("events", ()) if e != old["id"]]
        return doc, f"Deleted: {_title(old, names)}"
    if kind == "move":
        target = index + (1 if change["later"] else -1)
        if not 0 <= target < len(events):
            raise Refused("It is already at the end of the list.")
        events.insert(target, events.pop(index))
        return doc, f"Moved {'later' if change['later'] else 'earlier'}: {_title(old, names)}"
    events[index] = new = change["event"]
    if derive.dates(old) != derive.dates(new) and not _in_order(events, index):
        _place(events, events.pop(index), filing)
    return doc, f"{_title(old, names)}: {_difference(old, new)}"


def _title(event: dict, names: dict) -> str:
    who = ", ".join(names.get(b, b) for b in event.get("who", ()))
    return ", ".join(part for part in (event["type"].replace("_", " "), who, event.get("date") or event.get("when", "")) if part)


def _difference(old: dict, new: dict) -> str:
    def say(key: str, value) -> str:
        if key == "price" and value:
            return answers.money(value.get("low"), value.get("high"))
        if isinstance(value, dict):
            return ", ".join(f"{name} {part}" for name, part in value.items())
        return {None: "nothing", True: "yes", False: "no"}.get(value, str(value)) if not isinstance(value, list) else ", ".join(value)
    return "; ".join(f"{key.replace('_', ' ')} from {say(key, old.get(key))} to {say(key, new.get(key))}" for key in (old | new) if old.get(key) != new.get(key))


# ── Keeping them ─────────────────────────────────────────────────────────────

class Ledgers:
    def __init__(self, database: Path, filings: dict) -> None:
        self.database, self.filings = database, filings
        with self.open() as db:
            db.executescript(TABLES)

    @contextmanager
    def open(self):
        with closing(sqlite3.connect(self.database, timeout=30, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            yield db

    @contextmanager
    def changing(self):
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def filing(self, deal: str):
        if deal not in self.filings:
            raise Refused("No manifest lists this deal's filing.")
        return load(self.filings[deal][0])

    def current(self, db, deal: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM versions WHERE deal = ? ORDER BY n DESC LIMIT 1", (deal,)).fetchone()
        if row is None:
            raise Refused("There is no ledger for this deal.")
        return row

    def check(self, deal: str, doc: dict) -> check.Report:
        path, row = self.filings[deal]
        report = check.check(doc, filing_date=row["date_filed"])
        for event in doc["events"]:  # the quotations are checked against the text already loaded for the page
            if isinstance(event.get("quote"), str) and not load(path).find(event["quote"]):
                report.error(event["id"], "The filing does not contain this quotation.")
        return report

    def state(self, deal: str, doc: dict) -> dict:
        report = self.check(deal, doc)
        return {"doc": doc, "errors": report.errors, "warnings": report.warnings, **(answers.view(doc) if report.ok else {})}

    def deal(self, deal: str) -> dict:
        filing = self.filing(deal)
        with self.open() as db:
            row = self.current(db, deal)
            checks = {c["item"]: c["who"] for c in db.execute("SELECT * FROM checks WHERE deal = ?", (deal,))}
            signed = db.execute("SELECT * FROM signoffs WHERE deal = ? AND n = ?", (deal, row["n"])).fetchone()
            trail, step = [], row
            while step["undo"] is not None:
                trail.append({key: step[key] for key in ("at", "who", "what", "why")})
                step = db.execute("SELECT * FROM versions WHERE deal = ? AND n = ?", (deal, step["undo"])).fetchone()
        doc = json.loads(row["doc"])
        source = self.filings[deal][1]
        return {"deal": deal, "n": row["n"], "checks": checks, "signed": dict(signed) if signed else None, "trail": trail[::-1],
                "filed": f"{source['form_type']}, {source['date_filed']}", "source": source["source_url"],
                "at": {e["id"]: filing.find(e["quote"], e["page"]) for e in doc["events"]},
                "background": filing.background(doc["deal"]["background_pages"]), **self.state(deal, doc)}

    def list(self) -> list[dict]:
        with self.open() as db:
            rows = db.execute("""SELECT v.deal, v.who, v.at, v.n, v.doc ->> '$.deal.target' AS target, s.who AS signed_by, s.at AS signed_at,
                                        (SELECT count(*) FROM checks c WHERE c.deal = v.deal) AS checked
                                 FROM versions v LEFT JOIN signoffs s USING (deal, n)
                                 WHERE v.n = (SELECT max(n) FROM versions WHERE deal = v.deal) ORDER BY target""").fetchall()
        return [dict(row) for row in rows]

    def preview(self, deal: str, change: dict) -> dict:
        with self.open() as db:
            doc = json.loads(self.current(db, deal)["doc"])
        return self.state(deal, changed(doc, change, self.filing(deal))[0])

    def _same(self, db, deal: str, n: int) -> sqlite3.Row:
        row = self.current(db, deal)
        if row["n"] != n:
            raise Refused(f"{row['who'].capitalize()} changed this deal while you had it open. Reload the page.")
        return row

    def _add(self, db, row: sqlite3.Row, who: str, what: str, why: str, undo: int | None, doc: str) -> None:
        db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?)", (row["deal"], row["n"] + 1, now(), who, what, why, undo, row["guide"], doc))

    def save(self, deal: str, who: str, n: int, change: dict, why: str = "") -> None:
        with self.changing() as db:
            row = self._same(db, deal, n)
            before = json.loads(row["doc"])
            doc, what = changed(before, change, self.filing(deal))
            if doc == before:
                raise Refused("Nothing changed.")
            if errors := self.check(deal, doc).errors:
                raise Refused(errors[0]["message"])
            self._add(db, row, who, what, why.strip(), n, json.dumps(doc, ensure_ascii=False))
            old = {e["id"]: e for e in before["events"]}
            for event in doc["events"]:  # whoever saves an event has checked it
                if event != old.pop(event["id"], None):
                    self._check(db, deal, event["id"], who)
            db.executemany("DELETE FROM checks WHERE deal = ? AND item = ?", [(deal, gone) for gone in old])

    def undo(self, deal: str, who: str, n: int) -> None:
        """Go back one step. The version left behind stays in the record."""
        with self.changing() as db:
            row = self._same(db, deal, n)
            if row["undo"] is None:
                raise Refused("There is no change to undo.")
            back = db.execute("SELECT * FROM versions WHERE deal = ? AND n = ?", (deal, row["undo"])).fetchone()
            left, kept = ({e["id"]: e for e in json.loads(r["doc"])["events"]} for r in (row, back))
            self._add(db, row, who, back["what"], back["why"], back["undo"], back["doc"])
            db.executemany("DELETE FROM checks WHERE deal = ? AND item = ?", [(deal, i) for i in left | kept if left.get(i) != kept.get(i)])

    def _check(self, db, deal: str, item: str, who: str) -> None:
        db.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?,?)", (deal, item, who, now()))

    def tick(self, deal: str, who: str, n: int, item: str, on: bool) -> None:
        with self.changing() as db:
            self._same(db, deal, n)
            if on:
                self._check(db, deal, item, who)
            else:
                db.execute("DELETE FROM checks WHERE deal = ? AND item = ?", (deal, item))

    def sign(self, deal: str, who: str, n: int) -> None:
        """Sign off this version. A later change leaves the deal unsigned again."""
        with self.changing() as db:
            doc = json.loads(self._same(db, deal, n)["doc"])
            checked = {row["item"] for row in db.execute("SELECT item FROM checks WHERE deal = ?", (deal,))}
            if errors := self.check(deal, doc).errors:
                raise Refused(errors[0]["message"])
            if any(f"q{i}" not in checked for i in range(len(doc["questions"]))):
                raise Refused("Settle the reader's questions first.")
            matter = [e["id"] for e in doc["events"] if e["type"] not in BACKGROUND]
            db.execute("INSERT OR REPLACE INTO signoffs VALUES (?,?,?,?,?,?)", (deal, n, who, now(), len(checked.intersection(matter)), len(matter)))

    def add(self, path: Path) -> str:
        """Bring in a new reading. It replaces an earlier one only while nobody has worked on it."""
        doc = json.loads(path.read_text(encoding="utf-8"))
        deal = path.stem
        if deal not in self.filings:
            return "no manifest lists its filing"
        if trouble := fetch_filing.problem(*self.filings[deal]):
            return trouble
        if errors := self.check(deal, doc).errors:
            return f"{errors[0]['where']}: {errors[0]['message']}"
        with self.changing() as db:
            last = db.execute("SELECT * FROM versions WHERE deal = ? ORDER BY n DESC LIMIT 1", (deal,)).fetchone()
            if last and (last["undo"] is not None or db.execute("SELECT 1 FROM checks WHERE deal = ?", (deal,)).fetchone()):
                return "kept the ledger people have worked on"
            db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?)",
                       (deal, last["n"] + 1 if last else 0, now(), "reader", f"Read from {path}", "", None, fmt.GUIDE_VERSION, json.dumps(doc, ensure_ascii=False)))
        return "imported"

    def export(self, folder: Path) -> list[str]:
        folder.mkdir(parents=True, exist_ok=True)
        signed = [row["deal"] for row in self.list() if row["signed_by"]]
        with self.open() as db:
            for deal in signed:
                doc = json.loads(self.current(db, deal)["doc"])
                (folder / f"{deal}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return signed

    def backup(self, folder: Path, keep: int) -> Path:
        """A copy for today, read back before older ones go."""
        folder.mkdir(parents=True, exist_ok=True)
        copy_ = folder / f"ledgers-{dt.date.today().isoformat()}.sqlite"
        with self.open() as db, closing(sqlite3.connect(copy_)) as target:
            db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise SystemExit(f"{copy_} is damaged")
        for old in sorted(folder.glob("ledgers-*.sqlite"))[:-keep]:
            old.unlink()
        return copy_


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("database", type=Path)
    parser.add_argument("do", choices=("import", "export", "backup"))
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--filings", action="append", type=Path, help="folder with filings and their MANIFEST.csv (repeatable, default raw_filing)")
    parser.add_argument("--keep", type=int, default=60, help="daily copies to keep")
    args = parser.parse_args(argv)
    ledgers = Ledgers(args.database, fetch_filing.filings(args.filings or [fetch_filing.RAW]))
    if args.do == "import":
        for path in args.paths:
            print(f"{path.stem}: {ledgers.add(path)}")
    elif args.do == "export":
        print("\n".join(ledgers.export(args.paths[0])) or "nothing is signed off")
    else:
        print(ledgers.backup(args.paths[0], args.keep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
