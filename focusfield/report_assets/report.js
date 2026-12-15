"use strict";
// Draws the values calculated in Python (report_page.build_data); it computes no results itself.
const D = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
const RAMP = ["#cce3fd","#b6d5f8","#9dc8f7","#84b9f3","#6aabf1","#519ced","#338ced","#257de0","#2370cd","#1b64be","#1757ac","#0f4a96","#0e3d7e"];
const DASH = ["", "7 4", "2 3"];
const num = (v, d = 3) => v === null || v === undefined ? "–" : v.toFixed(d);
let O = D.modes.raw.objectives;           // of the chosen analysis mode, see applyMode
const COOL = ["#cce3fd","#9dc8f7","#6aabf1","#338ced","#1b64be","#0f4a96"], WARM = ["#fbd5d3","#f7b3b1","#f38f8e","#ec6b6b","#dc3c3d","#a82526"];
const MARK = {pass: ["ok", "✓", "yes"], fail: ["no", "✗", "no"], not_calibrated: ["open", "?", "limit not calibrated"]};
const state = {region: D.regions.find(r => r.role === "center").id, edge: "top", objective: O.default, position: D.start_index,
  sweep: O.curves.length ? O.curves[0].sweep : 0, quantity: "selected", view: "sensor", band: false, mode: "mtf50", reference: D.modes.raw.field.default_reference, analysis: "raw"};

function add(parent, tag, attributes = {}, text) {
  const svg = parent.namespaceURI.endsWith("svg") || tag === "svg";
  const node = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}
function options(select, items, value) {
  select.replaceChildren();
  for (const [key, label, disabled] of items) {
    const item = add(select, "option", {value: key}, label);
    item.disabled = !!disabled;
  }
  select.value = value;
}
function sweepStyle(i) {
  return {stroke: i < 3 ? `var(--sweep-${i})` : "var(--sweep-other)", "stroke-dasharray": DASH[i % 3]};
}
const sweepName = i => `Sweep ${D.sweeps[i].number} (${D.sweeps[i].direction})`;

function legend(node, extra = []) {
  node.replaceChildren();
  D.sweeps.forEach((s, i) => {
    const item = add(node, "span");
    const svg = add(item, "svg", {viewBox: "0 0 34 14", "aria-hidden": "true"});
    add(svg, "line", {x1: 1, x2: 33, y1: 7, y2: 7, "stroke-width": 2.5, ...sweepStyle(i)});
    item.append(sweepName(i));
  });
  for (const text of extra) add(node, "span", {}, text);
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
  const step = [1, 2, 2.5, 5, 10].map(k => k * unit).find(s => s >= raw);
  const out = [];
  for (let v = Math.ceil(lo / step - 1e-6) * step; v <= hi + step * 1e-6; v += step) out.push(v);
  return {out, digits: Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (step / unit === 2.5 ? 1 : 0))};
}

