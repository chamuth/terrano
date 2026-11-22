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
RAMP = [[0.0, 0.0], [1.0, 1.0]]                 # profile curve: nothing at the base, full at the tip


def _up(start):
    """Profile curve: nothing below `start` along the node, rising to 1 at the tip."""
    return [[0.0, 0.0], [start, 0.0], [1.0, 1.0]]


def _lod(sides, segs, keep=(100.0, 100.0), min_r=0.0):
    out = {"Sides": sides[0], "Mid Sides": sides[1], "Far Sides": sides[2],
           "Segments": segs[0], "Mid Segments": segs[1], "Far Segments": segs[2],
           "Mid Keep %": keep[0], "Far Keep %": keep[1]}
    if min_r:
        out["Min Radius"] = min_r
    return out


class _Doc:
    """Generator list being built (fixed seeds, so a template always grows the same tree)."""

    def __init__(self):
        self.doc = {"generators": []}

    def add(self, type_, parent, name, props, seed):
        g = graph.make_generator(self.doc, type_, parent, name, props, seed=seed)
        self.doc["generators"].append(g)
        return g["id"]


def _trunk(p, conifer, **over):
    H, R = float(p["Height"]), float(p["Trunk Radius"])
    gnarl = float(p["Gnarl"])
    props = {
        "Mode": "Parent", "Count": 1.0, "Azimuth": "Random", "Rotation Jitter": 0.0,
        "Length": {"v": H, "var": H * float(p["Height Variation %"]) / 100.0}, "Length %": 0.0,
        "Start Angle": {"v": float(p["Lean"]), "curve": FLAT}, "Gravity": 0.0,
        "Rise": {"v": 0.04 if conifer else 0.02, "curve": FLAT}, "Noise": {"v": gnarl * 0.3, "curve": FLAT},
        # SpeedTree's two spine noises: a gently sinuous bole (late) that kinks higher up (early)
        "Late Noise": {"v": 0.04 + gnarl * 0.2, "curve": RAMP}, "Late Turbulence": 0.6, "Late Smooth": 0.3,
        "Early Noise": {"v": gnarl * 1.2, "curve": _up(0.35)}, "Early Threshold": 0.4,
        "Radius": {"v": R, "var": R * 0.08}, "Radius %": 0.0, "Radius By Length": 0.0,
        "Taper": float(p["Taper"]), "Flare": float(p["Root Flare"]),
        "Flare Height": round(max(0.12 * H ** 0.5, 0.2), 3), "Wind Weight": 0.0,
        "Roughness": 0.04, "Roughness Scale": round(max(R * 1.2, 0.15), 3),
        # Bark relief: furrows in a spiral grain, gnarls, swelling where the boughs leave
        "Ridges": 0.1, "Ridge Spacing": round(max(0.1, R * 0.45), 3), "Ridge Twist": 15.0 + gnarl * 30.0,
        "Gnarl": round(0.04 + gnarl * 0.1, 3), "Gnarl Scale": round(max(0.4, R * 1.6), 2), "Fork Swell": 0.6,
        "Wrinkles": 0.06,
    }
    props.update(_lod((20, 9, 5), (30, 12, 6)))
    props.update(over)
    return props


