#!/usr/bin/env python3
"""Fetch merger filings from SEC EDGAR into raw_filing/, using ref/seed.csv.

    python3 _dev/tools/fetch_filing.py penford stec     # fetch these deals
    python3 _dev/tools/fetch_filing.py --list penf      # show seed rows matching "penf"
    python3 _dev/tools/fetch_filing.py --verify         # re-download every filing in the manifest and compare

Standard library only. Tender offers (SC TO-T) save the offer-to-purchase exhibit
instead of the cover form. Seed rows marked "review" are refused.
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
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "ref" / "seed.csv"
RAW = ROOT / "raw_filing"
MANIFEST = RAW / "MANIFEST.csv"
MANIFEST_FIELDS = ["file", "deal", "form_type", "date_filed", "source_url", "document", "fetched_utc", "bytes", "sha256"]
USER_AGENT = os.environ.get("SEC_USER_AGENT", "Austin Li junyu.li.24@ucl.ac.uk")
MIN_GAP = 0.25
_last_request = [0.0]
_MANIFEST_THREAD_LOCK = threading.Lock()


class FetchError(Exception):
    pass


def _decompress_body(raw, encoding):
    enc = (encoding or "").strip().lower()
    if enc in ("gzip", "x-gzip"):
        return gzip.decompress(raw)
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def get(url):
    if (wait := _last_request[0] + MIN_GAP - time.monotonic()) > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                enc = resp.headers.get("Content-Encoding", "") if getattr(resp, "headers", None) is not None else ""
            return _decompress_body(raw, enc)
        except (OSError, http.client.HTTPException, EOFError, zlib.error) as e:
            code = getattr(e, "code", None)
            if attempt == 2 or (code is not None and code not in (429, 500, 502, 503)):
                raise FetchError(f"{url}: {e}")
            time.sleep(5 * (attempt + 1))
        finally:
            _last_request[0] = time.monotonic()


DOCUMENT_RE = re.compile(rb"<DOCUMENT>[ \t]*\r?\n<TYPE>([^\r\n]*)\r?\n.*?</DOCUMENT>", re.S)
ARCHIVE = r"https://www\.sec\.gov/Archives/edgar/data/(\d+)/"
INDEX_LINK = re.compile(ARCHIVE + r"(?:\d{18}/)?(\d{10}-\d{2}-\d{6})-index\.html?$")
SUBMISSION_LINK = re.compile(ARCHIVE + r"(?:\d{18}/)?(\d{10}-\d{2}-\d{6})\.txt$")
DOCUMENT_LINK = re.compile(ARCHIVE + r"(\d{18})/([A-Za-z0-9][A-Za-z0-9._-]*)$")
BACKGROUND = re.compile(r"background\s+of\s+the\s+(?:merger|offer|transaction|proposed|acquisition)", re.I)

_OTP_PRIMARY_TYPE_RE = re.compile(r"^EX[-.\s_]*(?:99[-.\s_]*)?(?:\(A\)|A)[-.\s_]*(?:\(1\)|1)[-.\s_]*(?:\(A\)|A|\(I\)|I|\(1\)|1)$", re.I)
_OTP_A1_TYPE_RE = re.compile(r"^EX[-.\s_]*(?:99[-.\s_]*)?(?:\(A\)|A)[-.\s_]*(?:\(1\)|1)$", re.I)
_OTP_GENERIC_EX_TYPE_RE = re.compile(r"^EX[-.\s_]*(?:99(?:[-.\s_]*(?:1|\(A\)|A))?|\(A\)|A)$", re.I)
_OTP_ANY_EX_TYPE_RE = re.compile(r"^EX[-.\s_]*(?:99|\(A\)|A)\b", re.I)
_OTP_PRIMARY_FILE_RE = re.compile(r"(?:ex(?:hibit)?[-._]*99[-._]*|ex(?:hibit)?[-._]*)\(?a\)?[-._]*\(?1\)?[-._]*\(?(?:a|i|1)\)?(?=[._-]|$)", re.I)
_OTP_FILE_WORDS_RE = re.compile(r"offer[-._]*to[-._]*purchase", re.I)
_OTP_DESC_RE = re.compile(r"\boffer\s+to\s+purchase\b", re.I)
_NON_OTP_DESC_RE = re.compile(r"\b(?:letter\s+of\s+transmittal|notice\s+of\s+guaranteed\s+delivery|letter\s+to\s+(?:brokers|clients|dealers)|summary\s+advertisement|press\s+release|guidelines\s+for\s+certification|form\s+w-?9|supplement\s+to\s+offer)\b", re.I)
_NON_OTP_FILE_RE = re.compile(r"(?:ex(?:hibit)?[-._]*(?:99[-._]*)?)\(?a\)?[-._]*\(?1\)?[-._]*\(?(?:[b-hj-z]|ii+|iv|v|vi+|2|3|4|5|6|7|8|9)\)?(?=[._-]|$)|transmittal|guaranteed[-._]*delivery|summary[-._]*ad", re.I)


def _clean_url(url):
    return (url or "").strip().split("#")[0].split("?")[0].replace("http://", "https://", 1)


def submission_link(url):
    """Return (complete submission .txt URL, document filename or None) for an EDGAR archive link."""
    url = _clean_url(url)
    for pat in (INDEX_LINK, SUBMISSION_LINK):
        if m := pat.match(url):
            return f"https://www.sec.gov/Archives/edgar/data/{m[1]}/{m[2]}.txt", None
    if m := DOCUMENT_LINK.match(url):
        cik, folder, name = m.groups()
        return f"https://www.sec.gov/Archives/edgar/data/{cik}/{folder[:10]}-{folder[10:12]}-{folder[12:]}.txt", name
    raise FetchError("not an EDGAR filing link: use a filing index (…-index.htm), a complete submission (.txt) "
                     "or a document under https://www.sec.gov/Archives/edgar/data/")


def index_link(url):
    if m := SUBMISSION_LINK.fullmatch(_clean_url(url)):
        return f"https://www.sec.gov/Archives/edgar/data/{m[1]}/{m[2]}-index.htm"
    raise FetchError(f"not an EDGAR complete submission link (.txt): {url}")


def _header_value(header, key):
    m = re.search(r"^\s*" + re.escape(key) + r":\s*(.+?)\s*$", header, re.M)
    return m.group(1) if m else ""


def _tag_value(block, tag, encoding="latin-1"):
    m = re.search(rb"<" + tag + rb">([^\r\n]*)\r?\n", block)
    return m.group(1).decode(encoding, "replace").strip() if m else ""


def _has_background(block):
    plain = html.unescape(re.sub(r"<[^>]*>", " ", block.decode("utf-8", "replace")))
    return bool(BACKGROUND.search(" ".join(plain.split())))


def _iter_documents(data, *, encoding="latin-1", include_background=False):
    for m in DOCUMENT_RE.finditer(data):
        blk = m.group(0)
        name = _tag_value(blk, b"FILENAME", encoding=encoding)
        is_html = name.lower().endswith((".htm", ".html"))
        entry = {
            "type": m.group(1).decode(encoding, "replace").strip(), "filename": name,
            "description": _tag_value(blk, b"DESCRIPTION", encoding=encoding),
            "bytes": len(blk) + 1, "html": is_html, "_block": blk,
        }
        if include_background:
            entry["background"] = _has_background(blk) if is_html else False
        yield entry


def parse_submission(data):
    head = data.split(b"<DOCUMENT>", 1)[0].decode("latin-1")
    filed = _header_value(head, "FILED AS OF DATE")
    names = {}
    for sec in ("SUBJECT COMPANY", "FILER", "FILED BY"):
        if m := re.search(r"^" + sec + r":[ \t]*\r?$(.*?)(?=^\S|\Z)", head, re.M | re.S):
            names[sec] = _header_value(m.group(1), "COMPANY CONFORMED NAME")
    docs = [{k: v for k, v in d.items() if k != "_block"} for d in _iter_documents(data, include_background=True)]
    return {
        "form_type": _header_value(head, "CONFORMED SUBMISSION TYPE"),
        "date_filed": f"{filed[:4]}-{filed[4:6]}-{filed[6:8]}" if re.fullmatch(r"\d{8}", filed) else "",
        "subject_company": names.get("SUBJECT COMPANY", ""),
        "filer": names.get("FILER", "") or names.get("FILED BY", ""),
        "documents": docs,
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
    def has_desc(doc):
        return bool(_OTP_DESC_RE.search(doc.get("description") or ""))

    def has_file(doc):
        stem = Path(doc.get("filename") or "").stem
        return bool(_OTP_PRIMARY_FILE_RE.search(stem) or _OTP_FILE_WORDS_RE.search(stem))

    def has_bg(doc):
        if "background" in doc:
            return bool(doc["background"])
        return "_block" in doc and _has_background(doc["_block"])

    def has_desc_and_file(doc):
        return has_desc(doc) and has_file(doc)

    for pred in (has_desc_and_file, has_desc, has_file, has_bg):
        hits = [d for d in pool if pred(d)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            pool = hits
    return None


def _select_sc_to_t_exhibit(documents):
    html_docs = [d for d in documents if d.get("html")]
    tiers = (
        (_OTP_PRIMARY_TYPE_RE, False, False),
        (_OTP_A1_TYPE_RE, True, True),
        (_OTP_GENERIC_EX_TYPE_RE, True, True),
    )
    for pat, skip_non_otp, req_pos in tiers:
        tier = [
            d for d in html_docs
            if pat.match((d.get("type") or "").strip()) and (not skip_non_otp or not _is_non_otp(d))
        ]
        if len(tier) == 1 and pat is not _OTP_GENERIC_EX_TYPE_RE:
            return tier[0]
        if tier:
            return _narrow_sc_to_t(tier, require_positive=req_pos)
    return None


def default_document(documents, form_type):
    form = (form_type or "").strip().upper()
    if form == "SC TO-T":
        chosen = _select_sc_to_t_exhibit(documents)
        return chosen["filename"] if chosen else None
    if form in ("DEFM14A", "PREM14A"):
        hits = [d["filename"] for d in documents if (d.get("type") or "").strip().upper() == form and d.get("html")]
        return hits[0] if len(hits) == 1 else None
    return None


def document_bytes(data, filename):
    hits = [m.group(0) + b"\n" for m in DOCUMENT_RE.finditer(data) if _tag_value(m.group(0), b"FILENAME") == filename]
    if len(hits) != 1:
        raise FetchError(f"expected one document named {filename}, found {len(hits)}")
    return hits[0]


def main_document(index_url, form_type, document=None, *, date_filed=None):
    """Return (submission link, document name, document bytes) for the selected document.

    Cut from EDGAR's complete submission .txt file (not the web page, where EDGAR
    injects a tracking script). Tender offers select the offer-to-purchase exhibit.
    """
    form = (form_type or "").strip().upper()
    url = re.sub(r"-index\.html?$", ".txt", index_url)
    text = get(url)
    if date_filed:
        filed = _header_value(text.split(b"<DOCUMENT>", 1)[0].decode("latin-1"), "FILED AS OF DATE")
        if filed and filed != date_filed.replace("-", ""):
            raise FetchError(f"EDGAR filed date {filed} differs from the assigned date {date_filed} for {url}")
    entries = list(_iter_documents(text, encoding="ascii"))
    if document:
        hits = [
            d for d in entries
            if d["filename"] == document
            and (_OTP_ANY_EX_TYPE_RE.match(d["type"]) if form == "SC TO-T" else d["type"].upper() == form)
        ]
        if len(hits) != 1:
            wanted = f"{'SC TO-T exhibit' if form == 'SC TO-T' else form_type} named {document}"
            raise FetchError(f"{url}: expected one {wanted} document, found {len(hits)}")
        chosen = hits[0]
    elif form == "SC TO-T":
        chosen = _select_sc_to_t_exhibit(entries)
        if chosen is None:
            ex_count = sum(1 for d in entries if d["html"] and _OTP_ANY_EX_TYPE_RE.match(d["type"]))
            raise FetchError(f"{url}: expected one SC TO-T Offer to Purchase exhibit, found {ex_count} candidate(s)")
    else:
        hits = [d for d in entries if d["type"].upper() == form]
        if len(hits) != 1:
            raise FetchError(f"{url}: expected one {form_type} document, found {len(hits)}")
        chosen = hits[0]
    if not chosen["html"]:
        raise FetchError(f"{url}: main document is not HTML ({chosen['filename'] or 'no name'})")
    return url, chosen["filename"], chosen["_block"] + b"\n"


def read_csv(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name, delete=False) as h:
        tmp = Path(h.name)
        try:
            h.write(data)
            h.close()
            tmp.chmod(0o644)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def manifest_lock(manifest_path):
    manifest_path = Path(manifest_path)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with _MANIFEST_THREAD_LOCK, open(manifest_path.with_name(manifest_path.name + ".lock"), "a+b") as h:
        fcntl.flock(h.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(h.fileno(), fcntl.LOCK_UN)


def upsert_manifest(manifest_path, entry):
    manifest_path = Path(manifest_path)
    with manifest_lock(manifest_path):
        rows = [r for r in read_csv(manifest_path) if r.get("file") != entry["file"] and r.get("deal") != entry["deal"]]
        rows.append({k: entry[k] for k in MANIFEST_FIELDS})
        rows.sort(key=lambda r: r["file"])
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        atomic_write(manifest_path, buf.getvalue().encode("utf-8"))
        return rows


def filing_path_for(raw_dir, deal, filename, *, nested=None):
    use_nested = (Path(raw_dir).resolve() != RAW.resolve()) if nested is None else bool(nested)
    return (Path(raw_dir) / deal / filename) if use_nested else (Path(raw_dir) / filename)


def fetch(seed_row, manifest, force, raw_dir=RAW, manifest_path=None, *, nested=None):
    raw_dir = Path(raw_dir)
    manifest_path = (raw_dir / "MANIFEST.csv") if manifest_path is None else Path(manifest_path)
    deal = seed_row["deal"]
    if seed_row["status"] != "ok":
        raise FetchError(f"{deal}: seed row needs review first ({seed_row['status']})")
    name = f"{deal}_{seed_row['date_filed']}_{seed_row['form_type'].replace(' ', '')}.htm"
    path = filing_path_for(raw_dir, deal, name, nested=nested)
    path.parent.mkdir(parents=True, exist_ok=True)
    recorded = next((r for r in manifest if r["file"] == name), None)
    if recorded is None and manifest_path.exists():
        recorded = next((r for r in read_csv(manifest_path) if r["file"] == name), None)
    if path.exists() and recorded and not force:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != recorded["sha256"] or len(data) != int(recorded["bytes"]):
            raise FetchError(f"{name}: local file differs from its manifest; inspect it or use --force to refetch")
        return f"{name}: already present; local hash verified"
    url, document, data = main_document(seed_row["index_url"], seed_row["form_type"], date_filed=seed_row["date_filed"])
    if path.exists() and not force:
        if path.read_bytes() != data:
            raise FetchError(f"{name}: differs from EDGAR's copy; rerun with --force to replace it")
        note = f"{name}: existing file matches EDGAR byte for byte; recorded"
    else:
        atomic_write(path, data)
        note = f"{name}: saved, {len(data)} bytes"
    entry = {
        "file": name,
        "deal": deal,
        "form_type": seed_row["form_type"],
        "date_filed": seed_row["date_filed"],
        "source_url": url,
        "document": document,
        "fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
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
        remote_bytes = main_document(
            index_url,
            r["form_type"],
            r.get("document"),
            date_filed=r.get("date_filed"),
        )[2]
        remote = hashlib.sha256(remote_bytes).hexdigest()
        ok = local == r["sha256"] == remote
        bad += not ok
        loc_s = "missing" if local is None else ("same as manifest" if local == r["sha256"] else "changed")
        rem_s = "same as manifest" if remote == r["sha256"] else "changed"
        print(f"{r['file']:<60s} {'ok' if ok else f'MISMATCH (local {loc_s}, EDGAR {rem_s})'}")
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("deals", nargs="*", help="short names from the deal column of ref/seed.csv")
    ap.add_argument("--all-ok", action="store_true", help="fetch every 'ok' deal from ref/seed.csv")
    ap.add_argument("--list", metavar="TEXT", help="show seed rows whose short or target name contains TEXT")
    ap.add_argument("--verify", action="store_true", help="re-download every manifest entry and compare hashes")
    ap.add_argument("--force", action="store_true", help="replace files that are already present")
    default_dir = Path(os.environ["SEC_FILINGS_DIR"]) if os.environ.get("SEC_FILINGS_DIR") else RAW
    ap.add_argument(
        "--dir",
        type=Path,
        default=default_dir,
        help="target filing directory (default: $SEC_FILINGS_DIR or raw_filing/; external dirs use nested layout)",
    )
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
        q = args.list.lower()
        for r in seed:
            if q in r["deal"] or q in r["target_name"].lower():
                print(f"{r['deal']:<34s} {r['form_type']:<8s} {r['date_filed']}  {r['status']}")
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
                raise FetchError(f"{deal}: not in ref/seed.csv (try --list)")
            print(fetch(by_name[deal], manifest, args.force, raw_dir, manifest_path, nested=nested))
        except FetchError as e:
            failed += 1
            print("FAILED " + str(e), file=sys.stderr)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
