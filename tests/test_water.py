import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from src.core.backend import xp, to_cpu, to_device
from src.core.scene import Entity, EntityType, TerrainEntity
from src.core.water import WaterParams, generate_water, tile_blocks
from src.core.water_entity import WaterEntity
from src.core.foliage_entity import FoliageEntity
from src.core.serializer import SceneSerializer
from src.core.exporter import export_water
from src.exporters import beamng

SIZE = 2000.0
N = 256


def grid(n=N, size=SIZE):
    x = np.linspace(-size / 2, size / 2, n)
    return np.meshgrid(x, x)  # X (cols), Z (rows)


class FixedTerrain(Entity):
    """Generator stand-in that writes a given heightmap."""

    def __init__(self, hm):
        super().__init__("Fixed", entity_type=EntityType.GENERATOR)
        self.hm = np.asarray(hm, np.float32)

    def on_process(self, heightmap, mask, terrain_size):
        heightmap[:] = to_device(self.hm)


def valley():
    X, Z = grid()
    return (0.08 * np.abs(X) - 0.03 * Z + 200.0).astype(np.float32)  # V valley draining to +z


def bowl():
    X, Z = grid()
    r = np.hypot(X, Z)
    return (60.0 - 40.0 * np.exp(-(r / 250.0) ** 2) + 0.01 * X).astype(np.float32)


class TestWaterCore(unittest.TestCase):
    def test_river_follows_valley(self):
        hm = valley()
        out, ws = generate_water(hm, SIZE, WaterParams(lakes=False, river_min_catchment=0.2))
        self.assertTrue((out <= hm + 1e-4).all(), "carving only lowers the terrain")
        self.assertGreater(len(ws.rivers), 0)
        main = max(ws.rivers, key=lambda r: r.length())
        self.assertGreater(main.length(), 0.5 * SIZE)
        cell = SIZE / (N - 1)
        self.assertLess(np.median(np.abs(main.points[:, 0])), 2 * cell, "river runs along the valley floor")
        self.assertTrue(np.all(np.diff(main.surface) <= 1e-9), "surface never rises downstream")
        self.assertTrue(np.all(np.diff(main.points[:, 1]) > -1.0), "flows towards +z")
        self.assertGreaterEqual(main.width[-1], main.width[0])
        # Bed below the water surface along the channel
        from src.core.foliage import sample_grid
        mid = slice(len(main.points) // 4, 3 * len(main.points) // 4)
        bed = sample_grid(out, main.points[mid], SIZE)
        self.assertTrue(np.all(bed < main.surface[mid] - 0.2))

    def test_lake_fills_basin_without_spilling(self):
        hm = bowl()
        out, ws = generate_water(hm, SIZE, WaterParams(rivers=False))
        lakes = [b for b in ws.bodies if b.kind == "lake"]
        self.assertEqual(len(lakes), 1)
        lake = lakes[0]
        self.assertLess(lake.level, float(hm.max()))
        self.assertGreater(lake.level, float(hm.min()) + 5.0)
        X, Z = grid()
        wet = ws.wet(N)
        self.assertTrue(wet.any())
        self.assertLess(np.hypot(X, Z)[wet].max(), 600.0, "water stays in the bowl")
        # Every block: terrain below the level inside it belongs to the lake
        cell = SIZE / (N - 1)
        for x0, z0, x1, z1, bottom in lake.blocks:
            self.assertLess(bottom, lake.level)
            inside = (X > x0 + 0.5 * cell) & (X < x1 - 0.5 * cell) & (Z > z0 + 0.5 * cell) & (Z < z1 - 0.5 * cell)
            low = inside & (out < lake.level - 0.01)
            self.assertTrue(wet[low].all())
        area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in lake.blocks)
        self.assertGreater(area, 0.7 * lake.area)

    def test_tile_blocks_skip_spill(self):
        n = 64
        carved = np.zeros((n, n), np.float32)
        region = np.zeros((n, n), bool)
        region[10:30, 10:30] = True
        carved[40:50, 10:30] = -5.0  # another hollow below the level, not part of the lake
        blocks = tile_blocks(region, 1.0, carved, 63.0, 32.0)
        self.assertTrue(blocks)
        for x0, z0, x1, z1, _b in blocks:
            self.assertLess(z1, 40 - 31.5 + 0.5, "no block over the other hollow")

    def test_sea_and_swamps(self):
        X, Z = grid()
        hm = (0.012 * np.abs(X) + 0.004 * Z + 50.0).astype(np.float32)  # broad, gentle valley
        sea = float(np.percentile(hm, 5))
        out, ws = generate_water(hm, SIZE, WaterParams(rivers=False, lakes=False, sea=True, sea_level=sea,
                                                       swamps=True, swamp_wetness=0.6, swamp_coverage=100.0))
        self.assertEqual(ws.sea_level, sea)
        wet = ws.wet(N)
        self.assertTrue(wet[out < sea - 0.05].all())
        swamps = [b for b in ws.bodies if b.kind == "swamp"]
        self.assertTrue(swamps, "wet flat valley floor gets swamps")
        for b in swamps:
            x0, z0, x1, z1, _bottom = b.blocks[0]
            self.assertLess(abs((x0 + x1) / 2), 400.0, "swamps sit on the valley floor")


