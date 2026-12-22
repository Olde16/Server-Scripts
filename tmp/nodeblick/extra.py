"""Optional RPC statistics, calculated independently of the essential dashboard."""
import codecs
import heapq
import http.client
import json
import logging
import math
import statistics
import threading
import time
from datetime import datetime, timezone

LOG = logging.getLogger("nodeblick")
PEER_INTERVAL = 60
HISTOGRAM_INTERVAL = 180
HISTOGRAM_MAX_TXS = 150_000
HISTOGRAM_MAX_BYTES = 160 * 1024**2
BIN_LIMITS = (0.1, 0.5, 1, 2, 5, 10)
BIN_LABELS = ("< 0,1", "0,1–< 0,5", "0,5–< 1", "1–< 2", "2–< 5", "5–< 10", "≥ 10")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


class RPCError(RuntimeError):
    pass


def rpc_request(core, method, params, timeout):
    conn = http.client.HTTPConnection(core.host, core.port, timeout=timeout)
    try:
        # Keep these separate: a restricted whitelist can deny an entire batch.
        req = {"jsonrpc": "2.0", "id": method, "method": method, "params": params}
        conn.request("POST", "/", json.dumps(req), {"Authorization": core.auth, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            if response.status == 403:
                raise RPCError(f"RPC-Freigabe für {method} fehlt.")
            raise RPCError(f"{method}: HTTP {response.status}")
        return conn, response
    except BaseException:
        conn.close()
        raise


def peer_stats(core):
    conn, response = rpc_request(core, "getpeerinfo", [], 10)
    try:
        raw = response.read(4 * 1024**2 + 1)
        if len(raw) > 4 * 1024**2:
            raise RPCError("Peer-Antwort zu groß.")
        envelope = json.loads(raw)
    finally:
        conn.close()
    if envelope.get("id") != "getpeerinfo" or envelope.get("error") or not isinstance(envelope.get("result"), list):
        raise RPCError("getpeerinfo nicht verfügbar.")
    peers = []
    for p in envelope["result"]:
        if not isinstance(p, dict):
            continue
        ping, conntime = number(p.get("pingtime")), number(p.get("conntime"))
        peers.append({"id": p.get("id"), "inbound": bool(p.get("inbound")),
                      "version": str(p.get("subver") or "—")[:128],
                      "network": str(p.get("network") or "—")[:24],
                      "transport": str(p.get("transport_protocol_type") or "—")[:16],
                      "ping_ms": ping * 1000 if ping is not None and ping >= 0 else None,
                      "conntime": conntime,
                      "age_min": max(0, (time.time() - conntime) / 60) if conntime is not None else None,
                      "sent": number(p.get("bytessent")), "received": number(p.get("bytesrecv"))})
    pings = [p["ping_ms"] for p in peers if p["ping_ms"] is not None]
    ages = [p["age_min"] for p in peers if p["age_min"] is not None]
    versions = {}
    for p in peers:
        versions[p["version"]] = versions.get(p["version"], 0) + 1
    return {"peers": peers, "versions": sorted(versions.items(), key=lambda row: (-row[1], row[0])),
            "median_ping_ms": statistics.median(pings) if pings else None,
            "average_age_min": statistics.mean(ages) if ages else None}


class JsonStream:
    """Incremental JSON object reader; peak memory is a chunk plus a single entry."""
    def __init__(self, response, max_bytes=HISTOGRAM_MAX_BYTES):
        self.response = response
        self.decoder = json.JSONDecoder()
        self.utf8 = codecs.getincrementaldecoder("utf-8")()
        self.buf = ""
        self.pos = self.total = 0
        self.eof = False
        self.max_bytes = max_bytes

    def more(self):
        if self.eof:
            return False
        block = self.response.read(65536)
        self.total += len(block)
        if self.total > self.max_bytes:
            raise RPCError("Gebührenverteilung pausiert: RPC-Antwort zu groß.")
        self.buf = self.buf[self.pos:] + self.utf8.decode(block, final=not block)
        self.pos = 0
        self.eof = not block
        return bool(block)

    def ws(self):
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos].isspace():
                self.pos += 1
            if self.pos < len(self.buf) or not self.more():
                return

    def peek(self):
        self.ws()
        return self.buf[self.pos:self.pos + 1]

    def take(self, symbol):
        if self.peek() != symbol:
            raise ValueError("Malformed RPC JSON")
        self.pos += 1

    def value(self):
        self.ws()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buf, self.pos)
                # If a numeric scalar touches a chunk boundary, read through its delimiter.
                if end == len(self.buf) and not self.eof and isinstance(value, (int, float)) and not isinstance(value, bool):
                    if self.more():
                        continue
                    value, end = self.decoder.raw_decode(self.buf, self.pos)
                self.pos = end
                return value
            except json.JSONDecodeError:
                if len(self.buf) - self.pos > 2 * 1024**2 or not self.more():
                    raise ValueError("Invalid or oversized RPC JSON entry")

    def keys(self):
        self.take("{")
        if self.peek() == "}":
            self.take("}")
            return
        while True:
            key = self.value()
            if not isinstance(key, str):
                raise ValueError("Invalid object key")
            self.take(":")
            yield key
            if self.peek() == "}":
                self.take("}")
                return
            self.take(",")


