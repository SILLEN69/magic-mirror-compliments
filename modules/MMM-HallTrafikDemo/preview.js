"use strict";

const heat = document.querySelector(".heat");
const fill = document.querySelector(".heat-fill");
const state = document.querySelector(".heat-state");
const time = document.querySelector(".heat-time");
const note = document.querySelector(".heat-note");
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const duration = 34_000;
const hold = 19_000;
let animation;
let tick;
let restart;

function begin() {
  clearInterval(tick);
  clearTimeout(restart);
  animation?.cancel();
  const end = performance.now() + duration;
  heat.classList.remove("ready");
  state.textContent = "Värmer";
  note.textContent = "Beräknad förvärmning";
  time.textContent = "0:34";
  if (!reduced.matches) {
    animation = fill.animate([{ transform: "scaleX(.43)" }, { transform: "scaleX(1)" }], {
      duration, easing: "linear", fill: "forwards",
    });
  } else {
    fill.style.transform = "scaleX(.43)";
  }
  tick = setInterval(() => {
    const remaining = Math.max(0, Math.ceil((end - performance.now()) / 1000));
    if (remaining) {
      const display = `0:${String(remaining).padStart(2, "0")}`;
      if (time.textContent !== display) time.textContent = display;
      return;
    }
    clearInterval(tick);
    heat.classList.add("ready");
    fill.style.transform = "scaleX(1)";
    state.textContent = "Klar";
    time.textContent = "100 %";
    note.textContent = "Beräknad värmetid uppnådd";
    restart = setTimeout(begin, hold);
  }, 200);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearInterval(tick);
    clearTimeout(restart);
    animation?.cancel();
  } else {
    begin();
  }
});
begin();
