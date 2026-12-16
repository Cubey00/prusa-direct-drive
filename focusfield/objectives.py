"""Which single working distance is sharpest over the sensor circle, and what that rests on.

Pure: takes the rows of sfr_results.csv and the run's own snapshots, returns the JSON section
`focus_objectives` of analysis.json. Advice only: nothing here moves the stage or changes a recipe.

A score is the average MTF50 at every sampled distance of every sweep, from the SAME edges (`select_edges`),
so a weak region that drops out at one distance cannot make that distance look better. Recommendations
stay off while any of CRITERIA is None: no run with an independently known focus has set them yet.
"""
from collections import Counter, defaultdict
import math

import numpy as np

from pathprogrammer.roi_stats import Roi
from .focus_fit import MIN_PEAK_CHANGE, MIN_PEAK_MTF50, fit_peak
from .focus_range import MIN_EDGES, edge_trend
from .quality import required_regions

SCHEMA_VERSION = 2              # 2: MTF50 (was MTF at a fixed frequency); a rejected photo costs only itself
METRIC = "mtf50_cpp"
HORIZONTAL, VERTICAL = ("top", "bottom"), ("left", "right")
BALANCED_WEIGHTS = dict(mean=0.5, p10=0.5)      # a design choice, not validated

# Decision limits. None = not calibrated; see "Choosing one working distance" in docs/focusfield.md for
# the runs needed to set them. Nothing is recommended before every one has a value.
CRITERIA = dict(
    min_regions=None,               # retained regions
    min_quadrants=None,             # quarters of the sensor circle that hold a retained region
    min_regions_for_p10=None,       # regions needed before the 10th percentile means something
    min_peak_mtf=None,              # the per-edge limits are not shown to hold for an average
    min_peak_span=None,
    max_sweep_difference_mm=None,   # between the sweeps' fitted peaks
    plateau_tolerance_mtf=None,     # a position this close to the best one counts as equally sharp
    min_trend_edges=None,           # edge-width votes that contradict a maximum inside the sweep
)
CRITERIA_LABELS = dict(
    min_regions="minimum number of regions", min_quadrants="spread of the regions over the circle",
    min_regions_for_p10="regions needed for P10", min_peak_mtf="minimum peak of an average score",
    min_peak_span="minimum change of an average score over the sweep",
    max_sweep_difference_mm="allowed difference between sweeps", plateau_tolerance_mtf="width of a plateau",
    min_trend_edges="edge-width votes that contradict a maximum")

OBJECTIVES = dict(
    roi_mean=dict(label="ROI average", formula="mean of the regional MTF50 values", roi=True,
                  use="Best average detail across the sampled regions inside the sensor circle."),
    center=dict(label="Center focus", formula="MTF50 of the chart's center region", roi=False,
                use="Comparison with a setup focused on the center."),
    roi_p10=dict(label="ROI uniformity", formula="10th percentile of the regional MTF50 values (P10)", roi=True,
                 use="Protects the weaker regions."),
    balanced=dict(label="Balanced", formula="{mean:g} × mean + {p10:g} × P10".format(**BALANCED_WEIGHTS), roi=True,
                  use="Trades some average sharpness for the weaker regions. The weights are not validated."),
)
DEFAULT_OBJECTIVE = "roi_mean"
INCLUSION_RULE = ("An edge counts when its midpoint lies on or inside the sensor circle and at least half of "
                  "the photos at every compared distance and sweep give a valid measurement. A region counts with at least one "
                  "horizontal and one vertical such edge; both orientations and all regions weigh the same. The "
                  "midpoint stands for the whole sampled area, and a square can cross the circle as the distance changes.")


def key(value):
    """A commanded WD as a key: the same command in another sweep is the same position."""
    return round(float(value), 6)


def saved_roi(settings, frame_size):
    """(roi dict, "") from the run's own settings snapshot, or (None, why it cannot be used)."""
    camera = (settings or {}).get("camera") or {}
    centre, radius = camera.get("roi_centre"), camera.get("roi_radius")
    number = lambda v: type(v) in (int, float) and math.isfinite(v)
    if centre is None or radius is None:
        return None, "The run holds no saved sensor circle (settings.camera.roi_centre and roi_radius)."
    if not (isinstance(centre, (list, tuple)) and len(centre) == 2 and all(number(v) and 0 <= v <= 1 for v in centre)
            and number(radius) and 0 < radius <= 1):
        return None, "The sensor circle saved with the run is not valid."
    width, height = frame_size
    cx, cy, r = Roi(tuple(centre), radius).pixels((height, width))
    return dict(centre=list(centre), radius=radius, centre_px=[cx, cy], radius_px=r, frame_px=[width, height],
                source="manifest.json settings.camera, saved when the run was made"), ""


