"""
touch.py
Force/depth touch. The load cell data reaches the PC with a delay (UDP batching + averaging),
and the head/sample contact is stiff, so a continuous move overshoots by roughly
stiffness x speed x delay: at 2 mm/s a 5 g contact stop ended at 90-225 g. Moves are continuous
and stopped with M410 (an immediate stop in the modified firmware); don't chunk them, that makes
the motion jittery. Therefore:

1. approach: continuous move at the approach speed until the load cell sees contact, M410. If an
   expected contact height is given (the previous point's), the fast move stops SLOW_ZONE above
   it and the expected zone is searched at the search speed, so it isn't hit fast.
2. if contact was made at the approach speed: back off until the force is gone, then find contact
   again at the (slow) search speed. contact_z comes from this slow contact.
3. press: continuous at the touch speed; FORCE stops (M410) at the target force, DEPTH at `value`
   mm past contact.
Then return to the start height. Every touch keeps a trace (time, phase, Z, force) for the run log.

Telemetry: every force reading first checks that the newest load cell sample is at most
[forces] telemetry_max_age_s old (StrainGauge.force_g keeps averaging an old buffer when the UDP
stream stops). Missing or stale data before a move refuses it; during a move it halts the move
(M410) and the result gets status "telemetry_lost" with the reason; nothing moves on.

Z convention (see gantry_controls): higher Z = lower bed, so touching means decreasing Z.
Forces are in grams via StrainGauge.force_g (calibration.json scale).
"""
import math
import time
from collections import deque
from dataclasses import dataclass, asdict, field

from gantry_controls import (_lock, _send, _send_nowait, _resync_serial, _stop, _POS_RE, halt_move,
                             PrinterError, TelemetryLost, activity, require_fresh)
from machine_settings import SETTINGS
from pathprogrammer import acquisition, indentation

FAST = 16                 # samples (~50 ms at ~320 Hz) for the force reading while moving
POLL = 0.002              # s between force checks
RETURN_SPEED = 10.0       # mm/s back to the start height
REACH_TOL = 0.02          # mm: "target reached" tolerance on the metrics Z
SETTLE = 0.1              # s after the XY move before tare samples are collected
TARE_SAMPLES = 300        # ~1 s of samples, all taken while standing still
TRACE_DT = 0.02           # s between trace entries
STOP_SETTLE = 0.05        # s after M410 before the stop position is read

SEARCH_SPEED = 0.1        # mm/s: slow contact search (capped at the touch speed)
SLOW_ZONE = 0.5           # mm above/below the expected contact height searched slowly
BACKOFF = 0.3             # mm per back-off after a fast contact
MAX_BACKOFFS = 5

STEP_SETTLE = 0.15        # s after a back-off before the force is read (covers the data delay)


@dataclass
class TouchResult:
    status: str = "error"          # ok | no_contact | overload | aborted | telemetry_lost | error
    start_z: float = None
    contact_z: float = None
    end_z: float = None
    peak_g: float = 0.0
    final_g: float = None
    message: str = ""
    trace: list = field(default_factory=list)   # [t (s), phase, metrics Z, |force| (g)]
    images: list = field(default_factory=list)  # one dict per capture(): increment, target, forces, z
    false_alarms: int = 0          # creep: stops that turned out not to be contact (it went on)
    staged_moves: list = None      # staged press: one dict per move (see _press_staged), else None
    stop_reason: str = None        # staged press: one of indentation.STOP_REASONS, else None
    targets: list = None           # image press: one dict per PLANNED image target (TARGET_OUTCOMES), else None
    contact_z_source: str = None   # where contact_z came from (M114, or the streamed Z when M114 failed)
    z_source: str = None           # the same for the last stopped Z (end_z of a creep / press step)

    def to_dict(self):
        return asdict(self)


class _Abort(Exception):
    """Ends the touch with res.status already set."""


class _Tracer:
    def __init__(self, res, gauge):
        self.res, self.gauge, self.t0, self.last, self.phase = res, gauge, time.monotonic(), -1.0, "tare"

    def __call__(self, f, always=False):
        t = time.monotonic() - self.t0
        if always or t - self.last >= TRACE_DT:
            self.last = t
            self.res.trace.append([round(t, 3), self.phase, _live_z(self.gauge), round(f, 1)])


def _live_z(gauge):
    """The streamed metrics Z if it is fresh, else None (strain_gauge.StrainGauge.live_pos)."""
    live = getattr(gauge, "live_pos", None)
    return live("z") if live is not None else gauge.pos.get("z")