class TestWaterEntity(unittest.TestCase):
    def scene(self, hm, *extra):
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        root.add_child(FixedTerrain(hm))
        water = WaterEntity()
        water.set_property("Min Catchment (km2)", 0.2)
        root.add_child(water)
        for e in extra:
            root.add_child(e)
        return root, water

    def run_scene(self, root):
        hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        return np.array(to_cpu(hm))

    def test_cache_and_serializer(self):
        import src.core.water_entity as module
        root, water = self.scene(valley())
        with mock.patch.object(module, "generate_water", wraps=module.generate_water) as gen:
            self.run_scene(root)
            self.run_scene(root)
            self.assertEqual(gen.call_count, 1)
            water.set_property("Sea", True)
            self.run_scene(root)
            self.assertEqual(gen.call_count, 2)
        water.set_property("Max Width", 25.0)
        data = json.loads(json.dumps(SceneSerializer.serialize_tree(root)))
        copy = [e for e in SceneSerializer.deserialize_tree(data).get_children() if isinstance(e, WaterEntity)][0]
        self.assertEqual(copy.params().max_width, 25.0)
        self.assertTrue(copy.params().sea)

    def test_foliage_avoids_water(self):
        fol = FoliageEntity()
        fol.set_property("Forest Coverage %", 100.0)
        fol.set_property("Water Clearance", 3.0)
        root, water = self.scene(bowl(), fol)
        self.run_scene(root)
        wet = water.water.wet(N)
        self.assertTrue(wet.any())
        from src.core.foliage import sample_grid
        total = 0
        for tier in fol.foliage.tiers.values():
            if len(tier):
                total += len(tier)
                self.assertEqual(int((sample_grid(wet.astype(np.float32), tier.xz, SIZE, order=0) > 0.5).sum()), 0)
        self.assertGreater(total, 0)


    def test_ground_cover_bed_under_water(self):
        from src.core.ground_cover_entity import GroundCoverEntity
        from src.core.ground_cover import MAX_LAYERS
        from src.core.water import water_distance
        gc = GroundCoverEntity().ensure_layers()
        gc.set_property("L1 Grass", "italy/small_grass_green_close")
        root, water = self.scene(bowl(), gc)
        self.run_scene(root)
        wd = water_distance([water], N, SIZE)
        wet = wd <= 0
        self.assertTrue(wet.any())
        idx = gc.index_map
        self.assertTrue((idx[wet] == MAX_LAYERS).all(), "every underwater pixel is lake bed")
        self.assertTrue((idx[(wd > 0) & (wd <= 1.0)] == MAX_LAYERS).all(), "plus the margin")
        self.assertFalse((idx[wd > 6.0] == MAX_LAYERS).any())
        bed = gc.layer_params()[MAX_LAYERS]
        self.assertEqual((bed.name, bed.material), ("Underwater", "Mud"))
        self.assertEqual([i for i, *_ in gc.grass_presets()], [0, 1, 2, 3, 4, 6], "the bed grows no grass")
        layers, mats = beamng.terrain_layer_map([], N, "Grass", [gc])
        self.assertTrue((layers[wet] == mats.index("Mud")).all())
        # Grass on the bed's material would grow under water: the export says so
        gc.set_property("L6 Grass", "italy/weed_02")
        self.assertEqual(gc.underwater_conflicts(), [5])
        gc.set_property("Underwater Grass", "italy/weed_02")
        self.assertIn(MAX_LAYERS, [i for i, *_ in gc.grass_presets()])
        gc.set_property("Underwater Bed", False)
        self.run_scene(root)
        self.assertFalse((gc.index_map == MAX_LAYERS).any())
        self.assertEqual(gc.underwater_conflicts(), [])


