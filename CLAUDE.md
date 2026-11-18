# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Terrano is a desktop procedural terrain editor (PyQt6 + VisPy) that builds heightmaps from a tree of generator, filter, and mask nodes. Number crunching runs on the GPU through CuPy when it is available, and falls back to NumPy/SciPy otherwise. There is no requirements file. The dependencies, taken from the imports, are PyQt6, vispy, numpy, scipy, Pillow, and optionally cupy (`cupy-cuda12x`).

## Commands

All commands run from the repo root, because imports are absolute (`from src.core...`).

```sh
python main.py              # launch the editor (uses the GPU if CuPy works)
python main.py --no-cuda    # force the CPU backend (sets TERRANO_NO_CUDA=1 before imports)

python -m unittest discover -s tests -p "test_*.py"     # run unit tests (pytest is not installed)
python -m unittest tests.test_mask_drawing               # run one test module
python -m unittest tests.test_dynamic_naming.TestDynamicNaming.test_generator_naming  # run one test

python tests/verify_gpu.py        # manual script: builds a scene and checks the GPU/CPU pipeline
python tests/check_cupy_error.py  # manual script: diagnoses a CuPy install
```

Set `TERRANO_NO_CUDA=1` in the environment to run tests deterministically on the CPU. No linter or formatter is configured.

## Architecture

### Compute backend (`src/core/backend.py`)
This module picks `xp` (cupy or numpy) and `ndimage` (cupyx.scipy or scipy) **once, at import time**, after a GPU smoke test. Write processing code against `xp`/`ndimage`, not `np`, and use `to_device`/`to_cpu` when crossing the boundary. The env var must be set before anything imports `backend`, which is why `main.py` handles `--no-cuda` before its other imports.

### Scene graph = processing pipeline (`src/core/scene.py`)
The core of the app. `Entity(QObject)` is a tree node with nine types (`EntityType`): `TerrainEntity` (ROOT), `GeneratorEntity`, `FilterEntity`, `MaskEntity`, `RoadNetworkEntity` (ROAD, in `src/core/road_entity.py`), `FoliageEntity` (FOLIAGE, in `src/core/foliage_entity.py`), `GroundCoverEntity` (GROUND_COVER, in `src/core/ground_cover_entity.py`), `WaterEntity` (WATER, in `src/core/water_entity.py`), and `RoadsideEntity` (ROADSIDE, in `src/core/roadside_entity.py`). Entities can keep non-property state through `get_extra_data()` / `set_extra_data()`, which the serializer stores under a `"data"` key. `Entity.preceding(entity_type)` returns the enabled nodes of a type processed before a node (a pre-order walk from the root that stops at the node); leaf nodes use it to read the results of earlier nodes.

- **Properties schema:** each entity declares its parameters in `__init__` with `define_property(name, type, default, min, max, options, group)`. The Inspector panel builds its UI from this schema (grouped, with visibility toggled by `set_property_visible`). One entity class covers many algorithms: the `"Type"` property chooses the algorithm, and `update_property_visibility()`/`update_visibility()` show only the fields that apply. To add a new generator or filter variant, add a `Type` option, its properties, a visibility rule, and a branch in `on_process`. The algorithm itself goes in `src/generators/` or `src/filters/`. String properties that name BeamNG assets pass `resource=` (an asset kind such as `"forest_item"`, `"terrain_material"`, `"decal_material"`, `"material"`, or `"shape|forest_item"`) and `multi=True` for comma-separated lists. The value stays a plain string; the Inspector shows a `ResourceField` with picker, thumbnail and validation instead of a text box.
- **Auto-naming:** when `Type` changes, `set_name_automatic()` renames the entity, unless the user has set a custom name (`_has_custom_name`, set by the `name` setter). `tests/test_dynamic_naming.py` covers this.
- **Processing:** `Entity.process(heightmap, mask, terrain_size, input_version)` copies its input, runs `on_process` (which mutates the array in place), then passes the result through its children in order. Children therefore form a sequential layer stack, not a merge. `MaskEntity.process` overrides this: it computes a mask, multiplies it by the parent mask, and passes the combined mask to its children, which then apply only inside the masked area.
- **Caching (in memory only):** each node caches the output of its *own* `on_process` in `_self_cache`, keyed by `(input_version, mask_version, _revision, terrain_size, shape)`. Versions are deterministic hashes (`_make_version`), so an edit recomputes only the edited node and the nodes after it. Nodes before it, and the parents of an edited child, hit the cache. `set_property` bumps `_revision` unless the property was defined with `affects_output=False` (brush settings) or belongs to the `"Export Settings"` group. Data changed outside the property system (painted masks, loaded mask files) must call `invalidate()`. Passing `input_version=None` disables caching downstream. `is_dirty` is only a UI status; it is not used for cache validity. Cached arrays are shared, so never mutate a `process()` result or input in place.
- **Masks:** `MaskEntity.process` caches the effective mask and passes `mask_version` to its children. Only `Feature` masks depend on the upstream heightmap.
- **Cancellation:** `process(..., cancel=callable)` raises `ProcessCancelled` at node boundaries. Long `on_process` loops call `self.check_cancelled()` once per iteration.
- **Signals:** `changed`, `structure_changed`, `renamed`, and `status_changed` bubble up the tree (`mark_dirty` relies on this for propagation). `EditorWindow` listens on the root and runs a 300 ms debounced regeneration. The hierarchy panel connects `structure_changed` only on the root.

