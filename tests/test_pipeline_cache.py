import time
import unittest
from unittest import mock

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import (TerrainEntity, GeneratorEntity, FilterEntity, MaskEntity,
                            ProcessCancelled)
from src.core.hydrology import fill_sinks, compute_flow_accumulation

RES = 64


def make_scene(n_generators=3):
    root = TerrainEntity()
    gens = []
    for i in range(n_generators):
        g = GeneratorEntity("Generator")
        g.set_property("Seed", i)
        root.add_child(g)
        gens.append(g)
    return root, gens


def run(root, cancel=None):
    hm, version = root.process(xp.zeros((RES, RES), dtype=xp.float32), terrain_size=1000.0,
                               input_version="ROOT", cancel=cancel)
    return np.array(to_cpu(hm)), version


class CountCalls:
    """Patch cls.method to count calls per entity name while keeping its behaviour."""

    def __init__(self, cls, method="on_process"):
        self.counts = {}
        original = getattr(cls, method)

        def wrapper(entity, *args, **kwargs):
            self.counts[entity.name] = self.counts.get(entity.name, 0) + 1
            return original(entity, *args, **kwargs)

        self.patcher = mock.patch.object(cls, method, autospec=True, side_effect=wrapper)

    def __enter__(self):
        self.patcher.start()
        return self

    def __exit__(self, *exc):
        self.patcher.stop()


class TestIncrementalProcessing(unittest.TestCase):
    def test_only_changed_node_and_downstream_recompute(self):
        root, gens = make_scene()
        for i, g in enumerate(gens):
            g.name = f"G{i}"
        run(root)

        with CountCalls(GeneratorEntity) as c:
            run(root)
        self.assertEqual(c.counts, {}, "unchanged scene must be fully cached")

        gens[2].set_property("Seed", 99)
        with CountCalls(GeneratorEntity) as c:
            run(root)
        self.assertEqual(c.counts, {"G2": 1})

        gens[1].set_property("Seed", 99)
        with CountCalls(GeneratorEntity) as c:
            run(root)
        self.assertEqual(c.counts, {"G1": 1, "G2": 1})

    def test_cached_result_matches_fresh_result(self):
        root, gens = make_scene()
        reference, v1 = run(root)
        gens[1].set_property("Seed", 123)
        changed, v2 = run(root)
        gens[1].set_property("Seed", 1)  # back to the original value
        restored, v3 = run(root)
        self.assertFalse(np.allclose(reference, changed))
        np.testing.assert_allclose(restored, reference, rtol=0, atol=1e-5)
        self.assertNotEqual(v1, v2)

        fresh_root, _ = make_scene()
        np.testing.assert_allclose(run(fresh_root)[0], reference, rtol=0, atol=1e-5)

    def test_versions_are_deterministic(self):
        a, _ = make_scene()
        _, v1 = run(a)
        _, v2 = run(a)
        self.assertEqual(v1, v2)

    def test_disable_and_reorder_invalidate_downstream(self):
        root, gens = make_scene()
        full, _ = run(root)
        gens[0].set_property("Enabled", False)
        without_first, _ = run(root)
        self.assertFalse(np.allclose(full, without_first))
        gens[0].set_property("Enabled", True)
        np.testing.assert_allclose(run(root)[0], full, rtol=0, atol=1e-5)

        # Moving a Multiply generator changes the result even though no property changed
        gens[2].set_property("Operation", "Multiply")
        before, _ = run(root)
        root.remove_child(gens[2])
        root.add_child(gens[2], 0)
        after, _ = run(root)
        self.assertFalse(np.allclose(before, after))

    def test_ui_only_properties_do_not_invalidate(self):
        mask = MaskEntity("Mask")
        rev = mask._revision
        mask.set_property("Brush Size", 80.0)
        mask.set_property("Export Format", "TIFF (32-bit)")
        self.assertEqual(mask._revision, rev)
        mask.set_property("Blur", 3.0)
        self.assertEqual(mask._revision, rev + 1)

    def test_edit_during_processing_keeps_entity_dirty(self):
        root, gens = make_scene(1)
        calls = []

        def cancel():
            calls.append(1)
            if len(calls) == 2:  # root has started; edit it while its child processes
                root.set_property("Base Height", 5.0)
            return False

        run(root, cancel=cancel)
        self.assertTrue(root.is_dirty, "an entity edited mid-run must not be marked clean")
        hm, _ = run(root)
        self.assertFalse(root.is_dirty)
        gens[0].set_property("Enabled", False)
        np.testing.assert_allclose(run(root)[0], 5.0)

    def test_cancellation(self):
        root, gens = make_scene()
        with self.assertRaises(ProcessCancelled):
            run(root, cancel=lambda: True)
        # A cancelled run leaves nothing stale behind
        fresh_root, _ = make_scene()
        np.testing.assert_allclose(run(root)[0], run(fresh_root)[0], rtol=0, atol=1e-5)

    def test_cancellation_inside_iterative_filter(self):
        root, _ = make_scene(1)
        erosion = FilterEntity("Filter")
        erosion.set_property("Valley Iterations", 60)
        root.add_child(erosion)
        checks = []

        def cancel():
            checks.append(1)
            return len(checks) > 5  # past the node-boundary checks, inside the loop

        with self.assertRaises(ProcessCancelled):
            run(root, cancel=cancel)
        self.assertLess(len(checks), 10)


