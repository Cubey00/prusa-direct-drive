"""Photo control: the live camera image, always on, and a button that saves a photo in a folder.

`tag_provider()` (set by the main window) may return a dict with object / depth_mm / force_g for
the photo taken now (Measure): the file name then says so, and a line goes into measurements.csv in
the photo folder (file, time, object, indentation, force)."""
import csv
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPointF, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QDoubleSpinBox, QFileDialog, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QVBoxLayout)

import machine_settings

from .. import config, roi_stats
from ..camera_feed import CameraFeed, default_camera, photo_name
from .led_ring_controls import LedRingControls
from .style import ACCENT, ACCENT_DARK, action_button

PHOTOS_DIR = config.PROJECT_DIR / "photos"
LOG_NAME = "measurements.csv"
LOG_HEADER = ["file", "time", "object", "indentation_mm", "force_g"]


def force_known(tag):
    """False when the tag's force is not known (None or NaN: the live force data had gone stale)."""
    f = tag.get("force_g")
    return f is not None and f == f


def tagged_name(tag, when=None):
    """photo_<object>_d0.300mm[_slide+X1.00mm]_F123.4g_<time>.tif (F-unknown when the force is not known)"""
    obj = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(tag.get("object") or "object")).strip("-") or "object"
    touch = tag.get("touch_id")
    if touch:
        obj = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(touch)).strip("-")
    force = f"{tag['force_g']:.1f}g" if force_known(tag) else "-unknown"
    # after a slide (measuring procedure): which way, e.g. _slide+X1.00mm
    slide = f"_slide{tag['slide']}{tag.get('slide_mm', 0):.2f}mm" if tag.get("slide") else ""
    if tag.get("reference"):        # a reference photo of the procedure: _unloaded_ / _recovery_ (no depth)
        return f"photo_{obj}_{tag['reference']}_F{force}_" + photo_name(when).removeprefix("photo_")
    depth = "-unknown" if tag["depth_mm"] is None else f"{tag['depth_mm']:.3f}mm"
    return (f"photo_{obj}_d{depth}{slide}_F{force}_"
            + photo_name(when).removeprefix("photo_"))
EXPOSURE_MS_RANGE = machine_settings.CAMERA_EXPOSURE_MS
SUGGEST_SETTLE_FRAMES = 3   # frames ignored after the light / exposure / gain changed
BALANCE_MAX_STEPS = 6       # "Balance LED ring" applies at most this many suggestions in a row
GAIN_RANGE = (1.0, 16.0)


def to_qimage(a):
    """QImage (own copy) of an 8-bit H x W or H x W x 3 array."""
    h, w = a.shape[:2]
    if a.ndim == 2:
        return QImage(a.data, w, h, w, QImage.Format_Grayscale8).copy()
    return QImage(a.data, w, h, 3 * w, QImage.Format_RGB888).copy()


