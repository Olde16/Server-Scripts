"""Bounded local time series. Only aggregate values, never txids, peers or secrets."""
import contextlib
import logging
import math
import sqlite3
import statistics
import threading
import time
from pathlib import Path

LOG = logging.getLogger("nodeblick")
# The 900 MiB database cap leaves room for small SQLite rollback journals.
CAP_BYTES = 900 * 1024**2
RETENTION_SECONDS = 365 * 86400
INTERVAL = 15
RANGES = {
    "1h": (3600, INTERVAL),
    "24h": (86400, INTERVAL),
    "7d": (7 * 86400, INTERVAL),
    "30d": (30 * 86400, INTERVAL),
    "1y": (RETENTION_SECONDS, INTERVAL),
}
SMOOTHINGS = (0, 60, 120, 300, 900, 3600)
MAX_RAW_POINTS = 25000
READ_BATCH = 4096
OVERVIEW_BUCKETS = 1800
GAP_SECONDS = 180
BLOCK_RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
MIN_FORECAST_BLOCKS = 10
MIN_FORECAST_COVERAGE = 3600


def history_window(period, now, start=None, end=None):
    if (start is None) != (end is None):
        raise ValueError("Both timestamps are required")
    if start is None:
        return now-RANGES[period][0], now
    if not now-RETENTION_SECONDS <= start < end <= now or end-start < 60:
        raise ValueError("Invalid history interval")
    return start, end


