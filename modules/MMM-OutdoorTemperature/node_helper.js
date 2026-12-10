const NodeHelper = require("node_helper");
const express = require("express");
const fs = require("node:fs");
const path = require("node:path");

module.exports = NodeHelper.create({
  start() {
    this.file = path.join(this.path, "data", "temperature.json");
    this.data = { temperature: null, available: false, observedAt: 0, history: [] };
    try { this.data = { ...this.data, ...JSON.parse(fs.readFileSync(this.file, "utf8")) }; } catch (_) { /* first start */ }
    this.trim();
    this.expressApp.post("/MMM-OutdoorTemperature/reading", express.json({ limit: "160kb" }), (req, res) => {
      const peer = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
      if (![(process.env.MIRROR_HA_IP || "127.0.0.1"), "127.0.0.1", "::1"].includes(peer)) return res.sendStatus(403);
      if (!req.body || typeof req.body !== "object" || Array.isArray(req.body)) return res.sendStatus(400);
      const body = req.body;
      if (Array.isArray(body.history)) {
        const merged = new Map(this.data.history.map(p => [p[0], p[1]]));
        body.history.slice(0, 6000).forEach(p => {
          const t = typeof p.t === "number" ? p.t : Date.parse(p.t);
          const v = this.value(p.v);
          if (v !== null && Number.isFinite(t) && t >= Date.now() - 86400000 && t <= Date.now() + 120000) merged.set(t, v);
        });
        this.data.history = [...merged].sort((a, b) => a[0] - b[0]);
      }
      if (Object.prototype.hasOwnProperty.call(body, "temperature")) {
        const t = typeof body.observedAt === "number" ? body.observedAt : Date.parse(body.observedAt);
        if (!Number.isFinite(t) || t < Date.now() - 600000 || t > Date.now() + 120000) return res.status(400).json({ error: "Invalid observation time" });
        const v = this.value(body.temperature);
        this.data.available = body.available !== false && v !== null;
        this.data.observedAt = t;
        if (this.data.available) {
          this.data.temperature = v;
          this.data.history.push([t, v]);
        }
      }
      this.trim();
      this.save();
      this.sendSocketNotification("TEMPERATURE_DATA", this.data);
      res.json({ ok: true, temperature: this.data.temperature, available: this.data.available, samples: this.data.history.length });
    });
    // Only temperature data is exposed; no Home Assistant credentials are stored here.
    this.expressApp.get("/MMM-OutdoorTemperature/status", (_req, res) => res.json(this.data));
    console.log("[MMM-OutdoorTemperature] Local temperature receiver ready");
  },
  value(value) {
    if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
    const n = Number(value);
    return Number.isFinite(n) && n >= -80 && n <= 80 ? n : null;
  },
  trim() {
    const since = Date.now() - 86400000;
    this.data.history = this.data.history.filter(p => Array.isArray(p) && Number.isFinite(p[0]) && this.value(p[1]) !== null && p[0] >= since).sort((a, b) => a[0] - b[0]);
    // Retain each five-minute bin's first, last, minimum and maximum observations.
    const bins = new Map();
    for (const p of this.data.history) {
      const key = Math.floor(p[0] / 300000);
      if (!bins.has(key)) bins.set(key, [p, p, p, p]);
      const b = bins.get(key); b[1] = p;
      if (p[1] < b[2][1]) b[2] = p;
      if (p[1] > b[3][1]) b[3] = p;
    }
    this.data.history = [...new Map([...bins.values()].flat().map(p => [p[0], p])).values()].sort((a, b) => a[0] - b[0]);
  },
  save() {
    try {
      fs.mkdirSync(path.dirname(this.file), { recursive: true, mode: 0o700 });
      fs.writeFileSync(`${this.file}.tmp`, JSON.stringify(this.data), { mode: 0o600 });
      fs.renameSync(`${this.file}.tmp`, this.file);
    } catch (_) { console.error("[MMM-OutdoorTemperature] Could not save temperature history"); }
  },
  socketNotificationReceived(notification) {
    if (notification === "TEMPERATURE_SUBSCRIBE") this.sendSocketNotification("TEMPERATURE_DATA", this.data);
  }
});
