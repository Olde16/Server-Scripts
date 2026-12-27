import os, sys, json, io, time, threading, tempfile, sqlite3
from pathlib import Path
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import urlopen
from urllib.error import HTTPError
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"nodeblick"))
from extra import histogram_stream, ExtraStats, RPCError, BIN_LIMITS, peer_relay_summary
from historydb import HistoryDB, METRICS
from dashboard import State, Core, Handler, PriceFeed, aggregate

# Force split tokens across network chunks, including UTF-8 characters and multiple entries.
class Tiny(io.BytesIO):
    def read(self, n=-1):
        return super().read(min(n,17) if n>=0 else 17)
items={}
n=int(time.time())
for i in range(130):
    # Core 32 explicit BIP141 field differs from sigop-adjusted vsize.
    items[f"{i:064x}"]={"vsize":999,"vsize_bip141":100+i,"weight":4*(100+i),
                        "time":n+i,"fees":{"base":0.000001},"depends":[]}
msg=json.dumps({"id":"getrawmempool","result":items},ensure_ascii=False).encode()
h=histogram_stream(Tiny(msg))
assert h["transactions"] == 130 and h["recent_count"]==100
assert h["recent_avg_vb"] == (130+229)/2
assert sum(b["vbytes"] for b in h["bins"]) == sum(100+i for i in range(130))
assert sum(b["transactions"] for b in h["bins"]) == 130
assert histogram_stream(io.BytesIO(b'{"result":{},"id":"getrawmempool"}'))["transactions"]==0

# Exercise both the scheduled RPC poll and streaming parser above the old limit.
large_count = 150_001
entry = b'{"vsize_bip141":200,"time":1700000000,"fees":{"base":0.000002}}'
large_response = io.BytesIO()
large_response.write(b'{"result":{')
for i in range(large_count):
    if i:
        large_response.write(b',')
    large_response.write(f'"{i:064x}":'.encode() + entry)
large_response.write(b'},"id":"getrawmempool"}')
large_response.seek(0)
large_stats = ExtraStats(None)
large_stats.update_core(large_count, False, True)
with patch("extra.rpc_request", return_value=(io.BytesIO(), large_response)):
    large_stats.poll("histogram")
large_histogram = large_stats.response()["histogram"]
assert not large_histogram["stale"], large_histogram["error"]
assert large_histogram["data"]["transactions"] == large_count
assert sum(b["transactions"] for b in large_histogram["data"]["bins"]) == large_count
assert sum(b["vbytes"] for b in large_histogram["data"]["bins"]) == large_count * 200
assert large_histogram["data"]["recent_avg_vb"] == 200
large_response.close()

for bad in (b'{"result":{}, "id":"wrong"}', b'{"result":{"x":{}},"id":"getrawmempool"}',b'{"result":null,"error":{"message":"denied"}}'):
    try: histogram_stream(Tiny(bad))
    except (ValueError,RPCError): pass
    else: raise AssertionError("Invalid response accepted")

class RPC(BaseHTTPRequestHandler):
    extra_denied=False
    def do_POST(self):
        req=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        def response(c):
            method=c["method"]
            data={
                "getblockchaininfo":{"blocks":981174,"headers":981174,"initialblockdownload":False,"verificationprogress":1,"pruned":True,"pruneheight":960000,"size_on_disk":62_800_000_000,"prune_target_size":70_000_000_000,"time":n-300,"difficulty":1.5e14,"chain":"main"},
                "getmempoolinfo":{"size":130,"bytes":sum(100+i for i in range(130)),"usage":52400000,"maxmempool":12288000000,"total_fee":.00013,"mempoolminfee":.000001,"minrelaytxfee":.000001,"incrementalrelayfee":.000001},
                "getnetworkinfo":{"connections":20,"connections_in":10,"connections_out":10,"subversion":"/Satoshi:32.1.0/","localservicesnames":["WITNESS","NETWORK_LIMITED","P2P_V2"],"localrelay":True,"networkactive":True,"protocolversion":70016},
                "getnettotals":{"totalbytessent":RPC.sent,"totalbytesrecv":RPC.received,"timemillis":RPC.clock},
                "getpeerinfo":[{"id":1,"addr":"192.168.11.99:8333","inbound":True,"conntime":n-600,"pingtime":.1,"subver":"/Satoshi:32.1.0/","bytessent":1000000,"bytesrecv":5000000,"network":"ipv4","transport_protocol_type":"v2","minfeefilter":.000001,"relaytxes":True,"servicesnames":["NETWORK_LIMITED","WITNESS"],"connection_type":"inbound","synced_blocks":981173,"last_transaction":n-10,"last_block":0}],
                "getrawmempool":items,
                "estimatesmartfee":{"blocks":c["params"][0] if c["params"] else 2,"feerate":.00000201}
            }[method]
            return {"jsonrpc":"2.0","id":c["id"],"result":data}
        if isinstance(req,dict) and RPC.extra_denied:
            self.send_response(403);self.end_headers();return
        raw=json.dumps([response(c) for c in req] if isinstance(req,list) else response(req)).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
    def log_message(self,*a): pass
