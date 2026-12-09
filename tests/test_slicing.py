import json
from pathlib import Path

import numpy as np
import pytest
import trimesh

from slicing import config as cfg
from slicing.layout import check_part, fiducials, make_grid, on_bed, overhang_area, split_plates
from slicing.plate import build_plates
from slicing.shapes import fiducial, half_sphere, simple_parts
from slicing.slicer import SlicerError, check_compatible, read_profile
from slicing.testset import write_testset


AREA = ((0.0, 250.0), (60.0, 160.0))      # front and back 60 mm blocked by the stops


@pytest.mark.parametrize("install", [Path("/Applications"), Path.home() / "Applications"])
def test_find_slicer_in_macos_application_folders(monkeypatch, install):
    from slicing import slicer
    exe = install / "PrusaSlicer.app/Contents/MacOS/PrusaSlicer"
    monkeypatch.setattr(cfg, "SLICER_EXE", None)
    monkeypatch.setattr(Path, "exists", lambda self: self == exe)
    monkeypatch.setattr(slicer.shutil, "which", lambda name: None)
    assert slicer.find_slicer() == exe


def test_macos_viewer_uses_selected_slicer_and_preserves_path_arguments(monkeypatch, tmp_path):
    from slicing import slicer
    exe = tmp_path / "Custom Apps/PrusaSlicer.app/Contents/MacOS/PrusaSlicer"
    gcode = tmp_path / "Print plates/plate_01.bgcode"
    monkeypatch.setattr(cfg, "SLICER_EXE", exe)
    monkeypatch.setattr(slicer.sys, "platform", "darwin")
    assert slicer.viewer_command(gcode) == [str(exe), "--gcodeviewer", str(gcode)]


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_existing_viewer_selection_on_other_platforms(monkeypatch, tmp_path, platform):
    from slicing import slicer
    exe = tmp_path / "prusa-slicer-console.exe"
    viewer = tmp_path / "prusa-gcodeviewer.exe"
    viewer.touch()
    monkeypatch.setattr(cfg, "SLICER_EXE", exe)
    monkeypatch.setattr(slicer.sys, "platform", platform)
    assert slicer.viewer_command("plate.bgcode") == [str(viewer), "plate.bgcode"]


def test_grid_fits_inside_margins_of_usable_area_and_is_centred():
    g = make_grid(area=AREA, margin=(20, 5), pitch=20)
    assert (g.cols, g.rows, g.capacity) == (10, 4, 40)
    xs = [g.centre(c, 0)[0] for c in range(g.cols)]
    ys = [g.centre(0, r)[1] for r in range(g.rows)]
    assert xs[0] - g.cell_free / 2 >= 20 and xs[-1] + g.cell_free / 2 <= 230
    assert ys[0] - g.cell_free / 2 >= 65 and ys[-1] + g.cell_free / 2 <= 155
    assert xs[0] + xs[-1] == pytest.approx(250) and ys[0] + ys[-1] == pytest.approx(220)


def test_default_grid_stays_out_of_blocked_strips_and_holds_the_testset():
    g = make_grid()
    (ax0, ax1), (ay0, ay1) = cfg.USABLE_AREA
    for i in range(g.capacity):
        x, y = g.centre(*g.cell(i))
        assert ax0 <= x - g.cell_free / 2 and x + g.cell_free / 2 <= ax1
        assert ay0 <= y - g.cell_free / 2 and y + g.cell_free / 2 <= ay1
    assert g.capacity >= 30


def test_grid_too_coarse_raises():
    with pytest.raises(ValueError):
        make_grid(area=((0, 50), (0, 50)), margin=(20, 20), pitch=25)


def test_fiducials_inside_usable_area():
    (ax0, ax1), (ay0, ay1) = cfg.USABLE_AREA
    r = cfg.FIDUCIAL_BASE_D / 2
    for p in fiducials():
        assert ax0 + r <= p["x"] <= ax1 - r and ay0 + r <= p["y"] <= ay1 - r


def test_cell_order_row_by_row_from_front_left():
    g = make_grid()
    assert g.cell(0) == (0, 0)
    assert g.cell(1) == (1, 0)
    assert g.cell(g.cols) == (0, 1)


def test_fiducials_in_margin_l_shape_clear_of_cells():
    g = make_grid()
    f = {p["name"]: p for p in fiducials()}
    assert f["F2"]["y"] == f["F3"]["y"] and f["F1"]["x"] == f["F3"]["x"]       # F2 back right (2026-12-09)
    assert f["F2"]["x"] > f["F1"]["x"] and f["F2"]["y"] > f["F1"]["y"]
    r = cfg.FIDUCIAL_BASE_D / 2
    for p in f.values():
        for i in range(g.capacity):
            cx, cy = g.centre(*g.cell(i))
            half = g.cell_free / 2 + r
            assert abs(p["x"] - cx) > half or abs(p["y"] - cy) > half


def test_fiducial_tip_height():
    assert fiducial().bounds[1][2] == pytest.approx(cfg.FIDUCIAL_HEIGHT)


