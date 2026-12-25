const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync('nodeblick/index.html','utf8');
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(x=>x[1]);
assert.equal(new Set(ids).size,ids.length);
const element=()=>({textContent:'',value:'transactions',dataset:{},style:{},hidden:false,children:[],innerHTML:'',clientWidth:960,clientHeight:245,addEventListener(key,fn){this[key]=fn},attrs:new Set(),setAttribute(k){this.attrs.add(k)},toggleAttribute(k,v){if(v)this.attrs.add(k);else this.attrs.delete(k)},hasAttribute(k){return this.attrs.has(k)},append(...nodes){this.children.push(...nodes)},replaceChildren(...nodes){this.children=nodes}});
const nodes=Object.fromEntries(ids.map(id=>[id,element()]));
// Unlike HTMLElement.hidden, an SVGElement's arbitrary .hidden property does
// not reflect its HTML attribute. Model the actual attribute independently.
const svgAttributes=new Set(['hidden']);
nodes.chart.toggleAttribute=(name,present)=>{if(present)svgAttributes.add(name);else svgAttributes.delete(name)};
nodes.chart.hasAttribute=name=>svgAttributes.has(name);
assert(nodes.chart.hasAttribute('hidden'));

const tabs=Object.keys(nodes).filter(k=>k.startsWith('tab-')).map(k=>{nodes[k].dataset.tab=k.slice(4);return nodes[k]});
const pages=Object.keys(nodes).filter(k=>k.startsWith('page-')).map(k=>{nodes[k].dataset.page=k.slice(5);return nodes[k]});
const document={getElementById:id=>nodes[id],querySelectorAll:q=>q==='[data-tab]'?tabs:q==='[data-page]'?pages:[],createElement:()=>element(),createElementNS:()=>element()};
let browserInterval;
const context=vm.createContext({document,window:{addEventListener(){}},Intl,Date,Number,Math,String,fetch:()=>new Promise(()=>{}),setInterval:(fn,delay)=>{browserInterval=delay}});
vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1],context);
assert.equal(browserInterval,30000);
const now=Math.floor(Date.now()/1000);
context.testSession=now-45;vm.runInContext('sessionStart=testSession',context);
const snapshot={time:new Date().toISOString(),chain:{syncing:false,pruned:true,prune_target:70000000000,disk_bytes:62800000000,difficulty:1.55e14,block_time:now-300},mempool:{total_fees_btc:.019,virtual_bytes:8060000,transactions:32096,capacity:12288000000,memory:52400000},network:{up_mbps:1,down_mbps:4,protocol_version:70016,local_services:['WITNESS','NETWORK_LIMITED','P2P_V2'],local_relay:true,network_active:true},fees:[{target:2,rate:2.109},{target:6,rate:.201},{target:12,rate:.201}]};
const market={enabled:true,eur:80000,updated:new Date().toISOString(),stale:false};
const hist={updated:new Date().toISOString(),stale:false,data:{recent_avg_vb:179.5,recent_count:100,bins:[{label:'< 0,1',vbytes:0,transactions:0},{label:'0,1–< 0,5',vbytes:8060000,transactions:32096}]}};
const peer={updated:new Date().toISOString(),stale:false,data:{median_ping_ms:30,average_age_min:80,versions:[['/Satoshi:32.1.0/',1]],peers:[{id:1,inbound:true,version:'/Satoshi:32.1.0/',network:'ipv4',transport:'v2',ping_ms:30,age_min:80,sent:100,received:200,fee_filter:.1,relaytxes:true,services:['NETWORK_LIMITED','WITNESS'],connection_type:'inbound',synced_blocks:981173,last_transaction:now-120,last_block:null}]}};
context.data={connected:true,snapshot,market,extra:{histogram:hist,peer},peer_relay:{threshold:.1,total:1,low:1,high:0,none:0,off:0,unknown:0,relay_enabled:1,median_filter:.1},history:[{ts:now-60,transactions:31000},{ts:now-30,transactions:32096}],database:{available:true,bytes:10240,limit_bytes:943718400,retention_days:365,interval:15}};
vm.runInContext('selectTab("history");render(data)',context);
assert(nodes.dbstatus.textContent.includes("Messintervall 15 s"));
assert(nodes.btcprice.textContent.includes('80.000,00'));
assert(nodes.avgSource.textContent.includes('180 vB')&&nodes.avgSource.textContent.includes('100'));
assert(nodes.cost2.textContent.includes('380 sat'));
assert(nodes.cost6.textContent.includes('37 sat'));
assert(nodes.totaleur.textContent.includes('1.520,00'));
assert.equal(nodes.histRows.children.length,2);
assert.equal(nodes.peerRows.children.length,1);
assert.equal(nodes.localServices.children.length,3);
assert.equal(nodes.localProtocol.textContent,'70.016');
assert.equal(nodes.localRelay.textContent,'Ja');
assert.equal(nodes.connectionMix.children.length,1);
assert(!nodes.chart.hasAttribute('hidden'),'SVG hidden attribute must be removed after nonempty data');

