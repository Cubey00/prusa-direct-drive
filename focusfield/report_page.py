"""The run's report.html: one offline page with embedded data, style and script.

Every number shown is calculated here (or in `reports` / `objectives`); the script only draws and
switches between them. Without JavaScript the status, the tables and the PNG plots remain readable.
"""
from collections import Counter, defaultdict
import html
import json
from pathlib import Path
import re

import numpy as np

from .field_maps import display
from .focus_fit import MIN_PEAK_MTF50
from .quality import required_regions

ASSETS = Path(__file__).with_name("report_assets")
EDGES = ("top", "bottom", "left", "right")
ORIENTATIONS = dict(horizontal=("top", "bottom"), vertical=("left", "right"))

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


def build_data(summary, recipe, chart, rows, fits, frames, compensated=()):
    """Everything the page's script shows, as plain JSON values. `frames`: the chart_detection rows."""
    sweeps = list(range(recipe.repetitions))
    positions = sorted({position(f["commanded_wd_mm"]) for f in frames})
    at = {p: i for i, p in enumerate(positions)}
    taken = defaultdict(list)
    for frame in frames:
        taken[frame["repetition"], position(frame["commanded_wd_mm"])].append(frame)
    groups = defaultdict(list)
    for row in rows:
        groups[row["region"], row["edge"], row["repetition"], position(row["commanded_wd_mm"])].append(row)
    rejected = defaultdict(list)
    for row in rows:
        if not row["valid"]:
            rejected[row["region"], row["edge"]].append(row)
    shifted = {(r["region"], r["edge"], r["repetition"], position(r["commanded_wd_mm"])): r for r in compensated}
    depth = {r["region"]: r["depth_offset_um"] for r in summary["alignment"].get("regions", [])} if compensated else {}
    by_fit = {(f["region"], f["edge"], f["repetition"]): f for f in fits}
    center, *corners = required_regions(chart)
    regions = []
    for square in chart["slanted_squares"]:
        name = f"r{square['row']}_c{square['col']}"
        edges = {}
        for edge in EDGES:
            mean, count = [], []
            for sweep in sweeps:
                values = [[r["mtf50_cpp"] for r in groups[name, edge, sweep, p] if r["valid"] and r.get("mtf50_cpp") is not None]
                          for p in positions]
                mean.append([_mean(v) for v in values])
                count.append([len(v) for v in values])
            own = [by_fit[name, edge, s] for s in sweeps]
            peaks = [f["best_wd_mm"] for f in own if f["valid"]]
            edges[edge] = dict(
                mtf=mean, valid_frames=count, rejected=count_reasons(rejected[name, edge]),
                fits=[dict(valid=f["valid"], reason=f["reason"], explanation=EXPLANATIONS.get(f["reason"], ""),
                           best_wd_mm=f.get("best_wd_mm"), fit_uncertainty_mm=f.get("fit_uncertainty_mm"),
                           best_mtf=f.get("best_metric"), nominal_mtf=f["nominal_mtf50_cpp"],
                           tilt_residual_mm=f.get("apparent_plane_residual_mm")) for f in own],
                repeat_difference_mm=max(peaks) - min(peaks) if len(peaks) > 1 else None)
        maps = {}
        for orientation, names in ORIENTATIONS.items():
            fitted = [[edges[e]["fits"][s] for e in names] for s in sweeps]
            good = [[f for f in pair if f["valid"]] for pair in fitted]
            peak = [_mean([f["best_wd_mm"] for f in pair]) for pair in good]
            tilt = [_mean([f["tilt_residual_mm"] for f in pair]) for pair in good]
            maps[orientation] = dict(
                # Why a cell has no value: the edges were found but rejected, or there is nothing to judge.
                state=[["value" if any(edges[e]["valid_frames"][s][i] for e in names) else
                        "rejected" if any(groups[name, e, s, p] for e in names) else "missing"
                        for i, p in enumerate(positions)] for s in sweeps],
                accepted=[len(pair) for pair in good],
                mtf=[[_mean([edges[e]["mtf"][s][i] for e in names]) for i in range(len(positions))] for s in sweeps],
                nominal=[_mean([f["nominal_mtf"] for f in pair]) for pair in fitted],
                best=[_mean([f["best_mtf"] for f in pair]) for pair in good],
                offset_um=[None if v is None else 1000 * (v - recipe.nominal_wd_mm) for v in peak],
                tilt_um=[None if v is None else 1000 * v for v in tilt])
        corrected = {}
        if depth:
            for orientation, names in ORIENTATIONS.items():
                own = [[[shifted[name, e, s, p] for e in names] for p in positions] for s in sweeps]
                corrected[orientation] = dict(
                    mtf=[[_mean([r["mtf50_cpp"] for r in pair if r["valid"] and r["mtf50_cpp"] is not None]) for pair in line] for line in own],
                    state=[["value" if any(r["valid"] for r in pair) else
                            "outside" if pair[0]["reason"].startswith("outside") else "rejected" for pair in line] for line in own],
                    offset_um=[None if v is None else v + depth[name] for v in maps[orientation]["offset_um"]])
        # Where the square lies in the photo: its edges' midpoints, at each distance (it moves with WD).
        located = []
        for p in positions:
            points = [(r["x_px"], r["y_px"]) for e in EDGES for s in sweeps for r in groups[name, e, s, p]
                      if r.get("x_px") is not None]
            located.append(np.mean(points, axis=0).tolist() if points else None)
        regions.append(dict(id=name, x_mm=square["center_mm"][0], y_mm=square["center_mm"][1],
                            side_mm=square["side_mm"], edges=edges, maps=maps, corrected=corrected,
                            depth_um=depth.get(name), px=_nearest(located),
                            role="center" if name == center else "corner" if name in corners else ""))
    mtf_values = [v for r in regions for m in r["maps"].values()
                  for v in (*(x for sweep in m["mtf"] for x in sweep), *m["nominal"], *m["best"]) if v is not None]
    spread = {key: max((abs(v) for r in regions for m in r["maps"].values() for v in m[key] if v is not None),
                       default=0) for key in ("offset_um", "tilt_um")}
    spread["offset_um"] = max([spread["offset_um"], *(abs(v) for r in regions for c in r["corrected"].values()
                                                      for v in c["offset_um"] if v is not None)])
    field = chart["visible_field"]
    objectives = summary["focus_objectives"]
    recommended = objectives["objectives"][objectives["default_objective"]]["decision"]["recommended_wd_mm"]
    start = at.get(position(recommended)) if recommended is not None else at.get(position(recipe.nominal_wd_mm))
    places = [r["px"][0] for r in regions if positions and r["px"][0] is not None]
    gaps = [np.hypot(a[0] - b[0], a[1] - b[1]) for i, a in enumerate(places) for b in places[:i]]
    correction = summary["tilt_compensation"]
    raw = dict(objectives=_objectives(objectives, at, recipe, len(positions)),
               field=_compact(display(summary["field_distribution"])))
    view = correction["field"] and _compact(_spread_field(display(correction["field"]), correction["field"], at, len(positions)))
    if view:        # one color scale, so switching the mode only shows a change in the values
        ours, theirs = raw["field"]["scales"], view["scales"]
        joint = {k: max(ours[k], theirs[k]) for k in ours if k != "mtf50"}
        joint["mtf50"] = [min(ours["mtf50"][0], theirs["mtf50"][0]), max(ours["mtf50"][1], theirs["mtf50"][1])]
        raw["field"]["scales"] = view["scales"] = joint
    return dict(
        modes=dict(raw=raw, geometric=dict(
            available=correction["available"], reasons=correction["reasons"],
            objectives=correction["objectives"] and _objectives(correction["objectives"], at, recipe, len(positions), objectives),
            field=view),
            focal=summary["focal_tilt"]),
        alignment=_compact(summary["alignment"]), start_index=start or 0,
        offsets_um=[1000 * (p - recipe.nominal_wd_mm) for p in positions], cell_px=0.9 * float(min(gaps, default=300)),
        nominal_wd_mm=recipe.nominal_wd_mm,
        nominal_index=at.get(position(recipe.nominal_wd_mm)), peak_minimum=MIN_PEAK_MTF50,
        frames_per_position=recipe.frames_per_position,
        sweeps=[dict(number=s + 1, direction="reverse" if recipe.reverse_alternate and s % 2 else "forward",
                     wd_mm=[_mean([f["wd_mm"] for f in taken[s, p]]) for p in positions],
                     frames=[len(taken[s, p]) for p in positions]) for s in sweeps],
        positions=positions, sensor=dict(zip(("width", "height"), (objectives["roi"] or {}).get(
            "frame_px", (recipe.expected_width_px, recipe.expected_height_px)))),
        chart=dict(field=field, markers=[dict(id=m["id"], x=m["center_mm"][0], y=m["center_mm"][1],
                                              size=m["size_mm"]) for m in chart["fiducials"]]),
        regions=regions, scales=dict(mtf=max(mtf_values, default=0) or 1, **spread))


