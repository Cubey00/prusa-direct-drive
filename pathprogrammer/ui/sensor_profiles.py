"""The local profile library shared by both Focus-Field tabs and the Camera XY tab."""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import math
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QLockFile, QStandardPaths, Signal

from focusfield.calibration import validate_reference
from focusfield.config import Recipe, centered_scan_bounds, nominal_on_grid
from focusfield.data import atomic_json
from machine_settings import FocusFixture, check_focus_fixture


MACHINE_SETTINGS_LABEL = "Machine settings"
# FocusFixture fields added after profiles were first saved: a profile without one takes the
# machine settings' value (lens_calibration_record, 2026-12-09), so older profiles still load.
LATER_FIXTURE_FIELDS = ("lens_calibration_record",)


@dataclass(frozen=True)
class SweepDefaults:
    nominal_wd_mm: float
    step_mm: float
    half_span_mm: float
    manual_bounds: bool
    wd_start_mm: float
    wd_end_mm: float

    def __post_init__(self):
        if type(self.manual_bounds) is not bool:
            raise ValueError("Invalid sweep bounds mode")
        numbers = (self.nominal_wd_mm, self.step_mm, self.half_span_mm,
                   self.wd_start_mm, self.wd_end_mm)
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in numbers):
            raise ValueError("Sweep distances must be finite numbers")
        if not (0.002 <= self.half_span_mm <= 250 and 0.001 <= self.step_mm <= 10
                and all(0.1 <= value <= 500 for value in
                        (self.nominal_wd_mm, self.wd_start_mm, self.wd_end_mm))):
            raise ValueError("Sweep defaults exceed the Focus-Field input limits")
        lo, hi = self.wd_start_mm, self.wd_end_mm
        if not self.manual_bounds:
            lo, hi = centered_scan_bounds(self.nominal_wd_mm, self.half_span_mm, self.step_mm)
        Recipe(wd_start_mm=lo, wd_end_mm=hi, step_mm=self.step_mm, nominal_wd_mm=self.nominal_wd_mm,
               separate_nominal_plane_required=not nominal_on_grid(lo, hi, self.step_mm, self.nominal_wd_mm))


@dataclass(frozen=True)
class CameraXYDefaults:
    """The Camera XY (repeatability) values that belong to a sensor/camera mount. An offset is the
    commanded head XY minus the bed XY the camera then looks at."""
    first_offset: tuple
    first_z: float
    clearance_z: float
    assembled_offset: tuple | None = None       # A-D only: the camera inside the sensor assembly
    assembled_z: float | None = None
    auto_light: bool = True
    exposure_us: float = 10000.0
    gain: float = 1.0

    def __post_init__(self):
        for name in ("first_offset", "assembled_offset"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, (list, tuple)) or len(value) != 2:
                    raise ValueError("Invalid Camera XY offset")
                object.__setattr__(self, name, tuple(value))
        numbers = [*self.first_offset, self.first_z, self.clearance_z, self.exposure_us, self.gain,
                   *(self.assembled_offset or ()), *(() if self.assembled_z is None else (self.assembled_z,))]
        if (type(self.auto_light) is not bool
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in numbers)):
            raise ValueError("Camera XY values must be finite numbers")
        if (not 0 < self.first_z <= self.clearance_z or self.exposure_us <= 0 or self.gain < 0
                or (self.assembled_z is not None and not 0 < self.assembled_z <= self.clearance_z)):
            raise ValueError("The measurement Z must be positive and no higher than the clearance Z")


@dataclass(frozen=True)
class SensorProfile:
    name: str
    fixture: FocusFixture
    sweep: SweepDefaults
    camera_xy: CameraXYDefaults | None = None   # None: never saved from the Camera XY tab


