import csv
import json
import time
from dataclasses import replace
from threading import Event

import cv2
import numpy as np
import pytest
import trimesh
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

import dock
import gantry_controls
import machine_settings
from focusfield.acquisition import CameraAdapter
from pathprogrammer import optical_repeatability
from pathprogrammer.optical_repeatability import (Mount, OpticalPlan, OpticalRun, PrintUnconfirmed,
                                                  print_targets)
from pathprogrammer.optical_targets import export_plate, target_layout
from pathprogrammer.repeatability import MOVE, PrinterMotion, Step
from pathprogrammer.ui import optical_repeatability_panel
from pathprogrammer.ui.main_window import MainWindow
from pathprogrammer.ui.repeatability_panel import RepeatabilityPanel
from pathprogrammer.ui.sensor_profiles import SensorProfiles, SweepDefaults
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
    optical.mode.setCurrentIndex(optical.mode.findData("protocol"))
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
    optical.centred.setChecked(False)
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
                          PrintStatus("PRINTING", 7, file="targets.gcode"),
                          PrintStatus("STOPPED"))
    with pytest.raises(InterruptedError, match="STOPPED"):
        print_targets(printer, "local.gcode", "targets.gcode", cancel, lambda message: cancel.set(),
                      poll_s=0)
    assert printer.stopped == [7]


def test_print_finish_without_identity_counts_only_after_our_job():
    def follow(*states):
        return print_targets(FakePrinter(*states), "local.gcode", "targets.gcode", Event(),
                             lambda message: None, poll_s=0)

    ours = PrintStatus("PRINTING", 7, file="targets.gcode")
    assert follow(PrintStatus("FINISHED"), ours, PrintStatus("BUSY"), PrintStatus("FINISHED")) == "targets.gcode"
    with pytest.raises(RuntimeError, match="no longer reporting"):
        follow(ours, PrintStatus("PRINTING", 8, file="other.gcode"))
    with pytest.raises(RuntimeError, match="no longer reporting"):
        follow(ours, PrintStatus("FINISHED", 8))
    with pytest.raises(RuntimeError, match="STOPPED"):
        follow(ours, PrintStatus("STOPPED"))


def test_stop_during_upload_waits_for_the_job_and_reports_what_it_could_not_confirm(monkeypatch):
    def stop(*states):
        cancel = Event()
        printer = FakePrinter(*states)
        upload = printer.upload
        printer.upload = lambda *args, **kwargs: (cancel.set(), upload(*args, **kwargs))[1]
        with pytest.raises(InterruptedError) as error:
            print_targets(printer, "local.gcode", "targets.gcode", cancel, lambda message: None, poll_s=0)
        return printer.stopped, error.value

    stopped, error = stop(PrintStatus("BUSY"), PrintStatus("PRINTING", 7, file="targets.gcode"),
                          PrintStatus("BUSY"), PrintStatus("STOPPED"))
    assert stopped == [7] and not isinstance(error, PrintUnconfirmed)
    stopped, error = stop(PrintStatus("PRINTING", 8, file="other.gcode"))
    assert stopped == [] and isinstance(error, PrintUnconfirmed) and "left alone" in str(error)
    monkeypatch.setattr(optical_repeatability, "STOP_CONFIRM_S", 0.02)
    stopped, error = stop(*[PrintStatus("BUSY")] * 1000000)
    assert stopped == [] and isinstance(error, PrintUnconfirmed)


def test_frame_counts_match_the_run(plan, tmp_path):
    full = replace(plan, cycles=20, remounts=3, remount_cycles=5, frames=3)
    counts = {mode: replace(full, mode=mode).frame_count() for mode in ("pilot", "baseline", "protocol", "backlash")}
    assert counts == dict(pilot=41, baseline=131, protocol=487, backlash=245)
    for changes in (dict(mode="pilot"), dict(mode="baseline", trial_speeds=(10, 20)), dict(mode="protocol"),
                    dict(mode="backlash", approach_mm=5)):
        small = replace(plan, **changes)
        path = OpticalRun(small, machine_settings.load(), tmp_path, Event(), lambda text: None,
                          lambda text: None).run()
        assert len(read_rows(path / "frames.csv")) == small.frame_count()
        assert json.loads((path / "session.json").read_text())["measurement_quality"]["status"] == "complete"


@pytest.mark.parametrize("mode", ("pilot", "backlash"))
def test_failed_detections_are_not_a_successful_measurement(plan, tmp_path, monkeypatch, mode):
    messages = []
    run = OpticalRun(replace(plan, mode=mode, approach_mm=5), machine_settings.load(), tmp_path, Event(),
                     messages.append, lambda text: None)
    capture = run._capture
    monkeypatch.setattr(run, "_capture", lambda *args, **kwargs: (
        capture(*args, **kwargs) if args[5] != "arrival" else (capture(*args, **kwargs), [])[1]))
    path = run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["state"] == "complete"
    assert manifest["measurement_quality"]["status"] == "none"
    assert len(manifest["measurement_quality"]["missing"]) == 2
    assert "NO USABLE MEASUREMENTS" in (path / "report.md").read_text()
    assert any("3 of 3 readings so far had no usable target" in message for message in messages)


