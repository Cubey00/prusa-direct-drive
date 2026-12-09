"""
machine_settings.py
Reads machine_settings.toml: every value that depends on the physical setup (stops, sensor
offset, camera scale, fiducials, force limits) in one file. The config modules
(slicing/config.py, pathprogrammer/config.py, gantry_controls) take their values from SETTINGS,
so the TOML file is the only place to change them.

PRINTERPROJECT_SETTINGS=<path> loads another file (e.g. for a second printer or a test).
Stdlib only, no Qt.
"""
import os
import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent / "machine_settings.toml"
PROJECT_DIR = DEFAULT_PATH.parent
RECORDS_DIR = PROJECT_DIR / "calibration_records"   # measured records kept with the code (e.g. the WD reference)


def project_path(p):
    """A file named in the settings: a relative path is relative to the project folder, so every
    laptop with the repo finds it (records in calibration_records/ travel with git)."""
    p = Path(p)
    return p if p.is_absolute() else PROJECT_DIR / p


def settings_path_text(p):
    """How to write a file into the settings: relative (forward slashes) inside the project folder,
    else absolute."""
    p = Path(p).resolve()
    try:
        return p.relative_to(PROJECT_DIR).as_posix()
    except ValueError:
        return str(p)
ENV_VAR = "PRINTERPROJECT_SETTINGS"
PROBE_CLEARANCE = 3.0   # mm kept free around the firmware's G28 probe points
# mm a saved cone position may lie outside the head's travel: the automatic calibration computes a
# centre the head can't reach from the photo (with the lower sensor head cone 1 lies ~5 mm past X -2).
CONE_REACH_TOL = 10.0
PURGE_BED_EDGE = 5.0             # mm a purge line behind the parts keeps from the back of the bed
PURGE_LENGTH = 50.0              # mm, the purge line from purge_start_x to the left (slicing/startgcode.py)


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Printer:
    model: str
    bed_size: tuple
    z_max: float
    travel_x: tuple                 # head (nozzle) travel in machine coordinates
    travel_y: tuple

    @property
    def travel(self):
        return self.travel_x, self.travel_y


@dataclass(frozen=True)
class PrusaLinkSettings:
    host: str
    user: str


@dataclass(frozen=True)
class Printing:
    filament: str
    bed_probe_points: tuple       # ((x, y), ...) bed mm; () = probe the whole print area
    wait_for_bed_frame: bool
    purge_start_x: float
    purge_y: float


@dataclass(frozen=True)
class WorkArea:
    usable_x: tuple
    usable_y: tuple
    probe_points: tuple             # ((x, y), ...) where the firmware probes the bed on G28

    @property
    def usable(self):
        """((x min, x max), (y min, y max)) in bed coordinates."""
        return self.usable_x, self.usable_y


@dataclass(frozen=True)
class Raster:
    margin_x: float
    margin_y: float
    cell_pitch: float
    min_gap: float
    max_part_height: float


@dataclass(frozen=True)
class Fiducials:
    inset: float
    base_diameter: float
    height: float


@dataclass(frozen=True)
class Sensor:
    mount: str
    offset_x: float
    offset_y: float
    offset_z: float
    measured: bool
    housing_diameter: float
    polymer_protrusion: float
    hover_clearance: float
    active_diameter: float = 22.0

    @property
    def offset(self):
        return self.offset_x, self.offset_y, self.offset_z

    def head_xy(self, x, y):
        """Head (machine) X/Y that puts the sensor above bed point (x, y), before calibration."""
        return x - self.offset_x, y - self.offset_y

    def hover_z(self, height):
        """Machine Z that keeps the sensor `hover_clearance` above something `height` mm tall
        (higher Z = lower bed; the sensor tip is -offset_z below the nozzle)."""
        return height + self.hover_clearance - self.offset_z


@dataclass(frozen=True)
class Camera:
    mm_per_px: float
    centre_px: tuple
    measured: bool
    # Set by the automatic calibration: image px per mm of head move [[du/dx, du/dy], [dv/dx, dv/dy]]
    # (autocal.orientation turns it into rotation / mirroring / scale), () = not measured yet.
    px_per_mm_head: tuple = ()
    orientation_measured_at: str = ""     # when that automatic calibration ran
    orientation_source: str = ""          # its folder (autocal.json and photos)
    # The round sensor window in the image (pathprogrammer/roi_stats.py): centre as fraction of the
    # frame's width / height, radius as fraction of its short side. The preview shows only this circle
    # and the dynamic range is measured inside it.
    roi_centre: tuple = (0.5, 0.5)
    roi_radius: float = 0.5


