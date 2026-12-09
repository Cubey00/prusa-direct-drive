"""Operator-entered optical setup records; these dialogs never move hardware."""
from dataclasses import replace
import getpass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QFrame, QGridLayout, QGroupBox, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QScrollArea, QStyle, QVBoxLayout, QWidget)

from focusfield.calibration import WDReference, XYClearance, validate_reference
from focusfield.setup import ScoutRecipe, suggest_scout


METHODS = ("Caliper depth gauge", "Gauge blocks", "Feeler gauge stack", "Steel ruler")
LENS_PLANES = ("Front face of the lens barrel", "Front face of the lens holder")
DEFAULT_UNCERTAINTY_MM = 0.05  # a caliper depth rod read with care


def _previous_record(fixture):
    """The last saved WD reference, to offer its descriptions again. Any problem: none."""
    try:
        return validate_reference(fixture)
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _operator_default(previous):
    if previous.get("operator"):
        return previous["operator"]
    try:
        return getpass.getuser()
    except Exception:
        return ""


def _hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: palette(placeholder-text); font-size: 11px;")
    return label


SCREEN_FRACTION = 0.9      # a dialog never gets taller than this part of the screen


def scrolling_dialog(dialog, body, buttons):
    """Lay out `dialog` as `body` in a scroll area with `buttons` fixed below it. On a laptop screen
    the long dialogs were taller than the screen and their Save button could not be reached.
    Returns fit(): sizes the dialog to its content, at most SCREEN_FRACTION of the screen high."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(body)
    outer = QVBoxLayout(dialog)
    outer.addWidget(scroll, 1)
    outer.addWidget(buttons)

    def fit():
        screen = dialog.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        bar = dialog.style().pixelMetric(QStyle.PM_ScrollBarExtent)
        width = min(max(body.sizeHint().width() + bar + 24, dialog.width()), int(avail.width() * SCREEN_FRACTION))
        inner = width - bar - 24
        body_h = body.heightForWidth(inner) if body.hasHeightForWidth() else body.sizeHint().height()
        margins = outer.contentsMargins()
        want = body_h + buttons.sizeHint().height() + outer.spacing() + margins.top() + margins.bottom() + 4
        dialog.resize(width, min(want, int(avail.height() * SCREEN_FRACTION)))
        top = avail.top() + max(0, (avail.height() - dialog.height()) // 2)
        dialog.move(avail.left() + max(0, (avail.width() - dialog.width()) // 2), top)
    return fit


def _choice(options, current):
    box = QComboBox()
    box.setEditable(True)
    box.addItems(options)
    box.setCurrentText(current)
    return box


class WDReferenceDialog(QDialog):
    """Two hand-measured (printer Z, working distance) pairs plus what they were measured with.

    Identity fields fill themselves (fixture, camera serial from the last frame, operator, the
    previous record's descriptions); the live check below the measurements says what is still
    wrong before Save is allowed. `read_z` (optional) returns the printer's current Z; it only
    reads, it never moves anything."""

    def __init__(self, parent, fixture, *, camera_serial=None, read_z=None, z_max=None, profile_draft=False):
        super().__init__(parent)
        self.fixture = fixture
        self.read_z = read_z
        self.z_max = z_max                # printer.z_max: the safe range must stay below it
        self.record = None
        self.safe_range = None            # (min, max) entered here; saved together with the record
        previous = _previous_record(fixture)
        if camera_serial and str(camera_serial) != fixture.camera_serial:
            previous = {}
        self.previous = previous
        self.setWindowTitle("Record measured working distance (no motion)")
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        intro = QLabel(
            "Tells the software how printer Z relates to the real distance between the camera lens and "
            "the chart (the working distance, WD). Move the bed by hand or with the printer's own menu to two "
            "positions about 1–5 mm apart, and at each one note the printer's Z and measure the WD with a "
            "caliper or gauge. The second position checks that raising Z by 1 mm raises the WD by 1 mm. "
            "This window never moves the printer.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # --- identity: filled in for you -------------------------------------------------
        who = QGroupBox("Camera and fixture (filled in for you)")
        form = QFormLayout(who)
        fixture_id = "" if fixture.fixture_id == "unconfigured" else fixture.fixture_id
        self.fixture_id = QLineEdit(fixture_id or previous.get("fixture_id", ""))
        self.fixture_id.setPlaceholderText("e.g. coreone-ids-mount")
        form.addRow("Fixture name", self.fixture_id)
        form.addRow("", _hint("Any name for this camera mount. Later scans and calibrations check that they "
                              "belong to the same fixture."))
        serial = str(camera_serial or fixture.camera_serial or "").strip()
        self.camera_serial = QLineEdit(serial)
        if serial:
            self.camera_serial.setReadOnly(bool(camera_serial))
            serial_hint = ("Read from the camera (last frame or loaded lens calibration)." if camera_serial
                           else "From the saved settings. Edit it if the mounted camera changed.")
        else:
            self.camera_serial.setPlaceholderText("unknown: press Check chart once, then reopen this window")
            serial_hint = ("Not known yet. Press Check chart once so the camera reports its serial, or type the "
                           "serial printed on the camera.")
        form.addRow("Camera serial", self.camera_serial)
        form.addRow("", _hint(serial_hint))
        self.operator = QLineEdit(_operator_default(previous))
        form.addRow("Measured by", self.operator)
        layout.addWidget(who)

        # --- how it was measured ---------------------------------------------------------
        how = QGroupBox("How you measured")
        form = QFormLayout(how)
        self.lens_plane = _choice(LENS_PLANES, previous.get("lens_reference_plane", LENS_PLANES[0]))
        form.addRow("Measured from", self.lens_plane)
        form.addRow("", _hint("The point on the camera the caliper touched. The working distance is from "
                              "here to the printed chart surface. Keep this the same every time (the optical "
                              "distance check compares it word for word)."))
        self.method = _choice(METHODS, previous.get("method", METHODS[0]))
        form.addRow("Measured with", self.method)
        self.uncertainty = QDoubleSpinBox()
        self.uncertainty.setRange(0.001, 5)
        self.uncertainty.setDecimals(3)
        self.uncertainty.setSingleStep(0.01)
        self.uncertainty.setSuffix(" mm")
        self.uncertainty.setValue(fixture.wd_uncertainty_mm if fixture.wd_uncertainty_mm > 0
                                  else previous.get("uncertainty_mm", DEFAULT_UNCERTAINTY_MM))
        form.addRow("Accuracy (±)", self.uncertainty)
        form.addRow("", _hint("How far off one reading can be. About 0.05 mm for a caliper, 0.5 mm for a ruler."))
        self.notes = QLineEdit(previous.get("patterned_surface_notes", ""))
        self.notes.setPlaceholderText("optional, e.g. chart on 2 mm glass, printed side up")
        form.addRow("Chart notes", self.notes)
        layout.addWidget(how)

        # --- safe Z range ------------------------------------------------------------------
        limits = QGroupBox("Safe Z range")
        grid = QGridLayout(limits)
        self.safe_min, self.safe_max = self._mm_box(fixture.safe_z_min_mm), self._mm_box(fixture.safe_z_max_mm)
        for row, (name, box) in enumerate((("Closest (min Z)", self.safe_min),
                                           ("Farthest (max Z)", self.safe_max))):
            grid.addWidget(QLabel(name), row, 0)
            grid.addWidget(box, row, 1)
            read = QPushButton("Read from printer")
            read.setAutoDefault(False)
            read.setToolTip("Asks the printer for its current Z over USB. Does not move it.")
            read.setEnabled(read_z is not None)
            read.clicked.connect(lambda _=False, b=box: self._read_printer_z(b))
            grid.addWidget(read, row, 2)
        top = f" (at most {z_max:g} mm, the printer's lowest bed position)" if z_max else ""
        grid.addWidget(_hint(
            "The printer Z values between which the bed with the chart may stand without the lens or housing "
            "touching it. A smaller Z brings the bed closer. Raise the bed with the printer's menu until the "
            "lens almost touches the chart, and take that Z plus a margin (e.g. 2 mm) as the closest; the "
            f"farthest is the largest Z you want to use{top}. The range is recorded with both measurements."),
            2, 0, 1, 3)
        layout.addWidget(limits)

        # --- the two measurements ----------------------------------------------------------
        pairs = QGroupBox("Measurements")
        grid = QGridLayout(pairs)
        grid.addWidget(QLabel("Printer Z"), 0, 1)
        grid.addWidget(QLabel("Measured WD"), 0, 3)
        start_z = fixture.reference_z_mm or fixture.safe_z_min_mm
        # A new reference needs two independent measurements. Only prefill a validated record.
        pairs_to_show = (
            ("Position 1", previous.get("reference_z_mm", start_z), previous.get("reference_wd_mm", 0)),
            ("Position 2 (check)", previous.get("check_z_mm", min(start_z + 1, fixture.safe_z_max_mm)),
             previous.get("check_wd_mm", 0)),
        )
        self.z, self.wd = [], []
        for row, (name, z, wd) in enumerate(pairs_to_show, start=1):
            grid.addWidget(QLabel(name), row, 0)
            z_box, wd_box = self._mm_box(z), self._mm_box(wd)
            wd_box.setSpecialValueText("measure")
            grid.addWidget(z_box, row, 1)
            read = QPushButton("Read from printer")
            read.setAutoDefault(False)
            read.setToolTip("Asks the printer for its current Z over USB. Does not move it.")
            read.setEnabled(read_z is not None)
            read.clicked.connect(lambda _=False, box=z_box: self._read_printer_z(box))
            grid.addWidget(read, row, 2)
            grid.addWidget(wd_box, row, 3)
            self.z.append(z_box)
            self.wd.append(wd_box)
        grid.addWidget(_hint("Both Z values must lie in the safe Z range above. "
                             "Printer Z: the Z on the printer's display. Measured WD: lens to chart, "
                             "measured by you; it cannot be taken from the camera image."), 3, 0, 1, 4)
        self.verdict = QLabel()
        self.verdict.setWordWrap(True)
        grid.addWidget(self.verdict, 4, 0, 1, 4)
        layout.addWidget(pairs)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.Save)
        if profile_draft:
            self.save_button.setText("Apply to setup")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        self._fit = scrolling_dialog(self, body, buttons)

        for box in (*self.z, *self.wd, self.uncertainty, self.safe_min, self.safe_max):
            box.valueChanged.connect(self.update_check)
        for edit in (self.fixture_id, self.camera_serial, self.operator):
            edit.textChanged.connect(self.update_check)
        for combo in (self.lens_plane, self.method):
            combo.currentTextChanged.connect(self.update_check)
        self.update_check()

    def showEvent(self, event):
        if not getattr(self, "_fitted", False):     # once, on the screen it opens on
            self._fitted = True
            self._fit()
        super().showEvent(event)

    @staticmethod
    def _mm_box(value):
        box = QDoubleSpinBox()
        box.setRange(0, 1000)
        box.setDecimals(3)
        box.setSingleStep(0.1)
        box.setSuffix(" mm")
        box.setValue(value)
        return box

    def _read_printer_z(self, box):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            box.setValue(float(self.read_z()))
        except Exception as exc:
            QMessageBox.warning(self, "Printer Z", f"Could not read the printer's Z: {exc}")
        finally:
            QApplication.restoreOverrideCursor()

    def values(self):
        return dict(fixture_id=self.fixture_id.text().strip(), camera_serial=self.camera_serial.text().strip(),
                    reference_z_mm=self.z[0].value(), reference_wd_mm=self.wd[0].value(),
                    check_z_mm=self.z[1].value(), check_wd_mm=self.wd[1].value(),
                    uncertainty_mm=self.uncertainty.value(),
                    lens_reference_plane=self.lens_plane.currentText().strip(),
                    patterned_surface_notes=self.notes.text().strip(),
                    method=self.method.currentText().strip(), operator=self.operator.text().strip())

    def problems(self):
        """What still blocks saving, in words; [] when the record can be saved."""
        v, f = self.values(), self.fixture
        missing = [label for key, label in (("fixture_id", "a fixture name"), ("camera_serial", "the camera serial"),
                                            ("operator", "who measured"), ("lens_reference_plane", "where you measured from"),
                                            ("method", "what you measured with")) if not v[key]]
        issues = ["Fill in " + ", ".join(missing) + "."] if missing else []
        lo, hi = self.safe_min.value(), self.safe_max.value()
        if hi <= lo:
            issues.append("Set the safe Z range: the farthest Z must be larger than the closest.")
        elif self.z_max is not None and hi > self.z_max:
            issues.append(f"The farthest Z may be at most {self.z_max:g} mm (the printer's lowest bed position).")
        else:
            outside = [z for z in (v["reference_z_mm"], v["check_z_mm"]) if not lo <= z <= hi]
            if outside:
                issues.append(f"Z {outside[0]:g} mm is outside the safe Z range {lo:g}–{hi:g} mm.")
        if min(v["reference_wd_mm"], v["check_wd_mm"]) <= 0:
            issues.append("Enter both measured working distances.")
        elif hi > lo:
            # Same rule as machine_settings: the safe Z (mechanical) and minimum_wd_mm (optical) are
            # separate limits, motion starts at the higher one; only a range where even the farthest Z
            # stays below the minimum WD is refused.
            far_wd = v["reference_wd_mm"] + hi - v["reference_z_mm"] - v["uncertainty_mm"]
            if far_wd < f.minimum_wd_mm:
                issues.append(f"Even at the farthest Z ({hi:g} mm) the WD would be only {far_wd:.2f} mm (minus the "
                              f"accuracy), less than the minimum {f.minimum_wd_mm:g} mm ([focusfield] "
                              "minimum_wd_mm): raise the farthest Z.")
        return issues

    def slope_text(self):
        v = self.values()
        dz, dwd = v["check_z_mm"] - v["reference_z_mm"], v["check_wd_mm"] - v["reference_wd_mm"]
        tolerance = 2 * v["uncertainty_mm"]
        if min(v["reference_wd_mm"], v["check_wd_mm"]) <= 0:
            return False, "Then the check compares the change in Z with the change in WD."
        if abs(dz) < 0.05:
            return False, "Move to a second Z at least 0.05 mm (better 1–5 mm) from position 1."
        expected = v["reference_wd_mm"] + dz
        text = (f"Z changed {dz:+.3f} mm and the WD {dwd:+.3f} mm; expected WD at position 2 "
                f"≈ {expected:.3f} mm (± {tolerance:.3f}).")
        if dz * dwd <= 0:
            return False, text + " The WD went the wrong way: check the readings or the Z direction."
        if abs(dz - dwd) > tolerance:
            return False, text + " Too far apart for the stated accuracy: re-measure, or raise the accuracy value."
        return True, text + " ✓ Consistent."

    def update_check(self, *_):
        issues = self.problems()
        consistent, text = self.slope_text()
        lines = issues + [text]
        ok = consistent and not issues
        self.verdict.setText("\n".join(lines))
        self.verdict.setStyleSheet(f"color: {'#2e7d32' if ok else '#c62828'};")
        self.save_button.setEnabled(ok)

    def save(self):
        try:
            values = self.values()
            if self.previous and all(self.previous[key] == value for key, value in values.items()):
                self.record = WDReference(**self.previous)
            else:
                self.record = WDReference.measured(**values)
        except ValueError as exc:
            QMessageBox.warning(self, "WD reference", str(exc))
            return
        self.safe_range = (self.safe_min.value(), self.safe_max.value())
        self.accept()


def measured_wd_dialog(parent, fixture, *, camera_serial=None, read_z=None, z_max=None, profile_draft=False):
    """(record, (safe_z_min_mm, safe_z_max_mm)) or (None, None) when cancelled."""
    dialog = WDReferenceDialog(parent, fixture, camera_serial=camera_serial, read_z=read_z, z_max=z_max,
                               profile_draft=profile_draft)
    dialog.exec()
    return dialog.record, dialog.safe_range


def xy_mapping_dialog(parent, fixture, nominal_wd_mm, previous=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Measure optical XY mapping")
    body = QWidget()
    form = QFormLayout(body)
    form.setContentsMargins(0, 0, 0, 0)
    notice = QLabel(f"Center the checkerboard at {nominal_wd_mm:g} mm working distance with focus locked. "
                    "The printer will sample both sides of the starting X and Y at 1 mm/s, holding Z fixed. "
                    "Enter a measured clearance rectangle in machine coordinates.")
    notice.setWordWrap(True)
    form.addRow(notice)
    clearance = previous.clearance() if previous else None
    limits = {}
    for axis in "xyz":
        key = f"safe_{axis}_mm"
        initial = getattr(clearance, key) if clearance else (
            (fixture.safe_z_min_mm, fixture.safe_z_max_mm) if axis == "z" else ("", ""))
        widgets = []
        for label, value in zip(("minimum", "maximum"), initial):
            widget = QLineEdit(str(value))
            form.addRow(f"Safe {axis.upper()} {label} (mm)", widget)
            widgets.append(widget)
        limits[key] = widgets
    dimensions = {}
    for key, label in (("housing_radius_mm", "Housing radius"), ("housing_below_nozzle_mm", "Housing below nozzle"),
                       ("target_height_mm", "Target height"), ("clearance_margin_mm", "Clearance margin")):
        widget = QLineEdit(str(getattr(clearance, key)) if clearance else "")
        dimensions[key] = widget
        form.addRow(f"{label} (mm)", widget)
    operator = QLineEdit(previous.operator if previous else "")
    form.addRow("Operator", operator)
    step = QDoubleSpinBox()
    step.setRange(.25, 1.)
    step.setDecimals(3)
    step.setValue(1.)              # 1 mm: a larger trusted image area for the 12 px limit
    form.addRow("Test displacement per axis (mm)", step)
    checked = QCheckBox("I verified clearance across the full XY envelope and Z interval")
    form.addRow(checked)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    approve = buttons.button(QDialogButtonBox.Ok)
    approve.setText("Approve fixed-Z XY moves")
    approve.setAutoDefault(False)
    approve.setEnabled(False)
    buttons.button(QDialogButtonBox.Cancel).setDefault(True)
    checked.toggled.connect(approve.setEnabled)
    fit = scrolling_dialog(dialog, body, buttons)
    result = []

    def accept():
        try:
            bounds = {key: tuple(float(widget.text()) for widget in pair) for key, pair in limits.items()}
            sizes = {key: float(widget.text()) for key, widget in dimensions.items()}
            envelope = XYClearance(**bounds, **sizes, clearance_verified=checked.isChecked()).validate()
            if not operator.text().strip():
                raise ValueError("Enter the operator's name")
        except ValueError as exc:
            QMessageBox.warning(dialog, "XY calibration", str(exc))
            return
        result.append((envelope, operator.text().strip(), step.value()))
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    fit()
    dialog.exec()
    return result[0] if result else None


def scout_recipe_dialog(parent, fixture, nominal_wd_mm, *, physical, checked_bounds=None):
    suggested = suggest_scout(fixture, nominal_wd_mm)
    dialog = QDialog(parent)
    dialog.setWindowTitle("Review focus scout")
    form = QFormLayout(dialog)
    notice = QLabel(f"Requested working distance {nominal_wd_mm:g} mm. "
                    "The scout proposes a fine scan for separate review.")
    notice.setWordWrap(True)
    form.addRow(notice)
    defaults = dict(z_start_mm=suggested.z_start_mm, z_end_mm=suggested.z_end_mm,
                    step_mm=suggested.step_mm, fine_step_mm=suggested.fine_step_mm)
    fields = {}
    for key, value in defaults.items():
        widget = QDoubleSpinBox()
        widget.setRange(0.001, 1000)
        widget.setDecimals(3)
        widget.setValue(value)
        fields[key] = widget
        form.addRow(key.replace("_", " ").capitalize(), widget)
    widen = QCheckBox("Allow one extension to the full verified interval")
    form.addRow(widen)
    motion = QLabel()
    motion.setWordWrap(True)
    form.addRow(motion)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    approve = buttons.button(QDialogButtonBox.Ok)
    approve.setText("Approve supervised scout" if physical else "Run simulated scout")
    approve.setAutoDefault(False)
    buttons.button(QDialogButtonBox.Cancel).setDefault(True)
    form.addRow(buttons)
    result = []

    def scout_plan():
        plan = ScoutRecipe(**{k: w.value() for k, w in fields.items()},
                           allow_widen=widen.isChecked()).validate(fixture)
        low, high = fixture.usable_z() if plan.allow_widen else (plan.z_start_mm, plan.z_end_mm)
        if checked_bounds and not checked_bounds[0] - 1e-8 <= low <= high <= checked_bounds[1] + 1e-8:
            raise ValueError(f"Z {low:g}–{high:g} mm extends outside the completed motion check "
                             f"(Z {checked_bounds[0]:g}–{checked_bounds[1]:g} mm). "
                             "Narrow the scout or repeat the motion check over a wider sweep.")
        return plan

    def update_motion(*_):
        try:
            recipe = scout_plan()
            initial = recipe.positions(recipe.z_start_mm, recipe.z_end_mm)
            text = f"Z {initial[0]:g}–{initial[-1]:g} mm · {len(initial)} positions"
            if recipe.allow_widen:
                extra = recipe.positions(*fixture.usable_z())
                text += f" · Up to {len(set(initial + extra))} positions over Z {extra[0]:g}–{extra[-1]:g} mm"
            motion.setText(text)
            approve.setEnabled(True)
        except ValueError as exc:
            motion.setText(str(exc))
            approve.setEnabled(False)

    def accept():
        try:
            result.append(scout_plan())
            dialog.accept()
        except ValueError as exc:
            QMessageBox.warning(dialog, "Scout limits", str(exc))
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    widen.toggled.connect(update_motion)
    for widget in fields.values():
        widget.valueChanged.connect(update_motion)
    update_motion()
    dialog.exec()
    return result[0] if result else None


FIXTURE_CONFIRM_WORD = "VERIFIED"
FIXTURE_FLAGS = (
    ("measured", "Fixture measured",
     "The safe Z range above is measured on this printer with this camera mount, not guessed."),
    ("motion_safety_verified", "Mechanical clearance verified",
     "Over the whole safe Z range the camera, its housing and the nozzle clear the bed, the chart "
     "and the clips holding it."),
    ("camera_pipeline_verified", "Camera pipeline verified",
     "The camera and its pixel format give correct, unclipped images in this app."),
    ("frame_timing_verified", "Frame timing verified",
     "A photo is only exposed after the bed has stopped moving."),
    ("enabled", "Allow motion on this tab",
     "Turns printer motion on for the Focus-Field tab. Saving a new WD reference turns it off again."),
)


class FixtureSettingsDialog(QDialog):
    """The [focusfield] safe Z range, firmware name and verified flags, saved to
    machine_settings.toml. These are the operator's own statements about the physical
    setup, so Save asks for a check box and the word VERIFIED typed out, like the sensor
    offset. The tick boxes on the tab only count for one session; these stay."""

    def __init__(self, parent, fixture, printer_z_max, save=None, *, profile_draft=False):
        super().__init__(parent)
        from machine_settings import save_values
        self.fixture, self.saved = fixture, None
        self._save = save or (lambda values: save_values("focusfield", values))
        self.setWindowTitle("Focus-Field fixture settings")
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        storage = ("Apply to the current setup, then use Save sensor profile to keep these settings. "
                   if profile_draft else "Saved in [focusfield] of machine_settings.toml. ")
        intro = QLabel(storage + "Tick an item only after checking it on the printer yourself. "
                       "The tick boxes on the tab are separate and only count for this session.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        limits = QGroupBox("Safe Z range and firmware")
        form = QFormLayout(limits)
        self.safe_min, self.safe_max = QDoubleSpinBox(), QDoubleSpinBox()
        for box, value in ((self.safe_min, fixture.safe_z_min_mm), (self.safe_max, fixture.safe_z_max_mm)):
            box.setRange(0, printer_z_max)
            box.setDecimals(3)
            box.setSingleStep(0.5)
            box.setSuffix(" mm")
            box.setValue(value)
        form.addRow("Closest safe Z", self.safe_min)
        form.addRow("", _hint("The lowest printer Z at which nothing touches the sensor, housing, or nozzle."))
        form.addRow("Farthest safe Z", self.safe_max)
        self.minimum_wd = QDoubleSpinBox()
        self.minimum_wd.setDecimals(3)
        self.minimum_wd.setRange(0.001, max(500, fixture.minimum_wd_mm))
        self.minimum_wd.setSuffix(" mm")
        self.minimum_wd.setValue(fixture.minimum_wd_mm)
        form.addRow("Minimum working distance", self.minimum_wd)
        form.addRow("", _hint("Minimum lens-to-chart clearance. Motion respects both this and the safe Z range."))
        self.firmware = QLineEdit(fixture.firmware_id)
        self.firmware.setPlaceholderText("e.g. 6.10.100")
        form.addRow("Firmware", self.firmware)
        form.addRow("", _hint("Any name for the firmware on the printer. Records note it, so a firmware change "
                              "is visible later."))
        layout.addWidget(limits)

        flags = QGroupBox("Verified on the printer")
        flag_layout = QVBoxLayout(flags)
        self.flags = {}
        for key, label, hint in FIXTURE_FLAGS:
            box = QCheckBox(label)
            box.setChecked(bool(getattr(fixture, key)))
            self.flags[key] = box
            flag_layout.addWidget(box)
            flag_layout.addWidget(_hint(hint))
        layout.addWidget(flags)

        self.verdict = QLabel()
        self.verdict.setWordWrap(True)
        layout.addWidget(self.verdict)
        self.sure = QCheckBox("I checked every ticked item on the printer myself")
        layout.addWidget(self.sure)
        self.word = QLineEdit()
        self.word.setPlaceholderText(f"type {FIXTURE_CONFIRM_WORD}")
        layout.addWidget(self.word)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.Save)
        if profile_draft:
            self.save_button.setText("Apply to setup")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        self._fit = scrolling_dialog(self, body, buttons)
        for box in (self.safe_min, self.safe_max, self.minimum_wd):
            box.valueChanged.connect(self.update_check)
        for widget in (*self.flags.values(), self.sure):
            widget.toggled.connect(self.update_check)
        for edit in (self.firmware, self.word):
            edit.textChanged.connect(self.update_check)
        self.update_check()

    def showEvent(self, event):
        if not getattr(self, "_fitted", False):
            self._fitted = True
            self._fit()
        super().showEvent(event)

    def values(self):
        values = dict(safe_z_min_mm=round(self.safe_min.value(), 3), safe_z_max_mm=round(self.safe_max.value(), 3),
                      firmware_id=self.firmware.text().strip())
        if self.minimum_wd.value() != self.fixture.minimum_wd_mm:
            values["minimum_wd_mm"] = self.minimum_wd.value()
        values.update({key: box.isChecked() for key, box in self.flags.items()})
        return values

    def problems(self):
        v = self.values()
        issues = []
        if v["safe_z_min_mm"] >= v["safe_z_max_mm"]:
            issues.append("The closest safe Z must be below the farthest safe Z.")
        elif not v["safe_z_min_mm"] <= self.fixture.reference_z_mm <= v["safe_z_max_mm"]:
            issues.append(f"The WD reference was measured at Z {self.fixture.reference_z_mm:g} mm; the safe Z "
                          "range must include it (record a new WD reference inside the range otherwise).")
        if v["enabled"]:
            missing = replace(self.fixture, **v).missing_for_enable()
            if missing:
                issues.append("Allow motion still needs: " + "; ".join(missing) + ".")
        return issues

    def update_check(self, *_):
        issues = self.problems()
        self.verdict.setText("\n".join(issues))
        self.verdict.setStyleSheet("color: #c62828;")
        confirmed = self.sure.isChecked() and self.word.text().strip().upper() == FIXTURE_CONFIRM_WORD
        self.save_button.setEnabled(confirmed and not issues)

    def save(self):
        try:
            self.saved = self._save(self.values())
        except Exception as exc:
            QMessageBox.warning(self, "Fixture settings", f"Not saved: {exc}")
            return
        self.accept()


def fixture_settings_dialog(parent, fixture, printer_z_max, *, save=None, profile_draft=False):
    dialog = FixtureSettingsDialog(parent, fixture, printer_z_max, save=save, profile_draft=profile_draft)
    dialog.exec()
    return dialog.saved
