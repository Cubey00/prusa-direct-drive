"""'Do whole measuring procedure': home X/Y, then every part of the plate (touch, N steps, a photo
at each), all in one folder."""
import json
import re
from pathlib import Path

import pytest

from pathprogrammer import indentation
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_measure import benchmark_plate, calibrate  # noqa: F401 (fixture)


@pytest.fixture
def run(win, plate, tmp_path, qtbot):
    """The window with a calibrated plate (2 parts), a fake printer and a fake camera; photos go to tmp."""
    calibrate(plate)
    win.open_model(plate)
    win.measure.settle_ms.setValue(0)
    s = win.server
    s.creeps, s.steps, s.halts = [], [], 0
    s.creep = lambda fast, mx, *speeds: s.creeps.append((fast, mx)) or True
    s.step = lambda mm, g: s.steps.append((round(mm, 3), g)) or True
    s.halt = lambda: setattr(s, "halts", s.halts + 1) or True
    shots = []
    feed = win.photo.feed
    feed.connected = True
    feed.take_photo = lambda folder, name=None, *, raw=False: shots.append(Path(folder) / name) or True
    win.photo.settings.setValue("photo_folder", str(tmp_path / "photos"))
    win._shots = shots
    return win


def wait(qtbot, cond):
    qtbot.waitUntil(lambda: bool(cond()), timeout=3000)


def save_photo(w, qtbot, n, steady=True):
    """Wait for photo n to be asked for, then let the 'camera' save it. steady: the camera returns its
    frame right at the request and the calibrator then streams the same force again, so the S07
    acquisition record has a fresh, unchanged force before and after the capture (a valid label).
    steady=False: nothing is streamed after the request (for tests of a stale force)."""
    from pathprogrammer import acquisition
    wait(qtbot, lambda: len(w._shots) >= n)
    path = w._shots[n - 1]
    p = w._proc
    if steady and p is not None and "acq" in p and w._live_force:
        requested = p["acq"]["requested"]
        w.photo.feed._captures[str(path)] = {"requested_mono_s": requested, "frame_mono_s": requested,
                                             "start_after_request": True}
        msg(w, "force", g=w._live_force[-1], t=acquisition.now())
    path.write_bytes(b"II*\x00" + bytes(16))                 # a TIFF header, enough for validate_run
    w.photo.photoSaved.emit(path, None)
    wait(qtbot, lambda: filed(w, p, path))     # without a force value after it: filed after the gap limit
    return path


def filed(w, p, path):
    """The photo is in the run's records (it waits for the force value after its capture)."""
    return w._proc is not p or any(r.get("file") == path.name for r in p["photos"] + p["failed_photos"])


def start(w, steps, step_mm=0.1, max_g=300.0):
    w.measure.n_steps.setValue(steps)
    w.measure.step_mm.setValue(step_mm)
    w.measure.max_force.setValue(max_g)
    w.measure.proc_btn.click()
    assert w.server.home_only and w.server.home_only[-1][0] == "home"
    assert not w.measure.proc_btn.isEnabled() and not w.measure.hover_btn.isEnabled()
    msg(w, "goto_done", label="home", ok=True, message="X and Y homed.")


def reach_and_touch(w, qtbot, label, n_gotos, n_creeps, z0=93.2, force=8.0):
    """The head arrives above `label`, the creep finds the object at z0."""
    wait(qtbot, lambda: len(w.server.gotos) == n_gotos and w.server.gotos[-1][0] == label)
    assert w.server.homes[-1] is False                     # homed once at the start: not again
    msg(w, "goto_done", label=label, ok=True, message="")
    wait(qtbot, lambda: len(w.server.creeps) == n_creeps)
    assert w.server.creeps[-1] == (1.5, 8.0)
    msg(w, "touch_done", ok=True, status="ok", message="The sensor touches the object.", z=z0, force_g=force)
    msg(w, "force", g=force + 0.3)


def do_steps(w, qtbot, n, first_photo, z0=93.2, steps_before=0):
    for i in range(1, n + 1):
        wait(qtbot, lambda: len(w.server.steps) == steps_before + i)
        msg(w, "touch_done", ok=True, status="ok", message="", z=z0 - 0.1 * i, force_g=40.0 * i)
        msg(w, "force", g=40.0 * i + 0.5)
        save_photo(w, qtbot, first_photo + i)


