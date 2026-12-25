# SEC auction

**Extracting a deal?** Read only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), the supplied schema and the assigned filing, and run only the check you are given. Nothing else here, in `_dev/`, in `ref/`, in the history or from outside knowledge may inform a reading. The rest of this file is for development.

## Austin decides

Ask him before a paid model run, a guide edit, an export to `extraction/` or a deploy to `~/work/Projects/ledger-live`. Approval for one does not cover the next. Accepting a proposed edit and signing off a record are separate human acts. Never do either for him.

He is a financial economist. Report in plain language: what is settled, what needs his call and what you could not check.

## Method

The [guide](SEC_Deal_Ledger_Extraction_Instruction.md) holds the rules for reading and the [decisions log](_dev/alignment_sprint/DECISIONS.md) holds what the program concludes. The ledger records facts and the estimation decides what to make of them. When a ruling changes, change the rule itself and delete the old wording. If the guide or the program departs from the log, the log wins: fix the program, propose the guide edit and report both.

Keep the guide short, general and free of deal names. It is guidance to be read in context, not a rulebook. What the program concludes has tests in `_dev/tools/test_auction.py`.

## Rulings

- **Before asking him about a rule,** search the log and its history: `git log -p -S'<word>' -- _dev/alignment_sprint/DECISIONS.md`. Ask only if no ruling covers it.
- **A rewrite carries every ruling across.** List each one it would drop or change on its own line, with the old rule, the new rule and a deal it alters. Approval of the whole does not cover a change that was not listed.

## Work

- Prefer deleting to adding. A new field, flag or check needs a real deal that requires it and a use in the estimation.
- Do what was asked. List other work worth doing at the end and leave it alone.
- Treat another agent's finding as a claim to check.
- Run `python3 -m pytest -q _dev/tools` once at the end. Try a changed calculation on a real ledger, and a change to the site in a browser.
- Open PRs into `extraction-v2`. Never commit secrets or `_dev/runs/`.
