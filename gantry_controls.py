"""
gantry_controls.pyUSB serial link to a Prusa Core One used as a gantry. Nothing touches the
serial port at import time; the connection is opened on first use.

Z convention: a higher Z means the bed is LOWER. Z_MAX is the lowest the bed
can safely go.
"""
import atexit
import contextlib
import errno
import sys
import os, queue, re, socket, tempfile, threading, time

import serial
from serial.tools import list_ports

from machine_settings import SETTINGS
from device_session import DeviceBusy, DeviceLease

# ---------------- settings ----------------
BAUD = 115200
PRUSA_VID = 0x2C99          # Prusa Research USB vendor ID
PORT_OVERRIDE = None        # e.g. "COM5" to skip auto-detection
XYFEEDRATE = 1200            # mm/min for nudges
ZFEEDRATE = 600             # mm/min, kept slow so the bed never slams into anything during normal moves

Z_MAX = SETTINGS.printer.z_max   # mm, lowest bed position before crashing (machine_settings.toml)
TELEMETRY_MAX_AGE_S = SETTINGS.forces.telemetry_max_age_s   # s: older load cell data = lost
HOMING_TRIP_G = SETTINGS.forces.guard_homing_trip_g     # g: force_guard trip level during G28
DROP_FEED = 1200            # mm/min for the emergency drop
CONNECT_SETTLE = 2.0        # s after opening the port before talking to the printer
DISCONNECT_WAIT = 2.0       # s disconnect() waits for a running command before closing anyway
# ------------------------------------------

_ser = None
_device_lease = None
_lock = threading.RLock()   # serial access must be one command at a time
_activities = []            # (label, start) of what holds the serial link now, outermost first
_last_cmd = [None, 0.0]     # last G-code sent and when
_moves = [0]                # moves sent by anyone but the force guard (it rearms only after a new one)
_guard_thread = threading.local()


def _count_move(cmd):
    if cmd.startswith(("G0", "G1", "G28")) and not getattr(_guard_thread, "dropping", False):
        _moves[0] += 1
_write_lock = threading.Lock()  # serialize command dispatch with immediate STOP
_stop = threading.Event()   # set while a stop is in progress; long-running moves check it
_closing = threading.Event()  # set by disconnect(): a command still waiting for its 'ok' gives up
_sync_count = 0
# Set by every M410 (_quickstop): its 'ok' (and the cut-short command's) is still on the line. The
# next command resyncs first; without it every reply came one command late after a STOP from the
# path programmer (2026-12-07: M114 read a bare 'ok', 'Could not parse M114 response', and a G1 got
# the stale 'ok' at once, so moves were not waited for).
_resync_due = threading.Event()

_POS_RE = re.compile(r'X:(-?\d+(?:\.\d+)?)\s+Y:(-?\d+(?:\.\d+)?)\s+Z:(-?\d+(?:\.\d+)?)')


class PrinterError(Exception):
    pass


class TelemetryLost(PrinterError):
    """The load cell data is missing or older than [forces] telemetry_max_age_s: a move that is
    watched by the force must not go on (it has been halted with M410 when this is raised)."""
    status = "telemetry_lost"


def telemetry_problem(gauge, max_age_s=None):
    """None while the gauge's newest valid sample is at most max_age_s old (default
    [forces] telemetry_max_age_s), else why not. Fails closed: a gauge that cannot tell how fresh
    its data is counts as lost."""
    max_age_s = TELEMETRY_MAX_AGE_S if max_age_s is None else max_age_s
    check = getattr(gauge, "telemetry_problem", None)
    if check is None:
        return "The load cell reader cannot tell how fresh its data is."
    return check(max_age_s)


def require_fresh(gauge, max_age_s=None):
    """Raise TelemetryLost unless the load cell data is fresh."""
    problem = telemetry_problem(gauge, max_age_s)
    if problem:
        raise TelemetryLost(problem)


# ---------------- connection ----------------

def find_port():
    """Pick the printer's port automatically, but never guess between several."""
    if PORT_OVERRIDE:
        return PORT_OVERRIDE
    ports = [p for p in list_ports.comports() if p.vid == PRUSA_VID]
    if len(ports) == 1:
        return ports[0].device
    if not ports:
        raise PrinterError("No Prusa printer found. Plug it in or set PORT_OVERRIDE.")
    names = ", ".join(p.device for p in ports)
    raise PrinterError(f"Multiple Prusa ports found ({names}). Set PORT_OVERRIDE.")


