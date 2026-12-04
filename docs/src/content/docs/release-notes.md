---
title: Release notes
description: What changed in each Terrano release.
---

Downloads for every version are on the [GitHub releases page](https://github.com/chamuth/terrano/releases).

## 0.2.3

The editor view the right way round, and one camera for both 3D views.

- **Fixed: mirrored editor view.** The Editor 3D view showed every level as the mirror image of the game: a road bending left in game bent right in the editor. It now shows the level the same way round as the Real view, the 2D view and BeamNG. Your terrain and exports are unchanged; only the editor's picture is flipped. The shading looks as before.
- **New: camera follows you between views.** Switching between Editor and Real keeps the camera in the same place, looking the same way, with the same field of view, so both show the same picture.
- **New: From Editor.** A button on the Real view's toolbar that copies the editor's camera exactly. For views the Real orbit camera can't hold (nearly flat or looking up), it switches to fly mode at the same spot.
- **New: axes gizmo in the Real view.** The Real view has the editor's X / Y / Z gizmo in its corner, so you can check both views point the same way.
- **Fixed: closing Terrano.** Closing the window while the Asset Browser was loading thumbnails could end in an error instead of a clean exit.

## 0.2.2

Fords for off-road trails, and trees you can climb over.

- **New: fords.** Each road class on the Road Network node has a **Fords** option, off by default. With it, that class wades through water on the bed instead of crossing on a causeway or bridge: deep crossings for off-road trails. Bridges over gorges are still built.
- **New: bark mesh collision.** The Tree Editor's **Collision** setting has a **Bark Mesh** option: every wood surface of the tree collides, not just a box around the trunk. Vehicles can climb over root tangles, fallen logs and stumps.
- **Fixed: Linux build.** The Linux download now includes the audio library that the Real view's sound preview needs.

## 0.2.1

Ambient sound, bridge supports, and terraced hillsides.

- **New: Ambience node.** Gives a level its sound the way stock BeamNG levels do. It splits the map into zones (field, forest, forest river, hill, mountain, coast, town) and assigns each one one of the game's built-in ambiences. It also adds a reverb, wind in the trees for the level's forest, flowing water along the rivers, and lapping water along lake shores. A **Region** preset picks the sounds. Select the node to see its zones, and turn on **Sound** in the Real view toolbar to hear a preview while you fly around. See [Ambience](/nodes/ambience/).
- **New: bridge supports.** Bridges now stand on something. Each span gets abutments with wingwalls and, depending on what it crosses, column or wall piers (**Pier Spacing**), piers set clear of a road passing underneath, or a box culvert over a narrow stream (**Culvert Max Span**). They are exported as models in the level and drawn in the Real preview. Turn them off with **Bridge Supports** on the Road Network node.
- **New: contour terraces.** The Filter node's Terrace type has a **Terrace Mode**. **Contours** cuts flat beds of a fixed **Step Height** along the hillside, joined by narrow risers, with an optional bund along each bed's edge: rice paddies and terrace benches.
- **New: planting in rows.** Each Foliage tier has a **Row Spacing**. It plants that tier in rows along the contours, each plant turned along its row, for tea estates, vineyards and hedges. Rows end where the slope steepens and new ones start where it flattens, as on real estates.
- **New: credit in created levels.** Create Level has a **Credit Terrano** option, on by default. It adds a line to the level's description and a faint "Made with Terrano" in a corner of the terrain colour map. Exported terrain also carries an invisible Terrano signature in its heights and level files.
- **Examples:** Forest Rally Stage, Lake District and Rural County have an Ambience node.

The Ambience node's output hasn't been checked in game yet. Please report anything that sounds wrong.

## 0.2.0

Highways and designed junctions. See [Highways and junctions](/roads/highways-junctions/) and the new **Interstate** example.

- **New: A+ highways.** A fourth road class: a dual carriageway with two one-way carriageways either side of a median, laid out like Road Architect's `Hwy_2W_2L`. **A+ Through Roads** run from one map edge to another, **A+ Spurs** come in from an edge and carry on as A roads. Each carriageway exports its own surface, edge and lane lines, and a one-way AI road. Narrow medians are paved, and a highway that crosses another bridges it.
- **New: diamond interchanges.** Other roads meet a highway only at interchanges, one every **Interchange Spacing**. Each has a crossing A road on a bridge and four one-way ramps with tapers, lanes alongside the carriageway and chevroned gores.
- **New: lane-drop transitions.** A road that reaches the dead end of the class above (A+ to A, A to B, B to C) carries on from it, and the wider road narrows over its class's **Taper Length**. Lines and AI roads run straight on.
- **New: junctions.** T-junctions open into rounded corners (**Corner Radius**) with a give-way line. Side roads opposite each other meet as one crossroads (**Crossroads Snap**). **Roundabouts %** turns level A/A and A/B junctions into one-way rings around a raised island.
- **New Roadside categories:** **Highway Barriers**, **Median Barrier**, **Narrowing Signs** and **Junction Signs** (side-road warnings, give-way and roundabout signs).
- **Fixed: terrain colour in new levels.** The generated colour map was stretched across the terrain, so grey road colour and grass colour showed up hundreds of metres from where they belonged. Paved areas (narrow medians, ramps, pads) now keep their colour where no decal covers them.
- **Fixed: bridges.** Decks use opaque common-content materials (`m_asphalt_new_01`, `ind_concrete`) instead of materials BeamNG drew as see-through or as "NO MATERIAL". Saved projects are converted on export, and Create Level warns about translucent deck materials. The ground under a span is kept below the deck, so cars no longer hit bumps where a bridge begins or ends.
- **Fixed: road decals.** Edge lines no longer wave in bends, where the spacing between decal nodes changed abruptly. Junction corners close inside the main road, junction lamps no longer stand on the road, and ramps get no grass edges over their lanes and gores.
- **Fixed:** a town street that carries on from another road's open end keeps that junction instead of ending in a T into empty ground.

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
