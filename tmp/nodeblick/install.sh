#!/bin/bash
# Erstinstallation in einem separaten, privaten LXC.
set -euo pipefail

cd "$(dirname "$0")"

if [[ $EUID -ne 0 || $# -ne 2 ]]; then
    echo "Aufruf als root: bash install.sh BITCOIN_VM_IP LXC_IP" >&2
    exit 2
fi

# Nur verschiedene private IPv4-Adressen erlauben. Die Bitcoin-VM wird
# durch dieses Skript nicht verändert.
python3 - "$1" "$2" <<'PY'
import ipaddress
import sys

private_ranges = [
    ipaddress.ip_network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
]
try:
    addresses = [ipaddress.IPv4Address(value) for value in sys.argv[1:]]
    if addresses[0] == addresses[1] or not all(
        any(address in network for network in private_ranges)
        for address in addresses
    ):
        raise ValueError()
except ValueError:
    sys.exit("Bitte zwei unterschiedliche private IPv4-Adressen angeben.")
PY

# Bestehende Zugangsdaten niemals überschreiben.
if [[ -e /etc/nodeblick.env ]]; then
    echo "/etc/nodeblick.env existiert bereits; Installation abgebrochen, damit keine Zugangsdaten überschrieben werden." >&2
    exit 1
fi

# Vor Änderungen prüfen, ob alle ausgelieferten Programmdateien lesbar sind.
python3 - dashboard.py historydb.py extra.py <<'PYCODE'
from pathlib import Path
import sys

for path in sys.argv[1:]:
    compile(Path(path).read_bytes(), path, "exec")
PYCODE
grep -q 'id="chart"' index.html
test -r nodeblick.service

# Eigener, nicht interaktiv anmeldbarer Dienstbenutzer.
if ! id nodeblick >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin nodeblick
fi

install -d -o root -g root -m 755 /opt/nodeblick
install -d -o nodeblick -g nodeblick -m 750 /var/lib/nodeblick
install -m 644 dashboard.py historydb.py extra.py index.html /opt/nodeblick/
install -m 644 nodeblick.service /etc/systemd/system/nodeblick.service

# Der Klartext bleibt im LXC; nur der RPC-Hash wird für die Bitcoin-VM erzeugt.
umask 077
python3 - "$1" "$2" <<'PY'
import hashlib
import hmac
import os
import secrets
import sys
import tempfile
from pathlib import Path

node, lxc = sys.argv[1:]
user = "nodeblick"
password = secrets.token_urlsafe(32)
salt = secrets.token_hex(16)
digest = hmac.new(
    salt.encode(), password.encode(), hashlib.sha256
).hexdigest()

methods = ",".join((
    "getblockchaininfo",
    "getmempoolinfo",
    "getnetworkinfo",
    "getnettotals",
    "estimatesmartfee",
    "getpeerinfo",
    "getrawmempool",
))

env = (
    f"CORE_HOST={node}\n"
    "CORE_PORT=8332\n"
    f"CORE_USER={user}\n"
    f"CORE_PASSWORD={password}\n"
    f"BIND_HOST={lxc}\n"
    "WEB_PORT=8080\n"
)
with open("/etc/nodeblick.env", "x") as file:
    file.write(env)
os.chmod("/etc/nodeblick.env", 0o600)

conf = f"""# In bitcoin.conf im Mainnet-Abschnitt ergänzen.
server=1
rpcbind=127.0.0.1
rpcbind={node}
rpcallowip={lxc}/32
rpcauth={user}:{salt}${digest}
rpcwhitelist={user}:{methods}
rpcwhitelistdefault=0
"""
config_example = Path("/root/nodeblick-bitcoin.conf.txt")
# Atomar ersetzen, statt einem eventuell vorhandenen Symlink zu folgen.
with tempfile.NamedTemporaryFile(
    mode="w", dir=config_example.parent, prefix=".nodeblick-conf-", delete=False
) as file:
    temporary = Path(file.name)
    try:
        file.write(conf)
        file.flush()
        os.replace(temporary, config_example)
    finally:
        temporary.unlink(missing_ok=True)

print("\nDiese Zeilen in die bestehende bitcoin.conf der Bitcoin-VM übernehmen (nicht ersetzen):\n")
print(conf)
print("Der Klartext des RPC-Passworts bleibt geschützt in /etc/nodeblick.env.")
print(f"Dashboard: http://{lxc}:8080")
PY

# Starten; der Dienst wartet selbstständig auf die RPC-Verbindung.
systemctl daemon-reload
systemctl enable --now nodeblick.service
echo "Dienst eingerichtet. Die Node-Verbindung wird automatisch wiederholt, bis Bitcoin Core erreichbar ist."
