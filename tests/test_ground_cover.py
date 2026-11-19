import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, GeneratorEntity
from src.core.ground_cover import (GroundLayerParams, UNPAINTED, paint_ground_cover, preview_rgb,
                                   parse_color)
from src.core.ground_cover_entity import GroundCoverEntity
from src.core.foliage_entity import FoliageEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.serializer import SceneSerializer
from src.core.exporter import export_ground_cover
from src.exporters import beamng

SIZE = 1000.0
N = 256
DRY = np.zeros((64, 64), np.float32)


def grid(n=N):
    x = np.linspace(-SIZE / 2, SIZE / 2, n)
    return np.meshgrid(x, x)  # X (cols), Z (rows)


def paint(hm, layers, **kw):
    return paint_ground_cover(hm, SIZE, layers, moisture=kw.pop("moisture", DRY), **kw)


class TestPainting(unittest.TestCase):
    def test_slope_and_height_filters_and_order(self):
        X, _ = grid()
        hm = np.where(X > 0, X * 1.5, 0.0).astype(np.float32)  # flat left, ~56 degree slope right
        layers = [GroundLayerParams("base", material="Grass"),
                  GroundLayerParams("rock", material="ROCK", slope_min=40.0, blend=0.0)]
        idx = paint(hm, layers)
        self.assertTrue((idx[:, : N // 2 - 4] == 0).all(), "flat ground keeps the base layer")
        self.assertTrue((idx[:, N // 2 + 6:] == 1).all(), "top layer paints over the base on steep ground")

        hm = ((X + SIZE / 2) * 0.1).astype(np.float32)  # 0..100 m ramp
        idx = paint(hm, [GroundLayerParams("high", height_min=50.0, blend=0.0)])
        self.assertTrue((idx[:, : N // 2 - 2] == UNPAINTED).all())
        self.assertTrue((idx[:, N // 2 + 2:] == 0).all())

    def test_coverage_and_mask(self):
        flat = np.zeros((N, N), np.float32)
        idx = paint(flat, [GroundLayerParams("patchy", coverage=30.0, noise_scale=80.0)])
        self.assertAlmostEqual(float((idx == 0).mean()), 0.30, delta=0.04)

        X, _ = grid()
        mask = (X < 0).astype(np.float32)
        idx = paint(flat, [GroundLayerParams("base")], mask=mask)
        self.assertTrue((idx[:, N // 2 + 1:] == UNPAINTED).all())
        self.assertTrue((idx[:, : N // 2 - 1] == 0).all())

    def test_moisture_and_road_distance(self):
        flat = np.zeros((N, N), np.float32)
        _, Z = grid()
        wet = np.tile(np.linspace(0, 1, 64, dtype=np.float32)[:, None], (1, 64))  # dry north .. wet south
        idx = paint(flat, [GroundLayerParams("mud", moisture_min=0.7, blend=0.0)], moisture=wet)
        rows_wet = (idx == 0).mean(axis=1)
        self.assertEqual(rows_wet[: N // 2].max(), 0.0)
        self.assertEqual(rows_wet[-N // 5:].min(), 1.0)

        dist = np.abs(Z).astype(np.float32)  # "road" along z = 0
        idx = paint(flat, [GroundLayerParams("verge", road_max=10.0, blend=0.0)], road_distance=dist)
        painted = np.abs(Z[idx == 0])
        self.assertLessEqual(painted.max(), 10.0 + SIZE / (N - 1))
        idx = paint(flat, [GroundLayerParams("verge", road_max=10.0)], road_distance=None)
        self.assertTrue((idx == UNPAINTED).all(), "near-road layer matches nothing without roads")

    def test_aspect(self):
        X, Z = grid()
        # A ridge running east-west: the south half faces south (sun at 180), the north half north
        hm = (100.0 - np.abs(Z) * 0.5).astype(np.float32)
        sunny = paint(hm, [GroundLayerParams("sunny", aspect="Sun-facing Slopes", blend=0.0)], sun_azimuth=180.0)
        self.assertTrue((sunny[: N // 2 - 4] == 0).all(), "south slope (rows run north)")
        self.assertTrue((sunny[N // 2 + 4:] == UNPAINTED).all())
        shade = paint(hm, [GroundLayerParams("shade", aspect="Shaded Slopes", blend=0.0)], sun_azimuth=180.0)
        self.assertTrue((shade[N // 2 + 4:] == 0).all())
        east = paint(hm, [GroundLayerParams("e", aspect="Sun-facing Slopes", blend=0.0)], sun_azimuth=90.0)
        self.assertTrue((east == UNPAINTED).all(), "neither side faces east")
        flat = paint(np.zeros((N, N), np.float32), [GroundLayerParams("f", aspect="Shaded Slopes")])
        self.assertTrue((flat == UNPAINTED).all(), "flat ground faces nowhere")

    def test_erosion_maps(self):
        X, _ = grid()
        flow = np.zeros((128, 128), np.float32)
        flow[:, 60:68] = 0.9                                  # a channel down the middle
        hm = np.zeros((N, N), np.float32)
        layers = [GroundLayerParams("base"), GroundLayerParams("gravel", erosion="Flow", erosion_min=0.5, blend=0.0)]
        idx = paint(hm, layers, erosion={"flow": flow})
        self.assertTrue((idx[:, 122:134] == 1).all())
        self.assertTrue((idx[:, :110] == 0).all() and (idx[:, 146:] == 0).all())
        self.assertTrue((paint(hm, layers) == 0).all(), "no erosion upstream: no flow")
        dep = paint(hm, [GroundLayerParams("d", erosion="Deposition", erosion_min=0.0, erosion_max=0.5, blend=0.0)],
                    erosion={"deposition": 1.0 - flow})
        self.assertTrue((dep[:, 122:134] == 0).all() and (dep[:, :110] == UNPAINTED).all(), "upper bound")

    def test_preview_colours(self):
        idx = np.array([[0, 1], [UNPAINTED, 1]], np.uint8)
        rgb = preview_rgb(idx, [parse_color("#ff0000"), parse_color("#00ff00")])
        np.testing.assert_allclose(rgb[0, 0], [1, 0, 0])
        np.testing.assert_allclose(rgb[1, 0], [1, 1, 1])


class TestGroundCoverEntity(unittest.TestCase):
    def scene(self):
        root = TerrainEntity()
        gen = GeneratorEntity("Generator")
        gen.set_property("Amplitude", 30.0)
        gen.set_property("Scale", 300.0)
        root.add_child(gen)
        roads = RoadNetworkEntity()
        roads.set_property("Routing Resolution", "128")
        root.add_child(roads)
        fol = FoliageEntity()
        root.add_child(fol)
        gc = GroundCoverEntity()
        root.add_child(gc)
        return root, gen, roads, fol, gc

    def run_scene(self, root):
        hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        return np.array(to_cpu(hm))

    def test_uses_preceding_foliage_and_roads(self):
        root, _, roads, fol, gc = self.scene()
        self.run_scene(root)
        idx = gc.index_map
        forest = np.array(fol.foliage.forest)
        from src.core.foliage import _resize
        forest = _resize(forest, N)
        forest_layer = 3  # forest_floor
        self.assertGreater((idx[forest > 0.9] == forest_layer).mean(), 0.6)
        self.assertLess((idx[forest < 0.1] == forest_layer).mean(), 0.02)
        verge = 4  # dirt_grass within 4 m of roads
        road_px = np.zeros((N, N), bool)
        for m in roads.road_masks.values():
            road_px |= m >= 128
        self.assertTrue(road_px.any())
        from scipy import ndimage
        far = ndimage.distance_transform_edt(~road_px) * SIZE / (N - 1) > 12.0
        self.assertEqual(int((idx[far] == verge).sum()), 0)

    def test_reads_preceding_erosion(self):
        from src.core.scene import FilterEntity
        root, _, roads, fol, gc = self.scene()
        ero = FilterEntity("Erosion")
        ero.set_property("Type", "Erosion")
        root.add_child(ero, 1)                               # after the generator, before the ground cover
        gc.set_property("L2 Erosion Map", "Flow")
        gc.set_property("L2 Erosion Min", 0.4)
        gc.set_property("L2 Coverage %", 100.0)
        gc.set_property("L2 Blend", 0.0)
        self.run_scene(root)
        self.assertIsNotNone(ero.erosion_maps)
        from src.core.foliage import _resize
        flow = _resize(ero.erosion_maps["flow"], N)
        painted = gc.index_map == 1
        self.assertGreater(painted.sum(), 0)
        self.assertGreater(float(flow[painted].mean()), 0.4)

    def test_terrain_decals(self):
        from src.exporters.ground_decals import plan_ground_decals, ground_decal_rows
        from src.core.ground_cover import road_distance_field
        root, _, roads, fol, gc = self.scene()
        self.run_scene(root)
        layers = gc.layer_params()
        self.assertEqual(layers[3].decals, ("nat_decals_fallen_leaves_01_decal",))
        for i in range(8):
            gc.set_property(f"L{i + 1} Decals /ha", 0.0)
        gc.set_property("L4 Decals /ha", 40.0)
        gc.set_property("L4 Decal Size", 3.0)
        dist = road_distance_field([roads], N, SIZE)
        plan, warn = plan_ground_decals(gc, SIZE, lambda name: 4, seed=3, road_distance=dist)
        self.assertEqual(warn, [])
        cell = SIZE / (N - 1)
        area = (gc.index_map == 3).sum() * cell * cell / 1e4
        self.assertTrue(0.3 * 40 * area < len(plan.decals) < 1.2 * 40 * area, (len(plan.decals), area))
        xz = np.array([d.xz for d in plan.decals])
        px = np.round((xz + SIZE / 2) / SIZE * (N - 1)).astype(int)
        self.assertGreater((gc.index_map[px[:, 1], px[:, 0]] == 3).mean(), 0.97, "on the forest floor")
        self.assertTrue((dist[px[:, 1], px[:, 0]] > 2.0).all(), "off the roads")
        self.assertGreater(len({d.rect for d in plan.decals}), 1)
        again, _ = plan_ground_decals(gc, SIZE, lambda name: 4, seed=3, road_distance=dist)
        np.testing.assert_array_equal(xz, [d.xz for d in again.decals])
        rows, count, _w = ground_decal_rows([gc], [roads], SIZE, lambda p: np.zeros(len(p)))
        self.assertEqual(list(rows), ["nat_decals_fallen_leaves_01_decal"])
        self.assertEqual(len(rows["nat_decals_fallen_leaves_01_decal"]), count)
        with mock.patch("src.exporters.ground_decals.MAX_GROUND_DECALS", 10):
            capped, warn = plan_ground_decals(gc, SIZE, seed=3, road_distance=dist)
            self.assertLessEqual(len(capped.decals), 10)
            self.assertTrue(warn)

    def test_pass_through_and_cache(self):
        import src.core.ground_cover_entity as module
        root, gen, _, fol, gc = self.scene()
        gc.set_property("Enabled", False)
        without = self.run_scene(root)
        gc.set_property("Enabled", True)
        with mock.patch.object(module, "paint_ground_cover", wraps=module.paint_ground_cover) as painter:
            np.testing.assert_array_equal(self.run_scene(root), without)
            self.assertEqual(painter.call_count, 1)
            gc.set_property("L1 Preview Color", "#ff00ff")  # display-only
            gc.set_property("L1 Material", "Grass3")         # export-only
            self.run_scene(root)
            self.assertEqual(painter.call_count, 1)
            base = np.argwhere(gc.index_map == 0)
            self.assertGreater(len(base), 0)
            r, c = base[0]
            np.testing.assert_allclose(gc.preview()[r, c], [1.0, 0.0, 1.0])  # recoloured without repainting
            fol.set_property("Forest Coverage %", 20.0)       # foliage doesn't change the heightmap version
            self.run_scene(root)
            self.assertEqual(painter.call_count, 2)
            gc.set_property("L7 Slope Min", 20.0)
            self.run_scene(root)
            self.assertEqual(painter.call_count, 3)

    def test_serializer_round_trip(self):
        root, _, _, _, gc = self.scene()
        gc.set_property("L3 Forest", "Forest Edge")
        gc.set_property("L5 Material", "Dirt2")
        data = json.loads(json.dumps(SceneSerializer.serialize_tree(root)))
        copy = [e for e in SceneSerializer.deserialize_tree(data).get_children()
                if isinstance(e, GroundCoverEntity)][0]
        self.assertEqual(copy.get_property("L3 Forest"), "Forest Edge")
        self.assertEqual(copy.layer_params()[4].material, "Dirt2")


class TestGroundCoverExport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_exports(self):
        root = TerrainEntity()
        gen = GeneratorEntity("Generator")
        gen.set_property("Amplitude", 30.0)
        root.add_child(gen)
        roads = RoadNetworkEntity()
        roads.set_property("Routing Resolution", "128")
        root.add_child(roads)
        gc = GroundCoverEntity()
        root.add_child(gc)
        hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        hm = np.array(to_cpu(hm))

        ok, msg, files = export_ground_cover(gc, self.dir)
        self.assertTrue(ok, msg)
        self.assertEqual(len(files), 3)
        with open(files[2]) as f:
            legend = json.load(f)
        self.assertAlmostEqual(sum(l["coverage"] for l in legend["layers"]), 1.0, places=3)

        level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(level, "main", "MissionGroup"))
        os.makedirs(os.path.join(level, "art", "terrains"))
        with open(os.path.join(level, "info.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(level, "art", "terrains", "main.materials.json"), "w") as f:
            json.dump({"Grass_mat": {"class": "TerrainMaterial", "internalName": "Grass"}}, f)
        ok, msg, _ = beamng.export_level(level, hm, SIZE, [roads], beamng.BeamNGExportOptions(resolution=N),
                                         ground_entities=[gc])
        self.assertTrue(ok, msg)
        self.assertIn("not found in the level", msg)
        ter = beamng.read_ter(os.path.join(level, "terrano.ter"))
        mats = ter["materials"]
        layers = ter["layers"]
        # Ground cover materials appear where painted; road surfaces win
        on_road = np.zeros((N, N), bool)
        for c, m in roads.road_masks.items():      # the road material covers the shoulders too
            on_road |= beamng._road_paint(m >= 128, roads.class_params()[c].shoulder, SIZE, N)
        for i, layer in enumerate(gc.layer_params()):
            painted = (gc.index_map == i) & ~on_road
            if painted.sum() > 50 and layer.material in mats:
                share = (layers[painted] == mats.index(layer.material)).mean()
                self.assertGreater(share, 0.8, layer.material)
        a = roads.road_masks["A"] >= 128
        self.assertTrue((layers[a] == mats.index(roads.class_params()["A"].terrain_material)).all())


if __name__ == "__main__":
    unittest.main()
