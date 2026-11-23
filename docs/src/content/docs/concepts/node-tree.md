---
title: The node tree
description: How nodes are processed, why their order matters, and the recommended order for a full level.
---

A Terrano project is a tree of nodes under the root **Terrain** node. The tree is the recipe: Terrano runs it
from top to bottom every time something changes.

## Nodes are layers

Each node receives the terrain from the node before it, changes it, and passes it on. Children run in
order after their parent, so a node's children form a **stack of layers**, not a merge:

```
Terrain
├─ Generator: Hills        ← adds broad hills
├─ Generator: Detail       ← adds small bumps on top
├─ Filter: Erosion         ← erodes both
└─ Water: Rivers           ← carves rivers into the eroded land
```

Disable a node (its checkbox) to skip it and see the terrain without it.

## Order matters

Later nodes see what earlier nodes made, and only that:

- Roads bridge rivers only if the **Water** node comes before the **Road Network**.
- **Foliage** keeps clear of roads, water and buildings processed before it.
- **Buildings** line the roads as they were carved, so they come after the Road Network.
- Ground Cover layers can follow the forests of a Foliage node before them, and Foliage tiers can be limited
  to materials painted by a Ground Cover node before them.

## Recommended order

For a full level, this order works (it is the one the Rural County example uses):

1. **Generators** and **Filters**: the land itself, erosion last.
2. **Water**: rivers, lakes, sea.
3. **Settlement** nodes: towns first, then villages, hamlets, farms.
4. **Road Network**.
5. **Buildings**, then **Props**.
6. **Foliage**.
7. **Ground Cover** (several, under masks if you like).
8. **Roadside**.

:::caution
Nodes after a **Water** node shouldn't change the heights near the water: the river surfaces were
computed by the Water node and would float or be buried. Put terrain-changing nodes before it, or under an
inverted *Water* feature mask. The exporter warns when this happens.
:::

## Carving nodes and pass-through nodes

Some nodes change the heightmap (*carving*: generators, filters, water, settlements, roads, buildings,
levelled props). Others only place things on it (*pass-through*: foliage, ground cover, roadside). Editing
a pass-through node never regenerates the nodes after it, so tweaking a forest is instant even at the
end of a long tree.

## Only what changed is recomputed

Every node remembers its last result. When you edit a node, Terrano recomputes that node and the nodes
after it; everything before it is reused. Put slow nodes (erosion) early and keep fiddling with the later
ones. Settings marked *Export only* in the [Node reference](/nodes/terrain/) never regenerate anything.
