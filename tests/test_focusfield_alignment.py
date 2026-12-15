"""Chart tilt and its compensation (focusfield.alignment) on poses and curves with a known tilt."""
from copy import deepcopy
import json

import cv2
import numpy as np
import pytest

from focusfield import alignment as al
from focusfield.chart import load_chart
from focusfield.config import DEFAULT_CHART, Recipe
from focusfield.field_maps import field_distribution
from focusfield.objectives import focus_objectives
from tests.test_focusfield_pose import calibrated_lens, project_chart

SIZE = (4056, 3040)
SETTINGS = dict(camera=dict(roi_centre=[0.5, 0.5], roi_radius=0.5))
CHART = load_chart(DEFAULT_CHART)
NAMES = [f"r{s['row']}_c{s['col']}" for s in CHART["slanted_squares"]]


def recipe(**changes):
    return Recipe(**{**dict(wd_start_mm=18, wd_end_mm=22, step_mm=0.1, frames_per_position=1, repetitions=2,
                            lens_calibration=calibrated_lens("fisheye")), **changes})


def scan(rotation, rec, *, noise=0.0, sharp=lambda local: 0.6 - 0.15*(local - 20)**2):
    """(rows, frames, poses) of a chart at this rotation. Every edge is equally sharp at the same distance from the
    lens, best at 20 mm, so all differences between the regions come from the tilt."""
    rng = np.random.default_rng(1)
    basis = cv2.Rodrigues(np.array(rotation, float))[0]
    offsets = {n: float(basis[2, :2] @ (np.array(s["center_mm"]) - al.chart_center(CHART)))
               for n, s in zip(NAMES, CHART["slanted_squares"])}
    rows, frames, poses = [], [], []
    for sweep in range(rec.repetitions):
        for wd in rec.distances():
            base = dict(image_id=len(frames) + 1, repetition=sweep, wd_mm=wd, commanded_wd_mm=wd)
            frames.append(dict(base, valid=True, reason=""))
            corners, _, _ = project_chart(CHART, rec.lens_calibration, wd + 4, rotation=rotation, offset=(0.5, 0.3))
            corners = {k: v + rng.normal(0, noise, v.shape) for k, v in corners.items()}
            registration = dict(marker_corners_px=corners, chart_center_px=[2000., 1500.], marker_corner_method="detector")
            poses.append(dict(base, **al.frame_alignment(CHART, registration, rec)))
            for i, (n, s) in enumerate(zip(NAMES, CHART["slanted_squares"])):
                value = sharp(wd + offsets[n])
                for edge in ("top", "bottom", "left", "right"):
                    rows.append(dict(base, region=n, edge=edge, valid=True, reason="", fixed_mtf=value, mtf50_cpp=value/4,
                                     edge_width_px=5 + 10*abs(wd + offsets[n] - 20), x_px=1400 + 200*s["col"], y_px=900 + 200*s["row"]))
    return rows, frames, poses, offsets


def analyze(rows, frames, poses, rec):
    raw = focus_objectives(rows, frames, rec, CHART, SETTINGS, frame_size=SIZE)
    field = field_distribution(rows, frames, rec, CHART, SIZE)
    section = al.alignment(poses, CHART, rec, raw["regions"])
    result, derived = al.tilt_compensation(rows, frames, rec, CHART, section, raw, SETTINGS, frame_size=SIZE, raw_field=field)
    json.dumps([section, result], allow_nan=False)
    return raw, field, section, result, derived


def test_signed_components_and_offsets_of_a_known_tilt():
    rec = recipe(wd_start_mm=19, wd_end_mm=21, step_mm=0.5, repetitions=1)
    turn = np.radians(2.0)
    for rotation, across, down in (((0, turn, 0), -2, 0), ((turn, 0, 0), 0, 2), ((0, -turn, 0), 2, 0)):
        *_, poses, offsets = scan(rotation, rec)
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


