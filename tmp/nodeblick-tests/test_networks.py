"""Network breakdown: real counter deltas, privacy, history migration and API."""
import json
import math
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodeblick"))
from dashboard import Handler, State
from extra import ExtraStats, NetworkTraffic
from historydb import HistoryDB, NETWORK_METRICS

def peer(pid, network, inbound=True, sent=100, received=200, ping=15, conntime=100):
    return {
        "id": pid, "network": network, "inbound": inbound, "sent": sent,
        "received": received, "ping_ms": ping, "conntime": conntime
    }

now = int(time.time()) - 120
traffic = NetworkTraffic()
old = [
    peer(1, "ipv4", ping=10), peer(2, "ipv4", False, ping=30),
    peer(3, "ipv6", ping=80), peer(4, "onion", ping=250),
    peer(9, "cjdns")
]
first, summary = traffic.update(now, old)
assert summary["ipv4"]["peers"] == 2 and summary["ipv4"]["inbound"] == 1
assert summary["ipv4"]["outbound"] == 1 and summary["ipv4"]["ping_ms"] == 20
assert first["net_ipv4_up_mbps"] is None
assert first["net_ipv4_median_ping_ms"] == 20
assert first["net_i2p_median_ping_ms"] is None
# A single extremely slow peer must not dominate the new median series.
outliers = NetworkTraffic()
point, stats = outliers.update(now, [
    peer(11, "ipv4", ping=20), peer(12, "ipv4", ping=30),
    peer(13, "ipv4", ping=10000), peer(14, "ipv4", ping=None)
])
assert stats["ipv4"]["median_ping_ms"] == 30
assert stats["ipv4"]["ping_ms"] == 3350
assert stats["ipv4"]["ping_count"] == 3
assert point["net_ipv4_median_ping_ms"] == 30
assert point["net_ipv4_ping_ms"] == 3350
assert first["net_i2p_peers"] == 0 and first["net_i2p_ping_ms"] is None
assert first["net_i2p_up_mbps"] is None
assert sum(first[f"net_{n}_peers"] for n in ("ipv4","ipv6","onion","i2p")) == 4

new = [
    peer(1, "ipv4", sent=1_500_100, received=3_000_200, ping=20),
    peer(5, "ipv4", False, sent=99_000_000, received=99_000_000, ping=40),
    peer(3, "ipv6", sent=100, received=200, ping=90),
    peer(4, "onion", sent=750_100, received=1_500_200, ping=300)
]
second, summary = traffic.update(now+15, new)
assert summary["ipv4"]["matched"] == 1 and not summary["ipv4"]["complete"]
assert math.isclose(second["net_ipv4_up_mbps"], .8)
assert math.isclose(second["net_ipv4_down_mbps"], 1.6)
assert second["net_ipv4_ping_ms"] == 30
assert summary["ipv6"]["complete"] and second["net_ipv6_up_mbps"] == 0
assert math.isclose(second["net_onion_down_mbps"], .8)
assert summary["i2p"]["complete"] and second["net_i2p_down_mbps"] == 0
assert second["net_i2p_ping_ms"] is None

# Same ID, different connection time, reset, and direction/network changes:
# none of them may yield fabricated bursts or zeros.
third, summary = traffic.update(now+30, [
    peer(1, "ipv4", sent=1, received=1),
    peer(5, "ipv4", sent=1_000_000, received=1_000_000, conntime=101),
    peer(3, "onion"), peer(8, "i2p", sent=7_000_000, received=13_000_000)
])
assert third["net_ipv4_up_mbps"] is None
assert third["net_ipv6_down_mbps"] is None
assert third["net_onion_up_mbps"] is None
assert third["net_i2p_up_mbps"] is None and third["net_i2p_peers"] == 1
later, summary = traffic.update(now+100, [])
assert later["net_ipv4_peers"] == 0 and later["net_ipv4_up_mbps"] is None

