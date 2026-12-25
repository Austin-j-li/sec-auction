#!/usr/bin/env python3
"""Fetch merger filings from SEC EDGAR, using the links in ref/seed.csv, and record each in a manifest.

    python3 _dev/tools/fetch_filing.py penford stec                # fetch into raw_filing/
    python3 _dev/tools/fetch_filing.py --dir FOLDER penford        # or into FOLDER/penford/

A tender offer (SC TO-T) saves its offer-to-purchase exhibit instead of the cover form.
"""
import argparse
import csv
import gzip
import hashlib
import html
import http.client
import io
import os
import re
import sys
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


# ── The document that tells the story ───────────────────────────────────────

DOCUMENT = re.compile(rb"<DOCUMENT>[ \t]*\r?\n<TYPE>([^\r\n]*)\r?\n.*?</DOCUMENT>", re.S)
BACKGROUND = re.compile(r"background\s+of\s+(?:the\s+)?(?:merger|offer|transaction|proposed|acquisition)", re.I)


def story(data, form):
    """The name and the bytes of the document that tells the deal's story, as EDGAR filed it.

    In a tender offer it is the offer to purchase: the longest (a) exhibit with a background section.
    The letters, notices and advertisements beside it are short, and the merger agreement has none.
    """
    found = []
    for match in DOCUMENT.finditer(data):
        kind, name = match[1].decode("latin-1").strip().upper(), re.search(rb"<FILENAME>([^\r\n]*)", match[0])
        if name and name[1].strip().lower().endswith((b".htm", b".html")):
            found.append((kind, name[1].decode("latin-1").strip(), match[0] + b"\n"))
    if form == "SC TO-T":
        text = lambda block: html.unescape(re.sub(r"<[^>]*>", " ", block.decode("utf-8", "replace")))  # noqa: E731
        exhibits = [d for d in found if re.match(r"EX-(99)?[-.]?(12)?\(?A|EX-99(\.1)?$", d[0]) and BACKGROUND.search(text(d[2]))]
        found = sorted(exhibits, key=lambda d: len(d[2]))[-1:]
    else:
        found = [d for d in found if d[0] == form]
    if len(found) != 1:
        raise FetchError(f"cannot tell which document is the {form}; save it by hand and add its row to MANIFEST.csv")
    return found[0][1:]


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
            nested = folder / deal / row["file"]  # raw_filing/ is flat, and other stores keep a folder per deal
            found[deal] = nested if nested.is_file() else folder / row["file"], row
    return found


def problem(path, row):
    """Why a stored filing cannot be trusted, or None if its bytes match the manifest."""
    if not path.is_file():
        return f"{row['file']}: missing"
    if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"].strip().lower():
        return f"{row['file']}: its bytes differ from the manifest"
    return None


def save(path, data):
    """Replace the file in one step, so that nobody reads half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)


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
    url = seed["index_url"].replace("-index.htm", ".txt")  # the complete submission behind EDGAR's index page
    data = get(url)
    filed = re.search(rb"^\s*FILED AS OF DATE:\s*(\d{8})\s*$", data.split(b"<DOCUMENT>", 1)[0], re.M)
    if not filed or filed[1].decode() != date.replace("-", ""):
        raise FetchError(f"{deal}: EDGAR does not date {url} {date}")
    document, content = story(data, form)
    if path.exists() and path.read_bytes() != content:
        raise FetchError(f"{name}: an unrecorded file differs from EDGAR's copy; move it away first")
    save(path, content)
    rows = [r for r in read_csv(folder / "MANIFEST.csv") if r["deal"] != deal] + [dict(
        file=name, deal=deal, form_type=form, date_filed=date, source_url=url, document=document,
        fetched_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        bytes=len(content), sha256=hashlib.sha256(content).hexdigest())]
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, MANIFEST_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(sorted(rows, key=lambda r: r["file"]))
    save(folder / "MANIFEST.csv", text.getvalue().encode())
    return f"{name}: saved, {len(content)} bytes"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("deals", nargs="+", help="short names from the deal column of ref/seed.csv")
    parser.add_argument("--dir", type=Path, default=RAW, help="filing store")
    args = parser.parse_args()
    seed = {row["deal"]: row for row in read_csv(SEED)}
    if unknown := [deal for deal in args.deals if deal not in seed]:
        parser.error(f"not in ref/seed.csv: {', '.join(unknown)}")
    failed = False
    for deal in args.deals:
        try:
            print(fetch(seed[deal], args.dir.resolve()))
        except FetchError as exc:
            failed = True
            print(f"FAILED {exc}", file=sys.stderr)
    return failed


if __name__ == "__main__":
    sys.exit(main())
