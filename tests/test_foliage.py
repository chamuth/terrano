import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np
from scipy.spatial import cKDTree

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, GeneratorEntity, MaskEntity
from src.core.foliage import (TIERS, FoliageParams, FoliageTierParams, RoadClearance, place_foliage,
                              bilinear_heights)
from src.core.foliage_entity import FoliageEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.serializer import SceneSerializer
from src.exporters import beamng

SIZE = 1000.0
N = 256


def grid(n=N):
    x = np.linspace(-SIZE / 2, SIZE / 2, n)
    return np.meshgrid(x, x)  # X (cols), Z (rows)


def flat(n=N):
    return np.zeros((n, n), np.float32)


def single(name="Canopy", **kw):
    """Tier dict with only `name` enabled, everywhere-habitat defaults unless overridden."""
    t = FoliageTierParams(name, **{"habitat": "Anywhere", **kw})
    return {name: t}


OPEN = FoliageParams(coverage=1.0, moisture_influence=0.0, treeline=100.0)


def place(hm, tiers, params=OPEN, **kw):
    return place_foliage(hm, SIZE, tiers, params, moisture=np.zeros((64, 64), np.float32), **kw)


class TestPlacement(unittest.TestCase):
    def test_spacing_and_density(self):
        fol = place(flat(), single(density=200.0, spacing=4.0))
        xz = fol.tiers["Canopy"].xz
        d, _ = cKDTree(xz).query(xz, k=2)
        self.assertGreaterEqual(d[:, 1].min(), 4.0 - 1e-4)
        per_ha = len(xz) / (SIZE * SIZE / 1e4)
        self.assertAlmostEqual(per_ha, 200.0, delta=20.0)

    def test_deterministic_seed(self):
        a = place(flat(), single(density=100.0))
        b = place(flat(), single(density=100.0))
        c = place(flat(), single(density=100.0), FoliageParams(seed=2, coverage=1.0, moisture_influence=0.0,
                                                                treeline=100.0))
        np.testing.assert_array_equal(a.tiers["Canopy"].xz, b.tiers["Canopy"].xz)
        self.assertFalse(np.array_equal(a.tiers["Canopy"].xz[:50], c.tiers["Canopy"].xz[:50]))

    def test_slope_and_height_limits(self):
        X, Z = grid()
        # Left half flat at 0, right half a 45-degree ramp
        hm = np.where(X > 0, X, 0.0).astype(np.float32)
        fol = place(hm, single(density=100.0, max_slope=30.0))
        self.assertTrue((fol.tiers["Canopy"].xz[:, 0] < 5.0).all(), "no trees on the 45-degree slope")

        hm = ((X + SIZE / 2) * 0.1).astype(np.float32)  # gentle ramp 0..100 m
        fol = place(hm, single(density=100.0, max_height=50.0, treeline=0.0))
        h = bilinear_heights(hm, fol.tiers["Canopy"].xz, SIZE)
        self.assertLessEqual(h.max(), 52.0)

    def test_treeline(self):
        X, _ = grid()
        hm = ((X + SIZE / 2) * 0.1).astype(np.float32)  # 0..100 m
        params = FoliageParams(coverage=1.0, moisture_influence=0.0, treeline=60.0, treeline_fade=5.0)
        fol = place(hm, {"Canopy": FoliageTierParams("Canopy", habitat="Anywhere", density=100.0),
                         "Clutter": FoliageTierParams("Clutter", habitat="Anywhere", density=50.0,
                                                      treeline=0.0)}, params)
        trees = bilinear_heights(hm, fol.tiers["Canopy"].xz, SIZE)
        rocks = bilinear_heights(hm, fol.tiers["Clutter"].xz, SIZE)
        self.assertLessEqual(trees.max(), 60.5)
        self.assertGreater(rocks.max(), 90.0, "clutter ignores the treeline")

    def test_forest_coverage_and_habitats(self):
        params = FoliageParams(coverage=0.3, moisture_influence=0.0, treeline=100.0)
        tiers = {"Canopy": FoliageTierParams("Canopy", habitat="Forest", density=100.0),
                 "Clutter": FoliageTierParams("Clutter", habitat="Open", density=100.0, spacing=4.0)}
        fol = place(flat(), tiers, params)
        self.assertAlmostEqual(float((fol.forest > 0.5).mean()), 0.3, delta=0.02)
        n = fol.forest.shape[0]

        def forest_at(xz):
            c = np.clip(np.rint((xz + SIZE / 2) / SIZE * (n - 1)).astype(int), 0, n - 1)
            return fol.forest[c[:, 1], c[:, 0]]

        self.assertGreater(forest_at(fol.tiers["Canopy"].xz).mean(), 0.85)
        self.assertLess(forest_at(fol.tiers["Clutter"].xz).mean(), 0.15)

    def test_lower_tiers_keep_clear_of_trunks(self):
        tiers = {"Canopy": FoliageTierParams("Canopy", habitat="Anywhere", density=150.0, trunk_radius=2.0),
                 "Shrubs": FoliageTierParams("Shrubs", habitat="Anywhere", density=1000.0, spacing=1.0,
                                             trunk_radius=0.5)}
        fol = place(flat(), tiers)
        d, _ = cKDTree(fol.tiers["Canopy"].xz).query(fol.tiers["Shrubs"].xz)
        self.assertGreater(len(fol.tiers["Shrubs"]), 1000)
        self.assertGreaterEqual(d.min(), 2.5 - 1e-4)

    def test_aspect_preference(self):
        _, Z = grid()
        hm = (100.0 - np.abs(Z) * 0.4).astype(np.float32)   # east-west ridge: south and north faces
        params = FoliageParams(coverage=1.0, moisture_influence=0.0, treeline=100.0, sun_azimuth=180.0)
        tiers = single(density=100.0, spacing=3.0, max_slope=60.0, aspect_preference=1.0)
        z = place(hm, tiers, params).tiers["Canopy"].xz[:, 1]
        self.assertGreater((z < -20).sum(), 1000, "sun-facing (south) slope keeps its trees")
        self.assertEqual(int((z > 20).sum()), 0, "shaded north slope has none")
        tiers["Canopy"].aspect_preference = -0.5
        z = place(hm, tiers, params).tiers["Canopy"].xz[:, 1]
        self.assertAlmostEqual((z < -20).sum() / max((z > 20).sum(), 1), 0.5, delta=0.12)

    def test_seeding_cascade(self):
        tiers = {"Canopy": FoliageTierParams("Canopy", habitat="Anywhere", density=3.0, spacing=20.0,
                                             trunk_radius=1.0),
                 "Shrubs": FoliageTierParams("Shrubs", habitat="Anywhere", density=60.0, spacing=2.0,
                                             trunk_radius=0.5)}
        base = place(flat(), tiers)
        tiers["Shrubs"].seeding, tiers["Shrubs"].seed_radius = 1.0, 8.0
        seeded = place(flat(), tiers)
        trees = base.tiers["Canopy"].xz
        np.testing.assert_array_equal(trees, seeded.tiers["Canopy"].xz)
        d0, _ = cKDTree(trees).query(base.tiers["Shrubs"].xz)
        d1, _ = cKDTree(trees).query(seeded.tiers["Shrubs"].xz)
        self.assertLess(np.median(d1), 0.4 * np.median(d0), "shrubs gather around the trees")
        self.assertLess((d1 > 24.0).mean(), 0.01, "almost none in the open with full seeding")
        self.assertTrue((d1 >= 1.5 - 1e-3).all(), "still clear of the trunks")
        # Without earlier trees, seeding changes nothing
        alone = {"Shrubs": tiers["Shrubs"]}
        self.assertEqual(len(place(flat(), alone).tiers["Shrubs"]), len(place(flat(), {"Shrubs": FoliageTierParams(
            "Shrubs", habitat="Anywhere", density=60.0, spacing=2.0, trunk_radius=0.5)}).tiers["Shrubs"]))

    def test_mask_and_road_clearance(self):
        X, _ = grid()
        mask = (X < 0).astype(np.float32)
        road = RoadClearance([(np.array([[-500.0, 0.0], [500.0, 0.0]]), 4.0)], clearance=3.0)
        fol = place(flat(), single(density=200.0), mask=mask, roads=road)
        xz = fol.tiers["Canopy"].xz
        self.assertTrue((xz[:, 0] < 2.0).all(), "outside the mask")
        self.assertGreaterEqual(np.abs(xz[:, 1]).min(), 7.0 - 1e-3, "inside road width + clearance")


