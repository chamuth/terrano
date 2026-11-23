"""
Builds the example projects in this folder.

Each example is a normal Terrano project folder (<Name>/<Name>.terrano) that opens with
File > Open, plus a top-down preview.png rendered from the same pipeline.

    python examples/build_examples.py            # from the repo root
    python examples/build_examples.py --no-cuda  # force the CPU backend

Re-run it after changing the examples below (or when node defaults change) to refresh them.
"""
import json
import os
import sys
import time

if "--no-cuda" in sys.argv:
    os.environ["TERRANO_NO_CUDA"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from src.core.backend import xp, to_cpu  # noqa: E402
from src.core.scene import TerrainEntity, GeneratorEntity, FilterEntity, MaskEntity, EntityType  # noqa: E402
from src.core.serializer import SceneSerializer  # noqa: E402
from src.core.road_entity import RoadNetworkEntity  # noqa: E402
from src.core.foliage_entity import FoliageEntity  # noqa: E402
from src.core.ground_cover_entity import GroundCoverEntity, LAYER_FIELDS  # noqa: E402
from src.core.water_entity import WaterEntity  # noqa: E402
from src.core.roadside_entity import RoadsideEntity  # noqa: E402
from src.core.settlement_entity import SettlementEntity  # noqa: E402
from src.core.buildings_entity import BuildingsEntity  # noqa: E402
from src.core.preview import render_preview, enabled_entities  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def setp(entity, **props):
    """Set properties by name (underscores -> spaces is NOT applied; use the dict form for names)."""
    for k, v in props.items():
        if k not in entity.properties:
            raise KeyError(f"{type(entity).__name__} has no property '{k}'")
        entity.set_property(k, v)
    return entity


def P(entity, props):
    return setp(entity, **props)


def named(entity, name):
    entity.name = name
    return entity


def gen(name, props):
    g = GeneratorEntity("Generator")
    if "Type" in props:  # set the type first: it re-labels and toggles fields
        g.set_property("Type", props["Type"])
    P(g, {k: v for k, v in props.items() if k != "Type"})
    return named(g, name)


def flt(name, props):
    f = FilterEntity("Filter")
    if "Type" in props:
        f.set_property("Type", props["Type"])
    P(f, {k: v for k, v in props.items() if k != "Type"})
    return named(f, name)


def mask(name, props, children=()):
    m = MaskEntity("Mask")
    if "Type" in props:
        m.set_property("Type", props["Type"])
    P(m, {k: v for k, v in props.items() if k != "Type"})
    for c in children:
        m.add_child(c)
    return named(m, name)


def terrain(size, resolution="512", base=0.0):
    root = TerrainEntity()
    return P(root, {"Size": float(size), "Resolution": resolution, "Base Height": base})


# ---------------------------------------------------------------------------
# Examples
# ---------------------------------------------------------------------------

EXAMPLES = []


def example(title, blurb, tips):
    def deco(fn):
        EXAMPLES.append((fn.__name__, title, blurb, tips, fn))
        return fn
    return deco


@example("Rolling Hills (basics)",
         "The smallest useful stack: two noise layers added together and a smoothing pass. "
         "Start here to learn how generator layers combine.",
         ["Select a generator and change Scale/Amplitude to see each layer's role.",
          "Generators run top to bottom; Operation decides how each combines with the result so far.",
          "Disable the Smooth filter to compare."])
def Rolling_Hills():
    root = terrain(2000)
    root.add_child(gen("Broad Hills", {"Type": "Perlin Noise", "Scale": 700.0, "Amplitude": 60.0, "Octaves": 4,
                                       "Seed": 7}))
    root.add_child(gen("Detail", {"Type": "Simplex Noise", "Scale": 220.0, "Amplitude": 4.0, "Octaves": 4,
                                  "Seed": 21}))
    root.add_child(flt("Smooth", {"Type": "Smooth", "Smooth Sigma": 2.5}))
    return root


@example("Alpine Lakes",
         "Ridged mountains with hydraulic and thermal erosion, deep glacial-style lakes and rivers, a conifer "
         "forest that stops at the treeline, rock painted on cliffs, and boulder fields and scree below "
         "the cliffs and above the trees.",
         ["Water comes before Foliage, so trees keep out of rivers and lakes (Water Clearance).",
          "Foliage > Treeline (Height %) and each tier's Treeline Effect shape the tree line.",
          "Foliage > Rocks: Min Slope, Cliff Reach and Clustering decide where boulders and stones pile up.",
          "Ground Cover layer 7 paints rocky dirt on the Erosion's talus debris (Erosion Map: Debris), "
          "layer 8 rock on cliffs by slope; layer 3's dry grass grows only on sun-facing slopes (Aspect)."])
def Alpine_Lakes():
    root = terrain(4000)
    root.add_child(gen("Massif", {"Type": "Perlin Noise", "Scale": 1000.0, "Amplitude": 140.0, "Octaves": 3,
                                  "Seed": 313}))
    root.add_child(gen("Ridges", {"Type": "Perlin Noise", "Perlin Style": "Ridged", "Scale": 600.0,
                                  "Amplitude": 170.0, "Octaves": 6, "Persistence": 0.5, "Seed": 314}))
    root.add_child(flt("Erosion", {"Type": "Erosion", "Valley Strength": 1.2, "Talus Angle": 38.0,
                                   "Debris Depth": 6.0}))
    root.add_child(P(named(WaterEntity(), "Rivers & Lakes"),
                     {"Min Catchment (km2)": 0.6, "Max Width": 30.0, "Lake Min Area (ha)": 8.0,
                      "Lake Min Depth": 6.0}))
    root.add_child(P(named(FoliageEntity(), "Conifer Forest"),
                     {"Forest Coverage %": 55.0, "Patch Scale": 500.0, "Treeline (Height %)": 70.0,
                      "Treeline Fade %": 8.0, "Moisture Influence": 0.7,
                      "Rocks Density /ha": 50.0, "Rocks Min Slope": 18.0, "Rocks Boulder %": 25.0}))
    gc = named(GroundCoverEntity().ensure_layers(), "Alpine Ground")
    P(gc, {"L7 Erosion Map": "Debris", "L7 Erosion Min": 0.3, "L7 Slope Min": 0.0,      # scree aprons
           "L3 Aspect": "Sun-facing Slopes"})
    root.add_child(gc)
    return root


@example("Coastal Highway",
         "Hills that fall into the sea. A Water node sets the sea level, the main road network routes "
         "around the bays (Water Crossing Cost), and guardrails appear where the road runs above the "
         "drop to the shore. Ground cover paints a dirt shoreline with the Water filter.",
         ["Water > Sea Level decides the coastline; BeamNG gets a WaterPlane at that height.",
          "Road Network > Water Crossing Cost: lower it to let roads bridge across inlets.",
          "Roadside > Guardrail Min Drop controls how much drop earns a guardrail."])
def Coastal_Highway():
    root = terrain(4000)
    root.add_child(gen("Land Tilt", {"Type": "Pattern", "Pattern Type": "Linear Ramp", "Pattern Direction": 90.0,
                                     "Amplitude": 320.0}))
    root.add_child(gen("Coastal Hills", {"Type": "Perlin Noise", "Scale": 500.0, "Amplitude": 45.0, "Seed": 1203}))
    root.add_child(gen("Rocks", {"Type": "Simplex Noise", "Scale": 90.0, "Amplitude": 4.0, "Seed": 9}))
    sea = P(named(WaterEntity(), "Sea"),
            {"Sea": True, "Min Catchment (km2)": 1.0, "Lakes": False})
    # Pick the sea level so roughly 30% of the map is sea (the project stores the number)
    hm, _ = root.process(xp.zeros((256, 256), xp.float32), terrain_size=4000.0, input_version="PROBE")
    sea.set_property("Sea Level", float(np.round(np.percentile(np.asarray(to_cpu(hm)), 30))))
    root.add_child(sea)
    root.add_child(P(named(RoadNetworkEntity(), "Coast Roads"),
                     {"A Count": 4, "A Through Roads": 2, "B Count": 6, "C Count": 4, "Seed": 5,
                      "Water Crossing Cost": 60.0}))
    root.add_child(P(named(FoliageEntity(), "Coastal Scrub"),
                     {"Forest Coverage %": 25.0, "Patch Scale": 350.0, "Shrubs Density /ha": 500.0,
                      # scattered trees, shrubs and rocks over the open hills, not only in the forest
                      "Canopy Habitat": "Forest + Edge", "Small Trees Habitat": "Anywhere",
                      "Shrubs Habitat": "Anywhere", "Clutter Habitat": "Anywhere",
                      "Rocks Habitat": "Anywhere", "Rocks Density /ha": 1250.0,
                      # big weathered coastal boulders (west_coast_usa)
                      "Rocks Boulder Types": "eca_rock_big_narrow, eca_rock_big_wide, eca_rock_medium_1, "
                                             "eca_rock_medium_2"}))
    gc = named(GroundCoverEntity().ensure_layers(), "Coast Ground")
    P(gc, {"L5 Water": "Shore", "L5 Road Distance Max": 0.0, "L5 Material": "BeachSand",
           "L5 Preview Color": "#c8b27a", "Shore Width": 12.0, "L5 Grass": ""})
    root.add_child(gc)
    root.add_child(P(named(RoadsideEntity(), "Roadside"),
                     {"Guardrail Min Drop": 1.5, "Speed Signs Enabled": False}))
    return root


@example("Forest Rally Stage",
         "Twisty back roads and trails through dense, patchy woodland: a playground for rally stages. "
         "Few main roads, many B/C roads with steep grades, curve warning signs and wooden poles.",
         ["B and C roads have higher Max Grade % and low Straightness, so they twist and climb.",
          "Roadside > Curve Sign Warn Radius sets how tight a bend must be to get a sign.",
          "Foliage > Road Clearance keeps trees off the verges; lower it for a tighter tunnel of trees."])
def Forest_Rally_Stage():
    root = terrain(3000)
    root.add_child(gen("Hills", {"Type": "Perlin Noise", "Scale": 500.0, "Amplitude": 90.0, "Seed": 77}))
    root.add_child(gen("Ridges", {"Type": "Perlin Noise", "Perlin Style": "Ridged", "Scale": 250.0,
                                  "Amplitude": 25.0, "Seed": 78}))
    root.add_child(flt("Soften", {"Type": "Smooth", "Smooth Sigma": 1.2}))
    root.add_child(P(named(WaterEntity(), "Creeks"),
                     {"Min Catchment (km2)": 0.6, "Max Width": 12.0, "Lakes": False}))
    root.add_child(P(named(RoadNetworkEntity(), "Stage Roads"),
                     {"A Count": 2, "A Through Roads": 1, "B Count": 10, "C Count": 14, "Seed": 11,
                      "B Max Grade %": 12.0, "B Straightness": 0.3, "C Max Grade %": 20.0,
                      "C Straightness": 0.1}))
    root.add_child(P(named(FoliageEntity(), "Dense Woods"),
                     {"Forest Coverage %": 70.0, "Patch Scale": 250.0, "Road Clearance": 1.5,
                      "Canopy Density /ha": 350.0}))
    root.add_child(named(GroundCoverEntity().ensure_layers(), "Woodland Floor"))
    root.add_child(P(named(RoadsideEntity(), "Stage Furniture"),
                     {"Curve Sign Classes": "A,B,C", "Curve Sign Warn Radius": 70.0, "Guardrail Classes": "A",
                      "Pole Classes": "A,B"}))
    return root


# Granite-looking rocks of four official families (east_coast_usa, template, automation_test_track and
# johnson_valley): grey and tan, rounded and jagged, so neighbouring rocks rarely repeat.
GRANITE_BOULDERS = ("eca_rock_big_narrow, eca_rock_big_wide, eca_rock_medium_1, eca_rock_medium_2, "
                    "pac_rock_large_1, pac_rock_large_2, pac_rock_large_3, pac_rock_large_4, pac_rock_medium_1, "
                    "pac_rock_medium_2, pac_rock_medium_3, pac_rock_medium_flat, rocks_nz_jagged_big_narrow, "
                    "rocks_nz_jagged_big_wide, rocks_nz_jagged_medium_1, rocks_nz_jagged_medium_2, "
                    "rocks_nz_jagged_sep_medium, rocks_nz_jagged_sep_flat, desert_rocks_large_02, "
                    "desert_rocks_large_05, desert_rocks_large_07, desert_rocks_medium_01, desert_rocks_medium_03, "
                    "desert_rocks_medium_05")
GRANITE_STONES = ("eca_rock_small, eca_rock_small_2, eca_rock_small_3, eca_rock_small_4, eca_rock_small_5, "
                  "pac_rock_small_1, pac_rock_small_2, pac_rock_small_3, pac_rock_small_4, pac_rock_small_5, "
                  "rocks_nz_jagged_small, rocks_nz_jagged_small_2, rocks_nz_jagged_small_3, rocks_nz_jagged_small_4, "
                  "rocks_nz_jagged_small_5, desert_rocks_small_01, desert_rocks_small_03, desert_rocks_small_05, "
                  "desert_rocks_small_07, desert_rocks_small_09")
TRAIL_STONES = ("eca_rock_small, eca_rock_small_2, eca_rock_small_3, eca_rock_small_4, pac_rock_small_1, "
                "pac_rock_small_2, pac_rock_small_4, rocks_nz_jagged_small, rocks_nz_jagged_small_2, "
                "rocks_nz_jagged_small_3, desert_rocks_small_01, desert_rocks_small_03, desert_rocks_small_05, "
                "desert_rocks_small_07, rocks_nz_jagged_small, rocks_nz_jagged_small_3, desert_rocks_small_05")


@example("Rock Crawl Trails (4x4)",
         "A small, rugged granite basin crossed by off-road trails you can only crawl up in low range "
         "4WD. The trails are allowed grades up to 50%, follow the ground with almost no earthworks "
         "(no smoothing, no camber, at most 1.2 m of cut or fill), and cross the creeks on low fills "
         "instead of bridges. Rock steps and embedded boulders are added after the roads are carved, so "
         "the trail surface gets ledges and humps too, and clustered rock gardens sit right on the "
         "trails. Stretches of the trails turn into rutted, waterlogged mud holes. A gravel track leads "
         "in; tight pines and boulder piles line the trails.",
         ["Road Network > C Max Grade % and C Straightness set how steeply and directly the trails attack "
          "the slopes; C Profile Smoothing 0 keeps every bump of the ground.",
          "Earthworks > Max Cut/Fill is low, so trails ride over the terrain instead of cutting benches "
          "into it; raise it for easier trails.",
          "Rock Steps and Embedded Boulders come after the Road Network: they roughen the trail surfaces "
          "too. Their Amplitude is the difficulty knob (disable them for a gentle 4x4 track).",
          "The map is 1.5 km at 1024 (1.47 m terrain squares), fine enough for BeamNG to keep the rock "
          "steps: the export runs at the same resolution, so the trails aren't re-carved smooth.",
          "On the Trails is a Mask of the trails' surfaces (Feature Type: C Road Surface). The Trail Rocks "
          "node inside it has Avoid Roads off, so its rock gardens land on the trails as obstacles; "
          "Rocks Density /ha and Clustering set how many and how bunched up.",
          "Foliage > Road Clearance is 0.3 m: pines and boulders sit right at the trail edge.",
          "Variety: Pines & Boulders picks species by the ground under each tree (Types by Material): Douglas "
          "firs, Scots pines and aspens on forest_floor, radiata pines and junipers on the dry sun-facing "
          "Grass3, ancient junipers and weathered pines on RockyDirt and rock. Rocks mix four granite-like "
          "families (eca, pac, NZ jagged, desert) with wide scale ranges; all are official game content.",
          "Mud holes: Trails > C Mud % turns a quarter of every trail into rutted mud wallows (sections of "
          "about C Mud Length, preferring dips and flatter ground) on the same road: the trail runs into "
          "them over 8 m. C Rut Depth sets the ruts (holes reach twice that, left and right independently). "
          "They are painted with the Mud terrain material (BeamNG's MUD ground model: wheels sink and slip) "
          "and get mud, rut and muddy-water decals (the Mud group); C Mud Puddles /km scatters more puddles "
          "along the dry trail.",
          "Outside the Mud and Not in the Mud are inverted Mud Sections masks: the rock noise and the trail "
          "rocks stay out of the mud holes. Away from the Creeks (an inverted Water mask) keeps the rock "
          "noise off the creek beds and banks: terrain changed after a Water node no longer matches the "
          "river surfaces, which then sink under ground or float."])
def Rock_Crawl_Trails():
    root = terrain(1500, resolution="1024")
    root.add_child(gen("Granite Domes", {"Type": "Perlin Noise", "Perlin Style": "Billowy", "Scale": 450.0,
                                         "Amplitude": 55.0, "Octaves": 4, "Seed": 4404}))
    root.add_child(gen("Ridges", {"Type": "Perlin Noise", "Perlin Style": "Ridged", "Scale": 220.0,
                                  "Amplitude": 20.0, "Octaves": 5, "Seed": 4405}))
    root.add_child(flt("Erosion", {"Type": "Erosion", "Valley Strength": 1.0, "Talus Angle": 42.0,
                                   "Debris Depth": 3.0}))
    root.add_child(P(named(WaterEntity(), "Creeks"),
                     {"Min Catchment (km2)": 0.12, "Max Width": 6.0, "Lakes": False}))
    root.add_child(P(named(RoadNetworkEntity(), "Trails"),
                     {"Seed": 9, "Routing Resolution": "512", "Bridges": False, "Water Crossing Cost": 2.0,
                      "Max Cut/Fill": 1.2, "Camber %": 0.0, "Max Earthwork Width": 8.0,
                      "Cut Slope": 1.5, "Fill Slope": 1.0,
                      "A Enabled": False,
                      # gravel access tracks into the basin
                      "B Count": 2, "B Width": 4.5, "B Shoulder": 0.3, "B Max Grade %": 18.0,
                      "B Straightness": 0.3, "B Profile Smoothing": 10.0, "B Ditch Depth": 0.0,
                      "B Unpaved": True, "B Decal Material": "m_dirt_variation_04_east_coast_usa",
                      "B Overlay Material": "dirt_tiretracks", "B Grass Edge Material": "dirt_road_edge_grassy_d",
                      "B Dirt Edge Material": "", "B Edge Decal Width": 1.2, "B Terrain Material": "Dirt",
                      "B Lanes": 0, "B Centre Line": "None", "B Edge Lines": False, "B Speed Limit": 30.0,
                      # crawler trails: steep, direct, following the ground
                      "C Count": 24, "C Width": 3.2, "C Width Variation %": 15.0, "C Shoulder": 0.0,
                      "C Max Grade %": 50.0, "C Straightness": 0.0, "C Profile Smoothing": 0.0,
                      "C Speed Limit": 10.0, "C Wear": 2.0,
                      # mud holes: a quarter of each trail turns into rutted mud wallows (MUD ground model)
                      "C Mud %": 25.0, "C Mud Length": 45.0, "C Rut Depth": 0.55, "C Mud Puddles /km": 6.0,
                      "Puddles /km": 12.0}))
    # Rock steps and embedded boulders, after the carving so they roughen the trail surfaces too; not in
    # the mud holes (an inverted mask of the trails' mud sections: soft, so the rock fades into the mud)
    # and not on the creek beds and banks (noise there buries the rivers or leaves them floating)
    root.add_child(mask("Outside the Mud", {"Type": "Feature", "Feature Type": "Mud Sections", "Invert": True}, [
        mask("Away from the Creeks", {"Type": "Feature", "Feature Type": "Water", "Invert": True}, [
            gen("Rock Steps", {"Type": "Perlin Noise", "Perlin Style": "Ridged", "Scale": 22.0,
                               "Amplitude": 1.1, "Octaves": 2, "Seed": 77}),
            gen("Embedded Boulders", {"Type": "Voronoi", "Voronoi Scale": 11.0, "Invert Voronoi": True,
                                      "Amplitude": 0.8, "Seed": 78})])]))
    # Rock gardens on the trails only: a rocks-only Foliage node that doesn't avoid roads, under a mask
    # of the trails' carved surfaces (clustered: rocky stretches, then clean dirt)
    rocks = P(named(FoliageEntity(), "Trail Rocks"),
              {"Seed": 21, "Avoid Roads": False, "Canopy Enabled": False, "Small Trees Enabled": False,
               "Shrubs Enabled": False, "Clutter Enabled": False,
               "Rocks Habitat": "Anywhere", "Rocks Density /ha": 700.0, "Rocks Spacing": 1.4,
               "Rocks Boulder %": 0.0, "Rocks Min Slope": 0.0, "Rocks Scatter %": 25.0,
               "Rocks Cluster Scale": 30.0, "Rocks Clustering": 0.8,
               "Rocks Sink %": 30.0,
               "Rocks Scale Min": 0.7, "Rocks Scale Max": 1.5, "Rocks Align to Slope": 0.5,
               # 0.4-1.2 m stones of four granite families, extra low flat ones (ledges)
               "Rocks Item Types": TRAIL_STONES})
    # ... but not in the mud holes (a nested, inverted mask of the trails' mud sections)
    no_mud = mask("Not in the Mud", {"Type": "Feature", "Feature Type": "Mud Sections", "Invert": True}, [rocks])
    root.add_child(mask("On the Trails", {"Type": "Feature", "Feature Type": "C Road Surface"}, [no_mud]))
    root.add_child(P(named(FoliageEntity(), "Pines & Boulders"),
                     {"Forest Coverage %": 45.0, "Patch Scale": 180.0, "Road Clearance": 0.3,
                      "Canopy Density /ha": 160.0, "Canopy Max Slope": 45.0,
                      # species by ground: firs and Scots pines in the forest, radiata pines and junipers
                      # on dry sun-facing slopes, ancient junipers and weathered pines on the rock
                      "Canopy Scale Min": 0.7, "Canopy Scale Max": 1.3,
                      "Canopy Item Types": "tree_douglasfir_large_a, tree_douglasfir_large_b, tree_douglasfir_large_c, "
                                           "tree_douglasfir_large_d, scots_pine_tree, pine_radiata_large, "
                                           "pine_radiata_forest, pine_radiata_weathered",
                      "Canopy Types by Material":
                          "forest_floor: tree_douglasfir_large_a, tree_douglasfir_large_b, tree_douglasfir_large_c, "
                          "tree_douglasfir_large_d, tree_douglasfir_group, scots_pine_tree, scots_pine_tree; "
                          "Grass3: pine_radiata_large, pine_radiata_forest, scots_pine_tree, pine_radiata_weathered; "
                          "RockyDirt: pine_radiata_weathered, scots_pine_tree, pine_radiata_large; "
                          "rock: pine_radiata_weathered, pine_radiata_weathered, scots_pine_tree",
                      "Small Trees Scale Min": 0.6, "Small Trees Scale Max": 1.25,
                      "Small Trees Item Types": "tree_douglasfir_small_a, tree_douglasfir_small_b, "
                                                "tree_douglasfir_small_c, tree_douglasfir_small_d, pine_radiata_small, "
                                                "scots_pine_filler, Juniper_tree_01, Juniper_tree_03, tree_aspen_small_a",
                      "Small Trees Types by Material":
                          "forest_floor: tree_douglasfir_small_a, tree_douglasfir_small_b, tree_douglasfir_small_c, "
                          "tree_douglasfir_small_d, scots_pine_filler, tree_aspen_small_a, tree_aspen_large_a; "
                          "Grass3: Juniper_tree_01, Juniper_tree_03, pine_radiata_small, Juniper_tree_02; "
                          "RockyDirt: Juniper_tree_03, Juniper_ancient_01, pine_radiata_small, Juniper_tree_04; "
                          "rock: Juniper_ancient_01, Juniper_ancient_01, Juniper_tree_01",
                      "Shrubs Scale Min": 0.5, "Shrubs Scale Max": 1.4,
                      "Shrubs Item Types": "tree_douglasfir_bush_a, tree_douglasfir_bush_b, Juniper_bush_large_01, "
                                           "Juniper_bush_medium_01, Juniper_bush_small_01, Juniper_bush_small_02, "
                                           "Juniper_bush_large_dry_01, Juniper_bush_small_dry_01, scraggly_bush, "
                                           "shrub_a, shrub_e, tree_beech_bush_a",
                      "Shrubs Types by Material":
                          "forest_floor: tree_douglasfir_bush_a, tree_douglasfir_bush_b, tree_beech_bush_a, "
                          "tree_beech_bush_c, Juniper_bush_medium_01, scraggly_bush; "
                          "rock: Juniper_bush_small_dry_01, Juniper_bush_small_dry_02, Juniper_bush_large_dry_01, "
                          "Juniper_bush_small_01",
                      "Clutter Scale Min": 0.6, "Clutter Scale Max": 1.5,
                      "Clutter Item Types": "lush_ferns_01_a, lush_ferns_02_a, grassclump_large, fir_dead_branches, "
                                            "Juniper_dead_branch_01, tree_douglasfir_chopped, Juniper_bush_small_dry_03",
                      "Rocks Habitat": "Anywhere", "Rocks Density /ha": 220.0, "Rocks Boulder %": 35.0,
                      "Rocks Boulder Spacing": 8.0, "Rocks Min Slope": 12.0, "Rocks Clustering": 0.75,
                      "Rocks Cluster Scale": 40.0, "Rocks Scale Min": 0.6, "Rocks Scale Max": 1.6,
                      "Rocks Align to Slope": 0.6,
                      "Rocks Boulder Types": GRANITE_BOULDERS,
                      "Rocks Item Types": GRANITE_STONES}))
    gc = named(GroundCoverEntity().ensure_layers(), "Granite Ground")
    P(gc, {"L2 Enabled": False,                                                # no lush meadows
           "L3 Moisture Max": 0.6, "L3 Coverage %": 60.0, "L3 Aspect": "Sun-facing Slopes",
           "L7 Slope Min": 18.0, "L7 Erosion Map": "Debris", "L7 Erosion Min": 0.05,  # rocky aprons
           "L8 Slope Min": 32.0})                                              # bare granite slabs
    root.add_child(gc)
    return root


@example("Desert Mesas",
         "Flat-topped mesas from a plateau noise and the Terrace filter, sparse juniper scrub, desert "
         "boulders piled below the mesa ledges, and a dry ground palette. Shows how to repurpose the "
         "default layers for another biome.",
         ["The Terrace filter's Step Count and Smoothness shape the mesa ledges.",
          "Foliage: Canopy and Small Trees are disabled; Shrubs and Clutter use the 'Open' habitat.",
          "Foliage > Rocks uses the Johnson Valley desert rocks; Boulder % sets the share of big ones.",
          "Ground Cover: layer materials and preview colours are free to change (export-only). Layer 7 "
          "paints rocky dirt on the debris the Thermal filter piles below the ledges (Erosion Map: Debris).",
          "Shrubs prefer shaded slopes (Aspect Preference); Clutter seeds around them (Seeding)."])
def Desert_Mesas():
    root = terrain(3000)
    root.add_child(gen("Plateaus", {"Type": "Perlin Noise", "Perlin Style": "Plateau", "Scale": 700.0,
                                    "Amplitude": 120.0, "Seed": 4242}))
    root.add_child(flt("Terraces", {"Type": "Terrace", "Terrace Step Count": 6, "Terrace Smoothness": 0.15}))
    root.add_child(flt("Wind Wear", {"Type": "Thermal", "Thermal Iterations": 30, "Talus Angle": 50.0}))
    root.add_child(gen("Dunes", {"Type": "Simplex Noise", "Scale": 60.0, "Amplitude": 1.5, "Seed": 3}))
    root.add_child(P(named(RoadNetworkEntity(), "Desert Roads"),
                     {"A Count": 3, "A Through Roads": 2, "B Count": 3, "C Count": 8, "Seed": 2,
                      # Johnson Valley's desert road decals: dusty asphalt edges, sandy tracks
                      "A Dirt Edge Material": "m_asphalt_dirt_edge", "A Edge Decal Width": 1.5,
                      "B Dirt Edge Material": "m_asphalt_dirt_edge", "B Edge Decal Width": 1.5,
                      "C Decal Material": "m_dirt_variation_02_johnson_valley",
                      "C Overlay Material": "m_dirt_tiretracks_johnson_valley",
                      "Junction Dirt Material": "m_dirt_road_flows_johnson_valley"}))
    fol = named(FoliageEntity(), "Desert Scrub")
    P(fol, {"Forest Coverage %": 10.0, "Canopy Enabled": False, "Small Trees Enabled": False,
            "Shrubs Habitat": "Open", "Shrubs Density /ha": 40.0, "Shrubs Spacing": 4.0,
            "Shrubs Item Types": "Juniper_bush_small_dry_01, Juniper_bush_small_dry_02, Juniper_bush_small_dry_03, "
                                 "Juniper_bush_medium_01, Juniper_bush_large_dry_01",
            "Clutter Habitat": "Open", "Clutter Density /ha": 15.0, "Clutter Moisture Preference": -0.3,
            "Clutter Item Types": "Juniper_dead_branch_01, Juniper_bush_small_dry_01, Juniper_bush_small_02",
            "Rocks Density /ha": 40.0, "Rocks Boulder %": 30.0, "Rocks Min Slope": 15.0,
            "Rocks Boulder Spacing": 10.0, "Rocks Spacing": 2.0,
            "Rocks Boulder Types": "desert_rocks_large_02, desert_rocks_large_03, desert_rocks_large_04, "
                                   "desert_rocks_large_05, desert_rocks_large_06, desert_rocks_large_07",
            "Rocks Item Types": "desert_rocks_medium_01, desert_rocks_medium_02, desert_rocks_medium_03, "
                                "desert_rocks_small_01, desert_rocks_small_02, desert_rocks_small_03, "
                                "desert_rocks_small_04",
            "Moisture Influence": 0.2, "Shrubs Aspect Preference": -0.4})
    root.add_child(fol)
    gc = named(GroundCoverEntity().ensure_layers(), "Desert Ground")
    colors = ["#d6b98c", "#cfa77a", "#e0c79a", "#b08a5a", "#a58358", "#8a6a4a", "#b57a52", "#9c6448"]
    for i, c in enumerate(colors, start=1):
        gc.set_property(f"L{i} Preview Color", c)
    P(gc, {"L1 Material": "dirt_loose_dusty", "L2 Material": "dirt_loose", "L3 Material": "gravel",
           "L4 Enabled": False, "L6 Enabled": False, "L7 Material": "RockyDirt", "L8 Material": "rock",
           # sparse dry desert plants (Utah / Johnson Valley GroundCover presets)
           "L1 Grass": "utah/Dry_grass_clump", "L1 Grass Density": 0.5, "L2 Grass": "utah/Weed",
           "L2 Grass Density": 0.5, "L3 Grass": "", "L7 Grass": "johnson_valley/dirt_bush_dry",
           # debris aprons below the mesa ledges (Wind Wear's talus)
           "L7 Erosion Map": "Debris", "L7 Erosion Min": 0.05, "L7 Slope Min": 0.0})
    root.add_child(gc)
    root.add_child(P(named(RoadsideEntity(), "Roadside"), {"Junction Lamps Enabled": False}))
    return root


@example("Badlands Strata",
         "Layered sedimentary badlands, built with the techniques of Houdini's strata and slump and Gaea's "
         "selective erosion: tilted rock layers, of which the hard ones resist erosion and stand as ledges, "
         "rain that falls mostly on the windward slopes, alluvial fans where the gullies reach the plain, "
         "sediment slumped into the gaps between the channels, and a flow warp that feathers the channels.",
         ["Strata > Dip / Dip Azimuth tilt the layers; Hard Fraction and Strata Contrast set how many ledges "
          "form and how sharp they are.",
          "Erosion > Rock & Rain: Hardness Source 'Preceding Strata' makes the hard bands erode less; try "
          "Rain Source 'Windward' with another Wind Azimuth.",
          "Erosion > Valleys: Base Level % stops the valleys at the plain and fills basins below it; "
          "Inhibition builds the fans.",
          "Ground Cover: the 'Ledges' layer paints rock where Strata Hardness is high, 'Fans' gravel on the "
          "deposition. Select a layer and press Solo to see where it paints."])
def Badlands_Strata():
    root = terrain(3000)
    root.add_child(gen("Uplands", {"Type": "Perlin Noise", "Scale": 900.0, "Amplitude": 160.0, "Octaves": 4,
                                   "Seed": 808}))
    root.add_child(gen("Buttes", {"Type": "Perlin Noise", "Perlin Style": "Ridged", "Scale": 450.0,
                                  "Amplitude": 70.0, "Octaves": 5, "Seed": 809}))
    root.add_child(flt("Strata", {"Type": "Strata", "Strata Thickness": 14.0, "Dip": 6.0, "Dip Azimuth": 140.0,
                                  "Hard Fraction": 0.4, "Strata Contrast": 0.8, "Strata Min Slope": 10.0}))
    root.add_child(flt("Erosion", {"Type": "Erosion", "Valley Strength": 1.4, "Hardness Source": "Preceding Strata",
                                   "Hardness Influence": 0.8, "Rain Source": "Windward", "Rain Contrast": 0.6,
                                   "Wind Azimuth": 240.0, "Base Level %": 12.0, "Inhibition": 0.5,
                                   "Talus Angle": 42.0}))
    root.add_child(flt("Slump", {"Type": "Slump", "Repose Angle": 34.0, "Entrainment": 0.3,
                                 "Slump Iterations": 6}))
    root.add_child(flt("Flow Warp", {"Type": "Flow Warp", "Warp Distance": 18.0, "Feature Size": 25.0}))
    gc = named(GroundCoverEntity(), "Badlands Ground")
    P(gc, {"L1 Material": "dirt_loose_dusty", "L1 Preview Color": "#c9a57c", "L1 Grass": "utah/Dry_grass_clump",
           "L1 Grass Density": 0.4, "Underwater Bed": False})
    fans = gc.add_layer(name="Fans")
    P(gc, {f"L{fans} Material": "gravel", f"L{fans} Preview Color": "#b8a184", f"L{fans} Grass": "",
           f"L{fans} Coverage %": 100.0, f"L{fans} Erosion Map": "Deposition", f"L{fans} Erosion Min": 0.15})
    ledges = gc.add_layer(name="Ledges")
    P(gc, {f"L{ledges} Material": "rock", f"L{ledges} Preview Color": "#9a6d50", f"L{ledges} Grass": "",
           f"L{ledges} Coverage %": 100.0, f"L{ledges} Erosion Map": "Strata Hardness",
           f"L{ledges} Erosion Min": 0.6, f"L{ledges} Slope Min": 25.0})
    root.add_child(gc)
    return root


@example("Masked Biomes",
         "Masks scope nodes to part of the map. A height mask splits lowland broadleaf forest from "
         "highland conifers, and a circular mask adds a volcano-like peak only in the middle.",
         ["Nodes inside a Mask only affect the masked area (soft edges blend).",
          "Feature masks (Height / Slope / Curvature) follow the terrain above them in the stack.",
          "Each Foliage node has its own tiers and item types, so biomes can use different trees.",
          "Ground Cover layer 6 paints mud on the silt the Erosion deposits in the valleys "
          "(Erosion Map: Deposition)."])
def Masked_Biomes():
    root = terrain(3000)
    root.add_child(gen("Base Hills", {"Type": "Perlin Noise", "Scale": 650.0, "Amplitude": 80.0, "Seed": 1001}))
    # A cone inside a soft circular mask: +140 m at the centre, falling to 0 at the mask edge
    # (the Radial pattern is the distance from the centre, 0..~0.7 across the map; the mask
    # radius is 700/3000 = 0.233, so 600 * 0.233 = 140)
    root.add_child(mask("Central Peak", {"Type": "Primitive", "Primitive Shape": "Circle", "Size": 1400.0,
                                         "Blur": 100.0},
                        [gen("Peak Height", {"Type": "Constant", "Height Offset": 140.0}),
                         gen("Peak Cone", {"Type": "Pattern", "Pattern Type": "Radial", "Amplitude": 600.0,
                                           "Operation": "Subtract"})]))
    root.add_child(flt("Erosion", {"Type": "Erosion", "Valley Strength": 0.8}))
    root.add_child(P(named(WaterEntity(), "Water"), {"Min Catchment (km2)": 1.0, "Lake Min Area (ha)": 6.0,
                                                     "Lake Min Depth": 4.0}))
    lowland = P(named(FoliageEntity(), "Broadleaf"),
                {"Forest Coverage %": 60.0, "Seed": 3,
                 "Canopy Item Types": "tree_beech_large_b, tree_beech_large_c, tree_oak_large_b, tree_oak_large_c",
                 "Small Trees Item Types": "tree_beech_small_b, tree_beech_small_c, tree_oak_sml_b"})
    highland = P(named(FoliageEntity(), "Conifers"), {"Forest Coverage %": 45.0, "Seed": 4,
                                                       "Treeline (Height %)": 90.0})
    root.add_child(mask("Lowlands", {"Type": "Feature", "Feature Type": "Height", "Min Val": -1000.0,
                                     "Max Val": 60.0, "Ramp": 0.3}, [lowland]))
    root.add_child(mask("Highlands", {"Type": "Feature", "Feature Type": "Height", "Min Val": 60.0,
                                      "Max Val": 1000.0, "Ramp": 0.3}, [highland]))
    gc = named(GroundCoverEntity().ensure_layers(), "Ground")
    P(gc, {"L6 Erosion Map": "Deposition", "L6 Erosion Min": 0.45, "L6 Moisture Min": 0.0,   # silt flats
           "L6 Curvature": "Any"})
    root.add_child(gc)
    return root


@example("Lake District (full BeamNG pipeline)",
         "Everything together, ready for File > Create BeamNG Level: lakes, rivers and swamps, a road "
         "network that bridges water, forests, painted ground cover, and roadside guardrails, poles, signs "
         "and lamps. Use it as a template for a complete drivable level.",
         ["Order matters: Water -> Roads -> Foliage -> Ground Cover -> Roadside.",
          "Bridges appear in cyan on the road overlay; Road Network > Bridges controls them.",
          "Each road gets its own width within the class's Width Variation %. In BeamNG, roads get edge "
          "blends (grass or dirt from the ground beside them), wear overlays, and dirt tracked onto the "
          "asphalt where trails join.",
          "Ground Cover: rocky dirt where the Erosion wore the soil away (layer 7, Erosion Map: Wear), dry "
          "grass on sun-facing slopes (layer 3, Aspect), and leaves, mud and gravel decals per layer.",
          "File > Create BeamNG Level builds a complete level from it; asset fields use official game "
          "content, so it loads with no extra mods."])
def Lake_District():
    root = terrain(4000, resolution="1024")
    root.add_child(gen("Hills", {"Type": "Perlin Noise", "Scale": 800.0, "Amplitude": 110.0, "Seed": 2024}))
    root.add_child(gen("Basins", {"Type": "Voronoi", "Voronoi Scale": 450.0, "Amplitude": 35.0, "Seed": 8,
                                  "Operation": "Subtract"}))
    root.add_child(gen("Detail", {"Type": "Simplex Noise", "Scale": 150.0, "Amplitude": 6.0, "Seed": 99}))
    root.add_child(flt("Erosion", {"Type": "Erosion"}))
    root.add_child(P(named(WaterEntity(), "Lakes & Rivers"),
                     {"Min Catchment (km2)": 0.8, "Lake Min Area (ha)": 2.0, "Lake Deepen": 3.0,
                      "Swamps": True, "Swamp Wetness": 0.7, "Swamp Max Slope": 3.0, "Swamp Coverage %": 30.0}))
    root.add_child(P(named(RoadNetworkEntity(), "Roads"),
                     {"A Count": 4, "A Through Roads": 2, "B Count": 8, "C Count": 8, "Seed": 3,
                      "Water Crossing Cost": 15.0, "Bridge Max Span": 300.0, "A Centre Line": "Dashed",
                      "Junction Dirt Material": "road_dirt_tracks", "Junction Dirt Length": 10.0,
                      "Cracks /km": 102.8, "Potholes /km": 15.0}))
    root.add_child(P(named(FoliageEntity(), "Forests"),
                     {"Forest Coverage %": 50.0, "Patch Scale": 400.0, "Moisture Influence": 0.6}))
    gc = named(GroundCoverEntity().ensure_layers(), "Ground Cover")
    P(gc, {"L6 Water": "Shore", "L6 Moisture Min": 0.5, "L6 Curvature": "Any", "Shore Width": 6.0,
           "L7 Erosion Map": "Wear", "L7 Erosion Min": 0.45, "L7 Slope Min": 20.0,
           "L3 Aspect": "Sun-facing Slopes"})
    root.add_child(gc)
    root.add_child(P(named(RoadsideEntity(), "Roadside"), {"Guardrail Height Offset": -0.05}))
    return root


@example("Rural County (settlements)",
         "A river valley settled the way roads grow: one town by the river, villages a few km out, hamlets "
         "and farmsteads around them, an industrial yard, and fuel stations by the town gates and along the "
         "main roads. Settlement nodes come before the Road Network, which only connects them (plus two "
         "through roads off the map); the Buildings node after it fills the lots along the carved streets "
         "with east_coast_usa houses, shops, a church, farms and gas stations, each lot a BeamNG prefab.",
         ["Select Towns and change Pattern (Grid / Crossroads / Linear) or Radius: the roads follow.",
          "Swap the Houses slot for your own lot templates, prefabs or single models (Asset Browser > Lot "
          "Templates / Prefabs); that re-places the buildings without re-routing a road.",
          "Place Sites on a Settlement node to put a village exactly where you want it.",
          "Farmland is a Mask feature: the Fields ground cover paints crops only on the farms' fields.",
          "Look at it in the Real view, or File > Create BeamNG Level to drive through it."])
def Rural_County():
    root = terrain(4000, resolution="1024")
    root.add_child(gen("Hills", {"Type": "Perlin Noise", "Scale": 1000.0, "Amplitude": 70.0, "Seed": 7}))
    root.add_child(gen("Detail", {"Type": "Simplex Noise", "Scale": 180.0, "Amplitude": 5.0, "Seed": 31}))
    root.add_child(flt("Erosion", {"Type": "Erosion"}))
    root.add_child(P(named(WaterEntity(), "River"), {"Min Catchment (km2)": 1.5, "Lake Min Area (ha)": 3.0}))
    for kind, props in (("Town", {"Count": 1, "Seed": 4}),
                        ("Village", {"Count": 3, "Seed": 5}),
                        ("Hamlet", {"Count": 3, "Seed": 6}),
                        ("Farmstead", {"Count": 10, "Seed": 7}),
                        ("Industrial Yard", {"Count": 1, "Seed": 8}),
                        ("Roadside Services", {})):
        s = SettlementEntity()
        s.set_property("Type", kind)
        root.add_child(P(s, props))
    root.add_child(P(named(RoadNetworkEntity(), "Roads"),
                     {"Mode": "Settlements + Manual", "A Through Roads": 2, "Seed": 5, "A Centre Line": "Dashed"}))
    root.add_child(named(BuildingsEntity(), "Buildings"))
    root.add_child(P(named(FoliageEntity(), "Woods"), {"Forest Coverage %": 35.0, "Patch Scale": 500.0}))
    root.add_child(named(GroundCoverEntity().ensure_layers(), "Ground Cover"))
    fields = named(GroundCoverEntity(), "Fields")  # one layer
    P(fields, {"L1 Material": "Grass3", "L1 Preview Color": "#d2c06a", "Underwater Bed": False,
               "L1 Grass": "italy/long_dry_grass_distant"})
    root.add_child(mask("Farmland", {"Type": "Feature", "Feature Type": "Farmland"}, [fields]))
    root.add_child(named(RoadsideEntity(), "Roadside"))
    return root


@example("Sri Lankan Lowlands (custom trees)",
         "Wet-zone lowland hills with a river, coconut groves on the low ground, village home gardens of "
         "mango, breadfruit, neem and Na trees, Kumbuk along the river banks, and flowering trees (rain tree, "
         "golden shower, yellow-flame, pink tabebuia, asoka) scattered through them. All twelve trees are "
         "made with the Tree Editor at their real dimensions (checked against reference photos) and saved in "
         "the project. Their leaf, flower and frond textures are rendered from 3D sprays at true size by "
         "`examples/plant_painter.py`, which also paints the palm bark and fruit skins. Coconuts, mangoes, "
         "breadfruit and pods are Fruit generator meshes, and the broadleaf bark reuses the game's own tree "
         "bark, tinted per species.",
         ["File > Tree Editor lists the twelve trees (sl_pol, sl_puwak, sl_na, ...): pick 'Human (1.9 m)' in "
          "the toolbar to see them at scale, select a generator, change it and press Build to update every "
          "Foliage node that names the tree.",
          "Foliage Item Types name a tree (sl_amba), which stands for all its variants (sl_amba_v0..v2).",
          "Fruits are Fruit generators (shape, length, bunch size, stalk, hang) with their own material slot; "
          "flowers are Leaf generators on their own slots: disable Racemes in Ehela to see it out of bloom.",
          "Golden shower racemes and the limp young leaves of Na, mango and asoka are leaf cards with Hang.",
          "The palms are a Trunk with Frond generators at its tip (Mode: Tip); Frond Droop hangs the "
          "leaflets from each rachis, and a second Frond generator adds the dead fronds.",
          "Kumbuk grows only on the river banks: its Foliage node sits under a Water feature mask."])
def Sri_Lankan_Lowlands():
    import sri_lankan_trees
    folder = os.path.join(HERE, "Sri_Lankan_Lowlands")
    print("    building trees")
    sri_lankan_trees.build_all(folder)
    root = terrain(2000)
    root.add_child(gen("Hills", {"Type": "Perlin Noise", "Scale": 900.0, "Amplitude": 28.0, "Seed": 1948}))
    root.add_child(gen("Detail", {"Type": "Simplex Noise", "Scale": 160.0, "Amplitude": 4.0, "Seed": 7}))
    root.add_child(flt("Erosion", {"Type": "Erosion"}))
    root.add_child(P(named(WaterEntity(), "River"), {"Min Catchment (km2)": 0.15, "Lake Min Area (ha)": 1.5}))
    root.add_child(P(named(RoadNetworkEntity(), "Roads"), {"A Count": 1, "B Count": 3, "C Count": 5, "Seed": 9}))
    root.add_child(P(named(FoliageEntity(), "Coconut Groves"),
                     {"Seed": 11, "Forest Coverage %": 45.0, "Patch Scale": 260.0,
                      "Canopy Item Types": "sl_pol", "Canopy Density /ha": 110.0, "Canopy Spacing": 6.5,
                      "Canopy Trunk Radius": 0.8, "Canopy Max Height %": 45.0, "Canopy Habitat": "Forest + Edge",
                      "Rocks Enabled": False,
                      "Small Trees Item Types": "sl_puwak, sl_ehela", "Small Trees Density /ha": 35.0,
                      "Small Trees Max Height %": 50.0}))
    root.add_child(P(named(FoliageEntity(), "Home Gardens"),
                     {"Seed": 12, "Forest Coverage %": 50.0, "Patch Scale": 320.0,
                      "Canopy Item Types": "sl_amba, sl_del, sl_kohomba, sl_na, sl_mara",
                      "Canopy Density /ha": 140.0, "Canopy Spacing": 7.0, "Canopy Min Height %": 40.0,
                      "Small Trees Item Types": "sl_asoka, sl_tabebuia, sl_kaha_mara, sl_ehela, sl_puwak",
                      "Small Trees Density /ha": 60.0, "Small Trees Min Height %": 35.0,
                      "Rocks Enabled": False}))
    banks = P(named(FoliageEntity(), "Kumbuk Banks"),
              {"Seed": 13, "Forest Coverage %": 95.0, "Canopy Item Types": "sl_kumbuk",
               "Canopy Density /ha": 60.0, "Canopy Spacing": 9.0, "Canopy Habitat": "Anywhere",
               "Small Trees Enabled": False, "Clutter Enabled": False, "Rocks Enabled": False})
    root.add_child(mask("River Banks", {"Type": "Feature", "Feature Type": "Water"}, [banks]))
    root.add_child(named(GroundCoverEntity().ensure_layers(), "Ground Cover"))
    return root


# Granite inselbergs of the dry zone (name, x, z, core diameter, falloff, height m, seed): each is a soft
# circle mask holding a raise and ridged noise for the exfoliating rock
DRY_ZONE_ROCKS = [("Elephant Rock", -650, -520, 60, 170, 75, 1), ("Gal Amuna", 820, -900, 120, 260, 140, 2),
                  ("Kota Gala", 980, 640, 40, 200, 95, 3), ("Kuda Gala", -1050, 820, 30, 150, 60, 4),
                  ("Ali Gala", 150, 1150, 20, 120, 45, 5), ("Gal Wala", -200, 150, 10, 80, 25, 6)]
# Tanks (wewa), the old irrigation reservoirs: shallow basins the Water node fills
DRY_ZONE_TANKS = [("Maha Wewa", -380, 230, 300, 160, 4.0), ("Buthawa Wewa", 520, 260, 220, 140, 3.5),
                  ("Kotiyagala Wewa", -950, -250, 160, 120, 3.0)]


def _circle(name, x, z, core, falloff, children):
    return mask(name, {"Type": "Primitive", "Primitive Shape": "Circle", "Size": float(core),
                       "Falloff": float(falloff), "X": float(x), "Y": float(z)}, children)


@example("Sri Lankan Dry Zone (safari)",
         "A dry-zone national park in the style of Yala and Wilpattu: flat scrub plains broken by granite "
         "inselbergs, old irrigation tanks with drowned trees standing in them, grassy villus (seasonal "
         "marsh pools), a river lined with Kumbuk, and red laterite jeep tracks with muddy wallows where "
         "they dip. The forest is the dry-zone mosaic: Palu, Weera, satinwood and wood apple, with neem and "
         "golden shower in the open and thorny Andara scrub on the plains. These trees are made with the "
         "Tree Editor and saved in the project; shrubs and plants come from jungle_rock_island. The 11 terrain "
         "materials are imported from photo-scanned ground textures (ambientCG, Poly Haven, Poliigon) by "
         "`examples/dry_zone_materials.py`.",
         ["The inselbergs are soft circle masks (Primitive, Falloff) holding a raise and ridged noise: move "
          "one with its X / Y, or change Size (the flat core) and Falloff (the flanks).",
          "The tanks are circle masks lowering the ground a few metres; the Water node fills them. Drowned "
          "Trees comes before the Water node (Foliage keeps clear of earlier water only), so its dead trees "
          "stand in the tanks.",
          "Jeep Tracks: the C class has no Decal Material, so the tracks show the red laterite painted "
          "under them (C Terrain Material dz_red_earth) with tyre tracks over it; C Mud % turns the dips "
          "into rutted wallows painted with dz_muddy_track.",
          "Bridges are off: the tracks cross the river and villus on low causeways.",
          "Ground Cover: the dz_* materials are under Project in the Asset Browser. Select a layer and press "
          "Solo to see where it paints: villu grass on the tank shores, leaf litter under the forest, red "
          "earth patches on the open plains, rubble and granite on the inselbergs.",
          "File > Tree Editor: dz_palu, dz_weera, dz_burutha, dz_divul, dz_andara and dz_dead, plus Kumbuk, "
          "neem and golden shower from the Sri Lankan Lowlands set."])
def Sri_Lankan_Dry_Zone():
    import dry_zone_materials
    import dry_zone_trees
    folder = os.path.join(HERE, "Sri_Lankan_Dry_Zone")
    print("    importing terrain materials")
    dry_zone_materials.import_all(folder, progress=None)
    print("    building trees")
    dry_zone_trees.build_all(folder)

    root = terrain(3000, resolution="1024")
    # Plains falling gently towards the coast (south-west), so they drain and only the tanks hold water
    root.add_child(gen("Fall to the Coast", {"Type": "Pattern", "Pattern Type": "Linear Ramp",
                                             "Pattern Direction": 225.0, "Amplitude": 22.0}))
    root.add_child(gen("Plains", {"Type": "Perlin Noise", "Scale": 900.0, "Amplitude": 7.0, "Octaves": 4,
                                  "Seed": 31}))
    for name, x, z, core, falloff, height, seed in DRY_ZONE_ROCKS:
        root.add_child(_circle(name, x, z, core, falloff, [
            gen("Dome", {"Type": "Constant", "Height Offset": float(height)}),
            gen("Exfoliation", {"Type": "Perlin Noise", "Perlin Style": "Ridged", "Scale": 90.0, "Octaves": 4,
                                "Amplitude": height * 0.18, "Seed": 900 + seed})]))
    for name, x, z, core, falloff, depth in DRY_ZONE_TANKS:
        root.add_child(_circle(name, x, z, core, falloff,
                               [gen("Tank Bed", {"Type": "Constant", "Height Offset": -depth})]))
    root.add_child(flt("Weathering", {"Type": "Thermal", "Talus Angle": 50.0}))
    root.add_child(gen("Swells", {"Type": "Simplex Noise", "Scale": 200.0, "Amplitude": 2.0, "Seed": 32}))
    root.add_child(flt("Erosion", {"Type": "Erosion", "Talus Angle": 40.0, "Sediment Fill": 0.0}))
    # Dead trees in the low, wet ground: before the Water node, so they stand in the tanks and villus
    root.add_child(P(named(FoliageEntity(), "Drowned Trees"),
                     {"Seed": 41, "Forest Coverage %": 0.0, "Canopy Item Types": "dz_dead",
                      "Canopy Habitat": "Anywhere", "Canopy Density /ha": 4.0, "Canopy Spacing": 14.0,
                      "Canopy Max Height %": 4.0, "Canopy Moisture Preference": 1.0, "Canopy Scale Min": 0.7,
                      "Canopy Scale Max": 1.2, "Small Trees Enabled": False, "Shrubs Enabled": False,
                      "Clutter Enabled": False, "Rocks Enabled": False}))
    root.add_child(P(named(WaterEntity(), "River & Tanks"),
                     {"Min Catchment (km2)": 0.5, "Lake Min Area (ha)": 3.0, "Lake Min Depth": 1.5,
                      "Max Width": 14.0, "Swamps": True, "Swamp Coverage %": 5.0, "Swamp Scale": 500.0,
                      "Lake Color": "#7a6040"}))
    red_track = {"Unpaved": True, "Decal Material": "", "Overlay Material": "dirt_tiretracks",
                 "Grass Edge Material": "dirt_road_edge_grassy_d", "Dirt Edge Material": "", "Lanes": 0,
                 "Centre Line": "None", "Edge Lines": False, "Ditch Depth": 0.0}
    roads = {"Seed": 12, "Routing Resolution": "512", "Bridges": False, "Water Crossing Cost": 12.0, "Max Cut/Fill": 1.5, "Camber %": 0.0,
             "Max Earthwork Width": 10.0, "Fill Slope": 0.8, "Mud Terrain Material": "dz_muddy_track",
             "A Enabled": False, "Puddles /km": 14.0}
    # park roads: wide orange gravel, gently graded; jeep tracks: narrow red earth following the ground
    roads.update({f"B {k}": v for k, v in red_track.items()})
    roads.update({"B Count": 2, "B Width": 5.0, "B Shoulder": 0.5, "B Max Grade %": 12.0,
                  "B Profile Smoothing": 15.0, "B Terrain Material": "dz_park_road", "B Speed Limit": 40.0})
    roads.update({f"C {k}": v for k, v in red_track.items()})
    roads.update({"C Count": 16, "C Width": 3.0, "C Shoulder": 0.2, "C Max Grade %": 20.0,
                  "C Straightness": 0.1, "C Profile Smoothing": 2.0, "C Terrain Material": "dz_red_earth",
                  "C Speed Limit": 25.0, "C Wear": 1.5, "C Mud %": 15.0, "C Mud Length": 30.0,
                  "C Rut Depth": 0.3, "C Mud Puddles /km": 5.0})
    root.add_child(P(named(RoadNetworkEntity(), "Jeep Tracks"), roads))
    # Forest mosaic: Palu-dominated patches with Weera under them, satinwood and wood apple; Andara scrub
    root.add_child(P(named(FoliageEntity(), "Dry Zone Forest"),
                     {"Seed": 42, "Forest Coverage %": 40.0, "Patch Scale": 300.0, "Road Clearance": 1.0,
                      "Water Clearance": 6.0,
                      "Canopy Item Types": "dz_palu, dz_palu, dz_palu, dz_burutha, dz_divul, sl_kohomba",
                      "Canopy Density /ha": 55.0, "Canopy Spacing": 9.0, "Canopy Scale Min": 0.75,
                      "Canopy Scale Max": 1.2,
                      "Small Trees Item Types": "dz_weera, dz_weera, dz_divul, dz_burutha",
                      "Small Trees Density /ha": 90.0, "Small Trees Scale Min": 0.6, "Small Trees Scale Max": 1.1,
                      "Shrubs Item Types": "dz_andara, tro_bush_small, tro_bush_2_small, tro_bush_huge, "
                                           "tro_tree_1_bush_large",
                      "Shrubs Density /ha": 120.0, "Shrubs Scale Min": 0.6, "Shrubs Scale Max": 1.2,
                      "Clutter Item Types": "tropical_plant_02_a, tropical_plant_02_b, tro_bush_2_tiny, "
                                            "tro_bush_2_tiny_b, deadbranch_01, deadbranch_02, deadbranch_03",
                      "Rocks Habitat": "Rocky", "Rocks Density /ha": 60.0, "Rocks Boulder %": 40.0,
                      "Rocks Boulder Spacing": 10.0, "Rocks Min Slope": 18.0, "Rocks Cliff Reach": 25.0,
                      "Rocks Scatter %": 2.0, "Rocks Scale Min": 0.7, "Rocks Scale Max": 1.8,
                      "Rocks Align to Slope": 0.5,
                      "Rocks Boulder Types": "pac_rock_large_1, pac_rock_large_2, pac_rock_large_3, "
                                             "pac_rock_large_4, rock_01_a_large_a, rock_01_a_large_b, "
                                             "rock_01_a_large_c, eca_rock_big_wide",
                      "Rocks Item Types": "pac_rock_medium_1, pac_rock_medium_2, pac_rock_medium_flat, "
                                          "pac_rock_small_1, pac_rock_small_3, rock_01_a_small_a, "
                                          "rock_01_a_small_b, eca_rock_small_2"}))
    # Ground before the plains scrub and river trees: "Under Forest" means the dry-zone forest's patches
    gc = named(GroundCoverEntity().ensure_layers(), "Dry Zone Ground")
    layers = {  # (material, preview colour, grass, extra settings) bottom to top
        1: ("dz_savanna", "#6e6c3a", "italy/long_grass_green_distant, italy/small_grass_green_close", {}),
        2: ("dz_scrub", "#6a5434", "italy/long_dry_grass_distant, italy/long_grass_green_distant",
            {"Coverage %": 35.0, "Noise Scale": 350.0, "Moisture Max": 0.6, "Blend": 0.7}),
        3: ("dz_red_earth", "#a0603a", "", {"Coverage %": 14.0, "Noise Scale": 110.0, "Slope Max": 10.0,
                                            "Forest": "Outside Forest", "Blend": 0.6}),
        4: ("dz_sand", "#b8946a", "", {"Erosion Map": "Deposition", "Erosion Min": 0.15, "Slope Max": 8.0}),
        5: ("dz_leaf_litter", "#4a3a2c", "", {"Forest": "Under Forest",
                                              "Decals": "nat_decals_fallen_leaves_01_decal", "Decals /ha": 20.0,
                                              "Decal Size": 4.0}),
        6: ("dz_villu_grass", "#5e6a30", "italy/small_grass_green_close, italy/long_grass_green_distant",
            {"Water": "Shore", "Slope Max": 10.0, "Coverage %": 75.0, "Noise Scale": 40.0, "Blend": 0.8}),
        7: ("dz_rubble", "#6a6660", "", {"Slope Min": 22.0, "Erosion Map": "Debris", "Erosion Min": 0.03}),
        8: ("dz_granite", "#646a70", "", {"Slope Min": 34.0}),
    }
    for i, (mat, color, grass, extra) in layers.items():
        P(gc, {f"L{i} Material": mat, f"L{i} Preview Color": color, f"L{i} Grass": grass})
        # reset the default preset's filters and decals: only this layer's own settings apply
        for key, _t, default, *_rest in LAYER_FIELDS:
            if key not in ("Enabled", "Material", "Preview Color", "Grass", "Grass Density"):
                gc.set_property(f"L{i} {key}", default({}))
        P(gc, {f"L{i} {k}": v for k, v in extra.items()})
    P(gc, {"Shore Width": 35.0, "Underwater Material": "dz_tank_mud", "Underwater Preview Color": "#4a4034"})
    root.add_child(gc)
    # The open plains: thorny Andara, lone golden shower, neem and Palu
    root.add_child(P(named(FoliageEntity(), "Plains Scrub"),
                     {"Seed": 43, "Forest Coverage %": 45.0, "Patch Scale": 120.0, "Road Clearance": 1.0,
                      "Canopy Item Types": "sl_ehela, sl_kohomba, dz_palu", "Canopy Habitat": "Open",
                      "Canopy Density /ha": 1.5, "Canopy Spacing": 25.0,
                      "Small Trees Item Types": "dz_weera, dz_andara", "Small Trees Habitat": "Edge",
                      "Small Trees Density /ha": 10.0,
                      "Shrubs Item Types": "dz_andara, dz_andara, tro_bush_2_small, tro_bush_small",
                      "Shrubs Habitat": "Edge + Open", "Shrubs Density /ha": 70.0, "Shrubs Spacing": 3.5,
                      # tussocks of tall grass between the bushes
                      "Clutter Item Types": "grassclump_large",
                      "Clutter Habitat": "Anywhere", "Clutter Density /ha": 60.0, "Rocks Enabled": False}))
    banks = P(named(FoliageEntity(), "Kumbuk Banks"),
              {"Seed": 44, "Forest Coverage %": 0.0, "Canopy Item Types": "sl_kumbuk",
               "Canopy Density /ha": 45.0, "Canopy Spacing": 10.0, "Canopy Habitat": "Anywhere",
               "Small Trees Item Types": "dz_weera", "Small Trees Density /ha": 30.0,
               "Small Trees Habitat": "Anywhere", "Clutter Enabled": False, "Rocks Enabled": False})
    root.add_child(mask("River Banks", {"Type": "Feature", "Feature Type": "Water"}, [banks]))

    return root


# ---------------------------------------------------------------------------
# Preview rendering
# ---------------------------------------------------------------------------

_entities = enabled_entities


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def stats(root):
    out = []
    for w in _entities(root, EntityType.WATER):
        ws = w.water
        lakes = sum(b.kind == "lake" for b in ws.bodies)
        swamps = sum(b.kind == "swamp" for b in ws.bodies)
        out.append(f"{len(ws.rivers)} river segments, {lakes} lakes, {swamps} swamp pools"
                   + (f", sea at {ws.sea_level:g} m" if ws.sea_level is not None else ""))
    for r in _entities(root, EntityType.ROAD):
        roads = r.network.roads
        km = {c: sum(x.length() for x in roads if x.cls == c) / 1000 for c in "ABC"}
        out.append(f"{len(roads)} roads (A {km['A']:.1f} km, B {km['B']:.1f} km, C {km['C']:.1f} km), "
                   f"{sum(len(x.bridges) for x in roads)} bridges")
        widths = {c: [x.width for x in roads if x.cls == c and x.width] for c in "ABC"}
        out.append("road widths " + ", ".join(f"{c} {min(w):g}-{max(w):g} m" for c, w in widths.items() if w))
    fols = _entities(root, EntityType.FOLIAGE)
    fol = sum(f.foliage.count() for f in fols)
    rocks = [f.foliage.tiers["Rocks"] for f in fols if "Rocks" in f.foliage.tiers]
    n_rocks = sum(len(t) for t in rocks)
    if fol:
        out.append(f"{fol - n_rocks:,} trees, shrubs and plants")
    if n_rocks:
        out.append(f"{n_rocks:,} rocks ({sum(int((t.group == 1).sum()) for t in rocks):,} boulders)")
    for e in _entities(root, EntityType.SETTLEMENT):
        if e.settlements:
            out.append(f"{len(e.settlements)} {e.name.lower()}")
    for b in _entities(root, EntityType.BUILDINGS):
        lots = b.lots.lots
        fuel = sum(l.zone in ("fuel", "service") for l in lots)
        out.append(f"{len(lots)} building lots ({fuel} fuel stations and services)")
    for r in _entities(root, EntityType.ROADSIDE):
        out.append("roadside: " + ", ".join(f"{len(v)} {k.lower()}" for k, v in r.roadside.categories.items()
                                            if len(v)))
    return out


def build(key, title, fn):
    root = fn()
    folder = os.path.join(HERE, key)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{key}.terrano"), "w") as f:
        json.dump(SceneSerializer.serialize_tree(root), f, indent=4)

    n = int(root.get_property("Resolution"))
    size = float(root.get_property("Size"))
    t = time.time()
    hm, _ = root.process(xp.zeros((n, n), xp.float32), terrain_size=size, input_version="BUILD")
    hm = np.asarray(to_cpu(hm), dtype=np.float32)
    elapsed = time.time() - t
    render_preview(root, hm, size, os.path.join(folder, "preview.png"))
    info = stats(root)
    print(f"{key}: {n}x{n}, {size:g} m, {elapsed:.1f}s, height {hm.min():.0f}..{hm.max():.0f} m")
    for line in info:
        print("   ", line)
    return {"key": key, "title": title, "size": size, "res": n, "time": elapsed, "stats": info,
            "height": (float(hm.min()), float(hm.max()))}


def write_readme(results):
    lines = ["# Example projects", "",
             "Open any of these with **File > Open** (pick the `.terrano` file). Each one is a normal project "
             "folder, so you can edit and save it, or use **Save As** to start your own map from it.", "",
             "The previews are top-down: terrain shaded by its ground cover (or height), water in blue, "
             "trees in dark green, boulders as pale grey specks, roads coloured by class (A orange, B white, "
             "C brown), bridges in cyan, and guardrails as light dots.", "",
             "Materials, trees, rocks, grass and roadside models use official BeamNG content (the template, "
             "italy, utah, johnson_valley, west_coast_usa and east_coast_usa levels and the game's common "
             "art), so **File > Create "
             "BeamNG Level** turns any of them into a level that needs no extra mods. Browse alternatives "
             "in the Asset Browser and drop them onto the fields.", "",
             "To rebuild the examples (for example after changing node defaults), run "
             "`python examples/build_examples.py` from the repo root.", ""]
    by_key = {r["key"]: r for r in results}
    for key, title, blurb, tips, _fn in EXAMPLES:
        lines += readme_section(by_key[key], title, blurb, tips)
    with open(os.path.join(HERE, "README.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def readme_section(r, title, blurb, tips):
    key = r["key"]
    lines = [f"## {title}", "", f"![{title}]({key}/preview.png)", "", blurb, "",
             f"`{key}/{key}.terrano`: {r['size'] / 1000:g} km map at {r['res']}x{r['res']}, "
             f"heights {r['height'][0]:.0f} to {r['height'][1]:.0f} m.", ""]
    if r["stats"]:
        lines += ["Generates: " + "; ".join(r["stats"]) + ".", ""]
    return lines + ["Things to try:", ""] + [f"- {t}" for t in tips] + [""]


def update_readme(results):
    """Replace (or add, in EXAMPLES order) the README sections of the examples just built."""
    path = os.path.join(HERE, "README.md")
    with open(path, encoding="utf-8") as f:
        head, *parts = f.read().split("\n## ")
    sections = {p.split("\n", 1)[0].strip(): "## " + p.rstrip("\n") + "\n" for p in parts}
    by_key = {r["key"]: r for r in results}
    for key, title, blurb, tips, _fn in EXAMPLES:
        if key in by_key:
            sections[title] = "\n".join(readme_section(by_key[key], title, blurb, tips))
    titles = [e[1] for e in EXAMPLES]
    order = [t for t in titles if t in sections] + [t for t in sections if t not in titles]
    with open(path, "w", encoding="utf-8") as f:
        f.write(head.rstrip("\n") + "\n\n" + "\n".join(sections[t] for t in order))


if __name__ == "__main__":
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    results = []
    for key, title, _blurb, _tips, fn in EXAMPLES:
        if only and key not in only:
            continue
        results.append(build(key, title, fn))
    if only:
        update_readme(results)       # rebuilding some examples keeps the others' sections
    else:
        write_readme(results)
