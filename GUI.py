#GUI
import argparse
import math
from datetime import datetime
import threading
import time
import tkinter as tk
from enum import Enum, auto
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

import numpy as np
from PIL import Image, ImageTk
#from playsound3 import playsound

#from imaging import single_image, set_photo_folder
from gantry_controls import (MotionController, force_guard, home, motionstop, _stop, enable_metrics,
                             disconnect, move_absolute, _quickstop as quickstop, _lock as gantry_lock,
                             home_xy, send_gcode, read_position, bed_up_refusal, busy_text, XY_HOLD_S, high_guard,
                             telemetry_problem, _connected)
import dock
import machine_settings
from machine_settings import SETTINGS
import strain_gauge
from strain_gauge import StrainGauge

script_folder = Path(__file__).resolve().parent

CANVASHEIGHT = 120
CANVASWIDTH = 400

GUARD_TRIP_G = SETTINGS.forces.guard_trip_g   # force guard: drop the bed above this |force| (g)
GUARD_WINDOW = 16           # samples (~50 ms) averaged by the guard, and by the force label


class State(Enum):
    IDLE = auto()
    CALIBRATING = auto()
    CONFIRMED = auto()
    CAPTURING = auto()


class App:
    def __init__(self, root, link=None, hidden=False):
        self.root = root
        self.link = link              # CalibratorClient when started by the path programmer
        self._creep_cancel = threading.Event()   # stops a Measure creep (IPC "halt")
        self.hidden = hidden and link is not None   # no window: messages go to the wizard instead
        self.root.title("PRUSA Core One load cell and control tool")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        #root.bind("<Escape>", lambda e: self.stop())

        self.motion = MotionController(on_idle=self._on_motion_idle, on_error=self._on_motion_error)
        self.gauge = StrainGauge(debug=False)
        self.state = State.IDLE
        self.output_dir = None
        self._capturing = False
        self._probing = False
        self._gauge_running = False
        self._tared = False
        self._manual_trip_g = 0.0       # only a high-force bed-up jog raises the normal guard
        self._alert_job = None        # pending after() id of the flashing alert
        self._alert_end = 0.0
        self._calib_points = []       # (reading, grams) pairs
        self.calib_a, self.calib_b = None, None

        # --- Load cell display ---
        # fixed labels, only the numbers change: right-aligned in fixed-width monospace fields
        big, num = ("Arial", 16), ("Consolas", 16)
        readout = tk.Frame(root)
        tk.Label(readout, text="Load cell:", font=big).pack(side="left")
        self.force_var = tk.StringVar(value="--")
        tk.Label(readout, textvariable=self.force_var, font=num, width=6, anchor="e").pack(side="left")
        tk.Label(readout, text="g      peak:", font=big).pack(side="left")
        self.peak_var = tk.StringVar(value="--")
        self.peak_label = tk.Label(readout, textvariable=self.peak_var, font=num, width=6, anchor="e")
        self.peak_label.pack(side="left")
        tk.Label(readout, text="g", font=big).pack(side="left")
        readout.pack()
        self.gauge_canvas = tk.Canvas(root, width=CANVASWIDTH, height=CANVASHEIGHT, bg="black")
        self.gauge_canvas.pack()

        gauge_frame = tk.Frame(root)
        tk.Button(gauge_frame, text="TARE", command=self.gauge.tare).grid(row=0, column=0, columnspan=2)
        tk.Label(gauge_frame, text="Load cell smoothing samples (1 for raw data):").grid(row=1, column=0)
        self.smooth_var = tk.StringVar(value="32")
        tk.Entry(gauge_frame, textvariable=self.smooth_var, width=6).grid(row=1, column=1)
        tk.Label(gauge_frame, text="Draw line at:").grid(row=2, column=0, padx=(15, 0))
        self.line_var = tk.StringVar(value="")
        tk.Entry(gauge_frame, textvariable=self.line_var, width=8).grid(row=2, column=1, padx=5)
        gauge_frame.pack()

        # --- Load cell calibration points (separate window, hidden until opened) ---
        tk.Button(root, text="Weight calibration...", command=self.open_calibration_window).pack(pady=5)
        self.calib_win = tk.Toplevel(root)
        self.calib_win.title("Load cell calibration")
        self.calib_win.protocol("WM_DELETE_WINDOW", self.calib_win.withdraw)  # hide instead of destroy
        self.calib_win.withdraw()
        calib_pts_frame = tk.Frame(self.calib_win, padx=10, pady=10)
        tk.Button(calib_pts_frame, text="Add calibration point", command=self.start_calibration_point).grid(row=0, column=0, padx=5)
        tk.Button(calib_pts_frame, text="Finish calibration", command=self.finish_calibration).grid(row=0, column=1, padx=5)
        tk.Button(calib_pts_frame, text="Plot calibration", command=self.plot_calibration).grid(row=0, column=2, padx=5)
        self.calib_listbox = tk.Listbox(calib_pts_frame, height=6, width=30)
        self.calib_listbox.grid(row=1, column=0, columnspan=3, pady=5, sticky="ew")
        tk.Button(calib_pts_frame, text="Delete selected", command=self.delete_calibration_point).grid(row=2, column=0, columnspan=3, pady=(0, 5))
        self.calib_pts_label = tk.Label(calib_pts_frame, text="0 points collected")
        self.calib_pts_label.grid(row=3, column=0, columnspan=3)
        tk.Label(calib_pts_frame, text="Automatic, with a scale under the sensor (up to 1 kg):",
                 font=("Arial", 10, "bold")).grid(row=4, column=0, columnspan=3, pady=(12, 2))
        self.auto_lc_btn = tk.Button(calib_pts_frame, text="Automatic calibration (scale under the sensor)...",
                                     command=self.auto_loadcell_calibration)
        self.auto_lc_btn.grid(row=5, column=0, columnspan=2, pady=2, sticky="ew")
        self.auto_lc_stop = tk.Button(calib_pts_frame, text="Stop", fg="white", bg="#c00000", state="disabled",
                                      command=lambda: self._lc_cancel.set())
        self.auto_lc_stop.grid(row=5, column=2, pady=2, sticky="ew")
        self.auto_lc_label = tk.Label(calib_pts_frame, text="", wraplength=380, justify="left")
        self.auto_lc_label.grid(row=6, column=0, columnspan=3, sticky="w")
        self._lc_cancel = threading.Event()
        calib_pts_frame.pack()

        # --- Output folder picker ---
        #self.folder_label = tk.Label(root, text="No output folder selected")
        #self.folder_label.pack(pady=5)
        #tk.Button(root, text="Choose output folder", command=self.choose_folder).pack()

        # --- Preview image ---
        #self.preview_label = tk.Label(root, text="[Preview will appear here]")
        #self.preview_label.pack(pady=10)

        # --- Motion / touch probe controls ---
        move_frame = tk.Frame(root)

        # (text, direction, row, column)
        jog_buttons = [
            ("↑", (0, +1, 0), 2, 1),
            ("←", (-1, 0, 0), 3, 0),
            ("→", (+1, 0, 0), 3, 2),
            ("↓", (0, -1, 0), 4, 1),
            ("↑", (0, 0, -1), 2, 3),   # Z up
            ("↓", (0, 0, +1), 3, 3),   # Z down
        ]
        for text, d, row, col in jog_buttons:
            tk.Button(move_frame, text=text, command=lambda d=d: self.nudge(d)).grid(row=row, column=col)

        tk.Button(move_frame, text="STOP", bg="red", fg="white", command=self.stop).grid(row=3, column=1)
        tk.Button(move_frame, text="HOME AXES", command=self.home_axes).grid(row=4, column=3)

        tk.Label(move_frame, text="X/Y speed (mm/s):").grid(row=5, column=0)
        tk.Label(move_frame, text="1 - 20").grid(row=6, column=1)
        self.speed_var = tk.StringVar(value="20")
        tk.Entry(move_frame, textvariable=self.speed_var, width=6).grid(row=5, column=1)

        tk.Label(move_frame, text="Step (mm):").grid(row=5, column=2)
        tk.Label(move_frame, text="0.02 - 100").grid(row=6, column=3)
        self.step_var = tk.StringVar(value="10")
        tk.Entry(move_frame, textvariable=self.step_var, width=6).grid(row=5, column=3)

        self.confirm_btn = tk.Button(move_frame, text="Confirm calibration", command=self.confirm, state="disabled")
        self.confirm_btn.grid(row=7, column=0, columnspan=4, pady=10)

        mono = ("Consolas", 11)
        self.cur_label = tk.Label(move_frame, text="Current: X --  Y --  Z --", font=mono)
        # target row: live target, but editable; Enter or GO moves there
        tgt_frame = tk.Frame(move_frame)
        tk.Label(tgt_frame, text="Target: ", font=mono).pack(side="left")
        self.tgt_vars, self.tgt_entries = [], []
        for axis in "XYZ":
            tk.Label(tgt_frame, text=axis, font=mono).pack(side="left")
            var = tk.StringVar(value="--")
            entry = tk.Entry(tgt_frame, textvariable=var, width=6, font=mono)
            entry.pack(side="left", padx=12)
            entry.bind("<Return>", lambda e: self.go_to_target())
            self.tgt_vars.append(var)
            self.tgt_entries.append(entry)
        #tk.Button(tgt_frame, text="GO", command=self.go_to_target).pack(side="left")
        self.queue_label = tk.Label(move_frame, text="Idle")
        self.cur_label.grid(row=8, column=0, columnspan=4)
        tgt_frame.grid(row=9, column=0, columnspan=4)
        self.queue_label.grid(row=10, column=0, columnspan=4)
        move_frame.pack()

        # --- Path programmer link: send the current head position as a calibration point ---
        if self.link is not None:
            link_frame = tk.Frame(root, pady=5)
            tk.Label(link_frame, text="Send position as:").pack(side="left")
            from pathprogrammer.calibration import LABELS, POINTS
            for point in POINTS:          # fiducial cones F1/F2/F3 on the printed plate
                tk.Button(link_frame, text=LABELS[point],
                          command=lambda p=point: self.send_position(p)).pack(side="left", padx=5)
            link_frame.pack()

        # --- Bulk capture ---
        self.capture_btn = tk.Button(root, text="START PROGRAM", command=self.start_bulk_capture, state="disabled")
        self.capture_btn.pack(pady=10)
        self.progress_label = tk.Label(root, text="")
        self.progress_label.pack()
        self._label_bg, self._label_font = self.progress_label.cget("bg"), self.progress_label.cget("font")

        # start the strain gauge display when everything is in place
        root.after_idle(self.start_gauge)

    # --- Motion ---

    def stop(self):
        self.motion.halt()
        self.queue_label.config(text="STOP")
        def work():
            try:
                motionstop()
            except Exception as e:
                msg = str(e)
                self.root.after(0, lambda: self.report_error("Printer stop error", msg))
        threading.Thread(target=work, daemon=True).start()

    def get_step(self):
        try:
            step = float(self.step_var.get())
            if not 0.02 <= step <= 100:
                raise ValueError
            return step
        except ValueError:
            messagebox.showwarning("Step size", "Enter a step between 0.02 and 100 mm.")
            return None

    def get_speed(self):
        try:
            speed = float(self.speed_var.get())
            if not 1 <= speed <= 20:
                raise ValueError
            return speed * 60   # mm/s -> mm/min, which the printer uses
        except ValueError:
            messagebox.showwarning("Speed", "Enter a speed between 1 and 20 mm/s.")
            return None

    def nudge(self, direction):
        step = self.get_step()
        speed = self.get_speed()
        if step is None or speed is None:
            return
        try:
            self.motion.nudge(*(d * step for d in direction), speed)
        except Exception as e:
            messagebox.showerror("Printer", str(e))
            return
        self.update_position_labels()

    def update_position_labels(self):
        fmt = lambda v: "  --  " if v is None else f"{v:7.2f}"
        p = self.gauge.pos
        self.cur_label.config(text=f"Current: X {fmt(p['x'])}  Y {fmt(p['y'])}  Z {fmt(p['z'])}")
        t = self.motion.target
        if t:
            focused = self.root.focus_get()
            for var, entry, v in zip(self.tgt_vars, self.tgt_entries, t):
                if entry is not focused:      # don't overwrite while the user is typing
                    var.set(f"{v:.2f}")
        n = self.motion.pending
        self.queue_label.config(text=f"Moving ({n} click(s) pending)" if n else "Idle")

    def go_to_target(self):
        try:
            xyz = [None if var.get().strip() in ("", "--") else float(var.get())
                   for var in self.tgt_vars]
        except ValueError:
            messagebox.showwarning("Target", "Enter numbers for X, Y and Z (mm).")
            return
        speed = self.get_speed()
        if speed is None:
            return
        try:
            self.motion.move_to(*xyz, speed)
        except Exception as e:
            messagebox.showerror("Printer", str(e))
            return
        self.root.focus_set()     # release the entry so live updates resume
        self.update_position_labels()

    def report_error(self, title, msg):
        """A pop-up, or (running hidden for the wizard) a status message the wizard shows."""
        if self.hidden:
            self.link.send_status(False, f"{title}: {msg}")
        else:
            messagebox.showerror(title, msg)

    def on_link_message(self, msg):
        """Message from the path programmer (main thread). "goto": drive the head to an absolute
        position for the calibration wizard: Z first (the bed goes to the travel height, so the
        sensor is clear of the plate), then X/Y. "jog": a small fine-tuning move from the wizard.
        "request_position": send the current position as that fiducial."""
        kind = msg.get("type")
        if kind in ("end_manual_jog", "goto", "jog", "home", "dock_pickup", "dock_park",
                    "dock_home", "dock_home_xy", "creep", "step", "slide"):
            self._manual_trip_g = 0.0
        if kind == "end_manual_jog":
            return
        if kind == "quit":
            self.on_close()
            return
        if kind == "creep":
            self.link_creep(msg)
            return
        if kind == "step":
            self.link_step(msg)
            return
        if kind == "halt":
            self._creep_cancel.set()
            self.motion.halt()
            quickstop()
            return
        if kind == "manual_jog":
            self.link_manual_jog(msg)
            return
        if kind == "jog":
            self.link_jog(msg)
            return
        if kind == "slide":
            self.link_slide(msg)
            return
        if kind == "home":
            self.link_home(msg)
            return
        if kind in ("dock_pickup", "dock_park", "dock_home", "dock_home_xy"):
            self.link_dock(kind, msg)
            return
        if kind == "request_position":
            from pathprogrammer.calibration import POINTS
            if msg.get("point") in POINTS:
                self.send_position(msg["point"])
            return
        if kind != "goto":
            return
        label = msg.get("label", "")
        try:
            x, y, z = float(msg["x"]), float(msg["y"]), float(msg["z"])
            z_final = None if msg.get("z_final") is None else float(msg["z_final"])
        except (KeyError, TypeError, ValueError):
            return
        (x0, x1), (y0, y1) = SETTINGS.printer.travel
        if not (x0 <= x <= x1 and y0 <= y <= y1 and 0 <= z <= SETTINGS.printer.z_max
                and (z_final is None or 0 <= z_final <= SETTINGS.printer.z_max)):
            text = f"Refused to go to X{x:.1f} Y{y:.1f} Z{z:.1f}: outside the travel limits"
            self.progress_label.config(text=text)
            self.link.send_goto_done(label, False, text)
            return
        if self.gauge.live_pos("z") is None:
            self.progress_label.config(text="Note: no live position from the printer yet (metrics); moving anyway.")
        feed = self.get_speed() or 1200.0         # mm/min (get_speed converts the mm/s field)
        self.motion.halt()
        dock_state, dock_reason = dock.read_state()
        if msg.get("home_xy") and dock_state == dock.UNKNOWN:      # fail closed: neither homing nor
            text = dock.unknown_text(dock_reason, f"going to {label} is refused (X/Y would have to be homed)")
            self.progress_label.config(text=text)                  # moving without it is known safe
            self.link.send_goto_done(label, False, text)
            return
        home = bool(msg.get("home_xy")) and dock_state == dock.IN_HOLDER   # on the head: still homed from the print
        self.progress_label.config(text=f"Going to {label}: Z{z:.1f}, " + ("home X/Y, " if home else "")
                                   + f"then X{x:.1f} Y{y:.1f} ...")

        def work():
            if not self._wait_for_printer(f"go to {label}"):
                self._refuse_busy(label, f"Cannot go to {label}")
                return
            try:
                try:
                    move_absolute(z=z)                                     # bed to travel height first
                    if home:
                        home_xy()          # the head may have been moved by hand; Z is kept (sensor!)
                    move_absolute(x=x, y=y, XYfeed=feed)
                    if z_final is not None:
                        move_absolute(z=z_final)                           # above the cone, at the saved spot
                    zz = z if z_final is None else z_final
                    ok, text = True, f"At {label}: X{x:.2f} Y{y:.2f} Z{zz:.2f}. Fine-jog, then send the position."
                except Exception as e:
                    ok, text = False, f"Going to {label} failed: {e}"
                self.motion.halt()                                         # next jog starts from the real position
                self.link.send_goto_done(label, ok, text)
                self.root.after(0, lambda: (self.progress_label.config(text=text),
                                            self.update_position_labels()))
            finally:
                gantry_lock.release()      # held since _wait_for_printer
        threading.Thread(target=work, daemon=True).start()

    def link_home(self, msg):
        """Wizard "Home X and Y only": bed down to the travel height, then G28 X Y (never Z)."""
        label = msg.get("label", "home")
        try:
            z = float(msg["z"])
        except (KeyError, TypeError, ValueError):
            return
        if not 0 <= z <= SETTINGS.printer.z_max:
            text = f"Refused to home: Z{z:.1f} outside the travel limits"
            self.progress_label.config(text=text)
            self.link.send_goto_done(label, False, text)
            return
        dock_state, dock_reason = dock.read_state()
        if dock_state == dock.UNKNOWN:                 # fail closed: refuse before anything moves
            text = dock.unknown_text(dock_reason, "homing X and Y is refused")
            self.progress_label.config(text=text)
            self.link.send_goto_done(label, False, text)
            return
        self.motion.halt()
        self.progress_label.config(text=f"Homing X/Y: Z{z:.1f} first (bed down) ...")

        def work():
            if not self._wait_for_printer("home X and Y"):
                self._refuse_busy(label, "Cannot home X and Y")
                return
            try:
                try:
                    move_absolute(z=z)                 # sensor clear of the plate before the head moves
                    if dock.sensor_on_head():          # picked up after the print: still homed, and a
                        ok, text = True, ("X and Y are still homed from the print (the sensor was picked "
                                          "up from its holder): not homed again.")   # G28 would crash it
                    else:
                        home_xy()                      # Z is kept (its motors stay on)
                        ok, text = True, "X and Y homed."
                except Exception as e:
                    ok, text = False, f"Homing X/Y failed: {e}"
                self.motion.halt()
                self.link.send_goto_done(label, ok, text)
                self.root.after(0, lambda: (self.progress_label.config(text=text),
                                            self.update_position_labels()))
            finally:
                gantry_lock.release()      # held since _wait_for_printer
        threading.Thread(target=work, daemon=True).start()

    DOCK_LABELS = {"dock_pickup": "sensor pickup", "dock_park": "park head", "dock_home": "home all",
                   "dock_home_xy": "home x/y"}

    def link_dock(self, kind, msg=None):
        """Pick up sensor head (dock_pickup) / park the head right of the holder before a print
        (dock_park); the route is planned in dock.py. No homing: the head is still homed from the
        print (or from this session). Answered with goto_done (label DOCK_LABELS[kind])."""
        label = self.DOCK_LABELS[kind]
        try:      # read again: the holder X can be changed in the path programmer while this runs
            dock_cfg = machine_settings.load().dock
        except machine_settings.SettingsError:
            dock_cfg = SETTINGS.dock
        self.motion.halt()
        self.progress_label.config(text=f"{label.capitalize()} ...")

        def move(x=None, y=None, z=None, speed=None):
            feed = (speed or dock_cfg.fast_speed) * 60.0
            move_absolute(x=x, y=y, z=z, XYfeed=feed)

        def work():
            if not self._wait_for_printer(label):
                self._refuse_busy(label, f"Cannot do the {label}")
                return
            try:
                try:
                    here = read_position()
                    if kind == "dock_home_xy":
                        # also with the sensor on: bed down, head right of the holder, then G28 X Y
                        dock.run(dock.rehome_plan(dock_cfg, here, park=bool((msg or {}).get("park", True))),
                                 move)
                        home_xy(sensor_ok=True)        # Z is kept (its motors stay on)
                        text = "X and Y homed again."
                    elif kind == "dock_home":
                        # the sensor is in its holder (home() refuses otherwise) and the head right
                        # of it: the path programmer parked it there or the user confirmed it
                        home()                         # G28: Y towards the door, X, then Z
                        send_gcode(f"M84 S{XY_HOLD_S}")   # keep X/Y homed for the pickup
                        text = "All axes homed."
                    elif kind == "dock_pickup":
                        dock_state, dock_reason = dock.read_state()
                        if dock_state == dock.ON_HEAD:
                            raise ValueError("The sensor is already on the head (according to the app).")
                        if dock_state == dock.UNKNOWN:
                            raise ValueError(dock.unknown_text(dock_reason, "the pickup is refused, the sensor "
                                                                            "may already be on the head"))
                        plan = dock.pickup_plan(dock_cfg, here)
                        # the load cell with the head still, to check afterwards that the sensor
                        # hangs on it (its weight changes the reading); refused before any move
                        # when there is no fresh load cell data
                        before = self._still_load_g("before the pickup")
                        # From the first move on, the sensor may or may not end up on the head: a
                        # pickup that does not finish leaves the state unknown (refuses homing).
                        dock.set_state(dock.UNKNOWN, "a sensor pickup started and did not finish")
                        with high_guard():       # pushing into the magnets: guard at 2000 g, not 1200
                            dock.run(plan, move)
                        time.sleep(self.PICKUP_SETTLE_S)
                        after = self._still_load_g("after the pickup")
                        picked, change = dock.pickup_verdict(before, after, dock_cfg.pickup_detect_g)
                        if not picked:
                            dock.set_state(dock.UNKNOWN, (
                                f"after the pickup the load cell changed only {change:+.0f} g (needs more "
                                f"than {dock_cfg.pickup_detect_g:g} g): the sensor is probably still in "
                                "its holder"))
                            raise ValueError(
                                f"the sensor was NOT picked up: the load cell changed only {change:+.0f} g "
                                f"(more than {dock_cfg.pickup_detect_g:g} g means the sensor hangs on the "
                                "head). Look whether it is still in its holder.")
                        dock.set_sensor_on_head(True, f"picked up from the holder (load cell {change:+.0f} g)")
                        text = f"The sensor head is picked up (load cell {change:+.0f} g)."
                    else:
                        dock.run(dock.park_plan(dock_cfg, here), move)
                        text = f"Head parked at X{dock_cfg.park[0]:g}, clear of the sensor holder."
                    ok = True
                except Exception as e:
                    ok, text = False, f"{label.capitalize()} failed: {e}"
                    if kind == "dock_pickup" and dock.state() == dock.UNKNOWN:
                        text += (" Where the sensor is now is unknown, so homing stays refused. "
                                 + dock.RESOLVE_UNKNOWN)
                self.motion.halt()
                self.link.send_goto_done(label, ok, text)
                self.root.after(0, lambda: (self.progress_label.config(text=text),
                                            self.update_position_labels()))
            finally:
                gantry_lock.release()      # held since _wait_for_printer
        threading.Thread(target=work, daemon=True).start()

    PICKUP_SETTLE_S = 0.5       # head still after the pickup before the load cell is read
    PICKUP_SAMPLES = 100        # load cell samples averaged before / after a pickup
    PICKUP_DATA_WAIT_S = 15.0   # how long the pickup waits for fresh load cell data (calibrator just started)

    def _still_load_g(self, when):
        """Untared load cell value in grams, averaged over fresh samples with the head standing
        still. Raises ValueError when the load cell data is missing or stale for longer than
        PICKUP_DATA_WAIT_S: right after the calibrator starts (Print and measure) the metrics are
        switched on only milliseconds before the pickup asks (2026-12-08: refused 0.01 s after M334
        and the whole Print and measure stopped), so it waits for them first."""
        deadline = time.monotonic() + self.PICKUP_DATA_WAIT_S
        problem = telemetry_problem(self.gauge)
        while problem and time.monotonic() < deadline:
            time.sleep(0.05)
            problem = telemetry_problem(self.gauge)
        if problem:
            raise ValueError(f"cannot check the pickup with the load cell ({when}): {problem}")
        n = self.PICKUP_SAMPLES
        values = self.gauge.recent(n) if self.gauge.wait_samples(n, timeout=5.0) else []
        if len(values) < n:
            raise ValueError(f"cannot check the pickup with the load cell ({when}): too few samples")
        return self.gauge.grams(sum(values) / len(values))

    BUSY_WAIT_S = 30.0          # how long a command from the path programmer waits for a busy printer
    BUSY_REPORT_S = 3.0         # ... telling it every this many seconds what it waits for

    def _wait_for_printer(self, what):
        """Worker thread: take the serial link (waiting up to BUSY_WAIT_S), telling the path
        programmer what the printer is busy with meanwhile. True = taken: the caller holds it and
        must release it (gantry_lock.release()) when done; checking and letting go again would let
        e.g. the start-up M334 slip in between and the command would then wait silently."""
        t0 = time.monotonic()
        next_report = t0 + 0.5
        while True:
            if gantry_lock.acquire(timeout=0.2):
                return True          # kept: nothing (e.g. the M334 at start-up) can slip in before us
            now = time.monotonic()
            if now - t0 > self.BUSY_WAIT_S:
                return False
            if now >= next_report:
                next_report = now + self.BUSY_REPORT_S
                text = f"Waiting to {what}: the printer is busy with {busy_text()}"
                self.link.send_status(True, text)
                self.root.after(0, lambda t=text: self.progress_label.config(text=t))

    def _refuse_busy(self, label, start):
        text = (f"{start}: after {self.BUSY_WAIT_S:.0f} s the printer is still busy with {busy_text()}. "
                "If that never ends, close the program and start it again.")
        self.link.send_goto_done(label, False, text)
        self.root.after(0, lambda: self.progress_label.config(text=text))

    def link_creep(self, msg):
        """Measure: bed up very slowly until the sensor just touches the object (load cell), then stay."""
        from touch import creep_to_contact, CREEP_FAST_SPEED, CREEP_SPEED
        try:
            fast_mm = max(0.0, float(msg.get("fast_mm", 0.0)))
            max_mm = float(msg.get("max_mm", 15.0))
            fast_speed = float(msg.get("fast_speed", CREEP_FAST_SPEED))
            speed = float(msg.get("speed", CREEP_SPEED))
            min_z = float(msg["min_z"]) if "min_z" in msg else None
        except (TypeError, ValueError):
            return
        if min_z is not None and not 0 <= min_z <= SETTINGS.printer.z_max:
            self.link.send_touch_done(False, "error", "Invalid calibrated contact-search limit.")
            return
        if not (0.01 <= speed <= 0.5 and 0.1 <= fast_speed <= 5.0):
            self.link.send_touch_done(False, "error", "Touch refused: slow speed 0.01-0.5 mm/s and fast "
                                                      "speed 0.1-5 mm/s")
            return
        if not 0 < max_mm <= 30 or fast_mm >= max_mm:
            self.link.send_touch_done(False, "error", "Touch refused: max 30 mm and the fast part shorter than the whole")
            return
        if not self._tared:
            self.link.send_touch_done(False, "error", "No force data from the load cell yet; wait a moment and try again.")
            return
        self.motion.halt()
        self._creep_cancel.clear()

        def work():
            if not self._wait_for_printer("touch the object"):
                self.link.send_touch_done(False, "error", f"Cannot touch: the printer is still busy with "
                                                          f"{busy_text()}.")
                return
            try:
                fo = SETTINGS.forces
                res = creep_to_contact(self.gauge, contact_g=fo.contact_g, max_force_g=fo.max_force_g,
                                       max_travel=max_mm, fast_mm=fast_mm, cancel=self._creep_cancel,
                                       speed=speed, fast_speed=fast_speed,
                                       on_status=lambda m: None, rise_g=fo.contact_rise_g,
                                       rise_s=fo.contact_rise_s, abs_g=fo.jog_stop_g,
                                       hold_s=fo.contact_hold_s, verify_s=fo.contact_verify_s,
                                       **({"min_z": min_z} if min_z is not None else {}))
                self.motion.halt()                       # next jog starts from the real position
                ok_text = "The sensor touches the object." + (
                    f" ({res.false_alarms} false contact(s) in the air ignored.)" if res.false_alarms else "")
                texts = {"ok": ok_text, "no_contact": res.message,
                         "overload": f"Too much force ({res.peak_g:.0f} g): stopped.", "aborted": "Stopped."}
                self.link.send_touch_done(res.status == "ok", res.status, texts.get(res.status, res.message),
                                          res.end_z, res.final_g, z_source=res.z_source)
                self.root.after(0, self.update_position_labels)
            finally:
                gantry_lock.release()      # held since _wait_for_printer
        threading.Thread(target=work, daemon=True).start()

    def link_step(self, msg):
        """Measure: press `mm` deeper (bed up), stop at stop_g grams."""
        from touch import press_step
        try:
            mm, stop_g = float(msg.get("mm", 0.1)), float(msg.get("stop_g", 300.0))
            min_z = float(msg["min_z"]) if "min_z" in msg else None
            staged = {key: float(msg["staged"][key]) for key in ("target_mm", "contact_z", "contact_force_g")} \
                if "staged" in msg else None
        except (KeyError, TypeError, ValueError):
            self.link.send_touch_done(False, "error", "Invalid indentation step.")
            return
        fo = SETTINGS.forces
        if min_z is not None and not 0 <= min_z <= SETTINGS.printer.z_max:
            self.link.send_touch_done(False, "error", "Invalid calibrated indentation limit.")
            return
        if not 0 < mm <= 1.0 or not 0 < stop_g < fo.max_force_g:
            self.link.send_touch_done(False, "error", f"Step refused: max 1 mm and the limit below {fo.max_force_g:g} g")
            return
        if staged is not None and not (
                min_z is not None and 0 <= min_z <= staged["contact_z"] <= SETTINGS.printer.z_max
                and 0 < staged["target_mm"] <= 200 and 0 <= staged["contact_force_g"] < fo.max_force_g):
            self.link.send_touch_done(False, "error", "Invalid staged indentation target.")
            return
        if not self._tared:
            self.link.send_touch_done(False, "error", "No force data from the load cell yet; wait a moment and try again.")
            return
        self.motion.halt()
        self._creep_cancel.clear()

        def work():
            if not self._wait_for_printer("press a step deeper"):
                self.link.send_touch_done(False, "error", f"Cannot press deeper: the printer is still busy "
                                                          f"with {busy_text()}.")
                return
            try:
                options = {"min_z": min_z} if min_z is not None else {}
                if staged is not None:
                    options["staged"] = staged
                res = press_step(self.gauge, step_mm=mm, stop_g=stop_g, max_force_g=fo.max_force_g,
                                 cancel=self._creep_cancel, **options)
                self.motion.halt()
                texts = {"overload": f"Too much force ({res.peak_g:.0f} g): stopped.", "aborted": "Stopped."}
                record = None if staged is None else {"moves": res.staged_moves or [],
                                                      "stop_reason": res.stop_reason}
                self.link.send_touch_done(res.status == "ok", res.status, texts.get(res.status, res.message),
                                          res.end_z, res.final_g, staged=record, z_source=res.z_source)
                self.root.after(0, self.update_position_labels)
            finally:
                gantry_lock.release()      # held since _wait_for_printer
        threading.Thread(target=work, daemon=True).start()

    SLIDE_MAX_MM = 5.0

    def link_slide(self, msg):
        """Measure: slide the head sideways (relative X/Y) with the sensor pressed in; Z stays.
        The force guard watches as always (a trip drops the bed and is reported as a status)."""
        from gantry_controls import move_relative
        label = str(msg.get("label", "slide"))
        try:
            dx, dy, feed = float(msg["dx"]), float(msg["dy"]), float(msg["feed"])
        except (KeyError, TypeError, ValueError):
            self.link.send_goto_done(label, False, "Slide refused: invalid message.")
            return
        if max(abs(dx), abs(dy)) > self.SLIDE_MAX_MM or not 30 <= feed <= 600:
            self.link.send_goto_done(label, False, f"Slide refused: at most {self.SLIDE_MAX_MM:g} mm, "
                                                   "speed 0.5-10 mm/s.")
            return
        if not self._tared or telemetry_problem(self.gauge) is not None:
            self.link.send_goto_done(label, False, "Slide refused: no fresh load cell data.")
            return
        self.motion.halt()

        def work():
            if not self._wait_for_printer("slide the sensor sideways"):
                return self._refuse_busy(label, "Cannot slide")
            try:
                x, y, _z = read_position()
                (x0, x1), (y0, y1) = SETTINGS.printer.travel
                if not (x0 <= x + dx <= x1 and y0 <= y + dy <= y1):
                    self.link.send_goto_done(label, False, f"Slide refused: X{x + dx:.2f} Y{y + dy:.2f} is "
                                                           "outside the travel limits.")
                    return
                move_relative(dx, dy, 0.0, XYfeed=feed, label=f"sliding the sensor sideways ({label})")
                self.link.send_goto_done(label, True, f"Slid {dx:+.2f} / {dy:+.2f} mm (X / Y).")
            except Exception as e:      # noqa: BLE001
                self.link.send_goto_done(label, False, f"Slide failed: {e}")
            finally:
                gantry_lock.release()      # held since _wait_for_printer
                self.root.after(0, self.update_position_labels)
        threading.Thread(target=work, daemon=True).start()

    def link_manual_jog(self, msg):
        from gantry_controls import move_relative
        from pathprogrammer.ipc import JOG_MIN_MM, JOG_MAX_MM, MANUAL_JOG, MANUAL_JOG_MAX_FORCE_G

        def done(ok, text):
            self.link.send_goto_done(MANUAL_JOG, ok, text)

        axis = msg.get("axis")
        try:
            distance = round(float(msg["distance"]), 3)
            minimum = JOG_MIN_MM[axis]
            limit = float(msg.get("force_limit_g", SETTINGS.forces.jog_stop_g))
        except (KeyError, TypeError, ValueError):
            return done(False, "Invalid jog request.")
        if not minimum <= abs(distance) <= JOG_MAX_MM:
            return done(False, f"{axis.upper()} step must be {minimum:g}–{JOG_MAX_MM:g} mm.")

        if not 1 <= limit <= MANUAL_JOG_MAX_FORCE_G:
            return done(False, f"Bed-up limit must be 1–{MANUAL_JOG_MAX_FORCE_G:g} g.")

        self._creep_cancel.clear()
        if axis == "z" and distance < 0:
            self._manual_trip_g = limit

        def work():
            # A manual click should never queue behind another workflow or metrics setup.
            if not gantry_lock.acquire(blocking=False):
                return done(False, f"The printer is busy with {busy_text()}.")
            try:
                if self.motion.pending:
                    return done(False, "Wait for the other jog to finish.")
                if not _connected():  # read_position would open a new USB connection
                    return done(False, "Printer disconnected. Check homing before reconnecting.")
                index = "xyz".index(axis)
                before = read_position()
                low, high = (*SETTINGS.printer.travel, (0, SETTINGS.printer.z_max))[index]
                if not low <= round(before[index] + distance, 3) <= high:
                    return done(False, f"{axis.upper()} target is outside the configured travel ({low:g}–{high:g} mm).")
                fresh = self._tared and telemetry_problem(self.gauge) is None
                force = self.gauge.force_g(GUARD_WINDOW) if fresh else None
                refusal = bed_up_refusal(distance if axis == "z" else 0, force, limit)
                if refusal:
                    return done(False, refusal)
                self.motion.halt()       # discard the calibration jogger's cached target
                delta = tuple(distance if a == axis else 0 for a in "xyz")
                move_relative(*delta, XYfeed=300, Zfeed=120, label=MANUAL_JOG, precision=3,
                              cancel=self._creep_cancel)
                after = read_position()
                if self._creep_cancel.is_set():
                    return done(False, "Jog stopped.")
                if math.isclose(after[index], before[index], abs_tol=0.001):
                    return done(False, f"No {axis.upper()} movement reported. Check homing and travel limits.")
                coordinates = "  ".join(f"{a} {v:.3f}" for a, v in zip("XYZ", after))
                done(True, f"Position (mm)   {coordinates}")
            except InterruptedError:
                done(False, "Jog stopped.")
            except Exception as e:
                done(False, f"Jog failed: {e}")
            finally:
                gantry_lock.release()

        threading.Thread(target=work, daemon=True).start()

    def link_jog(self, msg):
        try:
            dx, dy, dz = float(msg["dx"]), float(msg["dy"]), float(msg["dz"])
            feed = float(msg["feed"])
        except (KeyError, TypeError, ValueError):
            return
        if max(abs(dx), abs(dy), abs(dz)) > 10 or not 30 <= feed <= 1200:
            self.link.send_status(False, "Jog refused: steps up to 10 mm, speed 0.5-20 mm/s")
            return
        # stale data (the UDP stream stopped) counts as no data: bed up refused, bed down allowed
        fresh = self._tared and telemetry_problem(self.gauge) is None
        force = self.gauge.force_g(16) if fresh else None
        refusal = bed_up_refusal(dz, force, SETTINGS.forces.jog_stop_g)
        if refusal:
            self.link.send_status(False, refusal)
            self.root.after(0, lambda: self.progress_label.config(text=refusal))
            return
        # the serial lock taken while no jog is queued: something else waits (e.g. M334 for a
        # confirmation on the printer's screen); queued jogs would only pile up behind it
        if self.motion.pending == 0:
            if not gantry_lock.acquire(blocking=False):
                self.link.send_status(False, f"The printer is still busy with {busy_text()}.")
                return
            gantry_lock.release()
        try:
            self.motion.nudge(dx, dy, dz, feed)
        except Exception as e:
            self.link.send_status(False, f"Jog failed: {e}")
            return
        self.update_position_labels()

    def send_position(self, point):
        def work():
            ok = False
            try:
                # actual position from the metrics stream (what the "Current" label shows), if it is
                # fresh (it once stopped updating after a print); M114 only reports the commanded
                # position, which equals it once the head stands still
                p = [self.gauge.live_pos(k) for k in "xyz"]
                if None not in p:
                    x, y, z = p
                elif self.motion.pending == 0:
                    x, y, z = self.motion.read_position()
                else:
                    raise RuntimeError("the head is still moving; wait until it stands still")
                ok = self.link.send_position(point, x, y, z)
                text = f"Sent {point.replace('_', ' ')}: X{x:.2f} Y{y:.2f}" if ok else "Path programmer not connected"
            except Exception as e:
                text = f"Send failed: {e}"
            if not ok:
                self.link.send_status(False, text)
            self.root.after(0, lambda: self.progress_label.config(text=text))
        threading.Thread(target=work, daemon=True).start()

    def _on_motion_idle(self):
        if self.state == State.CALIBRATING:
            self.root.after(0, self.refresh_preview)

    def _on_guard_trip(self):
        from pathprogrammer.ipc import GUARD_STATUS
        self.motion.halt()      # drop queued nudges
        self.root.after(0, lambda: self.alert("FORCE LIMIT: bed dropped"))
        if self.link is not None:   # hidden calibrator: the path programmer shows why the bed dropped
            import gantry_controls
            level = gantry_controls.last_trip["level_g"] or SETTINGS.forces.guard_trip_g
            during = gantry_controls.last_trip["during"]
            self.link.send_status(False, f"{GUARD_STATUS}: more than {level:.0f} g measured"
                                         f"{f' during the {during}' if during else ''}, "
                                         f"bed dropped at most {SETTINGS.forces.guard_drop_mm:.0f} mm. It drops "
                                         "again only after a new move.")

    def _on_telemetry(self, problem):
        """From the force guard: the load cell data was lost (it stopped all motion) or is back."""
        from pathprogrammer.ipc import TELEMETRY_STATUS
        if problem is None:
            text = f"{TELEMETRY_STATUS}: load cell data is back."
            self.root.after(0, lambda: self.progress_label.config(text=text))
        else:
            self.motion.halt()      # drop queued nudges
            text = f"{TELEMETRY_STATUS}: {problem} All motion was stopped."
            self.root.after(0, lambda: self.alert("LOAD CELL DATA LOST: motion stopped"))
        if self.link is not None:
            self.link.send_status(problem is None, text)

    ALERT_S = 10.0          # how long an alert stays
    ALERT_BLINK_MS = 400

    def alert(self, text):
        """Flashing message (white on red <-> black on default) in the bottom label, cleared
        after ALERT_S. A new alert restarts the time."""
        self._alert_end = time.monotonic() + self.ALERT_S
        self.progress_label.config(text=text, font=("Arial", 14, "bold"))
        if self._alert_job is None:
            self._blink(True)

    def _blink(self, on):
        lbl = self.progress_label
        if time.monotonic() >= self._alert_end:
            lbl.config(text="", bg=self._label_bg, fg="black", font=self._label_font)
            self._alert_job = None
            return
        lbl.config(bg="red" if on else self._label_bg, fg="white" if on else "black")
        self._alert_job = self.root.after(self.ALERT_BLINK_MS, self._blink, not on)

    def _on_motion_error(self, err):
        self.root.after(0, lambda: self.report_error("Printer", str(err)))


    # --- Load cell display ---

    def start_gauge(self):
        """Turn on the printer's metrics stream in a background thread: M334 waits until the printer
        is confirmed on its own screen when the metrics address changed, and doing that here in the
        Tk thread froze the whole window (no jogging, no 'Rijd erheen')."""
        if self._gauge_running:
            return
        self._gauge_running = True
        self.progress_label.config(text="Connecting to the printer for the force data... If the printer asks "
                                        "on its screen to confirm the metrics address, confirm it there.")

        def work():
            try:
                enable_metrics()
            except Exception as e:
                msg = str(e)

                def failed():
                    self._gauge_running = False
                    self.progress_label.config(text=f"No force data: {msg}")
                    if self.link is not None:
                        self.link.send_printer_ready(False, msg)
                    self.report_error("No force data", msg)
                self.root.after(0, failed)
                return

            # the printer only streams pos_x/y/z while moving: start from M114 (exact when idle)
            try:
                pos = read_position()
            except Exception as e:
                print(f"Initial position read failed: {e}")
                if self.link is not None:
                    self.link.send_printer_ready(False, f"Initial position read failed: {e}")
                pos = None

            def started():
                self.gauge.start()
                if pos:
                    if self.link is not None:
                        self.link.send_printer_ready(True)
                    for k, v in zip("xyz", pos):
                        if self.gauge.pos[k] is None:
                            self.gauge.pos[k] = v
                self.poll_gauge()
                self.progress_label.config(text="Printer connected; force data is coming in.")
            self.root.after(0, started)
        threading.Thread(target=work, daemon=True).start()

    def get_smoothing(self):
        try:
            return max(1, min(300, int(self.smooth_var.get())))
        except ValueError:
            return 1

    def get_line_value(self):
        try:
            return float(self.line_var.get())
        except ValueError:
            return None      # empty or invalid -> no line

    def poll_gauge(self):
        ZERO_Y = CANVASHEIGHT * 3/4         # zero line, a quarter from the bottom
        UP_ROOM = ZERO_Y - 5                # px available above zero
        DOWN_ROOM = CANVASHEIGHT / 4 - 5    # px available below zero
        self.update_position_labels()
        if self.gauge.drain():
            s = self.gauge.grams(self.gauge.view_smoothed(self.get_smoothing()))  # grams, like the label and the line
            # same 16-sample window as the force guard (a 300-sample average hid ~100 ms jabs of
            # 800 g as ~80-250 g), plus the peak over the buffered history (~3 s)
            now = self.gauge.force_g(GUARD_WINDOW)
            if now is not None:
                hist = self.gauge.grams(self.gauge.view_smoothed(GUARD_WINDOW))
                peak = max(hist, key=abs) if hist else now
                self.force_var.set(f"{now:+.0f}")
                self.peak_var.set(f"{peak:+.0f}")
                self.peak_label.config(fg="red" if abs(peak) > GUARD_TRIP_G * 0.8 else "black")
            c = self.gauge_canvas
            c.delete("all")
            # tare automatically once enough data points are in
            if not self._tared and len(self.gauge.samples) >= 50:
                self._tared = self.gauge.tare()
                if self._tared:
                    # over 500 g: stop everything and drop the bed until under 50 g, plus extra_s
                    # (only armed once tared, the raw offset would trip it)
                    force_guard(self.gauge, trip_g=SETTINGS.forces.guard_trip_g,
                                release_g=SETTINGS.forces.guard_release_g, window=GUARD_WINDOW,
                                on_trip=self._on_guard_trip, max_drop=SETTINGS.forces.guard_drop_mm,
                                on_telemetry=self._on_telemetry,
                                manual_trip_g=lambda: self._manual_trip_g)
            if len(s) > 1:
                lv = self.get_line_value()
                peak_up = max(max(s), 0)
                peak_dn = max(-min(s), 0)
                if lv is not None:
                    peak_up = max(peak_up, lv)
                    peak_dn = max(peak_dn, -lv)
                step = CANVASWIDTH / (len(s) - 1)
                half = max(peak_up / UP_ROOM, peak_dn / DOWN_ROOM, 50.0 / 55)   # units per pixel
                to_y = lambda v: ZERO_Y + v / half

                # zero line (solid)
                y0 = to_y(0)
                if 0 <= y0 <= CANVASHEIGHT:
                    c.create_line(0, y0, CANVASWIDTH, y0, fill="cyan")
                    c.create_text(4, y0 - 7, text="0", fill="cyan", anchor="w")

                # user line (dashed)
                if lv is not None:
                    yl = to_y(-lv)
                    if 0 <= yl <= CANVASHEIGHT:
                        c.create_line(0, yl, CANVASWIDTH, yl, fill="cyan", dash=(3, 4))
                        c.create_text(CANVASWIDTH - 4, yl - 7, text=f"{lv:g}", fill="cyan", anchor="e")

                pts = []
                for i, v in enumerate(s):
                    pts += [i * step, to_y(v)]
                c.create_line(*pts, fill="orange", width=1)
        self._stream_force()
        self.root.after(30, self.poll_gauge)

    FORCE_STREAM_S = 0.1        # the path programmer's graph gets the force 10x per second

    def _stream_force(self):
        """Send the tared force to the path programmer for its live graph (pressing = positive)."""
        if self.link is None or not self._tared or telemetry_problem(self.gauge):
            return          # no stream on stale data: the path programmer sees the force go stale
        now = time.monotonic()
        if now - getattr(self, "_last_force_sent", 0.0) < self.FORCE_STREAM_S:
            return
        self._last_force_sent = now
        g = self.gauge.force_g(GUARD_WINDOW)
        if g is not None:       # t: when its newest sample arrived, in the acquisition clock (perf_counter)
            self.link.send_force(-g, t=getattr(self.gauge, "last_sample_pc", None), n=GUARD_WINDOW,
                                 samples=self._new_force_samples(), scale=strain_gauge.SCALE,
                                 tare=self.gauge.offset)

    def _new_force_samples(self):
        """Every load cell sample since the previous force message, [t, g, raw]: the Measure
        procedure keeps them as each part's force trace (procedure.json points[].force_trace)."""
        since = getattr(self.gauge, "since", None)
        if since is None:
            return None
        new = since(getattr(self, "_force_sample_no", 0))
        if new:
            self._force_sample_no = new[-1][0]
        off = self.gauge.offset
        return [(t, -strain_gauge.SCALE * (v - off), v) for _n, t, v in new]

    # --- Load cell calibration ---

    def open_calibration_window(self):
        self.calib_win.deiconify()
        self.calib_win.lift()

    def collect_point_blocking(self, smoothing=32, samples=100, delay=0.02):
        """Runs in a worker thread; only reads gauge state, doesn't touch Tk."""
        vals = []
        for _ in range(samples):
            s = self.gauge.view_smoothed(smoothing)
            if s:
                vals.append(s[-1])
            time.sleep(delay)
        if not vals:
            raise RuntimeError("No samples collected")
        return sum(vals) / len(vals)

    def start_calibration_point(self):
        self.progress_label.config(text="Collecting calibration point...")
        result = {}

        def work():
            try:
                result["reading"] = self.collect_point_blocking()
            except Exception as e:
                result["error"] = str(e)

        threading.Thread(target=work, daemon=True).start()

        # dialog opens immediately, in parallel with the sampling thread above —
        # read the scale and type the value right away
        weight = simpledialog.askfloat("Weight", "Grams on the scale right now:", parent=self.calib_win)

        def finish():
            if "error" in result:
                self.progress_label.config(text=f"Failed: {result['error']}")
                return
            if "reading" not in result:
                self.root.after(200, finish)   # thread not done yet, check again shortly
                return
            if weight is None:
                self.progress_label.config(text="Point discarded.")
                return
            r = result["reading"]
            self._calib_points.append((r, weight))
            self.refresh_calib_listbox()
            self.progress_label.config(text=f"Point {len(self._calib_points)}: reading {r:.2f} -> {weight:g} g")

        finish()

    # --- Automatic load cell calibration (loadcell_cal.py) ---

    def auto_loadcell_calibration(self):
        """Scale under the sensor: per point tare, touch, press to the target, ask the scale."""
        import loadcell_cal as lc
        if not self._tared:
            messagebox.showwarning("Load cell calibration", "No force data from the load cell yet.",
                                   parent=self.calib_win)
            return
        max_g = simpledialog.askfloat("Load cell calibration", "Up to how many grams? (at most 1000)",
                                      parent=self.calib_win, initialvalue=lc.MAX_G, minvalue=50, maxvalue=1000)
        if max_g is None:
            return
        n = simpledialog.askinteger("Load cell calibration", "How many points?", parent=self.calib_win,
                                    initialvalue=lc.N_POINTS, minvalue=2, maxvalue=30)
        if n is None:
            return
        if not messagebox.askokcancel(
                "Load cell calibration",
                "Put the scale under the sensor and switch it on (zero it with nothing on it).\n"
                "Jog the sensor to a few mm (at most 15) above the middle of the scale.\n\n"
                f"The printer then makes {n} points up to {max_g:g} g: for each it lifts the sensor off the "
                "scale, tares, touches the scale and presses until the load cell reads the target, and "
                "then holds still and asks what the scale reads.\n\nStart?", parent=self.calib_win):
            return
        self._lc_cancel.clear()
        self.auto_lc_btn.config(state="disabled")
        self.auto_lc_stop.config(state="normal")
        self.motion.halt()

        def status(text):
            self.root.after(0, lambda: (self.auto_lc_label.config(text=text),
                                        self.progress_label.config(text=text)))

        def ask(q):
            self.root.after(0, lambda: self._ask_scale(q))

        def work():
            points, error = [], None
            try:
                hw = lc.GaugeHardware(self.gauge, SETTINGS, self._lc_cancel)
                points = lc.run(hw, ask, status, max_g=max_g, n=n, cancel=self._lc_cancel)
            except Exception as e:                       # noqa: BLE001  shown to the user
                error = str(e)
            self.root.after(0, lambda: self._auto_lc_done(points, error, max_g))
        threading.Thread(target=work, daemon=True).start()

    def _ask_scale(self, q):
        v = simpledialog.askfloat(
            "Scale reading",
            f"Point {q.index + 1}: the sensor holds still, the load cell reads about {q.load_cell_g:.0f} g.\n\n"
            "What does the scale read now (g)?\n(Cancel stops the calibration.)",
            parent=self.calib_win, minvalue=0, maxvalue=5000)
        q.answer(v)

    def _auto_lc_done(self, points, error, max_g=None):
        import loadcell_cal as lc
        import strain_gauge
        self.auto_lc_btn.config(state="normal")
        self.auto_lc_stop.config(state="disabled")
        if len(points) < 2:
            text = error or "Stopped before two points were measured: nothing changed."
            self.auto_lc_label.config(text=text)
            if error:
                messagebox.showerror("Load cell calibration", error, parent=self.calib_win)
            return
        result = lc.fit(points, max_g)
        folder = Path(__file__).resolve().parent / "logs" / f"loadcell_calibration_{datetime.now():%Y-%m-%d_%H-%M-%S}"
        old = strain_gauge.SCALE
        plot = lc.save(points, result, folder, old)
        self._show_plot(plot)
        summary = (f"{len(points)} points{' (stopped early: ' + error + ')' if error else ''}.\n"
                   f"New scale {result.scale:.5f} g per unit (was {old:.5f}): a line through zero on "
                   f"{result.points} points up to {max_g:g} g, RMSE {result.rmse_g:.1f} g, worst "
                   f"{result.worst_g:.1f} g.\n"
                   + ("" if result.straight else "Warning: the points bend away from a straight line, "
                      "see the graph.\n")
                   + f"Graph and points: {folder}")
        self.auto_lc_label.config(text=summary)
        if messagebox.askyesno("Load cell calibration", summary + "\n\nUse the new scale (write it to "
                               "calibration.json)?", parent=self.calib_win):
            lc.write_scale(result, strain_gauge.CALIB_FILE, folder.relative_to(Path(__file__).resolve().parent))
            strain_gauge.SCALE = result.scale                   # in use from now on, here too
            self.auto_lc_label.config(text=summary + "\nSaved in calibration.json.")

    def _show_plot(self, path):
        win = tk.Toplevel(self.root)
        win.title("Load cell calibration")
        img = Image.open(path)
        img.thumbnail((900, 850))
        photo = ImageTk.PhotoImage(img)
        lbl = tk.Label(win, image=photo)
        lbl.image = photo                                        # keep a reference
        lbl.pack()

    def finish_calibration(self):
        if len(self._calib_points) < 2:
            messagebox.showwarning("Calibration", "Collect at least 2 points first.")
            return
        readings, grams = zip(*self._calib_points)
        a, b = np.polyfit(readings, grams, 1)
        residuals = [g - (a * r + b) for r, g in zip(readings, grams)]
        rmse = (sum(r**2 for r in residuals) / len(residuals)) ** 0.5
        self.calib_a, self.calib_b = a, b
        messagebox.showinfo("Calibration", f"grams = {a:.6f} * reading + {b:.4f}\nRMSE: {rmse:.3f} g")

    def plot_calibration(self):
        if not self._calib_points:
            messagebox.showwarning("Calibration", "No points collected yet.")
            return
        import matplotlib
        matplotlib.use("TkAgg")
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

        readings, grams = zip(*self._calib_points)
        win = tk.Toplevel(self.root)
        win.title("Load cell calibration")
        fig, ax = plt.subplots(figsize=(5, 4))
        ax.scatter(readings, grams, label="measured points")
        if self.calib_a is not None:
            xs = np.linspace(min(readings), max(readings), 100)
            ax.plot(xs, self.calib_a * xs + self.calib_b, color="orange",
                    label=f"fit: {self.calib_a:.4f}x + {self.calib_b:.2f}")
        ax.set_xlabel("Load cell reading")
        ax.set_ylabel("Grams")
        ax.legend()
        ax.grid(True, alpha=0.3)
        canvas = FigureCanvasTkAgg(fig, master=win)
        canvas.draw()
        canvas.get_tk_widget().pack(fill="both", expand=True)

    def refresh_calib_listbox(self):
        self.calib_listbox.delete(0, tk.END)
        for r, g in self._calib_points:
            self.calib_listbox.insert(tk.END, f"reading {r:.2f}  ->  {g:g} g")
        self.calib_pts_label.config(text=f"{len(self._calib_points)} points collected")

    def delete_calibration_point(self):
        sel = self.calib_listbox.curselection()
        if not sel:
            messagebox.showinfo("Delete point", "Select a point in the list first you fool")
            return
        del self._calib_points[sel[0]]
        self.refresh_calib_listbox()

    # --- Imaging workflow ---

    def choose_folder(self):
        path = filedialog.askdirectory()
        if path:
            self.output_dir = path
            #set_photo_folder(path)
            #playsound(script_folder / "folderselect.mp3")
            self.folder_label.config(text=f"Output: {path}")

    def start_calibration(self):
        if not self.output_dir:
            messagebox.showwarning("Missing folder", "Please choose an output folder first.")
            return
        self.state = State.CALIBRATING
        self.confirm_btn.config(state="normal")
        self.refresh_preview()

    def refresh_preview(self):
        if self._capturing:
            return
        self._capturing = True
        print('Image would be made now')
        """
        def work():
            try:
                img = Image.fromarray(single_image()).resize((400, 300))
            except Exception:
                img = None
            self.root.after(0, lambda: self._show_preview(img))
        threading.Thread(target=work, daemon=True).start()
        """

    def _show_preview(self, img):
        self._capturing = False
        if img is not None:
            self.tk_img = ImageTk.PhotoImage(img)
            self.preview_label.config(image=self.tk_img, text="")

    def confirm(self):
        self.state = State.CONFIRMED
        self.capture_btn.config(state="normal")
        self.confirm_btn.config(state="disabled")
        #playsound(script_folder / "calibrationcomplete.mp3")
        messagebox.showinfo("Calibration confirmed", "Please insert program or start below")

    def start_bulk_capture(self):
        self.state = State.CAPTURING
        self.capture_btn.config(state="disabled")

    def on_capture_done(self):
        self.progress_label.config(text="Done!")
        messagebox.showinfo("Finished", f"Images saved to {self.output_dir}")

    def home_axes(self):
        """HOME AXES: refused while the sensor is on the head or its place is unknown (dock.py) unless
        the user confirms it is back in its holder."""
        dock_state, dock_reason = dock.read_state()
        if dock_state != dock.IN_HOLDER:
            why = ("The app thinks the sensor is on the head (picked up from its holder)."
                   if dock_state == dock.ON_HEAD else
                   f"The app does not know where the sensor is ({dock_reason}).")
            if not messagebox.askyesno(
                    "Where is the sensor?",
                    why + " Homing with it on drives it into the front of the printer: the printer homes "
                    "Y towards the door first.\n\nLook at the printer: is the sensor in its holder (NOT on "
                    "the head), and is the head right of the holder?"):
                return
            try:
                dock.set_sensor_on_head(False, "confirmed in the holder (calibrator)")
            except dock.DockStateError as e:
                messagebox.showerror("Home", str(e))
                return
        try:
            home()
        except Exception as e:
            messagebox.showerror("Home", str(e))

    def on_close(self):
        if gantry_lock.acquire(blocking=False):      # give the X/Y idle release back (home_xy kept them on)
            try:                                     # ... unless the sensor is on: then the head must stay homed
                if _connected():                     # never reopen a failed USB connection on exit
                    send_gcode("M84 S120" if dock.sensor_in_holder() else f"M84 S{XY_HOLD_S}", timeout=2)
            except Exception:
                pass
            finally:
                gantry_lock.release()
        _stop.set()             # stop the probe and any chunked move
        self.motion.halt()
        quickstop()             # M410 straight away; no thread that could keep the port busy
        self.gauge.stop()
        if self.link is not None:
            self.link.close()
        self.root.destroy()
        # release the serial port now, even if a command is still waiting for its 'ok';
        # otherwise the process can stay alive without a window and keep the port locked
        disconnect()


