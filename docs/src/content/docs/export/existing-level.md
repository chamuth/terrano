---
title: Export into an existing level
description: Write Terrano's terrain, roads, water, forests and objects into a BeamNG level you already have.
---

**File → Export into Existing BeamNG Level** writes your project into a level folder that already exists,
for example one you started in the BeamNG World Editor or a copy of a stock level. Use it when you want
Terrano's terrain and roads but build the rest of the level by hand.

## What it changes

Everything Terrano writes goes into its own `terrano` group, so your own objects are left alone:

- `terrano.ter` and its terrain files, with a `TerrainBlock`.
- Roads (DecalRoads), bridges (MeshRoads), AI roads and road decals.
- Rivers, lakes and sea.
- Roadside objects and buildings.
- Forest instances in `forest/`.

The level's main mission file gets a single line that adds the `terrano` group; nothing else in it is
rewritten.

## Re-exporting is safe

The first export backs up the level's `forest/` folder and `main.decals.json`. Every later export starts
from those backups, so exporting again replaces Terrano's previous output instead of piling it up. For the
forest you can choose to **replace** the level's trees with Terrano's or **merge** them.

## Materials must exist

Unlike [Create a new level](/export/new-level/), this export doesn't define materials for you. The terrain
materials and road decal materials you use must exist in the target level. The exporter warns about any
that are missing, and about forest items, shapes and DecalData it can't find.

If the level already has a sea (`WaterPlane`), you'll get a warning when your project adds another.
