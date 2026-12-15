"""One acquisition record per photo: which force, timing and Z belong to an image. Pure (no Qt), used by the
Measure procedure (procedure.json, key "acquisition" of every photo) and by the point executor
(images.json, same key).

What the times mean (all host times; nothing here is a hardware exposure time):

- Clock: `acquisition.now()` = `time.perf_counter()` in seconds (key "mono_s", a monotonic
  clock) plus local wall time ("wall"). Not `time.monotonic()`: on Windows with Python 3.12 that
  ticks only every ~15.6 ms, so a force sample taken just before a capture got the same time as
  the capture and counted as "after" it. perf_counter is high resolution and system-wide on
  Windows (QueryPerformanceCounter), macOS and Linux, and the calibrator and the path programmer
  run on the same computer, so their times can be compared; a sample time that is not plausible (in the future or
  far in the past) is replaced by the host receive time and the record says so.
- requested: when the software asked for the image.
- completed: when the image data was back on the host (the camera driver returned the frame),
  or, when that is not known, when the file was saved. The exposure ended before `completed`.
- The exposure started after `requested` only where `exposure.start_after_request` is true:
  the capture drained the camera's buffered frames and discarded the frame(s) that may already
  have been exposing (CameraFeed.take_photo, PrinterHardware.snap). This is how the drivers are
  used, not a measured hardware fact: `exposure.bounds_verified` stays false until the hardware
  relaxation experiment has checked it. A camera timestamp is copied when the camera wrapper
  already has one; it is in the camera's own clock and is NOT mapped to host time.
- move_ended: when the host learned that the last movement had ended (the calibrator's
  touch_done, or M410/M400 + M114 answered). The bed stopped at or before this, so `settle_s`
  (requested - move_ended) is a lower bound of the time the bed actually stood still.

Force: a sample is (grams, host time of the sample). `before` is the newest sample at or
before `requested`, `after` the first sample at or after `completed`; `window` summarises the
samples between the two (None when the source keeps no such samples). The printer batches its
load cell metrics, so every sample time is the time the host received it; the force it shows
was measured somewhat earlier (unknown latency, see V03 in docs/project-assessment.md).

No verdict (since 2026-12-09, schema 2): the record states what was measured (force before and
after with their gaps, the change, the capture time) and never marks a photo or its force label
valid or invalid; the research group that processes the data decides. The full load cell trace
of every measured part is in procedure.json (`points[].force_trace`).

Force mode is stop-at-target: the press stops (M410) when the target force is reached and the
bed then stands still; the force is NOT regulated during the exposure (no constant-force control),
so it may relax. That is why the before/after difference is recorded.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime

SCHEMA = "prusa-direct-drive/acquisition"
SCHEMA_VERSION = 3              # 2: no valid / invalid_reason / label_force_g / limits; 3: exposure request/readback
CAMERA_SETTING_KEYS = ("exposure_us_requested", "exposure_us_applied", "gain_requested", "gain_applied",
                       "gain_unit", "settings_error", "device")

FORCE_MODE_NOTE = ("stop-at-target: the press stops (M410) when the target is reached and the bed "
                   "stands still during the exposure; the force is not regulated (no constant-force "
                   "control) and may relax")

# a sample time further than this from the receive time is not believed (other clock)
PLAUSIBLE_SAMPLE_LAG_S = 5.0



def now():
    """The acquisition clock (see the module docstring): high resolution, monotonic, system-wide."""
    return time.perf_counter()

@dataclass(frozen=True)
class Sample:
    """One force value (g) at host monotonic time t (s)."""
    g: float
    t: float


def stamp(mono=None):
    """{"mono_s", "wall"} for now (or for the given monotonic time, wall time estimated from now)."""
    now_mono = now()
    mono = now_mono if mono is None else float(mono)
    wall = datetime.fromtimestamp(time.time() - (now_mono - mono))
    return {"mono_s": round(mono, 6), "wall": wall.isoformat(timespec="milliseconds")}


def sample_time(received, sent=None):
    """Host time of a streamed sample: the time it was taken (`sent`, if plausible) else the time it
    was received. Returns (t, basis)."""
    if sent is not None:
        try:
            sent = float(sent)
        except (TypeError, ValueError):
            sent = None
    if sent is not None and math.isfinite(sent) and 0.0 <= received - sent <= PLAUSIBLE_SAMPLE_LAG_S:
        return sent, "sample"
    return received, "received"


def before(samples, t):
    """The newest sample at or before t, or None."""
    best = None
    for s in samples:
        if s.t <= t and (best is None or s.t >= best.t):
            best = s
    return best


def after(samples, t):
    """The first sample at or after t, or None."""
    best = None
    for s in samples:
        if s.t >= t and (best is None or s.t < best.t):
            best = s
    return best


def stats(values, basis):
    """n / mean / min / max of force values (g), or None without finite values."""
    gs = [float(g) for g in values if g is not None and math.isfinite(float(g))]
    if not gs:
        return None
    return {"n": len(gs), "mean_g": round(sum(gs) / len(gs), 3), "min_g": round(min(gs), 3),
            "max_g": round(max(gs), 3), "basis": basis}


def window(samples, t0, t1, basis):
    """stats() of the samples with t0 <= t <= t1 (None without samples)."""
    return stats([s.g for s in samples if t0 <= s.t <= t1], basis)


def _num(x, nd=4):
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if math.isfinite(x) else None


def record(*, source, requested, completed, completed_event, force_before, force_after,
           force_basis, force_window=None, move_ended=None, move_ended_basis=None,
           settle_configured_s=None, start_after_request=False, camera=None,
           z_commanded=None, z_reported=None, z_reported_source=None, contact_z=None,
           contact_z_source=None, notes=()):
    """The acquisition record (a JSON-ready dict). requested / completed / move_ended: host
    monotonic seconds (completed / move_ended may be None). force_before / force_after: Sample or
    None. camera: dict of what the camera wrapper reported (exposure, device timestamp), or None.
    notes: facts worth knowing about this capture (e.g. the live force was stale at the request)."""
    cam = dict(camera or {})

    def force(s, gap):
        """gap_s: seconds between this sample and the capture (positive = outside the capture window)."""
        if s is None:
            return None
        return {"g": _num(s.g, 3), "t_mono_s": _num(s.t, 6), "gap_s": _num(gap, 4)}

    drift = None
    if force_before is not None and force_after is not None:
        drift = _num(force_after.g - force_before.g, 3)
    return {
        "schema": SCHEMA, "schema_version": SCHEMA_VERSION, "source": source,
        "clock": "host time.perf_counter() s (high resolution, shared by both processes on this computer); wall = local time",
        "requested": stamp(requested),
        "completed": None if completed is None else dict(stamp(completed), event=completed_event),
        "capture_s": None if completed is None else _num(completed - requested, 4),
        "exposure": {
            "start_after_request": bool(start_after_request),
            "end_before_completed": completed is not None,
            "bounds_verified": False,
            "note": ("host request/completion are bounds, not the measured exposure time"
                     + ("" if start_after_request else "; the exposure may have started before the request")),
            "exposure_us": cam.pop("exposure_us", None),       # as the frame reported it (null: did not say)
            # schema 3: the request, the device's readback and any configuration error, apart
            **{k: cam.pop(k, None) for k in CAMERA_SETTING_KEYS},
            "camera": cam or None,
        },
        "move_ended": None if move_ended is None else dict(stamp(move_ended), basis=move_ended_basis),
        "settle_s_min": None if move_ended is None else _num(requested - move_ended, 4),
        "settle_configured_s": _num(settle_configured_s, 4),
        "force": {
            "before": force(force_before, None if force_before is None else requested - force_before.t),
            "after": force(force_after, None if force_after is None or completed is None
                           else force_after.t - completed),
            "window": force_window,
            "change_g": drift,
            "basis": force_basis,
            "mode": FORCE_MODE_NOTE,
        },
        "z": {"commanded": _num(z_commanded), "reported": _num(z_reported),
              "reported_source": z_reported_source if z_reported is not None else None,
              "contact_z": _num(contact_z), "contact_z_source": contact_z_source if contact_z is not None else None},
        "notes": list(notes),
    }
