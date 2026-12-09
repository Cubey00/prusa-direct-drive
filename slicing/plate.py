"""Load a dataset, place the parts on the raster and write one plate 3MF + manifest per bed."""
import json
from dataclasses import dataclass
from pathlib import Path

import trimesh

from pathprogrammer.model_io import load_model
from . import config as cfg
from .layout import check_part, fiducials, make_grid, on_bed, split_plates
from .shapes import fiducial


MODEL_SUFFIXES = (".3mf", ".stl")      # STL has no units: read as mm


@dataclass
class Part:
    id: str              # file stem (whole file name if two files share a stem), unique in the dataset
    source: Path
    sha256: str
    mesh: trimesh.Trimesh    # centred on x = y = 0, lowest point at z = 0
    size: tuple
    warnings: list


def dataset_files(source):
    """The .3mf and .stl files (any case) of `source`, sorted by name. `source` is a dataset folder,
    one model file, or a list of model files (a selection of single parts)."""
    if isinstance(source, (list, tuple)):
        files = [Path(f) for f in source]
    elif Path(source).is_file():
        files = [Path(source)]
    else:
        files = Path(source).iterdir()
    return sorted((f for f in files if f.is_file() and f.suffix.lower() in MODEL_SUFFIXES),
                  key=lambda f: f.name.lower())


def dataset_name(source):
    """How a dataset is named in messages: the folder or file name, or 'N files' for a selection."""
    if isinstance(source, (list, tuple)):
        return Path(source[0]).name if len(source) == 1 else f"{len(source)} files"
    return Path(source).name


def load_dataset(folder, grid, footprint=None):
    """All .3mf/.stl files in `folder` (or the selected files, see dataset_files)
    -> (accepted parts, rejected [{file, reasons}])."""
    files = dataset_files(folder)
    if not files:
        if isinstance(folder, (list, tuple)):
            raise ValueError("No .3mf or .stl files selected")
        raise ValueError(f"No .3mf or .stl files in {folder}")
    stems = [f.stem.lower() for f in files]
    parts, rejected = [], []
    for f in files:
        part_id = f.name if stems.count(f.stem.lower()) > 1 else f.stem
        try:
            model = load_model(f)
        except Exception as e:
            rejected.append({"file": f.name, "reasons": [f"could not load: {e}"]})
            continue
        mesh = on_bed(model.mesh)
        chk = check_part(mesh, grid, footprint)
        warnings = chk.warnings + ([model.units_note] if model.units_note else [])
        if chk.ok:
            parts.append(Part(part_id, f, model.sha256, mesh, chk.size, warnings))
        else:
            rejected.append({"file": f.name, "reasons": chk.reasons})
    return parts, rejected


def _translate(mesh, x, y):
    m = mesh.copy()
    m.apply_translation([x, y, 0])
    return m


def build_plate(parts, grid, number, out_dir, benchmark=None, samples=None):
    """Write plate_NN.3mf and plate_NN.json; returns the manifest dict."""
    out_dir = Path(out_dir)
    name = f"plate_{number:02d}"
    scene = trimesh.Scene()
    placed = []
    for i, p in enumerate(parts):
        col, row = grid.cell(i)
        x, y = grid.centre(col, row)
        scene.add_geometry(_translate(p.mesh, x, y), geom_name=p.id, node_name=p.id)
        placed.append({"id": p.id, "source": str(p.source), "sha256": p.sha256,
                       "cell": [col, row], "x": round(x, 3), "y": round(y, 3),
                       "size": [round(v, 3) for v in p.size], "warnings": p.warnings})
        if benchmark is not None:
            placed[-1]["mnist3d"] = {**samples[p.id], "mesh": p.source.relative_to(out_dir).as_posix()}
    fids = fiducials()
    cone = fiducial()
    for f in fids:
        scene.add_geometry(_translate(cone, f["x"], f["y"]), geom_name=f["name"], node_name=f["name"])

    model_path = out_dir / f"{name}.3mf"
    scene.export(model_path)
    manifest = {
        "plate": number,
        "model": model_path.name,
        "gcode": None,
        "coordinates": "bed mm: origin front-left of the print area, +X right, +Y back, "
                       "z = 0 on the bed; x/y are the centre of a part's bounding box",
        "bed_size": list(cfg.BED_SIZE),
        "usable_area": [list(r) for r in cfg.USABLE_AREA],
        "grid": {"cols": grid.cols, "rows": grid.rows, "pitch": grid.pitch,
                 "x0": grid.x0, "y0": grid.y0, "cell_order": "row by row from the front-left"},
        "fiducials": fids,
        "fiducial_shape": {"type": "cone", "base_d": cfg.FIDUCIAL_BASE_D,
                           "height": cfg.FIDUCIAL_HEIGHT},
        "parts": placed,
    }
    if benchmark is not None:
        manifest["tactile_mnist"] = benchmark
    write_manifest(manifest, out_dir)
    return manifest


def write_manifest(manifest, out_dir):
    path = Path(out_dir) / f"plate_{manifest['plate']:02d}.json"
    path.write_text(json.dumps(manifest, indent=2))
    return path


def build_plates(folder, out_dir, grid=None, *, benchmark=None, samples=None, footprint=None):
    """Dataset folder (or list of model files) -> plate files in out_dir. Returns (manifests, rejected)."""
    grid = grid or make_grid()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    parts, rejected = load_dataset(folder, grid, footprint) if dataset_files(folder) or benchmark is None else ([], [])
    if benchmark is not None:
        for item in rejected:
            item["sample_id"] = samples.get(Path(item["file"]).stem, {}).get("sample_id")
    manifests = [build_plate(chunk, grid, n, out_dir, benchmark, samples)
                 for n, chunk in enumerate(split_plates(parts, grid.capacity), start=1)]
    return manifests, rejected
