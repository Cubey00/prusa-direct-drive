"""The run's report.html: one offline page with embedded data, style and script.

On top the same card as in the app (`result.card`), one curve and one map; the rest is folded. Every number
is calculated here or in `reports` / `objectives` / `result`; the script only draws. Without JavaScript the card
and the folded tables remain.
"""
from collections import Counter, defaultdict
import html
import json
from pathlib import Path
import re

import numpy as np

from .quality import required_regions
from .result import card

ASSETS = Path(__file__).with_name("report_assets")
EDGES = ("top", "bottom", "left", "right")

# Plain-language explanations; the keys are reasons with their numbers replaced by "N" (group_reason).
EXPLANATIONS = {
    "fewer_than_five_positions": "The edge was measured at fewer than five distances, too few to fit a peak.",
    "peak_not_bracketed": "The sharpest sample is at or next to an end of the sweep. Best focus may lie outside it.",
    "peak_below_noise_floor": "Even the sharpest sample is no clearer than noise on a fully blurred edge.",
    "flat_curve": "Sharpness hardly changes over the sweep, so no distance stands out.",
    "non_concave_fit": "The samples around the maximum do not form a peak.",
    "unstable_peak": "The fitted peak falls outside the samples next to the maximum.",
    "Clipped edge ROI": "Too many pixels around the edge are fully white or black: overexposed or underexposed.",
    "Low edge contrast": "The edge hardly stands out from the paper.",
    "Edge is curved, distorted or poorly localized": "No straight line fits the edge: strong blur, noise or distortion.",
    "Edge not visible throughout ROI": "The edge could not be followed over the whole sample area.",
    "Local slanted square not found": "The square was not recognized near its expected place.",
    "Local square too far from chart registration": "The square found is too far from its expected place.",
    "Square search ROI crosses image border": "The square lies partly outside the photo.",
    "Edge ROI crosses image border": "The edge lies too close to the side of the photo.",
    "Square too small for reliable edge analysis": "The square covers too few pixels.",
    "Insufficient edge margin": "Too little of the image on one side of the edge.",
    "Insufficient subpixel phase coverage": "The edge runs too straight along the pixel rows to be sampled finely.",
    "Edge angle N degrees outside configured limits":
        "The edge runs almost along the pixel rows, or is turned too far, for this method.",
}


def group_reason(reason):
    return re.sub(r"\d+(?:\.\d+)?", "N", reason)