def _limbs(p, **over):
    """First-order branches with SpeedTree's broadleaf weld (the joint runs down the parent)."""
    nb = int(p["Branches"])
    gnarl, droop = float(p["Gnarl"]), float(p["Droop"])
    R = float(p["Trunk Radius"])
    props = {
        "Mode": "Absolute", "Count": float(nb), "First %": float(p["Crown Base %"]), "Last %": 92.0,
        "Azimuth": "Golden", "Rotation Jitter": 14.0, "Position Jitter": 0.6,
        "Length": 0.0,
        "Length %": {"v": float(p["Branch Length %"]), "var": float(p["Branch Length %"]) * 0.16,
                     "curve": crown_curve(p["Crown Shape"])},
        "Start Angle": {"v": float(p["Branch Angle"]), "var": 6.0, "curve": [[0, 1], [1, 0.65]]},
        "Gravity": {"v": droop, "curve": RAMP}, "Rise": 0.06, "Noise": {"v": gnarl * 0.4, "curve": FLAT},
        "Early Noise": {"v": 0.4 + gnarl * 1.5, "curve": FLAT}, "Early Threshold": 0.35,
        "Late Noise": {"v": 0.1, "curve": RAMP},
        "Radius": R * 0.25, "Radius %": 45.0, "Radius By Length": 0.8, "Taper": 0.85,
        "Weld Upper": 0.0, "Weld Lower": 0.31, "Weld Spread": 0.4,
        "Gnarl": round(0.04 + gnarl * 0.12, 3), "Gnarl Scale": 0.4, "Fork Swell": 0.5,
    }
    props.update(_lod((5, 4, 3), (6, 3, 2), (round(min(100.0, 3000.0 / max(nb, 1)), 1),
                                            round(min(100.0, 1200.0 / max(nb, 1)), 1))))
    props.update(over)
    return props


def _twigs(p, **over):
    gnarl, droop = float(p["Gnarl"]), float(p["Droop"])
    props = {
        "Mode": "Proportional", "Count": float(p["Twigs"]), "First %": 25.0, "Last %": 95.0,
        "Azimuth": "Alternate", "Rotation Jitter": 8.0, "Position Jitter": 0.8,
        "Length": 0.3, "Length %": {"v": 36.0, "var": 9.0, "curve": [[0, 1], [1, 0.07]]},
        "Start Angle": {"v": 46.0, "var": 6.0, "curve": FLAT},
        "Gravity": {"v": droop * 0.77, "curve": FLAT}, "Rise": 0.1,
        "Noise": {"v": gnarl * 0.6, "curve": FLAT}, "Early Noise": {"v": 0.5 + gnarl, "curve": FLAT},
        "Radius %": 50.0, "Radius By Length": 0.0, "Taper": 0.85, "Wind Weight": 0.25,
    }
    props.update(_lod((3, 3, 3), (1, 1, 1), (0.0, 0.0), 0.02))
    props.update(over)
    return props


def _leaves(p, sp, **over):
    leaf = float(p["Leaf Size"])
    spray = sp.leaf_mode == "spray"
    props = {"Orientation": "Herringbone" if spray else "Cluster", "Spread": float(p["Leaf Spread"]),
             "Far Material": "leaves_distant" if sp.distant else "", "Rotation Jitter": 0.0,
             "Position Jitter": 1.0,
             # SpeedTree's broadleaf templates turn leaf clusters to the sky and round each spray's shading
             # around its branch, so a crown reads as soft masses rather than flat cards
             "Sky Influence": 0.25 if spray else 0.5, "Parent Puffiness": 0.25 if spray else 0.35,
             "Puffiness": 0.15, "Overlap Cull %": 18.0, "Far Keep %": 15.0 if spray else 26.0,
             "Size": {"v": leaf, "var": leaf * 0.2, "curve": FLAT}}
    props.update(over)
    return props


def _interval(p, factor):
    return round(float(p["Leaf Size"]) * factor / float(p["Leaf Density"]), 4)


