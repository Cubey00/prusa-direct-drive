"""Figures for docs/automatic-calibration-math.md, one per step, from real photos of the printer.

    python tools/make_autocal_figures.py [run folder with a star] [run folder with a ring]

Uses the saved before/after PNGs of an automatic calibration run (photos/autocal_<date_time>/,
quarter resolution: the same scale the analysis works at) and writes docs/images/autocal/*.png.
"""
import json
import sys
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                       # noqa: E402
from matplotlib.patches import Circle                  # noqa: E402
from PIL import Image                                  # noqa: E402
from scipy import ndimage                              # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pathprogrammer import autocal                     # noqa: E402

OUT = ROOT / "docs" / "images" / "autocal"
STAR = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "photos" / "autocal_2026-11-26_11-31-22"
RING = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "photos" / "autocal_2026-11-26_11-22-35"
GREEN, RED, BLUE = "#16a34a", "#dc2626", "#2563eb"


def load(path):
    return np.asarray(Image.open(path)).astype(np.float32)


def pair(run, k="01"):
    b = sorted(run.glob(f"{k}_cone*_before.png"))[0]
    return load(b), load(Path(str(b).replace("_before", "_after")))


def save(fig, name):
    OUT.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT / name, dpi=110, bbox_inches="tight")
    plt.close(fig)
    print("wrote", name)


def show(ax, img, title, cmap="gray", **kw):
    im = ax.imshow(img, cmap=cmap, **kw)
    ax.set_title(title, fontsize=10)
    ax.axis("off")
    return im


def mark(ax, x, y, kind):
    if kind == "dot":
        ax.plot(x, y, "o", ms=9, color=GREEN, mec="black", mew=0.8)
    else:
        ax.plot(x, y, "+", ms=16, mew=2.5, color=RED)


before, after = pair(STAR)
disc = autocal.sensor_disc(before, factor=1)
contact = autocal.contact_centre(before, after, factor=1, disc=disc)
cx, cy, r = disc.x, disc.y, disc.r

# 1. the two photos
fig, ax = plt.subplots(1, 2, figsize=(10, 3.9))
show(ax[0], before, "Before: sensor in the air")
show(ax[1], after, "After: pressed on the cone tip")
save(fig, "01_before_after.png")

# 2. downsampling: a crop and its 4x4 block average
crop = before[200:264, 300:364]
small4 = autocal.small(crop, 4)
fig, ax = plt.subplots(1, 2, figsize=(7, 3.4))
show(ax[0], crop, "64 x 64 pixels")
show(ax[1], small4, "16 x 16: each pixel = mean of a 4 x 4 block")
save(fig, "02_downsample.png")

# 3. the subtraction (signed)
d = after - before
lim = np.percentile(np.abs(d), 99.5)
fig, ax = plt.subplots(1, 3, figsize=(13, 3.6))
show(ax[0], before, "Before")
show(ax[1], after, "After")
im = show(ax[2], d, "After - before (red: lighter, blue: darker)", cmap="RdBu_r", vmin=-lim, vmax=lim)
fig.colorbar(im, ax=ax[2], fraction=0.04)
save(fig, "03_subtraction.png")

# 4. smoothing
d3 = ndimage.gaussian_filter(d, 3.0)
zoom = (slice(int(cy) - 150, int(cy) + 150), slice(int(cx) - 200, int(cx) + 200))
fig, ax = plt.subplots(1, 2, figsize=(10, 3.8))
show(ax[0], d[zoom], "Difference, raw (noisy)", cmap="RdBu_r", vmin=-lim, vmax=lim)
show(ax[1], d3[zoom], "After a Gaussian filter, sigma = 3 px", cmap="RdBu_r", vmin=-lim, vmax=lim)
save(fig, "04_smoothing.png")

# 5. the window mask
fig, ax = plt.subplots(1, 2, figsize=(10, 3.9))
show(ax[0], np.abs(d3), "|difference|: the rim also changes")
ax[0].add_patch(Circle((cx, cy), 0.85 * r, fill=False, ec="yellow", lw=2))
yy, xx = np.mgrid[0:d.shape[0], 0:d.shape[1]]
mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= (0.85 * r) ** 2
show(ax[1], np.abs(d3) * mask, "Only inside 0.85 x the window radius")
save(fig, "05_mask.png")

# 6. contrast: histogram of the whole frame with median, noise and the peak inside the window
full = np.abs(d3)
m = float(np.median(full))
sig = 1.4826 * float(np.median(np.abs(full - m)))
peak = float(full[mask].max())
fig, ax = plt.subplots(figsize=(8, 3.6))
ax.hist(full.ravel(), bins=200, color="#94a3b8")
ax.set_yscale("log")
for v, lab, c in ((m, "median m (whole frame)", BLUE), (m + 10 * sig, "m + 10 x noise (needed)", "#f59e0b"),
                  (peak, f"peak inside the window: S = {(peak - m) / sig:.0f}", GREEN)):
    ax.axvline(v, color=c, lw=2, label=lab)
