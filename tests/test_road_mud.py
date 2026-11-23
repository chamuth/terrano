"""Mud sections on roads: planning, ruts in the carving, the mud terrain material, decals and the mask."""
import unittest

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, MaskEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.road_mud import (plan_mud, mud_envelope, mud_paint, mud_field, mud_puddles, rut_noise,
                               END_CLEARANCE, BRIDGE_CLEARANCE, SECTION_GAP, RAMP)
from src.core.roads import Road, RoadNetwork
from src.exporters import beamng
from tests.test_water import FixedTerrain

SIZE = 500.0
N = 512


def straight(x0, z0, x1, z1, n):
    return np.column_stack([np.linspace(x0, x1, n), np.linspace(z0, z1, n)])


def arclength(pts):
    return np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])


def classes_with_mud(share=0.3, length=40.0, depth=0.4, puddles=0.0):
    ent = RoadNetworkEntity()
    ent.set_property("C Mud %", share * 100.0)
    ent.set_property("C Mud Length", length)
    ent.set_property("C Rut Depth", depth)
    ent.set_property("C Mud Puddles /km", puddles)
    return ent, ent.class_params()


def trail_network(n_roads=6, length=400.0):
    roads = []
    for k in range(n_roads):
        z = -200.0 + 70.0 * k
        pts = straight(-length / 2, z, length / 2, z, int(length / 2) + 1)
        roads.append(Road("C", pts, np.full(len(pts), 50.0) + 0.5 * np.sin(pts[:, 0] / 25.0), width=3.0))
    return RoadNetwork(roads=roads)


def scene(share=0.3, depth=0.4, with_mask=False):
    """Flat terrain, one manual C trail along x; returns (root, roads node, heightmap, [mask])."""
    root = TerrainEntity()
    root.set_property("Size", SIZE)
    root.set_property("Resolution", N)
    root.add_child(FixedTerrain(np.full((N, N), 50.0, np.float32)))
    roads = RoadNetworkEntity()
    roads.set_property("Mode", "Manual Only")
    roads.set_property("Seed", 3)
    roads.set_property("C Shoulder", 0.0)
    roads.set_property("C Width Variation %", 0.0)
    roads.set_property("C Mud %", share * 100.0)
    roads.set_property("C Rut Depth", depth)
    roads.set_manual_data({"roads": [{"cls": "C", "points": [[-220, 0], [220, 0]]}], "destinations": []})
    root.add_child(roads)
    mask = None
    if with_mask:
        mask = MaskEntity("Mask")
        mask.set_property("Type", "Feature")
        mask.set_property("Feature Type", "Mud Sections")
        root.add_child(mask)
    hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
    return root, roads, np.asarray(to_cpu(hm)), mask


class TestPlan(unittest.TestCase):
    def test_share_ends_gaps_and_determinism(self):
        _ent, classes = classes_with_mud(0.3, 40.0)
        net = plan_mud(trail_network(), classes, seed=5)
        total = mud = 0.0
        for r in net.roads:
            s = arclength(r.points)
            total += s[-1]
            spans = sorted(r.mud)
            for a, b in spans:
                self.assertGreaterEqual(s[a], END_CLEARANCE - 1.0)
                self.assertLessEqual(s[b], s[-1] - END_CLEARANCE + 1.0)
                self.assertGreater(s[b] - s[a], 15.0)
                mud += s[b] - s[a]
            for (a0, b0), (a1, b1) in zip(spans, spans[1:]):
                self.assertGreaterEqual(s[a1] - s[b0], SECTION_GAP - 1.0)
        self.assertAlmostEqual(mud / total, 0.3, delta=0.12)
        again = plan_mud(trail_network(), classes, seed=5)
        self.assertEqual([r.mud for r in net.roads], [r.mud for r in again.roads])
        other = plan_mud(trail_network(), classes, seed=6)
        self.assertNotEqual([r.mud for r in net.roads], [r.mud for r in other.roads])

    def test_no_share_no_mud_and_bridges_kept_clear(self):
        _ent, classes = classes_with_mud(0.0)
        self.assertTrue(all(not r.mud for r in plan_mud(trail_network(), classes, 1).roads))
        _ent, classes = classes_with_mud(0.6)
        net = trail_network()
        for r in net.roads:
            r.bridges = [(80, 120)]
        plan_mud(net, classes, 2)
        for r in net.roads:
            s = arclength(r.points)
            for a, b in r.mud:
                self.assertTrue(s[b] < s[80] - BRIDGE_CLEARANCE + 1.0 or s[a] > s[120] + BRIDGE_CLEARANCE - 1.0)

    def test_envelope_ramps(self):
        r = trail_network(1).roads[0]
        r.mud = [(50, 100)]
        env = mud_envelope(r)
        s = arclength(r.points)
        self.assertEqual(env[49], 0.0)
        self.assertEqual(env[101], 0.0)
        self.assertEqual(env[75], 1.0)
        self.assertLess(env[51], 0.5)                       # fades in over the ramp
        self.assertAlmostEqual(float(np.interp(s[50] + RAMP, s, env)), 1.0, places=3)
        self.assertTrue(np.all(np.abs(np.diff(env)) <= 0.35))


