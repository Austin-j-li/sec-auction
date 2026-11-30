# AGENTS.md

Canonical project rules for all agents working on `sec-auction` (takeover-auction deal-ledger extraction for Austin Li and Alex Gorbenko).

## Blind extraction rules (non-negotiable)
If you are asked to extract a deal:
- Use only [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md) (or the pinned instruction file supplied to the run) and the assigned filing.
- Save the four-sheet workbook to `extraction/<deal>.xlsx` (or the run's assigned output path).
- Never read `_dev/`, `ref/`, other workbooks in `extraction/`, or git history. They contain analyses and hand-coded answers that invalidate a blind extraction.
- Never use the web or identify anonymous bidders from outside knowledge.

## Authority & guardrails
- **Inside the cockpit** (`https://lines.dealextract.org`): Austin and Alex may each add deals, publish instruction versions, and launch extractions on their own connected accounts.
- **Outside the cockpit (CLI / agent sessions):**
  - Paid extraction runs (`run_model.py launch`, `effort_sweep.py run`, or direct model extractions) require Austin's explicit command naming the runs. Before relaunching an interrupted or rejected command, check `run_model.py status`.
  - Edits to [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md) require Austin's approval and must be general (never a single-deal patch).
  - Deploying to the live VM cockpit (`~/work/Projects/ledger-live`) requires a deployment request from Austin; follow [_dev/CLOUD_DEPLOYMENT.md](_dev/CLOUD_DEPLOYMENT.md).
- **Isolation & checking:** Run `_dev/tools/check_lean.py` offline after extraction, never inside the extractor's sandbox. Revision passes (showing a workbook and findings) are separate, explicitly requested runs that preserve the blind original.

## Layout
- `SEC_Deal_Ledger_Extraction_Instruction.md` — active extraction instruction (current version and hash in [_dev/STATUS.md](_dev/STATUS.md)).
- `raw_filing/` — repository EDGAR filings and `MANIFEST.csv` (source URLs and SHA-256 hashes).
- `extraction/` — exported blind deal workbooks (`<deal>.xlsx`), populated only via export on Austin's request.
- `ref/` — Alex's collection instructions, voice notes, hand-coded workbook (evaluation only, never for extraction), and `seed.csv` (identifying metadata only).
- `_dev/` — current status ([_dev/STATUS.md](_dev/STATUS.md)), operational guides ([_dev/CLOUD_DEPLOYMENT.md](_dev/CLOUD_DEPLOYMENT.md), [_dev/COCKPIT_APP_SPEC.md](_dev/COCKPIT_APP_SPEC.md)), decision log ([_dev/alignment_sprint/DECISIONS.md](_dev/alignment_sprint/DECISIONS.md)), and pipeline/cockpit code ([_dev/tools/README.md](_dev/tools/README.md)).

## Pipeline development
- Read [_dev/STATUS.md](_dev/STATUS.md) first before changing pipeline or cockpit code.
- Work only with the current Version 1 schema; do not restore pre-reset artifacts from Git history or add legacy schema fallbacks.
- **Keep it lean:** avoid speculative abstractions, redundant documentation, and bureaucratic ceremony. Prefer one canonical source of truth over duplicated rules or registries.
- **Verification:** Verify code changes by running the changed CLI, checker, analyzer, or cockpit UI on real filings and workbooks and reporting what you ran and observed. Keep any invariant or schema-contract checks small and grounded in real inputs; do not add test frameworks or mock-heavy test suites.
- **Git & hygiene:** Branch from `extraction-v2`, commit and push to `origin` (`Austin-j-li/sec-auction`, public), and open a pull request into `extraction-v2` (Austin merges). Never push directly to `extraction-v2`, force-push, or commit secrets, credentials, caches, or temporary run folders. Delete temporary `_dev/runs/` scaffolding once results are recorded.
- **Writing:** Write concisely in plain English for an economics researcher; lead with what changed for the deal ledger.
