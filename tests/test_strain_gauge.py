import threading
import time
from types import SimpleNamespace

import pytest

from strain_gauge import StrainGauge


def feed(gauge, value, n, delay=0.0005):
    for _ in range(n):
        gauge.samples.append(value)
        gauge._count += 1
        time.sleep(delay)


def test_tare_fresh_ignores_samples_from_before_the_call():
    g = StrainGauge()
    feed(g, 1000.0, 300, delay=0)            # load while the head was moving
    done = threading.Event()

    def stream():                             # keeps streaming like the UDP thread, so a slow
        while not done.is_set():              # start of tare_fresh can't leave it short of samples
            feed(g, 10.0, 1, delay=0)
            time.sleep(0)                     # yield, without a timer that can be stretched

    t = threading.Thread(target=stream)
    t.start()
    try:
        assert g.tare_fresh(300, timeout=5)
    finally:
        done.set()
        t.join()
    assert abs(g.offset - 10.0) < 1e-9


def test_tare_fresh_times_out_without_data():
    g = StrainGauge()
    feed(g, 5.0, 300, delay=0)
    assert not g.tare_fresh(300, timeout=0.1)


def test_firmware_offset_change_does_not_shift_force():
    """The printer re-zeroes its own offset (o=) on homing; the tared force must not jump."""
    g = StrainGauge()
    for _ in range(300):
        g._parse("loadcell r=303000i,o=302600i,s=0.0192 1")
    assert g.tare()
    for _ in range(300):
        g._parse("loadcell r=303000i,o=303000i,s=0.0192 2")
    assert abs(g.force_g()) < 1e-9


def test_age_and_telemetry_state(monkeypatch):
    import strain_gauge as sg
    now = [100.0]
    monkeypatch.setattr(sg, "time", SimpleNamespace(monotonic=lambda: now[0], perf_counter=lambda: now[0], sleep=time.sleep))
    g = StrainGauge()
    assert g.age_s() is None and g.telemetry(0.25) == sg.MISSING
    assert "No load cell data" in g.telemetry_problem(0.25)
    for _ in range(300):
        g._parse("loadcell r=303000i,o=302600i,s=0.0192 1")
    assert g.age_s() == 0.0 and g.telemetry(0.25) == sg.FRESH and g.telemetry_problem(0.25) is None
    assert g.tare()
    now[0] += 0.2
    assert g.age_s() == pytest.approx(0.2) and g.telemetry(0.25) == sg.FRESH
    now[0] += 0.3                                 # no new UDP data for 0.5 s
    assert g.telemetry(0.25) == sg.STALE
    assert "0.50 s old" in g.telemetry_problem(0.25)
    assert g.force_g() is not None                # the old buffer still gives a plausible value
    g._parse("loadcell r=303000i,o=302600i,s=0.0192 2")
    assert g.telemetry(0.25) == sg.FRESH          # a new sample makes it fresh again


def test_position_lines_and_invalid_samples_do_not_refresh(monkeypatch):
    import strain_gauge as sg
    now = [10.0]
    monkeypatch.setattr(sg, "time", SimpleNamespace(monotonic=lambda: now[0], perf_counter=lambda: now[0], sleep=time.sleep))
    g = StrainGauge()
    g._parse("loadcell r=303000i,o=302600i,s=0.0192 1")
    now[0] += 1.0
    g._parse("pos_z v=21.9 1234")                  # metrics still arrive, but no force
    g._parse("loadcell r=303000i,o=302600i,s=1e999 3")   # not a finite number
    assert g.age_s() == pytest.approx(1.0) and g.invalid == 1 and len(g.samples) == 1


def test_position_lines():
    g = StrainGauge()
    g._parse("pos_z v=21.939999 1234")
    assert g.pos["z"] == 21.939999


def test_a_position_that_stopped_updating_is_not_live(monkeypatch):
    """After a print pos_z once stopped coming while the load cell went on: a stale Z must not count."""
    import strain_gauge
    now = [100.0]
    monkeypatch.setattr(strain_gauge.time, "monotonic", lambda: now[0])
    g = StrainGauge()
    assert g.live_pos("z") is None
    g._parse("pos_z v=224.39 1")
    assert g.live_pos("z") == 224.39
    now[0] += strain_gauge.POS_MAX_AGE + 0.5
    assert g.live_pos("z") is None and g.pos["z"] == 224.39


# ---------------- review 2026-12-14: an unusable calibration.json must not pass as grams ----------------

@pytest.mark.parametrize("content, why", [(None, "no valid"), ('{"scale": 0}', "no usable scale"),
                                          ('{"scale": "NaN"}', "no usable scale"), ('{"x": 1}', "no valid"),
                                          ('not json', "no valid")])
def test_an_unusable_scale_file_is_a_problem(tmp_path, content, why):
    import strain_gauge
    path = tmp_path / "calibration.json"
    if content is not None:
        path.write_text(content)
    scale, problem = strain_gauge.read_scale(path)
    assert scale is None and why in problem


def test_reload_scale_keeps_raw_values_marked(tmp_path, monkeypatch):
    import strain_gauge
    monkeypatch.setattr(strain_gauge, "SCALE", strain_gauge.SCALE)
    monkeypatch.setattr(strain_gauge, "SCALE_PROBLEM", strain_gauge.SCALE_PROBLEM)
    assert strain_gauge.reload_scale(tmp_path / "none.json") and strain_gauge.SCALE == 1.0
    (tmp_path / "ok.json").write_text('{"scale": 0.9}')
    assert strain_gauge.reload_scale(tmp_path / "ok.json") is None and strain_gauge.SCALE == 0.9
