"""Camera XY setup, physical checkpoints and results on the repeatability tab."""

import json
from math import dist
from pathlib import Path
from queue import Queue
from threading import Event

from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QPlainTextEdit, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

import dock
import machine_settings
from focusfield.config import Recipe
from ..optical_repeatability import (Mount, OpticalPlan, OpticalRun, PrintUnconfirmed, fixture_distance,
                                     quality_text, save_paper_targets, setup_defaults)
from ..optical_targets import MARKER_PITCH
from ..repeatability import dial_value
from .collapsible import CollapsibleBox
from .dock_question import save_place
from .sensor_profiles import MACHINE_SETTINGS_LABEL, CameraXYDefaults, SweepDefaults
from .style import ACCENT, ACCENT_DARK, STOP, STOP_DARK, action_button, add_input_help_row

NOMINAL_PITCH = (MARKER_PITCH, MARKER_PITCH)


class OpticalWorker(QThread):
    progress = Signal(str)
    waiting = Signal(str, bool)
    preview = Signal(object)
    led = Signal(int, object)           # brightness (%), reply(taken): applied on the GUI thread

    def __init__(self, plan, settings, folder, link, parent=None):
        super().__init__(parent)
        self.plan, self.settings, self.folder, self.link = plan, settings, folder, link
        self.cancel = Event()
        self.confirmation = Queue()
        self.session = None
        self.ring = None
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
                                      preview=self.preview.emit, ring=self.ring)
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
    KEY = "camera_xy"                   # QSettings group
    DEFAULT_MEDIUM = "3d"
    SPEEDS_MODE = "baseline"            # the choice that shows the speeds to compare
    MODES = (("Pilot (five cycles)", "pilot"), ("Backlash (X and Y)", "backlash"),
             ("Speed trial (A only)", "baseline"), ("Complete A–D protocol", "protocol"))
    HINTS = {
        "pilot": "Five trips between two opposite corners. Do this first: it shows whether the camera sees every "
                 "target and gives a first idea of the repeatability.",
        "backlash": "Arrives at the centre cross from the left and the right, and from the front and the back. The "
                    "difference is the play in X and in Y.",
        "baseline": "Repeats the corner trips at each speed you enter, without homing in between.",
        "protocol": "A: trips without homing. B: homing X/Y before every trip. C: the same with the camera in the "
                    "sensor assembly. D: after taking the camera off and putting it back. C and D home X/Y with "
                    "the sensor assembly on the head. For the first run on the printer use 2 cycles, 1 remount "
                    "and 2 cycles per remount, and stay at STOP.",
    }

    def __init__(self, runs_folder, prepare_run, printer_link, parent=None, *, settings=None, profiles=None,
                 lighting=None, profiles_busy=lambda: False):
        """settings: QSettings that remembers the target sheet. profiles: the SensorProfiles library
        shared with the Focus-Field tabs. lighting: the Photo control's LED ring controls."""
        super().__init__(parent)
        self.prepare_run, self.printer_link = prepare_run, printer_link
        self.settings, self.profiles, self.lighting = settings, profiles, lighting
        self.profiles_busy = profiles_busy
        self.worker = None
        self.run_path = None
        self.runs_folder = runs_folder if callable(runs_folder) else lambda: runs_folder
        self.print_unconfirmed = False      # the last run was stopped, its print maybe not
        self._filled = {}                   # field -> the text the app filled in (changed: the user's own)
        self._fixture = None                # the measured Focus-Field fixture, for Z <-> lens distance
        self._rows = {}
        self._create_fields()
        self._load_sheet()
        self.run_box, self.target_box, self.camera_box = self._run_box(), self._target_box(), self._camera_box()
        self.advanced = CollapsibleBox("Run settings (the standard values are fine for most runs)", self._advanced_page(),
                                       settings=settings, key=f"{self.KEY}/run_settings_open")
        self.mode.currentIndexChanged.connect(self._update_options)
        self.medium.currentIndexChanged.connect(self._update_options)
        self.auto_light.toggled.connect(self._update_options)
        self.simulate.toggled.connect(self._update_options)
        self.centred.toggled.connect(self._update_options)
        self.first_z.textChanged.connect(self._update_distance)
        self._sync_profiles()
        self._update_options()
        if profiles is not None:
            profiles.changed.connect(self._profiles_changed)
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
        self.measured_pitch.setPlaceholderText("Distance between the small squares: X, Y (mm)")
        self.measured_pitch.hide()
        self.stop = QPushButton("STOP")
        action_button(self.stop, STOP, STOP_DARK)
        self.stop.clicked.connect(self.stop_run)
        self.stop.setEnabled(False)
        self.open_results = QPushButton("Open run folder")
        self.open_results.setEnabled(False)
        self.open_results.clicked.connect(self._open_results)

        self._assemble()

    def _assemble(self):
        """Put the controls on the page; GuidedRepeatabilityPanel divides them over its steps."""
        self.settings_widget = QWidget()
        fields = QVBoxLayout(self.settings_widget)
        for box in (self.run_box, self.target_box, self.camera_box, self.advanced):
            fields.addWidget(box)
        fields.addStretch()
        self.settings_widget.setMaximumWidth(900)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.settings_widget)
        self.settings_widget.setAutoFillBackground(False)       # setWidget turns it on: a grey block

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

    # ---------------- the page ----------------
    def _create_fields(self):
        self.simulate = QCheckBox("Simulate (no printer or camera)")
        self.simulate.setChecked(True)
        self.mode = QComboBox()
        for title, key in self.MODES:
            self.mode.addItem(title, key)
        self.medium = QComboBox()
        self.medium.addItem("3D-printed plate", "3d")
        self.medium.addItem("Paper (A4 PDF)", "paper")
        self.save_paper = QPushButton("Save paper targets…")
        self.save_paper.clicked.connect(self._save_paper_targets)
        self.plate, self.lens = QLineEdit(), QLineEdit()
        self.filament = QLineEdit(machine_settings.SETTINGS.printing.filament)
        self.filament.setPlaceholderText("Loaded white PrusaSlicer filament preset")
        self.pitch = QLineEdit()
        self.pitch.setPlaceholderText("Not measured yet (drawn as 12, 12)")
        self.first_offset, self.assembled_offset = QLineEdit(), QLineEdit()
        self.first_z, self.assembled_z, self.clearance = QLineEdit(), QLineEdit(), QLineEdit()
        for field in (self.first_offset, self.assembled_offset):
            field.setPlaceholderText("X, Y in mm")
        for field in (self.first_z, self.assembled_z, self.clearance):
            field.setPlaceholderText("mm")
        self.centred = QCheckBox("I put the camera above the centre cross myself")
        self.centred.setChecked(True)
        self.auto_light = QCheckBox("Set exposure and LED ring automatically")
        self.auto_light.setChecked(True)
        self.exposure = self._number(10, 10000000, 10000, 0)
        self.gain = self._number(0, 100, 1, 2)
        self.working_distance = self._number(1, 100, 20, 2)
        self.speed = self._number(0.1, 200, 20, 1)
        self.trial_speeds = QLineEdit()
        self.trial_speeds.setPlaceholderText("e.g. 10, 15, 20, 15")
        self.approach = self._number(0.1, 100, 10, 1)
        self.settle = self._number(0, 20, 1, 2)
        self.cycles = self._integer(2, 100, 20)
        self.remounts = self._integer(1, 10, 3)
        self.remount_cycles = self._integer(2, 100, 5)
        self.frames = self._integer(1, 10, 3)

    def _row(self, form, name, field, explanation, *, widget=None):
        """One field with its own explanation behind the round i; hidden with _show(field, False)."""
        add_input_help_row(form, name, widget or field, explanation)
        field.setToolTip(explanation)
        self._rows[field] = (form, form.rowCount() - 1)

    def _show(self, field, on):
        form, row = self._rows[field]
        form.setRowVisible(row, on)
        field.setEnabled(on)

    @staticmethod
    def _note():
        label = QLabel()
        label.setWordWrap(True)
        label.setTextFormat(Qt.PlainText)
        label.setStyleSheet("color: #475569;")
        return label

    def _run_box(self):
        box = QGroupBox("1. What do you want to measure?")
        form = QFormLayout(box)
        self._row(form, "Run", self.mode,
                  "Start with the Pilot: it checks in a few minutes that the camera sees every target. "
                  "All runs send the head to the same spots again and again and measure on the photos how "
                  "far off it lands each time.")
        self.hint = self._note()
        form.addRow(self.hint)
        self._row(form, "Speeds to compare (mm/s)", self.trial_speeds,
                  "The same trips are repeated at each of these speeds, so you can see whether faster moves "
                  "land less accurately. Up to eight, separated by commas. Empty: only the normal speed.")
        self._row(form, "Approach distance (mm)", self.approach,
                  "How far the head moves away from the centre cross before it comes back, from each side in "
                  "turn. The difference between arriving from the left and from the right (or the front and "
                  "the back) is the backlash: the play in the belts.")
        form.addRow("", self.simulate)
        return box

    def _target_box(self):
        box = QGroupBox("2. Targets on the bed")
        form = QFormLayout(box)
        self._row(form, "Target type", self.medium,
                  "The crosses the camera looks for. Paper is quick: print a PDF on A4 and tape it to the bed. "
                  "The 3D-printed plate is printed on this printer with white filament.")
        form.addRow("", self.save_paper)
        self._row(form, "Target layout (JSON)", self.plate,
                  "The file that says where each cross is. It is saved next to the PDF, or in the run folder of "
                  "a printed plate, and filled in by itself when you save a sheet. Keep it with your sheet: "
                  "another sheet has its crosses elsewhere. With a 3D-printed plate, leave it empty to print a "
                  "new plate.", widget=self._browse_row(self.plate, "Select an existing target layout"))
        self._row(form, "White filament preset", self.filament,
                  "The PrusaSlicer preset of the white filament in the printer, for a new target plate.")
        self._row(form, "Distance between small squares (mm)", self.pitch,
                  "Around the centre cross are four small squares. The app uses them as its ruler: their "
                  "distance turns camera pixels into mm. They are drawn 12 mm apart, but printers often scale a "
                  "page slightly, and 1% wrong here makes every result 1% wrong.\n\n"
                  "Measure with calipers from centre to centre, or from the left edge of one to the left edge of "
                  "the other, with two squares of the same size (the top left one is bigger). First left to "
                  "right, then front to back, for example: 11.95, 12.02.\n\n"
                  "You are asked again before the run starts measuring.")
        return box

    def _camera_box(self):
        box = QGroupBox("3. Camera on the head")
        form = QFormLayout(box)
        self.profile_picker = QComboBox()
        self.save_profile = QPushButton("Save to profile…")
        self.save_profile.clicked.connect(self._save_profile)
        self.profile_picker.activated.connect(self._select_profile)
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.profile_picker, 1)
        layout.addWidget(self.save_profile)
        self._row(form, "Sensor profile", self.profile_picker,
                  "The same profiles as in the Focus-Field tab: one for each way the camera is mounted. "
                  "Save to profile stores the camera offset, the heights and the light settings below, so you "
                  "fill them in once. Choosing a profile here also chooses it in the Focus-Field tab.", widget=row)
        self._show(self.profile_picker, self.profiles is not None)
        self.source_note = self._note()
        form.addRow(self.source_note)

        form.addRow("", self.centred)
        self.centred_note = self._note()
        self.centred_note.setText(
            "1. Home the printer without the camera, then mount the camera.\n"
            "2. Tape the sheet flat in the middle of the bed, front towards the door. Roughly straight is enough: the run\n    measures how it is turned.\n"
            "3. In the Printer Controls tab, move until the centre cross is in the middle of the live image.\n"
            "4. Come back here and press Start. The run measures from that position.")
        form.addRow("", self.centred_note)
        self.centred.setToolTip("The run reads the head position when it starts and uses it as the centre. The camera "
                                "offset and the exact place of the sheet then do not matter.")

        offset = QWidget()
        layout = QHBoxLayout(offset)
        layout.setContentsMargins(0, 0, 0, 0)
        self.find_offset = QPushButton("Work out…")
        self.find_offset.setToolTip("Put the camera above the centre cross and type what the printer's screen says")
        self.find_offset.clicked.connect(self._work_out_offset)
        layout.addWidget(self.first_offset, 1)
        layout.addWidget(self.find_offset)
        self._row(form, "Camera offset X, Y (mm)", self.first_offset,
                  "The camera does not hang right below the nozzle, but the printer only knows where the nozzle "
                  "is. This is the correction: where the head must be, minus the spot on the bed the camera then "
                  "looks at. For example -14.4, 38.9: the head goes 14.4 mm left of the target and 38.9 mm "
                  "behind it, because the camera sits to the right and in front of the nozzle.\n\n"
                  "A millimetre off is fine: the cross only has to be well in view. Work out… calculates it from "
                  "a position you read on the printer's screen.", widget=offset)
        self._row(form, "Height for photos, Z (mm)", self.first_z,
                  "The bed height while a photo is taken. On this printer the bed moves: a larger Z is a lower "
                  "bed, further from the camera. Choose the Z where the crosses are sharp.")
        self.distance_note = self._note()
        form.addRow("", self.distance_note)
        self._row(form, "Height for moving, Z (mm)", self.clearance,
                  "The bed goes down to this Z for every sideways move and for homing X and Y, so nothing "
                  "scrapes over the bed. It must be at least the height for photos, and the camera, its bracket "
                  "and cables must be clear of everything at this height.")
        self._row(form, "Sensor assembly offset X, Y (mm)", self.assembled_offset,
                  "The camera offset for phases C and D, when the camera sits inside the sensor assembly. "
                  "Filled in from the measured sensor offset.")
        self._row(form, "Sensor assembly photo Z (mm)", self.assembled_z,
                  "The height for photos in phases C and D. The sensor housing must stay above the targets and "
                  "the crosses must be sharp.")
        light = QHBoxLayout()
        light.addWidget(self.auto_light)
        form.addRow("", light)
        explanation = ("After homing, the camera goes to the centre target and the app adjusts the exposure until the "
                       "brightest part is bright but not overexposed; it changes the LED ring only when the exposure "
                       "alone is not enough. Then the light stays the same for the whole run. In A–D it is set "
                       "once more when the sensor assembly goes on.")
        self.auto_light.setToolTip(explanation)
        self._row(form, "Exposure (µs)", self.exposure,
                  "How long the camera collects light for one photo. White paper should be bright, not overexposed.")
        return box

    def _advanced_page(self):
        page = QWidget()
        form = QFormLayout(page)
        self._row(form, "Move speed (mm/s)", self.speed,
                  "How fast the head moves between the targets. The result counts for this speed.")
        self._row(form, "Wait after stopping (s)", self.settle,
                  "Pause between the end of a move and the photo, so vibration has died out.")
        self._row(form, "Cycles", self.cycles,
                  "One cycle is a trip from corner P to corner Q and back: one reading at each. In Backlash it is "
                  "one pair of arrivals per axis. More cycles make the spread more reliable and take longer. "
                  "The Pilot always does five.")
        self._row(form, "Photos per stop", self.frames,
                  "Their average is one reading, which reduces camera noise. Every photo takes about 37 MB.")
        self._row(form, "Camera remounts (D)", self.remounts,
                  "How many times you take the camera off and put it back, to see how much that shifts it.")
        self._row(form, "Cycles per remount (D)", self.remount_cycles, "Cycles measured after each remount.")
        self._row(form, "Camera gain", self.gain,
                  "Electronic amplification. Leave it at 1: a higher gain is brighter but noisier.")
        self._row(form, "Lens to target (mm)", self.working_distance,
                  "Distance from the lens to the targets, stored with the results. It follows the height for "
                  "photos when the Focus-Field working distance is measured.")
        self._row(form, "Lens calibration (lens.json)", self.lens,
                  "The measured distortion of the lens. Filled in from the Focus-Field settings. Use the one "
                  "made with this camera, at this focus.", widget=self._browse_row(self.lens, "Select Focus-Field lens.json"))
        return page

    # ---------------- values the app fills in ----------------
    def _load_sheet(self):
        """The sheet used last: its type, layout file and measured square distance."""
        if self.settings is not None:
            index = self.medium.findData(self.settings.value(f"{self.KEY}/medium", self.DEFAULT_MEDIUM))
            self.medium.setCurrentIndex(max(index, 0))
            plate = str(self.settings.value(f"{self.KEY}/plate", "") or "")
            if plate and Path(plate).is_file():
                self.plate.setText(plate)
                self.pitch.setText(str(self.settings.value(f"{self.KEY}/pitch", "") or ""))
        self._sheet = self._sheet_identity()
        self.plate.textChanged.connect(self._sheet_changed)
        self.pitch.textChanged.connect(self._remember_sheet)
        self.medium.currentIndexChanged.connect(self._sheet_changed)

    def _sheet_identity(self):
        return self.medium.currentData(), self.plate.text().strip()

    def _sheet_changed(self, *_):
        if self._sheet_identity() != self._sheet:
            self._sheet = self._sheet_identity()
            self.pitch.clear()              # measured on another sheet
        self._remember_sheet()

    def _remember_sheet(self, *_):
        if self.settings is not None:
            for name, value in (("medium", self.medium.currentData()), ("plate", self.plate.text().strip()),
                                ("pitch", self.pitch.text().strip())):
                self.settings.setValue(f"{self.KEY}/{name}", value)

    def _effective_settings(self):
        settings = machine_settings.load()
        return self.profiles.resolve(settings) if self.profiles is not None else settings

    def fill_defaults(self, *, replace=False):
        """Fill in what is known: the sensor profile first, then the Focus-Field and sensor settings.
        A value the user typed stays, unless `replace` (another profile was chosen)."""
        try:
            settings = self._effective_settings()
        except (OSError, ValueError) as error:
            self._fixture = None
            self.source_note.setText(str(error))
            return
        fixture = settings.focusfield
        self._fixture = fixture if fixture.enabled and fixture.measured else None
        active = self.profiles.active if self.profiles is not None else None
        saved = active.camera_xy if active else None
        values = setup_defaults(settings, active.sweep.nominal_wd_mm if active else Recipe().nominal_wd_mm)
        estimated = "first_offset" in values and saved is None and not self._start_centred()
        if saved is not None:
            values.update({name: value for name, value in (
                ("first_offset", saved.first_offset), ("first_z", saved.first_z), ("clearance_z", saved.clearance_z),
                ("assembled_offset", saved.assembled_offset), ("assembled_z", saved.assembled_z)) if value is not None})
        for name, field in (("first_offset", self.first_offset), ("first_z", self.first_z),
                            ("clearance_z", self.clearance), ("assembled_offset", self.assembled_offset),
                            ("assembled_z", self.assembled_z), ("lens", self.lens)):
            value = values.get(name)
            text = ("" if value is None else value if isinstance(value, str)
                    else ", ".join(f"{v:g}" for v in value) if isinstance(value, tuple) else f"{value:g}")
            if replace or field.text() == self._filled.get(field, ""):
                field.setText(text)
                self._filled[field] = text
        if saved is not None and replace:
            self.auto_light.setChecked(saved.auto_light)
            self.exposure.setValue(saved.exposure_us)
            self.gain.setValue(saved.gain)
        if saved is not None:
            note = f"Filled in from the profile {active.name}."
        else:
            parts = []
            if estimated:
                parts.append("The camera offset is an estimate from the tactile sensor's position. Check it with "
                             "Work out…, then save it to a profile.")
            parts.append("The heights come from the Focus-Field settings." if self._fixture else
                         "The heights are not known: measure the Focus-Field working distance, or enter them.")
            note = " ".join(parts)
        self.source_note.setText(note)
        self._update_distance()

    def _update_distance(self, *_):
        text = ""
        if self._fixture is not None:
            try:
                distance = fixture_distance(self._fixture, dial_value(self.first_z.text()))
            except ValueError:
                distance = 0
            if distance > 0:
                self.working_distance.setValue(distance)
                text = f"The targets are then about {distance:.1f} mm from the lens."
        self.distance_note.setText(text)
        self.distance_note.setVisible(bool(text))

    def _work_out_offset(self):
        """Camera offset from the head position at which the centre cross is in the middle of the image."""
        try:
            if not self.plate.text().strip():
                raise ValueError("First save or choose the target layout: the offset is worked out from where its "
                                 "centre cross is.")
            document = json.loads(Path(self.plate.text().strip()).read_text(encoding="utf-8"))
            centre = tuple(float(value) for value in document["targets"]["M"])
            if len(centre) != 2:
                raise ValueError("The target layout has no centre cross.")
        except (OSError, KeyError, TypeError, ValueError) as error:
            QMessageBox.warning(self, "Work out the camera offset", f"Cannot read the centre cross: {error}")
            return
        text, accepted = QInputDialog.getText(
            self, "Work out the camera offset",
            "1. Tape the target sheet down (or leave the plate where it was printed).\n"
            "2. Home the printer without the camera, then mount the camera.\n"
            "3. Move the head until the centre cross is in the middle of the live image\n"
            "    (shown in the Printer Controls tab). Keep the bed low while moving sideways.\n"
            f"    The cross is at bed X {centre[0]:g}, Y {centre[1]:g}.\n"
            "4. Type the X and Y the printer's screen shows now, for example 90.6, 141.4:")
        if not accepted:
            return
        field = QLineEdit(text)
        try:
            head = self._pair(field, "the printer's X and Y", None)
        except ValueError as error:
            QMessageBox.warning(self, "Work out the camera offset", str(error))
            return
        self.first_offset.setText(", ".join(f"{at - bed:.2f}" for at, bed in zip(head, centre)))

    # ---------------- sensor profiles ----------------
    def _sync_profiles(self, *, replace=False):
        if self.profiles is not None:
            self.profile_picker.clear()
            self.profile_picker.addItem(MACHINE_SETTINGS_LABEL, None)
            for key, profile in self.profiles.entries.items():
                self.profile_picker.addItem(profile.name, key)
            self.profile_picker.setCurrentIndex(self.profile_picker.findData(self.profiles.active_id))
            self._profile_id = self.profiles.active_id
        self.fill_defaults(replace=replace or not self._filled)

    def _profiles_changed(self, *_):
        self._sync_profiles(replace=self._profile_id != self.profiles.active_id)

    def _select_profile(self, *_):
        key = self.profile_picker.currentData()
        if key == self.profiles.active_id:
            return
        if self.profiles_busy():
            self.status.setText("Wait for the Focus-Field task to finish before choosing another profile.")
        elif (self.profiles.draft is None or QMessageBox.question(
                self, "Switch sensor profile", "Discard unsaved Focus-Field fixture changes?") == QMessageBox.Yes):
            try:
                self.profiles.select(key)
                return
            except (OSError, ValueError, TypeError) as error:
                QMessageBox.warning(self, "Sensor profiles", str(error))
        self.profile_picker.setCurrentIndex(self.profile_picker.findData(self.profiles.active_id))

    def _camera_values(self):
        def z(field, label, optional=False):
            if optional and not field.text().strip():
                return None
            try:
                return dial_value(field.text())
            except ValueError:
                raise ValueError(f"Enter {label} in mm") from None

        return CameraXYDefaults(
            self._pair(self.first_offset, "the camera offset", None), z(self.first_z, "the height for photos"),
            z(self.clearance, "the height for moving"),
            self._pair(self.assembled_offset, "the sensor assembly offset", None)
            if self.assembled_offset.text().strip() else None,
            z(self.assembled_z, "the sensor assembly photo Z", True),
            self.auto_light.isChecked(), self.exposure.value(), self.gain.value())

    def _save_profile(self):
        if self.profiles_busy():
            self.status.setText("Wait for the Focus-Field task to finish before saving a profile.")
            return
        active, update = self.profiles.active, False
        try:
            values = self._camera_values()
            if active is not None:
                choice = QMessageBox(self)
                choice.setWindowTitle("Save to profile")
                choice.setText(f"Save the camera offset, heights and light settings to {active.name}?")
                update_button = choice.addButton(f"Update {active.name}", QMessageBox.AcceptRole)
                copy_button = choice.addButton("Save as new profile…", QMessageBox.ActionRole)
                choice.addButton(QMessageBox.Cancel)
                choice.exec()
                if choice.clickedButton() not in (update_button, copy_button):
                    return
                update = choice.clickedButton() is update_button
            if update:
                self.profiles.save_camera_xy(values)
            else:
                name, accepted = QInputDialog.getText(self, "New sensor profile", "Profile name")
                if not accepted:
                    return
                settings = self._effective_settings()
                recipe = Recipe()
                sweep = active.sweep if active else SweepDefaults(
                    recipe.nominal_wd_mm, recipe.step_mm, (recipe.wd_end_mm - recipe.wd_start_mm) / 2, False,
                    recipe.wd_start_mm, recipe.wd_end_mm)
                self.profiles.save(name, settings.focusfield, sweep, settings.printer.z_max, camera_xy=values)
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, "Cannot save sensor profile", str(error))
            return
        self.status.setText(f"Saved to the profile {self.profiles.active.name}.")

    def _led_ring(self, worker):
        if self.lighting is None:
            return None
        from .focusfield_panel import _LedRing
        return _LedRing(self.lighting, lambda pct, reply: worker.led.emit(pct, reply), worker.cancel.is_set)

    def _set_led(self, brightness, reply):
        reply(self.lighting.use_setting(self.lighting.color, brightness, owner="camera"))

    def showEvent(self, event):
        super().showEvent(event)
        if not self.active:
            self.fill_defaults()            # the Focus-Field tab may have measured something new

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
        widget = QWidget()
        row = QHBoxLayout(widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(field, 1)
        row.addWidget(button)
        return widget

    @staticmethod
    def _pair(field, label, fallback):
        if not field.text().strip() and fallback is not None:
            return fallback
        try:
            left, right = field.text().split(",")
            return dial_value(left), dial_value(right)
        except ValueError:
            raise ValueError(f"Enter {label} as two numbers separated by a comma") from None

    def _update_options(self, *_):
        mode = self.mode.currentData()
        paper = self.medium.currentData() == "paper"
        protocol = mode == "protocol"
        self.save_paper.setVisible(paper)
        centred = self._start_centred()
        self.centred.setVisible(paper)
        self.centred_note.setVisible(centred)
        for field, on in ((self.first_offset, not centred), (self.filament, not paper), (self.approach, mode == "backlash"),
                          (self.trial_speeds, mode == self.SPEEDS_MODE), (self.assembled_offset, protocol),
                          (self.assembled_z, protocol), (self.remounts, protocol), (self.remount_cycles, protocol),
                          (self.cycles, mode != "pilot"), (self.exposure, not self.auto_light.isChecked())):
            self._show(field, on)
        self.fill_defaults()                # its note depends on whether the offset is used
        self.hint.setText(self.HINTS[mode])

    def _start_centred(self):
        return self.medium.currentData() == "paper" and self.centred.isChecked()

    def _layout_offsets(self):
        """The camera offsets that new targets must be within reach of."""
        offsets = (self._pair(self.first_offset, "the camera offset", (0, 0)),)
        if self.mode.currentData() == "protocol":
            offsets += (self._pair(self.assembled_offset, "the sensor assembly offset", (0, 0)),)
        return offsets

    def _save_paper_targets(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save target sheet", "camera_xy_targets.pdf", "A4 PDF (*.pdf)")
        if not path:
            return
        output = Path(path).with_suffix(".pdf")
        try:
            manifest = save_paper_targets(output, machine_settings.load(), self._layout_offsets(),
                                          centred=self._start_centred())
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Save target sheet", str(error))
            return
        self.plate.setText(str(manifest))
        self.pitch.clear()                  # a new sheet, also when it replaces the same file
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

        centred = self._start_centred()
        first = Mount((0, 0) if centred else        # read from the printer when the run starts
                      self._pair(self.first_offset, "the camera offset", (0, 0) if simulate else None),
                      z(self.first_z, "the height for photos", 60))
        assembled = first if mode != "protocol" else Mount(
            self._pair(self.assembled_offset, "the sensor assembly offset", (0, 0) if simulate else None),
            z(self.assembled_z, "the sensor assembly photo Z", first.measure_z))
        # Not measured yet: the setup checkpoint asks for it and shows the drawn distance.
        pitch = self._pair(self.pitch, "the distance between the small squares", NOMINAL_PITCH)
        trials = self.trial_speeds.text().strip() if mode == self.SPEEDS_MODE else ""
        try:
            speeds = tuple(dial_value(value) for value in trials.split(",")) if trials else ()
        except ValueError:
            raise ValueError("Enter trial speeds in mm/s separated by commas") from None
        clearance = z(self.clearance, "the height for moving", max(90, first.measure_z, assembled.measure_z))
        return OpticalPlan(simulate, mode, first, assembled, clearance,
                           self.speed.value(), self.settle.value(), self.cycles.value(), self.remounts.value(),
                           self.remount_cycles.value(), self.frames.value(), self.working_distance.value(),
                           pitch, self.exposure.value(), self.gain.value(), self.lens.text().strip(),
                           self.plate.text().strip(), self.filament.text().strip(), speeds,
                           target_medium=self.medium.currentData(), approach_mm=self.approach.value(),
                           start_centred=centred and bool(self.plate.text().strip() or not simulate),
                           auto_light=self.auto_light.isChecked(),
                           profile=self.profiles.active.name if self.profiles is not None and self.profiles.active
                           else "")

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
                print_note = "Use the printed, trimmed sheet that belongs to the selected target layout."
            elif plan.existing_plate:
                print_note = "Reuse the unchanged plate from the selected layout."
            else:
                print_note = ("This starts a print. Confirm a clean, empty black plate, white filament "
                              "loaded, and the sensor, bracket and measurement camera removed from the "
                              "head. Stay at the printer for its start sequence.")
            length = dist(points["P"], points["Q"])
            route = (f"M {points['M']} · {plan.approach_mm:g} mm approach along each axis"
                     if plan.mode == "backlash" else
                     f"P {points['P']} · Q {points['Q']} · {length:.1f} mm diagonal")
            if plan.start_centred:
                route = ("Starts where the camera stands now" + (
                    f" · {plan.approach_mm:g} mm approach along each axis" if plan.mode == "backlash" else
                    f" · {length / 2:.0f} mm towards two opposite corners"))
            head = (f"- The camera is above the centre cross NOW, the printer was homed before that, and nobody pushed "
                    "the head or restarted the printer since. The bed goes down and the head drives right of the "
                    "sensor holder before it homes."
                    if plan.start_centred else
                    f"- The head is right of the holder (X > {settings.dock.keepout_x[1]:g}). Homing moves Y "
                    "towards the door first, and in front of the holder the head would hit it.\n"
                    "- The printer did not restart since it was homed: this run does not home Z.")
            place = dock.state()
            doubt = {dock.ON_HEAD: " (the app thinks it is still on the head: hang it back by hand first)",
                     dock.UNKNOWN: " (the app does not know where it is: look and make sure)"}.get(place, "")
            message = (f"{print_note}\n\nConfirm before anything prints or moves:\n"
                       f"- The tactile sensor hangs in its holder, NOT on the head{doubt}.\n"
                       f"{head}\n\n"
                       f"{route}\nXY {plan.speed_mm_s:g} mm/s · moving at Z {plan.clearance_z:g} mm\n"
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
        self._launch(OpticalWorker(plan, settings, folder, link, self), "Starting Camera XY…")

    def _launch(self, worker, text):
        self.worker = worker
        self.worker.progress.connect(self.status.setText)
        self.worker.waiting.connect(self._waiting)
        self.worker.preview.connect(self._show_preview)
        self.worker.led.connect(self._set_led)
        self.worker.ring = self._led_ring(self.worker)
        self.worker.finished.connect(self._finished)
        self.settings_widget.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.open_results.setEnabled(False)
        self.summary.hide()
        self.preview.hide()
        self.print_unconfirmed = False
        self.status.setStyleSheet("")
        self.status.setText(text)
        self.activeChanged.emit(True)
        self.worker.start()

    def _show_preview(self, gray):
        height, width = gray.shape
        image = QImage(gray.tobytes(), width, height, width, QImage.Format_Grayscale8)
        self.preview.setPixmap(QPixmap.fromImage(image))
        self.preview.show()

    def _waiting(self, text, request_pitch):
        if self.worker is not None and not self.worker.cancel.is_set():
            if request_pitch and not self.pitch.text().strip():
                text += ("\nThe field below shows the drawn distance. Replace it with what you measure on the printed "
                         "target: its scale error goes straight into the results.")
            self.status.setText(text)
            self.measured_pitch.setText(self.pitch.text().strip() or ", ".join(f"{v:g}" for v in NOMINAL_PITCH))
            self.measured_pitch.setVisible(request_pitch)
            self.resume.show()

    def _continue(self):
        if self.worker is not None and self.resume.isVisible() and not self.worker.cancel.is_set():
            answer = True
            if self.measured_pitch.isVisible():
                try:
                    answer = self._pair(self.measured_pitch, "the distance between the small squares", None)
                    if min(answer) <= 0:
                        raise ValueError("The distance between the small squares must be positive")
                    if answer != NOMINAL_PITCH:
                        self.pitch.setText(self.measured_pitch.text())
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
        if worker.plan.auto_light and worker.session is not None and worker.session.files.manifest.get("light"):
            self.exposure.setValue(worker.session.exposure_us)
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