def _compact(value):
    """Six significant digits are plenty to draw with and keep the page small; analysis.json has them all."""
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return float(f"{value:.6g}") if isinstance(value, float) else value


def _spread_field(shown, section, at, count):
    """A field view of fewer distances put on the page's whole list: the others hold no value."""
    spots = [at[position(p)] for p in section["commanded_wd_mm"]]
    none = [None] * len(section["regions"])
    def whole(values, empty=None):
        line = [empty] * count
        for spot, value in zip(spots, values):
            line[spot] = value
        return line
    for sweep in shown["sweeps"]:
        for name in ("mean", "relative_sd", "sharpest", "dx", "dy"):
            sweep[name] = whole(sweep[name])
        for name in ("mtf50", "relative"):
            sweep[name] = whole(sweep[name], none)
        sweep["state"] = whole(sweep["state"], ["outside"] * len(none))
        sweep["correlation"] = [whole(line) for line in sweep["correlation"]]
        sweep["difference"] = [whole(grid, none) for grid in sweep["difference"]]
    for pair in shown["between"]:
        pair["y"] = whole(pair["y"])
    return dict(shown, references=[spots[i] for i in shown["references"]], default_reference=spots[shown["default_reference"]])


def _objectives(section, at, recipe, count, chosen=None):
    """The objectives for the script: curves put on the page's list of distances, None where not compared.
    `chosen`: the section whose edge list was used, when this one has none of its own."""
    curves = []
    for curve in section["curves"]:
        spots = [at.get(position(p)) for p in curve["commanded_wd_mm"]]
        placed = dict(sweep=curve["sweep"] - 1)
        for name in ("roi_mean", "center", "roi_p10", "p90", "spread", "balanced"):
            if name in curve:
                line = [None] * count
                for spot, value in zip(spots, curve[name]):
                    line[spot] = value
                placed[name] = line
        curves.append(placed)
    entries = {}
    for name, entry in section["objectives"].items():
        found, recommended = entry["candidate"], entry["decision"]["recommended_wd_mm"]
        entries[name] = dict(
            label=entry["label"], formula=entry["formula"], use=entry["use"], available=entry["available"],
            checks=entry["checks"], decision=entry["decision"],
            offset_um=None if recommended is None else 1000 * (recommended - recipe.nominal_wd_mm),
            recommended_index=None if recommended is None else at[position(recommended)],
            max_index=at[position(found["sampled_max_wd_mm"])] if found else None,
            peaks=[dict(sweep=s["sweep"] - 1, wd_mm=s["fit"]["best_wd_mm"], mtf=s["fit"]["best_metric"])
                   for s in found["per_sweep"] if s["fit"]["valid"]] if found else [])
    return dict(default=section["default_objective"], entries=entries, curves=curves, regions=section["regions"],
                roi=section["roi"], excluded={f"{e['region']}/{e['edge']}": e["reason"] for e in (chosen or section)["edges"]
                                              if not e["used"]})


