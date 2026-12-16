"""The one answer of a scan, for the tab and the report: `focus_result` in analysis.json.

Pure; rests on the circle average of focusfield.objectives. It describes what was measured and is
never a recommendation (see objectives.CRITERIA).
"""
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
