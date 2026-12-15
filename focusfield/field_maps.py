"""How sharpness is spread over the photo at each working distance, and how that spread changes.

Pure: takes the rows of sfr_results.csv, returns the JSON section `field_distribution` of analysis.json.
One value per region, its MTF50 (cycles per original sensor pixel); nothing between the regions is
filled in. Sweeps are never pooled: whether two sweeps show the same pattern is the check on noise.
"""
from collections import defaultdict
import math

import numpy as np

from .objectives import HORIZONTAL, VERTICAL, key

SCHEMA_VERSION = 1
MIN_REGIONS = 3             # fewer have no pattern to compare
MAX_REFERENCES = 41         # distances offered as a reference (a long sweep: evenly spread, with nominal)
DEFINITIONS = dict(
    mtf50="Per region: mean of its horizontal and its vertical edges' mean MTF50, in cycles per original sensor pixel.",
    steady="Regions whose edges give a value at every distance of the sweep. Only these enter the field average and the "
           "curves, so a region that appears or disappears cannot change them.",
    relative="MTF50 divided by the mean over the steady regions at the same distance; 1 is the field average.",
    relative_sd="Standard deviation over the steady regions divided by their mean (population form).",
    correlation="Pearson correlation over the steady regions between the MTF50 values at two distances: 1 is the same "
                "pattern, 0 is unrelated. It ignores a change of all regions together.",
    between_sweeps="The same correlation between two sweeps at one distance, over the regions steady in both.",
    sharpest="The steady region with the highest MTF50, with its offset from the middle of the photo.")