RESULTS = dict(**{"pass": ("ok", "✓", "yes")}, fail=("no", "✗", "no"), not_calibrated=("open", "?", "limit not calibrated"))


def _decision(entry):
    """The default objective's outcome, for readers without JavaScript; the script redraws it."""
    reasons = "".join(f"<li>{_e(r)}</li>" for r in entry["decision"]["reasons"])
    return (f"<h3 class='headline'>{_e(entry['decision']['headline'])}</h3><p>{_e(entry['label'])}: "
            f"{_e(entry['formula'])}.</p><ul>{reasons}</ul>" + _table(("Evidence", "Result", "Detail"), [
                (c["label"], f"{RESULTS[c['result']][1]} {RESULTS[c['result']][2]}", c["detail"]) for c in entry["checks"]]))


def _comparison(section):
    rows = []
    for entry in section["objectives"].values():
        found = entry["candidate"]
        if not found:
            rows.append((entry["label"], entry["formula"], "not available", "–", "–", entry["decision"]["reasons"][0]))
            continue
        rows.append((
            entry["label"], entry["formula"],
            "; ".join(f"{s['sampled_max_wd_mm']:.3f} mm ({s['sampled_max']:.4f})" for s in found["per_sweep"]),
            "; ".join(f"{s['fit']['best_wd_mm']:.3f} ± {s['fit']['fit_uncertainty_mm']:.3f} mm" if s["fit"]["valid"]
                      else s["fit"]["reason"].replace("_", " ") for s in found["per_sweep"]),
            f"{found['sampled_max_wd_mm']:.3f} mm ({found['sampled_max']:.4f})", entry["decision"]["headline"]))
    return _table(("Objective", "Score", "Highest sample per sweep (exploratory)", "Fitted peak per sweep",
                   "Highest mean over the sweeps (exploratory)", "Outcome"), rows)


