/* global Module */
Module.register("MMM-MirrorConversation", {
  start() {
    this.lastState = "idle";
    this.lastUpdate = 0;
    this.watchdog = setInterval(() => {
      if (this.lastState !== "idle" && Date.now() - this.lastUpdate > 4000) this.hideConversation();
    }, 1000);
  },
  notificationReceived(notification, payload, sender) {
    if (notification === "DOM_OBJECTS_CREATED") {
      this.hideConversation();
      this.sendSocketNotification("MIRROR_CONVERSATION_SUBSCRIBE");
    }
    if (notification === "MIRROR_ARTWORK_RENDERED" && sender?.name === "MMM-SiriWaveLine") {
      this.sendSocketNotification(notification,payload);
    }
  },
  socketNotificationReceived(notification, payload) {
    if (notification === "MIRROR_CONVERSATION_BLOCKED") {
      this.lastState = "error";
      this.lastUpdate = Date.now();
      this.sendNotification("SIRI_WAVE_STATE", "error");
      this.sendNotification("SIRI_WAVE_TEXT", {user:"", assistant:payload.message,
        active:true, state:"error"});
      return;
    }
    if (notification === "MIRROR_CONVERSATION_READY") {
      this.sendNotification("SIRI_WAVE_READY",payload);
      return;
    }
    if (notification === "MIRROR_CONVERSATION_TEXT" && payload && typeof payload === "object") {
      if (payload.active === true) this.lastUpdate = Date.now();
      this.sendNotification("SIRI_WAVE_TEXT", payload);
      return;
    }
    if (notification === "MIRROR_CONVERSATION_SCENES") {
      this.sendNotification("SIRI_WAVE_SCENES", Array.isArray(payload) ? payload : []);
      return;
    }
    if (notification !== "MIRROR_CONVERSATION_VISUAL" || !payload) return;
    this.lastUpdate = Date.now();
    const allowed = ["idle", "connecting", "listening", "thinking", "speaking", "error", "disabled"];
    if (!allowed.includes(payload.state)) return;
    const state = payload.active === false ? "idle" : payload.state;
    if (state !== this.lastState) {
      this.lastState = state;
      this.sendNotification("SIRI_WAVE_STATE", state);
    }
    this.sendNotification("SIRI_WAVE_LEVEL", Number.isFinite(payload.level) ? Math.max(0, Math.min(1, payload.level)) : 0);
    this.sendNotification("MIRROR_CONVERSATION_STATUS", { state, active: state !== "idle", level: payload.level || 0 });
  },
  hideConversation() {
    this.lastState = "idle";
    this.sendNotification("SIRI_WAVE_TEXT", {user:"",assistant:"",active:false,state:"idle"});
    this.sendNotification("SIRI_WAVE_DISCONNECT");
    this.sendNotification("SIRI_WAVE_LEVEL", 0);
  },
  stop() {
    clearInterval(this.watchdog);
    this.hideConversation();
  }
});