# exposure times the camera panel offers (ms); the [lighting] balance range must lie inside it
CAMERA_EXPOSURE_MS = (0.05, 2000.0)


@dataclass(frozen=True)
class Lighting:
    """How "Balance LED ring" (pathprogrammer/roi_stats.suggest_lighting) fills the camera inside the
    sensor circle. Optional section and keys: these defaults are first choices, NOT measured."""
    target_level: float = 0.85            # the brightest part of each channel, fraction of full scale
    band: tuple = (0.75, 0.92)            # every channel in here (and nothing clipped): balanced
    high_percentile: float = 99.5         # which percentile of the circle counts as its brightest part
    clip_pct: float = 0.5                 # more pixels at full scale than this (%): the channel clips
    exposure_min_ms: float = 0.05         # the balance keeps the exposure in this range: below it the
    exposure_max_ms: float = 2000.0       # ring dims, above it the image stays dark (raise the gain)


LIGHTING_KEYS = {"target_level": float, "band": "pair", "high_percentile": float, "clip_pct": float,
                 "exposure_min_ms": float, "exposure_max_ms": float}


@dataclass(frozen=True)
class Forces:
    contact_g: float
    max_force_g: float
    guard_trip_g: float
    guard_release_g: float
    jog_stop_g: float
    guard_drop_mm: float
    contact_rise_g: float
    contact_rise_s: float
    contact_hold_s: float
    contact_verify_s: float
    telemetry_max_age_s: float   # halt force-watched moves when the newest load cell sample is older
    guard_homing_trip_g: float = 2000.0    # force_guard during G28 (the firmware probes with the
                                           # load cell itself, so the normal trip level is too low)


@dataclass(frozen=True)
class Calibration:
    min_distance: float
    scale_tol: float
    residual_tol: float
    cone_F1: tuple                # (x, y, z) head position on that cone, or () if not known
    cone_F2: tuple
    cone_F3: tuple
    # bed (x, y) of that cone on the plate it was measured on, () = unknown (optional keys): plates
    # sliced with another layout have their cones elsewhere (2026-12-08: the usable area grew to
    # the front and a cone saved for the new layout was looked for 53 mm off on an old plate)
    cone_bed_F1: tuple = ()
    cone_bed_F2: tuple = ()
    cone_bed_F3: tuple = ()

    def cone_position(self, name, bed=None):
        """Saved head position (x, y, z) on fiducial `name` (F1/F2/F3), or None. bed: (x, y) of
        that cone on the plate now on the bed; when the cone was saved on a plate where it lay
        elsewhere, the head position moves by the same amount (head X/Y = bed X/Y + a constant)."""
        pos = getattr(self, f"cone_{name}", ()) or None
        saved_bed = getattr(self, f"cone_bed_{name}", ())
        if pos and bed is not None and saved_bed:
            return (pos[0] + float(bed[0]) - saved_bed[0], pos[1] + float(bed[1]) - saved_bed[1], pos[2])
        return pos


@dataclass(frozen=True)
class Dock:
    """Sensor holder on the frame: where and how the head picks the sensor up (dock.py)."""
    pickup: tuple                 # head (x, y, z) where the magnet clicks the sensor on
    lineup_y: float               # head Y behind the holder where it may move along X
    slow_mm: float
    fast_speed: float             # mm/s
    slow_speed: float             # mm/s
    settle_s: float
    keepout_x: tuple              # head X range in front of the holder (no Y homing there)
    park: tuple                   # head (x, y) clear of the holder
    measured: bool
    pickup_detect_g: float = 80.0  # load cell change that means the sensor is on the head

    def in_keepout(self, x):
        return self.keepout_x[0] <= x <= self.keepout_x[1]


