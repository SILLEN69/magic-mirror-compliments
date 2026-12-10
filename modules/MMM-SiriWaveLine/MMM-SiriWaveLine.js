/* global Module, MirrorScenes, MirrorConversationView */
// Wave rendering adapted from VoiceOrbs Siri Wave Line (MIT).
// https://github.com/amunozdev/voiceorbs
Module.register("MMM-SiriWaveLine", {
  defaults: { width: 400, height: 180, speed: 1, colorFrom: "#22d3ee", colorTo: "#e879f9", activeDuration: 12000, showIdle: false, wakeNotifications: [] },
  start() {
    this.state = "idle";
    this.level = -1;
    this.energy = 0;
    this.phase = 0;
    this.lastFrame = 0;
    this.suspended = false;
    this.renderHidden = !this.config.showIdle;
    this.weights = { idle: 1, connecting: 0, listening: 0, thinking: 0, speaking: 0, error: 0, disabled: 0 };
    this.amplitudes = [0, 0, 0, 0];
    this.centers = [-.1225, .14, .0175, -.245];
    this.phases = [.3, 2.1, 4.2, 5.4];
    this.freq = 1.6;
  },
  getStyles() { return ["MMM-SiriWaveLine.css"]; },
  getScripts() { return ["scene_renderer.js"]; },
  getDom() {
    if (!this.wrapper) {
      this.root = document.createElement("div");
      this.root.className = "mirror-voice-surface";
      this.visualHost = document.createElement("div");
      this.visualHost.className = "mirror-answer-scenes mirror-primary-scenes";
      this.root.appendChild(this.visualHost);
      this.conversationHost = document.createElement("div");
      this.conversation = new MirrorConversationView(this.conversationHost);
      this.root.appendChild(this.conversationHost);
      this.sceneHost = document.createElement("div");
      this.sceneHost.className = "mirror-answer-scenes";
      this.renderer = new MirrorScenes(this.sceneHost, {
        visualHost: this.visualHost,
        onArtworkRendered: receipt => this.sendNotification("MIRROR_ARTWORK_RENDERED",receipt),
        onAnswer: scene => this.conversation.showAnswer(scene),
        onTaskVisibility: visible => this.conversation.setBackgroundWork(visible),
        onVisualVisibility: visible => this.conversation.setVisual(visible)
      });
      this.wrapper = document.createElement("div");
      this.root.appendChild(this.wrapper);
      this.root.appendChild(this.sceneHost);
      this.wrapper.className = "siri-wave-line";
      this.wrapper.setAttribute("role", "img");
      this.wrapper.setAttribute("aria-label", "Voice assistant: idle");
      this.canvas = document.createElement("canvas");
      this.canvas.setAttribute("aria-hidden", "true");
      const width = Math.max(220, Math.min(600, this.config.width));
      const height = Math.max(100, Math.min(300, this.config.height));
      this.width = width; this.height = height;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = width * dpr; this.canvas.height = height * dpr;
      this.canvas.style.width = `${width}px`; this.canvas.style.height = `${height}px`;
      // Keep this small canvas in software; the Pi's GPU canvas can initially
      // return blank frames even while requestAnimationFrame is advancing.
      this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.wrapper.appendChild(this.canvas);
      this.animate = timestamp => {
        this.frame = null;
        this.syncWaveFrame();
        if (this.suspended || this.renderHidden || document.hidden || !this.canvas.isConnected || timestamp - this.lastFrame < 32) return;
        const dt = Math.min((timestamp - (this.lastFrame || timestamp)) / 1000, .08);
        this.lastFrame = timestamp;
        this.draw(dt);
      };
      this.onPageVisibility = () => this.syncWaveFrame();
      document.addEventListener("visibilitychange",this.onPageVisibility);
      this.updateVisibility();
    }
    return this.root;
  },
  setState(state, transient = false) {
    if (!(state in this.weights)) return;
    clearTimeout(this.idleTimer);
    this.state = state;
    this.conversation?.setState(state, !["idle", "disabled"].includes(state));
    this.renderer?.setConversation({state,active:!["idle","disabled"].includes(state),user:this.conversation?.userText || "",assistant:this.conversation?.assistantText || ""});
    this.level = -1;
    if (this.wrapper) this.wrapper.setAttribute("aria-label", `Voice assistant: ${state}`);
    this.updateVisibility();
    // A wake event alone must not leave the display permanently in listening mode.
    if (transient) this.idleTimer = setTimeout(() => this.setState("idle"), this.config.activeDuration);
  },
  updateVisibility() {
    if (!this.wrapper) return;
    const visible = this.config.showIdle || !["idle", "disabled"].includes(this.state);
    clearTimeout(this.hideTimer);
    if (!visible) {
      // Clear while the closing transition still paints this canvas. Clearing
      // only after visibility:hidden can leave its old pixels in Pi composition.
      this.renderHidden = true;
      this.ctx?.clearRect(0, 0, this.width, this.height);
    }
    this.wrapper.classList.toggle("is-visible", visible);
    this.wrapper.dataset.state = this.state;
    this.wrapper.setAttribute("aria-hidden", String(!visible));
    if (visible) {
      this.renderHidden = false;
      this.lastFrame = 0;
    }
    this.syncWaveFrame();
  },
  syncWaveFrame() {
    if (this.suspended || this.renderHidden || document.hidden) {
      if (this.frame != null) cancelAnimationFrame(this.frame);
      this.frame = null;
    } else if (this.animate && this.frame == null) {
      this.frame = requestAnimationFrame(this.animate);
    }
  },
  notificationReceived(notification, payload) {
    if (notification === "SIRI_WAVE_READY" && payload?.id !== this.lastReadyId) {
      this.lastReadyId=payload?.id;
      clearTimeout(this.readyEdgeTimer);
      if (!this.readyEdge) {
        this.readyEdge=document.createElement('div');
        this.readyEdge.className='mirror-ready-edge';
        this.readyEdge.setAttribute('aria-hidden','true');
        for (const side of ['top','right','bottom','left']) {
          const strip=document.createElement('span');
          strip.className='mirror-ready-edge-segment';strip.dataset.side=side;
          this.readyEdge.appendChild(strip);
        }
        document.body.appendChild(this.readyEdge);
      }
      this.readyEdge.classList.remove('is-pulsing');
      void this.readyEdge.offsetWidth;
      this.readyEdge.classList.add('is-pulsing');
      // Release the fullscreen paint layer after the brief activation cue.
      this.readyEdgeTimer=setTimeout(()=>{this.readyEdge?.remove();this.readyEdge=null;},1500);
    }
    if (notification === "SIRI_WAVE_TEXT" && payload && typeof payload === "object") {
      this.conversation?.update(payload);
      this.renderer?.setConversation({user:this.conversation?.userText || "",assistant:this.conversation?.assistantText || "",active:this.conversation?.active || false,state:this.conversation?.state || "idle"});
    }
    if (notification === "SIRI_WAVE_DETAILS") { this.renderer?.setDetails(Boolean(payload));this.conversation?.setExpanded(Boolean(payload)); }
    if (notification === "SIRI_WAVE_SCENES" && Array.isArray(payload)) this.renderer?.update(payload);
    if (["SIRI_WAVE_STATE", "ASSISTANT_STATE"].includes(notification)) this.setState(typeof payload === "string" ? payload : payload?.state);
    if (["SIRI_WAVE_LEVEL", "ASSISTANT_AUDIO_LEVEL"].includes(notification)) {
      const value = typeof payload === "number" ? payload : payload?.level;
      if (Number.isFinite(value)) this.level = Math.max(0, Math.min(1, value));
    }
    if (this.config.wakeNotifications.includes(notification)) this.setState("listening", true);
    if (notification === "SIRI_WAVE_REALTIME_EVENT") this.handleRealtimeEvent(payload);
    if (notification === "SIRI_WAVE_AUDIO_STREAM") this.attachAudioStream(payload?.stream, payload?.kind || "output");
    if (notification === "SIRI_WAVE_DISCONNECT") {
      for (const audio of Object.values(this.audioInputs || {})) audio.context.close();
      this.audioInputs = {}; this.setState("idle");
    }
  },
  handleRealtimeEvent(event) {
    const type = event?.type;
    if (type === "input_audio_buffer.speech_started") this.setState("listening");
    if (["input_audio_buffer.speech_stopped", "response.created"].includes(type)) this.setState("thinking");
    if (type === "output_audio_buffer.started") this.setState("speaking");
    if (["output_audio_buffer.stopped", "output_audio_buffer.cleared"].includes(type)) this.setState("listening");
    // Generation can finish before the speaker finishes playing buffered audio.
    if (type === "response.done" && this.state !== "speaking") this.setState("listening");
    if (type === "error") this.setState("error");
  },
  attachAudioStream(stream, kind) {
    if (!stream || !["input", "output"].includes(kind)) return;
    this.audioInputs ||= {};
    if (this.audioInputs[kind]) this.audioInputs[kind].context.close();
    const context = new AudioContext();
    const analyser = context.createAnalyser(); analyser.fftSize = 512;
    const source = context.createMediaStreamSource(stream); source.connect(analyser);
    this.audioInputs[kind] = { context, analyser, source, buffer: new Float32Array(analyser.fftSize) };
    context.resume().catch(() => {});
  },
  draw(dt) {
    const table = {
      idle:       [.035,0,1.6,0,.7,.35,1.5,.35,.6, .22,1,.7,.5,.35],
      connecting: [.26,.05,2.6,0,1.4,0,.5,.1,.45,.28,1,.3,.18,.1],
      listening:  [.06,.5,2.6,1.6,2.4,.55,1,.3,.35,.26,1,.8,.65,.5],
      thinking:   [.22,.05,3.4,0,2,0,.5,.15,.4,.28,1,.85,.7,.55],
      speaking:   [.06,.6,2.8,3.2,3.4,1,1.05,.3,.25,.3,1,.9,.8,.7],
      error:      [.13,0,7.5,0,4,.2,.55,0,.45,.3,1,.8,.6,.45],
      disabled:   [.006,0,1.2,0,.2,.2,1.8,0,.35,.15,1,.3,.2,.1]
    };
    const approach = (a,b,r) => a+(b-a)*(1-Math.exp(-r*dt));
    const p = new Array(14).fill(0);
    for (const state of Object.keys(this.weights)) {
      this.weights[state] = approach(this.weights[state], state === this.state ? 1 : 0, this.state === "idle" ? 5 : 14);
      for (let j=0;j<14;j++) p[j] += this.weights[state]*table[state][j];
    }
    this.phase += dt*this.config.speed;
    const t=this.phase;
    // Without real audio, retain the selected component's procedural state animation.
    const wave=x=>.5-.5*Math.cos(x);
    const fallback=this.weights.listening*(.4+.32*wave(t*17)+.18*wave(t*8.2+3))+
      this.weights.speaking*(.3+.24*wave(t*12.4)+.16*wave(t*6+1.2))+
      this.weights.thinking*(.24+.2*wave(t*4.8))+this.weights.connecting*(.12+.1*wave(t*3.2));
    const audio=this.audioInputs?.[this.state === "speaking" ? "output" : "input"];
    let liveLevel=this.level;
    if (audio && ["listening", "speaking"].includes(this.state) && audio.context.state === "running") {
      audio.analyser.getFloatTimeDomainData(audio.buffer);
      liveLevel=Math.min(1,Math.sqrt(audio.buffer.reduce((sum,v)=>sum+v*v,0)/audio.buffer.length)*4);
    }
    this.energy=approach(this.energy,liveLevel<0?fallback:liveLevel,12);
    this.freq=approach(this.freq,p[2]+p[3]*this.energy,6);
    const ctx=this.ctx,W=this.width,H=this.height,pad=W*.04,cy=H/2,unit=W/400;
    ctx.clearRect(0,0,W,H);
    const rgb=hex=>{const n=parseInt(hex.replace('#',''),16);return [(n>>16)&255,(n>>8)&255,n&255];};
    const a=rgb(this.config.colorFrom),b=rgb(this.config.colorTo);
    const blend=(a,b,f)=>a.map((v,i)=>Math.round(v+(b[i]-v)*f));
    const palette=[a,b,blend(a,b,.5),blend(blend(a,b,.25),[255,255,255],.2)];
    const gradient=(color,white=0)=>{
      const c=blend(color,[255,255,255],white),g=ctx.createLinearGradient(pad,0,W-pad,0);
      for(const [stop,alpha] of [[0,0],[.18,.55],[.5,1],[.82,.55],[1,0]]) g.addColorStop(stop,`rgba(${c.join(',')},${alpha})`);
      return g;
    };
    ctx.globalCompositeOperation='lighter';
    ctx.globalAlpha=p[8];ctx.fillStyle=gradient(blend(a,b,.5));ctx.fillRect(pad,cy-.5*unit,W-pad*2,unit);
    const centers=[-.35,.4,.05,-.7],fm=[1,1.3,.75,1.55],flow=[1,1.2,.85,1.4],rates=[1.3,1.7,2.1,1.1],seeds=[.3,2.1,4.2,5.4];
    for(let k=3;k>=0;k--){
      const target=(p[0]+p[1]*this.energy)*p[10+k];
      this.amplitudes[k]=approach(this.amplitudes[k],target,target>this.amplitudes[k]?12:5);
      this.centers[k]=approach(this.centers[k],p[5]*centers[k]+this.weights.thinking*Math.sin(t*1.3+k*1.35)*1.2+this.weights.connecting*Math.sin(t*.8)*1.3,10);
      this.phases[k]+=dt*this.config.speed*p[4]*flow[k];
      const amp=this.amplitudes[k]*(1-p[7]*(.5+.5*Math.sin(t*rates[k]+seeds[k])))*H*.5;
      const points=[];
      for(let j=0;j<120;j++){
        const u=j/119,xn=(u*2-1)*2,q=(xn-this.centers[k])/Math.max(.2,p[6]),env=2/(2+q**4),edge=(1-(u*2-1)**2)**2;
        points.push([pad+u*(W-pad*2),amp*env*env*edge*Math.sin(this.freq*fm[k]*xn-this.phases[k])]);
      }
      ctx.beginPath();points.forEach(([x,y],j)=>j?ctx.lineTo(x,cy-y):ctx.moveTo(x,cy-y));
      for(let j=119;j>=0;j--)ctx.lineTo(points[j][0],cy+points[j][1]);ctx.closePath();
      ctx.globalAlpha=p[9];ctx.fillStyle=`rgb(${palette[k].join(',')})`;ctx.fill();
      ctx.globalAlpha=.14;ctx.strokeStyle=gradient(palette[k]);ctx.lineWidth=4.5*unit;ctx.stroke();
      ctx.globalAlpha=.85;ctx.strokeStyle=gradient(palette[k],.3);ctx.lineWidth=1.1*unit;ctx.stroke();
    }
    ctx.globalAlpha=1;ctx.globalCompositeOperation='source-over';
  },
  suspend() { this.suspended=true;this.syncWaveFrame(); },
  resume() { this.suspended=false;this.lastFrame=0;this.syncWaveFrame(); },
  stop() {
    cancelAnimationFrame(this.frame); clearTimeout(this.idleTimer); clearTimeout(this.hideTimer);
    if (this.onPageVisibility) document.removeEventListener("visibilitychange",this.onPageVisibility);
    this.renderer?.destroy();
    this.readyEdge?.remove();
    clearTimeout(this.readyEdgeTimer);
    for (const audio of Object.values(this.audioInputs || {})) audio.context.close();
  }
});