// curves: [{sweep, y: [per position]}]; marks: [{wd, y, sweep, label}] fitted peaks; band: {sweep, low, high}
// y: {name, low, high, floor: draw the minimum for an edge's peak, zero: line at this value}
function curveChart(node, {curves, marks = [], band = null, label, recommended = null, tip = null, shift = 0, y: axis = {}}) {
  node.replaceChildren();
  const W = Math.max(300, node.clientWidth || 560), H = axis.height || 320, L = 52, R = 14, T = 34, B = 44;
  const known = D.sweeps.flatMap(s => s.wd_mm).filter(v => v !== null);
  const svg = add(node, "svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label});
  if (!known.length) { add(svg, "text", {x: W / 2, y: H / 2, "text-anchor": "middle"}, "No frames"); return; }
  const plotted = curves.map(c => ({...c, wd: D.sweeps[c.sweep].wd_mm.map(v => v === null ? null : v + shift)}));
  let x0 = Math.min(...known) + Math.min(0, shift), x1 = Math.max(...known) + Math.max(0, shift);
  const pad = (x1 - x0 || 1) * 0.03; x0 -= pad; x1 += pad;
  const values = [...curves.flatMap(c => c.y), ...marks.map(m => m.y), ...(band ? band.high : [])].filter(v => v !== null);
  const floor = axis.floor !== false;
  const low = axis.low ?? 0, top = axis.high ?? (Math.max(floor ? D.peak_minimum : 0, ...values) * 1.15 || 1);
  const X = v => L + (v - x0) / (x1 - x0) * (W - L - R), Y = v => H - B - (v - low) / (top - low) * (H - T - B);
  const yt = ticks(low, top, H < 300 ? 4 : 5), xt = ticks(x0, x1, W < 450 ? 4 : 7);
  for (const v of yt.out) {
    add(svg, "line", {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: "#e4e4e4"});
    add(svg, "text", {x: L - 7, y: Y(v) + 4, "text-anchor": "end"}, v.toFixed(yt.digits));
  }
  for (const v of xt.out) add(svg, "text", {x: X(v), y: H - B + 18, "text-anchor": "middle"}, v.toFixed(xt.digits));
  add(svg, "text", {x: (L + W - R) / 2, y: H - 6, "text-anchor": "middle"},
    shift ? "Local working distance (mm)" : "Printer-derived working distance (mm)");
  add(svg, "text", {x: 4, y: 12}, axis.name || `MTF at ${D.frequency_cpp} cycles/px`);
  if (axis.zero !== undefined) add(svg, "line", {x1: L, x2: W - R, y1: Y(axis.zero), y2: Y(axis.zero), stroke: "#999"});
  if (floor) add(svg, "line", {x1: L, x2: W - R, y1: Y(D.peak_minimum), y2: Y(D.peak_minimum), stroke: "#777", "stroke-width": 1.5, "stroke-dasharray": "6 4"});
  if (floor) add(svg, "text", {x: L + 4, y: Y(D.peak_minimum) - 5}, `Minimum for an edge's peak ${D.peak_minimum}`);
  if (D.nominal_wd_mm >= x0 && D.nominal_wd_mm <= x1) {
    const x = X(D.nominal_wd_mm);
    add(svg, "line", {x1: x, x2: x, y1: T - 4, y2: H - B, stroke: "#191919", "stroke-dasharray": "2 3"});
    add(svg, "path", {d: `M${x - 5} ${T - 10}h10l-5 7z`, fill: "#191919"});
    add(svg, "text", {x, y: T - 14, "text-anchor": "middle"}, "nominal");
  } else add(svg, "text", {x: W - R, y: 12, "text-anchor": "end"}, `Nominal ${D.nominal_wd_mm} mm lies outside this sweep`);
  if (axis.reference !== undefined) {
    const x = X(D.positions[axis.reference]);
    add(svg, "line", {x1: x, x2: x, y1: T, y2: H - B, stroke: "#191919", "stroke-width": 1});
    add(svg, "text", {x: x + 4, y: H - B - 6}, "reference");
  }
  const chosen = add(svg, "g");
  const choose = () => {
    chosen.replaceChildren();
    const active = plotted.find(c => c.sweep === state.sweep && c.wd[state.position] !== null)
      || plotted.find(c => c.wd[state.position] !== null);
    const x = X(active ? active.wd[state.position] : D.positions[state.position] + shift);
    add(chosen, "line", {x1: x, x2: x, y1: T, y2: H - B, stroke: "#6a4ce2", "stroke-width": 2, opacity: .6});
    add(chosen, "path", {d: `M${x - 6} ${H - B}h12l-6 -8z`, fill: "#6a4ce2"});
  };
  choose();
  node.choose = choose;
  if (recommended !== null) {
    const x = X(D.positions[recommended]);
    add(svg, "line", {x1: x, x2: x, y1: T, y2: H - B, stroke: "#006c10", "stroke-width": 2});
    add(svg, "circle", {cx: x, cy: T, r: 6, fill: "#006c10"});
    add(svg, "text", {x: x + 9, y: T + 12, class: "strong"}, "recommended");
  }
  if (band) for (const run of runs(band.low, D.sweeps[band.sweep].wd_mm)) {
    const wd = D.sweeps[band.sweep].wd_mm;
    add(svg, "path", {d: "M" + run.map(i => `${X(wd[i])} ${Y(band.high[i])}`).join("L") + "L"
      + [...run].reverse().map(i => `${X(wd[i])} ${Y(band.low[i])}`).join("L") + "Z", fill: `var(--sweep-${Math.min(band.sweep, 2)})`, opacity: .16});
  }
  for (const c of plotted) {
    const wd = c.wd;
    for (const run of runs(c.y, wd)) add(svg, "path", {d: "M" + run.map(i => `${X(wd[i])} ${Y(c.y[i])}`).join("L"),
      fill: "none", "stroke-width": 2, "stroke-linejoin": "round", ...(c.style || sweepStyle(c.sweep))});
    c.y.forEach((v, i) => { if (v !== null && wd[i] !== null) add(svg, "circle", {cx: X(wd[i]), cy: Y(v), r: 2.6, fill: (c.style || sweepStyle(c.sweep)).stroke}); });
  }
  for (const m of marks) {
    const x = X(m.wd), y = Y(m.y);
    add(svg, "path", {d: `M${x} ${y - 8}l7 8l-7 8l-7 -8z`, fill: "#fff", stroke: sweepStyle(m.sweep).stroke, "stroke-width": 2.5});
    add(svg, "text", {x, y: y - 13, "text-anchor": "middle", class: "strong"}, m.label);
  }
  const hair = add(svg, "line", {y1: T, y2: H - B, stroke: "#777", visibility: "hidden"});
  const area = add(svg, "rect", {x: L, y: T, width: W - L - R, height: H - T - B, fill: "transparent"});
  const nearest = event => {
    const box = svg.getBoundingClientRect(), wd = x0 + ((event.clientX - box.left) / box.width * W - L) / (W - L - R) * (x1 - x0);
    // Keep the command index even when the displayed point has moved by several steps.
    let best = null;
    for (const c of plotted) c.wd.forEach((value, i) => {
      if (value !== null && (!best || Math.abs(value - wd) < Math.abs(best.value - wd))) best = {i, value};
    });
    return best;
  };
  area.addEventListener("pointermove", event => {
    const point = nearest(event);
    if (!point) return;
    const {i, value} = point, x = X(value);
    hair.setAttribute("x1", x); hair.setAttribute("x2", x); hair.setAttribute("visibility", "visible");
    showTip(event, [`${D.positions[i].toFixed(3)} mm commanded`, ...(shift ? [`${num(value)} mm local`] : []),
      ...curves.map(c => `${num(c.y[i], axis.digits ?? 4)}  ${c.name || sweepName(c.sweep)}`), ...(tip ? tip(i) : [])]);
  });
  area.addEventListener("pointerleave", () => { hair.setAttribute("visibility", "hidden"); hideTip(); });
  area.style.cursor = "pointer";
  area.addEventListener("click", event => {
    const point = nearest(event);
    if (point) selectPosition(point.i);
  });
}
// Index runs without a gap, so a line never bridges a missing sample.
function runs(y, wd) {
  const out = []; let run = [];
  y.forEach((v, i) => { if (v === null || wd[i] === null) { if (run.length) out.push(run); run = []; } else run.push(i); });
  if (run.length) out.push(run);
  return out;
}

function regionMap() {
  const node = $("region-map"), f = D.chart.field, pad = 1, side = D.regions[0].side_mm;
  node.replaceChildren();
  const svg = add(node, "svg", {viewBox: `${f.left - pad} ${f.top - pad} ${f.width + 2 * pad} ${f.height + 2 * pad}`, role: "img",
    "aria-label": "Chart view: accepted fits per region. The same counts are in the table of all focus fits."});
  for (const m of D.chart.markers) {
    add(svg, "rect", {x: m.x - m.size / 2, y: m.y - m.size / 2, width: m.size, height: m.size, fill: "#eee", stroke: "#999", "stroke-width": .1});
    add(svg, "text", {x: m.x, y: m.y + .5, "text-anchor": "middle", style: "font-size:1.5px"}, "marker");
  }
  const total = 4 * D.sweeps.length;
  for (const r of D.regions) {
    const n = D.sweeps.reduce((sum, s, i) => sum + r.maps.horizontal.accepted[i] + r.maps.vertical.accepted[i], 0);
    const shade = n ? Math.round(n / total * 12) : 0, g = add(svg, "g", {class: "region"});
    add(g, "rect", {x: r.x_mm - side * .75, y: r.y_mm - side * .75, width: side * 1.5, height: side * 1.5, rx: .3, fill: n ? RAMP[shade] : "#fff",
      stroke: r.id === state.region ? "#191919" : "#999", "stroke-width": r.id === state.region ? .45 : .1});
    const ink = shade > 5 ? "fill:#fff" : "fill:#191919";
    add(g, "text", {x: r.x_mm, y: r.y_mm - .1, "text-anchor": "middle", style: `font-size:1.25px;${ink}`}, r.id);
    add(g, "text", {x: r.x_mm, y: r.y_mm + 1.5, "text-anchor": "middle", style: `font-size:1.25px;${ink}`}, `${n}/${total}`);
    g.addEventListener("click", () => { state.region = r.id; render(); });
    g.addEventListener("pointermove", e => showTip(e, [`${n} of ${total} fits accepted`, r.id + (r.role ? ` (${r.role})` : "")]));
    g.addEventListener("pointerleave", hideTip);
  }
}
function regionDetail() {
  const r = D.regions.find(x => x.id === state.region), e = r.edges[state.edge];
  const shift = state.analysis === "geometric" && D.modes.geometric.available ? r.depth_um / 1000 : 0;
  const marks = e.fits.flatMap((f, i) => f.valid ? [{wd: f.best_wd_mm + shift, y: f.best_mtf, sweep: i, label: num(f.best_wd_mm + shift)}] : []);
  curveChart($("region-curve"), {curves: e.mtf.map((y, i) => ({sweep: i, y})), marks, shift,
    label: `Sharpness of region ${r.id}, ${state.edge} edge, against working distance`,
    tip: i => e.valid_frames.map((n, s) => `${n[i]} of ${D.sweeps[s].frames[i]} frames valid in sweep ${D.sweeps[s].number}`)});
  const box = $("region-detail");
  box.replaceChildren();
  add(box, "p", {}, marks.length ? "Diamonds mark the fitted peak of each sweep." : "No accepted peak for this edge.");
  if (shift) add(box, "p", {}, `Moved by ${shift > 0 ? "+" : ""}${num(shift)} mm: this region lies ${num(Math.abs(shift))} mm ${shift > 0 ? "farther from" : "closer to"} the lens than the chart center. The measured values are unchanged; the table shows raw values.`);
  const direction = D.modes.focal.directions[["top", "bottom"].includes(state.edge) ? "horizontal" : "vertical"];
  if (state.analysis === "focal" && !direction.available) add(box, "p", {}, direction.reason);
  else if (state.analysis === "focal") add(box, "p", {}, e.fits.some(f => f.tilt_residual_mm !== null) ? "Best focus minus the fitted plane: "
    + e.fits.map((f, i) => `sweep ${i + 1}: ${f.tilt_residual_mm === null ? "–" : num(1000 * f.tilt_residual_mm, 0) + " µm"}`).join(", ") + "." : "No accepted peak, so nothing to compare with the fitted plane.");
  if (e.repeat_difference_mm !== null) add(box, "p", {}, `The sweeps' fitted peaks lie ${num(e.repeat_difference_mm)} mm apart.`);
  const table = add(add(box, "div", {class: "scroll"}), "table"), head = add(add(table, "thead"), "tr"), body = add(table, "tbody");
  for (const t of ["Sweep", "Peak (fitted)", "Best MTF (fitted)", "MTF at nominal (measured)", "MTF at chosen distance (measured)", "Result"]) add(head, "th", {scope: "col"}, t);
  e.fits.forEach((f, i) => {
    const row = add(body, "tr");
    for (const t of [sweepName(i), f.valid ? `${num(f.best_wd_mm)} ± ${num(f.fit_uncertainty_mm)} mm` : "–", num(f.best_mtf, 4), num(f.nominal_mtf, 4),
      num(e.mtf[i][state.position], 4), f.valid ? "accepted" : `rejected: ${f.explanation || f.reason}`]) add(row, "td", {}, t);
  });
  if (e.rejected.length) {
    add(box, "p", {class: "note"}, "Rejected frames of this edge:");
    const list = add(box, "ul", {class: "note"});
    for (const x of e.rejected) add(list, "li", {}, `${x.count} × ${x.reason}`);
  }
}
// The map's values. key: field of region.maps[orientation]; at: the value belongs to the chosen distance.
const QUANTITIES = {
  selected: {label: "MTF at the chosen distance (measured)", key: "mtf", at: true, scale: "mtf"},
  nominal: {label: "MTF at nominal (measured)", key: "nominal", scale: "mtf"},
  accepted: {label: "Accepted fits", key: "accepted", scale: "count"},
  best: {label: "Best fitted MTF, each region at its own distance", key: "best", scale: "mtf"},
  offset: {label: "Best-focus offset from nominal (fitted)", key: "offset_um", scale: "offset_um", signed: true},
  tilt: {label: "Apparent tilt residual (fitted)", key: "tilt_um", scale: "tilt_um", signed: true},
};
const sequential = (v, low, high) => RAMP[Math.max(0, Math.min(12, Math.round((v - low) / (high - low || 1) * 12)))];
// Symmetric about 0; warm = negative, cool = positive. The middle step is neutral.
function diverging(v, reach) {
  const step = Math.max(-6, Math.min(6, Math.round(v / (reach || 1) * 6)));
  return step === 0 ? "#efefef" : (step < 0 ? WARM : COOL)[Math.abs(step) - 1];
}
const dark = color => parseInt(color.slice(1, 3), 16) * .3 + parseInt(color.slice(3, 5), 16) * .59 + parseInt(color.slice(5, 7), 16) * .11 < 150;

function hatch(svg) {
  const id = `hatch-${hatch.count = (hatch.count || 0) + 1}`;
  const pattern = add(add(svg, "defs"), "pattern", {id, width: 8, height: 8, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)"});
  add(pattern, "rect", {width: 8, height: 8, fill: "#fff"});
  add(pattern, "line", {x1: 0, x2: 0, y1: 0, y2: 8, stroke: "#8a8a8a", "stroke-width": 3});
  return `url(#${id})`;
}
// One square per region, never interpolated. cell(region) -> {state, value, text, color, tip: [lines], mark}
function fieldMap(node, {view, label, cell, overlay = null}) {
  node.replaceChildren();
  const sensor = view === "sensor", f = D.chart.field, W = 560;
  const box = sensor ? {left: 0, top: 0, width: D.sensor.width, height: D.sensor.height}
    : {left: f.left - 1, top: f.top - 1, width: f.width + 2, height: f.height + 2};
  const k = W / box.width, H = box.height * k, size = sensor ? D.cell_px * k : D.regions[0].side_mm * 1.8 * k;
  const svg = add(node, "svg", {viewBox: `-1 -1 ${W + 2} ${H + 2}`, role: "img", "aria-label": label}), gap = hatch(svg);
  add(svg, "rect", {x: 0, y: 0, width: W, height: H, fill: "#fff", stroke: "#999"});
  if (!sensor) for (const m of D.chart.markers) {
    const s = m.size * k, x = (m.x - box.left) * k, y = (m.y - box.top) * k;
    add(svg, "rect", {x: x - s / 2, y: y - s / 2, width: s, height: s, fill: "#eee", stroke: "#999"});
    add(svg, "text", {x, y: y + 4, "text-anchor": "middle"}, "marker");
  }
  for (const r of D.regions) {
    const at = sensor ? r.px[state.position] : [r.x_mm, r.y_mm];
    if (!at) continue;
    const x = (at[0] - box.left) * k, y = (at[1] - box.top) * k, c = cell(r), g = add(svg, "g", {class: "region"});
    const scored = c.steady ?? O.regions.includes(r.id);
    const look = c.state === "value" ? {fill: c.color} : c.state === "rejected" ? {fill: gap} : {fill: "#fff"};
    add(g, "rect", {x: x - size / 2, y: y - size / 2, width: size, height: size, rx: 3, ...look,
      stroke: r.id === state.region ? "#191919" : c.state === "value" && scored ? "none" : "#777",
      "stroke-width": r.id === state.region ? 3 : 1, "stroke-dasharray": scored || r.id === state.region ? "" : "4 3"});
    if (c.state === "value") add(g, "text", {x, y: y + 4, "text-anchor": "middle", style: `font-size:${Math.min(12, size / 3.6)}px;fill:${dark(c.color) ? "#fff" : "#191919"}`}, c.text);
    else if (c.state === "missing") add(g, "text", {x, y: y + 4, "text-anchor": "middle"}, "none");
    else if (c.state === "outside") add(g, "text", {x, y: y + 4, "text-anchor": "middle"}, "out");
    else if (c.state === "other") add(g, "text", {x, y: y + 4, "text-anchor": "middle"}, "n/a");
    if (c.mark) add(g, "circle", {cx: x, cy: y, r: size * .62, fill: "none", stroke: "#191919", "stroke-width": 2.5});
    g.addEventListener("click", () => { state.region = r.id; render(); });
    g.addEventListener("pointermove", e => showTip(e, c.tip));
    g.addEventListener("pointerleave", hideTip);
  }
  if (sensor && O.roi) add(svg, "circle", {cx: O.roi.centre_px[0] * k, cy: O.roi.centre_px[1] * k, r: O.roi.radius_px * k, fill: "none",
    stroke: "#191919", "stroke-width": 1.5, opacity: .6, "stroke-dasharray": "8 4", "pointer-events": "none"});
  if (overlay) overlay(svg, k);
  const lost = D.regions.filter(r => sensor && !r.px[state.position]).map(r => r.id);
  if (lost.length) add(node, "p", {class: "note"}, `Never found in a photo, so not on this map: ${lost.join(", ")}.`);
}
// One color scale with its ends named, and what the other marks mean.
function scaleLegend(node, {colors, low, high, middle = "", view, field = false, plain = false}) {
  node.replaceChildren();
  const row = add(node, "div", {class: "scale"});
  add(row, "span", {}, low);
  const ramp = add(row, "span", {class: "ramp", "aria-hidden": "true"});
  for (const c of colors) add(ramp, "i", {style: `background:${c}`});
  add(row, "span", {}, high + (middle ? ` (${middle})` : ""));
  const key = (draw, text) => {
    const item = add(row, "span", {class: "key"}), s = add(item, "svg", {viewBox: "0 0 22 22", "aria-hidden": "true"});
    draw(s);
    add(item, "span", {}, text);
  };
  if (!plain) key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: hatch(s), stroke: "#777"}), "measured but rejected");
  if (!plain) key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: "#fff", stroke: "#777"}), "no measurement");
  if (!plain) key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: "#fff", stroke: "#777", "stroke-dasharray": "4 3"}), field ? "dashed edge: not measured at every distance" : "dashed edge: not in the ROI score");
  if (field) key(s => { add(s, "rect", {x: 7, y: 7, width: 8, height: 8, fill: RAMP[6]}); add(s, "circle", {cx: 11, cy: 11, r: 9, fill: "none", stroke: "#191919", "stroke-width": 2}); }, "sharpest region");
  if (view === "sensor") key(s => add(s, "circle", {cx: 11, cy: 11, r: 8, fill: "none", stroke: "#191919", "stroke-width": 2, "stroke-dasharray": "5 3"}),
    O.roi ? "sensor circle" : "sensor circle not saved with this run");
}
const SIGNED = [...[...WARM].reverse(), "#efefef", ...COOL];