@dataclass(frozen=True)
class FocusFixture:
    enabled: bool = False
    measured: bool = False
    fixture_id: str = "unconfigured"
    calibration_id: str = "unconfigured"
    camera_serial: str = ""
    firmware_id: str = ""
    safe_z_min_mm: float = 0.0
    safe_z_max_mm: float = 0.0
    reference_z_mm: float = 0.0
    reference_wd_mm: float = 20.0
    minimum_wd_mm: float = 5.0
    wd_uncertainty_mm: float = 0.0
    position_tolerance_mm: float = 0.02
    z_speed_mm_s: float = 1.0
    motion_safety_verified: bool = False
    camera_pipeline_verified: bool = False
    verified_pixel_format: str = ""
    frame_timing_verified: bool = False
    wd_reference_record: str = ""
    # The measured lens profile (lens.json) loaded by default for this camera, like the WD
    # reference relative to the project folder (calibration_records/); "" = none.
    lens_calibration_record: str = ""
    sfr_reference_verified: bool = False
    sfr_validation_id: str = ""
    lens_focal_mm: float = 3.2
    pixel_size_um: float = 1.55

    MOTION_FLAGS = ("enabled", "measured", "motion_safety_verified")
    IMAGING_FLAGS = ("camera_pipeline_verified", "frame_timing_verified")

    def missing_for_enable(self):
        """What [focusfield] still lacks before enabled = true is accepted, in words."""
        missing = [] if self.measured else ["measured = true"]
        missing += [f"{key} (empty)" for key in ("camera_serial", "firmware_id") if not getattr(self, key).strip()]
        missing += [f"{key} (unconfigured: record a WD reference)" for key in ("fixture_id", "calibration_id")
                    if getattr(self, key) == "unconfigured"]
        if self.wd_uncertainty_mm <= 0:
            missing.append("wd_uncertainty_mm > 0 (record a WD reference)")
        if self.safe_z_min_mm == self.safe_z_max_mm:
            missing.append("a safe Z range (safe_z_min_mm and safe_z_max_mm are equal)")
        return missing

    def _require(self, flags, what):
        off = [f"{flag} = true" for flag in flags if not getattr(self, flag)]
        if off:
            raise ValueError(f"{what} needs in [focusfield] of machine_settings.toml or the sensor profile: "
                             f"{', '.join(off)}. Set them with Fixture settings... under Physical fixture and "
                             "safety checks, only after checking them on the printer.")

    def validate_motion_safety(self):
        self._require(self.MOTION_FLAGS, "Physical motion")
        from focusfield.calibration import validate_reference
        validate_reference(self)

    def validate_physical(self):
        self.validate_motion_safety()
        self._require(self.IMAGING_FLAGS, "Taking photos while the printer moves")

    def z_for_wd(self, wd):
        return self.reference_z_mm + wd - self.reference_wd_mm

    def wd_for_z(self, z):
        return self.reference_wd_mm + z - self.reference_z_mm

    def usable_z(self):
        """(lo, hi) Z range motion may use. Two separate limits meet here: safe_z_min_mm is
        the closest the bed may come mechanically, minimum_wd_mm (plus the WD uncertainty)
        the closest the chart may come to the lens. The higher of the two wins, rounded up
        to the driver's 0.001 mm so a setpoint never lands just inside the clearance."""
        clearance_z = self.z_for_wd(self.minimum_wd_mm + self.wd_uncertainty_mm)
        return max(self.safe_z_min_mm, math.ceil(clearance_z * 1000 - 1e-6) / 1000), self.safe_z_max_mm


@dataclass(frozen=True)
class Settings:
    path: Path
    printer: Printer
    prusalink: PrusaLinkSettings
    printing: Printing
    work_area: WorkArea
    raster: Raster
    fiducials: Fiducials
    sensor: Sensor
    camera: Camera
    forces: Forces
    calibration: Calibration
    dock: Dock = None
    focusfield: FocusFixture = FocusFixture()
    lighting: Lighting = Lighting()

    def unmeasured(self):
        """Sections whose values are still first guesses (measured = false)."""
        return [name for name, sec in (("sensor", self.sensor), ("camera", self.camera))
                if not sec.measured]


# ---------------- parsing ----------------

