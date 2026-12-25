import os, sys, json, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"nodeblick"))
from dashboard import Core, State, Handler, fee_rate
assert fee_rate(0.000001)==0.1
assert fee_rate(None) is None
class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        calls=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"].startswith("Basic ")
        result=[]
        for c in calls:
            m=c["method"]
            r={
                "getblockchaininfo":{"blocks":928250,"headers":928250,"initialblockdownload":False,"verificationprogress":1,"pruned":True,"pruneheight":910000,"size_on_disk":61320000000,"chain":"main"},
                "getmempoolinfo":{"size":24612,"bytes":16672000,"usage":79700000,"maxmempool":1000000000,"total_fee":0.15642,"mempoolminfee":0.000001,"minrelaytxfee":0.000001},
                "getnetworkinfo":{"connections":24,"connections_in":14,"connections_out":10,"subversion":"/Satoshi:32.1.0/"},
                "getnettotals":{"totalbytessent":11900000000,"totalbytesrecv":798000000000},
            }.get(m,{"blocks":c["params"][0],"feerate":{2:0.000018,6:0.000012,12:0.000005}[c["params"][0]]} if m=="estimatesmartfee" else {})
            result.append({"jsonrpc":"2.0","id":c["id"],"result":r})
        b=json.dumps(result).encode(); self.send_response(200);self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
    def log_message(self,*a): pass
rpc=ThreadingHTTPServer(("127.0.0.1",0),Fake)
threading.Thread(target=rpc.serve_forever,daemon=True).start()
state=State(Core("127.0.0.1",rpc.server_port,"nodeblick","not-real"))
state.poll()
assert state.response()["connected"] and state.response()["snapshot"]["fees"][0]["rate"]==1.8
# Synthetic data solely for testing the chart rendering.
for i in range(10):
    state.history.append({"time":f"2026-12-22T11:{i*5:02}:00+00:00","transactions":22000+i*289+(i%3)*400,"minimum":0.1+(i%2)*0.1,"vbytes":16500000})
server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
server.index=(Path(__file__).resolve().parents[1]/"nodeblick"/"index.html").read_bytes()
server.state=state
threading.Thread(target=server.serve_forever,daemon=True).start()

from urllib.request import urlopen
base=f"http://127.0.0.1:{server.server_port}"
page=urlopen(base).read().decode()
assert "Gebührenempfehlungen" in page and "CORE_PASSWORD" not in page
r=json.load(urlopen(base+"/api/status"))
assert r["connected"] and r["snapshot"]["fees"][0]["rate"]==1.8
assert r["snapshot"]["mempool"]["minimum"]==.1 and len(r["history"])==11
with state.lock: state.error="Test: Verbindung verloren"
r=json.load(urlopen(base+"/api/status"))
assert not r["connected"] and r["snapshot"]["fees"][0]["rate"]==1.8 
from urllib.error import HTTPError
try:
    urlopen(base+"/health")
except HTTPError as e:
    assert e.code==503
else:
    raise AssertionError("health should fail")
server.shutdown();rpc.shutdown()
print("PASS: RPC batch, fee conversion, HTTP endpoint, history, stale-data state, health.")