def _z():
    m = _POS_RE.search(_send("M114"))
    if not m:
        raise PrinterError("Could not parse M114 response")
    return float(m.group(3))


def _stopped_z(gauge, trace):
    """Z where an M410 left the bed: the printer's own M114 (the team firmware's M410 sets the
    position to where the steppers stopped). The streamed metrics Z only goes into the trace as a
    cross-check: on 2026-12-03 it had stopped updating after a print and said 224.39 for a contact
    at 52.22, and the automatic calibration then retouched at the bottom of the travel."""
    time.sleep(STOP_SETTLE)
    metric = _live_z(gauge)
    try:
        m114 = _z()
    except PrinterError:
        if metric is None:
            raise
        m114 = None
    trace.res.trace.append([round(time.monotonic() - trace.t0, 3), "stopped", metric, m114])
    # review 2026-12-14: the records said M114 also when M114 failed and the streamed Z was used
    trace.z_source = trace.res.z_source = "M114 after the stop" if m114 is not None else \
        "streamed metrics Z (M114 failed after the stop)"
    return metric if m114 is None else m114


def _force(gauge):
    """Tared force (g) of the last FAST samples; TelemetryLost when the data is missing or stale."""
    require_fresh(gauge)
    f = gauge.force_g(FAST)
    if f is None:
        raise TelemetryLost("Lost load cell data")
    return f


def _failed(res, e):
    """Status and message of a touch that ended on a PrinterError."""
    if isinstance(e, TelemetryLost):
        res.status = TelemetryLost.status
        res.message = (f"{e} The bed was stopped (or not moved) and goes no further; check the network "
                       "cable and that the printer sends its metrics, then try again.")
    else:
        res.status = "aborted" if _stop.is_set() else "error"
        res.message = str(e)


def _wait_for_data(gauge, timeout=3.0):
    t0 = time.monotonic()
    while not gauge.can_tare():
        if time.monotonic() - t0 > timeout:
            raise TelemetryLost("No load cell data")
        time.sleep(0.05)


def _check(gauge, res, max_force_g, cancel, trace):
    """|force| now; raises _Abort on stop/overload, TelemetryLost on missing/stale data (checked
    first: a force guard that stopped all motion because of the lost data then still names it)."""
    require_fresh(gauge)
    if _stop.is_set() or (cancel is not None and cancel.is_set()):
        res.status = "aborted"
        raise _Abort
    f = abs(_force(gauge))
    res.peak_g = max(res.peak_g, f)
    trace(f)
    if f > max_force_g:
        res.status = "overload"
        raise _Abort
    return f


def _move_watch(gauge, res, from_z, to_z, speed, stop_when, max_force_g, cancel, trace, phase):
    """Continuous move from_z -> to_z, watched: M410 on a hit, M400 when reached.
    Returns 'hit' or 'reached'. Raises _Abort on overload/stop and TelemetryLost on missing/stale
    load cell data (after halting the move: M410)."""
    trace.phase = phase
    require_fresh(gauge)                # no move at all on data that is already missing/stale
    # the printer sends the G1 'ok' only when the move is done: don't wait for it, watch instead
    _send_nowait(f"G1 Z{to_z:.4f} F{speed * 60:.2f}")
    deadline = time.monotonic() + abs(from_z - to_z) / speed + 1.0
    try:
        while True:
            f = _check(gauge, res, max_force_g, cancel, trace)
            if stop_when(f):
                trace(f, always=True)
                halt_move()
                return "hit"
            z = _live_z(gauge)
            if (z is not None and abs(z - to_z) <= REACH_TOL) or time.monotonic() > deadline:
                _resync_serial(timeout=120)     # drops the G1 'ok', returns once the move is done
                _send("M400", timeout=120)
                return "reached"
            time.sleep(POLL)
    except (_Abort, TelemetryLost):
        if not _stop.is_set():          # a motionstop halts the move itself
            halt_move()
        raise


def _settled_force(gauge, res, max_force_g, cancel, trace):
    """|force| once the bed stands still and the delayed data has caught up."""
    end = time.monotonic() + STEP_SETTLE
    while time.monotonic() < end:
        _check(gauge, res, max_force_g, cancel, trace)
        time.sleep(POLL)
    if not gauge.wait_samples(FAST, timeout=2.0):
        raise TelemetryLost("Lost load cell data: no new samples for 2 s.")
    f = abs(_force(gauge))
    res.peak_g = max(res.peak_g, f)
    trace(f, always=True)
    return f


