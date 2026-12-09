"""Whole run: dataset folder -> plate 3MFs + manifests -> sliced G-code -> summary.json.
Used by `python -m slicing` and by the path programmer's import buttons."""
import json
from pathlib import Path

from machine_settings import SETTINGS
from . import config as cfg
from .layout import Grid, make_grid
from .plate import build_plates, write_manifest
from .filaments import Bundle, FilamentError, printer_suffix, write_filament_ini
from .startgcode import write_start_ini
from .slicer import SlicerError, check_compatible, find_slicer, read_profile, slice_plate, slicer_version

_OUTPUT_PATTERNS = ("filament.ini", "start_gcode.ini", "plate_*.3mf", "plate_*.json", "plate_*.gcode", "plate_*.bgcode",
                    "plate_*_slicer.log", "summary.json")


def clean_output(out_dir):
    """Remove the files of an earlier run, so a smaller dataset leaves no stale plates behind."""
    out_dir = Path(out_dir)
    for pattern in _OUTPUT_PATTERNS:
        for f in out_dir.glob(pattern):
            f.unlink()


def prepare_filament(filament, profile, out_dir):
    """filament.ini for preset `filament` (a name from PrusaSlicer's bundle) next to the plates,
    or None to keep the profile's own filament. Raises SlicerError if it can't be used."""
    if not filament:
        return None
    try:
        bundle = Bundle()
        suffix = printer_suffix(profile)
        if not filament.endswith(suffix):
            raise FilamentError(f"Filament {filament!r} is not for this printer and nozzle ({suffix})")
        return write_filament_ini(bundle, filament, Path(out_dir) / "filament.ini")
    except FilamentError as e:
        raise SlicerError(str(e)) from None


