"""
Generates the node reference pages (docs/src/content/docs/nodes/*.md) from the entities' property schemas,
so the tables never drift from the code.

    python docs/scripts/gen_nodes.py        # run from the repo root (imports are absolute: src.core...)

Each page = the hand-written overview in NODES below + one table per Inspector group. Property descriptions
come from docs/scripts/property_notes.json ({"<slug>": {"<property name>": "text"}}); add to it freely.
The generated pages are committed, so the docs build (Cloudflare Pages) needs only Node, not Terrano's
Python dependencies. Re-run after adding or renaming properties.
"""
import importlib
import json
import os
import sys

os.environ.setdefault("TERRANO_NO_CUDA", "1")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

OUT = os.path.join(ROOT, "docs", "src", "content", "docs", "nodes")
NOTES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "property_notes.json")

# slug, title, module.Class, overview (Markdown)
NODES = [
    ("terrain", "Terrain (root)", "src.core.scene.TerrainEntity", """
The root of every project. It sets the size of the world and the working resolution of the heightmap;
every other node sits underneath it and is processed top to bottom.

- **Size** is the edge length of the square map in metres. BeamNG levels are commonly 1024, 2048 or 4096 m.
- **Resolution** is the editor's heightmap resolution. Higher is sharper but slower: work at 512 or 1024
  and let the exporter pick the export resolution (`Auto`).

The [Terrain](/terrain/overview/) section explains with pictures how a terrain stack is built.
"""),
    ("generator", "Generator", "src.core.scene.GeneratorEntity", """
Generators create height. Each one draws a pattern (noise, cells, ramps, a constant) and combines it with
the heightmap it receives using its **Operation** (Add, Subtract, Replace, Multiply) at its **Strength**.

Stack several generators to build a landscape: a large, low-octave noise for the overall shape, then
smaller ones for detail. Put a generator under a [Mask](/nodes/mask/) to apply it only in part of the map.

- **Amplitude** is in metres. **Scale** is the size of the features in metres.
- **Seed** changes the random pattern without changing its character.

[Generators](/terrain/generators/) in the Terrain section shows each type and setting with pictures.
"""),
    ("filter", "Filter", "src.core.scene.FilterEntity", """
Filters reshape the terrain they receive: smoothing, terracing (height bands, or contour beds like rice
paddies), erosion, rock strata, slumping and more.
The **Type** chooses the algorithm; the Inspector shows only the settings that apply to it.

The heavier filters (Erosion, Strata, Slump, Flow Warp) work in physical units, so the result looks the
same at any resolution. Erosion also produces flow, wear, deposition and debris maps that later
[Masks](/nodes/mask/) and [Ground Cover](/nodes/ground-cover/) layers can read, for example to put
gravel in the channels.

The Terrain section shows them with pictures: [Filters](/terrain/filters/), [Erosion](/terrain/erosion/)
and [Strata, Slump and Flow Warp](/terrain/strata-slump-flow/).
"""),
    ("mask", "Mask", "src.core.scene.MaskEntity", """
A Mask limits its children to part of the map. Everything placed **under** a mask only applies where the
mask is white; masks under masks multiply.

Masks can be drawn by hand, loaded from an image, built from shapes (soft circles and squares) or read
from the terrain and from earlier nodes (**Feature** masks: height, slope, erosion flow, road surfaces,
water, settlements, lot pads...).

**Keep Out** turns a mask into an area that later foliage, roads, roadside objects and decals avoid,
useful for keeping hand-made areas clean.

[Masks](/terrain/masks/) in the Terrain section shows how to shape the terrain with them.
"""),
    ("water", "Water", "src.core.water_entity.WaterEntity", """
Finds where water would collect and carves it in: rivers from the drainage network, lakes in
depressions, a sea below **Sea Level** and swamps on wet flats. Exports as BeamNG River, WaterBlock and
WaterPlane objects with animated surfaces.

Place it **before** Road Networks (so roads bridge the rivers) and after the nodes that shape the land.
Nodes after it should not change the heights around the water, or the river surfaces will float or be
buried; the exporter warns when that happens.
"""),
    ("settlement", "Settlement", "src.core.settlement_entity.SettlementEntity", """
Picks sites for towns, villages, hamlets, farmsteads, industrial yards or roadside services, lays out
their streets and levels the ground. Use one node per kind, larger kinds first: villages are placed
around towns, farms around villages.

Place it after Water and **before** the Road Network, which connects every settlement through its
gates. The buildings themselves come from a [Buildings](/nodes/buildings/) node after the roads.
"""),
    ("road-network", "Road Network", "src.core.road_entity.RoadNetworkEntity", """
Lays out and carves a road network in four classes: **A+** highways (dual carriageways, off by
default), **A** main roads, **B** back roads and **C** trails. Routes respect a maximum grade (with
switchbacks on steep ground), connect settlements and destinations with flared T-junctions, crossroads
and roundabouts, bridge rivers and gorges, and are carved with cuts, fills and ditches. Highways meet the
other roads only at diamond interchanges, and a road reaching the dead end of the class above carries on
from it through a lane-drop taper. See [Highways and junctions](/roads/highways-junctions/).

Roads can be placed and edited by hand in the viewport (control points and destinations). **Lock
Layout** keeps the routes fixed while you keep editing the terrain.

Markings, decals, wear, mud sections and road detail (tyre marks, cracks, potholes, puddles) are written
on export.

The [Roads](/roads/overview/) section explains layout, hand-drawn roads, earthworks, bridges and surfaces
with pictures.
"""),
    ("buildings", "Buildings", "src.core.buildings_entity.BuildingsEntity", """
Fills the settlements of preceding Settlement nodes with buildings along their streets: lots facing the
road, set back from it, graded into the slope, with driveways. Which buildings appear is set by the
lot slots on each Settlement node.

Place it **after** the Road Network, so lots line the roads as they were carved.
"""),
    ("props", "Props", "src.core.props_entity.PropsEntity", """
Objects you place by hand at exact spots: custom signs, flags, camp sites, a lone barn. Choose an
**Asset** (a lot template, prefab, shape or forest item), click in the viewport to place it, then drag
it with the gizmo. Q / E turn the selected object, Delete removes it.

Props can level the ground under them, face the nearest road automatically and keep foliage clear.
"""),
    ("foliage", "Foliage", "src.core.foliage_entity.FoliageEntity", """
Scatters trees, shrubs, rocks and forest-floor plants in five tiers: Canopy, Small Trees, Shrubs, Rocks
and Clutter. Placement follows forest patches, moisture, slope, height, sun exposure and the terrain
materials painted by earlier Ground Cover nodes, and keeps clear of roads, water and buildings.

A tier with a **Row Spacing** plants in rows along the contours instead of scattering (tea estates,
vineyards, terrace hedges), each instance turned along its row.

Foliage doesn't change the terrain, so editing it never regenerates anything after it. **Item Types**
picks the BeamNG forest items (including your own trees from the [Tree Editor](/tree-editor/overview/)).
"""),
    ("ground-cover", "Ground Cover", "src.core.ground_cover_entity.GroundCoverEntity", """
Paints terrain materials in layers (bottom to top) and places BeamNG grass on them. Each layer is
painted where its filters agree: height and slope bands, moisture, curvature, sun aspect, erosion maps,
forest, distance from roads, noise and the parent mask. Soft edges become natural speckled blends.

Add, reorder and rename layers in the layer list at the top of the Inspector; the settings below it
belong to the selected layer. Layers can also scatter terrain decals (fallen leaves, gravel).

Settings named `L<n> …` in the tables below exist once per layer.

The [Ground Cover](/ground-cover/overview/) section explains layers, rules, materials and grass with pictures.
"""),
    ("roadside", "Roadside", "src.core.roadside_entity.RoadsideEntity", """
Dresses the roads of preceding Road Networks: guardrails where the ground drops away and along bridges,
utility poles, curve warning signs, speed signs, junction lamps and delineators, continuous barriers on
highways and down their medians, road-narrows signs before lane drops, and junction signs. Signs go on
the right of the road, facing oncoming traffic. See [Roadside objects](/roads/roadside/) and
[Highways and junctions](/roads/highways-junctions/).
"""),
    ("ambience", "Ambience", "src.core.ambience_entity.AmbienceEntity", """
Gives the level its ambient sound, the way stock BeamNG levels do it. Place it last; it reads the
terrain and the preceding Water, Foliage and Settlement nodes and changes no heights.

- **Zones**: the map is cut into tiles of **Zone Cell** metres, each classed as Field, Forest, Forest River,
  Hill, Mountain, Coast or Town, and merged into rectangles. Each becomes an `SFXSpace` playing the class's
  ambience (a game-wide `SFXAmbience` such as `Amb_EC_Forest_Main`), so the sound changes as you drive
  from fields into a forest or a town.
- **Forest Wind**: wind in the trees and a roomtone bed, written to the level's
  `dynamicAudioEmitters/forestData.audioSFX.json`. The game places the sound on the level's own trees; each
  Foliage tier sets how large a sound its trees make (rocks make none).
- **Rivers**: the Water nodes' rivers as sound ribbons (`ribbonData.audioSFX.json`); steep stretches use the
  waterfall sound.
- **Shores**: sound emitters along lake and sea shores.
- **Reverb**: the level's reverb snapshot.

**Region** fills the zone sounds, wind and reverb from one of the stock levels (East Coast, West Coast,
Italy, Island, Jungle, Desert); settings you changed yourself stay when you switch.

The game's sounds are FMOD events that only play in BeamNG. In the editor, turn on **Sound** in the Real
view's toolbar to hear the mix with stand-in samples (the **Preview Sounds** group, by default loops from the
game's `art_sound.zip`): beds crossfade at zone borders, the wind comes from the nearest trees, rivers and
shores from their closest point. Select the node to see its zones in the 2D and 3D views.
"""),
]

