#!/usr/bin/env python3
"""Fetch merger filings from SEC EDGAR, using the links in ref/seed.csv, and record each in a manifest.

    python3 _dev/tools/fetch_filing.py penford stec                # fetch into raw_filing/
    python3 _dev/tools/fetch_filing.py --dir FOLDER penford        # or into FOLDER/penford/
    python3 _dev/tools/fetch_filing.py --verify                    # compare every filing with EDGAR's copy

A tender offer (SC TO-T) saves its offer-to-purchase exhibit instead of the cover form.
"""
import argparse
import contextlib
import csv
import fcntl
import gzip
import hashlib
import html
import http.client
import io
import os
import re
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "ref" / "seed.csv"
RAW = ROOT / "raw_filing"
MANIFEST_FIELDS = ["file", "deal", "form_type", "date_filed", "source_url", "document", "fetched_utc", "bytes", "sha256"]
USER_AGENT = os.environ.get("SEC_USER_AGENT", "Austin Li junyu.li.24@ucl.ac.uk")
MIN_GAP = 0.25  # seconds between requests, inside SEC's limit of ten a second


class FetchError(Exception):
    pass


# ── EDGAR ────────────────────────────────────────────────────────────────────


def get(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    for attempt in range(3):
        time.sleep(MIN_GAP + 5 * attempt)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
                return gzip.decompress(body) if response.headers.get("Content-Encoding") == "gzip" else body
        except (OSError, http.client.HTTPException, EOFError) as exc:
            if attempt == 2 or getattr(exc, "code", 503) not in (429, 500, 502, 503):
                raise FetchError(f"{url}: {exc}") from exc


ARCHIVE = r"https://www\.sec\.gov/Archives/edgar/data/(\d+)/"
SUBMISSION_LINK = re.compile(ARCHIVE + r"(?:\d{18}/)?(\d{10}-\d{2}-\d{6})(?:-index\.html?|\.txt)")
DOCUMENT_LINK = re.compile(ARCHIVE + r"(\d{10})(\d{2})(\d{6})/([A-Za-z0-9][A-Za-z0-9._-]*)")


def submission_link(url):
    """The complete submission (.txt) behind an EDGAR archive link, and the document it names, if any."""
    url = re.split(r"[?#]", url.strip())[0].replace("http://", "https://", 1)
    if m := SUBMISSION_LINK.fullmatch(url):
        return f"https://www.sec.gov/Archives/edgar/data/{m[1]}/{m[2]}.txt", None
    if m := DOCUMENT_LINK.fullmatch(url):
        return f"https://www.sec.gov/Archives/edgar/data/{m[1]}/{m[2]}-{m[3]}-{m[4]}.txt", m[5]
    raise FetchError("not an EDGAR filing link: use a filing index (…-index.htm), a complete submission (.txt) "
                     "or a document under https://www.sec.gov/Archives/edgar/data/")


def index_link(url):
    return submission_link(url)[0].removesuffix(".txt") + "-index.htm"


# ── A submission and its documents ───────────────────────────────────────────

DOCUMENT_RE = re.compile(rb"<DOCUMENT>[ \t]*\r?\n<TYPE>([^\r\n]*)\r?\n.*?</DOCUMENT>", re.S)
BACKGROUND = re.compile(r"background\s+of\s+the\s+(?:merger|offer|transaction|proposed|acquisition)", re.I)


def _blocks(data):
    """Each document of a submission: what its header says, and its bytes as EDGAR filed them."""
    for match in DOCUMENT_RE.finditer(data):
        block = match[0] + b"\n"

        def tag(name):
            found = re.search(rb"<" + name + rb">([^\r\n]*)", block)
            return found[1].decode("latin-1").strip() if found else ""

        yield {"type": match[1].decode("latin-1").strip(), "filename": tag(b"FILENAME"),
               "description": tag(b"DESCRIPTION"), "bytes": len(block),
               "html": tag(b"FILENAME").lower().endswith((".htm", ".html"))}, block


def _has_background(block):
    return bool(BACKGROUND.search(html.unescape(re.sub(r"<[^>]*>", " ", block.decode("utf-8", "replace")))))


def parse_submission(data):
    header = data.split(b"<DOCUMENT>", 1)[0].decode("latin-1")

    def value(key, text=header):
        found = re.search(rf"^\s*{key}:\s*(.+?)\s*$", text, re.M)
        return found[1] if found else ""

    def company(role):
        section = re.search(rf"^{role}:[ \t]*\r?$(.*?)(?=^\S|\Z)", header, re.M | re.S)
        return value("COMPANY CONFORMED NAME", section[1]) if section else ""

    filed = value("FILED AS OF DATE")
    return {
        "form_type": value("CONFORMED SUBMISSION TYPE"),
        "date_filed": f"{filed[:4]}-{filed[4:6]}-{filed[6:8]}" if re.fullmatch(r"\d{8}", filed) else "",
        "subject_company": company("SUBJECT COMPANY"),
        "filer": company("FILER") or company("FILED BY"),
        "documents": [{**entry, "background": entry["html"] and _has_background(block)} for entry, block in _blocks(data)],
    }


def default_document(documents, form_type):
    """The document that tells the deal's story, or None if that is unclear.

    In a tender offer it is the offer to purchase: the longest (a) exhibit with a background section.
    The letters, notices and advertisements beside it are short, and the merger agreement has none.
    """
    form = form_type.strip().upper()
    pages = [d for d in documents if d["html"]]
    if form == "SC TO-T":
        exhibits = [d for d in pages if d["background"] and re.match(r"EX-(99)?[-.]?\(?A|EX-99(\.1)?$", d["type"].upper())]
        return max(exhibits, key=lambda d: d["bytes"])["filename"] if exhibits else None
    proxies = [d for d in pages if form in ("DEFM14A", "PREM14A") and d["type"].upper() == form]
    return proxies[0]["filename"] if len(proxies) == 1 else None


def document_bytes(data, filename):
    found = [block for entry, block in _blocks(data) if entry["filename"] == filename]
    if len(found) != 1:
        raise FetchError(f"expected one document named {filename}, found {len(found)}")
    return found[0]


# ── The filing store ─────────────────────────────────────────────────────────


def read_csv(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def filings(folders):
    """{deal: (path, manifest row)} for every filing in the folders' manifests."""
    found = {}
    for folder in map(Path, folders):
        if not (folder / "MANIFEST.csv").is_file():
            raise FetchError(f"{folder} has no MANIFEST.csv")
        for row in read_csv(folder / "MANIFEST.csv"):
            deal = row["deal"]
            if deal in found:
                raise FetchError(f"{deal} has two manifest rows: {found[deal][0]} and {folder / row['file']}")
            # raw_filing/ is flat. Other stores keep a folder per deal and may use EDGAR's own file name.
            places = [base / name for base in (folder, folder / deal) for name in (row["file"], row["document"])]
            found[deal] = next((path for path in places if path.is_file()), places[0]), row
    return found


def problem(path, row):
    """Why a stored filing cannot be trusted, or None if its bytes match the manifest."""
    if not path.is_file():
        return f"{row['file']}: missing"
    if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"].strip().lower():
        return f"{row['file']}: its bytes differ from the manifest"
    return None


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name, delete=False) as handle:
        partial = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            partial.chmod(0o644)
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)


