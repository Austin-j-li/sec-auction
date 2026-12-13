"""Export a cockpit instruction or deal into the repository, for a commit Austin requests.

    export_repo.py [--repo-root STATE_ROOT] [--out-root CHECKOUT] instruction <name-or-id> [--write]
    export_repo.py [--repo-root STATE_ROOT] [--out-root CHECKOUT] deal <slug> --version working [--write]

--repo-root identifies the checkout with the cockpit state in _dev/cockpit/state.
--out-root identifies the destination checkout. --write requires --out-root.
A dry run without --out-root compares against --repo-root.
For an approved export from the deployed cockpit, use the development clone as the destination.

    export_repo.py --repo-root ~/work/Projects/ledger-live --out-root ~/work/Projects/sec-auction ...

An instruction export writes a published version's stored text into
SEC_Deal_Ledger_Extraction_Instruction.md and updates its SHA-256 in ledger/spec.py.
A deal export writes the reviewed working revision to extraction/<slug>.json. For a deal added in the
cockpit it also writes the filing to raw_filing/ and its MANIFEST.csv row. Paths that
either checkout's catalog.json references as immutable originals are never overwritten.

Without --write nothing is written: each target is printed with its current SHA-256
(or "new") and the SHA-256 it would get. The script never commits, and never calls a
model or the network.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fetch_filing  # noqa: E402
from cockpit import data  # noqa: E402
from cockpit.instructions import ID_RE, REPOSITORY_INSTRUCTION  # noqa: E402
from cockpit.trace import _deal_review  # noqa: E402
from cockpit.workspace import WorkspaceError, render_json  # noqa: E402
from ledger import derive, normalize, spec, store, validate  # noqa: E402

MANIFEST = "raw_filing/MANIFEST.csv"
CONTRACT = "_dev/tools/ledger/spec.py"


class Refused(Exception):
    pass


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def catalog_paths(value: Any) -> set[str]:
    """Every "path" that catalog.json references, anywhere in it."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "path" and isinstance(item, str):
                found.add(Path(item).as_posix())
            else:
                found |= catalog_paths(item)
    elif isinstance(value, list):
        for item in value:
            found |= catalog_paths(item)
    return found


def _utc(stamp: str) -> str:
    """The manifest's fetched_utc format: 2026-09-21T22:16:19Z."""
    try:
        return dt.datetime.fromisoformat(stamp).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return stamp


# ---- plans ---------------------------------------------------------------------------


def _guide_pair(root: Path, content: bytes) -> list[tuple[str, bytes]]:
    """Change only the approved hash in the destination's own specification."""
    guide = root / REPOSITORY_INSTRUCTION
    contract = root / CONTRACT
    if not guide.is_file() or not contract.is_file():
        raise Refused("the destination needs both the current guide and ledger specification")
    source = contract.read_bytes()
    matches = list(re.finditer(rb'^REPOSITORY_GUIDE_SHA256 = "([0-9a-f]{64})"\r?$', source, re.M))
    if len(matches) != 1 or matches[0][1].decode() != _sha(guide.read_bytes()):
        raise Refused("the destination guide differs from its recorded hash. Check local edits first")
    if matches[0][1].decode() not in {spec.REPOSITORY_GUIDE_SHA256, _sha(content)}:
        raise Refused("the destination is based on a different guide. Verify its approved version first")
    for key in ("SCHEMA_VERSION", "INSTRUCTION_VERSION"):
        if f'{key} = "{getattr(spec, key)}"'.encode() not in source.splitlines():
            raise Refused("the destination uses a different ledger or instruction version")
    start, end = matches[0].span(1)
    return [(REPOSITORY_INSTRUCTION, content), (CONTRACT, source[:start] + _sha(content).encode() + source[end:])]


def instruction_plan(cockpit: data.Cockpit, ident: str, out_root: Path | None = None) -> list[tuple[str, bytes]]:
    conn = cockpit.workspace.readonly_connection()
    if conn is None:
        raise Refused("the cockpit has no workspace database")
    try:
        try:
            rows = conn.execute("SELECT * FROM instructions").fetchall()
        except Exception as exc:
            raise Refused("the cockpit has no instructions") from exc
    finally:
        conn.close()
    row = next((r for r in rows if ID_RE.fullmatch(ident) and r["id"] == ident), None)
    row = row or next((r for r in rows if r["name"] and r["name"].lower() == ident.lower()), None)
    if row is None:
        raise Refused(f"no instruction named or with id {ident!r}")
    if row["status"] != "published":
        raise Refused(f"instruction {row['id']} is a draft; only published versions can be exported (publish it in the cockpit first)")
    path = cockpit.instructions.path(row["sha256"])
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise Refused(f"the stored text of {row['name']} is missing ({path.name})") from exc
    if _sha(content) != row["sha256"]:
        raise Refused(f"the stored text of {row['name']} does not match its content address {row['sha256']}; nothing exported")
    if not spec.instruction_compatible(content.decode("utf-8")):
        raise Refused(f"this instruction does not match {spec.INSTRUCTION_VERSION} and {spec.SCHEMA_VERSION}")
    if b"\r" in content or "—" in content.decode("utf-8"):
        raise Refused("the published text does not meet repository punctuation and line ending rules")
    return _guide_pair(out_root or cockpit.workspace.root, content)


