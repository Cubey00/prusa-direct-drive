"use strict";
// Draws the values calculated in Python (report_page.build_data); it computes no results itself.
const D = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
const RAMP = ["#cce3fd","#b6d5f8","#9dc8f7","#84b9f3","#6aabf1","#519ced","#338ced","#257de0","#2370cd","#1b64be","#1757ac","#0f4a96","#0e3d7e"];
const DASH = ["", "7 4", "2 3"];
const num = (v, d = 3) => v === null || v === undefined ? "–" : v.toFixed(d);
const state = {region: D.regions.find(r => r.role === "center").id, edge: "top"};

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
function curveChart(node, {curves, marks = [], band = null, label, selected = null, onSelect = null, tip = null}) {
  node.replaceChildren();
  const W = Math.max(300, node.clientWidth || 560), H = 320, L = 52, R = 14, T = 34, B = 44;
  const known = D.sweeps.flatMap(s => s.wd_mm).filter(v => v !== null);
  const svg = add(node, "svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label});
  if (!known.length) { add(svg, "text", {x: W / 2, y: H / 2, "text-anchor": "middle"}, "No frames"); return; }
  let x0 = Math.min(...known), x1 = Math.max(...known);
  const pad = (x1 - x0 || 1) * 0.03; x0 -= pad; x1 += pad;
  const values = [...curves.flatMap(c => c.y), ...marks.map(m => m.y), ...(band ? band.high : [])].filter(v => v !== null);
  const top = Math.max(D.peak_minimum, ...values) * 1.15;
  const X = v => L + (v - x0) / (x1 - x0) * (W - L - R), Y = v => H - B - v / top * (H - T - B);
  const yt = ticks(0, top, 5), xt = ticks(x0, x1, W < 450 ? 4 : 7);
  for (const v of yt.out) {
    add(svg, "line", {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: "#e4e4e4"});
    add(svg, "text", {x: L - 7, y: Y(v) + 4, "text-anchor": "end"}, v.toFixed(yt.digits));
  }
  for (const v of xt.out) add(svg, "text", {x: X(v), y: H - B + 18, "text-anchor": "middle"}, v.toFixed(xt.digits));
  add(svg, "text", {x: (L + W - R) / 2, y: H - 6, "text-anchor": "middle"}, "Printer-derived working distance (mm)");
  add(svg, "text", {x: 4, y: 12}, `MTF at ${D.frequency_cpp} cycles/px`);
  add(svg, "line", {x1: L, x2: W - R, y1: Y(D.peak_minimum), y2: Y(D.peak_minimum), stroke: "#777", "stroke-width": 1.5, "stroke-dasharray": "6 4"});
  add(svg, "text", {x: L + 4, y: Y(D.peak_minimum) - 5}, `Minimum for an edge's peak ${D.peak_minimum}`);
  if (D.nominal_wd_mm >= x0 && D.nominal_wd_mm <= x1) {
    const x = X(D.nominal_wd_mm);
    add(svg, "line", {x1: x, x2: x, y1: T - 4, y2: H - B, stroke: "#191919", "stroke-dasharray": "2 3"});
    add(svg, "path", {d: `M${x - 5} ${T - 10}h10l-5 7z`, fill: "#191919"});
    add(svg, "text", {x, y: T - 14, "text-anchor": "middle"}, "nominal");
  } else add(svg, "text", {x: W - R, y: 12, "text-anchor": "end"}, `Nominal ${D.nominal_wd_mm} mm lies outside this sweep`);
  if (selected !== null) {
    const x = X(D.positions[selected]);
    add(svg, "line", {x1: x, x2: x, y1: T, y2: H - B, stroke: "#6a4ce2", "stroke-width": 2, opacity: .6});
    add(svg, "path", {d: `M${x - 6} ${H - B}h12l-6 -8z`, fill: "#6a4ce2"});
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
  if (onSelect) { area.style.cursor = "pointer"; area.addEventListener("click", event => onSelect(nearest(event))); }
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
  curveChart($("region-curve"), {curves: e.mtf.map((y, i) => ({sweep: i, y})), marks, selected: state.position ?? null, onSelect: window.selectPosition,
    label: `Sharpness of region ${r.id}, ${state.edge} edge, against working distance`,
    tip: i => e.valid_frames.map((n, s) => `${n[i]} of ${D.sweeps[s].frames[i]} frames valid in sweep ${D.sweeps[s].number}`)});
  const box = $("region-detail");
  box.replaceChildren();
  add(box, "p", {}, marks.length ? "Diamonds mark the fitted peak of each sweep." : "No accepted peak for this edge.");
  if (e.repeat_difference_mm !== null) add(box, "p", {}, `The sweeps' fitted peaks lie ${num(e.repeat_difference_mm)} mm apart.`);
  const table = add(box, "table"), head = add(add(table, "thead"), "tr"), body = add(table, "tbody");
  for (const t of ["Sweep", "Peak (fitted)", "Best MTF (fitted)", "MTF at nominal (measured)", "Result"]) add(head, "th", {scope: "col"}, t);
  e.fits.forEach((f, i) => {
    const row = add(body, "tr");
    for (const t of [sweepName(i), f.valid ? `${num(f.best_wd_mm)} ± ${num(f.fit_uncertainty_mm)} mm` : "–", num(f.best_mtf, 4), num(f.nominal_mtf, 4),
      f.valid ? "accepted" : `rejected: ${f.explanation || f.reason}`]) add(row, "td", {}, t);
  });
  if (e.rejected.length) {
    add(box, "p", {class: "note"}, "Rejected frames of this edge:");
    const list = add(box, "ul", {class: "note"});
    for (const x of e.rejected) add(list, "li", {}, `${x.count} × ${x.reason}`);
  }
}
function render() {
  $("region").value = state.region; $("edge").value = state.edge;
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
$("region").addEventListener("change", e => { state.region = e.target.value; render(); });
$("edge").addEventListener("change", e => { state.edge = e.target.value; render(); });
$("filter").addEventListener("input", filterFits); $("filter-fit").addEventListener("change", filterFits);
let width = innerWidth;
addEventListener("resize", () => { if (innerWidth !== width) { width = innerWidth; render(); } });
render(); filterFits();
