"""Background logging to find out when and how the printer restarts (2026-12-08: it restarted twice
during Focus-Field work while the app only read the position, and nothing showed when).

Both watchers write into the serial log (gantry_controls.SERIAL_LOG), next to the serial traffic:
- `UsbWatch`: polls the USB ports every USB_POLL_S and logs when the printer's port appears or
  disappears, also while nothing talks to the printer. A restart drops the USB port for ~10-20 s.
- `PrusaLinkLog`: fed by the Printer box's PrusaLink polls; logs state changes and when PrusaLink
  stops / starts answering. A restart also drops the network for a while.
USB gone AND PrusaLink gone at the same time = the printer restarted (or lost power); only USB gone
= the cable / the laptop's USB; only PrusaLink gone = the network cable.
Nothing starts at import time."""
import threading
import time

USB_POLL_S = 1.0


def _default_log(direction, text):
    import gantry_controls as gc
    gc.serial_log(direction, text)


def _prusa_ports():
    import gantry_controls as gc
    from serial.tools import list_ports
    return [p for p in list_ports.comports() if p.vid == gc.PRUSA_VID]


def _describe(port):
    serial_no = getattr(port, "serial_number", None)
    return port.device + (f" (serial {serial_no})" if serial_no else "")


class UsbWatch:
    """Logs every change in which Prusa USB ports are present. `check()` is one poll (tests call it
    directly); `start()` runs it every `interval` s in a daemon thread until `stop()`."""

    def __init__(self, ports=_prusa_ports, log=_default_log, clock=time.monotonic, interval=USB_POLL_S):
        self._ports, self._log, self._clock, self.interval = ports, log, clock, interval
        self._present = None          # {device: (description, since)}; None = not checked yet
        self._gone_since = None
        self._failed = False
        self._stop = threading.Event()
        self._thread = None

    def check(self):
        now = self._clock()
        try:
            ports = {p.device: _describe(p) for p in self._ports()}
        except Exception as e:        # noqa: BLE001 - the watch never breaks the app
            if not self._failed:
                self._log("!", f"USB watch: could not list the USB ports: {type(e).__name__}: {e}")
                self._failed = True
            return
        self._failed = False
        if self._present is None:
            self._present = {d: (text, now) for d, text in ports.items()}
            self._log("*", "USB watch started: " + (", ".join(ports.values()) if ports
                                                    else "no Prusa printer on USB"))
            if not ports:
                self._gone_since = now
            return
        for device in list(self._present):
            if device not in ports:
                text, since = self._present.pop(device)
                self._log("*", f"USB printer DISCONNECTED: {text} (it was there for {now - since:.0f} s)")
        for device, text in ports.items():
            if device not in self._present:
                gone = (f" (USB was gone for {now - self._gone_since:.1f} s)"
                        if self._gone_since is not None else "")
                self._present[device] = (text, now)
                self._log("*", f"USB printer CONNECTED: {text}{gone}")
        if self._present:
            self._gone_since = None
        elif self._gone_since is None:
            self._gone_since = now

    def _run(self):
        while not self._stop.is_set():
            self.check()
            self._stop.wait(self.interval)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="usb-watch", daemon=True)
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()


class PrusaLinkLog:
    """Logs only changes: the printer state, and PrusaLink going unreachable / coming back."""

    def __init__(self, log=_default_log, clock=time.monotonic):
        self._log, self._clock = log, clock
        self._state = None
        self._down_since = None
        self._down_reason = None

    def status(self, state, message=None):
        now = self._clock()
        if self._down_since is not None:
            self._log("*", f"PrusaLink answers again after {now - self._down_since:.0f} s: {state}")
            self._down_since = None
        elif state != self._state:
            was = f" (was {self._state})" if self._state is not None else ""
            said = f": {message}" if message else ""
            self._log("*", f"PrusaLink state {state}{was}{said}")
        self._state = state

    def failed(self, reason):
        if self._down_since is None:
            self._down_since = self._clock()
            self._log("*", f"PrusaLink NOT reachable (last state {self._state}): {reason}")


_usb_watch = None


def start_usb_watch():
    """Start the one USB watch of this process (idempotent). Not when the serial log is off (tests)."""
    import os
    global _usb_watch
    if os.environ.get("PRINTERPROJECT_NO_SERIAL_LOG"):
        return None
    if _usb_watch is None:
        _usb_watch = UsbWatch().start()
    return _usb_watch


def stop_usb_watch():
    global _usb_watch
    if _usb_watch is not None:
        _usb_watch.stop()
        _usb_watch = None
