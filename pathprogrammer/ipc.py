"""Link between the Tk calibrator (GUI.py, child process) and the path programmer. No Qt here.

Transport: multiprocessing.connection over 127.0.0.1. The main app listens on a free port and
starts `GUI.py --link <port>` with a random authkey in PRINTERPROJECT_LINK_KEY (hex).

Message contract (dicts, all with "v": 1):
  calibrator -> path programmer
    {"v": 1, "type": "hello"}                                   calibrator connected
    {"v": 1, "type": "printer_ready", "ok": bool, "message": str}  USB setup and initial position read
    {"v": 1, "type": "position", "point": "F1" | "F2" | "F3",
     "x": float, "y": float, "z": float, "t": iso timestamp}    absolute head position (mm)
    {"v": 1, "type": "goto_done", "label": str, "ok": bool, "message": str}
    {"v": 1, "type": "status", "ok": bool, "message": str}       e.g. why a position could not be sent
    {"v": 1, "type": "touch_done", "ok": bool, "status": str, "message": str,
     "z": float | None, "force_g": float | None}               end of a "creep"
    {"v": 1, "type": "force", "g": float, ["t": float, "n": int]}  tared load cell force, 10x/s (graph,
                                                                  photo labels); t = time.monotonic() when
                                                                  its newest sample arrived in the calibrator,
                                                                  n = samples averaged;
                                                                  ["samples": [[t, g, raw], ...]] every
                                                                  load cell sample since the previous
                                                                  message (t perf_counter at arrival, g
                                                                  tared grams pressing = positive, raw =
                                                                  the untared firmware value), "scale"
                                                                  (g per tared unit), "tare" (raw zero)
    {"v": 1, "type": "activity", "label": str, "command": str}  what the serial link is doing now
                                                                  ("" = idle); sent at every start / end
    {"v": 1, "type": "bye"}                                     calibrator closing
  path programmer -> calibrator
    {"v": 1, "type": "goto", "x": float, "y": float, "z": float, "label": str, "home_xy": bool,
     "z_final": float | None}
        move the head to this absolute position: Z first (bed down to the travel height), then
        (home_xy) G28 X Y, then X/Y, then (z_final) Z to that height
    {"v": 1, "type": "home", "z": float, "label": str}
        bed down to Z (travel height) first, then G28 X Y only; answered with "goto_done" (label)
    {"v": 1, "type": "dock_pickup"} / {"v": 1, "type": "dock_park"}
        fetch the sensor from its holder / park the head right of it (route: dock.py, settings:
        [dock]); no homing. Answered with "goto_done", label "sensor pickup" / "park head"
    {"v": 1, "type": "dock_home"}
        home all axes (G28) with the sensor in its holder (refused while it is on the head); the
        sender has parked the head right of the holder or the user confirmed it is there.
        Answered with "goto_done", label "home all"
    {"v": 1, "type": "dock_home_xy", "park": bool}
        G28 X Y also with the sensor on the head: bed down to the pickup height, (park) the head
        right of the holder first (dock.rehome_plan), then G28 X Y. Answered with "goto_done",
        label "home x/y"
    {"v": 1, "type": "jog", "dx": float, "dy": float, "dz": float, "feed": float}
        small relative move (mm, feed in mm/min) for fine-tuning onto a cone
    {"v": 1, "type": "manual_jog", "axis": "x" | "y" | "z", "distance": float, "force_limit_g": float}
        single-axis jog in mm with a bed-up force limit; answered with "goto_done", label "manual jog"
    {"v": 1, "type": "end_manual_jog"}
        restore the normal force guard after leaving Printer Controls
    {"v": 1, "type": "request_position", "point": "F1" | "F2" | "F3"}
    {"v": 1, "type": "quit"}                                    close the calibrator (it runs hidden)
    {"v": 1, "type": "creep", "fast_mm": float, "max_mm": float, ["fast_speed": mm/s, "speed": mm/s, "min_z": float]}
        bed up very slowly until the load cell feels contact, then stay (touch.creep_to_contact);
        the first fast_mm (known free) a bit faster. Answered with "touch_done".
    {"v": 1, "type": "step", "mm": float, "stop_g": float, ["min_z": float]}
        bed mm further up (press deeper), M410 at stop_g (touch.press_step). Answered with
        "touch_done" (status ok / limit / overload / aborted / error).
        Optional "staged": {"target_mm": float, "contact_z": float, "contact_force_g": float}
        requests a cumulative indentation with guarded correction moves and requires "min_z".
        Its "touch_done" then carries "staged": {"moves": [...], "stop_reason": str}
        (touch.press_step: TouchResult.staged_moves / stop_reason).
    {"v": 1, "type": "slide", "dx": float, "dy": float, "feed": float, "label": str}
        Measure: move the head sideways (relative X/Y, mm; feed mm/min) with the sensor pressed in,
        Z unchanged. Answered with "goto_done" (label).
    {"v": 1, "type": "halt"}                                    stop a creep / move now (M410)
        answer with a "position" message for that point (the head's current position)
Unknown types are ignored by the receiver, so either side can add messages.
"""
import os
import secrets
import socket
import subprocess
import sys
import threading
from datetime import datetime
from multiprocessing.connection import Client, Listener

