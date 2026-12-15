"""Four unique chart markers, followed by local square/edge localization per frame.

Homography is used only for search seeds. SFR always uses original sensor pixels;
local square contours accommodate field distortion without warping the image.
"""
import json
from pathlib import Path
import cv2
import numpy as np
from scipy.ndimage import map_coordinates

from .lens import distort_points, rectification_maps


def load_chart(path):
    chart = json.loads(Path(path).read_text(encoding="utf-8"))
    if chart.get("units") != "mm" or chart.get("aruco_dictionary") != "DICT_4X4_50":
        raise ValueError("Chart must use millimetres and DICT_4X4_50")
    if chart.get("aruco_ids") != [0, 1, 2, 3] or sorted(f["id"] for f in chart["fiducials"]) != [0, 1, 2, 3]:
        raise ValueError("Chart requires unique corner marker IDs 0,1,2,3")
    for f in chart["fiducials"]:
        if f["size_mm"] <= 0 or not np.isfinite([f["size_mm"], *f["top_left_mm"]]).all():
            raise ValueError("Invalid marker geometry")
    regions = chart["slanted_squares"]
    if not regions or len({(s["row"], s["col"]) for s in regions}) != len(regions):
        raise ValueError("Chart regions must be nonempty and unique")
    for s in regions:
        if s["side_mm"] <= 0 or not np.isfinite([s["side_mm"], s["rotation_deg"], *s["center_mm"]]).all():
            raise ValueError("Invalid square geometry")
    field = chart["visible_field"]
    if (not np.isfinite([chart["page_width"], chart["page_height"], *field.values()]).all()
            or min(chart["page_width"], chart["page_height"], field["width"], field["height"]) <= 0):
        raise ValueError("Invalid page / visible field dimensions")
    if "checkerboard" in chart:
        board = chart["checkerboard"]
        cols, rows = board["inner_corners"]
        if (any(type(n) is not int or not 3 <= n <= 30 for n in (cols, rows))
                or not np.isfinite(board["square_mm"]) or board["square_mm"] <= 0):
            raise ValueError("Invalid checkerboard spacing or inner corner counts")
    return chart


def _missing_markers(detected_ids, expected_ids):
    unique_ids = set(detected_ids)
    return len(unique_ids) == len(detected_ids) < len(expected_ids) and unique_ids.issubset(expected_ids)


def marker_corners_mm(marker):
    """Match OpenCV's decoded top-left, top-right, bottom-right, bottom-left order."""
    x, y = marker["top_left_mm"]
    s = marker["size_mm"]
    return np.array([[x, y], [x+s, y], [x+s, y+s], [x, y+s]], dtype=float)


def preview_marker_corners(capture, chart, focal_mm, pixel_um, *, check_abort=lambda: None):
    """Decode markers for framing only, using approximate fisheye rectification."""
    from .acquisition import analysis_plane

    gray, pitch = analysis_plane(capture.pixels, capture.metadata)
    gray8 = np.uint8(gray * 255)
    raw_size = np.array(gray.shape[::-1])
    enhance = cv2.createCLAHE(clipLimit=3, tileGridSize=(8, 8))
    params = cv2.aruco.DetectorParameters()
    params.adaptiveThreshConstant = 3
    params.adaptiveThreshWinSizeMax = 51
    params.adaptiveThreshWinSizeStep = 8
    detector = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), params)
    expected = set(chart["aruco_ids"])
    offset = (1, 0) if pitch == 2 else (0, 0)
    sensor_size = capture.pixels.shape[1::-1]
    coefficients = np.zeros(4)
    best = {}
    # A smaller preview can suppress noise and vignetting around large tags.
    for width in dict.fromkeys(min(limit, raw_size[0]) for limit in (1200, 400)):
        size = tuple(np.maximum(1, np.rint(raw_size * width/raw_size[0])).astype(int))
        scale = np.array(size) / raw_size
        image = enhance.apply(cv2.resize(gray8, size, interpolation=cv2.INTER_AREA))
        # Try both the nominal model and milder radial warps. These approximate
        # projections are used only to decode tags in a framing preview.
        for focal_factor, fit_scale in ((0, 1.), (1., .5), (1.535, .5), (1.56, .55)):
            check_abort()
            detection_image = image
            if focal_factor:
                fx, fy = focal_factor * focal_mm / (pixel_um/1000 * pitch) * scale
                cx, cy = np.array(size)/2
                raw = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1.]])
                ideal = raw.copy()
                ideal[:2, :2] *= fit_scale
                detection_image = cv2.fisheye.undistortImage(image, raw, coefficients, Knew=ideal, new_size=size)
            corners, ids, _ = detector.detectMarkers(detection_image)
            if ids is None:
                continue
            ids = ids.ravel().tolist()
            found = {}
            for marker_id, marker in zip(ids, corners):
                if marker_id not in expected or ids.count(marker_id) != 1:
                    continue
                points = marker.reshape(4, 2).astype(float)
                if focal_factor:
                    points = distort_points(points, ideal, raw, coefficients, model="fisheye")
                points = ((points + .5) / scale - .5) * pitch + offset
                if np.isfinite(points).all() and np.all(points >= 0) and np.all(points < sensor_size):
                    found[marker_id] = points.tolist()
            if len(found) > len(best):
                best = found
            if set(best) == expected:
                check_abort()
                return best
    check_abort()
    return best


