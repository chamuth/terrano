---
title: Your first terrain
description: Build a small map with hills, a river, roads and a forest, then drive it in BeamNG.
---

This walk-through builds a 2 km map from scratch in about fifteen minutes. Each step adds one node; watch
the 3D view update after every change.

## 1. Start a project

1. **File → New Project** (`Ctrl+N`) and pick an empty folder. The folder name becomes the project name.
2. Select the **Terrain** node in the Component Browser. In the Properties panel set **Size** to `2000`
   (metres) and **Resolution** to `512`.

:::tip
Work at 512 or 1024 while you design: it is much faster, and the export can use a higher resolution.
:::

## 2. Shape the land

1. Right-click **Terrain** → **Add Node → Generator**. It starts as a Perlin Noise.
   Set **Scale** to `600` and **Amplitude** to `120`: broad hills.
2. Add a second Generator with **Scale** `120` and **Amplitude** `15`: detail on the hills.
3. Add a **Filter**, set **Type** to `Erosion`. After a few seconds valleys and gullies appear.

Nodes run from top to bottom, so the erosion works on both noise layers. Drag nodes to reorder them.
The [Terrain](/terrain/overview/) section shows every generator, filter and mask with pictures.

## 3. Add water

Add a **Water** node below the Erosion filter. Rivers appear where the drainage collects, and lakes in
closed depressions. Lower **Min Catchment** for more, smaller rivers. Press `3` to toggle the water
overlay.

## 4. Add roads

Add a **Road Network** below the Water node. It lays out A, B and C roads between random destinations,
bridging the rivers. Press `1` for the road overlay. Try changing the **Seed** for a different layout, or the
**Max Grade** of a class to see switchbacks appear on steep ground. The [Roads](/roads/overview/) section
explains every part of the network, and how to draw your own roads.

## 5. Grow vegetation

1. Add a **Ground Cover** node: it paints grass and other terrain materials and places BeamNG grass
   (see [Ground Cover](/ground-cover/overview/)).
2. Add a **Foliage** node: forests, shrubs and rocks. They keep off the roads and out of the rivers because
   those nodes come before it.

## 6. Look at it as BeamNG will

Switch the 3D Scene panel from **Editor** to **Real**. This renders the level with the game's own models,
materials and lighting. Press `F` to fly (WASD, right-drag to look).

## 7. Drive it

1. **File → Save** (`Ctrl+S`).
2. **File → Create BeamNG Level** (`Ctrl+Shift+B`). Give it a title, keep the defaults and click
   **Create Level**.
3. Start BeamNG.drive; your level is in the level selector.

See [Create a new level](/export/new-level/) for every option.