class TestWaterExport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(self.level, "main", "MissionGroup"))
        with open(os.path.join(self.level, "info.json"), "w") as f:
            f.write("{}")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_beamng_objects(self):
        X, Z = grid()
        hm = (bowl() + 0.03 * Z).astype(np.float32)  # basin plus drainage for a river
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        root.add_child(FixedTerrain(hm))
        water = WaterEntity()
        water.set_property("Min Catchment (km2)", 0.2)
        water.set_property("Sea", True)
        water.set_property("Sea Level", float(hm.min()) - 1.0)
        water.set_property("Lake Min Area (ha)", 0.5)
        water.set_property("Lake Min Depth", 1.0)
        root.add_child(water)
        out, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        out = np.array(to_cpu(out))
        ws = water.water
        self.assertTrue(ws.rivers)

        # The level already has a WaterPlane
        with open(os.path.join(self.level, "main", "MissionGroup", "items.level.json"), "w") as f:
            f.write(json.dumps({"name": "WaterPlane_1", "class": "WaterPlane", "position": [0, 0, 5]}) + "\n")
        ok, msg, _ = beamng.export_level(self.level, out, SIZE, options=beamng.BeamNGExportOptions(resolution=N),
                                         water_entities=[water])
        self.assertTrue(ok, msg)
        self.assertIn("already has a WaterPlane", msg)
        with open(os.path.join(self.level, "main", "MissionGroup", "terrano", "items.level.json")) as f:
            items = [json.loads(l) for l in f if l.strip()]
        rivers = [o for o in items if o["class"] == "River"]
        blocks = [o for o in items if o["class"] == "WaterBlock"]
        planes = [o for o in items if o["class"] == "WaterPlane"]
        self.assertEqual(len(rivers), len(ws.rivers))
        for r in rivers:
            self.assertTrue(all(len(nd) == 8 and nd[3] > 0 and nd[4] > 0 for nd in r["nodes"]))
            self.assertEqual(r["position"], r["nodes"][0][:3])
            # flowing: ripples and foam scroll downstream (a still surface without them)
            ripples = r["Ripples (texture animation)"]
            self.assertEqual(len(ripples), 3)
            self.assertTrue(all(rp["rippleSpeed"] != 0 and rp["rippleDir"][1] > 0 for rp in ripples))
            self.assertGreater(r["overallRippleMagnitude"], 0)
            self.assertTrue(r["rippleTex"].startswith("core/art/water/"))
        self.assertNotIn("changed the terrain around its rivers", msg)
        n_blocks = sum(len(b.blocks) for b in ws.bodies)
        self.assertEqual(len(blocks), n_blocks)
        levels = {round(b.level, 4) for b in ws.bodies}
        for b in blocks:
            self.assertIn(round(b["position"][2], 4), levels)
            self.assertTrue(all(v > 0 for v in b["scale"]))
            self.assertTrue(0 <= b["position"][0] <= SIZE and 0 <= b["position"][1] <= SIZE)
        self.assertEqual(len(planes), 1)
        self.assertAlmostEqual(planes[0]["position"][2], float(hm.min()) - 1.0, places=3)
        lakes = [o for o in blocks if "_lake_" in o["name"]]
        self.assertTrue(lakes and all(o["baseColor"] == beamng.WATER_TEMPLATE["baseColor"] for o in lakes))
        # Lake Color (export-only) tints the lakes' WaterBlocks, e.g. muddy tanks
        water.set_property("Lake Color", "#7a6040")
        objs, _ = beamng.water_objects([water], SIZE, "g")
        lakes = [o for o in objs if "_lake_" in o["name"]]
        self.assertTrue(lakes and all(o["baseColor"] == [122, 96, 64, 255] for o in lakes))
        self.assertTrue(all(o["baseColor"] == beamng.RIVER_TEMPLATE["baseColor"] for o in objs
                            if o["class"] == "River"))

        ok, msg, files = export_water(water, self.dir)
        self.assertTrue(ok, msg)
        with open(files[0]) as f:
            data = json.load(f)
        self.assertEqual(len(data["rivers"]), len(ws.rivers))