def upsert_manifest(manifest, entry):
    """Add or replace one row. The lock keeps the cockpit and a command line from losing each other's rows."""
    manifest = Path(manifest)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest.with_name(manifest.name + ".lock"), "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = [r for r in read_csv(manifest) if r["file"] != entry["file"] and r["deal"] != entry["deal"]]
        rows = sorted([*rows, entry], key=lambda r: r["file"])
        text = io.StringIO(newline="")
        writer = csv.DictWriter(text, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        atomic_write(manifest, text.getvalue().encode("utf-8"))


def fetch(seed, folder):
    """Save one deal's filing and its manifest row. A filing already there is checked, never replaced."""
    deal, form, date = seed["deal"], seed["form_type"], seed["date_filed"]
    if seed["status"] != "ok":
        raise FetchError(f"{deal}: its row in ref/seed.csv needs review first ({seed['status']})")
    name = f"{deal}_{date}_{form.replace(' ', '')}.htm"
    path = folder / name if folder == RAW else folder / deal / name
    recorded = next((r for r in read_csv(folder / "MANIFEST.csv") if r["file"] == name), None)
    if path.exists() and recorded:
        if trouble := problem(path, recorded):
            raise FetchError(trouble)
        return f"{name}: already present, hash verified"
    url, _ = submission_link(seed["index_url"])
    data = get(url)
    submission = parse_submission(data)
    if submission["date_filed"] != date:
        raise FetchError(f"{deal}: EDGAR dates {url} {submission['date_filed']}, not {date}")
    document = default_document(submission["documents"], form)
    if document is None:
        raise FetchError(f"{deal}: cannot tell which document of {url} is the {form}; add the deal in the cockpit")
    content = document_bytes(data, document)
    if path.exists() and path.read_bytes() != content:
        raise FetchError(f"{name}: an unrecorded file differs from EDGAR's copy; move it away first")
    atomic_write(path, content)
    upsert_manifest(folder / "MANIFEST.csv", dict(
        file=name, deal=deal, form_type=form, date_filed=date, source_url=url, document=document,
        fetched_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        bytes=len(content), sha256=hashlib.sha256(content).hexdigest()))
    return f"{name}: saved, {len(content)} bytes"


def verify(path, row):
    """Compare a stored filing with its manifest and with EDGAR's copy today."""
    if trouble := problem(path, row):
        raise FetchError(trouble)
    remote = document_bytes(get(row["source_url"]), row["document"])
    if hashlib.sha256(remote).hexdigest() != row["sha256"]:
        raise FetchError(f"{row['file']}: EDGAR's copy differs from the manifest")
    return f"{row['file']}: ok"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("deals", nargs="*", help="short names from the deal column of ref/seed.csv")
    parser.add_argument("--verify", action="store_true", help="download every filing in the manifest again and compare")
    parser.add_argument("--dir", type=Path, default=Path(os.environ.get("SEC_FILINGS_DIR") or RAW), help="filing store")
    args = parser.parse_args()
    folder = args.dir.resolve()
    if args.verify:
        jobs = [(verify, *item) for item in filings([folder]).values()]
    else:
        seed = {row["deal"]: row for row in read_csv(SEED)}
        if unknown := [deal for deal in args.deals if deal not in seed]:
            parser.error(f"not in ref/seed.csv: {', '.join(unknown)}")
        jobs = [(fetch, seed[deal], folder) for deal in args.deals]
    if not jobs:
        parser.error("name at least one deal, or use --verify")
    failed = False
    for job, *job_args in jobs:
        try:
            print(job(*job_args))
        except FetchError as exc:
            failed = True
            print(f"FAILED {exc}", file=sys.stderr)
    return failed


if __name__ == "__main__":
    sys.exit(main())
