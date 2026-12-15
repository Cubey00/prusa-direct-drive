"""touch() against a simulated Z axis and a stiff contact whose force data arrives late."""
import re
import threading

import pytest

import touch as touch_mod

SURFACE = 1.5         # contact height
STIFFNESS = 100.0     # g/mm: ~ the real sample (50 g over 0.57 mm in run_20261031)
LATENCY = 0.05        # s between the bed reaching a position and the PC seeing that force


class Clock:
    """Simulated time advances only by requested delays, independent of host scheduling."""
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    perf_counter = monotonic             # the acquisition clock: the same simulated time

    def sleep(self, seconds):
        self.now += seconds


class FakeAxis:
    def __init__(self, z, clock):
        self.clock = clock
        self.z0, self.z1, self.t0, self.v = z, z, clock.monotonic(), 1.0
        self.lock = threading.Lock()

    def z_at(self, t):
        if self.z0 == self.z1:
            return self.z1
        dt = abs(self.z1 - self.z0) / self.v
        a = min(max((t - self.t0) / dt, 0.0), 1.0)
        return self.z0 + (self.z1 - self.z0) * a

    def move(self, target, v):
        now = self.clock.monotonic()
        with self.lock:
            self.z0, self.z1, self.t0, self.v = self.z_at(now), target, now, v

    def halt(self):
        self.clock.sleep(0.01)                 # serial + firmware delay of M410
        now = self.clock.monotonic()
        with self.lock:
            self.z0 = self.z1 = self.z_at(now)

    def done_at(self):
        return self.t0 + abs(self.z1 - self.z0) / self.v

    def true_force(self, t):
        return STIFFNESS * max(0.0, SURFACE - self.z_at(t))


class FakeGauge:
    """lost_at: simulated time from which no new UDP data arrives; like the real StrainGauge,
    force_g then keeps returning the last (plausible) value. lose_below_z: the data stops as soon
    as the bed passes that height."""

    def __init__(self, axis):
        self.axis = axis
        self.pos = {"x": 0.0, "y": 0.0, "z": None}
        self.peak_true = 0.0
        self.lost_at = None
        self.lose_below_z = None
        self._last = None

    def _lost(self, now):
        if self.lost_at is None and self.lose_below_z is not None and self.axis.z_at(now) <= self.lose_below_z:
            self.lost_at = now
        return self.lost_at is not None and now >= self.lost_at

    def telemetry_problem(self, max_age_s):
        now = self.axis.clock.monotonic()
        if self._lost(now) and now - self.lost_at > max_age_s:
            return f"Load cell data lost: the last sample is {now - self.lost_at:.2f} s old."
        return None

    def force_g(self, n=300):
        now = self.axis.clock.monotonic()
        self.peak_true = max(self.peak_true, self.axis.true_force(now))
        if self._lost(now) and self._last is not None:
            return self._last                               # the old buffer: stale but plausible
        self.pos["z"] = self.axis.z_at(now - LATENCY)
        self._last = -self.axis.true_force(now - LATENCY)   # pressing reads negative
        return self._last

    def can_tare(self):
        return True

    def tare_fresh(self, n=None, timeout=5.0):
        return True

    def wait_samples(self, n, timeout=5.0):
        return True


@pytest.fixture
def rig(monkeypatch):
    clock = Clock()
    axis = FakeAxis(5.0, clock)
    gauge = FakeGauge(axis)

    def wait_done():
        clock.sleep(max(0.0, axis.done_at() - clock.monotonic()))

    def nowait(cmd):
        m = re.match(r"G1 Z(-?[\d.]+) F([\d.]+)", cmd)
        axis.move(float(m.group(1)), float(m.group(2)) / 60)

    def send(cmd, timeout=30):
        if cmd.startswith("G1"):         # like the printer: 'ok' only once the move is done
            nowait(cmd)
            wait_done()
        elif cmd == "M400":
            wait_done()
        elif cmd == "M114":
            return f"X:0.00 Y:0.00 Z:{axis.z_at(clock.monotonic()):.4f} E:0\nok"
        return "ok"

    # Replace this module reference, not the shared Python time module used by pytest/Qt.
    monkeypatch.setattr(touch_mod, "time", clock)
    monkeypatch.setattr(touch_mod, "_send", send)
    monkeypatch.setattr(touch_mod, "_send_nowait", nowait)
    monkeypatch.setattr(touch_mod, "_resync_serial", lambda timeout=15: wait_done())
    monkeypatch.setattr(touch_mod, "halt_move", axis.halt)
    monkeypatch.setattr(touch_mod, "SETTLE", 0.0)
    monkeypatch.setattr(touch_mod, "STEP_SETTLE", 2 * LATENCY)
    return axis, gauge


