"""Slanted-edge SFR prototype with explicit sampling units.

Fit a straight edge from derivative centroids (or, when the blur is too wide for those,
from the middle-level crossings), project original samples onto its
normal, bin at 4x, differentiate, Tukey-window and correct the central derivative
transfer function. No image rotation/resampling. Validated against Gaussian edges
in tests; this is not an ISO 12233 conformance claim.
"""
from dataclasses import dataclass
import numpy as np
from scipy.ndimage import gaussian_filter
from scipy.signal.windows import tukey
from .quality import QualityThresholds


@dataclass
class SFRResult:
    mtf50_cpp: float | None
    fixed_mtf: float
    angle_deg: float
    contrast: float
    frequencies_cpp: np.ndarray
    mtf: np.ndarray


def _narrow_edge_line(a, span, quality):
    """(slope, intercept, residual) from derivative centroids within 5 px of each row's
    steepest point; None when that does not give a straight edge (e.g. a wide blur, whose
    steepest point jumps around with the noise)."""
    derivative = np.abs(np.diff(a, axis=1))
    x = np.arange(a.shape[1] - 1) + 0.5
    # Restrict fitting to the strongest local edge in each row.
    peak = derivative.argmax(axis=1)
    weights = derivative * (np.abs(x[None, :] - peak[:, None]) <= 5)
    mass = weights.sum(axis=1)
    y = np.arange(a.shape[0], dtype=float)
    good = mass > span * 0.3
    if good.sum() < 0.8 * len(y):
        return None
    centres = (weights * x).sum(axis=1) / np.maximum(mass, 1e-12)
    slope, intercept = np.polyfit(y[good], centres[good], 1)
    residual = float(np.std(centres[good] - (slope * y[good] + intercept)))
    return (slope, intercept, residual) if residual <= quality.max_edge_residual_px else None


def _wide_edge_line(a, low, high):
    """(slope, intercept, residual) from where each row crosses the middle level: holds on an
    edge blurred over many pixels. Rows are smoothed for this localization only; the SFR
    still uses the original samples. None when fewer than 80% of the rows cross."""
    rows = gaussian_filter(a, 1.5)
    if rows[:, :3].mean() > rows[:, -3:].mean():
        rows, flipped = rows[:, ::-1], True
    else:
        flipped = False
    middle = (low + high) / 2
    y, centres = [], []
    for i, row in enumerate(rows):
        rising = np.flatnonzero((row[:-1] < middle) & (row[1:] >= middle))
        if len(rising) == 1:
            k = rising[0]
            y.append(i)
            centres.append(k + (middle - row[k]) / (row[k+1] - row[k]))
    if len(y) < 0.8 * len(a):
        return None
    y, centres = np.array(y, float), np.array(centres)
    if flipped:
        centres = a.shape[1] - 1 - centres
    slope, intercept = np.polyfit(y, centres, 1)
    return slope, intercept, float(np.std(centres - (slope * y + intercept)))


def edge_width(roi, *, horizontal=False, sensor_pitch=1.0):
    """20-80% width of the edge in sensor pixels, or None. A focus measure that still
    responds far out of focus, where the MTF at the fixed frequency has dropped to zero."""
    a = np.asarray(roi, dtype=float)
    a = gaussian_filter(a.T if horizontal else a, 1.0)
    if a[:, :3].mean() > a[:, -3:].mean():
        a = a[:, ::-1]
    low, high = np.percentile(a, [10, 90])
    if high - low < 0.03:
        return None
    columns = []
    for fraction in (0.2, 0.8):
        level = low + fraction * (high - low)
        found = []
        for row in a:
            rising = np.flatnonzero((row[:-1] < level) & (row[1:] >= level))
            if len(rising):
                k = rising[0]
                found.append(k + (level - row[k]) / (row[k+1] - row[k]))
        if len(found) < 0.8 * len(a):
            return None
        columns.append(float(np.median(found)))
    width = (columns[1] - columns[0]) * sensor_pitch
    return width if width > 0 else None


def slanted_edge(roi, fixed_frequency_cpp=0.1, oversampling=4, *, horizontal=False,
                 sensor_pitch=1.0, quality=None):
    quality = quality or QualityThresholds()
    a = np.asarray(roi, dtype=float)
    if horizontal:
        a = a.T
    if a.ndim != 2 or min(a.shape) < 16 or not np.isfinite(a).all():
        raise ValueError("ROI must be finite, 2D and at least 16 pixels on each side")
    if not 0 < fixed_frequency_cpp < 0.5 / sensor_pitch:
        raise ValueError("Fixed frequency exceeds analysis sampling Nyquist")
    low, high = np.percentile(a, [10, 90])
    contrast = (high - low) / max(high + low, 1e-12)
    if contrast < quality.min_contrast or high - low < quality.min_edge_span:
        raise ValueError("Low edge contrast")
    if np.mean((a <= 0) | (a >= 1)) > quality.max_clipped_fraction:
        raise ValueError("Clipped edge ROI")
    line = _narrow_edge_line(a, high - low, quality)
    if line is None:
        line = _wide_edge_line(a, low, high)
        if line is None:
            raise ValueError("Edge not visible throughout ROI")
        if line[2] > quality.max_edge_residual_px:
            raise ValueError("Edge is curved, distorted or poorly localized")
    slope, intercept, _ = line
    angle = float(np.degrees(np.arctan(abs(slope))))
    if not quality.min_angle_deg <= angle <= quality.max_angle_deg:
        raise ValueError(f"Edge angle {angle:.2f} degrees outside configured limits")
    yy, xx = np.indices(a.shape)
    distance = (xx - slope * yy - intercept) / np.sqrt(1 + slope * slope)
    radius = min(32, int(min(-distance.min(), distance.max())) - 2)
    if radius < 4:
        raise ValueError("Insufficient edge margin")
    bins = np.arange(-radius, radius + 1 / oversampling, 1 / oversampling)
    sums, _ = np.histogram(distance, bins=bins, weights=a)
    counts, _ = np.histogram(distance, bins=bins)
    if np.any(counts == 0):
        raise ValueError("Insufficient subpixel phase coverage")
    esf = sums / counts
    lsf = np.gradient(esf, 1 / oversampling)
    # A broad flat centre avoids artificially sharpening broad, defocused LSFs.
    lsf *= tukey(len(lsf), alpha=0.25)
    mtf = np.abs(np.fft.rfft(lsf))
    if mtf[0] < 1e-10:
        raise ValueError("Degenerate edge")
    mtf /= mtf[0]
    frequency = np.fft.rfftfreq(len(lsf), d=1 / oversampling)
    mtf *= np.minimum(10, 1 / np.maximum(np.sinc(2 * frequency / oversampling), 1e-9))
    use = frequency <= 0.5
    frequency, mtf = frequency[use] / sensor_pitch, mtf[use]
    crossing = np.flatnonzero(mtf <= 0.5)
    mtf50 = None
    if len(crossing) and crossing[0] > 0:
        i = crossing[0]
        mtf50 = float(np.interp(0.5, mtf[i-1:i+1][::-1], frequency[i-1:i+1][::-1]))
    return SFRResult(mtf50, float(np.interp(fixed_frequency_cpp, frequency, mtf)), angle,
                     float(contrast), frequency, mtf)
