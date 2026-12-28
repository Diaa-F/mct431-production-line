const el = id => document.getElementById(id);
const show = (id, value) => { el(id).textContent = value; };
let data, busy = false, online = false, lastUpdate = 0;
let frozen = false;
function forecast(){
  const f = el("settings").elements;
  const [count,n,k]=["target_count","rule_N","rule_K"].map(key=>f[key].valueAsNumber);
  if(![count,n,k].every(Number.isInteger)||n<1||count<1||k<0) return show("forecast","Check the rule settings");
  const rejected=Math.floor((count+k)/n)-Math.floor(k/n);
  show("forecast", "Expected   ·   "+(count-rejected)+" accepted   /   "+rejected+" rejected");
}
el("settings").oninput=forecast;
forecast();
el("filter").oninput=()=>draw();
el("freeze").onclick=()=>{
  frozen=!frozen;
  show("freeze",frozen?"Resume log":"Freeze log");
  draw();
};
function draw() {
  const s = data || {};
  const state = online ? s.state : "Offline";
  document.body.dataset.state = state;
  show("state", state);
  show("gateway", online ? "Connected" : "Offline");
  show("source", s.source === "production" ? "Hardware" : s.source === "simulation" ? "Simulation" : "");
  for (const [id, linked] of [["a", s.esp32_a_connected], ["b", s.esp32_b_connected]]) {
    show(id, online && linked ? "Connected" : "Offline");
    el(id).classList.toggle("ok", online && linked);
  }
  const fault = state === "FAULT";
  const paused = state === "PAUSED";
  const running = state === "RUNNING";
  show("notice", !online ? "Gateway offline. Displayed values may be stale." :
    s.recovering ? s.fault_reason + ". Batch held. Waiting for both stations to restore progress." :
    fault ? (s.fault_reason || "Batch fault") + ". Check station links, then reset." :
    !s.ready ? "Waiting for fresh heartbeats from both stations." :
    paused ? "Paused. The current inspection may finish." :
    running ? "Production running. Settings are locked for this batch." :
    s.target_count && s.inspected_count === s.target_count ? "Batch complete. Results are ready to export." : "Both stations are ready.");
  el("fields").disabled = busy || running || paused || fault;
  el("start").disabled = busy || state !== "IDLE" || !s.ready;
  el("toggle").disabled = busy || !(running || paused);
  el("stop").disabled = busy || !(running || paused || fault);
  show("toggle", paused ? "Resume" : "Pause");
  show("stop", s.recovering ? "Cancel batch" : fault ? "Reset fault" : "Stop");
  if (!data) return;
  drawBenchmark(s);
  renderFlow(s,online);
  if (running || paused) for (const input of el("fields").elements) input.value = s[input.name];
  show("batch", s.batch_id ? "Batch " + s.batch_id + " · Target " + s.target_count : "No batch");
  for (const [id, key] of Object.entries({produced:"produced", inspected:"inspected", passed:"accepted", failed:"rejected"}))
    show(id, s[key + "_count"]);
  el("queue").max = s.queue_capacity;
  el("queue").value = s.queue_depth;
  show("depth", s.queue_depth + " / " + s.queue_capacity);
  const j = s.active_job || s.last_job;
  show("job", j ? (s.active_job ? "Job " : "Last job ") + j.job_id + " · Part " + j.part_id + (j.verdict ? " · " + j.verdict : "") : "Waiting for a job");
  document.querySelectorAll("li").forEach((row,i) => {
    const key = ["delivery","acceptance","completion"][i];
    row.classList.toggle("ok", Boolean(j?.[key]));
    row.textContent = (j?.[key] ? "✓ " : "") + key[0].toUpperCase() + key.slice(1);
  });
  el("export").hidden = !online || !s.inspected_count;
  const count=s.inspected_count||0, target=s.target_count||0;
  const pct=v=>Math.min(100,100*(v||0)/(target||1))+"%";
  show("percent",Math.round(parseFloat(pct(count)))+"%");
  show("summary",target?count+" of "+target+" inspected":"Awaiting first batch");
  el("good").style.width=pct(s.accepted_count);
  el("bad").style.width=pct(s.rejected_count);
  show("channel",online&&s.inspection_tls?"Mutual TLS":"Wi-Fi TCP");
  show("route",online && s.inspection_peer ? s.inspection_route+" · "+s.inspection_peer : "Route unavailable");
  show("power","Inspection · "+(online?s.inspection_power||"Unknown":"Offline"));
  show("firmware",online&&s.inspection_tls&&s.firmware_slot?"Firmware · "+s.firmware_slot:"Firmware unavailable");
  show("fresh",online&&s.tcp_heartbeat_age_s!=null?"B heartbeat · "+s.tcp_heartbeat_age_s.toFixed(1)+" s ago":"No B heartbeat");
  if(online&&s.inspection_power==="Sensor fault") show("notice","Inspection sensor fault. Clear the fault to restore the station.");
  forecast();
  if(frozen) return;
  const query=el("filter").value.trim().toLowerCase();
  const logs = s.recent_logs.filter(line=>line.toLowerCase().includes(query)).join("\n") || (query?"No matching events":"No events yet");
  if (el("log").textContent !== logs) {
    show("log",logs);
    el("log").scrollTop = el("log").scrollHeight;
  }
}
async function command(name, values = {}) {
  if (!online || busy) return;
  busy = true;
  show("error","");
  draw();
  try {
    const response = await fetch("/api/" + name, {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({...values,command_id:data.next_command_id})});
    const result = await response.json();
    if (result.status) data = result.status;
    if (!result.success) show("error", response.status === 422 ? "Check the entered values." : "Command rejected. See the event log.");
  } catch { show("error","No reply. Check the gateway state before retrying."); }
  finally { busy = false; draw(); }
}
el("settings").onsubmit = event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.target));
  for (const key in values) values[key] = Number(values[key]);
  command("start",values);
};
el("toggle").onclick = () => command(data.state === "PAUSED" ? "resume" : "pause");
el("stop").onclick = () => {
  if (data.state === "FAULT" && !data.recovering) return command("stop");
  el("confirm").returnValue = "";
  el("confirm").showModal();
};
el("confirm").onclose = () => { if (el("confirm").returnValue === "yes") command("stop"); };
function connect() {
  const ws = new WebSocket("wss://" + location.host + "/ws");
  const watchdog = setInterval(() => {
    if (online && Date.now() - lastUpdate > 6500) {
      online = false;
      draw();
      ws.close();
    }
  }, 1000);
  ws.onmessage = event => { data = JSON.parse(event.data); online = true; lastUpdate = Date.now(); draw(); };
  ws.onclose = async () => {
    clearInterval(watchdog); online = false; draw();
    try {
      if ((await fetch("/api/status")).status===401) return location.replace("/login");
    } catch {}
    setTimeout(connect,1500);
  };
}
function nav() {
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("active", a.hash === (location.hash || "#line")));
}
window.onhashchange = nav;
nav();
connect();
function drawBenchmark(s) {
  const b=s.benchmark||{}, active=["starting","running"].includes(b.status);
  const visible=s.mode==="benchmark";
  document.body.classList.toggle("benchmark",visible);
  el("mode").value=s.mode;
  el("mode").disabled=!online || active || s.state!=="IDLE" || busy;
  el("bench").hidden=!visible;
  show("heading",visible?"Benchmark":"Production");
  document.querySelector('nav a[href="#line"]').textContent=visible?"Benchmark":"Production";
  document.title=(visible?"Benchmark":"Production")+" · MCT431";
  const net=document.querySelector(".path span:last-of-type");
  net.textContent=visible?"Wi-Fi":"Wi-Fi TCP";
  updateResults(b,online,visible);
  if(!visible)return;
  show("state",online?(b.status||"idle").toUpperCase():"Offline");
  show("notice",!online?"Gateway offline":b.error || (!s.ready?"Waiting for station heartbeats.":"Production is locked during benchmark mode."));
  el("begin").disabled=!online || !s.ready || active;
  el("cancel").disabled=!online || !active;
  el("options").disabled=active;
  el("done").value=b.seq||0;
  show("phase",(b.seq||0)+" / 500");
  const m=b.stats||{};
  if(m.protocol)show("phase",m.protocol.toUpperCase()+" · "+m.payload_bytes+" B · "+m.requested_hz+" Hz · "+(b.seq||0)+"/500");
  const fields={"On time":"on_time","Rate (msg/s)":"achieved_hz","Mean (ms)":"mean_ms","P95 (ms)":"p95_ms","Jitter (ms)":"jitter_ms","Goodput (B/s)":"goodput_Bps","Late":"late","Corrupt":"corrupted"};
  el("stats").replaceChildren(...Object.entries(fields).map(([label,key])=>{
    const node=document.createElement("div"),v=document.createElement("strong");
    node.textContent=label;
    v.textContent=m[key]==null?"—":Number(m[key].toFixed(2)).toLocaleString();
    node.append(v);return node;
  }));
  el("links").hidden=!b.run_id;
}
async function change(path,body) {
  try {
    const response=await fetch("/api/"+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const value=await response.json();
    if(!response.ok)throw Error(value.detail);
    data=value;draw();
  } catch(e){draw();show("notice",e.message);}
}
el("mode").onchange=e=>change("mode",{mode:e.target.value});
el("experiment").onsubmit=e=>{
  e.preventDefault();
  const args=Object.fromEntries(new FormData(e.target));
  for(const name of ["rate","size","repetition"])args[name]=Number(args[name]);
  change("benchmark",args);
};
el("cancel").onclick=()=>change("benchmark/cancel",{});