def test_fiducial_tip_is_rounded():
    """A sharp tip did not print well: the top is a sphere cap, still watertight, base unchanged."""
    m = fiducial()
    assert m.is_watertight
    assert m.bounds[1][0] - m.bounds[0][0] == pytest.approx(cfg.FIDUCIAL_BASE_D, abs=0.01)
    near_top = m.vertices[m.vertices[:, 2] > cfg.FIDUCIAL_HEIGHT - 0.3]
    assert 2 * abs(near_top[:, :2]).max() > 1.0          # a sharp 8/5 cone: 0.48 mm across here


def test_overhang_dome_up_ok_dome_down_needs_support():
    dome = half_sphere(10)
    assert overhang_area(dome) == pytest.approx(0, abs=1e-6)
    flipped = dome.copy()
    flipped.apply_transform(trimesh.transformations.rotation_matrix(np.pi, [1, 0, 0]))
    assert overhang_area(on_bed(flipped)) > 10


def test_check_rejects_too_wide_and_overhang():
    g = make_grid()
    assert not check_part(on_bed(trimesh.creation.box((30, 5, 2))), g).ok
    t = trimesh.creation.box((2, 2, 10))
    t = trimesh.util.concatenate([t, trimesh.creation.box((10, 10, 2)).apply_translation([0, 0, 6])])
    res = check_part(on_bed(t), g)          # T-shape: the cap overhangs
    assert not res.ok and "support" in res.reasons[0]


def test_all_test_parts_pass_checks():
    g = make_grid()
    parts = simple_parts()
    assert len(parts) == 30 and len({n for n, _ in parts}) == 30
    for name, mesh in parts:
        res = check_part(on_bed(mesh), g)
        assert res.ok, (name, res.reasons)
        assert mesh.is_watertight, name


def test_split_plates():
    assert split_plates(list(range(5)), 2) == [[0, 1], [2, 3], [4]]


def test_build_plates_positions_roundtrip(tmp_path):
    write_testset(tmp_path / "set")
    trimesh.creation.box((40, 40, 2)).export(tmp_path / "set" / "99_te_groot.3mf")
    grid = make_grid()
    manifests, rejected = build_plates(tmp_path / "set", tmp_path / "out", grid)
    assert [r["file"] for r in rejected] == ["99_te_groot.3mf"]
    assert len(manifests) == 1
    m = json.loads((tmp_path / "out" / "plate_01.json").read_text())
    assert len(m["parts"]) == 30 and len(m["fiducials"]) == 3

    scene = trimesh.load(tmp_path / "out" / "plate_01.3mf")
    placed = {}
    for node in scene.graph.nodes_geometry:
        transform, geom = scene.graph[node]
        placed[node] = scene.geometry[geom].copy().apply_transform(transform).bounds
    for p in m["parts"]:
        lo, hi = placed[p["id"]]
        assert (lo[:2] + hi[:2]) / 2 == pytest.approx([p["x"], p["y"]], abs=1e-3)
        assert lo[2] == pytest.approx(0, abs=1e-6)
    for f in m["fiducials"]:
        lo, hi = placed[f["name"]]
        assert hi[2] == pytest.approx(f["z"])


def test_many_parts_fill_several_plates(tmp_path):
    src = tmp_path / "set"
    src.mkdir()
    grid = make_grid()
    n = grid.capacity + 20
    for i in range(n):
        trimesh.creation.box((3, 3, 2)).export(src / f"{i:03d}.3mf")
    manifests, _ = build_plates(src, tmp_path / "out", grid)
    assert [len(m["parts"]) for m in manifests] == [grid.capacity, 20]


def test_profile_missing_and_old_slicer(tmp_path):
    with pytest.raises(SlicerError, match="Export Config"):
        read_profile(tmp_path / "nope.ini")
    ini = tmp_path / "p.ini"
    ini.write_text("# generated\nprinter_model = COREONE\nbinary_gcode = 1\n")
    profile = read_profile(ini)
    assert profile["binary_gcode"] == "1"
    with pytest.raises(SlicerError, match="Core One"):
        check_compatible((2, 6, 1), profile)
    check_compatible((2, 9, 2), profile)


def test_profile_for_other_printer_or_bed_is_refused():
    with pytest.raises(SlicerError, match="not the Core One L"):
        check_compatible((2, 9, 7), {"printer_model": "COREONEL",
                                     "printer_settings_id": "Prusa CORE One L HF0.4 nozzle"})
    with pytest.raises(SlicerError, match="300 x 300"):
        check_compatible((2, 9, 7), {"printer_model": "COREONE", "bed_shape": "0x0,300x0,300x300,0x300"})
    check_compatible((2, 9, 7), {"printer_model": "COREONE", "bed_shape": "0x0,250x0,250x220,0x220"})


