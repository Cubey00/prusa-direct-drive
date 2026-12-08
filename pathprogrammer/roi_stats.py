"""The sensor circle in the camera image (region of interest) and how much of the camera's dynamic
range the image uses inside it, per colour channel. Pure (numpy only, no Qt).

The camera looks through the round sensor window; outside it the image is often blown out, which
says nothing about the lighting of the sensor. So the live preview shows only the circle and the
numbers below it are computed inside the circle only:

- `used_pct`: (high - low) / full scale, low/high = the LOW_PCT / HIGH_PCT percentiles (robust to a
  few hot or dead pixels). How much of the range the image spreads over.
- `clipped_pct`: share of the circle's pixels at full scale (saturated: lighting too bright or
  exposure too long); `dark_pct`: share at 0 (too dark).
- `low`, `high`, `mean`, `full_scale` in camera counts.

The circle is given as fractions of the frame, so it fits the full frame and the preview alike:
centre (x, y) as fraction of width / height, radius as fraction of the frame's short side.
"""
from dataclasses import dataclass

import numpy as np

LOW_PCT = 0.5               # percentiles that count as the darkest / brightest of the circle
HIGH_PCT = 99.5
MAX_SAMPLES = 400_000       # pixels per channel used for the statistics (the frame is subsampled)
DEFAULT_CENTRE = (0.5, 0.5)
DEFAULT_RADIUS = 0.5        # touches the short side of the frame
SENSOR_BITS = 12            # the IDS sensor: 16-bit frames hold 12-bit samples


@dataclass(frozen=True)
class Roi:
    centre: tuple = DEFAULT_CENTRE       # (x, y), fraction of width / height
    radius: float = DEFAULT_RADIUS       # fraction of min(width, height)

    def pixels(self, shape):
        """(cx, cy, r) in pixels of an image of this shape."""
        h, w = shape[:2]
        return self.centre[0] * w, self.centre[1] * h, self.radius * min(h, w)


def roi_from_settings(camera):
    """The Roi of machine_settings' [camera] section (defaults when its keys are not there)."""
    return Roi(tuple(getattr(camera, "roi_centre", DEFAULT_CENTRE) or DEFAULT_CENTRE),
               float(getattr(camera, "roi_radius", DEFAULT_RADIUS) or DEFAULT_RADIUS))


_MASKS = {}


