# SEC auction

- Blind extraction uses only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), supplied schema and assigned filing. Exclude other ledgers, reviews, history and outside knowledge. A requested repair may also use its own first pass and error report. Fix only those errors.
- For development, follow the [current decisions](_dev/alignment_sprint/DECISIONS.md#current-decisions). Keep rulings and sources there. Keep the guide general. Excel is for audit only.
- A human accepts proposed edits and signs off on deals separately. Get Austin’s approval for paid runs, guide changes, exports to `extraction/` and deployment to `~/work/Projects/ledger-live`.
- Run `python3 _dev/tools/repo_check.py --check-dist`. Exercise changed paths on real inputs, including in a browser for cockpit changes. Report gaps.
- Use a branch and PR into `extraction-v2`. Keep credentials and `_dev/runs/` out of Git.