TYPE_NAMES = {bool: "toggle", int: "integer", float: "number", str: "text"}


def fmt(v):
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, float):
        return f"{v:g}"
    if v is None or v == "":
        return "—"
    return str(v)


def cell(text):
    """Escape for a Markdown table cell in MDX (pipes, braces and angle brackets are syntax there)."""
    return (str(text).replace("|", "\\|").replace("\n", " ").replace("{", "&#123;").replace("}", "&#125;")
            .replace("<", "&lt;"))


def kind(p):
    if p.get("options"):
        return "choice"
    if p.get("resource"):
        return "asset list" if p.get("multi") else "asset"
    return TYPE_NAMES.get(p["type"], getattr(p["type"], "__name__", "value"))


def allowed(p):
    if p.get("options"):
        return ", ".join(map(str, p["options"]))
    if p["type"] in (int, float) and p.get("min") is not None and p.get("max") is not None:
        return f"{fmt(p['min'])} – {fmt(p['max'])}"
    if p.get("resource"):
        return p["resource"].replace("|", " or ").replace("_", " ")
    return ""


def applies_to(cls):
    """{property: [Type values where the Inspector shows it]} for nodes with a Type selector."""
    probe = cls()
    if "Type" not in probe.properties or not probe.properties["Type"].get("options"):
        return {}, []
    types = list(probe.properties["Type"]["options"])
    shown = {}
    for t in types:
        e = cls()
        e.set_property("Type", t)
        for name, p in e.properties.items():
            if p.get("visible", True):
                shown.setdefault(name, []).append(t)
    return shown, types


