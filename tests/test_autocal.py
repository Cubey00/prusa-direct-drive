"""Automatic calibration: imprint centre from before/after photos, camera scale, two cones."""
import json

import numpy as np
import pytest
from PySide6.QtCore import QTimer

import machine_settings
from pathprogrammer import autocal, measure
from pathprogrammer.ui import auto_calibration as auto_mod
from tests.test_calibration_wizard import FakeServer, fiducials, msg, plate, win   # noqa: F401

W, H = 800, 600
J_TRUE = np.array([[55.0, 9.0], [-7.0, 58.0]])      # px per mm: a slightly turned camera
DISC = (430.0, 285.0, 270.0)                         # the lit sensor window: NOT centred in the frame
YY, XX = np.mgrid[0:H, 0:W]


def frame(rng, at=None, residual=None, dark=False):
    """A noisy frame like the real ones: a bright round window on a dark surround, an imprint (a
    dark spot) at pixel `at`, and what is left of an earlier imprint at `residual` (fading)."""
    lit = ((XX - DISC[0]) ** 2 + (YY - DISC[1]) ** 2) <= DISC[2] ** 2
    img = np.where(lit, 80.0 if dark else 1000.0, 60.0) + rng.normal(0.0, 4.0, (H, W))

    def spot(c, depth):
        return depth * np.exp(-((XX - c[0]) ** 2 + (YY - c[1]) ** 2) / (2 * 18.0 ** 2))
    if at is not None:
        img -= spot(at, 250.0)
    if residual is not None:
        img -= spot(residual, 120.0)
    return img.astype(np.float32)


# ---------------- the pure parts ----------------

def _turned(deg, mirrored=False, scale=50.0):
    """J (px per mm of HEAD move) of a camera that sees the bed from above (or below), turned deg
    counter-clockwise on screen. Image y points down, so seen from above bed +Y is image -y."""
    t = np.radians(deg)
    rot = np.array([[np.cos(t), np.sin(t)], [-np.sin(t), np.cos(t)]])     # ccw on screen (y down)
    view = np.array([[1.0, 0.0], [0.0, 1.0 if mirrored else -1.0]])        # bed -> unturned image
    return -scale * rot @ view                                            # head move = -bed move


@pytest.mark.parametrize("deg", [0.0, 12.5, 90.0, -135.0, 180.0])
@pytest.mark.parametrize("mirrored", [False, True])
def test_camera_orientation_from_j(deg, mirrored):
    o = autocal.orientation(_turned(deg, mirrored))
    assert o["mirrored"] is mirrored
    assert (o["rotation_deg"] - deg + 180) % 360 - 180 == pytest.approx(0.0, abs=0.01)
    assert (o["bed_x_direction_deg"] - deg + 180) % 360 - 180 == pytest.approx(0.0, abs=0.01)
    assert o["mm_per_px"] == pytest.approx(0.02) and o["mm_per_px_bed_y"] == pytest.approx(0.02)


def test_unturned_camera_seen_from_above():
    o = autocal.orientation(_turned(0.0))
    assert (o["bed_x_direction_deg"], o["bed_y_direction_deg"]) == pytest.approx((0.0, 90.0))
    assert np.array(o["bed_to_image_px_per_mm"]) == pytest.approx(np.array([[50.0, 0.0], [0.0, -50.0]]))


def test_imprint_centre_is_found():
    rng = np.random.default_rng(0)
    c = autocal.contact_centre(frame(rng), frame(rng, (512.0, 233.0)))
    assert (c.x, c.y) == pytest.approx((512.0, 233.0), abs=0.6) and c.polarity == -1


def test_sensor_window_centre_is_found():
    d = autocal.sensor_disc(frame(np.random.default_rng(4)))
    assert (d.x, d.y) == pytest.approx(DISC[:2], abs=3) and d.r == pytest.approx(DISC[2], rel=0.05)


def test_a_fading_old_imprint_does_not_pull_the_centre():
    rng = np.random.default_rng(5)
    before = frame(rng, residual=(300.0, 300.0))          # the gel still shows the last touch
    after = frame(rng, at=(500.0, 260.0), residual=(300.0, 300.0))
    after += 0.6 * 120.0 * np.exp(-((XX - 300) ** 2 + (YY - 300) ** 2) / (2 * 18.0 ** 2))   # ... fading
    c = autocal.contact_centre(before, after, polarity=-1)
    assert (c.x, c.y) == pytest.approx((500.0, 260.0), abs=2.0)      # 2 px: ~0.01 mm on the printer


def test_rim_outside_the_window_is_ignored():
    rng = np.random.default_rng(6)
    d = autocal.Disc(*DISC)
    after = frame(rng, at=(450.0, 300.0))
    after[0:40, 0:40] -= 800.0                            # light change in a corner, outside the window
    c = autocal.contact_centre(frame(rng), after, disc=d)
    assert (c.x, c.y) == pytest.approx((450.0, 300.0), abs=1.0)


