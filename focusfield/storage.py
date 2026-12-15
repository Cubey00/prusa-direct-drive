"""Free disk space without ever touching a measurement.

Only photos of setup work are removable: chart checks, XY mappings, lens calibrations, centering and
scouting, and simulated runs. Their results (JSON, reports) stay. A real scan is a measurement in any
state (completed, failed, stopped, overexposed) and is never listed. Anything not recognised is kept.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil

from .data import atomic_json

REMOVED_FILE = "photos_removed.json"
KINDS = {"check": "Failed chart checks", "xy": "XY mappings", "lens": "Lens calibrations",
         "setup": "Centering and scouting", "simulated": "Simulated runs"}
# The newest successful calibration (the one in use) keeps its photos: kind -> its result file.
KEEP_NEWEST = {"xy": "optical_xy_mapping.json", "lens": "lens.json"}
_ATTEMPT = re.compile(r"(check|xy|lens)-\d{8}T\d{6}[-_]\w+")
_RUN = re.compile(r"\d{8}T\d{6}_[0-9a-f]{10}")


@dataclass(frozen=True)
class Removable:
    folder: Path
    kind: str
    photos: tuple
    size: int


def kind_of(folder):
    """Key of KINDS, or None: a measurement or not recognised, so never removable."""
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        return None
    match = _ATTEMPT.fullmatch(folder.name)
    if match:
        # These folders never hold a run; one that does is not what its name says.
        return None if (folder / "manifest.json").exists() else match.group(1)
    if not _RUN.fullmatch(folder.name):
        return None
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    if manifest.get("simulated") is True:
        return "simulated"
    return "setup" if manifest.get("operation") in ("center", "scout") else None


def _photos(folder, kind):
    place = folder / "images" if kind in ("setup", "simulated") else folder
    if place.is_symlink() or not place.is_dir():
        return ()
    return tuple(sorted(p for p in place.iterdir() if p.suffix == ".tiff" and p.is_file() and not p.is_symlink()))


def removable(root):
    """Setup and test photos under the Focus-Field runs folder, oldest first."""
    root = Path(root)
    found = []
    for folder in sorted(root.iterdir(), key=lambda p: p.name) if root.is_dir() else ():
        kind = kind_of(folder)
        photos = _photos(folder, kind) if kind else ()
        if photos:
            found.append(Removable(folder, kind, photos, sum(p.stat().st_size for p in photos)))
    for kind, result in KEEP_NEWEST.items():
        items = [item for item in found if item.kind == kind]
        newest = ([item for item in items if (item.folder / result).is_file()] or items)[-1:]
        found = [item for item in found if item not in newest]
    return found


def remove(items):
    """Delete the photos of `items`; each folder keeps its results and a note. Returns bytes freed."""
    freed = 0
    for item in items:
        if kind_of(item.folder) != item.kind:       # checked again right before deleting
            continue
        names = []
        for photo in _photos(item.folder, item.kind):
            if photo not in item.photos:
                continue
            size = photo.stat().st_size
            photo.unlink()
            freed += size
            names.append(photo.name)
        if names:
            atomic_json(item.folder / REMOVED_FILE, dict(
                removed=datetime.now(timezone.utc).isoformat(), photos=names,
                reason="Setup photos removed by the operator to free disk space; the results are kept"))
    return freed


def free_bytes(root):
    path = Path(root).resolve()
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free
