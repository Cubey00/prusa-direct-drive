# Prusa Direct Drive — project assessment and improvement roadmap

**Project:** BEP Tactile Sensing Robot, TU Delft  
**Assessment date:** 3 December 2026  
**Repository:** [Cubey00/prusa-direct-drive](https://github.com/Cubey00/prusa-direct-drive)  
**Reviewed branch:** `development-bep-groep`  
**Reviewed revision:** [`e5903362e76b4add161e2f1f2090bd8e84db0301`](https://github.com/Cubey00/prusa-direct-drive/commit/e5903362e76b4add161e2f1f2090bd8e84db0301)  
**Project reference:** *Plan van Aanpak — Tactile Sensing Robot*, 13 October 2026.

> **Status update — 3 December 2026 (after the review).** The review below describes revision
> `e590336`. Since then S01, the software part of S02 and S03/S04/S10 (with part of S05) have been
> implemented and merged into `development-bep-groep`, and the README/CLAUDE.md travel description
> (S11, §7.7) was corrected. See **§14 Progress log** for what is done and what is still open per
> item. Status columns, the Phase A checklist and the *Status* notes in §7 are updated; the
> original findings are kept as written so the reasoning stays traceable. None of the new code has
> been validated on the printer yet: all hardware gates (V01–V08) remain open.

## 1. Executive summary

The repository is well aligned with the original project scope and already contains the main components of an automated research platform for photoelastic tactile sensors. It supports importing geometries, generating print plates, slicing, printing, magnetic sensor pickup, automatic calibration, indentation, camera acquisition and structured measurement export. Optical characterisation, positioning repeatability and Tactile MNIST extend its usefulness beyond the original minimum requirements.

The main objective is **not to train a machine-learning model**, but to provide material scientists and machine-learning researchers with a platform from which they can obtain reliable, reproducible, correctly labelled tactile images. Model training and analysis are explicitly outside the BEP scope (Plan van Aanpak, §II-A, p. 3).

The most important remaining work is therefore not adding more experimental features. It is establishing that existing measurements are trustworthy, that their provenance is preserved, and that failures cannot silently produce invalid data or unsafe motion.

**Recommended immediate actions:**

1. Check force telemetry freshness continuously during indentation and verify fail-safe stopping.
2. Save an immutable experiment, sensor and calibration snapshot alongside every acquisition run.
3. Improve the association between image exposure, force and achieved displacement.
4. Quantify actual force, XY and Z uncertainties and remounting repeatability.
5. Deliver a complete portable example dataset, validated independently of the acquisition application.

### Qualitative assessment

| Dimension | Assessment | Rationale |
|---|---|---|
| Alignment with original scope | Very strong | The main print-to-measurement workflow exists in code. |
| Implemented acquisition functionality | Strong | Automated plates, calibration, force/depth operations, imaging and export. |
| Scientific reproducibility | Moderate | Basic provenance exists; complete sensor/configuration/calibration snapshots are missing from the standard procedure manifest. |
| Researcher accessibility | Good | Desktop UI, setup documentation and simulation support; independent handover still needs demonstration. |
| Evidence of physical measurement accuracy | Not established by this review | Code and test definitions do not establish hardware performance. |
| Long-term research potential | Very strong | Raw capture, optical characterisation, programmable contacts and reproducible benchmark protocols. |

These are qualitative engineering judgments, not measured scores or a completion percentage.

## 2. Scope and assessment method

### 2.1 Original requirements

The Plan van Aanpak defines the following core objectives:

- Integrate a modular photoelastic tactile sensor into a Prusa Core One.
- Print objects of known geometry and position, then indent them with the sensor.
- Produce images labelled with object identity, contact location, indentation and force.
- Make printing, exchange, measurement and capture a coordinated procedure.
- Maintain accuracy through repeated operation, sensor exchanges and changes in optical/material components.
- Investigate calibration, load-cell drift, mechanical positioning errors and image sharpness.

References: §I–II-A (p. 3), §II-C–D (p. 4), §IV-A (pp. 6–7), §IV-D–E (p. 7).

The original plan leaves the required force range, data volume and acceptable errors to agreement with the clients (§IV-E, p. 7). This report does not invent final acceptance tolerances.

### 2.2 Research-platform interpretation

| User | What the platform should enable |
|---|---|
| Material scientist | Compare polymers and optical configurations under controlled, documented loading conditions; observe relaxation, repeatability and the relationship between force, displacement and fringe patterns. |
| Machine-learning scientist | Generate labelled images with diverse geometries and contact positions; recover the acquisition conditions; group related observations and construct leakage-resistant training/evaluation splits. |
| Future operator | Install, calibrate, execute and troubleshoot experiments without relying on the original developers. |

The review is based on the uploaded plan and the repository revision above, including source files, documentation and test definitions. The prioritisation below is an engineering recommendation, not an agreed project requirement. No test suite was executed, physical printer operated, independent firmware review performed or actual dataset inspected for this assessment. No repository files were modified.

## 3. Current capabilities and scope alignment

| Requirement | Current capability | Status |
|---|---|---|
| Import object geometries | STL and 3MF import; geometry checks | Implemented |
| Place objects on bed | Raster layout, per-plate manifests, source geometry hashes and fiducials | Implemented |
| Slice and print | PrusaSlicer pipeline and PrusaLink | Implemented |
| Change from printing to sensing | Magnetic automatic pickup; manual removal/return | Implemented in software; physical validation required |
| End-to-end procedure | Print, wait, pick up sensor, calibrate and measure selected plate | Implemented; multi-plate handling still requires operator intervention |
| Geometrical calibration | Manual/automatic fiducial calibration, bed-to-head mapping, camera orientation | Implemented; accuracy requires validation |
| Force calibration and tare | Calibration fit, fresh-sample tare, drift-aware contact detection | Implemented; dynamic accuracy and safety require validation |
| Indentation protocols | Automated incremental displacement; force/depth point programmer | Implemented; not all modes available in the same batch workflow |
| Image acquisition | RGB TIFF and full-resolution 12-bit Bayer raw FITS option in plate procedure | Exceeds original minimum |
| Image labels | CSV and JSON with force, indentation, object and position data | Implemented; exposure association and provenance can improve |
| Optical quality | Focus-Field MTF/SFR, focus sweeps, optical reports and profiles | Valuable extension; real-system validation required |
| Position repeatability | Dial-gauge protocols and automated optical XY measurements | Valuable validation infrastructure; results not reviewed |
| Standardised ML benchmark | Tactile MNIST centred, seeded random and grid protocols | Valuable extension; pilot and clearance validation required |
| Interchangeable material configuration | Configurable sensor geometry and optical profiles | Partial software support; physical modularity not assessed |
| Long-run measurement integrity | Taring, drift-aware detection, failure handling | Partial; long-run evidence and continuous freshness checks needed |
| Full bed reach | Reduced working area and spacer blocks | Deviation from original requirement; document and agree with clients |
| Safe tool exchange | Automatic pickup and software homing restrictions | Changed safety assumptions; verify physical temperature and attachment |

### 3.1 Strengths worth preserving

- **Integrated workflow:** `print_and_measure()` in `pathprogrammer/ui/main_window.py` coordinates print completion, pickup, three-cone calibration and acquisition. The normal layout supports up to 40 objects per plate; ten increments plus first contact allow at most 440 images per plate if all touches complete.
- **Optical characterisation:** Focus-Field MTF is valuable because optical quality can confound comparisons between polymers. The review documentation explicitly distinguishes simulation from real optical validation.
- **Tactile MNIST:** pinned dataset revision, sample IDs, scale and deterministic random positions make comparative experiments substantially easier. Its clearance planner also provides useful foundations for more general touch planning.
- **Scientific image access:** raw FITS preserves native sensor samples and includes camera metadata, enabling alternative debayering and optical processing. RGB TIFF remains convenient for ordinary ML workflows.
- **Code separation and tests:** slicing, measurement, imaging, calibration and optical modules are separated, with extensive test definitions. Preserve this architecture rather than rewriting the application.

## 4. Prioritisation framework

### Importance (I)

| Score | Meaning |
|---|---|
| 5 | Critical safety, validity of ground truth or essential acceptance requirement |
| 4 | High scientific/reproducibility value or major reliability improvement |
| 3 | Useful research capability or significant workflow improvement |
| 2 | Convenience or optional enhancement |
| 1 | Cosmetic or marginal value |

### Ease (E)

| Score | Meaning | Indicative hands-on engineering effort |
|---|---|---|
| 5 | Very easy; local change or documentation | 0.5–3 h |
| 4 | Easy; limited changes and tests | 3–8 h |
| 3 | Moderate; several modules or a bounded validation session | 8–16 h |
| 2 | Difficult; cross-cutting changes or substantial hardware testing | 16–32 h |
| 1 | Very difficult; new subsystem or extended research | 32+ h |

**Quick-win score = I × E**, maximum 25. This is a simple heuristic for ordering comparable work; it does not override safety dependencies. P0 tasks are release/operation gates even if difficult. P1 tasks are recommended before handover. P2 tasks are useful follow-ups after core validation. P3 tasks are optional extensions.

All effort estimates are provisional, in person-hours, and include basic testing/documentation where relevant. Hardware availability, waiting for prints, instrument access, team coordination and debugging unknowns can add elapsed time. Estimates are not a commitment or an independently measured schedule. Validation tasks use the same ease scale only as a rough planning aid.

## 5. Prioritised improvement backlog

**Status key:** Open = issue or gap identified in reviewed code; Validate = existing capability requires evidence; Proposed = recommended enhancement, not necessarily a missing original requirement. The IDs are stable references for team discussion.

| ID | Improvement | Type / status | Priority | I | E | I×E | Effort (h) |
|---|---|---|---|---:|---:|---:|---:|
| S01 | Continuous load-cell telemetry freshness watchdog | Software / **Done (software)**, validate in V01 | P0 | 5 | 3 | 15 | 8–16 |
| S02 | Fail closed on unknown dock state; verify pickup and safe recovery | Software + validation / **Software done**, validation open | P0 | 5 | 2 | 10 | 16–32 |
| V01 | Verify STOP, overload, telemetry loss and recovery on hardware | Validation | P0 | 5 | 3 | 15 | 8–16 |
| V02 | Establish client-approved force, XY, Z and drift tolerances | Requirements / Proposed | P0 | 5 | 5 | 25 | 1–3 |
| V03 | Validate load-cell calibration, noise, drift and dynamic response | Validation | P0 | 5 | 3 | 15 | 8–16 |
| V04 | Validate XY/Z, compliance and post-remount repeatability | Validation | P0 | 5 | 2 | 10 | 16–32 |
| V05 | Run end-to-end acquisition pilot and audit labels | Validation | P0 | 5 | 3 | 15 | 8–16 |
| S03 | Save run-level machine, calibration and software snapshots | Software / **Done** (firmware version open) | P1 | 5 | 4 | 20 | 3–8 |
| S04 | Add sensor/material configuration and specimen identity | Software / **Done** (experiment/operator ID open) | P1 | 5 | 4 | 20 | 3–8 |
| S05 | Package plate manifest, models and experiment provenance | Software / **Partial** (manifest copied + hashes; models, relative paths open) | P1 | 4 | 4 | 16 | 3–8 |
| S06 | Make settling time configurable and store acquisition settings | Software / **Done** | P1 | 4 | 4 | 16 | 3–8 |
| S07 | Synchronise force samples and image exposure; reject stale labels | Software / **Done (software)**, relaxation experiment open | P1 | 5 | 2 | 10 | 16–32 |
| S08 | Fail on acquisition/logging errors and validate saved datasets | Software / **Done (software)**, durable fsync and per-sample IDs open | P1 | 5 | 3 | 15 | 8–16 |
| S09 | Explicit label units, coordinate frames and measured/commanded distinction | Software + docs / Open | P1 | 4 | 4 | 16 | 3–8 |
| S10 | Record sensor illumination, exposure, gain and capture mode | Software / **Done** (camera model/serial open) | P1 | 4 | 4 | 16 | 3–8 |
| S11 | Document setup deviations, safety constraints and handover | Documentation / **Partial** (travel limits corrected) | P1 | 4 | 5 | 20 | 1–3 |
| S12 | Standardise run/specimen/touch/image IDs and provide ML export | Software / Proposed | P1 | 4 | 3 | 12 | 8–16 |
| V06 | Long-run reference checks and drift/wear experiment | Validation | P1 | 4 | 3 | 12 | 8–16 |
| V07 | Verify optical sharpness and repeatability on actual assembly | Validation | P1 | 4 | 2 | 8 | 16–32 |
| V08 | Independent operator handover and portable dataset audit | Validation | P1 | 4 | 4 | 16 | 3–8 |
| S13 | Generalise benchmark touch planning to ordinary geometries | Software / Proposed | P2 | 4 | 2 | 8 | 16–32 |
| S14 | Reusable acquisition protocols and repeated/offset touches | Software / Proposed | P2 | 4 | 2 | 8 | 16–32 |
| S15 | Dwell, stress relaxation, loading/unloading and rate sweeps | Software / Proposed | P2 | 3 | 2 | 6 | 16–32 |
| S16 | Resume interrupted runs and manage multi-plate campaigns | Software / Proposed | P2 | 3 | 2 | 6 | 16–32 |
| S17 | Automated image quality metrics and reference image checks | Software / Proposed | P2 | 3 | 3 | 9 | 8–16 |
| S18 | Additional ML benchmarks or extensive optical-analysis features | Software / Proposed | P3 | 2 | 1 | 2 | 32+ |

## 6. Quick wins: highest return on implementation effort

The following can be started immediately, in parallel with P0 safety and validation work. They deliberately do not require new measurement modes.

| Rank | Task | Why it is worthwhile | Estimate |
|---|---|---|---|
| 1 | V02 — agree numerical acceptance tolerances | Prevents ambiguous validation and unnecessary feature development | 1–3 h |
| 2 | S03 — immutable calibration and software snapshots | Makes historical datasets interpretable after recalibration and updates | 3–8 h |
| 3 | S04 — sensor/material metadata | Enables meaningful comparisons across polymers and sensor assemblies | 3–8 h |
| 4 | S11 — safety and design-deviation documentation | Clarifies operator responsibilities and changed assumptions | 1–3 h |
| 5 | S05 — portable dataset packaging | Allows researchers to use output outside the printer application | 3–8 h |
| 6 | S06 — configurable settling time and settings capture | Reduces uncontrolled protocol variation | 3–8 h |
| 7 | S09 — units and frame semantics | Prevents confusion between force units, machine pose and contact coordinates | 3–8 h |
| 8 | S10 — capture metadata | Makes optical comparisons meaningful and reproducible | 3–8 h |

The documentation and metadata tasks above have an indicative total of **20–54 person-hours** before allowing for shared implementation and integration. Do not treat this total as a guaranteed schedule. Several tasks can share one manifest implementation, so the actual combined effort may be lower; testing or unfamiliar code may increase it. S01/S02 and V01 must not be postponed merely because they are less easy.

## 7. Actionable findings and implementation guidance

### 7.1 S01 — Continuous force telemetry freshness (P0)

**Evidence:** `strain_gauge.py:23–104` stores recent UDP samples and `force_g()` averages the buffer. A previously filled buffer can still return a value when new data stops arriving. `touch.py:93–146` monitors force during motion but does not directly require a fresh timestamp for each reading. Fresh-sample waits exist for tare and settling; they are not equivalent to a continuous watchdog.

**Why important:** During an interruption, a stale force can look plausible while indentation continues. This threatens both hardware safety and dataset validity. The actual behaviour of the whole system under packet loss has not been demonstrated by this review.

**Implementation:** Track the monotonic receipt time of the last valid force sample in `strain_gauge.py`. Expose freshness/age and distinguish missing, stale and invalid telemetry. Enforce freshness in every force-sensitive motion path, including creep, force and depth pressing, the GUI force guard and capture label generation. Route telemetry faults through the verified halt path and prevent further movement until a safe recovery state is established. Determine the maximum allowable age from measured telemetry cadence, motion speed, stiffness, transport latency and worst-case safe force overshoot; do not choose an arbitrary production timeout. A software watchdog cannot replace independent emergency protection.

**Acceptance:** Simulated loss before and during motion prevents continuation; stale values cannot be labelled valid; the run records the reason. Supervised physical fault injection verifies stopping distance, force overshoot and recovery with conservative limits and an accessible independent stop.

**Status (3 Dec 2026): software done, hardware validation open.** `StrainGauge` records the receipt time of every valid sample (`age_s()`, `telemetry()` = missing/stale/fresh). `[forces] telemetry_max_age_s` (0.25 s, *not measured*) is enforced in `touch._force`/`_check`/`_move_watch` (before the G1 and on every poll): a stale or missing stream refuses the move or halts it with M410, and the touch ends with status `telemetry_lost` and a reason. A pre-existing bug was fixed on the way: a "Lost load cell data" error during a move did not halt it. The force guard stops motion once per loss and never drops on a stale force; the calibrator refuses Bed up and stops streaming force; load-cell calibration points require fresh data; photos with a stale live force are labelled `F-unknown`, with `force_g` null plus `force_stale`/`force_note` in `procedure.json`. **Open:** tune the 0.25 s limit from measured cadence/stopping distance (V01); confirm metrics keep flowing during G28/M334 (else false losses after homing); gotos and jog-down are deliberately not blocked; the 1 s photo-label limit is a constant, not a setting; an independent emergency stop is still required.

**Files:** [strain_gauge.py](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/strain_gauge.py#L23-L104), [touch.py](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/touch.py#L93-L161), `gantry_controls.py`, `GUI.py`, `tests/test_strain_gauge.py`, `tests/test_touch.py`, `tests/test_guard_drop.py`.

### 7.2 S02 — Safe sensor pickup and recovery (P0)

**Evidence:** `dock.py` persists the assumed sensor state. Failed reads return an empty dictionary; `sensor_on_head()` then defaults to false. State-write errors are ignored. Pickup is a planned motion with a magnetic settling delay; the reviewed docking logic does not independently establish a physical attachment check. The integrated print-and-measure sequence waits five seconds after print completion before pickup, which is not itself proof of a safe temperature.

**Why important:** Incorrect state can permit unsafe homing or movement. The original plan specified exchange only after cooling and switching off (§IV-D, p. 7); the new automated design changes those assumptions.

**Implementation:** Represent unknown state explicitly and block hazardous operations until resolved. Surface state persistence failures. Verify actual sensor attachment through a suitable physical indicator or a conservative operator-confirmed preflight until a reliable automatic method is available. Review temperature limits, dock clearance, power-loss recovery and firmware homing against the actual assembly. Avoid treating a successful motion command as proof of mechanical attachment.

**Acceptance:** Missing/corrupt state or failed write cannot enable unsafe homing; failed pickup, restart and uncertain attachment produce a clear recovery procedure. Physical tests establish safe travel and temperature conditions before automatic operation is approved.

**Status (3 Dec 2026): software part done, physical part open.** `dock.py` has three states (on head / in holder / unknown). A missing, unreadable or damaged state file, unclear content, or a pickup that did not finish is *unknown*; homing (`home`/`home_xy`, the calibrator's homing goto, IPC `home`, "Home and measure"'s G28) is refused unless the sensor is known to be in its holder. State writes are atomic and failures are shown, never swallowed. The user resolves *unknown* by answering *Where is the sensor?* (pickup button), the print question or HOME AXES; Print and measure never asks mid-run and stops before the pickup instead. **Open:** no physical attachment check (a pickup that completes records "on head" even if the magnet did not catch); pickup clearance and half-way recovery on the real holder; restart/power-loss recovery; a verified safe temperature before automatic pickup (still a fixed 5 s wait); confirmation that Y-first homing from the park position clears the holder.

**Files:** [dock.py](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/dock.py), [main_window.py:698–835](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/ui/main_window.py#L698-L835), `gantry_controls.py`, `tests/test_dock.py`, `tests/test_print_and_measure.py`.

### 7.3 S03–S05, S10 — Reproducible, portable experiment metadata (P1; quick wins)

**Evidence:** `procedure.json` records the plate path, calibration source, camera orientation, force limit, step settings, point outcomes and photos. Plate manifests contain geometry hashes and positions. Raw FITS records exposure, gain, serial number and host timestamp. The standard procedure manifest does not comprehensively preserve material identity, sensor setup, actual applied illumination, full calibration state or software/firmware version. Per-laptop settings and a mutable machine settings file are insufficient as historical provenance.

**Why important:** A researcher must be able to compare data from different polymers, optics and software versions without consulting the original operator. A run directory should be a self-contained research artifact.

**Implementation:** Introduce a versioned run manifest, written atomically before first movement/capture. Snapshot effective machine settings, load-cell calibration and coordinate transforms after relevant calibration, software commit/dirty status, firmware version when available, complete acquisition settings and sensor configuration. If calibration occurs during an experiment, associate each image with the applicable calibration ID rather than overwriting history. Record unknown values explicitly. Copy the plate manifest and exact geometry assets (or provide verified content-addressed references), preserve relative paths and hashes. Do not export credentials. Extend existing optical sensor profiles rather than duplicating their fields unnecessarily.

Suggested minimum metadata:

| Group | Fields |
|---|---|
| Experiment | experiment ID, run ID, operator identifier if appropriate, UTC start/end, protocol version |
| Material | material identifier, formulation/batch where available, specimen ID, thickness, surface geometry, conditioning/cure history where relevant |
| Sensor | assembly/profile ID, active diameter, mounting revision, polariser configuration, lens/focus settings |
| Optical acquisition | camera model/serial, exposure, gain, format, effective LED colour/brightness and applied state, reference image ID |
| Geometry | plate ID, specimen ID, model hash, orientation/placement, source dataset revision |
| Calibration | force calibration ID and coefficient, tare information, XYZ offsets, transform, camera orientation, calibration date and validity |
| Execution | software commit and dirty status, firmware version, relevant machine settings, protocol, speeds, settle duration and force limits |

**Acceptance:** Run A remains interpretable after changing all application settings for Run B. Copying Run A to another computer does not break its relative image/model links. Missing metadata is explicit, never fabricated. No passwords or tokens appear in the export.

**Status (3 Dec 2026): S03, S04, S10 done; S05 partial.** Every Measure procedure writes `run_manifest.json` (schema version 1, `pathprogrammer/run_manifest.py`) atomically before the first move and refuses to start if it cannot. It holds: run id and UTC/local start; git commit, branch and dirty flag; the whole `calibration.json` with its hash; the effective `[calibration]`, `[sensor]`, `[camera]`, `[forces]`, `[work_area]`, `[fiducials]` sections and the TOML hash; calibration source and camera orientation; exposure, gain, TIFF/FITS mode, LED ring state and photo settle time; material, specimen and sensor IDs plus notes (new Measure-box fields) and the active Focus-Field sensor profile; plate 3MF/manifest hashes (the plate JSON is copied into the run folder); procedure settings. Every null is listed under `unknown`; credentials and secret-looking keys are never written. `procedure.json` gains a `manifest` reference only. **Open:** firmware version (not queried); camera model/serial (not exposed by the feed); copying the geometry assets and making paths relative (S05); experiment/operator IDs; per-image calibration IDs when calibrating mid-run. ~~a run started in the same second as the previous one reuses its folder~~ **fixed by follow-up #3 (§14.1):** every run reserves a new folder exclusively (`_2`, `_3`, … when the name is taken), `run.id` = folder name.

**Files:** [main_window.py:1018–1093](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/ui/main_window.py#L1018-L1093), [main_window.py:1300–1320](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/ui/main_window.py#L1300-L1320), [slicing/plate.py](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/slicing/plate.py), [imagesave.py](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/imagesave.py), `pathprogrammer/ui/sensor_profiles.py`, `pathprogrammer/ui/photo_panel.py`, `machine_settings.toml`, `calibration.json`.

### 7.4 S06–S07 — Force, exposure and indentation association (P1)

**Evidence:** The generic point executor uses `touch.py:_image_stop()`, which samples force before and after the blocking image request. The automated plate procedure uses a fixed 500 ms settle delay and `_photo_tag()` takes the latest live force value or falls back to the contact result. The procedure records a host timestamp, settled force and position derived from the target/contact data. Neither approach automatically proves exact exposure-time synchronisation or physical displacement accuracy.

**Why important:** At constant displacement, viscoelastic polymers can relax. A force sampled at an unknown interval before the exposure may not represent the fringe pattern in the image. This can systematically bias material comparisons and model labels.

**Implementation:** First expose settling time in the acquisition settings and log it. Then define a shared acquisition record used by both workflows: actual capture metadata and timestamp semantics, time since movement, fresh pre/post force, exposure-window statistics when available, achieved machine Z, contact Z and quality flags. Use a shared clock or explicitly bounded clock mapping where necessary. If only host request/completion timestamps are available, report them as bounds rather than claiming hardware exposure timing. Preserve a timestamped force trace around each acquisition for audit. Prevent valid-label export when freshness or timing checks fail. Do not call stop-at-target force mode a sustained constant-force feedback controller unless one is implemented and validated.

**Acceptance:** A synthetic time-varying force and delayed capture produce correctly associated samples or explicit invalid labels. A hardware relaxation experiment establishes timing error and force-label uncertainty. Compare results with an independently characterised load reference where feasible.

**Files:** [touch.py:213–220](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/touch.py#L213-L220), [main_window.py:1207–1257](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/ui/main_window.py#L1207-L1257), `main_window.py:_photo_tag`, `pathprogrammer/ui/measure_box.py`, `pathprogrammer/camera_feed.py`, `ids_camera.py`, `macos_camera.py`, `pathprogrammer/executor.py`.

**Status (3 Dec 2026): S06 done; S07 software done, hardware experiment open.** *S06:* the photo settle time is a Measure-box setting ("Photo settle time", 0–10 000 ms, default 500 ms, remembered per laptop as `measure/settle_ms`, a precise timer so it never fires early), fixed for the run at its start and written to `procedure.json` (`photo_settle_ms`) and `run_manifest.json` (`acquisition.photo_settle_ms`). *S07:* `pathprogrammer/acquisition.py` (pure, schema version 1) defines one `acquisition` record per image, used by the Measure procedure (`procedure.json`) and by the point executor (`touch._image_stop` → `images.json`). It holds host request/completion times (monotonic + wall; completion = frame back on the host, or file saved when unknown) explicitly as **bounds**, with `exposure.start_after_request` true only where the capture drains buffered frames and drops the next ones (`CameraFeed.take_photo` now does this for every photo, `PrinterHardware.snap` already did) and `bounds_verified` false; camera device timestamps are copied unmapped. It records the time since the end of the last move (`settle_s_min`, a lower bound) and the configured settle; the force sample before the request and after completion with their host times and gaps, the values in between, and the change; commanded vs reported (M114) vs contact Z with sources; and `valid` / `invalid_reason` / `label_force_g` from `[forces] label_max_force_gap_s` (0.5 s), `label_max_capture_s` (3 s) and `label_force_tolerance_g` (5 g), all strict and *not measured*. The calibrator's IPC `force` messages now carry the arrival time of their newest load-cell sample (same host clock) so the procedure can associate them. Records state that force mode is stop-at-target, not constant-force control. Existing `force_g` keys are kept with their old meaning (documented). Tests use a synthetic relaxing force and delayed captures in the touch simulation and the procedure, plus a fake camera for the fresh-frame rule. **Open:** the hardware relaxation experiment must measure the real timing error (request → exposure, camera buffering/overlap, IDS buffer mode), the metrics latency and the force-label uncertainty, then set the three label limits; compare with an independent load reference where feasible. In the procedure the force comes from the 10 Hz IPC stream (coarse; no raw-sample trace around each photo yet), so `force.window` is often empty; the camera device clock is not mapped to host time; invalid labels are recorded, not yet excluded by an export (S08/S12).

### 7.5 S08 — Dataset integrity and error handling (P1)

**Evidence:** `main_window.py:_write_procedure_log()` returns false on I/O failure; some call sites make that failure blocking specifically for benchmark runs. The general executor queues image writes and collects save errors at shutdown, appending errors to the summary message. This can leave an inconsistent completion outcome or references to failed images. The standard plate procedure already waits for a successful image save callback before advancing, which is a good starting point.

**Why important:** Missing files or metadata can create quietly corrupted training datasets. File failures must not be represented as successfully completed measurements.

**Implementation:** Require successful initial manifest creation and durable log updates for all runs. Treat failed image saves as explicit invalid/error outcomes; only publish a valid record after successful write. Use a single authoritative image index and derive CSV export from it, or reconcile them transactionally. Provide a standalone dataset validator checking schema, unique IDs, image existence and readability, geometry/hash linkage, units, finite numeric values, expected acquisition status and incomplete-run indicators. Include a clear final status (`complete`, `partial`, `aborted`, `failed`) and valid/invalid counts. Preserve partial data for diagnosis; never silently replace it with invented values.

**Acceptance:** Simulate disk-full/write failure, malformed JSON, missing image, duplicate ID and interrupted run. No invalid record is counted as a valid sample, and the validator identifies each problem without printer access.

**Status (3 Dec 2026): software done.** Measure procedure: `procedure.json` is now written for every run before the head moves (no log, no run) and after every photo; any failed write ends the run visibly (*procedure.json could NOT be written*) and is recorded as `log_error` when a later write succeeds. `procedure.json` gains a final `status` (`running` while going or when interrupted, `complete`, `partial`, `aborted`, `failed`; rules in `pathprogrammer/run_status.py`) and `photos_valid`, `photos_invalid`, `labels_invalid`, `samples_valid`. Every saved photo carries `valid`/`invalid_reason` (file on disk, non-empty) and `label_valid`/`label_invalid_reason` (a stale force is a valid image with an invalid label); a photo whose save failed, timed out or left an empty file is never in `photos` but in `failed_photos` with `valid: false` and fails the run. `measurements.csv` is rewritten from the same records as `procedure.json` (old five columns first, validity columns added). Executor: each point's images are written before the point is logged; a failed save is an invalid `images.json` entry, the run stops as `failed`, and `run_log.json`/`images.json` carry `status` and valid/invalid counts; no run log, no run. `python -m pathprogrammer.validate_run <folder> [--json]` (pure, read only, no astropy) checks both folder kinds: strict JSON, required keys, manifest schema version and plate hashes, unique file names and `image_id`s, image existence/size/TIFF-FITS header, finite numbers, null forces with a reason, counts, CSV vs JSON, final status and interrupted runs (exit 1 on errors). All acceptance cases are simulated in `tests/test_validate_run.py`, `tests/test_procedure.py`, `tests/test_executor.py`. Only keys were added, so older folders still validate (missing `status` is a warning). **Open:** files are replaced atomically but not fsynced (power loss right after a write may still lose it); disk-full behaviour not yet tried on the laptops (V05); stable per-image IDs (S12) — duplicate checks use file names until then; the executor's JSON may still contain `NaN` from the touch data (the validator flags it); the Focus-Field and repeatability folders are not covered by the validator.

**Files:** [main_window.py:1243–1320](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/ui/main_window.py#L1243-L1320), [executor.py](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/executor.py), `pathprogrammer/imagesave.py`, `pathprogrammer/ui/photo_panel.py`, `tests/test_procedure.py`, `tests/test_executor.py`.

### 7.6 S09, S12 — Unambiguous labels and ML-ready export (P1)

**Evidence:** Force is stored in gram-equivalent units (`force_g`). Standard plate logs use `bed_x`, `bed_y`, `head_x`, `head_y`, `head_z`, and `contact_z`; planned XY positions and derived Z are not independent metrology. The point executor uses print-face coordinates. Benchmark logs additionally preserve touch IDs and sample provenance.

**Why important:** A machine position is not automatically a true contact location on the polymer; a nominal Z increment is not automatically true polymer deformation. Incorrect interpretation causes systematic errors in training and evaluation. Multiple frames from one loading sequence are highly correlated and can cause train/test leakage.

**Implementation:** Define coordinate frames and transforms in the schema. Distinguish planned, reported machine and independently measured positions; label physical contact coordinates as estimates unless independently verified. Retain the original force values and add a documented SI conversion (`force_N = force_g × 0.00980665`, when `force_g` denotes gram-force equivalents). Document the force sign convention and contact-zero definition. Assign unique experiment, run, specimen, geometry, touch and image identifiers across protocols. Export a flat image-level index containing relative paths, labels, units, quality flags and group IDs. Provide guidance for splitting by specimen/geometry/session or material according to the ML question, rather than randomly splitting correlated frames from a single touch. Preserve upstream MNIST split and sample identifiers where applicable.

**Acceptance:** An independent reader can recover the same units, coordinate frame, grouping and provenance without examining the acquisition source code. No duplicate images or same-touch frames leak across an example grouped split.

**Files:** `pathprogrammer/measure.py`, `pathprogrammer/executor.py`, `pathprogrammer/ui/main_window.py`, `pathprogrammer/tactile_mnist.py`, `slicing/plate.py`.

### 7.7 S11 — Document deviations from the original plan (P1)

The original plan requires access across the print bed and specifies cooling/power-off before exchanging the sensor (§IV-D–E, p. 7). The repository uses a restricted work area, spacer blocks, custom firmware and automated magnetic pickup. These may be justified design improvements, but the original requirements and safety assumptions should be explicitly revised with the clients rather than silently considered satisfied.

The README and machine settings also contain potentially differing travel descriptions; reconcile the documentation with verified limits and firmware before handover. *(3 Dec 2026: README and CLAUDE.md now state Y −19..221 and the G28 probe points (189, −9)/(194, −17), matching `machine_settings.toml`; not yet checked against the firmware source. The design-decision record below is still open.)* The separate firmware repository is a required dependency and was not reviewed here.

**Acceptance:** A short design-decision record explains the reduced work area, pickup method, required firmware revision, verified safe temperature/clearance, failure recovery and remaining manual steps. The operating guide matches the tested configuration.

**Files:** `README.md`, `machine_settings.toml`, `docs/connecting-the-printer.md`, `How to start.md`, `dock.py`.

### 7.8 S13–S18 — Research extensions (P2/P3)

Do these after core validity and safety are demonstrated, unless clients identify one as essential.

| ID | Implementation direction | Acceptance |
|---|---|---|
| S13 | Extract reusable clearance-aware target planning from `pathprogrammer/tactile_mnist.py` for ordinary meshes. | Arbitrary supported geometries can be assigned safe multiple contact positions; invalid targets are rejected in preview. |
| S14 | Introduce versioned protocol definitions with deterministic seeds, repeated touches, speed and depth/force targets. Reuse `program.py` and the existing executor. | The same definition produces the same planned targets; saved actual outcomes remain distinguishable. |
| S15 | Add explicit dwell and time-series acquisition, unloading and rate sweeps. | Time and force traces support relaxation/hysteresis analysis; protocol timing is validated. |
| S16 | Store a durable run checkpoint and plate-level campaign state. Require calibration and safe physical-state checks before any resumed motion. | Restart does not overwrite prior data, duplicate IDs or automatically resume unsafe motion. |
| S17 | Add saturation, exposure consistency, sharpness and missing-frame indicators, with thresholds validated for photoelastic fringes. | Known problematic images are flagged; original data is retained. |
| S18 | Extend benchmark and optical reports only where driven by researcher needs. | New capabilities answer an agreed scientific question and have regression/physical validation as appropriate. |

## 8. Proposed dataset structure

The following is a proposed design, not an existing repository output format. Start with a small backward-compatible manifest enhancement rather than migrating every workflow at once.

```text
experiment_<id>/
  experiment.json          # schema version, protocol, software/firmware, run identity
  sensor.json              # material, specimen, optics and illumination configuration
  calibration/             # immutable effective settings and calibration snapshots
  plate.json               # copied plate manifest and geometry provenance
  models/                  # exact source geometry assets, or verified references
  procedure.json           # execution log and point outcomes
  measurements.csv         # flat, documented image-level index
  images/                  # original TIFF or raw FITS images
  force_traces/            # timestamped samples when available
  quality_control/         # reference checks, validation report and failure records
  README.md                # units, coordinate frames, loading and grouping instructions
```

Minimum image-level fields: `image_id`, `relative_path`, `run_id`, `specimen_id`, `geometry_id`, `touch_id`, `step`, `calibration_id`, `capture_time`, `force_g`, `force_N`, `indentation_mm`, coordinate-frame identifier, requested/reported position fields, `valid`, and `invalid_reason`. Add exposure-associated force statistics and raw sample linkage as S07 is implemented. Do not imply that force or indentation fields are independently measured if they are derived from telemetry or commanded motion.

A small schema version and compatibility layer are preferable to an elaborate database for the current BEP. The flat CSV remains practical for ML tools; JSON captures structured experiment provenance.

## 9. Physical validation plan

The following are proposed experiments; results have not been obtained in this review. Select sample counts, tolerances and instruments with the supervisors and intended researchers before execution.

| ID | Validation | Evidence to deliver | Gate |
|---|---|---|---|
| V01 | STOP, overload, stale telemetry, failed pickup and safe recovery | Observed stopping behaviour, force peaks, failure-state log and recovery checklist | No unattended acquisition without satisfactory evidence |
| V02 | Agree force range and permissible XY, Z, force, drift and optical errors | Signed-off requirement/tolerance table and measurement methods | Before declaring accuracy acceptable |
| V03 | Load-cell comparison against a suitable independent force reference at multiple loads; repeat and measure drift/noise/latency | Calibration residuals, repeatability, uncertainty and valid force range | Before labelling force as reliable ground truth |
| V04 | Independent XY/Z checks across usable area; remount sensor repeatedly; assess structural compliance and contact-zero variation | Bias, RMSE, spread, worst-case error and required recalibration interval | Before claiming known contact location/indentation |
| V05 | Full print–pickup–calibrate–measure pilot | Portable dataset, completeness report, sampled independent label checks and valid images/hour | Before final project acceptance |
| V06 | Long acquisition with periodic reference object and free-load/tare checks | Drift curves, wear observations, reference deviation and recalibration policy | Before long research campaigns |
| V07 | Optical tests on real assembly, before/after remount; compare focus and illumination repeatability | Optical maps, sharpness evidence, reference images, uncertainty and limitations | Before claiming optical repeatability |
| V08 | Independent operator installs and executes documented workflow; researcher loads export on another computer | Handover checklist, issues found and dataset validation result | Before researcher handover |

**V01 checks added by the S01/S02 implementation (3 Dec 2026, all open):**

- Measure the metrics cadence and delay; pull the network cable during a creep, a force press and a press step; record stopping distance and force overshoot; tune `[forces] telemetry_max_age_s` (now 0.25 s, not measured).
- Check that load-cell metrics keep flowing during G28 and the M334 setup, so the force guard does not report a false telemetry loss right after homing.
- Check the photo-label limit (`LIVE_FORCE_MAX_AGE_S`, 1 s) against the real force stream.
- Sensor pickup: clearance and approach to the real holder; what happens when the magnet does not catch (the app still records "on head"); recovery after a pickup stopped half-way.
- Safe nozzle/bed temperature before an automatic pickup (Print and measure still waits a fixed 5 s).
- Restart and power-loss recovery: is X/Y still homed, and what if Z was lost.
- Y-first homing from the park position and in "Home and measure" clears the holder.
- The *Where is the sensor?* dialog reads clearly on Windows.
- An independent emergency stop is within reach for all of the above.

### Numerical acceptance criteria to agree

| Quantity | Suggested evaluation | Threshold |
|---|---|---|
| Normal force | Bias, repeatability, RMSE, max error, drift across approved range | TBD with clients |
| XY position | Independent reference error and remount variation | TBD with clients |
| Z displacement/indentation | Independent displacement and compliance/contact-zero assessment | TBD with clients |
| Image-force association | Maximum timing uncertainty and force variation during exposure | TBD with clients |
| Optical repeatability | Agreed sharpness/contrast metric, reference image comparison | TBD with clients |
| Dataset completeness | Valid recorded images vs intended samples, missing/invalid reasons | TBD with clients |
| Throughput | Valid labelled images per hour, including calibration and failures | TBD with clients |

The Plan van Aanpak cites Serrien's force MSE of 0.0213 N² and contact-position RMSE of 0.4462 mm (p. 3). These are previous model-performance results, not tolerances for this machine. Measurement label uncertainty should be small enough for the intended research question, and its magnitude should be documented.

### Proposed end-to-end demonstration

Start with a small pilot (one material, two known geometries, one or more validated positions) to prove safety, acquisition and export. After that, a comparative demonstration could use two polymers, five geometries, five contact positions, three repeated touches and ten indentation increments plus initial contact:

- 2 × 5 × 5 × 3 = 150 touches.
- 150 × 11 = at most 1,650 images.
- Full-resolution 4056 × 3040 raw uint16 images require about 40.7 GB of uncompressed pixel storage alone (excluding FITS headers, other artifacts and filesystem overhead).

This is illustrative, not a required sample count or a completed experiment. General multi-position acquisition for arbitrary geometries may require the existing point programmer or S13/S14; do not assume the standard plate procedure already provides this. Force limits and missed contacts can reduce the valid image count. Agree safe forces and positions before any physical run. If time is limited, a smaller carefully validated dataset is preferable.

## 10. Suggested execution order

### Phase A — Immediate software/requirements work

- [ ] V02: agree acceptance tolerances and the minimum demonstration with clients.
- [x] S01: implement continuous freshness checks and simulated loss tests. *(tuning in V01)*
- [x] S02: make uncertain dock state fail closed. *(pickup/recovery checks: V01)*
- [x] S03/S04/S10: implement a minimal self-contained experiment manifest and metadata UI.
- [ ] S05: copy geometry assets, relative paths (manifest copy and hashes done).
- [x] S06: expose and record settling time.
- [ ] S09/S11: document units, coordinate frames and safety deviations. *(travel limits corrected)*

### Phase B — Integrity and physical validation

- [ ] V01: validate safety behaviour with conservative supervised tests before longer acquisition.
- [ ] V03/V04: characterise force, XY, Z and remount repeatability.
- [x] S07: unify acquisition label timing and freshness semantics. *(hardware relaxation experiment open)*
- [x] S08: implement failure-safe logging and standalone dataset checks. *(fsync/disk-full on hardware, image IDs with S12)*
- [ ] V05: run a small end-to-end experiment and audit every output type.
- [ ] S12: deliver the documented ML-ready index and grouping guidance.

### Phase C — Handover and controlled scaling

- [ ] V06/V07: demonstrate drift and optical repeatability.
- [ ] V08: have an independent user install, run and inspect the output.
- [ ] Publish a known-good software/firmware revision, example dataset and limits.
- [ ] Revisit S13–S18 only when the core acceptance gates are satisfied.

The original schedule (Plan van Aanpak, p. 5, Table I) places final design on 3–8 December, fabrication on 9–16 December and final testing on 17–18 December. Reserve validation time earlier where hardware availability permits; two final testing days may not be sufficient for all independent metrology, failure and long-run tests. The proposed order is not a replacement for the team's actual schedule or resource allocation.

## 11. Handover definition of done

- [ ] New operator can follow the installation and calibration guide.
- [ ] STL/3MF objects can be imported, laid out, sliced and printed.
- [ ] Selected-plate print-to-measurement procedure works on the actual hardware.
- [ ] Safe operating limits, STOP behaviour, telemetry-loss handling and recovery are verified.
- [ ] Normal force, XY and Z label uncertainties are measured against agreed requirements.
- [ ] Sensor exchange and repeated experiments have quantified repeatability.
- [ ] Every valid image has a usable, unambiguous and traceable label.
- [ ] Sensor, experiment, calibration, geometry and software provenance are portable and preserved.
- [ ] Incomplete or invalid observations are explicitly identifiable.
- [ ] Long-run drift/wear is quantified and recalibration/reference-check guidance exists.
- [ ] Independent researcher can load the example dataset without printer software.
- [ ] Limitations and changed project requirements are documented and agreed.

## 12. Conclusion

Prusa Direct Drive has developed into a substantial research-oriented acquisition system. The integrated printing and measurement workflow, raw imaging, optical characterisation and Tactile MNIST support are appropriate and valuable for the stated project goal.

The strongest next step is to improve the validity and provenance of the existing acquisition modes, rather than increase their number. The most efficient software investments are complete experiment metadata, explicit label semantics, configurable and recorded timing, reliable error handling and a portable dataset. Safety and independent measurement validation remain mandatory regardless of implementation effort.

**The success metric should be scientifically trustworthy, reproducible labelled images per unit of researcher effort — not simply the number of images captured or the number of available features.**

## 13. Source references

Project document: *Plan van Aanpak — Tactile Sensing Robot* (13 October 2026), supplied PDF, pp. 3–7 (especially §II-A, II-C–E, IV-A–E and Table I).

Repository references are pinned to the reviewed revision where possible:

- [README — system and workflows](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/README.md)
- [Development TODO — original implementation/validation checklist](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/prusa_direct_drive_development_todo.md) (unchecked entries are not proof that capabilities are absent; implementation was examined separately)
- [Main window — print and measure, procedure and metadata](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/ui/main_window.py)
- [Force acquisition](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/strain_gauge.py) and [touch control](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/touch.py)
- [Dock state and motion planning](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/dock.py)
- [Point program schema](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/program.py) and [executor](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/executor.py)
- [Plate construction](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/slicing/plate.py) and [slicing pipeline](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/slicing/pipeline.py)
- [Raw image writing](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/imagesave.py)
- [Tactile MNIST planner](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/pathprogrammer/tactile_mnist.py)
- [Focus-Field review and limitations](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/docs/focusfield-review.md)
- [Print-and-measure tests](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/tests/test_print_and_measure.py) and [procedure tests](https://github.com/Cubey00/prusa-direct-drive/blob/e5903362e76b4add161e2f1f2090bd8e84db0301/tests/test_procedure.py)

## 14. Progress log

| Date | Item | Result | Merged as | Still open |
|---|---|---|---|---|
| 3 Dec 2026 | S11 (part) | README/CLAUDE.md travel Y −19..221 and G28 probe points corrected | `b924cc9`, `129a4eb` | Firmware cross-check; design-decision record |
| 3 Dec 2026 | S01 | Freshness check in every force-watched move, force guard, calibrator, load-cell calibration and photo labels; stale → M410 halt, status `telemetry_lost` | `feat/s01-telemetry-freshness` | V01: tune `telemetry_max_age_s`, stopping distance, metrics during G28/M334 |
| 3 Dec 2026 | S02 (software) | Three-state dock record, fails closed, atomic writes with visible errors, resolution dialogs | `feat/s02-dock-fail-closed` | Physical attachment check, clearance, temperature, power-loss recovery |
| 3 Dec 2026 | S03, S04, S10, S05 (part) | `run_manifest.json` before the first move; material/specimen/sensor fields; capture settings | `feat/s03-run-manifest` | Firmware version, camera serial, geometry copy, relative paths, experiment/operator IDs |
| 3 Dec 2026 | S01 follow-up | Stale photo force is `null` + reason in `procedure.json` (strict JSON) | `development-bep-groep` | — |
| 3 Dec 2026 | S08 | Final `status` + valid/invalid counts, per-photo `valid`/`label_valid`, `failed_photos`, CSV derived from the JSON records, every log write failure ends the run; executor marks failed saves invalid and fails the run; `python -m pathprogrammer.validate_run` | `feat/s08-dataset-integrity` | fsync, disk-full test on hardware, per-image IDs (S12), validator for Focus-Field/repeatability folders |
| 3 Dec 2026 | S06 | Photo settle time configurable (`measure/settle_ms`), recorded in `procedure.json` and `run_manifest.json` | `feat/s07-force-exposure-association` | — |
| 3 Dec 2026 | S07 (software) | Shared `acquisition` record per image (procedure + executor): request/completion bounds, settle, force before/after/window, commanded/reported/contact Z, validity with explicit reasons; fresh-frame capture; IPC force sample times | `feat/s07-force-exposure-association` | Hardware relaxation experiment (timing error, label uncertainty, label limits), raw force trace per photo, camera clock mapping |
| 3 Dec 2026 | S07 + S08 integration | `label_valid` (and `samples_valid`, the CSV and the validator) now also require a valid `acquisition` record when a photo has one, so a photo whose force changed during the capture is never counted as a usable sample | `development-bep-groep` | On the printer: how often the 10 Hz force stream leaves no sample after a capture (each such photo is an invalid label) |
| 3 Dec 2026 | S07 Windows fix | CI on Windows (Python 3.12) failed: `time.monotonic()` ticks every ~15.6 ms there, so a force sample just before a capture got the capture's time and counted as after it. Acquisition timestamps now use `acquisition.now()` = `time.perf_counter()` (high resolution, system-wide), also for the calibrator's force sample time; the log-write-failure test no longer relies on a read-only folder (Windows ignores it) | `development-bep-groep` | The same clock issue affects the team's Windows laptops with Python 3.12: re-check labels on the printer (V03) |
| 3 Dec 2026 | Follow-up #5 | Run settings snapshot at the start of every Measure procedure (normal and benchmark), used for every point and recorded in `run_manifest.json` (`procedure`: approach values, `cone_head_positions`, `settings_locked_during_run`) and `procedure.json` (`plate`, `approach`); camera, plate, calibration, sensor offset and Measure settings locked during the run, calibrator positions refused; unlocked on finish/STOP/error/log failure; `tests/test_run_settings_lock.py` | `feat/run-settings-lock` | The calibrator process keeps its own `SETTINGS` loaded at its start (not part of the snapshot); manual Take photo stays available during a run |
| 3 Dec 2026 | Follow-up #2 | Photo force labels only from a current force (live ≤ 1 s, or a ≤ 1 s old touch force when nothing streamed); missing touch/step forces are null, never 0.0 | `feat/force-labels-unique-runs` | — |
| 3 Dec 2026 | Follow-up #3 | Every run (procedure, benchmark, point executor) reserves its own new folder (`mkdir(exist_ok=False)`, `_2`, `_3`…); no writer creates or reuses a folder; `run.id`/`run_id` = folder name, checked by `validate_run` | `feat/force-labels-unique-runs` | A photo save (`PhotoPanel.take_tagged`, `ImageSaver`) still makes a missing folder; only the run logs refuse |

Test suite after the merges: all new tests pass. Known environment failures unrelated to these
changes: six camera-decoder tests (`test_focusfield_camera`, `test_macos_camera`) and two modules
that need `astropy`, which is missing from the project `.venv`.

### 14.1 Follow-up review (3 Dec 2026, on `ad37494`)

An external follow-up review proposed five findings; an internal check against the code agreed
with this assessment of them. Open items, in recommended order:

| # | Finding | Verdict | I | E | Effort | Status |
|---|---|---|---:|---:|---|---|
| 5 | Run settings can change during a normal (non-benchmark) run: exposure/gain spin boxes stay enabled, the calibration wizard can start and send gotos, `edit_sensor_offset` writes the TOML, and `open_model` can switch the plate mid-run (the next points then come from another plate's manifest). Approach settings and calibration points are re-read per point. | Confirmed defect | 5 | 4 | 3–6 h | **Done** (`feat/run-settings-lock`): snapshot at start (`p["snapshot"]`: machine settings incl. sensor offset, plate + manifest, cal points + cone head positions, approach values) with every target planned from it; recorded in `run_manifest.json`/`procedure.json`; during any run the camera exposure/gain/raw format, plate list/imports/Open model, Calibrate/manual calibration/wizard actions, Adjust offset and the Measure settings are locked, and a calibrator *Send position as F1..F3* is refused; unlocked at every end. Nothing reaches the camera during a run, so no per-photo change record was needed |
| 2 | `_photo_tag` falls back to `_contact["force_g"]` without an age check (rare in a procedure, minutes old for a manual Take photo); a missing contact force is stored as `0.0` (`or 0.0`, `get(..., 0.0)`) instead of null | Partly agree | 4 | 5 | 0.5–2 h | **Done** (`feat/force-labels-unique-runs`): the contact force carries its arrival time and is used only when nothing was streamed and it is ≤ 1 s old (the live-force limit); else `force_g` null + `force_stale`/`force_note`, `F-unknown`, empty CSV cell. A missing touch/step force is null (`force_settled_g`, `contact_force_g`, status *force unknown*); a real 0.0 g stays 0.0. Tests: `tests/test_force_labels.py` |
| 3 | Run folders have 1 s resolution; only benchmark runs get a suffix, and that check-then-create is not exclusive; a collision overwrites `run_manifest.json`/`procedure.json` and mixes `measurements.csv` | Partly agree (unlikely within one app) | 3 | 5 | 0.5–1.5 h | **Done** (`feat/force-labels-unique-runs`): `pathprogrammer/run_folder.py` reserves with `mkdir(exist_ok=False)`, retrying `_2` … `_100`, for normal and benchmark procedures and for the point executor (which had the same check-then-use, and reused an existing empty folder); writers never create the folder, `run_manifest.write` never overwrites a manifest; `run.id` = folder name (`run.folder_reserved: true`), executor `run_id`. `validate_run`: id ≠ folder name is an error for reserved runs, a warning for older folders. Tests: `tests/test_run_folder.py` |
| 1 | A `procedure.json` write failure only stopped benchmark runs | Agree | 5 | 5 | — | **Done by S08** (every write, incl. at start; the retract after a failure stays allowed) |
| 4 | Reusable structured material/sensor-layer profiles (polymer, batch, thickness, cure, polariser, coating, wear) with id + version snapshot in the manifest | Feature request | 3 | 3 | 8–16 h | Open, P2: extend `sensor_profiles.py` (v2) and bump the manifest schema |

**Next recommended items:** V02 (agree tolerances with the clients) and V01 (supervised fault
injection for S01/S02) remain the most important. In software: follow-ups #5, #2 and #3 are done (3 Dec 2026);
then S09 (units and coordinate frames) and S12 (IDs and ML export). The S07 hardware relaxation
experiment belongs with V03.
