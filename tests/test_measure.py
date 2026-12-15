"""Measure: 'Hover 3 mm above point 1' puts the sensor 3 mm above the first part of the plate."""
import json

import pytest

import machine_settings
from pathprogrammer import measure
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)

OFFSET = (0.0, -40.0, -80.0)
SHIFT = (3.0, -2.0)            # the plate lies 3 mm right and 2 mm to the front of the nominal spot


def calibrate(plate_path, z_head=95.0):
    """Save cone positions as a good calibration would: head = cone - offset + shift."""
    manifest = json.loads(plate_path.with_suffix(".json").read_text())
    cones = {f"cone_{f['name']}": [f["x"] - OFFSET[0] + SHIFT[0], f["y"] - OFFSET[1] + SHIFT[1],
                                   f["z"] - OFFSET[2]] for f in manifest["fiducials"]}
    machine_settings.save_values("calibration", cones)
    return machine_settings.save_values("sensor", {"offset_z": OFFSET[2], "measured": True}), manifest


def test_mnist_measure_shows_stroke_and_first_contact_clearance(qtbot):
    from pathprogrammer.ui.measure_box import MeasureBox

    box = MeasureBox()
    qtbot.addWidget(box)
    box.set_benchmark_mode("small")
    box.n_steps.setValue(5)
    assert "Z travel is 0.5 mm" in box.stroke_note.text()
    assert "1.8 mm, including Z uncertainty" in box.stroke_note.text()

    box.step_mm.setValue(0.4)
    box.bed_margin.setValue(0.7)
    box.z_uncertainty.setValue(0.4)
    assert "Z travel is 2 mm" in box.stroke_note.text()
    assert "3.1 mm, including Z uncertainty" in box.stroke_note.text()
    box.indentation_mode.setCurrentIndex(box.indentation_mode.findData("staged"))
    assert box.acquisition(procedure=True).stroke_mm == pytest.approx(2.0437833)
    assert box.acquisition().stroke_mm == 2.0


def test_mnist_measure_has_help_for_each_input(qtbot):
    from PySide6.QtWidgets import QToolButton
    from pathprogrammer.ui.measure_box import MeasureBox

    box = MeasureBox()
    qtbot.addWidget(box)
    box.set_benchmark_mode("small")
    help_buttons = {button.accessibleName(): button for button in box.findChildren(QToolButton)}

    assert set(help_buttons) == {
        "About Protocol", "About Random touch count", "About Random seed", "About Grid rows", "About Grid columns", "About Grid spacing",
        "About Bed clearance margin", "About Z uncertainty", "About XY uncertainty", "About Max force",
        "About Down per step", "About Steps", "About Hover height", "About Fast approach", "About Slow last part",
        "About Slow speed", "About Photo settle time", "About Reference photos", "About Material", "About Specimen", "About Sensor",
        "About Notes", "About Sensor polymer", "About Holder compensation",
    }
    assert not box.grid_rows.isEnabled()
    assert help_buttons["About Grid rows"].isEnabled()
    row_help, = help_buttons["About Grid rows"].menu().actions()
    assert row_help.defaultWidget().text() == box.grid_rows.accessibleDescription()


def test_target_is_above_part_one(win, plate):
    settings, manifest = calibrate(plate)
    t = measure.hover_target(manifest, settings)
    part = manifest["parts"][0]
    assert t.part_id == part["id"] and t.source == "saved cone positions"
    assert (t.x, t.y) == pytest.approx((part["x"] + SHIFT[0], part["y"] + 40.0 + SHIFT[1]), abs=1e-6)
    assert t.z == pytest.approx(part["size"][2] + 3.0 + 80.0)           # top + 3 mm, sensor 80 mm lower
    assert t.travel_z >= t.z


def test_no_calibration_no_move(win, plate):
    manifest = json.loads(plate.with_suffix(".json").read_text())
    with pytest.raises(measure.MeasureError, match="Calibrate first"):
        measure.hover_target(manifest, machine_settings.load())
    with pytest.raises(measure.MeasureError, match="Open a plate first"):
        measure.hover_target(None, machine_settings.load())


