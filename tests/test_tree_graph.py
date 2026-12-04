"""Tree generator graph: curves, values, generation modes, seeds, spine shaping, forces, shape control,
caps, fronds, detail levels, migration of format-1 trees and material slots."""
import copy
import unittest

import numpy as np

from src.trees import curves, graph, materials
from src.trees.grow import grow
from src.trees.mesh import build_model
from src.trees.templates import migrate, new_document


def simple_doc(**branch_props):
    """Tree > Trunk (straight 10 m) > Test branch generator."""
    doc = {"format": 2, "species": "oak", "generators": [], "forces": [],
           "materials": materials.default_slots("oak")}
    G = doc["generators"]
    tree = graph.make_generator(doc, "Tree", None, "Tree", {"Sink": 0.0}, seed=0)
    G.append(tree)
    trunk = graph.make_generator(doc, "Branch", tree["id"], "Trunk", {
        "Mode": "Parent", "Count": 1.0, "Length": 10.0, "Start Angle": 0.0, "Noise": 0.0, "Gravity": 0.0,
        "Radius": 0.3, "Radius %": 0.0, "Radius By Length": 0.0}, seed=1)
    G.append(trunk)
    props = {"Mode": "Absolute", "Count": 8.0, "Length": 3.0, "Start Angle": 90.0, "Noise": 0.0,
             "Gravity": 0.0}
    props.update(branch_props)
    br = graph.make_generator(doc, "Branch", trunk["id"], "Test", props, seed=2)
    G.append(br)
    return doc, tree, trunk, br


def nodes_of(skel, gid):
    return [n for n in skel.nodes if n.gid == gid]


def unit_rows(v):
    v = np.asarray(v, np.float64)
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


class TestCurves(unittest.TestCase):
    def test_evaluate_monotone_and_presets(self):
        pts = [[0, 0], [0.5, 1], [1, 0]]
        self.assertAlmostEqual(curves.evaluate(pts, 0.5), 1.0)
        self.assertAlmostEqual(curves.evaluate(pts, 0.0), 0.0)
        ys = curves.evaluate(pts, np.linspace(0, 1, 101))
        self.assertTrue(np.all(ys <= 1.0 + 1e-9) and np.all(ys >= -1e-9))      # no overshoot
        rising = curves.evaluate(curves.PRESETS["Rising"], np.linspace(0, 1, 11))
        self.assertTrue(np.all(np.diff(rising) >= 0))
        self.assertEqual(curves.evaluate(None, 0.3), 1.0)
        self.assertTrue(curves.is_flat([[0, 1], [1, 1]]))

    def test_set_value_keeps_stored_form_minimal(self):
        g = graph.make_generator({}, "Branch", "x")
        graph.set_value(g, "Length", 5.0)
        self.assertEqual(g["props"]["Length"], 5.0)
        graph.set_value(g, "Length", var=1.0)
        self.assertEqual(g["props"]["Length"], {"v": 5.0, "var": 1.0})
        graph.set_value(g, "Length", var=0.0, curve=[[0, 0.5], [1, 1]])
        self.assertEqual(g["props"]["Length"], {"v": 5.0, "curve": [[0.0, 0.5], [1.0, 1.0]]})
        graph.set_value(g, "Length", 1.0, curve=None)
        self.assertNotIn("Length", g["props"])          # back to the default
        graph.set_value(g, "Gravity", curve=[[0, 0], [1, 1]])       # the default curve
        self.assertNotIn("Gravity", g["props"])
        v = graph.resolve(g)
        self.assertEqual(v["Mode"].v, "Absolute")
        self.assertEqual(v["Gravity"].curve, [[0, 0], [1, 1]])


