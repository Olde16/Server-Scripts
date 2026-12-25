import sys, tempfile, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"nodeblick"))
from extra import MessageTraffic
from historydb import HistoryDB
n=int(time.time())
with tempfile.TemporaryDirectory(dir="nodeblick-tests") as temp:
    path=Path(temp)/"history.sqlite3"
    db=HistoryDB(path)
    for ts,sent,received,up,down in [(n-600,1,2,1,2),(n-540,1.1,2.2,2,4),(n-480,1.2,2.4,3,6),(n-420,.01,.02,None,None),(n-360,.02,.03,4,8),(n-60,5,10,5,10)]:
        db.write(dict(ts=ts,sent_gb=sent,received_gb=received,up_mbps=up,down_mbps=down))
    r=db.resources(n)
    assert r["seconds"]==180, r
    assert abs(r["sent_gb"]-.21)<1e-8 and abs(r["received_gb"]-.41)<1e-8
    assert r["rates"]["up"]==dict(avg=3,p95=5,peak=5,samples=5)
    assert abs(sum(h["sent_gb"] or 0 for h in r["hours"])-r["sent_gb"])<1e-8
    assert len(r["hours"])==24 and r["hours"][0]["sent_gb"] is None
    t=MessageTraffic()
    old={(1,100):{"sent":{"block":100,"tx":20},"received":{"inv":10}},(2,100):{"sent":{"tx":90},"received":{}}}
    new={(1,100):{"sent":{"block":150,"tx":25,"ping":5},"received":{"inv":20,"addr":9}},(3,120):{"sent":{"tx":500},"received":{}}}
    assert t.update(n-180,old) is None
    a=t.update(n-120,new)
    assert a["matched"]==1 and a["peers"]==2 and a["sent_block"]==50 and a["sent_tx"]==5 and a["sent_other"]==5
    assert a["received_inventory"]==10 and a["received_addresses"]==9
    db.write_peer_traffic(a)
    r=db.resources(n)
    assert r["peer_traffic"]["sent_block"]==50 and r["peer_traffic"]["seconds"]==60
    assert HistoryDB(path).resources(n)["peer_traffic"]["sent_tx"]==5
    assert t.update(n+100,new) is None
    assert t.update(n+160,{(1,100):{"sent":{},"received":{}}}) is None
print("PASS: resource coverage, counter resets and gaps, 24-hour volume, P95, peer deltas and persisted category totals.")