def manifest_content(root: Path, added: dict[str, Any]) -> bytes:
    """MANIFEST.csv with the added deal's row added or updated, in the file's existing format."""
    path = root / MANIFEST
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    fields = next(csv.reader(io.StringIO(text)), None) or list(fetch_filing.MANIFEST_FIELDS)
    rows = list(csv.DictReader(io.StringIO(text)))
    entry = {"file": added["file"], "deal": added["slug"], "form_type": added["form_type"], "date_filed": added["date_filed"],
             "source_url": added["source_url"], "document": added["document"], "fetched_utc": _utc(added["fetched_utc"]),
             "bytes": str(added["bytes"]), "sha256": added["sha256"]}
    for row in rows:
        if row.get("file") == entry["file"] and row.get("deal") not in (None, "", entry["deal"]):
            raise Refused(f"{MANIFEST} already lists {entry['file']} for deal {row['deal']}")
    was_sorted = [r.get("file") for r in rows] == sorted(r.get("file") for r in rows)
    index = next((i for i, row in enumerate(rows) if row.get("file") == entry["file"]), None)
    if index is None:
        rows.append(entry)
    else:
        rows[index] = entry
    if was_sorted:
        rows.sort(key=lambda r: r.get("file") or "")
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\r\n" if "\r\n" in text else "\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def deal_plan(
    cockpit: data.Cockpit,
    slug: str,
    version: str,
    out_root: Path | None = None,
    *,
    manifest_only: bool = False,
) -> list[tuple[str, bytes]]:
    ws = cockpit.workspace
    if not data.SLUG_RE.fullmatch(slug or ""):
        raise Refused(f"invalid deal {slug!r}")
    try:
        item = ws.item(slug)
        conn = ws.readonly_connection()
        try:
            if conn:
                conn.execute("BEGIN")
            state, row, base = ws._state(slug, item, conn)
            revision = row["revision"] if row else 0
            review = _deal_review(conn, slug, ws)
            if version not in ("working", f"rev:{revision}") and (revision or version != base["id"]):
                raise Refused("only the current working revision can be released. Download historical versions in the cockpit")
            if review.get("status") != "reviewed" or review.get("revision") != revision or not review.get("actor"):
                raise Refused(f"working revision {revision} needs human review in the cockpit")
            content = render_json(state["doc"]) if row else ws._path(base["path"]).read_bytes()
        finally:
            if conn:
                conn.close()
        if not ws.current_contract(base) or not ws.compatible(state["doc"], base):
            raise Refused("the original run lacks a verified instruction or the current schema")
        if base.get("receipts"):
            checker = base.get("checker") or {}
            archive = ws._path(base["receipts"])
            hashes = store.evidence_hashes(archive, repaired=bool(checker.get("repaired")))
            if checker.get("evidence_sha256") != hashes:
                raise Refused("the original run evidence changed after import")
        if not spec.instruction_compatible(cockpit.instructions.text(base["instruction_sha256"])):
            raise Refused("the original instruction belongs to a different schema")
        _, filing_path, entry = cockpit.resolve(slug)
        if (not base.get("filing_sha256") or (entry.get("sha256") or "").strip().lower() != base["filing_sha256"]
                or _sha(filing_path.read_bytes()) != base["filing_sha256"]):
            raise Refused("the filing differs from the original run or its manifest")
        doc = normalize(json.loads(content))
        report = validate.validate_ledger(doc, filing_path=filing_path, date_filed=entry.get("date_filed"), repo_root=ws.root)
        if not report.ok or report.quote_stats.match_rate != 1:
            raise Refused(f"revision {revision} has {report.error_count} errors or unverified filing quotes")
        if doc["deal"].get("slug", slug) != slug:
            raise Refused("the ledger belongs to a different deal")
        blockers = derive.derive_deal(doc, slug=slug).blockers
        if blockers:
            raise Refused("resolve the blocking flags first: " + ", ".join(sorted({f["code"] for f in blockers})))
    except (data.DealNotFound, WorkspaceError, store.StoreError, OSError) as exc:
        raise Refused(f"{slug} {version}: {exc}") from exc
    plan = [(f"extraction/{slug}.json", content)]
    added = cockpit.deals.added(slug)
    if added and slug not in ws.catalog()["deals"]:
        row = added[0]
        filing = cockpit.deals.filing_path(row).read_bytes()
        actual_sha = _sha(filing)
        if actual_sha != row["sha256"] or actual_sha != base["filing_sha256"]:
            raise Refused(f"the saved filing of {slug} does not match its recorded SHA-256; nothing exported")
        if not manifest_only:
            plan.append((f"raw_filing/{row['file']}", filing))
        plan.append((MANIFEST, manifest_content(out_root or ws.root, row)))
    return plan