def test_broyden_learns_the_true_scale():
    j = np.array([[25.0, 0.0], [0.0, 58.0]])              # X scale half the truth, like on the printer
    for dh in ((0.7, 0.1), (-0.4, 0.3), (0.2, -0.5)):
        j = autocal.broyden(j, dh, J_TRUE @ np.array(dh))
    assert j @ np.array([1.0, 0.0]) == pytest.approx(J_TRUE[:, 0], rel=0.2)


def test_broyden_ignores_short_moves_and_wild_photos():
    """On the printer a 0.8 mm move with a noisy imprint centre turned the scale upside down."""
    j = J_TRUE.copy()
    noisy = J_TRUE @ np.array([0.0, -0.77]) + np.array([-20.0, -80.0])
    assert autocal.broyden(j, (0.0, -0.77), noisy, min_mm=1.0) is j
    wild = J_TRUE @ np.array([2.0, 0.0]) + np.array([150.0, -200.0])
    assert autocal.broyden(j, (2.0, 0.0), wild, min_mm=1.0, max_change=0.3) is j
    ok = autocal.broyden(j, (2.0, 0.0), J_TRUE @ np.array([2.0, 0.0]) + 5.0, min_mm=1.0, max_change=0.3)
    assert ok is not j and ok == pytest.approx(J_TRUE, abs=3.0)


def test_no_imprint_is_refused():
    rng = np.random.default_rng(1)
    with pytest.raises(autocal.AutoCalError, match="No imprint"):
        autocal.contact_centre(frame(rng), frame(rng))


def _glow(amp, sigma, at=(330.0, 400.0)):
    """The whole gel a bit brighter (the light changed during the touch): smooth, no rings."""
    return amp * np.exp(-((XX - at[0]) ** 2 + (YY - at[1]) ** 2) / (2 * sigma ** 2))


def _rings(at, amp=25.0):
    """An imprint as on the printer: concentric fine rings around the tip, fading outwards."""
    r = np.hypot(XX - at[0], YY - at[1])
    return amp * np.cos(r / 5.0) * np.exp(-r / 60.0)


def test_an_imprint_with_rings_counts_although_the_light_changed_too():
    """2026-12-07, cone 2: a clear imprint, but the whole gel got brighter during the touch; that
    counted as noise and the contrast read 8 (need 10). The fine rings count as a second measure
    (min_strength forced out of reach here, so only the ring check can let it through)."""
    rng = np.random.default_rng(3)
    before, after = frame(rng), frame(rng) + _glow(40.0, 120.0) + _rings((480.0, 260.0))
    c = autocal.contact_centre(before, after, disc=autocal.Disc(*DISC), min_strength=1e9)
    assert np.hypot(c.x - 480.0, c.y - 260.0) < 10.0


def test_a_smooth_light_change_alone_is_no_imprint():
    rng = np.random.default_rng(4)
    before = frame(rng)
    with pytest.raises(autocal.AutoCalError, match="fine rings"):
        autocal.contact_centre(before, frame(rng) + _glow(40.0, 150.0), disc=autocal.Disc(*DISC),
                               min_strength=1e9)


def test_scale_and_correction_bring_the_imprint_to_the_centre():
    c0 = np.array([300.0, 200.0])
    cx, cy = c0 + J_TRUE[:, 0] * 1.0, c0 + J_TRUE[:, 1] * 1.0
    j = autocal.jacobian(c0, cx, cy, 1.0, 1.0)
    assert j == pytest.approx(J_TRUE)
    centre = autocal.image_centre((H, W))
    d = autocal.correction_mm(j, c0, centre)
    assert c0 + J_TRUE @ np.array(d) == pytest.approx(np.array(centre))


def test_third_cone_from_two_follows_rotation():
    rot = np.radians(1.5)
    k = complex(np.cos(rot), np.sin(rot))
    bed = {"F1": (10, 66), "F2": (190, 66), "F3": (10, 169)}
    head = {n: (complex(*b) * k + complex(3, 40)) for n, b in bed.items()}
    hc = autocal.third_from_two(bed["F1"], (head["F1"].real, head["F1"].imag),
                                bed["F2"], (head["F2"].real, head["F2"].imag), bed["F3"])
    assert hc == pytest.approx((head["F3"].real, head["F3"].imag))


# ---------------- the whole flow, simulated ----------------