def _oak(p, sp, D, trunk):
    """English oak, open grown: a short bole forking into a few heavy, crooked limbs under a broad dome."""
    leaf = float(p["Leaf Size"])
    limbs = D.add("Branch", trunk, "Limbs", _limbs(
        p, Count=4.0, **{"First %": float(p["Crown Base %"]), "Last %": 62.0,
                         "Length %": {"v": 62.0, "var": 8.0, "curve": [[0, 1], [1, 0.8]]},
                         "Start Angle": {"v": 48.0, "var": 8.0, "curve": [[0, 1.15], [1, 0.8]]},
                         "Gravity": {"v": 0.12, "curve": RAMP}, "Rise": 0.03,
                         "Early Noise": {"v": 1.4, "curve": FLAT}, "Early Threshold": 0.3,
                         "Radius %": 72.0, "Radius By Length": 0.4, "Taper": 0.8,
                         "Mid Keep %": 100.0, "Far Keep %": 100.0, "Sides": 9, "Mid Sides": 6,
                         "Segments": 12, "Mid Segments": 6, "Far Segments": 3}), 10)
    boughs = D.add("Branch", limbs, "Boughs", _limbs(
        p, Mode="Proportional", Count=min(float(p["Branches"]), 9.0), **{"First %": 25.0, "Last %": 96.0,
                                   "Length %": {"v": float(p["Branch Length %"]), "var": 10.0,
                                                "curve": [[0, 1], [0.6, 0.8], [1, 0.35]]},
                                   "Start Angle": {"v": float(p["Branch Angle"]), "var": 10.0, "curve": FLAT},
                                   "Gravity": {"v": float(p["Droop"]), "curve": RAMP}, "Rise": 0.05,
                                   "Radius %": 55.0, "Mid Keep %": 60.0, "Far Keep %": 25.0,
                                   "Sides": 4, "Mid Sides": 3, "Segments": 4, "Mid Segments": 2,
                                   "Far Segments": 1}), 2)
    # The leader carries boughs of its own above the fork
    crown = D.add("Branch", trunk, "Crown Boughs", _limbs(
        p, Count=5.0, **{"First %": 62.0, "Last %": 95.0,
                         "Length %": {"v": 32.0, "var": 6.0, "curve": [[0, 1], [1, 0.5]]},
                         "Start Angle": {"v": 50.0, "var": 10.0, "curve": FLAT},
                         "Radius %": 50.0, "Mid Keep %": 60.0, "Far Keep %": 30.0,
                         "Sides": 5, "Mid Sides": 4, "Segments": 6, "Mid Segments": 3, "Far Segments": 1}), 11)
    D.add("Cap", limbs, "Limb Caps", {}, 3)
    twigs = D.add("Branch", boughs, "Twigs", _twigs(p, Count=9.0), 4)
    D.add("Leaf", twigs, "Twig Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.3),
                                                **{"First %": 0.0}), 5)
    for par, name, seed in ((boughs, "Bough Leaves", 6), (crown, "Crown Leaves", 12)):
        D.add("Leaf", par, name, _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.45),
                                         **{"First %": 30.0, "Size": {"v": leaf * 0.95, "var": leaf * 0.18,
                                                                      "curve": FLAT}}), seed)
    D.add("Leaf", boughs, "Tip Leaves", _leaves(p, sp, Mode="Tip", Count=2.0,
                                                **{"Start Angle": {"v": 25.0, "var": 20.0, "curve": FLAT}}), 7)
    D.add("Leaf", trunk, "Top Leaves", _leaves(p, sp, Mode="Tip", Count=4.0, Azimuth="Random",
                                               **{"Start Angle": {"v": 30.0, "var": 25.0, "curve": FLAT}}), 8)


