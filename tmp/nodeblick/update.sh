#!/bin/bash
# Aktualisiert nur Nodeblick, niemals die Bitcoin-VM oder RPC-Zugangsdaten.
set -euo pipefail

cd "$(dirname "$0")"

if [[ $EUID -ne 0 ]]; then
    echo "Als root im LXC ausführen: bash update.sh" >&2
    exit 2
fi

app=/opt/nodeblick
files=(
    dashboard.py
    historydb.py
    extra.py
    index.html
)

# Eine vorhandene Installation überprüfen.
if [[ ! -f /etc/nodeblick.env || ! -f $app/dashboard.py || ! -f $app/index.html ]]; then
    echo "Bestehende Nodeblick-Installation nicht gefunden. Keine Dateien geändert." >&2
    exit 1
fi

# Syntax und den erwarteten HTML-Einstiegspunkt vor dem Update prüfen.
python3 - dashboard.py historydb.py extra.py <<'PY'
from pathlib import Path
import sys

for path in sys.argv[1:]:
    compile(Path(path).read_bytes(), path, "exec")
PY
grep -q 'id="chart"' index.html

# Datenverzeichnis sicherstellen. Die vorhandene SQLite-Datei bleibt erhalten.
install -d -o nodeblick -g nodeblick -m 750 /var/lib/nodeblick
backup=$(mktemp -d "$app/.backup.XXXXXXXX")
stage=$(mktemp -d "$app/.stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT

# Bisherige App-Dateien sichern, danach die neue Version vorbereiten.
for file in "${files[@]}"; do
    if [[ -f $app/$file ]]; then
        cp -p "$app/$file" "$backup/"
    fi
done
install -m 644 "${files[@]}" "$stage/"

restore() {
    echo "Update fehlgeschlagen; bisherige Anwendungsdateien werden wiederhergestellt." >&2
    for file in "${files[@]}"; do
        if [[ -f $backup/$file ]]; then
            cp -p "$backup/$file" "$app/"
        else
            rm -f -- "$app/$file"
        fi
    done
    systemctl restart nodeblick.service || true
}

# Erst jetzt die Anwendungsdateien austauschen.
for file in "${files[@]}"; do
    if ! mv "$stage/$file" "$app/$file"; then
        restore
        exit 1
    fi
done

# Ausschließlich das Dashboard neu starten. Bei unmittelbarem Startfehler
# die bisherige App wiederherstellen.
if systemctl restart nodeblick.service && sleep 2 && systemctl is-active --quiet nodeblick.service; then
    echo "Nodeblick aktualisiert. Sicherung der bisherigen App: $backup"
    echo "RPC-Zugangsdaten, bestehende Historie und Bitcoin-VM wurden nicht verändert."
else
    restore
    exit 1
fi
