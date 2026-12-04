---
title: The interface
description: The panels, views, menus and keyboard shortcuts of the Terrano editor.
---

The 3D Scene and 2D Heightmap fill the middle of the window, side by side; drag the bar between them to
resize them. Every other panel is a dock: drag it by its title to rearrange the window. Use **Window** to
show or hide the views and panels, save layouts, or reset the layout.

## Panels

| Panel                 | What it's for                                                                                                                                                                     |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Component Browser** | The node tree. Right-click to add nodes; drag to reorder or reparent; `F2` renames; the checkbox enables or disables a node. Copy and paste nodes as JSON, even between projects. |
| **Properties**        | Settings of the selected node, in collapsible groups. `Ctrl+F` searches them. Values that differ from the default are highlighted.                                                |
| **3D Scene**          | The terrain with overlays. **Editor** mode is fast and shows roads, water, foliage and masks as overlays; **Real** mode renders it as BeamNG will.                                |
| **2D Heightmap**      | A top-down view of the heightmap or the selected mask.                                                                                                                            |
| **Asset Browser**     | Everything in your BeamNG install, mods and project: models, materials, trees, grass, decals, prefabs. Right-click an asset to assign it to the selected node.                    |
| **Resources**         | Presets and files in the project folder.                                                                                                                                          |
| **Export**            | Quick exports of the heightmap, masks and data files.                                                                                                                             |
| **History**           | Every undoable edit. Click an entry to go back to it.                                                                                                                             |

## Editing numbers

Every number in Terrano is a scrub field:

- **Drag** left or right to change it (`Shift` for fine steps, `Ctrl` to snap).
- **Click** without dragging to type a value. Simple sums like `2*150` work.
- The mouse wheel scrolls the panel and never changes a value by accident.
- **Right-click** a label to reset, copy or paste a value.

## Views

- **3D Scene (Editor)**: left-drag orbits, right or middle drag pans, the wheel zooms. `F` frames the
  terrain. `1`–`4` toggle the road, foliage, water and roadside overlays.
- **3D Scene (Real)**: orbit the same way, or press `F` to fly with `WASD` / `Q` `E`, right-drag to look and the
  wheel for speed. **Eye height** drives along at 1.5 m above the ground, over bridges too. The **Image**
  menu sets tone mapping, exposure, ambient occlusion and anti-aliasing.
- Both 3D views, the 2D view and the game show the level the same way round, and both 3D views have the
  same X / Y / Z axes gizmo in the corner. Switching between Editor and Real keeps the camera where it is.

## Keyboard shortcuts

Press `F1` in Terrano for the full list. The most used:

| Keys                           | Action                                  |
| ------------------------------ | --------------------------------------- |
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` | New, open, save project                 |
| `Ctrl+Z` / `Ctrl+Shift+Z`      | Undo / redo                             |
| `Ctrl+Shift+B`                 | Create BeamNG level                     |
| `Ctrl+E`                       | Export all                              |
| `F`                            | Fit the terrain in the views            |
| `1` `2` `3` `4`                | Road, foliage, water, roadside overlays |
| `F2`                           | Rename the selected node                |
| `Ctrl+F`                       | Search properties                       |
| `Ctrl+,`                       | Preferences                             |
