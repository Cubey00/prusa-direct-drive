"""The serial link must never hang on close, even when a command never gets its ok."""
import errno
import os
import queue
import threading
import time
from unittest.mock import Mock

import pytest
import serial

import gantry_controls as gc


class FakeSerial:
    """Answers M118 with its marker + ok and other commands with ok, unless `busy`: then it only
    sends 'echo:busy: processing' (like the printer while a question waits on its screen)."""

    def __init__(self, stale=(), busy=False):
        self.lines = queue.Queue()
        for line in stale:
            self.lines.put(line)
        self.busy = busy
        self.is_open = True
        self.written = []

    def write(self, data):
        if not self.is_open:
            raise serial.SerialException("closed")
        for cmd in data.decode().split("\n"):
            cmd = cmd.strip()
            if not cmd:
                continue
            self.written.append(cmd)
            if self.busy:
                continue
            if cmd.startswith("M118 "):
                self.lines.put(cmd[5:])
            self.lines.put("ok")

    def readline(self):
        if not self.is_open:
            raise serial.SerialException("closed")
        if self.busy:
            time.sleep(0.05)
            return b"echo:busy: processing\n"
        try:
            return (self.lines.get(timeout=0.05) + "\n").encode()
        except queue.Empty:
            return b""

    def reset_input_buffer(self):
        pass

    def close(self):
        self.is_open = False


@pytest.fixture
def fake_port(monkeypatch):
    made = []

    def open_port(*a, **k):
        return made[-1]

    monkeypatch.setattr(gc, "find_port", lambda: "COMTEST")
    monkeypatch.setattr(gc.serial, "Serial", open_port)
    monkeypatch.setattr(gc, "CONNECT_SETTLE", 0)
    monkeypatch.setattr(gc, "_ser", None)
    yield made
    gc._closing.clear()
    monkeypatch.setattr(gc, "_ser", None)


@pytest.mark.skipif(os.name != "posix", reason="macOS uses pySerial's POSIX open sequence")
@pytest.mark.parametrize("stall", [None, "macOS open", "serial settings", "DTR", "RTS"])
def test_mac_usb_setup_stops_at_a_stalled_step(monkeypatch, stall):
    # Use a pseudo-terminal, including pySerial's actual open and descriptor cleanup.
    master, slave = os.openpty()
    port = gc._MacPrinterSerial(None, gc.BAUD, timeout=1)
    port.port = os.ttyname(slave)
    clock = Mock()
    steps = ["macOS open", "serial settings", "DTR", "RTS"]
    times = [0.0] + [4.0 if step == stall else i * 0.051 for i, step in enumerate(steps)]
    clock.monotonic.side_effect = times
    log = Mock()
    monkeypatch.setattr(gc, "time", clock)
    monkeypatch.setattr(gc, "serial_log", log)
    # A pseudo-terminal has no modem lines.
    dtr, rts = Mock(), Mock()
    if stall == "DTR":
        dtr.side_effect = OSError(errno.ENOTTY, "Unsupported modem line")
    monkeypatch.setattr(serial.Serial, "_update_dtr_state", dtr)
    monkeypatch.setattr(serial.Serial, "_update_rts_state", rts)
    try:
        if stall:
            with pytest.raises(gc.PrinterError, match=stall):
                port.open()
            assert not port.is_open and port.fd is None
        else:
            port.open()
            assert port.is_open and port.baudrate == 115200 and port.dtr and port.rts
        done = steps.index(stall) + 1 if stall else len(steps)
        assert [call.args[1].split(": ")[1] for call in log.call_args_list] == steps[:done]
        assert clock.sleep.call_count == done - 1
        assert dtr.call_count == int(done >= 3)
        assert rts.call_count == int(done >= 4)
    finally:
        port.close()
        os.close(slave)
        os.close(master)


def test_temporary_connection_closes_when_check_refuses_to_send(fake_port):
    port = FakeSerial()
    fake_port.append(port)

    def check():
        raise ValueError("the job changed")

    with pytest.raises(ValueError, match="the job changed"):
        gc.send_gcode_with_temporary_connection("M140 S75", check)
    assert port.written == [] and not port.is_open


