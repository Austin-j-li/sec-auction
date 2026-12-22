#!/usr/bin/env python3
"""Checks for mistakes the tests and the build cannot see: a guide that changed without its version, a deal named
in the guide, a changed filing, a private file in Git, a broken link, an engine without a price."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

import fetch_filing
import models
from auction import format as fmt

ROOT = Path(__file__).resolve().parents[2]
GUIDE = "SEC_Deal_Ledger_Extraction_Instruction.md"
PRIVATE = re.compile(r"^_dev/runs/|(^|/)(state/|node_modules/|__pycache__/|"
                     r"(?:\.env|auth\.json|\.credentials\.json|.*oauth-token|30-access\.conf)$)|\.pyc$")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def guide_examples(root: Path, text: str) -> list[str]:
    """Deals named in the guide, which would give a blind reader an answer. A one-word target can be an ordinary word."""
    def words(value):
        return " ".join(re.findall(r"[a-z0-9]+", value.lower()))

    names = {words(row["deal"]) for row in fetch_filing.read_csv(root / "raw_filing/MANIFEST.csv")}
    names |= {name for row in fetch_filing.read_csv(root / "ref/seed.csv") if " " in (name := words(row["target_name"]))}
    return sorted(name for name in names if f" {name} " in f" {words(text)} ")


def _check_guide(root: Path, errors: list[str]) -> None:
    text = (root / GUIDE).read_text(encoding="utf-8")
    if not fmt.guide_matches(text) or _sha256(root / GUIDE) != fmt.GUIDE_SHA256:
        errors.append(f"guide: its version or bytes differ from auction/format.py ({_sha256(root / GUIDE)})")
    if named := guide_examples(root, text):
        errors.append(f"guide: it names deals {named}")


def _check_filings(root: Path, errors: list[str]) -> None:
    raw = root / "raw_filing"
    listed = fetch_filing.filings([raw]).values()
    errors += [f"filing: {trouble}" for path, row in listed if (trouble := fetch_filing.problem(path, row))]
    if extra := {path.name for path in raw.glob("*.htm*")} - {row["file"] for _, row in listed}:
        errors.append(f"filing: not in the manifest {sorted(extra)}")


def _check_prices(errors: list[str]) -> None:
    errors += [f"models: {ident} has no price, so a spending cap would not count it"
               for ident, engine in models.ENGINES.items() if engine["provider"] == "opus" and engine["model"] not in models.PRICES]


def _anchors(document: Path) -> set[str]:
    headings = re.findall(r"^#{1,6}\s+(.+)$", document.read_text(encoding="utf-8"), re.M)
    return {re.sub(r"[^\w -]", "", heading.strip().lower()).replace(" ", "-") for heading in headings}


def _check_hygiene(root: Path, errors: list[str]) -> None:
    """Private files in Git, and broken links in the documents."""
    if (root / ".git").exists():
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root, text=True).split("\0")[:-1]
        errors += [f"git: private file {path}" for path in tracked if PRIVATE.search(path)]
        documents = [root / path for path in tracked if path.endswith(".md") and (root / path).is_file()]
    else:
        documents = [*root.glob("*.md"), *(root / "_dev/alignment_sprint").glob("*.md")]
    for document in documents:
        for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", document.read_text(encoding="utf-8")):
            path, _, anchor = unquote(target).partition("#")
            if re.match(r"https?:|mailto:", target):
                continue
            linked = (document.parent / path).resolve() if path else document
            valid = linked.exists() and linked.is_relative_to(root.resolve())
            if not valid or (anchor and linked.suffix == ".md" and anchor not in _anchors(linked)):
                errors.append(f"link: {document.relative_to(root)} -> {target}")


def main() -> int:
    errors: list[str] = []
    _check_guide(ROOT, errors)
    _check_filings(ROOT, errors)
    _check_prices(errors)
    _check_hygiene(ROOT, errors)
    print("\n".join(errors) or "repo_check: OK")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
