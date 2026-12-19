#!/usr/bin/env bash
# Based on Olde16/Server-Scripts, Backups/backup.sh (C) 2026 Olde16
# Adapted 2026-12-20 for Chimera Linux repository synchronisation.
# SPDX-License-Identifier: GPL-3.0-or-later
set -Eeuo pipefail
export LC_ALL=C
umask 022
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${MIRROR_CONFIG:-$SCRIPT_DIR/mirror.conf}"
override=${DRY_RUN-}
die() { echo "ERROR: $*" >&2; exit 1; }
(( EUID != 0 )) || die 'Run as mirror, never as root.'
[[ -r "$CONFIG_FILE" ]] || die "Missing $CONFIG_FILE"
REQUIRED_PATHS=(apk/latest live/latest apk/keys/x86_64.rsa.pub)
source "$CONFIG_FILE"
DRY_RUN=${override:-${DRY_RUN:-false}}
[[ $DRY_RUN == true || $DRY_RUN == false ]] || die 'Invalid DRY_RUN'
[[ $MAX_DELETE =~ ^[1-9][0-9]{0,7}$ && $LOG_DAYS =~ ^[1-9][0-9]{0,3}$ ]] || die 'Invalid limits'
[[ $SOURCE =~ ^rsync://[^/[:space:]]+/[^[:space:]]+/$ ]] || die 'Unexpected source'
[[ $MIRROR_DIR =~ ^/srv/mirror/[a-zA-Z0-9._-]+$ && -d $MIRROR_DIR && -O $MIRROR_DIR && -w $MIRROR_DIR &&
   $(realpath -e -- "$MIRROR_DIR") == "$MIRROR_DIR" ]] || die 'Check mirror path, owner and mount'
for cmd in rsync flock tee date find awk; do command -v "$cmd" >/dev/null || die "Missing $cmd"; done
cd "$STATE_DIR"
exec 9>sync.lock
flock -n 9 || die 'Another sync is already running'
LOG_FILE="$LOG_DIR/mirror_$(date +%Y-%m-%d_%H-%M-%S)_$$.log"
touch "$LOG_FILE"
exec > >(tee -a "$LOG_FILE") 2>&1
finish() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 )); then
    echo "Sync failed (exit $rc). Check $LOG_FILE"
    if [[ -n ${FAILURE_HOOK:-} ]]; then
      "$FAILURE_HOOK" "$rc" "$LOG_FILE" || echo 'Notification failed'
    fi
  fi
  exit "$rc"
}
trap finish EXIT
echo "$(date -Is) $SOURCE -> $MIRROR_DIR  DRY_RUN=$DRY_RUN"
args=(-rltH --no-motd --safe-links --delay-updates --delete-delay --timeout=300 --contimeout=30 --stats)
# Count before applying. --max-delete alone can delete up to the limit before failing.
rsync "${args[@]}" --dry-run "$SOURCE" "$MIRROR_DIR/" | tee plan.stats
count=$(awk '/^Number of deleted files:/ {gsub(/,/,"",$5); print $5}' plan.stats)
[[ $count =~ ^[0-9]+$ ]] || die 'Missing delete count'
(( count <= MAX_DELETE )) || die "Refusing $count deletions (limit $MAX_DELETE)"
if [[ $DRY_RUN == true ]]; then echo 'Dry run completed'; exit 0; fi
echo 'Starting transfer'
rsync "${args[@]}" --max-delete="$MAX_DELETE" "$SOURCE" "$MIRROR_DIR/" | tee transfer.stats
for path in "${REQUIRED_PATHS[@]}"; do
  [[ -r "$MIRROR_DIR/$path" ]] || die "Missing or broken: $path"
done
find "$LOG_DIR" -maxdepth 1 -type f -name 'mirror_*.log' -mtime "+$LOG_DAYS" -delete
date -u +%FT%TZ > last_success.tmp
mv -f last_success.tmp last_success
echo "Sync successful after ${SECONDS}s. Log: $LOG_FILE"
