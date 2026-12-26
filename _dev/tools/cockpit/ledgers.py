"""The ledgers people audit. Every saved version stays, with who saved it and why. The page shows the current one.

    python3 -m cockpit.ledgers DATABASE import LEDGER.json ... [--spot SHARE] [--filings FOLDER ...]
    python3 -m cockpit.ledgers DATABASE report                 # how often the reader was wrong, by type of entry
    python3 -m cockpit.ledgers DATABASE export FOLDER          # every ledger as it now stands, for the data
    python3 -m cockpit.ledgers DATABASE backup FOLDER          # keeps the last 60 days
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, contextmanager
import copy
import datetime as dt
import hashlib
import json
from math import exp, lgamma, log, log1p
from pathlib import Path
import sqlite3
import sys

from auction import check
from auction import format as fmt
from auction.filing import load
from auction.tables import dates
from cockpit import answers
import fetch_filing

TABLES = """
CREATE TABLE IF NOT EXISTS deals (deal TEXT PRIMARY KEY, whole INTEGER);
CREATE TABLE IF NOT EXISTS versions (deal TEXT, n INTEGER, at TEXT, who TEXT, what TEXT, why TEXT, undo INTEGER, guide TEXT, doc TEXT, PRIMARY KEY (deal, n));
CREATE TABLE IF NOT EXISTS checks (deal TEXT, item TEXT, who TEXT, at TEXT, PRIMARY KEY (deal, item));
CREATE TABLE IF NOT EXISTS signoffs (deal TEXT, n INTEGER, who TEXT, at TEXT, checked INTEGER, events INTEGER, PRIMARY KEY (deal, n));
CREATE TABLE IF NOT EXISTS comments (id INTEGER PRIMARY KEY, deal TEXT, item TEXT, who TEXT, at TEXT, text TEXT);
"""
OLDER = "This ledger has an older format. The deal needs a new reading."


class Refused(Exception):
    """The request cannot be carried out. The message is for the person who asked."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def drawn(deal: str, share: float) -> bool:
    """Whether a person checks all of this deal. The draw rests on its name alone, so a reading cannot influence it."""
    return int(hashlib.sha256(deal.encode()).hexdigest(), 16) / 2**256 < share


def highest_rate(errors: int, entries: int) -> float:
    """The highest error rate that is still possible with 95% confidence, by the exact binomial distribution."""
    low, high = 0.0, 1.0
    for _ in range(40):
        rate = (low + high) / 2
        chance = sum(exp(lgamma(entries + 1) - lgamma(k + 1) - lgamma(entries - k + 1) + k * log(rate) + (entries - k) * log1p(-rate)) for k in range(errors + 1))
        low, high = (rate, high) if chance > 0.05 else (low, rate)
    return high


# ── Changing a ledger ────────────────────────────────────────────────────────

def spot(event: dict, filing) -> list[int]:
    """Where an event's quotation is. One that is not in the filing stands at the top of the page it names."""
    if found := filing.find(event["quote"], event["page"]):
        return found
    shown = filing.paragraphs()
    return [next((p["i"] for p in shown if p["page"] == event["page"]), shown[0]["i"]), 0] * 2


def _place(events: list[dict], event: dict, filing) -> None:
    """Put an event where its date belongs. On the same day, and without a date, it follows what the filing says before its passage ends."""
    day, here, position = dates(event)[0] or dates(event)[1], spot(event, filing)[2:], 0
    for index, other in enumerate(events, 1):
        earliest = dates(other)[0]
        if day and earliest > day and other["type"] != "offer":  # an offer can be listed later than its date, under the round it answers
            break
        if (earliest < day or (earliest == day and spot(other, filing)[:2] < here)) if day and earliest else (not day and spot(other, filing)[:2] < here):
            position = index
    events.insert(position, event)


def _in_order(events: list[dict], index: int) -> bool:
    low, high = dates(events[index])
    return not (high and any(dates(e)[0] > high for e in events[:index])
                or low and any(dates(e)[1] and dates(e)[1] < low for e in events[index + 1:]))


