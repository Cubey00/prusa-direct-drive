"""Camera XY one test at a time: a step-by-step view of the existing repeatability controls."""
from dataclasses import dataclass, replace
from enum import Enum
import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

import dock
import machine_settings
from ..optical_repeatability import PrintUnconfirmed, lost_height, print_target_plate
from ..repeatability_history import ORDER, read_history, suggest
from .dock_question import save_place
from .optical_repeatability_panel import NOMINAL_PITCH, OpticalRepeatabilityPanel, OpticalWorker
from .photo_panel import LiveView, to_qimage
from .printer_session import PrinterSession
from .style import ACCENT, ACCENT_DARK, action_button


class Step(Enum):
    TEST = "Choose the test"
    SHEET = "Print the targets"
    SETTINGS = "Check heights, light and run settings"
    MOUNT = "Prepare the printer and mount the camera"
    CENTRE = "Put the camera above the centre cross"
    REVIEW = "Review and run"
    RESULTS = "Results"


NO_IMAGE = "No live camera image"


@dataclass(frozen=True)
class PlatePrint:
    """What the app has to know about a worker that only prints the target plate."""
    simulate: bool = False
    auto_light: bool = False


class PlateWorker(OpticalWorker):
    """Prints the target plate, before the camera goes on the head."""

    def __init__(self, settings, offsets, filament, folder, link, parent=None):
        super().__init__(PlatePrint(), settings, folder, link, parent)
        self.offsets, self.filament = offsets, filament
        self.layout_file = None

    def run(self):
        try:
            self.layout_file = print_target_plate(self.settings, self.offsets, self.filament, self.link, self.folder,
                                                  self.cancel, self.progress.emit)
            self.path = self.layout_file.parent
            self.result = "The target plate is printed. Leave it on the bed."
        except Exception as exc:
            self.complete_data = False
            self.print_unconfirmed = isinstance(exc, PrintUnconfirmed)
            self.result = f"{'Stopped' if self.cancel.is_set() else 'Printing the targets failed'}: {exc}"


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
    """Buttons that move the head and bed a chosen step over the tab's own printer connection."""
    jog_requested = Signal(str, float)
    stop_requested = Signal()

    def __init__(self):
        super().__init__()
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
                a, s * self.step.currentData()))
            pad.addWidget(button, row, column)
            self.buttons[axis, sign] = button
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Step"))
        bar.addWidget(self.step)
        bar.addStretch()
        bar.addWidget(self.stop_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(bar)
        layout.addLayout(pad)
        layout.addWidget(self.status)
        self.buttons["z", -1].setToolTip("Not higher than the photo height of the test")
        self.refresh(ready=False, moving=False)

    def refresh(self, *, ready, moving):
        self.stop_button.setEnabled(moving)
        for button in self.buttons.values():
            button.setEnabled(ready)


def _note(text=""):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class GuidedRepeatabilityPanel(OpticalRepeatabilityPanel):
    KEY = "camera_xy_guided"            # its own remembered sheet: the other tab keeps its settings
    DEFAULT_MEDIUM = "paper"
    # What has to be confirmed differs between a taped sheet and a plate printed on this bed.
    TEXTS = {
        "paper": dict(
            sheet_note="Save the sheet, print it on A4 and trim it. A sheet you printed earlier with this tab can be used "
                       "again: choose its layout file.",
            sheet_ok="Printed at 100% (the 50 mm line is 50 mm) and trimmed on the dashed line",
            homed_ok="After connecting, I homed the printer (all axes) without the camera on the head",
            placed_ok="The sheet is taped flat in the middle of the bed, its front towards the door"),
        "3d": dict(
            sheet_note="The printer prints the crosses with white filament on a black plate. The camera must not be on the "
                       "head yet. Leave the plate on the bed afterwards and measure the small squares there. A plate you "
                       "printed earlier can be used again: choose its targets.json.",
            sheet_ok="The plate printed cleanly: five crosses and four small squares, nothing loose",
            homed_ok="After connecting, I homed the printer again (all axes), with the plate still on the bed and without "
                     "the camera on the head",
            placed_ok="The target plate lies on the bed as it was printed, and the bed has cooled down"),
    }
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

    WHY = {
        "pilot": "it quickly shows whether the camera sees every target",
        "baseline": "it shows how well the head comes back to the same spot",
        "homing": "compared with the test without homing, it shows what homing adds",
        "backlash": "it measures the play in X and Y separately",
        "speeds": "it shows whether faster moves land less accurately",
        "protocol": "it adds the sensor assembly and taking the camera off and on. Nobody has tried this one on the "
                    "printer with the camera yet",
    }

    def __init__(self, *args, **kwargs):
        self._ready = False
        self._picked = False            # the user chose a test: a suggestion does not change it
        self.suggestion = suggest([])
        self.step = Step.TEST
        self.kept_offset = None         # measured by the last test; holds until something is moved
        super().__init__(*args, **kwargs)

    # ---------------- pages ----------------
    def _assemble(self):
        self.centred.setChecked(True)
        self.simulate.setChecked(False)
        for box in (self.run_box, self.target_box, self.camera_box):
            box.setTitle("")
        self.heading = _note()
        self.heading.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.steps = self.settings_widget = QStackedWidget()
        self.pages = {}

        self.suggestion_note = _note()
        self.suggestion_note.setStyleSheet("background: #eff6ff; border: 1px solid #93c5fd; border-radius: 6px; "
                                           "padding: 8px; color: #1e3a8a;")
        self.next_note = _note()
        self.next_test_btn = QPushButton()
        action_button(self.next_test_btn, ACCENT, ACCENT_DARK)
        self.next_test_btn.clicked.connect(self._do_suggested_test)
        self.kept_note = _note()
        self.moved_btn = QPushButton("Something was moved: set up again")
        self.moved_btn.clicked.connect(lambda: self._forget_setup())
        self.sheet_note = _note()
        self.print_btn = QPushButton("Print the target plate…")
        self.print_btn.clicked.connect(self._print_plate)
        self.sheet_ok = QCheckBox()
        self.drawn_pitch = QPushButton("Not measured: use the drawn 12, 12")
        self.drawn_pitch.setToolTip("Good enough for a first try. A print that is 1% off makes every result 1% off.")
        self.drawn_pitch.clicked.connect(lambda: self.pitch.setText(", ".join(f"{v:g}" for v in NOMINAL_PITCH)))
        self.holder_ok = QCheckBox("The tactile sensor hangs in its holder, not on the head")
        self.homed_ok = QCheckBox()
        self.mounted_ok = QCheckBox("The camera is fixed on the head, with the lens focus of the lens calibration")
        self.placed_ok = QCheckBox()
        self.jog = JogPad()
        self.jog.jog_requested.connect(self._jog)
        self.session = PrinterSession(self)
        self.jog.stop_requested.connect(self.session.stop)
        self.session.changed.connect(self.refresh)
        self.session.opened.connect(self._connected)
        self.session.failed.connect(self.printer_setup_failed)
        self.session.message.connect(self.jog.status.setText)
        self.connect_btn = QPushButton()
        self.connect_btn.clicked.connect(self._toggle_connection)
        self.connection_note = _note()
        self.connection = QWidget()
        connection = QHBoxLayout(self.connection)
        connection.setContentsMargins(0, 0, 0, 0)
        connection.addWidget(self.connect_btn)
        connection.addWidget(self.connection_note, 1)
        self.centred_ok = QCheckBox("The centre cross is at the green mark, with the four small squares in view")
        self.review = _note()
        self.review.setTextFormat(Qt.PlainText)
        self.results_note = _note()
        self.results_note.setTextFormat(Qt.PlainText)
        self.summary.setMaximumHeight(16777215)
        self.again_btn = QPushButton("Choose another test")
        self.again_btn.clicked.connect(lambda: self._show_step(Step.TEST))

        self._page(Step.TEST, self.suggestion_note, self.run_box, self.kept_note, self.moved_btn)
        self._page(Step.SHEET, self.sheet_note, self.target_box, self.print_btn, self.drawn_pitch, self.sheet_ok)
        self._page(Step.SETTINGS, _note("These values are filled in from your Focus-Field settings. Usually you only "
                                        "have to check them."), self.camera_box, self.advanced)
        self._page(Step.MOUNT, _note("Connect first: opening the connection can restart the printer, and then homing is "
                                     "lost. Then do these in order and tick them off. To home, use the printer's own "
                                     "screen. Stay connected until the test is done, and do not restart the printer."),
                   self.holder_ok, self.homed_ok, self.mounted_ok, self.placed_ok)
        self._page(Step.CENTRE, _note("Align the centre cross with the green mark in the live image, with the buttons below or "
                                      "Move Axis on the printer's screen. "
                                      "Lower the bed before long sideways moves, and stay away from the sensor holder at "
                                      "the front left. The image may be turned: try a small step first. Within 2 mm is "
                                      "good enough. Too dark? Set the LED ring in Printer Controls."),
                   self.jog, self.centred_ok)
        self._page(Step.REVIEW, self.review)
        self._page(Step.RESULTS, self.results_note, self.summary, self.open_results, self.next_note,
                   self.next_test_btn, self.again_btn, stretch=False)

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
        layout.addWidget(self.connection)
        layout.addLayout(body, 1)
        layout.addWidget(self.status)
        layout.addWidget(self.notice)
        layout.addLayout(navigation)

        for box in (self.sheet_ok, self.holder_ok, self.homed_ok, self.mounted_ok, self.placed_ok, self.centred_ok,
                    self.simulate, self.auto_light):
            box.toggled.connect(self.refresh)
        for field in (self.pitch, self.first_z, self.clearance, self.assembled_offset, self.assembled_z, self.lens,
                      self.trial_speeds):
            field.textChanged.connect(self.refresh)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.mode.activated.connect(self._pick)
        self.simulate.toggled.connect(self.update_suggestion)
        self.plate.textChanged.connect(self._other_sheet)
        self.medium.currentIndexChanged.connect(self._other_medium)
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
            self.centred.hide()                 # always centred by hand
            self.centred_note.hide()
            texts = self.TEXTS[self.medium.currentData()]
            self.sheet_note.setText(texts["sheet_note"])
            for name in ("sheet_ok", "homed_ok", "placed_ok"):
                getattr(self, name).setText(texts[name])
            self.print_btn.setVisible(self.medium.currentData() == "3d")

    def _start_centred(self):
        return True

    # ---------------- which test next ----------------
    def _pick(self, *_):
        self._picked = True

    def _name(self, test):
        return self.mode.itemText(self.mode.findData(test))

    def update_suggestion(self, *_):
        """Look at the recorded runs again and select the suggested test, unless the user chose one."""
        if not self._ready or self.active:
            return
        profile = self.profiles.active.name if self.profiles is not None and self.profiles.active else ""
        self.suggestion = suggest(read_history(Path(self.runs_folder()) / "repeatability" / "camera_xy",
                                               simulated=self.simulate.isChecked(), profile=profile))
        text, test = self._suggestion_text(), self.suggestion.test
        finished = [f"{self._name(name)} ({self.suggestion.done[name]:%d-%m-%Y})"
                    for name in ORDER if name in self.suggestion.done]
        where = "in simulation" if self.simulate.isChecked() else f"with the profile {profile}" if profile else \
            "with this setup"
        self.suggestion_note.setText(text + "\n" + (f"Done {where}: " + ", ".join(finished) + "." if finished else
                                                    f"No finished tests recorded yet {where}."))
        self.next_note.setText(text)
        self.next_test_btn.setVisible(test is not None)
        if test is not None:
            self.next_test_btn.setText(("Repeat: " if self.suggestion.failed else "Next: ") + self._name(test))
            if self.step is Step.TEST and not self._picked:
                self.mode.setCurrentIndex(self.mode.findData(test))
        self.refresh()

    def _suggestion_text(self):
        test, failed = self.suggestion.test, self.suggestion.failed
        if test is None:
            return "You have done every test. Repeat any of them to see whether something changed."
        if failed is not None:
            readings = f" ({failed.readings} readings usable)" if failed.readings else ""
            return f"Suggested: repeat {self._name(test)}. The last attempt did not give a complete result{readings}."
        return f"Suggested: {self._name(test)}, because {self.WHY[test]}."

    def _do_suggested_test(self):
        """From the results to the first step that still needs something, at most the review."""
        self.mode.setCurrentIndex(self.mode.findData(self.suggestion.test))
        self._show_step(Step.TEST)
        while self.step is not Step.REVIEW and self.blocker() is None:
            self.advance()

    def showEvent(self, event):
        super().showEvent(event)
        self.update_suggestion()

    # ---------------- walking through the steps ----------------
    def route(self):
        """The setup steps are skipped in a simulation and while the last test's setup still stands."""
        if self.simulate.isChecked() or self.kept_offset is not None:
            return Step.TEST, Step.SETTINGS, Step.REVIEW, Step.RESULTS
        return tuple(Step)

    def _show_step(self, step):
        if step is Step.TEST and self.step is Step.RESULTS and not self._picked and self.suggestion.test:
            self.mode.setCurrentIndex(self.mode.findData(self.suggestion.test))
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
        if self.step is Step.MOUNT:
            self.session.hold()         # the head has to keep its place from here on
        self._show_step(route[route.index(self.step) + 1])

    def blocker(self):
        """What is still missing on this step, or None."""
        if self.step is Step.TEST:
            if self.mode.currentData() == self.SPEEDS_MODE and not self.trial_speeds.text().strip():
                return "Enter the speeds to compare."
        elif self.step is Step.SHEET:
            paper = self.medium.currentData() == "paper"
            medium = self._layout_medium()
            if medium is None:
                return ("Save the paper targets, or choose the layout file of a sheet you already have." if paper else
                        "Print the target plate, or choose the layout file of a plate that is still on the bed.")
            if medium != self.medium.currentData():
                return "This layout belongs to the other target type."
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
            if self.step is Step.REVIEW and self._connection_blocker():
                return self._connection_blocker()
            try:
                self._plan().validate(machine_settings.load())
            except (OSError, TypeError, ValueError, RuntimeError) as error:
                return str(error)
        elif self.step is Step.MOUNT:
            if self._connection_blocker():
                return self._connection_blocker()
            if not all(box.isChecked() for box in (self.holder_ok, self.homed_ok, self.mounted_ok, self.placed_ok)):
                return "Tick off every point."
        elif self.step is Step.CENTRE:
            if self._connection_blocker():
                return self._connection_blocker()
            if not self.centred_ok.isChecked():
                return "Centre the cross and confirm it."
        return None

    def _connection_blocker(self):
        if self.simulate.isChecked():
            return None
        if self.session.task == "jog":
            return "Wait for the move to finish."
        if self.session.busy:
            return "Wait for the printer connection."
        if not self.session.connected:
            return "Connect the printer" + (" before you home it." if self.step is Step.MOUNT else " again.")
        return None

    def _refresh_connection(self):
        session, connected = self.session, self.session.connected
        self.connection.setVisible(self.step in (Step.MOUNT, Step.CENTRE, Step.REVIEW) and not self.active
                                   and not self.simulate.isChecked())
        self.connect_btn.setText("Connecting…" if session.task == "connect" else
                                 "Disconnect printer" if connected else "Connect printer")
        self.connect_btn.setEnabled(not session.busy)
        self.connection_note.setText("Connected. Keep it connected until the test is done." if connected else
                                     "" if session.busy else "Not connected.")
        self.homed_ok.setEnabled(connected or self.homed_ok.isChecked())
        self.jog.refresh(ready=connected and not session.busy and not self.active, moving=session.task == "jog")

    def _toggle_connection(self):
        if self.active or self.session.busy:
            return
        if self.session.connected:
            self.session.disconnect_printer()
            return
        problem = self.prepare_run(False)       # nothing else may use the printer; closes the calibrator
        if problem:
            self.status.setText(problem)
            return
        self.status.clear()
        self.session.connect_printer()

    def _connected(self, position):
        """Connected (again). When a setup should still stand, the reported height has to fit it."""
        if self.homed_ok.isChecked() or self.kept_offset is not None:
            problem = lost_height(position[2], self._plan())
            if problem:
                self.printer_setup_failed(problem)

    def _jog(self, axis, distance):
        self.centred_ok.setChecked(False)
        if self.active or self.session.busy:
            return
        problem = self.prepare_run(False)
        if problem:
            self.jog.status.setText(problem)
            return
        try:
            lowest = self._plan().first.measure_z
        except (OSError, TypeError, ValueError, RuntimeError):
            lowest = None
        self.session.jog(axis, distance, lowest)

    def refresh(self, *_):
        if not self._ready:
            return
        route = self.route()
        if self.step not in route:          # simulation switched on, or the setup was forgotten
            self.step = Step.TEST
            self.steps.setCurrentWidget(self.pages[self.step])
        self._refresh_connection()
        index, busy = route.index(self.step), self.active
        reason = None if busy else self.blocker()
        self.heading.setText(f"{index + 1} of {len(route)} · {self.step.value}")
        self.notice.setText(reason or "")
        self.notice.setVisible(bool(reason))
        self.back_btn.setVisible(0 < index and self.step is not Step.RESULTS and not busy)
        self.next_btn.setVisible(self.step not in (Step.REVIEW, Step.RESULTS) and not busy)
        self.next_btn.setEnabled(not reason)
        self.start.setVisible(self.step is Step.REVIEW and not busy)
        self.start.setEnabled(not reason)
        self.stop.setVisible(busy)
        self.view.setVisible((busy and self.step is Step.REVIEW) or self.step in (Step.CENTRE, Step.RESULTS))
        self.view.crosshair = self.step is Step.CENTRE
        kept = self.kept_offset is not None and not self.simulate.isChecked()
        self.kept_note.setVisible(kept)
        self.moved_btn.setVisible(kept)
        self.kept_note.setText("The setup of the last test is still used, so you can start the next test right away. This is "
                               "only right while nobody moved the targets, camera or head or restarted the printer.")
        self.drawn_pitch.setVisible(not self.pitch.text().strip())
        if self.step is Step.REVIEW and not busy:
            self.review.setText(reason or self._review_text())

    def _review_text(self):
        plan = self._plan()
        lines = [f"Test: {self.mode.currentText()}", self.HINTS[self.mode.currentData()], ""]
        if plan.simulate:
            lines.append("Simulation: generated images, nothing moves.")
        else:
            lines += [f"{self.medium.currentText()}: {Path(plan.existing_plate).name} · small squares {plan.pitch[0]:g}, {plan.pitch[1]:g} mm apart",
                      f"Photos at Z {plan.first.measure_z:g}, moving at Z {plan.clearance_z:g}",
                      "Light: " + ("set automatically at the centre cross" if plan.auto_light
                                   else f"{plan.exposure_us:g} µs")]
        readings = sum(plan.series().values())
        lines += [f"{readings} {'cycles per axis' if plan.mode == 'backlash' else 'trips to each corner'} · "
                  f"{plan.frame_count()} photos · {plan.speed_mm_s:g} mm/s"]
        if not plan.simulate:
            lines += ["", "The bed goes down, the head drives to the right of the sensor holder and X and Y are homed. "
                          "Then the app sets the light, measures how the targets lie and starts. Keep STOP within reach."]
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

    def _layout_medium(self):
        """"paper" or "3d" for the chosen layout file, None when it is not a readable one."""
        try:
            document = json.loads(Path(self.plate.text().strip()).read_text(encoding="utf-8"))
            return document.get("medium", "3d") if "targets" in document else None
        except (OSError, TypeError, ValueError, AttributeError):
            return None

    def _print_plate(self):
        """Print the targets now, so the camera can be mounted and centred above them afterwards."""
        if self.active:
            return
        try:
            settings = machine_settings.load()
            offsets, filament = self._layout_offsets(), self.filament.text().strip()
            if not filament:
                raise ValueError("Enter the white filament preset.")
            link = self.printer_link()
            if link is None:
                raise ValueError("Set up the printer connection first: Printer settings… in the first tab.")
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        place = dock.state()
        if QMessageBox.question(
                self, "Print the target plate",
                "This starts a print. Confirm before anything moves:\n"
                "- The camera, its bracket and the tactile sensor are NOT on the head, and the sensor hangs in its holder.\n"
                f"- The head is right of the holder (X > {settings.dock.keepout_x[1]:g}). Homing moves Y towards the door "
                "first, and in front of the holder the head would hit it.\n"
                "- A clean, empty black plate is on the bed.\n"
                f"- White filament is loaded: {filament}.\n\n"
                "Stay at the printer while it starts.") != QMessageBox.Yes:
            return
        if place != dock.IN_HOLDER and not save_place(self, dock.IN_HOLDER, "confirmed in the holder before a target print"):
            return
        problem = self.prepare_run(False)
        if problem:
            self.status.setText(problem)
            return
        folder = Path(self.runs_folder()) / "repeatability" / "target_plates"
        self._launch(PlateWorker(settings, offsets, filament, folder, link, self), "Preparing the target plate…")
        self.refresh()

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
        if isinstance(worker, PlateWorker):
            super()._finished()
            if worker.layout_file is not None:
                self.plate.setText(str(worker.layout_file))     # also clears what was confirmed for other targets
            else:
                self._forget_setup()
            self.refresh()
            return
        session = worker.session
        manifest = session.files.manifest if session is not None else {}
        super()._finished()
        result, style = self.status.text(), self.status.styleSheet()
        if not worker.plan.simulate:
            done = manifest.get("state") == "complete" and (self.kept_offset is not None or "sheet" in manifest)
            if done and worker.plan.mode != "protocol":         # after A-D the sensor assembly is on the head
                self.kept_offset = tuple(manifest["plan"]["first"]["offset"])
            else:
                self._forget_setup()
        self._picked = False
        self._show_step(Step.RESULTS)
        self.update_suggestion()
        self.results_note.setText(result)
        self.results_note.setStyleSheet(style)
        figure = worker.path / "results.png" if worker.path is not None else None
        if figure is not None and figure.is_file():
            self.view.set_image(QImage(str(figure)))
        else:
            self.view.hide()

    def printer_setup_failed(self, reason):
        """The printer may have restarted: homing, Z and the centred camera cannot be trusted."""
        if self.active or self.simulate.isChecked():
            return
        had_setup = self.homed_ok.isChecked() or self.kept_offset is not None
        self._forget_setup()
        if self.step in (Step.CENTRE, Step.REVIEW):
            self._show_step(Step.MOUNT)
        if had_setup or self.step is Step.MOUNT:
            self.status.setText(f"{reason} Check the printer, take the camera off the head if it is on, and "
                                "set up again.")

    def _forget_setup(self):
        """Something moved, or a run stopped half-way: home and centre again. The printed sheet stays."""
        self.kept_offset = None
        for box in (self.holder_ok, self.homed_ok, self.mounted_ok, self.placed_ok, self.centred_ok):
            box.setChecked(False)
        self.refresh()

    def _other_medium(self, *_):
        if self._layout_medium() not in (None, self.medium.currentData()):
            self.plate.clear()
        self._other_sheet()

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
            self.update_suggestion()

    # ---------------- live image ----------------
    def on_live_frame(self, array):
        if self.step is Step.CENTRE and not self.active and self.view.isVisible():
            self.view.set_image(to_qimage(array))

    def on_live_state(self, connected, message):
        if not connected and self.step is Step.CENTRE and not self.active:
            self.view.clear_image(message or NO_IMAGE)
