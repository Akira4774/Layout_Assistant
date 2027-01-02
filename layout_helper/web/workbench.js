"use strict";
const by = (id) => document.getElementById(id);
const labels = {silk:"丝印",corner:"转角",decouple:"去耦",pair:"差分",ground:"回流"};
const layerNames = {1:"顶层铜",2:"底层铜",3:"顶层丝印",4:"底层丝印",11:"板框",12:"钻孔与多层",48:"顶层器件轮廓",49:"底层器件轮廓"};
const paint = {1:"#ff373e",2:"#397aff",3:"#ffe34d",4:"#58ce60",11:"#f167df",12:"#b9bcc6",48:"#9db6c9",49:"#aa8bc0"};
const layerColor = layer => paint[layer] || "#55a6ba";
const planeOpacity = {1:.66,2:.43};
const highlight = {constraint:"#ff984a", marker:"#161d2a", markerEdge:"#fff4df", focused:"#ffb54e", compare:"#c4dfff"};
const pcbBg = getComputedStyle(document.documentElement).getPropertyValue("--pcb-bg").trim();
const order = {"覆铜":0,"铺铜边界":1,"禁区":2,"板框":3,"轮廓":4,"图形":5,"走线":6,"圆弧":6,"焊盘":7,"过孔":8,"文本":9};
const token = location.hash.slice(1) || sessionStorage.getItem("layout-helper-auth") || "";
if (location.hash) {
  sessionStorage.setItem("layout-helper-auth", token);
  history.replaceState(null, "", location.pathname);
}
const state = {data:null, board:null, preview:null, before:null, after:null, result:null, filter:"all", focus:-1, scale:0, center:[0,0], hidden:new Set(), zones:false, markers:true, busy:false, shapes:new WeakMap()};
const canvas=by("map"), context=canvas.getContext("2d");
const options=()=>({decouple_mm:Number(by("decouple").value),pair_mm:Number(by("pair").value),angle:Number(by("angle").value)});

async function cmd(command, args={}) {
  if (!token) throw Error("此工作台缺少会话凭据，请用启动脚本重新打开链接。");
  const response=await fetch("/command",{method:"POST",headers:{"Content-Type":"application/json","X-Workbench-Token":token},body:JSON.stringify({command,...args})});
  if(response.status===403) throw Error("本机工作台会话已失效，请使用启动脚本重新打开。");
  const reply=await response.json();
  if(!response.ok) throw Error(reply.error || "操作失败");
  return reply.data;
}
function status(text,error=false) { by("status").textContent=text; by("status").classList.toggle("error",error); }
function action(fn, text="正在处理，请稍候…") {
  return async () => {
    if(state.busy) return;
    state.busy=true; status(text); document.body.setAttribute("aria-busy","true");
    try{await fn();}catch(e){status(e.message,true);}finally{state.busy=false;document.body.removeAttribute("aria-busy");}
  };
}
function option(set,value,text) { const o=new Option(text,value); set.add(o); }
function observe(id, fn) { by(id).addEventListener("click",fn); }
function tab(name) {
  for(const b of document.querySelectorAll("[data-tab]")){const on=b.dataset.tab===name; b.setAttribute("aria-pressed",on); by(b.dataset.tab).hidden=!on;}
}
for(const b of document.querySelectorAll("[data-tab]")) b.onclick=()=>tab(b.dataset.tab);
for(const b of document.querySelectorAll("[data-close]")) b.onclick=()=>by(b.dataset.close).close();

