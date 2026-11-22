import io
import json
import os
import shutil
import tempfile
import time
import unittest

import numpy as np
from PIL import Image

from tests.asset_fixtures import build_tree, make_dae, png_bytes
from src.assets.catalog import AssetCatalog, spec_kinds
from src.assets.collada import parse_collada
from src.assets.install import is_install
from src.assets.vfs import discover_sources, AssetVFS, norm, level_of


class AssetTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.install, self.user, self.project = build_tree(self.tmp)
        self.cache = os.path.join(self.tmp, "cache", "index.json.gz")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def catalog(self, project=True):
        cat = AssetCatalog.from_folders(self.install, self.user, self.project if project else None)
        return cat.scan(self.cache)


class TestVFS(AssetTestCase):
    def test_sources_and_priority(self):
        self.assertTrue(is_install(self.install))
        cat = self.catalog()
        ids = [s.id for s in cat.vfs.sources]
        self.assertEqual(ids[0], "project")                         # highest priority first
        self.assertIn("user_level:my_old_level", ids)
        self.assertIn("mod:signmod", ids)
        self.assertIn("game:lvl_a", ids)
        self.assertIn("game:common", ids)
        # The mod overrides the game's texture at the same vpath
        self.assertEqual(cat.vfs.source_of("/assets/materials/rock/t_rock_b.png").id, "mod:signmod")
        # vehicles/ is not indexed
        self.assertFalse(cat.vfs.exists("vehicles/car/car.jbeam"))
        self.assertTrue(cat.vfs.exists("core/art/water/foam.dds"))
        self.assertEqual(level_of("/levels/lvl_a/art/x.dae"), "lvl_a")
        self.assertEqual(norm("\\Levels\\A//b.PNG"), "levels/a/b.png")

    def test_links_and_extension_aliases(self):
        vfs = self.catalog().vfs
        # .link -> /assets/... (the mod's override wins)
        data = vfs.read("levels/lvl_a/art/shapes/rock/t_rock_b.png")
        self.assertEqual(Image.open(io.BytesIO(data)).getpixel((0, 0))[:3], (255, 0, 0))
        # .png requested, .dds shipped; extension omitted
        self.assertTrue(vfs.exists("/assets/materials/grass/t_grass_b.png"))
        self.assertTrue(vfs.exists("/assets/materials/grass/t_grass_b"))
        self.assertFalse(vfs.exists("/assets/materials/grass/nothing.png"))