def test_button_sends_the_head_there(win, plate):
    calibrate(plate)
    win.open_model(plate)
    win.measure.hover_btn.click()
    label, x, y, z = win.server.gotos[-1]
    assert label == "point 1" and win.server.homes[-1] is True             # X/Y homed first
    assert not win.measure.hover_btn.isEnabled()
    msg(win, "goto_done", label="point 1", ok=True, message="")
    assert win.measure.hover_btn.isEnabled() and "3 mm above point 1" in win.measure.status.text()
    win.measure.hover_btn.click()
    assert win.server.homes[-1] is False                                   # already homed
    msg(win, "goto_done", label="point 1", ok=False, message="Going to point 1 failed: no printer")
    assert "no printer" in win.measure.status.text() and win.measure.hover_btn.isEnabled()


def test_button_without_plate_explains(win):
    win.measure.hover_btn.click()
    assert win.server.gotos == [] and "Open a plate first" in win.measure.status.text()


def test_touch_button_creeps_after_hovering_and_reports(win, plate):
    win.server.creeps = []
    win.server.halts = 0
    win.server.creep = lambda fast, mx, *speeds: win.server.creeps.append((fast, mx)) or True
    win.server.halt = lambda: setattr(win.server, "halts", win.server.halts + 1) or True
    calibrate(plate)
    win.open_model(plate)
    win.measure.hover_btn.click()
    msg(win, "goto_done", label="point 1", ok=True, message="")
    win.measure.touch_btn.click()
    assert win.server.creeps == [(1.5, 8.0)] and not win.measure.touch_btn.isEnabled()
    win.stop()                                                     # STOP also stops the creep
    assert win.server.halts == 1
    msg(win, "touch_done", ok=True, status="ok", message="The sensor touches the object.", z=93.21, force_g=6.2)
    assert "touches the object" in win.measure.status.text() and "93.210" in win.measure.status.text()
    assert win.measure.touch_btn.isEnabled()
    win.measure.touch_btn.click()                                  # not hovering any more: all of it slowly
    assert win.server.creeps[-1] == (0.0, 8.0)


def test_graph_shows_the_calibrators_force_stream(win):
    assert win.graph.source() is None
    for g in (0.5, 1.0, 12.0):
        msg(win, "force", g=g)
    assert win.graph.source() == [0.5, 1.0, 12.0]
    msg(win, "bye")
    assert win.graph.source() is None


def test_step_needs_a_first_touch_then_counts_the_indentation(win, plate):
    win.server.creep = lambda fast, mx, *speeds: True
    win.server.steps = []
    win.server.step = lambda mm, g: win.server.steps.append((mm, g)) or True
    win.measure.step_btn.click()
    assert win.server.steps == [] and "Touch the object first" in win.measure.status.text()
    assert win._photo_tag() is None                                 # a photo now is a plain photo

    calibrate(plate)
    win.open_model(plate)
    win.measure.hover_btn.click()
    msg(win, "goto_done", label="point 1", ok=True, message="")
    part = win._hover_target.part_id
    win.measure.touch_btn.click()
    msg(win, "touch_done", ok=True, status="ok", message="The sensor touches the object.", z=93.2, force_g=8.0)
    tag = win._photo_tag()
    assert {k: tag[k] for k in ("object", "depth_mm", "force_g")} == {"object": part, "depth_mm": 0.0, "force_g": 8.0}
    assert tag["force_time_basis"] == "touch_done received" and tag["force_age_s"] < 1.0

    win.measure.step_btn.click()
    assert win.server.steps == [(0.1, 300.0)] and not win.measure.step_btn.isEnabled()
    msg(win, "touch_done", ok=True, status="ok", message="", z=93.1, force_g=18.0)
    msg(win, "force", g=18.4)                                       # live force at the photo moment
    tag = win._photo_tag()
    assert {k: tag[k] for k in ("object", "depth_mm", "force_g")} == \
        {"object": part, "depth_mm": pytest.approx(0.1), "force_g": 18.4}
    win._live_force_at -= 5.0                                       # the force stream stopped 5 s ago
    stale = win._photo_tag()                                        # not labelled with the old 18.4 g
    assert stale["force_g"] != stale["force_g"] and stale["force_stale"] is True    # NaN
    assert "5.0 s old" in stale["force_note"] and "unknown" in stale["force_note"]
    msg(win, "force", g=18.2)                                       # fresh again
    assert win._photo_tag()["force_g"] == 18.2 and "force_stale" not in win._photo_tag()
    assert "indentation 0.100 mm" in win.measure.depth_label.text()

    win.measure.step_btn.click()
    msg(win, "touch_done", ok=False, status="limit", message="Stopped: the force went above 300 g.",
        z=93.05, force_g=301.0)
    assert "above 300 g" in win.measure.status.text() and win._contact["depth_mm"] == pytest.approx(0.15)

    win.measure.hover_btn.click()                                   # another spot: start again
    assert win._photo_tag() is None


