"""Choose an LED color using fixed red, green, and blue slider tracks."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGridLayout, QLabel, QSlider,
                               QSpinBox)


class RgbColorDialog(QDialog):
    def __init__(self, initial, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LED ring color")
        self.setMinimumWidth(360)
        self._values = []

        layout = QGridLayout(self)
        layout.setColumnStretch(1, 1)
        self.preview = QLabel()
        self.preview.setAccessibleName("Selected LED color")
        self.hex_value = QLabel()
        layout.addWidget(self.preview, 0, 0)
        layout.addWidget(self.hex_value, 0, 1, 1, 2)

        channels = (("Red", "#ff0000"), ("Green", "#00ff00"), ("Blue", "#0000ff"))
        for row, ((name, tint), value) in enumerate(zip(channels, initial.getRgb()[:3]), start=1):
            slider = QSlider(Qt.Horizontal)
            slider.setRange(0, 255)
            slider.setValue(value)
            slider.setAccessibleName(f"{name} slider")
            slider.setStyleSheet(
                "QSlider::groove:horizontal { height: 6px; border-radius: 3px;"
                " background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
                f" stop:0 #111827, stop:1 {tint}); }}"
                "QSlider::handle:horizontal { background: white; border: 1px solid #475569;"
                " width: 14px; margin: -5px 0; border-radius: 7px; }"
                "QSlider::handle:horizontal:focus { border: 2px solid #2563eb; }"
            )
            number = QSpinBox()
            number.setRange(0, 255)
            number.setValue(value)
            number.setAccessibleName(f"{name} value")
            number.setKeyboardTracking(False)
            self._values.append(number)
            slider.valueChanged.connect(number.setValue)
            number.valueChanged.connect(slider.setValue)
            number.valueChanged.connect(self._update_preview)

            label = QLabel(name)
            label.setBuddy(number)
            layout.addWidget(label, row, 0)
            layout.addWidget(slider, row, 1)
            layout.addWidget(number, row, 2)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons, len(channels) + 1, 0, 1, 3)
        self._update_preview()

    def selected_color(self):
        return QColor(*(number.value() for number in self._values))

    def _update_preview(self):
        color = self.selected_color()
        swatch = QPixmap(48, 24)
        swatch.fill(color)
        self.preview.setPixmap(swatch)
        self.hex_value.setText(color.name().upper())
