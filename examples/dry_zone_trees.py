"""
Trees of Sri Lanka's dry zone (Yala, Wilpattu, Minneriya) for the Sri Lankan Dry Zone example, made with the
Tree Editor's engine like `sri_lankan_trees` (whose spray, atlas and graph helpers they share) and saved in
the project as `assets/trees/<name>.tree.json`:

    dz_palu      Palu (Manilkara hexandra)          18 m; the climax tree of the dry-zone forest: short, thick,
                                                     dark fissured trunk, dense dark dome of leathery leaves
                                                     crowded at the twig tips
    dz_weera     Weera (Drypetes sepiaria)          9 m; the evergreen of the scrub jungle: low-branched,
                                                     dense, small glossy leaves in flat sprays
    dz_burutha   Burutha, satinwood (Chloroxylon)   13 m; pale corky bark, a light, open crown of pinnate
                                                     leaves with many tiny leaflets
    dz_divul     Divul, wood apple (Limonia)        10 m; rough dark trunk, small trifoliate-pinnate leaves,
                                                     hard round grey-brown fruit
    dz_andara    Andara (Dichrostachys cinerea)     4 m; the thorny scrub shrub of the plains: several crooked
                                                     stems, feathery bipinnate leaves
    dz_dead      Dead tree                          14 m; a bleached, leafless snag, like the drowned trees
                                                     standing in the tanks and villus

The example also builds three trees of `sri_lankan_trees` that grow in the dry zone: Kumbuk along the
rivers, Kohomba (neem) and Ehela (golden shower) in the open.
"""


import plant_painter as pp
import sri_lankan_trees as slt
from plant_painter import Material, Y, rot, unit
from sri_lankan_trees import (bipinnate, branchlets, broadleaf, compound_spray, fruit, leaf_slot, leaves,
                              pinnate, round_crown, simple_spray, stock)
from src.trees import library


# =============================================================================================
# Atlases (sprays at real size)
# =============================================================================================

def atlas_palu():
    """Palu: obovate, leathery, glossy dark leaves 6-10 cm, crowded in rosettes at the shoot tips."""
    def spray(sc, p, d, rng, k):
        simple_spray(sc, p, rng, n=11, rosette=True, leaf_len=0.085, leaf_w=0.042, shape="obovate",
                     color="#1f3a1c", tip="#2a4824", angle=1.0, droop=0.3, twig_len=0.16, veins=0,
                     rib="#b8c098", rib_w=0.05, sheen=0.6, petiole=0.012, size_fall=0.0, twig_r=0.004,
                     direction=d)
    return branchlets(spray, length=0.65, n_sub=5, cell=1.05, seed=301, angle=0.75)


def atlas_weera():
    """Weera: small elliptic glossy leaves 4-7 cm, alternate in flat sprays."""
    def spray(sc, p, d, rng, k):
        simple_spray(sc, p, rng, n=9, leaf_len=0.06, leaf_w=0.026, shape="elliptic", color="#2c4a22",
                     tip="#3a5a2a", angle=1.1, droop=0.2, twig_len=0.3, veins=6, rib="#b8c890", rib_w=0.05,
                     sheen=0.5, petiole=0.005, direction=d, twig_r=0.0025)
    return branchlets(spray, length=0.7, n_sub=6, cell=1.15, seed=311, angle=0.95)


def _satin_leaf(sc, p, D, N, rng, sm):
    pinnate(sc, p, D, N, rng, length=rng.uniform(0.14, 0.2), pairs=12, leaflet_len=0.018, leaflet_w=0.008,
            shape="oblong", color="#4a6a2a", tip="#5a7a30", terminal=True, veins=0, rib="#c8d090", spread=1.2,
            droop=0.25, leaflet_droop=0.05, stem_m=sm, bell=0.2)


def atlas_burutha():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _satin_leaf, n=4, twig_len=0.06, fan=0.55, direction=d)
    return branchlets(spray, length=0.7, n_sub=4, cell=1.1, seed=321)


