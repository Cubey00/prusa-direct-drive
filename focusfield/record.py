"""A completed scan as one JSON file for the repo: result, configuration and calibration, without photos.

The repo is public: only named settings sections are copied, local paths become file names, and a record that
still holds a path or a network address is refused. The photos stay in the run folder; their SHA-256 checksums
in the record tell later whether a photo belongs to it. Nothing here commits or pushes.
"""
import json
import os
from pathlib import Path
import re

from machine_settings import project_path
from pathprogrammer.run_manifest import git_info, scrub
from .result import read_run

SCHEMA_VERSION = 1
FOLDER = "measurement_records/focusfield"
SETTINGS = ("printer", "sensor", "camera", "focusfield", "lighting")       # never prusalink
PHOTO = ("image_id", "repetition", "printer_z_command_mm", "printer_z_reported_mm", "nominal_working_distance_mm",
         "exposure_us", "gain", "timestamp", "sha256")
_LOCAL = re.compile(r"^(?:[A-Za-z]:[\\/]|[\\/]|~)")
_PRIVATE = re.compile(r"[A-Za-z]:[\\/]{1,2}\w|/(?:Users|home|private|tmp|var|Volumes)/|\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _clean(value):
    """A local path shrinks to its file name; everything else stays."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, str) and _LOCAL.match(value):
        return re.split(r"[\\/]", value.rstrip("\\/"))[-1]
    return value


def problem(summary, manifest):
    """Why this run cannot be saved, or None. A scan without focus is a result too; a stopped one is not."""
    if manifest.get("simulated") is not False:
        return "Only real scans are saved."
    if manifest.get("state") != "COMPLETED" or not manifest.get("acquisition_complete") or (summary or {}).get("partial"):
        return "This scan did not finish."
    if not summary or "focus_result" not in summary:
        return "Analyze this scan again first."
    return None


def build(run):
    """The record of a run folder as a dict; ValueError when it cannot be saved."""
    run = Path(run)
    summary, manifest = read_run(run)
    if reason := problem(summary, manifest):
        raise ValueError(reason)
    read = lambda name: json.loads((run / name).read_text(encoding="utf-8"))
    settings = manifest.get("settings") or {}
    record = dict(
        schema_version=SCHEMA_VERSION, kind="camera_focus_scan", run_id=manifest["run_id"], started=manifest["started"],
        result=summary["focus_result"], measurement_valid=summary["measurement_valid"],
        provisional_because=summary["measurement_rejection_reasons"],
        software=dict(scan=dict(commit=manifest.get("source_commit"), dirty=manifest.get("source_dirty")),
                      analysis_version=summary["analysis_version"], saved_with=git_info()),
        configuration=dict(recipe=read("config.json"), chart=read("chart_layout.json"),
                           settings={name: settings[name] for name in SETTINGS if name in settings},
                           operator_checks=manifest.get("operator_checks"),
                           lighting_adjustment=manifest.get("lighting_adjustment")),
        calibration=dict(working_distance=manifest["wd_calibration"], wd_reference=manifest.get("wd_reference")),
        analysis={k: v for k, v in summary.items() if k not in (
            "focus_result", "acquisition_state", "measurement_rejection_reasons", "measurement_validated")},
        photos=dict(stored="not in the repo; in the run folder of the laptop that made the scan", columns=list(PHOTO),
                    rows=[[frame.get(k) for k in PHOTO] for frame in manifest["frames"]]))
    record = _clean(scrub(record))
    if left := _PRIVATE.search(json.dumps(record, ensure_ascii=False)):
        raise ValueError(f"Not saved: the record still holds a local path or address ({left[0]}…).")
    return record


def _text(value, indent=0):
    """JSON with short parts on one line, so a record stays readable and a change shows as few lines."""
    flat = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(flat) + indent <= 130 or not isinstance(value, (dict, list)):
        return flat
    pad = " " * (indent + 1)
    parts = ([f"{json.dumps(k)}: {_text(v, indent + 1)}" for k, v in value.items()] if isinstance(value, dict)
             else [_text(v, indent + 1) for v in value])
    start, end = "{}" if isinstance(value, dict) else "[]"
    return f"{start}\n" + ",\n".join(pad + part for part in parts) + f"\n{' ' * indent}{end}"


def record_path(run, folder=None):
    return Path(folder or project_path(FOLDER)) / f"{Path(run).name}.json"


def save(run, folder=None):
    """Write the record (a new analysis of the same scan replaces it; git keeps the old one). Returns its path."""
    record = build(run)
    target = record_path(run, folder)
    if record["run_id"] != target.stem:
        raise ValueError("The run folder was renamed; its name no longer matches the scan.")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".json.tmp")
    temp.write_text(_text(record) + "\n", encoding="utf-8")
    os.replace(temp, target)
    return target