def _get(data, section, key, kind, where):
    try:
        value = data[section][key]
    except KeyError:
        raise SettingsError(f"{where}: missing [{section}] {key}") from None
    if kind is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SettingsError(f"{where}: [{section}] {key} must be a number, got {value!r}")
        return float(value)
    if kind is bool:
        if not isinstance(value, bool):
            raise SettingsError(f"{where}: [{section}] {key} must be true or false, got {value!r}")
        return value
    if kind is str:
        if not isinstance(value, str):
            raise SettingsError(f"{where}: [{section}] {key} must be text, got {value!r}")
        return value
    if kind == "points":
        if (not isinstance(value, list) or any(not isinstance(p, list) or len(p) != 2 for p in value)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for p in value for v in p)):
            raise SettingsError(f"{where}: [{section}] {key} must be a list of [x, y] pairs, got {value!r}")
        return tuple((float(x), float(y)) for x, y in value)
    if kind == "xyz_or_empty":
        if (not isinstance(value, list) or len(value) not in (0, 3)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)):
            raise SettingsError(f"{where}: [{section}] {key} must be [] or [x, y, z], got {value!r}")
        return tuple(float(v) for v in value)
    if kind == "xy_or_empty":
        if (not isinstance(value, list) or len(value) not in (0, 2)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)):
            raise SettingsError(f"{where}: [{section}] {key} must be [] or [x, y], got {value!r}")
        return tuple(float(v) for v in value)
    if kind == "matrix_or_empty":
        if (not isinstance(value, list) or len(value) not in (0, 2)
                or any(not isinstance(r, list) or len(r) != 2 for r in value)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for r in value for v in r)):
            raise SettingsError(f"{where}: [{section}] {key} must be [] or [[a, b], [c, d]], got {value!r}")
        return tuple((float(r[0]), float(r[1])) for r in value)
    if kind == "pair":
        if (not isinstance(value, list) or len(value) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)):
            raise SettingsError(f"{where}: [{section}] {key} must be two numbers like [0.0, 250.0], "
                                f"got {value!r}")
        return float(value[0]), float(value[1])
    raise TypeError(kind)


CONE_BED_KEYS = ("cone_bed_F1", "cone_bed_F2", "cone_bed_F3")   # optional [calibration] keys


def cone_bed(fids, name):
    """(x, y) of cone `name` in a plate manifest's fiducials (list or dict by name), or None."""
    if isinstance(fids, dict):
        f = fids.get(name)
    else:
        f = next((f for f in fids or () if f.get("name") == name), None)
    return None if f is None else (float(f["x"]), float(f["y"]))


def cone_values(cones, fids):
    """save_values items for [calibration]: cone_<p> plus, when the file has them, cone_bed_<p> =
    where that cone lay on the plate it was measured on ([] for a cone not saved)."""
    out = dict(cones)
    for key, value in cones.items():
        name = key.removeprefix("cone_")
        b = cone_bed(fids, name) if value else None
        out[f"cone_bed_{name}"] = [round(b[0], 3), round(b[1], 3)] if b else []
    return out


OPTIONAL_FORCE_KEYS = ("guard_homing_trip_g",)   # optional [forces] keys (the old label_* limits are
                                                 # ignored: the software no longer judges labels)


def _build(cls, data, section, where, **kinds):
    return cls(**{key: _get(data, section, key, kind, where) for key, kind in kinds.items()})


