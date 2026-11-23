---
title: Projects and presets
description: What a project folder contains, how to reuse settings with presets, and how to bring your own assets in.
---

## The project folder

A project is a folder. Inside it:

| Path | Contents |
|---|---|
| `<Folder name>.terrano` | The node tree and every setting (JSON). |
| `assets/` | Your own models, materials, trees and textures. Copied into levels you create. |
| `masks/`, `foliage/`, `roadside/`, `buildings/` … | Data some nodes save: painted masks, locked placements. |
| `*.preset` | Saved node presets. |

Use **File → Save As** to copy a project, for example to start from an [example](/examples/). Everything
the project needs travels with the folder.

## Undo

Every edit can be undone (`Ctrl+Z`), including adding, moving and deleting nodes and hand-placed roads
and props. Dragging a value is one undo step. The **History** panel lists every step.

## Presets

Click the save button at the top of the Properties panel to store the selected node's settings as a
preset, and pick a preset from the list next to it to apply one. Presets are files in the project
folder, listed in the **Resources** panel; copy them between projects to reuse them.

You can also copy a whole node (with its children) with `Ctrl+C` and paste it into another project.

## Locking

Some nodes can freeze their result while you keep editing the land:

- **Road Network → Lock Layout** keeps the routes (they are still carved into the new terrain).
- **Foliage / Roadside / Buildings → Lock Placement** keeps every placed object. Locked placements are
  saved with the project.

## Your own assets

**File → Import Asset** brings a model (`.dae` with textures), a terrain material (from your own texture
maps) or a forest item into the project's `assets/` folder. It then shows in the Asset Browser like game
content, and levels you create include it.

Trees made in the [Tree Editor](/tree-editor/overview/) (**File → Tree Editor**) are built into `assets/` too, and their names
work anywhere a forest item is asked for.
