"""Settlement sites, street plans, levelling, and roads built around them."""
import os
import unittest


import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, GeneratorEntity
from src.core.settlement import (SettlementParams, site_suitability, pick_sites, plan_streets, level_terrain,
                                 plan_settlements, Settlement, quads_overlap, gate_approach)
from src.core.settlement_entity import SettlementEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.serializer import SceneSerializer

SIZE = 3000.0
N = 256


def slope_map(n=N, size=SIZE, grade=0.0, axis=1):
    c = np.linspace(-size / 2, size / 2, n)
    x, z = np.meshgrid(c, c)
    return ((x if axis == 1 else z) * grade).astype(np.float32)


def run(root, n=N):
    hm, _ = root.process(xp.zeros((n, n), xp.float32), terrain_size=root.get_property("Size"),
                         input_version="ROOT")
    return np.array(to_cpu(hm))


def scene(types=("Town", "Village", "Farmstead"), mode="Settlements + Manual", amplitude=25.0):
    root = TerrainEntity()
    root.set_property("Resolution", "512")
    root.set_property("Size", SIZE)
    gen = GeneratorEntity("Generator")
    gen.set_property("Amplitude", amplitude)
    gen.set_property("Scale", 800.0)
    root.add_child(gen)
    nodes = []
    for t in types:
        s = SettlementEntity()
        s.set_property("Type", t)
        root.add_child(s)
        nodes.append(s)
    roads = RoadNetworkEntity()
    roads.set_property("Mode", mode)
    roads.set_property("Routing Resolution", "128")
    root.add_child(roads)
    return root, nodes, roads


