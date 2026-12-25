#!/usr/bin/env python3
"""Read-only Bitcoin Core dashboard for a trusted private network."""
import base64
import collections
import hashlib
import http.client
import json
import logging
import math
import os
import re
import socket
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlsplit, parse_qs

from extra import ExtraStats, RPCError, load_json, number, peer_relay_summary, read_limited
from historydb import (
    BLOCK_RANGES, INTERVAL, METRICS, NETWORK_TYPES, RANGES, SMOOTHINGS,
    HistoryDB, history_window,
)

TARGETS = (2, 6, 12)
METHODS = ("getblockchaininfo", "getmempoolinfo", "getnetworkinfo", "getnettotals")
POLL = INTERVAL
DB_PATH = "/var/lib/nodeblick/history.sqlite3"
PRICE_INTERVAL = 60
MAX_RPC_RESPONSE = 2_000_000
MAX_PRICE_RESPONSE = 65_536
HTTP_TIMEOUT = 10
MAX_HTTP_WORKERS = 16
MAX_HISTORY_WORKERS = 8
MAX_NETWORK_HISTORY_WORKERS = 2
MAX_REQUEST_TARGET = 2048
MAX_QUERY_FIELDS = 8
STATUS_STALE_AFTER = 3 * POLL
PRICE_URL = "https://api.kraken.com/0/public/Ticker?pair=XBTEUR"
LOG = logging.getLogger("nodeblick")


def utc():
    return datetime.now(timezone.utc).isoformat()


def fee_rate(value):
    """Bitcoin Core returns BTC/kvB; UI displays sat/vB."""
    value = number(value)
    rate = number(value * 100_000) if value is not None and value >= 0 else None
    return round(rate, 4) if rate is not None else None


def rpc_text(value, limit=128):
    return value[:limit] if isinstance(value, str) else None


def rpc_flag(value, default=None):
    return value if isinstance(value, bool) else default


def rpc_services(value):
    if not isinstance(value, list):
        return None
    return [flag[:48] for flag in value[:32] if isinstance(flag, str)]


