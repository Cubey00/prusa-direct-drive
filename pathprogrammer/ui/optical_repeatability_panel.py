"""Camera XY setup, physical checkpoints and results on the repeatability tab."""

import json
from math import dist
from pathlib import Path
from queue import Queue
from threading import Event

from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QPlainTextEdit, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

import dock
import machine_settings
from ..optical_repeatability import (Mount, OpticalPlan, OpticalRun, PrintUnconfirmed,
                                     quality_text, save_paper_targets)
from ..repeatability import dial_value
from .dock_question import save_place
from .style import ACCENT, ACCENT_DARK, STOP, STOP_DARK, action_button


class OpticalWorker(QThread):
    progress = Signal(str)
    waiting = Signal(str, bool)
    preview = Signal(object)

    def __init__(self, plan, settings, folder, link, parent=None):
        super().__init__(parent)
        self.plan, self.settings, self.folder, self.link = plan, settings, folder, link
        self.cancel = Event()
        self.confirmation = Queue()
        self.session = None
        self.path = None
        self.result = ""
        self.complete_data = True
        self.print_unconfirmed = False

    def checkpoint(self, text, *, request_pitch=False):
        if self.plan.simulate:
            self.progress.emit(text)
            return
        if self.cancel.is_set():
            raise InterruptedError("Stopped before the setup checkpoint")
        self.waiting.emit(text, request_pitch)
        answer = self.confirmation.get()
        if answer is None or self.cancel.is_set():
            raise InterruptedError("Stopped at setup checkpoint")
        return answer

    def stop(self):
        self.cancel.set()
        if self.session is not None:
            self.session.interrupt()
        self.confirmation.put(None)

    def run(self):
        try:
            self.session = OpticalRun(self.plan, self.settings, self.folder, self.cancel,
                                      self.progress.emit, self.checkpoint, link=self.link,
                                      preview=self.preview.emit)
            self.path = self.session.files.path
            self.session.run()
            quality = self.session.files.manifest["measurement_quality"]
            self.complete_data = quality["status"] == "complete"
            self.result = f"Camera XY sequence finished. {quality_text(quality)}."
            if self.session.mounted and not self.plan.simulate:
                self.result += " The sensor assembly is still on the head."
        except Exception as exc:
            self.complete_data = False
            self.print_unconfirmed = isinstance(exc, PrintUnconfirmed)
            self.result = f"{'Stopped' if self.cancel.is_set() else 'Camera XY failed'}: {exc}"


