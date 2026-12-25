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

# Keine gleichzeitigen Updates und keine Schreibrechte für den Dienstbenutzer
# im Verzeichnis, aus dem Python später den Anwendungscode lädt.
if [[ -L $app || $(stat -c '%u' "$app") != 0 ]]; then
    echo "$app muss ein root-eigenes Verzeichnis sein. Keine Dateien geändert." >&2
    exit 1
fi
permissions=$(stat -c '%a' "$app")
if (( (8#$permissions & 022) != 0 )); then
    echo "$app darf nicht für Gruppe oder andere schreibbar sein. Keine Dateien geändert." >&2
    exit 1
fi
if [[ -L $app/.update.lock || ( -e $app/.update.lock && ! -f $app/.update.lock ) ]]; then
    echo "Ungültige Update-Sperrdatei. Keine Dateien geändert." >&2
    exit 1
fi
if ! command -v flock >/dev/null 2>&1; then
    echo "flock (util-linux) fehlt. Keine Dateien geändert." >&2
    exit 1
fi
exec 9>>"$app/.update.lock"
if ! flock -n 9; then
    echo "Ein anderes Nodeblick-Update läuft bereits. Keine Dateien geändert." >&2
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
rollback=0

restore() {
    local failed=0
    echo "Update fehlgeschlagen oder unterbrochen; bisherige App-Dateien werden wiederhergestellt." >&2
    for file in "${files[@]}"; do
        if [[ -f $backup/$file ]]; then
            cp -p "$backup/$file" "$app/" || failed=1
        else
            rm -f -- "$app/$file" || failed=1
        fi
    done
    if (( failed )); then
        echo "Wiederherstellung unvollständig. Sicherung: $backup" >&2
        return 1
    fi
    if ! systemctl restart nodeblick.service; then
        echo "Vorherige Dateien wiederhergestellt; Dienststart fehlgeschlagen. Sicherung: $backup" >&2
        return 1
    fi
}

cleanup() {
    local status=$?
    # Während des Rollbacks keinen zweiten Abbruch zulassen.
    trap - EXIT
    trap '' INT TERM HUP
    if (( rollback )); then
        restore || status=1
    fi
    rm -rf -- "$stage" || status=1
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Bisherige App-Dateien sichern, danach die neue Version vorbereiten.
for file in "${files[@]}"; do
    if [[ -f $app/$file ]]; then
        cp -p "$app/$file" "$backup/"
    fi
done
install -m 644 "${files[@]}" "$stage/"

# Erst jetzt die Anwendungsdateien austauschen.
rollback=1
for file in "${files[@]}"; do
    mv "$stage/$file" "$app/$file"
done

# Ausschließlich das Dashboard neu starten. Bei unmittelbarem Startfehler
# die bisherige App wiederherstellen.
if systemctl restart nodeblick.service && sleep 2 && systemctl is-active --quiet nodeblick.service; then
    rollback=0
    echo "Nodeblick aktualisiert. Sicherung der bisherigen App: $backup"
    echo "RPC-Zugangsdaten, bestehende Historie und Bitcoin-VM wurden nicht verändert."
else
    exit 1
fi
