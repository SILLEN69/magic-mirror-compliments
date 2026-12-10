"use strict";

const $ = (selector) => document.querySelector(selector);
const panel = $(".panel");
const overlay = $(".traffic-layer");
const heat = $(".heat");
const bar = $(".heat-fill");
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
const svgNS = "http://www.w3.org/2000/svg";
const colors = { normal: "#76a7ff", slow: "#ffb65a", jam: "#ff716d" };
let state = null;
let lastTraffic = null;
let animation;

function set(el, value) {
  if (el.textContent !== String(value)) el.textContent = value;
}
function element(tag, attributes, content) {
  const el = document.createElementNS(svgNS, tag);
  for (const [name,value] of Object.entries(attributes)) el.setAttribute(name,value);
  if (content) el.textContent=content;
  overlay.append(el);
  return el;
}
function drawTraffic(data) {
  overlay.replaceChildren();
  if (!data) return;
  for (const segment of data.segments) {
    if (!colors[segment.level] || !/^[-0-9., ]{3,30000}$/.test(segment.points)) continue;
    element("polyline", {points:segment.points,fill:"none",stroke:colors[segment.level],
      "stroke-width":segment.level==="normal"?6:8,"stroke-linecap":"round","stroke-linejoin":"round"});
  }
  const used=[];
  for (const marker of data.hotspots || []) {
    const {x,y,level,road} = marker;
    if (!colors[level] || !Number.isFinite(x) || !Number.isFinite(y) || x<0 || x>560 || y<0 || y>590) continue;
    let right = x>255;
    if (used.some(m=>Math.abs(m.y-y)<44 && m.right===right)) right=!right;
    const labelX = right ? 371 : 19;
    let labelY = Math.min(553,Math.max(42,y+(right?17:-15)));
    if (used.some(m=>Math.abs(m.y-labelY)<34 && m.right===right)) labelY=Math.min(553,labelY+36);
    used.push({y:labelY,right});
    const ink=colors[level];
    element("path", {d:`M${x},${y} L${right?labelX-7:181},${labelY+3}`,fill:"none",stroke:ink,"stroke-width":"1.2"});
    element("circle",{cx:x,cy:y,r:9.5,fill:"none",stroke:ink,"stroke-width":1.6});
    const label={x:labelX,y:labelY,"paint-order":"stroke fill",stroke:"#090e14","stroke-width":"3.3",
      "stroke-linejoin":"round","font-family":"Roboto Condensed, Arial, sans-serif"};
    element("text",{...label,fill:ink,"font-size":16,"font-weight":"600"},String(road).slice(0,22));
    element("text",{...label,y:labelY+17,fill:"#d9e1ea","font-size":14},level==="jam"?"Kö":"Långsam sträcka");
  }
}

function heatClock(now) {
  const info=state.heat;
  const extra=info.running?Math.max(0,Math.min(now,state.expires)-state.ts):0;
  return Math.min(info.total,info.elapsed+extra);
}
function setBar() {
  animation?.cancel();
  const info=state.heat;
  const now=Date.now()/1000;
  const from=info.total?heatClock(now)/info.total:0;
  const to=info.total?heatClock(state.expires)/info.total:0;
  bar.style.transform=`scaleX(${from})`;
  if (info.running && !reduceMotion.matches && to>from) {
    animation=bar.animate([{transform:`scaleX(${from})`},{transform:`scaleX(${to})`}],
      {duration:Math.max(1,(state.expires-now)*1000),easing:"linear",fill:"forwards"});
  }
}
function tick() {
  const now=Date.now()/1000;
  if (!state?.active || now>=state.expires) {
    panel.hidden=true;
    animation?.cancel();
    return;
  }
  const heatInfo=state.heat;
  if (heatInfo.running) {
    const left=Math.max(0,Math.ceil(heatInfo.total-heatClock(now)));
    set($(".heat-time"),`${Math.floor(left/60)}:${String(left%60).padStart(2,"0")}`);
  }
  const trafficStatus=$("#traffic-status");
  if (state.traffic_at) {
    const age=Math.max(0,Math.floor((now-state.traffic_at)/60));
    const trafficLine=state.traffic_note?"Senast uppdaterad": "Trafik uppdaterad";
    set(trafficStatus,age?`${trafficLine} för ${age} min sedan`:`${trafficLine} nyss`);
  }
}

window.addEventListener("message", (event) => {
  if (event.origin!==window.location.origin || event.source!==window.parent || event.data?.type!=="halltrafik-state") return;
  state=event.data.state;
  if (!state?.active || state.expires<=Date.now()/1000) { tick(); return; }
  panel.hidden=false;
  set($("#departure"),state.departure_text);
  set($("#school"),state.school_text);
  set($("#parking"),`+${state.parking}`);
  set($("#drive"),state.traffic?.drive_minutes??state.planned_drive);
  set($("#drive-label"),state.traffic?"Körning nu":"Planerad körning");
  $("#traffic-status").classList.toggle("known",Boolean(state.traffic));
  if (!state.traffic) set($("#traffic-status"),state.traffic_note||"Väntar på trafikdata");
  if (lastTraffic!==state.traffic_at) {
    drawTraffic(state.traffic);
    lastTraffic=state.traffic_at;
  }
  const info=state.heat;
  heat.classList.toggle("ready",info.phase==="ready");
  heat.classList.toggle("idle",!info.running&&info.phase!=="ready");
  set($(".heat-state"),info.label);
  set($(".heat-time"),info.phase==="ready"?"100 %":info.phase==="scheduled"&&info.total>0?info.start||"":"");
  const note=info.phase==="ready"?"Beräknad värmetid uppnådd":info.running?"Beräknad förvärmning":"";
  set($(".heat-note"),[info.place,note].filter(Boolean).join(" · "));
  setBar();
  tick();
});
setInterval(tick,500);
