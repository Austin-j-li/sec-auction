# Pipeline Tools

Run commands from the repository root after reading [AGENTS.md](../../AGENTS.md). All tools enforce the current Version 1 schema (29-column `Deal ledger`). The active root instruction is **v1.3** (plain-English simplification of v1.2, 1 Dec 2026; see [STATUS.md](../STATUS.md)). Examples below do not authorize paid model runs.

## Environment

- Python 3.10+ with dependencies in [requirements.txt](requirements.txt) (`openpyxl`, `beautifulsoup4`). Installed versions are recorded in each run's `metadata.json`.
- Isolated runs require Linux `bubblewrap` (`bwrap`), `/usr/bin/python3` (for `netbridge.py`), and the relevant provider CLI (`claude`, standalone `codex`, or `agy`) on `PATH` or pinned via `SEC_CLAUDE_BIN`, `SEC_CODEX_BIN`, `SEC_AGY_BIN`.
- **Credentials (never stored in the repo or run dir):**
  - Claude (`opus`): OAuth token file at `~/.config/sec-extraction/claude-oauth-token` (mode 600, override via `SEC_CLAUDE_OAUTH_TOKEN_FILE`), passed into the sandbox via inherited FD pipe.
  - Codex (`sol`): `~/.codex/auth.json` (override via `SEC_CODEX_AUTH_FILE`), mounted read-only; refuses tokens within 7 hours of expiry.
  - Antigravity (`agy`): `~/.gemini/antigravity-cli/antigravity-oauth-token` (mode 600, override via `SEC_AGY_AUTH_FILE`), copied into ephemeral sandbox state outside the run dir.
- **Network isolation:** Sandboxes run with `bwrap --unshare-all`. Outbound traffic goes only through `netbridge.py` → `AllowlistProxy` on port 443 to provider API hosts (`NETWORK_HOSTS` in `sandbox/run_model.py`: `api.anthropic.com` for Claude; `chatgpt.com` and `api.openai.com` for Codex; `daily-cloudcode-pa.googleapis.com`, `cloudcode-pa.googleapis.com`, `aicode.googleapis.com`, `oauth2.googleapis.com`, and `www.googleapis.com` for Antigravity). Every proxy request is logged to `network.jsonl`.

## Mechanical checking

```bash
python3 _dev/tools/check_lean.py --workbook extraction/<deal>.xlsx --filing raw_filing/<filing>.htm --output _dev/runs/<deal>/check.json [--markdown _dev/runs/<deal>/findings.md]
```

Offline validator for workbook schema (canonical Version 1 definitions live in `schema.py`), dates, labels, cross-sheet links, contiguous filing quotes, and within-row consistency. Accepts both 4-sheet workbooks and 5-sheet cockpit exports (trailing `Source` sheet). Pass `--markdown` to emit numbered plain-text findings for a revision pass. Exit status: `0` (no errors), `1` (errors), `2` (unreadable input).

## Isolated runs (`sandbox/run_model.py`)

```bash
python3 _dev/tools/sandbox/run_model.py prepare --provider opus --run-dir _dev/runs/<run> --deal <deal> --filing <filing>.htm \
  [--filing-dir <dir>] [--instruction <file>] [--model <model>] [--effort <level>] [--service-tier priority|standard] [--timeout-minutes <n>]
python3 _dev/tools/sandbox/run_model.py launch --provider opus --run-dir _dev/runs/<run>
python3 _dev/tools/sandbox/run_model.py status --runs-dir _dev/runs
```

- **Providers, models & defaults** (single canonical registry in [models.py](models.py), imported by `sandbox/run_model.py`, `effort_sweep.py`, and `cockpit/runs.py` and served to the cockpit UI; default effort is `high` for every engine):
  - `--provider opus`: default `claude-opus-5-5`; also `claude-fable-5-2` (`low`–`max`).
  - `--provider sol`: default `gpt-6.2-sol`; also `gpt-6.2-astra` (plus earlier `gpt-6.1-sol`, `gpt-6-astra`; `low`–`max`). All Codex engines default to standard speed (`--service-tier standard`); pass `--service-tier priority` for Fast tier.
  - `--provider agy`: default `gemini-4-neon`; also `gemini-4-carbon` (`low`–`high`) and `gemini-4-hydrogen` (`low`–`xhigh`).
