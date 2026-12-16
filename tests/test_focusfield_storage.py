"""Cleaning up setup photos never touches a measurement; photos are compressed without loss."""
from dataclasses import replace
import hashlib
import json

import numpy as np
import pytest
import tifffile

from tests.focusfield_base import add_base_panel
from focusfield import storage
from focusfield.data import write_photo

RUN = "20261215T135444_d5e4ddf2{:02d}"


def folder(root, name, photos, manifest=None, images=False, result=None):
    path = root / name
    place = path / "images" if images else path
    place.mkdir(parents=True)
    for photo in photos:
        (place / photo).write_bytes(b"x" * 1000)
    if manifest is not None:
        (path / "manifest.json").write_text(json.dumps(manifest))
    (path / (result or "result.json")).write_text("{}")
    return path


def snapshot(path):
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob("*") if p.is_file()}


@pytest.fixture
def runs(tmp_path):
    root = tmp_path / "focusfield"
    states = ["COMPLETED", "FAILED", "ABORTED", "SCANNING", "ANALYZING", "PREFLIGHT"]
    keep = [folder(root, RUN.format(i), ["frame_000001.tiff"], dict(state=s, simulated=False, measurement_valid=False), True)
            for i, s in enumerate(states)]
    keep += [
        folder(root, RUN.format(20), ["frame_000001.tiff"], dict(state="COMPLETED"), True),             # no "simulated" key
        folder(root, RUN.format(21), ["frame_000001.tiff"], dict(simulated="yes", operation="other"), True),
        folder(root, RUN.format(22), ["frame_000001.tiff"], None, True),                                # no manifest
        folder(root, "my important scan", ["frame_000001.tiff"], dict(simulated=True), True),            # unknown name
        folder(root, "check-20261215T143616_784399", ["chart.tiff"], dict(simulated=False)),             # a run inside
    ]
    (root / RUN.format(22) / "manifest.json").write_text("{damaged")
    remove = [
        folder(root, "check-20261215T143616_784323", ["chart.tiff"]),
        folder(root, "xy-20261209T122557-df2b556b", ["position_00.tiff", "position_01.tiff"], result="optical_xy_mapping.json"),
        folder(root, "lens-20261209T134055-1aaa9402", ["position_1_far.tiff"], result="lens.json"),
        folder(root, RUN.format(30), ["frame_000001.tiff"], dict(simulated=True), True),
        folder(root, RUN.format(31), ["frame_000001.tiff"], dict(simulated=False, operation="scout"), True),
        folder(root, "xy-20261215T130000-aaaaaaaa", ["position_00.tiff"]),                               # newer, but failed
    ]
    newest = [folder(root, "xy-20261215T120530-157ebfb6", ["position_00.tiff"], result="optical_xy_mapping.json"),
              folder(root, "lens-20261215T120633-ee7c7c4a", ["position_1_far.tiff"], result="lens.json")]
    return root, keep + newest, remove


def test_only_setup_photos_go_and_results_stay(runs):
    root, keep, remove = runs
    before = {path: snapshot(path) for path in keep}
    items = storage.removable(root)
    assert {item.folder for item in items} == set(remove)
    assert storage.remove(items) == 7000
    for path in keep:
        assert snapshot(path) == before[path]
    for path in remove:
        assert not list(path.rglob("*.tiff")) and (path / storage.REMOVED_FILE).is_file()
        assert any(p.suffix == ".json" and p.name != storage.REMOVED_FILE for p in path.iterdir())
    assert storage.removable(root) == []


def test_a_folder_that_became_a_scan_after_listing_is_left_alone(runs):
    root, _, remove = runs
    items = [item for item in storage.removable(root) if item.kind == "simulated"]
    (items[0].folder / "manifest.json").write_text(json.dumps(dict(simulated=False, state="COMPLETED")))
    assert storage.remove(items) == 0 and list(items[0].folder.rglob("*.tiff"))