def _mode_comparison(summary):
    """Raw and compensated scores side by side, over the same edges and distances."""
    correction = summary["tilt_compensation"]
    if correction["objectives"] is None:
        return ("<h3>Raw against tilt-compensated</h3><p>Not available.</p><ul>"
                + "".join(f"<li>{_e(r)}</li>" for r in correction["reasons"]) + "</ul>")
    sections = (summary["focus_objectives"], correction["raw_same_distances"], correction["objectives"])
    def best(entry):
        found = entry["candidate"]
        return f"{found['sampled_max_wd_mm']:.3f} mm ({found['sampled_max']:.4f})" if found else "–"
    rows = [(entry["label"], *(best(part["objectives"][name]) for part in sections),
             sections[2]["objectives"][name]["decision"]["headline"]) for name, entry in sections[0]["objectives"].items()]
    shared = correction["objectives"]["curves"][0]["commanded_wd_mm"]
    return ("<h3>Raw against tilt-compensated</h3>"
            + _table(("Objective", "Raw, whole sweep", "Raw, shared distances", "Compensated, shared distances", "Outcome, compensated"), rows)
            + f"<p class='note'>Highest mean score over the sweeps, exploratory. Shared distances: {shared[0]:g} to {shared[-1]:g} mm, "
            "where every scored region can still be read inside the sweep. Both columns use the same edges, so the difference comes from the "
            "correction alone. Reading between two samples also averages their noise a little.</p>")


def _side(value, positive, negative):
    return f"{abs(value):.2f}°, {positive if value > 0 else negative} side farther from the lens"


