"""The measured-WD dialog fills what it can and says what still blocks saving."""
from dataclasses import replace

import pytest

from focusfield.config import simulation_fixture
from pathprogrammer.ui.optical_setup_dialogs import WDReferenceDialog


@pytest.fixture
def fixture():
    # Safe Z 99..101 around reference Z 100 (simulation profile).
    return replace(simulation_fixture(), fixture_id="unconfigured", camera_serial="", wd_reference_record="")


def make(qtbot, fixture, measured=True, **kw):
    dialog = WDReferenceDialog(None, fixture, **kw)
    qtbot.addWidget(dialog)
    if measured:  # Z 100 / 101 are prefilled; the WDs must be typed in
        dialog.wd[0].setValue(20)
        dialog.wd[1].setValue(21)
    return dialog


def test_wds_start_blank_so_nothing_passes_unmeasured(qtbot, fixture):
    dialog = make(qtbot, fixture, measured=False, camera_serial="X")
    dialog.fixture_id.setText("mount-1")
    assert not dialog.save_button.isEnabled() and "measured working distances" in dialog.verdict.text()


def test_fills_serial_and_operator_and_blocks_until_named(qtbot, fixture):
    dialog = make(qtbot, fixture, camera_serial="4108123456")
    assert dialog.camera_serial.text() == "4108123456" and dialog.camera_serial.isReadOnly()
    assert dialog.operator.text()  # the login name
    assert not dialog.save_button.isEnabled() and "fixture name" in dialog.verdict.text()
    dialog.fixture_id.setText("mount-1")
    assert dialog.save_button.isEnabled(), dialog.verdict.text()


def test_notes_are_optional_and_record_saves(qtbot, fixture):
    dialog = make(qtbot, fixture, camera_serial="4108123456")
    dialog.fixture_id.setText("mount-1")
    dialog.notes.setText("")
    dialog.save()
    assert dialog.record is not None and dialog.record.patterned_surface_notes == ""


def test_live_check_rejects_wrong_direction_and_outside_safe_z(qtbot, fixture):
    dialog = make(qtbot, fixture, camera_serial="X")
    dialog.fixture_id.setText("mount-1")
    dialog.z[1].setValue(100.5)
    dialog.wd[1].setValue(dialog.wd[0].value() - 0.5)
    assert not dialog.save_button.isEnabled() and "wrong way" in dialog.verdict.text()
    dialog.wd[1].setValue(dialog.wd[0].value() + 0.5)
    assert dialog.save_button.isEnabled()
    dialog.z[1].setValue(150)
    assert not dialog.save_button.isEnabled() and "safe Z range" in dialog.verdict.text()


def test_read_from_printer_fills_z(qtbot, fixture):
    dialog = make(qtbot, fixture, camera_serial="X", read_z=lambda: 100.25)
    dialog._read_printer_z(dialog.z[1])
    assert dialog.z[1].value() == pytest.approx(100.25)
