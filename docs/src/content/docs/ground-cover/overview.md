---
title: Texturing the ground
description: How the Ground Cover node paints BeamNG terrain materials in layers and grows grass on them.
sidebar:
  order: 1
---

In BeamNG every terrain square is painted with one **terrain material**: grass, forest floor, dirt, mud,
gravel, rock, sand, snow... The material gives the ground its texture, decides how cars drive on it (its
ground model: mud is slippery and soft, asphalt grips), and decides where grass grows, because the game's
grass objects only grow on the materials they are told to.

The **Ground Cover** node paints those materials by rules, so the texturing follows the terrain as you
change it: rock on the cliffs, scree below them, mud in the wet hollows, forest floor under the trees,
dirt along the roads. It also places BeamNG grass on each material, and can scatter decals such as fallen
leaves and gravel.

![Hills with one material everywhere, and with the eight default Ground Cover layers](../../../assets/ui/ground-cover/before-after.png)

![The default layers from a distance, and up close where the grass grows on its materials](../../../assets/ui/ground-cover/close-up.png)

## Adding Ground Cover

Add a **Ground Cover** node after the terrain is shaped, near the end of the tree. It doesn't change the
height, so editing it never regenerates the nodes after it. It reads the nodes **before** it:

| Before the Ground Cover | Lets its layers |
|---|---|
| Generators, Filters | Follow height, slope, curvature and sun aspect. |
| An [Erosion](/terrain/erosion/) (or Thermal, Slump, Flow Warp) | Paint the erosion maps: channels, worn slopes, sediment, scree. |
| A [Water](/nodes/water/) node | Paint shores and lake beds. |
| A [Road Network](/nodes/road-network/) | Paint verges along the roads. |
| A [Foliage](/nodes/foliage/) node | Paint forest floor under the trees. |

The usual order is terrain → Water → Roads → Foliage → Ground Cover (see
[The node tree](/concepts/node-tree/#recommended-order)).

Select the node to see its painting: the 3D view shows each layer's **Preview Color** on the shaded
terrain, and the 2D view shows it from above. Switch the 3D view to **Real** to see the real materials and
grass as BeamNG draws them.

![The editor with a Ground Cover node selected: its colours in the 3D and 2D views, and its layers on the right](../../../assets/ui/ground-cover/editor-window.png)

## Layers

A Ground Cover node holds a list of **layers**. Each layer is one material with a set of rules (height,
slope, moisture, and so on) that decide where it goes. The layers are painted from the bottom of the list
to the top, and a layer paints over the ones below it wherever its rules match. So the bottom layer is the
base that covers everything, and each layer above it takes its own part of the map.

![The layer list and the selected layer's settings](../../../assets/ui/ground-cover/inspector-layers.png)

| Button | |
|---|---|
| **+** | Adds a layer above the selected one. Each new layer starts from the next of the eight presets below. |
| **Duplicate**, **Delete** | Copies or removes the selected layer. |
| **↑ ↓** | Moves the selected layer up (painted later, over the layers below) or down. You can also drag layers. |
| Checkbox | Switches a layer off. |
| Double-click | Renames a layer. |
| **Solo** | Shows only the selected layer in the views. See [Checking a layer](/ground-cover/recipes/#checking-a-layer-with-solo). |

Only the selected layer's settings are shown below the list. The order matters:

![Rock above the Grass layer covers the steep slopes; moved below it, Grass paints over it](../../../assets/ui/ground-cover/layer-order.png)

### The default layers

A new node has one **Grass** layer. Each layer you add takes the next of these presets, which together make
a complete temperate ground cover with materials from the game's own levels:

| Layer | Material | Rule | Grass |
|---|---|---|---|
| Grass | Grass | everywhere (the base) | short green grass |
| Meadow | Grass2 | 40 % of the ground, in 150 m patches | long grass and flowers |
| Dry Grass | Grass3 | dry ground (Moisture up to 0.3), 45 % in 300 m patches | dry grass |
| Forest Floor | forest_floor | Under Forest | ferns and weeds, fallen-leaf decals |
| Road Verges | dirt_grass | within 4 m of the roads | weeds |
| Mud | Mud | very wet, flat hollows | none, dirty-ground decals |
| Rocky Dirt | RockyDirt | slopes from 30° | weeds, rock decals |
| Rock | rock | slopes from 45° | none |

## Settings of the whole node

![The node's General and Underwater settings](../../../assets/ui/ground-cover/inspector-node.png)

| Setting | |
|---|---|
| **Seed** | The random patterns of every layer: the patches of Coverage and the speckles at soft edges. |
| **Shore Width** | How far from the water the *Shore* rule reaches, in metres. |
| **Sun Azimuth** | The direction of the sun (degrees clockwise from north) for the *Aspect* rule. 200 is south-south-west. |
| **Underwater** group | A material painted over every layer under water. See [Underwater bed](/ground-cover/materials-grass/#underwater-bed). |

## A first ground cover

1. Shape your terrain, then add a **Ground Cover** node at the end of the tree.
2. Press **+** six or seven times: Meadow, Dry Grass, Forest Floor, Road Verges, Mud, Rocky Dirt and Rock
   appear above Grass.
3. Select the node and look at the colours in the 3D view. Select a layer and change its **Slope** or
   **Height %** range to move it.
4. Switch the 3D view to **Real** and fly close to the ground (`F`) to see the materials and the grass.
5. Pick your own materials and grass for each layer: see [Materials, grass and decals](/ground-cover/materials-grass/).

The next pages go through every rule with pictures. All settings are listed in the
[Ground Cover reference](/nodes/ground-cover/).
