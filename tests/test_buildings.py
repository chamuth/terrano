"""Buildings on settlement lots, lot templates, prefabs and their place in the asset library."""
import json
import os
import shutil
import tempfile
import unittest


import numpy as np

from src.assets.prefab import parse_prefab, flatten, prefab_shapes
from src.core.buildings import parse_weighted, facing_yaw, LotSet
from src.core.buildings_entity import BuildingsEntity
from src.core.foliage_entity import FoliageEntity
from src.core.scene import MaskEntity
from src.core.serializer import SceneSerializer
from src.core.settlement import quads_overlap
from src.core.settlement_entity import SettlementEntity
from src.settlements.lots import builtin_templates, resolve_lot, footprint, expand
from tests.asset_fixtures import make_dae, write_zip, ndjson_bytes
from tests.test_settlements import scene, run, SIZE

TS_PREFAB = '''//--- OBJECT WRITE BEGIN ---
$ThisPrefab = new SimGroup() {
   canSave = "1";
   groupPosition = "100 200 30";

   new TSStatic(shed) {
      shapeName = "/levels/lvl_p/art/shapes/box.dae";
      position = "4 0 0";
      rotationMatrix = "0 1 0 -1 0 0 0 0 1";
      scale = "1 1 1";
   };
   new Prefab(inner) {
      fileName = "/levels/lvl_p/art/prefabs/inner.prefab.json";
      position = "-4 0 0";
      rotationMatrix = "1 0 0 0 1 0 0 0 1";
      scale = "2 2 2";
   };
};
//--- OBJECT WRITE END ---
'''


def json_prefab():
    return ndjson_bytes([
        {"name": "g", "class": "SimGroup", "__parent": "MissionGroup", "groupPosition": "0 0 0"},
        {"class": "TSStatic", "persistentId": "x", "__parent": "g", "position": [1.0, 0.0, 0.0],
         "shapeName": "/levels/lvl_p/art/shapes/box.dae", "scale": 1}])


class TestPrefabs(unittest.TestCase):
    def test_both_formats_and_nesting(self):
        objs = parse_prefab(TS_PREFAB)
        self.assertEqual([o["class"] for o in objs], ["TSStatic", "Prefab"])
        self.assertEqual(objs[0]["position"], [4.0, 0.0, 0.0])
        np.testing.assert_allclose(objs[0]["rotation"][0], [0, 1, 0])
        self.assertEqual(objs[1]["filename"], "/levels/lvl_p/art/prefabs/inner.prefab.json")
        inner = json_prefab().decode()
        self.assertEqual(len(parse_prefab(inner)), 1)
        flat = flatten(objs, lambda p: inner)
        self.assertEqual(len(flat), 2)
        nested = flat[1]
        # The inner TSStatic at x=1, scaled x2 and moved to x=-4 by the outer Prefab
        np.testing.assert_allclose(nested["position"], [-2.0, 0.0, 0.0])
        np.testing.assert_allclose(nested["scale"], [2.0, 2.0, 2.0])
        self.assertEqual(prefab_shapes(flat), ["/levels/lvl_p/art/shapes/box.dae"])


class TestLotTemplates(unittest.TestCase):
    def test_weights(self):
        self.assertEqual(parse_weighted("a, b*3,c ; bad*x, z*0"), [("a", 1.0), ("b", 3.0), ("c", 1.0), ("bad*x", 1.0)])

    def test_builtins_have_objects_and_footprints(self):
        t = builtin_templates()
        self.assertGreaterEqual(len(t), 20)
        for name, tpl in t.items():
            self.assertTrue(tpl.objects, name)
            x0, y0, x1, y1 = footprint(tpl)
            self.assertGreater(x1 - x0, 3.0, name)
            self.assertGreater(y1 - y0, 3.0, name)
            for o in tpl.objects:
                self.assertTrue(o.ref.startswith("/levels/east_coast_usa/"), o.ref)
        fuel = t["us_fuel_station"]
        self.assertIn("fuel", fuel.roles)
        self.assertEqual(len(fuel.driveways), 2)

    def test_facing(self):
        for v in ((0, 1), (1, 0), (-1, 0), (0.6, -0.8)):
            yaw = facing_yaw(np.array(v, float))
            front = np.array([-np.sin(yaw), np.cos(yaw)])     # lot +y in world
            np.testing.assert_allclose(front, v, atol=1e-9)


class TestAssetLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.assets.catalog import AssetCatalog
        cls.tmp = tempfile.mkdtemp()
        install = os.path.join(cls.tmp, "install")
        write_zip(os.path.join(install, "content", "levels", "lvl_p.zip"), {
            "levels/lvl_p/art/shapes/box.dae": make_dae(lods=((100, 6.0),)),
            "levels/lvl_p/art/prefabs/outer.prefab": TS_PREFAB.encode(),
            "levels/lvl_p/art/prefabs/inner.prefab.json": json_prefab(),
            "levels/lvl_p/art/lots/my_lot.lot.json": json.dumps(
                {"name": "my_lot", "roles": ["house"],
                 "objects": [{"shape": "/levels/lvl_p/art/shapes/box.dae", "pos": [0, 0, 0], "front": "-y"}]}
            ).encode(),
        })
        os.makedirs(os.path.join(cls.tmp, "user"), exist_ok=True)
        cls.cat = AssetCatalog.from_folders(install, os.path.join(cls.tmp, "user"), None).scan()

    @classmethod
    def tearDownClass(cls):
        cls.cat.vfs.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_indexed(self):
        pf = self.cat.query(kinds=("prefab",))
        self.assertEqual(sorted(a.name for a in pf), ["inner", "outer"])
        outer = self.cat.find("prefab", "/levels/lvl_p/art/prefabs/outer.prefab")
        self.assertIsNotNone(outer)
        self.assertEqual(outer.ref, "/levels/lvl_p/art/prefabs/outer.prefab")
        self.assertIn("levels/lvl_p/art/prefabs/inner.prefab.json", outer.meta["prefabs"])
        self.assertIs(self.cat.resolve("lot|prefab|shape", outer.ref), outer)
        lots = {a.name for a in self.cat.query(kinds=("lot",))}
        self.assertIn("my_lot", lots)
        self.assertIn("us_fuel_station", lots, "built-in templates are listed")

    def test_prefab_lot_is_centred_on_its_contents(self):
        t = resolve_lot("/levels/lvl_p/art/prefabs/outer.prefab", self.cat)
        x0, y0, x1, y1 = footprint(t, self.cat)
        # A 6 m box at x=4 (1..7) and a 12 m box (scale 2) at x=-2 (-8..4): 15 m wide, centred
        self.assertAlmostEqual(x1 - x0, 15.0, delta=0.1)
        self.assertAlmostEqual(y1 - y0, 12.0, delta=0.1)
        self.assertAlmostEqual(x0 + x1, 0.0, delta=0.1)
        prims = expand(t, self.cat)
        self.assertEqual(len(prims), 2)
        own = resolve_lot("my_lot", self.cat)
        self.assertEqual(own.name, "my_lot")
        self.assertAlmostEqual(own.objects[0].yaw, np.pi)


def body_pixels(lot, n):
    """(rows, cols) of heightmap pixels whose centres lie inside a lot's building rectangle."""
    px = SIZE / (n - 1)
    c = lot.corners()
    lo = np.clip(np.floor((c.min(0) + SIZE / 2) / px).astype(int), 0, n - 1)
    hi = np.clip(np.ceil((c.max(0) + SIZE / 2) / px).astype(int), 0, n - 1)
    cols, rows = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1))
    d = np.stack([cols * px - SIZE / 2 - lot.origin[0], rows * px - SIZE / 2 - lot.origin[1]], -1)
    cs, sn = np.cos(lot.yaw), np.sin(lot.yaw)
    lx = d[..., 0] * cs + d[..., 1] * sn
    ly = -d[..., 0] * sn + d[..., 1] * cs
    x0, y0, x1, y1 = lot.footprint
    inside = (lx >= x0) & (lx <= x1) & (ly >= y0) & (ly <= y1)
    return rows[inside], cols[inside]