class TestCatalog(AssetTestCase):
    def test_parsing_and_lookup(self):
        cat = self.catalog()
        kinds = {a.kind for a in cat.assets}
        self.assertTrue({"shape", "material", "terrain_material", "forest_item", "texture_set"} <= kinds)
        # Ranking: template level beats lvl_a and the mod for a shared name
        self.assertEqual(cat.find("terrain_material", "grass").level, "template")
        self.assertEqual(cat.find("terrain_material", "Grass", prefer_level="lvl_a").level, "lvl_a")
        self.assertEqual(cat.find("terrain_material", "ModDirt").source.kind, "mod")
        # Relative texture paths are resolved against the materials file
        self.assertEqual(cat.find("terrain_material", "Rock").preview_texture(),
                         "levels/lvl_a/art/terrains/t_rock_rel.png")
        # Forest items know their shape; shapes merge .dae + .cdae; .cdae-only shapes are listed
        item = cat.find("forest_item", "rock_item")
        self.assertEqual(item.meta["shape"], "levels/lvl_a/art/shapes/rock/rock.dae")
        rock = cat.shape("/levels/lvl_a/art/shapes/rock/rock.dae")
        self.assertTrue(rock.meta["dae"] and rock.meta["cdae"])
        self.assertIs(cat.shape("levels/lvl_a/art/shapes/rock/rock.cdae"), rock)
        self.assertFalse(cat.shape("/levels/lvl_a/art/shapes/only_cdae.cdae").meta["dae"])
        # TorqueScript materials
        self.assertIsNotNone(cat.find("material", "road_cs"))
        # Engine built-ins and definitions
        self.assertTrue(cat.find("material", "DefaultRoadMaterialTop").meta.get("builtin"))
        self.assertEqual(cat.definition(cat.find("material", "rock_mat"))["mapTo"], "rock_mat")
        self.assertEqual(cat.definition(cat.find("terrain_material", "Rock"))["internalName"], "Rock")
        # Field specs
        self.assertEqual(spec_kinds("shape|forest_item"), ("shape", "forest_item"))
        self.assertEqual(spec_kinds("decal_material"), ("material",))
        self.assertIs(cat.resolve("shape|forest_item", "rock_item"), item)
        self.assertIs(cat.resolve("shape|forest_item", "/levels/lvl_a/art/shapes/rock/rock.dae"), rock)
        self.assertIsNone(cat.resolve("forest_item", "/levels/lvl_a/art/shapes/rock/rock.dae"))
        # Query: search words, source kind
        self.assertEqual([a.name for a in cat.query(["forest_item"], text="mod tree")], ["mod_tree"])
        self.assertTrue(all(a.source.kind == "mod" for a in cat.query(source_kind="mod")))

    def test_groundcover_presets(self):
        cat = self.catalog()
        gcs = cat.query(["groundcover"])
        self.assertEqual(sorted(a.ref for a in gcs), ["lvl_a/meadow", "lvl_a/pebbles", "template/pebbles"])
        meadow = cat.find("groundcover", "lvl_a/meadow")
        self.assertEqual(meadow.meta["material"], "m_grass_a")
        self.assertEqual(meadow.meta["layers"], ["Dirt", "Grass"])
        self.assertEqual(meadow.meta["types"], 2)
        # level-qualified names pick the right one; bare names rank like other assets (template first)
        self.assertEqual(cat.find("groundcover", "lvl_a/pebbles").level, "lvl_a")
        self.assertEqual(cat.find("groundcover", "pebbles").level, "template")
        self.assertIsNone(cat.find("groundcover", "lvl_b/meadow"))
        self.assertIs(cat.resolve("groundcover", "lvl_a/meadow"), meadow)
        obj = cat.definition(cat.find("groundcover", "lvl_a/pebbles"))
        self.assertEqual(obj["Types"][0]["shapeFilename"], "/levels/lvl_a/art/shapes/rock/rock.dae")
        self.assertEqual(cat.preview_texture(meadow), "levels/lvl_a/art/shapes/grass/t_grass_bb.png")

    def test_material_texture_falls_back_to_existing(self):
        cat = self.catalog()
        self.assertEqual(norm(cat.material_texture("rock_mat")), "levels/lvl_a/art/shapes/rock/t_rock_b.png")
        self.assertIsNone(cat.material_texture("no_such_material"))

    def test_cache_reuse_and_invalidation(self):
        cat = self.catalog()
        n_zips = sum(1 for c in cat.vfs.containers if c.is_zip)
        self.assertEqual(cat.scan_stats["cached"], 0)
        again = self.catalog()
        self.assertEqual(again.scan_stats["cached"], n_zips)
        self.assertEqual(len(again.assets), len(cat.assets))
        # Changing a zip rescans just that one
        z = os.path.join(self.install, "content", "levels", "template.zip")
        from tests.asset_fixtures import write_zip, terrain_material
        write_zip(z, {"levels/template/art/terrains/main.materials.json": {
            "Snow": terrain_material("Snow", "/x.png")}})
        st = os.stat(z)
        os.utime(z, (st.st_atime, st.st_mtime + 10))
        third = self.catalog()
        self.assertEqual(third.scan_stats["cached"], n_zips - 1)
        self.assertIsNotNone(third.find("terrain_material", "Snow"))
        self.assertNotEqual(third.find("terrain_material", "Grass").level, "template")


