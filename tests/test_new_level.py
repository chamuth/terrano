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


def has_gl():
    try:
        import moderngl
        moderngl.create_standalone_context(require=330).release()
        return True
    except Exception:
        return False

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
        # Road detail: cracks with a level material, patches with lvl_a's DecalData, nothing else
        roads.set_property("Tyre Mark Material", "")
        roads.set_property("Crack Material", "road_cs")
        roads.set_property("Patch Decal", "patch_d")
        roads.set_property("Patches /km", 40.0)
        roads.set_property("A Wear", 1.0)
        roads.set_property("Pothole Decal", "")
        roads.set_property("Dirt Spill Decal", "")
        root.add_child(roads)
        fol = FoliageEntity()
        for t in ("Canopy", "Small Trees", "Shrubs", "Clutter"):
            fol.set_property(f"{t} Density /ha", 2.0)
        fol.set_property("Canopy Item Types", "rock_item, common_tree")
        fol.set_property("Small Trees Item Types", "mod_tree")
        fol.set_property("Shrubs Item Types", "crate_item")
        fol.set_property("Clutter Item Types", "no_such_item")
        root.add_child(fol)
        gc = GroundCoverEntity().ensure_layers()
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
        # Preview images as stock levels have them (rendered by the Real preview renderer when GL works)
        if has_gl():
            self.assertEqual(info["previews"], ["my_level_preview0.jpg", "my_level_preview1.jpg"])
            self.assertEqual(info["spawnPoints"][0]["preview"], "spawn_default_preview.jpg")
            shots = [Image.open(os.path.join(d, n)) for n in info["previews"] + ["spawn_default_preview.jpg"]]
            self.assertEqual({im.size for im in shots}, {(800, 600)})
            for im in shots:
                self.assertGreater(np.asarray(im.convert("L"), float).std(), 8.0, "a picture, not a blank frame")
            self.assertFalse([w for w in opts.warnings if "review" in w], opts.warnings)
        else:
            self.assertEqual(info["previews"], ["my_level_preview0.jpg"])
        for n in info["previews"]:
            self.assertTrue(os.path.exists(os.path.join(d, n)))
        self.assertEqual(info["size"], [1000, 1000])
        self.assertIn("signmod", info["terrano_dependencies"])
        self.assertNotIn("my_level_old", info["terrano_dependencies"])     # never its own old copy
        # Terrano's marks: credit line, generator tag, height signature, image metadata
        from src.core.watermark import CREDIT_LINE, check_path
        self.assertTrue(info["description"].endswith(CREDIT_LINE))
        self.assertEqual(info["terrano"]["generator"], "Terrano")
        self.assertTrue(all(r["found"] for r in check_path(d).values()) and check_path(d))
        base = Image.open(os.path.join(d, "art", "terrains", "terrano_base", "terrain_base_b.png"))
        self.assertTrue(base.text.get("Software", "").startswith("Terrano"))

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
                # in terrain squares (the .ter size), like every stock level; metres stretched the map
                self.assertEqual(v["baseColorBaseTexSize"], read_ter(os.path.join(d, "terrano.ter"))["size"])
                self.assertNotEqual(v["baseColorBaseTexSize"], SIZE)
                rel = v["baseColorBaseTex"][len("/levels/my_level/"):]
                with Image.open(os.path.join(d, rel)) as im:
                    self.assertEqual(im.size, (BASE_TEX_PX, BASE_TEX_PX))
                for slot in ("normal", "ao", "height", "roughness"):
                    self.assertTrue(v[f"{slot}BaseTex"].startswith("/levels/my_level/art/terrains/terrano_base/"))
                self.assertTrue(all(k.isidentifier() for k in v), "only material fields")
                self.assertNotIn("stale", json.dumps(v))
        # ...and they share one terrain-wide colour map painted from the layer map, like stock levels
        tmats = [v for v in tdefs.values() if v.get("class") == "TerrainMaterial"]
        self.assertEqual({v["baseColorBaseTex"] for v in tmats},
                         {"/levels/my_level/art/terrains/terrano_base/terrain_base_b.png"})
        self.assertEqual({v["roughnessBaseTex"] for v in tmats},
                         {"/levels/my_level/art/terrains/terrano_base/terrain_base_r.png"})
        with Image.open(os.path.join(d, "art", "terrains", "terrano_base", "terrain_base_b.png")) as im:
            self.assertGreater(np.asarray(im, np.float32).std(axis=(0, 1)).max(), 2.0, "not one flat colour")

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

        # Road detail: patches as decal instances of lvl_a's DecalData, copied into the level with its
        # material level-named; cracks as DecalRoads with the level-named material
        decals = load(d, "main.decals.json")
        self.assertEqual(decals["header"]["version"], 3)
        self.assertEqual(set(decals["instances"]), {"patch_d"})
        self.assertGreater(len(decals["instances"]["patch_d"]), 5)
        self.assertTrue(all(len(r) == 15 and r[0] in range(4) for r in decals["instances"]["patch_d"]))
        ddata = load(d, "art", "decals", "managedDecalData.json")
        self.assertEqual(ddata["patch_d"]["material"], "my_level_patch_mat")
        self.assertEqual(len(ddata["patch_d"]["textureCoords"]), 4)
        self.assertIn("my_level_patch_mat", mats)
        self.assertTrue(any("_detail_crack_" in o["name"] and o["material"] == "my_level_road_cs" for o in roads_out))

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
        self.assertIn("levels/my_level/main.decals.json", names)
        self.assertFalse(any("terrano_backup" in n for n in names))

        # Existing folder: refused unless overwrite
        ok2, msg2, _ = create_level(self.cat, NewLevelOptions(level_id="my_level", levels_dir=levels), hm, SIZE)
        self.assertFalse(ok2)
        self.assertIn("already exists", msg2)

    def test_top_down_preview_without_gl(self):
        from unittest import mock
        root, hm, roads, fol, gc, rs = self.scene()
        levels = os.path.join(self.tmp, "levels_nogl")
        opts = NewLevelOptions(level_id="nogl", levels_dir=levels)
        with mock.patch("src.preview.snapshot.render_shots", side_effect=RuntimeError("no OpenGL 3.3")):
            ok, msg, d = create_level(self.cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs])
        self.assertTrue(ok, msg)
        info = load(d, "info.json")
        self.assertEqual(info["previews"], ["nogl_preview0.jpg"])
        self.assertEqual(info["spawnPoints"][0]["preview"], "nogl_preview0.jpg")
        self.assertTrue(any("top-down" in w for w in opts.warnings), opts.warnings)

    def test_project_tree_with_library_and_imported_textures(self):
        """A Tree Editor tree whose leaves use a mod's material and whose bark uses imported images: the
        images go into the level, the mod is reported as a dependency."""
        from src.trees import library as lib, materials as tm
        src = os.path.join(self.tmp, "incoming_tex")
        os.makedirs(src)
        Image.new("RGBA", (16, 16), (110, 80, 50, 255)).save(os.path.join(src, "bark.png"))
        t = lib.new_tree("modtree", "oak", variants=1, seed=1)
        t["materials"]["bark"] = dict(tm.import_images(self.project, "modtree", "bark",
                                                       {"baseColorMap": os.path.join(src, "bark.png")}, "bark"))
        slot = tm.from_catalog(self.cat, "sign_mat", "leaf")
        self.assertTrue(slot["mod"])
        self.assertFalse(tm.is_common(slot))
        t["materials"]["leaves"] = slot
        lib.build_tree(self.project, t)
        lib.register_project(self.project)
        try:
            cat = AssetCatalog.from_folders(self.install, self.user, self.project).scan()
            root, hm, roads, fol, gc, rs = self.scene()
            fol.set_property("Canopy Item Types", "modtree")
            levels = os.path.join(self.tmp, "levels_tree")
            opts = NewLevelOptions(level_id="treelvl", levels_dir=levels, project_dir=self.project)
            from unittest import mock
            with mock.patch("src.preview.snapshot.render_shots", side_effect=RuntimeError("no GL")):
                ok, msg, d = create_level(cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs])
            self.assertTrue(ok, msg)
            deps = load(d, "info.json")["terrano_dependencies"]
            mod_deps = [v for k, v in deps.items() if "signmod" in k.lower()]
            self.assertTrue(mod_deps and any(lib.material_names(t)["leaves"] in v for v in mod_deps), deps)
            self.assertTrue(os.path.exists(os.path.join(d, "art", "terrano", "textures", "terrano_trees",
                                                        "modtree", "bark_b.color.png")))
            mats = load(d, "art", "terrano", "shapes", "terrano_trees", "modtree", "main.materials.json")
            bark = mats[lib.material_names(t)["bark"]]["Stages"][0]["baseColorMap"]
            self.assertEqual(bark, "/levels/treelvl/art/terrano/textures/terrano_trees/modtree/bark_b.color.png")
        finally:
            lib.register_project(None)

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


