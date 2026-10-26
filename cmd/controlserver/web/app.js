"use strict";
const $=(s,r=document)=>r.querySelector(s), esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const api=async(p,o)=>{const r=await fetch("/api"+p,o);let j=null;try{j=await r.json()}catch(e){}return {ok:r.ok,status:r.status,j}};
const post=(p,b)=>api(p,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b||{})});
const cls=s=>({PASS:"PASS",FAIL:"FAIL","NOT RUN":"NOTRUN","NOT VERIFIED":"NOTRUN"}[s]||"NOTRUN");
let CFG=null,timer=null,sel=null;
function setNav(){document.querySelectorAll("nav a").forEach(a=>a.classList.toggle("on",a.hash===(location.hash||"#dashboard")))}
async function route(){clearInterval(timer);setNav();CFG=CFG||(await api("/config")).j;const h=(location.hash||"#dashboard").slice(1).split("/")[0];
 ({dashboard,run:runPage,progress,results,diagnostics}[h]||dashboard)()}
addEventListener("hashchange",route);route();

async function dashboard(){
 const m=$("#main");m.innerHTML=`<div class=card><h2>${esc(CFG.project)}</h2><p>Build <b>${esc(CFG.app_version)}</b> · CometBFT <b>${esc(CFG.canonical.COMETBFT_VERSION)}</b> · Go <b>${esc(CFG.canonical.GO_VERSION)}</b> · chain <b>${esc(CFG.canonical.CHAIN_ID)}</b> · dependency/config fingerprint <code>${esc(CFG.dependency_config_fingerprint)}</code> · runner <b>${esc(CFG.runner)}</b></p>
 <p class=mut>Initial Synchrony (canonical, all modes): MessageDelay ${esc(CFG.canonical.INITIAL_MESSAGE_DELAY_MS)} ms / Precision ${esc(CFG.canonical.INITIAL_PRECISION_MS)} ms. Adaptive bounds ${esc(CFG.canonical.ADAPTIVE_MESSAGE_DELAY_MIN_MS)}–${esc(CFG.canonical.ADAPTIVE_MESSAGE_DELAY_MAX_MS)} ms / ${esc(CFG.canonical.ADAPTIVE_PRECISION_MIN_MS)}–${esc(CFG.canonical.ADAPTIVE_PRECISION_MAX_MS)} ms. Packet loss is not latency injection.</p></div><div id=tb class=card>loading testbed…</div><div id=act class=card></div>
 <div class=card><h2>Links</h2><a href="#run">Run an experiment</a> · <a href="#results">Results</a> · <a href="#diagnostics">Validation status</a> · setup instructions: README.md / RESEARCH_RUNBOOK.md · validation: VALIDATION_REPORT.md</div>`;
 const tick=async()=>{const t=(await api("/testbed")).j;if(!t)return;const modes=[...new Set(t.validators.filter(v=>v.up).map(v=>v.controller_mode))];
  $("#tb").innerHTML=`<h2>Testbed <span class=tag>queried ${esc(t.queried_utc)}</span></h2><p><b class=${t.online==7?"ok":t.online?"warn":"bad"}>${t.online}/7 validators online</b> · controller mode: <b>${esc(modes.join(", ")||"n/a (testbed offline)")}</b></p>
  <table><tr><th>#</th><th>state</th><th>height</th><th>catching up</th><th>chain</th><th>effective MessageDelay / Precision (RPC /consensus_params, independently read)</th></tr>${t.validators.map(v=>`<tr><td>${v.index}</td><td class=${v.up?"ok":"bad"}>${v.up?"online":"offline"}</td><td>${esc(v.height)}</td><td>${v.up?v.catching_up:""}</td><td>${esc(v.chain_id)}</td><td>${v.rpc_effective_message_delay_ms!=null?v.rpc_effective_message_delay_ms+" ms / "+v.rpc_effective_precision_ms+" ms":""}</td></tr>`).join("")}</table>`;
  const r=(await api("/runs")).j;$("#act").innerHTML=r&&r.active?`<h2>Active experiment</h2><b>${esc(r.active.mode)}/${esc(r.active.run_id)}</b> — ${r.active.done?"finished (exit: "+(esc(r.active.exit_error)||"0")+")":"running"} · <a href="#progress">progress</a>`:`<h2>Active experiment</h2>none`};
 tick();timer=setInterval(tick,3000)}

