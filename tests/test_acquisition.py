"""pathprogrammer/acquisition.py: one acquisition record per photo, valid only when the force before
and after the capture is fresh, the capture was quick and the force did not change too much."""
import json

import pytest

from pathprogrammer import acquisition as acq
from pathprogrammer.acquisition import Limits, Sample

LIM = Limits(max_force_gap_s=0.5, max_capture_s=3.0, force_tolerance_g=5.0)


def build(before, after, requested=10.0, completed=10.4, **kw):
    return acq.record(source="test", requested=requested, completed=completed, completed_event="frame_received",
                      limits=LIM, force_before=before, force_after=after, force_basis="synthetic", **kw)


def test_valid_label_is_the_mean_of_before_and_after_and_strict_json():
    r = build(Sample(100.0, 9.9), Sample(102.0, 10.5), move_ended=9.0, move_ended_basis="test",
              settle_configured_s=0.5, z_commanded=50.0, z_reported=50.01, z_reported_source="M114",
              contact_z=50.3, contact_z_source="creep")
    assert r["valid"] is True and r["invalid_reason"] is None and r["label_force_g"] == pytest.approx(101.0)
    assert r["schema_version"] == acq.SCHEMA_VERSION and r["schema"] == acq.SCHEMA
    assert r["capture_s"] == pytest.approx(0.4) and r["settle_s_min"] == pytest.approx(1.0)
    assert r["force"]["before"]["gap_s"] == pytest.approx(0.1) and r["force"]["after"]["gap_s"] == pytest.approx(0.1)
    assert r["force"]["change_g"] == pytest.approx(2.0)
    assert r["z"] == {"commanded": 50.0, "reported": 50.01, "reported_source": "M114", "contact_z": 50.3,
                      "contact_z_source": "creep"}
    assert r["exposure"]["bounds_verified"] is False                   # never claimed as hardware timing
    assert "constant-force" in r["force"]["mode"]                     # stop-at-target, not regulated
    json.dumps(r, allow_nan=False)


@pytest.mark.parametrize("before, after, completed, reason", [
    (Sample(300.0, 9.9), Sample(280.0, 10.5), 10.4, "force changed 20.00 g"),           # relaxation
    (Sample(300.0, 8.0), Sample(300.0, 10.5), 10.4, "force before the capture is 2.000 s old"),
    (None, Sample(300.0, 10.5), 10.4, "no force sample before the capture"),
    (Sample(300.0, 9.9), None, 10.4, "no force sample after the capture"),
    (Sample(300.0, 9.9), Sample(300.0, 11.5), 10.4, "came 1.100 s later"),
    (Sample(300.0, 9.9), Sample(300.0, 10.2), 10.4, "sampled before the capture completed"),
    (Sample(300.0, 9.9), Sample(300.0, 14.1), 14.0, "capture took 4.000 s"),
    (Sample(300.0, 9.9), Sample(300.0, 10.5), None, "capture completion time unknown"),
])
def test_every_problem_gives_an_explicit_invalid_reason_and_no_label(before, after, completed, reason):
    r = build(before, after, completed=completed)
    assert r["valid"] is False and reason in r["invalid_reason"] and r["label_force_g"] is None
    json.dumps(r, allow_nan=False)


def test_extra_reasons_make_it_invalid():
    r = build(Sample(1.0, 9.9), Sample(1.0, 10.5), extra_reasons=["live force stale"])
    assert not r["valid"] and r["invalid_reason"] == "live force stale"


def test_samples_are_associated_with_the_capture_window():
    """A force that changes over time: before = the newest sample up to the request, after = the first
    one from completion on, the window = what lies between."""
    samples = [Sample(100.0 - 10 * t, t) for t in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6)]
    b, a = acq.before(samples, 0.15), acq.after(samples, 0.45)
    assert (b.t, a.t) == (0.1, 0.5) and (b.g, a.g) == (99.0, 95.0)
    w = acq.window(samples, 0.15, 0.45, "test")
    assert w["n"] == 3 and w["min_g"] == 96.0 and w["max_g"] == 98.0
    assert acq.window(samples, 2.0, 3.0, "test") is None


def test_sample_time_is_only_believed_when_plausible():
    assert acq.sample_time(100.0, 99.9) == (99.9, "sample")
    assert acq.sample_time(100.0, 100.5) == (100.0, "received")        # in the future: another clock
    assert acq.sample_time(100.0, 10.0) == (100.0, "received")         # far too old: another clock
    assert acq.sample_time(100.0, None) == (100.0, "received")


def test_limits_come_from_the_settings():
    import machine_settings
    s = machine_settings.load()
    lim = Limits.from_forces(s.forces)
    assert lim == Limits(s.forces.label_max_force_gap_s, s.forces.label_max_capture_s,
                         s.forces.label_force_tolerance_g)


def test_the_acquisition_clock_is_fine_grained():
    """time.monotonic() ticks every ~15.6 ms on Windows with Python 3.12: a force sample just before
    a capture then got the capture's own time and counted as 'after' it. The acquisition clock must
    resolve well below a millisecond on every platform."""
    import time as _time
    t0 = acq.now()
    steps = []
    while len(steps) < 20 and acq.now() - t0 < 1.0:
        a = acq.now()
        b = acq.now()
        while b == a:
            b = acq.now()
        steps.append(b - a)
    assert min(steps) < 0.001
    assert _time.get_clock_info("perf_counter").monotonic
