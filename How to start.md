# How to start

Step by step: what you need to do the **first time** on a laptop to use the Touch Path Programmer.
After that, you simply start it with the shortcut on your desktop.

This guide assumes **Windows**. For a Mac, see [docs/macos-setup.md](docs/macos-setup.md).

| Step | What | How often |
|---|---|---|
| 1 | Install Python | once per laptop |
| 2 | Git and getting the code | once per laptop |
| 3 | Install the Python packages | once, and after a new `requirements.txt` |
| 4 | Install PrusaSlicer | once per laptop |
| 5 | Install the IDS peak SDK (camera driver) | once per laptop |
| 6 | Network cable and fixed address | once per laptop |
| 7 | Create the shortcut | once per laptop |
| 8 | First start: PrusaLink password | once per laptop |
| 9 | Check that everything works | a quick look every time |

---

## Step 1: install Python

1. Download **Python 3.12** (64-bit) from [python.org/downloads](https://www.python.org/downloads/).
2. On the first screen of the installer, tick **"Add python.exe to PATH"**.
3. Click **Install Now**.
4. Check it: open a command prompt (Windows key, type `cmd`) and type:

   ```bash
   python --version
   ```

   You should see `Python 3.12.x`.

## Step 2: Git and getting the code

1. Install **Git** from [git-scm.com](https://git-scm.com/download/win). The default settings are
   fine.
2. Get the code and switch to the team branch:

   ```bash
   git clone https://github.com/Cubey00/prusa-direct-drive.git
   ```

   ```bash
   cd prusa-direct-drive
   ```

   ```bash
   git checkout development-bep-groep
   ```

3. To get the newest version later, run this in that folder:

   ```bash
   git pull
   ```

> **Note:** do **not** put the firmware repository (`prusa-direct-drive-firmware`) in this folder or
> in the folder above it. It belongs somewhere separate.

## Step 3: install the Python packages

In the `prusa-direct-drive` folder:

```bash
python -m pip install -r requirements.txt
```

This installs everything the program uses, among others PySide6 (the windows), numpy, scipy,
trimesh, OpenCV, astropy, pyserial (USB to the printer), requests (PrusaLink), tifffile (photos)
and the camera's Python packages, `ids_peak` and `ids_peak_ipl`.

Do you later get a message like *"No module named …"*? Then run this command again: a package has
probably been added.

## Step 4: install PrusaSlicer

The program uses PrusaSlicer to slice the print plates and to show G-code in 3D.

1. Download **PrusaSlicer 2.9 or newer** from
   [prusa3d.com/page/prusaslicer_424](https://www.prusa3d.com/page/prusaslicer_424/). Older versions
   do not know the Core One.
2. Install it in the default location (`C:\Program Files\Prusa3D\PrusaSlicer`). The program looks
   for it there by itself.

Is PrusaSlicer somewhere else? Then put its path in `slicing/config.py` at `SLICER_EXE`.

## Step 5: install the IDS peak SDK (camera driver)

The Python packages from step 3 talk to the camera through the **IDS peak SDK**. It contains the
USB3 driver and has to be installed separately. Without the SDK the camera panel says:
*"IDS peak SDK (camera driver) is not installed on this computer"*.

1. Go to [ids-imaging.com](https://www.ids-imaging.com) → **Downloads**, choose your camera and
   download **IDS peak** for Windows (64-bit). Preferably choose the same series as the Python
   package (`ids_peak` 1.17).
2. Run the installer **as administrator** and leave the **USB3 Vision driver** ticked.
3. **Restart the laptop.** The installer sets the environment variable `GENICAM_GENTL64_PATH`; it
   is only seen everywhere after a restart.
4. Connect the camera to a **USB 3 port** (blue, or marked "SS").
5. If you like, check it with **IDS peak Cockpit**, which is installed with the SDK: the camera
   should be in its list.

If you do not need a camera, you can skip this step. The rest of the program works without it.

## Step 6: network cable and fixed address (for PrusaLink and the force data)

Printing from the program (PrusaLink) and the load cell's force data go over a **network cable
straight from the printer to the laptop**. The network socket in the wall at the TU does not work
for this.

The full procedure is in [docs/connecting-the-printer.md](docs/connecting-the-printer.md). In
short:

1. Connect a network cable from the printer to your laptop (if needed through a USB-to-Ethernet
   adapter).
2. Give your laptop the fixed address `192.168.50.1` once. To do so, run
   [printer_network/laptop_setup.ps1](printer_network/laptop_setup.ps1) **as administrator**. The
   script also adds the firewall rule for the force data (UDP 8514). Undo it with
   `laptop_undo.ps1`.
3. The printer is already at `192.168.50.2`. If that is no longer the case after a reset, follow
   step 1 of [docs/connecting-the-printer.md](docs/connecting-the-printer.md).
4. Also connect the printer's **USB cable** to the laptop. The program controls the printer over it
   (moving, calibrating, touching). The program finds the printer by itself. If it does not, it
   says *"No Prusa printer found"*: check that the cable is plugged in properly and the printer is
   on.

Your laptop keeps using Wi-Fi (eduroam) for the internet.

> **Firmware:** the program works with the **team firmware** (Core One, 6.10.1xx, with among other
> things the modified M410 stop and the limits of the spacer blocks). On a printer with standard
> Prusa firmware, moving, calibrating and touching do not work properly. The printer in the lab
> already runs it. To put it on another printer (once per printer), see
> [Printer firmware](README.md#printer-firmware-once-per-printer) in the README.

## Step 7: create the shortcut

In the `prusa-direct-drive` folder, create the shortcut once:

```bash
python tools/make_shortcut.py
```

There is now a **"Touch Path Programmer"** shortcut (with the blue logo) on your desktop and in the
project folder. Double-clicking it starts the program, without a black command window.

You can also start it without the shortcut, from the project folder:

```bash
python -m pathprogrammer
```

## Step 8: first start and setting up PrusaLink

1. Start the program with the shortcut.
2. In the **Printer (PrusaLink)** box, click **Printer settings...**
3. Enter the **password**. You find it on the printer under **Settings > Network > PrusaLink**; the
   user is `maker` and the address `192.168.50.2` is already filled in. If the printer has an
   **API key** instead of a password, enter that.
4. Click **Test connection**. You should see *"Connected: printer is …"*. Then click **Save**.

The password is only stored on this laptop, not in the repository. From now on the program connects
by itself as soon as the printer is connected. The top left of the printer box then shows
**● Connected**.

## Step 9: check that everything works

| Where | What you should see | If not |
|---|---|---|
| Printer (PrusaLink) | **● Connected** and the printer status | Cable, fixed address (step 6), password (step 8) |
| Photo control | Live camera image, **Take photo** is blue | SDK (step 5), camera on USB 3, laptop restarted |
| Print plates | After **Mini test set**: "All plates sliced" | PrusaSlicer 2.9+ (step 4) |
| Calibration | With **More calibration options > Start manual calibration**: the steps in the calibration window, no error about the printer | USB cable to the printer, printer on |

---

## After that: how to use the program

The [README](README.md) explains every button. The usual day in short:

1. **Make plates.** In **Print plates**, choose the filament that is in the printer and import:
   **Dataset...** (your own parts, laid out 8 × 7 on a plate), **Mini test set** (two small test
   parts), **MNIST 3D…** (Tactile MNIST digits) or **Large object…** (one large object alone on a
   plate, e.g. a relief map, touched on a grid). The program lays them out with three cones and
   slices them. The selected plate is loaded as the model right away. A plate you imported before
   has to be imported again after a layout change (`git pull`).
2. **Sensor in its holder.** Before every print the sensor hangs in its **magnetic holder** at the
   front-left of the frame, not on the head. You hang it back there **by hand** after measuring.
   On a new laptop the program does not know where the sensor is yet: the first **Pick up sensor
   head** asks you.
3. **Print and measure (the normal way).** Click **Print and measure** in the Printer box. It
   prints the plate, waits until the print is finished, picks the sensor up from its holder, homes
   X and Y again, calibrates the three cones and runs the whole measuring procedure, all by itself.
   With **Notifications...** your phone gets a message when it is done or when something needs you.
   Keep the program open and the laptop awake. **Home and measure** does the same for a plate that
   is already printed and on the bed.
4. **Or step by step.** **Print this plate** (stay with the printer for the first layer), then
   **Pick up sensor head** (Measure box), then the blue **Calibrate** (finds all three cones with
   touches and photos; camera and light on), then **Do whole measuring procedure**. Under **More
   calibration options** are the sensor offset (the calibration measures it itself), a two-cone
   calibration and **Start manual calibration**.
5. **Measure.** **Do whole measuring procedure** homes X and Y, then for every part: goes 3 mm
   above it, touches it slowly, presses the set number of steps (each **Down per step** deeper,
   stopping at **Max force**) with a photo at every step, and (with **Slide after deepest touch**
   in the Printer box) slides 1 mm in +X, −X, +Y and −Y with a photo each. For MNIST and large
   objects the Measure box shows the grid settings (**Grid spacing**, e.g. 10 mm = a touch every
   cm) and **Preview touch plan…**. By hand: **Hover 3 mm above point 1**, **Move very slowly
   until the sensor touches the object**, **Go 0.1 mm down**, **Go to next point**. STOP ends any
   move at once.
6. **Results.** Each run gets its own folder named after the date and start time, with all photos,
   `measurements.csv`, `procedure.json` (per photo the object, indentation, force and position;
   per part the full load cell trace from 1 s before the first touch to 1 s after the last) and
   `run_manifest.json` (settings, calibration and software version of that run). Check a folder
   with `python -m pathprogrammer.validate_run <folder>`.
7. **Photos and light.** **Photo control** always shows the live camera image. **Take photo**
   saves a TIFF in `photos/` (or the folder chosen with **Folder...**). Below the image you set
   the **exposure** and the **gain**. For a [Pixel Trinkey LED ring](firmware/pixel_trinkey/README.md),
   choose a color and brightness in **LED ring** and click **Apply** (**0%** switches it off), or
   let **Balance LED ring** pick the color, brightness and exposure for an even image.
8. **Touch programs.** Open **Points in ascending order**, place points on the model and start
   with **Execute program**. The red **STOP** always works.

## Common problems

- **"No Prusa printer found"**: the USB cable is not plugged in properly, or the printer is off.
  With two Prusas connected, choose the port with `PORT_OVERRIDE` in `gantry_controls.py`.
- **Printer not reachable (PrusaLink)**: check the network cable and the fixed address. In a
  command prompt, `ping 192.168.50.2` should get an answer.
- **No force data**: the firewall rule for UDP 8514 is missing; run `laptop_setup.ps1` again as
  administrator. If the printer asks on its screen to confirm a metrics address, confirm it.
- **"Bed up" is refused during calibration**: the sensor feels more than 100 g, so it is already
  pressing on the cone. Lower the bed a little. If it happens while the sensor is not touching
  anything, the load cell has drifted.
- **The program does not start after a `git pull`**: run
  `python -m pip install -r requirements.txt` again.
- **"Sensor: unknown" (red, Measure box)**: the program does not know whether the sensor is on the
  head or in its holder (new laptop, or a pickup that did not finish). Click **Pick up sensor
  head** and answer where it is. The printer is not homed while this is unknown.
- **The head knocks into the holder or a cone when homing**: hang the sensor in its holder and
  make sure the head is right of the holder before homing; the printer homes Y (towards the door)
  first.
- **Settings of the setup** (work area, cones, force limits, sensor offset) are all in
  `machine_settings.toml`. Change them there, nowhere else.
