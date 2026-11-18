import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.roadside_entity import RoadsideEntity
from src.core.roadside import rotation_matrix
from src.core.roads import road_params
from src.core.serializer import SceneSerializer
from src.core.exporter import export_roadside
from src.exporters import beamng
from tests.test_water import FixedTerrain

SIZE = 1000.0
N = 512


def grid():
    x = np.linspace(-SIZE / 2, SIZE / 2, N)
    return np.meshgrid(x, x)


def drop_and_gorge():
    """Flat at 50 m; the ground falls away on the +z side of z = 8; a gorge crosses x = 0."""
    X, Z = grid()
    hm = 50.0 - 25.0 * np.clip((Z - 8.0) / 20.0, 0.0, 1.0)
    hm = hm - 40.0 * np.exp(-(X / 25.0) ** 2)
    return hm.astype(np.float32)


def scene(hm, points, **props):
    root = TerrainEntity()
    root.set_property("Size", SIZE)
    root.add_child(FixedTerrain(hm))
    roads = RoadNetworkEntity()
    roads.set_property("Mode", "Manual Only")
    roads.set_manual_data({"roads": [{"cls": "A", "points": points}], "destinations": []})
    root.add_child(roads)
    rs = RoadsideEntity()
    for k, v in props.items():
        rs.set_property(k, v)
    root.add_child(rs)
    return root, roads, rs


def run(root):
    hm, version = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
    return np.array(to_cpu(hm)), version


