#!/usr/bin/env python3
"""Fetch merger filings from SEC EDGAR into raw_filing/, using ref/seed.csv.

    python3 _dev/tools/fetch_filing.py penford stec     # fetch these deals
    python3 _dev/tools/fetch_filing.py --list penf      # show seed rows matching "penf"
    python3 _dev/tools/fetch_filing.py --verify         # re-download every filing in the manifest and compare

For each deal the script downloads the filing's complete submission text file,
cuts out the main document (the one whose type equals the seed's form type) and
saves its bytes unchanged as raw_filing/<deal>_<date filed>_<FORM>.htm. Every saved file gets a
line in raw_filing/MANIFEST.csv (source link, time, size, SHA-256). Files already
present are left alone unless --force is given.

For tender offers (SC TO-T), the offer-to-purchase exhibit EX-99.(A)(1)(A)
is saved instead of the cover form. Seed rows marked "review" are refused.

Standard library only. SEC asks for a named User-Agent and at most 10 requests
a second; this script makes at most 4.
"""
import argparse
import contextlib
import csv
import gzip
import hashlib
import html
import http.client
import io
import os
import re
import sys
import tempfile
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timezone
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "ref" / "seed.csv"
RAW = ROOT / "raw_filing"
MANIFEST = RAW / "MANIFEST.csv"
MANIFEST_FIELDS = ["file", "deal", "form_type", "date_filed", "source_url", "document", "fetched_utc", "bytes", "sha256"]

USER_AGENT = os.environ.get("SEC_USER_AGENT", "Austin Li junyu.li.24@ucl.ac.uk")
MIN_GAP = 0.25  # seconds between requests
_last_request = [0.0]


class FetchError(Exception):
    pass


def _decompress_body(raw, encoding):
    enc = (encoding or "").strip().lower()
    if not enc or enc == "identity":
        return raw
    if enc in ("gzip", "x-gzip"):
        return gzip.decompress(raw)
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def get(url):
    wait = _last_request[0] + MIN_GAP - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "gzip, deflate",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                headers = getattr(resp, "headers", None)
                encoding = headers.get("Content-Encoding", "") if headers is not None else ""
            return _decompress_body(raw, encoding)
        except (OSError, http.client.HTTPException, EOFError, zlib.error) as e:
            code = getattr(e, "code", None)
            if attempt == 2 or (code is not None and code not in (429, 500, 502, 503)):
                raise FetchError("%s: %s" % (url, e))
            time.sleep(5 * (attempt + 1))
        finally:
            _last_request[0] = time.monotonic()


DOCUMENT_RE = re.compile(rb"<DOCUMENT>[ \t]*\r?\n<TYPE>([^\r\n]*)\r?\n.*?</DOCUMENT>", re.S)
ARCHIVE = r"https://www\.sec\.gov/Archives/edgar/data/(\d+)/"
INDEX_LINK = re.compile(ARCHIVE + r"(?:\d{18}/)?(\d{10}-\d{2}-\d{6})-index\.html?$")
SUBMISSION_LINK = re.compile(ARCHIVE + r"(?:\d{18}/)?(\d{10}-\d{2}-\d{6})\.txt$")
DOCUMENT_LINK = re.compile(ARCHIVE + r"(\d{18})/([A-Za-z0-9][A-Za-z0-9._-]*)$")
BACKGROUND = re.compile(r"background\s+of\s+the\s+(?:merger|offer|transaction|proposed|acquisition)", re.I)


def submission_link(url):
    """Return (complete submission link, document name or None) for an EDGAR archive link.

    Accepts a filing index page, the complete submission text file, or one document
    in the filing's folder. Anything else raises FetchError.
    """
    url = (url or "").strip().split("#")[0].split("?")[0].replace("http://", "https://", 1)
    for pattern in (INDEX_LINK, SUBMISSION_LINK):
        m = pattern.match(url)
        if m:
            return "https://www.sec.gov/Archives/edgar/data/%s/%s.txt" % m.groups(), None
    m = DOCUMENT_LINK.match(url)
    if m:
        cik, folder, name = m.groups()
        accession = "%s-%s-%s" % (folder[:10], folder[10:12], folder[12:])
        return "https://www.sec.gov/Archives/edgar/data/%s/%s.txt" % (cik, accession), name
    raise FetchError("not an EDGAR filing link: use a filing index (…-index.htm), a complete submission (.txt) "
                     "or a document under https://www.sec.gov/Archives/edgar/data/")


