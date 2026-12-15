"""Live camera feed for the Foto control panel. No Qt: callbacks run in the feed's own thread.

The feed keeps trying to open the camera (every RETRY_S) until one is plugged in, shows the newest
frame through on_frame (a small copy) and saves RGB TIFF or raw FITS photos on request.
The feed thread only fetches frames and serves photos/grabs (full resolution, unmodified); the
preview and the sensor-circle statistics are made on a display thread of their own from the newest
frame (older ones waiting there are dropped), so a slow conversion never queues up or delays a photo.
A camera can be used by one owner at a time: release() before a run opens it itself.
"""
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from .acquisition import now as acq_now
from .imagesave import ImageSaver
from .preview_frames import RgbFrame
from .roi_stats import HIGH_PCT, Roi

RETRY_S = 3.0               # between attempts to open a camera that isn't there (yet)
FRAME_INTERVAL_S = 0.1      # at most ~10 preview frames a second
PREVIEW_WIDTH = 960         # px of the copy sent to on_frame
# A photo uses a frame exposed after the request: the camera's buffered frames are drained
# (cam.flush()) and this many frames after that are discarded (one may already have been exposing
# during the flush, one more if the sensor overlaps exposure and readout). Not hardware-verified.
FRESH_DISCARD = 2
CAMERA_INFO_KEYS = ("device_timestamp", "device_timestamp_unit", "device_clock_domain",
                    "device_timestamp_frequency_hz", "device_frame_id", "gain", "gain_unit")
MAX_CAPTURE_INFO = 200      # capture_info entries kept for photos nobody asked about
DISABLE_ENV = "PRINTERPROJECT_NO_CAMERA"   # set (e.g. by the tests): never open a camera


GENTL_VAR = "GENICAM_GENTL64_PATH"         # set by the IDS peak SDK installer: where its drivers are