class LiveView(QLabel):
    """Shows the latest frame scaled into the widget, keeping its aspect ratio."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(240, 160)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet("background: #0f172a; color: #94a3b8; border-radius: 6px;")
        self._image = None
        self.setText("No camera image")

    def set_image(self, image):
        self._image = image
        self._rescale()

    def clear_image(self, text):
        self._image = None
        self.setPixmap(QPixmap())
        self.setText(text)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._rescale()

    def _rescale(self):
        if self._image is not None:
            self.setPixmap(QPixmap.fromImage(self._image).scaled(self.size(), Qt.KeepAspectRatio,
                                                                  Qt.SmoothTransformation))


class PhotoPanel(QGroupBox):
    frameReady = Signal(object)         # numpy preview, from the feed thread
    stateChanged = Signal(bool, str)
    photoSaved = Signal(object, object)  # path, error or None
    frameGrabbed = Signal(object, object)  # tag, full frame (numpy), asked with grab()
    statsReady = Signal(object, object)  # sensor circle statistics and the frame's camera settings

    def __init__(self, settings=None, open_camera=None, parent=None):
        super().__init__("Photo control", parent)
        self.settings = settings or QSettings("TUDelft", "pathprogrammer")
        self.count = 0
        self.tag_provider = lambda: None
        self._tags = {}                  # file name -> tag, logged once the photo is saved
        # folders whose measurements.csv is written by someone else (the Measure procedure derives it
        # from procedure.json's records): photos saved there are not appended here
        self.log_owned = set()
        self.view = LiveView()
        self.roi = roi_stats.roi_from_settings(machine_settings.SETTINGS.camera)
        self.roi_only = QCheckBox("Sensor circle only")
        self.roi_only.setToolTip("Show only the round sensor window: the blown-out edge outside it is hidden. "
                                 "Off: the whole image with the circle drawn on it.")
        self.roi_only.setChecked(self.settings.value("camera/roi_only", True, type=bool))
        self.roi_btn = QPushButton("Circle...")
        self.roi_btn.setToolTip("Set where the sensor circle lies in the image (saved in machine_settings.toml)")
        self._roi_editing = False        # the circle dialog is open: show the whole image + outline
        self.range_label = QLabel("")
        self.range_label.setWordWrap(True)
        self.range_label.setStyleSheet("color: #64748b; font-weight: normal;")
        self.balance = machine_settings.SETTINGS.lighting     # [lighting]: how the balance fills the camera
        self.last_stats = {}
        self.suggestion = None
        self._suggest_key, self._suggest_wait = None, 0
        self._balance_steps = 0          # > 0: balancing, suggestions are applied by themselves
        self.suggest_label = QLabel("")
        self.suggest_label.setWordWrap(True)
        self.suggest_label.setStyleSheet("color: #64748b; font-weight: normal;")
        self.suggest_btn = QPushButton("Balance LED ring")
        self.suggest_btn.setEnabled(False)
        self.balance_settings_btn = QPushButton("Balance settings...")
        self.balance_settings_btn.setToolTip(
            "Target level, accepted band, brightest percentile, clip tolerance and exposure range of the "
            "LED balance (saved in machine_settings.toml [lighting])")
        self._show_balance_settings()
        self.state_label = QLabel("Looking for the camera...")
        self.state_label.setWordWrap(True)
        self.state_label.setStyleSheet("color: #64748b; font-weight: normal;")
        self.camera_readback = QLabel("")
        self.camera_readback.setWordWrap(True)
        self.camera_readback.hide()
        self.photo_btn = QPushButton("Take photo")
        action_button(self.photo_btn, ACCENT, ACCENT_DARK)
        self.photo_btn.setEnabled(False)
        self.raw_photos = QCheckBox("Save full-resolution raw (FITS)")
        self.raw_photos.setToolTip("Save the full sensor's 12-bit Bayer samples as FITS.")
        self.folder_btn = QPushButton("Folder...")
        self.folder_btn.setToolTip("Folder the photos are saved in")
        self.open_btn = QPushButton("Open folder")
        self.saved_label = QLabel("")
        self.saved_label.setWordWrap(True)
        self.saved_label.setStyleSheet("color: #64748b; font-weight: normal;")
        self.saved_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.exposure = QDoubleSpinBox()
        self.exposure.setRange(*EXPOSURE_MS_RANGE)
        self.exposure.setDecimals(3)          # short exposures with the ring fully driven
        self.exposure.setSuffix(" ms")
        self.exposure.setToolTip("Exposure time of the camera: how long the sensor collects light per image. "
                                 "Longer = brighter image. The LED lighting is separate from this.")
        self.exposure.setValue(self.settings.value("camera/exposure_ms", config.CAMERA_EXPOSURE_US / 1000,
                                                   type=float))
        self.gain = QDoubleSpinBox()
        self.gain.setRange(*GAIN_RANGE)
        self.gain.setDecimals(1)
        self.gain.setSingleStep(0.5)
        self.gain.setToolTip("Gain: higher is brighter, but with more noise")
        self.gain.setValue(self.settings.value("camera/gain", 1.0, type=float))
        for w in (self.exposure, self.gain):
            w.setKeyboardTracking(False)
            w.setButtonSymbols(QAbstractSpinBox.UpDownArrows)
        self.lighting = LedRingControls(self.settings, self)
        self._run_locked = None          # (exposure_ms, gain) the running measurement keeps, or None
        self.lock_label = QLabel("")
        self.lock_label.setWordWrap(True)
        self.lock_label.setStyleSheet("color: #b45309; font-weight: normal;")
        self.lock_label.hide()

        lay = QVBoxLayout(self)
        self._preview_layout = QVBoxLayout()
        lay.addLayout(self._preview_layout, 1)
        rrow = QHBoxLayout()
        rrow.addWidget(self.roi_only)
        rrow.addWidget(self.roi_btn)
        rrow.addStretch()
        lay.addLayout(rrow)
        lay.addWidget(self.range_label)
        srow = QHBoxLayout()
        for text, w in (("Exposure", self.exposure), ("Gain", self.gain)):
            lbl = QLabel(text)
            lbl.setStyleSheet("font-weight: normal;")
            srow.addWidget(lbl)
            srow.addWidget(w)
        srow.addStretch()
        lay.addLayout(srow)
        lay.addWidget(self.camera_readback)
        lay.addWidget(self.lock_label)
        self._lighting_layout = QVBoxLayout()
        lay.addLayout(self._lighting_layout)
        self.place_live_controls()
        sgrow = QHBoxLayout()
        sgrow.addWidget(self.suggest_label, 1)
        sgrow.addWidget(self.suggest_btn)
        sgrow.addWidget(self.balance_settings_btn)
        lay.addLayout(sgrow)
        row = QHBoxLayout()
        row.addWidget(self.photo_btn, 2)
        row.addWidget(self.folder_btn)
        row.addWidget(self.open_btn)
        lay.addLayout(row)
        lay.addWidget(self.raw_photos)
        lay.addWidget(self.saved_label)

        self.photo_btn.clicked.connect(self.take_photo)
        self.folder_btn.clicked.connect(self.choose_folder)
        self.open_btn.clicked.connect(lambda: self._open_folder())
        self.frameReady.connect(self._on_frame)
        self.statsReady.connect(self._on_stats)
        self.roi_only.toggled.connect(self._roi_only_changed)
        self.roi_btn.clicked.connect(self.edit_roi)
        self.suggest_btn.clicked.connect(self.balance_lighting)
        self.balance_settings_btn.clicked.connect(self.edit_balance_settings)
        self.stateChanged.connect(self._on_state)
        self.photoSaved.connect(self._on_saved)
        self.feed = CameraFeed(self.frameReady.emit, self.stateChanged.emit, self.photoSaved.emit,
                               open_camera or default_camera, on_stats=self.statsReady.emit)
        self.feed.set_roi(self.roi)
        self.feed.set_high_percentile(self.balance.high_percentile)
        self.exposure.valueChanged.connect(self._settings_changed)
        self.gain.valueChanged.connect(self._settings_changed)
        self._settings_changed()
        self._show_folder()
        if CameraFeed.disabled():
            self.state_label.setText("Camera disabled (PRINTERPROJECT_NO_CAMERA)")
        self.feed.start()

    def place_live_controls(self, layout=None):
        """Move the live widgets to Printer Controls, or restore them to Photo control."""
        preview = self._preview_layout if layout is None else layout
        lighting = self._lighting_layout if layout is None else layout
        preview.addWidget(self.view, 1)
        preview.addWidget(self.state_label)
        lighting.addWidget(self.lighting)

    def set_run_locked(self, locked, reason=""):
        """During a measuring run: exposure, gain and the raw (FITS) format stay as the run started
        (they are in its run_manifest.json). The LED ring has its own capture lock."""
        if locked:
            self._run_locked = (self.exposure.value(), self.gain.value())
            self._stop_balance()
            self.suggest_btn.setEnabled(False)
        else:
            self._run_locked = None
        for w in (self.exposure, self.gain, self.raw_photos, self.balance_settings_btn):
            w.setEnabled(not locked)
        self.lock_label.setText(f"Exposure, gain and format: {reason}" if locked else "")
        self.lock_label.setVisible(bool(locked))

    def run_locked(self):
        return self._run_locked is not None

    def _settings_changed(self, *_):
        if self._run_locked is not None:
            # a change by any other path while a run is under way never reaches the camera: the run's
            # values are put back (follow-up #5)
            exposure, gain = self._run_locked
            for w, v in ((self.exposure, exposure), (self.gain, gain)):
                w.blockSignals(True)
                w.setValue(v)
                w.blockSignals(False)
            return
        self.settings.setValue("camera/exposure_ms", self.exposure.value())
        self.settings.setValue("camera/gain", self.gain.value())
        self._settings_revision = self.feed.set_settings(exposure_us=self.exposure.value() * 1000,
                                                        gain=self.gain.value())
        self.suggestion = None
        self.suggest_btn.setEnabled(self._balance_steps > 0)
        self.camera_readback.hide()

    # ---------------- folder ----------------
    def folder(self):
        return Path(self.settings.value("photo_folder", str(PHOTOS_DIR)))

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Folder for photos", str(self.folder()))
        if path:
            self.settings.setValue("photo_folder", path)
            self._show_folder()

    def _show_folder(self):
        self.saved_label.setText(f"Photos go to: {self.folder()}")

    def _open_folder(self):
        self.folder().mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder())))

    # ---------------- camera ----------------
    def take_photo(self):
        try:
            tag = self.tag_provider()
        except Exception:
            tag = None
        raw = self.raw_photos.isChecked()
        name = self._photo_filename(tag, raw)
        if not self.feed.take_photo(self.folder(), name, raw=raw):
            self.saved_label.setText("No camera connected: no photo was taken.")
            return
        if tag:
            self._tags[name] = tag

    def grab(self, tag):
        """Ask for one full frame in memory (exposed after this call); it arrives as
        frameGrabbed(tag, frame). False without a camera."""
        return self.feed.grab_frame(lambda frame: self.frameGrabbed.emit(tag, frame))

    @staticmethod
    def _photo_filename(tag, raw):
        name = tagged_name(tag) if tag else photo_name()
        return name.removesuffix(".tif") + "_raw.fits" if raw else name

    def take_tagged(self, folder, tag, *, raw=False):
        """A photo with object / depth_mm / force_g in its name into `folder` (made if needed), logged in
        that folder's measurements.csv once saved. Returns the file name, or None without a camera."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        name = self._photo_filename(tag, raw)
        if not self.feed.take_photo(folder, name, raw=raw):
            return None
        self._tags[name] = tag
        return name

    def _log(self, path, tag):
        log = Path(path).parent / LOG_NAME
        log.parent.mkdir(parents=True, exist_ok=True)    # the saver thread may not have made it yet
        new = not log.exists()
        with open(log, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f, delimiter=";")
            if new:
                w.writerow(LOG_HEADER)
            depth = "" if tag["depth_mm"] is None else f"{tag['depth_mm']:.3f}"
            w.writerow([Path(path).name, datetime.now().isoformat(timespec="seconds"), tag.get("object", ""),
                        depth, f"{tag['force_g']:.1f}" if force_known(tag) else ""])

    def release(self):
        """Close the camera for a run once any pending light update has finished."""
        if not self.lighting.begin_capture("camera"):
            return False
        self.feed.release()
        self.view.clear_image("Camera in use by the run")
        return True

    def resume(self):
        self.feed.start()
        self.lighting.end_capture("camera")

    def shutdown(self):
        self.feed.release()
        self.lighting.shutdown()

    # ---------------- sensor circle ----------------
    def set_roi(self, roi):
        """Use another sensor circle (roi_stats.Roi) for the preview and the statistics."""
        self.roi = roi
        self.feed.set_roi(roi)

    def set_roi_editing(self, editing):
        self._roi_editing = bool(editing)

    def _roi_only_changed(self, on):
        self.settings.setValue("camera/roi_only", bool(on))

    # ---------------- balance settings ([lighting]) ----------------
    def _show_balance_settings(self):
        b = self.balance
        self.range_label.setToolTip(
            "Share of the camera's range (0 to full scale) the image spreads over inside the sensor circle, "
            f"per colour channel ({roi_stats.LOW_PCT:g}th to {b.high_percentile:g}th percentile). Clipped = "
            "pixels at full scale (saturated). Use it to set the lighting and exposure: high use, nothing "
            "clipped.")
        self.suggest_label.setToolTip(
            "The LED ring colour (at the ring's brightness limit) and the exposure time that bring every "
            f"colour channel's {b.high_percentile:g}th percentile inside the sensor circle to "
            f"{b.target_level:.0%} of full scale, computed from the live image with the ring's applied "
            "setting. The colour balances the channels, the exposure sets the level "
            f"({b.exposure_min_ms:g}-{b.exposure_max_ms:g} ms). The camera's colour filters overlap a "
            "little: apply, then use it again.")
        self.suggest_btn.setToolTip(
            "Apply the suggested colour, brightness and exposure, wait for new images and repeat until every "
            f"channel lies within {b.band[0]:.0%}-{b.band[1]:.0%} with at most {b.clip_pct:g} % clipped (at "
            f"most {BALANCE_MAX_STEPS} times; the colour filters overlap, so one step is not enough). "
            "Press again to stop.")

    def set_balance_settings(self, lighting):
        """Use these [lighting] values from now on (after "Balance settings..." saved them)."""
        self.balance = lighting
        self.feed.set_high_percentile(lighting.high_percentile)
        self._stop_balance()
        self.suggestion = None
        self._suggest_key = None                 # stats taken with the old percentile: wait for new ones
        self.suggest_btn.setEnabled(False)
        self._show_balance_settings()

    def edit_balance_settings(self):
        if self.run_locked():
            return
        from .balance_settings import BalanceSettingsDialog
        BalanceSettingsDialog(self, self).exec()

    def edit_roi(self):
        from .roi_dialog import RoiDialog
        RoiDialog(self, self).exec()

    def preview_image(self, a):
        """The QImage shown for preview array `a`: only the circle, or the whole image with the circle
        drawn on it (also while the circle is being set)."""
        if self.roi_only.isChecked() and not self._roi_editing:
            return to_qimage(roi_stats.masked_preview(a, self.roi))
        img = to_qimage(a)
        if img.format() == QImage.Format_Grayscale8:
            img = img.convertToFormat(QImage.Format_RGB888)
        cx, cy, r = self.roi.pixels(a.shape)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor("#22d3ee"))
        pen.setWidthF(max(1.5, a.shape[1] / 400))
        p.setPen(pen)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.end()
        return img

    def _on_frame(self, a):
        self.view.set_image(self.preview_image(a))

    def _on_stats(self, stats, settings):
        if settings.revision != self._settings_revision:
            return
        if (settings.exposure_limits_us is not None and settings.exposure_us is not None
                and settings.gain is not None):
            unit = f" {settings.gain_unit}" if settings.gain_unit else ""
            self.camera_readback.setText(f"Camera applied {settings.exposure_us / 1000:g} ms, "
                                         f"gain {settings.gain:g}{unit}")
            self.camera_readback.show()
        if settings.error:
            self._stop_balance()
            self.suggestion = None
            self.suggest_btn.setEnabled(False)
            self.suggest_label.setText(f"LED balance unavailable: camera settings failed ({settings.error})")
        self.last_stats = stats
        if not stats:
            self.range_label.setText("Dynamic range: the sensor circle lies outside the image")
            return
        warn = roi_stats.advice(stats, clip_warn_pct=self.balance.clip_pct)
        self.range_label.setText("Dynamic range in circle: " + roi_stats.summary(stats)
                                 + (f" — {warn}" if warn else ""))
        self.range_label.setStyleSheet(f"color: {'#b45309' if warn else '#64748b'}; font-weight: normal;")
        if not settings.error:
            self._update_suggestion(stats, settings)

    def _update_suggestion(self, stats, settings):
        """Suggest the LED colour from these stats, only when they were taken with a setting the
        ring confirmed (a selected but not applied colour says nothing about this image)."""
        applied = self.lighting.applied_setting()
        self.suggestion = None
        # frames already on their way when the light, exposure or gain changed show the old setting:
        # wait for SUGGEST_SETTLE_FRAMES new ones
        key = (applied, settings.revision)
        if key != self._suggest_key:
            self._suggest_key, self._suggest_wait = key, SUGGEST_SETTLE_FRAMES
        if self._suggest_wait > 0:
            self._suggest_wait -= 1
            if applied is not None:
                self.suggest_label.setText("LED suggestion: waiting for a new image...")
                self.suggest_btn.setEnabled(self._balance_steps > 0)
                return
        if applied is None:
            text = ("LED suggestion: connect the LED ring and Apply a setting first"
                    if self.lighting.limit is not None else "")
        elif not applied[1]:
            text = "LED suggestion: the ring is off; Apply a colour first"
        else:
            b = self.balance
            low, high = b.exposure_min_ms, b.exposure_max_ms
            if settings.exposure_limits_us is not None:
                camera_min, camera_max = settings.exposure_limits_us
                low, high = max(low, camera_min / 1000), min(high, camera_max / 1000)
            if low > high:
                self._stop_balance()
                self.suggest_label.setText("LED balance exposure range is outside the camera's supported range")
                self.suggest_btn.setEnabled(False)
                return
            sug = roi_stats.suggest_lighting(stats, applied[0], applied[1], settings.exposure_us / 1000,
                                             self.lighting.limit or 100, (low, high),
                                             target=b.target_level, band=b.band, clip_pct=b.clip_pct)
            if sug is None:
                text = ""
            elif sug.balanced:
                text = f"LED ring is balanced: {sug.note}"
                if self._balance_steps:
                    self._stop_balance()
            elif sug.stuck:
                text = f"LED ring and exposure can't get closer: {sug.note}"
                if self._balance_steps:
                    self._stop_balance()
            else:
                self.suggestion = sug
                text = (f"Suggested LED ring: {sug.hex} at {sug.brightness}%, exposure {sug.exposure_ms:.3f} ms"
                        + (f" ({sug.note})" if sug.note else ""))
        if self._balance_steps and self.suggestion is not None:
            if self._balance_steps > BALANCE_MAX_STEPS:
                self._stop_balance()
                text = f"Not balanced after {BALANCE_MAX_STEPS} steps; {text}"
            elif self.apply_suggestion():
                self._balance_steps += 1
                return
            else:
                self._stop_balance()
        elif self._balance_steps and applied is None and not self.lighting.applying:
            self._stop_balance()        # the ring went away or the update failed
        self.suggest_label.setText(text)
        self.suggest_btn.setEnabled((self.suggestion is not None or self._balance_steps > 0)
                                    and not self.run_locked())

    def balance_lighting(self):
        """Apply suggestions until the ring is balanced (pressed again while balancing: stop)."""
        if self._balance_steps:
            self._stop_balance()
            return False
        if self.suggestion is None or self.run_locked():
            return False
        self._balance_steps = 1
        self.suggest_btn.setText("Stop balancing")
        if not self.apply_suggestion():
            self._stop_balance()
            return False
        self._balance_steps += 1
        return True

    def _stop_balance(self):
        self._balance_steps = 0
        self.suggest_btn.setText("Balance LED ring")

    def apply_suggestion(self):
        sug = self.suggestion
        if sug is None or self.run_locked():
            return False
        if not self.lighting.use_setting(sug.hex, sug.brightness):
            return False
        self.exposure.setValue(sug.exposure_ms)        # clamped to EXPOSURE_MS_RANGE by the spin box
        self.suggestion = None
        self.suggest_btn.setEnabled(self._balance_steps > 0)
        self.suggest_label.setText(f"Setting ring to {sug.hex} at {sug.brightness}% and requesting "
                                   f"{self.exposure.value():.3f} ms: waiting for a new image...")
        return True

    def _on_state(self, connected, message):
        self.photo_btn.setEnabled(connected)
        color = "#16a34a" if connected else "#b45309"
        self.state_label.setStyleSheet(f"color: {color}; font-weight: normal;")
        self.state_label.setText(("● " if connected else "○ ") + message
                                 + ("" if connected or not self.feed.is_running() else
                                    " (keeps looking automatically)"))
        if not connected and self.feed.is_running():
            self.view.clear_image("No camera image")
        if not connected:
            self.last_stats = {}
            self._suggest_key = None
            self.camera_readback.hide()
            self.range_label.setText("")
            self.suggestion = None
            self._stop_balance()
            self.suggest_label.setText("")
            self.suggest_btn.setEnabled(False)

    def _on_saved(self, path, error):
        tag = self._tags.pop(Path(path).name, None) if path is not None else None
        if error:
            self.saved_label.setText(f"Photo not saved: {error}")
            return
        self.count += 1
        extra = ""
        if tag and Path(path).parent not in self.log_owned:
            try:
                self._log(path, tag)
                force = f"{tag['force_g']:.1f} g" if force_known(tag) else "unknown"
                depth = "unknown" if tag["depth_mm"] is None else f"{tag['depth_mm']:.3f} mm"
                extra = (f" ({tag.get('object')}, indentation {depth}, "
                         f"force {force}; also in {LOG_NAME})")
                if tag.get("force_stale"):
                    extra += f" {tag.get('force_note', '')}"
            except OSError as e:
                extra = f" ({LOG_NAME} not updated: {e})"
        self.saved_label.setText(f"Photo {self.count} saved: {path}{extra}")