def inside(roi, x, y):
    """On or inside the circle; a pixel's centre lies at +0.5, as in roi_stats.mask."""
    cx, cy = roi["centre_px"]
    return (x + 0.5 - cx)**2 + (y + 0.5 - cy)**2 <= roi["radius_px"]**2


def compared(frames, recipe):
    """(sweeps, positions, left out): the complete sweeps, or of a partial run the sweep with the most complete
    positions. `frames` need image_id, repetition and commanded_wd_mm."""
    ids = defaultdict(set)
    for frame in frames:
        ids[frame["repetition"], key(frame["commanded_wd_mm"])].add(frame["image_id"])
    planned = [key(p) for p in recipe.distances()]
    done = {s: [p for p in planned if len(ids[s, p]) >= recipe.frames_per_position] for s in range(recipe.repetitions)}
    sweeps = [s for s in done if len(done[s]) == len(planned)]
    if not sweeps:
        most = max(done, key=lambda s: len(done[s]))
        sweeps = [most] if done[most] else []
    positions = done[sweeps[0]] if sweeps else []
    missing = [dict(sweep=s + 1, wd_mm=[p for p in planned if p not in done[s]], compared=s in sweeps)
               for s in done if len(done[s]) < len(planned)]
    return sweeps, positions, missing, ids


def select_edges(rows, sweeps, positions, ids, roi, chart):
    """Every edge of the chart with its place: {(region, edge): dict(status, reason, samples)}. Status: "complete",
    "outside" (of the circle somewhere), "incomplete" (fewer than half of the photos of some distance are valid).
    `samples`: {(sweep, position): mean MTF50 of the valid photos}."""
    wanted = {(s, p): ids[s, p] for s in sweeps for p in positions}
    grouped = defaultdict(list)
    for row in rows:
        if (row["repetition"], key(row["commanded_wd_mm"])) in wanted:
            grouped[row["region"], row["edge"]].append(row)
    total = sum(map(len, wanted.values()))
    result = {}
    for square in chart["slanted_squares"]:
        for edge in (*HORIZONTAL, *VERTICAL):
            name = f"r{square['row']}_c{square['col']}", edge
            own = grouped[name]
            good = [r for r in own if r["valid"] and r.get(METRIC) is not None and math.isfinite(r[METRIC])]
            enough = lambda some: all(2 * len({r["image_id"] for r in some if (r["repetition"], key(r["commanded_wd_mm"])) == k})
                                      >= len(expected) for k, expected in wanted.items())
            # A measurement without coordinates cannot be placed in or outside the circle.
            placed = {r["image_id"]: (r["x_px"], r["y_px"]) for r in own
                      if r.get("x_px") is not None and r.get("y_px") is not None}
            within = None if roi is None or not placed else all(inside(roi, *p) for p in placed.values())
            entry = dict(inside=within, samples={})
            if not total or not enough(good):
                entry.update(status="incomplete", reason=(
                    "no distance was measured completely" if not total else
                    f"valid in {len(good)} of {total} expected frames"), valid_frames=len(good))
            elif not enough([r for r in good if r["image_id"] in placed]):
                entry.update(status="incomplete", reason="no coordinates", valid_frames=len(good))
            else:
                values = defaultdict(list)
                for r in good:
                    if r["image_id"] in placed:
                        values[r["repetition"], key(r["commanded_wd_mm"])].append(r[METRIC])
                entry.update(status="complete", reason="", valid_frames=len(good),
                             samples={k: float(np.mean(v)) for k, v in values.items()})
            result[name] = entry
    return result


def regional(entries, region, sweep, p):
    """MTF50 of one region at one position: its horizontal and its vertical edges weigh the same."""
    groups = [[entries[region, e]["samples"][sweep, p] for e in names if (region, e) in entries]
              for names in (HORIZONTAL, VERTICAL)]
    return float(np.mean([np.mean(g) for g in groups]))


def _complete_regions(entries):
    edges = defaultdict(set)
    for region, edge in entries:
        edges[region].add(edge)
    return sorted(r for r, found in edges.items() if found & set(HORIZONTAL) and found & set(VERTICAL))