def _check(s, where):
    def fail(msg):
        raise SettingsError(f"{where}: {msg}")

    if not s.prusalink.host.strip() or not s.prusalink.user.strip():
        fail("[prusalink] host and user cannot be empty")
    bw, bh = s.printer.bed_size
    for name, (lo, hi), limit in (("usable_x", s.work_area.usable_x, bw), ("usable_y", s.work_area.usable_y, bh)):
        if not 0 <= lo < hi <= limit:
            fail(f"[work_area] {name} {lo:g}..{hi:g} must lie inside the bed 0..{limit:g}")
    (ux0, ux1), (uy0, uy1) = s.work_area.usable
    for px, py in s.work_area.probe_points:
        m = PROBE_CLEARANCE
        if ux0 - m < px < ux1 + m and uy0 - m < py < uy1 + m:
            fail(f"[work_area] probe point ({px:g}, {py:g}) is within {m:g} mm of the usable area: the "
                 "nozzle probes the bed there on every G28, so keep usable_x / usable_y clear of it")
    (tx0, tx1), (ty0, ty1) = s.printer.travel
    for px, py in s.printing.bed_probe_points:
        if not (tx0 <= px <= tx1 and ty0 <= py <= ty1):
            fail(f"[printing] bed probe point ({px:g}, {py:g}) is outside what the nozzle can reach "
                 f"(X {tx0:g}..{tx1:g}, Y {ty0:g}..{ty1:g})")
    pr = s.printing
    if not (tx0 <= pr.purge_start_x - PURGE_LENGTH and pr.purge_start_x + 2 <= tx1):
        fail(f"[printing] purge line X {pr.purge_start_x - PURGE_LENGTH:g}..{pr.purge_start_x:g} is outside what "
             f"the nozzle can reach (X {tx0:g}..{tx1:g})")
    for px, py in s.work_area.probe_points:
        if pr.purge_start_x - PURGE_LENGTH - 5 < px < pr.purge_start_x + 5 and abs(py - pr.purge_y) < 5:
            fail(f"[printing] the purge line passes the G28 probe point ({px:g}, {py:g}): move it")
    for name in ("F1", "F2", "F3"):
        pos = s.calibration.cone_position(name)
        m = CONE_REACH_TOL      # the automatic calibration computes a centre past the travel
        if pos and not (tx0 - m <= pos[0] <= tx1 + m and ty0 - m <= pos[1] <= ty1 + m
                        and 0 <= pos[2] <= s.printer.z_max):
            fail(f"[calibration] cone_{name} {list(pos)} is outside the printer's travel")
    d = s.dock
    if len(d.pickup) != 3:
        fail("[dock] pickup must be [x, y, z]")
    px, py, pz = d.pickup
    if not (tx0 <= px <= tx1 and ty0 <= py <= ty1):
        fail(f"[dock] pickup X{px:g} Y{py:g} is outside the travel (X {tx0:g}..{tx1:g}, Y {ty0:g}..{ty1:g})")
    if not s.raster.max_part_height + 5 <= pz <= s.printer.z_max:
        fail(f"[dock] pickup Z{pz:g} must lie between the tallest part + 5 mm "
             f"({s.raster.max_part_height + 5:g}) and z_max: the bed goes there with the parts on it")
    if not (py < d.lineup_y <= ty1 and 0 < d.slow_mm < d.lineup_y - py):
        fail("[dock] needs pickup Y < lineup_y (inside the travel) and 0 < slow_mm < lineup_y - pickup Y")
    if not 0 < d.slow_speed <= d.fast_speed <= 200 or not 0 <= d.settle_s <= 10:
        fail("[dock] needs 0 < slow_speed <= fast_speed <= 200 mm/s and 0 <= settle_s <= 10")
    if not 0 < d.pickup_detect_g <= 1000:
        fail("[dock] pickup_detect_g must lie between 0 and 1000 g")
    if not (d.keepout_x[0] < d.keepout_x[1] and d.in_keepout(px)):
        fail("[dock] keepout_x must be a range around the pickup X")
    kx, ky = d.park
    if not (tx0 <= kx <= tx1 and d.lineup_y <= ky <= ty1) or d.in_keepout(kx):
        fail(f"[dock] park X{kx:g} Y{ky:g} must be reachable, behind lineup_y and outside keepout_x")
    se = s.sensor
    if not math.isfinite(se.active_diameter) or se.active_diameter <= 0:
        fail("[sensor] active_diameter must be positive and finite")
    # the nozzle prints the whole usable area; the sensor only has to reach what it measures: the
    # raster cells and the cone tips (the cones sit `inset` in, the cells `margin` in). Since
    # 2026-12-09: with the sensor 14 mm right of the nozzle it cannot reach bed X 0..12, which held
    # nothing, and the whole-area check refused every measured sensor offset.
    ins, mx, my = s.fiducials.inset, s.raster.margin_x, s.raster.margin_y
    reach = {"nozzle": ((s.printer.travel_x, s.printer.travel_y), ((ux0, ux1), (uy0, uy1)), "usable"),
             "sensor": (((s.printer.travel_x[0] + se.offset_x, s.printer.travel_x[1] + se.offset_x),
                         (s.printer.travel_y[0] + se.offset_y, s.printer.travel_y[1] + se.offset_y)),
                        ((ux0 + min(ins, mx), ux1 - min(ins, mx)), (uy0 + min(ins, my), uy1 - min(ins, my))),
                        "measured (cells and cone tips)")}
    for what, (((rx0, rx1), (ry0, ry1)), ((ax0, ax1), (ay0, ay1)), name) in reach.items():
        if not (rx0 <= ax0 and ax1 <= rx1 - 1 and ry0 + 1 <= ay0 and ay1 <= ry1 - 1):
            fail(f"[work_area] the {name} area X {ax0:g}..{ax1:g}, Y {ay0:g}..{ay1:g} is not inside what the "
                 f"{what} can reach (X {rx0:g}..{rx1:g}, Y {ry0:g}..{ry1:g}, 1 mm margin); "
                 "shrink usable_x / usable_y or check [printer] travel and [sensor] offset")
    front = ty0 <= pr.purge_y and pr.purge_y + 4 <= uy0
    back = uy1 + 4 <= pr.purge_y <= min(ty1, bh - PURGE_BED_EDGE)
    if not (front or back):
        fail(f"[printing] purge_y {pr.purge_y:g} must lie at least 4 mm in front of the usable area (Y "
             f"{ty0:g}..{uy0 - 4:g}) or behind it (Y {uy1 + 4:g}..{min(ty1, bh - PURGE_BED_EDGE):g})")
    if not 0 < -se.offset_z + s.fiducials.height + se.hover_clearance < s.printer.z_max:
        fail("[sensor] offset_z and hover_clearance put the travel height outside 0..z_max")
    r = s.raster
    if r.cell_pitch <= r.min_gap:
        fail("[raster] cell_pitch must be larger than min_gap")
    f = s.fiducials
    (x0, x1), (y0, y1) = s.work_area.usable
    radius = f.base_diameter / 2
    if f.inset < radius or 2 * f.inset > min(x1 - x0, y1 - y0):
        fail("[fiducials] inset must be at least half the base diameter and fit in the usable area")
    if f.inset + radius > r.margin_x:
        fail(f"[fiducials] cones (inset {f.inset:g} + radius {radius:g}) do not fit in "
             f"[raster] margin_x {r.margin_x:g}")
    if f.height <= 0 or f.base_diameter <= 0:
        fail("[fiducials] height and base_diameter must be positive")
    fo = s.forces
    if not 0 < fo.contact_g < fo.max_force_g < fo.guard_trip_g:
        fail("[forces] needs 0 < contact_g < max_force_g < guard_trip_g")
    if not 0 < fo.guard_release_g < fo.guard_trip_g:
        fail("[forces] needs 0 < guard_release_g < guard_trip_g")
    if not fo.guard_trip_g <= fo.guard_homing_trip_g <= 5000:
        fail("[forces] needs guard_trip_g <= guard_homing_trip_g <= 5000")
    if not fo.contact_g < fo.jog_stop_g < fo.guard_trip_g:
        fail("[forces] needs contact_g < jog_stop_g < guard_trip_g")
    if not 0 < fo.guard_drop_mm <= 50:
        fail("[forces] needs 0 < guard_drop_mm <= 50")
    if not 0 < fo.contact_rise_g < fo.jog_stop_g:
        fail("[forces] needs 0 < contact_rise_g < jog_stop_g")
    if not 0.1 <= fo.contact_rise_s <= 20:
        fail("[forces] needs 0.1 <= contact_rise_s <= 20")
    if not 0 <= fo.contact_hold_s <= 2:
        fail("[forces] needs 0 <= contact_hold_s <= 2")
    if not 0 <= fo.contact_verify_s <= 5:
        fail("[forces] needs 0 <= contact_verify_s <= 5")
    if not 0.02 <= fo.telemetry_max_age_s <= 2:
        fail("[forces] needs 0.02 <= telemetry_max_age_s <= 2 (s)")
    if s.camera.mm_per_px < 0:
        fail("[camera] mm_per_px cannot be negative")
    if s.camera.measured and s.camera.mm_per_px == 0:
        fail("[camera] measured = true needs mm_per_px")
    jm = s.camera.px_per_mm_head
    if jm and not (all(math.isfinite(v) for r in jm for v in r)
                   and abs(jm[0][0] * jm[1][1] - jm[0][1] * jm[1][0]) > 1e-6):
        fail("[camera] px_per_mm_head must be finite and not singular (or [] when not measured)")
    rcx, rcy = s.camera.roi_centre
    if not (0 <= rcx <= 1 and 0 <= rcy <= 1):
        fail("[camera] roi_centre must be fractions of the frame (0..1)")
    if not 0.05 <= s.camera.roi_radius <= 1:
        fail("[camera] needs 0.05 <= roi_radius <= 1 (fraction of the frame's short side)")
    li = s.lighting
    if not (math.isfinite(li.target_level) and all(math.isfinite(v) for v in li.band)
            and 0.05 <= li.band[0] <= li.target_level <= li.band[1] <= 1.0):
        fail("[lighting] needs 0.05 <= band[0] <= target_level <= band[1] <= 1 (fractions of full scale)")
    if not 50.0 <= li.high_percentile <= 100.0:
        fail("[lighting] needs 50 <= high_percentile <= 100")
    if not 0.0 <= li.clip_pct <= 10.0:
        fail("[lighting] needs 0 <= clip_pct <= 10 (% of the circle's pixels)")
    lo, hi = CAMERA_EXPOSURE_MS
    if not lo <= li.exposure_min_ms < li.exposure_max_ms <= hi:
        fail(f"[lighting] needs {lo:g} <= exposure_min_ms < exposure_max_ms <= {hi:g} (ms)")
    check_focus_fixture(s.focusfield, s.printer.z_max, where)