def ramp_terrain():
    """Low flat ground (x < -100), a 35 deg slope up to x = 100, then a high plateau."""
    X, _ = grid()
    return (np.clip(X, -100.0, 100.0) * 0.7 + 70.0).astype(np.float32)


def rocks(**kw):
    base = dict(habitat="Rocky", density=60.0, spacing=1.5, trunk_radius=0.5, max_slope=75.0, treeline=0.0,
                clustering=0.0, scatter=0.05, min_slope=20.0, cliff_reach=25.0)
    base.update(kw)
    return FoliageTierParams("Rocks", **base)


class TestRocks(unittest.TestCase):
    def test_rocky_habitat(self):
        """Rocks on steep slopes, at the foot of cliffs and above the treeline; few on low flat ground."""
        hm = ramp_terrain()
        X, _ = grid()
        hm = np.where(X < -100.0, hm, hm + np.clip(X + 100.0, 0.0, 30.0) * 1.5)     # a cliff at the foot
        params = FoliageParams(coverage=1.0, moisture_influence=0.0, treeline=80.0, treeline_fade=3.0)
        xs = place(hm.astype(np.float32), {"Rocks": rocks()}, params).tiers["Rocks"].xz[:, 0]

        def per_ha(lo, hi):
            return ((xs >= lo) & (xs < hi)).sum() / ((hi - lo) * SIZE / 1e4)
        low = per_ha(-500.0, -250.0)
        self.assertLess(low, 10.0, "only the light scatter on low flat ground")
        self.assertGreater(per_ha(-60.0, 90.0), 5 * low, "steep slope")
        self.assertGreater(per_ha(-130.0, -100.0), 5 * low, "talus at the foot of the cliff")
        self.assertGreater(per_ha(200.0, 500.0), 5 * low, "scree above the treeline")

    def test_boulders_and_stones(self):
        tier = rocks(habitat="Anywhere", density=80.0, boulder_fraction=0.25, boulder_spacing=8.0)
        t = place(flat(), {"Rocks": tier}).tiers["Rocks"]
        b, st = t.xz[t.group == 1], t.xz[t.group == 0]
        self.assertAlmostEqual(len(b) / len(t), 0.25, delta=0.05)
        d, _ = cKDTree(b).query(b, k=2)
        self.assertGreaterEqual(d[:, 1].min(), 8.0 - 1e-4)
        d, _ = cKDTree(b).query(st)
        self.assertGreaterEqual(d.min(), 4.0 + 0.5 - 1e-4, "stones keep clear of boulders")
        self.assertLess(np.median(t.scale), 0.5 * (tier.scale_min + tier.scale_max), "mostly small")

    def test_seed_order_and_clutter_clearance(self):
        canopy = FoliageTierParams("Canopy", habitat="Anywhere", density=80.0)
        clutter = FoliageTierParams("Clutter", habitat="Anywhere", density=300.0, spacing=1.0, trunk_radius=0.3)
        r = rocks(habitat="Anywhere", density=40.0, boulder_fraction=0.3, boulder_spacing=6.0)
        without = place(flat(), {"Canopy": canopy, "Clutter": clutter})
        with_rocks = place(flat(), {"Canopy": canopy, "Rocks": r, "Clutter": clutter})
        np.testing.assert_array_equal(without.tiers["Canopy"].xz, with_rocks.tiers["Canopy"].xz)
        t = with_rocks.tiers["Rocks"]
        d, _ = cKDTree(t.xz[t.group == 1]).query(with_rocks.tiers["Clutter"].xz)
        self.assertGreaterEqual(d.min(), 3.0 + 0.3 - 1e-4, "clutter keeps clear of boulders")

    def test_forest_export_types_tilt_and_sink(self):
        hm = ramp_terrain()
        fol = FoliageEntity()
        for t in TIERS:
            fol.set_property(f"{t} Enabled", t == "Rocks")
        fol.set_property("Rocks Item Types", "stone_a")
        fol.set_property("Rocks Boulder Types", "boulder_a, boulder_b")
        fol.set_property("Rocks Align to Slope", 1.0)
        fol.set_property("Rocks Sink %", 50.0)
        fol.process(xp.asarray(hm), terrain_size=SIZE, input_version="v")
        t = fol.foliage.tiers["Rocks"]
        self.assertTrue((t.group == 1).any() and (t.group == 0).any())
        heights_fn = lambda xz: bilinear_heights(hm, xz, SIZE)  # noqa: E731
        with mock.patch.object(beamng, "forest_item_height", lambda cat, name: 2.0):
            lines = beamng.forest_lines([fol], heights_fn, SIZE, sink=0.15, catalog=object())
        self.assertEqual(set(lines), {"stone_a", "boulder_a", "boulder_b"})
        self.assertEqual(len(lines["boulder_a"]) + len(lines["boulder_b"]), int((t.group == 1).sum()))
        on_slope = 0
        for line in (json.loads(l) for ls in lines.values() for l in ls):
            r = np.array(line["rotationMatrix"]).reshape(3, 3)
            np.testing.assert_allclose(r @ r.T, np.eye(3), atol=1e-5)
            x, z = line["pos"][0] - SIZE / 2, line["pos"][1] - SIZE / 2
            ground = float(heights_fn(np.array([[x, z]]))[0])
            self.assertAlmostEqual(ground - line["pos"][2], 0.5 * line["scale"] * 2.0, delta=0.01)
            if -80.0 < x < 80.0:                  # on the 35 deg slope: local Z along its normal
                n = np.array([-0.7, 0.0, 1.0]) / np.hypot(0.7, 1.0)
                self.assertGreater(float(r[2] @ n), 0.999)
                on_slope += 1
        self.assertGreater(on_slope, 50)


    def test_generic_export_files(self):
        from PIL import Image
        from src.core.exporter import export_foliage
        hm = ramp_terrain()
        fol = FoliageEntity()
        fol.process(xp.asarray(hm), terrain_size=SIZE, input_version="v")
        out = tempfile.mkdtemp()
        try:
            ok, msg, files = export_foliage(fol, out, hm, basename="f")
            self.assertTrue(ok, msg)
            names = sorted(os.path.basename(f) for f in files)
            self.assertEqual(names, ["f_foliage.json", "f_foliage_density.png", "f_rocks_density.png"])
            with Image.open(os.path.join(out, "f_rocks_density.png")) as im:
                self.assertEqual(im.mode, "L")
            with open(os.path.join(out, "f_foliage.json")) as f:
                rock = next(t for t in json.load(f)["tiers"] if t["tier"] == "Rocks")
            self.assertTrue(rock["count"] > 0 and 1 in rock["group"])
            self.assertIn("italy_rockface_boulder_1", rock["boulder_types"])
        finally:
            shutil.rmtree(out, ignore_errors=True)


