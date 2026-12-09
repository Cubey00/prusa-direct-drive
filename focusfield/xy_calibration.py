"""Measure a local optical XY mapping with supervised, fixed-Z moves."""
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import uuid

import cv2
import numpy as np

from .calibration import XYCalibration
from .chart import load_chart
from .controller import RunResult
from .data import atomic_json
from .flat_calibration import StationaryCalibrationController, checkerboard_center, checkerboard_corners


OFFSETS = np.array([(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1),
                    (0, 0), (.5, .5), (-.5, -.5), (0, 0)])
# px, fit residual + return error. 3 px (~0.03 mm) until 2026-12-09: with the corners refined,
# the same setup repeated to ~0.01 mm in one run and ~0.04-0.07 mm in the next (a shift from the
# first Y move on), so 3 px passed or failed by chance. 12 px (~0.12 mm) passes that, still
# catches a wrong or reversed axis, and the XY step default went from 0.5 to 1 mm so the
# trusted image area (valid radius = sample hull - residual - return error) stays large.
MAX_ERROR_PX = 12.0
# mm: every position (the start too) is approached from this far in -X only, so the last move
# is a pure +X move. On the Core One (CoreXY) a pure X move turns BOTH belt motors forward, so
# the belt play of both is taken up the same way in every photo. The first fix (2026-12-08)
# approached from -X -Y: a diagonal move turns only one motor. (Most of the error seen on
# 2026-12-08/09 turned out to be checkerboard corners left on a coarse grid, fixed in
# flat_calibration._refine.) 2026-12-08 the returns to the start, approached from another side than the
# first visit, were 8.85 px off while the motor step counts were identical.
APPROACH_MM = 0.3
APPROACH_OFFSET_MM = np.array([-APPROACH_MM, 0.0])
SAMPLES_FILE = "xy_mapping_samples.json"
# px: a failed mapping whose returns to the start are at least this far off gets a hint to check
# the mechanics. A return error is the plain measure of "the head did not come back to the same
# spot", so unlike a fit residual it does not depend on the shape of the fit.
BELT_HINT_RETURN_PX = MAX_ERROR_PX / 2
BELT_HINT = (" The head did not come back to the same spot ({mm:.3f} mm): check the belt tension "
             "(see Prusa's Core One belt tensioning guide) and that the camera and the checkerboard "
             "cannot move, then measure again.")


def mapping_report(xy, pixels):
    """Per-sample fit errors and return errors in px for the diagnostics file (never raises):
    which positions are off tells belt play (returns from another side) from noise."""
    try:
        xy, pixels = np.asarray(xy, float), np.asarray(pixels, float)
        machine, image = xy[1:] - xy[0], pixels[1:] - pixels[0]
        report = {"image_shift_px": image.tolist()}
        if len(image) >= 4:
            axes, _, rank, _ = np.linalg.lstsq(machine[:4], image[:4], rcond=None)
            report.update(rank=int(rank), jacobian_px_per_mm=axes.T.tolist(),
                          fit_error_px=np.linalg.norm(machine @ axes - image, axis=1).tolist())
        report["return_error_px"] = [float(np.linalg.norm(image[i])) for i in (4, 7) if i < len(image)]
        return report
    except Exception as exc:          # noqa: BLE001 - diagnostics only
        return {"error": f"{type(exc).__name__}: {exc}"}


def _fit_mapping(xy, pixels):
    # Fit the four axis moves with the initial image as the local origin.
    # Diagonal moves test the fit, and two returns test repeatability.
    machine = xy[1:] - xy[0]
    image = pixels[1:] - pixels[0]
    axes, _, rank, _ = np.linalg.lstsq(machine[:4], image[:4], rcond=None)
    if rank != 2 or np.linalg.cond(axes) > 100 or np.linalg.svd(axes, compute_uv=False)[-1] < 1:
        raise ValueError("XY movement did not produce a distinguishable response on both image axes")
    errors = np.linalg.norm(machine @ axes - image, axis=1)
    residual = float(np.max(errors[[0, 1, 2, 3, 5, 6]]))
    uncertainty = float(np.max(np.linalg.norm(image[[4, 7]], axis=1)))
    if residual + uncertainty > MAX_ERROR_PX:
        message = (f"XY mapping validation failed: {residual:.2f} px residual + "
                   f"{uncertainty:.2f} px return error exceeds {MAX_ERROR_PX:g} px.")
        if uncertainty >= BELT_HINT_RETURN_PX:
            returns_mm = np.linalg.solve(axes.T, image[[4, 7]].T).T
            message += BELT_HINT.format(mm=float(np.max(np.linalg.norm(returns_mm, axis=1))))
        raise ValueError(message)
    hull = cv2.convexHull(np.float32(image[:4])).reshape(-1, 2)
    radius = float(cv2.pointPolygonTest(hull, (0., 0.), True)) - residual - uncertainty
    if radius <= 0:
        raise ValueError("XY samples did not enclose a usable image region")
    return axes.T.tolist(), radius, residual, uncertainty


