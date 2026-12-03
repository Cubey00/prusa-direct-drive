"""One acquisition record per photo: which force, timing and Z belong to an image, and whether
that association is good enough to use the image as a labelled sample. Pure (no Qt), used by the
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

Validity (`valid`, and `invalid_reason` when not): the force before and after must both be
known, each within Limits.max_force_gap_s of the capture, the capture (requested -> completed)
must take at most Limits.max_capture_s, and |after - before| must be at most
Limits.force_tolerance_g. Otherwise the record is invalid with every reason listed; nothing is
filled in or guessed. `label_force_g` = mean of before and after, only for a valid record.

Force mode is stop-at-target: the press stops (M410) when the target force is reached and the
bed then stands still; the force is NOT regulated during the exposure (no constant-force control),
so it may relax. That is why the before/after difference is checked.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime

SCHEMA = "prusa-direct-drive/acquisition"
SCHEMA_VERSION = 1

FORCE_MODE_NOTE = ("stop-at-target: the press stops (M410) when the target is reached and the bed "
                   "stands still during the exposure; the force is not regulated (no constant-force "
                   "control) and may relax")

# a sample time further than this from the receive time is not believed (other clock)
PLAUSIBLE_SAMPLE_LAG_S = 5.0



def now():
    """The acquisition clock (see the module docstring): high resolution, monotonic, system-wide."""
    return time.perf_counter()

@dataclass(frozen=True)
class Limits:
    """When a label counts as valid. Defaults = [forces] label_* in machine_settings.toml."""
    max_force_gap_s: float = 0.5        # force sample at most this long before / after the capture
    max_capture_s: float = 3.0          # requested -> completed at most this long
    force_tolerance_g: float = 5.0      # |after - before| at most this

    @classmethod
    def from_forces(cls, forces):
        """Limits from machine_settings' Forces (falls back to the defaults for missing keys)."""
        d = cls()
        return cls(max_force_gap_s=float(getattr(forces, "label_max_force_gap_s", d.max_force_gap_s)),
                   max_capture_s=float(getattr(forces, "label_max_capture_s", d.max_capture_s)),
                   force_tolerance_g=float(getattr(forces, "label_force_tolerance_g", d.force_tolerance_g)))

    def to_dict(self):
        return {"max_force_gap_s": self.max_force_gap_s, "max_capture_s": self.max_capture_s,
                "force_tolerance_g": self.force_tolerance_g}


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


def evaluate(requested_s, completed_s, before_s, after_s, limits):
    """List of reasons why the force label of this capture is not valid ([] = valid)."""
    reasons = []
    if completed_s is None:
        reasons.append("capture completion time unknown")
    elif completed_s - requested_s > limits.max_capture_s:
        reasons.append(f"capture took {completed_s - requested_s:.3f} s (limit {limits.max_capture_s:g} s)")
    elif completed_s < requested_s:
        reasons.append("capture completed before it was requested (clock problem)")
    if before_s is None or not math.isfinite(before_s.g):
        reasons.append("no force sample before the capture")
    elif requested_s - before_s.t > limits.max_force_gap_s:
        reasons.append(f"force before the capture is {requested_s - before_s.t:.3f} s old "
                       f"(limit {limits.max_force_gap_s:g} s)")
    elif before_s.t > requested_s:
        reasons.append("the force 'before' was sampled after the request")
    if after_s is None or not math.isfinite(after_s.g):
        reasons.append("no force sample after the capture")
    elif completed_s is not None and after_s.t < completed_s:
        reasons.append("the force 'after' was sampled before the capture completed")
    elif completed_s is not None and after_s.t - completed_s > limits.max_force_gap_s:
        reasons.append(f"force after the capture came {after_s.t - completed_s:.3f} s later "
                       f"(limit {limits.max_force_gap_s:g} s)")
    if before_s is not None and after_s is not None and math.isfinite(before_s.g) and math.isfinite(after_s.g):
        drift = abs(after_s.g - before_s.g)
        if drift > limits.force_tolerance_g:
            reasons.append(f"force changed {drift:.2f} g during the capture "
                           f"(limit {limits.force_tolerance_g:g} g)")
    return reasons


def record(*, source, requested, completed, completed_event, limits, force_before, force_after,
           force_basis, force_window=None, move_ended=None, move_ended_basis=None,
           settle_configured_s=None, start_after_request=False, camera=None,
           z_commanded=None, z_reported=None, z_reported_source=None, contact_z=None,
           contact_z_source=None, extra_reasons=()):
    """The acquisition record (a JSON-ready dict). requested / completed / move_ended: host
    monotonic seconds (completed / move_ended may be None). force_before / force_after: Sample or
    None. camera: dict of what the camera wrapper reported (exposure, device timestamp), or None.
    extra_reasons: further reasons why the label is invalid (e.g. a stale live force)."""
    reasons = evaluate(requested, completed, force_before, force_after, limits) + list(extra_reasons)
    valid = not reasons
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
            "exposure_us": cam.pop("exposure_us", None),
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
        "limits": limits.to_dict(),
        "valid": valid,
        "invalid_reason": None if valid else "; ".join(reasons),
        "label_force_g": _num((force_before.g + force_after.g) / 2, 3) if valid else None,
    }