class TestRoadside(unittest.TestCase):
    def test_guardrails_on_drops_and_bridges(self):
        root, roads, rs = scene(drop_and_gorge(), [[-450, 0], [450, 0]])
        run(root)
        road = roads.network.roads[0]
        self.assertTrue(road.bridges, "the gorge is bridged")
        span_x = [road.points[a:b + 1, 0] for a, b in road.bridges]
        x_lo, x_hi = min(s.min() for s in span_x), max(s.max() for s in span_x)
        rails = rs.roadside.categories["Guardrails"]
        seg = rails.length > 0
        xz, yaw, pitch, z = rails.xz[seg], rails.yaw[seg], rails.pitch[seg], rails.z[seg]
        left, right = xz[:, 1] > 0, xz[:, 1] < 0
        self.assertGreater(left.sum(), 150, "drop side gets a long guardrail")
        self.assertTrue(right.any(), "bridge gets rails on both sides")
        self.assertTrue(np.all((xz[right, 0] > x_lo - 5) & (xz[right, 0] < x_hi + 5)),
                        "on the flat side rails only run along the bridge")
        # Chained segments: spacing = segment length, yaw follows the road, and the model's -Y side
        # (the beam) faces the road: right-side rails are reversed
        xs = np.sort(xz[right, 0])
        self.assertAlmostEqual(float(np.median(np.diff(xs))), 3.25, delta=0.05)
        np.testing.assert_allclose(np.cos(yaw[right]), -1.0, atol=1e-3)
        np.testing.assert_allclose(np.cos(yaw[left]), 1.0, atol=1e-3)
        from src.core.roadside import rotation_matrix
        rot = rotation_matrix(yaw, pitch).reshape(-1, 3, 3)
        face = -rot[:, 1, :2]                       # local -Y in world x/y (y = terrain z)
        to_road = -np.sign(xz[:, 1])                # the road runs along z = 0
        self.assertTrue(np.all(face[:, 1] * to_road > 0.99))
        self.assertLess(np.abs(pitch).max(), 0.07)
        # At road height (deck height on the bridge)
        h = np.interp(xz[right, 0], road.points[:, 0], road.heights)
        np.testing.assert_allclose(z[right], h, atol=0.05)
        # Laterally at edge + offset
        p = road_params(road, roads.class_params())        # this road's own (varied) width
        np.testing.assert_allclose(np.abs(xz[right, 1]), p.width / 2 + p.shoulder + 0.3, atol=0.05)

    def test_poles(self):
        root, roads, rs = scene(drop_and_gorge(), [[-450, 0], [450, 0]], **{"Guardrails Enabled": False})
        run(root)
        road = roads.network.roads[0]
        poles = rs.roadside.categories["Poles"]
        self.assertGreater(len(poles), 15)
        self.assertEqual(len(np.unique(np.sign(poles.xz[:, 1]))), 1, "one side of the road")
        p = road_params(road, roads.class_params())
        np.testing.assert_allclose(np.abs(poles.xz[:, 1]), p.width / 2 + p.shoulder + 3.0, atol=0.05)
        gaps = np.diff(np.sort(poles.xz[:, 0]))
        self.assertAlmostEqual(float(np.min(gaps)), 33.0, delta=0.5)
        for a, b in road.bridges:
            lo, hi = road.points[a, 0], road.points[b, 0]
            self.assertFalse(np.any((poles.xz[:, 0] > lo) & (poles.xz[:, 0] < hi)), "no poles on bridges")
        self.assertTrue(np.isnan(poles.z).all(), "poles stand on the terrain")

    def test_curve_signs(self):
        hm = np.full((N, N), 20.0, np.float32)
        # Straight along z = -300 (+x), a 60 m radius left bend, then straight up +z
        a = np.radians(np.arange(-90, 1, 5))
        arc = np.column_stack([-60 + 60 * np.cos(a), -240 + 60 * np.sin(a)])
        pts = [[x, -300.0] for x in np.arange(-450, -60, 20.0)] + arc.tolist() +               [[0.0, z] for z in np.arange(-220, 401, 20.0)]
        root, roads, rs = scene(hm, pts, **{"Curve Sign Warn Radius": 100.0, "Curve Sign Advance": 40.0})
        run(root)
        signs = rs.roadside.categories["Curve Signs"]
        self.assertEqual(len(signs), 2)
        fwd = signs.xz[:, 0] < -60  # approaching along -z = -300 travelling +x
        self.assertEqual(int(fwd.sum()), 1)
        # Forward traffic turns towards +z: left of travel for +x -> slot 0 (left bend), right side (z < -300)
        self.assertEqual(int(signs.variant[fwd][0]), 0)
        self.assertLess(signs.xz[fwd][0, 1], -300.0)
        self.assertAlmostEqual(np.cos(signs.yaw[fwd][0]), -1.0, places=3)  # faces oncoming (-x) drivers
        # Backward traffic (coming down from +z) turns right
        self.assertEqual(int(signs.variant[~fwd][0]), 1)
        self.assertGreater(signs.xz[~fwd][0, 1], -240.0)

    def test_pass_through_cache_and_serializer(self):
        import src.core.roadside_entity as module
        root, roads, rs = scene(drop_and_gorge(), [[-450, 0], [450, 0]])
        rs.set_property("Enabled", False)
        without, v0 = run(root)
        rs.set_property("Enabled", True)
        with mock.patch.object(module, "place_roadside", wraps=module.place_roadside) as placer:
            out, v1 = run(root)
            np.testing.assert_array_equal(out, without)
            self.assertEqual(v0, v1)
            self.assertEqual(placer.call_count, 1)
            rs.set_property("Pole Object", "electrical_pole")   # export-only
            rs.set_property("Guardrail Scale", 1.1)
            run(root)
            self.assertEqual(placer.call_count, 1)
            rs.set_property("Pole Spacing", 50.0)
            run(root)
            self.assertEqual(placer.call_count, 2)
        data = json.loads(json.dumps(SceneSerializer.serialize_tree(root)))
        copy = [e for e in SceneSerializer.deserialize_tree(data).get_children() if isinstance(e, RoadsideEntity)][0]
        self.assertEqual(copy.get_property("Pole Object"), "electrical_pole")
        self.assertEqual(copy.category_params()["Poles"].spacing, 50.0)

    def test_rotation_matrix(self):
        m = rotation_matrix(np.array([0.3]), np.array([0.0]))[0]
        np.testing.assert_allclose(m, [np.cos(0.3), np.sin(0.3), 0, -np.sin(0.3), np.cos(0.3), 0, 0, 0, 1], atol=1e-12)
        m = rotation_matrix(np.array([0.7]), np.array([0.2]))[0].reshape(3, 3)
        np.testing.assert_allclose(m @ m.T, np.eye(3), atol=1e-12)
        self.assertAlmostEqual(np.linalg.det(m), 1.0)