with tempfile.TemporaryDirectory(dir="nodeblick-tests") as directory:
    path = Path(directory) / "old.sqlite3"
    # Migration: the old history remains unchanged, and no new values are invented.
    with sqlite3.connect(path) as old_db:
        old_db.execute("CREATE TABLE samples (ts INTEGER PRIMARY KEY, transactions REAL)")
        old_db.execute("INSERT INTO samples VALUES (?,?)", (now-60, 321))
        # The previous release already has per-network mean data but no medians.
        old_columns = [key for key in NETWORK_METRICS if not key.endswith("_median_ping_ms")]
        old_db.execute("CREATE TABLE network_samples (ts INTEGER PRIMARY KEY, " +
                       ", ".join(f"{key} REAL" for key in old_columns) + ")")
        old_db.execute("INSERT INTO network_samples (ts,net_ipv4_ping_ms) VALUES (?,?)", (now-60, 1213))
    db = HistoryDB(path)
    assert db.query("1h", "net_ipv4_ping_ms")["points"] == [{"ts": now-60, "value": 1213.0}]
    assert db.query("1h", "net_ipv4_median_ping_ms")["points"] == []
    assert db.available and db.query("1h", "transactions")["points"][0]["value"] == 321
    assert not db.query("1h", "net_ipv4_peers")["points"]
    for point in (first, second, third, later):
        db.write_network(point)
    assert db.query("1h", "net_ipv4_median_ping_ms")["points"][0]["value"] == 20
    assert db.query("1h", "net_ipv4_ping_ms")["points"][0]["value"] == 1213
    assert [(p["ts"], p["value"]) for p in db.query("1h", "net_ipv4_peers")["points"]] == [
        (now, 2), (now+15, 2), (now+30, 2), (now+100, 0)
    ]
    assert db.query("1h", "net_ipv4_peers")["points"][-1]["gap"]
    assert db.query("1h", "net_i2p_down_mbps")["points"] == [{"ts": now+15, "value": 0.0}]
    assert db.query("1h", "net_i2p_ping_ms")["raw_count"] == 1
    batch = db.network_history("1h", session=now+15)
    assert set(batch["series"]) == set(NETWORK_METRICS)
    for metric in NETWORK_METRICS:
        assert batch["series"][metric]["points"] == db.query("1h", metric, session=now+15)["points"]
    with patch("historydb.MAX_RAW_POINTS", 2), patch("historydb.OVERVIEW_BUCKETS", 1):
        wide = db.network_history("1h", session=now+15)
        assert wide["series"]["net_ipv4_peers"]["overview"]
        assert wide["series"]["net_ipv4_peers"]["points"][-1]["value"] == 0

    # End-to-end collection uses actual peer poll times and never stores IPs.
    detail = {
        "_message_counters": {}, "peers": old, "versions": [], "median_ping_ms": 20,
        "average_age_min": 1
    }
    extras = ExtraStats(None, db)
    extras.update_core(1, False, True)
    with patch("extra.peer_stats", return_value=detail):
        with patch("extra.time.time", return_value=now+105):
            extras.poll("peer")
    assert extras.response()["peer"]["data"]["network_summary"]["onion"]["peers"] == 1
    assert extras.network_history()[0]["ts"] == now+105
    assert all(k == "ts" or k in NETWORK_METRICS for k in extras.network_history()[0])
    state = State(None, database=db, extra=extras)
    assert state.response()["network_history"][0]["net_ipv4_peers"] == 2

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.state = state
    server.index = b""
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        payload = json.load(urlopen(base+"/api/network-history?range=1h&smooth=0"))
        assert payload["series"]["net_ipv4_peers"]["points"][-1]["value"] == 2
        detail = json.load(urlopen(base+"/api/history?range=1h&metric=net_i2p_peers"))
        assert detail["points"][-1]["value"] == 0
        for query in ("range=invalid", "smooth=1"):
            try:
                urlopen(base+"/api/network-history?"+query)
            except HTTPError as err:
                assert err.code == 400
            else:
                raise AssertionError("Invalid selection accepted")
    finally:
        server.shutdown()
        server.server_close()
    assert HistoryDB(path).query("1h", "transactions")["points"][0]["value"] == 321

    # The additional table competes for the same hard page budget as old data.
    small = Path(directory) / "limited.sqlite3"
    capped = HistoryDB(small, cap_bytes=96*1024)
    for i in range(400):
        ts = now-500+i
        capped.write({"ts": ts, "transactions": i})
        capped.write_network({"ts": ts, **{key: i+.123 for key in NETWORK_METRICS}})
    assert small.stat().st_size <= 96*1024 and capped.error is None
    assert capped.query("1h", "net_onion_peers")["points"][-1]["value"] == 399.123

print("PASS: IPv4/IPv6/Tor/I2P counts, mean and median ping, matched byte rates, missing/reset counters, real timestamps, zero vs unknown, migration, batch and individual API, shared DB limit.")
