"""Automated camera measurements using the repeatability gantry and Focus-Field optics."""

import csv
import json
import re
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
import tifffile

import dock
from device_session import DeviceLease
from focusfield.acquisition import CameraAdapter, Capture, FrameGuard, capture_metadata
from focusfield.data import atomic_json, storage_preflight
from focusfield.exposure import LightTarget, adjust, describe
from focusfield.lens import LensCalibration
from machine_settings import project_path
from prusalink import PrusaLinkError, safe_name
from .optical_targets import (CROSS, CROSS_LENGTH, HEIGHT, MARKER_PITCH, MARKER_SIZES, PAPER_MAX_SIZE, detect_target,
                              export_paper, export_plate, marker_centres, optical_xy, paper_bounds,
                              target_layout, target_pose)
from .repeatability import HOME, MOVE, PrinterMotion, Step, sensor_refusal

PLATE_FORMAT = "prusa-optical-repeatability-plate/1"
SESSION_FORMAT = "prusa-optical-repeatability/1"
BACKLASH_PHASE = "Backlash"
PILOT_CYCLES = 5
MIN_POSE_FRAMES = 5
POSITION_TOLERANCE_MM = 0.05        # reported (M114) against commanded; M114 has two decimals
STOP_CONFIRM_S = 30                 # after STOP: how long to wait for the printer to name our print
PREVIEW_WIDTH = 400
CAMERA_STALL_WAITS_S = (0.5, 3.0, 10.0)     # before each attempt to restart a camera that stopped sending frames
PAPER_OFFSET_SLACK_MM = 5.0         # a saved sheet still fits when the camera offset turns out this much different
LOCATE_STEP_MM = 8.0                # head moves at M that show how a paper sheet is turned on the bed, at most
LOCATE_MIN_STEP_MM = 2.0            # shorter ones do not show the angle well enough
LOCATE_TOLERANCE = 0.15             # their length on the photos against the commanded length
CENTRED_SLACK_MM = 10.0             # how far from the middle of the bed a centred sheet may be taped
CROSS_MARGIN_MM = 10.0              # corner cross centre to the edge of a centred sheet
HOUSING_MARGIN_MM = 2.0             # sensor housing above the targets while measuring in C and D
OWN_MOTION_WAIT_S = 15              # PrusaLink says BUSY for some seconds after our own USB moves
KEEP_STILL = ("The motors stay on for 30 minutes: do not move the head or the bed, and do not home from the printer's "
              "screen. ")
MOUNTED_CHECK = ("The bed goes down, then the printer homes Y towards the door and X with the assembly on the "
                 "head. Check that the assembly and its cables are clear of the front, the frame and the "
                 "empty holder, and that the head is right of the holder. Keep STOP within reach.")


class PrintUnconfirmed(InterruptedError):
    """STOP was pressed, but the printer did not confirm that the target print ended."""


def make_layout(settings, offsets, medium):
    area = settings.work_area.usable
    layout = dict(format=PLATE_FORMAT, medium=medium, nominal_marker_pitch_mm=MARKER_PITCH)
    if medium == "paper":
        area = paper_bounds(area)
        layout["paper_bounds_mm"] = area
    else:
        layout["height_mm"] = HEIGHT
    layout["targets"] = target_layout(area, offsets, settings.printer.travel)
    return layout


def _with_slack(offsets):
    slack = (-PAPER_OFFSET_SLACK_MM, PAPER_OFFSET_SLACK_MM)
    return tuple((x + dx, y + dy) for x, y in offsets for dx in slack for dy in slack)


def save_paper_targets(path, settings, offsets, *, centred=False):
    if centred:
        layout = centred_paper_layout(settings, offsets)
    else:
        layout = make_layout(settings, _with_slack(offsets), "paper")
    export_paper(layout["targets"], layout["paper_bounds_mm"], path, centred=centred)
    manifest = path.with_name(path.stem + "_layout.json")
    atomic_json(manifest, layout)
    return manifest


def centred_paper_layout(settings, offsets):
    """A sheet with the centre cross in the middle of the bed. The head can reach every cross with the
    camera at any of `offsets`, also when the sheet is taped up to CENTRED_SLACK_MM off."""
    centre = tuple(size / 2 for size in settings.printer.bed_size)
    half = []
    for axis, (low, high) in enumerate(settings.printer.travel):
        reach = min(min(centre[axis] + offset[axis] - (low + 4), high - 4 - (centre[axis] + offset[axis]))
                    for offset in offsets) - CENTRED_SLACK_MM
        half.append(int(min(reach, PAPER_MAX_SIZE[axis] / 2 - CROSS_MARGIN_MM,
                            centre[axis] - CROSS_MARGIN_MM)))
    if min(half) < 2 * MARKER_PITCH:
        raise ValueError("The camera reaches too little around the middle of the bed. Check the camera offset.")
    (x, y), (dx, dy) = centre, half
    return dict(format=PLATE_FORMAT, medium="paper", placement="centred", nominal_marker_pitch_mm=MARKER_PITCH,
                paper_bounds_mm=tuple((c - h - CROSS_MARGIN_MM, c + h + CROSS_MARGIN_MM) for c, h in zip(centre, half)),
                targets=dict(P=(x - dx, y - dy), Q=(x + dx, y + dy), M=centre, R=(x - dx, y + dy), S=(x + dx, y - dy)))


def fixture_z(fixture, distance):
    """Bed Z that puts the target `distance` mm from the lens (measured Focus-Field reference)."""
    return fixture.reference_z_mm + distance - fixture.reference_wd_mm


def fixture_distance(fixture, z):
    return fixture.reference_wd_mm + z - fixture.reference_z_mm


def setup_defaults(settings, nominal_wd_mm):
    """Camera XY values that follow from what is already measured, as {name: value}; what is not
    known is left out. The offsets are the tactile sensor's: an estimate for another camera mount."""
    values = {}
    sensor, fixture = settings.sensor, settings.focusfield
    if sensor.measured:
        values["first_offset"] = values["assembled_offset"] = (round(-sensor.offset_x, 2), round(-sensor.offset_y, 2))
    if fixture.enabled and fixture.measured:
        low, high = fixture.safe_z_min_mm, fixture.safe_z_max_mm
        values["first_z"] = round(min(max(fixture_z(fixture, nominal_wd_mm), low), high), 2)
        values["clearance_z"] = high
    if fixture.lens_calibration_record:
        path = project_path(fixture.lens_calibration_record)
        if path.is_file():
            values["lens"] = str(path)
    return values


@dataclass(frozen=True)
class CameraRecipe:
    exposure_us: float
    gain: float
    pixel_format: str = "RGB8"
    discard_frames: int = 2


@dataclass(frozen=True)
class Mount:
    offset: tuple[float, float]     # commanded machine XY minus nominal bed XY
    measure_z: float


