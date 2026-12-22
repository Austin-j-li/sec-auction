# SEC auction

**Extracting a deal?** Read only the [guide](SEC_Deal_Ledger_Extraction_Instruction.md), the supplied schema and the assigned filing. A requested repair adds its first pass and error report. Nothing else here, in `_dev/`, in `ref/`, in the history or from outside knowledge may inform a reading. The rest of this file is for development.

## Austin decides

Ask him before a paid model run, a guide edit, an export to `extraction/` or a deploy to `~/work/Projects/ledger-live`. Approval for one does not cover the next. Accepting a proposed edit and signing off a record are separate human acts. Never do either for him.

He is a financial economist. Report in plain language: what is settled, what needs his call and what you could not check.

## Method

The [guide](SEC_Deal_Ledger_Extraction_Instruction.md) holds the rules and the [decisions log](_dev/alignment_sprint/DECISIONS.md) holds what they mean in real deals. When a ruling changes, change the rule itself and delete the old wording. If the guide, the program or the key departs from the log, the log wins: fix the program or the key, propose the guide edit and report both.

Keep the guide short, general and free of deal names. A guide edit also changes its hash in `_dev/tools/auction/format.py`. Each rule in it has a test in `_dev/tools/test_auction.py`.

## Settled rulings

Every ruling in the log is settled. Apply it. Only Austin or Alex reopens one, by naming it.

- **A review, audit or rewrite takes the log as given.** It checks that the guide, the program and the key follow the log. Put that in the brief of every reviewer and subagent.
- **An objection is one line at the end of the report,** with the filing passage behind it. Work continues under the ruling.
- **Before asking him about a rule,** search the log and its history: `git log -p -S'<word>' -- _dev/alignment_sprint/DECISIONS.md`. Ask only if no ruling covers it.
- **A rewrite carries every ruling across.** List each one it would drop or change on its own line, with the old rule, the new rule and a deal it alters. Approval of the whole does not cover a change that was not listed.

## Work

- Prefer deleting to adding. A new field, flag or check needs a real deal that requires it.
- Do what was asked. List other work worth doing at the end and leave it alone.
- Treat another agent's finding as a claim to check.
- Run `python3 -m pytest -q _dev/tools` and `python3 _dev/tools/repo_check.py` once at the end. Try a changed calculation on a real ledger, and a change to the site in a browser.
- Open PRs into `extraction-v2`. Never commit secrets or `_dev/runs/`.
