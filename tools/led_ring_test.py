"""Bench-test the Pixel Trinkey over USB using pySerial."""

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # Keep direct invocation by file path working.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pathprogrammer import led_ring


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
        port = led_ring.find_port(args.port)
        with led_ring.open_port(port) as connection:
            limit = led_ring.identify(connection)
            if args.action == "identify":
                print(f"{port}: LED ring protocol 1, maximum brightness {limit}%.")
                return 0
            led_ring.set_color(connection, color, brightness, limit)
    except (OSError, led_ring.LedRingError) as error:
        print(f"LED ring: {error}", file=sys.stderr)
        return 1

    print(f"{port}: set RGB{color} at {brightness}%.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