def scores(values):
    """The ROI scores of one position from its regional values."""
    mean, p10, p90 = float(np.mean(values)), *map(float, np.percentile(values, [10, 90]))
    return dict(roi_mean=mean, roi_p10=p10, p90=p90, spread=p90 - p10,
                balanced=BALANCED_WEIGHTS["mean"] * mean + BALANCED_WEIGHTS["p10"] * p10)


def _check(ident, label, result, detail, scope="scores"):
    """`scope`: "scores" = evidence for this objective, "run" = the run's own independent checks."""
    return dict(id=ident, label=label, result=result, detail=detail, scope=scope)


def _limit(value, limit, good):
    """"pass"/"fail" against a calibrated limit, otherwise "not_calibrated"."""
    return "not_calibrated" if limit is None else "pass" if good(value, limit) else "fail"


def _candidate(name, curves, positions, step, criteria):
    """Sampled maxima, fitted peaks and the position with the highest mean score over the sweeps."""
    per_sweep = []
    for curve in curves:
        y = curve[name]
        best = max(y)
        fit = fit_peak(curve["wd_mm"], y, min_peak=criteria["min_peak_mtf"] or MIN_PEAK_MTF50,
                       min_span=criteria["min_peak_span"] or 0, min_change=MIN_PEAK_CHANGE)
        per_sweep.append(dict(sweep=curve["sweep"], sampled_max_index=y.index(best), sampled_max_wd_mm=positions[y.index(best)], sampled_max=best,
                              ties_wd_mm=[p for p, v in zip(positions, y) if v == best], fit=fit))
    joint = [float(np.mean(v)) for v in zip(*(c[name] for c in curves))]
    order = sorted(range(len(joint)), key=lambda i: -joint[i])
    best = order[0]
    peaks = [s["fit"]["best_wd_mm"] for s in per_sweep if s["fit"]["valid"]]
    agree = len(peaks) == len(per_sweep) and all(abs(p - positions[best]) <= step + 1e-6 for p in peaks)
    tolerance = criteria["plateau_tolerance_mtf"]
    rivals = [i for i in order[1:] if joint[i] >= joint[best] - (tolerance or 0) and (joint[i] == joint[best]
              or abs(i - best) > 1)]
    return dict(per_sweep=per_sweep, joint_score=joint, sampled_max_wd_mm=positions[best], sampled_max=joint[best],
                tied_wd_mm=[positions[i] for i in rivals], sample_matches_every_peak=agree,
                sweep_difference_mm=max(peaks) - min(peaks) if len(peaks) == len(per_sweep) > 1 else None)