EDGE_SAMPLES = 25          # profiles along each marker edge
EDGE_MIN_SAMPLES = 15      # usable ones needed for a line
EDGE_MIN_CONTRAST = 0.05   # border to quiet zone, fraction of full scale
SHRINK = (0.5, 0.35, 0.25)   # last attempts at decoding the tags
MAX_PRINT_GROWTH_MM = 0.05 # ink spread per edge that is corrected; more is a wrong chart or layout


def edge_line_corners(gray, chart, project_chart):
    """Marker corners (chart mm) where lines fitted along the black border's edges cross.

    Blur rounds a corner inwards but leaves a straight edge in place, so this holds
    up on the soft outer markers of a lens with a curved focal plane, where the
    detector's own corners drift by several pixels. Profiles run across each edge in
    chart coordinates, from inside the border to the quiet zone. Returns None
    when an edge has too little evidence."""
    corners = []
    for marker in chart["fiducials"]:
        nominal = marker_corners_mm(marker)
        module = marker["size_mm"] / 6          # 4 x 4 bits plus the border
        across = np.linspace(-0.93*module, 0.9*min(module*1.35, chart.get("quiet_zone_mm", module)), 60)
        along = np.linspace(0.2, 0.8, EDGE_SAMPLES)
        lines = []
        for k in range(4):
            a, b = nominal[k], nominal[(k+1) % 4]
            normal = (a + b)/2 - nominal.mean(axis=0)
            normal /= np.linalg.norm(normal)
            points = (a + along[:, None]*(b - a))[:, None] + across[None, :, None]*normal
            pixels = project_chart(points.reshape(-1, 2))
            if np.any(pixels < 0) or np.any(pixels > [gray.shape[1]-1, gray.shape[0]-1]):
                return None
            profiles = map_coordinates(gray, [pixels[:, 1], pixels[:, 0]], order=1).reshape(len(along), -1)
            found = []
            for t, profile in zip(along, profiles):
                low, high = profile[:8].min(), profile[-8:].max()
                if high - low < EDGE_MIN_CONTRAST:
                    continue
                middle = (low + high)/2
                rising = np.flatnonzero((profile[:-1] < middle) & (profile[1:] >= middle))
                if len(rising):
                    i = rising[np.argmin(np.abs(across[rising]))]
                    part = (middle - profile[i]) / (profile[i+1] - profile[i])
                    found.append((t, across[i] + part*(across[i+1] - across[i])))
            if len(found) < EDGE_MIN_SAMPLES:
                return None
            t, offset = np.array(found).T
            fit = np.polyfit(t, offset, 1)
            miss = np.abs(np.polyval(fit, t) - offset)
            keep = miss <= max(3*np.median(miss), 1e-3)
            if keep.sum() < EDGE_MIN_SAMPLES:
                return None
            fit = np.polyfit(t[keep], offset[keep], 1)
            lines.append(np.cross([*(a + normal*np.polyval(fit, 0)), 1], [*(b + normal*np.polyval(fit, 1)), 1]))
        for k in range(4):
            crossing = np.cross(lines[k-1], lines[k])
            corners.append(crossing[:2] / crossing[2])
    return np.array(corners)