def changed(doc: dict, change: dict, filing, used: int) -> tuple[dict, str]:
    """The ledger after one change, and the change in words. `used` is the highest number an event of this deal ever had."""
    doc = copy.deepcopy(doc)
    events, kind, names = doc["events"], change["do"], {b["id"]: b["name"] for b in doc["bidders"]}
    if kind == "bidder":
        bidder, ids = dict(change["bidder"]), [b["id"] for b in doc["bidders"]]
        if bidder.get("id") in ids:
            old = doc["bidders"][ids.index(bidder["id"])]
            doc["bidders"][ids.index(bidder["id"])] = bidder
            return doc, f"{old['name']}: {_difference(old, bidder, names)}"
        bidder["id"] = f"b{max((int(i[1:]) for i in ids), default=0) + 1}"
        doc["bidders"].append(bidder)
        return doc, f"Added the bidder {bidder.get('name', '')}"
    if kind == "event" and not change["event"].get("id"):
        event = {"id": f"e{used + 1}", **{k: v for k, v in change["event"].items() if k != "id"}}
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
    if dates(old) != dates(new) and not _in_order(events, index):
        _place(events, events.pop(index), filing)
    return doc, f"{_title(old, names)}: {_difference(old, new, names)}"


def _title(event: dict, names: dict) -> str:
    who = ", ".join(names.get(b, b) for b in event.get("who", ()))
    return ", ".join(part for part in (event["type"], who, event.get("date") or event.get("when", "")) if part)


def _difference(old: dict, new: dict, names: dict) -> str:
    def say(key: str, value) -> str:
        if key == "price" and value:
            return answers.money(value.get("low"), value.get("high"))
        if isinstance(value, dict):
            return ", ".join(f"{name.replace('_', ' ')} {say(name, part)}".removeprefix("n ") for name, part in value.items())
        if isinstance(value, list):
            return ", ".join(names.get(part, part) for part in value)
        return "nothing" if value is None else "yes" if value is True else "no" if value is False else str(value)
    return "; ".join(f"{key.replace('_', ' ')} from {say(key, old.get(key))} to {say(key, new.get(key))}" for key in (old | new) if old.get(key) != new.get(key))


def refusal(report: check.Report, change: dict, filing) -> str:
    """Why a change cannot be kept. Every other error is shown and blocks only the sign-off, so that a repair can take several steps."""
    if not report.formed:
        return report.errors[0]["message"]
    if change["do"] == "event" and not filing.find(change["event"]["quote"]):
        return "The filing does not contain this quotation."
    return ""


