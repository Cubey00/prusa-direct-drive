"""The one answer of a scan, for the tab and the report: `focus_result` in analysis.json.

Pure; rests on the circle average of focusfield.objectives. It describes what was measured and is
never a recommendation (see objectives.CRITERIA).
"""
from datetime import datetime
import json
from pathlib import Path

import numpy as np

GOOD_PART = 0.95        # of the best MTF50: the range that is about as sharp. A choice, not a requirement.


def _peak(entry):
    """The mean of the sweeps' fitted peaks, or None unless every sweep has one near the best sample."""
    found = entry["candidate"]
    if not found or not found["sample_matches_every_peak"]:
        return None
    return float(np.mean([s["fit"]["best_wd_mm"] for s in found["per_sweep"]]))


def _end(entry, count):
    """"closer" / "farther" when every sweep is sharpest at that end of the range, else None."""
    ends = set()
    for sweep in entry["candidate"]["per_sweep"]:
        i = sweep["sampled_max_index"]
        ends.add("closer" if i < 2 else "farther" if i > count - 3 else None)
    return ends.pop() if len(ends) == 1 else None


def focus_result(section, recipe, wd_uncertainty_mm):
    """`section`: focus_objectives. `state`: "found", "not_reached" (sharpest at the end of the sweep: `direction`),
    "unclear" or "unavailable"."""
    entry, center = section["objectives"]["roi_mean"], section["objectives"]["center"]
    result = dict(schema_version=1, state="unavailable", headline="No result", reason="", direction=None, sharpest_wd_mm=None,
                  sweep_peaks_mm=[], sweep_difference_mm=None, good_range_mm=None, good_range_open=False, mtf50_cpp=None,
                  nominal_wd_mm=recipe.nominal_wd_mm, nominal_part_of_best=None, center_wd_mm=_peak(center),
                  regions=section["counts"]["regions"], wd_uncertainty_mm=wd_uncertainty_mm)
    if not entry["available"]:
        return dict(result, reason=entry["decision"]["reasons"][0])
    found, positions = entry["candidate"], section["curves"][0]["commanded_wd_mm"]
    sharpest, end = _peak(entry), _end(entry, len(positions))
    if sharpest is None and end:
        edge = positions[0] if end == "closer" else positions[-1]
        return dict(result, state="not_reached", direction=end,
                    headline=f"Focus not reached: scan {end} than {edge:g} mm")
    failed = {c["id"]: c["detail"] for c in entry["checks"] if c["result"] == "fail"}
    if sharpest is None or "edge_width" in failed:
        return dict(result, state="unclear", headline="No clear focus in this sweep",
                    reason=failed.get("peak") or failed.get("sample") or failed.get("edge_width") or "")
    joint = found["joint_score"]
    best = low = high = int(np.argmax(joint))
    while low > 0 and joint[low - 1] >= GOOD_PART * joint[best]:
        low -= 1
    while high < len(joint) - 1 and joint[high + 1] >= GOOD_PART * joint[best]:
        high += 1
    nominal = next((v for p, v in zip(positions, joint) if abs(p - recipe.nominal_wd_mm) < 1e-6), None)
    return dict(result, state="found", headline=f"Sharpest at {sharpest:.1f} mm", sharpest_wd_mm=sharpest,
                sweep_peaks_mm=[s["fit"]["best_wd_mm"] for s in found["per_sweep"]],
                sweep_difference_mm=found["sweep_difference_mm"], good_range_mm=[positions[low], positions[high]],
                good_range_open=low == 0 or high == len(joint) - 1, mtf50_cpp=joint[best],
                nominal_part_of_best=None if nominal is None else nominal / joint[best])


def next_step(result, advice):
    """One line: what to do now. `advice`: focus_range, None when the whole field passed."""
    if result["state"] == "found":
        return "Repeat this scan to confirm."
    advice = advice or {}
    if sweep := advice.get("suggested_recipe"):
        return f"Scan {sweep['wd_start_mm']:g}\u2013{sweep['wd_end_mm']:g} mm, step {sweep['step_mm']:g} mm."
    if advice.get("direction"):
        return advice["message"]
    if result["direction"]:
        return f"Scan {result['direction']}."
    return "Check the chart and the light, then scan a wider range."


