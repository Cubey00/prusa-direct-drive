"""Check a saved run folder without the printer: `python -m pathprogrammer.validate_run <run folder> [--json]`.

Works on both kinds of run folder:
  * a Measure procedure folder (<photo folder>/<date_time>/: procedure.json, measurements.csv,
    run_manifest.json, the photos), and
  * a point-executor run folder (<runs folder>/<run name>/: run_log.json, images.json, images/).

Read only: it never changes, moves or repairs anything. Pure Python (no Qt, no camera, no astropy:
FITS photos are checked by their header cards only). Exit code 0 = no errors (warnings allowed),
1 = errors found, 2 = the folder cannot be checked at all (not found / not a run folder).

Errors are problems that make (part of) the data unusable or misleading: unreadable/non-standard
JSON, missing keys, a referenced image that is missing, empty or not a TIFF/FITS, duplicate image
names, a manifest hash that does not match, non-finite numbers, a force without a unit or reason,
counts or CSV rows that disagree with the JSON, a run that never finished, a run id that differs
from the folder name of a run that reserved its folder (run_folder.py). Warnings are things to
know before using the data: a run that ended early (partial/aborted/failed), invalid images
that are correctly marked as such, files from before this check existed, images in the folder that
no record mentions. Force labels are not judged (the research group does that from the photos'
acquisition records and the parts' force traces); a force trace is checked for its shape only."""
import argparse
import csv
import hashlib
import json
import math
import sys
from pathlib import Path

from . import indentation, run_status

PROCEDURE = "procedure.json"
MANIFEST = "run_manifest.json"
RUN_LOG = "run_log.json"
IMAGES = "images.json"
MANIFEST_SCHEMA_VERSIONS = (1, 2)
IMAGE_SUFFIXES = (".tif", ".tiff", ".fits", ".fit")
PROCEDURE_KEYS = ("start", "end", "result", "points", "photos", "max_force_g", "step_mm", "steps_per_part")
PROCEDURE_PHOTO_KEYS = ("file", "point", "indentation_mm", "force_g")
MANIFEST_KEYS = ("schema_version", "kind", "run", "software", "calibration", "acquisition", "sensor", "plate")
RUN_LOG_KEYS = ("started", "program", "points", "outcome")
IMAGES_KEYS = ("images",)
EXECUTOR_IMAGE_KEYS = ("file", "point", "increment", "target", "unit", "force_g")
FORCE_TOLERANCE_G = 0.051          # measurements.csv rounds force to 0.1 g
DEPTH_TOLERANCE_MM = 0.0006        # ... and indentation to 0.001 mm


class Report:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.kind = None
        self.errors, self.warnings = [], []
        self.summary = {}

    def error(self, where, text):
        self.errors.append({"where": where, "message": text})

    def warn(self, where, text):
        self.warnings.append({"where": where, "message": text})

    @property
    def ok(self):
        return not self.errors

    def to_dict(self):
        return {"folder": str(self.folder), "kind": self.kind, "ok": self.ok, "summary": self.summary,
                "errors": self.errors, "warnings": self.warnings}

    def text(self):
        lines = [f"Run folder: {self.folder}", f"Kind: {self.kind or 'unknown'}"]
        for k, v in self.summary.items():
            lines.append(f"  {k}: {v}")
        lines.append(f"{len(self.errors)} error(s), {len(self.warnings)} warning(s)")
        lines += [f"ERROR   {e['where']}: {e['message']}" for e in self.errors]
        lines += [f"WARNING {w['where']}: {w['message']}" for w in self.warnings]
        lines.append("RESULT: " + ("OK" if self.ok else "ERRORS FOUND"))
        return "\n".join(lines)


# ---------------- helpers ----------------

class _NonStandard(ValueError):
    pass


def _reject_constant(name):
    raise _NonStandard(name)