def get_local_ip():
    """IP the printer should stream metrics to.

    The default route can be a VPN (public-looking address the printer can't reach), so
    prefer a private LAN address. Override with the PRINTER_METRICS_IP environment variable.
    """
    import ipaddress
    import os
    override = os.environ.get("PRINTER_METRICS_IP")
    if override:
        return override
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        addrs = set()
    lan = [a for a in addrs
           if ipaddress.ip_address(a).is_private and not ipaddress.ip_address(a).is_link_local
           and not ipaddress.ip_address(a).is_loopback]
    if lan:
        lan.sort(key=lambda a: not a.startswith("192.168."))   # home/lab LAN first
        return lan[0]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))      # no packet is sent; just picks the default interface
        return s.getsockname()[0]
    finally:
        s.close()


class activity:
    """`with activity("homing X and Y"):` marks what the serial link is busy with, so a refusal
    can say so (busy_text). Nests; cheap."""

    def __init__(self, label):
        self.label = label

    def __enter__(self):
        _activities.append((self.label, time.monotonic()))
        serial_log("+", self.label)
        _tell_listeners()
        return self

    def __exit__(self, *exc):
        if _activities:
            _activities.pop()
        serial_log("-", self.label)
        _tell_listeners()


activity_listeners = []   # f(label, command): what the link does now ("" = idle), e.g. the IPC activity


def _tell_listeners():
    label = _activities[-1][0] if _activities else ""
    for f in list(activity_listeners):
        try:
            f(label, _last_cmd[0] or "")
        except Exception:      # noqa: BLE001 - a listener never breaks a move
            pass


def busy_text():
    """What keeps the printer busy right now, in words, for a 'printer busy' message."""
    now = time.monotonic()
    parts = []
    if _activities:
        label, t0 = _activities[0]
        parts.append(f"{label} (for {now - t0:.0f} s)")
    cmd, t = _last_cmd
    if cmd:
        parts.append(f"last command sent: {cmd} ({now - t:.0f} s ago)")
    return "; ".join(parts) or "an earlier command"


class _MacPrinterSerial(serial.Serial):
    """Space out pySerial's macOS setup calls without changing baud, DTR or RTS.

    The Core One stopped answering on endpoint zero twice during open. A normal open
    took ~15 ms, both failures took ~4 s. The gaps are experimental. A stall inside
    macOS open itself is visible here only after the system call returns.
    """

    def open(self):
        self._opening_since = time.monotonic()
        super().open()

    def _setup_step(self, step, *, pause=True):
        if self.is_open:  # pySerial also uses these hooks for later setting changes
            return
        elapsed = time.monotonic() - self._opening_since
        serial_log("*", f"USB setup +{elapsed:.3f}s: {step}")
        if elapsed >= 2.0:
            # Raising inside pySerial's POSIX open closes the descriptor before any G-code.
            raise PrinterError(f"USB setup stalled at {step} ({elapsed:.1f} s). The printer may have "
                               "restarted. Verify homing and Z before retrying.")
        if pause:
            time.sleep(0.05)

    def _reconfigure_port(self, *args, **kwargs):
        self._setup_step("macOS open")
        super()._reconfigure_port(*args, **kwargs)
        self._setup_step("serial settings")

    def _update_dtr_state(self):
        # pySerial tolerates EINVAL/ENOTTY on modem controls. Still check for a stall.
        try:
            super()._update_dtr_state()
        finally:
            self._setup_step("DTR")

    def _update_rts_state(self):
        try:
            super()._update_rts_state()
        finally:
            self._setup_step("RTS", pause=False)