function replaceBoard(data) {
  state.data=data; state.board=data.board; state.result=null; state.focus=-1; state.filter="all";
  state.preview=null; state.before=null; state.after=null;
  by("apply").disabled=true; by("preview-info").textContent=""; by("advice").textContent="";
  by("welcome").hidden=true;
  by("source-kind").textContent=data.canvas ? (data.readOnly ? "嘉立创画布 · 只读" : "嘉立创画布 · 试验") : data.readOnly ? "演示板 · 只读" : "本地板卡";
  by("board-name").textContent=data.board.title;
  by("board-path").textContent=data.path;
  by("board-path").title=data.path;
  const files=by("file-choice"), docs=by("document-choice"), snapshots=by("snapshots");
  files.replaceChildren(); docs.replaceChildren(); snapshots.replaceChildren();
  data.files.forEach((f,i)=>option(files,i,f.split(/[\\/]/).at(-1)));
  data.documents.forEach((s,i)=>option(docs,i,s));
  files.hidden=data.files.length<2; files.value=String(data.files.indexOf(data.path));
  docs.hidden=data.documents.length<2; docs.value=String(data.index);
  option(snapshots,"",data.snapshots.length?"选择历史版本":"暂无快照");
  for(const s of data.snapshots) option(snapshots,s,s.replace(/\.epcb2$/,""));
  refreshLayers(); renderResults(); fit();
}
async function open(path,file=0,document=0) {
  const data=await cmd("open",{path,file,document}); replaceBoard(data); by("path").value=path; status("板卡已载入，可检查或预演调整。");
}
function readChooser(mode){return action(async()=>{const path=await cmd("choose",{mode}); if(path) await open(path); else status("未选择工程。");});}
observe("browse",readChooser("file")); observe("welcome-open",readChooser("file")); observe("folder",readChooser("folder"));
observe("demo",action(async()=>{const data=await cmd("demo");replaceBoard(data);by("path").value="";status("演示板已载入，可检查和预演；内置文件不会被写入。");}));
observe("load-path",action(()=>open(by("path").value)));
by("path").addEventListener("keydown",e=>{if(e.key==="Enter") by("load-path").click();});
by("file-choice").onchange=action(()=>open(by("path").value,Number(by("file-choice").value)));
by("document-choice").onchange=action(()=>open(by("path").value,Math.max(0,Number(by("file-choice").value)),Number(by("document-choice").value)));

