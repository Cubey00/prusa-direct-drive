"""LED ring controls, with the serial connection owned by a worker thread."""

import os

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from .. import led_ring
from .rgb_color_dialog import RgbColorDialog

POLL_MS = 3000
DISABLE_ENV = "PRINTERPROJECT_NO_LED_RING"
PENDING_MESSAGE = "Wait for the LED ring to apply its setting before starting."


class _RingWorker(QObject):
    status_changed = Signal(object, str)
    apply_finished = Signal(str)

    def __init__(self):
        super().__init__()
        self.link = None
        self.limit = None
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.poll)

    @Slot()
    def start(self):
        self.timer.start()
        self.poll()

    @Slot()
    def stop(self):
        self.timer.stop()
        self._disconnect()

    def _disconnect(self):
        if self.link is not None:
            try:
                self.link.close()
            except OSError:
                pass
        self.link = self.limit = None

    @Slot()
    def poll(self):
        if self.thread().isInterruptionRequested():
            return
        try:
            if self.link is None:
                self.link = led_ring.open_port(led_ring.find_port())
            self.limit = led_ring.identify(self.link)
        except (OSError, led_ring.LedRingError) as error:
            self._disconnect()
            self.status_changed.emit(None, str(error))
        else:
            self.status_changed.emit(self.limit, "")

    @Slot(object, int)
    def apply(self, color, brightness):
        if self.thread().isInterruptionRequested():
            return
        if self.link is None:
            self.apply_finished.emit("The LED ring disconnected before the update.")
            return
        try:
            led_ring.set_color(self.link, color, brightness, self.limit)
        except (OSError, led_ring.LedRingError) as error:
            self._disconnect()
            self.status_changed.emit(None, str(error))
            self.apply_finished.emit(str(error))
        else:
            self.apply_finished.emit("")


