"""Optional RPC statistics, calculated independently of the essential dashboard."""
import codecs
import collections
import heapq
import http.client
import json
import logging
import math
import statistics
import threading
import time
from datetime import datetime, timezone

from historydb import INTERVAL, NETWORK_GAP_SECONDS, NETWORK_TYPES, TRAFFIC_GROUPS

LOG = logging.getLogger("nodeblick")
PEER_INTERVAL = INTERVAL
HISTOGRAM_INTERVAL = 30
HISTOGRAM_MAX_TXS = 150_000
HISTOGRAM_MAX_BYTES = 160 * 1024**2
BIN_LIMITS = (0.1, 0.5, 1, 2, 5, 10)
BIN_LABELS = ("< 0,1", "0,1–< 0,5", "0,5–< 1", "1–< 2", "2–< 5", "5–< 10", "≥ 10")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def number(value):
    """Accept only finite JSON numbers, never bools or arbitrary strings."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


class RPCError(RuntimeError):
    """An RPC failure with a deliberate, safe status message."""


def reject_constant(_value):
    raise ValueError("Non-standard JSON number")


def finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite JSON number")
    return result


def unique_object(pairs):
    """JSON-RPC response fields must not have ambiguous duplicate names."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def load_json(data):
    return json.loads(
        data, parse_constant=reject_constant, parse_float=finite_float,
        object_pairs_hook=unique_object,
    )


def read_limited(response, maximum):
    """Read one bounded response, rejecting truncation rather than parsing it."""
    data = response.read(maximum + 1)
    if len(data) > maximum:
        raise RPCError("RPC- oder API-Antwort zu groß.")
    return data


def rpc_request(core, method, params, timeout):
    conn = http.client.HTTPConnection(core.host, core.port, timeout=timeout)
    try:
        # Keep these separate: a restricted whitelist can deny an entire batch.
        req = {"jsonrpc": "2.0", "id": method, "method": method, "params": params}
        conn.request(
            "POST",
            "/",
            json.dumps(req),
            {"Authorization": core.auth, "Content-Type": "application/json"}
        )
        response = conn.getresponse()
        if response.status != 200:
            if response.status == 403:
                raise RPCError(f"RPC-Freigabe für {method} fehlt.")
            raise RPCError(f"{method}: HTTP {response.status}")
        return conn, response
    except BaseException:
        conn.close()
        raise


def nonnegative(value):
    value = number(value)
    return value if value is not None and value >= 0 else None


def peer_text(value, limit):
    return value[:limit] if isinstance(value, str) and value else "—"