def run(dataset, out_dir, pitch=cfg.CELL_PITCH, profile=cfg.SLICER_PROFILE, do_slice=True,
        on_status=print, filament=None, *, mnist_options=None, mnist_rows=None, large_options=None):
    """Returns the summary dict (also written to summary.json) plus 'manifests' (not written).
    filament: a PrusaSlicer filament preset name (e.g. 'Generic PETG @COREONE HF0.4'); None keeps
    the one in the profile. Slicing problems don't raise: they end up in 'slice_error' (none
    sliced) or 'slice_failed'. large_options (slicing.large_object.Options): one large object
    alone on the plate for a grid scan; `dataset` is then only its name."""
    out_dir = Path(out_dir)
    grid = make_grid(pitch=pitch)
    if large_options is not None:
        from . import large_object

        out_dir.mkdir(parents=True, exist_ok=False)          # one folder per import, like MNIST 3D
        dataset = out_dir / "meshes"
        benchmark, samples, rejected_early = large_object.prepare(dataset, large_options, on_status)
        footprint = large_object.max_footprint()
        (x0, x1), (y0, y1) = cfg.USABLE_AREA
        grid = Grid(1, 1, min(footprint) + cfg.MIN_GAP, (x0 + x1) / 2, (y0 + y1) / 2)
        manifests, rejected = build_plates(dataset, out_dir, grid, benchmark=benchmark,
                                           samples=samples, footprint=footprint)
        rejected = rejected_early + rejected
    elif mnist_options is None:
        out_dir.mkdir(parents=True, exist_ok=True)
        clean_output(out_dir)
        manifests, rejected = build_plates(dataset, out_dir, grid)
    else:
        from .mnist3d import prepare

        # A new directory per import keeps every saved trial linked to its own printed geometry.
        out_dir.mkdir(parents=True, exist_ok=False)
        dataset = out_dir / "meshes"
        benchmark, samples, upstream_rejected = prepare(dataset, mnist_options, on_status, mnist_rows)
        if mnist_options.mode == "small":
            footprint = (grid.cell_free, grid.cell_free)
            # Keep neighboring digit envelopes clear when a whole active radius of random shifts
            # is allowed. The original cell-size restrictions still apply to the printed mesh.
            pitch = max(pitch, 2 * mnist_options.active_diameter + 2)
            grid = make_grid(pitch=pitch, footprint=footprint[0])
        else:
            (x0, x1), (y0, y1) = cfg.USABLE_AREA
            footprint = (x1 - x0 - 2 * cfg.MARGIN_X, y1 - y0 - 2 * cfg.MARGIN_Y)
            grid = Grid(1, 1, min(footprint) + cfg.MIN_GAP, (x0 + x1) / 2, (y0 + y1) / 2)
        manifests, rejected = build_plates(dataset, out_dir, grid, benchmark=benchmark,
                                           samples=samples, footprint=footprint)
        rejected = upstream_rejected + rejected
    on_status(f"Raster {grid.cols} x {grid.rows} = {grid.capacity} parts per plate, pitch {grid.pitch:g} mm")
    n_parts = sum(len(m["parts"]) for m in manifests)
    on_status(f"{n_parts} parts on {len(manifests)} plate(s), {len(rejected)} rejected")
    for r in rejected:
        on_status(f"  rejected {r['file']}: {'; '.join(r['reasons'])}")

    failed, slice_error, used_filament = [], None, None
    if do_slice and manifests:
        try:
            exe = find_slicer()
            version = slicer_version(exe)
            profile_values = read_profile(profile)
            check_compatible(version, profile_values)
            filament_ini = prepare_filament(filament, profile_values, out_dir)
            used_filament = filament or profile_values.get("filament_settings_id", "").strip('"')
            on_status(f"Filament: {used_filament}")
            start_ini, notes = write_start_ini(profile_values, out_dir, SETTINGS.printing)
            on_status("Start of print: " + "; ".join(notes))
        except SlicerError as e:
            slice_error = str(e)
            on_status(f"Not sliced: {e}")
        else:
            for m in manifests:
                model = out_dir / m["model"]
                on_status(f"Slicing {model.name} ({len(m['parts'])} parts) ...")
                try:
                    gcode, log = slice_plate(model, exe, profile, filament_ini, start_ini)
                except SlicerError as e:
                    on_status(f"  {e}")
                    failed.append(m["model"])
                    try:                             # keep the reason: the status line is gone later
                        (out_dir / f"{model.stem}_slicer.log").write_text(f"FAILED\n{e}\n")
                    except OSError:
                        pass
                    continue
                (out_dir / f"{model.stem}_slicer.log").write_text(log)
                m.update(gcode=gcode.name, slicer="PrusaSlicer " + ".".join(map(str, version)),
                         profile=str(profile), filament=used_filament)
                write_manifest(m, out_dir)
                on_status(f"  -> {gcode.name}")
                lines = log.splitlines()
                for i, line in enumerate(lines):     # e.g. "Low bed adhesion" with the part names
                    if line.startswith("Print warning"):
                        on_status("  " + "\n  ".join(l for l in lines[i:i + 6] if l.strip()))

    summary = {"dataset": [str(f) for f in dataset] if isinstance(dataset, (list, tuple)) else str(dataset), "out": str(out_dir), "plates": [m["model"] for m in manifests],
               "parts": n_parts, "rejected": rejected, "sliced": do_slice and slice_error is None,
               "slice_error": slice_error, "slice_failed": failed,
               "filament": None if slice_error or not do_slice else used_filament}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return {**summary, "manifests": manifests}


def load_result(out_dir):
    """The result of an earlier run() from the files it left in out_dir (summary.json and the
    plate_NN.json manifests), or None if there is no complete one. Used to show the last plates
    again when the path programmer starts."""
    out_dir = Path(out_dir)
    try:
        summary = json.loads((out_dir / "summary.json").read_text())
        manifests = [json.loads((out_dir / Path(model).with_suffix(".json").name).read_text())
                     for model in summary["plates"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not manifests or any(not (out_dir / m["model"]).exists() for m in manifests):
        return None
    return {**summary, "out": str(out_dir), "manifests": manifests}
