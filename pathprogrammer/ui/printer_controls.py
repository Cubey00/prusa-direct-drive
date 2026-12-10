"""Manual printer movement and the live load cell reading."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from ..ipc import JOG_MAX_MM, JOG_MIN_MM


class PrinterControls(QWidget):
    connection_requested = Signal()
    jog_requested = Signal(str, float)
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

        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addWidget(QLabel("Strain gauge"))
        layout.addWidget(self.force)
        layout.addSpacing(12)
        layout.addLayout(grid)
        layout.addWidget(self.status)
        layout.addStretch()
        self.refresh(connected=False, starting=False, moving=False, blocked=False, force=None)

    def _jog(self, axis, sign):
        step = self.steps[axis]
        step.interpretText()
        self.jog_requested.emit(axis, sign * step.value())

    def refresh(self, *, connected, starting, moving, blocked, force):
        self.connect_button.setText("Disconnect printer" if connected or starting else "Connect printer")
        self.connect_button.setEnabled(not (moving or blocked))
        self.connection.setText("Connected" if connected else
                                "Connecting…" if starting else "Disconnected")
        self.stop_button.setEnabled(connected and moving)
        for (axis, sign), button in self.jog_buttons.items():
            button.setEnabled(connected and not moving and not blocked and
                              (axis != "z" or sign > 0 or force is not None))
        self.force.setText(f"{force:+.1f} g" if force is not None else "No live reading")
        self.force.setToolTip("Live tared force" if force is not None else "Waiting for fresh load cell data")