def index_link(url):
    """Derive an EDGAR filing index URL from a complete submission URL without fetching it."""
    normalized = (url or "").strip().split("#")[0].split("?")[0].replace("http://", "https://", 1)
    match = SUBMISSION_LINK.fullmatch(normalized)
    if not match:
        raise FetchError(f"not an EDGAR complete submission link (.txt): {url}")
    return "https://www.sec.gov/Archives/edgar/data/%s/%s-index.htm" % match.groups()


_OTP_PRIMARY_TYPE_RE = re.compile(
    r"^EX[-.\s_]*(?:99[-.\s_]*)?(?:\(A\)|A)[-.\s_]*(?:\(1\)|1)[-.\s_]*(?:\(A\)|A|\(I\)|I|\(1\)|1)$",
    re.I,
)
_OTP_A1_TYPE_RE = re.compile(
    r"^EX[-.\s_]*(?:99[-.\s_]*)?(?:\(A\)|A)[-.\s_]*(?:\(1\)|1)$",
    re.I,
)
_OTP_GENERIC_EX_TYPE_RE = re.compile(
    r"^EX[-.\s_]*(?:99(?:[-.\s_]*(?:1|\(A\)|A))?|\(A\)|A)$",
    re.I,
)
_OTP_ANY_EX_TYPE_RE = re.compile(r"^EX[-.\s_]*(?:99|\(A\)|A)\b", re.I)
_OTP_PRIMARY_FILE_RE = re.compile(
    r"(?:ex(?:hibit)?[-._]*99[-._]*|ex(?:hibit)?[-._]*)\(?a\)?[-._]*\(?1\)?[-._]*\(?(?:a|i|1)\)?(?=[._-]|$)",
    re.I,
)
_OTP_FILE_WORDS_RE = re.compile(r"offer[-._]*to[-._]*purchase", re.I)
_OTP_DESC_RE = re.compile(r"\boffer\s+to\s+purchase\b", re.I)
_NON_OTP_DESC_RE = re.compile(
    r"\b(?:letter\s+of\s+transmittal|notice\s+of\s+guaranteed\s+delivery|"
    r"letter\s+to\s+(?:brokers|clients|dealers)|summary\s+advertisement|press\s+release|"
    r"guidelines\s+for\s+certification|form\s+w-?9|supplement\s+to\s+offer)\b",
    re.I,
)
_NON_OTP_FILE_RE = re.compile(
    r"(?:ex(?:hibit)?[-._]*(?:99[-._]*)?)\(?a\)?[-._]*\(?1\)?[-._]*"
    r"\(?(?:[b-hj-z]|ii+|iv|v|vi+|2|3|4|5|6|7|8|9)\)?(?=[._-]|$)"
    r"|transmittal|guaranteed[-._]*delivery|summary[-._]*ad",
    re.I,
)
_MANIFEST_THREAD_LOCK = threading.Lock()


def _header_value(header, key):
    m = re.search(r"^\s*" + re.escape(key) + r":\s*(.+?)\s*$", header, re.M)
    return m.group(1) if m else ""


def _tag_value(block, tag, encoding="latin-1"):
    m = re.search(rb"<" + tag + rb">([^\r\n]*)\r?\n", block)
    return m.group(1).decode(encoding, "replace").strip() if m else ""


def _has_background(block):
    text = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", block.decode("utf-8", "replace"))).split())
    return bool(BACKGROUND.search(text))


def parse_submission(data):
    """The header and document list of a complete submission text file."""
    head = data.split(b"<DOCUMENT>", 1)[0].decode("latin-1")
    filed = _header_value(head, "FILED AS OF DATE")
    names = {}
    for section in ("SUBJECT COMPANY", "FILER", "FILED BY"):
        m = re.search(r"^" + section + r":[ \t]*\r?$(.*?)(?=^\S|\Z)", head, re.M | re.S)
        if m:
            names[section] = _header_value(m.group(1), "COMPANY CONFORMED NAME")
    documents = []
    for m in DOCUMENT_RE.finditer(data):
        block = m.group(0)
        name = _tag_value(block, b"FILENAME")
        is_html = name.lower().endswith((".htm", ".html"))
        documents.append({"type": m.group(1).decode("latin-1").strip(), "filename": name,
                          "description": _tag_value(block, b"DESCRIPTION"),
                          "bytes": len(block) + 1, "html": is_html,
                          "background": _has_background(block) if is_html else False})
    return {
        "form_type": _header_value(head, "CONFORMED SUBMISSION TYPE"),
        "date_filed": "%s-%s-%s" % (filed[:4], filed[4:6], filed[6:8]) if re.fullmatch(r"\d{8}", filed) else "",
        "subject_company": names.get("SUBJECT COMPANY", ""),
        "filer": names.get("FILER", "") or names.get("FILED BY", ""),
        "documents": documents,
    }