async function runPage(){
 const d=CFG.defaults;$("#main").innerHTML=`<div class=card><h2>Configure experiment</h2><p class=mut>Defaults come from the canonical configuration served by the backend. All values are validated server-side; the browser never supplies shell text.</p>
 <div class=grid><div><label>Mode</label><select id=mode>${CFG.modes.map(x=>`<option>${x}</option>`).join("")}</select></div><div><label>Run ID</label><input id=rid value="run-${new Date().toISOString().slice(0,10).replace(/-/g,"")}-01"></div>
 <div><label>Run class</label><select id=cls>${CFG.classes.map(x=>`<option ${x==d.class?"selected":""}>${x}</option>`).join("")}</select></div><div><label>Seed</label><input id=seed type=number value=${d.seed}></div>
 <div><label>Max in-flight requests</label><input id=mif type=number value=${d.max_in_flight}></div><div><label>Tx size (bytes)</label><input id=txb type=number value=${d.tx_size_bytes}></div></div>
 <h3>Workload phases (start s : end s : TPS)</h3><div id=ph></div><button class=sec id=addph>+ phase</button>
 <h3>Fault: 20% P2P packet loss on validators 5 and 6 (not latency injection)</h3><label><input type=checkbox id=fault ${d.fault?"checked":""} style="width:auto"> inject</label><div class=grid><div><label>Fault start (s)</label><input id=fs type=number value=${d.fault_start_s}></div><div><label>Fault end (s)</label><input id=fe type=number value=${d.fault_end_s}></div></div>
 <button id=bval class=sec>Validate configuration</button><button id=bpre class=sec>Run preflight checks</button><button id=bgo>Start experiment</button><div id=out></div></div>`;
 const ph=$("#ph"),addPh=(s,e,t)=>{
   const r=document.createElement("div");
   r.className="phase-row";
   r.style.cssText="display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:10px;align-items:center;margin-bottom:10px";
   r.innerHTML=`<input class=ps type=number min=0 step=any aria-label="Phase start seconds" value=${s}><input class=pe type=number min=0 step=any aria-label="Phase end seconds" value=${e}><input class=pt type=number min=1 step=1 aria-label="Phase target TPS" value=${t}><button type=button class=sec data-remove-phase>Remove</button>`;
   r.querySelector("[data-remove-phase]").onclick=()=>{
     if(ph.children.length<=1){
       $("#out").innerHTML='<p class=warn>At least one workload phase is required.</p>';
       return;
     }
     r.remove();
     $("#out").innerHTML="";
   };
   ph.appendChild(r);
 };
 d.phases.forEach(p=>addPh(p.start_s,p.end_s,p.tps));
 $("#addph").onclick=()=>{addPh(0,20,50);$("#out").innerHTML="";};
 const body=()=>({mode:$("#mode").value,run_id:$("#rid").value,class:$("#cls").value,seed:+$("#seed").value,max_in_flight:+$("#mif").value,tx_size_bytes:+$("#txb").value,fault:$("#fault").checked,fault_start_s:+$("#fs").value,fault_end_s:+$("#fe").value,
   phases:[...ph.children].map(r=>({start_s:+$(".ps",r).value,end_s:+$(".pe",r).value,tps:+$(".pt",r).value}))});
 $("#bval").onclick=async()=>{const r=(await post("/validate",body())).j;$("#out").innerHTML=r.valid?`<p class=ok>Configuration valid.</p><pre>${esc(r.resolved_command.join(" "))}</pre>`:`<p class=bad>Invalid:</p><ul>${r.errors.map(e=>"<li>"+esc(e)+"</li>").join("")}</ul>`};
 $("#bpre").onclick=async()=>{const r=(await post("/preflight")).j;$("#out").innerHTML=`<p class=${r.all_pass?"ok":"bad"}>Preflight ${r.all_pass?"PASSED":"FAILED"} (${esc(r.ran_utc)})</p><table>${r.checks.map(c=>`<tr><td class=${cls(c.status)}>${c.status}</td><td>${esc(c.name)}</td><td class=mut>${esc(c.detail)}</td></tr>`).join("")}</table>`};
 $("#bgo").onclick=async()=>{if(!confirm("Start a FRESH experiment now? It creates new isolated validator state."))return;const r=await post("/runs",body());if(r.ok){sel=r.j.mode+"/"+r.j.run_id;location.hash="#progress"}else $("#out").innerHTML=`<p class=bad>Not started:</p><ul>${(r.j.errors||["error"]).map(e=>"<li>"+esc(e)+"</li>").join("")}</ul>`}}

