# Automatic cone calibration: the maths, step by step

How the **Automatic calibration** finds a printed cone with the tactile sensor and its camera: from
two photos to the head position over the cone tip, and from two cones to the position of the whole
plate. The numbers in brackets are the values used in the code
([`pathprogrammer/autocal.py`](../pathprogrammer/autocal.py) and
[`pathprogrammer/ui/auto_calibration.py`](../pathprogrammer/ui/auto_calibration.py)).

**The idea.** The camera looks at the sensor's gel from above. A photo is taken with the sensor in
the air (*before*), then the sensor is pressed onto the cone tip and a second photo is taken
(*after*), the head at the same X/Y. Subtracting the two leaves only what the touch changed: the
imprint of the tip. Its centre is compared with the centre of the sensor window, and the head moves
by the difference until the cone sits in the middle.

---

## 1. From a photo to a grey image

The camera gives an image $F(x,y,c)$ with colour channels $c = 1 \ldots C$. The grey image is the
mean over the channels:

$$G(x,y)=\frac{1}{C}\sum_{c=1}^{C}F(x,y,c)$$

![The two photos of one touch (a real run). Left: sensor in the air. Right: pressed on the cone tip: a star-shaped imprint appears in the gel.](images/autocal/01_before_after.png)

*The two photos of one touch (a real run). Left: sensor in the air. Right: pressed on the cone tip: a star-shaped imprint appears in the gel.*

## 2. Downsampling (block average, factor $k=4$)

Each $4\times4$ block of pixels becomes one pixel. This is 16 times less work, and the noise drops
by $\sqrt{16}=4$:

$$g(i,j)=\frac{1}{k^2}\sum_{u=0}^{k-1}\sum_{v=0}^{k-1}G(ki+u,\;kj+v)$$

A point $(i,j)$ in the small image lies at $X=k\,(i+\tfrac12)-\tfrac12$ in the full image.

![A 64 × 64 crop and the same crop after the 4 × 4 block average: the same picture with 16 times fewer pixels and less noise.](images/autocal/02_downsample.png)

*A 64 × 64 crop and the same crop after the 4 × 4 block average: the same picture with 16 times fewer pixels and less noise.*

## 3. The subtraction

With $g_b$ the photo before and $g_a$ the photo after the touch, the head at the same place:

$$D(i,j)=g_a(i,j)-g_b(i,j)$$

Everything that is the same in both photos cancels: the texture of the gel, the lighting, dirt, the
rim of the window. What is left is what the touch changed, plus noise.

![After − before. Red got lighter, blue got darker, white did not change: the gel texture and lighting have cancelled, only the imprint is left.](images/autocal/03_subtraction.png)

*After − before. Red got lighter, blue got darker, white did not change: the gel texture and lighting have cancelled, only the imprint is left.*

## 4. Smoothing (Gaussian filter)

$$D_\sigma = D * K_\sigma,\qquad K_\sigma(u,v)=\frac{1}{2\pi\sigma^2}\,e^{-\frac{u^2+v^2}{2\sigma^2}}$$

where $*$ is convolution. Two versions are used:

- $\sigma = 3$ px for the contrast check (step 6);
- $\sigma = 1.5$ px before the fringe density (step 7): light, so the fine lines survive.

![The difference before and after the Gaussian filter: the pixel noise is gone, the imprint stays.](images/autocal/04_smoothing.png)

*The difference before and after the Gaussian filter: the pixel noise is gone, the imprint stays.*

## 5. Only inside the sensor window

The round window, with centre $(c_x, c_y)$ and radius $r$ (step 10), gives a mask:

$$M(i,j)=\begin{cases}1 & (i-c_x)^2+(j-c_y)^2\le(0.85\,r)^2\\ 0 & \text{otherwise}\end{cases}$$

Everything outside 85 % of the radius is ignored: the rim and the corners of the frame are never the
imprint (bright corners were mistaken for one before this mask existed).

![Left: the rim of the window changes too (yellow circle = 0.85 × radius). Right: only the inside is searched for the imprint.](images/autocal/05_mask.png)

*Left: the rim of the window changes too (yellow circle = 0.85 × radius). Right: only the inside is searched for the imprint.*

## 6. Is there an imprint at all? (robust contrast)

