# Repository structure: findings and restructuring plan

| | |
|---|---|
| **Based on commit** | `c67008ba7df0dc28b74ac97ea8e3482e4af19494` on `development-bep-groep` (2026-12-03 10:47 +0100, "Tolerant automatic calibration, one Calibrate button, rounded cone tips") |
| **Other branch** | `main` at `29fc04a91a0458aab3b5ed865ccdc5dd6ff81c63` (one commit not in `development-bep-groep`; left untouched) |
| **Report date** | 2026-12-03 |
| **Method** | Read-only analysis: nothing was moved, edited or deleted |

If `development-bep-groep` has moved past this commit, check the line numbers below again before acting on them.

---

## 1. Branch cleanup (done)

The analysis first needed the full git history (`git fetch --unshallow`): a shallow clone made merged branches look unmerged.

These 15 branches had every commit already in `development-bep-groep` and were deleted. The tip of each one is listed so it can be restored with `git push origin <sha>:refs/heads/<name>`:

```
codex/led-ring-bench                    e8fcf5d9ed14988f80161e4cef049c1b372008f7
codex/led-ring-rgb                      472aa04f90e2a9fb51595354c4353b1f21b456f9
docs/tactile-mnist-input-help           c5276070f5be0cee321d2bf707754a312b87c45f
feat/focusfield-mtf                     ae0388064c1b25c941a710e1bdb8dd8ee287cdc6
feat/focusfield-native-12bit            8f1bb10cd1de16955917b15e121e732b006c52a8
feat/focusfield-print-targets           4e2a649347ea47baccdcd47fab8de802dddd3e01
feat/kalibratie                         086dc5f8f7a39e26a480f8c361eebc72a5c566b4
feat/macos-support                      6c7a80746bf6a7503583a3ffb24ec2dac70c9393
feat/optical-repeatability              f661af918a496450da983ab845ae59b10b617166
feat/post-print-bed-hold                1e194b456657add1f9209392b8b79204211aacd8
feat/tactile-mnist-benchmark            f35a821f1269875ae5f91c0ef2bbbc00d5ddc861
fix/macos-print-calibration-layout      97b66ac41568c9c740774270ba510a4219c5e74a
fix/macos-simulated-execute-ci          04282e2f13c048bf91bf6fe3159a50659c465a70
fix/tactile-mnist-input-help-and-setup  47ddaab3fb95af6a2870154d0647120625458d41
slicer-implementeren                    d8308fa65b4f854440e4ed40ce918f83e5c4d972
```

**Still open: `main`.** It has one commit not in `development-bep-groep`: `29fc04a` (13 Nov, "Removed messaging over local network, replaced with USB serial. New firmware is also necessary."). It reads the load-cell metrics over the USB serial link instead of UDP, which needs the modified firmware. `development-bep-groep` still uses UDP, so this is real unmerged work. It changes `gantry_controls.py`, `strain_gauge.py`, `touch.py`, `gauge_drift_reader.py`, `pathprogrammer/hardware.py` and `CLAUDE.md`, and adds `tests/test_serial_reader.py` and `tests/testprogram.json`.

---

## 2. Summary

- **The tracked repo is small and mostly fine:** 208 files, about 3.4 MB; the history pack is about 3 MB.
- **Most of the visible mess is not in git.** `USB drive backup/`, `logs/`, `fototest/`, `*.lnk`, `plates/`, `runs/`, `photos/`, `testset*/`, `products/`, `dock_state.json` and `UI_layout.png` are git-ignored and were never committed. Tidying those happens on each laptop.
- **The real clutter is 23 loose files in the root folder, 18 of them Python.**
- **The risky part is moving the shared library modules**, because three of them find a data file in their own folder. If they move without a fix, they silently fall back to defaults. One of them is a safety risk (§4.1).

---

## 3. Inventory of the root folder

