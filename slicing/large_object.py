"""One large object (e.g. a relief map of Delft) alone on a plate, between the three cones, for a
tactile grid scan: the sensor touches it every `Grid spacing` mm (overlap is fine) so the surface
can be rebuilt from the touches. Builds on the Tactile MNIST grid-plate path (manifest key
`tactile_mnist` with `kind` "large_object", mode "grid")."""
from dataclasses import dataclass
import math
from pathlib import Path

import numpy as np

from pathprogrammer.model_io import load_model
from . import config as cfg
from .layout import on_bed

KIND = "large_object"


def max_footprint():
    """Largest X x Y (mm) one object may have: the usable area minus the cone strips."""
    (x0, x1), (y0, y1) = cfg.USABLE_AREA
    return x1 - x0 - 2 * cfg.MARGIN_X, y1 - y0 - 2 * cfg.MARGIN_Y


@dataclass(frozen=True)
class Options:
    source: Path
    longest_side_mm: float | None = None   # scale X/Y together so the longest side is this; None = as is
    height_mm: float | None = None         # scale Z to this total height; None = as is
    rotate_90: bool = False                 # turn a quarter turn about Z first (portrait <-> landscape)
    cap_mm: float | None = None             # flatten everything above this height (after scaling)
    active_diameter: float = 22.0

    def __post_init__(self):
        for v in (self.longest_side_mm, self.height_mm, self.cap_mm):
            if v is not None and not (math.isfinite(v) and v > 0):
                raise ValueError("Longest side, height and cap must be positive (or left empty).")
        if not (math.isfinite(self.active_diameter) and self.active_diameter > 0):
            raise ValueError("The active sensor diameter must be positive.")


def scaled(options):
    """(mesh on the bed and centred, info) for these options; raises ValueError when it can't fit."""
    model = load_model(options.source)
    mesh = model.mesh.copy()
    if options.rotate_90:
        mesh.apply_transform([[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])
    mesh = on_bed(mesh)
    width, depth, height = (float(v) for v in mesh.extents)
    if min(width, depth, height) <= 0:
        raise ValueError("The model has zero size in X, Y or Z.")
    sxy = options.longest_side_mm / max(width, depth) if options.longest_side_mm else 1.0
    sz = options.height_mm / height if options.height_mm else 1.0
    mesh.apply_scale((sxy, sxy, sz))
    mesh = on_bed(mesh)
    capped = 0
    if options.cap_mm is not None and options.cap_mm < mesh.extents[2]:
        # Towers taller than the cap are cut off flat (every vertex above goes down to the cap):
        # the 50 mm sensor housing hangs only ~5 mm above the gel, and pressing into a street next
        # to a tall church would put it on the church (2026-12-09, the Delft map). Prisms stay
        # prisms; a sloped roof that crosses the cap gets a flat top.
        above = mesh.vertices[:, 2] > options.cap_mm
        capped = int(above.sum())
        vertices = mesh.vertices.copy()
        vertices[above, 2] = options.cap_mm
        mesh.vertices = vertices
    size = [float(v) for v in mesh.extents]
    fx, fy = max_footprint()
    if size[0] > fx + 1e-6 or size[1] > fy + 1e-6:
        fit = min(fx / size[0], fy / size[1]) * max(size[:2])
        raise ValueError(f"{size[0]:.1f} x {size[1]:.1f} mm does not fit the {fx:g} x {fy:g} mm between "
                         f"the cones: make the longest side at most {math.floor(fit * 10) / 10:g} mm"
                         + ("" if options.rotate_90 or size[0] >= size[1] else
                            " (or turn it a quarter turn)"))
    if size[2] > cfg.MAX_HEIGHT:
        raise ValueError(f"Height {size[2]:.1f} mm exceeds {cfg.MAX_HEIGHT:g} mm.")
    info = {"source": str(options.source), "source_sha256": model.sha256, "rotate_90": options.rotate_90,
            "scale_xy": sxy, "scale_z": sz, "size_mm": size, "cap_mm": options.cap_mm,
            "capped_vertices": capped,
            "triangles": int(len(mesh.faces)), "units_note": model.units_note or None}
    return mesh, info


def prepare(out_dir, options, report):
    """Write the scaled mesh to out_dir/<stem>.stl; return (benchmark, samples, rejected) like
    slicing.mnist3d.prepare, so pipeline.run lays it out the same way."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report(f"Preparing {Path(options.source).name} as one large object ...")
    stem = Path(options.source).stem
    try:
        mesh, info = scaled(options)
    except (ValueError, OSError) as e:
        return _benchmark(options, None), {}, [{"file": Path(options.source).name, "sample_id": 0,
                                               "reasons": [str(e)]}]
    mesh.export(out_dir / f"{stem}.stl")
    report(f"  {info['size_mm'][0]:.1f} x {info['size_mm'][1]:.1f} x {info['size_mm'][2]:.1f} mm "
           f"(X/Y scale {info['scale_xy']:.4g}, Z scale {info['scale_z']:.4g}, {info['triangles']} triangles"
           + (f", flattened above {options.cap_mm:g} mm" if info["capped_vertices"] else "") + ")")
    sample = {"sample_id": 0, "label": None, "scale_xy": info["scale_xy"], "scale_z": info["scale_z"],
              "size_mm": info["size_mm"]}
    return _benchmark(options, info), {stem: sample}, []


def _benchmark(options, info):
    return {"kind": KIND, "mode": "grid", "active_diameter_mm": options.active_diameter,
            "source": str(options.source), "object": info}
