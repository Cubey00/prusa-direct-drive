"""One large object (e.g. a relief map of Delft) alone on a plate, scanned on a grid in mm."""
import pytest
import trimesh

from pathprogrammer import measure
from pathprogrammer.tactile_mnist import Acquisition, build_plan, grid_offsets, grid_size
from slicing import large_object, pipeline
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_measure import calibrate
from tests.test_plates_panel import panel  # noqa: F401 (fixture)


@pytest.fixture
def large_plate(tmp_path):
    def make(w=140.0, d=120.0, h=4.0, **options):
        stl = tmp_path / "delft.stl"
        trimesh.creation.box((w, d, h)).export(stl)
        out = tmp_path / f"plates-{w}-{d}-{h}-{len(list(tmp_path.iterdir()))}"
        result = pipeline.run(None, out, do_slice=False, on_status=lambda s: None,
                              large_options=large_object.Options(stl, **options))
        return result, out
    return make


def test_one_large_object_is_placed_alone_between_the_cones(win, large_plate):
    result, out = large_plate()
    (m,) = result["manifests"]
    (part,) = m["parts"]
    assert m["tactile_mnist"]["kind"] == "large_object" and m["tactile_mnist"]["mode"] == "grid"
    assert part["size"][:2] == pytest.approx([140, 120])
    assert part["mnist3d"]["mesh"] == "meshes/delft.stl" and (out / "meshes" / "delft.stl").exists()
    (x0, x1), (y0, y1) = m["usable_area"]
    assert (part["x"], part["y"]) == pytest.approx(((x0 + x1) / 2, (y0 + y1) / 2))


def test_size_options_scale_and_refuse_what_does_not_fit(tmp_path):
    stl = tmp_path / "map.stl"
    trimesh.creation.box((300.0, 200.0, 10.0)).export(stl)
    mesh, info = large_object.scaled(large_object.Options(stl, longest_side_mm=140, height_mm=5))
    assert info["size_mm"] == pytest.approx([140, 140 * 200 / 300, 5])
    _, turned = large_object.scaled(large_object.Options(stl, longest_side_mm=140, rotate_90=True))
    assert turned["size_mm"][:2] == pytest.approx([140 * 200 / 300, 140])
    with pytest.raises(ValueError, match="does not fit .* longest side at most 160"):
        large_object.scaled(large_object.Options(stl))


def test_a_too_large_object_is_rejected_with_the_reason(win, large_plate):
    result, _ = large_plate(w=200, d=120)
    assert not result["manifests"] and "does not fit" in result["rejected"][0]["reasons"][0]


def test_grid_spacing_in_mm_is_exact_and_centred():
    acq = Acquisition(protocol="grid", pitch_mm=10)
    assert grid_size(acq, 140, 120) == (12, 14)
    offsets = grid_offsets(acq, 140, 120, 12, 14)
    xs = sorted({dx for _, _, dx, _ in offsets})
    assert xs[0] == pytest.approx(-65) and xs[-1] == pytest.approx(65)
    assert all(b - a == pytest.approx(10) for a, b in zip(xs, xs[1:]))
    assert grid_size(Acquisition(protocol="grid", rows=3, columns=5), 140, 120) == (3, 5)   # 0 = rows x cols


def test_every_cm_of_a_140_by_120_map_is_planned(win, large_plate):
    result, out = large_plate()
    model = out / result["manifests"][0]["model"]
    settings, manifest = calibrate(model)
    plan = build_plan(manifest, model.parent, settings, None, Acquisition(protocol="grid", pitch_mm=10))
    assert plan.grid == (12, 14) and len(plan.targets) == 168
    assert not plan.failures and not plan.skipped


def test_points_next_to_a_cone_are_skipped_not_fatal(win, large_plate):
    """The full 160 x 143 mm: the corner touches would put the sensor on a cone. They are left out
    (the rest of the map is still measured) instead of stopping the whole scan."""
    result, out = large_plate(w=160, d=143)
    model = out / result["manifests"][0]["model"]
    settings, manifest = calibrate(model)
    plan = build_plan(manifest, model.parent, settings, None, Acquisition(protocol="grid", pitch_mm=10))
    assert plan.skipped and not plan.failures
    assert len(plan.targets) + len(plan.skipped) == plan.grid[0] * plan.grid[1]
    assert all(loc.status == "unsafe" for loc in plan.locations if f"{loc.touch_id}:" in " ".join(plan.skipped))
    assert "skipped" in plan.provenance(manifest, Acquisition(protocol="grid", pitch_mm=10))


