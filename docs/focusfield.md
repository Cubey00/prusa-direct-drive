# Integrated Focus-Field / MTF workflow

Implementation baseline: `development-bep-groep` at
`086dc5f8f7a39e26a480f8c361eebc72a5c566b4`. The original patch was authored
against `645454b`; PR #2 preserves the three subsequent development commits.
No features were imported from `main`. The review corrections are described in
[the implementation review](focusfield-review.md).
The existing PySide6 printing/plates, three-fiducial calibration, CAD/path programming,
force-touch execution and macOS camera entry points remain in place. The Tk calibrator
continues to launch as a separate process.

This experiment fixes lens focus and varies **target working distance** by moving the bed.
It measures apparent regional best focus and system SFR. It does not isolate intrinsic
Petzval curvature or establish an ISO 12233 conformance claim.

## Start without hardware

```sh
python -m pip install -r requirements.txt
python -m pathprogrammer
```

Select **Focus-Field MTF**. The page opens in **Measurement** with **Use simulation**
enabled at the top, under **Camera and printer**. Turn off simulation when you're ready to
use the real camera and printer. The steps are numbered in the order you do them and only
the ones that apply are shown: on real hardware **Physical fixture and safety checks**
comes first, before the distance; in simulation it is hidden and the distance is step 1;
a motion-only dry run hides the chart steps.

1. On real hardware, work through **Physical fixture and safety checks**: record the measured WD reference and tick each check that holds.
2. Set the working distance, sweep half-span and step. The app fits whole steps on both
   sides of the working distance, within the requested span. For independent endpoints,
   use **Advanced scan settings → Use manual scan bounds**. The page warns if the
   selected grid misses the working distance.
3. For real hardware, generate both targets for the visible field or select the
   layout that matches your existing print. Simulation can use the bundled layout.
4. Use **Check chart** to capture a frame and check that the chart field and all four
   markers fit. The same step shows the loaded lens calibration or suggests the
   checkerboard test and provides instructions.
5. Review the range, positions, frame count and disk space. **Run scan** starts a
   simulated scan. **Review scan…** on real hardware asks for approval after the
   physical fixture and safety checks. A completed analysis is available under
   **Results**. **STOP** stays available while the worker is active. On real hardware the
   **Physical fixture and safety checks** are always shown; tick them before every run.

Use **Other run options** to select **Quick check**, run a motion-only dry run,
or load a scan recipe. Centering and scouting are under **Optional centering and scouting**.

The same analysis is available without Qt or a camera SDK:

```sh
python -m focusfield simulate --quick
python -m focusfield simulate --recipe experiments/focusfield_20mm.toml
python -m focusfield analyze logs/runs/focusfield/<run_id>
python -m focusfield analyze logs/runs/focusfield/<partial_run_id> --allow-partial
```

`--quick` uses one frame at each of 21 positions and one sweep. The versioned default
recipe uses 19.50–20.50 mm at 0.05 mm intervals, three frames per position and two
same-direction sweeps. Set `reverse_alternate = true` to compare sweep directions.
Simulation has a known radial best-focus surface with added apparent tilt and noise;
its output is explicitly labelled synthetic.

## Generate or use the supplied optical chart

The supplied SVG and physical-coordinate layout are preserved in `focusfield/charts/`.
The supplied generator is integrated as `focusfield/generate_chart.py`, with the original
command name retained as a root-level wrapper:

```sh
python generate_focus_chart.py --output charts/my_chart.svg --field-width 60 --field-height 45
# Equivalent package command; --help lists grid, square, marker, page and slant options:
python -m focusfield chart --help
python -m focusfield chart --output charts/my_chart.svg --rows 5 --cols 7 --angle 5
```

Each command writes the artwork and `<stem>_layout.json` together. The UI generator exposes
visible field dimensions and selects its new JSON for the next run. **Generate both charts…**
exports the MTF target with the lens checkerboard below it and a Siemens star below that, all in
one column, so going from one panel to the other is a move along a single axis.
Choose **A4 PDF** or **SVG** when saving. The PDF switches to landscape if needed and
preserves actual size. For sheets too large for a single A4 page, save an SVG and use larger paper.
The equivalent CLI command adds `--with-checkerboard`; use a `.pdf` output to get A4.
For other generator
options use the CLI, then **Use existing layout…**. The default is 31 slanted squares
(5 × 7 grid) and four unique `DICT_4X4_50` markers, IDs 0/1/2/3. The markers sit one grid
step in from the corners, in place of the four squares there, and are as large as fits
between the squares (at most 8 mm; `--marker-size` sets it). The extreme corners of a
wide-angle lens are squashed, out of focus and dark, and markers there could not be decoded;
the corner squares still measure the edge of the field.
These are optical markers, separate from tactile plate cones F1–F3 and slicing manifests.

The visible width and height follow from the lens and the working distance. With a
loaded `lens.json` they come from its measured intrinsics; otherwise from the nominal focal
length and pixel size (equidistant fisheye estimate, defaults: the 3.2 mm Lensation
B10M3218S123C on the IMX412 in `machine_settings.toml` `[focusfield]
lens_focal_mm` / `pixel_size_um`, editable in the panel). **Enter the visible field by hand**
overrides both. Print at 100%, measure the 10 mm scale bar and target flatness, and measure
field of view at the actual working distance. The nominal field is not a camera calibration. Marker visibility, local edge size, printing quality and distortion must be
checked across the complete scan. For a distorted lens, use a measured lens profile.

### Calibrate and measure on the combined sheet

1. Print at **Actual Size** (100%), verify the 10 mm scale bar, and tape the sheet flat to the bed.
   Center the Siemens star at the planned working distance. Adjust the lens until its
   blurred center is smallest in the camera image, then lock the focus.
   Complete the physical fixture and dry-run checks, including a
   verified XY clearance envelope across the entire sheet and selected Z range.
2. Use the printer controls and camera preview to center the **checkerboard
   panel** at the requested working distance. **Check chart** can confirm
   checkerboard corners before a lens profile is available. In **Prepare the
   target sheet**, choose **Measure optical XY mapping…**, enter the verified
   mechanical envelope, and approve the fixed-Z moves. The app saves and loads
   the mapping and records the checkerboard position when the measurements pass.
   With an existing mapping, use **Load measured optical XY mapping…** and then
   **Record checkerboard XY** instead. For automatic transfer after calibration,
   frame the MTF panel and select **Record MTF chart XY**. That button saves
   printer coordinates and works before the MTF markers pass calibrated detection.
3. Choose **Calibrate lens…** or **Calibrate lens and review scan…** and approve the printer motion. The app
   samples multiple XY positions at a near, middle and far depth, with the lens focus
   fixed. The depths are the selected sweep's ends, widened to at least 1.5 mm either side
   of the middle (`LENS_DEPTH_HALF_SPAN_MM`, inside the fixture's usable Z), and every
   depth is reached moving towards the lens from 0.3 mm farther away
   (`LENS_Z_APPROACH_MM`), so Z play is the same in every photo. The fit gets the paper
   distance, and with it the focal length (their ratio is well pinned, ~121 px/mm), from
   how the board grows over these steps: on 2026-12-09, with ±0.5 mm and the near depth
   reached moving down but the far one moving up, the near photos sat ~0.08 mm short
   (backlash) and distances from 21 to 23 mm fitted almost equally well. The fit does not
   use the nominal working distance except as a starting value. A wider span blurs the
   board more at the ends; if it is no longer detected there, the attempt folder shows it. It fits a fisheye model using the
   printed square spacing and measured changes in Z, in two stages. First a rigid
   fit: the drawn 3 mm grid, a flat board and one XY per position. Then, starting from
   that, it also estimates where each printed corner really is (in the board plane
   and in height) and gives each near and far photo its own XY relative to that
   position's middle photo. A paper chart is not exact (on 2026-12-09: corners up to
   0.17 mm off the grid, heights ±0.1 mm) and the head moves by up to ~0.09 mm between
   the photos of one position, so the rigid fit was 5.76 px RMS; the second stage fit
   the same photos at 1.77 px, held-out views 2.0–2.7 px. The board estimate cannot
   change the scale (the average square stays 3 mm). The fit is refused when a printed
   corner would have to be more than 0.5 mm off the grid or 1 mm off flat, or a photo
   more than 0.3 mm off its middle photo. A flat, rigid chart gives more margin.
   The lens must also be valid over the whole frame, not only where the board was seen:
   the fit keeps the image radius growing with the ray angle out to 85° and pulls the
   focal length weakly towards the fixture's nominal lens (`lens_focal_mm` /
   `pixel_size_um`), and a result whose radius stops growing before the farthest frame
   corner, or that does not undistort and distort a grid over the whole frame back to
   within 0.5 px, is refused ("not valid across the whole frame"). On 2026-12-09 a fit
   without these had its radius turn back at 2027 px (53°) while the frame corners lie
   2604 px from the optical centre; the board had only been seen out to 1668 px. Photos
   with the board nearer the frame edges measure the outer distortion instead of
   extrapolating it. The calibration needs the
   raw camera data: choose the **Measurement** scan preset. On **Quick check**
   (8-bit RGB, demosaiced) the app refuses it; there the corners land up to
   ~14 px from the raw Bayer ones, fine for checking the framing only.