def _broadleaf(p, sp, D, trunk, key):
    """Beech, birch and poplar: a leader to the top, boughs up it, twigs, leaves."""
    leaf = float(p["Leaf Size"])
    if key == "beech":
        b_over = {"Rise": 0.1, "Gravity": {"v": float(p["Droop"]), "curve": _up(0.5)},
                  "Start Angle": {"v": float(p["Branch Angle"]), "var": 6.0, "curve": [[0, 1.25], [1, 0.6]]}}
        # Beech twigs zigzag in one plane, holding their leaves in flat layers
        t_over = {"Mode": "Nodes", "Arrangement": "Distichous", "Internode": 0.45, "Spiral": 15.0,
                  "First %": 20.0, "Gravity": {"v": 0.1, "curve": FLAT}, "Rise": 0.0,
                  "Start Angle": {"v": 55.0, "var": 8.0, "curve": FLAT},
                  "Length %": {"v": 34.0, "var": 8.0, "curve": [[0, 1], [1, 0.25]]}}
        l_over = {"Sky Influence": 0.5, "Align": 0.2}
    elif key == "birch":
        # Ascending boughs whose long, thin twigs hang (silver birch)
        b_over = {"Rise": 0.12, "Gravity": {"v": float(p["Droop"]), "curve": _up(0.4)},
                  "Early Noise": {"v": 0.9, "curve": FLAT}}
        t_over = {"Length %": {"v": 55.0, "var": 12.0, "curve": [[0, 1], [1, 0.35]]},
                  "Start Angle": {"v": 40.0, "var": 10.0, "curve": FLAT}, "Rise": 0.0,
                  "Gravity": {"v": 0.9, "curve": RAMP}, "Noise": {"v": 0.15, "curve": FLAT}}
        l_over = {"Hang": 0.4, "Sky Influence": 0.3}
    else:
        # Lombardy poplar: many short boughs from near the ground, all held steeply upwards
        b_over = {"Rise": 0.2, "Gravity": 0.0, "Last %": 97.0,
                  "Start Angle": {"v": float(p["Branch Angle"]), "var": 5.0, "curve": [[0, 1.2], [1, 0.6]]},
                  "Early Noise": {"v": 0.5, "curve": FLAT}, "Radius %": 35.0}
        t_over = {"Start Angle": {"v": 30.0, "var": 6.0, "curve": FLAT}, "Rise": 0.15, "Gravity": 0.0}
        l_over = {"Align": 0.4, "Face Out": 0.3, "Sky Influence": 0.3}
    boughs = D.add("Branch", trunk, "Boughs", _limbs(p, **b_over), 2)
    D.add("Cap", boughs, "Bough Caps", {}, 3)
    twigs = D.add("Branch", boughs, "Twigs", _twigs(p, **t_over), 4)
    D.add("Leaf", twigs, "Twig Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.3),
                                                **dict(l_over, **{"First %": 0.0})), 5)
    D.add("Leaf", boughs, "Bough Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.45),
                                                  **dict(l_over, **{"First %": 35.0})), 6)
    D.add("Leaf", boughs, "Tip Leaves", _leaves(p, sp, Mode="Tip", Count=1.0, **dict(
        l_over, **{"Size": {"v": leaf * 1.05, "var": leaf * 0.15, "curve": FLAT}})), 7)
    D.add("Leaf", trunk, "Top Leaves", _leaves(p, sp, Mode="Tip", Count=4.0, Azimuth="Random", **dict(
        l_over, **{"Start Angle": {"v": 25.0, "var": 20.0, "curve": FLAT}})), 8)