def positive_timestamp(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def peer_relay_summary(peers, local_relay):
    """Classify BIP133 filters without treating a zero/default value as proof of acceptance."""
    threshold = nonnegative(local_relay)
    counts = {"low": 0, "high": 0, "none": 0, "off": 0, "unknown": 0}
    positives = []
    enabled = 0
    for p in peers:
        relay = p.get("relaytxes")
        rate = nonnegative(p.get("fee_filter"))
        if relay is False or p.get("connection_type") == "block-relay-only":
            counts["off"] += 1
        elif relay is not True:
            counts["unknown"] += 1
        else:
            enabled += 1
            if rate is None:
                counts["unknown"] += 1
            elif rate == 0:
                counts["none"] += 1
            else:
                positives.append(rate)
                if threshold is None:
                    counts["unknown"] += 1
                elif rate <= threshold:
                    counts["low"] += 1
                else:
                    counts["high"] += 1
    return {
        **counts,
        "threshold": threshold,
        "total": len(peers),
        "relay_enabled": enabled,
        "median_filter": statistics.median(positives) if positives else None
    }


def peer_stats(core):
    conn, response = rpc_request(core, "getpeerinfo", [], 10)
    try:
        envelope = load_json(read_limited(response, 4 * 1024**2))
    finally:
        conn.close()
    if not isinstance(envelope, dict) or envelope.get("id") != "getpeerinfo" or envelope.get("error") or not isinstance(envelope.get("result"), list):
        raise RPCError("getpeerinfo nicht verfügbar.")
    peers = []
    counters = {}
    for p in envelope["result"]:
        if not isinstance(p, dict):
            continue
        ping, conntime = number(p.get("pingtime")), number(p.get("conntime"))
        # Core reports BIP133 filter in BTC/kvB (satoshis per kvB internally).
        fee_filter = nonnegative(p.get("minfeefilter"))
        services = p.get("servicesnames")
        flags = None
        if isinstance(services, list):
            flags = list(dict.fromkeys(
                str(flag)[:48] for flag in services[:32]
                if isinstance(flag, str)
            ))

        message_fields = (
            ("sent", "bytessent_per_msg"),
            ("received", "bytesrecv_per_msg"),
        )
        has_counters = (
            number(p.get("id")) is not None
            and conntime is not None
            and all(isinstance(p.get(field), dict) for _, field in message_fields)
        )
        if has_counters:
            counters[(p["id"], conntime)] = {
                direction: {
                    key[:32]: value
                    for key, value in p[field].items()
                    if nonnegative(value) is not None
                }
                for direction, field in message_fields
            }
        peers.append({
            "id": number(p.get("id")),
            "inbound": p.get("inbound") is True,
            "version": peer_text(p.get("subver"), 128),
            "network": peer_text(p.get("network"), 24),
            "transport": peer_text(p.get("transport_protocol_type"), 16),
            "ping_ms": number(ping * 1000) if ping is not None and ping >= 0 else None,
            "conntime": conntime,
            "age_min": max(0, (time.time() - conntime) / 60) if conntime is not None else None,
            "sent": number(p.get("bytessent")),
            "received": number(p.get("bytesrecv")),
            "fee_filter": number(round(fee_filter * 100_000, 4)) if fee_filter is not None else None,
            "relaytxes": p["relaytxes"] if isinstance(p.get("relaytxes"), bool) else None,
            "services": flags,
            "service_bits": str(p["services"])[:32] if isinstance(p.get("services"), str) else None,
            "connection_type": peer_text(p.get("connection_type"), 48),
            "synced_blocks": nonnegative(p.get("synced_blocks")),
            "last_transaction": positive_timestamp(p.get("last_transaction")),
            "last_block": positive_timestamp(p.get("last_block"))
        })
    pings = [p["ping_ms"] for p in peers if p["ping_ms"] is not None]
    ages = [p["age_min"] for p in peers if p["age_min"] is not None]
    versions = {}
    for p in peers:
        versions[p["version"]] = versions.get(p["version"], 0) + 1
    return {
        "_message_counters": counters,
        "peers": peers,
        "versions": sorted(versions.items(), key=lambda row: (-row[1], row[0])),
        "median_ping_ms": statistics.median(pings) if pings else None,
        "average_age_min": statistics.mean(ages) if ages else None
    }


class JsonStream:
    """Incremental JSON object reader; peak memory is a chunk plus a single entry."""
    def __init__(self, response, max_bytes=HISTOGRAM_MAX_BYTES):
        self.response = response
        self.decoder = json.JSONDecoder(
            parse_constant=reject_constant, parse_float=finite_float,
            object_pairs_hook=unique_object,
        )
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
    envelope_keys = set()
    for key in reader.keys():
        if key in envelope_keys or len(envelope_keys) >= 16:
            raise ValueError("Invalid RPC response envelope")
        envelope_keys.add(key)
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
                fees = tx.get("fees")
                fee = number(fees.get("base")) if isinstance(fees, dict) else None
                entered = number(tx.get("time"))
                if vsize is None or vsize <= 0 or fee is None or fee < 0:
                    continue
                fee_sat = number(fee * 100_000_000)
                rate = number(round(fee_sat) / vsize) if fee_sat is not None else None
                if rate is None:
                    continue
                index = sum(rate >= boundary for boundary in BIN_LIMITS)
                volume = number(bins[index]["vbytes"] + vsize)
                if volume is None:
                    raise ValueError("Invalid virtual size total")
                bins[index]["vbytes"] = volume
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
    return {
        "bins": bins,
        "transactions": valid,
        "recent_count": len(recent),
        "recent_avg_vb": statistics.mean(row[2] for row in recent) if recent else None
    }


def histogram(core):
    conn, response = rpc_request(core, "getrawmempool", [True], 30)
    try:
        return histogram_stream(response)
    finally:
        conn.close()


def message_group(name):
    if name in ("block", "cmpctblock", "blocktxn"):
        return "block"
    if name == "tx":
        return "tx"
    if name in (
        "inv",
        "getdata",
        "notfound",
        "headers",
        "getheaders",
        "getblocks",
        "getblocktxn",
        "sendheaders",
        "sendcmpct"
    ):
        return "inventory"
    if name in ("addr", "addrv2", "getaddr"):
        return "addresses"
    return "other"


class MessageTraffic:
    def __init__(self):
        self.previous = None

    def update(self, ts, counters):
        old = self.previous
        self.previous = (ts, counters)
        if old is None or not 0 < ts-old[0] <= 180:
            return None
        shared = old[1].keys() & counters.keys()
        if not shared:
            return None
        totals = {d: {} for d in ("sent", "received")}
        matched = 0
        for key in shared:
            before, after = old[1][key], counters[key]
            if any(after[d].get(k, 0) < v for d in totals for k, v in before[d].items()):
                continue
            matched += 1
            for d in totals:
                for k, v in after[d].items():
                    totals[d][k] = totals[d].get(k, 0) + v - before[d].get(k, 0)
        if not matched:
            return None
        groups = {f"{d}_{g}": 0 for d in totals for g in TRAFFIC_GROUPS}
        for d in totals:
            for k, v in totals[d].items():
                groups[f"{d}_{message_group(k)}"] += v
        return {
            "ts": ts,
            "seconds": ts-old[0],
            "matched": matched,
            "peers": len(counters),
            "messages": totals,
            **groups
        }


class NetworkTraffic:
    """Aggregate peer counters by transport network, not by address or version."""
    def __init__(self):
        self.previous = None

    @staticmethod
    def identity(peer):
        if number(peer.get("id")) is None or number(peer.get("conntime")) is None:
            return None
        return peer["id"], peer["conntime"]

    def update(self, ts, peers):
        # Retain only the previous counter snapshot in memory. No IP addresses,
        # peer identities or raw counters are persisted in the time series.
        current = {
            network: [peer for peer in peers if peer["network"] == network]
            for network in NETWORK_TYPES
        }
        old = self.previous
        self.previous = (ts, current)
        seconds = ts - old[0] if old else None
        comparable = seconds is not None and 0 < seconds <= NETWORK_GAP_SECONDS
        summary = {}
        point = {"ts": ts}
        for network, group in current.items():
            before = old[1][network] if comparable else []
            pings = [peer["ping_ms"] for peer in group if nonnegative(peer.get("ping_ms")) is not None]
            inbound = sum(peer["inbound"] for peer in group)
            metrics = {
                "peers": len(group),
                "inbound": inbound,
                "outbound": len(group) - inbound,
                # Keep the mean for existing historical series; new charts use
                # the median so that a few slow peers do not dominate the result.
                "ping_ms": statistics.mean(pings) if pings else None,
                "median_ping_ms": statistics.median(pings) if pings else None,
                "down_mbps": None,
                "up_mbps": None
            }
            matched = sent = received = 0
            if comparable:
                previous = {
                    self.identity(peer): peer for peer in before
                    if self.identity(peer) is not None
                }
                for peer in group:
                    prior = previous.get(self.identity(peer))
                    if prior is None:
                        continue
                    values = [nonnegative(p.get(k)) for p in (prior, peer) for k in ("sent", "received")]
                    if any(value is None for value in values):
                        continue
                    old_sent, old_received, new_sent, new_received = values
                    if new_sent < old_sent or new_received < old_received:
                        continue
                    matched += 1
                    sent += new_sent - old_sent
                    received += new_received - old_received
                if matched or not (before or group):
                    metrics["up_mbps"] = sent * 8 / seconds / 1e6
                    metrics["down_mbps"] = received * 8 / seconds / 1e6
            # A change in the peer set can hide bytes of short-lived connections.
            # Keep the observed lower bound, but never invent a zero for missing counters.
            complete = comparable and matched == len(before) == len(group)
            summary[network] = {
                **metrics,
                "matched": matched,
                "complete": complete,
                "ping_count": len(pings),
                "seconds": seconds if comparable else None
            }
            point.update({f"net_{network}_{key}": value for key, value in metrics.items()})
        return point, summary


class ExtraStats:
    def __init__(self, core, database=None):
        self.core = core
        self.database = database
        self.message_traffic = MessageTraffic()
        self.network_traffic = NetworkTraffic()
        self.network_samples = collections.deque(maxlen=3600 // PEER_INTERVAL + 1)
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
            if key == "peer":
                timestamp = int(time.time())
                point = self.message_traffic.update(timestamp, result.pop("_message_counters", {}))
                result["message_traffic"] = point
                if point and self.database:
                    self.database.write_peer_traffic(point)
                sample, summary = self.network_traffic.update(timestamp, result["peers"])
                result["network_summary"] = summary
                if self.database:
                    self.database.write_network(sample)
        except (
            RPCError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            RecursionError,
            http.client.HTTPException
        ) as err:
            if key == "peer":
                self.message_traffic.previous = None
                self.network_traffic.previous = None
            message = str(err) if isinstance(err, RPCError) else "Daten momentan nicht verfügbar."
            with self.lock:
                if message != self.errors[key]:
                    LOG.info("%s: %s", key, message)
                self.errors[key] = message
            return
        with self.lock:
            self.data[key], self.errors[key], self.times[key], self.success[key] = result, None, now_iso(), time.monotonic()
            if key == "peer":
                self.network_samples.append(sample)

    def network_history(self):
        with self.lock:
            return list(self.network_samples)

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
                result[key] = {
                    "data": self.data[key],
                    "error": self.errors[key],
                    "updated": self.times[key],
                    "stale": stale,
                    "refresh_seconds": interval
                }
            return result
