"""Set the camera exposure, and the LED ring when that is not enough, so the chart's paper is
bright but not clipped. Pure control loop: the camera and the ring are passed in.

The signal is taken as linear in exposure x LED brightness. The exposure does the work; the ring is
dimmed only below the shortest exposure and raised only above LONG_EXPOSURE_US. Levels are read on
the plane the MTF is measured on (green), over the whole frame, so the brightest paper decides.
"""
from dataclasses import dataclass

import numpy as np

from .acquisition import analysis_plane

CLIP_BACKOFF = 0.4            # a clipped frame does not say how much too bright it is
LONG_EXPOSURE_US = 100_000.0  # longer than this: more LED light first
MAX_STEPS = 10


@dataclass(frozen=True)
class LightTarget:
    target: float = 0.85                # brightest paper, fraction of full scale
    band: tuple = (0.75, 0.92)          # good enough: nothing is changed
    high_percentile: float = 99.5
    clip_fraction: float = 0.005
    exposure_us: tuple = (50.0, 2_000_000.0)

    @classmethod
    def from_settings(cls, lighting):
        """[lighting] of machine_settings.toml, the values "Balance LED ring" uses."""
        return cls(lighting.target_level, tuple(lighting.band), lighting.high_percentile,
                   lighting.clip_pct / 100, (lighting.exposure_min_ms * 1000, lighting.exposure_max_ms * 1000))


def levels(capture, light):
    """(brightest part, clipped share) of the analysis plane."""
    plane, _ = analysis_plane(capture.pixels, capture.metadata)
    sample = plane[::2, ::2]
    return float(np.percentile(sample, light.high_percentile)), float(np.mean(sample >= 1))


def next_setting(high, clipped, exposure_us, brightness, limit, light):
    """(exposure_us, brightness) to try next. `brightness` is None when the ring's setting is not
    known, `limit` None without a ring; the brightness comes back unchanged unless it must move."""
    factor = CLIP_BACKOFF if clipped > light.clip_fraction else light.target / max(high, 0.02)
    want = exposure_us * factor
    shortest, longest = light.exposure_us
    if limit and want > LONG_EXPOSURE_US and (brightness is None or brightness < limit):
        gain = limit / brightness if brightness else 1.0
        return float(np.clip(min(want / gain, LONG_EXPOSURE_US), shortest, longest)), int(limit)
    if limit and brightness and brightness > 1 and want < shortest:
        return shortest, max(1, min(brightness - 1, int(brightness * want / shortest)))
    return float(np.clip(want, shortest, longest)), brightness


def adjust(camera, light, ring=None, *, reduce_only=False, check_abort=lambda: None, on_frame=lambda capture: None):
    """Change the camera's exposure (and the ring) until the paper is in the band.

    `camera` has fresh(), capture() and set_exposure(us); `ring` has setting() -> (brightness or
    None, limit or None) and set_brightness(pct) -> bool. `reduce_only`: leave a darker frame alone.
    Returns a dict for the log: ok, exposure_us, led_brightness_pct, high, clipped_fraction, note."""
    steps, exposure = [], None
    brightness, limit = ring.setting() if ring else (None, None)
    for _ in range(MAX_STEPS):
        check_abort()
        camera.fresh()
        capture = camera.capture()
        on_frame(capture)
        high, clipped = levels(capture, light)
        exposure = float(capture.metadata["exposure_us"])
        steps.append(dict(exposure_us=exposure, led_brightness_pct=brightness, high=high, clipped_fraction=clipped))
        bright = high > light.band[1] or clipped > light.clip_fraction
        ok = not bright and (high >= light.band[0] or reduce_only)
        if ok:
            break
        new_exposure, new_brightness = next_setting(high, clipped, exposure, brightness, limit, light)
        check_abort()
        ring_changed = new_brightness != brightness
        if ring_changed and not ring.set_brightness(new_brightness):
            limit, ring_changed = None, False       # the ring does not answer: exposure only
            continue
        if not ring_changed and abs(new_exposure - exposure) <= 0.01 * exposure:
            break                                   # at the end of the range
        brightness = new_brightness
        camera.set_exposure(new_exposure)
    note = ""
    if not ok:
        note = ("The image is still overexposed. Dim the light on the chart or lower the gain." if bright else
                "The image is still dark. Add light or raise the gain.")
    return dict(ok=ok, overexposed=bright, exposure_us=exposure, led_brightness_pct=brightness, high=high,
                clipped_fraction=clipped, note=note, steps=steps)


def describe(result):
    led = "" if result["led_brightness_pct"] is None else f", LED ring {result['led_brightness_pct']}%"
    text = (f"Exposure {result['exposure_us']:.0f} µs{led}: brightest paper at {100*result['high']:.0f}% "
            f"of full scale, {100*result['clipped_fraction']:.1f}% clipped.")
    return f"{text} {result['note']}".strip()
