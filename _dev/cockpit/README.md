# Ledger Cockpit Operator Guide

Shared web app (`https://lines.dealextract.org`) for running blind extractions, inspecting filings, reviewing/editing working copies, and managing instruction versions. Product contract: [COCKPIT_APP_SPEC.md](../COCKPIT_APP_SPEC.md). Releases: [CLOUD_DEPLOYMENT.md](../CLOUD_DEPLOYMENT.md).

## Workflow

1. **Connect accounts (`Settings`)**: Austin and Alex connect their own Claude, ChatGPT (Codex), or Google AI (Antigravity) accounts. Credentials are stored outside the repo and state folder (`~/.config/sec-extraction/users/<user>/`, mode 600) and are never shared across users.
2. **Add deals (`Add deal`)**: Search `ref/seed.csv` or paste an EDGAR index/filing URL. The worker fetches the filing, lets you confirm the main document, and saves it with its source metadata. Deals stay pending until their first extraction completes.
3. **Run extractions (`Extract`)**: Select an engine, effort, and published or draft instruction. The worker runs the isolated bubblewrap sandbox (`run_model.py`), then runs `check_lean.py` offline. The first completed run becomes the deal's immutable base version and initializes its working copy; later runs add read-only originals without overwriting the working copy (changing the base requires an explicit **Rebase**).
4. **Review & edit**: Inspect the filing side-by-side with `Deal ledger`, `Rounds`, `Questions` (`Q` questions and `R` review items), and `Deal facts`. Stage edits and save with a reason; comments, attribution, history, and comparisons live in SQLite. The **Review** tab shows mechanical checker findings and the `review_list.py` must-flag queue. A clean check is mechanical verification, not research acceptance.
5. **Instructions (`Instructions`)**: Edit drafts, compare diffs, and publish immutable versions or switch the default for future runs. App changes never touch `SEC_Deal_Ledger_Extraction_Instruction.md` automatically; repository export uses `_dev/tools/cockpit/export_repo.py` on Austin's request.
6. **Export Excel**: Default export adds a 5th `Source` provenance sheet; choose **Four sheets only (checker format)** when exporting a file to pass to `check_lean.py`.

## Operations

- Supported engines, efforts, and tiers are defined in `_dev/tools/cockpit/runs.py` and `_dev/tools/sandbox/run_model.py` (see [tools README](../tools/README.md)).
- Live state lives in ignored `_dev/cockpit/state/` inside the deployment worktree (`~/work/Projects/ledger-live`), backed up nightly to `~/backups/ledger-live/`.
- Public and loopback API reads (except `/api/session`) require a verified Cloudflare Access JWT (`_dev/tools/cockpit/access.py`, `COCKPIT_REQUIRE_ACCESS=1`).
- Original fresh-state cutover record: [SWITCHOVER.md](../alignment_sprint/SWITCHOVER.md). For all ongoing releases, use [CLOUD_DEPLOYMENT.md](../CLOUD_DEPLOYMENT.md).
