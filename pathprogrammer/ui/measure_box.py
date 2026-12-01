"""Measure: drive the sensor to the parts of the plate. First step: hover just above point 1."""
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton,
                               QSpinBox, QVBoxLayout)

from .. import measure, tactile_mnist
from ..measure import HOVER_TEXT
from .style import action_button

INDIGO, INDIGO_DARK = "#4f46e5", "#4338ca"
GREEN, GREEN_DARK = "#16a34a", "#15803d"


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
        self.max_force.setToolTip("Maximum load cell force: a step stops here and the procedure ends")
        self.step_mm = QDoubleSpinBox()
        self.step_mm.setRange(0.01, 1.0)
        self.step_mm.setDecimals(2)
        self.step_mm.setSingleStep(0.05)
        self.step_mm.setSuffix(" mm")
        self.step_mm.setValue(0.1)
        self.step_mm.setMinimumHeight(self.step_mm.sizeHint().height())
        self.step_mm.setToolTip("How far the sensor presses deeper per step")
        self.n_steps = QSpinBox()
        self.n_steps.setRange(1, 200)
        self.n_steps.setValue(10)
        self.n_steps.setMinimumHeight(self.n_steps.sizeHint().height())
        self.n_steps.setToolTip("Number of steps after the first touch (one photo per step)")
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("Max force", self.max_force)
        form.addRow("Down per step", self.step_mm)
        form.addRow("Steps", self.n_steps)
        proc_row = QHBoxLayout()
        proc_row.addWidget(self.proc_btn, 1)
        proc_row.addLayout(form)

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
                             "How far above the top of a part the sensor stops before touching it. Less "
                             "is faster; leave room in case the part is a little higher than expected.")
        self.fast_speed = spin(0.2, 5.0, measure.FAST_SPEED, 1, 0.5, " mm/s",
                               "Speed of the first part of the approach, where nothing can be in the way "
                               "(it only stops at 100 g there)")
        self.slow_zone = spin(0.5, 10.0, measure.CREEP_SAFE_MM, 1, 0.5, " mm",
                              "The last part of the approach, gone slowly with the sensitive contact "
                              "detection (the part may lie this much higher than expected)")
        self.slow_speed = spin(0.02, 0.5, measure.SLOW_SPEED, 2, 0.05, " mm/s",
                               "Speed of that last part: slower stops sooner after the contact")
        approach = QFormLayout()
        approach.setContentsMargins(0, 0, 0, 0)
        approach.addRow("Hover height", self.hover_mm)
        approach.addRow("Fast approach", self.fast_speed)
        approach.addRow("Slow last part", self.slow_zone)
        approach.addRow("Slow speed", self.slow_speed)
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
        self.bed_margin = spin(0.01, 20.0, 0.5, 2, 0.1, " mm", "Clearance to retain above the bed")
        self.z_uncertainty = spin(0.01, 10.0, 0.3, 2, 0.1, " mm", "Bed calibration and print-height uncertainty")
        self.xy_uncertainty = spin(0.01, 10.0, 0.3, 2, 0.1, " mm", "XY positioning uncertainty")
        self.preview_btn = QPushButton("Preview touch plan…")
        for label, w in (("Protocol", self.protocol), ("Random touch count", self.random_count),
                         ("Random seed", self.random_seed), ("Grid rows", self.grid_rows),
                         ("Grid columns", self.grid_columns), ("Bed clearance margin", self.bed_margin),
                         ("Z uncertainty", self.z_uncertainty), ("XY uncertainty", self.xy_uncertainty)):
            controls.addRow(label, w)
        controls.addRow(self.preview_btn)
        self.protocol.currentIndexChanged.connect(self._protocol_controls)
        self.benchmark.hide()
        lay = QVBoxLayout(self)
        lay.addLayout(proc_row)
        lay.addLayout(approach)
        lay.addWidget(self.benchmark)
        lay.addWidget(self.hover_btn)
        lay.addWidget(self.next_btn)
        lay.addWidget(self.touch_btn)
        lay.addWidget(self.step_btn)
        lay.addWidget(self.depth_label)
        lay.addWidget(self.status)

    def set_benchmark_mode(self, mode):
        self.benchmark.setVisible(mode in ("small", "grid"))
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
        for w in (self.grid_rows, self.grid_columns):
            w.setEnabled(protocol == "grid")

    def acquisition(self):
        return tactile_mnist.Acquisition(
            protocol=self.protocol.currentData(), count=self.random_count.value(), seed=self.random_seed.value(),
            rows=self.grid_rows.value(), columns=self.grid_columns.value(), margin_mm=self.bed_margin.value(),
            uncertainty_mm=self.z_uncertainty.value(), positioning_mm=self.xy_uncertainty.value(),
            steps=self.n_steps.value(), step_mm=self.step_mm.value(), hover_mm=self.hover_mm.value())

    def set_hover_text(self, mm):
        """The buttons name the hover height that is set."""
        t = f"{mm:g} mm"
        self.hover_btn.setText(f"Hover {t} above point 1")
        self.hover_btn.setToolTip("The bed lowers to a safe height, the head drives to the first part of the "
                                  f"plate and the sensor stops {t} above its top")
        self.next_btn.setToolTip("The bed first lowers to a safe height (the sensor goes up, clear of all "
                                 f"parts), the head drives to the next part and the sensor stops {t} above its top")

    def set_status(self, text, level="info"):
        color = {"info": "#64748b", "ok": "#16a34a", "busy": "#2563eb", "error": "#c00000"}[level]
        self.status.setStyleSheet(f"color: {color}; font-weight: normal;")
        self.status.setText(text)
