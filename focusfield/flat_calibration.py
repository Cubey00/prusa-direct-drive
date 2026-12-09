"""Calibrate a fixed-focus wide-angle lens from flat targets and measured Z motion."""
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
import time
import uuid

import cv2
import numpy as np
from scipy.optimize import least_squares

from .acquisition import analysis_plane
from .chart import load_chart, register_capture
from .controller import RunResult, ScanController
from .data import atomic_json
from .lens import LensCalibration, distort_points


FIT_PLACEMENTS = 5
PLACEMENTS = FIT_PLACEMENTS + 2
DEPTHS = ("near", "mid", "far")
# Every lens calibration attempt keeps its photos, corners and per-view fit errors in
# <runs>/lens-<time>-<id>/, also when it fails (2026-12-09: a fit failed at 6.90 px RMS and
# nothing was left to see which view or what was off). lens.json goes in the same folder.
SAMPLES_FILE = "lens_samples.json"
# The fit also estimates where each printed corner really is (in the board plane and in height)
# and lets each near/far photo have its own XY. 2026-12-09 a fit with the drawn 3 mm grid, flat
# paper and one XY per position was 5.76 px RMS; the same photos showed printed corners up to
# 0.17 mm off the grid (a 600 dpi paper print), paper heights of +-0.1 mm (up to 0.34) and the
# head 0.09 mm off between the photos of one position (the play the XY mapping shows). With those
# estimated: 1.74 px, held-out positions 2.0-2.7 px. Same idea as OpenCV's calibrateCameraRO.
# Bounds on what may be absorbed (beyond them the fit is refused, not trusted):
BOARD_MAX_OFFSET_MM = 0.5       # printed corner off its drawn position, in the board plane
BOARD_MAX_HEIGHT_MM = 1.0       # printed corner above/below the best plane of the board
VIEW_MAX_SHIFT_MM = 0.3         # near/far photo XY off its position's mid photo
# The lens must stay valid over the WHOLE frame, not only where the board was seen. 2026-12-09 a
# fit (board seen out to 1668 px from the optical centre) had its image radius stop growing at
# 2027 px (ray angle 53 deg) while the frame corners lie 2604 px out, and a focal length of
# 2607 px where the nominal lens gives 2065: distortion terms and focal length had traded off.
# So the fit keeps the radius growing (d radius / d angle >= MIN_RADIUS_SLOPE of f) out to
# SHAPE_TO_DEG, keeps the focal length near the fixture's nominal one (FOCAL_PRIOR of it, 1 sigma
# worth one pixel of residual per FOCAL_PRIOR_PX_WEIGHT), and a result that still cannot map every
# frame pixel (radius growing out to the frame corners, frame-wide round trip <= 0.5 px) is refused.
SHAPE_TO_DEG = 85.0
# Depths of the lens calibration photos. The fit gets the paper distance (and so the focal length:
# their ratio is pinned, ~121 px/mm on 2026-12-09) from how the board grows over the Z steps, so:
# - at least LENS_DEPTH_HALF_SPAN_MM either side of the middle (more when the scan sweep is wider),
#   inside the fixture's usable Z: 2026-12-09 used the sweep's +-0.5 mm, and distances from 21 to
#   23 mm (focal lengths 2550-2750 px) fitted almost equally well;
# - every depth reached moving the same way, from LENS_Z_APPROACH_MM farther from the lens (+Z):
#   with near reached moving down and far moving up, the near photos sat ~0.08 mm short of their
#   Z (backlash), which made the 1 mm span ~10 % smaller and the fitted distance ~10 % too large.
LENS_DEPTH_HALF_SPAN_MM = 1.5
LENS_Z_APPROACH_MM = 0.3
BOARD_FIT_EVALUATIONS = 400     # the board stage needed ~30 on the printer's data (see below)
MIN_RADIUS_SLOPE = 0.2
SHAPE_WEIGHT_PX = 1000.0
FOCAL_PRIOR = 0.10
FOCAL_PRIOR_PX_WEIGHT = 10.0


# OpenCV's detectors miss a blurred, strongly distorted board in a full-resolution frame
# (2026-12-09: the guided preview's 4056 x 3040 RGB8 capture failed after 14 s, while the Bayer
# green plane of the same frame, 2028 x 1520, was found). The board is searched on a copy whose
# long side is at most DETECT_MAX_SIDE px (the Bayer plane stays as it is), halved again while
# not found down to DETECT_MIN_SIDE: the largest size that works keeps the corners precise.
DETECT_MAX_SIDE = 2048
DETECT_MIN_SIDE = 500
# RGB8 (the Quick check preset) is demosaiced and cut to 8 bits: its corners lay up to 14 px
# from the raw Bayer ones on 2026-12-09. Good for framing, not for a lens profile.
# The detectors' own corner refinement (cornerSubPix with a 5 px window) does not move the corners
# of a blurred board: they stay on the detector's grid, whole or half pixels of the (halved) copy,
# i.e. steps of 2-4 sensor px. On 2026-12-09 that alone failed three optical XY mappings (up to
# 6 px residual + 10 px return error); the same photos passed at about 1 + 1 px once the corners
# were refined on the full analysis plane with a window of REFINE_WINDOW x the corner spacing
# (0.15-0.35 gave the same result). Kept below half the spacing so a window never reaches the
# next corner.
REFINE_WINDOW = 0.25
LENS_NEEDS_RAW = ("A lens calibration needs the raw camera data. Choose the Measurement scan preset; "
                  "Quick check captures 8-bit RGB, which is only good for checking the framing.")


