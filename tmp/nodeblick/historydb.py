"""Bounded local time series. Only aggregate values, never txids, peers or secrets."""
import contextlib
import logging
import sqlite3
import math
import time
from pathlib import Path

LOG = logging.getLogger("nodeblick")
# The 900 MiB database cap leaves room for small SQLite rollback journals.
CAP_BYTES = 900 * 1024**2
RETENTION_SECONDS = 365 * 86400
INTERVAL = 60
RANGES = {"1h": (3600, 60), "24h": (86400, 300), "7d": (7 * 86400, 1800),
          "30d": (30 * 86400, 7200), "1y": (365 * 86400, 86400)}
METRICS = (
    "transactions", "vbytes", "memory_mb", "min_fee", "relay_fee", "average_fee",
    "fee2", "fee6", "fee12", "fees_btc", "blocks_waiting", "avg_tx_vb",
    "down_mbps", "up_mbps", "peers", "inbound", "outbound", "ping_ms", "peer_age_min",
    "peer_filter_low", "peer_filter_high", "peer_filter_none", "peer_relay_off", "peer_filter_unknown",
    "peer_relay_on", "peer_filter_median",
    "difficulty", "block_age_min", "prune_gb", "prune_target_gb", "prune_utilization",
    "height", "prune_height", "verification_pct", "mempool_pct", "incremental_fee", "sent_gb", "received_gb", "version_count",
    "btc_eur", "fee_bin0", "fee_bin1", "fee_bin2", "fee_bin3", "fee_bin4", "fee_bin5", "fee_bin6",
)

TRAFFIC_GROUPS = ("block", "tx", "inventory", "addresses", "other")
TRAFFIC_COLUMNS = tuple(f"{direction}_{group}" for direction in ("sent", "received") for group in TRAFFIC_GROUPS)


