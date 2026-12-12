# AGENTS.md

Rules for `sec-auction` (Austin Li and Alex Gorbenko)

- **Blind extraction.** Use only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), the supplied `schema.json` and the assigned filing.
  Do not consult `_dev/`, `ref/`, other ledgers, prior reviews, Git history, the web or outside knowledge.
- **Development and review.** Follow the [current decisions](_dev/alignment_sprint/DECISIONS.md#current-decisions).
  Keep deal examples out of the blind guide. A human must approve the review.
- **Approvals.** Obtain Austin's approval for paid runs (`run_model.py launch` or `effort_sweep.py run`), changes to the guide,
  exports to `extraction/` and deployment to `~/work/Projects/ledger-live`.
- **Data.** Use one `ledger-json-v2` ledger per deal. Generate the schema from `ledger.spec`.
  Derive the economic measures once. Project Excel from the ledger for audit only. Keep earlier formats read-only.
- **Verification.** Do not write or extend tests. Do not run test suites.
  Run the repository lint command `python3 _dev/tools/repo_check.py`. Use the real CLI with real data.
  Use browser tools for the cockpit. Inspect the results and report what you saw.
- **Git.** Open a pull request from your branch into `extraction-v2`. Never push directly to the base.
  Never commit secrets or `_dev/runs/`.