4. Every attempt gets its own folder `lens-<time>-<id>/` under the Focus-Field runs
   folder, kept when the calibration fails too (the failure message names it):
   `position_<N>_<near|mid|far>.tiff` (21 raw frames, about 0.5 GB),
   `lens_samples.json` with per photo the target and reported position and the 35
   detected corners, and the fit: camera matrix, distortion, placements, the estimated
   printed-corner offsets and heights, each photo's XY shift, and the RMS error of every
   view for the rigid and the final fit. A failed fit names its worst view (position and depth).
   The fit report also records the **coverage**: how far from the optical centre the board
   was seen, in 24 directions, against the region of interest (the largest circle centred
   in the frame). The fisheye model is the same in every direction, so when the board was
   seen at least as far out as the circle's farthest point in some direction
   (`measured_radially`), the model's distortion is measured over the whole circle; the
   directions where the board stopped short only matter for an uneven (tilted or
   decentred) lens, which the model cannot describe. The success message says it in one
   sentence. On 2026-12-09: seen to 1668 px, the circle reaches 1593 px, but towards the
   top and bottom only ~1000–1250 px. The detector needs the whole board in view, so
   corners can come no closer to the frame edge than about one square; the circle touches
   the top and bottom of the frame, so no full-board checkerboard reaches there (1.5 mm
   squares would gain ~140 px).
   When the held-out views pass the 3-pixel limit, the app saves and loads
   `lens.json` in that folder. If you recorded
   the MTF position, it moves there and checks the chart with the correction applied.
   A passing check opens the usual scan review for approval. Otherwise, center the MTF
   panel and select **Check chart** when ready. STOP cancels the active operation.
5. The team's standard lens profile is kept in git as
   `calibration_records/lens_<date>.json` (with `lens_<date>_fit.json`: how it was
   fitted and from which attempt) and named in `[focusfield] lens_calibration_record`.
   When you switch to the real camera and no lens is loaded, the panel loads it if its
   camera serial matches `camera_serial`; the lens label then says *Standard*. A file that
   is missing or belongs to another camera is not loaded and the label says why. To make
   a new calibration the standard, copy its `lens.json` into `calibration_records/` under
   a new dated name and point the setting at it. The current one,
   `lens_2026-12-09.json`, was fitted afterwards from the saved corners of attempt
   `lens-20261209T134055-1aaa9402` with the two-stage fit, the shape constraint and the
   whole-frame check (1.77 px RMS, held-out 2.0–2.7 px, focal length 2602 px). Its focal
   length is ~26% above the nominal 3.2 mm lens (2065 px); held at the nominal value the
   fit is 3.9 px with the board 17 mm away instead of 20, so the data disagree with the
   datasheet, and ±0.5 mm of depth cannot separate focal length from distance well. No MTF
   chart check followed that fit, so run **Check chart** once.

### Calibrate the lens from saved checkerboard images

Use a flat, rigid checkerboard with known square spacing. Lock the lens and use the
same focus, camera, resolution, crop, orientation and binning as the MTF capture.
Save full-size RGB or monochrome images from that setup. For a 20 mm experiment, take
the calibration views close to that working distance. Vary the board's tilt and position
so the inner corners sample the center and all sides of the usable field. Keep the
entire checkerboard visible in each shot. Collect at least eight fit images and two
separate validation images, including views near the edge of the field.

This example uses a board with seven by five **inner corners** and 5 mm squares.

```sh
python -m focusfield calibrate-lens --camera-serial CAMERA_SERIAL --corners 7 5 --square-mm 5 \
  --images calibration/*.tif --validation validation/*.tif --output lens.json
```

The command reads saved images and reports the fit RMS and each validation view's
RMS. It uses the standard OpenCV pinhole model with radial and tangential distortion.
The command requires each validation view to fit within 3 native sensor pixels RMS.
**Lens calibration help…** in **Check the chart** explains automatic calibration and gives the manual command for the current
platform, including PowerShell on Windows. Use **Load lens calibration…** in the
same step, then run **Check chart** on the flat MTF target. The app checks the
camera serial and native image size.
If using a recipe file, put `lens_calibration = "lens.json"` in its top-level settings,
with the path relative to the recipe. The run snapshots the profile for offline analysis.

An existing OpenCV pinhole calibration can be imported as JSON with `camera_serial`,
`image_size_px` as `[width, height]`, a 3×3 `camera_matrix`, and a flat `dist_coeffs`
array in OpenCV order `[k1, k2, p1, p2, k3]`. The last coefficient is optional.

## Save and reuse a sensor profile

In real mode, both Focus-Field tabs share the same **Sensor profile** selection. Start with
**Machine settings**, record the two measured Z/WD pairs, set the fixture limits, and enter the
usual sweep. Click **Save sensor profile…** to give this setup a name. The profile keeps the
reference record, fixture settings, nominal working distance, step, and centered or manual
sweep bounds. Profiles are local to the app and the selected machine settings file.

To reuse a setup, select its profile and confirm the mounted setup. The distances stay editable
for the current run. To retain edits, click **Save sensor profile…** and choose **Update** or
**Save as new profile…**. Fixture and reference edits on a named profile also require this save
to persist. A changed reference creates a new calibration record and requires the fixture
checks again. Switching setups clears the previous setup's session checks.

## Configure a physical fixture

Physical scans are disabled in the shipped settings. Edit **the existing**
`machine_settings.toml` `[focusfield]` section, or use `PRINTERPROJECT_SETTINGS` for a
separate measured machine profile. Older settings without this section remain valid and
leave optical motion disabled. Do not copy the simulator's 99–101 mm Z interval into a
real profile.

