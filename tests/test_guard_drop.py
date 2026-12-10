"""The force guard drops the bed at most [forces] guard_drop_mm, also when the force stays high (drift)."""
import threading
import time

import pytest

import gantry_controls as gc
import machine_settings


class StuckGauge:
    """Load cell that keeps reading 600 g whatever the bed does (drift)."""

    def __init__(self, z=100.0, force=600.0):
        self.pos = {"z": z}
        self.force = force
        self.problem = None          # set from a test: the UDP data stopped (force_g keeps its value)

    def force_g(self, window=16):
        return self.force

    def telemetry_problem(self, max_age_s):
        return self.problem


def fake_link(monkeypatch):
    sent = []
    monkeypatch.setattr(gc, "motionstop", lambda: None)
    monkeypatch.setattr(gc, "_send", lambda cmd, *a, **k: sent.append(cmd))
    monkeypatch.setattr(gc, "_send_nowait", lambda cmd: sent.append(cmd))
    monkeypatch.setattr(gc, "halt_move", lambda: sent.append("M410"))
    monkeypatch.setattr(gc, "DROP_FEED", 60000)      # the timeout ends the wait quickly
    return sent


def test_drop_is_relative_and_capped(monkeypatch):
    sent = fake_link(monkeypatch)
    assert gc.emergency_drop(StuckGauge(z=100.0), max_drop=30.0) == 30.0
    assert sent == ["G91", "G1 Z30.00 F60000", "M410", "G90"]


def test_drop_never_past_the_bottom(monkeypatch):
    sent = fake_link(monkeypatch)
    assert gc.emergency_drop(StuckGauge(z=gc.Z_MAX - 10), max_drop=30.0) == 10.0
    assert "G1 Z10.00 F60000" in sent


def test_stuck_force_drops_only_once(monkeypatch):
    sent = fake_link(monkeypatch)
    gauge = StuckGauge(z=100.0)

    def move(cmd):                     # the bed really gets there: the drop ends, the guard loops on
        sent.append(cmd)
        gauge.pos["z"] += float(cmd.split()[1][1:])
    monkeypatch.setattr(gc, "_send_nowait", move)
    stop = gc.force_guard(gauge, trip_g=500, release_g=50, max_drop=30.0)
    time.sleep(0.5)
    stop.set()
    time.sleep(0.05)
    assert sum(c.startswith("G1 Z") for c in sent) == 1 and gauge.pos["z"] == 130.0


class SwitchGauge(StuckGauge):
    """Force set from the test: high, low, high again (a hand on the sensor, drift)."""


def test_no_second_drop_without_a_new_move(monkeypatch):
    sent = fake_link(monkeypatch)
    gauge = SwitchGauge(z=100.0, force=600.0)

    def move(cmd):
        sent.append(cmd)
        if cmd.startswith("G1 Z"):
            gauge.pos["z"] += float(cmd.split()[1][1:])
    monkeypatch.setattr(gc, "_send_nowait", move)
    drops = lambda: sum(c.startswith("G1 Z") for c in sent)
    stop = gc.force_guard(gauge, trip_g=500, release_g=50, max_drop=30.0)
    try:
        time.sleep(0.3)
        assert drops() == 1
        for f in (20.0, 600.0, 20.0, 600.0):          # comes and goes, nothing moved: no more drops
            gauge.force = f
            time.sleep(0.15)
        assert drops() == 1 and gauge.pos["z"] == 130.0
        gauge.force = 20.0
        time.sleep(0.1)
        gc._count_move("G1 X10")                       # a new move by the user or the software
        time.sleep(0.1)
        gauge.force = 600.0
        time.sleep(0.3)
        assert drops() == 2                            # pressing after a move: drops again
    finally:
        stop.set()
        time.sleep(0.05)


def test_lost_telemetry_stops_all_motion_once_and_is_reported(monkeypatch):
    sent = fake_link(monkeypatch)
    stops, reports = [], []
    monkeypatch.setattr(gc, "motionstop", lambda: stops.append(1))
    gauge = StuckGauge(z=100.0, force=20.0)
    stop = gc.force_guard(gauge, trip_g=500, release_g=50, max_drop=30.0, on_telemetry=reports.append)
    try:
        time.sleep(0.1)
        assert stops == [] and reports == []
        lost = "Load cell data lost: the last sample is 0.30 s old."
        gauge.problem = lost
        gauge.force = 600.0                            # the stale buffer: must not trip a drop
        time.sleep(0.2)
        assert stops == [1] and reports == [lost]      # once, not on every check
        assert not any(c.startswith("G1") for c in sent)
        gauge.force = 20.0                             # fresh data again (force first: no race)
        gauge.problem = None
        time.sleep(0.1)
        assert reports == [lost, None]
        assert stops == [1]
    finally:
        stop.set()
        time.sleep(0.05)


