import json
import os
import shutil
import tempfile
import unittest

import numpy as np

from src.core import bridge_structures as bs
from src.core.road_entity import RoadNetworkEntity
from src.core.roads import Road, RoadNetwork
from src.exporters import beamng

SIZE = 1000.0


def straight(height=30.0, x0=-300.0, x1=300.0, n=301, cls="A"):
    x = np.linspace(x0, x1, n)
    return Road(cls, np.column_stack([x, np.zeros_like(x)]), heights=np.full(n, height))


def valley(half, floor=5.0, top=30.0):
    return lambda xz: np.where(np.abs(np.asarray(xz)[:, 0]) < half, floor, top).astype(np.float32)


class TestPlanning(unittest.TestCase):
    def setUp(self):
        self.ent = RoadNetworkEntity()
        self.classes = self.ent.class_params()
        self.bp = self.ent.bridge_params()

    def plan(self, roads, heights_fn, water=None):
        return bs.plan_network(RoadNetwork(roads=roads), SIZE, self.classes, self.bp, heights_fn, water)

    def test_viaduct_piers_spaced_and_founded(self):
        r = straight()
        r.bridges = [(100, 200)]                 # x -100 .. 100
        sup = self.plan([r], valley(95))
        self.assertEqual(len(sup), 1)
        s = sup[0]
        self.assertEqual(s.kind, "viaduct")
        pts = sorted([s.walls[0], s.walls[1]] + s.stations)
        self.assertLessEqual(max(np.diff(pts)), self.bp.pier_spacing + 1e-6)
        self.assertGreaterEqual(len(s.stations), 5)
        # every solid reaches into the ground or hangs from the deck: nothing floats under the valley floor
        for sol in s.solids:
            self.assertLessEqual(sol.corners[:, 2].max(), 30.0 - self.bp.deck_depth + 1e-6)
        piers = [sol for sol in s.solids if sol.corners[:4, 2].max() < 5.0]
        self.assertTrue(piers)
        for sol in piers:
            self.assertLess(sol.corners[:4, 2].max(), 5.0 - bs.FOOTING + 0.5)

    def test_no_piers_where_ground_touches_the_girders(self):
        r = straight()
        r.bridges = [(100, 200)]
        sup = self.plan([r], lambda xz: np.full(len(xz), 27.5, np.float32))
        self.assertEqual(sup[0].stations, [])

    def test_overpass_keeps_piers_off_the_lower_road(self):
        top = straight()
        top.bridges = [(100, 200)]
        under = Road("A", np.column_stack([np.zeros(80), np.linspace(-200, 200, 80)]), heights=np.full(80, 5.0))
        sup = self.plan([top, under], valley(95))
        s = sup[0]
        self.assertEqual(s.kind, "overpass")
        self.assertEqual(len(s.corridors), 1)
        p = self.classes["A"]
        clear = p.width / 2 + p.shoulder
        left = [x for x in s.stations if x < s.corridors[0][0] + 1]
        right = [x for x in s.stations if x > s.corridors[0][1] - 1]
        self.assertTrue(left and right, "piers on both sides of the lower road")
        for sol in s.solids:
            low = sol.corners[:4]
            if low[:, 2].max() > 5.0:           # deck-level parts (caps, girders) may cross it
                continue
            self.assertGreater(np.abs(low[:, 0]).min(), clear, "pier inside the lower road")

    def test_girders_keep_headroom_over_a_highway(self):
        from tests.test_highways import build
        from src.core.foliage import bilinear_heights
        ent, _hm, carved = build()
        net = ent.network
        hf = lambda xz: bilinear_heights(np.asarray(carved, np.float32), xz, SIZE)  # noqa: E731
        sup = bs.plan_network(net, SIZE, ent.class_params(), ent.bridge_params(), hf, ent.water_level)
        over = [s for s in sup if s.kind == "overpass"]
        self.assertTrue(over, "the interchange's crossing road is an overpass")
        hw = next(r for r in net.roads if r.cls == "A+")
        for s in over:
            for sol in s.solids:
                c = sol.corners
                if c[:4, 2].max() <= hf(c[:4, :2]).min() + 0.5:
                    continue                    # founded in the ground: walls, piers
                d = np.linalg.norm(hw.points[None, :, :] - c[:, None, :2], axis=2).min(axis=1)
                if d.min() < 20:
                    k = np.argmin(np.linalg.norm(hw.points - c[:, :2].mean(axis=0), axis=1))
                    self.assertGreaterEqual(c[:, 2].min() - hw.heights[k], bs.ROAD_HEADROOM - 0.3)

    def test_short_water_span_is_a_culvert(self):
        r = straight()
        r.bridges = [(143, 157)]                 # x -7 .. 7
        water = np.full((101, 101), np.nan, np.float32)
        water[:, 49:52] = 6.0
        sup = self.plan([r], valley(6), water)
        s = sup[0]
        self.assertEqual(s.kind, "culvert")
        self.assertEqual(s.stations, [])
        self.assertIn("bottom", {sol.slot for sol in s.solids})
        bed = min(sol.corners[:, 2].min() for sol in s.solids)
        self.assertLess(bed, 5.0)

    def test_narrow_river_under_long_span_has_no_pier_in_it(self):
        r = straight()
        r.bridges = [(100, 200)]
        water = np.full((201, 201), np.nan, np.float32)
        water[:, 98:103] = 6.0                   # ~25 m wide river at x = 0
        sup = self.plan([r], valley(95), water)
        s = sup[0]
        self.assertEqual(s.kind, "water")
        for x in s.stations:
            self.assertFalse(87.0 <= x <= 113.0, f"pier at s={x} in the river")

    def test_wide_lake_gets_wall_piers(self):
        r = straight()
        r.bridges = [(60, 240)]
        water = np.full((101, 101), np.nan, np.float32)
        water[:, 38:63] = 6.0                    # x -120 .. 120
        sup = self.plan([r], valley(130), water)
        s = sup[0]
        self.assertEqual(s.kind, "water")
        self.assertGreaterEqual(len(s.stations), 3)

    def test_meshes_are_closed_and_face_outwards(self):
        r = straight()
        r.bridges = [(100, 200)]
        sup = self.plan([r], valley(95))
        sol = [x for x in sup[0].solids if x.caps == (True, True)][0]
        P, N, U, I = bs.mesh_solids([sol], SIZE)["side"]
        self.assertEqual(len(I), 12)
        centre = P.mean(axis=0)
        for tri in I:
            t = P[tri]
            n = np.cross(t[1] - t[0], t[2] - t[0])
            self.assertGreater(float(n @ (t.mean(axis=0) - centre)), 0.0)
            self.assertGreater(float(n @ N[tri[0]]), 0.0)
        self.assertTrue(np.isfinite(U).all())


