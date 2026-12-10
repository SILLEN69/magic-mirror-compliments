const NodeHelper = require("node_helper");
const { spawn } = require("node:child_process");
const os = require("node:os");
const path = require("node:path");
const readline = require("node:readline");
const fs = require("node:fs");
const net = require("node:net");
const crypto = require("node:crypto");
const express = require("express");
const sameOrigin = req => !req.get("Origin") || req.get("Origin") === `http://${req.get("Host")}`;
const localMirror = new Set(["127.0.0.1", "::1", (process.env.MIRROR_PI_IP || "127.0.0.1")]);
const peerAddress = address => (address || "").replace(/^::ffff:/, "");

module.exports = NodeHelper.create({
  setSocketIO(io) {
    // Limit private voice transcripts and scenes to the Pi's own renderer.
    // Other MagicMirror modules and the inbound HA bridge keep their routes.
    io.of(this.name).use((socket, next) => {
      const req = socket.request;
      const origin = req.headers.origin;
      if (!localMirror.has(peerAddress(req.socket.remoteAddress)) ||
          origin && origin !== `http://${req.headers.host}`) return next(new Error("Private mirror view"));
      next();
    });
    NodeHelper.prototype.setSocketIO.call(this, io);
  },
  start() {
    this.stopping = false;
    this.visual = { state: "idle", active: false, level: 0 };
    this.scenes = [];
    this.text = {user:"",assistant:"",active:false,state:"idle"};
    this.homeJobs = new Map();
    this.homeLastSeen = 0;
    this.homeLastSnapshotAt = 0;
    this.homeSnapshot = {};
    this.setupHomeBridge();
    this.launch();
  },
  launch() {
    if (this.stopping || this.child) return;
    const script = path.join(os.homedir(), "mirror-assistant", "assistant.py");
    const venv = path.join(os.homedir(), "mirror-assistant", ".venv", "bin", "python");
    const native = path.join(os.homedir(), "mirror-assistant", ".venv", "native", "usr", "lib", "arm-linux-gnueabihf", "openblas-pthread");
    const child = spawn(fs.existsSync(venv) ? venv : "/usr/bin/python3", [script, "--daemon", "--json-events", "--volume", "100"], {
      cwd: path.dirname(script),
      detached: true,
      env: { ...process.env, PYTHONUNBUFFERED: "1", XDG_RUNTIME_DIR: `/run/user/${process.getuid()}`, LD_LIBRARY_PATH: native + (process.env.LD_LIBRARY_PATH ? ":" + process.env.LD_LIBRARY_PATH : "") },
      stdio: ["ignore", "pipe", "pipe"]
    });
    this.child = child;
    this.health = {wake_ready:false, knock_ready:false};
    this.lastHealthAt = Date.now();
    const launchedAt = Date.now();
    this.watchdog = setInterval(() => {
      if (this.child !== child || Date.now() - launchedAt < 45000) return;
      if (Date.now() - this.lastHealthAt > 15000 && !this.watchdogKill) {
        console.error("[MMM-MirrorConversation] Activation heartbeat stopped; restarting voice backend.");
        this.signalBackend(child, "SIGINT");
        this.watchdogKill = setTimeout(() => {
          if (this.child === child) this.signalBackend(child, "SIGKILL");
        }, 3000);
      }
    }, 5000);
    this.lines = readline.createInterface({ input: child.stdout });
    this.lines.on("line", line => {
      if (line.length > 100000) return;
      let event;
      try { event = JSON.parse(line); } catch (_) { return; }
      if (event.type === "health") {
        this.health = event;
        this.lastHealthAt = Date.now();
      } else if (event.type === "activation_blocked") {
        this.lastActivationBlock = {reason:event.reason, message:event.message, at:Date.now()};
        this.sendSocketNotification("MIRROR_CONVERSATION_BLOCKED", this.lastActivationBlock);
      } else if (event.type === "activation") {
        this.sendSocketNotification("MIRROR_CONVERSATION_READY",{id:String(event.id||"").slice(0,80)});
      } else if (event.type === "ready") {
        this.voiceConnectedAt=Date.now();
        this.lastBackendError = null;
      } else if (event.type === "voice_metrics") {
        this.lastVoiceMetrics = event.metrics;
      } else if (event.type === "conversation") {
        this.text = {user:String(event.user || "").slice(-2000),assistant:String(event.assistant || "").slice(-16000),active:event.active === true,state:event.state || "idle",phase:String(event.phase || "").slice(0,180)};
        this.sendSocketNotification("MIRROR_CONVERSATION_TEXT",this.text);
      } else if (event.type === "scenes" && Array.isArray(event.scenes)) {
        this.scenes = event.scenes.slice(0, 6);
        this.sendSocketNotification("MIRROR_CONVERSATION_SCENES", this.scenes);
      } else if (event.type === "visual" && ["idle", "connecting", "listening", "thinking", "speaking", "error", "disabled"].includes(event.state)) {
        this.visual = {
          state: event.state,
          active: event.active === true,
          level: Number.isFinite(event.level) ? Math.max(0, Math.min(1, event.level)) : 0
        };
        this.sendSocketNotification("MIRROR_CONVERSATION_VISUAL", this.visual);
      } else if (event.type === "log" && typeof event.message === "string" && event.message.startsWith("ERROR:")) {
        // Speech transcripts and credentials are never copied into server logs.
        this.lastBackendError = event.message.slice(0, 500);
        console.error("[MMM-MirrorConversation] Voice backend reported an error. Check local activation status.");
      }
    });
    child.stderr.on("data", () => {
      console.error("[MMM-MirrorConversation] Voice backend diagnostic output; no content logged.");
    });
    child.once("error", () => {
      console.error("[MMM-MirrorConversation] Could not start the local voice backend.");
    });
    child.once("close", () => {
      this.signalBackend(child, "SIGKILL");
      clearInterval(this.watchdog);
      clearTimeout(this.watchdogKill);
      this.watchdogKill = null;
      this.health = {wake_ready:false, knock_ready:false};
      this.lines?.close();
      this.child = null;
      this.visual = { state: "idle", active: false, level: 0 };
      this.text = {user:"",assistant:"",active:false,state:"idle"};
      this.sendSocketNotification("MIRROR_CONVERSATION_VISUAL", this.visual);
      this.sendSocketNotification("MIRROR_CONVERSATION_TEXT", this.text);
      if (!this.stopping) this.restartTimer = setTimeout(() => this.launch(), 5000);
    });
    console.log("[MMM-MirrorConversation] Local knock-controlled voice backend started; default volume 100%.");
  },
  signalBackend(child, signal) {
    // Children share this dedicated process group, including the silent clock.
    try { process.kill(-child.pid, signal); }
    catch (error) { if (error.code === "ESRCH") child.kill(signal); else throw error; }
  },
  socketNotificationReceived(notification, payload) {
    // Read-only subscription. No API key, credential endpoint, arbitrary
    // process configuration or LAN wake command is exposed to renderers.
    if (notification === "MIRROR_CONVERSATION_SUBSCRIBE") {
      this.sendSocketNotification("MIRROR_CONVERSATION_VISUAL", this.visual);
      this.sendSocketNotification("MIRROR_CONVERSATION_SCENES", this.scenes);
      this.sendSocketNotification("MIRROR_CONVERSATION_TEXT",this.text);
    }
    if (notification === "MIRROR_ARTWORK_RENDERED" && typeof payload === "string" && /^[0-9a-f]{32}$/.test(payload)) {
      const client = net.createConnection(`/run/user/${process.getuid()}/mirror-runtime-tools.sock`, () => {
        client.write(JSON.stringify({visual_ack:payload}) + "\n");
      });
      client.setTimeout(2000, () => client.destroy());
      client.on("error", () => {});
      client.resume();
    }
  },
  setupHomeBridge() {
    // Reuses the HA host already trusted by MMM-OutdoorTemperature. Its
    // Supervisor credential stays inside the existing HA add-on environment.
    const allowed = new Set([(process.env.MIRROR_HA_IP || "127.0.0.1"), "127.0.0.1", "::1", (process.env.MIRROR_PI_IP || "127.0.0.1")]);
    const guard = (req, res, next) => sameOrigin(req) && allowed.has((req.socket.remoteAddress || "").replace(/^::ffff:/, "")) ? next() : res.sendStatus(403);
    // Source only, under the existing HA-host boundary. Contains no credentials.
    this.expressApp.get("/MMM-MirrorConversation/home/agent-source", guard, (req,res) => res.type("text/plain").sendFile(path.join(__dirname,"home_agent.py")));
    this.expressApp.get("/MMM-MirrorConversation/home/install", guard, (req,res) => res.type("text/plain").sendFile(path.join(__dirname,"install_home_agent.py")));
    this.expressApp.get("/MMM-MirrorConversation/home/favorites", guard, (req, res) => {
      const names = (this.homeSnapshot.entities || []).filter(e => e.entity_id?.startsWith("media_player.")).map(e => e.name).filter(Boolean).slice(0, 20);
      if (!names.length) return res.json({favorites:[],error:"Home discovery is not ready"});
      if (this.favoritesCache && Date.now() - this.favoritesCache.at < (this.favoritesCache.value.favorites?.length ? 300000 : 30000)) return res.json(this.favoritesCache.value);
      // process.execPath is Electron in MagicMirror, not the tested Node runtime.
      const installedNode = path.join(os.homedir(), ".nvm/versions/node/v22.22.1/bin/node");
      const child = spawn(fs.existsSync(installedNode) ? installedNode : "node", [path.join(__dirname, "sonos_catalog.js")], {stdio:["pipe","pipe","ignore"]});
      child.stdin.on("error", () => {});
      child.stdin.end(JSON.stringify(names));
      let raw = "";
      const timer = setTimeout(() => child.kill(), 7000);
      child.stdout.on("data", b => { if (raw.length < 40000) raw += b; });
      child.once("error", () => { clearTimeout(timer); if (!res.headersSent) res.status(503).json({favorites:[]}); });
      child.once("close", () => {
        clearTimeout(timer);
        if (res.headersSent) return;
        try { const value = JSON.parse(raw); this.favoritesCache = {at:Date.now(),value}; res.json(value); }
        catch (_) { res.status(503).json({favorites:[]}); }
      });
    });
    this.expressApp.post("/MMM-MirrorConversation/home/poll", guard, express.json({limit:"256kb"}), (req, res) => {
      const body = req.body || {};
      this.homeLastSeen = Date.now();
      if (body.snapshot && typeof body.snapshot === "object") {
        this.homeSnapshot = body.snapshot;
        this.homeLastSnapshotAt = Date.now();
      }
      for (const result of (Array.isArray(body.results) ? body.results.slice(0, 10) : [])) {
        const pending = this.homeJobs.get(result.id);
        if (!pending) continue;
        clearTimeout(pending.timer);
        this.homeJobs.delete(result.id);
        pending.respond(result.result);
      }
      const jobs = [];
      const slots = body.slots === 0 ? 0 : 1;
      for (const [id, job] of this.homeJobs) {
        if (jobs.length >= slots) break;
        const ttl = job.deadline - Date.now();
        if (!job.delivered && ttl > 0) {
          job.delivered = true;
          jobs.push({id, arguments:job.arguments, ttl_ms:ttl});
        }
      }
      res.json({jobs, need_snapshot:!this.homeLastSnapshotAt});
    });
    this.homeSocketPath = `/run/user/${process.getuid()}/mirror-home-tools.sock`;
    if (fs.existsSync(this.homeSocketPath)) {
      if (!fs.lstatSync(this.homeSocketPath).isSocket()) throw Error("Unexpected Home Assistant bridge path");
      fs.unlinkSync(this.homeSocketPath);
    }
    this.homeSocket = net.createServer(connection => {
      let buffer = "";
      connection.setTimeout(24000, () => connection.destroy());
      connection.on("data", chunk => {
        buffer += chunk.toString();
        if (buffer.length > 16000) { connection.destroy(); return; }
        if (!buffer.includes("\n")) return;
        const respond = value => { if (!connection.destroyed) connection.end(JSON.stringify(value) + "\n"); };
        let args;
        try { args = JSON.parse(buffer.split("\n")[0]); } catch (_) { respond({status:"failed",error:"Invalid request"}); return; }
        connection.removeAllListeners("data");
        if (!["catalog","lights","blinds","scene","music","calendar","weather","ha"].includes(args.action)) { respond({status:"failed",error:"Unsupported home action"}); return; }
        if (Date.now() - this.homeLastSeen > 12000) { respond({status:"blocked",error:"Home Assistant bridge is offline"}); return; }
        if (args.action === "catalog") {
          if (Date.now() - this.homeLastSnapshotAt > 120000 || this.homeSnapshot.state_fresh === false) {
            respond({status:"blocked",error:"Home Assistant bridge is connected but its state is stale"});
          } else respond({status:"success",...this.homeSnapshot});
          return;
        }
        if (this.homeJobs.size >= 8) { respond({status:"failed",error:"Home action limit reached"}); return; }
        const id = crypto.randomUUID();
        const deadline = Date.now() + 22000;
        const timer = setTimeout(() => {
          const job = this.homeJobs.get(id);
          this.homeJobs.delete(id);
          if (job?.delivered) respond({status:"uncertain",error:"Action result timed out; inspect current state before retrying."});
          else respond({status:"blocked",not_sent:true,error:"Home Assistant did not collect the command before its deadline."});
        }, 22000);
        this.homeJobs.set(id, {arguments:args, respond, timer, deadline, delivered:false});
        connection.once("close", () => {
          const job = this.homeJobs.get(id);
          if (job && !job.delivered) {
            clearTimeout(timer);
            this.homeJobs.delete(id);
          }
        });
      });
      connection.on("error", () => {});
    });
    this.homeSocket.listen(this.homeSocketPath, () => fs.chmodSync(this.homeSocketPath, 0o600));
    this.expressApp.get("/MMM-MirrorConversation/admin/status", (req, res) => {
      const peer = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
      if (!sameOrigin(req) || !["127.0.0.1","::1",(process.env.MIRROR_PI_IP || "127.0.0.1")].includes(peer)) return res.sendStatus(403);
      const script = path.join(os.homedir(), "mirror-assistant", "admin_status.py");
      const child = spawn("/usr/bin/python3", [script], {stdio:["ignore","pipe","ignore"]});
      let data = "";
      child.stdout.on("data", b => { if (data.length < 100000) data += b; });
      child.on("close", code => {
        if (code) return res.status(503).json({error:"Local status unavailable"});
        try { res.json({...JSON.parse(data), visual:this.visual, activation_health:this.health,
          activation_heartbeat_age_ms:Date.now()-this.lastHealthAt, last_voice_error:this.lastBackendError || null,
          last_voice_metrics:this.lastVoiceMetrics || null,
          last_activation_block:this.lastActivationBlock || null,
          home_bridge_online:Date.now()-this.homeLastSeen<12000,
          home_full_access:this.homeSnapshot.capabilities?.includes("full_home_assistant_v1") === true,
          home_total_entity_count:this.homeSnapshot.all_entity_count || this.homeSnapshot.entities?.length || 0,
          home_poll_age_ms:this.homeLastSeen ? Date.now()-this.homeLastSeen : null,
          home_snapshot_age_ms:this.homeLastSnapshotAt ? Date.now()-this.homeLastSnapshotAt : null,
          home_protocol_v2:this.homeSnapshot.capabilities?.includes("independent_home_heartbeat_v2") === true,
          home_state_events:Date.now()-this.homeLastSeen<12000 && this.homeSnapshot.event_stream_connected === true, home_entity_count:this.homeSnapshot.entities?.length || 0, sonos_favorite_count:this.homeSnapshot.favorites?.length || 0}); }
        catch (_) { res.sendStatus(503); }
      });
    });
    this.expressApp.get("/MMM-MirrorConversation/admin/", (req, res) => {
      const peer = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
      if (!sameOrigin(req) || !["127.0.0.1","::1",(process.env.MIRROR_PI_IP || "127.0.0.1")].includes(peer)) return res.sendStatus(403);
      res.sendFile(path.join(__dirname, "admin.html"));
    });
  },
  stop() {
    this.stopping = true;
    clearTimeout(this.restartTimer);
    clearInterval(this.watchdog);
    clearTimeout(this.watchdogKill);
    for (const job of this.homeJobs.values()) { clearTimeout(job.timer); job.respond({status:"failed",error:"Mirror restarted; inspect state before retrying"}); }
    this.homeJobs.clear();
    this.homeSocket?.close();
    try { fs.unlinkSync(this.homeSocketPath); } catch (_) {}
    if (this.child) this.signalBackend(this.child, "SIGINT");
  }
});