def test_whole_procedure_measures_every_part_into_one_folder(run, qtbot, monkeypatch):
    import machine_settings
    w = run
    sent = []
    monkeypatch.setattr(w.notifier, "configured", lambda: True)
    monkeypatch.setattr(w.notifier, "send", lambda text, title, priority=3, tags=(): sent.append((title, text)) or True)
    # the copied settings carry the printer's saved camera scale; this run has none
    machine_settings.save_values("camera", {"px_per_mm_head": []})
    start(w, steps=2)
    # point 1
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    first = save_photo(w, qtbot, 1)
    folder = first.parent
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", folder.name)       # date_start time
    assert folder.parent.name == "photos" and "_d0.000mm_F8.3g_" in first.name
    do_steps(w, qtbot, 2, first_photo=1)
    # on to point 2 (the calibrator lifts to the travel height first), the same again
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2, z0=92.7, force=6.0)
    save_photo(w, qtbot, 4)
    do_steps(w, qtbot, 2, first_photo=4, z0=92.7, steps_before=2)
    # done: back up to 3 mm above the last part
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    assert w.server.gotos[-1][0] == "point 2"
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    assert "All parts measured" in w.measure.status.text() and w.measure.proc_btn.isEnabled()
    assert len(w._shots) == 6 and all(p.parent == folder for p in w._shots)
    data = json.loads((folder / "procedure.json").read_text())
    assert [(r["point"], r["result"], r["steps_done"], r["photos"]) for r in data["points"]] == \
        [(1, "all 2 steps done", 2, 3), (2, "all 2 steps done", 2, 3)]
    assert [p["point"] for p in data["photos"]] == [1, 1, 1, 2, 2, 2]
    assert data["indentation_compensation"]["mode"] == "quick"
    assert data["indentation_compensation"]["calibration_holder"] == "nylon stevige houder"
    assert [p["z_travel_mm"] for p in data["photos"]] == pytest.approx([0.0, 0.1, 0.2] * 2)
    assert [p["indentation_mm"] for p in data["photos"]] == pytest.approx(
        [0.0, 0.0953, 0.1894, 0.0, 0.0950, 0.1891])
    assert [p["force_g"] for p in data["photos"]] == pytest.approx([8.3, 40.5, 80.5, 6.3, 40.5, 80.5])
    assert data["photos"][0]["object"] != data["photos"][3]["object"]
    assert data["photos"][2]["head_z"] == pytest.approx(93.0)
    assert (folder / "measurements.csv").read_text().count("\n") == 7            # header + 6 photos
    assert data["camera_orientation"]["measured"] is False      # no Automatic calibration yet
    assert [t for t, _ in sent] == ["Measuring done"] and "6 photos" in sent[0][1]   # phone notification


@pytest.mark.parametrize("mode", [indentation.OFF, indentation.STAGED])
def test_procedure_uses_and_records_selected_holder_mode(run, qtbot, mode):
    w = run
    w.measure.indentation_mode.setCurrentIndex(w.measure.indentation_mode.findData(mode))
    assert w.settings.value("measure/indentation_mode") == mode
    calls = []
    w.server.step = lambda mm, stop_g, **kwargs: calls.append((mm, stop_g, kwargs)) or True
    start(w, steps=1)
    assert not w.measure.indentation_mode.isEnabled()
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: calls)
    mm, stop_g, kwargs = calls[0]
    assert (mm, stop_g) == (0.1, 300.0)
    if mode == indentation.STAGED:
        assert kwargs["staged"] == {"target_mm": 0.1, "contact_z": 93.2, "contact_force_g": 8.0}
        assert kwargs["min_z"] == pytest.approx(93.0562167)
    else:
        assert kwargs == {}
    moves = [{"move": 1, "kind": "nominal", "estimated_before_mm": 0.0, "start_z": 93.2, "commanded_z": 93.1,
              "end_z": 93.1, "z_travel_mm": 0.1, "settled_force_g": 120.0, "estimated_mm": 0.0825,
              "force_limit_hit": False},
             {"move": 2, "kind": "correction", "estimated_before_mm": 0.0825, "start_z": 93.1,
              "commanded_z": 93.0825, "end_z": 93.08, "z_travel_mm": 0.12, "settled_force_g": 145.0,
              "estimated_mm": float("nan"), "force_limit_hit": False}]
    staged = {"moves": moves, "stop_reason": "within_tolerance"} if mode == indentation.STAGED else None
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.08, force_g=145.0,
        **({"staged": staged} if staged else {}))
    msg(w, "force", g=145.0)
    save_photo(w, qtbot, 2)
    data = json.loads((folder / "procedure.json").read_text())
    manifest = json.loads((folder / "run_manifest.json").read_text())
    assert data["indentation_compensation"]["mode"] == mode
    assert manifest["procedure"]["indentation_compensation"] == data["indentation_compensation"]
    photo = data["photos"][1]
    assert photo["head_z"] == 93.08 and photo["z_travel_mm"] == 0.12
    if mode == indentation.STAGED:
        assert photo["indentation_mm"] == 0.1 and photo["target_reached"] is True
        assert photo["staged_stop_reason"] == "within_tolerance"
        assert [m["kind"] for m in photo["staged_moves"]] == ["nominal", "correction"]
        assert photo["staged_moves"][0]["settled_force_g"] == 120.0
        assert photo["staged_moves"][1]["estimated_mm"] is None          # NaN never reaches the JSON
        assert "staged_moves" not in data["photos"][0]                   # first touch: no step yet
    else:
        assert photo["indentation_mm"] == 0.12
        assert "staged_moves" not in photo and "staged_stop_reason" not in photo