### Editor wiring (`src/ui/editor_window.py`)
`EditorWindow` is the main window. It owns the root `TerrainEntity`, a `QUndoStack`, the `ProjectManager`, and the dock panels (`ui/panels/`: hierarchy, inspector, resources, export) plus the 3D `TerrainViewport` and 2D `HeightmapViewport`. Regeneration runs off the UI thread in `TerrainWorker` (QThread), which allocates the heightmap from the root's `Resolution`, calls `root.process(...)`, and emits `result_ready` with a CPU array. **Only one worker runs at a time.** A new request cancels the running worker and sets `pending_update`; `_on_worker_finished` (connected to QThread's `finished`) then starts the next run. Workers share the entity caches, so concurrent runs would race. Regeneration pauses while in mask-drawing mode. The mask preview (`update_mask_view`, which runs on the UI thread) is debounced through `schedule_mask_view`. The 3D viewport builds a preview mesh capped at `TerrainViewport.PREVIEW_MAX_RESOLUTION` (1024) and passes precomputed normals to VisPy.

Generators in `src/generators/` return `xp` arrays and seed a local `np.random.RandomState`. The random lattices are drawn on the CPU so results are identical on both backends. Avoid `int64`/`float64` operands in float32 math, since NumPy promotes the result to float64.

Edits that users should be able to undo go through the `QUndoCommand` subclasses in `src/core/commands.py` (add, remove, move, rename, property change, apply preset), pushed onto the shared undo stack. Do not call `set_property` directly from UI code.

