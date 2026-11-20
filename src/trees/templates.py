"""
Species templates (generator graphs) and the migration of format-1 trees.

Format 1 stored ~20 fixed parameters (`V1_PARAMS`); `template_generators(species, params)` turns those
parameters into the equivalent graph, so a species' template *is* its format-1 defaults, and old tree
files open as graphs that grow like they did:

    Tree > Trunk > Boughs > {Twigs > Twig Leaves, Bough Leaves, Tip Leaves, Caps}, Trunk > Top Leaves
"""
import copy

import numpy as np

from src.trees import graph
from src.trees.materials import default_slots
from src.trees.species import SPECIES

CROWN_SHAPES = ["Cone", "Round", "Oval", "Column", "Umbrella"]

# Format 1 schema: name: (type, default, min, max, options, group, tooltip)
V1_PARAMS = [
    ("Height", float, 14.0, 1.0, 60.0, None, "Shape", "Tree height (m), before per-variant variation."),
    ("Height Variation %", float, 15.0, 0.0, 50.0, None, "Shape", "Random height change per variant."),
    ("Crown Shape", str, "Round", None, None, CROWN_SHAPES, "Shape", "Envelope of branch lengths up the crown."),
    ("Crown Base %", float, 25.0, 0.0, 90.0, None, "Shape", "Height where branches start (% of height)."),
    ("Trunk Radius", float, 0.35, 0.03, 2.0, None, "Trunk", "Trunk radius at breast height (m)."),
    ("Taper", float, 0.85, 0.0, 0.99, None, "Trunk", "Radius lost from base to top (0..1)."),
    ("Root Flare", float, 0.5, 0.0, 2.0, None, "Trunk", "Extra radius at the ground."),
    ("Lean", float, 3.0, 0.0, 30.0, None, "Trunk", "Trunk lean (degrees)."),
    ("Gnarl", float, 0.3, 0.0, 1.0, None, "Trunk", "Crookedness of trunk and branches."),
    ("Sink", float, 0.4, 0.0, 2.0, None, "Trunk", "How far the base reaches below the ground (m)."),
    ("Branches", int, 14, 0, 80, None, "Branches", "First-order branches."),
    ("Branch Angle", float, 55.0, 5.0, 120.0, None, "Branches", "Angle from the trunk at the crown base."),
    ("Branch Length %", float, 55.0, 5.0, 150.0, None, "Branches", "Longest branch as % of the tree height."),
    ("Droop", float, 0.25, -0.5, 1.5, None, "Branches", "How much branches sag towards their tips."),
    ("Twigs", int, 6, 0, 20, None, "Branches", "Second-order twigs per long branch."),
    ("Leaf Size", float, 1.5, 0.2, 5.0, None, "Leaves", "Leaf spray card length (m)."),
    ("Leaf Density", float, 1.0, 0.1, 3.0, None, "Leaves", "Cards per length of twig (multiplier)."),
    ("Leaf Spread", float, 0.5, 0.0, 1.0, None, "Leaves", "How freely cards turn away from their branch."),
    ("Leaf Tint", "color", "#ffffff", None, None, None, "Colour", "Multiplies the leaf texture colour."),
    ("Bark Tint", "color", "#ffffff", None, None, None, "Colour", "Multiplies the bark texture colour."),
]
V1_DEFAULTS = {p[0]: p[2] for p in V1_PARAMS}


def resolve_params(species_key, params=None):
    """Format-1 parameters: generic defaults < species defaults < the tree's own values."""
    sp = SPECIES.get(species_key) or SPECIES["oak"]
    out = dict(V1_DEFAULTS)
    out.update(sp.defaults)
    for k, v in (params or {}).items():
        if k in out:
            out[k] = v
    return out


def _envelope(shape, u):
    """Format-1 relative branch length at crown position u (0 = crown base, 1 = top)."""
    u = float(np.clip(u, 0, 1))
    if shape == "Cone":
        return 1.0 - 0.92 * u
    if shape == "Oval":
        return max(0.08, np.sin(np.pi * min(1.0, u ** 0.75)))
    if shape == "Column":
        return 0.55 + 0.45 * np.sin(np.pi * u) if u < 0.92 else 0.3
    if shape == "Umbrella":
        return max(0.1, (0.3 + 0.7 * u ** 0.7) * min(1.0, (1.0 - u) / 0.18 + 0.15))
    return max(0.1, np.sqrt(max(0.0, 1.0 - (2.0 * u - 1.0) ** 2)) * 0.88 + 0.12)


