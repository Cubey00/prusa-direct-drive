"""Follow-up #5: the settings a measuring run uses are the ones its metadata says.

During any 'Do whole measuring procedure' run (normal and Tactile MNIST benchmark) the camera
exposure/gain/format, the calibration (buttons, window, positions sent by the calibrator), the sensor
offset, the plate and the approach settings cannot change; every point uses the snapshot taken at the
start, which run_manifest.json and procedure.json record. Everything unlocks at every end of the run."""
import json
import shutil

import pytest

import machine_settings
from pathprogrammer import measure
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_measure import benchmark_plate, calibrate  # noqa: F401 (fixture)
from tests.test_procedure import (_open_benchmark, do_steps, reach_and_touch, run, save_photo, start,  # noqa: F401
                                  wait)

LOCKED = "A measuring run is under way"


def _record_camera(w):
    applied = []
    w.photo.feed.set_settings = lambda exposure_us=None, gain=None: applied.append((exposure_us, gain))
    return applied


def _record_creep_speeds(w):
    s = w.server
    s.speeds = []
    creep = s.creep

    def recording(fast, mx, *speeds, **kw):
        s.speeds.append(tuple(round(v, 3) for v in speeds))
        return creep(fast, mx, *speeds, **kw)
    s.creep = recording


def _other_plate(plate, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    for suffix in (".3mf", ".json"):
        shutil.copyfile(plate.with_suffix(suffix), other / plate.with_suffix(suffix).name)
    return other / plate.name


def _locked(w):
    """The run-relevant controls the user could touch, and whether each is enabled now."""
    m, left = w.measure, w.left
    widgets = {"exposure": w.photo.exposure, "gain": w.photo.gain, "raw": w.photo.raw_photos,
               "plate list": w.plates.plate_list, "import test set": w.plates.testset_btn,
               "calibrate": left.auto_btn, "calibrate two": left.auto_two_btn, "manual calibration": left.calib_btn,
               "adjust offset": left.offset_btn, "open model": left.open_btn,
               "hover": m.hover_mm, "fast speed": m.fast_speed, "slow zone": m.slow_zone,
               "slow speed": m.slow_speed, "settle": m.settle_ms, "max force": m.max_force,
               "steps": m.n_steps, "step mm": m.step_mm, "material": m.material_id}
    return {name: wd.isEnabled() for name, wd in widgets.items()}


def _try_every_change(w, other, applied):
    """Everything a user (or the calibrator window) could do to change the running run's settings."""
    before = {"exposure": w.photo.exposure.value(), "gain": w.photo.gain.value(), "plate": w.model_path,
              "cal": w.left.cal_points().to_dict(), "toml": machine_settings.load().path.read_text()}
    n_applied = len(applied)
    w.photo.exposure.setValue(before["exposure"] * 2)
    w.photo.gain.setValue(before["gain"] + 3)
    assert (w.photo.exposure.value(), w.photo.gain.value()) == (before["exposure"], before["gain"])
    assert len(applied) == n_applied                     # nothing reached the camera
    w.start_calibration()
    assert LOCKED in w.measure.status.text() and "the calibration" in w.measure.status.text()
    assert w.wizard is None or not w.wizard.isVisible()
    w.edit_sensor_offset()                               # refused before any dialog opens
    assert "the sensor offset" in w.measure.status.text()
    assert machine_settings.load().path.read_text() == before["toml"]
    assert w.open_model(other) is False and w.model_path == before["plate"]
    assert "the plate" in w.measure.status.text()
    assert w.plates.import_testset() is False
    msg(w, "position", point="F1", x=1.0, y=2.0, z=3.0)  # "Send position as F1" in the calibrator window
    assert "F1 position from the calibrator NOT used" in w.measure.status.text()
    assert w.left.cal_points().to_dict() == before["cal"]
    gotos = len(w.server.gotos)
    w.start_auto_calibration()
    assert len(w.server.gotos) == gotos and not w.autocal.active
    for spin, value in ((w.measure.hover_mm, 9.0), (w.measure.slow_zone, 0.5), (w.measure.fast_speed, 4.0),
                        (w.measure.slow_speed, 0.3), (w.measure.settle_ms, 250)):
        spin.setValue(value)                             # programmatically: the run ignores them


def test_a_normal_run_locks_its_settings_and_uses_its_snapshot(run, plate, tmp_path, qtbot):
    w = run
    applied = _record_camera(w)
    _record_creep_speeds(w)
    other = _other_plate(plate, tmp_path)
    exposure, gain = w.photo.exposure.value(), w.photo.gain.value()
    settings = machine_settings.load()
    manifest = json.loads(plate.with_suffix(".json").read_text())
    expected = [measure.hover_target(manifest, settings, w.left.cal_points(), part_index=i) for i in (0, 1)]
    assert all(_locked(w).values())
    start(w, steps=1)
    assert not any(_locked(w).values()), _locked(w)
    assert "procedure" in w.photo.lighting._captures      # the LED ring has its own capture lock
    _try_every_change(w, other, applied)
    # the TOML changes on disk (e.g. another app): the run still uses its snapshot
    machine_settings.save_values("sensor", {"offset_z": settings.sensor.offset[2] - 5.0})
    w.left.set_machine_point("F1", 0.0, 0.0)             # bypassing the lock: not used by the run either
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)   # creep (1.5, 8.0) = hover 3, slow zone 1.5
    folder = save_photo(w, qtbot, 1).parent
    do_steps(w, qtbot, 1, first_photo=1)
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2)
    save_photo(w, qtbot, 3)
    do_steps(w, qtbot, 1, first_photo=3, steps_before=1)
    for (label, x, y, z), final, t in zip(w.server.gotos, w.server.finals, expected):
        assert (x, y, z, final) == pytest.approx((t.x, t.y, t.travel_z, t.z), abs=1e-3)
    assert w.server.speeds == [(2.0, 0.1), (2.0, 0.1)]   # the Measure defaults at the start
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)
    assert all(_locked(w).values()), _locked(w)
    # what was used is what is recorded
    man = json.loads((folder / "run_manifest.json").read_text())
    proc = json.loads((folder / "procedure.json").read_text())
    assert man["acquisition"]["camera"]["exposure_ms"] == exposure and man["acquisition"]["camera"]["gain"] == gain
    assert man["acquisition"]["photo_settle_ms"] == proc["photo_settle_ms"] == 0
    approach = {"hover_mm": 3.0, "fast_speed_mm_s": 2.0, "slow_zone_mm": 1.5, "slow_speed_mm_s": 0.1}
    assert {k: man["procedure"][k] for k in approach} == approach
    assert proc["approach"] == {**approach, "photo_settle_ms": 0}
    assert man["procedure"]["settings_locked_during_run"] is True
    heads = man["procedure"]["cone_head_positions"]
    assert heads["F1"] == pytest.approx(list(settings.calibration.cone_position("F1")[:2]))
    assert man["calibration"]["machine_settings"]["sections"]["sensor"]["offset_z"] == settings.sensor.offset[2]
    assert proc["plate"] == str(plate) and man["plate"]["manifest_copy"] == plate.with_suffix(".json").name
    # unlocked: changes apply again
    w.photo.exposure.setValue(exposure * 2)
    assert applied[-1][0] == pytest.approx(exposure * 2000)
    assert w.open_model(other) and w.model_path == other


