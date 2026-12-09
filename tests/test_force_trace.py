"""Every load cell sample around each measured part ends up in procedure.json (points[].force_trace):
from 1 s before the approach to the part until 1 s after its last touch. The software does not judge
the photos' force labels; the research group decides from these traces (2026-12-09)."""
import json

import pytest

from pathprogrammer import acquisition
from strain_gauge import StrainGauge

from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_procedure import do_steps, reach_and_touch, run, save_photo, start, wait   # noqa: F401


def stream(w, *rows, tare=99.0):
    """One calibrator force message carrying these [t, g, raw] samples."""
    msg(w, "force", g=rows[-1][1], t=acquisition.now(), samples=[list(r) for r in rows], scale=0.9, tare=tare)


def test_each_part_gets_its_whole_force_trace(run, qtbot):
    w = run
    start(w, steps=1)
    wait(qtbot, lambda: len(w.server.gotos) == 1)
    t = acquisition.now()
    stream(w, (t - 3.0, 0.1, 100.0))                        # long before the approach: not in the trace
    msg(w, "goto_done", label="point 1", ok=True, message="")   # the approach (creep) starts now
    t0 = acquisition.now()
    stream(w, (t0 - 0.5, 0.2, 100.1), (t0 + 0.01, 0.3, 100.2), tare=100.0)
    wait(qtbot, lambda: len(w.server.creeps) == 1)
    msg(w, "touch_done", ok=False, status="no_contact", message="No contact within 15 mm")
    t1 = acquisition.now()
    stream(w, (t1 + 0.5, 0.4, 100.3), (t1 + 5.0, 0.5, 100.4), tare=100.0)  # 1 s after the end: in; 5 s: out
    wait(qtbot, lambda: "force_trace" in w._proc["points"][0])
    folder = w._shots[0].parent if w._shots else None
    trace = w._proc["points"][0]["force_trace"]
    assert trace["columns"] == ["t_mono_s", "force_g", "raw"]
    assert [row[1] for row in trace["samples"]] == [0.2, 0.3, 0.4] and trace["n"] == 3
    assert trace["from_mono_s"] == pytest.approx(t0 - 1.0, abs=0.05)
    assert trace["scale_g_per_unit"] == 0.9
    assert [z for _t, z in trace["tare_raw"]] == [99.0, 100.0]     # the tare in force and its change
    assert "run ended" not in trace["window"]

    # point 2 measured; the run ends right after it: its trace holds what had arrived
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    t2 = acquisition.now()
    stream(w, (t2, 8.3, 110.0))
    save_photo(w, qtbot, 1)
    do_steps(w, qtbot, 1, first_photo=1)
    folder = w._shots[0].parent
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    text = (folder / "procedure.json").read_text()
    data = json.loads(text)
    assert [r[1] for r in data["points"][0]["force_trace"]["samples"]] == [0.2, 0.3, 0.4]
    second = data["points"][1]["force_trace"]
    assert 8.3 in [r[1] for r in second["samples"]] and second["n"] == len(second["samples"])
    assert '"samples": [[' in text                       # compact: one line per trace, not one per number
    for photo in data["photos"]:                          # no verdict on the labels any more
        assert "label_valid" not in photo and "valid" not in photo["acquisition"]
    assert "labels_invalid" not in data and "samples_valid" not in data


def test_the_gauge_hands_out_every_sample_once():
    g = StrainGauge()
    for raw in (100, 101, 102):
        g._parse(f"loadcell r={raw}i,o=0i,s=0.5")
    got = g.since(0)
    assert [n for n, _t, _v in got] == [1, 2, 3] and [v for *_x, v in got] == [50.0, 50.5, 51.0]
    assert got[0][1] <= got[1][1] <= got[2][1]
    assert g.since(2) == got[2:] and g.since(3) == []