RPC.sent=1000000;RPC.received=2000000;RPC.clock=1000000
rpc=ThreadingHTTPServer(("127.0.0.1",0),RPC);threading.Thread(target=rpc.serve_forever,daemon=True).start()
core=Core("127.0.0.1",rpc.server_port,"nodeblick","not-real")
with tempfile.TemporaryDirectory(dir="nodeblick-tests") as temp:
    path=Path(temp)/"history.sqlite3"
    db=HistoryDB(path,cap_bytes=64*1024)
    assert db.available
    # Deliberately tiny database; confirm the cap and eviction under pressure.
    for i in range(1200):
        db.write({"ts":n-2000+i,**{key:i+.1 for key in METRICS}})
    assert path.stat().st_size<=64*1024 and db.error is None, (path.stat().st_size,db.error)
    reopened=HistoryDB(path,cap_bytes=64*1024)
    result=reopened.query("1h","transactions",before=n-500)
    assert result["points"] and len(result["points"])<1200
    assert result["points"][-1]["ts"]<n-500
    # Separate detail permissions do not affect base RPC functionality.
    extras=ExtraStats(core)
    state=State(core,database=reopened,extra=extras)
    state.poll(); assert state.response()["connected"]
    extras.poll("peer");extras.poll("histogram")
    e=extras.response()
    assert e["peer"]["data"]["median_ping_ms"]==100
    peer=e["peer"]["data"]["peers"][0]
    assert peer["fee_filter"]==.1 and peer["relaytxes"] is True
    assert peer["services"]==["NETWORK_LIMITED","WITNESS"]
    assert peer["connection_type"]=="inbound" and peer["synced_blocks"]==981173
    assert peer["last_transaction"]==n-10 and peer["last_block"] is None
    tests=[peer,{"relaytxes":True,"fee_filter":1.0},{"relaytxes":True,"fee_filter":0},{"relaytxes":False,"fee_filter":.1},{"relaytxes":True,"fee_filter":None},{"relaytxes":None,"fee_filter":.1},{"relaytxes":True,"connection_type":"block-relay-only","fee_filter":1}]
    summary=peer_relay_summary(tests,.1)
    assert (summary["low"],summary["high"],summary["none"],summary["off"],summary["unknown"],summary["relay_enabled"],summary["median_filter"])==(1,1,1,2,2,4,.55)
    assert peer_relay_summary(tests,None)["unknown"]==4
    assert state.response()["peer_relay"]["low"]==1
    assert "192.168.11.99" not in json.dumps(e)
    assert e["histogram"]["data"]["recent_avg_vb"]==179.5 and not e["histogram"]["stale"]
    RPC.clock+=15000;RPC.sent+=15_000_000;RPC.received+=30_000_000
    state.last_sample=0;state.last_db_sample=0;state.poll()
    s=state.response()["snapshot"]
    assert s["network"]["up_mbps"]==8 and s["network"]["down_mbps"]==16
    assert s["network"]["local_services"]==["WITNESS","NETWORK_LIMITED","P2P_V2"]
    assert s["network"]["local_relay"] is True and s["network"]["protocol_version"]==70016
    assert state.history[-1]["avg_tx_vb"]==179.5
    assert state.history[-1]["peer_filter_low"]==1
    assert state.history[-1]["prune_utilization"]>89
    RPC.sent=10;RPC.received=20;RPC.clock+=15000;state.poll()
    assert state.response()["snapshot"]["network"]["up_mbps"] is None
    RPC.extra_denied=True
    extras.poll("peer");extras.poll("histogram")
    assert extras.response()["histogram"]["stale"] and "Freigabe" in extras.response()["histogram"]["error"]
    state.poll();assert state.response()["connected"]
    assert extras.response()["peer"]["data"] is not None
    assert aggregate(state.latest,{},extras.response(),n)["avg_tx_vb"]==164.5
    # Query HTTP history; invalid metric is rejected, and no credentials are exposed.
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    server.state=state;server.index=(Path("nodeblick/index.html")).read_bytes()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url=f"http://127.0.0.1:{server.server_port}"
    body=json.load(urlopen(url+"/api/history?range=1h&metric=transactions"))
    assert body["points"] and body["metric"]=="transactions"
    try: urlopen(url+"/api/history?metric=invalid")
    except HTTPError as err: assert err.code==400
    else: raise AssertionError("invalid metric accepted")
    assert "not-real" not in urlopen(url+"/api/status").read().decode()
    status=json.load(urlopen(url+"/api/status"))
    assert status["peer_relay"]["low"]==1 and status["extra"]["peer"]["stale"]
    assert aggregate(state.latest,{},extras.response(),n).get("peer_filter_low") is None
    # Upgrade an older schema in-place; old values remain, new historical fields remain null.
    old=Path(temp)/"old.sqlite3"
    with sqlite3.connect(old) as legacy:
        legacy.execute("CREATE TABLE samples (ts INTEGER PRIMARY KEY, transactions REAL)")
        legacy.execute("INSERT INTO samples VALUES (?,?)",(n-120,123))
    migrated=HistoryDB(old)
    assert migrated.available and migrated.query("1h","transactions")["points"][0]["value"]==123
    assert not migrated.query("1h","peer_filter_low")["points"]
    migrated.write({"ts":n-60,"transactions":124,"peer_filter_low":1})
    assert migrated.query("1h","peer_filter_low")["points"][0]["value"]==1
    server.shutdown()
rpc.shutdown()
print("PASS: streamed histogram, recent average, peer privacy, RPC permission isolation, traffic rates/reset, SQLite persistence/cap/eviction and history API.")
