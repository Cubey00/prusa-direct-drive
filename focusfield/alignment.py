"""How the chart lies relative to the camera.

Pure. The pose comes from the four markers and the measured lens profile (`pose.estimate_chart_pose`), so not
from sharpness. A tilted chart puts every region at its own distance from the lens; this says by how much. It
is only reported: nothing is corrected for it (2026-12-16: a correction moved the result by < 0.01 mm).
"""
from collections import defaultdict
from dataclasses import replace

import cv2
import numpy as np
from scipy.optimize import least_squares

from .objectives import key
from .pose import _correspondences, estimate_chart_pose, estimate_planar_pose

SCHEMA_VERSION = 1
PRINCIPAL_STEP_PX = 10.0        # for the stated sensitivity to the lens profile

FRAME_FIELDS = ["image_id", "repetition", "wd_mm", "commanded_wd_mm", "valid", "reason", "tilt_deg", "horizontal_tilt_deg",
                "vertical_tilt_deg", "slope_x_um_per_mm", "slope_y_um_per_mm", "axial_distance_mm", "reprojection_rms_px",
                "max_corner_error_px", "marker_corner_method"]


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
