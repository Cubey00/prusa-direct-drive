"""Hardware abstraction: the real printer (gantry_controls + StrainGauge + touch) and a simulator."""
import math
import threading
import time
from typing import Protocol

from . import config


class Hardware(Protocol):
    def open(self): ...
    def position(self): ...                          # (x, y, z)
    def move_xy(self, x, y, speed): ...              # mm, mm/s; blocks until done
    def touch(self, point, settings, capture=None): ...   # -> touch.TouchResult
    def snap(self): ...                              # one camera frame (numpy array)
    def stop(self): ...                              # thread-safe, from the UI thread
    def close(self): ...


def _read_node(camera, name):
    """An IDS peak node's current value (the device's readback), or None."""
    try:
        return float(camera.remote_nodemap.FindNode(name).Value())
    except Exception:       # noqa: BLE001  no nodemap / node / readable value
        return None


def apply_camera_settings(camera, exposure_us, gain=None):
    """Set exposure (and gain when given) and read them back: {exposure_us_requested,
    exposure_us_applied, gain_requested, gain_applied, settings_error, device}. Applied values are
    the device's readback (null when it cannot be read); a refused setting is in settings_error."""
    errors = []
    for value, setter in ((exposure_us, "set_exposure"), (gain, "set_gain")):
        if value is None:
            continue
        try:
            getattr(camera, setter)(value)
        except Exception as e:      # noqa: BLE001  report it; the caller decides
            errors.append(f"{setter[4:]}: {str(e) or type(e).__name__}")
    from .camera_feed import device_identity
    return {"exposure_us_requested": exposure_us, "exposure_us_applied": _read_node(camera, "ExposureTime"),
            "gain_requested": gain, "gain_applied": _read_node(camera, "Gain"),
            "settings_error": "; ".join(errors) or None, "device": device_identity(camera)}


class PrinterHardware:
    """Owns the serial port and the UDP metrics port for the length of a run."""
    source = "printer"          # run_log.json / images.json acquisition_source

    def __init__(self, on_status=print, use_camera=False, exposure_us=None, gain=None):
        """exposure_us / gain: the Photo control's settings (review 2026-12-14: Execute always used a
        fixed 100 ms whatever the panel said); None = config.CAMERA_EXPOSURE_US / the camera's gain."""
        self.on_status = on_status
        self.use_camera = use_camera
        self.exposure_us = float(exposure_us) if exposure_us is not None else config.CAMERA_EXPOSURE_US
        self.gain = None if gain is None else float(gain)
        self.camera_settings = None      # what open() requested, read back and failed (run_log.json)
        self.camera = None
        self.gauge = None
        self._guard_stop = None
        self._last_contact_z = None      # the next point's contact is expected near here
        self._cancel = threading.Event()  # STOP pressed: the touch ends after its current chunk
        self.safe_z = None               # Z at open() (the travel height), restored after a stop

    def open(self):
        import gantry_controls as gc
        import strain_gauge
        from strain_gauge import StrainGauge
        problem = strain_gauge.reload_scale()       # this process may have started before the calibration
        if problem:
            raise gc.PrinterError(f"Load cell not calibrated: {problem}")
        self._last_contact_z = None
        self._cancel.clear()
        if self.use_camera:          # first, so a missing camera fails before the printer is touched
            from ids_camera import IDS_Camera
            self.camera = IDS_Camera()
            self.camera_settings = apply_camera_settings(self.camera, self.exposure_us, self.gain)
            if self.camera_settings["settings_error"]:
                raise gc.PrinterError(f"Camera not configured: {self.camera_settings['settings_error']}")
        gc.connect()
        self.safe_z = gc.read_position()[2]
        gc.enable_metrics()
        self.gauge = StrainGauge()
        self.gauge.start()
        t0 = time.monotonic()
        while not self.gauge.tare():
            if time.monotonic() - t0 > 5:
                raise gc.PrinterError("No load cell data over UDP metrics")
            time.sleep(0.1)
        self._guard_stop = gc.force_guard(self.gauge, trip_g=config.GUARD_TRIP_G, release_g=config.GUARD_RELEASE_G,
                                          on_trip=lambda: self.on_status("FORCE LIMIT: bed dropped"),
                                          max_drop=config.SETTINGS.forces.guard_drop_mm,
                                          on_telemetry=lambda p: self.on_status(
                                              f"LOAD CELL DATA LOST: {p} Motion stopped." if p
                                              else "Load cell data is back."))

    def position(self):
        import gantry_controls as gc
        return gc.read_position()

    def move_xy(self, x, y, speed):
        import gantry_controls as gc
        gc.move_absolute(x, y, None, XYfeed=speed * 60)

    def snap(self):
        """A frame exposed entirely while the bed stands still: stale frames are dropped and so is the
        next one (its exposure may have started during the stop)."""
        self.camera.flush()
        self.camera.snap()
        frame = self.camera.snap()
        info = getattr(self.camera, "_last_frame_info", None) or {}
        settings = self.camera_settings or {}
        self._last_capture = {"start_after_request": True, "exposure_us": info.get("exposure_us"),
                              **{k: settings.get(k) for k in ("exposure_us_requested", "exposure_us_applied",
                                                              "gain_requested", "gain_applied", "device")},
                              "camera": {k: info[k] for k in ("device_timestamp", "device_timestamp_unit",
                                                             "device_clock_domain", "device_frame_id")
                                         if k in info} or None}
        return frame

    def last_capture_info(self):
        """What the last snap() knows about its frame (acquisition record): start_after_request (stale
        frames drained and one discarded; not hardware-verified), exposure_us, camera device timestamp."""
        return getattr(self, "_last_capture", None)

    def touch(self, point, settings, capture=None):
        from touch import touch
        res = touch(self.gauge, point.mode.value, point.value, point.speed,
                    approach_speed=settings.approach_speed, contact_g=settings.contact_g,
                    max_force_g=config.MAX_FORCE_G, max_travel=settings.max_travel,
                    hold=config.HOLD_S, expect_z=self._last_contact_z,
                    search_speed=config.SEARCH_SPEED, cancel=self._cancel, on_status=self.on_status,
                    image_step=point.image_step, capture=capture)
        if res.contact_z is not None:
            self._last_contact_z = res.contact_z
        return res

    def force_trace(self):
        """Recent tared force in grams for the live graph (pressing = positive, as in GUI.py), None before open()."""
        if self.gauge is None:
            return None
        return [-g for g in self.gauge.grams(self.gauge.view_smoothed())]

    def stop(self):
        import gantry_controls as gc
        self._cancel.set()
        def work():
            try:
                gc.motionstop()
            except Exception as e:
                self.on_status(f"Stop error: {e}")
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        import gantry_controls as gc
        if self._guard_stop:
            self._guard_stop.set()
        if self._cancel.is_set() and self.safe_z is not None:
            self._retreat(gc)
        if self.gauge:
            self.gauge.stop()
        if self.camera:
            try:
                self.camera.close()
            except Exception as e:
                self.on_status(f"Camera close failed: {e}")
        gc.disconnect()

    def _retreat(self, gc):
        """After a stop: lift the head off the part, back to the travel height."""
        t0 = time.monotonic()
        while gc._stop.is_set() and time.monotonic() - t0 < 20:     # let motionstop finish
            time.sleep(0.05)
        try:
            gc.move_absolute(z=self.safe_z, Zfeed=config.RETURN_SPEED * 60)
            self.on_status(f"Stopped: returned to safe Z{self.safe_z:.2f}")
        except Exception as e:
            self.on_status(f"Could not return to safe Z: {e}")