class TestMaskCaching(unittest.TestCase):
    def _scene(self, mask_type):
        root, gens = make_scene(1)
        mask = MaskEntity("Mask")
        mask.set_property("Type", mask_type)
        if mask_type == "Feature":
            mask.set_property("Min Val", -1000.0)
            mask.set_property("Max Val", 0.0)
        root.add_child(mask)
        child = GeneratorEntity("Generator")
        child.set_property("Type", "Constant")
        child.set_property("Height Offset", 10.0)
        mask.add_child(child)
        run(root)
        return root, gens[0], mask

    def test_primitive_mask_ignores_upstream_heightmap_changes(self):
        root, upstream, mask = self._scene("Primitive")
        upstream.set_property("Seed", 77)
        with CountCalls(MaskEntity, "generate_mask") as c:
            run(root)
        self.assertEqual(c.counts, {})

    def test_feature_mask_follows_upstream_heightmap(self):
        root, upstream, mask = self._scene("Feature")
        upstream.set_property("Seed", 77)
        with CountCalls(MaskEntity, "generate_mask") as c:
            run(root)
        self.assertEqual(c.counts, {"Mask": 1})

    def test_mask_change_recomputes_children(self):
        root, _, mask = self._scene("Primitive")
        before, _ = run(root)
        mask.set_property("Size", 100.0)
        after, _ = run(root)
        self.assertFalse(np.allclose(before, after))

    def test_painting_invalidates_mask(self):
        root, _, mask = self._scene("Draw")
        before, _ = run(root)
        mask.paint(0.0, 0.0, 200.0, 1.0, 1.0, terrain_size=1000.0)
        after, _ = run(root)
        self.assertGreater(float(np.abs(after - before).max()), 1.0)


class TestGenerators(unittest.TestCase):
    def test_perlin_high_octaves_stay_bounded(self):
        # Used to allocate a lattice of ~1e6^2 cells (lacunarity^octave growth)
        g = GeneratorEntity("Generator")
        g.set_property("Octaves", 12)
        g.set_property("Lacunarity", 4.0)
        g.set_property("Scale", 10.0)
        root = TerrainEntity()
        root.add_child(g)
        start = time.perf_counter()
        hm, _ = run(root)
        self.assertLess(time.perf_counter() - start, 10.0)
        self.assertTrue(np.isfinite(hm).all())


def _reference_flow_accumulation(dem):
    """Straightforward per-cell D8 accumulation (the original algorithm)."""
    rows, cols = dem.shape
    acc = np.ones_like(dem, dtype=np.float64)
    for flat in np.argsort(dem.ravel(), kind="stable")[::-1]:
        r, c = divmod(int(flat), cols)
        best, target = dem[r, c], None
        for dr, dc in [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]:
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and dem[nr, nc] < best:
                best, target = dem[nr, nc], (nr, nc)
        if target is not None:
            acc[target] += acc[r, c]
    return acc


class TestHydrology(unittest.TestCase):
    def setUp(self):
        rng = np.random.RandomState(0)
        self.dem = rng.rand(24, 24).astype(np.float32) * 10.0

    def test_flow_accumulation_matches_reference(self):
        filled = np.asarray(to_cpu(fill_sinks(self.dem)))
        np.testing.assert_allclose(np.asarray(to_cpu(compute_flow_accumulation(filled))),
                                   _reference_flow_accumulation(filled))

    def test_filled_dem_drains_everywhere(self):
        filled = np.asarray(to_cpu(fill_sinks(self.dem)))
        self.assertTrue((filled >= self.dem - 1e-6).all())
        padded = np.pad(filled, 1, constant_values=np.inf)
        lowest = np.min([padded[1 + dr:25 + dr, 1 + dc:25 + dc]
                         for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc], axis=0)
        interior = (lowest < filled)[1:-1, 1:-1]
        # i.e. no interior sinks or flats: all flow reaches the edges
        self.assertTrue(interior.all(), "every interior cell needs a strictly lower neighbour")

    def test_river_respects_mask(self):
        root, _ = make_scene(1)
        mask = MaskEntity("Mask")
        mask.set_property("Opacity", 0.0)  # fully masked out
        root.add_child(mask)
        river = FilterEntity("Filter")
        river.set_property("Type", "River")
        river.set_property("River Threshold", 1.0)
        mask.add_child(river)
        with_river, _ = run(root)
        river.set_property("Enabled", False)
        without_river, _ = run(root)
        np.testing.assert_allclose(with_river, without_river, rtol=0, atol=1e-5)


if __name__ == "__main__":
    unittest.main()
