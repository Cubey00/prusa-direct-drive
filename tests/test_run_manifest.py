"""run_manifest: the provenance snapshot of a Measure procedure run (pure, no Qt)."""
import json
import subprocess
from datetime import datetime
from types import SimpleNamespace

import pytest

import machine_settings
from pathprogrammer import run_manifest as rm


def fake_git(answers):
    """A subprocess.run stand-in answering git sub-commands from `answers` (args tuple -> stdout)."""
    def run(cmd, **kw):
        out = answers.get(tuple(cmd[3:]))
        if isinstance(out, BaseException):
            raise out
        return SimpleNamespace(returncode=0 if out is not None else 128, stdout=out or "")
    return run


def no_git(cmd, **kw):
    raise FileNotFoundError("git")


def build(tmp_path, **kw):
    cal = tmp_path / "calibration.json"
    if not cal.exists():
        cal.write_text(json.dumps({"scale": 0.9, "note": "test", "api_key": "SHOULD-NOT-LEAK"}))
    args = dict(run_id="2026-12-03_10-00-00", started=datetime(2026, 12, 3, 10, 0, 0),
                settings=machine_settings.load(), software=rm.git_info(run=no_git), load_cell_path=cal)
    args.update(kw)
    return rm.build(**args)


def test_git_info_reads_commit_branch_and_dirty():
    info = rm.git_info(run=fake_git({("rev-parse", "HEAD"): "abc123\n",
                                     ("rev-parse", "--abbrev-ref", "HEAD"): "feat/x\n",
                                     ("status", "--porcelain", "--untracked-files=no"): " M GUI.py\n"}))
    assert info == {"commit": "abc123", "branch": "feat/x", "dirty": True}
    clean = rm.git_info(run=fake_git({("rev-parse", "HEAD"): "abc123", ("rev-parse", "--abbrev-ref", "HEAD"): "HEAD",
                                      ("status", "--porcelain", "--untracked-files=no"): ""}))
    assert clean == {"commit": "abc123", "branch": None, "dirty": False}      # detached HEAD: no branch


@pytest.mark.parametrize("run", [no_git, fake_git({}),
                                 fake_git({("rev-parse", "HEAD"): subprocess.TimeoutExpired("git", 5)})])
def test_git_missing_or_failing_is_unknown_not_an_error(run):
    assert rm.git_info(run=run) == {"commit": None, "branch": None, "dirty": None}


def test_git_info_of_this_checkout():
    info = rm.git_info()
    assert info["commit"] is None or len(info["commit"]) == 40


def test_no_secrets_in_the_manifest(tmp_path):
    data = build(tmp_path, acquisition={"camera": {"exposure_ms": 10.0}, "ntfy_topic": "secret-topic",
                                         "nested": {"Password": "hunter2", "token": "t"}},
                 sensor={"material_id": "PETG", "notes": "fine"})
    text = json.dumps(data)
    for secret in ("SHOULD-NOT-LEAK", "secret-topic", "hunter2", "prusalink", "maker", "192.168.50.2"):
        assert secret not in text
    assert data["calibration"]["load_cell"]["content"] == {"scale": 0.9, "note": "test"}
    assert data["acquisition"]["camera"] == {"exposure_ms": 10.0}


def test_unknowns_are_explicit_nulls(tmp_path):
    data = build(tmp_path, sensor={"material_id": "  ", "specimen_id": "S1"})
    assert data["schema_version"] == rm.SCHEMA_VERSION and data["kind"] == "measure_procedure"
    assert data["firmware"] == {"version": None}
    assert data["software"] == {"commit": None, "branch": None, "dirty": None}
    assert data["sensor"]["material_id"] is None and data["sensor"]["specimen_id"] == "S1"
    assert data["plate"]["model"] is None
    for path in ("firmware.version", "software.commit", "sensor.material_id", "sensor.sensor_id", "plate.model"):
        assert path in data["unknown"]
    assert "sensor.specimen_id" not in data["unknown"]


def test_snapshot_holds_the_calibration_sections_and_hashes(tmp_path):
    data = build(tmp_path)
    ms = data["calibration"]["machine_settings"]
    assert set(ms["sections"]) == set(rm.SETTINGS_SECTIONS) and "prusalink" not in ms["sections"]
    assert ms["sha256"] == rm.sha256_of(machine_settings.load().path) and len(ms["sha256"]) == 64
    assert ms["sections"]["forces"]["max_force_g"] == machine_settings.load().forces.max_force_g
    lc = data["calibration"]["load_cell"]
    assert lc["scale"] == 0.9 and len(lc["sha256"]) == 64
    assert data["run"]["start_utc"].endswith("+00:00")


