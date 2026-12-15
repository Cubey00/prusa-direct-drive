"""run_manifest.json: a self-describing snapshot of one Measure procedure run (no Qt).

Written once into the run folder before the first movement, so a run stays interpretable after
the app settings, machine_settings.toml or calibration.json change for later runs. Anything that
is not known is stored as null (and listed under `unknown`), never guessed. No credentials: the
[prusalink] section is left out, and every key that looks like a secret (password, token, API key,
ntfy topic, ...) is dropped by `scrub` before writing.

Top level: schema_version, kind, run, software, firmware, calibration, acquisition, sensor,
plate, procedure, unknown."""
import dataclasses
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import run_folder

SCHEMA_VERSION = 2       # 2 (2026-12-14): acquisition_source, load_cell verification, camera, sensor_polymer
FILE_NAME = "run_manifest.json"
PROJECT_DIR = Path(__file__).resolve().parent.parent
LOAD_CELL_FILE = PROJECT_DIR / "calibration.json"       # strain_gauge.CALIB_FILE
GIT_TIMEOUT_S = 5
# machine_settings.toml sections that describe the calibration and the sensor ([prusalink] never)
SETTINGS_SECTIONS = ("calibration", "sensor", "camera", "lighting", "forces", "work_area", "fiducials")
SECRET_KEY = re.compile(r"pass(word|wd)?|secret|token|api[_-]?key|apikey|credential|auth|topic|cookie|session",
                        re.IGNORECASE)
# sensor / material identity typed in the Measure box (free text, "" = not entered = null)
IDENTITY_FIELDS = ("material_id", "specimen_id", "sensor_id", "notes", "sensor_polymer")


class ManifestError(OSError):
    pass


# ---------------- helpers ----------------

def jsonable(value):
    """Plain JSON values: dataclasses -> dicts, tuples -> lists, paths -> str, NaN/inf -> null."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def scrub(value):
    """`value` without any key that looks like a credential (at any depth)."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if not SECRET_KEY.search(str(k))}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def unknown_paths(value, prefix=""):
    """Dotted paths of every null in `value` (the explicit list of what is not known)."""
    out = []
    if isinstance(value, dict):
        for k, v in value.items():
            out += unknown_paths(v, f"{prefix}.{k}" if prefix else str(k))
    elif value is None and prefix:
        out.append(prefix)
    return out


