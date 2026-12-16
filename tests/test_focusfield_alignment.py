"""Chart tilt (focusfield.alignment) on poses with a known tilt."""

import cv2
import numpy as np
import pytest

from focusfield import alignment as al
from focusfield.chart import load_chart
from focusfield.config import DEFAULT_CHART, Recipe
from tests.test_focusfield_pose import calibrated_lens, project_chart

CHART = load_chart(DEFAULT_CHART)
NAMES = [f"r{s['row']}_c{s['col']}" for s in CHART["slanted_squares"]]


def recipe(**changes):
    return Recipe(**{**dict(wd_start_mm=18, wd_end_mm=22, step_mm=0.1, frames_per_position=1, repetitions=2,
                            lens_calibration=calibrated_lens("fisheye")), **changes})


def scan(rotation, rec):
    """(poses, depth offset per region in mm) of a chart at this rotation, one photo per distance."""
    basis = cv2.Rodrigues(np.array(rotation, float))[0]
    offsets = {n: float(basis[2, :2] @ (np.array(s["center_mm"]) - al.chart_center(CHART)))
               for n, s in zip(NAMES, CHART["slanted_squares"])}
    poses = []
    for wd in rec.distances():
        corners, _, _ = project_chart(CHART, rec.lens_calibration, wd + 4, rotation=rotation, offset=(0.5, 0.3))
        registration = dict(marker_corners_px=corners, chart_center_px=[2000., 1500.], marker_corner_method="detector")
        poses.append(dict(image_id=len(poses) + 1, repetition=0, wd_mm=wd, commanded_wd_mm=wd,
                          **al.frame_alignment(CHART, registration, rec)))
    return poses, offsets


def test_signed_components_and_offsets_of_a_known_tilt():
    rec = recipe(wd_start_mm=19, wd_end_mm=21, step_mm=0.5, repetitions=1)
    turn = np.radians(2.0)
    for rotation, across, down in (((0, turn, 0), -2, 0), ((turn, 0, 0), 0, 2), ((0, -turn, 0), 2, 0)):
        poses, offsets = scan(rotation, rec)
        section = al.alignment(poses, CHART, rec, NAMES[:4])
        tilt = section["tilt"]
        assert tilt["total_deg"] == pytest.approx(2, abs=1e-3)
        assert (tilt["horizontal_deg"], tilt["vertical_deg"]) == (pytest.approx(across, abs=1e-3), pytest.approx(down, abs=1e-3))
        assert np.sign(np.round(tilt["direction_to_farther_side"], 3)).tolist() == [np.sign(across), np.sign(down)]
        for r in section["regions"]:
            assert r["depth_offset_um"] == pytest.approx(1000*offsets[r["region"]], abs=0.5)
        # A chart that is not turned in the photo: farther at the side the sign names.
        far = max(CHART["slanted_squares"], key=lambda s: offsets[f"r{s['row']}_c{s['col']}"])["center_mm"]
        assert np.sign((far - al.chart_center(CHART)) @ [across, down]) == 1
        assert section["depth_variation"]["field_mm"] == pytest.approx(max(offsets.values()) - min(offsets.values()), abs=1e-3)
        assert section["stability"]["largest_change_deg"] < 1e-3


def test_tilt_in_words_names_the_farther_sides():
    text = al.describe_tilt((np.radians(1), np.radians(2), 0), CHART)
    assert text.startswith("2.24°") and "left side" in text and "the bottom by 1.00°" in text


def test_without_a_lens_profile_there_is_a_reason_and_no_tilt():
    rec = recipe(lens_calibration=None)
    section = al.alignment([dict(valid=False, reason="No lens profile in this run.")], CHART, rec, NAMES)
    assert not section["available"] and "no lens profile" in section["reason"]