def _approach(gauge, res, start_z, limit_z, approach_speed, search_speed, contact_g, max_force_g,
              expect_z, cancel, trace, on_status):
    """Returns the contact Z, found at the search speed."""
    contact = lambda f: f >= contact_g
    segments = [(limit_z, approach_speed)]
    if expect_z is not None and limit_z < expect_z + SLOW_ZONE < start_z:
        lo = max(expect_z - SLOW_ZONE, limit_z)
        segments = [(expect_z + SLOW_ZONE, approach_speed), (lo, search_speed), (limit_z, approach_speed)]
    z = start_z
    for to_z, speed in segments:
        if to_z >= z:
            continue
        phase = "approach" if speed > search_speed else "search"
        if _move_watch(gauge, res, z, to_z, speed, contact, max_force_g, cancel, trace, phase) == "hit":
            break
        z = to_z
    else:
        res.status, res.message = "no_contact", f"No contact within {start_z - limit_z:g} mm"
        raise _Abort
    if speed <= search_speed:
        return _stopped_z(gauge, trace)

    # contact at approach speed: back off and find it again slowly
    on_status("Contact at approach speed, backing off to find it slowly")
    trace.phase = "backoff"
    z = None
    for _ in range(MAX_BACKOFFS):
        z = min((_stopped_z(gauge, trace) if z is None else z) + BACKOFF, start_z)
        _send(f"G1 Z{z:.4f} F{RETURN_SPEED * 60:.0f}")
        _send("M400", timeout=60)
        if _settled_force(gauge, res, max_force_g, cancel, trace) < contact_g:
            break
    else:
        res.status, res.message = "error", "Force stays above the contact threshold after backing off"
        raise _Abort
    if _move_watch(gauge, res, z, limit_z, search_speed, contact, max_force_g, cancel, trace,
                   "search") != "hit":
        res.status, res.message = "no_contact", "Contact lost during the slow search"
        raise _Abort
    return _stopped_z(gauge, trace)


def _press_force(gauge, res, target_g, speed, limit_z, max_force_g, cancel, trace):
    """Continuous press at the touch speed, M410 at target_g. Returns the final Z."""
    if _move_watch(gauge, res, res.contact_z, limit_z, speed, lambda f: f >= target_g, max_force_g,
                   cancel, trace, "press") != "hit":
        res.status, res.message = "no_contact", f"{target_g:g} g not reached within travel limit"
        raise _Abort
    return _stopped_z(gauge, trace)


FORCE_BASIS = ("|force| = mean of the newest touch.FAST load cell samples (~50 ms), read right after the "
               "bed settled (before) and after the frame was back (after); t = when the newest sample reached "
               "the host (StrainGauge.last_sample_at, else the reading time). The printer's metrics latency "
               "is not included")


def _acq_now():
    """The acquisition clock (pathprogrammer/acquisition.py: time.perf_counter()). Review 2026-12-14:
    these records used time.monotonic() while saying perf_counter; on Windows those are different
    clocks."""
    return time.perf_counter()


def _sample_t(gauge):
    """Acquisition-clock time of the newest load cell sample (its arrival), else now."""
    t = getattr(gauge, "last_sample_pc", None)
    return float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else _acq_now()


def _window_stats(gauge, n0):
    """|force| statistics of the individual samples that arrived since the sample count was n0, or None
    (a gauge without a sample count / buffer, or no new samples)."""
    n1 = getattr(gauge, "_count", None)
    if not isinstance(n0, int) or not isinstance(n1, int) or n1 <= n0 or not hasattr(gauge, "recent"):
        return None
    try:
        values = [abs(gauge.grams(v - gauge.offset)) for v in gauge.recent(n1 - n0)]
    except (AttributeError, TypeError):
        return None
    return acquisition.stats(values, "individual load cell samples that reached the host between the "
                                     "request and the frame (arrival order; printer latency not included)")