def test_the_measure_box_switches_to_a_grid_scan_in_mm(win, large_plate):
    result, out = large_plate()
    model = out / result["manifests"][0]["model"]
    calibrate(model)
    win.measure.grid_pitch.setValue(0)
    assert win.open_model(model)
    box = win.measure
    assert box.benchmark.isVisible() or not win.isVisible()
    assert box.benchmark.title() == "Large object grid scan"
    assert box.grid_pitch.value() == 10 and not box.grid_rows.isEnabled()
    acq = box.acquisition()
    assert acq.protocol == "grid" and acq.pitch_mm == 10
    box.grid_pitch.setValue(0)
    assert box.grid_rows.isEnabled()
    assert measure  # module used by the fixtures


def test_large_object_dialog_shows_the_printed_size_and_refuses_too_large(qtbot, tmp_path):
    from pathprogrammer.ui.plates_panel import LargeObjectDialog
    stl = tmp_path / "delft.stl"
    trimesh.creation.box((300.0, 200.0, 10.0)).export(stl)
    dlg = LargeObjectDialog(stl, 22.0)
    qtbot.addWidget(dlg)
    assert "does not fit" in dlg.size_note.text()
    dlg.longest.setValue(140)
    dlg.height.setValue(5)
    assert "140.0 x 93.3 x 5.0 mm" in dlg.size_note.text()
    dlg.accept()
    assert dlg.options.longest_side_mm == 140 and dlg.options.height_mm == 5


def test_the_plates_panel_imports_a_large_object(panel, qtbot, tmp_path):
    stl = tmp_path / "delft.stl"
    trimesh.creation.box((120.0, 100.0, 4.0)).export(stl)
    assert panel.import_large(large_object.Options(stl))
    qtbot.waitUntil(lambda: panel.result is not None, timeout=30000)
    (m,) = panel.result["manifests"]
    assert m["tactile_mnist"]["kind"] == "large_object" and m["parts"][0]["id"] == "delft"


def test_buildings_standing_on_the_base_are_not_overhangs():
    """The Delft map: ~1750 building bodies whose bottoms are the base's top (the base has no top
    face under them). That prints fine; a real overhang still counts."""
    from slicing.layout import overhang_area
    base = trimesh.creation.box((40.0, 40.0, 2.4))
    base.apply_translation((0, 0, 1.2))
    house = trimesh.creation.box((5.0, 5.0, 1.2))
    house.apply_translation((3, 4, 3.0))
    assert overhang_area(trimesh.util.concatenate([base, house])) == pytest.approx(0, abs=0.01)
    post = trimesh.creation.box((4.0, 4.0, 10.0))
    post.apply_translation((0, 0, 5))
    bar = trimesh.creation.box((30.0, 4.0, 2.0))
    bar.apply_translation((0, 0, 11))
    assert overhang_area(trimesh.util.concatenate([post, bar])) > 100


def test_a_height_cap_flattens_tall_towers_so_every_point_can_be_touched(win, large_plate, tmp_path):
    """The Delft map: churches far above the streets put the 50 mm housing on them while pressing
    into a street. Capping them lets every grid point be touched."""
    base = trimesh.creation.box((100.0, 100.0, 2.4))
    base.apply_translation((0, 0, 1.2))
    tower = trimesh.creation.box((4.0, 4.0, 8.6))
    tower.apply_translation((0, 0, 4.3))
    stl = tmp_path / "city.stl"
    trimesh.util.concatenate([base, tower]).export(stl)
    mesh, info = large_object.scaled(large_object.Options(stl, cap_mm=5.5))
    assert mesh.extents[2] == pytest.approx(5.5) and info["capped_vertices"] == 4
    plans = {}
    for cap in (None, 5.5):
        out = tmp_path / f"plates-{cap}"
        result = pipeline.run(None, out, do_slice=False, on_status=lambda s: None,
                              large_options=large_object.Options(stl, cap_mm=cap))
        model = out / result["manifests"][0]["model"]
        settings, manifest = calibrate(model)
        plans[cap] = build_plan(manifest, model.parent, settings, None, Acquisition(protocol="grid", pitch_mm=10))
    assert plans[None].skipped and not plans[5.5].skipped
    assert len(plans[5.5].targets) == 100