- `prepare` snapshots inputs and hashes; `launch` / `worker` re-verify hashes and run up to `MAX_CONTINUATIONS` (2) resumes if the deliverable is still missing.
- **Revision mode** (explicit, non-blind): pass `--revise-from <4-sheet.xlsx> --report <findings.md>`.
- **Tool restrictions:** Claude runs with `Bash,Read,Write` only (`CLAUDE_ENV` disables refusal fallback and telemetry); Codex disables connectors/web/browser/subagents; Antigravity mounts a read-only `PreToolUse` allowlist hook (`sandbox/agy_hook.py`) and audits the event stream on exit.
- **Receipts:** `status.json` records outcome (`completed`, `failed` + `failure_reason`, or `timed_out`) and usage. Record needed outputs and delete temporary `_dev/runs/` folders afterward.

## Effort sweeps (`effort_sweep.py`)

```bash
python3 _dev/tools/effort_sweep.py plan --packet <dir> --deals <d1,d2> --arms opus:claude-opus-5-5:high sol:gpt-6.2-astra:high [--replicates 2] [--seed <n>] [--service-tier priority|standard]
SEC_CLAUDE_BIN=<bin> SEC_CODEX_BIN=<bin> python3 _dev/tools/effort_sweep.py run --packet <dir> --concurrency 3
python3 _dev/tools/effort_sweep.py summarize --packet <dir>
```

Runs interleaved multi-arm comparisons through `run_model.py`, verifies pinned binary/instruction hashes, runs `check_lean.py` outside the sandbox, and summarizes cost, timing, checker counts, and replicate agreement.

## Review, diff & analysis helpers

```bash
python3 _dev/tools/diff_workbooks.py <before.xlsx> <after.xlsx> [--by-quote] [--include-source]
python3 _dev/tools/derive_analysis.py <ledger.xlsx> --out <new-dir> [--deal <deal>]
python3 _dev/tools/review_list.py <ledger.xlsx> [--high-only] [--disable CATEGORY] [--output <review.json>]
python3 _dev/tools/compare_alex.py <ledger.xlsx> --out <new-dir> [--deal <deal>] [--alex <xlsx>] [--seed <csv>]
```

- `derive_analysis.py` produces estimation CSVs (`bids`, `other_scope`, `rounds`, `participation`, `deal`, `questions`) plus `manifest.json` with T0–T3 formality variants (`default: None`). Refuses to write inside `extraction/`, `raw_filing/`, or `ref/`.
- `review_list.py` builds the human must-flag review queue (shared with the cockpit Review tab), ordered highest-impact first with `priority` (`high`/`low`) so low-impact items stay hidden behind a toggle by default.
- `compare_alex.py` reads `ref/` for post-hoc evaluation only — never run where an extraction session can see its output.

## Filing inputs & storage contract

```bash
python3 _dev/tools/fetch_filing.py <deal> [--dir <folder>] [--force]
python3 _dev/tools/fetch_filing.py --verify [--dir <folder>]
python3 _dev/tools/fetch_filing.py --list <name>
```

- **Tracked repository filings (`raw_filing/`):** 8 sample filings + `MANIFEST.csv` kept in Git for standalone checking.
- **Cockpit-added filings (`_dev/cockpit/state/filings/<slug>/`):** Stored byte-for-byte with SHA-256 metadata in SQLite `added_deals` and backed up nightly by `cockpit/backup.py` (which dereferences regular-file symlinks in `filings/`).
- **External / RDSS storage (`SEC_FILINGS_DIR` or `/mnt/rdss/austin/data/sec-auction/sec_filings`):** Pass `--dir` to `fetch_filing.py` for bulk downloads, or set `SEC_FILINGS_DIR` so cockpit-added filings write bytes externally (symlinked from `_dev/cockpit/state/filings/<deal>/` so `backup.py` still dereferences and backs them up) and lookup caches write to `SEC_FILINGS_DIR/.lookups/`. `sandbox/run_model.py --filing-dir` accepts `raw_filing/`, `_dev/cockpit/state/filings/<deal>/`, `SEC_FILINGS_DIR`, and RDSS while blocking `ref/`. `make_seed.py` rebuilds `ref/seed.csv` from identifying columns only.

## Verification

See [AGENTS.md](../../AGENTS.md#pipeline-development): verify changes against real filings, workbooks, or cockpit pages rather than adding test frameworks.