def connect():
    global _ser, _device_lease
    with _lock, activity("connecting to the printer over USB"):
        if _ser is not None and _ser.is_open:
            return
        port = find_port()
        lease = DeviceLease("printer").acquire()
        try:
            _closing.clear()
            mac_usb = sys.platform == "darwin" and port.startswith(("/dev/cu.usbmodem", "/dev/tty.usbmodem"))
            transport = _MacPrinterSerial if mac_usb else serial.Serial
            _ser = transport(port, BAUD, timeout=1)
            _resync_due.clear()           # a new port has no stale replies
            serial_log("*", f"USB port {port} opened")
            time.sleep(CONNECT_SETTLE)    # let the printer finish its serial handshake
            _log_discarded(_ser)
            _ser.reset_input_buffer()     # discard boot chatter
            _device_lease = lease
        except Exception as e:
            serial_log("!", f"connecting failed: {type(e).__name__}: {e}")
            if _ser is not None:
                _ser.close()
                _ser = None
            lease.release()
            # macOS tcflush can raise termios.error, which carries errno in args, not .errno.
            if e.args and e.args[0] == errno.ENXIO:
                raise PrinterError("The printer disappeared while opening USB. It may have restarted. "
                                   "Verify homing and Z before retrying.") from e
            raise


# While set, disconnect() leaves the USB port open (keep_link_open). On macOS opening the port
# sometimes hangs the printer's USB for 4-6 s and then the printer restarts (2026-12-08: all three
# restarts that day began at a port open, about 1 in 7 opens). The Focus-Field tab opened and closed
# it for every step and every preview, so it now opens it once and keeps it.
_keep_open = threading.Event()


def keep_link_open():
    """From now on disconnect() keeps the port open, until release_kept_link()."""
    if not _keep_open.is_set():
        _keep_open.set()
        serial_log("*", "keeping the USB port open between steps")


def link_kept_open():
    return _keep_open.is_set()


def release_kept_link(reason=""):
    """Stop keeping the port open and close it now (the calibrator or a PrusaLink action needs the
    printer, or the app closes). Nothing happens when it was not kept."""
    if _keep_open.is_set():
        _keep_open.clear()
        serial_log("*", "releasing the kept USB port" + (f": {reason}" if reason else ""))
        disconnect()


def disconnect(wait=None, *, force=False):
    """Close the serial link without hanging. A command still waiting for its 'ok' holds the lock,
    and the printer's 'busy' lines keep that wait alive forever (e.g. while a question waits on
    its screen), so after `wait` seconds the port is closed anyway; that command then fails.
    While the link is kept open (keep_link_open) nothing happens unless `force` (a dead link,
    an unclear reply, the app closing)."""
    global _ser, _device_lease
    if _keep_open.is_set() and not force:
        return
    _closing.set()
    got = _lock.acquire(timeout=DISCONNECT_WAIT if wait is None else wait)
    try:
        ser, _ser = _ser, None
        if ser is not None and ser.is_open:
            serial_log("*", "closing the USB port" + ("" if got else " (a command was still waiting)"))
            try:
                ser.close()
            except (serial.SerialException, OSError):
                pass
    finally:
        if _device_lease is not None:
            _device_lease.release()
            _device_lease = None
        if got:
            _lock.release()


atexit.register(lambda: disconnect(force=True))


def _connected():
    return _ser is not None and _ser.is_open


# Every line to and from the printer, with time and thread, in %TEMP%\prusa-direct-drive-serial.log
# (the hidden calibrator has no window: this is how to see where it waits). Kept below SERIAL_LOG_MAX.
SERIAL_LOG = os.path.join(tempfile.gettempdir(), "prusa-direct-drive-serial.log")
SERIAL_LOG_MAX = 5_000_000
_log_lock = threading.Lock()


def serial_log(direction, text):
    if os.environ.get("PRINTERPROJECT_NO_SERIAL_LOG"):      # tests: keep the real log clean
        return
    try:
        with _log_lock:
            if os.path.exists(SERIAL_LOG) and os.path.getsize(SERIAL_LOG) > SERIAL_LOG_MAX:
                os.replace(SERIAL_LOG, SERIAL_LOG + ".old")
            with open(SERIAL_LOG, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} "
                        f"[{os.getpid()} {threading.current_thread().name}] {direction} {text}\n")
    except OSError:
        pass


def _log_discarded(ser):
    """Log what the printer sent before we talked to it (normally nothing): a restart may say why.
    Never fails the connect."""
    try:
        waiting = ser.in_waiting
        if waiting:
            data = ser.read(waiting).decode("utf-8", errors="replace")
            for line in data.splitlines():
                if line.strip():
                    serial_log("<", f"(before connecting) {line.strip()}")
    except (AttributeError, TypeError, serial.SerialException, OSError):
        pass


LINK_LOST = ("The USB connection to the printer was lost (did the printer restart, or is the USB "
             "cable loose?). It reconnects by itself on the next command: try again.")


