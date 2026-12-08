"""Sensor circle: the preview shows only the circle, the dynamic range is measured inside it."""
import shutil

import numpy as np
import pytest
from PySide6.QtCore import QSettings

import machine_settings
from pathprogrammer import camera_feed, roi_stats
from pathprogrammer.camera_feed import CameraFeed, CameraSettingsResult
from pathprogrammer.roi_stats import Roi
from pathprogrammer.ui import photo_panel
from pathprogrammer.ui.photo_panel import PhotoPanel
from pathprogrammer.ui.balance_settings import BalanceSettingsDialog, lighting_values, save_lighting
from pathprogrammer.ui.roi_dialog import RoiDialog, save_roi


def blown_out_frame(h=300, w=400, inside=(40, 120, 200)):
    """Saturated outside the central circle (radius = half the height), a known level per channel inside."""
    f = np.full((h, w, 3), 255, np.uint8)
    m = roi_stats.mask(f.shape, Roi())
    f[m] = inside
    return f


def test_mask_is_the_central_circle():
    m = roi_stats.mask((100, 200), Roi())
    assert m[50, 100] and not m[0, 0] and not m[50, 0] and not m[50, 199]
    assert m.sum() == pytest.approx(np.pi * 50 ** 2, rel=0.02)
    m = roi_stats.mask((100, 200), Roi((0.25, 0.5), 0.2))
    assert m[50, 50] and not m[50, 100]


def test_blown_out_edge_does_not_count():
    s = roi_stats.dynamic_range(blown_out_frame(), Roi())
    assert list(s) == ["R", "G", "B"]
    for name, level in zip("RGB", (40, 120, 200)):
        assert s[name]["clipped_pct"] == 0 and s[name]["mean"] == pytest.approx(level)
        assert s[name]["low"] == s[name]["high"] == level and s[name]["used_pct"] == 0
    whole = roi_stats.dynamic_range(blown_out_frame(), Roi(radius=1.0))
    assert whole["R"]["clipped_pct"] > 10


def test_used_share_and_clipping_per_channel():
    f = np.zeros((200, 200, 3), np.uint8)
    f[..., 0] = np.tile(np.linspace(0, 255, 200).astype(np.uint8), (200, 1))   # R: whole range
    f[..., 1] = np.tile(np.linspace(100, 150, 200).astype(np.uint8), (200, 1))  # G: a fifth
    f[..., 2] = 255                                                             # B: saturated
    s = roi_stats.dynamic_range(f, Roi(radius=0.5))
    assert s["R"]["used_pct"] > 90
    assert 15 < s["G"]["used_pct"] < 22
    assert s["B"]["clipped_pct"] == 100
    assert "B saturated" in roi_stats.advice(s)
    assert roi_stats.summary(s).startswith("R ")


def test_dark_image_and_16_bit_frames():
    dark = np.full((100, 100), 30, np.uint16)          # 12-bit samples
    s = roi_stats.dynamic_range(dark, Roi())
    assert list(s) == ["Gray"] and s["Gray"]["full_scale"] == 4095
    assert "dark" in roi_stats.advice(s)
    s = roi_stats.dynamic_range(np.full((100, 100), 4095, np.uint16), Roi())
    assert s["Gray"]["clipped_pct"] == 100


def test_masked_preview_hides_the_edge_and_crops_to_the_circle():
    p = roi_stats.masked_preview(blown_out_frame(), Roi())
    assert p.shape == (300, 300, 3)
    assert (p[0, 0] == 0).all() and tuple(p[150, 150]) == (40, 120, 200)
    assert p.flags["C_CONTIGUOUS"]


def test_circle_settings_load_and_save(tmp_path):
    path = tmp_path / "s.toml"
    shutil.copy(machine_settings.DEFAULT_PATH, path)
    assert roi_stats.roi_from_settings(machine_settings.load(path).camera) == Roi()
    s = save_roi(Roi((0.45, 0.55), 0.4), path)
    assert s.camera.roi_centre == (0.45, 0.55) and s.camera.roi_radius == 0.4
    with pytest.raises(machine_settings.SettingsError):
        save_roi(Roi((1.5, 0.5), 0.4), path)
    assert machine_settings.load(path).camera.roi_radius == 0.4     # nothing written


class Cam:
    def snap(self):
        return blown_out_frame()

    def set_exposure(self, us):
        pass

    def set_gain(self, g):
        pass

    def close(self):
        pass


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(camera_feed, "FRAME_INTERVAL_S", 0.01)
    monkeypatch.delenv(camera_feed.DISABLE_ENV, raising=False)