def test_stopped_series_keeps_its_partial_results(plan, tmp_path):
    cancel = Event()
    run = OpticalRun(replace(plan, mode="pilot"), machine_settings.load(), tmp_path, cancel,
                     lambda text: cancel.set() if "cycle 3" in text else None, lambda text: None)
    with pytest.raises(InterruptedError):
        run.run()
    manifest = json.loads((run.files.path / "session.json").read_text())
    assert manifest["state"] == "stopped"
    assert manifest["phases"]["Pilot"]["Q"]["valid"] == 2
    assert manifest["measurement_quality"]["status"] == "partial"


class FakeGantry:
    """Records the G-code level calls of PrinterMotion and reports the commanded position."""

    def __init__(self, monkeypatch):
        self.calls, self.at = [], [100.0, 100.0, 90.0]
        self.offset = 0.0
        self.opens = 0

        def connect():
            self.opens += 1

        def move(x=None, y=None, z=None, **kwargs):
            self.calls.append(("move", x, y, z))
            self.at = [old if new is None else new for old, new in zip(self.at, (x, y, z))]

        def home(**kwargs):
            self.calls.append(("home", *self.at, kwargs.get("sensor_ok", False)))
            self.at[:2] = [200.0, -19.0]

        for name, value in dict(connect=connect, disconnect=lambda *a, **k: None, motionstop=lambda: None,
                                send_gcode=lambda *a, **k: "ok", move_absolute=move, home_xy=home,
                                _quickstop=lambda: None,
                                read_position=lambda **k: (self.at[0] + self.offset, *self.at[1:])).items():
            monkeypatch.setattr(gantry_controls, name, value)


def draw_sheet(lens, seen_from, target, camera_turn=0.0):
    """Photo with the camera axis `seen_from` (sheet X, Y mm) the target, turned on the head."""
    gray = np.full(lens.image_size_px[::-1], 227, np.uint8)
    turn = cv2.Rodrigues(np.array([0, 0, np.radians(camera_turn)]))[0] @ cv2.Rodrigues(np.array([0.055, -0.04, 0.03]))[0]
    rotation = cv2.Rodrigues(turn)[0]
    # the plane point under the optical axis must be seen_from (the sheet's +Y is the image plane's -Y)
    point = np.array([seen_from[0], -seen_from[1], 0.0])
    translation = np.array([0, 0, 20.0]) - turn @ point
    shapes = [optical_repeatability.CROSS]
    if target == "M":
        shapes += [centre + np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * size / 2 for centre, size in
                   zip(optical_repeatability.marker_centres((12, 12)), optical_repeatability.MARKER_SIZES)]
    for shape in shapes:
        pixels, _ = cv2.projectPoints(np.column_stack((shape, np.zeros(len(shape)))), rotation, translation,
                                      np.asarray(lens.camera_matrix), None)
        cv2.fillPoly(gray, [np.rint(pixels[:, 0] * 16).astype(np.int32)], 35, cv2.LINE_AA, shift=4)
    return gray


def test_blurred_paper_squares_still_give_a_centre_pose():
    lens = optical_repeatability._simulated_lens()
    # Rounded corners can give a small square nine vertices on the first contour pass.
    gray = cv2.GaussianBlur(draw_sheet(lens, (0, 0), "M", camera_turn=90), (0, 0), 4)
    _, markers = optical_repeatability.detect_target(gray, lens, markers=True, dark=True)
    pose = optical_repeatability.target_pose(markers, (12, 12), lens)
    assert pose.camera_center_axial_distance_mm == pytest.approx(20, abs=0.2)


@pytest.fixture
def printer_run(plan, tmp_path, monkeypatch):
    """A paper Pilot on the physical branch: fake gantry and PrusaLink, the real CameraAdapter on a
    camera that, like the macOS backend, starts its frame IDs over at every restart."""
    gantry = FakeGantry(monkeypatch)
    settings = machine_settings.load()
    sheet = tmp_path / "sheet_layout.json"
    optical_repeatability.atomic_json(sheet, optical_repeatability.make_layout(settings, ((0, 0),), "paper"))
    lens = optical_repeatability._simulated_lens()
    monkeypatch.setattr(optical_repeatability.LensCalibration, "load", staticmethod(lambda path: lens))
    plan = replace(plan, simulate=False, mode="pilot", target_medium="paper", existing_plate=str(sheet),
                   lens="lens.json")
    targets = optical_repeatability.make_layout(settings, ((0, 0),), "paper")["targets"]

    class Camera:
        RESTART_RESETS_FRAME_IDS = True
        frame_id = 0

        def restart_acquisition(self):
            self.frame_id = 0

        def snap(self):
            self.frame_id += 1
            offset = (run.plan.assembled if run.mounted else run.plan.first).offset
            at = np.array(gantry.at[:2]) - offset
            if run.sheet is not None:       # where the camera looks, seen from the sheet
                angle, camera, place = run.sheet
                back = cv2.getRotationMatrix2D((0, 0), angle, 1)[:, :2]      # machine -> sheet axes
                middle = np.array(run.targets["M"])
                at = middle + back @ (np.array(gantry.at[:2]) - camera - place - middle)
            target = min(run.targets, key=lambda name: np.linalg.norm(np.subtract(run.targets[name], at)))
            gray = draw_sheet(run.lens, at - run.targets[target], target, run.camera_turn - (run.sheet[0] if run.sheet else 0))
            if run.plan.target_medium == "3d":      # white crosses on a black plate
                gray = 255 - gray
            gray = np.clip(gray * run.brightness * run.exposures[-1] / 10000, 0, 255).astype(np.uint8)
            return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)

        def set_exposure(self, exposure_us):
            run.exposures.append(exposure_us)

        def capture_info(self, pixel_format):
            return optical_repeatability.capture_metadata(
                pixel_format, lens.camera_serial, run.exposures[-1], 1, device_frame_id=self.frame_id,
                scc_host_received_monotonic_ns=time.monotonic_ns())

        def close(self):
            pass

    monkeypatch.setattr(CameraAdapter, "open", lambda adapter: setattr(adapter, "camera", Camera()))
    link = FakePrinter(*[PrintStatus("IDLE")] * 5)
    run = OpticalRun(plan, settings, tmp_path / "runs", Event(), lambda text: None,
                     lambda text, **kwargs: (12.0, 12.0), link=link)
    run.gantry = gantry
    run.exposures, run.brightness, run.targets = [10000.0], 1.0, targets
    run.sheet, run.camera_turn = None, 0.0      # sheet: (rotation deg, real camera offset, taped how far off)
    return run


