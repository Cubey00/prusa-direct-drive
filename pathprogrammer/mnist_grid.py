"""Contact photos laid out by bed position for a Tactile MNIST grid run."""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


CELL = 128
HEADER = 36


def _thumbnail(path):
    if path.suffix.lower() == ".fits":
        from astropy.io import fits

        pixels, header = fits.getdata(path, header=True)
        peak = (1 << int(header.get("BITDEPTH", 16))) - 1
        image = Image.fromarray((np.clip(pixels / peak, 0, 1) * 255).astype(np.uint8))
    else:
        with Image.open(path) as source:
            image = source.convert("RGB")
    image.thumbnail((CELL - 8, CELL - 26), Image.Resampling.LANCZOS)
    return image


def write_grid_contact_sheet(folder, locations, points, photos):
    """Write a position-aligned view at zero indentation, or return None for non-grid runs."""
    cells = [loc for loc in locations if loc.get("row") is not None and loc.get("column") is not None]
    if not cells:
        return None
    rows = max(loc["row"] for loc in cells) + 1
    columns = max(loc["column"] for loc in cells) + 1
    results = {point["touch_id"]: point for point in points if "touch_id" in point}
    contact_files = {
        photo["touch_id"]: photo["file"] for photo in photos
        if "touch_id" in photo and not photo.get("slide")
        and photo.get("z_travel_mm", photo.get("indentation_mm")) == 0
    }
    folder = Path(folder)
    sheet = Image.new("RGB", (columns * CELL, rows * CELL + HEADER), "#ffffff")
    draw = ImageDraw.Draw(sheet)
    draw.text((6, 4), "First contact (0 mm)", fill="#111111")
    draw.text((6, 18), "Bed X right, Y up", fill="#454545")
    for loc in cells:
        row, column = loc["row"], loc["column"]
        x, y = column * CELL, HEADER + (rows - 1 - row) * CELL
        touch_id = loc.get("touch_id")
        draw.rectangle((x, y, x + CELL - 1, y + CELL - 1), fill="#f2f2f2", outline="#b6b6b6")
        draw.text((x + 5, y + 4), f"Row {row + 1} / Col {column + 1}", fill="#111111")
        if touch_id in contact_files:
            try:
                image = _thumbnail(folder / contact_files[touch_id])
            except (OSError, ValueError, ImportError):
                label = "Photo unavailable"
            else:
                sheet.paste(image, (x + (CELL - image.width) // 2, y + 22 + (CELL - 26 - image.height) // 2))
                continue
        elif loc["status"] == "empty":
            label = "Empty"
        else:
            point = results.get(touch_id, {})
            result = str(point.get("result", "")).lower()
            if point.get("status") in ("missed", "no_contact") or "no contact" in result or "contact lost" in result:
                label = "Missed contact"
            elif loc["status"] in ("unsafe", "rejected") or result.startswith("skipped"):
                label = "Skipped"
            else:
                label = "No contact photo"
        draw.text((x + CELL // 2, y + CELL // 2), label, fill="#454545", anchor="mm")
    target = folder / "grid-contact.png"
    sheet.save(target)
    return target