def _alignment(summary):
    section, focal = summary["alignment"], summary["focal_tilt"]
    if not section["available"]:
        return f"<p class='notice'>Not available. {_e(section['reason'])}</p>"
    tilt, doubt, depth, center = section["tilt"], section["uncertainty"], section["depth_variation"], section["center"]
    weak = max(doubt["without_marker"], key=lambda m: m["change_deg"])
    roi = (f"{depth['roi_mm']:.2f} mm over {depth['roi_regions']} scored regions" if depth["roi_mm"] is not None else
           "– (no region is scored)")
    errors, fitted = section["reprojection"], section["lens"]["validation_rms_px"]
    text = _table(("Alignment of the chart", "Value"), [
        ("Total tilt", f"{tilt['total_deg']:.2f}° ± {doubt['tilt_uncertainty_deg']:.2f}°"),
        ("Horizontal part", _side(tilt["horizontal_deg"], "right", "left")),
        ("Vertical part", _side(tilt["vertical_deg"], "bottom", "top")),
        ("Depth variation, sampled field", f"{depth['field_mm']:.2f} mm over {depth['field_regions']} regions"),
        ("Depth variation, sensor circle", roi),
        ("Chart center from the principal point", f"{center['offset_px'][0]:+.0f} px in x, {center['offset_px'][1]:+.0f} px in y"),
        ("Optical axis from the chart center", "{:+.2f} mm in chart X, {:+.2f} mm in chart Y".format(*center["axis_from_chart_center_mm"])),
        ("Largest change of the tilt during the sweeps", f"{section['stability']['largest_change_deg']:.2f}°"),
        ("Marker reprojection error", f"{errors['mean_rms_px']:.2f} px RMS on average, {errors['worst_rms_px']:.2f} px at worst "
                                      f"(limit {errors['limit_rms_px']:g} px)"),
        ("Photos with a pose", f"{section['pose_frames']} of {section['total_frames']}")])
    text += (f"<h3>How reliable is this?</h3><p>The uncertainty combines the scatter of the marker fit ({doubt['fit_scatter_deg']:.2f}°) "
             f"and the largest change when one marker is left out ({weak['change_deg']:.2f}°, marker {weak['marker']}). Photos agree to within "
             f"{section['stability']['frame_sd_deg']:.2f}°, but that does not show a steady error. The lens profile counts too: if its "
             f"principal point were {doubt['principal_point_sensitivity']['step_px']:g} px off, the tilt would change by up to "
             f"{doubt['principal_point_sensitivity']['change_deg']:.2f}°. Its real error is not recorded, so it is not part of the ± value."
             + (f" The profile's own check photos fitted to {min(fitted):.1f} to {max(fitted):.1f} px." if fitted else "") + "</p>")
    text += "<h3>Chart tilt and focal tilt are different things</h3><p>" + _e(focal["note"]) + "</p>"
    rows = []
    pair = lambda v: "{:+.1f} / {:+.1f}".format(*v)
    for name, entry in focal["directions"].items():
        if entry["available"]:
            rows.append((f"{name.capitalize()} edges", pair(entry["slope_um_per_mm"]), pair(entry["expected_from_chart_um_per_mm"]),
                         pair(entry["remaining_um_per_mm"])))
    if rows:
        text += _table(("Slope in µm per mm (chart X / Y)", "Fitted to best focus", "Explained by chart tilt", "Left over"), rows)
    if focal["reasons"]:
        text += ("<p>The focal tilt cannot be fitted reliably here:</p><ul>" + "".join(f"<li>{_e(r)}</li>" for r in focal["reasons"]) + "</ul>")
    return text


def _depth_table(summary):
    return _table(("Region", "Distance from the chart center's (µm)", "Uncertainty (± µm)"), [
        (r["region"], f"{r['depth_offset_um']:+.0f}", f"{r['uncertainty_um']:.0f}") for r in summary["alignment"].get("regions", [])])