def check_idle_link():
    """Between commands, on a link that stays open: read and log what the printer sent by itself, and
    notice a restart. Moves made on the printer's own screen also send text over USB; nobody reads it
    while the app waits for the operator. Returns False when the link is gone (then it is closed, so
    nothing silently talks to a restarted printer). Never waits: a running command reads for itself."""
    if not _lock.acquire(blocking=False):
        return True
    try:
        ser = _ser
        if ser is None or not ser.is_open:
            return False
        try:
            port = getattr(ser, "port", None)
            if port and port.startswith("/dev/") and not os.path.exists(port):
                raise OSError("the USB port disappeared")
            waiting = ser.in_waiting
            if waiting:
                for line in ser.read(waiting).decode("utf-8", errors="replace").splitlines():
                    if line.strip():
                        serial_log("<", f"(unasked) {line.strip()}")
        except (serial.SerialException, OSError) as e:
            _drop_link(e)
            return False
        return True
    finally:
        _lock.release()


def _drop_link(err):
    """The USB link broke under us (printer restarted, cable, Windows reset the port): Windows then
    answers every write with 'the device does not recognize the command'. Close the dead port and
    release the printer, so the next command opens it again."""
    serial_log("!", f"USB link lost: {err}")
    disconnect(wait=0.5, force=True)


def _readline(ser):
    """One line from the printer; PrinterError once the link is closed or closing."""
    if _closing.is_set():
        raise PrinterError("Serial connection is closing")
    try:
        line = ser.readline().decode("utf-8", errors="ignore").strip()
    except (TypeError, AttributeError):
        raise PrinterError("Serial connection was closed") from None
    except (serial.SerialException, OSError) as e:
        if _closing.is_set():
            raise PrinterError("Serial connection was closed") from None
        _drop_link(e)
        raise PrinterError(f"{LINK_LOST} ({e})") from None
    if line:
        serial_log("<", line)
    return line


# ---------------- G-code ----------------

def _write_line(ser, data, cancel=None):
    with _write_lock:
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Motion cancelled before command dispatch")
        serial_log(">", data.decode("utf-8", errors="replace").strip())
        try:
            ser.write(data)
        except (serial.SerialException, OSError) as e:
            pass_on = e
        else:
            return
    _drop_link(pass_on)                       # outside _write_lock: disconnect may wait for others
    raise PrinterError(f"{LINK_LOST} ({pass_on})")


def _send(cmd, timeout=30, *, cancel=None):
    """Send one line and block until 'ok'. Caller must hold _lock.
    `timeout` is the max silence (seconds) before giving up; busy/status
    lines from the printer reset it, so long moves and homing are fine.
    The printer still sends 'ok' after an error, so an error is raised only
    once that 'ok' is read; otherwise the next command would take it as its own."""
    connect()
    if _resync_due.is_set():
        _resync_serial()
    ser = _ser
    _last_cmd[:] = [cmd, time.monotonic()]
    _count_move(cmd)
    _write_line(ser, f"{cmd}\n".encode(), cancel)
    response = []
    error = None
    last_activity = time.monotonic()
    while True:
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Motion cancelled while awaiting command acknowledgement")
        line = _readline(ser)
        if line:
            last_activity = time.monotonic()
            response.append(line)
            if line.startswith("ok"):
                if error:
                    raise PrinterError(f"{cmd!r} -> {error}")
                return "\n".join(response)
            if line.startswith("Error:Warning"):
                print(f"Printer warning after {cmd!r}: {line}")
            elif line.startswith("Error:"):
                error = line
        elif time.monotonic() - last_activity > timeout:
            raise PrinterError(f"Timed out waiting for 'ok' after {cmd!r}")


def _send_nowait(cmd):
    """Write one line without waiting for its 'ok'. Caller must hold _lock and later drop the
    pending 'ok' with _resync_serial() (halt_move does). The printer answers a G1 only once the
    move is done, so this is the only way to watch the load cell while a move runs."""
    connect()
    if _resync_due.is_set():
        _resync_serial()
    _last_cmd[:] = [cmd, time.monotonic()]
    _count_move(cmd)
    _write_line(_ser, f"{cmd}\n".encode())


def send_gcode(cmd, timeout=30, *, cancel=None):
    """Thread-safe public version of _send."""
    with _lock:
        return _send(cmd, timeout, cancel=cancel)


