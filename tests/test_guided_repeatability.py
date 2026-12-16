"""The guided Camera XY tab: its steps, what they ask for, and the setup kept between tests."""
import json
import os
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QMessageBox

import dock
import machine_settings
from pathprogrammer import optical_repeatability
from pathprogrammer.ipc import MANUAL_JOG
from pathprogrammer.ui import guided_repeatability_panel, main_window, optical_repeatability_panel
from pathprogrammer.ui.guided_repeatability_panel import Step
from pathprogrammer.ui.main_window import MainWindow
from pathprogrammer.ui.sensor_profiles import SensorProfiles
from pathprogrammer.repeatability_history import ORDER, read_history, suggest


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
                       (panel.holder_ok, panel.homed_ok, panel.mounted_ok, panel.placed_ok)))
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
    assert not panel.sheet_ok.isChecked() and not panel.placed_ok.isChecked()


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


def test_stalled_printer_open_invalidates_guided_setup(window, sheet, monkeypatch):
    panel = window.guided_repeatability
    walk_to_review(panel, sheet)  # the printer's own controls need no app connection
    panel.back()
    assert panel.step is Step.CENTRE and panel.next_btn.isEnabled()
    jog = Mock()
    with monkeypatch.context() as link:
        link.setattr(window.server, "conn", object())
        link.setattr(window.server, "is_running", lambda: True)
        link.setattr(window.server, "manual_jog", jog)
        window.on_calibrator_message({"type": "hello"})
        window._refresh_printer_controls()
        assert not panel.next_btn.isEnabled() and not panel.jog.connected
        assert panel.jog.connect_button.text() == "Connecting…"
        assert not any(button.isEnabled() for button in panel.jog.buttons.values())
        window._manual_jog("x", 1, 100)
        jog.assert_not_called()
        window.on_calibrator_message({"type": "printer_ready", "ok": False, "message": "USB setup stalled"})
        assert panel.step is Step.MOUNT and not panel.next_btn.isEnabled()
        assert not panel.homed_ok.isChecked() and not panel.centred_ok.isChecked()
        assert "USB setup stalled" in panel.status.text()
        assert window.printer_controls.connection.text() == "Connection failed"
        assert not any(button.isEnabled() for button in panel.jog.buttons.values())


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
        window.on_calibrator_message({"type": "printer_ready", "ok": True})
        assert panel.jog.connected and panel.jog.buttons["x", -1].isEnabled()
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


def record(folder, name, mode, *, state="complete", quality="complete", simulate=False, profile="", speeds=(), at=0):
    run = folder / name
    run.mkdir(parents=True)
    path = run / "session.json"
    path.write_text(json.dumps(dict(
        state=state, plan=dict(mode=mode, simulate=simulate, profile=profile, trial_speeds=list(speeds)),
        measurement_quality=dict(status=quality, valid=10 if quality == "complete" else 7, expected=10))))
    os.utime(path, (1_800_000_000 + at,) * 2)
    return path


def test_suggestions_follow_the_order_and_only_count_complete_runs(tmp_path):
    assert suggest(read_history(tmp_path / "missing")).test == "pilot"
    record(tmp_path, "a", "pilot", quality="partial")
    again = suggest(read_history(tmp_path))
    assert again.test == "pilot" and again.failed.readings == "7/10"
    modes = dict(pilot="pilot", baseline="baseline", homing="homing", backlash="backlash", speeds="baseline",
                 protocol="protocol")
    for number, test in enumerate(ORDER, 1):
        assert suggest(read_history(tmp_path)).test == test
        record(tmp_path, f"run{number}", modes[test], speeds=(10, 20) if test == "speeds" else (), at=number)
    assert suggest(read_history(tmp_path)).test is None


