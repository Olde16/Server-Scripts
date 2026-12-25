import io, json, math, sys, time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodeblick"))
from dashboard import PriceFeed, State

def mocked(price):
    return io.BytesIO(json.dumps({"error": [], "result": {"XXBTZEUR": {"c": [price, "0.01"]}}}).encode())

feed = PriceFeed()
with patch("dashboard.urlopen", return_value=mocked("80000")) as call:
    feed.poll()
    assert call.call_args.args[0].full_url.endswith("pair=XBTEUR")
    assert call.call_args.kwargs["timeout"] == 5
    assert feed.response()["eur"] == 80000
    assert not feed.response()["stale"]
with patch("dashboard.urlopen", side_effect=OSError("test")):
    feed.poll()
    assert feed.response()["stale"] and feed.response()["eur"] == 80000
with patch("dashboard.urlopen", return_value=mocked("NaN")):
    feed.poll()
    assert feed.response()["stale"] and feed.response()["eur"] == 80000
with patch("dashboard.urlopen", return_value=mocked("81000")):
    feed.poll()
    assert not feed.response()["stale"] and feed.response()["eur"] == 81000
feed.last_success -= 121
assert feed.response()["stale"]
disabled = PriceFeed(enabled=False)
with patch("dashboard.urlopen") as call:
    disabled.poll()
    call.assert_not_called()
assert disabled.response()["eur"] is None
print("PASS: public quote parsing, failed/invalid response, cache, recovery, staleness and disabled mode.")
