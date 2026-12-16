import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QSettings

import GUI
import gantry_controls
from pathprogrammer import acquisition
from pathprogrammer.ipc import MANUAL_JOG
from pathprogrammer.ui.main_window import MainWindow


@pytest.mark.parametrize("connected", [False, True])
def test_calibrator_close_only_restores_motor_timeout_on_an_open_link(monkeypatch, connected):
    send = Mock()
    monkeypatch.setattr(GUI, "_connected", lambda: connected)
    monkeypatch.setattr(GUI, "send_gcode", send)
    monkeypatch.setattr(GUI, "quickstop", Mock())
    monkeypatch.setattr(GUI, "disconnect", Mock())
    monkeypatch.setattr(GUI, "_stop", threading.Event())
    GUI.App.on_close(Mock(link=None))
    if connected:
        send.assert_called_once_with("M84 S120", timeout=2)
    else:
        send.assert_not_called()
    GUI.disconnect.assert_called_once()


@pytest.mark.parametrize("failure", [None, "open", "position"])
def test_calibrator_reports_printer_ready_only_after_position(monkeypatch, failure):
    app = GUI.App.__new__(GUI.App)
    app._gauge_running = False
    app.link, app.progress_label, app.gauge = Mock(), Mock(), Mock()
    app.gauge.pos = dict.fromkeys("xyz")
    app.report_error, app.poll_gauge = Mock(), Mock()
    app.root = Mock()
    app.root.after.side_effect = lambda delay, callback: callback()
    finished = threading.Event()
    app.link.send_printer_ready.side_effect = lambda *args: finished.set()
    enable = Mock(side_effect=RuntimeError("USB stalled") if failure == "open" else None)
    read = Mock(return_value=(1, 2, 3), side_effect=RuntimeError("M114 failed") if failure == "position" else None)
    monkeypatch.setattr(GUI, "enable_metrics", enable)
    monkeypatch.setattr(GUI, "read_position", read)
    app.start_gauge()
    assert finished.wait(2)
    if failure:
        assert app.link.send_printer_ready.call_args.args[0] is False
        assert "USB stalled" in app.link.send_printer_ready.call_args.args[1] if failure == "open" else (
            "M114 failed" in app.link.send_printer_ready.call_args.args[1])
    else:
        app.link.send_printer_ready.assert_called_once_with(True)
    assert read.call_count == int(failure != "open")


def test_manual_controls_dispatch_minimum_jog_and_hide_stale_force(qtbot, tmp_path, monkeypatch):
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    qtbot.addWidget(window)
    controls = window.printer_controls
    tabs = window.centralWidget()
    assert tabs.tabText(tabs.indexOf(controls)) == "Printer Controls"
    assert not controls.jog_buttons["z", -1].isEnabled()
    assert controls.force_limit.value() == 100
    assert controls.force_limit.maximum() == 3000
    tabs.setCurrentWidget(controls)
    window.show()
    assert controls.force_graph.isVisible()

    jog = Mock(return_value=True)
    halt = Mock(return_value=True)
    monkeypatch.setattr(window.server, "manual_jog", jog)
    monkeypatch.setattr(window.server, "halt", halt)
    end_manual_jog = Mock(return_value=True)
    monkeypatch.setattr(window.server, "end_manual_jog", end_manual_jog)
    with monkeypatch.context() as link:
        link.setattr(window.server, "conn", object())
        link.setattr(window.server, "is_running", lambda: True)

        window.on_calibrator_message({"type": "printer_ready", "ok": True})
        window.on_calibrator_message({"type": "force", "g": 8.3})
        window.on_calibrator_message({"type": "force", "g": 12.4})
        window._refresh_printer_controls()
        assert controls.force.text() == "+12.4 g"
        qtbot.waitUntil(lambda: controls.force_graph.samples == [8.3, 12.4])
        assert controls.connect_button.text() == "Disconnect printer"

        controls.steps["z"].setValue(0)
        controls.force_limit.setValue(2500)
        window._refresh_printer_controls()
        assert not controls.calibration_note.isHidden()
        controls.jog_buttons["z", -1].click()
        jog.assert_called_once_with("z", -0.015, 2500)
        assert not controls.jog_buttons["x", 1].isEnabled()
        assert window.printer.hardware_busy
        assert not controls.connect_button.isEnabled()
        controls.stop_button.click()
        halt.assert_called_once()

        window.on_calibrator_message({"type": "goto_done", "label": MANUAL_JOG, "ok": False,
                                      "message": "Jog stopped."})
        assert "Jog stopped" in controls.status.text()
        assert not window.printer.hardware_busy

        window._live_force_at = acquisition.now() - window.LIVE_FORCE_MAX_AGE_S - 1
        window._refresh_printer_controls()
        assert controls.force.text() == "No live reading"
        qtbot.waitUntil(lambda: controls.force_graph.samples is None)
        assert not controls.jog_buttons["z", -1].isEnabled()
        assert controls.jog_buttons["z", 1].isEnabled()

        tabs.setCurrentIndex(0)
        end_manual_jog.assert_called_once()

    window.close()


