"""Automatic calibration: find two (or all three) cones with touches and photos, no jogging by hand.

Per cone (driven through the calibrator over IPC, photos from the Photo control camera):
  1. To the cone: bed to the travel height, then X/Y (homed before the first cone), then down to
     HOVER_MM above where the tip is expected (the saved cone position, else the sensor offset).
  2. Photo BEFORE, the sensor in the air.
  3. Bed up quite fast until the load cell feels the tip (creep with high speeds: Z accuracy matters
     little here), then PRESS_MM deeper so the tip leaves a clear imprint in the gel.
  4. Photo AFTER. The difference shows the imprint; its centre against the image centre gives the
     head correction (autocal.contact_centre / correction_mm). No imprint: once per touch the bed
     creeps up to DEEPER_MM further (the contact may have been something else), presses, photographs.
  5. Lift to RETOUCH_HOVER_MM, move by the correction, touch again, until the cone is in the centre
     within TOL_MM (at most MAX_TOUCHES touches). A centre the head can't reach (the spacer blocks)
     is computed from the last photo instead. Not perfect is fine: when the touches run out, or a
     retouch leaves no clear imprint, the best estimate so far counts if it was within ACCEPT_MM.
The camera scale (pixels per mm, and how the image is turned) is measured on the first cone with
two extra touches SCALE_STEP_MM apart in X and in Y.
With two cones the plate is known (shift and rotation; the third cone follows from them for this
session and is saved empty); with all three ("All three cones") every cone is measured and all three
are saved, which the Tactile MNIST bed plane needs (it only accepts measured cone tips). The head
positions and the sensor offset (averaged over the measured cones) are saved in machine_settings.toml
as by the manual calibration, so Measure uses them. Every photo, difference image and a log go into <photo folder>/autocal_<date_time>/.
"""
import json
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

import machine_settings
from .. import autocal, calibration

HOVER_MM = 5.0            # above the expected tip before the first touch of a cone
RETOUCH_HOVER_MM = 1.5    # above the contact height found, for the next touches of that cone
SAFE_MM = 1.0             # the last part of the approach, slow with the sensitive detection
FAST_SPEED = 3.0          # mm/s over the known-free part
SLOW_SPEED = 0.5          # mm/s near the tip: quick, Z accuracy is not important here
PRESS_MM = 0.3            # deeper after the contact, for a clear imprint
PRESS_G = 150.0           # ...but stop at this force
DEEPER_MM = 1.5           # a touch without an imprint: search this much further down once (2026-12-08
                          # a false contact 3 mm above cone 2's tip, then the press felt no cone)
# The saved position is the head position PLUS the correction the last photo gives, so the head
# need not stand exactly on the centre: the result's error is about the scale's error times the
# remaining correction (~10 % of 0.5 mm = 0.05 mm).
TOL_MM = 0.3              # centred enough when the correction is smaller than this (0.5 until 2026-12-09: the
                          # Tactile MNIST fit check allows 0.3 mm per cone; 0.1 costs touches)
ACCEPT_MM = 2.0           # no centred touch (touches used up, or no imprint any more): the best estimate
                          # of the cone still counts when its correction was below this, with a note
MAX_TOUCHES = 12          # touches per cone (scale touches not counted); then the best estimate counts
                          # (6 until 2026-12-09: stopping costs the user far more than a few touches)
DAMP = 0.85               # move this part of the computed correction: no overshoot, no swinging
SCALE_STEP_MM = 2.0       # head shift for measuring the camera scale (1 mm: the ~0.5 mm noise of the
                          # imprint centre gave scales 50 % apart between runs)
MAX_STEP_MM = 3.0         # one correction move is at most this long (a longer one: a misread photo)
SEARCH_MM = 8.0           # the cone lies within this of where it was expected (saved or predicted);
SEARCH_GUESS_MM = 20.0    # ...or of this when only the sensor offset (a guess) predicted it
BROYDEN_MIN_MM = 1.0      # refine the scale only from moves at least this long...
BROYDEN_MAX_CHANGE = 0.3  # ...that change it by at most this part (else the photo was bad)
STILL_MIN_MM = 1.0        # after a head move of at least this, the imprint must move along...
STILL_PART = 0.3          # ...at least this part of what the scale predicts (else: not the imprint)
SETTLE_MS = 400           # bed standing still before a photo
ANSWER_MS = 120000        # no answer from the calibrator within this: stop
CONE_LOW_MM = 3.0         # a contact this far below the expected tip is the plate: the cone is gone
MIN_CONES = 2             # a lost cone is skipped; the calibration needs at least this many
LABEL = "auto "           # goto labels: "auto F2"