Take $d = |D_{3}|$, the size of the difference. The median and noise are taken over the **whole frame** (most of it does not change); the peak only inside the window. The sign does not matter:
a touch can make the image lighter or darker. The noise is estimated with medians, not means, so
the imprint itself does not inflate the estimate:

$$m=\operatorname{med}(d),\qquad \hat\sigma = 1.4826\cdot\operatorname{med}\big(|d-m|\big)$$

The factor 1.4826 turns the MAD (median absolute deviation) into an estimate of the standard
deviation for normally distributed noise. The contrast is

$$S=\frac{\max_{M=1} d - m}{\hat\sigma}$$

where the maximum is taken only inside the window mask $M$ of step 5.

If $S < 10$ a second measure decides (below); if that is low too, there is **no imprint**: the bed
first creeps up to 1.5 mm further (`DEEPER_MM`), presses and photographs once more; still nothing,
and the cone is skipped. Pure noise reaches about 5; real imprints on the printer scored
about 50 to 170.

**Second measure: the fine rings.** On 2026-12-07 the whole gel got brighter during the touch on
cone 2. That broad change raised $m$ and $\hat\sigma$ (4.5 instead of about 2) and a clear imprint
(peak 55; the first touch of cone 1 had 70) scored $S = 8$. An imprint has fine rings, a light change
is smooth, so the fine structure of the difference is measured as well: a difference of two blurs
($\sigma$ 1.5 and 6 px, `FRINGE_BAND`), its absolute value blurred again with $\sigma = 6$ (the local
ring energy $e$), and the same robust ratio

$$F=rac{\max_{M=1} e - \operatorname{med}(e)}{1.4826\cdot\operatorname{med}ig(|e-\operatorname{med}(e)|ig)}$$

An imprint also counts when $F \ge 15$ (`FRINGE_MIN`). On the photos of that day: touches 32 to 92,
pure noise at most 7, a smooth light change over the gel (width $\ge$ 60 px) at most 11.

> **Why the whole frame for the noise?** Most of the frame does not change, so its median and MAD
> measure the noise. An earlier version took them over the masked image, where the zeros outside
> the window made $\hat\sigma \approx 0$, so every photo passed the check.

![Histogram of |difference| over the whole frame. Most pixels hardly change (median, blue); the peak inside the window (green) lies far beyond the needed 10 × noise (orange): there is an imprint.](images/autocal/06_contrast.png)

*Histogram of |difference| over the whole frame. Most pixels hardly change (median, blue); the peak inside the window (green) lies far beyond the needed 10 × noise (orange): there is an imprint.*

## 7. Where is the pattern busiest? (Laplacian)

A touch leaves a ring, or a star of four lobes (stress in the gel). The bright lobes of a star reach
millimetres away from the contact, but the fringe lines crowd together where the tip presses. Dense
lines mean a lot of fine structure, which is measured with the second derivative, the Laplacian. In
discrete form (five-point stencil):

$$L(i,j)=D_{1.5}(i{+}1,j)+D_{1.5}(i{-}1,j)+D_{1.5}(i,j{+}1)+D_{1.5}(i,j{-}1)-4\,D_{1.5}(i,j)$$

Flat areas give $L \approx 0$; sharp lines give large $|L|$. Averaging it locally gives a **density
map**:

$$B=\big(|L| * K_{10}\big)\cdot M$$

$B$ is large where there are many fine lines within about 10 px (about 40 px in the full image):
at the contact point, not on the bright but smooth lobes of a star.

![Left: the plain difference is brightest on the smooth lobes, away from the contact. Right: the |Laplacian| is bright where the fine fringe lines crowd together: at the contact.](images/autocal/07_laplacian.png)

*Left: the plain difference is brightest on the smooth lobes, away from the contact. Right: the |Laplacian| is bright where the fine fringe lines crowd together: at the contact.*

## 8. The centre (centroid above half height)

Only the top half of the density map counts:

$$w(i,j)=\max\!\big(0,\;B(i,j)-0.5\cdot\max B\big)$$

The centre of the imprint is the weighted centroid:

$$\bar x=\frac{\sum_{i,j} w(i,j)\,i}{\sum_{i,j} w(i,j)},\qquad \bar y=\frac{\sum_{i,j} w(i,j)\,j}{\sum_{i,j} w(i,j)}$$

