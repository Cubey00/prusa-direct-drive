"""Scan records for the (public) repo: complete, without photos and without private details."""
import json

import pytest
from PySide6.QtCore import QSettings

from focusfield import record
from tests.test_focusfield_result_card import FOUND, MISSED, analysis


def run_folder(root, result=FOUND, **changes):
    run = root / "focusfield" / "20261216T092958_5e5dcf628b"
    (run / "images").mkdir(parents=True)
    (run / "images" / "frame_000001.tiff").write_bytes(b"photo")
    manifest = dict(
        run_id=run.name, started="2026-12-16T09:29:58+00:00", state="COMPLETED", simulated=False, acquisition_complete=True,
        source_commit="abc", source_dirty=False, wd_calibration=dict(reference_wd_mm=24.0, wd_reference_record="calibration_records/wd.json"),
        settings=dict(path="/Users/someone/machine_settings.toml", prusalink=dict(host="192.168.50.2", user="maker"),
                      camera=dict(roi_radius=0.5, orientation_source="C:\\Users\\Someone\\photos\\autocal_1"), sensor=dict(offset_x=14.4)),
        frames=[dict(image_id=1, image="images/frame_000001.tiff", repetition=0, sha256="f" * 64, exposure_us=1825.0)])
    (run / "manifest.json").write_text(json.dumps({**manifest, **changes}))
    (run / "analysis.json").write_text(json.dumps(analysis(result, analysis_version="0.3.0")))
    (run / "config.json").write_text(json.dumps(dict(step_mm=0.25, chart_path="/Users/someone/my_chart.json")))
    (run / "chart_layout.json").write_text(json.dumps(dict(name="chart")))
    return run


def test_a_record_holds_result_configuration_and_checksums_but_nothing_private(tmp_path):
    run = run_folder(tmp_path)
    before = {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
    path = record.save(run, tmp_path / "records")
    text = path.read_text(encoding='utf-8')
    saved = json.loads(text)
    assert path.name == f"{run.name}.json" and saved["result"] == FOUND
    assert saved["configuration"]["recipe"] == dict(step_mm=0.25, chart_path="my_chart.json")
    assert saved["configuration"]["settings"] == dict(camera=dict(roi_radius=0.5, orientation_source="autocal_1"), sensor=dict(offset_x=14.4))
    assert saved["calibration"]["working_distance"]["wd_reference_record"] == "calibration_records/wd.json"
    assert dict(zip(saved["photos"]["columns"], saved["photos"]["rows"][0]))["sha256"] == "f" * 64
    for private in ("someone", "Someone", "192.168", "maker", "prusalink", "Users"):
        assert private not in text
    assert [p.name for p in (tmp_path / "records").iterdir()] == [path.name]        # one file, no photos
    assert before == {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}


def test_a_private_detail_inside_a_sentence_stops_the_record(tmp_path):
    run = run_folder(tmp_path, wd_reference=dict(notes="see /Users/someone/notes.txt"))
    with pytest.raises(ValueError, match="local path"):
        record.save(run, tmp_path / "records")
    assert not (tmp_path / "records").exists()


@pytest.mark.parametrize("changes, reason", [
    (dict(simulated=True), "real scans"), (dict(state="ABORTED"), "did not finish"), (dict(acquisition_complete=False), "did not finish")])
def test_simulated_and_stopped_scans_are_not_saved(tmp_path, changes, reason):
    with pytest.raises(ValueError, match=reason):
        record.build(run_folder(tmp_path, **changes))


def test_a_scan_without_focus_is_saved_and_an_old_analysis_is_not(tmp_path):
    run = run_folder(tmp_path, MISSED)
    assert record.build(run)["result"]["state"] == "not_reached"
    (run / "analysis.json").write_text(json.dumps(dict(partial=False)))
    with pytest.raises(ValueError, match="Analyze this scan again"):
        record.build(run)


def test_the_results_page_saves_and_then_offers_an_update(qtbot, tmp_path, monkeypatch):
    from pathprogrammer.ui.main_window import MainWindow
    monkeypatch.setattr(record, "project_path", lambda p: tmp_path / "repo" / p)
    run = run_folder(tmp_path)
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    qtbot.addWidget(window)
    try:
        window.settings.setValue("runs_folder", str(tmp_path))
        panel = window.guided_focusfield
        panel.show_results()
        assert panel.save_btn.isEnabled() and panel.save_btn.text() == "Save to repo"
        panel.save_btn.click()
        assert (tmp_path / "repo" / record.FOLDER / f"{run.name}.json").is_file()
        assert panel.save_btn.text() == "Update in repo" and "Commit it" in panel.notice.text()
    finally:
        window.server.close()
