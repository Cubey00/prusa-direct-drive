"""Sensor holder ("dock") on the front-left of the frame: the head picks the sensor up magnetically.

After a print the head is still homed, so it fetches the sensor without homing again: homing with
the sensor on is dangerous, because the printer homes Y TOWARDS THE DOOR first (firmware
HOME_Y_BEFORE_X) and would drive the sensor into the front, or the empty head into the holder when
it stands in front of it ([dock] keepout_x). The sensor goes back into the holder by hand: the
magnets don't let go by themselves.

This module keeps whether the sensor is on the head (a small JSON file shared by the path
programmer and the calibrator, so gantry_controls can refuse homing) and plans the moves; the
calibrator (GUI.py) runs them over USB. Pure logic, no Qt or serial.
"""
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

ENV_VAR = "PRINTERPROJECT_DOCK_STATE"
DEFAULT_STATE = Path(__file__).with_name("dock_state.json")       # ignored by git: per printer


def state_path():
    return Path(os.environ.get(ENV_VAR) or DEFAULT_STATE)


def _read():
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sensor_on_head():
    """True after "Pick up sensor head" until someone confirms the sensor is back in its holder."""
    return bool(_read().get("sensor_on_head", False))


def set_sensor_on_head(on, how=""):
    data = {"sensor_on_head": bool(on), "since": time.strftime("%Y-%m-%d %H:%M:%S"), "how": how}
    try:
        state_path().write_text(json.dumps(data, indent=1), encoding="utf-8")
    except OSError:
        pass


HOMING_REFUSED = ("The sensor is on the head: homing is refused. The printer homes Y towards the door "
                  "first and would drive the sensor into the front of the printer. The head still knows "
                  "where it is from the print, so no homing is needed. If it really is lost: hang the "
                  "sensor back in its holder by hand, make sure the head is right of the holder, and "
                  "confirm that when the app asks.")


@dataclass(frozen=True)
class Move:
    x: float = None
    y: float = None
    z: float = None
    speed: float = None        # mm/s for X/Y (Z uses the normal Z speed)
    why: str = ""


@dataclass(frozen=True)
class Wait:
    seconds: float
    why: str = ""


def pickup_plan(dock, here):
    """Moves from head position `here` (x, y, z) to the sensor and back out with it.
    Z first (only the bed moves; the head is still where the print parked it), then straight back
    to lineup_y if the head is in front of it, then along X (parallel to the door, so never
    sideways into the holder), forward to the pickup Y with the last slow_mm slower, a pause while
    the magnet holds, and straight back to lineup_y with the sensor."""
    px, py, pz = dock.pickup
    x, y, _ = here
    plan = [Move(z=pz, why="bed to the pickup height")]
    if y < dock.lineup_y:
        if abs(x - px) > 1.0 and dock.in_keepout(x):
            raise ValueError(f"The head (X{x:.1f} Y{y:.1f}) is in front of the line-up row but not at the "
                             f"holder: moving it could hit the holder. Move it back to Y {dock.lineup_y:g} "
                             "or more by hand (or with the jog buttons) first.")
        plan.append(Move(y=dock.lineup_y, speed=dock.slow_speed, why="straight back, behind the holder"))
    plan += [Move(x=px, speed=dock.fast_speed, why="along X, in line with the holder"),
             Move(y=py + dock.slow_mm, speed=dock.fast_speed, why="towards the sensor"),
             Move(y=py, speed=dock.slow_speed, why="last part slower: the magnet clicks the sensor on"),
             Wait(dock.settle_s, "magnet settles"),
             Move(y=py + dock.slow_mm, speed=dock.slow_speed, why="out of the holder with the sensor"),
             Move(y=dock.lineup_y, speed=dock.fast_speed, why="clear of the holder")]
    return plan


def park_plan(dock, here):
    """Head to [dock] park (right of the holder) before a print. The firmware's G28 always homes Y
    towards the door first, at whatever X the head is (HOME_Y_BEFORE_X + CODEPENDENT_XY_HOMING:
    even `G28 X` homes Y first), so the order is made here instead: first along the door (X) to
    the right of the holder, only then Y; the print's G28 then homes Y towards the door at that X,
    then X, then Z. Straight back first only if the head is in front of the line-up row (e.g.
    still at the pickup spot)."""
    x, y, _ = here
    plan = []
    if y < dock.lineup_y:
        plan.append(Move(y=dock.lineup_y, speed=dock.slow_speed, why="straight back, behind the holder"))
    kx, ky = dock.park
    plan += [Move(x=kx, speed=dock.fast_speed, why="along the door, right of the holder"),
             Move(y=max(ky, dock.lineup_y), speed=dock.fast_speed, why="to the park row")]
    return plan


def rehome_plan(dock, here, park=True):
    """Before G28 X Y with the sensor ON the head (after the pickup the head is often a bit off):
    the bed down to at least the pickup height (the sensor clear of the plate and the cones), then
    (park, when the head position is known) the head right of the holder as in park_plan: back
    first if in front, X along the door, then Y. The firmware's G28 then homes Y towards the door
    at that X, clear of the holder, and then X."""
    plan = [Move(z=max(here[2], dock.pickup[2]), why="bed down: the sensor clear of the plate")]
    return plan + (park_plan(dock, here) if park else [])


def run(plan, move, wait=time.sleep):
    """Execute a plan: move(x=, y=, z=, speed=) for each Move (None = that axis stays)."""
    for step in plan:
        if isinstance(step, Wait):
            wait(step.seconds)
        else:
            move(x=step.x, y=step.y, z=step.z, speed=step.speed)
