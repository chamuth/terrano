---
title: Strata, Slump and Flow Warp
description: Rock layers with ledges and benches, sediment that slides off steep slopes, and feathered channels without an erosion simulation.
sidebar:
  order: 5
---

Three more Filter types model what happens to rock and sediment. They work in metres on their own working
grid, so they look the same at any Resolution, and each takes a few seconds.

## Strata

**Strata** cuts the terrain into tilted rock layers. Hard layers hold up as ledges: a near-flat bench at
their foot and a steep face up to the next layer. Soft layers keep their slope and wear back between them.
Badlands, canyon walls and mesas get their banded look this way.

![Hills, with strata dipping 6° and 25°, and with an Erosion after the Strata that reads its hardness](../../../assets/ui/terrain/strata.png)

| Setting | |
|---|---|
| **Strata Thickness** | The thickness of one layer in metres. **Thickness Variation** varies it from layer to layer (0.5 = ±50 %). |
| **Dip**, **Dip Azimuth** | The tilt of the layers in degrees, and the direction they dip towards (degrees clockwise from north). 0 = flat layers. |
| **Strata Warp**, **Strata Warp Scale** | Bends the layers up and down by up to Strata Warp metres, in waves Strata Warp Scale metres long, so they don't run perfectly straight. |
| **Hard Fraction** | The share of layers that are hard. More hard layers give more ledges. |
| **Strata Contrast** | How sharp the hard layers' steps are, from gentle slopes (0) to flat benches and sheer faces (1). |
| **Strata Min Slope** | Ground flatter than this (degrees) is left alone, so plains and valley floors stay as they are. |
| **Strata Strength** | Blends the result in. |
| **Strata Seed** | Which layers are hard, and the thickness variation. |

The Strata filter also records a **hardness map** of its layers. Read it in three places:

- An [Erosion](/terrain/erosion/#hard-rock-and-rain) after it, with **Hardness Source** *Preceding Strata*:
  the hard bands erode less and stand as cliffs above softer slopes.
- A [Feature mask](/terrain/masks/#feature-masks) of type *Strata Hardness*.
- A Ground Cover layer's **Erosion Map**, to paint rock on the hard bands.

:::tip
For badlands, follow the Strata with an Erosion reading its hardness, then a Slump and a Flow Warp. The
**Badlands Strata** [example](/examples/) is built this way.
:::

## Slump

**Slump** moves sediment off steep slopes. Ground steeper than the **Repose Angle** sheds material, which
flows downhill and settles where the ground flattens out. Valleys and the gaps between gullies fill up,
basins get flat floors and fans form at the foot of slopes, while the slopes above are trimmed back. The
volume of ground stays the same, except what flows off the edge of the map.

![Strata, then a Slump in Smooth and in Granular mode](../../../assets/ui/terrain/slump.png)

| Setting | |
|---|---|
| **Repose Angle** | The steepest slope sediment rests on, in degrees. Steeper ground sheds material. |
| **Entrainment** | How much of the material above the repose slope moves each step. |
| **Slump Iterations** | Steps of sliding: more steps move sediment further. |
| **Slump Slope Min**, **Slump Slope Max** | Only ground with a slope in this band (degrees) sheds material: limit it to the cliffs, or leave out the cliffs and slump only the hillsides. |
| **Slump Mode** | *Smooth* sediment, or *Granular*: the deposit is broken into steps about **Quantization** metres high, for a piled scree look. |
| **Slump Strength**, **Slump Resolution**, **Slump Seed** | The blend, the working grid, and the Granular steps' noise. |

Like an Erosion, a Slump records where it took material away and where it dropped it (the *Wear*,
*Deposition* and *Debris* maps), for masks and Ground Cover layers after it.

Slump differs from the [Thermal](/terrain/erosion/#thermal) filter: Thermal relaxes each slope where it is,
while Slump carries the material away downhill and drops it where the ground flattens.

## Flow Warp

**Flow Warp** gives terrain the branching, feathered look of erosion in a fraction of the time of an
[Erosion](/terrain/erosion/). Rain is routed downhill over the terrain, and every point gets a flow
direction: the way the water through it runs. The detail of the terrain is then dragged along that flow, so
spurs and ridges are pulled downstream into feathered channels. Ground moves sideways only, so the volume
stays about the same.

![Eroded mountains, with Flow Warp 25 m, and with Flow Warp 80 m and Feature Size 60 m](../../../assets/ui/terrain/flow-warp.png)

| Setting | |
|---|---|
| **Warp Distance** | How far the strongest flow drags the terrain, in metres. |
| **Feature Size** | How much the flow is smoothed, in metres: small values give fine feathering, large values broad swirls. |
| **Flow Rain Amount**, **Rain Density** | How much rain falls on each wet point, and the share of points that get rain. |
| **Warp Iterations** | The drag is made in this many steps. More steps follow the flow more closely. |
| **Warp Strength**, **Warp Resolution**, **Warp Seed** | The blend, the working grid, and where the rain falls. |

Use it after an Erosion to sharpen its channels, or on its own on noise when an Erosion would be too slow.
It also records a **flow map**, which masks and Ground Cover layers can read like an Erosion's
(*Erosion Flow*).
