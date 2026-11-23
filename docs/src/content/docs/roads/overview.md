---
title: Roads in Terrano
description: How the Road Network node lays out, profiles and carves roads, and how they reach BeamNG.
sidebar:
  order: 1
---

The **Road Network** node builds a whole road network for the terrain. It finds where the roads should go,
routes them across the land within a maximum grade (with switchbacks on steep ground), gives each road a
smooth height profile, then carves the roads into the terrain with cuttings, embankments, ditches and
bridges. On export the roads become BeamNG decal roads with markings, verges, wear and AI navigation, and
the ground under them is painted with a road surface material.

![A main road, a back road and a trail in the Real view](../../../assets/ui/roads/classes.png)

## Road classes

Every road belongs to one of four classes, each with its own group of settings:

| Class | Default use | Width | Max grade | Surface |
|---|---|---|---|---|
| **A+** (Highway, off by default) | Dual carriageways crossing the map, met by the other roads at interchanges | 25 m | 5 % | Asphalt, two one-way carriageways and a median with barriers |
| **A** (Main) | Main roads across the map, entering and leaving it at the edges | 8 m | 6 % | Asphalt, double centre line |
| **B** (Back) | Roads to villages, farms and viewpoints, joining the A roads | 5.5 m | 10 % | Light asphalt, dashed centre line |
| **C** (Trails) | Dirt tracks to remote spots, joining A or B roads | 3 m | 18 % | Dirt, no lines |

The classes are routed in order: A+ highways first, then A, then B joining the A roads, then C joining
either. Each road ends in a T-junction on a road built before it (or carries on from the dead end of the
class above), so the network is always connected. Highways, interchanges, crossroads and roundabouts are
explained in [Highways and junctions](/roads/highways-junctions/).

## Adding a Road Network

Add a **Road Network** node after the terrain is shaped (and after any **Water** and **Settlement** nodes,
so the roads can bridge the rivers and reach the towns). It carves the terrain, so the nodes after it see
the roads: put **Foliage**, **Roadside** and **Ground Cover** after it. See
[The node tree](/concepts/node-tree/#recommended-order).

The editor's 3D view draws the roads as lines over the terrain (the **Road Overlay** toolbar button, or
`1`, turns them off and on): A roads in orange, B roads in white, C trails in brown, bridge spans in cyan,
and a square at each destination the roads were built to reach.

![The editor with a Road Network selected: its roads over the terrain, the carved roads in the 2D view and its settings](../../../assets/ui/roads/editor-window.png)

![The default network from above](../../../assets/ui/roads/network.png)

Switch the 3D view to **Real** to drive along the roads as BeamNG will draw them (press `F` to fly, and use
**Eye height** to drive at road level).

## Settings

![The General settings and the button that starts editing roads by hand](../../../assets/ui/roads/inspector.png)

The node's settings come in groups:

| Group | |
|---|---|
| **Edit Roads** (button) | Draw roads and place destinations by hand. See [Drawing roads by hand](/roads/hand-crafting/). |
| **General** | Seed, mode, routing resolution, Lock Layout and the cost of crossing water. See [Laying out the network](/roads/layout/). |
| **A / B / C Roads** | Per class: how many, width, grade, straightness and profile, then the export settings: materials, lines, lanes, speed limit and wear. |
| **Earthworks** | Cut and fill slopes, camber and how far the earthworks may reach. See [Profiles and earthworks](/roads/profiles-earthworks/). |
| **Bridges** | When a road becomes a bridge, and the bridge materials. See [Bridges and water](/roads/bridges/). |
| **Markings**, **Road Detail**, **Mud** | Line materials, wear decals and mud sections. See [Surfaces and markings](/roads/surfaces/) and [Wear, puddles and mud](/roads/wear-mud/). |

![The A Roads group](../../../assets/ui/roads/inspector-class.png)

Settings marked *Export only* in the [Road Network reference](/nodes/road-network/) (materials, lines,
lanes, wear) don't change the terrain, so editing them never regenerates anything.

## A first road network

1. Shape the terrain, then add a **Road Network** node after it.
2. Look at the network in the 3D view. Change the **Seed** for another layout, and the **Count** of each
   class for more or fewer roads.
3. Lower a class's **Max Grade %** for gentler roads with more switchbacks, or raise it for steep tracks.
4. Press **Edit Roads** to draw a road exactly where you want it; the generated roads join it.
5. Add a **Roadside** node after it for guardrails, poles and lamps, and a **Ground Cover** node for verges.
6. Switch to **Real** and fly along the roads.

The next pages go through each part with pictures. Every setting is listed in the
[Road Network reference](/nodes/road-network/).
