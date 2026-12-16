from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QMessageBox, QTabWidget
import pytest

from pathprogrammer.ui.main_window import MainWindow
from tests.focusfield_base import add_base_panel


@pytest.fixture
def window(qtbot, tmp_path):
    w = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    w.settings.setValue("runs_folder", str(tmp_path))
    qtbot.addWidget(w)
    add_base_panel(w)
    yield w
    w.server.close()


def test_page_preserves_existing_workflows(window):
    tabs = window.centralWidget()
    assert isinstance(tabs, QTabWidget)
    assert [tabs.tabText(i) for i in range(tabs.count())].count("Camera focus") == 1
    assert tabs.isTabVisible(tabs.indexOf(window.repeatability))
    modes = window.repeatability.modes
    visible_modes = [modes.tabText(i) for i in range(modes.count()) if modes.isTabVisible(i)]
    assert visible_modes == ["Camera XY"]
    assert modes.currentWidget() is window.repeatability.optical
    assert window.plates is not None and window.printer is not None
    assert window.left.calib_btn is not None and window.run.execute_btn is not None
    assert window.focusfield.simulate.isChecked()
    assert window.focusfield.preset.currentText() == "Measurement"


def test_simulated_preview_runs_in_worker_without_devices(window, qtbot):
    p = window.focusfield
    p.check_preview()
    qtbot.waitUntil(lambda: p.thread is None, timeout=10000)
    assert "All four chart markers detected; 124 local edges" in p.status.toPlainText()
    assert not p.preview.pixmap().isNull()
    assert not p.hardware_active
    assert "3200 × 2560 px · BayerRG12" in p.status.toPlainText()
    assert "Chart found" in p.chart_check_note.text()
    p.fields["nominal_wd_mm"].setValue(20.1)
    assert "Check the simulated chart" in p.chart_check_note.text()


def test_preview_keeps_frame_edges_visible_when_panel_shrinks(window, qtbot):
    import numpy as np

    panel = window.focusfield
    window.centralWidget().setCurrentWidget(panel)
    window.show()
    panel.preview.setFixedSize(640, 480)
    frame = np.full((600, 800, 3), 25, dtype=np.uint8)
    frame[:, :80] = [255, 0, 0]
    frame[:, -80:] = [0, 255, 0]
    panel.on_event("frame", ({"bit_depth": 8}, frame))
    assert panel.preview.pixmap().width() == 640
    panel.preview.setFixedSize(340, 240)
    qtbot.waitUntil(lambda: panel.preview.pixmap().width() <= 340)
    visible = panel.preview.grab().toImage()
    ratio = visible.devicePixelRatio()          # grab() is in device pixels (2x on Retina)
    assert panel.preview.pixmap().size().toTuple() == (320, 240)
    assert visible.pixelColor(round(14 * ratio), round(120 * ratio)).getRgb()[:3] == (255, 0, 0)
    assert visible.pixelColor(round(326 * ratio), round(120 * ratio)).getRgb()[:3] == (0, 255, 0)


@pytest.mark.parametrize("which", ["focusfield", "guided_focusfield"])
def test_preview_follows_the_live_camera_feed_between_tasks(window, qtbot, which):
    import numpy as np

    panel = getattr(window, which)
    panel.simulate.setChecked(False)
    window.centralWidget().setCurrentWidget(panel)
    window.show()
    panel.preview.show()
    frame = np.full((60, 80, 3), 200, dtype=np.uint8)
    window.photo.frameReady.emit(frame)
    qtbot.waitUntil(lambda: not panel.preview.pixmap().isNull())
    first = panel.preview.pixmap().toImage()

    window.photo.frameReady.emit(np.zeros((60, 80, 3), dtype=np.uint8))   # the next frame replaces it
    qtbot.waitUntil(lambda: panel.preview.pixmap().toImage() != first)

    window.photo.stateChanged.emit(False, "Camera disconnected")
    assert panel.preview.pixmap().isNull()

    panel._borrowed_camera = True        # a task owns the camera: its own captures stay on screen
    window.photo.frameReady.emit(frame)
    qtbot.wait(20)
    assert panel.preview.pixmap().isNull()
    panel._borrowed_camera = False

    panel.simulate.setChecked(True)      # simulation shows simulated frames only
    window.photo.frameReady.emit(frame)
    qtbot.wait(20)
    assert panel.preview.pixmap().isNull()


