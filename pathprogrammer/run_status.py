"""Final run status, per-image validity and the measurements.csv rows of a Measure procedure (no Qt).

Shared by the app (main_window writes procedure.json / measurements.csv with these) and by the
standalone checker `python -m pathprogrammer.validate_run`, so both count the same way.

Final status (procedure.json and run_log.json `status`):
  running   the run has not finished (seen after a crash or power loss: an interrupted run)
  complete  ended normally, every planned part/point measured, every image saved
  partial   ended normally, but something planned is missing: a part skipped (out of reach, no
            contact, unsafe)
  aborted   stopped by the user (STOP)
  failed    ended by an error: printer/motion error, a photo that was not saved, a log that could
            not be written

Per photo (procedure.json `photos[]` and `failed_photos[]`):
  valid                 the image file was written (and is non-empty); `photos` holds only valid
                        images, `failed_photos` the captures that produced no file (valid false)
  invalid_reason        why not (null when valid)
The software does not judge force labels (since 2026-12-09): every photo keeps its force facts
(force_g, force_stale/force_note when the live force was stale, the acquisition record) and every
measured part its whole load cell trace (`force_trace`); the research group decides what to use."""
import csv
import io
import math

STATUSES = ("running", "complete", "partial", "aborted", "failed")
FINAL_STATUSES = STATUSES[1:]
STOP_TEXT = "Stopped with STOP"          # the result text of MainWindow.stop()
CSV_NAME = "measurements.csv"
# the first five columns are the ones 'Take photo' writes (photo_panel.LOG_HEADER); the rest are added
CSV_HEADER = ["file", "time", "object", "indentation_mm", "force_g",
              "point", "step", "valid", "invalid_reason", "slide",
              "attempt_id", "phase", "at_max_force", "z_travel_mm"]      # 2026-12-14: appended only


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def mark_saved(photo):
    """The record of a photo that is on disk."""
    photo.update(valid=True, invalid_reason=None)
    return photo


def mark_failed(photo, reason):
    """The record of a capture that produced no usable file."""
    photo.update(valid=False, invalid_reason=str(reason) or "The photo was not saved.")
    return photo


def counts(photos, failed_photos=()):
    """Valid/invalid counts written next to `status`."""
    photos, failed_photos = list(photos), list(failed_photos)
    valid = [p for p in photos if p.get("valid", True)]
    return {"photos_valid": len(valid),
            "photos_invalid": len(photos) - len(valid) + len(failed_photos)}


def skipped(points):
    """Point records that were not measured (skipped up front, no contact, unsafe, missed)."""
    return [r for r in points
            if str(r.get("result", "")).startswith("skipped") or r.get("status") in ("missed", "unsafe")]


def missing_traces(points):
    """Point records that finished measuring (not skipped, not still 'started') without a force_trace:
    their data are incomplete."""
    gone = {id(r) for r in skipped(points)}
    return [r for r in points if isinstance(r, dict) and id(r) not in gone
            and "steps_done" in r and r.get("result") not in (None, "started") and "force_trace" not in r]


def final_status(result, level, points, photos, failed_photos=(), log_error=None):
    """The final status of a Measure procedure that ends with `result` / `level` ('ok' or 'error')."""
    if STOP_TEXT in str(result):
        return "aborted"
    if level != "ok" or log_error or failed_photos:
        return "failed"
    c = counts(photos, failed_photos)
    if skipped(points) or c["photos_invalid"] or not c["photos_valid"]:
        return "partial"
    return "complete"


def _num(value, fmt):
    return fmt.format(value) if finite(value) else ""


def csv_rows(photos):
    """measurements.csv rows (CSV_HEADER order) for the photos on disk."""
    rows = []
    for p in photos:
        valid = p.get("valid", True)
        rows.append([p.get("file", ""), p.get("time", ""), p.get("object") or "",
                     _num(p.get("indentation_mm"), "{:.3f}"), _num(p.get("force_g"), "{:.1f}"),
                     p.get("point", ""), p.get("step", ""), "1" if valid else "0", p.get("invalid_reason") or "",
                     p.get("slide") or "", p.get("attempt_id", ""), p.get("phase") or "",
                     "" if p.get("at_max_force") is None else ("1" if p["at_max_force"] else "0"),
                     _num(p.get("z_travel_mm"), "{:.4f}")])
    return rows


def csv_text(photos):
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\n")
    w.writerow(CSV_HEADER)
    w.writerows(csv_rows(photos))
    return out.getvalue()