def test_other_setups_simulations_and_broken_files_do_not_count(tmp_path):
    record(tmp_path, "simulated", "pilot", simulate=True)
    record(tmp_path, "other", "pilot", profile="Other mount")
    record(tmp_path, "stopped", "pilot", state="stopped")
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "session.json").write_text("{")
    (tmp_path / "list").mkdir()
    (tmp_path / "list" / "session.json").write_text("[]")
    assert suggest(read_history(tmp_path)).test == "pilot"
    assert suggest(read_history(tmp_path, simulated=True)).test == "baseline"
    assert suggest(read_history(tmp_path, profile="Other mount")).test == "baseline"


def test_a_later_test_makes_the_pilot_unnecessary_and_ad_covers_a_and_b(tmp_path):
    record(tmp_path, "a", "backlash")
    assert suggest(read_history(tmp_path)).test == "baseline"
    record(tmp_path, "b", "protocol")
    assert suggest(read_history(tmp_path)).test == "speeds"


def test_first_page_selects_the_suggestion_but_not_over_a_choice(window, tmp_path):
    panel = window.guided_repeatability
    assert panel.mode.currentData() == "pilot" and "No finished tests" in panel.suggestion_note.text()
    record(tmp_path / "runs" / "repeatability" / "camera_xy", "a", "pilot")
    tabs = window.centralWidget()
    tabs.setCurrentIndex(0)
    tabs.setCurrentWidget(panel)                    # recorded meanwhile, for example in the other tab
    assert panel.mode.currentData() == "baseline" and "Done" in panel.suggestion_note.text()
    choose(panel, "backlash")
    panel.mode.activated.emit(panel.mode.currentIndex())
    tabs.setCurrentIndex(0)
    tabs.setCurrentWidget(panel)
    assert panel.mode.currentData() == "backlash"


def test_results_lead_straight_to_the_next_test(window, sheet, tmp_path):
    panel = window.guided_repeatability
    runs = tmp_path / "runs" / "repeatability" / "camera_xy"
    walk_to_review(panel, sheet)
    finish(panel, record(runs, "a", "pilot").parent)
    assert panel.next_test_btn.isVisible() and panel.next_test_btn.text().startswith("Next: Repeatability without")
    panel.next_test_btn.click()
    assert panel.step is Step.REVIEW and panel._plan().mode == "baseline"       # the setup still stands
    assert panel.start.isVisible() and not panel.active                         # but nothing starts by itself
    finish(panel, record(runs, "b", "baseline", state="stopped", quality="partial", at=1).parent, state="stopped")
    assert panel.next_test_btn.text().startswith("Repeat: Repeatability without")
    assert "7/10" in panel.next_note.text()
    panel.next_test_btn.click()
    assert panel.step is Step.MOUNT                 # after a stopped run: home and centre again
    for number, mode in enumerate(("baseline", "homing", "backlash"), 2):
        path = record(runs, f"run{number}", mode, at=number).parent
    finish(panel, path)
    panel.next_test_btn.click()
    assert panel.step is Step.TEST and "speeds" in panel.blocker()              # this one needs an answer first


def test_simulated_tests_lead_on_to_each_other(window, qtbot):
    panel = window.guided_repeatability
    panel.simulate.setChecked(True)
    panel.frames.setValue(1)
    panel.cycles.setValue(2)
    panel._show_step(Step.REVIEW)
    panel.start.click()
    qtbot.waitUntil(lambda: not panel.active, timeout=20000)
    panel.next_test_btn.click()
    assert panel.step is Step.REVIEW and panel.mode.currentData() == "baseline"
    panel._show_step(Step.TEST)
    panel.simulate.setChecked(False)                # on the printer nothing was done yet
    assert panel.mode.currentData() == "pilot"


def printed_plate(folder):
    layout = folder / "targets.json"
    optical_repeatability.atomic_json(layout, optical_repeatability.make_layout(
        machine_settings.load(), ((-14.43, 38.86),), "3d"))
    return layout