def run(gauge, mode, value, **kw):
    kw = dict(touch_speed=0.5, approach_speed=2.0, contact_g=5.0, max_travel=10.0, hold=0.0,
              search_speed=0.2, on_status=lambda m: None) | kw
    return touch_mod.touch(gauge, mode, value, **kw)


def test_force_touch_stops_near_target(rig):
    axis, gauge = rig
    res = run(gauge, "force", 50.0)
    assert res.status == "ok", res.message
    assert abs(res.contact_z - SURFACE) < 5.0 / STIFFNESS + 0.02   # threshold depth + overtravel
    assert 48 <= abs(res.final_g) <= 55
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(5.0)      # back at the start


def test_longer_simulated_stop_delay_still_causes_force_overshoot(rig, monkeypatch):
    axis, gauge = rig
    halt = axis.halt

    def delayed_halt():
        axis.clock.sleep(0.1)
        halt()

    monkeypatch.setattr(touch_mod, "halt_move", delayed_halt)
    res = run(gauge, "force", 50.0, expect_z=SURFACE)
    assert res.status == "ok", res.message
    # Virtual time must retain force growth during an explicitly delayed stop.
    assert abs(res.final_g) > 55
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(5.0)


def test_expected_height_avoids_the_fast_hit(rig):
    axis, gauge = rig
    res = run(gauge, "force", 50.0, expect_z=SURFACE)
    assert res.status == "ok", res.message
    assert gauge.peak_true < 60        # never hit at approach speed


def test_depth_touch(rig):
    axis, gauge = rig
    res = run(gauge, "depth", 0.01, expect_z=SURFACE)
    assert res.status == "ok", res.message
    assert res.contact_z - res.end_z == pytest.approx(0.01, abs=1e-3)


def test_no_contact(rig):
    axis, gauge = rig
    res = run(gauge, "force", 50.0, max_travel=2.0)
    assert res.status == "no_contact"


def test_cancel_returns_to_start(rig):
    axis, gauge = rig
    cancel = threading.Event()
    statuses = []
    def on_status(m):
        statuses.append(m)
        if m.startswith("Contact at Z"):
            cancel.set()                 # STOP pressed while pressing
    res = run(gauge, "force", 50.0, expect_z=SURFACE, cancel=cancel, on_status=on_status)
    assert res.status == "aborted"
    assert gauge.peak_true < 60
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(5.0)


def test_force_images_taken_while_standing_still(rig):
    axis, gauge = rig
    calls = []

    def capture(k, target):
        a = axis
        calls.append((k, target, a.z0 == a.z1, abs(gauge.force_g())))

    res = run(gauge, "force", 20.0, expect_z=SURFACE, image_step=5.0, capture=capture)
    assert res.status == "ok", res.message
    assert [c[0] for c in calls] == [1, 2, 3, 4]
    assert all(c[2] for c in calls)                       # bed stationary during every exposure
    assert all(c[3] >= c[1] - 1 for c in calls)           # at least the target (data lags a bit)
    assert [i["increment"] for i in res.images] == [1, 2, 3, 4]
    assert all(i["force_g"] >= i["target"] - 1 for i in res.images)
    assert 18 <= abs(res.final_g) <= 25


def test_depth_images_step_by_step(rig):
    axis, gauge = rig
    res = run(gauge, "depth", 0.06, expect_z=SURFACE, image_step=0.02, capture=lambda k, t: None)
    assert res.status == "ok", res.message
    zs = [i["z"] for i in res.images]
    assert len(zs) == 3
    assert [round(res.contact_z - z, 2) for z in zs] == [0.02, 0.04, 0.06]