def test_missing_load_cell_file_is_unknown(tmp_path):
    data = rm.build(run_id="r", started=datetime(2026, 1, 1), software={}, load_cell_path=tmp_path / "none.json")
    assert data["calibration"]["load_cell"]["scale"] is None and data["calibration"]["load_cell"]["sha256"] is None
    assert "calibration.load_cell.scale" in data["unknown"]


def test_sensor_profile_reuses_the_profile_library():
    assert rm.sensor_profile(None) == {"id": None, "name": None, "fixture": None, "error": None}
    broken = SimpleNamespace(error="Cannot load sensor profiles: bad", active=None)
    assert rm.sensor_profile(broken)["error"] == "Cannot load sensor profiles: bad"
    fixture = machine_settings.FocusFixture(fixture_id="lens-A")
    lib = SimpleNamespace(error=None, active_id="k1", active=SimpleNamespace(name="Sensor A", fixture=fixture))
    prof = rm.sensor_profile(lib)
    assert prof["id"] == "k1" and prof["name"] == "Sensor A" and prof["fixture"]["fixture_id"] == "lens-A"


def test_write_is_atomic_and_copies_the_plate_manifest(tmp_path):
    plate = tmp_path / "plates" / "plate_01.3mf"
    plate.parent.mkdir()
    plate.write_bytes(b"3mf")
    plate.with_suffix(".json").write_text(json.dumps({"plate": 1, "parts": []}))
    data = build(tmp_path, plate_path=plate)
    assert data["plate"]["plate_id"] == 1 and data["plate"]["manifest_copy"] == "plate_01.json"
    assert data["plate"]["model_sha256"] == rm.sha256_of(plate)
    run = tmp_path / "run"
    run.mkdir()                                     # reserved by the caller (run_folder.reserve)
    path = rm.write(run, data, plate)
    assert json.loads(path.read_text()) == data
    assert json.loads((run / "plate_01.json").read_text()) == {"plate": 1, "parts": []}
    assert not list(run.glob("*.tmp"))


def test_write_failure_raises_a_clear_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    with pytest.raises(rm.ManifestError, match="Cannot write run_manifest.json"):
        rm.write(blocker / "run", build(tmp_path))


def test_write_never_creates_the_folder_or_overwrites_a_manifest(tmp_path):
    with pytest.raises(rm.ManifestError, match="must be reserved first"):
        rm.write(tmp_path / "not_reserved", build(tmp_path))
    assert not (tmp_path / "not_reserved").exists()
    run = tmp_path / "run"
    run.mkdir()
    rm.write(run, build(tmp_path))
    before = (run / rm.FILE_NAME).read_text()
    with pytest.raises(rm.ManifestError, match="already holds"):
        rm.write(run, build(tmp_path, run_id="other"))
    assert (run / rm.FILE_NAME).read_text() == before


def test_load_cell_verification_and_the_scale_in_use(tmp_path):
    cal = tmp_path / "calibration.json"
    cal.write_text('{"scale": 0.9}')
    lc = rm.build(run_id="r", started=datetime(2026, 1, 1), software={}, load_cell_path=cal,
                  effective_scale=1.0)["calibration"]["load_cell"]
    assert lc["verified"] is True and lc["problem"] is None
    assert lc["effective_scale"] == 1.0 and lc["scale_mismatch"] is True
    lc = rm.build(run_id="r", started=datetime(2026, 1, 1), software={},
                  load_cell_path=tmp_path / "none.json")["calibration"]["load_cell"]
    assert lc["verified"] is False and "no valid" in lc["problem"] and lc["scale_mismatch"] is False


def test_manifest_says_where_the_data_come_from():
    data = rm.build(run_id="r", started=datetime(2026, 1, 1), software={})
    assert data["acquisition_source"] == "printer" and data["schema_version"] == 2


def test_sensor_polymer_is_one_free_text_field():
    data = rm.build(run_id="r", started=datetime(2026, 1, 1), software={},
                    sensor={"sensor_id": "A", "sensor_polymer": "Ecoflex 00-30, batch 7\n2.0 mm, cured 4 h at 23 C"})
    assert data["sensor"]["sensor_polymer"] == "Ecoflex 00-30, batch 7\n2.0 mm, cured 4 h at 23 C"
    empty = rm.build(run_id="r", started=datetime(2026, 1, 1), software={}, sensor={"sensor_polymer": ""})
    assert empty["sensor"]["sensor_polymer"] is None and "sensor.sensor_polymer" in empty["unknown"]