def load_json(path, report):
    """The parsed JSON (or None). Strict: NaN/Infinity are reported as errors (not standard JSON);
    such a file is then read leniently so the other checks still run."""
    where = path.name
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        report.error(where, f"cannot be read: {e}")
        return None
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except _NonStandard as e:
        report.error(where, f"contains {e}, which is not valid JSON (a number that is not finite)")
    except ValueError as e:
        report.error(where, f"is not valid JSON: {e}")
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def non_finite(value, prefix=""):
    """Dotted paths of every NaN/inf number in a parsed JSON value."""
    out = []
    if isinstance(value, dict):
        for k, v in value.items():
            out += non_finite(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out += non_finite(v, f"{prefix}[{i}]")
    elif isinstance(value, float) and not math.isfinite(value):
        out.append(prefix or "(value)")
    return out


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def image_problem(path):
    """Why the image file is not usable (None when its header looks right). TIFF: byte order mark
    and magic 42 (43 = BigTIFF); FITS: the first card is SIMPLE = T and the size is a whole number
    of 2880-byte blocks."""
    try:
        size = path.stat().st_size
    except OSError:
        return "missing"
    if size <= 0:
        return "empty"
    try:
        with open(path, "rb") as f:
            head = f.read(80)
    except OSError as e:
        return f"cannot be read ({e})"
    suffix = path.suffix.lower()
    if suffix in (".tif", ".tiff"):
        if head[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            return "not a TIFF file (bad header)"
    elif suffix in (".fits", ".fit"):
        if not (head.startswith(b"SIMPLE  =") and head[10:30].strip() == b"T"):
            return "not a FITS file (first card is not SIMPLE = T)"
        if size % 2880:
            return f"truncated FITS file ({size} bytes is not a multiple of 2880)"
    return None


def _missing_keys(data, keys):
    return [k for k in keys if k not in data]


def _check_finite(data, name, report):
    for where in non_finite(data):
        report.error(name, f"{where} is not a finite number")


def _check_status(status, name, report, legacy_hint):
    if status is None:
        report.warn(name, f"no 'status' (written before the integrity check existed); {legacy_hint}")
        return
    if status not in run_status.STATUSES:
        report.error(name, f"unknown status {status!r} (expected one of {', '.join(run_status.STATUSES)})")
    elif status == "running":
        report.error(name, "status is 'running': the run never finished (interrupted: crash, power "
                           "loss or the app was closed). The data up to that point are kept, but the run "
                           "is incomplete.")
    elif status != "complete":
        report.warn(name, f"the run ended with status '{status}': not every planned measurement is there")


def _check_images(entries, folder, report, where, base=""):
    """Unique names, existence and header of every image entry (dicts with 'file').
    Returns (number of entries checked, number whose file is fine)."""
    seen, fine = {}, 0
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not e.get("file"):
            report.error(where, f"entry {i} has no 'file'")
            continue
        name = str(e["file"])
        if name in seen:
            report.error(where, f"duplicate image {name} (entries {seen[name]} and {i})")
        seen.setdefault(name, i)
        valid = e.get("valid", True)
        problem = image_problem(folder / base / name)
        if valid is False:
            if not e.get("invalid_reason"):
                report.error(where, f"{name} is marked invalid without an invalid_reason")
            if problem is None:
                report.warn(where, f"{name} is marked invalid ({e.get('invalid_reason')}) but a readable file exists")
            continue
        if problem:
            report.error(where, f"{name}: {problem}" + (" but it is listed as a valid image" if valid else ""))
        else:
            fine += 1
    ids = [e.get("image_id") for e in entries if isinstance(e, dict) and e.get("image_id") is not None]
    for dup in sorted({x for x in ids if ids.count(x) > 1}, key=str):
        report.error(where, f"duplicate image_id {dup}")
    return len(seen), fine


def _check_run_id(run_id, reserved, folder, where, report):
    """The run id must be the folder name. Runs whose folder was reserved exclusively
    (run_folder.reserve: run_manifest.json `run.folder_reserved`, the executor's `run_id`) got that
    guarantee at the start, so a difference is an error: the folder was renamed, or another run
    wrote here. Older runs (no reservation) only get a warning."""
    if not run_id or run_id == folder.name:
        return
    text = f"run id {run_id!r} differs from the folder name {folder.name!r}"
    if reserved:
        report.error(where, f"{text}: the run reserved a folder by that name, so this folder was renamed or "
                            "holds another run's file (rename it back to its run id)")
    else:
        report.warn(where, f"{text} (renamed or copied folder?)")


# ---------------- run_manifest.json ----------------

def check_manifest(folder, report):
    path = folder / MANIFEST
    if not path.exists():
        return None
    data = load_json(path, report)
    if not isinstance(data, dict):
        if data is not None:
            report.error(MANIFEST, "is not a JSON object")
        return None
    _check_finite(data, MANIFEST, report)
    missing = _missing_keys(data, MANIFEST_KEYS)
    if missing:
        report.error(MANIFEST, f"missing keys: {', '.join(missing)}")
    version = data.get("schema_version")
    if version not in MANIFEST_SCHEMA_VERSIONS:
        report.error(MANIFEST, f"schema_version {version!r} is not one this checker knows "
                               f"({', '.join(map(str, MANIFEST_SCHEMA_VERSIONS))})")
    run = data.get("run") or {}
    _check_run_id(run.get("id"), bool(run.get("folder_reserved")), folder, MANIFEST, report)
    plate = data.get("plate") or {}
    copy = plate.get("manifest_copy")
    if copy:
        copied = folder / copy
        if not copied.exists():
            report.error(MANIFEST, f"the copied plate manifest {copy} is missing from the run folder")
        elif plate.get("manifest_sha256"):
            if sha256_of(copied) != plate["manifest_sha256"]:
                report.error(MANIFEST, f"{copy} does not match the manifest_sha256 recorded at the start")
    elif plate.get("model"):
        report.warn(MANIFEST, "no copy of the plate manifest in the run folder")
    if plate.get("model") and plate.get("model_sha256"):
        model = Path(plate["model"])
        if not model.exists():
            report.warn(MANIFEST, f"plate model {model} is not on this computer: its hash is not checked")
        elif sha256_of(model) != plate["model_sha256"]:
            report.error(MANIFEST, f"plate model {model} has changed since the run (sha256 differs)")
    report.summary["manifest_schema_version"] = version
    return data


# ---------------- Measure procedure ----------------

def _csv_rows(path, report):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f, delimiter=";"))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        report.error(path.name, f"cannot be read: {e}")
        return None
    if not rows:
        report.error(path.name, "is empty (no header)")
        return None
    header, body = rows[0], rows[1:]
    if header[:5] != run_status.CSV_HEADER[:5]:
        report.error(path.name, f"unexpected header {header}")
        return None
    out = []
    for n, row in enumerate(body, start=2):
        if len(row) != len(header):
            report.error(path.name, f"line {n} has {len(row)} columns, the header {len(header)}")
            continue
        out.append(dict(zip(header, row)))
    return out


