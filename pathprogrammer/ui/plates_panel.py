"""Print plates: import a dataset (or a built-in test set), lay it out on plates and slice them.
The work runs in a QThread (slicing takes a while); the plates are shown from their manifests."""
from datetime import datetime
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import machine_settings

from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGridLayout, QHBoxLayout, QGroupBox, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                               QSpinBox, QToolTip, QWidget)

from slicing import large_object, mnist3d, pipeline
from slicing.plate import dataset_name
from slicing import config as slicing_config
from slicing.config import PROJECT_DIR
from slicing.filaments import Bundle, FilamentError, printer_suffix
from slicing.slicer import SlicerError as _SlicerError, read_profile
from slicing.slicer import SlicerError, open_in_viewer
from slicing.testset import MINI_PARTS, write_mini_testset, write_testset

from .collapsible import CollapsibleBox
from .style import add_input_help_row

TESTSET_DIR = PROJECT_DIR / "testset"
MINI_TESTSET_DIR = PROJECT_DIR / "testset_mini"
PLATES_DIR = PROJECT_DIR / "plates"


def _install_mnist_support(packages, report):
    """Install the missing packages with the interpreter used by this app."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe" and python.with_name("python.exe").is_file():
        python = python.with_name("python.exe")
    problem = ("Could not install MNIST 3D support. See the import log for details. In the app's Python "
               "environment, run python -m pip install datasets manifold3d and reopen the app.")
    report(f"Installing {', '.join(packages)} with {python}…")
    try:
        result = subprocess.run([str(python), "-m", "pip", "install", "--no-input", *packages],
                                capture_output=True, text=True, errors="replace", timeout=300,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        report(str(e))
        return problem
    if result.returncode:
        for output in (result.stdout, result.stderr):
            if output:
                report(output.rstrip())
        return problem
    if mnist3d.missing_import_packages():
        return "MNIST 3D support was installed. Restart the app before importing again."


class PlateWorker(QObject):
    status = Signal(str)
    done = Signal(dict)
    failed = Signal(str)
    setup_failed = Signal(str)

    def __init__(self, dataset, out_dir, make_testset=None, filament=None, mnist_options=None, *, mnist_setup=(),
                 large_options=None):
        """make_testset: None for a user's dataset, else a function that writes the parts into it.
        filament: PrusaSlicer filament preset to slice with (None = the profile's own)."""
        super().__init__()
        # a dataset folder, or a list of single model files
        self.dataset = [Path(f) for f in dataset] if isinstance(dataset, (list, tuple)) else Path(dataset)
        self.out_dir, self.make_testset = Path(out_dir), make_testset
        self.filament = filament
        self.mnist_options = mnist_options
        self.mnist_setup = mnist_setup
        self.large_options = large_options

    def run(self):
        try:
            if self.mnist_setup and (problem := _install_mnist_support(self.mnist_setup, self.status.emit)):
                self.setup_failed.emit(problem)
                return
            if self.make_testset is not None:
                n = len(self.make_testset(self.dataset))
                self.status.emit(f"Wrote {n} test parts to {self.dataset}")
            self.done.emit(pipeline.run(self.dataset, self.out_dir, on_status=self.status.emit,
                                        filament=self.filament, mnist_options=self.mnist_options,
                                        large_options=self.large_options))
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class MnistImportDialog(QDialog):
    def __init__(self, active_diameter, parent=None):
        super().__init__(parent)
        self.active_diameter = active_diameter
        self.setWindowTitle("Import MNIST 3D digit meshes")
        form = QFormLayout(self)
        self.split = QComboBox()
        self.split.addItems(mnist3d.SPLITS)
        self.revision = QLineEdit(mnist3d.REVISION)
        self.revision.setMinimumWidth(self.revision.fontMetrics().horizontalAdvance(mnist3d.REVISION) + 24)
        self.ids = QLineEdit()
        self.ids.setPlaceholderText("All IDs, or a comma-separated list")
        self.limit = QSpinBox()
        self.limit.setRange(0, 100000)
        self.limit.setSpecialValueText("Full split")
        self.mode = QComboBox()
        self.mode.addItem("Small, for centered and random touches", "small")
        self.mode.addItem("Large, for grid scans", "grid")
        self.fraction = QDoubleSpinBox()
        self.fraction.setRange(0.01, 0.99)
        self.fraction.setValue(0.5)
        self.multiple = QDoubleSpinBox()
        self.multiple.setRange(1.01, 10.0)
        self.multiple.setValue(2.0)
        self.height = QDoubleSpinBox()
        self.height.setRange(0.1, slicing_config.MAX_HEIGHT)
        self.height.setValue(3.0)
        self.height.setSuffix(" mm")
        diameter = QLabel(f"{active_diameter:g} mm")
        fields = (
            ("Split", self.split, "Choose an upstream collection. The default printed_test contains 100 digits "
             "that were printed for the original tactile dataset. printed_train contains the other previously "
             "printed digits. train, test and holdout are the upstream mesh splits."),
            ("Dataset revision", self.revision, "A 40-character Hugging Face dataset commit. Keep the supplied "
             "revision for repeat runs, or enter another commit to pin the import to that version."),
            ("Sample IDs", self.ids, "Enter comma-separated upstream IDs, such as 712, 2202 from printed_test. "
             "Keep Sample limit at Full split when selecting IDs."),
            ("Sample limit", self.limit, "Leave Sample IDs blank to use this option. Full split processes every "
             "row. A positive limit processes the first entries in upstream order, including any rejected meshes."),
            ("Print scale", self.mode, "Small plates support centered and random-offset touches on the same "
             "digits. Large plates hold one digit each for grid scanning. Keep the same IDs and printed height "
             "when comparing the two scales."),
            ("Small diameter fraction", self.fraction, "The whole digit fits inside a circle centered on the sample. "
             "Its diameter is the active sensor diameter multiplied by this fraction. The digit also needs to fit "
             "the 15 × 15 mm print footprint at the default plate pitch."),
            ("Grid sample longest side multiple", self.multiple, "The digit's longest XY side is the active "
             "sensor diameter multiplied by this value. The other XY side scales proportionally. The digit "
             "must still fit the printer's usable area."),
            ("Printed height above bed", self.height, "The tallest point of the digit in millimeters above the bed. "
             "Height scales independently of width. Preview the touch plan to check the available indentation."),
            ("Active sensor diameter", diameter, "The width of the circular sensing area. This value comes from "
             "[sensor] active_diameter in machine_settings.toml. Reimport plates after changing it."),
        )
        for label, widget, explanation in fields:
            add_input_help_row(form, label, widget, explanation)
        self.scale_note = QLabel(wordWrap=True)
        form.addRow(self.scale_note)
        self.mode.currentIndexChanged.connect(self._update_scale)
        self.fraction.valueChanged.connect(self._update_scale)
        self.multiple.valueChanged.connect(self._update_scale)
        self._update_scale()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _update_scale(self):
        small = self.mode.currentData() == "small"
        self.fraction.setEnabled(small)
        self.multiple.setEnabled(not small)
        if small:
            diameter = self.active_diameter * self.fraction.value()
            self.scale_note.setText(f"The digit fits inside a {diameter:g} mm diameter circle.")
        else:
            longest = self.active_diameter * self.multiple.value()
            self.scale_note.setText(f"The longest side of the digit is {longest:g} mm in XY.")

    def accept(self):
        try:
            ids = tuple(int(i.strip()) for i in self.ids.text().split(",")) if self.ids.text().strip() else ()
            mode = self.mode.currentData()
            self.options = mnist3d.ImportOptions(
                split=self.split.currentText(), revision=self.revision.text().strip(), ids=ids,
                limit=self.limit.value() or None, mode=mode, active_diameter=self.active_diameter,
                xy_size=self.fraction.value() if mode == "small" else self.multiple.value(),
                height=self.height.value())
        except ValueError as e:
            QMessageBox.warning(self, "MNIST 3D settings", str(e))
            return
        super().accept()


class LargeObjectDialog(QDialog):
    """One large object (e.g. a relief map) alone on a plate for a grid scan: file, size, height."""

    def __init__(self, source, active_diameter, parent=None):
        super().__init__(parent)
        self.source, self.active_diameter, self.options = Path(source), active_diameter, None
        self.setWindowTitle("Import a large object")
        form = QFormLayout(self)
        fx, fy = large_object.max_footprint()
        self.longest = QDoubleSpinBox()
        self.longest.setRange(0.0, max(fx, fy) * 2)
        self.longest.setDecimals(1)
        self.longest.setSuffix(" mm")
        self.longest.setSpecialValueText("As in the file")
        self.height = QDoubleSpinBox()
        self.height.setRange(0.0, slicing_config.MAX_HEIGHT)
        self.height.setDecimals(2)
        self.height.setSuffix(" mm")
        self.height.setSpecialValueText("As in the file")
        self.cap = QDoubleSpinBox()
        self.cap.setRange(0.0, slicing_config.MAX_HEIGHT)
        self.cap.setDecimals(2)
        self.cap.setSuffix(" mm")
        self.cap.setSpecialValueText("No cap")
        self.rotate = QComboBox()
        self.rotate.addItem("As in the file", False)
        self.rotate.addItem("A quarter turn", True)
        fields = (
            ("File", QLabel(self.source.name), "The object, in mm (.stl or .3mf)."),
            ("Longest side", self.longest, "Scale X and Y together so the longest side is this long. "
             f"The object must fit {fx:g} x {fy:g} mm (X x Y) between the cones; up to about "
             f"{fx - 20:g} mm wide every grid point can be touched, wider ones lose the points next to the cones."),
            ("Height", self.height, "Scale Z so the highest point is this far above the bed. Keep a base of "
             "at least 2 mm: near the cones the surface must lie ~1.6 mm above the bed to press into it."),
            ("Cap height at", self.cap, "Flatten everything above this height (after the Height scaling): "
             "tall towers get a flat top. The sensor housing hangs only ~5 mm above the gel, so pressing "
             "into a street next to a much taller tower would put the housing on the tower and that touch "
             "is skipped. Keep the cap at most ~3.3 mm above the lowest street for a 1 mm stroke (Delft: streets 2.4, cap 5.8)."),
            ("Rotation", self.rotate, "Turn it a quarter turn about Z first (portrait <-> landscape)."),
        )
        for label, widget, explanation in fields:
            add_input_help_row(form, label, widget, explanation)
        self.size_note = QLabel(wordWrap=True)
        form.addRow(self.size_note)
        for w in (self.longest, self.height, self.cap):
            w.valueChanged.connect(self._update)
        self.rotate.currentIndexChanged.connect(self._update)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._update()

    def _options(self):
        return large_object.Options(self.source, self.longest.value() or None, self.height.value() or None,
                                    bool(self.rotate.currentData()), self.cap.value() or None, self.active_diameter)

    def _update(self):
        try:
            _, info = large_object.scaled(self._options())
        except (ValueError, OSError) as e:
            self.size_note.setText(f"<span style='color:#b91c1c'>{e}</span>")
            return False
        x, y, z = info["size_mm"]
        self.size_note.setText(f"Printed size {x:.1f} x {y:.1f} x {z:.1f} mm (X x Y x Z)."
                               + (f" Flattened above {info['cap_mm']:g} mm." if info["capped_vertices"] else ""))
        return True

    def accept(self):
        if not self._update():
            QMessageBox.warning(self, "Large object", self.size_note.text().split(">")[1].split("<")[0])
            return
        self.options = self._options()
        super().accept()


class PlatePreview(QWidget):
    """Top view of one plate in bed coordinates: door (front, low Y) at the bottom."""
    BLOCKED = QColor("#e2e2e2")
    PART = QColor("#2d7be5")
    FIDUCIAL = QColor("#d33a2c")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.manifest = None
        self.setMinimumHeight(140)
        self.setMouseTracking(True)

    def set_manifest(self, manifest):
        self.manifest = manifest
        self.update()

    def _frame(self):
        """(scale px/mm, left px, bottom px) fitting the bed in the widget."""
        bw, bh = self.manifest["bed_size"]
        m = 18
        s = min((self.width() - 2 * m) / bw, (self.height() - 2 * m) / bh)
        left = (self.width() - bw * s) / 2
        bottom = (self.height() + bh * s) / 2
        return s, left, bottom

    def _to_px(self, x, y):
        s, left, bottom = self._frame()
        return QPointF(left + x * s, bottom - y * s)

    def _rect(self, x0, y0, x1, y1):
        return QRectF(self._to_px(x0, y1), self._to_px(x1, y0))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("white"))
        if not self.manifest:
            p.setPen(QColor("gray"))
            p.drawText(self.rect(), Qt.AlignCenter, "No plate yet")
            return
        m = self.manifest
        bw, bh = m["bed_size"]
        (ax0, ax1), (ay0, ay1) = m.get("usable_area", [[0, bw], [0, bh]])
        p.setPen(Qt.NoPen)
        p.setBrush(self.BLOCKED)
        p.drawRect(self._rect(0, 0, bw, ay0))
        p.drawRect(self._rect(0, ay1, bw, bh))
        p.drawRect(self._rect(0, ay0, ax0, ay1))
        p.drawRect(self._rect(ax1, ay0, bw, ay1))
        p.setPen(QPen(QColor("#555555"), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(self._rect(0, 0, bw, bh))
        p.setPen(QColor("gray"))
        door = self._to_px(bw / 2, 0)
        p.drawText(QRectF(door.x() - 60, door.y() + 2, 120, 14), Qt.AlignCenter, "door")

        p.setPen(Qt.NoPen)
        p.setBrush(self.PART)
        for part in m["parts"]:
            w, d = part["size"][:2]
            p.drawRect(self._rect(part["x"] - w / 2, part["y"] - d / 2, part["x"] + w / 2, part["y"] + d / 2))
        r = m.get("fiducial_shape", {}).get("base_d", 8) / 2
        s, _, _ = self._frame()
        for f in m["fiducials"]:
            c = self._to_px(f["x"], f["y"])
            p.setPen(Qt.NoPen)
            p.setBrush(self.FIDUCIAL)
            p.drawEllipse(c, r * s, r * s)
            p.setPen(self.FIDUCIAL)
            p.drawText(QRectF(c.x() - 20, c.y() - r * s - 15, 40, 14), Qt.AlignCenter, f["name"])

    def item_at(self, pos):
        """Part id or fiducial name under a widget position, else None."""
        if not self.manifest:
            return None
        s, left, bottom = self._frame()
        x, y = (pos.x() - left) / s, (bottom - pos.y()) / s
        for part in self.manifest["parts"]:
            w, d = part["size"][:2]
            if abs(x - part["x"]) <= max(w / 2, 2) and abs(y - part["y"]) <= max(d / 2, 2):
                return f"{part['id']}  (X{part['x']:g} Y{part['y']:g})"
        for f in self.manifest["fiducials"]:
            if (x - f["x"]) ** 2 + (y - f["y"]) ** 2 <= 16:
                return f"{f['name']}  (X{f['x']:g} Y{f['y']:g})"
        return None

    def mouseMoveEvent(self, e):
        text = self.item_at(e.position())
        if text:
            QToolTip.showText(e.globalPosition().toPoint(), text, self)
        else:
            QToolTip.hideText()


def available_filaments():
    """(preset names for this printer + nozzle, message). Empty list if they can't be read."""
    try:
        suffix = printer_suffix(read_profile(slicing_config.SLICER_PROFILE))
        return Bundle().names(suffix), ""
    except (FilamentError, _SlicerError, OSError) as e:
        return [], str(e)


class PlatesPanel(QGroupBox):
    openPlateRequested = Signal(str)      # plate 3MF to open in the path programmer (on selection)

    def __init__(self, settings=None, parent=None):
        super().__init__("Print plates", parent)
        self.settings = settings or QSettings("TUDelft", "pathprogrammer")
        self.thread = self.worker = None
        self.result = None

        self.dataset_btn = QPushButton("Dataset...")
        self.dataset_btn.setToolTip("A folder of .3mf and .stl parts, or single part files: lay them out on "
                                    "plates and slice them")
        dataset_menu = QMenu(self.dataset_btn)
        self.folder_action = dataset_menu.addAction("Whole folder...", self.import_dataset_dialog)
        self.files_action = dataset_menu.addAction("Single files...", self.import_files_dialog)
        self.dataset_btn.setMenu(dataset_menu)
        self.mnist_btn = QPushButton("MNIST 3D…")
        self.large_btn = QPushButton("Large object…")
        self.large_btn.setToolTip("One large object (e.g. a relief map) alone on a plate between the cones, "
                                  "for a grid scan that touches it every few mm")
        self.testset_btn = QPushButton("Test set")
        self.testset_btn.setToolTip(f"Write the 30 simple test parts to {TESTSET_DIR.name}/, "
                                    "lay them out and slice them")
        self.mini_btn = QPushButton("Mini test set")
        self.mini_btn.setToolTip(f"Only {len(MINI_PARTS)} small parts ({', '.join(MINI_PARTS)}) in "
                                 f"{MINI_TESTSET_DIR.name}/: a quick first print to try printing, "
                                 "calibrating and touching")
        self.filament = QComboBox()
        self.filament.setToolTip("Filament loaded in the printer; plates are sliced for it (PrusaSlicer "
                                 "preset). Change it before importing.")
        names, problem = available_filaments()
        self.filament.addItem("Profile default (slicing/profiles/coreone.ini)", None)
        for name in names:
            self.filament.addItem(name, name)
        if problem:
            self.filament.setToolTip(problem)
        wanted = self.settings.value("filament", "") or slicing_config.FILAMENT
        index = self.filament.findData(wanted) if wanted else 0
        self.filament.setCurrentIndex(max(index, 0))
        self.filament.currentIndexChanged.connect(
            lambda _: self.settings.setValue("filament", self.filament.currentData() or ""))
        self.status = QLabel("Import a dataset or a test set.")
        self.status.setWordWrap(True)
        self.plate_list = QListWidget()
        self.plate_list.setFixedHeight(52)
        self.preview = PlatePreview()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(110)
        self.log.setPlaceholderText("Import log")
        self.log_box = CollapsibleBox("Import log", self.log, expanded=False)
        self.view3d_btn = QPushButton("Show in 3D")
        self.view3d_btn.setToolTip("Open the selected plate's G-code in PrusaSlicer's 3D G-code viewer")
        self.view3d_btn.setEnabled(False)
        self.open_btn = QPushButton("Open folder")
        self.open_btn.setEnabled(False)

        g = QGridLayout(self)
        frow = QHBoxLayout()
        frow.addWidget(QLabel("Filament:"))
        frow.addWidget(self.filament, 1)
        g.addLayout(frow, 0, 0, 1, 2)
        brow = QHBoxLayout()
        brow.addWidget(QLabel("Import:"))
        for b in (self.dataset_btn, self.testset_btn, self.mini_btn, self.mnist_btn, self.large_btn):
            brow.addWidget(b)
        g.addLayout(brow, 1, 0, 1, 2)
        g.addWidget(self.status, 2, 0, 1, 2)
        g.addWidget(self.plate_list, 3, 0, 1, 2)
        g.addWidget(self.preview, 4, 0, 1, 2)
        g.addWidget(self.view3d_btn, 5, 0)
        g.addWidget(self.open_btn, 5, 1)
        g.addWidget(self.log_box, 6, 0, 1, 2)
        self.status.setStyleSheet("font-weight: normal;")

        self.mnist_btn.clicked.connect(self.import_mnist_dialog)
        self.large_btn.clicked.connect(self.import_large_dialog)
        self.testset_btn.clicked.connect(self.import_testset)
        self.mini_btn.clicked.connect(self.import_mini_testset)
        self.plate_list.currentRowChanged.connect(self._show_plate)
        self.open_btn.clicked.connect(self._open_folder)
        self.view3d_btn.clicked.connect(self.show_in_3d)

    # ---------------- import ----------------
    def import_dataset_dialog(self):
        start = self.settings.value("dataset_folder", str(PROJECT_DIR))
        folder = QFileDialog.getExistingDirectory(self, "Select dataset folder (.3mf / .stl files)", start)
        if folder:
            self.settings.setValue("dataset_folder", folder)
            self.import_dataset(folder)

    def import_files_dialog(self):
        start = self.settings.value("dataset_folder", str(PROJECT_DIR))
        files, _ = QFileDialog.getOpenFileNames(self, "Select parts (.3mf / .stl files)", start,
                                                "Parts (*.3mf *.stl *.3MF *.STL);;All files (*)")
        if files:
            self.settings.setValue("dataset_folder", str(Path(files[0]).parent))
            self.import_files(files)

    def import_mnist_dialog(self):
        try:
            active = machine_settings.load().sensor.active_diameter
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "MNIST 3D settings", str(e))
            return
        dialog = MnistImportDialog(active, self)
        if dialog.exec():
            self.import_mnist(dialog.options)

    def import_large_dialog(self):
        start = self.settings.value("dataset_folder", str(PROJECT_DIR))
        file, _ = QFileDialog.getOpenFileName(self, "Select the large object (.stl / .3mf)", start,
                                              "Models (*.3mf *.stl *.3MF *.STL);;All files (*)")
        if not file:
            return
        self.settings.setValue("dataset_folder", str(Path(file).parent))
        try:
            active = machine_settings.load().sensor.active_diameter
        except machine_settings.SettingsError as e:
            QMessageBox.warning(self, "Large object", str(e))
            return
        dialog = LargeObjectDialog(file, active, self)
        if dialog.exec():
            self.import_large(dialog.options)

    def import_large(self, options):
        """Lay out one large object in plates/<name>-<date>/ (a new folder per import, so every run
        stays linked to the geometry it measured) and slice it."""
        if self.is_busy():
            return False
        date = datetime.now().strftime("%Y%m%d-%H%M%S")
        return self._start(Path(options.source), PLATES_DIR / f"{Path(options.source).stem}-{date}",
                           large_options=options)

    def import_mnist(self, options):
        if self.is_busy():
            return False
        missing = mnist3d.missing_import_packages()
        if missing and QMessageBox.question(
            self, "Set up MNIST 3D",
            f"This import needs {', '.join(missing)}. Install the missing support into the app's Python "
            "environment and continue importing?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Yes:
            return False
        date = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"mnist3d-{options.split}-{options.mode}-{date}-{uuid4().hex[:8]}"
        return self._start(Path("MNIST 3D"), PLATES_DIR / name, mnist_options=options, mnist_setup=missing)

    def import_dataset(self, folder):
        folder = Path(folder)
        return self._start(folder, PLATES_DIR / folder.name)

    def import_files(self, files):
        """Single part files instead of a whole folder. One file: plates/<its name>; more:
        plates/<their folder>_selection (a new selection from that folder replaces the old one)."""
        files = [Path(f) for f in files]
        if not files:
            return False
        name = files[0].stem if len(files) == 1 else f"{files[0].parent.name}_selection"
        return self._start(files, PLATES_DIR / name)

    def import_testset(self):
        return self._start(TESTSET_DIR, PLATES_DIR / TESTSET_DIR.name, make_testset=write_testset)

    def import_mini_testset(self):
        return self._start(MINI_TESTSET_DIR, PLATES_DIR / MINI_TESTSET_DIR.name,
                           make_testset=write_mini_testset)

    def _start(self, dataset, out_dir, make_testset=None, mnist_options=None, *, mnist_setup=(),
               large_options=None):
        if self.thread is not None:
            return False
        if getattr(self, "_run_locked", False):
            self.status.setText("Not imported: a measuring run is under way (an import replaces the plate "
                                "files the run uses). Import after the run.")
            return False
        self.log.clear()
        self.plate_list.clear()
        self.preview.set_manifest(None)
        self.result = None
        self.view3d_btn.setEnabled(False)
        self.status.setText("Setting up and importing MNIST 3D…" if mnist_setup else f"Importing {dataset_name(dataset)} ...")
        self._set_busy(True)
        self.thread = QThread(self)
        self.worker = PlateWorker(dataset, out_dir, make_testset, self.filament.currentData(), mnist_options,
                                  mnist_setup=mnist_setup, large_options=large_options)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.status.connect(self.log.appendPlainText)
        self.worker.done.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self.worker.setup_failed.connect(self._on_mnist_setup_failed)
        self.thread.start()
        return True

    def _finish_thread(self):
        self.thread.quit()
        self.thread.wait()
        self.thread = self.worker = None
        self._set_busy(False)

    def _on_done(self, result):
        self._finish_thread()
        self.settings.setValue("plates/last_out", result["out"])
        self.settings.setValue("plates/last_row", 0)
        self._show_result(result)
        text = (f"{result['parts']} parts on {len(result['plates'])} plate(s), "
                f"{len(result['rejected'])} rejected.")
        if result["slice_error"]:
            text += f"\nNot sliced: {result['slice_error']}"
            self.status.setStyleSheet("color: #b36b00; font-weight: normal;")
        elif result["slice_failed"]:
            text += f"\nSlicing failed for {', '.join(result['slice_failed'])}; see the log."
            self.status.setStyleSheet("color: #c00000; font-weight: normal;")
        else:
            text += f" All plates sliced for {result.get('filament') or 'the profile filament'}."
            self.status.setStyleSheet("color: #1b7a1b; font-weight: normal;")
        self.status.setText(text)

    def restore_last(self):
        """Show the plates of the last import again (and open the plate that was selected).
        Returns True if there were any."""
        out = self.settings.value("plates/last_out", "")
        result = pipeline.load_result(out) if out else None
        if result is None:
            return False
        row = self.settings.value("plates/last_row", 0, type=int)
        self.status.setStyleSheet("font-weight: normal;")
        self.status.setText(f"{Path(out).name}: {result['parts']} parts on {len(result['plates'])} plate(s) "
                            "(last import).")
        self._show_result(result, row)
        return True

    def _show_result(self, result, row=0):
        self.result = result
        self.plate_list.clear()
        for m in result["manifests"]:
            gcode = m.get("gcode") or "not sliced"
            item = QListWidgetItem(f"Plate {m['plate']}: {len(m['parts'])} parts - {gcode}")
            self.plate_list.addItem(item)
        if self.plate_list.count():
            self.plate_list.setCurrentRow(min(max(row, 0), self.plate_list.count() - 1))
        self.open_btn.setEnabled(True)

    def _on_mnist_setup_failed(self, message):
        self.log_box.set_expanded(True)
        self._on_failed(message, "MNIST 3D setup", "MNIST 3D setup did not finish.")

    def _on_failed(self, message, title="Import", status="Import failed."):
        self._finish_thread()
        self.status.setStyleSheet("color: #c00000; font-weight: normal;")
        self.status.setText(status)
        self.log.appendPlainText(message)
        QMessageBox.warning(self, title, message)

    def set_run_locked(self, locked, reason=""):
        """During a measuring run the plate stays the one the run started with: no other plate can be
        selected and nothing can be imported (an import clears the plate files of its folder)."""
        self._run_locked = bool(locked)
        self.plate_list.setEnabled(not locked)
        self.plate_list.setToolTip(reason if locked else "")
        self._enable_imports(self.thread is None)

    def _enable_imports(self, on):
        on = on and not getattr(self, "_run_locked", False)
        for w in (self.dataset_btn, self.mnist_btn, self.large_btn, self.testset_btn, self.mini_btn, self.filament):
            w.setEnabled(on)

    def _set_busy(self, busy):
        self._enable_imports(not busy)
        if busy:
            self.status.setStyleSheet("font-weight: normal;")

    def _show_plate(self, row):
        if self.result and 0 <= row < len(self.result["manifests"]):
            m = self.result["manifests"][row]
            self.preview.set_manifest(m)
            self.view3d_btn.setEnabled(bool(m.get("gcode")))
            self.settings.setValue("plates/last_row", row)
            self._request_open_plate()

    def selected_gcode(self):
        row = self.plate_list.currentRow()
        if not self.result or not 0 <= row < len(self.result["manifests"]):
            return None
        name = self.result["manifests"][row].get("gcode")
        return Path(self.result["out"]) / name if name else None

    def _request_open_plate(self):
        row = self.plate_list.currentRow()
        if self.result and 0 <= row < len(self.result["manifests"]):
            self.openPlateRequested.emit(str(Path(self.result["out"]) / self.result["manifests"][row]["model"]))

    def show_in_3d(self):
        gcode = self.selected_gcode()
        if gcode is None:
            return
        try:
            open_in_viewer(gcode)
        except (SlicerError, OSError) as e:
            QMessageBox.warning(self, "Show in 3D", str(e))

    def _open_folder(self):
        if self.result:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.result["out"]))

    def is_busy(self):
        return self.thread is not None

    def shutdown(self):
        """Wait for a running import (called when the window closes)."""
        if self.thread is not None:
            self.thread.quit()
            self.thread.wait()
