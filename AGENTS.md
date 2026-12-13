# SEC auction

- Blind extraction uses only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), supplied schema and assigned filing. No `_dev/`, `ref/`, history or outside knowledge. On requested repairs add only the first pass and its error report. Fix only reported errors.
- In development, follow [current decisions](_dev/alignment_sprint/DECISIONS.md#current-decisions). Record rulings and sources there. Keep the guide general. Use Excel only for audits.
- A human accepts proposals and signs off separately. Get Austin’s approval for paid runs, guide edits, exports to `extraction/` and deploys to `~/work/Projects/ledger-live`.
- Run `python3 _dev/tools/repo_check.py --check-dist`. Test changed paths on real inputs and cockpit changes in a browser. Report gaps.
- Open PRs into `extraction-v2`. Never commit secrets or `_dev/runs/`.
