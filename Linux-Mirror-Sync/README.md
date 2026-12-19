# Linux Mirror Sync

Keep a local copy of a Linux repository up to date using rsync and systemd.
The installer targets Chimera Linux on Ubuntu 24.04 LTS. It reuses the files in
`/srv/mirror/chimera` and leaves Apache and firewall settings alone.
See [Chimera's mirror guide](https://chimera-linux.org/docs/apk/mirrors)
for the upstream and recommended schedule.

## Before installing

Run the following commands as root inside a systemd-based container or VM.
Wait for any manual rsync job to finish. Only jobs started by this script share its lock.

```bash
apt update
apt install -y git rsync util-linux
git clone --depth 1 https://github.com/Olde16/Server-Scripts.git
cd Server-Scripts/Linux-Mirror-Sync
```

For a new installation only, mount the intended storage first, then create
the dedicated account and directory if needed.

```bash
id mirror >/dev/null 2>&1 || useradd --system --user-group --home-dir /srv/mirror --shell /usr/sbin/nologin mirror
install -d -o mirror -g mirror -m 755 /srv/mirror/chimera
```

## Install and preview

**Everything in the destination must belong to this mirror.** Files missing
upstream can be deleted during a real sync. Verify the filesystem and inspect
the scripts before installing.

```bash
findmnt -T /srv/mirror/chimera
bash install.sh
```

Installation preserves an existing `/opt/chimera-mirror/mirror.conf`, verifies
the units and runs a preview as the mirror user. It does not start the timer.
Check the source, destination and `Number of deleted files` before proceeding.
To repeat the preview from any directory:

```bash
runuser -u mirror -- env DRY_RUN=true /opt/chimera-mirror/mirror.sh
```

## Start and monitor

```bash
systemctl start chimera-mirror.service && systemctl enable --now chimera-mirror.timer
systemctl list-timers chimera-mirror.timer
journalctl -u chimera-mirror.service -n 50 --no-pager
cat /var/lib/chimera-mirror/last_success
```

The first command waits for the transfer and enables hourly runs at minute 17
only after success. A missed run is caught up after boot. Use
`systemctl disable --now chimera-mirror.timer` to stop scheduling. An active
transfer will continue. Logs in `/var/log/chimera-mirror` are pruned on success
after roughly 14 days. The state directory contains the latest preview,
transfer statistics and the last successful UTC timestamp.

## Configuration and limits

- Keep the Bash configuration root-owned. The service runs as `mirror`.
  Optional `FAILURE_HOOK` is an executable path receiving the exit code and
  log path on errors after logging starts. No external alerts are sent by default.
- Each sync previews deletions. More than 1,000 stops the run by default.
  If upstream changes after the preview, rsync can still delete up to
  `MAX_DELETE` entries before failing. Inspect the upstream before raising this limit.
- Updates use delayed renames and deletions. They are not atomic snapshots.
  Failures can leave changed files. Readability checks on `REQUIRED_PATHS`
  do not verify package signatures. Use a trusted upstream and keep client
  signature verification enabled. The rsync transport is unauthenticated.
- To adapt the script to another rsync module, edit the source, required
  paths and dedicated destination under `/srv/mirror/`. Adapt the installer
  and service mount dependency too. Follow that project's sync policy.
- Keep logs, secrets and state outside the web root. Exclude temporary
  rsync files and `.~tmp~` from public access. Verify the published paths
  and symlinks before announcing a mirror.

Licensed under [GPL-3.0-or-later](../LICENSE).