const night=localStorage.getItem("layout-helper-theme")==="night";
function applyTheme(value){document.documentElement.classList.toggle("night",value); by("theme").textContent=value?"日间外观":"夜间外观";by("theme").setAttribute("aria-pressed",value);draw();}
observe("theme",()=>{const v=!document.documentElement.classList.contains("night");localStorage.setItem("layout-helper-theme",v?"night":"day");applyTheme(v);});
function dimensions(){return [canvas.clientWidth,canvas.clientHeight];}
function fit(){
  if(!state.board)return;
  const [x,y,X,Y]=state.board.bounds, [w,h]=dimensions();
  state.center=[(x+X)/2,(y+Y)/2];state.scale=Math.max(.001,Math.min((w-40)/Math.max(1,X-x),(h-40)/Math.max(1,Y-y)));
  draw();
}
function screen(p){const [w,h]=dimensions();return [w/2+(p[0]-state.center[0])*state.scale,h/2-(p[1]-state.center[1])*state.scale];}
function zoom(f,point){
  if(!state.board)return;
  const [w,h]=dimensions(),[x,y]=point||[w/2,h/2], was=state.scale;
  state.scale=Math.max(.001,Math.min(120,was*f));
  state.center=[state.center[0]+(x-w/2)*(1/was-1/state.scale),state.center[1]-(y-h/2)*(1/was-1/state.scale)];draw();
}
function trace(points,close=false){if(!points.length)return;context.moveTo(...screen(points[0]));for(const p of points.slice(1)) context.lineTo(...screen(p));if(close)context.closePath();}
function map(board) {
  if(!state.shapes.has(board)) {
    // 底层覆铜先绘制，再叠顶层；所有走线与丝印随后绘制，避免被大面积填充淹没。
    const rank = item => item.kind === "覆铜" ? (item.layer === 1 ? -.5 : -1) : order[item.kind] ?? 0;
    state.shapes.set(board,[...board.shapes].sort((a,b)=>rank(a)-rank(b)));
  }
  const [w,h]=dimensions();
  for(const item of state.shapes.get(board)) {
    if(state.hidden.has(item.layer)||(!state.zones && ["铺铜边界","禁区"].includes(item.kind)))continue;
    const color=layerColor(item.layer);
    context.globalAlpha=1; context.strokeStyle=color; context.fillStyle=color;
    context.lineWidth=Math.max(1,item.width*state.scale); context.lineCap="round"; context.lineJoin="round";
    if(item.kind==="文本") {
      const size=item.width*state.scale;
      if(size<3)continue;
      context.save();context.translate(...screen(item.p[0]));context.rotate(-item.angle*Math.PI/180);if(item.layer===4)context.scale(-1,1);
      context.font=`${size}px Microsoft YaHei, sans-serif`;context.textAlign=item.origin.includes("CENTER")?"center":item.origin.includes("RIGHT")?"right":"left";
      context.textBaseline=item.origin.includes("TOP")?"top":item.origin.includes("MIDDLE")?"middle":"bottom";
      item.name.split("\n").forEach((line,i)=>context.fillText(line,0,i*size*1.2));context.restore();
    } else if(item.kind==="过孔") {
      context.beginPath();context.arc(...screen(item.p[0]),Math.max(1,item.width*state.scale/2),0,Math.PI*2);context.fill();
      context.fillStyle=pcbBg;context.beginPath();context.arc(...screen(item.p[0]),Math.max(.5,item.width*state.scale*.22),0,Math.PI*2);context.fill();
    } else {
      context.beginPath();
      const filled=["焊盘","覆铜","图形"].includes(item.kind);
      for(const ring of item.rings.length?item.rings:[item.p]) trace(ring,filled||item.rings.length>0);
      if(filled){context.globalAlpha=item.kind==="覆铜" ? (planeOpacity[item.layer] ?? .36) : 1; context.fill("evenodd");}
      else {if(item.kind==="禁区"){context.setLineDash([5,4]);context.strokeStyle=highlight.constraint;context.lineWidth=1;}context.stroke();context.setLineDash([]);}
    }
  }
  context.globalAlpha=1;
  if(state.markers && state.result && board===state.board && !state.after) {
    state.result.findings.forEach((f,i)=>{
      if(state.filter!=="all" && f.module!==state.filter)return;
      const [x,y]=screen(f.at);if(x<0||x>w||y<0||y>h)return;
      context.fillStyle=i===state.focus?highlight.focused:highlight.marker;context.strokeStyle=highlight.markerEdge;context.lineWidth=i===state.focus?3:1.5;
      context.beginPath();context.arc(x,y,i===state.focus?9:5,0,Math.PI*2);context.fill();context.stroke();
    });
  }
}
function draw(){
  const [w,h]=dimensions(), ratio=window.devicePixelRatio||1;
  if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);}
  context.setTransform(ratio,0,0,ratio,0,0);context.clearRect(0,0,w,h);
  by("compare").hidden=!(state.before&&state.after);
  if(!state.board)return;
  if(state.before&&state.after){
    const edge=w*Number(by("split").value)/100;
    for(const [left,width,board] of [[0,edge,state.before],[edge,w-edge,state.after]]){
      context.save();context.beginPath();context.rect(left,0,width,h);context.clip();map(board);context.restore();
    }
    context.strokeStyle=highlight.compare;context.lineWidth=2;context.beginPath();context.moveTo(edge,0);context.lineTo(edge,h);context.stroke();
  }else map(state.board);
}
new ResizeObserver(draw).observe(canvas);
let drag;
canvas.onpointerdown=e=>{if(!state.board||e.button!==0)return;canvas.setPointerCapture(e.pointerId);drag={at:[e.offsetX,e.offsetY],start:state.center, moved:false};};
canvas.onpointermove=e=>{if(!drag)return;const dx=e.offsetX-drag.at[0],dy=e.offsetY-drag.at[1];if(Math.hypot(dx,dy)>3)drag.moved=true;
  if(drag.moved){state.center=[drag.start[0]-dx/state.scale,drag.start[1]+dy/state.scale];draw();}};
canvas.onpointerup=e=>{if(!drag)return;const moved=drag.moved;drag=null;if(moved||!state.markers||state.after||!state.result)return;
  let best=-1,d=11;state.result.findings.forEach((f,i)=>{if(state.filter!=="all"&&f.module!==state.filter)return;const [x,y]=screen(f.at);const n=Math.hypot(e.offsetX-x,e.offsetY-y);if(n<d){best=i;d=n;}});if(best>=0){tab("checks");selectFinding(best,false);by("findings").querySelector("[aria-pressed=true]")?.scrollIntoView({block:"nearest"});}};
canvas.onpointercancel=()=>{drag=null;};
canvas.addEventListener("wheel",e=>{if(state.board){e.preventDefault();zoom(e.deltaY<0?1.15:1/1.15,[e.offsetX,e.offsetY]);}},{passive:false});
canvas.onkeydown=e=>{if(e.key==="+")zoom(1.25);if(e.key==="-")zoom(.8);if(e.key==="0")fit();};
observe("fit",fit);observe("plus",()=>zoom(1.25));observe("minus",()=>zoom(.8));by("split").oninput=draw;
observe("end-compare",()=>{state.before=state.after=null;draw();});

