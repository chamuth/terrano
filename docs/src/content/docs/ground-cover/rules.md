---
title: Where a layer paints
description: The rules that place each Ground Cover layer - height, slope, moisture, curvature, aspect, erosion maps, forest, roads, water and coverage - with pictures.
sidebar:
  order: 2
---

Each layer has a set of rules. A layer paints where **all** of its rules agree, so every rule you set
narrows it further: *Rock* with **Slope** 45-90° paints the cliffs; add **Height %** 70-100 and it paints only
the high cliffs. A rule left at its full range (or *Any*) does nothing.

The rules are soft: near the edge of a range a layer fades out over a few degrees or metres (set by
**Blend**), and the fade is painted as a speckled mix of the two materials, the way stock BeamNG levels
blend their ground.

The pictures on this page show one layer at a time above the Grass base. Some were taken in the **Real**
view; those where the materials look alike from a distance were taken in the editor's 3D view, with the
layer's **Preview Color** set to orange.

## Terrain shape

### Slope

**Slope** (Min - Max, degrees) is the steepness of the ground, measured over a few metres. It is the most
useful rule: rock on cliffs, scree and rocky dirt on steep slopes, mud and sediment only on the flats.

![Rock with Slope Min 25°, 35° and 45°](../../../assets/ui/ground-cover/slope.png)

### Height

**Height %** (Min - Max) is the height as a percentage of the terrain's range: 0 % is the lowest point of
the map, 100 % the highest. Use it for snow on the peaks, alpine meadows, beaches near the bottom.

![Snow with Height Min 85 %, 70 % and 55 %](../../../assets/ui/ground-cover/height.png)

Because it is relative, the band moves with the terrain: raising one mountain moves every Height % band.

### Curvature

**Curvature** picks the shape of the ground around each point, over about 10 m:

- **Hollows (concave)**: valley floors, gullies, the foot of slopes. Mud, gravel, wet grass.
- **Ridges (convex)**: crests and spurs, where soil is thin. Rocky dirt, dry grass.
- **Flat**: neither: plains and even slopes.

![Gravel in hollows, on ridges and on flat ground (editor view, gravel in orange)](../../../assets/ui/ground-cover/curvature.png)

### Aspect

**Aspect** picks slopes that face towards the sun (**Sun-facing Slopes**) or away from it (**Shaded
Slopes**), using the node's **Sun Azimuth**. Flat ground is neither. In nature sun-facing slopes are drier:
put dry grass there, and moss, forest floor or snow on the shaded side.

![Dry grass on the sun-facing and on the shaded slopes (editor view, dry grass in orange)](../../../assets/ui/ground-cover/aspect.png)

## Water and erosion

### Moisture

**Moisture** (Min - Max, 0 dry to 1 wet) is how much water drains through each place: valley floors and
the ground along streams are wet, ridges and hilltops dry. With an Erosion filter before the node, its
channels count as wet too. Use high moisture for mud and lush grass, low moisture for dry grass and dust.

![Mud with Moisture Min 0.9, 0.75 and 0.6](../../../assets/ui/ground-cover/moisture.png)

### Erosion maps

**Erosion Map** paints a layer where one of the maps of the filters before the node is between **Erosion
Min** and **Erosion Max** (0 to 1). See [Erosion maps](/terrain/erosion/#erosion-maps):

| Erosion Map | Where | Paint |
|---|---|---|
| **Flow** | Water runs: high values in the channels and gullies, lower ones over most slopes. | Gravel, wet ground (from about 0.7). |
| **Wear** | Ground was worn away. | Rocky dirt, bare soil. |
| **Deposition** | Sediment settled: valley floors, fans. | Sand, silt, mud. |
| **Debris** | Scree below steep slopes. | Rocky dirt, gravel. |
| **Strata Hardness** | The hard layers of a [Strata](/terrain/strata-slump-flow/#strata) filter. | Rock on the ledges. |

![Gravel on the Flow map from 0.7, on Deposition from 0.15 and on Debris from 0.1 (editor view, gravel in orange)](../../../assets/ui/ground-cover/erosion-map.png)

Without an Erosion filter before the node, the maps are estimated from the terrain (channels from the
drainage, wear from the slope, deposition on wet flats, debris at the foot of steep slopes), so these
layers still paint something sensible.

### Water

With a [Water](/nodes/water/) node before the Ground Cover, **Water** picks:

- **Underwater**: the beds of rivers and lakes.
- **Shore**: the ground within the node's **Shore Width** of the water. Beaches, pebbles, reeds.
- **Dry**: everywhere else.

![Grass to the water's edge, and a beach on the shore with mud under the water](../../../assets/ui/ground-cover/shore.png)

Every Ground Cover node also paints an [underwater bed](/ground-cover/materials-grass/#underwater-bed) over
all its layers under water, so grass doesn't grow on the lake floor.

## Other nodes

### Forest

With a [Foliage](/nodes/foliage/) node before the Ground Cover, **Forest** follows its forest patches:
**Under Forest**, **Outside Forest**, or the **Forest Edge** between them.

![Forest Floor under the forest, and only at the forest edge (editor view, forest floor in orange)](../../../assets/ui/ground-cover/forest.png)

### Road distance

With a [Road Network](/nodes/road-network/) before the Ground Cover, **Road Distance** (Min - Max, metres
from the edge of the road surface) paints along the roads. **Road Distance Max** 0 means no limit, so
*Min 10, Max 0* keeps a layer at least 10 m from every road.

![Grass up to the road, and the Road Verges layer within 4 m of it](../../../assets/ui/ground-cover/road-verges.png)

The road surfaces themselves are painted at export with each road class's **Terrain Material**, over
every Ground Cover layer, so a verge layer only needs to cover the ground beside them.

## Patches and edges

### Coverage and Noise Scale

**Coverage %** paints the layer on only that share of the ground its other rules allow, in random patches
about **Noise Scale** metres across. Use it for variety: meadow patches in the grass, bare spots, patches
of a second rock material.

![A Meadow layer at 30 % and 60 % coverage in 100 m patches, and 60 % in 400 m patches (editor view, meadow in orange)](../../../assets/ui/ground-cover/coverage.png)

The patches are the same for every Coverage value (they only grow), and change with the layer and the
node's **Seed**.

### Blend

**Blend** (0 to 1) is how soft every rule's edge is. At 0 a layer stops at a sharp line; higher values
fade it out over more degrees, metres or moisture, and the fade is painted as a speckled mix.

![The edge between Rock and Grass with Blend 0, 0.5 and 1 (the 2D view, zoomed in)](../../../assets/ui/ground-cover/blend.png)

### Masks

A Ground Cover node under a [Mask](/terrain/masks/) paints only inside the mask; outside it the node leaves
the ground to the nodes before it. See [Several Ground Cover nodes](/ground-cover/recipes/#several-ground-cover-nodes).