class SimPrinter(FakeServer):
    """Answers like the calibrator: goto, creep and step come back at once."""

    def __init__(self, w):
        super().__init__()
        self.w = w
        self.head = None
        self.creeps, self.steps = [], []

    def goto(self, x, y, z, label="", home_xy=False, z_final=None):
        super().goto(x, y, z, label, home_xy, z_final)
        self.head = (x, y)
        QTimer.singleShot(0, lambda: msg(self.w, "goto_done", label=label, ok=True, message=""))
        return True

    lost = ()                 # cones that came loose: the creep finds nothing there
    low = {}                  # cone -> contact Z (it touched the plate below a missing cone)

    def creep(self, fast_mm, max_mm, fast_speed=None, speed=None):
        self.creeps.append((round(fast_mm, 3), round(max_mm, 3), fast_speed, speed))
        cone = self.w.autocal.cone
        if cone in self.lost:
            QTimer.singleShot(0, lambda: msg(self.w, "touch_done", ok=False, status="no_contact",
                                             message="No contact."))
            return True
        z = self.low.get(cone, 85.0)
        QTimer.singleShot(0, lambda: msg(self.w, "touch_done", ok=True, status="ok", message="", z=z,
                                         force_g=12.0))
        return True

    def step(self, mm, stop_g):
        self.steps.append((mm, stop_g))
        QTimer.singleShot(0, lambda: msg(self.w, "touch_done", ok=True, status="ok", message="", z=84.7,
                                         force_g=140.0))
        return True


@pytest.fixture
def sim(win, plate, tmp_path, monkeypatch):
    monkeypatch.setattr(auto_mod, "SETTLE_MS", 0)
    # the copied settings carry the printer's saved camera scale: measure the sim's own (J_TRUE)
    machine_settings.save_values("camera", {"px_per_mm_head": []})
    win.server = SimPrinter(win)
    win.open_model(plate)
    win.photo.settings.setValue("photo_folder", str(tmp_path / "photos"))
    win.photo.feed.connected = True
    rng = np.random.default_rng(3)
    centre = np.array(DISC[:2])                  # the target: the centre of the sensor window
    truth = {}
    last = {"spot": None}

    def grab(tag):
        head = np.array(win.server.head)
        if tag[1] == "before":                   # the gel still shows the previous imprint, fading
            img = frame(rng, residual=last["spot"])
        else:                                    # the tip's imprint, where the cone really is
            spot = centre - J_TRUE @ (np.array(truth[win.autocal.cone]) - head)
            img = frame(rng, spot, residual=last["spot"])
            last["spot"] = spot
        QTimer.singleShot(0, lambda: win.photo.frameGrabbed.emit(tag, img))
        return True
    win.photo.grab = grab
    return win, truth, fiducials(plate)


def run(w, qtbot, cones=("F1", "F2")):
    a, b = w.left.auto_cone_a, w.left.auto_cone_b
    a.setCurrentIndex(a.findData(cones[0]))
    b.setCurrentIndex(b.findData(cones[1]))
    w.left.auto_two_btn.click()
    qtbot.waitUntil(lambda: not w.autocal.active, timeout=20000)


def test_two_cones_are_centred_and_saved(sim, qtbot):
    w, truth, fids = sim
    # predicted from the settings' offset (0, -40): head = bed + (0, 40); the plate lies a bit off
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    s = machine_settings.load()
    for p in ("F1", "F2"):
        assert s.calibration.cone_position(p)[:2] == pytest.approx(truth[p], abs=0.05)
    assert s.calibration.cone_position("F3") is None
    assert w.server.homes[0] is True and not any(w.server.homes[1:])    # X/Y homed once, at the start
    assert all(c[2] == auto_mod.FAST_SPEED and c[3] == auto_mod.SLOW_SPEED for c in w.server.creeps)
    assert w.server.steps and all(s_ == (auto_mod.PRESS_MM, auto_mod.PRESS_G) for s_ in w.server.steps)
    # Measure uses the two saved cones (the third follows)
    manifest = json.loads(w.model_path.with_suffix(".json").read_text())
    pts, source = measure.machine_points(None, s, manifest)
    assert "cones 1 and 2" in source and set(pts) == {"F1", "F2", "F3"}
    # a record of every touch
    folder = w.autocal.folder
    log = json.loads((folder / "autocal.json").read_text())
    assert np.array(log["camera_px_per_mm"]) == pytest.approx(J_TRUE, rel=0.25)
    # the camera orientation is kept with the settings, for the records of later Measure runs
    assert np.array(s.camera.px_per_mm_head) == pytest.approx(J_TRUE, rel=0.25)
    assert s.camera.orientation_source == str(folder) and s.camera.orientation_measured_at == log["start"]
    assert log["camera_orientation"]["mirrored"] == autocal.orientation(J_TRUE)["mirrored"]
    assert "Camera orientation saved" in w.left.auto_status.text()
    assert log["target_px"] == pytest.approx(list(DISC[:2]), abs=3)          # aimed at the window centre
    assert list(folder.glob("*_difference.png")) and w.left.auto_btn.isEnabled()
    assert (folder / "calibration cone 1, try 1.png").exists() and (folder / "calibration cone 2, try 1.png").exists()