| Setting | Meaning |
| --- | --- |
| `enabled`, `measured` | Both must be true before physical scanning |
| `fixture_id`, `calibration_id` | Actual fixture and independently measured optical calibration identifiers |
| `camera_serial`, `firmware_id` | Camera identity and verified mounted custom-firmware build |
| `safe_z_min_mm`, `safe_z_max_mm` | Measured collision-free interval, inside `printer.z_max` |
| `reference_z_mm`, `reference_wd_mm` | Reported printer Z and independent distance from defined front-lens reference to target |
| `minimum_wd_mm` | Minimum permitted lens/target working distance. A separate limit from `safe_z_min_mm`: motion starts at whichever Z is higher, the closest safe Z or the Z where the WD minus `wd_uncertainty_mm` reaches this minimum. Set `safe_z_min_mm` to the real mechanical limit; it may lie closer than the minimum WD |
| `wd_uncertainty_mm` | Positive measured WD calibration uncertainty; included in clearance check |
| `position_tolerance_mm` | Command/readback acceptance tolerance; does not establish physical accuracy |
| `z_speed_mm_s` | Bounded scan speed (default 1 mm/s) |
| `motion_safety_verified` | Independently verified full fixture/housing/nozzle clearance and mechanical behavior |
| `camera_pipeline_verified` | Actual camera format, dimensions, CFA, ROI/binning, linearity and processing verified |
| `verified_pixel_format` | Optional verified native capture format used automatically by the physical Measurement preset |
| `frame_timing_verified` | Supervised verification that restart/discard accepts only post-settle exposures |
| `wd_reference_record` | Immutable JSON record of two independently measured WD/Z positions, with date, method, lens plane and operator. Saved by default in `calibration_records/` inside the project and written as a relative path, so it travels with git to every laptop (an absolute path still works) |
| `lens_calibration_record` | Measured lens profile (`lens.json`) the panel loads by default in real mode for this `camera_serial`, relative to the project folder like the WD reference (`calibration_records/lens_2026-12-09.json`); `""` = none |
| `sfr_reference_verified`, `sfr_validation_id` | Separate investigator attestation of same-raw-image reference comparison; needed for measurement validity, not merely acquisition |

The mapping is `WD = reference_wd_mm + reported_Z - reference_z_mm`: increasing Z lowers
the Core One bed. Verify this sign on the actual fixture. The tactile `[camera] mm_per_px`
and unmeasured sensor offsets are not used as optical calibration.

All three physical verification flags ship **false**. A supervised **motion-only dry run**
requires an enabled/measured fixture, verified mechanical clearance, measured WD reference,
safe travel/minimum-WD bounds, firmware/STOP and Z-direction checks, idle-printer checks and
explicit operator approval. It neither creates nor opens a camera, and does not require
camera pipeline/timing or lens/chart acquisition checks. A successful motion-only run
still acquires no optical data and never marks a measurement valid.

**Image-acquiring motion operations (scans, centering and scouting)** additionally require camera pipeline and
frame timing verification, lens/chart checks and a completed collision-free dry run.
The motion adapter enforces mechanical prerequisites; the controller enforces the
operation-specific acquisition prerequisites. Older enabled profiles remain blocked
until the applicable checks and the measured WD record are supplied.
Setting flags is an operator attestation, not something inferred from a successful software test.

**Fixture settings…** under **Physical fixture and safety checks** sets the safe Z range,
minimum working distance, `firmware_id` and the flags `measured`, `motion_safety_verified`, `camera_pipeline_verified`,
`frame_timing_verified` and `enabled`. The **Machine settings** selection saves these to
`machine_settings.toml` (you can also edit the file).
Save asks for a check box and the word `VERIFIED` typed out, and the window says what still blocks
**Allow motion** (for example a missing WD reference). These saved flags are separate from the
tick boxes on the tab, which only count for the current session: motion needs both. Under the
buttons the tab says which saved flags still block motion. Saving a new WD reference sets
`enabled = false` again, so open **Fixture settings…** after recording one.
The software does not perform those physical verifications or authorize unattended use.

### Record the physical WD reference (no automatic motion)

The steps below use the **Machine settings** selection. For a named profile, the same dialog
opens the saved pairs for editing and applies any changes to the current setup.

Use **Record measured WD reference… (no motion)**, with motion disabled. Its **Safe Z range** box
sets `safe_z_min_mm` / `safe_z_max_mm` in `[focusfield]` (0–0 until set; **Fixture settings…**
sets the same range): raise the bed with the printer's menu until the lens almost touches the
chart, take that Z plus a margin as the closest (min) Z, and the largest Z you want to use as the
farthest (max, at most `printer.z_max`). **Read from printer** fills either one from the printer's
current Z. The range must include both Z positions of the WD reference, and at the farthest Z the
working distance (minus its uncertainty) must reach `minimum_wd_mm`; motion itself starts at the
higher of the safe Z and the minimum-WD Z (`usable_z`). The range is saved together with the
record, in one checked write of `machine_settings.toml`. The window fills in what it can: the
fixture name from the settings, the camera serial from the last camera frame (press **Check
chart** once) or the loaded lens calibration, the operator from the login name, and the
"measured from", method and accuracy from the previous record. Chart notes are optional.
Then, at two positions 1–5 mm apart, enter the printer Z (type it or **Read from printer**,
which only reads) and the working distance you measured from the lens reference to the chart.
The measured WDs start blank. A live line under the measurements says what still blocks saving
and whether Z and WD changed by the same amount within twice the stated accuracy; Save is enabled
only then. A marker size or focus peak is not an independent distance measurement.

Save a new JSON filename; records cannot be overwritten by this procedure. The selected
machine profile receives the reference, calibration ID and absolute record path, and
`enabled` is explicitly set **false**. Other mechanical/camera/timing checks remain separate.
Changing WD calibration requires a new preview and review of physical bounds before enabling.
The record is copied into every physical scan/setup manifest for reproducibility.

### Verify working distance with the camera

**Check chart** estimates pose from the 16 outer corners of markers 0–3. The
camera profile must match the camera serial and native frame dimensions. The
pose fit uses the measured pinhole or fisheye model and checks both planar
solutions, positive depth, tilt and corner reprojection in native sensor
pixels. BayerRG uses the existing G1 lattice with a two-sensor-pixel pitch and
a one-pixel horizontal origin offset. The marker homography still locates the
MTF regions. SFR samples still come directly from the captured image.

The fitted plane in camera coordinates has a unit normal `n` and contains
`t`, the chart origin in camera coordinates. The optical-axis intersection
from the camera projection centre is `dot(n, t) / n.z`. The perpendicular
distance is `abs(dot(n, t))`, and tilt is `acos(n.z)`. The signed optical
reference offset is the Z coordinate where the physical front-lens reference
plane intersects the optical axis, with positive Z toward the chart.
**Optical WD = axial distance − offset.** A camera profile alone supplies only
the projection-centre distances. Reported printer WD comes from the existing
measured fixture reference and a read-only position query. Both WD values need
the same reference plane and target surface definition for a comparison.

#### Measure and validate the optical reference

1. Use the IDS U3-38L1XLS-C and Lensagon B10M3218S123C in their final fixture.
   Lock focus and calibrate the lens at the intended close distances, with
   held-out calibration views covering the field. Use the native frame size
   and the intended acquisition format.
2. Measure the printed outer edges of all four markers and their positions
   with a calibrated instrument. Check the chart's flatness and verify its
   printed scale. Use a copy of the layout with measured `top_left_mm` and
   `size_mm`, using the same coordinate system as the MTF regions. If the
   print has appreciable skew, unequal axis scales or non-square markers,
   replace the print. The layout represents each marker as an axis-aligned square.
3. Identify the physical plane and patterned surface used by the existing WD
   reference. With a stationary, near-normal chart, independently measure
   several gaps from that plane to the patterned surface at the optical-axis
   intercept using suitable calibrated metrology. Use Check chart with the
   lens profile to obtain the corresponding camera-centre axial distances.
   The difference between each axial distance and independent gap estimates
   the offset. Record its sign, uncertainty, method, instrument, date and
   operator. Nominal focal length, viewing angle and mechanical dimensions do
   not determine this offset.
4. Freeze the lens, layout, detection mode and offset. Capture repeated,
   stationary images at separately verified gaps near 18, 19, 20, 21 and
   22 mm, including a case where printer WD reads 20 mm and independent
   metrology shows 18 mm. Cover the intended tilt and lateral offsets and
   include low-contrast and defocused frames. Use independently measured
   optical-axis gaps at the tilted positions. Report signed error (bias),
   absolute error, repeatability, detection/failure rates, and the total
   optical uncertainty including the offset and independent metrology. Retain
   the validation data separately from the images used to determine the offset.
5. Compare the two values of `optical_refine_corners` on the same frames,
   checking rejection rate, reprojection and distance error against ground
   truth. Subpixel mode uses the successful detection image (including the
   existing lens-rectified fallback) and maps the corners back to native
   coordinates. Choose the mode supported by the measured results. The
   default preserves the original corner detector. A low pixel residual on
   its own cannot establish metric accuracy. Uniform print-scale error and
   some errors in intrinsics can yield a good reprojection fit at the wrong
   distance.

