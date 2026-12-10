"""Automated camera measurements using the repeatability gantry and Focus-Field optics."""

import csv
import json
import re
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import cv2
import numpy as np
import tifffile

from focusfield.acquisition import CameraAdapter, Capture, FrameGuard, capture_metadata
from focusfield.data import atomic_json, storage_preflight
from focusfield.lens import LensCalibration
from prusalink import safe_name
from .optical_targets import (CROSS, HEIGHT, MARKER_PITCH, MARKER_SIZES, PAPER_MAX_SIZE, detect_target,
                              export_paper, export_plate, marker_centres, optical_xy, paper_bounds,
                              target_layout, target_pose)
from .repeatability import HOME, MOVE, PrinterMotion, Step

PLATE_FORMAT = "prusa-optical-repeatability-plate/1"
SESSION_FORMAT = "prusa-optical-repeatability/1"
BACKLASH_PHASE = "Backlash"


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


def save_paper_targets(path, settings, offsets):
    layout = make_layout(settings, offsets, "paper")
    export_paper(layout["targets"], layout["paper_bounds_mm"], path)
    manifest = path.with_name(path.stem + "_layout.json")
    atomic_json(manifest, layout)
    return manifest


@dataclass(frozen=True)
class Mount:
    offset: tuple[float, float]     # commanded machine XY minus nominal bed XY
    measure_z: float