def test_temporary_connection_leaves_an_existing_connection_alone(fake_port):
    port = FakeSerial()
    fake_port.append(port)
    gc.connect()
    try:
        with pytest.raises(gc.DeviceBusy):
            gc.send_gcode_with_temporary_connection("M140 S75", lambda: None)
        assert port.written == [] and port.is_open
    finally:
        gc.disconnect()


def test_disconnect_does_not_hang_on_a_command_waiting_forever(fake_port):
    port = FakeSerial()
    fake_port.append(port)
    gc.connect()
    port.busy = True                          # from now on only 'busy' lines, never an ok
    errors = []

    def stuck():
        try:
            gc.send_gcode("M334 1.2.3.4 8514", timeout=300)
        except gc.PrinterError as e:
            errors.append(str(e))

    t = threading.Thread(target=stuck, daemon=True)
    t.start()
    time.sleep(0.3)
    start = time.monotonic()
    gc.disconnect(wait=0.5)
    assert time.monotonic() - start < 2
    t.join(timeout=3)
    assert not t.is_alive() and errors and "clos" in errors[0]
    assert not port.is_open and gc._ser is None


def test_quickstop_is_safe_without_a_connection(fake_port):
    gc._quickstop()                           # must not raise


def test_home_xy_homes_only_x_and_y_and_keeps_them_powered(fake_port):
    port = FakeSerial()
    fake_port.append(port)
    gc.connect()
    sent_before = len(port.written)
    gc.move_absolute(z=95.0)
    gc.home_xy()
    sent = [c for c in port.written[sent_before:] if not c.startswith("M118")]
    assert "G1 Z95.000 F" in " ".join(sent)
    homes = [c for c in sent if c.startswith("G28")]
    assert homes == ["G28 X Y"]                       # never Z: the sensor sits below the nozzle
    assert sent.index("G28 X Y") > next(i for i, c in enumerate(sent) if c.startswith("G1 Z"))
    assert sent[-1] == f"M84 S{gc.XY_HOLD_S}"
    gc.disconnect(wait=0.5)


def test_cancel_between_absolute_mode_and_z_dispatch_sends_no_motion(fake_port):
    port = FakeSerial()
    fake_port.append(port)
    gc.connect()
    cancel = threading.Event()
    original = port.write
    def write(data):
        original(data)
        if data == b"G90\n":
            cancel.set()
    port.write = write
    try:
        with pytest.raises(InterruptedError, match="cancelled"):
            gc.move_absolute(z=100, cancel=cancel)
        assert port.written == ["G90"]
    finally:
        gc.disconnect()


@pytest.mark.parametrize('operation', ['move', 'readback'])
def test_optical_cancel_breaks_forever_busy_acknowledgement_and_allows_stop(fake_port, monkeypatch, operation):
    port = FakeSerial()
    fake_port.append(port)
    gc.connect()
    cancel, dispatched = threading.Event(), threading.Event()
    original_write = port.write
    def write(data):
        if data.startswith(b'G1 ') or data == b'M114\n':
            port.busy = True
            dispatched.set()
        original_write(data)
    port.write = write
    errors = []
    def run():
        try:
            if operation == 'move':
                gc.move_absolute(z=100, cancel=cancel)
            else:
                gc.read_position(cancel=cancel)
        except Exception as exc:
            errors.append(exc)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert dispatched.wait(2)
    cancel.set()
    original_resync = gc._resync_serial
    monkeypatch.setattr(gc, '_resync_serial', lambda: original_resync(timeout=0.1))
    try:
        with pytest.raises(gc.PrinterError, match='resync'):
            gc.motionstop()
        worker.join(timeout=2)
        assert not worker.is_alive() and isinstance(errors[0], InterruptedError)
        assert 'M410' in port.written
        assert 'M400' not in port.written
        with pytest.raises(InterruptedError):
            gc.move_absolute(z=100.1, cancel=cancel)
    finally:
        gc.disconnect()