from .calibration import POINTS   # pure module, no Qt

VERSION = 1
MANUAL_JOG = "manual jog"
# CORE One with 2GT belts: six steps per planned G1, 100 steps/mm for X/Y and 400 for Z.
JOG_MIN_MM = {"x": 0.060, "y": 0.060, "z": 0.015}
JOG_MAX_MM = 10.0
MANUAL_JOG_MAX_FORCE_G = 3000.0
GUARD_STATUS = "Force guard"     # start of the "status" message when the force guard dropped the bed
TELEMETRY_STATUS = "Load cell telemetry"   # start of the "status" when the load cell data was lost / is back
KEY_ENV = "PRINTERPROJECT_LINK_KEY"


def goto_msg(x, y, z, label="", home_xy=False, z_final=None):
    return {"v": VERSION, "type": "goto", "x": float(x), "y": float(y), "z": float(z), "label": str(label),
            "home_xy": bool(home_xy), "z_final": None if z_final is None else float(z_final)}


def home_msg(z, label="home"):
    return {"v": VERSION, "type": "home", "z": float(z), "label": str(label)}


def dock_msg(kind, park=True):
    if kind not in ("dock_pickup", "dock_park", "dock_home", "dock_home_xy"):
        raise ValueError(kind)
    msg = {"v": VERSION, "type": kind}
    if kind == "dock_home_xy":
        msg["park"] = bool(park)
    return msg


def jog_msg(dx, dy, dz, feed):
    return {"v": VERSION, "type": "jog", "dx": float(dx), "dy": float(dy), "dz": float(dz),
            "feed": float(feed)}


def request_position_msg(point):
    if point not in POINTS:
        raise ValueError(f"Unknown calibration point {point!r}")
    return {"v": VERSION, "type": "request_position", "point": point}


def creep_msg(fast_mm, max_mm, fast_speed=None, speed=None, *, min_z=None):
    msg = {"v": VERSION, "type": "creep", "fast_mm": float(fast_mm), "max_mm": float(max_mm)}
    if fast_speed is not None:
        msg["fast_speed"] = float(fast_speed)
    if speed is not None:
        msg["speed"] = float(speed)
    if min_z is not None:
        msg["min_z"] = float(min_z)
    return msg


def step_msg(mm, stop_g, *, min_z=None, staged=None):
    msg = {"v": VERSION, "type": "step", "mm": float(mm), "stop_g": float(stop_g)}
    if min_z is not None:
        msg["min_z"] = float(min_z)
    if staged is not None:
        msg["staged"] = staged
    return msg


def slide_msg(dx, dy, feed, label):
    return {"v": VERSION, "type": "slide", "dx": float(dx), "dy": float(dy), "feed": float(feed),
            "label": str(label)}


def halt_msg():
    return {"v": VERSION, "type": "halt"}


def quit_msg():
    return {"v": VERSION, "type": "quit"}


def position_msg(point, x, y, z):
    if point not in POINTS:
        raise ValueError(f"Unknown calibration point {point!r}")
    return {"v": VERSION, "type": "position", "point": point, "x": float(x), "y": float(y),
            "z": float(z), "t": datetime.now().isoformat(timespec="milliseconds")}


def _shutdown_socket(conn, how):
    # Borrow the TCP socket handle so a receive thread can finish before it is closed.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, fileno=conn.fileno())
    try:
        sock.shutdown(how)
    except OSError:
        pass  # the peer may already have disconnected
    finally:
        sock.detach()