def _find_board(image, size):
    found, corners = cv2.findChessboardCorners(image, size, cv2.CALIB_CB_ADAPTIVE_THRESH |
                                              cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_FAST_CHECK)
    if found:
        cv2.cornerSubPix(image, corners, (5, 5), (-1, -1), (3, 40, 0.001))
        return corners
    found, corners = cv2.findChessboardCornersSB(image, size, cv2.CALIB_CB_NORMALIZE_IMAGE)
    return corners if found else None


def checkerboard_corners(capture, board):
    plane, pitch = analysis_plane(capture.pixels, capture.metadata)
    image = np.uint8(np.clip(plane, 0, 1) * 255)
    size = tuple(board["inner_corners"])
    scale = min(1.0, DETECT_MAX_SIDE / max(image.shape[:2]))
    corners = None
    while corners is None and max(image.shape[:2]) * scale >= DETECT_MIN_SIDE:
        small = image if scale == 1 else cv2.resize(image, None, fx=scale, fy=scale,
                                                    interpolation=cv2.INTER_AREA)
        corners = _find_board(small, size)
        if corners is None:
            scale /= 2
    if corners is None:
        raise ValueError("Checkerboard not found. Frame the entire board with a white margin and check exposure.")
    # INTER_AREA maps pixel centres: full = (small + 0.5) / scale - 0.5.
    corners = (corners.astype(float) + .5) / scale - .5
    corners = _refine(plane, corners.reshape(-1, 2), size)
    points = corners * pitch
    if pitch == 2:
        points[:, 0] += 1  # The Bayer green analysis lattice starts at sensor column one.
    return points


def _refine(plane, corners, size):
    """Corners refined to sub-pixel on the full-resolution analysis plane (see REFINE_WINDOW)."""
    cols, rows = size
    grid = corners.reshape(rows, cols, 2)
    spacing = np.median(np.r_[np.linalg.norm(np.diff(grid, axis=1), axis=2).ravel(),
                              np.linalg.norm(np.diff(grid, axis=0), axis=2).ravel()])
    half = int(max(5, round(REFINE_WINDOW * spacing)))
    refined = np.ascontiguousarray(corners, np.float32).reshape(-1, 1, 2)
    cv2.cornerSubPix(np.ascontiguousarray(plane, np.float32), refined, (half, half), (-1, -1),
                     (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_COUNT, 100, 0.001))
    refined = refined.reshape(-1, 2).astype(float)
    # A refinement that wandered off (no corner under the window) keeps the detector's corner.
    moved = np.linalg.norm(refined - corners, axis=1)
    return np.where((np.isfinite(refined).all(axis=1) & (moved <= half))[:, None], refined, corners)