| Entry | What it is | Still used? |
|---|---|---|
| `GUI.py` | Tkinter calibrator app; also runs as a hidden helper started by the path programmer | Yes, core |
| `pathprogrammer/` | Main PySide6 app (`python -m pathprogrammer`) | Yes, core |
| `slicing/` | Parts → print plates (`python -m slicing`) | Yes |
| `focusfield/` | Optics/MTF package (`python -m focusfield`); not listed in CLAUDE.md | Yes |
| `gantry_controls.py` | USB serial link, moves, force guard | Yes, core |
| `touch.py` | Force/depth touch | Yes |
| `strain_gauge.py` | UDP force stream; reads `calibration.json` | Yes |
| `loadcell_cal.py` | Automatic load-cell calibration (used by GUI.py) | Yes |
| `dock.py` | Sensor holder logic; `dock_state.json` | Yes, safety-relevant |
| `device_session.py` | Lock files: one process owns the printer/camera | Yes |
| `machine_settings.py` + `.toml` | Settings loader + the user-edited settings file | Yes, core |
| `prusalink.py` | PrusaLink HTTP client | Yes |
| `notify.py` | ntfy phone push; only used by `pathprogrammer/ui/notify_dialog.py` | Yes |
| `ids_camera.py`, `macos_camera.py` | Camera wrappers (Windows IDS peak / macOS) | Yes |
| `calibration.json` | Load-cell scale | Yes |
| `imaging.py` | Old snap/save helper; its only import is commented out (`GUI.py:15`), otherwise only a test uses it | Practically unused |
| `printer_command_test.py` | Hand-run serial diagnostic | Occasionally (tested) |
| `gauge_drift_reader.py` | Hand-run drift logger | Occasionally (tested) |
| `camera speedtester.py` | Benchmark; hard-coded `C:\Users\Cubefish\Desktop\fototest` (line 35), space in the name | Rarely |
| `generate_focus_chart.py` | 5-line wrapper; `python -m focusfield chart` does the same | Redundant |
| `3Dviewertest.py` | 6-line pyvista experiment; pyvista not in requirements; nothing refers to it | Dead |
| `testprogram.json` | Example saved touch program; nothing refers to it | Example |
| `MMConfig_demo.cfg` | Micro-Manager config; only mentioned in CLAUDE.md | Unrelated to code |
| `prusa_direct_drive_development_todo.md` | Planning document | Docs |
| `README.md`, `How to start.md`, `CLAUDE.md` | Docs; CLAUDE.md is partly stale (omits focusfield/, firmware/, experiments/, notify, device_session, macos_camera) | Yes |
| `docs/`, `tools/`, `printer_network/`, `firmware/`, `experiments/`, `assets/`, `tests/` | Already well organised | Yes |
| `requirements*.txt`, `pytest.ini`, `.gitignore`, `.github/` | Config / CI | Yes |

Smaller notes:
- `.gitignore` starts with a UTF-8 BOM; harmless but worth removing.
- `*.3mf` is ignored, so `model.3mf` is never in the repo and `tests/test_ui.py` / `tests/test_model_io.py` always skip, in CI too.

---

## 4. What breaks when files move

