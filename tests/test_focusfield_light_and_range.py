"""Automatic exposure / LED ring, the proposed sweep, and blurred or tilted outer edges."""
from dataclasses import replace
import json
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.special import erf

from tests.focusfield_base import add_base_panel
from focusfield.acquisition import Capture, capture_metadata
from focusfield.config import Recipe, simulation_fixture
from focusfield.controller import ScanController
from focusfield.exposure import LONG_EXPOSURE_US, LightTarget, adjust
from focusfield.focus_fit import MIN_PEAK_CHANGE, MIN_PEAK_MTF50, fit_peak
from focusfield.focus_range import edge_trend, propose_range
from focusfield.hardware import SimCamera, SimStage
from focusfield.sfr import edge_width, slanted_edge
from machine_settings import SETTINGS

LIGHT = LightTarget()


class Ring:
    def __init__(self, brightness=50, limit=80, answers=True):
        self.brightness, self.limit, self.answers, self.calls = brightness, limit, answers, []

    def setting(self):
        return self.brightness, self.limit

    def set_brightness(self, value):
        self.calls.append(value)
        if self.answers:
            self.brightness = value
        return self.answers


class Camera:
    """White paper whose level is `gain` x exposure x ring brightness, clipped at full scale."""
    def __init__(self, level_per_ms, exposure_us=10000., ring=None):
        self.k, self.exposure, self.ring, self.n = level_per_ms, exposure_us, ring, 0

    def fresh(self):
        pass

    def set_exposure(self, us):
        self.exposure = us

    def capture(self):
        self.n += 1
        led = self.ring.brightness / 50 if self.ring else 1
        level = min(1, self.k * self.exposure / 1000 * led)
        pixels = np.full((40, 40), round(level * 4095), np.uint16)
        return Capture(pixels, capture_metadata("Mono12", "CAM", self.exposure, 1., device_frame_id=self.n))


@pytest.mark.parametrize("level_per_ms", [0.25, 0.085, 0.01])
def test_exposure_reaches_the_band_without_touching_the_ring(level_per_ms):
    ring = Ring()
    result = adjust(Camera(level_per_ms, ring=ring), LIGHT, ring)
    assert result["ok"] and 0.75 <= result["high"] <= 0.92 and result["clipped_fraction"] == 0
    assert not ring.calls


def test_ring_dims_below_the_shortest_exposure_and_brightens_before_long_ones():
    ring = Ring()
    result = adjust(Camera(60., ring=ring), LIGHT, ring)
    assert result["ok"] and ring.brightness < 50 and result["exposure_us"] >= 50
    ring = Ring(brightness=5)
    result = adjust(Camera(0.05, ring=ring), LIGHT, ring)
    assert result["ok"] and ring.brightness == 80 and result["exposure_us"] <= LONG_EXPOSURE_US


def test_silent_ring_or_no_ring_falls_back_to_the_exposure():
    ring = Ring(brightness=5, answers=False)
    assert adjust(Camera(0.05, ring=ring), LIGHT, ring)["ok"] and len(ring.calls) == 1
    assert adjust(Camera(0.05), LIGHT)["ok"]


def test_hopeless_light_is_reported():
    bright = adjust(Camera(1000.), LIGHT)
    assert not bright["ok"] and bright["overexposed"] and "overexposed" in bright["note"]
    dark = adjust(Camera(1e-6), LIGHT)
    assert not dark["ok"] and not dark["overexposed"] and "dark" in dark["note"]


class LitCamera(SimCamera):
    """The simulated chart, brighter the closer it is, with a real exposure response."""
    def fresh(self):
        pass

    def set_exposure(self, us):
        self.recipe = replace(self.recipe, exposure_us=us)

    def capture(self):
        capture = super().capture()
        wd = self.stage.fixture.wd_for_z(self.stage.z)
        level = self.recipe.exposure_us / 2000 * (1 + .2*(20.5 - wd))
        pixels = np.clip(capture.pixels.astype(float)/65535 * level, 0, 1)
        return Capture(np.rint(pixels*65535).astype(np.uint16), capture.metadata)