def _image_stop(gauge, res, k, target, z, max_force_g, cancel, trace, capture, *, moved_at=None,
                z_commanded=None):
    """Bed stands still (M410 done): settle, expose, settle again. force_g = mean of before/after (as
    before S07); the acquisition record holds the facts behind it (acquisition.py), no verdict.
    capture(k, target) blocks until the frame is back; it may return a dict with what the camera said
    (start_after_request, exposure_us, camera: device timestamp...)."""
    trace.phase = "image"
    before = _settled_force(gauge, res, max_force_g, cancel, trace)
    t_before = _sample_t(gauge)
    n0 = getattr(gauge, "_count", None)
    requested = _acq_now()
    info = capture(k, target)               # blocks for the exposure; the bed does not move
    completed = _acq_now()
    window = _window_stats(gauge, n0)
    try:
        after = _settled_force(gauge, res, max_force_g, cancel, trace)
    except (PrinterError, _Abort) as e:
        # review 2026-12-14: the frame is taken; keep it in the record with the reason the force
        # after it is missing, then end the touch as before
        res.images.append({"increment": k, "target": target, "force_before_g": round(before, 2),
                           "force_after_g": None, "force_g": None,
                           "force_after_note": f"no force after the frame: {e or res.message or res.status}",
                           "z": z, "t": round(time.monotonic() - trace.t0, 3)})
        raise
    t_after = _sample_t(gauge)
    info = info if isinstance(info, dict) else {}
    camera = {"exposure_us": info.get("exposure_us"), **(info.get("camera") or {})} if info else None
    rec = acquisition.record(
        source="point_executor", requested=requested, completed=completed, completed_event="frame_received",
        force_before=acquisition.Sample(before, t_before),
        force_after=acquisition.Sample(after, t_after), force_basis=FORCE_BASIS,
        force_window=window, move_ended=moved_at, move_ended_basis="M410 / M400 done and M114 answered",
        start_after_request=bool(info.get("start_after_request")), camera=camera,
        z_commanded=z_commanded, z_reported=z, z_reported_source=getattr(trace, "z_source", "M114 after the stop"),
        contact_z=res.contact_z, contact_z_source=f"slow contact search of this touch ({res.contact_z_source or 'M114'})")
    res.images.append({"increment": k, "target": target, "force_before_g": round(before, 2),
                       "force_after_g": round(after, 2), "force_g": round((before + after) / 2, 2),
                       "z": z, "t": round(time.monotonic() - trace.t0, 3), "acquisition": rec})


# res.targets[].outcome: what happened to each planned image target (review 2026-12-14: skipped and
# clamped targets left no trace in the data).
#   captured       pressed to the target and imaged there
#   passed         force mode: the force was already past the target (overshoot), no image for it
#   travel_limit   the target lies beyond the travel limit: imaged at the limit (image set) or not at all
#   not_attempted  the touch ended (error, STOP, telemetry) before this target
#   interrupted    the touch ended while this target was being pressed or imaged
TARGET_OUTCOMES = ("captured", "passed", "travel_limit", "not_attempted", "interrupted")


def _press_images(gauge, res, mode, value, step, speed, limit_z, max_force_g, cancel, trace, capture,
                  on_status):
    """Press as a series of continuous moves, each stopped with M410 at the next image target
    (not chunked into small steps: one G1 per image). Returns the final Z. Every planned target gets
    an entry in res.targets with its outcome (TARGET_OUTCOMES) and what was achieved."""
    n = int(value / step + 1e-9)
    targets = [(k, k * step) for k in range(1, n + 1)]
    unit = "g" if mode == "force" else "mm"
    res.targets = [{"increment": k, "requested": round(t, 6), "unit": unit, "outcome": "not_attempted",
                    "reason": None, "image": False, "achieved_force_g": None, "achieved_z": None,
                    "achieved_depth_mm": None} for k, t in targets]
    z = res.contact_z
    at_limit = False
    for (k, target), entry in zip(targets, res.targets):
        if at_limit:            # depth mode: the travel limit was reached at an earlier target
            entry.update(outcome="travel_limit", reason=f"travel limit Z{limit_z:.3f} already reached")
            continue
        if mode == "force":
            f_now = abs(_force(gauge))
            if f_now >= target and res.images:        # overshoot already passed it
                on_status(f"Image target {target:g} g skipped (already passed)")
                entry.update(outcome="passed", achieved_force_g=round(f_now, 2), achieved_z=z,
                             reason=f"force already {f_now:.1f} g before pressing to this target")
                continue
            stop = lambda f, t=target: f >= t
            to_z = limit_z
        else:
            stop = lambda f: False
            want = res.contact_z - target
            to_z = max(want, limit_z)
            if want < limit_z - 1e-9:
                at_limit = True
                if z - limit_z <= REACH_TOL:          # already there: a second image would repeat this Z
                    entry.update(outcome="travel_limit", achieved_z=z,
                                 reason=f"travel limit Z{limit_z:.3f} reached before this target")
                    continue
        entry["outcome"] = "interrupted"            # until it is done
        r = _move_watch(gauge, res, z, to_z, speed, stop, max_force_g, cancel, trace, "press")
        if mode == "force" and r != "hit":
            res.status, res.message = "no_contact", f"{target:g} g not reached within travel limit"
            entry.update(outcome="travel_limit", reason=res.message, achieved_force_g=round(abs(_force(gauge)), 2))
            raise _Abort
        if r == "hit":
            z = _stopped_z(gauge, trace)
        else:
            z, trace.z_source = _z(), "M114 after the move"
        _image_stop(gauge, res, k, target, z, max_force_g, cancel, trace, capture, moved_at=_acq_now(),
                    z_commanded=None if mode == "force" else to_z)
        entry.update(outcome="travel_limit" if at_limit else "captured", image=True,
                     achieved_force_g=res.images[-1]["force_g"], achieved_z=z,
                     achieved_depth_mm=round(res.contact_z - z, 4) if z is not None else None,
                     reason=f"imaged at the travel limit Z{limit_z:.3f}, short of the target" if at_limit else None)
    # the remainder up to `value` (value not a multiple of step)
    if mode == "force":
        if abs(_force(gauge)) < value:
            if _move_watch(gauge, res, z, limit_z, speed, lambda f: f >= value, max_force_g, cancel,
                           trace, "press") != "hit":
                res.status, res.message = "no_contact", f"{value:g} g not reached within travel limit"
                raise _Abort
            z = _stopped_z(gauge, trace)
    else:
        target_z = max(res.contact_z - value, limit_z)
        if z - target_z > REACH_TOL:
            _move_watch(gauge, res, z, target_z, speed, lambda f: False, max_force_g, cancel, trace, "press")
            z = _z()
    return z


