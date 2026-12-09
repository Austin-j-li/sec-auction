#!/usr/bin/env python3
"""Lean repository integrity, single-source-of-truth, and hygiene checks.

Offline, read-only, zero external linters required. Exits 0 when all checks pass,
1 when any check fails.

Usage:
    python3 _dev/tools/repo_check.py [--repo-root PATH] [--check-dist] [--json]
"""
from __future__ import annotations

import argparse
import ast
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

TOOLS_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract_js_string_set(src: str, name: str) -> set[str]:
    match = re.search(rf"\b{re.escape(name)}\s*=\s*new\s+Set\(\[(.*?)\]\)", src, re.S)
    if not match:
        return set()
    return set(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))


def _extract_js_string_list(src: str, name: str) -> list[str]:
    match = re.search(rf"\b{re.escape(name)}\s*=\s*\[(.*?)\]", src, re.S)
    if not match:
        return []
    return re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))


def _check_syntax(root: Path, errors: list[str]) -> dict[str, Any]:
    tools = root / "_dev/tools"
    py_files = sorted(
        p for p in tools.rglob("*.py")
        if "node_modules" not in p.parts and "__pycache__" not in p.parts
    )
    for path in py_files:
        try:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            errors.append(f"syntax.python: {path.relative_to(root)}:{exc.lineno}: {exc.msg}")

    release_sh = root / "_dev/tools/cockpit/deploy/release.sh"
    bash_status = "missing"
    bash_note: str | None = None
    if release_sh.is_file():
        bash_bin = shutil.which("bash")
        if os.name == "nt":
            rel_release = release_sh.relative_to(root).as_posix()
            usable = False
            if bash_bin:
                try:
                    probe = subprocess.run(
                        [bash_bin, "-c", f'test -f "{rel_release}"'],
                        cwd=str(root),
                        capture_output=True,
                        text=True,
                    )
                    usable = probe.returncode == 0
                except OSError:
                    usable = False
            if not usable:
                bash_status = "skipped"
                bash_note = "bash -n release.sh skipped on Windows (bash absent)"
            else:
                res = subprocess.run(
                    [bash_bin, "-n", rel_release],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                )
                if res.returncode != 0:
                    errors.append(f"syntax.bash: release.sh failed bash -n: {res.stderr.strip()}")
                    bash_status = "failed"
                else:
                    bash_status = "ok"
        else:
            if not bash_bin:
                errors.append("syntax.bash: bash is required on POSIX to check release.sh")
            else:
                res = subprocess.run([bash_bin, "-n", str(release_sh)], capture_output=True, text=True)
                if res.returncode != 0:
                    errors.append(f"syntax.bash: release.sh failed bash -n: {res.stderr.strip()}")
                    bash_status = "failed"
                else:
                    bash_status = "ok"
    else:
        errors.append("syntax.bash: _dev/tools/cockpit/deploy/release.sh is missing")

    fe_dir = root / "_dev/tools/cockpit/frontend"
    fe_src = fe_dir / "src"
    fe_files = sorted(list(fe_src.glob("*.js")) + list(fe_src.glob("*.jsx"))) if fe_src.is_dir() else []
    babel_parser = fe_dir / "node_modules/@babel/parser"
    fe_checked = 0
    if fe_files and shutil.which("node") and babel_parser.is_dir():
        script = (
            "const fs=require('fs'), path=require('path');"
            "const {parse}=require(process.argv[1]);"
            "const dir=process.argv[2];"
            "let n=0;"
            "for(const f of fs.readdirSync(dir).filter(x=>/\\.(js|jsx)$/.test(x)).sort()){"
            "  parse(fs.readFileSync(path.join(dir,f),'utf8'),{sourceType:'module',plugins:['jsx']});"
            "  n++;"
            "}"
            "process.stdout.write(String(n));"
        )
        res = subprocess.run(
            ["node", "-e", script, str(babel_parser), str(fe_src)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            errors.append(f"syntax.frontend: JS/JSX parse failed: {res.stderr.strip()}")
        else:
            fe_checked = int(res.stdout.strip() or "0")
    out: dict[str, Any] = {
        "python_files": len(py_files),
        "bash_syntax": bash_status,
        "frontend_files_parsed": fe_checked,
    }
    if bash_note:
        out["bash_note"] = bash_note
    return out


def _check_data_manifests(root: Path, errors: list[str]) -> dict[str, Any]:
    import make_seed

    raw_dir = root / "raw_filing"
    manifest_path = raw_dir / "MANIFEST.csv"
    if not manifest_path.is_file():
        errors.append("data.manifest: raw_filing/MANIFEST.csv is missing")
        return {}

    with manifest_path.open(newline="", encoding="utf-8") as handle:
        manifest_rows = list(csv.DictReader(handle))

    manifest_files: set[str] = set()
    by_deal: dict[str, dict[str, str]] = {}
    for row in manifest_rows:
        fname = row["file"]
        manifest_files.add(fname)
        by_deal[row["deal"]] = row
        fpath = raw_dir / fname
        if not fpath.is_file():
            errors.append(f"data.manifest: missing filing {fname}")
            continue
        raw_bytes = fpath.read_bytes()
        if len(raw_bytes) != int(row["bytes"]):
            errors.append(f"data.manifest: byte count mismatch for {fname}")
        if hashlib.sha256(raw_bytes).hexdigest() != row["sha256"]:
            errors.append(f"data.manifest: SHA-256 mismatch for {fname}")

    disk_html = {p.name for p in raw_dir.glob("*.htm*")}
    unmanifested = sorted(disk_html - manifest_files)
    if unmanifested:
        errors.append(f"data.manifest: unmanifested files in raw_filing/: {unmanifested}")

    catalog_path = root / "_dev/cockpit/catalog.json"
    if not catalog_path.is_file():
        errors.append("data.catalog: _dev/cockpit/catalog.json is missing")
    else:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        if catalog.get("schema_version") != 1 or not isinstance(catalog.get("deals"), dict):
            errors.append("data.catalog: expected schema_version == 1 and deals dict")
        else:
            cat_deals = catalog["deals"]
            if set(cat_deals) != set(by_deal):
                errors.append(
                    f"data.catalog: deal keys {sorted(cat_deals)} != MANIFEST.csv {sorted(by_deal)}"
                )
            for slug, entry in cat_deals.items():
                if slug in by_deal and entry.get("filing") != by_deal[slug]:
                    errors.append(f"data.catalog: filing metadata mismatch for {slug}")

    seed_path = root / "ref/seed.csv"
    seed_count = 0
    if not seed_path.is_file():
        errors.append("data.seed: ref/seed.csv is missing")
    else:
        with seed_path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if list(reader.fieldnames or []) != list(make_seed.FIELDS):
                errors.append(
                    f"data.seed: columns {reader.fieldnames} != make_seed.FIELDS {make_seed.FIELDS}"
                )
            seen_slugs: set[str] = set()
            for idx, row in enumerate(reader, 2):
                seed_count += 1
                slug = row["deal"]
                if not slug or slug in seen_slugs:
                    errors.append(f"data.seed: duplicate or blank slug {slug!r} at row {idx}")
                seen_slugs.add(slug)
                if slug in make_seed.DROPPED:
                    errors.append(f"data.seed: dropped deal {slug!r} present in ref/seed.csv")
                if row["status"] == "ok" and not make_seed.INDEX_URL.fullmatch(row["index_url"]):
                    errors.append(f"data.seed: ok row {slug!r} has invalid index_url {row['index_url']!r}")

    return {"manifest_filings": len(manifest_rows), "seed_deals": seed_count}


def _check_exp_pilot(root: Path, errors: list[str]) -> None:
    import models
    from sandbox import run_model

    exp_dir = root / "_dev/exp"
    if not exp_dir.is_dir():
        errors.append("ssot.exp: _dev/exp directory is missing")
        return

    for exp_file in sorted(p for p in exp_dir.rglob("*") if p.is_file()):
        if b"\r" in exp_file.read_bytes():
            errors.append(f"ssot.exp: {exp_file.relative_to(root).as_posix()} contains CR/CRLF bytes (must be LF)")

    for brief_name in ("brief_arm_b.md", "brief_arm_c.md"):
        brief_path = exp_dir / brief_name
        if not brief_path.is_file():
            errors.append(f"ssot.exp: _dev/exp/{brief_name} is missing")
        else:
            brief_text = brief_path.read_text(encoding="utf-8")
            if "\u2014" in brief_text:
                errors.append(
                    f"ssot.exp: _dev/exp/{brief_name} contains em dash (U+2014); v1.4 briefs must be em-dash-free"
                )

    arms_pilot_path = exp_dir / "arms_pilot.json"
    if not arms_pilot_path.is_file():
        errors.append("ssot.exp: _dev/exp/arms_pilot.json is missing")
        return

    try:
        pilot_cfg = json.loads(arms_pilot_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"ssot.exp: _dev/exp/arms_pilot.json failed to parse: {exc}")
        return
    if not isinstance(pilot_cfg, dict):
        errors.append("ssot.exp: _dev/exp/arms_pilot.json root must be a JSON object")
        return

    defaults = pilot_cfg.get("defaults")
    if isinstance(defaults, dict):
        eng = defaults.get("engine")
        if eng is not None and eng not in models.ENGINES:
            errors.append(f"ssot.exp: arms_pilot.json defaults.engine {eng!r} not in models.ENGINES")
        d_prov = defaults.get("provider")
        d_mod = defaults.get("model")
        d_eff = defaults.get("effort")
        if d_prov is not None:
            if d_prov not in models.MODELS:
                errors.append(f"ssot.exp: arms_pilot.json defaults.provider {d_prov!r} invalid")
            elif d_mod is not None and d_mod not in models.MODELS[d_prov]:
                errors.append(f"ssot.exp: arms_pilot.json defaults.model {d_mod!r} invalid for {d_prov!r}")
            elif d_mod is not None and d_eff is not None and d_eff not in models.allowed_efforts(d_prov, d_mod):
                errors.append(f"ssot.exp: arms_pilot.json defaults.effort {d_eff!r} invalid for {d_prov}:{d_mod}")

    arms = pilot_cfg.get("arms")
    if not isinstance(arms, list) or not arms:
        errors.append("ssot.exp: arms_pilot.json must define a non-empty 'arms' list")
        return

    seen_arm_ids: set[str] = set()
    for idx, arm in enumerate(arms):
        if not isinstance(arm, dict):
            errors.append(f"ssot.exp: arms_pilot.json arms[{idx}] must be a JSON object")
            continue
        arm_id = arm.get("id")
        if not isinstance(arm_id, str) or not arm_id.strip():
            errors.append(f"ssot.exp: arms_pilot.json arms[{idx}] missing valid 'id'")
        elif arm_id in seen_arm_ids:
            errors.append(f"ssot.exp: arms_pilot.json duplicate arm id {arm_id!r}")
        else:
            seen_arm_ids.add(arm_id)
        prov = arm.get("provider") or (defaults.get("provider") if isinstance(defaults, dict) else None)
        mod = arm.get("model") or (defaults.get("model") if isinstance(defaults, dict) else None)
        eff = arm.get("effort") or (defaults.get("effort") if isinstance(defaults, dict) else None)
        if prov not in models.MODELS:
            errors.append(f"ssot.exp: arms_pilot.json arm {arm_id!r} has invalid provider {prov!r}")
        elif mod not in models.MODELS[prov]:
            errors.append(f"ssot.exp: arms_pilot.json arm {arm_id!r} has invalid model {mod!r} for {prov!r}")
        elif eff not in models.allowed_efforts(prov, mod):
            errors.append(f"ssot.exp: arms_pilot.json arm {arm_id!r} has invalid effort {eff!r} for {prov}:{mod}")
        out_fmt = arm.get("output_format")
        if out_fmt not in run_model.OUTPUT_FORMATS:
            errors.append(f"ssot.exp: arms_pilot.json arm {arm_id!r} has invalid output_format {out_fmt!r}")
        inst_raw = arm.get("instruction_path")
        if not isinstance(inst_raw, str) or not inst_raw.strip():
            errors.append(f"ssot.exp: arms_pilot.json arm {arm_id!r} missing instruction_path")
        else:
            inst_path = Path(inst_raw)
            resolved_inst = inst_path if inst_path.is_absolute() else (root / inst_path)
            if not resolved_inst.is_file():
                errors.append(
                    f"ssot.exp: arms_pilot.json arm {arm_id!r} instruction_path does not exist: {inst_raw}"
                )
        schema_raw = arm.get("schema_path")
        if schema_raw is not None:
            if not isinstance(schema_raw, str) or not schema_raw.strip():
                errors.append(f"ssot.exp: arms_pilot.json arm {arm_id!r} has invalid schema_path {schema_raw!r}")
            else:
                schema_path = Path(schema_raw)
                resolved_schema = schema_path if schema_path.is_absolute() else (root / schema_path)
                if not resolved_schema.is_file():
                    errors.append(
                        f"ssot.exp: arms_pilot.json arm {arm_id!r} schema_path does not exist: {schema_raw}"
                    )


def _check_ssot(root: Path, errors: list[str]) -> None:
    import compare_alex
    import derive_analysis
    import effort_sweep
    import models
    import review_list
    import schema
    from cockpit import data, deals, instructions, runs, trace, worker
    from ledger import derive as ledger_derive, spec as ledger_spec
    from sandbox import run_model

    # 1. Models & runner/worker/sweep constants
    if models.DEFAULT_ENGINE not in models.ENGINES:
        errors.append(f"ssot.models: DEFAULT_ENGINE {models.DEFAULT_ENGINE!r} not in ENGINES")
    for ident, spec in models.ENGINES.items():
        if "ultra" in spec["efforts"]:
            errors.append(f"ssot.models: engine {ident!r} must never offer 'ultra' effort")
        if spec["default_effort"] not in spec["efforts"]:
            errors.append(f"ssot.models: engine {ident!r} default_effort not in efforts")
    for prov, efforts in models.PROVIDER_EFFORTS.items():
        if "ultra" in efforts:
            errors.append(f"ssot.models: provider {prov!r} must never offer 'ultra' effort")

    if run_model.TIMEOUT_SECONDS != models.TIMEOUT_MINUTES_DEFAULT * 60:
        errors.append("ssot.models: run_model.TIMEOUT_SECONDS disagrees with models.TIMEOUT_MINUTES_DEFAULT")
    expected_bounds = (models.TIMEOUT_MINUTES_BOUNDS[0] * 60, models.TIMEOUT_MINUTES_BOUNDS[1] * 60)
    if run_model.TIMEOUT_BOUNDS != expected_bounds:
        errors.append("ssot.models: run_model.TIMEOUT_BOUNDS disagrees with models.TIMEOUT_MINUTES_BOUNDS")
    if worker.RUN_MARGIN_HOURS != run_model.CODEX_TOKEN_MARGIN_HOURS:
        errors.append("ssot.worker: RUN_MARGIN_HOURS disagrees with run_model.CODEX_TOKEN_MARGIN_HOURS")
    if models.default_model("sol") not in worker.REFRESH_COMMAND:
        errors.append("ssot.worker: REFRESH_COMMAND does not use models.default_model('sol')")
    if effort_sweep.TERMINAL_STATES is not run_model.TERMINAL_STATES:
        errors.append("ssot.sweep: effort_sweep.TERMINAL_STATES must be identical object to run_model.TERMINAL_STATES")
    if effort_sweep.count_agy_subagents is not run_model.count_agy_subagents:
        errors.append("ssot.sweep: effort_sweep.count_agy_subagents must be identical function to run_model.count_agy_subagents")

    # 2. Schema / ledger / compare_alex parity
    for code, (events, _) in compare_alex.CODES.items():
        unknown = events - schema.EVENTS
        if unknown:
            errors.append(f"ssot.schema: compare_alex.CODES[{code!r}] has unknown events {sorted(unknown)}")
    try:
        ledger_spec.verify_excel_schema_parity()
    except AssertionError as exc:
        errors.append(f"ssot.ledger: {exc}")

    readings_alex = tuple(compare_alex.READINGS)
    readings_da = tuple(derive_analysis.FORMALITY_READINGS)
    readings_spec = tuple(ledger_spec.FORMALITY_READINGS)
    readings_derive = tuple(ledger_derive.FORMALITY_READINGS)
    if not (readings_alex == readings_da == readings_spec == readings_derive):
        errors.append(
            f"ssot.readings: formality readings diverged "
            f"(compare_alex={readings_alex}, derive_analysis={readings_da}, "
            f"ledger.spec={readings_spec}, ledger.derive={readings_derive})"
        )
    elif "T1_T2" not in readings_alex:
        errors.append("ssot.readings: 'T1_T2' missing from canonical formality readings")

    # 2b. Experimental pilot config & _dev/exp/* LF line-ending hygiene
    _check_exp_pilot(root, errors)

    # 3. Trace activity kinds across cockpit Python modules
    emitted: set[str] = set()
    cockpit_dir = root / "_dev/tools/cockpit"
    for path in sorted(cockpit_dir.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        for match in re.finditer(r"_activity\([^)]*?(?:kind=|,\s*)(['\"])([a-z_]+)\1", src):
            emitted.add(match.group(2))
    missing_kinds = sorted(emitted - set(trace.KINDS))
    if missing_kinds:
        errors.append(f"ssot.trace: emitted activity kinds missing from trace.KINDS: {missing_kinds}")

    # 4. release.sh terminal job states vs worker.TERMINAL
    release_src = (cockpit_dir / "deploy/release.sh").read_text(encoding="utf-8")
    m_term = re.search(r"state\s+NOT\s+IN\s*\(([^)]+)\)", release_src)
    if not m_term:
        errors.append("ssot.deploy: could not find terminal states in release.sh")
    else:
        sh_terminal = set(re.findall(r"'([a-z_]+)'", m_term.group(1)))
        if sh_terminal != set(worker.TERMINAL):
            errors.append(f"ssot.deploy: release.sh terminal states {sorted(sh_terminal)} != worker.TERMINAL {sorted(worker.TERMINAL)}")

    # 5. Python <-> Frontend JS contracts
    fe_src = cockpit_dir / "frontend/src"
    if not fe_src.is_dir():
        errors.append("ssot.frontend: frontend/src directory missing")
        return

    review_jsx = (fe_src / "Review.jsx").read_text(encoding="utf-8")
    m_flags = re.search(r"const\s+FLAG_CATEGORIES\s*=\s*\{(.*?)\n\};", review_jsx, re.S)
    fe_cats = re.findall(r"^\s+([a-z_]+):", m_flags.group(1), re.M) if m_flags else []
    if fe_cats != list(review_list.CATEGORIES):
        errors.append(f"ssot.frontend: Review.jsx FLAG_CATEGORIES {fe_cats} != review_list.CATEGORIES {list(review_list.CATEGORIES)}")

    runs_js = (fe_src / "runs.js").read_text(encoding="utf-8")
    if _extract_js_string_list(runs_js, "EFFORTS") != list(models.EFFORTS):
        errors.append("ssot.frontend: runs.js EFFORTS != models.EFFORTS")
    m_def_timeout = re.search(r"\bDEFAULT_TIMEOUT\s*=\s*(\d+)", runs_js)
    m_range = re.search(r"\bTIMEOUT_RANGE\s*=\s*\[\s*(\d+)\s*,\s*(\d+)\s*\]", runs_js)
    if not m_def_timeout or int(m_def_timeout.group(1)) != models.TIMEOUT_MINUTES_DEFAULT:
        errors.append("ssot.frontend: runs.js DEFAULT_TIMEOUT != models.TIMEOUT_MINUTES_DEFAULT")
    if not m_range or (int(m_range.group(1)), int(m_range.group(2))) != models.TIMEOUT_MINUTES_BOUNDS:
        errors.append("ssot.frontend: runs.js TIMEOUT_RANGE != models.TIMEOUT_MINUTES_BOUNDS")
    if _extract_js_string_set(runs_js, "ACTIVE_STATES") != set(runs.ACTIVE):
        errors.append("ssot.frontend: runs.js ACTIVE_STATES != runs.ACTIVE")
    if _extract_js_string_set(runs_js, "CONNECT_ACTIVE_STATES") != set(runs.CONNECT_ACTIVE):
        errors.append("ssot.frontend: runs.js CONNECT_ACTIVE_STATES != runs.CONNECT_ACTIVE")
    if _extract_js_string_set(runs_js, "CHATGPT_CONNECT_ACTIVE_STATES") != set(runs.CHATGPT_CONNECT_ACTIVE):
        errors.append("ssot.frontend: runs.js CHATGPT_CONNECT_ACTIVE_STATES != runs.CHATGPT_CONNECT_ACTIVE")
    if _extract_js_string_set(runs_js, "AGY_CONNECT_ACTIVE_STATES") != set(runs.AGY_CONNECT_ACTIVE):
        errors.append("ssot.frontend: runs.js AGY_CONNECT_ACTIVE_STATES != runs.AGY_CONNECT_ACTIVE")
    m_labels = re.search(r"\bSTATE_LABELS\s*=\s*\{(.*?)\};", runs_js, re.S)
    js_states = set(re.findall(r"\b([a-z_]+)\s*:", m_labels.group(1))) if m_labels else set()
    py_states = set(runs.ACTIVE) | set(worker.TERMINAL)
    if js_states != py_states:
        errors.append(f"ssot.frontend: runs.js STATE_LABELS keys {sorted(js_states)} != {sorted(py_states)}")

    trace_js = (fe_src / "trace.js").read_text(encoding="utf-8")
    js_kinds = set()
    for name in ("EDIT_KINDS", "RUN_KINDS", "VERSION_KINDS", "DEAL_KINDS", "INSTRUCTION_KINDS", "THREAD_KINDS"):
        js_kinds |= _extract_js_string_set(trace_js, name)
    if js_kinds != set(trace.KINDS):
        errors.append(f"ssot.frontend: trace.js kind sets {sorted(js_kinds)} != trace.KINDS {sorted(trace.KINDS)}")

    inst_js = (fe_src / "instructions.js").read_text(encoding="utf-8")
    m_name = re.search(r"\bNAME_MAX\s*=\s*(\d+)", inst_js)
    m_note = re.search(r"\bNOTE_MAX\s*=\s*(\d+)", inst_js)
    m_text = re.search(r"\bTEXT_MAX_BYTES\s*=\s*(\d+)\s*\*\s*1024", inst_js)
    if not m_name or int(m_name.group(1)) != instructions.NAME_MAX:
        errors.append("ssot.frontend: instructions.js NAME_MAX != instructions.NAME_MAX")
    if not m_note or int(m_note.group(1)) != instructions.MAX_NOTE:
        errors.append("ssot.frontend: instructions.js NOTE_MAX != instructions.MAX_NOTE")
    if not m_text or int(m_text.group(1)) * 1024 != instructions.MAX_TEXT:
        errors.append("ssot.frontend: instructions.js TEXT_MAX_BYTES != instructions.MAX_TEXT")

    deals_js = (fe_src / "deals.js").read_text(encoding="utf-8")
    if _extract_js_string_set(deals_js, "LOOKUP_ACTIVE") != set(deals.LOOKUP_ACTIVE):
        errors.append("ssot.frontend: deals.js LOOKUP_ACTIVE != deals.LOOKUP_ACTIVE")
    m_slug = re.search(r"\bSLUG_PATTERN\s*=\s*/\^(.+)\$/", deals_js)
    if not m_slug or m_slug.group(1) != data.SLUG_RE.pattern:
        errors.append("ssot.frontend: deals.js SLUG_PATTERN != data.SLUG_RE")

    api_js = (fe_src / "api.js").read_text(encoding="utf-8")
    for sheet in schema.SHEETS:
        if sheet not in api_js:
            errors.append(f"ssot.frontend: api.js missing sheet name {sheet!r}")


PRIVATE_STORAGE_ATTRS = frozenset({"_connect", "_tables", "_rows"})
# Existing internal cross-module private SQLite/storage helper call counts.
# New endpoints/helpers must use public APIs (Workspace.readonly_connection, instructions.default_readonly).
ALLOWED_PRIVATE_STORAGE_CALLS: dict[tuple[str, str], int] = {
    ("backup.py", "_connect"): 2,
    ("data.py", "_rows"): 4,
    ("deals.py", "_connect"): 7,
    ("export_repo.py", "_connect"): 3,
    ("instructions.py", "_connect"): 1,
    ("provenance.py", "_connect"): 1,
    ("runs.py", "_connect"): 6,
    ("trace.py", "_connect"): 7,
    ("worker.py", "_connect"): 1,
    ("workspace.py", "_rows"): 2,
}


def _check_cockpit_encapsulation(root: Path, errors: list[str]) -> None:
    cockpit_dir = root / "_dev/tools/cockpit"
    if not cockpit_dir.is_dir():
        return
    for path in sorted(cockpit_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        counts: dict[str, int] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            attr = node.func.attr
            if attr not in PRIVATE_STORAGE_ATTRS:
                continue
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
                continue
            counts[attr] = counts.get(attr, 0) + 1
        for attr, count in sorted(counts.items()):
            allowed = ALLOWED_PRIVATE_STORAGE_CALLS.get((path.name, attr), 0)
            if count > allowed:
                errors.append(
                    f"encapsulation.cockpit: _dev/tools/cockpit/{path.name} has {count} cross-module "
                    f"call(s) to .{attr}() (allowed: {allowed}); use public read-only helpers "
                    "(Workspace.readonly_connection / instructions.default_readonly)"
                )


def _check_hygiene(root: Path, errors: list[str]) -> dict[str, Any]:
    # 1. Git tracked-file hygiene
    tracked_checked = 0
    if (root / ".git").exists():
        res = subprocess.run(
            ["git", "-C", str(root), "ls-files"],
            capture_output=True,
            text=True,
            check=True,
        )
        tracked = res.stdout.splitlines()
        tracked_checked = len(tracked)
        forbidden = [
            ("_dev/runs/", re.compile(r"^_dev/runs/")),
            ("state/", re.compile(r"(^|/)state/")),
            ("node_modules/", re.compile(r"(^|/)node_modules/")),
            ("secrets/auth", re.compile(r"(^|/)(\.env|auth\.json|\.credentials\.json|.*oauth-token|30-access\.conf)$")),
            ("__pycache__/pyc", re.compile(r"(__pycache__/|\.pyc$)")),
        ]
        for label, pat in forbidden:
            hits = [f for f in tracked if pat.search(f)]
            if hits:
                errors.append(f"hygiene.git: forbidden tracked files ({label}): {hits[:5]}")

    # 2. Legacy 24-column / v0 schema fallbacks
    legacy_re = re.compile(r"\b(24[-_ ]col(?:umn)?s?|pre-reset|legacy_schema|v0_schema)\b", re.I)
    skip_names = {"repo_check.py", "verify_contracts.py"}
    for path in sorted((root / "_dev/tools").rglob("*.py")):
        if "node_modules" in path.parts or path.name in skip_names:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if legacy_re.search(line):
                errors.append(f"hygiene.legacy: {path.relative_to(root)}:{lineno}: {line.strip()[:100]}")

    # 3. Relative markdown links in active (existing) docs outside historical alignment_sprint/
    # Validates only links that exist so pruned doc sets pass cleanly.
    md_files = sorted(
        p for p in root.rglob("*.md")
        if ".git" not in p.parts
        and "node_modules" not in p.parts
        and "_dev/alignment_sprint" not in p.relative_to(root).as_posix()
    )
    links_checked = 0
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            links_checked += 1
            resolved = (md.parent / path_part).resolve()
            if not resolved.exists():
                errors.append(f"docs.links: broken link in {md.relative_to(root)} -> {target}")

    return {"tracked_files": tracked_checked, "md_files": len(md_files), "md_links_checked": links_checked}


def _check_dist(root: Path, errors: list[str]) -> None:
    fe_dir = root / "_dev/tools/cockpit/frontend"
    dist_dir = root / "_dev/tools/cockpit/dist"
    vite_bin = fe_dir / "node_modules/.bin/vite"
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
            cwd=str(fe_dir),
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            errors.append(f"frontend.dist: vite build failed: {res.stderr.strip() or res.stdout.strip()}")
            return
        built = {
            p.relative_to(out_dir).as_posix(): _sha256(p)
            for p in sorted(out_dir.rglob("*")) if p.is_file()
        }
        tracked = {
            p.relative_to(dist_dir).as_posix(): _sha256(p)
            for p in sorted(dist_dir.rglob("*")) if p.is_file()
        }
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
    _check_ssot(root, errors)
    _check_cockpit_encapsulation(root, errors)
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
        note = f" ({s['bash_note']})" if s.get("bash_note") else ""
        print(
            f"repo_check: {status} "
            f"[py={s.get('python_files', 0)}, bash={s.get('bash_syntax', 'unknown')}, "
            f"fe={s.get('frontend_files_parsed', 0)}, "
            f"filings={s.get('manifest_filings', 0)}, seed={s.get('seed_deals', 0)}, "
            f"md_links={s.get('md_links_checked', 0)}]{note}"
        )
        for err in result["errors"]:
            print(f"  ERROR: {err}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