def sha256_of(path):
    """sha256 hex of a file, or None when it cannot be read."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except (OSError, TypeError):
        return None


def _text(value):
    value = "" if value is None else str(value).strip()
    return value or None


# ---------------- parts ----------------

def git_info(repo=PROJECT_DIR, run=subprocess.run, timeout=GIT_TIMEOUT_S):
    """{commit, branch, dirty}; each null when git is missing, times out or this is no checkout."""
    def git(*args):
        try:
            r = run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return r.stdout.strip() if r.returncode == 0 else None
    commit = git("rev-parse", "HEAD")
    if not commit:
        return {"commit": None, "branch": None, "dirty": None}
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": commit, "branch": None if branch in (None, "HEAD") else branch,
            "dirty": None if status is None else bool(status)}


def load_cell(path=LOAD_CELL_FILE, effective_scale=None):
    """The whole calibration.json (grams = scale x tared reading) with its hash, or nulls.
    verified: the file holds a finite scale > 0 (strain_gauge.read_scale); effective_scale: the scale
    the calibrator actually used for the streamed forces (IPC force 'scale'), null when none came;
    scale_mismatch: the two differ (the forces are then not in the file's grams)."""
    from strain_gauge import read_scale
    path = Path(path)
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        content = None
    scale = content.get("scale") if isinstance(content, dict) else None
    verified, problem = read_scale(path)
    mismatch = (effective_scale is not None and verified is not None
                and not math.isclose(float(effective_scale), verified, rel_tol=1e-9))
    return {"file": str(path), "sha256": sha256_of(path), "scale": scale if isinstance(scale, (int, float)) else None,
            "verified": problem is None, "problem": problem, "effective_scale": effective_scale,
            "scale_mismatch": mismatch, "content": scrub(jsonable(content))}


def machine_settings_snapshot(settings):
    """The calibration-related sections of the effective machine settings, plus the file's hash."""
    path = getattr(settings, "path", None)
    sections = {}
    for name in SETTINGS_SECTIONS:
        section = getattr(settings, name, None)
        sections[name] = None if section is None else scrub(jsonable(section))
    return {"file": None if path is None else str(path), "sha256": None if path is None else sha256_of(path),
            "sections": sections}


def plate_snapshot(plate_path):
    """The plate 3MF and its manifest (plate_NN.json next to it), each with its sha256."""
    if not plate_path:
        return {"model": None, "model_sha256": None, "manifest": None, "manifest_sha256": None,
                "manifest_copy": None, "plate_id": None}
    model = Path(plate_path)
    manifest = model.with_suffix(".json")
    plate_id = None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        plate_id = data.get("plate") if isinstance(data, dict) else None
    except (OSError, ValueError):
        manifest_ok = False
    else:
        manifest_ok = True
    return {"model": str(model), "model_sha256": sha256_of(model),
            "manifest": str(manifest) if manifest_ok else None,
            "manifest_sha256": sha256_of(manifest) if manifest_ok else None,
            "manifest_copy": manifest.name if manifest_ok else None,     # copied into the run folder
            "plate_id": jsonable(plate_id)}


def sensor_profile(profiles):
    """The active optical sensor profile (ui/sensor_profiles.SensorProfiles, duck-typed) or nulls:
    id, name and its Focus-Field fixture, so the profile library itself is not duplicated."""
    if profiles is None:
        return {"id": None, "name": None, "fixture": None, "error": None}
    error = getattr(profiles, "error", None)
    active = None if error else getattr(profiles, "active", None)
    if active is None:
        return {"id": None, "name": None, "fixture": None, "error": _text(error)}
    return {"id": getattr(profiles, "active_id", None), "name": active.name,
            "fixture": scrub(jsonable(active.fixture)), "error": None}


def identity(fields):
    """Sensor / material identity typed by the user: "" counts as not known (null)."""
    fields = fields or {}
    return {k: _text(fields.get(k)) for k in IDENTITY_FIELDS}


# ---------------- whole manifest ----------------

def build(*, run_id, started, settings=None, plate_path=None, acquisition=None, sensor=None,
          sensor_profile=None, procedure=None, calibration_source=None, camera_orientation=None,
          firmware=None, software=None, load_cell_path=LOAD_CELL_FILE, folder_reserved=False,
          effective_scale=None):
    """The manifest dict. `started` is a datetime (naive = local time). `software` defaults to
    `git_info()`; `firmware` stays null unless given (the app does not query the printer for it).
    `folder_reserved` True: `run_id` is the name of a folder this run reserved exclusively
    (run_folder.reserve), so the id is unique among the runs in that parent folder and
    validate_run treats a different folder name as an error."""
    if started.tzinfo is None:
        started = started.astimezone()
    data = {
        "schema_version": SCHEMA_VERSION,
        "kind": "measure_procedure",
        "acquisition_source": "printer",     # Measure always runs on the calibrator (there is no simulation)
        "run": {"id": run_id, "folder_reserved": bool(folder_reserved),
                "start_local": started.isoformat(timespec="seconds"),
                "start_utc": started.astimezone(timezone.utc).isoformat(timespec="seconds")},
        "software": software if software is not None else git_info(),
        "firmware": {"version": _text(firmware)},
        "calibration": {
            "load_cell": load_cell(load_cell_path, effective_scale),
            "machine_settings": machine_settings_snapshot(settings) if settings is not None else None,
            "source": calibration_source,
            "camera_orientation": camera_orientation,
        },
        "acquisition": acquisition or {},
        "sensor": {**identity(sensor), "profile": sensor_profile},
        "plate": plate_snapshot(plate_path),
        "procedure": procedure or {},
    }
    data = scrub(jsonable(data))
    data["unknown"] = unknown_paths({k: v for k, v in data.items() if k != "unknown"})
    return data


def write(folder, manifest, plate_path=None):
    """Write `manifest` as <folder>/run_manifest.json (tmp + replace) and copy the plate manifest
    next to it. `folder` must be the run's own folder, already reserved with
    `run_folder.reserve` (it is never created here, and a manifest already in it is never
    overwritten: one folder, one run). Raises ManifestError (an OSError) with the reason when
    anything fails."""
    folder = Path(folder)
    try:
        run_folder.require(folder)
        if (folder / FILE_NAME).exists():
            raise ManifestError(f"{folder} already holds a {FILE_NAME} (another run): not overwritten")
        copy = (manifest.get("plate") or {}).get("manifest_copy")
        if plate_path and copy:
            source = Path(plate_path).with_suffix(".json")
            pending = folder / (copy + ".tmp")
            shutil.copyfile(source, pending)
            os.replace(pending, folder / copy)
        pending = folder / (FILE_NAME + ".tmp")
        pending.write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(pending, folder / FILE_NAME)
    except (OSError, ValueError) as e:
        raise ManifestError(f"Cannot write {FILE_NAME} in {folder}: {e}") from e
    return folder / FILE_NAME


def reference():
    """What procedure.json says about the manifest."""
    return {"file": FILE_NAME, "schema_version": SCHEMA_VERSION}
