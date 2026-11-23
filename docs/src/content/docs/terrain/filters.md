---
title: Filters
description: Smooth, Sharpen, Distort by Noise, Terrace, Clip and River, the filters that reshape the terrain they receive.
sidebar:
  order: 3
---

A **Filter** reshapes the terrain it receives. **Type** chooses the filter, and the Properties panel shows
only its settings. This page covers the quick shaping filters. The heavier ones have their own pages:

- [Erosion and Thermal](/terrain/erosion/): valleys, gullies and scree.
- [Strata, Slump and Flow Warp](/terrain/strata-slump-flow/): rock layers, landslides, feathered channels.

A filter works on everything above it in the stack, so its place matters: a Smooth after the detail
generators softens them, a Smooth before them only softens the broad shapes. Under a
[mask](/terrain/masks/) a filter applies only inside the mask, fading out at its soft edges.

## Smooth and Sharpen

**Smooth** blurs the terrain: it rounds off noise and rough detail. **Smooth Sigma** is the blur radius.

**Sharpen** does the opposite. It adds back the difference between the terrain and a blurred copy of it
(**Sharpen Sigma** wide), times **Sharpen Strength**, so crests get sharper and hollows deeper.

![Rough hills, smoothed, and sharpened](../../../assets/ui/terrain/smooth-sharpen.png)

:::note
Both sigmas are counted in heightmap points, not metres, so the same sigma smooths more at a lower
Resolution. Check your smoothing again after changing the Terrain's Resolution.
:::

## Distort by Noise

**Distort by Noise** moves the terrain sideways through a noise field, up to about **Distort Amplitude**
metres. Straight edges and regular shapes start to meander, and repeated patterns stop looking repeated.

| Setting | |
|---|---|
| **Distort Noise Type** | *Perlin* and *Simplex* push the terrain in random directions; *Curl* swirls it around without bunching it up. |
| **Distort Amplitude** | How far the terrain moves, in metres. |
| **Distort Element Size** | The size of the swirls, in metres. |
| **Distort Substeps** | The move is made in this many smaller steps, which follows the swirls better. |
| **Distort Seed** | A different noise field. |

![A grid of bumps, distorted by Perlin noise and by Curl noise](../../../assets/ui/terrain/distort.png)

Try it after Voronoi or Pattern generators, or after a Terrace filter to make the steps wander.

## Terrace

**Terrace** cuts the terrain into flat steps: **Terrace Step Count** steps from the lowest to the highest
point of the map. **Terrace Smoothness** blends the steps back towards the original slope (0 = flat steps
with sheer risers, 1 = no terraces).

![Hills, with 6 sharp terraces, and with 12 soft terraces](../../../assets/ui/terrain/terrace.png)

The steps are spread over the whole height range, so adding a deep valley or a high peak elsewhere moves
all of them. For mesas and canyon country, terrace a Plateau-style Perlin and follow it with a
[Thermal](/terrain/erosion/#thermal) filter to crumble the edges (the Desert Mesas example does this). For
rock layers that follow a dip and hold their own ledges, use [Strata](/terrain/strata-slump-flow/#strata)
instead.

## Clip

**Clip** limits the height. Tick **Use Max Clip** to cut everything above **Clip Max Height** flat, and
**Use Min Clip** to fill everything below **Clip Min Height** up to it (both in metres). With
**Clip Soft Strength** above 0, heights ease into the limit over up to 50 m instead of meeting it at a sharp
edge.

![Hills, cut flat at 40 m, and filled up to -10 m with a soft edge](../../../assets/ui/terrain/clip.png)

Use it for flat valley floors and lake beds, a flat sea floor, or to stop peaks from growing taller than
the map should be.

## River

**River** cuts channels where water would collect. It follows the drainage over the terrain and lowers
every point that drains more than **River Threshold** heightmap points, deeper where more water flows
(**River Strength**). **River Width** blurs the channels wider.

![Hills, and the same hills with River channels](../../../assets/ui/terrain/river.png)

The River filter only lowers the ground: it makes no water. For rivers and lakes in BeamNG, with banks, beds
and real water surfaces, use a [Water](/nodes/water/) node after your terrain stack. For valleys that look
carved by water over a long time, use [Erosion](/terrain/erosion/).