def test_links_are_never_followed(runs, tmp_path):
    root, keep, _ = runs
    (root / "check-20261215T150000_000001").symlink_to(keep[0])
    linked = root / "check-20261215T150000_000002"
    linked.mkdir()
    (linked / "chart.tiff").symlink_to(keep[0] / "images/frame_000001.tiff")
    storage.remove(storage.removable(root))
    assert (keep[0] / "images/frame_000001.tiff").is_file()


@pytest.mark.parametrize("shape, dtype", [((60, 80), np.uint16), ((60, 80), np.uint8), ((60, 80, 3), np.uint8)])
def test_compressed_photo_is_smaller_and_identical(tmp_path, shape, dtype):
    top = 4095 if dtype is np.uint16 else 255
    pixels = np.random.default_rng(1).normal(top/2, top/60, shape).clip(0, top).astype(dtype)
    pixels.flat[:2] = 0, top
    write_photo(tmp_path / "a.tiff", pixels)
    back = tifffile.imread(tmp_path / "a.tiff")
    assert back.dtype == pixels.dtype and np.array_equal(back, pixels)
    assert (tmp_path / "a.tiff").stat().st_size < pixels.nbytes


@pytest.fixture
def window(qtbot, tmp_path, runs):
    from PySide6.QtCore import QSettings
    from pathprogrammer.ui.main_window import MainWindow
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    add_base_panel(window)
    qtbot.addWidget(window)
    window.runs_folder = lambda: str(runs[0].parent)
    yield window
    window.server.close()


@pytest.mark.parametrize("answer", ["Yes", "No"])
def test_button_asks_first(window, runs, monkeypatch, answer):
    from PySide6.QtWidgets import QMessageBox
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args[2]) or getattr(QMessageBox, answer))
    window.guided_focusfield.free_up_space()
    assert "XY mappings: 2" in asked[0] and "measurements" in asked[0]
    assert all(bool(list(path.rglob("*.tiff"))) == (answer == "No") for path in runs[2])
    assert all(list(path.rglob("*.tiff")) for path in runs[1])


def test_summary_says_when_the_scan_does_not_fit(window, monkeypatch):
    panel = window.focusfield
    recipe = panel.current_recipe()
    monkeypatch.setattr(storage, "free_bytes", lambda root: 10**8)
    assert "NOT ENOUGH SPACE" in panel.scan_summary(recipe, False)
    assert "SPACE" not in panel.scan_summary(recipe, True)
    monkeypatch.setattr(storage, "free_bytes", lambda root: 10**13)
    assert "SPACE" not in panel.scan_summary(recipe, False)


def test_proposed_sweep_goes_straight_to_the_motion_check(window, monkeypatch):
    from PySide6.QtCore import QSignalBlocker
    from PySide6.QtWidgets import QMessageBox
    from pathprogrammer.guided_focusfield import reference_identity
    from pathprogrammer.ui import guided_focusfield_panel
    from pathprogrammer.ui.guided_focusfield_panel import Step
    panel, sweep = window.guided_focusfield, dict(wd_start_mm=13.5, wd_end_mm=20.5, step_mm=.25)
    with QSignalBlocker(panel.reference_ok), QSignalBlocker(panel.target_ok):      # as after a scan
        panel.reference_ok.setChecked(True)
        panel.target_ok.setChecked(True)
    monkeypatch.setattr(guided_focusfield_panel, "validate_reference", lambda fixture: None)
    panel.fixture_profile = replace(panel.fixture_profile, enabled=True, measured=True, motion_safety_verified=True)
    panel._reference = reference_identity(panel.fixture_profile)
    panel._show_step(Step.RESULTS)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("The button is enough, no question"))
    panel.offer_range(dict(message="Sharper closer.", suggested_recipe=sweep))
    assert panel.step is Step.RESULTS and "13.5–20.5" in panel.proposal_btn.text()
    panel.proposal_btn.click()
    assert panel.step is Step.MOTION and panel.scan_bounds() == (13.5, 20.5)
    assert panel.fields["step_mm"].value() == .25 and "13.5–20.5" in panel._setup_note
    panel.change_sweep_btns[0].click()
    assert panel.step is Step.SWEEP