class RiseDetector:
    """Contact as a quick rise of the force (a peak), not a level, so load cell drift does not
    count: hit when the signed force differs `rise_g` or more from its mean over the window
    [now - 2*lag_s, now - lag_s] (before that window has data: from the first reading). A slow
    drift of d g/s moves that difference only ~1.5*lag_s*d. The rise has to last `hold_s`: a
    short spike (vibration when the motor starts, noise) is no contact, a real contact keeps
    rising. `abs_g`: hit anyway, at once, at this |force| (a contact too soft to make a quick
    rise must not press on forever)."""

    def __init__(self, gauge, rise_g=10.0, lag_s=1.0, abs_g=None, clock=None, hold_s=0.0):
        self.gauge, self.rise_g, self.lag_s, self.abs_g = gauge, rise_g, lag_s, abs_g
        self.hold_s = hold_s
        self.clock = clock or time.monotonic
        self.hist = deque()
        self.rise = 0.0          # last difference from the baseline (g)
        self.base = None         # the baseline (g) of the last reading
        self.since = None        # when the rise went over rise_g (None: it is under)

    def reset(self):
        """Start again (after a false alarm: the spike must not end up in the baseline)."""
        self.hist.clear()
        self.since = None

    def __call__(self, _abs_f=None):
        f = _force(self.gauge)
        t = self.clock()
        h = self.hist
        h.append((t, f))
        while h and h[0][0] < t - 2 * self.lag_s - 0.5:
            h.popleft()
        base = [v for tt, v in h if t - 2 * self.lag_s <= tt <= t - self.lag_s]
        b = sum(base) / len(base) if base else h[0][1]
        self.base, self.rise = b, f - b
        if self.abs_g is not None and abs(f) >= self.abs_g:
            return True
        if abs(self.rise) < self.rise_g:
            self.since = None
            return False
        if self.since is None:
            self.since = t
        return t - self.since >= self.hold_s

    def still_contact(self, f, frac=0.5):
        """After the stop: does the settled force `f` still stand `frac` of rise_g away from the
        baseline from before the rise? A spike has died away by then, a contact has not."""
        if self.abs_g is not None and abs(f) >= self.abs_g:
            return True
        return self.base is not None and abs(f - self.base) >= frac * self.rise_g


MAX_FALSE_ALARMS = 10     # creep: more stops that were not contact than this = a noisy signal


def _confirm(gauge, res, detector, verify_s, max_force_g, cancel, trace):
    """After an M410 on a rise: wait verify_s with the bed still, then is the force still up?"""
    end = time.monotonic() + verify_s
    while time.monotonic() < end:
        _check(gauge, res, max_force_g, cancel, trace)
        time.sleep(POLL)
    if not gauge.wait_samples(FAST, timeout=2.0):
        raise TelemetryLost("Lost load cell data: no new samples for 2 s.")
    f = _force(gauge)
    trace(abs(f), always=True)
    return detector.still_contact(f)


