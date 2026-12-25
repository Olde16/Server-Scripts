"""15-second base and peer sampling with independent market/histogram schedules."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodeblick"))
from dashboard import POLL, PRICE_INTERVAL, State
from extra import HISTOGRAM_INTERVAL, PEER_INTERVAL
from historydb import CAP_BYTES, INTERVAL, HistoryDB

assert POLL == INTERVAL == 15
assert (PRICE_INTERVAL, PEER_INTERVAL, HISTOGRAM_INTERVAL) == (60, 15, 30)

now = int(time.time()) - 120
with tempfile.TemporaryDirectory(dir="nodeblick-tests") as temp:
    path = Path(temp) / "history.sqlite3"
    database = HistoryDB(path)
    older = [(now - 90, 100), (now - 30, 200)]
    for timestamp, value in older:
        database.write({"ts": timestamp, "transactions": value})

    core = Mock()
    state = State(core, database=database)
    assert state.history.maxlen == 241

    # Include one early completion due to variable RPC latency. Every real
    # successful poll must be stored; a failed poll must not fabricate a row.
    measured = [(now, 300), (now + 14, 301), (now + 30, 302)]
    with patch.object(state, "rates"), patch(
        "dashboard.aggregate", side_effect=lambda data, market, extra, ts: {
            "ts": ts, "transactions": data["transactions"]
        }
    ):
        for timestamp, value in measured:
            core.snapshot.return_value = {"transactions": value}
            with patch("dashboard.time.time", return_value=timestamp):
                state.poll()

        core.snapshot.side_effect = OSError("test outage")
        with patch("dashboard.time.time", return_value=now + 45):
            state.poll()

    assert core.snapshot.call_count == 4
    assert [(p["ts"], p["transactions"]) for p in state.history] == measured
    reopened = HistoryDB(path)
    raw = reopened.query("1h", "transactions")
    assert [(p["ts"], p["value"]) for p in raw["points"]] == older + measured
    assert reopened.status()["interval"] == 15
    assert reopened.status()["limit_bytes"] == CAP_BYTES

print("PASS: 15-second sampling, every successful poll, preserved old rows, failed poll gap, independent API cadence and DB cap.")
