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

TARGETS = (2, 6, 12)
METHODS = ("getblockchaininfo", "getmempoolinfo", "getnetworkinfo", "getnettotals")
POLL = 15
HISTORY_INTERVAL = 30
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
            request = Request(PRICE_URL, headers={"Accept": "application/json", "User-Agent": "Nodeblick/1.1"})
            with urlopen(request, timeout=5) as response:
                data = json.loads(response.read(65536))
            if data.get("error") or len(data["result"]) != 1:
                raise ValueError("Invalid ticker")
            price = float(next(iter(data["result"].values()))["c"][0])
            if not math.isfinite(price) or price <= 0:
                raise ValueError("Invalid price")
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, http.client.HTTPException):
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
            return {"enabled": self.enabled, "source": "Kraken", "eur": self.eur,
                    "updated": self.updated, "stale": stale, "refresh_seconds": PRICE_INTERVAL}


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
                messages = {401: "RPC-Anmeldung abgelehnt", 403: "RPC-Zugriff nicht erlaubt",
                            503: "Bitcoin Core ist noch nicht bereit"}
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
            fees.append({"target": target, "actual_target": item.get("blocks"),
                         "rate": fee_rate(item.get("feerate"))})
        return {
            "time": utc(), "fees": fees,
            "chain": {"height": chain.get("blocks"), "headers": chain.get("headers"),
                      "syncing": chain.get("initialblockdownload", True),
                      "progress": chain.get("verificationprogress"), "pruned": chain.get("pruned"),
                      "pruneheight": chain.get("pruneheight"), "disk_bytes": chain.get("size_on_disk"),
                      "network": chain.get("chain")},
            "mempool": {"transactions": pool.get("size"), "virtual_bytes": pool.get("bytes"),
                        "memory": pool.get("usage"), "capacity": pool.get("maxmempool"),
                        "total_fees_btc": pool.get("total_fee"),
                        "minimum": fee_rate(pool.get("mempoolminfee")),
                        "relay": fee_rate(pool.get("minrelaytxfee"))},
            "network": {"connections": net.get("connections"), "inbound": net.get("connections_in"),
                        "outbound": net.get("connections_out"), "version": net.get("subversion"),
                        "sent": traffic.get("totalbytessent"), "received": traffic.get("totalbytesrecv")},
        }


class State:
    def __init__(self, core, price=None):
        self.core = core
        self.price = price if price is not None else PriceFeed(enabled=False)
        self.lock = threading.Lock()
        self.latest = None
        self.error = "Warte auf erste Abfrage."
        self.history = collections.deque(maxlen=121)
        self.last_sample = 0

    def poll(self):
        try:
            data = self.core.snapshot()
        except (OSError, ValueError, RuntimeError, http.client.HTTPException, KeyError) as e:
            LOG.warning("RPC-Abfrage fehlgeschlagen: %s", type(e).__name__)
            message = str(e) if isinstance(e, RuntimeError) else "Keine Verbindung zur Bitcoin-Node."
            with self.lock:
                self.error = message
            return
        with self.lock:
            self.latest, self.error = data, None
            if time.monotonic() - self.last_sample >= HISTORY_INTERVAL or not self.history:
                pool = data["mempool"]
                self.history.append({"time": data["time"], "transactions": pool["transactions"],
                                     "vbytes": pool["virtual_bytes"], "minimum": pool["minimum"]})
                self.last_sample = time.monotonic()

    def loop(self):
        while True:
            start = time.monotonic()
            self.poll()
            time.sleep(max(1, POLL - (time.monotonic() - start)))

    def response(self):
        with self.lock:
            result = {"connected": self.error is None, "error": self.error,
                      "snapshot": self.latest, "history": list(self.history), "refresh_seconds": POLL}
        result["market"] = self.price.response()
        return result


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
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.send_content(self.server.index, "text/html; charset=utf-8")
        elif path == "/api/status":
            self.send_content(json.dumps(self.server.state.response(), allow_nan=False).encode(), "application/json")
        elif path == "/health":
            ok = self.server.state.response()["connected"]
            self.send_content(b'{"ok":true}' if ok else b'{"ok":false}', "application/json", 200 if ok else 503)
        else:
            self.send_content(b"Not found", "text/plain", 404)

    def log_message(self, fmt, *args):
        return


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    core = Core(os.environ["CORE_HOST"], int(os.environ.get("CORE_PORT", "8332")),
                os.environ["CORE_USER"], os.environ["CORE_PASSWORD"])
    price = PriceFeed(enabled=os.environ.get("PRICE_ENABLED", "1").lower() not in ("0", "false", "no", "off"))
    state = State(core, price)
    server = ThreadingHTTPServer((os.environ.get("BIND_HOST", "127.0.0.1"),
                                 int(os.environ.get("WEB_PORT", "8080"))), Handler)
    server.index = (Path(__file__).parent / "index.html").read_bytes()
    server.state = state
    threading.Thread(target=state.loop, daemon=True).start()
    if price.enabled:
        threading.Thread(target=price.loop, daemon=True).start()
    LOG.info("Nodeblick hört auf %s:%s", *server.server_address)
    server.serve_forever()


if __name__ == "__main__":
    main()
