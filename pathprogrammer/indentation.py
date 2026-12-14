"""Frame compliance for the Prusa Direct Drive measuring procedure."""

# Least-squares slope of the nine force/deflection pairs measured on 2026-12-10
# (55 g at 0 mm through 2878 g at 0.405 mm). The intercept cancels at first touch.
COMPLIANCE_MM_PER_G = 0.000145944309821359
HOLDER = "nylon stevige houder"
QUICK = "quick"
STAGED = "staged"
OFF = "off"
TOLERANCE_MM = 0.02
MAX_CORRECTIONS = 4
# Why a staged step ended (touch.press_step -> procedure.json photo "staged_stop_reason").
# within_tolerance: the estimate is within TOLERANCE_MM of the target; corrections_used_up:
# MAX_CORRECTIONS done and still short; travel_floor: the next move would cross the travel floor;
# no_move_left: nothing left to move (overshot); the rest end the step with that status.
STOP_REASONS = ("within_tolerance", "corrections_used_up", "travel_floor", "no_move_left", "force_limit",
                "overload", "aborted", "telemetry_lost", "error")
MOVE_NUMBERS = ("estimated_before_mm", "start_z", "commanded_z", "end_z", "z_travel_mm", "settled_force_g",
                "estimated_mm")


def depth(travel_mm, force_g, contact_force_g):
    """Estimate indentation relative to first touch, using load magnitudes in grams."""
    if travel_mm == 0:
        return 0.0
    if force_g is None or contact_force_g is None:
        return None
    bending_mm = COMPLIANCE_MM_PER_G * (abs(force_g) - abs(contact_force_g))
    return max(0.0, travel_mm - bending_mm)


def provenance(mode):
    if mode == OFF:
        return {"mode": OFF}
    data = {"mode": mode, "calibration_holder": HOLDER, "compliance_mm_per_g": COMPLIANCE_MM_PER_G,
            "force_reference": "settled force at first contact"}
    if mode == STAGED:
        data.update(tolerance_mm=TOLERANCE_MM, max_corrections=MAX_CORRECTIONS)
    return data