@pytest.mark.parametrize("dz, force, refused", [
    (-1.0, 60.0, False),     # bed up, below the limit (drift, light contact)
    (-1.0, 120.0, True),     # bed up while the sensor already presses
    (-1.0, -120.0, True),    # sign of the load cell doesn't matter
    (-1.0, None, True),      # no tared force data: can't tell
    (1.0, 300.0, False),     # bed down is always allowed (moves away)
    (0.0, 300.0, False),     # X/Y jog
])
def test_bed_up_jog_refused_when_the_sensor_touches(dz, force, refused):
    assert (gc.bed_up_refusal(dz, force, 100.0) is not None) == refused


class _PositionSerial(FakeSerial):
    """Also answers M114 with a position line before its ok, like the printer."""

    def write(self, data):
        for cmd in data.decode().split("\n"):
            if cmd.strip() == "M114":
                self.written.append("M114")
                self.lines.put("X:1.00 Y:2.00 Z:3.00 E:0.00 Count A:0 B:0 Z:0")
                self.lines.put("ok")
            elif cmd.strip():
                super().write((cmd + "\n").encode())


def test_a_bare_m410_does_not_leave_the_replies_one_command_behind(fake_port, monkeypatch):
    """STOP from the path programmer sends M410 without a resync; its 'ok' arrives unasked. Before,
    the next M114 read that 'ok' (no position: 'Could not parse M114 response') and every reply
    after it came one command late."""
    class Lease:
        def __init__(self, name):
            pass

        def acquire(self):
            return self

        def release(self):
            pass
    monkeypatch.setattr(gc, "DeviceLease", Lease)
    port = _PositionSerial()
    fake_port.append(port)
    gc.connect()
    try:
        gc._quickstop()                                   # bare M410: an unasked 'ok' is now waiting
        assert gc.read_position() == (1.0, 2.0, 3.0)
        assert port.written[:2] == ["M410", "M118 resync%d" % gc._sync_count]
        assert gc.send_gcode("G90").strip() == "ok" and not gc._resync_due.is_set()
    finally:
        gc.disconnect()


def test_a_kept_link_survives_disconnect_until_released(fake_port):
    """macOS: opening the port sometimes restarts the printer (2026-12-08), so Focus-Field keeps
    one connection: disconnect() leaves it open, a forced close or release_kept_link() closes it."""
    port = FakeSerial()
    fake_port.append(port)
    gc.keep_link_open()
    gc.connect()
    gc.disconnect()
    assert port.is_open and gc._connected()
    gc.release_kept_link("test")
    assert not port.is_open and not gc.link_kept_open()
    port2 = FakeSerial()
    fake_port.append(port2)
    gc.keep_link_open()
    gc.connect()
    gc.disconnect(force=True)
    assert not port2.is_open


def test_position_snapshots_reuse_a_kept_link(fake_port, monkeypatch):
    opened = []

    def open_port(*a, **k):
        port = FakeSerial()
        port.write = lambda data, port=port: (port.written.append(data.decode().strip()),
                                              port.lines.put("X:1.00 Y:2.00 Z:3.00 E:0.00"),
                                              port.lines.put("ok"))
        opened.append(port)
        return port
    monkeypatch.setattr(gc.serial, "Serial", open_port)
    gc.read_position_snapshot()
    assert len(opened) == 1 and not opened[0].is_open       # not kept: open, read, close
    gc.keep_link_open()
    assert gc.read_position_snapshot() == (1.0, 2.0, 3.0)
    assert gc.read_position_snapshot() == (1.0, 2.0, 3.0)
    assert len(opened) == 2 and opened[1].is_open           # kept: one open for both reads
    gc.release_kept_link()
    assert not opened[1].is_open


def test_repeatability_runs_share_one_port_with_position_snapshots(fake_port, monkeypatch):
    from pathprogrammer.repeatability import PrinterMotion

    opened = []

    def open_port(*args, **kwargs):
        opened.append(_PositionSerial())
        return opened[-1]

    monkeypatch.setattr(gc.serial, "Serial", open_port)
    try:
        for _ in range(2):
            motion = PrinterMotion(threading.Event())
            motion.open()
            motion.close(abort=False)
            assert gc.read_position_snapshot() == (1., 2., 3.)
        assert len(opened) == 1 and opened[0].is_open
        assert opened[0].written.count("M84 S120") == 2
    finally:
        gc.release_kept_link()
    assert not opened[0].is_open