def _circle(section):
    roi, counts = section["roi"], section["counts"]
    text = (f"<p>Sensor circle saved with the run: centre ({roi['centre_px'][0]:.0f}, {roi['centre_px'][1]:.0f}) px, radius "
            f"{roi['radius_px']:.0f} px in a {roi['frame_px'][0]} × {roi['frame_px'][1]} px photo.</p>" if roi else
            f"<p>{_e(section['roi_problem'])} ROI scores are not available.</p>")
    text += (f"<p>Scored: {counts['regions']} of {counts['chart_regions']} regions with {counts['edges']} of "
             f"{counts['chart_edges']} edges. {_e(section['inclusion_rule'])}</p>")
    if counts["excluded_edges"]:
        text += _table(("Edges left out", "Reason"), [(c["count"], c["reason"]) for c in counts["excluded_edges"]])
    inside = section["center"]["inside_circle"]
    where = "inside" if inside else "not completely inside" if inside is False else "at an unknown place relative to"
    text += f"<p>The chart's center region {_e(section['center']['region'])} lies {where} the circle.</p>"
    for gap in section["missing_positions"]:
        use = "" if gap["compared"] else " This sweep is not compared."
        text += (f"<p class='notice'>Sweep {gap['sweep']} misses {len(gap['wd_mm'])} planned distances: "
                 f"{_e(', '.join(f'{p:g}' for p in gap['wd_mm'][:12]))}{' …' if len(gap['wd_mm']) > 12 else ''} mm.{use}</p>")
    return text


def embed(data):
    """JSON that cannot end its script element, whatever text it holds."""
    text = json.dumps(data, allow_nan=False, separators=(",", ":"))
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def _e(value):
    return html.escape(str(value))


def _num(value, digits=3):
    return "–" if value is None else f"{value:.{digits}f}"


def _table(head, rows, *, caption="", ident=""):
    """`rows` hold text; everything is escaped."""
    return (f"<div class='scroll'><table{f' id={ident!r}' if ident else ''}>"
            + (f"<caption>{_e(caption)}</caption>" if caption else "")
            + "<thead><tr>" + "".join(f"<th scope='col'>{_e(h)}</th>" for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in row) + "</tr>" for row in rows)
            + "</tbody></table></div>")


def _reason_table(title, rows):
    found = count_reasons(rows)
    if not found:
        return f"<h3>{_e(title)}</h3><p>None.</p>"
    return f"<h3>{_e(title)}</h3>" + _table(("Count", "Reason", "What it means"),
                                           [(r["count"], r["reason"], r["explanation"]) for r in found])


def _status(summary, recipe):
    state = lambda ok: ("ok", "✓") if ok else ("no", "✗")
    items = [
        (summary["acquisition_complete"], f"Acquisition complete: {summary['acquisition_complete']}.",
         f"{summary['total_frames']} frames; partial analysis: {summary['partial']}."),
        (summary["analysis_complete"], f"Analysis complete: {summary['analysis_complete']}.",
         f"Valid chart frames: {summary['valid_frames']} / {summary['total_frames']}."),
        (summary["nominal_plane_qa_passed"], f"Nominal-plane QA passed: {summary['nominal_plane_qa_passed']}.",
         f"Requested nominal WD: {recipe.nominal_wd_mm:g} mm. Nominal-plane command acquired: "
         f"{summary['nominal_plane_measured']}. Separate nominal-plane measurement required: "
         f"{summary['separate_nominal_plane_required']}."),
        (summary["qa_passed"], f"Data QA passed: {summary['qa_passed']}.",
         "Full field: the center and the corner regions need an accepted peak in every sweep."),
        (summary["measurement_valid"], f"Measurement valid: {summary['measurement_valid']}.",
         "Physical validation: data QA plus the fixture, camera, timing and reference checks."),
    ]
    return "<ul class='status'>" + "".join(
        f"<li class='{state(ok)[0]}'><span aria-hidden='true'>{state(ok)[1]}</span> <strong>{_e(title)}</strong> "
        f"{_e(detail)}</li>" for ok, title, detail in items) + "</ul>"