def test_checkerboard_setup_rows_keep_full_height_when_shown(qapp, qtbot, tmp_path):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea, QSplitter
    from focusfield.config import DEFAULT_CHART
    from focusfield.generate_chart import build_parser, generate_chart
    from pathprogrammer.ui.focusfield_panel import FocusFieldPanel
    from pathprogrammer.ui.style import APP_STYLESHEET

    chart = tmp_path / "combined.svg"
    generate_chart(build_parser().parse_args(["--output", str(chart), "--with-checkerboard"]))
    old_style = qapp.style().objectName()
    old_stylesheet = qapp.styleSheet()
    qapp.setStyle("Fusion")
    qapp.setStyleSheet(APP_STYLESHEET + " QWidget { font-size: 14px; }")
    panel = FocusFieldPanel(None)
    qtbot.addWidget(panel)
    panel.show()

    def settle_layout():
        for _ in range(4):
            qapp.processEvents()

    try:
        settle_layout()
        split = panel.findChild(QSplitter)
        scroll = panel.findChild(QScrollArea)
        buttons = (panel.measure_xy_btn, panel.record_checkerboard, panel.record_mtf, panel.calibrate_btn)
        for pane_width in (395, 455, 530):
            panel.resize(pane_width + 480, 480)
            split.setSizes([pane_width, 480])
            settle_layout()
            for simulated in (True, False):
                panel.chart.setText(str(DEFAULT_CHART))
                panel.simulate.setChecked(simulated)
                settle_layout()
                panel.chart.setText(str(tmp_path / "combined_layout.json"))
                settle_layout()
                for button in buttons:
                    assert button.isVisible() and button.height() >= button.sizeHint().height(), button.text()
                    assert button.width() >= button.sizeHint().width(), button.text()
                assert panel.flat_note.height() >= panel.flat_note.heightForWidth(panel.flat_note.width())
        scroll.ensureWidgetVisible(panel.calibrate_btn)
        settle_layout()
        bottom = panel.calibrate_btn.mapTo(scroll.viewport(), QPoint(0, panel.calibrate_btn.height() - 1))
        assert 0 <= bottom.y() < scroll.viewport().height()
    finally:
        panel.close()
        qapp.setStyle(old_style)
        qapp.setStyleSheet(old_stylesheet)


def test_loading_and_clearing_lens_profile_invalidates_preview(window, tmp_path, monkeypatch):
    from dataclasses import asdict
    import json
    from PySide6.QtWidgets import QFileDialog
    from focusfield.lens import LensCalibration

    lens = LensCalibration("TEST", (160, 120), ((120, 0, 80), (0, 120, 60), (0, 0, 1)),
                           (-0.2, 0.04, 0, 0))
    path = tmp_path / "lens.json"
    path.write_text(json.dumps(asdict(lens)))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    panel = window.focusfield
    assert "checkerboard calibration test" in panel.lens_label.text()
    panel.last_preview = {"previous": True}
    panel.load_lens_calibration()
    assert panel.last_preview is None and "TEST" in panel.lens_label.text()
    assert panel.current_recipe().lens_calibration is None
    panel.simulate.setChecked(False)
    assert panel.current_recipe().lens_calibration == lens
    assert "checkerboard calibration test" not in panel.lens_label.text()
    panel.clear_lens.click()
    assert panel.current_recipe().lens_calibration is None
    assert "checkerboard calibration test" in panel.lens_label.text()