def test_a_cone_just_out_of_reach_is_computed_from_the_photo(sim, qtbot):
    w, truth, fids = sim
    machine_settings.save_values("calibration", {"cone_F1": [-2.0, fids["F1"]["y"] + 40, 85.0]})
    truth["F1"] = (-2.17, fids["F1"]["y"] + 40)                 # 0.17 mm past the head's travel
    truth["F2"] = (truth["F1"][0] + fids["F2"]["x"] - fids["F1"]["x"] + 0.05, fids["F2"]["y"] + 40)
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    assert machine_settings.load().calibration.cone_position("F1")[0] == pytest.approx(-2.17, abs=0.05)
    assert min(g[1] for g in w.server.gotos) >= -2.0             # never sent past the travel


def test_a_cone_well_out_of_reach_is_still_saved(sim, qtbot, monkeypatch):
    """The lower sensor head: cone 1 lies ~5 mm past X -2 on the printer (the run that said 'done but
    not saved': the limit was 2 mm). 2.2 mm here, with 1 mm scale steps: the simulated camera window
    is much smaller than the real one, so the imprint would leave it."""
    w, truth, fids = sim
    monkeypatch.setattr(auto_mod, "SCALE_STEP_MM", 1.0)
    machine_settings.save_values("calibration", {"cone_F1": [-2.0, fids["F1"]["y"] + 40, 85.0]})
    truth["F1"] = (-4.2, fids["F1"]["y"] + 40 - 0.3)
    truth["F2"] = (truth["F1"][0] + fids["F2"]["x"] - fids["F1"]["x"] + 0.1,
                   truth["F1"][1] + fids["F2"]["y"] - fids["F1"]["y"] + 0.2)
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    assert "out of the head's reach" in w.left.auto_status.text()
    assert machine_settings.load().calibration.cone_position("F1")[:2] == pytest.approx(truth["F1"], abs=0.1)
    assert min(g[1] for g in w.server.gotos) >= -2.0
    f1_touches = [t for t in json.loads((w.autocal.folder / "autocal.json").read_text())["touches"]
                  if t["cone"] == "F1"]
    assert len(f1_touches) <= 5            # 3 scale touches + at most 2: no retouching against the stop


def test_touches_used_up_keep_the_best_estimate(sim, qtbot, monkeypatch):
    """Not perfectly centred is no reason to throw the run away."""
    w, truth, fids = sim
    monkeypatch.setattr(auto_mod, "TOL_MM", 1e-6)          # never 'centred'
    monkeypatch.setattr(auto_mod, "MAX_TOUCHES", 2)
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    run(w, qtbot)
    text = w.left.auto_status.text()
    assert "successful" in text and "best estimate" in text, text
    s = machine_settings.load()
    for p in ("F1", "F2"):
        assert s.calibration.cone_position(p)[:2] == pytest.approx(truth[p], abs=0.1)


def test_a_retouch_without_imprint_keeps_the_earlier_estimate(sim, qtbot, monkeypatch):
    """The gel gets tired: a later touch of a cone without a clear imprint uses the earlier one."""
    w, truth, fids = sim
    monkeypatch.setattr(auto_mod, "TOL_MM", 1e-6)          # keeps retouching cone 1
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    grab = w.photo.grab
    afters = {"n": 0}

    def tired(tag):
        if tag[1] == "after":
            afters["n"] += 1
            if afters["n"] == 5:                             # cone 1, second touch after the scale
                QTimer.singleShot(0, lambda: w.photo.frameGrabbed.emit(tag, frame(np.random.default_rng(9))))
                return True
        return grab(tag)
    w.photo.grab = tired
    run(w, qtbot)
    text = w.left.auto_status.text()
    assert "successful" in text and "best estimate" in text, text
    assert machine_settings.load().calibration.cone_position("F1")[:2] == pytest.approx(truth["F1"], abs=0.1)


def test_a_touch_without_imprint_searches_further_down_first(sim, qtbot):
    """2026-12-08: a false contact 3 mm above cone 2's tip (filament on the nozzle, Z zero off), the
    press felt nothing and the cone was skipped. Now the bed creeps up to DEEPER_MM further first."""
    w, truth, fids = sim
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    grab = w.photo.grab
    afters = {"n": 0}

    def false_contact(tag):
        if tag[1] == "after":
            afters["n"] += 1
            if afters["n"] == 1:                             # the first touch hit something else
                QTimer.singleShot(0, lambda: w.photo.frameGrabbed.emit(tag, frame(np.random.default_rng(9))))
                return True
        return grab(tag)
    w.photo.grab = false_contact
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    deeper = (0.0, auto_mod.DEEPER_MM, auto_mod.SLOW_SPEED, auto_mod.SLOW_SPEED)
    assert w.server.creeps.count(deeper) == 1
    log = json.loads((w.autocal.folder / "autocal.json").read_text())
    assert len(log["deeper_searches"]) == 1 and log["deeper_searches"][0]["cone"] == "F1"
    assert not log.get("skipped")
    assert machine_settings.load().calibration.cone_position("F1")[:2] == pytest.approx(truth["F1"], abs=0.1)


