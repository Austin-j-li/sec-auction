#!/usr/bin/env bash
# Deploy a specific full 40-char Git commit SHA to ~/work/Projects/ledger-live.
# Usage:
#   release.sh [--dry-run] <40-char-commit-sha>
#
# Enforces exclusive VM lock, clean live tree, empty job queue (checked before and
# after stopping cockpit), verified pre-release backup, detached checkout, and
# loopback Access smoke checks. Never modifies systemd units, credentials, or state/.

set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
  shift
fi

TARGET_SHA="${1:-}"
if [[ ! "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Usage: $0 [--dry-run] <full-40-char-commit-sha>" >&2
  exit 2
fi

LIVE_DIR="${LIVE_DIR:-$HOME/work/Projects/ledger-live}"
DB_PATH="$LIVE_DIR/_dev/cockpit/state/workspace.sqlite3"
LOCK_FILE="${LOCK_FILE:-$HOME/work/sec-auction-deploy.lock}"
BACKUP_ROOT="${BACKUP_ROOT:-$HOME/work/backups/ledger-live/releases}"
KEEP_RELEASES="${KEEP_RELEASES:-5}"
RECEIPT_ROOT="${RECEIPT_ROOT:-$HOME/work/sec-auction-deployment/releases}"
PORT="${COCKPIT_PORT:-8778}"

COCKPIT_UNIT="ledger-cockpit.service"
WORKER_UNIT="ledger-worker.service"
BACKUP_TIMER="ledger-backup.timer"
BACKUP_SVC="ledger-backup.service"

mkdir -p "$(dirname "$LOCK_FILE")" "$BACKUP_ROOT" "$RECEIPT_ROOT"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "ERROR: another release holds $LOCK_FILE" >&2
  exit 1
fi

check_queue() {
  if [[ ! -f "$DB_PATH" ]]; then
    echo "ERROR: database missing at $DB_PATH" >&2
    return 1
  fi
  python3 - "$DB_PATH" <<'PY'
import sqlite3, sys
db = sys.argv[1]
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
rows = con.execute(
    "SELECT id, state, pid FROM jobs "
    "WHERE state NOT IN ('completed', 'failed', 'timed_out', 'cancelled')"
).fetchall()
con.close()
if rows:
    for r in rows:
        print(f"ACTIVE JOB: id={r[0]} state={r[1]} pid={r[2]}", file=sys.stderr)
    sys.exit(1)
PY
  if pgrep -f 'sandbox/run_model\.py' >/dev/null 2>&1; then
    echo "ERROR: active run_model.py process detected" >&2
    pgrep -af 'sandbox/run_model\.py' >&2 || true
    return 1
  fi
}

# The interpreter and user site that both services use.
live_python() {
  PYTHONUSERBASE="$HOME/work/.local" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 "$@"
}

PREV_SHA="$(git -C "$LIVE_DIR" rev-parse HEAD)"
SHORT_TARGET="${TARGET_SHA:0:7}"
SHORT_PREV="${PREV_SHA:0:7}"
STAMP="$(date -u +%Y%m%d-%H%M%SZ)"

echo "Live checkout : $LIVE_DIR"
echo "Current commit: $PREV_SHA"
echo "Target commit : $TARGET_SHA"

# Verify live checkout has no tracked or untracked source modifications.
STATUS_OUT="$(git -C "$LIVE_DIR" status --porcelain)"
if [[ -n "$STATUS_OUT" ]]; then
  echo "ERROR: live checkout is not clean:" >&2
  echo "$STATUS_OUT" >&2
  exit 1
fi

# Verify the target commit exists. A dry run does not fetch.
if [[ "$DRY_RUN" -eq 0 ]]; then
  git -C "$LIVE_DIR" fetch --quiet origin
fi
if ! git -C "$LIVE_DIR" cat-file -e "${TARGET_SHA}^{commit}" 2>/dev/null; then
  echo "ERROR: commit $TARGET_SHA not found in $LIVE_DIR (fetch origin first)" >&2
  exit 1
fi

# Check the target revision with the interpreter and user site used by both services.
# A release never changes the live Python environment behind an active worker.
REQUIREMENTS="$(git -C "$LIVE_DIR" show "$TARGET_SHA:_dev/tools/requirements.txt")"
live_python - "$REQUIREMENTS" <<'PY'
import importlib
import importlib.metadata
import sys

for line in sys.argv[1].splitlines():
    pin = line.partition("#")[0].strip()
    if not pin:
        continue
    package, sep, required = pin.partition("==")
    if not sep or not required:
        raise SystemExit(f"Expected an exact dependency pin, found {pin!r}")
    try:
        installed = importlib.metadata.version(package)
        if installed != required:
            raise SystemExit(f"Release needs {pin}, found {installed}. Update the service environment first.")
        importlib.import_module({"beautifulsoup4": "bs4"}.get(package, package))
    except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
        raise SystemExit(f"Release needs {pin}. Check the service environment before deployment. {exc}")
PY

# Check free space on backup partition (require >= 2 GiB).
AVAIL_KB="$(df -Pk "$BACKUP_ROOT" | awk 'NR==2 {print $4}')"
if (( AVAIL_KB < 2097152 )); then
  echo "ERROR: less than 2 GiB available under $BACKUP_ROOT (${AVAIL_KB} KiB)" >&2
  exit 1
fi

# Pre-flight queue & runner check.
check_queue

COCKPIT_WAS_ACTIVE="$(systemctl --user is-active "$COCKPIT_UNIT" || true)"
WORKER_WAS_ACTIVE="$(systemctl --user is-active "$WORKER_UNIT" || true)"
TIMER_WAS_ACTIVE="$(systemctl --user is-active "$BACKUP_TIMER" || true)"

echo "Services      : cockpit=$COCKPIT_WAS_ACTIVE worker=$WORKER_WAS_ACTIVE backup-timer=$TIMER_WAS_ACTIVE"
echo "Queue check   : 0 active jobs, 0 runner processes"
echo "Disk free     : $(( AVAIL_KB / 1024 )) MiB under $BACKUP_ROOT"

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "DRY RUN OK: preflight passed; no services touched."
  exit 0
fi

# From here a failure must not leave the site down: return to the previous commit and restart
# whatever was running before.
restore() {
  local code=$?
  trap - EXIT
  echo "ERROR: release failed. Restoring $SHORT_PREV and its services." >&2
  systemctl --user stop "$COCKPIT_UNIT" || true
  if [[ "$(git -C "$LIVE_DIR" rev-parse HEAD)" != "$PREV_SHA" ]]; then
    git -C "$LIVE_DIR" checkout --detach "$PREV_SHA" || echo "ERROR: could not return to $PREV_SHA" >&2
  fi
  if [[ "$COCKPIT_WAS_ACTIVE" == "active" ]]; then systemctl --user start "$COCKPIT_UNIT" || true; fi
  if [[ "$WORKER_WAS_ACTIVE" == "active" ]]; then systemctl --user start "$WORKER_UNIT" || true; fi
  if [[ "$TIMER_WAS_ACTIVE" == "active" ]]; then systemctl --user start "$BACKUP_TIMER" || true; fi
  exit "$code"
}
trap restore EXIT

# Stop cockpit first to block new submissions, then recheck queue.
systemctl --user stop "$COCKPIT_UNIT"
if ! check_queue; then
  echo "ERROR: job became active while stopping cockpit." >&2
  exit 1
fi

# Stop worker & nightly timer; wait if a nightly backup is currently running.
systemctl --user stop "$WORKER_UNIT" "$BACKUP_TIMER"
while [[ "$(systemctl --user is-active "$BACKUP_SVC" || true)" == "active" ]]; do
  echo "Waiting for active $BACKUP_SVC to finish..."
  sleep 2
done

# Pre-release backup (outside nightly retention directory).
BACKUP_DEST="$BACKUP_ROOT/${STAMP}-before-${SHORT_TARGET}"
BACKUP_OUT="$(live_python "$LIVE_DIR/_dev/tools/cockpit/backup.py" create --repo-root "$LIVE_DIR" --dest "$BACKUP_DEST")"
echo "Backup created: $BACKUP_OUT"

# Move detached worktree to exact target SHA (never git clean or force).
git -C "$LIVE_DIR" checkout --detach "$TARGET_SHA"
DEPLOYED_SHA="$(git -C "$LIVE_DIR" rev-parse HEAD)"
if [[ "$DEPLOYED_SHA" != "$TARGET_SHA" ]]; then
  echo "ERROR: HEAD mismatch after checkout ($DEPLOYED_SHA != $TARGET_SHA)" >&2
  exit 1
fi

# Start cockpit and verify loopback Access enforcement before starting worker.
systemctl --user start "$COCKPIT_UNIT"
for _ in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/session" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

SESSION_JSON="$(curl -fsS "http://127.0.0.1:${PORT}/api/session")"
DEALS_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/api/deals")"
echo "Loopback check: /api/session=$SESSION_JSON /api/deals=$DEALS_CODE"

python3 - "$SESSION_JSON" "$DEALS_CODE" <<'PY'
import json, sys
session = json.loads(sys.argv[1])
code = sys.argv[2]
if session.get("user") != "unknown" or session.get("can_edit") is not False:
    raise SystemExit(f"Unexpected unsigned /api/session: {session}")
if code != "401":
    raise SystemExit(f"Expected 401 on unsigned /api/deals, got {code}")
PY

# Restore worker and backup timer to prior active state.
[[ "$WORKER_WAS_ACTIVE" == "active" ]] && systemctl --user start "$WORKER_UNIT"
[[ "$TIMER_WAS_ACTIVE" == "active" ]] && systemctl --user start "$BACKUP_TIMER"
trap - EXIT

# Write release receipt outside the live checkout.
RECEIPT_DIR="$RECEIPT_ROOT/${STAMP}-${SHORT_TARGET}"
mkdir -p "$RECEIPT_DIR"
python3 - "$RECEIPT_DIR/release.json" "$STAMP" "$PREV_SHA" "$DEPLOYED_SHA" "$BACKUP_DEST" "$SESSION_JSON" "$DEALS_CODE" <<'PY'
import json, sys
out, stamp, prev, deployed, backup, session, deals_code = sys.argv[1:]
with open(out, "w", encoding="utf-8") as fh:
    json.dump({
        "timestamp_utc": stamp,
        "previous_commit": prev,
        "deployed_commit": deployed,
        "backup_path": backup,
        "unsigned_session": json.loads(session),
        "unsigned_deals_status": int(deals_code),
    }, fh, indent=2)
    fh.write("\n")
PY

# Prune older pre-release backups beyond KEEP_RELEASES (keep newest first).
if [[ "$KEEP_RELEASES" =~ ^[0-9]+$ ]] && (( KEEP_RELEASES > 0 )); then
  mapfile -t OLD_RELEASES < <(
    find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended \
      -regex ".*/[0-9]{8}-[0-9]{6}Z-before-[0-9a-f]+" | sort -r | tail -n +"$(( KEEP_RELEASES + 1 ))"
  )
  for old in "${OLD_RELEASES[@]}"; do
    rm -rf "$old"
    echo "Pruned old release backup: $old"
  done
fi

echo "RELEASE COMPLETE: $SHORT_PREV -> $SHORT_TARGET (receipt: $RECEIPT_DIR/release.json)"
