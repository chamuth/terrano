---
title: Performance
description: 'Keep Terrano responsive on big maps: GPU acceleration, working resolution, node order and locking.'
---

## Use the GPU

With an NVIDIA GPU, noise, filters, erosion and painting run on the graphics card. **Help → About
Terrano** shows which backend is in use. As a guide, erosion at 512² takes about 5 s on the GPU and
10 s on the CPU.

## Design at a low resolution

The root's **Resolution** is the editor's working resolution. 512 is plenty for designing a 2–4 km map;
the BeamNG export picks a finer resolution (`Auto`: 2 m terrain squares, up to 4096) and re-carves the
roads at it, so the driven surface stays sharp.

Most algorithms work in metres, not pixels, so the map looks the same when you raise the resolution at
the end.

## Order nodes for speed

Terrano only recomputes the node you edited and the nodes after it. Put the slow nodes (Erosion, Water,
Road Network) early and settle them first; later edits to foliage and ground cover then take a fraction of
a second.

Use **Lock Layout** on a Road Network and **Lock Placement** on Foliage, Roadside and Buildings once you're
happy with them, so terrain tweaks upstream don't redo them.

## The Real view

The Real view streams models and textures from the game in the background: the first build of a large
level takes a few seconds, and models appear over the next ten or so. It only rebuilds while it is shown,
so switch back to **Editor** while you make many changes.
