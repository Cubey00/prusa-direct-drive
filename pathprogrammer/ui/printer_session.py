"""The guided Camera XY tab's own printer connection: opened before homing, kept until the run is over.

On macOS opening the USB port can restart the printer, and then homing and Z are lost. 2026-12-16: all
three restarts came at an open within a minute of moves on the printer's own screen. So the port opens
before the operator homes, and homing, centring, jogging and the test all use that one connection
(gantry_controls.keep_link_open), in this process: the calibrator would need an open of its own."""
import math
import threading

from PySide6.QtCore import QObject, QTimer, Signal

import gantry_controls as gc
from machine_settings import SETTINGS

CHECK_MS = 500              # how often the idle link is read and checked
JOG_XY_FEED, JOG_Z_FEED = 300, 120      # mm/min, as in Printer Controls
LOST = "The printer's USB connection was lost; it may have restarted."


def jog_refusal(position, axis, distance, lowest_z, printer):
    """Why a jog from `position` must not run, or None. There is no load cell data on this
    connection, so the bed never comes higher than the photo height of the test."""
    index = "xyz".index(axis)
    target = position[index] + distance
    if axis == "z":
        if distance < 0 and lowest_z is None:
            return "Bed up refused: fill in the photo height first."
        if distance < 0 and target < lowest_z - 0.001:
            return (f"Bed up refused: the photos are taken at Z {lowest_z:g}, and the bed may not come higher "
                    f"(now Z {position[2]:.2f}).")
        low, high = 0, printer.z_max
    else:
        low, high = printer.travel[index]
    # Moving back into the travel is always allowed: homing ends on its edge.
    if (distance < 0 and target < low - 0.001) or (distance > 0 and target > high + 0.001):
        return f"{axis.upper()} {target:.1f} is outside the printer's travel ({low:g}–{high:g} mm)."
    return None


class PrinterSession(QObject):
    """One short task at a time in a thread; signals arrive in the GUI thread."""
    changed = Signal()
    opened = Signal(tuple)              # the position the printer reports
    failed = Signal(str)                # connecting failed, or the link was lost: homing cannot be trusted
    message = Signal(str)
    _done = Signal(object, object, object)      # handler, result, error

    def __init__(self, parent=None):
        super().__init__(parent)
        self.in_use = lambda: False     # a run owns the link: it reads and handles a lost link itself
        self.task = None                # "connect", "hold" or "jog"
        self._thread = self._link = None
        self._cancel = threading.Event()
        self._was_connected = False
        self._done.connect(self._finish)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(CHECK_MS)

    @property
    def connected(self):
        """Open and kept: also when the Camera focus tab opened it."""
        return gc.link_kept_open() and gc._connected()

    @property
    def busy(self):
        return self.task is not None

    def _run(self, task, work, handler):
        if self.busy:
            return
        self.task = task
        self._cancel.clear()
        self._link = gc._ser            # a command on a dead link can reopen the port by itself

        def target():
            try:
                result, error = work(), None
            except Exception as exc:    # noqa: BLE001 - shown in the tab
                result, error = None, exc
            self._done.emit(handler, result, error)

        self._thread = threading.Thread(target=target, name=f"camera-xy-{task}", daemon=True)
        self._thread.start()
        self.changed.emit()

    def _finish(self, handler, result, error):
        task, self.task = self.task, None
        lost = not self.connected or (task != "connect" and gc._ser is not self._link)
        self._was_connected = not lost
        if lost or (error is not None and task != "jog"):
            gc.release_kept_link("the guided Camera XY connection failed")
            self._was_connected = False
            self.failed.emit(LOST if error is None or task == "jog" else str(error))
        elif error is not None:
            self.message.emit("Move stopped." if isinstance(error, InterruptedError) else str(error))
        else:
            handler(result)
        self.changed.emit()

    @staticmethod
    def _hold_motors():
        """Keep X/Y powered while someone centres the camera: after 2 idle minutes they lose their home."""
        gc.send_gcode(f"M84 S{gc.XY_HOLD_S}")
        return gc.read_position()

    def connect_printer(self):
        def work():
            gc.keep_link_open()
            gc.connect()
            return self._hold_motors()
        self._run("connect", work, self.opened.emit)

    def hold(self):
        self._run("hold", self._hold_motors, self.opened.emit)

    def disconnect_printer(self):
        if not self.busy:
            gc.release_kept_link("disconnected in the guided Camera XY tab")
            self._was_connected = False
            self.changed.emit()

    def jog(self, axis, distance, lowest_z):
        if not self.connected:
            return

        def work():
            delta = {f"d{axis}": distance}
            before = gc.read_position(cancel=self._cancel)
            refusal = jog_refusal(before, axis, distance, lowest_z, SETTINGS.printer)
            if refusal:
                raise gc.PrinterError(refusal)
            try:
                gc.move_relative(**delta, XYfeed=JOG_XY_FEED, Zfeed=JOG_Z_FEED, label="centring the camera",
                                 precision=3, cancel=self._cancel)
            except InterruptedError:
                gc.motionstop()         # back in step with the printer's replies
                raise
            after = gc.read_position()
            index = "xyz".index(axis)
            if math.isclose(before[index], after[index], abs_tol=0.001):
                raise gc.PrinterError(f"No {axis.upper()} movement reported. Check homing.")
            return after
        self._run("jog", work, lambda at: self.message.emit("X {:.2f}  Y {:.2f}  Z {:.2f}".format(*at)))

    def stop(self):
        if self.task == "jog":
            self._cancel.set()
            gc._quickstop()

    def check(self):
        """The timer: while nothing else uses the link, read what the printer says and notice a restart."""
        if self.busy or self.in_use():
            return
        if self.connected:
            self._was_connected = True
            if not gc.check_idle_link():
                gc.release_kept_link("the printer is gone")
                self._was_connected = False
                self.failed.emit(LOST)
                self.changed.emit()
        elif self._was_connected:       # closed elsewhere: the calibrator, a print or the end of a failed run
            self._was_connected = False
            self.changed.emit()

    def shutdown(self):
        self._timer.stop()
        self.stop()
        if self._thread is not None:
            self._thread.join(timeout=6)