assert.equal(nodes.relaySummary.children.length,5);
assert.equal(nodes.relayBar.children.length,1);
assert(nodes.relayComparison.textContent.includes('0,1 sat/vB'));
assert.equal(nodes.peerRelayRows.children.length,1);
const relayCells=nodes.peerRelayRows.children[0].children;
assert.equal(relayCells[2].textContent,'0,1');
assert.equal(relayCells[2].className,'filtergood');
assert.equal(relayCells[3].textContent,'An');
assert(relayCells[5].textContent.includes('NETWORK_LIMITED'));
assert(relayCells[6].textContent.includes('981.173'));
assert(relayCells[7].textContent.includes('vor'));
assert.equal(relayCells[8].textContent,'—');
peer.data.peers[0].fee_filter=1;vm.runInContext('render(data)',context);
assert.equal(nodes.peerRelayRows.children[0].children[2].className,'filterhigh');
peer.data.peers[0].fee_filter=0;vm.runInContext('render(data)',context);
assert(nodes.peerRelayRows.children[0].children[2].textContent.includes('kein positiver Filter'));
peer.data.peers[0].fee_filter=.1;

assert(nodes.prunePercent.textContent.includes('89,7'));
context.pastData={points:[{ts:now-120, value:30000},{ts:now-90,value:30500}],resolution:60};
vm.runInContext('past=pastData;chart()',context);
assert(nodes.chart.innerHTML.includes('#a6a2ff')&&nodes.chart.innerHTML.includes('#f7a94d'));
assert(nodes.chart._plot.end-nodes.chart._plot.start<180,'new data must span the chart rather than one hour');
assert(nodes.chartnote.textContent.includes('angepasst'));
vm.runInContext('period="1y";chart()',context);
assert(nodes.chart._plot.end-nodes.chart._plot.start<180,'new data must be visible even for yearly range');
context.windowFrom=now-3600;context.windowTo=now;
const bounds=vm.runInContext('chartBounds([{ts:windowFrom+30},{ts:windowTo-5}],windowFrom,windowTo)',context);
assert(bounds.start===now-3600&&bounds.end===now&&!bounds.zoomed,'full range with sufficient history');
const single=vm.runInContext('chartBounds([{ts:windowTo-2}],windowFrom,windowTo)',context);
assert(single.end-single.start>=60&&single.zoomed&&single.end<=now,'single point has a useful domain');
vm.runInContext('period="1h";past=null;history=[{ts:windowTo-2,transactions:32096}];chart()',context);
assert(nodes.chartnote.textContent.includes('1 Messpunkt')&&nodes.chart.innerHTML.includes('r="4"'));

