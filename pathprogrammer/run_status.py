"""Final run status, per-image validity and the measurements.csv rows of a Measure procedure (no Qt).

Shared by the app (main_window writes procedure.json / measurements.csv with these) and by the
standalone checker `python -m pathprogrammer.validate_run`, so both count the same way.

Final status (procedure.json and run_log.json `status`):
  running   the run has not finished (seen after a crash or power loss: an interrupted run)
  complete  ended normally, every planned part/point measured, every image saved, every label valid
  partial   ended normally, but something planned is missing: a part skipped (out of reach, no
            contact, unsafe), or a photo whose force label is not valid
  aborted   stopped by the user (STOP)
  failed    ended by an error: printer/motion error, a photo that was not saved, a log that could
            not be written

Per photo (procedure.json `photos[]` and `failed_photos[]`):
  valid                 the image file was written (and is non-empty); `photos` holds only valid
                        images, `failed_photos` the captures that produced no file (valid false)
  invalid_reason        why not (null when valid)
  label_valid           the force label can be used: a fresh, finite force_g (a stale force is null)
  label_invalid_reason  why not (the force_note of a stale force)
A usable training sample is `valid and label_valid` (`samples_valid` counts those)."""
import csv
import io
import math

STATUSES = ("running", "complete", "partial", "aborted", "failed")
FINAL_STATUSES = STATUSES[1:]
STOP_TEXT = "Stopped with STOP"          # the result text of MainWindow.stop()
CSV_NAME = "measurements.csv"
# the first five columns are the ones 'Take photo' writes (photo_panel.LOG_HEADER); the rest are added
CSV_HEADER = ["file", "time", "object", "indentation_mm", "force_g",
              "point", "step", "valid", "invalid_reason", "label_valid", "label_invalid_reason", "slide"]


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def label_validity(photo):
    """(label_valid, reason) for one photo record: the force label needs a finite force_g that is
    not marked stale and, when the photo has an S07 `acquisition` record (pathprogrammer/
    acquisition.py), that record must be valid too (force fresh before and after, capture time and
    force change within the [forces] label limits)."""
    if photo.get("force_stale"):
        return False, photo.get("force_note") or "The live force was stale when the photo was taken."
    if not finite(photo.get("force_g")):
        return False, "No force value for this photo."
    acq = photo.get("acquisition")
    if isinstance(acq, dict) and acq.get("valid") is False:
        reasons = acq.get("invalid_reason")
        if isinstance(reasons, (list, tuple)):
            reasons = "; ".join(str(r) for r in reasons)
        return False, f"Acquisition record not valid: {reasons or 'no reason given'}"
    return True, None


def mark_saved(photo):
    """The record of a photo that is on disk: valid, with its label validity."""
    ok, why = label_validity(photo)
    photo.update(valid=True, invalid_reason=None, label_valid=ok, label_invalid_reason=why)
    return photo


def mark_failed(photo, reason):
    """The record of a capture that produced no usable file."""
    ok, why = label_validity(photo)
    photo.update(valid=False, invalid_reason=str(reason) or "The photo was not saved.",
                 label_valid=ok, label_invalid_reason=why)
    return photo


def counts(photos, failed_photos=()):
    """Valid/invalid counts written next to `status`."""
    photos, failed_photos = list(photos), list(failed_photos)
    valid = [p for p in photos if p.get("valid", True)]
    return {"photos_valid": len(valid),
            "photos_invalid": len(photos) - len(valid) + len(failed_photos),
            "labels_invalid": sum(1 for p in valid if not label_validity(p)[0]),
            "samples_valid": sum(1 for p in valid if label_validity(p)[0])}


def skipped(points):
    """Point records that were not measured (skipped up front, no contact, unsafe, missed)."""
    return [r for r in points
            if str(r.get("result", "")).startswith("skipped") or r.get("status") in ("missed", "unsafe")]


def final_status(result, level, points, photos, failed_photos=(), log_error=None):
    """The final status of a Measure procedure that ends with `result` / `level` ('ok' or 'error')."""
    if STOP_TEXT in str(result):
        return "aborted"
    if level != "ok" or log_error or failed_photos:
        return "failed"
    c = counts(photos, failed_photos)
    if skipped(points) or c["photos_invalid"] or c["labels_invalid"] or not c["photos_valid"]:
        return "partial"
    return "complete"


def _num(value, fmt):
    return fmt.format(value) if finite(value) else ""


def csv_rows(photos):
    """measurements.csv rows (CSV_HEADER order) for the photos on disk."""
    rows = []
    for p in photos:
        ok, why = label_validity(p)
        valid = p.get("valid", True)
        rows.append([p.get("file", ""), p.get("time", ""), p.get("object") or "",
                     _num(p.get("indentation_mm"), "{:.3f}"), _num(p.get("force_g"), "{:.1f}") if ok else "",
                     p.get("point", ""), p.get("step", ""), "1" if valid else "0", p.get("invalid_reason") or "",
                     "1" if ok else "0", why or "", p.get("slide") or ""])
    return rows


def csv_text(photos):
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\n")
    w.writerow(CSV_HEADER)
    w.writerows(csv_rows(photos))
    return out.getvalue()