class OpticalRepeatabilityPanel(QWidget):
    activeChanged = Signal(bool)

    def __init__(self, runs_folder, prepare_run, printer_link, parent=None):
        super().__init__(parent)
        self.prepare_run, self.printer_link = prepare_run, printer_link
        self.worker = None
        self.run_path = None
        self.runs_folder = runs_folder if callable(runs_folder) else lambda: runs_folder
        self.print_unconfirmed = False      # the last run was stopped, its print maybe not
        self.settings_widget = QWidget()
        fields = QVBoxLayout(self.settings_widget)

        setup = QGroupBox("Target plate and camera")
        form = QFormLayout(setup)
        self.simulate = QCheckBox("Simulate (no hardware)")
        self.simulate.setChecked(True)
        self.mode = QComboBox()
        for title, key in (("Complete A–D protocol", "protocol"), ("Pilot (five cycles)", "pilot"),
                           ("Speed trial (A only)", "baseline"), ("Backlash (X and Y)", "backlash")):
            self.mode.addItem(title, key)
        self.medium = QComboBox()
        self.medium.addItem("3D-printed plate", "3d")
        self.medium.addItem("Paper (A4 PDF)", "paper")
        self.save_paper = QPushButton("Save paper targets…")
        self.save_paper.clicked.connect(self._save_paper_targets)
        self.plate = QLineEdit()
        self.lens = QLineEdit()
        self.filament = QLineEdit(machine_settings.SETTINGS.printing.filament)
        self.filament.setPlaceholderText("Loaded white PrusaSlicer filament preset")
        self.pitch = QLineEdit()
        self.pitch.setPlaceholderText("X, Y in mm · nominal 12, 12")
        self.working_distance = self._number(1, 100, 20, 2)
        self.exposure = self._number(10, 1000000, 10000, 0)
        self.gain = self._number(0, 100, 1, 2)
        form.addRow("Run", self.mode)
        form.addRow("", self.simulate)
        form.addRow("Target type", self.medium)
        form.addRow("", self.save_paper)
        form.addRow("Target layout JSON", self._browse_row(self.plate, "Select an existing target layout"))
        form.addRow("White filament preset", self.filament)
        form.addRow("Focus-Field lens.json", self._browse_row(self.lens, "Select Focus-Field lens.json"))
        form.addRow("Measured M square pitch", self.pitch)
        form.addRow("Physical work distance (mm)", self.working_distance)
        form.addRow("Exposure (µs)", self.exposure)
        form.addRow("Camera gain", self.gain)
        fields.addWidget(setup)

        motion = QGroupBox("Motion and measurement")
        form = QFormLayout(motion)
        self.first_offset, self.assembled_offset = QLineEdit(), QLineEdit()
        self.first_offset.setPlaceholderText("X, Y in mm")
        self.assembled_offset.setPlaceholderText("X, Y in mm")
        self.first_z, self.assembled_z, self.clearance = QLineEdit(), QLineEdit(), QLineEdit()
        for field in (self.first_z, self.assembled_z, self.clearance):
            field.setPlaceholderText("mm")
        self.speed = self._number(0.1, 200, 20, 1)
        self.trial_speeds = QLineEdit()
        self.trial_speeds.setPlaceholderText("Optional list, e.g. 10, 15, 20, 15")
        self.approach = self._number(0.1, 100, 10, 1)
        self.settle = self._number(0, 20, 1, 2)
        self.cycles = self._integer(2, 100, 20)
        self.remounts = self._integer(1, 10, 3)
        self.remount_cycles = self._integer(2, 100, 5)
        self.frames = self._integer(1, 10, 3)
        form.addRow("First mount machine-minus-bed XY", self.first_offset)
        form.addRow("C/D machine-minus-bed XY", self.assembled_offset)
        form.addRow("First mount measurement Z", self.first_z)
        form.addRow("C/D measurement Z", self.assembled_z)
        form.addRow("Clearance Z", self.clearance)
        form.addRow("XY speed (mm/s)", self.speed)
        form.addRow("Trial speeds (mm/s)", self.trial_speeds)
        form.addRow("Backlash approach distance (mm)", self.approach)
        form.addRow("Settle after stop (s)", self.settle)
        form.addRow("Cycles per phase", self.cycles)
        form.addRow("D remounts", self.remounts)
        form.addRow("Cycles per remount", self.remount_cycles)
        form.addRow("Frames per arrival", self.frames)
        fields.addWidget(motion)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        fields.addWidget(self.hint)
        self.mode.currentIndexChanged.connect(self._update_options)
        self.medium.currentIndexChanged.connect(self._update_options)
        self._update_options()
        fields.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.settings_widget)

        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.hide()
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMaximumHeight(140)
        self.summary.hide()
        self.start = QPushButton("Start Camera XY")
        action_button(self.start, ACCENT, ACCENT_DARK)
        self.start.clicked.connect(self._start)
        self.resume = QPushButton("Setup confirmed · continue")
        self.resume.clicked.connect(self._continue)
        self.resume.hide()
        self.measured_pitch = QLineEdit()
        self.measured_pitch.setPlaceholderText("Measured M pitch X, Y (mm)")
        self.measured_pitch.hide()
        self.stop = QPushButton("STOP")
        action_button(self.stop, STOP, STOP_DARK)
        self.stop.clicked.connect(self.stop_run)
        self.stop.setEnabled(False)
        self.open_results = QPushButton("Open run folder")
        self.open_results.setEnabled(False)
        self.open_results.clicked.connect(self._open_results)

        buttons = QHBoxLayout()
        for button in (self.start, self.resume, self.stop, self.open_results):
            buttons.addWidget(button)
        buttons.addStretch()
        layout = QVBoxLayout(self)
        layout.addWidget(scroll, 1)
        layout.addWidget(self.preview)
        layout.addWidget(self.status)
        layout.addWidget(self.measured_pitch)
        layout.addWidget(self.summary)
        layout.addLayout(buttons)

    @property
    def active(self):
        return self.worker is not None

    @property
    def physical(self):
        return self.active and not self.worker.plan.simulate

    @staticmethod
    def _number(low, high, value, decimals):
        field = QDoubleSpinBox()
        field.setDecimals(decimals)
        field.setRange(low, high)
        field.setValue(value)
        return field

    @staticmethod
    def _integer(low, high, value):
        field = QSpinBox()
        field.setRange(low, high)
        field.setValue(value)
        return field

    def _browse_row(self, field, title):
        button = QPushButton("Browse…")

        def choose():
            path, _ = QFileDialog.getOpenFileName(self, title, field.text(), "JSON files (*.json)")
            if path:
                field.setText(path)

        button.clicked.connect(choose)
        row = QHBoxLayout()
        row.addWidget(field, 1)
        row.addWidget(button)
        return row

    @staticmethod
    def _pair(field, label, fallback):
        if not field.text().strip() and fallback is not None:
            return fallback
        try:
            left, right = field.text().split(",")
            return dial_value(left), dial_value(right)
        except ValueError:
            raise ValueError(f"Enter {label} as two numbers separated by a comma") from None

    def _update_options(self):
        mode = self.mode.currentData()
        paper = self.medium.currentData() == "paper"
        self.save_paper.setVisible(paper)
        self.filament.setEnabled(not paper)
        self.approach.setEnabled(mode == "backlash")
        self.trial_speeds.setEnabled(mode == "baseline")
        self.assembled_offset.setEnabled(mode == "protocol")
        self.assembled_z.setEnabled(mode == "protocol")
        self.remounts.setEnabled(mode == "protocol")
        self.remount_cycles.setEnabled(mode == "protocol")
        target_hint = ("Save the paper targets, print the A4 PDF at Actual Size (100%), and trim it to the marked size. "
                       "Reuse the layout JSON that was saved with your PDF. " if paper else
                       "Leave the layout field empty to generate a 3D-printed plate. ")
        mode_hint = {"backlash": "Backlash compares opposite approaches to M along each axis.",
                     "baseline": "Speed trials share a reference and keep the same XY home.",
                     "protocol": ("C and D home X/Y with the sensor assembly on the head. For the first run on the "
                                  "printer use 2 cycles, 1 remount and 2 cycles per remount, and stay at STOP.")}.get(mode, "")
        self.hint.setText(target_hint + "Measure the pitch between the four squares at M before a real run. "
                          "A larger Z lowers the bed. " + mode_hint)

    def _save_paper_targets(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save target sheet", "camera_xy_targets.pdf", "A4 PDF (*.pdf)")
        if not path:
            return
        output = Path(path).with_suffix(".pdf")
        try:
            first = self._pair(self.first_offset, "the first mount offset", (0, 0))
            offsets = (first,)
            if self.mode.currentData() == "protocol":
                offsets += (self._pair(self.assembled_offset, "the C/D offset", (0, 0)),)
            manifest = save_paper_targets(output, machine_settings.load(), offsets)
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Save target sheet", str(error))
            return
        self.plate.setText(str(manifest))
        self.status.setText(f"Saved {output}. Print at Actual Size (100%) and check the 50 mm scale.")

    def _plan(self):
        simulate = self.simulate.isChecked()
        mode = self.mode.currentData()

        def z(field, label, fallback):
            if simulate and not field.text().strip():
                return fallback
            try:
                return dial_value(field.text())
            except ValueError:
                raise ValueError(f"Enter {label} in mm") from None

        first = Mount(self._pair(self.first_offset, "the first mount offset", (0, 0) if simulate else None),
                      z(self.first_z, "first mount measurement Z", 60))
        assembled = first if mode != "protocol" else Mount(
            self._pair(self.assembled_offset, "the C/D offset", (0, 0) if simulate else None),
            z(self.assembled_z, "C/D measurement Z", 60))
        # When generating the plate its geometry is measured at the post-print checkpoint.
        nominal_pitch = self._pair(self.pitch, "the measured M pitch", (12, 12)
                                   if simulate or not self.plate.text().strip() else None)
        trials = self.trial_speeds.text().strip() if mode == "baseline" else ""
        try:
            speeds = tuple(dial_value(value) for value in trials.split(",")) if trials else ()
        except ValueError:
            raise ValueError("Enter trial speeds in mm/s separated by commas") from None
        return OpticalPlan(simulate, mode, first, assembled, z(self.clearance, "clearance Z", 90),
                           self.speed.value(), self.settle.value(), self.cycles.value(), self.remounts.value(),
                           self.remount_cycles.value(), self.frames.value(), self.working_distance.value(),
                           nominal_pitch, self.exposure.value(), self.gain.value(), self.lens.text().strip(),
                           self.plate.text().strip(), self.filament.text().strip(), speeds,
                           target_medium=self.medium.currentData(), approach_mm=self.approach.value())

    def _start(self):
        if self.active:
            return
        try:
            plan = self._plan()
            settings = machine_settings.load()
            points = plan.validate(settings)["targets"]
            folder = Path(self.runs_folder()) / "repeatability" / "camera_xy"
            storage = plan.check_storage(folder)
            link = None if plan.simulate else self.printer_link()
            if not plan.simulate and link is None:
                raise ValueError("Configure PrusaLink in Printer settings before running Camera XY")
        except (OSError, TypeError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        if not plan.simulate:
            if plan.target_medium == "paper":
                print_note = "Use the printed, trimmed sheet that matches the selected paper layout."
            elif plan.existing_plate:
                print_note = "Reuse the unchanged plate from the selected layout."
            else:
                print_note = ("This starts a print. Confirm a clean, empty black plate, white filament "
                              "loaded, and the sensor, bracket and measurement camera removed from the "
                              "head. Stay at the printer for its start sequence.")
            route = (f"M {points['M']} · {plan.approach_mm:g} mm approach along each axis"
                     if plan.mode == "backlash" else
                     f"P {points['P']} · Q {points['Q']} · {dist(points['P'], points['Q']):.1f} mm diagonal")
            place = dock.state()
            doubt = {dock.ON_HEAD: " (the app thinks it is still on the head: hang it back by hand first)",
                     dock.UNKNOWN: " (the app does not know where it is: look and make sure)"}.get(place, "")
            message = (f"{print_note}\n\nConfirm before anything prints or moves:\n"
                       f"- The tactile sensor hangs in its holder, NOT on the head{doubt}.\n"
                       f"- The head is right of the holder (X > {settings.dock.keepout_x[1]:g}). Homing moves Y "
                       "towards the door first, and in front of the holder the head would hit it.\n\n"
                       f"{route}\nXY {plan.speed_mm_s:g} mm/s · clearance Z {plan.clearance_z:g} mm\n"
                       f"{storage['frames']} photos · about {storage['required_bytes'] / 1e9:.2f} GB needed, "
                       f"{storage['free_bytes'] / 1e9:.2f} GB free in {folder}")
            if plan.mode == "protocol":
                message += ("\n\nPhases C and D home X/Y with the sensor assembly on the head. Watch the first "
                            "mounted homing and keep STOP within reach.")
            if plan.trial_speeds:
                message += "\nConfirm the trial speeds are safe: " + ", ".join(
                    f"{speed:g}" for speed in plan.trial_speeds) + " mm/s."
            if QMessageBox.question(self, "Start Camera XY", message) != QMessageBox.Yes:
                return
            if place != dock.IN_HOLDER and not save_place(self, dock.IN_HOLDER,
                                                          "confirmed in the holder before Camera XY"):
                return
        problem = self.prepare_run(plan.simulate)       # after the question: other work may have started
        if problem:
            self.status.setText(problem)
            return
        self.worker = OpticalWorker(plan, settings, folder, link, self)
        self.worker.progress.connect(self.status.setText)
        self.worker.waiting.connect(self._waiting)
        self.worker.preview.connect(self._show_preview)
        self.worker.finished.connect(self._finished)
        self.settings_widget.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.open_results.setEnabled(False)
        self.summary.hide()
        self.preview.hide()
        self.print_unconfirmed = False
        self.status.setStyleSheet("")
        self.status.setText("Starting Camera XY…")
        self.activeChanged.emit(True)
        self.worker.start()

    def _show_preview(self, gray):
        height, width = gray.shape
        image = QImage(gray.tobytes(), width, height, width, QImage.Format_Grayscale8)
        self.preview.setPixmap(QPixmap.fromImage(image))
        self.preview.show()

    def _waiting(self, text, request_pitch):
        if self.worker is not None and not self.worker.cancel.is_set():
            self.status.setText(text)
            self.measured_pitch.setText(self.pitch.text())
            self.measured_pitch.setVisible(request_pitch)
            self.resume.show()

    def _continue(self):
        if self.worker is not None and self.resume.isVisible() and not self.worker.cancel.is_set():
            answer = True
            if self.measured_pitch.isVisible():
                try:
                    answer = self._pair(self.measured_pitch, "the measured M pitch", None)
                    if min(answer) <= 0:
                        raise ValueError("Measured M pitch must be positive")
                except ValueError as error:
                    self.status.setText(str(error))
                    return
            self.measured_pitch.hide()
            self.resume.hide()
            self.worker.confirmation.put(answer)

    def stop_run(self):
        if self.worker is not None:
            self.resume.hide()
            self.measured_pitch.hide()
            self.stop.setEnabled(False)
            self.status.setText("Stopping Camera XY…")
            self.worker.stop()

    def _open_results(self):
        if self.run_path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.run_path)))

    def _finished(self):
        worker, self.worker = self.worker, None
        self.run_path = worker.path
        self.print_unconfirmed = worker.print_unconfirmed
        self.status.setStyleSheet("" if worker.complete_data else "color: #b45309;")
        self.status.setText(worker.result + (f"\n{worker.path}" if worker.path else ""))
        self.resume.hide()
        self.measured_pitch.hide()
        self.settings_widget.setEnabled(True)
        self.start.setEnabled(True)
        self.stop.setEnabled(False)
        self.open_results.setEnabled(worker.path is not None)
        if worker.path is not None:
            report = worker.path / "report.md"
            manifest = worker.path / "session.json"
            if report.exists():
                self.summary.setPlainText(report.read_text(encoding="utf-8"))
                self.summary.show()
            elif manifest.exists():
                document = json.loads(manifest.read_text(encoding="utf-8"))
                self.summary.setPlainText(document.get("error", ""))
                self.summary.show()
        worker.deleteLater()
        self.activeChanged.emit(False)