def crown_curve(shape):
    xs = [0.0, 0.08, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 0.96, 1.0]
    return [[x, round(float(_envelope(shape, x)), 4)] for x in xs]


FLAT = [[0.0, 1.0], [1.0, 1.0]]


def template_generators(species_key, params=None):
    """Generators of a species (with format-1 parameter overrides)."""
    sp = SPECIES.get(species_key) or SPECIES["oak"]
    p = resolve_params(species_key, params)
    conifer = sp.form == "conifer"
    spray = sp.leaf_mode == "spray"
    H, R = float(p["Height"]), float(p["Trunk Radius"])
    gnarl, droop, leaf, dens = float(p["Gnarl"]), float(p["Droop"]), float(p["Leaf Size"]), float(p["Leaf Density"])
    nb = int(p["Branches"])
    cb = float(p["Crown Base %"])
    doc = {"generators": []}
    G = doc["generators"]

    def add(type_, parent, name, props, seed):
        g = graph.make_generator(doc, type_, parent, name, props, seed=seed)
        G.append(g)
        return g["id"]

    tree = add("Tree", None, "Tree", {"Sink": float(p["Sink"])}, 0)
    trunk = add("Branch", tree, "Trunk", {
        "Mode": "Parent", "Count": 1.0, "Azimuth": "Random", "Rotation Jitter": 0.0,
        "Length": {"v": H, "var": H * float(p["Height Variation %"]) / 100.0}, "Length %": 0.0,
        "Start Angle": {"v": float(p["Lean"]), "curve": FLAT}, "Gravity": 0.0,
        "Rise": {"v": 0.04 if conifer else 0.02, "curve": FLAT}, "Noise": {"v": gnarl * 0.67, "curve": FLAT},
        "Radius": {"v": R, "var": R * 0.08}, "Radius %": 0.0, "Radius By Length": 0.0,
        "Taper": float(p["Taper"]), "Flare": float(p["Root Flare"]),
        "Flare Height": round(max(0.12 * H ** 0.5, 0.2), 3), "Wind Weight": 0.0,
        "Roughness": 0.04, "Roughness Scale": round(max(R * 1.2, 0.15), 3),
        "Buttress": 0 if conifer else 5, "Buttress Depth": 0.5,
        "Sides": 12, "Mid Sides": 7, "Far Sides": 4, "Segments": 30, "Mid Segments": 12, "Far Segments": 6,
    }, 1)
    if not conifer or species_key == "juniper":
        # Surface roots running out from the flare (fused into it, holding to the ground)
        add("Roots", trunk, "Roots", {"Count": {"v": 5.0, "var": 1.0}, "Length": round(max(0.8, R * 5.0), 2),
                                      "Radius %": 30.0}, 9)
    top = 97.0 if conifer else 90.0
    boughs = add("Branch", trunk, "Boughs", {
        "Mode": "Absolute", "Count": float(nb), "First %": cb, "Last %": top, "Azimuth": "Golden",
        "Rotation Jitter": 14.0, "Position Jitter": 0.6,
        "Length": 0.0,
        "Length %": {"v": float(p["Branch Length %"]), "var": float(p["Branch Length %"]) * 0.16,
                     "curve": crown_curve(p["Crown Shape"])},
        "Start Angle": {"v": float(p["Branch Angle"]), "curve": [[0, 1], [1, 0.85 if conifer else 0.65]]},
        "Gravity": droop, "Rise": 0.0 if conifer else 0.07, "Noise": {"v": gnarl, "curve": FLAT},
        "Curl": round(gnarl * 30.0, 1) if species_key == "juniper" else 0.0,
        "Curl Twist": 90.0 if species_key == "juniper" else 0.0,
        "Radius": R * 0.25, "Radius %": 40.0, "Radius By Length": 0.8, "Taper": 0.85,
        "Sides": 5, "Mid Sides": 4, "Far Sides": 3, "Segments": 4, "Mid Segments": 2, "Far Segments": 1,
        "Mid Keep %": round(min(100.0, 3000.0 / max(nb, 1)), 1),
        "Far Keep %": round(min(100.0, 1200.0 / max(nb, 1)), 1),
    }, 2)
    add("Cap", boughs, "Bough Caps", {}, 3)
    n_twigs = int(p["Twigs"])
    if n_twigs > 0:
        twigs = add("Branch", boughs, "Twigs", {
            "Mode": "Proportional", "Count": float(n_twigs), "First %": 25.0, "Last %": 95.0,
            "Azimuth": "Alternate", "Rotation Jitter": 8.0, "Position Jitter": 0.8,
            "Length": 0.3, "Length %": {"v": 36.0, "var": 9.0, "curve": [[0, 1], [1, 0.07]]},
            "Start Angle": {"v": 46.0, "var": 6.0, "curve": FLAT},
            "Gravity": {"v": droop * 0.77, "curve": FLAT}, "Rise": 0.0 if conifer else 0.15,
            "Noise": {"v": gnarl * 0.9, "curve": FLAT},
            "Radius %": 50.0, "Radius By Length": 0.0, "Taper": 0.85, "Wind Weight": 0.25,
            "Sides": 3, "Mid Sides": 3, "Far Sides": 3, "Segments": 1, "Mid Segments": 1, "Far Segments": 1,
            "Min Radius": 0.025, "Mid Keep %": 0.0, "Far Keep %": 0.0,
        }, 4)
    orient = "Herringbone" if spray else "Cluster"
    far = "leaves_distant" if sp.distant else ""
    common = {"Orientation": orient, "Spread": float(p["Leaf Spread"]), "Far Material": far,
              "Rotation Jitter": 0.0}
    if n_twigs > 0:
        spacing = leaf * (0.5 if spray else 0.55) / dens
        rng_ = 0.9 if spray else 0.65
        add("Leaf", twigs, "Twig Leaves", dict(common, **{
            "Mode": "Interval", "Interval": round(spacing * rng_, 4), "First %": 10.0 if spray else 35.0,
            "Position Jitter": 1.0,
            "Size": {"v": leaf, "var": leaf * 0.2, "curve": [[0, 1], [1, 0.7]] if spray else FLAT}}), 5)
    spacing2 = leaf * (0.4 if spray else 0.7) / dens
    add("Leaf", boughs, "Bough Leaves", dict(common, **{
        "Mode": "Interval", "Interval": round(spacing2 * (0.9 / 0.85 if spray else 1.0), 4),
        "First %": 10.0 if spray else 50.0, "Position Jitter": 1.0,
        "Size": {"v": leaf * 0.975, "var": leaf * 0.175, "curve": [[0, 1], [1, 0.65]] if spray else FLAT}}), 6)
    add("Leaf", boughs, "Tip Leaves", dict(common, **{
        "Mode": "Tip", "Count": 1.0, "Size": {"v": leaf * 1.05, "var": leaf * 0.15, "curve": FLAT}}), 7)
    add("Leaf", trunk, "Top Leaves", dict(common, **{
        "Mode": "Tip", "Count": 3.0 if conifer else 4.0, "Azimuth": "Random", "Orientation": "Cluster",
        "Start Angle": {"v": 15.0 if conifer else 30.0, "var": 12.0 if conifer else 25.0, "curve": FLAT},
        "Size": {"v": leaf * 0.85, "var": leaf * 0.15, "curve": FLAT}}), 8)
    return G


def new_document(species_key="oak", params=None):
    """Generators, forces and material slots of a new tree from a species template."""
    p = resolve_params(species_key, params)
    return {"format": graph.FORMAT, "species": species_key if species_key in SPECIES else "oak",
            "generators": template_generators(species_key, params), "forces": [],
            "materials": default_slots(species_key, p["Leaf Tint"], p["Bark Tint"])}


def migrate(tree):
    """A format-1 tree (species + params) as a format-2 document; format-2 trees are returned as is."""
    if tree.get("format") == graph.FORMAT and tree.get("generators"):
        return tree
    out = copy.deepcopy(tree)
    params = out.pop("params", {}) or {}
    out.update(new_document(out.get("species", "oak"), params))
    out["migrated_from"] = 1
    return out