async function progress(){
 $("#main").innerHTML=`<div id=pg class=card>loading…</div><div id=pt class=card></div>`;
 const tick=async()=>{const rs=(await api("/runs")).j;if(!rs)return;let key=rs.active?rs.active.mode+"/"+rs.active.run_id:sel;if(!key){$("#pg").innerHTML="No active or selected run. Start one from <a href='#run'>Run experiment</a>.";return}
  const [mode,id]=key.split("/");const r=(await api(`/runs/${mode}/${id}`)).j,tb=(await api("/testbed")).j;if(!r||r.error){$("#pg").innerHTML=`Run ${esc(key)} has no artifacts yet (starting…).`;return}
  const st=r.status||{},failed=st.stage==="failed",done=st.stage==="complete";const el=st.t0_epoch?Math.max(0,Date.now()/1e3-st.t0_epoch):0;const ts=r.traffic_stats;
  $("#pg").innerHTML=`<h2>${esc(key)} <span class=tag>${esc(st.run_class||"")}</span></h2><p>Stage: <b class=${failed?"bad":done?"ok":"warn"}>${esc(st.stage)}</b> ${failed?"— failed at <b>"+esc(st.failed_stage)+"</b>: "+esc(st.error):""} <span class=mut>(status updated ${esc(st.updated_utc)})</span></p>
  <table><tr><th>validators ready</th><td>${esc(st.validators_ready)}/7</td><th>elapsed since T0</th><td>${el.toFixed(0)} s / planned ${esc(st.planned_duration_s)} s</td></tr>
  <tr><th>chain height (live)</th><td>${tb?esc(tb.validators.filter(v=>v.up).map(v=>v.height).sort().pop()||"offline"):""}</td><th>fault</th><td>${st.fault_planned?"planned (20% packet loss, validators 5,6) — events: "+((r.fault_events||[]).filter(e=>/FAULT_/.test(e)).length)+" logged":"none"}</td></tr>
  <tr><th>traffic (final, from traffic_manifest)</th><td>${ts?`attempted ${ts.attempted}, accepted ${ts.http_200}, other HTTP ${ts.http_other}, errors ${ts.errors}, client-skipped ${ts.skipped_max_in_flight}`:"not finished yet"}</td><th>verification</th><td class=${cls(r.verification)}>${esc(r.verification)}${r.verified_updates!=null?" ("+r.verified_updates+" updates verified)":""}</td></tr>
  <tr><th>validity</th><td colspan=3>${r.valid===true?'<span class=valid>VALID</span>':r.valid===false?'<span class=invalid>INVALID</span>: '+esc((r.invalid_reasons||[]).join("; ")):'<span class=warn>NOT CLASSIFIED</span>'}</td></tr></table>`;
  $("#pt").innerHTML=`<h2>Fault events</h2><pre>${esc((r.fault_events||["(none logged yet)"]).join("\n"))}</pre><button class=sec id=stop ${rs.active&&!rs.active.done?"":"disabled"}>Stop experiment safely</button> <a href="#results/${mode}/${id}">view results</a>`;
  const b=$("#stop");if(b)b.onclick=async()=>{if(confirm("Stop? The run will be marked failed and its faults/validators cleaned up."))await post("/stop")}};
 tick();timer=setInterval(tick,2000)}