ax.set_xlabel("|difference| (grey levels)")
ax.set_ylabel("number of pixels (log)")
ax.legend()
ax.set_title("Is there an imprint? The peak must stand 10 x the noise above the median")
save(fig, "06_contrast.png")

# 7. Laplacian: fine structure
d15 = ndimage.gaussian_filter(d, 1.5)
lap = np.abs(ndimage.laplace(d15)) * mask
lap_seen = ndimage.gaussian_filter(lap, 2.0)               # a little blur so thin lines show at this size
fig, ax = plt.subplots(1, 2, figsize=(10, 3.8))
show(ax[0], np.abs(d15)[zoom], "|difference|: bright, smooth lobes")
show(ax[1], lap_seen[zoom], "|Laplacian|: bright where lines are sharp and dense", cmap="magma",
     vmax=np.percentile(lap_seen[mask], 99.5))
save(fig, "07_laplacian.png")

# 8. density map, threshold, centroid (star and ring)
def density(b, a, dsc):
    yy_, xx_ = np.mgrid[0:b.shape[0], 0:b.shape[1]]
    msk = (xx_ - dsc.x) ** 2 + (yy_ - dsc.y) ** 2 <= (0.85 * dsc.r) ** 2
    dd = a - b
    bmap = ndimage.gaussian_filter(np.abs(ndimage.laplace(ndimage.gaussian_filter(dd, 1.5))), 10) * msk
    return dd, bmap


dd, bmap = density(before, after, disc)
fig, ax = plt.subplots(1, 3, figsize=(14, 3.8))
show(ax[0], bmap, "Line density B (|Laplacian| averaged over 10 px)", cmap="magma")
show(ax[1], np.where(bmap > 0.5 * bmap.max(), bmap, 0), "Only above half of the maximum", cmap="magma")
show(ax[2], np.abs(ndimage.gaussian_filter(dd, 3)), "Centroid = green dot, aim = red cross")
mark(ax[2], contact.x, contact.y, "dot")
mark(ax[2], cx, cy, "cross")
save(fig, "08_density_centroid.png")

# 8b. old (brightest blob) against new (densest lines), star and ring
rb, ra = pair(RING)
rdisc = autocal.sensor_disc(rb, factor=1) or disc
fig, ax = plt.subplots(1, 2, figsize=(10, 3.9))
for a_, (bb, aa, dsc, title) in zip(ax, ((before, after, disc, "Star"), (rb, ra, rdisc, "Ring"))):
    new = autocal.contact_centre(bb, aa, factor=1, disc=dsc)
    s3 = np.abs(ndimage.gaussian_filter(aa - bb, 3))
    yy_, xx_ = np.mgrid[0:bb.shape[0], 0:bb.shape[1]]
    s3 = s3 * ((xx_ - dsc.x) ** 2 + (yy_ - dsc.y) ** 2 <= (0.85 * dsc.r) ** 2)
    lev = np.median(s3) + 0.5 * (s3.max() - np.median(s3))
    lab, _ = ndimage.label(s3 > lev)
    py, px = np.unravel_index(int(np.argmax(s3)), s3.shape)
    oy, ox = ndimage.center_of_mass(np.where(lab == lab[py, px], s3 - lev, 0))
    show(a_, s3, f"{title}: green = densest lines, orange = brightest blob")
    a_.plot(ox, oy, "s", ms=8, color="#f97316", mec="black")
    mark(a_, new.x, new.y, "dot")
save(fig, "08b_old_vs_new.png")

# 9. contrast stretching for display
fig, ax = plt.subplots(1, 2, figsize=(10, 3.9))
raw = np.abs(dd)
show(ax[0], raw, "|difference| as is (0..255)", vmin=0, vmax=255)
lo, hi = np.percentile(raw, (1, 99))
show(ax[1], np.clip((raw - lo) / (hi - lo), 0, 1), "Stretched between the 1st and 99th percentile")
save(fig, "09_stretch.png")

# 10. window centre from chord midpoints
g = ndimage.gaussian_filter(before, 2.0)
lo, hi = np.percentile(g, (2, 98))
lit = g > lo + 0.4 * (hi - lo)
lab, n = ndimage.label(lit)
big = ndimage.binary_fill_holes(lab == 1 + int(np.argmax(ndimage.sum(lit, lab, range(1, n + 1)))))
fig, ax = plt.subplots(1, 2, figsize=(10, 3.9))
show(ax[0], big, "Lit region (threshold, largest piece, holes filled)")
show(ax[1], before, "Chord midpoints -> window centre (red cross)")
for i in range(40, big.shape[0] - 40, 60):
    idx = np.flatnonzero(big[i])
    if len(idx) > 10 and idx[0] > 0 and idx[-1] < big.shape[1] - 1:
        ax[1].plot([idx[0], idx[-1]], [i, i], color="#f59e0b", lw=1)
        ax[1].plot((idx[0] + idx[-1]) / 2, i, "o", ms=3, color="#f59e0b")
