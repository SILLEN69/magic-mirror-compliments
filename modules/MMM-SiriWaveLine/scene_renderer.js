/* global window, document */
// Latest exchange only. Conversation text never becomes a scrolling chat history.
window.MirrorConversationView = class MirrorConversationView {
  constructor(host) {
    this.host = host;
    this.host.className = "mirror-current-exchange";
    this.user = this.utterance("Du", "user");
    this.assistant = this.utterance("Assistent", "assistant");
    this.status = document.createElement("div");
    this.status.className = "mirror-live-status";
    this.status.setAttribute("role", "status");
    this.status.setAttribute("aria-live", "polite");
    this.statusLabel = document.createElement("span");
    this.statusLabel.className = "mirror-state-label";
    this.statusDetail = document.createElement("span");
    this.statusDetail.className = "mirror-state-detail";
    this.status.append(this.statusLabel, this.statusDetail);
    this.host.append(this.user.node, this.assistant.node, this.status);
    this.followAnswer = true;
    this.answerScrollTop = 0;
    this.assistant.body.tabIndex = 0;
    this.assistant.body.addEventListener("scroll", () => {
      const body = this.assistant.body;
      // Programmatic scrolling must not resume following after a manual pause.
      if (Math.abs(body.scrollTop - this.answerScrollTop) < 2) return;
      this.followAnswer = body.scrollHeight - body.clientHeight - body.scrollTop < 32;
    });
    this.update({user:"", assistant:"", active:false, state:"idle"});
  }
  utterance(label, role) {
    const node = document.createElement("section");
    node.className = "mirror-utterance mirror-utterance-" + role;
    node.setAttribute("aria-label", role === "user" ? "Din senaste fråga" : "Assistentens senaste svar");
    const heading = document.createElement("div");
    heading.className = "mirror-role-label";
    heading.textContent = label;
    const body = document.createElement("div");
    body.className = "mirror-utterance-text";
    node.append(heading, body);
    return {node, body};
  }
  update(payload = {}) {
    const nextUser = typeof payload.user === "string" ? payload.user.slice(-1800) : this.userText || "";
    const nextAssistant = typeof payload.assistant === "string" ? payload.assistant.slice(-16000) : nextUser !== this.userText ? "" : this.assistantText || "";
    if (nextUser && nextUser !== this.userText && (!nextUser.startsWith(this.userText || "\0") || this.assistantText && !nextAssistant)) {
      const surface = this.host.closest(".mirror-voice-surface");
      if (surface) surface.scrollTop = 0;
      this.followAnswer = true;
      this.assistant.body.scrollTop = this.answerScrollTop = 0;
    }
    if (nextUser !== this.userText) this.user.body.textContent = nextUser;
    if (nextAssistant !== this.assistantText) {
      this.assistant.body.textContent = nextAssistant;
      this.followLatest();
    }
    this.userText = nextUser;
    this.assistantText = nextAssistant;
    this.user.node.hidden = !nextUser;
    this.assistant.node.hidden = !nextAssistant;
    this.phase = typeof payload.phase === "string" ? payload.phase.slice(0,140) : "";
    this.tool = typeof payload.tool === "string" ? payload.tool.slice(0,100) : "";
    this.setState(payload.state || this.state || "idle", payload.active !== undefined ? payload.active : this.active);
  }
  followLatest() {
    if (this.answerFrame) window.cancelAnimationFrame(this.answerFrame);
    this.answerFrame = window.requestAnimationFrame(() => {
      this.answerFrame = null;
      if (!this.followAnswer) return;
      const body = this.assistant.body;
      body.scrollTop = body.scrollHeight;
      this.answerScrollTop = body.scrollTop;
    });
  }
  setState(state, active = !["idle", "disabled"].includes(state)) {
    this.state = state;
    this.active = Boolean(active);
    const labels = {connecting:"Ansluter…", listening:!this.assistantText ? "Lyssnar" : "", thinking:"Tänker…", speaking:"", error:"Anslutningen avbröts"};
    const tools = {web_search:"Söker på webben", weather:"Hämtar väder", home_control:"Home Assistant", coding_job:"Assistenten arbetar", departures:"Hämtar avgångar", everyday:"Bearbetar frågan"};
    const detail = this.phase || tools[this.tool] || (/\s/.test(this.tool) ? this.tool : "");
    // One line: an actual tool phase replaces, rather than accompanies, Thinking.
    const label = detail || labels[state] || "";
    this.statusLabel.textContent = label;
    this.statusDetail.textContent = "";
    this.statusDetail.hidden = true;
    this.status.hidden = !this.active || !label || this.backgroundWork && !["thinking","connecting"].includes(state);
    this.status.classList.toggle("is-thinking", this.active && ["thinking", "connecting"].includes(state));
    this.assistant.node.classList.toggle("is-speaking", this.active && state === "speaking");
    this.host.hidden = !this.userText && !this.assistantText && !this.active;
    this.host.dataset.state = state;
  }
  showAnswer(scene) {
    const text = String(scene?.text || "").slice(0,16000);
    if (!text || text===this.assistantText || this.active && this.assistantText) return;
    this.assistantText = text;
    this.assistant.body.textContent = text;
    this.assistant.node.hidden = false;
    this.host.hidden = false;
    this.followLatest();
  }
  setBackgroundWork(visible) { this.backgroundWork = visible; this.setState(this.state,this.active); }
  setVisual(visible) { this.host.classList.toggle("has-visual",visible); }
  setExpanded(expanded) { this.host.classList.toggle("is-expanded",expanded); this.followLatest(); }
};