def count_reasons(rows):
    """[{reason, count, explanation}] of the rejected rows, most frequent first."""
    counts = Counter(group_reason(r["reason"] or "No reason recorded") for r in rows if not r["valid"])
    return [dict(reason=reason, count=count, explanation=EXPLANATIONS.get(reason, ""))
            for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def position(value):
    """Commanded WD as a key: the same command in another sweep is the same position."""
    return round(float(value), 6)


def _mean(values):
    values = [v for v in values if v is not None]
    return float(np.mean(values)) if values else None


def _nearest(located):
    """Fill the distances where a square was not found with its place at the nearest one (drawing only)."""
    known = [i for i, p in enumerate(located) if p is not None]
    return [located[min(known, key=lambda k: abs(k - i))] if known else None for i in range(len(located))]


def build_data(summary, recipe, chart, rows, fits, frames):
    """Everything the page's script draws, as plain JSON values. `frames`: the chart_detection rows."""
    sweeps = list(range(recipe.repetitions))
    positions = sorted({position(f["commanded_wd_mm"]) for f in frames})
    at = {p: i for i, p in enumerate(positions)}
    photos = Counter((f["repetition"], position(f["commanded_wd_mm"])) for f in frames)
    groups, rejected, places = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        spot = position(r["commanded_wd_mm"])
        if r["valid"] and r.get("mtf50_cpp") is not None:
            groups[r["region"], r["edge"], r["repetition"], spot].append(r["mtf50_cpp"])
        if not r["valid"]:
            rejected[r["region"], r["edge"]].append(r)
        if r.get("x_px") is not None:
            places[r["region"], spot].append((r["x_px"], r["y_px"]))
    by_fit = {(f["region"], f["edge"], f["repetition"]): f for f in fits}
    field, section, result = summary["field_distribution"], summary["focus_objectives"], summary["focus_result"]
    center, *corners = required_regions(chart)
    regions = []
    for column, name in enumerate(field["regions"]):
        edges = {}
        for edge in EDGES:
            own = [[groups[name, edge, s, p] for p in positions] for s in sweeps]
            edges[edge] = dict(
                y=[[_mean(v) for v in line] for line in own], valid=[[len(v) for v in line] for line in own],
                rejected=[dict(count=r["count"], why=r["explanation"] or r["reason"]) for r in count_reasons(rejected[name, edge])],
                fits=[dict(valid=f["valid"], wd=f.get("best_wd_mm"), y=f.get("best_metric"),
                           why=EXPLANATIONS.get(f["reason"], f["reason"])) for f in (by_fit[name, edge, s] for s in sweeps)])
        per_sweep = [[line[column] for line in sweep["mtf50_cpp"]] for sweep in field["sweeps"]]
        located = [np.mean(places[name, p], axis=0).tolist() if places[name, p] else None for p in positions]
        regions.append(dict(
            id=name, role="center" if name == center else "corner" if name in corners else "", edges=edges,
            sweeps=per_sweep, mtf50=[_mean(values) for values in zip(*per_sweep)],
            seen=[any(sweep["state"][i][column] != "missing" for sweep in field["sweeps"]) for i in range(len(positions))],
            px=_nearest(located)))
    drawn = [v for r in regions for v in r["mtf50"] if v is not None]
    score = []
    for curve in section["curves"]:
        line = [None] * len(positions)
        for p, value in zip(curve["commanded_wd_mm"], curve.get("roi_mean", ())):
            line[at[position(p)]] = value
        score.append(dict(sweep=curve["sweep"] - 1, y=line))
    found = section["objectives"]["roi_mean"]["candidate"]
    start = position(found["sampled_max_wd_mm"]) if found else position(recipe.nominal_wd_mm)
    spots = [r["px"][0] for r in regions if positions and r["px"][0] is not None]
    gaps = [np.hypot(a[0] - b[0], a[1] - b[1]) for i, a in enumerate(spots) for b in spots[:i]]
    roi = section["roi"]
    return _compact(dict(
        positions=positions, start_index=at.get(start, 0), nominal_wd_mm=recipe.nominal_wd_mm,
        sweeps=[dict(number=s + 1, photos=[photos[s, p] for p in positions]) for s in sweeps],
        score=score, good_range=result["good_range_mm"],
        peaks=[dict(sweep=s["sweep"] - 1, wd=s["fit"]["best_wd_mm"], y=s["fit"]["best_metric"])
               for s in found["per_sweep"] if s["fit"]["valid"]] if found else [],
        scale=[min(drawn, default=0), max(drawn, default=1)], cell_px=0.9 * float(min(gaps, default=300)), roi=roi,
        sensor=dict(zip(("width", "height"), (roi or {}).get("frame_px", (recipe.expected_width_px, recipe.expected_height_px)))),
        regions=regions))


def _compact(value):
    """Six significant digits are plenty to draw with and keep the page small; the files have them all."""
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return float(f"{value:.6g}") if isinstance(value, float) else value


def _card(summary, manifest):
    shown = card(summary, manifest)
    listed = lambda lines: "<ul>" + "".join(f"<li>{_e(line)}</li>" for line in lines) + "</ul>" if lines else ""
    why = f"<details><summary>Why provisional?</summary>{listed(shown['reasons'])}</details>" if shown["reasons"] else ""
    return (f"<section class='card'><h2>{_e(shown['title'])}</h2><p class='note'>{_e(shown['note'])}</p>{listed(shown['lines'])}"
            f"<p><strong>Next: {_e(shown['next'])}</strong></p>{why}</section>")


def _evenness(data, summary):
    """One sentence on the spread over the sensor circle at the sharpest distance."""
    result, scored = summary["focus_result"], set(summary["focus_objectives"]["regions"])
    if result["state"] != "found":
        return ""
    i = data["start_index"]
    values = [r["mtf50"][i] for r in data["regions"] if r["id"] in scored and r["mtf50"][i] is not None]
    return (f"<p>At {data['positions'][i]:g} mm the {len(values)} measured regions in the sensor circle lie between "
            f"{min(values):.3f} and {max(values):.3f}.</p>") if values else ""


def _others(section):
    rows = []
    for name, label in (("roi_mean", "Average in the sensor circle"), ("center", "Center of the chart"),
                        ("roi_p10", "Weakest areas in the circle (10th percentile)")):
        entry = section["objectives"][name]
        found = entry["candidate"]
        peaks = "; ".join(f"{s['fit']['best_wd_mm']:.2f} mm" if s["fit"]["valid"] else "no clear peak"
                          for s in found["per_sweep"]) if found else entry["decision"]["reasons"][0]
        rows.append((label, peaks, f"{found['sampled_max']:.4f}" if found else "–"))
    return ("<p>Another goal can have another best distance, because the parts of the photo are not sharpest at the same distance.</p>"
            + _table(("Sharpest for", "Peak per sweep", "Best MTF50"), rows))


def _checks(section):
    entry, roi, counts = section["objectives"]["roi_mean"], section["roi"], section["counts"]
    marks = dict(zip(("pass", "fail", "not_calibrated"), ("✓ yes", "✗ no", "? no limit set yet")))
    text = "<p>The app measures; it does not recommend a distance yet, because the limits for that are not set.</p>"
    if entry["checks"]:
        text += _table(("Check", "Result", "Detail"), [(c["label"], marks[c["result"]], c["detail"]) for c in entry["checks"]])
    else:
        text += f"<p>{_e(entry['decision']['reasons'][0])}</p>"
    text += (f"<p>Used: {counts['regions']} of {counts['chart_regions']} regions, {counts['edges']} of {counts['chart_edges']} edges.</p>"
             if roi else f"<p>{_e(section['roi_problem'])}</p>")
    if counts["excluded_edges"]:
        text += _table(("Edges not used", "Reason"), [(c["count"], c["reason"]) for c in counts["excluded_edges"]])
    for gap in section["missing_positions"]:
        text += (f"<p class='notice'>Sweep {gap['sweep']} misses {len(gap['wd_mm'])} planned distances"
                 f"{'' if gap['compared'] else ' and is not used'}.</p>")
    return text


def _tilt(section):
    """(short text for the fold's title, its content)."""
    if not section["available"]:
        return "not available", f"<p>{_e(section['reason'])}</p>"
    tilt, doubt, depth = section["tilt"], section["uncertainty"], section["depth_variation"]
    side = lambda value, positive, negative: f"{abs(value):.2f}°, {positive if value > 0 else negative} side farther from the lens"
    return f"{tilt['total_deg']:.2f}° ± {doubt['tilt_uncertainty_deg']:.2f}°", (
        "<p>Measured from the four markers. The results are not corrected for it.</p>" + _table(("Tilt", "Value"), [
            ("Horizontal", side(tilt["horizontal_deg"], "right", "left")),
            ("Vertical", side(tilt["vertical_deg"], "bottom", "top")),
            ("Difference in distance, whole chart", f"{depth['field_mm']:.2f} mm"),
            *([("Difference in distance, sensor circle", f"{depth['roi_mm']:.2f} mm")] if depth["roi_mm"] is not None else []),
            ("Largest change during the scan", f"{section['stability']['largest_change_deg']:.2f}°"),
            ("Photos used", f"{section['pose_frames']} of {section['total_frames']}")]))


def _rejected(rows, fits, frames):
    text = "".join(_table(("Count", "Reason"), [(r["count"], r["explanation"] or r["reason"]) for r in found], caption=title)
                   for title, found in (("Photos without the chart", count_reasons(frames)),
                                        ("Edges, per photo", count_reasons(rows)),
                                        ("Edges without a peak, per sweep", count_reasons(fits))) if found)
    return text or "<p>None.</p>"


def embed(data):
    """JSON that cannot end its script element, whatever text it holds."""
    text = json.dumps(data, allow_nan=False, separators=(",", ":"))
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def _e(value):
    return html.escape(str(value))


def _table(head, rows, *, caption="", ident=""):
    """`rows` hold text; everything is escaped."""
    return (f"<div class='scroll'><table{f' id={ident!r}' if ident else ''}>"
            + (f"<caption>{_e(caption)}</caption>" if caption else "")
            + "<thead><tr>" + "".join(f"<th scope='col'>{_e(h)}</th>" for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in row) + "</tr>" for row in rows)
            + "</tbody></table></div>")


