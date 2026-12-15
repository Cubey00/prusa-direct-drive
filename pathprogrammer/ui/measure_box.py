"""Measure: drive the sensor to the parts of the plate. First step: hover just above point 1."""
from PySide6.QtWidgets import (QCheckBox, QComboBox, QPlainTextEdit, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QVBoxLayout)

from .. import indentation, measure, tactile_mnist
from ..measure import HOVER_TEXT
from .style import action_button, add_input_help_row

SETTLE_MS = 1000.0    # default photo settle time of the whole measuring procedure (measure/settle_ms)

INDIGO, INDIGO_DARK = "#4f46e5", "#4338ca"
GREEN, GREEN_DARK = "#16a34a", "#15803d"


class PlainText(QPlainTextEdit):
    """A multi-line text field with the QLineEdit-style text()/setText() the identity fields share."""

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)


class MeasureBox(QGroupBox):
    def __init__(self, parent=None):
        super().__init__("Measure", parent)
        # --- the whole procedure in one click, with its settings next to it ---
        self.proc_btn = QPushButton("Do whole measuring procedure")
        self.proc_btn.setToolTip("Home X and Y (uses the saved calibration), go just above each part, touch the "
                                 "object (indentation 0, photo), then press the set number of steps deeper with "
                                 "a photo at every step. Stops early at the max force. All photos go into one new "
                                 "folder named after the date and start time.")
        action_button(self.proc_btn, GREEN, GREEN_DARK)
        self.max_force = QDoubleSpinBox()
        self.max_force.setRange(10.0, 1000.0)   # below [forces] max_force_g (1100) and the force guard (1200)
        self.max_force.setDecimals(0)
        self.max_force.setSingleStep(10.0)
        self.max_force.setSuffix(" g")
        self.max_force.setValue(300.0)
        self.max_force.setMinimumHeight(self.max_force.sizeHint().height())
        self.max_force.setToolTip("The load-cell force limit in grams. Reaching it ends this touch early. "
                                  "The procedure continues to the next location.")
        self.step_mm = QDoubleSpinBox()
        self.step_mm.setRange(0.01, 1.0)
        self.step_mm.setDecimals(2)
        self.step_mm.setSingleStep(0.05)
        self.step_mm.setSuffix(" mm")
        self.step_mm.setValue(0.1)
        self.step_mm.setMinimumHeight(self.step_mm.sizeHint().height())
        self.step_mm.setToolTip("How far the sensor presses deeper per step. Multiply by Steps for the requested stroke.")
        self.n_steps = QSpinBox()
        self.n_steps.setRange(1, 200)
        self.n_steps.setValue(10)
        self.n_steps.setMinimumHeight(self.n_steps.sizeHint().height())
        self.n_steps.setToolTip("Number of indentation steps after the first-contact photo. Each completed step adds a photo.")
        self.indentation_mode = QComboBox()
        self.indentation_mode.addItem("Quick (nylon)", indentation.QUICK)
        self.indentation_mode.addItem("Staged (nylon)", indentation.STAGED)
        self.indentation_mode.addItem("Off", indentation.OFF)
        self.indentation_mode.setToolTip(
            f"Quick and Staged use the calibration for the {indentation.HOLDER}. Quick corrects the depth "
            "in the run data. Staged makes additional guarded moves towards the requested depth. "
            "Choose Off for a different holder.")
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        for label, widget in (("Max force", self.max_force), ("Down per step", self.step_mm),
                              ("Steps", self.n_steps), ("Holder compensation", self.indentation_mode)):
            add_input_help_row(form, label, widget, widget.toolTip())
        proc_row = QHBoxLayout()
        proc_row.addWidget(self.proc_btn, 1)
        proc_row.addLayout(form)

        # --- what is measured with what: saved in each run's run_manifest.json ---
        def line(placeholder):
            w = QLineEdit()
            w.setPlaceholderText(placeholder)
            return w
        self.material_id = line("e.g. PETG, batch 3")
        self.specimen_id = line("e.g. plate 01, print 2")
        self.sensor_id = line("e.g. sensor A, elastomer 2")
        self.notes = line("Notes for this run")
        # the sensor polymer, in the researcher's own words (the user's choice, 2026-12-14: one free text
        # instead of many fields); saved with every run, kept between runs (check it after a swap)
        self.sensor_polymer = PlainText()
        self.sensor_polymer.setPlaceholderText(
            "Sensor polymer: anything relevant, e.g. formulation, batch, thickness (mm), cure, age, "
            "conditioning, temperature / humidity during the test")
        self.sensor_polymer.setFixedHeight(64)
        ident = QHBoxLayout()
        ident.setContentsMargins(0, 0, 0, 0)
        for fields in ((("Material", self.material_id, "Material of the printed objects (and batch). Saved in "
                         "run_manifest.json of every procedure run; empty = recorded as unknown."),
                        ("Specimen", self.specimen_id, "Which specimen or print is measured. Saved in "
                         "run_manifest.json; empty = recorded as unknown.")),
                       (("Sensor", self.sensor_id, "Which sensor assembly (elastomer, optics, mounting) is on "
                         "the head. Saved in run_manifest.json; empty = recorded as unknown."),
                        ("Notes", self.notes, "Free text saved in run_manifest.json with the run."))):
            column = QFormLayout()
            column.setContentsMargins(0, 0, 0, 0)
            for label, widget, explanation in fields:
                add_input_help_row(column, label, widget, explanation)
            ident.addLayout(column, 1)
        polymer = QFormLayout()
        polymer.setContentsMargins(0, 0, 0, 0)
        add_input_help_row(polymer, "Sensor polymer", self.sensor_polymer,
                           "Free text about the polymer of the sensor that is on the head: whatever is "
                           "relevant for the study. Saved in run_manifest.json (sensor.sensor_polymer) of every "
                           "run; empty = recorded as unknown. It stays for the next run: update it when the "
                           "sensor is swapped.")

        # --- how the sensor approaches a part (also for the buttons below) ---
        def spin(lo, hi, value, decimals, step, suffix, tip):
            w = QDoubleSpinBox()
            w.setRange(lo, hi)
            w.setDecimals(decimals)
            w.setSingleStep(step)
            w.setSuffix(suffix)
            w.setValue(value)
            w.setToolTip(tip)
            w.setMinimumHeight(w.sizeHint().height())      # never squashed flat
            return w
        self.hover_mm = spin(1.0, 20.0, measure.HOVER_MM, 1, 0.5, " mm",
                             "How far above the expected contact surface the sensor stops before searching for "
                             "contact. A higher hover allows more room and takes longer to approach.")
        self.fast_speed = spin(0.2, 5.0, measure.FAST_SPEED, 1, 0.5, " mm/s",
                               "Speed of the initial approach for ordinary plates. Tactile MNIST uses Slow speed "
                               "for the entire contact search.")
        self.slow_zone = spin(0.5, 10.0, measure.CREEP_SAFE_MM, 1, 0.5, " mm",
                              "Distance reserved for sensitive contact detection on ordinary plates. The entire "
                              "Tactile MNIST contact search uses sensitive detection.")
        self.slow_speed = spin(0.02, 0.5, measure.SLOW_SPEED, 2, 0.05, " mm/s",
                               "Contact-search speed in millimeters per second. It applies to the whole search "
                               "in Tactile MNIST. Lower speeds give the load cell more time to detect contact.")
        self.settle_ms = spin(0.0, 10000.0, SETTLE_MS, 0, 100.0, " ms",
                              "Whole measuring procedure: how long the bed stands still after each touch or "
                              "step before the photo is asked for. The force can still relax during this "
                              "time (force mode stops at the target, it does not hold the force). Saved in "
                              "procedure.json and run_manifest.json; every photo also records the time that "
                              "really passed since the move ended.")
        self.reference_photos = QCheckBox("Unloaded + recovery photo per part")
        self.reference_photos.setChecked(True)
        self.reference_photos.setToolTip(
            "Whole measuring procedure: one photo of each part while the sensor hovers above it before the "
            "first touch (phase 'unloaded'), and one after the last press, once the sensor has lifted back "
            "off the part (phase 'recovery'). Both with the run's camera and LED settings, so every "
            "loaded photo has an unloaded reference of the same part.")
        approach = QFormLayout()
        approach.setContentsMargins(0, 0, 0, 0)
        for label, widget in (("Hover height", self.hover_mm), ("Fast approach", self.fast_speed),
                              ("Slow last part", self.slow_zone), ("Slow speed", self.slow_speed),
                              ("Photo settle time", self.settle_ms), ("Reference photos", self.reference_photos)):
            add_input_help_row(approach, label, widget, widget.toolTip())
        self.hover_btn = QPushButton(f"Hover {HOVER_TEXT} above point 1")
        self.hover_btn.setToolTip("The bed lowers to a safe height, the head drives to the first part of the "
                                  f"plate and the sensor stops {HOVER_TEXT} above its top")
        action_button(self.hover_btn, INDIGO, INDIGO_DARK)
        self.next_btn = QPushButton("Go to next point")
        self.next_btn.setToolTip("The bed first lowers to a safe height (the sensor goes up, clear of all "
                                 "parts), the head drives to the next part and the sensor stops "
                                 f"{HOVER_TEXT} above its top")
        action_button(self.next_btn, INDIGO, INDIGO_DARK)
        self.next_btn.setEnabled(False)
        self.touch_btn = QPushButton("Move very slowly until the sensor touches the object")
        self.touch_btn.setToolTip("The bed rises very slowly (0.1 mm/s) and stops as soon as the load cell "
                                  "feels contact; the sensor then just touches the object. STOP stops it.")
        action_button(self.touch_btn, INDIGO, INDIGO_DARK)
        self.step_btn = QPushButton("Go 0.1 mm down")
        self.step_btn.setToolTip("The sensor presses 0.1 mm deeper into the object (the bed rises 0.1 mm) "
                                 "and stops as soon as the force exceeds 300 g. Only after the first touch.")
        action_button(self.step_btn, INDIGO, INDIGO_DARK)
        self.depth_label = QLabel("")
        self.depth_label.setStyleSheet("font-weight: bold;")
        self.status = QLabel("Open a plate and calibrate; then the sensor can go to the parts.")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #64748b; font-weight: normal;")
        self.benchmark = QGroupBox("Tactile MNIST")
        controls = QFormLayout(self.benchmark)
        self.protocol = QComboBox()
        self.random_count = QSpinBox()
        self.random_count.setRange(1, 100)
        self.random_count.setValue(5)
        self.random_seed = QSpinBox()
        self.random_seed.setRange(0, 2**31 - 1)
        self.grid_rows = QSpinBox()
        self.grid_columns = QSpinBox()
        for w in (self.grid_rows, self.grid_columns):
            w.setRange(1, 20)
            w.setValue(4)
        self.grid_pitch = spin(0.0, 50.0, 0.0, 1, 1.0, " mm", "Distance between neighbouring touches of a "
                               "grid scan, in X and Y. 0 = use Grid rows x Grid columns. Large objects: e.g. "
                               "10 mm touches the object every centimetre (the 22 mm sensor overlaps, which is fine).")
        self.grid_pitch.setSpecialValueText("Rows x columns")
        self.bed_margin = spin(0.01, 20.0, 0.5, 2, 0.1, " mm", "Extra space to keep above the bed after the "
                               "full stroke. The first-contact check reserves at least 1 mm for stroke plus this "
                               "margin and Z uncertainty.")
        self.z_uncertainty = spin(0.01, 10.0, 0.3, 2, 0.1, " mm", "Allowance for errors in the bed calibration "
                                  "and printed height. A larger allowance can make low contact locations fail preflight.")
        self.xy_uncertainty = spin(0.01, 10.0, 0.3, 2, 0.1, " mm", "Allowance for lateral positioning error. "
                                   "Larger values narrow random offsets and make overlap and collision checks more conservative.")
        self.preview_btn = QPushButton("Preview touch plan…")
        fields = (
            ("Protocol", self.protocol, "Centered takes one touch at each small digit's center. With Random offsets, "
             "the sensor takes several touches around each small digit. Grid scan places touches in a regular pattern across "
             "one large digit and keeps cells without digit overlap marked as empty."),
            ("Random touch count", self.random_count, "Requested number of valid touch locations per digit. "
             "Preflight reports if it cannot find that many."),
            ("Random seed", self.random_seed, "Reuse the seed, plate and settings to reproduce the same offset "
             "plan. Change the seed for a different set of offsets."),
            ("Grid rows", self.grid_rows, "Number of rows from the front to the back of the bed, along Y. "
             "More rows reduce the distance between row centers."),
            ("Grid columns", self.grid_columns, "Number of columns from left to right, along X. "
             "More columns reduce the distance between column centers."),
            ("Grid spacing", self.grid_pitch, self.grid_pitch.toolTip()),
            ("Bed clearance margin", self.bed_margin, self.bed_margin.toolTip()),
            ("Z uncertainty", self.z_uncertainty, self.z_uncertainty.toolTip()),
            ("XY uncertainty", self.xy_uncertainty, self.xy_uncertainty.toolTip()),
        )
        for label, widget, explanation in fields:
            add_input_help_row(controls, label, widget, explanation)
        self.stroke_note = QLabel(wordWrap=True)
        controls.addRow(self.stroke_note)
        controls.addRow(self.preview_btn)
        self.protocol.currentIndexChanged.connect(self._protocol_controls)
        self.grid_pitch.valueChanged.connect(self._protocol_controls)
        for w in (self.step_mm, self.n_steps, self.bed_margin, self.z_uncertainty, self.max_force):
            w.valueChanged.connect(self._update_stroke_note)
        self.indentation_mode.currentIndexChanged.connect(self._update_stroke_note)
        self._update_stroke_note()
        self.benchmark.hide()
        # --- after the print: fetch the sensor from its holder (dock.py) ---
        self.pickup_btn = QPushButton("Pick up sensor head")
        self.pickup_btn.setToolTip("Right after a print: the head (still homed from the print) drives in line "
                                   "with the sensor holder, straight to it (the last bit slower), the magnet "
                                   "clicks the sensor on, and after 1 s it goes to the first printed part. "
                                   "No homing.")
        action_button(self.pickup_btn, GREEN, GREEN_DARK)
        self.dock_label = QLabel("")
        self.dock_label.setStyleSheet("color: #64748b; font-weight: normal;")
        self.dock_x_btn = QPushButton("Holder X...")
        self.dock_x_btn.setToolTip("Set the X of the middle of the sensor holder (where the head picks the "
                                   "sensor up), e.g. after moving the holder along the front")
        self.dock_x_btn.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 6px; color: #64748b; }")
        pickup_row = QHBoxLayout()
        pickup_row.addWidget(self.pickup_btn, 1)
        pickup_row.addWidget(self.dock_label)
        pickup_row.addWidget(self.dock_x_btn)
        lay = QVBoxLayout(self)
        lay.addLayout(pickup_row)
        lay.addLayout(proc_row)
        lay.addLayout(ident)
        lay.addLayout(polymer)
        lay.addLayout(approach)
        lay.addWidget(self.benchmark)
        lay.addWidget(self.hover_btn)
        lay.addWidget(self.next_btn)
        lay.addWidget(self.touch_btn)
        lay.addWidget(self.step_btn)
        lay.addWidget(self.depth_label)
        lay.addWidget(self.status)

    def set_benchmark_mode(self, mode, kind=None):
        """kind "large_object": one large object (e.g. a map) scanned on a grid with a spacing in mm."""
        self.benchmark.setVisible(mode in ("small", "grid"))
        large = kind == "large_object"
        self.benchmark.setTitle("Large object grid scan" if large else "Tactile MNIST")
        if large and self.grid_pitch.value() == 0:
            self.grid_pitch.setValue(10.0)
        self.protocol.clear()
        if mode == "small":
            self.protocol.addItem("Centered", "centered")
            self.protocol.addItem("Random offsets", "random")
        elif mode == "grid":
            self.protocol.addItem("Grid scan", "grid")
        self._protocol_controls()

    def _protocol_controls(self):
        protocol = self.protocol.currentData()
        for w in (self.random_count, self.random_seed):
            w.setEnabled(protocol == "random")
        self.grid_pitch.setEnabled(protocol == "grid")
        for w in (self.grid_rows, self.grid_columns):
            w.setEnabled(protocol == "grid" and self.grid_pitch.value() == 0)

    def _update_stroke_note(self):
        acq = self.acquisition(procedure=True)
        clearance = acq.required_mm + acq.uncertainty_mm
        self.stroke_note.setText(f"Planned Z travel is {acq.stroke_mm:g} mm. Minimum bed clearance at first "
                                 f"contact is {clearance:g} mm, including Z uncertainty.")

    def acquisition(self, *, procedure=False):
        extra_travel = (self.max_force.value() * indentation.COMPLIANCE_MM_PER_G
                        if procedure and self.indentation_mode.currentData() == indentation.STAGED else 0.0)
        return tactile_mnist.Acquisition(
            protocol=self.protocol.currentData(), count=self.random_count.value(), seed=self.random_seed.value(),
            rows=self.grid_rows.value(), columns=self.grid_columns.value(),
            pitch_mm=self.grid_pitch.value(), margin_mm=self.bed_margin.value(),
            uncertainty_mm=self.z_uncertainty.value(), positioning_mm=self.xy_uncertainty.value(),
            steps=self.n_steps.value(), step_mm=self.step_mm.value(), hover_mm=self.hover_mm.value(),
            compensation_travel_mm=extra_travel)

    IDENTITY = ("material_id", "specimen_id", "sensor_id", "notes", "sensor_polymer")

    def identity(self):
        """Material / specimen / sensor ids and notes as typed (run_manifest.identity makes "" null)."""
        return {k: getattr(self, k).text() for k in self.IDENTITY}

    def set_hover_text(self, mm):
        """The buttons name the hover height that is set."""
        t = f"{mm:g} mm"
        self.hover_btn.setText(f"Hover {t} above point 1")
        self.hover_btn.setToolTip("The bed lowers to a safe height, the head drives to the first part of the "
                                  f"plate and the sensor stops {t} above its top")
        self.next_btn.setToolTip("The bed first lowers to a safe height (the sensor goes up, clear of all "
                                 f"parts), the head drives to the next part and the sensor stops {t} above its top")

    def set_dock_state(self, state):
        """dock.ON_HEAD / IN_HOLDER / UNKNOWN (a bool still means on the head / in the holder)."""
        import dock
        if isinstance(state, bool):
            state = dock.ON_HEAD if state else dock.IN_HOLDER
        text = {dock.ON_HEAD: "Sensor: on the head", dock.IN_HOLDER: "Sensor: in its holder"}.get(
            state, "Sensor: unknown")
        self.dock_label.setText(text)
        self.dock_label.setToolTip("" if state in (dock.ON_HEAD, dock.IN_HOLDER) else
                                   "The app does not know where the sensor is, so homing is refused. "
                                   + dock.RESOLVE_UNKNOWN)
        self.dock_label.setStyleSheet("color: #64748b; font-weight: normal;" if state != dock.UNKNOWN
                                      else "color: #c00000; font-weight: bold;")

    def set_status(self, text, level="info"):
        color = {"info": "#64748b", "ok": "#16a34a", "busy": "#2563eb", "error": "#c00000"}[level]
        self.status.setStyleSheet(f"color: {color}; font-weight: normal;")
        self.status.setText(text)
