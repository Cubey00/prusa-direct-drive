"""The restart logging: USB port presence and PrusaLink outages land in the serial log as changes."""
from types import SimpleNamespace

import pytest
import serial

import gantry_controls as gc
import printer_watch as pw


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def port(device, serial_number="ABC"):
    return SimpleNamespace(device=device, serial_number=serial_number)


@pytest.fixture
def log():
    lines = []
    return lines, lambda direction, text: lines.append(f"{direction} {text}")


def test_usb_watch_logs_a_restart_as_disconnect_then_connect(log):
    lines, sink = log
    clock, present = Clock(), [port("/dev/cu.usbmodem1")]
    watch = pw.UsbWatch(ports=lambda: list(present), log=sink, clock=clock)
    watch.check()
    assert lines == ["* USB watch started: /dev/cu.usbmodem1 (serial ABC)"]
    clock.t = 5
    watch.check()                       # nothing changed: nothing logged
    assert len(lines) == 1
    clock.t = 60
    present.clear()
    watch.check()
    assert lines[-1] == "* USB printer DISCONNECTED: /dev/cu.usbmodem1 (serial ABC) (it was there for 60 s)"
    clock.t = 72.5
    watch.check()
    assert len(lines) == 2
    present.append(port("/dev/cu.usbmodem1"))
    clock.t = 75
    watch.check()
    assert lines[-1] == "* USB printer CONNECTED: /dev/cu.usbmodem1 (serial ABC) (USB was gone for 15.0 s)"


def test_usb_watch_starting_without_a_printer_and_a_listing_error(log):
    lines, sink = log
    clock, state = Clock(), {"ports": [], "fail": False}

    def ports():
        if state["fail"]:
            raise OSError("IOKit busy")
        return state["ports"]

    watch = pw.UsbWatch(ports=ports, log=sink, clock=clock)
    watch.check()
    assert lines == ["* USB watch started: no Prusa printer on USB"]
    state["fail"] = True
    watch.check()
    watch.check()                       # an error is logged once, not every second
    assert lines[-1] == "! USB watch: could not list the USB ports: OSError: IOKit busy"
    assert len(lines) == 2
    state.update(fail=False, ports=[port("COM5", None)])
    clock.t = 3
    watch.check()
    assert lines[-1] == "* USB printer CONNECTED: COM5 (USB was gone for 3.0 s)"


def test_usb_watch_thread_stops(log):
    lines, sink = log
    watch = pw.UsbWatch(ports=lambda: [], log=sink, interval=0.01).start()
    watch.stop()
    watch._thread.join(1)
    assert not watch._thread.is_alive()
    assert lines[0] == "* USB watch started: no Prusa printer on USB"


def test_no_usb_watch_while_the_serial_log_is_off():
    assert pw.start_usb_watch() is None      # conftest switches the serial log off


def test_prusalink_log_only_logs_changes_and_outages(log):
    lines, sink = log
    clock = Clock()
    link = pw.PrusaLinkLog(log=sink, clock=clock)
    link.status("IDLE")
    link.status("IDLE")
    assert lines == ["* PrusaLink state IDLE"]
    link.status("BUSY", "Homing")
    assert lines[-1] == "* PrusaLink state BUSY (was IDLE): Homing"
    clock.t = 10
    link.failed("timed out")
    clock.t = 13
    link.failed("timed out")
    assert lines[-1] == "* PrusaLink NOT reachable (last state BUSY): timed out"
    assert len(lines) == 3
    clock.t = 34
    link.status("IDLE")
    assert lines[-1] == "* PrusaLink answers again after 24 s: IDLE"
    link.status("IDLE")
    assert len(lines) == 4


class ChattySerial:
    """Has bytes waiting when opened (what a printer may send right after a restart)."""

    def __init__(self, waiting=b"", fail=None):
        self.data, self.fail, self.is_open = waiting, fail, True

    @property
    def in_waiting(self):
        return len(self.data)

    def read(self, n):
        out, self.data = self.data[:n], self.data[n:]
        return out

    def reset_input_buffer(self):
        if self.fail:
            raise self.fail

    def close(self):
        self.is_open = False


@pytest.fixture
def serial_lines(monkeypatch):
    lines = []
    monkeypatch.setattr(gc, "serial_log", lambda d, t: lines.append(f"{d} {t}"))
    monkeypatch.setattr(gc, "find_port", lambda: "COMTEST")
    monkeypatch.setattr(gc, "CONNECT_SETTLE", 0)
    monkeypatch.setattr(gc, "_ser", None)
    yield lines
    gc._closing.clear()
    monkeypatch.setattr(gc, "_ser", None)


def test_connect_logs_the_open_bytes_already_waiting_and_the_close(serial_lines, monkeypatch):
    monkeypatch.setattr(gc.serial, "Serial", lambda *a, **k: ChattySerial(b"start\r\necho: boot\n"))
    gc.connect()
    try:
        assert "* USB port COMTEST opened" in serial_lines
        assert "< (before connecting) start" in serial_lines
        assert "< (before connecting) echo: boot" in serial_lines
    finally:
        gc.disconnect()
    assert serial_lines[-1] == "* closing the USB port"


@pytest.mark.parametrize("error", [OSError(6, "Device not configured"),
                                   Exception(6, "Device not configured")])  # macOS termios.error isn't an OSError
def test_a_failed_connect_logs_why(serial_lines, monkeypatch, error):
    port = ChattySerial(fail=error)
    monkeypatch.setattr(gc.serial, "Serial", lambda *a, **k: port)
    gc.keep_link_open()
    with pytest.raises(gc.PrinterError, match="USB.*restart"):
        gc.connect()
    assert serial_lines[-2] == f"! connecting failed: {type(error).__name__}: {error}"
    assert not port.is_open and gc._ser is None and gc._device_lease is None


def test_a_port_that_cannot_be_opened_logs_why(serial_lines, monkeypatch):
    def refuse(*a, **k):
        raise serial.SerialException("could not open port COMTEST")
    monkeypatch.setattr(gc.serial, "Serial", refuse)
    with pytest.raises(serial.SerialException):
        gc.connect()
    assert any(line.startswith("! connecting failed: SerialException: could not open port")
               for line in serial_lines)
