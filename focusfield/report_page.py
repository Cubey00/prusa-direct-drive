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

from .focus_fit import MIN_PEAK_MTF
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


def build_data(summary, recipe, chart, rows, fits, frames):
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
    by_fit = {(f["region"], f["edge"], f["repetition"]): f for f in fits}
    center, *corners = required_regions(chart)
    regions = []
    for square in chart["slanted_squares"]:
        name = f"r{square['row']}_c{square['col']}"
        edges = {}
        for edge in EDGES:
            mean, count = [], []
            for sweep in sweeps:
                values = [[r["fixed_mtf"] for r in groups[name, edge, sweep, p] if r["valid"]] for p in positions]
                mean.append([_mean(v) for v in values])
                count.append([len(v) for v in values])
            own = [by_fit[name, edge, s] for s in sweeps]
            peaks = [f["best_wd_mm"] for f in own if f["valid"]]
            edges[edge] = dict(
                mtf=mean, valid_frames=count, rejected=count_reasons(rejected[name, edge]),
                fits=[dict(valid=f["valid"], reason=f["reason"], explanation=EXPLANATIONS.get(f["reason"], ""),
                           best_wd_mm=f.get("best_wd_mm"), fit_uncertainty_mm=f.get("fit_uncertainty_mm"),
                           best_mtf=f.get("best_metric"), nominal_mtf=f["nominal_fixed_mtf"],
                           tilt_residual_mm=f.get("apparent_plane_residual_mm")) for f in own],
                repeat_difference_mm=max(peaks) - min(peaks) if len(peaks) > 1 else None)
        maps = {}
        for orientation, names in ORIENTATIONS.items():
            fitted = [[edges[e]["fits"][s] for e in names] for s in sweeps]
            good = [[f for f in pair if f["valid"]] for pair in fitted]
            peak = [_mean([f["best_wd_mm"] for f in pair]) for pair in good]
            tilt = [_mean([f["tilt_residual_mm"] for f in pair]) for pair in good]
            maps[orientation] = dict(
                accepted=[len(pair) for pair in good],
                mtf=[[_mean([edges[e]["mtf"][s][i] for e in names]) for i in range(len(positions))] for s in sweeps],
                nominal=[_mean([f["nominal_mtf"] for f in pair]) for pair in fitted],
                best=[_mean([f["best_mtf"] for f in pair]) for pair in good],
                offset_um=[None if v is None else 1000 * (v - recipe.nominal_wd_mm) for v in peak],
                tilt_um=[None if v is None else 1000 * v for v in tilt])
        # Where the square lies in the photo: its edges' midpoints, at each distance (it moves with WD).
        located = []
        for p in positions:
            points = [(r["x_px"], r["y_px"]) for e in EDGES for s in sweeps for r in groups[name, e, s, p]
                      if r.get("x_px") is not None]
            located.append(np.mean(points, axis=0).tolist() if points else None)
        regions.append(dict(id=name, x_mm=square["center_mm"][0], y_mm=square["center_mm"][1],
                            side_mm=square["side_mm"], edges=edges, maps=maps, px=located,
                            role="center" if name == center else "corner" if name in corners else ""))
    mtf_values = [v for r in regions for m in r["maps"].values()
                  for v in (*(x for sweep in m["mtf"] for x in sweep), *m["nominal"], *m["best"]) if v is not None]
    spread = {key: max((abs(v) for r in regions for m in r["maps"].values() for v in m[key] if v is not None),
                       default=0) for key in ("offset_um", "tilt_um")}
    field = chart["visible_field"]
    return dict(
        frequency_cpp=recipe.fixed_frequency_cpp, nominal_wd_mm=recipe.nominal_wd_mm,
        nominal_index=at.get(position(recipe.nominal_wd_mm)), peak_minimum=MIN_PEAK_MTF,
        frames_per_position=recipe.frames_per_position,
        sweeps=[dict(number=s + 1, direction="reverse" if recipe.reverse_alternate and s % 2 else "forward",
                     wd_mm=[_mean([f["wd_mm"] for f in taken[s, p]]) for p in positions],
                     frames=[len(taken[s, p]) for p in positions]) for s in sweeps],
        positions=positions, sensor=dict(width=recipe.expected_width_px, height=recipe.expected_height_px),
        chart=dict(field=field, markers=[dict(id=m["id"], x=m["center_mm"][0], y=m["center_mm"][1],
                                              size=m["size_mm"]) for m in chart["fiducials"]]),
        regions=regions, scales=dict(mtf=max(mtf_values, default=0) or 1, **spread))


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
    return (f"<section><h2>Where to search next</h2><p>{_e(advice['message'])}</p>"
            f"<p class='note'>Scope: every edge on the whole chart, inside and outside the sensor circle. Edge widths "
            f"over the sweep: {votes['closer']} sharper closer, {votes['farther']} sharper farther, "
            f"{votes['inside']} sharpest inside the sweep; edges without a clear trend do not vote. This says where "
            "to look, not where best focus is.</p></section>")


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