def test_feed_reports_statistics_of_the_full_frame(live):
    stats = []
    feed = CameraFeed(lambda f: None, lambda c, m: None, lambda *a: None, Cam,
                      on_stats=lambda frame_stats, _: stats.append(frame_stats))
    feed.start()
    try:
        for _ in range(200):
            if stats:
                break
            import time
            time.sleep(0.01)
    finally:
        feed.release()
    assert stats and stats[0]["G"]["mean"] == pytest.approx(120)


def test_panel_shows_only_the_circle_and_the_range(qtbot, tmp_path, live):
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    panel = PhotoPanel(settings, open_camera=Cam)
    qtbot.addWidget(panel)
    try:
        qtbot.waitUntil(lambda: bool(panel.last_stats), timeout=5000)
        qtbot.waitUntil(lambda: "Dynamic range in circle" in panel.range_label.text(), timeout=5000)
        assert "R 0 %" in panel.range_label.text()
        assert panel.roi_only.isChecked()
        img = panel.preview_image(blown_out_frame())
        assert (img.width(), img.height()) == (300, 300)
        assert img.pixelColor(0, 0).red() == 0                 # the blown-out corner is black
        panel.roi_only.setChecked(False)
        assert settings.value("camera/roi_only", type=bool) is False
        img = panel.preview_image(blown_out_frame())
        assert (img.width(), img.height()) == (400, 300)

        panel.roi_only.setChecked(True)
        dlg = RoiDialog(panel, path=tmp_path / "unused.toml")
        assert panel.preview_image(blown_out_frame()).width() == 400   # whole image while setting it
        dlg.r.setValue(25)
        assert panel.roi.radius == 0.25 and panel.feed.roi.radius == 0.25
        dlg.reject()
        assert panel.roi == Roi() and panel.preview_image(blown_out_frame()).width() == 300
    finally:
        panel.shutdown()


# ---------------- LED colour suggestion ----------------
# camera channel response per LED channel (counts per LED value x brightness % x ms of exposure): mostly
# diagonal, a little overlap of the colour filters, like a real Bayer sensor
RESPONSE = np.array([[0.060, 0.010, 0.002],
                     [0.012, 0.090, 0.015],
                     [0.003, 0.012, 0.030]])
EXPOSURES = (0.05, 2000.0)


def simulated_stats(color, brightness, exposure_ms=1.0, response=RESPONSE):
    """Stats of a flat-lit circle: the brightest part of each channel from the linear response."""
    level = response @ (np.array(color, float) * brightness) * exposure_ms
    f = np.zeros((100, 100, 3), np.uint8)
    for i in range(3):
        f[..., i] = np.tile(np.linspace(0.3, 1.0, 100) * min(level[i], 255), (100, 1)).astype(np.uint8)
        if level[i] > 255:
            f[:, -30:, i] = 255
    return roi_stats.dynamic_range(f, Roi(radius=0.5))


def balance(color, brightness, exposure, limit=100, exposures=EXPOSURES, steps=6):
    for _ in range(steps):
        sug = roi_stats.suggest_lighting(simulated_stats(color, brightness, exposure), color, brightness,
                                         exposure, limit, exposures)
        if sug.balanced or sug.stuck:
            return sug, color, brightness, exposure
        color, brightness, exposure = sug.color, sug.brightness, sug.exposure_ms
    return sug, color, brightness, exposure


def test_suggestion_drives_the_ring_fully_and_shortens_the_exposure():
    """White at 10 % for 10 ms: G saturates, B dim. Balanced: the ring at its limit with the strongest
    colour at 255, and a much shorter exposure that gives the same level."""
    sug, color, brightness, exposure = balance((255, 255, 255), 10, 10.0, limit=75)
    assert sug.balanced
    highs = [s["high"] / 255 for s in simulated_stats(color, brightness, exposure).values()]
    assert all(0.75 <= h <= 0.92 for h in highs)
    assert brightness == 75 and max(color) >= roi_stats.FULL_VALUE
    assert exposure < 10.0 / 4


def test_suggestion_lengthens_the_exposure_when_too_dark():
    sug = roi_stats.suggest_lighting(simulated_stats((255, 255, 255), 5, 0.1), (255, 255, 255), 5, 0.1,
                                     limit=10, exposure_range=EXPOSURES)
    assert sug.brightness == 10 and sug.exposure_ms > 0.1 and not sug.balanced


