---
title: Drawing roads by hand
description: Drawing your own roads and placing destinations in the 3D view, and mixing them with the generated network.
sidebar:
  order: 3
---

The generated network is a good start, but a level usually needs some roads exactly where you want them:
a main road along a valley, a pass over a ridge, a track to a viewpoint. A Road Network can hold any
number of **hand-drawn roads** and **hand-placed destinations**, and builds the rest of the network
around them.

- A **hand-drawn road** goes exactly through the points you click, as a smooth curve. It is not routed:
  you choose its line, and the node gives it a height profile and carves it like any other road.
- A **hand-placed destination** is a place you want a road to reach. The node routes a road of its class
  to it, like a generated destination.

The generated roads connect to both: routes start from your roads as if they were already part of the
network.

![Five control points drawn as an A road, and the road in the Real view](../../../assets/ui/roads/hand-drawn.png)

## Editing

Select the Road Network and press **Edit Roads** at the top of its settings. The 3D view switches to the
editor view (if it was showing Real) and shows your roads' control points as handles. The node tree is
locked until you press **Stop Editing Roads**.

![Edit Roads mode: the tools, the road class and the buttons](../../../assets/ui/roads/edit-controls.png)

| Control | |
|---|---|
| **Draw Road** | Click the terrain to add points to a new road. Each click adds the next point. |
| **Place Destination** | Click the terrain to place a destination. |
| **Select / Move** | Click a handle to select it. |
| **Road class** | The class (A, B or C) of the next road or destination you place. |
| **Finish Road** | Ends the road being drawn. Right-click, double-click, `Enter` or `Esc` do the same. |
| **Clear Hand-placed** | Removes every hand-drawn road and destination of the node. |

With any tool:

- **Drag a handle** to move a control point or a destination. The terrain regenerates when you let go.
- **`Delete`** removes the selected handle. A road left with fewer than two points is removed.
- **`Backspace`** removes the last point of the road being drawn.
- Dragging elsewhere still turns and moves the camera, so a click is only a click if the mouse doesn't move.

![Drawing: the hand-drawn road's points (orange), the selected point (magenta), the destinations (round handles) and the generated roads](../../../assets/ui/roads/edit-mode.png)

Every step is one undo step (`Ctrl+Z`), and the hand-made data is saved with the project. The line under
the **Edit Roads** button counts the node's hand-placed roads and destinations.

## Mixing hand-made and generated roads

**Mode** (in General) decides what else the node builds:

| Mode | Builds |
|---|---|
| **Procedural + Manual** | Your roads and destinations, plus the random destinations of each class's **Count**. |
| **Settlements + Manual** | Your roads and destinations, the roads of preceding Settlement nodes and the A through roads. |
| **Manual Only** | Only your roads, and routed roads to your destinations. |

![Manual Only: the drawn road and three destinations; Procedural + Manual: the generated network joins them](../../../assets/ui/roads/destinations.png)

A common way to work is to draw the few roads that matter (the main road through the map, a pass, a
causeway), place destinations where you want the network to reach, then let **Procedural + Manual** fill in
the back roads and trails.

## Tips

- A hand-drawn road follows your points even up a steep slope: the node limits its grade with cuttings and
  embankments, not by moving it. On steep ground, draw the switchbacks yourself (more points, along the
  contours), or place a destination and let the router find the way.
- Hand-drawn roads use the settings of their class: width, grade, profile, materials and lines.
- Keep the first and last points a little inside the map edge.
- A road drawn across a river or a deep valley gets a [bridge](/roads/bridges/) where it rides high
  enough above the ground.
- Use [Lock Layout](/roads/layout/#lock-layout) to keep the generated roads in place while you keep
  editing the terrain; your own roads never move with the terrain anyway.