def town_scene(services=True):
    types = ("Town", "Farmstead") + (("Roadside Services",) if services else ())
    root, nodes, roads = scene(types=types)
    roads.set_property("A Through Roads", 2)
    b = BuildingsEntity()
    root.add_child(b)
    return root, nodes, roads, b


class TestBuildings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root, cls.nodes, cls.roads, cls.b = town_scene()
        cls.hm = run(cls.root)
        cls.b.set_property("Enabled", False)
        cls.no_buildings = run(cls.root)
        cls.b.set_property("Enabled", True)
        run(cls.root)

    def road_points(self):
        return np.vstack([r.points for r in self.roads.network.roads])

    def test_lots_line_the_streets(self):
        lots = self.b.lots.lots
        self.assertGreater(len(lots), 20)
        zones = {l.zone for l in lots}
        self.assertTrue({"house", "core"} <= zones, zones)
        self.assertIn("farm", zones)
        pts = self.road_points()
        for lot in lots:
            if lot.zone == "farm":
                continue
            c = lot.corners()
            front_mid = 0.5 * (c[2] + c[3])
            back_mid = 0.5 * (c[0] + c[1])
            d_front = np.min(np.hypot(*(pts - front_mid).T))
            d_back = np.min(np.hypot(*(pts - back_mid).T))
            self.assertLess(d_front, d_back, "faces the road")
            self.assertGreater(np.min(np.hypot(*(pts[None] - c[:, None]).T)), 4.0, "set back from the centreline")

    def test_lots_dont_overlap_and_stay_off_roads(self):
        lots = self.b.lots.lots
        for i, a in enumerate(lots):
            for b in lots[i + 1:]:
                if np.hypot(*(a.origin - b.origin)) < 80:
                    self.assertFalse(quads_overlap(a.corners(), b.corners()))
        surface = np.zeros(self.hm.shape, bool)
        for m in self.roads.road_masks.values():
            surface |= m > 0
        for lot in lots:
            rows, cols = body_pixels(lot, self.hm.shape[0])
            self.assertFalse(surface[rows, cols].any(), lot.template)

    def test_pads_are_flat_and_roads_untouched(self):
        surface = np.zeros(self.hm.shape, bool)
        for m in self.roads.road_masks.values():
            surface |= m > 0
        np.testing.assert_array_equal(self.hm[surface], self.no_buildings[surface])
        for lot in self.b.lots.lots:
            rows, cols = body_pixels(lot, self.hm.shape[0])
            np.testing.assert_allclose(self.hm[rows, cols], lot.z, atol=1e-4)

    def test_fuel_stations_and_services_on_main_roads(self):
        lots = [l for l in self.b.lots.lots if l.zone in ("fuel", "service")]
        self.assertTrue(lots, "fuel stations / services placed")
        main = [r.points for r in self.roads.network.roads if r.cls in ("A", "B")]
        for lot in lots:
            c = lot.corners()
            front_mid = 0.5 * (c[2] + c[3])
            self.assertLess(min(np.min(np.hypot(*(p - front_mid).T)) for p in main), 40.0)
        self.assertTrue(any(l.template == "us_fuel_station" for l in lots))
        for lot in lots:
            self.assertTrue(lot.driveways)

    def test_lot_pads_mask_feature(self):
        m = MaskEntity("Pads")
        m.set_property("Type", "Feature")
        m.set_property("Feature Type", "Lot Pads")
        self.root.add_child(m)
        try:
            run(self.root)
            from src.core.backend import to_cpu
            mask = np.asarray(to_cpu(m.generate_mask(self.hm, SIZE)))
            pads = self.b.lots.footprint_field(self.hm.shape[0], SIZE, grow=0.0)
            self.assertGreater(mask[pads > 0.5].mean(), 0.9)
            self.assertLess(mask[pads < 0.5].mean(), 0.05)
        finally:
            self.root.remove_child(m)


class TestExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root, cls.nodes, cls.roads, cls.b = town_scene()
        cls.hm = run(cls.root)

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(self.level, "main", "MissionGroup"))
        with open(os.path.join(self.level, "info.json"), "w") as f:
            f.write("{}")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def items(self):
        with open(os.path.join(self.level, "main", "MissionGroup", "terrano", "items.level.json")) as f:
            return [json.loads(l) for l in f if l.strip()]

    def test_lots_are_prefabs_of_their_templates(self):
        from src.exporters import beamng
        from src.exporters.buildings import preview_instances
        opts = beamng.BeamNGExportOptions(resolution=self.hm.shape[0])
        for _ in range(2):      # re-export replaces the prefab folder
            ok, msg, _f = beamng.export_level(self.level, self.hm, SIZE, [self.roads], opts,
                                              building_entities=[self.b])
            self.assertTrue(ok, msg)
        self.assertIn(f"{len(self.b.lots):,} building lots", msg)
        items = self.items()
        prefabs = [o for o in items if o["class"] == "Prefab"]
        self.assertEqual(len(prefabs), len(self.b.lots))
        folder = os.path.join(self.level, "art", "terrano", "prefabs")
        files = set(os.listdir(folder))
        self.assertEqual(files, {os.path.basename(p["filename"]) for p in prefabs})
        # Objects of every prefab, placed by its Prefab object, land where the preview draws them
        statics, _forest = preview_instances([self.b], SIZE)
        expected = np.vstack([np.array([r[0] for r in rows]) for rows in statics.values()])
        placed = []
        for p in prefabs:
            self.assertTrue(p["filename"].startswith("/levels/lvl/art/terrano/prefabs/"))
            R = np.array(p["rotationMatrix"]).reshape(3, 3)
            np.testing.assert_allclose(R @ R.T, np.eye(3), atol=1e-5)
            with open(os.path.join(folder, os.path.basename(p["filename"]))) as f:
                rows = [json.loads(l) for l in f if l.strip()]
            self.assertEqual(rows[0]["class"], "SimGroup")
            for o in rows[1:]:
                self.assertEqual(o["class"], "TSStatic")
                self.assertTrue(o["shapeName"].startswith("/levels/east_coast_usa/"))
                placed.append(np.asarray(p["position"]) + R.T @ np.asarray(o["position"]))
        placed = np.array(placed)
        self.assertEqual(len(placed), len(expected))
        d = np.min(np.linalg.norm(placed[:, None] - expected[None], axis=2), axis=1)
        self.assertLess(d.max(), 0.01)
        # Driveways: decals the AI ignores, under the roads
        drives = [o for o in items if o["class"] == "DecalRoad" and "_drive" in o["name"]]
        self.assertTrue(drives)
        self.assertTrue(all(o["drivability"] == -1 and o["renderPriority"] > 12 for o in drives))
        # Paved forecourts in the layer map
        meta = json.load(open(os.path.join(self.level, "terrano.terrain.json")))
        self.assertIn("Asphalt", meta["materials"])

    def test_expanded(self):
        from src.exporters import beamng
        self.b.set_property("Expand Prefabs", True)
        try:
            ok, msg, _f = beamng.export_level(self.level, self.hm, SIZE, [self.roads],
                                              beamng.BeamNGExportOptions(resolution=self.hm.shape[0]),
                                              building_entities=[self.b])
        finally:
            self.b.set_property("Expand Prefabs", False)
        self.assertTrue(ok, msg)
        items = self.items()
        self.assertFalse([o for o in items if o["class"] == "Prefab"])
        statics = [o for o in items if o["class"] == "TSStatic"]
        n_objects = sum(len(resolve_lot(l.template).objects) for l in self.b.lots.lots)
        self.assertEqual(len(statics), n_objects)

    def test_preview_scene_has_the_buildings(self):
        from src.preview.scene import build_preview_scene
        sc = build_preview_scene(self.hm, SIZE, [self.roads], building_entities=[self.b])
        refs = {i.ref for i in sc.instances}
        self.assertTrue(any("eca_bld_house" in r for r in refs))
        self.assertEqual(sum(len(i.pos) for i in sc.instances if i.kind == "static"),
                         sum(len(resolve_lot(l.template).objects) for l in self.b.lots.lots))
        self.assertTrue(any("_drive" in d["name"] for d in sc.decals))
        again = build_preview_scene(self.hm, SIZE, [self.roads], building_entities=[self.b], previous=sc)
        self.assertIs(again._part_buildings, sc._part_buildings)