def test_nothing_further_down_either_skips_the_cone(sim, qtbot):
    w, truth, fids = sim
    w.photo.grab = lambda tag: (QTimer.singleShot(0, lambda: w.photo.frameGrabbed.emit(
        tag, frame(np.random.default_rng(9)))), True)[1]
    creep = w.server.creep

    def nothing_deeper(fast_mm, max_mm, fast_speed=None, speed=None):
        if fast_mm == 0.0 and max_mm == auto_mod.DEEPER_MM:
            w.server.creeps.append((fast_mm, max_mm, fast_speed, speed))
            QTimer.singleShot(0, lambda: msg(w, "touch_done", ok=False, status="no_contact", message="No contact."))
            return True
        return creep(fast_mm, max_mm, fast_speed, speed)
    w.server.creep = nothing_deeper
    run(w, qtbot)
    text = w.left.auto_status.text()
    assert "successful" not in text and "further down" in text, text


def test_a_lost_camera_is_waited_for_not_a_reason_to_stop(sim, qtbot, monkeypatch):
    """2026-12-08: the camera dropped out and the whole run stopped. Now it waits and notifies."""
    w, truth, fids = sim
    _all_three_truth(truth, fids)
    sent = []
    monkeypatch.setattr(w.notifier, "configured", lambda: True)
    monkeypatch.setattr(w.notifier, "send", lambda text, title, priority=3, tags=(): sent.append(title) or True)
    grab = w.photo.grab
    gone = {"n": 0}

    def unplugged(tag):
        if gone["n"] == 0 and tag[1] == "after":         # the first AFTER photo: the cable comes loose
            gone["n"] = 1
            w.photo.feed.connected = False
            return False
        return grab(tag)
    w.photo.grab = unplugged
    w.left.auto_btn.click()
    qtbot.waitUntil(lambda: gone["n"] == 1, timeout=10000)
    qtbot.wait(100)
    assert w.autocal.active and "Camera disconnected" in w.measure.status.text()
    assert sent == ["Camera disconnected"]
    w.photo.feed.connected = True                       # plugged in again: the feed says so
    w.photo.stateChanged.emit(True, "Camera connected")
    qtbot.waitUntil(lambda: not w.autocal.active, timeout=30000)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    assert sent == ["Camera disconnected", "Camera back"]


def test_no_imprint_stops_with_a_reason(sim, qtbot):
    w, truth, fids = sim
    w.photo.grab = lambda tag: (QTimer.singleShot(0, lambda: w.photo.frameGrabbed.emit(
        tag, frame(np.random.default_rng(9)))), True)[1]
    run(w, qtbot)
    assert "No imprint" in w.left.auto_status.text() and w.left.auto_btn.isEnabled()


def test_no_led_question_but_an_error_without_an_imprint(sim, qtbot):
    """A dull photo is no reason to stop (no LED question), but no recognisable imprint is."""
    w, truth, fids = sim
    w.photo.grab = lambda tag: (QTimer.singleShot(0, lambda: w.photo.frameGrabbed.emit(
        tag, frame(np.random.default_rng(9), dark=True))), True)[1]
    run(w, qtbot)
    text = w.left.auto_status.text()
    assert "LED light on?" not in text and "No imprint" in text and w.left.auto_btn.isEnabled()
    assert (w.autocal.folder / "00_first_before.png").exists()


def test_no_window_found_aims_at_the_frame_centre():
    """Without a window in the photo the target is the centre of the frame."""
    flat = np.full((H, W), 500.0, np.float32)
    assert autocal.sensor_disc(flat) is None
    assert autocal.image_centre(flat.shape) == ((W - 1) / 2, (H - 1) / 2)