def test_combined_chart_is_selected_and_validated_lens_opens_scan_review(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from focusfield.controller import RunResult
    from focusfield.lens import LensCalibration
    from pathprogrammer.ui.focusfield_panel import FocusFieldPanel

    panel = FocusFieldPanel(None)
    qtbot.addWidget(panel)
    chart = tmp_path / "targets.svg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(chart), ""))
    panel.generate_chart()
    assert chart.is_file()
    assert panel.chart.text() == str(tmp_path / "targets_layout.json")
    # 60 x 36 mm field (3.2 mm lens at 20 mm): squares = floor(10 * 36.2 / 12) / 10
    assert panel.checkerboard == {"inner_corners": [7, 5], "square_mm": 3.0}
    panel.simulate.setChecked(False)
    panel.format.setCurrentText("Mono16")
    assert not panel.start_btn.isEnabled()
    assert panel.measure_xy_btn.isEnabled()

    lens = LensCalibration("TEST", (160, 120), ((90, 0, 80), (0, 90, 60), (0, 0, 1)),
                           (-0.09, 0.04, 0, 0), model="fisheye")
    reviews = []
    monkeypatch.setattr(panel, "start_scan", lambda: reviews.append(panel.current_recipe()))
    details = {
        "lens_calibration": lens,
        "lens_path": str(tmp_path / "lens.json"),
        "preview_registration": {"full_field_visible": True},
        "pixel_format": "Mono16",
        "image_size_px": lens.image_size_px,
    }
    panel._start_task(lambda: RunResult("COMPLETED", "", "Validated", details=details))
    panel.thread.start()
    qtbot.waitUntil(lambda: bool(reviews))
    assert reviews[0].lens_calibration == lens
    assert reviews[0].chart_path == panel.chart.text()


def test_uncalibrated_checkerboard_preview_can_bootstrap_xy_without_enabling_scan(
        window, qtbot, tmp_path, monkeypatch):
    import numpy as np
    from PySide6.QtWidgets import QFileDialog
    from focusfield.acquisition import Capture, capture_metadata
    from pathprogrammer.ui import focusfield_panel

    camera_calls = []
    image = np.full((480, 640, 3), 225, dtype=np.uint8)
    for y in range(6):
        for x in range(8):
            if (x + y) % 2 == 0:
                image[132+y*36:132+(y+1)*36, 176+x*36:176+(x+1)*36] = 25

    class Camera:
        def __init__(self, recipe):
            assert recipe.lens_calibration is None

        def open(self):
            camera_calls.append("open")

        def fresh(self):
            pass

        def capture(self):
            return Capture(image, capture_metadata("RGB8", "TEST", 10000, 1))

        def close(self):
            camera_calls.append("close")

    monkeypatch.setattr(focusfield_panel, "CameraAdapter", Camera)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "sheet.svg"), ""))
    panel = window.focusfield
    panel.simulate.setChecked(False)
    panel.generate_chart()
    panel.check_preview()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert "Detected 35 checkerboard corners" in panel.status.toPlainText()
    assert "Setup preview" in panel.chart_check_note.text()
    assert panel.last_preview is None and not panel.start_btn.isEnabled()
    assert not panel.center_btn.isEnabled() and panel.measure_xy_btn.isEnabled()
    assert camera_calls == ["open", "close"]


def test_hardware_activity_blocks_touch_calibration_and_printer_actions(window, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    window.focusfield.hardware_active = True
    window._optical_activity(True)
    window.start_calibration()
    window.execute()
    window.open_calibrator()
    window.printer._action(lambda link: None, "test")
    assert len(warnings) == 4
    assert window.wizard is None and window.thread is None
    window.focusfield.hardware_active = False
    window._optical_activity(False)


def test_unmeasured_physical_scan_cannot_start(window, monkeypatch, unmeasured_settings):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    window.focusfield.simulate.setChecked(False)
    window.focusfield.start_scan()
    assert window.focusfield.thread is None
    assert "disabled or unmeasured" in warnings[0]


def test_preview_reports_center_error_without_starting_motion(window, qtbot):
    p = window.focusfield
    assert not p.center_btn.isEnabled() and not p.scout_btn.isEnabled()
    p.check_preview()
    qtbot.waitUntil(lambda: p.thread is None, timeout=10000)
    assert 'Chart-center error' in p.status.toPlainText()
    assert p.last_preview and p.center_btn.isEnabled() and p.scout_btn.isEnabled()
    assert not any(c[0] in {'move', 'move_xy'} for c in p._sim_stage.calls)
    p.simulate.setChecked(False)
    assert p.last_preview is None and not p.center_btn.isEnabled()


def test_setup_requires_new_preview_and_never_moves_from_registration_alone(window, monkeypatch):
    messages = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: messages.append(args[2]))
    window.focusfield.start_setup('center')
    assert 'check chart' in messages[0].lower()
    assert window.focusfield.thread is None


