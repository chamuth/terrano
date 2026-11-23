"""Erosion (src/filters/erosion.py): fluvial valleys, talus, droplet gullies, maps and the Filter/Mask nodes."""
import math
import unittest

import numpy as np
from scipy import ndimage as sn

from src.core.backend import xp, to_cpu, to_device
from src.core.scene import TerrainEntity, GeneratorEntity, FilterEntity, MaskEntity, ProcessCancelled
from src.filters import erosion as E

SIZE = 2000.0


def noisy_cone(n=128, size=SIZE, height=300.0, seed=3, rough=12.0):
    """A cone draining to all edges, with smoothed noise so flow has something to organise."""
    y, x = np.mgrid[0:n, 0:n] / (n - 1) * size - size / 2
    r = np.hypot(x, y)
    h = height * np.clip(1.0 - r / (size * 0.6), 0.0, None)
    rng = np.random.RandomState(seed)
    noise = sn.gaussian_filter(rng.standard_normal((n, n)), n / 64.0)
    noise /= noise.std()
    return (h + rough * noise).astype(np.float32)


def slope_deg(h, cell):
    gy, gx = np.gradient(h, cell)
    return np.degrees(np.arctan(np.hypot(gx, gy)))


def only(**stages):
    """Params with just the named stages switched on."""
    p = E.ErosionParams(fluvial=False, hydraulic=False, thermal=False)
    for k, v in stages.items():
        setattr(p, k, v)
    return p