def test_second_cone_is_predicted_from_the_first(sim, qtbot):
    """Only cone 2 saved; the sensor offset in the settings is a bad guess (12 mm off in X, like on
    the printer). Cone 1 must be found from cone 2 + their distance on the plate."""
    w, truth, fids = sim
    shift = (12.2, -0.6)
    truth["F2"] = (fids["F2"]["x"] - shift[0], fids["F2"]["y"] + 40 + shift[1])
    truth["F1"] = (fids["F1"]["x"] - shift[0] + 0.1, fids["F1"]["y"] + 40 + shift[1])
    machine_settings.save_values("calibration", {"cone_F2": [truth["F2"][0] + 0.3, truth["F2"][1] - 0.2, 85.0]})
    run(w, qtbot, cones=("F1", "F2"))                     # chosen in this order: F2 (saved) goes first
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    s = machine_settings.load()
    assert s.calibration.cone_position("F1")[:2] == pytest.approx(truth["F1"], abs=0.1)
    first_f1 = next(g for g in w.server.gotos if g[0] == "auto F1")
    assert first_f1[1:3] == pytest.approx((max(truth["F1"][0] - 0.1, -2.0), truth["F1"][1]), abs=0.6)


def test_needs_a_camera(win, plate):
    win.open_model(plate)
    win.left.auto_btn.click()
    assert "No camera" in win.left.auto_status.text() and not win.autocal.active


def test_predict_cone_from_a_known_one():
    from pathprogrammer import calibration
    fids = {"F1": {"x": 10, "y": 66, "z": 5}, "F2": {"x": 190, "y": 66, "z": 5}, "F3": {"x": 10, "y": 169, "z": 5}}
    pos, ref = calibration.predict_cone("F3", fids, {"F2": (177.83, 106.65, 67.15), "F1": None})
    assert ref == "F2" and pos == pytest.approx((-2.17, 209.65, 67.15))
    assert calibration.predict_cone("F1", fids, {}) == (None, None)


def test_cones_1_and_3_start_from_saved_cone_2(sim, qtbot):
    """Cones 1 and 3 chosen, only cone 2 saved and the offset guess 12 mm off: both are predicted
    from cone 2, so the first touch already lands on them."""
    w, truth, fids = sim
    shift = (12.0, -0.6)
    f2 = (fids["F2"]["x"] - shift[0], fids["F2"]["y"] + 40 + shift[1])
    machine_settings.save_values("calibration", {"cone_F2": [f2[0], f2[1], 85.0]})
    for p in ("F1", "F3"):
        truth[p] = (f2[0] + fids[p]["x"] - fids["F2"]["x"] + 0.15, f2[1] + fids[p]["y"] - fids["F2"]["y"] - 0.1)
    run(w, qtbot, cones=("F1", "F3"))
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    first_f1 = next(g for g in w.server.gotos if g[0] == "auto F1")
    assert first_f1[1:3] == pytest.approx((f2[0] + fids["F1"]["x"] - fids["F2"]["x"],
                                           f2[1] + fids["F1"]["y"] - fids["F2"]["y"]), abs=0.01)


def test_star_shaped_imprint_gives_its_centre_not_its_brightest_lobe():
    """On the printer a touch can leave a star of four lobes (stress in the gel). The contact is the
    centre of the star, not its brightest lobe (that once sent the head 8 mm the wrong way)."""
    rng = np.random.default_rng(7)
    before = frame(rng)
    after = before + rng.normal(0.0, 4.0, (H, W))
    centre = (470.0, 300.0)
    for (dx, dy), amp in (((45, 0), 300.0), ((-45, 0), 240.0), ((0, 45), -250.0), ((0, -45), -230.0)):
        after += amp * np.exp(-((XX - centre[0] - dx) ** 2 + (YY - centre[1] - dy) ** 2) / (2 * 16.0 ** 2))
    c = autocal.contact_centre(before, after.astype(np.float32), disc=autocal.Disc(*DISC))
    assert np.hypot(c.x - centre[0], c.y - centre[1]) < 10          # the old detector: ~45 px off


def test_all_three_cones_are_measured_and_saved(sim, qtbot):
    """'Calibrate': every cone touched and centred, all three saved (the Tactile MNIST bed plane only
    accepts measured cone tips)."""
    from pathprogrammer import tactile_mnist
    w, truth, fids = sim
    for p, (dx, dy) in {"F1": (0.42, -0.31), "F2": (0.35, -0.12), "F3": (0.30, -0.40)}.items():
        truth[p] = (fids[p]["x"] + dx, fids[p]["y"] + 40 + dy)
    assert not w.left.more_box.is_expanded()              # everything else is folded away
    w.left.auto_btn.click()                               # the one visible button: all three cones
    qtbot.waitUntil(lambda: not w.autocal.active, timeout=30000)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    s = machine_settings.load()
    for p in ("F1", "F2", "F3"):
        assert s.calibration.cone_position(p)[:2] == pytest.approx(truth[p], abs=0.05)
    assert {g[0] for g in w.server.gotos} >= {"auto F1", "auto F2", "auto F3"}
    manifest = json.loads(w.model_path.with_suffix(".json").read_text())
    assert measure.machine_points(None, s, manifest)[1] == "saved cone positions"
    tactile_mnist._bed_plane(manifest, s)                 # no "Calibrate all three cones" any more