# How a rejection reason of analysis.json reads on the card; the first match counts.
_PLAIN = (("peripheral peak coverage", "The corners of the chart have no clear peak."),
          ("center peak missing", "The center of the chart has no clear peak."),
          ("frames with usable center", "In too many photos the center or corners are not sharp enough to measure."),
          ("missing markers", "The chart was not found in too many photos."),
          ("Separate measurement at requested", "There are no photos at the planned {nominal:g} mm."),
          ("nominal-plane center", "The edges at the planned {nominal:g} mm could not be measured."),
          ("SFR reference validation", "Sharpness values are not yet checked against other MTF software."),
          ("Physical fixture, WD", "The fixture, distance reference or camera timing is not verified."),
          ("Distance discrepancy", "The camera and the printer do not agree on the distance."),
          ("Partial acquisition", "The scan stopped early."),
          ("Synthetic data", "The photos are simulated."),
          ("RGB8", "RGB photos are less exact than raw ones."))


def plain_reasons(summary):
    """Why the result is provisional, each reason once, in plain words."""
    nominal, found = summary["requested_nominal_wd_mm"], []
    for reason in summary["measurement_rejection_reasons"]:
        text = next((plain.format(nominal=nominal) for part, plain in _PLAIN if part in reason), reason)
        if text not in found:
            found.append(text)
    return found


def card(summary, manifest):
    """What to show of a run: dict(title, note, lines, next, reasons). `summary`: its analysis.json or None."""
    if summary is None:
        ended = {"FAILED": "Scan failed", "ABORTED": "Scan stopped"}.get(manifest.get("state"))
        photos = len(manifest.get("frames") or ())
        return dict(title=ended or "Not analyzed yet", note=f"{photos} photos", lines=[],
                    next="Analyze this scan." if photos else "Scan again.", reasons=[])
    result = summary.get("focus_result")
    if result is None:
        return dict(title="Analyzed by an older version", note="", lines=[], next="Analyze this scan again.", reasons=[])
    labels = ["simulated" if summary["simulated"] else "" if summary["measurement_valid"] else "provisional",
              "scan stopped early" if summary["partial"] else ""]
    lines = [result["reason"]] if result["reason"] else []
    if result["state"] == "found":
        labels.insert(0, "average over the sensor circle")
        low, high = result["good_range_mm"]
        lines.append(f"Good range: {low:g}–{high:g} mm" + (" or beyond this sweep" if result["good_range_open"] else ""))
        apart, sweeps = result["sweep_difference_mm"], len(result["sweep_peaks_mm"])
        lines.append("Only one sweep, so not repeated" if apart is None else
                     f"{sweeps} sweeps, at most {max(apart, 0.01):.2f} mm apart")
        if result["nominal_part_of_best"] is not None:
            lines.append(f"At {result['nominal_wd_mm']:g} mm: {100 * result['nominal_part_of_best']:.0f}% of the best sharpness")
        if result["center_wd_mm"] is not None:
            lines.append(f"Center alone: {result['center_wd_mm']:.1f} mm")
        lines.append(f"Absolute distance: ±{result['wd_uncertainty_mm']:g} mm")
    elif limit := (summary.get("focus_range") or {}).get("limit"):
        lines.append(f"Limit: {limit}")
    verification = summary.get("working_distance_verification") or {}
    if verification.get("potentially_invalid"):
        lines.insert(0, f"Warning: in {verification['warning_frames']} of {verification['total_frames']} photos the camera measured "
                        "another distance than the printer")
    note = ", ".join(label for label in labels if label)
    return dict(title=result["headline"], note=note[:1].upper() + note[1:], lines=lines, next=result["next"],
                reasons=plain_reasons(summary))


def read_run(run):
    """(analysis.json or None, manifest.json or {}) of a run folder."""
    found = []
    for name in ("analysis.json", "manifest.json"):
        try:
            content = json.loads((Path(run) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            content = None
        found.append(content if isinstance(content, dict) else None)
    return found[0], found[1] or {}


def saved_scans(root):
    """[(folder, label)] of the scans with photos under the runs folder, newest first; setup work and motion
    checks are left out."""
    found, root = [], Path(root)
    for folder in root.iterdir() if root.is_dir() else ():
        summary, manifest = read_run(folder)
        if manifest.get("operation") or not manifest.get("frames"):
            continue
        try:
            started = datetime.fromisoformat(manifest["started"]).astimezone()
            shown = card(summary, manifest)
        except (KeyError, TypeError, ValueError):       # damaged or not ours
            continue
        found.append((started, folder, f"{started:%Y-%m-%d %H:%M} · {shown['title']}"
                      + (" (simulated)" if manifest.get("simulated") else "")))
    return [(folder, label) for _, folder, label in sorted(found, key=lambda f: f[0], reverse=True)]
