"""Road detail decals: tyre marks, cracks, patches, potholes and dirt spill, and main.decals.json."""
import json
import os
import shutil
import tempfile
import unittest

import numpy as np

from src.assets.catalog import parse_materials, decal_rect_count
from src.core.backend import xp
from src.core.road_entity import RoadNetworkEntity
from src.core.roads import Road, RoadNetwork, RoadDetailParams, road_params
from src.core.scene import TerrainEntity
from src.exporters import road_details as rd
from src.exporters.beamng import BeamNGExportOptions, export_level
from tests.test_water import FixedTerrain

SIZE = 2000.0


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def ndjson(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def straight(x0, z0, x1, z1, n=400):
    return np.column_stack([np.linspace(x0, x1, n), np.linspace(z0, z1, n)])


def hairpin(radius=20.0, leg=150.0):
    """Up a straight leg, a 180 degree left turn of `radius`, back down a parallel leg."""
    a = straight(0, -leg, 0, 0, 150)
    t = np.linspace(0, np.pi, 80)[1:]
    arc = np.column_stack([-radius + radius * np.cos(t), radius * np.sin(t)])
    b = straight(-2 * radius, 0, -2 * radius, -leg, 150)[1:]
    return np.vstack([a, arc, b])


def road(cls, pts, **kw):
    return Road(cls, pts, np.zeros(len(pts)), **kw)


def classes():
    return RoadNetworkEntity().class_params()


def params(**kw):
    p = RoadDetailParams(tyre_share=1.0, spill_count=0, patches_per_km=0, potholes_per_km=0, cracks_per_km=0)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def lateral(points, centre):
    """Signed distance of points from a polyline (left positive) and their nearest index."""
    out, idx = [], []
    for q in np.asarray(points):
        d = np.linalg.norm(centre - q, axis=1)
        k = int(np.argmin(d))
        k2 = min(k + 1, len(centre) - 1) if k < len(centre) - 1 else k - 1
        t = centre[max(k, k2)] - centre[min(k, k2)]
        t /= np.linalg.norm(t)
        v = q - centre[k]
        out.append(t[0] * v[1] - t[1] * v[0])
        idx.append(k)
    return np.array(out), np.array(idx)


class TestPlan(unittest.TestCase):
    def test_tyre_marks_only_through_tight_bends_and_on_the_road(self):
        cl = classes()
        pts = hairpin(20.0)
        net = RoadNetwork(roads=[road("B", pts), road("B", straight(500, -500, 500, 500))])
        plan = rd.plan_road_details(net, cl, params(), seed=3)
        marks = [s for s in plan.strips if s.kind == "tyre"]
        self.assertEqual({s.road for s in marks}, {0}, "none on the straight road")
        self.assertEqual(len(marks), 2, "both lanes with tyre_share 1")
        p = road_params(net.roads[0], cl)
        for s in marks:
            self.assertEqual(s.material, RoadDetailParams().tyre_material)
            off, idx = lateral(s.points, pts)
            self.assertTrue(np.all(np.abs(off) + s.width / 2 <= p.width / 2 + 0.05), off)
            # Around the bend (the arc is samples 150..228), not along the straight legs
            self.assertTrue(np.all((idx > 120) & (idx < 260)), idx)
        # One mark per direction of travel: on opposite lanes (right-hand traffic)
        sides = sorted(np.sign(lateral(s.points[:3], pts)[0].mean()) for s in marks)
        self.assertEqual(sides, [-1.0, 1.0])
        self.assertEqual(rd.plan_road_details(net, cl, params(tyre_share=0.0), seed=3).strips, [])
        self.assertEqual(rd.plan_road_details(net, cl, params(tyre_radius=15.0), seed=3).strips, [],
                         "the 20 m bend is not tighter than 15 m")

    def test_wear_rates_paved_only_and_on_the_surface(self):
        cl = classes()
        pts = straight(-900, 0, 900, 0, 1800)
        net = RoadNetwork(roads=[road("B", pts), road("C", straight(-900, 300, 900, 300, 1800))])
        p = params(cracks_per_km=40.0, patches_per_km=40.0, potholes_per_km=40.0)
        plan = rd.plan_road_details(net, cl, p, seed=1, rects=lambda name: 4)
        width = road_params(net.roads[0], cl).width
        for kind in ("patch", "pothole"):
            ds = [d for d in plan.decals if d.kind == kind]
            self.assertTrue(40 < len(ds) < 110, (kind, len(ds)))     # ~72 expected (1.8 km x 40)
            self.assertTrue(all(d.road == 0 for d in ds), "the unpaved C road gets none")
            off, _ = lateral([d.xz for d in ds], pts)
            self.assertTrue(np.all(np.abs(off) + np.array([d.size for d in ds]) / 2 <= width / 2 + 1e-6))
            self.assertEqual({d.rect for d in ds} - {0, 1, 2, 3}, set())
            self.assertGreater(len({d.rect for d in ds}), 1)
        cracks = [s for s in plan.strips if s.kind == "crack"]
        self.assertTrue(40 < len(cracks) < 110, len(cracks))
        for s in cracks:
            off, _ = lateral(s.points, pts)
            self.assertTrue(np.all(np.abs(off) + s.width / 2 <= width / 2 + 0.05))
        # Deterministic per seed, different for another seed; wear scales the rates
        again = rd.plan_road_details(net, cl, p, seed=1, rects=lambda name: 4)
        np.testing.assert_array_equal([d.xz for d in again.decals], [d.xz for d in plan.decals])
        other = rd.plan_road_details(net, cl, p, seed=2, rects=lambda name: 4)
        self.assertFalse(np.array_equal([d.xz for d in other.decals][:5], [d.xz for d in plan.decals][:5]))
        p.wear = {"A": 1.0, "B": 0.0, "C": 1.0}
        self.assertEqual([d for d in rd.plan_road_details(net, cl, p, seed=1).decals if d.kind != "puddle"], [])
        p.enabled = False
        self.assertEqual(rd.plan_road_details(net, cl, p, seed=1).strips, [])

    def test_nothing_on_bridges(self):
        cl = classes()
        net = RoadNetwork(roads=[road("B", straight(-900, 0, 900, 0, 1800), bridges=[(0, 1799)])])
        p = params(cracks_per_km=40.0, patches_per_km=40.0, potholes_per_km=40.0)
        plan = rd.plan_road_details(net, cl, p, seed=1)
        self.assertEqual((plan.strips, plan.decals), ([], []))

    def test_puddles_in_the_dips_of_unpaved_roads(self):
        cl = classes()
        pts = straight(-900, 0, 900, 0, 1800)
        z = 3.0 * np.cos(pts[:, 0] / 100.0 * np.pi)          # dips every 200 m, at x = +-100, +-300, ...
        net = RoadNetwork(roads=[Road("C", pts, z), Road("B", straight(-900, 300, 900, 300, 1800),
                                                          np.zeros(1800))])
        p = params(puddles_per_km=20.0)
        plan = rd.plan_road_details(net, cl, p, seed=4, rects=lambda name: 4)
        ds = [d for d in plan.decals if d.kind == "puddle"]
        self.assertGreater(len(ds), 8)
        self.assertTrue(all(d.road == 0 and d.decal == "puddles_decal" for d in ds), "unpaved roads only")
        dip = (np.array([d.xz[0] for d in ds]) - 100.0) % 200.0        # m past the previous dip
        self.assertLess(np.max(np.minimum(dip, 200.0 - dip)), 10.0)
        width = road_params(net.roads[0], cl).width
        off, _ = lateral([d.xz for d in ds], pts)
        self.assertTrue(np.all(np.abs(off) + np.array([d.size for d in ds]) / 2 <= width / 2 + 0.01))
        self.assertGreater(len({d.rect for d in ds}), 1)
        p.puddles_per_km = 0.0
        self.assertEqual([d for d in rd.plan_road_details(net, cl, p, seed=4).decals if d.kind == "puddle"], [])

    def test_dirt_spill_at_unpaved_junctions(self):
        cl = classes()
        parent = road("A", straight(-200, 0, 200, 0))
        child = road("C", straight(0, -100, 0, 0, 100), join_road=0)
        p = params(tyre_share=0.0, spill_count=3, spill_size=4.0)
        plan = rd.plan_road_details(RoadNetwork(roads=[parent, child]), cl, p, seed=1)
        spills = [d for d in plan.decals if d.kind == "spill"]
        self.assertEqual(len(spills), 6, "three along each turning path")
        for d in spills:
            self.assertEqual(d.decal, p.spill_decal)
            self.assertLess(np.linalg.norm(d.xz), 25.0, "near the mouth")
        # Larger near the mouth
        self.assertGreater(spills[0].size, spills[2].size)
        # A paved road joining: no spill
        child_b = road("B", straight(0, -100, 0, 0, 100), join_road=0)
        plan = rd.plan_road_details(RoadNetwork(roads=[parent, child_b]), cl, p, seed=1)
        self.assertEqual([d for d in plan.decals if d.kind == "spill"], [])


class TestRowsAndFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self):
        net = RoadNetwork(roads=[road("B", straight(-900, 0, 900, 0, 1800))])
        return rd.plan_road_details(net, classes(), params(patches_per_km=20.0, potholes_per_km=20.0), seed=5,
                                    rects=lambda n: 4)

    def test_rows(self):
        plan = self.plan()
        slope = lambda xz: 0.2 * np.asarray(xz)[:, 0]  # noqa: E731
        rows = rd.decal_rows(plan, SIZE, slope, seed=5)
        self.assertEqual(set(rows), {RoadDetailParams().patch_decal, RoadDetailParams().pothole_decal})
        allr = [r for v in rows.values() for r in v]
        self.assertEqual(len(allr), len(plan.decals))
        self.assertEqual(len({r[12] for r in allr}), len(allr), "unique uids")
        for r, d in zip(rows[RoadDetailParams().patch_decal], [d for d in plan.decals if d.kind == "patch"]):
            self.assertEqual(len(r), 15)
            self.assertEqual(r[2], 0, "the DecalData's render priority")
            np.testing.assert_allclose(r[3:5], d.xz + SIZE / 2, atol=1e-5)
            self.assertAlmostEqual(r[5], 0.2 * d.xz[0], places=4)
            n, t = np.array(r[6:9]), np.array(r[9:12])
            self.assertAlmostEqual(np.linalg.norm(n), 1.0, places=5)
            self.assertAlmostEqual(np.linalg.norm(t), 1.0, places=5)
            self.assertAlmostEqual(float(n @ t), 0.0, places=5)
            self.assertLess(n[0], 0, "normal leans against the slope")

    def test_write_decals_keeps_the_levels_own_and_is_idempotent(self):
        path = os.path.join(self.tmp, rd.DECALS_FILE)
        own = {"header": {"name": "DecalData File", "version": 2},
               "instances": {"own": [[0, 2, 0, 1, 2, 3, 0, 0, 1, 1, 0, 0, 77]]}}
        with open(path, "w") as f:
            json.dump(own, f)
        rows = {"own": [[1, 1, 0, 5, 5, 5, 0, 0, 1, 1, 0, 0, 77, 0, 0]], "new": [[0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 9, 0, 0]]}
        for _ in range(2):
            rd.write_decals(self.tmp, rows)
            data = load(path)
            self.assertEqual(data["header"]["version"], 3)
            self.assertEqual(len(data["instances"]["own"]), 2)
            self.assertEqual(len(data["instances"]["new"]), 1)
            self.assertEqual(data["instances"]["own"][0], [0, 2, 0, 1, 2, 3, 0, 0, 1, 1, 0, 0, 77, 0, 0])
            uids = [r[12] for v in data["instances"].values() for r in v]
            self.assertEqual(len(set(uids)), len(uids))
        # Nothing of ours any more: back to the level's own decals
        rd.write_decals(self.tmp, {})
        self.assertEqual(load(path)["instances"], {"own": [own["instances"]["own"][0] + [0, 0]]})

    def test_no_file_without_decals(self):
        self.assertEqual(rd.write_decals(self.tmp, {}), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, rd.DECALS_FILE)))
        rd.write_decals(self.tmp, {"x": [[0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 1, 0, 0]]})
        rd.write_decals(self.tmp, {})
        self.assertEqual(load(os.path.join(self.tmp, rd.DECALS_FILE))["instances"], {})

    def test_ensure_decal_data(self):
        class Cat:
            class A:
                level = "lvl"
                meta = {}

            def find(self, kind, name):
                return Cat.A() if name == "known" else None

            def definition(self, a):
                return {"name": "known", "class": "DecalData", "material": "m", "persistentId": "x"}
        d = os.path.join(self.tmp, "art", "decals")
        os.makedirs(d)
        with open(os.path.join(d, "managedDecalData.json"), "w") as f:
            json.dump({"mine": {"name": "mine", "class": "DecalData", "material": "own_m"}}, f)
        added, missing, mats = rd.ensure_decal_data(self.tmp, ["mine", "known", "nowhere"], Cat())
        self.assertEqual((added, missing), (["known"], ["nowhere"]))
        self.assertEqual(mats, {"mine": "own_m", "known": "m"})
        data = rd.level_decal_data(self.tmp)
        self.assertEqual(set(data), {"mine", "known"})
        self.assertNotEqual(data["known"]["persistentId"], "x")