def test_physical_pilot_with_fake_hardware(printer_run):
    path = printer_run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["measurement_quality"] == dict(status="complete", valid=10, expected=10, missing={})
    frames = read_rows(path / "frames.csv")
    assert len(frames) == printer_run.plan.frame_count()
    assert all(row["reported_x_mm"] == row["machine_x_mm"] for row in frames)
    assert printer_run.gantry.opens == 1 and gantry_controls.link_kept_open()
    assert printer_run.gantry.at[0] == printer_run.settings.dock.park[0]     # clear of the holder at the end


class CaptureTimeoutError(RuntimeError):
    """Named as scientific_camera's."""


@pytest.mark.parametrize("restarts_needed", (1, 2))
def test_a_stalled_camera_is_restarted_and_the_run_goes_on(printer_run, monkeypatch, restarts_needed):
    monkeypatch.setattr(optical_repeatability, "CAMERA_STALL_WAITS_S", (0, 0, 0))
    opened, stall = CameraAdapter.open, dict(at=30, left=restarts_needed)

    def open_(adapter):
        opened(adapter)
        camera = adapter.camera
        snap = camera.snap

        def stalling():
            stall["at"] -= 1
            if stall["at"] <= 0 and stall["left"]:
                stall["left"] -= 1
                raise CaptureTimeoutError("no complete camera frame within 5 s")
            return snap()

        camera.snap = stalling

    monkeypatch.setattr(CameraAdapter, "open", open_)
    path = printer_run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["measurement_quality"]["status"] == "complete"
    assert [stall["attempt"] for stall in manifest["camera_stalls"]] == list(range(1, restarts_needed + 1))
    assert len(read_rows(path / "frames.csv")) == printer_run.plan.frame_count()
    assert "stopped sending photos" in (path / "report.md").read_text()


def test_a_camera_that_stays_silent_still_fails_the_run(printer_run, monkeypatch):
    monkeypatch.setattr(optical_repeatability, "CAMERA_STALL_WAITS_S", (0, 0, 0))
    opened = CameraAdapter.open

    def snap():
        raise CaptureTimeoutError("no complete camera frame within 5 s")

    def open_(adapter):
        opened(adapter)
        adapter.camera.snap = snap

    monkeypatch.setattr(CameraAdapter, "open", open_)
    with pytest.raises(CaptureTimeoutError, match="no complete camera frame"):
        printer_run.run()
    assert "Why it ended: no complete" in "\n".join(optical_repeatability.setup_notes(printer_run.files))


@pytest.mark.parametrize("state", (dock.UNKNOWN, dock.ON_HEAD))
def test_refused_sensor_state_moves_and_prints_nothing(printer_run, state, monkeypatch):
    dock.set_state(state)
    with pytest.raises(RuntimeError, match="homing is refused"):
        printer_run.run()
    assert printer_run.gantry.calls == []
    # changed while the operator was at the setup question
    dock.set_state(dock.IN_HOLDER)
    printer_run.checkpoint = lambda text, **kwargs: (dock.set_state(state), (12.0, 12.0))[1]
    with pytest.raises(RuntimeError, match="homing is refused"):
        printer_run.run()
    assert printer_run.gantry.calls == []


def test_refused_sensor_state_does_not_upload_a_plate(printer_run, monkeypatch):
    dock.set_state(dock.UNKNOWN)
    printer_run.plan = replace(printer_run.plan, target_medium="3d", existing_plate="", filament="white")
    monkeypatch.setattr(optical_repeatability, "_slice_targets", lambda *args: pytest.fail("sliced"))
    printer_run.link.upload = lambda *args, **kwargs: pytest.fail("uploaded")
    with pytest.raises(RuntimeError, match="homing is refused"):
        printer_run.run()


def test_position_mismatch_stops_the_run(printer_run):
    printer_run.gantry.offset = 0.5
    with pytest.raises(RuntimeError, match="printer reports"):
        printer_run.run()


def test_later_homing_first_drives_right_of_the_sensor_holder(monkeypatch):
    from pathprogrammer.repeatability import HOME

    gantry = FakeGantry(monkeypatch)
    settings = machine_settings.load()
    motion = PrinterMotion(Event(), dock=settings.dock)
    motion.execute(Step(HOME), None, 90)
    motion.execute(Step(MOVE, (10, 36, 60)), (10, 36, 60), 90)
    motion.execute(Step(HOME), None, 90)
    homes = [call for call in gantry.calls if call[0] == "home"]
    assert homes[-1][1] > settings.dock.keepout_x[1]
    assert homes[-1][3] == 90
    back, along = gantry.calls[-4:-2]
    assert gantry.calls[-1] == back         # away from the door again before moving along it
    assert back == ("move", None, settings.dock.lineup_y, None)
    assert along == ("move", settings.dock.park[0], None, None)