CREEP_SPEED = 0.1         # mm/s: "very slowly" towards the object (Measure)
CREEP_FAST_SPEED = 2.0    # mm/s for the part that is known to be free (above the expected contact)


def creep_to_contact(gauge, contact_g=5.0, max_force_g=450.0, max_travel=15.0, fast_mm=0.0,
                     speed=CREEP_SPEED, fast_speed=CREEP_FAST_SPEED, cancel=None, on_status=print,
                     rise_g=None, rise_s=1.0, abs_g=None, hold_s=0.0, verify_s=0.0,
                     max_false_alarms=None, min_z=None):
    """Bed up very slowly until the load cell feels contact, then stop (M410) and STAY there:
    the sensor just touches the object. fast_mm: the first part of the way that is known to be
    free (e.g. 1.5 of the 3 mm hover gap) goes at fast_speed. Tares right before moving.
    Contact: with rise_g, a quick rise of rise_g within ~rise_s s that lasts hold_s (RiseDetector:
    drift and short spikes do not count; abs_g stops it anyway); without, |force| >= contact_g.
    With rise_g the fast part (known free) only stops at abs_g: a spike there is no contact.
    verify_s: after a stop, wait this long and check the force is still up (still_contact); if
    not it was a false alarm and the bed goes on (at most max_false_alarms times).
    Returns a TouchResult (status ok / no_contact / overload / aborted / error;
    contact_z = end_z = where it stopped, final_g the force there)."""
    res = TouchResult()
    trace = _Tracer(res, gauge)
    with _lock, activity("touching the object (slow approach)"):
        try:
            _wait_for_data(gauge)
            _send("G90")
            _send("M400", timeout=120)
            res.start_z = _z()
            time.sleep(SETTLE)
            if not gauge.tare_fresh(TARE_SAMPLES):
                raise TelemetryLost("No fresh load cell data for the tare.")
            limit_z = res.start_z - max_travel
            if min_z is not None:
                # Round the fitted floor toward clearance at the G-code Z precision.
                limit_z = max(limit_z, math.ceil(min_z * 10000) / 10000)
                max_travel = res.start_z - limit_z
                if max_travel <= REACH_TOL:
                    raise PrinterError("Contact search refused: the head is already at the clearance limit.")
                # The reported head may already be lower than the commanded hover. In that case
                # the nominal fast segment is no longer known clear.
                fast_mm = 0.0
            if max_false_alarms is None:
                max_false_alarms = MAX_FALSE_ALARMS
            if rise_g:
                detector = RiseDetector(gauge, rise_g, rise_s, abs_g, hold_s=hold_s)
                contact = detector
                hard = abs_g if abs_g is not None else max_force_g
                free = lambda f: f >= hard             # known-free part: only a real push stops it
            else:
                detector = None
                contact = free = lambda f: f >= contact_g
            z = res.start_z
            fast_mm = max(0.0, min(fast_mm, max_travel))
            segments = ([(res.start_z - fast_mm, fast_speed, free)] if fast_mm > 0 else []) \
                + [(limit_z, speed, contact)]
            hit = False
            for to_z, v, stop_when in segments:
                on_status(f"Up at {v:g} mm/s ...")
                while z > to_z + REACH_TOL:
                    if _move_watch(gauge, res, z, to_z, v, stop_when, max_force_g, cancel, trace,
                                   "approach" if v > speed else "search") != "hit":
                        z = to_z
                        break
                    if detector is None or stop_when is free or verify_s <= 0 \
                            or _confirm(gauge, res, detector, verify_s, max_force_g, cancel, trace):
                        hit = True
                        break
                    # a spike, not the object: go on from where it stopped
                    res.false_alarms += 1
                    if res.false_alarms > max_false_alarms:
                        res.status = "error"
                        res.message = (f"The load cell signal is too noisy: {res.false_alarms} false "
                                       "contacts. Check the sensor and the cable, then try again.")
                        return res
                    on_status(f"False contact ignored ({res.false_alarms}), going on ...")
                    z = _stopped_z(gauge, trace)
                    detector.reset()
                if hit:
                    break
            if not hit:
                res.status, res.message = "no_contact", f"No contact within {max_travel:g} mm"
                return res
            res.contact_z = res.end_z = _stopped_z(gauge, trace)
            res.contact_z_source = getattr(trace, "z_source", None)
            res.final_g = _settled_force(gauge, res, max_force_g, cancel, trace)
            res.status = "ok"
            return res
        except _Abort:
            return res
        except PrinterError as e:
            _failed(res, e)
            return res


