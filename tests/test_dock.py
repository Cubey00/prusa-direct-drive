"""Sensor holder: the pickup route, the state file and the homing guard."""
import pytest

import dock
import machine_settings
import gantry_controls as gc
from machine_settings import SETTINGS
from slicing.startgcode import adapt_end

D = SETTINGS.dock


def moves(plan):
    return [s for s in plan if isinstance(s, dock.Move)]


def test_pickup_goes_along_x_behind_the_holder_then_straight_in():
    px, py, pz = D.pickup
    plan = dock.pickup_plan(D, (201.0, 211.0, 30.0))       # where the print's end G-code parks
    m = moves(plan)
    assert m[0] == dock.Move(z=pz, why=m[0].why)            # only the bed first
    x_moves = [s for s in m if s.x is not None]
    assert len(x_moves) == 1 and x_moves[0].x == px and x_moves[0].y is None
    # every X move happens while the head is behind the holder (Y >= lineup_y)
    y = 211.0
    for s in m:
        if s.x is not None:
            assert y >= D.lineup_y
        if s.y is not None:
            y = s.y
    ys = [s.y for s in m if s.y is not None]
    assert ys[:2] == [py + D.slow_mm, py]                   # in, the last bit slower
    assert [s for s in m if s.y == py][0].speed == D.slow_speed
    assert any(isinstance(s, dock.Wait) and s.seconds == D.settle_s for s in plan)
    assert ys[-1] == D.lineup_y                             # back out with the sensor, straight back


def test_pickup_from_in_front_of_the_line_goes_back_first():
    m = moves(dock.pickup_plan(D, (D.pickup[0], 0.0, 112.0)))
    assert m[1].y == D.lineup_y and m[1].x is None
    with pytest.raises(ValueError, match="could hit the holder"):
        dock.pickup_plan(D, (D.pickup[0] + 20, 0.0, 112.0))


def test_park_goes_along_the_door_first_and_ends_right_of_the_holder():
    m = moves(dock.park_plan(D, (60.0, 120.0, 80.0)))
    assert m[0].z == max(80.0, D.pickup[2]) and m[0].x is None and m[0].y is None   # bed down first
    assert m[1].x == D.park[0] and m[1].y is None              # then X, parallel to the door
    assert len(m) == 2                                         # no move back afterwards
    assert not D.in_keepout(m[1].x)
    assert all(s.z is None for s in m[1:])
    m = moves(dock.park_plan(D, (D.pickup[0], D.pickup[1], 80.0)))   # still at the pickup spot
    assert m[1].y == D.lineup_y and m[1].x is None and m[2].x == D.park[0]


def test_park_lowers_the_bed_before_it_moves_sideways():
    """2026-12-08: the sensor still pressed on the plate (Z 50) was dragged sideways by the park."""
    m = moves(dock.park_plan(D, (172.0, 111.3, 50.33)))
    assert m[0].z == D.pickup[2] and m[0].x is None and m[0].y is None
    assert moves(dock.park_plan(D, (172.0, 111.3, 150.0)))[0].z == 150.0   # never raises the bed


def test_state_file_and_homing_guard(monkeypatch):
    assert not dock.sensor_on_head() and dock.state() == dock.IN_HOLDER     # conftest: in its holder
    sent = []
    monkeypatch.setattr(gc, "send_gcode", lambda cmd, *a, **k: sent.append(cmd))
    dock.set_sensor_on_head(True, "test")
    assert dock.sensor_on_head()
    with pytest.raises(gc.PrinterError, match="homing is refused"):
        gc.home_xy()
    with pytest.raises(gc.PrinterError, match="homing is refused"):
        gc.home()
    assert sent == []
    dock.set_sensor_on_head(False)
    gc.home_xy()
    assert sent[0] == "G28 X Y"


def test_end_gcode_keeps_xy_powered():
    end = "G1 X242 Y211 F10200 ; park\\nM84 X Y E ; disable motors\\n; max_layer_z = [max_layer_z]"
    new, notes = adapt_end(end)
    assert "M84 X Y E" not in new and "M84 E" in new and "M84 S3600" in new and notes
    assert adapt_end("G1 X1")[0] == "G1 X1"


