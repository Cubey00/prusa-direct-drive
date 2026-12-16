"""Optical setup, preview, scan and offline review inside the existing application."""
from contextlib import ExitStack
from dataclasses import asdict, replace
from datetime import datetime
import json
from pathlib import Path
import sys
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QSignalBlocker, QThread, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox,
                               QProgressBar, QPushButton, QScrollArea, QSpinBox,
                               QSplitter, QTextEdit, QVBoxLayout, QWidget)

from machine_settings import SETTINGS, check_focus_fixture, load as load_settings, project_path
from focusfield.acquisition import FORMATS, CameraAdapter, check_cancel
from focusfield.chart import load_chart
from focusfield.config import (DEFAULT_RECIPE, centered_scan_bounds, load_recipe, nominal_on_grid,
                               simulation_fixture)
from focusfield.data import storage_required
from focusfield import storage
from focusfield.exposure import LightTarget, adjust, describe
from focusfield.calibration import XYCalibration, reference_settings, save_reference, validate_reference
from focusfield.lens import LensCalibration, nominal_field_of_view_mm
from focusfield.flat_calibration import LENS_NEEDS_RAW, FlatCalibrationController, checkerboard_corners
from focusfield.controller import OperatorChecks, RunResult, ScanController
from focusfield.hardware import SimCamera, SimStage, ZStage
from focusfield.optical_distance import verify_working_distance
from focusfield.reports import analyze_run
from focusfield.alignment import describe_tilt
from focusfield.setup import CenteringLimits, SetupController, simulation_xy_calibration
from focusfield.xy_calibration import XYMappingController
from ..guided_focusfield import motion_identity, reference_identity
from .collapsible import CollapsibleBox
from .led_ring_controls import PENDING_MESSAGE
from .photo_panel import LiveView, to_qimage
from .printer_box import link_from_settings
from .optical_setup_dialogs import (fixture_settings_dialog, measured_wd_dialog, scout_recipe_dialog,
                                    xy_mapping_dialog)
from .sensor_profiles import MACHINE_SETTINGS_LABEL, SweepDefaults
from .style import ACCENT, ACCENT_DARK, STOP, STOP_DARK, action_button


def _preview_printer_wd(fixture, camera_serial, cancel):
    import gantry_controls as gc

    if not fixture.measured or fixture.camera_serial != str(camera_serial):
        return None, None
    try:
        reference = validate_reference(fixture)
        check_cancel(cancel)
        gc.keep_link_open()     # previews read Z often: no port open/close per frame
        _, _, z = gc.read_position_snapshot(cancel=cancel)
        wd = fixture.wd_for_z(z)
        return (wd, reference) if np.isfinite(wd) else (None, None)
    except InterruptedError:
        raise
    except (gc.PrinterError, OSError, RuntimeError, ValueError, TypeError):
        # The camera preview is still useful if the printer/reference is offline.
        return None, None


def _save_failed_check(root, capture, chart, recipe, reason):
    """Keep the photo of a failed chart check; returns the text that names its folder."""
    from focusfield.data import atomic_json, write_photo
    try:
        folder = root / f"check-{datetime.now():%Y%m%dT%H%M%S_%f}"
        folder.mkdir(parents=True)
        write_photo(folder / "chart.tiff", capture.pixels)
        atomic_json(folder / "check.json", dict(reason=reason, metadata=capture.metadata, chart=chart,
                                                lens_calibration=asdict(recipe.lens_calibration)
                                                if recipe.lens_calibration else None))
    except Exception as exc:      # noqa: BLE001 - a diagnostics photo never hides the check's own result
        return f"\nThe photo could not be saved: {type(exc).__name__}: {exc}"
    return f"\nPhoto: {folder}"


def _working_distance_message(result, chart=None):
    printer = result["printer_working_distance_mm"]
    optical = result["optical_working_distance_mm"]
    lines = ["Working-distance verification",
             "Printer working distance: " + (f"{printer:.2f} mm" if printer is not None else "Unavailable")]
    lines.append("Optical working distance: " + (f"{optical:.2f} mm" if optical is not None else "Unavailable"))
    difference = result["working_distance_difference_mm"]
    if difference is not None:
        lines.append(f"Difference (optical − printer): {difference:+.2f} mm")
    uncertainty = result["optical_distance_uncertainty_mm"]
    if uncertainty is not None:
        lines.append(f"Optical distance uncertainty: ±{uncertainty:.2f} mm")
    pose = result["optical_pose"]
    if pose:
        if optical is None:
            lines.append(f"Camera projection centre to target along optical axis: {pose['camera_center_axial_distance_mm']:.2f} mm")
        # Before a scan is the moment to straighten the chart: the report can only calculate with the tilt.
        lines.extend(("Target tilt: " + (describe_tilt(pose["rotation_vector_rad"], chart) if chart else f"{pose['tilt_deg']:.2f}°"),
                      f"Pose reprojection error: {pose['reprojection_rms_px']:.2f} px"))
    lines.append(f"Status: {result['optical_distance_status']} · {result['optical_distance_reason']}")
    return "\n".join(lines)


IDLE_TEXT = "The live camera view appears here; a task shows the frames it captures."



# Real mode loads [focusfield] lens_calibration_record when no lens is loaded (tests switch it off).
LOAD_STANDARD_LENS = True

LED_TIMEOUT_S = 5.0     # for the ring to confirm a new brightness


class OpticalWorker(QObject):
    finished = Signal(object)
    event = Signal(str, object)

    def __init__(self, work):
        super().__init__()
        self.work = work

    @Slot()
    def run(self):
        try:
            result = self.work()
        except InterruptedError as exc:
            result = RunResult("ABORTED", "", str(exc))
        except Exception as exc:
            result = RunResult("FAILED", "", f"{type(exc).__name__}: {exc}")
        self.finished.emit(result)


class _LedRing:
    """The Photo control's LED ring for a worker thread: the change itself runs on the GUI thread."""
    def __init__(self, lighting, request, cancel):
        self.lighting, self.request, self.cancel = lighting, request, cancel

    def setting(self):
        applied = self.lighting.applied_setting()
        return (applied[1] if applied else None), self.lighting.limit

    def set_brightness(self, brightness):
        done = threading.Event()
        answer = []
        self.request(brightness, lambda taken: (answer.append(taken), done.set()))
        deadline = time.monotonic() + LED_TIMEOUT_S
        while time.monotonic() < deadline and not self.cancel():
            if done.wait(0.02):
                if not answer[0]:
                    return False
                if not self.lighting.applying:
                    applied = self.lighting.applied_setting()
                    return bool(applied and applied[1] == brightness)
                time.sleep(0.02)
        return False