def send_gcode_with_temporary_connection(cmd, check, *, cancel=None):
    """Run check before sending one command on an otherwise unused USB connection."""
    if not _lock.acquire(blocking=False):
        raise DeviceBusy("the printer's USB connection is already in use")
    try:
        if _connected():
            raise DeviceBusy("the printer's USB connection is already in use")
        connect()
        try:
            check()
            return _send(cmd, timeout=5, cancel=cancel)
        finally:
            disconnect()
    finally:
        _lock.release()


def _resync_serial(timeout=15):
    """Discard stale replies after a stop. Caller must hold _lock.
    Replies come back in order, so everything before the echo of a unique
    marker is left over from aborted commands (including the M410 'ok')."""
    global _sync_count
    _resync_due.clear()      # the marker below also covers an M410 sent before this point
    _sync_count += 1
    marker = f"resync{_sync_count}"
    ser = _ser
    _write_line(ser, f"M118 {marker}\n".encode())
    deadline = time.monotonic() + timeout
    got_marker = False
    while time.monotonic() < deadline:
        line = _readline(ser)
        if not line:
            continue
        if line == marker:
            got_marker = True
        elif got_marker and line.startswith("ok"):
            return
    raise PrinterError("Could not resync serial connection after stop")


def _quickstop():
    """M410: abort the current move and flush the planner.
    Deliberately NOT under _lock: whoever holds it may be blocked waiting on
    an M400 that only finishes once the motion is stopped. Does nothing when not connected.
    The next _send/_send_nowait resyncs the link first (_resync_due), so a bare M410 (STOP from
    the path programmer, closing the calibrator) never leaves the replies one command behind."""
    ser = _ser
    if ser is None or not ser.is_open:
        return
    _resync_due.set()        # its 'ok' arrives unasked: the next command resyncs first
    try:
        _write_line(ser, b"\nM410\n")
    except (serial.SerialException, OSError, PrinterError):
        pass


METRICS = ("loadcell", "pos_x", "pos_y", "pos_z")     # the only metrics the PC reads


def enable_metrics(port=8514, pc_ip=None):
    pc_ip = pc_ip or get_local_ip()
    # M334 asks for confirmation on the printer screen if the metrics settings change
    with _lock, activity("setting up the force data (M334): if the printer's screen asks to confirm "
                         "the metrics address, confirm it there"):
        _enable_metrics(pc_ip, port)


def _enable_metrics(pc_ip, port):
    send_gcode(f"M334 {pc_ip} {port}", timeout=300)
    # The printer can have dozens of diagnostic metrics on (after a firmware update/reset). Its
    # sender then drops points, and the low-rate pos_x/y/z are the ones that go missing while the
    # load cell keeps arriving. Switch off everything we don't read.
    for line in send_gcode("M333", timeout=10).splitlines():
        parts = line.removeprefix("echo:").split()
        if len(parts) == 2 and parts[1] == "1" and parts[0] not in METRICS:
            send_gcode(f"M332 {parts[0]}")
    for name in METRICS:
        send_gcode(f"M331 {name}")


# ---------------- motion ----------------

def bed_up_refusal(dz, force_g, limit_g):
    """Why a jog must not run, or None. Moving the bed up (dz < 0) is refused once the sensor
    already feels more than limit_g grams, or while the force is unknown (no tared data):
    otherwise a jog could press the sensor into the plate."""
    if dz >= 0:
        return None
    if force_g is None:
        return "Bed up refused: no force data yet (the load cell is not tared); wait a moment."
    if abs(force_g) > limit_g:
        return (f"Bed up refused: the sensor already feels {abs(force_g):.0f} g (limit {limit_g:g} g). "
                "It touches the cone; lower the bed or move X/Y.")
    return None


def read_position(*, cancel=None, timeout=30):
    m = _POS_RE.search(send_gcode("M114", timeout=timeout, cancel=cancel))
    if not m:
        raise PrinterError("Could not parse M114 response")
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def read_position_snapshot(*, cancel=None):
    """Read idle position for a camera preview without retaining a new connection (unless the
    link is kept open: keep_link_open)."""
    with _lock:
        was_connected = _ser is not None and _ser.is_open
        try:
            return read_position(cancel=cancel, timeout=3)
        except (PrinterError, OSError):
            # A timed-out command can leave a reply pending on the serial link.
            if was_connected or _keep_open.is_set():
                disconnect(force=True)
            raise
        finally:
            if not was_connected and _ser is not None:
                disconnect()


