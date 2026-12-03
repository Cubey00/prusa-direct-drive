"""Sensor holder X: where along the door the head lines up with the holder ([dock] pickup X).

The holder can be moved along the front of the frame; then only the X of the pickup changes (Y and
Z stay where the magnet clicks). Saved in machine_settings.toml, used by the next "Pick up sensor
head" (the calibrator reads [dock] again for every pickup).
"""
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QMessageBox, QVBoxLayout

import machine_settings


def x_range(settings):
    """The pickup X may lie in the travel and in [dock] keepout_x (the X range in front of the
    holder where the app never homes Y)."""
    tx0, tx1 = settings.printer.travel_x
    k0, k1 = settings.dock.keepout_x
    return max(tx0, k0), min(tx1, k1)


def save_pickup_x(x, path=None):
    """Write [dock] pickup X (Y and Z kept). Raises machine_settings.SettingsError when invalid."""
    s = machine_settings.load(path) if path else machine_settings.load()
    _, y, z = s.dock.pickup
    return machine_settings.save_values("dock", {"pickup": [round(float(x), 2), y, z]}, path=path)


class DockXDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Sensor holder position")
        self.saved = None
        lo, hi = x_range(settings)
        x, y, z = settings.dock.pickup
        note = QLabel(
            "Head X where the sensor sits in its holder (the middle of the holder). The pickup drives "
            f"along the door to this X and then forward to Y {y:g}. Change it when the holder was "
            f"moved along the front of the printer. Allowed: X {lo:g} to {hi:g} mm (the range in front "
            "of the holder in [dock] keepout_x; for a holder further right, widen keepout_x in "
            "machine_settings.toml).")
        note.setWordWrap(True)
        self.x = QDoubleSpinBox()
        self.x.setRange(lo, hi)
        self.x.setDecimals(1)
        self.x.setSingleStep(0.5)
        self.x.setSuffix(" mm")
        self.x.setValue(x)
        form = QFormLayout()
        form.addRow("Holder centre X", self.x)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def save(self):
        try:
            self.saved = save_pickup_x(self.x.value())
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Sensor holder position", f"Not saved: {e}")
            return
        self.accept()
