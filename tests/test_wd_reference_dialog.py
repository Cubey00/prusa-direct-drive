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


def test_save_stays_on_a_small_screen(qtbot, fixture, monkeypatch):
    """On a laptop the dialog was taller than the screen and Save could not be reached: the form
    scrolls now and the buttons stay below it, inside the screen."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QScreen
    small = QRect(0, 0, 1280, 500)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda self: small)
    dialog = make(qtbot, fixture, camera_serial="X")
    dialog.show()
    qtbot.waitExposed(dialog)
    assert dialog.height() <= 0.9 * small.height() + 1
    save = dialog.save_button
    bottom = save.mapTo(dialog, save.rect().bottomLeft()).y()
    assert save.isVisible() and 0 < bottom <= dialog.height()


def test_safe_z_range_is_set_in_the_window(qtbot, fixture):
    """With the unset range 0-0 in the settings the range is entered here, and saved with the record."""
    dialog = make(qtbot, replace(fixture, safe_z_min_mm=0.0, safe_z_max_mm=0.0, reference_z_mm=0.0),
                  camera_serial="X", z_max=273.0)
    dialog.fixture_id.setText("mount-1")
    dialog.z[0].setValue(55)
    dialog.z[1].setValue(57)
    dialog.wd[0].setValue(12)
    dialog.wd[1].setValue(14)
    assert not dialog.save_button.isEnabled() and "Set the safe Z range" in dialog.verdict.text()
    dialog.safe_min.setValue(54)
    dialog.safe_max.setValue(300)
    assert "at most 273" in dialog.verdict.text()
    dialog.safe_max.setValue(80)
    assert dialog.save_button.isEnabled(), dialog.verdict.text()
    dialog.safe_min.setValue(56)                     # position 1 (Z 55) now outside
    assert not dialog.save_button.isEnabled() and "outside the safe Z range 56–80" in dialog.verdict.text()
    dialog.safe_min.setValue(54)
    dialog.save()
    assert dialog.record is not None and dialog.safe_range == (54, 80)


def test_some_z_in_the_range_must_keep_the_minimum_working_distance(qtbot, fixture):
    """The closest Z may be below the minimum WD (motion starts higher, usable_z); a range where
    even the farthest Z cannot keep it is refused."""
    dialog = make(qtbot, replace(fixture, minimum_wd_mm=5.0), camera_serial="X")
    dialog.fixture_id.setText("mount-1")
    dialog.z[0].setValue(85)
    dialog.z[1].setValue(86)
    dialog.wd[0].setValue(3)                         # WD 3 at Z 85, 4 at Z 86
    dialog.wd[1].setValue(4)
    dialog.safe_min.setValue(80)
    dialog.safe_max.setValue(86)                     # WD at most 4 - accuracy: never 5
    assert not dialog.save_button.isEnabled() and "minimum 5" in dialog.verdict.text()
    dialog.safe_max.setValue(95)                     # WD 13 there: fine, even with Z 80 at WD -2
    assert dialog.save_button.isEnabled(), dialog.verdict.text()
