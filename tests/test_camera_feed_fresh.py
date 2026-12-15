"""CameraFeed.take_photo uses a frame exposed after the request (buffered frames drained, the next
FRESH_DISCARD frames dropped) and records when it was asked for and when the frame was back."""
import threading
import time

import numpy as np
import tifffile

from pathprogrammer import camera_feed
from pathprogrammer.camera_feed import CameraFeed


class CountingCam:
    """Every frame is filled with its sequence number; flush() remembers how far the stream was."""

    def __init__(self):
        self.n = 0
        self.flushed_at = []
        self._last_frame_info = {}

    def snap(self):
        time.sleep(0.005)
        self.n += 1
        self._last_frame_info = {
            "device_frame_id": self.n, "device_timestamp": 1000 * self.n,
            "gain": 2.5, "gain_unit": "dB",
        }
        return np.full((4, 4, 3), self.n % 256, dtype=np.uint8)

    def flush(self):
        self.flushed_at.append(self.n)

    def close(self):
        pass


def test_photo_frame_is_exposed_after_the_request(tmp_path, monkeypatch):
    monkeypatch.delenv(camera_feed.DISABLE_ENV, raising=False)
    cam = CountingCam()
    saved = threading.Event()
    result = {}

    def on_saved(path, error):
        result.update(path=path, error=error)
        saved.set()

    feed = CameraFeed(lambda a: None, lambda c, m: None, on_saved, open_camera=lambda: cam)
    feed.start()
    try:
        deadline = time.monotonic() + 5
        while not feed.connected and time.monotonic() < deadline:
            time.sleep(0.01)
        before = camera_feed.acq_now()
        assert feed.take_photo(tmp_path, "p.tif")
        assert saved.wait(5) and result["error"] is None
    finally:
        feed.release()
    frame_no = int(tifffile.imread(tmp_path / "p.tif")[0, 0, 0])
    flushed = cam.flushed_at[0]
    assert frame_no == flushed + camera_feed.FRESH_DISCARD + 1     # drained, two dropped, the next one used
    info = feed.capture_info(tmp_path / "p.tif")
    assert info["requested_mono_s"] >= before and info["frame_mono_s"] >= info["requested_mono_s"]
    assert info["start_after_request"] is True
    assert info["camera"] == {
        "device_frame_id": frame_no, "device_timestamp": 1000 * frame_no,
        "gain": 2.5, "gain_unit": "dB",
    }
    assert feed.capture_info(tmp_path / "p.tif") is None          # handed out once


class RefusingCam(CountingCam):
    """Rejects every exposure setting (the feed stays connected) and says who it is."""
    serial = "4108765432"
    model = "U3-38J0XLE"

    def set_exposure(self, us):
        raise ValueError(f"exposure {us} us out of range")


def test_a_refused_exposure_is_not_recorded_as_the_exposure_used(tmp_path, monkeypatch):
    """Review 2026-12-14: a rejected 12,345 us request still appeared in the capture record."""
    monkeypatch.delenv(camera_feed.DISABLE_ENV, raising=False)
    cam = RefusingCam()
    saved = threading.Event()
    feed = CameraFeed(lambda a: None, lambda c, m: None, lambda p, e: saved.set(), open_camera=lambda: cam)
    feed.set_settings(exposure_us=12345.0)
    feed.start()
    try:
        deadline = time.monotonic() + 5
        while not feed.connected and time.monotonic() < deadline:
            time.sleep(0.01)
        assert feed.take_photo(tmp_path, "p.tif") and saved.wait(5)
        state = feed.camera_state()
    finally:
        feed.release()
    info = feed.capture_info(tmp_path / "p.tif")
    assert info["exposure_us"] is None                       # the frame did not report one
    assert info["exposure_us_requested"] == 12345.0 and info["exposure_us_applied"] is None
    assert "out of range" in info["settings_error"]
    assert info["device"] == {"model": "U3-38J0XLE", "serial": "4108765432"}
    assert state["exposure_us_applied"] is None and "out of range" in state["settings_error"]
    assert state["device"]["serial"] == "4108765432"
