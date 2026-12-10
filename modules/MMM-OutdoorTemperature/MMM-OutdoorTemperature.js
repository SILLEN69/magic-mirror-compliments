/* global Module */
Module.register("MMM-OutdoorTemperature", {
  defaults: { width: 290, hours: 24 },
  start() {
    this.reading = null;
    this.sendSocketNotification("TEMPERATURE_SUBSCRIBE");
    this.freshnessTimer = setInterval(() => this.updateDom(0), 60000);
  },
  getStyles() { return ["MMM-OutdoorTemperature.css"]; },
  socketNotificationReceived(notification, payload) {
    if (notification !== "TEMPERATURE_DATA") return;
    this.reading = payload;
    this.updateDom(350);
  },
  getDom() {
    const root = document.createElement("section");
    root.className = "outdoor-temperature";
    root.style.width = `${Math.min(400, Math.max(220, this.config.width))}px`;
    root.setAttribute("aria-label", "Utomhustemperatur och temperaturhistorik");
    const data = this.reading;
    const now = Date.now();
    const since = now - this.config.hours * 3600000;
    const samples = (data?.history || []).filter(p => p[0] >= since && p[0] <= now);
    const fmt = n => Number(n).toLocaleString("sv-SE", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    const make = (tag, cls, text) => {
      const e = document.createElement(tag);
      e.className = cls;
      if (text !== undefined) e.textContent = text;
      return e;
    };
    const heading = make("div", "ot-heading");
    heading.append(make("span", "ot-label", "UTOMHUS"), make("span", "ot-period", `${this.config.hours} H`));
    root.append(heading);
    const hasValue = data && Number.isFinite(data.temperature);
    const fresh = hasValue && data.available && now - data.observedAt < 600000;
    root.classList.toggle("ot-stale", !fresh);
    const current = make("div", "ot-current");
    current.append(make("span", "ot-value", hasValue ? `${fmt(data.temperature)}°` : "—"), make("span", "ot-unit", "C"));
    const recent = samples.filter(p => p[0] <= now - 3600000).at(-1);
    if (fresh && recent) {
      const change = data.temperature - recent[1];
      const trend = make("span", "ot-trend", `${Math.abs(change) < 0.05 ? "→" : change > 0 ? "↗" : "↘"} ${fmt(Math.abs(change))}°`);
      trend.title = "Förändring den senaste timmen";
      current.append(trend);
    }
    root.append(current);
    const graph = make("div", "ot-graph");
    if (samples.length > 1) {
      const values = samples.map(p => p[1]);
      const lo = Math.min(...values), hi = Math.max(...values);
      const padding = Math.max(0.45, (hi - lo) * 0.16);
      const bottom = lo - padding, range = Math.max(1, hi - lo + 2 * padding);
      const x = p => 3 + (p[0] - since) / (now - since) * 284;
      const y = p => 77 - (p[1] - bottom) / range * 66;
      const id = `ot-${this.identifier.replace(/[^a-zA-Z0-9-]/g, "")}`;
      // Five-minute bins keep the SVG small; extrema below use the full history.
      const buckets = new Map();
      samples.forEach(p => buckets.set(Math.floor(p[0] / 300000), p));
      const points = [...buckets.values()];
      const groups = [];
      points.forEach(p => {
        if (!groups.length || p[0] - groups.at(-1).at(-1)[0] > 1800000) groups.push([]);
        groups.at(-1).push(p);
      });
      const lines = groups.map(g => g.map((p, i) => `${i ? "L" : "M"}${x(p).toFixed(2)},${y(p).toFixed(2)}`).join(" "));
      const areas = groups.map((g, i) => `${lines[i]} L${x(g.at(-1)).toFixed(2)},86 L${x(g[0]).toFixed(2)},86 Z`);
      const last = points.at(-1);
      graph.innerHTML = `<svg viewBox="0 0 290 90" role="img" aria-label="Temperatur senaste ${this.config.hours} timmarna, lägst ${fmt(lo)} och högst ${fmt(hi)} grader">
        <defs><linearGradient id="${id}-line"><stop stop-color="#4f91ff"/><stop offset=".58" stop-color="#64c8ed"/><stop offset="1" stop-color="#8be5cb"/></linearGradient><linearGradient id="${id}-fill" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#64c8ed" stop-opacity=".18"/><stop offset="1" stop-color="#64c8ed" stop-opacity="0"/></linearGradient></defs>
        <path d="M3,29 H287 M3,60 H287" class="ot-grid"/>
        ${areas.map(d => `<path d="${d}" fill="url(#${id}-fill)"/>`).join("")}
        ${lines.map(d => `<path d="${d}" class="ot-line" stroke="url(#${id}-line)"/>`).join("")}
        <circle cx="${x(last).toFixed(2)}" cy="${y(last).toFixed(2)}" r="5.5" fill="#8be5cb" opacity=".13"/>
        <circle cx="${x(last).toFixed(2)}" cy="${y(last).toFixed(2)}" r="2.3" fill="#a6f1df"/>
      </svg>`;
      root.append(graph);
      const axis = make("div", "ot-axis");
      axis.append(make("span", "", `${this.config.hours} h sedan`), make("span", "", "Nu"));
      root.append(axis);
      const extremes = make("div", "ot-extremes");
      const min = make("span", ""); min.append(make("span", "ot-extreme-label", "LÄGST "), make("span", "ot-extreme-value", `${fmt(lo)}°`));
      const max = make("span", ""); max.append(make("span", "ot-extreme-label", "HÖGST "), make("span", "ot-extreme-value", `${fmt(hi)}°`));
      extremes.append(min, max); root.append(extremes);
    } else {
      graph.append(make("span", "ot-empty", data ? "Samlar temperaturhistorik" : "Hämtar temperatur…"));
      root.append(graph);
    }
    if (!fresh && data) {
      const time = new Date(data.observedAt).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });
      root.append(make("div", "ot-status", data.available ? `Senast uppdaterad ${time}` : "Sensorn är inte tillgänglig"));
    }
    return root;
  },
  stop() { clearInterval(this.freshnessTimer); }
});