def test_scan_sets_one_exposure_for_the_whole_sweep(tmp_path):
    recipe = Recipe(pixel_format="Mono16", wd_start_mm=19.5, wd_end_mm=20.5, step_mm=.25, frames_per_position=1,
                    repetitions=1, expected_width_px=1600, expected_height_px=1280, exposure_us=10000.)
    from focusfield.chart import load_chart
    fixture = simulation_fixture()
    stage = SimStage(fixture)
    camera = LitCamera(stage, recipe, load_chart(recipe.chart_path))
    result = ScanController(recipe, SETTINGS, fixture, stage, camera, tmp_path, light=LIGHT).run(analyze=False)
    assert result.state == "COMPLETED", result.message
    run = next(tmp_path.iterdir())
    manifest, config = (json.loads((run / name).read_text()) for name in ("manifest.json", "config.json"))
    used = {frame["exposure_us"] for frame in manifest["frames"]}
    assert used == {config["exposure_us"]} and len(manifest["frames"]) == 5
    far, near = manifest["lighting_adjustment"]
    assert far["printer_z_mm"] > near["printer_z_mm"] and near["exposure_us"] < far["exposure_us"] < 10000
    assert near["high"] <= .92 and near["clipped_fraction"] == 0


def blurred_edge(sigma, angle, shape=(50, 44), noise=.01, seed=0):
    """Edge with a known Gaussian blur (sensor px), sampled at 2 sensor px like the Bayer green plane."""
    y, x = np.indices(shape)
    distance = (x - shape[1]/2 - np.tan(np.radians(angle))*(y - shape[0]/2)) * np.cos(np.radians(angle))
    edge = .2 + .5*(.5 + .5*erf(distance / (sigma/2) / 2**.5))
    return edge + np.random.default_rng(seed).normal(0, noise, shape)


@pytest.mark.parametrize("sigma", [1.5, 4, 14])
@pytest.mark.parametrize("angle", [3, 12, 20, 24])
@pytest.mark.parametrize("horizontal", [False, True])
def test_blurred_and_tilted_edges_give_the_true_mtf(sigma, angle, horizontal):
    edge = blurred_edge(sigma, angle)
    result = slanted_edge(edge.T if horizontal else edge, .1, horizontal=horizontal, sensor_pitch=2.)
    assert result.fixed_mtf == pytest.approx(np.exp(-2*np.pi**2*sigma**2*.01), abs=.05)
    assert result.angle_deg == pytest.approx(angle, abs=1.5)
    assert slanted_edge(edge[:, ::-1], .1, sensor_pitch=2.).fixed_mtf == pytest.approx(result.fixed_mtf, abs=.04)


def test_a_really_curved_edge_is_still_refused():
    y, x = np.indices((60, 50))
    edge = .2 + .5*(.5 + .5*erf((x - 25 - 5*np.sin(y/60*np.pi) - .1*y) / 1.5))
    with pytest.raises(ValueError, match="curved"):
        slanted_edge(edge, .1, sensor_pitch=2.)


def test_edge_width_follows_the_blur():
    widths = [edge_width(blurred_edge(s, 8), sensor_pitch=2.) for s in (4, 6, 10, 14)]
    assert widths == sorted(widths) and widths[-1] == pytest.approx(1.683*14, rel=.1)


def test_noise_is_not_a_focus_peak():
    wd = np.arange(20, 21, .1)
    noise = .02 + .004*np.exp(-((wd - 20.5)/.1)**2)
    assert fit_peak(wd, noise)["valid"]
    assert fit_peak(wd, noise, min_peak=MIN_PEAK_MTF50, min_change=MIN_PEAK_CHANGE)["reason"] == "peak_below_noise_floor"


RECIPE = Recipe(wd_start_mm=19.5, wd_end_mm=20.5, step_mm=.05)