def test_loading_unsupported_backend_recipe_does_not_silently_select_rgb(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    p = window.focusfield
    supported = [p.format.itemText(i) for i in range(p.format.count())]
    unsupported = next(fmt for fmt in ['Mono12', 'BayerRG12p'] if fmt not in supported)
    recipe = tmp_path / 'unsupported.toml'
    recipe.write_text(f'pixel_format = "{unsupported}"\n', encoding='utf-8')
    warnings = []
    old = p.recipe
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(recipe), ''))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    p.load_recipe_dialog()
    assert 'not supported' in warnings[0]
    assert p.recipe is old and p.format.currentText() == 'BayerRG12'


def test_nominal_plane_warning_is_persistent_and_preserves_user_distance(window):
    p = window.focusfield
    p.manual_bounds.setChecked(True)
    p.fields['wd_start_mm'].setValue(20.2)
    p.fields['wd_end_mm'].setValue(20.4)
    recipe = p.current_recipe()
    assert recipe.nominal_wd_mm == 20 and recipe.separate_nominal_plane_required
    assert 'Separate measurement at requested 20 mm' in p.nominal_note.text()
    p.fields['wd_start_mm'].setValue(19.9)
    p.fields['wd_end_mm'].setValue(20.1)
    assert not p.current_recipe().separate_nominal_plane_required
    assert 'on the sweep grid' in p.nominal_note.text()


def test_quick_and_measurement_presets_derive_a_grid_and_count(window, monkeypatch):
    from dataclasses import replace
    from machine_settings import SETTINGS
    from pathprogrammer.ui import focusfield_panel

    panel = window.focusfield
    assert "126 frames" in panel.plan_note.text()
    assert panel.current_recipe().pixel_format == "BayerRG12"
    panel.preset.setCurrentText("Quick check")
    assert "21 frames" in panel.plan_note.text()
    assert panel.current_recipe().pixel_format == "RGB8"
    assert panel.current_recipe().expected_width_px == 1600
    panel.fields["nominal_wd_mm"].setValue(20.013)
    panel.half_span.setValue(0.24)
    recipe = panel.current_recipe()
    assert recipe.distances() == [19.813, 19.863, 19.913, 19.963, 20.013, 20.063, 20.113, 20.163, 20.213]
    panel.manual_bounds.setChecked(True)
    panel.fields["wd_start_mm"].setValue(19.825)
    panel.fields["wd_end_mm"].setValue(20.225)
    assert panel.current_recipe().separate_nominal_plane_required
    profile = replace(SETTINGS.focusfield, camera_pipeline_verified=True, verified_pixel_format="Mono16")
    monkeypatch.setattr(focusfield_panel, "load_settings", lambda: replace(SETTINGS, focusfield=profile))
    panel.simulate.setChecked(False)
    assert panel.preset.currentText() == "Quick check"
    panel.preset.setCurrentText("Measurement")
    assert panel.current_recipe().pixel_format == "Mono16" and not panel.format.isEnabled()
    assert "54 frames" in panel.plan_note.text()
    panel.fields["repetitions"].setValue(1)
    assert panel.reverse.isHidden() and "27 frames" in panel.plan_note.text()
    panel.dry_run.setChecked(True)
    assert "0 frames" in panel.plan_note.text() and panel.start_btn.text().startswith("Run dry run")
    assert panel.chart_group.isHidden() and panel.chart_check_group.isHidden()
    panel.dry_run.setChecked(False)
    assert not panel.chart_group.isHidden() and not panel.chart_check_group.isHidden()


def test_preview_and_report_survive_unrelated_settings(window, qtbot, tmp_path):
    from focusfield.controller import RunResult

    panel = window.focusfield
    report = tmp_path / "report.html"
    report.write_text("<p>Earlier scan report</p>")
    panel._start_task(lambda: RunResult("COMPLETED", str(tmp_path)))
    panel.thread.start()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    panel.check_preview()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert panel.report_path == report and panel.report_btn.isEnabled()
    previous = panel.last_preview
    panel.fields["frames_per_position"].setValue(4)
    assert panel.last_preview is previous
    panel.dry_run.setChecked(True)
    assert not panel.center_btn.isEnabled() and not panel.scout_btn.isEnabled()
    assert panel.checks["lens_locked_and_chart_checked"].isHidden()
    panel.dry_run.setChecked(False)
    assert panel.center_btn.isEnabled() and panel.scout_btn.isEnabled()
    panel.fields["exposure_us"].setValue(12000)
    assert panel.last_preview is None


