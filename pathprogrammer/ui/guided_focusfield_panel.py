"""A separate step-by-step view of the existing Focus-Field controls."""
from dataclasses import replace
from enum import Enum
from pathlib import Path

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

from focusfield.acquisition import CameraAdapter
from focusfield.calibration import validate_reference
from focusfield.config import simulation_fixture
from focusfield.controller import OperatorChecks, RunResult
from machine_settings import load as load_settings
from focusfield.flat_calibration import LENS_NEEDS_RAW
from focusfield.result import read_run, saved_scans
from ..guided_focusfield import DryRun, motion_identity, reference_identity, scan_z_bounds
from .focusfield_panel import FocusFieldPanel
from .optical_setup_dialogs import scout_recipe_dialog
from .result_card import ResultCard


class Step(Enum):
    MODE = "Choose mode"
    REFERENCE = "Confirm working-distance reference"
    SWEEP = "Plan the sweep"
    TARGET = "Prepare the target sheet"
    MOTION = "Verify fixture and run motion check"
    LENS = "Prepare the lens"
    CHART = "Check the MTF chart"
    REVIEW = "Review and run"
    RESULTS = "Results"


def _note(text=""):
    note = QLabel(text)
    note.setWordWrap(True)
    return note


class GuidedFocusFieldPanel(FocusFieldPanel):
    auto_review_calibration = False

    def __init__(self, main_window):
        self._guided_ready = False
        super().__init__(main_window)
        self.step = Step.MODE
        self._reference = None
        self._dry_run = None
        self._pending_dry_run = None
        self._checking_board = False
        self._checkerboard_size = None
        self._scout_selected = None
        self._setup_note = ""
        self._target = self._chart_identity()
        self._plan_distance = self.fields["nominal_wd_mm"].value()
        with QSignalBlocker(self.simulate):
            self.simulate.setChecked(False)
        self.run_form.setRowVisible(self.dry_run, False)

        # Reparent the existing controls so both views use the same editors and operations.
        legacy_layout = self.layout().takeAt(0).widget()
        body = QHBoxLayout()
        self.steps = QStackedWidget()
        self.setup = self.steps
        self.pages = {}
        self.heading = _note()
        self.layout().addWidget(self.heading)
        self.layout().addWidget(self.profile_controls)
        body.addWidget(self.steps, 3)
        body.addWidget(self.preview, 2)
        self.layout().addLayout(body, 1)
        self.layout().addWidget(self.status)
        self.layout().addWidget(self.progress)
        self.layout().addWidget(self.stop_btn)
        self.notice = _note()
        self.layout().addWidget(self.notice)
        navigation = QHBoxLayout()
        self.back_btn = QPushButton("Back")
        self.next_btn = QPushButton("Continue")
        self.back_btn.clicked.connect(self.back)
        self.next_btn.clicked.connect(self.advance)
        self.results_btn = QPushButton("Results")
        self.results_btn.setToolTip("Results of this and earlier scans.")
        self.results_btn.clicked.connect(lambda: self.show_results())
        self._before_results = Step.MODE        # where Back goes from the results
        navigation.addWidget(self.back_btn)
        navigation.addWidget(self.results_btn)
        navigation.addStretch()
        navigation.addWidget(self.next_btn)
        self.layout().addLayout(navigation)

        self.reference_note = _note()
        self.reference_ok = QCheckBox("The reference matches the mounted camera, lens, and target surface")
        self.reference_ok.toggled.connect(self.update_controls)
        self.serial_btn = QPushButton("Read camera serial")
        self.serial_btn.clicked.connect(self.read_camera_serial)
        self.wd_btn.setText("Record measured reference…")
        self.target_preview_btn = QPushButton("Preview target and lens focus")
        self.target_preview_btn.clicked.connect(self.preview_target)
        self.target_ok = QCheckBox("The target is mounted flat, its scale is verified, and the lens is locked")
        self.target_ok.toggled.connect(self._target_confirmation_changed)
        self.dry_run_btn = QPushButton("Run motion-only check…")
        self.dry_run_btn.clicked.connect(self.run_motion_check)
        self.motion_note = _note()
        self.motion_ok = self.checks["collision_free_dry_run"]
        self.motion_ok.setText("I confirmed clearance throughout the completed motion-only run")
        for name, box in self.checks.items():
            box.toggled.connect(self.update_controls)
        self.calibration_path = QCheckBox("Calibrate from the checkerboard")
        self.calibration_path.toggled.connect(self.update_controls)
        self.checkerboard_btn = QPushButton("Check checkerboard")
        self.checkerboard_btn.clicked.connect(self.check_checkerboard)
        self.clearance_check = QCheckBox("I verified clearance for the checkerboard and MTF panel positions")
        self.clearance_check.toggled.connect(self.update_controls)
        self.after_run_btn = QPushButton("Scan again")
        self.after_run_btn.clicked.connect(self.review_another)
        self.proposal = None        # sweep proposed by the last scan
        self.proposal_btn = QPushButton()
        self.proposal_btn.clicked.connect(lambda: self.use_range(self.proposal))
        self.change_sweep_btns = []
        for _ in (Step.MOTION, Step.REVIEW, Step.RESULTS):
            button = QPushButton("Change sweep…")
            button.setToolTip("Go to the working distance, range and step.")
            button.clicked.connect(lambda: self.change_sweep())
            self.change_sweep_btns.append(button)
        self.placement_btn = QPushButton("Target moved")
        self.placement_btn.clicked.connect(lambda: self.reset_target_setup())
        self.focus_changed_btn = QPushButton("Lens focus changed")
        self.focus_changed_btn.clicked.connect(self.reset_lens_setup)
        self.review_scout.clicked.disconnect()
        self.review_scout.clicked.connect(self.apply_scout)
        self.results.hide()         # its two buttons move to the results page
        self.card = ResultCard()
        self.scans = QComboBox()
        self.scans.setToolTip("Scans in the runs folder, newest first.")
        self.scans.currentIndexChanged.connect(self._show_scan)
        self.analyze_btn = QPushButton("Analyze again")
        self.analyze_btn.clicked.connect(lambda: self.reanalyze(self.scans.currentData()))
        self.reanalyze_btn.setText("Other folder…")
        self.reanalyze_btn.setToolTip("Analyze a scan from another folder.")
        next_actions, result_actions = QWidget(), QWidget()
        for row, buttons in ((next_actions, (self.proposal_btn, self.change_sweep_btns[2], self.after_run_btn)),
                             (result_actions, (self.report_btn, self.analyze_btn, self.reanalyze_btn))):
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            for button in buttons:
                line.addWidget(button)

        self._page(Step.MODE, _note("Run in simulation?"), self.mode_group)
        self._page(Step.REFERENCE, self.reference_note, self.reference_ok, self.serial_btn, self.wd_btn)
        self._page(Step.SWEEP, self.plan_group)
        self._page(Step.TARGET, self.chart_group, self.target_preview_btn, self.target_ok)
        self._page(Step.MOTION, self.check_group, self.motion_note, self.dry_run_btn, self.motion_ok,
                   self.change_sweep_btns[0])
        self._page(Step.LENS, self.lens_controls, self.calibration_path, self.checkerboard_btn,
                   self.clearance_check, self.xy_controls, self.flat_controls)
        self._page(Step.CHART, self.chart_check_group, self.placement_btn,
                   self.focus_changed_btn, self.alignment_box)
        self._page(Step.REVIEW, self.review_group, self.change_sweep_btns[1])
        self._page(Step.RESULTS, self.scans, self.card, next_actions, result_actions, self.results)
        legacy_layout.hide()
        legacy_layout.deleteLater()
        self._guided_ready = True
        self.update_controls()

    def _page(self, step, *widgets):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch()
        scroll.setWidget(content)
        self.steps.addWidget(scroll)
        self.pages[step] = scroll

    def _route(self):
        if self.simulate.isChecked():
            return (Step.MODE, Step.SWEEP, Step.TARGET, Step.CHART, Step.REVIEW, Step.RESULTS)
        return tuple(Step)

    def _show_step(self, step):
        self.step = step
        self.steps.setCurrentWidget(self.pages[step])
        self.update_controls()

    def show_results(self, run=None):
        """The results page with `run` (default: the scan shown last, else the newest) chosen."""
        if self.thread:
            return
        if self.step is not Step.RESULTS:
            self._before_results = self.step
        run = run or self.scans.currentData()
        scans = saved_scans(Path(self.main.runs_folder()) / "focusfield")
        if run and str(run) not in {str(folder) for folder, _ in scans} and (Path(run) / "manifest.json").is_file():
            scans.append((Path(run), Path(run).name))       # analyzed from another folder
        with QSignalBlocker(self.scans):
            self.scans.clear()
            for folder, label in scans:
                self.scans.addItem(label, str(folder))
            self.scans.setCurrentIndex(max(0, self.scans.findData(str(run))) if scans else -1)
        self._show_scan()
        self._show_step(Step.RESULTS)

    def _show_scan(self, *args):
        run = self.scans.currentData()
        self.scans.setVisible(run is not None)
        if run is None:
            self.card.clear()
            self.report_path = self.proposal = None
        else:
            summary, manifest = read_run(run)
            self.card.show_run(summary, manifest)
            self.analyze_btn.setText("Analyze" if summary is None else "Analyze again")
            current = summary is not None and "focus_result" in summary
            same_mode = manifest.get("simulated") == self.simulate.isChecked()
            self.proposal = ((summary.get("focus_range") or {}).get("suggested_recipe")
                             if current and same_mode else None)
            self.run_path = Path(run)
            report = self.run_path / "report.html"
            self.report_path = report if report.is_file() else None
        self.report_btn.setEnabled(self.report_path is not None)
        self.analyze_btn.setEnabled(run is not None and bool(manifest.get("frames")))
        self.update_controls()

    def back(self):
        if self.step is Step.RESULTS and not self.thread:
            self._show_step(self._before_results if self._before_results in self._route() else Step.MODE)
        elif not self.thread:
            route = self._route()
            index = route.index(self.step)
            if index:
                self._show_step(route[index - 1])

    def advance(self):
        if self.thread or self.step in (Step.REVIEW, Step.RESULTS):
            return
        step = self.step
        if not self.refresh_profile() or self.step is not step:
            return
        reason = self._step_blocker()
        if reason:
            self.notice.setText(reason)
            return
        if self.step is Step.REFERENCE:
            self._reference = reference_identity(self.fixture_profile)
        elif self.step in (Step.TARGET, Step.MOTION, Step.CHART):
            self._setup_note = ""
        route = self._route()
        self._show_step(route[route.index(self.step) + 1])

    def _chart_identity(self):
        path = Path(self.chart.text()).resolve()
        try:
            stat = path.stat()
        except OSError:
            return (path, None, None)
        return path, stat.st_mtime_ns, stat.st_size

    def _capture_ready(self):
        if self.simulate.isChecked():
            return None
        if self._camera_mismatch():
            return "The detected camera does not match the saved reference. Verify the camera on the reference step."
        try:
            self.fixture_profile.validate_physical()
        except (OSError, TypeError, ValueError) as exc:
            return str(exc)
        if self.preset.currentText() == "Measurement" and self.capture_format(self.fixture_profile) == "RGB8":
            return "Choose a native measurement pixel format, or select Quick check, on Plan the sweep."
        return None

    def _camera_mismatch(self):
        return bool(self.last_camera_serial and self.last_camera_serial != self.fixture_profile.camera_serial)

    def _step_blocker(self):
        simulated = self.simulate.isChecked()
        if self.step is Step.REFERENCE:
            try:
                validate_reference(self.fixture_profile)
            except (OSError, TypeError, ValueError) as exc:
                return str(exc)
            if self._camera_mismatch():
                return "The detected camera does not match the saved reference. Use the matching camera or record a new reference."
            if not self.reference_ok.isChecked():
                return "Confirm the saved reference matches the mounted setup."
        elif self.step is Step.SWEEP:
            try:
                self.current_recipe()
            except (OSError, ValueError, KeyError) as exc:
                return str(exc)
        elif self.step is Step.TARGET and not simulated and not self.target_ok.isChecked():
            return "Confirm the mounted target and locked lens before motion."
        elif self.step is Step.MOTION:
            if not self._motion_check_covers():
                return "Run the motion-only check for the current sweep."
            if not self.motion_ok.isChecked():
                return "Confirm clearance throughout the completed motion check."
        elif self.step is Step.LENS:
            if self.checkerboard is not None and self.preset.currentText() == "Measurement":
                lens = self.recipe.lens_calibration
                if lens is None or lens.camera_serial != self.fixture_profile.camera_serial:
                    return "Load a matching lens profile or calibrate from the checkerboard."
            return self._capture_ready()
        elif self.step in (Step.CHART, Step.REVIEW):
            if not self._chart_passed():
                return "Check the MTF chart before reviewing the scan."
            if not simulated and (not self._motion_check_covers() or not self.motion_ok.isChecked()):
                return "Repeat the motion check and confirm clearance before scanning."
            return self._capture_ready()
        return None

    def _chart_passed(self):
        return bool(self.last_preview and self.last_preview.get("simulated") == self.simulate.isChecked()
                    and self.last_preview.get("preview_registration", {}).get("full_field_visible")
                    and (self.simulate.isChecked() or not self._camera_mismatch()))

    def _motion_setup(self, fixture):
        return motion_identity(fixture), self._target

    def _motion_check_covers(self, *, use_scout=False):
        if self._dry_run is None:
            return False
        try:
            recipe = self.current_recipe(use_scout=use_scout)
            low, high = scan_z_bounds(recipe, self.fixture_profile)
        except (OSError, ValueError, KeyError):
            return False
        return self._dry_run.covers(self._motion_setup(self.fixture_profile), low, high)

    def _motion_run_blocker(self):
        if self._reference != reference_identity(self.fixture_profile) or self._camera_mismatch():
            return "Confirm the current working-distance reference first."
        if not self.target_ok.isChecked():
            return "Confirm the mounted target first."
        try:
            self.fixture_profile.validate_motion_safety()
            OperatorChecks(**{name: box.isChecked() for name, box in self.checks.items()}).validate(dry_run=True)
            wd0, wd1 = self.scan_bounds()
            z0, z1 = self.fixture_profile.usable_z()
            if not z0 - 1e-8 <= self.fixture_profile.z_for_wd(wd0) < self.fixture_profile.z_for_wd(wd1) <= z1 + 1e-8:
                return f"Fit the sweep inside the verified range, Z {z0:g}–{z1:g} mm."
        except (OSError, TypeError, ValueError) as exc:
            return str(exc)
        return None

    def update_controls(self, *args):
        super().update_controls(*args)
        if not self._guided_ready or self._applying_recipe:
            return
        if self.step is Step.MODE:
            self.steps.setCurrentWidget(self.pages[Step.MODE])
        route = self._route()
        index = route.index(self.step)
        busy = self.thread is not None
        self.profile_controls.setVisible(self.profiles is not None and not self.simulate.isChecked()
                                         and self.step is not Step.RESULTS)
        self.heading.setText("Results" if self.step is Step.RESULTS else
                             f"{index + 1} of {len(route) - 1} · {self.step.value}")
        self.results_btn.setVisible(self.step is not Step.RESULTS and not busy)
        self.steps.setEnabled(not busy)
        self.back_btn.setVisible(index > 0 and not busy)
        self.next_btn.setVisible(self.step not in (Step.REVIEW, Step.RESULTS) and not busy)
        reason = self._step_blocker()
        self.next_btn.setEnabled(not reason)
        self.notice.setText("" if busy else reason or self._setup_note)
        physical_target = self.step is Step.TARGET and not self.simulate.isChecked()
        self.preview.setVisible(physical_target or self.step in (Step.LENS, Step.CHART)
                                or (self.step is Step.REVIEW and busy))
        self.stop_btn.setVisible(busy)
        # A finished scan is on the card; the log stays for what went wrong.
        told = self.step is Step.RESULTS and not busy and self.last_state in (None, "COMPLETED")
        self.status.setVisible(not told and not self.status.document().isEmpty())
        self.check_group.setTitle("Physical fixture and safety checks")
        self.plan_group.setTitle("Sweep settings")
        self.chart_group.setTitle("Target layout")
        self.chart_check_group.setTitle("MTF chart preview")
        self.review_group.setTitle("Scan summary")
        self.fixture_help.setText("Verify these checks for the mounted target before moving the printer.")
        self.checks["lens_locked_and_chart_checked"].hide()
        self.motion_ok.setVisible(self._motion_check_covers())
        self.dry_run_btn.setEnabled(not busy and self._motion_run_blocker() is None)
        self.motion_note.setText(self._motion_run_blocker() or self._motion_summary())
        fixture = self.fixture_profile
        if fixture.wd_reference_record:
            seen = f" Detected camera {self.last_camera_serial}." if self.last_camera_serial else ""
            self.reference_note.setText(
                f"Saved reference {fixture.calibration_id} · camera {fixture.camera_serial} · "
                f"{fixture.reference_wd_mm:g} mm at printer Z {fixture.reference_z_mm:g} mm.{seen}"
            )
        elif self.last_camera_serial:
            self.reference_note.setText(f"Detected camera {self.last_camera_serial}. Record its working-distance reference.")
        else:
            self.reference_note.setText("Record two measured distances from the mounted lens to the target.")
        self.reference_ok.setVisible(bool(fixture.wd_reference_record))
        self.reference_ok.setEnabled(not self._camera_mismatch())
        self.target_ok.setVisible(not self.simulate.isChecked())
        self.target_preview_btn.setVisible(not self.simulate.isChecked())
        if self.recipe.lens_calibration is None:
            self.lens_label.setText("Load a matching lens profile, or calibrate from the checkerboard on a combined sheet.")
        calibrating = self.checkerboard is not None and self.calibration_path.isChecked()
        calibration_ready = bool(calibrating and self._checkerboard_size and self.clearance_check.isChecked())
        mapping_ready = calibration_ready and self._mapping_matches_checkerboard()
        self.calibration_path.setVisible(self.checkerboard is not None)
        self.checkerboard_btn.setVisible(calibrating)
        self.clearance_check.setVisible(calibrating and self._checkerboard_size is not None)
        self.flat_controls.setVisible(calibration_ready)
        self.xy_controls.setVisible(calibration_ready)
        self.record_checkerboard.setVisible(mapping_ready)
        self.record_mtf.setVisible(mapping_ready)
        self.calibrate_btn.setVisible(mapping_ready and "checkerboard" in self.panel_positions)
        if self.step is Step.LENS:
            self.checkerboard_btn.setEnabled(not busy and self._capture_ready() is None)
            self.calibrate_btn.setText("Calibrate lens…")
        self.alignment_box.setVisible(self._chart_passed() or self.scout_proposal is not None)
        self.review_scout.setText("Use suggested sweep")
        self.review_scout.setEnabled(not busy and self.scout_proposal is not None)
        self.review_scout.setVisible(self.scout_proposal is not None
                                     and self._scout_selected != self.scout_proposal["path"])
        self.placement_btn.setVisible(not self.simulate.isChecked())
        self.focus_changed_btn.setVisible(not self.simulate.isChecked())
        self.start_btn.setEnabled(not busy and not reason and self.step is Step.REVIEW)
        self.proposal_btn.setVisible(self.proposal is not None)
        if self.proposal:
            self.proposal_btn.setText(f"Use proposed sweep: {self.proposal['wd_start_mm']:g}–"
                                      f"{self.proposal['wd_end_mm']:g} mm")

    def _motion_summary(self):
        try:
            lo, hi = self.scan_bounds()
            z0 = self.fixture_profile.z_for_wd(lo)
            z1 = self.fixture_profile.z_for_wd(hi)
            return f"Planned motion check · Z {z0:g}–{z1:g} mm"
        except ValueError as exc:
            return str(exc)

    def change_mode(self, simulated):
        if self._guided_ready:
            self.step = Step.MODE
        super().change_mode(simulated)
        if self._guided_ready:
            self._reference = None
            self.last_camera_serial = None
            self.reference_ok.setChecked(False)
            self.reset_target_setup("Mode changed. Complete the checks for this mode.")

    def chart_changed(self, *args):
        super().chart_changed(*args)
        if self._guided_ready and self._target != self._chart_identity():
            self._target = self._chart_identity()
            self.reset_target_setup("Target layout changed. Confirm the placement and check the chart again.")

    def invalidate_preview(self, *args):
        super().invalidate_preview(*args)
        if self._guided_ready and self.step is Step.SWEEP:
            self._checkerboard_size = None
            self.clearance_check.setChecked(False)
            distance = self.fields["nominal_wd_mm"].value()
            if distance != self._plan_distance:
                self._plan_distance = distance
                self.panel_positions.clear()
                self._setup_note = "Working distance changed. Recheck chart framing at the new distance."
            else:
                self._setup_note = "Camera or scan settings changed. Check the chart again."
            self.update_controls()

    def range_changed(self, *args):
        super().range_changed(*args)
        if self._guided_ready and self._dry_run and not self._motion_check_covers():
            self._setup_note = "The sweep is outside the completed motion check. Repeat the check before scanning."
            self.update_controls()

    def apply_recipe(self, recipe):
        if self._guided_ready:
            old_chart = Path(self.chart.text()).name
            new_chart = Path(recipe.chart_path).name
            question = (f"Replace the sweep, capture settings, and lens profile from this recipe?\n\n"
                        f"Working distance: {self.fields['nominal_wd_mm'].value():g} → {recipe.nominal_wd_mm:g} mm\n"
                        f"Pixel format: {self.capture_format(self.fixture_profile)} → {recipe.pixel_format}\n"
                        f"Chart: {old_chart} → {new_chart}")
            if QMessageBox.question(self, "Apply scan recipe", question,
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        super().apply_recipe(recipe)
        if self._guided_ready:
            if self._plan_distance != recipe.nominal_wd_mm:
                self.panel_positions.clear()
            self._checkerboard_size = None
            self.clearance_check.setChecked(False)
            self._plan_distance = recipe.nominal_wd_mm
            self._setup_note = "Recipe applied. Check the chart again and review motion if the sweep changed."
            self.update_controls()

    def _mapping_matches_checkerboard(self):
        mapping = self.xy_calibration
        if mapping is None or tuple(mapping.image_size_px) != self._checkerboard_size:
            return False
        fixture = self.fixture_profile
        if mapping.sample_z_mm is not None:
            current_z = fixture.z_for_wd(self.fields["nominal_wd_mm"].value())
            if abs(current_z - mapping.sample_z_mm) > fixture.position_tolerance_mm:
                return False
        try:
            mapping.validate(fixture)
        except ValueError:
            return False
        return True

    def _clear_target_checks(self):
        self._dry_run = None
        self._checkerboard_size = None
        self.panel_positions.clear()
        self.xy_calibration = None
        self.xy_label.setText("No optical XY mapping selected")
        self.clearance_check.setChecked(False)
        self.motion_ok.setChecked(False)
        self.checks["fixture_and_clearance"].setChecked(False)
        self.invalidate_preview()

    def _target_confirmation_changed(self, confirmed):
        if confirmed:
            self.update_controls()
        else:
            self._clear_target_checks()

    def reset_target_setup(self, message="Target changed. Confirm the setup and repeat the motion and chart checks."):
        with QSignalBlocker(self.target_ok):
            self.target_ok.setChecked(False)
        self._setup_note = message
        self._clear_target_checks()
        if self.step in (Step.LENS, Step.CHART, Step.REVIEW):
            self._show_step(Step.TARGET)

    def reset_lens_setup(self):
        if self.simulate.isChecked() or self.thread:
            return
        self.set_lens_calibration(None)
        self._reference = None
        self.reference_ok.setChecked(False)
        self.reset_target_setup("Lens focus changed. Confirm the WD reference and prepare the lens again.")
        self._show_step(Step.REFERENCE)

    def refresh_profile(self):
        if not self._guided_ready or self.simulate.isChecked() or self.thread:
            return True
        try:
            settings = load_settings()
            if self.profiles:
                settings = self.profiles.resolve(settings)
        except (OSError, ValueError, TypeError) as exc:
            self.notice.setText(str(exc))
            return False
        if self._target != self._chart_identity():
            self.chart_changed()
        self._apply_sensor_fixture(settings.focusfield, self.profiles.active_id if self.profiles else None)
        return True

    def sensor_fixture_changed(self, old, selected):
        super().sensor_fixture_changed(old, selected)
        if not self._guided_ready:
            return
        fixture = self.fixture_profile
        if selected or reference_identity(fixture) != reference_identity(old):
            self._reference = None
            self.reference_ok.setChecked(False)
            message = ("Sensor profile changed. Confirm the reference and repeat setup checks." if selected
                       else "The WD reference changed. Confirm it and repeat setup checks.")
            self.reset_target_setup(message)
            if self.step is not Step.MODE:
                self._show_step(Step.REFERENCE)
        elif motion_identity(fixture) != motion_identity(old):
            self._dry_run = None
            self.motion_ok.setChecked(False)
            self._setup_note = "Fixture limits or verification changed. Repeat the motion check."
        else:
            self._setup_note = "Camera or fixture settings changed. Check the chart again."
        self.update_controls()

    def read_camera_serial(self):
        if self.thread or self.simulate.isChecked() or not self.refresh_profile() or self.step is not Step.REFERENCE:
            return
        try:
            recipe = replace(self.recipe, pixel_format="RGB8")
            camera = CameraAdapter(recipe)

            def read_serial():
                try:
                    camera.open()
                    capture = camera.capture()
                    if capture.metadata.get("simulated"):
                        raise ValueError("A real camera is required to record the fixture serial.")
                    serial = str(capture.metadata["camera_serial"])
                    return RunResult("COMPLETED", "", f"Detected camera {serial}.", details={"camera_serial": serial})
                finally:
                    camera.close()

            self._start_task(read_serial, physical=True, borrow_camera=True, task_cancel=camera.cancel)
            self.thread.start()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Cannot read camera serial", str(exc))

    def run_motion_check(self):
        if self.thread or not self.refresh_profile() or self.step is not Step.MOTION:
            return
        reason = self._motion_run_blocker()
        if reason:
            self.notice.setText(reason)
            return
        self._dry_run = None
        self.motion_ok.setChecked(False)
        with QSignalBlocker(self.dry_run):
            self.dry_run.setChecked(True)
            try:
                super().start_scan()
                if self.thread and self.controller:
                    fixture = self.controller.fixture
                    self._pending_dry_run = DryRun(self._motion_setup(fixture), *scan_z_bounds(self.controller.recipe, fixture))
            finally:
                self.dry_run.setChecked(False)
        self.update_controls()

    def preview_target(self):
        if not self.simulate.isChecked() and self.refresh_profile() and self.step is Step.TARGET:
            super().check_preview(purpose="framing")

    def check_checkerboard(self):
        if (self.thread or not self.refresh_profile() or self.step is not Step.LENS
                or not self.calibration_path.isChecked() or self.checkerboard is None or self._capture_ready()):
            return
        self._checking_board = True
        self._checkerboard_size = None
        super().check_preview(purpose="checkerboard")
        if self.thread is None:
            self._checking_board = False
            self.update_controls()

    def _prepare_imaging_motion(self, step, *, checkerboard=False):
        if self.thread or not self.refresh_profile() or self.step is not step:
            return False
        if self.simulate.isChecked():
            return True
        reason = self._capture_ready()
        if not reason and (not self._motion_check_covers() or not self.motion_ok.isChecked()):
            reason = "Repeat the motion check and confirm clearance before using hardware."
        if not reason and checkerboard and not (self._checkerboard_size and self.clearance_check.isChecked()):
            reason = "Check the checkerboard and confirm clearance before calibrating."
        if not reason and not checkerboard and not self._chart_passed():
            reason = "Check the MTF chart before starting."
        if reason:
            self.notice.setText(reason)
            return False
        self.checks["lens_locked_and_chart_checked"].setChecked(self.target_ok.isChecked())
        return self.target_ok.isChecked()

    def start_xy_calibration(self):
        if self._prepare_imaging_motion(Step.LENS, checkerboard=True):
            super().start_xy_calibration()

    def start_flat_calibration(self):
        if not self.simulate.isChecked() and self.capture_format(self.fixture_profile) == "RGB8":
            self.notice.setText(LENS_NEEDS_RAW)
            return
        if self._prepare_imaging_motion(Step.LENS, checkerboard=True):
            if not self._mapping_matches_checkerboard():
                self.notice.setText("Measure or load an XY mapping for this checkerboard position and frame size.")
                return
            super().start_flat_calibration()

    def record_panel_position(self, panel):
        if self._prepare_imaging_motion(Step.LENS, checkerboard=True) and self._mapping_matches_checkerboard():
            super().record_panel_position(panel)

    def start_setup(self, operation):
        if self._prepare_imaging_motion(Step.CHART):
            super().start_setup(operation)

    def _scout_recipe(self, fixture, nominal_wd_mm, *, physical):
        bounds = (self._dry_run.low_z, self._dry_run.high_z) if physical else None
        return scout_recipe_dialog(self, fixture, nominal_wd_mm, physical=physical, checked_bounds=bounds)

    def apply_scout(self):
        if self.step is not Step.CHART or self.thread or not self.scout_proposal:
            return
        values = self.scout_proposal["suggested_recipe"]
        widgets = [self.manual_bounds, *(self.fields[key] for key in ("wd_start_mm", "wd_end_mm", "step_mm"))]
        blockers = [QSignalBlocker(widget) for widget in widgets]
        self.manual_bounds.setChecked(True)
        for key in ("wd_start_mm", "wd_end_mm", "step_mm"):
            self.fields[key].setValue(values[key])
        del blockers
        self._scout_selected = self.scout_proposal["path"]
        self._setup_note = "Suggested sweep applied. Recheck the chart at the intended scan position."
        self.update_controls()

    def check_preview(self):
        if self.refresh_profile() and self.step is Step.CHART:
            super().check_preview()

    def start_scan(self, *, use_scout=False):
        if self._prepare_imaging_motion(Step.REVIEW) and not self._step_blocker():
            selected = self.scout_proposal and self._scout_selected == self.scout_proposal["path"]
            if use_scout and not selected:
                return
            super().start_scan(use_scout=bool(selected))
            if self.thread is not None:
                self.proposal = None
                self.report_path = None
                self.report_btn.setEnabled(False)

    def _go_to(self, step):
        """`step`, or the first step before it that still needs the operator: results also open before any setup."""
        if not self.simulate.isChecked():
            route = self._route()
            for earlier, ready in ((Step.REFERENCE, self._reference is not None and self.reference_ok.isChecked()),
                                   (Step.TARGET, self.target_ok.isChecked()),
                                   (Step.MOTION, self._motion_check_covers() and self.motion_ok.isChecked())):
                if not ready and route.index(earlier) < route.index(step):
                    step = earlier
                    break
        self._show_step(step)

    def change_sweep(self):
        if not self.thread:
            self._go_to(Step.SWEEP)

    def offer_range(self, advice):
        """No question: the results page names the sweep and has a button for it."""
        self.proposal = advice["suggested_recipe"]
        self.update_controls()

    def use_range(self, values):
        """Fill in the sweep and go straight to what it needs next: the motion check, or the chart
        check when the completed motion check already covers it."""
        if self.thread or not values:
            return
        super().use_range(values)
        self._scout_selected = None
        covered = self._motion_check_covers() and self.motion_ok.isChecked()
        sweep = f"{values['wd_start_mm']:g}–{values['wd_end_mm']:g} mm, step {values['step_mm']:g} mm"
        self._setup_note = (f"Sweep set to {sweep}. Check the chart again before scanning." if covered else
                            f"Sweep set to {sweep}. Run the motion-only check for this range.")
        self._go_to(Step.CHART if covered or self.simulate.isChecked() else Step.MOTION)

    def review_another(self):
        if not self.thread:
            self._go_to(Step.CHART)

    def after_task_finished(self, result):
        dry_run, self._pending_dry_run = self._pending_dry_run, None
        checkerboard, self._checking_board = self._checking_board, False
        if result.state == "COMPLETED" and "camera_serial" in result.details and not result.details.get("simulated"):
            self.last_camera_serial = result.details["camera_serial"]
            if self._camera_mismatch():
                self._reference = None
                self.reference_ok.setChecked(False)
        if checkerboard:
            self._checkerboard_size = result.details.get("image_size_px")
        if dry_run:
            if result.state == "COMPLETED":
                self._dry_run = dry_run
                self._setup_note = "Motion check completed. Confirm that the target and lens cleared the entire sweep."
        elif self.step is Step.CHART and self._chart_passed():
            self._setup_note = ""
        elif self.step in (Step.REVIEW, Step.RESULTS) and result.path:
            self.show_results(result.path)
        self.update_controls()