def write_page(path, summary, recipe, chart, rows, fits, frames, wd_uncertainty_mm):
    data = build_data(summary, recipe, chart, rows, fits, frames)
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
                        ("mtf_20mm_map.png", f"MTF at the fixed nominal {recipe.nominal_wd_mm:g} mm plane"),
                        ("best_mtf_map.png", "Best fitted regional MTF; each region at its own distance"),
                        ("apparent_tilt_residual_map.png", "Residual after separately fitted apparent plane")))
    fit_rows = [(f["region"], f["edge"], f["repetition"] + 1, "accepted" if f["valid"] else "rejected",
                 _num(f.get("best_wd_mm")), _num(f.get("fit_uncertainty_mm")), _num(f.get("best_metric")),
                 _num(f["nominal_fixed_mtf"]), _num(f.get("repeatability_std_mm")), f["reason"]) for f in fits]
    reasons = "".join(f"<li>{_e(r)}</li>" for r in summary["measurement_rejection_reasons"])
    page = (ASSETS / "page.html").read_text(encoding="utf-8")
    parts = dict(
        STYLE=(ASSETS / "report.css").read_text(encoding="utf-8"), NOTICE=notice,
        STATUS=_status(summary, recipe),
        REASONS=f"<details><summary>Why this is not a valid measurement ({len(summary['measurement_rejection_reasons'])} "
                f"reasons)</summary><ul>{reasons}</ul></details>" if reasons else "",
        NEXT=_next_step(summary), COVERAGE=_coverage(data, summary, fits),
        FIT_REASONS=_reason_table("Rejected focus fits", fits),
        EDGE_REASONS=_reason_table("Rejected edge measurements (per edge and frame)", rows),
        FRAME_REASONS=_reason_table("Frames where the chart was not found", frames),
        FIT_TABLE=_table(("Region", "Edge", "Sweep", "Fit", "Best WD (mm)", "Fit uncertainty (mm)", "Best fitted MTF",
                          "MTF at nominal", "Repeat SD (mm)", "Reason"), fit_rows, ident="fits"),
        DISTANCES=_distances(summary), PLOTS=plots, FREQUENCY=f"{recipe.fixed_frequency_cpp:g}",
        NOMINAL=f"{recipe.nominal_wd_mm:g}", WD_UNCERTAINTY=f"{wd_uncertainty_mm:g}", DATA=embed(data),
        SCRIPT=(ASSETS / "report.js").read_text(encoding="utf-8"))
    # One pass, so text inserted for one slot can never be taken for another slot.
    page = re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: parts[match[1]], page)
    target = Path(path) / "report.html"
    temp = target.with_suffix(".html.tmp")
    temp.write_text(page, encoding="utf-8")
    temp.replace(target)
