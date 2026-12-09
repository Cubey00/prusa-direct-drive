"""pathprogrammer/acquisition.py: one acquisition record per photo with the facts (force before and
after the capture, gaps, change, timing, Z) and no verdict: the research group judges the labels."""
import json

import pytest

from pathprogrammer import acquisition as acq
from pathprogrammer.acquisition import Sample


def build(before, after, requested=10.0, completed=10.4, **kw):
    return acq.record(source="test", requested=requested, completed=completed, completed_event="frame_received",
                      force_before=before, force_after=after, force_basis="synthetic", **kw)


def test_the_record_holds_the_facts_and_is_strict_json():
    r = build(Sample(100.0, 9.9), Sample(102.0, 10.5), move_ended=9.0, move_ended_basis="test",
              settle_configured_s=0.5, z_commanded=50.0, z_reported=50.01, z_reported_source="M114",
              contact_z=50.3, contact_z_source="creep")
    for verdict in ("valid", "invalid_reason", "label_force_g", "limits"):
        assert verdict not in r                                       # no judgement (2026-12-09)
    assert r["schema_version"] == acq.SCHEMA_VERSION and r["schema"] == acq.SCHEMA
    assert r["capture_s"] == pytest.approx(0.4) and r["settle_s_min"] == pytest.approx(1.0)
    assert r["force"]["before"]["gap_s"] == pytest.approx(0.1) and r["force"]["after"]["gap_s"] == pytest.approx(0.1)
    assert r["force"]["change_g"] == pytest.approx(2.0)
    assert r["z"] == {"commanded": 50.0, "reported": 50.01, "reported_source": "M114", "contact_z": 50.3,
                      "contact_z_source": "creep"}
    assert r["exposure"]["bounds_verified"] is False                   # never claimed as hardware timing
    assert "constant-force" in r["force"]["mode"]                     # stop-at-target, not regulated
    json.dumps(r, allow_nan=False)


@pytest.mark.parametrize("before, after, completed", [
    (Sample(300.0, 9.9), Sample(280.0, 10.5), 10.4),           # relaxation
    (Sample(300.0, 8.0), Sample(300.0, 10.5), 10.4),           # an old force before
    (None, Sample(300.0, 10.5), 10.4),
    (Sample(300.0, 9.9), None, 10.4),
    (Sample(300.0, 9.9), Sample(300.0, 14.1), 14.0),           # a slow capture
    (Sample(300.0, 9.9), Sample(300.0, 10.5), None),
])
def test_doubtful_captures_are_recorded_as_they_are(before, after, completed):
    r = build(before, after, completed=completed)
    assert "valid" not in r and "invalid_reason" not in r
    assert (r["force"]["before"] is None) == (before is None) and (r["force"]["after"] is None) == (after is None)
    json.dumps(r, allow_nan=False)


def test_notes_are_kept():
    r = build(Sample(1.0, 9.9), Sample(1.0, 10.5), notes=["live force stale"])
    assert r["notes"] == ["live force stale"]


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
