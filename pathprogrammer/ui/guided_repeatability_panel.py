"""Camera XY one test at a time: a step-by-step view of the existing repeatability controls."""
from dataclasses import replace
from enum import Enum
import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

import machine_settings
from machine_settings import SETTINGS
from .optical_repeatability_panel import NOMINAL_PITCH, OpticalRepeatabilityPanel
from .photo_panel import LiveView, to_qimage


class Step(Enum):
    TEST = "Choose the test"
    SHEET = "Print the target sheet"
    SETTINGS = "Check heights, light and run settings"
    MOUNT = "Home the printer, then mount the camera and the sheet"
    CENTRE = "Put the camera above the centre cross"
    REVIEW = "Review and run"
    RESULTS = "Results"


NO_IMAGE = "No live camera image"


class CrosshairView(LiveView):
    """The live image with its middle marked, to aim the camera by hand."""
    crosshair = False

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.crosshair and self._image is not None:
            painter = QPainter(self)
            painter.setPen(QPen(QColor("#22c55e"), 2))
            x, y = self.width() // 2, self.height() // 2
            painter.drawLine(x - 40, y, x + 40, y)
            painter.drawLine(x, y - 40, x, y + 40)


class JogPad(QWidget):
    """Buttons that move the head and bed a chosen step, through the main window's manual jogging."""
    connection_requested = Signal()
    jog_requested = Signal(str, float, float)
    stop_requested = Signal()

    def __init__(self):
        super().__init__()
        self.connected = self.moving = False
        self.connect_button = QPushButton("Connect printer")
        self.connect_button.clicked.connect(self.connection_requested)
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop_requested)
        self.step = QComboBox()
        for size in (10.0, 5.0, 1.0, 0.1):
            self.step.addItem(f"{size:g} mm", size)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.buttons = {}
        pad = QGridLayout()
        for axis, sign, text, row, column in (
                ("y", 1, "Head to the back", 0, 1), ("x", -1, "Head left", 1, 0), ("x", 1, "Head right", 1, 2),
                ("y", -1, "Head to the door", 2, 1), ("z", 1, "Bed down", 0, 3), ("z", -1, "Bed up", 2, 3)):
            button = QPushButton(text)
            button.clicked.connect(lambda _, a=axis, s=sign: self.jog_requested.emit(
                a, s * self.step.currentData(), SETTINGS.forces.jog_stop_g))
            pad.addWidget(button, row, column)
            self.buttons[axis, sign] = button
        bar = QHBoxLayout()
        bar.addWidget(self.connect_button)
        bar.addWidget(QLabel("Step"))
        bar.addWidget(self.step)
        bar.addStretch()
        bar.addWidget(self.stop_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(bar)
        layout.addLayout(pad)
        layout.addWidget(self.status)
        self.refresh(connected=False, starting=False, moving=False, blocked=False, force=None)

    def refresh(self, *, connected, starting, moving, blocked, force):
        self.connected, self.moving = connected, moving
        self.connect_button.setText("Disconnect printer" if connected else "Connecting…" if starting
                                    else "Connect printer")
        self.connect_button.setEnabled(not (moving or blocked))
        self.stop_button.setEnabled(connected and moving)
        for (axis, sign), button in self.buttons.items():
            up = axis == "z" and sign < 0
            button.setEnabled(connected and not moving and not blocked and (not up or force is not None))
        self.buttons["z", -1].setToolTip("" if force is not None else "Waiting for fresh load cell data")


def _note(text=""):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class GuidedRepeatabilityPanel(OpticalRepeatabilityPanel):
    KEY = "camera_xy_guided"            # its own remembered sheet: the other tab keeps its settings
    SPEEDS_MODE = "speeds"
    MODES = (("Pilot: a quick first check", "pilot"), ("Repeatability without homing (A)", "baseline"),
             ("Repeatability with homing before every trip (B)", "homing"), ("Backlash in X and Y", "backlash"),
             ("Compare speeds", "speeds"), ("All phases A–D, with the sensor assembly", "protocol"))
    HINTS = {
        **OpticalRepeatabilityPanel.HINTS,
        "baseline": "Trips between two opposite corners without homing in between: how well the head comes back to "
                    "the same spot.",
        "homing": "The same trips, but X and Y are homed before every one: how much homing adds. Compare its spread "
                  "with the test without homing.",
        "speeds": "Repeats the corner trips at each speed you enter, without homing in between: do faster moves land "
                  "less accurately?",
    }

    def __init__(self, *args, **kwargs):
        self._ready = False
        self.step = Step.TEST
        self.kept_offset = None         # measured by the last test; holds until something is moved
        super().__init__(*args, **kwargs)

    # ---------------- pages ----------------
    def _assemble(self):
        self.medium.setCurrentIndex(self.medium.findData("paper"))
        self.centred.setChecked(True)
        self.simulate.setChecked(False)
        for box in (self.run_box, self.target_box, self.camera_box):
            box.setTitle("")
        self.heading = _note()
        self.heading.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.steps = self.settings_widget = QStackedWidget()
        self.pages = {}

        self.kept_note = _note()
        self.moved_btn = QPushButton("Something was moved: set up again")
        self.moved_btn.clicked.connect(lambda: self._forget_setup())
        self.sheet_ok = QCheckBox("Printed at 100% (the 50 mm line is 50 mm) and trimmed on the dashed line")
        self.drawn_pitch = QPushButton("Not measured: use the drawn 12, 12")
        self.drawn_pitch.setToolTip("Good enough for a first try. A print that is 1% off makes every result 1% off.")
        self.drawn_pitch.clicked.connect(lambda: self.pitch.setText(", ".join(f"{v:g}" for v in NOMINAL_PITCH)))
        self.holder_ok = QCheckBox("The tactile sensor hangs in its holder, not on the head")
        self.homed_ok = QCheckBox("I homed the printer (all axes) without the camera on the head")
        self.mounted_ok = QCheckBox("The camera is fixed on the head, with the lens focus of the lens calibration")
        self.taped_ok = QCheckBox("The sheet is taped flat in the middle of the bed, its front towards the door")
        self.jog = JogPad()
        self.jog.jog_requested.connect(lambda *_: self.centred_ok.setChecked(False))
        self.centred_ok = QCheckBox("The centre cross is at the green mark, with the four small squares in view")
        self.review = _note()
        self.review.setTextFormat(Qt.PlainText)
        self.results_note = _note()
        self.results_note.setTextFormat(Qt.PlainText)
        self.summary.setMaximumHeight(16777215)
        self.again_btn = QPushButton("Do another test")
        self.again_btn.clicked.connect(lambda: self._show_step(Step.TEST))

        self._page(Step.TEST, self.run_box, self.kept_note, self.moved_btn)
        self._page(Step.SHEET, _note("Save the sheet, print it on A4 and trim it. A sheet you printed earlier with this "
                                     "tab can be used again: choose its layout file."),
                   self.target_box, self.drawn_pitch, self.sheet_ok)
        self._page(Step.SETTINGS, _note("These values are filled in from your Focus-Field settings. Usually you only "
                                        "have to check them."), self.camera_box, self.advanced)
        self._page(Step.MOUNT, _note("Do these in order and tick them off. Home from the printer's own screen. The run "
                                     "does not home Z, so do not restart the printer afterwards."),
                   self.holder_ok, self.homed_ok, self.mounted_ok, self.taped_ok)
        self._page(Step.CENTRE, _note("Connect, then move until the centre cross is at the green mark in the live image. "
                                      "Lower the bed before long sideways moves, and stay away from the sensor holder at "
                                      "the front left. The image may be turned: try a small step first. Within 2 mm is "
                                      "good enough. Too dark? Set the LED ring in Printer Controls."),
                   self.jog, self.centred_ok)
        self._page(Step.REVIEW, self.review)
        self._page(Step.RESULTS, self.results_note, self.summary, self.open_results, self.again_btn, stretch=False)

        self.view = CrosshairView()
        self.view.clear_image(NO_IMAGE)
        body = QHBoxLayout()
        body.addWidget(self.steps, 3)
        body.addWidget(self.view, 2)
        self.notice = _note()
        self.notice.setStyleSheet("color: #b45309;")
        self.back_btn, self.next_btn = QPushButton("Back"), QPushButton("Continue")
        self.back_btn.clicked.connect(self.back)
        self.next_btn.clicked.connect(self.advance)
        self.start.setText("Start the test")
        navigation = QHBoxLayout()
        navigation.addWidget(self.back_btn)
        navigation.addStretch()
        for button in (self.resume, self.stop, self.start, self.next_btn):
            navigation.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addLayout(body, 1)
        layout.addWidget(self.status)
        layout.addWidget(self.notice)
        layout.addLayout(navigation)

        for box in (self.sheet_ok, self.holder_ok, self.homed_ok, self.mounted_ok, self.taped_ok, self.centred_ok,
                    self.simulate, self.auto_light):
            box.toggled.connect(self.refresh)
        for field in (self.pitch, self.first_z, self.clearance, self.assembled_offset, self.assembled_z, self.lens,
                      self.trial_speeds):
            field.textChanged.connect(self.refresh)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.plate.textChanged.connect(self._other_sheet)
        self._ready = True
        self._update_options()
        self._show_step(Step.TEST)

    def _page(self, step, *widgets, stretch=True):
        content = QWidget()
        layout = QVBoxLayout(content)
        for widget in widgets:
            layout.addWidget(widget)
        if stretch:
            layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        content.setAutoFillBackground(False)
        self.steps.addWidget(scroll)
        self.pages[step] = scroll

    def _update_options(self, *args):
        super()._update_options(*args)
        if self._ready:
            self._show(self.medium, False)      # paper only, and always centred by hand
            self.centred.hide()
            self.centred_note.hide()

    # ---------------- walking through the steps ----------------
    def route(self):
        """The setup steps are skipped in a simulation and while the last test's setup still stands."""
        if self.simulate.isChecked() or self.kept_offset is not None:
            return Step.TEST, Step.SETTINGS, Step.REVIEW, Step.RESULTS
        return tuple(Step)

    def _show_step(self, step):
        self.step = step
        self.steps.setCurrentWidget(self.pages[step])
        if not self.active:
            self.status.clear()
            self.status.setStyleSheet("")
            if step is not Step.RESULTS:
                self.view.clear_image(NO_IMAGE)
        self.refresh()

    def back(self):
        route = self.route()
        if not self.active and route.index(self.step):
            self._show_step(route[route.index(self.step) - 1])

    def advance(self):
        if self.active or self.step in (Step.REVIEW, Step.RESULTS) or self.blocker():
            self.refresh()
            return
        route = self.route()
        self._show_step(route[route.index(self.step) + 1])

    def blocker(self):
        """What is still missing on this step, or None."""
        if self.step is Step.TEST:
            if self.mode.currentData() == self.SPEEDS_MODE and not self.trial_speeds.text().strip():
                return "Enter the speeds to compare."
        elif self.step is Step.SHEET:
            try:
                document = json.loads(Path(self.plate.text().strip()).read_text(encoding="utf-8"))
                if document.get("medium") != "paper":
                    return "This layout is not a paper sheet."
            except (OSError, ValueError, AttributeError):
                return "Save the paper targets, or choose the layout file of a sheet you already have."
            if not self.pitch.text().strip():
                return "Measure the distance between the small squares on your print."
            try:
                if min(self._pair(self.pitch, "the distance between the small squares", None)) <= 0:
                    return "The distance between the small squares must be positive."
            except ValueError as error:
                return str(error)
            if not self.sheet_ok.isChecked():
                return "Check the printed size and confirm it."
        elif self.step in (Step.SETTINGS, Step.REVIEW):
            try:
                self._plan().validate(machine_settings.load())
            except (OSError, TypeError, ValueError, RuntimeError) as error:
                return str(error)
        elif self.step is Step.MOUNT:
            if not all(box.isChecked() for box in (self.holder_ok, self.homed_ok, self.mounted_ok, self.taped_ok)):
                return "Tick off every point."
        elif self.step is Step.CENTRE:
            if self.jog.moving:
                return "Wait for the move to finish."
            if not self.centred_ok.isChecked():
                return "Centre the cross and confirm it."
        return None

    def refresh(self, *_):
        if not self._ready:
            return
        route = self.route()
        if self.step not in route:          # simulation switched on, or the setup was forgotten
            self.step = Step.TEST
            self.steps.setCurrentWidget(self.pages[self.step])
        index, busy = route.index(self.step), self.active
        reason = None if busy else self.blocker()
        self.heading.setText(f"{index + 1} of {len(route)} · {self.step.value}")
        self.notice.setText(reason or "")
        self.notice.setVisible(bool(reason))
        self.back_btn.setVisible(0 < index and self.step is not Step.RESULTS and not busy)
        self.next_btn.setVisible(self.step not in (Step.REVIEW, Step.RESULTS))
        self.next_btn.setEnabled(not reason)
        self.start.setVisible(self.step is Step.REVIEW and not busy)
        self.start.setEnabled(not reason)
        self.stop.setVisible(busy)
        self.view.setVisible(busy or self.step in (Step.CENTRE, Step.RESULTS))
        self.view.crosshair = self.step is Step.CENTRE
        kept = self.kept_offset is not None and not self.simulate.isChecked()
        self.kept_note.setVisible(kept)
        self.moved_btn.setVisible(kept)
        self.kept_note.setText("The setup of the last test is still used, so you can start the next test right away. This is "
                               "only right while nobody moved the sheet, camera or head or restarted the printer.")
        self.drawn_pitch.setVisible(not self.pitch.text().strip())
        if self.step is Step.REVIEW and not busy:
            self.review.setText(reason or self._review_text())

    def _review_text(self):
        plan = self._plan()
        lines = [f"Test: {self.mode.currentText()}", self.HINTS[self.mode.currentData()], ""]
        if plan.simulate:
            lines.append("Simulation: generated images, nothing moves.")
        else:
            lines += [f"Sheet: {Path(plan.existing_plate).name} · small squares {plan.pitch[0]:g}, {plan.pitch[1]:g} mm apart",
                      f"Photos at Z {plan.first.measure_z:g}, moving at Z {plan.clearance_z:g}",
                      "Light: " + ("set automatically at the centre cross" if plan.auto_light
                                   else f"{plan.exposure_us:g} µs")]
        readings = sum(plan.series().values())
        lines += [f"{readings} {'cycles per axis' if plan.mode == 'backlash' else 'trips to each corner'} · "
                  f"{plan.frame_count()} photos · {plan.speed_mm_s:g} mm/s"]
        if not plan.simulate:
            lines += ["", "The bed goes down, the head drives to the right of the sensor holder and X and Y are homed. "
                          "Then the app sets the light, measures how the sheet is turned and starts. Keep STOP within reach."]
        return "\n".join(lines)

    # ---------------- the run ----------------
    def _plan(self):
        plan = super()._plan()
        if plan.mode == self.SPEEDS_MODE:
            plan = replace(plan, mode="baseline")       # the same trips, at each of the speeds
        if self.simulate.isChecked():       # the sheet on the desk does not matter here
            return replace(plan, existing_plate="", start_centred=False, pitch=NOMINAL_PITCH)
        if self.kept_offset is not None:
            plan = replace(plan, first=replace(plan.first, offset=self.kept_offset), start_centred=False)
        return plan

    def _start(self):
        super()._start()
        if self.active:
            self.view.clear_image("Waiting for the first photo")
        self.refresh()

    def _show_preview(self, gray):
        self.view.set_image(to_qimage(gray))

    def _waiting(self, text, request_pitch):
        if request_pitch and self.worker is not None and not self.worker.cancel.is_set():
            # Setup, clearance and square distance were confirmed step by step and at Start.
            self.worker.confirmation.put(self.worker.plan.pitch)
            return
        super()._waiting(text, request_pitch)

    def _finished(self):
        worker = self.worker
        session = worker.session
        manifest = session.files.manifest if session is not None else {}
        super()._finished()
        result, style = self.status.text(), self.status.styleSheet()
        if not worker.plan.simulate:
            done = manifest.get("state") == "complete" and "sheet" in manifest
            if done and worker.plan.mode != "protocol":         # after A-D the sensor assembly is on the head
                self.kept_offset = tuple(manifest["plan"]["first"]["offset"])
            else:
                self._forget_setup()
        self._show_step(Step.RESULTS)
        self.results_note.setText(result)
        self.results_note.setStyleSheet(style)
        figure = worker.path / "results.png" if worker.path is not None else None
        if figure is not None and figure.is_file():
            self.view.set_image(QImage(str(figure)))
        else:
            self.view.hide()

    def _forget_setup(self):
        """Something moved, or a run stopped half-way: home and centre again. The printed sheet stays."""
        self.kept_offset = None
        for box in (self.holder_ok, self.homed_ok, self.mounted_ok, self.taped_ok, self.centred_ok):
            box.setChecked(False)
        self.refresh()

    def _other_sheet(self, *_):
        self.sheet_ok.setChecked(False)
        self._forget_setup()

    def _save_paper_targets(self):
        super()._save_paper_targets()
        self.sheet_ok.setChecked(False)     # also when the same file was written again
        self.refresh()

    def _profiles_changed(self, *args):
        before = self._profile_id
        super()._profiles_changed(*args)
        if self._ready and before != self._profile_id:
            self._forget_setup()            # another camera mount

    # ---------------- live image ----------------
    def on_live_frame(self, array):
        if self.step is Step.CENTRE and not self.active and self.view.isVisible():
            self.view.set_image(to_qimage(array))

    def on_live_state(self, connected, message):
        if not connected and self.step is Step.CENTRE and not self.active:
            self.view.clear_image(message or NO_IMAGE)