function lineChart(title,src,series,xs,opts={}){ // series:[{name,color,y:[...],step}]
 const W=720,H=230,P={l:56,r:12,t:22,b:34};const all=series.flatMap(s=>s.y).filter(v=>v!=null&&!isNaN(v));if(!all.length||!xs.length)return `<div class=chartbox><b>${esc(title)}</b><div class=mut>No data available for this chart.</div></div>`;
 const x0=Math.min(...xs),x1=Math.max(...xs),y0=opts.y0!=null?opts.y0:Math.min(...all),y1=Math.max(...all)*(opts.pad||1.05)||1;const X=v=>P.l+(v-x0)/(x1-x0||1)*(W-P.l-P.r),Y=v=>H-P.b-(v-y0)/((y1-y0)||1)*(H-P.t-P.b);
 let g=`<svg viewBox="0 0 ${W} ${H}" width="100%"><rect x=0 y=0 width=${W} height=${H} fill=#fff stroke=#d9dde3 />`;
 if(opts.fault&&opts.fault[0]!=null){g+=`<rect x=${X(Math.max(x0,opts.fault[0]))} y=${P.t} width=${Math.max(0,X(Math.min(x1,opts.fault[1]))-X(Math.max(x0,opts.fault[0])))} height=${H-P.t-P.b} fill=#fdecea />`}
 for(let i=0;i<=4;i++){const v=y0+(y1-y0)*i/4;g+=`<line x1=${P.l} x2=${W-P.r} y1=${Y(v)} y2=${Y(v)} stroke=#eef0f3 /><text x=${P.l-4} y=${Y(v)+3} text-anchor=end>${(+v.toPrecision(3))}</text>`}
 for(let i=0;i<=4;i++){const v=x0+(x1-x0)*i/4;g+=`<text x=${X(v)} y=${H-P.b+14} text-anchor=middle>${(+v.toPrecision(4))}</text>`}
 g+=`<text x=${(W+P.l)/2} y=${H-4} text-anchor=middle>${esc(opts.xl||"seconds since schedule T0")}</text><text x=10 y=${H/2} transform="rotate(-90 10 ${H/2})" text-anchor=middle>${esc(opts.yl||"")}</text>`;
 series.forEach((s,k)=>{let d="",px=null,py=null;xs.forEach((x,i)=>{const y=s.y[i];if(y==null||isNaN(y))return;if(d===""){d=`M${X(x)} ${Y(y)}`}else if(s.step){d+=` L${X(x)} ${py} L${X(x)} ${Y(y)}`}else d+=` L${X(x)} ${Y(y)}`;py=Y(y)});
  g+=`<path d="${d}" fill=none stroke="${s.color}" stroke-width=1.6 ${s.dash?'stroke-dasharray="5 3"':""} />`;g+=`<text x=${P.l+8+k*150} y=${14} fill="${s.color}">━ ${esc(s.name)}</text>`});
 return `<div class=chartbox><b>${esc(title)}</b>${g}</svg><div class=src>Source: ${esc(src)}${opts.fault&&opts.fault[0]!=null?" · shaded = fault window (P2P packet loss)":""}</div></div>`}
const num=v=>v===""||v==null?null:+v;

