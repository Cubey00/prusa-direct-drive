from dataclasses import replace

import cv2
import numpy as np
import pytest

from focusfield.acquisition import Capture, capture_metadata
from focusfield.chart import load_chart, register_chart
from focusfield.config import DEFAULT_CHART, Recipe, simulation_fixture
from focusfield.flat_calibration import FlatCalibrationController, fit_flat_lens
from focusfield.generate_chart import build_parser, generate_chart
from focusfield.hardware import SimCamera, SimStage
from focusfield.lens import LensCalibration
from focusfield.setup import simulation_xy_calibration
from machine_settings import SETTINGS


BOARD = {"inner_corners": [7, 5], "square_mm": 3.7}
SIZE = (1600, 1200)
MATRIX = np.array([[780., 0., 835.], [0., 780., 565.], [0., 0., 1.]])
# Mild enough that the frame corners are rays well inside 90 deg (-.045, .012, ... put them at
# ~87 deg, which the whole-frame check rightly refuses).
COEFFS = np.array([-.02, .006, -.001, .0003])


def projected_board(xy, z, offset=0., height=0.):
    grid = np.mgrid[:7, :5].T.reshape(-1, 2).astype(float)
    grid = (grid - grid.mean(axis=0)) * BOARD["square_mm"]
    points = np.column_stack((grid + offset + xy, 20 + z - 100 + np.zeros(len(grid)) + height))
    projected, _ = cv2.fisheye.projectPoints(points.reshape(1, -1, 3), np.array([.025, -.018, .12]),
                                             np.zeros(3), MATRIX, COEFFS)
    return projected.reshape(-1, 2)


def test_fit_flat_lens_validates_different_xy_positions_and_depths():
    offsets = [(0, 0), (-12, 0), (12, 0), (0, -10), (0, 10), (-9, -8), (9, 8)]
    groups = [[(z, projected_board(xy, z)) for z in (99.5, 100., 100.5)] for xy in offsets]
    lens = fit_flat_lens(groups, BOARD, SIZE, "TEST", 20., 3.)
    assert lens.model == "fisheye"
    np.testing.assert_allclose(lens.camera_matrix, MATRIX, atol=.01)
    np.testing.assert_allclose(lens.dist_coeffs, COEFFS, atol=.0001)
    assert max(lens.validation_rms_px) < .01
    far = groups[-1][-1][1]
    far += (far - far.mean(axis=0)) * .02            # a scale error: not XY play of the head
    report = {}
    with pytest.raises(ValueError, match="Held-out checkerboard view"):
        fit_flat_lens(groups, BOARD, SIZE, "TEST", 20., 3., report=report)
    assert report["heldout_view_rms_px"][-1][-1] > 3 and max(map(max, report["fit_view_rms_px"])) < .01


def imperfect_board(seed=3):
    """Like the paper chart on 2026-12-09: printed corners off the grid, paper not flat."""
    rng = np.random.default_rng(seed)
    offset = rng.normal(0, .05, (35, 2))
    grid = np.mgrid[:7, :5].T.reshape(-1, 2).astype(float) - [3, 2]
    height = .15 * (grid[:, 0]**2 / 9 + grid[:, 1]**2 / 4) / 2 + rng.normal(0, .03, 35)
    return offset, height


def test_fit_estimates_the_printed_board_and_the_head_play_between_photos():
    """2026-12-09: printed corners up to 0.17 mm off, paper heights +-0.1 mm and the head 0.09 mm
    off between the photos of one position made the rigid fit 5.76 px RMS; the fit now estimates
    them and still recovers the lens."""
    offset, height = imperfect_board()
    rng = np.random.default_rng(4)
    offsets = [(0, 0), (-12, 0), (12, 0), (0, -10), (0, 10), (-9, -8), (9, 8)]
    groups = [[(z, projected_board(np.add(xy, rng.normal(0, .05, 2) if z != 100. else 0), z, offset, height))
               for z in (99.5, 100., 100.5)] for xy in offsets]
    report = {}
    lens = fit_flat_lens(groups, BOARD, SIZE, "TEST", 20., 3., report=report)
    assert report["rigid_fit_rms_px"] > 1 and report["rigid_fit_rms_px"] > 30 * report["fit_rms_px"]
    # a paper bowl and barrel distortion look almost alike: not exact, but far inside the 3 px limit
    assert report["fit_rms_px"] < .1 and max(lens.validation_rms_px) < .2
    np.testing.assert_allclose(lens.camera_matrix, MATRIX, rtol=.005)
    shifts = np.array(report["view_shifts_mm"])
    assert shifts.shape == (5, 3, 2) and not shifts[:, 1].any() and np.abs(shifts).max() < .2


