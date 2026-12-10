# AGENTS.md

Rules for `sec-auction` (Austin Li & Alex Gorbenko):

- **Blind extraction:** Use only [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md), the supplied `schema.json`, and the assigned filing; never read `_dev/`, `ref/`, other ledgers, git history, or web/outside knowledge.
- **Approvals:** Austin's approval is required for paid CLI extractions (`run_model.py launch`, `effort_sweep.py run`), edits to [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md) (must be general), exports to `extraction/`, and live VM deploys (`~/work/Projects/ledger-live`).
- **Schema & style:** `ledger-json-v1` JSON schema only (no Excel/legacy fallbacks; read-only Excel audit export is projected from JSON); keep code lean with one source of truth; avoid mock-heavy test suites; write concisely in plain English.
- **Verify:** Run `python3 _dev/tools/repo_check.py`, `pytest -q _dev/tools/verify_contracts.py _dev/tools/test_ledger_contracts.py`, and real-input checks.
- **Git:** Open a PR from a branch into `extraction-v2`; never push directly or commit secrets/`_dev/runs/`.
