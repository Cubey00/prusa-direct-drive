"""Follow-up review #2: only a current force becomes a numeric photo force label. A missing force
is null (never 0.0), an old one (live stream or contact force) is null with the reason, the file
name says F-unknown and the measurements.csv force cell stays empty."""
import json
import time

import pytest

from pathprogrammer import acquisition, validate_run
from pathprogrammer.ui import photo_panel
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_measure import calibrate
from tests.test_procedure import run, save_photo, start, wait           # noqa: F401 (fixture)


def _touch(w, qtbot, **force):
    """Point 1: arrive above it, the creep touches at Z 93.2 with the given touch_done force keys."""
    wait(qtbot, lambda: len(w.server.gotos) == 1)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: len(w.server.creeps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="The sensor touches the object.", z=93.2, **force)


def _first_photo_record(w, qtbot, steady=False):
    folder = save_photo(w, qtbot, 1, steady=steady).parent
    w._procedure_finish("Test done.", "ok", retract=False)
    data = json.loads((folder / "procedure.json").read_text())
    rows = (folder / "measurements.csv").read_text().splitlines()
    return folder, data, data["photos"][0], rows[1].split(";")


# ---------------- in the Measure procedure ----------------

def test_fresh_live_force_is_the_label(run, qtbot):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=8.0)
    msg(w, "force", g=8.3)
    folder, data, photo, row = _first_photo_record(w, qtbot, steady=True)
    assert photo["force_g"] == pytest.approx(8.3) and "force_stale" not in photo
    assert photo["force_settled_g"] == pytest.approx(8.0) and "label_valid" not in photo
    assert "_F8.3g_" in photo["file"] and row[4] == "8.3"
    assert validate_run.validate(folder).ok


def test_old_live_force_is_null(run, qtbot):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=8.0)
    msg(w, "force", g=8.3)
    w._live_force_at -= 5.0                       # the stream stopped 5 s ago (the contact force is fresh)
    folder, data, photo, row = _first_photo_record(w, qtbot)
    assert photo["force_g"] is None and photo["force_stale"] is True and "5.0 s old" in photo["force_note"]
    assert "_F-unknown_" in photo["file"] and row[4] == ""
    assert validate_run.validate(folder).ok


def test_a_late_arriving_old_sample_is_not_current(run, qtbot):
    """Review 2026-12-14: a 47 g sample taken 2 s earlier was accepted as current on arrival. Its age
    now counts from the sample time the calibrator sends (t), and the record says so."""
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=8.0)
    msg(w, "force", g=47.0, t=acquisition.now() - 2.0)            # arrives now, taken 2 s ago
    folder, data, photo, row = _first_photo_record(w, qtbot)
    assert photo["force_g"] is None and photo["force_stale"] is True
    assert photo["force_time_basis"] == "sample" and photo["force_age_s"] >= 2.0
    assert photo["force_age_limit_s"] == w.LIVE_FORCE_MAX_AGE_S
    assert "_F-unknown_" in photo["file"] and row[4] == ""


def test_a_fresh_label_records_its_age(run, qtbot):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=8.0)
    msg(w, "force", g=8.3, t=acquisition.now() - 0.2)
    folder, data, photo, row = _first_photo_record(w, qtbot, steady=True)
    assert photo["force_g"] == pytest.approx(8.3) and photo["force_time_basis"] == "sample"
    assert photo["force_age_s"] < w.LIVE_FORCE_MAX_AGE_S


def test_no_live_force_and_an_old_contact_force_is_null(run, qtbot):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=8.0)
    w._contact["force_at"] -= 120.0               # never streamed; the touch force is 2 minutes old
    folder, data, photo, row = _first_photo_record(w, qtbot)
    assert not w._live_force
    assert photo["force_g"] is None and photo["force_stale"] is True
    assert "touch force is 120.0 s old" in photo["force_note"]
    assert photo["force_settled_g"] == pytest.approx(8.0)          # still the touch's own record
    assert "_F-unknown_" in photo["file"] and row[4] == ""
    assert "NaN" not in (folder / "procedure.json").read_text()
    report = validate_run.validate(folder)
    assert report.ok, report.text()


def test_no_live_force_and_a_fresh_contact_force_is_used(run, qtbot):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=8.0)
    folder, data, photo, row = _first_photo_record(w, qtbot)
    assert photo["force_g"] == pytest.approx(8.0) and "force_stale" not in photo
    assert "_F8.0g_" in photo["file"]
    # no force sample around the capture: recorded as it is, the value is not withheld (2026-12-09)
    assert "label_valid" not in photo and row[4] == "8.0"
    assert photo["acquisition"]["force"]["after"] is None
    report = validate_run.validate(folder)
    assert report.ok, report.text()