def test_drop_without_fresh_data_goes_on_to_the_cap(monkeypatch):
    """A stale low force must not end the drop early: without feedback the bed drops the whole cap."""
    sent = fake_link(monkeypatch)
    gauge = StuckGauge(z=100.0, force=0.0)
    gauge.problem = "Load cell data lost"
    moves = []

    def move(cmd):
        sent.append(cmd)
        moves.append(cmd)
        gauge.pos["z"] += float(cmd.split()[1][1:])
    monkeypatch.setattr(gc, "_send_nowait", move)
    assert gc.emergency_drop(gauge, release_g=50.0, max_drop=30.0) == 30.0
    assert moves == ["G1 Z30.00 F60000"] and gauge.pos["z"] == 130.0


def test_a_gauge_that_cannot_tell_its_age_counts_as_lost():
    class Old:
        def force_g(self, n=16):
            return 0.0
    assert gc.telemetry_problem(Old()) is not None
    try:
        gc.require_fresh(Old())
    except gc.TelemetryLost as e:
        assert e.status == "telemetry_lost"
    else:
        raise AssertionError("no TelemetryLost")


def test_during_homing_the_guard_trips_only_above_the_homing_level(monkeypatch):
    """G28 probes the bed with the load cell: the normal trip level (500 here) must not drop the
    bed then, but a really high force (above homing_trip_g, [forces] guard_homing_trip_g 2000) must."""
    sent = fake_link(monkeypatch)
    gauge = SwitchGauge(z=100.0, force=1500.0)

    def move(cmd):
        sent.append(cmd)
        if cmd.startswith("G1 Z"):
            gauge.pos["z"] += float(cmd.split()[1][1:])
    monkeypatch.setattr(gc, "_send_nowait", move)
    drops = lambda: sum(c.startswith("G1 Z") for c in sent)
    gc._homing.set()
    stop = gc.force_guard(gauge, trip_g=500, release_g=50, max_drop=30.0, homing_trip_g=2000.0)
    try:
        time.sleep(0.2)
        assert drops() == 0                            # 1500 g while homing: no drop
        gauge.force = 2100.0
        time.sleep(0.3)
        assert drops() == 1                            # above 2000 g: drops
        assert gc.last_trip == {"level_g": 2000.0, "during": "homing"}   # the message names this level
    finally:
        gc._homing.clear()
        stop.set()
        time.sleep(0.05)


def test_during_the_sensor_pickup_the_guard_also_uses_the_homing_level(monkeypatch):
    """Pushing into the holder's magnets tripped the normal guard (1200 g) during a pickup."""
    sent = fake_link(monkeypatch)
    gauge = SwitchGauge(z=100.0, force=1500.0)

    def move(cmd):
        sent.append(cmd)
        if cmd.startswith("G1 Z"):
            gauge.pos["z"] += float(cmd.split()[1][1:])
    monkeypatch.setattr(gc, "_send_nowait", move)
    pickup = gc.high_guard()
    pickup.__enter__()                  # before the guard starts: its first look already counts
    stop = gc.force_guard(gauge, trip_g=500, release_g=50, max_drop=30.0, homing_trip_g=2000.0)
    try:
        time.sleep(0.2)
        assert not any(c.startswith("G1 Z") for c in sent), sent   # 1500 g while picking up: no drop
        pickup.__exit__(None, None, None)
        time.sleep(0.3)
        assert any(c.startswith("G1 Z") for c in sent)              # after it: the normal level again
        assert gc.last_trip == {"level_g": 500, "during": None}
    finally:
        gc._high_guard.clear()
        stop.set()
        time.sleep(0.05)


def test_the_homing_trip_level_comes_from_the_settings():
    assert gc.HOMING_TRIP_G == machine_settings.SETTINGS.forces.guard_homing_trip_g == 2000.0


@pytest.mark.parametrize(("reset_limit", "force", "expected"), [
    (2500, 2600, 2500),
    (0, 1800, 1200),
])
def test_manual_force_limit_raises_and_restores_the_emergency_threshold(monkeypatch, reset_limit, force, expected):
    gauge = SwitchGauge(force=1800)
    sample_read, tripped = threading.Event(), threading.Event()

    def force_g(_window):
        sample_read.set()
        return gauge.force

    gauge.force_g = force_g
    monkeypatch.setattr(gc, "emergency_drop", lambda *_args, **_kwargs: None)
    manual_limit = 2500
    stop = gc.force_guard(gauge, trip_g=1200, manual_trip_g=lambda: manual_limit, on_trip=tripped.set)
    try:
        assert sample_read.wait(2)
        assert not tripped.wait(0.05)
        manual_limit = reset_limit
        gauge.force = force
        assert tripped.wait(2)
        assert gc.last_trip["level_g"] == expected
    finally:
        stop.set()