class TestCarving(unittest.TestCase):
    def test_ruts_in_sections_only(self):
        _root, roads, hm, _ = scene(0.4, 0.4)
        road = roads.network.roads[0]
        self.assertTrue(road.mud)
        env = mud_envelope(road)
        px = SIZE / (N - 1)
        cols = np.rint((road.points[:, 0] + SIZE / 2) / px).astype(int)
        row = int(round((0.0 + SIZE / 2) / px))
        band = hm[row - 1:row + 2, cols].min(axis=0)          # the ruts at +-0.85 m lie in these rows
        dz = band - road.heights
        dry = env == 0
        self.assertLess(np.abs(dz[dry]).max(), 0.06)         # the trail outside is untouched
        body = env > 0.9
        self.assertLess(dz[body].mean(), -0.2)                # sunk into ruts and holes
        self.assertGreater(dz[body].min(), -1.5)              # holes are at most ~2x the rut depth + sag
        self.assertGreater(dz[body].max() - dz[body].min(), 0.25)   # depth varies along: holes
        # Runs into the mud: no step between neighbouring pixels along the road
        self.assertLess(np.abs(np.diff(band)).max(), 0.45)

    def test_rut_depth_zero_is_flat(self):
        _root, roads, hm, _ = scene(0.4, 0.0)
        road = roads.network.roads[0]
        self.assertTrue(road.mud)
        px = SIZE / (N - 1)
        cols = np.rint((road.points[:, 0] + SIZE / 2) / px).astype(int)
        row = int(round(SIZE / 2 / px))
        self.assertLess(np.abs(hm[row, cols] - road.heights).max(), 0.06)

    def test_noise_is_left_right_independent(self):
        s = np.arange(0.0, 400.0, 0.5)
        left, right, centre = rut_noise(11, s)
        for v in (left, right, centre):
            self.assertGreaterEqual(v.min(), 0.0)
            self.assertLessEqual(v.max(), 1.0)
        self.assertLess(abs(np.corrcoef(left, right)[0, 1]), 0.5)
        self.assertGreater(left.max(), 0.9)                   # deep holes occur
        np.testing.assert_array_equal(left, rut_noise(11, s)[0])


