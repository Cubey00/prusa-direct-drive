# Tactile MNIST implementation plan for Prusa Direct Drive

Implement a standard physical tactile benchmark in `Cubey00/prusa-direct-drive` using printable MNIST 3D digit meshes. Add centered, random-offset, and grid-scan protocols to the Touch Path Programmer’s existing plate and measurement workflow. Each touch must use the current load-cell contact detection, zero-indentation photo, configured indentation steps and photos, force limit, STOP, and retraction behavior.

The upstream benchmark project provides the MNIST 3D digit meshes used in this plan. [Tactile MNIST Active Perception Benchmark repository](https://github.com/TimSchneider42/tactile-mnist)

The repo entry points below were reviewed on `development-bep-groep` at commit `12aa86c72dc33f450c2807b43d37bb909fa7f01d`. Check the current checkout before implementing. [Prusa Direct Drive repository](https://github.com/Cubey00/prusa-direct-drive)

## Dataset import and print preparation

- Add an optional importer for `TimSchneider42/tactile-mnist-mnist3d`. Support the full selected upstream split and an optional list of IDs or sample limit for hardware pilots. `printed_test` is a good starting split because it contains 100 meshes of previously printed digits. Pin the dataset revision for a benchmark release and record the actual split, revision, IDs, and labels used. Include the dataset’s CC BY 2.0 attribution with derived assets. [Upstream dataset documentation](https://github.com/TimSchneider42/tactile-mnist/blob/3c16a6a726ad566e64646cd27bebf11d8cd7a221/docs/datasets.md#mnist-3d) · [Mesh dataset card](https://huggingface.co/datasets/TimSchneider42/tactile-mnist-mnist3d)
- Convert the source meshes from meters to millimeters, preserve their upright orientation, and use the XY bounding-box center as the sample origin. Export printable STL and record the applied XY and Z scales and resulting dimensions. Use the same upstream IDs across protocols for paired measurements. Keep dataset download dependencies optional for the printer app.
- Source digits can have rounded undersides. For those meshes, cut and cap the model 30% of its original height above the lowest point to create a flat print base. This keeps the upper surface and applies the same cut at both XY scales. Record the source Z of the cut with each sample and run the existing support check on the resulting part. [Upstream mesh generation method](https://arxiv.org/html/2506.06361v1#A4.SS1)
- Preserve the existing fiducials, support and height checks, PrusaSlicer workflow, and print travel limits. The default 20 mm plate pitch allows only a 15 × 15 mm footprint. Check small samples against the plate layout using their actual print dimensions and the sensor envelope for the planned touches. Start the large-sample workflow with one digit per plate, positioned within printable and measurable bounds. Report rejected meshes or layouts with their upstream IDs and reasons. Keep output for different print scales distinguishable so a new import cannot silently replace the plate referenced by a saved run. [Plate layout](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/slicing/layout.py) · [Plate manifest](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/slicing/plate.py) · [Slicing pipeline](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/slicing/pipeline.py)

## Protocol settings and touch locations

Add a configurable active sensor diameter with a default of **22 mm**. Use the active diameter for footprint and overlap calculations. Use the existing housing dimensions and protrusion for mechanical clearance. Store the specimen scale with the plate and snapshot the selected acquisition settings with the run. [Machine settings](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/machine_settings.toml#L77)

| Protocol | Settings | Planning rule |
| --- | --- | --- |
| Centered | Maximum sample fraction strictly between 0 and 1 | Scale XY proportionally so the entire projected mesh fits inside a circle of diameter `active diameter × fraction` about the sample origin. At 22 mm and 0.5, the limit is 11 mm. Plan one vertical touch at the origin. |
| Random offsets | Same small-sample scale, positive touch count, random seed | Reuse the same small plate. Sample sensor centers uniformly in a disk about the sample origin, allowing a positioning margin inside the active radius. Accept only locations with verified digit overlap and clearance. Generate and save exactly the requested number of valid offsets or report why the plan is infeasible before motion. Use reproducible per-sample random draws. |
| Grid scan | Sample size multiple greater than 1, positive grid rows and columns | Scale the longest XY dimension to `active diameter × multiple`. Place a touch at each bounding-box grid cell center whose sensor footprint overlaps the digit. Keep empty cells in the plan with their row, column, and status. Preview the grid and flag areas of the digit that the planned footprints do not cover. |

Use the projected mesh for overlap and the mesh surface under the active disk for expected first-contact height. A centered sensor can cover digit strokes even when its axis falls in a hole. Keep the sample origin, per-touch XY, and nominal contact height as distinct values.

## Z scaling and clearance above the bed

Scale Z independently from XY using a configurable physical sample height. Keep the same digit’s Z geometry across XY sizes when comparing protocols with the same indentation settings. Check the actual geometry under each planned footprint, including any backing and the bed plane. Choose a sample height that provides the required clearance at the planned locations.

For each touch, apply this clearance budget in millimeters:

```text
stroke_mm = step_count × indentation_per_step_mm
required_clearance_at_contact_mm = max(1.0, stroke_mm) + bed_clearance_margin_mm
```

The margin is positive, configurable, and must remain above the bed after the full stroke. Account for calibration, print-height, and positioning uncertainty when evaluating the clearance. With 10 × 0.1 mm steps and an illustrative 0.5 mm margin, the minimum verified clearance at first contact is 1.5 mm. Use the physical pilot to establish the default margin and sample height.

- Before motion, check the calibrated XY target, hover and travel Z, and available Z travel for the entire indentation sequence. Use the sensor and housing envelope to check clearance from nearby prints, fiducials, and fixtures at the planned approach and deepest position.
- Bound the downward contact search with the calibrated bed clearance. The current Measure path allows a search beyond the expected top, so pass a per-touch search limit for benchmark runs. If contact is missed within that limit, record the miss and use the existing safe retraction and skip behavior.
- After contact, use the measured contact Z and calibrated bed reference to check the remaining clearance before indenting. If the full configured stroke cannot be performed within the margin, record the reason and retract. Preserve the existing force-limit behavior throughout. [Hover targeting and calibration transform](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/pathprogrammer/measure.py#L70) · [Current contact search](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/pathprogrammer/ui/main_window.py#L513)

## Measurement integration and outputs

1. Add the MNIST import and sizing controls to the plate workflow. Add protocol selection, random count and seed, grid rows and columns, and a touch-plan preview to the measurement workflow. The preview should show sample size, planned touch count, empty grid cells, and preflight failures. The same small plate should support switching between centered and random-offset acquisition.
2. Extend the plate metadata and measurement targeting to support multiple locations per part. Plan the run in bed coordinates, then transform the locations through the existing fiducial calibration. Use the same validated plan for preview and execution. Legacy manifests should continue to generate one centered touch per part.
3. Feed the resolved targets into the existing **Do whole measuring procedure** sequence. Reset the indentation origin at every location and retract before lateral travel. Keep manual hover and next-point navigation consistent with the displayed locations when a benchmark plan is active. [Plate UI](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/pathprogrammer/ui/plates_panel.py) · [Measurement UI](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/pathprogrammer/ui/measure_box.py) · [Measurement procedure](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/pathprogrammer/ui/main_window.py#L594)
4. Preserve photo capture and `measurements.csv`. Extend `procedure.json` with the dataset provenance, scale, protocol settings, clearance budget, and complete planned locations. Give each location a stable touch ID and record its sample ID, bed XY, offset or grid indices, outcome, and photos. Preserve measured contact Z, indentation, and force so partial, missed, or force-limited touches can be identified. Ensure photos from repeated touches on the same digit have unique names and can be joined to their touch IDs.
5. For grid scans, provide a position-aligned view of images at a common indentation with empty and missed cells visible. Pixel-level stitching depends on calibrated camera scale and orientation and can follow once the grid acquisition is validated.

## Implementation order and acceptance criteria

Implement **centered first**, then **random offsets on the same small plate**, then **grid scans**. Add targeted cases to the existing slicing, measurement, and fake printer and camera procedure tests. [Slicing tests](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/tests/test_slicing.py) · [Measurement tests](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/tests/test_measure.py) · [Procedure tests](https://github.com/Cubey00/prusa-direct-drive/blob/12aa86c72dc33f450c2807b43d37bb909fa7f01d/tests/test_procedure.py)

- The importer can process a full split. A selected digit keeps its upstream ID, label, and Z geometry when prepared at different XY scales for the same indentation profile.
- A centered plan has one touch per digit, fixed-seed offset plans reproduce the requested valid locations, and grids retain all row and column records including empty cells.
- A valid run takes one contact photo plus one photo per completed indentation step, subject to the existing force-limit behavior. STOP, no contact, and retract-before-XY behavior remain covered.
- Tests cover an unsafe planned target, a missed contact at the search limit, and a measured contact that leaves insufficient clearance. Each case must prevent the unsafe motion. A valid target preserves the configured margin at the deepest step.
- The run outputs identify every touch and its images, including two touches on the same digit at the same indentation. Existing local STL and 3MF datasets and older manifests continue to work.
- For the hardware pilot, print a digit with a hole and a narrow digit at both scales. Inspect the sliced geometry and verify the actual contact height, bed clearance at full indentation, offset repeatability, and grid coverage before a full collection run. Record hardware verification separately from automated test results.
