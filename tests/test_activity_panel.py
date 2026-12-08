"""The Printer activity box: the one place that says what the printer and the app are doing."""
from PySide6.QtCore import QSettings

import gantry_controls
from pathprogrammer import ipc
from pathprogrammer.ui.main_window import MainWindow
from tests.test_calibration_wizard import msg, win   # noqa: F401 (fixture)


def test_calibrator_activity_and_statuses_end_up_in_the_activity_box(win, qtbot):
    w = win
    a = w.activity
    assert "not connected" in a.now_label.text()
    msg(w, "hello")
    assert "idle" in a.now_label.text()
    msg(w, "activity", label="homing X and Y", command="G28 X Y")
    assert "homing X and Y" in a.now_label.text() and "G28 X Y" in a.now_label.text()
    msg(w, "activity", label="", command="G28 X Y")
    assert "idle" in a.now_label.text()
    w.measure.set_status("Procedure: step 3 of 10...", "busy")
    assert "Measure: Procedure: step 3 of 10..." in a.message_label.text()
    w._auto_status("Automatic calibration, cone 2: touching...", "busy")
    w.printer.state_label.setText("PRINTING 45 %")
    log = a.log.toPlainText()
    assert "Printer: homing X and Y" in log and "step 3 of 10" in log and "cone 2: touching" in log
    assert "Print job: PRINTING 45 %" in log
    w.printer.state_label.setText("PRINTING 46 %")             # only the numbers changed: no new log line
    assert a.log.toPlainText().count("Print job: PRINTING") == 1
    assert "46 %" in a.job_label.text()
    assert w.measure.status.isHidden() and w.left.auto_status.isHidden()
    msg(w, "bye")
    assert "not connected" in a.now_label.text()


def test_measure_settings_fold_away(win):
    box = win.measure_box
    box.set_expanded(False)
    assert win.measure.isHidden() and not win.activity.isHidden()
    box.set_expanded(True)
    assert not win.measure.isHidden()


def test_the_model_preview_folds_away_with_model_control(win):
    win.model_box.set_expanded(False)
    assert not win.view.isVisibleTo(win) and not win.model_control_box.isVisibleTo(win)
    win.model_box.set_expanded(True)
    assert win.view.isVisibleTo(win) and win.model_control_box.isVisibleTo(win)


def test_an_old_default_settle_time_of_500_ms_becomes_1_s(qtbot, tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    s.setValue("measure/settle_ms", 500.0)
    w = MainWindow(s)
    qtbot.addWidget(w)
    assert w.measure.settle_ms.value() == 1000.0
    w.measure.settle_ms.setValue(500.0)                          # chosen again: stays
    w2 = MainWindow(s)
    qtbot.addWidget(w2)
    assert w2.measure.settle_ms.value() == 500.0
    w.server.close()
    w2.server.close()


def test_gantry_activity_listeners_hear_start_and_end():
    heard = []
    gantry_controls.activity_listeners.append(lambda label, cmd: heard.append(label))
    try:
        with gantry_controls.activity("sliding the sensor sideways"):
            pass
    finally:
        gantry_controls.activity_listeners.clear()
    assert heard == ["sliding the sensor sideways", ""]


def test_slide_message():
    m = ipc.slide_msg(1.5, 0, 60, "slide +X")
    assert m == {"v": ipc.VERSION, "type": "slide", "dx": 1.5, "dy": 0.0, "feed": 60.0, "label": "slide +X"}