class TestTerrainBaseMaps(unittest.TestCase):
    """src/exporters/terrain_maps.py: terrain-wide base colour and roughness maps."""

    def test_size(self):
        from src.exporters.terrain_maps import base_map_px
        self.assertEqual(base_map_px(257), 512)
        self.assertEqual(base_map_px(1024), 1024)
        self.assertEqual(base_map_px(4096), 2048)

    def test_colours_orientation_and_variation(self):
        from src.exporters.terrain_maps import terrain_base_maps, natural_color
        n = 256
        layers = np.zeros((n, n), np.uint8)
        layers[n // 2:] = 1                      # .ter rows n/2.. (larger y) are material 1
        layers[:8, :8] = 200                     # out of range: neutral default
        yy, xx = np.mgrid[0:n, 0:n] / n
        hm = (40 * np.sin(xx * 9) * np.cos(yy * 7)).astype(np.float32)
        colors = [(60, 120, 40), (150, 140, 130)]
        b, r = terrain_base_maps(layers, colors, [0.9, 0.5], 1000.0, heightmap=hm, px=512)
        self.assertEqual(b.size, (512, 512))
        self.assertEqual(r.size, (512, 512))
        img = np.asarray(b, np.float32)
        rough = np.asarray(r, np.float32)
        # Image row 0 is the largest y: material 1 on top
        top, bottom = img[20:236, 20:-20], img[276:492, 20:-20]
        # Colours are graded into a natural range: the saturated green becomes an olive
        graded = [np.asarray(natural_color(c)) for c in colors]
        h = lambda c: np.degrees(np.arctan2(np.sqrt(3) * (c[1] - c[2]), 2 * c[0] - c[1] - c[2]))  # noqa: E731
        self.assertLess(h(graded[0]), h(colors[0]) - 10, "green hue pulled towards olive")
        self.assertLessEqual(max(graded[0]), 0.43 * 255)
        np.testing.assert_allclose(graded[1], colors[1], atol=2)      # a grey stone is natural already
        for got, want in ((top, graded[1]), (bottom, graded[0])):
            mean = got.reshape(-1, 3).mean(axis=0)
            self.assertTrue(np.all(np.abs(mean - want) < 0.08 * np.asarray(want) + 3), (mean, want))
            # varies like stock base maps (lush / dry tints, mottling), around the material colour
            lum = got.mean(axis=2)
            self.assertGreater(lum.std() / lum.mean(), 0.04)
            self.assertLess(np.percentile(np.abs(lum / lum.mean() - 1), 99), 0.6)
        self.assertAlmostEqual(rough[20:236].mean() / 255, 0.5, delta=0.02)
        self.assertAlmostEqual(rough[276:492].mean() / 255, 0.9, delta=0.02)
        # No variation: flat colours (apart from the softened edge)
        b0, _ = terrain_base_maps(layers, colors, [0.9, 0.5], 1000.0, variation=False, px=512)
        flat = np.asarray(b0, np.float32)[276:492, 20:-20]
        self.assertTrue(np.allclose(flat, colors[0], atol=1))
        self.assertTrue(np.allclose(np.asarray(b0, np.float32)[-2, 2], (107, 102, 84), atol=12))

    def test_narrow_paved_ground_keeps_its_colour(self):
        """A 3.5 m median or 4.5 m ramp blended into the grass beside it at ~3 m per pixel: where no
        road decal covers the terrain it read as green in game. Paved materials stay crisp."""
        from src.exporters.terrain_maps import terrain_base_maps, paved_materials
        self.assertEqual(paved_materials(["Grass", "lvl_Asphalt", "rock"], {"rock": "ROCK"}), [1])
        self.assertEqual(paved_materials(["Grass", "lvl_road"], {"lvl_road": "ASPHALT"}), [1])
        n = 1024
        layers = np.zeros((n, n), np.uint8)
        layers[:, 500:504] = 1                    # 4 m strip on a 1 m grid, base map 2 m per pixel
        colors = [(60, 120, 40), (90, 90, 95)]
        soft, _ = terrain_base_maps(layers, colors, [0.9, 0.5], 1024.0, px=512, flip=False)
        crisp, _ = terrain_base_maps(layers, colors, [0.9, 0.5], 1024.0, px=512, flip=False, paved=[1])
        strip = lambda im: np.asarray(im, np.float32)[100:400, 250:252].reshape(-1, 3).mean(0)  # noqa: E731
        grey = np.asarray(colors[1], np.float32)
        self.assertGreater(np.abs(strip(soft) - grey).max(), 10.0)       # blended towards the grass
        self.assertLess(np.abs(strip(crisp) - grey).max() / grey.max(), 0.12)
        # the grass beside it is unchanged
        np.testing.assert_allclose(np.asarray(crisp, np.float32)[100:400, 100:200],
                                   np.asarray(soft, np.float32)[100:400, 100:200], atol=1)

    def test_flat_per_material_maps_when_disabled(self):
        import tempfile
        from src.exporters.beamng_level import _terrain_textures, BASE_TEX_PX

        class Cat:
            vfs = None

            def query(self, kinds):
                return []
        with tempfile.TemporaryDirectory() as d:
            defs = {"a": {"internalName": "lvl_Grass", "class": "TerrainMaterial"},
                    "b": {"internalName": "lvl_Rock", "class": "TerrainMaterial"}}
            ter = {"size": 1024, "materials": ["lvl_Grass", "lvl_Rock"], "layers": np.zeros((1024, 1024), np.uint8)}
            tset = _terrain_textures(Cat(), d, "lvl", defs, 1000.0, [], ter=ter, color_map=False)
            self.assertEqual(tset["baseTexSize"], [BASE_TEX_PX, BASE_TEX_PX])
            self.assertNotEqual(defs["a"]["baseColorBaseTex"], defs["b"]["baseColorBaseTex"])
            tset = _terrain_textures(Cat(), d + "/w", "lvl", defs, 1000.0, [], ter=ter, color_map=True)
            self.assertEqual(tset["baseTexSize"], [1024, 1024])
            self.assertEqual(defs["a"]["baseColorBaseTex"], defs["b"]["baseColorBaseTex"])