# ---- output --------------------------------------------------------------------------


def check_targets(cockpit: data.Cockpit, plan: list[tuple[str, bytes]], out_root: Path | None = None) -> None:
    protected = catalog_paths(cockpit.workspace.catalog()) if cockpit.workspace.available else set()
    target_catalog = (out_root or cockpit.workspace.root) / "_dev/cockpit/catalog.json"
    if target_catalog.is_file():
        protected |= catalog_paths(json.loads(target_catalog.read_text(encoding="utf-8")))
    root = (out_root or cockpit.workspace.root).resolve()
    for relative, _ in plan:
        target = root / relative
        if Path(relative).is_absolute() or target.resolve() != target or not target.is_relative_to(root):
            raise Refused(f"unsafe export path {relative!r}")
        if relative in protected:
            raise Refused(f"{relative} is an immutable original referenced by _dev/cockpit/catalog.json; "
                          "it is not overwritten. Changing it needs a separate, requested edit of the catalog.")


def run(cockpit: data.Cockpit, plan: list[tuple[str, bytes]], write: bool, out_root: Path | None = None) -> list[str]:
    check_targets(cockpit, plan, out_root)
    root = out_root or cockpit.workspace.root
    guide = dict(plan).get(REPOSITORY_INSTRUCTION)
    if guide is not None or CONTRACT in dict(plan):
        if guide is None or plan != _guide_pair(root, guide):
            raise Refused("the destination changed since planning. Check the guide and its hash together")
    lines = []
    for relative, content in plan:
        target = root / relative
        current = _sha(target.read_bytes()) if target.is_file() else "new"
        new = _sha(content)
        lines.append(f"{relative}  {current} -> {new}" + ("  (unchanged)" if current == new else ""))
    if write:
        original = (root / REPOSITORY_INSTRUCTION).read_bytes() if guide is not None else None
        try:
            for relative, content in plan:
                target = root / relative
                if target.is_file() and target.read_bytes() == content:
                    continue
                fetch_filing.atomic_write(target, content)
        except OSError:
            # Each rename is atomic. Undo the first if the second replacement fails.
            if original is not None and (root / REPOSITORY_INSTRUCTION).read_bytes() == guide:
                fetch_filing.atomic_write(root / REPOSITORY_INSTRUCTION, original)
            raise
    lines.append("written" if write else "dry run: nothing written; pass --write to write")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", type=Path, default=data.REPO_ROOT, help="the checkout whose cockpit state is exported")
    parser.add_argument("--out-root", type=Path, help="the checkout written to; required with --write (a dry run defaults to --repo-root)")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("instruction", help="write a published instruction to " + REPOSITORY_INSTRUCTION)
    one.add_argument("name", help="published name or 12-character id")
    one.add_argument("--write", action="store_true")
    deal = commands.add_parser("deal", help="write a deal's JSON ledger (and an added deal's filing or manifest row) to the repository")
    deal.add_argument("slug")
    deal.add_argument("--version", required=True, help="'working' or the ID of the current reviewed revision")
    deal.add_argument("--manifest-only", action="store_true", help="update raw_filing/MANIFEST.csv without copying raw HTML bytes into Git")
    deal.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    if args.write and args.out_root is None:
        parser.error("--write requires --out-root")
    cockpit = data.Cockpit(args.repo_root.resolve())
    out_root = args.out_root.resolve() if args.out_root else cockpit.workspace.root
    try:
        if not out_root.is_dir():
            raise Refused(f"output folder {out_root} does not exist")
        plan = (
            instruction_plan(cockpit, args.name, out_root)
            if args.command == "instruction"
            else deal_plan(cockpit, args.slug, args.version, out_root, manifest_only=args.manifest_only)
        )
        lines = run(cockpit, plan, args.write, out_root)
    except (Refused, OSError, ValueError, WorkspaceError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