def test_every_planned_force_target_gets_an_outcome(rig):
    """Review 2026-12-14: the force rose to 35 g after the first image, so 20 and 30 g were skipped
    without a trace in the data. Now each planned target says what happened."""
    axis, gauge = rig

    def capture(k, target):
        if k == 1:                       # something pushes the force past the next targets
            z = SURFACE - 35.0 / STIFFNESS
            axis.z0 = axis.z1 = z

    res = run(gauge, "force", 30.0, expect_z=SURFACE, image_step=10.0, capture=capture)
    assert res.status == "ok", res.message
    assert [t["requested"] for t in res.targets] == [10.0, 20.0, 30.0]
    assert [t["outcome"] for t in res.targets] == ["captured", "passed", "passed"]
    assert all(t["achieved_force_g"] >= 30 for t in res.targets[1:])
    assert all(t["reason"] for t in res.targets[1:]) and len(res.images) == 1


def test_depth_targets_beyond_the_travel_are_not_repeated(rig):
    """Review 2026-12-14: with little travel left, several depth targets ended at the same Z and
    were saved as separate images at 'their' depth."""
    axis, gauge = rig
    res = run(gauge, "depth", 0.12, expect_z=SURFACE, image_step=0.03, capture=lambda k, t: None,
              max_travel=(5.0 - SURFACE) + 0.1)          # limit Z 1.4: about 0.05 mm past contact
    assert res.status == "ok", res.message
    outcomes = [t["outcome"] for t in res.targets]
    assert len(outcomes) == 4 and outcomes[0] == "captured"
    assert outcomes[-1] == "travel_limit" and "captured" not in outcomes[2:]
    zs = [i["z"] for i in res.images]
    assert len(zs) == len(set(round(z, 4) for z in zs))           # never the same Z twice
    assert sum(t["image"] for t in res.targets) == len(res.images)
    assert res.targets[0]["achieved_depth_mm"] == pytest.approx(0.03, abs=0.005)


def test_targets_after_an_aborted_press_are_not_attempted(rig):
    axis, gauge = rig
    res = run(gauge, "force", 30.0, expect_z=SURFACE, image_step=10.0, capture=lambda k, t: None,
              max_travel=(5.0 - SURFACE) + 0.15)          # 15 g at most: 20 and 30 g never reached
    assert res.status == "no_contact"
    assert [t["outcome"] for t in res.targets] == ["captured", "travel_limit", "not_attempted"]


def test_no_images_without_step(rig):
    axis, gauge = rig
    calls = []
    res = run(gauge, "force", 20.0, expect_z=SURFACE, image_step=0.0, capture=lambda k, t: calls.append(k))
    assert res.status == "ok" and calls == [] and res.images == []


def creep(gauge, **kw):
    return touch_mod.creep_to_contact(gauge, **({"contact_g": 5.0, "on_status": lambda m: None} | kw))


def test_creep_stops_on_first_contact_and_stays(rig):
    axis, gauge = rig
    res = creep(gauge, fast_mm=2.5, max_travel=10.0)      # 3.5 mm gap: 2.5 at 0.5 mm/s, the rest slowly
    assert res.status == "ok", res.message
    assert abs(res.contact_z - SURFACE) < 0.1
    assert gauge.peak_true < 15 and 0 < abs(res.final_g) < 15          # just touching, not pressing
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(res.end_z, abs=0.01)   # stays there (end_z = lagging metrics Z)


def test_creep_without_object_gives_up(rig):
    axis, gauge = rig
    res = creep(gauge, max_travel=2.0)
    assert res.status == "no_contact" and "2 mm" in res.message


def test_creep_can_be_stopped(rig):
    axis, gauge = rig
    cancel = threading.Event()
    cancel.set()
    assert creep(gauge, cancel=cancel).status == "aborted"


class DriftingGauge(FakeGauge):
    """Load cell that drifts `rate` g/s on top of the real force."""

    def __init__(self, axis, rate):
        super().__init__(axis)
        self.rate = rate

    def force_g(self, n=300):
        return super().force_g(n) - self.rate * self.axis.clock.monotonic()


