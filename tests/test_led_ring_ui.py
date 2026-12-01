import threading

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor

from pathprogrammer import led_ring
from pathprogrammer.ui import led_ring_controls
from pathprogrammer.ui.photo_panel import PhotoPanel


class Trinkey:
    def __init__(self):
        self.connected = True
        self.allow_ack = threading.Event()
        self.allow_ack.set()
        self.commands = []
        self.connections = []

    def find(self):
        if not self.connected:
            raise led_ring.LedRingError("No CircuitPython Pixel Trinkey found.")
        return "fake Trinkey"

    def open(self, port):
        assert port == "fake Trinkey"
        link = Connection(self)
        self.connections.append(link)
        return link


class Connection:
    def __init__(self, trinkey):
        self.trinkey = trinkey
        self.closed = False

    def write(self, data):
        if not self.trinkey.connected:
            raise OSError("Trinkey unplugged")
        self.command = data
        self.trinkey.commands.append(data)
        return len(data)

    def read_until(self, *_args, **_kwargs):
        if self.command == b"HELLO\n":
            return b"LED_RING 1 20\n"
        return b"OK\n" if self.trinkey.allow_ack.wait(2) else b""

    def close(self):
        self.closed = True


@pytest.fixture
def photo_panel(qtbot, tmp_path, monkeypatch):
    trinkey = Trinkey()
    monkeypatch.delenv(led_ring_controls.DISABLE_ENV)
    monkeypatch.setattr(led_ring, "find_port", trinkey.find)
    monkeypatch.setattr(led_ring, "open_port", trinkey.open)
    monkeypatch.setattr(led_ring_controls, "POLL_MS", 50)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    photo = PhotoPanel(settings)
    qtbot.addWidget(photo)
    try:
        qtbot.waitUntil(photo.lighting.apply_btn.isEnabled)
        yield photo, trinkey, settings
    finally:
        trinkey.allow_ack.set()
        photo.shutdown()
        assert all(link.closed for link in trinkey.connections)


def test_photo_control_sets_the_whole_ring_and_locks_edits_for_capture(qtbot, monkeypatch, photo_panel):
    photo, trinkey, settings = photo_panel
    lighting = photo.lighting
    monkeypatch.setattr(led_ring_controls.QColorDialog, "getColor", lambda *_: QColor("#e04020"))
    lighting.color_btn.click()
    lighting.brightness.setValue(50)
    assert lighting.brightness.value() == 20
    lighting.brightness.setValue(10)
    assert settings.value("led_ring/color") == "#e04020"
    assert settings.value("led_ring/brightness", type=int) == 10
    assert not any(command.startswith(b"SET") for command in trinkey.commands)

    trinkey.allow_ack.clear()
    lighting.apply_btn.click()
    qtbot.waitUntil(lambda: b"SET 224 64 32 10\n" in trinkey.commands)
    assert "Applying" in lighting.status.text()
    assert not lighting.apply_btn.isEnabled()
    assert not photo.release()  # A capture cannot start while the update is still pending.

    trinkey.allow_ack.set()
    qtbot.waitUntil(lambda: "applied #E04020 at 10%" in lighting.status.text())
    assert photo.release()
    assert "locked" in lighting.status.text()
    assert not lighting.brightness.isEnabled()
    lighting.apply_btn.click()
    photo.resume()
    assert lighting.apply_btn.isEnabled()
    assert [command for command in trinkey.commands if command.startswith(b"SET")] == [b"SET 224 64 32 10\n"]


def test_trinkey_reconnect_requires_a_fresh_apply(qtbot, photo_panel):
    photo, trinkey, _ = photo_panel
    lighting = photo.lighting
    lighting.apply_btn.click()
    qtbot.waitUntil(lambda: "applied" in lighting.status.text())
    trinkey.connected = False
    qtbot.waitUntil(lambda: not lighting.apply_btn.isEnabled())
    assert trinkey.connections[0].closed
    assert photo.release()  # The ring is optional for camera workflows.

    trinkey.connected = True
    qtbot.waitUntil(lambda: len(trinkey.connections) >= 2 and "locked" in lighting.status.text())
    assert not lighting.apply_btn.isEnabled()
    photo.resume()
    assert lighting.apply_btn.isEnabled()
    assert "click Apply" in lighting.status.text()
    assert [command for command in trinkey.commands if command.startswith(b"SET")] == [b"SET 255 255 255 5\n"]
