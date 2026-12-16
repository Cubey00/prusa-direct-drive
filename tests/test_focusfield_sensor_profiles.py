from dataclasses import asdict, replace
import json
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QInputDialog, QMessageBox
import pytest

from tests.focusfield_base import add_base_panel
from focusfield.calibration import WDReference, validate_reference
from machine_settings import SETTINGS
from pathprogrammer.ui import focusfield_panel, main_window
from pathprogrammer.ui.optical_setup_dialogs import FIXTURE_CONFIRM_WORD, FixtureSettingsDialog, WDReferenceDialog
from pathprogrammer.ui.sensor_profiles import SensorProfiles, SweepDefaults


def test_profiles_restore_managed_reference_and_selection(tmp_path, verified_optical_fixture):
    settings = replace(SETTINGS, path=tmp_path / "machine.toml", focusfield=verified_optical_fixture)
    library_path = tmp_path / "library"
    sweep = SweepDefaults(20, 0.1, 0.5, True, 19.8, 20.2)
    profiles = SensorProfiles(settings.path, directory=library_path)
    source_reference = Path(verified_optical_fixture.wd_reference_record)
    record = validate_reference(verified_optical_fixture)
    saved = profiles.save("A", verified_optical_fixture, sweep, settings.printer.z_max)
    first_id = profiles.active_id
    source_reference.unlink()

    reopened = SensorProfiles(settings.path, directory=library_path)
    assert reopened.active == saved
    assert reopened.active_id == first_id
    restored = reopened.resolve(settings).focusfield
    assert validate_reference(restored) == record
    assert not SensorProfiles(tmp_path / "other.toml", directory=library_path).entries

    reference = Path(restored.wd_reference_record)
    wrong = {**record, "camera_serial": "wrong"}
    reference.write_text(json.dumps(wrong), encoding="utf-8")
    with pytest.raises(ValueError, match="identity"):
        restored.validate_motion_safety()
    reference.unlink()
    with pytest.raises(ValueError, match="measured WD reference"):
        restored.validate_motion_safety()


def test_a_profile_saved_before_the_lens_record_still_loads(tmp_path, verified_optical_fixture):
    """Profiles saved before [focusfield] lens_calibration_record existed (2026-12-09) lack the key:
    they load and take the machine settings' value instead of failing every profile."""
    import machine_settings
    library_path = tmp_path / "library"
    profiles = SensorProfiles(machine_settings.DEFAULT_PATH, directory=library_path)
    profiles.save("A", verified_optical_fixture, SweepDefaults(20, 0.1, 0.5, True, 19.8, 20.2),
                  SETTINGS.printer.z_max)
    data = json.loads(profiles.path.read_text(encoding="utf-8"))
    for entry in data["profiles"].values():
        del entry["fixture"]["lens_calibration_record"]
    profiles.path.write_text(json.dumps(data), encoding="utf-8")
    reopened = SensorProfiles(machine_settings.DEFAULT_PATH, directory=library_path)
    assert reopened.error is None and reopened.active is not None
    expected = machine_settings.load(machine_settings.DEFAULT_PATH).focusfield.lens_calibration_record
    assert reopened.active.fixture.lens_calibration_record == expected


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch, verified_optical_fixture):
    settings = replace(SETTINGS, path=tmp_path / "machine.toml", focusfield=verified_optical_fixture)
    monkeypatch.setattr(main_window, "SensorProfiles",
                        lambda path: SensorProfiles(path, directory=tmp_path / "library"))
    monkeypatch.setattr(main_window.machine_settings, "load", lambda: settings)
    monkeypatch.setattr(focusfield_panel, "load_settings", lambda: settings)
    from pathprogrammer.ui import guided_focusfield_panel
    monkeypatch.setattr(guided_focusfield_panel, "load_settings", lambda: settings)
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, message: pytest.fail(f"{title}: {message}"))
    window = main_window.MainWindow(QSettings(str(tmp_path / "preferences.ini"), QSettings.IniFormat))
    qtbot.addWidget(window)
    add_base_panel(window)
    window.focusfield.simulate.setChecked(False)
    yield window
    window.server.close()


def choose_save(monkeypatch, action, name=None):
    if name:
        monkeypatch.setattr(QInputDialog, "getText", lambda *args: (name, True))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: None)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(button for button in self.buttons() if button.text() == action))