def _fir(p, sp, D, trunk):
    """Fir: whorls of near-level boughs up a straight leader, lower ones sweeping down and turning up at
    the tips, a cone of flat herringbone sprays."""
    leaf = float(p["Leaf Size"])
    boughs = D.add("Branch", trunk, "Boughs", _limbs(
        p, Mode="Nodes", Arrangement="Whorled", **{
            "Per Node": 4, "Internode": {"v": 0.8, "curve": [[0, 1.2], [1, 0.6]]}, "Stagger": True,
            "Spiral": 23.0, "Knockout %": 8.0, "Last %": 98.0, "Position Jitter": 0.3, "Rotation Jitter": 12.0,
            "Start Angle": {"v": float(p["Branch Angle"]), "var": 5.0, "curve": [[0, 1.08], [1, 0.75]]},
            "Gravity": {"v": float(p["Droop"]), "curve": [[0, 0.3], [0.7, 1.0], [1, 0.4]]},
            "Rise": {"v": 0.05, "curve": _up(0.6)}, "Early Noise": {"v": 0.25, "curve": FLAT},
            "Late Noise": 0.0, "Radius %": 25.0, "Radius By Length": 1.0, "Taper": 0.9,
            "Weld Lower": 0.2, "Sides": 3, "Mid Sides": 3, "Segments": 3, "Mid Segments": 2,
            "Mid Keep %": 55.0, "Far Keep %": 10.0}), 2)
    twigs = D.add("Branch", boughs, "Twigs", _twigs(
        p, Mode="Nodes", Arrangement="Distichous", Internode=0.42, **{
            "First %": 12.0, "Length": 0.2, "Length %": {"v": 30.0, "var": 6.0, "curve": [[0, 1], [1, 0.2]]},
            "Start Angle": {"v": 60.0, "var": 8.0, "curve": FLAT}, "Gravity": {"v": 0.25, "curve": FLAT},
            "Rise": 0.0, "Early Noise": 0.0, "Skin": "Spine Only"}), 4)
    l_over = {"Sky Influence": 0.35, "Overlap Cull %": 12.0, "Far Keep %": 12.0}
    D.add("Leaf", twigs, "Twig Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.3),
                                                **dict(l_over, **{"First %": 0.0, "Size": {
                                                    "v": leaf, "var": leaf * 0.2, "curve": [[0, 1], [1, 0.7]]}})), 5)
    D.add("Leaf", boughs, "Bough Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.3),
                                                  **dict(l_over, **{"First %": 5.0, "Size": {
                                                      "v": leaf, "var": leaf * 0.18, "curve": [[0, 1], [1, 0.65]]}})), 6)
    D.add("Leaf", boughs, "Tip Leaves", _leaves(p, sp, Mode="Tip", Count=1.0, **l_over), 7)
    D.add("Leaf", trunk, "Top Leaves", _leaves(p, sp, Mode="Tip", Count=3.0, Azimuth="Random", Orientation="Upright",
                                               **{"Start Angle": {"v": 15.0, "var": 12.0, "curve": FLAT},
                                                  "Size": {"v": leaf * 0.8, "var": leaf * 0.15, "curve": FLAT}}), 8)


def _pine(p, sp, D, trunk):
    """Scots pine: a tall clean bole with dead stubs, a high, flat-topped crown of crooked whorled boughs
    carrying clumps of needles towards their ends."""
    leaf = float(p["Leaf Size"])
    D.add("Knot", trunk, "Dead Stubs", {"Count": 7.0, "First %": 15.0, "Last %": float(p["Crown Base %"]),
                                        "Length": {"v": 0.35, "var": 0.2}, "Radius %": 10.0,
                                        "Start Angle": {"v": 80.0, "var": 10.0}, "Weld Spread": 0.5}, 13)
    boughs = D.add("Branch", trunk, "Boughs", _limbs(
        p, Mode="Nodes", Arrangement="Whorled", **{
            "Per Node": 3, "Internode": 1.0, "Spiral": 40.0, "Knockout %": 30.0, "Last %": 96.0,
            "Length %": {"v": float(p["Branch Length %"]), "var": 6.0,
                         "curve": [[0, 0.8], [0.5, 1.0], [0.9, 0.9], [1, 0.7]]},
            "Start Angle": {"v": float(p["Branch Angle"]), "var": 10.0, "curve": [[0, 1.2], [1, 0.85]]},
            "Gravity": {"v": float(p["Droop"]), "curve": RAMP}, "Rise": {"v": 0.06, "curve": _up(0.5)},
            "Early Noise": {"v": 1.5, "curve": FLAT}, "Early Threshold": 0.3, "Radius %": 42.0,
            "Mid Keep %": 100.0, "Far Keep %": 60.0}), 2)
    D.add("Cap", boughs, "Bough Caps", {}, 3)
    twigs = D.add("Branch", boughs, "Twigs", _twigs(
        p, **{"First %": 35.0, "Length %": {"v": 42.0, "var": 8.0, "curve": [[0, 1], [1, 0.4]]},
              "Start Angle": {"v": 45.0, "var": 10.0, "curve": FLAT}, "Rise": 0.15, "Azimuth": "Golden",
              "Gravity": {"v": 0.05, "curve": FLAT}, "Early Noise": {"v": 1.2, "curve": FLAT}}), 4)
    # Needles only on the outer parts of the shoots, in clumps
    l_over = {"Sky Influence": 0.6, "Parent Puffiness": 0.45, "Puff Anchor": "Tip", "Overlap Cull %": 22.0}
    D.add("Leaf", twigs, "Twig Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.35),
                                                **dict(l_over, **{"First %": 35.0})), 5)
    D.add("Leaf", boughs, "Bough Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.6),
                                                  **dict(l_over, **{"First %": 60.0})), 6)
    D.add("Leaf", twigs, "Tip Leaves", _leaves(p, sp, Mode="Tip", Count=1.0, Orientation="Upright", **dict(
        l_over, **{"Size": {"v": leaf * 1.1, "var": leaf * 0.15, "curve": FLAT}})), 7)
    D.add("Leaf", trunk, "Top Leaves", _leaves(p, sp, Mode="Tip", Count=3.0, Azimuth="Random", **dict(
        l_over, **{"Start Angle": {"v": 30.0, "var": 20.0, "curve": FLAT}})), 8)


