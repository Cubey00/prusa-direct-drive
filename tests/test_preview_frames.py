"""The live view shrinks raw RGGB data in whole 2 x 2 blocks before demosaicing (display only);
photos keep the full-resolution conversion and the statistics keep their exact numbers."""
import threading
import time

import numpy as np
import pytest

from pathprogrammer import camera_feed
from pathprogrammer.preview_frames import (BayerFrame, BayerSizeError, bilinear_samples, shrink_rggb,
                                           to_uint8)
from pathprogrammer.roi_stats import Roi, dynamic_range

R, G, B = 4095, 1700, 321


def rggb(h, w, r=R, g=G, b=B):
    m = np.empty((h, w), dtype=np.uint16)
    m[0::2, 0::2], m[0::2, 1::2], m[1::2, 0::2], m[1::2, 1::2] = r, g, g, b
    return m


def demosaic():
    return pytest.importorskip("scientific_camera.pixels.demosaic").demosaic_rggb


@pytest.mark.parametrize("target", [960, 256, 7, 2])
def test_shrinking_keeps_the_rggb_pattern(target):
    small = shrink_rggb(rggb(3040, 4056), target)
    assert small.shape[0] % 2 == 0 and small.shape[1] % 2 == 0
    assert max(small.shape) <= max(target, 2) + 2
    assert (small == rggb(*small.shape)).all()


def test_shrunk_preview_keeps_the_colours():
    frame = BayerFrame(lambda: rggb(3040, 4056), demosaic(), 12)
    rgb16 = demosaic()(shrink_rggb(frame.mosaic, 960))
    assert rgb16.shape[2] == 3 and max(rgb16.shape[:2]) <= 962
    assert (rgb16 == (R, G, B)).all()                         # exact sample units, every pixel
    preview = frame.preview(960)
    assert preview.dtype == np.uint8 and (preview == (R >> 4, G >> 4, B >> 4)).all()


@pytest.mark.parametrize("shape", [(3041, 4056), (3040, 4057), (5, 5)])
def test_odd_sizes_are_refused(shape):
    with pytest.raises(BayerSizeError, match="must be even"):
        shrink_rggb(np.zeros(shape, dtype=np.uint16), 960)
    frame = BayerFrame(lambda: np.zeros(shape, dtype=np.uint16), lambda m: m, 12)
    with pytest.raises(BayerSizeError):
        frame.preview(960)
    with pytest.raises(BayerSizeError):
        frame.stats()


@pytest.mark.parametrize("shape,step", [((60, 80), 6), ((61, 79), 5), ((48, 64), 1), ((40, 50), 3)])
def test_bilinear_samples_equal_the_full_demosaic(shape, step):
    m = np.random.default_rng(1).integers(0, 4096, shape, dtype=np.uint16)
    assert (bilinear_samples(m, step) == demosaic()(m)[::step, ::step]).all()


def test_statistics_are_the_same_as_from_the_full_frame(monkeypatch):
    monkeypatch.setattr("pathprogrammer.roi_stats.MAX_SAMPLES", 500)   # step 4 on this frame
    m = np.random.default_rng(2).integers(0, 4096, (60, 82), dtype=np.uint16)
    frame = BayerFrame(lambda: m, demosaic(), 12)
    roi = Roi((0.45, 0.55), 0.4)
    assert frame.stats(roi, 99.0) == dynamic_range(frame.rgb(), roi, high_pct=99.0)


def test_photos_get_the_full_unmodified_frame():
    m = np.random.default_rng(3).integers(0, 4096, (40, 60), dtype=np.uint16)
    frame = BayerFrame(lambda: m, demosaic(), 12)
    assert frame.rgb().shape == (40, 60, 3)
    assert (frame.rgb() == to_uint8(demosaic()(m), 12)).all()


class SlowBayerCam:
    """Frames come every 5 ms; each preview conversion takes 50 ms."""

    def __init__(self):
        self.n = 0

    def snap_frame(self):
        time.sleep(0.005)
        self.n += 1
        n = self.n

        def slow(m):
            time.sleep(0.05)
            return np.full(m.shape + (3,), n, dtype=np.uint16)
        return BayerFrame(lambda: rggb(8, 8), slow, 8)

    def close(self):
        pass


def test_the_live_view_skips_to_the_newest_frame(monkeypatch):
    monkeypatch.delenv(camera_feed.DISABLE_ENV, raising=False)
    monkeypatch.setattr(camera_feed, "FRAME_INTERVAL_S", 0)
    cam = SlowBayerCam()
    shown, feed_thread, display_threads = [], [], set()

    def on_frame(a):
        display_threads.add(threading.current_thread().name)
        shown.append(int(a[0, 0, 0]))

    feed = camera_feed.CameraFeed(on_frame, lambda c, m: None, lambda p, e: None, open_camera=lambda: cam)
    feed.start()
    feed_thread.append(feed._thread.name)
    time.sleep(0.6)
    feed.release()
    assert len(shown) >= 3
    assert cam.n > 2 * len(shown)                    # frames came faster than they were shown...
    assert shown == sorted(shown) and shown[-1] > len(shown) + 1   # ...and old ones were skipped
    assert display_threads == {"camera-display"} and feed_thread[0] not in display_threads


def test_an_odd_sized_frame_is_reported_on_the_live_view(monkeypatch):
    monkeypatch.delenv(camera_feed.DISABLE_ENV, raising=False)

    class OddCam:
        def snap_frame(self):
            time.sleep(0.01)
            return BayerFrame(lambda: np.zeros((7, 8), dtype=np.uint16), lambda m: m, 12)

        def close(self):
            pass

    states = []
    feed = camera_feed.CameraFeed(lambda a: None, lambda c, m: states.append(m), lambda p, e: None,
                                  open_camera=OddCam)
    feed.start()
    deadline = time.monotonic() + 5
    while not any("must be even" in (m or "") for m in states) and time.monotonic() < deadline:
        time.sleep(0.01)
    feed.release()
    assert any(m.startswith("Live view: Bayer frame is 8 × 7 px") for m in states if m)