hist.stale=true;vm.runInContext('render(data)',context);
assert(nodes.avgSource.textContent.includes('gesamter lokaler Mempool'));
assert(nodes.avgSource.textContent.includes('251 vB'));
assert(nodes.cost2.textContent.includes('530 sat'));
market.stale=true;vm.runInContext('render(data)',context);assert(nodes.cost2.textContent.includes('Kurs veraltet'));
context.data.market={enabled:true,eur:null,stale:true};vm.runInContext('render(data)',context);assert(!nodes.cost2.textContent.includes('€'));
context.data.market={enabled:false,eur:null,stale:true};vm.runInContext('render(data)',context);assert(nodes.pricebox.hidden);
context.data.snapshot=null;context.data.history=[];context.data.extra={};vm.runInContext('past=null;render(data)',context);assert(nodes.chart.hasAttribute('hidden'),'SVG hidden attribute must be restored on empty data');
context.data.snapshot=snapshot;context.data.extra={peer};context.data.history=[{ts:now-5,fee2:2.1,up_mbps:1,down_mbps:4,transactions:32096}];
vm.runInContext('selectTab("fees");render(data)',context);
assert(!nodes['page-fees'].hidden&&nodes['page-history'].hidden);
assert(vm.runInContext('!trendCards.fees[0].svg.hasAttribute("hidden")',context));
context.histTrend={points:[{ts:now-90,value:1}],resolution:60};
vm.runInContext('trendCache.set(trendCacheKey(trendRange,"fee2"),{data:histTrend});paintTrends()',context);
assert(vm.runInContext('trendCards.fees[0].svg.innerHTML.includes("#a6a2ff")&&trendCards.fees[0].svg.innerHTML.includes("#f7a94d")',context));
vm.runInContext('selectTab("resources")',context);
assert(!nodes['page-resources'].hidden&&nodes['page-fees'].hidden);
assert(nodes.usageUp.textContent.includes('1 %'));
context.resourceMock={seconds:3600,sent_gb:1.5,received_gb:2,rates:{up:{avg:1,p95:2,peak:3},down:{avg:2,p95:3,peak:4}},hours:[{ts:now-3600,sent_gb:1.5,received_gb:2}],peer_traffic:{seconds:60,sent_block:1000,received_tx:3000}};
vm.runInContext('resourceData=resourceMock;renderResources()',context);
assert(nodes.dayUp.textContent.includes('1,5 GB')&&nodes.msgBars.children.length===5&&nodes.hourPlot.children.length===1);
context.oldSession=now-7200;
context.longPoints={points:[{ts:now-7500,value:1},{ts:now-7100,value:2},{ts:now-3700,value:3},{ts:now-60,value:4}],overview:false,smooth:0};
vm.runInContext('sessionStart=oldSession;history=[];trendRange="24h"',context);
let points=vm.runInContext('trendPoints("fee2",longPoints,Math.floor(Date.now()/1000))',context);
assert.equal(points.old.length,1);assert.equal(points.live.length,3);assert(points.live[0].ts<now-3600);
vm.runInContext('sessionStart=Math.floor(Date.now()/1000)',context);
points=vm.runInContext('trendPoints("fee2",longPoints,Math.floor(Date.now()/1000))',context);
assert.equal(points.live.length,0);assert.equal(points.old.length,4);
vm.runInContext('smoothing=300;history=[{ts:Math.floor(Date.now()/1000)-30,fee2:999}]',context);
points=vm.runInContext('trendPoints("fee2",longPoints,Math.floor(Date.now()/1000))',context);
assert(!points.all.find(p=>p.value===999),"smoothed charts must not mix in raw live points");
assert(vm.runInContext('historyUrl("24h","fee2").includes("smooth=300")',context));
const keys=vm.runInContext('Object.values(trendSpecs).flat().map(x=>x[1])',context);
assert.equal(new Set(keys).size,keys.length,"fixed topical charts must not duplicate metrics");
assert(vm.runInContext('!trendCards.fees[0].select',context));
assert(vm.runInContext('!canJoin({ts:1,db:true},{ts:2000,db:true,gap:true},{overview:true})',context));
assert(vm.runInContext('canJoin({ts:1,db:true},{ts:2000,db:true},{overview:true})',context));
vm.runInContext('smoothing=0;sessionStart=Math.floor(Date.now()/1000)-45;history=[{ts:Math.floor(Date.now()/1000)-30,transactions:100}];period="24h";past={points:[{ts:Math.floor(Date.now()/1000)-30,value:100},{ts:Math.floor(Date.now()/1000)-60,value:90}]};chart()',context);
assert.equal(vm.runInContext('chartPoints.length',context),2,"DB and RAM must not duplicate samples");
assert.equal(vm.runInContext('chartPoints.filter(x=>x.live).length',context),1);
// One browser refresh can include two distinct new 15-second samples.
vm.runInContext('sessionStart=Math.floor(Date.now()/1000)-45;history=[{ts:Math.floor(Date.now()/1000)-30,transactions:100},{ts:Math.floor(Date.now()/1000)-15,transactions:109}];chart()',context);
assert.equal(vm.runInContext('chartPoints.filter(x=>x.live).length',context),2);
assert.equal(vm.runInContext('chartPoints.at(-1).value',context),109);
assert.equal(vm.runInContext('chartPoints.at(-1).ts-chartPoints.at(-2).ts',context),15);