def test_dataset_mixes_stl_and_3mf_and_keeps_ids_unique(tmp_path):
    src = tmp_path / "set"
    src.mkdir()
    trimesh.creation.box((3, 3, 2)).export(src / "a.stl")
    trimesh.creation.box((4, 4, 2)).export(src / "B.STL")
    trimesh.creation.box((5, 5, 2)).export(src / "a.3mf")        # same stem as a.stl
    (src / "notes.txt").write_text("not a model")
    manifests, rejected = build_plates(src, tmp_path / "out", make_grid())
    ids = sorted(p["id"] for p in manifests[0]["parts"])
    assert ids == ["B", "a.3mf", "a.stl"] and rejected == []
    sizes = {p["id"]: p["size"][0] for p in manifests[0]["parts"]}
    assert sizes == {"a.3mf": 5, "a.stl": 3, "B": 4}
    scene = trimesh.load(tmp_path / "out" / "plate_01.3mf")
    assert {"a.3mf", "a.stl", "B"} <= set(scene.graph.nodes_geometry)


def test_mini_testset_writes_two_small_parts_and_clears_others(tmp_path):
    from slicing.testset import MINI_PARTS, write_mini_testset, write_testset
    write_testset(tmp_path)                                # a full set first
    (tmp_path / "eigen_onderdeel.3mf").write_bytes(b"")     # a file the user put there stays
    paths = write_mini_testset(tmp_path)
    assert [p.name for p in paths] == ["06_square_5mm.3mf", "21_dome_5mm.3mf"]
    assert sorted(f.name for f in tmp_path.glob("*.3mf")) ==         ["06_square_5mm.3mf", "21_dome_5mm.3mf", "eigen_onderdeel.3mf"]
    grid = make_grid()
    for p in paths:
        mesh = trimesh.load(p, force="mesh")
        assert check_part(on_bed(mesh), grid).ok and max(mesh.extents) <= 5.0 + 1e-6
    assert len(MINI_PARTS) == 2
    with pytest.raises(ValueError, match="Unknown"):
        write_testset(tmp_path, ["bestaat_niet"])


def test_mnist_import_preserves_ids_and_independent_z_scale(tmp_path):
    from slicing import mnist3d, pipeline

    mesh = trimesh.creation.box(extents=(0.008, 0.004, 0.002))
    rows = [{"id": i, "label": i, "mesh.vertices": mesh.vertices, "mesh.faces": mesh.faces} for i in (0, 1, 2)]
    small = pipeline.run(None, tmp_path / "small", do_slice=False, mnist_rows=rows,
                         mnist_options=mnist3d.ImportOptions())
    large = pipeline.run(None, tmp_path / "grid", do_slice=False, mnist_rows=rows,
                         mnist_options=mnist3d.ImportOptions(mode="grid", xy_size=2, ids=(1, 2, 8)))
    assert small["parts"] == 3 and not small["rejected"]
    assert all(len(manifest["parts"]) == 1 for manifest in large["manifests"])
    assert [row["sample_id"] for row in large["rejected"]] == [8]
    small_part = next(part for manifest in small["manifests"] for part in manifest["parts"]
                      if part["mnist3d"]["sample_id"] == 1)
    large_part = large["manifests"][0]["parts"][0]
    a, b = [part["mnist3d"] for part in (small_part, large_part)]
    assert a["sample_id"] == b["sample_id"] == a["label"] == b["label"] == 1
    assert a["scale_z"] == b["scale_z"]
    assert a["size_mm"][2] == b["size_mm"][2] == pytest.approx(3)
    assert np.linalg.norm(small_part["size"][:2]) == pytest.approx(11, abs=0.001)
    assert max(large_part["size"][:2]) == pytest.approx(44)
    assert large["manifests"][0]["tactile_mnist"]["revision"] == mnist3d.REVISION
    assert "CC BY 2.0" in (tmp_path / "grid" / "ATTRIBUTION.txt").read_text()
    assert (tmp_path / "grid" / b["mesh"]).is_file()
    with pytest.raises(FileExistsError):
        pipeline.run(None, tmp_path / "small", do_slice=False, mnist_rows=rows,
                     mnist_options=mnist3d.ImportOptions())


def test_mnist_rounded_mesh_gets_a_closed_flat_base_at_both_scales():
    pytest.importorskip("manifold3d")
    from slicing.mnist3d import ImportOptions, scaled_mesh

    original = trimesh.creation.icosphere(subdivisions=2, radius=0.005)
    payload = {"vertices": original.vertices, "faces": original.faces}
    small, small_meta = scaled_mesh(payload, ImportOptions())
    large, large_meta = scaled_mesh(payload, ImportOptions(mode="grid", xy_size=2))

    assert small_meta["base_trim_source_z_mm"] == large_meta["base_trim_source_z_mm"] == pytest.approx(-2)
    assert small.is_volume and large.is_volume
    assert (small.face_normals[np.all(np.isclose(small.triangles[:, :, 2], 0), axis=1), 2] < -0.99).any()
    assert small.vertices[:, 2] == pytest.approx(large.vertices[:, 2])