class TestMaterialsAndDecals(unittest.TestCase):
    def test_layer_map_paints_mud_on_sections(self):
        _root, roads, _hm, _ = scene(0.4, 0.4)
        layers, names = beamng.terrain_layer_map([roads], N, "Grass", size=SIZE)
        self.assertIn("Mud", names)
        mud = layers == names.index("Mud")
        road = roads.network.roads[0]
        env = mud_envelope(road)
        px = SIZE / (N - 1)
        row = int(round(SIZE / 2 / px))
        for j in (int(np.argmax(env)), int(np.flatnonzero(env == 0)[0])):
            col = int(round((road.points[j, 0] + SIZE / 2) / px))
            self.assertEqual(bool(mud[row, col]), env[j] > 0.5)
        self.assertFalse(mud[row + 10].any())                 # nothing beyond the trail
        # the dirt of the trail stays outside the sections
        self.assertTrue((layers[row] == names.index(roads.class_params()["C"].terrain_material)).any())
        np.testing.assert_array_equal(mud, mud_paint(roads.network, roads.class_params(), SIZE, N))

    def test_decals(self):
        ent, classes = classes_with_mud(0.3, 40.0, 0.4, puddles=15.0)
        net = plan_mud(trail_network(3), classes, seed=4)
        flat = lambda xz: np.zeros(len(xz))  # noqa: E731
        objs = beamng.decal_roads(net, SIZE, classes, "g", beamng.BeamNGExportOptions(), ent.marking_materials(),
                                  heights_fn=flat)
        sections = sum(len(r.mud) for r in net.roads)
        mud = [o for o in objs if "_mud" in o["name"] and "water" not in o["name"] and "patch" not in o["name"]]
        ruts = [o for o in objs if "_ruts" in o["name"]]
        water = [o for o in objs if "_mudwater" in o["name"]]
        patches = [o for o in objs if "_mudpatch" in o["name"]]
        self.assertEqual(len(mud), sections)
        self.assertEqual(len(ruts), sections)
        self.assertTrue(water and patches)
        self.assertEqual({o["material"] for o in mud + patches}, {"mud_large"})
        self.assertEqual({o["material"] for o in ruts}, {"mud_furrows"})
        self.assertEqual({o["material"] for o in water}, {"mud_water"})
        for o in mud + ruts + water:
            self.assertEqual(o["drivability"], -1)
            self.assertGreater(o["startEndFade"][0], 0)
        prio = beamng.DECAL_PRIORITY
        self.assertTrue(prio["mud_water"] < prio["ruts"] < prio["mud"] < prio["edge"])
        # Mud decals are wider than the trail, ruts narrower
        self.assertGreater(mud[0]["nodes"][0][3], net.roads[0].width)
        self.assertLessEqual(ruts[0]["nodes"][0][3], net.roads[0].width)
        # The dry tyre-track overlay stops at the mud
        for i, r in enumerate(net.roads):
            if not r.mud:
                continue
            wear = [o for o in objs if o["name"].startswith(f"g_C_{i}_wear")]
            self.assertGreater(len(wear), 1)

    def test_puddles(self):
        _ent, classes = classes_with_mud(0.3, 40.0, 0.4, puddles=20.0)
        net = plan_mud(trail_network(2), classes, seed=8)
        for r in net.roads:
            env = mud_envelope(r)
            s = arclength(r.points)
            for s0, s1, off, wd, kind in mud_puddles(r, classes["C"], 0, 20.0):
                e = np.interp([s0, 0.5 * (s0 + s1), s1], s, env if env is not None else np.zeros(len(s)))
                if kind == "rut":
                    self.assertTrue(np.all(e > 0.5))           # in the body of a section, in a rut
                    self.assertAlmostEqual(abs(off), 0.85, delta=0.3)
                else:
                    self.assertTrue(np.all(e == 0))            # patches out on the dry trail
                    self.assertLessEqual(wd, r.width + 0.6)


class TestNode(unittest.TestCase):
    def test_mask_feature_is_soft(self):
        _root, roads, _hm, mask = scene(0.4, 0.4, with_mask=True)
        m = np.asarray(to_cpu(mask.generate_mask(np.zeros((N, N), np.float32), SIZE)))
        self.assertAlmostEqual(float(m.max()), 1.0, places=3)
        self.assertGreater(((m > 0.05) & (m < 0.95)).sum(), 0.3 * (m >= 0.95).sum())   # soft edges
        np.testing.assert_allclose(m, mud_field(roads.network, roads.class_params(), SIZE, N), atol=1e-5)
        paint = mud_paint(roads.network, roads.class_params(), SIZE, N)
        self.assertGreater(float(m[paint].min()), 0.3)

    def test_serialization_and_defaults(self):
        ent = RoadNetworkEntity()
        for c in "ABC":
            self.assertEqual(ent.get_property(f"{c} Mud %"), 0.0)    # off by default
        p = ent.class_params()["C"]
        self.assertEqual((p.mud_terrain_material, p.mud_material, p.rut_material, p.mud_puddle_material),
                         ("Mud", "mud_large", "mud_furrows", "mud_water"))
        _root, roads, _hm, _ = scene(0.4, 0.4)
        d = roads.network.to_dict(SIZE)
        self.assertEqual(d["roads"][0]["mud"], [list(x) for x in roads.network.roads[0].mud])


if __name__ == "__main__":
    unittest.main()