def test_a_stale_live_force_is_null_with_its_reason_in_procedure_json(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    save_photo(w, qtbot, 1)
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    w._live_force_at -= 5.0                                 # the force stream stopped 5 s ago
    folder = save_photo(w, qtbot, 2, steady=False).parent
    text = (folder / "procedure.json").read_text()
    assert "NaN" not in text                                # strict JSON
    photo = json.loads(text)["photos"][1]
    assert photo["force_g"] is None and photo["force_stale"] is True
    assert photo["indentation_mm"] is None and photo["z_travel_mm"] == 0.1
    assert "_d-unknown_" in photo["file"]
    age = re.search(r"last value (\d+\.\d) s old", photo["force_note"])
    assert age and 5.0 <= float(age.group(1)) < 30    # a slow machine adds a little (CI: 5.1 s)


def test_procedure_records_the_camera_orientation(run, qtbot):
    import machine_settings
    machine_settings.save_values("camera", {"px_per_mm_head": [[-50.0, 0.0], [0.0, 50.0]],
                                            "orientation_measured_at": "2026-12-02T09:00:00",
                                            "orientation_source": "autocal_2026-12-02_09-00-00"})
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    o = json.loads((folder / "procedure.json").read_text())["camera_orientation"]
    assert o["measured"] is True and o["source"] == "autocal_2026-12-02_09-00-00"
    assert o["rotation_deg"] == pytest.approx(0.0) and o["mirrored"] is False
    assert o["px_per_mm_head_move"] == [[-50.0, 0.0], [0.0, 50.0]]


def test_max_force_ends_that_part_and_goes_on(run, qtbot):
    w = run
    start(w, steps=10, step_mm=0.2, max_g=150.0)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    save_photo(w, qtbot, 1)
    wait(qtbot, lambda: len(w.server.steps) == 1)
    assert w.server.steps[-1] == (0.2, 150.0)
    msg(w, "touch_done", ok=False, status="limit", message="Stopped: the force went above 150 g.",
        z=93.05, force_g=151.0)
    save_photo(w, qtbot, 2)                                 # a photo at the max force too
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    assert len(w.server.steps) == 1                         # no more steps on point 1
    data = json.loads((w._shots[0].parent / "procedure.json").read_text())
    assert data["points"][0]["result"] == "max force 150 g reached" and data["photos"][-1]["at_max_force"]
    # review 2026-12-14: the contact and the limit photo both said step 0; now each is its own attempt
    first, limit = data["photos"][0], data["photos"][1]
    assert (first["phase"], limit["phase"]) == ("contact", "limit")
    assert first["attempt_id"] != limit["attempt_id"] and limit["completed_steps"] == 0
    row = (w._shots[0].parent / "measurements.csv").read_text().splitlines()
    header, last = row[0].split(";"), row[2].split(";")
    assert header[-4:] == ["attempt_id", "phase", "at_max_force", "z_travel_mm"]
    assert last[-3:-1] == ["limit", "1"] and float(last[-1]) == pytest.approx(0.15)


def test_a_part_without_contact_is_skipped(run, qtbot):
    w = run
    start(w, steps=1)
    wait(qtbot, lambda: len(w.server.gotos) == 1)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: len(w.server.creeps) == 1)
    msg(w, "touch_done", ok=False, status="no_contact", message="No contact within 15 mm")
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    save_photo(w, qtbot, 1)
    do_steps(w, qtbot, 1, first_photo=1)
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    assert "1 part(s) skipped" in w.measure.status.text()
    data = json.loads((w._shots[0].parent / "procedure.json").read_text())
    assert data["points"][0]["result"].startswith("skipped") and data["points"][1]["photos"] == 2


def test_stop_ends_the_procedure_without_moving(run, qtbot, monkeypatch):
    w = run
    sent = []
    monkeypatch.setattr(w.notifier, "configured", lambda: True)
    monkeypatch.setattr(w.notifier, "send", lambda *a, **k: sent.append(a) or True)
    start(w, steps=5)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    save_photo(w, qtbot, 1)
    wait(qtbot, lambda: len(w.server.steps) == 1)
    w.stop()
    assert w._proc is None and w.server.halts == 1
    msg(w, "touch_done", ok=False, status="aborted", message="Stopped.", z=93.15, force_g=20.0)
    assert w.measure.proc_btn.isEnabled() and len(w.server.gotos) == 1      # not lifted by itself
    assert not sent                                     # STOP: the user is at the printer, no notification


def test_a_lost_camera_is_waited_for_and_the_run_goes_on(run, qtbot, monkeypatch):
    """2026-12-08: a camera that dropped out ended the whole run. Now it waits (status + one phone
    notification) and takes the photo once the camera is back."""
    w = run
    sent = []
    monkeypatch.setattr(w.notifier, "configured", lambda: True)
    monkeypatch.setattr(w.notifier, "send", lambda text, title, priority=3, tags=(): sent.append(title) or True)
    feed = w.photo.feed
    take = feed.take_photo
    feed.take_photo = lambda *a, **k: feed.connected and take(*a, **k)
    start(w, steps=1)
    feed.connected = False                                  # gone before the first photo
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    wait(qtbot, lambda: "Camera disconnected" in w.measure.status.text())
    qtbot.wait(50)
    assert w._proc is not None and not w._shots and sent == ["Camera disconnected"]
    feed.connected = True
    w.photo.stateChanged.emit(True, "Camera connected")
    save_photo(w, qtbot, 1)                                 # taken once it is back
    assert sent == ["Camera disconnected", "Camera back"]
    # it drops out again after the next photo was asked for: the photo timeout waits too
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    msg(w, "force", g=40.5)
    wait(qtbot, lambda: len(w._shots) == 2)
    feed.connected = False
    w._procedure_photo_timed_out(w._timeout_token)
    assert w._proc is not None and "Camera disconnected" in w.measure.status.text()
    feed.connected = True
    w.photo.stateChanged.emit(True, "Camera connected")
    save_photo(w, qtbot, 2)                                 # the queued request, saved late
    wait(qtbot, lambda: len(w.server.gotos) == 2)
    assert w._proc is not None and not w._proc.get("failed_photos")


def test_procedure_needs_a_camera_and_a_plate(win, plate):
    win.measure.proc_btn.click()
    assert "No camera connected" in win.measure.status.text() and not win.server.home_only
    win.photo.feed.connected = True
    win.measure.proc_btn.click()
    assert "Open a plate first" in win.measure.status.text() and not win.server.home_only