def _end(w, qtbot, how, monkeypatch):
    if how == "stop":
        w.stop()
    elif how == "error":
        wait(qtbot, lambda: len(w.server.gotos) == 1)    # on its way to point 1
        msg(w, "status", ok=False, message="The printer reports an error.")
    elif how == "log failure":                           # S08: procedure.json cannot be updated
        def broken(p, result):
            p["log_error"] = "disk full"
            return False
        monkeypatch.setattr(w, "_write_procedure_log", broken)
        reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
        save_photo(w, qtbot, 1)
        wait(qtbot, lambda: len(w.server.gotos) == 2)    # lifted clear before it ends
        msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: w._proc is None)


@pytest.mark.parametrize("how", ["stop", "error", "log failure"])
def test_every_end_of_a_run_unlocks(run, qtbot, how, monkeypatch):
    w = run
    start(w, steps=2)
    assert not any(_locked(w).values())
    _end(w, qtbot, how, monkeypatch)
    assert all(_locked(w).values()), _locked(w)
    assert not w.photo.lock_label.isVisible() and "procedure" not in w.photo.lighting._captures
    assert w.run_lock_reason() is None


def test_a_run_that_does_not_start_leaves_nothing_locked(run):
    w = run
    blocker = w.photo.folder()
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("a file where the photo folder should be")
    w.measure.proc_btn.click()
    assert w._proc is None and all(_locked(w).values())