def test_repeatability_abort_does_not_reopen_a_lost_port(fake_port):
    from pathprogrammer.repeatability import PrinterMotion

    fake_port.append(_PositionSerial())
    motion = PrinterMotion(threading.Event())
    motion.open()
    gc._drop_link(OSError(6, "Device not configured"))
    replacement = _PositionSerial()
    fake_port.append(replacement)
    try:
        motion.close(abort=True)
        assert not replacement.written and not gc._connected()
    finally:
        gc.disconnect(force=True)


def test_repeatability_discards_a_port_when_stop_cannot_resync(fake_port, monkeypatch):
    from pathprogrammer.repeatability import PrinterMotion

    def failed_stop():
        raise gc.PrinterError("Could not resync")

    fake_port.append(_PositionSerial())
    motion = PrinterMotion(threading.Event())
    motion.open()
    monkeypatch.setattr(gc, "motionstop", failed_stop)
    with pytest.raises(gc.PrinterError, match="resync"):
        motion.close(abort=True)
    assert not fake_port[0].is_open and not gc._connected()


def test_a_dead_link_is_closed_even_when_kept(fake_port):
    port = FakeSerial()
    fake_port.append(port)
    gc.keep_link_open()
    gc.connect()
    gc._drop_link(OSError(6, "Device not configured"))
    assert not port.is_open and not gc._connected()
    assert gc.link_kept_open()          # the next command opens it again and keeps it


def test_focusfield_stage_keeps_the_link_open(monkeypatch, verified_optical_fixture):
    from focusfield.hardware import ZStage
    from machine_settings import SETTINGS
    calls = []
    monkeypatch.setattr(gc, "connect", lambda: calls.append("connect"))
    monkeypatch.setattr(gc, "disconnect", lambda *a, **k: calls.append("disconnect"))
    monkeypatch.setattr(gc, "read_position", lambda **k: (150., 150., verified_optical_fixture.reference_z_mm))
    stage = ZStage(verified_optical_fixture, SETTINGS.printer.z_max)
    stage.open()
    assert gc.link_kept_open() and calls == ["connect"]


class IdlePort:
    """An open port between commands, with text the printer sent by itself."""

    def __init__(self, text=b"", error=None, port="COM5"):
        self.text, self.error, self.port, self.is_open = text, error, port, True

    @property
    def in_waiting(self):
        if self.error:
            raise self.error
        return len(self.text)

    def read(self, n):
        data, self.text = self.text[:n], self.text[n:]
        return data

    def close(self):
        self.is_open = False


def test_idle_link_reads_what_the_printer_says_by_itself(monkeypatch):
    port, logged = IdlePort(b'echo:enqueueing "G28 P I"\nDone printing file\n'), []
    monkeypatch.setattr(gc, "_ser", port)
    monkeypatch.setattr(gc, "serial_log", lambda direction, text: logged.append(text))
    assert gc.check_idle_link() and port.text == b"" and port.is_open
    assert logged == ['(unasked) echo:enqueueing "G28 P I"', "(unasked) Done printing file"]


@pytest.mark.parametrize("port", (IdlePort(error=OSError(errno.ENXIO, "Device not configured")),
                                  IdlePort(port="/dev/cu.usbmodem-gone")))
def test_idle_link_closes_when_the_printer_is_gone(monkeypatch, port):
    monkeypatch.setattr(gc, "_ser", port)
    gc.keep_link_open()
    assert not gc.check_idle_link()
    assert gc._ser is None and not port.is_open


def test_idle_link_leaves_a_running_command_alone(monkeypatch):
    port = IdlePort(b"ok\n")
    monkeypatch.setattr(gc, "_ser", port)
    result = []
    with gc._lock:
        other = threading.Thread(target=lambda: result.append(gc.check_idle_link()))
        other.start()
        other.join(2)
    assert result == [True] and port.text == b"ok\n"