class SimHardware:
    """Dry run: logs, sleeps in proportion to distance/speed (time_scale 0 for tests). Its images are
    synthetic (all zeros) and its forces made up: run_log.json / images.json say acquisition_source
    "simulated"."""
    source = "simulated"

    def __init__(self, time_scale=1.0, fail_at=None, on_status=print):
        self.time_scale, self.fail_at, self.on_status = time_scale, fail_at, on_status
        self.pos = [100.0, 100.0, 150.0]
        self.calls = []
        self._stopped = threading.Event()
        self._touches = 0

    def _sleep(self, s):
        end = time.monotonic() + s * self.time_scale
        while time.monotonic() < end and not self._stopped.is_set():
            time.sleep(0.01)

    def open(self):
        self.calls.append(("open",))
        self._stopped.clear()

    def position(self):
        return tuple(self.pos)

    def move_xy(self, x, y, speed):
        from gantry_controls import PrinterError
        if self._stopped.is_set():
            raise PrinterError("Motion stopped")
        self.calls.append(("move_xy", x, y, speed))
        self._sleep(math.hypot(x - self.pos[0], y - self.pos[1]) / speed)
        self.pos[0], self.pos[1] = x, y

    def snap(self):
        import numpy as np
        self.calls.append(("snap",))
        return np.zeros((8, 8, 3), dtype=np.uint8)

    def touch(self, point, settings, capture=None):
        from touch import TouchResult
        self.calls.append(("touch", point.mode.value, point.value, point.speed))
        self._touches += 1
        z = self.pos[2]
        res = TouchResult(start_z=z, contact_z=z - 2.0)
        self._sleep(2.0 / settings.approach_speed + 0.5 / point.speed)
        if self._stopped.is_set():
            res.status = "aborted"
        elif self.fail_at is not None and self._touches == self.fail_at:
            res.status, res.message = "no_contact", "simulated failure"
        else:
            res.status = "ok"
            res.end_z = res.contact_z - (point.value if point.mode.value == "depth" else 0.3)
            res.peak_g = res.final_g = point.value if point.mode.value == "force" else 80.0
            if capture is not None and point.image_step > 0:
                res.targets = []
                for k in range(1, point.n_images() + 1):
                    target = k * point.image_step
                    capture(k, target)
                    f = target if point.mode.value == "force" else 80.0 * k / point.n_images()
                    z = res.contact_z - 0.01 * k
                    res.images.append({"increment": k, "target": target, "force_before_g": f,
                                       "force_after_g": f, "force_g": f, "z": z, "t": 0.0})
                    res.targets.append({"increment": k, "requested": target, "unit": point.mode.unit,
                                        "outcome": "captured", "reason": None, "image": True,
                                        "achieved_force_g": f, "achieved_z": z, "achieved_depth_mm": 0.01 * k})
        return res

    def stop(self):
        self.calls.append(("stop",))
        self._stopped.set()

    def close(self):
        self.calls.append(("close",))