def test_a_lens_that_cannot_map_the_whole_frame_is_refused():
    """2026-12-09: a fit whose image radius stopped growing at 2027 px (53 deg) while the frame corners
    lie 2604 px out was saved as the standard lens; such a lens is now refused."""
    from focusfield.flat_calibration import frame_validity_problem, radius_slope
    bad = ([[2606.9, 0, 2097.3], [0, 2606.9, 1543.7], [0, 0, 1]], [-0.1167, -0.2121, 0.5885, -0.5092])
    problem = frame_validity_problem(*bad, (4056, 3040))
    assert problem and "stops growing at 2027 px" in problem and "2604 px" in problem
    assert frame_validity_problem(MATRIX, COEFFS, SIZE) is None
    assert radius_slope(COEFFS, np.radians(np.linspace(0, 85, 50))).min() > 0


def test_coverage_compares_where_the_board_was_seen_with_the_centred_circle():
    """2026-12-09: the region of interest is the largest circle centred in the frame. The board was
    seen out to 1668 px from the optical centre (the circle reaches 1593 px), but towards the top
    and bottom only to ~1000-1250 px: recorded per direction, not judged."""
    from focusfield.flat_calibration import COVERAGE_SECTORS, coverage, coverage_text
    matrix = [[1000, 0, 2100], [0, 1000, 1540], [0, 0, 1]]
    seen = np.array([[2100 + 1700, 1540], [2100, 1540 - 900], [2100 - 1000, 1540]])
    cov = coverage(seen, matrix, (4056, 3040))
    assert cov["roi_radius_px"] == 1520 and cov["measured_radially"]
    assert abs(cov["roi_farthest_px"] - (1520 + np.hypot(72, 20))) < 1e-6
    sectors = {sector["direction_deg"]: sector for sector in cov["sectors"]}
    assert len(sectors) == COVERAGE_SECTORS and sectors[0]["short_px"] == 0
    up = sectors[-90]
    edge = 20 + np.sqrt(1520**2 - 72**2)      # optical centre 72 px right of, 20 px below the circle's
    assert up["seen_to_px"] == 900 and abs(up["roi_edge_px"] - edge) < .1 and abs(up["short_px"] - (edge - 900)) < .1
    assert "measured radially" in coverage_text(cov)
    assert "extrapolated" in coverage_text(coverage(seen[1:], matrix, (4056, 3040)))


def test_a_board_that_cannot_be_right_is_refused():
    """A corner detected 1 mm off in every photo is not a printing error: refused, not absorbed."""
    from focusfield.flat_calibration import BOARD_MAX_OFFSET_MM
    offset = np.zeros((35, 2))
    offset[34] = [BOARD_MAX_OFFSET_MM + .5, 0]
    offsets = [(0, 0), (-12, 0), (12, 0), (0, -10), (0, 10), (-9, -8), (9, 8)]
    groups = [[(z, projected_board(xy, z, offset)) for z in (99.5, 100., 100.5)] for xy in offsets]
    with pytest.raises(ValueError, match="printed checkerboard would have to be"):
        fit_flat_lens(groups, BOARD, SIZE, "TEST", 20., 3.)


