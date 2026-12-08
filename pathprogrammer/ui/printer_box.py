"""Upload and follow prints over PrusaLink, with an optional post-print USB bed command."""
import math
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from time import time
from urllib.parse import urlsplit

from PySide6.QtCore import QSettings, Qt, QTimer, Signal
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QVBoxLayout)

from machine_settings import SETTINGS
from printer_watch import PrusaLinkLog
from prusalink import PrusaLink, PrusaLinkConnectionError, PrusaLinkError, fmt_duration, safe_name
from .style import GO, GO_DARK, action_button

POLL_MS = 2000              # while the printer answers
POLL_OFFLINE_MS = 3000      # after it didn't: retried often, so it connects soon after it is plugged in
BED_HOLD_FRESH_S = 15       # a long polling gap or computer sleep must never cause a delayed reheat

# The team's fixed printer cable configuration, documented in docs/connecting-the-printer.md.
DIRECT_PRINTER_IP = "192.168.50.2"
DIRECT_LAPTOP_IP = "192.168.50.1"
DIRECT_PREFIX_LENGTH = 24

STATE_COLORS = {"PRINTING": "#2d7be5", "PAUSED": "#b36b00", "FINISHED": "#1b7a1b", "STOPPED": "#b36b00",
                "ERROR": "#c00000", "ATTENTION": "#c00000", "BUSY": "#b36b00"}


@dataclass
class BedHold:
    filename: str
    job_id: int | None = None
    target: float | None = None


def printer_host(settings):
    """Address saved in 'Printer settings...', else the one in machine_settings.toml [prusalink]."""
    return settings.value("printer/host", "") or SETTINGS.prusalink.host


def printer_user(settings):
    return settings.value("printer/user", "") or SETTINGS.prusalink.user


def has_login(settings):
    return bool(settings.value("printer/password", "") or settings.value("printer/api_key", ""))


def link_from_settings(settings):
    return PrusaLink(printer_host(settings), password=settings.value("printer/password", "") or None,
                     user=printer_user(settings), api_key=settings.value("printer/api_key", "") or None)


def _has_direct_link_address():
    return any(
        entry.ip().toString() == DIRECT_LAPTOP_IP and entry.prefixLength() == DIRECT_PREFIX_LENGTH
        for interface in QNetworkInterface.allInterfaces()
        if interface.flags() & QNetworkInterface.InterfaceFlag.IsUp
        for entry in interface.addressEntries()
    )