def main():
    from sleep_inhibitor import GUIDANCE, SleepInhibitor, SleepInhibitionError

    parser = argparse.ArgumentParser()
    parser.add_argument("--link", type=int, help="path programmer port (set by pathprogrammer)")
    parser.add_argument("--hidden", action="store_true", help="no window (the path programmer's wizard drives it)")
    args = parser.parse_args()
    root = tk.Tk()
    if args.hidden and args.link:
        root.withdraw()
    inhibitor = SleepInhibitor()
    try:
        inhibitor.acquire()
    except SleepInhibitionError as exc:
        messagebox.showerror("Sleep prevention unavailable", f"{exc}\n\n"
                             "The calibrator will not start. Check your OS power management "
                             f"and installed requirements.\n\n{GUIDANCE}", parent=root)
        root.destroy()
        return 1
    try:
        link = None
        if args.link:
            from pathprogrammer.ipc import CalibratorClient
            link = CalibratorClient(args.link, start=False)     # hello only once it can take commands
        app = App(root, link, hidden=args.hidden)
        root.title(root.title() + " — Sleep prevention requested")
        if link is None:                # launched by the path programmer: that one watches already
            import printer_watch
            printer_watch.start_usb_watch()   # USB plug/unplug of the printer into the serial log
        if link is not None:
            link.on_message = lambda msg: root.after(0, app.on_link_message, msg)
            import gantry_controls      # what the serial link is doing, for the path programmer's Activity box
            gantry_controls.activity_listeners.append(lambda label, cmd: link.send_activity(label, cmd))
            if args.hidden:
                # without a window nobody can close it: when the path programmer is gone (closed or
                # crashed), close too, or it keeps the printer's USB port and the force data to itself
                link.on_lost = lambda: root.after(0, app.on_close)
            link.start()
        root.mainloop()
        return 0
    finally:
        try:
            disconnect()
        finally:
            inhibitor.release()


if __name__ == "__main__":
    raise SystemExit(main())
