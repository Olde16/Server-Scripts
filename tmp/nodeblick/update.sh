#!/bin/bash
# Upgrade only the installed dashboard. Never change RPC credentials or Bitcoin Core.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $EUID -ne 0 ]]; then
  echo "Als root im LXC ausführen: bash update.sh" >&2
  exit 2
fi
app=/opt/nodeblick
if [[ ! -f /etc/nodeblick.env || ! -f $app/dashboard.py || ! -f $app/index.html ]]; then
  echo "Bestehende Nodeblick-Installation nicht gefunden. Keine Dateien geändert." >&2
  exit 1
fi
# Validate Python without writing to the installation.
python3 -c 'from pathlib import Path; compile(Path("dashboard.py").read_bytes(), "dashboard.py", "exec")'
grep -q 'id="txsize"' index.html
backup=$(mktemp -d "$app/.backup.XXXXXXXX")
stage=$(mktemp -d "$app/.stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
cp -p "$app/dashboard.py" "$app/index.html" "$backup/"
install -m 644 dashboard.py index.html "$stage/"
if mv "$stage/dashboard.py" "$app/dashboard.py" &&
   mv "$stage/index.html" "$app/index.html" &&
   systemctl restart nodeblick.service &&
   sleep 2 &&
   systemctl is-active --quiet nodeblick.service; then
  echo "Nodeblick aktualisiert. Sicherung der bisherigen App: $backup"
  echo "RPC-Zugangsdaten und Bitcoin-VM wurden nicht verändert."
else
  echo "Update fehlgeschlagen; bisherige Anwendungsdateien werden wiederhergestellt." >&2
  cp -p "$backup/dashboard.py" "$backup/index.html" "$app/"
  systemctl restart nodeblick.service || true
  exit 1
fi
