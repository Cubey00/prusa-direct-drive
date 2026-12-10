import csv
import json
from dataclasses import replace
from threading import Event

import pytest
import trimesh
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog

import machine_settings
from pathprogrammer.optical_repeatability import Mount, OpticalPlan, OpticalRun, print_targets
from pathprogrammer.optical_targets import export_plate, target_layout
from pathprogrammer.repeatability import MOVE, PrinterMotion, Step
from pathprogrammer.ui.repeatability_panel import RepeatabilityPanel
from prusalink import PrintStatus


@pytest.fixture
def plan():
    return OpticalPlan(True, "protocol", Mount((0, 0), 60), Mount((0, 40), 65), 95,
                       20, 0, 2, 1, 2, 2, 20, (12, 12), 10000, 1)


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_print_geometry_respects_common_reach(tmp_path, plan):
    settings = machine_settings.load()
    positions = target_layout(settings.work_area.usable, (plan.first.offset, plan.assembled.offset),
                              settings.printer.travel)
    output = tmp_path / "targets.3mf"
    export_plate(positions, output)
    scene = trimesh.load(output, force="scene")
    assert len(scene.geometry) == 9 and all(mesh.is_volume for mesh in scene.geometry.values())
    assert scene.bounds[0][2] == pytest.approx(0)
    assert scene.bounds[1][2] == pytest.approx(0.4)
    assert positions["P"][0] < positions["Q"][0]
    assert positions["P"][1] < positions["Q"][1]
    for xy in positions.values():
        for bounds, value, offset in zip(settings.printer.travel, xy, plan.assembled.offset):
            assert bounds[0] <= value + offset <= bounds[1]


def test_simulated_protocol_runs_from_the_tab(tmp_path, qtbot):
    panel = RepeatabilityPanel(tmp_path, lambda simulate: None)
    qtbot.addWidget(panel)
    panel.modes.setCurrentWidget(panel.optical)
    panel.show()
    optical = panel.optical
    optical.cycles.setValue(2)
    optical.remounts.setValue(1)
    optical.remount_cycles.setValue(2)
    optical.frames.setValue(2)
    qtbot.mouseClick(optical.start, Qt.LeftButton)
    qtbot.waitUntil(lambda: not panel.active, timeout=20000)
    assert "finished" in optical.status.text()
    path = optical.run_path
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["state"] == "complete"
    assert set(manifest["phases"]) == {"A", "B", "C", "D1"}
    assert manifest["remounts"][0]["valid"]
    assert manifest["comparisons"]["D1 minus C at P"]["mean_shift_um"][0] < -10
    assert (path / "results.png").stat().st_size > 0
    assert (path / "targets.3mf").is_file()
    arrivals = [row for row in read_rows(path / "measurements.csv") if row["purpose"] == "arrival"]
    assert [row["target"] for row in arrivals[:4]] == ["Q", "P", "Q", "P"]
    assert len(arrivals) == 16
    homes = read_rows(path / "motion.csv")
    assert [row["phase"] for row in homes].count("A") == 1
    assert [row["phase"] for row in homes].count("B") == 4
    assert all(row["action"] == "home_xy" for row in homes)
    assert panel.modes.isTabEnabled(0)


def test_paper_backlash_runs_from_the_tab(tmp_path, qtbot, monkeypatch):
    panel = RepeatabilityPanel(tmp_path, lambda simulate: None)
    qtbot.addWidget(panel)
    optical = panel.optical
    panel.modes.setCurrentWidget(optical)
    panel.show()
    optical.mode.setCurrentIndex(optical.mode.findData("backlash"))
    optical.medium.setCurrentIndex(optical.medium.findData("paper"))
    optical.cycles.setValue(3)
    optical.frames.setValue(2)
    pdf = tmp_path / "targets.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(pdf), "A4 PDF (*.pdf)"))
    qtbot.mouseClick(optical.save_paper, Qt.LeftButton)
    assert pdf.read_bytes().startswith(b"%PDF-")
    paper = json.loads((tmp_path / "targets_layout.json").read_text())
    assert paper["medium"] == "paper"
    assert optical.plate.text() == str(tmp_path / "targets_layout.json")
    for (low, high), bed_size in zip(paper["paper_bounds_mm"], machine_settings.load().printer.bed_size):
        assert 0 <= low < high <= bed_size

    qtbot.mouseClick(optical.start, Qt.LeftButton)
    qtbot.waitUntil(lambda: not panel.active, timeout=20000)
    path = optical.run_path
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["state"] == "complete"
    assert not (path / "targets.3mf").exists()
    assert len(read_rows(path / "motion.csv")) == 1
    measurements = read_rows(path / "measurements.csv")
    assert {row["target"] for row in measurements} == {"M"}
    assert [row["direction"] for row in measurements[:8]] == ["X+", "X-", "Y+", "Y-", "X-", "X+", "Y-", "Y+"]
    for axis, expected in (("X", 40), ("Y", 60)):
        result = manifest["backlash"][axis]
        assert result["valid_pairs"] == 3
        assert result["backlash_um"] == pytest.approx(expected, abs=8)
        assert f"{axis} backlash:" in optical.summary.toPlainText()