def refresh_gentl_path():
    """Windows: take GENTL_VAR from the system environment if this process started before the
    IDS peak SDK was installed, so the camera works without restarting the app."""
    if sys.platform != "win32" or os.environ.get(GENTL_VAR):
        return
    try:
        import winreg
        for root, key in ((winreg.HKEY_LOCAL_MACHINE,
                           r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                          (winreg.HKEY_CURRENT_USER, "Environment")):
            try:
                with winreg.OpenKey(root, key) as k:
                    value, _ = winreg.QueryValueEx(k, GENTL_VAR)
            except OSError:
                continue
            if value:
                os.environ[GENTL_VAR] = os.path.expandvars(value)
                return
    except ImportError:
        pass


def default_camera():
    """The IDS camera (on macOS the Scientific Camera Capture backend behind the same API)."""
    refresh_gentl_path()
    from ids_camera import IDS_Camera
    return IDS_Camera()


def explain(error):
    """What to do about an error from opening the camera, in words for the user."""
    text = str(error)
    if isinstance(error, ModuleNotFoundError) and "ids_peak" in text:
        return "IDS Python packages are missing (pip install ids_peak ids_peak_ipl)"
    if GENTL_VAR in text:
        return "IDS peak SDK (camera driver) is not installed on this computer"
    if "No camera" in text or "Found 0" in text or "does not exist" in text:
        return "no camera connected"
    return text


def preview_of(frame, width=PREVIEW_WIDTH):
    """A small 8-bit copy of a frame (H x W or H x W x 3) for the screen."""
    step = max(1, int(np.ceil(frame.shape[1] / width)))
    small = frame[::step, ::step]
    if small.dtype != np.uint8:
        top = float(small.max()) or 1.0
        small = (small.astype(np.float32) * (255.0 / top)).astype(np.uint8)
    return np.ascontiguousarray(small)


def photo_name(when=None):
    when = when or datetime.now()
    return f"photo_{when:%Y%m%d_%H%M%S}_{when.microsecond // 1000:03d}.tif"


class DisplayWorker:
    """Makes the preview and statistics of the NEWEST offered frame on its own thread. One slot:
    a frame offered while another waits replaces it (counted in `skipped`), so nothing queues up."""

    def __init__(self, on_frame, on_stats, on_error=None):
        self.on_frame, self.on_stats, self.on_error = on_frame, on_stats, on_error
        self.skipped = 0
        self._cond = threading.Condition()
        self._slot = None
        self._stop = False
        self._error = None
        self._thread = threading.Thread(target=self._run, name="camera-display", daemon=True)
        self._thread.start()

    def offer(self, frame, applied, roi, high_pct):
        with self._cond:
            if self._slot is not None:
                self.skipped += 1
            self._slot = (frame, applied, roi, high_pct)
            self._cond.notify()

    def close(self, timeout=10.0):
        with self._cond:
            self._stop = True
            self._slot = None
            self._cond.notify()
        self._thread.join(timeout)

    def _run(self):
        while True:
            with self._cond:
                while self._slot is None and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                (frame, applied, roi, high_pct), self._slot = self._slot, None
            if self.on_stats is not None:
                try:
                    self.on_stats(frame.stats(roi, high_pct), applied)
                except Exception as e:      # noqa: BLE001  statistics never stop the feed
                    print(f"Image statistics failed: {e}")
            try:
                self.on_frame(frame.preview(PREVIEW_WIDTH))
            except Exception as e:          # noqa: BLE001  a bad frame never stops the feed
                self._report(f"Live view: {e}")
            else:
                self._report(None)

    def _report(self, message):
        if message != self._error:
            self._error = message
            if message:
                print(message)
            if self.on_error is not None:
                self.on_error(message)


@dataclass(frozen=True)
class CameraSettingsResult:
    revision: int
    exposure_us: float | None = None
    gain: float | None = None
    exposure_limits_us: tuple[float, float] | None = None
    gain_unit: str | None = None
    error: str = ""
    readback: bool = False      # exposure_us / gain were read back from the device (else: the request)


def device_identity(cam):
    """{"model", "serial"} of an open camera from whatever its backend exposes (None when unknown)."""
    def first(*getters):
        for get in getters:
            try:
                value = get()
            except Exception:       # noqa: BLE001  a backend without that attribute
                continue
            if value not in (None, ""):
                return str(value)
        return None
    info = getattr(getattr(cam, "_camera", None), "info", None) or getattr(cam, "info", None)
    return {"model": first(lambda: cam.model, lambda: info.model, lambda: info.model_name, lambda: cam.model_name),
            "serial": first(lambda: cam.serial, lambda: info.serial, lambda: cam.serial_number)}


class CameraFeed:
    def __init__(self, on_frame, on_state, on_saved, open_camera=default_camera, on_stats=None):
        """on_frame(array) small preview; on_state(connected, message); on_saved(path, error or None);
        on_stats(dict, CameraSettingsResult) the full frame's sensor-circle statistics and the
        configuration that was in effect when the feed acquired it, just before each preview."""
        self.on_frame, self.on_state, self.on_saved = on_frame, on_state, on_saved
        self.on_stats = on_stats
        self.roi = Roi()
        self.high_pct = HIGH_PCT             # percentile that counts as the circle's brightest part
        self.open_camera = open_camera
        self._stop = threading.Event()
        self._thread = None
        self._photo = []                 # queued photo requests: [folder, name, raw, requested, discard]
        self._captures = {}              # str(path) -> timing of its capture (capture_info)
        self._grabs = []                 # [callback, frames to skip]: full frames asked for in memory
        self._lock = threading.Lock()
        self._settings = {}              # exposure_us / gain to apply (again after every reconnect)
        self._applied = CameraSettingsResult(0)   # what the last configuration achieved (capture records)
        self._device = None              # {"model", "serial"} of the open camera, when it says
        self._settings_changed = False
        self._settings_revision = 0
        self.connected = False

    @staticmethod
    def disabled():
        return bool(os.environ.get(DISABLE_ENV))

    def start(self):
        if self._thread is not None or self.disabled():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def release(self, timeout=10.0):
        """Stop the feed and close the camera (so a run can open it). Waits for the thread."""
        t = self._thread
        if t is None:
            return
        self._stop.set()
        t.join(timeout)
        self._thread = None

    def set_roi(self, roi):
        """The sensor circle (roi_stats.Roi) the statistics are taken in."""
        self.roi = roi

    def set_high_percentile(self, pct):
        """The percentile the statistics report as `high` ([lighting] high_percentile)."""
        self.high_pct = float(pct)

    def is_running(self):
        return self._thread is not None

    def grab_frame(self, callback):
        """callback(frame) (feed thread) with a full frame whose exposure started after this call:
        the frame being snapped now is skipped. False if there is no camera."""
        if not self.connected:
            return False
        with self._lock:
            self._grabs.append([callback, 1])
        return True

    def take_photo(self, folder, name=None, *, raw=False):
        """Queue a photo in folder. False if there is no camera. Its frame is exposed after this call
        (see FRESH_DISCARD); capture_info(path) then says when it was asked for and when the frame
        was back."""
        if not self.connected:
            return False
        with self._lock:
            self._photo.append([Path(folder), name or photo_name(), raw, acq_now(), None])
        return True

    def capture_info(self, path):
        """Timing of the photo saved at `path` (once, then forgotten), or None if unknown:
        requested_mono_s (take_photo), frame_mono_s (the frame or raw capture was back on the host),
        start_after_request (stale frames drained / a new raw capture), exposure_us, camera (what the
        camera wrapper said about the frame: device timestamp in its own clock, frame id)."""
        with self._lock:
            return self._captures.pop(str(path), None)

    def _note_capture(self, path, requested, start_after, cam, metadata=None):
        """Review 2026-12-14: exposure_us was the REQUESTED value whenever the frame did not report
        one, also after the device refused it. Now: exposure_us = what the frame reported (else
        null), exposure_us_requested = the panel's request, exposure_us_applied = the device's
        readback when the backend gives one (else null), settings_error = why configuring failed."""
        info = dict(metadata if metadata is not None else (getattr(cam, "_last_frame_info", None) or {}))
        camera = {k: info[k] for k in CAMERA_INFO_KEYS if k in info}
        with self._lock:
            applied = self._applied
            record = {"requested_mono_s": requested, "frame_mono_s": acq_now(),
                      "start_after_request": start_after,
                      "exposure_us": info.get("exposure_us"),
                      "exposure_us_requested": self._settings.get("exposure_us"),
                      "exposure_us_applied": applied.exposure_us if applied.readback and not applied.error else None,
                      "gain_requested": self._settings.get("gain"),
                      "gain_applied": applied.gain if applied.readback and not applied.error else None,
                      "gain_unit": applied.gain_unit,
                      "settings_error": applied.error or None,
                      "device": dict(self._device) if self._device else None,
                      "camera": camera or None}
            self._captures[str(path)] = record
            while len(self._captures) > MAX_CAPTURE_INFO:
                self._captures.pop(next(iter(self._captures)))

    def camera_state(self):
        """For run_manifest.json: requested vs applied settings, the last configuration error and the
        device identity (nulls where unknown)."""
        with self._lock:
            a = self._applied
            return {"exposure_us_requested": self._settings.get("exposure_us"),
                    "gain_requested": self._settings.get("gain"),
                    "exposure_us_applied": a.exposure_us if a.readback and not a.error else None,
                    "gain_applied": a.gain if a.readback and not a.error else None,
                    "gain_unit": a.gain_unit, "readback": a.readback, "settings_error": a.error or None,
                    "device": dict(self._device) if self._device else None}

    def set_settings(self, exposure_us=None, gain=None):
        """Queue exposure (us) and gain for the feed thread and return the request revision."""
        with self._lock:
            if exposure_us is not None:
                self._settings["exposure_us"] = float(exposure_us)
            if gain is not None:
                self._settings["gain"] = float(gain)
            self._settings_changed = True
            self._settings_revision += 1
            return self._settings_revision

    def _apply_settings(self, cam):
        with self._lock:
            settings, self._settings_changed = dict(self._settings), False
            revision = self._settings_revision
        set_photo_settings = getattr(cam, "set_photo_settings", None)
        if settings and set_photo_settings is not None:
            try:
                applied, limits = set_photo_settings(exposure_us=settings.get("exposure_us"),
                                                     gain=settings.get("gain"))
            except Exception as e:
                return CameraSettingsResult(revision, error=str(e) or type(e).__name__)
            return CameraSettingsResult(revision, applied.exposure_us, applied.gain, limits, applied.gain_unit,
                                        readback=True)

        problems = []
        for key, setter in (("exposure_us", "set_exposure"), ("gain", "set_gain")):
            if key in settings:
                try:
                    getattr(cam, setter)(settings[key])
                except Exception as e:
                    control = "exposure" if key == "exposure_us" else "gain"
                    problems.append(f"{control}: {str(e) or type(e).__name__}")
        return CameraSettingsResult(revision, settings.get("exposure_us"), settings.get("gain"),
                                    error="; ".join(problems))

    def _display_error(self, message):
        """A frame the live view can't show (e.g. an odd-sized Bayer frame): say why, plainly."""
        if self.connected:
            self.on_state(True, message or "Camera connected")

    def _set_state(self, connected, message):
        self.connected = connected
        self.on_state(connected, message)

    def _run(self):
        cam = None
        saver = ImageSaver(self.on_saved)
        display = DisplayWorker(self.on_frame, self.on_stats, self._display_error)
        last_error = None
        applied = CameraSettingsResult(0)
        try:
            while not self._stop.is_set():
                if cam is None:
                    try:
                        cam = self.open_camera()
                    except Exception as e:
                        msg = f"No camera: {explain(e)}"
                        if msg != last_error:
                            self._set_state(False, msg)
                            last_error = msg
                        self._stop.wait(RETRY_S)
                        continue
                    last_error = None
                    self._settings_changed = True
                    with self._lock:
                        self._device = device_identity(cam)
                if self._settings_changed:
                    applied = self._apply_settings(cam)
                    with self._lock:
                        self._applied = applied
                    self._set_state(True, f"Camera connected; not configured: {applied.error}"
                                    if applied.error else "Camera connected")
                try:
                    snap_frame = getattr(cam, "snap_frame", None)
                    frame = snap_frame() if snap_frame is not None else cam.snap()
                    if isinstance(frame, np.ndarray):
                        frame = RgbFrame(frame)
                except Exception as e:
                    self._close(cam)
                    cam = None
                    self._set_state(False, f"Camera disconnected: {e}")
                    self._stop.wait(RETRY_S)
                    continue
                with self._lock:
                    pending, self._photo = self._photo, []
                    due = [g for g in self._grabs if g[1] <= 0]
                    for g in self._grabs:
                        g[1] -= 1
                    self._grabs = [g for g in self._grabs if g[1] >= 0]
                for callback, _ in due:
                    try:
                        callback(frame.rgb())
                    except Exception as e:      # noqa: BLE001  never let a caller stop the feed
                        print(f"Frame callback failed: {e}")
                folders, waiting, flush = [], [], False
                for req in pending:
                    if req[2] or (req[4] is not None and req[4] <= 0):
                        folders.append(req)          # raw: a new capture of its own; RGB: a fresh frame
                    else:
                        if req[4] is None:
                            req[4], flush = FRESH_DISCARD, True
                        else:
                            req[4] -= 1              # this frame may have been exposing during the flush
                        waiting.append(req)
                if flush:
                    try:
                        getattr(cam, "flush", lambda: None)()
                    except Exception as e:      # noqa: BLE001  a failed flush: frames still skipped
                        print(f"Camera flush failed: {e}")
                if waiting:
                    with self._lock:
                        self._photo = waiting + self._photo
                for folder, name, raw, requested, _ in folders:
                    path = folder / name
                    if raw:
                        try:
                            capture_raw = getattr(cam, "capture_raw_full_resolution", None)
                            if capture_raw is None:
                                raise RuntimeError("This camera backend does not support full-resolution raw capture")
                            capture = capture_raw()
                        except Exception as e:
                            self.on_saved(path, str(e) or type(e).__name__)
                        else:
                            self._note_capture(path, requested, True, cam,
                                               metadata=getattr(capture, "metadata", None) or {})
                            saver.put(capture.pixels, path, raw_metadata=capture.metadata)
                    else:
                        self._note_capture(path, requested, True, cam)
                        try:
                            rgb = frame.rgb()
                        except Exception as e:  # noqa: BLE001  e.g. an undecodable frame
                            self.on_saved(path, str(e) or type(e).__name__)
                        else:
                            saver.put(rgb, path)
                display.offer(frame, applied, self.roi, self.high_pct)
                if not waiting:              # a photo waits for fresh frames: no pause
                    self._stop.wait(FRAME_INTERVAL_S)
        finally:
            display.close()
            self._close(cam)
            saver.close()
            self._set_state(False, "Camera released")

    @staticmethod
    def _close(cam):
        if cam is not None:
            try:
                cam.close()
            except Exception:
                pass