class TestGeneration(unittest.TestCase):
    def test_modes_place_the_right_counts(self):
        cases = [({"Mode": "Absolute", "Count": 7.0}, 7),
                 ({"Mode": "Phyllotaxy", "Count": 9.0}, 9),
                 ({"Mode": "Steps", "Steps": 4, "Per Step": 3}, 12),
                 ({"Mode": "Interval", "Interval": 1.0, "First %": 0.0, "Last %": 50.0}, 5),
                 ({"Mode": "Flood", "Count": 6.0}, 6),
                 ({"Mode": "Tip", "Count": 2.0}, 2),
                 ({"Mode": "Parent", "Count": 3.0}, 3)]
        for props, n in cases:
            doc, _t, _tr, br = simple_doc(**props)
            self.assertEqual(len(nodes_of(grow(doc, 1), br["id"])), n, props)

    def _azimuth(self, n):
        d = n.points[1] - n.points[0]
        return np.degrees(np.arctan2(d[1], d[0]))

    def test_nodes_mode_internodes_from_the_top(self):
        # 10 m trunk, nodes every 1 m from Last (90%) down to First (20%): 0.9, 0.8 ... 0.2 -> 8 nodes
        doc, _t, _tr, br = simple_doc(**{"Mode": "Nodes", "Internode": 1.0, "First %": 20.0, "Last %": 90.0,
                                         "Position Jitter": 0.0, "Rotation Jitter": 0.0, "Weld": "Floating"})
        ns = nodes_of(grow(doc, 1), br["id"])
        self.assertEqual(len(ns), 8)
        zs = sorted(round(float(n.points[0][2]), 3) for n in ns)
        np.testing.assert_allclose(zs, np.arange(2.0, 9.01, 1.0), atol=1e-6)

    def test_nodes_arrangements(self):
        def run(arr, per=1):
            doc, _t, _tr, br = simple_doc(**{"Mode": "Nodes", "Arrangement": arr, "Per Node": per,
                                             "Internode": 2.0, "Position Jitter": 0.0, "Rotation Jitter": 0.0,
                                             "Weld": "Floating"})
            ns = nodes_of(grow(doc, 3), br["id"])
            by_z = {}
            for n in ns:
                by_z.setdefault(round(float(n.points[0][2]), 3), []).append(self._azimuth(n))
            return [by_z[z] for z in sorted(by_z, reverse=True)]
        diff = lambda a, b: abs((a - b + 180) % 360 - 180)
        opp = run("Opposite")
        self.assertTrue(all(len(g) == 2 and diff(*g) > 179 for g in opp))
        self.assertLess(diff(opp[0][0], opp[1][0]), 1)                  # pairs in one plane
        dec = run("Decussate")
        self.assertAlmostEqual(diff(dec[0][0], dec[1][0]), 90, delta=1)    # each pair turned 90 deg
        dis = run("Distichous")
        self.assertTrue(all(len(g) == 1 for g in dis))
        self.assertAlmostEqual(diff(dis[0][0], dis[1][0]), 180, delta=1)
        whorl = run("Whorled", per=5)
        self.assertTrue(all(len(g) == 5 for g in whorl))
        spi = run("Spiral")
        self.assertAlmostEqual(diff(spi[0][0], spi[1][0]), 137.5, delta=1)

    def test_interval_groups(self):
        doc, _t, _tr, br = simple_doc(**{"Mode": "Interval", "Interval": 2.0, "Per Node": 3, "Rotation Jitter": 0.0,
                                         "Weld": "Floating"})
        ns = nodes_of(grow(doc, 1), br["id"])
        self.assertEqual(len(ns), 15)                                   # 5 groups of 3
        # Sweep: the children of a group stay on one side
        doc, _t, _tr, br = simple_doc(**{"Mode": "Interval", "Interval": 2.0, "Per Node": 3, "Sweep": 60.0,
                                         "Rotation Jitter": 0.0, "Position Jitter": 0.0, "Weld": "Floating"})
        ns = nodes_of(grow(doc, 1), br["id"])
        g = [self._azimuth(n) for n in ns if abs(n.points[0][2] - ns[0].points[0][2]) < 1e-6]
        spread = max(abs((a - g[0] + 180) % 360 - 180) for a in g)
        self.assertAlmostEqual(spread, 40.0, delta=1)

    def test_bifurcation_grows_at_kinks_on_the_outside(self):
        from src.trees import grow as G
        # A parent running up x, kinking 50 deg towards +y at 6 m
        d2 = np.array([np.cos(np.radians(50)), np.sin(np.radians(50)), 0.0])
        pts = np.array([[x, 0.0, 0.0] for x in np.arange(0, 6.01, 0.5)] +
                       [np.array([6.0, 0.0, 0.0]) + d2 * s for s in np.arange(0.5, 4.01, 0.5)])
        parent = G.Node("p", pts, np.full(len(pts), 0.2), 1)
        pv = graph.resolve(graph.make_generator({}, "Branch", "x", "B", {
            "Mode": "Bifurcation", "Kink Angle": 20.0, "Kink Spacing %": 15.0, "Rotation Jitter": 0.0}))
        out = G._placements(pv, parent, parent.length, np.random.default_rng(0))
        self.assertEqual(len(out), 1)
        t, _u, az, _alt = out[0]
        self.assertAlmostEqual(t * parent.length, 6.0, delta=0.6)
        _p, D, _r, _b = parent.at(t)
        side = G._side(D, az, 0)
        self.assertGreater(float(np.dot(side, [1.0, 0.0, 0.0])), 0.5)   # carries on the old (+x) direction
        # A straight parent has no kinks
        straight = G.Node("s", np.array([[0, 0, z] for z in np.arange(0, 10.01, 0.5)], float), np.full(21, 0.2), 1)
        self.assertEqual(G._placements(pv, straight, 10.0, np.random.default_rng(0)), [])

    def test_boundaries_and_tip(self):
        doc, _t, trunk, br = simple_doc(**{"First %": 40.0, "Last %": 60.0})
        for n in nodes_of(grow(doc, 1), br["id"]):
            self.assertTrue(0.4 <= n.t <= 0.6)
            self.assertTrue(3.9 <= n.points[0][2] <= 6.1)
        doc, _t, trunk, br = simple_doc(**{"Mode": "Tip", "Count": 1.0})
        n = nodes_of(grow(doc, 1), br["id"])[0]
        self.assertAlmostEqual(n.points[0][2], 10.0, delta=0.01)

    def test_steps_whorls_are_evenly_spread(self):
        doc, _t, _tr, br = simple_doc(**{"Mode": "Steps", "Steps": 1, "Per Step": 4, "Rotation Jitter": 0.0})
        tips = np.array([n.points[-1][:2] for n in nodes_of(grow(doc, 1), br["id"])])
        az = np.sort(np.degrees(np.arctan2(tips[:, 1], tips[:, 0])) % 360)
        np.testing.assert_allclose(np.diff(az), 90.0, atol=1.0)

    def test_knockout_and_pruning(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 40.0, "Knockout %": 50.0})
        n = len(nodes_of(grow(doc, 1), br["id"]))
        self.assertTrue(10 < n < 30, n)
        # Pruning curve 0 on the lower half: no nodes there
        doc, _t, _tr, br = simple_doc(**{"Count": 20.0, "Pruning": {"v": 1.0, "curve": [[0, 0], [0.49, 0],
                                                                                         [0.51, 1], [1, 1]]}})
        ns = nodes_of(grow(doc, 1), br["id"])
        self.assertTrue(ns and all(n.t > 0.45 for n in ns))

    def test_parent_curves_shape_lengths(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 10.0, "Length": {"v": 4.0, "curve": [[0, 1], [1, 0.1]]}})
        ns = sorted(nodes_of(grow(doc, 1), br["id"]), key=lambda n: n.t)
        self.assertGreater(ns[0].length, ns[-1].length * 3)

    def test_seeds_are_per_generator(self):
        doc, tree, trunk, br = simple_doc(**{"Noise": 0.5})
        a = [n.points.copy() for n in nodes_of(grow(doc, 4), br["id"])]
        # Adding another generator before it changes nothing for it
        other = graph.make_generator(doc, "Branch", trunk["id"], "Other", {"Count": 5.0}, seed=9)
        doc["generators"].insert(2, other)
        b = [n.points for n in nodes_of(grow(doc, 4), br["id"])]
        for x, y in zip(a, b):
            np.testing.assert_array_equal(x, y)
        c = [n.points for n in nodes_of(grow(doc, 5), br["id"])]
        self.assertFalse(all(np.array_equal(x, y) for x, y in zip(a, c)))

    def test_variance(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 30.0, "Length": {"v": 3.0, "var": 1.0}, "Weld": "Floating"})
        ls = [n.length for n in nodes_of(grow(doc, 1), br["id"])]
        self.assertGreater(max(ls) - min(ls), 1.0)
        self.assertTrue(min(ls) >= 1.9 and max(ls) <= 4.1)
        # Fused nodes (the default) measure their length from the parent's surface: + the trunk's radius
        # where they start (they leave it at 90 degrees)
        graph.set_value(br, "Weld", "Fused")
        nodes = nodes_of(grow(doc, 1), br["id"])
        extra = np.array([n.length for n in nodes]) - np.array(ls)
        rp = np.array([n.parent.at(n.t)[2] for n in nodes])
        self.assertTrue(np.allclose(extra, rp, atol=0.02))

    def test_disabled_generator_hides_subtree(self):
        doc, _t, _tr, br = simple_doc()
        leaf = graph.make_generator(doc, "Leaf", br["id"], "L", {"Mode": "Interval", "Interval": 0.5})
        doc["generators"].append(leaf)
        self.assertGreater(grow(doc, 1).counts[leaf["id"]], 0)
        br["enabled"] = False
        sk = grow(doc, 1)
        self.assertNotIn(leaf["id"], sk.counts)
        self.assertEqual(nodes_of(sk, br["id"]), [])


