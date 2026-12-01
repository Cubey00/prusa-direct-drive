"""USB protocol shared by Photo control and the Pixel Trinkey bench tool."""

import serial
from serial.tools import list_ports

TRINKEY_USB_ID = (0x239A, 0x8156)


class LedRingError(RuntimeError):
    pass


def find_port(requested=None):
    matches = [
        port.device for port in list_ports.comports()
        if (port.vid, port.pid) == TRINKEY_USB_ID
        and (requested is None or port.device.casefold() == requested.casefold())
    ]
    if not matches:
        if requested is not None:
            raise LedRingError(f"No CircuitPython Pixel Trinkey found on {requested}.")
        raise LedRingError("No CircuitPython Pixel Trinkey found.")
    if len(matches) > 1:
        raise LedRingError(f"Multiple Pixel Trinkey ports found: {', '.join(matches)}.")
    return matches[0]


def open_port(port):
    # pySerial uses an exclusive OS handle on Windows and an advisory lock on POSIX.
    return serial.Serial(port, baudrate=115200, timeout=1, write_timeout=1, exclusive=True)


def request(connection, command):
    connection.write((command + "\n").encode("ascii"))
    response = connection.read_until(b"\n", size=64)
    if not response.endswith(b"\n"):
        raise LedRingError(f"No complete reply to {command}. Check the Trinkey firmware and reset the board.")
    return response.rstrip(b"\r\n").decode("ascii", errors="replace")


def identify(connection):
    response = request(connection, "HELLO")
    fields = response.split()
    if len(fields) == 3 and fields[:2] == ["LED_RING", "1"] and fields[2].isdigit():
        limit = int(fields[2])
        if 0 <= limit <= 100:
            return limit
    raise LedRingError(f"Expected LED ring firmware protocol 1, got {response!r}.")


def set_color(connection, color, brightness, limit):
    if brightness > limit:
        raise LedRingError(f"The firmware limits brightness to {limit}%.")
    response = request(connection, "SET {} {} {} {}".format(*color, brightness))
    if response != "OK":
        raise LedRingError(f"The Trinkey did not acknowledge the update: {response}")