def _press_staged(gauge, res, staged, stop_g, max_force_g, speed, cancel, trace, min_z):
    """Approach the requested indentation from above, using settled force between moves.
    Every move goes into res.staged_moves and res.stop_reason says why it ended (indentation.STOP_REASONS)."""
    contact_z, contact_force = staged["contact_z"], staged["contact_force_g"]
    target_mm = staged["target_mm"]
    min_z = math.ceil(min_z * 10000) / 10000  # round toward clearance at the G-code resolution
    res.end_z = res.start_z
    res.staged_moves = []
    for stage in range(indentation.MAX_CORRECTIONS + 2):     # the last pass only judges the last move
        res.final_g = _check(gauge, res, max_force_g, cancel, trace)
        if res.final_g >= stop_g:
            res.status, res.message = "limit", f"Stopped: the force reached {stop_g:g} g."
            res.stop_reason = "force_limit"
            return
        travel_mm = max(0.0, contact_z - res.end_z)
        remaining_mm = target_mm - indentation.depth(travel_mm, res.final_g, contact_force)
        if stage == 0:
            # First command the nominal position when it is still ahead of the current Z.
            move_mm = min(target_mm - travel_mm, remaining_mm)
        elif remaining_mm <= indentation.TOLERANCE_MM:
            res.stop_reason = "within_tolerance"
            break
        elif stage > indentation.MAX_CORRECTIONS:
            res.stop_reason = "corrections_used_up"
            break
        else:
            move_mm = remaining_mm
        target_z = round(max(min_z, res.end_z - min(1.0, move_mm)), 4)
        if target_z >= res.end_z:
            if stage == 0:
                continue
            res.stop_reason = "travel_floor" if res.end_z - min(1.0, move_mm) < min_z else "no_move_left"
            break
        start_z = res.end_z
        hit = _move_watch(gauge, res, res.end_z, target_z, speed, lambda f: f >= stop_g, max_force_g,
                          cancel, trace, "press")
        res.end_z = _stopped_z(gauge, trace) if hit == "hit" else _z()
        res.final_g = _settled_force(gauge, res, max_force_g, cancel, trace)
        end_travel = max(0.0, contact_z - res.end_z)
        estimate = indentation.depth(end_travel, res.final_g, contact_force)
        res.staged_moves.append({
            "move": len(res.staged_moves) + 1,
            "kind": "nominal" if stage == 0 else "correction",
            "estimated_before_mm": round(target_mm - remaining_mm, 4),
            "start_z": round(start_z, 4), "commanded_z": target_z, "end_z": round(res.end_z, 4),
            "z_travel_mm": round(end_travel, 4), "settled_force_g": round(res.final_g, 2),
            "estimated_mm": None if estimate is None else round(estimate, 4),
            "force_limit_hit": hit == "hit"})
        if res.final_g > max_force_g:
            res.status, res.message = "overload", f"Too much force ({res.final_g:.0f} g)."
            res.stop_reason = "overload"
            return
        if hit == "hit" or res.final_g >= stop_g:
            res.status, res.message = "limit", f"Stopped: the force reached {stop_g:g} g."
            res.stop_reason = "force_limit"
            return
    res.status = "ok"


def _staged_stop(res, staged):
    """A staged press that ended on an exception: its status is the stop reason."""
    if staged is not None and res.stop_reason is None:
        res.stop_reason = res.status if res.status in indentation.STOP_REASONS else "error"