_homing = threading.Event()  # set while G28 runs; force_guard trips only above homing_trip_g then
_high_guard = threading.Event()  # set while the sensor is picked up (dock): same higher trip level
# the trip level of the force guard's last trip and what it guarded ("homing", "sensor pickup" or
# None): the message names the level that applied (2026-12-08 it said 1200 g for a 2000 g trip)
last_trip = {"level_g": None, "during": None}


@contextlib.contextmanager
def high_guard():
    """While inside: force_guard trips only above homing_trip_g ([forces] guard_homing_trip_g),
    as during G28. The sensor pickup pushes the head into the holder's magnets, which tripped the
    normal guard (2026-12-07)."""
    _high_guard.set()
    try:
        yield
    finally:
        _high_guard.clear()


def home():
    """Home all axes. Do this once before nudging."""
    _refuse_homing_with_sensor()
    _homing.set()
    try:
        with _lock, activity("homing all axes (G28)"):
            return send_gcode("G28", timeout=120)
    finally:
        time.sleep(0.5)  # let the gauge window flush the bed-touch readings
        _homing.clear()


def _refuse_homing_with_sensor():
    """The sensor on the head (dock.py: picked up from its holder) and a G28: the printer homes Y
    towards the door first and would drive the sensor into the front. Refuse, and also refuse when
    the app does not know where the sensor is (missing/damaged dock state): fail closed."""
    import dock
    refusal = dock.homing_refusal()
    if refusal:
        raise PrinterError(refusal)


XY_HOLD_S = 1800   # idle seconds before the printer releases X/Y (firmware default 120)


def home_xy(*, cancel=None, sensor_ok=False):
    """Home X and Y only (G28 X Y): the head may have been moved by hand while X/Y were released
    (the firmware releases them after 2 min idle and then forgets where they are). Z is not homed:
    its motors stay on, so it keeps its position, and Z homing probes the bed with the nozzle,
    which the mounted sensor would hit. Lower the bed first. Afterwards X/Y stay powered for
    XY_HOLD_S of idle, long enough to fine-tune a calibration point.
    sensor_ok: the sensor may be on the head (the 'Home X/Y' after a pickup, dock.rehome_plan: bed
    down and the head right of the holder first); every other caller is refused while it is.
    An UNKNOWN sensor state is refused either way (fail closed)."""
    if sensor_ok:
        import dock
        st, reason = dock.read_state()
        if st == dock.UNKNOWN:
            raise PrinterError(dock.unknown_text(reason, "homing is refused"))
    else:
        _refuse_homing_with_sensor()
    _homing.set()
    try:
        with _lock, activity("homing X and Y (G28 X Y)"):
            send_gcode("G28 X Y", timeout=120, cancel=cancel)
            send_gcode(f"M84 S{XY_HOLD_S}", cancel=cancel)
    finally:
        _homing.clear()


def move_relative(dx=0.0, dy=0.0, dz=0.0, XYfeed=XYFEEDRATE, Zfeed=ZFEEDRATE, label="a jog move",
                  *, precision=2, cancel=None):
    """Relative move; XY and Z are separate so Z can have a lower speed cap."""
    with _lock, activity(label):
        if _stop.is_set():
            raise PrinterError("Motion stopped")
        _send("G91")
        try:
            if dx or dy:
                _send(f"G1 X{dx:.{precision}f} Y{dy:.{precision}f} F{XYfeed}", cancel=cancel)
            if dz:
                _send(f"G1 Z{dz:.{precision}f} F{Zfeed}", cancel=cancel)
            _send("M400", timeout=60, cancel=cancel)   # wait for motion to complete
        finally:
            _send("G90")                       # ALWAYS return to absolute