class TestSites(unittest.TestCase):
    def test_suitability_prefers_flat_dry_ground_inside_the_map(self):
        hm = slope_map(grade=0.0)
        # A steep east half
        hm[:, N // 2:] += np.linspace(0, 600, N - N // 2)[None, :].astype(np.float32)
        p = SettlementParams(radius=150.0, max_slope=6.0, valley=0.0, edge_margin=50.0)
        s = site_suitability(hm, SIZE, p)
        self.assertGreater(s[N // 2, N // 4], 0.5)
        self.assertEqual(s[N // 2, 3 * N // 4], 0.0)
        self.assertEqual(s[2, N // 4], 0.0, "too close to the map edge")
        wet = np.zeros((N, N), bool)
        wet[N // 2 - 4:N // 2 + 4, N // 4 - 4:N // 4 + 4] = True
        s2 = site_suitability(hm, SIZE, p, wet=wet)
        self.assertEqual(s2[N // 2, N // 4], 0.0, "no settlement on water")
        p.water = "Near Water"
        s3 = site_suitability(hm, SIZE, p, wet=wet)
        cell = SIZE / (N - 1)
        near = s3[N // 2, N // 4 + int(250 / cell)]
        far = s3[N // 2, int(N * 0.08)]
        self.assertGreater(near, far)
        keep = np.zeros((N, N), np.float32)
        keep[:, : N // 3] = 1.0
        s4 = site_suitability(hm, SIZE, p, keep_out=keep)
        self.assertEqual(s4[N // 2, N // 6], 0.0)

    def test_sites_keep_their_spacing_and_hierarchy_distances(self):
        hm = slope_map()
        p = SettlementParams(count=6, radius=60.0, spacing=500.0, near_min=300.0, near_max=900.0,
                             valley=0.0, edge_margin=20.0)
        score = site_suitability(hm, SIZE, p)
        others = [((0.0, 0.0), 200.0)]
        sites = pick_sites(score, SIZE, p, np.random.RandomState(1), others=others)
        self.assertGreater(len(sites), 2)
        for i, a in enumerate(sites):
            d0 = np.hypot(*a)
            self.assertGreaterEqual(d0, 300.0 - 15)
            self.assertLessEqual(d0, 900.0 + 15)
            for b in sites[i + 1:]:
                self.assertGreaterEqual(np.hypot(a[0] - b[0], a[1] - b[1]), 500.0 - 1e-6)


class TestStreets(unittest.TestCase):
    def test_grid_streets_follow_the_contour_and_join_the_main_street(self):
        hm = slope_map(grade=0.06, axis=1)      # rises to the east: the main street runs north-south
        p = SettlementParams(pattern="Grid", radius=250.0, block=60.0, side_length=150.0,
                             max_street_grade=0.08, main_class="A", side_class="C")
        streets, gates, axis = plan_streets(hm, SIZE, (0.0, 0.0), 250.0, p, np.random.RandomState(0))
        main = streets[0]
        self.assertTrue(main.main)
        self.assertLess(abs(np.cos(axis)), 0.3, "main street along the contour")
        self.assertEqual(len(gates), 2)
        for g in gates:
            self.assertAlmostEqual(np.hypot(*g), 250.0 + gate_approach(250.0, "A"), delta=1.0)
        sides = streets[1:]
        self.assertTrue(sides, "side streets")
        for st in sides:
            self.assertEqual(st.join, 0)
            self.assertEqual(st.cls, "C")
            # Its end is on the main street, its far end inside the footprint
            self.assertLess(np.min(np.hypot(*(main.points - st.points[-1]).T)), 3.0)
            self.assertLessEqual(np.hypot(*st.points[0]), 250.0 + 1e-6)

    def test_driveway_has_one_gate(self):
        hm = slope_map()
        p = SettlementParams(pattern="Driveway", radius=45.0, main_class="C")
        streets, gates, _a = plan_streets(hm, SIZE, (100.0, 50.0), 45.0, p, np.random.RandomState(0),
                                          toward=(1000.0, 50.0))
        self.assertEqual(len(streets), 1)
        self.assertEqual(len(gates), 1)
        self.assertGreater(gates[0][0], 100.0 + 40.0, "facing the nearest settlement")

    def test_levelling_flattens_the_footprint_only(self):
        rng = np.random.RandomState(3)
        hm = (rng.rand(N, N) * 6.0).astype(np.float32)
        s = Settlement("x:0", "Town", (0.0, 0.0), 300.0, "A")
        out = level_terrain(hm, SIZE, [s], 1.0, 40.0)
        cell = SIZE / (N - 1)
        c = N // 2
        r = int(250 / cell)
        inner = (slice(c - r // 2, c + r // 2),) * 2
        self.assertLess(np.std(np.diff(out[inner], axis=1)), 0.3 * np.std(np.diff(hm[inner], axis=1)))
        far = (slice(0, 20), slice(0, 20))
        np.testing.assert_array_equal(out[far], hm[far])

    def test_fields_dont_overlap(self):
        hm = slope_map()
        p = SettlementParams(kind="Farmstead", pattern="Driveway", count=6, radius=45.0, spacing=350.0,
                             fields=4, field_size=3.0, valley=0.0, main_class="C")
        out, _ = plan_settlements(hm, SIZE, p)
        fields = [f for s in out for f in s.fields]
        self.assertGreater(len(fields), 6)
        for i, a in enumerate(fields):
            for b in fields[i + 1:]:
                self.assertFalse(quads_overlap(a, b))
            for s in out:
                self.assertGreater(np.min(np.hypot(*(a - np.array(s.center)).T)), s.radius)


class TestEntity(unittest.TestCase):
    def test_type_presets_keep_user_values(self):
        s = SettlementEntity()
        self.assertEqual(s.name, "Towns")
        s.set_property("Spacing", 1234.0)
        s.set_property("Type", "Farmstead")
        self.assertEqual(s.name, "Farmsteads")
        self.assertEqual(s.get_property("Pattern"), "Driveway")
        self.assertEqual(s.get_property("Main Street Class"), "C")
        self.assertEqual(s.get_property("Spacing"), 1234.0, "a value the user changed stays")

    def test_serialization_and_cache(self):
        root, (town,), roads = scene(types=("Town",))
        town.set_manual_data({"sites": [{"pos": [200.0, -100.0], "radius": 220.0}]})
        town.set_property("Count", 1)
        run(root)
        self.assertEqual(len(town.settlements), 1)
        self.assertEqual(town.settlements[0].center, (200.0, -100.0))
        self.assertEqual(town.settlements[0].radius, 220.0)
        calls = []
        orig = town.on_process
        town.on_process = lambda *a: (calls.append(1), orig(*a))
        run(root)
        self.assertEqual(calls, [], "cached")
        data = SceneSerializer.serialize_tree(root)
        loaded = SceneSerializer.deserialize_tree(data)
        t2 = next(k for k in loaded.get_children() if isinstance(k, SettlementEntity))
        self.assertEqual(t2.manual["sites"][0]["pos"], [200.0, -100.0])
        self.assertEqual(t2.get_property("Type"), "Town")
        run(loaded)
        self.assertEqual(t2.signature, town.signature)


def _components(net):
    parent = list(range(len(net.roads)))

    def f(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, r in enumerate(net.roads):
        if r.join_road is not None:
            parent[f(i)] = f(r.join_road)
    return len({f(i) for i in range(len(net.roads))})


class TestRoadsAroundSettlements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root, cls.nodes, cls.roads = scene()
        run(cls.root)
        cls.all = [s for n in cls.nodes for s in n.settlements]

    def test_every_settlement_is_connected(self):
        net = self.roads.network
        self.assertGreater(len(self.all), 4)
        self.assertEqual(_components(net), 1)
        for s in self.all:
            d = min(np.min(np.hypot(*(r.points - np.array(s.center)).T)) for r in net.roads)
            self.assertLess(d, s.radius, s.id)

    def test_streets_keep_their_class_and_side_streets_their_shape(self):
        net = self.roads.network
        town = self.nodes[0].settlements[0]
        sides = [st for st in town.streets if not st.main]
        self.assertTrue(sides)
        for st in sides:
            # Kept as planned (resampled for profiles): the far end is still there
            match = [r for r in net.roads if r.source == "settlement" and r.cls == st.cls and
                     np.hypot(*(r.points[0] - st.points[0])) < 2.0]
            self.assertTrue(match, "side street adopted")
        main_roads = [r for r in net.roads if r.source == "settlement" and r.cls == "A"]
        self.assertTrue(main_roads)

    def test_gates_are_destinations_and_no_random_ones(self):
        dests = self.roads.network.destinations
        gate_ids = {d.settlement for d in dests if d.settlement}
        self.assertEqual(gate_ids, {s.id for s in self.all})
        for d in dests:
            if d.settlement is None:
                self.assertEqual(d.cls, "A", "only A through roads besides the settlements")
                self.assertGreater(np.max(np.abs(d.pos)), SIZE / 2 - SIZE * 0.06, "map-edge entry")

    def test_other_roads_stay_out_of_the_blocks(self):
        net = self.roads.network
        for r in net.roads:
            if r.source == "settlement":
                continue
            for s in self.all:
                d = np.hypot(*(r.points - np.array(s.center)).T)
                self.assertLess(np.mean(d < 0.6 * s.radius), 0.2, s.id)

    def test_layout_follows_settlement_changes(self):
        root, (town,), roads = scene(types=("Town",))
        run(root)
        before = [r.points.copy() for r in roads.network.roads]
        town.set_property("Seed", 7)
        run(root)
        after = roads.network.roads
        self.assertFalse(len(before) == len(after) and all(np.array_equal(a, b.points)
                                                           for a, b in zip(before, after)))

    def test_footprints_block_random_destinations(self):
        root, (town,), roads = scene(types=("Town",), mode="Procedural + Manual")
        run(root)
        s = town.settlements[0]
        for d in roads.network.destinations:
            if d.settlement is None:
                self.assertGreater(np.hypot(d.pos[0] - s.center[0], d.pos[1] - s.center[1]), s.radius * 0.9)


if __name__ == "__main__":
    unittest.main()