def test_scout_draft_reuses_capture_settings_without_overwriting_manual_range(window):
    panel = window.focusfield
    original = panel.current_recipe()
    panel.scout_proposal = {"suggested_recipe": dict(wd_start_mm=19.975, wd_end_mm=20.125, step_mm=0.025)}
    panel.update_controls()
    draft = panel.current_recipe(use_scout=True)
    assert draft.distances() == [19.975, 20, 20.025, 20.05, 20.075, 20.1, 20.125]
    assert draft.frames_per_position == original.frames_per_position and draft.nominal_wd_mm == original.nominal_wd_mm
    assert panel.current_recipe() == original
    assert "14 positions (7 per sweep)" in panel.scout_note.text()


@pytest.mark.parametrize('approved', [False, True])
def test_physical_motion_only_workflow_never_constructs_a_camera(window, qtbot, monkeypatch,
                                                               verified_optical_fixture, approved, tmp_path):
    from dataclasses import replace
    from focusfield.hardware import SimStage
    from machine_settings import SETTINGS
    from pathprogrammer.ui import focusfield_panel
    f = replace(verified_optical_fixture, camera_pipeline_verified=False, frame_timing_verified=False)
    settings = replace(SETTINGS, focusfield=f)
    stage = SimStage(f)
    stage.simulated = False
    monkeypatch.setattr(focusfield_panel, 'load_settings', lambda: settings)
    monkeypatch.setattr(focusfield_panel, 'ZStage', lambda *args: stage)
    def forbidden_camera(*args):
        raise AssertionError('A motion-only dry run must not construct a camera')
    monkeypatch.setattr(focusfield_panel, 'CameraAdapter', forbidden_camera)
    monkeypatch.setattr(window.photo, 'release', forbidden_camera)
    monkeypatch.setattr(window.photo, 'resume', forbidden_camera)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes if approved else QMessageBox.No)
    p = window.focusfield
    p.simulate.setChecked(False)
    p.dry_run.setChecked(True)
    p.fields['settle_s'].setValue(0)
    for name in ('fixture_and_clearance', 'increasing_z_lowers_bed', 'firmware_and_stop_verified', 'manual_printer_idle'):
        p.checks[name].setChecked(True)
    p.start_scan()
    if approved:
        qtbot.waitUntil(lambda: p.thread is None, timeout=10000)
        assert 'Motion-only dry run completed' in p.status.toPlainText()
        assert p.run_path.parent == tmp_path / 'focusfield'
        assert len([call for call in stage.calls if call[0] == 'move']) == 42
    else:
        assert p.thread is None and not any(call[0] == 'move' for call in stage.calls)


@pytest.mark.parametrize('finish', ['stop', 'window_close', 'disconnect'])
def test_physical_preview_cancel_disconnect_and_close_release_camera_in_worker(window, qtbot, monkeypatch, finish):
    import threading
    from device_session import DeviceLease
    from focusfield.acquisition import check_cancel
    from pathprogrammer.ui import focusfield_panel
    handoff = []
    monkeypatch.setattr(window.photo, 'release', lambda: handoff.append('released'))
    monkeypatch.setattr(window.photo, 'resume', lambda: handoff.append('resumed'))

    class Camera:
        def __init__(self, recipe):
            self.cancel = threading.Event()
            self.opened = threading.Event()
            self.closed = False
            self.lease = DeviceLease('camera')
        def open(self):
            assert handoff == ['released']
            self.lease.acquire()
            self.opened.set()
        def fresh(self):
            if finish == 'disconnect':
                raise RuntimeError('Camera disconnected')
            self.cancel.wait(3)
            check_cancel(self.cancel)
        def capture(self):
            raise AssertionError('Capture must not run after STOP')
        def close(self):
            self.closed = True
            self.lease.release()
    instances = []
    def factory(recipe):
        camera = Camera(recipe)
        instances.append(camera)
        return camera
    monkeypatch.setattr(focusfield_panel, 'CameraAdapter', factory)
    p = window.focusfield
    p.simulate.setChecked(False)
    p.check_preview()
    camera = instances[0]
    qtbot.waitUntil(camera.opened.is_set, timeout=5000)
    if finish == 'window_close':
        assert not window.close()
    elif finish == 'stop':
        window.stop()  # global STOP, including the preview mode
    qtbot.waitUntil(lambda: p.thread is None, timeout=10000)
    assert camera.closed and not p.hardware_active
    assert handoff == ['released', 'resumed']
    assert ('FAILED' if finish == 'disconnect' else 'ABORTED') in p.status.toPlainText()
    with DeviceLease('camera'):
        pass


