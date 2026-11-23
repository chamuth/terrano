---
title: Highways and junctions
description: A+ divided highways with barriers, diamond interchanges, lane-drop transitions, flared T-junctions, crossroads and roundabouts.
sidebar:
  order: 6
---

Besides the three classes of ordinary road, the Road Network can build **A+ highways** (dual
carriageways) and a few kinds of designed junction. They follow the profiles and junctions of BeamNG's
own Road Architect tool, so they export as the same kinds of objects: decal roads for the surfaces and
lines, one invisible AI road per carriageway, MeshRoad decks for bridges and chained barrier models.

## A+ highways

Turn on **A+ Enabled** in the **A+ Roads (Highway)** group. Each highway is a **dual carriageway**: two
one-way carriageways either side of a median, laid out like Road Architect's `Hwy_2W_2L` profile:

| From the left edge | Hard shoulder | Lanes | Inner shoulder | Median | Inner shoulder | Lanes | Hard shoulder |
|---|---|---|---|---|---|---|---|
| Default width | 3 m | 2 × 3.5 m | 0.75 m | 3.5 m | 0.75 m | 2 × 3.5 m | 3 m |

That's 25 m of pavement. **Lanes per Direction**, **Lane Width**, **Hard Shoulder**, **Inner Shoulder**
and **Median Width** change it. A median 6 m or wider is left as verge (grass). Narrower ones are paved:
**Median Material** (by default the carriageways' own asphalt) lays a decal down the median, so the
terrain doesn't show through between the carriageways.

- **A+ Through Roads** run from one map edge to another, very straight (**Min Curve Radius**, 400 m)
  and gentle (5 %). They have their own random stream, so switching highways on doesn't move the other
  roads' destinations.
- **A+ Spurs** come in from a map edge towards the most central A destination (at least 600 m from
  other highways, never crossing them) and carry on as an A road for their last few hundred metres.

The layout, profile and carving treat a highway as one wide road along the middle of its median.
On export (and in the Real view) it becomes its two carriageways. Each has its own surface decal, edge
lines along both shoulders, dashed lines between its lanes and a **one-way** AI road along its lanes.
Where a highway crosses another, the later one bridges the earlier.

![On a carriageway between the crash barrier and the median barrier, and the two carriageways from above](../../../assets/ui/roads/highway.png)

## Barriers

Two **Roadside** categories dress highways:

- **Highway Barriers** run continuously along both outer edges (`italy_guardrails_basic.dae`, Road
  Architect's crash barrier) and along the outer side of every ramp. They open only where a ramp
  leaves or joins the carriageway.
- **Median Barrier** runs down the middle of the median (`jerseybarrier_3m.dae`, laid along its Y axis:
  **Yaw Offset** 90). It stops where the median narrows below **Min Median**, at the end of a highway.

Segments are stretched to their exact length when the asset library knows the model, so they meet
without gaps on curves.

## Interchanges

Once a highway exists, the other classes can no longer cross or join it at grade: they meet it only at
**diamond interchanges**. One is placed every **Interchange Spacing** (3 km) along each highway, where it
is straight, gentle, dry and near the A destinations and settlements it serves. Each has:

- **A crossing road** (an A road) straight across the highway on a bridge, clearing it by
  **Interchange Clearance** plus the deck. Its ends are open, and the A network carries on from them.
- **Four one-way ramps**, two on each side:
  - An **off-ramp** leaves the outer edge of the carriageway approaching the junction. A 70 m taper
    widens it from nothing, then a deceleration lane runs alongside. It parts from the highway at a
    gore (chevrons, **Gore Material**), then an S-curve takes it into a T on the crossing road 60 m
    beyond the highway's edge.
  - An **on-ramp** is the mirror image after the crossing, with a 200 m acceleration lane and an 80 m
    taper back into the carriageway.

The ramps' AI roads share a node with the carriageway's AI road where they leave and join it, and with
the crossing road at their terminals. The highway's edge line stops beside each ramp's lane, which has a
dashed line there instead.

![A diamond interchange from above, and the gores where the ramps part from and rejoin the carriageways](../../../assets/ui/roads/interchange.png)

## Lane-drop transitions

Where a road reaches the dead end of the class above it (A+ to A, A to B, B to C), it **carries on from
that end** instead of stopping at a T just short of it. The wider road narrows over its class's **Taper
Length**: 250 m for A+, 60 m for A, 40 m for B.

- **A+ to A:** the median closes first, then the carriageways narrow and their inner lanes merge. The two
  one-way AI roads meet the A road's end node.
- **A to B:** the lanes and shoulders narrow. Lines and AI roads run straight on.

The **Narrowing Signs** Roadside category puts a road-narrows warning one **Advance** before each taper.

![An A+ spur ending in a lane-drop taper into an A road, from above and at eye height](../../../assets/ui/roads/lane-drop.png)

## T-junctions, crossroads and roundabouts

**T-junctions** get rounded corners: the joining road widens over its class's **Corner Radius** (A
12 m, B 9 m, C 5 m) into fillets that meet the main road's edge. Carving, paint and the surface decal all
follow it. A marked, paved road gets a **give-way line** across its approach lane at the mouth (**Give-way
Line Material**, `m_line_white` like Road Architect's stop lines). The **Junction Signs** Roadside category
warns of side roads on A roads, `italy_traf_sign_junction_left/right`. It also has a give-way slot for the
side road's mouth.

**Crossroads:** a road that would join just across from another (within **Crossroads Snap**, 25 m)
meets it at the same point, so the two side roads cross the main road as one four-way junction.

**Roundabouts:** **Roundabouts %** of the A/A and A/B junctions on level ground, at least 150 m from
other junctions, become roundabouts.

- **The ring:** a one-way, counter-clockwise loop of **Roundabout Radius** and **Roundabout Width**, on a
  level plateau around a slightly raised, unpaved island.
- **The arms:** the main road is cut where it reaches the ring, and every arm enters with a small flare
  and a give-way line.
- **AI:** the ring's AI road is a closed loop that shares a node with every arm.
- **Signs:** each approach gets a roundabout sign (Junction Signs).

![A flared T-junction with a give-way line, and a roundabout](../../../assets/ui/roads/junctions.png)
