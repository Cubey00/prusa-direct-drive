"""Shared test fixtures and simulated camera defaults."""
from dataclasses import asdict, replace
import json
import os

import pytest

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


@pytest.fixture
def verified_optical_fixture(tmp_path):
    """Synthetic attestation for hardware stubs; no physical calibration is claimed."""
    record = WDReference('SIMULATED', 'SIMULATED', 100, 20, 100.1, 20.1, 0.01,
                         'TEST lens plane', 'TEST patterned surface', 'TEST independent ruler',
                         'TEST', '2026-11-17T00:00:00+00:00', 'SIMULATED').validate()
    path = tmp_path / 'test-wd-reference.json'
    path.write_text(json.dumps(asdict(record)), encoding='utf-8')
    return replace(simulation_fixture(), wd_reference_record=str(path))
