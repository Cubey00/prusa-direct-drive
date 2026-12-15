"""validate_run: the standalone run-folder check (no Qt, no printer). Builds Measure procedure
folders by hand and breaks them one way at a time."""
import hashlib
import json

import pytest

from pathprogrammer import run_status, validate_run

TIFF = b"II*\x00" + bytes(16)


def _photo(name, point=1, step=0, depth=0.0, force=10.0, **extra):
    rec = {"file": name, "time": "2026-12-03T10:00:00.000", "point": point, "object": "square_5mm",
           "step": step, "indentation_mm": depth, "force_g": force, "head_x": 10.0, "head_y": 20.0,
           "head_z": 90.0 - depth, "contact_z": 90.0, "bed_x": 30.0, "bed_y": 70.0, **extra}
    return run_status.mark_saved(rec)


def make_run(folder, photos=None, failed=(), status="complete", points=None, manifest=True):
    """A consistent Measure procedure folder; returns it."""
    folder.mkdir(parents=True)
    photos = photos if photos is not None else [_photo("a.tif"), _photo("b.tif", step=1, depth=0.1, force=40.0)]
    for p in photos:
        (folder / p["file"]).write_bytes(TIFF)
    if points is None:
        points = [{"point": 1, "object": "square_5mm", "result": "all 1 steps done", "steps_done": 1,
                   "photos": len(photos)}]
    data = {"start": "2026-12-03T10:00:00", "end": "2026-12-03T10:05:00", "plate": None,
            "calibration": "saved", "camera_orientation": None,
            "manifest": {"file": "run_manifest.json", "schema_version": 1},
            "max_force_g": 300.0, "step_mm": 0.1, "steps_per_part": 1, "raw_photos": False,
            "result": "All parts measured.", "points": points, "photos": photos, "status": status,
            **run_status.counts(photos, failed), "failed_photos": list(failed)}
    (folder / "procedure.json").write_text(json.dumps(data, indent=2))
    (folder / "measurements.csv").write_text(run_status.csv_text(photos))
    if manifest:
        plate_json = folder / "plate_01.json"
        plate_json.write_text('{"plate": 1}')
        m = {"schema_version": 1, "kind": "measure_procedure", "run": {"id": folder.name},
             "software": {}, "calibration": {}, "acquisition": {}, "sensor": {},
             "plate": {"model": None, "model_sha256": None, "manifest": "x", "manifest_copy": "plate_01.json",
                       "manifest_sha256": hashlib.sha256(plate_json.read_bytes()).hexdigest()}}
        (folder / "run_manifest.json").write_text(json.dumps(m))
    return folder


def errors(folder):
    return " | ".join(e["message"] for e in validate_run.validate(folder).errors)


def edit(folder, fn, name="procedure.json"):
    data = json.loads((folder / name).read_text())
    fn(data)
    (folder / name).write_text(json.dumps(data))