def test_visible_field_follows_lens_and_working_distance(window):
    from focusfield.lens import LensCalibration

    panel = window.focusfield
    assert panel.field_width.value() == pytest.approx(59.9, abs=0.1)
    assert panel.field_height.value() == pytest.approx(36.2, abs=0.1)
    assert not panel.field_width.isEnabled() and "3.2 mm lens" in panel.field_note.text()
    panel.fields["nominal_wd_mm"].setValue(10)
    assert panel.field_width.value() == pytest.approx(30.0, abs=0.1)
    panel.lens_focal.setValue(6.4)
    assert panel.field_width.value() < 15
    f = 3.2 / 0.00155
    panel.set_lens_calibration(LensCalibration("CAL", (4056, 3040), ((f, 0, 2028), (0, f, 1520), (0, 0, 1)),
                                               (0, 0, 0, 0), model="fisheye"))
    assert panel.field_width.value() == pytest.approx(30.0, abs=0.1)
    assert "CAL" in panel.field_note.text() and not panel.lens_focal.isEnabled()
    panel.manual_field.setChecked(True)
    panel.field_width.setValue(42)
    panel.fields["nominal_wd_mm"].setValue(20)
    assert panel.field_width.isEnabled() and panel.field_width.value() == 42


def test_xy_mapping_and_safety_checks_are_not_folded_away(window):
    from PySide6.QtWidgets import QGroupBox

    panel = window.focusfield
    assert panel.chart_group.isAncestorOf(panel.xy_btn)
    assert not panel.alignment_box.isAncestorOf(panel.xy_btn)
    assert isinstance(panel.check_group, QGroupBox) and panel.check_group.isHidden()   # simulation
    panel.simulate.setChecked(False)
    assert not panel.check_group.isHidden() and not panel.xy_controls.isHidden()
    assert all(panel.check_group.isAncestorOf(box) for box in panel.checks.values())


def test_safety_checks_come_first_and_sections_are_numbered_as_shown(window):
    panel = window.focusfield
    layout = panel.setup.layout()
    order = [layout.indexOf(w) for w in (panel.simulate.parentWidget(), panel.check_group,
                                          panel.plan_group, panel.chart_group)]
    assert order == sorted(order) and -1 not in order
    titles = lambda: [g.title() for g in (panel.check_group, panel.plan_group, panel.chart_group,
                                          panel.chart_check_group, panel.review_group) if not g.isHidden()]
    assert [t.split(".")[0] for t in titles()] == ["1", "2", "3", "4"]   # simulation: no checks
    assert titles()[0] == "1. Set the measurement distance"
    panel.simulate.setChecked(False)
    assert titles()[0] == "1. Physical fixture and safety checks"
    assert titles()[-1].startswith("5. Review the scan")
    panel.dry_run.setChecked(True)
    assert [t.split(" ·")[0] for t in titles()] == [
        "1. Physical fixture and safety checks", "2. Set the measurement distance", "3. Review the scan"]


