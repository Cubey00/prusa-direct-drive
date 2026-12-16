"use strict";
// Draws the values calculated in Python (report_page.build_data); it computes no results itself.
const D = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
const RAMP = ["#cce3fd","#b6d5f8","#9dc8f7","#84b9f3","#6aabf1","#519ced","#338ced","#257de0","#2370cd","#1b64be","#1757ac","#0f4a96","#0e3d7e"];
const DASH = ["", "7 4", "2 3"];
const num = (v, d = 2) => v === null || v === undefined ? "–" : v.toFixed(d);
const mm = v => `${Number(v.toFixed(3))} mm`;
const state = {region: D.regions.find(r => r.role === "center").id, edge: "top", position: D.start_index};

function add(parent, tag, attributes = {}, text) {
  const svg = parent.namespaceURI.endsWith("svg") || tag === "svg";
  const node = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}
const sweepStyle = i => ({stroke: i < 3 ? `var(--sweep-${i})` : "var(--sweep-other)", "stroke-dasharray": DASH[i % 3]});
function legend(node, range) {
  node.replaceChildren();
  D.sweeps.forEach((s, i) => {
    const item = add(node, "span"), svg = add(item, "svg", {viewBox: "0 0 34 14", "aria-hidden": "true"});
    add(svg, "line", {x1: 1, x2: 33, y1: 7, y2: 7, "stroke-width": 2.5, ...sweepStyle(i)});
    item.append(`Sweep ${s.number}`);
  });
  if (!range) return;
  const item = add(node, "span"), svg = add(item, "svg", {viewBox: "0 0 34 14", "aria-hidden": "true"});
  add(svg, "rect", {width: 34, height: 14, fill: "#0aac23", opacity: .16});
  item.append("good range");
}
function showTip(event, lines) {
  const tip = $("tip");
  tip.replaceChildren();
  lines.forEach((line, i) => add(add(tip, "div"), i ? "span" : "strong", {}, line));
  tip.hidden = false;
  const left = Math.min(event.pageX + 14, scrollX + document.documentElement.clientWidth - tip.offsetWidth - 8);
  tip.style.left = `${Math.max(scrollX + 4, left)}px`;
  tip.style.top = `${event.pageY + 14}px`;
}
const hideTip = () => { $("tip").hidden = true; };
function ticks(lo, hi, count) {
  const raw = (hi - lo) / count, unit = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(k => k * unit).find(s => s >= raw), out = [];
  for (let v = Math.ceil(lo / step - 1e-6) * step; v <= hi + step * 1e-6; v += step) out.push(v);
  return {out, digits: Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (step / unit === 2.5 ? 1 : 0))};
}
// Index runs without a gap, so a line never bridges a missing sample.
function runs(y) {
  const out = []; let run = [];
  y.forEach((v, i) => { if (v === null) { if (run.length) out.push(run); run = []; } else run.push(i); });
  if (run.length) out.push(run);
  return out;
}
// curves: [{sweep, y: [per position]}]; peaks: [{sweep, wd, y}] fitted; range: [from, to] in mm
function curveChart(node, {curves, peaks, range = null, label, tip = () => []}) {
  node.replaceChildren();
  const W = Math.max(300, node.clientWidth || 560), H = 300, L = 52, R = 14, T = 30, B = 44;
  const svg = add(node, "svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label});
  const values = [...curves.flatMap(c => c.y), ...peaks.map(p => p.y)].filter(v => v !== null);
  if (!values.length) { add(svg, "text", {x: W / 2, y: H / 2, "text-anchor": "middle"}, "No values"); return; }
  const P = D.positions, pad = (P[P.length - 1] - P[0] || 1) * .03, x0 = P[0] - pad, x1 = P[P.length - 1] + pad, top = Math.max(...values) * 1.1 || 1;
  const X = v => L + (v - x0) / (x1 - x0) * (W - L - R), Y = v => H - B - v / top * (H - T - B);
  if (range) add(svg, "rect", {x: X(range[0]), y: T, width: X(range[1]) - X(range[0]), height: H - B - T, fill: "#0aac23", opacity: .12});
  const yt = ticks(0, top, 4), xt = ticks(x0, x1, W < 450 ? 4 : 7);
  for (const v of yt.out) {
    add(svg, "line", {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: "#e4e4e4"});
    add(svg, "text", {x: L - 7, y: Y(v) + 4, "text-anchor": "end"}, v.toFixed(yt.digits));
  }
  for (const v of xt.out) add(svg, "text", {x: X(v), y: H - B + 18, "text-anchor": "middle"}, v.toFixed(xt.digits));
  add(svg, "text", {x: (L + W - R) / 2, y: H - 6, "text-anchor": "middle"}, "Distance camera to chart (mm)");
  add(svg, "text", {x: 4, y: 12}, "MTF50 (cycles/px)");
  if (D.nominal_wd_mm >= x0 && D.nominal_wd_mm <= x1) {
    const x = X(D.nominal_wd_mm);
    add(svg, "line", {x1: x, x2: x, y1: T, y2: H - B, stroke: "#191919", "stroke-dasharray": "2 3"});
    add(svg, "text", {x: Math.min(x, W - 34), y: T - 6, "text-anchor": "middle"}, "planned");
  }
  const chosen = add(svg, "g");
  node.choose = () => {
    chosen.replaceChildren();
    const x = X(P[state.position]);
    add(chosen, "line", {x1: x, x2: x, y1: T, y2: H - B, stroke: "#6a4ce2", "stroke-width": 2, opacity: .6});
    add(chosen, "path", {d: `M${x - 6} ${H - B}h12l-6 -8z`, fill: "#6a4ce2"});
  };
  node.choose();
  for (const c of curves) {
    const look = sweepStyle(c.sweep);
    for (const run of runs(c.y)) add(svg, "path", {d: "M" + run.map(i => `${X(P[i])} ${Y(c.y[i])}`).join("L"), fill: "none", "stroke-width": 2, "stroke-linejoin": "round", ...look});
    c.y.forEach((v, i) => { if (v !== null) add(svg, "circle", {cx: X(P[i]), cy: Y(v), r: 2.6, fill: look.stroke}); });
  }
  for (const p of peaks) add(svg, "path", {d: `M${X(p.wd)} ${Y(p.y) - 7}l6 7l-6 7l-6 -7z`, fill: "#fff", stroke: sweepStyle(p.sweep).stroke, "stroke-width": 2.5});
  const area = add(svg, "rect", {x: L, y: T, width: W - L - R, height: H - T - B, fill: "transparent", style: "cursor:pointer"});
  const nearest = event => {
    const box = svg.getBoundingClientRect(), wd = x0 + ((event.clientX - box.left) / box.width * W - L) / (W - L - R) * (x1 - x0);
    return P.reduce((best, v, i) => Math.abs(v - wd) < Math.abs(P[best] - wd) ? i : best, 0);
  };
  area.addEventListener("pointermove", event => {
    const i = nearest(event);
    showTip(event, [mm(P[i]), ...curves.map(c => `Sweep ${D.sweeps[c.sweep].number}: ${num(c.y[i], 4)}`), ...tip(i)]);
  });
  area.addEventListener("pointerleave", hideTip);
  area.addEventListener("click", event => { play(false); selectPosition(nearest(event)); });
}

const color = v => RAMP[Math.max(0, Math.min(12, Math.round((v - D.scale[0]) / (D.scale[1] - D.scale[0] || 1) * 12)))];
function hatch(svg) {
  const id = `hatch-${hatch.count = (hatch.count || 0) + 1}`;
  const pattern = add(add(svg, "defs"), "pattern", {id, width: 8, height: 8, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)"});
  add(pattern, "rect", {width: 8, height: 8, fill: "#fff"});
  add(pattern, "line", {x1: 0, x2: 0, y1: 0, y2: 8, stroke: "#8a8a8a", "stroke-width": 3});
  return `url(#${id})`;
}
// One square per region at its place in the photo, never interpolated.
function map() {
  const node = $("map"), i = state.position, W = 800, k = W / D.sensor.width, H = D.sensor.height * k, size = D.cell_px * k;
  node.replaceChildren();
  const svg = add(node, "svg", {viewBox: `-1 -1 ${W + 2} ${H + 2}`, role: "img", "aria-label": `MTF50 per region at ${mm(D.positions[i])}`}), gap = hatch(svg);
  add(svg, "rect", {width: W, height: H, fill: "#fff", stroke: "#999"});
  for (const r of D.regions) {
    const at = r.px[i], v = r.mtf50[i];
    if (!at) continue;
    const x = at[0] * k, y = at[1] * k, g = add(svg, "g", {class: "region"}), chosen = r.id === state.region && $("edge-view").open;
    add(g, "rect", {x: x - size / 2, y: y - size / 2, width: size, height: size, rx: 3, fill: v !== null ? color(v) : r.seen[i] ? gap : "#fff",
      stroke: chosen ? "#191919" : v === null ? "#777" : "none", "stroke-width": chosen ? 3 : 1});
    if (v !== null) add(g, "text", {x, y: y + 4, "text-anchor": "middle", style: `font-size:13px;fill:${RAMP.indexOf(color(v)) > 5 ? "#fff" : "#191919"}`}, v.toFixed(3));
    g.addEventListener("click", () => { state.region = r.id; $("edge-view").open = true; edges(); map(); });
    g.addEventListener("pointermove", e => showTip(e, [v === null ? r.seen[i] ? "Rejected" : "Not measured" : `MTF50 ${v.toFixed(4)}`, r.id + (r.role ? ` (${r.role})` : ""),
      ...(v === null ? [] : D.sweeps.map((s, n) => `Sweep ${s.number}: ${num(r.sweeps[n][i], 4)}`))]));
    g.addEventListener("pointerleave", hideTip);
  }
  if (D.roi) add(svg, "circle", {cx: D.roi.centre_px[0] * k, cy: D.roi.centre_px[1] * k, r: D.roi.radius_px * k, fill: "none",
    stroke: "#191919", "stroke-width": 1.5, opacity: .6, "stroke-dasharray": "8 4", "pointer-events": "none"});
}
function mapLegend() {
  const row = add($("map-legend"), "div", {class: "scale"});
  add(row, "span", {}, `${D.scale[0].toFixed(3)}`);
  const ramp = add(row, "span", {class: "ramp", "aria-hidden": "true"});
  for (const c of RAMP) add(ramp, "i", {style: `background:${c}`});
  add(row, "span", {}, `${D.scale[1].toFixed(3)} (higher is sharper)`);
  const key = (draw, text) => { const item = add(row, "span"); draw(add(item, "svg", {viewBox: "0 0 22 22", "aria-hidden": "true"})); item.append(text); };
  key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: hatch(s), stroke: "#777"}), "rejected");
  key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: "#fff", stroke: "#777"}), "not measured");
  if (D.roi) key(s => add(s, "circle", {cx: 11, cy: 11, r: 8, fill: "none", stroke: "#191919", "stroke-width": 2, "stroke-dasharray": "5 3"}), "sensor circle");
}
function edges() {
  $("region").value = state.region; $("edge").value = state.edge;
  const e = D.regions.find(r => r.id === state.region).edges[state.edge], box = $("edge-detail");
  legend($("edge-legend"), false);
  curveChart($("edge-curve"), {curves: e.y.map((y, sweep) => ({sweep, y})), label: `MTF50 of region ${state.region}, ${state.edge} edge, against distance`,
    peaks: e.fits.flatMap((f, sweep) => f.valid ? [{sweep, wd: f.wd, y: f.y}] : []),
    tip: i => e.valid.map((n, s) => `Sweep ${D.sweeps[s].number}: ${n[i]} of ${D.sweeps[s].photos[i]} photos valid`)});
  box.replaceChildren();
  e.fits.forEach((f, s) => add(box, "p", {}, `Sweep ${D.sweeps[s].number}: ${f.valid ? `peak at ${num(f.wd)} mm, MTF50 ${num(f.y, 4)}.` : `no peak. ${f.why}`}`));
  for (const x of e.rejected) add(box, "p", {class: "note"}, `${x.count} photos rejected: ${x.why}`);
}
let timer = null;
function play(on) {
  clearInterval(timer);
  timer = null;
  $("play").textContent = on ? "⏸ Pause" : "▶ Play";
  if (!on) return;
  if (state.position >= D.positions.length - 1) selectPosition(0);
  timer = setInterval(() => state.position >= D.positions.length - 1 ? play(false) : selectPosition(state.position + 1), 400);
}
function selectPosition(i) {
  state.position = i;
  $("position").value = i;
  $("position-text").textContent = mm(D.positions[i]);
  $("position").setAttribute("aria-valuetext", mm(D.positions[i]));
  for (const id of ["score-curve", "edge-curve"]) $(id).choose?.();
  map();
}
function render() {
  legend($("score-legend"), D.good_range);
  curveChart($("score-curve"), {curves: D.score, peaks: D.peaks, range: D.good_range, label: "MTF50 averaged over the sensor circle against distance"});
  if ($("edge-view").open) edges();
  selectPosition(state.position);
}
// Without a single photo there is nothing to draw; the page says why.
if (D.positions.length) {
  document.body.classList.add("js");
  for (const r of D.regions) add($("region"), "option", {value: r.id}, r.id + (r.role ? ` (${r.role})` : ""));
  for (const e of ["top", "bottom", "left", "right"]) add($("edge"), "option", {value: e}, e);
  for (const id of ["region", "edge"]) $(id).addEventListener("change", e => { state[id] = e.target.value; edges(); map(); });
  $("edge-view").addEventListener("toggle", () => { if ($("edge-view").open) edges(); map(); });
  $("position").max = D.positions.length - 1;
  $("position").addEventListener("input", e => { play(false); selectPosition(Number(e.target.value)); });
  $("play").addEventListener("click", () => play(!timer));
  let width = innerWidth;
  addEventListener("resize", () => { if (innerWidth !== width) { width = innerWidth; render(); } });
  mapLegend();
  render();
}