def test_settings_are_remembered(run):
    w = run
    w.measure.max_force.setValue(250.0)
    w.measure.step_mm.setValue(0.05)
    w.measure.n_steps.setValue(50)
    w.measure.max_force.setValue(1.0)          # clamped to the minimum (10 g)
    w._load_procedure_settings()
    assert (w.measure.max_force.value(), w.measure.step_mm.value(), w.measure.n_steps.value()) == (10.0, 0.05, 50)


def test_procedure_uses_raw_photo_option_selected_at_start(run, qtbot):
    w = run
    w.photo.raw_photos.setChecked(True)
    start(w, steps=1)
    w.photo.raw_photos.setChecked(False)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    first = save_photo(w, qtbot, 1)
    assert first.name.endswith("_raw.fits")
    assert json.loads((first.parent / "procedure.json").read_text())["raw_photos"] is True
    w._procedure_finish("Test complete", "ok", retract=False)


def _open_benchmark(w, model):
    calibrate(model)
    assert w.open_model(model)
    s = w.server
    s.creep = lambda fast, mx, *speeds, min_z: s.creeps.append((fast, mx, min_z)) or True
    s.step = lambda mm, g, *, min_z: s.steps.append((mm, g, min_z)) or True


def test_benchmark_with_insufficient_planned_clearance_never_moves(run, benchmark_plate):
    _open_benchmark(run, benchmark_plate(height=1.2))
    run.measure.proc_btn.click()
    assert not run.server.home_only and not run.server.gotos and not run.server.creeps
    assert "Benchmark preflight failed" in run.measure.status.text()
    assert "insufficient verified clearance" in run.measure.status.text()


@pytest.mark.parametrize("contact_status", ["ok", "no_contact"])
def test_benchmark_refuses_to_indent_after_low_contact_or_miss(run, benchmark_plate, qtbot, contact_status):
    _open_benchmark(run, benchmark_plate())
    start(run, steps=10)
    wait(qtbot, lambda: len(run.server.gotos) == 1)
    msg(run, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: len(run.server.creeps) == 1)
    assert run.server.creeps[-1] == pytest.approx((0, 4.5, 81.8))
    msg(run, "touch_done", ok=contact_status == "ok", status=contact_status,
        message="No contact within 4.5 mm" if contact_status == "no_contact" else "Touched", z=81.6, force_g=8)
    wait(qtbot, lambda: len(run.server.gotos) == 2)
    msg(run, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: run._proc is None)
    assert not run.server.steps and not run._shots
    (log,) = run.photo.folder().glob("*/procedure.json")
    (record,) = json.loads(log.read_text())["points"]
    assert record["status"] == ("unsafe" if contact_status == "ok" else "missed")
    expected = "insufficient clearance" if contact_status == "ok" else "No contact"
    assert expected in record["result"]


def test_benchmark_runs_two_touches_on_same_digit_with_unique_photos(run, benchmark_plate, qtbot):
    _open_benchmark(run, benchmark_plate())
    run.measure.protocol.setCurrentIndex(run.measure.protocol.findData("random"))
    run.measure.random_count.setValue(2)
    start(run, steps=1)
    saved = []
    for i in range(2):
        label = f"point {i + 1}"
        wait(qtbot, lambda: len(run.server.gotos) == i + 1)
        msg(run, "goto_done", label=label, ok=True, message="")
        wait(qtbot, lambda: len(run.server.creeps) == i + 1)
        msg(run, "touch_done", ok=True, status="ok", message="Touched", z=82.95, force_g=6)
        saved.append(save_photo(run, qtbot, 2 * i + 1))
        wait(qtbot, lambda: len(run.server.steps) == i + 1)
        assert run.server.steps[-1] == pytest.approx((0.1, 300.0, 82.85))
        msg(run, "touch_done", ok=True, status="ok", message="Indented", z=82.85, force_g=20)
        save_photo(run, qtbot, 2 * i + 2)
    wait(qtbot, lambda: len(run.server.gotos) == 3)
    msg(run, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: run._proc is None)
    assert saved[0].name != saved[1].name
    records = json.loads((saved[0].parent / "procedure.json").read_text())
    photo_ids = [photo["touch_id"] for photo in records["photos"]]
    assert photo_ids[0] == photo_ids[1] and photo_ids[2] == photo_ids[3] and photo_ids[0] != photo_ids[2]
    assert [photo["indentation_mm"] for photo in records["photos"]] == pytest.approx([0.0, 0.098, 0.0, 0.098])
    assert all(photo["object"] == "mnist-08002" for photo in records["photos"])
    assert records["tactile_mnist"]["locations"][0]["sample_id"] == 8002
    assert (saved[0].parent / "measurements.csv").read_text().count("\n") == 5


def test_benchmark_stop_ignores_late_contact_and_does_not_retract(run, benchmark_plate, qtbot):
    _open_benchmark(run, benchmark_plate())
    start(run, steps=1)
    wait(qtbot, lambda: len(run.server.gotos) == 1)
    msg(run, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: len(run.server.creeps) == 1)
    run.stop()
    assert run.server.halts == 1
    msg(run, "touch_done", ok=True, status="ok", message="Touched", z=81.6, force_g=8)
    assert run._proc is None and not run.server.steps and not run._shots and len(run.server.gotos) == 1
    assert run._contact is None and "Stopped with STOP" in run.measure.status.text()


