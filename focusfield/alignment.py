"""How the chart lies relative to the camera, and what its tilt alone does to the working distance.

Pure. The pose comes from the four markers and the measured lens profile (`pose.estimate_chart_pose`).
A tilted chart puts every region at its own distance from the lens; `compensated_rows` re-reads each
edge's measured curve at that distance. It interpolates between two neighbouring samples only, never
beyond the sweep and never across a missing sample, and leaves the measurements themselves alone.

Geometric chart tilt (this module, from marker geometry) is not the apparent tilt of the focal surface
(`focus_fit.apparent_plane`, from best-focus distances), which also holds the lens and the sensor.
"""
from collections import defaultdict
from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
from scipy.optimize import least_squares

from .field_maps import field_distribution
from .objectives import HORIZONTAL, VERTICAL, focus_objectives, key
from .quality import required_regions
from .pose import _correspondences, estimate_chart_pose, estimate_planar_pose

SCHEMA_VERSION = 1
# Provisional limits, chosen so a correction is larger than its own error; not validated on a known tilt.
MIN_TILT_TO_UNCERTAINTY = 2.0
MIN_POSITIONS = 5               # what focus_fit.fit_peak needs
PRINCIPAL_STEP_PX = 10.0        # for the stated sensitivity to the lens profile

FRAME_FIELDS = ["image_id", "repetition", "wd_mm", "commanded_wd_mm", "valid", "reason", "tilt_deg", "horizontal_tilt_deg",
                "vertical_tilt_deg", "slope_x_um_per_mm", "slope_y_um_per_mm", "axial_distance_mm", "reprojection_rms_px",
                "max_corner_error_px", "marker_corner_method"]
COMPENSATED_FIELDS = ["repetition", "commanded_wd_mm", "region", "edge", "valid", "reason", "complete", "depth_offset_mm",
                      "source_wd_mm", "source_below_mm", "source_above_mm", "weight_above", "fixed_mtf", "mtf50_cpp",
                      "edge_width_px", "x_px", "y_px"]


def chart_center(chart):
    f = chart["visible_field"]
    return np.array([f["left"] + f["width"]/2, f["top"] + f["height"]/2])


def components(rotation_vector):
    """Signed tilt in the photo and the depth slope on the chart, of one pose.

    horizontal > 0: the right side of the photo is farther away; vertical > 0: the bottom is.
    slope: change of the distance along the optical axis per mm on the chart, along its own X and Y."""
    rotation = cv2.Rodrigues(np.asarray(rotation_vector, float))[0]
    normal = rotation[:, 2]
    return dict(tilt_deg=float(np.degrees(np.arccos(np.clip(normal[2], -1, 1)))),
                horizontal_tilt_deg=float(-np.degrees(np.arctan2(normal[0], normal[2]))),
                vertical_tilt_deg=float(-np.degrees(np.arctan2(normal[1], normal[2]))),
                slope=rotation[2, :2].copy(), normal=normal.copy())


def frame_alignment(chart, registration, recipe):
    """The pose of one registered photo as a flat row, or valid=False with the reason."""
    if recipe.lens_calibration is None:
        return dict(valid=False, reason="No lens profile in this run.")
    corners = registration["marker_corners_px"]
    try:
        pose = estimate_chart_pose(chart, corners, recipe.lens_calibration,
                                   max_reprojection_rms_px=recipe.quality.max_marker_reprojection_px)
    except (ValueError, cv2.error) as exc:
        return dict(valid=False, reason=str(exc))
    parts = components(pose.rotation_vector_rad)
    return dict(valid=True, reason="", tilt_deg=parts["tilt_deg"], horizontal_tilt_deg=parts["horizontal_tilt_deg"],
                vertical_tilt_deg=parts["vertical_tilt_deg"], slope_x_um_per_mm=1000*float(parts["slope"][0]),
                slope_y_um_per_mm=1000*float(parts["slope"][1]), axial_distance_mm=pose.camera_center_axial_distance_mm,
                reprojection_rms_px=pose.reprojection_rms_px, max_corner_error_px=pose.max_corner_error_px,
                marker_corner_method=registration.get("marker_corner_method", "detector"),
                axis_on_chart_mm=list(pose.axis_intersection_chart_xy_mm), chart_center_px=registration["chart_center_px"],
                corners=corners)