def checkerboard_center(points, board):
    cols, rows = board["inner_corners"]
    grid = points.reshape(rows, cols, 2)
    return grid[(rows-1)//2:rows//2+1, (cols-1)//2:cols//2+1].mean(axis=(0, 1))


def _worst(view_rms):
    """'position N <depth>, E px RMS' for the worst of [[near, mid, far], ...] errors."""
    errors = np.asarray(view_rms, float)
    index, depth = np.unravel_index(np.nanargmax(errors), errors.shape)
    return f"position {index+1} {DEPTHS[depth]}, {errors[index, depth]:.2f} px RMS"


def radius_slope(coeffs, theta):
    """d(theta_d)/d(theta) of the OpenCV fisheye model: the image radius grows while it is > 0."""
    k1, k2, k3, k4 = coeffs
    t2 = np.asarray(theta, float)**2
    return 1 + 3*k1*t2 + 5*k2*t2**2 + 7*k3*t2**3 + 9*k4*t2**4


def frame_validity_problem(matrix, coeffs, image_size, model="fisheye"):
    """None when the lens maps every pixel of the frame, else why not (in words). The image radius
    must keep growing with the ray angle until it reaches the frame corner farthest from the optical
    centre (before 90 deg), and undistorting then distorting a grid over the frame must come back."""
    matrix = np.asarray(matrix, float)
    coeffs = np.asarray(coeffs, float)
    width, height = image_size
    centre = matrix[:2, 2]
    corners = np.array([(0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)], float)
    needed = float(np.max(np.linalg.norm(corners - centre, axis=1)))
    if model == "fisheye":
        theta = np.radians(np.linspace(0, 89.9, 1800))
        k1, k2, k3, k4 = coeffs
        t2 = theta**2
        radius = matrix[0, 0] * theta * (1 + k1*t2 + k2*t2**2 + k3*t2**3 + k4*t2**4)
        growing = radius_slope(coeffs, theta) > 0
        stop = len(theta) if growing.all() else int(np.argmin(growing))
        reach = float(radius[:stop].max())
        if reach < needed:
            return (f"its image radius stops growing at {reach:.0f} px "
                    f"(ray angle {np.degrees(theta[max(stop - 1, 0)]):.0f} deg) while the frame corners lie "
                    f"{needed:.0f} px from the optical centre")
    lens = LensCalibration("check", tuple(image_size), matrix, coeffs, model=model)
    xs, ys = np.meshgrid(np.linspace(0, width - 1, 41), np.linspace(0, height - 1, 31))
    raw = np.column_stack((xs.ravel(), ys.ravel()))
    back = distort_points(lens.undistort(raw, matrix), matrix, matrix, coeffs, model=model)
    error = np.linalg.norm(raw - back, axis=1)
    if not np.isfinite(back).all() or error.max() > .5:
        worst = raw[np.nanargmax(np.where(np.isfinite(error), error, np.inf))]
        return f"undistorting and distorting the frame does not come back near pixel ({worst[0]:.0f}, {worst[1]:.0f})"
    return None


COVERAGE_SECTORS = 24          # 15 deg directions around the optical centre


def coverage(points, matrix, image_size):
    """How far out from the optical centre the board was seen, per direction, against the region
    of interest: the largest circle centred in the frame (radius = half the short side). The
    fisheye model is the same in every direction, so `measured_radially` (seen at least as far
    out as the circle's farthest point, in some direction) means the model's distortion is
    measured over the whole circle; `sectors` show where it was not seen out to the circle's edge
    (only an uneven lens, which the model cannot describe, would differ there)."""
    points = np.asarray(points, float).reshape(-1, 2)
    centre = np.asarray(matrix, float)[:2, 2]
    width, height = image_size
    roi_centre, roi_radius = np.array([width / 2, height / 2]), min(width, height) / 2
    offset = points - centre
    angle = np.degrees(np.arctan2(offset[:, 1], offset[:, 0]))
    radius = np.linalg.norm(offset, axis=1)
    sectors = []
    step = 360 / COVERAGE_SECTORS
    for i in range(COVERAGE_SECTORS):
        direction = -180 + i * step
        inside = np.abs((angle - direction + 180) % 360 - 180) < step / 2
        seen = float(radius[inside].max()) if inside.any() else 0.0
        unit = np.array([np.cos(np.radians(direction)), np.sin(np.radians(direction))])
        p = centre - roi_centre
        b = p @ unit
        edge = float(-b + np.sqrt(b * b - (p @ p - roi_radius**2)))
        sectors.append(dict(direction_deg=direction, seen_to_px=round(seen, 1), roi_edge_px=round(edge, 1),
                            short_px=round(max(0.0, edge - seen), 1)))
    roi_farthest = float(np.linalg.norm(centre - roi_centre) + roi_radius)
    return dict(
        note="Directions from the optical centre in image coordinates (0 deg = +x, 90 deg = +y = down).",
        optical_centre_px=centre.tolist(), roi_centre_px=roi_centre.tolist(), roi_radius_px=roi_radius,
        seen_to_px=float(radius.max()), roi_farthest_px=roi_farthest,
        measured_radially=bool(radius.max() >= roi_farthest),
        sectors_short_of_roi=sum(sector["short_px"] > 0 for sector in sectors),
        largest_short_px=max(sector["short_px"] for sector in sectors), sectors=sectors)


def coverage_text(cov):
    """One sentence for the result message."""
    text = (f"Board seen out to {cov['seen_to_px']:.0f} px from the optical centre; the region of interest "
            f"reaches {cov['roi_farthest_px']:.0f} px")
    if not cov["measured_radially"]:
        return text + ": its outer part is extrapolated."
    if cov["sectors_short_of_roi"]:
        return (text + f" (measured radially; in {cov['sectors_short_of_roi']} of {len(cov['sectors'])} "
                f"directions the board stopped up to {cov['largest_short_px']:.0f} px short of its edge).")
    return text + "."


def fit_flat_lens(groups, board, image_size, serial, nominal_wd_mm, max_rms_px, *, check_abort=lambda: None,
                  report=None, nominal_focal_px=None):
    """Each group has a fixed XY placement and near, middle and far (Z, corners) observations.
    `report` (a dict), when given, receives the fitted parameters and every view's RMS error,
    also when the fit is refused. `nominal_focal_px` (the fixture's lens focal length / pixel
    size) keeps the focal length near the lens's own (FOCAL_PRIOR); without it only the radius
    shape is constrained."""
    report = {} if report is None else report
    if len(groups) != PLACEMENTS or any(len(group) != 3 for group in groups):
        raise ValueError("Calibration needs three depths at five fit positions and two validation positions")
    depths = np.array([[z for z, _ in group] for group in groups])
    if not np.isfinite(depths).all() or np.any(np.diff(depths, axis=1) <= 0):
        raise ValueError("Calibration requires three distinct measured depths at every position")
    depths -= depths[0, 1]
    pixels = np.array([[points for _, points in group] for group in groups], dtype=float)
    cols, rows = board["inner_corners"]
    square = board["square_mm"]
    grid = np.mgrid[:cols, :rows].T.reshape(-1, 2).astype(float)
    grid = (grid - grid.mean(axis=0)) * square
    size = np.asarray(image_size)
    if pixels.shape != (PLACEMENTS, 3, len(grid), 2) or not np.isfinite(pixels).all():
        raise ValueError("Calibration contains invalid checkerboard observations")
    fit_pixels = pixels[:FIT_PLACEMENTS].reshape(-1, 2)
    if np.any(fit_pixels.min(axis=0) > .23 * size) or np.any(fit_pixels.max(axis=0) < .77 * size):
        raise ValueError("Checkerboard fit positions did not cover both sides of each sensor axis")

    centered = pixels[0, 1].reshape(rows, cols, 2)
    dx = centered[rows // 2, cols // 2 + 1] - centered[rows // 2, cols // 2]
    focal = np.linalg.norm(dx) / square * nominal_wd_mm
    origin = size / 2
    center_angle = np.arctan2(dx[1], dx[0])
    cos, sin = np.cos(center_angle), np.sin(center_angle)
    offsets = (pixels[:, 1].mean(axis=1) - origin) @ np.array([[cos, -sin], [sin, cos]])
    offsets *= nominal_wd_mm / focal

    def unpack(params):
        f, cx, cy = params[:3]
        matrix = np.array([[f, 0, cx], [0, f, cy], [0, 0, 1]])
        return matrix, params[3:7], params[7:10], params[10]

    def predict(params, xy, z):
        matrix, coeffs, rotation, base_depth = unpack(params)
        points = np.column_stack((grid + xy, np.full(len(grid), base_depth + z)))
        projected, _ = cv2.fisheye.projectPoints(points.reshape(1, -1, 3),
                                                  rotation, np.zeros(3), matrix, coeffs)
        return projected.reshape(-1, 2)

    shape_theta = np.radians(np.linspace(0, SHAPE_TO_DEG, 60))

    def lens_terms(params):
        """Constraint residuals (px): the radius keeps growing; the focal length stays near nominal."""
        terms = SHAPE_WEIGHT_PX * np.maximum(0, MIN_RADIUS_SLOPE - radius_slope(params[3:7], shape_theta))
        if nominal_focal_px:
            terms = np.r_[terms, FOCAL_PRIOR_PX_WEIGHT * (params[0] - nominal_focal_px)
                          / (FOCAL_PRIOR * nominal_focal_px)]
        return terms

    def residual(params, constrained=True):
        check_abort()
        xy = params[11:].reshape(FIT_PLACEMENTS, 2)
        board = np.concatenate([(predict(params, offset, z) - actual).ravel()
                                for offset, group_z, group_px in zip(xy, depths, pixels)
                                for z, actual in zip(group_z, group_px)])
        return np.r_[board, lens_terms(params)] if constrained else board

    if nominal_focal_px:
        focal = float(nominal_focal_px)
    start = np.r_[focal, origin, np.zeros(4), 0., 0., center_angle, nominal_wd_mm,
                  offsets[:FIT_PLACEMENTS].ravel()]
    low = np.r_[1., 0., 0., np.full(7, -np.inf), max(.01, .01-depths.min()),
                np.full(2 * FIT_PLACEMENTS, -np.inf)]
    high = np.r_[np.inf, size-1., np.full(8 + 2 * FIT_PLACEMENTS, np.inf)]
    result = least_squares(residual, start, bounds=(low, high), x_scale="jac", loss="soft_l1",
                           f_scale=1., max_nfev=300)
    if not result.success:
        raise ValueError("Lens fit did not converge. Check checkerboard coverage and the separation between Z positions")
    point_errors = np.sum(residual(result.x, False).reshape(-1, 2)**2, axis=1)
    fit_error = float(np.sqrt(np.mean(point_errors)))
    view_rms = np.sqrt(point_errors.reshape(FIT_PLACEMENTS, 3, len(grid)).mean(axis=2))
    report.update(rigid_fit_rms_px=fit_error, rigid_fit_view_rms_px=view_rms.tolist())

    # Second stage, from the rigid fit: the printed board (corner offsets + heights) and the XY of
    # every near/far photo relative to its position's mid photo (see BOARD_MAX_OFFSET_MM).
    rigid = len(result.x)
    centred = grid - grid.mean(axis=0)
    plane = np.column_stack((grid, np.ones(len(grid))))

    def board_shape(params):
        offset = params[rigid:rigid + 2*len(grid)].reshape(-1, 2)
        offset = offset - offset.mean(axis=0)          # a shift belongs to the placements
        turn = np.sum(centred[:, 0]*offset[:, 1] - centred[:, 1]*offset[:, 0]) / np.sum(centred**2)
        offset = offset - turn * np.column_stack((-centred[:, 1], centred[:, 0]))   # to the rotation
        offset = offset - np.sum(centred*offset) / np.sum(centred**2) * centred     # scale: 3 mm squares
        height = params[rigid + 2*len(grid):rigid + 3*len(grid)]
        height = height - plane @ np.linalg.lstsq(plane, height, rcond=None)[0]   # tilt/depth: rotation/base
        shift = params[rigid + 3*len(grid):].reshape(FIT_PLACEMENTS, 2, 2)
        shift = np.stack((shift[:, 0], np.zeros((FIT_PLACEMENTS, 2)), shift[:, 1]), axis=1)
        return offset, height, shift

    def predict_board(params, xy, z, offset, height):
        matrix, coeffs, rotation, base_depth = unpack(params)
        points = np.column_stack((grid + offset + xy, base_depth + z + height))
        projected, _ = cv2.fisheye.projectPoints(points.reshape(1, -1, 3),
                                                  rotation, np.zeros(3), matrix, coeffs)
        return projected.reshape(-1, 2)

    def board_residual(params, constrained=True):
        check_abort()
        offset, height, shift = board_shape(params)
        xy = params[11:rigid].reshape(FIT_PLACEMENTS, 2)
        board = np.concatenate([(predict_board(params, xy[i] + shift[i, j], z, offset, height) - actual).ravel()
                                for i, (group_z, group_px) in enumerate(zip(depths, pixels[:FIT_PLACEMENTS]))
                                for j, (z, actual) in enumerate(zip(group_z, group_px))])
        return np.r_[board, lens_terms(params)] if constrained else board

    extra = 3*len(grid) + 4*FIT_PLACEMENTS
    result = least_squares(board_residual, np.r_[result.x, np.zeros(extra)],
                           bounds=(np.r_[low, np.full(extra, -np.inf)], np.r_[high, np.full(extra, np.inf)]),
                           x_scale="jac", loss="soft_l1", f_scale=1.,
                           max_nfev=BOARD_FIT_EVALUATIONS)
    # Stopping at the evaluation cap (status 0) is accepted: a paper bowl and barrel distortion
    # look almost alike, so the solver can creep along that direction for a long time; the fit
    # RMS, the held-out views and the whole-frame check below judge the result either way.
    if result.status < 0 or not np.isfinite(result.x).all():
        raise ValueError("Lens fit did not converge. Check checkerboard coverage and the separation between Z positions")
    offset, height, shift = board_shape(result.x)
    point_errors = np.sum(board_residual(result.x, False).reshape(-1, 2)**2, axis=1)
    fit_error = float(np.sqrt(np.mean(point_errors)))
    view_rms = np.sqrt(point_errors.reshape(FIT_PLACEMENTS, 3, len(grid)).mean(axis=2))
    matrix, coeffs, rotation, base_depth = unpack(result.x)
    largest = dict(offset=float(np.linalg.norm(offset, axis=1).max()), height=float(np.abs(height).max()),
                   shift=float(np.linalg.norm(shift, axis=2).max()))
    report.update(fit_rms_px=fit_error, fit_view_rms_px=view_rms.tolist(), camera_matrix=matrix.tolist(),
                  dist_coeffs=np.asarray(coeffs).tolist(), rotation=np.asarray(rotation).tolist(),
                  base_depth_mm=float(base_depth), placements_mm=result.x[11:rigid].reshape(-1, 2).tolist(),
                  board_offsets_mm=offset.tolist(), board_heights_mm=height.tolist(),
                  view_shifts_mm=shift.tolist(), fit_evaluations=int(result.nfev),
                  fit_hit_evaluation_cap=bool(result.status == 0), heldout_view_rms_px=[],
                  nominal_focal_px=nominal_focal_px)
    report["coverage"] = coverage(pixels, matrix, image_size)
    problem = frame_validity_problem(matrix, coeffs, image_size)
    report["frame_problem"] = problem
    if problem:
        raise ValueError(f"The fitted lens is not valid across the whole frame: {problem}. Calibrate again "
                         "with the board also near the frame edges")
    if largest["offset"] > BOARD_MAX_OFFSET_MM or largest["height"] > BOARD_MAX_HEIGHT_MM:
        raise ValueError(f"The printed checkerboard would have to be {largest['offset']:.2f} mm off its grid and "
                         f"{largest['height']:.2f} mm off flat to fit (at most {BOARD_MAX_OFFSET_MM:g} and "
                         f"{BOARD_MAX_HEIGHT_MM:g} mm). Check that the whole board is detected correctly and "
                         "lies flat")
    if largest["shift"] > VIEW_MAX_SHIFT_MM:
        raise ValueError(f"A near or far photo lay {largest['shift']:.2f} mm (XY) off its position's middle photo "
                         f"(at most {VIEW_MAX_SHIFT_MM:g} mm). Check that the board and camera cannot move")
    if fit_error > max_rms_px:
        raise ValueError(f"Checkerboard fit is {fit_error:.2f} px RMS, above the {max_rms_px:g} px limit "
                         f"(worst view: {_worst(view_rms)})")

    errors = []
    for group_z, group_px, start_xy in zip(depths[FIT_PLACEMENTS:], pixels[FIT_PLACEMENTS:],
                                           offsets[FIT_PLACEMENTS:]):
        check_abort()
        # Camera and printed board frozen; each photo only gets its own XY (the head's play), so
        # the held-out depths check scale and distortion.
        report["heldout_view_rms_px"].append([])
        for z, points in zip(group_z, group_px):
            placement = least_squares(lambda xy: (predict_board(result.x, xy, z, offset, height)-points).ravel(),
                                      start_xy).x
            error = float(np.sqrt(np.mean(np.sum((predict_board(result.x, placement, z, offset, height)-points)**2,
                                                 axis=1))))
            report["heldout_view_rms_px"][-1].append(error)
            if not np.isfinite(error) or error > max_rms_px:
                raise ValueError(f"Held-out checkerboard view is {error:.2f} px RMS, above the {max_rms_px:g} px limit")
            errors.append(error)

    matrix, coeffs, _, _ = unpack(result.x)
    lens = LensCalibration(serial, tuple(image_size), matrix, coeffs, fit_error, tuple(errors), model="fisheye")
    raw = pixels.reshape(-1, 2)
    ideal = lens.undistort(raw, matrix)
    round_trip = distort_points(ideal, matrix, matrix, coeffs, model=lens.model)
    if not np.isfinite(round_trip).all() or np.max(np.linalg.norm(raw-round_trip, axis=1)) > .5:
        raise ValueError("The fitted lens correction cannot be inverted across the sampled field")
    return lens


class StationaryCalibrationController(ScanController):
    """Capture fresh frames with checked XY/Z readback during calibration."""
    def _position(self):
        xyz = self.stage.position_xyz()
        self.stage.check_xy(*xyz)
        return np.asarray(xyz)

    def _capture_at_position(self):
        self._check_abort()
        self._printer_guard()
        before = self._position()
        if self.cancel.wait(0 if self.simulated else self.recipe.settle_s):
            self._check_abort()
        settled = time.monotonic_ns()
        self.camera.fresh()
        self._check_abort()
        capture = self.camera.capture()
        self._capture_check(capture, settled)
        reported = self._position()
        if np.max(np.abs(reported-before)) > self.fixture.position_tolerance_mm:
            raise RuntimeError("Printer position drifted during the calibration capture")
        self.on_event("frame", capture.metadata, capture.pixels)
        return capture, reported

    def _close_devices(self, outcome, message):
        if outcome != "COMPLETED":
            self.stop()
        if self._stop_thread:
            self._stop_thread.join()
        for device in (self.camera, self.stage):
            try:
                device.close()
            except Exception as exc:
                outcome, message = "FAILED", f"{message}. Device close failed: {exc}"
        if self._stop_error:
            outcome, message = "FAILED", f"{message}. STOP failed: {self._stop_error}"
        return outcome, message


class FlatCalibrationController(StationaryCalibrationController):
    """Capture and validate a flat checkerboard, then position and check the MTF target."""

    def __init__(self, *args, panel_positions, xy_calibration, **kwargs):
        super().__init__(*args, **kwargs)
        self.panel_positions = panel_positions
        self.xy_calibration = xy_calibration
        self.attempt_id = f"lens-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        self.attempt_dir = None     # <output>/<attempt_id>/: photos, corners, fit report, lens.json
        self._diagnostics = {}

    def _start_diagnostics(self, near, mid, far):
        self.attempt_dir = Path(self.output_root) / self.attempt_id
        self.attempt_dir.mkdir(parents=True)
        self._diagnostics = dict(attempt_id=self.attempt_id, depths_z_mm=dict(near=near, mid=mid, far=far),
                                 z_approach_mm=LENS_Z_APPROACH_MM,
                                 started=datetime.now(timezone.utc).isoformat(), samples=[])
        self._write_samples()

    def _write_samples(self, **extra):
        if self.attempt_dir is None:
            return
        self._diagnostics.update(extra)
        try:
            atomic_json(self.attempt_dir / SAMPLES_FILE, self._diagnostics)
        except Exception:             # noqa: BLE001 - diagnostics never stop the calibration
            pass

    def _record(self, position, depth, target, xyz, capture, points):
        image = f"position_{position+1}_{depth}.tiff"
        entry = dict(position=position+1, depth=depth, target_xy_mm=np.asarray(target).tolist(),
                     reported_mm=np.asarray(xyz).tolist(), image=image,
                     corners_px=np.asarray(points).tolist(),
                     device_frame_id=capture.metadata.get("device_frame_id"))
        self._diagnostics["samples"].append(entry)
        try:
            import tifffile
            tifffile.imwrite(self.attempt_dir / image, capture.pixels,
                             photometric="rgb" if capture.pixels.ndim == 3 else "minisblack")
        except Exception as exc:      # noqa: BLE001 - a diagnostics photo never stops the calibration
            entry["image"], entry["image_error"] = None, f"{type(exc).__name__}: {exc}"
        self._write_samples()

    def _move(self, x, y, z):
        self._check_abort()
        self._printer_guard()
        cx, cy, cz = self._position()
        above = round(z + LENS_Z_APPROACH_MM, 3)
        self.stage.check_xy(cx, cy, z)
        self.stage.check_xy(x, y, z)
        self.stage.check_xy(cx, cy, above)
        tolerance = self.fixture.position_tolerance_mm
        if abs(cz - z) > .0005:
            # always arrive moving -Z (towards the lens) from LENS_Z_APPROACH_MM above: the same Z
            # play in every photo
            if abs(cz - above) > .0005:
                self.stage.move_z_absolute(above)
                self._check_abort()
            self.stage.move_z_absolute(z)
            self._check_abort()
            if abs(self._position()[2] - z) > tolerance:
                raise RuntimeError("Calibration Z disagrees with the commanded position")
        if max(abs(cx - x), abs(cy - y)) > .0005:
            self._check_abort()
            self.stage.move_xy_absolute(x, y, speed_mm_s=2.)
        self._check_abort()
        if np.max(np.abs(self._position() - [x, y, z])) > tolerance:
            raise RuntimeError("Calibration XY/Z disagrees with the commanded position")

    def _nominal_focal_px(self):
        """The fixture's lens focal length in pixels (lens_focal_mm / pixel_size_um), or None."""
        focal_mm = getattr(self.fixture, "lens_focal_mm", 0)
        pixel_um = getattr(self.fixture, "pixel_size_um", 0)
        return focal_mm / (pixel_um / 1000) if focal_mm > 0 and pixel_um > 0 else None

    def _sample(self, board, direction, position, depth, target):
        capture, xyz = self._capture_at_position()
        points = checkerboard_corners(capture, board)
        # The detector may reverse the order on a symmetric board between frames.
        if (points[-1] - points[0]) @ direction < 0:
            points = points[::-1].copy()
        self._record(position, depth, target, xyz, capture, points)
        return float(xyz[2]), points

    def _calibrate(self, chart):
        board = chart["checkerboard"]
        distances = self.recipe.distances()
        middle = min(distances[1:-1], key=lambda wd: abs(wd-self.recipe.nominal_wd_mm))
        near, mid, far = (round(self.fixture.z_for_wd(wd), 3) for wd in (distances[0], middle, distances[-1]))
        # at least LENS_DEPTH_HALF_SPAN_MM either side, inside the usable Z (with room to approach from above)
        lo, hi = self.fixture.usable_z()
        near = round(max(lo, min(near, mid - LENS_DEPTH_HALF_SPAN_MM)), 3)
        far = round(min(hi - LENS_Z_APPROACH_MM, max(far, mid + LENS_DEPTH_HALF_SPAN_MM)), 3)
        if min(mid-near, far-mid) <= 2*self.fixture.position_tolerance_mm:
            raise ValueError("Increase the sweep span so the measured calibration depths can be distinguished")
        checker = np.asarray(self.panel_positions["checkerboard"])
        mtf = self.panel_positions.get("mtf")
        if mtf is not None and np.linalg.norm(checker - mtf) <= self.fixture.position_tolerance_mm:
            raise ValueError("Record a different XY position for the MTF panel")
        approach = round(far + LENS_Z_APPROACH_MM, 3)
        for center in self.panel_positions.values():
            for z in (near, mid, far, approach):
                self.stage.check_xy(*center, z)
        self._start_diagnostics(near, mid, far)
        self._move(*checker, mid)
        frame, xyz = self._capture_at_position()
        corners = checkerboard_corners(frame, board)
        direction = corners[-1] - corners[0]
        self._record(0, "mid", checker, xyz, frame, corners)
        size = (frame.pixels.shape[1], frame.pixels.shape[0])
        if size != tuple(self.xy_calibration.image_size_px):
            raise ValueError("Camera image dimensions differ from the measured XY mapping")
        shift = (.44*np.asarray(size) - .625*np.ptp(corners, axis=0))
        if np.any(shift < .08*np.asarray(size)):
            raise ValueError("Checkerboard fills too much of the frame to sample the edges")
        offsets = np.array([(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1), (-.8, -.8), (.8, .8)]) * shift
        positions = np.round(checker + np.linalg.solve(self.xy_calibration.jacobian_px_per_mm, offsets.T).T, 3)
        for x, y in positions:
            for depth in (near, mid, far, approach):
                self.stage.check_xy(x, y, depth)
        groups = []
        for index, (x, y) in enumerate(positions):
            self._state("CALIBRATING", f"Checkerboard position {index+1} of {PLACEMENTS}")
            self._move(x, y, mid)
            at_mid = self._sample(board, direction, index, "mid", (x, y)) if index else (float(xyz[2]), corners)
            self._move(x, y, near)
            at_near = self._sample(board, direction, index, "near", (x, y))
            self._move(x, y, far)
            at_far = self._sample(board, direction, index, "far", (x, y))
            groups.append((at_near, at_mid, at_far))
            self._move(x, y, mid)
            self.on_event("progress", index+1, PLACEMENTS)
        self._state("FITTING", "Fitting the lens and checking independent positions")
        fit = {}
        try:
            lens = fit_flat_lens(groups, board, size, str(frame.metadata["camera_serial"]), middle,
                                 self.recipe.quality.max_marker_reprojection_px, check_abort=self._check_abort,
                                 report=fit, nominal_focal_px=self._nominal_focal_px())
        finally:
            self._write_samples(fit=fit, max_rms_px=self.recipe.quality.max_marker_reprojection_px)
        return lens, mid

    def run(self):
        if self.state != "IDLE":
            raise RuntimeError("A calibration controller runs only once")
        outcome, message, details = "FAILED", "", {}
        try:
            self._state("PREFLIGHT")
            if not self.simulated and self.recipe.pixel_format == "RGB8":
                raise ValueError(LENS_NEEDS_RAW)
            self.recipe.validate_fixture(self.fixture, self.settings.printer.z_max, simulation=self.simulated)
            if not self.simulated:
                if self.operator_confirmed is not True:
                    raise ValueError("Approve supervised XY/Z motion before calibration")
                self.checks.validate()
            self.xy_calibration.validate(self.fixture)
            chart = load_chart(self.recipe.chart_path)
            self._printer_guard()
            self._check_abort()
            self.stage.open()
            self.camera.open()
            lens, mid = self._calibrate(chart)
            self._check_abort()
            path = self.attempt_dir / "lens.json"
            atomic_json(path, asdict(lens))
            details = {"lens_calibration": lens, "lens_path": str(path)}
            message = f"Saved {path}. Lens validation {max(lens.validation_rms_px):.2f} px RMS."
            fit_report = self._diagnostics.get("fit", {})
            if fit_report.get("coverage"):
                message += " " + coverage_text(fit_report["coverage"])
            if "mtf" in self.panel_positions:
                self._state("CHECKING", "Moving to the MTF target for a corrected chart check")
                self._move(*self.panel_positions["mtf"], mid)
                capture, _ = self._capture_at_position()
                recipe = replace(self.recipe, lens_calibration=lens)
                registration, _, _ = register_capture(capture, chart, recipe)
                if not registration["full_field_visible"]:
                    raise ValueError("MTF chart is clipped. Check its saved position before scanning.")
                registration.pop("homography")
                registration.pop("project_chart")
                details.update(preview_registration=registration, pixel_format=recipe.pixel_format,
                               image_size_px=lens.image_size_px, camera_serial=lens.camera_serial,
                               simulated=self.simulated)
                message += f" MTF chart check {registration['reprojection_rms_px']:.2f} px RMS."
            else:
                message += " Center the MTF panel and run Check chart before scanning."
            self._check_abort()
            outcome = "COMPLETED"
        except InterruptedError as exc:
            outcome, message = "ABORTED", str(exc)
        except Exception as exc:
            outcome, message = "FAILED", str(exc)
        finally:
            outcome, message = self._close_devices(outcome, message)
            self._write_samples(outcome=outcome, message=message,
                                finished=datetime.now(timezone.utc).isoformat())
            if self.attempt_dir is not None and outcome != "COMPLETED":
                message = f"{message.rstrip('.')}. Photos and measured corners: {self.attempt_dir}"
            self._state(outcome, message)
        return RunResult(outcome, "", message, details=details)