def test_compensation_brings_every_region_to_the_same_peak_and_leaves_the_rows_alone():
    rec = recipe()
    rows, frames, poses, offsets = scan((0.02, -0.03, 0.01), rec, noise=0.2)
    before = deepcopy(rows)
    raw, field, section, result, derived = analyze(rows, frames, poses, rec)
    assert rows == before
    assert result["available"] and not result["reasons"]
    true = al.components((0.02, -0.03, 0.01))["tilt_deg"]
    assert section["tilt"]["total_deg"] == pytest.approx(true, abs=0.1)
    at = result["field"]["commanded_wd_mm"].index(20.0)
    # Raw: the tilt alone makes the field look uneven. Compensated: even, up to the interpolation.
    assert field["sweeps"][0]["relative_sd"][field["commanded_wd_mm"].index(20.0)] > 0.01
    assert result["field"]["sweeps"][0]["relative_sd"][at] < 0.002
    best = result["objectives"]["objectives"]["roi_mean"]["candidate"]
    assert best["sampled_max_wd_mm"] == pytest.approx(20) and best["per_sweep"][0]["fit"]["best_wd_mm"] == pytest.approx(20, abs=0.02)
    assert best["sampled_max"] > result["raw_same_distances"]["objectives"]["roi_mean"]["candidate"]["sampled_max"]
    assert result["objectives"]["regions"] == raw["regions"] == result["raw_same_distances"]["regions"]
    assert result["objectives"]["objectives"]["roi_mean"]["decision"]["recommended_wd_mm"] is None


def test_values_are_interpolated_inside_the_sweep_only_and_never_across_a_gap():
    rec = recipe(repetitions=1)
    rows, frames, *_ = scan((0, 0, 0), rec, sharp=lambda local: 0.1*local)
    for r in rows:
        if r["region"] == NAMES[0] and r["edge"] == "top" and r["commanded_wd_mm"] == 20.0:
            r.update(valid=False, reason="Low edge contrast", fixed_mtf=None, mtf50_cpp=None)
    positions, derived = al.compensated_rows(rows, frames, rec, {NAMES[0]: 0.25, NAMES[1]: -0.25, NAMES[2]: 0.0, NAMES[3]: 0.2})
    get = {(r["region"], r["edge"], r["commanded_wd_mm"]): r for r in derived}
    assert len(derived) == 4*4*len(positions)
    assert get[NAMES[0], "left", 18.2]["reason"] == "outside the measured range"
    assert get[NAMES[1], "left", 21.8]["reason"] == "outside the measured range"
    row = get[NAMES[0], "left", 19.0]           # the photo of 18.75 mm: between 18.7 and 18.8
    assert (row["source_below_mm"], row["source_above_mm"], row["weight_above"]) == pytest.approx((18.7, 18.8, 0.5))
    assert row["fixed_mtf"] == pytest.approx(1.875)
    gap = [p for p in positions if not get[NAMES[0], "top", p]["valid"] and p > 18.3]
    assert gap == pytest.approx([20.2, 20.3])   # both need the missing 20.0 sample
    assert get[NAMES[2], "left", 18.0]["fixed_mtf"] == pytest.approx(1.8) and get[NAMES[2], "left", 22.0]["valid"]
    assert get[NAMES[3], "left", 20.0]["fixed_mtf"] == pytest.approx(1.98)      # exactly on a sample
    assert al.shared_positions(positions, {"a": 0.25, "b": -0.25}, ["a", "b"]) == pytest.approx(positions[3:-3])


def test_missing_scheduled_distance_is_not_bridged_even_when_absent_from_every_sweep():
    rec = recipe(wd_start_mm=19.8, wd_end_mm=20.2, step_mm=0.05)
    rows, frames, *_ = scan((0, 0, 0), rec)
    frames = [f for f in frames if f["commanded_wd_mm"] != 19.95]
    rows = [r for r in rows if r["commanded_wd_mm"] != 19.95]
    offsets = dict(zip(NAMES, [0.05, 0.025, 0.075, -0.025]))
    positions, derived = al.compensated_rows(rows, frames, rec, offsets)
    assert 19.95 not in positions
    for r in derived:
        if r["commanded_wd_mm"] == 20.0:
            assert r["valid"] == r["complete"] == (r["region"] == NAMES[3])
            if not r["valid"]:
                assert 19.95 in (r["source_below_mm"], r["source_above_mm"])


