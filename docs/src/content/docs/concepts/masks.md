---
title: Masks
description: Limit nodes to part of the map with painted, shaped, image and feature masks, and keep areas clear with Keep Out.
---

A **Mask** node limits its children to part of the map. Everything under a mask applies only where the
mask is white, fading where it is grey. Masks inside masks multiply, so you can narrow an area step by step.

```
Terrain
├─ Generator: Hills
└─ Mask: Northern Mountains
   ├─ Generator: Ridges     ← only in the north
   └─ Filter: Erosion       ← only in the north
```

Select a mask to see it in red over the terrain in both views.

## Kinds of mask

| Type | Use it for |
|---|---|
| **Draw** | Painting by hand in the viewport with a brush. The painting is saved with the project. |
| **Image** | A greyscale image you made elsewhere. |
| **Primitive** | Circles and squares with a soft **Falloff**. A soft circle holding a Constant generator raises a dome or digs a basin. |
| **Feature** | Something already in the map: height, slope or curvature, erosion flow / wear / deposition / debris, rock strata, water, road surfaces (all or one class), mud sections, settlement areas, farmland and lot pads. |

Feature masks read the nodes processed **before** the mask. For example:

- *Erosion Flow* under an Erosion filter, holding a Ground Cover layer: gravel in the channels.
- *Road Surface* for C roads, holding a Foliage node with **Avoid Roads** off: rocks on the trails.
- *Farmland*, holding a Ground Cover node: crops on the farm fields.
- *Water*, inverted, holding a detail Generator: noise everywhere except in the rivers.

Every mask can be **inverted**. Feature masks take a **Min / Max Val** range of the feature to keep.

## Keep Out

Turn on **Keep Out** to mark the mask's area as hand-made: foliage, roadside objects, terrain decals and
road destinations placed **after** the mask stay out of it, and roads pay a high cost to cross it. The
mask's own children still work inside it. Use it to protect an area you'll build by hand in the BeamNG
editor, such as a race start, a quarry or a car park.

Building and prop pads count as Keep Out automatically.