class HistoryDB:
    def __init__(self, path, cap_bytes=CAP_BYTES):
        self.path = Path(path)
        self.cap_bytes = cap_bytes
        self.last_cleanup = 0
        self.error = None
        self.available = False
        self._init()

    @contextlib.contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=3)
        try:
            db.execute("PRAGMA busy_timeout=3000")
            db.execute("PRAGMA temp_store=MEMORY")
            if write:
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("PRAGMA journal_size_limit=0")
                page_size = db.execute("PRAGMA page_size").fetchone()[0]
                max_pages = max(8, self.cap_bytes // page_size)
                actual = db.execute(f"PRAGMA max_page_count={max_pages}").fetchone()[0]
                if actual > max_pages:
                    raise sqlite3.DatabaseError("Bestehende Historie überschreitet das Größenlimit")
            yield db
        finally:
            db.close()

    def _init(self):
        try:
            with self.connect(write=True) as db, db:
                columns = ", ".join(f"{key} REAL" for key in METRICS)
                db.execute(f"CREATE TABLE IF NOT EXISTS samples (ts INTEGER PRIMARY KEY, {columns})")
                # Future versions can add new aggregate fields without replacing history.
                existing = {row[1] for row in db.execute("PRAGMA table_info(samples)")}
                for key in METRICS:
                    if key not in existing:
                        db.execute(f"ALTER TABLE samples ADD COLUMN {key} REAL")
                db.execute("CREATE TABLE IF NOT EXISTS peer_traffic (ts INTEGER PRIMARY KEY, seconds REAL, " + ", ".join(f"{key} REAL" for key in TRAFFIC_COLUMNS) + ")")
            self.available, self.error = True, None
        except (sqlite3.Error, OSError):
            self._failed("Historien-Datenbank nicht verfügbar.")

    def _failed(self, message):
        if self.error != message:
            LOG.warning("%s", message)
        self.error = message

    def _prune(self, db, now):
        # Bound each deletion transaction; free pages are reused, not vacuumed.
        db.execute("DELETE FROM samples WHERE ts IN (SELECT ts FROM samples WHERE ts < ? ORDER BY ts LIMIT 2000)",
                   (now - RETENTION_SECONDS,))
        db.execute("DELETE FROM peer_traffic WHERE ts IN (SELECT ts FROM peer_traffic WHERE ts < ? ORDER BY ts LIMIT 2000)", (now - RETENTION_SECONDS,))
        db.commit()
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        limit = db.execute("PRAGMA max_page_count").fetchone()[0]
        if pages - free >= limit * .90:
            db.execute("DELETE FROM samples WHERE ts IN (SELECT ts FROM samples ORDER BY ts LIMIT 2000)")
            db.execute("DELETE FROM peer_traffic WHERE ts IN (SELECT ts FROM peer_traffic ORDER BY ts LIMIT 2000)")
            db.commit()

    def write(self, point):
        if not self.available:
            self._init()
            if not self.available:
                return
        try:
            now = int(point["ts"])
            with self.connect(write=True) as db:
                if now - self.last_cleanup >= 3600:
                    self._prune(db, now)
                    self.last_cleanup = now
                values = [now] + [point.get(key) for key in METRICS]
                sql = f"INSERT OR REPLACE INTO samples (ts,{','.join(METRICS)}) VALUES ({','.join('?' for _ in values)})"
                try:
                    with db:
                        db.execute(sql, values)
                except sqlite3.OperationalError as err:
                    # At capacity, evict a bounded oldest batch and retry once.
                    if getattr(err, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL:
                        raise
                    with db:
                        db.execute("DELETE FROM samples WHERE ts IN (SELECT ts FROM samples ORDER BY ts LIMIT 2000)")
                    with db:
                        db.execute(sql, values)
            self.error = None
        except (sqlite3.Error, OSError):
            self._failed("Historie konnte nicht gespeichert werden; Live-Daten bleiben verfügbar.")

    def write_peer_traffic(self, point):
        if not self.available or not point:
            return
        try:
            values = [point["ts"], point["seconds"]] + [point.get(key, 0) for key in TRAFFIC_COLUMNS]
            with self.connect(write=True) as db, db:
                db.execute(f"INSERT OR REPLACE INTO peer_traffic (ts,seconds,{','.join(TRAFFIC_COLUMNS)}) VALUES ({','.join('?' for _ in values)})", values)
        except (sqlite3.Error, OSError):
            LOG.warning("Peer-Traffic-Historie konnte nicht gespeichert werden.")

    def resources(self, now=None):
        now = int(time.time()) if now is None else int(now)
        start = now - 86400
        result = {"start": start, "end": now, "seconds": 0, "sent_gb": None, "received_gb": None,
                  "rates": {}, "hours": [{"ts": start + i*3600, "sent_gb": None, "received_gb": None} for i in range(24)],
                  "peer_traffic": None, "error": self.error}
        if not self.available:
            return result
        try:
            with self.connect() as db:
                rows = db.execute("SELECT ts,sent_gb,received_gb,up_mbps,down_mbps FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts", (start, now)).fetchall()
                peer = db.execute("SELECT SUM(seconds), " + ", ".join(f"SUM({k})" for k in TRAFFIC_COLUMNS) + " FROM peer_traffic WHERE ts - seconds >= ? AND ts <= ?", (start, now)).fetchone()
            for index, direction in ((3, "up"), (4, "down")):
                values = sorted(r[index] for r in rows if r[index] is not None and r[index] >= 0)
                if values:
                    result["rates"][direction] = {"avg": sum(values)/len(values), "p95": values[math.ceil(.95*len(values))-1], "peak": values[-1], "samples": len(values)}
            for a, b in zip(rows, rows[1:]):
                dt = b[0] - a[0]
                if not 0 < dt <= 180 or any(v is None or v < 0 for v in (*a[1:3], *b[1:3])) or b[1] < a[1] or b[2] < a[2]:
                    continue
                result["seconds"] += dt
                for k, i in (("sent_gb", 1), ("received_gb", 2)):
                    delta = b[i] - a[i]
                    result[k] = (result[k] or 0) + delta
                    # Split an interval proportionally across hourly boundaries.
                    for h in result["hours"]:
                        overlap = max(0, min(b[0], h["ts"]+3600) - max(a[0], h["ts"]))
                        if overlap:
                            h[k] = (h[k] or 0) + delta * overlap/dt
            if peer and peer[0] is not None:
                result["peer_traffic"] = {"seconds": peer[0], **dict(zip(TRAFFIC_COLUMNS, peer[1:]))}
        except (sqlite3.Error, OSError):
            result["error"] = "Ressourcenhistorie momentan nicht lesbar."
        return result

    def query(self, period, metric, before=None):
        seconds, resolution = RANGES[period]
        if metric not in METRICS:
            raise ValueError("Unknown metric")
        now = int(time.time())
        start = now - seconds
        until = min(now, int(before)) if before is not None else now
        result = {"points": [], "resolution": resolution, "start": start, "end": now,
                  "metric": metric, "period": period, "error": self.error}
        if not self.available or until <= start:
            return result
        try:
            with self.connect() as db:
                # The metric name is validated against a fixed allow-list; bound params for everything else.
                rows = db.execute(
                    f"SELECT MAX(ts), AVG({metric}) FROM samples WHERE ts >= ? AND ts < ? AND {metric} IS NOT NULL "
                    "GROUP BY (ts / ?) ORDER BY 1",
                    (start, until, resolution),
                )
                result["points"] = [{"ts": ts, "value": value} for ts, value in rows]
        except (sqlite3.Error, OSError):
            result["error"] = "Historie momentan nicht lesbar."
        return result

    def status(self):
        try:
            size = self.path.stat().st_size
            journal = self.path.with_name(self.path.name + "-journal")
            if journal.exists():
                size += journal.stat().st_size
        except OSError:
            size = 0
        return {"available": self.available, "error": self.error, "bytes": size,
                "limit_bytes": self.cap_bytes, "interval": INTERVAL, "retention_days": RETENTION_SECONDS // 86400}