async function results(){
 const parts=(location.hash.split("/"));const m=$("#main");
 if(parts.length>=3)return resultDetail(parts[1],parts[2]);
 const rs=(await api("/runs")).j;
 m.innerHTML=`<div class=card><h2>Runs</h2><p class=mut>Pilot, smoke and research runs are listed separately and are never pooled. Invalid runs stay visible with their reasons.</p><table><tr><th>run</th><th>mode</th><th>class</th><th>seed</th><th>heights</th><th>accepted / committed-unique tx</th><th>verification</th><th>validity</th><th>fault</th><th>config hash</th></tr>
 ${rs.runs.map(r=>{const ts=r.traffic_stats;return `<tr><td><a href="#results/${r.mode}/${r.run_id}">${esc(r.run_id)}</a><div class=mut>${esc(r.location||"")}</div></td><td>${r.mode}</td><td>${esc(r.run_class||"historical/unknown")}</td><td>${esc(r.seed??"")}</td><td>${esc(r.start_height??"")}–${esc(r.end_height??"")}</td><td>${ts?ts.http_200:"?"} / ${r.committed_unique_txs??"?"}</td><td class=${cls(r.verification)}>${esc(r.verification)}</td><td>${r.valid===true?'<span class=valid>valid</span>':r.valid===false?'<span class=invalid>INVALID</span> '+esc((r.invalid_reasons||[]).join("; ")):'<span class=warn>not classified</span>'}</td><td>${esc(r.fault_model||"")}</td><td><code>${esc((r.config_hash||"").slice(0,10))}</code></td></tr>`}).join("")||"<tr><td colspan=10>No runs found.</td></tr>"}</table></div>
 <div class=card><h2>Across-run analysis</h2><p class=mut>Authoritative statistics are produced by <code>scripts/aggregate_runs.py</code> (experimental unit = one whole run; valid runs of the selected class only).</p>
 <select id=ac>${CFG.classes.map(c=>`<option>${c}</option>`).join("")}</select><button id=ar class=sec>Run analysis</button><div id=ag></div></div>`;
 const show=async()=>{const a=(await api("/aggregate?class="+$("#ac").value)).j;$("#ag").innerHTML=!a.available?`<p class=warn>${esc(a.note)}</p>`:`<p>${esc(a.verdict)}</p><table><tr><th>mode</th><th>n valid</th><th>metric</th><th>mean ± sd</th><th>median</th><th>95% CI</th><th>vs fixed (Hedges g, perm. p)</th></tr>${a.rows.map(r=>`<tr><td>${esc(r.mode)}</td><td>${r.n}</td><td>${esc(r.metric)}</td><td>${r.mean==null?"":(+r.mean.toPrecision(4))+" ± "+(r.sd==null?"n/a":(+r.sd.toPrecision(3)))}</td><td>${r.median==null?"":+r.median.toPrecision(4)}</td><td>${r.ci95?`[${+r.ci95[0].toPrecision(4)}, ${+r.ci95[1].toPrecision(4)}]`:"n/a"}</td><td>${r.hedges_g_vs_fixed==null?"":(+r.hedges_g_vs_fixed.toPrecision(3))+", p="+(+r.perm_p_vs_fixed.toPrecision(3))}</td></tr>`).join("")}</table>`};
 $("#ac").onchange=show;$("#ar").onclick=async()=>{await post("/analysis/run?class="+$("#ac").value);show()};show()}