function refreshLayers(){
  const parent=by("layer-list");parent.replaceChildren();
  const check=(name,on,change,color)=>{
    const label=document.createElement("label"), box=document.createElement("input");
    label.className="check"; box.type="checkbox"; box.checked=on;
    box.onchange=()=>{change(box.checked);draw();}; label.append(box);
    if(color){
      const swatch=document.createElement("span"); swatch.className="layer-swatch";
      swatch.setAttribute("aria-hidden","true"); swatch.style.backgroundColor=color; label.append(swatch);
    }
    label.append(name); parent.append(label);
  };
  const ids=[...new Set(state.board?.shapes.map(s=>s.layer)||[])].sort((a,b)=>a-b);
  for(const layer of ids) check(layerNames[layer]||`内层 ${layer}`,!state.hidden.has(layer),on=>on?state.hidden.delete(layer):state.hidden.add(layer),layerColor(layer));
  check("约束区域与铺铜边界",state.zones,on=>{state.zones=on;}); check("检查标记",state.markers,on=>{state.markers=on;});
}
observe("layers",()=>{refreshLayers();by("layer-dialog").showModal();});
function selectFinding(i,move=true){state.focus=i;if(move){state.center=state.result.findings[i].at;state.scale=Math.max(state.scale,.9);}renderResults(); if(move) by("findings").querySelector("[aria-pressed=true]")?.focus({preventScroll:true});draw();}
function renderResults(){
  const r=state.result, filters=by("filters"), list=by("findings"), ms=by("measurements");
  filters.replaceChildren();list.replaceChildren();ms.replaceChildren();by("pair-list").hidden=!r?.pairs.length;by("notices").textContent=r?r.notices.join("\n"):"";
  const components=by("components");components.replaceChildren();
  for(const c of r?.components ?? []){
    if(c.role==="其他")continue;
    const ref=c.schematic_ref && c.schematic_ref!==c.ref ? `${c.ref}（原理图 ${c.schematic_ref}）` : c.ref;
    const pins=c.power_inputs.map(p=>`${p.pin||"?"} ${p.inferred?"按网名推断":p.name} → ${p.net}${p.pads.length>1?`（${p.pads.length} 个焊盘）`:""}`);
    const item=document.createElement("p");
    const title=[ref,c.role,c.regulator,c.name].filter(Boolean).join(" · ");
    item.textContent=[title,...pins].join("\n");components.append(item);
  }
  by("component-list").hidden=!components.children.length;
  by("count").textContent=r?`共 ${r.findings.length} 条复核项`:"尚无检查结果";
  if(!r)return;
  for(const [key,name] of Object.entries({all:"全部",...labels})){
    const b=document.createElement("button"); b.textContent=`${name} ${key==="all"?r.findings.length:r.counts[key]}`;b.setAttribute("aria-pressed",state.filter===key);
    b.onclick=()=>{state.filter=key;state.focus=-1;renderResults();draw();};filters.append(b);
  }
  r.findings.forEach((f,i)=>{
    if(state.filter!=="all"&&f.module!==state.filter)return;
    const b=document.createElement("button"), title=document.createElement("b"), detail=document.createElement("small");b.className="finding";
    title.textContent=`${i+1} · ${f.title}`;detail.textContent=`${labels[f.module]}｜${f.detail}`;b.setAttribute("aria-pressed",state.focus===i);b.append(title,detail);b.onclick=()=>selectFinding(i);list.append(b);
  });
  if(!list.children.length) list.textContent="当前筛选无标记。";
  for(const p of r.pairs){const item=document.createElement("p");item.textContent=`${p.positive} / ${p.negative}：${p.plus_mm} / ${p.minus_mm} 毫米，差 ${p.delta_mm} 毫米（${p.measurement}）${p.endpoints?` · ${p.endpoints.join(" → ")} · 全网 ${p.plus_total_mm} / ${p.minus_total_mm} 毫米`:""}`;ms.append(item);}
}
observe("audit",action(async()=>{state.result=await cmd("audit",{options:options()});state.filter="all";state.focus=-1;renderResults();draw();status("检查已完成，点击条目定位。 ");}));
for(const b of document.querySelectorAll("[data-edit]"))b.onclick=action(async()=>{
  state.preview=null; by("apply").disabled=true; state.before=state.after=null; draw();
  const p=await cmd("preview",{action:b.dataset.edit});state.preview=p;
  by("preview-info").textContent=[`${p.title}：修改 ${p.updated} 个 / 新增 ${p.created} 个`,...p.notes].join("\n");
  state.before=p.after?state.board:null;state.after=p.after;by("split").value=50;by("apply").disabled=!p.after || state.data.readOnly;draw();status(p.after?"预演已就绪，原始工程未改动。":"没有符合条件的变更。");
});
observe("apply",action(async()=>{
  if(!state.preview?.after)return;
  if(!confirm("确认执行官方格式复核并写回？系统会先备份原内容。完成后仍需在嘉立创中运行电气规则检查。")){status("取消写回。");return;}
  const before=state.board, result=await cmd("apply"); replaceBoard(result);state.before=before;state.after=state.board;draw();status(`${result.canvas?"编辑器已接受变更，请在嘉立创检查并保存。":"写回成功。"} 备份：${result.backup}`);
}));
observe("snapshot",action(async()=>{const name=by("snapshots").value;if(!name)throw Error("请先选择快照版本");state.before=await cmd("snapshot",{name});state.preview=null;by("apply").disabled=true;state.after=state.board;draw();status("正在查看快照与当前版差异。");}));
observe("restore",action(async()=>{const name=by("snapshots").value;if(!name)throw Error("请先选择快照版本");if(!confirm("确定恢复旧版？当前板会另存为新快照。")){status("已取消。");return;}const result=await cmd("snapshot",{name,restore:true});replaceBoard(result);status(`已恢复。备份：${result.backup}`);}));
observe("export",action(async()=>{const filename=by("report-path").value.trim()||await cmd("choose",{mode:"html"});if(!filename){status("已取消导出。");return;}const compare=by("report-compare").checked;status(`报告已保存：${await cmd("export",{filename,compare})}`);}));
observe("validate",action(async()=>{await cmd("validate");status("官方文件格式复核通过；仍需执行电气规则检查。");}));
observe("doctor",action(async()=>{const r=await cmd("doctor");status(r?.connected?`已连接嘉立创：${r.bridgeVersion}`:"没有检测到编辑器连接。");}));
async function listSessions(){const entries=await cmd("sessions"), sel=by("sessions");sel.replaceChildren();
  for(const s of entries){const id=s.sessionId??s.id??s.session;if(id!=null)option(sel,String(id),[s.title||s.windowTitle||"嘉立创画布", s.path||s.projectPath||String(id).slice(0,8)].join(" · "));}
  if(!sel.length)option(sel,"","未发现会话");status(sel.value?"已列出编辑器会话。":"没有可用会话，请先在嘉立创打开 PCB。");
}
observe("connect",action(async()=>{by("canvas-dialog").showModal();await listSessions();}));
observe("refresh-sessions",action(listSessions));
observe("read-canvas",action(async()=>{const session=by("sessions").value;if(!session)throw Error("没有可用会话");const r=await cmd("attach",{session});replaceBoard(r);by("path").value="";by("canvas-dialog").close();status(r.readOnly?"已读取当前画布。此模式默认仅供检查和预演。":"已读取当前画布。写回前会检查画布是否被修改。");}));
cmd("profiles").then(p=>{const list=by("profiles");list.replaceChildren();for(const name of Object.keys(p))option(list,name,name);list.onchange=()=>{by("endpoint").value=p[list.value][0];by("model").value=p[list.value][1];by("key").value="";by("consent").checked=false;};}).catch(()=>{});
observe("ask",action(async()=>{
  const endpoint=by("endpoint").value.trim(), consent=by("consent").checked, prompt=by("prompt").value;
  if(!endpoint){const edit=[["标脚","labels"],["脚位","labels"],["倒角","chamfer"],["过孔","vias"],["重排","silk"],["整理字符","silk"]].find(([term])=>prompt.includes(term));
    if(edit){tab("changes");setTimeout(()=>document.querySelector(`[data-edit="${edit[1]}"]`).click(),0);return;}}
  const text=await cmd("advise",{prompt,endpoint,consent,model:by("model").value,key:by("key").value});by("advice").textContent=text;status(endpoint?"模型建议已返回；请核对检查证据。":"离线规则建议已生成。");
}));
applyTheme(night);
if(!token) status("请通过启动脚本打开本机工作台链接。",true);