class CalibratorServer:
    """Listens for calibrator messages; on_message(dict) is called from a background thread."""

    def __init__(self, on_message):
        self.on_message = on_message
        self.key = secrets.token_bytes(16)
        self.listener = Listener(("127.0.0.1", 0), authkey=self.key)
        self.port = self.listener.address[1]
        self.proc = None
        self.conn = None                # the calibrator's connection, for messages to it
        self._connections = set()
        self._closed = False
        self._send_lock = threading.Lock()
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self):
        while True:
            try:
                conn = self.listener.accept()
            except Exception:
                return          # listener closed (or a bad authkey: try again would be pointless)
            with self._send_lock:
                if self._closed:
                    conn.close()
                    return
                self._connections.add(conn)
                self.conn = conn
            threading.Thread(target=self._recv_loop, args=(conn,), daemon=True).start()

    def _recv_loop(self, conn):
        try:
            while True:
                try:
                    msg = conn.recv()
                except (EOFError, OSError):
                    return
                if isinstance(msg, dict) and msg.get("v") == VERSION:
                    self.on_message(msg)
        finally:
            with self._send_lock:
                self._connections.remove(conn)
                if self.conn is conn:
                    self.conn = None
                conn.close()

    def send(self, msg):
        """Send to the calibrator; False if it isn't connected."""
        with self._send_lock:
            conn = self.conn
            if conn is None:
                return False
            try:
                conn.send(msg)
                return True
            except (OSError, EOFError, ValueError):
                self.conn = None
                _shutdown_socket(conn, socket.SHUT_RDWR)
                return False

    def goto(self, x, y, z, label="", home_xy=False, z_final=None):
        return self.send(goto_msg(x, y, z, label, home_xy, z_final))

    def home(self, z, label="home"):
        return self.send(home_msg(z, label))

    def dock_pickup(self):
        return self.send(dock_msg("dock_pickup"))

    def dock_park(self):
        return self.send(dock_msg("dock_park"))

    def dock_home(self):
        return self.send(dock_msg("dock_home"))

    def dock_home_xy(self, park=True):
        return self.send(dock_msg("dock_home_xy", park))

    def jog(self, dx, dy, dz, feed):
        return self.send(jog_msg(dx, dy, dz, feed))

    def manual_jog(self, axis, distance, force_limit_g):
        return self.send({"v": VERSION, "type": "manual_jog", "axis": axis, "distance": distance,
                          "force_limit_g": force_limit_g})

    def end_manual_jog(self):
        return self.send({"v": VERSION, "type": "end_manual_jog"})

    def request_position(self, point):
        return self.send(request_position_msg(point))

    def launch(self, script, hidden=True):
        """Start the calibrator. hidden: without its own window; the wizard drives it and shows
        its messages (no extra window, no pop-ups)."""
        if self.is_running():
            return
        env = dict(os.environ, **{KEY_ENV: self.key.hex()})
        args = [sys.executable, str(script), "--link", str(self.port)] + (["--hidden"] if hidden else [])
        self.proc = subprocess.Popen(args, cwd=os.path.dirname(str(script)), env=env)

    def creep(self, fast_mm, max_mm, fast_speed=None, speed=None, *, min_z=None):
        return self.send(creep_msg(fast_mm, max_mm, fast_speed, speed, min_z=min_z))

    def step(self, mm, stop_g, *, min_z=None, staged=None):
        return self.send(step_msg(mm, stop_g, min_z=min_z, staged=staged))

    def slide(self, dx, dy, feed, label):
        return self.send(slide_msg(dx, dy, feed, label))

    def halt(self):
        return self.send(halt_msg())

    def quit_calibrator(self, wait=5.0):
        """Ask the calibrator to close properly (M410, port released); kill it if it doesn't."""
        if not self.is_running():
            return
        self.send(quit_msg())
        try:
            self.proc.wait(wait)
        except subprocess.TimeoutExpired:
            self.terminate()

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None

    def terminate(self):
        if self.is_running():
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def close(self):
        with self._send_lock:
            if self._closed:
                return
            self._closed = True
            self.conn = None
            for conn in self._connections:
                _shutdown_socket(conn, socket.SHUT_RDWR)
        self.listener.close()


