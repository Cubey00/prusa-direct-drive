"""Manual printer movement, live force, and shared camera controls."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDoubleSpinBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from loadcell_cal import MAX_G as CALIBRATION_MAX_G
from machine_settings import SETTINGS
from ..ipc import JOG_MAX_MM, JOG_MIN_MM, MANUAL_JOG_MAX_FORCE_G
from .force_graph import ForceGraph


class PrinterControls(QWidget):
    connection_requested = Signal()
    jog_requested = Signal(str, float, float)
    stop_requested = Signal()

    def __init__(self):
        super().__init__()
        self.connect_button = QPushButton("Connect printer")
        self.connect_button.clicked.connect(self.connection_requested)
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop_requested)

        self.connection = QLabel()
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.force = QLabel()
        self.force.setStyleSheet("font-size: 24px; font-weight: bold;")

        self.force_limit = QDoubleSpinBox()
        self.force_limit.setDecimals(1)
        self.force_limit.setRange(1, MANUAL_JOG_MAX_FORCE_G)
        self.force_limit.setSingleStep(100)
        self.force_limit.setValue(SETTINGS.forces.jog_stop_g)
        self.force_limit.setSuffix(" g")
        self.force_limit.setKeyboardTracking(False)
        self.force_limit.setAccessibleName("Bed-up limit")
        self.force_limit.setToolTip(
            "Applies on the next bed-up jog. A limit above the normal emergency drop threshold "
            "also raises that threshold while Printer Controls is active.")
        self.calibration_note = QLabel(f"Readings above {CALIBRATION_MAX_G / 1000:g} kg are estimates.")

        bar = QHBoxLayout()
        bar.addWidget(self.connect_button)
        bar.addWidget(self.connection)
        bar.addStretch()
        bar.addWidget(self.stop_button)

        grid = QGridLayout()
        grid.addWidget(QLabel("Axis"), 0, 0)
        grid.addWidget(QLabel("Step size"), 0, 1)
        self.steps = {}
        self.jog_buttons = {}
        for row, (axis, minimum) in enumerate(JOG_MIN_MM.items(), 1):
            step = QDoubleSpinBox()
            step.setDecimals(3)
            step.setRange(minimum, JOG_MAX_MM)
            step.setSingleStep(minimum)
            step.setValue(0.1)
            step.setSuffix(" mm")
            step.setKeyboardTracking(False)
            step.setToolTip(f"Minimum {minimum:g} mm")
            step.setAccessibleName(f"{axis.upper()} step size")
            self.steps[axis] = step
            grid.addWidget(QLabel(axis.upper()), row, 0)
            grid.addWidget(step, row, 1)
            labels = ("Bed up (Z−)", "Bed down (Z+)") if axis == "z" else (
                f"{axis.upper()} −", f"{axis.upper()} +")
            for column, (sign, label) in enumerate(zip((-1, 1), labels), 2):
                button = QPushButton(label)
                button.clicked.connect(lambda _, a=axis, sign=sign: self._jog(a, sign))
                grid.addWidget(button, row, column)
                self.jog_buttons[axis, sign] = button
        grid.setColumnStretch(4, 1)

        gauge = QGroupBox("Strain gauge")
        gauge_layout = QVBoxLayout(gauge)
        gauge_layout.addWidget(self.force)
        force_row = QHBoxLayout()
        limit_label = QLabel("Bed-up limit")
        limit_label.setBuddy(self.force_limit)
        force_row.addWidget(limit_label)
        force_row.addWidget(self.force_limit)
        force_row.addStretch()
        gauge_layout.addLayout(force_row)
        gauge_layout.addWidget(self.calibration_note)
        self.force_graph = ForceGraph()
        self.force_graph.empty_text = "Waiting for live load cell data."
        gauge_layout.addWidget(self.force_graph, 1)

        movement = QVBoxLayout()
        movement.addLayout(bar)
        movement.addLayout(grid)
        movement.addWidget(self.status)
        movement.addWidget(gauge, 1)

        camera = QGroupBox("Live camera")
        self.camera_layout = QVBoxLayout(camera)
        layout = QHBoxLayout(self)
        layout.addLayout(movement, 2)
        layout.addWidget(camera, 3)
        self.refresh(connected=False, starting=False, moving=False, blocked=False, force=None)

    def _jog(self, axis, sign):
        step = self.steps[axis]
        step.interpretText()
        self.force_limit.interpretText()
        self.jog_requested.emit(axis, sign * step.value(), self.force_limit.value())

    def refresh(self, *, connected, starting, moving, blocked, force, failed=False):
        self.connect_button.setText("Disconnect printer" if connected or starting or failed else "Connect printer")
        self.connect_button.setEnabled(not (moving or blocked))
        self.connection.setText("Connection failed" if failed else "Connected" if connected else
                                "Connecting…" if starting else "Disconnected")
        self.stop_button.setEnabled(connected and moving)
        self.force_limit.setEnabled(not moving)
        for (axis, sign), button in self.jog_buttons.items():
            button.setEnabled(connected and not moving and not blocked and
                              (axis != "z" or sign > 0 or force is not None))
        self.calibration_note.setVisible(
            self.force_limit.value() > CALIBRATION_MAX_G or
            (force is not None and abs(force) > CALIBRATION_MAX_G))
        self.force.setText(f"{force:+.1f} g" if force is not None else "No live reading")
        self.force.setToolTip("Live tared force" if force is not None else "Waiting for fresh load cell data")