class PrinterDialog(QDialog):
    """Address and login of the printer's PrusaLink, with a connection test."""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Printer (PrusaLink)")
        self.settings = settings
        self.host = QLineEdit(printer_host(settings))
        self.host.setPlaceholderText(SETTINGS.prusalink.host)
        self.user = QLineEdit(printer_user(settings))
        self.password = QLineEdit(settings.value("printer/password", ""))
        self.password.setEchoMode(QLineEdit.Password)
        self.api_key = QLineEdit(settings.value("printer/api_key", ""))
        self.api_key.setPlaceholderText("only if the printer shows an API key instead")
        self.api_key.setEchoMode(QLineEdit.Password)
        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        test = QPushButton("Test connection")
        test.clicked.connect(self.test)

        form = QFormLayout()
        form.addRow("Address (IP)", self.host)
        form.addRow("User", self.user)
        form.addRow("Password", self.password)
        form.addRow("API key", self.api_key)
        hint = QLabel("Address and user come from machine_settings.toml [prusalink]; only the "
                      "password is needed (printer: Settings > Network > PrusaLink). It is saved on "
                      "this computer only, not in the repository.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(test)
        lay.addWidget(self.result_label)
        lay.addWidget(buttons)

    def _link(self):
        return PrusaLink(self.host.text(), password=self.password.text() or None,
                         user=self.user.text() or SETTINGS.prusalink.user,
                         api_key=self.api_key.text() or None)

    def test(self):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            link = self._link()
            st = link.status()
            self.result_label.setStyleSheet("color: #1b7a1b;")
            self.result_label.setText(f"Connected: printer is {st.state}")
        except PrusaLinkError as e:
            self.result_label.setStyleSheet("color: #c00000;")
            message = str(e)
            if (isinstance(e, PrusaLinkConnectionError) and sys.platform == "darwin"
                    and urlsplit(link.base).hostname == DIRECT_PRINTER_IP and not _has_direct_link_address()):
                message = (
                    f"{message}\n\n"
                    "For the direct printer cable, connect the USB Ethernet adapter. In System Settings > "
                    "Network > USB Ethernet > Details > TCP/IP, set Configure IPv4 to Manually. "
                    f"Use {DIRECT_LAPTOP_IP}, subnet mask 255.255.255.0, and leave Router blank. "
                    "See docs/connecting-the-printer.md."
                )
            self.result_label.setText(message)
        finally:
            QApplication.restoreOverrideCursor()

    def save(self):
        for key, w in (("host", self.host), ("user", self.user), ("password", self.password),
                       ("api_key", self.api_key)):
            self.settings.setValue(f"printer/{key}", w.text().strip())
        self.accept()


class EchoLabel(QLabel):
    """A label that also says (textSet) what it was given: the Printer activity box shows it."""
    textSet = Signal(str)

    def setText(self, text):
        super().setText(text)
        self.textSet.emit(text)


class PrinterBox(QGroupBox):
    statusReady = Signal(object)    # PrintStatus, from a background thread
    pollFailed = Signal(str)
    actionDone = Signal(str)        # message after upload/stop/pause/resume
    actionFailed = Signal(str)
    bedHoldDone = Signal(str)
    bedHoldFailed = Signal(str)
    printUploaded = Signal(bool, str)  # after print_plate: upload ok?, message ('Print and measure')

    def __init__(self, plate_source, settings=None, parent=None):
        """plate_source() -> (gcode Path or None, label) of the plate selected in the Print plates box."""
        super().__init__("Printer (PrusaLink)", parent)
        self.settings = settings or QSettings("TUDelft", "pathprogrammer")
        self.plate_source = plate_source
        self.status = None
        self._status_at = 0.0
        self._polling = self._busy = self._finished_note = False
        self._bed_hold = None
        self._bed_hold_note = ""
        self._closing = threading.Event()
        self.hardware_busy = False
        self.finished_at = None           # time() when this app saw a print finish (sensor pickup)
        self.before_print = None          # before_print(start) e.g. parks the head; start() uploads
        self._uploading = False
        self.sequence_active = False      # 'Print and measure' under way (set by the main window)

        self.settings_btn = QPushButton("Printer settings...")
        self.print_btn = QPushButton("Print this plate")
        action_button(self.print_btn, GO, GO_DARK)
        self.print_measure_btn = QPushButton("Print and measure")
        action_button(self.print_measure_btn, GO, GO_DARK)
        self.print_measure_btn.setToolTip("Print this plate, then pick up the sensor head (no homing), go to "
                                          "the first part and run the whole measuring procedure as set in "
                                          "Measure; a phone notification (ntfy) when it is done")
        self.home_measure_btn = QPushButton("Home and measure")
        action_button(self.home_measure_btn, GO, GO_DARK)
        self.home_measure_btn.setToolTip("No print: for a plate that is already on the bed. Homes all axes "
                                         "safely (head right of the sensor holder first), picks up the sensor "
                                         "head, calibrates on the three cones and runs the whole measuring "
                                         "procedure as set in Measure; a phone notification (ntfy) at the end")
        self.home_sequence_active = False     # 'Home and measure' under way (set by the main window)
        self.notify_btn = QPushButton("Notifications...")
        self.notify_btn.setToolTip("ntfy topic for the phone notification of 'Print and measure'")
        self.keep_bed = QCheckBox("Keep bed warm after printing")
        self.keep_bed.setChecked(self.settings.value("printer/keep_bed", False, type=bool))
        self.keep_bed.setToolTip("For plates started here, restore the print's bed target once over USB. "
                                 "The printer's normal heater timeout still applies.")
        self.rehome_after_pickup = QCheckBox("Home X/Y after the sensor pickup")
        self.rehome_after_pickup.setChecked(self.settings.value("printer/rehome_after_pickup", True, type=bool))
        self.rehome_after_pickup.setToolTip("Print and measure / Home and measure: home X and Y again right "
                                            "after the sensor pickup (bed down, head right of the holder "
                                            "first), because the pickup can shift the head a little. Off: "
                                            "go straight on to the calibration.")
        # the measuring procedure (also 'Do whole measuring procedure'): after the deepest press of a
        # part, slide the pressed sensor sideways in +X, -X, +Y, -Y (back to the middle after each)
        self.slide_after = QCheckBox("Slide after deepest touch")
        self.slide_after.setChecked(self.settings.value("measure/slide_on", True, type=bool))
        self.slide_mm = QDoubleSpinBox()
        self.slide_mm.setRange(0.1, 5.0)
        self.slide_mm.setDecimals(2)
        self.slide_mm.setSingleStep(0.1)
        self.slide_mm.setSuffix(" mm")
        try:
            self.slide_mm.setValue(float(self.settings.value("measure/slide_mm", 1.0)))
        except (TypeError, ValueError):
            self.slide_mm.setValue(1.0)
        tip = ("Measuring procedure (Print and measure, Home and measure, Do whole measuring procedure): "
               "after the deepest press of every part, slide the pressed sensor this far in +X, -X, +Y "
               "and -Y, a photo after each slide (the direction is in the file name), back to the middle "
               "after each. Z stays where it is.")
        self.slide_after.setToolTip(tip)
        self.slide_mm.setToolTip(tip)
        self.slide_mm.setEnabled(self.slide_after.isChecked())
        self.state_label = EchoLabel("")
        self.state_label.setWordWrap(True)
        self.link_dot = QLabel("")
        self.link_dot.setStyleSheet("font-weight: normal;")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet("color: gray;")
        self.pause_btn = QPushButton("Pause")
        self.stop_btn = QPushButton("Stop print")

        g = QGridLayout(self)
        g.addWidget(self.print_btn, 0, 0)
        g.addWidget(self.print_measure_btn, 0, 1)
        g.addWidget(self.home_measure_btn, 1, 1)
        g.addWidget(self.link_dot, 2, 0)
        g.addWidget(self.settings_btn, 2, 1)
        g.addWidget(self.state_label, 3, 0, 1, 2)
        g.addWidget(self.progress, 4, 0, 1, 2)
        g.addWidget(self.detail_label, 5, 0, 1, 2)
        g.addWidget(self.pause_btn, 6, 0)
        g.addWidget(self.stop_btn, 6, 1)
        g.addWidget(self.keep_bed, 7, 0)
        g.addWidget(self.notify_btn, 7, 1)
        g.addWidget(self.rehome_after_pickup, 8, 0, 1, 2)
        slide_row = QHBoxLayout()
        slide_row.addWidget(self.slide_after)
        slide_row.addWidget(self.slide_mm)
        slide_row.addStretch()
        g.addLayout(slide_row, 9, 0, 1, 2)

        self.settings_btn.clicked.connect(self.open_settings)
        self.notify_btn.clicked.connect(self.open_notifications)
        self.print_btn.clicked.connect(self.print_plate)
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.stop_btn.clicked.connect(self.stop_print)
        self.keep_bed.toggled.connect(self._set_keep_bed)
        self.rehome_after_pickup.toggled.connect(
            lambda on: self.settings.setValue("printer/rehome_after_pickup", on))
        self.slide_after.toggled.connect(lambda on: (self.settings.setValue("measure/slide_on", on),
                                                     self.slide_mm.setEnabled(on and self.slide_after.isEnabled())))
        self.slide_mm.valueChanged.connect(lambda v: self.settings.setValue("measure/slide_mm", v))
        self.statusReady.connect(self._on_status)
        self.pollFailed.connect(self._on_poll_failed)
        self.actionDone.connect(self._on_action_done)
        self.actionFailed.connect(self._on_action_failed)
        self.bedHoldDone.connect(self._on_bed_hold_done)
        self.bedHoldFailed.connect(self._on_bed_hold_failed)

        self._link_log = PrusaLinkLog()   # state changes / outages into the serial log (restarts)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self._restart_polling()

    # ---------------- state ----------------
    def configured(self):
        """Address (saved or from machine_settings.toml) and a password or API key."""
        return bool(printer_host(self.settings)) and has_login(self.settings)

    def _restart_polling(self):
        self.status = None
        self._bed_hold = None
        self._bed_hold_note = ""
        if self.configured():
            self.state_label.setStyleSheet("")
            self.state_label.setText(f"Connecting to {printer_host(self.settings)} ...")
            self.timer.start(POLL_MS)
            self.poll()
        else:
            self.timer.stop()
            self._set_dot(None)
            self.state_label.setStyleSheet("color: #b36b00;")
            self.state_label.setText(f"Printer {printer_host(self.settings)}: enter the PrusaLink "
                                     "password once with 'Printer settings...'")
        self.refresh()

    def refresh(self):
        """Enable the buttons that make sense now."""
        st, busy = self.status, self._busy or self.hardware_busy
        gcode, _ = self.plate_source()
        self.settings_btn.setEnabled(not self._busy)
        self.keep_bed.setEnabled(not self._busy)
        can_print = bool(gcode) and st is not None and st.can_start and not busy
        self.print_btn.setEnabled(can_print and not self.sequence_active)
        self.print_btn.setToolTip("" if gcode else "Select a sliced plate in the Print plates box")
        # while 'Print and measure' runs this button cancels it, so it stays usable
        home_seq = self.sequence_active and self.home_sequence_active
        print_seq = self.sequence_active and not self.home_sequence_active
        self.print_measure_btn.setEnabled(print_seq or (can_print and not self.sequence_active))
        self.print_measure_btn.setText("Cancel print and measure" if print_seq else "Print and measure")
        # no print: only not while the printer prints (the head is busy then)
        printing = st is not None and st.state in ("PRINTING", "PAUSED")
        self.home_measure_btn.setEnabled(home_seq or not (self.sequence_active or printing or self._busy))
        self.home_measure_btn.setText("Cancel home and measure" if home_seq else "Home and measure")
        has_job = st is not None and st.job_id is not None and st.state in ("PRINTING", "PAUSED")
        self.pause_btn.setEnabled(has_job and not busy)
        self.pause_btn.setText("Resume" if st is not None and st.state == "PAUSED" else "Pause")
        self.stop_btn.setEnabled(has_job and not busy)
        self.progress.setVisible(st is not None and st.progress is not None)

    def _set_dot(self, connected):
        """Connection indicator: True connected, False searching, None no login saved."""
        text, color = {True: ("● Connected", "#16a34a"),
                       False: ("○ Not connected, retrying automatically", "#b45309"),
                       None: ("○ No login saved", "#64748b")}[connected]
        self.link_dot.setText(text)
        self.link_dot.setStyleSheet(f"color: {color}; font-weight: normal;")

    # ---------------- polling ----------------
    def _run(self, work, ok_signal, fail_signal):
        def emit(signal, value):
            try:
                signal.emit(value)
            except RuntimeError:                       # the box was closed while the call ran
                pass

        def target():
            try:
                emit(ok_signal, work())
            except PrusaLinkError as e:
                emit(fail_signal, str(e))
            except Exception as e:                     # never let a thread die silently
                emit(fail_signal, f"{type(e).__name__}: {e}")
        threading.Thread(target=target, daemon=True).start()

    def poll(self):
        if self._closing.is_set() or self._polling or not self.configured():
            return
        self._polling = True
        try:
            link = link_from_settings(self.settings)
        except PrusaLinkError as e:
            self._polling = False
            self._on_poll_failed(str(e))
            return
        self._run(link.status, self.statusReady, self.pollFailed)

    def _on_status(self, st):
        self._polling = False
        was = self.status
        now = time()
        recent = 0 <= now - self._status_at <= BED_HOLD_FRESH_S
        self._status_at = now
        self.status = st
        self._link_log.status(st.state, st.message)
        self._set_dot(True)
        if self.timer.interval() != POLL_MS:
            self.timer.setInterval(POLL_MS)
        text = f"Printer: <b>{st.state}</b>"
        if st.file:
            text += f" &nbsp; {st.file}"
        if st.message and st.state not in ("IDLE", "PRINTING", "FINISHED"):
            import html
            text += f"<br>The printer says: {html.escape(st.message)}"
        if was is not None and was.state == "PRINTING" and st.state == "FINISHED":
            self._finished_note = True
            self.finished_at = now
        elif st.state != "FINISHED":
            self._finished_note = False
        if self._finished_note:
            text += "<br>Print finished: take the plate off before the next one."
        self.state_label.setStyleSheet(f"color: {STATE_COLORS.get(st.state, '#1a1a1a')};")
        self.state_label.setText(text)
        if st.progress is not None:
            self.progress.setValue(int(round(st.progress)))
        self._watch_bed_hold(st, was if recent else None)
        self._show_details()
        self.refresh()

    def _show_details(self):
        st = self.status
        parts = []
        if st is not None:
            if st.time_printing is not None:
                parts.append(f"printing {fmt_duration(st.time_printing)}")
            if st.time_remaining is not None and st.state in ("PRINTING", "PAUSED"):
                parts.append(f"about {fmt_duration(st.time_remaining)} left")
            if st.temp_nozzle is not None:
                parts.append(f"nozzle {st.temp_nozzle:.0f} C, bed {st.temp_bed or 0:.0f} C")
        self.detail_label.setText("\n".join(filter(None, (", ".join(parts), self._bed_hold_note))))

    def _on_poll_failed(self, message):
        self._polling = False
        self._link_log.failed(message)
        self.status = None
        self._set_dot(False)
        self.timer.setInterval(POLL_OFFLINE_MS)
        self.state_label.setStyleSheet("color: #c00000;")
        self.state_label.setText(f"Printer not reachable: {message}")
        self._show_details()
        self.refresh()

    # ---------------- post-print bed heating ----------------
    def _set_keep_bed(self, enabled):
        self.settings.setValue("printer/keep_bed", enabled)
        if not enabled:
            self._bed_hold = None

    def _watch_bed_hold(self, st, previous):
        hold = self._bed_hold
        if hold is None:
            return
        if st.state == "FINISHED" and hold.job_id is not None:
            # Buddy can omit the job ID in FINISHED. Consume the request before sending anything.
            self._bed_hold = None
            if previous is None or not previous.active or st.job_id not in (None, hold.job_id):
                self._bed_hold_note = "Bed hold skipped: the print finish could not be confirmed."
            elif hold.target is None:
                self._bed_hold_note = "Bed hold skipped: no heated bed target was reported during printing."
            elif self.hardware_busy or self._busy:
                self._bed_hold_note = "Bed hold skipped: the printer is in use."
            else:
                self._restore_bed_target(hold)
            return
        stopped = st.state == "STOPPED" and (previous is None or previous.state != "STOPPED")
        if stopped or st.state == "ERROR" or (hold.job_id is not None and not st.active):
            self._bed_hold = None
            return
        if not st.active or st.job_id is None:
            return
        if hold.job_id is None:
            if st.state not in ("PRINTING", "PAUSED") or not st.file:
                return
            if st.file.casefold() != hold.filename.casefold():
                self._bed_hold = None
                return
            hold.job_id = st.job_id
        elif st.job_id != hold.job_id:
            self._bed_hold = None
            return
        target = st.target_bed
        if st.state == "PRINTING" and isinstance(target, (int, float)) and 0 < target < math.inf:
            hold.target = target

    def _restore_bed_target(self, hold):
        link = link_from_settings(self.settings)
        finished_at = self._status_at

        def check_finished():
            st = link.status()
            if not 0 <= time() - finished_at <= BED_HOLD_FRESH_S:
                raise PrusaLinkError("the printer's finish status is too old")
            if st.state != "FINISHED" or st.job_id not in (None, hold.job_id):
                raise PrusaLinkError("the printer is no longer on the finished job")
            if st.target_bed != 0:
                raise PrusaLinkError("the printer's bed target is already set or unavailable")

        def work():
            from gantry_controls import send_gcode_with_temporary_connection
            # A single M140 sets the bed only. Further commands could restart the heater timeout.
            send_gcode_with_temporary_connection(f"M140 S{hold.target:g}", check_finished, cancel=self._closing)
            return f"Bed target restored to {hold.target:g} °C."

        self._busy = True
        self._bed_hold_note = "Restoring the bed target over USB…"
        self._run(work, self.bedHoldDone, self.bedHoldFailed)

    def _on_bed_hold_done(self, message):
        self._busy = False
        self._bed_hold_note = message
        self._show_details()
        self.refresh()

    def _on_bed_hold_failed(self, message):
        self._on_bed_hold_done(f"Bed hold skipped: {message}")

    # ---------------- actions ----------------
    def _action(self, work, busy_text):
        if self.hardware_busy:
            QMessageBox.warning(self, "Printer in use", "An optical scan owns the printer.")
            return
        try:
            link = link_from_settings(self.settings)
        except PrusaLinkError as e:
            QMessageBox.warning(self, "Printer", str(e))
            return
        self._busy = True
        self.state_label.setText(busy_text)
        self.refresh()
        def exclusive_action():
            from device_session import DeviceLease
            import gantry_controls       # a USB port kept open for Focus-Field holds the printer lease
            gantry_controls.release_kept_link("a PrusaLink action")
            with DeviceLease("printer"):
                return work(link)
        self._run(exclusive_action, self.actionDone, self.actionFailed)
        return True

    def print_plate(self):
        """Asks, then (after before_print) uploads and starts the selected plate. Returns False when
        nothing will happen (no plate, or the user said no); else printUploaded follows."""
        gcode, label = self.plate_source()
        if not gcode:
            return False
        gcode = Path(gcode)
        import dock
        dock_state = dock.state()
        on_head = dock_state == dock.ON_HEAD
        k1 = SETTINGS.dock.keepout_x[1]
        msg = (f"Print {label} on the printer now?\n\n"
               "- The bed is empty and the sheet is clean.\n"
               "- The tactile sensor hangs in its holder, NOT on the head"
               + (" (the app thinks it is still on the head: hang it back by hand first)" if on_head else
                  " (the app does not know where it is: look and make sure)" if dock_state == dock.UNKNOWN
                  else "")
               + ".\n"
               f"- The head is right of the holder (X > {k1:g}). The printer's homing always moves Y "
               "towards the door first, at whatever X the head is, and in front of the holder it "
               "would hit it. If the app knows where the head is, it first moves it right along the "
               "door itself, then back, and only then starts the print.\n\n"
               "Stay at the printer during the start.")
        if QMessageBox.question(self, "Print this plate", msg) != QMessageBox.Yes:
            return False
        if dock_state != dock.IN_HOLDER:
            try:
                dock.set_sensor_on_head(False, "confirmed in the holder before printing")
            except dock.DockStateError as e:
                QMessageBox.critical(self, "Print this plate", f"{e}\n\nThe print did not start.")
                return False
        remote_name = f"{gcode.parent.name}_{gcode.name}"

        def start():
            started = self._action(lambda link: f"Uploaded {link.upload(gcode, remote_name)}; the printer starts "
                                                 "it now.", f"Uploading {gcode.name} ...")
            if started:
                self._uploading = True
                self._bed_hold_note = ""
                self._bed_hold = BedHold(safe_name(remote_name)) if self.keep_bed.isChecked() else None
            else:
                self.printUploaded.emit(False, "The upload did not start.")
        if self.before_print is not None:
            self.before_print(start)
        else:
            start()
        return True

    def toggle_pause(self):
        st = self.status
        if st is None or st.job_id is None:
            return
        if st.state == "PAUSED":
            self._action(lambda link: (link.resume(st.job_id), "Resumed")[1], "Resuming ...")
        else:
            self._action(lambda link: (link.pause(st.job_id), "Paused")[1], "Pausing ...")

    def stop_print(self):
        st = self.status
        if st is None or st.job_id is None:
            return
        if QMessageBox.question(self, "Stop print",
                                f"Stop the running print{f' ({st.file})' if st.file else ''}? "
                                "It cannot be resumed.") != QMessageBox.Yes:
            return
        self._bed_hold = None
        self._action(lambda link: (link.stop(st.job_id), "Print stopped")[1], "Stopping ...")

    def _on_action_done(self, message):
        self._busy = False
        if self._uploading:
            self._uploading = False
            self.printUploaded.emit(True, message)
        self.state_label.setStyleSheet("")
        self.state_label.setText(message)
        self.refresh()
        self.poll()

    def _on_action_failed(self, message):
        self._busy = False
        self._bed_hold = None
        if self._uploading:
            self._uploading = False
            self.printUploaded.emit(False, message)
        self.refresh()
        QMessageBox.warning(self, "Printer", message)
        self.poll()

    def slide_setting(self):
        """Slide distance (mm) for the measuring procedure, or None when switched off."""
        return float(self.slide_mm.value()) if self.slide_after.isChecked() else None

    def set_slide_locked(self, locked):
        self.slide_after.setEnabled(not locked)
        self.slide_mm.setEnabled(not locked and self.slide_after.isChecked())

    def open_notifications(self):
        from .notify_dialog import NotifyDialog
        NotifyDialog(self.settings, self).exec()

    def open_settings(self):
        if PrinterDialog(self.settings, self).exec() == QDialog.Accepted:
            self._restart_polling()

    def shutdown(self):
        self._closing.set()
        self._bed_hold = None
        self.timer.stop()