def _checks(name, found, counts, votes, context, criteria):
    """The evidence for one objective, in the order it is shown."""
    checks = []
    if OBJECTIVES[name]["roi"]:
        n, q = counts["regions"], counts["quadrants"]
        need = [_limit(n, criteria["min_regions"], int.__ge__), _limit(q, criteria["min_quadrants"], int.__ge__)]
        if name in ("roi_p10", "balanced"):
            need.append(_limit(n, criteria["min_regions_for_p10"], int.__ge__))
        result = "fail" if "fail" in need else "not_calibrated" if "not_calibrated" in need else "pass"
        checks.append(_check("coverage", "Enough of the circle is sampled", result,
                             f"{n} regions with {counts['edges']} edges, in {q} of 4 quarters of the circle."))
    fits = [s["fit"] for s in found["per_sweep"]]
    good = sum(f["valid"] for f in fits)
    calibrated = criteria["min_peak_mtf"] is not None and criteria["min_peak_span"] is not None
    detail = "; ".join(f"sweep {s['sweep']}: " + (f"peak at {s['fit']['best_wd_mm']:.3f} mm" if s["fit"]["valid"] else
                       f"no peak ({s['fit']['reason'].replace('_', ' ')}), highest sample at {s['sampled_max_wd_mm']:g} mm")
                       for s in found["per_sweep"])
    checks.append(_check("peak", "Every sweep shows a clear peak",
                         "fail" if good < len(fits) else "pass" if calibrated else "not_calibrated",
                         detail[:1].upper() + detail[1:] + "."))
    checks.append(_check("repeats", "More than one complete sweep", "pass" if len(fits) > 1 else "fail",
                         f"{len(fits)} compared sweep{'s' if len(fits) != 1 else ''}."))
    if found["sweep_difference_mm"] is not None:
        d = found["sweep_difference_mm"]
        checks.append(_check("agreement", "The sweeps agree", _limit(d, criteria["max_sweep_difference_mm"],
                             lambda a, b: a <= b), f"The fitted peaks lie {d:.3f} mm apart."))
    if good == len(fits):
        checks.append(_check("sample", "The best sample lies at every sweep's peak",
                             "pass" if found["sample_matches_every_peak"] else "fail",
                             f"Highest mean score at {found['sampled_max_wd_mm']:g} mm; it must lie within one step of "
                             "each fitted peak."))
    ties = found["tied_wd_mm"]
    checks.append(_check("plateau", "One distance stands out", "fail" if ties else
                         "not_calibrated" if criteria["plateau_tolerance_mtf"] is None else "pass",
                         "Equally sharp: " + ", ".join(f"{t:g}" for t in ties) + " mm." if ties else
                         "No other distance has the same score; how close a score may come is not calibrated."
                         if criteria["plateau_tolerance_mtf"] is None else "No other distance comes close."))
    own = votes["center" if name == "center" else "roi"]
    clear = own["closer"] + own["farther"] + own["inside"]
    direction = "closer" if own["closer"] >= own["farther"] else "farther"
    count, other = own[direction], own["farther" if direction == "closer" else "closer"]
    # The rule of focus_range.propose_range; the center region has too few edges for its minimum.
    minimum = criteria["min_trend_edges"] or MIN_EDGES
    leaves = count >= (min(minimum, own["edges"]) if name == "center" else minimum) and count >= 2 * other and count > own["inside"]
    text = (f"{count} of {own['edges']} edges get sharper {direction} over the sweep"
            f"{f', {other} the other way' if other else ''}; {own['inside']} sharpest inside it, "
            f"{own['edges'] - clear} without a clear trend.")
    checks.append(_check("edge_width", "Edge widths allow a focus inside the sweep",
                         "fail" if leaves else "not_calibrated" if criteria["min_trend_edges"] is None else "pass", text))
    for ident, label, ok, why in context:
        checks.append(_check(ident, label, "pass" if ok else "fail", why, "run"))
    return checks


def _decide(found, checks, criteria):
    missing = [k for k, v in criteria.items() if v is None]
    failed = [c for c in checks if c["result"] == "fail"]
    ready = not missing and all(c["result"] == "pass" for c in checks)
    unsupported = any(c["scope"] == "scores" for c in failed)
    if unsupported:
        headline = "No reliable optimum"
    elif not ready:
        headline = "No recommendation: the evidence is provisional"
    else:
        headline = f"Recommended working distance: {found['sampled_max_wd_mm']:g} mm"
    reasons = [f"{c['label']}: no. {c['detail']}" for c in failed]
    if missing:
        reasons.append("Recommendations are switched off until the decision limits are calibrated: "
                       + ", ".join(CRITERIA_LABELS[k] for k in missing) + ".")
    return dict(outcome="no_reliable_optimum" if unsupported else "recommended" if ready else "provisional",
                headline=headline, recommended_wd_mm=found["sampled_max_wd_mm"] if ready else None, reasons=reasons)


def _votes(rows, names, sweeps, positions):
    """Edge-width trends of these edges, judged like the full-field range proposal."""
    votes = dict(edges=len(names), closer=0, farther=0, inside=0)
    widths = defaultdict(list)
    compared_positions = set(positions)
    for r in rows:
        p = key(r["commanded_wd_mm"])
        if (p in compared_positions and r["repetition"] in sweeps and (r["region"], r["edge"]) in names
                and r.get("edge_width_px") is not None):
            widths[r["region"], r["edge"]].append((round(p, 3), r["edge_width_px"]))
    for samples in widths.values():
        if trend := edge_trend(*zip(*samples)):
            votes[trend] += 1
    return votes