class TestWaterAfterEdits(unittest.TestCase):
    """Nodes after a Water node that change the heights make its rivers sink or float."""

    def scene(self, noise_mask=False):
        from src.core.scene import MaskEntity
        X, Z = grid()
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        root.add_child(FixedTerrain(valley()))
        water = WaterEntity()
        water.set_property("Min Catchment (km2)", 0.2)
        water.set_property("Lakes", False)
        root.add_child(water)
        noise = FixedNoise((2.0 * np.sin(X / 23.0) * np.sin(Z / 31.0)).astype(np.float32))
        if noise_mask:
            m = MaskEntity("Mask")
            m.set_property("Type", "Feature")
            m.set_property("Feature Type", "Water")
            m.set_property("Invert", True)
            m.add_child(noise)
            root.add_child(m)
        else:
            root.add_child(noise)
        out, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        self.root = root
        return np.array(to_cpu(out)), water

    def warnings(self, hm, water):
        from src.core.foliage import bilinear_heights
        return beamng.river_mismatch_warnings([water], lambda xz: bilinear_heights(hm, xz, SIZE))

    def test_warns_when_noise_moves_the_river_banks(self):
        hm, water = self.scene()
        w = self.warnings(hm, water)
        self.assertEqual(len(w), 1)
        self.assertIn("Feature Type: Water", w[0])

    def test_inverted_water_mask_keeps_rivers_intact(self):
        hm, water = self.scene(noise_mask=True)
        self.assertEqual(self.warnings(hm, water), [])

    def test_water_feature_is_soft(self):
        from src.core.scene import MaskEntity, WATER_FEATURE_REACH
        _hm, water = self.scene()
        m = MaskEntity("Mask")
        m.set_property("Type", "Feature")
        m.set_property("Feature Type", "Water")
        self.root.add_child(m)
        mask = np.asarray(to_cpu(m.generate_mask(np.zeros((N, N), np.float32), SIZE)))
        wet = water.water.wet(N)
        self.assertTrue(np.all(mask[wet] > 0.99))
        self.assertTrue(((mask > 0.05) & (mask < 0.95)).any())
        from src.core.water import water_distance
        far = water_distance([water], N, SIZE) > WATER_FEATURE_REACH + SIZE / (N - 1)
        self.assertTrue(np.all(mask[far] == 0))


class FixedNoise(Entity):
    """Adds a fixed height field (detail noise after the Water node)."""

    def __init__(self, add):
        super().__init__("Noise", entity_type=EntityType.GENERATOR)
        self.add = np.asarray(add, np.float32)

    def on_process(self, heightmap, mask, terrain_size):
        m = 1.0 if mask is None else mask
        heightmap += to_device(self.add) * m



class TestRiverSources(unittest.TestCase):
    def test_sources_taper(self):
        from src.core.water import SOURCE_TIP
        _out, ws = generate_water(valley(), SIZE, WaterParams(lakes=False, river_min_catchment=0.2))
        tapered = 0
        for r in ws.rivers:
            if r.width[0] < 0.5 * r.width[min(len(r.width) - 1, len(r.width) // 2)]:
                tapered += 1
                self.assertLess(r.width[0], (SOURCE_TIP + 0.05) * r.width.max())
                self.assertTrue(np.all(np.diff(r.width[:5]) >= -1e-9))      # widens downstream from the tip
        self.assertGreater(tapered, 0)


if __name__ == "__main__":
    unittest.main()