class AutoCalibration(QObject):
    statusChanged = Signal(str, str)      # text, level (info / busy / ok / error)
    finished = Signal(bool)

    def __init__(self, main, parent=None):
        super().__init__(parent or main)
        self.main = main
        self.active = False
        self._token = 0

    # ---------------- start / stop ----------------
    def start(self, cones):
        """Calibrate on two cones (names like "F1", "F2"), or on all three."""
        if self.active:
            return
        m = self.main
        cones = [c for c in cones if c in calibration.POINTS]
        if len(set(cones)) != len(cones) or len(cones) not in (2, 3):
            return self._say("Choose two different cones, or all three.", "error")
        if not m.photo.feed.connected:
            return self._say("No camera connected: the automatic calibration works with photos.", "error")
        manifest = calibration.manifest_for(m.model_path) if m.model_path else None
        if not manifest:
            return self._say("Open a plate first (Print plates): the cones are on the plate.", "error")
        self.settings = machine_settings.load()
        self.fids = {f["name"]: f for f in manifest["fiducials"]}
        tallest = max([f["z"] for f in manifest["fiducials"]] + [p["size"][2] for p in manifest["parts"]])
        self.travel_z = tallest + self.settings.sensor.hover_clearance - self.settings.sensor.offset[2]
        # a cone with a saved position first: the other one is then predicted from it
        self._tries = {}
        self.queue = sorted(cones, key=lambda c: self._saved(c) is None)
        # a cone can come loose from the plate: then it is skipped, and a two-cone run tries the
        # cone it left out instead
        self.spare = [c for c in calibration.POINTS if c in self.fids and c not in cones]
        self.skipped = {}                 # cone -> why it was skipped
        self.results = {}                 # cone -> dict(x, y, z, touches, reached)
        self.j = None                     # pixels per mm of head movement (2x2)
        self.j0 = None                    # ...as measured on the first cone (J is refined later)
        self.scale_tries = 0
        saved_j = self.settings.camera.px_per_mm_head
        if saved_j and autocal.scale_problem(saved_j) is None:
            # the scale of the last good run: no scale touches, and nothing to misread there
            self.j, self.j0 = np.array(saved_j, float), np.array(saved_j, float)
            self.log_scale = "saved"
        else:
            self.log_scale = "measured"
        self.disc = None                  # the sensor window in the photos (its centre = the target)
        self.centre = None
        self.polarity = None              # does an imprint brighten (+1) or darken (-1) the image
        start = datetime.now()
        self.folder = Path(m.photo.folder()) / f"autocal_{start:%Y-%m-%d_%H-%M-%S}"
        self.log = {"start": start.isoformat(timespec="seconds"), "cones": cones, "touches": [],
                    "camera_scale": self.log_scale}
        self.first_goto = True
        self.phase = "start"
        self.wait_hello = False
        self.active = True
        if m.server.is_running():
            self._next_cone()
        else:
            self.wait_hello = True
            m.open_calibrator()
            self._say("Automatic calibration: starting the printer connection...", "busy")

    def abort(self, text="Stopped."):
        if not self.active:
            return
        self._end(False, f"Automatic calibration {text[0].lower() + text[1:]}", "error")

    def _end(self, ok, text, level):
        self.active = False
        self._token += 1
        self._write_log(text)
        self._say(text, level)
        self.finished.emit(ok)

    def _say(self, text, level="info"):
        self.statusChanged.emit(text, level)

    def _arm(self, ms=ANSWER_MS):
        self._token += 1
        token = self._token
        QTimer.singleShot(ms, self, lambda: self._timed_out(token))

    def _timed_out(self, token):
        if self.active and token == self._token and self.phase.startswith("photo_")                 and not self.main.camera_connected():
            # the camera dropped out while a frame was asked for: it stays queued; wait for the camera
            return self.main.wait_for_camera("the automatic calibration", lambda: self._arm(20000),
                                             lambda: self.active and self.phase.startswith("photo_"))
        if self.active and token == self._token:
            self._end(False, "Automatic calibration stopped: no answer from the printer (is it on, is "
                             "the USB cable in?).", "error")

    # ---------------- per cone ----------------
    def _saved(self, name):
        """The saved head position on this cone, moved to where the cone lies on THIS plate (a
        plate sliced with another layout has it elsewhere)."""
        return self.settings.calibration.cone_position(name, bed=machine_settings.cone_bed(self.fids, name))

    def _expected(self, name):
        """(x, y, contact z) where the sensor should meet this cone's tip: the saved position, moved
        by how far the cones measured in this run lay from their saved positions (the plate or the
        head shifted: on 2026-12-03 cone 1 lay 3 mm off and the saved cone 2 was touched 4 mm off
        centre); else from a cone measured in this run plus the distance between the two on the
        plate, else from the sensor offset (a guess until it has been measured)."""
        self.search_mm = SEARCH_MM
        pos = self._saved(name)
        if pos:
            shifts = [(r["x"] - s[0], r["y"] - s[1]) for p, r in self.results.items()
                      if (s := self._saved(p))]
            if shifts:
                sx, sy = np.mean(shifts, axis=0)
                self.log.setdefault("shift_applied_mm", {})[name] = [round(float(sx), 3), round(float(sy), 3)]
                return pos[0] + float(sx), pos[1] + float(sy), pos[2]
            return pos
        known = {p: self._saved(p) for p in calibration.POINTS}
        known.update({p: (r["x"], r["y"], r["z"]) for p, r in self.results.items()})   # this run first
        pred, _ = calibration.predict_cone(name, self.fids, known,
                                           prefer=tuple(self.results) + ("F2", "F1", "F3"))
        if pred:
            return pred
        f = self.fids[name]
        ox, oy, oz = self.settings.sensor.offset
        self.search_mm = SEARCH_GUESS_MM
        return f["x"] - ox, f["y"] - oy, f["z"] - oz

    def _reachable(self, x, y):
        (x0, x1), (y0, y1) = self.settings.printer.travel
        return x0 <= x <= x1 and y0 <= y <= y1

    def _clamp(self, x, y):
        (x0, x1), (y0, y1) = self.settings.printer.travel
        return min(max(x, x0), x1), min(max(y, y0), y1)

    def _next_cone(self):
        if not self.queue:
            return self._finish()
        self.cone = self.queue.pop(0)
        x, y, z = self._expected(self.cone)
        self.expect_z = z if self.search_mm == SEARCH_MM else None   # None: only the offset guess
        self.expect = (x, y)              # the cone must be found within self.search_mm of this
        self.target = self._clamp(x, y)
        self.contact_z = z
        self.touches = 0
        self.scale = 0 if self.j is None else None   # 0, 1, 2: measuring the camera scale
        self.c0 = self.origin = None
        self.prev = None                  # (head xy, imprint px) of the last touch on this cone
        self.prev_err = None              # how far off the last touch on this cone was (mm)
        self.best = None                  # (mm off, x, y): the best estimate of this cone so far
        self._goto(self.target, travel=True, hover=HOVER_MM)

    def _goto(self, xy, travel, hover):
        m = self.main
        self.hover_z = self.contact_z + hover
        self.phase = "goto"
        self.deeper = False               # the search further down after a touch without an imprint
        z = max(self.travel_z, self.hover_z) if travel else self.hover_z
        if not m.server.goto(xy[0], xy[1], z, LABEL + self.cone, home_xy=self.first_goto, z_final=self.hover_z):
            return self._end(False, "Automatic calibration stopped: the printer connection does not respond.",
                             "error")
        self.at = xy
        self._arm()
        what = "homing X/Y, then " if self.first_goto else ""
        self._say(f"Automatic calibration, cone {self.cone[1]}: {what}to X{xy[0]:.2f} Y{xy[1]:.2f}...", "busy")

    def on_message(self, msg):
        if not self.active:
            return
        kind = msg.get("type")
        if kind == "hello" and getattr(self, "wait_hello", False):
            self.wait_hello = False
            return self._next_cone()
        if kind == "bye":
            return self._end(False, "Automatic calibration stopped: the printer connection closed.", "error")
        if kind == "status" and msg.get("ok") and self.phase in ("goto", "touch", "press"):
            return self._say(str(msg.get("message", "")), "busy")
        if kind == "goto_done" and msg.get("label") == LABEL + getattr(self, "cone", "") and self.phase == "goto":
            if not msg.get("ok"):
                return self._end(False, f"Automatic calibration stopped: {msg.get('message', '')}", "error")
            self.first_goto = False
            self.main._needs_home = False
            return self._photo("before")
        if kind == "touch_done" and self.phase == "touch":
            if not msg.get("ok"):
                if msg.get("status") == "no_contact" and self.deeper:
                    return self._no_imprint(f"no imprint, and nothing within {DEEPER_MM:g} mm further down "
                                            f"at X{self.at[0]:.2f} Y{self.at[1]:.2f}")
                if msg.get("status") == "no_contact":
                    return self._skip_cone(f"no cone under the sensor at X{self.at[0]:.2f} Y{self.at[1]:.2f} "
                                           "(did it come loose from the plate, or is the calibration far off?)")
                return self._end(False, f"Automatic calibration stopped: {msg.get('message', '')}", "error")
            self.contact_z = float(msg.get("z") or self.contact_z)
            if self.expect_z is not None and self.contact_z < self.expect_z - CONE_LOW_MM:
                # touched far below the tip: the plate, not the cone (it came loose)
                return self._skip_cone(f"the sensor touched at Z{self.contact_z:.2f}, "
                                       f"{self.expect_z - self.contact_z:.1f} mm below the expected tip: "
                                       "the cone is not there (did it come loose from the plate?)")
            self.phase = "press"
            if not self.main.server.step(PRESS_MM, PRESS_G):
                return self._end(False, "Automatic calibration stopped: the printer connection does not respond.",
                                 "error")
            return self._arm()
        if kind == "touch_done" and self.phase == "press":
            if msg.get("status") not in ("ok", "limit"):
                return self._end(False, f"Automatic calibration stopped: {msg.get('message', '')}", "error")
            return self._photo("after")
        if kind == "status" and not msg.get("ok") and self.phase in ("goto", "touch", "press"):
            return self._end(False, f"Automatic calibration stopped: {msg.get('message', '')}", "error")

    # ---------------- photos ----------------
    def _photo(self, which):
        self.phase = "photo_" + which
        self._token += 1
        QTimer.singleShot(SETTLE_MS, self, lambda: self._grab(which))

    def _grab(self, which):
        if not self.active or self.phase != "photo_" + which:
            return
        if not self.main.photo.grab(("autocal", which)):
            # no camera (a loose cable): wait for it instead of stopping; the head stays where it is
            return self.main.wait_for_camera("the automatic calibration", lambda: self._grab(which),
                                             lambda: self.active and self.phase == "photo_" + which)
        self._arm(20000)

    def on_frame(self, tag, frame):
        if not self.active or not (isinstance(tag, tuple) and tag[0] == "autocal"):
            return
        which = tag[1]
        if self.phase != "photo_" + which:
            return
        self._token += 1
        if which == "before":
            self.before = frame
            if self.centre is None:
                # the target: [camera] centre_px if set, else the centre of the round sensor window
                # found in this photo, else (window not found) the centre of the frame
                self.disc = autocal.sensor_disc(frame)
                cp = self.settings.camera.centre_px
                if cp and (cp[0] or cp[1]):
                    self.centre = (float(cp[0]), float(cp[1]))
                elif self.disc is not None:
                    self.centre = (self.disc.x, self.disc.y)
                else:
                    self.centre = autocal.image_centre(np.asarray(frame).shape)
                self.log["sensor_disc_px"] = (None if self.disc is None else
                                              [round(self.disc.x, 1), round(self.disc.y, 1), round(self.disc.r, 1)])
                if self.disc is None:            # look in the middle, not at the frame edges
                    self.disc = autocal.search_disc(np.asarray(frame).shape)
                self.log["target_px"] = [round(self.centre[0], 1), round(self.centre[1], 1)]
                try:                                 # a record of what the camera saw first
                    self.folder.mkdir(parents=True, exist_ok=True)
                    autocal.gray_png(frame, str(self.folder / "00_first_before.png"))
                except Exception:                    # noqa: BLE001
                    pass
            self.phase = "touch"
            fast = max(0.0, (self.hover_z - self.contact_z) - SAFE_MM)
            if not self.main.server.creep(fast, (self.hover_z - self.contact_z) + 5.0, FAST_SPEED, SLOW_SPEED):
                return self._end(False, "Automatic calibration stopped: the printer connection does not respond.",
                                 "error")
            self._arm()
            return self._say(f"Automatic calibration, cone {self.cone[1]}: touching...", "busy")
        self._analyse(frame)

    def _search_deeper(self, why):
        """No imprint: perhaps the contact was not the cone (a false contact, the Z zero a bit off).
        Creep slowly from here up to DEEPER_MM further; contact -> press and photograph again
        (the BEFORE photo stays), no contact -> the cone is skipped as before."""
        self.deeper = True
        self.log.setdefault("deeper_searches", []).append(
            {"cone": self.cone, "head_x": self.at[0], "head_y": self.at[1], "from_z": self.contact_z,
             "why": why})
        self.phase = "touch"
        if not self.main.server.creep(0.0, DEEPER_MM, SLOW_SPEED, SLOW_SPEED):
            return self._end(False, "Automatic calibration stopped: the printer connection does not respond.",
                             "error")
        self._arm()
        self._say(f"Automatic calibration, cone {self.cone[1]}: no imprint ({why}); "
                  f"searching up to {DEEPER_MM:g} mm further down...", "busy")

    def _no_imprint(self, why):
        if self.scale is None and self.best is not None and self.best[0] < ACCEPT_MM:
            # a retouch left no clear imprint (the gel is getting tired): an earlier touch of this
            # cone already says where it is, good enough
            self.log["touches"].append({"cone": self.cone, "head_x": self.at[0], "head_y": self.at[1],
                                        "error": why})
            return self._cone_done(self.best[1], self.best[2], reached=True, approx=self.best[0])
        return self._skip_cone(why)

    # ---------------- the imprint ----------------
    def _analyse(self, after):
        k = len(self.log["touches"]) + 1
        try:
            c = autocal.contact_centre(self.before, after, disc=self.disc, polarity=self.polarity)
        except autocal.AutoCalError as e:
            self._save_images(k, after, None)
            if not self.deeper:
                return self._search_deeper(str(e))
            return self._no_imprint(str(e))
        if self.polarity is None:
            self.polarity = c.polarity            # learned on a clean gel: the first touch
            self.log["imprint_polarity"] = c.polarity
        centre = self.centre
        self._save_images(k, after, c, centre)
        entry = {"cone": self.cone, "head_x": self.at[0], "head_y": self.at[1], "contact_z": self.contact_z,
                 "imprint_px": [round(c.x, 1), round(c.y, 1)], "contrast": round(c.strength, 1)}
        self.log["touches"].append(entry)

        if self.scale is not None:                       # measuring the camera scale on this cone
            return self._scale_step(c, centre)
        self.touches += 1
        if self.prev is not None and self._stayed(c):
            # the head moved but the "imprint" did not: a light change at the window edge, not the cone
            # (2026-12-03: cone 2's second photo had no imprint and the edge was followed 3 mm away)
            entry["rejected"] = "the imprint did not move with the head"
            return self._retry_or_stop("the photo shows no imprint that moved with the head")
        if self.prev is not None:                 # learn from this move: the scale gets better each touch
            (hx, hy), (px, py) = self.prev
            self.j = autocal.broyden(self.j, (self.at[0] - hx, self.at[1] - hy), (c.x - px, c.y - py),
                                     min_mm=BROYDEN_MIN_MM, max_change=BROYDEN_MAX_CHANGE)
        self.prev = (self.at, (c.x, c.y))
        dx, dy = autocal.correction_mm(self.j, (c.x, c.y), centre)
        err = float(np.hypot(dx, dy))
        if self.prev_err is not None and err > 1.5 * self.prev_err and err >= TOL_MM and self.j0 is not None:
            # further off than before: the refined scale went wrong, back to the measured one
            self.j = self.j0.copy()
            dx, dy = autocal.correction_mm(self.j, (c.x, c.y), centre)
            err = float(np.hypot(dx, dy))
            entry["scale_reset"] = True
        self.prev_err = err
        entry["correction_mm"] = [round(dx, 4), round(dy, 4)]
        if not self._plausible(self.at[0] + dx, self.at[1] + dy):
            entry["rejected"] = "too far from where the cone was expected"
            self.j = self.j0.copy() if self.j0 is not None else self.j
            return self._retry_or_stop(f"the photo put cone {self.cone[1]} {self._far(dx, dy):.1f} mm from "
                                       f"where it was expected (more than {self.search_mm:g} mm)")
        if self.best is None or err < self.best[0]:
            self.best = (err, self.at[0] + dx, self.at[1] + dy)
        if err < TOL_MM:
            # close enough to stop touching; the photo still says exactly where the centre is
            return self._cone_done(self.at[0] + dx, self.at[1] + dy, reached=True)
        nx, ny = self._step_to(dx, dy)
        if not self._reachable(self.at[0] + dx, self.at[1] + dy) and (
                self.touches >= 3 or np.hypot(nx - self.at[0], ny - self.at[1]) < 0.1):
            # the head can't go there (spacer blocks): the photo gives the centre all the same
            return self._cone_done(self.at[0] + dx, self.at[1] + dy, reached=False)
        if self.touches >= MAX_TOUCHES:
            if self.best[0] < ACCEPT_MM:          # not perfect, but no reason to throw the run away
                return self._cone_done(self.best[1], self.best[2], reached=True, approx=self.best[0])
            return self._skip_cone(f"not found after {MAX_TOUCHES} touches (still {self.best[0]:.2f} mm off "
                                   "at best)")
        self._say(f"Automatic calibration, cone {self.cone[1]}: {np.hypot(dx, dy):.2f} mm off, correcting...",
                  "busy")
        self._goto((nx, ny), travel=False, hover=RETOUCH_HOVER_MM)

    def _scale_step(self, c, centre):
        """Touches 1-3 of the first cone: at the start, SCALE_STEP_MM further in X, then in Y."""
        (x0, x1), (y0, y1) = self.settings.printer.travel
        if self.scale == 0:
            self.c0, self.origin = (c.x, c.y), self.at
            self.sx = SCALE_STEP_MM if self.at[0] + SCALE_STEP_MM <= x1 else -SCALE_STEP_MM
            self.sy = SCALE_STEP_MM if self.at[1] + SCALE_STEP_MM <= y1 else -SCALE_STEP_MM
            self.scale = 1
            self._say("Automatic calibration: measuring the camera scale (touch 1 mm further in X)...", "busy")
            return self._goto((self.origin[0] + self.sx, self.origin[1]), travel=False, hover=RETOUCH_HOVER_MM)
        if self.scale == 1:
            self.cx = (c.x, c.y)
            self.scale = 2
            self._say("Automatic calibration: measuring the camera scale (touch 1 mm further in Y)...", "busy")
            return self._goto((self.origin[0], self.origin[1] + self.sy), travel=False, hover=RETOUCH_HOVER_MM)
        try:
            j = autocal.jacobian(self.c0, self.cx, (c.x, c.y), self.sx, self.sy)
            problem = autocal.scale_problem(j)
        except autocal.AutoCalError as e:
            j, problem = None, str(e)
        self.log.setdefault("camera_scale_tries", []).append(None if j is None else j.round(3).tolist())
        if problem:
            self.scale_tries += 1
            if self.scale_tries < 2:             # once more, from the start position
                self.scale = 0
                self._say(f"Automatic calibration: {problem}; measuring the camera scale again...", "busy")
                return self._goto(self.origin, travel=False, hover=RETOUCH_HOVER_MM)
            return self._end(False, f"Automatic calibration stopped: {problem} (twice). Is the light on, and "
                                    "does the sensor really touch the cone? See the photos in "
                                    f"{self.folder}.", "error")
        self.j = j
        self.scale = None
        self.j0 = self.j.copy()                  # the measured scale, to fall back on
        self.log["camera_px_per_mm_first"] = self.j.round(3).tolist()
        # correct from the last touch (the gel there is the freshest), learning from it next time
        self.touches = 1
        self.prev = (self.at, (c.x, c.y))
        dx, dy = autocal.correction_mm(self.j, (c.x, c.y), centre)
        self.prev_err = float(np.hypot(dx, dy))
        if not self._plausible(self.at[0] + dx, self.at[1] + dy):
            self.best = None
            return self._skip_cone(f"the photos put it {self._far(dx, dy):.1f} mm from where it was expected "
                                   f"(more than {self.search_mm:g} mm)")
        self.best = (self.prev_err, self.at[0] + dx, self.at[1] + dy)
        if np.hypot(dx, dy) < TOL_MM:
            return self._cone_done(self.at[0] + dx, self.at[1] + dy, reached=True)
        nx, ny = self._step_to(dx, dy)
        self._goto((nx, ny), travel=False, hover=RETOUCH_HOVER_MM)

    # ---------------- staying near the cone ----------------
    def _stayed(self, c):
        """True when the head moved at least STILL_MIN_MM since the last touch of this cone but the
        imprint moved less than STILL_PART of what the camera scale says it should have."""
        (hx, hy), (px, py) = self.prev
        dh = np.array([self.at[0] - hx, self.at[1] - hy])
        if np.hypot(*dh) < STILL_MIN_MM or self.j is None:
            return False
        want = float(np.hypot(*(np.asarray(self.j) @ dh)))
        return float(np.hypot(c.x - px, c.y - py)) < STILL_PART * want

    def _far(self, dx, dy):
        return float(np.hypot(self.at[0] + dx - self.expect[0], self.at[1] + dy - self.expect[1]))

    def _plausible(self, x, y):
        """A cone centre is believable only near where the cone was expected: the saved or predicted
        position is good to a few mm, a misread photo is not."""
        return np.hypot(x - self.expect[0], y - self.expect[1]) <= self.search_mm

    def _step_to(self, dx, dy):
        """The next head position: DAMP of the correction, at most MAX_STEP_MM, never further than the
        search radius from the expected position, inside the travel."""
        step = np.array([DAMP * dx, DAMP * dy])
        n = float(np.hypot(*step))
        if n > MAX_STEP_MM:
            step *= MAX_STEP_MM / n
        p = np.array(self.at, float) + step
        off = p - np.array(self.expect, float)
        d = float(np.hypot(*off))
        if d > self.search_mm:
            p = np.array(self.expect, float) + off * (self.search_mm / d)
        return self._clamp(float(p[0]), float(p[1]))

    def _retry_or_stop(self, why):
        """A touch whose photo cannot be right: try again (another touch from the best place so far,
        else the expected one), until the touches run out."""
        if self.touches >= MAX_TOUCHES:
            if self.best is not None and self.best[0] < ACCEPT_MM:
                return self._cone_done(self.best[1], self.best[2], reached=True, approx=self.best[0])
            return self._skip_cone(why)
        self.prev = None                        # no scale learning across a rejected photo
        self.prev_err = None
        back = self._clamp(*(self.best[1:] if self.best is not None else self.expect))
        self._say(f"Automatic calibration, cone {self.cone[1]}: {why}; touching again...", "busy")
        self._goto(back, travel=False, hover=RETOUCH_HOVER_MM)

    def _skip_cone(self, why):
        """This cone could not be found (it may have come loose from the plate): go on with the next
        one. The calibration needs MIN_CONES; a two-cone run takes the cone it left out instead. Only
        when too few cones are left does it stop."""
        self.skipped[self.cone] = why
        self.log.setdefault("skipped", {})[self.cone] = why
        if len(self.results) + len(self.queue) < MIN_CONES and self.spare:
            self.queue.append(self.spare.pop(0))
        if len(self.results) + len(self.queue) < MIN_CONES:
            lost = "; ".join(f"cone {c[1]}: {w}" for c, w in self.skipped.items())
            return self._end(False, f"Automatic calibration stopped: fewer than {MIN_CONES} cones found "
                                    f"({lost}). See the photos in {self.folder}.", "error")
        if self.queue:
            self._say(f"Automatic calibration: cone {self.cone[1]} skipped ({why}); going on with cone "
                      f"{self.queue[0][1]}...", "busy")
        # the last cone skipped: _next_cone finishes with the cones found (2026-12-08: the text above
        # read queue[0] of an empty queue, the error vanished in the Qt slot and the run hung until
        # the 2-minute 'no answer from the printer')
        self._next_cone()

    def _cone_done(self, x, y, reached, approx=None):
        self.results[self.cone] = {"x": round(x, 3), "y": round(y, 3), "z": round(self.contact_z, 3),
                                   "touches": self.touches, "reached": reached}
        if approx is not None:
            self.results[self.cone]["approx_mm"] = round(approx, 2)
        how = ("centred" if reached and approx is None else
               f"best estimate, last correction {approx:.2f} mm" if reached else
               "centre computed from the photo (out of the head's reach)")
        self._say(f"Automatic calibration: cone {self.cone[1]} at X{x:.3f} Y{y:.3f} ({how}).", "busy")
        self._next_cone()

    # ---------------- result ----------------
    def _finish(self):
        m = self.main
        names = list(self.results)
        bed = {p: (self.fids[p]["x"], self.fids[p]["y"]) for p in calibration.POINTS}
        head = {p: (self.results[p]["x"], self.results[p]["y"]) for p in names}
        c = None                                             # the cone not measured (two-cone run)
        if len(names) == 2:
            (c,) = [p for p in calibration.POINTS if p not in names]
            head[c] = autocal.third_from_two(bed[names[0]], head[names[0]], bed[names[1]], head[names[1]], bed[c])
        for p in calibration.POINTS:
            m.left.set_machine_point(p, *head[p])            # this session's calibration is complete
        cones = {f"cone_{p}": ([self.results[p]["x"], self.results[p]["y"], self.results[p]["z"]]
                               if p in self.results else []) for p in calibration.POINTS}
        off = [(bed[p][0] - head[p][0], bed[p][1] - head[p][1]) for p in names]
        off_x, off_y = (round(sum(v[i] for v in off) / len(off), 2) for i in (0, 1))
        off_z = round(sum(self.fids[p]["z"] - self.results[p]["z"] for p in names) / len(names), 2)
        saved = ""
        try:
            self.settings = machine_settings.save_values("calibration",
                                                         machine_settings.cone_values(cones, self.fids))
            try:
                self.settings = machine_settings.save_values(
                    "sensor", {"offset_x": off_x, "offset_y": off_y, "offset_z": off_z, "measured": True})
                saved = f" Sensor offset X {off_x:+.2f}, Y {off_y:+.2f}, Z {off_z:+.2f} mm saved."
            except machine_settings.SettingsError as e:
                self.settings = machine_settings.save_values("sensor", {"offset_z": off_z})
                saved = (f" Sensor height Z {off_z:+.2f} mm saved; the measured X/Y offset ({off_x:+.2f}, "
                         f"{off_y:+.2f}) was not ({e}).")
        except machine_settings.SettingsError as e:
            return self._end(False, f"Automatic calibration done but not saved: {e}", "error")
        self.log.update(result=self.results, third=c, offset=[off_x, off_y, off_z])
        if self.j is not None:
            self.log["camera_px_per_mm"] = self.j.round(3).tolist()
            self.log["camera_mm_per_px"] = round(autocal.mm_per_px(self.j), 5)
            self.log["camera_orientation"] = autocal.orientation(self.j)
            # kept with the settings so every later Measure run records how the image lies on the bed
            try:
                self.settings = machine_settings.save_values("camera", {
                    "px_per_mm_head": self.j.tolist(),
                    "orientation_measured_at": self.log["start"],
                    "orientation_source": str(self.folder)})
                o = self.log["camera_orientation"]
                saved += (f" Camera orientation saved (rotation {o['rotation_deg']:+.1f}°"
                          f"{', mirrored' if o['mirrored'] else ''}).")
            except machine_settings.SettingsError as e:
                saved += f" Camera orientation not saved: {e}"
        cal = m.left.cal_points()
        rot = ""
        try:
            rot = f" Plate rotation {calibration.fit(cal).rotation_deg:.2f}°."
        except Exception:                     # noqa: BLE001  report only
            pass
        def note(v):
            if not v["reached"]:
                return " (computed from the photo: out of the head's reach)"
            return f" (best estimate, ~{v['approx_mm']:.1f} mm off centre)" if "approx_mm" in v else ""
        parts = ", ".join(f"cone {p[1]} X{v['x']:.3f} Y{v['y']:.3f}{note(v)}" for p, v in self.results.items())
        lost = "".join(f" Cone {p[1]} skipped ({w}); its position follows from the other two."
                       for p, w in self.skipped.items())
        self._end(True, f"Automatic calibration successful: {parts}.{lost}{rot}{saved} Photos in {self.folder}.",
                  "ok")

    def _save_images(self, k, after, contact, centre=None):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            stem = self.folder / f"{k:02d}_cone{self.cone[1]}"
            autocal.gray_png(self.before, f"{stem}_before.png")
            autocal.gray_png(after, f"{stem}_after.png")
            if contact is not None:
                autocal.diff_png(contact, f"{stem}_difference.png", centre)
            # the overview of this touch: before, after, difference, and the points with a legend
            tries = getattr(self, "_tries", {})
            tries[self.cone] = tries.get(self.cone, 0) + 1
            self._tries = tries
            name = f"calibration cone {self.cone[1]}, try {tries[self.cone]}"
            autocal.touch_panel(self.before, after, contact, centre or self.centre, str(self.folder / f"{name}.png"),
                                f"{self.folder.name}  -  {name}")
        except Exception as e:                # noqa: BLE001  images are a record, never a reason to stop
            print(f"Could not save the autocal images: {e}")

    def _write_log(self, result):
        try:
            if not getattr(self, "folder", None):
                return
            self.folder.mkdir(parents=True, exist_ok=True)
            self.log["end"] = datetime.now().isoformat(timespec="seconds")
            self.log["outcome"] = result
            (self.folder / "autocal.json").write_text(json.dumps(self.log, indent=2), encoding="utf-8")
        except OSError:
            pass
