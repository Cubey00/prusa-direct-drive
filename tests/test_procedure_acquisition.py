"""S06/S07 in the whole measuring procedure: the photo settle time is a setting (remembered, recorded)
and every photo in procedure.json carries an acquisition record whose force label is valid only when
the calibrator's force stream gives a fresh, steady force before and after the capture."""
import json
import time

import pytest

from pathprogrammer import acquisition

from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_procedure import reach_and_touch, run, start, wait      # noqa: F401 (fixture)


def capture_and_save(w, qtbot, n, *, force_after=None, frame_delay_s=0.0, shift_request_s=0.0):
    """Photo n is asked for; the 'camera' returns its frame frame_delay_s after the request, the
    calibrator then streams force_after (None: nothing), then the file is saved."""
    wait(qtbot, lambda: len(w._shots) >= n)
    path = w._shots[n - 1]
    p = w._proc
    if shift_request_s:
        p["acq"]["requested"] -= shift_request_s          # as if the request was this much earlier
    requested = p["acq"]["requested"]
    w.photo.feed._captures[str(path)] = {"requested_mono_s": requested,
                                         "frame_mono_s": requested + frame_delay_s,
                                         "start_after_request": True, "exposure_us": 20000.0,
                                         "camera": {"device_timestamp": 42}}
    if force_after is not None:
        msg(w, "force", g=force_after, t=acquisition.now())
    path.write_bytes(b"tif")
    w.photo.photoSaved.emit(path, None)
    return path


def first_photo(w, qtbot, **kw):
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1, force=8.0)   # streams 8.3 g before the request
    folder = capture_and_save(w, qtbot, 1, **kw).parent
    wait(qtbot, lambda: w._proc["photos"])                  # filed once its force record is complete
    data = json.loads((folder / "procedure.json").read_text())
    w._procedure_finish("Test complete", "ok", retract=False)
    return data, data["photos"][0]


def test_steady_force_before_and_after_gives_a_valid_label(run, qtbot):
    data, photo = first_photo(run, qtbot, force_after=8.5)
    rec = photo["acquisition"]
    assert rec["valid"] is True and photo["label_valid"] is True and rec["invalid_reason"] is None
    assert rec["force"]["before"]["g"] == pytest.approx(8.3) and rec["force"]["after"]["g"] == pytest.approx(8.5)
    assert rec["label_force_g"] == pytest.approx(8.4)
    assert photo["force_g"] == pytest.approx(8.3)          # kept: the live force at the request
    assert rec["completed"]["event"] == "frame_received" and rec["exposure"]["start_after_request"] is True
    assert rec["exposure"]["camera"] == {"device_timestamp": 42} and rec["exposure"]["bounds_verified"] is False
    assert rec["z"]["reported"] == pytest.approx(93.2) and rec["z"]["contact_z"] == pytest.approx(93.2)
    assert rec["z"]["commanded"] is None                   # the first touch is a search, not a commanded Z
    assert rec["settle_configured_s"] == 0.0 and rec["settle_s_min"] >= 0.0
    assert data["photo_settle_ms"] == 0 and data["acquisition_schema"] == rec["schema_version"]


def test_force_that_relaxes_during_the_capture_is_an_invalid_label(run, qtbot):
    _, photo = first_photo(run, qtbot, force_after=-20.0)   # 8.3 g -> -20 g: far beyond the tolerance
    rec = photo["acquisition"]
    assert rec["valid"] is False and photo["label_valid"] is False and rec["label_force_g"] is None
    assert "force changed 28.30 g" in rec["invalid_reason"]


def test_a_force_value_that_arrives_just_after_the_save_still_counts(run, qtbot):
    """2026-12-08: 19 of 22 labels invalid. The force streams at 10 Hz and the photo was filed ~20 ms
    after its frame, before the next force value was in; now the record waits for it."""
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1, force=8.0)
    path = capture_and_save(w, qtbot, 1, force_after=None)
    qtbot.wait(60)
    assert not w._proc["photos"]                           # still waiting for the value after the capture
    msg(w, "force", g=8.5, t=acquisition.now())            # the next 10 Hz value
    wait(qtbot, lambda: w._proc["photos"])
    rec = json.loads((path.parent / "procedure.json").read_text())["photos"][0]["acquisition"]
    assert rec["valid"] is True and rec["force"]["after"]["g"] == pytest.approx(8.5)
    w._procedure_finish("Test complete", "ok", retract=False)


def test_no_force_after_the_capture_is_an_invalid_label(run, qtbot):
    _, photo = first_photo(run, qtbot, force_after=None)
    rec = photo["acquisition"]
    assert rec["valid"] is False and "no force sample after the capture" in rec["invalid_reason"]


def test_a_capture_that_took_too_long_is_an_invalid_label(run, qtbot):
    _, photo = first_photo(run, qtbot, force_after=8.4, frame_delay_s=4.0, shift_request_s=4.0)
    rec = photo["acquisition"]
    assert rec["valid"] is False and "capture took 4.000 s" in rec["invalid_reason"]


def test_without_camera_timing_the_file_save_bounds_the_capture(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    wait(qtbot, lambda: len(w._shots) >= 1)
    msg(w, "force", g=8.4)
    path = w._shots[0]
    path.write_bytes(b"tif")
    w.photo.photoSaved.emit(path, None)
    wait(qtbot, lambda: w._proc["photos"])
    rec = json.loads((path.parent / "procedure.json").read_text())["photos"][0]["acquisition"]
    assert rec["completed"]["event"] == "file_saved" and rec["exposure"]["start_after_request"] is False
    assert "may have started before the request" in rec["exposure"]["note"]
    w._procedure_finish("Test complete", "ok", retract=False)


def test_a_step_photo_records_commanded_and_reported_z(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    capture_and_save(w, qtbot, 1, force_after=8.4)
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    msg(w, "force", g=40.2)
    folder = capture_and_save(w, qtbot, 2, force_after=40.4).parent
    rec = json.loads((folder / "procedure.json").read_text())["photos"][1]["acquisition"]
    assert rec["z"]["commanded"] == pytest.approx(93.1) and rec["z"]["reported"] == pytest.approx(93.1)
    assert rec["z"]["contact_z"] == pytest.approx(93.2) and rec["valid"] is True
    w._procedure_finish("Test complete", "ok", retract=False)


def test_settle_time_is_remembered_and_recorded(run, qtbot):
    w = run
    w.measure.settle_ms.setValue(750)
    assert int(float(w.settings.value("measure/settle_ms"))) == 750
    w.measure.settle_ms.setValue(0)
    w._load_procedure_settings()
    assert w.measure.settle_ms.value() == 0
    w.measure.settle_ms.setValue(300)
    w.measure.settle_ms.setValue(20000)                     # clamped to the maximum (10 s)
    assert w.measure.settle_ms.value() == 10000
    w.measure.settle_ms.setValue(300)
    start(w, steps=1)
    assert not w.measure.settle_ms.isEnabled() or not w._benchmark_plate
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    w.measure.settle_ms.setValue(1000)                      # a change during the run does not apply to it
    path = capture_and_save(w, qtbot, 1, force_after=8.4)
    folder = path.parent
    data = json.loads((folder / "procedure.json").read_text())
    manifest = json.loads((folder / "run_manifest.json").read_text())
    rec = data["photos"][0]["acquisition"]
    assert data["photo_settle_ms"] == 300 and manifest["acquisition"]["photo_settle_ms"] == 300
    assert rec["settle_configured_s"] == pytest.approx(0.3)
    assert rec["settle_s_min"] >= 0.299                     # the bed really stood still that long
    w._procedure_finish("Test complete", "ok", retract=False)