def test_a_failed_fit_names_its_worst_view_and_reports_every_view():
    """2026-12-09: a fit failed at 6.90 px RMS with nothing to show which view was off."""
    offsets = [(0, 0), (-12, 0), (12, 0), (0, -10), (0, 10), (-9, -8), (9, 8)]
    groups = [[(z, projected_board(xy, z)) for z in (99.5, 100., 100.5)] for xy in offsets]
    rng = np.random.default_rng(1)
    groups[2][2] = (groups[2][2][0], groups[2][2][1] + rng.normal(0, 30, groups[2][2][1].shape))
    report = {}
    with pytest.raises(ValueError, match=r"worst view: position 3 far"):
        fit_flat_lens(groups, BOARD, SIZE, "TEST", 20., 3., report=report)
    views = np.array(report["fit_view_rms_px"])
    assert views.shape == (5, 3) and np.argmax(views) == 2 * 3 + 2
    assert report["fit_rms_px"] > 3 and len(report["camera_matrix"]) == 3


def test_fisheye_profile_registers_the_slanted_edge_target():
    fixture = simulation_fixture()
    chart = load_chart(DEFAULT_CHART)
    ideal = SimCamera(SimStage(fixture), Recipe(), chart).capture().pixels[..., 1]
    height, width = ideal.shape
    y, x = np.indices((height, width), dtype=np.float64)
    lens = LensCalibration(fixture.camera_serial, (width, height), MATRIX, COEFFS, model="fisheye")
    source = lens.undistort(np.dstack((x, y)).reshape(-1, 2), MATRIX)
    raw = cv2.remap(ideal, source.reshape(height, width, 2).astype(np.float32), None, cv2.INTER_LINEAR)
    registration = register_chart(raw.astype(float)/255, chart, lens_calibration=lens)
    assert registration["full_field_visible"]
    assert registration["reprojection_rms_px"] < 3


@pytest.mark.parametrize(("stop_during_capture", "transfer"), [(False, True), (True, True), (False, False)])
def test_combined_controller_fits_before_mtf_and_stops_without_transfer(
        tmp_path, monkeypatch, stop_during_capture, transfer):
    output = tmp_path / "sheet.svg"
    generate_chart(build_parser().parse_args(["--output", str(output), "--with-checkerboard"]))
    recipe = Recipe(chart_path=str(tmp_path / "sheet_layout.json"))
    fixture = simulation_fixture()
    # the fixture's nominal lens is the simulated one, so the focal-length prior agrees with it
    fixture = replace(fixture, lens_focal_mm=MATRIX[0, 0] * fixture.pixel_size_um / 1000)
    xy = replace(simulation_xy_calibration(fixture), image_size_px=SIZE,
                 jacobian_px_per_mm=((39., 0.), (0., 39.)))

    class SafeStage(SimStage):
        def check_xy(self, x, y, z):
            assert 100 < x < 200 and 100 < y < 200 and 99 <= z <= 101

    stage = SafeStage(fixture)

    class Camera:
        simulated = True

        def open(self):
            pass

        def close(self):
            pass

        def fresh(self):
            pass

        def capture(self):
            return Capture(np.zeros((SIZE[1], SIZE[0], 3), dtype=np.uint8),
                           capture_metadata("RGB8", fixture.camera_serial, recipe.exposure_us, recipe.gain))

    def checkerboard(capture, board):
        point = projected_board((stage.x - 150., stage.y - 150.), stage.z)
        if stop_during_capture and stage.z < 100:
            controller.stop()
        return point[::-1] if stage.z > 100 else point

    def check_mtf(capture, chart, active_recipe):
        assert transfer
        assert stage.position_xyz() == (185., 150., 100.)
        assert active_recipe.lens_calibration.model == "fisheye"
        assert list(tmp_path.glob("lens-*/lens.json"))
        return {"full_field_visible": True, "homography": None, "project_chart": None,
                "reprojection_rms_px": .71}, None, 1

    monkeypatch.setattr("focusfield.flat_calibration.checkerboard_corners", checkerboard)
    monkeypatch.setattr("focusfield.flat_calibration.register_capture", check_mtf)
    positions = {"checkerboard": (150., 150.)}
    if transfer:
        positions["mtf"] = (185., 150.)
    controller = FlatCalibrationController(recipe, SETTINGS, fixture, stage, Camera(), tmp_path,
                                           xy_calibration=xy, panel_positions=positions)
    result = controller.run()
    import json
    record = json.loads(next(tmp_path.glob("lens-*/lens_samples.json")).read_text())
    folder = next(tmp_path.glob("lens-*"))
    assert all((folder / sample["image"]).is_file() and len(sample["corners_px"]) == 35
               for sample in record["samples"])
    if stop_during_capture:
        assert result.state == "ABORTED", result.message
        assert not list(tmp_path.glob("lens-*/lens.json"))
        assert str(folder) in result.message and record["outcome"] == "ABORTED"
        assert ("move_xy", 185., 150.) not in stage.calls
    else:
        assert result.state == "COMPLETED", result.message
        assert len(record["samples"]) == 3 * 7 and np.array(record["fit"]["fit_view_rms_px"]).shape == (5, 3)
        assert record["fit"]["coverage"]["sectors"] and "Board seen out to" in result.message
        # depths: wider than the recipe's +-0.5 mm sweep where the usable Z allows (99..101 here,
        # far keeps room to approach), every depth reached moving -Z from 0.3 mm above
        from focusfield.flat_calibration import LENS_Z_APPROACH_MM
        depths = record["depths_z_mm"]
        assert depths == {"near": 99.0, "mid": 100.0, "far": round(101 - LENS_Z_APPROACH_MM, 3)}
        z_moves = [call[1] for call in stage.calls if call[0] == "move"]
        for before, target in zip(z_moves, z_moves[1:]):
            if target in depths.values():
                assert before == round(target + LENS_Z_APPROACH_MM, 3), (before, target)
        lens = LensCalibration.load(result.details["lens_path"])
        assert lens == result.details["lens_calibration"]
        assert lens.camera_serial == fixture.camera_serial
        assert max(lens.validation_rms_px) < .01
        if transfer:
            assert result.details["preview_registration"]["full_field_visible"]
        else:
            assert "preview_registration" not in result.details
            assert ("move_xy", 185., 150.) not in stage.calls


