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
files=(dashboard.py historydb.py extra.py index.html)
python3 -c 'from pathlib import Path; import sys; [compile(Path(p).read_bytes(), p, "exec") for p in sys.argv[1:]]' dashboard.py historydb.py extra.py
grep -q 'id="chart"' index.html
# Only create the history folder. Existing database and credentials stay intact.
install -d -o nodeblick -g nodeblick -m 750 /var/lib/nodeblick
backup=$(mktemp -d "$app/.backup.XXXXXXXX")
stage=$(mktemp -d "$app/.stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
for f in "${files[@]}"; do
  if [[ -f $app/$f ]]; then cp -p "$app/$f" "$backup/"; fi
done
install -m 644 "${files[@]}" "$stage/"
restore() {
  echo "Update fehlgeschlagen; bisherige Anwendungsdateien werden wiederhergestellt." >&2
  for f in "${files[@]}"; do
    if [[ -f $backup/$f ]]; then cp -p "$backup/$f" "$app/"; else rm -f -- "$app/$f"; fi
  done
  systemctl restart nodeblick.service || true
}
for f in "${files[@]}"; do
  if ! mv "$stage/$f" "$app/$f"; then restore; exit 1; fi
done
if systemctl restart nodeblick.service && sleep 2 && systemctl is-active --quiet nodeblick.service; then
  echo "Nodeblick aktualisiert. Sicherung der bisherigen App: $backup"
  echo "RPC-Zugangsdaten, bestehende Historie und Bitcoin-VM wurden nicht verändert."
else
  restore
  exit 1
fi