def print_growth(drawn, measured):
    """How far (mm) every marker edge lies outside the drawn one, the same for all four tags:
    ink spreads on paper. Solved together with the small homography that places the chart, so a
    scale, tilt or shift of the sheet is not taken for growth. Positive = printed larger."""
    centre = drawn.mean(axis=0)
    x, y = (drawn - centre).T / 10
    tags = drawn.reshape(-1, 4, 2)
    outward = np.sign(tags - tags.mean(axis=1, keepdims=True)).reshape(-1, 2)
    one, zero = np.ones_like(x), np.zeros_like(x)
    along_x = np.column_stack([x, y, one, zero, zero, zero, x*x, x*y, outward[:, 0]])
    along_y = np.column_stack([zero, zero, zero, x, y, one, x*y, y*y, outward[:, 1]])
    offset = measured - drawn
    fit = np.linalg.lstsq(np.vstack([along_x, along_y]), np.r_[offset[:, 0], offset[:, 1]], rcond=None)[0]
    return float(fit[-1]), outward


def register_chart(gray, chart, *, optical_center_px=None, sensor_pitch=1.0,
                   max_reprojection_rms_px=3.0, lens_calibration=None, sensor_offset=(0, 0),
                   refine_optical_corners=False):
    image = np.uint8(np.clip(gray, 0, 1) * 255)
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    detector = cv2.aruco.ArucoDetector(dictionary)
    corners, ids, _ = detector.detectMarkers(image)
    expected_ids = [0, 1, 2, 3]
    detected_ids = ids.ravel().tolist() if ids is not None else []
    rectified_matrix = None
    detection_image = image
    detection_params = None
    detection_scale = 1.        # of the image the tags were decoded in
    if _missing_markers(detected_ids, expected_ids):
        # Fallbacks in order: the rectified image (lens loaded), then a looser
        # threshold (uneven light can break a marker contour) on the raw image
        # and on the rectified one. The raw retry also runs with a lens loaded:
        # rectifying can lose a tag the raw image decodes (2026-12-10, a corner
        # tag at ~2000 px radius on a 19-11 photo was found raw only).
        params = cv2.aruco.DetectorParameters()
        params.adaptiveThreshConstant += 2
        attempts = [(image, params, False, 1.)]
        if lens_calibration is not None:
            rectified, maps = rectification_maps(
                lens_calibration, sensor_pitch, sensor_offset, (image.shape[1], image.shape[0]))
            rectified_image = cv2.remap(image, *maps, cv2.INTER_LINEAR)
            attempts = [(rectified_image, None, True, 1.), (image, params, False, 1.), (rectified_image, params, True, 1.)]
        # Last, shrunk copies: soft tags in the dim corners of a correctly exposed frame. Shrinking
        # averages the paper texture and noise and steepens the blurred border. At full size any one
        # threshold finds them only by luck (2026-12-15: tag 1 missed in 4 of 4 photos).
        attempts += [(cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), None, False, scale)
                     for scale in SHRINK if min(image.shape) * scale >= 200]
        for attempt_image, attempt_params, is_rectified, scale in attempts:
            attempt = detector if attempt_params is None else cv2.aruco.ArucoDetector(dictionary, attempt_params)
            attempt_corners, ids, _ = attempt.detectMarkers(attempt_image)
            attempt_ids = ids.ravel().tolist() if ids is not None else []
            if sorted(attempt_ids) == expected_ids:
                corners, detected_ids, detection_scale = attempt_corners, attempt_ids, scale
                detection_image, detection_params = attempt_image, attempt_params
                rectified_matrix = rectified if is_rectified else None
                break
            if len(set(attempt_ids) & set(expected_ids)) > len(set(detected_ids) & set(expected_ids)):
                detected_ids = attempt_ids  # the best partial set names what is missing
    if sorted(detected_ids) != expected_ids:
        missing_ids = sorted(set(expected_ids).difference(detected_ids))
        raise ValueError(
            "All four unique ArUco markers 0,1,2,3 must be visible. "
            f"Detected IDs {sorted(detected_ids) or 'none'}, missing IDs {missing_ids or 'none'}. "
            "Check the printed chart and the light margin around each marker."
        )
    def ordered_corners(ids, corners):
        found = dict(zip(ids, corners))
        points = np.asarray([found[f["id"]].reshape(4, 2) for f in chart["fiducials"]], dtype=float).reshape(-1, 2)
        return points if detection_scale == 1 else (points + 0.5) / detection_scale - 0.5

    def native_markers(points):
        native = points.reshape(-1, 4, 2)*sensor_pitch + sensor_offset
        return {str(f["id"]): v.tolist() for f, v in zip(chart["fiducials"], native)}

    source = np.concatenate([marker_corners_mm(f) for f in chart["fiducials"]])
    observed = ordered_corners(detected_ids, corners)
    ideal = observed
    if lens_calibration is not None:
        raw_matrix = lens_calibration.analysis_matrix(sensor_pitch, sensor_offset)
        coeffs = np.asarray(lens_calibration.dist_coeffs)
        ideal_matrix = raw_matrix if rectified_matrix is None else rectified_matrix
        if rectified_matrix is None:
            ideal = lens_calibration.undistort(observed, raw_matrix)
            round_trip = distort_points(ideal, ideal_matrix, raw_matrix, coeffs, model=lens_calibration.model)
            if not np.isfinite(round_trip).all() or np.max(np.linalg.norm(round_trip - observed, axis=1)) * sensor_pitch > 0.5:
                raise ValueError("Lens calibration could not invert observed marker coordinates")
        else:
            observed = distort_points(ideal, ideal_matrix, raw_matrix, coeffs, model=lens_calibration.model)
    h, _ = cv2.findHomography(np.asarray(source, dtype=float), ideal, 0)
    if h is None:
        raise ValueError("Degenerate chart localization")

    def project_chart(points):
        mapped = project(h, points)
        if lens_calibration is not None:
            mapped = distort_points(mapped, ideal_matrix, raw_matrix, coeffs, model=lens_calibration.model)
        if not np.isfinite(mapped).all():
            raise ValueError("Chart projection produced nonfinite coordinates")
        return mapped

    mapped = project_chart(source)
    error_px = float(np.sqrt(np.mean(np.sum((mapped - observed)**2, axis=1)))) * sensor_pitch
    corner_method, growth = "detector", None
    if error_px > max_reprojection_rms_px and lens_calibration is not None:
        # Soft markers: the outer ones cannot all be sharp with a curved focal plane.
        detector_fit = h, ideal_matrix
        h = raw_matrix @ np.linalg.inv(ideal_matrix) @ h
        ideal_matrix = raw_matrix               # project_chart reads both
        try:
            for _ in range(3):
                on_chart = edge_line_corners(gray, chart, project_chart)
                if on_chart is None:
                    break
                growth, outward = print_growth(source, on_chart)
                if abs(growth) > MAX_PRINT_GROWTH_MM:
                    on_chart = None
                    break
                # The corners as they would lie without the ink spread.
                edge_observed = project_chart(on_chart - growth*outward)
                h, _ = cv2.findHomography(source, lens_calibration.undistort(edge_observed, raw_matrix), 0)
                if h is None:
                    on_chart = None
                    break
            if on_chart is not None:
                edge_mapped = project_chart(source)
                edge_error = float(np.sqrt(np.mean(np.sum((edge_mapped - edge_observed)**2, axis=1)))) * sensor_pitch
        except (ValueError, cv2.error, np.linalg.LinAlgError):
            on_chart = None
        if on_chart is not None and edge_error < error_px:
            observed, mapped, error_px, corner_method = edge_observed, edge_mapped, edge_error, "edge_lines"
        else:
            h, ideal_matrix = detector_fit
            growth = None
    # Reject excessive distortion rather than asserting a homography corrects it.
    if error_px > max_reprojection_rms_px:
        suggestion = ("Verify the lens profile matches this camera setup."
                      if lens_calibration is not None else "For a distorted lens, load a measured lens calibration.")
        per_marker = np.sqrt(np.mean(np.sum((mapped - observed)**2, axis=1).reshape(-1, 4), axis=1)) * sensor_pitch
        per_marker = ", ".join(f"{f['id']}: {e:.1f}" for f, e in zip(chart["fiducials"], per_marker))
        raise ValueError(
            f"All four ArUco markers decoded. Marker reprojection RMS {error_px:.3f} sensor pixels "
            f"exceeds the {max_reprojection_rms_px:g} sensor-pixel limit "
            f"(per marker {per_marker}). "
            f"Check the printed layout and chart flatness. {suggestion}"
        )
    f = chart["visible_field"]
    field_points = [[f["left"], f["top"]], [f["left"]+f["width"], f["top"]],
                    [f["left"]+f["width"], f["top"]+f["height"]], [f["left"], f["top"]+f["height"]]]
    center = project_chart([[f["left"]+f["width"]/2, f["top"]+f["height"]/2]])[0] * sensor_pitch + sensor_offset
    width, height = (lens_calibration.image_size_px if lens_calibration is not None else
                     (gray.shape[1]*sensor_pitch, gray.shape[0]*sensor_pitch))
    target = np.asarray(optical_center_px if optical_center_px is not None else
                        [width/2, height/2], float)
    field_corners = project_chart(field_points) * sensor_pitch + sensor_offset
    perimeter = field_corners
    if lens_calibration is not None:
        boundary = np.concatenate([np.linspace(a, b, 17) for a, b in
                                   zip(field_points, field_points[1:] + field_points[:1])])
        perimeter = project_chart(boundary) * sensor_pitch + sensor_offset
    inside = bool(np.all(perimeter >= 2*sensor_pitch) and
                  np.all(perimeter < [width-2*sensor_pitch, height-2*sensor_pitch]))
    marker_corners = native_markers(observed)
    registration = dict(homography=h, project_chart=project_chart, reprojection_rms_px=error_px,
                        lens_corrected=lens_calibration is not None,
                        marker_corner_method=corner_method, marker_print_growth_mm=growth,
                        rectified_marker_detection=rectified_matrix is not None,
                        marker_corners_px=marker_corners,
                        marker_centers_px={k: np.mean(v, axis=0).tolist() for k, v in marker_corners.items()},
                        field_corners_px=field_corners.tolist(), chart_center_px=center.tolist(),
                        optical_center_px=target.tolist(), center_error_px=(center-target).tolist(),
                        optical_center_calibrated=optical_center_px is not None, full_field_visible=inside)
    if refine_optical_corners:
        # Use the same image and threshold that decoded the chart. Refined
        # corners are separate from the existing MTF search homography.
        params = detection_params if detection_params is not None else cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        try:
            refined, ids, _ = cv2.aruco.ArucoDetector(dictionary, params).detectMarkers(detection_image)
            if ids is not None and sorted(ids.ravel()) == expected_ids:
                points = ordered_corners(ids.ravel(), refined)
                if rectified_matrix is not None:
                    points = distort_points(points, rectified_matrix, raw_matrix, coeffs, model=lens_calibration.model)
                if np.isfinite(points).all():
                    registration["refined_marker_corners_px"] = native_markers(points)
        except cv2.error:
            # MTF still has the successful original registration.
            pass
    return registration


