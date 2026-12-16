"""ROI scoring of focusfield.objectives on hand-made edge rows with a known focus."""
from copy import deepcopy
import json
import math
import random

import numpy as np
import pytest

from focusfield.config import Recipe
from focusfield.objectives import CRITERIA, DEFAULT_OBJECTIVE, focus_objectives
from focusfield.result import focus_result, next_step

SIZE = (400, 300)               # frame: the circle has its centre at (200, 150) and radius 150
SETTINGS = dict(camera=dict(roi_centre=[0.5, 0.5], roi_radius=0.5))
FULL = dict(min_regions=3, min_quadrants=2, min_regions_for_p10=3, min_peak_mtf=0.05, min_peak_span=0.02,
            max_sweep_difference_mm=0.1, plateau_tolerance_mtf=0.001, min_trend_edges=8)


def chart(n=9):
    return dict(visible_field=dict(left=0, top=0, width=30, height=30), slanted_squares=[
        dict(row=i // 3, col=i % 3, center_mm=[5 + 10*(i % 3), 5 + 10*(i // 3)], side_mm=3) for i in range(n)])


def recipe(**changes):
    return Recipe(**{**dict(wd_start_mm=19.5, wd_end_mm=20.5, step_mm=0.1, frames_per_position=2), **changes})


def make(recipe, sharpness, *, n=9, width=None):
    """(rows, frames); `sharpness(region index, wd, sweep)` is the MTF50 of all its edges."""
    rows, frames = [], []
    for sweep, wd, _ in recipe.schedule(type("F", (), dict(z_for_wd=staticmethod(lambda wd: wd)))):
        for _ in range(recipe.frames_per_position):
            image = len(frames) + 1
            frames.append(dict(image_id=image, repetition=sweep, wd_mm=wd, commanded_wd_mm=wd, valid=True, reason=""))
            for i in range(n):
                for edge, dx, dy in (("top", 0, -9), ("bottom", 0, 9), ("left", -9, 0), ("right", 9, 0)):
                    rows.append(dict(image_id=image, repetition=sweep, wd_mm=wd, commanded_wd_mm=wd, region=f"r{i//3}_c{i%3}",
                                     edge=edge, valid=True, reason="", mtf50_cpp=float(sharpness(i, wd, sweep)),
                                     x_px=120 + 80*(i % 3) + dx, y_px=70 + 80*(i // 3) + dy,
                                     edge_width_px=float(width(i, wd) if width else 5 + 30*abs(wd - 20))))
    return rows, frames


def peak(centre, height=0.5):
    return lambda i, wd, sweep: height - 0.4*(wd - centre)**2


def run(rows, frames, rec, *, settings=SETTINGS, layout=None, **kw):
    section = focus_objectives(rows, frames, rec, layout or chart(), settings, frame_size=SIZE, **kw)
    json.dumps(section, allow_nan=False)
    return section


def curve(section, name=DEFAULT_OBJECTIVE, sweep=0):
    return section["curves"][sweep][name]


def test_a_known_common_peak_is_found_but_never_recommended_without_calibrated_limits():
    rec = recipe()
    rows, frames = make(rec, peak(20.12))
    section = run(rows, frames, rec)
    assert all(v is None for v in CRITERIA.values()) and section["recommendations_enabled"] is False
    for entry in section["objectives"].values():
        found = entry["candidate"]
        assert found["sampled_max_wd_mm"] == pytest.approx(20.1)
        assert all(s["fit"]["best_wd_mm"] == pytest.approx(20.12, abs=1e-6) for s in found["per_sweep"])
        assert entry["decision"]["recommended_wd_mm"] is None
        assert entry["decision"]["outcome"] == "provisional"
        assert any("switched off" in r for r in entry["decision"]["reasons"])


def test_with_every_limit_set_the_sample_at_the_peak_is_recommended_unless_a_run_check_fails():
    rec = recipe()
    rows, frames = make(rec, peak(20.12))
    good = run(rows, frames, rec, criteria=FULL)["objectives"]["roi_mean"]["decision"]
    assert good["outcome"] == "recommended" and good["recommended_wd_mm"] == pytest.approx(20.1) and not good["reasons"]
    for missing in FULL:
        partly = run(rows, frames, rec, criteria={**FULL, missing: None})
        assert all(o["decision"]["recommended_wd_mm"] is None for o in partly["objectives"].values()), missing
    failed = run(rows, frames, rec, criteria=FULL, context=[("field_qa", "Full-field QA passed", False, "No.")])
    assert failed["objectives"]["roi_mean"]["decision"]["recommended_wd_mm"] is None
    assert failed["objectives"]["roi_mean"]["decision"]["outcome"] == "provisional"


def test_center_mean_and_p10_prefer_different_distances_and_balanced_is_half_and_half():
    rec = recipe()
    def field(i, wd, sweep):        # center sharp at 19.8; one weak region at 20.3; the rest at 20.0
        return 0.5 - 0.4*(wd - 19.8)**2 if i == 4 else 0.2 - 0.4*(wd - 20.3)**2 if i in (0, 1) else 0.5 - 0.4*(wd - 20.0)**2
    rows, frames = make(rec, field)
    section = run(rows, frames, rec)
    best = {k: v["candidate"]["sampled_max_wd_mm"] for k, v in section["objectives"].items()}
    assert best["center"] == pytest.approx(19.8) and best["roi_p10"] == pytest.approx(20.3)
    assert best["roi_mean"] == pytest.approx(20.0)
    k = section["curves"][0]["commanded_wd_mm"].index(20.0)
    values = [field(i, 20.0, 0) for i in range(9)]
    low = sorted(values)
    p10 = low[0] + 0.8*(low[1] - low[0])        # rank 0.1 * (9 - 1) = 0.8
    assert curve(section, "roi_p10")[k] == pytest.approx(p10)
    assert curve(section)[k] == pytest.approx(sum(values) / 9)
    assert curve(section, "balanced")[k] == pytest.approx(0.5*sum(values)/9 + 0.5*p10)
    assert curve(section, "spread")[k] == pytest.approx(curve(section, "p90")[k] - p10)


def test_order_direction_and_duplicate_frames_do_not_change_the_scores():
    rec = recipe()
    noise = random.Random(1)
    table = {}
    field = lambda i, wd, sweep: table.setdefault((i, wd, sweep), 0.5 - 0.4*(wd-20)**2 + noise.uniform(-.02, .02))
    rows, frames = make(rec, field)
    expected = run(rows, frames, rec)["curves"]
    shuffled = rows[:]
    noise.shuffle(shuffled)
    for a, b in zip(expected, run(shuffled, frames, rec)["curves"]):
        assert b["roi_mean"] == pytest.approx(a["roi_mean"])
    reverse = recipe(reverse_alternate=True)
    turned = run(*make(reverse, field), reverse)["curves"]
    assert turned[1]["direction"] == "reverse" and turned[1]["commanded_wd_mm"] == expected[1]["commanded_wd_mm"]
    doubled = run(*make(recipe(frames_per_position=4), field), recipe(frames_per_position=4))["curves"]
    for name in ("roi_mean", "roi_p10", "balanced", "center"):
        for a, b, c in zip(expected, turned, doubled):
            assert b[name] == pytest.approx(a[name]) and c[name] == pytest.approx(a[name])


def test_a_weak_region_missing_at_one_distance_cannot_improve_that_distance():
    rec = recipe()
    rows, frames = make(rec, lambda i, wd, s: 0.1 if i == 0 else 0.5 - 0.4*(wd - 20)**2)
    for r in rows:
        if r["region"] == "r0_c0" and r["commanded_wd_mm"] == 19.7 and r["repetition"] == 0:
            r.update(valid=False, reason="Low edge contrast", mtf50_cpp=None)
    section = run(rows, frames, rec)
    assert "r0_c0" not in section["regions"] and section["counts"]["regions"] == 8
    assert curve(section)[section["curves"][0]["commanded_wd_mm"].index(19.7)] == pytest.approx(0.5 - 0.4*0.09)
    assert section["objectives"]["roi_mean"]["candidate"]["sampled_max_wd_mm"] == pytest.approx(20)
    assert {e["reason"] for e in section["edges"] if e["region"] == "r0_c0"} == {"valid in 42 of 44 expected frames"}


def test_the_circle_decides_per_edge_and_an_edge_that_crosses_it_is_out():
    rec = recipe()
    rows, frames = make(rec, peak(20))
    offset = dict(camera=dict(roi_centre=[0.3, 0.5], roi_radius=0.28))      # (120, 150), radius 84
    section = run(rows, frames, rec, settings=offset)
    assert section["roi"]["centre_px"] == [120, 150] and section["roi"]["radius_px"] == pytest.approx(84)
    assert section["regions"] == ["r0_c0", "r1_c0", "r1_c1", "r2_c0"]
    used = {(e["region"], e["edge"]) for e in section["edges"] if e["used"]}
    for r in rows[:36]:
        if math.hypot(r["x_px"] + .5 - 120, r["y_px"] + .5 - 150) > 84:
            assert (r["region"], r["edge"]) not in used
    assert section["center"] == dict(region="r1_c1", inside_circle=False)      # its right edge lies outside
    assert section["objectives"]["center"]["available"]                        # scored anyway, and said so
    for r in rows:                                                            # one distance: the square moves out
        if r["region"] == "r1_c0" and r["commanded_wd_mm"] == 19.5:
            r["x_px"] = 300
    assert "r1_c0" not in run(rows, frames, rec, settings=offset)["regions"]


def test_both_orientations_weigh_the_same_and_one_alone_is_not_enough():
    rec = recipe()
    rows, frames = make(rec, peak(20))
    for r in rows:
        if r["region"] == "r0_c1":
            r["mtf50_cpp"] = 0.4 if r["edge"] in ("top", "bottom") else 0.2
            if r["edge"] == "bottom":
                r["valid"] = False
        if r["region"] == "r2_c2" and r["edge"] in ("left", "right"):
            r["valid"] = False
        if r["region"] == "r2_c0":
            r["x_px"] = None
    section = run(rows, frames, rec)
    assert "r0_c1" in section["regions"] and not {"r2_c2", "r2_c0"} & set(section["regions"])
    k = section["curves"][0]["commanded_wd_mm"].index(20.0)
    assert curve(section)[k] == pytest.approx((0.3 + 6*0.5) / 7)
    reasons = {c["reason"]: c["count"] for c in section["counts"]["excluded_edges"]}
    assert reasons == {"too few valid photos at one or more distances": 3, "region without a usable edge in both orientations": 2,
                       "never located in a photo": 4}


@pytest.mark.parametrize("settings", [None, {}, dict(camera={}), dict(camera=dict(roi_centre=[0.5, 7], roi_radius=0.5)),
                                      dict(camera=dict(roi_centre=[0.5, 0.5], roi_radius=0)),
                                      dict(camera=dict(roi_centre="middle", roi_radius=0.5))])
def test_without_a_saved_circle_the_roi_scores_are_unavailable_and_center_stays(settings):
    rec = recipe()
    section = run(*make(rec, peak(20)), rec, settings=settings, criteria=FULL)
    assert section["roi"] is None and section["roi_problem"]
    for name in ("roi_mean", "roi_p10", "balanced"):
        assert not section["objectives"][name]["available"]
        assert section["objectives"][name]["decision"]["headline"] == "No reliable optimum"
    assert section["objectives"]["center"]["available"] and "roi_mean" not in section["curves"][0]


def noisy(i, wd, sweep, _r=random.Random(3)):
    return 0.025 + _r.uniform(-.004, .004)


@pytest.mark.parametrize("field, failed", [
    (noisy, "peak"),
    (lambda i, wd, s: 0.4, "peak"),                                     # flat
    (lambda i, wd, s: 0.2 + 0.1*(wd - 19.5), "peak"),                   # highest at the end
    (lambda i, wd, s: 0.5 - 0.4*(wd - (19.8 if s else 20.2))**2, "sample"),     # sweeps contradict each other
])
def test_unsupported_maxima_are_no_optimum_even_with_calibrated_limits(field, failed):
    rec = recipe()
    entry = run(*make(rec, field), rec, criteria=FULL)["objectives"]["roi_mean"]
    assert entry["decision"]["outcome"] == "no_reliable_optimum" and entry["decision"]["recommended_wd_mm"] is None
    assert failed in {c["id"] for c in entry["checks"] if c["result"] == "fail"}


def test_one_sweep_contradicting_edge_widths_and_a_plateau_are_no_optimum():
    one = recipe(repetitions=1)
    entry = run(*make(one, peak(20)), one, criteria=FULL)["objectives"]["roi_mean"]
    assert {c["id"] for c in entry["checks"] if c["result"] == "fail"} == {"repeats"}
    rec = recipe()
    section = run(*make(rec, peak(20), width=lambda i, wd: 5 + 10*(wd - 19)), rec, criteria=FULL)
    assert section["edge_width_votes"]["roi"] == dict(edges=36, closer=36, farther=0, inside=0)
    entry = section["objectives"]["roi_mean"]
    assert {c["id"] for c in entry["checks"] if c["result"] == "fail"} == {"edge_width"}
    entry = run(*make(rec, peak(20.05)), rec, criteria=FULL)["objectives"]["roi_mean"]
    assert entry["candidate"]["per_sweep"][0]["fit"]["valid"]
    loose = run(*make(rec, peak(20)), rec, criteria={**FULL, "plateau_tolerance_mtf": 0.05})["objectives"]["roi_mean"]
    assert {c["id"] for c in loose["checks"] if c["result"] == "fail"} == {"plateau"}


def test_a_partial_run_is_scored_on_what_was_completed_and_names_the_rest():
    rec = recipe()
    rows, frames = make(rec, peak(20))
    last = frames[-6]["image_id"]                # the second sweep misses its last positions
    frames = [f for f in frames if f["image_id"] < last]
    rows = [r for r in rows if r["image_id"] < last]
    section = run(rows, frames, rec, criteria=FULL)
    assert section["compared_sweeps"] == [1] and section["missing_positions"][0]["sweep"] == 2
    assert section["missing_positions"][0]["wd_mm"] == pytest.approx([20.3, 20.4, 20.5], abs=1e-9)
    assert section["objectives"]["roi_mean"]["decision"]["outcome"] == "no_reliable_optimum"
    empty = run([], [], rec)
    assert not empty["curves"] and not any(o["available"] for o in empty["objectives"].values())


def test_partial_position_cannot_supply_a_fifth_distance_for_an_edge_width_vote():
    rec = recipe(repetitions=1)
    rows, frames = make(rec, peak(20), width=lambda i, wd: 5 + 2*(wd - 20))
    # Two frames per position. Four complete positions and one extra frame.
    frames = frames[:9]
    rows = [r for r in rows if r["image_id"] <= frames[-1]["image_id"]]
    section = run(rows, frames, rec)
    assert len(section["curves"][0]["commanded_wd_mm"]) == 4
    for vote in section["edge_width_votes"].values():
        assert vote["edges"] > 0
        assert vote["closer"] == vote["farther"] == vote["inside"] == 0


def test_zero_valid_edges_like_the_overexposed_run_gives_reasons_and_no_numbers():
    """Synthetic stand-in for run 20261215T124800_a6cb7919f8 (deleted): clipped edges, some frames unregistered."""
    rec = recipe()
    rows, frames = make(rec, peak(20))
    for f in frames[:3]:
        f.update(valid=False, reason="Missing markers")
    rows = [dict(r, valid=False, reason="Clipped edge ROI", mtf50_cpp=None, edge_width_px=None)
            for r in rows if r["image_id"] > 3]
    section = run(rows, frames, rec, criteria=FULL)
    assert section["counts"]["edges"] == 0 and section["counts"]["regions"] == 0
    for entry in section["objectives"].values():
        assert not entry["available"] and entry["candidate"] is None and entry["decision"]["recommended_wd_mm"] is None
        assert entry["decision"]["reasons"]


def test_inputs_are_left_alone():
    rec = recipe()
    rows, frames = make(rec, peak(20))
    before = deepcopy((rows, frames))
    run(rows, frames, rec)
    assert (rows, frames) == before
    assert np.isfinite(curve(run(rows, frames, rec))).all()


def test_a_rejected_photo_costs_only_itself_but_a_distance_without_half_its_photos_still_counts_out():
    rec = recipe(frames_per_position=3)
    rows, frames = make(rec, peak(20.12))
    frames[16].update(valid=False, reason="Reprojection error")             # one whole photo
    left = [r for r in rows if r["image_id"] != 17]
    section = run(left, frames, rec)
    assert section["counts"]["regions"] == 9
    assert curve(section) == pytest.approx(curve(run(rows, frames, rec)))
    lost = [r for r in rows if r["image_id"] not in (17, 18)]               # two of the three at that distance
    assert run(lost, frames, rec)["counts"]["regions"] == 0


def test_the_result_names_the_peak_the_good_range_and_the_share_at_nominal():
    rec = recipe()
    section = run(*make(rec, peak(20.12)), rec)
    found = focus_result(section, rec, 2.0)
    assert found["state"] == "found" and found["headline"] == "Sharpest at 20.1 mm"
    assert found["sharpest_wd_mm"] == pytest.approx(20.12, abs=1e-6) and found["center_wd_mm"] == pytest.approx(20.12, abs=1e-6)
    assert found["sweep_difference_mm"] == pytest.approx(0, abs=1e-6) and found["wd_uncertainty_mm"] == 2
    assert found["good_range_mm"] == pytest.approx([19.9, 20.3]) and not found["good_range_open"]
    assert found["nominal_part_of_best"] == pytest.approx((0.5 - 0.4*0.12**2) / (0.5 - 0.4*0.02**2))
    assert next_step(found, None) == "Repeat this scan to confirm."


@pytest.mark.parametrize("field, state, direction", [
    (peak(19), "not_reached", "closer"), (peak(21), "not_reached", "farther"), (lambda i, wd, s: 0.4 - 0.001*abs(wd - 20), "unclear", None),
    (lambda i, wd, s: 0.5 - 0.4*(wd - (19.8 if s else 20.2))**2, "unclear", None),
])
def test_a_sweep_without_focus_gives_no_distance(field, state, direction):
    rec = recipe()
    result = focus_result(run(*make(rec, field), rec), rec, 2.0)
    assert (result["state"], result["direction"], result["sharpest_wd_mm"]) == (state, direction, None)
    advice = dict(direction="closer", message="", suggested_recipe=dict(wd_start_mm=14, wd_end_mm=20.5, step_mm=.25))
    assert next_step(result, advice) == "Scan 14–20.5 mm, step 0.25 mm."


def test_without_scored_regions_there_is_no_result_but_a_reason():
    rec = recipe()
    result = focus_result(run([], [], rec), rec, 2.0)
    assert result["state"] == "unavailable" and result["reason"]