def test_in_band_but_dim_ring_still_moves_to_full_drive():
    """Well filled with a dim ring and a long exposure: not balanced yet, the light goes into the
    ring and the exposure gets shorter."""
    color, brightness, exposure = (100, 60, 255), 20, 2.0
    level = RESPONSE @ (np.array(color, float) * brightness) * exposure
    exposure *= 0.85 * 255 / level.max()             # brightest channel at ~85 %
    sug = roi_stats.suggest_lighting(simulated_stats(color, brightness, exposure), color, brightness,
                                     exposure, 75, EXPOSURES)
    assert not sug.balanced and sug.brightness == 75 and max(sug.color) == 255
    assert sug.exposure_ms < exposure


def test_shortest_exposure_lowers_the_brightness():
    """So much light that even the camera's shortest exposure is too long: only then the ring dims."""
    sug, color, brightness, exposure = balance((255, 255, 255), 75, 1.0, limit=75, exposures=(0.5, 2000.0))
    assert sug.balanced and exposure == 0.5 and brightness < 75
    highs = [s["high"] / 255 for s in simulated_stats(color, brightness, exposure).values()]
    assert all(0.75 <= h <= 0.92 for h in highs)


def test_longest_exposure_says_raise_the_gain_and_stops():
    sug = roi_stats.suggest_lighting(simulated_stats((255, 255, 255), 75, 1.0, RESPONSE / 1000),
                                     (255, 255, 255), 75, 1.0, 75, (0.05, 2.0))
    assert sug.exposure_ms == 2.0 and "gain" in sug.note
    stuck = roi_stats.suggest_lighting(simulated_stats(sug.color, 75, 2.0, RESPONSE / 1000),
                                       sug.color, 75, 2.0, 75, (0.05, 2.0))
    assert stuck.stuck and not stuck.balanced     # nothing left to change: the balance loop stops


def test_no_suggestion_without_colour_or_light():
    gray = roi_stats.dynamic_range(np.full((50, 50), 100, np.uint8), Roi())
    assert roi_stats.suggest_lighting(gray, (255, 255, 255), 10, 1.0) is None
    stats = simulated_stats((255, 255, 255), 10)
    assert roi_stats.suggest_lighting(stats, (255, 255, 255), 0, 1.0) is None
    sug = roi_stats.suggest_lighting(simulated_stats((255, 0, 255), 10), (255, 0, 255), 10, 1.0)
    assert sug.color[1] > 0 and "G LED was off" in sug.note


def test_panel_suggests_and_applies_after_new_frames(qtbot, tmp_path):
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    panel = PhotoPanel(settings)                    # no camera: stats are fed by hand
    qtbot.addWidget(panel)
    try:
        panel.exposure.setValue(10.0)
        stats = simulated_stats((255, 255, 255), 10, 10.0)
        report_stats(panel, stats)
        assert panel.suggestion is None and not panel.suggest_btn.isEnabled()
        panel.lighting._limit, panel.lighting._applied = 50, ("#FFFFFF", 10)   # ring applied white 10 %
        for _ in range(photo_panel.SUGGEST_SETTLE_FRAMES):
            report_stats(panel, stats)
            assert panel.suggestion is None and "waiting" in panel.suggest_label.text()
        report_stats(panel, stats)
        sug = panel.suggestion
        assert sug is not None and panel.suggest_btn.isEnabled() and sug.hex in panel.suggest_label.text()
        assert panel.apply_suggestion()
        assert panel.lighting.color.name().upper() == sug.hex
        assert panel.lighting.brightness.value() == sug.brightness == 50 and panel.lighting.applying
        assert panel.exposure.value() == pytest.approx(sug.exposure_ms, abs=0.001) and sug.exposure_ms < 10.0
        assert not panel.suggest_btn.isEnabled()
        panel.set_run_locked(True, "run")
        panel.suggestion = sug
        assert not panel.apply_suggestion()             # never during a measuring run
    finally:
        panel.shutdown()


def report_stats(panel, stats):
    settings = CameraSettingsResult(panel._settings_revision, panel.exposure.value() * 1000, panel.gain.value())
    panel._on_stats(stats, settings)