def press_step(gauge, step_mm=0.1, stop_g=300.0, max_force_g=450.0, speed=CREEP_SPEED, cancel=None, *,
               min_z=None, staged=None):
    """Measure: bed `step_mm` further up (the sensor presses deeper), M410 as soon as |force|
    reaches stop_g. Refused when the force is already at stop_g. The bed stays where it ends.
    Returns a TouchResult: status ok (whole step) / limit (stopped at stop_g) / overload /
    aborted / error; start_z, end_z and final_g (settled |force|) filled in. With a staged
    target and a travel floor, use bounded corrections within this same guarded operation."""
    res = TouchResult()
    trace = _Tracer(res, gauge)
    with _lock, activity("pressing a step deeper"):
        try:
            _wait_for_data(gauge)
            _send("G90")
            _send("M400", timeout=60)
            res.start_z = _z()
            if staged is not None:
                _press_staged(gauge, res, staged, stop_g, max_force_g, speed, cancel, trace, min_z)
                return res
            target = res.start_z - step_mm
            if min_z is not None and float(f"{target:.4f}") < min_z - 1e-10:
                raise PrinterError("Indentation refused: this step crosses the calibrated clearance limit.")
            f0 = abs(_force(gauge))
            if f0 >= stop_g:
                res.status, res.end_z, res.final_g = "limit", res.start_z, f0
                res.message = f"The force is already {f0:.0f} g (limit {stop_g:g} g): not going further."
                return res
            if _move_watch(gauge, res, res.start_z, target, speed, lambda f: f >= stop_g, max_force_g,
                           cancel, trace, "press") == "hit":
                res.end_z = _stopped_z(gauge, trace)
                res.status = "limit"
                res.message = f"Stopped: the force went above {stop_g:g} g."
            else:
                res.end_z = _z()
                res.status = "ok"
            res.final_g = _settled_force(gauge, res, max_force_g, cancel, trace)
            return res
        except _Abort:
            _staged_stop(res, staged)
            return res
        except PrinterError as e:
            _failed(res, e)
            _staged_stop(res, staged)
            return res


def touch(gauge, mode, value, touch_speed, approach_speed=2.0, contact_g=5.0, max_force_g=450.0,
          max_travel=15.0, hold=0.1, expect_z=None, search_speed=SEARCH_SPEED, cancel=None,
          on_status=print, image_step=0.0, capture=None):
    """mode: "force" (value in g) or "depth" (value in mm past contact). Speeds in mm/s.
    expect_z: expected contact height (e.g. the previous point's), searched slowly; None = unknown.
    cancel: optional threading.Event that aborts the touch (M410, then the return).
    image_step (g or mm like value) with capture(k, target): the press stops every image_step for an
    exposure, the bed standing still (res.images lists them, each with its acquisition record).
    0 or no capture = a plain press.
    Starts from the current Z and returns there, also when cancelled; not during a motionstop."""
    mode = getattr(mode, "value", mode)
    search_speed = min(search_speed, touch_speed)
    res = TouchResult()
    trace = _Tracer(res, gauge)
    with _lock, activity("a touch from the run"):
        try:
            _wait_for_data(gauge)
            _send("G90")
            _send("M400", timeout=120)      # XY move fully finished before the zero is taken
            res.start_z = _z()
            time.sleep(SETTLE)              # let the cable load and vibrations settle
            # zero from samples taken only after the head stopped: XY moves shift the cable
            # load on the gauge, so anything older pollutes the tare
            if not gauge.tare_fresh(TARE_SAMPLES):
                raise TelemetryLost("No fresh load cell data for the tare.")
            limit_z = res.start_z - max_travel

            res.contact_z = _approach(gauge, res, res.start_z, limit_z, approach_speed, search_speed,
                                      contact_g, max_force_g, expect_z, cancel, trace, on_status)
            res.contact_z_source = getattr(trace, "z_source", None)
            on_status(f"Contact at Z{res.contact_z:.3f}")

            if image_step > 0 and capture is not None:
                res.end_z = _press_images(gauge, res, mode, value, image_step, touch_speed, limit_z,
                                          max_force_g, cancel, trace, capture, on_status)
            elif mode == "force":
                res.end_z = _press_force(gauge, res, value, touch_speed, limit_z, max_force_g,
                                         cancel, trace)
            else:
                target_z = max(res.contact_z - value, limit_z)
                _move_watch(gauge, res, res.contact_z, target_z, touch_speed, lambda f: False,
                            max_force_g, cancel, trace, "depth")
                res.end_z = _z()
            res.final_g = _force(gauge)
            res.status = "ok"
            time.sleep(hold)
            return res

        except _Abort:
            return res
        except PrinterError as e:
            _failed(res, e)
            return res
        finally:
            for entry in res.targets or ():      # a touch that ended mid-target: was its frame taken?
                if entry["outcome"] == "interrupted" and any(i["increment"] == entry["increment"] for i in res.images):
                    entry["image"] = True
            trace.phase = "return"
            if res.start_z is not None and not _stop.is_set():
                try:
                    _send(f"G1 Z{res.start_z:.3f} F{RETURN_SPEED * 60:.0f}")
                    _send("M400", timeout=60)
                except PrinterError as e:
                    res.status, res.message = "error", f"Return failed: {e}"
                    on_status(res.message)
