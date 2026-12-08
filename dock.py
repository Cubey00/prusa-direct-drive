"""Sensor holder ("dock") on the front-left of the frame: the head picks the sensor up magnetically.

After a print the head is still homed, so it fetches the sensor without homing again: homing with
the sensor on is dangerous, because the printer homes Y TOWARDS THE DOOR first (firmware
HOME_Y_BEFORE_X) and would drive the sensor into the front, or the empty head into the holder when
it stands in front of it ([dock] keepout_x). The sensor goes back into the holder by hand: the
magnets don't let go by themselves.

This module keeps whether the sensor is on the head, in its holder or unknown (a small JSON file
shared by the path programmer and the calibrator, so gantry_controls can refuse homing) and plans
the moves; the
calibrator (GUI.py) runs them over USB. Pure logic, no Qt or serial. The state fails closed: a
missing or damaged file is UNKNOWN, which refuses homing and the pickup until a person confirms
where the sensor is; a state that cannot be saved raises DockStateError instead of being ignored.
"""
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

ENV_VAR = "PRINTERPROJECT_DOCK_STATE"
DEFAULT_STATE = Path(__file__).with_name("dock_state.json")       # ignored by git: per printer


# The three states. UNKNOWN is the fail-closed default: a missing file (a new laptop, or the file was
# deleted), a file that cannot be read or parsed, and a pickup that did not finish all count as
# unknown, and unknown blocks homing and the pickup just like "on the head" blocks homing.
ON_HEAD = "on_head"
IN_HOLDER = "in_holder"
UNKNOWN = "unknown"


class DockStateError(RuntimeError):
    """The dock state could not be saved: the app no longer knows where the sensor is."""


def state_path():
    return Path(os.environ.get(ENV_VAR) or DEFAULT_STATE)


def read_state():
    """(state, reason): state is ON_HEAD, IN_HOLDER or UNKNOWN; reason says why it is unknown
    (empty when known). Never raises: any doubt is UNKNOWN."""
    path = state_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return UNKNOWN, f"there is no record of where the sensor is yet ({path.name} does not exist)"
    except OSError as e:
        return UNKNOWN, f"the record of where the sensor is ({path}) cannot be read: {e}"
    try:
        data = json.loads(text)
    except ValueError:
        return UNKNOWN, f"the record of where the sensor is ({path}) is damaged"
    on = data.get("sensor_on_head") if isinstance(data, dict) else None
    if on is True:
        return ON_HEAD, ""
    if on is False:
        return IN_HOLDER, ""
    how = data.get("how") if isinstance(data, dict) else ""
    return UNKNOWN, (f"the last record says: {how}" if how else
                     f"the record of where the sensor is ({path}) holds no clear state")


def state():
    return read_state()[0]


def sensor_on_head():
    """True only while the app knows the sensor is on the head (after "Pick up sensor head").
    Unknown is NOT on the head: use homing_allowed() / homing_refusal() to decide about homing."""
    return state() == ON_HEAD


def sensor_in_holder():
    """True only when someone confirmed the sensor is in its holder (or nobody picked it up since)."""
    return state() == IN_HOLDER


def homing_refusal():
    """None when homing is allowed (sensor known to be in its holder), else the message to show."""
    st, reason = read_state()
    if st == IN_HOLDER:
        return None
    if st == ON_HEAD:
        return HOMING_REFUSED
    return unknown_text(reason, "homing is refused")


def unknown_text(reason, what):
    return (f"The app does not know where the tactile sensor is ({reason}): {what}. The printer homes Y "
            "towards the door first and would drive a sensor on the head into the front of the printer. "
            + RESOLVE_UNKNOWN)


RESOLVE_UNKNOWN = ("Look at the printer and tell the app where the sensor is: confirm that it is in its holder "
                   "when the app asks (the question before a print, HOME AXES in the calibrator window, or "
                   "\"Pick up sensor head\" in the Measure box, which asks where the sensor is).")


def set_state(st, how=""):
    """Record the sensor state. Written atomically (temporary file + replace), so a crash never
    leaves half a file. Raises DockStateError when it cannot be saved: callers must not go on as if
    the new state were known."""
    if st not in (ON_HEAD, IN_HOLDER, UNKNOWN):
        raise ValueError(f"unknown dock state {st!r}")
    on = {ON_HEAD: True, IN_HOLDER: False, UNKNOWN: None}[st]
    data = {"sensor_on_head": on, "state": st, "since": time.strftime("%Y-%m-%d %H:%M:%S"), "how": how}
    path = state_path()
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise DockStateError(f"Could not save where the sensor is ({path}): {e}. Until this is fixed the app "
                             "treats the sensor position as unknown and refuses homing.") from e


def set_sensor_on_head(on, how=""):
    """True: on the head; False: in its holder. Raises DockStateError when it cannot be saved."""
    set_state(ON_HEAD if on else IN_HOLDER, how)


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


def pickup_verdict(before_g, after_g, threshold_g):
    """Did the head take the sensor? The load cell carries the sensor's weight once it hangs on
    the head, so its reading (head standing still) changes by more than threshold_g between before
    and after the pickup. Either sign counts (which way the reading goes depends on the load cell
    wiring). Returns (picked_up, change_g)."""
    change = after_g - before_g
    return abs(change) > threshold_g, change


def park_plan(dock, here):
    """Head to [dock] park (right of the holder) before a print. The firmware's G28 always homes Y
    towards the door first, at whatever X the head is (HOME_Y_BEFORE_X + CODEPENDENT_XY_HOMING:
    even `G28 X` homes Y first), so the order is made here instead: along the door (X) to the
    right of the holder; the G28 then homes Y towards the door at that X, then X (then Z). Straight
    back first only if the head is in front of the line-up row (e.g. still at the pickup spot).
    No move back to the park row afterwards (the user, 2026-12-07: the homing drives Y anyway),
    so [dock] park Y is not used. The bed goes down to at least the pickup height FIRST: on
    2026-12-08 an automatic calibration had left the sensor pressed on the plate (Z 50) and
    "Home and measure" dragged it 23 mm sideways until the force guard dropped the bed."""
    x, y, _ = here
    plan = [_bed_down(dock, here)]
    if y < dock.lineup_y:
        plan.append(Move(y=dock.lineup_y, speed=dock.slow_speed, why="straight back, behind the holder"))
    kx = dock.park[0]
    plan.append(Move(x=kx, speed=dock.fast_speed, why="along the door, right of the holder"))
    return plan


def _bed_down(dock, here):
    """The bed down to at least the pickup height (never up): the sensor clear of the plate, the
    cones and the holder."""
    return Move(z=max(here[2], dock.pickup[2]), why="bed down: the sensor clear of the plate")


def rehome_plan(dock, here, park=True):
    """Before G28 X Y with the sensor ON the head (after the pickup the head is often a bit off):
    the bed down to at least the pickup height (the sensor clear of the plate and the cones), then
    (park, when the head position is known) the head right of the holder as in park_plan: back
    first if in front, then X along the door. The firmware's G28 then homes Y towards the door
    at that X, clear of the holder, and then X."""
    return park_plan(dock, here) if park else [_bed_down(dock, here)]


def run(plan, move, wait=time.sleep):
    """Execute a plan: move(x=, y=, z=, speed=) for each Move (None = that axis stays)."""
    for step in plan:
        if isinstance(step, Wait):
            wait(step.seconds)
        else:
            move(x=step.x, y=step.y, z=step.z, speed=step.speed)