#### Load the measured record

Get fingerprints for the exact lens and marker geometry from the repo.

```sh
python - <<'PY'
from focusfield.chart import load_chart
from focusfield.lens import LensCalibration
from focusfield.optical_distance import lens_fingerprint, marker_geometry_fingerprint

print(lens_fingerprint(LensCalibration.load("lens.json")))
print(marker_geometry_fingerprint(load_chart("measured_layout.json")))
PY
```

Save an `optical_reference.json` with the following fields. The numbers
below illustrate the schema. Replace them with measured values and both
fingerprints with the generated strings.

```json
{
  "offset_mm": 1.25,
  "uncertainty_mm": 0.08,
  "lens_reference_plane": "Exact description from the measured printer WD reference",
  "provenance": "Offset record: method, instrument, date, operator and data location",
  "lens_sha256": "<lens fingerprint>",
  "marker_geometry_sha256": "<marker geometry fingerprint>",
  "pixel_format": "BayerRG8",
  "refine_corners": false,
  "validation": {
    "checks_mm": [[18.00, 19.29], [20.00, 21.24], [22.00, 23.21]],
    "uncertainty_mm": 0.20,
    "max_tilt_deg": 5.0,
    "max_axis_offset_mm": 4.0,
    "max_reprojection_rms_px": 2.0,
    "provenance": "Independent validation record and uncertainty budget"
  }
}
```

Each `checks_mm` pair is `[independent physical WD, fitted camera-centre axial
distance]`. Use at least two distinct gaps spanning the measured operating
range. The range, tilt, lateral distance of the axis intercept from the marker
field centre, and reprojection limit gate absolute WD. The total validation
uncertainty must cover the offset uncertainty and the residual of every check.
Without matching and applicable validation, Check chart reports the
projection-centre distance when pose is available.

Add these top-level options to a copy of your scan recipe before any TOML
table headers. Paths are relative to the recipe. Load it through
**Other run options → Load recipe…**, select the same
capture format as the record, and run **Check chart**.

```toml
chart_path = "measured_layout.json"
lens_calibration = "lens.json"
optical_reference = "optical_reference.json"
pixel_format = "BayerRG8"
optical_refine_corners = false
measure_optical_distance = true
# Optional minimum warning threshold in mm, chosen from physical validation.
# optical_discrepancy_threshold_mm = 0.5
```

The warning threshold is the greater of the configured value and the sum of
the validated optical and printer WD uncertainties. Verify that an intentional
2 mm mismatch reliably exceeds this threshold before relying on the warning.
`measure_optical_distance` opts scans into per-frame verification. Check chart
always attempts optical verification when a lens profile is loaded. A scan
warning flags a potentially invalid measurement in the manifest and report.
The feature adds diagnostics only. Motion and focus-curve distances still use
the measured printer reference.

The automated tests use synthetic images and corner coordinates. Absolute
accuracy, reliable detection of a 2 mm difference, and the best refinement
mode for this camera and lens still require physical validation.

### Optional physical XY centering

**Check chart** reports the projected chart-field center,
the four marker corners/centers, reprojection RMS and center error in original sensor pixels.
If marker detection fails, the preview lists decoded and missing IDs. Frame each complete
black marker border with its light margin. If all four IDs decode but reprojection exceeds
the displayed limit, check that the printed chart matches the loaded layout and lies flat.
With a measured lens loaded, corners that miss the limit are located again from lines fitted
along each marker's edges (`marker_corner_method` `edge_lines`): the outer markers are soft when
the focal plane is curved, and blur moves corners but not straight edges. That step also measures how
much larger the tags were printed than drawn (ink spread, the same on every edge, at most 0.05 mm;
`marker_print_growth_mm`) and removes it. The limit stays the same.
The message gives the error per marker, and a failed check keeps its photo in
`<runs>/focusfield/check-<time>/` (`chart.tiff`, `check.json`).
Curved rows or columns on a flat chart indicate distortion that a homography cannot model.
Before lens calibration, the setup preview can show checkerboard corners or
try approximate lens correction and local contrast enhancement to decode MTF
markers for framing. The measured lens profile is used for the full MTF check.
Without an optical XY profile, error is relative to the image midpoint and is diagnostic only.
Centering can be selected when the preview shows an alignment error and a valid XY mapping is loaded.

#### Automatic exposure and LED ring

**Set exposure and LED ring automatically** (on by default, real camera only) adjusts the light
in **Check chart**, **Check checkerboard** and before every scan. It uses the `[lighting]` values of
`machine_settings.toml` on the green plane of the whole frame. The exposure does the work. The ring
dims only below the shortest exposure and brightens only when the exposure would exceed 100 ms. The
result goes into the Exposure field. A scan first moves to both ends of its sweep and keeps one
exposure for all frames (`lighting_adjustment` in `manifest.json`). It stops before the sweep when
the chart stays overexposed.

#### Proposed sweep

When a scan fails its quality checks and most edges with a clear trend get sharper towards one end,
the app proposes a coarse sweep of at most 6 mm that way. It stays inside the measured safe Z and
minimum working distance, and keeps every square in view when a lens profile is loaded. The trend
uses the 20–80% edge width (`edge_width_px` in `sfr_results.csv`). Accepting fills in the sweep only:
do a motion-only dry run for the new range, then check the chart and review the scan. The guided tab
goes to that motion check by itself.

The edges inside the run's sensor circle are judged separately (`focus_range.circle_votes` in
`analysis.json`). When the circle's MTF50 peaks within the sweep, or most of its edges are sharpest there,
no new sweep is proposed, whatever the outer squares say. When its edges agree on a direction, that
direction is used. Only a circle without a clear answer leaves it to the whole chart. The message also names what limits a closer sweep: the measured safe
range, or the size of the chart. A chart generated for a 20 mm working distance loses its outer squares at
about 14 mm; generate one for a shorter working distance to go closer.

An optical XY profile is a separate JSON measurement, loaded with **Load measured optical
XY mapping…**. It must map small **printer XY changes to image-center changes**, including
axis reversals/nonorthogonal axes, at the actual working Z and image configuration. The
correction solves `J * delta_machine = -error_image`. Never copy tactile `mm_per_px`.
**Measure optical XY mapping…** uses supervised small displacements at fixed Z.
It fits from four axis moves, checks two diagonal positions, and measures
image repeatability on two returns to the starting position. It uses the
checkerboard's central corners in native sensor coordinates, so the first
mapping can be measured before the MTF marker check or lens calibration.
Every position, the start and both returns included, is approached from
`APPROACH_MM` (0.3 mm) in −X only, so the last move is a pure +X move. The Core One
is a CoreXY printer: a pure X move turns both belt motors forward, so the belt play of
both is the same in every photo (on 2026-12-08 returns approached from another side
were 8.85 px off with identical motor step counts). An approach from −X −Y does not do
this: a diagonal move turns only one motor, and on 2026-12-09 all the error lay along
x − y, the motor it never moved. The checkerboard corners are refined to sub-pixel on the
full-resolution analysis plane with a window of a quarter of the corner spacing
(`flat_calibration.REFINE_WINDOW`): the detectors' own 5 px refinement left the corners of a
blurred board on steps of 2–4 sensor px, and on 2026-12-09 that alone failed three mappings
(up to 6 px residual + 10 px return error) that pass at about 1 + 1 px with the refinement.
The mapping passes when the largest fit residual plus the largest return error is at most
`MAX_ERROR_PX` 12 px (about 0.12 mm; 3 px until 2026-12-09, when the same setup repeated to
about 0.01 mm in one run and 0.04–0.07 mm in the next, so 3 px passed or failed by chance).
The test displacement defaults to 1 mm per axis (0.25–1 mm): the image area the mapping
trusts is the sample hull minus residual and return error, about 20 px at 0.5 mm with
10 px of error and about four times that at 1 mm. When a failed mapping's returns to the
start are at least 6 px off (`BELT_HINT_RETURN_PX`, half the limit), the message says how far in mm the head missed the start and asks
to check the belt tension and that the camera and the checkerboard cannot move. Each attempt gets its own runs
subfolder `xy-<time>-<id>/` with `xy_mapping_samples.json` (per position: offset,
target and reported XY, checkerboard centre, device frame ID; the per-sample fit and
return errors; outcome and message) and `position_NN.tiff`, kept when the mapping
fails too (the failure message names the folder). A successful mapping is saved there
as `optical_xy_mapping.json`. The measured map provides starting positions for lens calibration.
For later automatic chart centering, use it at the same Z with a measured
lens profile whose optical centre lies within the sampled image region.

