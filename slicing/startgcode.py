"""A faster start of each print (fewer bed probe points, no wait for the bed frame to warm up) and a
purge line the nozzle can reach.

Prusa's start G-code (slicing/profiles/coreone.ini) runs `G29 P1`, which probes every probe-grid
point in the first layer's area enlarged by one grid step (~30 mm) all round: 7 x 6 = 42 points on
our plates. And `G29 G` waits until the whole bed frame is within 1 degC of the bed target, which
takes minutes from a cold bed.

Instead each spot in machine_settings.toml [printing] bed_probe_points is probed on its own
(`G29 P1 X Y W H` with a small box around one grid point; `C` keeps the points probed before),
and the start G-code's own `G29 P3.2` / `G29 P3.13` fill in the rest of the mesh from them.
The result is written as an extra .ini that PrusaSlicer loads after the profile.

Purge: Prusa draws the purge line at the very front right (X 249 -> 199, Y -2.5, the nozzle
cleaning G29 P9 at X 208 and a probe box at Y 0..20). The X spacer block stops the nozzle at
X 201, so all of that ends up squeezed against the limit and the parts start with an empty
nozzle. Every X of the purge part is shifted so the line starts at [printing] purge_start_x, its
Y becomes purge_y, and the purge place's probe box moves along (machine_settings checks the spot).
"""
import re
from pathlib import Path

# Probe grid of the team firmware (Cubey00/prusa-direct-drive-firmware,
# include/marlin/Configuration_COREONE.h / _adv.h, ubl_G29.cpp probe_major_points):
# a 21 x 21 mesh from MESH_MIN to MESH_MAX; G29 P1 probes only every 3rd point, skipping the border.
# MESH_MIN_Y = max(15 - Y_BED_SIZE / 18, Y_MIN_POS + 1): 43 with the front Y spacer (travel from Y 42),
# 15 - 220 / 18 = 2.78 since it is gone (Y_STOP_SPACER 0, travel from Y -19, as the printer runs it;
# NOTE: the firmware's GitHub master still has Y_STOP_SPACER 61).
MESH_MIN = (2.0, 15.0 - 220.0 / 18)   # MESH_MIN_X, MESH_MIN_Y
MESH_MAX = (198.0, 220.0 - (15.0 - 220.0 / 18))   # MESH_MAX_X (travel ends at X 201), MESH_MAX_Y
GRID_POINTS = 21
GRID_BORDER = 1
GRID_MAJOR_STEP = 3
BOX = 2.0                     # mm around a grid point: catches that point only

PROBE_LINE = "G29 P1 ; invalidate mbl & probe print area"
ABSORB_LINE = "G29 G ; absorb heat"
INI_NAME = "start_gcode.ini"
PURGE_REF_X = 249.0           # where Prusa's purge starts (G0 X249 Y-2.5 Z15 ...)
PURGE_REF_Y = "Y-2.5"
PURGE_LENGTH = 50.0           # 249 -> 199
NOZZLE_CLEAN = "G29 P9 X208 Y-2.5 W32 H4"
PURGE_PROBE = "G29 P1 X150 Y0 W100 H20 C ; probe near purge place"
PURGE_START = "; prepare for purge"
PURGE_END = "M591 R ; restore stuck detection"


def probe_grid():
    """X and Y positions (bed mm) of the points G29 P1 can probe."""
    def axis(i):
        step = (MESH_MAX[i] - MESH_MIN[i]) / (GRID_POINTS - 1)
        return [MESH_MIN[i] + k * step for k in range(GRID_BORDER, GRID_POINTS - GRID_BORDER, GRID_MAJOR_STEP)]
    return axis(0), axis(1)


def snap(points):
    """Nearest probe-grid point for each (x, y), without duplicates, in the given order."""
    xs, ys = probe_grid()
    out = []
    for x, y in points:
        p = (min(xs, key=lambda v: abs(v - x)), min(ys, key=lambda v: abs(v - y)))
        if p not in out:
            out.append(p)
    return out


def probe_commands(points):
    """G-code lines probing only these spots: the first one clears the old mesh, the rest add to it."""
    lines = []
    for i, (x, y) in enumerate(snap(points)):
        keep = "" if i == 0 else " C"
        lines.append(f"G29 P1 X{x - BOX:.1f} Y{y - BOX:.1f} W{2 * BOX:g} H{2 * BOX:g}{keep} "
                     f"; probe near X{x:.1f} Y{y:.1f}")
    return lines


def _shift_x(line, dx, y):
    """X values moved by dx and the purge Y replaced, in one G-code line (comment kept)."""
    code, sep, comment = line.partition(";")
    code = re.sub(r"X(-?\d+(?:\.\d+)?)", lambda m: f"X{float(m.group(1)) + dx:g}", code)
    code = code.replace(PURGE_REF_Y, f"Y{y:g}")
    return code + sep + comment


