#!/usr/bin/env python3
"""Read-only Bitcoin Core dashboard for a trusted private network."""
import base64
import collections
import http.client
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlsplit, parse_qs

from extra import ExtraStats, number, peer_relay_summary
from historydb import HistoryDB, METRICS, RANGES, BLOCK_RANGES, SMOOTHINGS, history_window, INTERVAL, NETWORK_TYPES

TARGETS = (2, 6, 12)
METHODS = ("getblockchaininfo", "getmempoolinfo", "getnetworkinfo", "getnettotals")
POLL = INTERVAL
DB_PATH = "/var/lib/nodeblick/history.sqlite3"
PRICE_INTERVAL = 60
PRICE_URL = "https://api.kraken.com/0/public/Ticker?pair=XBTEUR"
LOG = logging.getLogger("nodeblick")


def utc():
    return datetime.now(timezone.utc).isoformat()


def fee_rate(value):
    """Bitcoin Core returns BTC/kvB; UI displays sat/vB."""
    return round(float(value) * 100_000, 4) if value is not None else None


class PriceFeed:
    """Public BTC/EUR quote, refreshed independently of Bitcoin RPC."""
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.lock = threading.Lock()
        self.eur = None
        self.updated = None
        self.last_success = None
        self.failed = False

    def poll(self):
        if not self.enabled:
            return
        try:
            request = Request(
                PRICE_URL,
                headers={"Accept": "application/json", "User-Agent": "Nodeblick/1.2"}
            )
            with urlopen(request, timeout=5) as response:
                data = json.loads(response.read(65536))
            if data.get("error") or len(data["result"]) != 1:
                raise ValueError("Invalid ticker")
            price = float(next(iter(data["result"].values()))["c"][0])
            if not math.isfinite(price) or price <= 0:
                raise ValueError("Invalid price")
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            http.client.HTTPException
        ):
            with self.lock:
                if not self.failed:
                    LOG.warning("BTC/EUR-Kurs nicht erreichbar; Bitcoin-RPC bleibt unverändert.")
                self.failed = True
            return
        with self.lock:
            self.eur, self.updated, self.last_success = price, utc(), time.monotonic()
            self.failed = False

    def loop(self):
        while self.enabled:
            start = time.monotonic()
            self.poll()
            time.sleep(max(1, PRICE_INTERVAL - (time.monotonic() - start)))

    def response(self):
        with self.lock:
            stale = self.failed or self.last_success is None or time.monotonic() - self.last_success > 2 * PRICE_INTERVAL
            return {
                "enabled": self.enabled,
                "source": "Kraken",
                "eur": self.eur,
                "updated": self.updated,
                "stale": stale,
                "refresh_seconds": PRICE_INTERVAL
            }