function result() {
  const entry = O.entries[state.objective], d = entry.decision, box = $("result");
  box.replaceChildren();
  add(box, "h3", {class: "headline"}, d.headline);
  if (d.recommended_wd_mm !== null) add(box, "p", {}, `${num(entry.offset_um, 0)} µm from nominal (${D.nominal_wd_mm} mm).`);
  add(box, "p", {}, `${entry.label}: ${entry.formula}. ${entry.use}`);
  const list = add(box, "ul");
  for (const r of d.reasons) add(list, "li", {}, r);
  if (!entry.checks.length) return;
  const details = add(box, "details"), table = (add(details, "summary", {}, "All evidence"), add(add(details, "div", {class: "scroll"}), "table"));
  const body = add(table, "tbody");
  for (const c of entry.checks) {
    const row = add(body, "tr");
    for (const t of [c.label, `${MARK[c.result][1]} ${MARK[c.result][2]}`, c.detail]) add(row, "td", {}, t);
  }
}
function scoreChart() {
  const entry = O.entries[state.objective], name = state.objective;
  const curves = O.curves.filter(c => c[name]).map(c => ({sweep: c.sweep, y: c[name]}));
  const own = O.curves.find(c => c.sweep === state.sweep), band = state.band && own && own.roi_p10 ? {sweep: state.sweep, low: own.roi_p10, high: own.p90} : null;
  const corrected = state.analysis === "geometric" && D.modes.geometric.objectives;
  const raw = corrected ? D.modes.raw.objectives.curves.filter(c => c[name]).map(c => ({sweep: c.sweep, y: c[name], name: `raw, sweep ${c.sweep + 1}`,
    style: {stroke: "#b0b0b0", "stroke-dasharray": DASH[c.sweep % 3]}})) : [];
  legend($("score-legend"), [entry.label, ...(corrected ? ["Grey: raw measurements"] : []), ...(band ? [`Band: spatial variation in sweep ${D.sweeps[band.sweep].number}`] : [])]);
  if (!curves.length) {
    $("score-curve").replaceChildren();
    add($("score-curve"), "p", {class: "notice"}, `No curve for ${entry.label}. ${entry.decision.reasons[0]}`);
    return;
  }
  curveChart($("score-curve"), {curves: [...raw, ...curves], band, recommended: entry.recommended_index, marks: entry.peaks.map(p => ({wd: p.wd_mm, y: p.mtf, sweep: p.sweep, label: num(p.wd_mm)})),
    label: `${entry.label} against working distance. The values at the chosen distance are in the table below.`});
}
function readout() {
  const box = $("readout"), i = state.position;
  $("position").value = i;
  const text = `${D.positions[i].toFixed(3)} mm (${D.offsets_um[i] > 0 ? "+" : ""}${num(D.offsets_um[i], 0)} µm from nominal)`;
  $("position").setAttribute("aria-valuetext", text);
  $("position-text").textContent = text;
  box.replaceChildren();
  const table = add(add(box, "div", {class: "scroll"}), "table"), head = add(add(table, "thead"), "tr"), body = add(table, "tbody");
  const columns = [["ROI average", "roi_mean"], ["P10", "roi_p10"], ["P90", "p90"], ["P90 − P10", "spread"], ["Balanced", "balanced"], ["Center", "center"]];
  for (const t of ["At the chosen distance", "Reported WD", ...columns.map(c => c[0])]) add(head, "th", {scope: "col"}, t);
  D.sweeps.forEach((s, k) => {
    const row = add(body, "tr"), c = O.curves.find(x => x.sweep === k);
    for (const t of [sweepName(k), `${num(s.wd_mm[i])} mm`, ...columns.map(([, name]) => num(c && c[name] ? c[name][i] : null, 4))]) add(row, "td", {}, t);
  });
}
function maps() {
  const q = QUANTITIES[state.quantity], reach = q.scale === "count" ? 2 : D.scales[q.scale];
  const digits = q.scale === "mtf" ? 3 : 0;
  for (const side of ["horizontal", "vertical"]) {
    const node = $(`map-${side}`), direction = D.modes.focal.directions[side];
    if (state.quantity === "tilt" && !direction.available) {
      node.textContent = direction.reason;
      continue;
    }
    fieldMap(node, {view: state.view,
      label: `${q.label}, ${side} edges. Values are also in the files and in the region table.`,
      cell: r => {
        const fixed = state.analysis === "geometric" && (q.at || state.quantity === "offset");
        const m = fixed ? {...r.maps[side], ...r.corrected[side]} : r.maps[side], v = q.at ? m.mtf[state.sweep][state.position] : m[q.key][state.sweep];
        const measured = q.at || state.quantity === "nominal" ? m.state[state.sweep][q.at ? state.position : D.nominal_index] || "missing" : "rejected";
        const text = v === null ? "" : q.scale === "count" ? `${v}/2` : v.toFixed(digits);
        const names = side === "horizontal" ? ["top", "bottom"] : ["left", "right"];
        const left = names.filter(e => O.excluded[`${r.id}/${e}`]).map(e => `${e}: not scored, ${O.excluded[`${r.id}/${e}`]}`);
        return {state: v === null ? measured : "value", text, color: v === null ? "" : q.signed ? diverging(v, reach) : sequential(v, 0, reach),
          tip: [v === null ? ({missing: "no measurement", outside: "would need a photo outside the sweep"}[measured] || "rejected") : q.signed ? `${text} µm` : q.scale === "count" ? `${v} of 2 edges` : num(v, 4), r.id + (r.role ? ` (${r.role})` : ""), ...left]};
      }});
  }
  const name = state.analysis === "geometric" && q.at ? q.label.replace("measured", "interpolated") : q.label;
  $("map-title").textContent = `${name}${q.at ? `: ${D.positions[state.position].toFixed(3)} mm` : ""}, ${sweepName(state.sweep).toLowerCase()}.`
    + (q.signed ? " Negative is closer to the lens, positive is farther." : "")
    + (state.quantity === "tilt" ? " Left after subtracting one plane per edge direction: apparent behavior of the whole system." : "")
    + (state.analysis !== "geometric" ? "" : q.at ? " Tilt-compensated: interpolated between samples; “out” would need a photo outside the sweep."
      : state.quantity === "offset" ? " Tilt-compensated: each fitted peak moved by its region's distance." : " Raw value: this quantity does not change with the mode.")
    + (state.quantity === "nominal" && D.nominal_index === null ? " Nominal was not measured in this run." : "");
  const unit = q.signed ? " µm" : "";
  scaleLegend($("map-legend"), {view: state.view, colors: q.signed ? SIGNED : RAMP, low: q.signed ? `−${num(reach, 0)}${unit}` : "0",
    high: q.signed ? `+${num(reach, 0)}${unit}` : num(reach, digits), middle: q.signed ? "grey = 0" : "same scale for both edge directions"});
}
// --- How sharpness moves over the photo -------------------------------------------------------
let F = D.modes.raw.field;
const MODES = {
  mtf50: {text: v => v.toFixed(4), unit: " cycles/px", color: v => sequential(v, ...F.scales.mtf50)},
  relative: {text: v => `×${v.toFixed(2)}`, unit: " the field average", color: v => diverging(Math.log2(v), F.scales.relative)},
  difference: {text: v => `${v > 0 ? "+" : ""}${v.toFixed(4)}`, unit: " cycles/px", color: v => diverging(v, F.scales.difference)},
};
function fieldValues() {
  const s = F.sweeps[state.sweep], i = state.position;
  return state.mode === "difference" ? s.difference[F.references.indexOf(state.reference)][i] : s[state.mode][i];
}
function fieldView() {
  const s = F.sweeps[state.sweep], i = state.position, mode = MODES[state.mode], values = fieldValues(), peak = s.sharpest[i];
  const at = `${D.positions[i].toFixed(3)} mm`, reference = `${D.positions[state.reference].toFixed(3)} mm`;
  const why = {invalid: "measured but rejected", missing: "no measurement", outside: "at least one region would need a photo outside the sweep"};
  $("field-position").value = i;
  $("field-position").setAttribute("aria-valuetext", at);
  $("field-position-text").textContent = at;
  fieldMap($("field-map"), {view: "sensor", label: `Sharpness over the photo at ${at}. The values are in the table beside the map.`, cell: r => {
    const k = F.regions.indexOf(r.id), v = values[k], kind = s.state[i][k];
    const partial = kind === "partial" ? "not measured at every distance, so not in the average" : "";
    return {state: v !== null ? "value" : kind === "missing" ? "missing" : kind === "invalid" ? "rejected" : kind === "outside" ? "outside" : "other", text: v === null ? "" : mode.text(v), color: v === null ? "" : mode.color(v),
      steady: kind === "steady", mark: peak && peak.region === r.id,
      tip: [v === null ? why[kind] || "cannot be compared with the reference" : mode.text(v) + mode.unit, r.id, ...(partial ? [partial] : []), ...(peak && peak.region === r.id ? ["sharpest region"] : [])]};
  }});
  const ends = {mtf50: [RAMP, F.scales.mtf50[0].toFixed(4), `${F.scales.mtf50[1].toFixed(4)} cycles/px`, "same scale at every distance"],
    relative: [SIGNED, `×${(2 ** -F.scales.relative).toFixed(2)} less sharp`, `×${(2 ** F.scales.relative).toFixed(2)} sharper`, "grey = field average"],
    difference: [SIGNED, `−${F.scales.difference.toFixed(4)} loss`, `+${F.scales.difference.toFixed(4)} gain`, "grey = no change; n/a = not measured at every distance"]}[state.mode];
  scaleLegend($("field-legend"), {view: "sensor", colors: ends[0], low: ends[1], high: ends[2], middle: ends[3], field: true});
  const box = $("field-readout");
  box.replaceChildren();
  add(box, "h3", {}, `${at}, ${sweepName(state.sweep).toLowerCase()}`);
  const between = F.between.find(b => b.sweeps.includes(state.sweep + 1));
  const lines = [["Sharpest region", peak ? `${peak.region}, ${Math.abs(peak.dx_px).toFixed(0)} px ${peak.dx_px < 0 ? "left" : "right"} and ${Math.abs(peak.dy_px).toFixed(0)} px ${peak.dy_px < 0 ? "above" : "below"} the middle of the photo` : "–"],
    ["Field average", s.mean[i] === null ? "–" : `${num(s.mean[i], 4)} cycles/px over ${s.steady} regions`],
    ["Relative standard deviation", s.relative_sd[i] === null ? "–" : `${(100 * s.relative_sd[i]).toFixed(1)}%`],
    [`Correlation with ${reference}`, num(s.correlation[F.references.indexOf(state.reference)][i])],
    ...(between ? [[`Correlation between sweeps ${between.sweeps.join(" and ")}`, `${num(between.y[i])} over ${between.regions} regions`]] : [])];
  const table = add(add(box, "table"), "tbody");
  for (const [name, value] of lines) { const row = add(table, "tr"); add(row, "th", {scope: "row"}, name); add(row, "td", {}, value); }
  const all = $("field-table");
  all.replaceChildren();
  const full = add(all, "table"), head = add(add(full, "thead"), "tr"), body = add(full, "tbody");
  for (const t of ["Region", "MTF50", "Relative", `Change from ${reference}`, "Measurement"]) add(head, "th", {scope: "col"}, t);
  F.regions.forEach((name, k) => {
    const row = add(body, "tr"), d = s.difference[F.references.indexOf(state.reference)][i][k];
    const kind = {steady: "at every distance", partial: "not at every distance", invalid: "rejected", missing: "none", outside: "outside the shared range"}[s.state[i][k]];
    for (const t of [name, num(s.mtf50[i][k], 4), num(s.relative[i][k], 2), num(d, 4), kind]) add(row, "td", {}, t);
  });
}
function fieldCurves() {
  const box = $("field-curves"), n = F.references.indexOf(state.reference), per = key => F.sweeps.map((s, i) => ({sweep: i, y: key(s)}));
  legend($("field-curves-legend"));
  box.replaceChildren();
  const neutral = [{stroke: "#191919", "stroke-dasharray": ""}, {stroke: "#191919", "stroke-dasharray": "7 4"}, {stroke: "#191919", "stroke-dasharray": "2 3"}];
  const pairs = [...F.sweeps.flatMap(s => s.correlation[n]), ...F.between.flatMap(b => b.y)];
  const least = pairs.some(v => v !== null && v < 0) ? -1 : 0;
  const plots = [
    ["Correlation with the reference distance", per(s => s.correlation[n]), {low: least, high: 1, zero: 0, digits: 3, name: "Correlation", reference: state.reference}],
    ["Correlation between sweeps (does the pattern repeat?)", F.between.map((b, i) => ({sweep: 0, y: b.y, name: `sweeps ${b.sweeps.join(" and ")}`, style: neutral[i % 3]})), {low: least, high: 1, zero: 0, digits: 3, name: "Correlation"}],
    ["Relative standard deviation", per(s => s.relative_sd), {low: 0, high: F.scales.relative_sd * 1.15, digits: 3, name: "Spread / average (lower is more even)"}],
    ["Field average", per(s => s.mean), {low: 0, high: F.scales.mean * 1.15, name: "MTF50 (cycles/px)"}],
    ["Sharpest region: left or right", per(s => s.dx), {low: -D.sensor.width / 2, high: D.sensor.width / 2, zero: 0, digits: 0, name: "px from the middle (negative is left)"}],
    ["Sharpest region: up or down", per(s => s.dy), {low: -D.sensor.height / 2, high: D.sensor.height / 2, zero: 0, digits: 0, name: "px from the middle (negative is up)"}],
  ];
  for (const [title, curves, y] of plots) {
    const cell = add(box, "div");
    add(cell, "h4", {}, title);
    const node = add(cell, "div", {class: "curve"});
    if (curves.some(c => c.y.some(v => v !== null))) curveChart(node, {curves, label: `${title} against working distance`, y: {floor: false, height: 240, ...y}});
    else add(node, "p", {class: "note"}, curves.length ? "Too few regions were measured at every distance." : "Needs two sweeps.");
  }
}
// --- How straight the chart lies --------------------------------------------------------------
const A = D.alignment;
function depthMap() {
  if (!A.available) return;
  const reach = Math.max(...A.regions.map(r => Math.abs(r.depth_offset_um))) || 1;
  fieldMap($("depth-map"), {view: "sensor", label: "Distance of each region from the lens compared with the chart center, in µm. The same values are in the table below.",
    cell: r => {
      const own = A.regions.find(x => x.region === r.id), v = own.depth_offset_um;
      return {state: "value", steady: true, text: `${v > 0 ? "+" : ""}${v.toFixed(0)}`, color: diverging(v, reach),
        tip: [`${v > 0 ? "+" : ""}${v.toFixed(0)} ± ${own.uncertainty_um.toFixed(0)} µm`, r.id, v > 0 ? "farther from the lens" : "closer to the lens"]};
    },
    overlay: (svg, k) => {
      const [x, y] = A.center.chart_center_px.map(v => v * k), [dx, dy] = A.tilt.direction_to_farther_side, L = 120;
      const g = add(svg, "g", {"pointer-events": "none"}), X = x + dx * L, Y = y + dy * L;
      for (const [color, width] of [["#fff", 8], ["#191919", 3.5]]) {
        add(g, "line", {x1: x, y1: y, x2: X, y2: Y, stroke: color, "stroke-width": width});
        add(g, "path", {d: `M${X + dx * 14} ${Y + dy * 14}L${X - dy * 9} ${Y + dx * 9}L${X + dy * 9} ${Y - dx * 9}Z`, fill: "#191919", stroke: "#fff", "stroke-width": 1.5});
      }
      const [px, py] = A.center.principal_point_px.map(v => v * k);
      for (const [color, width] of [["#fff", 5], ["#191919", 2]]) add(g, "path", {d: `M${px - 8} ${py}h16M${px} ${py - 8}v16`, stroke: color, "stroke-width": width});
    }});
  const box = $("depth-legend");
  scaleLegend(box, {view: "sensor", colors: SIGNED, low: `−${reach.toFixed(0)} µm closer`, high: `+${reach.toFixed(0)} µm farther`, middle: "grey = same as the center", plain: true});
  add(box, "p", {class: "note"}, "The cross is the principal point of the lens profile.");
}
function stability() {
  if (!A.available) return;
  const box = $("stability"), per = name => A.stability.per_sweep.map((s, i) => ({sweep: i, y: s[name]}));
  box.replaceChildren();
  legend($("stability-legend"));
  const reach = Math.max(A.tilt.total_deg, A.uncertainty.tilt_uncertainty_deg) * 1.4;
  for (const [title, curves, y] of [
    ["Horizontal tilt", per("horizontal_tilt_deg"), {low: -reach, high: reach, zero: 0, digits: 3, name: "degrees (positive: right side farther)"}],
    ["Vertical tilt", per("vertical_tilt_deg"), {low: -reach, high: reach, zero: 0, digits: 3, name: "degrees (positive: bottom farther)"}],
    ["Marker reprojection error", per("reprojection_rms_px"), {low: 0, high: A.reprojection.limit_rms_px * 1.1, zero: A.reprojection.limit_rms_px, digits: 2, name: `px RMS (line: limit ${A.reprojection.limit_rms_px} px)`}]]) {
    const cell = add(box, "div");
    add(cell, "h4", {}, title);
    curveChart(add(cell, "div", {class: "curve"}), {curves, label: `${title} against working distance`, y: {floor: false, height: 230, ...y}});
  }
}
function residuals() {
  const box = $("residuals"), all = Object.values(D.modes.focal.directions).flatMap(d => d.residuals || []);
  $("residual-view").hidden = state.analysis !== "focal";
  box.replaceChildren();
  if (state.analysis !== "focal") return;
  const reach = (Math.max(...all.map(p => Math.abs(p.residual_um))) || 1) * 1.1, far = Math.max(...all.map(p => p.radius_mm)) * 1.05;
  for (const [name, d] of Object.entries(D.modes.focal.directions)) {
    const cell = add(box, "div");
    add(cell, "h4", {}, `${name === "horizontal" ? "Horizontal" : "Vertical"} edges`);
    if (!d.available) { add(cell, "p", {class: "note"}, d.reason); continue; }
    const W = 520, H = 260, X = v => 56 + v / far * (W - 70), Y = v => 22 + (reach - v) / (2 * reach) * (H - 64);
    const svg = add(cell, "svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Best focus after removing the apparent tilt, ${name} edges`});
    add(svg, "text", {x: 4, y: 12}, "µm from the fitted plane");
    add(svg, "text", {x: W / 2, y: H - 6, "text-anchor": "middle"}, "Distance from the chart center (mm)");
    for (const v of ticks(-reach, reach, 5).out) {
      add(svg, "line", {x1: 56, x2: W - 14, y1: Y(v), y2: Y(v), stroke: Math.abs(v) < 1e-9 ? "#777" : "#e4e4e4"});
      add(svg, "text", {x: 50, y: Y(v) + 4, "text-anchor": "end"}, v.toFixed(0));
    }
    for (const v of ticks(0, far, 6).out) add(svg, "text", {x: X(v), y: H - 24, "text-anchor": "middle"}, v.toFixed(0));
    for (const p of d.residuals) {
      const dot = add(svg, "circle", {cx: X(p.radius_mm), cy: Y(p.residual_um), r: 4.5, stroke: "#fff", "stroke-width": 1, fill: sweepStyle(p.sweep - 1).stroke});
      dot.addEventListener("pointermove", e => showTip(e, [`${p.residual_um.toFixed(0)} µm`, `${p.region}, ${p.edge} edge, sweep ${p.sweep}`]));
      dot.addEventListener("pointerleave", hideTip);
    }
  }
}
const ANALYSES = {
  raw: ["Raw measurements", "Nothing is corrected."],
  geometric: ["Geometric tilt compensation", "Curves are shifted by each region's own distance. Distances refer to the chart center. Values between samples are interpolated."],
  focal: ["Apparent tilt removal", "Only best-focus distances change: the fitted plane is taken off. Scores and sharpness stay raw."],
};
function applyMode() {
  const geometric = D.modes.geometric, on = state.analysis === "geometric";
  O = on && geometric.objectives || D.modes.raw.objectives;
  F = on && geometric.field || D.modes.raw.field;
  if (!F.references.includes(state.reference)) state.reference = F.default_reference;
  options($("reference"), F.references.map(i => [i, `${D.positions[i].toFixed(3)} mm${i === D.nominal_index ? " (nominal)" : ""}`]), state.reference);
  $("analysis-text").textContent = ANALYSES[state.analysis][1];
  const note = (id, missing, what) => {
    $(id).hidden = !on && state.analysis !== "focal";
    $(id).textContent = state.analysis === "focal" ? `${what} are raw here: removing the apparent tilt only changes best-focus distances.`
      : missing ? `${what} are raw here. ${geometric.reasons.join(" ")}` : `${what} are tilt-compensated.`;
  };
  note("score-mode", !geometric.objectives, "These scores");
  note("field-mode", !geometric.field, "The values in this view");
  if (on && geometric.field) $("field-mode").textContent += " “out”: at this distance at least one region would need a photo outside the sweep.";
}
let timer = null;
function play(on) {
  clearInterval(timer);
  timer = null;
  $("play").textContent = on ? "⏸ Pause" : "▶ Play sweep";
  // A screen reader would otherwise read every step.
  $("field-readout").setAttribute("aria-live", on ? "off" : "polite");
  $("region-detail").setAttribute("aria-live", on ? "off" : "polite");
  if (!on) return;
  if (state.position >= D.positions.length - 1) selectPosition(0);
  timer = setInterval(() => {
    if (state.position >= D.positions.length - 1) return play(false);
    selectPosition(state.position + 1);
  }, Number($("speed").value));
}
// Only what depends on the chosen distance; the curves just move their marker.
function selectPosition(i) {
  state.position = i;
  for (const node of [$("score-curve"), ...document.querySelectorAll(".curve")]) node.choose?.();
  readout(); maps(); fieldView(); depthMap(); regionDetail();
}
function render() {
  for (const id of ["region", "edge", "objective", "sweep", "quantity", "view"]) $(id).value = state[id];
  applyMode();
  $("analysis").value = state.analysis;
  $("field-sweep").value = state.sweep; $("mode").value = state.mode; $("reference").value = state.reference;
  result(); scoreChart(); readout(); maps(); fieldView(); fieldCurves(); depthMap(); stability(); residuals();
  regionMap(); legend($("region-legend")); regionDetail();
}
function filterFits() {
  const text = $("filter").value.trim().toLowerCase(), fit = $("filter-fit").value, rows = [...$("fits").tBodies[0].rows];
  for (const row of rows) row.hidden = !(row.textContent.toLowerCase().includes(text) && (!fit || row.cells[3].textContent === fit));
  $("filter-count").textContent = `${rows.filter(r => !r.hidden).length} of ${rows.length} fits shown`;
}

// Without a single frame there is nothing to draw; the static page says why.
if (D.positions.length) start();
function start() {
  document.body.classList.add("js");
  options($("region"), D.regions.map(r => [r.id, r.id + (r.role ? ` (${r.role})` : "")]), state.region);
  options($("edge"), ["top", "bottom", "left", "right"].map(e => [e, e]), state.edge);
  options($("objective"), Object.entries(O.entries).map(([k, e]) => [k, e.label + (e.available ? "" : " (not available)")]), state.objective);
  options($("sweep"), D.sweeps.map((s, i) => [i, sweepName(i)]), state.sweep);
  options($("quantity"), Object.entries(QUANTITIES).map(([k, q]) => [k, q.label,
    (k === "nominal" && D.nominal_index === null) || (k === "tilt" && !D.modes.focal.available)]), state.quantity);
  options($("field-sweep"), D.sweeps.map((s, i) => [i, sweepName(i)]), state.sweep);
  options($("analysis"), Object.entries(ANALYSES).map(([k, [label]]) => [k, label + (k === "raw" || D.modes[k].available ? "" : " (not available)"), k !== "raw" && !D.modes[k].available]), "raw");
  for (const k of ["geometric", "focal"]) if (D.modes[k].reasons.length) add($("analysis-reasons"), "li", {}, `${ANALYSES[k][0]}${D.modes[k].available ? ", partly" : ""} not available: ${D.modes[k].reasons.join(" ")}`);
  $("analysis").addEventListener("change", e => {
    play(false);
    state.analysis = e.target.value;
    if (state.analysis === "focal") state.quantity = "tilt";
    else if (state.quantity === "tilt") state.quantity = "selected";
    render();
  });
  $("alignment-view").hidden = !A.available;
  $("mode").addEventListener("change", e => { state.mode = e.target.value; fieldView(); });
  $("reference").addEventListener("change", e => { state.reference = Number(e.target.value); fieldView(); fieldCurves(); });
  $("play").addEventListener("click", () => play(!timer));
  $("speed").addEventListener("change", () => { if (timer) play(true); });
  $("field-position").max = $("position").max = Math.max(0, D.positions.length - 1);
  for (const id of ["region", "edge", "objective", "quantity", "view"]) $(id).addEventListener("change", e => { state[id] = e.target.value; render(); });
  for (const id of ["sweep", "field-sweep"]) $(id).addEventListener("change", e => { state.sweep = Number(e.target.value); render(); });
  for (const id of ["position", "field-position"]) $(id).addEventListener("input", e => { play(false); selectPosition(Number(e.target.value)); });
  $("band").addEventListener("change", e => { state.band = e.target.checked; scoreChart(); });
  $("filter").addEventListener("input", filterFits); $("filter-fit").addEventListener("change", filterFits);
  let width = innerWidth;
  addEventListener("resize", () => { if (innerWidth !== width) { width = innerWidth; render(); } });
  render(); filterFits();
}
