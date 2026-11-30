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

## 2. Downsampling (block average, factor $k=4$)

Each $4\times4$ block of pixels becomes one pixel. This is 16 times less work, and the noise drops
by $\sqrt{16}=4$:

$$g(i,j)=\frac{1}{k^2}\sum_{u=0}^{k-1}\sum_{v=0}^{k-1}G(ki+u,\;kj+v)$$

A point $(i,j)$ in the small image lies at $X=k\,(i+\tfrac12)-\tfrac12$ in the full image.

## 3. The subtraction

With $g_b$ the photo before and $g_a$ the photo after the touch, the head at the same place:

$$D(i,j)=g_a(i,j)-g_b(i,j)$$

Everything that is the same in both photos cancels: the texture of the gel, the lighting, dirt, the
rim of the window. What is left is what the touch changed, plus noise.

## 4. Smoothing (Gaussian filter)

$$D_\sigma = D * K_\sigma,\qquad K_\sigma(u,v)=\frac{1}{2\pi\sigma^2}\,e^{-\frac{u^2+v^2}{2\sigma^2}}$$

where $*$ is convolution. Two versions are used:

- $\sigma = 3$ px for the contrast check (step 6);
- $\sigma = 1.5$ px before the fringe density (step 7): light, so the fine lines survive.

## 5. Only inside the sensor window

The round window, with centre $(c_x, c_y)$ and radius $r$ (step 10), gives a mask:

$$M(i,j)=\begin{cases}1 & (i-c_x)^2+(j-c_y)^2\le(0.85\,r)^2\\ 0 & \text{otherwise}\end{cases}$$

Everything outside 85 % of the radius is ignored: the rim and the corners of the frame are never the
imprint (bright corners were mistaken for one before this mask existed).

## 6. Is there an imprint at all? (robust contrast)

Take $d = |D_{3}| \cdot M$, the size of the difference inside the window. The sign does not matter:
a touch can make the image lighter or darker. The noise is estimated with medians, not means, so
the imprint itself does not inflate the estimate:

$$m=\operatorname{med}(d),\qquad \hat\sigma = 1.4826\cdot\operatorname{med}\big(|d-m|\big)$$

The factor 1.4826 turns the MAD (median absolute deviation) into an estimate of the standard
deviation for normally distributed noise. The contrast is

$$S=\frac{\max d - m}{\hat\sigma}$$

If $S < 10$ there is **no imprint** and the calibration stops with an error. Pure noise reaches
about 5; real imprints on the printer scored 65 to 180.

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

## 8. The centre (centroid above half height)

Only the top half of the density map counts:

$$w(i,j)=\max\!\big(0,\;B(i,j)-0.5\cdot\max B\big)$$

The centre of the imprint is the weighted centroid:

$$\bar x=\frac{\sum_{i,j} w(i,j)\,i}{\sum_{i,j} w(i,j)},\qquad \bar y=\frac{\sum_{i,j} w(i,j)\,j}{\sum_{i,j} w(i,j)}$$

converted back to the full image with the formula of step 2. This is the **green dot** in the
images.

> **Why not the brightest spot?** The first version took the centroid of the brightest blob. On a
> star that is one lobe, millimetres beside the contact; it once sent the head 8 mm the wrong way.

## 9. Contrast stretching for the images

For display only; the calculation above does not use it. The photos are stretched between their
1st and 99th percentile:

$$v'=255\cdot\operatorname{clip}\!\left(\frac{v-p_{1}}{p_{99}-p_{1}},\,0,\,1\right)$$

and the difference image between its minimum and maximum, $v' = 255\,(v-\min)/(\max-\min)$: black is
no change, white the largest change.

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

## 11. From pixels to millimetres: the matrix $J$

$J$ says how many pixels the imprint moves per millimetre the head moves. It is a $2\times2$ matrix,
so it also captures how the image is turned or mirrored:

$$\Delta\mathbf c \approx J\,\Delta\mathbf h,\qquad J=\begin{pmatrix}\partial c_x/\partial h_x & \partial c_x/\partial h_y\\ \partial c_y/\partial h_x & \partial c_y/\partial h_y\end{pmatrix}$$

On the first cone it is measured with three touches: at $\mathbf h_0$, at
$\mathbf h_0 + (1, 0)$ mm and at $\mathbf h_0 + (0, 1)$ mm:

$$J=\big(\,\mathbf c_x-\mathbf c_0\;\;\big|\;\;\mathbf c_y-\mathbf c_0\,\big)\quad(\text{per mm})$$

## 12. The correction, damped

To bring the imprint $\mathbf c$ onto the aim point $\mathbf c^*$ the head has to move

$$\boldsymbol\delta=J^{-1}\,(\mathbf c^*-\mathbf c)$$

It moves only 85 % of that, so it never overshoots:

$$\mathbf h_\text{new}=\mathbf h+0.85\,\boldsymbol\delta$$

## 13. Learning $J$ with every touch (Broyden's update)

After each move $\Delta\mathbf h$ the imprint is seen to move $\Delta\mathbf c$. $J$ gets the
smallest change that explains this:

$$J \leftarrow J+\frac{(\Delta\mathbf c-J\,\Delta\mathbf h)\,\Delta\mathbf h^{\mathsf T}}{\Delta\mathbf h^{\mathsf T}\Delta\mathbf h}$$

A wrong first estimate therefore corrects itself. On the printer the first X scale came out at half
its real value, and without this update the head swung ±1.5 mm around the cone.

## 14. Done, and what is saved

When $\|\boldsymbol\delta\| < 0.3$ mm the touching stops (at most 8 touches per cone). What is saved
is the head position **plus** that last correction, so it is the real centre:

$$\mathbf h_\text{cone}=\mathbf h+\boldsymbol\delta$$

A centre just past the head's reach (the spacer blocks) is computed from the photo the same way.

## 15. The plate from two cones (similarity transform)

Write the points as complex numbers: bed $b = x + iy$ and head $h = x + iy$. A shift, rotation and
uniform scale together is then $h = a + k\,b$. From cones A and B:

$$k=\frac{h_B-h_A}{b_B-b_A},\qquad h_C=h_A+k\,(b_C-b_A)$$

$|k|$ is the scale, $\arg k$ the rotation of the plate, and $h_C$ the computed third cone. Measure
uses the same transform to find every part on the plate.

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
| inner mask | 0.85 $r$ | part of the window searched |
| `DAMP` | 0.85 | part of the correction moved |
| `TOL_MM` | 0.3 mm | accept when the correction is smaller |
| `MAX_TOUCHES` | 8 | touches per cone before giving up |
| `SCALE_STEP_MM` | 1 mm | head shift for measuring $J$ |

Every touch is recorded in `photos/autocal_<date_time>/`: the photos, the difference image and an
overview `calibration cone N, try K.png` (before, after, difference, and the difference with the
green dot = imprint centre and the red cross = aim point), plus `autocal.json` with all numbers.
