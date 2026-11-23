"""A+ divided highways: layout, carving, carriageways, AI roads, barriers (and, below, transitions and
interchanges)."""
import os
import unittest


import numpy as np

from src.core.backend import to_device, to_cpu
from src.core.road_entity import RoadNetworkEntity
from src.core.roads import (Road, RoadNetwork, parse_classes, taper_widths, flare_extra, road_params,
                            ROAD_CLASSES, class_rank)
from src.core.carriageways import drawing_network, carriageway_layout
from src.core.roadside import place_roadside
from src.core.roadside_entity import RoadsideEntity
from src.exporters import beamng

SIZE = 3000.0
N = 384


def terrain():
    x = np.linspace(-SIZE / 2, SIZE / 2, N)
    X, Z = np.meshgrid(x, x)
    return (30 * np.sin(X / 400.0) * np.cos(Z / 500.0) + 0.02 * X).astype(np.float32)


def build(**props):
    ent = RoadNetworkEntity()
    ent.set_property("A+ Enabled", True)
    for k, v in props.items():
        ent.set_property(k, v)
    hm = terrain()
    dev = to_device(hm.copy())
    ent.on_process(dev, None, SIZE)
    out = np.asarray(to_cpu(dev))
    return ent, hm, out


def radius_min(points, win=20.0):
    p = np.asarray(points)
    seg = np.linalg.norm(np.diff(p, axis=0), axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    ang = np.unwrap(np.arctan2(np.diff(p[:, 1]), np.diff(p[:, 0])))
    mid = (s[:-1] + s[1:]) / 2.0
    g = np.arange(win, s[-1] - win, 1.0)
    a = lambda q: np.interp(q, mid, ang)  # noqa: E731
    k = np.abs(a(g + win / 2) - a(g - win / 2)) / win
    return 1.0 / max(float(k.max()), 1e-9)


class TestClasses(unittest.TestCase):
    def test_class_list_and_parsing(self):
        self.assertEqual(ROAD_CLASSES[0], "A+")
        self.assertEqual(parse_classes("A,B"), ("A", "B"))
        self.assertEqual(parse_classes("A+"), ("A+",))
        self.assertEqual(parse_classes("A+, A"), ("A+", "A"))
        self.assertEqual(parse_classes("ABC"), ("A", "B", "C"))
        self.assertLess(class_rank("A+"), class_rank("A"))

    def test_highways_off_by_default(self):
        ent = RoadNetworkEntity()
        self.assertFalse(ent.get_property("A+ Enabled"))
        p = ent.class_params()["A+"]
        self.assertTrue(p.divided)
        # Road Architect's Hwy_2W_2L: 2 x (2 x 3.5 lanes + 3 m hard + 0.75 inner) + 3.5 median
        self.assertAlmostEqual(p.width, 25.0)
        self.assertAlmostEqual(p.carriageway_width, 10.75)

    def test_tapers_and_flares(self):
        r = Road("A", np.column_stack([np.linspace(0, 100, 101), np.zeros(101)]))
        r.taper_start = (20.0, 30.0)
        w = taper_widths(r, 8.0)
        self.assertAlmostEqual(w[0], 20.0)
        self.assertAlmostEqual(w[50], 8.0)
        self.assertTrue(np.all(np.diff(w[:31]) <= 1e-9))
        r.taper_start, r.flare_end = None, 10.0
        w = taper_widths(r, 8.0)
        self.assertAlmostEqual(w[-1], 8.0 + 20.0)           # both corners: 2 x radius at the mouth
        self.assertAlmostEqual(w[-11], 8.0)
        self.assertAlmostEqual(float(flare_extra(5.0, 10.0)), 2 * (10 - np.sqrt(100 - 25)))


class TestHighwayLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ent, cls.hm, cls.carved = build()
        cls.classes = cls.ent.class_params()
        cls.highways = [r for r in cls.ent.network.roads if r.cls == "A+"]

    def test_through_highway_crosses_the_map(self):
        self.assertEqual(len(self.highways), 1)
        r = self.highways[0]
        half = SIZE / 2.0
        for end in (r.points[0], r.points[-1]):
            self.assertGreater(np.abs(end).max(), half - 30.0, "highways run edge to edge")
        self.assertGreater(r.length(), SIZE * 0.8)

    def test_grade_and_curvature(self):
        r = self.highways[0]
        p = self.classes["A+"]
        seg = np.linalg.norm(np.diff(r.points, axis=0), axis=1)
        grade = np.abs(np.diff(r.heights)) / np.maximum(seg, 1e-9)
        self.assertLessEqual(grade.max(), p.max_grade + 1e-6)
        self.assertGreater(radius_min(r.points), 0.5 * p.min_radius)

    def test_carved_flat_across_both_carriageways(self):
        r = self.highways[0]
        k = len(r.points) // 2
        t = r.points[k + 1] - r.points[k - 1]
        t /= np.linalg.norm(t)
        nrm = np.array([-t[1], t[0]])
        px = SIZE / (N - 1)
        for off in (-10.0, -5.0, 0.0, 5.0, 10.0):
            q = r.points[k] + nrm * off
            c, rr = np.rint((q + SIZE / 2) / px).astype(int)
            # crowned: within the camber of the centreline height (2% x 12.5 m) plus a pixel's grade
            self.assertAlmostEqual(float(self.carved[rr, c]), float(r.heights[k]), delta=0.25 + 0.05 * px)
        self.assertGreater(int((self.ent.road_masks["A+"] > 128).sum()), 0)


class TestCarriageways(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ent, _hm, cls.carved = build()
        cls.classes = cls.ent.class_params()

    def test_two_one_way_carriageways(self):
        net, classes = drawing_network(self.ent.network, self.classes)
        cw = [r for r in net.roads if r.kind == "carriageway"]
        self.assertEqual(len(cw), 2)
        p = self.classes["A+"]
        right, left = cw
        hw = [r for r in self.ent.network.roads if r.cls == "A+"][0]
        # right carriageway runs with the centreline, left one against it, both off by median/2 + cw/2
        off = p.median_width / 2 + p.carriageway_width / 2
        k = len(hw.points) // 2
        self.assertAlmostEqual(np.linalg.norm(right.points[k] - hw.points[k]), off, delta=0.05)
        self.assertGreater(np.dot(right.points[-1] - right.points[0], hw.points[-1] - hw.points[0]), 0)
        self.assertLess(np.dot(left.points[-1] - left.points[0], hw.points[-1] - hw.points[0]), 0)
        # the median is on the left of travel on both
        for c in cw:
            t = c.points[k + 1] - c.points[k]
            to_mid = hw.points[np.argmin(np.linalg.norm(hw.points - c.points[k], axis=1))] - c.points[k]
            self.assertGreater(t[0] * to_mid[1] - t[1] * to_mid[0], 0)

    def test_layout_narrows_median_first(self):
        p = self.classes["A+"]
        median, cw, inner, block = carriageway_layout(p, np.array([p.width, p.width - 2.0, 8.0]))
        self.assertAlmostEqual(median[0], p.median_width)
        self.assertAlmostEqual(median[1], p.median_width - 2.0)
        self.assertAlmostEqual(cw[1], p.carriageway_width)
        self.assertEqual(median[2], 0.0)
        self.assertAlmostEqual(cw[2], 4.0)

    def test_export_surfaces_lines_and_ai(self):
        opts = beamng.BeamNGExportOptions()
        decals = beamng.decal_roads(self.ent.network, SIZE, self.classes, "g", opts, self.ent.marking_materials())
        ai = beamng.ai_roads(self.ent.network, SIZE, self.classes, "g", opts)
        p = self.classes["A+"]
        surf = [d for d in decals if d["name"].startswith("g_A+_") and "_" not in d["name"][len("g_A+_"):]]
        self.assertEqual(len(surf), 2)
        for d in surf:
            self.assertAlmostEqual(d["nodes"][len(d["nodes"]) // 2][3], p.carriageway_width, places=2)
            self.assertEqual(d["drivability"], -1)
            self.assertEqual(d["renderPriority"], 9)
        lines = [d for d in decals if d["name"].startswith("g_A+_") and "_line" in d["name"]]
        # each carriageway: 2 edge lines + 1 lane divider (2 lanes)
        self.assertEqual(len({d["name"].split("_line")[1].split("_")[0] + d["name"].split("_line")[0]
                              for d in lines}), 6)
        hw_ai = [a for a in ai if "_A+_" in a["name"]]
        self.assertEqual(len(hw_ai), 2)
        for a in hw_ai:
            self.assertTrue(a["oneWay"])
            self.assertEqual((a["lanesLeft"], a["lanesRight"]), (0, 2))
            self.assertAlmostEqual(a["nodes"][1][3], p.lanes * p.lane_width, places=2)
        # The two AI roads run in opposite directions
        d0 = np.subtract(hw_ai[0]["nodes"][-1][:2], hw_ai[0]["nodes"][0][:2])
        d1 = np.subtract(hw_ai[1]["nodes"][-1][:2], hw_ai[1]["nodes"][0][:2])
        self.assertLess(float(np.dot(d0, d1)), 0)

    def test_barriers_continuous(self):
        rs = RoadsideEntity()
        res = place_roadside(self.carved, SIZE, [self.ent], rs.category_params())
        hw = [r for r in self.ent.network.roads if r.cls == "A+"][0]
        side = res.categories["Highway Barriers"]
        median = res.categories["Median Barrier"]
        seg = rs.get_property("Highway Barrier Segment Length")
        self.assertGreater(len(side), 2 * 0.9 * hw.length() / seg)
        self.assertGreater(len(median), 0.9 * hw.length() / seg)
        # the median barrier runs down the centreline, the side ones beyond the paved edge
        from scipy.spatial import cKDTree
        from src.core.roads import resample_polyline
        dense = cKDTree(resample_polyline(hw.points, 0.25))
        d_med = dense.query(median.xz[median.variant == 0])[0]
        self.assertLess(np.percentile(d_med, 95), 0.5)
        d_side = dense.query(side.xz[side.variant == 0])[0]
        p = self.classes["A+"]
        self.assertTrue(np.all(d_side > p.width / 2.0))


class TestTransitions(unittest.TestCase):
    def test_b_road_continues_a_road_dead_end(self):
        from src.core.road_generation import generate_layout, compute_profiles
        from src.core.roads import assign_widths, set_transition_tapers, apply_tapers
        hm = np.zeros((256, 256), np.float32)
        ent = RoadNetworkEntity()
        classes = ent.class_params()
        for c in ("A+", "C"):
            classes[c].enabled = False
        dests = [{"cls": "A", "pos": [-400.0, 0.0]}, {"cls": "A", "pos": [0.0, 0.0]},
                 {"cls": "B", "pos": [400.0, 20.0]}]
        net = generate_layout(hm, 1000.0, classes, manual_destinations=dests, procedural=False)
        b = [r for r in net.roads if r.cls == "B"]
        self.assertEqual(len(b), 1)
        self.assertEqual(b[0].join_kind, "continue")
        a = net.roads[b[0].join_road]
        self.assertEqual(a.cls, "A")
        assign_widths(net.roads, classes, 1)
        set_transition_tapers(net, classes)
        compute_profiles(net, hm, 1000.0, classes)
        apply_tapers(net, classes)
        # the A road narrows to the B road's width at the end the B road carries on from
        at_start = np.hypot(*(a.points[0] - b[0].points[-1])) < np.hypot(*(a.points[-1] - b[0].points[-1]))
        w_end = a.widths[0] if at_start else a.widths[-1]
        self.assertAlmostEqual(float(w_end), b[0].width, places=3)
        self.assertAlmostEqual(float(np.max(a.widths)), a.width, places=3)
        # no T-junction treatment: lines carry on, no mouth gap
        self.assertNotIn(net.roads.index(b[0]), beamng.marking_gaps(net, classes))
        # the AI roads share a node
        ai = beamng.ai_roads(net, 1000.0, classes, "g", beamng.BeamNGExportOptions())
        b_ai = [x for x in ai if x["name"].endswith(f"_B_{net.roads.index(b[0])}")][0]
        a_ai = [x for x in ai if x["name"].endswith(f"_A_{b[0].join_road}")][0]
        a_nodes = {tuple(np.round(n[:2], 2)) for n in a_ai["nodes"]}
        self.assertIn(tuple(np.round(b_ai["nodes"][-1][:2], 2)), a_nodes)

    def test_spur_continues_as_a_road(self):
        x = np.linspace(-2000.0, 2000.0, 384)
        X, Z = np.meshgrid(x, x)
        hm = (30 * np.sin(X / 400.0) * np.cos(Z / 500.0) + 0.02 * X).astype(np.float32)
        ent = RoadNetworkEntity()
        ent.set_property("A+ Enabled", True)
        ent.set_property("A+ Spurs", 1)
        ent.set_property("Seed", 6)
        dev = to_device(hm.copy())
        ent.on_process(dev, None, 4000.0)
        out = np.asarray(to_cpu(dev))
        net, classes = ent.network, ent.class_params()
        tails = [r for r in net.roads if r.cls == "A" and r.start_kind == "continue"]
        self.assertEqual(len(tails), 1)
        spur = net.roads[tails[0].start_join]
        self.assertEqual(spur.cls, "A+")
        self.assertIsNotNone(spur.taper_end)
        self.assertAlmostEqual(float(spur.widths[-1]), tails[0].width, places=3)
        self.assertAlmostEqual(float(spur.widths[0]), classes["A+"].width, places=3)
        # carried straight on: the tail leaves in the highway's direction
        t_hw = spur.points[-1] - spur.points[-6]
        t_a = tails[0].points[5] - tails[0].points[0]
        cos = float(t_hw @ t_a) / (np.linalg.norm(t_hw) * np.linalg.norm(t_a))
        self.assertGreater(cos, 0.95)
        # both carriageways' AI roads meet the A road's end node; the median barrier stops before the taper
        ai = beamng.ai_roads(net, 4000.0, classes, "g", beamng.BeamNGExportOptions())
        a_ai = [x for x in ai if x["name"].endswith(f"_A_{net.roads.index(tails[0])}")][0]
        start = np.array(a_ai["nodes"][0][:2])
        spur_ai = [x for x in ai if "_A+_" in x["name"]
                   and min(np.hypot(*(np.array(n[:2]) - start)) for n in x["nodes"]) < 0.05]
        self.assertEqual(len(spur_ai), 2)
        res = place_roadside(out, 4000.0, [ent], RoadsideEntity().category_params())
        med = res.categories["Median Barrier"]
        from scipy.spatial import cKDTree
        near_end = cKDTree(med.xz).query(spur.points[-1])[0]
        self.assertGreater(near_end, 0.5 * spur.taper_end[1])
        self.assertGreaterEqual(len(res.categories["Narrowing Signs"]), 1)


class TestInterchanges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ent, cls.hm, cls.carved = build()
        cls.net, cls.classes = cls.ent.network, cls.ent.class_params()
        cls.hw_i = next(i for i, r in enumerate(cls.net.roads) if r.cls == "A+")
        cls.hw = cls.net.roads[cls.hw_i]

    def test_diamond_built(self):
        jn = [j for j in self.net.junctions if j.kind == "interchange"]
        self.assertEqual(len(jn), 1)
        roads = [self.net.roads[k] for k in jn[0].roads]
        self.assertEqual(roads[0].cls, "A+")
        crossing = roads[1]
        ramps = roads[2:]
        self.assertEqual(crossing.source, "interchange")
        self.assertEqual(len(ramps), 4)
        self.assertEqual(sorted(r.meta["direction"] for r in ramps), ["off", "off", "on", "on"])
        for r in ramps:
            self.assertTrue(r.one_way)
            self.assertEqual(r.kind, "ramp")
            if r.meta["direction"] == "off":
                self.assertEqual((r.start_join, r.join_road), (self.hw_i, jn[0].roads[1]))
            else:
                self.assertEqual((r.start_join, r.join_road), (jn[0].roads[1], self.hw_i))
            seg = np.linalg.norm(np.diff(r.points, axis=0), axis=1)
            grade = np.abs(np.diff(r.heights)) / np.maximum(seg, 1e-9)
            self.assertLessEqual(grade.max(), self.ent.interchange_params().ramp_grade + 1e-6)
            # both ends sit on the roads they join: the highway's surface and the crossing road's
            # (the second end's merge used to drag the first off its pin, leaving a step of metres)
            from src.core.roads import nearest_on_polyline, value_at_param
            for end, j in ((0, r.start_join), (-1, r.join_road)):
                parent = self.net.roads[j]
                _q, param = nearest_on_polyline(parent.points, r.points[end])
                self.assertAlmostEqual(float(r.heights[end]), float(value_at_param(parent.heights, param)),
                                       delta=0.02)
            # the ramp's width tapers from nothing where it meets the carriageway
            w = r.widths
            self.assertLess(float(w[0] if r.meta["direction"] == "off" else w[-1]), 0.5)

    def test_crossing_bridges_the_highway(self):
        jn = next(j for j in self.net.junctions if j.kind == "interchange")
        crossing = self.net.roads[jn.roads[1]]
        self.assertTrue(crossing.bridges)
        from scipy.spatial import cKDTree
        d, k = cKDTree(self.hw.points).query(crossing.points)
        c = int(np.argmin(d))
        ip = self.ent.interchange_params()
        clearance = crossing.heights[c] - self.hw.heights[k[c]]
        self.assertGreaterEqual(clearance, ip.clearance + ip.deck_depth - 0.05)
        a, b = crossing.bridges[0]
        self.assertTrue(a <= c <= b)
        decks = beamng.bridge_meshroads(self.net, SIZE, self.classes, "g", self.ent.bridge_params(),
                                        self.ent.bridge_materials())
        self.assertTrue(any(f"_{jn.roads[1]}_bridge" in m["name"] for m in decks))
        # real materials: the engine's DefaultRoadMaterial* show "NO MATERIAL" in BeamNG 0.40
        from src.core.roads import BRIDGE_MATERIALS
        for m in decks:
            self.assertEqual((m["topMaterial"], m["sideMaterial"], m["bottomMaterial"]),
                             (BRIDGE_MATERIALS["top"], BRIDGE_MATERIALS["side"], BRIDGE_MATERIALS["bottom"]))
        self.assertEqual(beamng.bridge_material({"top": "DefaultRoadMaterialTop"}, "top"), BRIDGE_MATERIALS["top"])
        # and the translucent decal materials used before them (see-through decks in game)
        self.assertEqual(beamng.bridge_material({"top": "road1_concrete"}, "top"), BRIDGE_MATERIALS["top"])
        self.assertEqual(beamng.bridge_material({"side": "concrete_plain"}, "side"), BRIDGE_MATERIALS["side"])
        self.assertEqual(beamng.bridge_material({"side": "my_concrete"}, "side"), "my_concrete")
        # the deck's ends lie on flush, flat road: no step across the whole width where the deck
        # (flat across, top at the road height) meets the carved road, and the abutments stand
        # clear of the highway's surface
        from scipy import ndimage
        from src.core.roads import world_to_pixel
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(crossing.points, axis=0), axis=1))])
        t = np.gradient(crossing.points, axis=0)
        t /= np.linalg.norm(t, axis=1, keepdims=True)
        nrm = np.column_stack([-t[:, 1], t[:, 0]])
        w = road_params(crossing, self.classes).width
        for k, sgn in ((a, -1), (b, 1)):
            for out in np.arange(1.5, -(b - a) * (s[1] - s[0]) / 2.0, -1.0):
                # flush where the deck overlaps the road; under the deck, never above it
                x = s[k] + sgn * out
                q = np.array([np.interp(x, s, crossing.points[:, 0]), np.interp(x, s, crossing.points[:, 1])])
                h = float(np.interp(x, s, crossing.heights))
                pts = np.array([q + nrm[k] * lat for lat in np.linspace(-w / 2, w / 2, 7)])
                cr = world_to_pixel(pts, SIZE, N)
                ground = ndimage.map_coordinates(self.carved.astype(np.float64), [cr[:, 1], cr[:, 0]], order=1)
                if out > 0:
                    self.assertLess(np.abs(ground - h).max(), 0.05, (k, out))
                self.assertLess((ground - h).max(), 0.05, (k, out))

    def test_lower_classes_keep_off_the_highway(self):
        from src.core.road_junctions import _segment_crossings
        for i, r in enumerate(self.net.roads):
            if r.cls == "A+" or r.kind == "ramp" or r.source == "interchange":
                continue
            self.assertNotEqual(r.join_road, self.hw_i, "only ramps meet the highway")
            self.assertNotEqual(r.start_join, self.hw_i)
            self.assertFalse(_segment_crossings(r.points, self.hw.points), f"road {i} crosses the highway")

    def test_ai_ramps_share_carriageway_nodes(self):
        ai = beamng.ai_roads(self.net, SIZE, self.classes, "g", beamng.BeamNGExportOptions())
        jn = next(j for j in self.net.junctions if j.kind == "interchange")
        lanes = [a for a in ai if "_A+_" in a["name"]]
        cross = [a for a in ai if a["name"].endswith(f"_A_{jn.roads[1]}")][0]
        nodes = lambda a: {tuple(np.round(n[:2], 2)) for n in a["nodes"]}  # noqa: E731
        lane_nodes = set().union(*[nodes(a) for a in lanes])
        for k in jn.roads[2:]:
            ramp = [a for a in ai if a["name"].endswith(f"_A_{k}")][0]
            self.assertTrue(ramp["oneWay"])
            first, last = tuple(np.round(ramp["nodes"][0][:2], 2)), tuple(np.round(ramp["nodes"][-1][:2], 2))
            if self.net.roads[k].meta["direction"] == "off":
                self.assertIn(first, lane_nodes)
                self.assertIn(last, nodes(cross))
            else:
                self.assertIn(first, nodes(cross))
                self.assertIn(last, lane_nodes)

    def test_barriers_open_at_ramps_and_gores_drawn(self):
        res = place_roadside(self.carved, SIZE, [self.ent], RoadsideEntity().category_params())
        side = res.categories["Highway Barriers"]
        from src.core.roadside import _RoadGeom
        geom = _RoadGeom(self.hw, road_params(self.hw, self.classes))
        # no highway barrier inside a gap, on its side (ramps' own barriers lie farther out)
        from src.core.roads import nearest_on_polyline
        for s0, s1, sd in self.hw.barrier_gaps:
            mid = 0.5 * (s0 + s1)
            q, _t, n, _h, _b = geom.at([mid])
            spot = q[0] + n[0] * sd * (geom.edge_at([mid])[0] + 0.5 - geom.shoulder)
            self.assertGreater(np.min(np.linalg.norm(side.xz - spot, axis=1)), 1.0)
        decals = beamng.decal_roads(self.net, SIZE, self.classes, "g", beamng.BeamNGExportOptions(),
                                    self.ent.marking_materials())
        gores = [d for d in decals if "_gore" in d["name"]]
        self.assertTrue(all(d["material"] == "m_line_white" for d in gores))
        # every ramp's gore gets chevrons: V pairs of bars, inside the wedge between its lane and the
        # carriageway (never on the ramp's lane)
        from src.core.roads import resample_polyline
        ramps = [r for r in self.net.roads if r.kind == "ramp"]
        self.assertEqual(len(ramps), 4)
        count = [0] * len(ramps)
        for d in gores:
            xy = np.array([n[:2] for n in d["nodes"]]) - SIZE / 2.0
            dists = [np.min(np.linalg.norm(resample_polyline(r.points, 0.25)[None, :, :] - xy[:, None, :], axis=2),
                            axis=1) for r in ramps]
            k = int(np.argmin([dd.max() for dd in dists]))
            r, dist = ramps[k], dists[k]
            count[k] += 1
            self.assertTrue(np.all(dist > r.width / 2.0 - 0.3), d["name"])
            self.assertTrue(np.all(dist < r.width / 2.0 + r.meta["gore_gap"] + 0.3), d["name"])
        self.assertTrue(all(c >= 6 and c % 2 == 0 for c in count), count)

    def test_lamps_clear_of_ramps(self):
        # ramps leave the crossing road beside each other: lamps for one stood on the other
        from tests.test_junctions import assert_lamps_clear
        assert_lamps_clear(self, self.carved, self.ent, SIZE)

    def test_ramp_mouths_verges_and_median(self):
        decals = beamng.decal_roads(self.net, SIZE, self.classes, "g", beamng.BeamNGExportOptions(),
                                    self.ent.marking_materials())
        ramps = {i: r for i, r in enumerate(self.net.roads) if r.kind == "ramp"}
        on = {i for i, r in ramps.items() if r.join_road == self.hw_i}
        # Give-way lines only where off-ramps meet the crossing road, none at the highway merges
        gw = {int(d["name"].split("_")[2]) for d in decals if d["name"].endswith("_giveway")}
        self.assertEqual(gw & set(ramps), set(ramps) - on)

        def xy(d):
            return np.array([n[:2] for n in d["nodes"]], np.float64) - SIZE / 2.0
        from src.core.roads import resample_polyline
        # No verge (edge blend) decal over a ramp's lane or gore beside the carriageway
        edges = [xy(d) for d in decals if "_edge" in d["name"]]
        for r in ramps.values():
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(r.points, axis=0), axis=1))])
            lo = min(r.meta["alongside"][0], r.meta["gore"][0])
            hi = max(r.meta["alongside"][1], r.meta["gore"][1])
            keep = (s >= lo) & (s <= hi) & (r.widths > 0.8 * r.width)
            lane = r.points[keep]
            for e in edges:
                d = np.min(np.linalg.norm(lane[:, None, :] - e[None, :, :], axis=2))
                self.assertGreater(d, r.width / 2.0 - 0.2)
        # On-ramps' lines stop at the crossing road's edge (they ran across it)
        cross = self.net.roads[ramps[min(on)].start_join]
        dense = resample_polyline(cross.points, 0.5)
        for i in on:
            for d in decals:
                if d["name"].startswith(f"g_A_{i}_line"):
                    dist = np.min(np.linalg.norm(xy(d)[:, None, :] - dense[None, :, :], axis=2))
                    self.assertGreater(dist, cross.width / 2.0 - 0.3, d["name"])
        # The median is paved with its own decal (the terrain showed through in game)
        med = [d for d in decals if "_median" in d["name"]]
        self.assertTrue(med)
        p = self.classes["A+"]
        self.assertTrue(all(d["material"] == p.median_material for d in med))
        widest = max(n[3] for d in med for n in d["nodes"])
        self.assertAlmostEqual(widest, p.median_width + beamng.MEDIAN_OVERLAP, places=2)


if __name__ == "__main__":
    unittest.main()
