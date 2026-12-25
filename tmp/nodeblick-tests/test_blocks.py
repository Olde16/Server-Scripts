"""Block interval estimates from sampled, not fabricated, block observations."""
import json
import math
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodeblick"))
from dashboard import Handler, State
from historydb import HistoryDB, block_observations, block_forecast, empirical_block_cdf

now = int(time.time())
start = now - 7200

# Twelve blocks during two measured hours: expected wait 600 sec.
rows = []
for ts in range(start, now + 1, 30):
    height = 100 + (ts - start) // 600
    rows.append((ts, height, 100, 1, start + (height - 100) * 600, 0))

result = block_observations(rows, start, now)
assert result["coverage_seconds"] == 7200
assert result["height_advances"] == 12
assert result["interval_count"] == 11
assert result["last_interval"]["seconds"] == 600
forecast = result["forecast"]
assert forecast["mean_seconds"] == 600
assert abs(forecast["median_seconds"] - 600 * math.log(2)) < 1e-6
assert abs(forecast["p90_seconds"] - 600 * math.log(10)) < 1e-6
assert abs(forecast["probabilities"][-1]["probability"] - (1 - math.exp(-6))) < 1e-9
assert sum(b["count"] for b in result["bins"]) == 11
assert result["empirical_cdf"] == {"count": 11, "points": [{"seconds": 600, "count": 11}]}
assert result["latest_sample_ts"] == now and result["forecast_status"] == "ready"
assert forecast["rate_low_per_second"] < forecast["rate_per_second"] < forecast["rate_high_per_second"]
assert result["empirical_cdf"] == block_observations(rows, start, now, smooth=900)["empirical_cdf"]
assert forecast == block_observations(rows, start, now, smooth=900)["forecast"]
# The exact example provided by the dashboard user: 126 advances in 24 h.
example = block_forecast(126, 86400)
assert math.isclose(example["mean_seconds"] / 60, 1440 / 126)
assert math.isclose(example["median_seconds"] / 60, 1440 / 126 * math.log(2))
assert math.isclose(example["p90_seconds"] / 60, 1440 / 126 * math.log(10))
assert round(example["probabilities"][-1]["probability"] * 100, 2) == 99.48
assert all(a["probability"] < b["probability"]
           for a, b in zip(example["probabilities"], example["probabilities"][1:]))
longer = block_forecast(126 * 7, 86400 * 7)
assert longer["rate_per_second"] == example["rate_per_second"]
assert longer["rate_high_per_second"] - longer["rate_low_per_second"] < example["rate_high_per_second"] - example["rate_low_per_second"]
assert block_forecast(9, 86400) is None
assert block_forecast(10, 3599) is None
# The final step within 60 minutes must not be forced to 100%.
assert empirical_block_cdf([15, 15, 900, 4200]) == {
    "count": 4,
    "points": [{"seconds": 15, "count": 2}, {"seconds": 900, "count": 3},
               {"seconds": 4200, "count": 4}]
}
stale = block_observations(rows, start, now + 181)
assert stale["forecast"] is None and stale["forecast_status"] == "stale"
assert stale["empirical_cdf"] == result["empirical_cdf"]
unsynced = block_observations(rows + [(now+15, 113, 90, 0, now, 0)], start, now+15)
assert unsynced["forecast"] is None and unsynced["forecast_status"] == "stale"
assert unsynced["latest_sample_ts"] is None
# Partial waiting at both ends counts toward exposure but is not fabricated
# as a complete inter-block interval.
partial = block_observations(rows[5:-5], start, now)
assert partial["coverage_seconds"] == 6900
assert partial["height_advances"] == 11
assert partial["interval_count"] == 10
assert partial["forecast"]["mean_seconds"] == 6900 / 11

# A gap, a skipped height, and an actual reorganization must not generate
# fabricated individual block intervals. The observed time remains usable.
gap = [
    (100, 100, 100, 1, 50, 0),
    (130, 101, 100, 1, 60, 0),
    (160, 103, 100, 1, 70, 0),  # height 102 was not observed
    (190, 104, 100, 1, 80, 0),
    (500, 108, 100, 1, 400, 0),  # RPC downtime
    (530, 109, 100, 1, 510, 0),
    (560, 109, 100, 1, 515, 0),  # changed header time at same height
    (590, 110, 100, 1, 580, 0),
    (620, 111, 100, 0, 600, 0),  # IBD; excluded
    (650, 200, 100, 1, 640, 0),
    (680, 201, 100, 1, 670, 0),
]
result = block_observations(gap, 100, 680)
assert result["interval_count"] == 1, result
assert result["points"] == [{"ts": 190, "value": 0.5}]
assert result["skipped_heights"] == 1
assert result["coverage_seconds"] == 180
assert result["height_advances"] == 7
assert result["forecast"] is None

# Legacy rows can be read from the existing database without rewriting them.
with tempfile.TemporaryDirectory(dir="nodeblick-tests") as temp:
    path = Path(temp) / "legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE samples (ts INTEGER PRIMARY KEY, height REAL, "
            "verification_pct REAL, block_age_min REAL)"
        )
        for ts, height, progress, _, header, _ in rows:
            db.execute("INSERT INTO samples VALUES (?,?,?,?)", (
                ts, height, progress, (ts - header) / 60
            ))
    db = HistoryDB(path)
    measured = db.blocks("24h")
    assert measured["height_advances"] == 12
    assert measured["forecast"]["mean_seconds"] == 600
    assert measured["last_interval"]["seconds"] == 600

    # Store the new synchronization/header context alongside the old values.
    db.write({
        "ts": now + 30, "height": 112, "verification_pct": 100,
        "chain_synced": 1, "block_header_time": now,
    })
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT chain_synced, block_header_time FROM samples WHERE ts = ?", (now+30,)
        ).fetchone() == (1, now)
        assert conn.execute(
            "SELECT chain_synced FROM samples WHERE ts = ?", (start,)
        ).fetchone() == (None,)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.state = State(None, database=db)
    server.index = b"test"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/api/blocks"
    try:
        payload = json.load(urlopen(url + "?range=24h&smooth=900"))
        assert payload["smooth"] == 900 and payload["forecast"]["mean_seconds"] == 600
        assert payload["last_interval"]["seconds"] == 600  # never smoothed
        assert payload["empirical_cdf"] == measured["empirical_cdf"]
        for query in ("?range=1y", "?smooth=999", "?session=invalid"):
            try:
                urlopen(url + query)
            except HTTPError as exc:
                assert exc.code == 400
            else:
                raise AssertionError("Invalid request accepted")
    finally:
        server.shutdown()
        server.server_close()

print("PASS: observed intervals, 126-block example, Poisson quantiles and approximate log-rate band, censored exposure, CDF ties/tail, gaps/reorgs, stale and unsynced observations, smoothing, migration and HTTP endpoint.")