def test_a_consistent_run_passes(tmp_path, capsys):
    d = make_run(tmp_path / "run")
    report = validate_run.validate(d)
    assert report.ok and not report.warnings, report.text()
    assert report.kind == "measure_procedure" and report.summary["photos_valid"] == 2
    assert validate_run.main([str(d)]) == 0
    assert "RESULT: OK" in capsys.readouterr().out
    assert validate_run.main([str(d), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["summary"]["status"] == "complete"


def test_the_checker_changes_nothing(tmp_path):
    d = make_run(tmp_path / "run")
    (d / "a.tif").unlink()
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    validate_run.validate(d)
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before


def test_malformed_json(tmp_path, capsys):
    d = make_run(tmp_path / "run")
    (d / "procedure.json").write_text('{"start": "2026-12-03", "photos": [')
    assert "is not valid JSON" in errors(d)
    assert validate_run.main([str(d), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_nan_is_not_standard_json(tmp_path):
    d = make_run(tmp_path / "run")
    text = (d / "procedure.json").read_text().replace('"force_g": 40.0', '"force_g": NaN')
    (d / "procedure.json").write_text(text)
    e = errors(d)
    assert "not valid JSON" in e and "photos[1].force_g is not a finite number" in e


def test_missing_image(tmp_path):
    d = make_run(tmp_path / "run")
    (d / "b.tif").unlink()
    assert "b.tif: missing but it is listed as a valid image" in errors(d)


def test_empty_and_wrong_format_images(tmp_path):
    d = make_run(tmp_path / "run")
    (d / "a.tif").write_bytes(b"")
    (d / "b.tif").write_bytes(b"JFIF not a tiff")
    e = errors(d)
    assert "a.tif: empty" in e and "b.tif: not a TIFF" in e


def test_fits_header_sanity_without_astropy(tmp_path):
    good = b"SIMPLE  =                    T" + b" " * 50
    good += b" " * (2880 - len(good))
    d = make_run(tmp_path / "run", photos=[_photo("a_raw.fits"), _photo("b_raw.fits", step=1)])
    (d / "a_raw.fits").write_bytes(good)
    (d / "b_raw.fits").write_bytes(good[:1000])
    e = errors(d)
    assert "a_raw.fits" not in e and "b_raw.fits: truncated FITS" in e


def test_duplicate_file_names_and_ids(tmp_path):
    photos = [_photo("a.tif", image_id="x1"), _photo("a.tif", step=1, image_id="x1")]
    d = make_run(tmp_path / "run", photos=photos,
                 points=[{"point": 1, "result": "all 1 steps done", "photos": 2}])
    e = errors(d)
    assert "duplicate image a.tif" in e and "duplicate image_id x1" in e


def test_interrupted_run(tmp_path):
    d = make_run(tmp_path / "run", status="running")
    report = validate_run.validate(d)
    assert not report.ok and "never finished" in errors(d) and report.summary["status"] == "running"


def test_ended_early_statuses_are_warnings(tmp_path):
    for status in ("partial", "aborted", "failed"):
        d = make_run(tmp_path / status, status=status)
        report = validate_run.validate(d)
        assert report.ok and any(status in w["message"] for w in report.warnings)


def test_unknown_status(tmp_path):
    d = make_run(tmp_path / "run", status="done")
    assert "unknown status 'done'" in errors(d)


def test_complete_with_an_invalid_photo_is_an_error(tmp_path):
    failed = [run_status.mark_failed({"file": "c.tif", "point": 1, "force_g": 50.0}, "disk full")]
    d = make_run(tmp_path / "run", failed=failed)
    assert "status is 'complete' but the records say 'failed'" in errors(d)


def test_a_failed_photo_must_have_a_reason_and_must_not_be_valid(tmp_path):
    d = make_run(tmp_path / "run", status="failed",
                 failed=[{"file": "c.tif", "point": 1, "valid": False, "invalid_reason": ""}])
    assert "marked invalid without an invalid_reason" in errors(d)
    d = make_run(tmp_path / "run2", status="failed", failed=[{"file": "c.tif", "point": 1}])
    e = errors(d)
    assert "is not marked valid: false" in e and "c.tif: missing" in e


def test_wrong_counts(tmp_path):
    d = make_run(tmp_path / "run")
    edit(d, lambda data: data.update(photos_valid=5, photos_invalid=1))
    e = errors(d)
    assert "photos_valid is 5 but the records give 2" in e and "photos_invalid is 1" in e


def test_point_photo_count_must_match(tmp_path):
    d = make_run(tmp_path / "run", points=[{"point": 1, "result": "all 1 steps done", "photos": 3}])
    assert "point 1 says 3 photos, 2 photo records" in errors(d)


def test_a_stale_force_is_recorded_not_judged(tmp_path):
    stale = _photo("b.tif", step=1, force=None, force_stale=True, force_note="last value 5.0 s old")
    assert stale["valid"] is True and "label_valid" not in stale
    d = make_run(tmp_path / "run", photos=[_photo("a.tif"), stale])
    report = validate_run.validate(d)
    assert report.ok and not report.warnings, report.text()
    # the CSV has no force for it; a force there is an error
    csv_path = d / "measurements.csv"
    lines = csv_path.read_text().splitlines()
    cells = lines[2].split(";")
    assert cells[0] == "b.tif" and cells[4] == ""
    cells[4] = "7.0"
    lines[2] = ";".join(cells)
    csv_path.write_text("\n".join(lines) + "\n")
    assert "b.tif: has a force although procedure.json has none" in errors(d)


def test_a_doubtful_acquisition_record_is_not_a_problem(tmp_path):
    """The research group judges the labels: a force that changed during the exposure is data."""
    moved = _photo("b.tif", step=1, depth=0.1, force=40.0, acquisition={"force": {"change_g": 8.0}})
    d = make_run(tmp_path / "run", photos=[_photo("a.tif"), moved])
    report = validate_run.validate(d)
    assert report.ok and not report.warnings, report.text()


def test_an_old_run_with_judged_labels_still_passes(tmp_path):
    """Runs from before 2026-12-09 have label_valid columns and an empty CSV force for a judged label."""
    d = make_run(tmp_path / "run")
    csv_path = d / "measurements.csv"
    lines = csv_path.read_text().splitlines()
    lines[0] += ";label_valid;label_invalid_reason"
    lines[1] = lines[1].replace(";10.0;", ";;") + ";0;force changed"
    lines[2] += ";1;"
    csv_path.write_text("\n".join(lines) + "\n")
    assert validate_run.validate(d).ok, errors(d)


def test_force_trace_shape(tmp_path):
    trace = {"columns": ["t_mono_s", "force_g", "raw"], "n": 2, "samples": [[1.0, 0.5, 100.0], [1.01, 0.7, 101.0]]}
    points = [{"point": 1, "object": "square_5mm", "result": "all 1 steps done", "steps_done": 1, "photos": 2,
               "force_trace": trace}]
    d = make_run(tmp_path / "run", points=points)
    assert validate_run.validate(d).ok, errors(d)
    edit(d, lambda data: data["points"][0]["force_trace"]["samples"].append([0.5, 1.0, 1.0]))
    e = errors(d)
    assert "sample times go backwards" in e and "n is 2 but there are 3 samples" in e
    edit(d, lambda data: data["points"][0]["force_trace"].update(samples=[[1.0, 0.5, 100.0], [2.0, 1.0]]))
    assert "is not 3 finite numbers" in errors(d)


def test_staged_moves_shape(tmp_path):
    moves = [{"move": 1, "kind": "nominal", "start_z": 90.0, "commanded_z": 89.9, "end_z": 89.9,
              "z_travel_mm": 0.1, "settled_force_g": 30.0, "estimated_mm": 0.095, "force_limit_hit": False}]
    d = make_run(tmp_path / "run", photos=[
        _photo("a.tif"),
        _photo("b.tif", step=1, depth=0.1, force=40.0, staged_moves=moves, staged_stop_reason="within_tolerance")])
    assert validate_run.validate(d).ok, errors(d)
    edit(d, lambda data: data["photos"][1].update(staged_stop_reason="gave up"))
    assert "staged_stop_reason 'gave up'" in errors(d)
    edit(d, lambda data: data["photos"][1].update(staged_stop_reason="within_tolerance",
                                                  staged_moves=[{**moves[0], "end_z": "high"}]))
    assert "staged move 1 end_z" in errors(d)
    edit(d, lambda data: data["photos"][1].update(staged_moves=moves * 6))
    assert "6 staged moves" in errors(d)


def test_null_force_without_a_reason(tmp_path):
    d = make_run(tmp_path / "run")
    edit(d, lambda data: data["photos"][0].update(force_g=None))
    assert "force_g is null without force_stale" in errors(d)


def test_csv_must_agree_with_procedure_json(tmp_path):
    d = make_run(tmp_path / "run")
    csv_path = d / "measurements.csv"
    lines = csv_path.read_text().splitlines()
    csv_path.write_text("\n".join([lines[0], lines[1].replace(";10.0;", ";11.0;"), "zzz.tif" + lines[2][5:]]) + "\n")
    e = errors(d)
    assert "a.tif: force '11.0' differs" in e
    assert "zzz.tif is in measurements.csv but not among the photos" in e
    assert "b.tif is in procedure.json but not in measurements.csv" in e
    csv_path.unlink()
    assert "is missing although the run has photos" in errors(d)


def test_manifest_hash_and_schema(tmp_path):
    d = make_run(tmp_path / "run")
    (d / "plate_01.json").write_text('{"plate": 2}')                # changed after the run
    assert "does not match the manifest_sha256" in errors(d)
    edit(d, lambda m: m.update(schema_version=99), name="run_manifest.json")
    assert "schema_version 99" in errors(d)
    (d / "plate_01.json").unlink()
    assert "copied plate manifest plate_01.json is missing" in errors(d)


def test_changed_plate_model_is_an_error(tmp_path):
    d = make_run(tmp_path / "run")
    model = tmp_path / "plate_01.3mf"
    model.write_bytes(b"model v1")
    edit(d, lambda m: m["plate"].update(model=str(model), model_sha256=hashlib.sha256(b"model v1").hexdigest()),
         name="run_manifest.json")
    assert validate_run.validate(d).ok
    model.write_bytes(b"model v2")
    assert "has changed since the run" in errors(d)


def test_old_folder_without_status_only_warns(tmp_path):
    d = make_run(tmp_path / "run", manifest=False)

    def legacy(data):
        for k in ("status", "photos_valid", "photos_invalid", "failed_photos"):
            data.pop(k)
        for p in data["photos"]:
            for k in ("valid", "invalid_reason"):
                p.pop(k)
    edit(d, legacy)
    report = validate_run.validate(d)
    assert report.ok and any("no 'status'" in w["message"] for w in report.warnings), report.text()


def test_stray_images_are_reported(tmp_path):
    d = make_run(tmp_path / "run")
    (d / "extra.tif").write_bytes(TIFF)
    report = validate_run.validate(d)
    assert report.ok and any("extra.tif" in w["message"] for w in report.warnings)


def test_not_a_run_folder(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert validate_run.main([str(tmp_path / "empty")]) == 2
    assert validate_run.main([str(tmp_path / "nope")]) == 2
    d = tmp_path / "manifest_only"
    d.mkdir()
    (d / "run_manifest.json").write_text(json.dumps({"schema_version": 1}))
    report = validate_run.validate(d)
    assert not report.ok and "stopped before its first log" in errors(d)


@pytest.mark.parametrize("result,level,points,failed,expected", [
    ("All parts measured.", "ok", [], [], "complete"),
    ("All parts measured.", "ok", [{"result": "skipped: out of reach"}], [], "partial"),
    ("Stopped with STOP. The sensor stays where it is.", "error", [], [], "aborted"),
    ("Stopped (step): printer error", "error", [], [], "failed"),
    ("All parts measured.", "ok", [], [{"file": "x", "valid": False}], "failed"),
])
def test_final_status(result, level, points, failed, expected):
    photos = [_photo("a.tif")]
    assert run_status.final_status(result, level, points, photos, failed) == expected
    assert run_status.final_status("All parts measured.", "ok", [], photos, log_error="disk full") == "failed"
    assert run_status.final_status("All parts measured.", "ok", [], []) == "partial"      # no photo at all


# ---------------- --strict (review 2026-12-14) ----------------

def _sim_run(tmp_path):
    from pathprogrammer.calibration import Transform
    from pathprogrammer.executor import run_program
    from pathprogrammer.hardware import SimHardware
    from pathprogrammer.program import Program, TouchMode, TouchPoint
    prog = Program(points=[TouchPoint(0, 5, TouchMode.FORCE, 50, 1.0, image_step=25.0)])
    run_program(prog, Transform(1 + 0j, 100 + 150j, -1), SimHardware(time_scale=0), run_dir=tmp_path / "r")
    return tmp_path / "r"


def test_strict_refuses_simulated_data_and_undecodable_images(tmp_path):
    import json as _json
    from pathprogrammer.validate_run import validate
    folder = _sim_run(tmp_path)
    assert validate(folder).ok                                  # the light check: only warnings
    report = validate(folder, strict=True)
    assert not report.ok and any("not 'printer'" in e["message"] for e in report.errors)
    log = _json.loads((folder / "run_log.json").read_text())
    log["acquisition_source"] = "printer"
    (folder / "run_log.json").write_text(_json.dumps(log))
    idx = _json.loads((folder / "images.json").read_text())
    idx["acquisition_source"] = "printer"
    (folder / "images.json").write_text(_json.dumps(idx))
    report = validate(folder, strict=True)
    assert report.ok and report.summary["images_decoded"] == 2, report.text()
    (folder / idx["images"][0]["file"]).write_bytes(b"II*\x00" + bytes(16))     # header only
    assert validate(folder).ok                                  # the header check passes it ...
    report = validate(folder, strict=True)                      # ... decoding does not
    assert not report.ok and any("cannot be decoded" in e["message"] for e in report.errors)


def test_strict_needs_every_planned_point_recorded(tmp_path):
    import json as _json
    from pathprogrammer.validate_run import validate
    folder = _sim_run(tmp_path)
    log = _json.loads((folder / "run_log.json").read_text())
    log["acquisition_source"] = "printer"
    log["program"]["points"].append(dict(log["program"]["points"][0]))   # two planned, one observed
    (folder / "run_log.json").write_text(_json.dumps(log))
    report = validate(folder, strict=True)
    assert any("2 points planned but 1" in e["message"] for e in report.errors), report.text()


def test_strict_main_exit_code(tmp_path, capsys):
    from pathprogrammer.validate_run import main
    folder = _sim_run(tmp_path)
    assert main([str(folder)]) == 0 and main([str(folder), "--strict"]) == 1