def rise_creep(gauge, **kw):
    return creep(gauge, rise_g=10.0, rise_s=1.0, abs_g=100.0, **kw)


def test_drift_alone_is_no_contact(rig):
    axis, _ = rig
    gauge = DriftingGauge(axis, rate=2.0)                 # 2 g/s: 5 g after 2.5 s, 20 g after 10 s
    res = rise_creep(gauge, max_travel=0.5)              # no object within reach (surface 1.5 below)
    assert res.status == "no_contact"


def test_level_contact_would_have_stopped_on_drift(rig):
    axis, _ = rig
    gauge = DriftingGauge(axis, rate=2.0)
    assert creep(gauge, max_travel=0.5).status == "ok"   # the old 5 g level: a false contact


def test_rise_finds_the_real_contact_despite_drift(rig):
    axis, _ = rig
    gauge = DriftingGauge(axis, rate=2.0)
    res = rise_creep(gauge, fast_mm=2.5, max_travel=10.0)
    assert res.status == "ok", res.message
    assert abs(res.contact_z - SURFACE) < 0.2
    assert gauge.peak_true < 30                            # touching, not pressing hard


def test_press_step_goes_0_1_mm_deeper(rig):
    axis, gauge = rig
    axis.move(SURFACE, 1.0)                               # sensor just on the object
    axis.clock.sleep(10)
    res = touch_mod.press_step(gauge, step_mm=0.1, stop_g=300.0)
    assert res.status == "ok", res.message
    assert res.start_z - res.end_z == pytest.approx(0.1, abs=0.01)
    assert res.final_g == pytest.approx(10.0, abs=1.5)     # 100 g/mm x 0.1 mm


def test_press_step_stops_at_the_force_limit(rig):
    axis, gauge = rig
    axis.move(SURFACE - 0.25, 1.0)                        # already pressing 25 g
    axis.clock.sleep(10)
    res = touch_mod.press_step(gauge, step_mm=0.1, stop_g=30.0)
    assert res.status == "limit" and gauge.peak_true < 40
    res = touch_mod.press_step(gauge, step_mm=0.1, stop_g=20.0)       # already above: no move
    assert res.status == "limit" and res.end_z == res.start_z


@pytest.mark.parametrize(("stop_g", "min_z", "status"), [
    (900.0, 1.25, "ok"),
    (200.0, 1.25, "limit"),
    (900.0, 1.39, "ok"),
])
def test_staged_press_corrects_depth_within_force_and_z_limits(rig, monkeypatch, stop_g, min_z, status):
    from pathprogrammer import indentation

    axis, gauge = rig
    axis.move(SURFACE, 1.0)
    axis.clock.sleep(10)
    monkeypatch.setattr(axis, "true_force", lambda t: 3000 * max(0.0, SURFACE - axis.z_at(t)))
    moves = []
    move = axis.move

    def record_move(z, speed):
        moves.append(z)
        move(z, speed)

    monkeypatch.setattr(axis, "move", record_move)
    target_mm = 0.1
    res = touch_mod.press_step(gauge, stop_g=stop_g, max_force_g=1100.0, min_z=min_z,
                               staged={"target_mm": target_mm, "contact_z": SURFACE, "contact_force_g": 0.0})
    assert res.status == status
    assert moves[0] == pytest.approx(SURFACE - target_mm)
    assert min(moves) >= min_z
    assert len(moves) <= 1 + indentation.MAX_CORRECTIONS
    # every move is recorded, in order, the first nominal and the rest corrections
    log = res.staged_moves
    assert len(log) == len(moves)
    assert [m["move"] for m in log] == list(range(1, len(log) + 1))
    assert [m["kind"] for m in log] == ["nominal"] + ["correction"] * (len(log) - 1)
    assert [m["commanded_z"] for m in log] == pytest.approx(moves)
    assert log[0]["start_z"] == pytest.approx(res.start_z)
    for before, after in zip(log, log[1:]):
        assert after["start_z"] == before["end_z"]
    assert log[-1]["end_z"] == pytest.approx(res.end_z, abs=1e-4)
    assert log[-1]["settled_force_g"] == pytest.approx(res.final_g, abs=0.01)
    assert res.stop_reason in indentation.STOP_REASONS
    if status == "limit":
        assert len(moves) == 1
        assert res.stop_reason == "force_limit" and log[0]["force_limit_hit"]
    elif min_z == 1.39:
        assert res.end_z == pytest.approx(min_z)
        assert res.stop_reason == "travel_floor"
    else:
        assert len(moves) > 1
        depth_mm = indentation.depth(SURFACE - res.end_z, res.final_g, 0.0)
        assert abs(target_mm - depth_mm) <= indentation.TOLERANCE_MM
        assert res.stop_reason == "within_tolerance"
        assert log[-1]["estimated_mm"] == pytest.approx(depth_mm, abs=1e-3)