def detect_chart(gray, chart):
    registration = register_chart(gray, chart)
    return registration["homography"], registration["reprojection_rms_px"]


def register_capture(capture, chart, recipe, *, optical_center_px=None, refine_optical_corners=False):
    from .acquisition import analysis_plane

    gray, pitch = analysis_plane(capture.pixels, capture.metadata)
    lens = recipe.lens_calibration
    if lens is not None:
        lens.validate_capture(capture)
    # The native G1 lattice starts one column to the right of the image origin.
    offset = (1, 0) if lens is not None and pitch == 2 else (0, 0)
    registration = register_chart(gray, chart, optical_center_px=optical_center_px,
                                  sensor_pitch=pitch, sensor_offset=offset, lens_calibration=lens,
                                  max_reprojection_rms_px=recipe.quality.max_marker_reprojection_px,
                                  refine_optical_corners=refine_optical_corners and lens is not None)
    return registration, gray, pitch


def regional_metrics(capture, chart, recipe, *, optical_center_px=None, require_usable_edges=True):
    from .quality import required_regions, usable_edges
    from .sfr import slanted_edge
    capture.validate()
    registration, gray, pitch = register_capture(capture, chart, recipe, optical_center_px=optical_center_px)
    project_chart = registration.pop("project_chart")
    if not registration["full_field_visible"]:
        raise ValueError("Chart field is clipped; position manually before assisted motion")
    required = required_regions(chart)
    metrics, flags = {}, {}
    for square in chart["slanted_squares"]:
        region = f"r{square['row']}_c{square['col']}"
        if region not in required:
            continue
        values, failures, labels = [], [], []
        try:
            for label, horizontal, roi, _, _ in edge_rois(gray, registration["homography"], square,
                                                          project_chart=project_chart):
                try:
                    values.append(slanted_edge(roi, recipe.fixed_frequency_cpp, horizontal=horizontal,
                                               sensor_pitch=pitch, quality=recipe.quality).fixed_mtf)
                    labels.append(label)
                except ValueError as exc:
                    failures.append(str(exc))
        except ValueError as exc:
            failures.append(str(exc))
        if usable_edges(set(labels), recipe.quality):
            metrics[region] = float(np.median(values))
        elif not failures:
            failures.append("Insufficient usable edges or orientation coverage")
        flags[region] = failures
    missing = set(required) - metrics.keys()
    if missing and require_usable_edges:
        raise ValueError("Unusable center/peripheral edges: " + "; ".join(f"{r}: {flags[r]}" for r in sorted(missing)))
    return registration, metrics, flags


