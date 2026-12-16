"""Printable targets and image geometry for optical XY repeatability."""

from itertools import combinations
from math import dist
from xml.etree import ElementTree as ET

import cv2
import numpy as np

from focusfield.lens import distort_points
from focusfield.pose import estimate_planar_pose

CROSS_LENGTH = 8.0
CROSS_WIDTH = 2.0
HEIGHT = 0.4
MARKER_PITCH = 12.0
MARKER_SIZES = (2.8, 1.8, 1.8, 1.8)
# Leave room on landscape A4 for printer margins, placement instructions and a scale check.
PAPER_MAX_SIZE = (267.0, 168.0)
# Target coordinates are right/down as seen from above. Bed +Y is the opposite of image-plane +Y.
MARKER_SIGNS = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]])
_W, _L = CROSS_WIDTH / 2, CROSS_LENGTH / 2
CROSS = np.array([(-_W, -_L), (_W, -_L), (_W, -_W), (_L, -_W), (_L, _W), (_W, _W),
                  (_W, _L), (-_W, _L), (-_W, _W), (-_L, _W), (-_L, -_W), (-_W, -_W)])


def target_layout(area, offsets, travel):
    """Place four corner crosses and one central cross in the common viewable print area."""
    radius = CROSS_LENGTH / 2
    # Allow for the target footprint, the slicer's skirt and some sighting margin at travel limits.
    print_margin = radius + 6
    view_margin = 4
    limits = []
    for axis, ((bed_min, bed_max), (travel_min, travel_max)) in enumerate(zip(area, travel)):
        lower = max(bed_min + print_margin,
                    max(travel_min - offset[axis] + view_margin for offset in offsets))
        upper = min(bed_max - print_margin,
                    min(travel_max - offset[axis] - view_margin for offset in offsets))
        if upper - lower < 2 * MARKER_PITCH:
            raise ValueError("The common print and camera area is too small. Check both camera offsets.")
        limits.append((lower, upper))
    (left, right), (front, back) = limits
    corners = [(left, front), (left, back), (right, front), (right, back)]
    start, end = max(combinations(corners, 2), key=lambda pair: dist(*pair))
    positions = {"P": start, "Q": end, "M": ((left + right) / 2, (front + back) / 2)}
    positions.update(zip(("R", "S"), (corner for corner in corners if corner not in (start, end))))
    return positions


def marker_centres(pitch):
    return MARKER_SIGNS * (np.asarray(pitch) / 2)


def paper_bounds(area):
    bounds = []
    for (low, high), limit in zip(area, PAPER_MAX_SIZE):
        inset = max(0, high - low - limit) / 2
        bounds.append((low + inset, high - inset))
    return tuple(bounds)


def export_paper(positions, bounds, path, *, centred=False):
    from focusfield.generate_chart import SVG_NS, add_text, save_a4_pdf, svg_element

    (left, right), (front, back) = bounds
    width, height = right - left, back - front
    x0, y0 = (287 - width) / 2, (200 - height) / 2
    svg = ET.Element(f"{{{SVG_NS}}}svg", {"viewBox": "0 0 287 200"})
    font = dict(font_family="Arial, sans-serif", font_size=3.1)
    add_text(svg, x0, 6, "CAMERA XY TARGETS", **font, font_weight="bold")
    add_text(svg, x0, 11, f"Print at 100% (Actual Size). Trim on the dashed line to {width:g} x {height:g} mm.",
             **font)
    svg_element(svg, "rect", x=x0, y=y0, width=width, height=height, fill="none", stroke="#555555",
                stroke_width=0.2, stroke_dasharray="2 1.5")
    add_text(svg, x0 + width / 2, y0 + height - 2, "FRONT OF PRINTER", **font, text_anchor="middle")
    place = ("Put the centre cross in the middle of the bed, less than 10 mm off and roughly straight. Tape the sheet flat."
             if centred else
             f"Place the front-left trim corner at bed X {left:g}, Y {front:g} mm. Tape the sheet flat.")
    add_text(svg, x0, y0 + height + 5, place, **font)

    scale_y = y0 + height + 10
    svg_element(svg, "path", d=f"M {x0},{scale_y - 1} v 2 m 0,-1 h 50 m 0,-1 v 2", fill="none",
                stroke="black", stroke_width=0.2)
    add_text(svg, x0 + 53, scale_y + 1, "50 mm scale check", **font)

    for name, (x, y) in positions.items():
        cx, cy = x0 + x - left, y0 + back - y
        points = " ".join(f"{cx + dx:g},{cy + dy:g}" for dx, dy in CROSS)
        svg_element(svg, "polygon", points=points, fill="black")
        if name == "M":
            for (dx, dy), size in zip(marker_centres((MARKER_PITCH,) * 2), MARKER_SIZES):
                svg_element(svg, "rect", x=cx + dx - size / 2, y=cy + dy - size / 2,
                            width=size, height=size, fill="black")

    save_a4_pdf(svg, path, title="Camera XY target sheet")