def _wood_apple_leaf(sc, p, D, N, rng, sm):
    pinnate(sc, p, D, N, rng, length=rng.uniform(0.06, 0.09), pairs=2, leaflet_len=0.035, leaflet_w=0.018,
            shape="obovate", color="#2e4a20", tip="#3a5824", terminal=True, veins=0, rib="#b0c080", spread=1.0,
            droop=0.2, leaflet_droop=0.1, stem_m=sm, bell=0.1)


def atlas_divul():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _wood_apple_leaf, n=6, twig_len=0.12, fan=0.7, direction=d, twig_r=0.003)
    return branchlets(spray, length=0.6, n_sub=5, cell=0.95, seed=331)


def _andara_leaf(sc, p, D, N, rng, sm):
    bipinnate(sc, p, D, N, rng, length=rng.uniform(0.07, 0.1), pinnae=5, leaflets=8, leaflet_len=0.007,
              leaflet_w=0.0025, color="#4a6626", tip="#56702c", shape="oblong", spread=1.1, stem_m=sm)


def atlas_andara():
    """Andara: feathery bipinnate leaves on zigzag shoots, spines at the nodes."""
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _andara_leaf, n=3, twig_len=0.05, fan=0.6, direction=d, stem="#6a5a40",
                       twig_r=0.002)
        sm = sc.material(Material("#8a7a5a", kind="stem"))
        for s in (1, -1):                     # a pair of straight spines
            sc.stem([p, p + unit(d + rot(Y, d, s) * 0.8) * 0.025], 0.0012, sm, 0.0002)
    return branchlets(spray, length=0.5, n_sub=6, cell=0.8, seed=341, stem="#6a5a40", r0=0.005)


# =============================================================================================
# Graphs (`L` = measured card lengths per slot, m)
# =============================================================================================

def g_palu(L):
    """Palu: a short massive bole, heavy crooked limbs and a dense, dark, rounded dome."""
    D, _ = broadleaf(L, bole=3.5, R=0.55, H=18.0, limbs=5.0, limb_angle=46.0, limb_reach=0.85, limb_droop=0.15,
                     kink=1.5, side_limbs=2.0, boughs=7.0, bough_angle=50.0, bough_pct=55.0, branches=9.0,
                     branch_pct=45.0, droop=0.3, twigs=7.0, twig_len=0.6, interval=0.18, hang=0.1, spread=0.6,
                     sky=0.45, crown=round_crown(), flare=0.5, buttress=5, buttress_depth=0.4, sink=0.5,
                     relief=1.3)
    return D.doc


def g_weera(L):
    """Weera: a leader clothed almost to the ground in short limbs, a dense dark-green evergreen dome."""
    D, _ = broadleaf(L, bole=0.0, R=0.2, H=9.0, leader=True, limbs=26.0, limb_first=12.0, limb_pct=42.0,
                     limb_angle=62.0, limb_droop=0.2, crown=[[0, 0.85], [0.35, 1.0], [0.75, 0.75], [1, 0.25]],
                     kink=1.0, boughs=4.0, bough_angle=50.0, bough_pct=55.0, branches=6.0, branch_pct=50.0,
                     droop=0.3, twigs=5.0, twig_len=0.55, interval=0.22, hang=0.15, sky=0.4, buttress=3)
    return D.doc


def g_burutha(L):
    """Satinwood: a straight pale bole to the fork, ascending limbs, a light open crown."""
    D, _ = broadleaf(L, bole=5.0, R=0.28, H=13.0, limbs=4.0, limb_angle=28.0, limb_reach=0.85, limb_droop=0.08,
                     side_limbs=1.5, boughs=6.0, bough_angle=45.0, bough_pct=55.0, branches=8.0, branch_pct=45.0,
                     droop=0.25, twigs=5.0, twig_len=0.6, interval=0.24, outer=40.0, buttress=3, relief=1.4)
    return D.doc


def g_divul(L):
    """Wood apple: a rough crooked trunk, an irregular crown of small leaves, woody fruit on the branches."""
    def extra(D, ids):
        fruit(D, ids["branches"][0], "Wood Apples", seed=40, shape="Sphere", length=0.075, width_pct=96.0,
              mode="Interval", interval=1.2, first=40.0, knockout=60.0, stalk=0.04, hang=1.0, sides=9, rings=7,
              mid=50.0, far=0.0)
    D, _ = broadleaf(L, bole=2.5, R=0.3, H=10.0, limbs=4.0, limb_angle=40.0, limb_reach=0.9, limb_droop=0.2,
                     kink=1.8, side_limbs=1.5, boughs=5.0, bough_pct=55.0, branches=7.0, branch_pct=45.0,
                     droop=0.4, twigs=5.0, twig_len=0.5, interval=0.26, hang=0.2, lean=6.0, relief=1.3,
                     extra=extra)
    return D.doc