def project(h, points):
    return cv2.perspectiveTransform(np.float32(points).reshape(-1, 1, 2), h).reshape(-1, 2)


def edge_rois(gray, h, square, *, project_chart=None):
    cx, cy = square["center_mm"]
    side = square["side_mm"]
    points = [[cx, cy], [cx+side, cy], [cx, cy+side]]
    predicted = project_chart(points) if project_chart is not None else project(h, points)
    scale = min(np.linalg.norm(predicted[1] - predicted[0]), np.linalg.norm(predicted[2] - predicted[0]))
    px, py = predicted[0]
    radius = int(scale * 0.95)
    x0, y0 = int(px) - radius, int(py) - radius
    x1, y1 = int(px) + radius, int(py) + radius
    if x0 < 0 or y0 < 0 or x1 >= gray.shape[1] or y1 >= gray.shape[0]:
        raise ValueError("Square search ROI crosses image border")
    if scale < 30:
        raise ValueError("Square too small for reliable edge analysis")
    patch = gray[y0:y1, x0:x1]
    low, high = np.percentile(patch, [10, 90])
    def squares(image, tolerance):
        mask = np.uint8(image < (low+high)/2) * 255
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        found = []
        for contour in contours:
            polygon = cv2.approxPolyDP(contour, tolerance * cv2.arcLength(contour, True), True)
            if len(polygon) != 4 or not cv2.isContourConvex(polygon):
                continue
            if not 0.4*scale**2 <= cv2.contourArea(polygon) <= 1.8*scale**2:
                continue
            found.append(polygon.reshape(4, 2) + [x0, y0])
        return found

    candidates = squares(patch, 0.025)
    if not candidates:
        # Blur rounds the outer squares' corners and noise frays their outline: locate them on
        # a smoothed copy with a looser corner tolerance. The returned edges stay original samples.
        smooth = cv2.GaussianBlur(patch, (0, 0), 2)
        low, high = np.percentile(smooth, [10, 90])
        for tolerance in (0.025, 0.04, 0.06, 0.08):
            candidates = squares(smooth, tolerance)
            if candidates:
                break
    if not candidates:
        raise ValueError("Local slanted square not found")
    vertices = min(candidates, key=lambda v: np.linalg.norm(v.mean(axis=0)-predicted[0]))
    if np.linalg.norm(vertices.mean(axis=0)-predicted[0]) > scale * 0.4:
        raise ValueError("Local square too far from chart registration")
    rois = []
    for i in range(4):
        a, b = vertices[i], vertices[(i+1) % 4]
        mid = (a+b)/2
        horizontal = abs(a[0]-b[0]) > abs(a[1]-b[1])
        length = np.linalg.norm(a-b)
        half_w, half_h = (int(length*0.30), int(length*0.26))
        if not horizontal:
            half_w, half_h = half_h, half_w
        x, y = map(int, mid)
        if x-half_w < 0 or y-half_h < 0 or x+half_w > gray.shape[1] or y+half_h > gray.shape[0]:
            raise ValueError("Edge ROI crosses image border")
        roi = gray[y-half_h:y+half_h, x-half_w:x+half_w]
        # Sort by physical image side, retaining two orientation groups.
        label = ("top" if mid[1] < vertices[:, 1].mean() else "bottom") if horizontal else (
            "left" if mid[0] < vertices[:, 0].mean() else "right")
        rois.append((label, horizontal, roi, float(mid[0]), float(mid[1])))
    return rois