def test_compensated_field_keeps_the_raw_edges_per_sweep():
    rec = recipe()
    rows, frames, poses, _ = scan((0.02, -0.03, 0.01), rec, sharp=lambda wd: 0.4)
    center = al.required_regions(CHART)[0]
    for row in rows:
        if row["region"] == center and row["edge"] == "top":
            row["mtf50_cpp"] = 0.3
            if row["repetition"] == 0 and row["commanded_wd_mm"] == rec.wd_start_mm:
                row["valid"] = False
    _, raw, _, result, _ = analyze(rows, frames, poses, rec)
    corrected = result["field"]
    assert corrected["commanded_wd_mm"][0] > rec.wd_start_mm
    for field in (raw, corrected):
        i, j = field["commanded_wd_mm"].index(20.0), field["regions"].index(center)
        assert [s["mtf50_cpp"][i][j] for s in field["sweeps"]] == pytest.approx([0.1, 0.15])


def test_compensation_is_refused_with_a_reason():
    rec = recipe(step_mm=0.5)
    straight = analyze(*scan((0.0005, 0, 0), rec, noise=0.7)[:3], rec)[3]
    assert not straight["available"] and "uncertainty" in straight["reasons"][0] and straight["objectives"] is None

    rows, frames, poses, _ = scan((0.03, 0, 0), rec)
    for p in poses[:6]:
        p.update(valid=False, reason="Optical pose reprojection fit failed")
    few = analyze(rows, frames, poses, rec)[3]
    assert not few["available"] and "12 of 18 photos" in few["reasons"][0]

    rows, frames, poses, _ = scan((0.03, 0, 0), rec)
    for p in poses[:4]:
        p["vertical_tilt_deg"] += 2
    assert "changes by at most" in analyze(rows, frames, poses, rec)[3]["reasons"][0]

    no_lens = recipe(lens_calibration=None)
    poses = [dict(p, valid=False, reason="No lens profile in this run.") for p in poses]
    raw, _, section, result, derived = analyze(rows, frames, poses, no_lens)
    assert not section["available"] and "lens profile" in result["reasons"][0] and derived == []
    assert raw["objectives"]["roi_mean"]["available"]      # the raw analysis does not need it


def test_a_sweep_too_short_for_the_tilt_keeps_the_scores_raw_and_says_why():
    rec = recipe(wd_start_mm=19.8, wd_end_mm=20.2, step_mm=0.1)
    result = analyze(*scan((0.04, 0.02, 0), rec)[:3], rec)[3]
    assert result["objectives"] is None and any("A wider sweep" in r for r in result["reasons"])


def test_focal_tilt_is_separate_and_needs_peaks_over_the_field():
    rec = recipe()
    *_, poses, offsets = scan((0.02, -0.03, 0.0), rec)
    section = al.alignment(poses, CHART, rec, NAMES)
    middle = al.chart_center(CHART)
    fits = []
    for s, n in zip(CHART["slanted_squares"], NAMES):
        away = np.array(s["center_mm"]) - middle
        for edge in ("top", "left"):        # the chart's tilt, plus 5 µm/mm in X of the lens itself
            fits.append(dict(region=n, edge=edge, repetition=0, valid=True, x_mm=s["center_mm"][0], y_mm=s["center_mm"][1],
                             best_wd_mm=20 - offsets[n] + 0.005*away[0]))
    from focusfield.focus_fit import apparent_plane
    for edge in ("top", "left"):
        own = [f for f in fits if f["edge"] == edge]
        coeff, residual = apparent_plane([[f["x_mm"], f["y_mm"], f["best_wd_mm"]] for f in own])
        for f, d in zip(own, residual):
            f.update(apparent_plane_x=coeff[0], apparent_plane_y=coeff[1], apparent_plane_residual_mm=d)
    tilt = al.focal_tilt(fits, CHART, rec, section)
    assert tilt["available"] and not tilt["reasons"]
    for d in tilt["directions"].values():
        assert d["remaining_um_per_mm"] == pytest.approx([5, 0], abs=0.05)
        assert max(abs(r["residual_um"]) for r in d["residuals"]) < 1e-6
    thin = al.focal_tilt([f for f in fits if f["region"] in NAMES[:3]], CHART, rec, section)
    assert not thin["available"] and len(thin["reasons"]) == 2 and "corner regions" in thin["reasons"][0]


def test_tilt_in_words_names_the_farther_sides():
    text = al.describe_tilt((np.radians(1), np.radians(2), 0), CHART)
    assert text.startswith("2.24°") and "left side" in text and "the bottom by 1.00°" in text
