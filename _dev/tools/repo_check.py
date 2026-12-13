#!/usr/bin/env python3
"""Check the source, filing assignments, extraction guide and cockpit distribution."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

TOOLS_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_syntax(root: Path, errors: list[str]) -> dict[str, Any]:
    tools = root / "_dev/tools"
    files = [p for p in tools.rglob("*.py") if "node_modules" not in p.parts]
    for path in files:
        try:
            compile(path.read_bytes(), str(path.relative_to(root)), "exec")
        except SyntaxError as exc:
            errors.append(f"syntax.python: {exc.filename}:{exc.lineno}: {exc.msg}")

    release = tools / "cockpit/deploy/release.sh"
    bash = shutil.which("bash")
    status = "skipped"
    if bash and release.is_file():
        check = subprocess.run([bash, "-n"], input=release.read_bytes(), capture_output=True)
        status = "ok" if check.returncode == 0 else "failed"
        if check.returncode:
            errors.append(f"syntax.bash: {check.stderr.decode(errors='replace').strip()}")
    elif not release.is_file() or os.name != "nt":
        errors.append("syntax.bash: need bash and cockpit/deploy/release.sh")

    frontend = tools / "cockpit/frontend"
    parsed = 0
    if (frontend / "node_modules/@babel/parser").is_dir() and shutil.which("node"):
        files_js = sorted(p for p in (frontend / "src").iterdir() if p.suffix in {".js", ".jsx"})
        check = subprocess.run(["node", "-e", """
            const {parse} = require('@babel/parser');
            for (const file of process.argv.slice(1)) {
              parse(require('fs').readFileSync(file, 'utf8'), {sourceFilename: file, sourceType: 'module', plugins: ['jsx']});
            }
        """, *files_js], cwd=frontend, capture_output=True, text=True)
        if check.returncode:
            errors.append(f"syntax.frontend: {check.stderr.strip()}")
        else:
            parsed = len(files_js)
    return {"python_files": len(files), "bash_syntax": status, "frontend_files_parsed": parsed}


def _check_data_manifests(root: Path, errors: list[str]) -> dict[str, int]:
    import make_seed

    def rows(path, fields=None):
        if not path.is_file():
            errors.append(f"data: missing {path.relative_to(root)}")
            return []
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if fields and list(reader.fieldnames or ()) != list(fields):
                errors.append(f"data.seed: expected columns {fields}")
            return list(reader)

    raw = root / "raw_filing"
    manifest = rows(raw / "MANIFEST.csv")
    filings = {r["deal"]: r for r in manifest}
    if len(filings) != len(manifest):
        errors.append("data.manifest: duplicate deal")
    for row in manifest:
        path = raw / row["file"]
        if not path.is_file():
            errors.append(f"data.manifest: missing filing {row['file']}")
        elif path.stat().st_size != int(row["bytes"]) or _sha256(path) != row["sha256"]:
            errors.append(f"data.manifest: filing bytes changed for {path.name}")
    extra = {p.name for p in raw.glob("*.htm*")} - {r["file"] for r in manifest}
    if extra:
        errors.append(f"data.manifest: unmanifested filings {sorted(extra)}")

    path = root / "_dev/cockpit/catalog.json"
    catalog = json.loads(path.read_bytes()) if path.is_file() else {}
    deals = catalog.get("deals")
    if catalog.get("schema_version") != 1 or not isinstance(deals, dict):
        errors.append("data.catalog: missing or invalid catalog")
    elif {key: value.get("filing") for key, value in deals.items()} != filings:
        errors.append("data.catalog: deal assignments differ from MANIFEST.csv")

    seed = rows(root / "ref/seed.csv", make_seed.FIELDS)
    seen = set()
    for row in seed:
        slug = row["deal"]
        if not slug or slug in seen or slug in make_seed.DROPPED:
            errors.append(f"data.seed: blank, repeated or dropped deal {slug!r}")
        if row["status"] == "ok" and not make_seed.INDEX_URL.fullmatch(row["index_url"]):
            errors.append(f"data.seed: invalid index URL for {slug!r}")
        seen.add(slug)
    return {"manifest_filings": len(manifest), "seed_deals": len(seed)}


def guide_examples(root: Path, text: str) -> list[str]:
    """Catch named examples from the reference sample. Single-word seed slugs can be ordinary words."""
    def words(value):
        return " ".join(re.findall(r"[a-z0-9]+", value.lower()))

    names = set()
    for relative, key in [("raw_filing/MANIFEST.csv", "deal"), ("ref/seed.csv", "target_name")]:
        path = root / relative
        if path.is_file():
            with path.open(encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    name = words(row.get(key) or "")
                    if name and (key == "deal" or " " in name):
                        names.add(name)
    haystack = f" {words(text)} "
    return sorted(name for name in names if f" {name} " in haystack)


def _check_contracts(root: Path, errors: list[str]) -> None:
    import compare_alex
    import models
    from cockpit import instructions, trace, workspace
    from ledger import spec

    guide = root / instructions.REPOSITORY_INSTRUCTION
    text = guide.read_text(encoding="utf-8") if guide.is_file() else ""
    if not spec.instruction_compatible(text) or _sha256(guide) != spec.REPOSITORY_GUIDE_SHA256:
        errors.append("guide: the version or bytes differ from the approved extraction guide")
    if examples := guide_examples(root, text):
        errors.append(f"guide: named deal examples in blind guide: {examples}")
    sections = {k for k, rule in spec.build_json_schema()["properties"].items() if rule.get("type") == "array"}
    if sections != set(workspace.SECTIONS):
        errors.append("workspace: editable sections differ from the ledger record arrays")
    for code, (events, _) in compare_alex.CODES.items():
        if unknown := events - compare_alex.EVENTS:
            errors.append(f"workbook: {code!r} has unknown events {sorted(unknown)}")

    if models.DEFAULT_ENGINE not in models.ENGINES:
        errors.append(f"models: unknown default {models.DEFAULT_ENGINE!r}")
    for ident, engine in models.ENGINES.items():
        if engine["default_effort"] not in engine["efforts"] or "ultra" in engine["efforts"]:
            errors.append(f"models: invalid effort list for {ident}")
    if any("ultra" in efforts for efforts in models.PROVIDER_EFFORTS.values()):
        errors.append("models: unsupported provider effort")

    cockpit = root / "_dev/tools/cockpit"
    for path in cockpit.glob("*.py"):
        for match in re.finditer(r"""_activity\([^)]*?(?:kind=|,\s*)(['"])([a-z_]+)\1""", path.read_text(encoding="utf-8")):
            if match[2] not in trace.KINDS:
                errors.append(f"activity: {path.name} emits unknown kind {match[2]}")
    # The release script must check the old database before importing any new code.
    release = cockpit / "deploy/release.sh"
    if release.exists():
        states = re.search(r"state\s+NOT\s+IN\s*\(([^)]+)\)", release.read_text(encoding="utf-8"))
        if not states or set(re.findall(r"'([a-z_]+)'", states[1])) != set(models.TERMINAL_STATES):
            errors.append("deploy: terminal job states differ from the runner")


def _check_hygiene(root: Path, errors: list[str]) -> dict[str, Any]:
    tracked = None
    if (root / ".git").exists():
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root, text=True).split("\0")[:-1]
        private = re.compile(r"^_dev/runs/|(^|/)(state/|node_modules/|__pycache__/|"
                             r"(?:\.env|auth\.json|\.credentials\.json|.*oauth-token|30-access\.conf)$)|\.pyc$")
        if hits := [path for path in tracked if private.search(path)]:
            errors.append(f"hygiene.git: forbidden tracked files {hits[:5]}")

    # Check tracked documents, including the current decisions. An unpacked release has no Git index.
    if tracked is not None:
        md_files = [root / name for name in tracked if name.lower().endswith(".md")]
    else:
        md_files = [*root.glob("*.md"), *(root / "_dev/alignment_sprint").glob("*.md")]
    links_checked = 0
    for md in md_files:
        if not md.is_file():
            errors.append(f"docs.links: missing document {md.relative_to(root)}")
            continue
        text = md.read_text(encoding="utf-8")
        for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            path_part, _, anchor = target.partition("#")
            links_checked += 1
            resolved = (md.parent / unquote(path_part)).resolve() if path_part else md.resolve()
            valid = resolved.is_relative_to(root.resolve()) and resolved.exists()
            if valid and anchor and resolved.suffix.lower() == ".md":
                headings = re.findall(r"^#{1,6}\s+(.+)$", resolved.read_text(encoding="utf-8"), re.M)
                valid = unquote(anchor) in {re.sub(r"[^\w -]", "", h.strip().lower()).replace(" ", "-") for h in headings}
            if not valid:
                errors.append(f"docs.links: broken link in {md.relative_to(root)} -> {target}")

    return {"tracked_files": len(tracked or ()), "md_files": len(md_files), "md_links_checked": links_checked}


def _check_dist(root: Path, errors: list[str]) -> None:
    fe_dir = root / "_dev/tools/cockpit/frontend"
    dist_dir = root / "_dev/tools/cockpit/dist"
    vite_bin = fe_dir / ("node_modules/.bin/vite.cmd" if os.name == "nt" else "node_modules/.bin/vite")
    if not vite_bin.is_file():
        errors.append("frontend.dist: vite binary missing (run npm ci in _dev/tools/cockpit/frontend)")
        return
    if not dist_dir.is_dir():
        errors.append("frontend.dist: _dev/tools/cockpit/dist is missing")
        return
    with tempfile.TemporaryDirectory(prefix="cockpit-dist-check-") as tmp:
        out_dir = Path(tmp) / "dist"
        res = subprocess.run(
            [str(vite_bin), "build", "--outDir", str(out_dir), "--emptyOutDir"],
            cwd=fe_dir, env={**os.environ, "PYTHON": sys.executable},
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            errors.append(f"frontend.dist: vite build failed: {res.stderr.strip() or res.stdout.strip()}")
            return
        def hashes(folder):
            return {p.relative_to(folder).as_posix(): _sha256(p) for p in folder.rglob("*") if p.is_file()}

        built, tracked = hashes(out_dir), hashes(dist_dir)
        if built != tracked:
            only_built = sorted(set(built) - set(tracked))
            only_tracked = sorted(set(tracked) - set(built))
            changed = sorted(k for k in set(built) & set(tracked) if built[k] != tracked[k])
            errors.append(
                f"frontend.dist: tracked dist/ differs from fresh vite build "
                f"(only_built={only_built}, only_tracked={only_tracked}, changed={changed})"
            )


def run_checks(root: Path, *, check_dist: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    syntax = _check_syntax(root, errors)
    manifests = _check_data_manifests(root, errors)
    _check_contracts(root, errors)
    hygiene = _check_hygiene(root, errors)
    if check_dist:
        _check_dist(root, errors)
    return {
        "ok": not errors,
        "errors": errors,
        "summary": {**syntax, **manifests, **hygiene, "check_dist": check_dist},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--check-dist", action="store_true", help="verify dist/ matches a fresh vite build (read-only)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(argv)
    result = run_checks(args.repo_root.resolve(), check_dist=args.check_dist)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        status = "OK" if result["ok"] else f"FAILED ({len(result['errors'])} error(s))"
        s = result["summary"]
        print(
            f"repo_check: {status} "
            f"[py={s.get('python_files', 0)}, bash={s.get('bash_syntax', 'unknown')}, "
            f"fe={s.get('frontend_files_parsed', 0)}, "
            f"filings={s.get('manifest_filings', 0)}, seed={s.get('seed_deals', 0)}, "
            f"md_links={s.get('md_links_checked', 0)}]"
        )
        for err in result["errors"]:
            print(f"  ERROR: {err}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