class TestAfterBuildings(unittest.TestCase):
    def test_foliage_keeps_off_pads_and_thins_in_town(self):
        root, nodes, roads, b = town_scene(services=False)
        fol = FoliageEntity()
        fol.set_property("Forest Coverage %", 100.0)
        root.add_child(fol)
        run(root)
        self.assertGreater(len(b.lots), 10)
        trees = np.vstack([t.xz for t in fol.foliage.tiers.values() if len(t)])
        for lot in b.lots.lots:
            self.assertFalse(any(quads_overlap(lot.corners(-0.5), np.array([p + d for d in
                             ((-0.1, -0.1), (0.1, -0.1), (0.1, 0.1), (-0.1, 0.1))]))
                                 for p in trees[np.hypot(*(trees - lot.origin).T) < 40]))
        town = nodes[0].settlements[0]
        d = np.hypot(*(trees - np.asarray(town.center)).T)
        inside = (d < town.radius * 0.8).sum() / (np.pi * (town.radius * 0.8) ** 2)
        ring = ((d > town.radius * 1.3) & (d < town.radius * 2.0)).sum() / (np.pi * town.radius ** 2 * (4.0 - 1.69))
        self.assertLess(inside, 0.4 * ring, "fewer trees in town")

    def test_lock_placement_survives_edits_and_reopening(self):
        root, nodes, roads, b = town_scene(services=False)
        run(root)
        before = LotSet.from_dict(b.lots.to_dict())
        self.assertGreater(len(before), 5)
        b.set_property("Lock Placement", True)
        b.set_property("Seed", 99)
        nodes[0].set_property("Houses", "us_house_small_01")
        run(root)
        self.assertEqual([l.template for l in b.lots.lots], [l.template for l in before.lots])
        folder = tempfile.mkdtemp()
        try:
            data = SceneSerializer.serialize_tree(root)
            b.save_data(folder)
            loaded = SceneSerializer.deserialize_tree(data)
            b2 = next(k for k in loaded.get_children() if isinstance(k, BuildingsEntity))
            b2.load_data(folder)
            run(loaded)
            self.assertEqual([l.template for l in b2.lots.lots], [l.template for l in before.lots])
            np.testing.assert_allclose([l.origin for l in b2.lots.lots], [l.origin for l in before.lots])
            b2.set_property("Lock Placement", False)
            run(loaded)
            self.assertNotEqual([l.template for l in b2.lots.lots], [l.template for l in before.lots])
            b2.save_data(folder)
            self.assertFalse(os.path.exists(b2._data_path(folder)))
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_lot_slots_dont_reroute_roads(self):
        root, nodes, roads, b = town_scene(services=False)
        run(root)
        calls = []
        orig = roads.on_process
        roads.on_process = lambda *a: (calls.append(1), orig(*a))
        before = len(b.lots)
        nodes[0].set_property("Houses", "us_house_small_01")
        run(root)
        self.assertEqual(calls, [], "roads cached")
        self.assertTrue(all(l.template == "us_house_small_01" for l in b.lots.lots if l.zone == "house"))
        self.assertGreater(len(b.lots), 0.5 * before)


if __name__ == "__main__":
    unittest.main()