def _coverage(data, summary, fits):
    regions = data["regions"]
    rows = []
    for index, sweep in enumerate(data["sweeps"]):
        good = [f for f in fits if f["valid"] and f["repetition"] == index]
        required = [r for r in regions if r["role"]]
        with_fit = [r["id"] for r in required if any(f["region"] == r["id"] for f in good)]
        rows.append((f"Sweep {sweep['number']} ({sweep['direction']})", f"{len(good)} / {4 * len(regions)}",
                     f"{len({f['region'] for f in good})} / {len(regions)}",
                     f"{', '.join(with_fit) or 'none'} (of {', '.join(r['id'] for r in required)})"))
    return (f"<p>Valid focus fits: {summary['valid_focus_fits']} / {summary['total_focus_fits']}. One fit is one "
            "edge in one sweep.</p>"
            + _table(("Sweep", "Accepted fits", "Regions with a fit", "Center and corner regions with a fit"), rows))


def _next_step(summary):
    advice = summary.get("focus_range") or {}
    if not advice.get("message"):
        return ""
    votes = advice["votes"]
    own = advice.get("circle_votes")            # missing in older analyses
    circle = (f" Inside the sensor circle: {own['closer']} sharper closer, {own['farther']} sharper farther, "
              f"{own['inside']} sharpest inside the sweep." if own else "")
    return (f"<section><h2>Where to search next</h2><p>{_e(advice['message'])}</p>"
            f"<p class='note'>Scope: every edge on the whole chart, inside and outside the sensor circle. Edge widths "
            f"over the sweep: {votes['closer']} sharper closer, {votes['farther']} sharper farther, "
            f"{votes['inside']} sharpest inside the sweep; edges without a clear trend do not vote.{circle} This says where "
            "to look, not where best focus is.</p></section>")


def _field_note(summary, recipe):
    section = summary["field_distribution"]
    values = [v for s in section["sweeps"] for line in s["mtf50_cpp"] for v in line if v is not None]
    if not values:
        return "<p class='notice'>No region has a usable MTF50 in both edge directions, so there is nothing to map.</p>"
    # sfr.slanted_edge looks at most 32 analysis samples either side of the edge.
    step = 1 / (64 * (2 if recipe.pixel_format.startswith("Bayer") else 1))
    counts = ", ".join(f"{len(s['steady_regions'])} in sweep {s['sweep']}" for s in section["sweeps"])
    text = (f"<p class='note'>Regions measured at every distance: {counts}, of {len(section['regions'])}. MTF50 in this run lies between "
            f"{min(values):.4f} and {max(values):.4f} cycles per sensor pixel. The analysis window resolves frequencies in "
            f"steps of at least {step:.4f}")
    text += ("; values this close to that step are set partly by the window, so small differences are not reliable.</p>"
             if np.median(values) < 4 * step else ".</p>")
    return text


def _distances(summary):
    verification = summary.get("working_distance_verification")
    if not verification:
        return ""
    return ("<h2>Working-distance verification</h2>"
            f"<p>{verification['validated_frames']} / {verification['total_frames']} frames have validated optical WD. "
            f"{verification['compared_frames']} frames have a comparable printer WD; "
            f"{verification['warning_frames']} exceed the discrepancy threshold.</p>"
            '<p>Focus curves use printer-derived WD. See <a href="working_distance.csv">per-frame printer WD, '
            'optical WD, difference and pose quality</a>.</p>')


