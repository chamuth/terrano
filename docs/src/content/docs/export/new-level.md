---
title: Create a new level
description: Turn a Terrano project into a complete, drivable BeamNG.drive level, optionally packed as a mod zip.
---

**File → Create BeamNG Level** (`Ctrl+Shift+B`) builds a complete level from your project: terrain,
materials, roads, bridges, water, forests, grass, buildings and roadside objects, with a sky, sun, spawn
point and preview images. It is the easiest way to get your map into the game.

## The dialog

### Level

| Field | Meaning |
|---|---|
| **Title** | The name in BeamNG's level selector. |
| **Level id** | The folder name (`levels/<id>`). Filled in from the title; type your own to keep it fixed. |
| **Description**, **Authors** | Shown in the level selector. |
| **Sky** | Time of day and weather preset. |
| **Pictures, spawns** | What the [Level Media panel](#pictures-and-spawn-points) holds. **Edit...** opens it. |

### Output

- **Levels folder**: where the level is written. The default is your BeamNG user folder's `levels/`, so the
  game finds it straight away.
- **Also write a mod zip**: packs the level as `levels/<id>/…` in a zip you can share or put in `mods/`.

:::caution
Don't put the zip in `mods/` while the unpacked level is still in `levels/`: the game would find the
level twice.
:::

### Content

- **Base terrain material**: the material under everything that Ground Cover doesn't paint.
- **Terrain resolution**: `Auto` picks a power of two with roughly 2 m terrain squares (up to 4096).
- Switches for line markings, the AI road network, bridge decks, water, roadside objects, foliage and the
  **terrain colour map** (natural colour variation across the terrain, as in stock levels).

Your choices are saved in the project, so the next export uses them again.

## Pictures and spawn points

By default the level gets automatic preview pictures (an aerial view of the road at the spawn and one of
a bend elsewhere) and one spawn point on the main road. To choose them yourself, use the **Level Media**
panel (**Window → Level Media**, tabbed next to Export), or the **Capture** menu on the Real view's
toolbar.

- **Level pictures** are the images in BeamNG's level selector. The first one is the default picture.
  - **Capture** takes the current Real view. Turn on **Capture → Frame Guide** to darken everything
    outside the 4:3 area the picture contains.
  - **Import** takes an image file. It is cropped to 4:3 and resized to 800×600.
  - A captured picture stores its camera and is rendered again from that camera when the level is
    created, so it always shows the latest terrain. Turn off **Re-render** to keep the snapshot exactly
    as you took it.
- **Spawn points** are listed in the level selector, each with its own picture. The first one is the
  default spawn.
  - **Add spawn point here** places a spawn at the camera (in fly mode) or at the orbit centre, facing
    the way the camera looks. In fly mode with **Eye height** on, that view also becomes the spawn's
    picture.
  - Set the name, position (X east, Y north, in metres from the map's south-west corner) and heading in
    the panel.
  - The **Picture** menu captures, imports or resets the picture to **Automatic**, which renders a
    driver's view at the spawn.
  - Heights are taken from the terrain when the level is created. A spawn on a road, or on a bridge,
    sits on the road surface.

**Go to view** shows a picture's camera or a spawn's view in the Real view. Every change can be undone,
and the pictures are saved with the project in its `level_media/` folder.

## What gets written

- The terrain (`.ter`), its materials and generated base colour maps.
- Roads as DecalRoads with markings, edges, wear and detail decals; invisible AI roads for traffic and
  navigation; bridges as MeshRoads.
- Rivers, lakes, swamps and sea.
- Forests, grass (GroundCover), buildings as prefabs, roadside objects.
- Sky, sun, spawn points (yours, or one on the main road) and preview images (yours, or rendered with
  the Real view).

Game and mod assets are **referenced, not copied**. Materials the level needs from other levels are defined
inside it, so it works on its own. If the project uses content from mods, the export report lists them;
players need those mods too. The examples use only official content.

## After creating

Start BeamNG.drive and pick your level. If something looks wrong, see [Testing in game](/export/testing/).
To update the level, create it again with the same level id. Terrano asks before replacing the old
folder, and replaces it completely, so don't make hand edits inside it: build those in a level you
export into with [Export into an existing level](/export/existing-level/) instead.
