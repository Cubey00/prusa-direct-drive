"""Balance settings: how "Balance LED ring" fills the camera inside the sensor circle
([lighting] in machine_settings.toml).

Save checks and writes the values (machine_settings.save_values: nothing is written when they are
invalid) and the photo panel uses them at once. Every Measure run copies [lighting] into its
run_manifest.json, so the values a dataset was balanced with stay known.
"""
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout)

import machine_settings

from .style import add_input_help_row


def lighting_values(target_level, band, high_percentile, clip_pct, exposure_min_ms, exposure_max_ms):
    """The [lighting] key -> value dict save_values writes (fractions and %, ms)."""
    return {"target_level": round(float(target_level), 4),
            "band": [round(float(band[0]), 4), round(float(band[1]), 4)],
            "high_percentile": round(float(high_percentile), 3),
            "clip_pct": round(float(clip_pct), 3),
            "exposure_min_ms": round(float(exposure_min_ms), 3),
            "exposure_max_ms": round(float(exposure_max_ms), 3)}


def save_lighting(values, path=None):
    """Write [lighting]. Returns the new Settings; raises machine_settings.SettingsError when invalid
    (or when the TOML has no [lighting] section with these keys)."""
    return machine_settings.save_values("lighting", values, path=path)


class BalanceSettingsDialog(QDialog):
    def __init__(self, panel, parent=None, path=None):
        super().__init__(parent)
        self.setWindowTitle("Balance settings")
        self.panel, self.path = panel, path
        self.saved = None
        b = panel.balance
        lo, hi = machine_settings.CAMERA_EXPOSURE_MS
        note = QLabel(
            "How 'Balance LED ring' fills the camera inside the sensor circle. The LED colour balances the "
            "channels, the ring runs at its brightness limit and the exposure time sets the level. Saved in "
            "machine_settings.toml [lighting] (shared with the team through git) and recorded in every "
            "measuring run's run_manifest.json.")
        note.setWordWrap(True)
        self.target = self._spin(5, 100, 1, " %", 100 * b.target_level)
        self.band_low = self._spin(5, 100, 1, " %", 100 * b.band[0])
        self.band_high = self._spin(5, 100, 1, " %", 100 * b.band[1])
        self.percentile = self._spin(50, 100, 2, "", b.high_percentile)
        self.clip = self._spin(0, 10, 2, " %", b.clip_pct)
        self.exp_min = self._spin(lo, hi, 3, " ms", b.exposure_min_ms)
        self.exp_max = self._spin(lo, hi, 3, " ms", b.exposure_max_ms)
        form = QFormLayout()
        add_input_help_row(form, "Target level", self.target,
                           "Where the balance puts the brightest part of each colour channel, as % of the "
                           "camera's full scale. Lower leaves more headroom: a press that brightens the image "
                           "is less likely to saturate.")
        add_input_help_row(form, "Accepted from", self.band_low,
                           "Lowest level of a channel's brightest part that still counts as balanced (% of "
                           "full scale). Must be at or below the target.")
        add_input_help_row(form, "Accepted up to", self.band_high,
                           "Highest level of a channel's brightest part that still counts as balanced (% of "
                           "full scale). Must be at or above the target.")
        add_input_help_row(form, "Brightest percentile", self.percentile,
                           "Which percentile of the pixels inside the sensor circle counts as a channel's "
                           "brightest part. 100 = the single brightest pixel (sensitive to hot pixels and "
                           "specular glints); 99.5 ignores the brightest 0.5 %. Also used by the dynamic "
                           "range line.")
        add_input_help_row(form, "Clip tolerance", self.clip,
                           "Share of the circle's pixels allowed at full scale (saturated) before a channel "
                           "counts as clipped and is turned down. 0 = no saturated pixel at all.")
        add_input_help_row(form, "Shortest exposure", self.exp_min,
                           "The balance never sets a shorter exposure; when even this is too bright, the LED "
                           "brightness comes down instead. Raise it if short exposures show frame-to-frame "
                           f"flicker from the NeoPixels (camera panel: {lo:g}-{hi:g} ms).")
        add_input_help_row(form, "Longest exposure", self.exp_max,
                           "The balance never sets a longer exposure; when even this is too dark it says to "
                           "raise the gain. Lower it to limit blur while the gel moves.")
        defaults = QPushButton("Defaults")
        defaults.setToolTip("Put the built-in first choices in the fields (not saved until Save)")
        defaults.clicked.connect(self._defaults)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addLayout(form)
        lay.addWidget(defaults)
        lay.addWidget(buttons)

    @staticmethod
    def _spin(lo, hi, decimals, suffix, value):
        w = QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setDecimals(decimals)
        w.setSuffix(suffix)
        w.setKeyboardTracking(False)
        w.setValue(value)
        return w

    def values(self):
        return lighting_values(self.target.value() / 100, (self.band_low.value() / 100, self.band_high.value() / 100),
                               self.percentile.value(), self.clip.value(), self.exp_min.value(),
                               self.exp_max.value())

    def _defaults(self):
        d = machine_settings.Lighting()
        self.target.setValue(100 * d.target_level)
        self.band_low.setValue(100 * d.band[0])
        self.band_high.setValue(100 * d.band[1])
        self.percentile.setValue(d.high_percentile)
        self.clip.setValue(d.clip_pct)
        self.exp_min.setValue(d.exposure_min_ms)
        self.exp_max.setValue(d.exposure_max_ms)

    def save(self):
        if self.panel.run_locked():
            QMessageBox.warning(self, "Balance settings not saved", "A measuring run is under way.")
            return
        try:
            self.saved = save_lighting(self.values(), self.path)
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Balance settings not saved", str(e))
            return
        self.panel.set_balance_settings(self.saved.lighting)
        self.accept()
