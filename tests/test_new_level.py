import json
import os
import shutil
import tempfile
import unittest
import zipfile

import numpy as np
from PIL import Image

from tests.asset_fixtures import build_tree, make_dae, terrain_material, write_zip
from src.assets.catalog import AssetCatalog
from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, EntityType
from src.core.road_entity import RoadNetworkEntity
from src.core.foliage_entity import FoliageEntity
from src.core.ground_cover_entity import GroundCoverEntity
from src.core.roadside_entity import RoadsideEntity
from src.exporters.beamng_level import create_level, NewLevelOptions, slugify

SIZE = 1000.0
N = 256


def load(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return json.load(f)


def ndjson(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class TestNewLevel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.install, self.user, self.project = build_tree(self.tmp)
        # A project asset: a crate model + forest item
        from src.assets import project_assets as pa
        src = os.path.join(self.tmp, "incoming")
        os.makedirs(src)
        with open(os.path.join(src, "crate.dae"), "wb") as f:
            f.write(make_dae(material="crate_mat", image="crate_b.png", lods=((100, 1.0),)))
        Image.new("RGBA", (8, 8), (90, 60, 30, 255)).save(os.path.join(src, "crate_b.png"))
        self.crate, _m, _w = pa.import_model(self.project, os.path.join(src, "crate.dae"))
        pa.add_forest_item(self.project, "crate_item", self.crate)
        # An earlier export of the same level installed as a mod: stale, must never be used
        write_zip(os.path.join(self.user, "mods", "repo", "my_level_old.zip"), {
            "levels/my_level/art/terrains/main.materials.json": {
                "Rock": terrain_material("Rock", "/levels/my_level/stale.png")},
            "levels/my_level/art/road/main.materials.json": {
                "road_cs": {"name": "road_cs", "mapTo": "road_cs", "class": "Material",
                            "Stages": [{"baseColorMap": "/levels/my_level/stale.png"}]}},
            "levels/my_level/art/forest/managedItemData.json": {
                "rock_item": {"name": "rock_item", "class": "TSForestItemData", "shapeFile": "/levels/my_level/x.dae"}},
        })
        self.cat = AssetCatalog.from_folders(self.install, self.user, self.project).scan()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scene(self):
        from tests.test_water import FixedTerrain
        X, Z = np.meshgrid(np.linspace(-SIZE / 2, SIZE / 2, N), np.linspace(-SIZE / 2, SIZE / 2, N))
        hm = (20.0 + 0.01 * X).astype(np.float32)
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        root.add_child(FixedTerrain(hm))
        roads = RoadNetworkEntity()
        roads.set_property("Mode", "Manual Only")
        roads.set_manual_data({"roads": [{"cls": "A", "points": [[-400, 0], [0, 50], [400, 0]]}],
                               "destinations": []})
        roads.set_property("A Terrain Material", "Rock")
        roads.set_property("B Terrain Material", "Grass")
        roads.set_property("C Terrain Material", "Grass")
        roads.set_property("A Decal Material", "road_cs")
        roads.set_property("Centre Solid Material", "m_line_white")
        roads.set_property("Edge Line Material", "m_line_white")
        roads.set_property("Centre Dashed Material", "m_line_white")
        root.add_child(roads)
        fol = FoliageEntity()
        for t in ("Canopy", "Small Trees", "Shrubs", "Clutter"):
            fol.set_property(f"{t} Density /ha", 2.0)
        fol.set_property("Canopy Item Types", "rock_item, common_tree")
        fol.set_property("Small Trees Item Types", "mod_tree")
        fol.set_property("Shrubs Item Types", "crate_item")
        fol.set_property("Clutter Item Types", "no_such_item")
        root.add_child(fol)
        gc = GroundCoverEntity()
        gc.set_property("L1 Material", "Grass")
        gc.set_property("L2 Material", "ModDirt")
        gc.set_property("L1 Grass", "lvl_a/meadow, nowhere/nothing")
        gc.set_property("L1 Grass Density", 2.0)
        gc.set_property("L2 Grass", "")
        for i in range(3, 9):
            gc.set_property(f"L{i} Enabled", False)
        root.add_child(gc)
        rs = RoadsideEntity()
        rs.set_property("Guardrails Enabled", False)
        rs.set_property("Pole Object", "/levels/modlevel/art/shapes/sign/sign.dae")
        rs.set_property("Lamp Object", self.crate)
        rs.set_property("Curve Signs Enabled", False)
        root.add_child(rs)
        out, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="NL")
        return root, np.asarray(to_cpu(out), np.float32), roads, fol, gc, rs

    def test_create_level(self):
        root, hm, roads, fol, gc, rs = self.scene()
        levels = os.path.join(self.tmp, "levels")
        zpath = os.path.join(self.tmp, "out", "my_level.zip")
        opts = NewLevelOptions(level_id="My Level!", title="My Level", levels_dir=levels, zip_path=zpath,
                               project_dir=self.project)
        steps = []
        ok, msg, d = create_level(self.cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs],
                                  progress=lambda f, label: steps.append((f, label)))
        self.assertTrue(ok, msg)
        self.assertEqual(os.path.basename(d), "my_level")
        # Progress: increasing fractions in [0, 1] covering the export stages and the mod zip
        fracs = [f for f, _ in steps]
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(fracs, fracs[1:])), fracs)
        self.assertTrue(0.0 <= fracs[0] and fracs[-1] <= 1.0)
        labels = [label for _, label in steps]
        self.assertTrue(any(l.startswith("Road decals") for l in labels), labels)
        self.assertIn("Writing the mod zip", labels)
        self.assertEqual(slugify("My Level!"), "my_level")

        # Skeleton (template structure) and info.json
        mg = os.path.join(d, "main", "MissionGroup")
        groups = {o["name"] for o in ndjson(os.path.join(mg, "items.level.json"))}
        self.assertTrue({"level_objects", "PlayerDropPoints", "CameraBookmarks", "terrano"} <= groups)
        sky = {o["class"] for o in ndjson(os.path.join(mg, "level_objects", "sky_and_sun", "items.level.json"))}
        self.assertTrue({"LevelInfo", "ScatterSky", "TimeOfDay"} <= sky)
        spawn = ndjson(os.path.join(mg, "PlayerDropPoints", "items.level.json"))[0]
        self.assertEqual(spawn["name"], "spawn_default")
        road = roads.network.roads[0]
        mid = road.points[len(road.points) // 2]
        self.assertAlmostEqual(spawn["position"][0], mid[0] + SIZE / 2, delta=1.0)
        info = load(d, "info.json")
        self.assertEqual(info["defaultSpawnPointName"], "spawn_default")
        self.assertEqual(info["previews"], ["preview.jpg"])
        self.assertTrue(os.path.exists(os.path.join(d, "preview.jpg")))
        self.assertEqual(info["size"], [1000, 1000])
        self.assertIn("signmod", info["terrano_dependencies"])
        self.assertNotIn("my_level_old", info["terrano_dependencies"])     # never its own old copy

        # Terrain materials: every .ter material defined, with a texture set on the TerrainBlock
        ter = load(d, "terrano.terrain.json")
        tdefs = load(d, "art", "terrains", "main.materials.json")
        names = {v.get("internalName") for v in tdefs.values() if v.get("class") == "TerrainMaterial"}
        self.assertTrue(set(ter["materials"]) <= names, (ter["materials"], names))
        sets = [k for k, v in tdefs.items() if v.get("class") == "TerrainMaterialTextureSet"]
        self.assertEqual(len(sets), 1)
        block = [o for o in ndjson(os.path.join(mg, "terrano", "items.level.json")) if o["class"] == "TerrainBlock"]
        self.assertEqual(block[0]["materialTextureSet"], sets[0])
        # Every terrain material gets the level's own name (installed mod levels share one material
        # namespace, first definition wins); the .ter, terrain.json and grass layers follow
        self.assertTrue(all(n.startswith("my_level_") for n in names), names)
        from src.exporters.beamng import read_ter
        self.assertEqual(read_ter(os.path.join(d, "terrano.ter"))["materials"], ter["materials"])
        self.assertEqual(len({v["persistentId"] for v in tdefs.values()}), len(tdefs))
        rock = next(v for v in tdefs.values() if v.get("internalName") == "my_level_Rock")
        self.assertEqual(rock["baseColorDetailTex"], "/levels/lvl_a/art/terrains/t_rock_rel.png")  # absolutised
        # Base maps are generated for this level, all one size, covering the whole terrain
        from src.exporters.beamng_level import BASE_TEX_PX
        self.assertEqual(tdefs[sets[0]]["baseTexSize"], [BASE_TEX_PX, BASE_TEX_PX])
        for v in tdefs.values():
            if v.get("class") == "TerrainMaterial":
                self.assertTrue(v["baseColorBaseTex"].startswith("/levels/my_level/art/terrains/terrano_base/"))
                self.assertEqual(v["baseColorBaseTexSize"], SIZE)
                rel = v["baseColorBaseTex"][len("/levels/my_level/"):]
                with Image.open(os.path.join(d, rel)) as im:
                    self.assertEqual(im.size, (BASE_TEX_PX, BASE_TEX_PX))
                for slot in ("normal", "ao", "height", "roughness"):
                    self.assertTrue(v[f"{slot}BaseTex"].startswith("/levels/my_level/art/terrains/terrano_base/"))
                self.assertTrue(all(k.isidentifier() for k in v), "only material fields")
                self.assertNotIn("stale", json.dumps(v))

        # Materials from other levels/mods are defined in the new level; common ones are not
        mats = load(d, "art", "terrano_deps", "main.materials.json")
        self.assertIn("rock_mat", mats)          # shape material of a forest item in lvl_a
        self.assertIn("sign_mat", mats)          # pole shape from the mod
        self.assertIn("my_level_road_cs", mats)  # decal material from lvl_a (.cs definition), level-named
        self.assertEqual(mats["my_level_road_cs"]["mapTo"], "my_level_road_cs")
        roads_out = [o for o in ndjson(os.path.join(mg, "terrano", "items.level.json")) if o["class"] == "DecalRoad"]
        self.assertIn("my_level_road_cs", {o["material"] for o in roads_out})
        # Materials of level objects are copied and level-named even from common content (mod levels
        # can take over the game-wide name)
        self.assertIn("my_level_m_line_white", {o["material"] for o in roads_out})
        self.assertNotIn("m_line_white", {o["material"] for o in roads_out})
        self.assertEqual(mats["my_level_m_line_white"]["mapTo"], "my_level_m_line_white")
        self.assertNotIn("stale", json.dumps(mats))
        self.assertEqual(mats["rock_mat"]["Stages"][0]["baseColorMap"], "/levels/lvl_a/art/shapes/rock/t_rock_b.png")

        # Forest items: all of them, common ones too (the game only loads the level's own forest data)
        items = load(d, "art", "forest", "managedItemData.json")
        self.assertEqual(set(items), {"rock_item", "mod_tree", "crate_item", "common_tree"})
        self.assertEqual(items["crate_item"]["shapeFile"], "/levels/my_level/art/terrano/shapes/crate/crate.dae")

        # Project assets copied, their paths rewritten everywhere
        self.assertTrue(os.path.exists(os.path.join(d, "art", "terrano", "shapes", "crate", "crate.dae")))
        pm = load(d, "art", "terrano", "shapes", "crate", "main.materials.json")
        self.assertEqual(pm["crate_mat"]["Stages"][0]["baseColorMap"],
                         "/levels/my_level/art/terrano/shapes/crate/crate_b.png")
        statics = [o for o in ndjson(os.path.join(mg, "terrano", "items.level.json")) if o["class"] == "TSStatic"]
        self.assertTrue(statics)
        self.assertFalse(any("terrano_project" in o["shapeName"] for o in statics))

        # Grass: the preset copied, every plant type moved onto the layer's material, budget scaled,
        # and its billboard material (defined in lvl_a) defined in the new level
        grass = [o for o in ndjson(os.path.join(mg, "terrano", "items.level.json")) if o["class"] == "GroundCover"]
        self.assertEqual(len(grass), 1)
        g = grass[0]
        self.assertEqual(g["material"], "my_level_m_grass_a")
        self.assertEqual([t.get("layer") for t in g["Types"] if t.get("billboardUVs")],
                         ["my_level_Grass", "my_level_Grass"])
        self.assertEqual(g["maxElements"], 2000)
        self.assertNotIn("position", g)
        self.assertIn("my_level_m_grass_a", mats)
        self.assertIn("nowhere/nothing", msg)

        # Reports: mod dependency and missing names
        self.assertIn("Requires mods: signmod", msg)
        self.assertIn("no_such_item", msg)

        # Mod zip layout
        with zipfile.ZipFile(zpath) as zf:
            names = zf.namelist()
        self.assertIn("levels/my_level/info.json", names)
        self.assertIn("levels/my_level/terrano.ter", names)
        self.assertTrue(all(n.startswith("levels/my_level/") for n in names))

        # Existing folder: refused unless overwrite
        ok2, msg2, _ = create_level(self.cat, NewLevelOptions(level_id="my_level", levels_dir=levels), hm, SIZE)
        self.assertFalse(ok2)
        self.assertIn("already exists", msg2)

    def test_project_assets_into_existing_level(self):
        from src.exporters.beamng_level import install_project_assets
        level = os.path.join(self.tmp, "levels", "old_level")
        os.makedirs(os.path.join(level, "art", "forest"))
        with open(os.path.join(level, "art", "forest", "managedItemData.json"), "w") as f:
            json.dump({"crate_item": {"name": "crate_item", "shapeFile": "/keep/mine.dae"},
                       "theirs": {"name": "theirs"}}, f)
        from src.assets import project_assets as pa
        pa.add_forest_item(self.project, "barrel", self.crate)
        n = install_project_assets(self.project, level)
        self.assertGreater(n, 0)
        items = load(level, "art", "forest", "managedItemData.json")
        self.assertEqual(items["crate_item"]["shapeFile"], "/keep/mine.dae")       # existing entry untouched
        self.assertIn("theirs", items)
        self.assertEqual(items["barrel"]["shapeFile"], "/levels/old_level/art/terrano/shapes/crate/crate.dae")
        mats = load(level, "art", "terrano", "shapes", "crate", "main.materials.json")
        self.assertTrue(mats["crate_mat"]["Stages"][0]["baseColorMap"].startswith("/levels/old_level/art/terrano/"))


if __name__ == "__main__":
    unittest.main()