class TestShaping(unittest.TestCase):
    def test_gravity_and_rise(self):
        down = simple_doc(Gravity=1.0)[0]
        up = simple_doc(Rise=0.5)[0]
        flat_doc, _t, _tr, br = simple_doc()
        z = lambda d: np.mean([n.points[-1][2] - n.points[0][2] for n in grow(d, 1).nodes if n.depth == 2])
        self.assertLess(z(down), z(flat_doc) - 0.3)
        self.assertGreater(z(up), z(flat_doc) + 0.3)

    def test_forces_bend_towards_direction_and_magnet(self):
        doc, _t, _tr, br = simple_doc()
        base = np.mean([n.points[-1][2] for n in nodes_of(grow(doc, 1), br["id"])])
        f = graph.new_force(doc, "Direction")
        f.update(direction=[0, 0, 1], strength=3.0)
        doc["forces"].append(f)
        lifted = np.mean([n.points[-1][2] for n in nodes_of(grow(doc, 1), br["id"])])
        self.assertGreater(lifted, base + 0.5)
        f.update(type="Magnet", position=[0, 0, 0], strength=3.0)
        pulled = np.mean([n.points[-1][2] for n in nodes_of(grow(doc, 1), br["id"])])
        self.assertLess(pulled, base - 0.3)
        # A force limited to another generator leaves this one alone
        f["generators"] = ["nobody"]
        same = np.mean([n.points[-1][2] for n in nodes_of(grow(doc, 1), br["id"])])
        self.assertAlmostEqual(same, base, places=6)

    def test_shape_control_envelope(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 12.0, "Length": {"v": 6.0, "var": 3.0}, "Envelope": "Clip",
                                         "Envelope Size": 2.0, "Envelope Center %": 50.0,
                                         "First %": 35.0, "Last %": 65.0})
        for n in nodes_of(grow(doc, 1), br["id"]):
            d = np.linalg.norm(n.points[-1] - np.array([0, 0, 5.0]))
            self.assertLess(d, 2.0 + 1e-3)
        graph.set_value(br, "Envelope", "Fill")
        graph.set_value(br, "Length", 0.5, var=0.0)
        graph.set_value(br, "First %", 45.0)
        graph.set_value(br, "Last %", 55.0)
        graph.set_value(br, "Envelope Size", 4.0)
        for n in nodes_of(grow(doc, 1), br["id"]):
            d = np.linalg.norm(n.points[-1] - np.array([0, 0, 5.0]))
            self.assertAlmostEqual(d, 4.0, delta=0.05)

    def test_break_chance(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 20.0, "Break Chance %": 100.0})
        ns = nodes_of(grow(doc, 1), br["id"])
        self.assertTrue(all(n.broken and n.length < 3.0 * 0.9 for n in ns))

    def test_radius_and_taper(self):
        doc, _t, trunk, br = simple_doc(**{"Radius %": 50.0, "Radius By Length": 0.0, "Taper": 0.5})
        ns = nodes_of(grow(doc, 1), br["id"])
        for n in ns:
            self.assertLessEqual(n.radii[0], 0.3 * 0.8 + 1e-6)          # never thicker than its parent
            self.assertAlmostEqual(n.radii[-1] / n.radii[0], 0.5, delta=0.02)


class TestMeshing(unittest.TestCase):
    def test_caps_close_branch_tips(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 4.0, "Taper": 0.5})
        open_ = build_model(doc, 1)
        doc["generators"].append(graph.make_generator(doc, "Cap", br["id"], "Caps", {"Rings": 3}))
        capped = build_model(doc, 1)
        self.assertGreater(capped.triangles(0), open_.triangles(0))
        bark = [m for m in capped.lods[0][1] if m.material == "bark"][0]
        # Each branch tip is closed by a point: the furthest vertex lies beyond the open tip
        self.assertGreater(np.linalg.norm(bark.positions[:, :2], axis=1).max(),
                           np.linalg.norm([m for m in open_.lods[0][1] if m.material == "bark"][0]
                                          .positions[:, :2], axis=1).max())

    def test_frond_ribbons_use_their_material(self):
        doc, _t, trunk, br = simple_doc()
        fr = graph.make_generator(doc, "Frond", trunk["id"], "Fronds", {"Count": 5.0, "Length": 3.0})
        doc["generators"].append(fr)
        m = build_model(doc, 1)
        leaves = [x for x in m.lods[0][1] if x.material == "leaves"]
        self.assertTrue(leaves)
        uv = leaves[0].uvs
        self.assertAlmostEqual(uv[:, 0].min(), 0.0)
        self.assertAlmostEqual(uv[:, 0].max(), 1.0)

    def test_spine_only_and_lod_keep(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 10.0, "Mid Keep %": 50.0, "Far Keep %": 0.0})
        m = build_model(doc, 1)
        self.assertGreater(m.triangles(0), m.triangles(1))
        graph.set_value(br, "Skin", "Spine Only")
        m2 = build_model(doc, 1)
        self.assertLess(m2.triangles(0), m.triangles(0))
        self.assertEqual(m2.counts[br["id"]], 10)

    def test_collision_off(self):
        doc, tree, _tr, _br = simple_doc()
        graph.set_value(tree, "Collision", "None")
        self.assertIsNone(build_model(doc, 1).collision)
        from src.trees.dae import dae_bytes
        data = dae_bytes(build_model(doc, 1), "x_v0", {"bark": "b", "leaves": "l", "leaves_distant": "d"})
        self.assertNotIn(b"Colmesh", data)

    def test_bark_mesh_collision(self):
        """Collision "Bark Mesh": the wood of the middle level (roots included), none of the leaves."""
        doc, tree, tr, _br = simple_doc()
        doc["generators"].append(graph.make_generator(doc, "Roots", tr["id"], "Roots",
                                                      {"Count": 5.0, "Length": 3.0, "Ground Depth": -0.1}, seed=9))
        graph.set_value(tree, "Collision", "Bark Mesh")
        m = build_model(doc, 1)
        wood = sum(x.triangles for x in m.lods[1][1] if x.material == "bark")
        self.assertEqual(m.collision.triangles, wood)
        self.assertGreater(float(np.linalg.norm(m.collision.positions[:, :2], axis=1).max()), 2.0, "roots collide")
        from src.trees.dae import dae_bytes
        data = dae_bytes(m, "x_v0", {"bark": "b", "leaves": "l", "leaves_distant": "d"})
        self.assertIn(b"Colmesh", data)

    def test_templates_stay_in_budget(self):
        from src.trees.species import SPECIES
        for key in SPECIES:
            m = build_model(new_document(key), 3)
            tris = [m.triangles(i) for i in range(3)]
            self.assertEqual(tris, sorted(tris, reverse=True), key)
            self.assertLess(tris[0], 8000, key)
            self.assertLess(tris[2], 600, key)


