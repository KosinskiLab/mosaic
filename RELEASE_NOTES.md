# Release Notes v1.4.0

Version 1.4.0 brings automatic mesh quality checks with local repair, new Sculpt tools, clipping and batch work across sessions.

## Features

- Meshes are checked for defects, which can be inspected and resolved automatically.
- Sculpt can erase triangles and connect open boundaries.
- Clipping planes to look inside objects.
- Working with many sessions is easier. Sessions can be linked to their tomograms, which then open together with the session, and files such as picks or meshes can be imported into many sessions at once.

## Improvements

- Meshes are consistently oriented outward.
- Faster loading of large meshes.
- Simpler batch navigator and Rename dialog.
- Outlier removal and presets in the pipeline builder.
- Reproducible clustering and sampling.
- Background jobs recover from worker crashes and stop workers that exceed the memory limit.

## Bug Fixes

- Fixed false self-intersections on flat surfaces.
- Fixed script arguments altering text and path values.
- Fixed panels not following the main window.
- Fixed the sculpt cursor on VTK 9.7.

## Breaking Changes

- Mesh Delete and Mesh Add modes are replaced by Sculpt's Erase and Connect.
- Task cancelling has been removed.
- Center of Mass is the only downsampling method in the GUI.
- Pipeline runs fail on any failed geometry.
- Sessions are saved as `.mosaic` files. Legacy `.pickle` sessions still open.

## Developer Notes

- New `mosaic.meshing.defects` package with `check_mesh` and `fix_defect`.
- Indexed session format in `mosaic.formats.session`.
- Imports record their source file in the geometry metadata (`_meta["source"]`).
- The code base follows ruff conventions.

## Installation

```bash
pip install -U mosaic-gui==1.4.0
```

---

# Release Notes v1.3.1

Version 1.3.1 adds a shape parameter field to the Export Data functionality of the pipeline. This allows for defining tomogram shapes, for instance used for Relion5 export. The corresponding writers have been updated to emit a warning if the shape is unavailable and inferred from the bounding box of the data.

# Release Notes v1.3.0

Version 1.3.0 brings interactive mesh sculpting, application-wide undo/redo and various smaller features.

## Features

- Interactive mesh sculpting to simplify local repair/smoothing.
- Application-wide undo/redo that covers sculpting, mesh edits, geometry operations, point subsetting, and actions in the Model and Segmentation tabs.
- 3D ray-cast volume rendering in the volume viewer.
- Star files now read/write the pixel size from/to the header when available.

## Improvements

- Projection mode is exposed in Property Analysis and under Parametrization > Project.
- General polish, including a repositioned Properties dialog anchor, harmonized options across Property Analysis metrics, and tidied margins.

## Bug Fixes

- Fixed vertex properties being lost on segmentation and volume geometry round-trips.
- Fixed a lock-up in Property Analysis when Live Update was combined with a filter.
- Fixed the tab indicator not resizing with its tab.
- Guarded against a `max_hole_size` of `0` during mesh repair.
- Made the initial guess for Cylinder parametrization more stable.
- Improved updater handling and various smaller fixes.

## Developer Notes

- New `mosaic.undo` module exposes a process-wide undo/redo stack (`STACK`, `UndoStack`, `UndoEntry`); subsystems push one `UndoEntry` per change with `undo` and `redo` closures.
- New `mosaic.swaps` module holds reversible change dataclasses (`GeometrySwap`, `GeometrySubset`) and apply/restore helpers shared by the GUI interactor and the REPL.
- New `mosaic.sculpt` package exports.
- `DataContainerInteractor` now exposes its container via a `container` property; VTK and LOD responsibilities moved from `interactor.py` into `viewport.py`.
- Geometry composes an `InteractionLOD` (`mosaic.lod`) instead of owning LOD logic.
- File I/O was restructured around a new `mosaic.formats.records` module with symmetrized reader and writer paths.

## Installation

```bash
pip install -U mosaic-gui==1.3.0
```

---

# Release Notes v1.2.4

Version 1.2.4 makes Mosaic run better on laptops and machines without dedicated GPUs and improving the DTS simulation workflow.

## Features

- Geometries now switch rendering detail. Scenes with large numbers of points are significantly faster on laptops and machines without a dedicated GPU. This can be configured in Preferences > Appearance > Render > Balanced or the icon in the top right.
- Onboarding workflow system, including a practical walkthrough for basic features.
- Shrink Wrap as new mesh generation method that wraps a surface around point cloud data, which handles cases where alpha shapes fail.
- The DTS dialog has been simplified and restructured to make setting up simulations, adjusting parameters, and analyzing trajectories straightforward.
- Volume viewer loads faster, renders as a viewport overlay, and supports OME-Zarr arrays.