def test_backlash_approaches_same_point_and_discards_incomplete_pairs(plan, tmp_path, monkeypatch):
    plan = replace(plan, mode="backlash", cycles=3, approach_mm=5)
    settings = machine_settings.load()
    run = OpticalRun(plan, settings, tmp_path, Event(), lambda text: None, lambda text: None)
    moves = []
    monkeypatch.setattr(run, "_move_to", lambda mount, xy, *, clearance: moves.append((tuple(xy), clearance)))

    def sample(phase, mount, target, cycle, remount, pose, purpose, *, direction):
        assert target == "M"
        run._go(mount, target)
        if direction == "X-" and cycle == 1 or direction == "Y-" and cycle != 1:
            return None
        return {"X+": (2, 1000), "X-": (52, -1000), "Y+": (-1000, 5), "Y-": (1000, 30)}[direction]

    monkeypatch.setattr(run, "_sample", sample)
    run._backlash(None)
    x, y = run.positions["M"]
    centre = ((x, y), False)
    first_cycle = [((x - 5, y), True), centre, ((x + 5, y), True), centre,
                   ((x, y - 5), True), centre, ((x, y + 5), True), centre]
    assert moves[:8] == first_cycle
    assert moves[8:16] == first_cycle[2:4] + first_cycle[:2] + first_cycle[6:8] + first_cycle[4:6]
    assert moves[-1] == ((x, y), True)
    results = run.files.manifest["backlash"]
    assert results["X"] == dict(valid_pairs=2, expected_pairs=3, backlash_um=50,
                                signed_difference_um=-50, pair_sd_um=0)
    assert results["Y"] == dict(valid_pairs=1, expected_pairs=3)
    with pytest.raises(ValueError, match="approach exceeds camera travel"):
        replace(plan, approach_mm=100).validate(settings)


def test_speed_trials_share_reference_and_hold_homing(plan, tmp_path):
    plan = replace(plan, mode="baseline", trial_speeds=(10, 15, 20, 15))
    settings = machine_settings.load()
    plan.validate(settings)
    run = OpticalRun(plan, settings, tmp_path, Event(), lambda text: None, lambda text: None)
    path = run.run()
    rows = read_rows(path / "measurements.csv")
    references = [row for row in rows if row["purpose"] == "reference"]
    assert [(row["target"], row["speed_mm_s"]) for row in references] == [("P", "20"), ("Q", "20")]
    assert len(read_rows(path / "motion.csv")) == 1
    assert [float(row["speed_mm_s"]) for row in rows if row["purpose"] == "arrival"] == [
        speed for speed in plan.trial_speeds for _ in range(4)
    ]


def test_speed_changes_xy_feed_only(monkeypatch):
    import gantry_controls

    calls = []
    monkeypatch.setattr(gantry_controls, "move_absolute", lambda **kwargs: calls.append(kwargs))
    motion = PrinterMotion(Event(), xy_speed_mm_s=12.5)
    motion.execute(Step(MOVE, (20, 40, 60)), (20, 40, 60), 90)
    motion.xy_speed_mm_s = 25
    motion.execute(Step(MOVE, (100, 80, 60)), (100, 80, 60), 90)
    assert [call["XYfeed"] for call in calls if "x" in call] == [750, 1500]
    assert all("XYfeed" not in call for call in calls if "z" in call)


class FakePrinter:
    def __init__(self, *states):
        self.states = iter(states)
        self.stopped = []

    def upload(self, path, name, *, overwrite):
        assert not overwrite
        return "/usb/" + name

    def status(self):
        return next(self.states)

    def stop(self, job_id):
        self.stopped.append(job_id)


def test_print_monitor_verifies_job_identity():
    printer = FakePrinter(PrintStatus("PRINTING", 7, file="targets.gcode"),
                          PrintStatus("FINISHED", 7, file=None))
    assert print_targets(printer, "local.gcode", "targets.gcode", Event(), lambda message: None,
                         poll_s=0) == "targets.gcode"
    different = FakePrinter(PrintStatus("PRINTING", 8, file="other.gcode"))
    with pytest.raises(RuntimeError, match="no longer reporting"):
        print_targets(different, "local.gcode", "targets.gcode", Event(), lambda message: None, poll_s=0)
    assert different.stopped == []


def test_print_stop_cancels_only_its_tracked_job():
    cancel = Event()
    printer = FakePrinter(PrintStatus("PRINTING", 7, file="targets.gcode"),
                          PrintStatus("PRINTING", 7, file="targets.gcode"))
    with pytest.raises(InterruptedError):
        print_targets(printer, "local.gcode", "targets.gcode", cancel, lambda message: cancel.set(),
                      poll_s=0)
    assert printer.stopped == [7]