converted back to the full image with the formula of step 2. This is the **green dot** in the
images.

> **Why not the brightest spot?** The first version took the centroid of the brightest blob. On a
> star that is one lobe, millimetres beside the contact; it once sent the head 8 mm the wrong way.

![Left: the density map B. Middle: only the part above half its maximum. Right: its centroid (green dot) on the difference image, with the aim point (red cross).](images/autocal/08_density_centroid.png)

*Left: the density map B. Middle: only the part above half its maximum. Right: its centroid (green dot) on the difference image, with the aim point (red cross).*

![Old method (orange square, brightest blob) against the new one (green dot, densest lines). On the star the old centre lands on a lobe; on a ring both agree.](images/autocal/08b_old_vs_new.png)

*Old method (orange square, brightest blob) against the new one (green dot, densest lines). On the star the old centre lands on a lobe; on a ring both agree.*

## 9. Contrast stretching for the images

For display only; the calculation above does not use it. The photos are stretched between their
1st and 99th percentile:

$$v'=255\cdot\operatorname{clip}\!\left(\frac{v-p_{1}}{p_{99}-p_{1}},\,0,\,1\right)$$

and the difference image between its minimum and maximum, $v' = 255\,(v-\min)/(\max-\min)$: black is
no change, white the largest change.

![The same difference image as is (almost black) and stretched for display, so the imprint can be seen.](images/autocal/09_stretch.png)

*The same difference image as is (almost black) and stretched for display, so the imprint can be seen.*

## 10. The aim point: the centre of the sensor window

Found in the first *before* photo (the camera is not centred on the window: on the printer the two
centres are about 0.6 mm and 0.7 mm apart).

1. Grey, downsample, smooth with $\sigma = 2$.
2. Threshold: everything above $p_2 + 0.4\,(p_{98}-p_2)$ is "lit".
3. Take the largest connected region and fill its holes.
4. For a circle, the middle of every horizontal chord lies at $x = c_x$ and the middle of every
   vertical chord at $y = c_y$. Chords cut off by the frame edge are left out. Then

$$c_x=\operatorname{med}_\text{rows}\frac{x_\text{left}+x_\text{right}}{2},\qquad c_y=\operatorname{med}_\text{columns}\frac{y_\text{top}+y_\text{bottom}}{2},\qquad r=\tfrac12\max(\text{chord length})$$

This point $\mathbf c^* = (c_x, c_y)$ is the **red cross** (unless `[camera] centre_px` is set in
`machine_settings.toml`; if no window is found, the centre of the frame is used).

![Left: the lit region found in the before photo. Right: the middles of the horizontal chords (orange) line up on the window centre (red cross); the white x is the frame centre, which is not the same point.](images/autocal/10_window_centre.png)

*Left: the lit region found in the before photo. Right: the middles of the horizontal chords (orange) line up on the window centre (red cross); the white x is the frame centre, which is not the same point.*

## 11. From pixels to millimetres: the matrix $J$

$J$ says how many pixels the imprint moves per millimetre the head moves. It is a $2\times2$ matrix,
so it also captures how the image is turned or mirrored:

$$\Delta\mathbf c \approx J\,\Delta\mathbf h,\qquad J=\begin{pmatrix}\partial c_x/\partial h_x & \partial c_x/\partial h_y\\ \partial c_y/\partial h_x & \partial c_y/\partial h_y\end{pmatrix}$$

On the first cone it is measured with three touches: at $\mathbf h_0$, at
$\mathbf h_0 + (s, 0)$ and at $\mathbf h_0 + (0, s)$, with $s$ = 2 mm:

$$J=\big(\,\mathbf c_x-\mathbf c_0\;\;\big|\;\;\mathbf c_y-\mathbf c_0\,\big)/s$$

The imprint centre is only known to about 0.5 mm on the printer; with $s$ = 1 mm two runs gave
scales 50 % apart, so the step is 2 mm (the noise counts half as much).