// Ordinary visuals are bounded data. Novel JavaScript runs only in a timed worker.
window.MirrorScenes = class MirrorScenes {
  constructor(host, options = {}) {
    this.host = host;
    this.scenes = [];
    this.nodes = new Map();
    this.options = options;
    this.context = {active:false,state:"idle",user:"",assistant:""};
    this.sourceScenes = [];
    this.expandedIds = new Set();
    this.collapsedIds = new Set();
    this.incomingExpanded = new Map();
    this.stale = new Map();
    this.shownAnswers = new Map();
    this.clock = setInterval(() => this.tick(), 1000);
  }
  text(tag, text, className = "") {
    const node = document.createElement(tag);
    node.textContent = String(text ?? "").slice(0, 16000);
    node.className = className;
    return node;
  }
  setConversation(payload = {}) {
    const next = {...this.context,...payload};
    const closed = !next.active && !next.user && !next.assistant && (this.context.active || this.context.user || this.context.assistant);
    if (closed) {
      // A close is a dismissal. Polling the same answer must not reopen it.
      for (const scene of this.sourceScenes) if (scene.kind === "answer") this.stale.set(this.id(scene),this.signature(scene));
    }
    if (next.user && next.user !== this.context.user && !next.user.startsWith(this.context.user || "\0")) {
      for (const scene of this.sourceScenes) if (scene.kind !== "task" && !scene.primary_visual && !scene.pinned && !Number.isFinite(scene.deadline)) this.stale.set(this.id(scene),this.signature(scene));
    }
    this.context = next;
    this.update(this.sourceScenes,false);
  }
  setDetails(expanded) {
    this.detailsRequested=Boolean(expanded);
    if(expanded)this.collapsedIds.clear();
    else {this.expandedIds.clear();for(const s of this.sourceScenes)if(s.kind==='task')this.collapsedIds.add(this.id(s));}
    this.update(this.sourceScenes,false);
  }
  id(scene) { return String(scene.id || scene.kind+":"+scene.title).slice(0,160); }
  signature(scene) {
    if(scene.kind==='answer')return JSON.stringify({id:this.id(scene),title:scene.title||'',text:scene.text||'',rows:scene.rows||[],sources:scene.sources||[],expanded:Boolean(scene.expanded),requested:Boolean(scene.requested)});
    return JSON.stringify({...scene,updated:undefined});
  }
  explicitVisual(scene) { return scene.requested === true || scene.expanded === true || this.detailsRequested || /\b(visualisera|visualize|illustrera|rita|diagram|graf|på skärmen|on (?:my |the )?screen)\b/i.test(this.context.user || ""); }
  update(scenes, fresh = true) {
    const now = Date.now()/1000;
    this.sourceScenes = scenes.slice(0,12).filter(s=>s&&["list","metric","chart","sandbox","answer","task"].includes(s.kind));
    if(fresh)for(const s of this.sourceScenes){const id=this.id(s);if(s.expanded===true&&!this.incomingExpanded.get(id))this.collapsedIds.delete(id);this.incomingExpanded.set(id,s.expanded===true);}
    const integrated = Boolean(this.options.onAnswer);
    const valid=this.sourceScenes.filter(scene=>{
      if (Number.isFinite(scene.expires_at) && !scene.pinned && scene.expires_at<=now) return false;
      const stale=this.stale.get(this.id(scene));
      if(stale===this.signature(scene)) return false;
      if(stale)this.stale.delete(this.id(scene));
      return true;
    });
    const tasks=valid.filter(s=>s.kind==='task').sort((a,b)=>Number(["queued","running","waiting"].includes(b.state))-Number(["queued","running","waiting"].includes(a.state))+(Number(b.created||0)-Number(a.created||0))*.000001);
    const visuals=valid.filter(s=>s.kind!=='task' && !s.primary_visual).sort((a,b)=>Number(this.explicitVisual(b))-Number(this.explicitVisual(a)) || Number(Number.isFinite(a.deadline))-Number(Number.isFinite(b.deadline)));
    const selected=[];
    const primary=valid.find(s=>s.primary_visual);
    if(primary)selected.push(primary);
    for (const scene of visuals) {
      const explicit=this.explicitVisual(scene);
      if (integrated && scene.kind==='answer' && (!explicit || primary)) {
        const id=this.id(scene), signature=this.signature(scene);
        if(this.shownAnswers.get(id)!==signature&&this.context.active&&this.context.user.trim()&&!this.context.assistant) {
          this.options.onAnswer(scene);
          this.shownAnswers.set(id,signature);
          if(this.shownAnswers.size>64)this.shownAnswers.delete(this.shownAnswers.keys().next().value);
        }
        continue;
      }
      if(integrated&&scene.kind==='metric'&&!Number.isFinite(scene.deadline)&&!explicit)continue;
      selected.push(scene);
      if(integrated&&!this.detailsRequested)break;
    }
    let taskCount=0;
    for(const scene of tasks){
      const expanded=!this.collapsedIds.has(this.id(scene))&&(scene.expanded===true||this.expandedIds.has(this.id(scene))||this.detailsRequested);
      if(!expanded&&integrated&&this.context.active&&["thinking","connecting"].includes(this.context.state))continue;
      if(!expanded&&taskCount>=1)continue;
      if(taskCount>=3)break;
      selected.push({...scene,expanded});taskCount++;
    }
    this.scenes=selected.slice(0,6);
    const keep = new Set();
    const ordered = [];
    const artwork = [];
    let newArtwork = false;
    for (const scene of this.scenes) {
      const id = this.id(scene);
      if (keep.has(id)) continue;
      keep.add(id);
      // Polling can update timestamps without rebuilding text, animation or iframes.
      const signature = JSON.stringify({...scene, updated:undefined});
      const target = scene.primary_visual && this.options.visualHost ? artwork : ordered;
      let entry = this.nodes.get(id);
      if (entry?.signature === signature) {
        target.push(entry.node);
        continue;
      }
      const block = this.render(scene);
      block.dataset.id = id;
      if (scene.receipt && scene.kind === "chart" && block.querySelector("svg")) this.confirmArtwork(block,scene.receipt);
      if (target === artwork) newArtwork = true;
      if (entry) entry.node.replaceWith(block);
      this.nodes.set(id, {node:block, signature});
      target.push(block);
    }
    for (const [id, entry] of this.nodes) if (!keep.has(id)) { entry.node.remove(); this.nodes.delete(id); }
    const place = (host, nodes) => nodes.forEach((node,index) => {
      if (host.children[index] !== node) host.insertBefore(node,host.children[index] || null);
    });
    place(this.host, ordered);
    if (this.options.visualHost) {
      place(this.options.visualHost, artwork);
      if (newArtwork && this.options.visualHost.parentElement) {
        this.options.visualHost.parentElement.scrollTop = 0;
      }
    }
    this.host.classList.toggle("has-scenes", ordered.length > 0);
    this.options.onTaskVisibility?.(this.scenes.some(s=>s.kind==='task'));
    this.options.onVisualVisibility?.(this.scenes.some(s=>s.kind!=='task'));
    this.tick();
  }
  confirmArtwork(node, receipt) {
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
      if (node.isConnected && node.getBoundingClientRect().height > 0) this.options.onArtworkRendered?.(receipt);
    }));
  }
  rows(block, rows) {
    for (const row of (rows || []).slice(0,8)) {
      const line = this.text("div", "", "mirror-answer-row");
      line.appendChild(this.text("span", String(row.label || "").slice(0,160)));
      const value = this.text("span", String(row.value || "").slice(0,180), "mirror-row-value");
      if (Number.isFinite(row.at)) value.dataset.departure = row.at;
      line.appendChild(value);
      block.appendChild(line);
    }
  }
  sources(block, sources) {
    const footer = this.text("div", "", "mirror-answer-sources");
    for (const source of (sources || []).slice(0,4)) {
      try {
        const url = new URL(source.url);
        if (!["http:", "https:"].includes(url.protocol)) continue;
        const link = this.text("a", String(source.title || url.hostname.replace(/^www\./, "")).slice(0,80));
        link.href = url.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        footer.appendChild(link);
      } catch (_) { /* Invalid and non-web source URLs are not rendered. */ }
    }
    if (footer.childElementCount) block.appendChild(footer);
  }
  render(scene) {
      if (scene.kind === "task") return this.task(scene);
      const block = this.text("section", "", "mirror-answer");
      block.classList.add("mirror-scene-" + scene.kind);
      if (scene.title) block.appendChild(this.text("h3", String(scene.title).slice(0,100)));
      if (scene.kind === "metric") {
        const value = this.text("div", scene.value, "mirror-answer-value");
        if (Number.isFinite(scene.deadline)) value.dataset.deadline = scene.deadline;
        block.appendChild(value);
      } else if (scene.kind === "list") {
        this.rows(block,scene.rows);
      } else if (scene.kind === "answer") {
        const copy = this.text("div", "", "mirror-answer-copy");
        for (const paragraph of String(scene.text || "").slice(0,16000).split(/\n\s*\n/).slice(0,40)) {
          if (paragraph.trim()) copy.appendChild(this.text("p", paragraph));
        }
        block.appendChild(copy);
        this.rows(block,scene.rows);
        this.sources(block,scene.sources);
      } else if (scene.kind === "chart") {
        const values = (scene.points || []).slice(0, 100).filter(Number.isFinite);
        if (values.length) {
          const low = Math.min(...values), range = Math.max(...values) - low || 1;
          const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
          svg.setAttribute("viewBox", "0 0 400 150");
          svg.setAttribute("aria-label", scene.title || "Chart");
          const line = document.createElementNS(svg.namespaceURI, "polyline");
          line.setAttribute("points", values.map((v, i) => `${10 + i * 380 / Math.max(1, values.length - 1)},${140 - (v - low) * 130 / range}`).join(" "));
          line.setAttribute("fill", "none"); line.setAttribute("stroke", "#79ddeb"); line.setAttribute("stroke-width", "2");
          svg.appendChild(line); block.appendChild(svg);
        }
      } else block.appendChild(this.sandbox(scene));
      if (Number.isFinite(scene.expires_at) && !scene.pinned) block.dataset.expires = scene.expires_at;
      return block;
  }
  task(scene) {
    const states = {queued:"I kö", running:"Pågår", waiting:"Väntar", completed:"Klart", failed:"Kunde inte slutföra", blocked:"Behöver hjälp", cancelled:"Avbrutet", interrupted:"Pausat"};
    const state = states[scene.state] ? scene.state : "queued";
    const active = ["queued","running","waiting"].includes(state);
    const block = this.text("section", "", "mirror-task");
    block.dataset.taskState = state;
    block.classList.toggle("is-expanded",scene.expanded===true);
    block.classList.toggle("is-icon-only",scene.expanded!==true);
    const compact=document.createElement("button");
    compact.type="button";
    compact.className="mirror-task-compact";
    compact.setAttribute("aria-expanded",String(scene.expanded===true));
    compact.setAttribute("aria-label",(scene.expanded?"Dölj detaljer för ":"Visa detaljer för ")+String(scene.title||"Assistenten"));
    compact.title="Assistenten · "+String(scene.phase||states[state]).slice(0,160);
    const icon=document.createElementNS("http://www.w3.org/2000/svg","svg");
    icon.classList.add("mirror-task-icon");icon.setAttribute("viewBox","0 0 24 24");icon.setAttribute("aria-hidden","true");
    const ring=document.createElementNS(icon.namespaceURI,"circle");ring.setAttribute("cx","12");ring.setAttribute("cy","12");ring.setAttribute("r","8.5");ring.setAttribute("fill","none");ring.setAttribute("stroke","currentColor");ring.setAttribute("stroke-width","1.2");icon.appendChild(ring);
    if(state==='completed'){
      const check=document.createElementNS(icon.namespaceURI,"path");check.setAttribute("d","M8 12l2.6 2.6L16 9");check.setAttribute("fill","none");check.setAttribute("stroke","currentColor");check.setAttribute("stroke-width","1.4");check.setAttribute("stroke-linecap","round");check.setAttribute("stroke-linejoin","round");icon.appendChild(check);
    }else{
      const dot=document.createElementNS(icon.namespaceURI,"circle");dot.setAttribute("cx","12");dot.setAttribute("cy","12");dot.setAttribute("r",active?"2":"1");dot.setAttribute("fill","currentColor");icon.appendChild(dot);
    }
    compact.appendChild(icon);
    if(scene.expanded===true)compact.append(this.text("span",String(scene.title||"Assistenten arbetar").slice(0,180),"mirror-task-title"),this.text("span",String(scene.phase||states[state]).slice(0,160),"mirror-task-phase"));
    compact.addEventListener("click",()=>{
      const id=this.id(scene);
      if(scene.expanded){this.expandedIds.delete(id);this.collapsedIds.add(id);}else{this.collapsedIds.delete(id);this.expandedIds.add(id);}
      this.update(this.sourceScenes,false);
    });
    block.appendChild(compact);
    if(scene.expanded!==true){if(Number.isFinite(scene.expires_at)&&!scene.pinned)block.dataset.expires=scene.expires_at;return block;}
    const details=this.text("div","","mirror-task-details");
    const heading = this.text("div", "", "mirror-task-heading");
    heading.appendChild(this.text("span", "Assistenten", "mirror-task-owner"));
    const model = String(scene.model || "").replace(/^gpt-/i,"GPT-").replace(/-(sol|astra|luna)$/i," $1").replace(/\b(sol|astra|luna)\b/gi,v => v[0].toUpperCase()+v.slice(1));
    if (model) heading.appendChild(this.text("span", model.slice(0,70), "mirror-task-model"));
    details.appendChild(heading);
    const progress = this.text("div", "", "mirror-task-status");
    const phase = this.text("span", String(scene.phase || states[state]).slice(0,160), "mirror-task-phase");
    const elapsed = this.text("span", "", "mirror-task-elapsed");
    if (Number.isFinite(scene.created)) {
      elapsed.dataset.started = scene.created;
      if (!active) elapsed.dataset.finished = Number.isFinite(scene.updated) ? scene.updated : scene.created;
    }
    progress.append(phase, elapsed);
    details.appendChild(progress);
    const line = this.text("div", "", "mirror-task-progress");
    line.setAttribute("aria-hidden","true");
    line.appendChild(document.createElement("span"));
    details.appendChild(line);
    const events = (scene.events || []).filter(e => e && typeof e.text === "string").slice(-4);
    if (events.length) {
      const history = this.text("ol", "", "mirror-task-events");
      for (const event of events) {
        const item = this.text("li", "");
        item.appendChild(this.text("span",event.text.slice(0,180)));
        history.appendChild(item);
      }
      details.appendChild(history);
    }
    const result = typeof scene.result === "string" ? scene.result : scene.result?.text || scene.result?.message || "";
    if (result) details.appendChild(this.text("p", String(result).slice(0,1600), "mirror-task-result"));
    block.appendChild(details);
    if (Number.isFinite(scene.expires_at) && !scene.pinned) block.dataset.expires = scene.expires_at;
    return block;
  }
  sandbox(scene) {
    const frame = document.createElement("iframe");
    frame.title = String(scene.title || "Illustration").slice(0, 100);
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("referrerpolicy", "no-referrer");
    const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, "0")).join("");
    const clean = html => {
      const template = document.createElement("template"); template.innerHTML = String(html).slice(0, 16000);
      const allowed = new Set("div main span p h1 h2 h3 h4 section article ul ol li strong em small br hr table thead tbody tr td th style svg g path circle ellipse rect line polyline polygon text tspan defs lineargradient radialgradient stop clippath mask title desc use animatetransform".split(" "));
      for (const node of template.content.querySelectorAll("*")) {
        if (!allowed.has(node.localName.toLowerCase())) { node.remove(); continue; }
        if (node.localName.toLowerCase()==='animatetransform' && (node.getAttribute('attributeName')!=='transform' || !['translate','rotate','scale','skewX','skewY'].includes(node.getAttribute('type')))) {node.remove();continue;}
        for (const attr of Array.from(node.attributes)) {
          if (/^(?:href|xlink:href)$/i.test(attr.name)) {
            if(node.localName.toLowerCase()!=='use'||!/^#[A-Za-z_][A-Za-z0-9_.:-]*$/.test(attr.value))node.removeAttribute(attr.name);
          } else if (/^on/i.test(attr.name) || /^(?:src|srcdoc|action|formaction|nonce)$/i.test(attr.name)) node.removeAttribute(attr.name);
        }
      }
      return template.innerHTML;
    };
    const html = clean(scene.html || "");
    // Embed only data strings. Generated scripts never run in either page's DOM.
    const scriptData = JSON.stringify(String(scene.script || "").slice(0, 8000)).replace(/</g, "\\u003c");
    const receipt = /^[0-9a-f]{32}$/.test(scene.receipt || "") ? scene.receipt : "";
    if (receipt) {
      const receive = event => {
        if (event.source !== frame.contentWindow || event.data?.mirrorArtwork !== receipt) return;
        window.removeEventListener("message",receive);
        this.confirmArtwork(frame,receipt);
      };
      window.addEventListener("message",receive);
      setTimeout(() => window.removeEventListener("message",receive),3000);
    }
    const cleaner = clean.toString();
    const boot = `const clean=${cleaner}; const source=${scriptData};const receipt=${JSON.stringify(receipt)};
      const art=document.getElementById('art');const ready=()=>requestAnimationFrame(()=>{if(receipt&&art.getBoundingClientRect().height>0)parent.postMessage({mirrorArtwork:receipt},'*')});
      ready(); if(source){const w=new Worker(URL.createObjectURL(new Blob([source],{type:'text/javascript'})));const timeout=setTimeout(()=>w.terminate(),150);w.onmessage=e=>{if(e.data&&typeof e.data.svg==='string'){art.innerHTML=clean(e.data.svg);ready()}clearTimeout(timeout);w.terminate()};w.onerror=()=>{clearTimeout(timeout);w.terminate()}}`;
    frame.srcdoc = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}' blob:; worker-src blob:; style-src 'unsafe-inline'; connect-src 'none'; img-src 'none'; font-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"><style>html,body{margin:0;background:transparent;color:#fff;font:20px sans-serif}svg{width:100%;max-height:260px}</style><div id="art">${html}</div><script nonce="${nonce}">${boot}</script>`;
    return frame;
  }
  tick() {
    const now = Date.now() / 1000;
    for (const host of [this.host, this.options.visualHost]) {
      if (!host) continue;
      for (const node of host.querySelectorAll("[data-expires]")) if (Number(node.dataset.expires) <= now) {
        this.nodes.delete(node.dataset.id); node.remove();
      }
    }
    this.host.classList.toggle("has-scenes", this.host.childElementCount > 0);
    for (const node of this.host.querySelectorAll("[data-deadline]")) {
      const remaining = Math.max(0, Math.ceil(Number(node.dataset.deadline) - now));
      node.textContent = `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}`;
    }
    for (const node of this.host.querySelectorAll("[data-departure]")) {
      const remaining = Math.ceil((Number(node.dataset.departure) - now) / 60);
      node.textContent = remaining < 0 ? "—" : remaining === 0 ? "Nu" : `${remaining} min`;
    }
    for (const node of this.host.querySelectorAll("[data-started]")) {
      const end = Number.isFinite(Number(node.dataset.finished)) ? Number(node.dataset.finished) : now;
      const seconds = Math.max(0,Math.floor(end-Number(node.dataset.started)));
      node.textContent = seconds < 60 ? `${seconds} s` : `${Math.floor(seconds/60)} min ${String(seconds%60).padStart(2,"0")} s`;
    }
  }
  destroy() { clearInterval(this.clock); this.nodes.clear(); }
};