def open_points(doc: dict, report: check.Report, checks: dict) -> list[dict]:
    """What a person has to settle: the reader's questions, the errors, and the warnings about events that nobody has checked yet."""
    asked = [{"kind": "question", "item": f"q{i}", "events": [], **question} for i, question in enumerate(doc["questions"]) if f"q{i}" not in checks]
    return asked + [{"kind": "error", "events": [e["where"]], "message": e["message"]} for e in report.errors] + [
        {"kind": "warning", "events": [w["where"]], "message": w["message"]} for w in report.warnings if w["where"] not in checks]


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
        row = db.execute("SELECT * FROM versions LEFT JOIN deals USING (deal) WHERE deal = ? ORDER BY n DESC LIMIT 1", (deal,)).fetchone()
        if row is None:
            raise Refused("There is no ledger for this deal.")
        return row

    def _checks(self, db, deal: str) -> dict[str, str]:
        """Who checked each event and settled each question."""
        return {c["item"]: c["who"] for c in db.execute("SELECT * FROM checks WHERE deal = ?", (deal,))}

    def check(self, deal: str, doc: dict) -> check.Report:
        return check.check(doc, self.filing(deal), self.filings[deal][1]["date_filed"])

    def deal(self, deal: str) -> dict:
        filing = self.filing(deal)
        with self.open() as db:
            row = self.current(db, deal)
            checks = self._checks(db, deal)
            signed = db.execute("SELECT * FROM signoffs WHERE deal = ? AND n = ?", (deal, row["n"])).fetchone()
            comments = [dict(c) for c in db.execute("SELECT id, item, who, at, text FROM comments WHERE deal = ? ORDER BY id", (deal,))]
            trail, step = [], row
            while step["undo"] is not None:
                trail.append({key: step[key] for key in ("at", "who", "what", "why")})
                step = db.execute("SELECT * FROM versions WHERE deal = ? AND n = ?", (deal, step["undo"])).fetchone()
        doc = json.loads(row["doc"])
        if doc["format"] != fmt.FORMAT:
            raise Refused(OLDER)
        source, report = self.filings[deal][1], self.check(deal, doc)
        return {"deal": deal, "n": row["n"], "whole": bool(row["whole"]), "checks": checks, "comments": comments, "signed": dict(signed) if signed else None, "trail": trail[::-1],
                "filed": f"{source['form_type']}, {source['date_filed']}", "source": source["source_url"],
                "at": {e["id"]: spot(e, filing) for e in doc["events"]}, "background": filing.background(doc["deal"]["background_pages"]),
                "doc": doc, "open": open_points(doc, report, checks), "errors": report.errors, "warnings": report.warnings, **answers.view(doc)}

    def list(self) -> list[dict]:
        with self.open() as db:
            rows = db.execute("""SELECT v.deal, v.who, v.doc ->> '$.deal.target' AS target, d.whole, s.who AS signed_by, s.at AS signed_at,
                                        (SELECT count(*) FROM checks c WHERE c.deal = v.deal) AS checked,
                                        (SELECT count(*) FROM comments c WHERE c.deal = v.deal) AS comments
                                 FROM versions v LEFT JOIN deals d USING (deal) LEFT JOIN signoffs s USING (deal, n)
                                 WHERE v.n = (SELECT max(n) FROM versions WHERE deal = v.deal) ORDER BY d.whole DESC, target""").fetchall()
        return [dict(row) for row in rows]

    def _changed(self, db, deal: str, doc: dict, change: dict) -> tuple[dict, str]:
        """An event never gets the number of a deleted one, so that the report can tell the two apart."""
        versions = [json.loads(row["doc"]) for row in db.execute("SELECT doc FROM versions WHERE deal = ?", (deal,))]
        return changed(doc, change, self.filing(deal), max(int(e["id"][1:]) for version in versions for e in version["events"]))

    def preview(self, deal: str, change: dict) -> dict:
        """What a change would do, and why it would be refused, if it would."""
        filing = self.filing(deal)
        with self.open() as db:
            doc, _ = self._changed(db, deal, json.loads(self.current(db, deal)["doc"]), change)
        report = self.check(deal, doc)
        return {"refused": refusal(report, change, filing), "errors": report.errors, "warnings": report.warnings, **(answers.view(doc) if report.formed else {})}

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
            before, filing = json.loads(row["doc"]), self.filing(deal)
            doc, what = self._changed(db, deal, before, change)
            if doc == before:
                raise Refused("Nothing changed.")
            if trouble := refusal(self.check(deal, doc), change, filing):
                raise Refused(trouble)
            self._add(db, row, who, what, why.strip(), n, json.dumps(doc, ensure_ascii=False))
            old = {e["id"]: e for e in before["events"]}
            for event in doc["events"]:  # whoever saves an event has checked it
                if event != old.pop(event["id"], None):
                    self._check(db, deal, event["id"], who)
            self._uncheck(db, deal, [*old, *self._newly_warned(deal, before, doc)])

    def undo(self, deal: str, who: str, n: int) -> None:
        """Go back one step. The version left behind stays in the record."""
        with self.changing() as db:
            row = self._same(db, deal, n)
            if row["undo"] is None:
                raise Refused("There is no change to undo.")
            back = db.execute("SELECT * FROM versions WHERE deal = ? AND n = ?", (deal, row["undo"])).fetchone()
            before, doc = json.loads(row["doc"]), json.loads(back["doc"])
            left, kept = ({e["id"]: e for e in version["events"]} for version in (before, doc))
            self._add(db, row, who, back["what"], back["why"], back["undo"], back["doc"])
            self._uncheck(db, deal, [*(i for i in left | kept if left.get(i) != kept.get(i)), *self._newly_warned(deal, before, doc)])

    def _newly_warned(self, deal: str, before: dict, doc: dict) -> list[str]:
        """The events with a warning they did not have before. Whoever checked them has not seen it."""
        known = self.check(deal, before).warnings
        return [w["where"] for w in self.check(deal, doc).warnings if w not in known]

    def _check(self, db, deal: str, item: str, who: str) -> None:
        db.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?,?)", (deal, item, who, now()))

    def _uncheck(self, db, deal: str, items: list[str]) -> None:
        db.executemany("DELETE FROM checks WHERE deal = ? AND item = ?", [(deal, item) for item in items])

    def tick(self, deal: str, who: str, n: int, item: str, on: bool) -> None:
        with self.changing() as db:
            self._same(db, deal, n)
            if on:
                self._check(db, deal, item, who)
            else:
                self._uncheck(db, deal, [item])

    def comment(self, deal: str, who: str, item: str, text: str) -> None:
        """A remark on one event, or on the whole deal when `item` is empty. It changes nothing and holds up no sign-off."""
        with self.changing() as db:
            events = json.loads(self.current(db, deal)["doc"])["events"]
            if not text.strip():
                raise Refused("The comment is empty.")
            if item and item not in {e["id"] for e in events}:
                raise Refused("That event is no longer in the ledger.")
            db.execute("INSERT INTO comments (deal, item, who, at, text) VALUES (?,?,?,?,?)", (deal, item, who, now(), text.strip()))

    def uncomment(self, deal: str, who: str, number: int) -> None:
        with self.changing() as db:
            if not db.execute("DELETE FROM comments WHERE id = ? AND deal = ? AND who = ?", (number, deal, who)).rowcount:
                raise Refused("Only the person who wrote a comment can delete it.")

    def sign(self, deal: str, who: str, n: int) -> None:
        """Sign off this version. A later change leaves the deal unsigned again."""
        with self.changing() as db:
            self._same(db, deal, n)
            doc, checks = json.loads(self.current(db, deal)["doc"]), self._checks(db, deal)
            if points := open_points(doc, self.check(deal, doc), checks):
                raise Refused(f"Still to settle: {points[0].get('question') or points[0]['message']}")
            checked = sum(e["id"] in checks for e in doc["events"])
            if checked < len(doc["events"]):
                raise Refused(f"Every entry is to be checked, and {len(doc['events']) - checked} are not.")
            db.execute("INSERT OR REPLACE INTO signoffs VALUES (?,?,?,?,?,?)", (deal, n, who, now(), checked, len(doc["events"])))

    def add(self, path: Path, share: float = 1.0) -> str:
        """Bring in a new reading. It replaces an earlier one only while nobody has worked on it."""
        doc = json.loads(path.read_text(encoding="utf-8"))
        deal = path.stem
        if deal not in self.filings:
            return "no manifest lists its filing"
        if trouble := fetch_filing.problem(*self.filings[deal]):
            return trouble
        if doc.get("format") != fmt.FORMAT:
            return OLDER
        report = self.check(deal, doc)
        if not report.formed:
            return f"{report.errors[0]['where']}: {report.errors[0]['message']}"
        with self.changing() as db:
            last = db.execute("SELECT * FROM versions WHERE deal = ? ORDER BY n DESC LIMIT 1", (deal,)).fetchone()
            if last and (last["who"] != "reader" or db.execute("SELECT 1 FROM checks WHERE deal = ? UNION SELECT 1 FROM comments WHERE deal = ?", (deal, deal)).fetchone()):
                return "kept the ledger people have worked on"
            db.execute("INSERT OR REPLACE INTO deals VALUES (?,?)", (deal, drawn(deal, share)))
            db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?)",
                       (deal, last["n"] + 1 if last else 0, now(), "reader", f"Read from {path}", "", None, fmt.GUIDE_VERSION, json.dumps(doc, ensure_ascii=False)))
        return f"imported, with {len(report.errors)} errors to settle" if report.errors else "imported"

    def export(self, folder: Path) -> list[str]:
        folder.mkdir(parents=True, exist_ok=True)
        deals = [row["deal"] for row in self.list()]
        with self.open() as db:
            for deal in deals:
                doc = json.loads(self.current(db, deal)["doc"])
                (folder / f"{deal}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return deals

    def report(self) -> tuple[list[str], list[dict]]:
        """How often the reader was wrong, by type of entry, in the deals drawn at random that a person checked in full and signed off.
        An entry that was given another type is wrong in the one type and missed in the other. A changed note is no error."""
        deals = [row["deal"] for row in self.list() if row["whole"] and row["signed_by"]]
        rows = {kind: {"type": kind, "checked": 0, "corrected": 0, "missed": 0, "deals": Counter()} for kind in (*fmt.EVENTS, "bidder")}
        with self.open() as db:
            for deal in deals:
                first = db.execute("SELECT doc FROM versions WHERE deal = ? AND who = 'reader' ORDER BY n DESC LIMIT 1", (deal,)).fetchone()
                docs = [json.loads(row["doc"]) for row in (first, self.current(db, deal))]
                read, final = ({(e["id"], e["type"]): e | {"note": ""} for e in doc["events"]} | {(b["id"], "bidder"): b | {"note": ""} for b in doc["bidders"]} for doc in docs)
                for key in read | final:
                    row, wrong = rows[key[1]], read.get(key) != final.get(key)
                    row["checked"] += key in read
                    row["corrected"] += key in read and wrong
                    row["missed"] += key not in read
                    row["deals"][deal] += wrong
        rows["all entries"] = {"type": "all entries", **{key: sum(row[key] for row in rows.values()) for key in ("checked", "corrected", "missed")},
                               "deals": sum((row["deals"] for row in rows.values()), Counter())}
        for row in rows.values():
            errors, entries = row["corrected"] + row["missed"], row["checked"] + row["missed"]
            row |= {"rate": errors / entries, "at_most": highest_rate(errors, entries)} if entries else {}
        return deals, [row for row in rows.values() if "rate" in row]

    def backup(self, folder: Path, keep: int = 60) -> Path:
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


def report_text(deals: list[str], rows: list[dict]) -> str:
    lines = [f"Deals drawn at random, checked in full and signed off: {len(deals)}", "", "type of entry   checked  corrected  missed  error rate  at most*  deals behind the errors"]
    for row in rows:
        behind = ", ".join(f"{deal} {n}" for deal, n in row["deals"].most_common() if n)
        lines.append(f"{row['type']:<14}{row['checked']:>9}{row['corrected']:>11}{row['missed']:>8}{row['rate']:>12.1%}{row['at_most']:>10.1%}  {behind}".rstrip())
    return "\n".join([*lines, "", "* The true rate is below this with 95% confidence, if errors do not cluster in a few deals. Missed entries count as errors. An entry that was only moved does not."])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("database", type=Path)
    parser.add_argument("do", choices=("import", "report", "export", "backup"))
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--spot", type=float, default=1.0, metavar="SHARE", help="share of the deals that a person checks, drawn at random (default 1: all of them)")
    parser.add_argument("--filings", action="append", type=Path, help="folder with filings and their MANIFEST.csv (repeatable, default raw_filing)")
    args = parser.parse_args(argv)
    if not args.paths and args.do != "report":
        parser.error("name the ledgers to import, or the folder to write to")
    ledgers = Ledgers(args.database, fetch_filing.filings(args.filings or [fetch_filing.RAW]))
    if args.do == "import":
        for path in args.paths:
            print(f"{path.stem}: {ledgers.add(path, args.spot)}")
    elif args.do == "report":
        print(report_text(*ledgers.report()))
    elif args.do == "export":
        print(f"{len(ledgers.export(args.paths[0]))} ledgers written")
    else:
        print(ledgers.backup(args.paths[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