async function resultDetail(mode,id){
 const m=$("#main");const r=(await api(`/runs/${mode}/${id}`)).j,d=(await api(`/runs/${mode}/${id}/data`)).j;if(!r||r.error){m.innerHTML="Unknown run.";return}
 const rows=d.rows||[];const xs=rows.map(x=>num(x.seconds_since_start));const col=c=>rows.map(x=>num(x[c]));const fw=d.fault_window_s;const so=d.source||"";
 const upd=rows.filter(x=>x.update_decided==="true");const bins={};upd.forEach(x=>{const b=Math.floor(num(x.seconds_since_start)/10)*10;bins[b]=(bins[b]||0)+1});const bx=Object.keys(bins).map(Number).sort((a,b)=>a-b);
 m.innerHTML=`<p><a href="#results">← all runs</a></p><div class=card><h2>${esc(mode)} / ${esc(id)} <span class=tag>${esc(r.run_class||"unknown class")}</span> ${r.valid===true?'<span class=valid>VALID</span>':r.valid===false?'<span class=invalid>INVALID</span>':'<span class=warn>NOT CLASSIFIED</span>'}</h2>
 ${(r.invalid_reasons||[]).length?`<p class=bad>${esc(r.invalid_reasons.join("; "))}</p>`:""}${(r.warnings||[]).length?`<p class=warn>Warnings: ${esc(r.warnings.join("; "))}</p>`:""}
 <table><tr><th>seed</th><td>${esc(r.seed)}</td><th>config hash</th><td><code>${esc(r.config_hash)}</code></td><th>genesis</th><td><code>${esc((r.genesis_hash||"").slice(0,16))}</code></td></tr><tr><th>source sha256</th><td colspan=2><code>${esc((r.source_sha256||"").slice(0,16))}</code></td><th>fault</th><td colspan=2>${esc(r.fault_model)}</td></tr>
 <tr><th>verification</th><td class=${cls(r.verification)}>${esc(r.verification)}</td><th>verified updates</th><td>${esc(r.verified_updates??"")}</td><th>testbed</th><td>${esc(r.testbed)}</td></tr></table>
 <p>Downloads: ${(r.files||[]).map(f=>`<a href="/api/runs/${mode}/${id}/files/${f}">${f}</a>`).join(" · ")}</p></div>
 <div class=card>${lineChart("Effective MessageDelay: target vs RPC-verified vs app bookkeeping",so,[{name:"target (decided by controller)",color:"#98a2b3",y:col("target_message_delay_ms"),dash:1},{name:"app bookkeeping effective",color:"#f79009",y:col("app_bookkeeping_effective_message_delay_ms"),step:1,dash:1},{name:"RPC-verified effective",color:"#0a7a3d",y:col("rpc_verified_effective_message_delay_ms"),step:1}],xs,{yl:"ms",fault:fw})}
 ${lineChart("Effective Precision: target vs RPC-verified vs app bookkeeping",so,[{name:"target",color:"#98a2b3",y:col("target_precision_ms"),dash:1},{name:"app bookkeeping effective",color:"#f79009",y:col("app_bookkeeping_effective_precision_ms"),step:1,dash:1},{name:"RPC-verified effective",color:"#0a7a3d",y:col("rpc_verified_effective_precision_ms"),step:1}],xs,{yl:"ms",fault:fw})}
 ${lineChart("Entropy / controller signals (application telemetry)",so,[{name:"HC (raw)",color:"#98a2b3",y:col("hc")},{name:"Hs (smoothed)",color:"#2457c5",y:col("hs")},{name:"HL",color:"#b54708",y:col("hl")},{name:"HR",color:"#6941c6",y:col("hr")}],xs,{yl:"entropy [0,1]",y0:0,fault:fw})}
 ${lineChart("Block interval (consensus-latency proxy; block timestamps via RPC)",so,[{name:"block_interval_s",color:"#0a7a3d",y:col("interval_s")}],xs,{yl:"seconds",y0:0,fault:fw})}
 ${lineChart("Committed transactions per second (per block; committed ≠ accepted)",so,[{name:"throughput_tps",color:"#2457c5",y:col("realized_tps")}],xs,{yl:"tx/s",y0:0,fault:fw})}
 ${lineChart("Controller Synchrony updates decided (count per 10 s) — each takes effect at H+1",so,[{name:"updates / 10 s",color:"#b42318",y:bx.map(b=>bins[b])}],bx,{yl:"updates",y0:0,fault:fw})}
 ${lineChart("Commit round per block (round changes)",so,[{name:"round_used",color:"#6941c6",y:col("round_used")}],xs,{yl:"round",y0:0,fault:fw})}
 <p class=src>Missing values are shown as gaps; nothing is interpolated. Total updates decided: ${upd.length}.</p></div>
 <div class=card><h2>Fault events</h2><pre>${esc((r.fault_events||["(none)"]).join("\n"))}</pre></div>`}

async function diagnostics(){
 const d=(await api("/diagnostics")).j;
 $("#main").innerHTML=`<div class=card><h2>Verification &amp; diagnostics</h2><p class=mut>A check that has not run says NOT RUN. Evidence comes from files written by <code>scripts/run_all_checks.sh</code>, <code>scripts/lifecycle_test.sh</code> and run verifiers.</p>
 <table><tr><th>check</th><th>status</th><th>source</th><th>detail</th></tr>${d.checks.map(c=>`<tr><td>${esc(c.name)}</td><td class=${cls(c.status)}>${esc(c.status)}</td><td class=mut>${esc(c.source)} ${esc(c.when||"")}</td><td>${esc(c.detail||"")}</td></tr>`).join("")}</table></div>`}