def test_scale_check_refuses_the_misread_scale_from_the_printer():
    """2026-12-03: one misread photo gave two nearly parallel 500 px/mm columns; the head went 73 mm away."""
    assert "same direction" in autocal.scale_problem([[-361.4, -318.7], [-354.3, -331.1]])
    assert autocal.scale_problem([[-29.0, 165.2], [123.3, -19.0]]) is None          # a good printer run
    assert autocal.scale_problem(J_TRUE) is None


def test_a_misread_photo_never_sends_the_head_across_the_bed(sim, qtbot):
    """A light change at the frame edge on the first touch: the scale is refused and measured again,
    and the head never leaves the cone's neighbourhood."""
    w, truth, fids = sim
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    grab = w.photo.grab
    afters = {"n": 0}

    def edge_glare(tag):
        if tag[1] == "after":
            afters["n"] += 1
            if afters["n"] == 1:                     # the first scale touch: a spot far off-centre
                img = frame(np.random.default_rng(11), at=(DISC[0] + 250.0, DISC[1] - 20.0))
                QTimer.singleShot(0, lambda: w.photo.frameGrabbed.emit(tag, img))
                return True
        return grab(tag)
    w.photo.grab = edge_glare
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    log = json.loads((w.autocal.folder / "autocal.json").read_text())
    assert len(log["camera_scale_tries"]) == 2                       # refused once, measured again
    for label, x, y, *_ in w.server.gotos:
        cone = label.split()[-1]
        assert np.hypot(x - truth[cone][0], y - truth[cone][1]) < auto_mod.SEARCH_MM + 1
    s = machine_settings.load()
    for p in ("F1", "F2"):
        assert s.calibration.cone_position(p)[:2] == pytest.approx(truth[p], abs=0.1)


def test_a_saved_camera_scale_skips_the_scale_touches(sim, qtbot):
    w, truth, fids = sim
    machine_settings.save_values("camera", {"px_per_mm_head": J_TRUE.tolist()})
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    log = json.loads((w.autocal.folder / "autocal.json").read_text())
    assert log["camera_scale"] == "saved" and "camera_scale_tries" not in log
    assert len([t for t in log["touches"] if t["cone"] == "F1"]) <= 3


def test_a_photo_far_from_the_expected_cone_is_touched_again_not_followed(sim, qtbot):
    w, truth, fids = sim
    machine_settings.save_values("camera", {"px_per_mm_head": J_TRUE.tolist()})
    truth["F1"] = (fids["F1"]["x"] + 0.42, fids["F1"]["y"] + 40 - 0.31)
    truth["F2"] = (fids["F2"]["x"] + 0.35, fids["F2"]["y"] + 40 - 0.12)
    grab = w.photo.grab
    afters = {"n": 0}

    def bogus(tag):
        if tag[1] == "after":
            afters["n"] += 1
            if afters["n"] == 1:
                # the photo seems to say 'the cone is 12 mm away' (a bigger camera scale than real)
                w.autocal.j = J_TRUE / 4
        return grab(tag)
    w.photo.grab = bogus
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    for label, x, y, *_ in w.server.gotos:
        cone = label.split()[-1]
        assert np.hypot(x - truth[cone][0], y - truth[cone][1]) < auto_mod.SEARCH_MM + 1


def test_a_saved_cone_is_shifted_by_what_the_first_cone_showed(sim, qtbot):
    """2026-12-03: the plate lay 3 mm off; cone 1 was found there, but cone 2 was first touched at its
    saved position, 4 mm off centre. Now cone 2 starts at its saved position plus that shift."""
    w, truth, fids = sim
    machine_settings.save_values("camera", {"px_per_mm_head": J_TRUE.tolist()})
    for p in ("F1", "F2"):
        truth[p] = (fids[p]["x"] + 0.2, fids[p]["y"] + 40 + 0.1)
    machine_settings.save_values("calibration", {
        f"cone_{p}": [truth[p][0] - 3.0, truth[p][1] - 3.0, 85.0] for p in ("F1", "F2")})
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    first_f2 = next(g for g in w.server.gotos if g[0].endswith("F2"))
    assert np.hypot(first_f2[1] - truth["F2"][0], first_f2[2] - truth["F2"][1]) < 0.6
    log = json.loads((w.autocal.folder / "autocal.json").read_text())
    assert log["shift_applied_mm"]["F2"] == pytest.approx([3.0, 3.0], abs=0.6)