def upload_target(value):
    if not isinstance(value, dict):
        return None
    return {
        **{key: number(value.get(key)) for key in (
            "timeframe", "target", "bytes_left_in_cycle", "time_left_in_cycle"
        )},
        **{key: rpc_flag(value.get(key)) for key in (
            "target_reached", "serve_historical_blocks"
        )},
    }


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
                data = load_json(read_limited(response, MAX_PRICE_RESPONSE))
            if data.get("error") or len(data["result"]) != 1:
                raise ValueError("Invalid ticker")
            price = float(next(iter(data["result"].values()))["c"][0])
            if not math.isfinite(price) or price <= 0:
                raise ValueError("Invalid price")
        except (
            RPCError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            OverflowError,
            RecursionError,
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
                raise RPCError(messages.get(response.status, f"RPC HTTP {response.status}"))
            result = load_json(read_limited(response, MAX_RPC_RESPONSE))
        finally:
            conn.close()
        if not isinstance(result, list):
            raise RPCError("Unerwartete RPC-Antwort")
        expected = {request["id"] for request in requests}
        replies = {}
        for item in result:
            if not isinstance(item, dict):
                raise RPCError("Ungültige RPC-Antwort")
            identifier = item.get("id")
            if not isinstance(identifier, str) or identifier not in expected or identifier in replies:
                raise RPCError("Ungültige RPC-Antwort-ID")
            replies[identifier] = item

        def take(method, required=True):
            item = replies.get(method, {})
            if item.get("error") or not isinstance(item.get("result"), dict):
                if required:
                    raise RPCError(f"RPC-Methode {method} nicht verfügbar")
                return {}
            return item["result"]

        chain, pool, net, traffic = (take(method) for method in METHODS)
        fees = []
        for target in TARGETS:
            item = take(f"fee{target}", required=False)
            fees.append({
                "target": target,
                "actual_target": number(item.get("blocks")),
                "rate": fee_rate(item.get("feerate"))
            })
        networks = net.get("networks")
        if not isinstance(networks, list):
            networks = []
        return {
            "time": utc(),
            "fees": fees,
            "chain": {
                "height": number(chain.get("blocks")),
                "headers": number(chain.get("headers")),
                "syncing": rpc_flag(chain.get("initialblockdownload"), default=True),
                "progress": number(chain.get("verificationprogress")),
                "pruned": rpc_flag(chain.get("pruned")),
                "pruneheight": number(chain.get("pruneheight")),
                "disk_bytes": number(chain.get("size_on_disk")),
                "network": rpc_text(chain.get("chain"), 32),
                "block_time": number(chain.get("time")),
                "difficulty": number(chain.get("difficulty")),
                "prune_target": number(chain.get("prune_target_size")),
                "automatic_pruning": rpc_flag(chain.get("automatic_pruning"))
            },
            "mempool": {
                "transactions": number(pool.get("size")),
                "virtual_bytes": number(pool.get("bytes")),
                "memory": number(pool.get("usage")),
                "capacity": number(pool.get("maxmempool")),
                "total_fees_btc": number(pool.get("total_fee")),
                "minimum": fee_rate(pool.get("mempoolminfee")),
                "relay": fee_rate(pool.get("minrelaytxfee")),
                "incremental": fee_rate(pool.get("incrementalrelayfee"))
            },
            "network": {
                "connections": number(net.get("connections")),
                "inbound": number(net.get("connections_in")),
                "outbound": number(net.get("connections_out")),
                "version": rpc_text(net.get("subversion")),
                "protocol_version": number(net.get("protocolversion")),
                "local_services": rpc_services(net.get("localservicesnames")),
                "local_relay": rpc_flag(net.get("localrelay")),
                "network_active": rpc_flag(net.get("networkactive")),
                "reachable_networks": {
                    item["name"]: {
                        "reachable": rpc_flag(item.get("reachable")),
                        "limited": rpc_flag(item.get("limited"))
                    }
                    for item in networks
                    if isinstance(item, dict) and item.get("name") in NETWORK_TYPES
                },
                "sent": number(traffic.get("totalbytessent")),
                "received": number(traffic.get("totalbytesrecv")),
                "traffic_time": number(traffic.get("timemillis")),
                "uploadtarget": upload_target(traffic.get("uploadtarget"))
            },
        }


def divide(value, denominator, scale=1):
    a, b = number(value), number(denominator)
    return number(a / b * scale) if a is not None and b is not None and b > 0 else None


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
        self.last_success = None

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
                    net["up_mbps"] = number((sent - old_sent) * 8 / dt / 1e6)
                    net["down_mbps"] = number((received - old_received) * 8 / dt / 1e6)
        self.last_traffic = (now, clock, sent, received)

    def poll(self):
        try:
            data = self.core.snapshot()
            self.rates(data)
            if self.extra:
                self.extra.update_core(data["mempool"]["transactions"], data["chain"]["syncing"], True)
            extra = self.extra.response() if self.extra else {}
            timestamp = int(time.time())
            point = aggregate(data, self.price.response(), extra, timestamp)
        except (
            RPCError, OSError, ValueError, RuntimeError, TypeError, KeyError,
            AttributeError, OverflowError, http.client.HTTPException
        ) as err:
            # Do not log response content or RPC credentials.
            LOG.warning("RPC-Abfrage fehlgeschlagen: %s", type(err).__name__)
            message = str(err) if isinstance(err, RPCError) else "Keine Verbindung zur Bitcoin-Node."
            with self.lock:
                self.error = message
                self.last_traffic = None
            if self.extra:
                self.extra.update_core(None, True, False)
            return
        with self.lock:
            self.latest, self.error, self.last_success = data, None, time.monotonic()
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

    def _connection_error(self):
        """Must be called while holding self.lock."""
        if self.error is not None:
            return self.error
        if self.last_success is None or time.monotonic() - self.last_success > STATUS_STALE_AFTER:
            return "Bitcoin-Messwerte sind veraltet."
        return None

    def connected(self):
        with self.lock:
            return self._connection_error() is None

    def response(self):
        with self.lock:
            error = self._connection_error()
            result = {
                "connected": error is None,
                "error": error,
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


def content_security_policy(html=None):
    """Authorize only the JavaScript shipped with our static page."""
    hashes = []
    if html is not None:
        # HTML parsers normalize CRLF before applying a CSP script hash.
        html = html.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        for script in re.findall(rb"<script>(.*?)</script>", html, re.DOTALL):
            digest = base64.b64encode(hashlib.sha256(script).digest()).decode("ascii")
            hashes.append(f"'sha256-{digest}'")
    scripts = " ".join(hashes) if hashes else "'none'"
    return (
        f"default-src 'none'; script-src {scripts}; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'none'"
    )


def parse_query(query, allowed):
    """Reject ambiguous, oversized or unknown API arguments once, in one place."""
    values = parse_qs(
        query, keep_blank_values=True, strict_parsing=True,
        max_num_fields=MAX_QUERY_FIELDS,
    )
    if any(key not in allowed or len(items) != 1 or not items[0] for key, items in values.items()):
        raise ValueError("Invalid query")
    return {key: items[0] for key, items in values.items()}


def integer_parameter(params, key, default=None):
    if key not in params:
        return default
    value = int(params[key])
    if not -(2**63) <= value < 2**63:
        raise ValueError("Integer parameter out of range")
    return value


class DashboardServer(ThreadingHTTPServer):
    """Bound resource use without changing the existing read-only endpoints."""

    request_queue_size = 32

    def __init__(self, address, handler, *, allowed_hosts=(), max_workers=MAX_HTTP_WORKERS):
        super().__init__(address, handler)
        self.allowed_hosts = tuple(allowed_hosts)
        self.workers = threading.BoundedSemaphore(max_workers)
        self.history_workers = threading.BoundedSemaphore(MAX_HISTORY_WORKERS)
        self.network_history_workers = threading.BoundedSemaphore(MAX_NETWORK_HISTORY_WORKERS)

    def process_request(self, request, client_address):
        if not self.workers.acquire(blocking=False):
            # Reject overload without starting another thread or blocking accept.
            try:
                request.settimeout(0.1)
                request.sendall(
                    b"HTTP/1.0 503 Service Unavailable\r\n"
                    b"Connection: close\r\nContent-Length: 0\r\n\r\n"
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except (OSError, RuntimeError):
            self.workers.release()
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.workers.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "Nodeblick"
    sys_version = ""

    def setup(self):
        # Bound idle reads (including headers) and writes to stalled clients.
        self.request.settimeout(HTTP_TIMEOUT)
        super().setup()

    def version_string(self):
        return self.server_version

    def send_content(self, data, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            content_security_policy(data if mime.startswith("text/html") else None),
        )
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, payload, status=200):
        try:
            data = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
        except (TypeError, ValueError, OverflowError, RecursionError):
            LOG.warning("API-Antwort konnte nicht serialisiert werden.")
            data, status = b'{"error":"Daten momentan nicht verfuegbar"}', 500
        self.send_content(data, "application/json", status)

    def valid_host(self):
        """Reject foreign DNS names used for browser DNS-rebinding attacks."""
        headers = self.headers.get_all("Host") or []
        if not headers and self.request_version == "HTTP/1.0":
            # Old command-line HTTP/1.0 clients may omit Host; browsers send it.
            return True
        if len(headers) != 1:
            return False
        address, port = self.connection.getsockname()[:2]
        names = {address, *getattr(self.server, "allowed_hosts", ())}
        if address.startswith("127."):
            names.add("localhost")
        host = headers[0].lower()
        return any(host in (name.lower(), f"{name.lower()}:{port}") for name in names)

    def do_GET(self):
        acquired = []
        try:
            if len(self.path) > MAX_REQUEST_TARGET:
                self.send_json({"error": "Anfrage zu lang"}, 414)
                return
            if not self.valid_host():
                self.send_json({"error": "Host nicht erlaubt"}, 403)
                return
            try:
                parsed = urlsplit(self.path)
                if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
                    raise ValueError("Invalid request target")
            except ValueError:
                self.send_json({"error": "Ungueltige Anfrage"}, 400)
                return

            api = parsed.path.startswith("/api/") or parsed.path == "/health"
            if api and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
                self.send_json({"error": "Fremder Browser-Ursprung nicht erlaubt"}, 403)
                return

            # A normal tab can load its charts concurrently; only excess
            # expensive history requests are refused, leaving live status free.
            if parsed.path in ("/api/resources", "/api/blocks", "/api/history", "/api/network-history"):
                names = ["history_workers"]
                if parsed.path == "/api/network-history":
                    names.append("network_history_workers")
                for name in names:
                    slot = getattr(self.server, name, None)
                    if slot is not None:
                        if not slot.acquire(blocking=False):
                            self.send_json({"error": "Historie ausgelastet; erneut versuchen"}, 503)
                            return
                        acquired.append(slot)
            self.dispatch_get(parsed)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            # A browser closing a tab is not an application failure.
            pass
        finally:
            for slot in reversed(acquired):
                slot.release()

    def dispatch_get(self, parsed):
        path = parsed.path
        state = self.server.state
        db = state.database
        if path == "/":
            self.send_content(self.server.index, "text/html; charset=utf-8")
        elif path == "/api/status":
            self.send_json(state.response())
        elif path == "/api/resources":
            self.send_json(db.resources() if db else {"error": "Historie nicht eingerichtet."})
        elif path == "/health":
            ok = state.connected()
            self.send_json({"ok": ok}, 200 if ok else 503)
        elif path in ("/api/history", "/api/network-history", "/api/blocks"):
            try:
                payload = self.history_payload(parsed, state)
            except (ValueError, KeyError, OverflowError):
                self.send_json({"error": "Ungueltige Auswahl"}, 400)
            else:
                self.send_json(payload)
        else:
            self.send_content(b"Not found", "text/plain; charset=utf-8", 404)

    @staticmethod
    def history_payload(parsed, state):
        allowed = {"range", "smooth", "session"}
        if parsed.path == "/api/history":
            allowed.update(("metric", "start", "end"))
        params = parse_query(parsed.query, allowed)
        period = params.get("range", "24h")
        smooth = integer_parameter(params, "smooth", 0)
        session = integer_parameter(params, "session")
        ranges = BLOCK_RANGES if parsed.path == "/api/blocks" else RANGES
        if period not in ranges or smooth not in SMOOTHINGS:
            raise ValueError("Invalid history query")
        db = state.database
        if parsed.path == "/api/blocks":
            return db.blocks(period, smooth, session) if db else {"error": "Historie nicht eingerichtet."}
        if parsed.path == "/api/network-history":
            return db.network_history(period, smooth, session) if db else {
                "error": "Historie nicht eingerichtet.", "series": {}
            }
        metric = params.get("metric", "transactions")
        if metric not in METRICS:
            raise ValueError("Invalid history metric")
        return state.historical(
            period, metric,
            start=integer_parameter(params, "start"),
            end=integer_parameter(params, "end"),
            smooth=smooth, session=session,
        )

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
    # Direct IP access and the local hostname work without a configuration
    # change. Explicit aliases support installations using a private DNS name.
    aliases = [alias.strip() for alias in os.environ.get("WEB_ALLOWED_HOSTS", "").split(",") if alias.strip()]
    if any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", alias) for alias in aliases):
        raise SystemExit("WEB_ALLOWED_HOSTS: nur explizite Hostnamen ohne Port oder Wildcard")
    server = DashboardServer(
        address, Handler,
        allowed_hosts=(address[0], socket.gethostname(), *aliases),
    )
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