def test_staged_press_says_when_the_corrections_ran_out(rig, monkeypatch):
    from pathprogrammer import indentation

    axis, gauge = rig
    axis.move(SURFACE, 1.0)
    axis.clock.sleep(10)
    monkeypatch.setattr(axis, "true_force", lambda t: 3000 * max(0.0, SURFACE - axis.z_at(t)))
    monkeypatch.setattr(indentation, "TOLERANCE_MM", 0.0)        # never close enough
    monkeypatch.setattr(indentation, "MAX_CORRECTIONS", 1)
    res = touch_mod.press_step(gauge, stop_g=900.0, max_force_g=1100.0, min_z=1.0,
                               staged={"target_mm": 0.1, "contact_z": SURFACE, "contact_force_g": 0.0})
    assert res.status == "ok"
    assert res.stop_reason == "corrections_used_up"
    assert [m["kind"] for m in res.staged_moves] == ["nominal", "correction"]


def test_a_plain_press_step_has_no_staged_record(rig):
    axis, gauge = rig
    axis.move(SURFACE, 1.0)
    axis.clock.sleep(10)
    res = touch_mod.press_step(gauge, step_mm=0.1, stop_g=300.0)
    assert res.staged_moves is None and res.stop_reason is None


class SpikyGauge(FakeGauge):
    """Load cell with false peaks in the air: each spike (z, amp g, dur s) starts when the bed
    passes height z and lasts dur seconds, whatever the bed does then (vibration, noise)."""

    def __init__(self, axis, spikes):
        super().__init__(axis)
        self.spikes = [[z, amp, dur, None] for z, amp, dur in spikes]

    def force_g(self, n=300):
        t = self.axis.clock.monotonic()
        extra = 0.0
        for sp in self.spikes:
            z, amp, dur, t0 = sp
            if t0 is None and self.axis.z_at(t) <= z:
                sp[3] = t0 = t
            if t0 is not None and t0 <= t <= t0 + dur:
                extra += amp
        f = super().force_g(n)
        return None if f is None else f - extra          # pressing reads negative, like the real cell


def guarded_creep(gauge, **kw):
    return creep(gauge, rise_g=10.0, rise_s=1.0, abs_g=100.0, hold_s=0.2, verify_s=0.3, **kw)


def test_short_spike_is_no_contact(rig):
    axis, _ = rig
    gauge = SpikyGauge(axis, [(2.3, 25.0, 0.1)])          # 0.1 s: shorter than the hold
    res = guarded_creep(gauge, fast_mm=2.5, max_travel=10.0)
    assert res.status == "ok" and abs(res.contact_z - SURFACE) < 0.2 and res.false_alarms == 0


def test_longer_spike_is_checked_and_the_bed_goes_on(rig):
    axis, _ = rig
    gauge = SpikyGauge(axis, [(2.3, 25.0, 0.4)])          # passes the hold, gone when checked
    res = guarded_creep(gauge, fast_mm=2.5, max_travel=10.0)
    assert res.status == "ok", res.message
    assert res.false_alarms == 1 and abs(res.contact_z - SURFACE) < 0.2
    assert gauge.peak_true < 30