class TestFoliageEntity(unittest.TestCase):
    def scene(self, with_roads=False):
        root = TerrainEntity()
        root.set_property("Resolution", "256")
        gen = GeneratorEntity("Generator")
        gen.set_property("Amplitude", 30.0)
        root.add_child(gen)
        roads = None
        if with_roads:
            roads = RoadNetworkEntity()
            roads.set_property("Routing Resolution", "128")
            root.add_child(roads)
        fol = FoliageEntity()
        root.add_child(fol)
        return root, gen, roads, fol

    def run_scene(self, root):
        hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        return np.array(to_cpu(hm))

    def test_pass_through_and_cache(self):
        import src.core.foliage_entity as module
        root, gen, _, fol = self.scene()
        fol.set_property("Enabled", False)
        without = self.run_scene(root)
        fol.set_property("Enabled", True)
        with mock.patch.object(module, "place_foliage", wraps=module.place_foliage) as placer:
            out = self.run_scene(root)
            np.testing.assert_array_equal(out, without, "foliage must not change the heightmap")
            self.assertGreater(fol.foliage.count(), 0)
            self.run_scene(root)
            self.assertEqual(placer.call_count, 1)
            fol.set_property("Canopy Item Types", "tree_oak_large_a")  # export-only
            self.run_scene(root)
            self.assertEqual(placer.call_count, 1)
            fol.set_property("Seed", 3)
            self.run_scene(root)
            self.assertEqual(placer.call_count, 2)
            gen.set_property("Seed", 9)
            self.run_scene(root)
            self.assertEqual(placer.call_count, 3)

    def test_keeps_clear_of_preceding_roads(self):
        root, _, roads, fol = self.scene(with_roads=True)
        fol.set_property("Road Clearance", 2.0)
        self.run_scene(root)
        self.assertGreater(len(roads.network.roads), 0)
        classes = roads.class_params()
        for tier in fol.foliage.tiers.values():
            if len(tier) == 0:
                continue
            for r in roads.network.roads:
                p = classes[r.cls]
                pts = np.asarray(r.points)
                # distance to segments, sampled finely
                fine = np.concatenate([np.linspace(a, b, 20) for a, b in zip(pts[:-1], pts[1:])])
                d, _ = cKDTree(fine).query(tier.xz)
                self.assertGreaterEqual(d.min(), p.width / 2 + p.shoulder + 2.0 - 0.6)

    def test_on_roads_under_road_surface_mask(self):
        # Rock gardens on trails: a Foliage node that doesn't avoid roads, under a Road Surface mask
        root, _, roads, fol = self.scene(with_roads=True)
        root.remove_child(fol)
        for t in ("Canopy", "Small Trees", "Shrubs", "Clutter"):
            fol.set_property(f"{t} Enabled", False)
        for k, v in {"Avoid Roads": False, "Rocks Habitat": "Anywhere", "Rocks Min Slope": 0.0,
                     "Rocks Density /ha": 800.0, "Rocks Spacing": 1.0, "Rocks Boulder %": 0.0}.items():
            fol.set_property(k, v)
        surface = MaskEntity()
        surface.set_property("Type", "Feature")
        surface.set_property("Feature Type", "Road Surface")
        surface.add_child(fol)
        root.add_child(surface)
        self.run_scene(root)

        m = np.asarray(to_cpu(surface._self_cache[1]))
        expected = np.max([np.asarray(v, np.float32) / 255.0 for v in roads.road_masks.values()], axis=0)
        np.testing.assert_allclose(m, expected, atol=1e-6)
        xz = fol.foliage.tiers["Rocks"].xz
        self.assertGreater(len(xz), 10)
        classes = roads.class_params()
        fine = np.concatenate([np.linspace(a, b, 20) for r in roads.network.roads
                               for a, b in zip(r.points[:-1], r.points[1:])])
        d, _ = cKDTree(fine).query(xz)
        # junction mouths are flared: their corners are road surface too
        widest = max(float(np.max(r.widths)) if r.widths is not None else (r.width or classes[r.cls].width)
                     for r in roads.network.roads)
        # on the surfaces (coverage reaches half a cell past the edge, sampled bilinearly: + 1.5 cells)
        self.assertLessEqual(d.max(), widest / 2 + 1.5 * SIZE / (N - 1))

        # one class only
        surface.set_property("Feature Type", "C Road Surface")
        c_only = np.asarray(to_cpu(surface.road_feature("C", m.shape)))
        np.testing.assert_allclose(c_only, np.asarray(roads.road_masks["C"], np.float32) / 255.0, atol=1e-6)

        # avoiding roads (the default) keeps the road clearance (only the mask's soft fringe is left)
        on_roads = len(xz)
        fol.set_property("Avoid Roads", True)
        self.run_scene(root)
        xz = fol.foliage.tiers["Rocks"].xz
        self.assertLess(len(xz), on_roads / 5)
        for r in roads.network.roads:
            fine = np.concatenate([np.linspace(a, b, 20) for a, b in zip(r.points[:-1], r.points[1:])])
            if len(xz):
                d, _ = cKDTree(fine).query(xz)
                self.assertGreaterEqual(d.min(), r.width / 2 + classes[r.cls].shoulder + 3.0 - 0.6)

    def test_serializer_round_trip(self):
        root, _, _, fol = self.scene()
        fol.set_property("Shrubs Habitat", "Open")
        fol.set_property("Canopy Item Types", "a, b")
        data = json.loads(json.dumps(SceneSerializer.serialize_tree(root)))
        loaded = SceneSerializer.deserialize_tree(data)
        copy = [e for e in loaded.get_children() if isinstance(e, FoliageEntity)][0]
        self.assertEqual(copy.get_property("Shrubs Habitat"), "Open")
        self.assertEqual(copy.tier_params()["Canopy"].types(), ["a", "b"])


