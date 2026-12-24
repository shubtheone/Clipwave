"use strict";
const $ = id => document.getElementById(id);
let video, start = 0, end = 30, drag, loading = false;
const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
const pad = n => String(n).padStart(2, "0");
const clock = n => (n >= 3600 ? Math.floor(n/3600)+":" : "") + pad(Math.floor(n/60)%60)+":"+pad(n%60);
const size = bytes => bytes >= 1e6 ? (bytes/1e6).toFixed(2)+" MB" : Math.round(bytes/1000)+" KB";
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

function hero() {
  // Decorative sound motif, independent of the recording's timeline.
  let bars = "";
  for (let i=0; i<182; i++) {
    const x=7+i*5, t=i/181;
    const envelope = Math.sin(t*Math.PI)**1.3;
    const h = 2+envelope*(7+49*Math.abs(Math.sin(t*25+0.6))**2)*(.41+.59*Math.abs(Math.sin(i*127.1)));
    const color = x>300 && x<620 ? "#bdf779" : "#666c70";
    bars+='<rect x="'+x+'" y="'+(73-h)+'" width="3" height="'+2*h+'" rx="1.5" fill="'+color+'" opacity="'+Math.min(1,.13+envelope*1.55)+'"/>';
  }
  $("wave").innerHTML='<rect x="300" y="8" width="320" height="130" fill="#bdf779" opacity=".055"/>'+bars+
    '<path d="M300 8H620 M300 138H620" stroke="#bdf779" opacity=".35" stroke-width="1"/>'+
    [300,620].map(x=>'<path d="M'+x+' 8v130" stroke="#bdf779"/><rect x="'+(x-7)+'" y="52" width="14" height="42" rx="5" fill="#bdf779"/><path d="M'+(x-2)+' 66v14m4-14v14" stroke="#263819" stroke-width="1.4"/>').join("");
}
hero();
$("help").onclick=()=>$("guide").showModal();
$("thumbnail").onerror=()=>{$("thumbnail").hidden=true;};

async function api(path, data) {
  const response = await fetch("/api/"+path, data ? {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
  } : {});
  const payload=await response.json().catch(()=>({}));
  if (!response.ok) throw Error(typeof payload.detail==="string" ? payload.detail : "The server could not complete the request.");
  return payload;
}
function hideResult() {
  $("ready").hidden=true;
  $("progress").hidden=true;
  if ($("player").hasAttribute("src")) {
    $("player").removeAttribute("src");
    $("player").load();
  }
}
function linked(yes) {
  $("studio").hidden=!yes;
  document.body.classList.toggle("loaded",yes);
}
$("url").oninput=()=>{ linked(false); hideResult(); $("feedback").textContent=""; };
$("url").onpaste = () => setTimeout(()=>{
  if (!loading && $("url").value.trim()) $("lookup").requestSubmit();
}, 0);

$("lookup").onsubmit=async e=>{
  e.preventDefault();
  if (loading) return;
  loading=true;
  const feedback=$("feedback");
  feedback.className="";
  feedback.textContent="Reading video information…";
  linked(false);
  hideResult();
  $("load").disabled=$("url").disabled=true;
  try {
    video=await api("video",{url:$("url").value.trim()});
    feedback.textContent="";
    $("title").textContent=video.title;
    $("author").textContent=video.author;
    $("thumbnail").hidden=false;
    $("thumbnail").src="https://i.ytimg.com/vi/"+video.key+"/mqdefault.jpg";
    $("total").textContent=clock(video.duration);
    $("scale").replaceChildren(...[0,.25,.5,.75,1].map(f=>{
      const span=document.createElement("span");
      span.textContent=clock(Math.floor(f*video.duration));
      return span;
    }));
    $("unit").value="1";
    $("hint").textContent="";
    start=0;
    end=Math.min(30,video.duration,video.limit);
    linked(true);
    draw();
  } catch(error) {
    feedback.className="error";
    feedback.textContent=error.message;
  } finally {
    $("load").disabled=$("url").disabled=loading=false;
  }
};