context.blockMock={
  start:now-86400,end:now,latest_sample_ts:now,forecast_status:"ready",coverage_seconds:7200,height_advances:12,interval_count:11,
  last_interval:{ts:now-10,seconds:420},
  mean_interval_seconds:600,median_interval_seconds:600,shortest_interval_seconds:30,longest_interval_seconds:1200,
  empirical_cdf:{count:11,points:[{seconds:30,count:2},{seconds:600,count:6},{seconds:1200,count:10},{seconds:4200,count:11}]},
  forecast:{rate_per_second:1/600,rate_low_per_second:1/900,rate_high_per_second:1/400,mean_seconds:600,median_seconds:600*Math.log(2),p90_seconds:600*Math.log(10),probabilities:[{minutes:60,probability:1-Math.exp(-6)}]},
  points:[{ts:now-90,value:12},{ts:now-10,value:7}],bins:[{label:"< 2 min",count:3}],smooth:0
};
context.data.connected=true;context.data.snapshot=snapshot;
vm.runInContext('selectTab("chain");render(data);blockData=blockMock;renderBlocks()',context);
assert(nodes.blockIntervalLast.textContent.includes("7 min"));
assert(nodes.blockForecastNote.textContent.includes("6 Blöcke/h"));
assert(nodes.blockForecastNote.textContent.includes("10 min"));
assert(nodes.blockForecastNote.textContent.includes("99,75 %"));
assert(nodes.nextBlockMedianWait.textContent.includes("6,9 min"));
assert(nodes.nextBlockP90Wait.textContent.includes("23 min"));
assert(nodes.nextBlockMedian.textContent !== nodes.nextBlockP90.textContent);
assert(nodes.blockForecastSvg.innerHTML.includes('data-series="model"'));
assert(nodes.blockForecastSvg.innerHTML.includes('data-series="empirical"'));
assert(nodes.blockForecastSvg.innerHTML.includes('data-series="rate-band"'));
assert(nodes.blockForecastReadout.textContent.includes("10/11 Abstände"));
assert(nodes.blockForecastReadout.textContent.includes("90,9 %"));
assert(nodes.forecastEmpiricalLabel.textContent.includes("11 Abstände"));
assert.equal(vm.runInContext('forecastTime(75,new Date(2026,11,25,12,0,0).getTime())',context),"12:02");
assert(!nodes.blockForecastSvg.hasAttribute("hidden"));
assert(nodes.blockForecastSvg.innerHTML.includes("#78d6a5"));
assert(nodes.blockPlotSvg.innerHTML.includes("#a6a2ff")&&nodes.blockPlotSvg.innerHTML.includes("#f7a94d"));
assert(!nodes.blockPlotSvg.hasAttribute("hidden"));
vm.runInContext('nodeConnected=false;renderBlocks()',context);
assert(!nodes.blockForecastSvg.hasAttribute("hidden"),"empirical history remains after disconnect");
assert(!nodes.blockForecastSvg.innerHTML.includes('data-series="model"'));
assert(!nodes.blockForecastSvg.innerHTML.includes('data-series="rate-band"'));
assert(nodes.blockForecastSvg.innerHTML.includes('data-series="empirical"'));
assert(nodes.nextBlockMedian.textContent==="—"&&nodes.nextBlockP90.textContent==="—");
assert(nodes.forecastModelLegend.hidden && nodes.forecastUncertaintyLegend.hidden);
assert(!nodes.forecastEmpiricalLegend.hidden);
assert(nodes.blockIntervalLast.textContent.includes("7 min"),"historical data must remain");
assert(vm.runInContext('formatProbability(.999999)==="> 99,99 %"',context));
vm.runInContext('nodeConnected=true;blockData={...blockMock,latest_sample_ts:blockMock.end-181};renderBlocks()',context);
assert(nodes.nextBlockMedian.textContent==="—");
assert(nodes.blockForecastNote.textContent.includes("nicht aktuell"));
assert(!nodes.blockForecastSvg.innerHTML.includes('data-series="model"'));
vm.runInContext('blockData=null;renderBlocks()',context);
assert(nodes.blockForecastSvg.hasAttribute("hidden"));
console.log("PASS: three block KPIs, probability and ECDF curves, counting uncertainty band, tail percentages, clock rounding and stale/offline states.");