def sweep(best, n=20, noise=.1):
    rng, wd = np.random.default_rng(1), np.round(np.arange(19.5, 20.51, .05), 3)
    return {(f"r{i}", "top"): [(w, 5 + 2*abs(w - best) + rng.normal(0, noise)) for w in wd for _ in range(3)]
            for i in range(n)}


def test_range_moves_towards_the_sharper_side_within_the_limits():
    closer = propose_range(sweep(14), RECIPE, (13, 45))
    assert closer["direction"] == "closer"
    assert closer["suggested_recipe"] == dict(wd_start_mm=13.5, wd_end_mm=20.5, step_mm=.25)
    replace(RECIPE, **closer["suggested_recipe"])           # a valid recipe, the nominal plane on its grid
    farther = propose_range(sweep(26), RECIPE, (13, 45))
    assert farther["direction"] == "farther" and farther["suggested_recipe"]["wd_end_mm"] == 26.5
    limited = propose_range(sweep(14), RECIPE, (13, 45), visible_from=16.03)
    assert limited["suggested_recipe"]["wd_start_mm"] == pytest.approx(16.2) and "a smaller chart allows down to 13.0 mm" in limited["message"]
    blocked = propose_range(sweep(14), RECIPE, (19.3, 45))
    assert blocked["suggested_recipe"] is None and "No room" in blocked["message"]


def test_the_sensor_circle_is_judged_apart_from_the_outer_squares():
    middle = {("m", k): v for k, v in sweep(20., n=12).items()}
    edges = {**middle, **sweep(14, n=30)}
    mixed = propose_range(edges, RECIPE, (7, 45), visible_from=19.5, circle=set(middle))
    assert mixed["circle"] == "inside" and mixed["circle_votes"] == dict(closer=0, farther=0, inside=12)
    # In focus where it counts: the outer squares are kept in the votes but ask for nothing.
    assert mixed["votes"]["closer"] == 30 and mixed["direction"] is None and mixed["suggested_recipe"] is None
    assert mixed["message"] == "The sensor circle is sharpest within this sweep."
    focused = propose_range(sweep(14), RECIPE, (13, 45), circle=set(), focused=True)
    assert focused["direction"] is None and focused["message"] == mixed["message"]
    # The circle's own direction wins over the (more numerous) outer edges.
    other = propose_range({**{("m", k): v for k, v in sweep(26, n=12).items()}, **sweep(14, n=30)}, RECIPE, (7, 45),
                          circle=set(middle))
    assert other["direction"] == "farther" and "in the sensor circle" in other["message"]
    # No circle, or too few edges in it: the whole chart decides, as before.
    for circle in (None, set(), set(list(middle)[:3])):
        assert propose_range(sweep(14), RECIPE, (13, 45), circle=circle)["suggested_recipe"]["wd_start_mm"] == 13.5


def test_edges_that_cross_the_circle_do_not_count_as_inside_it():
    from focusfield.reports import _in_circle
    row = lambda region, x: dict(region=region, edge="top", x_px=x, y_px=1520)
    rows = [row("a", 2000), row("a", 2100), row("b", 600), row("b", 400), row("c", 100),
            dict(region="d", edge="top", valid=False)]
    camera = dict(camera=dict(roi_centre=[.5, .5], roi_radius=.5))
    assert _in_circle(rows, camera, (4056, 3040)) == {("a", "top")}
    assert _in_circle(rows, None, (4056, 3040)) is None


def test_no_proposal_for_a_peak_inside_or_noise():
    assert edge_trend(*zip(*sweep(20.)[("r0", "top")])) == "inside"
    assert propose_range(sweep(20.), RECIPE, (13, 45))["suggested_recipe"] is None
    rng = np.random.default_rng(3)
    flat = {(i, "top"): [(w, 20 + rng.normal(0, 1)) for w in np.arange(19.5, 20.51, .05)] for i in range(40)}
    assert propose_range(flat, RECIPE, (13, 45))["suggested_recipe"] is None


