/* A temporary, display-only MagicMirror module. */
Module.register("MMM-HallTrafikDemo", {
  defaults: { previewUntil: null, live: false },

  start() {
    if (this.config.live) {
      this.liveState = null;
      this.sendSocketNotification("HALL_TRAFFIC_REQUEST");
      return;
    }
    this.previewEnd = Date.parse(this.config.previewUntil || "");
    const remaining = this.previewEnd - Date.now();
    if (remaining > 0) {
      this.expiry = setTimeout(() => this.updateDom(450), remaining);
    }
  },

  getDom() {
    const host = document.createElement("div");
    this.frame = null;
    if (this.config.live ? !this.liveVisible() : !(Date.now() < this.previewEnd)) return host;
    const preview = document.createElement("iframe");
    preview.title = "Morgonrutt – designförhandsvisning";
    preview.src = this.file(this.config.live ? "live.html" : "index.html");
    preview.setAttribute("scrolling", "no");
    preview.style.cssText = "position:fixed;left:5.55vw;top:25vh;width:88.9vw;height:43vh;border:0;display:block;pointer-events:none;background:transparent";
    if (this.config.live) {
      this.frame = preview;
      preview.addEventListener("load", () => this.deliverState());
    }
    host.append(preview);
    return host;
  },
  liveVisible() {
    return Boolean(this.liveState?.active && Date.now() < this.liveState.expires * 1000);
  },
  deliverState() {
    if (this.frame && this.liveVisible()) {
      this.frame.contentWindow?.postMessage({type:"halltrafik-state",state:this.liveState}, window.location.origin);
    }
  },
  socketNotificationReceived(notification, payload) {
    if (!this.config.live || notification !== "HALL_TRAFFIC_STATE") return;
    const previous=this.liveVisible();
    this.liveState=payload;
    const current=this.liveVisible();
    clearTimeout(this.expiry);
    if (current!==previous || (current && !this.frame)) this.updateDom(320);
    else if (current) this.deliverState();
    if (current) {
      this.expiry=setTimeout(() => this.updateDom(320), Math.max(0,payload.expires*1000-Date.now())+20);
    }
  },
});
