const updateResults = (() => {
  const $ = id => document.getElementById(id);
  const names = {serial:"USB serial", tcp:"TCP", udp:"UDP", mqtt0:"MQTT QoS 0", mqtt1:"MQTT QoS 1", modbus:"Modbus TCP"};
  function node(tag, text="", cls=""){
    const n=document.createElement(tag);
    n.textContent=text; n.className=cls;
    return n;
  }
  function button(text, action){
    const b=node("button",text); b.onclick=action; return b;
  }
  const fmt = n => n==null?"—":n.toFixed(2);
  const description = r => names[r.protocol]+" · "+r.payload_bytes+" B · "+r.requested_hz+" Hz";
  // One bar per valid response, ordered by arrival. Preserve the wire sequence number.
  function graph(root, points, deadline, legacy=false){
    root.className="rtt";
    const title=node("h3","How long did each reply take?");
    title.append(node("small",points.length?points.length+" replies · oldest to newest":"Waiting for valid replies"));
    root.replaceChildren(title,node("div","Round-trip time is the wait from sending a request to receiving its reply. Shorter bars are faster.","hint"));
    if(!points.length)return;
    const sorted=points.map(p=>p.ms).sort((a,b)=>a-b), n=points.length;
    const median=(sorted[Math.floor(n/2)]+sorted[Math.floor((n-1)/2)])/2;
    const peak=sorted[n-1], slow=points.find(p=>p.ms===peak), late=points.filter(p=>p.ms>deadline).length;
    const summary=node("div","","windowStats");
    summary.append(node("span","Median "+fmt(median)+" ms"),node("span","Slowest "+fmt(peak)+" ms · #"+slow.seq),
      node("span",late?late+" late · "+deadline+" ms limit":"All within "+deadline+" ms",late?"over":"ok"));
    const unit=10**Math.floor(Math.log10(Math.max(peak,.001)/4));
    const step=[1,1.5,2,2.5,3,4,5,6,8,10].find(a=>a*unit*4>=peak)*unit;
    const top=step*4;
    const plot=node("div","","plot"), readout=node("div","","readout");
    plot.tabIndex=0; plot.setAttribute("role","slider");
    plot.setAttribute("aria-label","Inspect round-trip times in arrival order");
    plot.setAttribute("aria-valuemin","1");plot.setAttribute("aria-valuemax",n);
    for(let i=0;i<=4;i++){
      const line=node("div","","tick");
      line.style.bottom=i*25+"%";line.append(node("span",String(+(step*i).toPrecision(4))));
      plot.append(line);
    }
    plot.append(node("span","ms","axisUnit"));
    if(top>=deadline){
      const limit=node("div","","limit");limit.style.bottom=100*deadline/top+"%";
      limit.append(node("span",deadline+" ms deadline"));plot.append(limit);
    }
    const bars=points.map((p,i)=>{
      const bar=node("div","", "sample"+(p.ms>deadline?" overdue":""));
      bar.style.height=100*p.ms/top+"%";
      if(p===slow)bar.classList.add("peak");
      plot.append(bar);
      if(i===0 || i===n-1 || (n>=10 && i%Math.ceil((n-1)/4)===0 && i<n-1-n*.12)){
        const label=node("span","#"+p.seq,"seq");
        label.style.left=100*(i+.5)/n+"%";plot.append(label);
      }
      return bar;
    });
    let index;
    function inspect(i){
      bars[index]?.classList.remove("chosen");
      index=Math.max(0,Math.min(i,n-1));bars[index].classList.add("chosen");
      const p=points[index], delta=deadline-p.ms;
      const message=(legacy?"Reply in window #":"Record #")+p.seq+" · "+fmt(p.ms)+" ms · "+fmt(Math.abs(delta))+" ms "+(delta<0?"late":"before deadline");
      readout.textContent=message;
      plot.setAttribute("aria-valuenow",index+1);plot.setAttribute("aria-valuetext",message);
    }
    plot.onpointerdown=plot.onpointermove=e=>{
      const rect=plot.getBoundingClientRect();inspect(Math.floor(n*(e.clientX-rect.left)/rect.width));
    };
    plot.onkeydown=e=>{
      const move={ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:n-1};
      if(Object.hasOwn(move,e.key)){e.preventDefault();inspect(move[e.key]);}
    };
    inspect(points.indexOf(slow));
    root.append(summary,plot,readout,node("small",legacy?"# shows the position in this window. This gateway does not send CSV sequence numbers.":"Hover, tap or use ← → to inspect a record. # is its CSV sequence number. Missing replies have no bar."));
  }

  let lastCounts={}, lastTest;
  function signals(m,active){
    const root=$("exchange");
    if(!m.protocol){root.replaceChildren();lastCounts={};return;}
    const mb=m.protocol==="modbus", mqtt=m.protocol.startsWith("mqtt"), serial=m.protocol==="serial";
    const target=serial?"ESP32 A":"ESP32 B";
    const steps=mb?[["FC16 write",m.modbus_writes],["Write confirmed",m.modbus_reads],["FC03 read",m.modbus_reads],["Valid ATR reply",m.unique_valid]]:
      [[mqtt?"Request publish":serial?"SLIP request":m.protocol==="udp"?"Datagram sent":"TCP request",m.sends],
       [mqtt?"Valid reply via broker":"Valid ATR reply",m.unique_valid]];
    if(lastTest!==m.test_id)lastCounts={};
    lastTest=m.test_id;
    const row=node("div","","signals");
    steps.forEach(([name,count],i)=>{
      const cell=node("div",name,i%2?"back":"outbound");
      cell.append(node("strong",(i%2?"← ":"→ ")+count));
      if(active && count>(lastCounts[name]??0))cell.classList.add("pulse");
      lastCounts[name]=count;row.append(cell);
    });
    root.replaceChildren(node("h3",names[m.protocol]+" · Gateway ⇄ "+(mqtt?"broker ⇄ ":"")+target),row,
      node("small","→ From gateway   ·   ← To gateway   ·   Counters update every 5 records."+(mb?" Each confirmed write starts one read.":"")));
  }

  let runs=[], page=0, selected, compare, cases=window.campaignConditions||[], revision=0, current={}, connected=false;
  const tabs=[...$("views").children];
  function view(i){
    tabs.forEach((b,j)=>{b.setAttribute("aria-pressed",i===j);$(b.getAttribute("aria-controls")).hidden=i!==j;});
    if(i===2)compareWith(compare||runs[0]);
  }
  tabs.forEach((b,i)=>b.onclick=()=>view(i));
  function compareWith(r){
    const box=$("compareRun");box.replaceChildren();
    if(!r)return;
    const match=cases.find(c=>c.protocol===r.protocol && +c.payload_bytes===r.payload_bytes && +c.requested_hz===r.requested_hz);
    box.append(node("h3",description(r)+" · "+r.id.slice(0,8)));
    if(!match || r.fault!=="normal" || !r.paced || r.planned!==500 || r.deadline_ms!==500){
      box.append(node("small","Choose a normal, paced 500-record run with a matching campaign condition for a direct comparison."));return;
    }
    const table=node("div","","pair");
    for(const cells of [["Metric","Selected run","Campaign · 3 runs"],["P95 delay (ms)",fmt(r.p95_ms),fmt(+match.p95_ms)],
      ["On time (%)",fmt(100*r.on_time/r.planned),fmt(100*match.on_time/1500)],["Goodput (B/s)",fmt(r.goodput_Bps),fmt(+match.mean_goodput_Bps)]]){
      for(const text of cells)table.append(node("span",text));
    }
    box.append(table,node("small","Same protocol, payload and requested rate. Lower P95 is faster. Campaign runs remain in their original totals."));
  }
  document.addEventListener("campaignReady",e=>{cases=e.detail;compareWith(compare||runs[0]);});
  function details(box,r,caption){
    box.replaceChildren(node("h3",caption+" · "+description(r)));
    if(r.id)box.append(node("small",new Date(r.saved).toLocaleString()+" · "+r.fault+" · Rep "+r.repetition+" · "+(r.campaign?"Campaign":"Outside campaign")+" · "+r.id));
    const metrics=node("div","","resultMetrics");
    for(const [key,val] of [["On time",r.on_time+" / "+r.planned],["Mean (ms)",fmt(r.mean_ms)],["P95 (ms)",fmt(r.p95_ms)],["Late",r.late],
      [r.id?"Missing":"Awaiting / lost",r.id?r.missing:r.sent_unique-r.unique_valid],["Corrupt",r.corrupted]]){
      const item=node("div",key);item.append(node("strong",val));metrics.append(item);
    }
    box.append(metrics);
    if(!r.id)return;
    const actions=node("div","","actions"),base="/api/benchmark/history/"+r.id+"/";
    for(const kind of ["summary","records","events"]){
      const a=node("a",kind[0].toUpperCase()+kind.slice(1)+" CSV ↓");a.href=base+kind;actions.append(a);
    }
    actions.append(button("Compare run",()=>{
      compare=r;view(2);
      const pick=$("case");$("metric").value="p95_ms";
      pick.value=r.payload_bytes+" B · "+r.requested_hz+" Hz";pick.dispatchEvent(new Event("change"));
      $("history").scrollIntoView();
    }));
    const target=node("div");
    const inspect=button("Inspect replies",async()=>{
      if(target.childElementCount){target.hidden=!target.hidden;inspect.textContent=target.hidden?"Inspect replies":"Hide replies";return;}
      inspect.disabled=true;
      try{
        const res=await fetch(base+"records");
        if(!res.ok)throw Error();
        const rows=(await res.text()).trim().split(/\r?\n/).slice(1).map(line=>line.split(","))
          .filter(c=>c[3] && c[5]).sort((a,b)=>+a[3]-b[3]).map(c=>({seq:+c[1],ms:+c[5]}));
        const chart=node("div"), controls=node("div","","actions");
        let start=Math.max(0,rows.length-60);
        const back=button("Earlier",()=>{start=Math.max(0,start-60);paint();});
        const next=button("Later",()=>{start=start===0?(rows.length%60||60):start+60;paint();});
        const pos=node("span");controls.append(back,pos,next);
        function paint(){
          const end=start===0?(rows.length%60||Math.min(rows.length,60)):start+60;
          graph(chart,rows.slice(start,end),r.deadline_ms);back.disabled=!start;next.disabled=end===rows.length;
          pos.textContent=rows.length?(start+1)+"–"+end+" of "+rows.length:"No replies";
        }
        paint();target.replaceChildren(chart,controls);inspect.textContent="Hide replies";
      }catch{target.textContent="Records unavailable.";}finally{inspect.disabled=false;}
    });
    actions.append(inspect);box.append(actions,target);
  }

  function list(){
    const q=$("runSearch").value.trim().toLowerCase(), protocol=$("transportFilter").value, source=$("originFilter").value;
    const subset=runs.filter(r=>(!protocol||r.protocol===protocol)&&(!source||r.campaign===(source==="original"))&&(r.id.includes(q)||r.fault.includes(q)));
    const start=page*8;
    $("runList").replaceChildren(...subset.slice(start,start+8).map(r=>{
      const b=button("",()=>{selected=r;details($("selectedRun"),r,"Selected");list();$("selectedRun").scrollIntoView({block:"nearest"});});
      b.append(node("span",new Date(r.saved).toLocaleString()),node("strong",description(r)),node("span",r.fault+" · "+r.id.slice(0,8)),
        node("span",r.on_time+"/"+r.planned+" on time"),node("span","P95 "+fmt(r.p95_ms)+" ms"));
      b.setAttribute("aria-pressed",selected?.id===r.id);return b;
    }));
    $("olderBack").disabled=!page;$("olderNext").disabled=start+8>=subset.length;
    $("pageInfo").textContent=subset.length?(start+1)+"–"+Math.min(start+8,subset.length)+" of "+subset.length:"No matching runs";
  }
  for(const [id,name] of Object.entries(names))$("transportFilter").add(new Option(name,id));
  for(const id of ["transportFilter","originFilter","runSearch"])$(id).oninput=()=>{page=0;selected=null;$("selectedRun").replaceChildren();list();};
  $("olderBack").onclick=()=>{page--;list();};$("olderNext").onclick=()=>{page++;list();};
  function latest(){
    const b=current;
    if(["starting","running"].includes(b.status)){
      if(b.stats?.protocol)details($("latest"),b.stats,(connected?"Running":"Disconnected")+" · "+b.seq+"/"+b.total);
      else $("latest").textContent="Preparing hardware…";
    }else{
      if(runs.length)details($("latest"),runs[0],"Latest completed");
      else $("latest").textContent=$("versionWarning").hidden?"No completed hardware benchmarks yet.":"Saved history unavailable on this gateway.";
      if(b.status==="aborted")$("latest").prepend(node("p","Last attempt stopped · "+(b.error||"Cancelled")));
    }
  }
  async function refresh(){
    const rev=++revision;
    try{
      const res=await fetch("/api/benchmark/history",{cache:"no-store"});
      if(rev!==revision)return;
      if(res.status===404){
        $("versionWarning").hidden=false;
        $("versionWarning").textContent="An older gateway is running. When idle, stop it with Ctrl+C in its terminal, restart it and reload this page for benchmark logs and Run History.";
        $("historyError").textContent="Run History requires a gateway restart. Completed results are still saved on disk.";
        $("latest").textContent="Saved history unavailable on this gateway.";
        return;
      }
      if(!res.ok)throw Error();
      const data=await res.json();if(rev!==revision)return;
      $("versionWarning").hidden=true;runs=data;page=0;$("savedCount").textContent=runs.length+" saved hardware runs";
      $("historyError").textContent="";list();latest();compareWith(compare||runs[0]);
    }catch{$("historyError").textContent="History unavailable. Refresh from Run History.";}
  }
  $("reloadRuns").onclick=refresh;refresh();
  let lastKey, completed, held=false;
  function paintLive(){
    const b=current;
    const samples=b.samples||[];
    const legacy=!Array.isArray(b.sample_ids)||b.sample_ids.length!==samples.length;
    graph($("latency"),samples.map((ms,i)=>({ms,seq:legacy?i+1:b.sample_ids[i]})),b.stats?.deadline_ms||500,legacy);
  }
  function hold(value){
    held=value;
    $("holdChart").textContent=held?"Resume chart":"Pause chart";
    $("holdChart").setAttribute("aria-pressed",held);
    $("holdNote").textContent=held?"Chart paused at "+current.seq+" records. Live counters continue.":"Only the chart pauses. The benchmark keeps running.";
    if(!held)paintLive();
  }
  $("holdChart").onclick=()=>hold(!held);

  return (b,online,visible)=>{
    const key=[visible,online,b.status,b.stats?.test_id,b.seq,b.run_id].join("/");
    if(key===lastKey)return;
    lastKey=key;current=b;connected=online;
    if(b.run_id && completed!==b.run_id){completed=b.run_id;refresh();}
    else latest();
    if(!visible)return;
    signals(b.stats||{},online&&b.status==="running");
    const canHold=b.status==="running"&&b.samples?.length>0;
    $("holdControls").hidden=!canHold;
    if(!canHold || !held)hold(false);
  };
})();