@dataclass(frozen=True)
class OpticalPlan:
    simulate: bool
    mode: str                      # pilot, baseline, protocol, backlash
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

    def validate(self, settings):
        values = (*self.first.offset, *self.assembled.offset, self.first.measure_z,
                  self.assembled.measure_z, self.clearance_z, self.speed_mm_s, self.settle_s,
                  self.working_distance_mm, *self.pitch, self.exposure_us, self.gain, *self.trial_speeds,
                  self.approach_mm)
        if not np.isfinite(values).all():
            raise ValueError("Optical setup values must be finite")
        if not (0 < min(self.first.measure_z, self.assembled.measure_z)
                <= max(self.first.measure_z, self.assembled.measure_z)
                <= self.clearance_z <= settings.printer.z_max):
            raise ValueError("Both measurement Z values must be positive and no higher than clearance Z")
        if (self.mode not in {"pilot", "baseline", "protocol", "backlash"} or self.cycles < 2
                or self.remounts < 1 or self.remount_cycles < 2 or self.frames < 1
                or not 0.1 <= self.speed_mm_s <= 200 or self.settle_s < 0
                or len(self.trial_speeds) > 8 or any(not 0.1 <= speed <= 200 for speed in self.trial_speeds)
                or min(self.pitch) <= 0 or self.exposure_us <= 0 or self.gain < 0
                or self.working_distance_mm <= 0):
            raise ValueError("Check cycle counts, speed, settling, camera settings and measured dimensions")
        if not self.simulate:
            if self.target_medium == "paper" and not self.existing_plate:
                raise ValueError("Save paper targets or browse to their layout JSON before starting")
            if not self.lens:
                raise ValueError("Select a Focus-Field lens profile")
            if self.target_medium == "3d" and not self.existing_plate and not self.filament:
                raise ValueError("Enter the loaded white filament preset")
            LensCalibration.load(self.lens)
        return self.layout(settings)

    def positions(self, settings):
        return self.layout(settings)["targets"]

    def layout(self, settings):
        if self.target_medium not in {"3d", "paper"}:
            raise ValueError("Choose a target type for Camera XY")
        offsets = (self.first.offset,) if self.mode == "backlash" else (self.first.offset, self.assembled.offset)
        if not self.existing_plate:
            document = make_layout(settings, offsets, self.target_medium)
        else:
            document = json.loads(Path(self.existing_plate).read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("format") != PLATE_FORMAT:
            raise ValueError("Select a target manifest generated by Camera XY")
        if document.get("medium", "3d") != self.target_medium:
            raise ValueError("The target layout JSON does not match the selected target type")
        area = settings.work_area.usable
        if self.target_medium == "paper":
            try:
                bounds = tuple(tuple(float(value) for value in pair) for pair in document["paper_bounds_mm"])
                valid = len(bounds) == 2 and all(low <= start < end <= high and end - start <= limit
                                                for (start, end), (low, high), limit
                                                in zip(bounds, area, PAPER_MAX_SIZE))
            except (KeyError, TypeError, ValueError):
                valid = False
            if not valid:
                raise ValueError("Paper layout trim bounds must fit the configured usable bed area and A4")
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
                    raise ValueError("Target manifest falls outside the common camera travel")
        if len(set(positions.values())) != len(positions):
            raise ValueError("Target manifest must use five distinct positions")
        if self.mode == "backlash":
            if not 0.1 <= self.approach_mm <= 100:
                raise ValueError("Backlash approach distance must be between 0.1 and 100 mm")
            for coord, offset, (lo, hi) in zip(positions["M"], self.first.offset, settings.printer.travel):
                if not lo + 4 + self.approach_mm <= coord + offset <= hi - 4 - self.approach_mm:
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


def print_targets(link, gcode, name, cancel, status, *, timeout_s=5400, poll_s=2):
    """Start and follow this exact job before allowing USB motion."""
    if cancel.is_set():
        raise InterruptedError("Stopped before printing")
    remote = Path(link.upload(gcode, safe_name(name), overwrite=False)).name
    job_id = None
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = link.status()
        matching = (state.file == remote or
                    (job_id is not None and state.job_id == job_id
                     and (state.file is None or state.file == remote)))
        if cancel.is_set():
            if matching and state.active and state.job_id is not None:
                link.stop(state.job_id)
            raise InterruptedError("Print monitoring stopped. Check the printer before restarting.")
        if matching:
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


class SessionFiles:
    def __init__(self, folder, plan, targets):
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
        storage_preflight(self.path, 1, capture.pixels.nbytes)
        target = self.path / relative
        temp = target.with_suffix(".tmp")
        tifffile.imwrite(temp, capture.pixels, photometric="rgb" if capture.pixels.ndim == 3 else "minisblack")
        temp.replace(target)
        self.append("frames.csv", dict(**context, image=relative.as_posix(),
                                      timestamp=capture.metadata["timestamp"],
                                      camera_metadata=json.dumps(capture.metadata),
                                      detection=detection, cross_u_px="" if cross is None else cross[0],
                                      cross_v_px="" if cross is None else cross[1]))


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
    def __init__(self, plan, settings, folder, cancel, status, checkpoint, *, link=None):
        self.plan, self.settings = plan, settings
        self.cancel, self.status, self.checkpoint, self.link = cancel, status, checkpoint, link
        self.layout = plan.layout(settings)
        self.positions = self.layout["targets"]
        self.files = SessionFiles(folder, plan, self.positions)
        self.motion = None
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
        if new_plate:
            path = self.files.path / "targets.3mf"
            self.status("Generating target plate")
            export_plate(self.positions, path)
        if self.plan.simulate:
            return
        if self.link is None:
            raise ValueError("Configure PrusaLink before running on the printer")
        if new_plate:
            self.status("Slicing target plate")
            gcode = _slice_targets(path, self.settings, self.plan.filament, self.cancel)
            self._check()
            name = self.files.path.name + gcode.suffix
            remote = print_targets(self.link, gcode, name, self.cancel, self.status)
            self.files.save(print_file=remote)
        target_setup = ("Tape the trimmed sheet flat, align it with the bed axes at the marked coordinates, "
                        "and frame the centre cross and all four squares. Measure work distance to the paper. "
                        if paper else "Verify the target plate and measure work distance to the top of a cross. ")
        pitch = self.checkpoint(target_setup + "Mount the camera rigidly on the head. Verify stable bed temperature, "
                                "referenced Z and clearance for X/Y moves and homing. "
                                "Enter the measured centre-to-centre pitch of the squares at M.",
                                request_pitch=True)
        if pitch is None or not np.isfinite(pitch).all() or min(pitch) <= 0:
            raise ValueError("Measured M square pitch is required before camera motion")
        self.pitch = pitch
        self.files.save(measured_marker_pitch_mm=pitch)

    @contextmanager
    def _hardware(self):
        self._check()
        if self.plan.simulate:
            yield
            return
        printer = self.link.status()
        if not printer.can_start:
            raise RuntimeError("Printer must be idle before USB motion")
        plan = self.plan
        recipe = SimpleNamespace(pixel_format="RGB8", exposure_us=plan.exposure_us,
                                 gain=plan.gain, discard_frames=2)
        self.camera = CameraAdapter(recipe)
        self.camera.cancel = self.cancel
        self.guard = FrameGuard()
        self.motion = PrinterMotion(self.cancel, xy_speed_mm_s=self.speed)
        complete = False
        try:
            self.motion.open()
            self._check()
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
            complete = True
        finally:
            try:
                self.camera.close()
            finally:
                try:
                    self.motion.close(abort=not complete)
                finally:
                    self.motion = None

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
        return xyz

    def _home(self, phase, target):
        self._check()
        self.status(f"{phase} · Home X/Y at clearance · {target}")
        if self.motion is not None:
            self.motion.execute(Step(HOME), None, self.plan.clearance_z)
        self.files.append("motion.csv", dict(phase=phase, action="home_xy", target=target,
                                             clearance_z_mm=self.plan.clearance_z))

    def _capture(self, phase, mount, target, cycle, remount, purpose, *, frame_count=None, direction=""):
        self.status(f"{phase} · {target} · {direction or purpose}" + (f" · cycle {cycle}" if cycle else ""))
        x, y, z = self._go(mount, target)
        if not self.plan.simulate and self.cancel.wait(self.plan.settle_s):
            self._check()
        after = time.monotonic_ns()
        if not self.plan.simulate:
            self.camera.fresh()
        observations = []
        context = dict(phase=phase, remount=remount, cycle=cycle, target=target, purpose=purpose,
                       machine_x_mm=x, machine_y_mm=y, machine_z_mm=z)
        if phase == BACKLASH_PHASE:
            context["direction"] = direction
        paper = self.plan.target_medium == "paper"
        for _ in range(self.plan.frames if frame_count is None else frame_count):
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
            try:
                cross, markers = detect_target(gray, self.lens, markers=target == "M" and not direction, dark=paper)
            except ValueError as error:
                self.files.frame(capture, context, detection=str(error))
            else:
                self.files.frame(capture, context, detection="ok", cross=cross)
                observations.append((cross, markers))
        return observations

    def _pose(self, phase, mount, remount):
        images = self._capture(phase, mount, "M", 0, remount, "pose", frame_count=max(5, self.plan.frames))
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
            xy = np.array([optical_xy(cross, pose, self.lens) * 1000 for cross, _ in images])
            return pose, frame_poses, summarize(xy - xy.mean(axis=0), max(5, self.plan.frames)), ""
        except ValueError as error:
            return None, [], None, str(error)

    def _sample(self, phase, mount, target, cycle, remount, pose, purpose, *, pose_source="phase", direction=""):
        obs = self._capture(phase, mount, target, cycle, remount, purpose, direction=direction)
        result = None
        if len(obs) >= (self.plan.frames + 1) // 2:
            result = np.mean([optical_xy(cross, pose, self.lens) for cross, _ in obs], axis=0)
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
        if phase == BACKLASH_PHASE:
            return None if result is None else result * 1000
        return delta

    def _series(self, phase, mount, pose, cycles, *, home, remount=0, references=False, pose_source="phase"):
        if references:
            for target in ("P", "Q"):
                if self._sample(phase, mount, target, 0, remount, pose, "reference") is None:
                    raise ValueError(f"{target} reference was not detected; verify framing before the test")
        self._go(mount, "P", clearance=True)
        results = {"P": [], "Q": []}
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
        key = f"D{remount}" if remount else phase
        self.results[key] = results
        self.files.manifest["phases"][key] = {
            name: summarize(values, cycles) for name, values in results.items()
        }
        self.files.manifest.setdefault("phase_speed_mm_s", {})[key] = self.speed
        self.files.save()

    def _measure_remounts(self, reference, reference_noise):
        plan = self.plan
        for remount in range(1, plan.remounts + 1):
            self.checkpoint(f"D · remount {remount}/{plan.remounts}. Remove and reinstall only the "
                            "camera. Keep the plate, bracket, lens focus and entered XYZ unchanged. "
                            "Confirm clearance and Z reference before continuing.")
            with self._hardware():
                self._home("D", "before centre pose")
                pose, _, stationary, error = self._pose("D", plan.assembled, remount)
                record = dict(remount=remount, valid=pose is not None, reason=error,
                              baseline_angle_noise_deg=reference_noise, stationary_xy=stationary)
                if pose is not None:
                    shift = np.subtract(pose.axis_intersection_chart_xy_mm,
                                        reference.axis_intersection_chart_xy_mm) * (1000, -1000)
                    angles = _rotation_change(reference, pose)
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
        self._go(plan.first, "M", clearance=True)
        results = {}
        for axis, differences in pairs.items():
            stats = dict(valid_pairs=len(differences), expected_pairs=plan.cycles)
            if len(differences) >= 2:
                signed = float(np.mean(differences))
                stats.update(backlash_um=abs(signed), signed_difference_um=signed,
                             pair_sd_um=float(np.std(differences, ddof=1)))
            results[axis] = stats
        self.files.save(backlash=results)

    def run(self):
        plan = self.plan
        try:
            self.files.save(state="running", lens_intrinsics=asdict(self.lens))
            self._plate()
            with self._hardware():
                phase = {"pilot": "Pilot", "backlash": BACKLASH_PHASE}.get(plan.mode, "A")
                self._home(phase, "before first cycle")
                pose, frames, stationary, error = self._pose(phase, plan.first, 0)
                if pose is None:
                    raise ValueError(f"Centre target pose failed: {error}")
                self.files.save(first_pose=asdict(pose), stationary_frames=[asdict(p) for p in frames],
                                first_stationary_xy=stationary)
                if plan.mode == "backlash":
                    self._backlash(pose)
                elif plan.mode == "baseline" and plan.trial_speeds:
                    self._speed_trial(pose)
                else:
                    self._series(phase, plan.first, pose, 5 if phase == "Pilot" else plan.cycles,
                                 home=False, references=True)
                if plan.mode == "protocol":
                    self._series("B", plan.first, pose, plan.cycles, home=True)
            if plan.mode == "protocol":
                self.checkpoint("C · Mount the sensor assembly without polymer. Fix the camera in the "
                                "housing on the bracket. Keep the target plate in place and confirm "
                                "the entered camera offset, work distance, Z reference and clearance.")
                with self._hardware():
                    self._home("C", "before centre pose")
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
            if "backlash" in self.files.manifest:
                write_backlash_report(self.files)
            elif self.results:
                write_report(self.files, self.results)
        return self.files.path

    def _speed_trial(self, pose):
        mount = self.plan.first
        for target in ("P", "Q"):
            if self._sample("A", mount, target, 0, 0, pose, "reference") is None:
                raise ValueError(f"{target} reference was not detected before speed trials")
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


def write_backlash_report(files):
    plan = files.manifest["plan"]
    text = ["# Camera XY backlash at M", ""]
    if plan["simulate"]:
        text.extend(("Simulation with generated images and synthetic reversal offsets.", ""))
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
            f"Requested reference XY speed: {files.manifest['plan']['speed_mm_s']:g} mm/s",
            f"Travel acceleration readback: {acceleration_text}",
            f"Settling: {files.manifest['plan']['settle_s']:g} s", ""]
    if files.manifest["plan"]["simulate"]:
        text.extend(("Simulation with generated images.", ""))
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
            mean = "/".join(f"{v:.1f}" for v in stats.get("mean_um", []))
            sd = f"{stats['sd_xy_um']:.1f}" if "sd_xy_um" in stats else ""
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