@pytest.fixture
def protocol_run(printer_run):
    """The printer_run as a small A–D; `asked` collects (checkpoint text, sensor state meanwhile)."""
    run = printer_run
    run.plan = replace(run.plan, mode="protocol", assembled=Mount((0, 40), 65))
    run.plan.validate(run.settings)
    run.files.planned_frames = run.plan.frame_count()
    run.link = FakePrinter(*[PrintStatus("IDLE")] * 2, PrintStatus("BUSY"), *[PrintStatus("IDLE")] * 5)
    run.asked = []

    def checkpoint(text, **kwargs):
        run.asked.append((text, dock.state(), list(run.gantry.at)))
        return 12.0, 12.0

    run.checkpoint = checkpoint
    return run


def test_physical_protocol_homes_with_the_assembly_mounted(protocol_run):
    run = protocol_run
    path = run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["measurement_quality"]["status"] == "complete"
    assert set(manifest["phases"]) == {"A", "B", "C", "D1"}
    cfg = run.settings.dock
    homes = [call for call in run.gantry.calls if call[0] == "home"]
    assert len(homes) == 1 + 4 + 1 + 4 + 1 + 4
    assert [call[4] for call in homes] == [False] * 5 + [True] * 10
    assert all(call[1] > cfg.keepout_x[1] for call in homes[1:])     # the first: confirmed at Start
    assert all(call[3] >= cfg.pickup[2] for call in homes[5:])
    # hands on the head: homing stays refused until confirmed, bed down, head right of the holder
    assert [state for _, state, _ in run.asked] == [dock.IN_HOLDER, dock.UNKNOWN, dock.UNKNOWN]
    for _, _, (x, y, z) in run.asked[1:]:
        assert x == cfg.park[0] and y >= cfg.lineup_y and z >= cfg.pickup[2]
    assert dock.state() == dock.ON_HEAD
    # mounted, no move passes in front of the holder: after each homing straight back first
    calls = run.gantry.calls
    for index, call in enumerate(calls):
        if call[0] == "home":
            assert calls[index + 1] == ("move", None, cfg.lineup_y, None)
    mounted = calls[calls.index(homes[5]) + 1:]
    assert all(call[2] is None or call[2] >= cfg.lineup_y for call in mounted if call[0] == "move")


def test_stop_while_mounting_leaves_the_sensor_place_unknown(protocol_run):
    run = protocol_run
    ask = run.checkpoint

    def checkpoint(text, **kwargs):
        if text.startswith("C"):
            run.cancel.set()
            raise InterruptedError("Stopped at setup checkpoint")
        return ask(text, **kwargs)

    run.checkpoint = checkpoint
    with pytest.raises(InterruptedError):
        run.run()
    assert dock.state() == dock.UNKNOWN
    assert not any(call[0] == "home" and call[4] for call in run.gantry.calls)


@pytest.mark.parametrize("axis, value, message", ((2, 0.0, "lost Z"), (0, 20.0, "not right of the sensor holder")))
def test_mounted_homing_refuses_a_lost_or_moved_head(protocol_run, axis, value, message):
    run = protocol_run
    ask = run.checkpoint

    def checkpoint(text, **kwargs):
        if text.startswith("C"):
            run.gantry.at[axis] = value
        return ask(text, **kwargs)

    run.checkpoint = checkpoint
    with pytest.raises((RuntimeError, gantry_controls.PrinterError), match=message):
        run.run()
    assert not any(call[0] == "home" and call[4] for call in run.gantry.calls)


def test_mounted_geometry_is_checked_before_the_run(protocol_run):
    plan, settings = protocol_run.plan, protocol_run.settings
    with pytest.raises(ValueError, match="sensor holder"):
        replace(plan, assembled=Mount((0, 0), 65)).validate(settings)
    with pytest.raises(ValueError, match="sensor housing"):
        replace(plan, assembled=Mount((0, 40), 40)).validate(settings)