Measure the XY Jacobian separately from the lens profile. Both measurements should use
the actual lens and imaging configuration. The XY mapping still uses chart-center errors
in native sensor coordinates.

Example profile structure (illustrative numbers; **not a physical calibration**):

```json
{
  "calibration_id": "replace-with-measured-id",
  "fixture_id": "replace-with-fixture-id", "camera_serial": "replace-with-serial",
  "measured": false, "clearance_verified": false,
  "jacobian_px_per_mm": [[-16, 3], [2, 16]],
  "optical_center_px": [2028, 1520], "image_size_px": [4056, 3040],
  "valid_radius_px": 40, "uncertainty_px": 0.5,
  "residual_px": 0.5, "max_residual_px": 2,
  "safe_x_mm": [0, 0], "safe_y_mm": [0, 0], "safe_z_mm": [0, 0],
  "housing_radius_mm": 0, "housing_below_nozzle_mm": 0,
  "target_height_mm": 0, "clearance_margin_mm": 0,
  "method": "", "operator": "", "measured_at": ""
}
```

All bounds are machine coordinates. The XY rectangle represents an independently checked
clear space, shrunk by the complete housing/nozzle envelope radius. Printer travel limits
are checked independently. At the current Z, require
`Z - housing_below_nozzle_mm - target_height_mm >= clearance_margin_mm`, as well as both
the fixture's Z limits and the XY calibration's safe travel Z interval. A rectangular
envelope must be conservative for **every point of the straight travel segment**, not
only its endpoints. Include mounts, sensor/nozzle housing, obstacles and chart substrate.

After a successful preview, **Center chart…** asks the operator to approve the bounded
physical operation. Defaults: at most 8 iterations, 0.25 mm per step, 2 mm total travel,
1 mm/s and 2 sensor-pixel convergence tolerance. These are setup control limits, not
claims of stage accuracy. The runner re-detects after every settle, verifies XYZ readback
and the observed mapping response, and stops on lost markers, clipped/poor edges,
non-improvement, residual mismatch, budget exhaustion or STOP. It does not raise/lower Z,
home, or make a recovery move. Initial/final errors, XYZ, frames, mapping and operator
approval are saved in the setup manifest. Test the simulator and small supervised steps first.

### Optional bounded coarse scout

**Scout focus interval…** is available after a successful chart check. Its dialog
suggests a short Z interval around the nominal WD within the measured fixture limits.
Review the position count and adjust the bounds, coarse step and fine step in the dialog.
Widening to the full verified interval is optional and its maximum travel and position
count are shown before approval. The scout snapshots a
separate `ScoutRecipe`, not the final acquisition recipe. Default coarse step 0.1 mm,
fine step 0.025 mm, one full-resolution frame/position, maximum 101 positions. The initial
interval must contain at least five positions, and all commands have 0.001 mm precision.

The runner first requires all four chart IDs, full-field visibility and acceptable
reprojection at the current position. Initial slanted edges may be defocused/unusable:
the scout retains those frames/flags and searches only inside the verified mechanical
envelope. At each position, only edges that pass the unchanged strict MTF checks
contribute metrics; missing regional metrics are never filled or treated as focus peaks.
Each region still needs at least five usable positions with two on either side of its peak.

An unbracketed curve or insufficient usable edge samples can trigger one extension to
the already measured fixture's full safe Z envelope. This extension is included in the
operator's approval and total position budget. Flat/noisy usable curves, lost markers,
clipping, image-border failure or excessive reprojection stop the scout. No fine scan
is proposed without strict center/peripheral peak coverage; a boundary/outside peak
never authorizes travel beyond that envelope.
There is no unbounded search or image-derived collision-clearance inference.

Every required regional peak needs two coarse positions on each side. The numerical
defaults reject metric spans below 0.02, local-fit RMSE above 0.04 and fit uncertainty
above half a coarse step; these are configurable scout usability gates, **not lens
pass/fail specifications**. The known simulator's cusp-like coarse peaks have RMSE up to
about 0.031. Validate different optics/noise against independent data before changing gates.

The proposed fine interval surrounds all required peaks with at least two fine samples
on either side, inside both measured and already sampled bounds. Widely separated peaks
produce an explicit **broader scan required** result. Best-focus WD estimate, statistical
fit uncertainty and absolute WD calibration uncertainty remain separate. The proposed
recipe **retains the user's requested nominal WD**, normally 20 mm; scouting never
changes it to the interval midpoint or a focus peak. When the nominal plane lies in
the proposed interval, the fine grid is anchored to that command so it is sampled.
If that command is not representable at the driver's 0.001 mm Z precision with the
measured WD reference, the proposal fails explicitly instead of rounding the nominal
measurement plane. Verify the reference/command; software must not invent calibration.
If the focus interval excludes it, `separate_nominal_plane_required=true` is saved in
the proposal/recipe. The UI displays a persistent warning that a separate measurement
at the requested distance is needed; no extra move outside the proposed bounds occurs.

The scout range appears as a draft beside the current range. **Review scout range**
reviews that draft with the current capture settings and requires a separate physical
approval. The manual or centered range stays available. Setup history and the selected
proposal are linked into the acquisition manifest.

Before a physical scan, independently verify mechanical clearance, full travel, stage
repeatability, firmware, STOP, fixed lens focus, chart scale and exposure. The UI requires
explicit setup checks. Select **Motion-only dry run** and **Run dry run** under supervision,
then confirm the completed collision-free dry run before acquiring images. The initial Z
must already be inside the validated interval.

**Measurement** defaults to 12-bit `BayerRG12` in the bundled recipe. Select another
native format under **Advanced scan settings** or load a recipe with a different
`pixel_format`. A physical fixture's verified format takes precedence when
`camera_pipeline_verified` and `verified_pixel_format` are set. If the camera or
driver cannot supply a native measurement format, select **Quick check** for a
provisional RGB8 scan with one frame per position and one sweep. Run **Check chart**
again after changing format. The chart check and scan use the selected preset's
format, exposure and gain. Measurement retains the loaded recipe's capture counts
and camera settings. Alternate sweep direction is available with two or more sweeps.

The adapter sends absolute Z only, waits for the driver's M400 and checks position before
and after capture. It never homes (`G28`), probes, starts force metrics, or touches the chart.
No optical control imports `imaging.py` or its device/saver side effects.

## Ownership, printer state and STOP

The main window excludes physical optical operations from calibrator/touch/print actions.
OS-backed `DeviceLease` locks also protect the printer and camera across application
processes, including the Tk helper. Serial ownership lasts from `connect()` to `disconnect()`;
camera ownership lasts until `close()`. PrusaLink control/upload holds the same printer
lease for its request. OS locks are released on process exit. The locks are cooperative
and cannot prevent an unrelated external application or another computer controlling devices.

The Focus-Field tab opens the printer's USB port once and keeps it open between steps
and preview reads (`gantry_controls.keep_link_open`; `disconnect()` then leaves the port
open). On macOS opening the port sometimes hung the printer's USB for 4–6 s and then
restarted the printer (2026-12-08: all three restarts began at a port open). The kept
port is closed when the calibrator starts, before a PrusaLink action (upload, pause,
stop), when the app closes, or when the link breaks (it reopens on the next command).

