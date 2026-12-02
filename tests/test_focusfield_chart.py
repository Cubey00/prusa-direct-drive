import json
import re
from pathlib import Path
import xml.etree.ElementTree as ET

import cv2
import numpy as np
import pytest

from focusfield.chart import detect_chart, edge_rois, load_chart
from focusfield.config import DEFAULT_CHART, Recipe, simulation_fixture
from focusfield.generate_chart import build_parser, generate_chart
from focusfield.hardware import SimCamera, SimStage


def test_supplied_chart_and_generated_chart_match(tmp_path):
    output = tmp_path / "target.svg"
    generate_chart(build_parser().parse_args(["--output", str(output)]))
    generated = load_chart(tmp_path / "target_layout.json")
    supplied = load_chart(DEFAULT_CHART)
    assert generated == supplied
    assert len(supplied["slanted_squares"]) == 31
    svg = ET.parse(output).getroot()
    assert svg.attrib["width"] == "100mm" and svg.attrib["height"] == "80mm"


def test_combined_print_keeps_mtf_coordinates_and_describes_the_checkerboard(tmp_path):
    output = tmp_path / "combined.svg"
    generate_chart(build_parser().parse_args(["--output", str(output), "--with-checkerboard",
                                              "--focus-distance-mm", "20.5"]))
    layout = load_chart(tmp_path / "combined_layout.json")
    board = layout.pop("checkerboard")
    assert layout == load_chart(DEFAULT_CHART)
    assert board == {"inner_corners": [7, 5], "square_mm": 3.7}
    svg = ET.parse(output).getroot()
    namespace = {"svg": "http://www.w3.org/2000/svg"}
    squares = svg.findall(".//svg:g[@id='lens-checkerboard']/svg:rect", namespace)
    assert len(squares) == 24
    # Stacked below the MTF panel, not beside it: the sheet is no wider than that panel.
    assert min(float(rect.attrib["y"]) for rect in squares) > layout["page_height"]
    assert float(svg.attrib["width"].removesuffix("mm")) == layout["page_width"]
    assert all(float(rect.attrib["width"]) == board["square_mm"] for rect in squares)
    assert len(svg.findall(".//svg:g[@id='lens-focus-star']/svg:path", namespace)) == 24
    assert "Set the working distance to 20.5 mm." in "".join(svg.itertext())
    assert float(svg.attrib["height"].removesuffix("mm")) > layout["page_height"]


@pytest.mark.parametrize(("field_width", "page_width", "size"), [("60", "100", (595, 842)),
                                                                 ("230", "270", (842, 595))])
def test_combined_pdf_uses_a4_and_preserves_layout(qapp, tmp_path, field_width, page_width, size):
    pdf = tmp_path / "targets.pdf"
    svg = tmp_path / "targets.svg"
    options = ["--with-checkerboard", "--field-width", field_width, "--page-width", page_width]
    generate_chart(build_parser().parse_args(["--output", str(pdf), *options]))
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-")
    dimensions = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", data)
    assert dimensions and tuple(map(float, dimensions.groups())) == pytest.approx(size, abs=1)
    layout = load_chart(tmp_path / "targets_layout.json")
    generate_chart(build_parser().parse_args(["--output", str(svg), *options]))
    assert layout == load_chart(tmp_path / "targets_layout.json")


def test_a4_export_refuses_to_shrink_an_oversized_target(tmp_path):
    pdf = tmp_path / "too_large.pdf"
    args = build_parser().parse_args(["--output", str(pdf), "--with-checkerboard",
                                     "--field-width", "300", "--page-width", "340"])
    with pytest.raises(ValueError, match="too large for one A4 page at actual size"):
        generate_chart(args)
    assert not pdf.exists() and not (tmp_path / "too_large_layout.json").exists()


def test_rendered_supplied_svg_has_four_correct_markers(qapp):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    image = QImage(1600, 1280, QImage.Format_RGBA8888)
    image.fill(0xffffffff)
    renderer = QSvgRenderer(str(DEFAULT_CHART.with_name("focus_field_chart.svg")))
    assert renderer.isValid()
    painter = QPainter(image)
    renderer.render(painter, QRectF(0, 0, 1600, 1280))
    painter.end()
    rgb = np.frombuffer(image.bits(), dtype=np.uint8).reshape(1280, 1600, 4)[..., :3]
    gray = rgb.mean(axis=2) / 255
    h, error = detect_chart(gray, load_chart(DEFAULT_CHART))
    assert error < 1
    assert h.shape == (3, 3)


