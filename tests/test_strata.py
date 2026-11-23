"""Strata, Slump, Flow Warp filters and the Erosion filter's rock hardness, rain sources, base level and fans."""
import unittest

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, FilterEntity, MaskEntity, ProcessCancelled
from src.filters.erosion import ErosionParams, erode, selective_fields
from src.filters.flow_warp import FlowWarpParams, flow_warp
from src.filters.slump import SlumpParams, slump
from src.filters.strata import StrataParams, strata

SIZE = 2000.0


def grid(n):
    c = np.linspace(-SIZE / 2, SIZE / 2, n)
    return np.meshgrid(c, c)        # X (cols, east), Z (rows, north)


def slope_deg(h, n):
    cell = SIZE / (n - 1)
    gz, gx = np.gradient(np.asarray(h, np.float64), cell)
    return np.degrees(np.arctan(np.hypot(gx, gz)))


def mountain(n, height=600.0, sigma=350.0, bumps=40.0):
    X, Z = grid(n)
    return (height * np.exp(-(X ** 2 + Z ** 2) / (2 * sigma ** 2))
            + bumps * np.sin(X / 60.0) * np.cos(Z / 90.0)).astype(np.float32)


def cpu(a):
    return np.asarray(to_cpu(a), np.float64)


class TestStrata(unittest.TestCase):
    def ramp(self, n=256, grade=0.8):
        X, _Z = grid(n)
        return (X * grade + 1000.0).astype(np.float32)

    def test_hard_layers_make_ledges(self):
        n = 256
        hm = self.ramp(n)
        out, hard = strata(hm, SIZE, StrataParams(thickness=60.0, warp=0.0, dip=0.0, contrast=1.0,
                                                   hard_fraction=0.6))
        s0, s1 = slope_deg(hm, n)[5:-5, 5:-5], slope_deg(cpu(out), n)[5:-5, 5:-5]
        self.assertGreater(s1.std(), s0.std() + 5.0, "benches and faces instead of a uniform slope")
        self.assertGreater((s1 < 20).mean(), 0.1, "benches")
        self.assertGreater(s1.max(), s0.max() + 5.0, "steep faces")
        self.assertTrue(0.0 <= hard.min() and hard.max() <= 1.0)
        self.assertGreater(hard.max() - hard.min(), 0.4)

    def test_flat_ground_untouched(self):
        n = 128
        X, Z = grid(n)
        hm = (X * 0.05 + 100.0).astype(np.float32)          # ~3 deg, below Min Slope
        out, _hard = strata(hm, SIZE, StrataParams())
        np.testing.assert_allclose(cpu(out), hm, atol=1e-3)

    def test_dip_moves_the_layers(self):
        n = 128
        hm = self.ramp(n)
        _o, a = strata(hm, SIZE, StrataParams(dip=0.0, warp=0.0))
        _o, b = strata(hm, SIZE, StrataParams(dip=30.0, dip_azimuth=0.0, warp=0.0))
        self.assertGreater(np.abs(a - b).mean(), 0.1)
        # Without dip or warp, a layer follows the contours: hardness is constant along a contour (a column)
        self.assertLess(np.abs(np.diff(a, axis=0)).max(), 1e-6)

    def test_scale_independent(self):
        res = []
        for n in (129, 257):
            out, _h = strata(mountain(n), SIZE, StrataParams())
            res.append(cpu(out)[::(n - 1) // 64, ::(n - 1) // 64] - mountain(n)[::(n - 1) // 64, ::(n - 1) // 64])
        self.assertGreater(np.corrcoef(res[0].ravel(), res[1].ravel())[0, 1], 0.6)


class TestSlump(unittest.TestCase):
    def test_trims_slopes_fills_below_and_keeps_mass(self):
        n = 192
        hm = mountain(n)
        out, maps = slump(hm, SIZE, SlumpParams())
        d = cpu(out) - hm
        self.assertGreater(d.max(), 1.0)
        self.assertLess(d.min(), -1.0)
        self.assertLess(abs(d.sum()) / np.abs(d).sum(), 0.02, "mass is conserved (nothing reaches the edge)")
        s0, s1 = slope_deg(hm, n), slope_deg(cpu(out), n)
        steep = s0 > 40
        self.assertLess(s1[steep].mean(), s0[steep].mean(), "steep slopes are trimmed")
        self.assertEqual(set(maps), {"deposition", "debris", "erosion"})
        self.assertGreater(maps["deposition"].max(), 0.5)

    def test_granular_and_band(self):
        n = 128
        hm = mountain(n)
        smooth, _ = slump(hm, SIZE, SlumpParams(iterations=4))
        gran, _ = slump(hm, SIZE, SlumpParams(iterations=4, mode="Granular", quantization=2.0))
        self.assertFalse(np.allclose(cpu(smooth), cpu(gran)))
        none, _ = slump(hm, SIZE, SlumpParams(iterations=4, slope_min=85.0, slope_max=90.0))
        np.testing.assert_allclose(cpu(none), hm, atol=1e-4)

    def test_cancel(self):
        def stop():
            raise ProcessCancelled()
        with self.assertRaises(ProcessCancelled):
            slump(mountain(64), SIZE, SlumpParams(), cancel=stop)


class TestFlowWarp(unittest.TestCase):
    def test_deterministic_local_and_volume_neutral(self):
        n = 192
        hm = mountain(n)
        a, maps = flow_warp(hm, SIZE, FlowWarpParams())
        b, _ = flow_warp(hm, SIZE, FlowWarpParams())
        np.testing.assert_array_equal(cpu(a), cpu(b))
        d = cpu(a) - hm
        self.assertGreater(np.abs(d).max(), 1.0)
        self.assertLess(abs(d.sum()) / np.abs(d).sum(), 0.1)
        self.assertLess(np.abs(d).max(), 0.05 * float(np.ptp(hm)), "detail moves, the landforms stay")
        self.assertGreater(maps["flow"].max(), 0.9)
        c, _ = flow_warp(hm, SIZE, FlowWarpParams(seed=99))
        self.assertFalse(np.array_equal(cpu(a), cpu(c)))


class TestSelectiveErosion(unittest.TestCase):
    def valleys(self, **kw):
        return ErosionParams(thermal=False, hydraulic=False, fluvial_iterations=8, **kw)

    def test_hardness_resists_incision(self):
        n = 128
        hm = mountain(n)
        soft, _ = erode(xp.asarray(hm), None, SIZE, self.valleys())
        hard, _ = erode(xp.asarray(hm), None, SIZE, self.valleys(hardness_source="Height", hardness_influence=0.9))
        cut_soft = np.maximum(hm - cpu(soft), 0).sum()
        cut_hard = np.maximum(hm - cpu(hard), 0).sum()
        self.assertLess(cut_hard, 0.8 * cut_soft)

    def test_rain_mask_dry_side_erodes_less(self):
        n = 128
        X, _Z = grid(n)
        hm = mountain(n, bumps=0.0)
        wet = (X < 0).astype(np.float32)
        out, _ = erode(xp.asarray(hm), xp.asarray(wet), SIZE,
                       self.valleys(rain_source="Parent Mask", rain_contrast=1.0))
        cut = np.maximum(hm - cpu(out), 0)
        self.assertGreater(cut[X < -100].sum(), 2.0 * cut[X > 100].sum())
        self.assertGreater(cut[X > 100].sum(), 0.0, "the whole terrain is still processed (flow from the wet side)")

    def test_selective_fields(self):
        hm = mountain(64)
        erod, rain, hard = selective_fields(hm, SIZE, ErosionParams(hardness_source="Noise",
                                                                    rain_source="Windward", rain_contrast=0.5))
        self.assertTrue(np.all(erod >= 0.05) and np.all(erod <= 1.0))
        self.assertTrue(np.all(rain >= 0.5 - 1e-6) and np.all(rain <= 1.0 + 1e-6))
        self.assertEqual(hard.shape, hm.shape)
        e, r, h = selective_fields(hm, SIZE, ErosionParams())
        self.assertIsNone(e)
        self.assertIsNone(r)

    def test_base_level(self):
        n = 128
        hm = mountain(n)
        p = self.valleys(base_level=40.0, channel_strength=4.0)
        out = cpu(erode(xp.asarray(hm), None, SIZE, p)[0])
        base_z = hm.min() + 0.4 * np.ptp(hm)
        above = hm >= base_z
        self.assertGreaterEqual(out[above].min(), base_z - 0.5, "nothing cuts below the base level")

    def test_inhibition_builds_fans(self):
        n = 160
        X, Z = grid(n)
        # A steep range falling onto a plain: sediment drops at the slope break
        hm = (np.clip((X + 200.0) * 0.6, 0.0, None) + 15.0 * np.sin(Z / 70.0) * (X > -200)).astype(np.float32)
        plain = (X < -250) & (X > -500)
        a, ma = erode(xp.asarray(hm), None, SIZE, self.valleys(channel_strength=3.0))
        b, mb = erode(xp.asarray(hm), None, SIZE, self.valleys(channel_strength=3.0, inhibition=0.8))
        self.assertGreater(cpu(b)[plain].mean(), cpu(a)[plain].mean() + 0.01, "fans on the plain")


class TestFilterNodes(unittest.TestCase):
    def run_root(self, root, hm):
        return root.process(xp.asarray(hm), terrain_size=SIZE, input_version="v")

    def test_types_and_strata_hardness_downstream(self):
        n = 128
        hm = mountain(n)
        root = TerrainEntity()
        st = FilterEntity()
        st.set_property("Type", "Strata")
        self.assertEqual(st.name, "Strata")
        self.assertTrue(st.properties["Dip"]["visible"])
        self.assertFalse(st.properties["Valley Strength"]["visible"])
        er = FilterEntity()
        er.set_property("Hardness Source", "Preceding Strata")
        er.set_property("Gullies", False)
        er.set_property("Valley Iterations", 4)
        mask = MaskEntity()
        mask.set_property("Type", "Feature")
        mask.set_property("Feature Type", "Strata Hardness")
        for e in (st, er, mask):
            root.add_child(e)
        self.run_root(root, hm)
        self.assertIn("hardness", st.erosion_maps)
        m = cpu(mask.generate_mask(xp.asarray(hm), SIZE))
        self.assertGreater(m.max(), 0.5)
        for t in ("Slump", "Flow Warp"):
            f = FilterEntity()
            f.set_property("Type", t)
            r = TerrainEntity()
            r.add_child(f)
            out, _v = self.run_root(r, hm)
            self.assertEqual(cpu(out).shape, hm.shape)
            self.assertTrue(f.erosion_maps)


if __name__ == "__main__":
    unittest.main()
