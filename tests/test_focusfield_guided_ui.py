from dataclasses import replace
import json
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QSettings, QThread
from PySide6.QtWidgets import QMessageBox

from focusfield.hardware import SimStage
from machine_settings import SETTINGS
from pathprogrammer.ui import focusfield_panel, guided_focusfield_panel
from pathprogrammer.ui.guided_focusfield_panel import Step
from pathprogrammer.ui.main_window import MainWindow


@pytest.fixture
def window(qtbot, tmp_path):
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    window.settings.setValue("runs_folder", str(tmp_path))
    qtbot.addWidget(window)
    window.centralWidget().setCurrentWidget(window.guided_focusfield)
    yield window
    window.server.close()


def test_guided_tab_opens_in_real_mode_without_starting_hardware(window, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Navigation opened real hardware")

    monkeypatch.setattr(focusfield_panel, "CameraAdapter", forbidden)
    monkeypatch.setattr(guided_focusfield_panel, "CameraAdapter", forbidden)
    monkeypatch.setattr(focusfield_panel, "ZStage", forbidden)
    panel = window.guided_focusfield

    def no_reference(fixture):                 # whatever the real settings have
        raise ValueError("A saved, independently measured WD reference is required before physical motion")
    monkeypatch.setattr(guided_focusfield_panel, "validate_reference", no_reference)
    assert window.centralWidget().tabText(1) == "Focus-Field MTF"
    assert window.focusfield.simulate.isChecked()
    assert not panel.simulate.isChecked()
    assert panel.step is Step.MODE
    assert panel.mode_group.isVisibleTo(panel)
    assert not panel.preview_btn.isVisibleTo(panel)
    assert not panel.start_btn.isVisibleTo(panel)
    panel.advance()
    assert panel.step is Step.REFERENCE
    assert panel.wd_btn.isVisibleTo(panel)
    assert not panel.start_btn.isVisibleTo(panel)
    panel.advance()
    assert panel.step is Step.REFERENCE
    assert panel.thread is None
    assert "measured WD reference" in panel.notice.text()
    panel.back()
    assert panel.step is Step.MODE


def test_guided_simulated_scan_can_go_back_and_recheck_chart(window, qtbot, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A simulated scan opened real hardware")

    monkeypatch.setattr(focusfield_panel, "CameraAdapter", forbidden)
    monkeypatch.setattr(focusfield_panel, "ZStage", forbidden)
    panel = window.guided_focusfield
    gui_thread = QCoreApplication.instance().thread()
    completions = []
    after_task_finished = panel.after_task_finished

    def track_thread(result):
        completions.append(QThread.currentThread())
        after_task_finished(result)

    monkeypatch.setattr(panel, "after_task_finished", track_thread)
    panel.simulate.setChecked(True)
    panel.advance()
    assert panel.step is Step.SWEEP
    panel.preset.setCurrentText("Quick check")
    panel.half_span.setValue(0.1)
    panel.advance()
    assert panel.step is Step.TARGET
    assert not panel.fixture_btn.isVisibleTo(panel)
    panel.advance()
    assert panel.step is Step.CHART
    assert not panel.next_btn.isEnabled()
    panel.check_preview()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert panel.next_btn.isEnabled()
    panel.advance()
    assert panel.step is Step.REVIEW
    panel.back()
    panel.back()
    panel.back()
    panel.fields["exposure_us"].setValue(12000)
    assert panel.last_preview is None
    panel.advance()
    panel.advance()
    assert panel.step is Step.CHART
    assert not panel.next_btn.isEnabled()
    panel.check_preview()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    panel.advance()
    assert panel.step is Step.REVIEW
    panel.start_scan()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=45000)
    assert panel.step is Step.RESULTS
    assert panel.report_path.is_file()
    manifest = json.loads((panel.run_path / "manifest.json").read_text())
    assert manifest["simulated"] and manifest["acquisition_complete"]
    assert manifest["analysis_complete"] and not manifest["measurement_valid"]
    assert completions == [gui_thread, gui_thread, gui_thread]


def test_real_dry_run_updates_only_motion_step_and_expires_when_range_widens(
        window, qtbot, monkeypatch, verified_optical_fixture):
    fixture = replace(verified_optical_fixture, camera_pipeline_verified=False, frame_timing_verified=False)
    settings = replace(SETTINGS, focusfield=fixture)
    stage = SimStage(fixture)
    stage.simulated = False

    def forbidden(*args, **kwargs):
        pytest.fail("A motion-only operation opened the camera")

    monkeypatch.setattr(focusfield_panel, "load_settings", lambda: settings)
    monkeypatch.setattr(guided_focusfield_panel, "load_settings", lambda: settings)
    monkeypatch.setattr(focusfield_panel, "ZStage", lambda *args: stage)
    monkeypatch.setattr(focusfield_panel, "CameraAdapter", forbidden)
    monkeypatch.setattr(window.photo, "release", forbidden)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    panel = window.guided_focusfield
    panel.advance()
    panel.reference_ok.setChecked(True)
    panel.advance()
    panel.preset.setCurrentText("Quick check")
    panel.half_span.setValue(0.1)
    panel.fields["settle_s"].setValue(0)
    panel.advance()
    panel.target_ok.setChecked(True)
    panel.advance()
    assert panel.step is Step.MOTION
    for name in ("fixture_and_clearance", "increasing_z_lowers_bed", "firmware_and_stop_verified", "manual_printer_idle"):
        panel.checks[name].setChecked(True)
    assert panel.dry_run_btn.isEnabled()
    panel.run_motion_check()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert panel.step is Step.MOTION and panel.report_path is None
    assert panel.motion_ok.isVisibleTo(panel) and not panel.next_btn.isEnabled()
    panel.motion_ok.setChecked(True)
    assert panel.next_btn.isEnabled()
    panel.back()
    panel.back()
    panel.fields["exposure_us"].setValue(12000)
    assert panel._motion_check_covers()
    panel.half_span.setValue(0.2)
    assert not panel._motion_check_covers()
    panel.advance()
    panel.advance()
    assert panel.step is Step.MOTION and not panel.next_btn.isEnabled()


def test_legacy_hardware_blocks_guided_and_guided_blocks_legacy(window, monkeypatch):
    panel = window.guided_focusfield
    legacy = window.focusfield

    def forbidden(*args, **kwargs):
        pytest.fail("The other Focus-Field tab borrowed the active camera")

    monkeypatch.setattr(window.photo, "release", forbidden)
    for active, attempting in ((legacy, panel), (panel, legacy)):
        active.hardware_active = True
        try:
            with pytest.raises(RuntimeError, match="other Focus-Field tab"):
                attempting._start_task(lambda: None, physical=True, borrow_camera=True)
            with pytest.raises(RuntimeError, match="other Focus-Field tab"):
                attempting._read_printer_z()
        finally:
            active.hardware_active = False


def test_detected_camera_must_match_saved_reference(window, qtbot, monkeypatch, verified_optical_fixture):
    settings = replace(SETTINGS, focusfield=verified_optical_fixture)
    handoff = []

    class Camera:
        def __init__(self, _recipe):
            self.cancel = threading.Event()

        def open(self):
            handoff.append("open")

        def capture(self):
            return SimpleNamespace(metadata={"camera_serial": "DIFFERENT"})

        def close(self):
            handoff.append("close")

    def forbidden(*args, **kwargs):
        pytest.fail("Reading the camera identity opened the printer")

    monkeypatch.setattr(guided_focusfield_panel, "CameraAdapter", Camera)
    monkeypatch.setattr(focusfield_panel, "ZStage", forbidden)
    monkeypatch.setattr(guided_focusfield_panel, "load_settings", lambda: settings)
    monkeypatch.setattr(window.photo, "release", lambda: handoff.append("release"))
    monkeypatch.setattr(window.photo, "resume", lambda: handoff.append("resume"))
    panel = window.guided_focusfield
    panel.advance()
    panel.reference_ok.setChecked(True)
    assert panel.next_btn.isEnabled()
    panel.read_camera_serial()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert handoff == ["release", "open", "close", "resume"]
    assert panel.step is Step.REFERENCE
    assert not panel.reference_ok.isEnabled()
    assert not panel.next_btn.isEnabled()
    assert "does not match" in panel.notice.text()


@pytest.mark.parametrize("step", [Step.LENS, Step.CHART])
def test_external_reference_change_blocks_the_previous_step_action(
        window, monkeypatch, verified_optical_fixture, step):
    panel = window.guided_focusfield
    panel.fixture_profile = verified_optical_fixture
    panel._show_step(step)
    next_settings = replace(SETTINGS, focusfield=replace(verified_optical_fixture, calibration_id="changed"))
    monkeypatch.setattr(guided_focusfield_panel, "load_settings", lambda: next_settings)

    def forbidden(*args, **kwargs):
        pytest.fail("The previous step opened the camera after the reference changed")

    monkeypatch.setattr(focusfield_panel.FocusFieldPanel, "check_preview", forbidden)
    if step is Step.LENS:
        panel.check_checkerboard()
    else:
        panel.check_preview()
    assert panel.step is Step.REFERENCE
    assert not panel.reference_ok.isChecked()


def test_setup_change_expires_checkerboard_check_but_preserves_recorded_positions_until_target_moves(window):
    panel = window.guided_focusfield
    panel._show_step(Step.TARGET)
    panel.target_ok.setChecked(True)
    panel._show_step(Step.SWEEP)
    panel._checkerboard_size = (160, 120)
    panel.clearance_check.setChecked(True)
    panel.panel_positions.update(checkerboard=(12, 30))
    panel.fields["exposure_us"].setValue(12000)
    assert panel._checkerboard_size is None
    assert not panel.clearance_check.isChecked()
    assert panel.panel_positions == {"checkerboard": (12, 30)}
    panel._show_step(Step.TARGET)
    panel.target_ok.setChecked(False)
    assert not panel.panel_positions
    assert panel.xy_calibration is None


def test_global_stop_cancels_the_guided_worker_without_falling_back_to_hardware(
        window, qtbot, monkeypatch):
    from pathprogrammer.ui import main_window

    def forbidden(*args, **kwargs):
        pytest.fail("STOP dispatched a real printer command during a simulated operation")

    monkeypatch.setattr(main_window, "PrinterHardware", forbidden)
    window.run.simulate.setChecked(False)
    panel = window.guided_focusfield
    panel.simulate.setChecked(True)
    cancel = threading.Event()

    def work():
        from focusfield.controller import RunResult
        cancel.wait(10)
        return RunResult("ABORTED", "", "Cancelled")

    panel._start_task(work, task_cancel=cancel)
    panel.thread.start()
    window.stop()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert cancel.is_set()
    assert "Cancelled" in panel.status.toPlainText()


def test_target_and_checkerboard_previews_never_move_the_printer(
        window, qtbot, tmp_path, monkeypatch, verified_optical_fixture):
    import numpy as np
    from PySide6.QtWidgets import QFileDialog
    from focusfield.acquisition import Capture, capture_metadata

    settings = replace(SETTINGS, focusfield=verified_optical_fixture)
    image = np.full((480, 640, 3), 225, dtype=np.uint8)
    for row in range(6):
        for col in range(8):
            if (row + col) % 2 == 0:
                y, x = 132 + row * 36, 176 + col * 36
                image[y:y + 36, x:x + 36] = 25

    class Camera:
        def __init__(self, _recipe):
            pass

        def open(self):
            pass

        def fresh(self):
            pass

        def capture(self):
            return Capture(image, capture_metadata("RGB8", "SIMULATED", 10000, 1))

        def close(self):
            pass

    def forbidden(*args, **kwargs):
        pytest.fail("A camera preview opened the printer")

    monkeypatch.setattr(focusfield_panel, "CameraAdapter", Camera)
    monkeypatch.setattr(focusfield_panel, "ZStage", forbidden)
    monkeypatch.setattr(focusfield_panel, "_preview_printer_wd", forbidden)
    monkeypatch.setattr(focusfield_panel, "load_settings", lambda: settings)
    monkeypatch.setattr(guided_focusfield_panel, "load_settings", lambda: settings)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "sheet.svg"), ""))
    panel = window.guided_focusfield
    panel.refresh_profile()
    panel.preset.setCurrentText("Quick check")
    panel.generate_chart()
    panel._show_step(Step.TARGET)
    panel.preview_target()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert "Target preview captured" in panel.status.toPlainText()
    assert panel.last_preview is None
    panel._show_step(Step.LENS)
    panel.calibration_path.setChecked(True)
    assert panel.checkerboard_btn.isVisibleTo(panel)
    assert not panel.clearance_check.isVisibleTo(panel)
    panel.check_checkerboard()
    qtbot.waitUntil(lambda: panel.thread is None, timeout=10000)
    assert "Detected 35 checkerboard corners" in panel.status.toPlainText()
    assert panel.clearance_check.isVisibleTo(panel)
    assert not panel.measure_xy_btn.isVisibleTo(panel)
    panel.clearance_check.setChecked(True)
    assert panel.measure_xy_btn.isVisibleTo(panel)
    assert not panel.calibrate_btn.isVisibleTo(panel)
    assert not panel.start_btn.isVisibleTo(panel)


def test_guided_lens_calibration_on_quick_check_is_refused(window, monkeypatch):
    from focusfield.flat_calibration import LENS_NEEDS_RAW

    def forbidden(*args, **kwargs):
        pytest.fail("A Quick check lens calibration started")

    monkeypatch.setattr(focusfield_panel, "FlatCalibrationController", forbidden)
    monkeypatch.setattr(focusfield_panel, "CameraAdapter", forbidden)
    panel = window.guided_focusfield
    assert not panel.simulate.isChecked()
    panel.preset.setCurrentText("Quick check")
    panel.start_flat_calibration()
    assert panel.notice.text() == LENS_NEEDS_RAW
    assert panel.thread is None