def _is_non_otp(doc):
    desc = doc.get("description") or ""
    stem = Path(doc.get("filename") or "").stem
    return bool(_NON_OTP_DESC_RE.search(desc) or _NON_OTP_FILE_RE.search(stem))


def _narrow_sc_to_t(candidates, *, require_positive=False):
    clean = [d for d in candidates if not _is_non_otp(d)]
    pool = clean or ([] if require_positive else candidates)
    if not pool:
        return None
    if len(pool) == 1 and not require_positive:
        return pool[0]

    def has_desc(d):
        return bool(_OTP_DESC_RE.search(d.get("description") or ""))

    def has_file(d):
        stem = Path(d.get("filename") or "").stem
        return bool(_OTP_PRIMARY_FILE_RE.search(stem) or _OTP_FILE_WORDS_RE.search(stem))

    def has_bg(d):
        if "background" in d:
            return bool(d["background"])
        return _has_background(d["_block"]) if "_block" in d else False

    for predicate in (
        lambda d: has_desc(d) and has_file(d),
        has_desc,
        has_file,
        has_bg,
    ):
        hits = [d for d in pool if predicate(d)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            pool = hits
    return None


def _select_sc_to_t_exhibit(documents):
    """Select the primary Offer to Purchase HTML exhibit for an SC TO-T submission."""
    html_docs = [d for d in documents if d.get("html")]
    tier1 = [d for d in html_docs if _OTP_PRIMARY_TYPE_RE.match((d.get("type") or "").strip())]
    if len(tier1) == 1:
        return tier1[0]
    if len(tier1) > 1:
        return _narrow_sc_to_t(tier1)

    tier2 = [d for d in html_docs if _OTP_A1_TYPE_RE.match((d.get("type") or "").strip()) and not _is_non_otp(d)]
    if len(tier2) == 1:
        return tier2[0]
    if len(tier2) > 1:
        return _narrow_sc_to_t(tier2, require_positive=True)

    tier3 = [d for d in html_docs if _OTP_GENERIC_EX_TYPE_RE.match((d.get("type") or "").strip()) and not _is_non_otp(d)]
    if tier3:
        return _narrow_sc_to_t(tier3, require_positive=True)
    return None


def default_document(documents, form_type):
    """The main document by the seed rule, or None when the rule does not pick exactly one."""
    form = (form_type or "").strip().upper()
    if form == "SC TO-T":
        chosen = _select_sc_to_t_exhibit(documents)
        return chosen["filename"] if chosen else None
    if form in ("DEFM14A", "PREM14A"):
        hits = [d["filename"] for d in documents if (d.get("type") or "").strip().upper() == form and d.get("html")]
        return hits[0] if len(hits) == 1 else None
    return None


def document_bytes(data, filename):
    """The saved bytes of one named document: its <DOCUMENT> block and a newline."""
    hits = [m.group(0) + b"\n" for m in DOCUMENT_RE.finditer(data)
            if _tag_value(m.group(0), b"FILENAME") == filename]
    if len(hits) != 1:
        raise FetchError("expected one document named %s, found %d" % (filename, len(hits)))
    return hits[0]


def main_document(index_url, form_type, document=None, *, date_filed=None):
    """Return (submission link, document name, document bytes) for the selected document.

    The document is cut out of the filing's complete submission text file, not
    downloaded as a web page: EDGAR adds a tracking script to the HTML pages it
    serves, so a page download is not the filing as filed. The text file is
    served untouched, and a document block from it equals the served page minus
    that script. Tender offers use the offer-to-purchase exhibit. If a manifest
    filename is supplied, require that exact document as well as its type.
    """
    form = (form_type or "").strip().upper()
    url = re.sub(r"-index\.html?$", ".txt", index_url)
    text = get(url)
    if date_filed:
        filed = _header_value(text.split(b"<DOCUMENT>", 1)[0].decode("latin-1"), "FILED AS OF DATE")
        if filed and filed != date_filed.replace("-", ""):
            raise FetchError(f"EDGAR filed date {filed} differs from the assigned date {date_filed} for {url}")
    entries = []
    for m in DOCUMENT_RE.finditer(text):
        block = m.group(0)
        doc_type = m.group(1).decode("ascii", "replace").strip()
        name = _tag_value(block, b"FILENAME", encoding="ascii")
        entries.append({
            "type": doc_type,
            "filename": name,
            "description": _tag_value(block, b"DESCRIPTION", encoding="ascii"),
            "html": name.lower().endswith((".htm", ".html")),
            "_block": block,
        })

    if document:
        hits = [
            d for d in entries
            if d["filename"] == document
            and (_OTP_ANY_EX_TYPE_RE.match(d["type"]) if form == "SC TO-T" else d["type"].upper() == form)
        ]
        if len(hits) != 1:
            wanted = ("SC TO-T exhibit" if form == "SC TO-T" else form_type) + " named " + document
            raise FetchError("%s: expected one %s document, found %d" % (url, wanted, len(hits)))
        chosen = hits[0]
    elif form == "SC TO-T":
        chosen = _select_sc_to_t_exhibit(entries)
        if chosen is None:
            ex_count = sum(1 for d in entries if d["html"] and _OTP_ANY_EX_TYPE_RE.match(d["type"]))
            raise FetchError("%s: expected one SC TO-T Offer to Purchase exhibit, found %d candidate(s)" % (url, ex_count))
    else:
        hits = [d for d in entries if d["type"].upper() == form]
        if len(hits) != 1:
            raise FetchError("%s: expected one %s document, found %d" % (url, form_type, len(hits)))
        chosen = hits[0]

    name = chosen["filename"]
    if not chosen["html"]:
        raise FetchError("%s: main document is not HTML (%s)" % (url, name or "no name"))
    return url, name, chosen["_block"] + b"\n"


def read_csv(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temporary.chmod(0o644)  # NamedTemporaryFile makes 0600
            for attempt in range(5):
                try:
                    temporary.replace(path)
                    break
                except PermissionError:
                    if os.name != "nt" or attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        finally:
            temporary.unlink(missing_ok=True)


@contextlib.contextmanager
def manifest_lock(manifest_path, timeout=30.0):
    """Cross-platform sidecar lock guarding concurrent MANIFEST.csv updates."""
    manifest_path = Path(manifest_path)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = manifest_path.with_name(manifest_path.name + ".lock")
    with _MANIFEST_THREAD_LOCK:
        with open(lock_path, "a+b") as handle:
            if os.name == "nt":
                deadline = time.monotonic() + timeout
                while True:
                    handle.seek(0)
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise FetchError("%s: timed out waiting for manifest lock" % manifest_path)
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    handle.seek(0)
                    with contextlib.suppress(OSError):
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_manifest_unlocked(rows, manifest_path):
    rows.sort(key=lambda r: r["file"])
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    manifest_path = Path(manifest_path)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(manifest_path, buffer.getvalue().encode("utf-8"))


def write_manifest(rows, manifest_path=MANIFEST):
    with manifest_lock(manifest_path):
        _write_manifest_unlocked(rows, manifest_path)


def upsert_manifest(manifest_path, entry):
    """Add or update one manifest row (keyed by file/deal) atomically in manifest_path."""
    manifest_path = Path(manifest_path)
    with manifest_lock(manifest_path):
        rows = read_csv(manifest_path)
        rows = [r for r in rows if r.get("file") != entry["file"] and r.get("deal") != entry["deal"]]
        rows.append({k: entry[k] for k in MANIFEST_FIELDS})
        _write_manifest_unlocked(rows, manifest_path)
        return rows


def filing_path_for(raw_dir, deal, filename, *, nested=None):
    """Canonical filing path: flat under raw_filing/, nested <dir>/<deal>/<file> under external/RDSS dirs."""
    use_nested = (Path(raw_dir).resolve() != RAW.resolve()) if nested is None else bool(nested)
    return (Path(raw_dir) / deal / filename) if use_nested else (Path(raw_dir) / filename)


def fetch(seed_row, manifest, force, raw_dir=RAW, manifest_path=None, *, nested=None):
    raw_dir = Path(raw_dir)
    manifest_path = (raw_dir / "MANIFEST.csv") if manifest_path is None else Path(manifest_path)
    deal = seed_row["deal"]
    if seed_row["status"] != "ok":
        raise FetchError("%s: seed row needs review first (%s)" % (deal, seed_row["status"]))
    name = "%s_%s_%s.htm" % (deal, seed_row["date_filed"], seed_row["form_type"].replace(" ", ""))
    path = filing_path_for(raw_dir, deal, name, nested=nested)
    path.parent.mkdir(parents=True, exist_ok=True)
    recorded = next((r for r in manifest if r["file"] == name), None)
    if recorded is None and manifest_path.exists():
        recorded = next((r for r in read_csv(manifest_path) if r["file"] == name), None)
    if path.exists() and recorded and not force:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != recorded["sha256"] or len(data) != int(recorded["bytes"]):
            raise FetchError("%s: local file differs from its manifest; inspect it or use --force to refetch" % name)
        return "%s: already present; local hash verified" % name

    url, document, data = main_document(seed_row["index_url"], seed_row["form_type"], date_filed=seed_row["date_filed"])
    if path.exists() and not force:  # a file from before the manifest: keep it, record what EDGAR has now
        if path.read_bytes() != data:
            raise FetchError("%s: differs from EDGAR's copy; rerun with --force to replace it" % name)
        note = "%s: existing file matches EDGAR byte for byte; recorded" % name
    else:
        atomic_write(path, data)
        note = "%s: saved, %d bytes" % (name, len(data))
    entry = {
        "file": name, "deal": deal, "form_type": seed_row["form_type"], "date_filed": seed_row["date_filed"],
        "source_url": url, "document": document, "fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
    }
    manifest[:] = upsert_manifest(manifest_path, entry)
    return note


def verify(manifest, raw_dir=RAW, *, nested=None):
    bad = 0
    for r in manifest:
        path = filing_path_for(raw_dir, r["deal"], r["file"], nested=nested)
        if not path.exists() and (Path(raw_dir) / r["file"]).is_file():
            path = Path(raw_dir) / r["file"]
        local = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        index_url = r["source_url"][:-len(".txt")] + "-index.htm"
        remote = hashlib.sha256(main_document(index_url, r["form_type"], r.get("document"),
                                              date_filed=r.get("date_filed"))[2]).hexdigest()
        ok = local == r["sha256"] == remote
        bad += not ok
        print("%-60s %s" % (r["file"], "ok" if ok else "MISMATCH (local %s, EDGAR %s)" % (
            "missing" if local is None else "same as manifest" if local == r["sha256"] else "changed",
            "same as manifest" if remote == r["sha256"] else "changed")))
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("deals", nargs="*", help="short names from the deal column of ref/seed.csv")
    ap.add_argument("--all-ok", action="store_true", help="fetch every 'ok' deal from ref/seed.csv")
    ap.add_argument("--list", metavar="TEXT", help="show seed rows whose short or target name contains TEXT")
    ap.add_argument("--verify", action="store_true", help="re-download every manifest entry and compare hashes")
    ap.add_argument("--force", action="store_true", help="replace files that are already present")
    default_dir = Path(os.environ["SEC_FILINGS_DIR"]) if os.environ.get("SEC_FILINGS_DIR") else RAW
    ap.add_argument("--dir", type=Path, default=default_dir, help="target filing directory (default: $SEC_FILINGS_DIR or raw_filing/; external/RDSS dirs use nested <dir>/<deal>/<file> layout)")
    layout = ap.add_mutually_exclusive_group()
    layout.add_argument("--nested", action="store_true", help="force nested <dir>/<deal>/<file> layout")
    layout.add_argument("--flat", action="store_true", help="force flat <dir>/<file> layout")
    args = ap.parse_args()

    raw_dir = args.dir.resolve()
    nested = True if args.nested else False if args.flat else None
    manifest_path = raw_dir / "MANIFEST.csv"
    seed = read_csv(SEED)
    if not seed:
        sys.exit("ref/seed.csv is missing; run _dev/tools/make_seed.py")
    manifest = read_csv(manifest_path)

    if args.list is not None:
        text = args.list.lower()
        for r in seed:
            if text in r["deal"] or text in r["target_name"].lower():
                print("%-34s %-8s %s  %s" % (r["deal"], r["form_type"], r["date_filed"], r["status"]))
        return
    if args.verify:
        sys.exit(1 if verify(manifest, raw_dir, nested=nested) else 0)
    targets = [r["deal"] for r in seed if r["status"] == "ok"] if args.all_ok else args.deals
    if not targets:
        ap.error("name at least one deal, or use --all-ok, --list or --verify")

    by_name = {r["deal"]: r for r in seed}
    failed = 0
    for deal in targets:
        try:
            if deal not in by_name:
                raise FetchError("%s: not in ref/seed.csv (try --list)" % deal)
            print(fetch(by_name[deal], manifest, args.force, raw_dir, manifest_path, nested=nested))
        except FetchError as e:
            failed += 1
            print("FAILED " + str(e), file=sys.stderr)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
