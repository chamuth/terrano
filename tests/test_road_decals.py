"""Per-road widths and the BeamNG road decal layers (surface, wear overlay, edge blends, junction dirt)."""
import io
import unittest

import numpy as np
from PIL import Image

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity
from src.core.road_entity import RoadNetworkEntity, CLASS_DEFAULTS
from src.core.roads import Road, RoadNetwork, assign_widths, road_params
from src.exporters import beamng
from tests.test_water import FixedTerrain

SIZE = 500.0
N = 512


def straight(x0, z0, x1, z1, n=200):
    return np.column_stack([np.linspace(x0, x1, n), np.linspace(z0, z1, n)])


def junction_network(child_cls="C"):
    """An A road along x (z = 0) and a road coming from -z that ends on it (a T-junction)."""
    parent = Road("A", straight(-200, 0, 200, 0), np.zeros(200))
    child = Road(child_cls, straight(0, -100, 0, 0, 100), np.zeros(100), join_road=0)
    return RoadNetwork(roads=[parent, child])


def beam(xz):
    """Terrano world x/z -> BeamNG x/y."""
    return np.asarray(xz, float) + SIZE / 2


def decals(net, classes, ent, verge_fn=None):
    flat = lambda xz: np.zeros(len(xz))  # noqa: E731
    return beamng.decal_roads(net, SIZE, classes, "g", beamng.BeamNGExportOptions(), ent.marking_materials(),
                              heights_fn=flat, verge_fn=verge_fn)