class SensorProfiles(QObject):
    changed = Signal(bool)  # whether to restore the saved sweep defaults

    def __init__(self, machine_path, *, directory=None):
        super().__init__()
        if directory is None:
            base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericConfigLocation)
            directory = Path(base) / "TUDelft" / "pathprogrammer" / "focusfield"
        machine_key = sha256(str(Path(machine_path).resolve()).encode("utf-8")).hexdigest()
        self.directory = Path(directory) / machine_key
        self.path = self.directory / "profiles.json"
        self.entries = {}
        self.active_id = None
        self.draft = None
        self.error = None
        try:
            self._saved = self._read()
            self.active_id = self._saved["active"]
            field_defaults = asdict(FocusFixture())
            later = {}
            if any(key not in entry["fixture"] for entry in self._saved["profiles"].values()
                   for key in LATER_FIXTURE_FIELDS):
                from machine_settings import load as load_settings
                machine = load_settings(machine_path).focusfield
                later = {key: getattr(machine, key) for key in LATER_FIXTURE_FIELDS}
            names = {MACHINE_SETTINGS_LABEL.casefold()}
            for key, entry in self._saved["profiles"].items():
                name = entry["name"]
                if not isinstance(name, str) or not name.strip() or name.casefold() in names:
                    raise ValueError("Invalid or duplicate sensor profile name")
                names.add(name.casefold())
                values = {**later, **entry["fixture"]}
                if (values.keys() != field_defaults.keys()
                        or any(type(values[k]) not in ((int, float) if type(v) is float else (type(v),))
                               for k, v in field_defaults.items())):
                    raise ValueError("Invalid optical fixture settings")
                reference_path = self._reference_path(values["calibration_id"])
                fixture = FocusFixture(**{**values, "wd_reference_record": str(reference_path)})
                camera_xy = entry.get("camera_xy")
                self.entries[key] = SensorProfile(name, fixture, SweepDefaults(**entry["sweep"]),
                                                  CameraXYDefaults(**camera_xy) if camera_xy else None)
            if self.active_id is not None and self.active_id not in self.entries:
                raise ValueError("The selected sensor profile is missing")
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            self.entries.clear()
            self.active_id = None
            self.error = f"Cannot load sensor profiles: {exc}"

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(version=1, active=None, profiles={})
        if data["version"] != 1:
            raise ValueError("Unsupported sensor profile file version")
        return data

    @property
    def active(self):
        return self.entries.get(self.active_id)

    def resolve(self, settings):
        if self.error:
            raise ValueError(self.error)
        if self.active is None:
            return settings
        fixture = self.draft or self.active.fixture
        check_focus_fixture(fixture, settings.printer.z_max, self.path)
        return replace(settings, focusfield=fixture)

    def stage(self, fixture):
        self.draft = fixture if fixture != self.active.fixture else None
        self.changed.emit(False)
        return fixture

    def _reference_path(self, calibration_id):
        name = sha256(calibration_id.encode("utf-8")).hexdigest()
        return self.directory / "references" / f"{name}.json"

    def reference_copy(self, record):
        path = self._reference_path(record["calibration_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(path) + ".lock")
        if not lock.tryLock(0):
            raise ValueError("The working-distance record is being saved by another instance.")
        try:
            if path.exists():
                if json.loads(path.read_text(encoding="utf-8")) != record:
                    raise ValueError("The calibration ID already belongs to a different WD reference")
            else:
                atomic_json(path, record)
        finally:
            lock.unlock()
        return str(path)

    def _commit(self, key, profile=None):
        if self.error:
            raise ValueError(self.error)
        self.directory.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(0):
            raise ValueError("Sensor profiles are being saved by another instance.")
        try:
            if self._read() != self._saved:
                raise ValueError("Sensor profiles changed in another instance. Reopen the app to reload them.")
            entries = self._saved["profiles"].copy()
            if profile:
                data = asdict(profile)
                # The reference belongs to this library and is looked up by calibration ID.
                data["fixture"]["wd_reference_record"] = ""
                entries[key] = data
            # As read back from disk (tuples become lists): _read() is compared with it.
            saved = json.loads(json.dumps(dict(version=1, active=key, profiles=entries)))
            atomic_json(self.path, saved)
            self._saved = saved
        finally:
            lock.unlock()

    def select(self, key):
        if key == self.active_id:
            return
        if key is not None and key not in self.entries:
            raise ValueError("Unknown sensor profile")
        self._commit(key)
        self.active_id, self.draft = key, None
        self.changed.emit(True)

    def save_camera_xy(self, camera_xy):
        """Store the Camera XY values in the selected profile; the rest of it (and an unsaved
        Focus-Field draft) stays as it is."""
        if self.active is None:
            raise ValueError("Choose a sensor profile first")
        profile = replace(self.active, camera_xy=camera_xy)
        self._commit(self.active_id, profile)
        self.entries[self.active_id] = profile
        self.changed.emit(False)
        return profile

    def save(self, name, fixture, sweep, printer_z_max, *, update=False, camera_xy=None):
        name = name.strip()
        key = self.active_id if update else uuid4().hex
        if not name or (update and key is None):
            raise ValueError("Choose a sensor profile name")
        taken_names = {profile.name.casefold() for k, profile in self.entries.items() if k != key}
        if name.casefold() in taken_names | {MACHINE_SETTINGS_LABEL.casefold()}:
            raise ValueError("This sensor profile name is already in use")
        check_focus_fixture(fixture, printer_z_max, self.path)
        reference = validate_reference(fixture)
        fixture = replace(fixture, wd_reference_record=self.reference_copy(reference))
        if camera_xy is None and self.active is not None:
            camera_xy = self.active.camera_xy       # an update or a copy from a Focus-Field tab
        profile = SensorProfile(name, fixture, sweep, camera_xy)
        self._commit(key, profile)
        self.entries[key] = profile
        self.active_id, self.draft = key, None
        self.changed.emit(True)
        return profile