def test_an_imprint_that_does_not_move_with_the_head_is_not_followed(sim, qtbot):
    """2026-12-03: cone 2's second photo showed no imprint, and a light change at the window edge (at
    the same pixel as the first imprint) was followed 3 mm further away from the cone."""
    w, truth, fids = sim
    machine_settings.save_values("camera", {"px_per_mm_head": J_TRUE.tolist()})
    truth["F1"] = (fids["F1"]["x"] + 2.5, fids["F1"]["y"] + 40 + 1.5)
    truth["F2"] = (fids["F2"]["x"] + 2.5, fids["F2"]["y"] + 40 + 1.5)
    grab = w.photo.grab
    state = {"afters": 0, "first_head": None}

    def stuck(tag):
        if tag[1] == "after":
            state["afters"] += 1
            if state["afters"] == 1:
                state["first_head"] = w.server.head
            elif state["afters"] == 2:            # the same picture as the first touch
                head, w.server.head = w.server.head, state["first_head"]
                try:
                    return grab(tag)
                finally:
                    w.server.head = head
        return grab(tag)
    w.photo.grab = stuck
    run(w, qtbot)
    assert "successful" in w.left.auto_status.text(), w.left.auto_status.text()
    log = json.loads((w.autocal.folder / "autocal.json").read_text())
    assert log["touches"][1].get("rejected") == "the imprint did not move with the head"
    s = machine_settings.load()
    assert s.calibration.cone_position("F1")[:2] == pytest.approx(truth["F1"], abs=0.1)


# ---------------- a cone that came loose from the plate ----------------

def _all_three_truth(truth, fids):
    for p, (dx, dy) in {"F1": (0.42, -0.31), "F2": (0.35, -0.12), "F3": (0.30, -0.40)}.items():
        truth[p] = (fids[p]["x"] + dx, fids[p]["y"] + 40 + dy)


def _calibrate_all(w, qtbot):
    w.left.auto_btn.click()
    qtbot.waitUntil(lambda: not w.autocal.active, timeout=30000)
    return w.left.auto_status.text()


def test_a_lost_cone_is_skipped_and_the_other_two_calibrate(sim, qtbot):
    """A cone can come loose from the plate: no contact there is no reason to stop, two are enough."""
    w, truth, fids = sim
    _all_three_truth(truth, fids)
    w.server.lost = ("F2",)
    text = _calibrate_all(w, qtbot)
    assert "successful" in text and "Cone 2 skipped" in text and "no cone under the sensor" in text, text
    s = machine_settings.load()
    for p in ("F1", "F3"):
        assert s.calibration.cone_position(p)[:2] == pytest.approx(truth[p], abs=0.05)
    assert s.calibration.cone_position("F2") is None               # not measured: follows from the two
    assert "no cone" in json.loads((w.autocal.folder / "autocal.json").read_text())["skipped"]["F2"]
    manifest = json.loads(w.model_path.with_suffix(".json").read_text())
    assert set(measure.machine_points(None, s, manifest)[0]) == {"F1", "F2", "F3"}


def test_the_last_cone_lost_finishes_with_the_other_two(sim, qtbot):
    """2026-12-08: the skipped cone was the last in the queue and the run hung."""
    w, truth, fids = sim
    _all_three_truth(truth, fids)
    w.server.lost = ("F3",)                                         # no saved cones: F3 goes last
    text = _calibrate_all(w, qtbot)
    assert "successful" in text and "Cone 3 skipped" in text, text
    assert machine_settings.load().calibration.cone_position("F3") is None


def test_touching_the_plate_far_below_the_tip_counts_as_a_lost_cone(sim, qtbot):
    w, truth, fids = sim
    _all_three_truth(truth, fids)
    w.server.low = {"F2": 85.0 - auto_mod.CONE_LOW_MM - 1.0}        # the plate, not the tip
    text = _calibrate_all(w, qtbot)
    assert "successful" in text and "Cone 2 skipped" in text and "below the expected tip" in text, text
    assert machine_settings.load().calibration.cone_position("F2") is None


def test_a_two_cone_run_takes_the_third_cone_when_one_is_lost(sim, qtbot):
    w, truth, fids = sim
    _all_three_truth(truth, fids)
    w.server.lost = ("F2",)
    run(w, qtbot, cones=("F1", "F2"))
    text = w.left.auto_status.text()
    assert "successful" in text and "Cone 2 skipped" in text, text
    s = machine_settings.load()
    for p in ("F1", "F3"):
        assert s.calibration.cone_position(p)[:2] == pytest.approx(truth[p], abs=0.05)


def test_fewer_than_two_cones_stops(sim, qtbot):
    w, truth, fids = sim
    _all_three_truth(truth, fids)
    w.server.lost = ("F2", "F3")
    text = _calibrate_all(w, qtbot)
    assert "stopped" in text and "fewer than 2 cones" in text and "cone 2" in text and "cone 3" in text, text
    assert w.left.auto_btn.isEnabled()