def test_save_copy_and_update_sync_both_tabs(window, monkeypatch):
    standard, guided = window.focusfield, window.guided_focusfield
    profiles = window.sensor_profiles
    choose_save(monkeypatch, "", "Mount A")
    standard.half_span.setValue(0.35)
    standard.profile_save_btn.click()
    first_id, first = profiles.active_id, profiles.active
    assert standard.profile_picker.currentText() == guided.profile_picker.currentText() == "Mount A"
    assert guided.half_span.value() == 0.35

    def change_fixture(dialog):
        assert dialog.minimum_wd.value() == 5
        dialog.minimum_wd.setValue(6)
        dialog.sure.setChecked(True)
        dialog.word.setText(FIXTURE_CONFIRM_WORD)
        dialog.save()

    monkeypatch.setattr(FixtureSettingsDialog, "exec", change_fixture)
    guided.edit_fixture_settings()
    assert standard.profile_picker.currentText() == "Mount A (edited)"
    assert standard.fixture_profile.minimum_wd_mm == 6.0
    assert profiles.active == first

    guided.manual_bounds.setChecked(True)
    guided.fields["wd_start_mm"].setValue(19.8)
    guided.fields["wd_end_mm"].setValue(20.3)
    guided.fields["step_mm"].setValue(0.1)
    choose_save(monkeypatch, "Save as new profile…", "Mount B")
    guided.profile_save_btn.click()
    second_id = profiles.active_id
    assert first_id != second_id
    assert profiles.entries[first_id] == first
    assert standard.profile_picker.currentText() == "Mount B"
    assert standard.scan_bounds() == (19.8, 20.3)
    assert standard.manual_bounds.isChecked()

    standard.checks["collision_free_dry_run"].setChecked(True)
    guided.fields["wd_end_mm"].setValue(20.4)
    choose_save(monkeypatch, "Update Mount B")
    guided.profile_save_btn.click()
    assert profiles.active_id == second_id
    assert standard.scan_bounds() == (19.8, 20.4)
    assert not standard.checks["collision_free_dry_run"].isChecked()

    standard.fields["wd_end_mm"].setValue(20.45)
    guided.reference_ok.setChecked(True)
    standard.last_preview = {"simulated": False, "preview_registration": {"full_field_visible": True}}
    standard.checks["fixture_and_clearance"].setChecked(True)
    guided.profile_picker.setCurrentIndex(guided.profile_picker.findData(first_id))
    assert standard.profile_picker.currentText() == "Mount A"
    assert not standard.manual_bounds.isChecked()
    assert standard.half_span.value() == 0.35
    assert standard.last_preview is None
    assert not standard.checks["fixture_and_clearance"].isChecked()
    assert not guided.reference_ok.isChecked()


def test_reference_editor_preserves_saved_pair_and_stages_new_revision(window, qtbot, monkeypatch):
    panel = window.guided_focusfield
    choose_save(monkeypatch, "", "Original mount")
    panel.profile_save_btn.click()
    profiles = window.sensor_profiles
    saved = profiles.active.fixture
    old_record = validate_reference(saved)
    dialog = WDReferenceDialog(panel, saved)
    qtbot.addWidget(dialog)
    assert [box.value() for box in dialog.z] == [100, 100.1]
    assert [box.value() for box in dialog.wd] == [20, 20.1]
    dialog.save()
    assert asdict(dialog.record) == old_record

    measurements = {key: value for key, value in old_record.items() if key not in ("calibration_id", "measured_at")}
    record = WDReference.measured(**{**measurements, "reference_wd_mm": 20.2, "check_wd_mm": 20.3})
    monkeypatch.setattr(focusfield_panel, "measured_wd_dialog",
                        lambda *args, **kwargs: (record, (saved.safe_z_min_mm, saved.safe_z_max_mm)))
    panel.record_wd_reference()
    assert profiles.active.fixture == saved and validate_reference(saved) == old_record
    assert window.focusfield.fixture_profile == panel.fixture_profile
    assert not panel.fixture_profile.enabled
    assert not panel.fixture_profile.motion_safety_verified
    assert validate_reference(panel.fixture_profile) == asdict(record)
    assert panel.fixture_profile.z_for_wd(20.2) == 100


def test_scan_preflight_uses_selected_fixture_and_settings_snapshot(window, tmp_path, monkeypatch):
    panel = window.focusfield
    settings = panel.optical_settings()
    old = settings.focusfield
    old_record = validate_reference(old)
    values = {key: value for key, value in old_record.items() if key not in ("calibration_id", "measured_at")}
    record = WDReference.measured(**{**values, "reference_z_mm": 101.0, "check_z_mm": 101.1})
    reference = tmp_path / "mount-b.json"
    reference.write_text(json.dumps(asdict(record)), encoding="utf-8")
    new = replace(old, safe_z_min_mm=100.0, safe_z_max_mm=102.0, reference_z_mm=101.0,
                  calibration_id=record.calibration_id, wd_reference_record=str(reference))
    sweep = SweepDefaults(20, 0.1, 0.4, False, 19.6, 20.4)
    profile = window.sensor_profiles.save("Mount B", new, sweep, settings.printer.z_max)
    panel.dry_run.setChecked(True)
    for check in panel.checks.values():
        check.setChecked(True)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    calls = []

    def intercept(recipe, fixture, *, settings, motion_only):
        calls.append((recipe, fixture, settings, motion_only))
        raise RuntimeError("Intercepted before devices")

    warnings = []
    monkeypatch.setattr(panel, "devices", intercept)
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, message: warnings.append(message))
    panel.start_scan()
    assert warnings == ["Intercepted before devices"]
    recipe, fixture, snapshot, motion_only = calls[0]
    assert motion_only and fixture == snapshot.focusfield == profile.fixture
    assert recipe.nominal_wd_mm == 20
    assert fixture.z_for_wd(recipe.nominal_wd_mm) == 101

    Path(profile.fixture.wd_reference_record).unlink()
    assert "reference blocks motion" in panel.fixture_state_text()
    panel.start_scan()
    assert len(calls) == 1
    assert "measured WD reference" in warnings[-1]