def test_balance_uses_camera_readback_and_stops_on_a_failed_change(qtbot, tmp_path):
    panel = PhotoPanel(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat))
    qtbot.addWidget(panel)
    try:
        panel.exposure.setValue(2000)
        panel.lighting._limit, panel.lighting._applied = 75, ("#FFFFFF", 40)
        settings = CameraSettingsResult(panel._settings_revision, 10_000, 1.0, (5000, 20_000))
        dark = roi_stats.dynamic_range(np.full((20, 20, 3), 16, np.uint8))
        for _ in range(photo_panel.SUGGEST_SETTLE_FRAMES + 1):
            panel._on_stats(dark, settings)
        assert panel.suggestion.exposure_ms == 20
        assert "Camera applied 10 ms" in panel.camera_readback.text()

        stats = roi_stats.dynamic_range(np.full((20, 20, 3), 64, np.uint8))
        panel._on_stats(stats, settings)
        assert panel.suggestion.exposure_ms == pytest.approx(18.0625)
        assert panel.balance_lighting()
        assert panel._settings_revision != settings.revision

        # A queued frame from before the change cannot cause another update.
        panel._on_stats(stats, settings)
        assert panel.suggestion is None and panel.suggest_btn.text() == "Stop balancing"

        failed = CameraSettingsResult(panel._settings_revision, error="exposure is not writable")
        panel._on_stats(stats, failed)
        assert panel.suggest_btn.text() == "Balance LED ring" and not panel.suggest_btn.isEnabled()
        assert "exposure is not writable" in panel.suggest_label.text()
    finally:
        panel.shutdown()


def test_balance_repeats_until_balanced(qtbot, tmp_path):
    """The panel's balance loop against the simulated camera: apply, new frames, suggest again."""
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    panel = PhotoPanel(settings)
    qtbot.addWidget(panel)
    ring = panel.lighting
    try:
        ring._limit, ring._applied = 75, ("#FFFFFF", 10)
        panel.exposure.setValue(10.0)

        def frame():
            ring._apply_finished("") if ring.applying else None      # the ring confirms at once
            c, b = ring.applied_setting()
            report_stats(panel, simulated_stats(c, b, panel.exposure.value()))

        for _ in range(photo_panel.SUGGEST_SETTLE_FRAMES + 1):
            frame()
        assert panel.balance_lighting() and panel.suggest_btn.text() == "Stop balancing"
        for _ in range(60):
            frame()
            if not panel._balance_steps:
                break
        assert "balanced" in panel.suggest_label.text() and panel.suggest_btn.text() == "Balance LED ring"
        c, b = ring.applied_setting()
        e = panel.exposure.value()
        assert all(0.75 <= s["high"] / 255 <= 0.92 for s in simulated_stats(c, b, e).values())
        assert b == 75 and max(c) >= roi_stats.FULL_VALUE and e < 10.0     # full ring, short exposure

        ring._applied = ("#FFFFFF", 10)
        panel.exposure.setValue(10.0)                 # pressing again while balancing stops it
        for _ in range(photo_panel.SUGGEST_SETTLE_FRAMES + 1):
            frame()
        assert panel.balance_lighting()
        assert not panel.balance_lighting() and panel._balance_steps == 0
    finally:
        panel.shutdown()


# ---------------- balance settings ([lighting]) ----------------
def test_high_percentile_is_settable():
    f = np.zeros((100, 100), np.uint8)
    f[:, :] = 100
    f[:2, :] = 250                                  # 2 % bright pixels (inside the circle: some of them)
    roi = Roi(radius=1.0)                           # the whole frame
    assert roi_stats.dynamic_range(f, roi)["Gray"]["high"] == 250
    assert roi_stats.dynamic_range(f, roi, high_pct=95)["Gray"]["high"] == 100


def test_suggestion_uses_the_given_target_band_and_clip_tolerance():
    target, band = 0.6, (0.55, 0.65)
    color, brightness, exposure = (255, 255, 255), 10, 10.0
    for _ in range(8):
        sug = roi_stats.suggest_lighting(simulated_stats(color, brightness, exposure), color, brightness,
                                         exposure, 75, EXPOSURES, target=target, band=band)
        if sug.balanced:
            break
        color, brightness, exposure = sug.color, sug.brightness, sug.exposure_ms
    assert sug.balanced
    highs = [s["high"] / 255 for s in simulated_stats(color, brightness, exposure).values()]
    assert all(0.55 <= h <= 0.65 for h in highs)
    clipped = simulated_stats((255, 255, 255), 75, 1.0)          # every channel clips ~25 %
    assert not roi_stats.suggest_lighting(clipped, (255, 255, 255), 75, 1.0, 75, EXPOSURES).balanced
    # with a huge clip tolerance nothing counts as clipped (but the levels are still out of band)
    sug = roi_stats.suggest_lighting(clipped, (255, 255, 255), 75, 1.0, 75, EXPOSURES, clip_pct=50)
    assert "clipped" not in sug.note