def test_a_real_lens_calibration_refuses_8_bit_rgb_before_anything_moves(tmp_path):
    from focusfield.flat_calibration import LENS_NEEDS_RAW
    fixture = simulation_fixture()
    recipe = Recipe(pixel_format="RGB8")
    stage = SimStage(fixture)
    stage.simulated = False

    class RealCamera:
        simulated = False

        def open(self):
            pytest.fail("The camera was opened")

        def close(self):
            pass

    controller = FlatCalibrationController(recipe, SETTINGS, fixture, stage, RealCamera(), tmp_path,
                                           xy_calibration=simulation_xy_calibration(fixture),
                                           panel_positions={"checkerboard": (150., 150.)})
    result = controller.run()
    assert result.state == "FAILED" and LENS_NEEDS_RAW in result.message
    assert not [call for call in stage.calls if call[0].startswith("move")]
    assert not list(tmp_path.glob("lens-*"))


def test_checkerboard_is_found_in_a_full_size_rgb_frame(tmp_path):
    """A 4056 x 3040 RGB8 frame is searched on a halved copy; corners come back in full pixels,
    a few px off: good enough for checking the framing, which is all RGB8 is used for."""
    from focusfield.flat_calibration import checkerboard_corners
    board = {"inner_corners": [7, 5], "square_mm": 3.0}
    square = 300
    image = np.full((3040, 4056), 230, np.uint8)
    x0, y0 = 800, 600
    for row in range(6):
        for col in range(8):
            if (row + col) % 2 == 0:
                image[y0 + row*square:y0 + (row+1)*square, x0 + col*square:x0 + (col+1)*square] = 25
    image = cv2.GaussianBlur(image, (0, 0), 12)
    rgb = np.repeat(image[..., None], 3, axis=2)
    points = checkerboard_corners(Capture(rgb, capture_metadata("RGB8", "sim", 1000., 1.)), board)
    expected = np.array([(x0 + c*square, y0 + r*square) for r in range(1, 6) for c in range(1, 8)], float)
    distance = np.linalg.norm(points[:, None] - expected[None], axis=2).min(axis=1)
    assert len(points) == 35 and distance.max() < 3