def test_plate_is_printed_in_step_two_and_then_used(window, qtbot, tmp_path, monkeypatch):
    panel = window.guided_repeatability
    panel._show_step(Step.SHEET)
    assert not panel.print_btn.isVisible() and panel.save_paper.isVisible()
    panel.medium.setCurrentIndex(panel.medium.findData("3d"))
    assert panel.print_btn.isVisible() and panel.filament.isVisible() and not panel.save_paper.isVisible()
    assert "Print the target plate" in panel.blocker()

    asked, calls, answer = [], [], [QMessageBox.No]
    go = threading.Event()

    def printing(settings, offsets, filament, link, folder, cancel, status):
        calls.append((offsets, filament, folder))
        status("Target print · PRINTING · 40%")
        go.wait(10)
        if cancel.is_set():
            raise InterruptedError("Target print ended (STOPPED).")
        return printed_plate(tmp_path)

    monkeypatch.setattr(guided_repeatability_panel, "print_target_plate", printing)
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text: (asked.append(text), answer[0])[1])
    panel.printer_link = lambda: None
    panel.print_btn.click()
    assert not asked and "printer connection" in panel.status.text()
    panel.printer_link = lambda: object()
    panel.print_btn.click()
    assert "NOT on the head" in asked[0] and "White filament" in asked[0] and not panel.active

    answer[0] = QMessageBox.Yes
    dock.set_state(dock.UNKNOWN)
    panel.print_btn.click()
    assert panel.physical and dock.state() == dock.IN_HOLDER                # it owns the printer, and the user confirmed
    qtbot.waitUntil(lambda: "40%" in panel.status.text())
    assert panel.stop.isVisible() and not panel.next_btn.isVisible() and window._other_tab_active
    go.set()
    qtbot.waitUntil(lambda: not panel.active, timeout=10000)
    assert calls == [(((-14.43, 38.86),), panel.filament.text(), tmp_path / "runs" / "repeatability" / "target_plates")]
    assert panel.step is Step.SHEET and panel.plate.text() == str(tmp_path / "targets.json")
    assert "printed" in panel.status.text()

    panel.pitch.setText("12.03, 11.98")
    panel.sheet_ok.setChecked(True)
    panel.next_btn.click()
    panel.next_btn.click()
    assert panel.step is Step.MOUNT and "as it was printed" in panel.placed_ok.text()
    plan = panel._plan()
    assert plan.target_medium == "3d" and plan.start_centred and plan.locates_sheet
    plan.validate(machine_settings.load())


def test_stopped_plate_print_leaves_no_targets(window, qtbot, monkeypatch):
    panel = window.guided_repeatability
    panel.medium.setCurrentIndex(panel.medium.findData("3d"))
    panel._show_step(Step.SHEET)

    def printing(settings, offsets, filament, link, folder, cancel, status):
        cancel.wait(10)
        raise optical_repeatability.PrintUnconfirmed("may still be running")

    monkeypatch.setattr(guided_repeatability_panel, "print_target_plate", printing)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    panel.printer_link = lambda: object()
    panel.print_btn.click()
    panel.stop.click()
    qtbot.waitUntil(lambda: not panel.active, timeout=10000)
    assert panel.plate.text() == "" and panel.print_unconfirmed and "may still be running" in panel.status.text()
    assert panel.step is Step.SHEET and not panel.next_btn.isEnabled()


def test_a_layout_belongs_to_its_target_type(window, sheet, tmp_path):
    panel = window.guided_repeatability
    panel._show_step(Step.SHEET)
    panel.plate.setText(str(sheet))
    panel.sheet_ok.setChecked(True)
    panel.medium.setCurrentIndex(panel.medium.findData("3d"))
    assert panel.plate.text() == "" and not panel.sheet_ok.isChecked()
    panel.plate.setText(str(sheet))
    assert "other target type" in panel.blocker()
    panel.plate.setText(str(printed_plate(tmp_path)))
    assert "Measure the distance" in panel.blocker()
