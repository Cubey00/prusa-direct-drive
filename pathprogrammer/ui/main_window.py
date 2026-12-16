"""Main window: print plates, printer and calibration | Foto control + model preview + model control
(folded) | points (folded), force graph and run controls."""
import copy
import json
import math
import re
import time
from datetime import datetime
from collections import deque
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QLabel,
                               QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                               QSplitter, QTabWidget, QVBoxLayout, QWidget)

from .activity_panel import ActivityPanel
from .collapsible import CollapsibleBox
from .led_ring_controls import PENDING_MESSAGE
from .photo_panel import PhotoPanel
from .measure_box import MeasureBox
from .printer_controls import PrinterControls
from .. import acquisition, indentation, measure, run_folder, run_manifest, run_status, tactile_mnist
from ..mnist_grid import write_grid_contact_sheet
from .dock_settings import DockXDialog
from .sensor_offset import SensorOffsetDialog, offset_text
from .dock_question import ask_sensor_place, save_place
import dock
import machine_settings
import printer_watch

from .. import calibration, config, program as prog_mod
from ..executor import ExecutorWorker
from ..face_render import ShadedTopRenderer
from ..hardware import PrinterHardware, SimHardware
from ..ipc import CalibratorServer, MANUAL_JOG
from ..model_io import Orientation, face_size, load_model, oriented_mesh
from ..program import Program, RunSettings, TouchMode
from .face_view import FaceView
from .calibration_wizard import HOME_LABEL, CalibrationWizard
from .auto_calibration import AutoCalibration
from ..ipc import GUARD_STATUS
from .left_panel import LeftPanel
from .plates_panel import PlatesPanel
from .printer_box import PrinterBox, link_from_settings
from .notify_dialog import Notifier
from .point_model import PointTableModel
from .point_table import PointTable
from .force_graph import ForceGraph
from .run_controls import RunControls
from .run_settings import RunSettingsBox
from .guided_focusfield_panel import GuidedFocusFieldPanel
from .sensor_profiles import SensorProfiles
from .guided_repeatability_panel import GuidedRepeatabilityPanel
from .repeatability_panel import RepeatabilityPanel

PREVIEW_HEIGHT = 130       # px: the model preview under the camera image stays small


def _dumps_with_compact_traces(data):
    """procedure.json text: indented, but each force trace's samples on one line (thousands of rows,
    indented they would make the file many times larger). Strict JSON (no NaN)."""
    traces = []

    def strip(value):
        if isinstance(value, dict):
            out = {k: strip(v) for k, v in value.items()}
            if isinstance(value.get("samples"), list) and "columns" in value:
                out["samples"] = f"@@TRACE_{len(traces)}@@"
                traces.append(value["samples"])
            return out
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    text = json.dumps(strip(data), indent=2, allow_nan=False)
    for i, rows in enumerate(traces):
        text = text.replace(f'"@@TRACE_{i}@@"', json.dumps(rows, separators=(",", ":"), allow_nan=False), 1)
    return text