def test_rehome_after_pickup_lowers_the_bed_and_parks_right_of_the_holder_first():
    px, py, pz = D.pickup
    plan = dock.rehome_plan(D, (px, D.lineup_y, 60.0))      # just after a pickup, bed higher than pickup Z
    m = moves(plan)
    assert m[0].z == pz and m[0].x is None and m[0].y is None   # bed down first, nothing else
    assert m[1].x == D.park[0] and m[1].y is None             # then along the door, right of the holder
    assert len(m) == 2                                        # then G28: no move back first
    assert moves(dock.rehome_plan(D, (px, D.lineup_y, 150.0)))[0].z == 150.0   # never raises the bed
    assert len(moves(dock.rehome_plan(D, (px, D.lineup_y, 60.0), park=False))) == 1


def test_only_the_explicit_rehome_may_home_xy_with_the_sensor_on(monkeypatch):
    sent = []
    monkeypatch.setattr(gc, "send_gcode", lambda cmd, *a, **k: sent.append(cmd))
    dock.set_sensor_on_head(True, "test")
    with pytest.raises(gc.PrinterError, match="homing is refused"):
        gc.home_xy()
    gc.home_xy(sensor_ok=True)
    assert sent[0] == "G28 X Y"
    dock.set_sensor_on_head(False)


def test_the_rehome_is_still_refused_when_the_sensor_state_is_unknown(monkeypatch):
    sent = []
    monkeypatch.setattr(gc, "send_gcode", lambda cmd, *a, **k: sent.append(cmd))
    dock.set_state(dock.UNKNOWN, "test")
    with pytest.raises(gc.PrinterError, match="does not know"):
        gc.home_xy(sensor_ok=True)
    assert sent == []
    dock.set_sensor_on_head(False)


# ---------------- fail closed: missing / damaged / unknown state ----------------

def _no_gcode(monkeypatch):
    sent = []
    monkeypatch.setattr(gc, "send_gcode", lambda cmd, *a, **k: sent.append(cmd))
    return sent


def _assert_homing_refused_unknown(sent):
    for home in (gc.home_xy, gc.home):
        with pytest.raises(gc.PrinterError, match="does not know where the tactile sensor is") as e:
            home()
        assert "confirm that it is in its holder" in str(e.value)
    assert sent == []


def test_missing_state_file_is_unknown_and_refuses_homing(monkeypatch):
    dock.state_path().unlink()
    st, reason = dock.read_state()
    assert st == dock.UNKNOWN and "no record" in reason
    assert not dock.sensor_on_head() and not dock.sensor_in_holder()
    _assert_homing_refused_unknown(_no_gcode(monkeypatch))


@pytest.mark.parametrize("content", ["{not json", "", "[]", "null", '{"sensor_on_head": "yes"}',
                                     '{"sensor_on_head": null, "how": "a sensor pickup started"}'])
def test_damaged_or_unclear_state_file_is_unknown_and_refuses_homing(monkeypatch, content):
    dock.state_path().write_text(content, encoding="utf-8")
    assert dock.state() == dock.UNKNOWN
    _assert_homing_refused_unknown(_no_gcode(monkeypatch))


def test_unreadable_state_file_is_unknown(monkeypatch, tmp_path):
    monkeypatch.setenv(dock.ENV_VAR, str(tmp_path))          # a folder: reading it fails with OSError
    st, reason = dock.read_state()
    assert st == dock.UNKNOWN and "cannot be read" in reason


def test_confirming_the_holder_resolves_unknown(monkeypatch):
    sent = _no_gcode(monkeypatch)
    dock.state_path().write_text("garbage", encoding="utf-8")
    with pytest.raises(gc.PrinterError):
        gc.home_xy()
    dock.set_sensor_on_head(False, "confirmed in the holder")
    gc.home_xy()
    assert sent[0] == "G28 X Y"
    dock.set_state(dock.UNKNOWN, "a sensor pickup started and did not finish")
    st, reason = dock.read_state()
    assert st == dock.UNKNOWN and "pickup started" in reason
    with pytest.raises(gc.PrinterError, match="pickup started"):
        gc.home()


def test_write_failure_is_raised_not_swallowed(monkeypatch, tmp_path):
    monkeypatch.setenv(dock.ENV_VAR, str(tmp_path / "no such folder" / "dock_state.json"))
    with pytest.raises(dock.DockStateError, match="Could not save where the sensor is"):
        dock.set_sensor_on_head(False, "test")
    assert dock.state() == dock.UNKNOWN                      # still not known: homing stays refused