**Is this $J$ believable?** A camera sees a head move in X and one in Y about equally long and
about square to each other. So $J$ is refused (`autocal.scale_problem`) when a column is outside
40–1500 px/mm, the two differ more than 1.5×, or $|\cos|$ of the angle between them is above 0.4.
On 2026-12-03 the window was not found, a light change at the frame edge was taken for the first
imprint, $J$ came out as two nearly parallel 500 px/mm columns, and the head was sent 73 mm away. A
refused $J$ is measured once more; twice refused stops the run. Once a run has measured a good
$J$ it is saved (`[camera] px_per_mm_head`) and the next run uses it instead of the three scale
touches. Without a found window the imprint is looked for in a disc in the middle of the frame
(`autocal.search_disc`), not at its edges.

![Real run: where the imprint moved when the head moved 1 mm in X (blue) and 1 mm in Y (green). These two arrows are the columns of J; the camera is turned about 90° relative to the head axes.](images/autocal/11_jacobian.png)

*Real run: where the imprint moved when the head moved 1 mm in X (blue) and 1 mm in Y (green). These two arrows are the columns of J; the camera is turned about 90° relative to the head axes.*

## 12. The correction, damped

To bring the imprint $\mathbf c$ onto the aim point $\mathbf c^*$ the head has to move

$$\boldsymbol\delta=J^{-1}\,(\mathbf c^*-\mathbf c)$$

It moves only 85 % of that, so it never overshoots:

$$\mathbf h_\text{new}=\mathbf h+0.85\,\boldsymbol\delta$$

**Staying near the cone.** The saved or predicted cone position is good to a few mm, a misread
photo is not. So a correction move is at most 3 mm (`MAX_STEP_MM`), the head never goes further than
8 mm (`SEARCH_MM`; 20 mm when only the sensor-offset guess predicted the cone) from where the cone
was expected, and a photo that puts the cone further away is not followed: $J$ goes back to the
measured one and the cone is touched again from the best place so far.

**The plate as a whole shifted.** A saved cone position is moved by how far the cones measured in
this run lay from their own saved positions (the mean of those offsets): on 2026-12-03 the plate
lay 3 mm off, cone 1 was found there, but cone 2 was first touched at its old position, 4 mm off
centre, with its imprint at the edge of the window.

**An imprint must move with the head.** After a head move $\Delta\mathbf h$ of at least 1 mm
(`STILL_MIN_MM`) the imprint should move by about $J\,\Delta\mathbf h$. If it moved less than 30 %
of that (`STILL_PART`) it is not the cone's imprint but something fixed in the picture (a light
change at the window edge) and it is not followed; the cone is touched again from the best place so
far.

## 13. Learning $J$ with every touch (Broyden's update)

After each move $\Delta\mathbf h$ the imprint is seen to move $\Delta\mathbf c$. $J$ gets the
smallest change that explains this:

$$J \leftarrow J+\frac{(\Delta\mathbf c-J\,\Delta\mathbf h)\,\Delta\mathbf h^{\mathsf T}}{\Delta\mathbf h^{\mathsf T}\Delta\mathbf h}$$

A wrong first estimate therefore corrects itself. On the printer the first X scale came out at half
its real value, and without this update the head swung ±1.5 mm around the cone.

The same noise can also spoil $J$: a 0.8 mm move with a centre 0.5 mm off once turned
$\partial c_y/\partial h_y$ from −19 into +83 px/mm, and the next cone was sent the wrong way. So
the update is skipped for moves shorter than 1 mm (`BROYDEN_MIN_MM`) and when it would change $J$ by
more than 30 % (`BROYDEN_MAX_CHANGE`, Frobenius norm). And when a touch ends further off than 1.5 ×
the previous one, $J$ goes back to the measured one.

![Simulation starting with a J whose X scale is half the real one (as happened on the printer). Full steps swing around the cone; damping alone converges slowly; damping + Broyden reaches 0.3 mm in a few touches.](images/autocal/12_corrections.png)

*Simulation starting with a J whose X scale is half the real one (as happened on the printer). Full steps swing around the cone; damping alone converges slowly; damping + Broyden reaches 0.3 mm in a few touches.*

## 14. Done, and what is saved

When $\|\boldsymbol\delta\| < 0.5$ mm the touching stops. What is saved is the head position
**plus** that last correction, so it is the real centre:

$$\mathbf h_\text{cone}=\mathbf h+\boldsymbol\delta$$

The head therefore need not stand exactly on the cone: the error of $\mathbf h_\text{cone}$ is about
the error of $J$ times $\|\boldsymbol\delta\|$ (10 % of 0.5 mm = 0.05 mm). That is why the run is
tolerant instead of strict:

- **Touches used up** (6 per cone): the best estimate so far ($\mathbf h+\boldsymbol\delta$ of the
  touch with the smallest $\|\boldsymbol\delta\|$) counts if that was below 2 mm (`ACCEPT_MM`).
- **No clear imprint on a retouch** (the gel gets tired after a few touches): the same best
  estimate counts.
- **A centre the head can't reach** (the spacer blocks, or the sensor sitting further right): it is
  computed from the photo the same way, as soon as the head stands against its limit. With the lower
  sensor head cone 1 lies about 5 mm past X −2; saved cones may lie up to 10 mm outside the travel
  (`CONE_REACH_TOL` in `machine_settings.py`, it was 2 mm, which threw such a run away with "done
  but not saved").

The result names every cone that is a best estimate or computed from the photo.

## 15. The plate from two cones (similarity transform)

Write the points as complex numbers: bed $b = x + iy$ and head $h = x + iy$. A shift, rotation and
uniform scale together is then $h = a + k\,b$. From cones A and B:

$$k=\frac{h_B-h_A}{b_B-b_A},\qquad h_C=h_A+k\,(b_C-b_A)$$

$|k|$ is the scale, $\arg k$ the rotation of the plate, and $h_C$ the computed third cone. Measure
uses the same transform to find every part on the plate.

With **Calibrate** (all three cones, the normal way), cone C is touched and centred like A and B, so $h_C$ is
measured, not computed, and all three are saved; Measure then fits the plate through three points
(least squares). Tactile MNIST plates need this: their bed plane goes through the three measured
contact heights, and a computed cone has no measured height.

![Two measured cones (green) fix shift, rotation and scale (rotation exaggerated here); the third cone (blue) is computed from its bed position (grey).](images/autocal/15_plate_fit.png)

*Two measured cones (green) fix shift, rotation and scale (rotation exaggerated here); the third cone (blue) is computed from its bed position (grey).*

---

## Summary of the parameters

| Symbol / name | Value | Meaning |
|---|---|---|
| $k$ (`DOWNSAMPLE`) | 4 | block size for downsampling |
| $\sigma$ (`BLUR_PX`) | 3 px | smoothing for the contrast check |
| $\sigma$ (`FRINGE_BLUR`) | 1.5 px | smoothing before the Laplacian |
| `BUSY_SIGMA` | 10 px | width over which line density is averaged |
| `PATTERN_LEVEL` | 0.5 | part of the density map used for the centre |
| `MIN_STRENGTH` | 10 | minimum contrast $S$ for an imprint |
| `FRINGE_BAND`, `FRINGE_MIN` | 1.5 / 6 px, 15 | the fine rings: an imprint also counts with $F \ge 15$ |
| inner mask | 0.85 $r$ | part of the window searched |
| `DAMP` | 0.85 | part of the correction moved |
| `TOL_MM` | 0.3 mm | accept when the correction is smaller (0.5 mm until 2026-12-09) |
| `MAX_TOUCHES` | 12 | touches per cone; then the best estimate counts (6 until 2026-12-09) |
| `ACCEPT_MM` | 2 mm | a best estimate counts when its correction was below this |
| `SCALE_STEP_MM` | 2 mm | head shift for measuring $J$ |
| `MAX_STEP_MM` | 3 mm | longest correction move per touch |
| `SEARCH_MM` | 8 mm (20 from the offset guess) | how far from the expected position a cone may be |
| `STILL_MIN_MM`, `STILL_PART` | 1 mm, 0.3 | after a move this long the imprint must move at least this part of $J\,\Delta\mathbf h$ |
| `BROYDEN_MIN_MM` | 1 mm | shortest move that refines $J$ |
| `BROYDEN_MAX_CHANGE` | 0.3 | largest relative change of $J$ per touch |

Every touch is recorded in `photos/autocal_<date_time>/`: the photos, the difference image and an
overview `calibration cone N, try K.png` (before, after, difference, and the difference with the
green dot = imprint centre and the red cross = aim point), plus `autocal.json` with all numbers.

The figures in this document are made from real runs with
[`tools/make_autocal_figures.py`](../tools/make_autocal_figures.py).