def move_absolute(x=None, y=None, z=None, XYfeed=XYFEEDRATE, Zfeed=ZFEEDRATE, *, cancel=None):
    """Absolute move and wait for it; None keeps that axis where it is."""
    where = " ".join(f"{a}{v:.1f}" for a, v in (("X", x), ("Y", y), ("Z", z)) if v is not None)
    with _lock, activity(f"moving to {where}"):
        if _stop.is_set():
            raise PrinterError("Motion stopped")
        _send("G90", cancel=cancel)
        xy = " ".join(f"{a}{v:.3f}" for a, v in (("X", x), ("Y", y)) if v is not None)
        if xy:
            _send(f"G1 {xy} F{XYfeed}", cancel=cancel)
        if z is not None:
            _send(f"G1 Z{z:.3f} F{Zfeed}", cancel=cancel)
        _send("M400", timeout=120, cancel=cancel)


def halt_move():
    """Quickstop the current move without flagging a global stop. Caller must hold _lock
    (the move was queued without waiting, so nothing is blocked on an M400)."""
    _quickstop()
    _resync_serial()


def motionstop():
    """Stop all motion immediately and drop the moves already sent.
    Returns once the serial link is back in sync, so new commands work."""
    _stop.set()
    try:
        if not _connected():
            return
        _quickstop()
        with _lock:
            _resync_serial()
    finally:
        _stop.clear()


def emergency_drop(gauge, release_g=50.0, window=16, max_drop=30.0):
    """Stop all motion and drop the bed fast until the load cell reads below `release_g` grams,
    but never more than `max_drop` mm (nor past Z_MAX), then stop the drop. Returns the mm asked.
    The cap matters when the force stays high anyway (load cell drift, a stuck reading): the bed
    must not run all the way to the bottom then. Without fresh load cell data there is no feedback:
    the drop goes on to the cap (lowering the bed is the safe direction)."""
    motionstop()
    live = getattr(gauge, "live_pos", None)
    zpos = (lambda: live("z")) if live is not None else (lambda: gauge.pos.get("z"))   # stale = None
    z0 = zpos()
    drop = max_drop if z0 is None else max(0.0, min(max_drop, Z_MAX - z0))
    if drop <= 0:
        return 0.0
    with _lock:
        _send("G91")            # relative: the cap holds even when the metrics Z is unknown
        try:
            # the G1 'ok' only comes once the move is done: don't wait for it, watch the force instead
            _send_nowait(f"G1 Z{drop:.2f} F{DROP_FEED}")
            t_end = time.monotonic() + drop / (DROP_FEED / 60.0) + 2.0
            while telemetry_problem(gauge) or abs(gauge.force_g(window) or 0) >= release_g:
                z = zpos()
                if (_stop.is_set() or time.monotonic() > t_end
                        or (z is not None and z0 is not None and z >= z0 + drop - 0.05)):
                    break       # a user stop is waiting for the lock, or the drop is done
                time.sleep(0.005)
        finally:
            halt_move()         # M410 + drop the pending G1 'ok'
            _send("G90")
    return drop