def g_andara(L):
    """Andara: a thorny shrub of several crooked stems from the ground, flat-topped and feathery."""
    D, _ = broadleaf(L, bole=0.3, R=0.06, H=4.0, limbs=5.0, limb_angle=35.0, limb_reach=1.0, limb_droop=0.2,
                     kink=2.0, side_limbs=0.0, boughs=5.0, bough_angle=50.0, bough_pct=55.0, branches=5.0,
                     branch_pct=50.0, droop=0.3, twigs=4.0, twig_len=0.4, interval=0.22, hang=0.1,
                     crown=[[0, 0.8], [0.5, 1.0], [1, 0.7]], flare=0.2, buttress=0, sink=0.15, relief=0.6)
    return D.doc


def g_dead(L):
    """A dead tree: the limbs and boughs of a big broadleaf, broken short, without leaves or twigs."""
    D, _ = broadleaf({"leaves": 0.5}, bole=4.0, R=0.42, H=13.0, limbs=3.0, limb_angle=36.0, limb_reach=0.8,
                     limb_droop=0.0, kink=1.9, side_limbs=2.0, boughs=3.0, bough_angle=45.0, bough_pct=55.0,
                     branches=3.0, branch_pct=45.0, droop=0.05, twigs=0.0, flare=0.6, buttress=5,
                     buttress_depth=0.5, sink=0.6, relief=1.6, twist=40.0, lean=8.0)
    doc = D.doc
    gens = doc["generators"]
    drop = {g["id"] for g in gens if g["type"] == "Leaf" or g["name"].startswith("Twigs")}
    doc["generators"] = [g for g in gens if g["id"] not in drop and g.get("parent") not in drop]
    return doc


# =============================================================================================
# Species table
# =============================================================================================

TREES = [
    dict(name="dz_palu", label="Palu (Manilkara hexandra)", graph=g_palu, bark=stock("oak", "#55504c"),
         slots={"leaves": leaf_slot(atlas_palu)}),
    dict(name="dz_weera", label="Weera (Drypetes sepiaria)", graph=g_weera, bark=stock("beech", "#8a8478"),
         slots={"leaves": leaf_slot(atlas_weera)}),
    dict(name="dz_burutha", label="Burutha (satinwood)", graph=g_burutha, bark=stock("poplar", "#c8b890"),
         slots={"leaves": leaf_slot(atlas_burutha)}),
    dict(name="dz_divul", label="Divul (wood apple)", graph=g_divul, bark=stock("oak", "#6a645c"),
         slots={"leaves": leaf_slot(atlas_divul), "fruit": slt.fruit_slot("wood_apple", 351)}),
    dict(name="dz_andara", label="Andara (Dichrostachys)", graph=g_andara, bark=stock("oak", "#7a6e60"),
         slots={"leaves": leaf_slot(atlas_andara)}),
    dict(name="dz_dead", label="Dead tree (tank snag)", graph=g_dead, bark=stock("beech", "#d8d4cc"), slots={}),
]

# Trees of the Sri Lankan Lowlands example that grow here too
LOWLAND_TREES = ["sl_kumbuk", "sl_kohomba", "sl_ehela"]


def build_all(project_dir, only=None, progress=print):
    """Render, save and build every tree into the project; returns {name: forest items}."""
    out = {}
    for spec in TREES:
        if only and spec["name"] not in only:
            continue
        tree = slt.make_tree(project_dir, spec)
        out[spec["name"]] = library.build_tree(project_dir, tree)
        if progress:
            progress(f"    {spec['name']}: {spec['label']}, {len(out[spec['name']])} variants")
    lowland = [n for n in LOWLAND_TREES if not only or n in only]
    if lowland:
        out.update(slt.build_all(project_dir, only=lowland, progress=progress))
    return out
