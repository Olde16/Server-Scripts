import sys, tempfile, time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"nodeblick"))
from historydb import HistoryDB, smoothed_samples, actual_samples, overview_samples
from dashboard import State
n=int(time.time())
with tempfile.TemporaryDirectory(dir="nodeblick-tests") as temp:
    db=HistoryDB(Path(temp)/"history.sqlite3")
    # Old and new data at the exact original cadence, with deliberately narrow peaks.
    points=[(n-1200,12),(n-1140,10),(n-1080,99),(n-1020,1),(n-960,10),(n-930,10),(n-900,88),(n-870,None),(n-840,2),(n-810,10),(n-600,80),(n-570,12)]
    for ts,value in points:
        db.write(dict(ts=ts,transactions=value))
    raw=db.query("24h","transactions")
    expected=[(ts,v) for ts,v in points if v is not None]
    assert [(p["ts"],p["value"]) for p in raw["points"]]==expected
    assert raw["raw_count"]==len(expected) and not raw["overview"] and raw["resolution"]==0
    assert next(p for p in raw["points"] if p["ts"]==n-840)["gap"]
    assert next(p for p in raw["points"] if p["ts"]==n-600)["gap"]
    # Custom range uses original samples, not time-bucket averages.
    custom=db.query("1y","transactions",start=n-1000,end=n-800)
    assert [(p["ts"],p["value"]) for p in custom["points"]]==[(t,v) for t,v in expected if n-1000<=t<=n-800]
    # One wide bucket still retains first, last, min, max and their true timestamps per session.
    with patch("historydb.MAX_RAW_POINTS",3),patch("historydb.OVERVIEW_BUCKETS",1):
        wide=db.query("24h","transactions",session=n-950)
    assert wide["overview"] and wide["raw_count"]==len(expected)
    assert all((p["ts"],p["value"]) in expected for p in wide["points"])
    assert 99 in [p["value"] for p in wide["points"]] and 1 in [p["value"] for p in wide["points"]]
    assert 88 in [p["value"] for p in wide["points"]] and 2 in [p["value"] for p in wide["points"]]
    assert any(p.get("gap") for p in wide["points"])
    # Selected smoothing is calculated from raw observations, and never crosses the page-open boundary.
    base=n//3600*3600-3600
    db2=HistoryDB(Path(temp)/"smooth.sqlite3")
    for ts,val in [(base+10,1),(base+40,9),(base+70,30),(base+100,50),(base+130,None),(base+160,100)]:
        db2.write(dict(ts=ts,transactions=val))
    r=db2.query("24h","transactions",smooth=3600,session=base+50)
    assert [(p["ts"],p["value"]) for p in r["points"]]==[(base+40,5),(base+100,40),(base+160,100)], r
    assert r["points"][-1]["gap"] and r["smooth"]==3600
    assert [(p["ts"],p["value"]) for p in db2.query("24h","transactions")["points"]]==[(base+10,1),(base+40,9),(base+70,30),(base+100,50),(base+160,100)]
    for kw in [{"smooth":1},{"start":n-10,"end":n},{"start":n-500},{"start":n-500,"end":n+500}]:
        try: db.query("24h","transactions",**kw)
        except ValueError: pass
        else: raise AssertionError("invalid input accepted")
print("PASS: exact original samples, raw custom ranges, preserved extrema and gaps, smoothing session boundary, unchanged DB and input validation.")