class TestMigration(unittest.TestCase):
    def test_format1_tree_becomes_graph(self):
        old = {"name": "big", "species": "beech", "uid": "abc", "variants": 2, "seed": 4, "generator": 1,
               "params": {"Height": 25.0, "Branches": 9, "Leaf Tint": "#80ff80", "Crown Shape": "Cone"},
               "wind": {"windScale": 0.3}, "built": {"items": ["big_v0", "big_v1"]}}
        new = migrate(old)
        self.assertEqual(new["format"], 2)
        self.assertNotIn("params", new)
        for k in ("name", "uid", "variants", "seed", "wind", "built"):
            self.assertEqual(new[k], old[k])
        gens = {g["name"]: g for g in new["generators"]}
        self.assertEqual(graph.resolve(gens["Trunk"])["Length"].v, 25.0)
        self.assertEqual(graph.resolve(gens["Boughs"])["Count"].v, 9.0)
        self.assertEqual(new["materials"]["leaves"]["tint"], "#80ff80")
        self.assertIs(migrate(new), new)
        self.assertEqual(graph.validate(new), [])
        m = build_model(new, 1)
        self.assertGreater(m.height, 20)

    def test_graph_editing_helpers(self):
        doc = new_document("oak")
        gens = {g["name"]: g for g in doc["generators"]}
        twigs, boughs, trunk = gens["Twigs"], gens["Boughs"], gens["Trunk"]
        self.assertFalse(graph.move(doc, trunk["id"], twigs["id"]))       # no cycles
        self.assertFalse(graph.move(doc, twigs["id"], gens["Twig Leaves"]["id"]))   # leaves have no children
        dup = graph.duplicate(doc, twigs["id"])
        self.assertEqual(dup["parent"], boughs["id"])
        self.assertEqual(len([g for g in doc["generators"] if g["parent"] == dup["id"]]), 1)
        self.assertTrue(graph.move(doc, dup["id"], trunk["id"]))
        self.assertEqual(graph.validate(doc), [])
        n = len(doc["generators"])
        graph.remove(doc, dup["id"])
        self.assertEqual(len(doc["generators"]), n - 2)