def test_old_detection_stopped_in_the_air(rig):
    axis, _ = rig
    gauge = SpikyGauge(axis, [(2.3, 25.0, 0.4)])
    res = rise_creep(gauge, fast_mm=2.5, max_travel=10.0)  # no hold, no check: stops on the spike
    assert res.status == "ok" and res.contact_z > 2.0


def test_spike_in_the_known_free_part_is_ignored(rig):
    axis, _ = rig
    gauge = SpikyGauge(axis, [(4.0, 60.0, 0.5)])          # during the fast part, below abs_g
    res = guarded_creep(gauge, fast_mm=2.5, max_travel=10.0)
    assert res.status == "ok" and abs(res.contact_z - SURFACE) < 0.2 and res.false_alarms == 0


def test_a_noisy_signal_gives_up(rig):
    axis, _ = rig
    gauge = SpikyGauge(axis, [(2.4 - 0.05 * i, 25.0, 0.4) for i in range(6)])
    res = guarded_creep(gauge, fast_mm=2.5, max_travel=10.0, max_false_alarms=3)
    assert res.status == "error" and "too noisy" in res.message and res.false_alarms == 4


def test_creep_stops_at_absolute_z_floor_even_from_lower_start(rig):
    axis, gauge = rig
    axis.move(3, 1)
    axis.clock.sleep(3)
    result = creep(gauge, fast_mm=1.5, max_travel=4, min_z=2.20001)
    assert result.status == "no_contact"
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(2.2001)
    assert gauge.peak_true == 0


def test_press_step_never_crosses_the_absolute_z_floor(rig):
    axis, gauge = rig
    axis.move(SURFACE, 1)
    axis.clock.sleep(5)
    result = touch_mod.press_step(gauge, step_mm=0.1, min_z=1.45)
    assert result.status == "error" and "clearance limit" in result.message
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(SURFACE)
    result = touch_mod.press_step(gauge, step_mm=0.05, min_z=1.45)
    assert result.status == "ok"
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(1.45)


def test_stopped_z_comes_from_m114_not_a_stale_metric(monkeypatch):
    """2026-12-03: the metrics Z said 224.39 while the bed had stopped on the cone at 52.22."""
    class Stale:
        pos = {"z": 224.39}

        def live_pos(self, axis):
            return 224.39            # even when it looks live, M114 decides

    res = touch_mod.TouchResult(status="ok")
    monkeypatch.setattr(touch_mod, "_send", lambda cmd, timeout=30: "X:0.60 Y:107.02 Z:52.22 E:-52.60 Count A:1\nok")
    monkeypatch.setattr(touch_mod, "STOP_SETTLE", 0.0)
    tracer = touch_mod._Tracer(res, Stale())
    assert touch_mod._stopped_z(Stale(), tracer) == 52.22
    assert res.trace[-1][2:] == [224.39, 52.22]


# ---------------- load cell telemetry freshness (S01) ----------------

MAX_AGE = touch_mod.require_fresh.__globals__["TELEMETRY_MAX_AGE_S"]    # [forces] telemetry_max_age_s


@pytest.fixture
def watched(rig, monkeypatch):
    """The rig, counting the M410 halts and the G1 moves sent."""
    axis, gauge = rig
    log = {"halts": 0, "moves": []}
    halt, nowait = touch_mod.halt_move, touch_mod._send_nowait

    def counting_halt():
        log["halts"] += 1
        halt()

    def counting_nowait(cmd):
        log["moves"].append(cmd)
        nowait(cmd)

    monkeypatch.setattr(touch_mod, "halt_move", counting_halt)
    monkeypatch.setattr(touch_mod, "_send_nowait", counting_nowait)
    return axis, gauge, log


def test_stale_data_before_the_creep_refuses_to_move(watched):
    axis, gauge, log = watched
    gauge.force_g()                                       # the buffer holds a plausible value
    gauge.lost_at = axis.clock.monotonic()
    axis.clock.sleep(MAX_AGE + 0.1)                       # ... that is now too old
    res = creep(gauge, fast_mm=2.5, max_travel=10.0)
    assert res.status == "telemetry_lost" and "Load cell data lost" in res.message
    assert log["moves"] == [] and axis.z_at(axis.clock.monotonic()) == pytest.approx(5.0)


