---
title: Recipes and checking
description: Checking a layer with Solo, using several Ground Cover nodes under masks, and layer stacks for common landscapes.
sidebar:
  order: 4
---

## Checking a layer with Solo

With many layers it is hard to tell which one paints where. Select a layer and press **Solo** (next to the
layer buttons) to show only that layer in the 3D and 2D views. Solo is a view only: it changes nothing in
the node or the level.

- **Painted** shows where the layer ends up: its pixels in its preview colour, the other layers dark grey,
  unpainted ground black.
- **Weight** shows the layer's own rules alone, in grey (white = fully matching), before the layers above
  it paint over it.

![All layers, then Rocky Dirt soloed: where it is painted, and where its rules match](../../../assets/ui/ground-cover/solo.png)

If a layer paints less than you expect, compare the two: white in **Weight** but grey in **Painted** means
a layer above covers it, so move it up or narrow the layer above. Black in **Weight** means its own rules
exclude the place; widen the range of the rule that cuts it off.

Press **Solo** again to go back to all layers.

## Several Ground Cover nodes

A Ground Cover node under a [Mask](/terrain/masks/) paints only inside the mask. Later nodes paint over
earlier ones, but only where they paint, so you can build the ground region by region:

```
Terrain
├─ ... terrain, Water, Roads, Foliage ...
├─ Ground Cover: Lowlands            ← everywhere: grass, meadow, forest floor, mud
├─ Mask: Highlands (Height above 120 m, Blur 40)
│  └─ Ground Cover: Alpine           ← over it in the mountains: alpine grass, scree, rock, snow
└─ Mask: Town (Feature: Settlement Area)
   └─ Ground Cover: Lawns            ← mown grass and gravel inside the towns
```

Inside a mask's soft edge the node paints a speckled share of the pixels, so the regions blend into each
other. Each node has its own layers, presets and grass. Feature masks other than terrain shape work too:
*Farmland* for crops, *Road Surface* for gravel tracks, *Water* for wetland.

## Recipes

These stacks are listed bottom to top, as in the layer list. Start from the default layers and change what
is listed.

### Temperate hills

The default layers: Grass, Meadow (40 % patches), Dry Grass (dry ground), Forest Floor (under forest), Road
Verges, Mud (wet flat hollows), Rocky Dirt (from 30°), Rock (from 45°). Add an Erosion filter before the
node and set Rocky Dirt's **Erosion Map** to *Wear* for worn slopes.

### Alpine

| Layer | Material | Rules |
|---|---|---|
| Alpine grass | Grass | base |
| Dry grass | Grass3 | **Aspect** Sun-facing Slopes |
| Forest floor | forest_floor | **Forest** Under Forest |
| Scree | RockyDirt | **Erosion Map** Debris 0.2 - 1 (and **Slope** 0 - 40) |
| Rock | rock | **Slope** 40 - 90 |
| Snow | snow | **Height %** 80 - 100, **Aspect** Shaded Slopes, **Blend** 0.8 |

The **Alpine Lakes** [example](/examples/) paints scree on its Erosion's debris and dry grass on the sunny
side.

### Desert and badlands

| Layer | Material | Rules |
|---|---|---|
| Dust | dirt_loose_dusty | base, sparse dry grass |
| Sand | sand | **Erosion Map** Deposition 0.15 - 1 |
| Gravel | gravel | **Erosion Map** Flow 0.3 - 1 |
| Rocky dirt | RockyDirt | **Erosion Map** Debris |
| Ledges | rock | **Erosion Map** Strata Hardness 0.6 - 1, **Slope** 25 - 90 |

The **Desert Mesas** and **Badlands Strata** examples use layers like these (scree on the debris, gravel on
the deposition, rock on the hard strata).

### Coast and lakes

Put a **Water** node before the Ground Cover. Add a *Beach* layer (`BeachSand`, **Water** Shore) above the
grass layers and set the node's **Shore Width** to the beach width; keep the **Underwater Bed** on (Mud, or
sand for a sandy lake floor). For a marsh, give the bed **Underwater Grass** reeds and add a *Wetland*
layer with **Moisture** 0.8 - 1.

### Tracks and trails

A *Road Verges* layer (`dirt_grass`, **Road Distance** 0 - 4 m) keeps grass off the edges of the roads.

The road surfaces themselves are painted at export with each road class's **Terrain Material** (in the
Road Network node), over every Ground Cover layer. For dirt tracks drawn by the terrain alone, set the
class's **Terrain Material** to a dirt material and leave its **Decal Material** empty. The **Sri Lankan Dry
Zone** example's jeep tracks show its red laterite this way.

## Tips

- Name your layers after what they are (*Scree*, *Beach*), not after their material: the material can
  change.
- Give each layer a clearly different **Preview Color** while you work, then check the result in the
  **Real** view.
- Keep the number of materials in a level reasonable: every terrain material is loaded for the whole map.
- Ground Cover is fast to repaint and never regenerates the terrain, so tune it after the terrain, water
  and roads are settled.
