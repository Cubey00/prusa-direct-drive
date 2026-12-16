# Touch Path Programmer (prusa-direct-drive)

Python software that uses a **Prusa Core One** as a precise 3-axis gantry for materials research.
It prints test parts, finds the printed plate again with a **tactile sensor** mounted on the print
head, touches every part with a known force via the printer's **load cell**, and takes a photo with
an **IDS camera** at every indentation step.

Everything is driven from one desktop program, the **Touch Path Programmer**. This README explains
all of it: installing, printing, calibrating, measuring, the other tools, settings, safety and
troubleshooting. Deeper background is in the [`docs/`](docs) folder (linked where relevant).

Automatic sleep prevention is requested while either application is open (on Windows the screen also stays on). Keep the laptop on AC
power with the lid open; see [sleep prevention and validation](docs/sleep-prevention.md).

---

## Contents

1. [What you need](#1-what-you-need)
2. [First-time setup (Windows)](#2-first-time-setup-windows)
3. [Starting the program](#3-starting-the-program)
4. [The main window](#4-the-main-window)
5. [Workflow: from parts to measurements](#5-workflow-from-parts-to-measurements)
6. [The other tabs](#6-the-other-tabs)
7. [Settings](#7-settings)
8. [Safety](#8-safety)
9. [Troubleshooting](#9-troubleshooting)
10. [Files the program writes](#10-files-the-program-writes)
11. [For developers](#11-for-developers)
12. [More documentation](#12-more-documentation)

---

## 1. What you need

| Item | Notes |
|---|---|
| Prusa **Core One** with the **team firmware** | Separate repository `Cubey00/prusa-direct-drive-firmware` (6.10.1xx). It contains the immediate M410 stop and the travel limits of the spacer blocks. Standard Prusa firmware does **not** work for moving, calibrating and touching. How to put it on the printer: [Printer firmware](#printer-firmware-once-per-printer). |
| Spacer block on the X rail end | It stops the head 51 mm early on the right. The front (Y) spacers were removed for the sensor holder, so the nozzle reaches X −2..201 and Y −19..221 (`[printer] travel` in `machine_settings.toml`, the same limits as the team firmware). The software keeps everything inside that. |
| Tactile sensor + its bracket on the print head | The sensor clicks onto the head with magnets. The head picks it up by itself from its holder after a print (**Pick up sensor head**, or **Print and measure**). The magnets don't let go by themselves: you hang it back in the holder **by hand** before the next print. |
| **Sensor holder** (magnetic), front-left of the frame | Holds the sensor while the printer prints. The front (Y) spacers were removed to make room for it. Its X is set with **Holder X...** in the Measure box (`[dock]` in `machine_settings.toml`). Never let the head home in front of it: the printer homes Y towards the door first, and the app parks the head to the right of the holder before every print. |
| IDS camera (USB 3) + 5 V LED lighting | Photo control can drive a WS2812B ring through a Pixel Trinkey. See the [wiring and firmware setup](firmware/pixel_trinkey/README.md). Manual lighting also works. |
| A Windows laptop (macOS also works, see [docs/macos-setup.md](docs/macos-setup.md)) | |
| A **USB cable** printer → laptop | Moving, calibrating and touching go over USB. |
| A **network cable** printer → laptop | Printing (PrusaLink) and the force data go over Ethernet. The TU wall sockets do **not** work. |

---

## 2. First-time setup (Windows)

Do this once per laptop. The full step-by-step version with screenshots-in-words is in
[How to start.md](How%20to%20start.md).

On a Mac, use the [macOS install and camera guide](docs/macos-setup.md) and the
[macOS direct Ethernet setup](docs/connecting-the-printer.md#macos).

1. **Python 3.12 (64-bit)** from [python.org](https://www.python.org/downloads/). Tick
   **"Add python.exe to PATH"** in the installer.
2. **Git** from [git-scm.com](https://git-scm.com/download/win), then get the code:
   ```bash
   git clone https://github.com/Cubey00/prusa-direct-drive.git
   cd prusa-direct-drive
   git checkout development-bep-groep
   ```
   Later updates: `git pull` in that folder. Never put the firmware repository inside this folder
   or the folder above it.
3. **Python packages** (again after every `git pull` that changes `requirements.txt`):
   ```bash
   python -m pip install -r requirements.txt
   ```
4. **PrusaSlicer 2.9 or newer** in its default place (`C:\Program Files\Prusa3D\PrusaSlicer`).
   Older versions do not know the Core One. Somewhere else? Set `SLICER_EXE` in `slicing/config.py`.
5. **IDS peak SDK** (camera driver) from [ids-imaging.com](https://www.ids-imaging.com), installed as
   administrator with the USB3 Vision driver, then **restart the laptop**. Connect the camera to a
   blue USB 3 port. (Skip this if you don't need the camera.)
6. **Network cable and fixed address**: plug the cable from the printer into the laptop and run
   [`printer_network/laptop_setup.ps1`](printer_network/laptop_setup.ps1) **as administrator** once.
   It gives the laptop `192.168.50.1` (no gateway, so internet stays on Wi-Fi) and opens UDP port
   8514 for the force data. The printer is already at `192.168.50.2`. Undo with `laptop_undo.ps1`.
   Details, macOS and troubleshooting: [docs/connecting-the-printer.md](docs/connecting-the-printer.md).
7. **Shortcut**: `python tools/make_shortcut.py` puts **Touch Path Programmer** on the desktop.
8. **PrusaLink password**: start the program, click **Printer settings...** in the
   *Printer (PrusaLink)* box, enter the password from the printer (*Settings > Network > PrusaLink*;
   user `maker`), **Test connection**, **Save**. It is stored on this laptop only.

**Check:** *Printer (PrusaLink)* shows **● Connected**, *Photo control* shows a live image,
**Mini test set** ends with "All plates sliced", and **More calibration options > Start manual
calibration** opens its window without a printer error.

### Printer firmware (once per printer)

The printer needs the **team firmware** (repository
[`Cubey00/prusa-direct-drive-firmware`](https://github.com/Cubey00/prusa-direct-drive-firmware),
based on Prusa firmware 6.10, versions `6.10.1xx`). A printer that already runs it shows that
version in its *Info* menu (*Version info*); then there is nothing to do. Otherwise:

1. **Get the code somewhere else**, never inside the `prusa-direct-drive` folder or the folder
   above it (the two repositories must stay apart):
   ```bash
   git clone https://github.com/Cubey00/prusa-direct-drive-firmware.git
   ```
2. **Build it for the Core One** (needs Python 3.8+ with `requests`; the script downloads the
   compiler itself):
   ```bash
   cd prusa-direct-drive-firmware
   python utils/build.py --preset coreone --build-type release
   ```
   The firmware file (`.bbf`) ends up in `build/products/`.
3. **Unlock the printer for custom firmware, once:** Prusa printers only load their own signed
   firmware until the small *appendix* (safety seal) on the xBuddy board is broken off. Follow
   Prusa's article [Flashing custom firmware](https://help.prusa3d.com/article/zoiw36imrs-flashing-custom-firmware).
   This is permanent and affects the warranty: agree on it with the printer's owner first.
4. **Flash:** put the `.bbf` in the root folder of a FAT32 USB stick, put the stick in the printer
   and restart it. The printer asks whether to install the firmware: choose **Yes**.
5. **Check** in the *Info* menu (*Version info*) that the version is the team's `6.10.1xx`, and that the
   network address is still `192.168.50.2` (after a firmware update it can be reset: see
   [docs/connecting-the-printer.md](docs/connecting-the-printer.md)).

Do not flash a stick that holds another `.bbf` by accident: when the printer asks at a restart
whether to install firmware you did not mean to, choose **No**.

---

## 3. Starting the program

Double-click **Touch Path Programmer** on the desktop, or from the project folder:

```bash
python -m pathprogrammer
```

The program reopens your last import and plate by itself. It talks to the printer through a
hidden helper process (the *calibrator*, `GUI.py --link ... --hidden`) that starts when needed and
closes with the program. **Only one program may use the printer at a time**: close the Touch Path
Programmer before using another tool on the printer, and after `git pull` restart it completely.

---

## 4. The main window

Three tabs:

| Tab | For |
|---|---|
| **Print, calibration & touch** | The daily work: plates, printing, calibration, measuring, photos. |
| **Camera focus** | At which distance is the camera sharpest (focus over the field, MTF/SFR). See [section 6](#6-the-other-tabs). |
| **Positioning Repeatability (Guided)** | The camera XY measurements one test at a time, step by step. Start here. See [section 6](#6-the-other-tabs). |
| **Positioning Repeatability** | Manual dial-gauge sequences and automated camera XY measurements. See [section 6](#6-the-other-tabs). |

On the first tab:

- **Left column**: **Print plates** (import, filament, plates), **Printer (PrusaLink)** (print,
  status), **Calibration** (the blue **Calibrate** button; the rest under **More calibration
  options**).
- **Centre**: **Photo control** (live camera image, **Take photo**, exposure, gain, LED ring), a small model
  preview with the folded **Model control** (rotate the model, add touch points by clicking); click
  the **Model** header to fold the preview and its controls away together.
- **Right column** (scrolls): the folded points list, **Measure** (the measuring buttons and
  settings; click its header to fold it away), **Printer activity**, the live force graph, and the
  run controls with the red **STOP**.

**Printer activity** is the one place that tells what is going on. *Printer now* says what the USB
link is busy with at this moment (e.g. *homing X and Y for 12 s - last command: G28 X Y*, *touching
the object (slow approach)*, *sliding the sensor sideways*, or *idle*), live, as reported by the
calibrator. *Print job* is the PrusaLink state (printing, finished, not reachable...). Below that
the newest message of Measure, the procedures, Print/Home and measure and the calibration, and a log
of every message with its time, so you can read back what happened. The old status lines under
Measure, Calibrate and in the Printer box are gone; their messages all land here.

---

## 5. Workflow: from parts to measurements

### 5.1 Make print plates

1. In **Print plates**, choose the **filament** that is loaded in the printer. The printer refuses
   G-code made for another filament type.
2. Click **Dataset...** and choose **Whole folder...** (every `.stl` / `.3mf` part in a folder, STL in
   mm) or **Single files...** (pick one or more part files; Ctrl/Shift-click for several), or use
   **Test set** (30 shapes) or **Mini test set** (a 5 mm square and a 5 mm dome). A folder goes to
   `plates/<folder name>/`, one file to `plates/<file name>/`, several files to
   `plates/<their folder>_selection/` (a new selection from that folder replaces the previous one).
3. The program checks every part and lays them out on plates:
   - a fixed raster of **8 × 7 = 56 cells** of 20 mm per plate, filled row by row from the front left
     (the usable area is bed X 0–200, Y 26–179: the first 2.6 cm at the door stay free,
     because printing at the very front the head knocks the sensor out of its holder; the back is limited by how far
     back the sensor reaches, the right by the X spacer block);
   - three **cones F1 (front left), F2 (back right), F3 (back left)** on every plate, used to find
     the plate again;
   - parts are **rejected** when the footprint is over 15 × 15 mm, the height over 50 mm, or they
     need support (overhangs steeper than 45°). The reasons are shown and kept in `summary.json`.
   - parts are taken in **file-name order**: number them (`001_…`, `002_…`) to control the order.
4. It slices every plate right away into `plates/<dataset folder name>/`. 100 parts → 2 plates.
5. Select a plate in the list: it opens as the model. **Show in 3D** opens its G-code in the viewer.

**After a software update that changes printing, import again**: settings like the purge line and
speeds are baked into the G-code when slicing; old plates keep the old behaviour.

What the slicing adds on top of Prusa's profile (because of the spacer blocks and the small parts):

- the **purge line** is moved to where the nozzle can reach and away from the sensor holder: at the
  back right, just behind the skirt (Y 184, X 199 → 149 instead of Prusa's 249 → 199 at the front,
  behind the X spacer block, where the nozzle would start empty). Plates sliced before 2026-12-08
  still purge at the front (X 80 → 30 at Y 47, or Y −2.5 for plates sliced earlier that day):
  import them again;
- slower printing for small parts (walls 40/60 mm/s, small perimeters 30, infill 100, max
  100 mm/s, gentle accelerations), **1 skirt loop** to prime the nozzle and a **2 mm brim**;
- quicker start: only 5 bed probe points, and no wait for the bed frame to warm up.

#### Tactile MNIST benchmark plates

In **Print plates**, click **MNIST 3D…**. When the optional packages are missing, the app offers
to install them in its Python environment and continue with the selected inputs. To set up the
importer manually, run `python -m pip install datasets manifold3d` in that same environment.

The importer defaults to the pinned `printed_test` split of 100 previously printed digits. Select
the **i** beside an input for its explanation. For a pilot, enter a sample limit to take the first
entries in the split, or enter comma-separated upstream IDs such as `712, 2202` and leave the
limit at **Full split**. Reuse the dataset revision and IDs to prepare the same digits again.
The first import downloads the dataset, so it needs internet. Started from the shortcut, the
app has no console: download progress and other library output go to
`%TEMP%\touch-path-programmer.log`, which is the place to look when an import fails.

**Small** plates support both centered and random-offset runs. A small diameter fraction of
0.5 with a 22 mm active sensor fits the whole digit inside an 11 mm circle. **Large** plates
hold one digit for a grid scan. A multiple of 2 gives the digit a longest XY side of 44 mm with
that sensor. The import dialog shows the size for the current inputs. Keep the same printed
height when comparing scales. Set `active_diameter` in `[sensor]` in `machine_settings.toml`
to match the fitted sensor before importing plates.

After printing, calibrate **All 3 cones** on the benchmark plate. In **Measure → Tactile
MNIST**, choose the protocol. Select the **i** beside a setting for its explanation.
Centered takes one touch per digit. Random offsets take the requested number per digit and
reuse the same plan with the same seed, plate and settings. Grid rows run along bed Y and
columns run along X. **Preview touch plan…** shows the locations, clearance and grid coverage.

The requested stroke is **Down per step** multiplied by **Steps**. The first-contact bed
clearance reserves at least 1 mm for stroke, plus **Bed clearance margin** and **Z uncertainty**.
For example, ten 0.1 mm steps with a 0.5 mm margin and 0.3 mm Z uncertainty require at least
1.8 mm at first contact. The planner also checks the housing and nearby parts. **XY uncertainty**
allows for lateral positioning error. The plate's position comes from the three calibrated cones
(rotation + shift, no scale: the plate is not scaled, so the cones' errors are averaged). Each cone
must lie within the XY uncertainty of that fit; when one does not, the run goes on with the best
two cones (the touch targets' source then says *cone N left out of the XY fit*), and it only stops
when no two cones agree. The benchmark uses **Slow speed** for the entire contact
search. Start acquisition with **Do whole measuring procedure**.

`procedure.json` records the dataset revision, sample IDs, scales, positions and outcomes. Grid
runs also write `grid-contact.png` with photos at zero indentation and markers for empty and
missed cells. Use the same preview controls to verify the clearance settings for the hardware
pilot.

The upstream repository and mesh dataset license are recorded in the
[Tactile MNIST implementation plan](docs/tactile-mnist-implementation-plan.md).

#### Large objects (e.g. a relief map) scanned on a grid

To feel a large object all over, for example a relief map of Delft that is later rebuilt from the
touch data: in **Print plates**, click **Large object…** and pick the `.stl` or `.3mf` (in mm).
The dialog can scale the **Longest side** (X and Y together) and the **Height**, turn it a
**quarter turn**, **Cap height at** a given height (everything above is flattened), and shows
the printed size. The object is placed alone in the middle of the
plate, between the three cones, and sliced like any plate (`plates/<name>-<date>/`).

**How big?** At most **160 × 143 mm** (X × Y) fits between the cones. Up to **140 × 143 mm**
every grid point can be touched; on a wider object the points next to the cones are skipped,
because the sensor would land on a cone. Keep a **base of at least 2 mm** with the relief on top
(near the cones the surface must lie about 1.6 mm above the bed to press into it), no overhangs
(it must print without support), at most 50 mm high. Keep tall things (towers, churches) at most
about **3.3 mm above the lowest street**: the 50 mm sensor housing hangs only ~5 mm above the gel,
so pressing 1 mm into a street next to a taller tower would put the housing on the tower, and
those touches are skipped. **Cap height at** does this for you. Example: the Delft centre map
(110 × 110 mm, streets 2.4 mm, churches 8.6 mm) gives 121 touches at 10 mm with a cap of 5.8 mm;
without the cap 20 points around the churches are skipped.

After printing, calibrate as usual. **Measure → Large object grid scan** shows **Grid spacing**
(10 mm by default: a touch every centimetre in X and Y; the 22 mm sensor overlaps its neighbours,
which is fine). Set it to 0 to use **Grid rows** × **Grid columns** instead. The touches lie
exactly that far apart, centred on the object. **Preview touch plan…** shows the grid, the
number of touches, and which points are skipped and why. A point that is not safe to touch is
skipped and the rest is measured (it does not stop the run). **Do whole measuring procedure**
then touches every point with the usual steps, photos and slides; at 10 mm a 140 × 143 mm map
is 210 touches, roughly 3–4 hours with ten steps per touch. `procedure.json` holds, per touch,
its bed X/Y, the photos at every indentation with their forces and the full load cell trace;
`grid-contact.png` lays the first-contact photos out by position.

### 5.2 Print

1. **Hang the sensor in its holder** (front-left of the frame), not on the head.
2. Select the plate and click the green **Print this plate**. The question asks you to confirm
   that the sensor is in its holder and that the head is right of the holder: the printer homes Y
   **towards the door first**, at whatever X the head is, and in front of the holder it would
   drive into it (the firmware always homes Y before X; even `G28 X` homes Y first, so the order
   cannot be changed in the G-code). When the app knows where the head is (the printer connection
   is open and the head is homed or was picked up), it first lowers the bed to the pickup height
   (so the sensor is clear of the plate) and then moves the head **along the door to
   the right** of the holder (`[dock] park` X; it stays where it is in Y), and only then
   starts the print: its homing then goes Y towards the door at a safe X, then X, then Z. It
   assumes the head is never far left in front of the holder (the printer never goes there).
   Then the G-code goes over the network and starts; the box shows state,
   progress, time left and temperatures, with pause / resume / stop.
3. Stay with the printer until the first layer is down (purge line first, then the skirt).

The print ends with the head parked at the back right and X/Y still powered for an hour (the end
G-code no longer switches them off), so it keeps its position for the next step. Re-slice plates
made before this change to get that.

#### Pick up the sensor head

Right after the print, click **Pick up sensor head** (top of the Measure box). Without homing, the
head drives:

1. the bed to the pickup height (`[dock] pickup` Z);
2. along X, **parallel to the door**, behind the holder (`lineup_y`), until it is in line with
   the holder (never sideways into it);
3. straight forward to the sensor, the last 5 mm a little slower; the magnet clicks the sensor on;
4. 1 s still, then straight back out;
   the app compares the load cell before and after the pickup (head standing still): only when
   it changed by more than 35 g (`[dock] pickup_detect_g`; the sensor adds about 90 g) does the sensor
   count as picked up. Otherwise the pickup stops with *the sensor was NOT picked up*, nothing
   else moves, and the next **Pick up sensor head** asks where the sensor is. Without fresh load
   cell data the pickup does not start;
5. **X and Y are homed again** (the pickup often shifts the head a little): the bed stays low, the
   head first drives right of the holder (`[dock] park` X, along the door), then the printer
   homes Y (towards the door) and X. Z is not homed. For **Print and measure** and **Home and
   measure** this step can be switched off with **Home X/Y after the sensor pickup** in the
   Printer box (remembered per laptop): they then go straight on to the calibration. Next to it,
   **Slide after deepest touch** (with its distance, default 1 mm) switches the slides of the
   measuring procedure on or off (see 5.4);
6. on to the first printed part (when a plate is open).

**Home X/Y** in the Calibration box does step 5 on its own, with or without the sensor on (it asks
first; when the app does not know where the head is, make sure it is right of the holder). Apart
from that the head is never homed with the sensor on (G28 and HOME AXES are refused): Z homing
probes with the nozzle, and the sensor below it would hit the bed. If the app did not see the print finish within the last
hour, it asks first whether nobody moved the head. The sensor goes back into the holder **by
hand**; the next print question (or HOME AXES) asks you to confirm that. Values: `[dock]` in
`machine_settings.toml`.

Moved the holder along the front? Click **Holder X...** next to the pickup button and enter the
head X of the middle of the holder (only X changes; Y and Z stay). It is saved in
`[dock] pickup` and used by the next pickup, also by a calibrator that is already running. The
value must lie in `[dock] keepout_x` (the X range in front of the holder); for a holder further
right, widen that range in `machine_settings.toml` first.

**Sensor: unknown.** The app keeps where the sensor is in `dock_state.json` (next to the program,
per printer). When that file is missing (a new laptop, a fresh checkout), damaged, cannot be read,
or a pickup stopped half-way, the Measure box shows **Sensor: unknown** in red and the app treats
it as possibly on the head: homing (HOME AXES, "Home X and Y only", the homing before the first
cone of a calibration or the procedure) and the pickup are refused with a message saying so. To
resolve it, look at the printer and tell the app where the sensor is, in one of these ways:

- **Pick up sensor head**: asks *Where is the sensor?* **In its holder** (the pickup then goes
  ahead), **On the head** (recorded, no pickup), or Cancel;
- the **Print this plate** question: a yes confirms the sensor is in its holder;
- **HOME AXES** in the calibrator window: asks to confirm it is in its holder before homing.

If the answer cannot be saved (e.g. the program folder is read-only), the app says so and the state
stays unknown. **Print and measure** does not ask before the pickup: if the state is not "in its
holder" when the print is done, it stops before the pickup and sends the notification.

When the pickup itself fails in **Print and measure** or **Home and measure** (refused before moving
three times, or the load cell saw no sensor after it), the run does **not** stop: you get a phone
notification *Sensor pickup failed* and a question in the app. Put the sensor on the head by hand
(or check that it is on) and click **The sensor is on the head: go on**: the app records it and goes
on (X/Y homed again, calibration, measuring). **Stop** ends the run.

#### Print and measure (everything in one go)

**Print and measure** (Printer box, next to Print this plate) does four buttons in a row by
itself: **Print this plate**, then, as soon as that print is finished, **Pick up sensor head**
(with homing X/Y again, right of the holder), **Calibrate** (all three cones of this print), and
then **Do whole measuring procedure** with the settings in the Measure box (max force, down per
step, steps; or the Tactile MNIST protocol). When it is done, or when a step
fails, your phone gets a notification. Before printing it checks that the measuring can work:
the plate to be printed is the open plate, the camera is connected, the cones are calibrated and
at least one part is in reach; otherwise nothing is printed. A print that is stopped or ends in
an error ends it; a printer that asks for attention (ATTENTION, a question on its screen) does not:
you get one notification (with what the printer says, if it says anything; the printer's whole
status is saved in `logs/printer_attention_<date_time>.json`) and it goes on once the print is
finished. While it runs the button reads
**Cancel print and measure**: that stops the automatic steps (a running print goes on; STOP in
Measure stops the sensor). Keep the app open and the laptop awake for the whole run.

#### Home and measure (a plate that is already on the bed)

**Home and measure** (Printer box, under Print and measure) is Print and measure without the
print, for a plate that was printed earlier and is still on the bed. Open that plate first (select
it in Print plates). The app asks you to confirm that the **sensor hangs in its holder** (not on
the head). Then it homes all axes safely: the printer homes Y towards the door first, at whatever X
the head is, so the head must be right of the holder. When this session knows where the head is,
it first drives there itself (`[dock] park`); otherwise the question asks you to check it (push
the head right by hand if the motors are off). After homing it picks up the sensor, runs
**Calibrate** on the three cones and the whole measuring procedure, with a phone notification at
the end, just like Print and measure. Pressed again (**Cancel home and measure**) it stops the
automatic steps.

**Do whole measuring procedure** on its own (without Print/Home and measure) also sends a phone
notification when it ends, done or stopped by a problem; not after you press STOP yourself.

Phone notifications use [ntfy](https://ntfy.sh) (free, no account). Set it up once per laptop:

1. Install the **ntfy** app on your phone (App Store / Google Play) and allow notifications.
2. In this app: Printer box > **Notifications...** > **New topic**, then **Copy**. The topic is a
   long random name; anyone who knows it can read the messages, so treat it as a password. It is
   saved on this laptop only.
3. On the phone: in ntfy tap **+** (Subscribe to topic), paste exactly the same topic, keep the
   server `ntfy.sh`, Subscribe. Everyone in the team who wants the messages subscribes to it too.
4. Back in the app: **Send test message**. It must arrive on the phone within seconds; then
   **Save**. The laptop needs internet for this (Wi-Fi; the printer cable has none).
5. Select and open the plate, set the Measure settings, and click **Print and measure**. You get
   "Print and measure done" with the photo count and folder, or "Print and measure stopped" with
   the reason.

For warm calibration and measuring, tick **Keep bed warm after printing** before starting the plate.
Keep the app open and connect the same printer over USB as well as PrusaLink. After a successful
print, the app restores the last heated bed setpoint once. The printer's normal inactivity shutdown
still applies. The printer box shows whether the command was sent or skipped.

### 5.3 Calibrate (find the plate with the sensor)

Put the sensor back on the head, open a printed plate and click the blue **Calibrate**: the
automatic calibration on all three cones (see *Automatic calibration* below). That is the only
button in the Calibration box; everything else is under **More calibration options**: the sensor
offset, the automatic calibration on two chosen cones, and the manual calibration.

**Start manual calibration** (under More calibration options) puts the sensor on the cones by hand
with a jogger. Choose one of three modes (the choice is remembered on this laptop):

| Mode | When | What it does |
|---|---|---|
| **All 3 cones** | First time, or after moving cones / mount | Measures F1, F2, F3: shift, rotation and scale of the plate. Most accurate. |
| **Only cone 2** | Normal per-plate calibration | Measures F2 (back right) only: shift; F1/F3 follow from their distance to F2. |
| **Home X and Y only** | The calibration is still right (same plate, printer not switched off) | Lowers the bed, homes X and Y, then **Go to point 1** goes straight to measuring. |

Per cone, one step at a time:

1. **Go to cone N**: the bed lowers to a safe height, then the head drives to the cone. The first
   cone homes X and Y first. **Z is never homed** with the sensor on (the nozzle would push the
   sensor into the bed); the printer keeps its Z from printing. With a saved position it stops
   1 cm above the cone. A cone without a saved position is predicted from a known cone
   (preferably cone 2, saved or just measured) plus their distance on the plate; only when no cone
   is known at all does it use the sensor offset, which is a guess until it has been measured.
2. Jog with the buttons (step 5 / 1 / 0.5 / 0.1 / 0.05 mm) until the centre of the sensor is
   exactly on the cone tip. **Bed up** is refused once the sensor feels more than 100 g.
3. **Send position of cone N**.

After the last cone the program fits the plate. **Calibration successful! … Position known** saves
the head position on the cone(s) and the measured **sensor offset** (nozzle → sensor) in
`machine_settings.toml`. The next calibration drives straight to the saved spot. The offset is
shown under **More calibration options**; **Adjust...** changes it by hand (only if you are sure).

#### Automatic calibration

**Calibrate** touches all three cones, compares a photo before and after each touch and moves the
head towards the cone's centre, then saves all three cones and the sensor offset. No jogging by
hand; it needs a plate open, the camera and the LED light on. Tactile MNIST plates need all three:
their bed plane goes through three *measured* cone tips. The saved cones then hold for every later
print in the same place, so **Print and measure** can start from an empty bed.

It is tolerant: the head does not have to stand exactly on a cone, because the photo says how far
off it still is and that is added to the saved position. It stops touching a cone within 0.3 mm,
and when 12 touches are used up, or a retouch leaves no clear imprint, the best estimate so far
counts (if it was within 2 mm). A cone the head cannot reach (with the lower sensor head cone 1 is
about 5 mm left of the head's travel) is computed from the photo. The result says which cones were
a best estimate or computed.

A cone can come loose from the plate. When a cone is not found (no contact, the sensor touches the
plate more than 3 mm below the expected tip, no imprint, or not found after 12 touches), the
calibration **skips it and goes on** with the next cone; two cones are enough, the third follows
from them (it is saved empty, and the result names the skipped cone and why). A two-cone run then
tries the cone it left out. Only with fewer than two cones found does it stop. A Tactile MNIST plate
still needs all three measured cones. Printer or camera trouble still stops the calibration.

A touch that leaves **no imprint** is not given up at once: the bed first creeps slowly up to
1.5 mm further from where it stopped (the first contact may have been something else, e.g. filament
on the nozzle or a slightly wrong Z zero), presses and takes another photo. Only when that finds
nothing either does the cone count as not found. `autocal.json` lists these as `deeper_searches`.

Under **More calibration options**, **Calibrate these two cones only** does the same on two chosen
cones (a little quicker; the third follows for this session and is saved empty).

**How it works, with all the maths step by step** (the photo subtraction, the contrast check,
finding the imprint centre, pixels to millimetres, the corrections and the plate fit):
[docs/automatic-calibration-math.md](docs/automatic-calibration-math.md).

Per cone it:
1. homes X/Y (first cone only), drives above the cone at a safe height and stops 5 mm above the
   expected tip;
2. takes a photo **before** touching;
3. goes up fairly fast (3 mm/s, the last 1 mm at 0.5 mm/s: Z accuracy is not important here)
   until it touches the tip, then presses 0.3 mm deeper (at most 150 g) so the tip leaves a clear
   imprint in the gel;
4. takes a photo **after** touching. The difference between the two photos is the imprint; its
   centre is compared with the centre of the round sensor window (found in the photo; it need not
   be the centre of the camera frame). Only the inside of the window counts, and a fading imprint
   of the previous touch is ignored. The centre is where the pattern is busiest: a touch leaves
   a ring or a star of four lobes, whose lines meet where the tip presses;
5. lifts, moves the head by that difference (85% of it, so it never overshoots) and touches again,
   until the cone is within 0.3 mm of the centre (at most 8 touches). The position it saves is
   corrected by what the last photo still shows, so it is the cone's real centre.

On the first cone it also measures the camera scale (how many pixels per mm, and how the image is
turned) with two extra touches 1 mm apart, and refines it with every touch. A cone with a saved
position is done first; the other cone is then predicted from it and their distance on the plate
(so a not-yet-measured sensor offset can't send the head next to the cone). If the window isn't found
in the photo it aims at the centre of the frame instead. A cone whose centre lies just beyond the head's reach
(cones at bed X 10 can be 0.2 mm past the spacer-block limit) gets its exact centre computed from
the photo. With two cones the plate's shift and rotation are known (the third follows for this
session); with all three every cone is measured. The measured cone positions and the sensor offset
(averaged over them) are saved like a manual calibration, and Measure uses them. Every before / after /
difference image (green dot = centre of the imprint, red cross = the target, the centre of the
sensor window), one overview per touch (`calibration cone N, try K.png`: before, after,
difference and the points, with a legend) and `autocal.json` go into
`photos/autocal_<date_time>/`. STOP stops it at once.

The measured camera orientation is also saved in `machine_settings.toml` (`[camera]
px_per_mm_head`, with when and in which folder it was measured), and every later measuring
procedure copies it into its `procedure.json` (see 5.4). The manual calibration does not measure
it: run the automatic calibration again after turning or refitting the camera.

### 5.4 Measure

The **Measure** box (right column):

| Control | What it does |
|---|---|
| **Do whole measuring procedure** | Everything automatically, for **every part on the plate** (see below). |
| Max force / Down per step / Steps | Settings of the procedure (default 300 g, max 1000 g; 0.1 mm; 10 steps). |
| Material / Specimen / Sensor / Notes | Free text: what is measured, with which sensor assembly. Saved in every run's `run_manifest.json`; an empty field is recorded as unknown. |
| Sensor polymer | One free-text box for the polymer of the sensor on the head: write whatever is relevant (formulation, batch, thickness, cure, age, conditioning, temperature / humidity...). Saved as `sensor.sensor_polymer` in every run's `run_manifest.json` and in a touch program's `run_log.json`. It stays for the next run: **update it when the sensor is swapped** (the Printer activity log shows the sensor id and the first line at every run start). |
| Reference photos | On (default): each part also gets an **unloaded** photo while the sensor hovers above it before the first touch, and a **recovery** photo once the sensor has lifted back off after its last press (phases `unloaded` / `recovery`, file names `photo_<object>_unloaded_...` / `_recovery_...`). |
| Hover height / Fast approach / Slow last part / Slow speed | How the sensor approaches a part (default 3 mm above the top, 2 mm/s, last 1.5 mm at 0.1 mm/s). Less hover height = faster. |
| Photo settle time | Whole measuring procedure: how long the bed stands still after each touch or step before the photo is asked for (default 1000 ms = 1 s, 0–10 000 ms; a value still at the old
default 500 ms is moved to 1000 ms once). The force can still relax in this time: force mode stops at the target, it does not hold the force. Recorded in `procedure.json` and `run_manifest.json`. |
| **Hover N mm above point 1** | Drive (at a safe height) to the first part and stop just above it. |
| **Go to next point** | Up to the safe height, to the next part, just above it. |
| **Move very slowly until the sensor touches the object** | First touch: this is indentation 0. |
| **Go 0.1 mm down** | Press 0.1 mm deeper, stops at 300 g. |

All settings are remembered per laptop.

**Do whole measuring procedure** does, in one go:

1. Bed to a safe height, **home X and Y** (the saved calibration is used).
2. For every part of the plate, in order (parts the sensor can't reach are skipped):
   - to just above the part; very slowly up until it touches (indentation 0, **photo**);
   - the set number of steps deeper, a **photo after every step** with the bed standing still;
   - reaching the max force ends that part (with a photo at that point); a part that is never
     touched (e.g. it didn't print) is skipped;
   - with **Slide after deepest touch** on (Printer box, default on, distance 1 mm, 0.1–5 mm):
     after the deepest press (normally the last step, or where the max force was reached) the
     pressed sensor slides sideways **+X, -X, +Y and -Y** at 1 mm/s, Z unchanged. After each slide
     a **photo** (with the same settle time), then back to the middle before the next direction.
     The file name says the direction, e.g. `photo_<object>_d1.000mm_slide+X1.00mm_F212.4g_<time>.tif`;
     in `procedure.json` such a photo has `slide` (`+X`...), `slide_mm` and the head X/Y where it
     was taken, the part lists its `slides`, `measurements.csv` has a `slide` column and the run
     records `slide_after_deepest_mm`. A slide that fails (or a force guard trip) stops the run;
   - up to the safe height and on to the next part.
3. At the end the sensor goes back up above the last part. **STOP** ends it at once.

**What is locked while a run is under way** (normal and Tactile MNIST plates): a run's data are only
interpretable if the settings it used are the ones its `run_manifest.json` records. So at the start
the procedure takes one **snapshot** — the effective `machine_settings.toml` (incl. the sensor
offset), the open plate and its manifest, the calibration points and the cone head positions they
give, and the approach settings (hover height, fast speed, slow part, slow speed, photo settle
time) — plans every point from it, and uses it for every point; editing the TOML or a widget
during the run changes nothing in it. Until the run ends (finished, STOP, an error or a failed
`procedure.json` write) these controls are greyed out or refuse with *A measuring run is under
way: … cannot change until it ends*:

- Photo control: **Exposure**, **Gain** and **Save full-resolution raw (FITS)** (a value set any
  other way is put back and never reaches the camera); the LED ring was already locked during
  captures and stays so;
- Print plates: the plate list and the Import buttons (no other plate can be opened, and an import
  would replace the plate files the run uses); **Open model...**;
- Calibration: **Calibrate**, the two-cone calibration, **Start manual calibration** and the
  sensor offset **Adjust...**. An open calibration window cannot go to a cone, jog, send a position,
  start over or go to point 1 during a run (closing it keeps the calibrator, which the run needs);
  a position sent with *Send position as F1/F2/F3* from the calibrator window is **not** used:
  send it again after the run. A run does not start while the calibration window is between a
  cone move and its sent position;
- Measure: max force, step, steps, the approach settings, photo settle time and the Material /
  Specimen / Sensor / Notes fields.

`run_manifest.json` records the snapshot (`procedure`: `hover_mm`, `fast_speed_mm_s`,
`slow_zone_mm`, `slow_speed_mm_s`, `cone_head_positions`, `settings_locked_during_run: true`;
`calibration.machine_settings`; `plate`; `acquisition`) and `procedure.json` the same plate and
`approach`.

**Holder compensation** in Measure applies to automated measuring procedures. The calibration
is for the **nylon stevige houder**. Choose **Off** for a different holder.

- **Quick (nylon)** is the default. Each step uses the programmed Z travel. The reported
  indentation subtracts the estimated bend using the force at photo request and the settled
  force at first contact.
- **Staged (nylon)** approaches each requested indentation and uses up to four additional
  moves with a settled force check after each. It aims for a 0.02 mm tolerance and respects
  the configured force and travel limits. The photo records the requested depth and whether
  the estimate at photo request was within tolerance.
  Each step's photo also lists how it got there: `staged_moves` (one entry per move: `kind`
  nominal/correction, `start_z`, `commanded_z`, `end_z`, `z_travel_mm`, `settled_force_g`,
  the estimated indentation before and after, `force_limit_hit`) and `staged_stop_reason`:
  `within_tolerance`, `corrections_used_up` (four corrections and still short),
  `travel_floor` (the next move would cross the clearance limit), `no_move_left` (already
  past the target), `force_limit`, `overload`, `aborted`, `telemetry_lost` or `error`. The
  step still counts as done when the target was not reached; the stop reason says so.
- **Off** reports the Z travel from first contact as the indentation.

The measured slope is 0.00014594 mm/g. Both compensated modes keep the original travel
as `z_travel_mm` in `procedure.json`. The two JSON run files record the selected mode and
the calibration used. If a force needed for the estimate is unavailable, the photo has
`d-unknown` in its filename and the indentation cell in the CSV is empty.

Each run gets **one folder of its own**: `photos/<date_start time>/` (e.g.
`photos/2026-11-25_15-24-13/`). The folder is created new at the start, before anything is written;
if that name already exists (another run started in the same second, an old folder, even an empty
one) the run takes `_2`, `_3`, ... (e.g. `photos/2026-11-25_15-24-13_2/`) and never writes into an
existing folder. The folder name is the run id (`run.id` in `run_manifest.json`). It holds:

- the photos, named `photo_<object>_d<indentation>mm_F<force>g_<date>_<time>.tif` (or ending
  in `_raw.fits` when raw capture is selected; `F-unknown` when the force was not current, see 5.5);
- `measurements.csv`: one row per photo on disk, made from the same records as `procedure.json`
  (rewritten with it, so the two always agree): `file`, `time`, `object`, `indentation_mm`,
  `force_g` (empty when the force is not known), then `point`, `step`, `valid`, `invalid_reason`
  (1 = the image file is on disk), `slide`, and (since 2026-12-14) `attempt_id` (unique per photo
  in the run), `phase` (`unloaded`, `contact`, `press`, `limit`, `slide`, `recovery`),
  `at_max_force` and `z_travel_mm`. `step` is the number of completed steps, so a limit photo can
  share it with the photo before it: join on `attempt_id` or the file name, not on point + step. The software does **not** judge whether a force label
  is good enough: that is left to the research group that processes the data, with the facts in
  `procedure.json` (each photo's `acquisition` record and each part's whole `force_trace`). Runs
  from before 2026-12-09 also have `label_valid` / `label_invalid_reason` columns;
- `run_manifest.json`: a snapshot of everything needed to interpret the run later, written once
  **before the head moves** (if it can't be written, the procedure does not start). Top level:
  `schema_version` (now 2; 1 before 2026-12-14), `kind`, `acquisition_source`, `run` (id = folder name, `folder_reserved: true` = the run
  created that folder itself, local and UTC start), `software`
  (git `commit`, `branch`, `dirty`), `firmware` (`version`), `calibration` (`load_cell`: the whole
  `calibration.json` with its scale and sha256; `machine_settings`: the effective `[calibration]`,
  `[sensor]`, `[camera]`, `[lighting]`, `[forces]`, `[work_area]` and `[fiducials]` sections and the file's
  sha256; `source` of the cone positions; `camera_orientation`), `acquisition` (exposure, gain,
  capture format TIFF or raw FITS, LED ring selected and last applied colour/brightness, photo settle
  time), `sensor` (`material_id`, `specimen_id`, `sensor_id`, `notes` from the Measure box, and the
  active Focus-Field sensor `profile`), `plate` (3MF and `plate_NN.json` paths with sha256; the
  manifest is copied into the run folder as `plate_NN.json`), `procedure` (force, step, hover and
  speed settings) and `unknown`: the list of every field that is null because it is not known
  (e.g. the firmware version, which the app does not ask the printer for, the camera model and
  serial, an LED setting not applied since the app started, empty Material / Specimen / Sensor
  fields, git when it is not installed). Nothing is ever guessed, and no passwords, API keys or
  ntfy topic are written (`[prusalink]` is left out);
- `plate_NN.json`: a copy of the plate manifest the run measured;
- `procedure.json`: the settings, the result per part, and per photo the file, time, point,
  object, step, indentation, force, head X/Y/Z, contact Z and the part's bed position. It is
  rewritten after every photo, so it is complete even when a run stops halfway.
  `photo_settle_ms` is the settle time the run used. A photo's `force_g` is the calibrator's
  latest streamed force when the photo was asked for (`null` with `force_stale` and `force_note`
  when that stream had stopped, or when nothing was streamed and the touch force is older than 1 s
  or was not reported); `force_settled_g` is the force the last touch / step reported (`null` when
  it reported none, never 0) and the point's `contact_force_g` likewise; the photo's
  `acquisition` record holds the force just before and after it (see **Force labels** below);
  every measured part has its **whole load cell trace** in `points[].force_trace`: every sample
  from 1 s before the approach to that part started until 1 s after its last touch or slide ended
  (`columns` `t_mono_s` / `force_g` / `raw`: the time in the same clock as the photos'
  `acquisition` records, the tared force in grams with pressing positive, and the untared value
  from the printer; `scale_g_per_unit`, `tare_raw` = the tare in force and every change, the
  calibrator tares again before each first touch; `n`, `from_mono_s` / `to_mono_s`). With this the
  force during and around every photo can be judged afterwards;
  `camera_orientation` says how the photos lie on the bed, from the last automatic calibration:
  `rotation_deg` (counter-clockwise on screen; 0 = bed +X to the right and +Y up, seen from
  above), `mirrored`, the directions of bed +X and +Y in the image, mm per pixel (overall and per
  bed axis), the 2×2 matrices it comes from, and `measured_at` / `source`. `"measured": false`
  means no automatic calibration has measured it yet. `manifest` names the run's
  `run_manifest.json` and its `schema_version`.
  **Is the data complete?** `status` says how the run ended: `running` (still going, or the app
  stopped without finishing: an interrupted run), `complete` (every part measured, every photo
  saved), `partial` (ended normally but a part was skipped), `aborted` (STOP) or `failed` (an
  error: printer, a photo that was not saved, or `procedure.json` that could not be written).
  Next to it: `photos_valid` and `photos_invalid`. Every photo in `photos` has `valid` (the file
  is on disk and not empty; a stale force is `null` with `force_stale` and `force_note`). A photo that was asked for but not saved (camera error, full disk, time-out) is never
  in `photos`: it is in `failed_photos` with `valid: false` and its `invalid_reason`, and the run
  ends as `failed`. `procedure.json` is written once **before the head moves** (if it can't be,
  the procedure does not start) and after every photo; if a later write fails the run stops
  (the sensor is still lifted clear), the Measure box says *procedure.json could NOT be written*,
  and `log_error` records it when a later write succeeds.

**Check a run folder** (any laptop, no printer or camera needed; nothing in the folder is changed):

```
python -m pathprogrammer.validate_run photos/2026-11-25_15-24-13
python -m pathprogrammer.validate_run runs/my_run --json
```

It checks that the JSON files are valid (no `NaN`) and have their keys and schema version, that
every photo/image is unique, on disk, not empty and a real TIFF/FITS (header only; astropy not
needed), that `run_manifest.json`'s plate hashes still match the copied plate manifest (and the
plate model if it is on this computer), that numbers are finite and forces have a unit or a
reason, that counts and `measurements.csv` agree with `procedure.json`, and it reports the final
status (an unfinished `running` run is an error; `partial` / `aborted` / `failed` and correctly
marked unsaved photos are warnings) and that each part's `force_trace` is well formed (finite rows,
times in order). It does not judge force labels. The run id must be the folder name: for runs that created
their own folder (`run.folder_reserved` in `run_manifest.json`, `run_id` in `run_log.json` /
`images.json`) a different name is an error (the folder was renamed: rename it back); for older
folders only a warning. Exit code 0 = no errors, 1 = errors, 2 = not a run folder.

**Before analysing, use `--strict`** (`python -m pathprogrammer.validate_run <folder> --strict`): it
also requires `run_manifest.json`, compares planned parts / points / image targets with what was
recorded, needs force trace samples for every measured part, a verified load cell scale
(`calibration.load_cell.verified`, no `scale_mismatch`), physical origin (`acquisition_source`
`printer`, not `simulated`) and decodes every image's pixel data (tifffile; FITS with astropy).
The plain check stays light and accepts older folders; `--strict` errors mean: look before using.

**What the files tell you since 2026-12-14** (review of the recording):
- A run is `running` (with `finishing: true`) until its last force traces and final write are done;
  only then does it get its final status. The retract afterwards is recorded separately
  (`retract: {ok, message}`) and does not change the status.
- Touch programs: every planned image target has an entry in the point's `targets` with its
  `outcome` (`captured`, `passed` = the force was already past it, `travel_limit`,
  `not_attempted`, `interrupted`) and what was achieved; a run with missed targets is `partial`.
  `run_log.json` / `images.json` say `acquisition_source` (`printer` / `simulated`) and the camera's
  requested vs read-back exposure / gain; Execute now uses Photo control's exposure and gain.
- A photo's force age counts from when the calibrator received the sample (`force_age_s`,
  `force_time_basis` `sample`), not from when the path programmer got it.
- A photo save that finishes after STOP is kept under `late_photos`, never as a CSV row.
- No force run starts without a usable `calibration.json` scale, or when the calibrator uses
  another scale than the file (close the calibrator so it restarts).
- A first contact already at the max force ends that part after its contact photo (no steps).
- A contact search waits as long as its planned travel needs; on a timeout a stop is sent, and the
  message says it is not confirmed that the bed stopped.

**Export for analysis**: `python -m pathprogrammer.export_run <folder> [-o file.csv]` writes
`export.csv` (`;`-separated): one row per photo (Measure, including failed and late ones) or per
planned image target (touch programs, also the ones without an image), with run id, origin,
status, the sensor identity and polymer text, point, attempt, phase, target, achieved force and
indentation, file, time, force age, `outcome` and `reason`. Nothing is dropped: filter on
`outcome` / `reason` / `force_age_s` for your study.

**Force labels (`acquisition`)**: every procedure photo (and every image of a touch program, in
`images.json`) has an `acquisition` record (`pathprogrammer/acquisition.py`, `schema_version` 2):

- `requested` / `completed`: host times (`mono_s` = `time.perf_counter()`, `wall` = local time) when
  the photo was asked for and when the frame was back on the computer (`event`
  `frame_received`; `file_saved` when the camera did not say). These are **bounds**, not the
  measured exposure: the exposure ended before `completed`, and started after `requested` only
  when `exposure.start_after_request` is true (the camera's buffered frames were drained and the
  next two dropped). `exposure.bounds_verified` stays false until a hardware test has checked
  this. A camera timestamp (`exposure.camera`) is in the camera's own clock, not mapped to the
  computer's;
- `move_ended` and `settle_s_min`: when the computer learned that the last move had ended, and the
  time from then to the request (the bed stood still at least this long); `settle_configured_s`;
- `force.before` / `force.after`: the force sample just before the request and the first one after
  the frame was back (grams, host time, `gap_s` to the capture), `force.window` (the values in
  between, if any), `change_g`, and `basis`. In the procedure these come from the calibrator's
  10 Hz force stream (each value ~50 ms of load cell samples): coarse, and the printer's own metrics
  delay is not included;
- `z`: `commanded` (the Z a press step was sent to; null for a contact search or a force stop),
  `reported` (the printer's M114 after the stop) and `contact_z`, each with its source;
- `notes`: facts worth knowing (e.g. the live force was stale at the request).

No verdict: since 2026-12-09 the record has no `valid` / `invalid_reason` / `label_force_g` any more
(schema 1 had them, from the `[forces] label_*` limits, which are now ignored). Whoever processes
the data decides which photos to use, from these facts and the part's `force_trace`.

**How the touch is detected**: the load cell drifts, so contact is a quick **rise** of the force
(10 g above its level of 1–2 s earlier) that **lasts 0.2 s**; after stopping, the force is checked
again 0.3 s later, and if it has gone it was a false alarm and the bed goes on. In the fast,
known-free part of the approach only a real push (100 g) stops it.

### 5.5 Photos

**Photo control** shows the live camera image. **Take photo** saves a TIFF in `photos/` (or the
folder chosen with **Folder...**). **Exposure** (ms) and **Gain** are below the image and remembered.

**Sensor circle only** (ticked by default, remembered) shows only the round sensor window: the
often blown-out edge outside it is black and cut off. Untick it to see the whole image with the
circle drawn on it in cyan. **Circle...** sets where the circle lies (centre X/Y as % of the image,
radius as % of its height); while the dialog is open the whole image and the circle follow every
change, **Save** writes `[camera] roi_centre` / `roi_radius` in `machine_settings.toml`.

Below it, **Dynamic range in circle** says per colour channel how much of the camera's range
(0 to full scale, 255 for the 8-bit preview frames) the image uses inside the circle, from the 0.5th
to the 99.5th percentile, and the share of clipped (saturated) pixels, e.g.
`R 78 % · G 85 % (1.2 % clipped) · B 52 %`. It is measured on every full frame, not on the scaled
preview. A warning in amber says *saturated: less light or a shorter exposure* when more than 0.5 %
of a channel is clipped, or *image is dark* when no channel reaches 40 % of full scale. Aim for a high
share with nothing clipped by changing the LED ring, the exposure or the gain.

With the LED ring connected and a setting applied, the line under the ring suggests the colour,
brightness and exposure time that fill every channel to about 85 % of full scale (e.g. *Suggested LED
ring: #7E29FB at 75%, exposure 0.316 ms*). It is computed from the live image with the ring's applied
setting and the current exposure. The camera signal is linear in LED value × brightness × exposure, so
the two jobs are split:

- the **colour** (the R:G:B ratio) balances the camera channels against each other: each LED colour is
  scaled by how far its camera channel is from the target;
- the ring is **fully driven**: brightness at the ring's limit (the Trinkey reports it, 75 % for the
  eight-LED ring) with the strongest LED colour at 255;
- the **exposure time** sets the level: shorter when the image is too bright, longer when it is dark.

The most light in the shortest exposure gives the same signal and noise as a dim ring with a long
exposure, with less blur while the gel moves and less share of the room light. Only when even the
camera's shortest exposure (0.05 ms in the panel) is too bright does the brightness come down; when even
the longest (2000 ms) is too dark, it says *raise the gain* (the gain is never changed by it; keep it at
1 for the least noise). A channel that clips is turned down to 0.6× and measured again (0.25× when every
channel clips: the level is unknown). **Balance LED ring** applies the suggestion (colour, brightness and
exposure), waits for three new images and repeats (at most 6 times) until every channel lies between
75 % and 92 % with nothing clipped and the ring is fully driven: the camera's colour filters overlap
(green also sees the red and blue LEDs), so one step is not enough. Press it again (**Stop balancing**)
to stop. When the suggestion is the setting already applied (the exposure at the end of its range) it
stops with *can't get closer*. Not during a measuring run; ambient light that does not come from the
ring makes it take a step more.

**Balance settings...** (next to **Balance LED ring**) sets how the balance works. The values are saved
in `machine_settings.toml` `[lighting]` (shared with the team through git) and every measuring run
records them in its `run_manifest.json`. **Save** checks them first and writes nothing when they don't
fit together; **Defaults** fills in the first choices (saved only with **Save**). Not during a run.

| Setting | Default | What it does |
|---|---|---|
| Target level | 85 % | Where the balance puts the brightest part of each channel. Lower leaves more headroom, so a press that brightens the image is less likely to saturate. |
| Accepted from / up to | 75 % / 92 % | A channel within this band counts as balanced. The target must lie inside it. |
| Brightest percentile | 99.5 | Which percentile of the pixels in the circle counts as "the brightest part". 100 = the single brightest pixel (sensitive to hot pixels and glints). Also used by the dynamic range line. |
| Clip tolerance | 0.5 % | Share of the circle's pixels allowed at full scale before a channel counts as clipped (and is turned down). 0 = no saturated pixel at all. |
| Shortest / longest exposure | 0.05 / 2000 ms | The range the balance may use. Below the shortest it dims the ring instead (raise it if short exposures flicker); above the longest it says to raise the gain (lower it to limit blur). |

**Warming up.** A fully driven NeoPixel ring gets warm. LED output drops as the LEDs warm up, and not
equally for red, green and blue, so the brightness and the colour balance drift for a while after the
ring is switched on or turned up (and the gel under it may warm a little too). Let the ring run at its
setting for some minutes before balancing, and balance again before a long run if the dynamic range
line has moved. The exposure, gain and LED setting stay fixed during a run (in its
`run_manifest.json`), so a drift during the run shows in the images, not in the settings.

**Very short exposures.** The NeoPixels dim by switching on and off quickly (PWM, a few hundred Hz to
about 1 kHz). Every LED value below 255 at 100 % brightness (and every value when the ring's limit is
below 100 %) flickers. With an exposure much shorter than one PWM period (about 1–2.5 ms) a frame can
catch more or less of an on-pulse, so the brightness can change a little from frame to frame. If the
dynamic range line jumps between frames at a short exposure, check a few photos for it.
After a first touch in Measure, a photo is named with object, indentation and force and logged in
`measurements.csv`. The force is only written when it is current: the newest force streamed by the
calibrator, or (when the calibrator never streamed one) the force of the last touch or step, each at
most 1 s old. Otherwise the name says `F-unknown` and the force cell stays empty: a photo taken
minutes after the touch is never labelled with that old touch force. A touch or step answer without
a force gives *force unknown* (never 0 g).

Tick **Save full-resolution raw (FITS)** in Photo control before taking a photo or starting **Do whole
measuring procedure**. For the IDS U3-38L1XLS-C, this captures the full **4056 × 3040** sensor
and saves its **12-bit RGGB Bayer samples** in a single-channel uint16
`*_raw.fits` image. Each sensor value is preserved in the range 0–4095. The FITS header includes
`BAYERPAT=RGGB`, `BITDEPTH=12`, exposure time in seconds and camera gain. A FITS viewer shows
the Bayer mosaic, which can be debayered during analysis.
The option applies to manual photos and to every photo in a measuring procedure when selected
at its start. The live preview resumes after each capture. Leave the box unticked for RGB TIFFs.
Windows and Linux use IDS peak. On macOS, install the pinned Scientific Camera Capture build
and Aravis using the [macOS setup guide](docs/macos-setup.md).

With the Pixel Trinkey connected, click the color swatch in **LED ring** to open the RGB sliders.
Choose a **Brightness**, then click **Apply** to update all eight LEDs together. Use **0%** and
**Apply** to turn the ring off.
The app remembers your selections. Click **Apply** after starting the app or reconnecting the
Trinkey. The lighting stays at its last applied setting during automated image capture.

### 5.6 Touch programs (Execute program)

Open **Model control** and **Points in ascending order**, click on the model to place touch points,
set per point force or depth (and photos per step), then **Execute program** (with the simulator or
the printer). Each run gets its own folder in the **Runs folder** (`runs/` by default), named after
**Run name** (or `run_<date>_<time>` when empty). The folder is created new when you press Execute
(the confirmation shows it, and cancelling removes it again while it is still empty); if the name
is taken, even by an empty folder, the run gets `<name>_2`, `<name>_3`, .... It holds
`run_log.json`, `images.json`, the images and a height map. The calibrator must be closed for this.
The run does not start if `run_log.json` can't be written. Each point's images are written before
the point is logged; an image that could not be saved stays in `images.json` with `valid: false`
and its `invalid_reason` (the others get `valid: true`), the point lists it under
`invalid_images`, and the run stops with outcome `failed`. Both files end with `status`
(`complete` / `aborted` / `failed`, as in 5.4), `images_valid` and `images_invalid`, and start with
`run_id` (= the folder name).

Each image in `images.json` has `force_before_g` / `force_after_g` (read with the bed standing still
before and after the exposure), `force_g` (their mean, as before) and, from this version on,
the `acquisition` record described in 5.4 (Force labels); older runs also have `label_valid`.

---

## 6. The other tabs

### Camera focus

Measures how sharp the camera image is across the field while the bed moves the target through
focus (apparent best-focus surface and system SFR/MTF). Tick **Simulation** to try it without hardware. The tab has
three pages. **Setup**, once per camera mount: distance reference, chart and lens; *Setup ✓* means complete.
**Measure**, every scan: **Distances** → **Place the chart** → **Motion check** → **Check the chart** → **Scan**.
Each step is one line with its state; click a line to open it. The chart and distances used last come back at the next
start; confirmations do not. **Results**: the answer. Without the
GUI: `python -m focusfield simulate --quick`, `python -m focusfield analyze <run folder>`.
Chart: `python generate_focus_chart.py --output focus_field_chart.svg --field-width 60 --field-height 45`.
Read [docs/focusfield.md](docs/focusfield.md) before using it on hardware.

**Camera view** (real mode): between tasks the image beside the controls is the
live camera feed (the same one as Photo control), so the chart and lens can be aimed and focused while
watching. While a task (Check chart, a scan, XY mapping…) has the camera, it shows the frames that task
captures instead; in simulation it shows only simulated frames.

**Automatic light and sweep** (real mode): with **Set exposure and LED ring automatically** on (the
default), **Check chart**, **Check checkerboard** and every scan first set the exposure so the paper is
bright but not clipped. The LED ring changes only when the exposure is not enough; click **Apply** on
it once in Photo control so the app knows its setting. When a scan did not reach best focus and the
edges get sharper towards one end, the app proposes a sweep that way, inside the measured safe range.
**Use proposed sweep** on the Results page fills it in and goes to the motion-only check for the new range.
**Change distances…** there goes to the settings. A failed
**Check chart** keeps its photo in `runs/focusfield/check-<time>/`.

**Results**: choose a scan; the newest comes first. The card shows the sharpest
distance for the sensor circle, the range that is about as sharp (at least 95% of the best), how far the sweeps are apart, the
sharpness at the planned distance and the next step. **Why provisional?** lists what is not verified yet. *Focus not
reached* means the sharpest distance lies outside the sweep: **Use proposed sweep** fills in the next one. After an
app update, click **Analyze again** for older scans; **Other folder…** opens a scan from elsewhere.
**Save to repo** writes the result, the configuration and the calibration to `measurement_records/focusfield/`, also when
focus was not reached. Photos are never included, and neither are the printer's address or folder names. You commit the file yourself.

**Report** (`report.html`, **Open report**): starts with the same card. Below it one curve of sharpness against distance, with
the good range in green, and one map of the photo: move the slider, click the curve or press **Play** to change the distance.
Hatched squares were rejected; nothing between the squares is filled in. The rest is folded under **Details**: single edges (or click a
square on the map), the center and the weakest areas, the checks behind the result, the chart's tilt, what was rejected, the method
and the files. **Check chart** names the tilt before a scan, so the chart can be straightened first. Method:
[docs/focusfield.md](docs/focusfield.md#the-result-in-short).

**Storage**: the scan summary shows how much space a scan needs and how much is free. **Free up
space…** deletes, after asking, the photos of failed chart checks, XY mappings, lens calibrations, centering and
scouting, and simulated runs. Their results stay, and the newest XY mapping and lens calibration keep
their photos. Scans are measurements and are never removed, whatever their result. Photos are saved with lossless
compression.

**Sensor profiles** (Setup, real mode): once the WD reference (both measured Z/WD
pairs), the fixture settings and the sweep distances are entered for a sensor/camera setup,
**Save sensor profile…** stores them under a name (new, update, or save as a copy). Selecting the
profile later restores everything without measuring again; the values stay editable, and edits only
persist after another save. **Machine settings** uses `[focusfield]` of `machine_settings.toml` as
before. Profiles are kept on this laptop, per machine settings file.

### Positioning Repeatability (Guided)

Walks you through one camera test at a time. **Continue** stays grey until the step is done, and the text
above it says what is missing.

1. **Choose the test**: the tab suggests one from the tests already recorded in the runs folder and selects
   it; you can choose another. The order is Pilot, repeatability without homing (A), with homing before every
   trip (B), backlash, comparing speeds, and all phases A–D with the sensor assembly. Tick **Simulate** to
   try it without the printer.
2. **Print the targets**: with **Paper**, save the PDF, print it at 100%, trim it and measure the small squares.
   With **3D-printed plate**, **Print the target plate…** prints white crosses on a black plate right away, with
   the camera still off the head; leave the plate on the bed and measure the squares there. The layout file is
   filled in when the print is done (`runs/repeatability/target_plates/`), and a plate that still lies on the
   bed can be chosen again.
3. **Check heights, light and run settings**: filled in from the Focus-Field settings or a sensor profile.
4. **Prepare the printer and mount the camera**: click **Connect printer** first, then home on the printer's
   screen and tick off the list. Opening the connection can restart the printer; before homing that costs nothing.
   After that the app keeps this one connection until the test is done, so do not disconnect in between.
5. **Put the camera above the centre cross** using the green mark in the live image, with the buttons or with
   **Move Axis** on the printer. The bed does not come higher than the photo height with the buttons. If the
   connection is lost, the printer may have restarted: the app clears the setup and asks for it again.
6. **Review and run**: a summary, **Start the test** and **STOP**.
7. **Results**: the report and its graph. **Next: …** goes straight to the suggested next test (or **Repeat: …**
   when this one was not complete), **Choose another test** to the list.

Only complete runs count for the suggestion, and only those with the same sensor profile: another camera
mount starts with the Pilot again. Simulated and real runs are counted apart. A test never starts by itself.

After a test that finished, the next one starts from the same setup: steps 2, 4 and 5 are skipped. That is
only right while nobody moved the targets, camera or head or restarted the printer; otherwise click
**Something was moved: set up again**. After a stopped or failed run, and after A–D, the app asks for the
setup again. Both tabs run the same measurement, described below, and only one can run at a time.

If the camera stops sending photos during a Camera XY run, the app restarts it up to three times and goes on
from the same place. The report says when that happened. If it happens often, connect the camera straight to
the laptop instead of through a hub.

### Positioning Repeatability

In **Dial gauges**, build a sequence of **Move**, **Home X/Y** and **Measure**
steps, run it for a number of cycles, and type the dial-gauge readings when it pauses at a
**Measure** step. Sequences can be saved and reopened; every run writes a CSV
(`repeatability_<date_time>.csv`) with the plan and all readings.

In **Camera XY**, the page goes from top to bottom: what to measure, the targets on the bed, the
camera on the head. Only the fields of the chosen run are shown, and the round **i** next to each field
explains it. Start with the **Pilot**, first in **Simulate** to see the workflow.

**Targets.** With **3D-printed plate** selected, leave **Target layout (JSON)** empty to generate,
slice and print a plate with white crosses, or select the layout of an unchanged plate to reuse it.
For black targets on white paper, select **Paper (A4 PDF)** and click **Save paper targets…**. The app
saves a landscape A4 PDF and loads the matching layout JSON. Print at Actual Size (100%), verify the
50 mm scale, trim along the dashed line and tape the sheet flat where the text on it
says. Without the centred start (below), the crosses leave room for a camera offset that turns out up to 5 mm
different, so the sheet can be printed before the offset is measured.

**Starting above the centre cross** (paper, on by default): tick **I put the camera above the centre
cross myself** before saving the sheet. The sheet is then made for the middle of the bed, small enough
that the camera reaches every corner when it is taped up to 10 mm off. Home the printer without the
camera, mount the camera, tape the sheet down, and in **Printer Controls** move until the centre cross
is in the middle of the live image. Then press **Start**: the run reads the head position there, so the
camera offset is not needed. Do not push the head or restart the printer in between. Because the head then
stands in line with the sensor holder, the bed goes down and the head drives right of the holder before
X/Y are homed. The run refuses to start when the reported position cannot be right.

**The sheet may lie turned.** Every paper run first makes two short moves at the centre cross and sees
on the photos how the sheet is turned relative to the printer's X and Y, however the camera is turned
on the head. The corners are then looked up where they really are and all results are along the
printer's axes. The angle is in the report. A sheet turned so far that a corner is out of reach stops the
run before it drives there.

**Distance between small squares** is the app's ruler: measure it on the printed target, centre to
centre. It may stay empty until the setup pause of the run, which shows the drawn 12, 12 mm to replace.
A report made with exactly 12, 12 says so. The last sheet and its distance are remembered.

**Camera values are filled in** from what is already measured: the lens calibration and both heights
from the Focus-Field settings, the camera offset from the tactile sensor's offset. That offset is
only an estimate when the camera sits in another mount: **Work out…** calculates it from the X and Y
on the printer's screen with the centre cross in the middle of the live image. **Save to profile…**
stores the offset, heights and light settings in a **sensor profile**, the same profiles as in the
Focus-Field tab; choosing one fills everything in again. A value you typed is not overwritten unless you
choose another profile.

**Set exposure and LED ring automatically** (on by default) adjusts the light at the centre target
after homing, the way the Focus-Field tab does, and then keeps it for the whole run. In A–D it is set
once more when the sensor assembly goes on. The values are in `session.json` (`light`) and the report.
Speed, waiting time, cycles, photos per stop, gain and the lens file are under **Run settings**.

Before a real run the app asks you to confirm that the tactile sensor hangs in its holder and that
the head is right of the holder, and shows how many photos the run takes and the space they need in
the current runs folder. It does not start without enough space, while Print and measure, Home and
measure or a calibration is under way, or when the sensor is not in its holder. During the run the
tab shows the latest view of each target and counts readings without a usable detection.

Run the **Pilot** first to verify clearance, contrast, image detection and settling. **Complete
A–D protocol** compares XY homing and camera remounts at one XY speed. Only this mode uses the
**Sensor assembly** offset and Z. Phases C and D home X/Y with the sensor assembly on the head: the bed goes down
and the head moves right of the holder first, as after a sensor pickup. This has **not been tried on
the printer with the camera assembly yet**, so do a first run with 2 cycles, 1 remount and 2 cycles
per remount, and keep STOP within reach. The app pauses when you must mount the assembly or
reinstall the camera. The motors then stay on for 30 minutes: do not move the head or bed, and do not
home from the printer's screen. If you stop during such a pause the app no longer knows where the
sensor is and asks before the next homing. After the run the assembly is still on the head; hang it
back by hand. In **Speed trial (A only)**,
enter a comma-separated list of verified speeds. The run measures a common reference at **Move speed**,
then repeats the same diagonal at each listed speed. It records the firmware travel acceleration
when available. A run folder contains the target layout, captured images, CSV logs and comparisons.

A finished sequence is not the same as a usable measurement: the status, `report.md` and
`measurement_quality` in `session.json` give the valid and planned readings and name what is missing.
A stopped run keeps the readings it has. After **STOP** during a target print the app waits up to 30 s
for the printer to confirm. If it says the print may still be running, check the printer.

**Backlash (X and Y)** uses the first camera mount. It homes XY before the run, then approaches the
same centre cross from both sides along one machine axis at a time, with no homing between readings.
**Approach distance** sets how far the head moves away before returning along that axis.
The report gives X and Y in µm from the magnitude of the mean paired difference between opposite
approaches, with the signed difference and valid pair count. On the CoreXY gantry these are bed-axis
measurements of the coupled motion system. Check the centre cross and all four squares are visible
before starting.

---

## 7. Settings

### `machine_settings.toml` (the setup, shared through git)

The **one place** for everything that depends on the physical setup. It is checked when the program
starts; a wrong value gives a clear error with section and key. Change values here, not in code.

| Section | Holds |
|---|---|
| `[prusalink]` | Printer address and user (the password stays in the app). |
| `[printing]` | Filament, bed probe points, purge line position (`purge_start_x`, `purge_y`). |
| `[printer]`, `[work_area]` | Bed size, travel limits, usable area, Z max. |
| `[raster]`, `[fiducials]` | Cell pitch and margins; cone size and positions (the tip is rounded, radius 1.5 mm in `slicing/config.py`, because a sharp tip prints badly). |
| `[dock]` | Sensor holder: pickup position, line-up row, approach speeds, keep-out X range in front of the holder, park X (the head only moves along the door to it). |
| `[sensor]` | Nozzle → sensor offset (measured by the calibration), hover clearance, size. |
| `[forces]` | Contact detection, force limits (a touch aborts above 1100 g), force guard (trip 1200 g, 2000 g while the printer homes or picks up the sensor (`guard_homing_trip_g`), drop ≤ 30 mm), `telemetry_max_age_s` (moves stop when the newest load cell sample is older; 0.25 s, not yet measured). |
| `[calibration]` | Tolerances and the saved cone positions (`cone_F1..F3`) with where each cone lay on its plate (`cone_bed_F1..F3`): a plate with another layout shifts the saved positions by the same amount. |
| `[camera]`, `[focusfield]` | Camera scale and orientation (written by the automatic calibration) and Focus-Field defaults. |
| `[lighting]` | How **Balance LED ring** fills the camera (set with **Balance settings...**, see 5.5): `target_level` 0.85, `band` [0.75, 0.92], `high_percentile` 99.8 (default 99.5), `clip_pct` 0.5 %, `exposure_min_ms` / `exposure_max_ms` 0.05 / 2000. Optional section, first choices, not measured. |

A calibration writes the new cone position and offset into this file. Commit it if your team
should use it too; a `git pull` can bring in someone else's calibration.

### Per laptop (not in git)

Remembered automatically: the PrusaLink login, the ntfy topic, filament choice, calibration mode, Measure settings (including Material / Specimen / Sensor / Notes),
camera exposure/gain, photo / runs folders, and which boxes are folded open.

### Load cell scale

`calibration.json` holds the load cell scale: grams = scale × tared reading. Calibrate it again
after changing the load cell, the sensor mount or the firmware, or when forces don't match a scale.

**Automatic (recommended), with a scale under the sensor, up to 1 kg:**
1. Close the Touch Path Programmer and start the visual calibrator: `python GUI.py`.
2. Put a kitchen/lab scale under the sensor, switch it on and zero it with nothing on it.
3. Jog the sensor to a few mm (at most 15) above the middle of the scale.
4. Click **Weight calibration...** → **Automatic calibration (scale under the sensor)...**, choose
   up to how many grams (default 1000) and how many points (default 10).
5. For every point the printer lifts the sensor off the scale, **tares**, touches the scale and
   presses until the load cell reads the target (100, 200 … 1000 g), then **holds still** and asks
   *"What does the scale read now?"*. Type the scale's value; meanwhile the load cell is averaged.
   **Stop** (or Cancel in the question) ends it and lifts the sensor.
6. At the end a graph shows the load cell reading against the weight on the scale, with a
   straight line **through zero** fitted on the points up to your maximum (points above it are
   shown grey and not used: above ~1 kg the load cell bends away from a straight line), the
   previous scale and the residuals. It warns when the points are not straight. Graph, points (`points.csv`) and fit (`fit.json`) are saved
   in `logs/loadcell_calibration_<date_time>/`. Answer **Yes** to write the new scale into
   `calibration.json`; it is used right away in the calibrator and after a restart in the app.

The first point is pressed with the current scale; after that, the scale values you typed steer
the press, so the real force stays near each target even when the current scale is far off
(the old 0.550 was 1.64× too low and once pressed "1000 g" up to 1.9 kg).

**By hand:** **Add calibration point** (type the grams for each load), **Finish calibration**
(shows the fit), **Plot calibration**; then copy the fitted `a` into `calibration.json` yourself.

---

## 8. Safety

- **STOP** (red, in the run controls) stops every move at once (M410).
- **Never home (G28) with the sensor on the head.** The printer homes Y towards the door first:
  the sensor would hit the front of the printer, and Z homing probes the bed with the nozzle while
  the sensor hangs lower. The app refuses homing after **Pick up sensor head** until you confirm
  the sensor is back in its holder, and also whenever it does not know where the sensor is
  (**Sensor: unknown**: missing or damaged `dock_state.json`, or a pickup that stopped half-way; see
  [Pick up the sensor head](#pick-up-the-sensor-head)). This is a software check only: the app cannot
  see whether the sensor is really on the head, so answer the questions by looking at the printer.
- **Never home with the head in front of the sensor holder** (`[dock] keepout_x`): Y goes towards
  the door first and the head would run into the holder. The print's end G-code and the park
  before a print leave the head on the right.
- **If the printer restarts** (power, crash, USB loss) it forgets its Z height and calls the
  current bed height "Z 0": every height is then wrong, and the sensor stops far above (or runs
  into) the parts. Fix: hang the sensor in its holder, move the head right of the holder, let the printer home all axes, then **Pick up sensor head**.
- **Force guard**: above 1200 g (2000 g while the printer homes: G28 probes the bed with the load
  cell itself; and while the sensor is picked up: pushing into the holder's magnets) the bed drops by at most 30 mm, and it drops again only after a new
  move (so drift or a hand on the sensor can't walk the bed to the bottom).
- **Load cell data lost**: the force arrives over the network (UDP metrics). When the newest valid
  sample is older than `[forces] telemetry_max_age_s` (0.25 s, a conservative starting value still
  to be validated on the hardware), every move watched by the force (touch, slow approach, press
  step, automatic calibration presses) is stopped at once (M410) and does not go on; the result
  says *Load cell data lost* (status `telemetry_lost`). The force guard then also stops any move
  that is running and shows *LOAD CELL DATA LOST*. Without fresh data the jogger refuses **Bed up**
  (lowering the bed still works), and a photo is not labelled with an old force: its name says
  `F-unknown` and the force column stays empty. A software check is no emergency stop: keep the
  printer's own stop within reach.
- **Bed up** is refused in the calibration jogger once the sensor feels more than 100 g.
- Only **one program** may own the printer and the camera; a refusal names the program and PID
  that holds it.

---

## 9. Troubleshooting

| What you see | Cause and fix |
|---|---|
| *No Prusa printer found* | USB cable loose or printer off. Two Prusas connected: set `PORT_OVERRIDE` in `gantry_controls.py`. |
| *printer is owned by another application process (PID …)* | Another program (often a second Touch Path Programmer) holds the printer. Close it, or end that PID in Task Manager. |
| *Waiting to …: the printer is busy with …* | Normal for a few seconds. If it says *setting up the force data (M334)*: confirm the metrics address on the printer's screen. |
| *The USB connection to the printer was lost* | The printer restarted or the cable moved. It reconnects on the next command; after a printer restart also see "Z lost" below. |
| Sensor stops far above the parts / Z values strange | The printer restarted and lost Z. Take the sensor off, home all axes on the printer, put it back. |
| The procedure stops in the air ("touched" nothing) | A false contact: see the false-alarm check; raise `[forces] contact_hold_s` (e.g. 0.3–0.4). |
| No force data / empty force graph | Firewall rule for UDP 8514 missing (run `laptop_setup.ps1` again), or confirm the metrics address on the printer's screen. |
| *Load cell data lost: the last sample is … s old* | The force stream from the printer stopped during or before a move, so the move was stopped. Check the network cable and that the printer still sends metrics (force graph moving), then start the step again. Frequent stops with a good cable: the limit `[forces] telemetry_max_age_s` may be too tight for this network; measure before raising it. |
| *Camera disconnected: … waits until it is back* | The camera dropped out (USB cable, a camera reset) during a measuring run or an automatic calibration. Nothing is stopped: the head stays where it is, a phone notification goes out (if set up), and the photo is taken as soon as the camera is found again (it is looked for every few seconds). Plug the cable back in; *Camera back: … goes on* follows. STOP still ends the run. |
| *Printer not reachable* (PrusaLink) | Network cable, fixed address; `ping 192.168.50.2` must answer. |
| No purge line / poor prints | Plates sliced before the fix: import the dataset again. Check the filament and the nozzle type (the profile assumes a 0.4 HF nozzle). |
| Program slow to start | Should be ~2 s now even with 40-part plates; if not, update with `git pull`. |
| *IDS peak SDK (camera driver) is not installed* | Install the SDK (setup step 5) and restart the laptop. |
| *No module named …* after `git pull` | `python -m pip install -r requirements.txt` |
| Automatic calibration: *No imprint of the cone in the photos* | The sensor didn't touch, or the light is off. Both the plain contrast and the fine rings of the imprint were too weak (a change of the light over the whole gel alone does not count, an imprint with rings does). Check the light and that the calibration is roughly right. |
| Every command fails after a STOP (*Could not parse M114 response*) | Fixed: after a STOP (M410) the next command first puts the USB replies back in step. Before, every reply came one command late until the app was restarted. |
| *The app does not know where the tactile sensor is …* / **Sensor: unknown** | `dock_state.json` is missing (new laptop), damaged, or a pickup stopped half-way. Look at the printer, then answer **Pick up sensor head** (*In its holder* / *On the head*), the print question, or HOME AXES in the calibrator. After a half-finished pickup check by hand whether the sensor hangs on the head or in the holder. |
| *Could not save where the sensor is …* | `dock_state.json` (or its folder) is read-only or the disk is full. Fix that; until then homing stays refused. |
| *Photo not saved: …* / *… photo(s) NOT saved* / status `failed` | The camera could not write a photo (full disk, folder removed, camera error). The run stops; the photos saved before are valid, the missing one is in `failed_photos` (or `valid: false` in `images.json`). Free space and start a new run. |
| *procedure.json could NOT be written* / *Cannot update procedure.json* | The run folder became read-only or the disk is full. The run stopped and the folder may still say `running`: run `python -m pathprogrammer.validate_run <folder>` to see what is there before using the data. |
| Is this run folder usable? | `python -m pathprogrammer.validate_run <folder>` (see 5.4): errors mean missing/broken files or disagreeing records; use only photos with `valid`; judge the forces from `acquisition` and `force_trace`. |
| Anything hangs and you want to know why | Open `%TEMP%\prusa-direct-drive-serial.log`: every command to and reply from the printer, with time and what the program was doing. |
| The printer restarts by itself (X/Y/Z suddenly unhomed, Z reads 0) | Open the same serial log (on macOS `$TMPDIR/prusa-direct-drive-serial.log`) and look for lines with `*`: `USB printer DISCONNECTED` / `CONNECTED` (checked every second while the app is open) and `PrusaLink NOT reachable` / `answers again`. USB and PrusaLink gone at the same time = the printer restarted or lost power; only USB = the USB cable or the laptop; only PrusaLink = the network cable. Note the time and whether anyone was at the printer. On macOS a restart can start at the moment the USB port is opened (the open takes 4–6 s instead of milliseconds); the Focus-Field tab therefore keeps the port open between steps. |

---

## 10. Files the program writes

| Where | What |
|---|---|
| `plates/<dataset>/` | `plate_NN.3mf`, `plate_NN.json` (positions of parts and cones), G-code, slicer logs, `summary.json`. |
| `photos/` | Single photos (**Take photo**). |
| `photos/<date_start time>/` (`_2`, `_3`... when taken) | One measuring procedure: photos, `measurements.csv`, `procedure.json` (with final `status` and valid/invalid counts), `run_manifest.json` (provenance snapshot), a copy of `plate_NN.json`. Check with `python -m pathprogrammer.validate_run`. |
| `photos/autocal_<date_time>/` | One automatic calibration: before / after / difference images per touch, `autocal.json`. |
| `runs/<run name>/` (`_2`, `_3`... when taken) | Touch programs: `run_log.json`, `images.json` (per image `valid` / `invalid_reason`, final `status`), images, height map. |
| `runs/repeatability/`, repeatability CSVs | Positioning Repeatability sequences and logs. |
| `runs/repeatability/camera_xy/` | Camera XY targets, images, per-arrival CSV, session data and reports. |
| `logs/runs/focusfield/` | Focus-Field scans and analyses. |
| `%TEMP%\prusa-direct-drive-serial.log` | Every serial line to and from the printer, port opens/closes and failed connects with the reason, USB plug/unplug of the printer and PrusaLink state changes/outages (kept below 5 MB). |
| `machine_settings.toml` | Updated by a successful calibration. |

`plates/`, `photos/`, `runs/` and the test sets are not in git.

---

## 11. For developers

- Tests: `python -m pytest` from the project folder (pytest + pytest-qt; simulated printer and
  camera). Close the Touch Path Programmer first, or the printer/camera tests find the devices in use.
- Layout of the code: `pathprogrammer/` (PySide6 app; `ui/` holds the widgets), `slicing/` (plates
  and slicing), `touch.py` (force touching), `gantry_controls.py` (USB serial link),
  `strain_gauge.py` (force data over UDP), `GUI.py` (the calibrator / visual tool), `focusfield/`
  (optics), `machine_settings.py` (settings loader). A detailed map with design decisions is in
  [CLAUDE.md](CLAUDE.md).
- Team branch: `development-bep-groep`. The firmware lives in its own repository; never clone it
  inside this folder.

---

## 12. More documentation

| Document | About |
|---|---|
| [How to start.md](How%20to%20start.md) | First-time setup, step by step. |
| [docs/connecting-the-printer.md](docs/connecting-the-printer.md) | Network cable, fixed addresses, Windows and macOS, troubleshooting. |
| [docs/calibration-plan.md](docs/calibration-plan.md) | Background and plan of the calibration (layers, accuracy, next steps). |
| [docs/automatic-calibration-math.md](docs/automatic-calibration-math.md) | The maths of the automatic cone calibration, step by step. |
| [docs/focusfield.md](docs/focusfield.md) | Camera focus (Focus-Field MTF): setup, measurement, limits. |
| [docs/focusfield-review.md](docs/focusfield-review.md) | Review notes of the Focus-Field implementation. |
| [docs/macos-setup.md](docs/macos-setup.md) | Running on macOS (camera backend, printer). |
| [Tactile MNIST implementation plan](docs/tactile-mnist-implementation-plan.md) | Upstream benchmark, digit mesh provenance, and proposed acquisition protocols. |
| [printer_network/README.md](printer_network/README.md) | The network scripts and printer settings file. |