class LedRingControls(QWidget):
    apply_requested = Signal(object, int)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self._limit = None
        self._pending = self._applied = None
        self._captures = set()
        self._connection_message = "Looking for LED ring…"
        self._thread = None

        self.color = QColor(self.settings.value("led_ring/color", "#ffffff", type=str))
        if not self.color.isValid():
            self.color = QColor("#ffffff")
        self.color_btn = QPushButton()
        self.color_btn.setToolTip("Choose the color of all eight LEDs")
        self.color_btn.setAccessibleName("LED ring color")
        self.color_btn.clicked.connect(self._choose_color)
        self._show_color()
        self.brightness = QSpinBox()
        self.brightness.setRange(0, 100)
        self.brightness.setSuffix("%")
        self.brightness.setKeyboardTracking(False)
        self.brightness.setAccessibleName("LED ring brightness")
        self.brightness.setToolTip("0% turns the ring off. The Trinkey sets the upper limit.")
        self.brightness.setValue(self.settings.value("led_ring/brightness", 5, type=int))
        self.brightness.valueChanged.connect(self._save_brightness)
        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setAccessibleName("Apply LED ring setting")
        self.apply_btn.clicked.connect(lambda: self._apply())
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #64748b; font-weight: normal;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        ring_label = QLabel("LED ring")
        ring_label.setBuddy(self.color_btn)
        brightness_label = QLabel("Brightness")
        brightness_label.setBuddy(self.brightness)
        for item in (ring_label, self.color_btn, brightness_label, self.brightness, self.apply_btn):
            row.addWidget(item)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(self.status)

        if os.environ.get(DISABLE_ENV) == "1":
            self._connection_message = "LED ring disabled."
        else:
            self._thread = QThread(self)
            self._worker = _RingWorker()
            self._worker.moveToThread(self._thread)
            self._thread.started.connect(self._worker.start)
            self._thread.finished.connect(self._worker.stop, Qt.DirectConnection)
            self._thread.finished.connect(self._worker.deleteLater)
            self._worker.status_changed.connect(self._connection_changed)
            self._worker.apply_finished.connect(self._apply_finished)
            self.apply_requested.connect(self._worker.apply)
            self._thread.start()
        self._refresh()

    @property
    def applying(self):
        return self._pending is not None

    def begin_capture(self, source):
        if self.applying:
            return False
        self._captures.add(source)
        self._refresh()
        return True

    def end_capture(self, source):
        self._captures.discard(source)
        self._refresh()

    def state(self):
        """What the run manifest records: the selected setting, and what this app last applied
        (None = not known: not applied since start, ring not connected or the last apply failed)."""
        applied = None
        if self._applied is not None:
            color, brightness = self._applied
            applied = {"color": color, "brightness_pct": brightness}
        return {"connected": self._limit is not None, "max_brightness_pct": self._limit,
                "selected_color": self.color.name().upper(), "selected_brightness_pct": self.brightness.value(),
                "applied": applied}

    @property
    def limit(self):
        """Highest brightness % the Trinkey allows, or None when not connected."""
        return self._limit

    def applied_setting(self):
        """((r, g, b), brightness %) this app last applied and the ring confirmed, or None (not known,
        or an update is still on its way)."""
        if self._applied is None or self.applying:
            return None
        color, brightness = self._applied
        c = QColor(color)
        return (c.red(), c.green(), c.blue()), brightness

    def use_setting(self, color, brightness, owner=None):
        """Select `color` (QColor or '#RRGGBB') at `brightness` % and apply it. False when the ring
        can't take it now (not connected, busy, or locked by a capture). `owner`: the capture
        source asking, whose own lock does not count."""
        if self._limit is None or self.applying or self._captures - {owner}:
            return False
        self.color = QColor(color)
        self.settings.setValue("led_ring/color", self.color.name())
        self._show_color()
        self.brightness.setValue(min(int(brightness), self._limit))
        self._apply(owner)
        return True

    def shutdown(self):
        if self._thread is not None:
            self._thread.requestInterruption()
            self._thread.quit()
            self._thread.wait()

    def _show_color(self):
        swatch = QPixmap(14, 14)
        swatch.fill(self.color)
        self.color_btn.setIcon(QIcon(swatch))
        self.color_btn.setText(self.color.name().upper())

    def _choose_color(self):
        dialog = RgbColorDialog(self.color, self)
        if dialog.exec() == QDialog.Accepted:
            self.color = dialog.selected_color()
            self.settings.setValue("led_ring/color", self.color.name())
            self._show_color()
        dialog.deleteLater()

    def _save_brightness(self, value):
        self.settings.setValue("led_ring/brightness", value)

    def _apply(self, owner=None):
        if self._limit is None or self.applying or self._captures - {owner}:
            return
        color = self.color.red(), self.color.green(), self.color.blue()
        brightness = self.brightness.value()
        self._pending = self.color.name().upper(), brightness
        self._refresh()
        self.apply_requested.emit(color, brightness)

    @Slot(object, str)
    def _connection_changed(self, limit, message):
        self._limit = limit
        self._connection_message = message
        if limit is None:
            self._applied = None
        else:
            self.brightness.setMaximum(limit)
        self._refresh()

    @Slot(str)
    def _apply_finished(self, error):
        if error:
            self._applied = None
            self._connection_message = error
        else:
            self._applied = self._pending
        self._pending = None
        self._refresh()

    def _refresh(self):
        connected = self._limit is not None
        editable = connected and not self.applying and not self._captures
        for widget in (self.color_btn, self.brightness, self.apply_btn):
            widget.setEnabled(editable)
        if self.applying:
            message = "Applying LED ring setting…"
        elif not connected:
            message = self._connection_message
        elif self._captures:
            message = "LED ring settings locked during automated capture."
        elif self._applied is None:
            message = f"LED ring connected. Choose a setting and click Apply (maximum {self._limit}%)."
        else:
            color, brightness = self._applied
            message = f"LED ring applied {color} at {brightness}%." if brightness else "LED ring off."
        self.status.setText(message)