def _juniper(p, sp, D, trunk):
    """Juniper (the stock set is a western juniper): a short, fluted bole splitting into a few twisted
    stems, shaggy bark spiralling round them, a dense irregular crown."""
    H = float(p["Height"])
    gnarl = float(p["Gnarl"])
    stems = D.add("Branch", trunk, "Stems", _limbs(
        p, Mode="Tip", Count={"v": 3.0, "var": 1.0}, **{
            "Length": {"v": H * 0.72, "var": H * 0.12}, "Length %": 0.0, "Azimuth": "Even",
            "Start Angle": {"v": 24.0, "var": 10.0, "curve": FLAT}, "Rise": 0.03, "Gravity": 0.0,
            "Curl": round(gnarl * 40.0, 1), "Curl Twist": 120.0,
            "Early Noise": {"v": 1.2, "curve": FLAT}, "Early Threshold": 0.3,
            "Radius %": 72.0, "Radius By Length": 0.3, "Taper": 0.85, "Weld Lower": 0.0,
            "Lobes": 4, "Lobe Depth": 0.12, "Lobe Twist": 1.2, "UV Twist": 0.8, "Roughness": 0.06,
            "Mid Keep %": 100.0, "Far Keep %": 100.0, "Sides": 8, "Mid Sides": 5, "Segments": 12,
            "Mid Segments": 6, "Far Segments": 3}), 10)
    boughs = D.add("Branch", stems, "Boughs", _limbs(
        p, Mode="Proportional", **{
            "First %": 10.0, "Last %": 95.0, "Length %": {"v": float(p["Branch Length %"]), "var": 8.0,
                                                          "curve": crown_curve(p["Crown Shape"])},
            "Count": 9.0, "Curl": round(gnarl * 30.0, 1), "Curl Twist": 90.0, "Radius %": 50.0,
            "Weld Lower": 0.15, "Sides": 4, "Mid Sides": 3, "Segments": 5, "Mid Segments": 3}), 2)
    D.add("Cap", boughs, "Bough Caps", {}, 3)
    twigs = D.add("Branch", boughs, "Twigs", _twigs(p, Count=8.0), 4)
    l_over = {"Sky Influence": 0.4, "Puffiness": 0.3, "Parent Puffiness": 0.35}
    D.add("Leaf", twigs, "Twig Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.3),
                                                **dict(l_over, **{"First %": 25.0})), 5)
    D.add("Leaf", boughs, "Bough Leaves", _leaves(p, sp, Mode="Interval", Interval=_interval(p, 0.6),
                                                  **dict(l_over, **{"First %": 35.0})), 6)
    D.add("Leaf", boughs, "Tip Leaves", _leaves(p, sp, Mode="Tip", Count=1.0, **l_over), 7)
    D.add("Leaf", stems, "Top Leaves", _leaves(p, sp, Mode="Tip", Count=2.0, Azimuth="Random", **dict(
        l_over, **{"Start Angle": {"v": 30.0, "var": 20.0, "curve": FLAT}})), 8)