def test_ring_bridge_runs_the_change_on_the_gui_side():
    from pathprogrammer.ui.focusfield_panel import _LedRing
    lighting = SimpleNamespace(limit=60, applying=False, applied_setting=lambda: ((255, 255, 255), lighting.pct), pct=40)
    def request(pct, reply):
        lighting.pct = pct
        reply(True)
    ring = _LedRing(lighting, request, lambda: False)
    assert ring.setting() == (40, 60) and ring.set_brightness(20) and ring.setting() == (20, 60)
    assert not _LedRing(lighting, lambda pct, reply: reply(False), lambda: False).set_brightness(10)


@pytest.fixture
def window(qtbot, tmp_path):
    from PySide6.QtCore import QSettings
    from pathprogrammer.ui.main_window import MainWindow
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    add_base_panel(window)
    qtbot.addWidget(window)
    window.runs_folder = lambda: str(tmp_path / "runs")     # a failed check saves its photo
    yield window
    window.server.close()


@pytest.mark.parametrize("automatic", [True, False])
def test_check_chart_corrects_light_and_keeps_the_result_valid(window, qtbot, monkeypatch, automatic):
    """Far too bright even at the shortest exposure: the ring (locked by the camera's release) dims too."""
    from machine_settings import Lighting
    from pathprogrammer.ui import focusfield_panel
    from focusfield.chart import load_chart
    fixture, panel, ring = simulation_fixture(), window.focusfield, window.photo.lighting
    ring._connection_changed(80, "")
    ring._applied = ("#FFFFFF", 80)
    ring.brightness.setValue(80)
    ring.apply_requested.connect(lambda color, brightness: ring._apply_finished(""))
    recipe = Recipe(pixel_format="Mono16", expected_width_px=1600, expected_height_px=1280, exposure_us=10000.)

    class Chart(LitCamera):
        def open(self):
            self.recipe = replace(self.recipe, exposure_us=10000.)

        def capture(self):
            capture = SimCamera.capture(self)
            level = self.recipe.exposure_us / 50 * ring.applied_setting()[1] / 80 * 3
            pixels = np.clip(capture.pixels.astype(float)/65535 * level, 0, 1)
            return Capture(np.rint(pixels*65535).astype(np.uint16), capture.metadata)

    camera = Chart(SimStage(fixture), recipe, load_chart(recipe.chart_path))
    monkeypatch.setattr(focusfield_panel, "load_settings",
                        lambda: SimpleNamespace(focusfield=fixture, lighting=Lighting()))
    monkeypatch.setattr(focusfield_panel, "CameraAdapter", lambda _: camera)
    monkeypatch.setattr(focusfield_panel, "_preview_printer_wd", lambda *args: (None, None))
    panel.simulate.setChecked(False)
    panel.apply_recipe(recipe)
    panel.auto_light.setChecked(automatic)
    panel.check_preview()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=30000)
    if automatic:
        assert panel.last_preview, panel.status.toPlainText()
        assert ring.applied_setting()[1] < 80 and panel.fields["exposure_us"].value() == 50
        assert "brightest paper at" in panel.status.toPlainText()
    else:
        assert ring.applied_setting()[1] == 80 and panel.fields["exposure_us"].value() == 10000


def test_accepting_a_proposal_fills_the_sweep_and_asks_for_a_new_dry_run(window):
    panel = window.focusfield
    panel.checks["collision_free_dry_run"].setChecked(True)
    panel.use_range(dict(wd_start_mm=19.75, wd_end_mm=20.25, step_mm=.05))
    assert panel.scan_bounds() == (19.75, 20.25) and panel.checks["collision_free_dry_run"].isChecked()
    panel.use_range(dict(wd_start_mm=13.5, wd_end_mm=20.5, step_mm=.25))
    assert panel.scan_bounds() == (13.5, 20.5) and panel.fields["step_mm"].value() == .25
    assert not panel.checks["collision_free_dry_run"].isChecked()
