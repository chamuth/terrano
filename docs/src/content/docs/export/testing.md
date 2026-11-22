---
title: Testing in game
description: Check your exported level in BeamNG.drive and fix the most common problems.
---

## Read the game's log

BeamNG writes everything it complains about to its log:

```
%LOCALAPPDATA%\BeamNG\BeamNG.drive\current\beamng.log
```

Search it for these:

| Log text | Meaning |
|---|---|
| `TerrainCellMaterial` | A terrain texture has the wrong size, so the terrain renders untextured. |
| `ForestData` | A forest item (tree or rock type) isn't defined. |
| `materialHotReload` | Which mod levels' materials the game loaded at startup. Another level's material with the same name can win. |

## Common problems

**The terrain is grey or untextured.** A terrain material is missing or its textures differ in size. Levels
made with *Create a new level* generate matching maps; when exporting into an existing level, check the
level defines every material listed in the export report.

**Roads are invisible.** The road's decal material isn't defined in the level, or it's an overlay texture
(like `AsphaltRoad_variation_*`) that is meant to sit on painted asphalt. Pick a full-coverage road
material such as `road_asphalt_2lane_west_coast_usa`.

**Trees are missing.** Look for `ForestData` errors: the item type isn't in the level's
`art/forest/managedItemData.json`. New levels define every item they use.

**Rivers float or are buried.** A node after the Water node changed the heights around the water. Move it
before the Water node, or under an inverted *Water* feature mask.

**The level appears twice.** You have both the unpacked level in `levels/` and its zip in `mods/`.

## Quick iteration

Keep the game running and re-create the level, then reload it from the main menu. Use **File → Create
BeamNG Level** with the same level id and confirm replacing the old one.
