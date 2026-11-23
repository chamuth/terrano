"""Junctions of the A/B network: flared T-junction mouths and give-way lines, crossroads, roundabouts,
junction signs."""
import os
import unittest


import numpy as np

from src.core.backend import to_device, to_cpu
from src.core.road_entity import RoadNetworkEntity
from src.core.roads import set_junction_flares, road_params
from src.core.roadside import place_roadside
from src.core.roadside_entity import RoadsideEntity
from src.exporters import beamng

SIZE = 1200.0
N = 256


def build(**props):
    """A flat map: an A road west-east through the middle, B roads arriving from north and south near
    its middle (opposite each other, a few metres apart)."""
    ent = RoadNetworkEntity()
    ent.set_property("Mode", "Manual Only")
    for k, v in props.items():
        ent.set_property(k, v)
    ent.set_manual_data({"roads": [], "destinations": [
        {"cls": "A", "pos": [-500.0, 0.0]}, {"cls": "A", "pos": [500.0, 0.0]},
        {"cls": "B", "pos": [0.0, 420.0]}, {"cls": "B", "pos": [12.0, -420.0]}]})
    # manual destinations route like procedural ones in this mode
    hm = np.zeros((N, N), np.float32)
    dev = to_device(hm.copy())
    ent.on_process(dev, None, SIZE)
    out = np.asarray(to_cpu(dev))
    return ent, out


class TestTJunctions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ent, cls.carved = build(**{"Crossroads Snap": 0.0})
        cls.net, cls.classes = cls.ent.network, cls.ent.class_params()

    def test_mouths_flare(self):
        kids = [r for r in self.net.roads if r.join_road is not None and r.join_kind == "T"]
        self.assertGreaterEqual(len(kids), 2)
        for r in kids:
            radius, inset = r.flare_end
            self.assertAlmostEqual(radius, self.classes[r.cls].corner_radius)
            # the corners start at the parent's edge
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(r.points, axis=0), axis=1))])
            back = s[-1] - s
            k = int(np.argmax(r.widths))
            self.assertAlmostEqual(float(r.widths[k]), r.width + 2 * radius, delta=1.0)
            self.assertAlmostEqual(float(back[k]), inset, delta=1.5)
            # and close again inside the parent: the end on its centreline is the road's own width, so
            # the mouth (and the round cap carving ends it with) stays off the parent's far side
            self.assertAlmostEqual(r.widths[-1], r.width, places=3)
            pp = self.net.roads[r.join_road]
            self.assertLessEqual(r.widths[-1] / 2.0, pp.width / 2.0 + 0.01)
            self.assertAlmostEqual(float(np.interp(inset + radius + 1.0, back[::-1], r.widths[::-1])), r.width,
                                   places=3)
            # the carved surface covers the corners
            m = self.ent.road_masks[r.cls]
            px = SIZE / (N - 1)
            q = r.points[np.searchsorted(-back, -(inset + 1.0))]
            t = r.points[-1] - r.points[-6]
            n = np.array([-t[1], t[0]]) / np.linalg.norm(t)
            corner = q + n * (r.width / 2.0 + 0.4 * radius)     # inside the fillet 1 m from the edge
            c, rr = np.rint((corner + SIZE / 2) / px).astype(int)
            self.assertGreater(int(m[rr, c]), 100)

    def test_give_way_lines_and_gaps(self):
        decals = beamng.decal_roads(self.net, SIZE, self.classes, "g", beamng.BeamNGExportOptions(),
                                    self.ent.marking_materials())
        lines = [d for d in decals if d["name"].endswith("_giveway")]
        kids = [i for i, r in enumerate(self.net.roads) if r.join_road is not None and r.join_kind == "T"]
        self.assertEqual(len(lines), len(kids))
        for d in lines:
            self.assertEqual(d["material"], "m_line_white")
            k = int(d["name"].split("_")[2])
            r = self.net.roads[k]
            # across the approach lane: half the road, on the right of travel into the junction
            a, b = np.array(d["nodes"][0][:2]) - SIZE / 2, np.array(d["nodes"][-1][:2]) - SIZE / 2
            self.assertAlmostEqual(np.linalg.norm(b - a), r.width / 2.0 - 0.45, delta=0.6)
            t = r.points[-1] - r.points[-8]
            mid = 0.5 * (a + b) - r.points[-1]
            self.assertLess(t[0] * mid[1] - t[1] * mid[0], 0)        # right of travel
        gaps = beamng.marking_gaps(self.net, self.classes)
        parent = self.net.roads[kids[0]].join_road
        k0 = self.net.roads[kids[0]]
        widest = max(g[1] - g[0] for g in gaps[parent])
        self.assertGreater(widest, k0.width + 2 * k0.flare_end[0])

    def test_junction_signs(self):
        res = place_roadside(self.carved, SIZE, [self.ent], RoadsideEntity().category_params())
        signs = res.categories["Junction Signs"]
        kids = [r for r in self.net.roads if r.join_road is not None and r.join_kind == "T"]
        # two warnings on the A road per side road, one per direction (slots 0/1)
        self.assertEqual(int(np.sum(signs.variant <= 1)), 2 * len(kids))

    def test_junction_lamps_off_the_mouths(self):
        assert_lamps_clear(self, self.carved, self.ent, SIZE)


