---
title: Release notes
description: What changed in each Terrano release.
---

Downloads for every version are on the [GitHub releases page](https://github.com/chamuth/terrano/releases).

## 0.1.2

New builds, made in minutes instead of over half an hour.

- **Downloads:** the program's libraries now sit in an `_internal` folder next to `terrano.exe`, and the Windows download is about 40 MB smaller. Unzip into a new folder rather than over an older version.
- **New:** `terrano --self-test report.txt` checks an installation without opening a window (libraries, GPU or CPU backend, OpenGL) and writes a report to attach to bug reports.

## 0.1.1

A bug-fix release.

- **Layout:** the 3D Scene and 2D Heightmap now fill the middle of the window, side by side, as one fixed area instead of two docks. Drag the bar between them to resize them, and show or hide each from the **Window** menu. Their split and visibility are saved with the window, with named layouts and by **Reset Layout**.
- **Fixed:** the panels no longer resize by themselves. While BeamNG assets were being indexed, the side panels kept widening and the viewports kept shrinking for several seconds after the editor started or after **Reset Layout**.

Layouts saved with 0.1.0 still load; the views start at the default split.

## 0.1.0 — first release

The first public build of Terrano. Expect rough edges, and please report bugs in [GitHub Issues](https://github.com/chamuth/terrano/issues).

### Downloads

| Platform                                     | File                             |
| -------------------------------------------- | -------------------------------- |
| Windows 10/11 (x64)                          | `terrano-windows-x86_64-gpu.zip` |
| Linux (x64, glibc 2.35+, e.g. Ubuntu 22.04+) | `terrano-linux-x86_64-gpu.zip`   |

Unzip it and run `terrano.exe` (Windows) or `terrano` (Linux). You don't need to install Python. The builds use CUDA on an NVIDIA GPU, which needs only a recent driver, and fall back to the CPU everywhere else. Run with `--no-cuda` to force the CPU. See [Installation](/start/installation/) for details.

### Highlights

#### Node-based terrain

- Generator, filter and mask nodes stack into a layer tree. When you change a node, only that node and the ones after it are recomputed.
- Erosion in physical units, so results look the same at any resolution: valleys (stream power), talus, hydraulic gullies, rock hardness and rain maps, base level, and alluvial fans.
- Strata, Slump and Flow Warp filters for layered cliffs, landslides and feathered drainage.
- Masks from shapes, painting, terrain features, erosion maps, roads, water and settlements, plus Keep Out areas that later nodes avoid.

#### Water

- Rivers, lakes, swamps and sea come from real drainage and are carved into the terrain. They export as animated River, WaterBlock and WaterPlane objects.

#### Roads

- A/B/C road networks that route around the terrain with switchbacks and hairpins, stay within a maximum grade, and are carved with proper cut and fill.
- Bridges, causeways, junctions, markings, wear, cracks, tyre marks, puddles and mud sections with ruts.
- AI navigation roads in BeamNG.

#### Settlements, buildings and props

- Towns, villages, hamlets, farmsteads, industrial yards and roadside services, with streets the road network connects.
- Buildings placed on graded lots that face the streets, from built-in lot templates that use stock BeamNG models.
- A Props node for objects you place by hand, with a move gizmo in both 3D views.

#### Vegetation and ground

- Foliage in tiers (canopy, small trees, shrubs, rocks, clutter) that follow moisture, slope, sun aspect and seeding around existing trees.
- Ground Cover layers paint terrain materials and grass, and scatter terrain decals.
- **Tree Editor:** a procedural tree generator in the spirit of SpeedTree, with seven species templates. Trees are built as ordinary BeamNG forest items.

#### Real preview

- An in-editor view of the level as BeamNG would render it: physically based lighting, shadows, ambient occlusion, TAA, GT7 tone mapping, LODs and impostors, and grass. It also has a fly mode at eye height.

#### BeamNG export

- **Export into an existing level:** writes the terrain, materials, roads, water, forest, decals and objects. Re-exporting gives the same result, and the level's original forest and decals are kept as backups.
- **Create a new level:** a complete, self-contained level with generated terrain colour maps, the material definitions it needs, a spawn point and rendered preview images. It can also be written as a mod zip.
- An asset library indexes your BeamNG install and mods, with thumbnails and a picker for every asset field.

### Examples

The download includes 11 [example projects](/examples/) in the `examples/` folder next to the executable, from Rolling Hills and a Forest Rally stage to the Sri Lankan lowlands. Open one with **File > Open**.

### Known limitations

- macOS isn't supported yet.
- The Real preview needs OpenGL 3.3. Without it, the editor view still works.
- Some BeamNG behaviour hasn't been checked in game yet, namely how nested prefabs are rotated and how decal instances are ordered.

### License

Terrano is free software under the [GNU General Public License v3.0](https://github.com/chamuth/terrano/blob/master/LICENSE).
