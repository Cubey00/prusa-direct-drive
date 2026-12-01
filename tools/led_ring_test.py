"""Bench-test the Pixel Trinkey over USB using pySerial."""

import argparse
import sys

import serial
from serial.tools import list_ports

TRINKEY_USB_ID = (0x239A, 0x8156)


def find_port(requested):
    matches = [
        port.device for port in list_ports.comports()
        if (port.vid, port.pid) == TRINKEY_USB_ID
        and (requested is None or port.device.casefold() == requested.casefold())
    ]
    if not matches:
        if requested is not None:
            raise RuntimeError(f"No CircuitPython Pixel Trinkey found on {requested}.")
        raise RuntimeError("No CircuitPython Pixel Trinkey found. Check the USB connection and firmware.")
    if len(matches) > 1:
        raise RuntimeError(f"Multiple Pixel Trinkey ports found. Use --port with one of {', '.join(matches)}.")
    return matches[0]


def request(connection, command):
    connection.write((command + "\n").encode("ascii"))
    response = connection.read_until(b"\n", size=64)
    if not response.endswith(b"\n"):
        raise RuntimeError(f"No complete reply to {command}. Check the Trinkey firmware and reset the board.")
    return response.rstrip(b"\r\n").decode("ascii", errors="replace")


def identify(connection):
    response = request(connection, "HELLO")
    fields = response.split()
    if len(fields) == 3 and fields[:2] == ["LED_RING", "1"] and fields[2].isdigit():
        limit = int(fields[2])
        if 0 <= limit <= 100:
            return limit
    raise RuntimeError(f"Expected LED ring firmware protocol 1, got {response!r}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="Select a Pixel Trinkey port, such as COM5 or /dev/cu.usbmodem123")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("identify", help="Check firmware and report the brightness limit")
    commands.add_parser("off", help="Turn the entire ring off")
    set_ring = commands.add_parser("set", help="Apply one color and brightness to all eight LEDs")
    for channel in ("red", "green", "blue"):
        set_ring.add_argument(channel, type=int, help="Color channel from 0 to 255")
    set_ring.add_argument(
        "brightness", type=int, help="Brightness percentage from 0 to 100, subject to the firmware limit"
    )
    args = parser.parse_args(argv)

    if args.action == "set":
        color = args.red, args.green, args.blue
        if any(not 0 <= value <= 255 for value in color):
            parser.error("RGB channels must be 0 to 255.")
        if not 0 <= args.brightness <= 100:
            parser.error("Brightness must be 0 to 100 percent.")
        brightness = args.brightness
    else:
        color = (0, 0, 0)
        brightness = 0

    try:
        port = find_port(args.port)
        with serial.Serial(port, baudrate=115200, timeout=1, write_timeout=1) as connection:
            limit = identify(connection)
            if args.action == "identify":
                print(f"{port}: LED ring protocol 1, maximum brightness {limit}%.")
                return 0
            if brightness > limit:
                raise RuntimeError(f"The firmware limits brightness to {limit}%.")
            response = request(connection, "SET {} {} {} {}".format(*color, brightness))
            if response != "OK":
                raise RuntimeError(f"The Trinkey did not acknowledge the update: {response}")
    except (OSError, RuntimeError) as error:
        print(f"LED ring: {error}", file=sys.stderr)
        return 1

    print(f"{port}: set RGB{color} at {brightness}%.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
