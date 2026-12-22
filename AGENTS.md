# SEC auction

**Extracting a deal?** Read only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), the supplied schema and the assigned filing. A requested repair adds its first pass and error report. Nothing else here, in `_dev/`, in `ref/`, in the history or from outside knowledge may inform a reading. The rest of this file is for development.

## Austin decides

Ask him before a paid model run, a guide edit, an export to `extraction/` or a deploy to `~/work/Projects/ledger-live`. Approval for one does not cover the next. Accepting a proposed edit and signing off a record are separate human acts. Never do either for him.

He is a financial economist. Report in plain language: what is settled, what needs his call and what you could not check.

## Method

[Current decisions](_dev/alignment_sprint/DECISIONS.md#current-decisions) govern. Record a new ruling there with its source and delete the wording it replaces. The code can lag a recent ruling, so check both before you describe what the program does.

Keep the guide general, with no deal named in it. A guide edit also changes its version and hash in `_dev/tools/ledger/spec.py`. Excel files are for audits only.

## Work

- Do what was asked. List other work worth doing at the end and leave it alone.
- Treat another agent's finding as a claim to check.
- Run the tests for what you changed once, with `python3 -m pytest -q _dev/tools`. Run `python3 _dev/tools/repo_check.py --check-dist` once at the end. Check further only for a risky change, such as a new count or a data migration.
- Try a changed calculation on a real ledger and a cockpit change in a browser. After a frontend change, run `npm run build` in `_dev/tools/cockpit/frontend`.
- Open PRs into `extraction-v2`. Never commit secrets or `_dev/runs/`.
