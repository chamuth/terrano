"""Keep Out masks, locked placements and species by ground material."""
import shutil
import tempfile
import unittest

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, GeneratorEntity, MaskEntity
from src.core.foliage import FoliageTierParams, ground_material_map, materials_at
from src.core.foliage_entity import FoliageEntity, parse_material_types
from src.core.ground_cover_entity import GroundCoverEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.roadside_entity import RoadsideEntity
from src.core.serializer import SceneSerializer
from src.exporters import beamng

SIZE = 1000.0
N = 256


def run(root):
    hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
    return np.array(to_cpu(hm))


def keep_out_circle(x=0.0, y=0.0, size=400.0):
    m = MaskEntity("Village")
    m.set_property("Type", "Primitive")
    m.set_property("Primitive Shape", "Circle")
    m.set_property("Size", size)
    m.set_property("X", x)
    m.set_property("Y", y)
    m.set_property("Keep Out", True)
    return m


def inside(xz, x=0.0, y=0.0, r=200.0):
    xz = np.asarray(xz, np.float64).reshape(-1, 2)
    return np.hypot(xz[:, 0] - x, xz[:, 1] - y) < r


def scene(keep=True):
    root = TerrainEntity()
    root.set_property("Resolution", "256")
    gen = GeneratorEntity("Generator")
    gen.set_property("Amplitude", 30.0)
    root.add_child(gen)
    mask = keep_out_circle() if keep else None
    if mask is not None:
        root.add_child(mask)
    roads = RoadNetworkEntity()
    roads.set_property("Routing Resolution", "128")
    root.add_child(roads)
    fol = FoliageEntity()
    root.add_child(fol)
    gc = GroundCoverEntity().ensure_layers()
    root.add_child(gc)
    side = RoadsideEntity()
    root.add_child(side)
    return root, gen, mask, roads, fol, gc, side


class TestKeepOut(unittest.TestCase):
    def test_everything_procedural_stays_out(self):
        root, gen, mask, roads, fol, gc, side = scene()
        run(root)
        # The mask samples the circle on the heightmap grid: allow a cell or two at the edge
        margin = 2 * SIZE / (N - 1)
        for name, tier in fol.foliage.tiers.items():
            self.assertFalse(inside(tier.xz, r=200.0 - margin).any(), name)
        self.assertGreater(fol.foliage.count(), 1000)
        dests = [d.pos for d in roads.network.destinations]
        self.assertTrue(dests)
        self.assertFalse(inside(dests, r=200.0 - margin).any(), "no destinations in the area")
        for cat, items in side.roadside.categories.items():
            self.assertFalse(inside(items.xz, r=200.0 - margin).any(), cat)
        from src.exporters.ground_decals import plan_ground_decals
        gc.set_property("L1 Decals", "dirty_ground")
        gc.set_property("L1 Decals /ha", 30.0)
        plan, _ = plan_ground_decals(gc, SIZE, seed=1)
        self.assertGreater(len(plan.decals), 50)
        self.assertFalse(inside([d.xz for d in plan.decals], r=200.0 - margin).any())

    def test_moving_the_area_re_places(self):
        root, gen, mask, roads, fol, gc, side = scene()
        run(root)
        before = fol.foliage.tiers["Canopy"].xz.copy()
        mask.set_property("X", 250.0)
        run(root)
        after = fol.foliage.tiers["Canopy"].xz
        self.assertFalse(np.array_equal(before, after))
        self.assertFalse(inside(after, x=250.0, r=190.0).any())
        self.assertTrue(inside(after, r=150.0).any(), "the old area is planted again")
        mask.set_property("Keep Out", False)
        run(root)
        self.assertTrue(inside(fol.foliage.tiers["Canopy"].xz, x=250.0, r=150.0).any())

    def test_keep_out_mask_still_scopes_its_children(self):
        root = TerrainEntity()
        root.set_property("Resolution", "256")
        mask = keep_out_circle()
        fol = FoliageEntity()
        mask.add_child(fol)
        root.add_child(mask)
        run(root)
        xz = fol.foliage.tiers["Canopy"].xz
        self.assertGreater(len(xz), 0)
        self.assertTrue(inside(xz, r=200.0 + 2 * SIZE / (N - 1)).all(), "its own children are placed inside it")


