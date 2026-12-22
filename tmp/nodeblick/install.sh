#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ $EUID -ne 0 || $# -ne 2 ]]; then
  echo "Aufruf als root: bash install.sh BITCOIN_VM_IP LXC_IP" >&2
  exit 2
fi
python3 - "$1" "$2" <<'PY'
import ipaddress, sys
ranges = [ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
try:
    addresses = [ipaddress.IPv4Address(x) for x in sys.argv[1:]]
    if addresses[0] == addresses[1] or not all(any(a in r for r in ranges) for a in addresses):
        raise ValueError()
except ValueError:
    sys.exit("Bitte zwei unterschiedliche private IPv4-Adressen angeben.")
PY
if [[ -e /etc/nodeblick.env ]]; then
  echo "/etc/nodeblick.env existiert bereits; Installation abgebrochen, damit keine Zugangsdaten überschrieben werden." >&2
  exit 1
fi
if ! id nodeblick >/dev/null 2>&1; then
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin nodeblick
fi
install -d -m 755 /opt/nodeblick
install -d -o nodeblick -g nodeblick -m 750 /var/lib/nodeblick
install -m 644 dashboard.py historydb.py extra.py index.html /opt/nodeblick/
install -m 644 nodeblick.service /etc/systemd/system/nodeblick.service
umask 077
python3 - "$1" "$2" <<'PY'
import hashlib, hmac, os, secrets, sys
from pathlib import Path
node, lxc = sys.argv[1:]
user = "nodeblick"
password = secrets.token_urlsafe(32)
salt = secrets.token_hex(16)
digest = hmac.new(salt.encode(), password.encode(), hashlib.sha256).hexdigest()
methods = "getblockchaininfo,getmempoolinfo,getnetworkinfo,getnettotals,estimatesmartfee,getpeerinfo,getrawmempool"
env = f"CORE_HOST={node}\nCORE_PORT=8332\nCORE_USER={user}\nCORE_PASSWORD={password}\nBIND_HOST={lxc}\nWEB_PORT=8080\n"
with open("/etc/nodeblick.env", "x") as f: f.write(env)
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
p = Path("/root/nodeblick-bitcoin.conf.txt")
p.write_text(conf)
p.chmod(0o600)
print("\nDiese Zeilen in die bestehende bitcoin.conf der Bitcoin-VM übernehmen (nicht ersetzen):\n")
print(conf)
print("Der Klartext des RPC-Passworts bleibt geschützt in /etc/nodeblick.env.")
print(f"Dashboard: http://{lxc}:8080")
PY
systemctl daemon-reload
systemctl enable --now nodeblick.service
echo "Dienst eingerichtet. Die Node-Verbindung wird automatisch wiederholt, bis Bitcoin Core erreichbar ist."
