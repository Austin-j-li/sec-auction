# AGENTS.md

Rules for `sec-auction` (Austin Li and Alex Gorbenko)

- **Blind first pass.** Use only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), the supplied `schema.json` and the assigned filing.
  Do not consult `_dev/`, `ref/`, other ledgers, prior reviews, Git history, the web or outside knowledge.
  A requested mechanical repair may also use its own first pass and error report. Fix only the reported errors.
- **Development and review.** Follow the [current decisions](_dev/alignment_sprint/DECISIONS.md#current-decisions).
  Keep only current rulings and their sources there. Git alone preserves superseded decisions.
  Keep deal examples out of the blind guide. Ask Astra may propose edits. A human must accept edits and approve the review.
- **Approvals.** Obtain Austin's approval for paid runs (`run_model.py launch` or `effort_sweep.py run`), changes to the guide,
  exports to `extraction/` and deployment to `~/work/Projects/ledger-live`.
- **Data.** Use one `ledger-json-v2` ledger per deal. Generate the schema from `ledger.spec`.
  Check the assigned SEC filing date and the actual guide and schema hashes. A version label alone cannot establish compatibility.
  Derive the economic measures once. Project Excel from the ledger for audit only. Keep earlier formats read-only.
- **Verification.** Do not write or extend tests. Do not run test suites.
  Run the repository lint command `python3 _dev/tools/repo_check.py --check-dist`. Use the real CLI with real data.
  Use browser tools for the cockpit. Inspect the results and report what you saw.
- **Git.** Open a pull request from your branch into `extraction-v2`. Never push directly to the base.
  Never commit secrets or `_dev/runs/`.