class CalibratorClient:
    """Used by GUI.py. Fails softly: the calibrator keeps working if the main app is gone."""

    def __init__(self, port, key=None, on_message=None, start=True):
        """on_message(dict) gets messages from the path programmer (e.g. "goto"), called from a
        background thread. start=False: connect, but say "hello" and listen only on start(), once
        on_message is set. The path programmer sends its first command right after the hello; a
        message that arrives before on_message is set would be lost and the app would wait forever."""
        key = key if key is not None else bytes.fromhex(os.environ.get(KEY_ENV, ""))
        self.conn = None
        self.on_message = on_message
        self.on_lost = None        # called (recv thread) when the path programmer goes away
        self._lock = threading.Lock()
        self._started = False
        try:
            self.conn = Client(("127.0.0.1", int(port)), authkey=key)
        except Exception as e:
            print(f"Calibrator link unavailable: {e}")
            self.conn = None
            return
        if start:
            self.start()

    def start(self):
        """Say hello and start listening (once)."""
        with self._lock:
            conn = self.conn
            if conn is None or self._started:
                return
            self._started = True
            threading.Thread(target=self._recv_loop, args=(conn,), daemon=True).start()
        self._send({"v": VERSION, "type": "hello"})

    def _recv_loop(self, conn):
        try:
            while True:
                try:
                    msg = conn.recv()
                except (EOFError, OSError):
                    break
                if self.conn is not conn:
                    continue  # drain until EOF after our own close
                if self.on_message is not None and isinstance(msg, dict) and msg.get("v") == VERSION:
                    self.on_message(msg)
        finally:
            with self._lock:
                lost = self.conn is conn
                self.conn = None
                conn.close()
        if lost and self.on_lost is not None:
            self.on_lost()

    @property
    def connected(self):
        return self.conn is not None

    def _send(self, msg):
        with self._lock:
            conn = self.conn
            if conn is None:
                return False
            try:
                conn.send(msg)
                return True
            except Exception as e:
                print(f"Calibrator link lost: {e}")
                self._shutdown(conn, socket.SHUT_RDWR)
                return False

    def _shutdown(self, conn, how):
        self.conn = None
        _shutdown_socket(conn, how)
        if not self._started:
            conn.close()

    def send_position(self, point, x, y, z):
        return self._send(position_msg(point, x, y, z))

    def send_goto_done(self, label, ok, message=""):
        return self._send({"v": VERSION, "type": "goto_done", "label": str(label), "ok": bool(ok),
                           "message": str(message)})

    def send_touch_done(self, ok, status, message="", z=None, force_g=None, staged=None, z_source=None):
        msg = {"v": VERSION, "type": "touch_done", "ok": bool(ok), "status": str(status),
               "message": str(message), "z": None if z is None else float(z),
               "force_g": None if force_g is None else float(force_g)}
        if z_source is not None:            # where z came from (touch.TouchResult.z_source)
            msg["z_source"] = str(z_source)
        if staged is not None:
            msg["staged"] = staged
        return self._send(msg)

    def send_force(self, g, t=None, n=None, samples=None, scale=None, tare=None):
        msg = {"v": VERSION, "type": "force", "g": float(g)}
        if t is not None:
            msg["t"] = float(t)
        if n is not None:
            msg["n"] = int(n)
        if samples is not None:
            msg["samples"] = [[float(a), float(b), float(c)] for a, b, c in samples]
        if scale is not None:
            msg["scale"] = float(scale)
        if tare is not None:
            msg["tare"] = float(tare)
        return self._send(msg)

    def send_activity(self, label, command=""):
        return self._send({"v": VERSION, "type": "activity", "label": str(label or ""),
                           "command": str(command or "")})

    def send_printer_ready(self, ok, message=""):
        return self._send({"v": VERSION, "type": "printer_ready", "ok": bool(ok), "message": str(message)})

    def send_status(self, ok, message=""):
        return self._send({"v": VERSION, "type": "status", "ok": bool(ok), "message": str(message)})

    def close(self):
        """Send bye before ending writes so the server receives it before EOF."""
        with self._lock:
            conn = self.conn
            if conn is None:
                return
            try:
                conn.send({"v": VERSION, "type": "bye"})
            except (EOFError, OSError):
                pass
            finally:
                self._shutdown(conn, socket.SHUT_WR)
