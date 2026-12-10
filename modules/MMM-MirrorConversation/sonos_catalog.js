// Read-only reuse of the mirror's existing Sonos client and discovery configuration.
const path = require("node:path");
const root = path.join(require("node:os").homedir(), "MagicMirror");
const {Sonos, AsyncDeviceDiscovery} = require(path.join(root, "modules/MMM-Sonos/node_modules/sonos"));
(async () => {
  const config = require(path.join(root, "config/config.js"));
  const hosts = config.modules.find(m => m.module === "MMM-Sonos")?.config?.knownDevices || [];
  let names = [];
  try { names = JSON.parse(require("node:fs").readFileSync(0,"utf8") || "[]"); } catch (_) {}
  const normalize = value => String(value).normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();
  const candidates = hosts.length ? hosts.map(host => new Sonos(host)) : await new AsyncDeviceDiscovery().discoverMultiple({timeout:1800});
  // A legacy BRIDGE can answer discovery first while rejecting Browse (HTTP 405).
  // Read from a real HA-mapped room; never let discovery order pick the household.
  const selected = await Promise.any(candidates.slice(0, 12).map(async player => {
    const name = await player.getName();
    if (/^bridge$/i.test(name) || names.length && !names.some(n => normalize(n) === normalize(name))) throw Error("Unmapped Sonos device");
    const result = await player.getFavorites();
    if (!result.items?.length) throw Error("No saved favorites on this player");
    return {result,name};
  }));
  const result = selected.result;
  // This installed library strips the FV namespace in ParseDIDLItem.
  const favorites = (result.items || []).slice(0, 100).map(i => ({id:/^2\/\d+$/.test(i.id) ? "FV:" + i.id : i.id, name:i.title})).filter(i => typeof i.id === "string" && /^FV:2\/\d+$/.test(i.id));
  process.stdout.write(JSON.stringify({favorites,source_room:selected.name}));
  process.exit(0);
})().catch(error => { process.stdout.write(JSON.stringify({favorites:[],error:"Sonos favorites unavailable",code:String(error.code || error.name || "unknown").slice(0,80)})); process.exit(1); });
