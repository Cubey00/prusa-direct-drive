"""Apply one RGB color and brightness to the entire WS2812B ring."""

import time

PIXEL_COUNT = 8
MAX_BRIGHTNESS_PERCENT = 20  # Initial bench limit, pending a current measurement.
MAX_COMMAND_BYTES = 32


def handle_command(command, pixels):
    fields = command.split()
    if fields == [b"HELLO"]:
        return "LED_RING 1 {}\n".format(MAX_BRIGHTNESS_PERCENT).encode()
    if len(fields) != 5 or fields[0] != b"SET":
        return b"ERR expected HELLO or SET R G B brightness\n"

    values = fields[1:]
    for value in values:
        if len(value) > 3 or any(digit < 48 or digit > 57 for digit in value):
            return b"ERR expected unsigned decimal values\n"
    red, green, blue, brightness = (int(value) for value in values)
    if max(red, green, blue) > 255:
        return b"ERR RGB channels must be 0 to 255\n"
    if brightness > MAX_BRIGHTNESS_PERCENT:
        return "ERR brightness must be 0 to {}\n".format(MAX_BRIGHTNESS_PERCENT).encode()

    pixels.brightness = brightness / 100
    pixels.fill((red, green, blue))
    pixels.show()
    return b"OK\n"


def serve(port, pixels):
    port.timeout = 0
    port.write_timeout = 0.25
    line = bytearray()
    while True:
        if not port.connected:
            line = bytearray()
            time.sleep(0.01)
            continue
        waiting = port.in_waiting
        if not waiting:
            time.sleep(0.01)
            continue
        data = port.read(min(waiting, 64)) or b""
        for byte in data:
            if byte == 10:  # LF ends the command. split() also accepts CRLF.
                if line is None:
                    port.write(b"ERR command too long\n")
                else:
                    port.write(handle_command(bytes(line), pixels))
                line = bytearray()
            elif line is not None:
                # Discard the whole oversized line through its newline.
                if len(line) == MAX_COMMAND_BYTES:
                    line = None
                else:
                    line.append(byte)


def main():
    import board
    import neopixel
    import usb_cdc

    pixels = neopixel.NeoPixel(
        board.DATA, PIXEL_COUNT, auto_write=False, pixel_order=neopixel.GRB
    )
    pixels.fill((0, 0, 0))
    pixels.show()
    serve(usb_cdc.data, pixels)


if __name__ == "__main__":
    main()
