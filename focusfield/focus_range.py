"""After a sweep that did not reach best focus: which way is it sharper, and which sweep to run next.

Uses the 20-80% edge widths, which still change far out of focus where the MTF reads zero. Only a
direction is taken from them, never a focus distance: the proposal is a coarse search of at most
SEARCH_MM that way, inside the measured limits, and the operator approves it like any other scan.
"""
import math

import cv2
import numpy as np

from .chart import marker_corners_mm

SEARCH_MM = 6.0         # how far past the sweep a proposal looks
OVERLAP_MM = 1.0        # of the old sweep that is measured again
MAX_POSITIONS = 31
MIN_GAIN_MM = 0.5       # less room than this is not worth a new sweep
MIN_EDGES = 8
STEPS_MM = (0.05, 0.1, 0.2, 0.25, 0.5)


def edge_trend(wd, width):
    """"closer" / "farther" (sharper that way), "inside" (sharpest within the sweep) or None (no clear trend)."""
    wd, width = np.asarray(wd, float), np.asarray(width, float)
    positions = np.unique(wd)
    if len(positions) < 5:
        return None
    middle = np.array([np.median(width[wd == p]) for p in positions])
    x = positions - positions.mean()
    (a, b, c), cov = np.polyfit(x, middle, 2, cov=True)
    if a > 3 * math.sqrt(max(cov[0, 0], 0)) and x[0] < -b / (2*a) < x[-1]:
        ends = min(np.polyval((a, b, c), x[0]), np.polyval((a, b, c), x[-1]))
        if ends - np.polyval((a, b, c), -b / (2*a)) > 0.02 * np.median(middle):
            return "inside"
    (slope, _), cov = np.polyfit(x, middle, 1, cov=True)
    if abs(slope) < 4 * math.sqrt(max(cov[0, 0], 0)) or abs(slope) * np.ptp(x) < 0.02 * np.median(middle):
        return None
    return "closer" if slope > 0 else "farther"


def closest_visible_wd(chart, marker_corners_px, lens, wd):
    """Smallest WD at which every square's search area is still in the frame, seen from a photo
    at `wd`; None when the pose cannot be found."""
    markers = np.concatenate([marker_corners_mm(f) for f in chart["fiducials"]])
    observed = np.array([marker_corners_px[str(f["id"])] for f in chart["fiducials"]], float).reshape(-1, 2)
    identity = np.eye(3)
    matrix, coeffs = np.asarray(lens.camera_matrix), np.asarray(lens.dist_coeffs)
    normal = (lens.undistort(observed, matrix) - matrix[:2, 2]) / [matrix[0, 0], matrix[1, 1]]
    found, rotation, shift = cv2.solvePnP(np.c_[markers, np.zeros(len(markers))], normal, identity, None)
    if not found:
        return None
    turn = cv2.Rodrigues(rotation)[0]
    points = np.array([[x + i*0.95*s["side_mm"], y + j*0.95*s["side_mm"], 0] for s in chart["slanted_squares"]
                       for x, y in [s["center_mm"]] for i in (-1, 1) for j in (-1, 1)])
    placed = points @ turn.T + shift.ravel()
    project = cv2.fisheye.projectPoints if lens.model == "fisheye" else cv2.projectPoints
    visible = None
    for closer in np.arange(0, wd, 0.1):
        moved = placed - [0, 0, closer]
        if moved[:, 2].min() <= 1:
            break
        args = (np.zeros(3), np.zeros(3), matrix, coeffs)
        pixels = project(moved.reshape(-1, 1, 3), *args)[0].reshape(-1, 2)
        if np.any(pixels < 4) or np.any(pixels > np.array(lens.image_size_px) - 4):
            break
        visible = wd - closer
    return visible


def propose_range(widths, recipe, wd_limits, *, visible_from=None):
    """`widths`: {(region, edge): [(commanded WD, width), ...]}; `wd_limits`: the fixture's usable
    (closest, farthest) WD. Returns dict(direction, votes, message, suggested_recipe or None)."""
    votes = dict(closer=0, farther=0, inside=0)
    for samples in widths.values():
        trend = edge_trend(*zip(*samples)) if samples else None
        if trend:
            votes[trend] += 1
    result = dict(direction=None, votes=votes, message="", suggested_recipe=None)
    direction = "closer" if votes["closer"] >= votes["farther"] else "farther"
    count = votes[direction]
    if count < MIN_EDGES or count < 2 * votes["closer" if direction == "farther" else "farther"] or count <= votes["inside"]:
        return result
    result["direction"] = direction
    start, end, nominal = recipe.wd_start_mm, recipe.wd_end_mm, recipe.nominal_wd_mm
    seen = f"{count} of {sum(votes.values())} edges with a clear trend get sharper {direction} than this sweep went."
    lowest, highest = wd_limits
    why = "the measured safe range"
    if visible_from is not None and visible_from > lowest:
        lowest, why = visible_from, "the whole chart staying in view"
    if direction == "closer":
        lo, hi = max(lowest, start - SEARCH_MM), min(end, start + OVERLAP_MM)
        room, limited = start - lo, lowest > start - SEARCH_MM
    else:
        lo, hi = max(start, end - OVERLAP_MM), min(highest, end + SEARCH_MM)
        room, limited, why = hi - end, highest < end + SEARCH_MM, "the measured safe range"
    if room < MIN_GAIN_MM:
        result["message"] = f"{seen} There is no room to go there within the limit set by {why}."
        return result
    step = next((s for s in STEPS_MM if (hi - lo) / s <= MAX_POSITIONS - 1), STEPS_MM[-1])
    # On the nominal plane's grid, rounded inwards.
    first = math.ceil((lo - nominal) / step - 1e-6)
    last = math.floor((hi - nominal) / step + 1e-6)
    lo, hi = round(nominal + first*step, 3), round(nominal + last*step, 3)
    if last - first < 4:
        result["message"] = f"{seen} There is no room for a new sweep within the limit set by {why}."
        return result
    result["suggested_recipe"] = dict(wd_start_mm=lo, wd_end_mm=hi, step_mm=step)
    result["message"] = (f"{seen} Proposed sweep: {lo:g}–{hi:g} mm in steps of {step:g} mm"
                         + (f", limited by {why}." if limited else "."))
    return result