class FocusFieldPanel(QWidget):
    hardwareActivityChanged = Signal(bool)
    auto_review_calibration = True

    def __init__(self, main_window):
        super().__init__()
        self.main = main_window
        self.profiles = getattr(main_window, "sensor_profiles", None)
        self._profile_id = None
        self.thread = self.worker = self.controller = None
        self.hardware_active = False
        self._borrowed_camera = False
        self.run_path = self.report_path = None
        self._analysis_cancel = None
        self._task_cancel = None
        self.last_preview = None
        self._chart_check_state = None
        self.xy_calibration = None
        self.last_camera_serial = None  # from the last real frame; fills the WD dialog
        self.checkerboard = None
        self.panel_positions = {}
        self._sim_stage = None
        self.scout_proposal = None
        self.setup_history = []
        self.recipe = load_recipe()
        self.fixture_profile = SETTINGS.focusfield
        self._applying_recipe = False
        self.standard_lens_note = ""      # why [focusfield] lens_calibration_record was not loaded
        outer = QVBoxLayout(self)
        split = QSplitter(Qt.Horizontal)
        setup = QWidget()
        setup_layout = QVBoxLayout(setup)
        # Simulation or the real setup comes first: it decides whether the fixture and
        # safety checks apply at all. Section numbers follow what is shown (_number_sections).
        self.mode_group = mode_group = QGroupBox("Camera and printer")
        mode_layout = QVBoxLayout(mode_group)
        self.simulate = QCheckBox("Use simulation")
        self.simulate.setChecked(True)
        self.mode_note = QLabel()
        self.mode_note.setWordWrap(True)
        mode_layout.addWidget(self.simulate)
        mode_layout.addWidget(self.mode_note)
        setup_layout.addWidget(mode_group)
        self.plan_group = plan = QGroupBox()
        form = QFormLayout(plan)

        run_options = QWidget()
        self.run_form = run_form = QFormLayout(run_options)
        self.dry_run = QCheckBox("Motion-only dry run")
        self.preset = QComboBox()
        self.preset.addItems(["Quick check", "Measurement"])
        run_form.addRow("Scan preset", self.preset)
        run_form.addRow(self.dry_run)
        load = QPushButton("Load scan recipe…")
        load.clicked.connect(self.load_recipe_dialog)
        run_form.addRow(load)

        advanced = QWidget()
        self.advanced_form = advanced_form = QFormLayout(advanced)
        self.auto_light = QCheckBox("Set exposure and LED ring automatically")
        self.auto_light.setChecked(True)
        self.auto_light.setToolTip("Check chart, Check checkerboard and the scan adjust the exposure so the paper is "
                                   "bright but not clipped. The LED ring changes only when the exposure is not enough.")
        form.addRow(self.auto_light)
        self.manual_bounds = QCheckBox("Use manual scan bounds")
        advanced_form.addRow(self.manual_bounds)
        self.fields = {}
        for key, label, lo, hi, decimals in (
            ("wd_start_mm", "Start WD (mm)", 0.1, 500, 3), ("wd_end_mm", "End WD (mm)", 0.1, 500, 3),
            ("nominal_wd_mm", "Working distance (mm)", 0.1, 500, 3), ("step_mm", "Distance step (mm)", 0.001, 10, 3),
            ("settle_s", "Settle (s)", 0, 60, 2), ("exposure_us", "Exposure (µs)", 1, 10000000, 0),
            ("gain", "Gain", 0, 100, 2), ("fixed_frequency_cpp", "Frequency (cycles/sensor pixel)", 0.001, 0.249, 3)):
            widget = QDoubleSpinBox()
            widget.setRange(lo, hi)
            widget.setDecimals(decimals)
            widget.setValue(getattr(self.recipe, key))
            self.fields[key] = widget
            (form if key in {"nominal_wd_mm", "step_mm"} else advanced_form).addRow(label, widget)
        self.half_span = QDoubleSpinBox()
        self.half_span.setDecimals(3)
        self.half_span.setRange(0.002, 250)
        self.half_span.setSingleStep(0.05)
        self.half_span.setValue((self.recipe.wd_end_mm - self.recipe.wd_start_mm) / 2)
        form.insertRow(1, "Sweep half-span (mm)", self.half_span)
        for key, label in (("frames_per_position", "Frames / position"), ("repetitions", "Sweeps")):
            widget = QSpinBox()
            widget.setRange(1, 100)
            widget.setValue(getattr(self.recipe, key))
            self.fields[key] = widget
            advanced_form.addRow(label, widget)
        self.reverse = QCheckBox("Alternate reverse sweeps (hysteresis check)")
        advanced_form.addRow(self.reverse)
        self.nominal_note = QLabel()
        self.nominal_note.setWordWrap(True)
        form.addRow(self.nominal_note)
        self.format = QComboBox()
        self.format.addItems((["RGB8", "Mono8", "Mono16", "BayerRG8", "BayerRG10p", "BayerRG12p", "BayerRG12"] if sys.platform == 'darwin'
                              else ["RGB8", "Mono8", "Mono10", "Mono12", "Mono16", "BayerRG8", "BayerRG10", "BayerRG12"]))
        advanced_form.addRow("Measurement pixel format", self.format)
        form.addRow(CollapsibleBox("Advanced scan settings", advanced))
        form.addRow(CollapsibleBox("Other run options", run_options))

        self.chart_group = QGroupBox()
        # Keep wrapped text and action groups out of the two-column form's height calculation.
        chart_layout = QVBoxLayout(self.chart_group)
        self.chart_help = QLabel()
        self.chart_help.setWordWrap(True)
        chart_layout.addWidget(self.chart_help)
        chart_form = QFormLayout()
        chart_form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        chart_layout.addLayout(chart_form)
        self.lens_focal, self.pixel_size = QDoubleSpinBox(), QDoubleSpinBox()
        for widget, value, lo, hi, decimals, step in (
                (self.lens_focal, self.fixture_profile.lens_focal_mm, 0.1, 500, 2, 0.1),
                (self.pixel_size, self.fixture_profile.pixel_size_um, 0.1, 50, 3, 0.01)):
            widget.setRange(lo, hi)
            widget.setDecimals(decimals)
            widget.setSingleStep(step)
            widget.setValue(value)
        self.lens_form_rows = (self.lens_focal, self.pixel_size)
        chart_form.addRow("Lens focal length (mm)", self.lens_focal)
        chart_form.addRow("Sensor pixel size (µm)", self.pixel_size)
        self.manual_field = QCheckBox("Enter the visible field by hand")
        chart_form.addRow(self.manual_field)
        self.field_width, self.field_height = QDoubleSpinBox(), QDoubleSpinBox()
        for widget, value in ((self.field_width, 60), (self.field_height, 45)):
            widget.setRange(1, 500)
            widget.setDecimals(1)
            widget.setValue(value)
        chart_form.addRow("Visible width (mm)", self.field_width)
        chart_form.addRow("Visible height (mm)", self.field_height)
        self.field_note = QLabel()
        self.field_note.setWordWrap(True)
        chart_layout.addWidget(self.field_note)
        chart_buttons = QHBoxLayout()
        generate = QPushButton("Generate both charts…")
        generate.clicked.connect(self.generate_chart)
        chart_buttons.addWidget(generate)
        choose = QPushButton("Use existing layout…")
        choose.clicked.connect(self.choose_chart)
        chart_buttons.addWidget(choose)
        chart_layout.addLayout(chart_buttons)
        self.chart = QLineEdit(self.recipe.chart_path)
        self.chart.setReadOnly(True)
        layout_path = QFormLayout()
        layout_path.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        layout_path.addRow("Active layout", self.chart)
        chart_layout.addLayout(layout_path)
        active_help = QLabel("Generating a chart selects its matching layout for this run.")
        active_help.setWordWrap(True)
        chart_layout.addWidget(active_help)
        self.flat_controls = QWidget()
        flat_layout = QVBoxLayout(self.flat_controls)
        flat_layout.setContentsMargins(0, 0, 0, 0)
        self.flat_note = QLabel()
        self.flat_note.setWordWrap(True)
        flat_layout.addWidget(self.flat_note)
        self.measure_xy_btn = QPushButton("Measure optical XY mapping…")
        self.measure_xy_btn.clicked.connect(self.start_xy_calibration)
        flat_layout.addWidget(self.measure_xy_btn)
        xy_row = QHBoxLayout()
        self.xy_btn = QPushButton("Load measured optical XY mapping…")
        self.xy_btn.clicked.connect(self.load_xy_calibration)
        self.xy_label = QLabel("No optical XY mapping selected")
        self.xy_label.setWordWrap(True)
        xy_row.addWidget(self.xy_btn)
        xy_row.addWidget(self.xy_label, 1)
        self.xy_controls = QWidget()
        self.xy_controls.setLayout(xy_row)
        xy_row.setContentsMargins(0, 0, 0, 0)
        panel_buttons = QHBoxLayout()
        self.record_checkerboard = QPushButton("Record checkerboard XY")
        self.record_mtf = QPushButton("Record MTF chart XY")
        self.record_checkerboard.clicked.connect(lambda: self.record_panel_position("checkerboard"))
        self.record_mtf.clicked.connect(lambda: self.record_panel_position("mtf"))
        panel_buttons.addWidget(self.record_checkerboard, 1)
        panel_buttons.addWidget(self.record_mtf, 1)
        flat_layout.addLayout(panel_buttons)
        self.calibrate_btn = QPushButton("Calibrate lens…")
        self.calibrate_btn.clicked.connect(self.start_flat_calibration)
        flat_layout.addWidget(self.calibrate_btn)
        chart_layout.addWidget(self.xy_controls)
        chart_layout.addWidget(self.flat_controls)

        checks = QWidget()
        check_layout = QVBoxLayout(checks)
        check_layout.setContentsMargins(0, 0, 0, 0)
        self.fixture_help = QLabel()
        self.fixture_help.setWordWrap(True)
        check_layout.addWidget(self.fixture_help)
        self.profile_controls = QWidget()
        profile_form = QFormLayout(self.profile_controls)
        profile_form.setContentsMargins(0, 0, 0, 0)
        self.profile_picker = QComboBox()
        self.profile_picker.currentIndexChanged.connect(self.select_sensor_profile)
        self.profile_save_btn = QPushButton("Save sensor profile…")
        self.profile_save_btn.clicked.connect(self.save_sensor_profile)
        profile_form.addRow("Sensor profile", self.profile_picker)
        profile_form.addRow(self.profile_save_btn)
        self.profile_controls.setVisible(self.profiles is not None)
        check_layout.addWidget(self.profile_controls)
        self.wd_btn = QPushButton("Record measured WD reference… (no motion)")
        self.wd_btn.clicked.connect(self.record_wd_reference)
        check_layout.addWidget(self.wd_btn)
        self.fixture_btn = QPushButton("Fixture settings…")
        self.fixture_btn.setToolTip("Set the safe Z range, minimum working distance, and verified items. "
                                    "Does not move the printer.")
        self.fixture_btn.clicked.connect(self.edit_fixture_settings)
        check_layout.addWidget(self.fixture_btn)
        self.fixture_state = QLabel()
        self.fixture_state.setWordWrap(True)
        check_layout.addWidget(self.fixture_state)
        self.checks = {}
        for key, text in (("fixture_and_clearance", "Measured fixture and full travel clearance verified"),
                          ("increasing_z_lowers_bed", "Increasing Z lowers bed and increases distance"),
                          ("firmware_and_stop_verified", "Mounted firmware and global STOP tested"),
                          ("lens_locked_and_chart_checked", "Lens locked, chart scale and visibility checked"),
                          ("collision_free_dry_run", "Full collision-free dry run completed"),
                          ("manual_printer_idle", "Printer verified idle manually if PrusaLink is unavailable")):
            checkbox = QCheckBox(text)
            self.checks[key] = checkbox
            check_layout.addWidget(checkbox)
        self.check_group = QGroupBox()
        group_layout = QVBoxLayout(self.check_group)
        group_layout.setContentsMargins(6, 6, 6, 6)
        group_layout.addWidget(checks)
        # Fixture and safety first, then the distance, then the target sheet.
        for group in (self.check_group, plan, self.chart_group):
            setup_layout.addWidget(group)

        alignment = QWidget()
        alignment_layout = QVBoxLayout(alignment)
        alignment_help = QLabel("Run Check chart first. Scouting estimates a sweep range. "
                                "Automatic centering uses the optical XY mapping loaded under "
                                "Prepare the target sheet.")
        alignment_help.setWordWrap(True)
        alignment_layout.addWidget(alignment_help)
        self.center_btn = QPushButton("Center chart… (bounded XY motion)")
        self.center_btn.setEnabled(False)
        self.center_btn.clicked.connect(lambda: self.start_setup('center'))
        self.scout_btn = QPushButton("Scout focus interval… (bounded Z motion)")
        self.scout_btn.setEnabled(False)
        self.scout_btn.clicked.connect(lambda: self.start_setup('scout'))
        for widget in (self.center_btn, self.scout_btn):
            alignment_layout.addWidget(widget)
        self.scout_note = QLabel()
        self.scout_note.setWordWrap(True)
        alignment_layout.addWidget(self.scout_note)
        self.review_scout = QPushButton("Review scout range…")
        self.review_scout.clicked.connect(lambda: self.start_scan(use_scout=True))
        alignment_layout.addWidget(self.review_scout)
        self.alignment_box = CollapsibleBox("Optional centering and scouting", alignment)
        setup_layout.addWidget(self.alignment_box)
        setup_layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidget(setup)
        scroll.setWidgetResizable(True)
        split.addWidget(scroll)
        right = QWidget()
        layout = QVBoxLayout(right)
        self.chart_check_group = QGroupBox()
        chart_check_layout = QFormLayout(self.chart_check_group)
        self.chart_check_note = QLabel()
        self.chart_check_note.setWordWrap(True)
        self.preview_btn = QPushButton("Check chart")
        chart_check_layout.addRow(self.preview_btn)
        chart_check_layout.addRow(self.chart_check_note)
        self.lens_controls = lens_controls = QWidget()
        lens_layout = QVBoxLayout(lens_controls)
        lens_layout.setContentsMargins(0, 0, 0, 0)
        self.lens_label = QLabel()
        self.lens_label.setWordWrap(True)
        lens_layout.addWidget(self.lens_label)
        lens_buttons = QHBoxLayout()
        self.load_lens = QPushButton("Load lens calibration…")
        self.load_lens.clicked.connect(self.load_lens_calibration)
        self.clear_lens = QPushButton("Clear")
        self.clear_lens.setToolTip("Clear lens calibration")
        self.clear_lens.clicked.connect(lambda: self.set_lens_calibration(None))
        lens_guide = QPushButton("Lens calibration help…")
        lens_guide.clicked.connect(self.show_lens_guide)
        for button in (self.load_lens, self.clear_lens, lens_guide):
            lens_buttons.addWidget(button)
        lens_layout.addLayout(lens_buttons)
        chart_check_layout.addRow(lens_controls)
        layout.addWidget(self.chart_check_group)

        self.preview = LiveView()
        self.preview.setText(IDLE_TEXT)
        self.preview.setMinimumSize(300, 150)
        layout.addWidget(self.preview, 1)
        # Between tasks the preview follows the Photo control's live camera feed; while a task has
        # borrowed the camera it shows the frames the task captures.
        photo = getattr(main_window, "photo", None)
        if photo is not None:
            photo.frameReady.connect(self.on_live_frame)
            photo.stateChanged.connect(self.on_live_state)
        self.last_state = None          # how the last task ended
        self.status = QTextEdit()
        self.status.setReadOnly(True)
        self.status.setFixedHeight(88)
        self.status.hide()
        self.status.textChanged.connect(lambda: self.status.setVisible(not self.status.document().isEmpty()))
        layout.addWidget(self.status)
        self.review_group = QGroupBox()
        review_layout = QVBoxLayout(self.review_group)
        self.progress = QProgressBar()
        self.progress.hide()
        review_layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        self.plan_note = QLabel()
        self.plan_note.setWordWrap(True)
        review_layout.addWidget(self.plan_note)
        self.space_btn = QPushButton("Free up space…")
        self.space_btn.setToolTip("Removes photos of chart checks, XY mappings, lens calibrations and simulated runs. "
                                  "Their results stay. Scans are measurements and are never removed.")
        self.space_btn.clicked.connect(lambda: self.free_up_space())
        review_layout.addWidget(self.space_btn)
        self.start_btn = QPushButton("Review scan…")
        action_button(self.start_btn, ACCENT, ACCENT_DARK)
        self.stop_btn = QPushButton("STOP")
        action_button(self.stop_btn, STOP, STOP_DARK)
        self.stop_btn.setEnabled(False)
        self.reanalyze_btn = QPushButton("Analyze saved run…")
        self.report_btn = QPushButton("Open report")
        self.report_btn.setEnabled(False)
        buttons.addWidget(self.start_btn, 3)
        buttons.addWidget(self.stop_btn, 1)
        results = QWidget()
        result_actions = QHBoxLayout(results)
        result_actions.addWidget(self.report_btn)
        result_actions.addWidget(self.reanalyze_btn)
        self.start_btn.clicked.connect(lambda: self.start_scan())
        self.preview_btn.clicked.connect(self.check_preview)
        self.stop_btn.clicked.connect(self.stop)
        self.reanalyze_btn.clicked.connect(lambda: self.reanalyze())
        self.report_btn.clicked.connect(self.open_report)
        review_layout.addLayout(buttons)
        layout.addWidget(self.review_group)
        self.results = CollapsibleBox("Results", results)
        layout.addWidget(self.results)
        split.addWidget(right)
        split.setSizes([440, 680])
        outer.addWidget(split, 1)
        self.setup = setup
        self.update_lens_label()
        self.simulate.toggled.connect(self.change_mode)
        self.dry_run.toggled.connect(self.update_controls)
        self.chart.textChanged.connect(self.chart_changed)
        self.format.currentTextChanged.connect(self.invalidate_preview)
        self.preset.currentIndexChanged.connect(self.invalidate_preview)
        self.manual_bounds.toggled.connect(self.range_changed)
        self.half_span.valueChanged.connect(self.range_changed)
        self.reverse.toggled.connect(self.update_controls)
        self.manual_field.toggled.connect(self.update_controls)
        self.lens_focal.valueChanged.connect(self.update_controls)
        self.pixel_size.valueChanged.connect(self.update_controls)
        for key, widget in self.fields.items():
            if key in {"exposure_us", "gain", "nominal_wd_mm"}:
                widget.valueChanged.connect(self.invalidate_preview)
            elif key in {"step_mm", "wd_start_mm", "wd_end_mm", "fixed_frequency_cpp"}:
                widget.valueChanged.connect(self.range_changed)
            else:
                widget.valueChanged.connect(self.update_controls)
        self.apply_recipe(self.recipe)

    def optical_settings(self, *, simulated=False):
        settings = load_settings()
        return self.profiles.resolve(settings) if self.profiles and not simulated else settings

    def _set_sweep_defaults(self, sweep):
        widgets = {
            self.fields["nominal_wd_mm"]: sweep.nominal_wd_mm,
            self.fields["step_mm"]: sweep.step_mm,
            self.fields["wd_start_mm"]: sweep.wd_start_mm,
            self.fields["wd_end_mm"]: sweep.wd_end_mm,
            self.half_span: sweep.half_span_mm,
        }
        changed = sweep.manual_bounds != self.manual_bounds.isChecked() or any(
            widget.value() != value for widget, value in widgets.items())
        if not changed:
            return
        with ExitStack() as blockers:
            for widget in (*widgets, self.manual_bounds):
                blockers.enter_context(QSignalBlocker(widget))
            self.manual_bounds.setChecked(sweep.manual_bounds)
            for widget, value in widgets.items():
                widget.setValue(value)
        self.checks["collision_free_dry_run"].setChecked(False)
        self.invalidate_preview()

    def _restore_sweep_defaults(self, profile=None):
        if profile is not None:
            self._set_sweep_defaults(profile.sweep)
        else:
            recipe = load_recipe()
            self._set_sweep_defaults(SweepDefaults(
                recipe.nominal_wd_mm, recipe.step_mm, (recipe.wd_end_mm - recipe.wd_start_mm) / 2,
                False, recipe.wd_start_mm, recipe.wd_end_mm))

    def sync_sensor_profile(self, restore_sweep):
        if not self.profiles:
            return
        with QSignalBlocker(self.profile_picker):
            self.profile_picker.clear()
            self.profile_picker.addItem(MACHINE_SETTINGS_LABEL, None)
            for key, profile in self.profiles.entries.items():
                text = profile.name
                if key == self.profiles.active_id and self.profiles.draft is not None:
                    text += " (edited)"
                self.profile_picker.addItem(text, key)
            self.profile_picker.setCurrentIndex(self.profile_picker.findData(self.profiles.active_id))
        if self.simulate.isChecked():
            return
        try:
            self._apply_sensor_fixture(self.optical_settings().focusfield, self.profiles.active_id)
            if restore_sweep:
                self._restore_sweep_defaults(self.profiles.active)
        except (OSError, ValueError, TypeError) as exc:
            self.status.append(str(exc))
        self.update_controls()

    def _apply_sensor_fixture(self, fixture, key):
        selected = self._profile_id != key
        old = self.fixture_profile
        self.fixture_profile, self._profile_id = fixture, key
        if selected or fixture != old:
            self.sensor_fixture_changed(old, selected)

    def sensor_fixture_changed(self, old, selected):
        fixture = self.fixture_profile
        if selected or reference_identity(old) != reference_identity(fixture):
            self.xy_calibration = None
            self.xy_label.setText("No optical XY mapping selected")
            self.panel_positions.clear()
            self.setup_history.clear()
            for box in self.checks.values():
                with QSignalBlocker(box):
                    box.setChecked(False)
            if selected or (old.fixture_id, old.camera_serial) != (fixture.fixture_id, fixture.camera_serial):
                self.recipe = replace(self.recipe, lens_calibration=None, optical_reference=None)
                if not self.simulate.isChecked():
                    self.apply_standard_lens()
            if selected:
                with QSignalBlocker(self.lens_focal), QSignalBlocker(self.pixel_size):
                    self.lens_focal.setValue(fixture.lens_focal_mm)
                    self.pixel_size.setValue(fixture.pixel_size_um)
        elif motion_identity(old) != motion_identity(fixture):
            self.checks["collision_free_dry_run"].setChecked(False)
        self.update_lens_label()
        if self.thread is None:
            self.preview.clear_image(IDLE_TEXT)  # no live frame left over from the other mode
        self.invalidate_preview()

    def _profile_controls_busy(self):
        return any(panel.thread is not None for panel in self.main._focusfield_panels)

    def select_sensor_profile(self):
        if not self.profiles:
            return
        key = self.profile_picker.currentData()
        if key == self.profiles.active_id:
            return
        if self._profile_controls_busy() or (
                self.profiles.draft is not None and QMessageBox.question(
                    self, "Switch sensor profile", "Discard unsaved fixture changes?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes):
            self.sync_sensor_profile(False)
            return
        try:
            self.profiles.select(key)
        except (OSError, ValueError, TypeError) as exc:
            self.sync_sensor_profile(False)
            QMessageBox.warning(self, "Sensor profiles", str(exc))

    def save_sensor_profile(self):
        if not self.profiles or self.simulate.isChecked() or self._profile_controls_busy():
            return
        active = self.profiles.active
        update = False
        if active:
            choice = QMessageBox(self)
            choice.setWindowTitle("Save sensor profile")
            choice.setText(f"Save these fixture and sweep settings to {active.name}?")
            update_button = choice.addButton(f"Update {active.name}", QMessageBox.AcceptRole)
            copy_button = choice.addButton("Save as new profile…", QMessageBox.ActionRole)
            choice.addButton(QMessageBox.Cancel)
            choice.exec()
            clicked = choice.clickedButton()
            if clicked not in (update_button, copy_button):
                return
            update = clicked is update_button
        if update:
            name = active.name
        else:
            name, accepted = QInputDialog.getText(self, "New sensor profile", "Profile name")
            if not accepted:
                return
        try:
            settings = self.optical_settings()
            sweep = SweepDefaults(
                self.fields["nominal_wd_mm"].value(), self.fields["step_mm"].value(),
                self.half_span.value(), self.manual_bounds.isChecked(),
                self.fields["wd_start_mm"].value(), self.fields["wd_end_mm"].value())
            self.profiles.save(name, settings.focusfield, sweep, settings.printer.z_max, update=update)
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Cannot save sensor profile", str(exc))

    def change_mode(self, simulated):
        if self.profiles:
            if simulated:
                if self.profiles.active:
                    self._restore_sweep_defaults()
            else:
                self.sync_sensor_profile(bool(self.profiles.active))
        elif not simulated:
            try:
                self.fixture_profile = load_settings().focusfield
            except ValueError as exc:
                QMessageBox.warning(self, "Fixture settings", str(exc))
        if not simulated:
            self.apply_standard_lens()
        self.update_lens_label()
        self.invalidate_preview()

    def invalidate_preview(self, *args):
        self.last_preview = None
        self._chart_check_state = None
        self.scout_proposal = None
        self.update_controls()

    def chart_changed(self, *args):
        try:
            self.checkerboard = load_chart(self.chart.text()).get("checkerboard")
        except (OSError, ValueError, KeyError, TypeError):
            self.checkerboard = None
        self.panel_positions.clear()
        self.update_lens_label()
        self.invalidate_preview()

    def range_changed(self, *args):
        if not self._applying_recipe:
            self.scout_proposal = None
        self.update_controls()

    def capture_format(self, fixture):
        if self.preset.currentIndex() == 0:
            return "RGB8"
        if not self.simulate.isChecked() and fixture.camera_pipeline_verified and fixture.verified_pixel_format:
            return fixture.verified_pixel_format
        return self.format.currentText()

    def scan_bounds(self):
        if self.manual_bounds.isChecked():
            return self.fields["wd_start_mm"].value(), self.fields["wd_end_mm"].value()
        return centered_scan_bounds(self.fields["nominal_wd_mm"].value(), self.half_span.value(),
                                    self.fields["step_mm"].value())

    def current_recipe(self, *, fixture=None, use_scout=False):
        fixture = fixture or self.fixture_profile
        values = {key: widget.value() for key, widget in self.fields.items()}
        if use_scout:
            draft = self.scout_proposal["suggested_recipe"]
            for key in ("wd_start_mm", "wd_end_mm", "step_mm"):
                values[key] = draft[key]
        else:
            values["wd_start_mm"], values["wd_end_mm"] = self.scan_bounds()
        if self.preset.currentIndex() == 0:
            values.update(frames_per_position=1, repetitions=1)
        pixel_format = self.capture_format(fixture)
        supported = [self.format.itemText(i) for i in range(self.format.count())]
        if pixel_format not in supported:
            if not self.dry_run.isChecked():
                raise ValueError(f"{pixel_format} is unsupported by this camera backend")
            pixel_format = self.format.currentText()
        size = self.recipe.expected_width_px, self.recipe.expected_height_px
        lens = None if self.simulate.isChecked() else self.recipe.lens_calibration
        if self.simulate.isChecked():
            chart = load_chart(self.chart.text())
            scale = SimCamera.sensor_scale(pixel_format)
            size = int(chart["page_width"] * scale), int(chart["page_height"] * scale)
        if lens:
            size = lens.image_size_px
        if (self.last_preview and self.last_preview.get("image_size_px")
                and self.last_preview.get("pixel_format") == pixel_format):
            size = self.last_preview["image_size_px"]
        return replace(self.recipe, **values, chart_path=self.chart.text(), pixel_format=pixel_format,
                       lens_calibration=lens, expected_width_px=size[0], expected_height_px=size[1],
                       separate_nominal_plane_required=not nominal_on_grid(
                           values["wd_start_mm"], values["wd_end_mm"], values["step_mm"], values["nominal_wd_mm"]),
                       reverse_alternate=values["repetitions"] > 1 and self.reverse.isChecked())

    def scan_summary(self, recipe, dry_run):
        per_sweep = len(recipe.distances())
        positions = per_sweep * recipe.repetitions
        frames = 0 if dry_run else positions * recipe.frames_per_position
        bits, channels = FORMATS[recipe.pixel_format]
        frame_bytes = recipe.expected_width_px * recipe.expected_height_px * channels * (1 if bits == 8 else 2)
        space = storage_required(frames, frame_bytes) / 1e9
        count = f"{positions} positions"
        if recipe.repetitions > 1:
            count += f" ({per_sweep} per sweep)"
        text = (f"{recipe.wd_start_mm:g}–{recipe.wd_end_mm:g} mm · {count} · "
                f"{frames} frames · about {space:.2f} GB free disk required")
        if frames and self.main is not None:
            free = storage.free_bytes(self._runs_root()) / 1e9
            text += f", {free:.2f} GB free"
            if free < space:
                text += f". NOT ENOUGH SPACE: {space - free:.2f} GB short, see Free up space"
        return text

    def _runs_root(self):
        return Path(self.main.runs_folder()) / "focusfield"

    def free_up_space(self):
        """Offer to delete setup and test photos. Measurements are never offered."""
        if self.thread is not None or self.main is None:
            return
        items = storage.removable(self._runs_root())
        free = storage.free_bytes(self._runs_root()) / 1e9
        if not items:
            QMessageBox.information(self, "Free up space", f"No setup or test photos to remove. {free:.2f} GB is free.\n\n"
                                    "Scans are measurements and are never removed here. To make room, move scans to another "
                                    "disk, or choose a runs folder on another disk.")
            return
        lines = []
        for kind, label in storage.KINDS.items():
            group = [item for item in items if item.kind == kind]
            if group:
                lines.append(f"{label}: {len(group)} × photos, {sum(i.size for i in group) / 1e9:.2f} GB")
        total = sum(item.size for item in items) / 1e9
        if QMessageBox.question(self, "Free up space",
                                f"Permanently delete these setup and test photos ({total:.2f} GB)?\n\n" + "\n".join(lines)
                                + "\n\nTheir results (JSON) stay, and the newest XY mapping and lens calibration keep their "
                                "photos. Scans are measurements and are not touched.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            freed = storage.remove(items)
            self.status.append(f"Freed {freed / 1e9:.2f} GB of setup and test photos. No scan was touched.")
        except OSError as exc:
            QMessageBox.warning(self, "Free up space", f"Not everything could be removed: {exc}")
        self.update_controls()

    def _number_sections(self, mode):
        """Number the steps in the order they are done, skipping the hidden ones
        (the safety checks in simulation, the chart steps in a dry run)."""
        sections = ((self.check_group, "Physical fixture and safety checks"),
                    (self.plan_group, "Set the measurement distance"),
                    (self.chart_group, "Prepare the target sheet"),
                    (self.chart_check_group, "Check the chart"),
                    (self.review_group, f"Review the scan · {mode}"))
        number = 0
        for group, title in sections:
            if not group.isHidden():
                number += 1
                group.setTitle(f"{number}. {title}")

    def update_controls(self, *args):
        if self._applying_recipe:
            return
        dry_run, simulated = self.dry_run.isChecked(), self.simulate.isChecked()
        quick = self.preset.currentIndex() == 0
        idle = self.thread is None
        self.mode_note.setText("Simulated camera and printer. Turn off simulation to use the real setup."
                               if simulated else "Real camera and printer.")
        self.chart_help.setText(
            "Simulation uses the active layout below. You can also generate or select a different chart."
            if simulated else
            "The visible field follows from the lens and the working distance. Generate both patterns. "
            "Print at actual size, verify the 10 mm scale, and tape the sheet flat to the bed. "
            "Use the star to set focus."
        )
        self.chart_group.setVisible(not dry_run)
        self.chart_check_group.setVisible(not dry_run)
        self.chart_check_group.setEnabled(idle)
        self.flat_controls.setVisible(self.checkerboard is not None)
        self.measure_xy_btn.setEnabled(idle and not simulated and not dry_run)
        if self.checkerboard is not None:
            can_record = not simulated and self.xy_calibration is not None
            self.record_checkerboard.setEnabled(can_record)
            self.record_mtf.setEnabled(can_record)
            self.calibrate_btn.setEnabled(can_record and "checkerboard" in self.panel_positions)
            self.calibrate_btn.setText("Calibrate lens and review scan…" if "mtf" in self.panel_positions
                                       else "Calibrate lens…")
            positions = " · ".join(f"{label} {self.panel_positions[key][0]:g}, "
                                   f"{self.panel_positions[key][1]:g} mm"
                                   for key, label in (("checkerboard", "Checkerboard"), ("mtf", "MTF chart"))
                                   if key in self.panel_positions)
            if simulated:
                instructions = "Turn off simulation to let the printer capture the checkerboard photos."
            elif not can_record:
                instructions = ("Center the checkerboard and measure the XY mapping, or load an existing mapping. "
                                "Measuring it also records the checkerboard's XY position.")
            else:
                instructions = ("Center the checkerboard once and record its XY. The app captures the photos "
                                "and saves and loads lens.json. Record the MTF chart XY for automatic transfer afterward.")
            self.flat_note.setText(instructions + ("\n" + positions if positions else ""))
        self.xy_controls.setVisible(not simulated)
        self.update_visible_field()
        self.alignment_box.setVisible(not dry_run or self.scout_proposal is not None)
        self.space_btn.setEnabled(idle)
        self.start_btn.setText("Run dry run…" if dry_run else "Run scan" if simulated else "Review scan…")
        self.preview_btn.setEnabled(idle and not dry_run)
        self.check_group.setVisible(not simulated)
        self.profile_controls.setEnabled(idle and self.profiles is not None and not self.profiles.error)
        mode = "Motion-only dry run" if dry_run else self.preset.currentText()
        self._number_sections(mode)
        fixture_help = "Confirm the measured fixture and safety checks before allowing motion."
        if not dry_run:
            fixture_help += " For a new setup, start with Motion-only dry run under Other run options."
        self.fixture_help.setText(fixture_help)
        self.fixture_state.setText(self.fixture_state_text())
        for name in ("lens_locked_and_chart_checked", "collision_free_dry_run"):
            self.checks[name].setVisible(not dry_run)
        self.half_span.setEnabled(not self.manual_bounds.isChecked())
        for key in ("wd_start_mm", "wd_end_mm"):
            self.fields[key].setEnabled(self.manual_bounds.isChecked())
            self.advanced_form.setRowVisible(self.fields[key], self.manual_bounds.isChecked())
        for key in ("frames_per_position", "repetitions"):
            self.fields[key].setEnabled(not quick)
            self.advanced_form.setRowVisible(self.fields[key], not quick)
        self.reverse.setVisible(not quick and self.fields["repetitions"].value() > 1)
        verified_format = (not simulated and self.fixture_profile.camera_pipeline_verified
                           and bool(self.fixture_profile.verified_pixel_format))
        self.format.setEnabled(not quick and not verified_format)
        self.advanced_form.setRowVisible(self.format, not quick and not verified_format)
        if not self.manual_bounds.isChecked():
            try:
                bounds = self.scan_bounds()
            except ValueError:
                pass
            else:
                for key, bound in zip(("wd_start_mm", "wd_end_mm"), bounds):
                    with QSignalBlocker(self.fields[key]):
                        self.fields[key].setValue(bound)
        valid_preview = bool(self.last_preview and self.last_preview.get("preview_registration", {})
                             .get("full_field_visible"))
        if self._chart_check_state == "running":
            self.chart_check_note.setText("Capturing and checking one frame…")
        elif self._chart_check_state == "failed":
            self.chart_check_note.setText("Chart check failed. See the details below the image, adjust the setup, and try again.")
        elif self._chart_check_state == "setup":
            self.chart_check_note.setText(
                "Setup preview. Use the checkerboard to measure XY and calibrate the lens, then recheck the MTF panel."
                if self.checkerboard else "Setup preview. Recheck the MTF panel with a measured lens profile.")
        elif valid_preview:
            self.chart_check_note.setText("All four markers and the chart field fit. Review the sweep below.")
        else:
            self.chart_check_note.setText("Check the simulated chart before the sweep." if simulated else
                                          "Set the chart at the working distance. Check that all four markers fit.")
        center_error = self.last_preview["preview_registration"].get("center_error_px") if valid_preview else None
        can_center = bool(valid_preview and (simulated or self._xy_for_centering() is not None) and center_error is not None
                          and np.linalg.norm(center_error) > CenteringLimits().tolerance_px)
        self.center_btn.setVisible(not dry_run and can_center)
        self.scout_btn.setVisible(not dry_run and valid_preview)
        self.center_btn.setEnabled(idle and not dry_run and can_center)
        self.scout_btn.setEnabled(idle and not dry_run and valid_preview)
        self.scout_note.setVisible(self.scout_proposal is not None)
        self.review_scout.setVisible(self.scout_proposal is not None)
        self.review_scout.setText("Dry run scout range…" if dry_run else "Review scout range…")
        needs_native = not simulated and not dry_run and not quick and self.capture_format(self.fixture_profile) == "RGB8"
        combined = self.checkerboard is not None and not simulated and not dry_run and not quick
        needs_calibration = combined and self.recipe.lens_calibration is None
        needs_chart_check = combined and not valid_preview
        try:
            recipe = self.current_recipe()
            label = self.scan_summary(recipe, dry_run)
            if not dry_run:
                label += f" · {recipe.pixel_format}"
                if recipe.pixel_format == "RGB8":
                    label += " (provisional)"
            if needs_native:
                label += "\nSelect a verified native format in Advanced scan settings."
            if not simulated and not (self.fixture_profile.enabled and self.fixture_profile.measured):
                label += "\nConfigure the measured fixture before running. See Physical fixture and safety checks."
            if needs_calibration:
                label += "\nCalibrate the lens from the checkerboard or load a matching lens.json."
            elif needs_chart_check:
                label += "\nRun Check chart with lens correction before reviewing the scan."
            self.plan_note.setText(label)
            self.start_btn.setEnabled(idle and not (needs_native or needs_calibration or needs_chart_check))
            self.nominal_note.setText(
                f"Separate measurement at requested {recipe.nominal_wd_mm:g} mm is required. No extra move is scheduled."
                if recipe.separate_nominal_plane_required else
                f"Requested {recipe.nominal_wd_mm:g} mm is on the sweep grid")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.plan_note.setText(str(exc))
            self.start_btn.setEnabled(False)
            self.nominal_note.clear()
        if self.scout_proposal:
            try:
                draft = self.current_recipe(use_scout=True)
                nominal = " · Separate nominal measurement required" if draft.separate_nominal_plane_required else ""
                self.scout_note.setText("Scout proposal · " + self.scan_summary(draft, dry_run) + nominal)
                self.review_scout.setEnabled(idle and not (needs_native or needs_calibration or needs_chart_check))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.scout_note.setText(str(exc))
                self.review_scout.setEnabled(False)

    def update_visible_field(self):
        """Visible chart field at the working distance: from the loaded lens calibration, else
        from the nominal focal length and pixel size (unless entered by hand)."""
        manual = self.manual_field.isChecked()
        lens = self.recipe.lens_calibration
        self.field_width.setEnabled(manual)
        self.field_height.setEnabled(manual)
        for widget in self.lens_form_rows:
            widget.setEnabled(not manual and lens is None)
        if manual:
            self.field_note.setText("Measure the field of view at the working distance.")
            return
        wd = self.fields["nominal_wd_mm"].value()
        try:
            if lens is not None:
                width, height = lens.field_of_view_mm(wd)
                source = f"the loaded lens calibration ({lens.camera_serial})"
            else:
                size = self.recipe.expected_width_px, self.recipe.expected_height_px
                width, height = nominal_field_of_view_mm(wd, self.lens_focal.value(), self.pixel_size.value(), size)
                source = (f"a {self.lens_focal.value():g} mm lens on {size[0]} × {size[1]} px of "
                          f"{self.pixel_size.value():g} µm (fisheye datasheet estimate)")
            if not (np.isfinite(width) and np.isfinite(height) and width > 0 and height > 0):
                raise ValueError("lens model gives no usable field at this distance")
        except (ValueError, ArithmeticError) as exc:
            self.field_note.setText(f"Cannot compute the visible field: {exc}. Enter it by hand.")
            return
        for widget, value in ((self.field_width, width), (self.field_height, height)):
            with QSignalBlocker(widget):
                widget.setValue(value)
        self.field_note.setText(f"Field at {wd:g} mm from {source}. Measure it before trusting the scale.")

    def update_lens_label(self):
        lens = self.recipe.lens_calibration
        self.clear_lens.setVisible(lens is not None)
        self.clear_lens.setEnabled(lens is not None)
        self.load_lens.setText("Replace lens calibration…" if lens else "Load lens calibration…")
        if lens is None:
            if self.checkerboard is not None and not self.simulate.isChecked():
                self.lens_label.setText("No lens calibration loaded. Use Calibrate lens "
                                        "under Prepare the target sheet.")
            else:
                context = "for a real measurement" if self.simulate.isChecked() else "for this camera setup"
                self.lens_label.setText(f"No lens calibration loaded. Take the checkerboard calibration test "
                                        f"to create lens.json {context}.")
        else:
            width, height = lens.image_size_px
            mode = " · Inactive in simulation" if self.simulate.isChecked() else ""
            record = self.fixture_profile.lens_calibration_record
            standard = ""
            if record:
                try:
                    if LensCalibration.load(project_path(record)) == lens:
                        standard = f" · Standard ({Path(record).name})"
                except (OSError, TypeError, ValueError):
                    pass
            self.lens_label.setText(f"Lens calibration for {lens.camera_serial} · {width} × {height} px"
                                    f"{standard}{mode}")
        if lens is None and self.standard_lens_note:
            self.lens_label.setText(f"{self.lens_label.text()}\n{self.standard_lens_note}")

    def show_lens_guide(self):
        guide = QMessageBox(self)
        guide.setWindowTitle("Lens calibration help")
        guide.setTextFormat(Qt.PlainText)
        guide.setText("Automatic lens calibration")
        guide.setInformativeText(
            "Generate both charts and tape the sheet flat. Turn off simulation and center the checkerboard with "
            "the printer controls. Measure optical XY mapping saves the mapping and records the checkerboard XY. "
            "If you load an existing mapping, select Record checkerboard XY yourself. Then choose Calibrate lens. "
            "The printer moves in XY and Z with focus locked. The app validates the fit and loads lens.json. "
            "Record the MTF chart XY before calibration to return to that panel and run the corrected chart check.\n\n"
            "Manual calibration from saved photos\n\n"
            "1. Use a flat black-and-white checkerboard with a white margin. "
            "An 8 × 6 board has 7 × 5 inner corners. Measure the width of a square in millimeters.\n\n"
            "2. Near your working distance, use Photo control → Take photo to save full-size TIFFs with "
            "the camera, lens and image geometry you’ll use for the scan. Move and slightly tilt the board "
            "to sample the center and edges. Keep the whole board visible.\n\n"
            "3. Put at least 8 photos in a calibration folder and 2 different photos in a validation folder "
            "inside the repository. Use Show Details for the command. Run it from the repository folder "
            "with the app’s Python. Replace YOUR_SERIAL with the serial shown by Check chart and change "
            "the corner counts and square size to match your board.\n\n"
            "4. Load the resulting lens.json here and run Check chart on the MTF chart again."
        )
        if sys.platform == "win32":
            command = (
                "$fit = @(Get-ChildItem .\\calibration -File -Filter '*.tif' | ForEach-Object { $_.FullName })\n"
                "$check = @(Get-ChildItem .\\validation -File -Filter '*.tif' | ForEach-Object { $_.FullName })\n"
                "python -m focusfield calibrate-lens --camera-serial YOUR_SERIAL --corners 7 5 "
                "--square-mm 5 --output lens.json --images @fit --validation @check"
            )
        else:
            command = (
                "python -m focusfield calibrate-lens --camera-serial YOUR_SERIAL --corners 7 5 "
                "--square-mm 5 --output lens.json --images calibration/*.tif --validation validation/*.tif"
            )
        guide.setDetailedText(command)
        guide.exec()

    def apply_standard_lens(self):
        """With no lens loaded, load [focusfield] lens_calibration_record when it belongs to this
        fixture's camera. A file that cannot be used is left out and named in the lens label."""
        self.standard_lens_note = ""
        record = self.fixture_profile.lens_calibration_record
        if not LOAD_STANDARD_LENS or self.recipe.lens_calibration is not None or not record:
            return
        try:
            lens = LensCalibration.load(project_path(record))
        except (OSError, TypeError, ValueError) as exc:
            self.standard_lens_note = f"Standard lens {record} could not be loaded: {exc}"
            return
        if lens.camera_serial != self.fixture_profile.camera_serial:
            self.standard_lens_note = (f"Standard lens {record} is for camera {lens.camera_serial}, "
                                       f"not {self.fixture_profile.camera_serial or 'this camera'}")
            return
        self.recipe = replace(self.recipe, lens_calibration=lens)
        self.invalidate_preview()

    def set_lens_calibration(self, lens):
        self.recipe = replace(self.recipe, lens_calibration=lens)
        self.update_lens_label()
        self.invalidate_preview()

    def load_lens_calibration(self):
        path, _ = QFileDialog.getOpenFileName(self, "Measured lens calibration", "", "Calibration (*.json)")
        if path:
            try:
                self.set_lens_calibration(LensCalibration.load(path))
            except (OSError, TypeError, ValueError) as exc:
                QMessageBox.warning(self, "Lens calibration", str(exc))

    def devices(self, recipe, fixture, *, settings=None, xy=None, motion_only=False):
        if self.simulate.isChecked():
            if self._sim_stage is None:
                self._sim_stage = SimStage(fixture)
            self._sim_stage.stopped = False
            if motion_only:
                return self._sim_stage, None
            camera = SimCamera(self._sim_stage, recipe, load_chart(recipe.chart_path))
            camera.offset_px = np.array([12., -8.])
            return self._sim_stage, camera
        settings = settings or self.optical_settings()
        return (ZStage(fixture, settings.printer.z_max, xy, settings.printer.travel),
                None if motion_only else CameraAdapter(recipe))

    def _read_printer_z(self):
        """Current printer Z for the WD dialog. Reads only; refuses while the printer is in use."""
        import gantry_controls as gc
        self._check_hardware_available()
        gc.keep_link_open()
        return gc.read_position_snapshot()[2]

    def _known_camera_serial(self):
        lens = self.recipe.lens_calibration
        return self.last_camera_serial or (lens.camera_serial if lens else None)

    def record_wd_reference(self):
        if self.profiles and self._profile_controls_busy():
            return
        try:
            settings = self.optical_settings()
            fixture = settings.focusfield
            profile_draft = self.profiles is not None and self.profiles.active is not None
            record, safe_z = measured_wd_dialog(
                self, fixture, camera_serial=self._known_camera_serial(),
                read_z=self._read_printer_z, z_max=settings.printer.z_max, profile_draft=profile_draft)
            if record is None:
                return
            if (record.calibration_id == fixture.calibration_id
                    and safe_z == (fixture.safe_z_min_mm, fixture.safe_z_max_mm)):
                return
            if profile_draft:
                updates = reference_settings(record, "", safe_z)
                updates.update(measured=False, motion_safety_verified=False)
                if (record.fixture_id, record.camera_serial) != (fixture.fixture_id, fixture.camera_serial):
                    updates.update(camera_pipeline_verified=False, frame_timing_verified=False,
                                   verified_pixel_format="", sfr_reference_verified=False, sfr_validation_id="")
                draft = replace(fixture, **updates)
                check_focus_fixture(draft, settings.printer.z_max)
                draft = replace(draft, wd_reference_record=self.profiles.reference_copy(asdict(record)))
                validate_reference(draft)
                self.profiles.stage(draft)
            else:
                # in the project (calibration_records/), so it travels with git to every laptop
                from datetime import date
                from machine_settings import RECORDS_DIR
                RECORDS_DIR.mkdir(exist_ok=True)
                default = RECORDS_DIR / f"wd_reference_{date.today():%Y-%m-%d}.json"
                k = 2
                while default.exists():
                    default = RECORDS_DIR / f"wd_reference_{date.today():%Y-%m-%d}_{k}.json"
                    k += 1
                path, _ = QFileDialog.getSaveFileName(
                    self, "Save immutable measured WD reference", str(default), "JSON (*.json)")
                if not path:
                    return
                saved = save_reference(record, path, settings.path, safe_z).focusfield
                self._apply_sensor_fixture(saved, None)
            self.status.append("Working-distance reference applied. Verify fixture settings before motion.")
        except Exception as exc:
            QMessageBox.warning(self, "WD reference", str(exc))

    def edit_fixture_settings(self):
        if self.profiles and self._profile_controls_busy():
            return
        try:
            settings = self.optical_settings()
            fixture = settings.focusfield
            if self.profiles and self.profiles.active:
                def apply(values):
                    draft = replace(fixture, **values)
                    check_focus_fixture(draft, settings.printer.z_max)
                    validate_reference(draft)
                    return self.profiles.stage(draft)

                fixture_settings_dialog(self, fixture, settings.printer.z_max, save=apply, profile_draft=True)
            else:
                saved = fixture_settings_dialog(self, fixture, settings.printer.z_max)
                if saved is not None:
                    self._apply_sensor_fixture(saved.focusfield, None)
                    self.status.append("Fixture settings saved to machine_settings.toml.")
        except Exception as exc:
            QMessageBox.warning(self, "Fixture settings", str(exc))

    def fixture_state_text(self):
        """One line on what the saved [focusfield] settings still block, for the checks box."""
        if self.profiles and self.profiles.error:
            return self.profiles.error
        f = self.fixture_profile
        if self.profiles and self.profiles.active:
            try:
                validate_reference(f)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                return f"Saved reference blocks motion: {exc}"
        off = [flag for flag in (*f.MOTION_FLAGS, *f.IMAGING_FLAGS) if not getattr(f, flag)]
        if not off:
            lo, hi = f.usable_z()
            return f"Saved settings allow motion over Z {lo:g}–{hi:g} mm."
        return ("Saved settings still block motion: " + ", ".join(off) + " not set. "
                "Use Fixture settings… once you have checked them.")

    def load_xy_calibration(self):
        path, _ = QFileDialog.getOpenFileName(self, "Measured optical XY mapping", "", "JSON (*.json)")
        if path:
            try:
                c = XYCalibration.load(path)
                self.set_xy_calibration(c.validate(self.optical_settings().focusfield))
            except Exception as exc:
                QMessageBox.warning(self, "Optical XY mapping", str(exc))

    def set_xy_calibration(self, calibration):
        self.xy_calibration = calibration
        self.panel_positions.clear()
        self.xy_label.setText(f"XY calibration: {calibration.calibration_id}")
        self.invalidate_preview()

    def _xy_for_centering(self):
        return self.xy_calibration.for_centering(self.recipe.lens_calibration) if self.xy_calibration else None

    def start_xy_calibration(self):
        if self.thread or self.simulate.isChecked() or self.dry_run.isChecked():
            return
        if self.main.thread is not None or self.main.server.is_running() or self.main.printer._busy:
            QMessageBox.warning(self, "Printer in use", "Finish other printer operations before measuring XY.")
            return
        try:
            settings = self.optical_settings()
            fixture = settings.focusfield
            fixture.validate_physical()
            checks = OperatorChecks(**{key: box.isChecked() for key, box in self.checks.items()})
            checks.validate()
            if self.checkerboard is None:
                raise ValueError("Select the combined target layout with a checkerboard first")
            recipe = self.current_recipe(fixture=fixture)
            previous = self.xy_calibration
            if previous and (previous.fixture_id != fixture.fixture_id or previous.camera_serial != fixture.camera_serial):
                previous = None
            plan = xy_mapping_dialog(self, fixture, recipe.nominal_wd_mm, previous)
            if plan is None:
                return
            clearance, operator, step = plan
            stage = ZStage(fixture, settings.printer.z_max, printer_travel=settings.printer.travel,
                           xy_clearance=clearance)
            camera = CameraAdapter(recipe)
            link = link_from_settings(self.main.settings) if self.main.printer.configured() else None
            self.controller = XYMappingController(
                recipe, settings, fixture, stage, camera, Path(self.main.runs_folder()) / "focusfield",
                clearance=clearance, operator=operator, step_mm=step, checks=checks, operator_confirmed=True,
                printer_state=(lambda: link.status().state) if link else (lambda: None))
            self._start_task(self.controller.run, physical=True, borrow_camera=True)
            self.controller.on_event = lambda kind, *args: self.worker.event.emit(kind, args)
            self.invalidate_preview()
            self.thread.start()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot measure optical XY mapping", str(exc))

    def start_setup(self, operation):
        if self.thread is not None:
            return
        if self.dry_run.isChecked():
            QMessageBox.warning(self, "Setup needs images", "Centering/scouting require images. Turn off Motion only; use Run dry run for a supervised motion-only Z preflight.")
            return
        simulated = self.simulate.isChecked()
        if (not self.last_preview or self.last_preview["simulated"] != simulated
                or not self.last_preview["preview_registration"]["full_field_visible"]):
            QMessageBox.warning(self, "Preview required", "Run Check chart successfully before setup motion.")
            return
        if not simulated and (self.main.thread is not None or self.main.server.is_running() or self.main.printer._busy):
            QMessageBox.warning(self, "Printer in use", "Finish other printer/calibrator operations first.")
            return
        try:
            settings = self.optical_settings(simulated=simulated)
            fixture = simulation_fixture() if simulated else settings.focusfield
            recipe = self.current_recipe(fixture=fixture)
            if recipe.pixel_format != self.last_preview.get("pixel_format"):
                raise ValueError("The capture format changed. Run Check chart again before setup motion.")
            checks = OperatorChecks(**{k: v.isChecked() for k, v in self.checks.items()})
            if not simulated:
                fixture.validate_physical()
                checks.validate()
            xy = self.xy_calibration
            if simulated:
                xy = simulation_xy_calibration(fixture)
                width, height = recipe.expected_width_px, recipe.expected_height_px
                xy = replace(xy, optical_center_px=(width/2, height/2), image_size_px=(width, height))
            limits = CenteringLimits()
            scout = None
            if operation == 'center':
                if xy is None or (not simulated and self._xy_for_centering() is None):
                    raise ValueError("Centering requires a measured XY mapping covering the optical center")
                xy.validate(fixture)
                description = (f"Center using mapping {xy.calibration_id}: at most {limits.max_iterations} XY steps, "
                    f"{limits.max_step_mm:g} mm per step, {limits.max_total_mm:g} mm total, "
                    f"{limits.speed_mm_s:g} mm/s. No Z adjustment or homing. Approve this supervised operation?")
            else:
                scout = self._scout_recipe(fixture, recipe.nominal_wd_mm, physical=not simulated)
                if scout is None:
                    return
            if operation == "center" and not simulated and QMessageBox.question(
                    self, "Approve bounded optical setup motion", description,
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            stage, camera = self.devices(recipe, fixture, settings=settings, xy=xy)
            link = link_from_settings(self.main.settings) if not simulated and self.main.printer.configured() else None
            kwargs = dict(operation=operation, operator_confirmed=not simulated, xy_calibration=xy,
                          centering_limits=limits)
            if scout:
                kwargs['scout_recipe'] = scout
            self.controller = SetupController(recipe, settings, fixture, stage, camera,
                Path(self.main.runs_folder()) / 'focusfield', checks=checks,
                printer_state=(lambda: link.status().state) if link else (lambda: None), **kwargs)
            self._start_task(self.controller.run, physical=not simulated, borrow_camera=not simulated)
            self.controller.on_event = lambda kind, *args: self.worker.event.emit(kind, args)
            self.invalidate_preview()
            self.thread.start()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot start optical setup", str(exc))

    def _scout_recipe(self, fixture, nominal_wd_mm, *, physical):
        return scout_recipe_dialog(self, fixture, nominal_wd_mm, physical=physical)

    def choose_chart(self):
        path, _ = QFileDialog.getOpenFileName(self, "Chart physical layout", self.chart.text(), "Layout (*.json)")
        if path:
            try:
                load_chart(path)
                self.chart.setText(path)
            except Exception as exc:
                QMessageBox.warning(self, "Chart", str(exc))

    def load_recipe_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Scan recipe", str(DEFAULT_RECIPE), "Recipe (*.toml)")
        if path:
            try:
                recipe = load_recipe(path)
                if recipe.pixel_format not in [self.format.itemText(i) for i in range(self.format.count())]:
                    raise ValueError("Recipe pixel format is not supported by this camera backend; choose an explicitly supported native format")
                load_chart(recipe.chart_path)
                self.apply_recipe(recipe)
            except Exception as exc:
                QMessageBox.warning(self, "Recipe", str(exc))

    def apply_recipe(self, recipe):
        self._applying_recipe = True
        try:
            self.recipe = recipe
            self.preset.setCurrentText("Measurement")
            for key, widget in self.fields.items():
                widget.setValue(getattr(recipe, key))
            self.half_span.setValue((recipe.wd_end_mm - recipe.wd_start_mm) / 2)
            try:
                centered = centered_scan_bounds(recipe.nominal_wd_mm, self.half_span.value(), recipe.step_mm)
            except ValueError:
                centered = None
            self.manual_bounds.setChecked(centered != (recipe.wd_start_mm, recipe.wd_end_mm))
            self.reverse.setChecked(recipe.reverse_alternate)
            self.format.setCurrentText(recipe.pixel_format)
            with QSignalBlocker(self.chart):
                self.chart.setText(recipe.chart_path)
            self.update_lens_label()
        finally:
            self._applying_recipe = False
        self.chart_changed()

    def generate_chart(self):
        path, selected = QFileDialog.getSaveFileName(
            self, "Save target sheet", "focus_field_chart.pdf", "A4 PDF (*.pdf);;SVG (*.svg)")
        if not path:
            return
        output = Path(path)
        if output.suffix.lower() not in {".pdf", ".svg"}:
            output = output.with_suffix(".svg" if selected.startswith("SVG") else ".pdf")
        try:
            from focusfield.generate_chart import build_parser, generate_chart
            w, h = self.field_width.value(), self.field_height.value()
            args = build_parser().parse_args(["--output", str(output), "--with-checkerboard",
                                              "--focus-distance-mm", str(self.fields["nominal_wd_mm"].value()),
                                              "--field-width", str(w), "--field-height", str(h),
                                              "--page-width", str(max(100, w+40)), "--page-height", str(max(80, h+35))])
            generate_chart(args)
            with QSignalBlocker(self.chart):
                self.chart.setText(str(output.with_name(output.stem + "_layout.json")))
            self.chart_changed()
            self.status.append(f"Target sheet saved to {output}. Print at actual size and verify the 10 mm scale.")
        except Exception as exc:
            QMessageBox.warning(self, "Chart generation", str(exc))

    def record_panel_position(self, panel):
        if self.thread or self.simulate.isChecked() or self.xy_calibration is None:
            return
        if self.main.thread is not None or self.main.server.is_running() or self.main.printer._busy:
            QMessageBox.warning(self, "Printer in use", "Finish other printer operations before reading its position.")
            return
        try:
            settings = self.optical_settings()
            fixture = settings.focusfield
            self.xy_calibration.validate(fixture)
            stage = ZStage(fixture, settings.printer.z_max, self.xy_calibration, settings.printer.travel)

            def read_position():
                try:
                    stage.open()
                    x, y, z = stage.position_xyz()
                    stage.check_xy(x, y, z)
                finally:
                    stage.close()
                return RunResult("COMPLETED", "", f"Recorded {panel} XY at {x:g}, {y:g} mm",
                                 details={"panel_position": (panel, (x, y))})

            self._start_task(read_position, physical=True, task_cancel=stage.cancelled)
            self.thread.start()
        except Exception as exc:
            QMessageBox.warning(self, "Record panel position", str(exc))

    def start_flat_calibration(self):
        if self.thread or self.simulate.isChecked() or self.dry_run.isChecked():
            return
        if self.main.thread is not None or self.main.server.is_running() or self.main.printer._busy:
            QMessageBox.warning(self, "Printer in use", "Finish other printer operations before calibration.")
            return
        try:
            settings = self.optical_settings()
            fixture = settings.focusfield
            if self.checkerboard is None or self.xy_calibration is None or "checkerboard" not in self.panel_positions:
                raise ValueError("Select the combined layout, load an XY mapping and record the checkerboard position")
            self.xy_calibration.validate(fixture)
            recipe = replace(self.current_recipe(fixture=fixture), lens_calibration=None)
            if recipe.pixel_format == "RGB8":
                raise ValueError(LENS_NEEDS_RAW)
            recipe.validate_fixture(fixture, settings.printer.z_max)
            checks = OperatorChecks(**{key: widget.isChecked() for key, widget in self.checks.items()})
            checks.validate()
            transfer = " and then to the recorded MTF chart position" if "mtf" in self.panel_positions else ""
            if QMessageBox.question(
                    self, "Approve calibration motion",
                    "With the sheet taped flat and the lens focus fixed, allow the printer to move around the "
                    f"checkerboard{transfer}?\n\n"
                    f"Calibration uses the selected {recipe.wd_start_mm:g}–{recipe.wd_end_mm:g} mm distance range. "
                    "Confirm clearance along the full XY path and across that Z range.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            stage, camera = self.devices(recipe, fixture, settings=settings, xy=self.xy_calibration)
            link = link_from_settings(self.main.settings) if self.main.printer.configured() else None
            self.controller = FlatCalibrationController(
                recipe, settings, fixture, stage, camera, Path(self.main.runs_folder()) / "focusfield",
                checks=checks, operator_confirmed=True, panel_positions=dict(self.panel_positions),
                xy_calibration=self.xy_calibration, printer_state=(lambda: link.status().state) if link else (lambda: None))
            self.invalidate_preview()
            self._start_task(self.controller.run, physical=True, borrow_camera=True)
            self.controller.on_event = lambda kind, *args: self.worker.event.emit(kind, args)
            self.thread.start()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot start lens calibration", str(exc))

    def start_scan(self, *, use_scout=False):
        if self.thread is not None:
            return
        simulated = self.simulate.isChecked()
        if not simulated and (self.main.thread is not None or self.main.server.is_running() or self.main.printer._busy):
            QMessageBox.warning(self, "Printer in use", "Close the calibrator and finish other printer operations first.")
            return
        try:
            if use_scout and not self.scout_proposal:
                return
            dry_run = self.dry_run.isChecked()
            settings = self.optical_settings(simulated=simulated)
            fixture = simulation_fixture() if simulated else settings.focusfield
            recipe = self.current_recipe(fixture=fixture, use_scout=use_scout)
            chart = load_chart(recipe.chart_path)
            recipe.validate_fixture(fixture, settings.printer.z_max, simulation=simulated, dry_run=dry_run)
            checks = OperatorChecks(**{k: v.isChecked() for k, v in self.checks.items()})
            if not simulated:
                checks.validate(dry_run)
                if not dry_run and self.preset.currentIndex() == 1 and recipe.pixel_format == "RGB8":
                    raise ValueError("Select a verified native pixel format for Measurement, or choose Quick check.")
                if not dry_run and self.preset.currentIndex() == 1 and "checkerboard" in chart:
                    if recipe.lens_calibration is None or not (self.last_preview and self.last_preview.get(
                            "preview_registration", {}).get("full_field_visible")):
                        raise ValueError("Calibrate the lens and pass Check chart before the combined-target scan")
                nominal = (f"Separate measurement at {recipe.nominal_wd_mm:g} mm is required."
                           if recipe.separate_nominal_plane_required else
                           f"The sweep includes the requested {recipe.nominal_wd_mm:g} mm plane.")
                operation = "motion-only dry run" if dry_run else f"{self.preset.currentText()} image scan"
                capture = "" if dry_run else (f"\n{recipe.pixel_format} · {recipe.exposure_us:g} µs exposure "
                                               f"· {recipe.gain:g} gain")
                if QMessageBox.question(self, "Approve optical scan motion",
                        f"Run supervised {operation}?\n{self.scan_summary(recipe, dry_run)}{capture}\n"
                        f"Step {recipe.step_mm:g} mm · Absolute WD uncertainty {fixture.wd_uncertainty_mm:g} mm.\n{nominal}",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            stage, camera = self.devices(recipe, fixture, settings=settings, motion_only=dry_run)
            # Construct PrusaLink from QSettings on the GUI thread; only network I/O runs in worker.
            link = link_from_settings(self.main.settings) if not simulated and self.main.printer.configured() else None
            self.controller = ScanController(recipe, settings, fixture, stage, camera,
                Path(self.main.runs_folder()) / "focusfield", checks=checks, dry_run=self.dry_run.isChecked(),
                operator_confirmed=not simulated,
                setup_provenance=dict(history=self.setup_history,
                                      scout_proposal=({**self.scout_proposal, 'approved': not simulated and not dry_run}
                                                      if use_scout else None),
                                      operator_approved_fine_scan=use_scout and not simulated and not dry_run),
                printer_state=(lambda: link.status().state) if link else (lambda: None))
            if not dry_run:
                self.controller.light = self._light_target(simulated)
                if self.controller.light:
                    self.controller.ring = self._led_ring(self.controller.cancel.is_set)
            self.last_preview = None
            self._chart_check_state = None
            self._start_task(self.controller.run, physical=not simulated, borrow_camera=not simulated and not dry_run)
            self.controller.on_event = lambda kind, *args: self.worker.event.emit(kind, args)
            self.thread.start()
        except Exception as exc:
            QMessageBox.warning(self, "Cannot start optical scan", str(exc))

    def check_preview(self, *, purpose="mtf"):
        if self.thread or self.dry_run.isChecked():
            return
        simulated = self.simulate.isChecked()
        if not simulated and (self.main.thread is not None or self.main.server.is_running() or self.main.printer._busy):
            QMessageBox.warning(self, "Devices in use", "Finish other printer/calibrator operations first.")
            return
        try:
            if not simulated:
                self.fixture_profile = self.optical_settings().focusfield
            fixture = self.fixture_profile if not simulated else simulation_fixture()
            recipe = replace(self.recipe, chart_path=self.chart.text(), pixel_format=self.capture_format(fixture),
                             lens_calibration=None if simulated else self.recipe.lens_calibration,
                             exposure_us=self.fields["exposure_us"].value(), gain=self.fields["gain"].value())
            chart = load_chart(recipe.chart_path)
            if simulated:
                stage, camera = self.devices(recipe, simulation_fixture())
            else:
                camera = CameraAdapter(recipe)
            cancel = threading.Event()
            if hasattr(camera, 'cancel'):
                camera.cancel = cancel
            xy = self._xy_for_centering() if not simulated else None
            calibrated_center = xy.optical_center_px if xy else None
            check_root = None if simulated else Path(self.main.runs_folder()) / "focusfield"
            light = self._light_target(simulated) if purpose != "framing" else None
            ring = self._led_ring(cancel.is_set) if light else None
            def preview():
                nonlocal recipe
                from focusfield.chart import register_capture, edge_rois, preview_marker_corners
                try:
                    check_cancel(cancel)
                    camera.open()
                    check_cancel(cancel)
                    light_note = ""
                    if light is not None and hasattr(camera, "set_exposure"):
                        lighting = adjust(camera, light, ring, check_abort=lambda: check_cancel(cancel),
                                          on_frame=lambda c: self.worker.event.emit("frame", (c.metadata, c.pixels)))
                        recipe = replace(recipe, exposure_us=lighting["exposure_us"])
                        self.worker.event.emit("lighting", (lighting,))
                        light_note = describe(lighting) + " "
                    camera.fresh()
                    check_cancel(cancel)
                    capture = camera.capture().validate()
                    check_cancel(cancel)
                    self.worker.event.emit("frame", (capture.metadata, capture.pixels))
                    if purpose == "framing":
                        check_cancel(cancel)
                        return RunResult("COMPLETED", "", "Target preview captured. Adjust the target and lens before continuing.")
                    if purpose == "checkerboard":
                        corners = checkerboard_corners(capture, chart["checkerboard"])
                        check_cancel(cancel)
                        return RunResult("COMPLETED", "", f"{light_note}Detected {len(corners)} checkerboard corners.",
                                         details={"setup_preview": {"checkerboard_corners_px": corners},
                                                  "image_size_px": (capture.pixels.shape[1], capture.pixels.shape[0])})
                    height, width = capture.pixels.shape[:2]
                    sample_format = capture.metadata["pixel_format"]
                    native_format = capture.metadata.get("native_pixel_format", sample_format)
                    frame_info = f"Camera {capture.metadata['camera_serial']} · {width} × {height} px · {sample_format}"
                    if native_format != sample_format:
                        frame_info += f" ({native_format} transport)"
                    printer_wd, printer_reference = ((fixture.wd_for_z(stage.position()), None) if simulated else
                        _preview_printer_wd(fixture, capture.metadata["camera_serial"], cancel))
                    check_cancel(cancel)
                    comparison = dict(printer_wd=printer_wd, printer_reference=printer_reference, simulated=simulated,
                                      pixel_format=capture.metadata["pixel_format"])
                    try:
                        registration, gray, _ = register_capture(capture, chart, recipe, optical_center_px=calibrated_center,
                                                                refine_optical_corners=recipe.optical_refine_corners)
                    except ValueError as exc:
                        saved = "" if simulated else _save_failed_check(check_root, capture, chart, recipe, str(exc))
                        verification = verify_working_distance(chart, recipe, None, registration_failure=str(exc), **comparison)
                        if not simulated and recipe.lens_calibration is None:
                            messages = [frame_info]
                            evidence = {}
                            if "checkerboard" in chart:
                                try:
                                    corners = checkerboard_corners(capture, chart["checkerboard"])
                                except ValueError:
                                    messages.append("Checkerboard not in view. Center the checkerboard panel for XY mapping.")
                                else:
                                    evidence["checkerboard_corners_px"] = corners.tolist()
                                    messages.append(f"Detected {len(corners)} checkerboard corners. "
                                                    "Center the checkerboard at the nominal working distance to measure XY.")
                            check_cancel(cancel)
                            if not evidence:
                                markers = preview_marker_corners(capture, chart, fixture.lens_focal_mm,
                                                                 fixture.pixel_size_um, check_abort=lambda: check_cancel(cancel))
                                if markers:
                                    ids = ", ".join(map(str, sorted(markers)))
                                    messages.append(f"MTF markers visible in the uncalibrated preview: {ids}.")
                                if sorted(markers) == chart["aruco_ids"]:
                                    evidence["marker_corners_px"] = markers
                            if evidence:
                                messages.append("Setup preview only. Recheck the MTF panel with a measured lens profile.")
                                return RunResult("COMPLETED", "", "\n".join([*messages, _working_distance_message(verification)]),
                                                 details=dict(setup_preview=evidence))
                            if len(messages) > 1:
                                return RunResult("FAILED", "", f"{frame_info}. {exc}\n" +
                                                 "\n".join(messages[1:]) + "\n" + _working_distance_message(verification))
                        return RunResult("FAILED", "", f"{light_note}{frame_info}. {exc}{saved}\n{_working_distance_message(verification)}")
                    verification = verify_working_distance(chart, recipe, registration, **comparison)
                    h, error = registration.pop('homography'), registration['reprojection_rms_px']
                    project_chart = registration.pop("project_chart")
                    local_count = 0
                    for square in chart["slanted_squares"]:
                        check_cancel(cancel)
                        try:
                            local_count += len(edge_rois(gray, h, square, project_chart=project_chart))
                        except ValueError:
                            pass
                    message = (f"{light_note}All four chart markers detected; {local_count} local edges. "
                               f"Marker reprojection RMS {error:.2f} sensor pixels. "
                               f"Lens correction {'on' if registration['lens_corrected'] else 'off'}. "
                               f"{frame_info}. "
                               f"Chart-center error {registration['center_error_px']} sensor pixels "
                               f"relative to {'calibrated optical center' if calibrated_center else 'image midpoint (diagnostic only)'}. "
                               f"\n\n{_working_distance_message(verification, chart)}")
                    check_cancel(cancel)
                    return RunResult("COMPLETED", "", message, details=dict(preview_registration=registration,
                        optical_distance=verification,
                        simulated=simulated, camera_serial=capture.metadata["camera_serial"],
                        image_size_px=(capture.pixels.shape[1], capture.pixels.shape[0]),
                        pixel_format=capture.metadata["pixel_format"]))
                except InterruptedError as exc:
                    return RunResult("ABORTED", "", str(exc))
                finally:
                    camera.close()
            self.last_preview = None
            self._chart_check_state = "running"
            self._start_task(preview, physical=not simulated, borrow_camera=not simulated, task_cancel=cancel)
            self.thread.start()
        except Exception as exc:
            self._chart_check_state = "failed"
            self.status.append(f"FAILED · {exc}")
            self.update_controls()
            QMessageBox.warning(self, "Preview", str(exc))

    def _light_target(self, simulated):
        if simulated or not self.auto_light.isChecked():
            return None
        return LightTarget.from_settings(self.optical_settings().lighting)

    def _led_ring(self, cancelled):
        lighting = getattr(getattr(self.main, "photo", None), "lighting", None)
        if lighting is None:
            return None
        return _LedRing(lighting, lambda pct, reply: self.worker.event.emit("led", (pct, reply)), cancelled)

    def _check_hardware_available(self):
        if self.main is not None:
            reason = self.main.focusfield_task_blocker(self)
            if reason:
                raise RuntimeError(reason)

    def _start_task(self, work, *, physical=False, borrow_camera=False, task_cancel=None):
        if physical:
            self._check_hardware_available()
        if borrow_camera and self.main.photo.release() is False:
            raise RuntimeError(PENDING_MESSAGE)
        self._borrowed_camera = borrow_camera
        self._task_cancel = task_cancel or threading.Event()
        self.thread = QThread(self)
        self.worker = OpticalWorker(work)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.event.connect(self.on_event, Qt.QueuedConnection)
        self.worker.finished.connect(self.finished, Qt.QueuedConnection)
        self.worker.finished.connect(self.thread.quit, Qt.DirectConnection)
        self.worker.finished.connect(self.worker.deleteLater)
        self.hardware_active = physical
        if physical:
            self.hardwareActivityChanged.emit(True)
        self.setup.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.preview_btn.setEnabled(False)
        self.reanalyze_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.update_controls()
        self.status.clear()
        self.progress.hide()

    @Slot(str, object)
    def on_event(self, kind, args):
        if kind == "state":
            if args[0] not in ("COMPLETED", "FAILED", "ABORTED"):       # finished() reports the end
                self.status.append(f"{args[0]} {args[1]}".strip())
        elif kind == "progress":
            self.progress.setRange(0, args[1])
            self.progress.setValue(args[0])
            self.progress.show()
        elif kind == "led":
            brightness, reply = args
            lighting = self.main.photo.lighting
            reply(lighting.use_setting(lighting.color, brightness, owner="camera"))
        elif kind == "lighting":
            # The chart check it belongs to stays valid: it was made with this exposure.
            with QSignalBlocker(self.fields["exposure_us"]):
                self.fields["exposure_us"].setValue(args[0]["exposure_us"])
        elif kind == "frame":
            record, array = args
            if record.get("camera_serial") and record["camera_serial"] != "SIMULATED":
                self.last_camera_serial = str(record["camera_serial"])
            if array.dtype != np.uint8:
                array = np.ascontiguousarray(array / (2**record["bit_depth"]-1) * 255, dtype=np.uint8)
            self.preview.set_image(to_qimage(np.ascontiguousarray(array)))

    def _shows_live_feed(self):
        """Live frames only between tasks, for the real camera, while the preview can be seen."""
        return (self.thread is None and not self._borrowed_camera and not self.simulate.isChecked()
                and self.preview.isVisible())

    @Slot(object)
    def on_live_frame(self, array):
        if self._shows_live_feed():
            self.preview.set_image(to_qimage(array))

    @Slot(bool, str)
    def on_live_state(self, connected, message):
        if not connected and self._shows_live_feed():
            self.preview.clear_image(IDLE_TEXT)

    @Slot(object)
    def finished(self, result):
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = self.worker = self.controller = None
        self._analysis_cancel = None
        self._task_cancel = None
        if self.hardware_active:
            self.hardware_active = False
            self.hardwareActivityChanged.emit(False)
        if self._borrowed_camera:
            self._borrowed_camera = False
            self.main.photo.resume()
        self.setup.setEnabled(True)
        self.reanalyze_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.progress.hide()
        self.last_state = result.state
        if result.path:
            self.run_path = Path(result.path)
            if (self.run_path / "report.html").is_file():
                self.report_path = self.run_path / "report.html"
                self.report_btn.setEnabled(True)
                self.results.set_expanded(True)
        path_message = f"\nRun folder {result.path}" if result.path else ""
        self.status.append(f"{result.state} · {result.message}{path_message}")
        if result.state == "COMPLETED" and "xy_calibration" in result.details:
            self.set_xy_calibration(result.details["xy_calibration"])
        if result.state == "COMPLETED" and "panel_position" in result.details:
            panel, xy = result.details["panel_position"]
            self.panel_positions[panel] = xy
        if result.state != "ABORTED" and "lens_calibration" in result.details:
            self.set_lens_calibration(result.details["lens_calibration"])
            if result.state != "COMPLETED":
                self.status.append(f"Lens profile saved to {result.details['lens_path']}. Recheck the MTF chart before running.")
        if result.state == 'COMPLETED' and 'preview_registration' in result.details:
            self.last_preview = result.details
        if self._chart_check_state == "running":
            self._chart_check_state = ("setup" if "setup_preview" in result.details else
                                       "failed" if result.state == "FAILED" else None)
        if result.path and (Path(result.path) / 'setup_result.json').is_file() and result.state == 'COMPLETED':
            manifest = json.loads((Path(result.path) / 'manifest.json').read_text(encoding='utf-8'))
            details = manifest['setup_result']
            self.setup_history.append(dict(path=result.path, operation=manifest['operation'], result=details))
            if manifest['operation'] == 'scout':
                self.status.append(details['reasoning'] + f". Absolute WD uncertainty {details['absolute_wd_uncertainty_mm']:g} mm.")
                nominal_message = details.get('nominal_plane_message', '')
                if nominal_message:
                    self.status.append(nominal_message)
                self.scout_proposal = dict(path=result.path, **details)

        advice = result.details.get("focus_range") or {}
        if advice.get("message"):
            self.status.append(advice["message"])
        self.update_controls()
        if advice.get("suggested_recipe") and not self.simulate.isChecked():
            QTimer.singleShot(0, lambda: self.offer_range(advice))
        if (self.auto_review_calibration and result.state == "COMPLETED" and "lens_path" in result.details
                and "preview_registration" in result.details and self.start_btn.isEnabled()):
            QTimer.singleShot(0, self.start_scan)
        self.after_task_finished(result)

    def offer_range(self, advice):
        """Ask whether to use the sweep proposed towards the sharper side. Nothing moves."""
        if self.thread is not None:
            return
        if QMessageBox.question(self, "Sharper focus outside this sweep",
                                f"{advice['message']}\n\nUse this sweep? Nothing moves yet. Do a motion-only dry run "
                                "for the new range, then check the chart and review the scan.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes:
            self.use_range(advice["suggested_recipe"])

    def use_range(self, values):
        old = self.scan_bounds()
        self.manual_bounds.setChecked(True)
        widgets = [self.fields[key] for key in ("wd_start_mm", "wd_end_mm", "step_mm")]
        blockers = [QSignalBlocker(widget) for widget in widgets]
        for key in ("wd_start_mm", "wd_end_mm", "step_mm"):
            self.fields[key].setValue(values[key])
        del blockers
        if values["wd_start_mm"] < old[0] - 1e-6 or values["wd_end_mm"] > old[1] + 1e-6:
            self.checks["collision_free_dry_run"].setChecked(False)      # it covered the old range
        self.range_changed()

    def after_task_finished(self, result):
        """React to a result after the GUI-thread worker cleanup."""

    def stop(self):
        if self.controller:
            self.controller.stop()
        if self._analysis_cancel:
            self._analysis_cancel.set()
        if self._task_cancel:
            self._task_cancel.set()
        self.status.append("STOP requested; waiting for any current camera call to return before cleanup (frame timeout 5 s)")

    def reanalyze(self, path=None):
        if self.thread is not None:
            return
        path = str(path) if path else QFileDialog.getExistingDirectory(
            self, "Select optical run folder", str(Path(self.main.runs_folder()) / "focusfield"))
        if not path:
            return
        try:
            manifest = json.loads((Path(path) / "manifest.json").read_text(encoding="utf-8"))
            if manifest.get('operation') in {'center', 'scout'}:
                raise ValueError("This is a setup log. Inspect setup_result.json and manifest.json; acquire a fine scan for field analysis.")
            partial = manifest["state"] != "COMPLETED"
            if partial and QMessageBox.question(self, "Partial run", "Analyze this incomplete run with explicit partial-data flags?") != QMessageBox.Yes:
                return
            self._analysis_cancel = threading.Event()
            cancel = self._analysis_cancel
            def analyze():
                summary = analyze_run(path, allow_partial=partial, should_abort=cancel.is_set,
                                      on_progress=lambda *args: self.worker.event.emit("progress", args))
                return RunResult("COMPLETED", path, f"{summary['focus_result']['headline']}.",
                                 summary['acquisition_complete'], summary['analysis_complete'], summary['measurement_valid'],
                                 dict(focus_range=summary.get("focus_range"), focus_result=summary["focus_result"]))
            self._start_task(analyze)
            self.thread.start()
        except Exception as exc:
            QMessageBox.warning(self, "Analysis", str(exc))

    def open_report(self):
        if self.report_path and self.report_path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.report_path.resolve())))

    def shutdown(self):
        if self.thread:
            self.stop()
            # Keep the event loop alive until finished() owns thread cleanup.
            return False
        return True