class MainWindow(QMainWindow):
    calibratorMessage = Signal(dict)      # crosses from the IPC thread to the UI thread

    def __init__(self, settings=None):
        super().__init__()
        self.setWindowTitle("Touch path programmer")
        self.settings = settings or QSettings("TUDelft", "pathprogrammer")
        self.program = Program()
        self.model = None                 # LoadedModel
        self.orientation = Orientation()
        self.mesh = None                  # oriented mesh
        self.transform = None
        self.renderer = ShadedTopRenderer()
        self._render_cache = {}
        self.thread = self.worker = None
        self.wizard = None                # 'Start calibration' window, made on first use
        self.model_path = None            # file the current model was opened from

        self.points = PointTableModel(self.program.points)
        self.left = LeftPanel()
        self.plates = PlatesPanel(self.settings)
        self.printer = PrinterBox(self._selected_plate, self.settings)
        printer_watch.start_usb_watch()   # USB plug/unplug of the printer into the serial log
        self.view = FaceView(self.points)
        self.table = PointTable(self.points)
        self.run = RunControls()
        self.run_settings = RunSettingsBox()
        self.graph = ForceGraph()
        self._printer_ready = None  # helper startup is separate from the printer USB handshake
        self._live_force = deque(maxlen=300)   # calibrator's force stream: 30 s at 10/s
        self._force_samples = deque(maxlen=300)    # the same with host times (acquisition.Sample)
        # every load cell sample the calibrator sent (t perf_counter, tared g, raw): the parts' force
        # traces in procedure.json; a few minutes even at a fast metrics rate
        self._force_trace = deque(maxlen=self.TRACE_KEEP)
        self._force_tares = deque(maxlen=1000)     # (t, raw zero) each time the calibrator's tare changed
        self._move_ended_at = None        # acquisition.now() when the last touch_done / goto_done came
        self._last_touch_z = None         # z of the last touch_done (the calibrator's M114 after the stop)
        self._last_touch_z_source = None  # touch_done z_source: M114, or the streamed Z when M114 failed
        self.graph.set_source(self._live_source)
        self.photo = PhotoPanel(self.settings)
        self.measure = MeasureBox()
        self.activity = ActivityPanel()   # the one place that says what the printer / the app is doing
        self._pending_goto = None         # goto for Measure, sent once the calibrator says hello
        self._pending_dock = None         # "dock_pickup" / "dock_park", sent once the calibrator says hello
        self._after_rehome = None         # what follows 'Home X/Y' (home_xy_now)
        self._camera_waits = []           # [who, then, alive]: runs waiting for the camera to come back
        self._after_park = None           # start the upload once the head is parked (before a print)
        self._measuring = None            # label of the Measure move under way
        self._needs_home = True           # X/Y position unknown until the calibrator homed them
        self._benchmark_plate = False
        self._benchmark_plan = None
        self._benchmark_stopped = False
        self._hover_target = None
        self._hovering = False            # the sensor hovers above the point (nothing moved since)
        self._contact = None              # first touch reference, raw Z travel and most recent settled force
        self._proc = None                 # 'Do whole measuring procedure' under way: its state (dict)
        self._seq = None                  # 'Print and measure' under way: its state (dict)
        self._timeout_token = 0           # only the newest Measure timeout counts
        self._last_touch_status = None    # status of the last touch_done (ok / limit / ...)
        self._point_index = None          # Measure: index of the part the sensor was last sent to (reached)
        self._target_index = 0
        self._running_row = None
        self.view.set_selection_model(self.table.selection_model())
        self.run_settings.set_settings(self.program.settings)

        # centre: Foto control, a small model preview and the (folded) model controls
        centre = QWidget()
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(4, 4, 4, 4)
        cl.addWidget(self.photo, 1)          # the camera image gets all the height left over
        # the model preview and its controls fold away together ("Model", remembered per laptop)
        model_all = QWidget()
        vl = QVBoxLayout(model_all)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(self.view, 1)
        self.view.setMinimumHeight(PREVIEW_HEIGHT)
        self.view.setMaximumHeight(PREVIEW_HEIGHT)   # small: only to see which plate/face is open
        model_ctl = QWidget()
        mcl = QVBoxLayout(model_ctl)
        mcl.setContentsMargins(6, 0, 6, 6)
        ctl = QGridLayout()
        self.rot_btns = {}
        for key, text, r, c in (("up", "^", 0, 2), ("left", "<", 1, 1), ("spin", "rotate", 1, 2),
                                ("right", ">", 1, 3), ("down", "v", 2, 2)):
            b = QPushButton(text)
            b.setFixedWidth(70)
            ctl.addWidget(b, r, c)
            self.rot_btns[key] = b
            b.clicked.connect(lambda _=False, k=key: self.rotate(k))
        fit = QPushButton("Fit view")
        fit.clicked.connect(self.view.fit)
        ctl.addWidget(fit, 2, 0)
        ctl.setColumnStretch(4, 1)
        ctl.addWidget(self.run_settings, 0, 5, 3, 1)
        hint = QLabel("Click the face to add a point, drag to move it. Wheel zooms, middle-drag pans.")
        hint.setStyleSheet("color: gray;")
        mcl.addLayout(ctl)
        mcl.addWidget(hint)
        mcl.addWidget(self.left)
        self.model_control_box = CollapsibleBox("Model control", model_ctl, expanded=False,
                                                settings=self.settings, key="ui/model_control_open")
        vl.addWidget(self.model_control_box)
        self.model_box = CollapsibleBox("Model", model_all, expanded=True,
                                        settings=self.settings, key="ui/model_open")
        cl.addWidget(self.model_box)

        # right: points (folded), force graph, run controls
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(4, 4, 4, 4)
        self.table.title_label.hide()
        self.points_box = CollapsibleBox("Points in ascending order", self.table, expanded=False,
                                         settings=self.settings, key="ui/points_open")
        rl.addWidget(self.points_box)
        self.measure.setTitle("")
        self.measure_box = CollapsibleBox("Measure", self.measure, expanded=True,
                                          settings=self.settings, key="ui/measure_open")
        rl.addWidget(self.measure_box)
        rl.addWidget(self.activity, 1)
        rl.addWidget(self.graph, 1)
        run_box = QWidget()
        run_box.setObjectName("runBox")
        run_box.setStyleSheet("QWidget#runBox { background: #ffffff; border: 1px solid #dde2ea; "
                              "border-radius: 8px; }")
        QVBoxLayout(run_box).addWidget(self.run)
        rl.addWidget(run_box)

        # left: print plates, printer, calibration
        left_col = QWidget()
        lcl = QVBoxLayout(left_col)
        lcl.setContentsMargins(4, 4, 4, 4)
        lcl.addWidget(self.plates)
        lcl.addWidget(self.printer)
        lcl.addWidget(self.left.cal_box)
        lcl.addStretch()
        left_scroll = QScrollArea()
        left_scroll.setWidget(left_col)
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Keep the controls within the viewport even when the vertical scrollbar is shown.
        left_scroll.setMinimumWidth(left_col.minimumSizeHint().width()
                                    + left_scroll.verticalScrollBar().sizeHint().width()
                                    + 2 * left_scroll.frameWidth())
        # the right column scrolls too: squeezed into a low window, Qt would otherwise flatten the
        # Measure settings (spin boxes) until they can no longer be read
        right_scroll = QScrollArea()
        right_scroll.setWidget(right)
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QScrollArea.NoFrame)       # too narrow: a horizontal scroll bar, no clipping
        split = QSplitter(Qt.Horizontal)
        for w in (left_scroll, centre, right_scroll):
            split.addWidget(w)
        split.setCollapsible(0, False)
        split.setCollapsible(2, False)
        split.setSizes([430, 760, 430])
        self.sensor_profiles = SensorProfiles(machine_settings.load().path)
        self.guided_focusfield = GuidedFocusFieldPanel(self)
        self._focusfield_panels = [self.guided_focusfield]
        self.guided_focusfield.hardwareActivityChanged.connect(self._optical_activity)
        for panel in self._focusfield_panels:
            self.sensor_profiles.changed.connect(panel.sync_sensor_profile)
            panel.sync_sensor_profile(bool(self.sensor_profiles.active))
        self.guided_focusfield.open_start()
        self.repeatability = RepeatabilityPanel(
            self.runs_folder, self._prepare_repeatability,
            printer_link=lambda: link_from_settings(self.settings) if self.printer.configured() else None,
            settings=self.settings, profiles=self.sensor_profiles, lighting=self.photo.lighting,
            profiles_busy=lambda: any(panel.thread is not None for panel in self._focusfield_panels),
        )
        self.repeatability.activeChanged.connect(
            lambda active: self._repeatability_activity(active, self.repeatability))
        self.guided_repeatability = GuidedRepeatabilityPanel(
            self.runs_folder, lambda simulate: self._prepare_repeatability(simulate, camera=True),
            printer_link=lambda: link_from_settings(self.settings) if self.printer.configured() else None,
            settings=self.settings, profiles=self.sensor_profiles, lighting=self.photo.lighting,
            profiles_busy=lambda: any(panel.thread is not None for panel in self._focusfield_panels),
        )
        self.guided_repeatability.activeChanged.connect(
            lambda active: self._repeatability_activity(active, self.guided_repeatability))
        jog = self.guided_repeatability.jog
        jog.connection_requested.connect(self._toggle_manual_connection)
        jog.jog_requested.connect(self._manual_jog)
        jog.stop_requested.connect(self._stop_manual_jog)
        self.photo.frameReady.connect(self.guided_repeatability.on_live_frame)
        self.photo.stateChanged.connect(self.guided_repeatability.on_live_state)
        self._close_after_repeatability = False
        self._repeatability_camera = False
        self._repeatability_physical = False
        self.printer_controls = PrinterControls()
        self._printer_controls_open = False
        self._jogging_tab_open = None       # the tab with jog buttons in front, or None
        self.printer_controls.connection_requested.connect(self._toggle_manual_connection)
        self.printer_controls.jog_requested.connect(self._manual_jog)
        self.printer_controls.stop_requested.connect(self._stop_manual_jog)

        tabs = QTabWidget()
        tabs.addTab(split, "Print, calibration & touch")
        tabs.addTab(self.repeatability, "Positioning Repeatability")
        tabs.addTab(self.guided_repeatability, "Positioning Repeatability (Guided)")
        tabs.addTab(self.guided_focusfield, "Camera focus")
        tabs.addTab(self.printer_controls, "Printer Controls")
        tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(tabs)

        # wiring
        # every status goes to the Printer activity box (the labels it replaces stay as data, hidden)
        _measure_status = self.measure.set_status

        def measure_status(text, level="info"):
            _measure_status(text, level)
            self.activity.report("Measure", text, level)
        self.measure.set_status = measure_status
        self.measure.status.hide()
        self.left.auto_status.hide()
        self.printer.state_label.hide()
        self.printer.state_label.textSet.connect(self.activity.set_job)
        self.left.open_btn.clicked.connect(self.open_model_dialog)
        self.left.save_folder_btn.clicked.connect(self.choose_save_folder)
        self.left.runs_folder_btn.clicked.connect(self.choose_runs_folder)
        self.left.calib_btn.clicked.connect(self.start_calibration)
        self.autocal = AutoCalibration(self)
        self.left.auto_btn.clicked.connect(lambda: self.start_auto_calibration(all_three=True))
        self.left.auto_two_btn.clicked.connect(lambda: self.start_auto_calibration(all_three=False))
        self.autocal.statusChanged.connect(self._auto_status)
        self.autocal.finished.connect(self._auto_finished)
        self.photo.frameGrabbed.connect(self.autocal.on_frame)
        for box in (self.left.auto_cone_a, self.left.auto_cone_b):
            box.currentIndexChanged.connect(lambda *_: self.settings.setValue(
                "calibration/auto_cones", f"{self.left.auto_cone_a.currentData()},{self.left.auto_cone_b.currentData()}"))
        saved = str(self.settings.value("calibration/auto_cones", "F1,F2")).split(",")
        for box, name in zip((self.left.auto_cone_a, self.left.auto_cone_b), saved):
            i = box.findData(name)
            if i >= 0:
                box.setCurrentIndex(i)
        self.left.offset_btn.clicked.connect(self.edit_sensor_offset)
        self.measure.hover_btn.clicked.connect(lambda: self.hover_above_point(0))
        self.measure.touch_btn.clicked.connect(self.creep_to_object)
        self.measure.step_btn.clicked.connect(self.press_deeper)
        self.measure.next_btn.clicked.connect(self.next_point)
        self.measure.proc_btn.clicked.connect(self.start_procedure)
        self.measure.preview_btn.clicked.connect(self.preview_benchmark)
        self.measure.protocol.currentIndexChanged.connect(self._invalidate_benchmark_plan)
        for w in (self.measure.random_count, self.measure.random_seed, self.measure.grid_rows,
                  self.measure.grid_columns, self.measure.grid_pitch, self.measure.bed_margin, self.measure.z_uncertainty,
                  self.measure.xy_uncertainty):
            w.valueChanged.connect(self._invalidate_benchmark_plan)
        # not connect(self.pickup_sensor): clicked(bool) would pass False as ask and skip the
        # "is it back in its holder?" question, and the calibrator then refused the pickup
        self.measure.pickup_btn.clicked.connect(lambda: self.pickup_sensor(ask=True))
        self.measure.dock_x_btn.clicked.connect(self.edit_dock_x)
        self.left.home_xy_btn.clicked.connect(lambda: self.home_xy_now(ask=True))
        self.measure.set_dock_state(dock.state())
        self.printer.before_print = self._park_before_print
        self.notifier = Notifier(self.settings, self)
        self.notifier.failed.connect(lambda e: self.measure.set_status(f"Phone notification not sent: {e}", "error"))
        self.photo.stateChanged.connect(self._on_camera_state)
        self.printer.print_measure_btn.clicked.connect(self.print_and_measure)
        self.printer.home_measure_btn.clicked.connect(self.home_and_measure)
        self.printer.printUploaded.connect(self._seq_uploaded)
        self.printer.statusReady.connect(self._seq_status)
        self.photo.photoSaved.connect(self._procedure_capture_done)   # before _on_procedure_photo
        self.photo.photoSaved.connect(self._on_procedure_photo)
        self._ended_runs = {}
        self.photo.photoSaved.connect(self._late_procedure_photo)
        self._load_procedure_settings()
        self.measure.indentation_mode.currentIndexChanged.connect(self._save_indentation_mode)
        for w in (self.measure.max_force, self.measure.step_mm, self.measure.n_steps, self.measure.hover_mm,
                  self.measure.fast_speed, self.measure.slow_zone, self.measure.slow_speed,
                  self.measure.settle_ms):
            w.valueChanged.connect(self._save_procedure_settings)
        for attr in self.measure.IDENTITY:
            getattr(self.measure, attr).textChanged.connect(self._save_identity)
        self.measure.reference_photos.toggled.connect(self._save_reference_photos)
        self.measure.set_hover_text(self._hover_mm())
        self.photo.tag_provider = self._photo_tag
        self.left.calibrationChanged.connect(self.refit)
        self.left.calibrationChanged.connect(self._invalidate_benchmark_plan)
        self.left.faceSizeChanged.connect(self.refit)
        self.view.faceClicked.connect(self.add_point_at)
        self.view.pointMoved.connect(self.points.set_xy)
        self.view.pointSelected.connect(self.table.select_row)
        # deferred: the marker that asked is destroyed by the rebuild
        self.view.deleteRequested.connect(lambda r: QTimer.singleShot(0, lambda: self.table.delete_row(r)))
        self.table.add_btn.clicked.connect(self.add_point_button)
        self.run.execute_btn.clicked.connect(self.execute)
        self.run.stop_btn.clicked.connect(self.stop)
        self.run.load_btn.clicked.connect(self.load_program_dialog)
        self.run.save_btn.clicked.connect(self.save_program_dialog)
        self.calibratorMessage.connect(self.on_calibrator_message)
        self.plates.openPlateRequested.connect(self.open_plate)
        self.plates.plate_list.currentRowChanged.connect(lambda _: self.printer.refresh())
        self.run_settings.changed.connect(self.update_graph_lines)
        self.table.selection_model().selectionChanged.connect(self.update_graph_lines)
        self.points.pointsChanged.connect(self.update_graph_lines)
        self.points.pointsChanged.connect(self._reset_progress_if_stale)

        self.server = CalibratorServer(self.calibratorMessage.emit)
        self.printer_controls.force_graph.set_source(self._manual_force_source)
        self.left.folder_label.setText(f"Programs folder: {self.save_folder()}")
        self.left.runs_folder_label.setText(f"Runs folder: {self.runs_folder()}")
        self.refit()
        self.update_graph_lines()
        self.plates.restore_last()        # the last plates again, the selected one opened as the model
        self.show_sensor_offset()
        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1600, 900)
        self._manual_refresh_timer = QTimer(self)
        self._manual_refresh_timer.timeout.connect(self._refresh_printer_controls)
        self._manual_refresh_timer.start(100)

    def _selected_plate(self):
        """(G-code path or None, label) of the plate selected in the Print plates box."""
        item = self.plates.plate_list.currentItem()
        if item is None or self.plates.result is None:
            return None, ""
        dataset = Path(self.plates.result["out"]).name
        return self.plates.selected_gcode(), f"{dataset} {item.text().split(':')[0].lower()}"

    # ---------------- model ----------------
    def save_folder(self):
        return self.settings.value("save_folder", str(config.PROJECT_DIR))

    def choose_save_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Select programs folder", self.save_folder())
        if path:
            self.settings.setValue("save_folder", path)
            self.left.folder_label.setText(f"Programs folder: {path}")

    def runs_folder(self):
        return self.settings.value("runs_folder", str(config.RUNS_DIR))

    def choose_runs_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Select runs folder", self.runs_folder())
        if path:
            self.settings.setValue("runs_folder", path)
            self.left.runs_folder_label.setText(f"Runs folder: {path}")

    def new_run_dir(self):
        """(folder, name): a new folder reserved for this run (run_folder.reserve: created here, never
        an existing one): the typed name made filesystem-safe, a timestamp if empty, _2, _3... if
        that name is taken (even by an empty folder). The name is the run id. Raises
        run_folder.ReserveError."""
        name = re.sub(r'[<>:"/\|?*\x00-\x1f]', "_", self.left.run_name.text()).strip(" .")
        name = name or f"run_{datetime.now():%Y%m%d_%H%M%S}"
        d = run_folder.reserve(Path(self.runs_folder()), name)
        return d, d.name

    @staticmethod
    def _release_run_dir(folder):
        """A reserved run folder that was not used after all (cancelled): removed only while empty."""
        try:
            folder.rmdir()
        except OSError:
            pass

    def open_model_dialog(self):
        if self._change_refused("the plate", "Wait for benchmark motion to finish before changing the plate."):
            return
        start = self.settings.value("model_folder", str(config.PROJECT_DIR))
        path, _ = QFileDialog.getOpenFileName(self, "Open model", start,
                                              "Models (*.3mf *.stl);;3MF models (*.3mf);;"
                                              "STL models (*.stl);;All files (*)")
        if path:
            self.settings.setValue("model_folder", str(Path(path).parent))
            self.open_model(path)

    def open_plate(self, path):
        """A plate selected in the Print plates box: open it, unless it already is."""
        if self.model is not None and self.model_path == Path(path):
            return True
        return self.open_model(path)

    def open_model(self, path, orientation=None):
        if self._change_refused("the plate", "Wait for benchmark motion to finish before changing the plate."):
            return False
        try:
            self.model = load_model(path)
        except Exception as e:
            QMessageBox.critical(self, "Open model", f"Could not load {path}:\n{e}")
            return False
        self._render_cache.clear()
        self.model_path = Path(path)
        manifest = calibration.manifest_for(self.model_path)
        bench = (manifest or {}).get("tactile_mnist", {})
        mode = bench.get("mode")
        if mode or self._benchmark_plate:
            self._benchmark_plan = None
            self._hover_target = None
            self._hovering = False
            self._set_contact(None)
        self._benchmark_plate = mode is not None
        self.measure.set_benchmark_mode(mode, bench.get("kind"))
        self._point_index = None
        self._update_next_button(self._measuring is None)
        self.orientation = orientation or Orientation()
        self.left.file_label.setText(self.model.filename)
        self.left.units_label.setText(self.model.units_note)
        self.update_face()
        if self.orientation == Orientation():
            self.fill_fiducials_from_manifest(path)
        if self.wizard is not None:
            self.wizard.refresh()
        return True

    def fill_fiducials_from_manifest(self, model_path):
        """A plate 3MF with its manifest next to it: put the fiducial tips in as face points
        (machine points are kept). Returns True if it did."""
        manifest = calibration.manifest_for(model_path)
        if manifest is None:
            return False
        face = calibration.face_points_from_manifest(manifest, self.model.mesh.bounds)
        cal = self.left.cal_points()
        cal.face.update(face)
        self.left.set_cal_points(cal)
        self.left.link_label.setText(f"Plate loaded ({Path(model_path).with_suffix('.json').name}); "
                                     "click Calibrate")
        return True

    def update_face(self):
        self.mesh = oriented_mesh(self.model.mesh, self.orientation)
        key = tuple(map(tuple, self.orientation.to_list()))
        if key not in self._render_cache:
            self._render_cache[key] = self.renderer.render(self.mesh)
        self.left.set_face_size(*face_size(self.mesh))
        self.view.set_face(self._render_cache[key])
        self.refit()

    def rotate(self, key):
        if self.model is None:
            return
        if self.points.rowCount():
            r = QMessageBox.question(self, "Rotate model",
                                     "Point coordinates belong to the current face. Rotating clears all points. Continue?")
            if r != QMessageBox.Yes:
                return
            self.points.clear()
        {"up": self.orientation.tilt_up, "down": self.orientation.tilt_down, "left": self.orientation.turn_left,
         "right": self.orientation.turn_right, "spin": self.orientation.spin}[key]()
        self.update_face()

    # ---------------- calibration ----------------
    def refit(self):
        cal = self.left.cal_points()
        for name in calibration.POINTS:
            self.view.set_cal_point(name, cal.face[name])
        issues = calibration.validate(cal)
        if any(i.level == "error" for i in issues):
            self.transform = None
            self.left.set_diagnostics("\n".join(i.msg for i in issues), "error")
            return
        self.transform = calibration.fit(cal)
        t = self.transform
        res = calibration.residuals(cal, t)
        text = (f"Scale {t.scale:.4f}, rotation {t.rotation_deg:.2f} deg\n"
                f"Face origin -> X{t.b.real:.2f} Y{t.b.imag:.2f}\n"
                "Residuals: " + ", ".join(f"{p} {r:.2f} mm" for p, r in res.items()))
        if issues:
            text += "\n" + "\n".join(i.msg for i in issues)
        self.left.set_diagnostics(text, "warning" if issues else "ok")

    # ---------------- automatic calibration ----------------
    def start_auto_calibration(self, all_three=True):
        """'Calibrate': all three cones touched and centred with photos (auto_calibration.py); the
        two-cone 'Calibrate' under More calibration options: the two chosen cones."""
        if self._other_tab_active or self.thread is not None or self._measuring or self._proc:
            self._auto_status("The printer is in use (a run, a scan or Measure): wait until it is done.", "error")
            return
        if self.wizard is not None and self.wizard.isVisible() and self.wizard.state not in ("goto", "done",
                                                                                          "no_plate"):
            self._auto_status("Close the calibration window first.", "error")
            return
        if not self.photo.lighting.begin_capture("calibration"):
            self._auto_status(PENDING_MESSAGE, "error")
            return
        self._invalidate_benchmark_plan()
        for b in (self.left.auto_btn, self.left.auto_two_btn, self.left.calib_btn, self.measure.proc_btn,
                  self.measure.hover_btn):
            b.setEnabled(False)
        try:
            self.autocal.start(list(calibration.POINTS) if all_three else self.left.auto_cones())
        finally:
            if not self.autocal.active:
                self._auto_finished(False)

    def _auto_status(self, text, level="info"):
        color = {"info": "#64748b", "ok": "#16a34a", "busy": "#2563eb", "error": "#c00000"}.get(level, "#64748b")
        self.left.auto_status.setStyleSheet(f"color: {color}; font-weight: normal;")
        self.left.auto_status.setText(text)
        if text != self.LOCK_NOTE:
            self.activity.report("Calibration", text, level)

    def _auto_finished(self, ok):
        self.photo.lighting.end_capture("calibration")
        self.left.auto_btn.setEnabled(True)
        self.left.auto_two_btn.setEnabled(True)
        self.left.calib_btn.setEnabled(True)
        if self._proc is not None:
            self._apply_run_lock()
        self._set_measure_buttons(self._measuring is None)
        if ok:
            self.show_sensor_offset(self.autocal.settings)
        if self._seq is not None and self._seq["stage"] == "calibrate":
            if ok:
                QTimer.singleShot(0, self, self._seq_measure)
            else:
                text = self.left.auto_status.text()
                QTimer.singleShot(0, self, lambda: self._seq_fail(f"The calibration failed: {text}"))

    def show_sensor_offset(self, settings=None):
        """Nozzle -> sensor offset from machine_settings.toml above the calibration button."""
        try:
            settings = settings or machine_settings.load()
        except machine_settings.SettingsError as e:
            self.left.offset_label.setText(f"<span style='color:#c00000'>machine_settings.toml: {e}</span>")
            return
        self.left.offset_label.setText(offset_text(settings.sensor))

    def edit_sensor_offset(self):
        if self._change_refused("the sensor offset",
                                "Wait for benchmark motion to finish before changing the sensor offset."):
            return
        try:
            settings = machine_settings.load()
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Sensor offset", str(e))
            return
        dlg = SensorOffsetDialog(settings, self)
        if dlg.exec() and dlg.saved is not None:
            self._invalidate_benchmark_plan()
            self.show_sensor_offset(dlg.saved)
            if self.wizard is not None:
                self.wizard.settings = dlg.saved
                self.wizard.refresh()

    def edit_dock_x(self):
        """Holder X...: [dock] pickup X (the middle of the sensor holder along the door)."""
        try:
            settings = machine_settings.load()
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Sensor holder position", str(e))
            return
        dlg = DockXDialog(settings, self)
        if dlg.exec() and dlg.saved is not None:
            self.measure.set_status(f"Sensor holder X saved: {dlg.saved.dock.pickup[0]:g} mm "
                                    "(used by the next pickup).", "ok")

    def start_calibration(self):
        """'Start calibration': the step-by-step window; it starts the calibrator when needed."""
        if self._measuring == MANUAL_JOG:
            return
        if self._change_refused("the calibration", "Wait for benchmark motion to finish before calibrating."):
            return
        if self._other_tab_active:
            QMessageBox.warning(self, "Printer in use", "An optical scan or repeatability test owns the printer.")
            return
        self._invalidate_benchmark_plan()
        if self.wizard is None:
            self.wizard = CalibrationWizard(self)
            self.wizard.restart()             # a new calibration: old machine points no longer count
        elif self.wizard.state == "done":
            self.wizard.restart()
        self.wizard.refresh()
        self.wizard.show()
        self.wizard.raise_()
        self.wizard.activateWindow()
        if not self.server.is_running() and self.thread is None:
            self.open_calibrator()

    def open_calibrator(self):
        if self._other_tab_active:
            QMessageBox.warning(self, "Printer in use", "An optical scan or repeatability test owns the printer.")
            return
        if self.server.is_running():
            QMessageBox.information(self, "Calibrator", "The visual calibrator is already open.")
            return
        if self.thread is not None:
            QMessageBox.warning(self, "Calibrator", "A program is running; the printer is in use.")
            return
        try:
            import gantry_controls       # the calibrator is another process: it needs the USB port
            gantry_controls.release_kept_link("the calibrator starts")
            self._printer_ready = None
            self.server.launch(config.GUI_SCRIPT)
            self._needs_home = True           # a new calibrator: home X/Y before driving anywhere
        except Exception as e:
            QMessageBox.critical(self, "Calibrator", f"Could not start {config.GUI_SCRIPT.name}:\n{e}")
            return
        self.left.link_label.setText("Calibrator starting...")

    def _manual_printer_busy(self):
        status = self.printer.status
        return (self._focusfield_hardware_active or self._repeatability_active is not None or
                self.thread is not None or self.autocal.active or self._proc is not None or
                self._seq is not None or self._measuring not in (None, MANUAL_JOG) or
                self.printer._busy or (status is not None and status.active) or
                (self.wizard is not None and self.wizard.isVisible()))

    def _manual_force(self):
        if (getattr(self.server, "conn", None) is not None and self._live_force
                and acquisition.now() - self._live_force_at <= self.LIVE_FORCE_MAX_AGE_S):
            return self._force_or_none(self._live_force[-1])
        return None

    def _manual_force_source(self):
        if self._manual_force() is None:
            return None
        return [force for force in self._live_force if math.isfinite(force)]

    def _refresh_printer_controls(self):
        connected = self._printer_ready is True and getattr(self.server, "conn", None) is not None
        running = self.server.is_running()
        failed = running and self._printer_ready is False
        moving = self._measuring == MANUAL_JOG
        if moving and not running:
            self._measure_done("The printer connection closed during the jog.", "error")
            moving = False
        starting = running and not connected and not failed
        changed = starting != self.guided_repeatability.jog.starting
        for controls in (self.printer_controls, self.guided_repeatability.jog):
            controls.refresh(connected=connected, starting=starting, failed=failed,
                             moving=moving, blocked=self._manual_printer_busy(), force=self._manual_force())
        if changed:
            self.guided_repeatability.refresh()

    def _manual_status(self, text):
        self.printer_controls.status.setText(text)
        self.guided_repeatability.jog.status.setText(text)

    def _toggle_manual_connection(self):
        if self._measuring or self._manual_printer_busy():
            return
        self._manual_status("")
        if self.server.is_running():
            self.server.quit_calibrator()
            self._needs_home = True
            self._live_force.clear()
        else:
            self.open_calibrator()
        self._refresh_printer_controls()

    def _manual_jog(self, axis, distance, force_limit_g):
        if self._printer_ready is not True or self._measuring or self._manual_printer_busy():
            return
        if not self.server.manual_jog(axis, distance, force_limit_g):
            self._manual_status("Printer connection is unavailable.")
            return
        self._invalidate_benchmark_plan()
        self._measuring = MANUAL_JOG
        self._hovering = False
        self._set_contact(None)
        self._set_measure_buttons(False)
        self.printer.hardware_busy = True
        self.printer.refresh()
        self._manual_status(f"Jogging {axis.upper()} {distance:+.3f} mm…")
        self._arm_measure_timeout(240000)
        self._refresh_printer_controls()

    def _stop_manual_jog(self):
        if self._measuring == MANUAL_JOG and self.server.halt():
            self._manual_status("Stopping…")

    # ---------------- run lock (follow-up #5) ----------------
    # While a measuring procedure runs (self._proc), everything its run_manifest.json records stays as
    # it was at the start: the procedure works from the snapshot in p["snapshot"] and these controls
    # are locked, so a change can never reach the running run.
    def run_lock_reason(self, what="this"):
        """Why `what` cannot change now (a measuring run is under way), or None."""
        if self._proc is None:
            return None
        return (f"A measuring run is under way: {what} cannot change until it ends (STOP ends it). "
                "The run keeps the settings it started with (recorded in its run_manifest.json).")

    def _change_refused(self, what, benchmark_text=None):
        """True (and the reason in the Measure status) when `what` may not change now: during any
        measuring run, and during a benchmark plate's motion (`benchmark_text`)."""
        text = self.run_lock_reason(what)
        if text is None and benchmark_text and self._benchmark_plate and self._measuring:
            text = benchmark_text
        if text is None:
            return False
        self.measure.set_status(text, "error")
        return True

    LOCK_NOTE = "Locked while a measuring run is under way (the run keeps the settings it started with)."

    def _apply_run_lock(self):
        """Lock (during self._proc) or unlock the controls that would change a running run's settings:
        camera exposure/gain/raw format, the plate choice, the calibration buttons and window and the
        sensor offset. The Measure settings follow in _set_measure_buttons; the LED ring is held by
        its own capture lock (begin_capture("procedure"))."""
        locked = self._proc is not None
        self.photo.set_run_locked(locked, self.LOCK_NOTE)
        self.plates.set_run_locked(locked, self.LOCK_NOTE)
        self.printer.set_slide_locked(locked)
        busy = locked or self.autocal.active
        for w in (self.left.auto_btn, self.left.auto_two_btn, self.left.calib_btn):
            w.setEnabled(not busy)
        for w in (self.left.offset_btn, self.left.open_btn, self.left.auto_cone_a, self.left.auto_cone_b):
            w.setEnabled(not locked)
        if locked:
            self._auto_status(self.LOCK_NOTE, "info")
        elif self.left.auto_status.text() == self.LOCK_NOTE:
            self._auto_status("Finds all three cones with touches and photos, without jogging by hand.")
        if self.wizard is not None:
            self.wizard.refresh()

    def _approach(self):
        """Approach settings of the creep: the running procedure's snapshot, else the Measure box."""
        p = self._proc
        if p is not None and p.get("snapshot") is not None:
            return p["snapshot"]["approach"]
        m = self.measure
        return {"hover_mm": float(m.hover_mm.value()), "fast_speed_mm_s": float(m.fast_speed.value()),
                "slow_zone_mm": float(m.slow_zone.value()), "slow_speed_mm_s": float(m.slow_speed.value()),
                "photo_settle_ms": int(round(m.settle_ms.value()))}

    # ---------------- Measure ----------------
    MEASURE_ANSWER_MS = 120000            # homing X/Y + the move

    @staticmethod
    def _point_label(index):
        return f"point {index + 1}"

    def _invalidate_benchmark_plan(self, *_):
        if self._benchmark_plate and self._proc is None and not self._measuring:
            self._benchmark_plan = None
            self._hover_target = None
            self._hovering = False
            self._point_index = None
            self._set_contact(None)
            self._update_next_button(self._measuring is None)

    def _plan_benchmark(self, manifest, settings, acq):
        try:
            plan = tactile_mnist.build_plan(manifest, self.model_path.parent, settings, self.left.cal_points(), acq)
        except (KeyError, ValueError, TypeError) as e:
            raise measure.MeasureError(f"Invalid benchmark plate data: {e}") from e
        self._benchmark_plan = plan
        return plan

    @staticmethod
    def _require_benchmark_targets(plan):
        if plan.failures:
            raise measure.MeasureError(f"Benchmark preflight failed. {plan.failures[0]} See Preview touch plan.")
        if not plan.targets:
            raise measure.MeasureError("The benchmark plan has no measuring locations.")

    def preview_benchmark(self):
        manifest = calibration.manifest_for(self.model_path) if self.model_path else None
        if not manifest or not manifest.get("tactile_mnist"):
            return
        acq = self.measure.acquisition(procedure=True)
        lines = [f"{acq.protocol.capitalize()} protocol. Printed dimensions in mm:"]
        for part in manifest["parts"]:
            lines.append(f"{part['id']}: " + " × ".join(f"{size:g}" for size in part["size"]))
        try:
            plan = self._plan_benchmark(manifest, machine_settings.load(), acq)
        except (measure.MeasureError, machine_settings.SettingsError) as e:
            lines.extend(("", f"Preflight: {e}"))
        else:
            empty = sum(loc.status == "empty" for loc in plan.locations)
            if plan.grid:
                lines.append(f"Grid: {plan.grid[0]} rows x {plan.grid[1]} columns"
                             + (f", {acq.pitch_mm:g} mm apart." if acq.pitch_mm > 0 else "."))
            lines.extend(("", f"Touch locations: {len(plan.targets)}. Empty grid cells: {empty}. "
                          f"Skipped (not safe to touch): {len(plan.skipped)}.",
                          f"Minimum bed clearance at first contact: {acq.required_mm:g} mm plus uncertainty."))
            if acq.protocol == "grid" and plan.locations:
                status = {"planned": "●", "empty": "·", "unsafe": "×"}
                cells = {(loc.row, loc.column): status[loc.status] for loc in plan.locations}
                lines.extend(("", "Grid (bed Y up; ● planned, · empty, × unsafe):"))
                rows, columns = plan.grid or (acq.rows, acq.columns)
                for r in reversed(range(rows)):
                    lines.append(" ".join(cells.get((r, c), "?") for c in range(columns)))
            if plan.failures or plan.coverage or plan.skipped:
                lines.extend(("", *plan.failures, *plan.skipped, *plan.coverage))
            if plan.locations:
                lines.extend(("", "Touch ID | bed X | bed Y | status"))
                lines.extend(f"{loc.touch_id} | {loc.bed_x:.3f} | {loc.bed_y:.3f} | {loc.status}"
                             for loc in plan.locations)
        dialog = QDialog(self)
        dialog.setWindowTitle("Large object touch plan" if manifest["tactile_mnist"].get("kind") == "large_object"
                              else "Tactile MNIST touch plan")
        layout = QVBoxLayout(dialog)
        preview = QPlainTextEdit("\n".join(lines))
        preview.setReadOnly(True)
        layout.addWidget(preview)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(640, 450)
        dialog.exec()

    def hover_above_point(self, index=0):
        """'Hover 3 mm above point 1' (index 0) / 'Go to next point': sensor measure.HOVER_MM above part
        `index` of the opened plate. The calibrator lifts to the travel height (clear of every
        part and cone) before it drives X/Y, then goes down to just above the part."""
        if self._other_tab_active or self.thread is not None or self._measuring:
            return
        manifest = calibration.manifest_for(self.model_path) if self.model_path else None
        try:
            if self._proc is not None and self._proc.get("targets") is not None:
                # the run's own targets, planned at its start from its snapshot (plate, settings,
                # calibration, hover): nothing is re-read per point
                t = self._proc["targets"][index]
                if t is None:
                    raise measure.MeasureError(f"Point {index + 1} was skipped at the start of this run.")
            else:
                settings = machine_settings.load()
                if self._benchmark_plate:
                    plan = self._benchmark_plan
                    if index == 0 or plan is None:
                        plan = self._plan_benchmark(manifest, settings, self.measure.acquisition())
                    self._require_benchmark_targets(plan)
                    if not 0 <= index < len(plan.targets):
                        raise measure.MeasureError(f"Benchmark point {index + 1} does not exist.")
                    t = plan.targets[index]
                else:
                    t = measure.hover_target(manifest, settings, self.left.cal_points(), part_index=index,
                                             hover=self._hover_mm())
        except (measure.MeasureError, machine_settings.SettingsError) as e:
            self.measure.set_status(str(e), "error")
            return
        self._hover_target = t
        self._benchmark_stopped = False
        self._target_index = index
        label = self._point_label(index)
        args = (t.x, t.y, t.travel_z, label)
        self._measuring = label
        self._set_measure_buttons(False)
        self._hovering = False
        self._set_contact(None)           # a new spot: the indentation starts again at the next touch
        self._arm_measure_timeout(self.MEASURE_ANSWER_MS)
        where = f"{label} ({t.part_id}, bed X{t.bed_x:g} Y{t.bed_y:g})"
        if self.server.is_running() and self._send_measure_goto(args):
            self.measure.set_status(f"On the way to {where}...", "busy")
            return
        self._pending_goto = args
        if not self.server.is_running():
            self.open_calibrator()
        self.measure.set_status(f"Starting the printer connection; then the head goes to {where}.", "busy")

    # ---------------- sensor holder (dock.py) ----------------
    DOCK_ANSWER_MS = 120000
    XY_KEPT_S = 3600                      # the print's end G-code keeps X/Y powered this long (slicing/startgcode.py)

    def pickup_sensor(self, ask=True):
        """'Pick up sensor head': right after a print the head is still homed, so it fetches the sensor
        from its holder without homing (dock.pickup_plan) and then goes to the first part.
        ask=False ('Print and measure', right after its own print): no questions. True if it started."""
        if self._other_tab_active or self.thread is not None or self._measuring:
            return False
        st, reason = dock.read_state()
        if st != dock.IN_HOLDER and not ask:       # 'Print and measure': no questions, so no pickup
            self.measure.set_status(dock.HOMING_REFUSED if st == dock.ON_HEAD else
                                    dock.unknown_text(reason, "the pickup is refused"), "error")
            return False
        if st == dock.ON_HEAD:
            if QMessageBox.question(self, "Pick up sensor head",
                                    "The app thinks the sensor is already on the head. Is it back in its "
                                    "holder?") != QMessageBox.Yes:
                return False
        elif st == dock.UNKNOWN:                    # fail closed: never pick up what may already be on
            place = ask_sensor_place(self, reason)
            if place is None:
                return False
            if place == dock.ON_HEAD:
                if save_place(self, dock.ON_HEAD, "confirmed on the head (path programmer)"):
                    self.measure.set_dock_state(dock.ON_HEAD)
                    self.measure.set_status("Recorded: the sensor is on the head. No pickup needed.", "ok")
                return False
        if st != dock.IN_HOLDER:
            if not save_place(self, dock.IN_HOLDER, "confirmed in the holder before a pickup"):
                return False
            self.measure.set_dock_state(dock.IN_HOLDER)
        import time
        seen = self.printer.finished_at
        if ask and (seen is None or time.time() - seen > self.XY_KEPT_S):
            px, py, pz = machine_settings.load().dock.pickup
            if QMessageBox.question(
                    self, "Pick up sensor head",
                    "This app did not see a print finish in the last hour. The head drives to the holder "
                    f"(X{px:g} Y{py:g} Z{pz:g}) on the position it has now, without homing: only go on if "
                    "nobody moved the head and the printer was not switched off since the last print or "
                    "homing.\n\nPick up the sensor now?") != QMessageBox.Yes:
                return False
        self._measuring = "sensor pickup"
        self._set_measure_buttons(False)
        self._arm_measure_timeout(self.DOCK_ANSWER_MS)
        if self.server.is_running() and self.server.dock_pickup():
            self.measure.set_status("Picking up the sensor head...", "busy")
            return True
        self._pending_dock = "dock_pickup"
        if not self.server.is_running():
            self.open_calibrator()
        self.measure.set_status("Starting the printer connection; then the head fetches the sensor.", "busy")
        return True

    # ---------------- 'Print and measure' ----------------
    SEQ_SETTLE_MS = 5000                  # after FINISHED: the end G-code's last moves are done for sure
    SEQ_PICKUP_RETRIES = 2                # a pickup refused before moving is tried again this often
    SEQ_RETRY_MS = 10000                  # ... after this pause

    def print_and_measure(self):
        """'Print and measure': print the selected plate, wait until it is finished, pick up the
        sensor head without homing, calibrate on all three cones (Calibrate: the cones of THIS print,
        in the head's coordinates of now, so no homing is needed: the printer cannot home with the
        sensor on, it homes Y towards the door first), then the whole measuring procedure as set in
        Measure; a phone
        notification (ntfy, notify.py) at the end or when a step fails. Pressed again: cancel."""
        if self._seq is not None:
            self._seq_cancel()
            return
        problem = self._seq_problem()
        if problem:
            QMessageBox.warning(self, "Print and measure", problem)
            return
        if not self.notifier.configured() and QMessageBox.question(
                self, "Print and measure", "No phone notification is set up (Printer box > Notifications...). "
                "Go on without one?") != QMessageBox.Yes:
            return
        import time
        _, label = self._selected_plate()
        self._seq = {"stage": "print", "plate": label, "start": time.time(), "uploaded_at": None,
                     "seen_printing": False}
        self._seq_buttons()
        self.measure.set_status("Print and measure: starting the print...", "busy")
        if not self.printer.print_plate():           # no plate, or the user said no
            self._seq = None
            self._seq_buttons()
            self.measure.set_status("Print and measure cancelled.", "info")

    def _load_cell_problem(self):
        """Why the forces of a run would not be verified grams, or None: calibration.json must hold a
        finite scale > 0, and the calibrator (when it said) must use that same scale. Review
        2026-12-14: a missing file silently made raw values 'grams'."""
        import strain_gauge
        scale, problem = strain_gauge.read_scale(run_manifest.LOAD_CELL_FILE)
        if problem:
            return (f"Load cell not calibrated: {problem}. The forces would be raw values, not grams: "
                    "run the weight calibration (calibrator > Weight calibration) first.")
        if self._force_scale is not None and not math.isclose(self._force_scale, scale, rel_tol=1e-9):
            return (f"The calibrator converts the load cell with scale {self._force_scale:g} but "
                    f"{run_manifest.LOAD_CELL_FILE.name} says {scale:g}: close the calibrator so it "
                    "restarts with the saved calibration.")
        return None

    def _seq_problem(self, printing=True):
        """Why 'Print and measure' (printing=False: 'Home and measure') cannot run now, or None.
        Checked before printing, so it does not stop hours later at a step that could never work."""
        if self._other_tab_active or self.thread is not None or self._measuring or self._proc:
            return "The printer is busy with something else; wait until it is done."
        if printing:
            gcode, _ = self._selected_plate()
            if not gcode:
                return "Select a sliced plate in the Print plates box first."
            gcode = Path(gcode)
            if (self.model_path is None or gcode.parent.resolve() != Path(self.model_path).parent.resolve()
                    or gcode.stem.split(".")[0] != Path(self.model_path).stem):
                return ("Open the plate that will be printed (select it in the Print plates box): the measuring "
                        "procedure measures the open plate.")
        elif self.model_path is None:
            return ("Open the plate that is on the bed (select it in the Print plates box): the measuring "
                    "procedure measures the open plate.")
        manifest = calibration.manifest_for(self.model_path)
        if not manifest or not manifest.get("parts"):
            return "The open plate has no manifest with parts to measure."
        if not self.photo.feed.connected:
            return "No camera connected: the procedure takes a photo at every step."
        problem = self._load_cell_problem()
        if problem:
            return problem
        try:
            settings = machine_settings.load()
            if self._benchmark_plate:
                self._require_benchmark_targets(
                    self._plan_benchmark(manifest, settings, self.measure.acquisition()))
            else:
                errors = []
                for i in range(len(manifest["parts"])):
                    try:
                        measure.hover_target(manifest, settings, self.left.cal_points(), part_index=i,
                                             hover=self._hover_mm())
                        break
                    except measure.MeasureError as e:
                        errors.append(str(e))
                else:
                    return f"No part of this plate can be measured: {errors[0]}"
        except machine_settings.SettingsError as e:
            return str(e)
        except measure.MeasureError as e:
            text = str(e)
            missing = [p[1] for p in ("F1", "F2", "F3") if not settings.calibration.cone_position(p)]
            if self._benchmark_plate and missing:
                # The bed is empty before the print; what is missing is a SAVED cone position.
                text = (f"Tactile MNIST plates are measured against a plane through all three cone tips, and "
                        f"the saved calibration has no position for cone {', '.join(missing)} yet. The "
                        "saved positions are reused for every new print in the same place, so this is needed "
                        "only once: print a plate with Print this plate, then press Calibrate in the "
                        "Calibration box (it measures all three cones). After that, "
                        "Print and measure works from an empty bed.")
            if not printing:
                return text
            return "Nothing was printed, because measuring this plate after the print would fail.\n\n" + text
        if self.measure.max_force.value() >= settings.forces.max_force_g:
            return f"Max force must stay below {settings.forces.max_force_g:g} g ([forces] max_force_g)."
        return None

    def _seq_buttons(self):
        self.printer.sequence_active = self._seq is not None
        self.printer.home_sequence_active = self._seq is not None and not self._seq.get("print", True)
        self.printer.refresh()

    def _seq_uploaded(self, ok, message):
        if self._seq is None or self._seq["stage"] != "print":
            return
        if not ok:
            self._seq_fail(f"The print did not start: {message}")
            return
        import time
        self._seq.update(stage="printing", uploaded_at=time.time())
        self.measure.set_status("Print and measure: printing. The sensor pickup, the calibration and the "
                                "measuring follow by themselves.", "busy")

    def _seq_status(self, st):
        """Printer status (every 2 s): on to the pickup once THIS print has finished."""
        q = self._seq
        if q is None or q["stage"] != "printing":
            return
        if st.state in ("PRINTING", "PAUSED"):
            q["seen_printing"] = True
            if st.progress is not None:
                self.measure.set_status(f"Print and measure: printing ({st.progress:.0f} %). Then the sensor "
                                        "pickup, the calibration and the measuring.", "busy")
        finished = self.printer.finished_at
        if finished is not None and finished >= q["uploaded_at"]:
            q["stage"] = "settle"
            self.measure.set_status("Print and measure: the print is finished; picking up the sensor head "
                                    "in a moment, then calibrating and measuring...", "busy")
            QTimer.singleShot(self.SEQ_SETTLE_MS, self, self._seq_pickup)
        elif q["seen_printing"] and st.state in ("STOPPED", "ERROR"):
            self._seq_fail(f"The print ended as {st.state}; nothing was measured.")
        elif st.state == "ATTENTION":
            # the printer waits for someone (a question on its screen): the print is not over, so the
            # run keeps waiting (2026-12-08 a short ATTENTION right after the start ended it, and the
            # print then went on without being measured); one phone notification per episode
            if not q.get("attention"):
                q["attention"] = True
                said = getattr(st, "message", None)
                why = f" The printer says: {said}." if said else " See its screen."
                logged = self._log_printer_attention(st)
                text = (f"Print and measure: the printer asks for attention.{why} It waits; the measuring "
                        "follows once the print is finished." + (f" Printer status saved in {logged}." if logged else ""))
                self.measure.set_status(text, "error")
                if self.notifier.configured():
                    self.notifier.send(f"{q['plate']}: the printer asks for attention.{why} Print and measure "
                                       "keeps waiting.", "Printer needs attention", priority=4, tags=("warning",))
        if st.state != "ATTENTION":
            q["attention"] = False

    def _log_printer_attention(self, st):
        """Write the printer's whole PrusaLink status of an ATTENTION into logs/, so it can be looked up
        later what the printer said (2026-12-08 nobody knew why it asked). Returns the file or None."""
        raw = getattr(st, "raw", None)
        if not raw:
            return None
        try:
            folder = Path(machine_settings.project_path("logs"))
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"printer_attention_{datetime.now():%Y-%m-%d_%H-%M-%S}.json"
            path.write_text(json.dumps(raw, indent=1, default=str), encoding="utf-8")
            return path
        except (OSError, TypeError, ValueError):
            return None

    def _seq_pickup(self):
        if self._seq is None or self._seq["stage"] != "settle":
            return
        self._seq["stage"] = "pickup"
        if not dock.sensor_in_holder():
            self._seq_fail("The sensor pickup did not start: the app does not know for sure that the sensor "
                           "is in its holder. " + dock.RESOLVE_UNKNOWN)
        elif not self.pickup_sensor(ask=False):
            self._seq_fail("The sensor pickup could not start: the printer was busy.")

    def _seq_ask_sensor(self, why):
        """Print / Home and measure: the sensor pickup failed. Instead of stopping, the run waits: a
        phone notification and a question in the app; once the user confirms the sensor is on the head
        (put on by hand, or it was on after all) it goes on. Stop ends the run."""
        q = self._seq
        if q is None:
            return
        q["stage"] = "confirm_sensor"
        name = "Print and measure" if q.get("print", True) else "Home and measure"
        text = (f"{name}: the sensor pickup did not work ({why}). Put the sensor on the head by hand (or "
                "check that it is on), then confirm in the app; the run waits until then.")
        self.measure.set_status(text, "error")
        if self.notifier.configured():
            self.notifier.send(f"{q['plate']}: the sensor pickup did not work ({why}). Put the sensor on "
                               "the head and confirm in the app; the run waits.", "Sensor pickup failed",
                               priority=5, tags=("warning",))
        box = QMessageBox(QMessageBox.Warning, f"{name}: sensor pickup", text, parent=self)
        go = box.addButton("The sensor is on the head: go on", QMessageBox.AcceptRole)
        box.addButton(f"Stop {name}", QMessageBox.RejectRole)
        box.setWindowModality(Qt.NonModal)          # the rest of the app stays usable meanwhile
        box.buttonClicked.connect(lambda b: self._seq_sensor_answer(b is go))
        q["confirm_box"] = box
        box.show()

    def _seq_sensor_answer(self, on_head):
        q = self._seq
        if q is None or q["stage"] != "confirm_sensor":
            return
        q.pop("confirm_box", None)
        if not on_head:
            self._seq_fail("Stopped after the failed sensor pickup.")
            return
        try:
            dock.set_state(dock.ON_HEAD, "confirmed on the head by the user after a failed pickup")
        except dock.DockStateError as e:
            self._seq_fail(f"The sensor state could not be saved: {e}")
            return
        self.measure.set_dock_state(dock.ON_HEAD)
        q["stage"] = "pickup"
        self._pickup_done("The sensor is on the head (confirmed).")

    def _seq_calibrate(self):
        if self._seq is None or self._seq["stage"] != "pickup":
            return
        self._seq["stage"] = "calibrate"
        self.measure.set_status("Print and measure: calibrating on the three cones of this print...", "busy")
        self.start_auto_calibration(all_three=True)      # failing to start ends in _auto_finished(False)

    def _seq_measure(self):
        if self._seq is None or self._seq["stage"] != "calibrate":
            return
        self._seq["stage"] = "measure"
        self.start_procedure()
        if self._proc is None:                      # refused: the reason is in the Measure status
            self._seq_fail(f"The measuring procedure did not start: {self.measure.status.text()}")

    def _seq_fail(self, text):
        if self._seq is None:
            return
        self._seq_end(text, False)

    def _seq_end(self, text, ok):
        import time
        q, self._seq = self._seq, None
        if q.get("confirm_box") is not None:
            q.pop("confirm_box").close()
        self._seq_buttons()
        minutes = (time.time() - q["start"]) / 60
        took = f"{minutes / 60:.1f} h" if minutes >= 90 else f"{minutes:.0f} min"
        name = "Print and measure" if q.get("print", True) else "Home and measure"
        if ok:
            sent = self.notifier.send(f"{q['plate']}: {text} (took {took})", f"{name} done",
                                      priority=4, tags=("white_check_mark",))
        else:
            sent = self.notifier.send(f"{q['plate']}: {text}", f"{name} stopped",
                                      priority=5, tags=("warning",))
        if not ok:
            self.measure.set_status(f"{name} stopped: {text}", "error")
        elif not sent:
            self.measure.set_status(f"{name} done: {text}", "ok")

    def _seq_cancel(self):
        q = self._seq
        name = "Print and measure" if q.get("print", True) else "Home and measure"
        running = q["stage"] in ("home", "settle", "pickup", "calibrate", "measure")
        if QMessageBox.question(
                self, name,
                f"Stop the automatic steps of {name}?"
                + (" A running print goes on." if q.get("print", True) else "")
                + (" The move under way finishes; press STOP in Measure to stop the sensor now."
                   if running else "") + " No notification is sent.") != QMessageBox.Yes:
            return
        self._seq = None
        self._seq_buttons()
        if q.get("confirm_box") is not None:
            q.pop("confirm_box").close()
        if q["stage"] == "calibrate" and self.autocal.active:
            self.autocal.abort(f"Stopped ({name} cancelled).")
        self.measure.set_status(f"{name} cancelled.", "info")

    # ---------------- 'Home and measure' (Print and measure without the print) ----------------
    HOME_ALL_ANSWER_MS = 240000

    def home_and_measure(self):
        """'Home and measure': Print and measure without the print, for a plate that is already on
        the bed. Homes all axes safely: the sensor must hang in its holder (the user confirms it), and
        since G28 homes Y towards the door first at whatever X the head is, the head first parks right
        of the holder when this session knows where it is ([dock] park, as before a print); otherwise
        the user confirms it is there. Then the sensor pickup, Calibrate on all three cones, the whole
        measuring procedure and a phone notification, as in Print and measure. Pressed again: cancel."""
        if self._seq is not None:
            self._seq_cancel()
            return
        problem = self._seq_problem(printing=False)
        if problem:
            QMessageBox.warning(self, "Home and measure", problem)
            return
        try:
            d = machine_settings.load().dock
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Home and measure", str(e))
            return
        known = self.server.is_running() and not self._needs_home
        where = (f"First the head drives right of the holder (X{d.park[0]:g} Y{d.park[1]:g}), then the printer "
                 "homes." if known else
                 f"The app does not know where the head is now: is it RIGHT of the sensor holder (X above "
                 f"{d.keepout_x[1]:g} mm)? If the motors are off, push it there by hand first.")
        if QMessageBox.question(
                self, "Home and measure",
                "The printer homes all axes: Y towards the door first (at the X the head is at), then X, "
                "then Z with the nozzle (front right, clear of the plate).\n\n"
                f"Is the sensor hanging in its holder, NOT on the head?\n\n{where}") != QMessageBox.Yes:
            return
        if not save_place(self, dock.IN_HOLDER, "confirmed in the holder (Home and measure)"):
            return                              # not saved: the state stays as it was, nothing moves
        self.measure.set_dock_state(dock.IN_HOLDER)
        if not self.notifier.configured() and QMessageBox.question(
                self, "Home and measure", "No phone notification is set up (Printer box > Notifications...). "
                "Go on without one?") != QMessageBox.Yes:
            return
        import time
        self._seq = {"stage": "home", "plate": Path(self.model_path).stem, "start": time.time(), "print": False}
        self._seq_buttons()
        self.measure.set_status("Home and measure: homing...", "busy")
        self._park_before_print(self._seq_home)

    def _seq_home(self):
        if self._seq is None or self._seq["stage"] != "home":
            return
        self._measuring = "home all"
        self._set_measure_buttons(False)
        self._arm_measure_timeout(self.HOME_ALL_ANSWER_MS)
        self.measure.set_status("Home and measure: homing all axes (sensor in its holder)...", "busy")
        if self.server.is_running() and self.server.dock_home():
            return
        self._pending_dock = "dock_home"
        if not self.server.is_running():
            self.open_calibrator()

    def _park_before_print(self, start):
        """Before a print: the printer homes Y towards the door first, so park the head right of the
        holder when this session knows where it is; otherwise the print question has asked for it."""
        if not self.server.is_running() or self._needs_home:
            start()
            return
        if self._measuring or self._proc is not None:
            QMessageBox.warning(self, "Print", "The sensor is still moving; wait until it is done.")
            return
        self._after_park = start
        self._measuring = "park head"
        self._set_measure_buttons(False)
        self._arm_measure_timeout(self.DOCK_ANSWER_MS)
        if not self.server.dock_park():
            self._after_park = None
            self._measure_done("The printer connection does not respond; the print did not start.", "error")
            return
        self.measure.set_status("Parking the head right of the sensor holder before the print...", "busy")

    def _dock_done(self, msg):
        label, ok, text = msg.get("label"), bool(msg.get("ok")), msg.get("message", "")
        if label == "home all":
            if ok:
                self._needs_home = False
            self._measure_done(text if ok else f"Homing failed: {text}", "ok" if ok else "error")
            if ok and self._seq is not None and self._seq["stage"] == "home":
                self._seq["stage"] = "settle"
                QTimer.singleShot(0, self, self._seq_pickup)
            return
        if label == "park head":
            start, self._after_park = self._after_park, None
            homing = self._seq is not None and self._seq["stage"] == "home"
            self._measure_done(text if ok else f"{text} " + ("Nothing was homed." if homing else
                                                             "The print did not start."),
                               "ok" if ok else "error")
            if ok and start is not None:
                start()
            return
        if label == "home x/y":
            if ok:
                self._needs_home = False
            then, self._after_rehome = self._after_rehome, None
            self._measure_done(text if ok else f"Homing X/Y failed: {text}", "ok" if ok else "error")
            if ok and then is not None:
                QTimer.singleShot(0, self, then)
            return
        self.measure.set_dock_state(dock.state())   # the calibrator decided it (load cell check)
        if not ok:
            self._measure_done(text, "error")
            return
        self._pickup_done(text)

    def _pickup_done(self, text):
        """The sensor is on the head (picked up, or put on by hand and confirmed): X/Y homed again
        (unless switched off), then on (calibration in a sequence, else the first part)."""
        self._needs_home = False           # still homed from the print
        if self._seq is not None and not self.printer.rehome_after_pickup.isChecked():
            # switched off in the Printer box (the user's choice): straight on to the calibration
            self._measure_done(text, "ok")
            QTimer.singleShot(0, self, lambda: self._after_pickup(rehomed=False))
            return
        # the pickup often shifts the head a little: home X/Y again, safely (dock.rehome_plan)
        self._measure_done(text, "ok")
        if not self.home_xy_now(ask=False, then=self._after_pickup):
            if self._seq is not None and self._seq["stage"] == "pickup":
                self._seq_fail("Homing X/Y after the sensor pickup could not start: the printer was busy.")
            else:
                self.measure.set_status(text + " X/Y were not homed again: the printer was busy.", "error")

    def _after_pickup(self, rehomed=True):
        text = ("The sensor head is picked up and X/Y are homed again." if rehomed else
                "The sensor head is picked up (X/Y not homed again: switched off in the Printer box).")
        self.measure.set_status(text, "ok")
        if self._seq is not None and self._seq["stage"] == "pickup":
            QTimer.singleShot(0, self, self._seq_calibrate)
            return
        if self.model_path and calibration.manifest_for(self.model_path):
            QTimer.singleShot(0, self, lambda: self.hover_above_point(0))
        else:
            self.measure.set_status(text + " Open the plate to go to its first part.", "ok")

    HOME_XY_ANSWER_MS = 240000

    def home_xy_now(self, ask=True, then=None):
        """'Home X/Y' (Calibration box), and by itself right after a sensor pickup: the bed down, the
        head right of the sensor holder (when this session knows where it is), then G28 X Y, also with
        the sensor on the head (the user asked for it: the pickup often shifts the head a little).
        then(): what comes next once X/Y are homed. True if it started."""
        if self._other_tab_active or self.thread is not None or self._measuring or self._proc:
            return False
        known = self.server.is_running() and not self._needs_home
        if ask:
            on = dock.sensor_on_head()
            where = ("The bed goes down and the head first drives right of the sensor holder, then "
                     if known else
                     "The app does not know where the head is: make sure it is RIGHT of the sensor holder "
                     "and the bed is low enough for the sensor; then ")
            if QMessageBox.question(
                    self, "Home X/Y",
                    where + "the printer homes Y (towards the door) and then X. Z is not homed."
                    + ("\n\nThe sensor is on the head: it goes along towards the front." if on else "")
                    + "\n\nHome X and Y now?") != QMessageBox.Yes:
                return False
        self._after_rehome = then
        self._measuring = "home x/y"
        self._set_measure_buttons(False)
        self._arm_measure_timeout(self.HOME_XY_ANSWER_MS)
        self.measure.set_status("Homing X and Y (bed down, head right of the holder first)...", "busy")
        if self.server.is_running() and self.server.dock_home_xy(park=known):
            return True
        self._pending_dock = lambda: self.server.dock_home_xy(park=False)
        if not self.server.is_running():
            self.open_calibrator()
        return True

    CREEP_BEYOND_MM = 5.0                 # never further up than the hover gap + this
    CREEP_ANSWER_MS = 240000              # at least this long; longer when the planned travel needs it
    CREEP_OVERHEAD_S = 30.0               # tare, contact confirmation, false alarms
    CREEP_TIME_FACTOR = 1.25

    @classmethod
    def creep_answer_ms(cls, fast_mm, max_mm, fast_speed, slow_speed):
        """How long to wait for the calibrator's touch_done: the planned travel at its speeds plus a
        margin, never less than CREEP_ANSWER_MS (review 2026-12-14: 10 mm at 0.02 mm/s needs 500 s,
        the fixed 240 s called that a connection problem)."""
        seconds = fast_mm / max(fast_speed, 1e-6) + max(0.0, max_mm - fast_mm) / max(slow_speed, 1e-6)
        return max(cls.CREEP_ANSWER_MS, int(1000 * (cls.CREEP_TIME_FACTOR * seconds + cls.CREEP_OVERHEAD_S)))

    def creep_to_object(self):
        """'Move very slowly until the sensor touches the object': the calibrator creeps the bed up
        and stops on the load cell's first contact."""
        if self._other_tab_active or self.thread is not None or self._measuring:
            return
        if not self.server.is_running():
            self.measure.set_status(f"Hover {self._hover_text()} above point 1 first: there is no connection to "
                                    "the printer yet.",
                                    "error")
            return
        a = self._approach()                # a run: its snapshot, not the (locked) widgets
        t = self._hover_target
        bounds = {}
        fast = max(0.0, a["hover_mm"] - a["slow_zone_mm"]) if self._hovering else 0.0
        max_mm = a["hover_mm"] + self.CREEP_BEYOND_MM
        if self._benchmark_plate:
            if t is None or t.contact_floor_z is None or not self._hovering or self._needs_home:
                self.measure.set_status("Hover above a verified benchmark point before touching it.", "error")
                return
            bounds["min_z"] = t.contact_floor_z
            max_mm = t.z - t.contact_floor_z
            fast = 0.0
        self._last_touch_status = None
        if not self.server.creep(fast, max_mm, a["fast_speed_mm_s"], a["slow_speed_mm_s"], **bounds):
            self.measure.set_status("The printer connection does not respond; try again.", "error")
            return
        self._measuring = "touch"
        self._set_measure_buttons(False)
        self._arm_measure_timeout(self.creep_answer_ms(fast, max_mm, a["fast_speed_mm_s"], a["slow_speed_mm_s"]))
        self.measure.set_status("The bed rises very slowly until the sensor feels something... (STOP stops it)",
                                "busy")

    PRESS_STEP_MM = 0.1
    PRESS_STOP_G = 300.0
    STEP_ANSWER_MS = 30000

    def press_deeper(self):
        """'Go 0.1 mm down': the sensor presses 0.1 mm deeper, stopping above 300 g.
        Only after a first touch: the indentation counts from there (0 at the first contact)."""
        if self._other_tab_active or self.thread is not None or self._measuring:
            return
        if self._contact is None:
            self.measure.set_status("Touch the object first with 'Move very slowly until the sensor touches the "
                                    "object': the indentation counts from that first touch (0 mm).", "error")
            return
        self._start_step(self.PRESS_STEP_MM, self.PRESS_STOP_G)

    def _start_step(self, mm, stop_g):
        bounds = {}
        p, c = self._proc, self._contact
        staged = p is not None and p["indentation_mode"] == indentation.STAGED
        if self._benchmark_plate:
            t = self._hover_target
            if (t is None or t.contact_floor_z is None or c is None or c["z0"] < t.contact_floor_z
                    or (not staged and c["depth_mm"] + mm > t.stroke_mm + 1e-6)):
                reason = "Indentation would exceed the measured benchmark clearance or configured stroke."
                self.measure.set_status(reason, "error")
                if self._proc is not None:
                    self._procedure_finish(reason, "error")
                return False
            bounds["min_z"] = max(t.contact_floor_z, c["z0"]) - t.stroke_mm
        if staged:
            if c is None or c.get("contact_force_g") is None:
                self._procedure_finish("Staged indentation requires the force at first contact.", "error")
                return False
            target_mm = (p["done"] + 1) * mm
            travel_mm = target_mm + stop_g * indentation.COMPLIANCE_MM_PER_G
            bounds["min_z"] = max(bounds.get("min_z", 0.0), c["z0"] - travel_mm)
            bounds["staged"] = {"target_mm": target_mm, "contact_z": c["z0"],
                                "contact_force_g": abs(c["contact_force_g"])}
            p["target_indentation_mm"] = target_mm
            p["staged_step"] = None               # filled in by this step's touch_done
        self._last_touch_status = None
        if not self.server.is_running() or not self.server.step(mm, stop_g, **bounds):
            self.measure.set_status("The printer connection does not respond; try again.", "error")
            if self._proc is not None:
                self._procedure_finish("The printer connection does not respond.", "error")
            return False
        self._step_mm = mm
        self._measuring = "step"
        self._set_measure_buttons(False)
        self._arm_measure_timeout(self.STEP_ANSWER_MS * (2 if staged else 1))
        self.measure.set_status(f"{mm:g} mm deeper... (stops above {stop_g:g} g)", "busy")
        return True

    # ---------------- whole measuring procedure ----------------
    PROC_SETTLE_MS = 1000                 # default photo settle time (measure/settle_ms, Measure box)
    SLIDE_SPEED_MM_S = 1.0                # slide after the deepest touch (Printer box option)
    SLIDES = (("+X", 1, 0), ("-X", -1, 0), ("+Y", 0, 1), ("-Y", 0, -1))
    PHOTO_ANSWER_MS = 20000
    PROC_KEYS = (("measure/max_force_g", "max_force", 300.0), ("measure/step_mm", "step_mm", 0.1),
                 ("measure/steps", "n_steps", 10), ("measure/hover_mm", "hover_mm", measure.HOVER_MM),
                 ("measure/fast_speed", "fast_speed", measure.FAST_SPEED),
                 ("measure/slow_zone_mm", "slow_zone", measure.CREEP_SAFE_MM),
                 ("measure/slow_speed", "slow_speed", measure.SLOW_SPEED),
                 ("measure/settle_ms", "settle_ms", float(PROC_SETTLE_MS)))

    def _load_procedure_settings(self):
        if not self.settings.value("measure/settle_ms_v2", False, type=bool):
            # the default went from 500 to 1000 ms (2026-12-08, the user): an old untouched 500 follows
            try:
                if float(self.settings.value("measure/settle_ms", 500.0)) == 500.0:
                    self.settings.setValue("measure/settle_ms", float(self.PROC_SETTLE_MS))
            except (TypeError, ValueError):
                pass
            self.settings.setValue("measure/settle_ms_v2", True)
        for key, attr, default in self.PROC_KEYS:
            w = getattr(self.measure, attr)
            try:
                w.setValue(type(w.value())(self.settings.value(key, default)))
            except (TypeError, ValueError):
                w.setValue(default)
        for attr in self.measure.IDENTITY:              # material / specimen / sensor ids, notes
            getattr(self.measure, attr).setText(str(self.settings.value(f"measure/{attr}", "") or ""))
        mode = self.settings.value("measure/indentation_mode", indentation.QUICK)
        self.measure.indentation_mode.setCurrentIndex(max(0, self.measure.indentation_mode.findData(mode)))
        self.measure.reference_photos.setChecked(self.settings.value("measure/reference_photos", True, type=bool))

    def _save_reference_photos(self, on):
        self.settings.setValue("measure/reference_photos", bool(on))

    def _save_indentation_mode(self, *_):
        self.settings.setValue("measure/indentation_mode", self.measure.indentation_mode.currentData())
        self._invalidate_benchmark_plan()

    def _save_procedure_settings(self, *_):
        for key, attr, _default in self.PROC_KEYS:
            self.settings.setValue(key, getattr(self.measure, attr).value())
        self.measure.set_hover_text(self._hover_mm())
        self._invalidate_benchmark_plan()

    def _save_identity(self, *_):
        for attr, text in self.measure.identity().items():
            self.settings.setValue(f"measure/{attr}", text)

    def _hover_mm(self):
        return float(self._approach()["hover_mm"])

    def _settle_ms(self):
        """Photo settle time of the procedure (ms): the run's own value once it has started."""
        p = self._proc
        if p is not None and p.get("settle_ms") is not None:
            return p["settle_ms"]
        return int(round(self.measure.settle_ms.value()))

    def _hover_text(self):
        return f"{self._hover_mm():g} mm"

    def start_procedure(self):
        """'Do whole measuring procedure': home X/Y (the saved calibration is used), then for EVERY
        part of the plate in manifest order: just above it, first touch (indentation 0, photo),
        `steps` x `step_mm` deeper with a photo at each step, stopping early at the max force, then
        up to the travel height and on to the next part. A part without contact or out of reach is
        skipped (noted in procedure.json). At the end the sensor goes back to just above the last
        part. All photos, measurements.csv and procedure.json go into one new folder
        <photo folder>/<date_start time>."""
        if self._other_tab_active or self.thread is not None or self._measuring or self._proc:
            return
        if self.autocal.active:
            self.measure.set_status("The automatic calibration is running: wait until it is done.", "error")
            return
        if self.wizard is not None and self.wizard.isVisible() and self.wizard.state in ("moving", "jog",
                                                                                         "sending"):
            self.measure.set_status("Finish or close the calibration window first: a run keeps the "
                                    "calibration it starts with.", "error")
            return
        if not self.photo.feed.connected:
            self.measure.set_status("No camera connected: the procedure takes a photo at every step.", "error")
            return
        problem = self._load_cell_problem()
        if problem:
            self.measure.set_status(problem, "error")
            return
        manifest = calibration.manifest_for(self.model_path) if self.model_path else None
        try:
            settings = machine_settings.load()
        except machine_settings.SettingsError as e:
            self.measure.set_status(str(e), "error")
            return
        # follow-up #5: everything the run uses, taken once now and used for every point
        snapshot = self._run_snapshot(manifest, settings)
        benchmark, targets = None, None
        if self._benchmark_plate:
            try:
                acq = self.measure.acquisition(procedure=True)
                plan = self._plan_benchmark(manifest, settings, acq)
                self._require_benchmark_targets(plan)
            except measure.MeasureError as e:
                self.measure.set_status(str(e), "error")
                return
            targets = plan.targets
            t = max(targets, key=lambda target: target.travel_z)
            points, skipped = list(range(len(targets))), []
            benchmark = plan.provenance(manifest, acq)
            benchmark["acquisition"]["slow_speed_mm_s"] = snapshot["approach"]["slow_speed_mm_s"]
        else:
            result = self._legacy_procedure_targets(snapshot["manifest"], settings, snapshot["cal"],
                                                    snapshot["approach"]["hover_mm"])
            if result is None:
                return
            t, points, skipped, targets = result
        stop_g = self.measure.max_force.value()
        if stop_g >= settings.forces.max_force_g:
            self.measure.set_status(f"Max force must stay below {settings.forces.max_force_g:g} g "
                                    "([forces] max_force_g).", "error")
            return
        if not self.photo.lighting.begin_capture("procedure"):
            self.measure.set_status(PENDING_MESSAGE, "error")
            return
        start = datetime.now()
        try:    # this run's own new folder (date_time, _2, _3... when taken), before anything is written
            folder = run_folder.reserve(self.photo.folder(), start.strftime("%Y-%m-%d_%H-%M-%S"))
        except run_folder.ReserveError as e:
            self.photo.lighting.end_capture("procedure")
            self.measure.set_status(f"Cannot create the run folder ({e}): no {run_manifest.FILE_NAME} "
                                    "written. The procedure did not start.", "error")
            return
        self._proc = {"stage": "home", "start": start, "travel_z": t.travel_z, "source": t.source,
                      "benchmark": benchmark, "targets": targets, "snapshot": snapshot,
                      "plate": snapshot["plate"],
                      "camera": measure.camera_orientation(settings),
                      "folder": folder,
                      "stop_g": stop_g, "step_mm": self.measure.step_mm.value(),
                      "indentation_mode": self.measure.indentation_mode.currentData(),
                      "settle_ms": snapshot["approach"]["photo_settle_ms"],
                      "trace": None, "traces_due": [],
                      "raw_photos": self.photo.raw_photos.isChecked(),
                      "steps": self.measure.n_steps.value(), "queue": points, "n_points": len(points),
                      "slide_mm": self.printer.slide_setting(), "slides": [], "slide": None,
                      "refs": self.measure.reference_photos.isChecked(), "ref": None,
                      "point": None, "done": 0, "photos": [], "points": list(skipped),
                      "photo_name": None, "last_travel_mm": None, "at_limit": False, "wait_hello": False}
        try:                        # the run's provenance snapshot, before anything moves
            run_manifest.write(folder, self._run_manifest(self._proc, settings), self.model_path)
        except Exception as e:      # noqa: BLE001 - no manifest, no run
            self._proc = None
            self._apply_run_lock()
            self.photo.lighting.end_capture("procedure")
            reason = str(e) if isinstance(e, run_manifest.ManifestError) else \
                f"Cannot write {run_manifest.FILE_NAME}: {e}"
            self.measure.set_status(f"{reason} The procedure did not start.", "error")
            return
        self._proc.update(failed_photos=[], status="running", log_error=None)
        if not self._write_procedure_log(self._proc, "running"):     # every run: no log, no run
            error = self._proc["log_error"]
            self._proc = None
            self._apply_run_lock()
            self.photo.lighting.end_capture("procedure")
            self.measure.set_status(f"Cannot write procedure.json in the run folder ({error}). "
                                    "The procedure did not start.", "error")
            return
        self.photo.log_owned.add(folder)      # measurements.csv is written from procedure.json's records
        self._apply_run_lock()                # nothing the run recorded may change until it ends
        self._set_measure_buttons(False)
        self._set_contact(None)
        # the identity this run records, in the activity log: a value left from an earlier sensor shows
        ident = self.measure.identity()
        polymer = (ident.get("sensor_polymer") or "").strip().splitlines()
        self.activity.report("Measure", f"Run {folder.name}: sensor {ident.get('sensor_id') or '(not entered)'}; polymer: "
                              f"{polymer[0] if polymer else '(not entered)'}")
        self._measuring = HOME_LABEL
        self._benchmark_stopped = False
        self._arm_measure_timeout(self.MEASURE_ANSWER_MS)
        if self.server.is_running():
            self._procedure_send_home()
        else:
            self._proc["wait_hello"] = True
            self.open_calibrator()
            self.measure.set_status("Procedure: starting the printer connection...", "busy")

    def _run_manifest(self, p, settings):
        """run_manifest.json for the procedure `p` that is about to start (see run_manifest.py)."""
        ph = self.photo
        state = ph.feed.camera_state() if hasattr(ph.feed, "camera_state") else {}
        device = state.get("device") or {}
        acquisition = {
            # exposure_ms / gain: the panel's values (the request); *_applied: the device's readback
            # (null when the backend gives none or configuring failed: settings_error)
            "camera": {"model": device.get("model"), "serial": device.get("serial"),
                       "connected": bool(ph.feed.connected),
                       "exposure_ms": ph.exposure.value(), "gain": ph.gain.value(),
                       **{k: v for k, v in state.items() if k != "device"}},
            "capture_format": "FITS (full-resolution 12-bit raw Bayer)" if p["raw_photos"] else "TIFF",
            "led_ring": ph.lighting.state(),
            "photo_settle_ms": p["settle_ms"],
        }
        procedure = {
            "max_force_g": p["stop_g"], "step_mm": p["step_mm"], "steps_per_part": p["steps"],
            "indentation_compensation": indentation.provenance(p["indentation_mode"]),
            "slide_after_deepest_mm": p["slide_mm"],
            "reference_photos": bool(p.get("refs")),
            "slide_speed_mm_s": self.SLIDE_SPEED_MM_S if p["slide_mm"] else None,
            **{k: v for k, v in p["snapshot"]["approach"].items() if k != "photo_settle_ms"},
            "cone_head_positions": p["snapshot"]["cone_head_positions"],
            "settings_locked_during_run": True,
            "travel_z": p["travel_z"], "points_planned": p["n_points"],
            "points_skipped_up_front": len(p["points"]), "tactile_mnist": p["benchmark"] is not None,
        }
        return run_manifest.build(
            run_id=p["folder"].name, started=p["start"], settings=settings, plate_path=p["plate"],
            acquisition=acquisition, sensor=self.measure.identity(),
            sensor_profile=run_manifest.sensor_profile(getattr(self, "sensor_profiles", None)),
            procedure=procedure, calibration_source=p["source"], camera_orientation=p.get("camera"),
            folder_reserved=True,                # p["folder"] came from run_folder.reserve
            effective_scale=self._force_scale)

    def _legacy_procedure_targets(self, manifest, settings, cal, hover):
        """(first target, reachable part indices, skipped records, target per part index or None),
        all planned once from the run's snapshot; None (reason in the status) when nothing is reachable."""
        try:
            t = measure.hover_target(manifest, settings, cal, part_index=0, hover=hover)
        except measure.MeasureError as e:
            if not (manifest and manifest.get("parts")) or "out of reach" not in str(e):
                self.measure.set_status(str(e), "error")
                return
            t = None
        # which parts can the sensor reach? the others are skipped
        points, skipped, targets = [], [], [None] * len(manifest["parts"])
        for i, part in enumerate(manifest["parts"]):
            try:
                ti = measure.hover_target(manifest, settings, cal, part_index=i, hover=hover)
                points.append(i)
                targets[i] = ti
                t = t or ti
            except measure.MeasureError as e:
                skipped.append({"point": i + 1, "object": part["id"], "result": f"skipped: {e}"})
        if not points:
            self.measure.set_status("No part of this plate is within reach of the sensor.", "error")
            return
        return t, points, skipped, targets

    def _run_snapshot(self, manifest, settings):
        """What a procedure uses, taken once at its start (follow-up #5): the effective machine
        settings (incl. the sensor offset), the plate path and its manifest, the calibration points and
        the cone head positions they give, and the approach values. Every point of the run uses this;
        run_manifest.json and procedure.json record it."""
        cal = copy.deepcopy(self.left.cal_points())
        heads, _source = measure.machine_points(cal, settings, manifest)
        return {"settings": settings, "plate": Path(self.model_path) if self.model_path else None,
                "manifest": copy.deepcopy(manifest), "cal": cal,
                "cone_head_positions": ({k: [round(float(v), 4) for v in xy] for k, xy in heads.items()}
                                        if heads else None),
                "approach": self._approach()}

    def _procedure_send_home(self):
        p = self._proc
        if self.server.home(p["travel_z"], HOME_LABEL):
            self.measure.set_status("Procedure: bed to a safe height, then homing X and Y...", "busy")
        else:
            self._measure_done("The printer connection does not respond.", "error")

    def _procedure_where(self):
        p = self._proc
        done = p["n_points"] - len(p["queue"])
        obj = self._hover_target.part_id if getattr(self, "_hover_target", None) is not None else ""
        unit = "Touch" if p["benchmark"] is not None else "Part"
        return f"{unit} {done} of {p['n_points']} (point {p['point'] + 1}, {obj})"

    def _procedure_next_point(self):
        """On to the next part (the calibrator lifts to the travel height first), or the end."""
        p = self._proc
        if not p["queue"]:
            message = "Benchmark acquisition finished." if p["benchmark"] is not None else "All parts measured."
            self._procedure_finish(message, "ok")
            return
        p["point"] = p["queue"].pop(0)
        p.update(stage="hover", done=0, last_travel_mm=None, at_limit=False, target_indentation_mm=0.0,
                 staged_step=None, contact_over_max=False)
        p["points"].append({"point": p["point"] + 1, "object": None, "result": "started", "steps_done": 0,
                            "photos": 0})
        if p["benchmark"] is not None:
            t = p["targets"][p["point"]]
            p["points"][-1].update(touch_id=t.touch_id, bed_x=t.bed_x, bed_y=t.bed_y)
        self.hover_above_point(p["point"])
        if self._measuring is None:
            self._procedure_finish(f"Could not go to point {p['point'] + 1}.", "error", retract=False)
        else:
            self.measure.set_status(f"{self._procedure_where()}: to {self._hover_text()} above it...", "busy")

    def _procedure_point_done(self, result):
        p = self._proc
        if (p.get("refs") and self._contact is not None and not str(result).startswith("skipped")
                and p.get("recovery_for") != p["point"]):
            # a recovery reference: lift back off the part (hover), photo, then on
            p["recovery_for"], p["recovery_result"] = p["point"], result
            p["stage"] = "recover"
            self.hover_above_point(p["point"])
            if self._measuring is None:
                self._procedure_finish(f"Could not lift off point {p['point'] + 1} for its recovery photo.",
                                       "error", retract=False)
            else:
                self.measure.set_status(f"{self._procedure_where()}: lifting off for the recovery photo...", "busy")
            return
        rec = p["points"][-1]
        rec.update(result=result, steps_done=p["done"])
        if p["benchmark"] is not None:
            rec.setdefault("status", "force_limited" if p["at_limit"] else "completed")
        self._procedure_trace_end(p)
        if not self._write_procedure_log(p, "running"):
            self._procedure_log_failed()
            return
        self._procedure_next_point()

    def _procedure_next(self, level, text):
        """Called after every move of the procedure (and its result)."""
        p = self._proc
        if p is None:
            return
        stage = p["stage"]
        if stage == "step" and level == "error" and self._last_touch_status == "limit":
            p["at_limit"] = True                  # max force reached: photo of this spot (if it moved), next part
            if self._contact is not None and p["last_travel_mm"] is not None \
                    and abs(self._contact["depth_mm"] - p["last_travel_mm"]) < 1e-4:
                self._procedure_deepest_done(f"max force {p['stop_g']:g} g reached")
            else:
                self._procedure_photo()
            return
        if stage == "touch" and level == "error" and self._last_touch_status in ("no_contact", "clearance"):
            if p["benchmark"] is not None:
                p["points"][-1]["status"] = "missed" if self._last_touch_status == "no_contact" else "unsafe"
            self._procedure_point_done(f"skipped: {text}")     # e.g. a part that did not print
            return
        if level == "error":
            if stage == "retract":
                p["retract"] = {"ok": False, "message": text}
            self._procedure_finish(f"Stopped ({stage}): {text}", "error", retract=False)
            return
        if stage == "home":
            self._procedure_next_point()
        elif stage == "hover":
            p["points"][-1]["object"] = self._hover_target.part_id
            p["trace"] = (p["points"][-1], acquisition.now())      # the force trace starts with the approach
            if p.get("refs"):                   # an unloaded reference of this part first
                p["ref"] = "unloaded"
                self._procedure_photo()
                return
            self._procedure_start_touch()
        elif stage == "touch":
            if self._contact is None:
                self._procedure_finish("No first touch.", "error", retract=False)
                return
            # review 2026-12-14: a first contact already at/over the max force still asked for a step;
            # now that part ends after its contact photo, and the record says why
            f0 = self._contact.get("force_g")
            if f0 is not None and abs(f0) >= p["stop_g"]:
                p["at_limit"] = p["contact_over_max"] = True
                p["points"][-1]["decision"] = (f"contact force {abs(f0):.1f} g already at/over the max force "
                                               f"{p['stop_g']:g} g: no press steps")
            self._procedure_photo()
        elif stage == "recover":                # lifted off the part after its last press
            p["ref"] = "recovery"
            self._procedure_photo()
        elif stage == "step":
            p["done"] += 1
            self._procedure_photo()
        elif stage == "slide":
            self._procedure_photo()
        elif stage == "slide_back":
            self._procedure_next_slide()
        elif stage == "retract":
            p["retract"] = {"ok": True, "message": text}
            self._procedure_finish(p.get("result", "Done."), p.get("result_level", "ok"), retract=False)

    def _procedure_start_touch(self):
        """Creep up to the part (after the hover, or after its unloaded reference photo)."""
        p = self._proc
        p["stage"] = "touch"
        self.creep_to_object()
        if self._measuring is None:
            self._procedure_finish("Could not start the touch.", "error", retract=False)
        else:
            self.measure.set_status(f"{self._procedure_where()}: very slowly up until the sensor "
                                    "touches it...", "busy")

    def _procedure_deepest_done(self, result):
        """The deepest press of this part is done (all steps, or the max force): with 'Slide after
        deepest touch' on, slide the pressed sensor +X, -X, +Y, -Y (photo after each, back to the
        middle after each), then on to the next part."""
        p = self._proc
        d = p.get("slide_mm")
        if not d or self._contact is None:
            return self._procedure_point_done(result)
        p["slide_result"] = result
        p["slides"] = [(name, sx * d, sy * d) for name, sx, sy in self.SLIDES]
        p["points"][-1]["slides"] = []
        self._procedure_next_slide()

    def _procedure_next_slide(self):
        p = self._proc
        if not p["slides"]:
            p["slide"] = None
            return self._procedure_point_done(p.pop("slide_result", "done"))
        p["slide"] = p["slides"].pop(0)
        name, dx, dy = p["slide"]
        p["stage"] = "slide"
        if self._start_slide(dx, dy, f"slide {name}"):
            self.measure.set_status(f"{self._procedure_where()}: sliding the pressed sensor {abs(dx or dy):g} mm "
                                    f"in {name}...", "busy")

    def _procedure_slide_back(self):
        p = self._proc
        name, dx, dy = p["slide"]
        p["stage"] = "slide_back"
        if self._start_slide(-dx, -dy, f"slide back from {name}"):
            self.measure.set_status(f"{self._procedure_where()}: back to the middle after the {name} slide...",
                                    "busy")

    def _start_slide(self, dx, dy, label):
        """Relative X/Y move of the head with the sensor pressed in (IPC slide, answered goto_done)."""
        self._measuring = label
        self._arm_measure_timeout(self.MEASURE_ANSWER_MS)
        if not self.server.slide(dx, dy, self.SLIDE_SPEED_MM_S * 60.0, label):
            self._measure_done("The printer connection does not respond.", "error")
            return False
        return True

    def _procedure_photo(self):
        self._proc["stage"] = "photo"
        timer = getattr(self, "_settle_timer", None)
        if timer is None:               # precise: a coarse timer may fire up to 5 % early
            timer = self._settle_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.timeout.connect(self._procedure_snap)
        timer.start(self._settle_ms())

    # ---------------- a camera that drops out ----------------
    def camera_connected(self):
        return bool(getattr(self.photo.feed, "connected", False))

    def wait_for_camera(self, who, then, alive):
        """The camera is gone (a loose USB cable, a camera that reset): `who` waits instead of being
        stopped. A status and one phone notification (ntfy) per outage; when the camera is back,
        then() runs if alive() still holds (STOP / cancel in the meantime: nothing happens). The
        camera feed keeps trying to open the camera by itself, and a photo or frame asked for before
        it dropped stays queued and is taken once it is back (the bed stands still meanwhile)."""
        first = not any(w[2]() for w in self._camera_waits)
        self._camera_waits.append([who, then, alive])
        text = (f"Camera disconnected: {who} waits until it is back (check its USB cable; it is "
                "looked for every few seconds).")
        self.measure.set_status(text, "error")
        if first and self.notifier.configured():
            self.notifier.send(text, "Camera disconnected", priority=5, tags=("warning",))
        if self.camera_connected():              # back already (or it never went): go on
            QTimer.singleShot(0, self, lambda: self._on_camera_state(True, "Camera connected"))

    def _on_camera_state(self, connected, message=""):
        if not connected or not self._camera_waits:
            return
        waits, self._camera_waits = self._camera_waits, []
        live = [w for w in waits if w[2]()]
        if not live:
            return
        self.measure.set_status(f"Camera back: {live[0][0]} goes on.", "ok")
        if self.notifier.configured():
            self.notifier.send(f"Camera back: {live[0][0]} goes on.", "Camera back", priority=3,
                               tags=("camera",))
        for _, then, _ in live:
            QTimer.singleShot(0, self, then)

    def _procedure_reference_tag(self):
        """Tag of an unloaded / recovery reference photo: no indentation, the live force when fresh."""
        now = acquisition.now()
        tag = {"object": self._hover_target.part_id, "depth_mm": None, "force_g": float("nan")}
        if self._live_force:
            age = now - getattr(self, "_live_force_at", float("-inf"))
            tag.update(force_age_s=round(age, 3) if math.isfinite(age) else None,
                       force_time_basis=getattr(self, "_live_force_basis", "received"),
                       force_age_limit_s=self.LIVE_FORCE_MAX_AGE_S)
            if age <= self.LIVE_FORCE_MAX_AGE_S:
                tag["force_g"] = self._live_force[-1]
        if not math.isfinite(tag["force_g"]):
            tag.update(force_stale=True, force_note="No fresh force from the calibrator for this reference photo.")
        if self._hover_target.touch_id is not None:
            tag["touch_id"] = self._hover_target.touch_id
        return tag

    def _procedure_reference_snap(self, p):
        """The unloaded (before the first touch) or recovery (after lifting off) photo of this part."""
        ref, t = p["ref"], self._hover_target
        tag = dict(self._procedure_reference_tag(), reference=ref)
        requested = acquisition.now()
        name = self.photo.take_tagged(p["folder"], tag, raw=p["raw_photos"])
        if name is None and not self.camera_connected():
            self.wait_for_camera("the measuring run", self._procedure_snap,
                                 lambda: self._proc is p and p["stage"] == "photo")
            return
        if name is None:
            self._procedure_finish("No camera connected: photo not taken.", "error")
            return
        p["photo_name"] = name
        p["attempts"] = p.get("attempts", 0) + 1
        force = tag["force_g"]
        p["pending"] = {
            "file": name, "time": datetime.now().isoformat(timespec="milliseconds"),
            "attempt_id": p["attempts"], "phase": ref, "reference": True, "completed_steps": p["done"],
            "point": p["point"] + 1, "object": tag["object"], "step": p["done"],
            "indentation_mm": None, "z_travel_mm": None,
            "force_g": round(force, 2) if math.isfinite(force) else None,
            "head_x": round(t.x, 3), "head_y": round(t.y, 3), "head_z": round(t.z, 4),
            "bed_x": t.bed_x, "bed_y": t.bed_y, "part_top_z": t.top_z, "at_max_force": False,
            "note": ("before the first touch of this part: the sensor hovers above it" if ref == "unloaded"
                     else "after the last press of this part: the sensor has lifted back off it")}
        for key in ("force_stale", "force_note", "force_age_s", "force_time_basis", "force_age_limit_s", "touch_id"):
            if key in tag:
                p["pending"][key] = tag[key]
        p["acq"] = {"requested": requested, "move_ended": self._move_ended_at, "z_reported": None,
                    "z_commanded": None, "contact_z": None,
                    "force_stale": tag.get("force_note") if tag.get("force_stale") else None}
        token = self._timeout_token = self._timeout_token + 1
        QTimer.singleShot(self.PHOTO_ANSWER_MS, self, lambda: self._procedure_photo_timed_out(token))

    def _procedure_snap(self):
        p = self._proc
        if p is None or p["stage"] != "photo":
            return
        if p.get("ref"):
            return self._procedure_reference_snap(p)
        tag = self._photo_tag(indentation_mode=p["indentation_mode"])
        slide = p.get("slide")
        if tag and slide is not None:           # a photo after a slide: the direction goes into the name
            tag.update(slide=slide[0], slide_mm=abs(slide[1] or slide[2]))
        requested = acquisition.now()           # S07: the photo is asked for now (acquisition record)
        name = self.photo.take_tagged(p["folder"], tag, raw=p["raw_photos"]) if tag else None
        if name is None and tag and not self.camera_connected():
            # wait for the camera instead of ending the run (the bed stays where it is)
            self.wait_for_camera("the measuring run", self._procedure_snap,
                                 lambda: self._proc is p and p["stage"] == "photo")
            return
        if name is None:
            self._procedure_finish("No camera connected: photo not taken.", "error")
            return
        c, t = self._contact or {}, self._hover_target
        travel_mm, depth_mm = c["depth_mm"], tag["depth_mm"]
        p["photo_name"], p["last_travel_mm"] = name, travel_mm
        z0 = c.get("z0")
        settled = c.get("force_g")              # the touch_done force: None when it was not reported
        # review 2026-12-14: a limit photo repeated the step number of the photo before it. Each photo
        # now has its own attempt_id and says in which phase it was taken; step stays the number of
        # completed steps (completed_steps, the same value) for older readers.
        p["attempts"] = p.get("attempts", 0) + 1
        phase = ("slide" if slide is not None else "contact" if p.get("contact_over_max") and p["done"] == 0
                 else "limit" if p["at_limit"] else "contact" if p["done"] == 0 else "press")
        p["pending"] = {
            "file": name, "time": datetime.now().isoformat(timespec="milliseconds"),
            "attempt_id": p["attempts"], "phase": phase, "completed_steps": p["done"],
            "point": p["point"] + 1, "object": tag["object"], "step": p["done"],
            "indentation_mm": None if depth_mm is None else round(depth_mm, 4),
            "z_travel_mm": round(travel_mm, 4), "contact_force_g": c.get("contact_force_g"),
            "force_g": round(tag["force_g"], 2), "force_settled_g": None if settled is None else round(settled, 2),
            "head_x": round(t.x, 3), "head_y": round(t.y, 3),
            "head_z": None if z0 is None else round(z0 - travel_mm, 4),
            "contact_z": None if z0 is None else round(z0, 4),
            "bed_x": t.bed_x, "bed_y": t.bed_y, "part_top_z": t.top_z,
            "at_max_force": bool(p["at_limit"]),
            "over_max_force": None if tag["force_g"] is None or not math.isfinite(tag["force_g"])
            else abs(tag["force_g"]) >= p["stop_g"]}
        if p["indentation_mode"] == indentation.STAGED and slide is None:
            target = p["target_indentation_mm"]
            p["pending"].update(target_indentation_mm=round(target, 4),
                                target_reached=None if depth_mm is None else
                                abs(target - depth_mm) <= indentation.TOLERANCE_MM)
            if p["done"] > 0:                   # how the step got there (None: the calibrator did not say)
                record = p.get("staged_step") or {}
                p["pending"].update(staged_moves=record.get("moves"),
                                    staged_stop_reason=record.get("stop_reason"))
        if tag.get("force_stale"):              # no fresh live force: null (not NaN, invalid JSON) + why
            p["pending"]["force_g"] = None
            p["pending"]["force_stale"], p["pending"]["force_note"] = True, tag.get("force_note", "")
        for key in ("force_age_s", "force_time_basis", "force_age_limit_s", "depth_note"):
            if key in tag:
                p["pending"][key] = tag[key]
        if t.touch_id is not None:
            p["pending"]["touch_id"] = t.touch_id
        if slide is not None:                   # the head stands beside the middle of the part
            p["pending"].update(slide=slide[0], slide_mm=round(abs(slide[1] or slide[2]), 4),
                                head_x=round(t.x + slide[1], 3), head_y=round(t.y + slide[2], 3))
        reported = self._last_touch_z
        p["acq"] = {"requested": requested, "move_ended": self._move_ended_at, "z_reported": reported,
                    # A single press commands its start Z (= the previous reported Z) - step_mm.
                    "z_commanded": (p["prev_z"] - p["step_mm"]) if p["indentation_mode"] != indentation.STAGED
                    and p["done"] > 0 and p.get("prev_z") is not None
                    and slide is None else None,
                    "contact_z": z0, "force_stale": tag.get("force_note") if tag.get("force_stale") else None}
        p["prev_z"] = reported
        token = self._timeout_token = self._timeout_token + 1
        QTimer.singleShot(self.PHOTO_ANSWER_MS, self, lambda: self._procedure_photo_timed_out(token))

    def _procedure_photo_timed_out(self, token):
        p = self._proc
        if p is not None and p["stage"] == "photo" and token == self._timeout_token                 and not self.camera_connected():
            # the camera dropped out after the photo was asked for: the request stays queued in the
            # feed and is taken once the camera is back; wait for it, then give it the usual time
            def rearm():
                t = self._timeout_token = self._timeout_token + 1
                QTimer.singleShot(self.PHOTO_ANSWER_MS, self, lambda: self._procedure_photo_timed_out(t))
            self.wait_for_camera("the measuring run", rearm,
                                 lambda: self._proc is p and p["stage"] == "photo")
            return
        if p is not None and p["stage"] == "photo" and token == self._timeout_token:
            self._procedure_photo_failed("The camera did not save the photo in time.")
            self._procedure_finish("The camera did not save the photo in time.", "error")

    def _procedure_photo_failed(self, reason):
        """A photo that was asked for but is not on disk: kept as an invalid record (failed_photos),
        never among the valid photos."""
        p = self._proc
        rec = p.pop("pending", None) or {"file": p.get("photo_name")}
        p["failed_photos"].append(run_status.mark_failed(rec, reason))
        p["photo_name"] = None

    def _procedure_log_failed(self):
        self._procedure_finish(f"Cannot update procedure.json / {run_status.CSV_NAME}: "
                               f"{self._proc.get('log_error')}", "error")

    FORCE_STREAM_BASIS = ("calibrator's 10 Hz force stream over IPC: each value is the mean of the newest "
                          "load cell samples (GUI.GUARD_WINDOW, ~50 ms); t = when its newest sample reached the "
                          "calibrator (else when the path programmer received it). Coarse: at most one value "
                          "per 0.1 s; the printer's metrics latency is not included")

    def _procedure_capture_done(self, path, error):
        """S07: the acquisition record (pathprogrammer/acquisition.py) of the procedure photo that was
        just saved; runs before _on_procedure_photo, which files p["pending"] into procedure.json."""
        p = self._proc
        if p is None or p["stage"] != "photo" or p["photo_name"] is None or error or path is None:
            return
        if Path(path) != p["folder"] / p["photo_name"] or "pending" not in p or "acq" not in p:
            return
        a = p.pop("acq")
        saved = acquisition.now()
        info = self.photo.feed.capture_info(path) if hasattr(self.photo.feed, "capture_info") else None
        completed, event = (info["frame_mono_s"], "frame_received") if info else (saved, "file_saved")
        # the record is built once the first force value AFTER the capture is in (_procedure_capture_record)
        p["acq_ready"] = {"a": a, "saved": saved, "info": info, "completed": completed, "event": event}
        self._procedure_capture_record(p)

    FORCE_AFTER_POLL_MS = 20     # how often the photo's record looks for the force value after the capture
    FORCE_AFTER_WAIT_S = 0.55    # and how long at most (the stream comes 10x/s)

    def _procedure_capture_record(self, p, final=False):
        """Build the photo's acquisition record. The force streams at 10 Hz but the photo is saved
        ~20 ms after its frame, so the first value AFTER the capture is usually not in yet: built that
        early, 19 of 22 photos (2026-12-08) had no force sample after the capture. So it waits for
        that value (False = not yet), at most until final (FORCE_AFTER_WAIT_S has passed: then
        'after' is null). No verdict: the facts only. True = built (or nothing to build)."""
        r = p.get("acq_ready")
        if r is None:
            return True
        samples = list(self._force_samples)
        if not final and acquisition.after(samples, r["completed"]) is None:
            return False
        p.pop("acq_ready")
        a, saved, info, completed, event = r["a"], r["saved"], r["info"], r["completed"], r["event"]
        notes = [f"live force stale at the request: {a['force_stale']}"] if a["force_stale"] else []
        rec = acquisition.record(
            source="measure_procedure", requested=a["requested"], completed=completed, completed_event=event,
            force_before=acquisition.before(samples, a["requested"]),
            force_after=acquisition.after(samples, completed), force_basis=self.FORCE_STREAM_BASIS,
            force_window=acquisition.window(samples, a["requested"], completed,
                                            "calibrator stream values between request and completion"),
            move_ended=a["move_ended"], move_ended_basis="the calibrator's touch_done / goto_done arrived",
            settle_configured_s=p["settle_ms"] / 1000.0,
            start_after_request=bool(info and info.get("start_after_request")),
            camera=None if not info else {
                "exposure_us": info.get("exposure_us"),
                **{k: info.get(k) for k in ("exposure_us_requested", "exposure_us_applied", "gain_requested",
                                            "gain_applied", "gain_unit", "settings_error", "device") if k in info},
                **(info.get("camera") or {})},
            z_commanded=a["z_commanded"], z_reported=a["z_reported"],
            z_reported_source=("calibrator touch_done z (" + (self._last_touch_z_source or
                               "printer M114 after the stop; source not reported") + ")"),
            contact_z=a["contact_z"], contact_z_source="first touch of this part (creep, touch_done z)",
            notes=notes)
        rec["file_saved"] = acquisition.stamp(saved)
        p["pending"]["acquisition"] = rec
        return True

    ENDED_RUNS_KEPT = 8          # ended procedure runs whose late photo saves are still filed

    def _late_procedure_photo(self, path, error):
        """A photo save for a run that has already ended (STOP, an error, a timeout): it is kept in
        that run's procedure.json under late_photos (not photos: it is not part of the run's data
        and does not change its status or counts), never as a row of measurements.csv."""
        if path is None:
            return
        p = self._ended_runs.get(Path(path).parent)
        if p is None or p is self._proc:
            return
        name = Path(path).name
        if any(r.get("file") == name for r in p["photos"] + p.get("failed_photos", []) + p.get("late_photos", [])):
            return
        pending = p.get("pending") or {}
        record = {k: v for k, v in pending.items() if k != "acquisition"} if pending.get("file") == name else {"file": name}
        if not error:
            try:
                if Path(path).stat().st_size <= 0:
                    error = f"{name} is empty"
            except OSError as e:
                error = f"{name} is not on disk ({e})"
        record.update(late=True, valid=not error, invalid_reason=error or None,
                      late_note="saved after the run had ended (STOP, error or timeout): kept for review, "
                                "not part of the run's photos")
        p.setdefault("late_photos", []).append(record)
        self._write_procedure_log(p, p.get("final_result", p["end_result"][0]))

    def _on_procedure_photo(self, path, error):
        p = self._proc
        if p is None or p["stage"] != "photo" or p["photo_name"] is None:
            return
        if path is not None and Path(path) != p["folder"] / p["photo_name"]:
            return
        if not error:
            try:
                if Path(path).stat().st_size <= 0:
                    error = f"{Path(path).name} is empty"
            except (OSError, TypeError) as e:
                error = f"{p['photo_name']} is not on disk after saving ({e})"
        if not error and "acq_ready" in p:
            # wait (the bed stands still) for the force value after the capture, at most the gap limit
            late = acquisition.now() - p["acq_ready"]["completed"] > self.FORCE_AFTER_WAIT_S
            if not self._procedure_capture_record(p, final=late):
                QTimer.singleShot(self.FORCE_AFTER_POLL_MS, self, lambda: self._on_procedure_photo(path, error))
                return
        self._timeout_token += 1
        if error:
            self._procedure_photo_failed(error)
            self._procedure_finish(f"Photo not saved: {error}", "error")
            return
        p["photos"].append(run_status.mark_saved(
            dict(p.pop("pending", None) or {"file": p["photo_name"]}, path=str(path))))
        p["photo_name"] = None
        p["points"][-1]["photos"] += 1
        if not self._write_procedure_log(p, "running"):
            self._procedure_log_failed()
            return
        ref = p.pop("ref", None)
        if ref == "unloaded":
            self._procedure_start_touch()
        elif ref == "recovery":
            self._procedure_point_done(p.pop("recovery_result", "done"))
        elif p.get("slide") is not None:
            p["points"][-1].setdefault("slides", []).append(p["slide"][0])
            self._procedure_slide_back()
        elif p.get("contact_over_max"):
            self._procedure_deepest_done(f"max force {p['stop_g']:g} g reached at contact")
        elif p["at_limit"]:
            self._procedure_deepest_done(f"max force {p['stop_g']:g} g reached")
        elif p["done"] >= p["steps"]:
            self._procedure_deepest_done(f"all {p['steps']} steps done")
        else:
            p["stage"] = "step"
            if self._start_step(p["step_mm"], p["stop_g"]):
                self.measure.set_status(f"{self._procedure_where()}: step {p['done'] + 1} of {p['steps']} "
                                        f"({len(p['photos'])} photos so far)...", "busy")

    TRACE_MARGIN_S = 1.0         # the force trace of a part: from this long before its approach ...
    TRACE_AFTER_MS = 1300        # ... to this long after its last touch (+ time for the last samples)
    TRACE_KEEP = 300_000         # samples kept in memory (minutes even at a fast metrics rate)
    TRACE_COLUMNS = ["t_mono_s", "force_g", "raw"]

    def _procedure_trace_end(self, p):
        """The part's last touch (and slides) are over: its trace is stored TRACE_MARGIN_S later."""
        if p.get("trace") is None:
            return
        rec, t0 = p["trace"]
        p["trace"] = None
        p["traces_due"].append((rec, t0 - self.TRACE_MARGIN_S, acquisition.now() + self.TRACE_MARGIN_S))
        QTimer.singleShot(self.TRACE_AFTER_MS, self, lambda: self._procedure_store_traces(p))

    def _procedure_store_traces(self, p, final=False):
        """Copy every load cell sample in each due part's window into its record (force_trace) and
        rewrite procedure.json. final: the run ends, store what has arrived."""
        now = acquisition.now()
        due = [d for d in p["traces_due"] if final or now >= d[2]]
        if not due:
            return
        samples, tares = list(self._force_trace), list(self._force_tares)
        for d in due:
            rec, t0, t1 = d
            p["traces_due"].remove(d)
            rows = [[round(t, 6), round(g, 3), r] for t, g, r in samples if t0 <= t <= t1]
            zero = [[round(t, 6), z] for t, z in tares if t <= t0][-1:] + \
                   [[round(t, 6), z] for t, z in tares if t0 < t <= t1]
            rec["force_trace"] = {
                "columns": self.TRACE_COLUMNS, "n": len(rows),
                "from_mono_s": round(t0, 6), "to_mono_s": round(min(t1, now), 6),
                "window": (f"{self.TRACE_MARGIN_S:g} s before the approach to this part started until "
                           f"{self.TRACE_MARGIN_S:g} s after its last touch / slide ended"
                           + ("" if now >= t1 else "; the run ended before the end of the window")),
                "clock": "host time.perf_counter() s when the sample reached the calibrator; the same clock "
                         "as the photos' acquisition records (mono_s)",
                "force_g": "tared load cell force in grams, pressing = positive (with the calibrator's tare "
                           "when it was sent; the calibrator tares again before every first touch)",
                "raw": "the untared value from the printer's metrics (firmware raw x scale)",
                "scale_g_per_unit": self._force_scale,
                "tare_raw": zero, "tare_note": "[t_mono_s, raw zero]: the tare in force at the start and every change",
                "samples": rows}
        if not final and self._proc is p and not self._write_procedure_log(p, "running"):
            self._procedure_log_failed()

    def _procedure_finish(self, result, level, retract=True):
        """End of the procedure: write procedure.json, then (normally) lift the sensor back to just
        above the last part; the result is shown once that move is done."""
        p = self._proc
        if p is None:
            return
        if p.get("end_result") is None:      # what the data are: decided by the FIRST end; a failed retract does not change it
            p["end_result"] = (result, level)
        if retract and p["stage"] != "retract" and p["point"] is not None and self.server.is_running():
            # status stays "running" (+ finishing) until the traces and the final write are done: a crash
            # during the retract must not leave a file that claims a complete run
            p["stage"], p["result"], p["result_level"], p["finishing"] = "retract", result, level, True
            if not self._write_procedure_log(p, result):
                p["end_failed"] = True
            self.hover_above_point(p["point"])
            if self._measuring is not None:
                self.measure.set_status(f"{result} Lifting the sensor back to {self._hover_text()} above the part...", "busy")
                return
        self._proc = None
        self._apply_run_lock()                # every end (finish, STOP, error, log failure) unlocks
        self.photo.lighting.end_capture("procedure")
        self._set_measure_buttons(self._measuring is None)
        if p["benchmark"] is not None:
            try:
                sheet = write_grid_contact_sheet(p["folder"], p["benchmark"]["locations"], p["points"], p["photos"])
            except (OSError, ValueError) as e:
                p["benchmark"]["grid_contact_sheet_error"] = str(e)
            else:
                if sheet is not None:
                    p["benchmark"]["grid_contact_sheet"] = sheet.name
        # the folder stays owned (log_owned): a save that arrives after the end must never append the
        # panel's own 5-column row under the procedure's header (review 2026-12-14); it is filed in
        # this run's procedure.json as a late photo instead (_late_procedure_photo)
        self._ended_runs[p["folder"]] = p
        while len(self._ended_runs) > self.ENDED_RUNS_KEPT:
            self._ended_runs.pop(next(iter(self._ended_runs)))
        self._procedure_trace_end(p)
        self._procedure_store_traces(p, final=True)
        first_result, first_level = p["end_result"]
        p["status"] = run_status.final_status(first_result, first_level, p["points"], p["photos"],
                                              p.get("failed_photos", ()), p.get("log_error"))
        if p.pop("end_failed", False):
            p["status"] = "failed"
        if p["status"] == "complete" and run_status.missing_traces(p["points"]):
            p["status"] = "partial"
            p.setdefault("status_reasons", []).append(
                "no force trace for point(s) " + ", ".join(str(r.get("point")) for r in run_status.missing_traces(p["points"])))
        p.pop("finishing", None)
        if p.get("log_error") and p["status"] != "aborted":
            p["status"] = "failed"
        p["final_result"] = result
        if not self._write_procedure_log(p, result):
            p["status"], level = "failed", "error"
            result = (f"{result} procedure.json could NOT be written ({p['log_error']}): "
                      "the run folder is incomplete.")
        elif p["status"] == "failed":
            level = "error"
        skipped = sum(1 for r in p["points"] if str(r.get("result", "")).startswith("skipped"))
        extra = f", {skipped} part(s) skipped" if skipped else ""
        c = run_status.counts(p["photos"], p.get("failed_photos", ()))
        if c["photos_invalid"]:
            extra += f", {c['photos_invalid']} photo(s) NOT saved"
        summary = f"{result} [{p['status']}] {c['photos_valid']} photos{extra} in {p['folder']}"
        self.measure.set_status(f"Procedure: {summary}", level)
        if self._seq is not None and self._seq["stage"] == "measure":
            self._seq_end(summary, level == "ok")
        else:
            self._notify_procedure(p, result, level, extra, c)

    def _notify_procedure(self, p, result, level, extra, c):
        """Phone notification (ntfy, when set up) at the end of a 'Do whole measuring procedure'
        started by hand; Print/Home and measure send their own. Not after STOP: the user is there."""
        if not self.notifier.configured() or str(result).startswith("Stopped with STOP"):
            return
        minutes = (datetime.now() - p["start"]).total_seconds() / 60
        took = f"{minutes / 60:.1f} h" if minutes >= 90 else f"{minutes:.0f} min"
        plate = Path(self.model_path).stem if self.model_path else "plate"
        if level == "ok":
            self.notifier.send(f"{plate}: {result} {c['photos_valid']} photos{extra} (took {took})",
                               "Measuring done", priority=4, tags=("white_check_mark",))
        else:
            self.notifier.send(f"{plate}: {result} {c['photos_valid']} photos{extra}", "Measuring stopped",
                               priority=5, tags=("warning",))

    _force_scale = None

    def _keep_force_samples(self, msg):
        """Every load cell sample of a calibrator force message (see ipc: samples [t, g, raw])."""
        try:
            for t, g, raw in msg.get("samples") or ():
                self._force_trace.append((float(t), float(g), float(raw)))
            if msg.get("scale") is not None:
                self._force_scale = float(msg["scale"])
            if msg.get("tare") is not None:
                tare = float(msg["tare"])
                if not self._force_tares or self._force_tares[-1][1] != tare:
                    self._force_tares.append((acquisition.now(), tare))
        except (TypeError, ValueError):
            pass

    def _write_procedure_log(self, p, result):
        """Rewrite procedure.json and measurements.csv (both from the same photo records, each via a
        temp file + replace). False when it failed; the reason is in p["log_error"]."""
        try:
            run_folder.require(p["folder"])     # the folder reserved at the start; never made again here
            data = {
                "start": p["start"].isoformat(timespec="seconds"),
                "end": datetime.now().isoformat(timespec="seconds"),
                "plate": str(p["plate"]) if p.get("plate") else None,
                "calibration": p["source"], "camera_orientation": p.get("camera"),
                "manifest": run_manifest.reference(),
                "max_force_g": p["stop_g"], "step_mm": p["step_mm"],
                "indentation_compensation": indentation.provenance(p["indentation_mode"]),
                "steps_per_part": p["steps"], "raw_photos": p["raw_photos"], "result": result,
                "slide_after_deepest_mm": p.get("slide_mm"),
                "reference_photos": bool(p.get("refs")),
                "photo_settle_ms": p.get("settle_ms"), "acquisition_schema": acquisition.SCHEMA_VERSION,
                "approach": (p.get("snapshot") or {}).get("approach"),
                "points": sorted(p["points"], key=lambda r: r["point"]),
                "photos": p["photos"],
                "status": p.get("status", "running"),
                **({"finishing": True} if p.get("finishing") else {}),
                **({"status_reasons": p["status_reasons"]} if p.get("status_reasons") else {}),
                **({"retract": p["retract"]} if p.get("retract") else {}),
                **({"late_photos": p["late_photos"]} if p.get("late_photos") else {}),
                **run_status.counts(p["photos"], p.get("failed_photos", ())),
                "failed_photos": p.get("failed_photos", [])}
            if p["benchmark"] is not None:
                data["tactile_mnist"] = p["benchmark"]
            if p.get("log_error"):
                data["log_error"] = p["log_error"]          # an earlier write failed
            text = _dumps_with_compact_traces(data)
            pending = p["folder"] / (run_status.CSV_NAME + ".tmp")
            pending.write_text(run_status.csv_text(p["photos"]), encoding="utf-8")
            pending.replace(p["folder"] / run_status.CSV_NAME)
            pending = p["folder"] / "procedure.json.tmp"
            pending.write_text(text, encoding="utf-8")
            pending.replace(p["folder"] / "procedure.json")
        except (OSError, ValueError) as e:
            p["log_error"] = str(e) or type(e).__name__
            return False
        return True

    def _set_measure_buttons(self, on):
        on = on and self._proc is None
        self.measure.benchmark.setEnabled(on)
        # the run's settings: locked during any run (the procedure uses its snapshot), and for a
        # benchmark plate also during its single moves
        settings_on = on if self._benchmark_plate else self._proc is None
        for w in (self.measure.max_force, self.measure.n_steps, self.measure.step_mm, self.measure.hover_mm,
                  self.measure.fast_speed, self.measure.slow_zone, self.measure.slow_speed,
                  self.measure.settle_ms, self.measure.indentation_mode, self.measure.reference_photos):
            w.setEnabled(settings_on)
        for attr in self.measure.IDENTITY:              # material / specimen / sensor ids, notes
            getattr(self.measure, attr).setEnabled(self._proc is None)
        for b in (self.measure.hover_btn, self.measure.touch_btn, self.measure.step_btn, self.measure.proc_btn,
                  self.measure.pickup_btn, self.measure.dock_x_btn, self.left.home_xy_btn):
            b.setEnabled(on)
        self.measure.set_dock_state(dock.state())
        self._update_next_button(on)

    def _part_count(self):
        if self._benchmark_plate:
            return len(self._benchmark_plan.targets) if self._benchmark_plan is not None else 0
        p = self._proc
        if p is not None and p.get("snapshot") is not None:
            manifest = p["snapshot"]["manifest"]
        else:
            manifest = calibration.manifest_for(self.model_path) if self.model_path else None
        return len(manifest.get("parts", [])) if manifest else 0

    def _update_next_button(self, on=True):
        """'Go to next point' once a point has been visited; it names the point it goes to."""
        i = self._point_index
        n = self._part_count()
        has_next = i is not None and i + 1 < n
        self.measure.next_btn.setEnabled(bool(on and has_next))
        if i is None:
            self.measure.next_btn.setText("Go to next point")
        elif has_next:
            self.measure.next_btn.setText(f"Go to next point (point {i + 2} of {n})")
        else:
            self.measure.next_btn.setText(f"Last point reached (point {i + 1} of {n})")

    def next_point(self):
        """'Go to next point': up to the travel height, over to the next part, just above it."""
        if self._point_index is None:
            self.measure.set_status("Go to point 1 first.", "error")
            return
        if self._point_index + 1 >= self._part_count():
            self.measure.set_status("This was the last point of the plate.", "info")
            return
        self.hover_above_point(self._point_index + 1)

    def _set_contact(self, contact):
        self._contact = contact
        if contact is None:
            self.measure.depth_label.setText("")
        else:
            self.measure.depth_label.setText(f"{contact['object']}: indentation {self._contact_depth_text(contact)}, "
                                             f"force {self._force_text(contact.get('force_g'))}")

    @staticmethod
    def _staged_record(value):
        """The staged step's moves and stop reason from a touch_done, or None when absent/malformed."""
        if not isinstance(value, dict) or not isinstance(value.get("moves"), list):
            return None
        def finite(v):                          # procedure.json is strict JSON: no NaN/inf
            return None if isinstance(v, float) and not math.isfinite(v) else v
        moves = [{k: finite(v) for k, v in m.items()} for m in value["moves"] if isinstance(m, dict)]
        reason = value.get("stop_reason")
        return {"moves": moves, "stop_reason": str(reason) if reason is not None else None}

    def _contact_depth_text(self, contact):
        depth_mm = contact["depth_mm"]
        if self._proc is not None and self._proc["indentation_mode"] != indentation.OFF:
            depth_mm = indentation.depth(depth_mm, contact.get("force_g"), contact.get("contact_force_g"))
        return "unknown" if depth_mm is None else f"{depth_mm:.3f} mm"

    @staticmethod
    def _force_or_none(value):
        """A force from a calibrator message as a float, or None when it is missing or not a number
        (never 0.0 in its place: a real 0.0 g stays 0.0)."""
        try:
            f = float(value)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) else None

    @staticmethod
    def _force_text(value):
        return "unknown" if value is None or not math.isfinite(value) else f"{value:.1f} g"

    @staticmethod
    def _contact_force(contact, value):
        """Store the force of a touch_done answer in the contact record, with when it arrived (the
        photo tag only uses it while it is as fresh as a live force)."""
        contact["force_g"] = value
        contact["force_at"] = acquisition.now() if value is not None else None
        return contact

    # The calibrator streams the force 10x per second and stops once its load cell data is older than
    # [forces] telemetry_max_age_s: a last value older than this is no longer "the force now".
    # The same limit applies to the contact force (touch_done) used when no live force was streamed.
    LIVE_FORCE_MAX_AGE_S = 1.0

    def _photo_tag(self, indentation_mode=indentation.OFF):
        """For 'Take photo' while measuring: object, indentation from the first touch and the force now.
        The force is the newest live force, or (when the calibrator never streamed one) the force of
        the last touch_done; either only while it is at most LIVE_FORCE_MAX_AGE_S old. Otherwise (stale
        or missing) force_g is NaN (not a number, so it can never pass for a measured value; NaN
        rather than None so every consumer can still format it), force_stale True and force_note says
        why; procedure.json stores it as null, the file name says F-unknown, the CSV cell is empty."""
        if self._contact is None:
            return None
        stale = None
        now = acquisition.now()             # the clock of _live_force_at / force_at
        age, basis = None, None
        if self._live_force:
            age = now - getattr(self, "_live_force_at", float("-inf"))
            basis = getattr(self, "_live_force_basis", "received")
            if age <= self.LIVE_FORCE_MAX_AGE_S:
                force = self._live_force[-1]
            else:
                force = float("nan")
                stale = (f"No fresh force from the calibrator (last value {age:.1f} s old, limit "
                         f"{self.LIVE_FORCE_MAX_AGE_S:g} s): the force of this photo is unknown.")
        else:
            value, at = self._contact.get("force_g"), self._contact.get("force_at")
            if at is not None:
                age, basis = now - at, "touch_done received"
            if value is None or at is None:
                force = float("nan")
                stale = ("No force from the calibrator: no live force was streamed and the last touch "
                         "reported none. The force of this photo is unknown.")
            elif now - at > self.LIVE_FORCE_MAX_AGE_S:
                force = float("nan")
                stale = (f"No live force from the calibrator and the last touch force is {now - at:.1f} s "
                         f"old (limit {self.LIVE_FORCE_MAX_AGE_S:g} s): the force of this photo is unknown.")
            else:
                force = value
        tag = {"object": self._contact["object"], "depth_mm": self._contact["depth_mm"], "force_g": force}
        if age is not None and math.isfinite(age):
            tag.update(force_age_s=round(age, 3), force_time_basis=basis,
                       force_age_limit_s=self.LIVE_FORCE_MAX_AGE_S)
        if indentation_mode != indentation.OFF:
            tag["depth_mm"] = indentation.depth(tag["depth_mm"], self._force_or_none(force),
                                                 self._contact.get("contact_force_g"))
            if tag["depth_mm"] is None and stale:
                tag["depth_note"] = "holder-corrected indentation unknown: it needs the force, which is unknown"
        if stale:
            tag["force_stale"], tag["force_note"] = True, stale
        if self._hover_target is not None and self._hover_target.touch_id is not None:
            tag["touch_id"] = self._hover_target.touch_id
        return tag

    def _send_measure_goto(self, args):
        x, y, z, label = args
        return self.server.goto(x, y, z, label, home_xy=self._needs_home, z_final=self._hover_target.z)

    def _measure_done(self, text, level):
        was = self._measuring
        self._measuring = None
        if was == MANUAL_JOG:
            self.printer.hardware_busy = False
            self.printer.refresh()
            self._manual_status(text)
        q = self._seq
        if (q is not None and level == "error" and q["stage"] == "pickup" and was == "sensor pickup"
                and dock.sensor_in_holder() and q.get("pickup_tries", 0) < self.SEQ_PICKUP_RETRIES):
            # refused before anything moved (the sensor is still in its holder for sure): try again by
            # itself instead of stopping the run (2026-12-08 the user had to press Home and measure)
            q["pickup_tries"] = q.get("pickup_tries", 0) + 1
            q["stage"] = "settle"
            text = (f"{text} Trying the pickup again in {self.SEQ_RETRY_MS // 1000} s "
                    f"({q['pickup_tries']} of {self.SEQ_PICKUP_RETRIES}).")
            level = "busy"
            QTimer.singleShot(self.SEQ_RETRY_MS, self, self._seq_pickup)
        elif self._seq is not None and level == "error" and (
                (self._seq["stage"] == "print" and was == "park head")
                or (self._seq["stage"] == "home" and was in ("park head", "home all"))
                or (self._seq["stage"] == "pickup" and was == "home x/y")):
            QTimer.singleShot(0, self, lambda: self._seq_fail(text))
        elif q is not None and level == "error" and q["stage"] == "pickup" and was == "sensor pickup":
            # the pickup failed (moved and no sensor seen, or refused again and again): a person
            # puts it on / checks it, then the run goes on (the user, 2026-12-08: no stop)
            QTimer.singleShot(0, self, lambda: self._seq_ask_sensor(text))
        self._pending_goto = self._pending_dock = self._after_park = None
        if level == "error":
            self._after_rehome = None
        self._timeout_token += 1
        self.measure.set_status(text, level)
        if self._proc is not None:            # the procedure decides what comes next
            QTimer.singleShot(0, self, lambda: self._procedure_next(level, text))
            return
        self._set_measure_buttons(True)

    def _arm_measure_timeout(self, ms):
        self._timeout_token += 1
        token = self._timeout_token
        self._timeout_ms = ms
        QTimer.singleShot(ms, self, lambda: self._measure_timed_out(token))

    def _measure_timed_out(self, token=None):
        if token is not None and token != self._timeout_token:
            return                            # a later move armed its own timeout
        if self._measuring:
            waited = getattr(self, "_timeout_ms", 0) / 1000
            stop = ""
            if self._measuring in ("touch", "step") and self.server.is_running():
                # the move may still be going: stop it (M410), but only an answer confirms it stopped
                stop = " A stop was sent; it is NOT confirmed that the bed stopped."
                self.server.halt()
            self._measure_done(f"Timed out: no answer from the printer after {waited:.0f} s.{stop} Is it "
                               "switched on and is the USB cable plugged in?", "error")

    def _measure_message(self, msg):
        kind = msg.get("type")
        if self._benchmark_stopped and kind in ("touch_done", "goto_done") and self._measuring:
            self._hovering = False
            self._set_contact(None)
            self._measure_done("Stopped with STOP. The sensor stays where it is.", "error")
            return
        if kind == "touch_done":
            self._last_touch_status = msg.get("status")
            self._last_touch_z = msg.get("z")       # the calibrator's M114 after the stop
            self._last_touch_z_source = msg.get("z_source")      # older calibrators do not say
        if kind in ("touch_done", "goto_done"):
            self._move_ended_at = acquisition.now()  # the move ended at or before this (acquisition record)
        if kind == "hello" and self._proc is not None and self._proc.get("wait_hello"):
            self._proc["wait_hello"] = False
            self._procedure_send_home()
        elif kind == "goto_done" and self._measuring == HOME_LABEL and msg.get("label") == HOME_LABEL:
            if msg.get("ok"):
                self._needs_home = False
                self._measure_done("X and Y homed.", "ok")
            else:
                self._measure_done(f"Homing X and Y failed: {msg.get('message', '')}", "error")
        elif kind == "hello" and self._pending_dock is not None:
            what, self._pending_dock = self._pending_dock, None
            if not (what() if callable(what) else getattr(self.server, what)()):
                self._measure_done("The printer connection does not respond; try again.", "error")
        elif (kind == "goto_done" and msg.get("label") in ("sensor pickup", "park head", "home all", "home x/y")
              and self._measuring == msg.get("label")):
            self._dock_done(msg)
        elif kind == "hello" and self._pending_goto is not None:
            args, self._pending_goto = self._pending_goto, None
            if self._send_measure_goto(args):
                self.measure.set_status(f"On the way to {self._measuring}...", "busy")
            else:
                self._measure_done("The printer connection does not respond; try again.", "error")
        elif (kind == "goto_done" and msg.get("label") == self._measuring
              and str(self._measuring).startswith("slide")):
            if msg.get("ok"):
                self._measure_done(str(msg.get("message", "")) or "Slid.", "ok")
            else:
                self._measure_done(f"Slide failed: {msg.get('message', '')}", "error")
        elif kind == "goto_done" and msg.get("label") == self._measuring:
            if msg.get("ok"):
                self._needs_home = False
                self._hovering = True
                t = self._hover_target
                self._point_index = self._target_index
                label = self._measuring
                self._measure_done(f"The sensor hovers {self._hover_text()} above {label} ({t.part_id}). Head X{t.x:.2f} Y{t.y:.2f} "
                                   f"Z{t.z:.2f} (from the {t.source}).", "ok")
            else:
                self._measure_done(f"Failed: {msg.get('message', '')}", "error")
        elif kind == "touch_done" and self._measuring == "step":
            if self._proc is not None and self._proc["indentation_mode"] == indentation.STAGED:
                self._proc["staged_step"] = self._staged_record(msg.get("staged"))
                if self._proc["points"]:        # kept per point even when no photo follows (limit, error)
                    self._proc["points"][-1].setdefault("staged_steps", []).append(
                        {"step": self._proc["done"] + 1, "status": msg.get("status"),
                         **(self._proc["staged_step"] or {})})
            z, force = msg.get("z"), self._force_or_none(msg.get("force_g"))
            c = self._contact
            if z is not None and c is not None:
                c["depth_mm"] = max(0.0, c["z0"] - float(z))
            if c is not None and (force is not None or z is not None):
                # the bed moved: the force before the step is no longer this spot's force (None if not sent)
                self._contact_force(c, force)
            self._set_contact(c)
            depth = f"Indentation {self._contact_depth_text(c)}, force {self._force_text(c.get('force_g'))}." if c else ""
            status = msg.get("status")
            if status == "ok":
                if self._proc is not None and self._proc["indentation_mode"] == indentation.STAGED:
                    self._measure_done(f"Target {self._proc['target_indentation_mm']:g} mm. {depth}", "ok")
                else:
                    self._measure_done(f"{getattr(self, '_step_mm', self.PRESS_STEP_MM):g} mm deeper. {depth}", "ok")
            elif status == "limit":
                self._measure_done(f"{msg.get('message', '')} {depth}", "error")
            else:
                self._measure_done(f"{msg.get('message', '') or 'Failed.'} {depth}", "error")
        elif kind == "touch_done" and self._measuring == "touch":
            self._hovering = False
            if msg.get("ok") and msg.get("z") is not None:
                obj = self._hover_target
                actual_z = float(msg["z"])
                contact_force = self._force_or_none(msg.get("force_g"))      # missing: None, never 0.0
                if obj is not None and obj.contact_floor_z is not None:
                    p = self._proc
                    if p is not None:
                        p["points"][-1].update(contact_z=actual_z if math.isfinite(actual_z) else None,
                                                contact_force_g=contact_force)
                    if not math.isfinite(actual_z) or actual_z < obj.contact_floor_z:
                        self._set_contact(None)
                        self._last_touch_status = "clearance"
                        self._measure_done("Measured contact leaves insufficient clearance for the full stroke.", "error")
                        if p is None:
                            self.hover_above_point(self._point_index)
                        return
                self._set_contact(self._contact_force(
                    {"object": obj.part_id if obj is not None else "object",
                     "z0": float(msg["z"]), "depth_mm": 0.0, "contact_force_g": contact_force}, contact_force))
            else:
                self._set_contact(None)
            if msg.get("ok"):
                self._measure_done(f"{msg.get('message', '')} Head Z{msg.get('z') or 0:.3f}, "
                                   f"force {self._force_text(self._force_or_none(msg.get('force_g')))}.", "ok")
            else:
                self._measure_done(msg.get("message", "") or "Failed.", "error")
                if (self._benchmark_plate and self._proc is None and self._last_touch_status == "no_contact"
                        and self._point_index is not None):
                    self.hover_above_point(self._point_index)
        elif kind == "status" and msg.get("ok") and self._measuring:
            self.measure.set_status(str(msg.get("message", "")), "busy")     # e.g. waiting for a busy printer
        elif kind == "status" and not msg.get("ok") and self._measuring:
            self._measure_done(msg.get("message", ""), "error")
        elif kind == "bye":
            self._needs_home = True
            self._hovering = False
            self._set_contact(None)
            self._invalidate_benchmark_plan()
            if self._measuring:
                self._measure_done("The printer connection was closed.", "error")

    def on_calibrator_message(self, msg):
        kind = msg.get("type")
        if kind in ("hello", "bye"):
            self._printer_ready = None
        if kind == "printer_ready":
            self._printer_ready = msg.get("ok") is True
            if not self._printer_ready:
                self._needs_home = True
                reason = msg.get("message") or "Printer connection failed."
                self._manual_status(reason)
                self.guided_repeatability.printer_setup_failed(reason)
            self._refresh_printer_controls()
            return
        if kind == "goto_done" and msg.get("label") == MANUAL_JOG:
            if self._measuring == MANUAL_JOG:
                self._measure_done(msg.get("message", ""), "ok" if msg.get("ok") else "error")
                self._refresh_printer_controls()
            return
        if kind == "status" and self._measuring == MANUAL_JOG:
            self._manual_status(msg.get("message", ""))
            return
        if kind == "status" and not msg.get("ok") and (self.printer_controls.isVisible()
                                                      or self.guided_repeatability.jog.isVisible()):
            self._manual_status(msg.get("message", ""))
        if self.autocal.active:
            self.autocal.on_message(msg)
        self._measure_message(msg)
        first = self.wizard.sequence()[0] if self.wizard is not None else calibration.POINTS[0]
        if msg.get("type") == "goto_done" and msg.get("ok") and msg.get("label") in (first, HOME_LABEL):
            self._needs_home = False          # the wizard homed X/Y on its way to its first cone
        if kind == "force":
            try:
                g = float(msg["g"])
                self._live_force.append(g)
                # _photo_tag: is the live force fresh? Its age counts from when the calibrator got the
                # sample (msg t, same host clock), not from when it reached us (review 2026-12-14: a
                # value delayed 2 s was taken as current)
                t, basis = acquisition.sample_time(acquisition.now(), msg.get("t"))
                self._live_force_at, self._live_force_basis = t, basis
                self._force_samples.append(acquisition.Sample(g, t))
            except (KeyError, TypeError, ValueError):
                pass
            self._keep_force_samples(msg)
            return
        if kind == "activity":
            self.activity.set_printer_activity(msg.get("label", ""), msg.get("command", ""))
            return
        if kind in ("hello", "bye"):
            self.activity.set_linked(kind == "hello")
        if kind == "status" and not self._measuring and not self.autocal.active:
            # nobody else shows it (e.g. waiting for a busy printer, telemetry back)
            self.activity.report("Printer", msg.get("message", ""), "busy" if msg.get("ok") else "error")
        if kind == "bye":
            self._live_force.clear()
            self._force_samples.clear()
        if kind == "hello":
            self.left.link_label.setText("Calibrator connected: follow the steps in the calibration window")
        elif kind == "bye":
            self.left.link_label.setText("Calibrator closed")
        elif kind == "position" and msg.get("point") in calibration.POINTS and self._proc is not None:
            text = (f"{msg['point']} position from the calibrator NOT used: "
                    + self.run_lock_reason("the calibration") + " Send it again after the run.")
            self.left.link_label.setText(text)
            self.measure.set_status(text, "error")
            return                            # nor to the wizard: the run's calibration points stay
        elif kind == "position" and msg.get("point") in calibration.POINTS:
            self.left.set_machine_point(msg["point"], msg["x"], msg["y"])
            self.left.link_label.setText(f"{msg['point']} received: "
                                         f"X{msg['x']:.2f} Y{msg['y']:.2f} Z{msg['z']:.2f}")
        elif kind == "status" and str(msg.get("message", "")).startswith(GUARD_STATUS):
            self._invalidate_benchmark_plan()
            self.left.link_label.setText(msg["message"])          # the hidden calibrator dropped the bed
            self.measure.set_status(msg["message"], "error")
        if self.wizard is not None:
            self.wizard.on_message(msg)
            if self.wizard.state == "done":
                self.show_sensor_offset(self.wizard.settings)    # a good calibration saves a new one

    # ---------------- points ----------------
    def add_point_at(self, x, y):
        row = self.points.add(x, y, self.table.template())
        self.table.select_row(row)

    def add_point_button(self):
        if self.model is None:
            QMessageBox.information(self, "Add point", "Open a model first.")
            return
        w, h = self.left.face_size()
        last = self.points.points[-1] if self.points.points else None
        x, y = (min(last.x + 5, w), last.y) if last else (w / 2, h / 2)
        self.add_point_at(x, y)

    # ---------------- program files ----------------
    def collect_program(self):
        p = self.program
        p.settings = RunSettings(**self.run_settings.settings_values())
        p.model = prog_mod.ModelRef(self.model.filename if self.model else "",
                                    self.model.sha256 if self.model else "",
                                    self.orientation.to_list(), tuple(self.left.face_size()))
        cal = self.left.cal_points()
        p.calibration = cal if any(v is not None for d in (cal.face, cal.machine) for v in d.values()) else None
        p.transform = self.transform
        return p

    def save_program_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save program as", self.save_folder(), "Program (*.json)")
        if not path:
            return
        try:
            prog_mod.save(self.collect_program(), path)
        except Exception as e:
            QMessageBox.critical(self, "Save program", str(e))
            return
        self.run.status.setText(f"Saved {Path(path).name}")

    def load_program_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load program", self.save_folder(), "Program (*.json)")
        if path:
            self.load_program(path)

    def load_program(self, path, ask=True):
        try:
            loaded = prog_mod.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Load program", f"Could not read {path}:\n{e}")
            return
        warnings = []
        if self.model is None:
            candidate = Path(path).parent / loaded.model.filename
            if loaded.model.filename and candidate.exists():
                self.open_model(candidate)
        if self.model is not None:
            warnings = prog_mod.compare_model(loaded, self.model.filename, self.model.sha256,
                                              self.orientation.to_list())
            if loaded.model.orientation != self.orientation.to_list():
                self.orientation = Orientation.from_list(loaded.model.orientation)
                self.update_face()
        self.points.set_points(loaded.points)
        self.run_settings.set_settings(loaded.settings)
        if loaded.calibration is not None:
            use = True
            current = self.left.cal_points()
            if ask and current.complete() and current.to_dict() != loaded.calibration.to_dict():
                use = QMessageBox.question(self, "Calibration",
                                           "The program contains a calibration. Use it instead of the current one?"
                                           ) == QMessageBox.Yes
            if use:
                self.left.set_cal_points(loaded.calibration)
        if warnings and ask:
            QMessageBox.warning(self, "Load program", "\n".join(warnings))
        self.run.status.setText(f"Loaded {Path(path).name}")

    # ---------------- execution ----------------
    def preflight(self):
        errors = []
        if self.model is None:
            errors.append("No model loaded.")
        if self.transform is None:
            errors.append("Calibration is incomplete or invalid.")
        prog = self.collect_program()
        errors += [i.msg for i in prog_mod.validate(prog, self.left.face_size(), self.transform)]
        return prog, errors

    def execute(self):
        if self._measuring == MANUAL_JOG:
            return
        if self._other_tab_active:
            QMessageBox.warning(self, "Printer in use", "An optical scan or repeatability test owns the printer.")
            return
        if self.thread is not None:
            return
        prog, errors = self.preflight()
        if errors:
            QMessageBox.warning(self, "Cannot execute", "\n".join(errors))
            return
        simulate = self.run.simulate.isChecked()
        if not simulate:
            import strain_gauge
            problem = strain_gauge.scale_problem(run_manifest.LOAD_CELL_FILE)
            if problem:
                QMessageBox.warning(self, "Cannot execute",
                                    f"Load cell not calibrated: {problem}. The forces would be raw values, "
                                    "not grams: run the weight calibration first.")
                return
        if not simulate and self.server.is_running():
            r = QMessageBox.question(self, "Calibration open",
                                     "The calibration is still using the printer connection. Close it now?")
            if r != QMessageBox.Yes:
                return
            self.server.quit_calibrator()
        xs, ys = zip(*(self.transform.face_to_machine(p.x, p.y) for p in prog.points))
        try:
            run_dir, run_name = self.new_run_dir()      # reserved now, so the dialog shows the real folder
        except run_folder.ReserveError as e:
            QMessageBox.warning(self, "Cannot execute", f"Cannot create the run folder: {e}")
            return
        n_images = sum(p.n_images() for p in prog.points)
        msg = (f"Run {len(prog.points)} points{' (SIMULATION)' if simulate else ''}?\n\n"
               f"Run folder: {run_dir}\n{n_images} images planned.\n\n"
               f"Machine X {min(xs):.1f} - {max(xs):.1f} mm, Y {min(ys):.1f} - {max(ys):.1f} mm.\n"
               "The bed's CURRENT Z will be the travel height: make sure the head clears the part.")
        if QMessageBox.question(self, "Execute program", msg) != QMessageBox.Yes:
            self._release_run_dir(run_dir)
            return

        use_camera = not simulate and n_images > 0
        if use_camera and self.photo.release() is False:
            self._release_run_dir(run_dir)
            QMessageBox.warning(self, "Wait for LED ring", PENDING_MESSAGE)
            return
        hw = SimHardware(on_status=print) if simulate else PrinterHardware(
            on_status=print, use_camera=use_camera, exposure_us=1000.0 * self.photo.exposure.value(),
            gain=self.photo.gain.value())
        self.points.clear_states()
        self.run.progress.setRange(0, len(prog.points))
        self.run.progress.setValue(0)
        self.set_running(True)
        self.thread = QThread(self)
        self.worker = ExecutorWorker(prog, self.transform, hw, run_dir, self.mesh, run_name, reserved=True,
                                     identity=self.measure.identity())
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.status.connect(self.run.status.setText)
        self.worker.pointStarted.connect(self.on_point_started)
        self.worker.pointFinished.connect(self.on_point_finished)
        self.worker.finished.connect(self.on_run_finished)
        self.graph.set_source(getattr(hw, "force_trace", None))
        self.thread.start()

    def _live_source(self):
        """The graph outside runs: the force the calibrator streams (None when it isn't running)."""
        return list(self._live_force) or None

    def update_graph_lines(self, *_):
        """Solid line at the next point's max force (force points only), dotted at the contact threshold."""
        pts = self.points.points
        row = self._running_row if self._running_row is not None else self.table.current_row()
        if row is None or not 0 <= row < len(pts):
            row = 0 if pts else None
        p = pts[row] if row is not None else None
        max_g = p.value if p is not None and p.mode is TouchMode.FORCE else None
        self.graph.set_lines(max_g, self.run_settings.contact.value())

    def _reset_progress_if_stale(self):
        """Editing the program (no run active) discards the previous run's progress."""
        if self.thread is None and not self.points.states:
            self.run.progress.setRange(0, 1)
            self.run.progress.setValue(0)

    def on_point_started(self, i):
        self._running_row = i
        self.update_graph_lines()
        self.points.set_state(i, "running")
        self.view.rebuild_points()

    def on_point_finished(self, i, res):
        self.points.set_state(i, "ok" if res.status == "ok" else "failed")
        self.run.progress.setValue(i + 1 if res.status == "ok" else i)
        self.view.rebuild_points()

    def on_run_finished(self, summary):
        self.thread.quit()
        self.thread.wait()
        self.thread = self.worker = None
        self.graph.set_source(self._live_source)
        self.photo.resume()
        self._running_row = None
        self.update_graph_lines()
        self.set_running(False)
        self.run.status.setText(f"{summary.outcome}: {summary.message}\nRun folder: {summary.log_path}")
        if summary.outcome != "completed":
            QMessageBox.warning(self, "Run ended", f"{summary.outcome}: {summary.message}")

    def stop(self):
        if self._measuring == MANUAL_JOG:
            self._stop_manual_jog()
            return
        if self._repeatability_active is not None:
            self._repeatability_active.stop_run()
            return
        if self.autocal.active:
            self.autocal.abort("Stopped with STOP. The sensor stays where it is.")
            if self.server.is_running():
                self.server.halt()
        halted_benchmark = self._benchmark_plate and bool(self._measuring) and self.server.is_running()
        if halted_benchmark:
            self._benchmark_stopped = True
            self.server.halt()
        if self._proc is not None:
            if self._proc.get("stage") == "retract":
                self._proc["retract"] = {"ok": False, "message": "Stopped with STOP during the retract"}
            self._procedure_finish("Stopped with STOP. The sensor stays where it is.", "error", retract=False)
        if self._benchmark_plate:
            self._hovering = False
            self._set_contact(None)
        if self._measuring and self.server.is_running() and not halted_benchmark:
            self.server.halt()                 # Measure: stop the creep or move now
            self.measure.set_status("STOP sent.", "error")
        optical_tasks = [panel for panel in self._focusfield_panels if panel.thread is not None]
        for panel in optical_tasks:
            panel.stop()
        if self._focusfield_hardware_active:
            return
        if self.worker is not None:
            self.worker.abort()
            self.run.status.setText("STOP requested")
        elif not optical_tasks and not self.run.simulate.isChecked() and not self.server.is_running():
            PrinterHardware().stop()           # nothing running here, but stop the printer anyway

    def set_running(self, on):
        if on:
            self._invalidate_benchmark_plan()
        self.run.set_running(on)
        self.table.set_editable(not on)
        self.view.set_editable(not on)
        self.left.setEnabled(not on)
        self.left.cal_box.setEnabled(not on)
        self.measure.setEnabled(not on)
        self.run_settings.setEnabled(not on)
        for b in self.rot_btns.values():
            b.setEnabled(not on)

    @property
    def _focusfield_hardware_active(self):
        return any(panel.hardware_active for panel in self._focusfield_panels)

    @property
    def _repeatability_active(self):
        """The repeatability tab that runs a test now, or None."""
        return next((panel for panel in (self.repeatability, self.guided_repeatability) if panel.active), None)

    @property
    def _other_tab_active(self):
        """Another tab owns the printer. Asked again wherever a delayed step of this tab resumes."""
        return self._focusfield_hardware_active or self._repeatability_active is not None

    def _tab_changed(self, index):
        panel = self.centralWidget().widget(index)
        on_printer_controls = panel is self.printer_controls
        jogging_tab = on_printer_controls or panel is self.guided_repeatability
        if self._jogging_tab_open and not (jogging_tab and panel is self._jogging_tab_open):
            self._stop_manual_jog()
            self.server.end_manual_jog()
        self._jogging_tab_open = panel if jogging_tab else None
        if self._printer_controls_open and not on_printer_controls:
            self.photo.place_live_controls()
        elif on_printer_controls:
            self.photo.place_live_controls(self.printer_controls.camera_layout)
        self._printer_controls_open = on_printer_controls
        if panel is self.guided_focusfield:
            self.guided_focusfield.refresh_profile()

    def focusfield_task_blocker(self, source):
        if any(panel is not source and panel.hardware_active for panel in self._focusfield_panels):
            return "The Camera focus tab is using the hardware."
        if (self._repeatability_active is not None or self.thread is not None or self._measuring or self._proc
                or self._seq is not None):
            return "Finish the current printer operation first."
        if self.autocal.active or self.server.is_running() or self.printer._busy:
            return "Close the calibrator and finish other printer operations first."
        return None

    def _optical_activity(self, active):
        self.set_running(active)
        self.printer.hardware_busy = active
        self.printer.refresh()
        tabs = self.centralWidget()
        for panel in self._focusfield_panels:
            tabs.setTabEnabled(tabs.indexOf(panel), not active or panel.hardware_active)
        for panel in (self.repeatability, self.guided_repeatability):
            tabs.setTabEnabled(tabs.indexOf(panel), not active)

    def _prepare_repeatability(self, simulate, *, camera=False):
        """camera: the guided tab, which always measures with the camera."""
        if self._repeatability_active is not None:
            return "Another repeatability test is running."
        if self.thread is not None or self._measuring or self._proc or any(
                panel.thread is not None for panel in self._focusfield_panels):
            return "Finish the current operation before starting a repeatability test."
        if self._seq is not None:           # also while it waits between its steps
            name = "Print and measure" if self._seq.get("print", True) else "Home and measure"
            return f"{name} is under way. Wait until it is done or cancel it before starting a repeatability test."
        if self.autocal.active:
            return "Wait for the automatic calibration to finish before starting a repeatability test."
        if self.wizard is not None and self.wizard.isVisible():
            return "Close the calibration window before starting a repeatability test."
        if not simulate:
            if ((camera or self.repeatability.modes.currentWidget() is self.repeatability.optical)
                    and self.photo.lighting.applying):
                return PENDING_MESSAGE
            status = self.printer.status
            if self.printer._busy or (status is not None and status.active):
                return "Wait for the current print operation to finish."
            if self.server.is_running():
                self.server.quit_calibrator()
                if self.server.is_running():
                    return "The calibrator is still using the printer connection."
                self._needs_home = True
        return None

    def _repeatability_activity(self, active, source):
        optical = source if source is self.guided_repeatability else source.optical
        if active:
            self._repeatability_camera = optical.physical
            self._repeatability_physical = (self._repeatability_camera or
                                            (not optical.active and
                                             not self.repeatability.simulate.isChecked()))
            if self._repeatability_camera:
                self.photo.release()
        tabs = self.centralWidget()
        tabs.setTabEnabled(0, not active)
        for panel in self._focusfield_panels:
            tabs.setTabEnabled(tabs.indexOf(panel), not active)
        for panel in (self.repeatability, self.guided_repeatability):
            tabs.setTabEnabled(tabs.indexOf(panel), not active or panel is source)
        self.printer.hardware_busy = active
        self.printer.refresh()
        if not active:
            if optical.print_unconfirmed:
                self._close_after_repeatability = False     # keep the warning about the print on screen
            if self._repeatability_camera and not self._close_after_repeatability:
                self.photo.resume()
            self.measure.set_dock_state(dock.state())       # a test can confirm or change it
            if self._repeatability_physical:
                # A test can home or STOP outside the print tab's tracked session.
                self._needs_home = True
                self._hovering = False
                self._set_contact(None)
                self._update_next_button(False)
            self._repeatability_camera = self._repeatability_physical = False
            if self._close_after_repeatability:
                QTimer.singleShot(0, self, self.close)

    def closeEvent(self, e):
        if self._repeatability_active is not None:
            self._close_after_repeatability = True
            self._repeatability_active.stop_run()
            e.ignore()
            return
        optical_closed = True
        for panel in self._focusfield_panels:
            if not panel.shutdown():
                panel.status.append("Stopping before closing; close again once the run has ended.")
                optical_closed = False
        if not optical_closed:
            e.ignore()
            return
        if self.worker is not None:
            if QMessageBox.question(self, "Quit", "A program is running. Stop it and quit?") != QMessageBox.Yes:
                e.ignore()
                return
            self.worker.abort()
            self.thread.quit()
            self.thread.wait(5000)
        if self.plates.is_busy():
            if QMessageBox.question(self, "Quit", "Plates are still being sliced. Wait for it and quit?"
                                    ) != QMessageBox.Yes:
                e.ignore()
                return
            self.plates.shutdown()
        self._stop_manual_jog()
        self._manual_refresh_timer.stop()
        self.printer.shutdown()
        printer_watch.stop_usb_watch()
        self.photo.shutdown()
        self.settings.setValue("geometry", self.saveGeometry())
        self.server.quit_calibrator()
        self.server.close()
        super().closeEvent(e)