def assert_lamps_clear(test, carved, ent, size):
    """Lamps beside a junction stood in flared mouths and on ramps starting beside it, on the asphalt:
    they keep clear of every road's surface and shoulder by its own per-sample widths."""
    net, classes = ent.network, ent.class_params()
    res = place_roadside(carved, size, [ent], RoadsideEntity().category_params())
    lamps = res.categories["Junction Lamps"]
    test.assertGreater(len(lamps.xz), 0)
    for q in lamps.xz:
        for r in net.roads:
            p = road_params(r, classes)
            w = r.widths if r.widths is not None else np.full(len(r.points), p.width)
            d = np.linalg.norm(r.points - q, axis=1)
            k = int(np.argmin(d))
            test.assertGreater(float(d[k] - w[k] / 2.0 - p.shoulder), 0.3, (q, r.cls, r.kind))


class TestCrossroads(unittest.TestCase):
    def test_opposite_side_roads_meet_at_one_point(self):
        ent, _out = build()
        net = ent.network
        xs = [j for j in net.junctions if j.kind == "X"]
        self.assertEqual(len(xs), 1)
        j, a, b = xs[0].roads
        self.assertEqual(net.roads[a].join_road, j)
        self.assertEqual(net.roads[b].join_road, j)
        self.assertLess(np.linalg.norm(net.roads[a].points[-1] - net.roads[b].points[-1]), 0.5)
        # the AI roads share one node on the A road
        ai = beamng.ai_roads(net, SIZE, ent.class_params(), "g", beamng.BeamNGExportOptions())
        end_a = [x for x in ai if x["name"].endswith(f"_B_{a}")][0]["nodes"][-1][:2]
        end_b = [x for x in ai if x["name"].endswith(f"_B_{b}")][0]["nodes"][-1][:2]
        self.assertLess(np.hypot(end_a[0] - end_b[0], end_a[1] - end_b[1]), 0.05)


class TestRoundabouts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ent, cls.carved = build(**{"Roundabouts %": 100.0})
        cls.net, cls.classes = cls.ent.network, cls.ent.class_params()
        cls.rb = [j for j in cls.net.junctions if j.kind == "roundabout"]

    def test_ring_and_arms(self):
        self.assertEqual(len(self.rb), 1)
        self.assertFalse([j for j in self.net.junctions if j.kind == "X"], "the crossroads became the roundabout")
        ring = self.net.roads[self.rb[0].roads[0]]
        self.assertEqual(ring.kind, "ring")
        self.assertTrue(ring.one_way)
        self.assertLess(np.linalg.norm(ring.points[0] - ring.points[-1]), 1e-6)
        c = np.asarray(ring.meta["centre"])
        R = ring.meta["radius"]
        self.assertTrue(np.allclose(np.hypot(*(ring.points - c).T), R, atol=0.6))
        # counter-clockwise (right-hand traffic)
        p = ring.points - c
        self.assertGreater(float(np.sum(p[:-1, 0] * p[1:, 1] - p[:-1, 1] * p[1:, 0])), 0)
        self.assertAlmostEqual(float(np.ptp(ring.heights)), 0.0)
        # four arms: the A road's two halves and the two B roads, all meeting the ring at its radius
        ri = self.rb[0].roads[0]
        arms = [r for r in self.net.roads if r.join_road == ri or r.start_join == ri]
        self.assertEqual(len(arms), 4)
        for r in arms:
            end = r.points[-1] if r.join_road == ri else r.points[0]
            self.assertAlmostEqual(float(np.hypot(*(end - c))), R, delta=1.0)
            h_end = r.heights[-1] if r.join_road == ri else r.heights[0]
            self.assertAlmostEqual(float(h_end), float(ring.heights[0]), delta=0.05)

    def test_island_carved_and_not_paved(self):
        ring = self.net.roads[self.rb[0].roads[0]]
        c = np.asarray(ring.meta["centre"])
        px = SIZE / (N - 1)
        col, row = np.rint((c + SIZE / 2) / px).astype(int)
        self.assertAlmostEqual(float(self.carved[row, col]), float(ring.heights[0]) + 0.15, delta=0.01)
        self.assertEqual(int(self.ent.road_masks[ring.cls][row, col]), 0)

    def test_export(self):
        opts = beamng.BeamNGExportOptions()
        decals = beamng.decal_roads(self.net, SIZE, self.classes, "g", opts, self.ent.marking_materials())
        ri = self.rb[0].roads[0]
        ring = self.net.roads[ri]
        surf = [d for d in decals if d["name"] in (f"g_{ring.cls}_{ri}_0", f"g_{ring.cls}_{ri}_1")]
        self.assertEqual(len(surf), 2, "the ring is drawn in two halves")
        self.assertFalse([d for d in decals if d["name"].startswith(f"g_{ring.cls}_{ri}") and "startEndFade" in d
                          and "_edge" not in d["name"]], "a ring has no dead ends")
        ai = beamng.ai_roads(self.net, SIZE, self.classes, "g", opts)
        ring_ai = [a for a in ai if a["name"].endswith(f"_{ring.cls}_{ri}")][0]
        self.assertTrue(ring_ai["oneWay"])
        self.assertEqual(ring_ai["nodes"][0][:3], ring_ai["nodes"][-1][:3])
        # every arm entering the ring has a give-way line (the A road's far half: at its start)
        lines = [d["name"] for d in decals if "_giveway" in d["name"]]
        self.assertEqual(len(lines), 4)
        res = place_roadside(self.carved, SIZE, [self.ent], RoadsideEntity().category_params())
        signs = res.categories["Junction Signs"]
        self.assertGreaterEqual(int(np.sum(signs.variant == 3)), 2)


if __name__ == "__main__":
    unittest.main()