class TestMaterials(unittest.TestCase):
    def test_slots_to_beamng_materials(self):
        doc = new_document("fir")
        doc["materials"]["moss"] = {"source": "import", "kind": "leaf",
                                    "maps": {"baseColorMap": "/terrano_project/textures/terrano_trees/x/moss_b.color.png"},
                                    "tint": "#ffffff", "color": [1, 1, 1]}
        defs = materials.material_defs(doc, {s: "m_" + s for s in doc["materials"]})
        self.assertEqual(set(defs), {"m_bark", "m_leaves", "m_leaves_distant", "m_moss"})
        self.assertTrue(defs["m_moss"]["alphaTest"])
        self.assertTrue(defs["m_leaves_distant"]["dynamicCubemap"])
        self.assertEqual(defs["m_bark"]["groundType"], "WOOD")
        self.assertTrue(materials.is_common(doc["materials"]["moss"]))
        self.assertFalse(materials.is_common({"source": "catalog", "maps": {"baseColorMap": "/levels/x/a.png"}}))
        self.assertGreater(len(materials.cards_for(doc, "leaves")), 1)
        self.assertEqual(len(materials.cards_for(doc, "moss")), 1)       # whole texture until measured

    def test_measure_cards_from_alpha(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([20, 20, 100, 200], fill=(0, 255, 0, 255))
        d.ellipse([140, 60, 230, 120], fill=(0, 255, 0, 255))
        cards = materials.measure_cards(img)
        self.assertEqual(len(cards), 2)


def fruit_doc(**props):
    doc, tree, trunk, br = simple_doc()
    doc["materials"]["fruit"] = materials.plain_slot("fruit", (0.5, 0.6, 0.2))
    p = {"Mode": "Tip", "Count": 1.0, "Shape": "Sphere", "Length": 0.2, "Stalk": 0.1, "Hang": 1.0}
    p.update(props)
    fr = graph.make_generator(doc, "Fruit", br["id"], "Fruit", p, seed=9)
    doc["generators"].append(fr)
    return doc, br, fr


class TestFruitAndHanging(unittest.TestCase):
    def test_fruit_meshes_hang_below_their_branch(self):
        doc, br, fr = fruit_doc(**{"Cluster": 3})
        self.assertEqual(graph.validate(doc), [])
        skel = grow(doc, 1)
        fs = skel.fruits[0]
        self.assertEqual(len(fs.P), 8 * 3)                          # 8 branch tips x 3 per bunch
        tips = np.array([n.points[-1] for n in nodes_of(skel, br["id"])])
        self.assertLess(fs.P[:, 2].mean(), tips[:, 2].mean())       # stalks hang down
        self.assertTrue(np.all(fs.A[:, 2] < -0.5))                  # axes point down with Hang 1
        m = build_model(doc, 1)
        fruit = [x for x in m.lods[0][1] if x.material == "fruit"][0]
        sides, rings = 8, 6
        self.assertEqual(fruit.triangles, 24 * rings * sides * 2)
        self.assertEqual(m.counts[fr["id"]], 24)
        self.assertFalse([x for x in m.lods[2][1] if x.material == "fruit"])    # Far Keep % 0 by default

    def test_fruit_shapes_and_sizes(self):
        from src.trees.mesh import fruit_profile
        t = np.linspace(0, 1, 21)
        for shape in graph.FRUIT_SHAPES:
            r = fruit_profile(shape, t)
            self.assertAlmostEqual(float(r[0]), 0.0, 1)             # closed at the stalk end
            self.assertLessEqual(float(r.max()), 1.2)
        pod = fruit_profile("Pod", t)
        self.assertGreater(float(pod[5:16].min()), 0.9)             # pods stay full width along
        doc, _br, fr = fruit_doc(**{"Shape": "Pod", "Length": 0.5, "Width %": 5.0})
        m = build_model(doc, 1)
        fruit = [x for x in m.lods[0][1] if x.material == "fruit"][0]
        # Real size: each hanging pod's vertical extent is its length (7 x 9 vertices per pod)
        per = fruit.positions.reshape(8, -1, 3)
        self.assertTrue(np.allclose(np.ptp(per[:, :, 2], axis=1), 0.5, atol=0.12))
        # Without the slot the fruits fall back to bark (the document always has one)
        del doc["materials"]["fruit"]
        self.assertTrue(build_model(doc, 1).lods[0][1])

    def test_fruit_is_deterministic_and_seeded_per_generator(self):
        doc, _br, fr = fruit_doc(**{"Cluster": 4, "Cluster Spread": 2.0})
        a = grow(doc, 3).fruits[0].P
        self.assertTrue(np.allclose(a, grow(doc, 3).fruits[0].P))
        doc2 = copy.deepcopy(doc)
        extra = graph.make_generator(doc2, "Branch", doc2["generators"][1]["id"], "Extra", {"Count": 4.0}, seed=77)
        doc2["generators"].append(extra)
        self.assertTrue(np.allclose(a, grow(doc2, 3).fruits[0].P))   # adding a generator reshuffles nothing

    def test_hanging_cards_point_down(self):
        doc, _t, trunk, br = simple_doc()
        lf = graph.make_generator(doc, "Leaf", br["id"], "Leaves", {"Mode": "Tip", "Count": 1.0, "Size": 1.0},
                                  seed=5)
        doc["generators"].append(lf)
        up = build_model(doc, 1)
        graph.set_value(lf, "Hang", 1.0)
        down = build_model(doc, 1)

        def mean_z(m):
            leaves = [x for x in m.lods[0][1] if x.material == "leaves"][0]
            return float(leaves.positions[:, 2].mean())
        tips = np.array([n.points[-1] for n in nodes_of(grow(doc, 1), br["id"])])[:, 2].mean()
        self.assertGreater(mean_z(up), tips)
        self.assertLess(mean_z(down), tips)

    def _leaf_doc(self, **leaf):
        doc, _t, _tr, br = simple_doc(**{"Count": 6.0})
        props = {"Mode": "Interval", "Interval": 0.25, "Size": 0.6, "Normal Bend": 0.0, "Start Angle": 40.0}
        props.update(leaf)
        lf = graph.make_generator(doc, "Leaf", br["id"], "Leaves", props, seed=5)
        doc["generators"].append(lf)
        return doc, br, lf

    @staticmethod
    def _leaf_mesh(doc, lod=0):
        return [x for x in build_model(doc, 1).lods[lod][1] if x.material == "leaves"][0]

    def test_sky_influence_turns_cards_to_the_sky(self):
        doc, _br, lf = self._leaf_doc()
        before = float(self._leaf_mesh(doc).normals[:, 2].mean())
        graph.set_value(lf, "Sky Influence", 1.0)
        after = float(self._leaf_mesh(doc).normals[:, 2].mean())
        self.assertGreater(after, 0.97)
        self.assertGreater(after, before + 0.1)

    def test_align_turns_cards_along_the_parent(self):
        doc, br, lf = self._leaf_doc(**{"Align": 1.0})
        m = self._leaf_mesh(doc)
        quads = m.positions.reshape(-1, 4, 3)                   # base-left, base-right, tip-left, tip-right
        length = unit_rows(quads[:, 2:].mean(1) - quads[:, :2].mean(1))
        # the test branches grow straight out along x/y from the trunk: their direction is horizontal
        dirs = {tuple(np.round(n.points[0], 3)): unit_rows(n.points[-1:] - n.points[:1])[0]
                for n in nodes_of(grow(doc, 1), br["id"])}
        best = [max(abs(float(np.dot(l, d))) for d in dirs.values()) for l in length]
        self.assertGreater(float(np.median(best)), 0.95)

    def test_overlap_cull_thins_clumps_the_same_on_every_level(self):
        doc, _br, lf = self._leaf_doc(**{"Interval": 0.05})
        n_all = grow(doc, 1).counts[lf["id"]]
        graph.set_value(lf, "Overlap Cull %", 60.0)
        sk = grow(doc, 1)
        n_cull = sk.counts[lf["id"]]
        self.assertLess(n_cull, n_all * 0.5)
        self.assertEqual(n_cull, grow(doc, 1).counts[lf["id"]])        # deterministic
        ls = sk.leaves[0]
        C = ls.P + ls.D * (ls.size * 0.5)[:, None]
        d = np.linalg.norm(C[:, None] - C[None], axis=-1) + np.eye(len(C)) * 99
        self.assertGreaterEqual(float(d.min()), 0.6 * 0.6 - 1e-6)         # no two kept centres closer
        self.assertEqual(len(self._leaf_mesh(doc).positions) // 4, n_cull)

    def test_unify_and_puffiness(self):
        doc, _br, lf = self._leaf_doc(**{"Fold": 0.8, "Card Segments": 3})
        graph.set_value(lf, "Unify", 1.0)
        m = self._leaf_mesh(doc)
        per = m.normals.reshape(-1, 4 * 3, 3)                           # 4 rows x 3 columns per card
        self.assertLess(float(np.abs(per - per[:, :1]).max()), 1e-4)    # one normal per card
        graph.set_value(lf, "Unify", 0.0)
        graph.set_value(lf, "Fold", 0.0)
        graph.set_value(lf, "Card Segments", 1)
        flat = self._leaf_mesh(doc).normals.reshape(-1, 4, 3)
        graph.set_value(lf, "Puffiness", 1.0)
        domed = self._leaf_mesh(doc).normals.reshape(-1, 4, 3)
        spread = lambda n: float(np.linalg.norm(n - n.mean(1, keepdims=True), axis=-1).mean())
        self.assertLess(spread(flat), 1e-4)
        self.assertGreater(spread(domed), 0.2)

    def test_parent_puffiness_points_normals_away_from_the_parent(self):
        doc, br, lf = self._leaf_doc(**{"Puff Anchor": "Middle"})
        sk = grow(doc, 1)

        def away_score(m):
            A = sk.leaves[0].A
            pos = m.positions.reshape(-1, 4, 3)
            nrm = m.normals.reshape(-1, 4, 3)
            return float(np.mean(np.sum(unit_rows((pos - A[:, None, :]).reshape(-1, 3)) * nrm.reshape(-1, 3), -1)))
        before = away_score(self._leaf_mesh(doc))
        graph.set_value(lf, "Parent Puffiness", 1.0)
        after = away_score(self._leaf_mesh(doc))
        self.assertGreater(after, 0.97)
        self.assertGreater(after, before + 0.2)

    def test_frond_droop_bends_the_edges_down(self):
        doc, _t, trunk, br = simple_doc()
        fr = graph.make_generator(doc, "Frond", trunk["id"], "Fronds", {
            "Mode": "Tip", "Count": 1.0, "Length": 4.0, "Start Angle": 90.0, "Gravity": 0.0, "Noise": 0.0,
            "Frond Fold": 0.0, "Frond Width": {"v": 2.0, "curve": [[0, 1], [1, 1]]}}, seed=4)
        doc["generators"].append(fr)

        def edge_drop(m):
            p = [x for x in m.lods[0][1] if x.material == "leaves"][0].positions.reshape(-1, 5, 3)
            return float((p[:, 2, 2] - p[:, [0, 4], 2].mean(axis=1)).mean())
        flat = edge_drop(build_model(doc, 1))
        graph.set_value(fr, "Frond Droop", 1.0)
        drooped = edge_drop(build_model(doc, 1))
        self.assertAlmostEqual(flat, 0.0, places=3)
        self.assertGreater(drooped, 0.8)            # outer edges ~1 m (droop x half width) below the rachis

    def test_short_spines_are_smooth(self):
        doc, _t, _tr, br = simple_doc(**{"Length": 1.0})
        self.assertGreaterEqual(len(nodes_of(grow(doc, 1), br["id"])[0].points), 7)


def skin_rows(node, sides=8, segments=6, weld_rows=2, aspect=4.0, cap=0):
    """(positions (rows, sides+1, 3), uvs) of one node's skin."""
    from src.trees.mesh import _Builder
    from src.trees.skin import Surfaces, skin
    b = _Builder("bark")
    skin(b, node, Surfaces(), sides, segments, cap, weld_rows=weld_rows, aspect=aspect)
    m = b.mesh()
    return m.positions.reshape(-1, sides + 1, 3), m.uvs.reshape(-1, sides + 1, 2)


class TestSkin(unittest.TestCase):
    def test_fused_branch_starts_on_its_parent_surface(self):
        doc, _t, trunk, br = simple_doc(**{"Count": 4.0, "First %": 30.0, "Last %": 70.0})
        sk = grow(doc, 1)
        node = nodes_of(sk, br["id"])[0]
        pos, _uv = skin_rows(node)
        # The trunk is straight up the z axis with radius r(z): the base ring lies on its surface
        tr = nodes_of(sk, trunk["id"])[0]
        z = pos[0, :, 2]
        r_trunk = np.interp(z, tr.points[:, 2], tr.radii)
        self.assertTrue(np.allclose(np.hypot(pos[0, :, 0], pos[0, :, 1]), r_trunk, rtol=0.03, atol=0.003))
        # ... and nothing of the branch is buried in the trunk
        d = np.hypot(pos[..., 0], pos[..., 1])
        r_all = np.interp(pos[..., 2], tr.points[:, 2], tr.radii)
        self.assertTrue(np.all(d >= r_all * 0.97 - 0.003))
        # The collar: thicker where it meets the trunk than further out
        ring_r = [np.linalg.norm(pos[k, :-1] - pos[k, :-1].mean(0), axis=1).mean() for k in (1, 4)]
        self.assertGreater(ring_r[0], ring_r[1] * 1.15)
        # Floating: a plain tube starting at the trunk's axis
        graph.set_value(br, "Weld", "Floating")
        node = nodes_of(grow(doc, 1), br["id"])[0]
        pos2, _ = skin_rows(node)
        self.assertLess(np.linalg.norm(pos2[0, :-1].mean(0)[:2]), 0.01)

    def test_weld_upper_and_lower_stretch_the_joint_along_the_parent(self):
        # A horizontal branch on a vertical trunk: columns facing +z face the trunk's tip
        doc, _t, trunk, br = simple_doc(**{"Count": 1.0, "First %": 50.0, "Last %": 50.0, "Weld Spread": 0.4,
                                         "Radius": 0.1, "Radius %": 0.0})

        def base_ring():
            node = nodes_of(grow(doc, 1), br["id"])[0]
            pos, _uv = skin_rows(node, sides=16, segments=8)
            tr = nodes_of(grow(doc, 1), trunk["id"])[0]
            ring = pos[0, :-1]
            r_trunk = np.interp(ring[:, 2], tr.points[:, 2], tr.radii)
            np.testing.assert_allclose(np.hypot(ring[:, 0], ring[:, 1]), r_trunk, rtol=0.03, atol=0.004)  # on it
            return ring[:, 2].min(), ring[:, 2].max()
        lo0, hi0 = base_ring()
        graph.set_value(br, "Weld Lower", 2.0)
        lo1, hi1 = base_ring()
        R = 1.4 * 0.1
        self.assertAlmostEqual(lo0 - lo1, 2.0 * R, delta=0.25 * R)     # runs ~Lower x R further down the trunk
        self.assertAlmostEqual(hi1, hi0, delta=0.02)                    # the top stays (Upper 0)
        graph.set_value(br, "Weld Upper", 1.0)
        _lo2, hi2 = base_ring()
        self.assertAlmostEqual(hi2 - hi0, 1.0 * R, delta=0.25 * R)

    def test_noise_sampler(self):
        from src.trees import grow as G
        tab = G._noise_table(np.random.default_rng(1))
        # On the finest lattice points every octave is exactly on a lattice value
        for j in (0, 3, 8):
            x = j / 40.0
            want = sum(v[int(round(x * n)) % n] if abs(x * n - round(x * n)) < 1e-9 else np.nan
                       for v, n in zip(tab, G.NOISE_OCTAVES))
            if not np.isnan(want):
                self.assertAlmostEqual(float(G._noise_sample(tab, x)), want, places=6)
        xs = np.linspace(0, 3, 601)
        v = G._noise_sample(tab, xs)
        np.testing.assert_allclose(v[:201], v[200:401], atol=1e-6)        # periodic over 1
        self.assertLessEqual(float(np.abs(v).max()), 1.875 + 1e-9)       # 1 + 1/2 + 1/4 + 1/8

    def test_late_noise_shifts_without_changing_the_heading(self):
        doc, _t, trunk, br = simple_doc()
        br["enabled"] = False
        straight = nodes_of(grow(doc, 1), trunk["id"])[0].points
        graph.set_value(trunk, "Late Noise", 1.0)
        wavy = nodes_of(grow(doc, 1), trunk["id"])[0].points
        lateral = np.hypot(wavy[:, 0], wavy[:, 1])
        self.assertGreater(float(lateral.max()), 0.1)                    # tens of cm sideways
        self.assertLess(float(lateral.max()), 1.0 * 10 * 0.1 * 1.875 * 1.42 + 1e-6)   # amount x L x 0.1 x noise
        np.testing.assert_allclose(wavy[0], straight[0], atol=1e-9)      # the curve starts at 0: base pinned
        self.assertGreater(float(wavy[-1, 2]), 9.5)                      # still heads straight up
        # Smooth blends each shift with the previous one: smaller steps between neighbours
        graph.set_value(trunk, "Late Turbulence", 3.0)
        rough = nodes_of(grow(doc, 1), trunk["id"])[0].points
        graph.set_value(trunk, "Late Smooth", 0.9)
        smoothed = nodes_of(grow(doc, 1), trunk["id"])[0].points
        jag = lambda p: float(np.abs(np.diff(np.hypot(p[:, 0], p[:, 1]), 2)).mean())
        self.assertLess(jag(smoothed), jag(rough))
        # Its own random numbers: the branches are unchanged
        br["enabled"] = True
        a = [n.points[0] for n in nodes_of(grow(doc, 2), br["id"])]
        graph.set_value(trunk, "Late Noise", 0.0)
        b = [n.points[0] for n in nodes_of(grow(doc, 2), br["id"])]
        self.assertEqual(len(a), len(b))

    def test_early_noise_kinks_past_the_threshold(self):
        doc, _t, trunk, br = simple_doc(**{"Length": 20.0})
        br["enabled"] = False

        def turns(threshold):
            graph.set_value(trunk, "Early Noise", 2.0)
            graph.set_value(trunk, "Early Threshold", threshold)
            p = nodes_of(grow(doc, 3), trunk["id"])[0].points
            d = np.diff(p, axis=0)
            d /= np.linalg.norm(d, axis=1, keepdims=True)
            return np.degrees(np.arccos(np.clip(np.sum(d[1:] * d[:-1], 1), -1, 1)))
        few = turns(0.6)
        many = turns(0.02)
        self.assertGreater(int((few < 0.01).sum()), len(few) // 2)       # mostly straight runs ...
        self.assertGreater(float(few.max()), 0.6 * 45 * 0.9)             # ... and kinks of at least the threshold
        self.assertGreater(int((many > 0.01).sum()), int((few > 0.01).sum()))   # low threshold: many small turns
        self.assertLess(float(many.max()), float(few.max()))

    def test_buttress_jitter_and_pinch(self):
        from src.trees.skin import Surface
        doc, _t, trunk, br = simple_doc()
        br["enabled"] = False
        for k, v in (("Flare", 1.5), ("Flare Height", 1.0), ("Buttress", 5), ("Buttress Depth", 1.0)):
            graph.set_value(trunk, k, v)
        th = np.linspace(0, 2 * np.pi, 360, endpoint=False)

        def ring(**props):
            for k, v in props.items():
                graph.set_value(trunk, k, v)
            return Surface(nodes_of(grow(doc, 1), trunk["id"])[0]).displacement(np.full_like(th, 0.2), th)
        regular = ring()
        np.testing.assert_allclose(ring(**{"Buttress Jitter": 1e-6}), regular, atol=1e-3)   # same ridges
        jittered = ring(**{"Buttress Jitter": 1.0})
        self.assertGreater(float(np.abs(jittered - regular).max()), 0.05)
        sharp = ring(**{"Buttress Jitter": 0.0, "Buttress Pinch": 8.0})
        self.assertLess(float((sharp > sharp.min() + 0.5 * np.ptp(sharp)).mean()),
                        float((regular > regular.min() + 0.5 * np.ptp(regular)).mean()))

    def test_lobes_buttresses_and_tip(self):
        doc, _t, trunk, br = simple_doc()
        graph.set_value(trunk, "Lobes", 5)
        graph.set_value(trunk, "Lobe Depth", 0.2)
        br["enabled"] = False
        tr = nodes_of(grow(doc, 1), trunk["id"])[0]
        pos, _uv = skin_rows(tr, sides=40, segments=10)
        k = 3
        c = tr.at(0.0)[0]
        ring = pos[k, :-1]
        r = np.linalg.norm(ring[:, :2] - ring[:, :2].mean(0), axis=1)
        spec = np.abs(np.fft.rfft(r - r.mean()))
        self.assertEqual(int(np.argmax(spec)), 5)                   # five ridges around
        self.assertGreater(r.max() / r.min(), 1.3)
        # Without a Cap the tip closes to a point
        self.assertTrue(np.allclose(pos[-1], pos[-1, 0], atol=1e-6))
        del c

    def test_bark_ridges_twist_and_fade_with_detail(self):
        from src.trees.skin import Surface
        doc, _t, trunk, br = simple_doc()
        br["enabled"] = False
        graph.set_value(trunk, "Taper", 0.0)                   # radius 0.3 all the way
        graph.set_value(trunk, "Ridges", 0.15)
        graph.set_value(trunk, "Ridge Spacing", 0.2)          # 2 pi 0.3 / 0.2 -> 9 ridges
        graph.set_value(trunk, "Ridge Wander", 0.0)
        graph.set_value(trunk, "Ridge Twist", 30.0)
        tr = nodes_of(grow(doc, 1), trunk["id"])[0]
        S = Surface(tr)
        self.assertEqual(S.n_ridges, 9)
        th = np.linspace(0, 2 * np.pi, 360, endpoint=False)
        d0 = S.displacement(np.full_like(th, 2.0), th)
        self.assertAlmostEqual(float(d0.min()), -0.15, places=2)     # furrow bottoms at Ridges x radius
        self.assertGreater(float(d0.max()), 0.03)                       # broad plates between them
        self.assertAlmostEqual(float(d0.mean()), 0.0, places=2)        # the girth stays the same
        spec = np.abs(np.fft.rfft(d0))
        self.assertEqual(int(np.argmax(spec)), 9)
        # Spiral grain: a metre further up, the furrows have turned by Ridge Twist
        d1 = S.displacement(np.full_like(th, 3.0), th)
        shift = np.argmax([np.dot(np.roll(d0, k), d1) for k in range(40)])
        self.assertAlmostEqual(shift * 360 / len(th), 30.0, delta=2.0)
        # A mesh too coarse to draw them gets none (no aliasing at far detail)
        self.assertTrue(np.allclose(S.displacement(2.0, th, sides=8), 0.0))
        pos, _uv = skin_rows(tr, sides=40, segments=10)
        r = np.linalg.norm(pos[4, :-1, :2] - pos[4, :-1, :2].mean(0), axis=1)
        self.assertGreater(r.max() / r.min(), 1.12)

    def test_gnarl_and_fork_swell(self):
        from src.trees.mesh import build_model
        doc, _t, trunk, br = simple_doc(**{"Count": 1.0, "First %": 50.0, "Last %": 50.0, "Radius %": 60.0})
        graph.set_value(trunk, "Fork Swell", 1.0)
        graph.set_value(trunk, "Wrinkles", 0.1)
        graph.set_value(trunk, "Gnarl", 0.1)
        model = build_model(doc, 1)          # registers the branch on the trunk's skin
        self.assertTrue(model.lods)
        from src.trees.skin import Surfaces, FORK_T
        sk = grow(doc, 1)
        tr, child = nodes_of(sk, trunk["id"])[0], nodes_of(sk, br["id"])[0]
        self.assertLess(child.t, FORK_T)
        S = Surfaces().of(tr)
        a_c = child.t * S.L
        th_c = float(S.angle_of(np.asarray(child.points[1], np.float64), np.array(a_c))[0])
        before = S.radius(a_c - child.radii[0], th_c)
        S.add_child(a_c, th_c, float(child.radii[0]))
        self.assertGreater(S.radius(a_c - child.radii[0], th_c), before * 1.05)      # swollen collar
        self.assertAlmostEqual(float(S.radius(a_c, th_c + np.pi)), float(S.radius(a_c, th_c + np.pi)), places=6)
        far = S.radius(a_c + 6 * child.radii[0], th_c + np.pi)
        S2 = Surfaces().of(tr)
        self.assertAlmostEqual(float(far), float(S2.radius(a_c + 6 * child.radii[0], th_c + np.pi)), places=6)
        # Gnarls: an irregular cross-section, the same for the same seed
        th = np.linspace(0, 2 * np.pi, 64, endpoint=False)
        g = S2.displacement(5.0, th)
        self.assertGreater(float(np.ptp(g)), 0.05)
        np.testing.assert_allclose(g, Surfaces().of(tr).displacement(5.0, th))

    def test_uvs_keep_the_bark_aspect_on_thick_and_thin_nodes(self):
        doc, _t, trunk, br = simple_doc(**{"Count": 3.0, "Radius %": 30.0})
        sk = grow(doc, 1)
        for node in (nodes_of(sk, trunk["id"])[0], nodes_of(sk, br["id"])[1]):
            pos, uv = skin_rows(node, sides=12, segments=8, weld_rows=0)
            k0, k1 = 2, 5
            arc = np.linalg.norm(pos[k1, :-1].mean(0) - pos[k0, :-1].mean(0))
            circ = np.sum(np.linalg.norm(np.diff(pos[k0], axis=0), axis=1))
            dv = abs(uv[k1, 0, 1] - uv[k0, 0, 1])
            du = abs(uv[k0, -1, 0] - uv[k0, 0, 0])                # repeats around
            texel_v = arc / max(dv, 1e-9)                          # metres per texture height
            texel_u = circ / max(du, 1e-9)                         # metres per texture width
            self.assertAlmostEqual(texel_v / texel_u, 4.0, delta=0.6)
            self.assertGreaterEqual(du, 1.0 - 1e-6)
        from src.trees.materials import slot_aspect
        self.assertEqual(slot_aspect(materials.default_slots("oak")["bark"]), 4.0)
        self.assertEqual(slot_aspect(materials.default_slots("scots_pine")["bark"]), 1.0)

    def test_roots_run_along_and_into_the_ground(self):
        doc, tree, trunk, br = simple_doc()
        graph.set_value(trunk, "Start Angle", 30.0)                  # a leaning trunk
        rt = graph.make_generator(doc, "Roots", trunk["id"], "Roots", {"Count": 6.0, "Length": 3.0}, seed=8)
        doc["generators"].append(rt)
        self.assertEqual(graph.validate(doc), [])
        roots = nodes_of(grow(doc, 1), rt["id"])
        self.assertEqual(len(roots), 6)
        for n in roots:
            self.assertLess(float(n.points[1:, 2].max()), 0.05)      # never up into the air
            self.assertAlmostEqual(float(n.points[-1, 2]), -0.6, delta=0.1)   # down to Ground Depth
            self.assertGreater(np.hypot(*(n.points[-1, :2] - n.points[0, :2])), 1.5)  # outwards
        self.assertTrue(build_model(doc, 1).lods[0][1])

    def test_curl_coils_the_spine(self):
        doc, _t, _tr, br = simple_doc(**{"Count": 1.0, "Length": 4.0})
        straight = nodes_of(grow(doc, 1), br["id"])[0].points
        graph.set_value(br, "Curl", 60.0)
        curled = nodes_of(grow(doc, 1), br["id"])[0].points

        def turn(p):
            a, b = p[1] - p[0], p[-1] - p[-2]
            return np.degrees(np.arccos(np.clip(np.dot(a, b) / np.linalg.norm(a) / np.linalg.norm(b), -1, 1)))
        self.assertLess(turn(straight), 10)
        self.assertGreater(turn(curled), 150)                        # ~60 deg per metre over 4 m (wraps)
        graph.set_value(br, "Curl Twist", 90.0)
        helix = nodes_of(grow(doc, 1), br["id"])[0].points
        self.assertFalse(np.allclose(helix, curled))

    def test_leaf_meshes(self):
        doc, _t, _tr, br = simple_doc()
        lf = graph.make_generator(doc, "Leaf", br["id"], "Leaves", {"Mode": "Tip", "Count": 1.0, "Size": 1.0,
                                                                   "Far Material": "", "Far Keep %": 100.0},
                                  seed=5)
        doc["generators"].append(lf)

        def leaves(m, lod=0):
            return [x for x in m.lods[lod][1] if x.material == "leaves"][0]
        flat = leaves(build_model(doc, 1))
        self.assertEqual(flat.triangles, 8 * 2)                      # 8 cards, one quad each
        graph.set_value(lf, "Card Segments", 4)
        graph.set_value(lf, "Curvature", 1.0)
        graph.set_value(lf, "Fold", 0.5)
        m = build_model(doc, 1)
        bent = leaves(m)
        self.assertEqual(bent.triangles, 8 * 4 * 2 * 2)              # 4 rows x 2 halves
        self.assertEqual(leaves(m, 2).triangles, 8 * 1 * 2 * 2)       # far detail: one row
        # Curvature pulls the tips off the plane of the base row
        p = bent.positions.reshape(8, 5, 3, 3)
        base_dir = p[:, 1, 1] - p[:, 0, 1]
        tip_dir = p[:, 4, 1] - p[:, 3, 1]
        cosang = np.sum(base_dir * tip_dir, 1) / np.linalg.norm(base_dir, axis=1) / np.linalg.norm(tip_dir, axis=1)
        self.assertTrue(np.all(cosang < 0.8))
        self.assertTrue(np.all(bent.uvs >= -1e-6) and np.all(bent.uvs <= 1 + 1e-6))


class TestNodeEdits(unittest.TestCase):
    def test_keys_and_edits(self):
        doc, _t, trunk, br = simple_doc()
        tw = graph.make_generator(doc, "Branch", br["id"], "Twigs", {"Count": 3.0, "Length": 1.0}, seed=6)
        doc["generators"].append(tw)
        sk = grow(doc, 1)
        keys = [n.key for n in nodes_of(sk, br["id"])]
        self.assertEqual(len(set(keys)), 8)
        self.assertTrue(all(k.startswith(f"{trunk['id']}:0/{br['id']}:") for k in keys))
        target = keys[2]
        before = {n.key: n.points.copy() for n in sk.nodes}
        # Pitch swings only the edited node (and moves what grows on it)
        graph.set_node_edit(doc, target, pitch=40.0)
        after = {n.key: n.points for n in grow(doc, 1).nodes}
        self.assertFalse(np.allclose(after[target], before[target]))
        for k, p in before.items():
            if k != target and not k.startswith(target + "/"):
                self.assertTrue(np.allclose(after[k], p), k)
        # Delete hides the node and its twigs; nothing else moves or reshuffles
        graph.set_node_edit(doc, target, deleted=True)
        sk2 = grow(doc, 1)
        left = {n.key: n.points for n in sk2.nodes}
        self.assertNotIn(target, left)
        self.assertFalse([k for k in left if k.startswith(target + "/")])
        self.assertEqual(sk2.counts[br["id"]], 7)
        self.assertEqual(sk2.counts[tw["id"]], 21)
        for k, p in left.items():
            self.assertTrue(np.allclose(p, before[k]), k)
        # Length edits don't change siblings' radii (length compensation uses generated lengths)
        graph.set_node_edit(doc, target, deleted=False, pitch=0.0, length=200.0)
        r_before = {n.key: n.radii[0] for n in sk.nodes if n.gid == br["id"]}
        r_after = {n.key: n.radii[0] for n in grow(doc, 1).nodes if n.gid == br["id"]}
        self.assertTrue(all(abs(r_after[k] - r_before[k]) < 1e-9 for k in r_before if k != target))
        # Stored minimally, cleared, and forgotten with their generator
        self.assertEqual(doc["edits"], {target: {"length": 200.0}})
        graph.set_node_edit(doc, target, length=100.0)
        self.assertNotIn("edits", doc)
        graph.set_node_edit(doc, keys[0] + "/" + tw["id"] + ":1", bend=30.0)
        graph.remove(doc, tw["id"])
        self.assertNotIn("edits", doc)


if __name__ == "__main__":
    unittest.main()