def page(slug, title, path, overview, notes, order):
    mod, cls_name = path.rsplit(".", 1)
    cls = getattr(importlib.import_module(mod), cls_name)
    e = cls()
    shown, types = applies_to(cls)
    node_notes = notes.get(slug, {})

    groups = {}
    for name, p in e.properties.items():
        groups.setdefault(p["group"], []).append((name, p))

    out = ["---", f"title: {title}", f"description: Reference for the {title} node.",
           f"sidebar:\n  order: {order}", "---", "",
           "{/* Generated by docs/scripts/gen_nodes.py: edit the overview there and property notes in",
           "    docs/scripts/property_notes.json, then re-run it. */}", "",
           overview.strip(), ""]
    if types:
        out += [f"**Types:** {', '.join(types)}. Settings marked with types appear only for those.", ""]
    out += [":::tip",
            "In the Inspector, hover a setting for its range and default, and right-click its label to "
            "reset it. Settings that differ from the default are highlighted.",
            ":::", ""]

    for group, props in groups.items():
        out += [f"## {group}", "", "| Setting | Kind | Default | Range / options | Notes |",
                "|---|---|---|---|---|"]
        for name, p in props:
            label = p.get("label") or name
            note = node_notes.get(name, "")
            vis = shown.get(name)
            if types and vis is not None and len(vis) < len(types) and name != "Type":
                rest = [t for t in types if t not in vis]
                only = ("Only for " + ", ".join(vis) if len(vis) <= len(rest)
                        else "Not for " + ", ".join(rest)) + "."
                note = f"{note} {only}".strip() if note else only
            if not p.get("affects_output", True):
                note = (note + " " if note else "") + "_Export only._"
            out.append("| " + " | ".join(cell(x) for x in (
                f"**{label}**", kind(p), fmt(p["value"]), allowed(p), note)) + " |")
        out.append("")
    return "\n".join(out)


def main():
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])           # entities are QObjects
    with open(NOTES, encoding="utf-8") as f:
        notes = json.load(f)
    os.makedirs(OUT, exist_ok=True)
    for i, (slug, title, path, overview) in enumerate(NODES):
        text = page(slug, title, path, overview, notes, i + 1)
        dst = os.path.join(OUT, f"{slug}.mdx")
        with open(dst, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("wrote", os.path.relpath(dst, ROOT))


if __name__ == "__main__":
    main()
