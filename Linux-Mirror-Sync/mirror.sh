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
MAX_NET_DELETE=${MAX_NET_DELETE:-1000}
MAX_SIZE_LOSS_PERCENT=${MAX_SIZE_LOSS_PERCENT:-10}
[[ $MAX_NET_DELETE =~ ^(0|[1-9][0-9]{0,7})$ ]] || die 'Invalid net deletion limit'
[[ $MAX_SIZE_LOSS_PERCENT =~ ^(0|[1-9][0-9]?)$ ]] || die 'Invalid size loss limit'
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
# Require exactly one valid count. LC_ALL=C keeps rsync labels stable.
stat_value() {
    awk -v label="$1:" '
        index($0, label) == 1 {
            n++
            sub(/^[^:]+:[[:space:]]*/, "")
            value = $1
            gsub(/,/, "", value)
        }
        END {
            if (n != 1 || value !~ /^(0|[1-9][0-9]*)$/ || length(value) > 16) exit 1
            print value
        }
    ' "$2" || die "Missing or invalid $1 in $2"
}

# Use a dedicated success marker. transfer.stats may contain a failed attempt.
# On first upgrade, sum local logical file lengths, including each hardlink path.
if [[ -e last_success.bytes ]]; then
    baseline=$(cat last_success.bytes)
else
    baseline=$(find "$MIRROR_DIR" -type f -printf '%s\n' |
        awk '{ total += $1 } END { printf "%.0f\n", total }')
fi
[[ $baseline =~ ^(0|[1-9][0-9]{0,15})$ ]] || die 'Invalid size baseline'
minimum=$(( (baseline * (100 - MAX_SIZE_LOSS_PERCENT) + 99) / 100 ))

check_stats() {
    local created net
    created=$(stat_value 'Number of created files' "$1")
    deleted=$(stat_value 'Number of deleted files' "$1")
    bytes=$(stat_value 'Total file size' "$1")
    net=$(( deleted - created ))

    echo "$1: created=$created deleted=$deleted net_loss=$net"
    echo "Bytes: source=$bytes baseline=$baseline minimum=$minimum"
    (( bytes > 0 )) || die 'Empty repository'
    (( deleted <= MAX_DELETE )) || die "Refusing $deleted deletions (limit $MAX_DELETE)"
    (( net <= MAX_NET_DELETE )) || die "Net loss $net exceeds $MAX_NET_DELETE"
    (( bytes >= minimum )) || die "Source size dropped by more than $MAX_SIZE_LOSS_PERCENT%"
}

rsync "${args[@]}" --dry-run "$SOURCE" "$MIRROR_DIR/" | tee plan.stats
check_stats plan.stats
if [[ $DRY_RUN == true ]]; then
    echo 'Dry run completed'
    exit 0
fi

# Never permit more deletions than the preview actually approved.
echo "Starting transfer (deletion cap: $deleted)"
rsync "${args[@]}" --max-delete="$deleted" "$SOURCE" "$MIRROR_DIR/" | tee transfer.stats
check_stats transfer.stats
for path in "${REQUIRED_PATHS[@]}"; do
  [[ -r "$MIRROR_DIR/$path" ]] || die "Missing or broken: $path"
done
find "$LOG_DIR" -maxdepth 1 -type f -name 'mirror_*.log' -mtime "+$LOG_DAYS" -delete
printf '%s\n' "$bytes" > last_success.bytes.tmp
mv -f last_success.bytes.tmp last_success.bytes
date -u +%FT%TZ > last_success.tmp
mv -f last_success.tmp last_success
echo "Sync successful after ${SECONDS}s. Log: $LOG_FILE"
