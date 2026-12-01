import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pathprogrammer import led_ring
from tools import led_ring_test

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = runpy.run_path(str(ROOT / "firmware" / "pixel_trinkey" / "code.py"))


class Pixels:
    def __init__(self):
        self.brightness = 1.0
        self.colors = [(0, 0, 0)] * 8
        self.frames = []

    def fill(self, color):
        self.colors[:] = [color] * len(self.colors)

    def show(self):
        self.frames.append((self.brightness, tuple(self.colors)))


class HostConnection:
    def __init__(self, respond):
        self.respond = respond
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def write(self, data):
        self.sent.append(data)
        return len(data)

    def read_until(self, *_args, **_kwargs):
        return self.respond(self.sent[-1])


def usb_port(device, vid, pid):
    return SimpleNamespace(device=device, vid=vid, pid=pid)


@pytest.fixture
def bench(monkeypatch):
    pixels = Pixels()
    link = HostConnection(lambda command: FIRMWARE["handle_command"](command, pixels))
    trinkey = usb_port("COM5", *led_ring.TRINKEY_USB_ID)
    printer = usb_port("COM3", 0x2C99, 1)
    monkeypatch.setattr(led_ring.list_ports, "comports", lambda: [printer, trinkey])

    def open_port(port, **_kwargs):
        assert port == trinkey.device
        return link

    monkeypatch.setattr(led_ring.serial, "Serial", open_port)
    return pixels, link


def test_identify_set_and_off_use_the_same_protocol_on_both_sides(bench, capsys):
    pixels, link = bench
    assert led_ring_test.main(["identify"]) == 0
    assert "maximum brightness 75%" in capsys.readouterr().out
    assert led_ring_test.main(["--port", "com5", "set", "255", "180", "100", "75"]) == 0
    assert led_ring_test.main(["off"]) == 0
    assert link.sent == [b"HELLO\n", b"HELLO\n", b"SET 255 180 100 75\n",
                         b"HELLO\n", b"SET 0 0 0 0\n"]
    assert pixels.frames == [(0.75, ((255, 180, 100),) * 8), (0.0, ((0, 0, 0),) * 8)]


def test_firmware_starts_the_external_ring_off(monkeypatch):
    pixels = Pixels()
    pixels.fill((255, 255, 255))
    data_pin = object()
    data_port = object()

    def make_pixels(pin, count, *, auto_write, pixel_order):
        assert (pin, count, auto_write, pixel_order) == (data_pin, 8, False, "GRB")
        return pixels

    def serve(port, output):
        assert (port, output) == (data_port, pixels)
        assert pixels.frames == [(1.0, ((0, 0, 0),) * 8)]

    monkeypatch.setitem(sys.modules, "board", SimpleNamespace(DATA=data_pin))
    monkeypatch.setitem(sys.modules, "neopixel", SimpleNamespace(NeoPixel=make_pixels, GRB="GRB"))
    monkeypatch.setitem(sys.modules, "usb_cdc", SimpleNamespace(data=data_port))
    main = FIRMWARE["main"]
    monkeypatch.setitem(main.__globals__, "serve", serve)
    main()


@pytest.mark.parametrize("command", [
    b"SET 256 0 0 10",
    b"SET -1 0 0 10",
    b"SET 0 0 0 76",
    b"SET 0 0 0",
    b"SET 0 0 2.5 10",
    b"SET 0 0 0 10 EXTRA",
])
def test_firmware_rejects_invalid_commands_without_changing_the_light(command):
    pixels = Pixels()
    handle = FIRMWARE["handle_command"]
    assert handle(b"SET 0 30 255 10", pixels) == b"OK\n"
    assert handle(command, pixels).startswith(b"ERR ")
    assert pixels.frames == [(0.1, ((0, 30, 255),) * 8)]
    assert pixels.brightness == 0.1
    assert pixels.colors == [(0, 30, 255)] * 8


def test_firmware_assembles_partial_lines_and_recovers_after_an_oversized_line():
    class EndOfInput(Exception):
        pass

    class BoardPort:
        chunks = iter([b"HEL", b"LO\r\n" + b"x" * 40, b"SET 255 0 0 10\nSET 0 0", b" 255 5\n"])

        @property
        def connected(self):
            try:
                self.data = next(self.chunks)
            except StopIteration:
                raise EndOfInput from None
            return True

        @property
        def in_waiting(self):
            return len(self.data)

        def read(self, size):
            assert size == len(self.data)
            return self.data

    port = BoardPort()
    replies = []
    port.write = replies.append
    pixels = Pixels()
    with pytest.raises(EndOfInput):
        FIRMWARE["serve"](port, pixels)
    assert replies == [b"LED_RING 1 75\n", b"ERR command too long\n", b"OK\n"]
    assert pixels.frames == [(0.05, ((0, 0, 255),) * 8)]


def test_host_respects_the_reported_limit(bench, capsys):
    pixels, link = bench
    assert led_ring_test.main(["set", "255", "255", "255", "76"]) == 1
    assert link.sent == [b"HELLO\n"]
    assert pixels.frames == []
    assert "limits brightness to 75%" in capsys.readouterr().err


@pytest.mark.parametrize("reply", [b"", b"LED_RING 1 20", b"LED_RING 2 20\n", b"ok\n"])
def test_host_refuses_to_set_without_a_valid_handshake(bench, reply):
    pixels, link = bench
    link.respond = lambda _: reply
    assert led_ring_test.main(["off"]) == 1
    assert link.sent == [b"HELLO\n"]
    assert pixels.frames == []


def test_host_does_not_open_the_printer_port(bench, capsys):
    _, link = bench
    assert led_ring_test.main(["--port", "COM3", "off"]) == 1
    assert link.sent == []
    assert "No CircuitPython Pixel Trinkey found on COM3" in capsys.readouterr().err