def test_an_open_calibration_window_cannot_move_or_change_the_run(run, qtbot):
    w = run
    w.start_calibration()
    wiz = w.wizard
    assert wiz.isVisible() and wiz.state == "goto"
    before = w.left.cal_points().to_dict()
    start(w, steps=1)
    assert not wiz.go_btn.isEnabled() and not wiz.restart_btn.isEnabled()
    assert LOCKED in wiz.link_label.text()
    gotos, requests = len(w.server.gotos), len(w.server.requests)
    wiz.go()
    wiz.state = "jog"                                    # even mid-jog, nothing reaches the printer
    wiz.jog(1, 0, 0)
    wiz.send_position()
    wiz.restart()
    wiz.go_to_point1()
    assert len(w.server.gotos) == gotos and len(w.server.requests) == requests and not w.server.jogs
    assert w.left.cal_points().to_dict() == before
    wiz.state = "goto"
    w.stop()
    assert w._proc is None and wiz.go_btn.isEnabled() and LOCKED not in wiz.link_label.text()


def test_a_run_does_not_start_while_the_calibration_window_is_mid_calibration(run):
    w = run
    w.start_calibration()
    w.wizard.state = "jog"
    w.measure.proc_btn.click()
    assert w._proc is None and "Finish or close the calibration window" in w.measure.status.text()


def test_a_benchmark_run_locks_the_same_settings(run, benchmark_plate, plate, tmp_path, qtbot):
    _open_benchmark(run, benchmark_plate())
    w = run
    applied = _record_camera(w)
    _record_creep_speeds(w)
    other = _other_plate(plate, tmp_path)
    start(w, steps=1)
    assert not any(_locked(w).values()), _locked(w)
    _try_every_change(w, other, applied)
    wait(qtbot, lambda: len(w.server.gotos) == 1)
    msg(w, "goto_done", label="point 1", ok=True, message="")
    wait(qtbot, lambda: len(w.server.creeps) == 1)
    assert w.server.speeds == [(2.0, 0.1)]
    folder = next(w.photo.folder().glob("*/run_manifest.json")).parent
    man = json.loads((folder / "run_manifest.json").read_text())
    assert man["procedure"]["hover_mm"] == 3.0 and man["procedure"]["slow_speed_mm_s"] == 0.1
    w.stop()
    assert w._proc is None and w.photo.exposure.isEnabled()      # the run's lock is off at once,
    assert not w.measure.hover_mm.isEnabled()        # a benchmark's Measure settings wait for its halted move
    msg(w, "touch_done", ok=True, status="ok", message="Touched", z=81.6, force_g=8)   # the halted creep ends
    assert all(_locked(w).values()), _locked(w)
    proc = json.loads((folder / "procedure.json").read_text())
    assert proc["tactile_mnist"]["acquisition"]["slow_speed_mm_s"] == 0.1 and proc["approach"]["hover_mm"] == 3.0