def write_page(path, summary, recipe, chart, rows, fits, frames, wd_uncertainty_mm, compensated=()):
    data = build_data(summary, recipe, chart, rows, fits, frames, compensated)
    section = summary["focus_objectives"]
    notices = []
    if summary["simulated"]:
        notices.append("SIMULATED data: this is not a measurement of the real camera.")
    else:
        notices.append("PROVISIONAL: hardware and processing validation required."
                       if not summary["measurement_valid"] else "")
    if summary["partial"]:
        notices.append("PARTIAL RUN: the acquisition did not finish, so distances or frames are missing.")
    notice = "".join(f"<p class='notice'>{_e(n)}</p>" for n in notices if n)
    plots = "".join(f'<figure><img src="{name}" alt="{_e(label)}"><figcaption>{_e(label)}</figcaption></figure>'
                    for name, label in (
                        ("through_focus_curves.png", "Through-focus curves; orientations and repeats preserved in CSV"),
                        ("focus_distance_map.png", "Apparent best focus distance; not intrinsic Petzval curvature"),
                        ("mtf_20mm_map.png", f"MTF50 at the fixed nominal {recipe.nominal_wd_mm:g} mm plane"),
                        ("best_mtf_map.png", "Best fitted regional MTF50; each region at its own distance"),
                        ("apparent_tilt_residual_map.png", "Residual after separately fitted apparent plane")))
    fit_rows = [(f["region"], f["edge"], f["repetition"] + 1, "accepted" if f["valid"] else "rejected",
                 _num(f.get("best_wd_mm")), _num(f.get("fit_uncertainty_mm")), _num(f.get("best_metric")),
                 _num(f["nominal_mtf50_cpp"]), _num(f.get("repeatability_std_mm")), f["reason"]) for f in fits]
    reasons = "".join(f"<li>{_e(r)}</li>" for r in summary["measurement_rejection_reasons"])
    page = (ASSETS / "page.html").read_text(encoding="utf-8")
    parts = dict(
        STYLE=(ASSETS / "report.css").read_text(encoding="utf-8"), NOTICE=notice,
        RESULT=_decision(section["objectives"][section["default_objective"]]), COMPARISON=_comparison(section),
        MODE_COMPARISON=_mode_comparison(summary), ALIGNMENT=_alignment(summary), DEPTH_TABLE=_depth_table(summary),
        COMPENSATED_LINK=' · <a href="compensated_results.csv">Tilt-compensated values</a>' if compensated else "",
        CIRCLE=_circle(section), FIELD_NOTE=_field_note(summary, recipe), STATUS=_status(summary, recipe),
        REASONS=f"<details><summary>Why this is not a valid measurement ({len(summary['measurement_rejection_reasons'])} "
                f"reasons)</summary><ul>{reasons}</ul></details>" if reasons else "",
        NEXT=_next_step(summary), COVERAGE=_coverage(data, summary, fits),
        FIT_REASONS=_reason_table("Rejected focus fits", fits),
        EDGE_REASONS=_reason_table("Rejected edge measurements (per edge and frame)", rows),
        FRAME_REASONS=_reason_table("Frames where the chart was not found", frames),
        FIT_TABLE=_table(("Region", "Edge", "Sweep", "Fit", "Best WD (mm)", "Fit uncertainty (mm)", "Best fitted MTF50",
                          "MTF50 at nominal", "Repeat SD (mm)", "Reason"), fit_rows, ident="fits"),
        DISTANCES=_distances(summary), PLOTS=plots, FREQUENCY=f"{recipe.fixed_frequency_cpp:g}",
        NOMINAL=f"{recipe.nominal_wd_mm:g}", WD_UNCERTAINTY=f"{wd_uncertainty_mm:g}", DATA=embed(data),
        SCRIPT=(ASSETS / "report.js").read_text(encoding="utf-8"))
    # One pass, so text inserted for one slot can never be taken for another slot.
    page = re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: parts[match[1]], page)
    target = Path(path) / "report.html"
    temp = target.with_suffix(".html.tmp")
    temp.write_text(page, encoding="utf-8")
    temp.replace(target)