def move_purge(lines, start_x, y, mesh_min_y=MESH_MIN[1]):
    """The purge part of the start G-code moved to start at start_x, at height y (in place).
    Returns a note, or None if the profile's purge was not recognised."""
    if PURGE_START not in lines or PURGE_END not in lines:
        return None
    dx = start_x - PURGE_REF_X
    i0, i1 = lines.index(PURGE_START), lines.index(PURGE_END)
    for i in range(i0, i1):
        if lines[i].startswith(("G0", "G1")):
            lines[i] = _shift_x(lines[i], dx, y)
    if NOZZLE_CLEAN in lines:
        lines[lines.index(NOZZLE_CLEAN)] = _shift_x(NOZZLE_CLEAN, dx, y)
    if PURGE_PROBE in lines:
        # a 20 mm deep box at the purge line, from the front of the mesh at the earliest (Prusa's: Y 0..20)
        x0 = start_x - PURGE_LENGTH - 10
        y0 = min(max(mesh_min_y, y - 8), MESH_MAX[1] - 20)
        h = min(max(y + 8, y0 + 20), MESH_MAX[1]) - y0
        lines[lines.index(PURGE_PROBE)] = (f"G29 P1 X{x0:g} Y{y0:.1f} W{PURGE_LENGTH + 20:g} "
                                           f"H{h:.1f} C ; probe near purge place")
    return f"purge line X{start_x:g} -> X{start_x - PURGE_LENGTH:g} at Y{y:g}"


def adapt(start_gcode, probe_points, wait_for_bed_frame, purge=None):
    """The profile's start_gcode value (as in the .ini: lines joined by a literal '\\n') with the
    probing, the bed-frame wait and (purge = (start_x, y)) the purge line replaced.
    Returns (new value, notes about what changed)."""
    lines = start_gcode.split("\\n")
    notes = []
    if purge is not None:
        note = move_purge(lines, *purge)
        notes.append(note or "purge line unchanged: not recognised in the profile")
    if probe_points:
        if PROBE_LINE in lines:
            i = lines.index(PROBE_LINE)
            cmds = probe_commands(probe_points)
            lines[i:i + 1] = cmds
            notes.append(f"bed probing: {len(cmds)} points")
        else:
            notes.append(f"bed probing unchanged: '{PROBE_LINE}' not found in the profile")
    if not wait_for_bed_frame:
        if ABSORB_LINE in lines:
            lines[lines.index(ABSORB_LINE)] = "; no wait for the bed frame to warm up (machine_settings.toml)"
            notes.append("no wait for the bed frame")
        else:
            notes.append(f"bed frame wait unchanged: '{ABSORB_LINE}' not found in the profile")
    return "\\n".join(lines), notes


END_MOTORS_OFF = "M84 X Y E ; disable motors"
XY_KEEP_S = 3600


def adapt_end(end_gcode):
    """The profile's end_gcode with X/Y left powered: the head then still knows where it is when
    it fetches the sensor from its holder after the print ("Pick up sensor head", dock.py), so it
    never has to home with the sensor on. The firmware would release them after 2 min idle, so the
    idle release is set to XY_KEEP_S. The profile's park (X242 Y211, clamped to the travel) leaves
    the head right of the holder. Returns (new value, notes)."""
    lines = end_gcode.split("\\n")
    if END_MOTORS_OFF not in lines:
        return end_gcode, [f"end G-code unchanged: '{END_MOTORS_OFF}' not found in the profile"]
    i = lines.index(END_MOTORS_OFF)
    lines[i:i + 1] = ["M84 E ; extruder off; X/Y stay on so the head keeps its position for the sensor pickup",
                      f"M84 S{XY_KEEP_S} ; release X/Y only after {XY_KEEP_S // 60} min idle"]
    return "\\n".join(lines), [f"X/Y stay powered {XY_KEEP_S // 60} min after the print (sensor pickup)"]


def write_start_ini(profile_values, out_dir, printing):
    """INI_NAME in out_dir with the adapted start_gcode and end_gcode, or None if nothing changes.
    printing: machine_settings Printing. Returns (path or None, notes)."""
    start = profile_values.get("start_gcode")
    end = profile_values.get("end_gcode")
    notes, text = [], ""
    if start is None:
        notes.append("start G-code unchanged: the profile has none")
    else:
        new, more = adapt(start, printing.bed_probe_points, printing.wait_for_bed_frame,
                          (printing.purge_start_x, printing.purge_y))
        notes += more
        if new != start:
            text += f"start_gcode = {new}\n"
    if end is not None:
        new_end, more = adapt_end(end)
        notes += more
        if new_end != end:
            text += f"end_gcode = {new_end}\n"
    if not text:
        return None, notes
    path = Path(out_dir) / INI_NAME
    path.write_text("# start/end G-code from the profile, adapted by slicing/startgcode.py\n" + text,
                    encoding="utf-8")
    return path, notes