def histogram_stream(response):
    reader = JsonStream(response)
    bins = [{"label": label, "vbytes": 0, "transactions": 0} for label in BIN_LABELS]
    recent = []
    count = 0
    valid = 0
    got_result = False
    reply_id = None
    for key in reader.keys():
        if key == "result":
            if reader.peek() != "{":
                raise RPCError("getrawmempool nicht verfügbar.")
            got_result = True
            for _txid in reader.keys():
                tx = reader.value()
                count += 1
                if count > HISTOGRAM_MAX_TXS:
                    raise RPCError("Gebührenverteilung pausiert: sehr großer Mempool.")
                if not isinstance(tx, dict):
                    continue
                # Core 32+ exposes explicit BIP141 vsize. Prefer actual weight on older versions.
                vsize = number(tx.get("vsize_bip141"))
                if vsize is None:
                    weight = number(tx.get("weight"))
                    vsize = math.ceil(weight / 4) if weight is not None else number(tx.get("vsize"))
                fee = number((tx.get("fees") or {}).get("base"))
                entered = number(tx.get("time"))
                if vsize is None or vsize <= 0 or fee is None or fee < 0:
                    continue
                rate = round(fee * 100_000_000) / vsize
                index = sum(rate >= boundary for boundary in BIN_LIMITS)
                bins[index]["vbytes"] += vsize
                bins[index]["transactions"] += 1
                valid += 1
                if entered is not None:
                    item = (entered, count, vsize)
                    if len(recent) < 100:
                        heapq.heappush(recent, item)
                    else:
                        heapq.heappushpop(recent, item)
        else:
            value = reader.value()
            if key == "error" and value:
                raise RPCError("getrawmempool nicht verfügbar.")
            if key == "id":
                reply_id = value
    if not got_result or reply_id != "getrawmempool" or valid != count:
        raise RPCError("Unvollständige Gebührenverteilung.")
    if reader.peek():
        raise ValueError("Trailing RPC JSON")
    return {"bins": bins, "transactions": valid,
            "recent_count": len(recent),
            "recent_avg_vb": statistics.mean(row[2] for row in recent) if recent else None}


def histogram(core):
    conn, response = rpc_request(core, "getrawmempool", [True], 30)
    try:
        return histogram_stream(response)
    finally:
        conn.close()


class ExtraStats:
    def __init__(self, core):
        self.core = core
        self.lock = threading.Lock()
        self.count = None
        self.syncing = True
        self.connected = False
        self.data = {"peer": None, "histogram": None}
        self.errors = {"peer": None, "histogram": None}
        self.times = {"peer": None, "histogram": None}
        self.success = {"peer": None, "histogram": None}

    def update_core(self, count, syncing, connected):
        with self.lock:
            self.count, self.syncing, self.connected = count, syncing, connected

    def poll(self, key):
        try:
            with self.lock:
                count, syncing, connected = self.count, self.syncing, self.connected
            if not connected or syncing:
                raise RPCError("Wartet auf eine synchronisierte Node.")
            if key == "histogram" and (count is None or count > HISTOGRAM_MAX_TXS):
                raise RPCError("Gebührenverteilung pausiert: über 150.000 Transaktionen.")
            result = peer_stats(self.core) if key == "peer" else histogram(self.core)
        except (RPCError, OSError, ValueError, TypeError, KeyError, AttributeError, http.client.HTTPException) as err:
            message = str(err) if isinstance(err, RPCError) else "Daten momentan nicht verfügbar."
            with self.lock:
                if message != self.errors[key]:
                    LOG.info("%s: %s", key, message)
                self.errors[key] = message
            return
        with self.lock:
            self.data[key], self.errors[key], self.times[key], self.success[key] = result, None, now_iso(), time.monotonic()

    def loop(self, key):
        interval = PEER_INTERVAL if key == "peer" else HISTOGRAM_INTERVAL
        # The existing RPC poll starts first; allow its first response to arrive.
        time.sleep(2)
        while True:
            start = time.monotonic()
            self.poll(key)
            with self.lock:
                waiting = not self.connected or self.syncing
            time.sleep(max(1, (15 if waiting else interval) - (time.monotonic() - start)))

    def response(self):
        with self.lock:
            result = {}
            for key, interval in (("peer", PEER_INTERVAL), ("histogram", HISTOGRAM_INTERVAL)):
                timestamp = self.success[key]
                stale = not self.connected or self.syncing or self.errors[key] is not None or timestamp is None or time.monotonic() - timestamp > 2 * interval
                result[key] = {"data": self.data[key], "error": self.errors[key], "updated": self.times[key],
                               "stale": stale, "refresh_seconds": interval}
            return result