def test_stale_data_before_a_press_step_refuses_to_move(watched):
    axis, gauge, log = watched
    axis.move(SURFACE, 1.0)
    axis.clock.sleep(10)
    gauge.force_g()
    gauge.lost_at = axis.clock.monotonic()
    axis.clock.sleep(1.0)
    res = touch_mod.press_step(gauge, step_mm=0.1, stop_g=300.0)
    assert res.status == "telemetry_lost" and log["moves"] == []
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(SURFACE)


def test_loss_during_the_creep_halts_the_move_and_goes_no_further(watched):
    axis, gauge, log = watched
    gauge.lose_below_z = 4.0                              # data stops during the fast part
    res = creep(gauge, fast_mm=2.5, max_travel=10.0)
    assert res.status == "telemetry_lost", res.message
    assert "Load cell data lost" in res.message and "stopped" in res.message
    assert log["halts"] == 1 and len(log["moves"]) == 1   # halted (M410), no further move
    z = axis.z_at(axis.clock.monotonic())
    assert z > SURFACE and gauge.peak_true == 0           # stopped in the air, never pressed
    assert 4.0 - z <= 2.0 * (MAX_AGE + 0.05)              # ~ fast speed x max age past the loss
    axis.clock.sleep(5)
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(z)   # and it stays there


def test_loss_while_pressing_stops_the_press_and_records_why(watched):
    axis, gauge, log = watched
    gauge.lose_below_z = SURFACE - 0.1                    # data stops at ~10 g while pressing to 200 g
    res = run(gauge, "force", 200.0, expect_z=SURFACE)
    assert res.status == "telemetry_lost", res.message
    assert log["halts"] >= 1 and "Load cell data lost" in res.message
    assert gauge.peak_true < 10 + STIFFNESS * 0.5 * (MAX_AGE + 0.05)   # touch speed 0.5 mm/s x max age
    assert res.final_g is None                            # no force reported as the result
    assert axis.z_at(axis.clock.monotonic()) == pytest.approx(5.0)      # back up, away from the object


def test_loss_during_a_press_step(watched):
    axis, gauge, log = watched
    axis.move(SURFACE, 1.0)
    axis.clock.sleep(10)
    gauge.lose_below_z = SURFACE - 0.02
    res = touch_mod.press_step(gauge, step_mm=0.5, stop_g=300.0, speed=0.1)
    assert res.status == "telemetry_lost" and log["halts"] == 1
    assert SURFACE - axis.z_at(axis.clock.monotonic()) < 0.02 + 0.1 * (MAX_AGE + 0.05)


# ---------------- S07: force / exposure association of every image ----------------

class RelaxingGauge(FakeGauge):
    """Once relax_from is set (a simulated time), the measured |force| falls `rate` g/s: a polymer
    relaxing at constant indentation."""

    def __init__(self, axis, rate):
        super().__init__(axis)
        self.rate, self.relax_from = rate, None

    def force_g(self, n=300):
        f = super().force_g(n)
        now = self.axis.clock.monotonic()
        if self.relax_from is not None and f < 0:
            f = min(0.0, f + self.rate * (now - self.relax_from))      # pressing reads negative
        return f


def image_run(rig, gauge, capture_s, relax_rate=None):
    axis, _ = rig
    clock = axis.clock
    seen = []

    def capture(k, target):
        if relax_rate is not None:
            gauge.relax_from = clock.monotonic()
        seen.append((clock.monotonic(), abs(gauge.force_g())))
        clock.sleep(capture_s)                       # the exposure + readout take this long
        return {"start_after_request": True, "exposure_us": 20000.0, "camera": {"device_timestamp": 123}}

    res = run(gauge, "depth", 0.2, expect_z=SURFACE, image_step=0.2, capture=capture)
    assert res.status == "ok", res.message
    (im,) = res.images
    return im, im["acquisition"], seen