def test_first_photo_checks_space_for_the_whole_run(plan, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(optical_repeatability, "storage_preflight",
                        lambda folder, frames, size: asked.append(frames))
    plan = replace(plan, mode="pilot")
    OpticalRun(plan, machine_settings.load(), tmp_path, Event(), lambda text: None, lambda text: None).run()
    assert asked[0] == plan.frame_count() and set(asked[1:]) == {1}


@pytest.fixture
def window(qtbot, tmp_path):
    w = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    w.settings.setValue("runs_folder", str(tmp_path / "first"))
    qtbot.addWidget(w)
    w.centralWidget().setCurrentWidget(w.repeatability)
    yield w
    if w.repeatability.active:
        w.repeatability.stop_run()
        qtbot.waitUntil(lambda: not w.repeatability.active, timeout=10000)
    w.server.close()


def pilot(window):
    optical = window.repeatability.optical
    optical.mode.setCurrentIndex(optical.mode.findData("pilot"))
    optical.frames.setValue(1)
    return optical


def test_runs_folder_and_free_space_are_taken_at_start(window, qtbot, tmp_path, monkeypatch):
    optical = pilot(window)
    window.settings.setValue("runs_folder", str(tmp_path / "second"))
    usage = optical_repeatability.storage_preflight.__globals__["shutil"].disk_usage
    with monkeypatch.context() as patch:
        patch.setattr("shutil.disk_usage", lambda path: usage(path)._replace(free=1000))
        optical.start.click()
        assert not optical.active and "Insufficient storage" in optical.status.text()
    optical.start.click()
    qtbot.waitUntil(lambda: not optical.active, timeout=20000)
    assert optical.run_path.is_relative_to(tmp_path / "second")
    assert "10/10 readings valid" in optical.status.text()
    assert optical.preview.pixmap().width() == optical_repeatability.PREVIEW_WIDTH
    assert not (tmp_path / "first").exists()


def test_workflows_exclude_each_other_in_both_orders(window, monkeypatch):
    optical = pilot(window)
    window._seq = {"stage": "settle", "print": True, "plate": "plate", "start": time.time()}
    optical.start.click()
    assert not optical.active and "Print and measure is under way" in optical.status.text()
    assert "Finish the current" in window.focusfield_task_blocker(None)

    # the pickup callback of a sequence resumes while a repeatability test owns the printer
    launched = []
    with monkeypatch.context() as patch:
        patch.setattr(type(optical), "active", property(lambda self: True))
        patch.setattr(window.server, "launch", launched.append)
        window._seq_pickup()
        assert window._seq is None and window._measuring is None and launched == []
        assert "printer is busy" in window._seq_problem()
        assert not window.home_xy_now(ask=False)
        window.start_auto_calibration()
        assert not window.autocal.active

    monkeypatch.setattr(window.autocal, "active", True)
    assert "automatic calibration" in window._prepare_repeatability(True)


@pytest.mark.parametrize("mode", ("pilot", "baseline", "backlash"))
def test_single_mount_modes_need_no_second_mount(window, mode, monkeypatch):
    optical = window.repeatability.optical
    optical.mode.setCurrentIndex(optical.mode.findData(mode))
    assert not optical.assembled_offset.isEnabled() and not optical.assembled_z.isEnabled()
    optical.simulate.setChecked(False)
    optical.lens.setText("lens.json")
    optical.first_offset.setText("0, 0")
    optical.first_z.setText("60")
    optical.clearance.setText("90")
    lens = optical_repeatability._simulated_lens()
    monkeypatch.setattr(optical_repeatability.LensCalibration, "load", staticmethod(lambda path: lens))
    optical._plan().validate(machine_settings.load())


def test_start_question_resolves_the_sensor_place(window, monkeypatch):
    optical = pilot(window)
    optical.simulate.setChecked(False)
    for field, text in ((optical.lens, "lens.json"), (optical.first_offset, "0, 0"), (optical.first_z, "60"),
                        (optical.clearance, "90")):
        field.setText(text)
    lens = optical_repeatability._simulated_lens()
    monkeypatch.setattr(optical_repeatability.LensCalibration, "load", staticmethod(lambda path: lens))
    optical.printer_link = lambda: FakePrinter()
    optical.prepare_run = lambda simulate: "held back by the test"
    questions = []
    answer = [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question",
                        lambda parent, title, text: (questions.append(text), answer[0])[1])
    dock.set_state(dock.UNKNOWN)
    optical.start.click()
    assert "does not know where it is" in questions[0] and "GB needed" in questions[0]
    assert dock.state() == dock.UNKNOWN
    answer[0] = QMessageBox.Yes
    optical.start.click()
    assert dock.state() == dock.IN_HOLDER
    assert optical.status.text() == "held back by the test"


def test_automatic_exposure_is_set_once_and_kept(printer_run):
    """Twice too bright at the start: the exposure comes down at M before anything is measured."""
    printer_run.plan = replace(printer_run.plan, auto_light=True)
    printer_run.brightness = 2.0
    path = printer_run.run()
    manifest = json.loads((path / "session.json").read_text())
    light, = manifest["light"]
    assert light["ok"] and light["phase"] == "Pilot" and light["exposure_us"] < 6000
    frames = read_rows(path / "frames.csv")
    assert len(frames) == printer_run.plan.frame_count()        # the adjusting photos are not measurements
    assert {json.loads(row["camera_metadata"])["exposure_us"] for row in frames} == {light["exposure_us"]}
    assert "Light in Pilot: Exposure" in (path / "report.md").read_text()


def test_automatic_exposure_is_set_again_only_for_the_sensor_assembly(protocol_run):
    protocol_run.plan = replace(protocol_run.plan, auto_light=True)
    path = protocol_run.run()
    assert [light["phase"] for light in json.loads((path / "session.json").read_text())["light"]] == ["A", "C"]


def test_saved_sheet_still_fits_a_corrected_camera_offset(plan, tmp_path):
    settings = machine_settings.load()
    sheet = optical_repeatability.save_paper_targets(tmp_path / "sheet.pdf", settings, ((-14, 39),))
    for offset in ((-18.5, 35), (-9.5, 43), (-14, 39)):
        replace(plan, mode="pilot", first=Mount(offset, 50), target_medium="paper",
                existing_plate=str(sheet)).validate(settings)
    with pytest.raises(ValueError, match="Save and print a new target sheet"):
        replace(plan, mode="pilot", first=Mount((-60, 39), 50), target_medium="paper",
                existing_plate=str(sheet)).validate(settings)


@pytest.fixture
def optical(qtbot, tmp_path, monkeypatch, verified_optical_fixture):
    """The Camera XY tab with a measured Focus-Field fixture and an empty profile library."""
    lens = tmp_path / "lens.json"
    lens.write_text("{}")
    real = machine_settings.load()
    settings = replace(real, focusfield=replace(verified_optical_fixture, lens_calibration_record=str(lens)),
                       sensor=replace(real.sensor, offset_x=14.43, offset_y=-38.86, measured=True))
    monkeypatch.setattr(machine_settings, "load", lambda *args: settings)

    def make():
        profiles = SensorProfiles(tmp_path / "machine.toml", directory=tmp_path / "library")
        panel = optical_repeatability_panel.OpticalRepeatabilityPanel(
            tmp_path, lambda simulate: None, lambda: None, profiles=profiles,
            settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
        qtbot.addWidget(panel)
        return panel

    panel = make()
    panel.fixture, panel.lens_file, panel.reopen = settings.focusfield, str(lens), make
    return panel


def test_known_values_are_filled_in_and_typed_values_stay(optical):
    fixture = optical.fixture
    assert optical.first_offset.text() == optical.assembled_offset.text() == "-14.43, 38.86"
    assert "estimate" in optical.source_note.text()
    assert optical.lens.text() == optical.lens_file
    z = float(optical.first_z.text())
    assert fixture.safe_z_min_mm <= z <= fixture.safe_z_max_mm == float(optical.clearance.text())
    assert optical.working_distance.value() == pytest.approx(fixture.reference_wd_mm + z - fixture.reference_z_mm)
    optical.first_offset.setText("-13, 37")
    optical.show()                                  # fills in again what may be newly measured
    assert optical.first_offset.text() == "-13, 37"


def test_unknown_values_stay_empty(qtbot, tmp_path, unmeasured_settings):
    panel = optical_repeatability_panel.OpticalRepeatabilityPanel(tmp_path, lambda simulate: None, lambda: None)
    qtbot.addWidget(panel)
    assert panel.first_z.text() == panel.clearance.text() == ""
    assert "not known" in panel.source_note.text()
    panel.simulate.setChecked(False)
    panel.first_offset.setText("0, 0")
    with pytest.raises(ValueError, match="height for photos"):
        panel._plan()


def test_profile_keeps_the_camera_values(optical, monkeypatch):
    optical.first_offset.setText("-13.5, 37.2")
    optical.assembled_z.setText("")
    optical.auto_light.setChecked(False)
    optical.exposure.setValue(4200)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Side camera", True))
    optical.save_profile.click()
    assert optical.profile_picker.currentText() == "Side camera"

    reopened = optical.reopen()
    assert reopened.first_offset.text() == "-13.5, 37.2" and reopened.exposure.value() == 4200
    assert not reopened.auto_light.isChecked() and "Side camera" in reopened.source_note.text()
    assert reopened._plan().profile == "Side camera"
    # a Focus-Field tab that updates the same profile must not drop them
    library = reopened.profiles
    library.save("Side camera", library.active.fixture, SweepDefaults(20, .1, .5, False, 19.5, 20.5), 273, update=True)
    assert library.active.camera_xy.first_offset == (-13.5, 37.2)
    # back to the machine settings: the estimate returns
    reopened.profile_picker.setCurrentIndex(0)
    reopened.profile_picker.activated.emit(0)
    assert library.active is None and reopened.first_offset.text() == "-14.43, 38.86"


def test_offset_is_worked_out_from_the_printer_position(optical, tmp_path, monkeypatch):
    sheet = optical_repeatability.save_paper_targets(tmp_path / "s.pdf", machine_settings.load(), ((-14.43, 38.86),))
    optical.plate.setText(str(sheet))
    x, y = json.loads(sheet.read_text())["targets"]["M"]
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: (f"{x - 13.2}, {y + 38}", True))
    optical.find_offset.click()
    assert optical.first_offset.text() == "-13.20, 38.00"


def test_sheet_and_its_measured_square_distance_are_remembered(optical, tmp_path):
    optical.medium.setCurrentIndex(optical.medium.findData("paper"))
    sheet = tmp_path / "sheet_layout.json"
    sheet.write_text("{}")
    optical.plate.setText(str(sheet))
    optical.pitch.setText("11.95, 12.02")
    reopened = optical.reopen()
    assert reopened.medium.currentData() == "paper" and reopened.plate.text() == str(sheet)
    assert reopened._plan().pitch == (11.95, 12.02)
    reopened.plate.setText(str(tmp_path / "other.json"))
    assert reopened.pitch.text() == "" and reopened._plan().pitch == (12, 12)


def test_only_fields_of_the_chosen_run_are_shown(optical):
    optical.show()
    optical.advanced.set_expanded(True)
    visible = lambda: {name for name in ("approach", "trial_speeds", "assembled_offset", "remounts", "cycles", "exposure")
                       if getattr(optical, name).isVisible()}
    assert visible() == set()
    optical.auto_light.setChecked(False)
    for mode, fields in (("backlash", {"approach", "cycles"}), ("baseline", {"trial_speeds", "cycles"}),
                         ("protocol", {"assembled_offset", "remounts", "cycles"})):
        optical.mode.setCurrentIndex(optical.mode.findData(mode))
        assert visible() == fields | {"exposure"}
    optical.advanced.set_expanded(False)
    assert not optical.speed.isVisible()


@pytest.fixture
def centred_run(printer_run, tmp_path):
    """The operator taped a centred sheet 4/-3 mm off and put the camera (offset -14, 39) above M."""
    run, settings = printer_run, printer_run.settings
    sheet = optical_repeatability.save_paper_targets(tmp_path / "centred.pdf", settings, ((-14.43, 38.86),), centred=True)
    run.plan = replace(run.plan, existing_plate=str(sheet), start_centred=True, first=Mount((0, 0), 60))
    run.plan.validate(settings)
    run.layout = run.plan.layout(settings)
    run.targets.clear()
    run.targets.update(run.layout["targets"])
    run.positions = run.layout["targets"]
    run.lens = replace(run.lens, camera_matrix=((300, 0, 320), (0, 300, 240), (0, 0, 1)))     # room for a turned camera
    run.sheet = 0.0, np.array([-14, 39]), np.array([4, -3])
    run.gantry.at[:] = [125 + 4 - 14, 110 - 3 + 39, 47.0]
    return run


def test_centred_sheet_lies_in_the_middle_of_the_bed_within_reach(tmp_path):
    settings = machine_settings.load()
    layout = optical_repeatability.centred_paper_layout(settings, ((-14.43, 38.86),))
    assert layout["targets"]["M"] == tuple(size / 2 for size in settings.printer.bed_size)
    for x, y in layout["targets"].values():
        for value, offset, (low, high) in zip((x, y), (-14.43, 38.86), settings.printer.travel):
            assert low + 4 <= value + offset - 10 and value + offset + 10 <= high - 4
    for (low, high), size, limit in zip(layout["paper_bounds_mm"], settings.printer.bed_size, (297, 210)):
        assert 0 <= low < high <= size and high - low < limit


def test_centred_start_measures_from_where_the_camera_stands(centred_run):
    run = centred_run
    path = run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["measurement_quality"]["status"] == "complete"
    assert manifest["centred_start"]["offset_mm"] == [-10, 36]          # camera offset + sheet misplacement
    assert manifest["plan"]["first"]["offset"] == pytest.approx([-10, 36], abs=0.05)
    # the head stood in front of the holder: bed down, right of the holder, and only then homing
    dock_cfg = run.settings.dock
    first_home = next(i for i, call in enumerate(run.gantry.calls) if call[0] == "home")
    assert run.gantry.calls[0] == ("move", None, None, run.plan.clearance_z)
    assert run.gantry.calls[first_home][1] == dock_cfg.park[0] > dock_cfg.keepout_x[1]
    centre = [row for row in read_rows(path / "frames.csv") if row["target"] == "M"]
    assert {(float(row["machine_x_mm"]), float(row["machine_y_mm"])) for row in centre} == {
        (115, 146), (123, 146), (115, 154)}                 # the last two: how the sheet is turned


@pytest.mark.parametrize("at", ([0, 0, 0], [20, 146, 47], [125, 215, 47]))
def test_centred_start_refuses_a_lost_or_far_off_position(centred_run, at):
    centred_run.gantry.at[:] = at
    with pytest.raises(ValueError, match="cannot start from here"):
        centred_run.run()
    assert centred_run.gantry.calls == []


def test_first_connection_refuses_a_height_the_lens_cannot_be_at(printer_run):
    printer_run.gantry.at[2] = 0.0              # the sheet and X/Y look fine, but the printer restarted
    with pytest.raises(ValueError, match="restarted"):
        printer_run.run()
    assert printer_run.gantry.calls == []


def test_printer_busy_from_jogging_over_the_open_link_is_waited_for(printer_run):
    printer_run.link = FakePrinter(PrintStatus("BUSY"), PrintStatus("IDLE"))
    with pytest.raises(RuntimeError, match="idle"):
        printer_run._idle_printer()             # BUSY without a link of ours: someone else's work
    printer_run.link = FakePrinter(PrintStatus("BUSY"), PrintStatus("IDLE"))
    gantry_controls.keep_link_open()
    assert printer_run._idle_printer().can_start


def test_centred_start_from_the_tab(optical, tmp_path, qtbot, monkeypatch):
    optical.medium.setCurrentIndex(optical.medium.findData("paper"))
    optical.show()
    assert optical.centred_note.isVisible() and not optical.first_offset.isVisible()
    assert "estimate" not in optical.source_note.text()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "c.pdf"), ""))
    optical.save_paper.click()
    assert json.loads((tmp_path / "c_layout.json").read_text())["placement"] == "centred"
    optical.frames.setValue(1)
    optical.start.click()
    qtbot.waitUntil(lambda: not optical.active, timeout=20000)
    assert "10/10 readings valid" in optical.status.text()
    # on the printer: the question asks for the camera above the cross, not for the head at the right
    optical.simulate.setChecked(False)
    lens = optical_repeatability._simulated_lens()
    monkeypatch.setattr(optical_repeatability.LensCalibration, "load", staticmethod(lambda path: lens))
    optical.printer_link = lambda: FakePrinter()
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text: (asked.append(text), QMessageBox.No)[1])
    optical.start.click()
    assert "above the centre cross NOW" in asked[0] and "X > " not in asked[0]
    optical.centred.setChecked(False)
    assert optical.first_offset.isVisible()