def sample_number(value):
    """SQLite stores only finite scalar measurements (or NULL for missing data)."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value if -(2**63) <= value < 2**63 else None
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def actual_samples(rows, gap_seconds=GAP_SECONDS):
    """Keep actual timestamps, and identify gaps, including missing metric values."""
    previous = None
    segment = 0
    missing = False
    for ts, val in rows:
        val = sample_number(val)
        if val is None:
            missing = True
            continue
        if previous is not None and (missing or ts-previous > gap_seconds):
            segment += 1
        yield ts, val, segment
        previous, missing = ts, False


def smoothed_samples(rows, seconds, session):
    """Optional time-bucket mean; never mix sessions or bridge missing observations."""
    old_key = None
    count, total = 0, 0
    last = None
    for ts, value, segment in rows:
        key = (ts//seconds, segment, ts > session)
        if key != old_key and count:
            yield last[0], total/count, last[2]
            count, total = 0, 0
        count += 1
        total += value
        old_key, last = key, (ts, value, segment)
    if count:
        yield last[0], total/count, last[2]


def overview_samples(rows, start, bucket, session):
    """Bound wide views with actual first/last/min/max points, not any average.
    Preserve the original value/timestamp and segment of each selected point.
    """
    old_key = None
    first = last = minimum = maximum = None
    def emit():
        return sorted({p[0]: p for p in (first, last, minimum, maximum)}.values())
    for row in rows:
        key = ((row[0]-start)//bucket, row[0] > session)
        if key != old_key:
            if first is not None:
                yield from emit()
            first = last = minimum = maximum = row
            old_key = key
        else:
            last = row
            if row[1] < minimum[1]:
                minimum = row
            if row[1] > maximum[1]:
                maximum = row
    if first is not None:
        yield from emit()


BASE_METRICS = (
    # Mempool and fee recommendations
    "transactions",
    "vbytes",
    "memory_mb",
    "min_fee",
    "relay_fee",
    "average_fee",
    "fee2",
    "fee6",
    "fee12",
    "fees_btc",
    "blocks_waiting",
    "avg_tx_vb",
    # Network and peer statistics
    "down_mbps",
    "up_mbps",
    "peers",
    "inbound",
    "outbound",
    "ping_ms",
    "peer_age_min",
    "peer_filter_low",
    "peer_filter_high",
    "peer_filter_none",
    "peer_relay_off",
    "peer_filter_unknown",
    "peer_relay_on",
    "peer_filter_median",
    # Blockchain and additional statistics
    "difficulty",
    "block_age_min",
    "prune_gb",
    "prune_target_gb",
    "prune_utilization",
    "height",
    "prune_height",
    "verification_pct",
    "mempool_pct",
    "incremental_fee",
    "sent_gb",
    "received_gb",
    "version_count",
    "btc_eur",
    # Fee distribution
    "fee_bin0",
    "fee_bin1",
    "fee_bin2",
    "fee_bin3",
    "fee_bin4",
    "fee_bin5",
    "fee_bin6",
)

# Independent peer measurements carry their own timestamps, not the timestamp
# of a possibly older cached peer snapshot in the base sample.
NETWORK_TYPES = ("ipv4", "ipv6", "onion", "i2p")
NETWORK_FIELDS = ("peers", "inbound", "outbound", "ping_ms", "median_ping_ms", "down_mbps", "up_mbps")
NETWORK_METRICS = tuple(
    f"net_{network}_{field}"
    for network in NETWORK_TYPES
    for field in NETWORK_FIELDS
)
NETWORK_GAP_SECONDS = 45
METRICS = BASE_METRICS + NETWORK_METRICS

# Internal context for interpreting block observations. Existing rows leave these NULL.
SAMPLE_COLUMNS = BASE_METRICS + ("chain_synced", "block_header_time")

TRAFFIC_GROUPS = ("block", "tx", "inventory", "addresses", "other")
TRAFFIC_COLUMNS = tuple(f"{direction}_{group}" for direction in ("sent", "received") for group in TRAFFIC_GROUPS)
HISTORY_TABLES = ("samples", "peer_traffic", "network_samples")


def block_forecast(advances, coverage):
    """Fit a constant-rate Poisson model to observed count / exposure.

    The exponential waiting time is memoryless. The approximate 95% rate
    interval uses the log-rate standard error 1/sqrt(N); it captures counting
    uncertainty only (not future hashrate or difficulty changes).
    """
    if advances < MIN_FORECAST_BLOCKS or coverage < MIN_FORECAST_COVERAGE:
        return None
    rate = advances / coverage
    mean = 1 / rate
    uncertainty = math.exp(1.96 / math.sqrt(advances))
    return {
        "model": "poisson_constant_rate",
        "rate_per_second": rate,
        "rate_low_per_second": rate / uncertainty,
        "rate_high_per_second": rate * uncertainty,
        "mean_seconds": mean,
        "median_seconds": mean * math.log(2),
        "p90_seconds": mean * math.log(10),
        "probabilities": [
            {"minutes": minutes, "probability": -math.expm1(-minutes * 60 * rate)}
            for minutes in (5, 10, 20, 30, 60)
        ],
    }


def empirical_block_cdf(seconds):
    """Exact empirical CDF of complete observed intervals, not a forecast.

    Count all intervals, including those longer than the plotted 60 minutes.
    Group tied values (sampling resolution) into one cumulative step.
    """
    counts = {}
    for value in seconds:
        counts[value] = counts.get(value, 0) + 1
    cumulative = 0
    points = []
    for value, count in sorted(counts.items()):
        cumulative += count
        points.append({"seconds": value, "count": cumulative})
    return {"count": len(seconds), "points": points}


def block_observations(rows, start, end, smooth=0, session=None):
    """Estimate block-arrival rate from consecutive, synchronized tip observations.

    A sample records the tip seen by this node, not an exact mining timestamp.
    Count height advances during observed time, even if several blocks arrive
    between samples; never manufacture individual inter-block intervals.
    """
    coverage = advances = skipped = 0
    intervals = []
    previous = None
    seen_at = None
    last_observed_tip = None
    segment = 0

    for ts, height, verification, synced, header_time, block_age in rows:
        height, verification, synced, header_time, block_age = map(
            sample_number, (height, verification, synced, header_time, block_age)
        )
        # Legacy rows have no explicit IBD flag. Be conservative about using them.
        legacy_synced = (
            synced is None
            and verification is not None
            and verification >= 99.99
            and block_age is not None
            and 0 <= block_age < 360
        )
        if height is None or height < 0 or not (synced == 1 or legacy_synced):
            previous = seen_at = last_observed_tip = None
            segment += 1
            continue

        # Older samples already contain the header's age. A positive age
        # can recover the header timestamp for detecting some reorganizations.
        if header_time is None and block_age is not None and block_age > 0:
            header_time = round(ts - 60 * block_age)

        if previous is not None:
            old_ts, old_height, old_header = previous
            elapsed = ts - old_ts
            advance = int(height - old_height)
            same_height_reorg = (
                advance == 0
                and old_header is not None
                and header_time is not None
                and old_header != header_time
            )
            if 0 < elapsed <= GAP_SECONDS and advance >= 0 and not same_height_reorg:
                coverage += elapsed
                advances += advance
                if advance == 1:
                    if seen_at is not None:
                        intervals.append((ts, ts - seen_at, segment))
                    seen_at = ts
                    last_observed_tip = {"ts": ts, "height": int(height)}
                elif advance > 1:
                    skipped += advance - 1
                    segment += 1
                    seen_at = ts
                    last_observed_tip = {"ts": ts, "height": int(height)}
            else:
                # A downtime, IBD, or chain reorganization breaks the sequence.
                seen_at = last_observed_tip = None
                segment += 1
        previous = (ts, height, header_time)

    values = [seconds for _, seconds, _ in intervals]
    # The rate estimate includes incomplete waiting periods at window edges.
    # Do not present an old or unsynchronized observation as a live forecast.
    latest_sample_ts = previous[0] if previous is not None else None
    current = latest_sample_ts is not None and 0 <= end - latest_sample_ts <= GAP_SECONDS
    forecast = block_forecast(advances, coverage) if current else None
    if forecast is not None:
        forecast_status = "ready"
    elif advances < MIN_FORECAST_BLOCKS or coverage < MIN_FORECAST_COVERAGE:
        forecast_status = "insufficient"
    else:
        forecast_status = "stale"

    bins = [
        {"label": "< 2 min", "count": 0},
        {"label": "2–< 5 min", "count": 0},
        {"label": "5–< 10 min", "count": 0},
        {"label": "10–< 20 min", "count": 0},
        {"label": "20–< 30 min", "count": 0},
        {"label": "≥ 30 min", "count": 0},
    ]
    limits = (2, 5, 10, 20, 30)
    for seconds in values:
        index = sum(seconds >= limit * 60 for limit in limits)
        bins[index]["count"] += 1

    # Only the historical time plot is smoothed. The forecast, empirical
    # distribution and last completed interval always use original samples.
    chart_rows = [(ts, seconds / 60, segment) for ts, seconds, segment in intervals]
    if smooth:
        threshold = end + 1 if session is None else session
        chart_rows = smoothed_samples(chart_rows, smooth, threshold)
    points = []
    old_segment = None
    for ts, value, segment in chart_rows:
        point = {"ts": ts, "value": value}
        if old_segment is not None and segment != old_segment:
            point["gap"] = True
        points.append(point)
        old_segment = segment

    return {
        "start": start,
        "end": end,
        "coverage_seconds": coverage,
        "height_advances": advances,
        "skipped_heights": skipped,
        "interval_count": len(values),
        "mean_interval_seconds": statistics.mean(values) if values else None,
        "median_interval_seconds": statistics.median(values) if values else None,
        "shortest_interval_seconds": min(values) if values else None,
        "longest_interval_seconds": max(values) if values else None,
        "last_observed_tip": last_observed_tip,
        "last_interval": (
            {"ts": intervals[-1][0], "seconds": intervals[-1][1]}
            if intervals else None
        ),
        "forecast": forecast,
        "forecast_status": forecast_status,
        "latest_sample_ts": latest_sample_ts,
        "empirical_cdf": empirical_block_cdf(values),
        "bins": bins,
        "points": points,
        "smooth": smooth,
    }


class HistoryDB:
    def __init__(self, path, cap_bytes=CAP_BYTES):
        self.path = Path(path)
        self.cap_bytes = cap_bytes
        self.last_cleanup = 0
        self.error = None
        self.available = False
        self.write_lock = threading.Lock()
        self._init()

    @contextlib.contextmanager
    def connect(self, write=False):
        if write:
            db = sqlite3.connect(self.path, timeout=3)
        else:
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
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
            else:
                # The HTTP read path is never permitted to write, even if a
                # future SQL change accidentally includes a modifying statement.
                db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()

    def _init(self):
        try:
            with self.connect(write=True) as db, db:
                columns = ", ".join(f"{key} REAL" for key in SAMPLE_COLUMNS)
                db.execute(f"CREATE TABLE IF NOT EXISTS samples (ts INTEGER PRIMARY KEY, {columns})")
                # Future versions can add new aggregate fields without replacing history.
                existing = {row[1] for row in db.execute("PRAGMA table_info(samples)")}
                for key in SAMPLE_COLUMNS:
                    if key not in existing:
                        db.execute(f"ALTER TABLE samples ADD COLUMN {key} REAL")
                db.execute("CREATE TABLE IF NOT EXISTS peer_traffic (ts INTEGER PRIMARY KEY, seconds REAL, " + ", ".join(f"{key} REAL" for key in TRAFFIC_COLUMNS) + ")")
                columns = ", ".join(f"{key} REAL" for key in NETWORK_METRICS)
                db.execute(f"CREATE TABLE IF NOT EXISTS network_samples (ts INTEGER PRIMARY KEY, {columns})")
                # Existing mean ping data cannot be converted into a median.
                # Add nullable columns without touching previous measurements.
                existing = {row[1] for row in db.execute("PRAGMA table_info(network_samples)")}
                for key in NETWORK_METRICS:
                    if key not in existing:
                        db.execute(f"ALTER TABLE network_samples ADD COLUMN {key} REAL")
            self.available, self.error = True, None
        except (sqlite3.Error, OSError):
            self._failed("Historien-Datenbank nicht verfügbar.")

    def _failed(self, message):
        if self.error != message:
            LOG.warning("%s", message)
        self.error = message

    @staticmethod
    def _evict_oldest(db):
        # All history tables share the same size budget.
        for table in HISTORY_TABLES:
            db.execute(f"DELETE FROM {table} WHERE ts IN (SELECT ts FROM {table} ORDER BY ts LIMIT 2000)")

    def _prune(self, db, now):
        # Bound each deletion transaction; free pages are reused, not vacuumed.
        for table in HISTORY_TABLES:
            db.execute(
                f"DELETE FROM {table} WHERE ts IN (SELECT ts FROM {table} WHERE ts < ? ORDER BY ts LIMIT 2000)",
                (now - RETENTION_SECONDS,)
            )
        db.commit()
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        limit = db.execute("PRAGMA max_page_count").fetchone()[0]
        if pages - free >= limit * .90:
            self._evict_oldest(db)
            db.commit()

    def write(self, point):
        self._write_series("samples", SAMPLE_COLUMNS, point)

    def write_network(self, point):
        self._write_series("network_samples", NETWORK_METRICS, point)

    def write_peer_traffic(self, point):
        if point:
            values = {**{key: 0 for key in TRAFFIC_COLUMNS}, **point}
            self._write_series("peer_traffic", ("seconds",) + TRAFFIC_COLUMNS, values)

    def _write_series(self, table, columns, point):
        """Serialize short writes and enforce retention/cap across all tables."""
        with self.write_lock:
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
                    values = [now] + [sample_number(point.get(key)) for key in columns]
                    sql = f"INSERT OR REPLACE INTO {table} (ts,{','.join(columns)}) VALUES ({','.join('?' for _ in values)})"
                    try:
                        with db:
                            db.execute(sql, values)
                    except sqlite3.OperationalError as err:
                        # At capacity, evict oldest batches and retry once.
                        if getattr(err, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL:
                            raise
                        with db:
                            self._evict_oldest(db)
                        with db:
                            db.execute(sql, values)
                self.error = None
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
                self._failed("Historie konnte nicht gespeichert werden; Live-Daten bleiben verfügbar.")

    def resources(self, now=None):
        now = int(time.time()) if now is None else int(now)
        start = now - 86400
        result = {
            "start": start,
            "end": now,
            "seconds": 0,
            "sent_gb": None,
            "received_gb": None,
            "rates": {},
            "hours": [{
                "ts": start + i*3600,
                "sent_gb": None,
                "received_gb": None
            } for i in range(24)],
            "peer_traffic": None,
            "error": self.error
        }
        if not self.available:
            return result
        try:
            with self.connect() as db:
                rows = db.execute(
                    "SELECT ts,sent_gb,received_gb,up_mbps,down_mbps FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts",
                    (start, now)
                ).fetchall()
                rows = [(row[0], *(sample_number(value) for value in row[1:])) for row in rows]
                peer = db.execute(
                    "SELECT SUM(seconds), " + ", ".join(f"SUM({k})" for k in TRAFFIC_COLUMNS) + " FROM peer_traffic WHERE ts - seconds >= ? AND ts <= ?",
                    (start, now)
                ).fetchone()
            for index, direction in ((3, "up"), (4, "down")):
                values = sorted(r[index] for r in rows if r[index] is not None and r[index] >= 0)
                if values:
                    result["rates"][direction] = {
                        "avg": sum(values)/len(values),
                        "p95": values[math.ceil(.95*len(values))-1],
                        "peak": values[-1],
                        "samples": len(values)
                    }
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

    def blocks(self, period, smooth=0, session=None):
        """Read block timing from the existing sample table; no new RPCs."""
        if period not in BLOCK_RANGES or smooth not in SMOOTHINGS:
            raise ValueError("Invalid block statistics query")
        now = int(time.time())
        start = now - BLOCK_RANGES[period]
        if not self.available:
            return {"error": self.error or "Historie nicht verfügbar."}
        try:
            with self.connect() as db:
                rows = self._read_batches(
                    db, "samples",
                    ("height", "verification_pct", "chain_synced", "block_header_time", "block_age_min"),
                    start, now,
                )
                return block_observations(rows, start, now, smooth, session)
        except (sqlite3.Error, OSError):
            return {"error": "Blockhistorie momentan nicht lesbar."}

    def _series_result(self, period, metric, start, end, smooth):
        return {
            "points": [],
            "resolution": smooth,
            "start": start,
            "end": end,
            "metric": metric,
            "period": period,
            "error": self.error,
            "raw_count": 0,
            "overview": False,
            "overview_window": 0,
            "smooth": smooth
        }

    def _populate_series(self, result, rows, count, until, session, smooth):
        start = result["start"]
        gap = NETWORK_GAP_SECONDS if result["metric"] in NETWORK_METRICS else GAP_SECONDS
        result["raw_count"] = count
        points = actual_samples(rows, gap)
        if smooth:
            points = smoothed_samples(points, smooth, session)
        if count > MAX_RAW_POINTS and (not smooth or (until-start)/smooth > MAX_RAW_POINTS):
            bucket = max(INTERVAL, math.ceil((until-start+1)/OVERVIEW_BUCKETS))
            result["overview"], result["overview_window"] = True, bucket
            points = overview_samples(points, start, bucket, session)
        previous_segment = None
        for ts, value, segment in points:
            point = {"ts": ts, "value": value}
            if previous_segment is not None and segment != previous_segment:
                point["gap"] = True
            result["points"].append(point)
            previous_segment = segment

    @staticmethod
    def _read_batches(db, table, columns, start, end):
        """Read ordered rows in short batches instead of holding a read lock
        for an entire long chart calculation. Identifiers are internal only."""
        cursor_ts = start - 1
        sql = (
            f"SELECT ts,{','.join(columns)} FROM {table} "
            "WHERE ts > ? AND ts <= ? ORDER BY ts LIMIT ?"
        )
        while True:
            batch = db.execute(sql, (cursor_ts, end, READ_BATCH)).fetchall()
            if not batch:
                return
            yield from batch
            cursor_ts = batch[-1][0]

    def _read_series(self, db, result, until, session, smooth):
        # Both identifiers are selected exclusively from the validated metric list.
        metric, start = result["metric"], result["start"]
        table = "network_samples" if metric in NETWORK_METRICS else "samples"
        count = db.execute(
            f"SELECT COUNT({metric}) FROM {table} WHERE ts BETWEEN ? AND ?",
            (start, until)
        ).fetchone()[0]
        rows = self._read_batches(db, table, (metric,), start, until)
        self._populate_series(result, rows, count, until, session, smooth)

    def query(self, period, metric, before=None, *, start=None, end=None, smooth=0, session=None):
        if metric not in METRICS or period not in RANGES or smooth not in SMOOTHINGS:
            raise ValueError("Unknown metric, range or smoothing")
        now = int(time.time())
        start, end = history_window(period, now, start, end)
        until = min(end, int(before)-1) if before is not None else end
        session = now+1 if session is None else int(session)
        result = self._series_result(period, metric, start, end, smooth)
        if not self.available or until < start:
            return result
        try:
            with self.connect() as db:
                self._read_series(db, result, until, session, smooth)
        except (sqlite3.Error, OSError):
            result["error"] = "Historie momentan nicht lesbar."
        return result

    def network_history(self, period, smooth=0, session=None):
        """One browser request for all four-network comparison diagrams."""
        if period not in RANGES or smooth not in SMOOTHINGS:
            raise ValueError("Invalid network history query")
        now = int(time.time())
        start, end = history_window(period, now)
        session = now + 1 if session is None else int(session)
        series = {
            key: self._series_result(period, key, start, end, smooth)
            for key in NETWORK_METRICS
        }
        response = {"series": series, "start": start, "end": end, "error": self.error}
        if not self.available:
            return response
        try:
            with self.connect() as db:
                count = db.execute(
                    "SELECT COUNT(*) FROM network_samples WHERE ts BETWEEN ? AND ?", (start, end)
                ).fetchone()[0]
                if count <= MAX_RAW_POINTS:
                    # Most views can share one bounded scan instead of separate queries.
                    rows = db.execute(
                        f"SELECT ts,{','.join(NETWORK_METRICS)} FROM network_samples "
                        "WHERE ts BETWEEN ? AND ? ORDER BY ts", (start, end)
                    ).fetchall()
                    for column, key in enumerate(NETWORK_METRICS, 1):
                        valid = sum(row[column] is not None for row in rows)
                        points = ((row[0], row[column]) for row in rows)
                        self._populate_series(series[key], points, valid, end, session, smooth)
                else:
                    # Long histories use streaming cursors to avoid loading millions of rows.
                    for result in series.values():
                        self._read_series(db, result, end, session, smooth)
        except (sqlite3.Error, OSError):
            response["error"] = "Netzwerkhistorie momentan nicht lesbar."
        return response

    def status(self):
        try:
            size = self.path.stat().st_size
            journal = self.path.with_name(self.path.name + "-journal")
            if journal.exists():
                size += journal.stat().st_size
        except OSError:
            size = 0
        return {
            "available": self.available,
            "error": self.error,
            "bytes": size,
            "limit_bytes": self.cap_bytes,
            "interval": INTERVAL,
            "retention_days": RETENTION_SECONDS // 86400
        }
