#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
cd "$(dirname "$0")"
[[ $EUID == 0 ]] || { echo "Run the installer as root." >&2; exit 1; }
id mirror >/dev/null
getent group mirror >/dev/null
if [[ ! -d /srv/mirror/chimera || $(realpath -e /srv/mirror/chimera) != /srv/mirror/chimera || $(stat -c %U /srv/mirror/chimera) != mirror ]]; then
  echo "Check the /srv/mirror/chimera mount and owner (mirror)." >&2
  exit 1
fi
install -d -m 755 /opt/chimera-mirror
install -d -o mirror -g mirror -m 750 /var/{lib,log}/chimera-mirror
install -m 755 mirror.sh /opt/chimera-mirror/
if [[ ! -e /opt/chimera-mirror/mirror.conf ]]; then
  install -m 640 -g mirror mirror.conf.example /opt/chimera-mirror/mirror.conf
fi
install -m 644 chimera-mirror.{service,timer} /etc/systemd/system/
systemd-analyze verify --man=no /etc/systemd/system/chimera-mirror.{service,timer}
systemctl daemon-reload
cd /
runuser -u mirror -- env DRY_RUN=true /opt/chimera-mirror/mirror.sh