class TestCatalogAndExport(unittest.TestCase):
    def test_parse_decal_data(self):
        recs = parse_materials({"d": {"name": "dd", "class": "DecalData", "material": "mat",
                                      "textureCoordCount": 3, "textureCoords": [[0, 0, 1, 1]] * 16}}, "x.json")
        self.assertEqual(recs, [("decal", "dd", {"key": "d", "material": "mat", "rects": 4})])
        self.assertEqual(decal_rect_count({"material": "m"}), 1)
        self.assertEqual(decal_rect_count({"textureCoords": [[0, 0, 1, 1]] * 2}), 2)

    def test_export_level(self):
        tmp = tempfile.mkdtemp()
        try:
            n, size = 256, 1000.0
            root = TerrainEntity()
            root.set_property("Size", size)
            root.set_property("Resolution", n)
            root.add_child(FixedTerrain(np.full((n, n), 30.0, np.float32)))
            ent = RoadNetworkEntity()
            ent.set_property("Mode", "Manual Only")
            ent.set_manual_data({"roads": [{"cls": "B", "points": [[-400, -300], [-400, 0], [-360, 40], [-320, 0],
                                                                   [-320, -300]]}],
                                 "destinations": []})
            ent.set_property("Patches /km", 30.0)
            ent.set_property("Cracks /km", 30.0)
            ent.set_property("Tyre Marks %", 100.0)
            root.add_child(ent)
            out, _ = root.process(xp.zeros((n, n), xp.float32), terrain_size=size, input_version="RD")
            hm = np.asarray(out.get() if hasattr(out, "get") else out, np.float32)
            with open(os.path.join(tmp, "info.json"), "w") as f:
                json.dump({}, f)
            opts = BeamNGExportOptions(resolution=n)
            ok, msg, files = export_level(tmp, hm, size, [ent], opts)
            self.assertTrue(ok, msg)
            objs = ndjson(os.path.join(tmp, "main", "MissionGroup", "terrano", "items.level.json"))
            kinds = {o["name"].split("_")[2] for o in objs if "_detail_" in o["name"]}
            self.assertEqual(kinds, {"tyre", "crack"})
            for o in objs:
                if "_detail_" in o["name"]:
                    self.assertEqual(o["drivability"], -1)
                    self.assertEqual(o["renderPriority"], rd.PRIORITY[o["name"].split("_")[2]])
            data = load(os.path.join(tmp, rd.DECALS_FILE))
            self.assertIn(RoadDetailParams().patch_decal, data["instances"])
            for r in data["instances"][RoadDetailParams().patch_decal]:
                self.assertAlmostEqual(r[5], 30.0, delta=0.6)      # on the (flat) road
            self.assertIn("Decal types (DecalData) not found", msg)  # no asset library
            # Turned off: no detail objects and the decal file back to the level's (empty) own
            ok, msg, _ = export_level(tmp, hm, size, [ent], BeamNGExportOptions(resolution=n, road_details=False))
            objs = ndjson(os.path.join(tmp, "main", "MissionGroup", "terrano", "items.level.json"))
            self.assertFalse(any("_detail_" in o["name"] for o in objs))
            self.assertEqual(load(os.path.join(tmp, rd.DECALS_FILE))["instances"], {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