def template_generators(species_key, params=None):
    """Generators of a species (with format-1 parameter overrides)."""
    sp = SPECIES.get(species_key) or SPECIES["oak"]
    key = sp.key
    p = resolve_params(key, params)
    conifer = sp.form == "conifer"
    H, R = float(p["Height"]), float(p["Trunk Radius"])
    D = _Doc()
    tree = D.add("Tree", None, "Tree", {"Sink": float(p["Sink"])}, 0)
    if key == "oak":
        tr = _trunk(p, conifer, Taper=0.95, **{"Length": {"v": H * 0.85, "var": H * 0.12},
                                               "Buttress": 5, "Buttress Depth": 0.5, "Buttress Jitter": 0.6,
                                               "Roughness": 0.06})
    elif key in ("fir", "poplar"):
        tr = _trunk(p, conifer, **{"Early Noise": 0.0, "Late Noise": {"v": 0.04, "curve": RAMP},
                                   "Buttress": 0 if conifer else 4, "Buttress Depth": 0.3, "Buttress Jitter": 0.5,
                                   "Lobes": 0 if conifer else 5,
                                   "Lobe Depth": {"v": 0.1, "curve": [[0, 1], [0.15, 0]]}})
    elif key == "scots_pine":
        tr = _trunk(p, conifer, **{"Late Noise": {"v": 0.12, "curve": RAMP}, "Late Turbulence": 0.4,
                                   "Length": {"v": H * 0.9, "var": H * float(p["Height Variation %"]) / 100.0},
                                   "Early Noise": {"v": 0.8, "curve": _up(0.55)}})
    elif key == "juniper":
        tr = _trunk(p, conifer, **{"Length": {"v": H * 0.22, "var": H * 0.05}, "Taper": 0.3,
                                   "Lobes": 4, "Lobe Depth": 0.15, "Lobe Twist": 1.2, "UV Twist": 0.8,
                                   "Early Noise": 0.0, "Buttress": 3, "Buttress Jitter": 0.7,
                                   "Roughness": 0.06, "Segments": 10, "Mid Segments": 5, "Far Segments": 3})
    else:
        tr = _trunk(p, conifer, **{"Buttress": 4, "Buttress Depth": 0.4, "Buttress Jitter": 0.6,
                                   "Roughness": 0.02 if key == "beech" else 0.03})
    trunk = D.add("Branch", tree, "Trunk", tr, 1)
    if not conifer or key == "juniper":
        # Surface roots running out from the flare (fused into it, diving into the ground)
        D.add("Roots", trunk, "Roots", {"Count": {"v": 5.0, "var": 1.0}, "Length": round(max(0.6, R * 2.6), 2),
                                        "Radius %": 45.0, "Ground Depth": 0.6, "Early Noise": 0.8,
                                        "Sides": 5, "Mid Sides": 4, "Segments": 5, "Mid Segments": 3}, 9)
    if key == "oak":
        _oak(p, sp, D, trunk)
    elif key == "fir":
        _fir(p, sp, D, trunk)
    elif key == "scots_pine":
        _pine(p, sp, D, trunk)
    elif key == "juniper":
        _juniper(p, sp, D, trunk)
    else:
        _broadleaf(p, sp, D, trunk, key)
    return D.doc["generators"]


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
