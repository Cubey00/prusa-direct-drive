import json

from pathprogrammer.calibration import Transform
from pathprogrammer.executor import run_program
from pathprogrammer.hardware import SimHardware
from pathprogrammer.program import Program, TouchMode, TouchPoint

T = Transform(1 + 0j, 100 + 150j, -1)


def prog(n=3):
    return Program(points=[TouchPoint(10 * i, 5, TouchMode.FORCE if i % 2 else TouchMode.DEPTH,
                                      100 if i % 2 else 2, 1.0) for i in range(n)])


def test_runs_all_points_in_order(tmp_path):
    hw, events = SimHardware(time_scale=0), []
    s = run_program(prog(), T, hw, lambda *a: events.append(a), run_dir=tmp_path / "run")
    assert s.outcome == "completed" and s.done == 3
    moves = [c for c in hw.calls if c[0] == "move_xy"]
    assert [(round(c[1]), round(c[2])) for c in moves] == [(100, 145), (110, 145), (120, 145)]
    assert hw.calls[0] == ("open",) and hw.calls[-1] == ("close",)
    assert [e[1] for e in events if e[0] == "point_started"] == [0, 1, 2]
    log = json.loads(open(s.log_path + "/run_log.json").read())
    assert log["outcome"] == "completed" and len(log["points"]) == 3
    assert log["points"][0]["machine"] == [100, 145]


def test_stops_on_failure(tmp_path):
    hw = SimHardware(time_scale=0, fail_at=2)
    s = run_program(prog(4), T, hw, run_dir=tmp_path / "run")
    assert s.outcome == "failed" and s.done == 1
    assert len([c for c in hw.calls if c[0] == "touch"]) == 2
    assert hw.calls[-1] == ("close",)


def test_abort(tmp_path):
    hw = SimHardware(time_scale=0)
    s = run_program(prog(), T, hw, should_abort=lambda: True, run_dir=tmp_path / "run")
    assert s.outcome == "aborted" and s.done == 0


def test_run_folder_images_and_heightmap(tmp_path):
    import trimesh
    from pathprogrammer.model_io import Orientation, oriented_mesh
    mesh = oriented_mesh(trimesh.creation.box(extents=(40, 30, 3)), Orientation())
    p = prog(2)
    p.points[1].image_step = 25.0            # point 2 is a 100 g force point -> 4 images
    hw = SimHardware(time_scale=0)
    s = run_program(p, T, hw, run_dir=tmp_path / "r", mesh=mesh, run_name="r")
    d = tmp_path / "r"
    assert s.outcome == "completed"
    for f in ("run_log.json", "images.json", "heightmap.csv", "heightmap.png"):
        assert (d / f).exists()
    idx = json.loads((d / "images.json").read_text())["images"]
    assert [i["file"] for i in idx] == [f"images/point_02_0{k}.tiff" for k in range(1, 5)]
    assert [i["force_g"] for i in idx] == [25, 50, 75, 100]
    # point 2 is at face (10, 5); the head stands at the machine position it maps to
    assert (idx[0]["x"], idx[0]["y"]) == (10, 5) and idx[0]["machine"] == [110, 145]
    assert all((d / i["file"]).exists() for i in idx)
    assert json.loads((d / "run_log.json").read_text())["points"][1]["images"][0] == idx[0]["file"]


# ---------------- S08: image save failures and the run status ----------------

def _image_prog():
    p = prog(3)
    for pt in p.points:
        pt.image_step = 50.0 if pt.mode is TouchMode.FORCE else 1.0     # 2 images per point
    return p


def test_a_failed_image_save_is_an_invalid_entry_and_fails_the_run(tmp_path, monkeypatch):
    import tifffile
    from pathprogrammer import imagesave, validate_run
    real = tifffile.imwrite

    def flaky(path, arr, *a, **k):
        if path.name == "point_02_02.tiff":
            raise OSError(28, "No space left on device")
        return real(path, arr, *a, **k)

    monkeypatch.setattr(imagesave.tifffile, "imwrite", flaky)
    s = run_program(_image_prog(), T, SimHardware(time_scale=0), run_dir=tmp_path / "run")
    assert s.outcome == "failed" and s.status == "failed" and s.done == 1        # stopped after point 2
    assert "point_02_02.tiff" in s.message and "No space left" in s.message
    d = tmp_path / "run"
    idx = json.loads((d / "images.json").read_text())
    by_file = {i["file"]: i for i in idx["images"]}
    bad = by_file["images/point_02_02.tiff"]
    assert bad["valid"] is False and "No space left" in bad["invalid_reason"]
    assert all(i["valid"] for f, i in by_file.items() if f != "images/point_02_02.tiff")
    assert (idx["status"], idx["images_valid"], idx["images_invalid"]) == ("failed", 3, 1)
    log = json.loads((d / "run_log.json").read_text())
    assert log["status"] == "failed" and log["images_invalid"] == 1
    assert log["points"][1]["invalid_images"] == ["images/point_02_02.tiff"]
    report = validate_run.validate(d)
    assert report.ok, report.text()               # correctly marked: warnings, not errors
    assert report.summary["images_invalid"] == 1 and report.summary["status"] == "failed"
    assert any("marked invalid" in w["message"] for w in report.warnings)


def test_a_complete_run_marks_every_image_valid(tmp_path):
    from pathprogrammer import validate_run
    s = run_program(_image_prog(), T, SimHardware(time_scale=0), run_dir=tmp_path / "run")
    assert s.outcome == "completed" and s.status == "complete" and (s.images_valid, s.images_invalid) == (6, 0)
    idx = json.loads((tmp_path / "run" / "images.json").read_text())
    assert idx["status"] == "complete" and all(i["valid"] and i["invalid_reason"] is None for i in idx["images"])
    report = validate_run.validate(tmp_path / "run")
    assert report.ok and not report.warnings, report.text()


def test_run_does_not_start_without_a_run_log(tmp_path):
    blocker = tmp_path / "runs"
    blocker.write_text("a file where the runs folder should be")
    hw = SimHardware(time_scale=0)
    s = run_program(prog(), T, hw, run_dir=blocker / "run")
    assert s.outcome == "error" and s.status == "failed" and "Cannot write the run log" in s.message
    assert hw.calls == []                          # nothing moved


def test_validator_flags_a_missing_executor_image_and_an_interrupted_run(tmp_path):
    from pathprogrammer import validate_run
    run_program(_image_prog(), T, SimHardware(time_scale=0), run_dir=tmp_path / "run")
    d = tmp_path / "run"
    (d / "images" / "point_01_01.tiff").unlink()
    log = json.loads((d / "run_log.json").read_text())
    log.update(outcome=None, status="running")           # as left by a crash
    (d / "run_log.json").write_text(json.dumps(log))
    report = validate_run.validate(d)
    text = " | ".join(e["message"] for e in report.errors)
    assert not report.ok and "point_01_01.tiff: missing" in text and "never finished" in text
    assert validate_run.main([str(d)]) == 1