@pytest.mark.parametrize("camera_turn", (0, 90, -137))
@pytest.mark.parametrize("angle", (-4, 3, 180))
def test_turned_sheet_is_followed_whatever_the_camera_orientation(centred_run, angle, camera_turn):
    """The camera starts 2/-1.5 mm beside M on a turned sheet; every corner still ends mid-image."""
    run = centred_run
    run.sheet, run.camera_turn = (angle, *run.sheet[1:]), camera_turn
    run.gantry.at[0] += 2
    run.gantry.at[1] -= 1.5
    path = run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["measurement_quality"]["status"] == "complete"
    turned = manifest["sheet"]["rotation_deg"] - angle
    assert (turned + 180) % 360 - 180 == pytest.approx(0, abs=0.3)
    for row in read_rows(path / "measurements.csv"):
        assert abs(float(row["xy_x_mm"])) < 0.6 and abs(float(row["xy_y_mm"])) < 0.6
    assert "The target sheet or plate was turned" in (path / "report.md").read_text()
    assert len(read_rows(path / "frames.csv")) == run.plan.frame_count()


def test_results_on_a_turned_sheet_are_along_the_printer_axes(centred_run):
    """0.5 mm of play in X only, on a sheet turned 10 degrees: nothing of it may show up in Y."""
    run = centred_run
    run.sheet = (10, *run.sheet[1:])
    run.plan = replace(run.plan, mode="backlash", cycles=2)
    run.files.planned_frames = run.plan.frame_count()
    capture = run._capture

    def with_play(*args, direction="", **kwargs):
        run.sheet = (10, np.array([-14 - (0.5 if direction == "X+" else 0), 39]), run.sheet[2])
        return capture(*args, direction=direction, **kwargs)

    run._capture = with_play
    path = run.run()
    result = json.loads((path / "session.json").read_text())["backlash"]
    assert result["X"]["signed_difference_um"] == pytest.approx(500, abs=20)
    assert result["Y"]["backlash_um"] < 20
    x_rows = [row for row in read_rows(path / "measurements.csv") if row["direction"] in ("X+", "X-")]
    y = {row["direction"]: float(row["xy_y_mm"]) for row in x_rows}
    assert y["X+"] - y["X-"] == pytest.approx(0, abs=0.02)      # 0.087 along the sheet's own axes