def test_next_point_lifts_and_goes_to_point_2(win, plate):
    calibrate(plate)
    win.open_model(plate)
    manifest = json.loads(plate.with_suffix(".json").read_text())
    assert len(manifest["parts"]) >= 2
    assert not win.measure.next_btn.isEnabled()                    # not before point 1
    win.measure.hover_btn.click()
    msg(win, "goto_done", label="point 1", ok=True, message="")
    assert win.measure.next_btn.isEnabled() and "point 2" in win.measure.next_btn.text()
    win.measure.next_btn.click()
    label, x, y, z = win.server.gotos[-1]
    t = measure.hover_target(manifest, machine_settings.load(), part_index=1)
    assert label == "point 2" and (x, y) == pytest.approx((t.x, t.y), abs=1e-3)
    assert z == pytest.approx(t.travel_z, abs=1e-3) and win.server.finals[-1] == pytest.approx(t.z, abs=1e-3)
    assert z >= t.z                                                # up first, then down to 3 mm above
    assert win.server.homes[-1] is False and not win.measure.next_btn.isEnabled()
    msg(win, "goto_done", label="point 2", ok=True, message="")
    assert "above point 2" in win.measure.status.text()
    if len(manifest["parts"]) == 2:
        assert not win.measure.next_btn.isEnabled() and "Last point" in win.measure.next_btn.text()
    win.measure.hover_btn.click()                                  # back to the start
    assert win.server.gotos[-1][0] == "point 1"


def test_approach_settings_are_used_and_remembered(win, plate):
    win.server.creeps = []
    win.server.creep = lambda *a: win.server.creeps.append(a) or True
    settings, manifest = calibrate(plate)
    win.open_model(plate)
    m = win.measure
    m.hover_mm.setValue(5.0)
    m.slow_zone.setValue(2.0)
    m.fast_speed.setValue(3.0)
    m.slow_speed.setValue(0.2)
    assert m.hover_btn.text() == "Hover 5 mm above point 1"
    m.hover_btn.click()
    t = win._hover_target
    assert t.z == pytest.approx(manifest["parts"][0]["size"][2] + 5.0 + 80.0)
    msg(win, "goto_done", label="point 1", ok=True, message="")
    assert "5 mm above point 1" in m.status.text()
    m.touch_btn.click()
    assert win.server.creeps == [(3.0, 10.0, 3.0, 0.2)]       # 5 - 2 mm fast, at most 5 + 5 mm
    m.hover_mm.setValue(1.0)
    win._load_procedure_settings()
    assert m.hover_mm.value() == 1.0 and m.slow_speed.value() == 0.2


def test_waiting_for_a_busy_printer_is_shown(win, plate):
    calibrate(plate)
    win.open_model(plate)
    win.measure.hover_btn.click()
    msg(win, "status", ok=True, message="Waiting to go to point 1: the printer is busy with homing X and Y")
    assert "busy with homing" in win.measure.status.text()


def test_benchmark_surface_finds_disk_maximum_inside_a_sloping_triangle():
    from pathprogrammer.tactile_mnist import Surface

    surface = Surface([[[-3, -3, 0], [3, -3, 6], [0, 5, 3]]])
    assert surface.height((0, 0), 0.75) == pytest.approx(3.75)
    assert surface.height((0, 10), 0.75) is None


@pytest.fixture
def benchmark_plate(tmp_path):
    """Prepare an upright ring, whose center can be covered without being solid."""
    import trimesh

    from slicing import mnist3d, pipeline

    def make(mode="small", height=3.0):
        mesh = trimesh.creation.annulus(r_min=0.004, r_max=0.005, height=0.002, sections=64)
        out = tmp_path / f"{mode}-{height}"
        options = mnist3d.ImportOptions(mode=mode, height=height, xy_size=0.5 if mode == "small" else 2)
        result = pipeline.run(None, out, do_slice=False, mnist_options=options,
                              mnist_rows=[{"id": 8002, "label": 0, "mesh": {"vertices": mesh.vertices,
                                                                            "faces": mesh.faces}}])
        assert len(result["manifests"]) == 1, result["rejected"]
        return out / result["manifests"][0]["model"]

    return make