class TestWidths(unittest.TestCase):
    def test_assign_widths(self):
        classes = RoadNetworkEntity().class_params()
        roads = [Road("A", straight(0, 0, 10, 0, 5)) for _ in range(20)] + \
                [Road("C", straight(0, 0, 10, 0, 5)) for _ in range(20)]
        assign_widths(roads, classes, seed=3)
        a = np.array([r.width for r in roads[:20]])
        c = np.array([r.width for r in roads[20:]])
        pa, pc = classes["A"], classes["C"]
        self.assertTrue(np.all(np.abs(a - pa.width) <= pa.width * pa.width_variation + 0.125))
        self.assertTrue(np.all(np.abs(c - pc.width) <= pc.width * pc.width_variation + 0.125))
        self.assertGreater(len(np.unique(a)), 3, "main roads differ in width")
        np.testing.assert_allclose(a * 4, np.round(a * 4))           # quarter metres
        again = [Road("A", straight(0, 0, 10, 0, 5)) for _ in range(20)]
        assign_widths(again, classes, seed=3)
        np.testing.assert_array_equal([r.width for r in again], a)   # stable for a seed
        assign_widths(again, classes, seed=4)
        self.assertFalse(np.array_equal([r.width for r in again], a))
        classes["A"].width_variation = 0.0
        assign_widths(again, classes, seed=4)
        self.assertTrue(all(r.width == pa.width for r in again))
        self.assertEqual(road_params(again[0], classes).width, pa.width)

    def test_carving_uses_each_roads_width(self):
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        root.set_property("Resolution", N)
        root.add_child(FixedTerrain(np.full((N, N), 50.0, np.float32)))
        roads = RoadNetworkEntity()
        roads.set_property("Mode", "Manual Only")
        roads.set_property("A Width Variation %", 40.0)
        roads.set_property("A Shoulder", 0.0)
        roads.set_manual_data({"roads": [{"cls": "A", "points": [[-200, -100], [200, -100]]},
                                         {"cls": "A", "points": [[-200, 100], [200, 100]]}],
                               "destinations": []})
        root.add_child(roads)
        root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
        widths = [r.width for r in roads.network.roads]
        self.assertNotEqual(widths[0], widths[1])
        px = SIZE / (N - 1)
        col = roads.road_masks["A"][:, N // 2] > 127
        for road in roads.network.roads:
            row = int(round((road.points[0, 1] + SIZE / 2) / px))
            band = col[row - 20:row + 21]
            self.assertAlmostEqual(band.sum() * px, road.width, delta=1.6 * px)


class TestRoadDecals(unittest.TestCase):
    def setUp(self):
        self.ent = RoadNetworkEntity()
        self.classes = self.ent.class_params()

    def by_name(self, objs, part):
        return [o for o in objs if part in o["name"]]

    def test_layers_and_order(self):
        objs = decals(junction_network(), self.classes, self.ent)
        self.assertTrue(all(o["class"] == "DecalRoad" for o in objs))
        surf = {o["material"] for o in objs if o["name"] in ("g_A_0", "g_C_1")}
        self.assertEqual(surf, {CLASS_DEFAULTS["A"]["decal"], CLASS_DEFAULTS["C"]["decal"]})
        wear = self.by_name(objs, "_wear")
        self.assertEqual({o["material"] for o in wear}, {CLASS_DEFAULTS["A"]["overlay"], CLASS_DEFAULTS["C"]["overlay"]})
        prio = lambda part: {o["renderPriority"] for o in self.by_name(objs, part)}  # noqa: E731
        line, dirt, over, edge = prio("_line"), prio("junction_dirt"), prio("_wear"), prio("_edge")
        surface = {o["renderPriority"] for o in objs if o["name"] in ("g_A_0", "g_C_1")}
        self.assertLess(max(line), min(dirt))
        self.assertLess(max(dirt), min(over))
        self.assertLess(max(over), min(edge))
        self.assertLess(max(edge), min(surface))
        a, c = [next(o for o in objs if o["name"] == n)["renderPriority"] for n in ("g_A_0", "g_C_1")]
        self.assertLess(a, c, "the main road draws over the trail that joins it")
        # Decals with their own markings never claim to be drivable
        self.assertTrue(all(o["drivability"] == -1 for o in objs if o["name"] not in ("g_A_0", "g_C_1")))
        # The joining road's wear overlay stops at the main road's edge
        pw = road_params(junction_network().roads[0], self.classes).width
        cw = next(o for o in wear if o["name"].startswith("g_C_1"))
        self.assertLess(max(n[1] for n in cw["nodes"]), beam([0, -pw / 2])[1] + 0.01)

    def test_edges_follow_the_verge_and_break_at_the_mouth(self):
        grass_on_left = lambda xz: np.asarray(xz)[:, 1] > 0  # noqa: E731  (+z = left of the A road)
        objs = decals(junction_network(), self.classes, self.ent, grass_on_left)
        p = road_params(junction_network().roads[0], self.classes)
        left, right = self.by_name(objs, "g_A_0_edgeL"), self.by_name(objs, "g_A_0_edgeR")
        self.assertEqual({o["material"] for o in left}, {p.grass_edge_material})
        self.assertEqual({o["material"] for o in right}, {p.dirt_edge_material})
        for o in left + right:
            nd = np.array(o["nodes"])
            self.assertEqual(nd[0, 3], p.edge_width)
            z = nd[:, 1] - SIZE / 2
            # On the verge like stock levels: the hard edge at the asphalt, the fade outside
            np.testing.assert_allclose(np.abs(z), p.width / 2 + beamng.EDGE_DECAL_OUTSET * p.edge_width, atol=0.05)
            # Like stock levels, the road is on the right of the edge decal's direction (BeamNG lays
            # u = 0, the textures' faded side, on the left)
            d = nd[-1, :2] - nd[0, :2]
            rn = np.array([d[1], -d[0]])
            self.assertGreater(float(np.dot(np.array([nd[0, 0], SIZE / 2]) - nd[0, :2], rn)), 0, o["name"])
        self.assertEqual(len(left), 1)
        self.assertEqual(len(right), 2, "the right edge breaks where the trail comes in")
        xs = sorted((np.array(o["nodes"])[:, 0] - SIZE / 2).tolist() for o in right)
        self.assertLess(max(xs[0]), -1.0)
        self.assertGreater(min(xs[1]), 1.0)
        # The trail's own edges stop at the main road
        for o in self.by_name(objs, "g_C_1_edge"):
            self.assertLess(max(n[1] for n in o["nodes"]), beam([0, -p.width / 2])[1] + 0.01)

    def test_junction_dirt(self):
        objs = decals(junction_network(), self.classes, self.ent)
        dirt = self.by_name(objs, "junction_dirt")
        self.assertEqual(len(dirt), 2, "one track for each turn")
        self.assertEqual({o["material"] for o in dirt}, {"dirt_road_flows"})
        pw = road_params(junction_network().roads[0], self.classes).width
        length = self.ent.marking_materials()["junction_dirt_length"]
        ends = []
        for o in dirt:
            nd = np.array(o["nodes"])[:, :2] - SIZE / 2
            self.assertLess(nd[0, 1], -pw / 2, "starts up the dirt road")
            self.assertAlmostEqual(abs(nd[-1, 0]), length, delta=1.0)
            # Right-hand traffic: heading +x the near lane is at -z, heading -x at +z
            self.assertAlmostEqual(nd[-1, 1], -np.sign(nd[-1, 0]) * pw / 4, delta=0.2)
            ends.append(np.sign(nd[-1, 0]))
            self.assertEqual(o["startEndFade"][0], 2)
        self.assertEqual(sorted(ends), [-1, 1])
        # Only unpaved roads joining paved ones
        self.assertFalse(self.by_name(decals(junction_network("B"), self.classes, self.ent), "junction_dirt"))
        self.ent.set_property("Junction Dirt Material", "")
        self.assertFalse(self.by_name(decals(junction_network(), self.classes, self.ent), "junction_dirt"))

    def test_no_edges_on_bridges(self):
        net = junction_network()
        net.roads[0].bridges = [(80, 120)]
        objs = decals(net, self.classes, self.ent)
        for o in self.by_name(objs, "g_A_0_edge"):
            x = np.array(o["nodes"])[:, 0] - SIZE / 2
            span = net.roads[0].points[[80, 120], 0]
            self.assertFalse(np.any((x > span[0] + 0.5) & (x < span[1] - 0.5)))
        self.assertTrue(any(o.get("overObjects") for o in self.by_name(objs, "g_A_0_wear")))


class _FakeCatalog:
    """Just enough of AssetCatalog for decal_texture_length: one material with a 256x1024 texture."""

    def __init__(self):
        buf = io.BytesIO()
        Image.new("RGB", (256, 1024)).save(buf, "PNG")
        self.png = buf.getvalue()

    def find(self, kind, name):
        from types import SimpleNamespace
        return SimpleNamespace(vpath="levels/x/art/road/main.materials.json") if name == "edge" else None

    def definition(self, asset):
        return {"Stages": [{"baseColorMap": "/levels/x/art/road/edge_b.color.png"}]}

    @property
    def vfs(self):
        from types import SimpleNamespace
        return SimpleNamespace(exists=lambda p: p == "levels/x/art/road/edge_b.color.png", read=lambda p: self.png)


class TestDecalHelpers(unittest.TestCase):
    def test_texture_length_from_aspect(self):
        cat = _FakeCatalog()
        self.assertEqual(beamng.decal_texture_length(cat, "edge", 2.0, 99), 8.0)   # 1:4 texture at 2 m
        self.assertEqual(beamng.decal_texture_length(cat, "edge", 1.5, 99), 6.0)
        self.assertEqual(beamng.decal_texture_length(cat, "other", 2.0, 99), 99)
        self.assertEqual(beamng.decal_texture_length(None, "edge", 2.0, 7), 7)

    def test_verge_sampler(self):
        class Ground:
            index_map = np.zeros((64, 64), np.uint8)
            index_map[:, 32:] = 1
            index_map[:4, :] = 255                                    # unpainted strip

            def layer_colors(self):
                return [(0.42, 0.6, 0.29), (0.6, 0.53, 0.34)]         # meadow, dirt/grass verge

        flat = lambda xz: np.zeros(len(xz))  # noqa: E731
        fn = beamng.verge_sampler([Ground()], flat, SIZE)
        pts = np.array([[-100.0, 0.0], [100.0, 0.0], [100.0, -248.0]])
        np.testing.assert_array_equal(fn(pts), [True, False, True])
        steep = lambda xz: np.asarray(xz)[:, 0] * 1.0  # noqa: E731   (45 degrees)
        np.testing.assert_array_equal(beamng.verge_sampler([Ground()], steep, SIZE)(pts), [False, False, False])
        np.testing.assert_array_equal(beamng.verge_sampler([], flat, SIZE)(pts), [True, True, True])


class TestDecalNodes(unittest.TestCase):
    """DecalRoad nodes: few and evenly spaced (BeamNG's spline folds over dense or uneven nodes)."""

    def road(self):
        # 100 m straight, a 180 deg hairpin of radius 12 m sampled every 0.5 m, then 100 m back
        a = straight(-100, 0, 0, 0, 201)
        t = np.linspace(-np.pi / 2, np.pi / 2, int(np.pi * 12 / 0.5))
        arc = np.column_stack([12 * np.cos(t), 12 + 12 * np.sin(t)])
        b = straight(0, 24, -100, 24, 201)
        return np.vstack([a, arc[1:], b[1:]])

    def test_spacing_and_ends(self):
        pts = self.road()
        width = 8.0
        nodes = np.array(beamng._line_nodes(pts, np.zeros(len(pts)), SIZE, width))
        xy = nodes[:, :2] - SIZE / 2
        np.testing.assert_allclose(xy[0], pts[0], atol=1e-3)
        np.testing.assert_allclose(xy[-1], pts[-1], atol=1e-3)
        gaps = np.linalg.norm(np.diff(xy, axis=0), axis=1)
        self.assertGreater(gaps.min(), 0.6 * width)        # never bunched up around the bend
        self.assertLessEqual(gaps.max(), beamng.DECAL_MAX_SPACING + 1e-6)
        self.assertLess(len(nodes), 25)                    # was one node per sample around the arc
        on_arc = np.abs(np.linalg.norm(xy - [0, 12], axis=1) - 12) < 0.05
        self.assertGreaterEqual(on_arc.sum(), 3)           # but the bend still has nodes on it

    def test_straight_uses_long_spacing(self):
        pts = straight(-150, 0, 150, 0, 600)
        at = beamng.decal_node_positions(pts, 6.0)
        self.assertLessEqual(len(at), 12)
        self.assertAlmostEqual(at[-1], 300.0, places=6)

    def test_spacing_changes_gradually(self):
        """BeamNG lays a Catmull-Rom spline through the nodes: where 30 m spacing met 4 m (bends) or 2 m
        (a junction flare) it overshot by metres - wavy lines and surfaces. Neighbouring gaps stay close,
        and a flare (much wider than the road) doesn't stretch the spacing along the rest of it."""
        def ratios(xy):
            g = np.linalg.norm(np.diff(xy, axis=0), axis=1)
            return np.maximum(g[1:], g[:-1]) / np.minimum(g[1:], g[:-1])
        pts = self.road()
        nodes = np.array(beamng._line_nodes(pts, np.zeros(len(pts)), SIZE, 8.0))
        self.assertLess(ratios(nodes[:, :2]).max(), 1.6)
        # a straight road ending in a flared junction mouth (8 -> 32 m over its last 20 m)
        pts = straight(-300, 0, 0, 0, 601)
        w = np.full(len(pts), 8.0)
        w[-41:] = np.linspace(8.0, 32.0, 41)
        nodes = np.array(beamng._line_nodes(pts, np.zeros(len(pts)), SIZE, w))
        self.assertLess(ratios(nodes[:, :2]).max(), 1.6)
        gaps = np.linalg.norm(np.diff(nodes[:, :2], axis=0), axis=1)
        self.assertLessEqual(gaps[-10:].max(), beamng.WIDTH_NODE_SPACING + 0.5)    # follows the flare
        # the flare's width doesn't set the minimum spacing on a bend elsewhere
        at = beamng.decal_node_positions(self.road(), 32.0, widths=np.r_[np.full(len(self.road()) - 5, 8.0),
                                                                          np.full(5, 32.0)])
        self.assertLess(float(np.diff(at).min()), 12.0)

    def test_short_piece_keeps_its_ends(self):
        pts = straight(0, 0, 2, 0, 5)
        nodes = beamng._line_nodes(pts, np.zeros(5), SIZE, 6.0)
        self.assertEqual(len(nodes), 2)



class TestAIRoads(unittest.TestCase):
    """Invisible drivable DecalRoads for BeamNG's AI and traffic (beamng.ai_roads)."""

    def setUp(self):
        self.ent = RoadNetworkEntity()
        self.classes = self.ent.class_params()

    def net(self):
        # The C road stops at the A road's edge, as trimmed approaches do, 5 m short of its centreline
        net = junction_network()
        child = net.roads[1]
        child.points = straight(30, -100, 30, -5, 100)
        child.heights = np.zeros(100)
        net.roads[0].heights = np.full(200, 2.0)
        return net

    def ai(self, net):
        return beamng.ai_roads(net, SIZE, self.classes, "g", beamng.BeamNGExportOptions())

    def test_one_invisible_road_per_road(self):
        out = self.ai(self.net())
        self.assertEqual([o["name"] for o in out], ["g_ai_A_0", "g_ai_C_1"])
        a, c = out
        self.assertTrue(all(o["material"] == beamng.AI_MATERIAL and o["class"] == "DecalRoad" for o in out))
        self.assertTrue(all("renderPriority" not in o for o in out))
        self.assertEqual(a["drivability"], beamng.CLASS_DECAL["A"]["drivability"])
        self.assertEqual(c["drivability"], beamng.CLASS_DECAL["C"]["drivability"])
        self.assertEqual((a["lanesLeft"], a["lanesRight"]), (1, 1))
        self.assertNotIn("lanesLeft", c, "single-track trails leave lanes to the game")
        self.assertAlmostEqual(a["speedLimit"], CLASS_DEFAULTS["A"]["speed"] / 3.6, places=2)
        self.assertAlmostEqual(c["speedLimit"], CLASS_DEFAULTS["C"]["speed"] / 3.6, places=2)
        pa = road_params(self.net().roads[0], self.classes)
        self.assertTrue(all(n[3] == round(pa.width, 3) for n in a["nodes"]))
        self.ent.set_property("B Speed Limit", 0.0)
        out = beamng.ai_roads(junction_network("B"), SIZE, self.ent.class_params(), "g",
                              beamng.BeamNGExportOptions())
        self.assertNotIn("speedLimit", out[1])

    def test_junction_meets_at_a_shared_node(self):
        a, c = self.ai(self.net())
        end = c["nodes"][-1]
        self.assertAlmostEqual(end[0], 30 + SIZE / 2, places=3)
        self.assertAlmostEqual(end[1], 0 + SIZE / 2, places=3, msg="extended to the parent's centreline")
        self.assertAlmostEqual(end[2], a["nodes"][0][2], places=3, msg="at the parent's height")
        self.assertIn(end[:3], [n[:3] for n in a["nodes"]], "the parent has a node exactly there")
        gaps = np.diff([n[0] for n in a["nodes"]])
        self.assertTrue(np.all(gaps > 0) and gaps.min() >= beamng.DECAL_MIN_SPACING / 2 - 1e-6, gaps)

    def test_visible_surfaces_carry_no_navigation(self):
        net = self.net()
        flat = lambda xz: np.zeros(len(xz))  # noqa: E731
        objs = beamng.decal_roads(net, SIZE, self.classes, "g", beamng.BeamNGExportOptions(), None, flat)
        self.assertTrue(all(o["drivability"] == -1 for o in objs))
        old = beamng.decal_roads(net, SIZE, self.classes, "g", beamng.BeamNGExportOptions(ai_roads=False),
                                 None, flat)
        surf = next(o for o in old if o["name"] == "g_A_0")
        self.assertEqual(surf["drivability"], 1.0)
        self.assertEqual((surf["lanesLeft"], surf["lanesRight"]), (1, 1))

    def test_no_surface_decal_shows_the_terrain(self):
        """An empty Decal Material leaves the surface to the painted terrain (custom dirt tracks); without AI
        roads an invisible decal still carries the navigation."""
        net = self.net()
        flat = lambda xz: np.zeros(len(xz))  # noqa: E731
        self.ent.set_property("C Decal Material", "")
        classes = self.ent.class_params()
        objs = beamng.decal_roads(net, SIZE, classes, "g", beamng.BeamNGExportOptions(), None, flat)
        names = [o["name"] for o in objs]
        self.assertIn("g_A_0", names)
        self.assertNotIn("g_C_1", names)
        self.assertTrue(any(n.startswith("g_C_1_wear") for n in names), "the tyre track overlay stays")
        old = beamng.decal_roads(net, SIZE, classes, "g", beamng.BeamNGExportOptions(ai_roads=False), None, flat)
        surf = next(o for o in old if o["name"] == "g_C_1")
        self.assertEqual(surf["material"], beamng.AI_MATERIAL)
        self.assertEqual(surf["drivability"], beamng.CLASS_DECAL["C"]["drivability"])

    def test_bridged_road_stays_one_piece(self):
        net = self.net()
        net.roads[0].bridges = [(80, 120)]
        flat = lambda xz: np.zeros(len(xz))  # noqa: E731
        surfaces = [o for o in beamng.decal_roads(net, SIZE, self.classes, "g", beamng.BeamNGExportOptions(),
                                                  None, flat) if o["name"].startswith("g_A_0")
                    and o["material"] == CLASS_DEFAULTS["A"]["decal"]]
        self.assertGreater(len(surfaces), 1, "visible surface is split at the bridge")
        ai = [o for o in self.ai(net) if o["name"].startswith("g_ai_A")]
        self.assertEqual(len(ai), 1)
        self.assertTrue(ai[0]["overObjects"])


class TestDeadEnds(unittest.TestCase):
    def test_free_ends(self):
        classes = RoadNetworkEntity().class_params()
        net = junction_network()
        ends = beamng.free_ends(net, classes)
        self.assertEqual(ends[0], (True, True))      # the A road's ends meet nothing
        self.assertEqual(ends[1], (True, False))     # the C road starts in the open, ends on the A road

    def test_dead_end_fans_and_fades(self):
        ent = RoadNetworkEntity()
        classes = ent.class_params()
        objs = decals(junction_network(), classes, ent)
        c = next(o for o in objs if o["name"] == "g_C_1")
        width = classes["C"].width
        fan = beamng.fan_length(width)
        self.assertEqual(c["startEndFade"], [round(fan, 2), 0])          # fades at the dead end only
        w = [nd[3] for nd in c["nodes"]]
        self.assertAlmostEqual(w[0], width * (1 + beamng.FAN_WIDEN), places=2)  # splayed at the end
        self.assertAlmostEqual(w[-1], width, places=3)                     # normal at the junction
        self.assertTrue(all(a >= b - 1e-6 for a, b in zip(w, w[1:])))
        wear = next(o for o in objs if o["name"].startswith("g_C_1_wear"))
        self.assertGreater(wear["startEndFade"][0], 0)
        self.assertEqual(wear["startEndFade"][1], 0)
        # node spacing stays sane (BeamNG's spline folds over dense nodes)
        xy = np.array([nd[:2] for nd in c["nodes"]])
        self.assertGreaterEqual(np.linalg.norm(np.diff(xy, axis=0), axis=1).min(), 0.5 * max(4.0, width) - 1e-6)
        # roads that meet others at both ends get no fade
        a_mid = Road("A", straight(-200, 0, 200, 0), np.zeros(200))
        b = Road("B", straight(-100, -100, -100, 0, 100), np.zeros(100), join_road=0)
        b.points = np.vstack([straight(-100, 0, -100, -100, 100)[::-1]])
        net = RoadNetwork(roads=[a_mid, b, Road("B", straight(-100, -100, 100, -100, 200), np.zeros(200))])
        ends = beamng.free_ends(net, classes)
        self.assertEqual(ends[1], (False, False))


if __name__ == "__main__":
    unittest.main()
