"""One flat CSV of a run folder for analysis: `python -m pathprogrammer.export_run <run folder> [-o file.csv]`.

Read only, pure Python (no Qt). Works on both kinds of run folder (see validate_run.py):
  * Measure procedure (procedure.json + run_manifest.json): one row per photo record, including the
    failed and late ones (outcome says which), with the run's sensor identity.
  * point executor (run_log.json + images.json): one row per PLANNED image target (touch.TARGET_OUTCOMES),
    also the ones without an image, so a gap in the data is a row with its reason, never a missing row.
The export judges nothing (no rows are dropped): the research group decides from `outcome`, `reason`,
`force_age_s`, `origin` and the rest which rows to use (review 2026-12-14)."""
import argparse
import csv
import json
import sys
from pathlib import Path

COLUMNS = ["run_id", "kind", "origin", "status", "material_id", "specimen_id", "sensor_id", "sensor_polymer",
           "point", "object", "attempt_id", "phase", "step", "target", "target_unit", "achieved_force_g",
           "achieved_indentation_mm", "z_travel_mm", "file", "time", "force_age_s", "force_time_basis",
           "outcome", "reason"]
FILE_NAME = "export.csv"


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _identity(sensor):
    sensor = sensor or {}
    return {k: sensor.get(k) for k in ("material_id", "specimen_id", "sensor_id", "sensor_polymer")}


def procedure_rows(folder):
    data = _json(folder / "procedure.json") or {}
    manifest = _json(folder / "run_manifest.json") or {}
    base = {"run_id": (manifest.get("run") or {}).get("id") or folder.name, "kind": "measure_procedure",
            "origin": manifest.get("acquisition_source") or "unknown", "status": data.get("status"),
            **_identity(manifest.get("sensor"))}
    step_mm = data.get("step_mm")
    rows = []
    groups = (("photos", "saved", None), ("failed_photos", "failed", "invalid_reason"),
              ("late_photos", "late", "late_note"))
    for key, outcome, why in groups:
        for p in data.get(key) or []:
            if not isinstance(p, dict):
                continue
            step = p.get("completed_steps", p.get("step"))
            rows.append({**base, "point": p.get("point"), "object": p.get("object"),
                         "attempt_id": p.get("attempt_id"), "phase": p.get("phase"), "step": step,
                         "target": None if step_mm is None or step is None or p.get("reference")
                         else round(step * step_mm, 4),
                         "target_unit": "mm (commanded press travel)", "achieved_force_g": p.get("force_g"),
                         "achieved_indentation_mm": p.get("indentation_mm"), "z_travel_mm": p.get("z_travel_mm"),
                         "file": p.get("file"), "time": p.get("time"), "force_age_s": p.get("force_age_s"),
                         "force_time_basis": p.get("force_time_basis"), "outcome": outcome,
                         "reason": (p.get(why) if why else None) or p.get("force_note")})
    for r in data.get("points") or []:          # parts that never got a photo: a row with the reason
        if isinstance(r, dict) and not r.get("photos"):
            rows.append({**base, "point": r.get("point"), "object": r.get("object"), "outcome": "no_photo",
                         "reason": r.get("result")})
    return rows


def executor_rows(folder):
    log = _json(folder / "run_log.json") or {}
    index = _json(folder / "images.json") or {}
    base = {"run_id": log.get("run_id") or folder.name, "kind": "executor_run",
            "origin": log.get("acquisition_source") or "unknown", "status": log.get("status"),
            **_identity(log.get("sensor"))}
    images = {(e.get("point"), e.get("increment")): e for e in index.get("images") or [] if isinstance(e, dict)}
    rows = []
    for pt in log.get("points") or []:
        if not isinstance(pt, dict):
            continue
        point = pt.get("index")
        targets = pt.get("targets")
        if targets is None:                     # older runs: one row per image only
            targets = [{"increment": e.get("increment"), "requested": e.get("target"), "unit": e.get("unit"),
                        "outcome": "captured" if e.get("valid", True) else "failed", "image": True}
                       for (p, _k), e in sorted(images.items(), key=lambda kv: kv[0][1] or 0) if p == point]
        for t in targets:
            e = images.get((point, t.get("increment"))) if t.get("image") else None
            acq = (e or {}).get("acquisition") or {}
            rows.append({**base, "point": point, "attempt_id": t.get("increment"), "phase": "press",
                         "step": t.get("increment"), "target": t.get("requested"), "target_unit": t.get("unit"),
                         "achieved_force_g": t.get("achieved_force_g", (e or {}).get("force_g")),
                         "achieved_indentation_mm": t.get("achieved_depth_mm"),
                         "file": (e or {}).get("file"), "time": ((acq.get("requested") or {}).get("wall")),
                         "outcome": t.get("outcome") if e is None or e.get("valid", True) else "failed",
                         "reason": t.get("reason") or (e or {}).get("invalid_reason") or (e or {}).get("incomplete")})
    return rows


def rows_for(folder):
    folder = Path(folder)
    if (folder / "procedure.json").exists():
        return procedure_rows(folder)
    if (folder / "run_log.json").exists():
        return executor_rows(folder)
    raise FileNotFoundError(f"{folder} is not a run folder (no procedure.json or run_log.json)")


def write_csv(rows, out):
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, delimiter=";", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: "" if r.get(k) is None else r.get(k) for k in COLUMNS})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m pathprogrammer.export_run",
                                 description="Write one flat CSV (one row per photo / planned target) of a run folder.")
    ap.add_argument("folder", type=Path, help="the run folder")
    ap.add_argument("-o", "--out", type=Path, help=f"output file (default: <folder>/{FILE_NAME})")
    args = ap.parse_args(argv)
    try:
        rows = rows_for(args.folder)
    except FileNotFoundError as e:
        print(e)
        return 2
    out = args.out or args.folder / FILE_NAME
    write_csv(rows, out)
    print(f"{len(rows)} rows -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
