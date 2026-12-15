"""Soft outer markers (curved focal plane): corners from fitted edge lines."""
import json

import cv2
import numpy as np
import pytest
import tifffile

from focusfield.chart import marker_corners_mm, register_chart
from focusfield.lens import LensCalibration

W, H = 2028, 1520
CENTER = np.array([50., 40.])


@pytest.fixture(scope="module")
def lens():
    # the profile measured on the printer on 2026-12-15
    return LensCalibration("CAM", (4056, 3040), ((2120.49, 0, 2085.22), (0, 2120.49, 1552.92), (0, 0, 1)),
                           (0.01046, -0.06812, 0.06591, -0.01960), model="fisheye")


def markers():
    tags = [(0, 32.275, 31.2167), (1, 62.225, 31.2167), (2, 62.225, 43.2833), (3, 32.275, 43.2833)]
    return dict(quiet_zone_mm=1.25, visible_field=dict(left=20.05, top=21.9, width=59.9, height=36.2),
                fiducials=[dict(id=i, size_mm=5.5, top_left_mm=[x, y]) for i, x, y in tags])


def render(lens, blur, curl_mm=0., wd=20., growth_mm=0.):
    """The chart through the lens on the Bayer green plane; `curl_mm` lifts the paper at the outer tags."""
    scale, chart = 40, markers()
    page = np.full((80*scale, 100*scale), 255, np.uint8)
    for f in chart["fiducials"]:
        n = round((f["size_mm"] + 2*growth_mm)*scale)
        x, y = (round((v - growth_mm)*scale) for v in f["top_left_mm"])
        page[y:y+n, x:x+n] = cv2.aruco.generateImageMarker(
            cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), f["id"], n)
    matrix = lens.analysis_matrix(2., (1, 0))
    yy, xx = np.mgrid[0:H, 0:W]
    ideal = lens.undistort(np.c_[xx.ravel(), yy.ravel()], matrix)
    rays = (ideal - matrix[:2, 2]) / matrix[0, 0]
    on_page = rays * wd
    for _ in range(8):
        on_page = rays * (wd - curl_mm*(on_page[:, :1]/17.7)**2)
    sample = np.float32((on_page + CENTER)*scale - .5).reshape(H, W, 2)
    image = cv2.remap(page, sample, None, cv2.INTER_LINEAR, borderValue=255)/255*.7 + .1
    image = cv2.GaussianBlur(image, (0, 0), blur/2)
    return image + np.random.default_rng(1).normal(0, .01, image.shape), chart


def register(image, chart, lens, **kw):
    return register_chart(image, chart, lens_calibration=lens, sensor_pitch=2., sensor_offset=(1, 0), **kw)


def test_sharp_markers_keep_the_detector_corners(lens):
    assert register(*render(lens, 1.4), lens)["marker_corner_method"] == "detector"


def test_soft_markers_are_located_from_their_edges(lens):
    image, chart = render(lens, 13.)
    result = register(image, chart, lens)
    assert result["marker_corner_method"] == "edge_lines" and result["reprojection_rms_px"] < 2.5
    truth = np.concatenate([marker_corners_mm(f) for f in chart["fiducials"]]) - CENTER
    pixels = cv2.fisheye.projectPoints(np.c_[truth, np.zeros(16)].reshape(-1, 1, 3), np.zeros(3), np.array([0, 0, 20.]),
                                       np.array(lens.camera_matrix), np.array(lens.dist_coeffs))[0].reshape(-1, 2)
    found = np.concatenate([result["marker_corners_px"][str(f["id"])] for f in chart["fiducials"]])
    assert np.linalg.norm(found - pixels, axis=1).max() < 4


@pytest.mark.parametrize("blur", [1.4, 8.])
def test_curled_paper_is_still_refused(lens, blur):
    image, chart = render(lens, blur, curl_mm=.6)
    with pytest.raises(ValueError, match=r"exceeds the 3 sensor-pixel limit \(per marker 0: "):
        register(image, chart, lens)


def test_a_failed_check_keeps_its_photo(tmp_path):
    from types import SimpleNamespace
    from pathprogrammer.ui.focusfield_panel import _save_failed_check
    capture = SimpleNamespace(pixels=np.ones((4, 6), np.uint16), metadata={"camera_serial": "CAM"})
    text = _save_failed_check(tmp_path, capture, {}, SimpleNamespace(lens_calibration=None), "too far off")
    folder, = tmp_path.glob("check-*")
    assert str(folder) in text
    assert tifffile.imread(folder / "chart.tiff").shape == (4, 6)
    assert json.loads((folder / "check.json").read_text())["reason"] == "too far off"


def test_soft_tag_in_a_dim_corner_is_still_decoded(lens):
    """Correct exposure in the middle leaves the corners dim: the standard threshold misses tag 1."""
    image, chart = render(lens, 12.)
    yy, xx = np.mgrid[0:H, 0:W]
    dim = image * np.clip(1 - .86*np.hypot((xx - 500)/1150, (yy - 900)/1150)**2, .12, 1)
    standard = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50))
    ids = standard.detectMarkers(np.uint8(np.clip(dim, 0, 1)*255))[1]
    assert ids is None or 1 not in ids
    assert set(register(dim, chart, lens, max_reprojection_rms_px=99)["marker_corners_px"]) == {"0", "1", "2", "3"}


def test_ink_spread_is_measured_and_removed_but_a_wrong_tag_size_is_not(lens):
    image, chart = render(lens, 12., growth_mm=.025)
    result = register(image, chart, lens)
    assert result["marker_corner_method"] == "edge_lines" and result["reprojection_rms_px"] < 2.5
    assert result["marker_print_growth_mm"] == pytest.approx(.025, abs=.012)
    with pytest.raises(ValueError, match="exceeds the 3"):
        register(*render(lens, 12., growth_mm=.15), lens)