PrusaLink is checked before opening the serial connection and before each position. The
first check, before the stage opens, passes only known idle states. Every later check comes
after the run's own moves: it first waits `PRE_MOVE_PAUSE_S` (0.5 s) and then also accepts
`BUSY`, because PrusaLink reports BUSY for a few seconds after each USB move (on 2026-12-08
this stopped every run at its second position). Printing, paused, attention and error states
still stop the run. A missing/unavailable PrusaLink connection needs the explicit manual-idle
checkbox; a known active/paused/busy state at the start cannot be overridden by it.
Do not start printer operations from another client during scanning. An idle API response
does not prove mechanical stationarity or replace motion completion/readback checks.

STOP latches cancellation, invokes the existing immediate `motionstop()` in a separate
thread, and closes devices after STOP finishes. Cancellation is also checked atomically
with serial command dispatch so a pending optical move cannot start after STOP. A partial
manifest is retained. There is **no automatic retreat or recovery movement**. On faults
the same stop/close path runs. If closing the app during optical work, wait for the run to
end and close again; the running QThread is not destroyed while hardware is active.

## Camera contract and support matrix

Existing `snap()` callers still receive owned RGB8 preview arrays. Optical acquisition
has a separate `capture_raw()` contract: native owned samples plus format, bit depth,
camera identity, exposure/gain, timestamp, frame counter and processing provenance.

| Backend | Native raw path | Scope |
| --- | --- | --- |
| Windows/Linux IDS peak | Unpacked Mono8/10/12/16 and BayerRG8/10/12, plus IDS-packed BayerRG12g24IDS | A `BayerRG12` recipe prefers unpacked transport when available and otherwise selects `BayerRG12g24IDS` before allocating buffers. IDS peak IPL unpacks to BayerRG12 with no demosaicing or RGB conversion. |
| macOS SCC/Aravis | Mono8/16, BayerRG8, standard BayerRG10p/12p, plus IDS-packed BayerRG12g24IDS | A `BayerRG12` recipe selects `BayerRG12g24IDS` with the SCC version pinned in `requirements-macos.txt`. For cameras with standard PFNC `BayerRG12p`, select that format explicitly. |
| Simulator | Recipe formats, generated samples | Control/analysis validation only; no physical measurement claim. |

