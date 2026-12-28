// The gateway owns the queue. Only interpolate between observed positions.
const renderFlow = (() => {
  const byId = id => document.getElementById(id);
  const stage = byId("stage"), tray = byId("parts"), history = byId("decisions");
  let session, picked, snapshot, motion = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  const switchMotion = () => {
    stage.classList.toggle("still", !motion);
    byId("motion").textContent = motion ? "Motion on" : "Motion off";
    byId("motion").setAttribute("aria-pressed", motion);
    if (!motion) tray.getAnimations({subtree:true}).forEach(a => a.cancel());
  };
  switchMotion();
  byId("motion").onclick = () => { motion = !motion; switchMotion(); };
  function detail(){
    const s = snapshot, q = s.queue_ids.indexOf(picked);
    const decision = s.recent_verdicts.find(x => x.part_id === picked);
    const label = q >= 0 ? "Queue position "+(q+1)+" of "+s.queue_depth :
      s.active_job?.part_id === picked ? "Inspection job "+s.active_job.job_id :
      decision ? decision.verdict : "Outside the live window. Check the batch export.";
    byId("detail").textContent = picked == null ? "Select a numbered part to follow its progress." : "Part "+picked+"   /   "+label;
    document.querySelectorAll("#factory [data-part]").forEach(b=>b.setAttribute("aria-pressed",+b.dataset.part===picked));
  }
  function button(id){
    const b = document.createElement("button");
    b.dataset.part = id;
    b.onclick = () => { picked = picked === id ? null : id; detail(); };
    return b;
  }
  return (s,live) => {
    if (session!==s.session) {
      picked=null; session=s.session; tray.replaceChildren(); history.replaceChildren();
    }
    snapshot = s;
    const queue=s.queue_ids||[], recent=s.recent_verdicts||[], cap=s.queue_capacity;
    const moving=live && s.state==="RUNNING" && !s.recovering;
    stage.classList.toggle("moving",moving);
    stage.classList.toggle("scanning",live && !!s.active_job && ["PAUSED","RUNNING"].includes(s.state));
    byId("pressure").textContent = !live ? "Last known position" : s.recovering ? "Holding batch" :
      queue.length+" / "+cap+(queue.length===cap?" · Full":" waiting");
    const slots=byId("slots");
    if(slots.childElementCount!==cap) slots.replaceChildren(...Array.from({length:cap},()=>document.createElement("i")));
    const left = slots.offsetLeft, step=slots.offsetWidth/cap;
    const dock = (stage.clientWidth+left+slots.offsetWidth)/2;
    const positions=new Map(queue.map((id,i)=>[id,left+step*(cap-i-.5)]));
    if(s.active_job) positions.set(s.active_job.part_id,dock);
    const old=new Map([...tray.children].map(b=>[+b.dataset.part,b]));
    for(const [id,x] of positions){
      const b=old.get(id)||button(id);
      const from=b.isConnected ? parseFloat(b.style.left) : left/2;
      old.delete(id);
      if(!b.isConnected) tray.append(b);
      b.textContent=id;
      b.className=x===dock?"testing":"";
      b.title="Part "+id+(x===dock?" · Inspection":" · Waiting");
      b.style.left=x+"px";
      b.style.width=Math.max(14,Math.min(47,step-3))+"px";
      if(moving && motion && from<x) b.animate([{translate:(from-x)+"px 0"},{translate:"0 0"}],{duration:230,easing:"ease-out"});
    }
    old.forEach(b=>b.remove());
    const ids=recent.map(j=>j.part_id+":"+j.verdict).join(",");
    if(history.dataset.ids!==ids){
      history.dataset.ids=ids;
      history.replaceChildren(...recent.slice().reverse().map(j=>{
        const b=button(j.part_id);
        b.textContent=(j.verdict==="PASS"?"✓ ":"× ")+j.part_id;
        b.className=j.verdict;
        b.title="Part "+j.part_id+" · "+j.verdict;
        return b;
      }));
    }
    detail();
  };
})();
window.addEventListener("resize",()=>{if(data)renderFlow(data,online);});

(async function savedResults(){
  const pick=document.getElementById("case"),metric=document.getElementById("metric");
  const names={serial:"USB serial",tcp:"TCP",udp:"UDP",mqtt0:"MQTT 0",mqtt1:"MQTT 1",modbus:"Modbus TCP"};
  async function csv(name){
    const response=await fetch("/static/"+name+".csv");
    if(!response.ok)throw Error(name);
    const [header,...rows]=(await response.text()).trim().split(/\r?\n/);
    return rows.map(row=>Object.fromEntries(header.split(",").map((key,i)=>[key,row.split(",")[i]])));
  }
  const note=document.getElementById("basis");
  try {
    const [totals,cases]=await Promise.all(["protocols","conditions"].map(csv));
    const condition=r=>r.payload_bytes+" B · "+r.requested_hz+" Hz";
    for(const c of new Set(cases.map(condition)))pick.add(new Option(c,c));
    function chart(){
      const key=metric.value;
      pick.disabled=key==="median_recovery_s";
      if(pick.disabled)pick.value="";
      if(key==="mean_goodput_Bps"&&!pick.value)pick.selectedIndex=1;
      pick.options[0].disabled=key==="mean_goodput_Bps";
      pick.options[0].textContent=pick.disabled?"Disconnect runs":"All normal runs";
      const rows=pick.value?cases.filter(r=>condition(r)===pick.value):totals;
      const value=r=>key==="on_time"?100*r[key]/(pick.value?1500:9000):+r[key];
      const max=key==="on_time"?100:Math.max(...rows.map(value));
      document.getElementById("bars").replaceChildren(...rows.map(r=>{
        const row=document.createElement("div"),track=document.createElement("span"),v=document.createElement("i");
        row.append(names[r.protocol],track,value(r).toFixed(pick.disabled?3:2));
        v.style.width=(100*value(r)/max)+"%";track.append(v);
        return row;
      }));
      note.textContent=(pick.disabled?"Median of 18 interruptions":pick.value?"1,500 scheduled records":"9,000 scheduled records")+" per protocol · Original campaign before production TLS";
    }
    pick.onchange=metric.onchange=chart;chart();
    document.dispatchEvent(new CustomEvent("campaignReady",{detail:cases}));
    window.campaignConditions=cases;
  }catch{note.textContent="Saved summaries unavailable. Check the CSV files.";}
})();
