"""Shared test fixtures and simulated camera defaults."""
from dataclasses import asdict, replace
import json
import os

import pytest

import gantry_controls as _REAL_GANTRY      # no hardware at import time
from focusfield.calibration import WDReference
from focusfield.config import simulation_fixture

# The Foto control live feed stays off unless a test explicitly enables it.
os.environ.setdefault("PRINTERPROJECT_NO_CAMERA", "1")
# Tests use a fake Trinkey and must never send commands to a connected ring.
os.environ["PRINTERPROJECT_NO_LED_RING"] = "1"
# Simulated printers must not write into the real serial log (gantry_controls.SERIAL_LOG).
os.environ.setdefault("PRINTERPROJECT_NO_SERIAL_LOG", "1")
# No on-screen windows: on macOS a Cocoa test process with hidden windows gets App Nap, which
# stretches sleeps and timers many times over and makes the timing-based tests fail at random.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _dock_state(tmp_path_factory, monkeypatch):
    """Every test starts with the sensor in its holder, never touching the real dock_state.json.
    Written explicitly: a missing dock state file means "unknown" (fail closed), which refuses homing.
    Tests of the missing/unknown cases delete or overwrite the file."""
    path = tmp_path_factory.mktemp("dock") / "dock_state.json"     # not in tmp_path: some tests check it stays empty
    monkeypatch.setenv("PRINTERPROJECT_DOCK_STATE", str(path))
    path.write_text(json.dumps({"sensor_on_head": False, "state": "in_holder", "how": "test default"}),
                    encoding="utf-8")


@pytest.fixture(autouse=True)
def _collect_qt_garbage_on_the_main_thread(request):
    """After a Qt test, collect its garbage here, on the main thread. Otherwise Python's cyclic GC
    can run later inside a worker thread and free Qt objects there, which crashes the process
    (CI macos-15, 2026-12-08: segfault in the executor thread while it imported matplotlib,
    'Garbage-collecting' at the top of the trace)."""
    yield
    if "qtbot" in request.fixturenames:
        import gc
        gc.collect()


@pytest.fixture(autouse=True)
def _usb_link_not_kept_open():
    """gantry_controls.keep_link_open() is process-wide: never let it leak into the next test."""
    yield
    _REAL_GANTRY._keep_open.clear()     # the real module: some tests swap a fake into sys.modules


@pytest.fixture(autouse=True)
def _no_focusfield_pre_move_pause(monkeypatch):
    """The Focus-Field pause before every move (PRE_MOVE_PAUSE_S) only costs test time;
    tests of the pause itself set it again."""
    monkeypatch.setattr("focusfield.controller.PRE_MOVE_PAUSE_S", 0)


@pytest.fixture(autouse=True)
def _message_boxes_fail_instead_of_blocking(monkeypatch):
    """A QMessageBox a test did not expect fails that test with its text instead of waiting
    forever for a click nobody can give (offscreen): 2026-12-09 a sensor profile warning hung the
    UI tests locally and a CI job sat 10 minutes until its time limit. Tests that expect a box
    patch it again themselves."""
    from PySide6.QtWidgets import QMessageBox

    def unexpected(kind):
        def box(parent, title, text, *args, **kwargs):
            raise AssertionError(f"Unexpected QMessageBox.{kind}({title!r}): {text}")
        return box

    for kind in ("warning", "critical", "information", "question"):
        monkeypatch.setattr(QMessageBox, kind, unexpected(kind))


@pytest.fixture(autouse=True)
def _no_standard_lens(monkeypatch):
    """The Focus-Field panel loads [focusfield] lens_calibration_record in real mode; tests must
    not depend on which lens this laptop's settings name. Tests of it set it again."""
    monkeypatch.setattr("pathprogrammer.ui.focusfield_panel.LOAD_STANDARD_LENS", False)


UNMEASURED_FOCUSFIELD = dict(enabled=False, measured=False, motion_safety_verified=False,
                             camera_pipeline_verified=False, frame_timing_verified=False, firmware_id="")


@pytest.fixture
def unmeasured_settings(tmp_path, monkeypatch):
    """A copy of machine_settings.toml with the Focus-Field fixture disabled and unmeasured, loaded
    through PRINTERPROJECT_SETTINGS: tests of the refusals must not depend on whether this laptop's
    real file has a measured fixture."""
    import shutil
    from machine_settings import DEFAULT_PATH, ENV_VAR, save_values

    path = tmp_path / "unmeasured_machine_settings.toml"
    shutil.copy(DEFAULT_PATH, path)
    save_values("focusfield", UNMEASURED_FOCUSFIELD, path=path)
    monkeypatch.setenv(ENV_VAR, str(path))
    return path


@pytest.fixture
def verified_optical_fixture(tmp_path):
    """Synthetic attestation for hardware stubs; no physical calibration is claimed."""
    record = WDReference('SIMULATED', 'SIMULATED', 100, 20, 100.1, 20.1, 0.01,
                         'TEST lens plane', 'TEST patterned surface', 'TEST independent ruler',
                         'TEST', '2026-11-17T00:00:00+00:00', 'SIMULATED').validate()
    path = tmp_path / 'test-wd-reference.json'
    path.write_text(json.dumps(asdict(record)), encoding='utf-8')
    return replace(simulation_fixture(), wd_reference_record=str(path))