### Roads (`src/core/road*.py`, `src/ui/road_editor.py`)
`RoadNetworkEntity` is a leaf node. It lays out an A/B/C road network (A main roads, B back roads, C trails) and carves it into the heightmap.
- **`roads.py`:** the data model (`Road`, `RoadNetwork`, `RoadClassParams`, `EarthworkParams`) and geometry helpers. World x/z map to pixels as `(x + size/2) / size * (N - 1)`, the same mapping as the mesh.
- **`road_generation.generate_layout`:**
  - Builds a routing grid and a directed `scipy.sparse.csgraph` graph per class. Edge cost grows with (grade/max)², with ×100 above max grade.
  - Adds adaptive shallow "contour moves" so steep slopes get switchbacks.
  - Samples destinations, then routes hierarchically: manual roads first, then A (Prim order), B, C. Each route is one multi-source Dijkstra from the existing network, so it ends in a T-junction.
  - `_group_switchbacks` turns Dijkstra's sawtooth into real legs.
  - Switchback legs are grouped to (60 + 200 x straightness) m: hairpins between legs meeting at a narrow V need ~5 radii of straight on each side.
  - **Geometry** (`_route`): Douglas-Peucker simplification into straights joined by circular arcs (`_round_corners`), like road design. Gentle bends get a radius growing with straightness; others `hairpin_radius(params)` (max(7, 1.5 x width)). Ordinary corners that can't fit 0.8 x that radius are dropped first (`_drop_tight_corners`, removes routing wiggles).
  - **Hairpins** are found and built over a stretch of road (a routed turn is often two corners with a stub between), not per vertex: a short fillet when it fits within 2.5 radii, else a "light bulb" loop beyond the apex (`_bulb`, keeps the length the climb needs; a fillet on a narrow V cuts ~85 m off the tip and the profile then can't follow the ground), rejected if it comes closer than width + 2 x shoulder + 4 m to the rest of the road, else the largest fillet that fits.
  - **Safety net:** `_remove_loops` cuts short self-crossing loops and `_remove_cusps` removes vertices tighter than r/2. Points are kept at r/4 spacing; coarser resampling turns the arcs into polygons. Never leave cusps or overlapping loops: offset marking lines spike, carving one leg wrecks the other, and vehicles can't drive them. Gaussian smoothing of the plan broke grades on side slopes.
- **`compute_profiles`:** smooths terrain heights along each road, clamps them to the max grade per segment, and limits deviation from the terrain to `Max Cut/Fill`. Junction ends are pinned to the parent road's height. `_vertical_curves` then rounds the crests and dips the clamp leaves (Gaussian of `Profile Smoothing`, defaults A 40 m / B 20 m / C 4 m, which can't exceed the max grade), keeping the pin and straight bridge decks, then re-clamps (uneven sample spacing). Without it A roads had ~60 m vertical curve radii (about 0.5 g at 60 km/h).
- **`road_carving.carve_roads`:** stamps roads one at a time (C, then B, then A) against the already-carved terrain. The cross-section is surface with camber, then shoulder, then `clip(current, edge - fill*e, edge + cut*e)` with a ditch in cuts. Only tiles near each road are processed. It also returns per-class uint8 surface masks.
- **Entity caching:** the 2D layout is cached on `(input_version, mask_version, routing properties, manual revision)`, so earthwork edits only re-carve. `Lock Layout` drops `input_version` from that key. Results are stored on the entity as `network` and `road_masks`, which the overlay and exporters use.
- **Hand-placed data** lives in `entity.manual` (`roads` control points, `destinations`). The UI changes it only through `EditRoadDataCommand`, driven by `RoadEditController` (via `TerrainViewport.road_edit`).
- **Viewport:** `pick_terrain()` raycasts against the heightmap; mask painting uses it too. `set_road_overlay()` draws centrelines (bridge spans in cyan), destinations and edit handles.
- **Water and bridges:** routing multiplies edge costs by `1 + Water Crossing Cost x wet fraction` from preceding Water nodes, and destinations avoid water. `compute_profiles(..., bridge=BridgeParams, water_level=...)` finds bridge spans where the grade-limited (unclamped) profile rides more than `Bridge Min Clearance` above the ground or crosses water. Each span is extended by the abutment length; it is rejected if too long or near a junction end. The deck runs straight between the span ends and stays `Bridge Water Clearance` above water. Spans are stored as `road.bridges` (inclusive sample ranges), and `carve_roads` leaves those samples' pixels untouched (no surface mask either). `project_pixels` in `road_carving.py` is the shared pixel-to-polyline projection, also used by river carving.
- **Widths:** each road has its own `Road.width`, drawn by `assign_widths` from the class `Width` +- `Width Variation %` (per seed and road order, 0.25 m steps) after layout. Anything sizing a road uses `roads.road_params(road, classes)` (class params with the road's width), never `classes[road.cls].width` (carving, profiles, foliage clearance, roadside, exporters).
- **Markings** are export-only per-class settings (`Centre Line` None/Solid/Dashed/Double, `Edge Lines`) plus materials in the "Markings" group. They are exported as extra DecalRoads offset from the centreline, with `drivability: -1` so the AI ignores them. `marking_gaps` stops a joining road's lines at the parent's edge and breaks the parent's edge line across the mouth (lines are split into several DecalRoads).
- **Road decals** (export-only, `beamng.decal_roads`), lower `renderPriority` on top as in stock levels: lines 2, junction dirt 3, wear overlay 5, edge blends 7, surfaces A 10 / B 11 / C 12. The surface `Decal Material` must be a full-coverage texture (`road_asphalt_2lane_west_coast_usa`, `road_asphalt_light`): stock `AsphaltRoad_variation_*` are ~10% opaque overlays laid over terrain-painted asphalt and look invisible on their own, so they are the `Overlay Material`. `Grass/Dirt Edge Material` decals are centred on each surface edge, chosen per stretch by `verge_sampler` (Ground Cover preview colour 6 m beyond the shoulder is green, and the slope is under 30 deg), skipped on bridges and broken at junctions like edge lines. Where an `Unpaved` road joins a paved one, `junction_dirt_paths` lays `Junction Dirt Material` along both turning paths into the near lanes (right-hand traffic). `textureLength` comes from the material texture's aspect x width (`decal_texture_length`, needs the catalog), which matches stock values.

### Foliage (`src/core/foliage.py`, `src/core/foliage_entity.py`)
`FoliageEntity` is a leaf node with five fixed tiers placed in order: Canopy, Small Trees, Shrubs, Rocks, Clutter (forest-floor plants). Random streams are drawn in `SEED_ORDER` (Rocks last, added later), so adding a tier never reshuffles the others.
- **Pass-through:** it overrides `process()` and returns its input heightmap *and version* unchanged, so foliage edits never re-run later nodes. Placement is cached on `(input_version, mask_version, _revision, ...)`, and the result is stored as `entity.foliage` (a `FoliageSet`).
- **Heights:** instances store only x/z, yaw, scale and a `variant` value. Heights are sampled from the final heightmap when the overlay or an exporter needs them.
- **Density:** the forest-patch field is fBm value noise, biased by suitability (moisture from D8 flow accumulation at 256², slope, treeline) and thresholded at the `Forest Coverage` quantile. Each tier's habitat (Forest / Edge / Open / ...) combines with its slope, height-band and moisture terms and the parent mask.
- **Sampling:** jittered candidates, then `_thin` (a vectorised random-priority maximal independent set). The candidate density is inverted from a measured thinning curve, so `Density /ha` is what you get, up to about 0.55/spacing². Later tiers keep clear of earlier tiers' trunk radius.
- **Road clearance:** only road networks processed **before** the foliage node (pre-order walk) are kept clear, at width/2 + shoulder + `Road Clearance`.
- **Rocks:** the `Rocky` habitat (`_Fields.rocky`) is slopes above `Min Slope`, talus within `Cliff Reach` of cliffs (> 45 deg), scree above the treeline and a `Scatter %` floor, modulated by fBm outcrop clusters (`Cluster Scale`, `Clustering`). With `Boulder %` > 0 the tier places boulders first (`Boulder Spacing`, `Rocks Boulder Types`, `FoliageTier.group == 1`), then stones around them. Rock scales are biased small. Later tiers keep clear of boulders by half the boulder spacing.
- **Item Types:** export-only (`affects_output=False`). The type is `types[floor(variant * len(types))]` (boulder types for group 1), resolved at export. Rocks also have export-only `Sink %` (of the model height, from the dae bounds via the catalog; `foliage_sink` m per unit scale without one) and `Align to Slope` (full rotation matrix leaning toward the terrain normal).
- **Overlay and export:** `TerrainViewport.set_foliage_overlay` draws one marker per instance (capped at 200k; boulders larger). `export_foliage` writes columnar JSON (with `group`/`boulder_types` for rocks), an RGBA density PNG for the four vegetation tiers and a greyscale `_rocks_density.png`.

### Ground cover (`src/core/ground_cover.py`, `src/core/ground_cover_entity.py`)
In BeamNG, grass comes from `GroundCover` objects that spawn billboards on pixels painted with given terrain materials, so painting the material layer map is how grass gets placed.
- **Node:** `GroundCoverEntity` is a pass-through leaf, like Foliage. It has 8 fixed layer slots (properties prefixed `L1`..`L8`), painted bottom to top. Each layer's weight is the product of its filters:
  - height % band, slope band, moisture band, curvature (hollows / ridges / flat)
  - forest (from the `foliage.forest` of preceding Foliage nodes), distance from preceding roads' surfaces, noise coverage %
  - the parent mask
- **Underwater bed:** BeamNG grows grass on a material whether or not it is under water, so `layer_params()` returns a 9th layer (index `MAX_LAYERS`, the node's `Underwater` group) painted last over every pixel within `Underwater Margin` of preceding Water nodes' wet area, with its own material (`Mud`) and no grass by default (`Underwater Grass` can add reeds). Consumers index layers by position, so they handle it without special cases. `underwater_conflicts()` lists grass layers sharing the bed's material, and the grass export warns about them.
- **Painting:** a pixel takes a layer where that layer's weight beats a per-pixel dither value, so soft edges become speckled blends. The result is `index_map` (uint8, `UNPAINTED`=255).
- **Caching:** Foliage nodes don't change the heightmap version, so the paint key includes `_upstream_signature()` (the preceding foliage nodes' placement keys). `Material` and `Preview Color` are `affects_output=False`.
- **Preview:** when the node is selected, `update_mask_view` passes an RGB preview to both viewports' `set_mask`. An `ndim == 3` mask is drawn as a colour texture instead of the red mask tint.
- **Export:** `export_ground_cover` writes an index PNG, a preview PNG and a JSON legend. BeamNG's `terrain_layer_map` paints ground cover materials first, then road surfaces on top, and warns about materials missing from the level's `art/terrains/*materials.json`.
- **Grass:** each layer has `Grass` (GroundCover presets, `resource="groundcover"`, level-qualified refs like `italy/small_grass_green_close`) and `Grass Density`. `beamng.groundcover_objects` copies each preset's GroundCover object from its level's mission file, moves every plant type onto the layer's material (`layer`), scales `maxElements` by the density, and records billboard materials in `options.grass_materials` so new levels define them.

### Water (`src/core/water.py`, `src/core/water_entity.py`)
`WaterEntity` is a normal (carving) node; place it before Road Networks. `generate_water` runs hydrology on a working grid (`Resolution`, at most 512 by default): sink fill plus D8 flow accumulation from `hydrology.py`.
- **Lakes:** depressions of the filled DEM, at spill height minus `Shore Drop`.
- **Sea:** everything below `Sea Level`.
- **Rivers:** cells with catchment at least `Min Catchment (km2)`, traced down the receiver tree and cut at sources and confluences. Width grows with sqrt(catchment), and the surface never rises downstream.
- **Swamps:** wet, flat, concave ground, broken up by noise.
- **Carving** happens at full resolution and only lowers the terrain: parabolic river beds with banks, optional lake deepening, shallow swamp pans.
- **Result:** `entity.water` (`WaterSet`) holds `rivers`, `bodies` (lakes and swamps, with WaterBlock rectangles from `tile_blocks`, which skips tiles where non-lake ground lies below the level), `sea_level`, and `level_map`/`wet_map` (at most 1024²). `merge_water` and `water_distance` combine several Water nodes for consumers.
- **Consumers:** Roads (routing cost, bridges), Foliage (`Water Clearance`, plus 1.5 cells because its mask is sampled bilinearly), Ground Cover (per-layer `Water` filter: Any/Underwater/Shore/Dry with `Shore Width`), and Roadside (no poles in water).
- **BeamNG conventions** (checked against a shipped mod): a WaterBlock's `position` is the box centre in x/y with z at the water surface, and the box extends `scale.z` downwards. River nodes are `[x, y, z_surface, width, depth, 0, 0, 1]`.

### Roadside (`src/core/roadside.py`, `src/core/roadside_entity.py`)
`RoadsideEntity` is a pass-through leaf (like Foliage) that dresses the roads of preceding Road Networks. It has fixed categories: Guardrails, Poles, Curve Signs, Speed Signs, Junction Lamps and Delineators. Properties are prefixed per category (e.g. `Guardrail Min Drop`); object strings, `Scale`, `Yaw Offset` and `Height Offset` are export-only.
- **Guardrails:** placed where the ground 2–6 m beyond the rail drops more than `Min Drop` (sampled on the carved heightmap), on the outside of tight curves with a drop, and along bridges. They are chained at `Segment Length` with yaw and pitch along the road, at road height (z override).
- **Signs:** go on the right of the travel direction, facing oncoming traffic. Curve signs warn once per series of bends (bends closer than 150 m are grouped).
- **Result:** `entity.roadside` (`RoadsideSet`) maps each category to columnar `RoadsideItems`: `xz`, `z` (NaN means on the terrain), `yaw`, `pitch`, `variant` (object slot), and `length` (guardrails).
- **Orientation:** row 0 of BeamNG's `rotationMatrix` is the model's local X axis in world space (checked against stock guardrail chains); `roadside.rotation_matrix(yaw, pitch)` builds it. Guardrail models have the beam on local -Y (posts behind), so rails are turned until -Y faces the road.
- **Rail length:** guardrail rows store their 3D chord length; at export `roadside_objects` stretches each TSStatic along X to span it (+1% overlap) and centres the model, using the dae bounds (`shape_extent_x`, needs `options.catalog`). Without it a model shorter than `Segment Length` leaves gaps.
- **Export:** an object string containing `/` (a `.dae` path) becomes a TSStatic; a plain name becomes a forest item, written alongside foliage. Without a foliage export, forest items are merged into the level's forest.

### Asset library (`src/assets/`, `src/ui/asset_*.py`)
The library indexes BeamNG content so fields can link to real assets, and so new levels can be built. Everything under `src/assets/` is Qt-free.
- **`install.py`:** finds the game folder (`%LOCALAPPDATA%/BeamNG/BeamNG.drive.ini` `installPath`, then Steam defaults) and the user folder (`.../BeamNG.drive/current`). Edit > Preferences can override both (QSettings `beamng/install_dir`, `beamng/user_dir`).
- **`vfs.py` (`AssetVFS`):** maps virtual paths (`levels/<id>/...`, `art/...`, `assets/...`, `core/...`; lower-case keys without a leading `/`) to zip members or folder files.
  - **Sources** (`discover_sources`, by priority): the project (`<project>/assets`, mounted as `terrano_project/`), user levels, mods (`mods/*.zip`, `mods/repo/*.zip`, `mods/unpacked/*`), then game common content (`content/*.zip`, `content/assets/**/*.zip`, `gameengine.zip`) and one source per official level zip.
  - **Lookup:** follows `.link` files (`{"path": ...}`) and tries other texture extensions (`.png` <-> `.dds`, or none).
  - Only `levels/ art/ assets/ core/` files with relevant extensions are indexed (no `vehicles/`).
- **`catalog.py` (`AssetCatalog`):** `Asset` records with the kinds `shape`, `material`, `terrain_material`, `forest_item`, `groundcover` and `texture_set`.
  - **Parsed from:** `*.materials.json` / `materials.cs`, `managedItemData.json/.cs`, the `.dae`/`.cdae` file list, and `GroundCover` objects in mission files (`items.level.json`; GroundCovers are scene objects, so their `ref` is `<level>/<name>` and `definition()` re-reads the n-th GroundCover of the file).
  - **Scan cache:** the scan is cached per zip (mtime+size) in a gzip JSON in the app data folder. Bump `CACHE_VERSION` when parsing changes. On the real install (about 260 containers, 68k assets) a cold scan takes about 5 s and a cached one about 1.6 s.
  - **Full definitions** are not cached: `catalog.definition(asset)` re-reads them.
  - **Name collisions:** the same name is defined in many levels and mods. `find()` ranks the project, then the preferred level, then common content, then game levels in `PREFERRED_LEVELS` order (template first), then user levels, then mods.
  - **Built-ins:** `DefaultRoadMaterialTop/Other` are engine built-ins (`BUILTIN_MATERIALS`).
  - **Preview textures:** `material_texture()` returns the first existing preview texture across duplicates. Terrain materials are shown with `textures.terrain_preview` (detail map tinted with the base map's average colour; detail maps alone are grey). Bump `THUMB_VERSION` in `asset_service.py` when thumbnails change (disk cache key).
- **`collada.py`:** `material_names` lists the materials of every LOD and billboard node (trees use `m_..._distant` far away), for dependency resolution. The rest is a minimal `.dae` reader that flattens geometry per material. In BeamNG `base00/start01` hierarchies it keeps only the highest-detail LOD (node names end in a detail size) and skips `Colmesh`/`collision`/`nulldetail`/`bb__` nodes. Shapes resolve their materials by Collada material name, matched to Material `name`/`mapTo`.
- **`textures.py`:** loads textures through Pillow, which reads the game's DDS formats (BC1-5/7).
- **`project_assets.py`:** imports models (dae + textures + a generated `main.materials.json`), terrain materials (a "based on" TerrainMaterial with the user's detail maps swapped in and a generated base colour), and forest items into `<project>/assets/`. All of them are written in BeamNG's own formats, so the catalog reads them like game content.
- **UI:**
  - `AssetService` (`ui/asset_service.py`) is owned by `EditorWindow` and reachable as `AssetService.instance()`. It runs the background scan (`_ScanThread`), validates fields with `check()`/`check_list()`, and renders thumbnails off the GUI thread. Shapes are drawn with a PIL software renderer (no GL) and cached as PNGs.
  - `AssetBrowser` (`ui/asset_browser.py`) is used by the bottom "Asset Browser" dock (`panels/asset_browser_panel.py`) and by `dialogs/resource_picker.py`. When no single source is selected it collapses duplicates to the best-ranked one. Its context menu assigns assets to the selected node's resource fields through `PropertyChangeCommand`.
  - `AssetPreview` (`ui/asset_preview.py`) is a VisPy turntable view with `TextureFilter` plus an alpha-test filter for foliage. It renders only when shown.

### Persistence
- `SceneSerializer` saves only property **values**; the class `__init__` defines the schema. On load, keys the class no longer defines are silently dropped. New properties therefore need sensible defaults.
- A project is a folder holding `<FolderName>.terrano` (the JSON tree), `.cache/`, and any entity data files written through the optional `save_data`/`load_data` hooks (for example, painted mask bitmaps for `MaskEntity` with `Type="Draw"`).
- `ResourceManager` scans the project folder. It treats JSON/`.preset` files that contain `type` and `properties` as presets and files them under `Generators/`, `Filters/`, or `Presets/`.

### Export
`src/core/exporter.py` handles `export_all`, which exports the root heightmap and each mask using per-entity hidden properties: `Export Resolution`, `Export Format` (TIFF 32-bit / PNG 16-bit / JPEG 8-bit / OBJ), `Export Filename`, and `Export Directory`. `TerrainData` (`src/core/terrain_data.py`) holds the most recently generated heightmap for rendering and export. `export_roads` writes a road network's centreline JSON and RGB surface mask, and `export_all` includes ROAD entities.

**BeamNG** (`src/exporters/beamng.py`, File → Export into Existing BeamNG Level) exports into an *existing* level folder.
- **Terrain files:** it writes `terrano.ter`, `terrano.terrain.json`, `terrano.terrainheightmap.png`, and `main/MissionGroup/terrano/items.level.json` (a `TerrainBlock` plus `DecalRoad`s). It declares the `terrano` SimGroup by appending a single line to the level's `MissionGroup` items file, and never rewrites it.
- **`.ter` v9 layout** (verified against a shipped level): u8 version, u32 size, u16 heights (`z = position.z + v/65535*maxHeight`), u8 layer map, then the material names. Indexing is `y*size + x`. Coordinates map as `beam_x = x + S/2`, `beam_y = z + S/2`, `squareSize = S/(N-1)`.
- **Materials:** terrain and decal material names must exist in the target level.
- **Bridges:** each span becomes a MeshRoad (`[x,y,z,width,depth,0,0,1]` nodes, top flush with the road). Bridged roads' DecalRoads (and lines) are split so only the pieces over a span (+6 m) get `overObjects: true`: with it a decal projects onto every object below (guardrails, water, bridge sides) and smears down them.
- **Water:** writes River, WaterBlock (lakes and swamps) and WaterPlane (sea) objects, and warns when the level already has a WaterPlane.
- **Roadside:** TSStatics go in the `terrano` group; `/levels/...` shape paths missing next to the level produce a warning.
- **Validation:** with `options.catalog` set, shapes and forest items are checked against the catalog instead of the level folder. Project assets (`terrano_project/` paths) are copied into `art/terrano/` and rewritten by `beamng_level.install_project_assets` (project forest items are added to the level's `managedItemData.json` without changing existing entries).
- **Forest:** foliage is written as `forest/<itemType>.forest4.json`, one NDJSON line per instance with `ctxid`, `pos`, a row-major yaw `rotationMatrix`, `scale` and `type`. Heights come from the exported, quantised terrain minus `foliage_sink`.
  - The first export copies the level's `forest/` to `forest.terrano_backup/`, and every export rebuilds `forest/` from that backup: `replace` keeps only our instances, `merge` keeps the originals and appends ours. Re-exporting is therefore idempotent.
  - A `Forest` object is added to the `terrano` group if the level has none.
  - Item types not found in `art/forest/managedItemData.json` produce a warning.

**New levels** (`src/exporters/beamng_level.py`, File → Create BeamNG Level, `dialogs/new_level.py`). `create_level()` builds a level from scratch in four steps:
1. **Skeleton.** It writes a skeleton modelled on the game's `content/levels/template.zip`, with no template files copied:
   - `info.json` with `defaultSpawnPointName`, previews and size
   - `main/items.level.json` → MissionGroup → `level_objects/{terrain,vegetation,Water,sky_and_sun}` (LevelInfo, ScatterSky, TimeOfDay, CloudLayer, Forest)
   - `PlayerDropPoints` with the spawn sphere `spawn_default`, placed on the longest A road and facing along it
   - `CameraBookmarks`
2. **Content.** It runs `export_level` on that skeleton.
3. **Definitions.** `_Resolver` looks at what was actually exported (the `.ter` material list, DecalRoad and MeshRoad materials, TSStatic shapes and forest types) and writes the definitions the level needs:
   - **Lookups** go through `_Resolver._find`, which ignores definitions from an installed copy of the level being created (an earlier export as a mod or user level): they are stale, and using them made the new level depend on its old self (and skip defining things it "already had").
   - **Own names** (`_namespace`): BeamNG loads the materials of every installed mod level at startup into one global namespace and keeps the first definition of a name or persistentId, so a level reusing `Grass` or `AsphaltRoad_variation_two_way` silently got another level's (possibly broken) version: grey terrain, no road decal. Terrain materials and the materials of DecalRoads, MeshRoads and GroundCovers (always copied, common content included: mods ship broken `m_line_white` etc.) are renamed `<level>_<name>` (the `.ter`, `.terrain.json` and mission objects are rewritten), and every copied definition gets a fresh persistentId. Shape materials keep their names (models bind them by name).
   - TerrainMaterials, plus a `TerrainMaterialTextureSet`, into `art/terrains/main.materials.json`. Base maps (`*BaseTex`) are each level's own whole-terrain maps in mixed sizes, and BeamNG rejects a texture set whose maps differ in size (the terrain then renders untextured), so `_terrain_textures` generates flat base maps for every material at `BASE_TEX_PX` with `*BaseTexSize` = terrain size (m). The colour comes from the base map (detail maps are neutral grey): the material's own base map average, or, for whole-level maps shared by 3+ materials, the Ground Cover layer's preview colour at that map's brightness. Detail/macro sizes are measured and mismatches warned.
   - Materials defined in *other* levels or mods, including the materials of shapes they use, into `art/terrano_deps/`
   - forest item datablocks into `art/forest/managedItemData.json`: every item not defined by the level itself, common ones included (the game only loads the level's own forest data)

   Common content (`art/`, `assets/`) is always loaded, so it is never redefined. Texture paths are made absolute, game and mod files are referenced and never copied, and the project's assets are copied.
4. **Report and zip.** Mod dependencies go into the message and into `info.json` (`terrano_dependencies`). It can also write a mod zip (`levels/<id>/...`). The game's own common forest data points at `east_coast_usa` shapes, which is why those materials get imported.

Testing in game: BeamNG's log is `%LOCALAPPDATA%/BeamNG/BeamNG.drive/current/beamng.log` (`TerrainCellMaterial` errors for texture sizes, `ForestData` for missing items, `materialHotReload` lines show which mod levels' materials were loaded globally at startup).

Node defaults use official content (template, italy, west_coast_usa and east_coast_usa terrain materials; common-art trees, guardrail, pole and bend signs; the `eca_lamppost` forest item), so the examples build levels that need no mods.

## Notes
- `tests/test_assets.py` and `tests/test_new_level.py` build a synthetic game install, mods and project with `tests/asset_fixtures.py` (zips, `.link` files, generated BeamNG-style dae files). They cover VFS priority and links, catalog parsing and ranking, GroundCover presets, cache reuse, Collada LODs and transforms, project imports, `create_level` (skeleton, generated base maps, definitions, grass, dependencies, path rewriting, zip) and project assets in existing levels.
- `examples/` holds example projects (one folder each, with a `.terrano` file and a `preview.png`) plus a README. All of it is generated by `examples/build_examples.py` through the real entity API; the script raises an error on unknown property names. Re-run it after renaming properties or changing node defaults, and edit the scenes there rather than the `.terrano` files.
- Hydrology (`src/core/hydrology.py`, used by the River filter) runs on the CPU. Flow accumulation is vectorised. Sink filling (Priority-Flood+ε) is a Python heap loop and remains the slow part at high resolutions.
- `tests/test_pipeline_cache.py` covers cache hits and misses, cancellation, mask caching, and hydrology. Run it on both backends (with and without `TERRANO_NO_CUDA=1`) after touching `scene.py`, generators, or filters.
- `tests/test_road_decals.py` covers per-road widths (spread, stability, carving) and the decal layers (order, wear overlay trimmed at junctions, edge materials by verge and gaps, junction dirt paths, no edges on bridges, texture length, verge sampler).
- `tests/test_roads.py` covers routing (switchbacks within max grade on a 30% slope, straightness, junctions, masks), carving cross-sections, layout reuse, manual data with undo and serialization, and the BeamNG `.ter` and level export. One test reads a sample BeamNG level from a local path and is skipped when that path is missing.
- `tests/test_foliage.py` covers spacing and density calibration, slope, height and treeline limits, coverage and habitats, trunk clearance between tiers, masks and road clearance, rocks (Rocky habitat, boulders and stones, seed order, clutter clearance, export types, tilt and sink, density PNGs), pass-through caching, serialization, and the BeamNG forest export (schema, heights against the `.ter`, backup, and replace/merge idempotence).
- `tests/test_water.py` covers rivers (valley floor, monotone surface, bed below surface), lakes and block tiling without spills, sea and swamps, caching, foliage avoiding water, the ground cover underwater bed, and the BeamNG River/WaterBlock/WaterPlane export. `tests/test_roadside.py` covers guardrails (drops, bridges, chaining, yaw/pitch), poles, curve signs, pass-through caching, and the TSStatic/forest export. `tests/test_roads.py` also covers bridges (gorge, river), the water routing cost and markings.
- `tests/test_ground_cover.py` covers the filters (slope, height, coverage, mask, moisture, road distance), layer order, use of preceding foliage and roads, caching (recolouring doesn't repaint; foliage edits do), serialization, and the generic and BeamNG layer-map exports.
- `.cache/` (written by older versions; no longer used) and `__pycache__` are gitignored. `output/` is the default export directory.
