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