def test_marker_identity_partial_coverage_and_local_edges():
    chart = load_chart(DEFAULT_CHART)
    camera = SimCamera(SimStage(simulation_fixture()), Recipe(), chart)
    gray = camera.capture().pixels[..., 1] / 255
    h, error = detect_chart(gray, chart)
    assert error < 1
    assert all(len(edge_rois(gray, h, square)) == 4 for square in chart["slanted_squares"])
    h, error = detect_chart(np.rot90(gray, 2), chart)
    assert error < 1
    wrong_layout = load_chart(DEFAULT_CHART)
    wrong_layout["fiducials"][0]["top_left_mm"][0] += 3
    with pytest.raises(ValueError, match=r"All four ArUco markers decoded.*exceeds the 3 sensor-pixel limit"):
        detect_chart(gray, wrong_layout)
    x, y = (round(v * camera.scale) for v in chart["fiducials"][0]["center_mm"])
    gray[:y + 80, :x + 80] = 0.8
    with pytest.raises(ValueError, match=r"Detected IDs \[1, 2, 3\], missing IDs \[0\]"):
        detect_chart(gray, chart)
    with pytest.raises(ValueError, match=r"Detected IDs none, missing IDs \[0, 1, 2, 3\]"):
        detect_chart(np.full_like(gray, 0.8), chart)


def test_threshold_retry_recovers_markers_and_still_checks_geometry(monkeypatch):
    chart = load_chart(DEFAULT_CHART)
    camera = SimCamera(SimStage(simulation_fixture()), Recipe(), chart)
    gray = camera.capture().pixels[..., 1] / 255
    detector = cv2.aruco.ArucoDetector
    thresholds = []

    class MissingOnFirstPass:
        def __init__(self, dictionary, params=None):
            self.retry = params is not None
            params = params if self.retry else cv2.aruco.DetectorParameters()
            thresholds.append(params.adaptiveThreshConstant)
            self.detector = detector(dictionary, params)

        def detectMarkers(self, image):
            corners, ids, rejected = self.detector.detectMarkers(image)
            if self.retry:
                return corners, ids, rejected
            keep = np.flatnonzero(ids.ravel() != 0)
            return tuple(corners[i] for i in keep), ids[keep], rejected

    monkeypatch.setattr(cv2.aruco, "ArucoDetector", MissingOnFirstPass)
    _, error = detect_chart(gray, chart)
    assert error < 1
    assert len(thresholds) == 2 and thresholds[1] > thresholds[0]

    chart["fiducials"][0]["top_left_mm"][0] += 3
    with pytest.raises(ValueError, match=r"All four ArUco markers decoded.*exceeds the 3 sensor-pixel limit"):
        detect_chart(gray, chart)


@pytest.mark.parametrize("args", [["--rows", "2"], ["--angle", "0"], ["--field-width", "-5"],
                                  ["--square-size", "99"], ["--marker-size", "40"]])
def test_generator_rejects_invalid_geometry(tmp_path, args):
    with pytest.raises(ValueError):
        generate_chart(build_parser().parse_args(["--output", str(tmp_path / "bad.svg"), *args]))
    assert not (tmp_path / "bad.svg").exists()


def test_markers_sit_one_square_in_from_the_corners_and_corner_squares_stay(tmp_path):
    """Corner tags were squashed, blurred and dark under the wide-angle lens and could not be decoded."""
    for height, size in (("45", 8.0), ("36.2", 5.5)):
        output = tmp_path / f"chart_{height}.svg"
        generate_chart(build_parser().parse_args(["--output", str(output), "--field-height", height]))
        layout = load_chart(tmp_path / f"chart_{height}_layout.json")
        cells = {(s["row"], s["col"]) for s in layout["slanted_squares"]}
        assert {(0, 0), (0, 6), (4, 0), (4, 6)} <= cells
        assert not {(1, 1), (1, 5), (3, 5), (3, 1)} & cells
        assert {f["size_mm"] for f in layout["fiducials"]} == {size}
        field = layout["visible_field"]
        step_x, step_y = field["width"] / 8, field["height"] / 6
        assert layout["fiducials"][0]["center_mm"] == pytest.approx(
            [field["left"] + 2*step_x, field["top"] + 2*step_y], abs=1e-3)


def test_explicit_marker_size_that_hits_a_square_is_refused(tmp_path):
    args = build_parser().parse_args(["--output", str(tmp_path / "c.svg"), "--marker-size", "12"])
    with pytest.raises(ValueError, match="overlaps an ArUco quiet zone"):
        generate_chart(args)