class XYMappingController(StationaryCalibrationController):
    def __init__(self, *args, clearance, operator, step_mm, **kwargs):
        super().__init__(*args, **kwargs)
        self.clearance, self.operator, self.step_mm = clearance, operator, step_mm
        self.attempt_id = f"xy-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        self.attempt_dir = None     # <output>/<attempt_id>/: samples + photos, kept on failure too
        self._samples, self._diagnostics = [], {}

    def _start_diagnostics(self):
        self.attempt_dir = Path(self.output_root) / self.attempt_id
        self.attempt_dir.mkdir(parents=True)
        self._diagnostics = dict(attempt_id=self.attempt_id, step_mm=self.step_mm,
                                 approach_mm=APPROACH_OFFSET_MM.tolist(), offsets=OFFSETS.tolist(),
                                 max_error_px=MAX_ERROR_PX, operator=self.operator,
                                 started=datetime.now(timezone.utc).isoformat(), samples=self._samples)
        self._write_samples()

    def _record_sample(self, index, target, reported, frame):
        image = f"position_{index:02d}.tiff"
        entry = dict(index=index, offset=OFFSETS[index].tolist(), target_mm=np.asarray(target).tolist(),
                     reported_mm=np.asarray(reported).tolist(), image=image, center_px=None,
                     device_frame_id=frame.metadata.get("device_frame_id"),
                     host_monotonic_ns=frame.metadata.get("host_monotonic_ns"))
        self._samples.append(entry)
        try:
            import tifffile
            tifffile.imwrite(self.attempt_dir / image, frame.pixels,
                             photometric="rgb" if frame.pixels.ndim == 3 else "minisblack")
        except Exception as exc:      # noqa: BLE001 - a diagnostics photo never stops the mapping
            entry["image"], entry["image_error"] = None, f"{type(exc).__name__}: {exc}"
        self._write_samples()

    def _write_samples(self, **extra):
        if self.attempt_dir is None:
            return
        self._diagnostics.update(extra)
        try:
            atomic_json(self.attempt_dir / SAMPLES_FILE, self._diagnostics)
        except (OSError, TypeError, ValueError):
            pass                      # diagnostics only

    def _measure(self, board):
        start = self._position()
        tolerance = self.fixture.position_tolerance_mm
        if abs(start[2] - self.fixture.z_for_wd(self.recipe.nominal_wd_mm)) > tolerance:
            raise ValueError("Set the printer to the requested nominal working distance before measuring XY")
        targets = np.round(start + np.column_stack((OFFSETS * self.step_mm, np.zeros(len(OFFSETS)))), 3)
        targets[:, 2] = start[2]
        approaches = targets.copy()
        approaches[:, :2] += APPROACH_OFFSET_MM
        # The verified machine rectangle is convex. Check every endpoint (and every approach
        # point) before moving, then check actual positions again at each move.
        for target in np.vstack((targets, approaches)):
            self.stage.check_xy(*target)

        measured, centers = [], []
        size = None
        for index, (target, approach) in enumerate(zip(targets, approaches)):
            self._check_abort()
            self._printer_guard()
            current = self._position()
            if abs(current[2] - start[2]) > tolerance:
                raise RuntimeError("Z changed during fixed-Z XY calibration")
            # always arrive moving +X (both belts forward), also at the start and on every return
            self.stage.move_xy_absolute(*approach[:2], speed_mm_s=1.)
            self._check_abort()
            self.stage.move_xy_absolute(*target[:2], speed_mm_s=1.)
            self._check_abort()
            if np.max(np.abs(self._position() - target)) > tolerance:
                raise RuntimeError("Printer readback differs from the XY calibration position")
            frame, reported = self._capture_at_position()
            self._record_sample(index, target, reported, frame)
            if np.max(np.abs(reported - target)) > tolerance:
                raise RuntimeError("Printer drifted from the XY calibration position")
            frame_size = (frame.pixels.shape[1], frame.pixels.shape[0])
            if size is None:
                size = frame_size
            elif size != frame_size:
                raise ValueError("Camera image dimensions changed during XY calibration")
            center = checkerboard_center(checkerboard_corners(frame, board), board)
            if not np.isfinite(center).all():
                raise ValueError("Invalid checkerboard center")
            if index == 0 and np.any(np.abs(center - np.array(size)/2) > .1 * np.array(size)):
                raise ValueError("Center the checkerboard in the camera preview before measuring XY")
            measured.append(reported[:2])
            centers.append(center)
            self._samples[-1]["center_px"] = center.tolist()
            self._write_samples()
            self.on_event("progress", index+1, len(targets))

        self._diagnostics["report"] = mapping_report(measured, centers)
        self._write_samples()
        matrix, radius, residual, uncertainty = _fit_mapping(np.asarray(measured), np.asarray(centers))
        now = datetime.now(timezone.utc)
        mapping = XYCalibration(
            calibration_id=self.attempt_id,
            fixture_id=self.fixture.fixture_id, camera_serial=self.fixture.camera_serial, measured=True,
            jacobian_px_per_mm=matrix, optical_center_px=tuple(centers[0].tolist()), image_size_px=size,
            valid_radius_px=radius, uncertainty_px=uncertainty, residual_px=residual, max_residual_px=MAX_ERROR_PX,
            method="Fixed-Z checkerboard, four axis moves, two diagonal checks and two returns",
            operator=self.operator, measured_at=now.isoformat(),
            sample_center_px=tuple(centers[0].tolist()), sample_z_mm=float(start[2]),
            **asdict(self.clearance)).validate(self.fixture)
        return mapping, tuple(measured[-1].tolist())

    def run(self):
        if self.state != "IDLE":
            raise RuntimeError("A calibration controller runs only once")
        outcome, message, details = "FAILED", "", {}
        try:
            self._state("PREFLIGHT")
            self._check_abort()
            if self.dry_run:
                raise ValueError("XY calibration needs camera frames. Turn off Motion only to measure XY.")
            if not (np.isfinite(self.step_mm) and .25 <= self.step_mm <= 1 and self.operator.strip()):
                raise ValueError("Enter an operator and an XY test displacement from 0.25 to 1 mm")
            if self.step_mm <= 2 * self.fixture.position_tolerance_mm:
                raise ValueError("Use an XY test displacement larger than twice the printer position tolerance")
            self.clearance.validate()
            if not self.simulated:
                if self.operator_confirmed is not True:
                    raise ValueError("Approve supervised fixed-Z motion before measuring the XY mapping")
                self.fixture.validate_physical()
                self.checks.validate()
            chart = load_chart(self.recipe.chart_path)
            if "checkerboard" not in chart:
                raise ValueError("Select the combined target layout with a checkerboard first")
            self._printer_guard()
            self._check_abort()
            self.stage.open()
            self._check_abort()
            self.camera.open()
            self._state("CALIBRATING", "Measuring checkerboard movement at fixed Z")
            self._start_diagnostics()
            mapping, checkerboard_xy = self._measure(chart["checkerboard"])
            self._check_abort()
            outcome = "COMPLETED"
        except InterruptedError as exc:
            outcome, message = "ABORTED", str(exc)
        except Exception as exc:
            message = str(exc)
        finally:
            outcome, message = self._close_devices(outcome, message)
            self._write_samples(outcome=outcome, message=message,
                                finished=datetime.now(timezone.utc).isoformat())
            if self.attempt_dir is not None and outcome != "COMPLETED":
                message = f"{message.rstrip('.')}. Measured positions and photos: {self.attempt_dir}"
        if outcome == "COMPLETED":
            try:
                self._check_abort()
                path = Path(self.output_root) / mapping.calibration_id / "optical_xy_mapping.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(path, asdict(mapping))
                details.update(xy_calibration=mapping, xy_path=str(path),
                               panel_position=("checkerboard", checkerboard_xy))
                message = (f"Saved {path}. XY residual {mapping.residual_px:.2f} px. "
                           "Checkerboard XY recorded. Calibrate the lens or record the MTF panel first.")
            except InterruptedError as exc:
                outcome, message = "ABORTED", str(exc)
            except (OSError, ValueError) as exc:
                outcome, message = "FAILED", f"Could not save XY mapping: {exc}"
        self._state(outcome, message)
        return RunResult(outcome, "", message, details=details)