class Core:
    def __init__(self, host, port, user, password):
        self.host = host
        self.port = port
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    def snapshot(self):
        requests = [
            {"jsonrpc": "2.0", "id": method, "method": method, "params": []}
            for method in METHODS
        ] + [
            {"jsonrpc": "2.0", "id": f"fee{target}", "method": "estimatesmartfee", "params": [target]}
            for target in TARGETS
        ]
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request("POST", "/", json.dumps(requests),
                {"Authorization": self.auth, "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                messages = {
                    401: "RPC-Anmeldung abgelehnt",
                    403: "RPC-Zugriff nicht erlaubt",
                    503: "Bitcoin Core ist noch nicht bereit"
                }
                raise RuntimeError(messages.get(response.status, f"RPC HTTP {response.status}"))
            result = json.loads(response.read(2_000_000))
        finally:
            conn.close()
        if not isinstance(result, list):
            raise RuntimeError("Unerwartete RPC-Antwort")
        replies = {item["id"]: item for item in result}
        def take(method):
            item = replies.get(method, {})
            if item.get("error") or not isinstance(item.get("result"), dict):
                raise RuntimeError(f"RPC-Methode {method} nicht verfügbar")
            return item["result"]
        chain, pool, net, traffic = [take(m) for m in METHODS]
        fees = []
        for target in TARGETS:
            item = replies.get(f"fee{target}", {}).get("result") or {}
            fees.append({
                "target": target,
                "actual_target": item.get("blocks"),
                "rate": fee_rate(item.get("feerate"))
            })
        return {
            "time": utc(),
            "fees": fees,
            "chain": {
                "height": chain.get("blocks"),
                "headers": chain.get("headers"),
                "syncing": chain.get("initialblockdownload", True),
                "progress": chain.get("verificationprogress"),
                "pruned": chain.get("pruned"),
                "pruneheight": chain.get("pruneheight"),
                "disk_bytes": chain.get("size_on_disk"),
                "network": chain.get("chain"),
                "block_time": chain.get("time"),
                "difficulty": chain.get("difficulty"),
                "prune_target": chain.get("prune_target_size"),
                "automatic_pruning": chain.get("automatic_pruning")
            },
            "mempool": {
                "transactions": pool.get("size"),
                "virtual_bytes": pool.get("bytes"),
                "memory": pool.get("usage"),
                "capacity": pool.get("maxmempool"),
                "total_fees_btc": pool.get("total_fee"),
                "minimum": fee_rate(pool.get("mempoolminfee")),
                "relay": fee_rate(pool.get("minrelaytxfee")),
                "incremental": fee_rate(pool.get("incrementalrelayfee"))
            },
            "network": {
                "connections": net.get("connections"),
                "inbound": net.get("connections_in"),
                "outbound": net.get("connections_out"),
                "version": net.get("subversion"),
                "protocol_version": net.get("protocolversion"),
                "local_services": net.get("localservicesnames"),
                "local_relay": net.get("localrelay"),
                "network_active": net.get("networkactive"),
                "reachable_networks": {
                    item["name"]: {
                        "reachable": item.get("reachable"),
                        "limited": item.get("limited")
                    }
                    for item in (net.get("networks") or [])
                    if isinstance(item, dict) and item.get("name") in NETWORK_TYPES
                },
                "sent": traffic.get("totalbytessent"),
                "received": traffic.get("totalbytesrecv"),
                "traffic_time": traffic.get("timemillis"),
                "uploadtarget": traffic.get("uploadtarget")
            },
        }


def divide(value, denominator, scale=1):
    a, b = number(value), number(denominator)
    return a / b * scale if a is not None and b is not None and b > 0 else None


def aggregate(data, market, extra, timestamp):
    """The same aggregate values power live charts and persistent samples."""
    pool, chain, net = data["mempool"], data["chain"], data["network"]
    histogram = extra.get("histogram", {})
    hist = histogram.get("data") if not histogram.get("stale", True) else None
    peer_info = extra.get("peer", {})
    peer = peer_info.get("data") if not peer_info.get("stale", True) else None
    avg_size = None if hist is None else hist.get("recent_avg_vb")
    if avg_size is None:
        avg_size = divide(pool["virtual_bytes"], pool["transactions"])
    result = {
        "ts": timestamp,
        "time": data["time"],
        "transactions": pool["transactions"],
        "vbytes": pool["virtual_bytes"],
        "memory_mb": divide(pool["memory"], 1e6),
        "min_fee": pool["minimum"],
        "relay_fee": pool["relay"],
        "average_fee": divide(pool["total_fees_btc"], pool["virtual_bytes"], 1e8),
        "fees_btc": pool["total_fees_btc"],
        "blocks_waiting": divide(pool["virtual_bytes"], 1e6),
        "avg_tx_vb": avg_size,
        "down_mbps": net.get("down_mbps"),
        "up_mbps": net.get("up_mbps"),
        "peers": net["connections"],
        "inbound": net["inbound"],
        "outbound": net["outbound"],
        "ping_ms": peer.get("median_ping_ms") if peer else None,
        "peer_age_min": peer.get("average_age_min") if peer else None,
        "difficulty": chain.get("difficulty"),
        "height": chain.get("height"),
        "prune_height": chain.get("pruneheight"),
        "verification_pct": divide(
            chain.get("progress"),
            1,
            100
        ),
        "mempool_pct": divide(
            pool["memory"],
            pool["capacity"],
            100
        ),
        "incremental_fee": pool.get("incremental"),
        "sent_gb": divide(net["sent"], 1e9),
        "received_gb": divide(net["received"], 1e9),
        "version_count": len(peer["versions"]) if peer else None,
        "chain_synced": int(not chain["syncing"]),
        "block_header_time": chain.get("block_time"),
        "block_age_min": max(0, (timestamp - chain["block_time"]) / 60) if number(chain.get("block_time")) is not None else None,
        "prune_gb": divide(chain["disk_bytes"], 1e9),
        "prune_target_gb": divide(chain.get("prune_target"), 1e9),
        "prune_utilization": divide(chain.get("disk_bytes"), chain.get("prune_target"), 100),
        "btc_eur": market.get("eur") if not market.get("stale", True) else None,
    }
    if peer is not None:
        relay = peer_relay_summary(peer["peers"], pool["relay"])
        for src, dst in (("low", "peer_filter_low"), ("high", "peer_filter_high"),
            ("none", "peer_filter_none"), ("off", "peer_relay_off"),
            ("unknown", "peer_filter_unknown"), ("relay_enabled", "peer_relay_on"),
            ("median_filter", "peer_filter_median")):
            result[dst] = relay[src]
    for f in data["fees"]:
        result["fee" + str(f["target"])] = f["rate"]
    for i, bucket in enumerate(hist["bins"] if hist else []):
        result["fee_bin" + str(i)] = divide(bucket["vbytes"], 1e6)
    return result


class State:
    def __init__(self, core, price=None, database=None, extra=None):
        self.core = core
        self.price = price if price is not None else PriceFeed(enabled=False)
        self.database = database
        self.extra = extra
        self.lock = threading.Lock()
        self.latest = None
        self.error = "Warte auf erste Abfrage."
        self.history = collections.deque(maxlen=3600 // POLL + 1)
        self.last_traffic = None

    def rates(self, data):
        net = data["network"]
        now = time.monotonic()
        # Prefer Core's clock for counter differences. Monotonic fallback for old versions.
        clock = number(net.get("traffic_time"))
        previous = self.last_traffic
        sent, received = number(net["sent"]), number(net["received"])
        net["up_mbps"] = net["down_mbps"] = None
        if previous is not None:
            old_now, old_clock, old_sent, old_received = previous
            dt = (clock - old_clock) / 1000 if clock is not None and old_clock is not None else now - old_now
            if dt > 0 and dt <= 120 and sent is not None and received is not None and old_sent is not None and old_received is not None:
                # A Core restart or counter reset must not generate a negative spike.
                if sent >= old_sent and received >= old_received:
                    net["up_mbps"] = (sent - old_sent) * 8 / dt / 1e6
                    net["down_mbps"] = (received - old_received) * 8 / dt / 1e6
        self.last_traffic = (now, clock, sent, received)

    def poll(self):
        try:
            data = self.core.snapshot()
        except (OSError, ValueError, RuntimeError, http.client.HTTPException, KeyError) as e:
            LOG.warning("RPC-Abfrage fehlgeschlagen: %s", type(e).__name__)
            message = str(e) if isinstance(e, RuntimeError) else "Keine Verbindung zur Bitcoin-Node."
            with self.lock:
                self.error = message
                self.last_traffic = None
            if self.extra:
                self.extra.update_core(None, True, False)
            return
        self.rates(data)
        if self.extra:
            self.extra.update_core(data["mempool"]["transactions"], data["chain"]["syncing"], True)
        extra = self.extra.response() if self.extra else {}
        timestamp = int(time.time())
        point = aggregate(data, self.price.response(), extra, timestamp)
        with self.lock:
            self.latest, self.error = data, None
            # Keep every successful scheduled poll, even if RPC latency varies.
            # Failed polls leave actual gaps rather than fabricated samples.
            self.history.append(point)
        if self.database:
            self.database.write(point)

    def loop(self):
        while True:
            start = time.monotonic()
            self.poll()
            time.sleep(max(1, POLL - (time.monotonic() - start)))

    def response(self):
        with self.lock:
            result = {
                "connected": self.error is None,
                "error": self.error,
                "snapshot": self.latest,
                "history": list(self.history),
                "refresh_seconds": POLL
            }
        result["market"] = self.price.response()
        result["extra"] = self.extra.response() if self.extra else {}
        result["network_history"] = self.extra.network_history() if self.extra else []
        peer_section = result["extra"].get("peer", {})
        peer = peer_section.get("data")
        pool = (result.get("snapshot") or {}).get("mempool") or {}
        result["peer_relay"] = peer_relay_summary(peer["peers"], pool.get("relay")) if peer is not None else None
        result["database"] = self.database.status() if self.database else {
            "available": False,
            "error": "Historie nicht eingerichtet."
        }
        return result

    def historical(self, period, metric, **kwargs):
        if self.database:
            return self.database.query(period, metric, **kwargs)
        now = int(time.time())
        start, end = history_window(period, now, kwargs.get("start"), kwargs.get("end"))
        return {
            "points": [],
            "resolution": kwargs.get("smooth", 0),
            "start": start,
            "end": end,
            "metric": metric,
            "period": period,
            "error": "Historie nicht eingerichtet.",
            "overview": False,
            "raw_count": 0,
            "smooth": kwargs.get("smooth", 0)
        }


class Handler(BaseHTTPRequestHandler):
    def send_content(self, data, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/":
            self.send_content(self.server.index, "text/html; charset=utf-8")
        elif path == "/api/status":
            self.send_content(
                json.dumps(self.server.state.response(), allow_nan=False).encode(),
                "application/json"
            )
        elif path == "/api/resources":
            db = self.server.state.database
            payload = db.resources() if db else {"error": "Historie nicht eingerichtet."}
            self.send_content(json.dumps(payload, allow_nan=False).encode(), "application/json")
        elif path == "/api/blocks":
            params = parse_qs(parsed.query)
            period = params.get("range", ["24h"])[0]
            try:
                smooth = int(params.get("smooth", ["0"])[0])
                session = int(params["session"][0]) if "session" in params else None
                if period not in BLOCK_RANGES or smooth not in SMOOTHINGS:
                    raise ValueError("Invalid block statistics query")
                db = self.server.state.database
                payload = db.blocks(
                    period,
                    smooth,
                    session
                ) if db else {"error": "Historie nicht eingerichtet."}
            except (ValueError, KeyError, OverflowError):
                self.send_content(b'{"error":"Ungueltige Auswahl"}', "application/json", 400)
            else:
                self.send_content(json.dumps(payload, allow_nan=False).encode(), "application/json")
        elif path == "/api/network-history":
            params = parse_qs(parsed.query)
            period = params.get("range", ["24h"])[0]
            try:
                smooth = int(params.get("smooth", ["0"])[0])
                session = int(params["session"][0]) if "session" in params else None
                if period not in RANGES or smooth not in SMOOTHINGS:
                    raise ValueError("Invalid network history query")
                db = self.server.state.database
                payload = db.network_history(period, smooth, session) if db else {
                    "error": "Historie nicht eingerichtet.", "series": {}
                }
            except (ValueError, KeyError, OverflowError):
                self.send_content(b'{"error":"Ungueltige Auswahl"}', "application/json", 400)
            else:
                self.send_content(json.dumps(payload, allow_nan=False, separators=(",", ":")).encode(), "application/json")
        elif path == "/api/history":
            params = parse_qs(parsed.query)
            period = params.get("range", ["24h"])[0]
            metric = params.get("metric", ["transactions"])[0]
            try:
                smooth = int(params.get("smooth", ["0"])[0])
                start = int(params["start"][0]) if "start" in params else None
                end = int(params["end"][0]) if "end" in params else None
                session = int(params["session"][0]) if "session" in params else None
                if period not in RANGES or metric not in METRICS or smooth not in SMOOTHINGS:
                    raise ValueError("Invalid history query")
                payload = self.server.state.historical(
                    period,
                    metric,
                    start=start,
                    end=end,
                    smooth=smooth,
                    session=session
                )
            except (ValueError, KeyError, OverflowError):
                self.send_content(b'{"error":"Ungueltige Auswahl"}', "application/json", 400)
            else:
                self.send_content(json.dumps(payload, allow_nan=False).encode(), "application/json")
        elif path == "/health":
            ok = self.server.state.response()["connected"]
            self.send_content(
                b'{"ok":true}' if ok else b'{"ok":false}',
                "application/json",
                200 if ok else 503
            )
        else:
            self.send_content(b"Not found", "text/plain", 404)

    def log_message(self, fmt, *args):
        return


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    core = Core(
        os.environ["CORE_HOST"],
        int(os.environ.get("CORE_PORT", "8332")),
        os.environ["CORE_USER"],
        os.environ["CORE_PASSWORD"],
    )
    price = PriceFeed(enabled=os.environ.get("PRICE_ENABLED", "1").lower() not in (
        "0",
        "false",
        "no",
        "off"
    ))
    database = HistoryDB(DB_PATH)
    extra = ExtraStats(core, database)
    state = State(core, price, database, extra)
    address = (
        os.environ.get("BIND_HOST", "127.0.0.1"),
        int(os.environ.get("WEB_PORT", "8080")),
    )
    server = ThreadingHTTPServer(address, Handler)
    server.index = (Path(__file__).parent / "index.html").read_bytes()
    server.state = state
    threading.Thread(target=state.loop, daemon=True).start()
    for key in ("peer", "histogram"):
        threading.Thread(target=extra.loop, args=(key,), daemon=True).start()
    if price.enabled:
        threading.Thread(target=price.loop, daemon=True).start()
    LOG.info("Nodeblick hört auf %s:%s", *server.server_address)
    server.serve_forever()


if __name__ == "__main__":
    main()