def correlation(a, b):
    """Pearson correlation, or None when there is no pattern to compare."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    if len(a) < MIN_REGIONS:
        return None
    a, b = a - a.mean(), b - b.mean()
    # Exact sums: a BLAS product can differ in its last digit between two runs on the same data.
    size = math.sqrt(math.fsum(a * a) * math.fsum(b * b))
    return min(1.0, max(-1.0, math.fsum(a * b) / size)) if size > 1e-15 else None


def references(positions, nominal):
    """Indices of the distances that can serve as the reference."""
    n = len(positions)
    if n <= MAX_REFERENCES:
        return list(range(n))
    chosen = {round(i) for i in np.linspace(0, n - 1, MAX_REFERENCES)}
    return sorted(chosen | ({nominal} if nominal is not None else set()))


def field_distribution(rows, frames, recipe, chart, frame_size, *, steady_in=None):
    """`rows`: sfr_results, `frames`: chart_detection. Lists run over positions, then over regions;
    `correlation` first over `references` (indices into the positions). `steady_in`: {sweep index: {region: edges}}
    fixes the exact edge selection for comparison with the raw field."""
    positions = sorted({key(f["commanded_wd_mm"]) for f in frames})
    index = {p: i for i, p in enumerate(positions)}
    regions = [f"r{s['row']}_c{s['col']}" for s in chart["slanted_squares"]]
    values, places, seen = defaultdict(list), defaultdict(list), set()
    for r in rows:
        at = r["repetition"], index[key(r["commanded_wd_mm"])], r["region"]
        seen.add(at)
        if r.get("x_px") is not None:
            places[at].append((r["x_px"], r["y_px"]))
        if r["valid"] and r.get("mtf50_cpp") is not None:
            values[(*at, r["edge"])].append(r["mtf50_cpp"])
    taken = {(f["repetition"], index[key(f["commanded_wd_mm"])]) for f in frames}
    middle = np.array(frame_size) / 2
    nominal = index.get(key(recipe.nominal_wd_mm))
    chosen = references(positions, nominal)
    sweeps = []
    for s in range(recipe.repetitions):
        acquired = [i for i in range(len(positions)) if (s, i) in taken]
        always = {(region, edge) for region in regions for edge in (*HORIZONTAL, *VERTICAL)
                  if acquired and all(values[s, i, region, edge] for i in acquired)}
        grid, state, steady_edges = [], [], {}
        for region in regions:
            edges = [e for e in (*HORIZONTAL, *VERTICAL) if (region, e) in always]
            if steady_in is not None:
                # Shortening the sweep can make previously excluded edges look complete.
                required = steady_in.get(s, {}).get(region, [])
                if not set(required).issubset(edges):
                    continue
                edges = required
            if any(e in edges for e in HORIZONTAL) and any(e in edges for e in VERTICAL):
                steady_edges[region] = edges
        steady = list(steady_edges)
        # A gap can make a raw steady region partial after correction. Do not substitute other edges.
        selected = steady_edges if steady_in is None else steady_in.get(s, {})
        for i in range(len(positions)):
            line, states = [], []
            for region in regions:
                # A steady region always uses the same edges, so a lost edge cannot look like a change.
                groups = [[float(np.mean(values[s, i, region, e])) for e in names
                           if values[s, i, region, e] and (region not in selected or e in selected[region])]
                          for names in (HORIZONTAL, VERTICAL)]
                complete = region not in selected or sum(map(len, groups)) == len(selected[region])
                value = float(np.mean([np.mean(g) for g in groups])) if complete and all(groups) else None
                line.append(value)
                states.append("steady" if region in steady and value is not None else "partial" if value is not None
                              else "invalid" if (s, i, region) in seen else "missing")
            grid.append(line)
            state.append(states)
        columns = [regions.index(r) for r in steady]
        patterns = [[line[c] for c in columns] if columns and i in acquired else None for i, line in enumerate(grid)]
        mean = [None if p is None else float(np.mean(p)) for p in patterns]
        deviation = [None if p is None or len(p) < MIN_REGIONS else float(np.std(p) / np.mean(p)) for p in patterns]
        sharpest = []
        for i, p in enumerate(patterns):
            if p is None:
                sharpest.append(None)
                continue
            region = steady[int(np.argmax(p))]
            where = np.mean(places[s, i, region], axis=0)
            sharpest.append(dict(region=region, mtf50_cpp=max(p), x_px=float(where[0]), y_px=float(where[1]),
                                 dx_px=float(where[0] - middle[0]), dy_px=float(where[1] - middle[1])))
        sweeps.append(dict(
            sweep=s + 1, steady_regions=steady, steady_edges=steady_edges, mtf50_cpp=grid, state=state,
            field_mean_cpp=mean, relative_sd=deviation,
            correlation=[[None if patterns[a] is None or b is None else correlation(patterns[a], b) for b in patterns]
                         for a in chosen],
            sharpest=sharpest))
    between = []
    for other in sweeps[1:]:
        both = [regions.index(r) for r in sweeps[0]["steady_regions"] if r in other["steady_regions"]]
        line = []
        for a, b in zip(sweeps[0]["mtf50_cpp"], other["mtf50_cpp"]):
            a, b = [a[c] for c in both], [b[c] for c in both]
            line.append(None if None in a or None in b else correlation(a, b))
        between.append(dict(sweeps=[1, other["sweep"]], regions=len(both), correlation=line))
    return dict(schema_version=SCHEMA_VERSION, definitions=dict(DEFINITIONS), commanded_wd_mm=positions, regions=regions,
                default_reference=nominal if nominal is not None else 0,
                references=chosen, sweeps=sweeps, between_sweeps=between)


def display(section):
    """What the report draws from the section: relative values, differences and fixed color scales."""
    sweeps = []
    for sweep in section["sweeps"]:
        grid, state, mean = sweep["mtf50_cpp"], sweep["state"], sweep["field_mean_cpp"]
        relative = [[None if v is None or m is None else v / m for v in line] for line, m in zip(grid, mean)]
        # Only steady regions: a partial one may rest on other edges at the other distance.
        difference = [[[v - old if now == before == "steady" else None for v, old, now, before
                        in zip(line, grid[ref], states, state[ref])] for line, states in zip(grid, state)]
                      for ref in section["references"]]
        sweeps.append(dict(mtf50=grid, state=state, relative=relative, difference=difference, mean=mean,
                           relative_sd=sweep["relative_sd"], correlation=sweep["correlation"],
                           steady=len(sweep["steady_regions"]), sharpest=sweep["sharpest"],
                           dx=[None if p is None else p["dx_px"] for p in sweep["sharpest"]],
                           dy=[None if p is None else p["dy_px"] for p in sweep["sharpest"]]))
    flat = lambda data: [v for line in data for v in line if v is not None]
    values = [v for s in sweeps for v in flat(s["mtf50"])]
    return dict(
        regions=section["regions"], references=section["references"], default_reference=section["default_reference"],
        sweeps=sweeps, between=[dict(sweeps=b["sweeps"], regions=b["regions"], y=b["correlation"])
                                for b in section["between_sweeps"]],
        # The same for every distance, sweep and reference. The relative scale is equal in ratio: x2 and x0.5.
        scales=dict(mtf50=[min(values, default=0), max(values, default=1)],
                    relative=max((abs(float(np.log2(v))) for s in sweeps for v in flat(s["relative"]) if v > 0), default=1) or 1,
                    difference=max((abs(v) for s in sweeps for r in s["difference"] for v in flat(r)), default=1) or 1,
                    relative_sd=max((v for s in sweeps for v in s["relative_sd"] if v is not None), default=1) or 1,
                    mean=max((v for s in sweeps for v in s["mean"] if v is not None), default=1) or 1))
