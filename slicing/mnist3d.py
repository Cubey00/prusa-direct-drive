"""Prepare printable MNIST 3D meshes from a pinned, optional upstream dataset."""
from dataclasses import dataclass
from importlib import invalidate_caches
from importlib.util import find_spec
import math
from pathlib import Path
import re

import numpy as np
import trimesh

from .layout import on_bed

DATASET = "TimSchneider42/tactile-mnist-mnist3d"
DATASET_URL = f"https://huggingface.co/datasets/{DATASET}"
BENCHMARK_URL = "https://github.com/TimSchneider42/tactile-mnist"
REVISION = "1efb1e3735223b8cc0587b7445f5986340681b73"
SPLITS = ("printed_test", "printed_train", "test", "train", "holdout")
IMPORT_PACKAGES = ("datasets", "manifold3d")
BASE_TRIM_FRACTION = 0.30
ATTRIBUTION = ("MNIST 3D meshes by Tim Schneider and the Tactile MNIST contributors, licensed under "
               "CC BY 2.0. Changes: converted meters to millimeters, flattened rounded undersides for "
               "bed contact, centered and scaled XYZ, and exported printable STL and plate files.")


@dataclass(frozen=True)
class ImportOptions:
    split: str = "printed_test"
    revision: str = REVISION
    ids: tuple[int, ...] = ()
    limit: int | None = None
    mode: str = "small"
    active_diameter: float = 22.0
    xy_size: float = 0.5       # diameter fraction for small; longest side multiple for grid
    height: float = 3.0

    def __post_init__(self):
        if self.split not in SPLITS or not re.fullmatch(r"[0-9a-f]{40}", self.revision):
            raise ValueError("Select an upstream split and a full 40-character dataset commit SHA.")
        if self.mode not in ("small", "grid") or not math.isfinite(self.xy_size):
            raise ValueError("Choose a small or grid print scale.")
        if not (0 < self.xy_size < 1 if self.mode == "small" else self.xy_size > 1):
            raise ValueError("Small samples need a fraction between 0 and 1; grid samples need a multiple above 1.")
        if not all(math.isfinite(v) and v > 0 for v in (self.active_diameter, self.height)):
            raise ValueError("Active sensor diameter and printed height must be positive.")
        if any(not isinstance(i, int) or i < 0 for i in self.ids) or len(set(self.ids)) != len(self.ids):
            raise ValueError("Sample IDs must be distinct nonnegative integers.")
        if self.limit is not None and (self.limit < 1 or self.ids):
            raise ValueError("Choose either a positive sample limit or a list of IDs.")


def missing_import_packages():
    """Check optional packages without importing them into the app."""
    invalidate_caches()
    return tuple(package for package in IMPORT_PACKAGES if find_spec(package) is None)


def upstream_rows(options):
    try:
        from datasets import load_dataset
    except ModuleNotFoundError as e:
        if e.name != "datasets":
            raise
        raise RuntimeError("Install MNIST 3D support with python -m pip install datasets manifold3d "
                           "in the Python environment running the app.") from e
    return load_dataset(DATASET, split=options.split, revision=options.revision, streaming=True)


def _print_base(mesh):
    """Keep the digit above a flat build plane and cap the cut, preserving its upper surface."""
    lower, upper = mesh.bounds[:, 2]
    flat = np.all(np.isclose(mesh.triangles[:, :, 2], lower, atol=1e-7, rtol=0), axis=1)
    if float(mesh.area_faces[flat & (mesh.face_normals[:, 2] < 0)].sum()) > 1e-8:
        return mesh, None
    try:
        from manifold3d import Error, Manifold, Mesh64
    except ImportError as e:
        raise RuntimeError("Preparing a rounded MNIST 3D underside requires the optional 'manifold3d' package.") from e
    plane = float(lower + BASE_TRIM_FRACTION * (upper - lower))
    solid = Manifold(Mesh64(np.ascontiguousarray(mesh.vertices, dtype=np.float64),
                            np.ascontiguousarray(mesh.faces, dtype=np.uint64)))
    if solid.status() != Error.NoError:
        raise ValueError(f"cannot prepare a flat base for the source mesh ({solid.status().name})")
    cropped = solid.trim_by_plane((0, 0, 1), plane)
    if cropped.status() != Error.NoError or cropped.is_empty():
        raise ValueError("could not produce a closed mesh with a flat print base")
    result = cropped.to_mesh64()
    return trimesh.Trimesh(vertices=result.vert_properties[:, :3], faces=result.tri_verts), plane