def focus_objectives(rows, frames, recipe, chart, settings, *, frame_size, context=(), criteria=CRITERIA):
    """The `focus_objectives` section. `rows`: sfr_results, `frames`: chart_detection (image_id, repetition, wd_mm,
    commanded_wd_mm), `settings`: the manifest's snapshot, `context`: (id, label, ok, detail) of the run's own QA."""
    roi, roi_problem = saved_roi(settings, frame_size)
    sweeps, positions, missing, ids = compared(frames, recipe)
    entries = select_edges(rows, sweeps, positions, ids, roi, chart)
    complete = {k: e for k, e in entries.items() if e["status"] == "complete"}
    kept = {k: e for k, e in complete.items() if e["inside"]}
    regions = _complete_regions(kept)
    scored = {k: e for k, e in kept.items() if k[0] in regions}
    center = required_regions(chart)[0]
    middle = {k: e for k, e in complete.items() if k[0] == center}
    has_center = _complete_regions(middle) == [center]

    excluded = Counter()
    for name, e in entries.items():
        if name in scored:
            e.update(used=True)
            continue
        if e["inside"] is False:
            e.update(used=False, reason="outside the circle at one or more distances")
        elif name in kept:
            e.update(used=False, reason="the region misses a usable edge in the other orientation")
        else:
            e.update(used=False)
        excluded["outside the circle at one or more distances" if e["inside"] is False else
                 "region without a usable edge in both orientations" if name in kept else
                 "never located in a photo" if e["inside"] is None and roi is not None else
                 "no saved circle to compare with" if roi is None else
                 "too few valid photos at one or more distances"] += 1

    reported = defaultdict(list)
    for frame in frames:
        reported[frame["repetition"], key(frame["commanded_wd_mm"])].append(frame["wd_mm"])
    curves = []
    for s in sweeps:
        curve = dict(sweep=s + 1, direction="reverse" if recipe.reverse_alternate and s % 2 else "forward",
                     commanded_wd_mm=positions, wd_mm=[float(np.mean(reported[s, p])) for p in positions])
        if regions:
            found = [scores([regional(scored, r, s, p) for r in regions]) for p in positions]
            curve.update({k: [f[k] for f in found] for k in found[0]})
        if has_center:
            curve["center"] = [regional(middle, center, s, p) for p in positions]
        curves.append(curve)

    where = {}
    for r in rows:
        if r["region"] in regions and r.get("x_px") is not None:
            where.setdefault(r["region"], (r["x_px"] >= roi["centre_px"][0], r["y_px"] >= roi["centre_px"][1]))
    counts = dict(chart_edges=len(entries), chart_regions=len(chart["slanted_squares"]), edges=len(scored),
                  regions=len(regions), quadrants=len(set(where.values())),
                  excluded_edges=[dict(reason=k, count=n) for k, n in excluded.most_common()])
    votes = dict(roi=_votes(rows, set(scored), sweeps, positions), center=_votes(rows, set(middle), sweeps, positions))
    objectives = {}
    for name, definition in OBJECTIVES.items():
        entry = dict(definition)
        problem = ""
        if not positions:
            problem = "No distance of this run was measured completely."
        elif definition["roi"] and roi is None:
            problem = roi_problem
        elif definition["roi"] and not regions:
            problem = "No region inside the sensor circle has a valid horizontal and vertical edge at every distance."
        elif name == "center" and not has_center:
            problem = (f"The chart's center region ({center}) has no valid horizontal and vertical edge at every "
                       "distance. No other region takes its place.")
        if problem:
            entry.update(available=False, candidate=None, checks=[], decision=dict(
                outcome="unavailable", headline="No reliable optimum", recommended_wd_mm=None, reasons=[problem]))
        else:
            found = _candidate(name, curves, positions, recipe.step_mm, criteria)
            checks = _checks(name, found, counts, votes, context, criteria)
            entry.update(available=True, candidate=found, checks=checks, decision=_decide(found, checks, criteria))
        objectives[name] = entry
    center_edges = [entries[center, e]["inside"] for e in (*HORIZONTAL, *VERTICAL)]
    return dict(
        schema_version=SCHEMA_VERSION, advisory=True, default_objective=DEFAULT_OBJECTIVE,
        recommendations_enabled=all(v is not None for v in criteria.values()), criteria=dict(criteria),
        metric=METRIC, roi=roi, roi_problem=roi_problem, inclusion_rule=INCLUSION_RULE,
        percentile_method="linear interpolation between sorted regional values (numpy default)",
        balanced_weights=dict(BALANCED_WEIGHTS), counts=counts, regions=regions,
        center=dict(region=center, inside_circle=None if roi is None or None in center_edges else all(center_edges)),
        compared_sweeps=[s + 1 for s in sweeps], missing_positions=missing, edge_width_votes=votes,
        edges=[dict(region=r, edge=e, used=v["used"], complete=v["status"] == "complete", inside_circle=v["inside"], valid_frames=v["valid_frames"],
                    reason=v["reason"]) for (r, e), v in entries.items()],
        curves=curves, objectives=objectives)