def test_a_sheet_turned_out_of_reach_stops_before_the_corners(centred_run):
    run = centred_run
    run.sheet = (30, *run.sheet[1:])
    with pytest.raises(ValueError, match=r"turned \+(29|30)\..*Tape it straighter"):
        run.run()
    assert {row["target"] for row in read_rows(run.files.path / "frames.csv")} == {"M"}


def test_wrong_square_distance_is_noticed(centred_run):
    centred_run.checkpoint = lambda text, **kwargs: (16.0, 16.0)
    with pytest.raises(ValueError, match="distance between the small squares"):
        centred_run.run()


def test_centred_start_works_on_a_printed_plate(centred_run, tmp_path):
    """The plate was put back a little turned and the camera was centred by hand, 2 mm off."""
    run = centred_run
    plate = tmp_path / "targets.json"
    optical_repeatability.atomic_json(plate, optical_repeatability.make_layout(
        run.settings, optical_repeatability._with_slack(((-14.43, 38.86),)), "3d"))
    run.plan = replace(run.plan, target_medium="3d", existing_plate=str(plate))
    run.plan.validate(run.settings)
    run.layout = run.plan.layout(run.settings)
    run.positions = run.layout["targets"]
    run.targets.clear()
    run.targets.update(run.positions)
    run.files.planned_frames = run.plan.frame_count()
    run.sheet = 1.0, np.array([-14, 39]), np.array([0, 0])
    x, y = run.positions["M"]
    run.gantry.at[:] = [x - 14 + 2, y + 39, 47.0]
    path = run.run()
    manifest = json.loads((path / "session.json").read_text())
    assert manifest["measurement_quality"]["status"] == "complete"
    assert manifest["sheet"]["rotation_deg"] == pytest.approx(1, abs=0.3)
    assert manifest["plan"]["first"]["offset"] == pytest.approx([-14, 39], abs=0.1)
    assert len(read_rows(path / "frames.csv")) == run.plan.frame_count()