def describe_tilt(rotation_vector, chart):
    """The tilt of one photo in words, for the check before a scan."""
    parts, center = components(rotation_vector), chart_center(chart)
    depth = [float(parts["slope"] @ (np.array(s["center_mm"]) - center)) for s in chart["slanted_squares"]]
    across, down = parts["horizontal_tilt_deg"], parts["vertical_tilt_deg"]
    return (f"{parts['tilt_deg']:.2f}°: the {'right' if across > 0 else 'left'} side of the photo lies farther from the lens by "
            f"{abs(across):.2f}°, the {'bottom' if down > 0 else 'top'} by {abs(down):.2f}°. The distance to the lens differs by "
            f"{max(depth) - min(depth):.2f} mm over the squares")


def _angle(a, b):
    return float(np.degrees(np.arccos(np.clip(a @ b / np.linalg.norm(a) / np.linalg.norm(b), -1, 1))))


def _project(points, pose, lens, matrix):
    call = cv2.fisheye.projectPoints if lens.model == "fisheye" else cv2.projectPoints
    return call(points.reshape(-1, 1, 3), pose[:3], pose[3:], matrix, np.asarray(lens.dist_coeffs))[0].reshape(-1, 2)


def pose_uncertainty(chart, corners, recipe):
    """How far the tilt can be off, from one set of marker corners: the scatter of the fit and the largest change
    when one marker is left out. Frame-to-frame scatter is far smaller but says nothing about a steady error."""
    lens, limit = recipe.lens_calibration, recipe.quality.max_marker_reprojection_px
    points, pixels = _correspondences(chart, corners, lens.image_size_px)
    fit = lambda keep, lens=lens: estimate_planar_pose(points[keep], pixels[keep], lens, ambiguity_gap_px=0,
                                                       max_reprojection_rms_px=4*limit)
    everything = np.arange(16)
    pose = fit(everything)
    normal = components(pose.rotation_vector_rad)["normal"]
    without, changes = [], []
    for marker in range(4):
        other = components(fit(everything[everything//4 != marker]).rotation_vector_rad)
        changes.append(_angle(normal, other["normal"]))
        without.append(dict(marker=chart["fiducials"][marker]["id"], tilt_deg=other["tilt_deg"], change_deg=changes[-1]))
    matrix = np.asarray(lens.camera_matrix)
    start = np.r_[pose.rotation_vector_rad, pose.translation_mm]
    solution = least_squares(lambda p: (_project(points, p, lens, matrix) - pixels).ravel(), start, x_scale="jac")
    covariance = np.linalg.inv(solution.jac.T @ solution.jac) * 2*solution.cost / (solution.jac.shape[0] - 6)
    turn = np.column_stack([(components(solution.x[:3] + d)["normal"] - components(solution.x[:3] - d)["normal"]) / 2e-4
                            for d in 1e-4*np.eye(3)])
    scatter = np.trace(turn @ covariance[:3, :3] @ turn.T)       # of the chart's normal, rad^2
    sensitivity = []
    for column in (0, 1):
        moved = matrix.copy()
        moved[column, 2] += PRINCIPAL_STEP_PX
        shifted = fit(everything, replace(lens, camera_matrix=tuple(map(tuple, moved.tolist()))))
        sensitivity.append(_angle(normal, components(shifted.rotation_vector_rad)["normal"]))
    fit_deg = float(np.degrees(np.sqrt(scatter)))
    return dict(tilt_uncertainty_deg=float(np.hypot(fit_deg, max(changes))), fit_scatter_deg=fit_deg,
                largest_change_without_one_marker_deg=max(changes), without_marker=without,
                principal_point_sensitivity=dict(step_px=PRINCIPAL_STEP_PX, change_deg=max(sensitivity)))


def _range(values):
    return float(max(values) - min(values)) if values else None


def alignment(frames, chart, recipe, roi_regions):
    """The `alignment` section. `frames`: chart_detection rows joined with `frame_alignment`, one per photo;
    `roi_regions`: the regions the ROI scores use."""
    lens = recipe.lens_calibration
    good = [f for f in frames if f["valid"]]
    result = dict(schema_version=SCHEMA_VERSION, available=False, reason="", total_frames=len(frames), pose_frames=len(good),
                  definitions=dict(
                      tilt="Angle between the chart's normal and the optical axis, from the four markers and the lens profile.",
                      horizontal_tilt_deg="Positive: the right side of the photo is farther from the lens.",
                      vertical_tilt_deg="Positive: the bottom of the photo is farther from the lens.",
                      depth_offset_um="Distance of a region along the optical axis minus that of the chart center."))
    if lens is None or not good:
        reasons = defaultdict(int)
        for f in frames:
            reasons[f["reason"]] += 1
        result["reason"] = ("The run has no lens profile, so the chart's pose cannot be calculated." if lens is None else
                            "No photo gave a reliable chart pose. " + max(reasons, key=reasons.get, default=""))
        return result
    positions = sorted({key(f["commanded_wd_mm"]) for f in frames})
    grouped = defaultdict(list)
    for f in good:
        grouped[f["repetition"], key(f["commanded_wd_mm"])].append(f)
    names = ("horizontal_tilt_deg", "vertical_tilt_deg", "tilt_deg", "slope_x_um_per_mm", "slope_y_um_per_mm",
             "reprojection_rms_px")
    mean = {n: float(np.mean([f[n] for f in good])) for n in names}
    # The tilt of the mean plane, not the mean of the tilts, which noise always makes larger.
    x, y = np.tan(np.radians([mean["horizontal_tilt_deg"], mean["vertical_tilt_deg"]]))
    tilt = float(np.degrees(np.arctan(np.hypot(x, y))))
    middle = positions[len(positions)//2]
    near = min(grouped, key=lambda k: (abs(k[1] - middle), k[0]))
    corners = {m: np.mean([f["corners"][m] for f in grouped[near]], axis=0) for m in grouped[near][0]["corners"]}
    try:
        doubt = pose_uncertainty(chart, corners, recipe)
    except (ValueError, cv2.error, np.linalg.LinAlgError) as exc:
        result["reason"] = f"The reliability of the chart's pose could not be determined: {exc}"
        return result
    center, slope = chart_center(chart), np.array([mean["slope_x_um_per_mm"], mean["slope_y_um_per_mm"]])
    spread = np.tan(np.radians(doubt["tilt_uncertainty_deg"]))
    regions = []
    for square in chart["slanted_squares"]:
        away = np.array(square["center_mm"]) - center
        regions.append(dict(region=f"r{square['row']}_c{square['col']}", depth_offset_um=float(slope @ away),
                            uncertainty_um=float(1000 * spread * np.linalg.norm(away))))
    offsets = {r["region"]: r["depth_offset_um"] for r in regions}
    per_sweep = []
    for s in range(recipe.repetitions):
        line = lambda n: [float(np.mean([f[n] for f in grouped[s, p]])) if grouped[s, p] else None for p in positions]
        per_sweep.append(dict(sweep=s + 1, **{n: line(n) for n in names[:3]}, reprojection_rms_px=line("reprojection_rms_px")))
    drift = max((float(np.hypot(h - mean["horizontal_tilt_deg"], v - mean["vertical_tilt_deg"])) for s in per_sweep
                 for h, v in zip(s["horizontal_tilt_deg"], s["vertical_tilt_deg"]) if h is not None), default=0.0)
    principal = np.array([lens.camera_matrix[0][2], lens.camera_matrix[1][2]])
    seen = np.mean([f["chart_center_px"] for f in good], axis=0)
    axis = np.mean([f["axis_on_chart_mm"] for f in good], axis=0)
    result.update(
        available=True, commanded_wd_mm=positions,
        tilt=dict(total_deg=tilt, horizontal_deg=mean["horizontal_tilt_deg"], vertical_deg=mean["vertical_tilt_deg"],
                  # In the photo, x right and y down: towards the side that is farther from the lens.
                  direction_to_farther_side=[float(v) for v in np.array([x, y]) / (np.hypot(x, y) or 1)],
                  slope_um_per_mm=slope.tolist()),
        uncertainty=doubt, regions=regions,
        depth_variation=dict(field_mm=_range(list(offsets.values()))/1000,
                             roi_mm=None if not roi_regions else _range([offsets[r] for r in roi_regions])/1000,
                             roi_regions=len(roi_regions), field_regions=len(regions),
                             basis="centers of the sampled regions"),
        center=dict(chart_center_px=seen.tolist(), principal_point_px=principal.tolist(), offset_px=(seen - principal).tolist(),
                    # On the chart: from its center to the point the optical axis hits, along the print's X and Y.
                    axis_from_chart_center_mm=(axis - center).tolist()),
        stability=dict(per_sweep=per_sweep, frame_sd_deg=float(np.hypot(np.std([f["horizontal_tilt_deg"] for f in good]),
                                                                        np.std([f["vertical_tilt_deg"] for f in good]))),
                       largest_change_deg=drift),
        reprojection=dict(mean_rms_px=mean["reprojection_rms_px"], worst_rms_px=max(f["reprojection_rms_px"] for f in good),
                          worst_corner_px=max(f["max_corner_error_px"] for f in good),
                          limit_rms_px=recipe.quality.max_marker_reprojection_px),
        lens=dict(camera_serial=lens.camera_serial, model=lens.model, calibration_rms_px=lens.calibration_rms_px,
                  validation_rms_px=list(lens.validation_rms_px)))
    return result


def pose_checks(section, recipe):
    """[(ok, text)]: may the geometric tilt be used for a correction?"""
    if not section["available"]:
        return [(False, section["reason"])]
    share = section["pose_frames"] / section["total_frames"]
    tilt, doubt = section["tilt"]["total_deg"], section["uncertainty"]["tilt_uncertainty_deg"]
    change = section["stability"]["largest_change_deg"]
    return [
        (share >= recipe.quality.min_valid_frame_fraction,
         f"Pose found in {section['pose_frames']} of {section['total_frames']} photos (needs {100*recipe.quality.min_valid_frame_fraction:g}%)."),
        (tilt >= MIN_TILT_TO_UNCERTAINTY * doubt,
         f"Tilt {tilt:.2f}° with an uncertainty of {doubt:.2f}° (must be at least {MIN_TILT_TO_UNCERTAINTY:g}× larger, "
         "otherwise the correction may add more error than it removes; provisional limit)."),
        (tilt >= MIN_TILT_TO_UNCERTAINTY * change,
         f"The tilt changes by at most {change:.2f}° during the sweeps (must stay at least {MIN_TILT_TO_UNCERTAINTY:g}× smaller than "
         "the tilt; one correction is used for the whole run)."),
    ]


def shared_positions(positions, offsets_mm, regions):
    """Distances at which every one of these regions can be read inside the sweep."""
    if not positions:
        return []
    low, high = positions[0] - 1e-6, positions[-1] + 1e-6
    return [p for p in positions if all(low <= p - offsets_mm[r] <= high for r in regions)]


def compensated_rows(rows, frames, recipe, offsets_mm):
    """Every edge re-read at the common distances: at distance W a region that lies `offset` farther than the chart
    center was really at W in the photo taken at W - offset. One row per edge, sweep and distance."""
    positions = sorted({key(f["commanded_wd_mm"]) for f in frames})
    # A scheduled position can be missing from every sweep. Never bridge that gap.
    planned = [key(p) for p in recipe.distances()]
    expected = defaultdict(set)
    for f in frames:
        expected[f["repetition"], key(f["commanded_wd_mm"])].add(f["image_id"])
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["region"], r["edge"], r["repetition"], key(r["commanded_wd_mm"])].append(r)
    samples = {}
    columns = ("fixed_mtf", "mtf50_cpp", "edge_width_px", "x_px", "y_px")
    for name, own in grouped.items():
        valid = [r for r in own if r["valid"]]
        if not valid:
            continue
        mean = {c: None if any(r.get(c) is None for r in valid) else float(np.mean([r[c] for r in valid])) for c in columns}
        mean["complete"] = (len({r["image_id"] for r in valid}) >= recipe.frames_per_position
                            and {r["image_id"] for r in valid} >= expected[name[2:]])
        samples[name] = mean
    result = []
    for region, offset in offsets_mm.items():
        for edge in (*HORIZONTAL, *VERTICAL):
            for s in range(recipe.repetitions):
                for p in positions:
                    source = p - offset
                    row = dict(repetition=s, commanded_wd_mm=p, wd_mm=p, region=region, edge=edge, valid=False, complete=False,
                               depth_offset_mm=offset, source_wd_mm=source)
                    result.append(row)
                    if not positions[0] - 1e-6 <= source <= positions[-1] + 1e-6:
                        row["reason"] = "outside the measured range"
                        continue
                    index = min(int(np.searchsorted(planned, source - 1e-6)), len(planned) - 1)
                    above = planned[index]
                    below = above if abs(above - source) <= 1e-6 else planned[index - 1]
                    row.update(source_below_mm=below, source_above_mm=above)
                    a, b = (samples.get((region, edge, s, wd)) for wd in (below, above))
                    if a is None or b is None:
                        row["reason"] = "no valid sample next to this distance"
                        continue
                    w = 0.0 if above == below else (source - below) / (above - below)
                    row.update(valid=True, reason="", complete=a["complete"] and b["complete"], weight_above=w,
                               **{c: None if a[c] is None or b[c] is None else (1 - w)*a[c] + w*b[c] for c in columns})
    return positions, result


def _plan(recipe, positions, frames_per_position):
    """What the scoring needs of a recipe, for a shorter list of distances."""
    return SimpleNamespace(distances=lambda: positions, repetitions=recipe.repetitions, step_mm=recipe.step_mm,
                           frames_per_position=frames_per_position, reverse_alternate=recipe.reverse_alternate,
                           fixed_frequency_cpp=recipe.fixed_frequency_cpp, nominal_wd_mm=recipe.nominal_wd_mm)


def tilt_compensation(rows, frames, recipe, chart, section, raw, settings, *, frame_size, raw_field, context=()):
    """(section `tilt_compensation`, compensated rows). `raw`: the uncompensated focus_objectives, whose regions and
    edges are scored again here, so a difference can only come from the correction."""
    checks = pose_checks(section, recipe)
    result = dict(schema_version=SCHEMA_VERSION, available=False, reasons=[text for ok, text in checks if not ok],
                  checks=[dict(ok=bool(ok), detail=text) for ok, text in checks],
                  method="Each edge's measured curve is shifted by the depth offset of its region and read at the common distances by "
                         "linear interpolation between two neighbouring samples of the same sweep. No extrapolation; a missing "
                         "sample stays missing. Distances refer to the chart center, as if the chart were square to the camera.",
                  objectives=None, raw_same_distances=None, field=None)
    if result["reasons"]:
        return result, []
    offsets = {r["region"]: r["depth_offset_um"]/1000 for r in section["regions"]}
    positions, derived = compensated_rows(rows, frames, recipe, offsets)
    sweeps = {s - 1 for s in raw["compared_sweeps"]}
    taken = {(f["repetition"], key(f["commanded_wd_mm"])) for f in frames}

    def stand_in(chosen, only=None):
        """One made-up frame per sweep and distance, so the scoring code can be used unchanged."""
        made = [dict(image_id=i, repetition=s, wd_mm=p, commanded_wd_mm=p, valid=True, reason="") for i, (s, p) in
                enumerate(((s, p) for s in range(recipe.repetitions) for p in chosen
                           if (s, p) in taken and (only is None or s in only)), 1)]
        ids = {(f["repetition"], f["commanded_wd_mm"]): f["image_id"] for f in made}
        return made, [dict(r, image_id=ids[r["repetition"], r["commanded_wd_mm"]]) for r in derived
                      if (r["repetition"], r["commanded_wd_mm"]) in ids]

    center = required_regions(chart)[0]
    per_edge = len(sweeps) * len(positions) * recipe.frames_per_position
    names = {(e["region"], e["edge"]) for e in raw["edges"]
             if e["used"] or (e["region"] == center and raw["objectives"]["center"]["available"] and e["valid_frames"] >= per_edge)}
    common = shared_positions(positions, offsets, {r for r, _ in names})
    if names and len(common) >= MIN_POSITIONS:
        made, own = stand_in(common, sweeps)
        own = [dict(r, valid=r["valid"] and r["complete"]) for r in own if (r["region"], r["edge"]) in names]
        new = focus_objectives(own, made, _plan(recipe, common, 1), chart, settings, frame_size=frame_size, context=context)
        wanted = set(common)
        old_frames = [f for f in frames if key(f["commanded_wd_mm"]) in wanted and f["repetition"] in sweeps]
        old = focus_objectives([r for r in rows if (r["region"], r["edge"]) in names and key(r["commanded_wd_mm"]) in wanted],
                               old_frames, _plan(recipe, common, recipe.frames_per_position), chart, settings,
                               frame_size=frame_size, context=context)
        for part in (new, old):     # the edges were chosen on the whole raw sweep: those lists stay with it
            part.pop("edges")
            part["counts"].pop("excluded_edges")
            part["edges_chosen_from"] = "focus_objectives (raw measurements, whole sweep)"
        result.update(objectives=new, raw_same_distances=old)
    else:
        result["reasons"].append(
            f"ROI scores: only {len(common)} distances can be read for every scored region inside the sweep; a peak needs "
            f"{MIN_POSITIONS}. A wider sweep solves this." if names else "ROI scores: no region is scored in the raw measurements.")
    steady = {r for s in raw_field["sweeps"] for r in s["steady_regions"]}
    shared = shared_positions(positions, offsets, steady) if steady else []
    if shared:
        made, own = stand_in(shared)
        result["field"] = field_distribution(own, made, _plan(recipe, shared, 1), chart, frame_size,
                                             steady_in={x["sweep"] - 1: x["steady_edges"] for x in raw_field["sweeps"]})
    else:
        result["reasons"].append("Field maps: no distance can be read for every steady region inside the sweep."
                                 if steady else "Field maps: no region was measured at every distance.")
    result["available"] = result["objectives"] is not None or result["field"] is not None
    return result, derived


def focal_tilt(fits, chart, recipe, section):
    """The apparent tilt of the focal surface (already fitted per edge direction by `apparent_plane`), what the chart's own
    tilt explains of it, and what is left per region. Only with enough accepted peaks over the field."""
    center, *corners = required_regions(chart)
    needed, middle = recipe.quality.min_peripheral_regions, chart_center(chart)
    directions = {}
    for name, edges in (("horizontal", HORIZONTAL), ("vertical", VERTICAL)):
        good = [f for f in fits if f["valid"] and f["edge"] in edges]
        regions = {f["region"] for f in good}
        found = len(regions & set(corners))
        ok = center in regions and found >= needed and all(f.get("apparent_plane_x") is not None for f in good)
        entry = dict(available=ok, accepted_fits=len(good), regions=len(regions), reason="" if ok else (
            f"{name.capitalize()} edges: accepted peak in the center region: {'yes' if center in regions else 'no'}; in "
            f"{found} of {len(corners)} corner regions (needs the center and {needed})."))
        if ok:
            slope = np.array([good[0]["apparent_plane_x"], good[0]["apparent_plane_y"]])*1000
            expected = -np.array(section["tilt"]["slope_um_per_mm"]) if section["available"] else None
            entry.update(slope_um_per_mm=slope.tolist(), expected_from_chart_um_per_mm=None if expected is None else expected.tolist(),
                         remaining_um_per_mm=None if expected is None else (slope - expected).tolist(),
                         residuals=[dict(region=f["region"], edge=f["edge"], sweep=f["repetition"] + 1,
                                         radius_mm=float(np.hypot(f["x_mm"] - middle[0], f["y_mm"] - middle[1])),
                                         residual_um=1000*f["apparent_plane_residual_mm"]) for f in good])
        directions[name] = entry
    return dict(schema_version=SCHEMA_VERSION, available=any(d["available"] for d in directions.values()),
                reasons=[d["reason"] for d in directions.values() if d["reason"]],
                note="Apparent tilt of the best-focus distances: chart, bed, camera, lens and sensor together. A region that lies "
                     "farther away comes into focus at a smaller printer distance, so chart tilt alone gives the opposite slope.",
                directions=directions)