@dataclass(frozen=True)
class OpticalPlan:
    simulate: bool
    mode: str                      # pilot, baseline, homing (phase B on its own), protocol, backlash
    first: Mount
    assembled: Mount
    clearance_z: float
    speed_mm_s: float
    settle_s: float
    cycles: int
    remounts: int
    remount_cycles: int
    frames: int
    working_distance_mm: float
    pitch: tuple[float, float]
    exposure_us: float
    gain: float
    lens: str = ""
    existing_plate: str = ""
    filament: str = ""
    trial_speeds: tuple[float, ...] = ()
    target_medium: str = "3d"
    approach_mm: float = 10.0
    auto_light: bool = False       # set exposure (and LED ring) at M before the first measurement
    start_centred: bool = False    # the operator put the camera above M: that position gives the first offset
    profile: str = ""              # name of the sensor profile, for the log

    @property
    def mounts(self):
        """The camera mounts this mode uses: only A–D has a second one."""
        return (self.first, self.assembled) if self.mode == "protocol" else (self.first,)

    def series(self):
        """Arrivals (or backlash pairs) planned for each phase, per target (or axis)."""
        if self.mode == "pilot":
            return {"Pilot": PILOT_CYCLES}
        if self.mode == "backlash":
            return {BACKLASH_PHASE: self.cycles}
        if self.mode == "homing":
            return {"B": self.cycles}
        if self.mode == "baseline":
            return {f"S{i}": self.cycles for i in range(1, len(self.trial_speeds) + 1)} or {"A": self.cycles}
        return {**dict.fromkeys("ABC", self.cycles),
                **{f"D{i}": self.remount_cycles for i in range(1, self.remounts + 1)}}

    @property
    def locates_sheet(self):
        """A taped sheet is never exactly square to the bed: its rotation is measured first. Also after
        centring by hand, which is a few mm off."""
        return (self.target_medium == "paper" or self.start_centred) and not self.simulate

    def frame_count(self):
        """Photos of the whole run: sheet rotation, centre poses, P/Q references and every arrival."""
        return (3 * self.frames if self.locates_sheet else 0) + self._measuring_frames()

    def _measuring_frames(self):
        pose = max(MIN_POSE_FRAMES, self.frames)
        arrivals = sum(self.series().values())
        if self.mode == "backlash":
            return pose + 4 * self.frames * arrivals            # two axes, two directions
        poses = 2 + self.remounts if self.mode == "protocol" else 1
        references = 2 if self.mode == "protocol" else 1        # A and C
        return poses * pose + 2 * self.frames * (references + arrivals)

    def frame_bytes(self):
        if self.simulate:
            width, height = _simulated_lens().image_size_px
            return width * height
        width, height = LensCalibration.load(self.lens).image_size_px
        return width * height * 3                               # RGB8

    def check_storage(self, folder):
        """Room for every photo of the run in `folder`, or OSError."""
        return storage_preflight(folder, self.frame_count(), self.frame_bytes())

    def _check_mounted(self, settings, positions):
        """C and D drive with the sensor assembly below the head: every stop behind the holder's
        line-up row (so no path between them passes the holder), and the housing above the targets."""
        row = settings.dock.lineup_y
        for name in ("P", "Q", "M"):
            y = positions[name][1] + self.assembled.offset[1]
            if y < row:
                raise ValueError(f"With the sensor assembly mounted, target {name} puts the head at Y {y:g}, in "
                                 f"front of Y {row:g} where it can hit the sensor holder. Check the C/D offset.")
        sensor = settings.sensor
        lowest = HEIGHT + HOUSING_MARGIN_MM - sensor.offset_z - sensor.polymer_protrusion
        if self.assembled.measure_z < lowest:
            raise ValueError(f"C/D measurement Z must be at least {lowest:.1f} mm to keep the sensor housing "
                             f"{HOUSING_MARGIN_MM:g} mm above the targets ([sensor] offset_z).")

    def validate(self, settings):
        heights = [mount.measure_z for mount in self.mounts]
        values = (*(value for mount in self.mounts for value in mount.offset), *heights, self.clearance_z, self.speed_mm_s, self.settle_s,
                  self.working_distance_mm, *self.pitch, self.exposure_us, self.gain, *self.trial_speeds,
                  self.approach_mm)
        if not np.isfinite(values).all():
            raise ValueError("Optical setup values must be finite")
        if not 0 < min(heights) <= max(heights) <= self.clearance_z <= settings.printer.z_max:
            raise ValueError("Measurement Z must be positive and no higher than clearance Z")
        if (self.mode not in {"pilot", "baseline", "homing", "protocol", "backlash"} or self.cycles < 2
                or self.remounts < 1 or self.remount_cycles < 2 or self.frames < 1
                or not 0.1 <= self.speed_mm_s <= 200 or self.settle_s < 0
                or len(self.trial_speeds) > 8 or any(not 0.1 <= speed <= 200 for speed in self.trial_speeds)
                or min(self.pitch) <= 0 or self.exposure_us <= 0 or self.gain < 0
                or self.working_distance_mm <= 0):
            raise ValueError("Check cycle counts, speed, settling, camera settings and measured dimensions")
        if not self.simulate:
            if self.start_centred and not self.existing_plate:
                raise ValueError("Starting above the centre cross needs targets that are already on the bed: save "
                                 "paper targets or choose their layout JSON")
            if self.target_medium == "paper" and not self.existing_plate:
                raise ValueError("Save paper targets or browse to their layout JSON before starting")
            if not self.lens:
                raise ValueError("Select a Focus-Field lens.json under Run settings")
            if self.target_medium == "3d" and not self.existing_plate and not self.filament:
                raise ValueError("Enter the loaded white filament preset")
            LensCalibration.load(self.lens)
        layout = self.layout(settings)
        if not self.simulate and self.mode == "protocol":
            self._check_mounted(settings, layout["targets"])
        return layout

    def positions(self, settings):
        return self.layout(settings)["targets"]

    def layout(self, settings):
        if self.target_medium not in {"3d", "paper"}:
            raise ValueError("Choose a target type for Camera XY")
        # A centred start measures the first offset at the printer and checks the layout again then.
        offsets = tuple(mount.offset for mount in (self.mounts[1:] if self.start_centred else self.mounts))
        if not self.existing_plate:
            document = make_layout(settings, offsets, self.target_medium)
        else:
            document = json.loads(Path(self.existing_plate).read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("format") != PLATE_FORMAT:
            raise ValueError("Select a target manifest generated by Camera XY")
        if document.get("medium", "3d") != self.target_medium:
            raise ValueError("The target layout JSON does not match the selected target type")
        area = settings.work_area.usable
        if document.get("placement") == "centred":          # on paper, nothing is printed there
            area = tuple((0, size) for size in settings.printer.bed_size)
        if self.target_medium == "paper":
            try:
                bounds = tuple(tuple(float(value) for value in pair) for pair in document["paper_bounds_mm"])
                valid = len(bounds) == 2 and all(low <= start < end <= high and end - start <= limit
                                                for (start, end), (low, high), limit
                                                in zip(bounds, area, PAPER_MAX_SIZE))
            except (KeyError, TypeError, ValueError):
                valid = False
            if not valid:
                raise ValueError("Paper layout trim bounds must fit the configured bed area and A4")
            area = bounds
        targets = document.get("targets")
        if not isinstance(targets, dict) or set(targets) != {"P", "Q", "M", "R", "S"}:
            raise ValueError("Select a target manifest generated by Camera XY")
        positions = {name: tuple(float(value) for value in xy) for name, xy in targets.items()}
        for name, xy in positions.items():
            if len(xy) != 2 or not np.isfinite(xy).all():
                raise ValueError("Invalid position in target manifest")
            margin = (MARKER_PITCH + max(MARKER_SIZES)) / 2 if name == "M" else 4
            for axis, (low, high) in enumerate(area):
                inset = margin if self.target_medium == "paper" else 0
                if not low + inset <= xy[axis] <= high - inset:
                    raise ValueError("Target manifest falls outside the usable target area")
                lo, hi = settings.printer.travel[axis]
                if ((self.mode != "backlash" or name == "M")
                        and not all(lo + 4 <= xy[axis] + offset[axis] <= hi - 4 for offset in offsets)):
                    raise ValueError(f"The camera cannot reach target {name} with this camera offset: it is outside "
                                     "the common camera travel. "
                                     + ("Save and print a new target sheet." if self.target_medium == "paper"
                                        else "Make a new target plate, or check the offset."))
        if len(set(positions.values())) != len(positions):
            raise ValueError("Target manifest must use five distinct positions")
        if self.mode == "backlash":
            if not 0.1 <= self.approach_mm <= 100:
                raise ValueError("Backlash approach distance must be between 0.1 and 100 mm")
            for coord, offset, (lo, hi) in zip(positions["M"], self.first.offset, settings.printer.travel):
                if not self.start_centred and not lo + 4 + self.approach_mm <= coord + offset <= hi - 4 - self.approach_mm:
                    raise ValueError("Backlash approach exceeds camera travel. Reduce the approach distance.")
        return dict(document, targets=positions)


def _slice_targets(plate, settings, filament, cancel):
    from slicing import config
    from slicing.pipeline import prepare_filament
    from slicing.slicer import find_slicer, read_profile, slice_plate
    from slicing.startgcode import write_start_ini

    profile = read_profile(config.SLICER_PROFILE)
    filament_ini = prepare_filament(filament, profile, plate.parent)
    start_ini, _ = write_start_ini(profile, plate.parent, settings.printing)
    # White skirts and brims would be visible on the bed and change the target outlines.
    overrides = [option for option in config.SLICER_OVERRIDES
                 if not option.startswith(("--brim-width=", "--skirts=", "--min-skirt-length="))]
    overrides.extend(("--brim-width=0", "--skirts=0", "--min-skirt-length=0"))
    gcode, log = slice_plate(plate, find_slicer(), config.SLICER_PROFILE, filament_ini, start_ini,
                             overrides=overrides, cancel=cancel)
    (plate.parent / "slicer.log").write_text(log, encoding="utf-8")
    return gcode


def _print_plate(path, name, settings, filament, link, cancel, status):
    """Slice the plate in `path`, print it and wait until it is done. Returns its name on the printer."""
    status("Slicing target plate")
    gcode = _slice_targets(path, settings, filament, cancel)
    if cancel.is_set():
        raise InterruptedError("Stopped by operator")
    import gantry_controls
    gantry_controls.release_kept_link("a target print")
    with DeviceLease("printer"):
        return print_targets(link, gcode, name + gcode.suffix, cancel, status)


def print_target_plate(settings, offsets, filament, link, folder, cancel, status):
    """Print a target plate on its own, before the camera goes on the head. Returns its layout file."""
    refusal = dock.homing_refusal()             # a print homes: before anything is sliced or moved
    if refusal:
        raise RuntimeError(refusal)
    name = datetime.now(timezone.utc).strftime("targets_%Y%m%dT%H%M%S_") + uuid4().hex[:8]
    layout = make_layout(settings, _with_slack(offsets), "3d")
    folder = Path(folder) / name
    folder.mkdir(parents=True)
    status("Generating target plate")
    plate = folder / "targets.3mf"
    export_plate(layout["targets"], plate)
    _print_plate(plate, name, settings, filament, link, cancel, status)
    manifest = folder / "targets.json"          # only for a plate that was really finished
    atomic_json(manifest, layout)
    return manifest


def print_targets(link, gcode, name, cancel, status, *, timeout_s=5400, poll_s=2):
    """Start and follow this exact job before allowing USB motion."""
    if cancel.is_set():
        raise InterruptedError("Stopped before printing")
    remote = Path(link.upload(gcode, safe_name(name), overwrite=False)).name
    job_id = None
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if cancel.is_set():
            _stop_print(link, remote, job_id, status, poll_s)
        state = link.status()
        if cancel.is_set():
            continue
        # Buddy drops the job ID (and with it the file) in FINISHED and while it is BUSY. After this
        # job was seen, an answer without any identity can only be about this job: a replacement
        # reports its own ID.
        anonymous = job_id is not None and state.job_id is None and state.file is None
        if _is_job(state, remote, job_id) or anonymous:
            job_id = state.job_id if state.job_id is not None else job_id
            status(f"Target print · {state.state}" +
                   (f" · {state.progress:g}%" if state.progress is not None else ""))
            if state.state == "FINISHED":
                return remote
            if state.state in {"ERROR", "STOPPED", "IDLE", "READY"}:
                raise RuntimeError(f"Target print ended in state {state.state}")
        elif job_id is not None or (state.active and state.file is not None):
            raise RuntimeError("PrusaLink is no longer reporting this session's target print")
        cancel.wait(poll_s)
    raise RuntimeError("Target print completion could not be verified. Check the printer.")


def _is_job(state, remote, job_id):
    return state.file == remote or (job_id is not None and state.job_id == job_id and state.file is None)


def _stop_print(link, remote, job_id, status, poll_s):
    """After STOP: end our own print and wait until the printer confirms it. The upload starts the
    print by itself, so the job may only appear later. Never touches another job. Always raises."""
    status("Stopping the target print · waiting for the printer to confirm…")
    deadline = time.monotonic() + STOP_CONFIRM_S
    sent = False
    reason = "the printer did not confirm it"
    while time.monotonic() < deadline:
        try:
            state = link.status()
            ours = _is_job(state, remote, job_id)
            if ours and state.job_id is not None:
                job_id = state.job_id
            if ours and state.active and job_id is not None and not sent:
                link.stop(job_id)
                sent = True
            elif ((ours or (job_id is not None and state.job_id is None))
                  and not state.active and state.state != "UNKNOWN"):
                raise InterruptedError(f"Target print ended ({state.state}).")
            elif not ours and state.job_id is not None and state.active:
                reason = f"the printer is running another job ({state.file or state.job_id}), which was left alone"
                break
        except PrusaLinkError as error:
            reason = str(error)
        time.sleep(poll_s)
    raise PrintUnconfirmed(f"The target print {remote} may still be running or about to start: {reason}. "
                           "Check the printer before restarting.")


def light_text(gray):
    """Brightness of a photo in words, for the operator at the setup check."""
    clipped = float(np.mean(gray == 255) * 100)
    return f"brightest {np.percentile(gray, 99.5):.0f}/255, {clipped:.1f} % overexposed"


def quality_text(quality):
    counts = f"{quality['valid']}/{quality['expected']} readings valid"
    if quality["status"] == "complete":
        return counts
    missing = "; ".join(f"{name} {count}" for name, count in quality["missing"].items())
    start = "NO USABLE MEASUREMENTS" if quality["status"] == "none" else "READINGS MISSING"
    return f"{start}: {counts} (incomplete: {missing})"


class SessionFiles:
    def __init__(self, folder, plan, targets):
        self.planned_frames = plan.frame_count()
        name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid4().hex[:8]
        self.path = Path(folder) / name
        (self.path / "images").mkdir(parents=True)
        self.manifest = dict(format=SESSION_FORMAT, plan=asdict(plan), targets=targets, state="starting",
                             measurement_validated=False, phases={})
        self.save()
        self.frame_number = 0

    def save(self, **changes):
        self.manifest.update(changes)
        atomic_json(self.path / "session.json", self.manifest)

    def append(self, filename, row):
        path = self.path / filename
        with path.open("a", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(row))
            if stream.tell() == 0:
                writer.writeheader()
            writer.writerow(row)

    def frame(self, capture, context, *, detection="", cross=None):
        self.frame_number += 1
        relative = Path("images") / f"{self.frame_number:05d}.tiff"
        # The first photo has the real size: check the whole run again, then every photo on its own.
        storage_preflight(self.path, self.planned_frames if self.frame_number == 1 else 1, capture.pixels.nbytes)
        target = self.path / relative
        temp = target.with_suffix(".tmp")
        tifffile.imwrite(temp, capture.pixels, photometric="rgb" if capture.pixels.ndim == 3 else "minisblack")
        temp.replace(target)
        self.append("frames.csv", dict(**context, image=relative.as_posix(),
                                      timestamp=capture.metadata["timestamp"],
                                      camera_metadata=json.dumps(capture.metadata),
                                      detection=detection, cross_u_px="" if cross is None else cross[0],
                                      cross_v_px="" if cross is None else cross[1]))


def lost_height(z, plan):
    """Why the reported Z cannot be real while the camera hangs above the targets, or None. After a
    restart the printer reports Z 0, and this run never homes Z."""
    if z > plan.first.measure_z - plan.working_distance_mm:
        return None
    return (f"The printer reports the bed at Z {z:.2f}, where the lens would touch the targets. It probably restarted "
            "or was not homed.")


def _travel_acceleration(cancel):
    import gantry_controls

    # Buddy/Marlin reports either a G-code M204 line or a human-readable Travel field.
    for cmd in ("M204", "M503"):
        try:
            response = gantry_controls.send_gcode(cmd, timeout=5, cancel=cancel)
        except gantry_controls.PrinterError as exc:
            if "unknown command" not in str(exc).lower():
                raise
            continue
        for line in response.splitlines():
            match = re.search(r"(?:(?:\bM204\b|\bacceleration:).*?\bT\s*|\btravel\s*[:=]?\s*)"
                              r"(\d+(?:\.\d+)?)",
                              line, re.IGNORECASE)
            if match:
                return float(match[1])
    return None


def _rotation_change(reference, pose):
    before, _ = cv2.Rodrigues(np.asarray(reference.rotation_vector_rad))
    after, _ = cv2.Rodrigues(np.asarray(pose.rotation_vector_rad))
    change, _ = cv2.Rodrigues(before.T @ after)
    return (np.degrees(change.ravel()) * (1, -1, -1)).tolist()


class OpticalRun:
    def __init__(self, plan, settings, folder, cancel, status, checkpoint, *, link=None, preview=None,
                 ring=None):
        self.ring = ring                    # LED ring for the automatic exposure (focusfield.exposure.adjust)
        self.exposure_us = plan.exposure_us
        self.turn = np.eye(2)               # sheet axes -> printer X/Y axes (paper: measured by _locate_sheet)
        self.preview = preview or (lambda gray: None)
        self.attempted = self.missed = 0
        self.reported = None
        self.light = ""
        self.plan, self.settings = plan, settings
        self.cancel, self.status, self.checkpoint, self.link = cancel, status, checkpoint, link
        self.layout = plan.layout(settings)
        self.positions = self.layout["targets"]
        self.files = SessionFiles(folder, plan, self.positions)
        self.motion = None
        self.mounted = False                # the sensor assembly is on the head (phases C and D)
        self.parked_z = None                # where the last connection of this run left the bed
        self.last_acceleration = None
        self.speed = plan.speed_mm_s
        self.pitch = plan.pitch
        self.lens = (_simulated_lens() if plan.simulate else LensCalibration.load(plan.lens))
        self.rng = np.random.default_rng(42)
        self.references = {}
        self.results = {}

    def _check(self):
        if self.cancel.is_set():
            raise InterruptedError("Stopped by operator")

    def interrupt(self):
        self.cancel.set()
        motion = self.motion
        if motion is not None:
            motion.interrupt()

    def _plate(self):
        paper = self.plan.target_medium == "paper"
        new_plate = not paper and not self.plan.existing_plate
        atomic_json(self.files.path / "targets.json", self.layout)
        if not self.plan.simulate:
            refusal = dock.homing_refusal()         # before anything is sliced, printed or moved
            if refusal:
                raise RuntimeError(refusal)
        if new_plate:
            path = self.files.path / "targets.3mf"
            self.status("Generating target plate")
            export_plate(self.positions, path)
        if self.plan.simulate:
            return
        if self.link is None:
            raise ValueError("Configure PrusaLink before running on the printer")
        if new_plate:
            remote = _print_plate(path, self.files.path.name, self.settings, self.plan.filament, self.link,
                                  self.cancel, self.status)
            self.files.save(print_file=remote)
        target_setup = ("The camera is above the centre cross: leave it there and do not push the head. The targets "
                        "lie still on the bed. " if self.plan.start_centred else "Tape the trimmed sheet flat, align it with the bed axes at the marked coordinates, "
                        "and frame the centre cross and all four squares. Measure work distance to the paper. "
                        if paper else "Verify the target plate and measure work distance to the top of a cross. ")
        pitch = self.checkpoint(target_setup + ("" if self.plan.start_centred else "Mount the camera rigidly on the head. ")
                                + "Verify stable bed temperature, "
                                "referenced Z and clearance for X/Y moves and homing. "
                                "Enter the measured distance between the centres of the small squares around the "
                                "centre cross.",
                                request_pitch=True)
        if pitch is None or not np.isfinite(pitch).all() or min(pitch) <= 0:
            raise ValueError("Measured M square pitch is required before camera motion")
        self.pitch = pitch
        self.files.save(measured_marker_pitch_mm=pitch)

    def _mounted_checkpoint(self, text):
        """Hands on the head: where the assembly is stays unknown (homing refused, also after a stop
        or crash here) until the operator confirms it is on."""
        if not self.plan.simulate:
            dock.set_state(dock.UNKNOWN, "Camera XY was waiting for the sensor assembly on the head")
        self.checkpoint(text)
        if not self.plan.simulate:
            dock.set_state(dock.ON_HEAD, "sensor assembly confirmed on the head for Camera XY phases C and D")
        self.mounted = True

    def _idle_printer(self):
        import gantry_controls

        deadline = time.monotonic() + OWN_MOTION_WAIT_S
        while True:
            printer = self.link.status()
            if printer.can_start:
                return printer
            # only after our own moves (also jogging over the link that stays open), and only BUSY: a
            # print or a question on the printer stops the run
            own_moves = self.parked_z is not None or gantry_controls.link_kept_open()
            if not own_moves or printer.state != "BUSY" or time.monotonic() > deadline:
                raise RuntimeError("Printer must be idle before USB motion")
            self.cancel.wait(0.5)
            self._check()

    @contextmanager
    def _hardware(self):
        self._check()
        if self.plan.simulate:
            yield
            return
        refusal = sensor_refusal(self.mounted)      # it may have changed during the print or setup
        if refusal:
            raise RuntimeError(refusal)
        printer = self._idle_printer()
        plan = self.plan
        self.camera = CameraAdapter(CameraRecipe(self.exposure_us, plan.gain))
        self.camera.cancel = self.cancel
        self.camera.stall_waits_s, self.camera.on_stall = CAMERA_STALL_WAITS_S, self._camera_stalled
        self.guard = FrameGuard()
        self.motion = PrinterMotion(self.cancel, xy_speed_mm_s=self.speed, dock=self.settings.dock,
                                    mounted=self.mounted, hold=self.plan.mode == "protocol")
        complete = False
        try:
            self.motion.open()
            self._check()
            # Z is never homed here, so a Z lost in a printer restart must not go unnoticed.
            if self.parked_z is not None and self.motion.position()[2] < self.parked_z - POSITION_TOLERANCE_MM:
                raise RuntimeError("The bed is higher than this run left it, or the printer restarted and lost Z. "
                                   "Remove the sensor assembly, home all axes and start again.")
            if self.parked_z is None:
                problem = lost_height(self.motion.position()[2], plan)
                if problem:
                    raise ValueError(f"The run cannot start from here. {problem} Take the camera off, home all axes "
                                     "and start again.")
            acceleration = _travel_acceleration(self.cancel)
            if (self.last_acceleration is not None and acceleration is not None
                    and acceleration != self.last_acceleration):
                raise RuntimeError("Firmware travel acceleration changed during the session")
            self.last_acceleration = acceleration if acceleration is not None else self.last_acceleration
            self.files.manifest.setdefault("hardware_connections", []).append(dict(
                timestamp=datetime.now(timezone.utc).isoformat(),
                travel_acceleration_mm_s2=acceleration, bed_temperature_c=printer.temp_bed,
                nozzle_temperature_c=printer.temp_nozzle))
            self.files.save(travel_acceleration_mm_s2=self.last_acceleration)
            self.camera.open()
            yield
            self._park()
            complete = True
        finally:
            try:
                self.camera.close()
            finally:
                try:
                    self.motion.close(abort=not complete)
                finally:
                    self.motion = None

    def _camera_stalled(self, attempt, error):
        self.files.manifest.setdefault("camera_stalls", []).append(dict(
            timestamp=datetime.now(timezone.utc).isoformat(), attempt=attempt, photos_so_far=self.files.frame_number,
            error=str(error)))
        self.files.save()
        self.status(f"The camera stopped sending photos. Restarting it ({attempt}/{len(CAMERA_STALL_WAITS_S)}); "
                    "the head stays where it is")

    def _park(self):
        """The next homing starts right of the sensor holder. In A–D the bed also goes down, so the
        assembly fits below the head."""
        self.motion.park()
        if self.plan.mode == "protocol":
            low = max(self.plan.clearance_z, self.settings.dock.pickup[2])
            x, y, _ = self.motion.position()
            self.motion.execute(Step(MOVE, (x, y, low)), (x, y, low), low)
            self.parked_z = low

    def _take_centre(self):
        """The head stands where the operator centred the camera on M: everything is measured from
        there, so neither the camera offset nor the exact place of the sheet has to be known."""
        if self.motion is None:
            head = tuple(sum(limits) / 2 for limits in self.settings.printer.travel)
        else:
            head = self.motion.position()[:2]
        offset = tuple(round(at - bed, 3) for at, bed in zip(head, self.positions["M"]))
        plan = replace(self.plan, first=replace(self.plan.first, offset=offset))
        try:
            replace(plan, start_centred=False).layout(self.settings)
        except ValueError as error:
            raise ValueError(f"The run cannot start from here. The printer reports the head at X{head[0]:.1f} "
                             f"Y{head[1]:.1f}. If that is not where it stands, the printer restarted or was not homed: "
                             "home it without the camera. Otherwise tape a sheet closer to the middle of the bed. "
                             f"({error})") from None
        self.plan = plan
        self.files.save(plan=asdict(plan), centred_start=dict(head_xy_mm=head, offset_mm=offset))
        if self.motion is not None:
            # The reported position is real (confirmed at Start), and the head may stand in front of
            # the sensor holder: the first homing must drive right of it first too.
            self.motion.homed = True

    def _locate_sheet(self, phase, pose):
        """Measure how the sheet is turned relative to the printer's X and Y, and where M really is.

        The photos give the head's position in the sheet's own axes, however the camera is turned on
        the head. Two known moves, one per axis, give the angle between those axes and the printer's."""
        mount, centre = self.plan.first, self.positions["M"]
        steps, seen = [(0.0, 0.0)], []
        while len(seen) < 3:
            step = steps[len(seen)]
            crosses = self._capture(phase, mount, "M", 0, 0, "locate",
                                    at=tuple(value + delta for value, delta in zip(centre, step)))
            if not crosses:
                raise ValueError(f"The centre cross was not detected while measuring the sheet's rotation ({self.light})")
            seen.append(np.mean([optical_xy(cross, pose, self.lens) for cross, _ in crosses], axis=0))
            if len(seen) == 1:              # as far as the whole cross stays in view, whichever way it goes
                short_side = min(self.lens.image_size_px) / 2 / self.lens.camera_matrix[0][0]
                room = (pose.camera_center_perpendicular_distance_mm * short_side - CROSS_LENGTH / 2 - 1
                        - float(np.linalg.norm(seen[0])))
                length = round(min(LOCATE_STEP_MM, room), 2)
                if length < LOCATE_MIN_STEP_MM:
                    raise ValueError("The centre cross is too close to the edge of the image to measure how the sheet "
                                     "is turned. Centre the camera better, or lower the bed for photos.")
                steps += [(length, 0.0), (0.0, length)]
        moved, commanded = np.array(seen[1:]) - seen[0], np.array(steps[1:])
        # Best rotation from sheet to printer axes over both moves.
        angle = np.arctan2(np.sum(moved[:, 0] * commanded[:, 1] - moved[:, 1] * commanded[:, 0]),
                           np.sum(moved * commanded))
        turn = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
        error = float(np.linalg.norm(moved @ turn.T - commanded, axis=1).max())
        if error > LOCATE_TOLERANCE * length:
            raise ValueError(f"The centre cross does not move in the photos as the head does ({error:.1f} mm off in a "
                             f"{length:g} mm move). Check the distance between the small squares, the lens "
                             "calibration and that the sheet and camera are fixed.")
        # The camera looks at seen[0] from the cross: aim it at the cross itself from now on.
        offset = tuple(round(value, 3) for value in (np.array(mount.offset) - turn @ seen[0]).tolist())
        positions = {name: tuple((np.array(centre) + turn @ (np.array(xy) - centre)).tolist())
                     for name, xy in self.positions.items()}
        degrees = float(np.degrees(angle))
        plan = replace(self.plan, first=replace(mount, offset=offset))
        self._check_reach(plan, positions, degrees)
        self.plan, self.positions, self.turn = plan, positions, turn
        self.files.save(plan=asdict(plan), sheet=dict(rotation_deg=degrees, offset_mm=offset, move_error_mm=error,
                                                      targets=positions))
        self.status(f"{phase} · The sheet is turned {degrees:+.2f}°: corrected")

    def _check_reach(self, plan, positions, degrees):
        """Every stop of the run on the turned sheet, before driving to any of them."""
        if plan.mode == "backlash":
            x, y = positions["M"]
            d = plan.approach_mm
            stops = {"the approach to M": ((x - d, y), (x + d, y), (x, y - d), (x, y + d))}
        else:
            stops = {f"target {name}": (positions[name],) for name in ("P", "Q", "M")}
        for name, points in stops.items():
            for point in points:
                if not all(low <= value + shift <= high for mount in plan.mounts
                           for value, shift, (low, high) in zip(point, mount.offset, self.settings.printer.travel)):
                    raise ValueError(f"The sheet is turned {degrees:+.1f}°, so the camera cannot reach {name}. Tape it "
                                     "straighter and closer to the middle of the bed.")
        if plan.mode == "protocol":
            plan._check_mounted(self.settings, positions)

    def _xy(self, cross, pose):
        """Head position relative to the target, in mm along the printer's X and Y."""
        return self.turn @ optical_xy(cross, pose, self.lens)

    def _go(self, mount, target, *, clearance=False):
        return self._move_to(mount, self.positions[target], clearance=clearance)

    def _move_to(self, mount, bed_xy, *, clearance=False):
        self._check()
        x, y = (value + offset for value, offset in zip(bed_xy, mount.offset))
        if not all(lo <= value <= hi for value, (lo, hi) in zip((x, y), self.settings.printer.travel)):
            raise ValueError(f"Target position {bed_xy} is out of printer travel")
        z = self.plan.clearance_z if clearance else mount.measure_z
        xyz = x, y, z
        if self.motion is not None:
            self.motion.execute(Step(MOVE, xyz), xyz, self.plan.clearance_z)
            self.reported = self.motion.position()
            if max(abs(a - b) for a, b in zip(self.reported, xyz)) > POSITION_TOLERANCE_MM:
                raise RuntimeError("The printer reports X{:.2f} Y{:.2f} Z{:.2f}".format(*self.reported)
                                   + " instead of X{:.2f} Y{:.2f} Z{:.2f}".format(*xyz))
        return xyz

    def _home(self, phase, target):
        self._check()
        self.status(f"{phase} · Home X/Y {'with the bed down' if self.mounted else 'at clearance'} · {target}")
        if self.motion is not None:
            self.motion.execute(Step(HOME), None, self.plan.clearance_z)
        self.files.append("motion.csv", dict(phase=phase, action="home_xy", target=target,
                                             clearance_z_mm=max(self.plan.clearance_z, self.settings.dock.pickup[2])
                                             if self.mounted else self.plan.clearance_z))

    def _capture(self, phase, mount, target, cycle, remount, purpose, *, frame_count=None, direction="",
                 at=None):
        self.status(f"{phase} · {target} · {direction or purpose}" + (f" · cycle {cycle}" if cycle else "")
                    + (f"\n{self.missed} of {self.attempted} readings so far had no usable target detection. "
                       "Check framing, focus and light." if self.missed else ""))
        x, y, z = self._go(mount, target) if at is None else self._move_to(mount, at)
        if not self.plan.simulate and self.cancel.wait(self.plan.settle_s):
            self._check()
        after = time.monotonic_ns()
        if not self.plan.simulate:
            self.camera.fresh()
        observations = []
        context = dict(phase=phase, remount=remount, cycle=cycle, target=target, purpose=purpose,
                       machine_x_mm=x, machine_y_mm=y, machine_z_mm=z)
        context.update(zip(("reported_x_mm", "reported_y_mm", "reported_z_mm"), self.reported or ("", "", "")))
        if phase == BACKLASH_PHASE:
            context["direction"] = direction
        paper = self.plan.target_medium == "paper"
        for number in range(self.plan.frames if frame_count is None else frame_count):
            self._check()
            if self.plan.simulate:
                capture = _simulate_frame(self.lens, self.rng, phase, remount, target,
                                          self.plan.working_distance_mm, self.plan.pitch, dark=paper,
                                          direction=direction)
            else:
                capture = self.camera.capture()
                self.guard.check(capture, after)
            self.lens.validate_capture(capture)
            gray = capture.pixels
            if gray.ndim == 3:
                gray = cv2.cvtColor(gray, cv2.COLOR_RGB2GRAY)
            if number == 0:
                self.light = light_text(gray)
                height = round(gray.shape[0] * PREVIEW_WIDTH / gray.shape[1])
                self.preview(cv2.resize(gray, (PREVIEW_WIDTH, height), interpolation=cv2.INTER_AREA))
            try:
                cross, markers = detect_target(gray, self.lens, markers=target == "M" and not direction, dark=paper)
            except ValueError as error:
                self.files.frame(capture, context, detection=str(error))
            else:
                self.files.frame(capture, context, detection="ok", cross=cross)
                observations.append((cross, markers))
        return observations

    def _set_light(self, phase, mount):
        """Set the exposure at M once per camera mount, then leave it alone: every compared photo has
        the same light. A result outside the band is recorded and the run goes on: detection decides."""
        if self.plan.simulate or not self.plan.auto_light:
            return
        self.status(f"{phase} · Setting the exposure at the centre target")
        self._go(mount, "M")
        if self.cancel.wait(self.plan.settle_s):
            self._check()
        result = adjust(self.camera, LightTarget.from_settings(self.settings.lighting), self.ring,
                        check_abort=self._check)
        self.exposure_us = result["exposure_us"]
        self.files.manifest.setdefault("light", []).append(dict(phase=phase, **result))
        self.files.save()
        self.status(f"{phase} · {describe(result)}")

    def _pose(self, phase, mount, remount):
        images = self._capture(phase, mount, "M", 0, remount, "pose", frame_count=max(MIN_POSE_FRAMES, self.plan.frames))
        if not images:
            return None, [], None, "No usable centre-cross detections"
        try:
            corners = [markers for _, markers in images if markers is not None]
            if len(corners) < 3:
                raise ValueError("Need at least three frames with all four reference squares")
            pose = target_pose(np.mean(corners, axis=0), self.pitch, self.lens)
            frame_poses = []
            for markers in corners:
                try:
                    frame_poses.append(target_pose(markers, self.pitch, self.lens))
                except ValueError:
                    continue
            xy = np.array([self._xy(cross, pose) * 1000 for cross, _ in images])
            return pose, frame_poses, summarize(xy - xy.mean(axis=0), max(MIN_POSE_FRAMES, self.plan.frames)), ""
        except ValueError as error:
            return None, [], None, str(error)

    def _sample(self, phase, mount, target, cycle, remount, pose, purpose, *, pose_source="phase", direction=""):
        obs = self._capture(phase, mount, target, cycle, remount, purpose, direction=direction)
        result = None
        if len(obs) >= (self.plan.frames + 1) // 2:
            result = np.mean([self._xy(cross, pose) for cross, _ in obs], axis=0)
        group = "CD" if phase in ("C", "D") else "AB"
        if purpose == "reference" and result is not None:
            self.references[group, target] = result
        reference = self.references.get((group, target))
        delta = (result - reference) * 1000 if result is not None and reference is not None else None
        self.files.append("measurements.csv", dict(
            phase=phase, remount=remount, cycle=cycle, target=target, purpose=purpose,
            direction=direction or ({"P": "Q→P", "Q": "P→Q"}[target] if cycle else ""),
            speed_mm_s=self.speed, travel_acceleration_mm_s2=self.last_acceleration,
            settle_s=self.plan.settle_s, valid_frames=len(obs), pose_source=pose_source,
            xy_x_mm="" if result is None else result[0], xy_y_mm="" if result is None else result[1],
            dx_um="" if delta is None else delta[0], dy_um="" if delta is None else delta[1]))
        if result is None or (delta is None and phase != BACKLASH_PHASE):
            self.status(f"{phase} · {target} · {purpose}: target detection did not yield a valid reading")
        if purpose == "arrival":
            self.attempted += 1
            self.missed += result is None
        if phase == BACKLASH_PHASE:
            return None if result is None else result * 1000
        return delta

    def _series(self, phase, mount, pose, cycles, *, home, remount=0, references=False, pose_source="phase"):
        if references:
            for target in ("P", "Q"):
                if self._sample(phase, mount, target, 0, remount, pose, "reference") is None:
                    raise ValueError(f"{target} reference was not detected ({self.light}); "
                                     "verify framing before the test")
        self._go(mount, "P", clearance=True)
        results = {"P": [], "Q": []}
        key = f"D{remount}" if remount else phase
        try:
            for cycle in range(1, cycles + 1):
                for departure, arrival in (("P", "Q"), ("Q", "P")):
                    self._go(mount, departure, clearance=True)
                    if home:
                        self._home(phase, departure)
                        self._go(mount, departure, clearance=True)
                    value = self._sample(phase, mount, arrival, cycle, remount, pose, "arrival",
                                         pose_source=pose_source)
                    if value is not None:
                        results[arrival].append(value)
            self._go(mount, "P", clearance=True)
        finally:                            # a stopped series keeps what it measured
            self.results[key] = results
            self.files.manifest["phases"][key] = {
                name: summarize(values, cycles) for name, values in results.items()
            }
            self.files.manifest.setdefault("phase_speed_mm_s", {})[key] = self.speed
            self.files.save()

    def _measure_remounts(self, reference, reference_noise):
        plan = self.plan
        for remount in range(1, plan.remounts + 1):
            self._mounted_checkpoint(
                f"D · remount {remount}/{plan.remounts}. Remove and reinstall only the camera. Keep the sensor "
                "assembly on the head and the plate, bracket, lens focus and entered XYZ unchanged. "
                + KEEP_STILL + MOUNTED_CHECK)
            with self._hardware():
                self._home("D", "before centre pose")
                pose, _, stationary, error = self._pose("D", plan.assembled, remount)
                record = dict(remount=remount, valid=pose is not None, reason=error,
                              baseline_angle_noise_deg=reference_noise, stationary_xy=stationary)
                if pose is not None:
                    shift = np.subtract(pose.axis_intersection_chart_xy_mm,
                                        reference.axis_intersection_chart_xy_mm) * (1000, -1000)
                    shift = self.turn @ shift
                    angles = _rotation_change(reference, pose)
                    angles[:2] = (self.turn @ angles[:2]).tolist()
                    record.update(rotation_delta_deg=angles, axis_shift_um=shift.tolist(),
                                  angle_exceeds_baseline_noise=(None if reference_noise is None else
                                                                float(np.linalg.norm(angles)) > reference_noise),
                                  optical_distance_delta_mm=(pose.camera_center_perpendicular_distance_mm
                                                             - reference.camera_center_perpendicular_distance_mm),
                                  pose=asdict(pose))
                self.files.manifest.setdefault("remounts", []).append(record)
                self.files.save()
                self._series("D", plan.assembled, pose or reference, plan.remount_cycles,
                             home=True, remount=remount, pose_source="D" if pose else "C fallback")

    def _backlash(self, pose):
        plan = self.plan
        centre = self.positions["M"]
        pairs = {"X": [], "Y": []}
        try:
            self._backlash_cycles(pose, centre, pairs)
            self._go(plan.first, "M", clearance=True)
        finally:                            # a stopped run keeps its pairs
            self.files.save(backlash=self._backlash_results(pairs))

    def _backlash_cycles(self, pose, centre, pairs):
        plan = self.plan
        for cycle in range(1, plan.cycles + 1):
            for axis, name in enumerate(pairs):
                readings = {}
                # Alternate which side is measured first to limit bias from gradual drift.
                for sign in ((1, -1) if cycle % 2 else (-1, 1)):
                    departure = list(centre)
                    departure[axis] -= sign * plan.approach_mm
                    self._move_to(plan.first, departure, clearance=True)
                    direction = name + ("+" if sign == 1 else "-")
                    reading = self._sample(BACKLASH_PHASE, plan.first, "M", cycle, 0, pose, "arrival",
                                           direction=direction)
                    if reading is not None:
                        readings[sign] = reading[axis]
                if len(readings) == 2:
                    pairs[name].append(float(readings[1] - readings[-1]))

    def _backlash_results(self, pairs):
        results = {}
        for axis, differences in pairs.items():
            stats = dict(valid_pairs=len(differences), expected_pairs=self.plan.cycles)
            if len(differences) >= 2:
                signed = float(np.mean(differences))
                stats.update(backlash_um=abs(signed), signed_difference_um=signed,
                             pair_sd_um=float(np.std(differences, ddof=1)))
            results[axis] = stats
        return results

    def _quality(self):
        """How much of the planned data is usable, separate from whether the sequence finished."""
        counts = {}
        for key, expected in self.plan.series().items():
            if key == BACKLASH_PHASE:
                measured = self.files.manifest.get("backlash", {})
                counts.update({f"{axis} pairs": (measured.get(axis, {}).get("valid_pairs", 0), expected)
                               for axis in ("X", "Y")})
            else:
                measured = self.files.manifest["phases"].get(key, {})
                counts.update({f"{key} {target}": (measured.get(target, {}).get("valid", 0), expected)
                               for target in ("P", "Q")})
        valid, expected = (sum(values) for values in zip(*counts.values()))
        return dict(status="none" if not valid else "complete" if valid == expected else "partial",
                    valid=valid, expected=expected,
                    missing={name: f"{n}/{total}" for name, (n, total) in counts.items() if n < total})

    def run(self):
        plan = self.plan
        try:
            self.files.save(state="running", lens_intrinsics=asdict(self.lens))
            self._plate()
            with self._hardware():
                if plan.start_centred:
                    self._take_centre()
                    plan = self.plan
                phase = {"pilot": "Pilot", "backlash": BACKLASH_PHASE, "homing": "B"}.get(plan.mode, "A")
                self._home(phase, "before first cycle")
                self._set_light(phase, plan.first)
                pose, frames, stationary, error = self._pose(phase, plan.first, 0)
                if pose is None:
                    raise ValueError(f"Centre target pose failed: {error} ({self.light})")
                self.files.save(first_pose=asdict(pose), stationary_frames=[asdict(p) for p in frames],
                                first_stationary_xy=stationary)
                if plan.locates_sheet:
                    self._locate_sheet(phase, pose)
                    plan = self.plan
                if plan.mode == "backlash":
                    self._backlash(pose)
                elif plan.mode == "baseline" and plan.trial_speeds:
                    self._speed_trial(pose)
                else:
                    self._series(phase, plan.first, pose, plan.series()[phase],
                                 home=plan.mode == "homing", references=True)
                if plan.mode == "protocol":
                    self._series("B", plan.first, pose, plan.cycles, home=True)
            if plan.mode == "protocol":
                self._mounted_checkpoint(
                    "C · Take the sensor assembly from its holder and mount it on the head without polymer. Fix "
                    "the camera in the housing on the bracket. Keep the target plate in place and confirm the "
                    "entered camera offset, work distance and clearance. " + KEEP_STILL + MOUNTED_CHECK)
                with self._hardware():
                    self._home("C", "before centre pose")
                    self._set_light("C", plan.assembled)
                    pose, frames, stationary, error = self._pose("C", plan.assembled, 0)
                    if pose is None:
                        raise ValueError(f"C reference pose failed: {error}")
                    noise = (float(np.sqrt(np.mean([np.linalg.norm(_rotation_change(pose, frame)) ** 2
                                                   for frame in frames]))) if len(frames) > 1 else None)
                    self.files.save(c_reference_pose=asdict(pose), c_stationary_angle_rms_deg=noise,
                                    c_stationary_xy=stationary)
                    self._series("C", plan.assembled, pose, plan.cycles, home=True, references=True)
                self._measure_remounts(pose, noise)
            self._check()
            self.files.save(state="complete")
        except Exception as error:
            self.files.save(state="stopped" if self.cancel.is_set() else "failed", error=str(error))
            raise
        finally:
            self.files.save(measurement_quality=self._quality())
            if "backlash" in self.files.manifest:
                write_backlash_report(self.files)
            elif self.results:
                write_report(self.files, self.results)
        return self.files.path

    def _speed_trial(self, pose):
        mount = self.plan.first
        for target in ("P", "Q"):
            if self._sample("A", mount, target, 0, 0, pose, "reference") is None:
                raise ValueError(f"{target} reference was not detected before speed trials ({self.light})")
        for index, speed in enumerate(self.plan.trial_speeds, 1):
            self.speed = speed
            if self.motion is not None:
                self.motion.xy_speed_mm_s = speed
            self._series(f"S{index}", mount, pose, self.plan.cycles, home=False)


def summarize(values, expected):
    values = np.asarray(values)
    result = dict(valid=len(values), expected=expected)
    if len(values):
        result.update(mean_um=values.mean(axis=0).tolist(),
                      max_radial_um=float(np.linalg.norm(values, axis=1).max()))
    if len(values) > 1:
        deviation = values.std(axis=0, ddof=1)
        result.update(sd_um=deviation.tolist(), sd_xy_um=float(np.linalg.norm(deviation)))
    return result


def setup_notes(files):
    """Report lines about the setup that limits the numbers."""
    pitch = files.manifest.get("measured_marker_pitch_mm")
    notes = []
    if files.manifest.get("error"):
        notes.append(f"Why it ended: {files.manifest['error']}")
    stalls = files.manifest.get("camera_stalls", [])
    if stalls:
        notes.append(f"The camera stopped sending photos: {len(stalls)} restart attempt(s), see camera_stalls in "
                     "session.json. Check the USB cable and hub.")
    if pitch is not None and tuple(pitch) == (MARKER_PITCH, MARKER_PITCH):
        notes.append(f"Square distance: {MARKER_PITCH:g}, {MARKER_PITCH:g} mm, the design value. If it was not measured on "
                     "the printed target, the scale of every result has the print's scale error.")
    if "sheet" in files.manifest:
        notes.append(f"The target sheet or plate was turned {files.manifest['sheet']['rotation_deg']:+.2f}° on the bed. The targets were "
                     "followed there and all results are along the printer's X and Y.")
    notes.extend(f"Light in {light['phase']}: {describe(light)}" for light in files.manifest.get("light", []))
    return [line for note in notes for line in (note, "")]


def write_backlash_report(files):
    plan = files.manifest["plan"]
    text = ["# Camera XY backlash at M", "", f"Session: {files.manifest['state']}",
            f"Measurement quality: {quality_text(files.manifest['measurement_quality'])}", ""]
    if plan["simulate"]:
        text.extend(("Simulation with generated images and synthetic reversal offsets.", ""))
    text.extend(setup_notes(files))
    for axis, stats in files.manifest["backlash"].items():
        count = f"{stats['valid_pairs']}/{stats['expected_pairs']} valid pairs"
        if "backlash_um" in stats:
            text.append(f"{axis} backlash: {stats['backlash_um']:.1f} µm ({count})")
        else:
            text.append(f"{axis} backlash: unavailable ({count}; at least two required)")
    text.extend(("", f"Approach: {plan['approach_mm']:g} mm at {plan['speed_mm_s']:g} mm/s"
                 f" · Settle: {plan['settle_s']:g} s", "",
                 "Backlash is the magnitude of the signed mean of the paired differences (+ approach minus − approach).",
                 "On CoreXY these are bed-axis results for the coupled motion system.", "",
                 "Axis | Signed mean (µm) | Pair SD (µm)", "--- | --- | ---"))
    for axis, stats in files.manifest["backlash"].items():
        if "backlash_um" in stats:
            text.append(f"{axis} | {stats['signed_difference_um']:+.1f} | {stats['pair_sd_um']:.1f}")
    text.extend(("", "See measurements.csv for the per-arrival X and Y readings in mm."))
    (files.path / "report.md").write_text("\n".join(text) + "\n", encoding="utf-8")


def write_report(files, results):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    acceleration = files.manifest.get("travel_acceleration_mm_s2")
    acceleration_text = "unavailable" if acceleration is None else f"{acceleration:g} mm/s²"
    text = ["# Camera XY repeatability", "", f"Session: {files.manifest['state']}",
            f"Measurement quality: {quality_text(files.manifest['measurement_quality'])}",
            f"Requested reference XY speed: {files.manifest['plan']['speed_mm_s']:g} mm/s",
            f"Travel acceleration readback: {acceleration_text}",
            f"Settling: {files.manifest['plan']['settle_s']:g} s", ""]
    if files.manifest["plan"]["simulate"]:
        text.extend(("Simulation with generated images.", ""))
    text.extend(setup_notes(files))
    for label, key in (("A stationary", "first_stationary_xy"), ("C stationary", "c_stationary_xy")):
        stationary = files.manifest.get(key, {})
        if "sd_xy_um" in stationary:
            text.extend((f"{label} XY SD at M: {stationary['sd_xy_um']:.1f} µm", ""))
    text.extend(("Phase | Requested speed (mm/s) | Target | Valid | Mean X/Y (µm) | XY SD (µm)",
                 "--- | --- | --- | --- | --- | ---"))
    figure = Figure(figsize=(9, 7), layout="constrained")
    FigureCanvasAgg(figure)
    plots = figure.subplots(2, 2)
    for phase, data in results.items():
        speed = files.manifest["phase_speed_mm_s"][phase]
        for column, target in enumerate(("P", "Q")):
            stats = files.manifest["phases"][phase][target]
            mean = "/".join(f"{v:.1f}" for v in stats.get("mean_um", [])) or "missing"
            sd = f"{stats['sd_xy_um']:.1f}" if "sd_xy_um" in stats else "missing"
            text.append(f"{phase} | {speed:g} | {target} | {stats['valid']}/{stats['expected']} | {mean} | {sd}")
            if data[target]:
                points = np.array(data[target])
                plots[0, column].scatter(*points.T, s=9, label=phase)
                arrivals = [row for row in _arrival_rows(files, phase, target) if row["dx_um"]]
                plots[1, column].plot([int(row["cycle"]) for row in arrivals],
                                     np.linalg.norm(points, axis=1), marker=".", label=phase)
    for column, target in enumerate(("P", "Q")):
        plots[0, column].set(title=target, xlabel="ΔX (µm)", ylabel="ΔY (µm)", aspect="equal")
        plots[1, column].set(xlabel="Cycle", ylabel="Radial error (µm)")
        for plot in plots[:, column]:
            if plot.get_legend_handles_labels()[0]:
                plot.legend(fontsize="small")
    for record in files.manifest.get("remounts", []):
        if record["valid"]:
            text.extend(("", f"D{record['remount']} rotation change (°): {record['rotation_delta_deg']}",
                         f"D{record['remount']} optical-axis shift at M (µm): {record['axis_shift_um']}",
                         f"Above C stationary angle noise: {record['angle_exceeds_baseline_noise']}"))
        else:
            text.extend(("", f"D{record['remount']} pose unavailable: {record['reason']}. "
                         "XY estimates use the C pose and are provisional."))
    phases = files.manifest["phases"]
    comparisons = {}
    for other, baseline in ((name, "C" if name.startswith("D") else "A")
                            for name in phases if name == "B" or name.startswith("D")):
        if baseline not in phases:          # B measured on its own
            continue
        for target in ("P", "Q"):
            first, second = phases[baseline][target], phases[other][target]
            if "mean_um" in first and "mean_um" in second:
                delta = np.subtract(second["mean_um"], first["mean_um"]).tolist()
                key = f"{other} minus {baseline} at {target}"
                comparisons[key] = dict(mean_shift_um=delta)
                text.extend(("", f"{key} · mean X/Y shift: {delta[0]:.1f} / {delta[1]:.1f} µm"))
                if "sd_xy_um" in first and "sd_xy_um" in second:
                    sd = second["sd_xy_um"] - first["sd_xy_um"]
                    comparisons[key]["xy_sd_change_um"] = sd
                    text.append(f"XY SD change: {sd:+.1f} µm")
    files.save(comparisons=comparisons)
    text.extend(("", "See measurements.csv for all arrivals and frames.csv for images and detection status."))
    (files.path / "report.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    figure.savefig(files.path / "results.png", dpi=130)


def _arrival_rows(files, phase, target):
    name = phase[0] if phase.startswith("D") else phase
    remount = phase[1:] if phase.startswith("D") else "0"
    with (files.path / "measurements.csv").open(encoding="utf-8", newline="") as stream:
        return [row for row in csv.DictReader(stream)
                if (row["phase"], row["remount"], row["target"], row["purpose"])
                == (name, remount, target, "arrival")]


def _simulated_lens():
    return LensCalibration("repeatability-simulator", (640, 480),
                           ((470, 0, 320), (0, 470, 240), (0, 0, 1)), (0, 0, 0, 0))


def _simulate_frame(lens, rng, phase, remount, target, working_distance, pitch, *, dark=False, direction=""):
    width, height = lens.image_size_px
    pixels = np.full((height, width), 28, dtype=np.uint8)
    # A stable tilt for each mount and a small synthetic shift/error after remount.
    rot = np.array([0.055 + remount * 0.008, -0.04 + remount * 0.004, 0.03])
    scatter = 0.015 if phase == "B" else 0.008
    translation = np.r_[rng.normal(0, scatter, 2) + (remount * 0.04, 0.0), working_distance]
    if target == "M":
        translation[:2] *= 0.25
    translation[:2] += {"X+": (0.020, 0), "X-": (-0.020, 0),
                        "Y+": (0, 0.030), "Y-": (0, -0.030)}.get(direction, (0, 0))

    def draw(points):
        world = np.column_stack((points, np.zeros(len(points))))
        loc, _ = cv2.projectPoints(world, rot, translation, np.asarray(lens.camera_matrix), None)
        cv2.fillPoly(pixels, [np.rint(loc[:, 0] * 16).astype(np.int32)], 220, cv2.LINE_AA, shift=4)

    draw(CROSS)
    if target == "M":
        for centre, size in zip(marker_centres(pitch), MARKER_SIZES):
            draw(centre + np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * size / 2)
    if dark:
        pixels = cv2.bitwise_not(pixels)
    return Capture(pixels, capture_metadata("Mono8", lens.camera_serial, 1000, 1))