def test_target_plate_is_printed_on_its_own(tmp_path, monkeypatch):
    settings, said, printed = machine_settings.load(), [], []
    monkeypatch.setattr(optical_repeatability, "_slice_targets", lambda plate, *args: plate.with_suffix(".bgcode"))
    monkeypatch.setattr(optical_repeatability, "print_targets", lambda link, gcode, name, *args: printed.append(name))
    layout_file = optical_repeatability.print_target_plate(settings, ((-14.43, 38.86),), "white", object(),
                                                           tmp_path, Event(), said.append)
    assert printed == [layout_file.parent.name + ".bgcode"] and (layout_file.parent / "targets.3mf").is_file()
    OpticalPlan(True, "pilot", Mount((-11, 42), 50), Mount((0, 0), 50), 60, 20, 1, 5, 1, 2, 1, 20, (12, 12), 1e4, 1,
                existing_plate=str(layout_file)).validate(settings)     # also with a somewhat different offset

    def stopped(*args):
        raise InterruptedError("stopped")

    monkeypatch.setattr(optical_repeatability, "print_targets", stopped)
    with pytest.raises(InterruptedError):
        optical_repeatability.print_target_plate(settings, ((0, 0),), "white", object(), tmp_path / "b", Event(), said.append)
    assert not list((tmp_path / "b").rglob("targets.json"))             # no layout for a plate that is not there
    dock.set_state(dock.UNKNOWN)
    with pytest.raises(RuntimeError, match="homing is refused"):
        optical_repeatability.print_target_plate(settings, ((0, 0),), "white", object(), tmp_path / "c", Event(), said.append)
    assert not (tmp_path / "c").exists()
