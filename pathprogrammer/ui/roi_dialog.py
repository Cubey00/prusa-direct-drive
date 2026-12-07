"""Sensor circle: where the round sensor window lies in the camera image ([camera] roi_centre /
roi_radius in machine_settings.toml).

While the dialog is open the live preview shows the whole image with the circle drawn on it and
follows every change, so the circle can be laid over the window; Save writes it to the TOML (checked
first), Cancel puts the old circle back.
"""
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout)

import machine_settings

from ..roi_stats import DEFAULT_CENTRE, DEFAULT_RADIUS, Roi


def save_roi(roi, path=None):
    """Write [camera] roi_centre / roi_radius. Raises machine_settings.SettingsError when invalid."""
    return machine_settings.save_values(
        "camera", {"roi_centre": [round(float(v), 3) for v in roi.centre],
                   "roi_radius": round(float(roi.radius), 3)}, path=path)


class RoiDialog(QDialog):
    def __init__(self, panel, parent=None, path=None):
        super().__init__(parent)
        self.setWindowTitle("Sensor circle")
        self.panel, self.path = panel, path
        self.old = panel.roi
        self.saved = None
        note = QLabel(
            "Lay the cyan circle over the round sensor window in the live image. Only the inside of the "
            "circle is shown with 'Sensor circle only' and the dynamic range is measured inside it. "
            "Centre as % of the image's width / height, radius as % of its height (the short side).")
        note.setWordWrap(True)
        self.cx, self.cy, self.r = (self._spin(0, 100), self._spin(0, 100), self._spin(5, 100))
        self.cx.setValue(100 * self.old.centre[0])
        self.cy.setValue(100 * self.old.centre[1])
        self.r.setValue(100 * self.old.radius)
        for w in (self.cx, self.cy, self.r):
            w.valueChanged.connect(self._apply)
        reset = QPushButton("Centre of the image")
        reset.clicked.connect(self._reset)
        form = QFormLayout()
        form.addRow("Centre X", self.cx)
        form.addRow("Centre Y", self.cy)
        form.addRow("Radius", self.r)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addLayout(form)
        lay.addWidget(reset)
        lay.addWidget(buttons)
        panel.set_roi_editing(True)

    @staticmethod
    def _spin(lo, hi):
        w = QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setDecimals(1)
        w.setSingleStep(0.5)
        w.setSuffix(" %")
        w.setKeyboardTracking(False)
        return w

    def roi(self):
        return Roi((self.cx.value() / 100, self.cy.value() / 100), self.r.value() / 100)

    def _apply(self, *_):
        self.panel.set_roi(self.roi())

    def _reset(self):
        self.cx.setValue(100 * DEFAULT_CENTRE[0])
        self.cy.setValue(100 * DEFAULT_CENTRE[1])
        self.r.setValue(100 * DEFAULT_RADIUS)

    def save(self):
        try:
            self.saved = save_roi(self.roi(), self.path)
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Sensor circle not saved", str(e))
            return
        self.panel.set_roi(self.roi())
        self.accept()

    def done(self, result):
        if result != QDialog.Accepted:
            self.panel.set_roi(self.old)
        self.panel.set_roi_editing(False)
        super().done(result)
