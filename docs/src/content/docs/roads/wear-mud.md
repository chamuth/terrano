---
title: Wear, puddles and mud
description: Road detail decals (tyre marks, cracks, patches, potholes, puddles) and rutted mud sections on trails.
sidebar:
  order: 8
---

Stock BeamNG levels have tyre marks in the bends, cracked and patched asphalt and puddles in the dips of
dirt roads, all placed by hand. The Road Network places the same kind of detail along its roads, and can
turn stretches of a road into rutted mud wallows.

## Road detail

The **Road Detail** group (*Export only*) adds decals along the roads on export:

| Detail | Where | Settings |
|---|---|---|
| **Tyre marks** | Paved roads, along each lane through bends tighter than **Tyre Mark Bend Radius**, drifting wide at the exit | **Tyre Mark Material**, **Tyre Marks %** (share of tight bends) |
| **Cracks** | Paved roads | **Crack Material**, **Cracks /km** |
| **Patches** | Paved roads | **Patch Decal**, **Patches /km**, **Patch Size** |
| **Potholes** | Paved roads | **Pothole Decal**, **Potholes /km**, **Pothole Size** |
| **Dirt spills** | Paved roads, where an unpaved road joins them | **Dirt Spill Decal**, **Dirt Spills** (per turning path), **Dirt Spill Size** |
| **Puddles** | Unpaved roads, in groups of 1-3 at the dips of the profile | **Puddle Decal**, **Puddles /km**, **Puddle Size** |

Each class's **Wear** scales its cracks, patches, potholes and puddles: 0 for a new road, 1 normal, up to 5
for a worn-out one. Nothing is placed on bridges. Untick **Road Detail** to place none.

![The same bend with Road Detail off, and on with B Wear 3 and Tyre Marks 100 %](../../../assets/ui/roads/road-detail.png)

At the defaults the detail is sparse, as in stock levels: a few cracks and patches per kilometre and tyre
marks in about a third of the tight bends.

## Mud sections

Each class can turn a share of its roads into **mud sections**: stretches where the road becomes a soft,
rutted wallow, with deep wheel ruts whose depth wanders from side to side so vehicles cross-axle, mud
decals and water standing in the ruts. They are made for trail and off-road maps.

![A mud section on a C trail, and its ruts, mud and water up close](../../../assets/ui/roads/mud.png)

| Setting | |
|---|---|
| **Mud %** | The share of each road's length that becomes mud (0 by default). Sections prefer the dips and flatter stretches, and keep away from junctions and bridges. |
| **Mud Length** | The typical length of one section, in metres. |
| **Rut Depth** | How deep the ruts are carved (the deepest holes reach twice this). |
| **Mud Puddles /km** | Small muddy puddles on the rest of the road. *Export only*. |

The ruts are carved into the terrain, so they change the heightmap. On export the sections are painted
with the **Mud Terrain Material** (BeamNG's `Mud` ground model: wheels sink and slip) and covered with the
**Mud Decal**, **Rut Decal** and **Mud Puddle** materials of the **Mud** group.

A Mask with **Feature Type** *Mud Sections* follows the mud: for example to keep rocks and noise added
after the Road Network out of it (inverted), or to paint reeds around it with a Ground Cover.
