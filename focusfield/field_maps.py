"""How sharpness is spread over the photo at each working distance, and how that spread changes.

Pure: takes the rows of sfr_results.csv, returns the JSON section `field_distribution` of analysis.json.
One value per region, its MTF50 (cycles per original sensor pixel); nothing between the regions is
filled in. Sweeps are never pooled: whether two sweeps show the same pattern is the check on noise.
"""
from collections import defaultdict
import math

import numpy as np

from .objectives import HORIZONTAL, VERTICAL, key

SCHEMA_VERSION = 2
MIN_REGIONS = 3             # fewer have no pattern to compare
DEFINITIONS = dict(
    mtf50="Per region: mean of its horizontal and its vertical edges' mean MTF50, in cycles per original sensor pixel.",
    steady="Regions whose edges give a value at every distance of the sweep. Only these enter the field average and the "
           "curves, so a region that appears or disappears cannot change them.",
    relative_sd="Standard deviation over the steady regions divided by their mean (population form).",
    between_sweeps="Pearson correlation of the regional MTF50 values of two sweeps at one distance, over the regions steady in "
                   "both: 1 is the same pattern, 0 is unrelated.",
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


def field_distribution(rows, frames, recipe, chart, frame_size):
    """`rows`: sfr_results, `frames`: chart_detection. Lists run over positions, then over regions;
    a region that is steady always uses the same edges."""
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
    sweeps = []
    for s in range(recipe.repetitions):
        acquired = [i for i in range(len(positions)) if (s, i) in taken]
        always = {(region, edge) for region in regions for edge in (*HORIZONTAL, *VERTICAL)
                  if acquired and all(values[s, i, region, edge] for i in acquired)}
        grid, state, steady_edges = [], [], {}
        for region in regions:
            edges = [e for e in (*HORIZONTAL, *VERTICAL) if (region, e) in always]
            if any(e in edges for e in HORIZONTAL) and any(e in edges for e in VERTICAL):
                steady_edges[region] = edges
        steady = list(steady_edges)
        for i in range(len(positions)):
            line, states = [], []
            for region in regions:
                # A steady region always uses the same edges, so a lost edge cannot look like a change.
                groups = [[float(np.mean(values[s, i, region, e])) for e in names
                           if values[s, i, region, e] and (region not in steady_edges or e in steady_edges[region])]
                          for names in (HORIZONTAL, VERTICAL)]
                value = float(np.mean([np.mean(g) for g in groups])) if all(groups) else None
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
                sweeps=sweeps, between_sweeps=between)