The code relies on the **repo root being on `sys.path`** (`pytest.ini` `pythonpath = .`, `python -m pathprogrammer` from the root, the shortcut's working folder, GUI.py being run by path). Root modules are imported as top-level names (`import gantry_controls`): about 140 import lines in about 68 files, many inside functions.

### 4.1 Files found next to the module

| Where | What happens if the module moves without a fix |
|---|---|
| `dock.py:20` `DEFAULT_STATE = Path(__file__).with_name("dock_state.json")` | **Safety.** The file isn't found, so `sensor_on_head()` returns False and **homing is allowed with the sensor on the head**, driving it into the printer front. Silent. The tests don't catch it: `tests/conftest.py` always sets `PRINTERPROJECT_DOCK_STATE`. |
| `strain_gauge.py:8` `CALIB_FILE = Path(__file__).resolve().parent / "calibration.json"` | Falls back to `SCALE = 1.0` with only a print: forces about 10 % off, so guard and contact thresholds are wrong. |
| `machine_settings.py:17` `DEFAULT_PATH` (+ env `PRINTERPROJECT_SETTINGS`) | Fails loudly with `SettingsError`. Not dangerous. |
| `GUI.py:894, 908` logs folder next to GUI.py | Logs move along with GUI.py. |
| `gauge_drift_reader.py:15, 20, 64, 68` `drift_log.json` next to the script | Log moves along with the script. |
| `pathprogrammer/config.py:7-9`, `slicing/config.py:12`, `focusfield/config.py:13-15`, `tools/*.py` | Use `parent.parent` = root: fine as long as these folders stay where they are. |

### 4.2 Things started by path or by name

- **Calibrator launch:** `pathprogrammer/config.py:8` `GUI_SCRIPT = PROJECT_DIR/"GUI.py"` → `pathprogrammer/ipc.py:186-187` runs `[python, GUI.py, "--link", port, "--hidden"]` with `cwd` = GUI.py's folder.
- **Windows shortcut:** `tools/make_shortcut.py:27-31` runs `pythonw -m pathprogrammer` from the root. Existing shortcuts store this, so `pathprogrammer/` must stay in the root.
- **Tests that start subprocesses with import strings:** `test_device_session.py:14`, `test_machine_settings.py:88-91`, `test_printer_diagnostics.py:24-41`, `test_macos_startup.py:15-31, 52-60, 95-99`.
- **Tests that run files by path (`runpy.run_path`):** `test_macos_camera.py:14, 25, 60, 265, 333, 355`; `test_focusfield_camera.py:81, 116`; `test_led_ring_bench.py:11-12`.
- **Tests that replace modules by name in `sys.modules`:** `test_focusfield_controller.py:259`, `test_focusfield_setup.py:329` (`"gantry_controls"`), `test_focusfield_reports.py:89-90` (`"gantry_controls"`, `"ids_camera"`).
- **Tests that patch module attributes** (`monkeypatch.setattr(gc, "_send", ...)`): test_busy, test_guard_drop, test_serial_link, test_touch, test_printer_diagnostics, test_dock, test_prusalink and others. Safe only if every import refers to the same module object.
- **CI** (`.github/workflows/macos.yml`) only installs the requirements and runs `python -m pytest -q` from the root.

### 4.3 Who imports each module

| Module | Imported by (outside tests) |
|---|---|
| `machine_settings` | `gantry_controls.py:14`, `GUI.py:20`, `slicing/config.py:10`, `slicing/pipeline.py:6`, `pathprogrammer/config.py:5`, 10 files in `pathprogrammer/ui/`, `focusfield/__main__.py`, `calibration.py`, `config.py`, `reports.py` |
| `device_session` | `gantry_controls.py:15`, `ids_camera.py:59`, `macos_camera.py:57`, `pathprogrammer/ui/printer_box.py:410` |
| `gantry_controls` | `GUI.py:16`, `touch.py:26` (private names), `loadcell_cal.py`, `gauge_drift_reader.py`, `printer_command_test.py`, `focusfield/hardware.py` (7 lazy imports), `pathprogrammer/hardware.py`, `optical_repeatability.py`, `repeatability.py`, `ui/focusfield_panel.py`, `ui/printer_box.py` |
| `touch` | `GUI.py:472, 525`, `loadcell_cal.py:281, 289`, `pathprogrammer/hardware.py:72, 162` |
| `strain_gauge` | `GUI.py:21, 884, 908`, `loadcell_cal.py:294`, `gauge_drift_reader.py:9`, `pathprogrammer/hardware.py:35` |
| `dock` | `GUI.py:19`, `gantry_controls.py:429`, `pathprogrammer/ui/main_window.py:22`, `ui/printer_box.py:423` |
| `loadcell_cal` | `GUI.py:831, 883` |
| `prusalink` | `pathprogrammer/ui/printer_box.py:13`, `pathprogrammer/optical_repeatability.py:21`, `focusfield/controller.py:75` |
| `notify` | `pathprogrammer/ui/notify_dialog.py:7` |
| `ids_camera` | `imaging.py:12`, `camera speedtester.py:30`, `focusfield/acquisition.py:147`, `pathprogrammer/camera_feed.py:52`, `pathprogrammer/hardware.py:39` |
| `macos_camera` | `ids_camera.py:731` |

Docs that name these files: `README.md` (§11 around lines 588-591, 94, 440, 498), `How to start.md:210` (`PORT_OVERRIDE` in `gantry_controls.py`), `docs/macos-setup.md`, `docs/focusfield.md`, `docs/focusfield-review.md`, `docs/calibration-plan.md`, `docs/automatic-calibration-math.md`, `CLAUDE.md`.

Layering notes: `slicing/plate.py:8` imports `pathprogrammer.model_io`; `machine_settings.py:219`, `ids_camera.py` and `macos_camera.py` lazily import `focusfield`; GUI.py imports `pathprogrammer.calibration` / `pathprogrammer.ipc`.

---

## 5. Recommended layout

```
prusa-direct-drive/
├── README.md, How to start.md, CLAUDE.md
├── requirements.txt, requirements-macos.txt, pytest.ini, .gitignore, .github/
├── machine_settings.toml        # stays: the one file users edit
├── calibration.json             # stays
├── GUI.py                       # stays (calibrator entry point)
├── printerproject/              # NEW: shared hardware/control library
│   ├── __init__.py
│   ├── paths.py                 # PROJECT_DIR, SETTINGS_FILE, CALIBRATION_FILE, DOCK_STATE_FILE, LOGS_DIR
│   ├── machine_settings.py, device_session.py
│   ├── gantry_controls.py, touch.py, strain_gauge.py, loadcell_cal.py, dock.py
│   ├── prusalink.py, notify.py
│   └── ids_camera.py, macos_camera.py
├── pathprogrammer/, focusfield/, slicing/      # unchanged
├── tools/                       # + printer_command_test.py, gauge_drift_reader.py, camera_speedtest.py
├── firmware/, printer_network/, experiments/, assets/   # unchanged
├── docs/                        # + development-todo.md, micro-manager/MMConfig_demo.cfg
├── examples/testprogram.json
└── tests/
```

The root goes from 23 loose files to 9 (one of them Python).

## 6. Recommended decisions

1. **Package name: `printerproject`.** It matches the `PRINTERPROJECT_*` environment variables and the CLAUDE.md title. Avoid `hardware` (already used by `pathprogrammer/hardware.py` and `focusfield/hardware.py`).
2. **`GUI.py`: keep it in the root as it is for now.** It's the calibrator the path programmer starts and the README says `python GUI.py`. It can become a three-line launcher later.
3. **Unused files:** delete `3Dviewertest.py`, `generate_focus_chart.py` (use `python -m focusfield chart`) and `imaging.py` (git keeps them in the history); move `MMConfig_demo.cfg` to `docs/micro-manager/` and `testprogram.json` to `examples/`.
4. **Settings files: keep `machine_settings.toml` and `calibration.json` in the root.** People edit them by hand and the guides mention the toml about 25 times. `paths.py` makes the location explicit in code.
5. **Timing: soon.** Only `development-bep-groep` and `main` remain, so no feature branch will conflict. Two cautions:
   - `main`'s extra commit changes `gantry_controls.py` and `strain_gauge.py`; merging it gets harder after the move. Decide about `main` first, or accept merging it by hand later.
   - Tell the team before the library stage, so local uncommitted work on those modules is pushed first.

Use absolute imports with the same alias (`import printerproject.gantry_controls as gc`) so call sites don't change. No `pip install -e .`: keep the "run from the repo root" model.

## 7. Migration plan

Each stage is one commit (or PR). After each stage: `python -m pytest` passes, `python -m pathprogrammer` starts, `python GUI.py` starts, and the Calibrate button starts the hidden calibrator. Use `git mv` so `git log --follow` keeps each file's history, and keep content changes in a moved file small (or commit the pure `git mv` first) so git recognises the rename.

- **Stage 0 – preparation.** Decide about `main`. Tag `pre-restructure`.
- **Stage 1 – housekeeping (no code references).** Move the todo file to `docs/development-todo.md`, `MMConfig_demo.cfg` to `docs/micro-manager/`, `testprogram.json` to `examples/`. Delete `3Dviewertest.py` and `generate_focus_chart.py` (update README:440, `docs/focusfield.md:71`, `focusfield/generate_chart.py:5`). Update CLAUDE.md. Remove the `.gitignore` BOM.
- **Stage 2 – diagnostics into `tools/`.** `git mv printer_command_test.py gauge_drift_reader.py tools/`; `git mv "camera speedtester.py" tools/camera_speedtest.py`. Add the `sys.path` bootstrap used in `tools/led_ring_test.py:7-8`. Write `drift_log.json` to `logs/` instead of next to the script; remove the hard-coded Cubefish path. Delete `imaging.py` (or move it). Update `tests/test_printer_diagnostics.py`, `tests/test_macos_camera.py:333, 355`, `docs/macos-setup.md`, `docs/focusfield.md:514`, CLAUDE.md.
- **Stage 3 – create `printerproject/` with `paths.py`; move `machine_settings` and `device_session`.** Point `machine_settings.DEFAULT_PATH` at `paths.PROJECT_DIR`. Update every importer (§4.3), including imports inside functions and the subprocess strings in `test_machine_settings.py:90` and `test_device_session.py:14`. **Add tests** that the settings, calibration and dock-state paths are the root paths.
- **Stage 4 – move `gantry_controls`, `touch`, `strain_gauge`, `loadcell_cal`, `dock` together** (they import each other). Point `dock.DEFAULT_STATE` and `strain_gauge.CALIB_FILE` at `paths.PROJECT_DIR` (**safety**). Update the `sys.modules` keys in the three focusfield tests, the 7 lazy imports in `focusfield/hardware.py`, and the strings in `test_macos_startup.py`. **Check on the printer:** with the sensor on the head, homing must still be refused; a known weight must read correctly.
- **Stage 5 – move `prusalink`, `notify`, `ids_camera`, `macos_camera`.** Update the runpy tests (prefer `runpy.run_module("printerproject.ids_camera")`), `test_focusfield_reports.py:90`, `docs/macos-setup.md:83`.
- **Stage 6 (optional, later) – GUI.py** into `printerproject/calibrator.py` with a 3-line root launcher; point its logs at `paths.LOGS_DIR`.
- **Stage 7 – documentation sweep.** README §11, `How to start.md:210`, `docs/*`, refreshed CLAUDE.md. Final check that no old-style imports remain:
  `git grep -nE "^\s*(from|import)\s+(gantry_controls|touch|strain_gauge|dock|prusalink|machine_settings|ids_camera|macos_camera|imaging|notify|loadcell_cal|device_session)\b"`

**Temporary compatibility files** (only if someone still has code importing the old names): a root `gantry_controls.py` containing
```python
import importlib, sys
sys.modules[__name__] = importlib.import_module("printerproject.gantry_controls")
```
Not `from printerproject.gantry_controls import *`: that makes a copy, so settings and monkeypatches would change the copy and the force-guard state would be split. Remove these after a week or two.

After pulling each stage, everyone must restart the apps completely.