## Improvements

- Faster animations, several macOS and Linux compatibility fixes.
- General design refresh: updated typography, expanded icon set, and layout improvements throughout.

## Bug Fixes

- Fixed backmapping bugs.
- Fixed import error in `MeshEditInteractorStyle`.

## Breaking Changes

- The HMFF dialog has been removed. HMFF simulation setup continues through the DTS dialog.

## Installation

```bash
pip install -U mosaic-gui==1.2.4
```

---

# Release Notes v1.2.2

Version 1.2.2 introduces an interactive shell for scriptable control, along with mesh processing improvements and dependency cleanup.

## Features

- Interactive shell: A REPL-based command interface (`mosaic-shell`) with auto-complete for scripting geometry operations, file I/O, and session management.
- Batch rename dialog: Rename multiple geometries at once.
- Higher quality tomogram-on-mesh projections.

## Improvements

- Revised fairing weights for ball pivoting and alpha shapes to be easier to tune. However, the same numerical values will have different effects compared to previous versions.
- Touched up volume viewer to include auto contrast button and speed up loading.
- Removed `pymeshlab` dependency; mesh repair now uses `libigl` exclusively. Consequently, Poisson meshing no longer accepts a range of fine tuning parameters.
- Migrated to `libigl==2.6.1` which fixes random crashes during curvature computation.
- Replaced MarchingCubes with FlyingEdges and windowed sinc smoothing.
- Unified pipeline executor into a single REPL-based module.
- Centralized method annotations in the operations registry.
- Background operations should execute faster, as workers can now be reused across jobs, eliminating overhead from imports and env setup.
- Subsetting on segmentation representations is faster.
- Point selection got slightly faster overall.

## Bug Fixes

- Fixed trajectory animation updates during live view.
- Minor bug fixes in export dialog and property analysis.
- Geometry base color was not propagated correctly on duplicate.

## Installation

```bash
pip install -U mosaic-gui==1.2.2
```

---

# Release Notes v1.2.0

Version 1.2.0 introduces segmentation geometries, medial meshes, and interactive animation waypoints, alongside improvements to property analysis and rendering.

## Features

- **Segmentation Geometry:** A new geometry type for rendering dense segmentations more efficiently.
- **Tomogram Visualization on Meshes:** Visualize tomogram data projected onto mesh surfaces.
- **Membrane Thickness Computation:** Calculate membrane thickness as a geometry property.
- **Projection Angle Calculation:** Compute projection angles for geometry data.
- **Medial Meshes**
- **Interactive Animation Waypoints**

## Improvements

- Added filtering to the Property Analysis dialog.
- Added throttling to various interactive widgets for smoother performance.
- Made automatic property updates on render changes opt-in.
- LUT updates are now applied on filter changes.
- Show queued tasks in the task manager.
- Added mesh export support in pipeline configurations.
- Dock widgets share available screen space using scroll areas, avoiding overdrawing.
- Improved error handling in template matching scripts.

## Bug Fixes

- Fixed rendering inconsistencies with volume geometries.
- Fixed minor coloring bugs.
- Fixed normal vector rendering for geometries without normals.
- Fixed visual issue with pipeline cards.
- Fixed minor bugs in dialogs.

## Installation

```bash
pip install -U mosaic-gui==1.2.0
```

---

# Release Notes v1.1.0

Version 1.1.0 introduces pipelines, a major new feature for batch processing and automation, alongside several improvements to mesh processing and user interface.

## Features

- **Scriptable Pipeline System:** A complete pipelining module that enables batch processing workflows through both GUI and CLI (`mosaic-pipeline`). Includes a pipeline builder with composition safeguards and a dedicated tutorial in the documentation.
- **Composable Animations:** Animations can now be composed and scripted for creating complex visualization sequences.simplifying meshes.
- **Task Monitor** Better feedback during parallel operations with progress and stdout/stderr queue handling.
- **Searchable Object Browser** Quickly subset large object collections.

## Improvements

- Updated cache in Property Analysis operations to improve performance.
- Consolidated and updated widgets with refreshed styling.
- Allow for selecting multiple groups in object browser.
- Generalized remove and merge methods for geometry operations.
- FlyingEdges mesh algorithm now automatically closes edges.

## Bug Fixes

- Fixed coloring issue for Volume Geometries.
- Fixed display issues in the progress dialog.
- Fixed signal disconnects for dock widgets.

## Installation

```bash
pip install -U mosaic-gui==1.1.0
```
