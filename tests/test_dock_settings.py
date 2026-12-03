"""Holder X... in the Measure box: [dock] pickup X can be changed in the app (Y and Z stay)."""
import pytest

import dock
import machine_settings
from pathprogrammer.ui.dock_settings import DockXDialog, save_pickup_x, x_range


@pytest.fixture
def toml(tmp_path, monkeypatch):
    f = tmp_path / "machine_settings.toml"
    f.write_text(machine_settings.DEFAULT_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv(machine_settings.ENV_VAR, str(f))      # never touch the repo's file
    return f


def test_dialog_saves_only_the_x(qtbot, toml):
    before = machine_settings.load().dock
    dlg = DockXDialog(machine_settings.load())
    qtbot.addWidget(dlg)
    dlg.x.setValue(85.5)
    dlg.save()
    after = machine_settings.load().dock
    assert after.pickup == (85.5, before.pickup[1], before.pickup[2])
    assert dlg.saved.dock.pickup[0] == 85.5
    # the next pickup drives along the door to the new X
    xs = [m.x for m in dock.pickup_plan(after, (195.0, 200.0, 50.0)) if isinstance(m, dock.Move) and m.x is not None]
    assert xs == [85.5]


def test_the_spin_box_stays_in_front_of_the_holder(qtbot, toml):
    s = machine_settings.load()
    lo, hi = x_range(s)
    assert (lo, hi) == (max(s.printer.travel_x[0], s.dock.keepout_x[0]), min(s.printer.travel_x[1], s.dock.keepout_x[1]))
    dlg = DockXDialog(s)
    qtbot.addWidget(dlg)
    dlg.x.setValue(hi + 50)
    assert dlg.x.value() == hi


def test_an_x_outside_the_keepout_is_not_written(toml):
    text = toml.read_text(encoding="utf-8")
    with pytest.raises(machine_settings.SettingsError):
        save_pickup_x(machine_settings.load().dock.keepout_x[1] + 10)
    assert toml.read_text(encoding="utf-8") == text