// Network comparison: the 30-second browser refresh receives both 15-second samples;
// per-network colours stay consistent and the session boundary changes only the line style.
context.data.connected=true;
context.data.snapshot.network.reachable_networks={
  ipv4:{reachable:true,limited:false},ipv6:{reachable:true,limited:false},
  onion:{reachable:true,limited:false},i2p:{reachable:true,limited:false}
};
context.data.extra.peer.stale=false;
context.data.extra.peer.data.network_summary={
  ipv4:{peers:3,inbound:2,outbound:1,ping_ms:1213,median_ping_ms:1213,down_mbps:1.6,up_mbps:.8,seconds:15,matched:2,complete:false},
  ipv6:{peers:0,inbound:0,outbound:0,ping_ms:null,down_mbps:0,up_mbps:0,seconds:15,matched:0,complete:true},
  onion:{peers:1,inbound:1,outbound:0,ping_ms:3934.6,median_ping_ms:3934.6,down_mbps:.2,up_mbps:.1,seconds:15,matched:1,complete:true},
  i2p:{peers:0,inbound:0,outbound:0,ping_ms:null,down_mbps:null,up_mbps:null,seconds:null,matched:0,complete:false}
};
context.data.network_history=[
  {ts:now-30,net_ipv4_peers:2,net_onion_peers:0,net_ipv6_peers:0,net_i2p_peers:0},
  {ts:now-15,net_ipv4_peers:3,net_onion_peers:1,net_ipv6_peers:0,net_i2p_peers:0,
   net_ipv4_median_ping_ms:1213,net_onion_median_ping_ms:3934.6,
   net_ipv4_up_mbps:0.8,net_ipv4_down_mbps:1.6}
];
context.netPayload={series:{
  net_ipv4_peers:{points:[{ts:now-90,value:1},{ts:now-60,value:2}]},
  net_ipv6_peers:{points:[{ts:now-60,value:0}]},
  net_onion_peers:{points:[{ts:now-60,value:0}]},
  net_i2p_peers:{points:[{ts:now-60,value:0}]}
}};
context.netSession=now-45;
vm.runInContext('smoothing=0;sessionStart=netSession;trendRange="1h";selectTab("network");networkCache.set(networkCacheKey(),{time:Date.now(),data:netPayload});render(data)',context);
assert.equal(nodes.networkDetailRows.children.length,4);
assert.equal(nodes.networkDetailRows.children[0].children[2].textContent,"3");
assert.equal(nodes.networkDetailRows.children[0].children[5].textContent,"1,21 s");
assert.equal(nodes.networkDetailRows.children[2].children[5].textContent,"3,93 s");
assert.equal(nodes.networkComparisons.children.length,2);
assert.equal(nodes.peersComparisons.children.length,0);
assert.deepEqual(Array.from(vm.runInContext('networkChartCards.network.map(c=>c.field)',context)),["down_mbps","up_mbps"]);
assert.equal(vm.runInContext('networkChartCards.network[0].readouts.ipv4.textContent',context),"1,6 Mbit/s");
vm.runInContext('selectTab("peers")',context);
assert(!nodes['page-peers'].hidden&&nodes['page-network'].hidden);
assert.equal(nodes.peersComparisons.children.length,4);
assert.deepEqual(Array.from(vm.runInContext('networkChartCards.peers.map(c=>c.field)',context)),["peers","inbound","outbound","median_ping_ms"]);
assert.equal(vm.runInContext('networkChartCards.peers[3].readouts.onion.textContent',context),"3,93 s");
assert.equal(vm.runInContext('latency(677.2)',context),"677 ms");
assert.equal(vm.runInContext('fmt(1213.56, 2)',context),"1.213,56");
assert.equal(vm.runInContext('trafficRate(0.0008)',context),"0,8 kbit/s");
assert.equal(vm.runInContext('formatMetric("net_ipv4_median_ping_ms", 1213)',context),"1,21 s");
assert.equal(vm.runInContext('formatMetric("net_ipv4_median_ping_ms", 1213, true)',context),"1.213");
assert(nodes.networkDetailRows.children[0].children[6].textContent.includes("≥"));
assert.equal(nodes.networkDetailRows.children[1].children[5].textContent,"—");
assert.equal(nodes.networkDetailRows.children[1].children[6].textContent,"0 Mbit/s");
assert.equal(nodes.networkDetailRows.children[3].children[6].textContent,"—");
assert.equal(vm.runInContext('networkChartCards.peers.length + networkChartCards.network.length',context),6);
assert(vm.runInContext('networkChartCards.peers[0].svg.innerHTML.includes("#68a7ff")&&networkChartCards.peers[0].svg.innerHTML.includes("#b69aff")&&networkChartCards.peers[0].svg.innerHTML.includes("stroke-dasharray")',context));
assert.equal(vm.runInContext('networkChartCards.peers[0].readouts.ipv4.textContent',context),"3");
assert.deepEqual(Array.from(vm.runInContext('pointSeries("net_ipv4_peers",netPayload.series.net_ipv4_peers,netSession-3600,Math.floor(Date.now()/1000)).all.map(p=>p.value)',context)),[1,2,2,3]);
vm.runInContext('selectTab("network");selectTab("peers");smoothing=300',context);
assert.equal(nodes.peersComparisons.children.length,4,"no duplicates on tab switch");
assert.equal(nodes.networkComparisons.children.length,2,"no duplicates on tab switch");
assert.equal(vm.runInContext('pointSeries("net_ipv4_peers",netPayload.series.net_ipv4_peers,netSession-3600,Math.floor(Date.now()/1000)).all.length',context),2);
context.data.extra.peer.stale=true;
vm.runInContext('render(data)',context);
assert.equal(nodes.networkDetailRows.children[0].children[2].textContent,"—");
console.log('PASS: network comparison UI, stable colours, historical/live lines, precise 15-second samples, partial/unknown rates, zero peer counts, shared smoothing and stale state.');
console.log('PASS: observed average transaction size, fallback, EUR, histogram, peer UI, prune meter, live/historical chart colors and empty data');