def check_focus_fixture(op, printer_z_max, where="settings"):
    """Validate the optical configuration from machine settings or a sensor profile."""
    def fail(msg):
        raise SettingsError(f"{where}: {msg}")

    numeric = (op.safe_z_min_mm, op.safe_z_max_mm, op.reference_z_mm, op.reference_wd_mm,
               op.minimum_wd_mm, op.wd_uncertainty_mm, op.position_tolerance_mm, op.z_speed_mm_s)
    if not all(math.isfinite(x) for x in numeric):
        fail("[focusfield] all distances and speeds must be finite")
    if not 0 <= op.safe_z_min_mm <= op.reference_z_mm <= op.safe_z_max_mm <= printer_z_max:
        fail("[focusfield] safe Z bounds and reference must lie inside 0..printer.z_max")
    if not (0 < op.minimum_wd_mm and op.wd_uncertainty_mm >= 0
            and 0 < op.position_tolerance_mm <= 0.1 and 0 < op.z_speed_mm_s <= 10):
        fail("[focusfield] invalid minimum_wd_mm, wd_uncertainty_mm, position_tolerance_mm or z_speed_mm_s")
    # safe_z_min_mm (mechanical) and minimum_wd_mm (optical clearance) are separate limits:
    # motion uses the higher of the two (FocusFixture.usable_z). Only refuse when no Z in the
    # safe range keeps the minimum working distance.
    far_wd = op.wd_for_z(op.safe_z_max_mm) - op.wd_uncertainty_mm
    if far_wd < op.minimum_wd_mm:
        fail(f"[focusfield] even at safe_z_max_mm {op.safe_z_max_mm:g} the working distance is only "
             f"{far_wd:g} mm (WD reference {op.reference_wd_mm:g} mm at Z {op.reference_z_mm:g}, "
             f"minus the {op.wd_uncertainty_mm:g} mm uncertainty), below minimum_wd_mm "
             f"{op.minimum_wd_mm:g}: no Z in the safe range keeps the minimum clearance")
    if not (math.isfinite(op.lens_focal_mm) and op.lens_focal_mm > 0
            and math.isfinite(op.pixel_size_um) and op.pixel_size_um > 0):
        fail("[focusfield] lens_focal_mm and pixel_size_um must be positive")
    if op.enabled and op.missing_for_enable():
        fail("[focusfield] enabled = true still needs: " + "; ".join(op.missing_for_enable()))