def test_manual_controls_share_the_live_preview_and_led_controls(qtbot, tmp_path):
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    qtbot.addWidget(window)
    photo = window.photo
    lighting = photo.lighting
    tabs = window.centralWidget()
    try:
        window.show()
        assert photo.view.isVisibleTo(photo)
        assert photo.isAncestorOf(lighting)

        tabs.setCurrentWidget(window.printer_controls)
        qtbot.waitUntil(photo.view.isVisible)
        assert window.printer_controls.isAncestorOf(photo.view)
        assert window.printer_controls.isAncestorOf(photo.state_label)
        assert window.printer_controls.isAncestorOf(lighting)
        assert lighting.isVisible()
        photo.frameReady.emit(np.full((60, 80, 3), 127, dtype=np.uint8))
        assert not photo.view.pixmap().isNull()

        lighting._connection_changed(75, "")
        lighting.brightness.setValue(20)
        with qtbot.waitSignal(lighting.apply_requested) as request:
            lighting.apply_btn.click()
        assert request.args == [(255, 255, 255), 20]
        lighting._apply_finished("")
        assert photo.release()
        assert photo.view.text() == "Camera in use by the run"
        assert not lighting.apply_btn.isEnabled()

        tabs.setCurrentIndex(0)
        qtbot.waitUntil(photo.view.isVisible)
        assert photo.isAncestorOf(photo.view)
        assert photo.isAncestorOf(lighting)
        assert lighting.applied_setting() == ((255, 255, 255), 20)
        assert not lighting.apply_btn.isEnabled()
        photo.resume()
        assert lighting.apply_btn.isEnabled()
    finally:
        window.close()


@pytest.mark.parametrize(("axis", "distance", "force", "limit", "line", "after"), [
    ("x", 0.06, 0, 100, "G1 X0.060 Y0.000 F300", (90.06, 110, 30)),
    ("y", -0.06, 0, 100, "G1 X0.000 Y-0.060 F300", (90, 109.94, 30)),
    ("z", -0.015, 0, 100, "G1 Z-0.015 F120", (90, 110, 29.985)),
    ("z", -0.015, 1800, 2500, "G1 Z-0.015 F120", (90, 110, 29.985)),
    ("z", -0.014, 0, 100, None, (90, 110, 30)),
    ("z", -0.02, 110, 100, None, (90, 110, 30)),
    ("z", -0.02, 2600, 2500, None, (90, 110, 30)),
    ("z", -0.02, 0, 3001, None, (90, 110, 30)),
])
def test_manual_jog_from_ipc_preserves_gcode_precision_and_checks_force(
        monkeypatch, axis, distance, force, limit, line, after):
    commands = []
    positions = iter([(90, 110, 30), after])
    monkeypatch.setattr(GUI, "_connected", lambda: True)
    monkeypatch.setattr(GUI, "read_position", lambda: next(positions))
    monkeypatch.setattr(gantry_controls, "_send", lambda cmd, **kwargs: commands.append(cmd))
    monkeypatch.setattr(GUI, "telemetry_problem", lambda gauge: None)
    finished = threading.Event()
    replies = []

    def done(*args):
        replies.append(args)
        finished.set()

    app = GUI.App.__new__(GUI.App)
    app.link = SimpleNamespace(send_goto_done=done)
    app._creep_cancel = threading.Event()
    app._tared = True
    app.gauge = SimpleNamespace(force_g=lambda n: force)
    app.motion = SimpleNamespace(pending=0, halt=lambda: None)
    app._manual_trip_g = 0
    app.on_link_message({"type": "manual_jog", "axis": axis, "distance": distance, "force_limit_g": limit})
    assert finished.wait(2)
    with gantry_controls._lock:  # wait for the worker to release the printer
        assert commands == (["G91", line, "M400", "G90"] if line else [])
    [[label, ok, _]] = replies
    assert label == MANUAL_JOG
    assert ok == bool(line)
    if ok and axis == "z":
        assert app._manual_trip_g == limit
        app.on_link_message({"type": "end_manual_jog"})
        assert app._manual_trip_g == 0
