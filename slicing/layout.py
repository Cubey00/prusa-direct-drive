"""Fixed raster on the bed, fiducial positions, part checks and the split into plates.
Pure logic (numpy/trimesh only), no files and no slicer."""
import math
from dataclasses import dataclass, field

import numpy as np

from . import config as cfg


@dataclass(frozen=True)
class Grid:
    cols: int
    rows: int
    pitch: float
    x0: float          # centre of cell (0, 0) = front-left cell
    y0: float

    @property
    def capacity(self):
        return self.cols * self.rows

    @property
    def cell_free(self):
        """Largest part footprint (mm, square) a cell takes."""
        return self.pitch - cfg.MIN_GAP

    def cell(self, index):
        """(col, row) of the index-th cell: row by row from the front-left, left to right."""
        return index % self.cols, index // self.cols

    def centre(self, col, row):
        return self.x0 + col * self.pitch, self.y0 + row * self.pitch


def make_grid(area=cfg.USABLE_AREA, margin=(cfg.MARGIN_X, cfg.MARGIN_Y), pitch=cfg.CELL_PITCH, *, footprint=None):
    """As many cells as fit inside the margins of the usable area, the raster centred in it.
    A cell's whole width (pitch - MIN_GAP) stays inside the margins unless the layout
    deliberately spaces smaller parts farther apart via `footprint`."""
    (ax0, ax1), (ay0, ay1) = area
    free = pitch - cfg.MIN_GAP if footprint is None else footprint
    cols = int((ax1 - ax0 - 2 * margin[0] - free) // pitch) + 1
    rows = int((ay1 - ay0 - 2 * margin[1] - free) // pitch) + 1
    if free <= 0 or cols < 1 or rows < 1:
        raise ValueError(f"No cell of {pitch:g} mm fits inside the usable area and margins")
    x0 = (ax0 + ax1 - (cols - 1) * pitch) / 2
    y0 = (ay0 + ay1 - (rows - 1) * pitch) / 2
    return Grid(cols, rows, pitch, x0, y0)


def fiducials(area=cfg.USABLE_AREA, inset=cfg.FIDUCIAL_INSET, height=cfg.FIDUCIAL_HEIGHT):
    """Tip positions of the three cones: F1 front-left, F2 back-right, F3 back-left. F2 was front-right
    until 2026-12-09: homing after a print (Y to the door, then X to the right) ran the head into it."""
    (x0, x1), (y0, y1) = area
    return [
        {"name": "F1", "x": x0 + inset, "y": y0 + inset, "z": height},
        {"name": "F2", "x": x1 - inset, "y": y1 - inset, "z": height},
        {"name": "F3", "x": x0 + inset, "y": y1 - inset, "z": height},
    ]


# ---------------- part checks ----------------

def on_bed(mesh):
    """Copy with the bounding box centred on x = y = 0 and the lowest point at z = 0."""
    m = mesh.copy()
    lo, hi = m.bounds
    m.apply_translation([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])
    return m


def overhang_area(mesh, angle=cfg.OVERHANG_ANGLE, bed_tol=0.01, rest_tol=0.05):
    """mm^2 of downward faces steeper than `angle` from vertical, not lying on the bed and not
    resting on another part of the model. A model of many bodies (a city map: ~1750 buildings
    standing on a base plate, 2026-12-09) has the buildings' bottoms on the base's top: that is
    supported. A face counts as resting when straight below its corners and centre the model's
    surface is within `rest_tol` mm, or there is solid material right below it (the ray down
    crosses an odd number of surfaces: the Delft map's base has no top face under a building)."""
    limit = -math.sin(math.radians(90 - angle))     # normal z below this needs support
    down = mesh.face_normals[:, 2] < limit
    lifted = mesh.triangles[:, :, 2].min(axis=1) > mesh.bounds[0][2] + bed_tol
    candidates = np.flatnonzero(down & lifted)
    if len(candidates) == 0:
        return 0.0
    tri = mesh.triangles[candidates]
    centre = tri.mean(axis=1)
    # corners pulled 10 % towards the centre, so a ray does not run along a neighbouring edge
    points = np.concatenate([centre[:, None], centre[:, None] + 0.9 * (tri - centre[:, None])], axis=1)
    origins = (points - [0, 0, 1e-4]).reshape(-1, 3)
    rests = np.zeros(len(origins), dtype=bool)
    hits, rays, _ = mesh.ray.intersects_location(origins, np.tile([0.0, 0.0, -1.0], (len(origins), 1)),
                                                 multiple_hits=True)
    if len(rays):
        drop = origins[rays, 2] - hits[:, 2]
        rests[np.unique(rays[drop <= rest_tol])] = True
        crossings = np.bincount(rays[drop > rest_tol], minlength=len(origins))
        rests |= crossings % 2 == 1
    supported = rests.reshape(len(candidates), 4).all(axis=1)
    return float(mesh.area_faces[candidates[~supported]].sum())


@dataclass
class Check:
    ok: bool
    size: tuple                 # (x, y, z) extent in mm
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def check_part(mesh, grid, footprint=None):
    """Fits a cell, not too tall, prints without support."""
    size = tuple(float(v) for v in mesh.bounds[1] - mesh.bounds[0])
    res = Check(True, size)
    width, length = footprint or (grid.cell_free, grid.cell_free)
    if size[0] > width or size[1] > length:
        available = f"{width:g} x {length:g}" if footprint else f"{grid.cell_free:g}"
        res.reasons.append(f"footprint {size[0]:.1f} x {size[1]:.1f} mm exceeds the {available} mm cell")
    if size[2] > cfg.MAX_HEIGHT:
        res.reasons.append(f"height {size[2]:.1f} mm exceeds {cfg.MAX_HEIGHT:g} mm")
    area = overhang_area(mesh)
    if area > cfg.OVERHANG_MAX_AREA:
        res.reasons.append(f"{area:.1f} mm^2 overhang steeper than {cfg.OVERHANG_ANGLE:g} deg "
                           f"(needs support)")
    if not mesh.is_watertight:
        res.warnings.append("mesh is not watertight; the slicer will try to repair it")
    res.ok = not res.reasons
    return res


def split_plates(items, capacity):
    """Consecutive chunks of at most `capacity`."""
    return [items[i:i + capacity] for i in range(0, len(items), capacity)]