def test_procedure_writes_run_manifest_before_moving(run, qtbot):
    w = run
    w.measure.material_id.setText("PETG batch 3")
    w.measure.specimen_id.setText("plate 01")
    w.measure.notes.setText("first try")
    assert w.settings.value("measure/material_id") == "PETG batch 3"        # remembered on this laptop
    w.measure.n_steps.setValue(1)
    w.measure.proc_btn.click()
    assert w.server.home_only and not w.server.gotos                         # homing asked, nothing else yet
    (manifest_file,) = w.photo.folder().glob("*/run_manifest.json")
    folder = manifest_file.parent
    data = json.loads(manifest_file.read_text())
    assert data["schema_version"] == 2 and data["run"]["id"] == folder.name
    assert data["sensor"]["material_id"] == "PETG batch 3" and data["sensor"]["specimen_id"] == "plate 01"
    assert data["sensor"]["sensor_id"] is None and "sensor.sensor_id" in data["unknown"]
    assert data["acquisition"]["capture_format"] == "TIFF"
    assert data["acquisition"]["photo_settle_ms"] == 0                       # the fixture sets the settle time to 0
    assert data["acquisition"]["led_ring"]["applied"] is None                 # ring disabled in tests: unknown
    assert data["procedure"]["steps_per_part"] == 1 and data["procedure"]["points_planned"] == 2
    assert data["plate"]["manifest_copy"] == "plate_01.json" and (folder / "plate_01.json").exists()
    assert data["calibration"]["machine_settings"]["sections"]["calibration"]["cone_F1"]
    msg(w, "goto_done", label="home", ok=True, message="X and Y homed.")
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    save_photo(w, qtbot, 1)
    proc = json.loads((folder / "procedure.json").read_text())
    assert proc["manifest"] == {"file": "run_manifest.json", "schema_version": 2}
    assert json.loads(manifest_file.read_text()) == data                     # written once, not rewritten
    w._procedure_finish("Test complete", "ok", retract=False)


def test_identity_fields_are_restored(run):
    w = run
    w.measure.sensor_id.setText("sensor A")
    w.measure.sensor_id.setText("")
    w.settings.setValue("measure/material_id", "PLA")
    w._load_procedure_settings()
    assert w.measure.material_id.text() == "PLA" and w.measure.sensor_id.text() == ""


def test_procedure_does_not_start_when_the_manifest_cannot_be_written(run):
    w = run
    blocker = w.photo.folder()
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("a file where the photo folder should be")
    w.measure.proc_btn.click()
    assert "run_manifest.json" in w.measure.status.text() and "did not start" in w.measure.status.text()
    assert not w.server.home_only and not w.server.gotos and w._proc is None
    assert w.measure.proc_btn.isEnabled() and not w.photo.lighting._captures


# ---------------- S08: final status, invalid photos, log write failures ----------------

def _validate(folder):
    from pathprogrammer import validate_run
    return validate_run.validate(folder)