def scaled_mesh(payload, options):
    vertices = np.asarray(payload["vertices"], dtype=np.float64)
    faces = np.asarray(payload["faces"], dtype=np.int64)
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all() or
            faces.ndim != 2 or faces.shape[1] != 3 or len(faces) == 0 or
            np.any(faces < 0) or np.any(faces >= len(vertices))):
        raise ValueError("invalid vertex or triangle data")
    mesh = trimesh.Trimesh(vertices=vertices * 1000, faces=faces)
    mesh.remove_unreferenced_vertices()
    if not np.all(mesh.extents > 0):
        raise ValueError("mesh has zero dimensions")
    mesh, base_trim_z = _print_base(mesh)
    mesh = on_bed(mesh)
    length = max(mesh.extents[:2])
    if options.mode == "small":
        length = 2 * np.linalg.norm(mesh.vertices[:, :2], axis=1).max()
    if not min(*mesh.extents, length) > 0:
        raise ValueError("mesh has zero dimensions")
    scale_xy = options.active_diameter * options.xy_size / length
    scale_z = options.height / mesh.extents[2]
    mesh.apply_scale((scale_xy, scale_xy, scale_z))
    return mesh, {"scale_xy": float(scale_xy), "scale_z": float(scale_z),
                  "base_trim_source_z_mm": base_trim_z, "size_mm": mesh.extents.tolist()}


def prepare(out_dir, options, report, rows=None):
    """Export each selected row as STL; return its provenance and per-ID errors."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    attribution = {
        "upstream": BENCHMARK_URL, "dataset": DATASET, "dataset_url": DATASET_URL,
        "revision": options.revision, "split": options.split, "license": "CC BY 2.0",
        "license_url": "https://creativecommons.org/licenses/by/2.0/", "attribution": ATTRIBUTION,
        "mode": options.mode, "active_diameter_mm": options.active_diameter,
        "xy_size": options.xy_size, "height_mm": options.height,
    }
    (out_dir.parent / "ATTRIBUTION.txt").write_text(
        f"{ATTRIBUTION}\n{BENCHMARK_URL}\n{DATASET_URL}\n{attribution['license_url']}\n"
        f"Dataset revision: {options.revision}\nSplit: {options.split}\n", encoding="utf-8")
    report(f"Importing {options.split} at {options.revision} ...")
    wanted = set(options.ids)
    results, rejected = {}, []
    selected = 0
    for row in upstream_rows(options) if rows is None else rows:
        sample_id = int(row["id"])
        if options.ids and sample_id not in wanted:
            continue
        wanted.discard(sample_id)
        selected += 1
        try:
            payload = row.get("mesh")
            if payload is None:
                payload = {key: row[f"mesh.{key}"] for key in ("vertices", "faces")}
            mesh, scales = scaled_mesh(payload, options)
            label = int(row["label"])
            if not 0 <= label <= 9:
                raise ValueError(f"invalid digit label {label}")
            name = f"mnist-{sample_id:05d}"
            mesh.export(out_dir / f"{name}.stl")
        except (ValueError, KeyError, TypeError, IndexError) as e:
            rejected.append({"file": str(sample_id), "sample_id": sample_id, "reasons": [str(e)]})
        else:
            results[name] = {"sample_id": sample_id, "label": label, **scales}
        if (options.ids and not wanted) or selected == options.limit:
            break
    rejected.extend({"file": str(i), "sample_id": i, "reasons": [f"ID absent from {options.split}"]}
                    for i in sorted(wanted))
    return attribution, results, rejected
