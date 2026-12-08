"""Printer activity: the ONE place that says what the printer and the app are doing right now.

Three lines and a log:
  - Printer now: what the USB link (the hidden calibrator) is busy with, live, with how long and the
    last G-code sent (IPC "activity", from gantry_controls.activity); "idle" when nothing.
  - Print job: the PrusaLink state of the printer (printing, finished, not reachable...).
  - Last message: the newest message of Measure, the procedure, the sequences and the calibration.
  - Log: every message with its time (newest at the bottom), so you can read back what happened.
"""
import time
from datetime import datetime

from PySide6.QtCore import QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QGroupBox, QLabel, QPlainTextEdit, QVBoxLayout

COLORS = {"info": "#64748b", "ok": "#16a34a", "busy": "#2563eb", "error": "#c00000"}
LOG_LINES = 1000


class ActivityPanel(QGroupBox):
    def __init__(self, parent=None):
        super().__init__("Printer activity", parent)
        self.now_label = QLabel("Printer now: not connected over USB")
        self.now_label.setWordWrap(True)
        self.now_label.setStyleSheet("font-weight: bold; color: #1e293b;")
        self.job_label = QLabel("Print job: -")
        self.job_label.setWordWrap(True)
        self.job_label.setStyleSheet("font-weight: normal; color: #334155;")
        self.message_label = QLabel("")
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet("font-weight: normal; color: #64748b;")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_LINES)
        self.log.setMinimumHeight(110)
        self.log.setStyleSheet("font-family: Consolas, Menlo, monospace; font-size: 11px; font-weight: normal;")
        lay = QVBoxLayout(self)
        lay.addWidget(self.now_label)
        lay.addWidget(self.job_label)
        lay.addWidget(self.message_label)
        lay.addWidget(self.log, 1)
        self._activity = ("", "", None)          # label, last command, since (monotonic)
        self._last_logged = None
        self._last_job = None
        self._linked = False                     # the calibrator (USB link) is running
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._show_activity)
        self._tick.start()

    # ---------------- input ----------------
    def set_printer_activity(self, label, command=""):
        """What the USB link does now ("" = idle); from the calibrator's IPC 'activity'."""
        label = str(label or "")
        self._linked = True
        if label != self._activity[0]:
            self._activity = (label, str(command or ""), time.monotonic() if label else None)
            if label:
                self._append("Printer", label)
        else:
            self._activity = (label, str(command or ""), self._activity[2])
        self._show_activity()

    def set_linked(self, on):
        """The calibrator said hello (on) or bye (off)."""
        self._linked = bool(on)
        if not on:
            self._activity = ("", "", None)
            self._append("Printer", "USB link closed")
        self._show_activity()

    def set_job(self, text):
        """The PrusaLink line (print state); logged when it changes in more than the numbers."""
        text = str(text or "").strip()
        self.job_label.setText(f"Print job: {text or '-'}")
        key = "".join(c for c in text if not c.isdigit())       # progress / time left: no new log line
        if text and key != self._last_job:
            self._last_job = key
            self._append("Print job", text)

    def report(self, source, text, level="info"):
        """A status message from any part of the app."""
        text = str(text or "").strip()
        if not text:
            return
        self.message_label.setStyleSheet(f"font-weight: normal; color: {COLORS.get(level, COLORS['info'])};")
        self.message_label.setText(f"{source}: {text}")
        self._append(source, text, level)

    # ---------------- output ----------------
    def _show_activity(self):
        label, command, since = self._activity
        if not label:
            self.now_label.setText("Printer now: idle (standing still)" if self._linked
                                   else "Printer now: not connected over USB")
            return
        took = f" for {time.monotonic() - since:.0f} s" if since is not None else ""
        last = f" - last command: {command}" if command else ""
        self.now_label.setText(f"Printer now: {label}{took}{last}")

    def _append(self, source, text, level="info"):
        line = f"{source}: {text}"
        if line == self._last_logged:
            return
        self._last_logged = line
        mark = {"error": "!! ", "ok": "ok "}.get(level, "   ")
        self.log.appendPlainText(f"[{datetime.now():%H:%M:%S}] {mark}{line}")
        self.log.moveCursor(QTextCursor.End)

    def text(self):
        """Everything shown (for tests)."""
        return "\n".join((self.now_label.text(), self.job_label.text(), self.message_label.text(),
                          self.log.toPlainText()))