def test_fixture_settings_dialog_saves_the_flags_only_when_confirmed(qtbot, tmp_path, monkeypatch,
                                                                    unmeasured_settings):
    """The flags that unlock motion lived only in machine_settings.toml; ticking the tab's
    session check boxes did not set them and the error did not say which were missing."""
    from dataclasses import replace
    from machine_settings import load, save_values
    from pathprogrammer.ui.optical_setup_dialogs import FIXTURE_CONFIRM_WORD, FixtureSettingsDialog

    path = unmeasured_settings
    save_values("focusfield", dict(safe_z_max_mm=60.0, reference_z_mm=40.0, camera_serial=""), path=path)
    fixture = replace(load(path).focusfield, fixture_id="mount", calibration_id="wd-1", camera_serial="123",
                      wd_uncertainty_mm=0.05)
    dialog = FixtureSettingsDialog(None, fixture, 270, save=lambda v: save_values("focusfield", v, path=path))
    qtbot.addWidget(dialog)
    dialog.safe_min.setValue(42)
    assert "measured at Z 40 mm" in dialog.verdict.text()
    dialog.safe_min.setValue(33)
    dialog.safe_max.setValue(60)
    for box in dialog.flags.values():
        box.setChecked(True)
    assert "firmware_id (empty)" in dialog.verdict.text()
    dialog.firmware.setText("6.10.100")
    assert dialog.verdict.text() == "" and not dialog.save_button.isEnabled()
    dialog.sure.setChecked(True)
    dialog.word.setText(FIXTURE_CONFIRM_WORD.lower())
    assert dialog.save_button.isEnabled()
    values = dialog.values()
    assert values["safe_z_min_mm"] == 33 and values["firmware_id"] == "6.10.100"
    assert all(values[key] for key in dialog.flags)
    # The file still lacks a configured camera serial, so enabling is refused.
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    dialog.save()
    assert dialog.saved is None and not load(path).focusfield.enabled
    assert "enabled = true still needs" in warnings[0]
    dialog.flags["enabled"].setChecked(False)
    dialog.save()
    saved = load(path).focusfield
    assert saved.motion_safety_verified and saved.measured and not saved.enabled
    assert saved.safe_z_min_mm == 33 and saved.firmware_id == "6.10.100"


def test_motion_error_names_the_missing_settings():
    from dataclasses import replace
    from machine_settings import SETTINGS
    fixture = replace(SETTINGS.focusfield, enabled=True, measured=True, motion_safety_verified=False)
    with pytest.raises(ValueError, match=r"needs in \[focusfield\].*: motion_safety_verified = true\. "
                                         r"Set them with Fixture settings"):
        fixture.validate_motion_safety()


def test_the_standard_lens_is_loaded_for_its_camera_in_real_mode(window, tmp_path, monkeypatch):
    """[focusfield] lens_calibration_record is loaded when the real setup is chosen and no lens is
    loaded; a profile for another camera is left out and named in the label."""
    from dataclasses import asdict, replace
    import json
    from focusfield.lens import LensCalibration
    monkeypatch.setattr("pathprogrammer.ui.focusfield_panel.LOAD_STANDARD_LENS", True)
    panel = window.focusfield
    lens = LensCalibration("CAM-1", (160, 120), ((120, 0, 80), (0, 120, 60), (0, 0, 1)), (-0.2, 0.04, 0, 0),
                           model="fisheye")
    path = tmp_path / "lens.json"
    path.write_text(json.dumps(asdict(lens)))
    panel.fixture_profile = replace(panel.fixture_profile, camera_serial="CAM-1",
                                    lens_calibration_record=str(path))
    panel.set_lens_calibration(None)
    panel.apply_standard_lens()
    assert panel.recipe.lens_calibration == lens
    panel.update_lens_label()
    assert "Standard (lens.json)" in panel.lens_label.text()
    panel.set_lens_calibration(None)
    panel.fixture_profile = replace(panel.fixture_profile, camera_serial="CAM-2")
    panel.apply_standard_lens()
    panel.update_lens_label()
    assert panel.recipe.lens_calibration is None and "is for camera CAM-1, not CAM-2" in panel.lens_label.text()


def test_the_slanted_squares_are_solid_black_by_default(tmp_path):
    """Grey prints as a pattern of lines with stepped edges (2026-12-16), and the MTF is measured there."""
    import re

    from focusfield.generate_chart import build_parser, generate_chart

    chart = tmp_path / "chart.svg"
    generate_chart(build_parser().parse_args(["--output", str(chart)]))
    colors = {color.upper() for color in re.findall(r'fill="(#[0-9A-Fa-f]{6})"', chart.read_text(encoding="utf-8"))}
    assert "#404040" not in colors
    assert build_parser().parse_args([]).edge_color == "#000000"
