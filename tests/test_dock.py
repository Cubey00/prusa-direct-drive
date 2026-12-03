"""Sensor holder: the pickup route, the state file and the homing guard."""
import pytest

import dock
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
    assert m[0].x == D.park[0] and m[0].y is None              # X first, parallel to the door
    assert m[1].y == D.park[1] and m[1].x is None              # only then Y
    assert not D.in_keepout(m[0].x)
    assert all(s.z is None for s in m)
    m = moves(dock.park_plan(D, (D.pickup[0], D.pickup[1], 80.0)))   # still at the pickup spot
    assert m[0].y == D.lineup_y and m[0].x is None and m[1].x == D.park[0]


def test_state_file_and_homing_guard(monkeypatch):
    assert not dock.sensor_on_head()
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
    assert m[2].y == max(D.park[1], D.lineup_y)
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
