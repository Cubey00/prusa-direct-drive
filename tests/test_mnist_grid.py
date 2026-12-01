from pathlib import Path

import numpy as np
from astropy.io import fits
from PIL import Image

from pathprogrammer.mnist_grid import CELL, HEADER, write_grid_contact_sheet


def test_first_contact_grid_uses_bed_coordinates_and_keeps_empty_and_missed_cells(tmp_path):
    locations = [
        {"touch_id": "front-left", "row": 0, "column": 0, "status": "planned"},
        {"touch_id": "front-right", "row": 0, "column": 1, "status": "empty"},
        {"touch_id": "back-left", "row": 1, "column": 0, "status": "planned"},
        {"touch_id": "back-right", "row": 1, "column": 1, "status": "planned"},
    ]
    Image.new("RGB", (32, 32), "red").save(tmp_path / "contact.tif")
    Image.new("RGB", (32, 32), "green").save(tmp_path / "step.tif")
    fits.writeto(tmp_path / "raw.fits", np.full((32, 32), 4095, dtype=np.uint16),
                 fits.Header({"BITDEPTH": 12}))
    photos = [
        {"touch_id": "front-left", "indentation_mm": 0.0, "file": "contact.tif"},
        {"touch_id": "front-left", "indentation_mm": 0.1, "file": "step.tif"},
        {"touch_id": "back-left", "indentation_mm": 0.0, "file": "raw.fits"},
    ]
    points = [{"touch_id": "back-right", "result": "skipped: No contact within 4 mm"}]

    report = write_grid_contact_sheet(tmp_path, locations, points, photos)

    assert report == tmp_path / "grid-contact.png"
    with Image.open(report) as image:
        assert image.size == (2 * CELL, HEADER + 2 * CELL)
        image_y = HEADER + 22 + (CELL - 26) // 2
        assert image.getpixel((CELL // 2, image_y + CELL)) == (255, 0, 0)
        assert image.getpixel((CELL // 2, image_y)) == (255, 255, 255)
        # Strip the row/column heading and compare the placeholder text in the two right cells.
        missed = image.crop((CELL + 1, HEADER + 30, 2 * CELL - 1, HEADER + CELL - 1))
        empty = image.crop((CELL + 1, HEADER + CELL + 30, 2 * CELL - 1, HEADER + 2 * CELL - 1))
        assert missed.tobytes() != empty.tobytes()


def test_non_grid_run_has_no_contact_sheet(tmp_path):
    assert write_grid_contact_sheet(tmp_path, [{"status": "planned"}], [], []) is None
    assert not list(Path(tmp_path).iterdir())