class TestThermal(unittest.TestCase):
    def cliff(self, n=96):
        h = np.zeros((n, n), np.float32)
        h[:, : n // 2] = 60.0           # a 60 m wall along the middle
        return h

    def test_relaxes_to_talus_and_conserves_mass(self):
        h = self.cliff()
        cell = SIZE / (h.shape[0] - 1)   # ~21 m: the wall is ~70 deg
        p = only(thermal=True, talus_angle=35.0, thermal_iterations=300, thermal_strength=1.0,
                 debris_depth=100.0)
        out, debris = E.thermal(to_device(h), cell, p)
        out, debris = to_cpu(out), to_cpu(debris)
        self.assertAlmostEqual(float(out.sum()), float(h.sum()), delta=1e-3 * float(h.sum()))
        self.assertLess(np.percentile(slope_deg(out, cell), 99), 35.0 + 6.0)
        self.assertGreater(debris[:, h.shape[0] // 2 + 1].mean(), 1.0)    # an apron at the foot
        self.assertEqual(float(debris[:, -5:].max()), 0.0)

    def test_debris_depth_limits_what_moves(self):
        h = self.cliff()
        cell = SIZE / (h.shape[0] - 1)
        p = only(thermal=True, talus_angle=35.0, thermal_iterations=200, thermal_strength=1.0, debris_depth=0.0)
        out, _ = E.thermal(to_device(h), cell, p)
        np.testing.assert_allclose(to_cpu(out), h, atol=1e-5)
        p.debris_depth = 3.0
        out, _ = E.thermal(to_device(h), cell, p)
        self.assertGreater(float(to_cpu(out).min()), 60.0 - 3.0 - 1e-3 - 60.0)   # nothing below the base
        self.assertLessEqual(float((h - to_cpu(out)).max()), 3.0 + 1e-3)        # at most 3 m shed


class TestHydraulic(unittest.TestCase):
    def test_flat_plane_stays_flat(self):
        h = np.full((64, 64), 10.0, np.float32)
        out, water, ero, dep = E.hydraulic(to_device(h), 10.0, only(hydraulic=True))
        np.testing.assert_allclose(to_cpu(out), h, atol=1e-4)

    def test_carves_gullies_where_water_flows(self):
        h = noisy_cone(128)
        cell = SIZE / 127
        p = only(hydraulic=True)
        out, water, ero, dep = (to_cpu(a) for a in E.hydraulic(to_device(h), cell, p))
        d = out - h
        self.assertGreater(np.abs(d).mean(), 0.05)
        # Mass balance: the height change is what was deposited minus what was eroded
        self.assertAlmostEqual(float(d.sum()), float(dep.sum() - ero.sum()), delta=0.01 * float(ero.sum()))
        # Sediment only goes away (off the map) or stays: volume never grows
        self.assertLessEqual(float(d.sum()), 1e-3 * np.abs(d).sum())
        # Erosion is concentrated (gullies), not an even lowering
        self.assertGreater(np.percentile(ero, 95), 3.0 * np.percentile(ero, 50))

    def test_deterministic_for_a_seed(self):
        h = noisy_cone(96)
        p = only(hydraulic=True, seed=5)
        a = to_cpu(E.hydraulic(to_device(h), SIZE / 95, p)[0])
        b = to_cpu(E.hydraulic(to_device(h), SIZE / 95, p)[0])
        np.testing.assert_allclose(a, b, atol=1e-2)     # GPU scatter-adds may round differently
        p.seed = 6
        c = to_cpu(E.hydraulic(to_device(h), SIZE / 95, p)[0])
        self.assertGreater(np.abs(a - c).max(), 0.01)


class TestFluvial(unittest.TestCase):
    def test_valleys_follow_drainage(self):
        h = noisy_cone(128).astype(np.float64)
        cell = SIZE / 127
        p = only(fluvial=True, sediment_fill=0.0)
        out, area, basin, filled = E.fluvial(h, cell, SIZE, p)
        depth = h - out
        self.assertGreater(depth.max(), 5.0)
        # Valleys (deeper than their surroundings) form where the drainage area is large
        from scipy.stats import spearmanr
        rel = depth - sn.uniform_filter(depth, 9)
        self.assertGreater(spearmanr(rel.ravel(), np.log(area).ravel())[0], 0.4)

    def test_lakes_survive(self):
        h = noisy_cone(128).astype(np.float64)
        y, x = np.mgrid[0:128, 0:128]
        crater = np.hypot(x - 80, y - 64) < 8
        h[crater] -= 80.0                 # an 80 m deep basin on the flank (rim ~50 m above its floor)
        cell = SIZE / 127
        p = only(fluvial=True, sediment_fill=0.0, softening=0.0)   # softening creeps the walls in too
        out, area, basin, filled = E.fluvial(h, cell, SIZE, p)
        floor = h[crater].min()
        self.assertGreater(out[crater].min(), floor - 1.0)       # not drained or dug out
        # Its outlet rim erodes (the lake collects a catchment), so it gets shallower but stays a basin
        self.assertGreater(basin[crater].max(), 3.0)
        p.sediment_fill = 10.0
        out2, _a, basin2, filled2 = E.fluvial(h, cell, SIZE, p)
        self.assertGreater(out2[crater].min(), floor + 5.0)      # a flat sediment bed
        self.assertLess(out2[crater].min(), floor + 10.0 + 1.0)

    def test_scale_independent(self):
        """The same physical terrain gives similar carving at two resolutions."""
        lo, hi = noisy_cone(96, rough=0.0), noisy_cone(192, rough=0.0)
        p = only(fluvial=True, sediment_fill=0.0, fluvial_resolution=512)
        a = E.fluvial(lo.astype(np.float64), SIZE / 95, SIZE, p)[0] - lo
        b = E.fluvial(hi.astype(np.float64), SIZE / 191, SIZE, p)[0] - hi
        ra = np.abs(a).mean()
        rb = np.abs(b).mean()
        self.assertLess(abs(ra - rb) / max(ra, rb), 0.35, (ra, rb))


class TestErode(unittest.TestCase):
    def test_all_stages_maps_and_strength(self):
        h = noisy_cone(128)
        p = E.ErosionParams(fluvial_iterations=4, lifetime=32, thermal_iterations=10)
        out, maps = E.erode(to_device(h), None, SIZE, p)
        out = to_cpu(out)
        self.assertEqual(out.shape, h.shape)
        self.assertGreater(np.abs(out - h).mean(), 0.2)
        for key in ("flow", "erosion", "deposition", "debris"):
            self.assertEqual(maps[key].shape, h.shape, key)
            self.assertGreaterEqual(float(maps[key].min()), 0.0)
            self.assertLessEqual(float(maps[key].max()), 1.0)
        self.assertGreater(float(maps["flow"].max()), 0.5)
        p.strength = 0.0
        out0, _ = E.erode(to_device(h), None, SIZE, p)
        np.testing.assert_allclose(to_cpu(out0), h, atol=1e-4)

    def test_mask_confines_changes(self):
        h = noisy_cone(128)
        mask = np.zeros_like(h)
        mask[:, :64] = 1.0
        p = E.ErosionParams(fluvial_iterations=4, lifetime=32, thermal_iterations=10)
        out, _ = E.erode(to_device(h), to_device(mask), SIZE, p)
        d = to_cpu(out) - h
        self.assertEqual(float(np.abs(d[:, 66:]).max()), 0.0)
        self.assertGreater(np.abs(d[:, :60]).mean(), 0.1)

    def test_cancel(self):
        calls = []

        def cancel():
            calls.append(1)
            if len(calls) > 3:
                raise ProcessCancelled()
        with self.assertRaises(ProcessCancelled):
            E.erode(to_device(noisy_cone(64)), None, SIZE, E.ErosionParams(), cancel)


class TestNodes(unittest.TestCase):
    def scene(self):
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        root.set_property("Resolution", "512")
        g = GeneratorEntity("Hills")
        for k, v in {"Type": "Perlin Noise", "Scale": 900.0, "Amplitude": 200.0, "Octaves": 5, "Seed": 9}.items():
            g.set_property(k, v)
        f = FilterEntity("Filter")
        f.set_property("Type", "Erosion")
        f.set_property("Valley Iterations", 4)
        f.set_property("Droplet Lifetime", 24)
        f.set_property("Gully Resolution", "512")
        m = MaskEntity("Channels")
        m.set_property("Type", "Feature")
        m.set_property("Feature Type", "Erosion Flow")
        m.set_property("Min Val", 0.0)
        m.set_property("Max Val", 1.0)
        for e in (g, f, m):
            root.add_child(e)
        return root, f, m

    def test_filter_and_flow_mask(self):
        root, f, m = self.scene()
        n = 128
        hm, _v = root.process(xp.zeros((n, n), xp.float32), None, SIZE, 0)
        self.assertIsNotNone(f.erosion_maps)
        mask = to_cpu(m.generate_mask(hm, SIZE))
        self.assertEqual(mask.shape, (n, n))
        self.assertGreater(float(mask.max()), 0.5)
        flow = f.erosion_maps["flow"]
        np.testing.assert_allclose(mask, np.where(flow <= 1.0, flow, 0.0), atol=1e-5)

    def test_thermal_type_runs_only_talus(self):
        f = FilterEntity("Filter")
        f.set_property("Type", "Thermal")
        p = f.erosion_params()
        self.assertTrue(p.thermal)
        self.assertFalse(p.fluvial or p.hydraulic)
        self.assertTrue(f.properties["Talus Angle"].get("visible", True))
        self.assertFalse(f.properties["Valley Strength"].get("visible", True))
        self.assertFalse(f.properties["Rain"].get("visible", True))

    def test_serialization_keeps_settings(self):
        from src.core.serializer import SceneSerializer
        root, f, _m = self.scene()
        f.set_property("Valley Strength", 2.5)
        f.set_property("Talus Angle", 41.0)
        data = SceneSerializer.serialize_tree(root)
        back = SceneSerializer.deserialize_tree(data)
        filt = [c for c in back.get_children() if isinstance(c, FilterEntity)][0]
        self.assertEqual(filt.get_property("Valley Strength"), 2.5)
        self.assertEqual(filt.get_property("Talus Angle"), 41.0)


if __name__ == "__main__":
    unittest.main()
