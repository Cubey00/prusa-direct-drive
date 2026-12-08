"""Frames from the live feed, converted only as far as each use needs. No Qt, no camera SDK.

A full-resolution RGGB demosaic of a 4056 x 3040 frame takes seconds on a laptop CPU, so the live
view never makes one: it shrinks the raw mosaic in whole 2 x 2 Bayer blocks (the RGGB pattern stays
intact) to about the display size and demosaics only that. The sensor-circle statistics read the
full-resolution bilinear values at the same subsampled pixels `roi_stats.dynamic_range` always
used, computed only at those pixels (identical numbers, a fraction of the work). Photos and grabbed
frames still get the full-resolution, unmodified conversion (`rgb()`), exactly as `snap()` gave.
"""
import math
import threading

import numpy as np

from .roi_stats import HIGH_PCT, Roi, dynamic_range, sample_step


class BayerSizeError(ValueError):
    """A Bayer frame with an odd width or height: the RGGB pattern can't be kept when shrinking."""


def check_even(mosaic):
    h, w = mosaic.shape
    if h % 2 or w % 2:
        raise BayerSizeError(
            f"Bayer frame is {w} × {h} px: width and height must be even to keep the RGGB "
            "colour pattern; check the camera's image size (ROI) settings")


def block_step(h, w, target):
    """2 x 2 blocks per kept block so the shrunk image is at most about `target` px on its long side."""
    return max(1, math.ceil(max(h, w) / target))


def shrink_rggb(mosaic, target):
    """The mosaic reduced in whole 2 x 2 RGGB blocks (every step-th block kept), still RGGB.
    Raises BayerSizeError for odd sizes instead of guessing."""
    mosaic = np.asarray(mosaic)
    check_even(mosaic)
    h, w = mosaic.shape
    step = block_step(h, w, target)
    if step == 1:
        return mosaic
    reduced = mosaic.reshape(h // 2, 2, w // 2, 2)[::step, :, ::step, :]
    return np.ascontiguousarray(reduced).reshape(reduced.shape[0] * 2, reduced.shape[2] * 2)


def to_uint8(rgb, bit_depth):
    """The same 8-bit scaling snap() uses: drop the low bits, owned C-contiguous uint8."""
    if bit_depth > 8:
        rgb = np.right_shift(rgb, bit_depth - 8)
    return np.array(rgb, dtype=np.uint8, copy=True, order="C")


_KERNEL = ((0, 0, 1), (0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 1, 4), (1, 2, 2), (2, 0, 1), (2, 1, 2), (2, 2, 1))


def bilinear_samples(mosaic, step):
    """Exactly `demosaic_rggb(mosaic)[::step, ::step]` (scientific_camera's bilinear RGGB: 1-2-1
    kernel, symmetric edges, rounded, known samples kept), computed only at those pixels."""
    mosaic = np.asarray(mosaic)
    h, w = mosaic.shape
    ys, xs = np.arange(0, h, step), np.arange(0, w, step)
    total = np.zeros((3, ys.size, xs.size))
    weight = np.zeros((3, ys.size, xs.size))
    for dy, dx, k in _KERNEL:
        rows = np.clip(ys + dy - 1, 0, h - 1)        # symmetric padding by one = the edge repeated
        cols = np.clip(xs + dx - 1, 0, w - 1)
        vals = mosaic[np.ix_(rows, cols)].astype(np.float64)
        site = (rows % 2)[:, None] + (cols % 2)[None, :]   # 0 = R, 1 = G, 2 = B
        for c in range(3):
            on = site == c
            total[c] += k * vals * on
            weight[c] += k * on
    centre = mosaic[np.ix_(ys, xs)]
    centre_site = (ys % 2)[:, None] + (xs % 2)[None, :]
    out = np.empty((ys.size, xs.size, 3), dtype=np.uint16)
    for c in range(3):
        values = np.rint(total[c] / np.maximum(weight[c], 1))
        out[..., c] = np.where(centre_site == c, centre, values).astype(np.uint16)
    return out


class RgbFrame:
    """A frame that is already RGB (the IDS peak path, test cameras)."""

    def __init__(self, rgb):
        self._rgb = rgb

    def rgb(self):
        return self._rgb

    def preview(self, target):
        from .camera_feed import preview_of
        return preview_of(self._rgb, target)

    def stats(self, roi=Roi(), high_pct=HIGH_PCT):
        return dynamic_range(self._rgb, roi, high_pct=high_pct)


class BayerFrame:
    """A raw RGGB frame, decoded on first use. `decode()` returns the mosaic (H x W ints);
    `demosaic(mosaic)` the H x W x 3 RGB in sample units; `bit_depth` the significant bits."""

    def __init__(self, decode, demosaic, bit_depth):
        self._decode, self._demosaic, self.bit_depth = decode, demosaic, int(bit_depth)
        self._lock = threading.Lock()
        self._mosaic = self._rgb = None

    @property
    def mosaic(self):
        with self._lock:
            if self._mosaic is None:
                self._mosaic = np.asarray(self._decode())
                self._decode = None
            return self._mosaic

    def rgb(self):
        """Full resolution, the same array snap() returned: for photos and measurements."""
        mosaic = self.mosaic
        with self._lock:
            if self._rgb is None:
                self._rgb = to_uint8(self._demosaic(mosaic), self.bit_depth)
            return self._rgb

    def preview(self, target):
        """About `target` px on its long side, for the screen only."""
        return to_uint8(self._demosaic(shrink_rggb(self.mosaic, target)), self.bit_depth)

    def stats(self, roi=Roi(), high_pct=HIGH_PCT):
        """The same numbers dynamic_range(self.rgb()) gives, without the full demosaic."""
        mosaic = self.mosaic
        check_even(mosaic)
        step = sample_step(*mosaic.shape)
        sample = to_uint8(bilinear_samples(mosaic, step), self.bit_depth)
        return dynamic_range(sample, roi, high_pct=high_pct, step=1)