def _float(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _check_attempts(photos, failed, report):
    """attempt_id (since 2026-12-14) is unique over photos and failed_photos of the run."""
    seen = {}
    for p in list(photos) + list(failed):
        if isinstance(p, dict) and p.get("attempt_id") is not None:
            if p["attempt_id"] in seen:
                report.error(PROCEDURE, f"attempt_id {p['attempt_id']} is used by {seen[p['attempt_id']]} "
                                        f"and {p.get('file')}")
            seen[p["attempt_id"]] = p.get("file")


def _check_csv(folder, photos, report, new_format):
    path = folder / run_status.CSV_NAME
    if not path.exists():
        if photos:
            (report.error if new_format else report.warn)(path.name, "is missing although the run has photos")
        return
    rows = _csv_rows(path, report)
    if rows is None:
        return
    by_file = {}
    for r in rows:
        if r["file"] in by_file:
            report.error(path.name, f"{r['file']} is listed twice")
        by_file[r["file"]] = r
    json_files = {str(p.get("file")) for p in photos if isinstance(p, dict)}
    for name in sorted(set(by_file) - json_files):
        report.error(path.name, f"{name} is in {path.name} but not among the photos in {PROCEDURE}")
    for name in sorted(json_files - set(by_file)):
        report.error(path.name, f"{name} is in {PROCEDURE} but not in {path.name}")
    for p in photos:
        r = by_file.get(str(p.get("file")))
        if r is None:
            continue
        depth, d = p.get("indentation_mm"), _float(r.get("indentation_mm"))
        if run_status.finite(depth) and (d is None or abs(d - depth) > DEPTH_TOLERANCE_MM):
            report.error(path.name, f"{r['file']}: indentation {r.get('indentation_mm')!r} differs from "
                                    f"{PROCEDURE} ({depth})")
        if depth is None and d is not None:
            report.error(path.name, f"{r['file']}: has an indentation although {PROCEDURE} has none")
        # older runs left the force cell empty when the software judged the label invalid
        f_csv = _float(r.get("force_g"))
        judged = "label_valid" in r
        if run_status.finite(p.get("force_g")) and (f_csv is None and not judged or f_csv is not None
                                                    and abs(f_csv - p["force_g"]) > FORCE_TOLERANCE_G):
            report.error(path.name, f"{r['file']}: force {r.get('force_g')!r} differs from {PROCEDURE} "
                                    f"({p['force_g']})")
        if not run_status.finite(p.get("force_g")) and f_csv is not None:
            report.error(path.name, f"{r['file']}: has a force although {PROCEDURE} has none")
        if "valid" in r and r["valid"] != ("1" if p.get("valid", True) else "0"):
            report.error(path.name, f"{r['file']}: valid {r['valid']} disagrees with {PROCEDURE}")


def _check_staged(photo, name, report):
    """A staged photo's correction moves (optional keys: older runs have none)."""
    moves, reason = photo.get("staged_moves"), photo.get("staged_stop_reason")
    if reason is not None and reason not in indentation.STOP_REASONS:
        report.error(PROCEDURE, f"{name}: staged_stop_reason {reason!r} is not one of {indentation.STOP_REASONS}")
    if moves is None:
        return
    if not isinstance(moves, list) or not all(isinstance(m, dict) for m in moves):
        report.error(PROCEDURE, f"{name}: staged_moves is not a list of moves")
        return
    if len(moves) > 1 + indentation.MAX_CORRECTIONS:
        report.error(PROCEDURE, f"{name}: {len(moves)} staged moves (at most {1 + indentation.MAX_CORRECTIONS})")
    for n, m in enumerate(moves, 1):
        for k in indentation.MOVE_NUMBERS:
            if m.get(k) is not None and not run_status.finite(m[k]):
                report.error(PROCEDURE, f"{name}: staged move {n} {k} = {m[k]!r} is not a number")
    if reason is None:
        report.warn(PROCEDURE, f"{name}: staged_moves without staged_stop_reason")


def check_procedure(folder, report):
    report.kind = "measure_procedure"
    data = load_json(folder / PROCEDURE, report)
    if not isinstance(data, dict):
        if data is not None:
            report.error(PROCEDURE, "is not a JSON object")
        return
    _check_finite(data, PROCEDURE, report)
    missing = _missing_keys(data, PROCEDURE_KEYS)
    if missing:
        report.error(PROCEDURE, f"missing keys: {', '.join(missing)}")
    photos = data.get("photos") if isinstance(data.get("photos"), list) else []
    failed = data.get("failed_photos") if isinstance(data.get("failed_photos"), list) else []
    points = data.get("points") if isinstance(data.get("points"), list) else []
    new_format = "status" in data
    status = data.get("status")
    _check_status(status, PROCEDURE, report, f"its end was: {data.get('result')!r}")

    # every image: unique, on disk, a real TIFF/FITS; the failed ones invalid with a reason
    _check_images(photos + failed, folder, report, PROCEDURE)
    for p in failed:
        if isinstance(p, dict) and p.get("valid") is not False:
            report.error(PROCEDURE, f"failed photo {p.get('file')} is not marked valid: false")
    for p in photos:
        if not isinstance(p, dict):
            report.error(PROCEDURE, "a photo record is not an object")
            continue
        name = p.get("file")
        for k in PROCEDURE_PHOTO_KEYS:
            if k not in p:
                report.error(PROCEDURE, f"{name}: missing '{k}'")
        if p.get("force_g") is None and not p.get("force_stale"):
            report.error(PROCEDURE, f"{name}: force_g is null without force_stale and a force_note")
        for k in ("indentation_mm", "z_travel_mm", "target_indentation_mm", "contact_force_g",
                  "head_x", "head_y", "head_z", "contact_z", "bed_x", "bed_y"):
            if p.get(k) is not None and not run_status.finite(p[k]):
                report.error(PROCEDURE, f"{name}: {k} = {p[k]!r} is not a number")
        _check_staged(p, name, report)
    # per-point photo counts agree with the photo records
    per_point = {}
    for p in photos:
        if isinstance(p, dict):
            per_point[p.get("point")] = per_point.get(p.get("point"), 0) + 1
    for r in points:
        if isinstance(r, dict) and isinstance(r.get("photos"), int) and r["photos"] != per_point.get(r.get("point"), 0):
            report.error(PROCEDURE, f"point {r.get('point')} says {r['photos']} photos, "
                                    f"{per_point.get(r.get('point'), 0)} photo records")
        if isinstance(r, dict) and r.get("result") == "started" and status not in (None, "running"):
            report.warn(PROCEDURE, f"point {r.get('point')} was started but has no result (the run ended there)")
    # the counts written next to the status
    c = run_status.counts(photos, failed)
    for k, v in c.items():
        if k in data and data[k] != v:
            report.error(PROCEDURE, f"{k} is {data[k]} but the records give {v}")
    if status == "complete":
        expected = run_status.final_status(data.get("result"), "ok", points, photos, failed, data.get("log_error"))
        if expected != "complete":
            report.error(PROCEDURE, f"status is 'complete' but the records say '{expected}'")
        if (data.get("acquisition_schema") or 0) >= 2:        # traces exist since acquisition schema 2
            lacking = run_status.missing_traces(points)
            if lacking:
                report.error(PROCEDURE, "status is 'complete' but point(s) "
                             + ", ".join(str(r.get("point")) for r in lacking) + " have no force_trace")
    if status == "running" and data.get("finishing"):
        report.warn(PROCEDURE, "the run ended its measuring but was interrupted while finishing "
                               "(retract / final force traces / final write)")
    if data.get("log_error"):
        report.error(PROCEDURE, f"a log write failed during the run: {data['log_error']}")
    if c["photos_invalid"]:
        report.warn(PROCEDURE, f"{c['photos_invalid']} photo(s) were not saved (listed under failed_photos)")
    _check_force_traces(points, report)
    _check_attempts(photos, failed, report)
    _check_csv(folder, photos, report, new_format)
    late = data.get("late_photos") if isinstance(data.get("late_photos"), list) else []
    if late:
        report.warn(PROCEDURE, f"{len(late)} photo(s) were saved after the run ended (late_photos): kept for "
                               "review, not part of the run's data")
    referenced = {str(p.get("file")) for p in photos + failed + late if isinstance(p, dict)}
    extra = sorted(f.name for f in folder.iterdir()
                   if f.is_file() and f.suffix.lower() in IMAGE_SUFFIXES and f.name not in referenced)
    if extra:
        report.warn(PROCEDURE, f"{len(extra)} image file(s) in the folder are in no record: {', '.join(extra[:5])}"
                               + (" ..." if len(extra) > 5 else ""))
    report.summary.update(status=status, result=data.get("result"), points=len(points), **c)


def _check_force_traces(points, report):
    """points[].force_trace (MainWindow._procedure_trace): columns, finite rows, times in order."""
    for r in points:
        tr = r.get("force_trace") if isinstance(r, dict) else None
        if tr is None:
            continue
        where = f"point {r.get('point')} force_trace"
        if not isinstance(tr, dict) or not isinstance(tr.get("samples"), list) or not isinstance(tr.get("columns"), list):
            report.error(PROCEDURE, f"{where}: needs 'columns' and 'samples' lists")
            continue
        n, last = len(tr["columns"]), None
        for row in tr["samples"]:
            if not (isinstance(row, list) and len(row) == n and all(run_status.finite(v) for v in row)):
                report.error(PROCEDURE, f"{where}: a sample is not {n} finite numbers: {row!r}")
                break
            if last is not None and row[0] < last:
                report.error(PROCEDURE, f"{where}: sample times go backwards")
                break
            last = row[0]
        if tr.get("n") is not None and tr["n"] != len(tr["samples"]):
            report.error(PROCEDURE, f"{where}: n is {tr['n']} but there are {len(tr['samples'])} samples")


# ---------------- point executor ----------------

def _check_targets(pt, status, report):
    """run_log.json points[].targets (touch.TARGET_OUTCOMES): one entry per planned image target,
    reconciled with the plan and the images. Older runs have no targets: nothing to check."""
    targets = pt.get("targets")
    if targets is None:
        return
    where = f"point {pt.get('index')}"
    if not isinstance(targets, list):
        report.error(RUN_LOG, f"{where}: targets is not a list")
        return
    planned = pt.get("targets_planned")
    if isinstance(planned, int) and planned != len(targets):
        report.error(RUN_LOG, f"{where}: {planned} image targets planned but {len(targets)} accounted for")
    imaged = sum(1 for t in targets if isinstance(t, dict) and t.get("image"))
    if imaged != len(pt.get("images") or []) and pt.get("status") == "ok":
        report.error(RUN_LOG, f"{where}: {imaged} targets say imaged but the point lists "
                              f"{len(pt.get('images') or [])} images")
    missed = [t for t in targets if isinstance(t, dict) and t.get("outcome") != "captured"]
    if missed:
        text = ", ".join(f"{t.get('requested')} {t.get('unit', '')} {t.get('outcome')}".replace("  ", " ")
                         for t in missed[:5])
        if status == "complete":
            report.error(RUN_LOG, f"status is 'complete' but {where} has {len(missed)} target(s) not "
                                  f"captured at the target: {text}")
        else:
            report.warn(RUN_LOG, f"{where}: {len(missed)} image target(s) not captured at the target: {text}")


def check_executor(folder, report):
    report.kind = "executor_run"
    log = load_json(folder / RUN_LOG, report) if (folder / RUN_LOG).exists() else None
    if not (folder / RUN_LOG).exists():
        report.error(RUN_LOG, "is missing")
    index = load_json(folder / IMAGES, report) if (folder / IMAGES).exists() else None
    if not (folder / IMAGES).exists():
        report.error(IMAGES, "is missing")
    images = []
    if isinstance(index, dict):
        _check_finite(index, IMAGES, report)
        _check_run_id(index.get("run_id"), "run_id" in index, folder, IMAGES, report)
        missing = _missing_keys(index, IMAGES_KEYS)
        if missing:
            report.error(IMAGES, f"missing keys: {', '.join(missing)}")
        images = index.get("images") if isinstance(index.get("images"), list) else []
        for e in images:
            if not isinstance(e, dict):
                continue
            absent = [k for k in EXECUTOR_IMAGE_KEYS if k not in e]
            if absent:
                report.error(IMAGES, f"{e.get('file')}: missing {', '.join(absent)}")
            if e.get("target") is not None and not e.get("unit"):
                report.error(IMAGES, f"{e.get('file')}: target without a unit")
            if e.get("force_g") is not None and not run_status.finite(e.get("force_g")):
                report.error(IMAGES, f"{e.get('file')}: force_g {e.get('force_g')!r} is not a number")
        _check_images(images, folder, report, IMAGES)
    elif index is not None:
        report.error(IMAGES, "is not a JSON object")
    invalid = [e for e in images if isinstance(e, dict) and e.get("valid") is False]
    status = None
    if isinstance(log, dict):
        _check_finite(log, RUN_LOG, report)
        missing = _missing_keys(log, RUN_LOG_KEYS)
        if missing:
            report.error(RUN_LOG, f"missing keys: {', '.join(missing)}")
        status = log.get("status")
        _check_run_id(log.get("run_id"), "run_id" in log, folder, RUN_LOG, report)
        source = log.get("acquisition_source")
        if source == "simulated":
            report.warn(RUN_LOG, "SIMULATED run (acquisition_source 'simulated'): synthetic images and "
                                 "made-up forces; not measurement data")
        elif source != "printer":
            report.warn(RUN_LOG, f"origin unknown (acquisition_source {source!r}; runs before 2026-12-14 "
                                 "do not say): physical or simulated cannot be told from the folder")
        if isinstance(index, dict) and "acquisition_source" in index and index["acquisition_source"] != source:
            report.error(IMAGES, f"acquisition_source {index['acquisition_source']!r} differs from "
                                 f"{RUN_LOG}'s {source!r}")
        if log.get("outcome") is None:
            report.error(RUN_LOG, "outcome is null: the run never finished (interrupted)")
        elif status is None:
            report.warn(RUN_LOG, f"no 'status' (written before the integrity check existed); "
                                 f"outcome {log.get('outcome')!r}")
            if log.get("outcome") != "completed":
                report.warn(RUN_LOG, f"the run ended with outcome '{log.get('outcome')}': {log.get('message', '')}")
        else:
            _check_status(status, RUN_LOG, report, "")
        if status == "complete" and invalid:
            report.error(RUN_LOG, f"status is 'complete' but {len(invalid)} image(s) are invalid")
        if "images_invalid" in log and log["images_invalid"] != len(invalid):
            report.error(RUN_LOG, f"images_invalid is {log['images_invalid']} but images.json marks {len(invalid)}")
        listed = {str(e.get("file")) for e in images if isinstance(e, dict)}
        for pt in log.get("points") or []:
            if not isinstance(pt, dict):
                continue
            for name in pt.get("images") or []:
                if name not in listed:
                    report.error(RUN_LOG, f"point {pt.get('index')} refers to {name}, which is not in {IMAGES}")
            _check_targets(pt, status, report)
    elif log is not None:
        report.error(RUN_LOG, "is not a JSON object")
    if invalid:
        report.warn(IMAGES, f"{len(invalid)} image(s) are marked invalid (not saved)")
    img_dir = folder / "images"
    if img_dir.is_dir():
        listed = {Path(str(e.get("file"))).name for e in images if isinstance(e, dict)}
        extra = sorted(f.name for f in img_dir.iterdir() if f.suffix.lower() in IMAGE_SUFFIXES and f.name not in listed)
        if extra:
            report.warn(IMAGES, f"{len(extra)} image file(s) in images/ are in no record: {', '.join(extra[:5])}")
    report.summary.update(status=status, outcome=(log or {}).get("outcome") if isinstance(log, dict) else None,
                          images=len(images), images_valid=len(images) - len(invalid), images_invalid=len(invalid))


# ---------------- entry ----------------

# ---------------- --strict: is the folder fit for analysis? ----------------

def decode_problem(path):
    """Why the image's pixel data cannot be decoded (None when it can). TIFF with tifffile, FITS with
    astropy; 'not decoded (...)' when the library is not installed."""
    suffix = path.suffix.lower()
    try:
        if suffix in (".tif", ".tiff"):
            import logging
            import tifffile
            logging.getLogger("tifffile").setLevel(logging.ERROR)    # its own warnings: the answer is ours
            data = tifffile.imread(path)
        elif suffix in (".fits", ".fit"):
            from astropy.io import fits
            with fits.open(path, memmap=False) as hdul:
                data = hdul[0].data
        else:
            return None
    except ImportError as e:
        return f"not decoded ({e.name} is not installed)"
    except Exception as e:          # noqa: BLE001  any decoder failure is the answer
        return f"pixel data cannot be decoded ({type(e).__name__}: {e})"
    if data is None or getattr(data, "size", 0) == 0:
        return "pixel data cannot be decoded (no image data in the file)"
    return None


def _image_files(folder, report):
    if report.kind == "measure_procedure":
        data = _quiet_json(folder / PROCEDURE) or {}
        return [folder / str(p.get("file")) for p in data.get("photos") or [] if isinstance(p, dict)]
    index = _quiet_json(folder / IMAGES) or {}
    return [folder / str(e.get("file")) for e in index.get("images") or []
            if isinstance(e, dict) and e.get("valid") is not False]


def _quiet_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def strict_checks(folder, report):
    """Extra checks before the data are analysed (python -m pathprogrammer.validate_run --strict):
    the default check stays light and accepts older folders; this one asks whether every planned
    measurement is accounted for and readable. Errors here mean: do not analyse without a look."""
    where = "strict"
    manifest = _quiet_json(folder / MANIFEST)
    if report.kind == "measure_procedure":
        data = _quiet_json(folder / PROCEDURE) or {}
        if not (folder / MANIFEST).exists():
            report.error(where, f"no {MANIFEST}: settings, calibration and identity of this run are unknown")
        points = [r for r in data.get("points") or [] if isinstance(r, dict)]
        planned = ((manifest or {}).get("procedure") or {}).get("points_planned")
        if isinstance(planned, int) and planned != len(points):
            report.error(where, f"{planned} parts planned but {len(points)} have a record")
        for r in points:
            skipped = r in run_status.skipped(points)
            if skipped or r.get("result") in (None, "started"):
                continue
            tr = r.get("force_trace")
            if not isinstance(tr, dict) or not tr.get("samples"):
                report.error(where, f"point {r.get('point')}: no force trace samples")
        lc = ((manifest or {}).get("calibration") or {}).get("load_cell") or {}
        if manifest and manifest.get("schema_version", 1) >= 2:
            if lc.get("verified") is False:
                report.error(where, f"load cell scale not verified: {lc.get('problem')}")
            if lc.get("scale_mismatch"):
                report.error(where, f"the calibrator used scale {lc.get('effective_scale')} but "
                                    f"calibration.json says {lc.get('scale')}")
        else:
            report.warn(where, "manifest older than schema 2: load cell verification and camera readback unknown")
    elif report.kind == "executor_run":
        log = _quiet_json(folder / RUN_LOG) or {}
        source = log.get("acquisition_source")
        if source != "printer":
            report.error(where, f"acquisition_source is {source!r}, not 'printer': not measurement data")
        program = (log.get("program") or {}).get("points") or []
        logged = [p for p in log.get("points") or [] if isinstance(p, dict)]
        if program and len(logged) != len(program):
            report.error(where, f"{len(program)} points planned but {len(logged)} have a record")
        for pt, planned in zip(logged, program):
            if isinstance(planned, dict) and (planned.get("image_step") or 0) > 0 and pt.get("targets") is None:
                report.error(where, f"point {pt.get('index')}: image targets planned but none accounted for "
                                    "(run from before 2026-12-14)")
    decoded = 0
    for path in _image_files(folder, report):
        if not path.exists():
            continue                    # already an error of the normal check
        problem = decode_problem(path)
        if problem and problem.startswith("not decoded"):
            report.warn(where, f"{path.name}: {problem}")
        elif problem:
            report.error(where, f"{path.name}: {problem}")
        else:
            decoded += 1
    report.summary["images_decoded"] = decoded


def validate(folder, strict=False):
    """A Report for the run folder (read only). strict: also strict_checks (fit for analysis?)."""
    folder = Path(folder)
    report = Report(folder)
    if not folder.is_dir():
        report.error(str(folder), "is not a folder")
        return report
    check_manifest(folder, report)
    if (folder / PROCEDURE).exists():
        check_procedure(folder, report)
    elif (folder / RUN_LOG).exists() or (folder / IMAGES).exists():
        check_executor(folder, report)
    else:
        report.error(str(folder), f"is not a run folder (no {PROCEDURE}, {RUN_LOG} or {IMAGES})")
        if (folder / MANIFEST).exists():
            report.kind = "measure_procedure"
            report.errors[-1]["message"] += f": {MANIFEST} is there, so the run stopped before its first log"
        return report
    if strict:
        strict_checks(folder, report)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m pathprogrammer.validate_run",
                                 description="Check a run folder (Measure procedure or point executor) "
                                             "without changing it.")
    ap.add_argument("folder", type=Path, help="the run folder")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--strict", action="store_true",
                    help="also check fitness for analysis: manifest present, planned vs recorded parts and "
                         "targets, force traces, verified load cell, physical origin, image pixel data decoded")
    args = ap.parse_args(argv)
    report = validate(args.folder, strict=args.strict)
    print(json.dumps(report.to_dict(), indent=2) if args.json else report.text())
    if report.kind is None:
        return 2
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