IDS lists `BayerRG10g40IDS` and `BayerRG12g24IDS` for the U3-38L1XLS-C Rev.1.2.
[IDS camera specifications](https://en.ids-imaging.com/store/u3-38l1xls-rev-1-2.html)

For this camera, the 8-bit Quick check is an RGB8 conversion from a supported
native transport. Measurement fails if the requested raw format is unavailable.
The frame manifest records the decoded sample format and the actual transport
format separately as `pixel_format` and `native_pixel_format`.

Transport streams restart after each settle interval to discard queued and in-flight
frames, then configured frames are discarded before recording. Host receive timestamps
are monotonic and explicitly **not sensor exposure-start timestamps**. Frame freshness,
full sensor area, binning, linearity, gamma/sharpening, timing, actual pixel format and
exposure stability still require verification on real equipment. Unsupported formats,
incomplete frames, identity changes and exposure/gain mismatches fail the run.

`host_monotonic_ns` is the metadata-creation time in the host monotonic clock domain;
`timestamp` is host UTC. Host clocks can return equal adjacent ticks, particularly in
fast Windows mocks. Equal timestamps are permitted only with ordered unique
`capture_sequence` values; backward times and samples older than the post-settle fence fail.
Accepted native `device_frame_id` values must increase, including discarded samples.
Duplicates, reordered/queued frames and counter resets fail; gaps are recorded rather
than inventing exposures. A counter reset requires a fresh run. The host sequence is
process-local and **not** a device exposure counter.

Exception: a camera backend that declares `RESTART_RESETS_FRAME_IDS` (macOS/Aravis: each
restart frees the old stream with its buffers and the USB3 Vision block ID starts over;
on 2026-12-08 this failed every run at its second position) gets a new
`device_stream_epoch` per restart. IDs must still increase within an epoch, epochs only
go up, the gap across a restart is recorded as unknown (`device_frame_gap` null), and a
frame whose `scc_host_received_monotonic_ns` lies before the restart is refused. Run
validation applies the same rule. Backends without the flag (IDS peak) are unchanged.

Restart/discard completion and the last discarded device ID are saved with every
accepted adapter frame. Restart failure is fatal. Device timestamps/units and their
unsynchronized clock domain are saved where available; the driver does not assert that
they denote exposure start. Host arrival, a new ID or restart alone does not prove
exposure timing. Real motion requires the separate `frame_timing_verified` attestation
from a supervised timing experiment. Preview cancellation waits for the current camera
call (frame timeout 5 s), then the worker closes the camera; STOP/window-close never
close it concurrently with an active read.

### Camera-only evidence capture

On the supervised camera host, explicitly run (this opens a camera but never a printer):

```sh
python -m focusfield camera-check --output camera_evidence --pixel-format BayerRG12
```

This records native TIFFs before/after restart plus sequence checks, dimensions, payload,
depth/CFA, intensity range and format/readback metadata. IDS inventory enumerates available
GenICam formats and reads ROI, binning/decimation, reversal, black level, gamma/sharpening,
gain and auto-exposure controls. Missing controls remain `null`/unknown, never assumed off.
Unpacked IDS samples above 8 bits use the 16-bit view `get_numpy_2D_16()` from
the [IDS peak IPL bindings](https://pypi.org/project/ids-peak-ipl/). The 12-bit
codes (0–4095) are stored unchanged in uint16 TIFFs.
Raw Bayer requires even ROI offsets and no axis reversal; binning/subsampling is rejected.
This is a candidate decoder support matrix, not verification on the U3-38L1XLS-C.
Inspect actual native samples/known targets and document the processing/timing experiments
before setting verification flags. Evidence capture never sets those flags automatically.

All current reports, including raw ones, are marked **provisional / measurement validation
required**. Raw transport and decoder tests are not physical calibration or a reference
instrument comparison. RGB8 is intended for control prototypes; it is not quantitative
raw MTF. Real hardware acquisition and unattended operation have not been validated here.

## Analysis and scientific limits

Analysis verifies input schema, schedule, frame counts, image checksums, increasing timestamps,
camera/format consistency and the reported-Z/WD relationship. Incomplete runs need an
explicit partial-data option. The run's snapshot of the physical chart is used, so reanalysis
does not depend on an original absolute chart pathname remaining available.

All four unique chart markers seed local searches in every image. Each square is detected
again locally; SFR uses original image pixels with no geometric warp or interpolated
rotation. Missing markers, poor localization, severe marker reprojection error, too-small
ROIs, low contrast, clipping, inappropriate slant, poor phase coverage and nonstraight
edges produce explicit validity flags.

The default marker reprojection limit is 3 **original sensor pixels**, independent of
image size. With a lens profile, registration fits the chart in corrected coordinates
and projects the errors and square search positions back into the original frame. If
the first marker detection fails, only the marker detector retries on a rectified image.
The chart must still pass marker and geometry checks. The SFR analysis reads the
original samples and its local straight-edge and slant checks still apply.

### Separate completion and measurement validity

`COMPLETED` describes the operation lifecycle, not optical success. Manifests, analysis
JSON and HTML expose `acquisition_complete`, `analysis_complete`, `qa_passed` (analysis),
`measurement_valid` and explicit rejection reasons. A full acquisition with zero valid
fits remains preserved but fails center/peripheral QA and is never a valid measurement.
Aborted/failed operations always have `measurement_valid=false`.

The versioned recipe snapshots a `[quality]` table. Defaults: contrast >=0.1, normalized
edge span >=0.05, clipped samples <=2%, edge angle 2–25 degrees, straight-edge residual
<=0.8 analysis pixels, marker RMS <=3 sensor pixels, usable field frames >=90%, at least
two valid edges, including both image orientations, at the center and at least four
peripheral regions **in every sweep**.
Each required focus peak must be bracketed. These are data-usability criteria; no
minimum acceptable lens MTF is invented. The center/peripheral squares are selected
from actual chart geometry, including charts with intentionally empty corner positions.

Even when data QA passes, synthetic data, provisional RGB8, missing physical verification
or an unverified independent SFR reference keep `measurement_valid=false`. Quantitative
physical validity requires investigator attestation of raw processing, WD/timing and
same-image reference agreement; this is not ISO certification.

### Independent reference comparison

Use [SFRMAT5](https://www.imaging.org/IST/IST/Standards/Digital_Camera_Resolution_Tools.aspx)
or another recognized tool on the **same linear raw pixels**, ROI and orientation. Export
a JSON containing `tool`, `tool_version`, `settings`, `image_sha256`, `pixel_format`,
`bit_depth`, `roi_sensor_xywh`, `horizontal`, `frequencies_cpp`, `mtf`, and
`fixed_frequency_cpp`. Frequencies must be cycles per **original sensor pixel**, including
Bayer pitch 2. Use the entire curve from zero frequency through an MTF50 crossing.

```sh
python -m focusfield compare-reference raw.tiff external_sfr.json --output comparison.json \
  --mtf50-relative-tolerance 0.08 --fixed-mtf-absolute-tolerance 0.035
```

The investigator must choose comparison tolerances; the example matches analytic
Gaussian software fixtures and is **not** an optics acceptance specification. The tool
verifies the image checksum, native sampling lattice and ROI bounds, compares MTF50
and fixed-frequency MTF without resampling, and saves numeric errors/provenance.
It never automatically attests physical validity. Current automated fixtures cover
Gaussian blur, native Bayer sampling, mild perspective tilt, strong barrel-distortion
rejection, missing corners, clipping and asymmetric field coverage. No real raw image
plus SFRMAT5/Imatest result was supplied, so recognized-tool agreement on actual hardware
remains an explicit validation gap.

MTF edge crops use the original sample intensities normalized to floating point
by the declared full scale (4095 for 12-bit). ESF, LSF and FFT use those values.
The preview and the separate OpenCV marker-detection image use 8-bit copies.
RGB8 uses green-channel samples. BayerRG uses one green sublattice (even rows, odd columns),
with sampling pitch **two original sensor pixels in both axes**. Results are converted
to cycles per original sensor pixel, with green-lattice Nyquist 0.25 cycles/sensor pixel.
The recipe frequency is below that limit. This discards the second green lattice and does
not infer unavailable full-resolution monochrome samples.

The SFR prototype fits derivative-centroid edge positions, projects samples on the edge
normal, bins at 4×, differentiates, applies a Tukey window and central-derivative response
correction. Gaussian-reference fixtures cover two orientations and multiple blur widths;
these tests do not establish ISO certification or validate every lens/target/noise case.

MTF50 and fixed-frequency MTF are saved per edge and frame. Focus fits, scores and maps use
**MTF50**: out of focus the fixed-frequency MTF has bumps that look like peaks. Fits are made after averaging frames at a position, fitting each sweep and edge separately. They
require at least five positions, with two positions on either side of the peak. Boundary,
flat, nonconcave and unstable fits are invalid, as is a peak below an MTF50 of 0.025 or a curve that
changes less than 5% (`focus_fit.py`). The local quadratic's covariance provides
statistical fit uncertainty; calibration uncertainty and inter-sweep repeatability are
separate values, not a complete uncertainty budget. CSV retains sweep direction, so forward
and reverse results can be compared.

Maps separate horizontal/vertical image-edge groups. Best WD, nominal-plane MTF50,
best fitted MTF50 and apparent tilt-plane residual are separate outputs. Nominal-plane
values come only from frames commanded at the requested nominal WD. They are not
interpolated from neighboring distances or replaced with a peak/midpoint value.
Missing nominal-plane acquisition leaves those CSV/map values empty and sets
`nominal_plane_measured=false`, `separate_nominal_plane_required=true` and explicit
measurement QA rejection reasons. The report also requires usable center/peripheral
edges at the nominal plane. A focus-only sweep may finish successfully while the
requested 20 mm measurement objective remains incomplete. Reported actual Z and
absolute WD calibration uncertainty still apply; a 20 mm command does not prove an
exact physical 20.000 mm distance.
The fitted plane is labelled **apparent tilt**; subtracting it does not isolate intrinsic
lens curvature. Optical distortion, flatness, chart quality, camera/bed alignment and
sensor processing remain contributors to measured system performance.

### The result in short

`focusfield/result.py` writes `focus_result` to `analysis.json`, from the average MTF50 over the sensor circle:

| `state` | Meaning |
|---|---|
| `found` | Every sweep peaks within one step of the best sample. Gives `sharpest_wd_mm` (mean of the sweeps' peaks), `good_range_mm` (at least 95% of the best MTF50), `nominal_part_of_best` and `center_wd_mm` |
| `not_reached` | Sharpest at the end of the sweep; `direction` says which way to scan |
| `unclear` / `unavailable` | No distance; `reason` says why |

`next` is the next step in one line. `result.card()` turns it into the text of the Results page, with the rejection
reasons in plain words (`plain_reasons`). The distance is measured, not recommended; its absolute value carries `wd_uncertainty_mm`.

### Choosing one working distance

The report asks which **single** distance is sharpest over the sensor circle, and shows what that
rests on. It is advice only: it never moves the stage, changes the recipe, or replaces the nominal
measurement, the QA or the physical validation. `focusfield/objectives.py` calculates it and writes
`focus_objectives` (schema version 2) to `analysis.json`; the page only draws the stored numbers.

| Objective | Score at one distance |
|---|---|
| ROI average (default) | Mean of the regional MTF50 values |
| Center focus | MTF50 of the chart's center region, scored even when it lies outside the circle (the report says so) |
| ROI uniformity | 10th percentile of the regional values (P10, linear interpolation); P90 − P10 is shown beside it |
| Balanced | 0.5 × mean + 0.5 × P10. The weights are a design choice, not validated |

All scores use MTF50, at each **sampled** distance and per sweep. The
average of the edges' own peaks is a different quantity and is not used.

1. The circle is `settings.camera.roi_centre` / `roi_radius` from the run's `manifest.json`, with the
   convention of `pathprogrammer/roi_stats.py`: fractions of the frame, the radius of its shorter side.
   Later changes to the live settings do not matter. Without a valid saved circle only center focus is scored.
2. An edge counts when its midpoint lies on or inside the circle **and** it is valid in at least half
   of the photos at every compared distance and sweep. So a weak region that drops out at one distance cannot
   improve that distance. A rejected photo costs only itself. Everything left out is counted by reason.
3. Frames are averaged per edge, then top/bottom and left/right. A region needs an edge in both groups;
   groups and regions weigh the same. That is an average over the sampled regions, not over the area.
4. Sweeps are matched by commanded distance, also in reverse. Of a partial run only complete sweeps are
   compared, or else the one sweep with the most complete distances; missing distances are listed.

The evidence for each objective: coverage, a peak in every sweep (the checks of `fit_peak`), more than
one sweep, agreement between sweeps, the best sample within one step of every fitted peak, ties or a
plateau, and the 20–80% edge widths of the same edges. The run's own checks (complete, real photos,
nominal-plane QA, full-field QA, physical validation) are listed separately. When the scores do not support a
peak the report says **No reliable optimum**; a highest sample is then only called exploratory.

**Recommendations are switched off.** `objectives.CRITERIA` holds eight decision limits and all are
`None`: not calibrated. While one is `None`, `recommended_wd_mm` stays `null`. The per-edge limits
(MTF50 0.025, 5% change) and the voting rule of the range proposal are used to *reject*, not to approve.
Data needed before setting them:

- at least three scans whose best focus lies well inside the sweep, two or more sweeps each, with the
  best distance known independently (for example from finer repeated scans or another sharpness measure);
- the same setup scanned again after a fresh start, to learn the normal difference between sweeps and runs;
- a scan of a fully blurred chart, for the noise of the *averaged* score and its apparent maxima;
- scans with part of the chart covered or cropped, for the fewest regions and the spread that still give
  the same answer, separately for P10;
- at least two more scans that were not used for setting the limits, to check them.

### How sharpness moves over the photo

This view shows one MTF50 value per region at its place in the photo (image x right, y down), for
every distance, with playback. `focusfield/field_maps.py` writes `field_distribution` (schema version 1)
to `analysis.json`. It covers the whole chart; the circle is drawn for orientation.

- **Absolute**: MTF50 in cycles per original sensor pixel, one color scale for all distances and sweeps.
- **Normalized**: divided by the field average at that distance, on a scale that is symmetric in ratio.
- **Difference**: minus the same region at the chosen reference distance, zero-centered. A sweep of more than
  41 distances offers evenly spread references plus nominal.

A value is the mean of the horizontal and the vertical edges' mean. A region is *steady* when the same
edges give a value at every distance of the sweep. Only steady regions enter the field average,
the curves and the differences. Others are drawn with a dashed edge, rejected ones are hatched, and nothing
is interpolated between regions. The curves against distance are:

- correlation with the reference distance: Pearson correlation of the regional values (pattern, not level);
- correlation between sweeps at the same distance: whether the pattern repeats at all;
- relative standard deviation: population standard deviation / mean;
- the field average and the place of the sharpest region relative to the middle of the photo.

A sharp ring that grows or shrinks with distance can point to field curvature, a sharpest region that
moves across the photo to tilt, and a side that always stays sharper to asymmetry. These are hints about
lens, chart, bed and alignment together. With strong blur MTF50 comes close to the frequency step of the
edge window (at most ±32 analysis samples, so at least 0.0078 cycles per sensor pixel for Bayer frames); the
report warns when that is the case.

### Alignment and tilt compensation

`focusfield/alignment.py` calculates, for every photo with a lens profile, how the chart lies relative to the
camera. It uses the marker corners and `estimate_chart_pose`, so the result does not depend on sharpness. The report
shows the total tilt, its horizontal and vertical part (positive: right or bottom of the photo farther away), an arrow
to the farther side, each region's distance compared with the chart center, the variation over the sampled field and over the scored
regions, the offset of the chart center from the principal point, and the tilt and reprojection error during the sweeps.
`analysis.json` holds `alignment`, `alignment.csv` one row per photo. **Check chart** names the farther sides before a scan.

The uncertainty is the scatter of the marker fit combined with the largest change when one marker is left out. The small
difference between photos is not used as the uncertainty: a steady error in the corners, the print or the lens profile is
the same in every photo. An error of the profile's principal point is not included, because its size is not recorded;
the report shows what 10 px would do.

There are three analysis modes. Raw is the default, and status, QA and validity always rest on the raw measurements.

1. **Raw measurements.**
2. **Geometric tilt compensation.** A region that lies `d` farther than the chart center is read at distance `W` from the
   photo taken at `W − d`, by linear interpolation between two neighbouring samples of the same edge and sweep. Nothing
   is read outside the sweep or across a missing sample. Distances then refer to the chart center, as if the chart were
   square to the camera. The scores use exactly the edges of the raw scores, at the distances where every one of
   them can be read (at least 5), and are shown beside the raw scores at those same distances. Interpolation also averages
   the noise of two samples a little. Results: `tilt_compensation` in `analysis.json` and `compensated_results.csv`,
   with the source distance, both samples and the weight of every value.
3. **Apparent tilt removal.** Takes the plane of `apparent_plane()` off the best-focus distances and plots what is left
   against the distance from the chart center. It changes best-focus distances only. It needs accepted peaks in the
   center and in the number of corner regions the full-field QA asks for.

Geometric chart tilt and the apparent tilt of the focal surface are different. The second also contains the lens, the
sensor and the mounting. Chart tilt alone gives a focal slope of the opposite sign; the report lists the fitted slope, the part the
chart explains and what is left.

Compensation is off, with the reason shown, when a pose is found in too few photos (the recipe's
`min_valid_frame_fraction`), or when the tilt is less than twice its uncertainty or less than twice its change during the
run. The factor two is provisional. To validate it, scan the same chart straight and with a known tilt (for example a shim of known
thickness under one side), and check that the compensated results agree.

Straightening the chart is better than compensating: compensation costs range at both ends of the sweep and
cannot repair a sweep that does not reach best focus.

## Files and offline review

Opt-in scans include an `optical_distance` record for each frame in
`manifest.json`, with the printer and optical values, comparison status and
pose. `config.json` snapshots the lens model and reference record used.
Analysis writes `working_distance.csv` with per-frame distances and quality
and links it from the HTML report. Offline analysis can calculate missing
optical records for an opted-in scan from its stored frames and calibration.

Each unique folder under `logs/runs/focusfield/` contains:

- Immutable recipe and chart snapshots: `config.json`, `chart_layout.json`.
- Atomically updated `manifest.json`: source SHA/dirty state, typed settings, fixture/WD
  calibration, operator checks, expected frames, run state and per-frame metadata.
- Lossless `images/frame_000001.tiff`, indexed by ID rather than rounded distance.
- Incremental `frames.csv`, including commanded/reported Z, nominal WD, exposure, format,
  bit depth, repetition/direction, timestamp, calibration ID, processing and SHA-256 checksum.
- `chart_detection.csv`, `sfr_results.csv`, `focus_results.csv` and `analysis.json`.
- `analysis.json` also holds `focus_objectives` and `field_distribution`, both with their own schema version.
- `report.html`: one page with its data, style and script inside; it needs no network. Without JavaScript, and on
  paper, the status, tables and PNG plots remain. Runs analyzed earlier get the new report with **Analyze saved run**.
- Best-focus, nominal-plane MTF, best-MTF and apparent-plane-residual PNG maps, through-focus
  curves and a local `report.html` linking to originals and CSV.

The manifest is authoritative if a crash happens between its atomic update and CSV append.
No hardware connection is opened during reanalysis. **Analyze again** (a scan in the runs folder) or **Other folder…** can select a
historical folder; **Open report** opens its local HTML. Failed and aborted runs retain
their originals; reanalysis never rewrites acquired TIFFs.

Before opening devices, storage preflight estimates uncompressed native pixels plus 2%
and 4 KiB TIFF overhead/frame, 64 MiB report allowance and 256 MiB reserve. Default expected
dimensions are 4056×3040, configurable in the recipe; actual capture size is checked again
before motion and space is checked while writing. At 126 full-size 16-bit monochrome
frames, pixels alone occupy 3.107 GB (decimal), before overhead/reports. RGB8 requires
three channels. Insufficient space names the needed/free amount and selected log folder.

## Validation

Original PR CI at `139eab0`: Ubuntu passed; Windows had **210 passed, 6 failed, 31 skipped**
from equal-clock freshness rejection. Both macOS jobs inherited the asynchronous Tk startup
test failure also present on the base branch. That startup test is corrected in a separate
test-only commit by running the Tk event loop until the mocked background gauge starts;
printer/force startup behavior is unchanged. Current results and CI links are recorded in
[the implementation review](focusfield-review.md). New tests cover recipe/bounds/clearance, absolute motion and no homing,
command cancellation, printer-state conflicts, STOP/disconnect/partial runs, lossless frames,
chart generation and SVG markers, Gaussian SFR, green-lattice units, peak/plane fitting,
known simulated focus recovery, reports, cross-process ownership, UI integration, mocked IDS
raw capture and SCC simulated native formats. Run:

```sh
QT_QPA_PLATFORM=offscreen python -m pytest
```

Existing macOS-only tests need macOS and `requirements-macos.txt`; the optional new SCC
decoder tests run on any platform when that package is installed. No printer, physical
camera, stage metrology or reference optical instrument was available for this implementation.
The optional migration of remaining Tk manual controls is left for separate work; preserving
that workflow avoids changing existing force/calibration behavior as part of this feature.
