import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity, GeneratorEntity, MaskEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.roads import Road, RoadNetwork, RoadClassParams, EarthworkParams, nearest_on_polyline, road_params
from src.core.road_generation import generate_layout, compute_profiles
from src.core.road_carving import carve_roads
from src.core.serializer import SceneSerializer
from src.core.commands import EditRoadDataCommand
from src.exporters import beamng

SIZE = 1000.0
# A stock BeamNG .ter file to check the reader against (the test is skipped without one)
SAMPLE_TER = os.environ.get("TERRANO_SAMPLE_TER", "")


def grid(n=256):
    x = np.linspace(-SIZE / 2, SIZE / 2, n)
    return np.meshgrid(x, x)  # X (cols), Z (rows)


def path_stats(road):
    seg = np.linalg.norm(np.diff(road.points, axis=0), axis=1)
    grade = np.abs(np.diff(road.heights)) / np.maximum(seg, 1e-9)
    straight = np.linalg.norm(road.points[-1] - road.points[0])
    return seg.sum() / straight, grade.max()


def only(cls, **overrides):
    """Class params with only `cls` enabled."""
    ent = RoadNetworkEntity()
    params = ent.class_params()
    for c, p in params.items():
        p.enabled = c == cls
        for k, v in overrides.items():
            setattr(p, k, v)
    return params


class TestRouting(unittest.TestCase):
    def test_switchbacks_respect_max_grade_on_steep_slope(self):
        X, Z = grid()
        hm = 0.30 * Z  # 30% slope; A roads allow 6%
        classes = only("A")
        dests = [{"cls": "A", "pos": [0.0, -400.0]}, {"cls": "A", "pos": [0.0, 400.0]}]
        net = generate_layout(hm, SIZE, classes, manual_destinations=dests, procedural=False)
        self.assertEqual(len(net.roads), 1)
        compute_profiles(net, hm, SIZE, classes, max_deviation=8.0)
        sinuosity, max_grade = path_stats(net.roads[0])
        self.assertLessEqual(max_grade, 0.06 + 1e-9)
        self.assertGreater(sinuosity, 3.0, "a 6% road up a 30% slope must zigzag")
        # ...and mostly follows the ground (little earthwork)
        r = net.roads[0]
        terrain = 0.30 * r.points[:, 1]
        self.assertLess(np.median(np.abs(r.heights - terrain)), 2.0)

    def test_a_roads_are_straighter_than_trails(self):
        hm = np.zeros((256, 256))
        dests = [{"cls": "A", "pos": [-400.0, -150.0]}, {"cls": "A", "pos": [400.0, 170.0]}]
        sinuosity = {}
        for cls in ("A", "C"):
            classes = only(cls)
            d = [dict(x, cls=cls) for x in dests]
            net = generate_layout(hm, SIZE, classes, manual_destinations=d, procedural=False)
            compute_profiles(net, hm, SIZE, classes)
            sinuosity[cls] = path_stats(net.roads[0])[0]
        self.assertLess(sinuosity["A"], 1.01)
        self.assertLess(sinuosity["A"], sinuosity["C"])

    def test_procedural_network_junctions(self):
        X, Z = grid()
        hm = 25 * np.sin(X / 90.0) * np.cos(Z / 120.0)
        classes = RoadNetworkEntity().class_params()
        net = generate_layout(hm, SIZE, classes, seed=3)
        compute_profiles(net, hm, SIZE, classes, max_deviation=8.0)
        counts = {c: sum(r.cls == c for r in net.roads) for c in "ABC"}
        self.assertTrue(all(counts[c] > 0 for c in "ABC"), counts)
        joined = [r for r in net.roads if r.join_road is not None]
        self.assertGreater(len(joined), 0)
        for r in joined:
            parent = net.roads[r.join_road]
            point, param = nearest_on_polyline(parent.points, r.points[-1])
            self.assertLess(np.linalg.norm(point - r.points[-1]), 0.5)
            i = int(param)
            t = param - i
            ph = parent.heights[i] * (1 - t) + parent.heights[min(i + 1, len(parent.heights) - 1)] * t
            self.assertAlmostEqual(r.heights[-1], ph, places=3)
        for r in net.roads:
            self.assertLessEqual(path_stats(r)[1], classes[r.cls].max_grade + 1e-9)

    def test_mask_restricts_destinations(self):
        X, _ = grid(128)
        mask = (X < 0).astype(np.float32)
        classes = RoadNetworkEntity().class_params()
        net = generate_layout(np.zeros((128, 128)), SIZE, classes, seed=1, mask=mask)
        self.assertTrue(net.destinations)
        self.assertTrue(all(d.pos[0] < 0 for d in net.destinations))