class TestBeamNGForest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.level = os.path.join(self.dir, "my_level")
        os.makedirs(os.path.join(self.level, "main", "MissionGroup"))
        os.makedirs(os.path.join(self.level, "forest"))
        os.makedirs(os.path.join(self.level, "art", "forest"))
        with open(os.path.join(self.level, "info.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.level, "art", "forest", "managedItemData.json"), "w") as f:
            json.dump({"tree_a": {"class": "TSForestItemData"}, "rock_a": {"class": "TSForestItemData"}}, f)
        self.original = '{"ctxid":1,"pos":[1,2,3],"rotationMatrix":[1,0,0,0,1,0,0,0,1],"scale":1,"type":"tree_a"}\n'
        with open(os.path.join(self.level, "forest", "tree_a.forest4.json"), "w") as f:
            f.write(self.original)
        with open(os.path.join(self.level, "forest", "bush_x.forest4.json"), "w") as f:
            f.write(self.original.replace("tree_a", "bush_x"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def foliage(self, hm):
        fol = FoliageEntity()
        for t in TIERS:
            fol.set_property(f"{t} Enabled", t in ("Canopy", "Clutter"))
        fol.set_property("Canopy Item Types", "tree_a, tree_unknown")
        fol.set_property("Clutter Item Types", "rock_a")
        fol.process(xp.asarray(hm), terrain_size=SIZE, input_version="v")
        return fol

    def read_lines(self, name):
        with open(os.path.join(self.level, "forest", name)) as f:
            return [json.loads(l) for l in f if l.strip()]

    def test_forest_export(self):
        X, Z = grid()
        hm = (20.0 * np.sin(X / 90.0) + 10.0 * np.cos(Z / 70.0) + 100.0).astype(np.float32)
        fol = self.foliage(hm)
        expected = len(fol.foliage.tiers["Canopy"]) + len(fol.foliage.tiers["Clutter"])
        opts = beamng.BeamNGExportOptions(resolution=256, foliage_sink=0.0)
        for _ in range(2):  # re-export must not duplicate
            ok, msg, files = beamng.export_level(self.level, hm, SIZE, [], opts, [fol])
            self.assertTrue(ok, msg)
        forest = os.listdir(os.path.join(self.level, "forest"))
        self.assertEqual(sorted(forest), ["rock_a.forest4.json", "tree_a.forest4.json",
                                          "tree_unknown.forest4.json"], "replace mode drops the originals")
        self.assertTrue(os.path.exists(os.path.join(self.level, beamng.FOREST_BACKUP, "bush_x.forest4.json")))
        lines = sum((self.read_lines(f) for f in forest), [])
        self.assertEqual(len(lines), expected)
        self.assertTrue(any("tree_unknown" in w for w in opts.warnings))

        # Line schema and placement on the exported terrain
        l0 = lines[0]
        self.assertEqual(set(l0), {"ctxid", "pos", "rotationMatrix", "scale", "type"})
        r = np.array(l0["rotationMatrix"]).reshape(3, 3)
        np.testing.assert_allclose(r @ r.T, np.eye(3), atol=1e-5)
        ter = beamng.read_ter(os.path.join(self.level, "terrano.ter"))
        group = beamng._read_ndjson(os.path.join(self.level, "main", "MissionGroup", "terrano",
                                                 "items.level.json"))
        block = [o for o in group if o["class"] == "TerrainBlock"][0]
        self.assertTrue(any(o["class"] == "Forest" for o in group), "Forest object added when missing")
        heights = block["position"][2] + ter["heights"].astype(np.float64) / 65535.0 * block["maxHeight"]
        sq = block["squareSize"]
        pos = np.array([l["pos"] for l in lines])
        # .ter index = y * size + x, at (x, y) * squareSize
        col, row = pos[:, 0] / sq, pos[:, 1] / sq
        c0, r0 = np.floor(col).astype(int), np.floor(row).astype(int)
        fx, fy = col - c0, row - r0
        c1, r1 = np.minimum(c0 + 1, 255), np.minimum(r0 + 1, 255)
        h = (heights[r0, c0] * (1 - fx) * (1 - fy) + heights[r0, c1] * fx * (1 - fy)
             + heights[r1, c0] * (1 - fx) * fy + heights[r1, c1] * fx * fy)
        np.testing.assert_allclose(pos[:, 2], h, atol=0.05)

    def test_merge_keeps_level_forest(self):
        hm = flat()
        fol = self.foliage(hm)
        opts = beamng.BeamNGExportOptions(resolution=256, forest_mode="merge")
        for _ in range(2):
            ok, msg, _ = beamng.export_level(self.level, hm, SIZE, [], opts, [fol])
            self.assertTrue(ok, msg)
        trees = self.read_lines("tree_a.forest4.json")
        self.assertEqual(trees[0]["pos"], [1, 2, 3], "original instance kept first")
        n_ours = int((fol.foliage.tiers["Canopy"].type_index(2) == 0).sum())
        self.assertEqual(len(trees), 1 + n_ours, "merge is idempotent across exports")
        self.assertEqual(len(self.read_lines("bush_x.forest4.json")), 1)


if __name__ == "__main__":
    unittest.main()


class TestRows(unittest.TestCase):
    def _plane(self, grade):
        X, Z = grid()
        return (grade * Z).astype(np.float32)

    def test_rows_follow_the_contours(self):
        from src.core.foliage import ROW_BASE_STEP
        for grade in (0.12, 0.45):
            hm = self._plane(grade)
            fol = place(hm, single("Shrubs", density=5000.0, spacing=2.5, row_spacing=2.0, row_width=0.4))
            t = fol.tiers["Shrubs"]
            self.assertGreater(len(t), 1000)
            # The height step between rows is ROW_BASE_STEP over a power of two, chosen so the rows lie
            # 2 m / sqrt(2) .. 2 m * sqrt(2) apart in plan
            step = ROW_BASE_STEP / 2.0 ** np.round(np.log2(ROW_BASE_STEP / (grade * 2.0)))
            self.assertTrue(2.0 / np.sqrt(2) - 1e-6 <= step / grade <= 2.0 * np.sqrt(2) + 1e-6)
            h = bilinear_heights(hm, t.xz, SIZE)
            inner = (np.abs(t.xz) < SIZE / 2 - 30).all(axis=1)       # away from the smoothed edges
            off = np.abs(h - np.round(h / step) * step)[inner] / grade
            self.assertLessEqual(off.max(), 0.2 + 0.05)
            # every row is used, and the rows are turned along the contour (model +X along x here)
            levels = np.unique(np.round(h[inner] / step))
            self.assertGreater(len(levels), 0.9 * (np.ptp(h[inner]) / step))
            self.assertLess(np.abs(np.sin(t.yaw[inner])).max(), np.sin(np.radians(5.0)))
            # along a row, instances keep the spacing
            row = np.round(h / step)
            for lv in levels[:5]:
                xs = np.sort(t.xz[row == lv, 0])
                self.assertGreaterEqual(np.diff(xs).min(), 2.5 - 0.5)   # width 0.4: chord >= spacing - width

    def test_rows_end_where_the_slope_steepens(self):
        X, Z = grid()
        # gentle below z = 0, three times steeper above: half the rows stop at the break
        hm = np.where(Z < 0, 0.12 * Z, 0.36 * Z).astype(np.float32)
        fol = place(hm, single("Shrubs", density=5000.0, spacing=2.5, row_spacing=2.0, row_width=0.4))
        z = fol.tiers["Shrubs"].xz[:, 1]
        z = z[np.abs(fol.tiers["Shrubs"].xz[:, 0]) < SIZE / 2 - 30]
        gentle = np.histogram(z[(z > -300) & (z < -100)], bins=200)[0]
        steep = np.histogram(z[(z > 100) & (z < 300)], bins=200)[0]
        rows = lambda hist: int(((hist[1:] > 0) & (hist[:-1] == 0)).sum())   # runs of occupied 1 m bins
        self.assertGreater(rows(gentle), 50)
        self.assertGreater(rows(steep), 50)
        self.assertLess(abs(rows(gentle) - rows(steep)) / rows(gentle), 0.5)

    def test_entity_properties(self):
        e = FoliageEntity()
        e.set_property("Shrubs Row Spacing", 2.2)
        e.set_property("Shrubs Row Width", 0.3)
        tp = e.tier_params()["Shrubs"]
        self.assertEqual((tp.row_spacing, tp.row_width), (2.2, 0.3))
        self.assertEqual(e.tier_params()["Canopy"].row_spacing, 0.0)
