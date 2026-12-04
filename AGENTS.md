# AGENTS.md

Rules for `sec-auction` (Austin Li & Alex Gorbenko):

- **Blind extraction:** Use only [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md) and the assigned filing; never read `_dev/`, `ref/`, other workbooks, git history, or web/outside knowledge.
- **Approvals:** Austin's approval is required for paid CLI extractions (`run_model.py launch`, `effort_sweep.py run`), edits to [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md) (must be general), exports to `extraction/`, and live VM deploys (`~/work/Projects/ledger-live`).
- **Schema & style:** Version 1 schema only (no legacy fallbacks); keep code lean with one source of truth; avoid mock-heavy test suites; write concisely in plain English.
- **Verify:** Run `python3 _dev/tools/repo_check.py`, `pytest -q _dev/tools/verify_contracts.py`, and real-input checks.
- **Git:** Open a PR from a branch into `extraction-v2`; never push directly or commit secrets/`_dev/runs/`.