class TestRailStretch(unittest.TestCase):
    def test_segments_stretched_to_length_and_centred(self):
        """A 3.0 m model off-centre by +0.2 m fills a 3.5 m segment exactly, centred on its position."""
        from types import SimpleNamespace
        from src.core.roadside import RoadsideItems, RoadsideSet
        items = RoadsideItems.build([(10.0, 5.0, 2.0, 0.3, 0.0, 0, 3.5), (20.0, 5.0, 2.0, 0.3, 0.0, 1, 0.0)])
        ent = SimpleNamespace(roadside=RoadsideSet(categories={"Guardrails": items}, size=100.0),
                              export_settings=lambda cat: (["/art/rail.dae", "/art/cap.dae"], 1.0, 0.0, 0.0))
        statics, _f, _s = beamng.roadside_objects([ent], lambda xz: np.zeros(len(xz)), 100.0, "g",
                                                  lambda path: (-1.3, 1.7))
        rail, cap = statics
        sx = 3.5 * beamng.RAIL_OVERLAP / 3.0
        self.assertAlmostEqual(rail["scale"][0], sx, places=4)
        self.assertEqual(rail["scale"][1:], [1.0, 1.0])
        x_axis = np.array(rail["rotationMatrix"][:3])
        centre = np.array(rail["position"]) + x_axis * 0.2 * sx
        np.testing.assert_allclose(centre, [60.0, 55.0, 2.0], atol=1e-3)
        self.assertEqual(cap["scale"], [1.0, 1.0, 1.0])          # end caps (no length) untouched


class TestRoadsideExport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(self.level, "main", "MissionGroup"))
        os.makedirs(os.path.join(self.level, "forest"))
        with open(os.path.join(self.level, "info.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.level, "forest", "tree_a.forest4.json"), "w") as f:
            f.write('{"ctxid":1,"pos":[1,2,3],"rotationMatrix":[1,0,0,0,1,0,0,0,1],"scale":1,"type":"tree_a"}\n')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_beamng_export(self):
        root, roads, rs = scene(drop_and_gorge(), [[-450, 0], [450, 0]],
                                **{"Pole Object": "electrical_pole",
                                   "Guardrail End Object": "/levels/lvl/art/missing_cap.dae"})
        hm, _ = run(root)
        opts = beamng.BeamNGExportOptions(resolution=N)
        for _ in range(2):  # re-export is idempotent
            ok, msg, _files = beamng.export_level(self.level, hm, SIZE, [roads], opts, roadside_entities=[rs])
            self.assertTrue(ok, msg)
        self.assertIn("missing_cap.dae", msg)
        with open(os.path.join(self.level, "main", "MissionGroup", "terrano", "items.level.json")) as f:
            items = [json.loads(l) for l in f if l.strip()]
        rails = [o for o in items if o["class"] == "TSStatic" and "guardrail" in o["shapeName"]]
        n_rails = int((rs.roadside.categories["Guardrails"].length > 0).sum())
        self.assertEqual(len(rails), n_rails)
        for o in rails[:20]:
            m = np.array(o["rotationMatrix"]).reshape(3, 3)
            np.testing.assert_allclose(m @ m.T, np.eye(3), atol=1e-5)
        # Bridge decks and markings
        decks = [o for o in items if o["class"] == "MeshRoad"]
        self.assertEqual(len(decks), len(roads.network.roads[0].bridges))
        self.assertTrue(all(len(nd) == 8 for nd in decks[0]["nodes"]))
        lines = [o for o in items if o["class"] == "DecalRoad" and "_line" in o["name"]]
        line_ids = {o["name"].split("_line")[1].split("_")[0] for o in lines}
        self.assertEqual(len(line_ids), 4, "double centre line + two edge lines on an A road")
        # Only the pieces over the bridge project onto objects; they meet the ground pieces end to end
        surface = [o for o in items if o["class"] == "DecalRoad" and re.fullmatch(r"terrano_A_0(_\d+)?", o["name"])]
        over = [o for o in surface if o.get("overObjects")]
        self.assertTrue(over and len(over) < len(surface))
        for a, b in zip(surface, surface[1:]):
            np.testing.assert_allclose(a["nodes"][-1][:2], b["nodes"][0][:2], atol=1e-3)
        self.assertTrue(any(o.get("overObjects") for o in lines))
        self.assertFalse(all(o.get("overObjects") for o in lines))
        # Forest items: poles appended to the level's forest (no foliage export -> merge)
        with open(os.path.join(self.level, "forest", "electrical_pole.forest4.json")) as f:
            poles = [json.loads(l) for l in f if l.strip()]
        self.assertEqual(len(poles), len(rs.roadside.categories["Poles"]))
        self.assertTrue(os.path.exists(os.path.join(self.level, "forest", "tree_a.forest4.json")))
        # Poles stand on the exported terrain
        ter = beamng.read_ter(os.path.join(self.level, "terrano.ter"))
        self.assertEqual(ter["size"], N)

        ok, msg, files = export_roadside(rs, self.dir, hm)
        self.assertTrue(ok, msg)


if __name__ == "__main__":
    unittest.main()
