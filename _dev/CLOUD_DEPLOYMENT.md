# Deploying the Live Cockpit

How releases reach `https://lines.dealextract.org` on the VM (`econ-phd-04`, user `uctpiaj`), whether triggered locally on the VM or from a Claude cloud session through ARC.

## Paths & services

- **Repository / base branch:** `Austin-j-li/sec-auction`, base branch `extraction-v2`.
- **Development checkout:** `/home/uctpiaj/work/Projects/sec-auction`
- **Live deployment worktree:** `/home/uctpiaj/work/Projects/ledger-live` (detached HEAD)
- **Live state & DB:** `/home/uctpiaj/work/Projects/ledger-live/_dev/cockpit/state/workspace.sqlite3`
- **Backups:** `/home/uctpiaj/backups/ledger-live` (release backups under `releases/`)
- **Systemd user units:** `ledger-cockpit.service`, `ledger-worker.service`, `ledger-backup.timer` (canonical reference copies in `_dev/tools/cockpit/deploy/`).

## Authority & invariants

- A deployment request from Austin authorizes the full release sequence in that session; code prep alone does not authorize a release. Austin merges PRs first.
- Always deploy a **full 40-character commit SHA** (never infer from a moving branch).
- Ordinary app releases need **no Cloudflare API token** and must not modify DNS, Access policies, tunnel credentials, provider accounts, or systemd Access drop-ins. Never print or commit secrets.
- Never run `git clean`, forced checkouts, state resets, or credential changes during a routine release.

## Prepare a release

1. Complete and verify the change on a feature branch (build frontend `dist/` and commit it if frontend `src/` changed).
2. Open a PR into `extraction-v2`; wait for Austin to merge (or specify the exact target commit SHA).
3. Inspect `git diff <live-sha>..<target-sha>` for dependency, instruction, or SQLite schema changes; prepare a migration/rollback plan before stopping services if the schema changes.

## Apply the release

Use the tracked release script [release.sh](tools/cockpit/deploy/release.sh) (supports `--dry-run` for read-only preflight):

```bash
# Directly on the VM:
_dev/tools/cockpit/deploy/release.sh --dry-run <40-char-sha>
_dev/tools/cockpit/deploy/release.sh <40-char-sha>

# From a Claude cloud session via ARC:
arc health
arc exec condenser "/home/uctpiaj/work/Projects/sec-auction/_dev/tools/cockpit/deploy/release.sh <40-char-sha>" --timeout 3600 --detach
arc status <JOB_ID>
```

`release.sh` automatically enforces every safety gate:
1. Acquires an exclusive lock (`~/work/sec-auction-deploy.lock`).
2. Fetches the target commit into `ledger-live` without touching `sec-auction`, verifies `ledger-live` is clean, and checks disk space.
3. Queries `workspace.sqlite3` read-only for unfinished jobs (anything outside `completed`, `failed`, `timed_out`, `cancelled`) and active runner PIDs; aborts if busy.
4. Stops `ledger-cockpit.service`, **rechecks** the queue (restarts cockpit and aborts if a job arrived in the gap), then stops `ledger-worker.service` and `ledger-backup.timer` and waits for any active `ledger-backup.service`.
5. Creates a verified pre-release backup under `~/backups/ledger-live/releases/<timestamp>-before-<short-sha>/` via `backup.py create`.
6. Checks out `<40-char-sha>` detached (preserving ignored `state/`), starts `ledger-cockpit.service`, verifies `127.0.0.1:8778/api/session` (`user: unknown`, `can_edit: false`) and `401` on `/api/deals`, then starts `ledger-worker.service`, restores `ledger-backup.timer`, and writes a release receipt under `~/work/sec-auction-deployment/releases/`.

## Parallel extraction limits

Default caps are **4 concurrent runs total** and **2 per user** (`COCKPIT_PARALLEL_TOTAL`, `COCKPIT_PARALLEL_PER_USER`, integers 1–32, per-user ≤ total). For an authorized high-concurrency batch, set identical values on both `ledger-cockpit.service` and `ledger-worker.service` via a temporary drop-in, then remove it and reload/restart once the batch completes.

## Failure & recovery

- If preparation fails before `git checkout --detach`, `release.sh` restores the previous service states.
- If startup fails after checkout, leave `ledger-worker.service` stopped while inspecting `journalctl --user -u ledger-cockpit.service`. Roll back to the previous commit only if it is compatible with the current DB schema; never overwrite new user work from a backup without Austin's explicit authorization.
- After recovery or release, confirm the feature in the authenticated browser at `https://lines.dealextract.org` (never launch a paid extraction solely to smoke-test a deploy).

## Appendix: Claude cloud environment (`claude.ai/code`)

- **Project & environment:** `sec-auction` (`env_01SohAnkv8aZfd2kKUSq2mjV`), GitHub repo `Austin-j-li/sec-auction`, full network, protected ARC credential targeting `arc.dealextract.org` (`/usr/local/bin/arc`). Do not copy credentials into setup scripts or env vars.
- **Project instructions:** Point cloud threads at `AGENTS.md`, `CLAUDE.md`, and `_dev/STATUS.md` rather than duplicating policy text in project settings.
- **Optional VM Remote Control:** `systemctl --user enable --now sec-auction-remote.service` runs `claude remote-control --spawn worktree` in `~/work/Projects/sec-auction` (stop with `disable --now` when unused).