def force_guard(gauge, trip_g=500.0, release_g=50.0, window=16, on_trip=None, stop_event=None,
                max_drop=30.0, on_telemetry=None, max_age_s=None, homing_trip_g=None,
                manual_trip_g=None):
    """Start a background thread that runs emergency_drop() whenever |force| > trip_g.
    Only start it after the gauge has been tared, or the raw offset trips it.
    One trip drops at most `max_drop` mm, and then the guard waits: it drops again only after a new
    move (by the user or the software, not its own drop) AND once the force has been under trip_g.
    A force that comes and goes while nothing moves (drift, a hand on the sensor) can't be the bed
    pressing, so it must not walk the bed to the bottom 30 mm at a time.
    Telemetry: once the load cell data is missing or older than max_age_s (default [forces]
    telemetry_max_age_s) the guard can no longer see the force, so it stops all motion at once
    (motionstop: M410) and calls on_telemetry(reason); when fresh data is back, on_telemetry(None).
    A stale force never trips a drop nor counts as "under trip_g". Moves started while the data is
    lost are not stopped by the guard (lowering the bed must stay possible); the touch functions
    refuse to move without fresh data.
    During G28 (home/home_xy) the firmware probes the bed with the load cell itself, and the sensor
    pickup (high_guard) presses into the holder's magnets: the guard then trips only above
    homing_trip_g (default [forces] guard_homing_trip_g, 2000 g), and lost telemetry
    does not stop the homing.
    When provided, manual_trip_g() can temporarily raise the normal threshold for manual jogging.
    A zero value restores the normal threshold. The homing and pickup threshold takes precedence.
    Returns the event that ends the guard when set."""
    stop_event = stop_event or threading.Event()
    homing_trip_g = HOMING_TRIP_G if homing_trip_g is None else homing_trip_g

    def loop():
        armed = True
        was_under = True
        moves_at_drop = None
        lost = None                      # reason while the telemetry is lost
        while not stop_event.is_set():
            # during G28 the firmware probes with the load cell itself: no stop for lost data, and
            # only a much higher trip level (homing_trip_g)
            problem = None if _homing.is_set() else telemetry_problem(gauge, max_age_s)
            if problem and lost is None:
                lost = problem
                try:
                    motionstop()
                except Exception as e:
                    print(f"Stop on lost load cell data failed: {e}")
                if on_telemetry:
                    on_telemetry(problem)
            elif not problem and lost is not None:
                lost = None
                if on_telemetry:
                    on_telemetry(None)
            if problem:
                time.sleep(0.005)
                continue
            f = abs(gauge.force_g(window) or 0)
            if _homing.is_set() or _high_guard.is_set():
                level = homing_trip_g
            else:
                level = max(trip_g, manual_trip_g()) if manual_trip_g is not None else trip_g
            if not armed:
                was_under = was_under or f <= level
                if was_under and _moves[0] != moves_at_drop:
                    armed = True
            if armed and f > level:
                last_trip.update(level_g=level, during="homing" if _homing.is_set() else
                                 "sensor pickup" if _high_guard.is_set() else None)
                if on_trip:
                    on_trip()
                _guard_thread.dropping = True
                try:
                    emergency_drop(gauge, release_g, window, max_drop=max_drop)
                except Exception as e:
                    print(f"Emergency drop failed: {e}")
                finally:
                    _guard_thread.dropping = False
                armed, was_under, moves_at_drop = False, False, _moves[0]
            time.sleep(0.005)
    threading.Thread(target=loop, daemon=True).start()
    return stop_event


class MotionController:
    def __init__(self, on_idle=None, on_error=None):
        self.q = queue.Queue()
        self.target = None          # (x, y, z) where the printer will end up
        self.pending = 0            # clicks not yet completed
        self._lock = threading.Lock()
        self.on_idle, self.on_error = on_idle, on_error
        threading.Thread(target=self._worker, daemon=True).start()

    def halt(self):
        with self._lock:
            self._clear_queue()
            self.pending = 0
            self.target = None

    def read_position(self):
        return read_position()

    def nudge(self, dx, dy, dz, XYfeed):
        """Called from the GUI thread; returns immediately."""
        with self._lock:
            if self.target is None:
                self.target = read_position()
            self.target = (self.target[0] + dx, self.target[1] + dy, self.target[2] + dz)
            self.pending += 1
            self.q.put((dx, dy, dz, XYfeed))

    def move_to(self, x, y, z, XYfeed):
        """Queue a move to an absolute target; None keeps that axis where it is."""
        with self._lock:
            if self.target is None:
                self.target = read_position()
            new = tuple(t if v is None else v for t, v in zip(self.target, (x, y, z)))
            dx, dy, dz = (n - t for n, t in zip(new, self.target))
            self.target = new
            self.pending += 1
            self.q.put((dx, dy, dz, XYfeed))

    def _clear_queue(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass

    def _worker(self):
        while True:
            dx, dy, dz, XYfeed = self.q.get()
            n = 1
            try:                                   # merge any further queued clicks
                while True:
                    ndx, ndy, ndz, XYfeed = self.q.get_nowait()
                    dx, dy, dz, n = dx + ndx, dy + ndy, dz + ndz, n + 1
            except queue.Empty:
                pass
            try:
                move_relative(dx, dy, dz, XYfeed)
            except Exception as e:
                self._fail(e)
                continue
            idle = False
            with self._lock:
                self.pending = max(0, self.pending - n)
                if self.q.empty():
                    self._resync()                 # snap target to the real position
                    idle = True
            if idle and self.on_idle:
                self.on_idle()

    def _resync(self):
        try:
            self.target = read_position()
        except Exception:
            self.target = None

    def _fail(self, err):
        with self._lock:
            self._clear_queue()

        try:
            self.target = self.read_position()
        except Exception:
            self.target = None

    def _fail(self, err):
        with self._lock:
            while not self.q.empty():
                self.q.get_nowait()
            self.pending = 0
            self._resync()
        if self.on_error:
            self.on_error(err)
