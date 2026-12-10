"use strict";

const NodeHelper = require("node_helper");
const express = require("express");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");

module.exports = NodeHelper.create({
  start() {
    this.latest = null;
    try {
      this.secret = fs.readFileSync(path.join(os.homedir(), ".config", "halltrafik", "bridge.key"), "utf8").trim();
    } catch {
      return;
    }
    if (!/^[a-f0-9]{64}$/.test(this.secret)) return;
    this.expressApp.post("/halltrafik/update", express.raw({ type: "application/json", limit: "96kb" }), (req, res) => {
      const ip = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
      if (ip !== (process.env.MIRROR_HA_IP || "127.0.0.1") || !Buffer.isBuffer(req.body)) return res.sendStatus(403);
      const received = req.get("X-Hall-Signature") || "";
      if (!/^[a-f0-9]{64}$/.test(received)) return res.sendStatus(403);
      const expected = crypto.createHmac("sha256", this.secret).update(req.body).digest();
      if (!crypto.timingSafeEqual(expected, Buffer.from(received, "hex"))) return res.sendStatus(403);
      let data;
      try { data = JSON.parse(req.body.toString("utf8")); } catch { return res.sendStatus(400); }
      const now = Date.now() / 1000;
      if (!data || !Number.isFinite(data.ts) || Math.abs(now-data.ts)>70 || typeof data.active!=="boolean") return res.sendStatus(400);
      if (this.latest && data.ts<=this.latest.ts) return res.sendStatus(409);
      if (data.active && (!Number.isFinite(data.expires) || data.expires<=now || data.expires>data.ts+66)) return res.sendStatus(400);
      this.latest = data;
      this.sendSocketNotification("HALL_TRAFFIC_STATE", data);
      return res.status(204).end();
    });
  },
  socketNotificationReceived(notification) {
    if (notification!=="HALL_TRAFFIC_REQUEST") return;
    const state=this.latest;
    if (state?.active && state.expires>Date.now()/1000) {
      this.sendSocketNotification("HALL_TRAFFIC_STATE", state);
    }
  },
});