function draw(skip="") {
  const n=end-start, d=video.duration;
  const a=start/d*100+"%", b=end/d*100+"%";
  $("selection").style.left=$("left").style.left=a;
  $("selection").style.width=n/d*100+"%";
  $("right").style.left=b;
  for(const [id,v,min,max] of [["left",start,Math.max(0,end-video.limit),end-1],["right",end,start+1,Math.min(d,start+video.limit)]]) {
    for (const [k,x] of Object.entries({now:v,min,max,text:clock(v)})) $(id).setAttribute("aria-value"+k,x);
  }
  if(skip!=="start") $("start").value=clock(start);
  if(skip!=="end") $("end").value=clock(end);
  if(skip!=="length") $("length").value=+(n/Number($("unit").value)).toFixed(4);
  $("length").max=Math.min(d-start,video.limit)/Number($("unit").value);
  $("summary").textContent=clock(n)+" · ≈ "+size(n*($("format").value==="mp3"?20000:96000));
  for (const btn of document.querySelectorAll("[data-time]")) {
    const full=btn.dataset.time==="full";
    const seconds=full?d:Number(btn.dataset.time);
    btn.disabled=seconds>video.limit || seconds>(full?d:d-start);
    btn.setAttribute("aria-pressed",seconds===n);
  }
}
function change(a,b,hint="",skip="") {
  hideResult();
  start=a;
  end=b;
  $("hint").textContent=hint;
  draw(skip);
}
function seconds(value) {
  if (!/^\d+(:[0-5]?\d){0,2}$/.test(value.trim())) return NaN;
  return value.trim().split(":").reduce((s,n)=>s*60+Number(n),0);
}
function edit(id, live=false) {
  const value=$(id).value, d=video.duration;
  const t=id==="length" ? Math.round(Number(value)*Number($("unit").value)) : seconds(value);
  if (!Number.isSafeInteger(t) || t<0 || (id==="start" && t>=d) || (id==="end" && t<=start) || (id==="length" && t<1)) {
    if (!live) {
      $("hint").textContent="Enter a valid time inside the video. Clips must be at least one second long.";
      draw();
    }
    return;
  }
  const a=id==="start"?t:start;
  const requested=id==="end"?t:a+(id==="length"?t:end-start);
  const b=Math.min(requested,d,a+video.limit);
  change(a,b,b<requested?"Selection shortened to the available duration or server limit.":"",live?id:"");
}
for(const id of ["start","end","length"]) {
  $(id).onchange=()=>edit(id);
  $(id).onkeydown=e=>{if(e.key==="Enter") $(id).blur();};
}
$("length").oninput=()=>edit("length",true);
$("unit").onchange=()=>draw();
$("format").onchange=$("mode").onchange=()=>change(start,end);
for(const btn of document.querySelectorAll("[data-time]")) btn.onclick=()=>{
  if(btn.dataset.time==="full") change(0,video.duration);
  else change(start,start+Number(btn.dataset.time));
};
function seek(id,n) {
  if(id==="left") change(clamp(n,Math.max(0,end-video.limit),end-1),end);
  else change(start,clamp(n,start+1,Math.min(video.duration,start+video.limit)));
}
for(const id of ["left","right"]) $(id).onkeydown=e=>{
  const step=e.shiftKey?10:1;
  const move={ArrowRight:step,ArrowLeft:-step,ArrowUp:step,ArrowDown:-step,Home:-video.duration,End:video.duration}[e.key];
  if(move) {e.preventDefault();seek(id,(id==="left"?start:end)+move);}
};
function pos(e) {
  const box=$("track").getBoundingClientRect();
  return Math.round(video.duration*(e.clientX-box.left)/box.width);
}
$("track").onpointerdown=e=>{
  if($("controls").disabled) return;
  const n=pos(e);
  let id=e.target.id;
  if(id==="track") {
    const a=clamp(n,0,video.duration-(end-start));
    change(a,a+(end-start));
    id="selection";
  }
  drag={id,n,a:start,b:end};
  $("track").setPointerCapture(e.pointerId);
};
$("track").onpointermove=e=>{
  if(!drag) return;
  const {id,n,a,b}=drag;
  const delta=pos(e)-n;
  if(id==="selection") {
    const shift=clamp(delta,-a,video.duration-b);
    change(a+shift,b+shift);
  } else seek(id,(id==="left"?a:b)+delta);
};
$("track").onlostpointercapture=()=>{drag=null;};

$("export").onclick=async()=>{
  hideResult();
  $("controls").disabled=$("url").disabled=$("load").disabled=true;
  const status=$("progress");
  status.hidden=false;
  status.className="";
  status.textContent="Starting export…";
  try {
    const {id}=await api("clip",{token:video.token,start,seconds:end-start,mode:$("mode").value,format:$("format").value});
    const path="jobs/"+id;
    for (;;) {
      const job=await api(path);
      if(job.state==="failed") throw Error(job.message);
      if(job.state==="ready") {
        status.hidden=true;
        $("ready").hidden=false;
        $("details").textContent=size(job.size)+" · "+(job.warning || (job.restored?"Sidon restored":"Original sound"))+" · Available for 15 min";
        $("player").src="/api/"+path+"/file?inline=true";
        $("save").href="/api/"+path+"/file";
        $("save").download=job.name;
        $("save").textContent="Download "+job.format.toUpperCase();
        $("ready").scrollIntoView({block:"nearest"});
        break;
      }
      status.textContent=job.message+"…";
      await wait(1100);
    }
  } catch(error) {
    status.textContent=error.message;
    status.className="error";
  } finally {
    $("controls").disabled=$("url").disabled=$("load").disabled=false;
  }
};