def parse(data, where="settings"):
    s = Settings(
        path=Path(where),
        printer=_build(Printer, data, "printer", where, model=str, bed_size="pair", z_max=float,
                       travel_x="pair", travel_y="pair"),
        prusalink=_build(PrusaLinkSettings, data, "prusalink", where, host=str, user=str),
        printing=_build(Printing, data, "printing", where, filament=str, bed_probe_points="points",
                        wait_for_bed_frame=bool, purge_start_x=float, purge_y=float),
        work_area=_build(WorkArea, data, "work_area", where, usable_x="pair", usable_y="pair",
                         probe_points="points"),
        raster=_build(Raster, data, "raster", where, margin_x=float, margin_y=float, cell_pitch=float,
                      min_gap=float, max_part_height=float),
        fiducials=_build(Fiducials, data, "fiducials", where, inset=float, base_diameter=float,
                         height=float),
        sensor=_build(Sensor, data, "sensor", where, mount=str, offset_x=float, offset_y=float,
                      offset_z=float, measured=bool, housing_diameter=float, polymer_protrusion=float,
                      hover_clearance=float,
                      **({"active_diameter": float} if "active_diameter" in data.get("sensor", {}) else {})),
        camera=_build(Camera, data, "camera", where, mm_per_px=float, centre_px="pair", measured=bool,
                      **{k: kind for k, kind in (("px_per_mm_head", "matrix_or_empty"),
                                                 ("orientation_measured_at", str),
                                                 ("orientation_source", str),
                                                 ("roi_centre", "pair"),
                                                 ("roi_radius", float))
                         if k in data.get("camera", {})}),
        forces=_build(Forces, data, "forces", where, contact_g=float, max_force_g=float,
                      guard_trip_g=float, guard_release_g=float, jog_stop_g=float,
                      guard_drop_mm=float, contact_rise_g=float, contact_rise_s=float,
                      contact_hold_s=float, contact_verify_s=float, telemetry_max_age_s=float,
                      **{k: float for k in OPTIONAL_FORCE_KEYS if k in data.get("forces", {})}),
        calibration=_build(Calibration, data, "calibration", where, min_distance=float, scale_tol=float,
                           residual_tol=float, cone_F1="xyz_or_empty", cone_F2="xyz_or_empty",
                           cone_F3="xyz_or_empty",
                           **{k: "xy_or_empty" for k in CONE_BED_KEYS if k in data.get("calibration", {})}),
        dock=_build(Dock, data, "dock", where, pickup="xyz_or_empty", lineup_y=float, slow_mm=float,
                    fast_speed=float, slow_speed=float, settle_s=float, keepout_x="pair", park="pair",
                    measured=bool, **({"pickup_detect_g": float}
                                      if "pickup_detect_g" in data.get("dock", {}) else {})),
        focusfield=(_build(FocusFixture, data, "focusfield", where,
                          **{k: type(v) for k, v in vars(FocusFixture()).items() if k in data["focusfield"]})
                    if "focusfield" in data else FocusFixture()),
        lighting=_build(Lighting, data, "lighting", where,
                        **{k: kind for k, kind in LIGHTING_KEYS.items() if k in data.get("lighting", {})}),
    )
    _check(s, where)
    return s


