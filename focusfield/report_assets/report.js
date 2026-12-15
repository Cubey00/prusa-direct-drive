"use strict";
// Draws the values calculated in Python (report_page.build_data); it computes no results itself.
const D = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
const RAMP = ["#cce3fd","#b6d5f8","#9dc8f7","#84b9f3","#6aabf1","#519ced","#338ced","#257de0","#2370cd","#1b64be","#1757ac","#0f4a96","#0e3d7e"];
const DASH = ["", "7 4", "2 3"];
const num = (v, d = 3) => v === null || v === undefined ? "–" : v.toFixed(d);
const O = D.objectives;
const COOL = ["#cce3fd","#9dc8f7","#6aabf1","#338ced","#1b64be","#0f4a96"], WARM = ["#fbd5d3","#f7b3b1","#f38f8e","#ec6b6b","#dc3c3d","#a82526"];
const MARK = {pass: ["ok", "✓", "yes"], fail: ["no", "✗", "no"], not_calibrated: ["open", "?", "limit not calibrated"]};
const state = {region: D.regions.find(r => r.role === "center").id, edge: "top", objective: O.default, position: D.start_index,
  sweep: O.curves.length ? O.curves[0].sweep : 0, quantity: "selected", view: "sensor", band: false};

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
function curveChart(node, {curves, marks = [], band = null, label, recommended = null, tip = null, y: axis = {}}) {
  node.replaceChildren();
  const W = Math.max(300, node.clientWidth || 560), H = axis.height || 320, L = 52, R = 14, T = 34, B = 44;
  const known = D.sweeps.flatMap(s => s.wd_mm).filter(v => v !== null);
  const svg = add(node, "svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label});
  if (!known.length) { add(svg, "text", {x: W / 2, y: H / 2, "text-anchor": "middle"}, "No frames"); return; }
  let x0 = Math.min(...known), x1 = Math.max(...known);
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
  add(svg, "text", {x: (L + W - R) / 2, y: H - 6, "text-anchor": "middle"}, "Printer-derived working distance (mm)");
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
  const chosen = add(svg, "g");
  const choose = () => {
    chosen.replaceChildren();
    const x = X(D.positions[state.position]);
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
  for (const c of curves) {
    const wd = D.sweeps[c.sweep].wd_mm;
    for (const run of runs(c.y, wd)) add(svg, "path", {d: "M" + run.map(i => `${X(wd[i])} ${Y(c.y[i])}`).join("L"),
      fill: "none", "stroke-width": 2, "stroke-linejoin": "round", ...sweepStyle(c.sweep)});
    c.y.forEach((v, i) => { if (v !== null && wd[i] !== null) add(svg, "circle", {cx: X(wd[i]), cy: Y(v), r: 2.6, fill: sweepStyle(c.sweep).stroke}); });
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
    return D.positions.reduce((best, p, i) => Math.abs(p - wd) < Math.abs(D.positions[best] - wd) ? i : best, 0);
  };
  area.addEventListener("pointermove", event => {
    const i = nearest(event), x = X(D.positions[i]);
    hair.setAttribute("x1", x); hair.setAttribute("x2", x); hair.setAttribute("visibility", "visible");
    showTip(event, [`${D.positions[i].toFixed(3)} mm commanded`, ...curves.map(c => `${num(c.y[i], 4)}  ${sweepName(c.sweep)}`), ...(tip ? tip(i) : [])]);
  });
  area.addEventListener("pointerleave", () => { hair.setAttribute("visibility", "hidden"); hideTip(); });
  area.style.cursor = "pointer";
  area.addEventListener("click", event => selectPosition(nearest(event)));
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
  const marks = e.fits.flatMap((f, i) => f.valid ? [{wd: f.best_wd_mm, y: f.best_mtf, sweep: i, label: num(f.best_wd_mm)}] : []);
  curveChart($("region-curve"), {curves: e.mtf.map((y, i) => ({sweep: i, y})), marks,
    label: `Sharpness of region ${r.id}, ${state.edge} edge, against working distance`,
    tip: i => e.valid_frames.map((n, s) => `${n[i]} of ${D.sweeps[s].frames[i]} frames valid in sweep ${D.sweeps[s].number}`)});
  const box = $("region-detail");
  box.replaceChildren();
  add(box, "p", {}, marks.length ? "Diamonds mark the fitted peak of each sweep." : "No accepted peak for this edge.");
  if (e.repeat_difference_mm !== null) add(box, "p", {}, `The sweeps' fitted peaks lie ${num(e.repeat_difference_mm)} mm apart.`);
  const table = add(box, "table"), head = add(add(table, "thead"), "tr"), body = add(table, "tbody");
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
function fieldMap(node, {view, label, cell, title}) {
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
    const scored = O.regions.includes(r.id);
    const look = c.state === "value" ? {fill: c.color} : c.state === "rejected" ? {fill: gap} : {fill: "#fff"};
    add(g, "rect", {x: x - size / 2, y: y - size / 2, width: size, height: size, rx: 3, ...look,
      stroke: r.id === state.region ? "#191919" : c.state === "value" && scored ? "none" : "#777",
      "stroke-width": r.id === state.region ? 3 : 1, "stroke-dasharray": scored || r.id === state.region ? "" : "4 3"});
    if (c.state === "value") add(g, "text", {x, y: y + 4, "text-anchor": "middle", style: `font-size:${Math.min(12, size / 3.6)}px;fill:${dark(c.color) ? "#fff" : "#191919"}`}, c.text);
    else if (c.state === "missing") add(g, "text", {x, y: y + 4, "text-anchor": "middle"}, "none");
    if (c.mark) add(g, "circle", {cx: x, cy: y, r: size * .62, fill: "none", stroke: "#191919", "stroke-width": 2.5});
    g.addEventListener("click", () => { state.region = r.id; render(); });
    g.addEventListener("pointermove", e => showTip(e, c.tip));
    g.addEventListener("pointerleave", hideTip);
  }
  if (sensor && O.roi) add(svg, "circle", {cx: O.roi.centre_px[0] * k, cy: O.roi.centre_px[1] * k, r: O.roi.radius_px * k, fill: "none",
    stroke: "#191919", "stroke-width": 2, "stroke-dasharray": "8 4", "pointer-events": "none"});
  const lost = D.regions.filter(r => sensor && !r.px[state.position]).map(r => r.id);
  if (lost.length) add(node, "p", {class: "note"}, `Never found in a photo, so not on this map: ${lost.join(", ")}.`);
}
// One color scale with its ends named, and what the other marks mean.
function scaleLegend(node, {colors, low, high, middle = "", view}) {
  node.replaceChildren();
  const row = add(node, "div", {class: "scale"});
  add(row, "span", {}, low);
  const ramp = add(row, "span", {class: "ramp", "aria-hidden": "true"});
  for (const c of colors) add(ramp, "i", {style: `background:${c}`});
  add(row, "span", {}, high + (middle ? ` (${middle})` : ""));
  const key = (draw, text) => { const s = add(row, "svg", {viewBox: "0 0 22 22", "aria-hidden": "true"}); draw(s); add(row, "span", {}, text); };
  key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: hatch(s), stroke: "#777"}), "measured but rejected");
  key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: "#fff", stroke: "#777"}), "no measurement");
  key(s => add(s, "rect", {x: 2, y: 2, width: 18, height: 18, fill: "#fff", stroke: "#777", "stroke-dasharray": "4 3"}), "dashed edge: not in the ROI score");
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
  legend($("score-legend"), [entry.label, ...(band ? [`Band: spatial variation in sweep ${D.sweeps[band.sweep].number}`] : [])]);
  if (!curves.length) {
    $("score-curve").replaceChildren();
    add($("score-curve"), "p", {class: "notice"}, `No curve for ${entry.label}. ${entry.decision.reasons[0]}`);
    return;
  }
  curveChart($("score-curve"), {curves, band, recommended: entry.recommended_index, marks: entry.peaks.map(p => ({wd: p.wd_mm, y: p.mtf, sweep: p.sweep, label: num(p.wd_mm)})),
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
  for (const side of ["horizontal", "vertical"]) fieldMap($(`map-${side}`), {view: state.view,
    label: `${q.label}, ${side} edges. Values are also in the files and in the region table.`,
    cell: r => {
      const m = r.maps[side], v = q.at ? m.mtf[state.sweep][state.position] : m[q.key][state.sweep];
      const measured = q.at || state.quantity === "nominal" ? m.state[state.sweep][q.at ? state.position : D.nominal_index] || "missing" : "rejected";
      const text = v === null ? "" : q.scale === "count" ? `${v}/2` : v.toFixed(digits);
      const names = side === "horizontal" ? ["top", "bottom"] : ["left", "right"];
      const left = names.filter(e => O.excluded[`${r.id}/${e}`]).map(e => `${e}: not scored, ${O.excluded[`${r.id}/${e}`]}`);
      return {state: v === null ? measured : "value", text, color: v === null ? "" : q.signed ? diverging(v, reach) : sequential(v, 0, reach),
        tip: [v === null ? (measured === "missing" ? "no measurement" : "rejected") : q.signed ? `${text} µm` : q.scale === "count" ? `${v} of 2 edges` : num(v, 4), r.id + (r.role ? ` (${r.role})` : ""), ...left]};
    }});
  $("map-title").textContent = `${q.label}${q.at ? `: ${D.positions[state.position].toFixed(3)} mm` : ""}, ${sweepName(state.sweep).toLowerCase()}.`
    + (q.signed ? " Negative is closer to the lens, positive is farther." : "")
    + (state.quantity === "tilt" ? " Left after subtracting one plane per edge direction: apparent behavior of the whole system." : "")
    + (state.quantity === "nominal" && D.nominal_index === null ? " Nominal was not measured in this run." : "");
  const unit = q.signed ? " µm" : "";
  scaleLegend($("map-legend"), {view: state.view, colors: q.signed ? SIGNED : RAMP, low: q.signed ? `−${num(reach, 0)}${unit}` : "0",
    high: q.signed ? `+${num(reach, 0)}${unit}` : num(reach, digits), middle: q.signed ? "grey = 0" : "same scale for both edge directions"});
}
// Only what depends on the chosen distance; the curves just move their marker.
function selectPosition(i) {
  state.position = i;
  for (const id of ["score-curve", "region-curve"]) $(id).choose?.();
  readout(); maps(); regionDetail();
}
function render() {
  for (const id of ["region", "edge", "objective", "sweep", "quantity", "view"]) $(id).value = state[id];
  result(); scoreChart(); readout(); maps();
  regionMap(); legend($("region-legend")); regionDetail();
}
function filterFits() {
  const text = $("filter").value.trim().toLowerCase(), fit = $("filter-fit").value, rows = [...$("fits").tBodies[0].rows];
  for (const row of rows) row.hidden = !(row.textContent.toLowerCase().includes(text) && (!fit || row.cells[3].textContent === fit));
  $("filter-count").textContent = `${rows.filter(r => !r.hidden).length} of ${rows.length} fits shown`;
}

document.body.classList.add("js");
options($("region"), D.regions.map(r => [r.id, r.id + (r.role ? ` (${r.role})` : "")]), state.region);
options($("edge"), ["top", "bottom", "left", "right"].map(e => [e, e]), state.edge);
options($("objective"), Object.entries(O.entries).map(([k, e]) => [k, e.label + (e.available ? "" : " (not available)")]), state.objective);
options($("sweep"), D.sweeps.map((s, i) => [i, sweepName(i)]), state.sweep);
options($("quantity"), Object.entries(QUANTITIES).map(([k, q]) => [k, q.label, k === "nominal" && D.nominal_index === null]), state.quantity);
$("position").max = Math.max(0, D.positions.length - 1);
for (const id of ["region", "edge", "objective", "quantity", "view"]) $(id).addEventListener("change", e => { state[id] = e.target.value; render(); });
$("sweep").addEventListener("change", e => { state.sweep = Number(e.target.value); render(); });
$("position").addEventListener("input", e => selectPosition(Number(e.target.value)));
$("band").addEventListener("change", e => { state.band = e.target.checked; scoreChart(); });
$("filter").addEventListener("input", filterFits); $("filter-fit").addEventListener("change", filterFits);
let width = innerWidth;
addEventListener("resize", () => { if (innerWidth !== width) { width = innerWidth; render(); } });
render(); filterFits();