ax[1].add_patch(Circle((cx, cy), r, fill=False, ec=BLUE, lw=1.5))
mark(ax[1], cx, cy, "cross")
ax[1].plot([(before.shape[1] - 1) / 2], [(before.shape[0] - 1) / 2], "x", ms=10, mew=2, color="white")
save(fig, "10_window_centre.png")

# 11. J from three touches (the first three touches of the ring run, full-res px)
log = json.loads((RING / "autocal.json").read_text())
t = log["touches"][:3]
c0, c1, c2 = (np.array(x["imprint_px"]) for x in t)
fig, ax = plt.subplots(figsize=(6, 5))
ax.annotate("", c1, c0, arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 2})
ax.annotate("", c2, c0, arrowprops={"arrowstyle": "->", "color": GREEN, "lw": 2})
ax.plot(*c0, "ko")
ax.text(*(c0 + 8), "touch 1", fontsize=9)
ax.text(*((c0 + c1) / 2 + 10), "head +1 mm in X\n= column 1 of J", color=BLUE, fontsize=9)
ax.text(*((c0 + c2) / 2 + np.array([-150, 30])), "head +1 mm in Y\n= column 2 of J", color=GREEN, fontsize=9)
ax.invert_yaxis()
ax.set_aspect("equal")
ax.set_xlabel("image x (px)")
ax.set_ylabel("image y (px)")
ax.set_title("Where the imprint moved when the head moved 1 mm")
ax.grid(alpha=0.3)
pad = 80
ax.set_xlim(min(c0[0], c1[0], c2[0]) - pad - 120, max(c0[0], c1[0], c2[0]) + pad)
ax.set_ylim(max(c0[1], c1[1], c2[1]) + pad, min(c0[1], c1[1], c2[1]) - pad)
save(fig, "11_jacobian.png")

# 12-13. damping and Broyden: a simulated cone, the first J with half the X scale (as on the printer)
J_true = np.array([[6.6, -195.6], [-189.4, -7.3]])         # px per mm, roughly the printer's
target = np.array([2154.0, 1390.0])
cone = np.array([0.9, -0.6])                               # where the cone is, mm from the start


def simulate(damp, learn, touches=8):
    j = J_true.copy()
    j[:, 0] *= 0.5                                         # the first X scale came out half
    h = np.zeros(2)
    errs, prev = [], None
    for _ in range(touches):
        c = target + J_true @ (h - cone)                   # where the imprint shows
        if learn and prev is not None:
            j = autocal.broyden(j, h - prev[0], c - prev[1])
        prev = (h.copy(), c)
        delta = np.linalg.solve(j, target - c)
        errs.append(np.linalg.norm(h - cone))
        h = h + damp * delta
    return errs


fig, ax = plt.subplots(figsize=(7.5, 4))
for (dmp, lrn), lab, col in (((1.0, False), "full step, J never corrected", "#f97316"),
                             ((0.85, False), "85 % step, J never corrected", "#a855f7"),
                             ((0.85, True), "85 % step + Broyden (what it does now)", GREEN)):
    ax.plot(range(1, 9), simulate(dmp, lrn), "o-", color=col, label=lab)
ax.axhline(0.3, color="gray", ls="--", label="accepted below 0.3 mm")
ax.set_xlabel("touch")
ax.set_ylabel("distance head - cone centre (mm)")
ax.set_title("Starting with a J whose X scale is half the real one")
ax.legend()
ax.grid(alpha=0.3)
save(fig, "12_corrections.png")

# 15. the plate from two cones
bed = {"F1": complex(10, 66), "F2": complex(190, 66), "F3": complex(10, 169)}
k = np.exp(1j * np.radians(2.0))                            # exaggerated 2 degree rotation for the picture
head = {n: complex(-12, 40) + k * b for n, b in bed.items()}
hc = head["F1"] + (head["F2"] - head["F1"]) / (bed["F2"] - bed["F1"]) * (bed["F3"] - bed["F1"])
fig, ax = plt.subplots(figsize=(7, 4.6))
for n, b in bed.items():
    ax.plot(b.real, b.imag, "s", color="#94a3b8", ms=9)
    ax.text(b.real - 8, b.imag + 6, f"{n} on the bed", color="#64748b", fontsize=8)
for n in ("F1", "F2"):
    ax.plot(head[n].real, head[n].imag, "o", color=GREEN, ms=10)
    ax.text(head[n].real + 3, head[n].imag + 5, f"{n} measured", color=GREEN, fontsize=9)
ax.plot(hc.real, hc.imag, "o", mfc="none", mec=BLUE, mew=2, ms=12)
ax.text(hc.real + 5, hc.imag - 10, "F3 computed", color=BLUE, fontsize=9)
ax.plot([head["F1"].real, head["F2"].real], [head["F1"].imag, head["F2"].imag], color=GREEN, lw=1)
ax.set_xlim(-25, 215)
ax.set_ylim(55, 225)
ax.set_aspect("equal")
ax.set_xlabel("X (mm)")
ax.set_ylabel("Y (mm)")
ax.set_title("Two measured cones fix shift, rotation and scale; the third follows")
ax.grid(alpha=0.3)
save(fig, "15_plate_fit.png")
