"""Follow-up review #3: every run gets its own folder, reserved exclusively before the first write."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from pathprogrammer import run_folder, validate_run
from pathprogrammer.executor import run_program
from pathprogrammer.hardware import SimHardware
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_executor import T, prog
from tests.test_procedure import run                                     # noqa: F401 (fixture)


# ---------------- run_folder.reserve ----------------

def test_reserve_makes_a_new_folder_and_never_reuses_one(tmp_path):
    a = run_folder.reserve(tmp_path / "photos", "2026-12-03_10-00-00")
    b = run_folder.reserve(tmp_path / "photos", "2026-12-03_10-00-00")    # a second run racing for it
    c = run_folder.reserve(tmp_path / "photos", "2026-12-03_10-00-00")
    assert [a.name, b.name, c.name] == ["2026-12-03_10-00-00", "2026-12-03_10-00-00_2", "2026-12-03_10-00-00_3"]
    assert all(d.is_dir() and not any(d.iterdir()) for d in (a, b, c))


def test_reserve_skips_empty_folders_and_files_and_leaves_them_alone(tmp_path):
    (tmp_path / "run").mkdir()                                   # an empty folder is taken too
    (tmp_path / "run_2").write_text("a file")
    assert run_folder.reserve(tmp_path, "run").name == "run_3"
    assert (tmp_path / "run_2").read_text() == "a file"


def test_reserve_gives_up_after_max_tries(tmp_path):
    for name in run_folder.candidates("r", 3):
        (tmp_path / name).mkdir()
    with pytest.raises(run_folder.ReserveError, match="No free run folder name"):
        run_folder.reserve(tmp_path, "r", max_tries=3)


def test_reserve_reports_a_parent_that_cannot_be_made(tmp_path):
    (tmp_path / "photos").write_text("a file where the photo folder should be")
    with pytest.raises(run_folder.ReserveError):
        run_folder.reserve(tmp_path / "photos", "run")


def test_require_refuses_a_folder_that_was_not_reserved(tmp_path):
    with pytest.raises(run_folder.ReserveError, match="must be reserved first"):
        run_folder.require(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


# ---------------- Measure procedure ----------------

class _Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 3, 10, 0, 0, 123456)


def test_two_procedures_in_the_same_second_get_their_own_folders(run, monkeypatch):
    from pathprogrammer.ui import main_window
    monkeypatch.setattr(main_window, "datetime", _Frozen)
    w = run
    photos = w.photo.folder()
    old = photos / "2026-12-03_10-00-00"                 # an older run's folder with the same name
    old.mkdir(parents=True)
    (old / "procedure.json").write_text('{"old": true}')
    (old / "measurements.csv").write_text("old rows\n")
    folders = []
    for _ in range(2):
        w.measure.n_steps.setValue(1)
        w.measure.proc_btn.click()
        assert w._proc is not None, w.measure.status.text()
        folders.append(w._proc["folder"])
        w._procedure_finish("Test done.", "ok", retract=False)
        w._measure_done("Ready for the next run.", "info")      # the homing answer is not awaited here
    assert [f.name for f in folders] == ["2026-12-03_10-00-00_2", "2026-12-03_10-00-00_3"]
    for f in folders:
        manifest = json.loads((f / "run_manifest.json").read_text())
        assert manifest["run"]["id"] == f.name and manifest["run"]["folder_reserved"] is True
        assert (f / "procedure.json").exists()
    # the older folder is untouched
    assert sorted(p.name for p in old.iterdir()) == ["measurements.csv", "procedure.json"]
    assert (old / "procedure.json").read_text() == '{"old": true}'
    assert (old / "measurements.csv").read_text() == "old rows\n"


def test_the_procedure_log_is_never_written_into_a_folder_it_did_not_reserve(run):
    w = run
    w.measure.n_steps.setValue(1)
    w.measure.proc_btn.click()
    p = w._proc
    folder = p["folder"]
    for f in folder.iterdir():
        f.unlink()
    folder.rmdir()                                      # the folder disappeared during the run
    assert w._write_procedure_log(p, "running") is False and "must be reserved first" in p["log_error"]
    assert not folder.exists()
    w._proc = None


# ---------------- point executor ----------------

def test_executor_reserves_its_own_folder_and_never_reuses_an_old_run(tmp_path):
    old = tmp_path / "my_run"
    old.mkdir()
    (old / "run_log.json").write_text('{"old": true}')
    s1 = run_program(prog(), T, SimHardware(time_scale=0), run_dir=tmp_path / "my_run", run_name="my_run")
    s2 = run_program(prog(), T, SimHardware(time_scale=0), run_dir=tmp_path / "my_run", run_name="my_run")
    assert s1.outcome == s2.outcome == "completed"
    assert [Path(p).name for p in (s1.log_path, s2.log_path)] == ["my_run_2", "my_run_3"]
    assert (old / "run_log.json").read_text() == '{"old": true}'
    for path in (s1.log_path, s2.log_path):
        log = json.loads((tmp_path / Path(path).name / "run_log.json").read_text())
        assert log["run_id"] == Path(path).name
        assert validate_run.validate(tmp_path / log["run_id"]).ok


def test_executor_with_a_reserved_folder_uses_exactly_that_one(tmp_path):
    folder = run_folder.reserve(tmp_path, "r")
    s = run_program(prog(), T, SimHardware(time_scale=0), run_dir=folder, reserved=True)
    assert s.outcome == "completed" and s.log_path == str(folder)
    missing = tmp_path / "never_reserved"
    hw = SimHardware(time_scale=0)
    s = run_program(prog(), T, hw, run_dir=missing, reserved=True)
    assert s.outcome == "error" and "must be reserved first" in s.message
    assert not missing.exists() and hw.calls == []


def test_executor_ui_reserves_the_shown_folder_and_releases_it_when_cancelled(win, tmp_path, monkeypatch):
    win.settings.setValue("runs_folder", str(tmp_path / "runs"))
    win.left.run_name.setText("same")
    d1, n1 = win.new_run_dir()
    d2, n2 = win.new_run_dir()
    assert (n1, n2) == ("same", "same_2") and d1.is_dir() and d2.is_dir()
    win._release_run_dir(d2)
    assert not d2.exists()
    (d1 / "keep.txt").write_text("data")
    win._release_run_dir(d1)                              # not empty: never removed
    assert (d1 / "keep.txt").exists()


# ---------------- validate_run ----------------

def _manifest_folder(tmp_path, name, run_id, reserved):
    d = tmp_path / name
    d.mkdir()
    (d / "run_manifest.json").write_text(json.dumps({
        "schema_version": 1, "kind": "measure_procedure",
        "run": {"id": run_id, **({"folder_reserved": True} if reserved else {})},
        "software": {}, "calibration": {}, "acquisition": {}, "sensor": {}, "plate": {}}))
    return d


def test_validator_flags_a_run_id_that_differs_from_the_folder_name(tmp_path):
    report = validate_run.Report(tmp_path)
    validate_run.check_manifest(_manifest_folder(tmp_path, "renamed", "2026-12-03_10-00-00", True), report)
    assert any("differs from the folder name" in e["message"] for e in report.errors)
    old = validate_run.Report(tmp_path)                    # an older run without the reservation: a warning
    validate_run.check_manifest(_manifest_folder(tmp_path, "old_renamed", "2026-12-01_09-00-00", False), old)
    assert not old.errors and any("differs from the folder name" in x["message"] for x in old.warnings)
    same = validate_run.Report(tmp_path)
    validate_run.check_manifest(_manifest_folder(tmp_path, "2026-12-03_11-00-00", "2026-12-03_11-00-00", True), same)
    assert not same.errors and not same.warnings


def test_validator_flags_a_renamed_executor_folder(tmp_path):
    s = run_program(prog(), T, SimHardware(time_scale=0), run_dir=tmp_path / "a")
    assert s.outcome == "completed"
    (tmp_path / "a").rename(tmp_path / "b")
    report = validate_run.validate(tmp_path / "b")
    assert not report.ok and any("differs from the folder name" in e["message"] for e in report.errors)