class TestLockPlacement(unittest.TestCase):
    def test_locked_foliage_and_roadside_survive_terrain_edits_and_reopening(self):
        root, gen, _mask, roads, fol, gc, side = scene(keep=False)
        run(root)
        trees = fol.foliage.tiers["Canopy"].xz.copy()
        poles = {c: v.xz.copy() for c, v in side.roadside.categories.items()}
        fol.set_property("Lock Placement", True)
        side.set_property("Lock Placement", True)
        gen.set_property("Seed", 77)
        run(root)
        np.testing.assert_array_equal(fol.foliage.tiers["Canopy"].xz, trees)
        for c, xz in poles.items():
            np.testing.assert_array_equal(side.roadside.categories[c].xz, xz)

        folder = tempfile.mkdtemp()
        try:
            data = SceneSerializer.serialize_tree(root)
            fol.save_data(folder)
            side.save_data(folder)
            loaded = SceneSerializer.deserialize_tree(data)
            kids = loaded.get_children()
            fol2 = next(k for k in kids if isinstance(k, FoliageEntity))
            side2 = next(k for k in kids if isinstance(k, RoadsideEntity))
            fol2.load_data(folder)
            side2.load_data(folder)
            run(loaded)
            np.testing.assert_array_equal(fol2.foliage.tiers["Canopy"].xz, trees)
            self.assertIsNotNone(fol2.foliage.forest)
            for c, xz in poles.items():
                np.testing.assert_array_equal(side2.roadside.categories[c].xz, xz)
            # Unlocked: placed again for the edited terrain, and nothing is saved any more
            fol2.set_property("Lock Placement", False)
            run(loaded)
            self.assertFalse(np.array_equal(fol2.foliage.tiers["Canopy"].xz, trees))
            fol2.save_data(folder)
            import os
            self.assertFalse(os.path.exists(fol2._data_path(folder)))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class TestGroundMaterials(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_material_types("forest_floor: a, b; Grass:c ; bad; :x"),
                         {"forest_floor": ("a", "b"), "Grass": ("c",)})

    def material_scene(self):
        root = TerrainEntity()
        root.set_property("Resolution", "256")
        gen = GeneratorEntity("Generator")
        gen.set_property("Amplitude", 30.0)
        root.add_child(gen)
        gc = GroundCoverEntity().ensure_layers()
        for i in range(2, 9):
            gc.set_property(f"L{i} Enabled", False)
        gc.set_property("L2 Enabled", True)            # Grass2 on 40% (noise), Grass elsewhere
        root.add_child(gc)
        fol = FoliageEntity()
        root.add_child(fol)
        return root, gc, fol

    def test_tiers_grow_on_their_ground_materials(self):
        root, gc, fol = self.material_scene()
        fol.set_property("Forest Coverage %", 100.0)
        fol.set_property("Canopy Ground Materials", "Grass2")
        run(root)
        ids, names = ground_material_map([gc])
        mats = materials_at(ids, names, fol.foliage.tiers["Canopy"].xz, SIZE)
        self.assertGreater(len(mats), 100)
        self.assertGreater((mats == "Grass2").mean(), 0.97)
        # Repainting the ground re-places the trees
        before = fol.foliage.tiers["Canopy"].xz.copy()
        gc.set_property("L2 Coverage %", 70.0)
        run(root)
        self.assertGreater(len(fol.foliage.tiers["Canopy"]), len(before))

    def test_species_by_material_in_the_forest_export(self):
        root, gc, fol = self.material_scene()
        fol.set_property("Canopy Types by Material", "Grass2: tree_on_meadow")
        fol.set_property("Canopy Item Types", "tree_default")
        for t in ("Small Trees", "Shrubs", "Rocks", "Clutter"):
            fol.set_property(f"{t} Enabled", False)
        run(root)
        parts = beamng.forest_instances([fol], lambda xz: np.zeros(len(xz)), SIZE)
        self.assertEqual(set(parts), {"tree_on_meadow", "tree_default"})
        ids, names = ground_material_map([gc])
        to_xz = lambda pos: pos[:, :2] - SIZE / 2  # noqa: E731
        meadow = materials_at(ids, names, to_xz(parts["tree_on_meadow"][0]), SIZE)
        other = materials_at(ids, names, to_xz(parts["tree_default"][0]), SIZE)
        self.assertTrue((meadow == "Grass2").all())
        self.assertFalse((other == "Grass2").any())
        self.assertEqual(len(parts["tree_on_meadow"][0]) + len(parts["tree_default"][0]),
                         len(fol.foliage.tiers["Canopy"]))


if __name__ == "__main__":
    unittest.main()