def test_steady_force_and_quick_capture_are_recorded_without_a_verdict(rig):
    axis, gauge = rig
    im, rec, seen = image_run(rig, gauge, capture_s=0.3)
    assert "valid" not in rec and "label_force_g" not in rec
    assert rec["force"]["before"]["g"] == pytest.approx(im["force_before_g"], abs=0.01)
    assert rec["force"]["after"]["g"] == pytest.approx(im["force_after_g"], abs=0.01)
    assert rec["capture_s"] == pytest.approx(0.3)
    # before sampled up to the request, after from the frame on
    assert rec["force"]["before"]["t_mono_s"] <= rec["requested"]["mono_s"]
    assert rec["force"]["after"]["t_mono_s"] >= rec["completed"]["mono_s"]
    assert rec["settle_s_min"] >= 0.0 and rec["move_ended"]["basis"].startswith("M410")
    assert rec["z"]["reported"] == pytest.approx(im["z"]) and rec["z"]["reported_source"] == "M114 after the move"   # depth: no M410 stop
    assert rec["z"]["commanded"] == pytest.approx(rec["z"]["contact_z"] - 0.2)      # depth mode: contact - 0.2
    assert rec["z"]["contact_z"] == pytest.approx(SURFACE, abs=0.1)
    assert rec["exposure"]["start_after_request"] is True and rec["exposure"]["exposure_us"] == 20000.0
    assert rec["exposure"]["camera"] == {"device_timestamp": 123} and rec["exposure"]["bounds_verified"] is False


def test_force_that_relaxes_during_a_delayed_capture_is_recorded(rig):
    axis, _ = rig
    gauge = RelaxingGauge(axis, rate=20.0)
    im, rec, seen = image_run(rig, gauge, capture_s=1.0, relax_rate=20.0)
    # the samples are the forces at their own times: before (no relaxation yet) > after
    assert rec["force"]["before"]["g"] == pytest.approx(seen[0][1], abs=0.5)
    assert rec["force"]["change_g"] < -15.0
    assert "valid" not in rec                     # the research group judges it
    assert im["force_g"] == pytest.approx((im["force_before_g"] + im["force_after_g"]) / 2, abs=0.01)  # kept


def test_a_slow_capture_is_recorded_with_its_time(rig):
    axis, gauge = rig
    im, rec, _ = image_run(rig, gauge, capture_s=4.0)
    assert rec["capture_s"] == pytest.approx(4.0) and "valid" not in rec


def test_force_mode_images_say_stop_at_target_and_have_no_commanded_z(rig):
    axis, gauge = rig
    res = run(gauge, "force", 10.0, expect_z=SURFACE, image_step=5.0, capture=lambda k, t: None)
    assert res.status == "ok", res.message
    for im in res.images:
        rec = im["acquisition"]
        assert rec["z"]["commanded"] is None and rec["z"]["reported"] == pytest.approx(im["z"])
        assert rec["exposure"]["start_after_request"] is False      # capture said nothing about it
        assert "no constant-force control" in rec["force"]["mode"]


def test_a_failed_m114_is_named_as_the_streamed_z(rig, monkeypatch):
    """Review 2026-12-14: when M114 failed the streamed Z was used but the record said M114."""
    axis, gauge = rig
    res = touch_mod.TouchResult()
    trace = touch_mod._Tracer(res, gauge)
    monkeypatch.setattr(touch_mod, "_live_z", lambda g: 1.234)
    assert touch_mod._stopped_z(gauge, trace) == pytest.approx(axis.z_at(axis.clock.monotonic()), abs=1e-3)
    assert res.z_source == "M114 after the stop"

    def broken():
        raise touch_mod.PrinterError("Could not parse M114 response")

    monkeypatch.setattr(touch_mod, "_z", broken)
    assert touch_mod._stopped_z(gauge, trace) == 1.234
    assert res.z_source == trace.z_source == "streamed metrics Z (M114 failed after the stop)"


def test_executor_acquisition_times_use_the_acquisition_clock(rig, monkeypatch):
    axis, gauge = rig
    gauge.last_sample_pc = None
    im, rec, seen = image_run(rig, gauge, capture_s=0.1)
    assert "perf_counter" in rec["clock"]
