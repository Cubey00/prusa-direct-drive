"""How sharpness is spread over the photo against distance (focusfield.field_maps)."""
import json

import numpy as np
import pytest

from focusfield.field_maps import MAX_REFERENCES, correlation, display, field_distribution, references
from tests.test_focusfield_objectives import SIZE, chart, make, recipe


def run(sharpness, rec=None, change=lambda rows, frames: None):
    rec = rec or recipe()
    rows, frames = make(rec, lambda *a: 0.3)
    for r in rows:
        i = 3*int(r["region"][1]) + int(r["region"][4])
        r["mtf50_cpp"] = float(sharpness(i, r["commanded_wd_mm"], r["repetition"]))
    change(rows, frames)
    section = field_distribution(rows, frames, rec, chart(), SIZE)
    json.dumps([section, display(section)], allow_nan=False)
    return section, display(section)


def test_brightening_the_whole_field_changes_the_level_but_not_the_pattern():
    section, shown = run(lambda i, wd, s: (1 + i) * 0.01 * (wd - 18))
    sweep, draw = section["sweeps"][0], shown["sweeps"][0]
    assert section["commanded_wd_mm"][section["default_reference"]] == 20
    assert sweep["correlation"][0] == pytest.approx([1]*11)
    expected = np.std(np.arange(1, 10)) / 5
    assert sweep["relative_sd"] == pytest.approx([expected]*11)
    assert sweep["field_mean_cpp"] == pytest.approx([0.05*(wd - 18) for wd in section["commanded_wd_mm"]])
    for line in draw["relative"]:
        assert line == pytest.approx([(1 + i)/5 for i in range(9)])
    at20 = section["default_reference"]
    assert draw["difference"][section["references"].index(at20)][0] == pytest.approx([(1 + i)*0.01*-0.5 for i in range(9)])
    assert shown["scales"]["mtf50"] == pytest.approx([0.015, 0.225])


def test_a_tilt_moves_the_sharpest_region_and_turns_the_pattern_around():
    """Left column in focus at 19.5 mm, right column at 20.5 mm."""
    section, _ = run(lambda i, wd, s: 0.2 - 0.1*abs(wd - (19.5 + 0.5*(i % 3))) - 0.001*(i // 3))
    sweep = section["sweeps"][0]
    assert [sweep["sharpest"][k]["region"] for k in (0, 5, 10)] == ["r0_c0", "r0_c1", "r0_c2"]
    first = sweep["sharpest"][0]
    assert (first["x_px"], first["y_px"]) == (120, 70) and (first["dx_px"], first["dy_px"]) == (-80, -80)
    assert sweep["correlation"][0][10] < -0.9 and sweep["correlation"][0][0] == pytest.approx(1)


def test_missing_rejected_and_partly_measured_regions_stay_apart_and_out_of_the_statistics():
    def change(rows, frames):
        for r in list(rows):
            early = r["commanded_wd_mm"] == 19.5
            if r["region"] == "r0_c0" and early:
                rows.remove(r)                                      # never looked at
            elif r["region"] == "r0_c1" and early and r["edge"] in ("left", "right"):
                r.update(valid=False, reason="Low edge contrast", mtf50_cpp=None)
            elif r["region"] == "r0_c2" and early and r["edge"] == "top":
                r.update(valid=False, reason="Low edge contrast", mtf50_cpp=None)
            elif r["region"] == "r0_c2" and r["edge"] == "top":
                r["mtf50_cpp"] = 9.0        # an edge missing at one distance may not change the others
    section, shown = run(lambda i, wd, s: (1 + i)*0.01, change=change)
    sweep = section["sweeps"][0]
    assert sweep["state"][0][:4] == ["missing", "invalid", "steady", "steady"]
    assert sweep["state"][1][:3] == ["partial", "partial", "steady"]
    assert sweep["mtf50_cpp"][0][:2] == [None, None] and sweep["mtf50_cpp"][1][2] == pytest.approx(0.03)
    assert sweep["steady_regions"] == [f"r{i//3}_c{i%3}" for i in range(2, 9)]
    assert sweep["field_mean_cpp"] == pytest.approx([0.06]*11)
    draw = shown["sweeps"][0]
    assert draw["relative"][1][0] == pytest.approx(0.01/0.06)       # shown, though not part of the average
    assert all(line[0] is None for line in draw["difference"][3])   # but never compared between distances


def test_missing_required_edge_cannot_be_replaced_in_a_partial_compensated_region():
    rec = recipe(repetitions=1)
    rows, frames = make(rec, lambda *a: 0.3)
    for r in rows:
        r["mtf50_cpp"] = 0.3 if r["edge"] == "bottom" else 0.1
        if r["edge"] == "top" and r["commanded_wd_mm"] == rec.wd_start_mm:
            r["valid"] = False
    selected = {0: {"r0_c0": ["top", "left"]}}
    sweep = field_distribution(rows, frames, rec, chart(), SIZE, steady_in=selected)["sweeps"][0]
    assert sweep["mtf50_cpp"][0][0] is None
    assert sweep["mtf50_cpp"][1][0] == pytest.approx(0.1)
    assert sweep["state"][1][0] == "partial" and not sweep["steady_regions"]


def test_sweeps_are_compared_and_never_pooled():
    noise = np.random.default_rng(2).uniform(0.01, 0.02, (2, 9))
    section, _ = run(lambda i, wd, s: noise[s][i])
    assert section["sweeps"][0]["mtf50_cpp"][0] == pytest.approx(noise[0])
    assert section["between_sweeps"][0]["sweeps"] == [1, 2]
    assert section["between_sweeps"][0]["correlation"] == pytest.approx([np.corrcoef(noise)[0, 1]]*11)
    one = field_distribution(*make(recipe(repetitions=1), lambda *a: 0.3), recipe(repetitions=1), chart(), SIZE)
    assert one["between_sweeps"] == []


def test_no_pattern_gives_no_numbers():
    assert correlation([1, 2], [1, 2]) is None and correlation([1, 1, 1], [1, 2, 3]) is None
    def reject(rows, frames):
        for r in rows:
            r.update(valid=False, reason="Clipped edge ROI", mtf50_cpp=None)
    section, shown = run(lambda *a: 0.1, change=reject)
    sweep = section["sweeps"][0]
    assert sweep["steady_regions"] == [] and set(sweep["field_mean_cpp"]) == {None} and set(sweep["sharpest"]) == {None}
    assert all(v is None for line in sweep["correlation"] for v in line)
    assert {s for line in sweep["state"] for s in line} == {"invalid"}


def test_a_long_sweep_offers_a_limited_number_of_references_with_nominal():
    assert references(list(range(30)), 3) == list(range(30))
    chosen = references(list(range(501)), 251)
    assert len(chosen) <= MAX_REFERENCES + 1 and {0, 251, 500} <= set(chosen)