def _distances(summary):
    verification = summary.get("working_distance_verification")
    if not verification:
        return ""
    return ("<h3>Distance measured with the camera</h3>"
            f"<p>Valid in {verification['validated_frames']} of {verification['total_frames']} photos, compared with the printer in "
            f"{verification['compared_frames']}; too different in {verification['warning_frames']}. The curves use the printer's "
            'distance. <a href="working_distance.csv">Distances per photo</a>.</p>')


def write_page(path, summary, recipe, chart, rows, fits, frames, wd_uncertainty_mm):
    data = build_data(summary, recipe, chart, rows, fits, frames)
    tilt, alignment = _tilt(summary["alignment"])
    notices = ["SIMULATED: this is not a measurement of the real camera."] if summary["simulated"] else []
    if summary["partial"]:
        notices.append("The scan stopped early, so photos are missing.")
    parts = dict(
        STYLE=(ASSETS / "report.css").read_text(encoding="utf-8"), SCRIPT=(ASSETS / "report.js").read_text(encoding="utf-8"),
        NOTICE="".join(f"<p class='notice'>{_e(n)}</p>" for n in notices), CARD=_card(summary, {}), EVENNESS=_evenness(data, summary),
        OTHERS=_others(summary["focus_objectives"]), CHECKS=_checks(summary["focus_objectives"]), TILT=tilt, ALIGNMENT=alignment,
        REJECTED=_rejected(rows, fits, frames), DISTANCES=_distances(summary), NOMINAL=f"{recipe.nominal_wd_mm:g}",
        WD_UNCERTAINTY=f"{wd_uncertainty_mm:g}", DATA=embed(data))
    page = (ASSETS / "page.html").read_text(encoding="utf-8")
    # One pass, so text inserted for one slot can never be taken for another slot.
    page = re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: parts[match[1]], page)
    target = Path(path) / "report.html"
    temp = target.with_suffix(".html.tmp")
    temp.write_text(page, encoding="utf-8")
    temp.replace(target)
