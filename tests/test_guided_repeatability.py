"""The guided Camera XY tab: its steps, what they ask for, and the setup kept between tests."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QMessageBox

import machine_settings
from pathprogrammer import optical_repeatability
from pathprogrammer.ipc import MANUAL_JOG
from pathprogrammer.ui import main_window, optical_repeatability_panel
from pathprogrammer.ui.guided_repeatability_panel import Step
from pathprogrammer.ui.main_window import MainWindow
from pathprogrammer.ui.sensor_profiles import SensorProfiles


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch, verified_optical_fixture):
    lens = optical_repeatability._simulated_lens()
    monkeypatch.setattr(optical_repeatability.LensCalibration, "load", staticmethod(lambda path: lens))
    lens_file = tmp_path / "lens.json"
    lens_file.write_text("{}")
    real = machine_settings.load()
    settings = replace(real, focusfield=replace(verified_optical_fixture, lens_calibration_record=str(lens_file)),
                       sensor=replace(real.sensor, offset_x=14.43, offset_y=-38.86, measured=True))
    monkeypatch.setattr(optical_repeatability_panel.machine_settings, "load", lambda *args: settings)
    monkeypatch.setattr(main_window, "SensorProfiles", lambda path: SensorProfiles(path, directory=tmp_path / "library"))
    w = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    w.settings.setValue("runs_folder", str(tmp_path / "runs"))
    qtbot.addWidget(w)
    w.centralWidget().setCurrentWidget(w.guided_repeatability)
    w.show()
    yield w
    if w.guided_repeatability.active:
        w.guided_repeatability.stop_run()
        qtbot.waitUntil(lambda: not w.guided_repeatability.active, timeout=10000)
    w.server.close()


@pytest.fixture
def sheet(tmp_path):
    return optical_repeatability.save_paper_targets(tmp_path / "sheet.pdf", machine_settings.load(),
                                                    ((-14.43, 38.86),), centred=True)


def choose(panel, mode):
    panel.mode.setCurrentIndex(panel.mode.findData(mode))


def walk_to_review(panel, sheet):
    """Do what every step asks; a step never lets go before that."""
    asked = []

    def step(expected, *actions):
        assert panel.step is expected
        for act in actions:
            assert not panel.next_btn.isEnabled() and panel.blocker()
            asked.append(panel.blocker())
            act()
        assert panel.next_btn.isEnabled(), panel.blocker()
        panel.next_btn.click()

    step(Step.TEST)
    step(Step.SHEET, lambda: panel.plate.setText(str(sheet)), lambda: panel.pitch.setText("11.95, 12.02"),
         lambda: panel.sheet_ok.setChecked(True))
    step(Step.SETTINGS)
    step(Step.MOUNT, *(lambda box=box: box.setChecked(True) for box in
                       (panel.holder_ok, panel.homed_ok, panel.mounted_ok, panel.taped_ok)))
    step(Step.CENTRE, lambda: panel.centred_ok.setChecked(True))
    assert panel.step is Step.REVIEW
    return asked


class FakeWorker:
    """Stands in for a finished run on the printer."""

    def __init__(self, plan, path, state="complete", offset=(-10, 36)):
        manifest = dict(state=state, plan=dict(first=dict(offset=offset)))
        if state == "complete":
            manifest["sheet"] = dict(rotation_deg=1)
        self.plan, self.path = plan, path
        self.session = SimpleNamespace(files=SimpleNamespace(manifest=manifest), exposure_us=1000.0)
        self.complete_data, self.print_unconfirmed, self.result = state == "complete", False, f"run {state}"
        self.cancel = SimpleNamespace(is_set=lambda: False)
        self.confirmation = SimpleNamespace(put=Mock())

    def deleteLater(self):
        pass


def finish(panel, path, **options):
    panel.worker = FakeWorker(panel._plan(), path, **options)
    panel._finished()


def test_both_tabs_stay_next_to_each_other(window):
    tabs = window.centralWidget()
    names = [tabs.tabText(index) for index in range(tabs.count())]
    assert "Positioning Repeatability" in names and "Positioning Repeatability (Guided)" in names
    guided = window.guided_repeatability
    guided.pitch.setText("11, 11")
    assert window.repeatability.optical.pitch.text() == ""
    assert window.settings.value("camera_xy/pitch") in (None, "")       # its own remembered sheet


def test_steps_ask_for_everything_the_run_needs(window, sheet):
    panel = window.guided_repeatability
    walk_to_review(panel, sheet)
    plan = panel._plan()
    assert plan.mode == "pilot" and plan.start_centred and plan.pitch == (11.95, 12.02) and not plan.simulate
    assert panel.start.isVisible() and panel.start.isEnabled() and not panel.next_btn.isVisible()
    assert "11.95, 12.02" in panel.review.text()
    panel.back_btn.click()
    assert panel.step is Step.CENTRE
    panel.plate.setText(str(sheet) + "x")               # another sheet: nothing confirmed still counts
    assert not panel.sheet_ok.isChecked() and not panel.taped_ok.isChecked()


def test_start_keeps_the_final_question_and_the_confirmed_pitch(window, sheet, tmp_path, monkeypatch):
    panel = window.guided_repeatability
    walk_to_review(panel, sheet)
    questions = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda parent, title, text: (questions.append(text), QMessageBox.No)[1])
    panel.printer_link = lambda: object()
    panel.start.click()
    assert "above the centre cross NOW" in questions[0] and not panel.active and panel.step is Step.REVIEW
    panel.worker = worker = FakeWorker(panel._plan(), tmp_path)
    panel._waiting("set up", True)
    worker.confirmation.put.assert_called_once_with((11.95, 12.02))     # not asked a second time
    panel._waiting("mount the sensor assembly", False)
    assert panel.resume.isVisibleTo(panel) and worker.confirmation.put.call_count == 1
    panel.worker = None


def test_next_test_starts_from_the_measured_setup(window, sheet, tmp_path):
    panel = window.guided_repeatability
    walk_to_review(panel, sheet)
    finish(panel, tmp_path)
    assert panel.step is Step.RESULTS and "run complete" in panel.results_note.text()
    panel.again_btn.click()
    choose(panel, "backlash")
    assert panel.kept_note.isVisible()
    panel.next_btn.click()
    panel.next_btn.click()
    assert panel.step is Step.REVIEW
    plan = panel._plan()
    assert plan.mode == "backlash" and plan.first.offset == (-10, 36) and not plan.start_centred
    plan.validate(machine_settings.load())
    panel._show_step(Step.TEST)
    panel.moved_btn.click()
    assert panel.route() == tuple(Step) and panel._plan().start_centred
    assert panel.sheet_ok.isChecked() and not panel.homed_ok.isChecked()        # the print is still the same


@pytest.mark.parametrize(("mode", "state"), [("pilot", "failed"), ("pilot", "stopped"), ("protocol", "complete")])
def test_setup_is_not_kept_after_a_stopped_run_or_the_sensor_assembly(window, sheet, tmp_path, mode, state):
    panel = window.guided_repeatability
    walk_to_review(panel, sheet)
    choose(panel, mode)
    panel.assembled_z.setText("70")
    finish(panel, tmp_path, state=state)
    assert panel.kept_offset is None and not panel.homed_ok.isChecked() and not panel.centred_ok.isChecked()


@pytest.mark.parametrize(("choice", "phases"), [("baseline", {"A"}), ("homing", {"B"}), ("speeds", {"S1", "S2"}),
                                                ("backlash", set())])
def test_every_test_runs_on_its_own_in_simulation(window, qtbot, choice, phases):
    panel = window.guided_repeatability
    panel.simulate.setChecked(True)
    choose(panel, choice)
    panel.trial_speeds.setText("10, 20")
    panel.cycles.setValue(2)
    panel.frames.setValue(1)
    for _ in range(2):
        panel.next_btn.click()
    assert panel.step is Step.REVIEW
    panel.start.click()
    assert panel.active and panel.stop.isVisible() and not panel.back_btn.isVisible()
    tabs = window.centralWidget()
    assert not tabs.isTabEnabled(tabs.indexOf(window.repeatability))
    assert "Another repeatability test" in window._prepare_repeatability(True)
    qtbot.waitUntil(lambda: not panel.active, timeout=20000)
    assert panel.step is Step.RESULTS and tabs.isTabEnabled(tabs.indexOf(window.repeatability))
    manifest = json.loads((panel.run_path / "session.json").read_text())
    assert manifest["measurement_quality"]["status"] == "complete" and set(manifest["phases"]) == phases
    homes = (panel.run_path / "motion.csv").read_text().count("home_xy")
    assert homes == (1 + 4 if choice == "homing" else 1)
    assert panel.kept_offset is None                # a simulation says nothing about the real setup


def test_speeds_are_needed_to_compare_them(window):
    panel = window.guided_repeatability
    choose(panel, "speeds")
    assert "speeds" in panel.blocker() and not panel.next_btn.isEnabled()
    panel.trial_speeds.setText("10, 20")
    assert panel.next_btn.isEnabled()
    choose(panel, "baseline")                       # speeds typed for another test are not used
    assert panel._plan().trial_speeds == ()


def test_camera_is_centred_from_the_tab(window, monkeypatch):
    panel = window.guided_repeatability
    panel._show_step(Step.CENTRE)
    panel.on_live_frame(np.full((60, 80, 3), 127, np.uint8))
    assert panel.view.isVisible() and not panel.view.pixmap().isNull()
    jog, ended = Mock(return_value=True), Mock(return_value=True)
    monkeypatch.setattr(window.server, "manual_jog", jog)
    monkeypatch.setattr(window.server, "end_manual_jog", ended)
    monkeypatch.setattr(window.server, "halt", Mock(return_value=True))
    with monkeypatch.context() as link:
        link.setattr(window.server, "conn", object())
        link.setattr(window.server, "is_running", lambda: True)
        window._refresh_printer_controls()
        assert not panel.jog.buttons["z", -1].isEnabled()           # no load cell data: never upwards
        panel.centred_ok.setChecked(True)
        panel.jog.step.setCurrentIndex(panel.jog.step.findData(1.0))
        panel.jog.buttons["x", -1].click()
        jog.assert_called_once_with("x", -1.0, machine_settings.SETTINGS.forces.jog_stop_g)
        assert not panel.centred_ok.isChecked() and "Wait for the move" in panel.blocker()
        window.on_calibrator_message({"type": "goto_done", "label": MANUAL_JOG, "ok": True, "message": "Jogged."})
        assert panel.jog.status.text() == "Jogged." and "Centre the cross" in panel.blocker()
        window.centralWidget().setCurrentIndex(0)
        ended.assert_called_once()


def test_stop_and_close_reach_the_guided_run(window, monkeypatch):
    panel = window.guided_repeatability
    stopped = Mock()
    monkeypatch.setattr(panel, "stop_run", stopped)
    with monkeypatch.context() as patch:
        patch.setattr(panel, "worker", SimpleNamespace(plan=SimpleNamespace(simulate=False)))
        assert window._other_tab_active and window._manual_printer_busy()
        window.stop()
        stopped.assert_called_once()
        assert not window.close()
        assert stopped.call_count == 2
    window._close_after_repeatability = False
