"""
Species: which common-content texture sets (assets/materials/tree/, always loaded by the game) a tree
uses, its growth form and default parameters. Leaf atlases hold sprays with a stem; their cards (one
quad per spray: corners in UV, stem at the base edge) are measured from the opacity maps by
`python -m src.trees.make_cards` into cards.json, so generation needs no game install.
"""
import json
import os
from dataclasses import dataclass, field

TEX_ROOT = "/assets/materials/tree/"
CARDS_FILE = os.path.join(os.path.dirname(__file__), "cards.json")


@dataclass(frozen=True)
class Species:
    key: str
    label: str
    form: str                    # "broadleaf" | "conifer"
    bark: str                    # texture set prefix under TEX_ROOT (files <prefix>_b.color.png etc.)
    leaves: str
    distant: str = ""            # far-LOD leaf set with the same atlas layout ("" = leaves)
    leaf_mode: str = "cluster"   # "cluster": sprays around the twigs; "spray": flat herringbone along branches
    bark_color: tuple = (1.0, 1.0, 1.0)
    leaf_color: tuple = (1.0, 1.0, 1.0)
    leaf_alpha_ref: int = 90
    bark_aspect: float = 4.0     # bark texture height / width (the stock barks are 512 x 2048)
    defaults: dict = field(default_factory=dict)
    wind: dict = field(default_factory=dict)


# Typical stock values (east_coast_usa beech/aspen, douglas fir, scots pine): trunks bend 0.04-0.1,
# leaves flutter at detailFreq 3-5. Weaker values left the first test trees looking still in game.
BROADLEAF_WIND = {"windScale": 0.4, "trunkBendScale": 0.07, "branchAmp": 0.05, "detailAmp": 0.2,
                  "detailFreq": 4.0}
CONIFER_WIND = {"windScale": 0.5, "trunkBendScale": 0.05, "branchAmp": 0.05, "detailAmp": 0.2,
                "detailFreq": 3.0}