class TestCollada(unittest.TestCase):
    def test_lod_collision_transform_material(self):
        m = parse_collada(make_dae(lods=((100, 1.0), (50, 3.0)), translate=(10, 0, 0)))
        self.assertEqual(m.lod, 100)
        self.assertEqual(m.triangles, 12)               # one box, no collision mesh, no low LOD
        mn, mx = m.bounds()
        np.testing.assert_allclose(mn, [9.5, -0.5, 0.0], atol=1e-5)
        np.testing.assert_allclose(mx, [10.5, 0.5, 1.0], atol=1e-5)
        self.assertEqual(m.materials, ["rock_mat"])
        self.assertEqual(m.parts[0].image, "t_rock_b.png")
        self.assertEqual(m.parts[0].uvs.shape, (36, 2))
        low = parse_collada(make_dae(lods=((100, 1.0), (50, 3.0))), lod="lowest")
        self.assertEqual(low.lod, 50)
        self.assertAlmostEqual(float(low.bounds()[1][2]), 3.0, places=5)

    def test_material_names_all_lods(self):
        """Dependency resolution needs every LOD's materials (trees use 'm_..._distant' far away)."""
        from src.assets.collada import material_names
        data = make_dae(lods=((100, 1.0), (50, 1.0)), material="near_mat").decode("utf-8")
        i = data.index('<node id="box_a50"')
        data = (data[:i] + data[i:].replace("near_mat-material", "far_mat-material", 2)
                + "").replace("</library_materials>",
                              '<material id="far_mat-material" name="far_mat"><instance_effect url="#fx0"/>'
                              "</material></library_materials>")
        self.assertEqual(parse_collada(data.encode()).materials, ["near_mat"])
        self.assertEqual(set(material_names(data.encode())), {"near_mat", "far_mat"})

    def test_y_up(self):
        m = parse_collada(make_dae(lods=((100, 1.0),), up="Y_UP", collision=False))
        mn, mx = m.bounds()
        # The box's height (local +z) becomes -y after converting Y-up to Z-up
        np.testing.assert_allclose([mn[1], mx[1]], [-1.0, 0.0], atol=1e-5)

    def test_dds_roundtrip(self):
        img = Image.new("RGBA", (16, 16), (10, 200, 30, 255))
        buf = io.BytesIO()
        try:
            img.save(buf, "DDS")
        except (OSError, KeyError, ValueError):
            self.skipTest("this Pillow cannot write DDS")
        back = Image.open(io.BytesIO(buf.getvalue())).convert("RGBA")
        self.assertEqual(back.getpixel((3, 3))[:3], (10, 200, 30))


class TestProjectAssets(AssetTestCase):
    def test_import_model_terrain_and_forest_item(self):
        from src.assets import project_assets as pa
        src = os.path.join(self.tmp, "incoming")
        os.makedirs(src)
        with open(os.path.join(src, "crate.dae"), "wb") as f:
            f.write(make_dae(material="crate_mat", image="crate_b.png", lods=((100, 1.0),)))
        Image.new("RGBA", (8, 8), (90, 60, 30, 255)).save(os.path.join(src, "crate_b.png"))
        shape, mats, warns = pa.import_model(self.project, os.path.join(src, "crate.dae"))
        self.assertEqual(shape, "/terrano_project/shapes/crate/crate.dae")
        self.assertEqual(mats, ["crate_mat"])
        self.assertEqual(warns, [])
        item = pa.add_forest_item(self.project, "crate item", shape, 0.7)
        Image.new("RGB", (8, 8), (200, 180, 120)).save(os.path.join(src, "sand_b.png"))
        base = self.catalog().definition(self.catalog().find("terrain_material", "Grass"))
        tm = pa.import_terrain_material(self.project, "my sand", {"baseColor": os.path.join(src, "sand_b.png")},
                                        base, "SAND")

        cat = self.catalog()
        a = cat.shape(shape)
        self.assertEqual(a.source.kind, "project")
        self.assertEqual(norm(cat.material_texture("crate_mat")), "terrano_project/shapes/crate/crate_b.png")
        fi = cat.find("forest_item", item)
        self.assertEqual(fi.meta["shape"], "terrano_project/shapes/crate/crate.dae")
        t = cat.find("terrain_material", tm)
        self.assertEqual(t.source.kind, "project")
        d = cat.definition(t)
        self.assertEqual(d["groundmodelName"], "SAND")
        self.assertEqual(d["baseColorDetailTex"], "/terrano_project/terrains/my_sand/t_my_sand_baseColor.png")
        self.assertTrue(cat.vfs.exists(d["baseColorBaseTex"]))
        # The colour photo is a neutral-grey overlay; its average colour is the base map
        folder = os.path.join(self.project, "assets", "terrains", "my_sand")
        detail = np.asarray(Image.open(os.path.join(folder, "t_my_sand_baseColor.png")).convert("RGB"), np.float32)
        np.testing.assert_allclose(detail.reshape(-1, 3).mean(0), [128, 128, 128], atol=1)
        base = Image.open(os.path.join(folder, "t_my_sand_base_b.png")).convert("RGB").getpixel((0, 0))
        self.assertEqual(base, (200, 180, 120))
        # a fixed persistentId (scripts rebuilding the same material)
        tm2 = pa.import_terrain_material(self.project, "dune", {"baseColor": os.path.join(src, "sand_b.png")},
                                         base_def=None, persistent_id="fixed-id")
        self.assertEqual(self.catalog().definition(self.catalog().find("terrain_material", tm2))["persistentId"],
                         "fixed-id")


if __name__ == "__main__":
    unittest.main()