def test_benchmark_center_and_random_offsets_are_repeatable(win, benchmark_plate):
    from pathprogrammer.tactile_mnist import Acquisition, build_plan

    model = benchmark_plate()
    settings, manifest = calibrate(model)
    centered = build_plan(manifest, model.parent, settings, None, Acquisition())
    assert len(centered.targets) == 1 and not centered.failures
    (center,) = centered.locations
    assert (center.offset_x, center.offset_y, center.nominal_z) == pytest.approx((0, 0, 3))
    random = Acquisition(protocol="random", count=7, seed=76)
    one = build_plan(manifest, model.parent, settings, None, random)
    two = build_plan(manifest, model.parent, settings, None, random)
    assert len(one.targets) == 7 and not one.failures and one.locations == two.locations
    assert all((loc.offset_x**2 + loc.offset_y**2)**0.5 < 11 - random.positioning_mm for loc in one.locations)
    assert len({loc.touch_id for loc in one.locations}) == 7


def test_benchmark_grid_keeps_empty_cells_and_flags_coverage(win, benchmark_plate):
    from pathprogrammer.tactile_mnist import Acquisition, build_plan

    model = benchmark_plate(mode="grid")
    settings, manifest = calibrate(model)
    acq = Acquisition(protocol="grid", rows=3, columns=3)
    plan = build_plan(manifest, model.parent, settings, None, acq)
    assert len(plan.locations) == 9
    assert next(loc for loc in plan.locations if (loc.row, loc.column) == (1, 1)).status == "empty"
    assert len(plan.targets) == 8 and not plan.failures
    coarse = build_plan(manifest, model.parent, settings, None, Acquisition(protocol="grid", rows=1, columns=1))
    assert coarse.coverage and not coarse.targets


def test_benchmark_preflight_checks_cone_fit_against_positioning_uncertainty(win, benchmark_plate):
    from dataclasses import replace

    from pathprogrammer.tactile_mnist import Acquisition, build_plan

    model = benchmark_plate()
    settings, manifest = calibrate(model)
    good = build_plan(manifest, model.parent, settings, None, Acquisition())
    # one cone not quite right: the plan goes on with the other two (no stop), and says so
    x, y, z = settings.calibration.cone_F1
    one_off = replace(settings, calibration=replace(settings.calibration, cone_F1=(x + 5, y, z)))
    plan = build_plan(manifest, model.parent, one_off, None, Acquisition())
    (t,) = plan.targets
    assert "cone 1 left out of the XY fit" in t.source and not plan.failures
    assert (t.x, t.y) == pytest.approx((good.targets[0].x, good.targets[0].y), abs=1e-6)
    # two cones wrong (each along a side of the L, so every pair's distance is off): then it stops
    x3, y3, z3 = settings.calibration.cone_F3
    two_off = replace(settings, calibration=replace(settings.calibration, cone_F1=(x, y + 5, z),
                                                    cone_F3=(x3 + 5, y3, z3)))
    with pytest.raises(measure.MeasureError, match="positioning uncertainty .* even with two cones"):
        build_plan(manifest, model.parent, two_off, None, Acquisition())


def test_the_three_cone_fit_is_rotation_and_shift_only():
    """2026-12-09: no scale (the plate is not scaled); the cones' errors are averaged."""
    from pathprogrammer import calibration
    cal = calibration.CalPoints()
    bed = {"F1": (15, 28), "F2": (185, 28), "F3": (15, 164)}
    head = {"F1": (1.232, 66.699), "F2": (169.665, 67.114), "F3": (0.805, 202.760)}   # F1-F2 1.6 mm short
    for p in calibration.POINTS:
        cal.face[p] = (bed[p][0], -bed[p][1])
        cal.machine[p] = head[p]
    t = calibration.fit(cal)
    assert t.scale == pytest.approx(1.0)
    assert calibration.measured_scale(cal) == pytest.approx(0.9947, abs=1e-4)
    r = calibration.residuals(cal, t)
    assert sum(r.values()) / 3 < 0.7 and r["F3"] < 0.3