SPECIES = {s.key: s for s in [
    Species("oak", "Oak", "broadleaf", "oak/t_oak_bark/t_oak_bark", "oak/t_oak_leaves_01/t_oak_leaves",
            "oak/t_oak_leaves_distant/t_oak_leaves_distant",
            defaults={"Height": 14.0, "Trunk Radius": 0.35, "Crown Base %": 25.0, "Crown Shape": "Round",
                      "Branches": 14, "Branch Angle": 55.0, "Branch Length %": 55.0, "Droop": 0.25,
                      "Gnarl": 0.35, "Leaf Size": 1.5},
            wind=BROADLEAF_WIND),
    Species("beech", "Beech", "broadleaf", "beech/t_beech_trunk/t_beech_bark",
            "beech/t_beech_leaves/t_beech_leaves", "beech/t_beech_leaves_distant/t_beech_leaves_distant",
            defaults={"Height": 18.0, "Trunk Radius": 0.3, "Crown Base %": 30.0, "Crown Shape": "Oval",
                      "Branches": 18, "Branch Angle": 45.0, "Branch Length %": 40.0, "Droop": 0.2,
                      "Gnarl": 0.15, "Twigs": 8, "Leaf Size": 1.4, "Leaf Density": 1.4},
            wind=BROADLEAF_WIND),
    Species("birch", "Birch", "broadleaf", "birch/t_birch_bark/t_birch_bark",
            "birch/t_birch_leaves/t_birch_leaves", "birch/t_birch_leaves_distant/t_birch_leaves_distant",
            bark_color=(0.85, 0.85, 0.85),
            defaults={"Height": 15.0, "Trunk Radius": 0.18, "Crown Base %": 35.0, "Crown Shape": "Oval",
                      "Branches": 20, "Branch Angle": 40.0, "Branch Length %": 32.0, "Droop": 0.45,
                      "Gnarl": 0.2, "Twigs": 8, "Leaf Size": 1.2, "Leaf Density": 1.4},
            wind={**BROADLEAF_WIND, "detailAmp": 0.3, "detailFreq": 5.0}),
    Species("poplar", "Poplar", "broadleaf", "poplar/t_poplar_bark/t_poplar_bark",
            "poplar/t_poplar_leaves_01/t_poplar_leaves", leaf_color=(0.62, 0.86, 0.55),
            defaults={"Height": 20.0, "Trunk Radius": 0.3, "Crown Base %": 15.0, "Crown Shape": "Column",
                      "Branches": 22, "Branch Angle": 25.0, "Branch Length %": 22.0, "Droop": 0.05,
                      "Gnarl": 0.1, "Leaf Size": 1.3},
            wind=BROADLEAF_WIND),
    Species("fir", "Fir", "conifer", "fir/t_fir_bark/t_fir_bark", "fir/t_fir_leaves/t_fir_leaves",
            "fir/t_fir_leaves_distant/t_fir_leaves_distant", leaf_mode="spray",
            defaults={"Height": 22.0, "Trunk Radius": 0.32, "Crown Base %": 10.0, "Crown Shape": "Cone",
                      "Branches": 70, "Branch Angle": 85.0, "Branch Length %": 26.0, "Droop": 0.45,
                      "Gnarl": 0.05, "Twigs": 4, "Leaf Size": 1.5, "Leaf Density": 1.0},
            wind=CONIFER_WIND),
    Species("scots_pine", "Scots Pine", "conifer", "scots_pine/t_scots_pine_trunk/t_scots_pine_bark",
            "scots_pine/t_scots_pine/t_scots_pine", bark_aspect=1.0,
            defaults={"Height": 20.0, "Trunk Radius": 0.28, "Crown Base %": 55.0, "Crown Shape": "Round",
                      "Branches": 22, "Branch Angle": 65.0, "Branch Length %": 24.0, "Droop": 0.05,
                      "Gnarl": 0.35, "Twigs": 7, "Leaf Size": 1.3, "Leaf Density": 1.6},
            wind=CONIFER_WIND),
    Species("juniper", "Juniper", "conifer", "juniper/t_juniper_bark/t_juniper_bark",
            "juniper/t_juniper_leave_01/t_juniper_leaves",
            "juniper/t_juniper_leave_01_distant/t_juniper_leaves_distant",
            defaults={"Height": 6.0, "Trunk Radius": 0.14, "Crown Base %": 8.0, "Crown Shape": "Oval",
                      "Branches": 26, "Branch Angle": 40.0, "Branch Length %": 32.0, "Droop": 0.1,
                      "Gnarl": 0.4, "Twigs": 6, "Leaf Size": 1.0, "Leaf Density": 1.8},
            wind={**CONIFER_WIND, "windScale": 0.4, "trunkBendScale": 0.02, "detailAmp": 0.1,
                  "detailFreq": 1.0}),
]}


def texture_paths(prefix, opacity=True):
    """Material stage maps of a texture set (BeamNG names them .png; the game and the VFS find the .dds)."""
    p = TEX_ROOT + prefix
    out = {"baseColorMap": p + "_b.color.png", "normalMap": p + "_nm.normal.png",
           "roughnessMap": p + "_r.data.png", "ambientOcclusionMap": p + "_ao.data.png"}
    if opacity:
        out["opacityMap"] = p + "_o.data.png"
    return out


_cards = None


def cards(species_key):
    """[{"quad": [[u, v] x4 (base-left, base-right, tip-right, tip-left), image v down], "aspect":
    width/length, "stem": stem position across the base 0..1, "area": share of the atlas}]."""
    global _cards
    if _cards is None:
        try:
            with open(CARDS_FILE, encoding="utf-8") as f:
                _cards = json.load(f)
        except (OSError, ValueError):
            _cards = {}
    out = _cards.get(species_key)
    if out:
        return out
    # Fallback: the whole texture as one spray, stem at the bottom centre
    return [{"quad": [[0, 1], [1, 1], [1, 0], [0, 0]], "aspect": 1.0, "stem": 0.5, "area": 1.0}]
