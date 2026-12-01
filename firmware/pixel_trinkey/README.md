# Pixel Trinkey LED ring bench test

## Wire and load the Trinkey

1. Unplug the Pixel Trinkey and connect its screw terminals to the eight-pixel
   ring. Connect `D` to `DIN`, `−` to `GND`, and `+` to `5V` for USB
   power. Leave `C` unused. Use the labels printed on the ring to identify
   the pads. [Adafruit wiring guide](https://learn.adafruit.com/adafruit-pixel-trinkey/neopixel-circuitpython)
2. Install the stable [CircuitPython build for the Pixel Trinkey](https://circuitpython.org/board/adafruit_pixel_trinkey_m0/).
   Double-tap reset to mount the bootloader drive and copy the board's UF2
   onto it. When it restarts, the `CIRCUITPY` drive appears. The board build
   includes the NeoPixel library. [Installation guide](https://learn.adafruit.com/adafruit-pixel-trinkey/install-circuitpython)
3. If the board already has a program, back up its files. Copy this folder's
   `code.py` and `boot.py` to the root of `CIRCUITPY`. Eject the drive,
   then unplug and reconnect so the new USB serial configuration takes effect.
   The ring should start off.

## Run from the repository root

Use the project's Python environment with `pyserial` installed. Run these
commands one at a time, checking that all eight LEDs show the requested color
and respond to the brightness change.

```sh
python tools/led_ring_test.py identify
python tools/led_ring_test.py set 255 0 0 10
python tools/led_ring_test.py set 0 255 0 10
python tools/led_ring_test.py set 0 0 255 10
python tools/led_ring_test.py set 255 255 255 5
python tools/led_ring_test.py set 255 255 255 10
python tools/led_ring_test.py off
```

The tool finds the Pixel Trinkey by USB ID and verifies the firmware handshake
before applying any color. If several Trinkeys are connected, list the ports
with `python -m serial.tools.list_ports -v` and select the intended device
with a command such as `python tools/led_ring_test.py --port COM5 identify`.
On macOS, use the Trinkey's `/dev/cu.usbmodem…` name.
Close Touch Path Programmer before using the bench tool. **Photo control**
holds the USB data port while the app is open.

The firmware reports a 75% limit for this eight-LED ring on a USB port or
powered hub with at least 500 mA available. At 75% white, budget about 360 mA
for the ring, plus power for the Trinkey. [NeoPixel power guide](https://learn.adafruit.com/adafruit-neopixel-uberguide/powering-neopixels)
To update an installation that still reports 20%, close the app and copy the new
`code.py` to `CIRCUITPY`, then rerun `identify` to check the reported limit.
Unplug and reconnect the Trinkey to check that it starts off again. Repeat
the test with the printer connected to verify port selection.
