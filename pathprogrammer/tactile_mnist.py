"""Build and validate tactile benchmark locations in bed and calibrated head coordinates."""
from collections import Counter
from dataclasses import asdict, dataclass, field
import math
from pathlib import Path

import numpy as np

from . import measure
from .model_io import load_model


@dataclass(frozen=True)
class Acquisition:
    protocol: str = "centered"
    count: int = 5
    seed: int = 0
    rows: int = 4
    columns: int = 4
    pitch_mm: float = 0.0       # grid spacing; > 0 replaces rows x columns (large objects: 10 = every cm)
    margin_mm: float = 0.5
    uncertainty_mm: float = 0.3
    positioning_mm: float = 0.3
    steps: int = 10
    step_mm: float = 0.1
    hover_mm: float = 3.0
    compensation_travel_mm: float = 0.0

    @property
    def stroke_mm(self):
        return self.steps * self.step_mm + self.compensation_travel_mm

    @property
    def required_mm(self):
        return max(1.0, self.stroke_mm) + self.margin_mm


@dataclass(frozen=True)
class Location:
    touch_id: str
    sample_id: int
    label: int
    part_id: str
    bed_x: float
    bed_y: float
    offset_x: float
    offset_y: float
    nominal_z: float | None
    status: str
    row: int | None = None
    column: int | None = None
    reason: str | None = None


@dataclass
class Plan:
    locations: list
    targets: list
    failures: list[str]
    coverage: list[str]
    grid: tuple | None = None                       # (rows, columns) of a grid scan
    skipped: list[str] = field(default_factory=list)   # large objects: unsafe points left out, run goes on

    def provenance(self, manifest, acquisition):
        targets = {target.touch_id: asdict(target) for target in self.targets}
        return {
            "plate": manifest["tactile_mnist"], "acquisition": asdict(acquisition),
            "stroke_mm": acquisition.stroke_mm,
            "required_clearance_at_contact_mm": acquisition.required_mm,
            "samples": {part["id"]: part["mnist3d"] for part in manifest["parts"]},
            "locations": [{**asdict(location), "target": targets.get(location.touch_id)} for location in self.locations],
            "coverage": self.coverage, "grid": self.grid, "skipped": self.skipped,
        }


def _dot(a, b):
    return np.einsum("ij,ij->i", a, b)