def test_lighting_settings_save(tmp_path):
    path = tmp_path / "s.toml"
    shutil.copy(machine_settings.DEFAULT_PATH, path)
    s = save_lighting(lighting_values(0.7, (0.6, 0.8), 99.9, 0.1, 0.5, 100), path)
    li = machine_settings.load(path).lighting
    assert li == s.lighting == machine_settings.Lighting(0.7, (0.6, 0.8), 99.9, 0.1, 0.5, 100.0)
    with pytest.raises(machine_settings.SettingsError):
        save_lighting(lighting_values(0.9, (0.6, 0.8), 99.9, 0.1, 0.5, 100), path)   # target out of band
    assert machine_settings.load(path).lighting == li                                # nothing written


def test_balance_settings_dialog_saves_and_the_panel_uses_them(qtbot, tmp_path, monkeypatch):
    path = tmp_path / "s.toml"
    shutil.copy(machine_settings.DEFAULT_PATH, path)
    settings = QSettings(str(tmp_path / "q.ini"), QSettings.IniFormat)
    panel = PhotoPanel(settings)
    qtbot.addWidget(panel)
    warnings = []
    monkeypatch.setattr("pathprogrammer.ui.balance_settings.QMessageBox.warning",
                        lambda *a: warnings.append(a[2]))
    try:
        assert panel.balance == machine_settings.SETTINGS.lighting
        assert panel.balance_settings_btn.isEnabled()
        dlg = BalanceSettingsDialog(panel, path=path)
        dlg.target.setValue(95)                     # above the accepted band: refused, nothing written
        dlg.save()
        assert warnings and "band" in warnings[0] and dlg.saved is None
        assert machine_settings.load(path).lighting == machine_settings.SETTINGS.lighting
        dlg.target.setValue(70)
        dlg.band_low.setValue(65)
        dlg.band_high.setValue(75)
        dlg.percentile.setValue(99.9)
        dlg.exp_min.setValue(1.0)
        dlg.save()
        li = machine_settings.load(path).lighting
        assert li.target_level == 0.7 and li.band == (0.65, 0.75) and li.exposure_min_ms == 1.0
        assert panel.balance == li and panel.feed.high_pct == 99.9
        assert "70%" in panel.suggest_label.toolTip() and "99.9th" in panel.range_label.toolTip()

        dlg = BalanceSettingsDialog(panel, path=path)
        dlg._defaults()
        assert dlg.values() == lighting_values(0.85, (0.75, 0.92), 99.5, 0.5, 0.05, 2000.0)
        dlg.reject()

        panel.set_run_locked(True, "run")           # not during a measuring run
        assert not panel.balance_settings_btn.isEnabled()
        panel.set_run_locked(False)
        assert panel.balance_settings_btn.isEnabled()
    finally:
        panel.shutdown()


def test_panel_balances_to_the_saved_target(qtbot, tmp_path):
    settings = QSettings(str(tmp_path / "q.ini"), QSettings.IniFormat)
    panel = PhotoPanel(settings)
    qtbot.addWidget(panel)
    ring = panel.lighting
    try:
        panel.set_balance_settings(machine_settings.Lighting(0.6, (0.55, 0.65), 99.5, 0.5, 0.05, 2000.0))
        ring._limit, ring._applied = 75, ("#FFFFFF", 10)
        panel.exposure.setValue(10.0)

        def frame():
            ring._apply_finished("") if ring.applying else None
            c, b = ring.applied_setting()
            report_stats(panel, simulated_stats(c, b, panel.exposure.value()))

        for _ in range(photo_panel.SUGGEST_SETTLE_FRAMES + 1):
            frame()
        assert panel.balance_lighting()
        for _ in range(60):
            frame()
            if not panel._balance_steps:
                break
        assert "balanced" in panel.suggest_label.text()
        c, b = ring.applied_setting()
        highs = [s["high"] / 255 for s in simulated_stats(c, b, panel.exposure.value()).values()]
        assert all(0.55 <= h <= 0.65 for h in highs)
    finally:
        panel.shutdown()