def test_a_complete_run_says_complete_and_csv_matches_procedure_json(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    assert json.loads((folder / "procedure.json").read_text())["status"] == "running"
    do_steps(w, qtbot, 1, first_photo=1)
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    save_photo(w, qtbot, 3)
    do_steps(w, qtbot, 1, first_photo=3, steps_before=1)
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "complete" and "[complete]" in w.measure.status.text()
    assert (data["photos_valid"], data["photos_invalid"]) == (4, 0)
    assert data["failed_photos"] == [] and all(p["valid"] and "label_valid" not in p for p in data["photos"])
    lines = (folder / "measurements.csv").read_text().splitlines()
    assert lines[0].split(";")[:5] == ["file", "time", "object", "indentation_mm", "force_g"]   # old columns first
    assert [ln.split(";")[0] for ln in lines[1:]] == [p["file"] for p in data["photos"]]
    report = _validate(folder)
    assert report.ok and not report.warnings, report.text()
    assert folder in w.photo.log_owned          # stays owned: a late save never appends a panel row


def test_the_file_is_not_complete_while_the_retract_is_pending(run, qtbot):
    """Review 2026-12-14: during the final retract procedure.json said 'complete' while the last
    point's force trace was not stored yet; a crash there left a 'complete' run with missing data."""
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    do_steps(w, qtbot, 1, first_photo=1)
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    save_photo(w, qtbot, 3)
    do_steps(w, qtbot, 1, first_photo=3, steps_before=1)
    wait(qtbot, lambda: len(w.server.gotos) == 3)               # the retract is under way
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "running" and data["finishing"] is True
    assert "force_trace" not in data["points"][-1]               # the trace of the last part is not in yet
    report = _validate(folder)
    assert not report.ok                                         # an interrupted file is never complete
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "complete" and "finishing" not in data
    assert data["retract"]["ok"] is True
    assert all("force_trace" in r for r in data["points"])


def test_a_failed_retract_is_recorded_but_keeps_the_status(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    do_steps(w, qtbot, 1, first_photo=1)
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    save_photo(w, qtbot, 3)
    do_steps(w, qtbot, 1, first_photo=3, steps_before=1)
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=False, message="Move refused")
    wait(qtbot, lambda: w._proc is None)
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "complete"
    assert data["retract"]["ok"] is False and "Move refused" in data["retract"]["message"]


def test_a_failed_photo_save_is_invalid_and_fails_the_run(run, qtbot):
    w = run
    start(w, steps=2)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    msg(w, "force", g=40.5)
    wait(qtbot, lambda: len(w._shots) == 2)
    w.photo.photoSaved.emit(w._shots[1], "No space left on device")   # the camera could not write it
    wait(qtbot, lambda: len(w.server.gotos) == 2)                      # lifts back above the part
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "failed" and "NOT saved" in w.measure.status.text()
    assert [p["file"] for p in data["photos"]] == [w._shots[0].name]            # only the photo on disk
    (bad,) = data["failed_photos"]
    assert bad["file"] == w._shots[1].name and bad["valid"] is False
    assert "No space left" in bad["invalid_reason"] and bad["z_travel_mm"] == pytest.approx(0.1)
    assert (data["photos_valid"], data["photos_invalid"]) == (1, 1)
    assert w._shots[1].name not in (folder / "measurements.csv").read_text()
    report = _validate(folder)
    assert report.ok, report.text()                        # marked correctly: only warnings
    assert report.summary["photos_invalid"] == 1 and report.summary["status"] == "failed"


def test_an_empty_photo_file_is_not_a_valid_photo(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    wait(qtbot, lambda: len(w._shots) == 1)
    w._shots[0].write_bytes(b"")
    w.photo.photoSaved.emit(w._shots[0], None)
    data = json.loads((w._shots[0].parent / "procedure.json").read_text())
    assert data["photos"] == [] and data["failed_photos"][0]["invalid_reason"].endswith("is empty")
    assert data["status"] == "running" and data["finishing"]      # final status after the retract
    wait(qtbot, lambda: len(w.server.gotos) == 2)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    assert json.loads((w._shots[0].parent / "procedure.json").read_text())["status"] == "failed"


def test_a_stale_force_photo_is_a_valid_image_with_its_reason(run, qtbot):
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    w._live_force_at -= 5.0                                 # the force stream stopped 5 s ago
    save_photo(w, qtbot, 2, steady=False)
    w._procedure_finish("All parts measured.", "ok", retract=False)
    data = json.loads((folder / "procedure.json").read_text())
    stale = data["photos"][1]
    assert stale["valid"] is True and stale["force_g"] is None and "5.0 s old" in stale["force_note"]
    assert "label_valid" not in stale and data["photos_valid"] == 2
    assert data["status"] == "complete", data.get("status_reasons")  # the software does not judge force labels
    row = (folder / "measurements.csv").read_text().splitlines()[2].split(";")
    assert row[4] == ""                                     # no force value: left empty
    report = _validate(folder)
    assert report.ok, report.text()


def test_a_failed_log_write_ends_the_run_visibly(run, qtbot, monkeypatch):
    w = run
    start(w, steps=2)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    wait(qtbot, lambda: len(w._shots) == 2)
    w._shots[1].write_bytes(b"II*\x00" + bytes(16))
    # disk full / read-only: procedure.json can't change. Not chmod: a read-only folder still takes
    # writes on Windows, so every write into the run folder fails here instead.
    real_write = Path.write_text

    def full(self, *a, **k):
        if self.parent == folder:
            raise OSError(28, "No space left on device")
        return real_write(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", full)
    w.photo.photoSaved.emit(w._shots[1], None)
    wait(qtbot, lambda: len(w.server.gotos) == 2)           # the sensor is still lifted clear
    assert len(w.server.steps) == 1                         # no further step
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    text = w.measure.status.text()
    assert "procedure.json could NOT be written" in text and "[failed]" in text
    monkeypatch.setattr(Path, "write_text", real_write)
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "running" and len(data["photos"]) == 1     # the last good write
    report = _validate(folder)
    assert not report.ok and any("never finished" in e["message"] for e in report.errors)
    assert any(w._shots[1].name in x["message"] for x in report.warnings)   # on disk, in no record


def test_a_log_write_that_fails_once_is_recorded_and_fails_the_run(run, qtbot, monkeypatch):
    from pathprogrammer import run_status
    w = run
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    real, calls = run_status.csv_text, []

    def once(photos):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(28, "No space left on device")
        return real(photos)

    monkeypatch.setattr(run_status, "csv_text", once)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: len(w.server.gotos) == 2)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "failed" and "No space left" in data["log_error"]
    assert "Cannot update procedure.json" in data["result"]
    assert not _validate(folder).ok


def test_the_procedure_does_not_start_when_procedure_json_cannot_be_written(run, monkeypatch):
    from pathprogrammer import run_status

    def broken(photos):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(run_status, "csv_text", broken)
    w = run
    w.measure.proc_btn.click()
    assert "Cannot write procedure.json" in w.measure.status.text() and "did not start" in w.measure.status.text()
    assert not w.server.home_only and w._proc is None and not w.photo.lighting._captures


def test_stop_is_aborted_and_an_unfinished_run_is_flagged(run, qtbot):
    w = run
    start(w, steps=3)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    report = _validate(folder)                               # as a crash right now would leave it
    assert not report.ok and report.summary["status"] == "running"
    w.stop()
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "aborted" and data["photos_valid"] == 1
    report = _validate(folder)
    assert report.ok and any("aborted" in x["message"] for x in report.warnings), report.text()


def test_a_save_after_stop_is_a_late_photo_not_a_csv_row(run, qtbot):
    """Review 2026-12-14: a save that finished after STOP appended a 5-column manual row under the
    procedure's 10-column header, while procedure.json listed no photo."""
    w = run
    start(w, steps=3)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    msg(w, "force", g=40.5)
    wait(qtbot, lambda: len(w._shots) == 2)                # the 2nd photo is in flight ...
    w.stop()                                               # ... when STOP is pressed
    late = w._shots[1]
    late.write_bytes(b"II*\x00" + bytes(16))
    w.photo.photoSaved.emit(late, None)                    # the camera finishes it anyway
    data = json.loads((folder / "procedure.json").read_text())
    assert data["status"] == "aborted" and [p["file"] for p in data["photos"]] == [w._shots[0].name]
    (rec,) = data["late_photos"]
    assert rec["file"] == late.name and rec["late"] is True and rec["valid"] is True
    assert rec["phase"] == "press" and rec["point"] == 1
    lines = (folder / "measurements.csv").read_text().splitlines()
    assert len(lines) == 2 and late.name not in "\n".join(lines)             # header + the 1st photo only
    report = _validate(folder)
    assert report.ok and any("after the run ended" in x["message"] for x in report.warnings), report.text()
    assert not any("in no record" in x["message"] for x in report.warnings)


# ---------------- slide after the deepest touch ----------------

def do_slides(w, qtbot, first_photo, before=0):
    """The four slides of one part: out (photo) and back each time."""
    for k, name in enumerate(("+X", "-X", "+Y", "-Y")):
        wait(qtbot, lambda: len(w.server.slides) == before + 2 * k + 1)
        assert w.server.slides[-1][3] == f"slide {name}"
        msg(w, "goto_done", label=f"slide {name}", ok=True, message="Slid.")
        path = save_photo(w, qtbot, first_photo + k)
        assert f"_slide{name}1.50mm_" in path.name
        wait(qtbot, lambda: len(w.server.slides) == before + 2 * k + 2)
        assert w.server.slides[-1][3] == f"slide back from {name}"
        msg(w, "goto_done", label=f"slide back from {name}", ok=True, message="Slid.")


def test_slide_after_the_deepest_touch_four_photos_and_back_to_the_middle(run, qtbot):
    w = run
    w.printer.slide_after.setChecked(True)
    w.printer.slide_mm.setValue(1.5)
    s = w.server
    s.slides = []
    s.slide = lambda dx, dy, feed, label: s.slides.append((round(dx, 3), round(dy, 3), feed, label)) or True
    start(w, steps=1)
    assert not w.printer.slide_after.isEnabled()               # locked during the run
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    do_steps(w, qtbot, 1, first_photo=1)
    do_slides(w, qtbot, first_photo=3)
    assert [x[:2] for x in s.slides] == [(1.5, 0), (-1.5, 0), (-1.5, 0), (1.5, 0),
                                         (0, 1.5), (0, -1.5), (0, -1.5), (0, 1.5)]
    assert all(x[2] == pytest.approx(60.0) for x in s.slides)            # 1 mm/s
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2, z0=92.7, force=6.0)
    save_photo(w, qtbot, 7)
    do_steps(w, qtbot, 1, first_photo=7, z0=92.7, steps_before=1)
    do_slides(w, qtbot, first_photo=9, before=8)
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    assert w.printer.slide_after.isEnabled()
    data = json.loads((folder / "procedure.json").read_text())
    assert data["slide_after_deepest_mm"] == 1.5 and data["status"] == "complete"
    assert [r["slides"] for r in data["points"]] == [["+X", "-X", "+Y", "-Y"]] * 2
    assert [r["photos"] for r in data["points"]] == [6, 6]
    slid = [p for p in data["photos"] if p.get("slide")]
    assert [p["slide"] for p in slid] == ["+X", "-X", "+Y", "-Y"] * 2
    plain = data["photos"][1]                                    # the deepest press, in the middle
    assert slid[0]["head_x"] == pytest.approx(plain["head_x"] + 1.5)
    assert slid[2]["head_y"] == pytest.approx(plain["head_y"] + 1.5)
    assert all(p["z_travel_mm"] == pytest.approx(0.1) for p in slid[:4])
    assert all(p["acquisition"]["z"]["commanded"] is None for p in slid)      # a slide is no Z step
    csv = (folder / "measurements.csv").read_text().splitlines()
    header, row = csv[0].split(";"), csv[3].split(";")
    assert row[header.index("slide")] == "+X" and row[header.index("phase")] == "slide"
    report = _validate(folder)
    assert not report.errors, report.errors
    manifest = json.loads((folder / "run_manifest.json").read_text())
    assert manifest["procedure"]["slide_after_deepest_mm"] == 1.5


def test_a_failed_slide_stops_the_run(run, qtbot):
    w = run
    w.printer.slide_after.setChecked(True)
    s = w.server
    s.slides = []
    s.slide = lambda dx, dy, feed, label: s.slides.append(label) or True
    start(w, steps=1)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    save_photo(w, qtbot, 1)
    do_steps(w, qtbot, 1, first_photo=1)
    wait(qtbot, lambda: s.slides == ["slide +X"])
    msg(w, "goto_done", label="slide +X", ok=False, message="Slide refused: outside the travel limits.")
    wait(qtbot, lambda: w._proc is None)
    assert "Slide failed" in w.measure.status.text()


def test_a_procedure_without_a_load_cell_calibration_does_not_start(run, qtbot, monkeypatch, tmp_path):
    """Review 2026-12-14: with calibration.json missing, raw values were saved as grams."""
    from pathprogrammer import run_manifest
    w = run
    monkeypatch.setattr(run_manifest, "LOAD_CELL_FILE", tmp_path / "none.json")
    w.measure.proc_btn.click()
    assert w._proc is None and not w.server.home_only
    assert "Load cell not calibrated" in w.measure.status.text()
    assert "Load cell not calibrated" in w._seq_problem(printing=False)


def test_a_calibrator_with_another_scale_is_refused(run, qtbot):
    import strain_gauge
    w = run
    scale, _ = strain_gauge.read_scale()
    msg(w, "force", g=1.0, scale=scale * 2)
    w.measure.proc_btn.click()
    assert w._proc is None and "close the calibrator" in w.measure.status.text()


def test_the_creep_timeout_follows_the_planned_travel():
    """Review 2026-12-14: 10 mm at 0.02 mm/s takes 500 s, the fixed timeout was 240 s."""
    from pathprogrammer.ui.main_window import MainWindow
    assert MainWindow.creep_answer_ms(1.5, 4.5, 2.0, 0.1) == MainWindow.CREEP_ANSWER_MS       # short: the minimum
    assert MainWindow.creep_answer_ms(0.0, 10.0, 2.0, 0.02) > 500_000


def test_a_creep_timeout_sends_a_stop_and_says_it_is_not_confirmed(run, qtbot):
    w = run
    start(w, steps=1)
    wait(qtbot, lambda: len(w.server.gotos) == 1)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: len(w.server.creeps) == 1)
    halts = w.server.halts
    w._measure_timed_out(w._timeout_token)
    assert w.server.halts == halts + 1
    wait(qtbot, lambda: w._proc is None)
    assert "NOT confirmed" in w.measure.status.text()