def _cross(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


class Surface:
    """For a circular sensor, maximize each triangle's height over its intersected XY area."""

    def __init__(self, triangles):
        self.triangles = np.asarray(triangles)
        self.low = self.triangles[:, :, :2].min(axis=1)
        self.high = self.triangles[:, :, :2].max(axis=1)

    def height(self, center, radius):
        center = np.asarray(center, dtype=float)
        possible = np.all((self.low <= center + radius) & (self.high >= center - radius), axis=1)
        triangles = self.triangles[possible]
        if len(triangles) == 0:
            return None
        xy = triangles[:, :, :2] - center
        z = triangles[:, :, 2]
        radius_sq = radius ** 2 + 1e-10
        inside = np.sum(xy ** 2, axis=2) <= radius_sq
        maximum = float(z[inside].max()) if inside.any() else -math.inf
        for i, j in ((0, 1), (1, 2), (2, 0)):
            start, end = xy[:, i], xy[:, j]
            edge = end - start
            a = _dot(edge, edge)
            b = _dot(start, edge)
            disc = b ** 2 - a * (_dot(start, start) - radius_sq)
            good = (a > 1e-14) & (disc >= 0)
            root = np.sqrt(disc[good])
            for direction in (-1, 1):
                t = (-b[good] + direction * root) / a[good]
                on_segment = (0 <= t) & (t <= 1)
                z0, z1 = z[good, i][on_segment], z[good, j][on_segment]
                if len(z0):
                    maximum = max(maximum, float((z0 + t[on_segment] * (z1 - z0)).max()))
        # A nonvertical face can also reach its maximum inside the triangle at the uphill point
        # of the disk. If flat, the center of the disk suffices when it lies inside the triangle.
        first = triangles[:, 1] - triangles[:, 0]
        second = triangles[:, 2] - triangles[:, 0]
        normal = np.cross(first, second)
        nonvertical = np.abs(normal[:, 2]) > 1e-12
        xy, z = xy[nonvertical], z[nonvertical]
        a, b = first[nonvertical, :2], second[nonvertical, :2]
        gradient = -normal[nonvertical, :2] / normal[nonvertical, 2, None]
        norm = np.linalg.norm(gradient, axis=1)
        candidate = gradient * (radius / np.where(norm > 0, norm, 1.0))[:, None]
        delta = candidate - xy[:, 0]
        denom = _cross(a, b)
        u, v = _cross(delta, b) / denom, _cross(a, delta) / denom
        valid = (u >= -1e-10) & (v >= -1e-10) & (u + v <= 1 + 1e-10)
        if valid.any():
            maximum = max(maximum, float((z[valid, 0] + _dot(gradient[valid], delta[valid])).max()))
        return maximum if math.isfinite(maximum) else None

    def uncovered_fragments(self, centers, radius):
        """Return projected fragments whose coverage by the sensor disks cannot be certified."""
        outstanding = self.triangles[:, :, :2]
        if not centers:
            return outstanding
        for depth in range(4):
            covered = np.zeros(len(outstanding), dtype=bool)
            for center in centers:
                covered |= np.all(np.sum((outstanding - center) ** 2, axis=2) <= radius ** 2, axis=1)
            outstanding = outstanding[~covered]
            if not len(outstanding):
                break
            if depth == 3:
                break
            a, b, c = np.moveaxis(outstanding, 1, 0)
            ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
            outstanding = np.concatenate([np.stack(t, axis=1) for t in
                                          ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
        return outstanding


def _validate(acq, settings, benchmark):
    if acq.protocol not in ("centered", "random", "grid"):
        raise measure.MeasureError("Select a benchmark acquisition protocol.")
    if (acq.protocol == "grid") != (benchmark["mode"] == "grid"):
        raise measure.MeasureError("Choose a grid-scale plate for a grid scan or a small plate for centered and random touches.")
    if min(acq.count, acq.rows, acq.columns, acq.steps) < 1:
        raise measure.MeasureError("Touch count, grid dimensions, and steps must be positive.")
    if not (math.isfinite(acq.pitch_mm) and acq.pitch_mm >= 0):
        raise measure.MeasureError("Grid spacing must be 0 (use rows x columns) or positive.")
    if not all(math.isfinite(v) and v > 0 for v in (acq.margin_mm, acq.uncertainty_mm, acq.positioning_mm,
                                                   acq.step_mm, acq.hover_mm)):
        raise measure.MeasureError("Set positive clearance, uncertainty, positioning, step and hover values.")
    sensor = settings.sensor
    if (not math.isfinite(sensor.housing_diameter) or sensor.housing_diameter < sensor.active_diameter
            or not math.isfinite(sensor.polymer_protrusion) or sensor.polymer_protrusion <= 0):
        raise measure.MeasureError("Verify the sensor housing diameter and polymer protrusion for the benchmark.")
    radius = sensor.active_diameter / 2
    if not math.isclose(benchmark["active_diameter_mm"], 2 * radius, abs_tol=0.001):
        raise measure.MeasureError("The active sensor diameter has changed since this plate was prepared. Import a new plate.")
    if acq.positioning_mm >= radius:
        raise measure.MeasureError("Positioning uncertainty must be smaller than the sensor's active radius.")
    return radius


def _bed_plane(manifest, settings):
    """Fit the head Z at the bed from three real (not synthesized) contact heights."""
    fiducials = {f["name"]: f for f in manifest["fiducials"]}
    measured = {p: settings.calibration.cone_position(p) for p in ("F1", "F2", "F3")}
    if not all(measured.values()) or not fiducials.keys() >= measured.keys():
        raise measure.MeasureError("Calibrate all three cones to establish the benchmark bed plane.")
    xy = np.array([[fiducials[p]["x"], fiducials[p]["y"], 1.0] for p in measured])
    bed = np.array([measured[p][2] - fiducials[p]["z"] for p in measured])
    try:
        return np.linalg.solve(xy, bed)
    except np.linalg.LinAlgError as e:
        raise measure.MeasureError("Cannot establish the benchmark bed plane from these cones.") from e


def _within_disk(x, y, item, radius):
    dx = max(0.0, abs(x - item["x"]) - item["size"][0] / 2)
    dy = max(0.0, abs(y - item["y"]) - item["size"][1] / 2)
    return dx ** 2 + dy ** 2 <= radius ** 2


class _Clearance:
    def __init__(self, manifest, settings, session_cal, acq, radius):
        self.settings, self.acq = settings, acq
        machine, self.source = measure.machine_points(session_cal, settings, manifest)
        if machine is None:
            raise measure.MeasureError(self.source)
        self.to_head = measure.bed_transform(manifest, machine)
        self.plane = _bed_plane(manifest, settings)
        fids = {f["name"]: (f["x"], f["y"]) for f in manifest["fiducials"]}
        allowed_error = acq.positioning_mm
        # the fit is rigid (rotation + shift, measure.bed_transform): each cone used must lie within
        # the positioning uncertainty of it, else the clearances below cannot be trusted. When one
        # cone is not quite right, the run goes on with the best two (stopping costs the user far
        # more time; the user, 2026-12-09); only when no two cones agree does it stop.
        def offsets(to_head, names):
            out = {}
            for name in names:
                head = machine[name]
                measured_xy = settings.calibration.cone_position(name, bed=fids[name])[:2]
                out[name] = max(math.dist(head[:2], measured_xy), math.dist(head[:2], to_head(*fids[name])))
            return out

        off = offsets(self.to_head, machine)
        self.cones_used, self.cone_left_out = sorted(machine), None
        if max(off.values()) > allowed_error:
            best = None
            for left in sorted(machine):
                names = [n for n in sorted(machine) if n != left]
                to_head = measure.bed_transform_from(manifest, machine, names)
                o = offsets(to_head, names)
                if best is None or max(o.values()) < max(best[2].values()):
                    best = (left, to_head, o)
            left, to_head, o = best
            detail = ", ".join(f"cone {n[1:]} {d:.2f} mm" for n, d in sorted(off.items()))
            if max(o.values()) > allowed_error:
                raise measure.MeasureError(
                    f"The cone XY fit exceeds benchmark positioning uncertainty ({allowed_error:g} mm) even "
                    f"with two cones: {detail} off the best rotation + shift of the plate. Recalibrate "
                    "the cones, or check the distances between the cones on the printed plate.")
            self.to_head, self.cones_used, self.cone_left_out = to_head, sorted(o), left
            self.fit_note = (f"cone {left[1:]} left out of the XY fit (three-cone fit: {detail}; "
                             f"allowed {allowed_error:g} mm)")
            self.source = f"{self.source}; {self.fit_note}"
        else:
            self.fit_note = None
        self.active = radius + acq.positioning_mm
        sensor = settings.sensor
        self.housing = sensor.housing_diameter / 2 + acq.positioning_mm
        self.obstacles = list(manifest["parts"]) + list(manifest.get("fixtures", []))
        diameter = manifest["fiducial_shape"]["base_d"]
        self.obstacles.extend({"x": f["x"], "y": f["y"], "size": (diameter, diameter, f["z"])}
                              for f in manifest["fiducials"])
        self.travel_z = max(self.bed(item["x"], item["y"], self.housing + math.hypot(*item["size"][:2]) / 2)
                            + item["size"][2] for item in self.obstacles) + sensor.hover_clearance + acq.uncertainty_mm

    def bed(self, x, y, radius=0):
        a, b, c = self.plane
        return float(a * x + b * y + c + radius * math.hypot(a, b))

    def target(self, part, location, surface):
        bx, by, top = location.bed_x, location.bed_y, location.nominal_z
        x, y = self.to_head(bx, by)
        (x0, x1), (y0, y1) = self.settings.printer.travel
        xy_margin = self.acq.positioning_mm
        if not (x0 + xy_margin <= x <= x1 - xy_margin and y0 + xy_margin <= y <= y1 - xy_margin):
            raise measure.MeasureError(f"Head target X{x:.1f} Y{y:.1f} is out of reach.")
        acq, sensor = self.acq, self.settings.sensor
        min_z = max(self.bed(bx, by, self.active) + acq.required_mm,
                    self.bed(bx, by, self.housing) - sensor.polymer_protrusion + acq.stroke_mm + acq.margin_mm)
        min_z += acq.uncertainty_mm
        # The substrate or fixture must clear the full stroke even if contact is lower than planned.
        for item in self.obstacles:
            if item is not part and _within_disk(bx, by, item, self.active):
                raise measure.MeasureError("The active sensor footprint intersects a neighboring print, cone or fixture.")
            if item is not part and _within_disk(bx, by, item, self.housing):
                obstacle_z = self.bed(item["x"], item["y"], math.hypot(*item["size"][:2]) / 2) + item["size"][2]
                min_z = max(min_z, obstacle_z - sensor.polymer_protrusion + acq.stroke_mm + acq.uncertainty_mm)
        own_top = surface.height((location.offset_x, location.offset_y), self.housing)
        if own_top is not None:
            own_z = self.bed(bx, by, self.housing) + own_top
            min_z = max(min_z, own_z - sensor.polymer_protrusion + acq.stroke_mm + acq.uncertainty_mm)
        # The enlarged disk supplies an upper bound for the approach; the smaller disk must still
        # hit the digit and supplies a lower bound for expected first contact.
        low_top = surface.height((location.offset_x, location.offset_y), self.active - 2 * acq.positioning_mm)
        if low_top is None:
            raise measure.MeasureError("Digit overlap cannot be verified within the positioning uncertainty.")
        high_top = surface.height((location.offset_x, location.offset_y), self.active)
        if self.bed(bx, by) + low_top - acq.uncertainty_mm < min_z:
            raise measure.MeasureError("Expected first contact leaves insufficient verified clearance for the full stroke.")
        z = self.bed(bx, by, self.active) + high_top + acq.uncertainty_mm + acq.hover_mm
        travel_z = max(self.travel_z, z)
        if not (0 <= min_z - acq.stroke_mm < min_z < z <= travel_z <= self.settings.printer.z_max):
            raise measure.MeasureError("Travel, hover, or indentation Z is outside the printer's range.")
        return measure.HoverTarget(part["id"], bx, by, top, x, y, travel_z, z, self.source,
                                   touch_id=location.touch_id, contact_floor_z=min_z, hover_mm=acq.hover_mm,
                                   stroke_mm=acq.stroke_mm)


def grid_size(acq, width, height):
    """(rows, columns) of a grid scan over a width x height (X x Y) object."""
    if acq.pitch_mm > 0:
        return (max(1, math.ceil(height / acq.pitch_mm - 1e-9)),
                max(1, math.ceil(width / acq.pitch_mm - 1e-9)))
    return acq.rows, acq.columns


def grid_offsets(acq, width, height, rows, columns):
    """(row, column, dx, dy) from the object's centre: with a spacing exactly `pitch_mm` apart,
    centred on the object; else rows x columns cell centres."""
    if acq.pitch_mm > 0:
        p = acq.pitch_mm
        return [(r, c, (c - (columns - 1) / 2) * p, (r - (rows - 1) / 2) * p)
                for r in range(rows) for c in range(columns)]
    return [(r, c, width * ((c + 0.5) / columns - 0.5), height * ((r + 0.5) / rows - 0.5))
            for r in range(rows) for c in range(columns)]


def build_plan(manifest, model_dir, settings, session_cal, acq):
    """Return the complete plan, with empty locations and preflight failures, without moving.
    Large objects (kind "large_object"): a point that is not safe to touch is skipped (listed in
    `skipped`, status "unsafe") instead of failing the plan: the rest of the map is still measured."""
    benchmark = manifest["tactile_mnist"]
    radius = _validate(acq, settings, benchmark)
    large = benchmark.get("kind") == "large_object"
    clearance = _Clearance(manifest, settings, session_cal, acq, radius)
    plan = Plan([], [], [], [])
    for part in manifest["parts"]:
        meta = part["mnist3d"]
        path = Path(model_dir) / meta["mesh"]
        try:
            model = load_model(path)
            if model.sha256 != part["sha256"]:
                raise ValueError(f"prepared mesh has changed: {path.name}")
            surface = Surface(model.mesh.triangles)
        except (OSError, ValueError) as e:
            plan.failures.append(f"{part['id']}: cannot verify prepared mesh ({e}).")
            continue
        grid = acq.protocol == "grid"
        radius_for_draw = radius - acq.positioning_mm
        if grid:
            width, height = meta["size_mm"][:2]
            rows, columns = grid_size(acq, width, height)
            plan.grid = (rows, columns)
            candidates = grid_offsets(acq, width, height, rows, columns)
        elif acq.protocol == "random":
            rng = np.random.default_rng(np.random.SeedSequence([acq.seed, meta["sample_id"]]))
            draws = rng.random((max(256, acq.count * 50), 2))
            distance, angle = radius_for_draw * np.sqrt(draws[:, 0]), 2 * np.pi * draws[:, 1]
            candidates = ((None, None, dx, dy) for dx, dy in zip(distance * np.cos(angle), distance * np.sin(angle)))
        else:
            candidates = [(None, None, 0.0, 0.0)]
        accepted = []
        rejected_draws = Counter()
        for row, col, dx, dy in candidates:
            top = surface.height((dx, dy), radius)
            sequence = len(accepted) + 1
            suffix = f"r{row + 1}-c{col + 1}" if grid else f"{acq.protocol}-{sequence}"
            touch_id = f"{part['id']}-{suffix}"
            loc = Location(touch_id, meta["sample_id"], meta["label"], part["id"],
                           part["x"] + dx, part["y"] + dy, float(dx), float(dy), top,
                           "planned" if top is not None else "empty", row, col)
            if grid and top is None:
                plan.locations.append(loc)
                continue
            try:
                if top is None:
                    raise measure.MeasureError("No digit surface under the active footprint.")
                target = clearance.target(part, loc, surface)
            except measure.MeasureError as e:
                if acq.protocol == "random":
                    rejected_draws[str(e)] += 1
                elif large:
                    plan.locations.append(Location(**{**asdict(loc), "status": "unsafe", "reason": str(e)}))
                    plan.skipped.append(f"{touch_id}: {e}")
                else:
                    plan.locations.append(Location(**{**asdict(loc), "status": "unsafe", "reason": str(e)}))
                    plan.failures.append(f"{touch_id}: {e}")
                continue
            plan.locations.append(loc)
            plan.targets.append(target)
            accepted.append((dx, dy))
            if acq.protocol == "random" and len(accepted) == acq.count:
                break
        if acq.protocol == "random" and len(accepted) != acq.count:
            rejection = " ".join(reason for reason, _ in rejected_draws.most_common(2))
            plan.failures.append(f"{part['id']}: found {len(accepted)} of {acq.count} requested safe offsets. {rejection}")
        if grid and large:
            # a map has long base triangles that the subdivision below cannot certify: check its
            # vertices and triangle centres instead (each must lie under a touched disk)
            points = np.concatenate([surface.triangles[:, :, :2].reshape(-1, 2),
                                     surface.triangles[:, :, :2].mean(axis=1)])
            if accepted:
                d = np.min([np.hypot(*(points - c).T) for c in np.asarray(accepted)], axis=0)
                points = points[d > radius_for_draw]
            if len(points):
                x0, y0 = points.min(axis=0) + (part["x"], part["y"])
                x1, y1 = points.max(axis=0) + (part["x"], part["y"])
                plan.coverage.append(f"{part['id']}: {len(points)} surface points not under a touch, "
                                     f"bed X {x0:.1f}–{x1:.1f}, Y {y0:.1f}–{y1:.1f} mm.")
        elif grid:
            outstanding = surface.uncovered_fragments(accepted, radius_for_draw)
            if len(outstanding):
                x0, y0 = outstanding.min(axis=(0, 1)) + (part["x"], part["y"])
                x1, y1 = outstanding.max(axis=(0, 1)) + (part["x"], part["y"])
                plan.coverage.append(f"{part['id']}: coverage unverified near bed X {x0:.1f}–{x1:.1f}, "
                                     f"Y {y0:.1f}–{y1:.1f} mm.")
    return plan