def save_values(section, values, path=None, dry_run=False):
    """Change `key = value` lines of one [section] in the TOML file, keeping every comment. The new
    file is validated first; on a SettingsError nothing is written. Returns the new Settings
    (modules that copied values at import keep the old ones until the app restarts).
    dry_run: only validate (raises the same SettingsError), write nothing."""
    import re
    path = Path(path or os.environ.get(ENV_VAR) or DEFAULT_PATH)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    current, todo = None, dict(values)
    if section == "calibration":
        # a cone saved without where it lay on the plate must not keep an older plate position
        for name in ("F1", "F2", "F3"):
            if f"cone_{name}" in todo and f"cone_bed_{name}" not in todo:
                key = f"cone_bed_{name}"
                if any(re.match(rf"\s*{key}\s*=", line) for line in lines):
                    todo[key] = []
    for i, line in enumerate(lines):
        head = re.match(r"\s*\[([^\]]+)\]", line)
        if head:
            current = head.group(1).strip()
            continue
        m = re.match(r"(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)([^#\n]*?)(\s*(#.*)?)(\r?\n)?$", line)
        if current == section and m and m.group(2) in todo:
            value = todo.pop(m.group(2))
            if isinstance(value, bool):
                text = "true" if value else "false"
            elif isinstance(value, str):
                import json
                text = json.dumps(value, ensure_ascii=False)
            elif isinstance(value, (list, tuple)):
                def fmt(v):
                    if isinstance(v, (list, tuple)):
                        return "[" + ", ".join(fmt(x) for x in v) + "]"
                    return f"{float(v):.3f}"
                text = fmt(value)
            else:
                text = repr(float(value))
            lines[i] = f"{m.group(1)}{m.group(2)}{m.group(3)}{text}{m.group(5) or ''}{m.group(7) or ''}"
    optional = [k for k in todo if section == "calibration" and k in CONE_BED_KEYS]
    if optional:
        # an older file without them: add them under cone_F3
        at = next((i for i, line in enumerate(lines) if re.match(r"\s*cone_F3\s*=", line)), None)
        if at is not None:
            def fmt_xy(v):
                return "[" + ", ".join(f"{float(x):.3f}" for x in v) + "]"
            new = [f"{k} = {fmt_xy(todo.pop(k))}" + chr(10) for k in sorted(optional)]
            if not lines[at].endswith(chr(10)):
                lines[at] += chr(10)
            lines[at + 1:at + 1] = new
    if todo:
        raise SettingsError(f"{path.name}: no [{section}] {', '.join(todo)} to change")
    new_text = "".join(lines)
    try:
        data = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{path.name}: {e}") from None
    settings = parse(data, str(path))          # raises before anything is written
    if not dry_run:
        path.write_text(new_text, encoding="utf-8")
    return settings


def load(path=None):
    path = Path(path or os.environ.get(ENV_VAR) or DEFAULT_PATH)
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise SettingsError(f"Settings file {path} not found") from None
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{path.name}: {e}") from None
    return parse(data, str(path))


SETTINGS = load()