class TestExport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ent = RoadNetworkEntity()
        r = straight()
        r.bridges = [(100, 200)]
        self.ent.network = RoadNetwork(roads=[r])

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_dae_round_trip(self):
        from src.assets.collada import parse_collada, material_names
        meshes = beamng.bridge_support_meshes([self.ent], SIZE, valley(95))
        self.assertEqual(len(meshes), 1)
        name, origin, m, mats, kind = meshes[0]
        self.assertEqual(kind, "viaduct")
        data = beamng.bridge_support_dae(name, m, mats)
        self.assertIn(mats["side"], material_names(data))
        model = parse_collada(data)
        self.assertEqual(model.triangles, sum(len(v[3]) for v in m.values()))
        self.assertIn(b"Colmesh_", data)

    def test_objects_written_and_cleared(self):
        objs, files = beamng.bridge_support_objects([self.ent], SIZE, valley(95), "terrano", "lvl")
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0]["class"], "TSStatic")
        self.assertTrue(objs[0]["shapeName"].startswith("/levels/lvl/art/terrano/bridges/"))
        written = beamng.write_bridge_supports(self.dir, files)
        self.assertTrue(all(os.path.exists(p) for p in written))
        stale = os.path.join(self.dir, "art", "terrano", "bridges", "old.dae")
        open(stale, "w").close()
        beamng.write_bridge_supports(self.dir, files)
        self.assertFalse(os.path.exists(stale))
        # switched off: nothing
        self.ent.set_property("Bridge Supports", False)
        self.assertEqual(beamng.bridge_support_objects([self.ent], SIZE, valley(95), "terrano", "lvl")[0], [])

    def test_export_level_writes_supports(self):
        from tests.test_roads import TestBridgesWaterMarkings, grid
        X, _ = grid(512)
        hm = (50.0 - 40.0 * np.exp(-(X / 25.0) ** 2)).astype(np.float32)
        helper = TestBridgesWaterMarkings()
        out, roads = helper.road_on(hm, [[-400, 10], [0, 0], [400, -10]])
        level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(level, "main", "MissionGroup"))
        with open(os.path.join(level, "info.json"), "w") as f:
            f.write("{}")
        for _ in range(2):
            ok, msg, _files = beamng.export_level(level, out, SIZE, [roads])
            self.assertTrue(ok, msg)
        with open(os.path.join(level, "main", "MissionGroup", "terrano", "items.level.json"),
                  encoding="utf-8") as f:
            objects = [json.loads(line) for line in f]
        statics = [o for o in objects if o.get("class") == "TSStatic" and "bridges" in o.get("shapeName", "")]
        self.assertEqual(len(statics), 1)
        rel = statics[0]["shapeName"].split("/", 3)[3]
        self.assertTrue(os.path.exists(os.path.join(level, *rel.split("/"))))
        self.assertEqual(len(os.listdir(os.path.join(level, "art", "terrano", "bridges"))), 1)


class TestPreview(unittest.TestCase):
    def test_scene_has_structures(self):
        from src.preview.scene import build_bridge_supports, Terrain
        ent = RoadNetworkEntity()
        r = straight()
        r.bridges = [(100, 200)]
        ent.network = RoadNetwork(roads=[r])
        hm = np.full((129, 129), 30.0, np.float32)
        x = np.linspace(-SIZE / 2, SIZE / 2, 129)
        hm[:, np.abs(x) < 95] = 5.0
        t = Terrain(SIZE, hm, None, [], None, None, None)
        st = build_bridge_supports([ent], t)
        self.assertTrue(st)
        p = np.vstack([s["positions"] for s in st])
        # level frame: centred on the bridge at x = 0 -> beam x = 500
        self.assertLess(abs(p[:, 0].mean() - SIZE / 2), 60)


if __name__ == "__main__":
    unittest.main()
