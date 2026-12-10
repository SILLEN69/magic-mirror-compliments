// Kopiera posterna till modules i MagicMirror/config/config.js.
module.exports = [
  { module: "clock", position: "top_left" },
  { module: "MMM-MirrorConversation" },
  { module: "MMM-SiriWaveLine", position: "middle_center",
    config: { width: 400, height: 180, colorFrom: "#22d3ee", colorTo: "#e879f9" } }
];