@pytest.mark.parametrize("force", [{}, {"force_g": None}])
def test_missing_touch_force_is_null_never_zero(run, qtbot, force):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, **force)
    assert w._contact["force_g"] is None
    assert "force unknown" in w.measure.status.text() and "force unknown" in w.measure.depth_label.text()
    folder, data, photo, row = _first_photo_record(w, qtbot)
    assert photo["force_settled_g"] is None and photo["force_g"] is None and photo["force_stale"] is True
    assert "reported none" in photo["force_note"] and "_F-unknown_" in photo["file"] and row[4] == ""
    assert data["points"][0].get("contact_force_g", None) is None
    report = validate_run.validate(folder)
    assert report.ok, report.text()


def test_a_real_zero_force_stays_zero(run, qtbot):
    w = run
    start(w, steps=1)
    _touch(w, qtbot, force_g=0.0)
    folder, data, photo, row = _first_photo_record(w, qtbot)
    assert photo["force_settled_g"] == 0.0 and photo["force_g"] == 0.0 and "force_stale" not in photo
    assert "_F0.0g_" in photo["file"]


def test_a_step_without_a_force_drops_the_previous_one(win, plate):
    win.server.creep = lambda fast, mx, *speeds: True
    win.server.step = lambda mm, g: True
    calibrate(plate)
    win.open_model(plate)
    win.measure.hover_btn.click()
    msg(win, "goto_done", label="point 1", ok=True, message="")
    win.measure.touch_btn.click()
    msg(win, "touch_done", ok=True, status="ok", message="Touched.", z=93.2, force_g=8.0)
    win.measure.step_btn.click()
    msg(win, "touch_done", ok=True, status="ok", message="", z=93.1)          # moved, no force sent
    assert win._contact["force_g"] is None and "force unknown" in win.measure.status.text()
    tag = win._photo_tag()
    assert tag["force_stale"] is True and not photo_panel.force_known(tag)     # not the 8.0 g from before


# ---------------- manual 'Take photo' ----------------

@pytest.fixture
def manual(win, plate, tmp_path):
    """The window after a manual first touch, no live force streamed; 'Take photo' goes to tmp."""
    win.server.creep = lambda fast, mx, *speeds: True
    calibrate(plate)
    win.open_model(plate)
    win.measure.hover_btn.click()
    msg(win, "goto_done", label="point 1", ok=True, message="")
    win.measure.touch_btn.click()
    msg(win, "touch_done", ok=True, status="ok", message="Touched.", z=93.2, force_g=8.0)
    win.photo.settings.setValue("photo_folder", str(tmp_path / "photos"))
    shots = []
    win.photo.feed.take_photo = lambda folder, name=None, *, raw=False: shots.append((folder, name)) or True
    win._manual_shots = shots
    return win


def _take_manual_photo(w):
    """Press 'Take photo' and let the camera save it; returns (file name, measurements.csv row)."""
    w.photo.take_photo()
    folder, name = w._manual_shots[-1]
    path = folder / name
    folder.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"II*\x00" + bytes(16))
    w.photo.photoSaved.emit(path, None)
    rows = (folder / photo_panel.LOG_NAME).read_text(encoding="utf-8").splitlines()
    return name, rows[-1].split(";")


def test_manual_photo_with_a_fresh_contact_force(manual):
    name, row = _take_manual_photo(manual)
    assert "_F8.0g_" in name and row[4] == "8.0"


def test_manual_photo_minutes_after_the_touch_has_no_force(manual):
    manual._contact["force_at"] = acquisition.now() - 300.0        # the touch was 5 minutes ago
    name, row = _take_manual_photo(manual)
    assert "_F-unknown_" in name and row[4] == ""
    assert "force unknown" in manual.photo.saved_label.text() and "300.0 s old" in manual.photo.saved_label.text()


def test_manual_photo_with_fresh_and_old_live_force(manual):
    msg(manual, "force", g=12.4)
    name, row = _take_manual_photo(manual)
    assert "_F12.4g_" in name and row[4] == "12.4"
    manual._live_force_at -= 5.0
    name, row = _take_manual_photo(manual)
    assert "_F-unknown_" in name and row[4] == ""
