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


def _count(widths, names):
    votes = dict(closer=0, farther=0, inside=0)
    for name in names:
        trend = edge_trend(*zip(*widths[name])) if widths[name] else None
        if trend:
            votes[trend] += 1
    return votes


def _leaning(votes):
    """"closer" / "farther" / "inside" when enough edges agree, else None."""
    direction, other = ("closer", "farther") if votes["closer"] >= votes["farther"] else ("farther", "closer")
    if votes[direction] >= max(MIN_EDGES, 2 * votes[other]) and votes[direction] > votes["inside"]:
        return direction
    if votes["inside"] >= MIN_EDGES and votes["inside"] > votes["closer"] + votes["farther"]:
        return "inside"
    return None


def propose_range(widths, recipe, wd_limits, *, visible_from=None, circle=None):
    """`widths`: {(region, edge): [(commanded WD, width), ...]}; `wd_limits`: the fixture's usable
    (closest, farthest) WD; `circle`: the names in `widths` inside the sensor circle, None when the run
    has no circle. The circle decides the direction when its own edges agree on one.
    Returns dict(direction, votes, circle_votes, circle, message, suggested_recipe or None); `circle` is
    what the edges in the circle say: "closer", "farther", "inside" (the sweep) or None."""
    votes = _count(widths, widths)
    in_circle = _count(widths, [n for n in widths if n in circle]) if circle is not None else None
    verdict = _leaning(in_circle) if in_circle is not None else None
    result = dict(direction=None, votes=votes, circle_votes=in_circle, circle=verdict, message="",
                  suggested_recipe=None)
    direction, counted, where = _leaning(votes), votes, ""
    if verdict in ("closer", "farther"):
        direction, counted, where = verdict, in_circle, " inside the sensor circle"
    elif verdict == "inside":
        counted = {k: votes[k] - in_circle[k] for k in votes}
        where = " outside the sensor circle"
    if direction not in ("closer", "farther") or not counted[direction]:
        return result
    result["direction"] = direction
    start, end, nominal = recipe.wd_start_mm, recipe.wd_end_mm, recipe.nominal_wd_mm
    seen = (f"{counted[direction]} of {sum(counted.values())} edges with a clear trend{where} get sharper "
            f"{direction} than this sweep went.")
    if verdict == "inside":
        rest = "".join(f", {in_circle[k]} {k} than it went" for k in ("closer", "farther") if in_circle[k])
        seen = (f"Inside the sensor circle most edges are sharpest within this sweep ({in_circle['inside']} of "
                f"{sum(in_circle.values())} with a clear trend{rest}). Another sweep would mainly be for the area "
                f"around the circle: {seen}")
    lowest, highest = wd_limits
    chart_limits = direction == "closer" and visible_from is not None and visible_from > lowest
    if chart_limits:
        why = (f"the size of the chart: closer than {visible_from:.1f} mm its outer squares leave the photo. The "
               f"measured safe range goes on to {lowest:.1f} mm, so a smaller chart (generated for a shorter "
               "working distance) allows a closer sweep")
        lowest = visible_from
    else:
        why = f"the measured safe range, which ends at {lowest if direction == 'closer' else highest:.1f} mm"
    if direction == "closer":
        lo, hi = max(lowest, start - SEARCH_MM), min(end, start + OVERLAP_MM)
        room, limited = start - lo, lowest > start - SEARCH_MM
    else:
        lo, hi = max(start, end - OVERLAP_MM), min(highest, end + SEARCH_MM)
        room, limited = hi - end, highest < end + SEARCH_MM
    if room < MIN_GAIN_MM:
        result["message"] = f"{seen} There is no room to go {direction}. The limit is {why}."
        return result
    step = next((s for s in STEPS_MM if (hi - lo) / s <= MAX_POSITIONS - 1), STEPS_MM[-1])
    # On the nominal plane's grid, rounded inwards.
    first = math.ceil((lo - nominal) / step - 1e-6)
    last = math.floor((hi - nominal) / step + 1e-6)
    lo, hi = round(nominal + first*step, 3), round(nominal + last*step, 3)
    if last - first < 4:
        result["message"] = f"{seen} There is no room for a new sweep. The limit is {why}."
        return result
    result["suggested_recipe"] = dict(wd_start_mm=lo, wd_end_mm=hi, step_mm=step)
    result["message"] = (f"{seen} Proposed sweep: {lo:g}–{hi:g} mm in steps of {step:g} mm."
                         + (f" The limit is {why}." if limited else ""))
    return result