class TestCarving(unittest.TestCase):
    N = 201  # 5 m pixels

    def carve(self, road_height):
        hm = np.zeros((self.N, self.N), dtype=np.float32)
        xs = np.linspace(-400, 400, 401)
        road = Road("A", np.column_stack([xs, np.zeros_like(xs)]), np.full(len(xs), road_height))
        classes = {c: RoadClassParams(c, width=8.0, shoulder=2.0, ditch_depth=0.0) for c in "ABC"}
        ew = EarthworkParams(fill_slope=0.5, cut_slope=1.0, max_width=60.0, camber=0.0)
        out, masks = carve_roads(hm, SIZE, RoadNetwork([road]), classes, ew)
        return out, masks

    def column(self, out):
        """Heights along a cross-section (z from 0 outward) at x = 0."""
        c = self.N // 2
        return out[c:, c], np.arange(0, self.N - c) * (SIZE / (self.N - 1))

    # At 5 m pixels the flat strip reaches 1.5 pixels past the surface (hw 4 + 7.5 = 11.5 m), wider
    # than the 2 m shoulder: every post a car's wheels interpolate between holds road height.
    def test_fill_embankment(self):
        out, masks = self.carve(4.0)
        h, d = self.column(out)
        self.assertAlmostEqual(float(h[0]), 4.0, places=4)          # surface
        self.assertAlmostEqual(float(h[1]), 4.0, places=4)          # d=5 m: flat strip
        self.assertAlmostEqual(float(h[2]), 4.0, places=4)          # d=10 m: flat strip (edge 11.5 m)
        # d=15 m: e=3.5 -> 4 - 0.5*3.5 = 2.25; d=20 m: e=8.5 -> max(0, -0.25) = 0 (meets ground)
        self.assertAlmostEqual(float(h[3]), 2.25, places=4)
        self.assertAlmostEqual(float(h[4]), 0.0, places=4)
        self.assertGreater(int(masks["A"][self.N // 2, self.N // 2]), 250)

    def test_cut_slope(self):
        out, _ = self.carve(-4.0)
        h, d = self.column(out)
        self.assertAlmostEqual(float(h[0]), -4.0, places=4)
        self.assertAlmostEqual(float(h[2]), -4.0, places=4)         # d=10 m: flat strip
        self.assertAlmostEqual(float(h[3]), -0.5, places=4)         # e=3.5 -> -4 + 1*3.5
        self.assertAlmostEqual(float(h[3 + 3]), 0.0, places=4)      # untouched beyond

    def test_fine_grid_keeps_the_shoulder(self):
        """At 1 m pixels the flat strip is just the shoulder (1.5 px < 2 m)."""
        n = 1001                                    # 1 m pixels on the 1000 m map
        hm = np.zeros((n, n), dtype=np.float32)
        xs = np.linspace(-400, 400, 401)
        road = Road("A", np.column_stack([xs, np.zeros_like(xs)]), np.full(len(xs), 4.0))
        classes = {c: RoadClassParams(c, width=8.0, shoulder=2.0, ditch_depth=0.0) for c in "ABC"}
        ew = EarthworkParams(fill_slope=0.5, cut_slope=1.0, max_width=60.0, camber=0.0)
        out, _ = carve_roads(hm, SIZE, RoadNetwork([road]), classes, ew)
        c = n // 2
        self.assertAlmostEqual(float(out[c + 6, c]), 4.0, places=4)    # d=6 m: shoulder edge
        self.assertAlmostEqual(float(out[c + 10, c]), 2.0, places=4)   # d=10 m: e=4 -> 4 - 2

    def test_bridge_abutments_flush_and_flat(self):
        """A bridge deck is flat across and overlaps the road by ~1.5 m: the crown flattens towards the
        span, and the road is carved a few metres into it, so the deck's end meets level road."""
        n = 1001
        hm = np.zeros((n, n), dtype=np.float32)
        xs = np.linspace(-400, 400, 401)                 # 2 m samples
        road = Road("A", np.column_stack([xs, np.zeros_like(xs)]), np.full(len(xs), 6.0))
        road.bridges = [(180, 220)]                      # x = -40 .. 40
        classes = {c: RoadClassParams(c, width=8.0, shoulder=2.0, ditch_depth=0.0) for c in "ABC"}
        ew = EarthworkParams(fill_slope=0.5, cut_slope=1.0, max_width=60.0, camber=0.02)
        out, _ = carve_roads(hm, SIZE, RoadNetwork([road]), classes, ew)
        c = n // 2
        col = lambda x: c + int(round(x))                # noqa: E731  (1 m pixels, x = column - c)
        for x in (-41.5, -40.0, -38.0, 38.0, 40.0, 41.5):   # deck overlap and abutments: level road
            for z in (-3.5, 0.0, 3.5):
                self.assertAlmostEqual(float(out[c + int(z), col(x)]), 6.0, delta=0.01, msg=(x, z))
        self.assertAlmostEqual(float(out[c, col(0.0)]), 0.0, places=4)   # the gap stays open
        # well away from the bridge the road is crowned again
        self.assertAlmostEqual(float(out[c + 3, col(-150.0)]), 6.0 - 0.02 * 3.0, delta=0.005)

    def test_ground_kept_under_bridge_decks(self):
        """A wide road on a side slope has its uphill edge in the ground near the span ends (spans are
        extended past where the ground falls away): the ground rose through the deck. Under the span it
        is kept UNDER_DECK below the deck, rising beyond the shoulders at the cut slope."""
        from src.core.road_carving import UNDER_DECK
        n = 1001
        yy = np.arange(n, dtype=np.float32)[:, None] - n // 2     # 1 m pixels; z rows
        hm = np.repeat(np.clip(0.5 * yy, -20.0, 30.0), n, axis=1).astype(np.float32)  # rises to +z
        xs = np.linspace(-400, 400, 401)
        road = Road("A", np.column_stack([xs, np.zeros_like(xs)]), np.full(len(xs), 2.0))
        road.bridges = [(180, 220)]                      # x = -40 .. 40
        classes = {c: RoadClassParams(c, width=8.0, shoulder=2.0, ditch_depth=0.0) for c in "ABC"}
        ew = EarthworkParams(fill_slope=0.5, cut_slope=1.0, max_width=60.0, camber=0.0)
        out, _ = carve_roads(hm, SIZE, RoadNetwork([road]), classes, ew)
        c = n // 2
        for x in (-30, -10, 0, 20, 35):
            for z in range(-7, 8):                       # deck + shoulders + 1 m
                self.assertLessEqual(float(out[c + z, c + x]), 2.0 - UNDER_DECK + 1e-4, msg=(x, z))
            # beyond, the cut rises at 1:1 until it meets the slope again
            self.assertAlmostEqual(float(out[c + 10, c + x]), min(2.0 - UNDER_DECK + 3.0, 5.0), delta=0.01)
            self.assertAlmostEqual(float(out[c + 40, c + x]), 20.0, delta=0.01)     # untouched slope
        # ground already below the deck stays as it was
        self.assertAlmostEqual(float(out[c - 10, c]), -5.0, delta=0.01)


class TestSettlementContinuations(unittest.TestCase):
    def test_rebuilt_street_keeps_its_junction_kind(self):
        """A town's main street carrying on from a road's open end (a spur's A road, an interchange's
        crossing road) is rebuilt when another route reaches its other gate: the rebuilt road lost its
        join_kind and became a T at that dead end (a flared mouth into empty ground)."""
        from src.core.road_generation import RoutingGrid, _Network, _Continuations, _attach
        grid = RoutingGrid(np.zeros((128, 128), np.float32), 2000.0, 128)
        net = _Network(grid)
        xs = np.linspace(-900.0, -300.0, 61)
        net.add_road(Road("A", np.column_stack([xs, np.zeros_like(xs)]), source="highway"))
        xs = np.linspace(300.0, -300.0, 61)               # gate at x = 300, carries on from road 0's end
        net.add_road(Road("A", np.column_stack([xs, np.zeros_like(xs)]), source="settlement", join_road=0,
                          join_kind="continue"))
        cont = _Continuations()
        cont.start.add(1)
        classes = {c: RoadClassParams(c, width=8.0) for c in "ABC"}
        xs = np.linspace(900.0, 300.0, 61)
        k = _attach(net, Road("A", np.column_stack([xs, np.zeros_like(xs)]), join_road=1), cont, classes)
        self.assertEqual(k, 1)
        r = net.roads[1]
        self.assertEqual((r.join_road, r.join_kind), (0, "continue"))
        self.assertGreater(float(r.points[0][0]), 800.0)   # one road from the new route's start


class TestDrivableSurfaces(unittest.TestCase):
    """Roads must not cut into each other: folded switchback legs, junction tails, export grids."""

    def classes(self):
        return {c: RoadClassParams(c, width=6.0, shoulder=1.0, max_grade=0.12, profile_smoothing=20.0)
                for c in "ABC"}

    def test_folded_legs_are_pushed_apart(self):
        from src.core.road_generation import _separate_legs, BENCH_SLOPE
        # 150 m east, a tight turn, 150 m back west only 6 m away and 10 m higher
        out = np.column_stack([np.linspace(0, 150, 76), np.zeros(76)])
        back = np.column_stack([np.linspace(150, 0, 76), np.full(76, 6.0)])
        pts = np.vstack([out, back[1:]])
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
        road = Road("B", pts, s * 10.0 / s[-1])            # climbs 10 m over the whole road
        p = self.classes()["B"]
        self.assertTrue(_separate_legs(road, p))
        # Every pair across the two legs has room for both benches and the slope between them
        # (the need shrinks towards the turn, where the legs are at similar heights)
        i, j = np.meshgrid(np.arange(10, 60), np.arange(90, 140), indexing="ij")
        gap = np.linalg.norm(road.points[i] - road.points[j], axis=2)
        need = p.width + 2 * p.shoulder + 1.0 + np.abs(road.heights[i] - road.heights[j]) / BENCH_SLOPE
        self.assertGreater(float((gap / need).min()), 0.9)
        self.assertGreater(float(np.abs(road.points[35, 1] - road.points[115, 1])), 12.0)  # was 6 m
        np.testing.assert_allclose(road.points[0], pts[0])        # ends stay put
        np.testing.assert_allclose(road.points[-1], pts[-1])

    def test_junction_tail_beside_parent_is_trimmed_and_merged(self):
        n = 201                                               # 5 m pixels
        X, Z = grid(n)
        hm = (0.08 * Z).astype(np.float32)                    # rises to the north
        parent = Road("A", np.column_stack([np.linspace(-400, 400, 161), np.zeros(161)]))
        # The child comes down from the north, then runs 80 m alongside the parent before joining
        down = np.column_stack([np.full(40, -100.0), np.linspace(200, 8, 40)])
        along = np.column_stack([np.linspace(-100, -20, 17)[1:], np.full(16, 8.0)])
        child = Road("B", np.vstack([down, along, [[-20.0, 0.0]]]), join_road=0)
        classes = self.classes()
        net = RoadNetwork([parent, child])
        compute_profiles(net, hm, SIZE, classes, max_deviation=8.0)
        c = net.roads[1]
        from scipy.spatial import cKDTree
        d = cKDTree(net.roads[0].points).query(c.points)[0]
        inside = c.points[d < 6.0 + 3.0 + 1.5 * SIZE / (n - 1)]
        tail = np.linalg.norm(np.diff(inside, axis=0), axis=1).sum() if len(inside) > 1 else 0.0
        self.assertLess(tail, 30.0)                           # no long run inside the parent's strip
        carved, _ = carve_roads(hm, SIZE, net, classes, EarthworkParams())
        from src.core.foliage import bilinear_heights
        for r in net.roads:
            z = bilinear_heights(carved, r.points, SIZE)
            self.assertLess(float(np.abs(z - r.heights).max()), 0.6, r.cls)

    def test_auto_export_resolution(self):
        self.assertEqual(beamng.auto_resolution(512, 3000.0), 2048)    # 1.47 m
        self.assertEqual(beamng.auto_resolution(1024, 4000.0), 2048)   # 1.95 m
        self.assertEqual(beamng.auto_resolution(512, 500.0), 512)
        self.assertEqual(beamng.auto_resolution(2048, 20000.0), 4096)  # capped

    def test_recarve_follows_profile_at_export_resolution(self):
        from src.core.exporter import resample_array
        from src.core.foliage import bilinear_heights
        X, Z = grid(129)                                      # ~7.8 m pixels
        hm = (20 * np.sin(X / 70.0) * np.cos(Z / 90.0)).astype(np.float32)
        ent = RoadNetworkEntity()
        ent.network = RoadNetwork([Road("B", np.column_stack([np.linspace(-450, 450, 451),
                                                              60 * np.sin(np.linspace(0, 6, 451))]))])
        compute_profiles(ent.network, hm, SIZE, ent.class_params(), max_deviation=8.0)
        coarse, _ = carve_roads(hm, SIZE, ent.network, ent.class_params(), ent.earthwork_params())
        fine = beamng.recarve_roads(resample_array(coarse, 1025), SIZE, [ent])
        r = ent.network.roads[0]
        err = np.abs(bilinear_heights(fine, r.points, SIZE) - r.heights)
        self.assertLess(float(err.max()), 0.15)

    def test_road_material_layer_at_export_resolution(self):
        # The road's terrain material follows the surface at the export resolution, not the editor
        # grid's 7.8 m pixels resampled (sawtooth edges metres past the decal)
        from src.core.exporter import resample_array
        from src.core.road_carving import project_pixels, world_to_pixel
        X, Z = grid(129)
        hm = (20 * np.sin(X / 70.0) * np.cos(Z / 90.0)).astype(np.float32)
        ent = RoadNetworkEntity()
        ent.network = RoadNetwork([Road("B", np.column_stack([np.linspace(-450, 450, 451),
                                                              60 * np.sin(np.linspace(0, 6, 451))]))])
        compute_profiles(ent.network, hm, SIZE, ent.class_params(), max_deviation=8.0)
        _, ent.road_masks = carve_roads(hm, SIZE, ent.network, ent.class_params(), ent.earthwork_params())
        n = 1025
        masks = []
        beamng.recarve_roads(resample_array(hm, n), SIZE, [ent], masks)
        road = ent.network.roads[0]
        hw = road_params(road, ent.class_params()).width / 2
        px = SIZE / (n - 1)

        def farthest(result):
            layers, names = result
            rows, cols = np.nonzero(layers == names.index(ent.class_params()["B"].terrain_material))
            self.assertGreater(len(rows), 0)
            pts = world_to_pixel(road.points, SIZE, n)
            proj = project_pixels(pts, [np.zeros(len(pts))], 40 / px, n)
            d = np.full((n, n), np.inf)
            d[proj[0], proj[1]] = proj[2] * px
            return float(d[rows, cols].max())
        fine = beamng.terrain_layer_map([ent], n, "Grass", road_masks=masks, size=SIZE)
        coarse = beamng.terrain_layer_map([ent], n, "Grass", size=SIZE)
        # The road material covers the shoulder plus one terrain square (wheels at the edge line
        # stay on the road's ground model), and no further
        shoulder = ent.class_params()["B"].shoulder
        self.assertLess(farthest(fine), hw + shoulder + 2 * px)
        self.assertGreater(farthest(fine), hw + shoulder)
        self.assertGreater(farthest(coarse), farthest(fine) + 1.0)


class TestRoadEntity(unittest.TestCase):
    def scene(self):
        root = TerrainEntity()
        root.set_property("Resolution", "512")
        gen = GeneratorEntity("Generator")
        gen.set_property("Amplitude", 30.0)
        gen.set_property("Scale", 400.0)
        root.add_child(gen)
        roads = RoadNetworkEntity()
        roads.set_property("Routing Resolution", "128")
        for c in "ABC":
            roads.set_property(f"{c} Count", 2)
        root.add_child(roads)
        return root, gen, roads

    def run_scene(self, root):
        hm, _ = root.process(xp.zeros((512, 512), xp.float32), terrain_size=SIZE, input_version="ROOT")
        return np.array(to_cpu(hm))

    def test_earthwork_change_reuses_layout(self):
        import src.core.road_entity as module
        root, gen, roads = self.scene()
        with mock.patch.object(module, "generate_layout", wraps=module.generate_layout) as layout:
            first = self.run_scene(root)
            self.assertEqual(layout.call_count, 1)
            roads.set_property("Fill Slope", 0.3)
            second = self.run_scene(root)
            self.assertEqual(layout.call_count, 1, "earthwork-only change must not re-route")
            self.assertFalse(np.allclose(first, second))
            roads.set_property("Seed", 5)
            self.run_scene(root)
            self.assertEqual(layout.call_count, 2)
            # upstream terrain change re-routes, unless the layout is locked
            gen.set_property("Seed", 9)
            self.run_scene(root)
            self.assertEqual(layout.call_count, 3)
            roads.set_property("Lock Layout", True)
            self.run_scene(root)
            calls = layout.call_count
            gen.set_property("Seed", 10)
            self.run_scene(root)
            self.assertEqual(layout.call_count, calls)

    def test_manual_roads_and_undo(self):
        root, _, roads = self.scene()
        for c in "ABC":
            roads.set_property(f"{c} Count", 0)
        roads.set_property("A Through Roads", 0)
        old = roads.get_extra_data()
        new = {"roads": [{"cls": "B", "points": [[-300, -300], [0, -100], [300, 200]]}],
               "destinations": [{"cls": "C", "pos": [-300, 300]}]}
        cmd = EditRoadDataCommand(roads, old, new)
        cmd.redo()
        self.run_scene(root)
        self.assertEqual([r.source for r in roads.network.roads], ["manual", "auto"])
        self.assertEqual(roads.network.roads[1].join_road, 0, "C trail joins the manual road")
        cmd.undo()
        self.run_scene(root)
        self.assertEqual(roads.network.roads, [])

    def test_serializer_round_trip(self):
        root, _, roads = self.scene()
        roads.set_manual_data({"roads": [{"cls": "A", "points": [[1, 2], [3, 4]]}],
                               "destinations": [{"cls": "B", "pos": [5, 6]}]})
        roads.set_property("B Width", 7.0)
        data = json.loads(json.dumps(SceneSerializer.serialize_tree(root)))
        loaded = SceneSerializer.deserialize_tree(data)
        copy = [e for e in loaded.get_children() if isinstance(e, RoadNetworkEntity)][0]
        self.assertEqual(copy.manual, roads.manual)
        self.assertEqual(copy.get_property("B Width"), 7.0)


class TestBeamNG(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_ter_round_trip(self):
        rng = np.random.RandomState(0)
        h = rng.randint(0, 65535, size=(64, 64)).astype(np.uint16)
        layers = rng.randint(0, 3, size=(64, 64)).astype(np.uint8)
        path = os.path.join(self.dir, "t.ter")
        beamng.write_ter(path, h, layers, ["Grass", "asphalt", "Dirt"])
        back = beamng.read_ter(path)
        self.assertEqual(back["version"], 9)
        np.testing.assert_array_equal(back["heights"], h)
        np.testing.assert_array_equal(back["layers"], layers)
        self.assertEqual(back["materials"], ["Grass", "asphalt", "Dirt"])
        self.assertEqual(os.path.getsize(path), 5 + 64 * 64 * 3 + 4 + sum(1 + len(m) for m in back["materials"]))

    @unittest.skipUnless(os.path.exists(SAMPLE_TER), "sample BeamNG level not available")
    def test_reads_shipped_level_terrain(self):
        ter = beamng.read_ter(SAMPLE_TER)
        self.assertEqual(ter["size"], 4096)
        self.assertEqual(len(ter["materials"]), 30)
        consumed = 5 + ter["size"] ** 2 * 3 + 4 + sum(1 + len(m) for m in ter["materials"])
        self.assertEqual(consumed, os.path.getsize(SAMPLE_TER))

    def test_export_level(self):
        level = os.path.join(self.dir, "my_level")
        os.makedirs(os.path.join(level, "main", "MissionGroup"))
        with open(os.path.join(level, "info.json"), "w") as f:
            f.write("{}")
        existing = '{"name":"PlayerDropPoints","class":"SimGroup","__parent":"MissionGroup","x":0.200000003}'
        parent_items = os.path.join(level, "main", "MissionGroup", "items.level.json")
        with open(parent_items, "w") as f:
            f.write(existing)  # no trailing newline on purpose

        root = TerrainEntity()
        root.set_property("Resolution", "512")
        gen = GeneratorEntity("Generator")
        gen.set_property("Amplitude", 30.0)
        root.add_child(gen)
        roads = RoadNetworkEntity()
        roads.set_property("Routing Resolution", "128")
        root.add_child(roads)
        hm, _ = root.process(xp.zeros((512, 512), xp.float32), terrain_size=SIZE, input_version="ROOT")
        hm = np.array(to_cpu(hm))

        for _ in range(2):  # re-export must not duplicate the group declaration
            ok, msg, files = beamng.export_level(level, hm, SIZE, [roads])
            self.assertTrue(ok, msg)

        with open(parent_items, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], existing, "existing level objects must be untouched")
        self.assertEqual(sum('"name":"terrano"' in l for l in lines), 1)

        with open(os.path.join(level, "main", "MissionGroup", "terrano", "items.level.json"),
                  encoding="utf-8") as f:
            objects = [json.loads(l) for l in f]
        block = [o for o in objects if o["class"] == "TerrainBlock"][0]
        decals = [o for o in objects if o["class"] == "DecalRoad"]
        self.assertGreater(len(decals), 5)
        self.assertTrue(all(len(o["nodes"]) >= 2 and len(o["nodes"][0]) == 4 for o in decals))

        ter = beamng.read_ter(os.path.join(level, "terrano.ter"))
        self.assertEqual(ter["size"], 512)
        world = block["position"][2] + ter["heights"].astype(np.float64) / 65535.0 * block["maxHeight"]
        # within one quantisation step (the hidden signature, core/watermark.py, picks the parity)
        self.assertLess(np.abs(world - hm).max(), 1.05 * block["maxHeight"] / 65535.0)
        self.assertIn("Asphalt", ter["materials"])  # class A default
        self.assertGreater(int((ter["layers"] == ter["materials"].index("Asphalt")).sum()), 100)

        # Road nodes sit on the exported terrain: sample .ter at node (x, y) = (col, row) * squareSize
        node = np.array([n for o in decals if o["material"] != "m_line_yellow" for n in o["nodes"]])
        col = np.clip(np.rint(node[:, 0] / block["squareSize"]).astype(int), 0, 511)
        row = np.clip(np.rint(node[:, 1] / block["squareSize"]).astype(int), 0, 511)
        self.assertLess(np.median(np.abs(world[row, col] - node[:, 2])), 0.3)


class TestBridgesWaterMarkings(unittest.TestCase):
    N = 512

    def road_on(self, hm, points, water=None):
        from tests.test_water import FixedTerrain
        root = TerrainEntity()
        root.add_child(FixedTerrain(hm))
        if water is not None:
            root.add_child(water)
        roads = RoadNetworkEntity()
        roads.set_property("Mode", "Manual Only")
        roads.set_manual_data({"roads": [{"cls": "A", "points": points}], "destinations": []})
        root.add_child(roads)
        out, _ = root.process(xp.zeros((self.N, self.N), xp.float32), terrain_size=SIZE, input_version="R")
        return np.array(to_cpu(out)), roads

    def test_gorge_bridge(self):
        X, _ = grid(self.N)
        hm = (50.0 - 40.0 * np.exp(-(X / 25.0) ** 2)).astype(np.float32)
        out, roads = self.road_on(hm, [[-400, 10], [0, 0], [400, -10]])
        road = roads.network.roads[0]
        self.assertEqual(len(road.bridges), 1)
        a, b = road.bridges[0]
        self.assertLess(road.points[a, 0], -25)
        self.assertGreater(road.points[b, 0], 25)
        # Terrain and road mask untouched under the deck
        under = np.abs(X) < 15
        rows = slice(self.N // 2 - 10, self.N // 2 + 10)
        np.testing.assert_array_equal(out[rows][under[rows]], hm[rows][under[rows]])
        self.assertEqual(int(roads.road_masks["A"][rows][under[rows]].max()), 0)
        # Deck stays within the max grade and well above the gorge floor
        g = np.abs(np.diff(road.heights)) / np.linalg.norm(np.diff(road.points, axis=0), axis=1)
        self.assertLessEqual(g.max(), roads.class_params()["A"].max_grade + 1e-6)
        mid = (a + b) // 2
        self.assertGreater(road.heights[mid], 40.0)

        # Flat ground: no bridges
        _, flat = self.road_on(np.full_like(hm, 20.0), [[-400, 10], [400, -10]])
        self.assertEqual(flat.network.roads[0].bridges, [])

    def test_causeway_where_water_cannot_be_bridged(self):
        from src.core.water_entity import WaterEntity
        from src.core.foliage import sample_grid
        from src.core.road_carving import bridge_flags
        X, Z = grid(self.N)
        r = np.hypot(X, Z)
        hm = (60.0 - 12.0 * np.clip((260.0 - r) / 60.0, 0.0, 1.0) + 0.002 * r).astype(np.float32)  # a basin
        water = WaterEntity()
        water.set_property("Lake Min Area (ha)", 1.0)
        water.set_property("Lake Min Depth", 1.0)
        water.set_property("Rivers", False)
        roads_kw = {"Bridge Max Span": 40.0}
        from tests.test_water import FixedTerrain
        root = TerrainEntity()
        root.add_child(FixedTerrain(hm))
        root.add_child(water)
        roads = RoadNetworkEntity()
        roads.set_property("Mode", "Manual Only")
        for k, v in roads_kw.items():
            roads.set_property(k, v)
        roads.set_manual_data({"roads": [{"cls": "A", "points": [[-450, 5], [0, 0], [450, -5]]}], "destinations": []})
        root.add_child(roads)
        out, _ = root.process(xp.zeros((self.N, self.N), xp.float32), terrain_size=SIZE, input_version="R")
        out = np.array(to_cpu(out))
        self.assertTrue(any(b.kind == "lake" for b in water.water.bodies))
        road = roads.network.roads[0]
        level = np.nan_to_num(water.water.level_map, nan=-1e9).astype(np.float32)
        w = sample_grid(level, road.points, SIZE, order=0)
        wet = w > -1e8
        self.assertGreater(wet.sum(), 100, "the road crosses the lake")
        flags = bridge_flags(road)
        causeway = wet & (~flags if flags is not None else True)
        self.assertGreater(causeway.sum(), 100, "too long to bridge")
        self.assertTrue(np.all(road.heights[wet] >= w[wet] + 0.9), "never under water")
        ground = sample_grid(out, road.points, SIZE)
        self.assertTrue(np.all(ground[causeway] > w[causeway] + 0.5), "an embankment is carved under it")
        g = np.abs(np.diff(road.heights)) / np.linalg.norm(np.diff(road.points, axis=0), axis=1)
        self.assertLessEqual(g.max(), roads.class_params()["A"].max_grade + 1e-6)

    def test_fords_wade_through_on_the_bed(self):
        """A class with Fords crosses water on the bed: no causeway, no bridge, the road under water."""
        from src.core.water_entity import WaterEntity
        from src.core.foliage import sample_grid
        from tests.test_water import FixedTerrain
        X, Z = grid(self.N)
        r = np.hypot(X, Z)
        hm = (60.0 - 3.0 * np.clip((120.0 - r) / 40.0, 0.0, 1.0) + 0.002 * r).astype(np.float32)  # a pond
        water = WaterEntity()
        water.set_property("Lake Min Area (ha)", 0.5)
        water.set_property("Lake Min Depth", 1.0)
        water.set_property("Rivers", False)
        root = TerrainEntity()
        root.add_child(FixedTerrain(hm))
        root.add_child(water)
        roads = RoadNetworkEntity()
        roads.set_property("Mode", "Manual Only")
        roads.set_property("C Fords", True)
        roads.set_property("C Max Grade %", 40.0)
        roads.set_manual_data({"roads": [{"cls": "C", "points": [[-450, 5], [0, 0], [450, -5]]}], "destinations": []})
        root.add_child(roads)
        root.process(xp.zeros((self.N, self.N), xp.float32), terrain_size=SIZE, input_version="R")
        self.assertTrue(roads.class_params()["C"].fords)
        road = roads.network.roads[0]
        level = np.nan_to_num(water.water.level_map, nan=-1e9).astype(np.float32)
        w = sample_grid(level, road.points, SIZE, order=0)
        wet = w > -1e8
        self.assertGreater(wet.sum(), 20, "the trail crosses the pond")
        self.assertEqual(road.bridges, [])
        self.assertLess(float(np.min(road.heights[wet] - w[wet])), -1.0, "the ford is under water")

    def test_river_bridge_clears_water(self):
        from src.core.water_entity import WaterEntity
        X, Z = grid(self.N)
        hm = (0.05 * np.abs(X) - 0.02 * Z + 100.0).astype(np.float32)  # river along x = 0
        water = WaterEntity()
        water.set_property("Min Catchment (km2)", 0.05)
        water.set_property("Lakes", False)
        out, roads = self.road_on(hm, [[-300, 0], [300, 0]], water)
        self.assertTrue(water.water.rivers)
        road = roads.network.roads[0]
        self.assertEqual(len(road.bridges), 1)
        a, b = road.bridges[0]
        level = water.water.level_map
        from src.core.foliage import sample_grid
        wl = sample_grid(np.nan_to_num(level, nan=-1e9), road.points[a:b + 1], SIZE, order=0)
        wet = wl > -1e8
        self.assertTrue(wet.any())
        self.assertTrue(np.all(road.heights[a:b + 1][wet] >= wl[wet] + 3.0 - 1e-6))

    def test_water_crossing_cost(self):
        from src.core.roads import RoadClassParams
        hm = np.zeros((256, 256), np.float32)
        X, Z = grid(256)
        water = (np.hypot(X, Z) < 150).astype(np.float32)  # a lake between the two destinations
        classes = {"A": RoadClassParams("A", count=0), "B": RoadClassParams("B", enabled=False),
                   "C": RoadClassParams("C", enabled=False)}
        dests = [{"cls": "A", "pos": [-350, 0]}, {"cls": "A", "pos": [350, 0]}]

        def wet_length(cost):
            net = generate_layout(hm, SIZE, classes, routing_res=128, manual_destinations=dests,
                                  procedural=False, water=water, water_cost=cost)
            pts = net.roads[0].points
            return float((np.hypot(pts[:, 0], pts[:, 1]) < 150).mean())

        self.assertGreater(wet_length(0.0), 0.2)
        self.assertEqual(wet_length(50.0), 0.0)

    def test_marking_lines(self):
        from src.exporters.beamng import decal_roads, BeamNGExportOptions, DEFAULT_MARKINGS
        pts = np.column_stack([np.linspace(-100, 100, 201), np.zeros(201)])
        net = RoadNetwork(roads=[Road("A", pts, np.full(201, 10.0)), Road("B", pts + [0, 50], np.full(201, 10.0)),
                                 Road("C", pts + [0, 100], np.full(201, 10.0))])
        classes = {"A": RoadClassParams("A", width=8.0, decal_material="asphalt", centre_line="Double",
                                        edge_lines=True),
                   "B": RoadClassParams("B", width=6.0, decal_material="asphalt", centre_line="Dashed"),
                   "C": RoadClassParams("C", width=3.0, decal_material="dirt")}
        objs = decal_roads(net, SIZE, classes, "g", BeamNGExportOptions())
        lines = [o for o in objs if "_line" in o["name"]]
        a_lines = [o for o in lines if o["name"].startswith("g_A_")]
        self.assertEqual(len(a_lines), 4)
        offsets = sorted(round(o["nodes"][0][1] - SIZE / 2, 3) for o in a_lines)
        e = 4.0 - 0.25 - 0.075
        np.testing.assert_allclose(offsets, [-e, -0.175, 0.175, e], atol=1e-3)
        self.assertEqual({o["material"] for o in a_lines}, {DEFAULT_MARKINGS["centre_solid"], DEFAULT_MARKINGS["edge"]})
        b_lines = [o for o in lines if o["name"].startswith("g_B_")]
        self.assertEqual([o["material"] for o in b_lines], [DEFAULT_MARKINGS["centre_dashed"]])
        self.assertFalse([o for o in lines if o["name"].startswith("g_C_")])
        self.assertTrue(all(o["drivability"] == -1 for o in lines), "markings are not AI roads")
        objs = decal_roads(net, SIZE, classes, "g", BeamNGExportOptions(markings=False))
        self.assertEqual(len(objs), 3)


if __name__ == "__main__":
    unittest.main()