def test_write_is_atomic(monkeypatch):
    dock.set_sensor_on_head(True, "picked up")
    before = dock.state_path().read_text(encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(dock.os, "replace", broken_replace)
    with pytest.raises(dock.DockStateError, match="disk full"):
        dock.set_sensor_on_head(False, "test")
    assert dock.state_path().read_text(encoding="utf-8") == before   # the old file is untouched
    assert dock.state() == dock.ON_HEAD
    assert [p.name for p in dock.state_path().parent.iterdir() if p.suffix == ".tmp"] == []
    with pytest.raises(ValueError):
        dock.set_state("somewhere")


# ---------------- the calibrator (GUI.py) with an unknown state ----------------

class _FakeGauge:
    """Load cell: `levels` are the readings of the successive still reads (before / after a pickup);
    `problem` is a telemetry problem (None = fresh)."""

    def __init__(self, levels=(0.0, 150.0)):
        self.pos = {"z": 50.0}
        self.levels = list(levels)
        self.problem = None
        self._now = 0.0

    def live_pos(self, axis):
        return self.pos.get(axis)

    def telemetry_problem(self, max_age_s):
        return self.problem

    def wait_samples(self, n, timeout=5.0):
        if self.levels:
            self._now = self.levels.pop(0)
        return True

    def recent(self, n):
        return [self._now] * n

    @staticmethod
    def grams(value):
        return value


class _FakeCalibrator:
    """Just enough of GUI.App for its IPC handlers: records the answers to the path programmer."""

    def __init__(self, GUI):
        from types import SimpleNamespace
        self.GUI = GUI
        self.DOCK_LABELS = GUI.App.DOCK_LABELS
        self.answers = []
        self.motion = SimpleNamespace(halt=lambda: None)
        self.progress_label = SimpleNamespace(config=lambda **k: None)
        self.link = SimpleNamespace(send_goto_done=lambda label, ok, text: self.answers.append((label, ok, text)))
        self.root = SimpleNamespace(after=lambda ms, f: None)
        self.gauge = _FakeGauge()
        self.PICKUP_SETTLE_S, self.PICKUP_SAMPLES, self.PICKUP_DATA_WAIT_S = 0.0, 10, 0.2
        self._still_load_g = lambda when: GUI.App._still_load_g(self, when)

    def _wait_for_printer(self, what):
        return self.GUI.gantry_lock.acquire(timeout=5)

    def get_speed(self):
        return 1200.0


@pytest.fixture
def calibrator(monkeypatch):
    GUI = pytest.importorskip("GUI")
    moves, homes = [], []
    monkeypatch.setattr(GUI, "move_absolute", lambda **k: moves.append(k))
    monkeypatch.setattr(GUI, "home_xy", lambda **k: homes.append(True))
    monkeypatch.setattr(GUI, "read_position", lambda: (195.0, 120.0, 80.0))

    class Inline:                                            # run the worker threads right away
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(GUI.threading, "Thread", Inline)
    fake = _FakeCalibrator(GUI)
    fake.moves, fake.homes = moves, homes
    return fake


def test_calibrator_refuses_home_and_homing_goto_when_unknown(calibrator):
    GUI, c = calibrator.GUI, calibrator
    dock.state_path().unlink()
    GUI.App.link_home(c, {"z": 80.0, "label": "home"})
    assert c.answers[-1][:2] == ("home", False) and "does not know where the tactile sensor is" in c.answers[-1][2]
    GUI.App.on_link_message(c, {"type": "goto", "label": "cone 1", "x": 20, "y": 80, "z": 80, "home_xy": True})
    assert c.answers[-1][:2] == ("cone 1", False) and "refused" in c.answers[-1][2]
    assert c.moves == [] and c.homes == []                   # nothing moved before the refusal
    # a goto without homing is not refused: it does not home
    GUI.App.on_link_message(c, {"type": "goto", "label": "point 2", "x": 20, "y": 80, "z": 80})
    assert c.answers[-1][:2] == ("point 2", True) and c.homes == []
    # confirmed in the holder: homes again
    dock.set_sensor_on_head(False, "confirmed")
    GUI.App.link_home(c, {"z": 80.0, "label": "home"})
    assert c.answers[-1][:2] == ("home", True) and c.homes == [True]


def test_calibrator_refuses_pickup_when_unknown_and_a_broken_pickup_leaves_it_unknown(calibrator, monkeypatch):
    GUI, c = calibrator.GUI, calibrator
    dock.state_path().write_text("{", encoding="utf-8")
    GUI.App.link_dock(c, "dock_pickup")
    assert c.answers[-1][:2] == ("sensor pickup", False) and "may already be on the head" in c.answers[-1][2]
    assert c.moves == []
    dock.set_sensor_on_head(False, "confirmed")              # the way out: confirmed in its holder

    def broken_run(plan, move):
        move(z=plan[0].z)
        raise RuntimeError("link lost")
    monkeypatch.setattr(dock, "run", broken_run)
    GUI.App.link_dock(c, "dock_pickup")
    assert c.answers[-1][:2] == ("sensor pickup", False) and "unknown" in c.answers[-1][2]
    assert dock.state() == dock.UNKNOWN                      # half a pickup: not known where the sensor is
    monkeypatch.setattr(dock, "run", lambda plan, move: None)
    dock.set_sensor_on_head(False, "confirmed")
    c.gauge.levels = [0.0, 150.0]
    GUI.App.link_dock(c, "dock_pickup")
    assert c.answers[-1][:2] == ("sensor pickup", True) and dock.state() == dock.ON_HEAD


# ---------------- the load cell decides whether the sensor was picked up ----------------

def test_pickup_counts_only_with_more_than_the_detect_change_on_the_load_cell(calibrator, monkeypatch):
    GUI, c = calibrator.GUI, calibrator
    monkeypatch.setattr(dock, "run", lambda plan, move: None)
    limit = machine_settings.load().dock.pickup_detect_g
    for before, after in ((500.0, 499.0 + limit), (500.0, 501.0 - limit)):   # 1 g short either way
        dock.set_sensor_on_head(False, "confirmed")
        c.gauge.levels = [before, after]
        GUI.App.link_dock(c, "dock_pickup")
        assert c.answers[-1][:2] == ("sensor pickup", False) and "NOT picked up" in c.answers[-1][2]
        st, reason = dock.read_state()
        assert st == dock.UNKNOWN and "probably still in its holder" in reason   # asked next time
    for before, after in ((500.0, 501.0 + limit), (500.0, 380.0)):   # the sign depends on the wiring
        dock.set_sensor_on_head(False, "confirmed")
        c.gauge.levels = [before, after]
        GUI.App.link_dock(c, "dock_pickup")
        assert c.answers[-1][:2] == ("sensor pickup", True) and dock.state() == dock.ON_HEAD
        assert "load cell" in c.answers[-1][2]


def test_pickup_without_fresh_load_cell_data_does_not_move(calibrator):
    GUI, c = calibrator.GUI, calibrator
    dock.set_sensor_on_head(False, "confirmed")
    c.gauge.problem = "Load cell data lost."
    GUI.App.link_dock(c, "dock_pickup")
    assert c.answers[-1][:2] == ("sensor pickup", False) and "Load cell data lost" in c.answers[-1][2]
    assert c.moves == [] and dock.state() == dock.IN_HOLDER


def test_pickup_waits_for_load_cell_data_that_is_just_starting(calibrator, monkeypatch):
    """2026-12-08: Print and measure started the calibrator and asked the pickup 0.01 s after the
    metrics were switched on: refused, the whole run stopped. Now it waits for the data."""
    from types import SimpleNamespace

    GUI, c = calibrator.GUI, calibrator
    elapsed = 0.0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(GUI, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep))
    dock.set_sensor_on_head(False, "confirmed")
    asked = {"n": 0}

    def starting(max_age_s):                    # no data the first few looks, then the stream runs
        asked["n"] += 1
        return "No load cell data received (UDP metrics from the printer)." if asked["n"] <= 3 else None
    c.gauge.telemetry_problem = starting
    GUI.App.link_dock(c, "dock_pickup")
    assert c.answers[-1][:2] == ("sensor pickup", True), c.answers[-1]
    assert c.moves and dock.state() == dock.ON_HEAD


def test_pickup_verdict():
    assert dock.pickup_verdict(10.0, 100.0, 80.0) == (True, 90.0)
    assert dock.pickup_verdict(10.0, 90.0, 80.0) == (False, 80.0)