def _cross_mesh():
    import trimesh

    # A welded prism from five adjoining cells, with faces only along its outer boundary.
    half_width, half_length = CROSS_WIDTH / 2, CROSS_LENGTH / 2
    coordinates = (-half_length, -half_width, half_width, half_length)
    cells = {(1, 0), (0, 1), (1, 1), (2, 1), (1, 2)}
    vertices, faces = [], []
    for i, j in sorted(cells):
        corners = [(coordinates[i], coordinates[j]), (coordinates[i + 1], coordinates[j]),
                   (coordinates[i + 1], coordinates[j + 1]), (coordinates[i], coordinates[j + 1])]
        index = len(vertices)
        vertices.extend((x, y, z) for z in (0, HEIGHT) for x, y in corners)
        faces.extend(tuple(index + k for k in face)
                     for face in ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7)))
        for edge, (di, dj) in enumerate(((0, -1), (1, 0), (0, 1), (-1, 0))):
            if (i + di, j + dj) not in cells:
                a, b = index + edge, index + (edge + 1) % 4
                faces.extend(((a, b, b + 4), (a, b + 4, a + 4)))
    return trimesh.Trimesh(vertices=vertices, faces=faces)


def export_plate(positions, path):
    import trimesh

    scene = trimesh.Scene()
    cross = _cross_mesh()
    for name, (x, y) in positions.items():
        scene.add_geometry(cross.copy().apply_translation((x, y, 0)), geom_name=name)
    mx, my = positions["M"]
    for index, ((x, y), size) in enumerate(zip(marker_centres((MARKER_PITCH,) * 2), MARKER_SIZES)):
        mark = trimesh.creation.box(extents=(size, size, HEIGHT))
        mark.apply_translation((mx + x, my - y, HEIGHT / 2))
        scene.add_geometry(mark, geom_name=f"M{index + 1}")
    scene.export(path)


def _diagonal_intersection(points):
    first, second, third, fourth = points
    direction = third - first
    other = second - fourth
    try:
        along, _ = np.linalg.solve(np.column_stack((direction, other)), second - first)
    except np.linalg.LinAlgError:
        raise ValueError("Target diagonals could not be resolved") from None
    return first + along * direction


def detect_target(gray, lens, *, markers=False, dark=False):
    """Return an undistorted cross centre and, at M, four distorted square centres."""
    if dark:
        gray = cv2.bitwise_not(gray)
    matrix = np.asarray(lens.camera_matrix)
    levels = np.percentile(gray, (20, 99.8))
    if levels[1] - levels[0] < 25:
        raise ValueError("Target contrast is too low")
    _, mask = cv2.threshold(gray, float(np.mean(levels)), 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    crosses, squares = [], []
    height, width = gray.shape
    for contour in contours:
        area = cv2.contourArea(contour)
        if not 30 <= area <= gray.size * 0.4:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if x <= 1 or y <= 1 or x + w >= width - 1 or y + h >= height - 1:
            continue
        polygon = cv2.approxPolyDP(contour, 0.012 * cv2.arcLength(contour, True), True)
        # Retry rounded squares with a coarser fit, preserving the 12-vertex cross.
        if markers and 4 < len(polygon) < 12:
            polygon = cv2.approxPolyDP(contour, 0.04 * cv2.arcLength(contour, True), True)
        if len(polygon) == 12:
            hull = set(cv2.convexHull(polygon, returnPoints=False).ravel())
            inner = [point for index, point in enumerate(polygon[:, 0]) if index not in hull]
            if len(inner) == 4:
                corners = np.asarray(inner, dtype=np.float32).reshape(-1, 1, 2)
                cv2.cornerSubPix(gray, corners, (4, 4), (-1, -1),
                                 (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01))
                crosses.append(_diagonal_intersection(lens.undistort(corners, matrix)))
        elif markers and len(polygon) == 4 and cv2.isContourConvex(polygon):
            corners = polygon.astype(np.float32)
            cv2.cornerSubPix(gray, corners, (4, 4), (-1, -1),
                             (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01))
            ideal = lens.undistort(corners, matrix)
            squares.append((abs(cv2.contourArea(ideal.astype(np.float32))), _diagonal_intersection(ideal)))
    if len(crosses) != 1:
        colour = "black" if dark else "white"
        raise ValueError(f"Expected one unobstructed {colour} cross, found {len(crosses)}")
    cross, = crosses
    if not markers:
        return cross, None
    if len(squares) != 4:
        return cross, None
    squares.sort(key=lambda item: np.arctan2(item[1][1] - cross[1], item[1][0] - cross[0]))
    first = max(range(4), key=lambda index: squares[index][0])
    if squares[first][0] < 1.3 * sorted(area for area, _ in squares)[-2]:
        return cross, None
    ordered = np.array([squares[(first + index) % 4][1] for index in range(4)])
    return cross, distort_points(ordered, matrix, matrix, lens.dist_coeffs, model=lens.model)


def target_pose(markers, pitch, lens):
    if markers is None:
        raise ValueError("Four identifiable reference squares must be visible around M")
    points = np.column_stack((marker_centres(pitch), np.zeros(4)))
    return estimate_planar_pose(points, markers, lens, max_tilt_deg=25)


def optical_xy(pixel, pose, lens, *, z_adjustment=0):
    """Optical axis on the bed relative to the detected target, in bed-axis millimetres."""
    matrix = np.asarray(lens.camera_matrix)
    rotation, _ = cv2.Rodrigues(np.asarray(pose.rotation_vector_rad))
    normal = rotation[:, 2]
    ray = np.r_[(pixel - matrix[:2, 2]) / matrix.diagonal()[:2], 1.0]
    axis = np.array([0, 0, 1.0])
    distance = pose.camera_center_perpendicular_distance_mm + z_adjustment * normal[2]
    if min(ray @ normal, axis @ normal, distance) <= 0:
        raise ValueError("Target ray does not meet the calibrated plane in front of the camera")
    offset = (distance * (axis / (axis @ normal) - ray / (ray @ normal))) @ rotation
    return offset[:2] * (1, -1)