def test_a_contact_over_the_max_force_takes_no_steps(run, qtbot):
    """Review 2026-12-14: with 20 g max, a 30 g first contact had at_max_force false and the UI asked
    for another step."""
    w = run
    start(w, steps=3, max_g=20.0)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1, force=30.0)
    folder = save_photo(w, qtbot, 1).parent
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2, force=5.0)
    assert w.server.steps == []                                 # no step on point 1
    data = json.loads((folder / "procedure.json").read_text())
    photo, point = data["photos"][0], data["points"][0]
    assert photo["phase"] == "contact" and photo["at_max_force"] and photo["over_max_force"]
    assert point["result"] == "max force 20 g reached at contact" and "30.0 g" in point["decision"]


def test_reference_photos_unloaded_before_and_recovery_after_each_part(run, qtbot):
    """Review 2026-12-14: Measure started at first contact, which can already carry force. With
    reference photos on, each part gets an unloaded photo while hovering and a recovery photo once
    the sensor has lifted off again."""
    w = run
    w.measure.reference_photos.setChecked(True)
    start(w, steps=1)
    wait(qtbot, lambda: len(w.server.gotos) == 1)
    msg(w, "force", g=0.4)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    unloaded = save_photo(w, qtbot, 1)                         # before the creep
    assert len(w.server.creeps) == 0 or "_unloaded_" in unloaded.name
    wait(qtbot, lambda: len(w.server.creeps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="touch", z=93.2, force_g=8.0)
    msg(w, "force", g=8.3)
    save_photo(w, qtbot, 2)
    do_steps(w, qtbot, 1, first_photo=2)
    wait(qtbot, lambda: len(w.server.gotos) == 2)              # lifts off point 1 ...
    assert w.server.gotos[-1][0] == "point 1"
    msg(w, "force", g=0.2)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    recovery = save_photo(w, qtbot, 4)                         # ... for the recovery photo
    wait(qtbot, lambda: len(w.server.gotos) == 3)              # then on to point 2
    assert w.server.gotos[-1][0] == "point 2"
    w.stop()
    folder = unloaded.parent
    data = json.loads((folder / "procedure.json").read_text())
    phases = [(p["phase"], p["point"]) for p in data["photos"]]
    assert phases == [("unloaded", 1), ("contact", 1), ("press", 1), ("recovery", 1)]
    assert "_unloaded_" in unloaded.name and "_recovery_" in recovery.name
    ref = data["photos"][0]
    assert ref["reference"] is True and ref["indentation_mm"] is None and ref["force_g"] == pytest.approx(0.4)
    assert "acquisition" in ref and data["reference_photos"] is True
    assert data["points"][0]["photos"] == 4 and data["points"][0]["result"] == "all 1 steps done"
    assert not _validate(folder).errors


def test_procedure_export_keeps_failed_and_late_photos(run, qtbot, tmp_path):
    from pathprogrammer import export_run
    w = run
    w.measure.sensor_id.setText("A")
    w.measure.sensor_polymer.setText("Ecoflex 00-30\nbatch 7")
    start(w, steps=3)
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    folder = save_photo(w, qtbot, 1).parent
    wait(qtbot, lambda: len(w.server.steps) == 1)
    msg(w, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=40.0)
    msg(w, "force", g=40.5)
    wait(qtbot, lambda: len(w._shots) == 2)
    w.stop()
    w._shots[1].write_bytes(b"II*\x00" + bytes(16))
    w.photo.photoSaved.emit(w._shots[1], None)
    rows = export_run.rows_for(folder)
    assert [(r["phase"], r["outcome"]) for r in rows] == [("contact", "saved"), ("press", "late")]
    assert rows[0]["sensor_id"] == "A" and rows[0]["sensor_polymer"] == "Ecoflex 00-30\nbatch 7"
    assert rows[0]["origin"] == "printer" and rows[0]["status"] == "aborted"