def mask(shape, roi):
    """Boolean H x W mask, True inside the circle (cached per shape and roi)."""
    key = (shape[0], shape[1], roi)
    m = _MASKS.get(key)
    if m is None:
        h, w = shape[:2]
        cx, cy, r = roi.pixels(shape)
        y, x = np.ogrid[:h, :w]
        m = (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= r * r
        if len(_MASKS) > 16:
            _MASKS.clear()
        _MASKS[key] = m
    return m


def full_scale(dtype, bits=None):
    """Highest count a pixel can have: 255 for 8-bit frames, the 12-bit sensor's 4095 for 16-bit
    frames (unless `bits` says otherwise)."""
    dtype = np.dtype(dtype)
    if bits:
        return (1 << int(bits)) - 1
    if dtype == np.uint8:
        return 255
    if dtype.kind in "ui":
        return (1 << SENSOR_BITS) - 1
    return 1.0


def channel_names(frame):
    return ("Gray",) if frame.ndim == 2 or frame.shape[2] == 1 else ("R", "G", "B")[:frame.shape[2]]


def sample_step(h, w):
    """Every how many pixels dynamic_range samples an h x w frame."""
    return max(1, int(np.ceil(np.sqrt(h * w / MAX_SAMPLES))))


def dynamic_range(frame, roi=Roi(), bits=None, high_pct=HIGH_PCT, step=None):
    """Per channel inside the circle: {name: {used_pct, clipped_pct, dark_pct, low, high, mean,
    full_scale}}; `high` = the `high_pct` percentile ([lighting] high_percentile). An empty dict when
    the circle holds no pixels. `step=1`: the frame is already the subsample (preview_frames)."""
    frame = np.asarray(frame)
    h, w = frame.shape[:2]
    if step is None:
        step = sample_step(h, w)
    sub = frame[::step, ::step]
    m = mask(sub.shape, roi)
    if not m.any():
        return {}
    top = full_scale(frame.dtype, bits)
    names = channel_names(frame)
    planes = [sub] if sub.ndim == 2 else [sub[..., i] for i in range(len(names))]
    out = {}
    for name, plane in zip(names, planes):
        v = plane[m]
        if v.dtype.kind in "ui":
            counts = np.bincount(np.clip(v, 0, top).astype(np.int64), minlength=int(top) + 1)
            cum = np.cumsum(counts)
            n = int(cum[-1])
            low = int(np.searchsorted(cum, n * LOW_PCT / 100.0, side="left"))
            high = int(np.searchsorted(cum, n * high_pct / 100.0, side="left"))
            clipped, dark = int(counts[int(top)]), int(counts[0])
            mean = float(v.mean())
        else:
            n = v.size
            low, high = (float(p) for p in np.percentile(v, (LOW_PCT, high_pct)))
            clipped, dark = int(np.count_nonzero(v >= top)), int(np.count_nonzero(v <= 0))
            mean = float(v.mean())
        out[name] = {"used_pct": 100.0 * (high - low) / top, "clipped_pct": 100.0 * clipped / n,
                     "dark_pct": 100.0 * dark / n, "low": low, "high": high, "mean": mean,
                     "full_scale": top}
    return out


def advice(stats, clip_warn_pct=0.5, low_use_pct=40.0):
    """One line for the user: what the numbers say about the lighting, or "" when fine."""
    if not stats:
        return ""
    clipped = [k for k, s in stats.items() if s["clipped_pct"] > clip_warn_pct]
    if clipped:
        return f"{'/'.join(clipped)} saturated: less light or a shorter exposure"
    if max(s["high"] / s["full_scale"] for s in stats.values()) < low_use_pct / 100.0:
        return "image is dark: more light or a longer exposure"
    return ""


def summary(stats):
    """'R 87 % · G 91 % · B 64 %' (+ clipped shares when any), for the panel."""
    parts = []
    for name, s in stats.items():
        text = f"{name} {s['used_pct']:.0f} %"
        if s["clipped_pct"] >= 0.05:
            text += f" ({s['clipped_pct']:.1f} % clipped)"
        parts.append(text)
    return " · ".join(parts)


def masked_preview(image, roi=Roi(), crop=True):
    """The preview with everything outside the circle black, cropped to the circle's square
    (so the blown-out edge is not shown). A new contiguous array."""
    a = np.asarray(image)
    h, w = a.shape[:2]
    m = mask(a.shape, roi)
    out = a.copy()
    out[~m] = 0
    if crop:
        cx, cy, r = roi.pixels(a.shape)
        x0, x1 = max(0, int(np.floor(cx - r))), min(w, int(np.ceil(cx + r)))
        y0, y1 = max(0, int(np.floor(cy - r))), min(h, int(np.ceil(cy + r)))
        if x1 > x0 and y1 > y0:
            out = out[y0:y1, x0:x1]
    return np.ascontiguousarray(out)


# ---------------- LED colour suggestion ----------------
# The colour (R:G:B ratio) balances the camera channels against each other; the ring runs at its
# brightness limit with the strongest LED colour at 255; the exposure time sets the level. Most light
# in the shortest time: less blur while the gel moves and less share of the room light. Only when the
# camera's shortest exposure is still too bright does the brightness come down.
# TARGET / BAND / CLIP_PCT are the defaults; the app passes machine_settings' [lighting] values.
TARGET = 0.85               # the brightest of the circle (high percentile) per channel, fraction of full scale
BAND = (0.75, 0.92)         # every channel in here and nothing clipped: balanced
CLIP_PCT = 0.5              # more clipped than this (%): the channel is over, its true level unknown
CLIP_BACKOFF = 0.6          # ...so it is turned down by this factor and measured again
ALL_CLIP_BACKOFF = 0.25     # every channel clipped: no level known at all, the exposure drops faster
START_VALUE = 64            # an LED channel that is off gets this to see what it does
FULL_VALUE = 250            # the strongest LED colour at least this: the ring counts as fully driven
SAME_EXPOSURE = 0.02        # exposures this close (relative) count as the same


@dataclass(frozen=True)
class Suggestion:
    color: tuple             # (r, g, b) 0..255 for the LED ring
    brightness: int          # % (within the ring's limit)
    exposure_ms: float       # exposure time to set with it
    balanced: bool           # the current setting already fills every channel: nothing to change
    note: str = ""
    stuck: bool = False      # not balanced, but this IS the current setting (exposure at its range end)

    @property
    def hex(self):
        return "#{:02X}{:02X}{:02X}".format(*self.color)


def suggest_lighting(stats, color, brightness, exposure_ms, limit=100, exposure_range=(0.0, float("inf")),
                     target=TARGET, band=BAND, clip_pct=CLIP_PCT):
    """The LED ring colour and brightness and the exposure time that bring every camera channel's
    brightest part (the high percentile of `stats`) in the circle to `target` of full scale, from the stats measured with
    `color` / `brightness` / `exposure_ms`. The camera signal is linear in LED value x brightness x
    exposure (the Trinkey scales R, G, B by the brightness), and each camera channel is taken to see
    mainly its own LED colour: the colour filters overlap a little, so after applying, a second
    suggestion refines it. The ring goes to `limit` with the strongest colour at 255 and the exposure
    makes up the rest, within `exposure_range` (ms): below its shortest, the brightness comes down;
    beyond its longest, the image stays dark (raise the gain). Balanced: every channel within `band`
    with at most `clip_pct` % clipped. None without RGB stats or with the ring off."""
    if set(stats) != {"R", "G", "B"} or brightness <= 0 or max(color) <= 0 or exposure_ms <= 0:
        return None
    limit = int(limit)
    in_band = all(band[0] <= s["high"] / s["full_scale"] <= band[1] and s["clipped_pct"] <= clip_pct
                  for s in stats.values())
    e_min, e_max = exposure_range
    full_drive = brightness >= limit and max(color) >= FULL_VALUE
    if in_band and (full_drive or exposure_ms <= e_min * (1 + SAME_EXPOSURE)):
        return Suggestion(tuple(color), int(brightness), float(exposure_ms), True, "every channel is well filled")
    drive, notes = [], []
    all_clipped = all(s["clipped_pct"] > clip_pct for s in stats.values())
    for name, value in zip("RGB", color):
        s = stats[name]
        if value <= 0:
            want = START_VALUE * brightness
            notes.append(f"{name} LED was off")
        elif s["clipped_pct"] > clip_pct:
            want = value * brightness * (ALL_CLIP_BACKOFF if all_clipped else CLIP_BACKOFF)
            notes.append(f"{name} clipped")
        else:
            want = value * brightness * target * s["full_scale"] / max(s["high"], 1)
        drive.append(want * exposure_ms)            # LED value x brightness % x ms wanted per channel
    light = max(drive)                              # of the strongest LED colour
    new_e = light / (255.0 * limit)                 # with the ring fully driven
    new_b = limit
    if new_e < e_min:                               # the camera can't go that short: dim the ring
        new_e = e_min
        new_b = min(limit, max(1, int(np.ceil(light / (255.0 * e_min)))))
        notes.append(f"shortest exposure {e_min:g} ms: brightness lowered")
    elif new_e > e_max:
        new_e = e_max
        notes.append(f"longest exposure {e_max:g} ms and the ring at its {limit} % limit: still dark, "
                     "raise the gain")
    rgb = tuple(int(min(255, max(0, round(d / new_b / new_e)))) for d in drive)
    stuck = (rgb == tuple(color) and new_b == int(brightness)
             and abs(new_e - exposure_ms) <= SAME_EXPOSURE * exposure_ms)
    if notes and not stuck:
        notes.append("apply, then suggest again")
    return Suggestion(rgb, new_b, float(new_e), False, "; ".join(notes), stuck)
