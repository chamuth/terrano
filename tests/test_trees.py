"""Procedural trees: growth, detail levels, wind colours, the BeamNG dae, project build and use in Foliage."""
import json
import os
import shutil
import tempfile
import unittest

import numpy as np

from src.assets.collada import parse_collada_lods, material_names as dae_materials
from src.trees import library as lib
from src.trees.dae import dae_bytes
from src.trees.generator import build, detail_sizes, resolve_params
from src.trees.species import SPECIES, cards

MATS = {"bark": "b", "leaves": "l", "leaves_distant": "ld"}


class TestGenerator(unittest.TestCase):
    def test_deterministic_per_seed(self):
        a, b, c = build("oak", {}, 5), build("oak", {}, 5), build("oak", {}, 6)
        for (sa, ma), (sb, mb) in zip(a.lods, b.lods):
            self.assertEqual(sa, sb)
            for x, y in zip(ma, mb):
                np.testing.assert_array_equal(x.positions, y.positions)
        self.assertFalse(np.array_equal(a.lods[0][1][0].positions[:50], c.lods[0][1][0].positions[:50]))

    def test_every_species_builds_with_shrinking_lods(self):
        for key, sp in SPECIES.items():
            m = build(key, {}, 1)
            sizes = [s for s, _ in m.lods]
            self.assertEqual(sizes, sorted(sizes, reverse=True), key)
            tris = [m.triangles(i) for i in range(3)]
            self.assertEqual(tris, sorted(tris, reverse=True), key)
            self.assertLess(tris[2], 900, key)          # stock trees: ~350-500 at their far detail
            mats = [x.material for x in m.lods[2][1]]
            self.assertIn("leaves_distant" if sp.distant else "leaves", mats, key)
            mn, mx = m.bounds()
            p = resolve_params(key)
            # The trunk reaches Sink below the ground; surface roots dive to their Ground Depth (0.6 m)
            self.assertLessEqual(mn[2], -p["Sink"] + 0.05)
            self.assertGreater(mn[2], -max(p["Sink"], 0.6) - 0.35, key)
            leaf_low = min(float(x.positions[:, 2].min()) for x in m.lods[0][1] if x.material != "bark")
            self.assertGreater(leaf_low, -0.01, key)
            self.assertLess(mx[2], p["Height"] * 1.6 + 2, key)
            self.assertGreater(mx[2], p["Height"] * 0.7, key)

    def test_height_and_parameters(self):
        tall = build("beech", {"Height": 30.0, "Height Variation %": 0.0}, 1)
        short = build("beech", {"Height": 8.0, "Height Variation %": 0.0}, 1)
        self.assertGreater(tall.height, short.height * 3)
        self.assertGreater(detail_sizes(30)[0], detail_sizes(8)[0])
        few = build("oak", {"Branches": 4}, 1)
        many = build("oak", {"Branches": 30}, 1)
        self.assertGreater(many.triangles(0), few.triangles(0))

    def test_wind_colours(self):
        m = build("fir", {}, 2)
        meshes = {x.material: x for x in m.lods[0][1]}
        bark, leaves = meshes["bark"], meshes["leaves"]
        for x in (bark, leaves):
            self.assertTrue(np.all((x.colors >= 0) & (x.colors <= 1)))
        trunk = np.linalg.norm(bark.positions[:, :2], axis=1) < m.trunk_radius * 2.5
        low = bark.positions[:, 2] < m.height * 0.05
        self.assertTrue(np.all(bark.colors[trunk & low, 2] == 0))      # trunk does not bend
        self.assertGreater(leaves.colors[:, 2].mean(), 0.3)              # leaves sway
        self.assertLessEqual(leaves.colors[:, 1].max(), 0.3 + 1e-6)      # phase in the stock range

    def test_collision_is_trunk_prism(self):
        m = build("oak", {}, 1)
        c = m.collision
        self.assertEqual(len(c.positions), 16)
        self.assertLess(np.abs(c.positions[:, :2]).max(), m.trunk_radius * 3 + 1.0)

    def test_cards_measured_for_every_species(self):
        for key in SPECIES:
            cl = cards(key)
            self.assertGreater(len(cl), 1, key)
            for c in cl:
                q = np.array(c["quad"])
                self.assertTrue(np.all((q >= 0) & (q <= 1)))
                self.assertTrue(0 <= c["stem"] <= 1 and c["aspect"] > 0)


class TestDae(unittest.TestCase):
    def test_round_trip(self):
        m = build("birch", {}, 3)
        data = dae_bytes(m, "birch_v0", MATS)
        lods, bb = parse_collada_lods(data)
        self.assertEqual(bb, 25)
        self.assertEqual([s for s, _ in lods], [s for s, _ in m.lods])
        for (s, model), i in zip(lods, range(3)):
            self.assertEqual(model.triangles, m.triangles(i))       # collision not in the detail levels
        self.assertEqual(set(dae_materials(data)), {"b", "l", "ld"})
        text = data.decode()
        for node in ("base00", "start01", "bb_autobillboard25", "Colmesh_birch_v0-1",
                     f"birch_v0_a{m.lods[0][0]}"):
            self.assertIn(f'name="{node}"', text)
        self.assertIn('semantic="COLOR"', text)


class TestLibrary(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        lib.register_project(None)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        lib.register_project(None)

    def _items(self):
        with open(os.path.join(self.dir, "assets", "forest", "managedItemData.json")) as f:
            return json.load(f)

    def test_build_writes_shapes_materials_items(self):
        t = lib.new_tree("Big Oak", "oak", variants=3, seed=4)
        self.assertEqual(t["name"], "Big_Oak")
        items = lib.build_tree(self.dir, t)
        self.assertEqual(items, ["Big_Oak_v0", "Big_Oak_v1", "Big_Oak_v2"])
        out = os.path.join(self.dir, "assets", "shapes", "terrano_trees", "Big_Oak")
        for i in items:
            self.assertTrue(os.path.exists(os.path.join(out, i + ".dae")))
        defs = self._items()
        self.assertEqual(defs["Big_Oak_v1"]["shapeFile"],
                         "/terrano_project/shapes/terrano_trees/Big_Oak/Big_Oak_v1.dae")
        self.assertIn("windScale", defs["Big_Oak_v0"])
        with open(os.path.join(out, "main.materials.json")) as f:
            mats = json.load(f)
        names = lib.material_names(t)
        self.assertEqual(set(mats), set(names.values()))
        self.assertIn(t["uid"], names["bark"])
        leaf = mats[names["leaves"]]
        self.assertTrue(leaf["alphaTest"] and leaf["doubleSided"])
        self.assertTrue(leaf["Stages"][0]["opacityMap"].startswith("/assets/materials/tree/"))
        # The dae binds exactly these material names
        with open(os.path.join(out, "Big_Oak_v0.dae"), "rb") as f:
            self.assertEqual(set(dae_materials(f.read())), set(names.values()))
        self.assertEqual(lib.load_tree(self.dir, "Big_Oak")["built"]["items"], items)

    def test_rebuild_replaces_variants_and_keeps_other_items(self):
        from src.assets import project_assets as pa
        pa.add_forest_item(self.dir, "rock_x", "/art/shapes/rock.dae")
        t = lib.new_tree("pine", "scots_pine", variants=4)
        lib.build_tree(self.dir, t)
        t["variants"] = 2
        t["wind"] = {"branchAmp": 0.2}
        lib.build_tree(self.dir, t)
        defs = self._items()
        self.assertEqual(sorted(k for k in defs if k.startswith("pine_")), ["pine_v0", "pine_v1"])
        self.assertIn("rock_x", defs)
        self.assertEqual(defs["pine_v0"]["branchAmp"], 0.2)
        dae = os.listdir(os.path.join(self.dir, "assets", "shapes", "terrano_trees", "pine"))
        self.assertEqual(sorted(f for f in dae if f.endswith(".dae")), ["pine_v0.dae", "pine_v1.dae"])
        lib.delete_tree(self.dir, "pine")
        defs = self._items()
        self.assertEqual([k for k in defs if k.startswith("pine")], [])
        self.assertIn("rock_x", defs)
        self.assertEqual(lib.list_trees(self.dir), [])

    def test_tints_in_materials(self):
        t = lib.new_tree("p", "poplar", variants=1, params={"Leaf Tint": "#808080"})
        lib.build_tree(self.dir, t)
        mats = lib._materials(t)
        f = mats[lib.material_names(t)["leaves"]]["Stages"][0]["baseColorFactor"]
        self.assertAlmostEqual(f[1], SPECIES["poplar"].leaf_color[1] * 128 / 255, places=3)

    def test_catalog_reads_built_trees(self):
        from src.assets.catalog import AssetCatalog
        t = lib.new_tree("birchy", "birch", variants=2)
        lib.build_tree(self.dir, t)
        cat = AssetCatalog.from_folders(install=None, user=None, project_dir=self.dir)
        cat.scan()
        a = cat.find("forest_item", "birchy_v1")
        self.assertIsNotNone(a)
        self.assertAlmostEqual(cat.definition(a)["windScale"], SPECIES["birch"].wind["windScale"])
        shape = cat.shape("terrano_project/shapes/terrano_trees/birchy/birchy_v1.dae")
        self.assertIsNotNone(shape)
        mat = cat.find("material", lib.material_names(t)["leaves"])
        self.assertIsNotNone(mat)

    def test_foliage_item_types_expand_tree_names(self):
        from src.core.foliage_entity import FoliageEntity
        t = lib.new_tree("oaky", "oak", variants=3)
        lib.build_tree(self.dir, t)
        lib.register_project(self.dir)
        fe = FoliageEntity()
        fe.set_property("Canopy Item Types", "oaky, tree_aspen_bush_a")
        fe.set_property("Canopy Types by Material", "Grass: oaky")
        tp = fe.tier_params()["Canopy"]
        self.assertEqual(tp.item_types, ("oaky_v0", "oaky_v1", "oaky_v2", "tree_aspen_bush_a"))
        self.assertEqual(tp.material_types["Grass"], ("oaky_v0", "oaky_v1", "oaky_v2"))
        lib.register_project(None)
        self.assertEqual(fe.tier_params()["Canopy"].item_types, ("oaky", "tree_aspen_bush_a"))

    def test_unbuilt_trees_are_not_registered(self):
        lib.save_tree(self.dir, lib.new_tree("draft", "fir"))
        lib.register_project(self.dir)
        self.assertEqual(lib.expand_types(("draft",)), ("draft",))

    def test_existing_level_gets_updated_tree_items(self):
        from src.exporters.beamng_level import install_project_assets
        level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(level, "art", "forest"))
        stale = {"name": "fir_t_v0", "class": "TSForestItemData", "windScale": 9.0,
                 "shapeFile": "/levels/lvl/art/terrano/shapes/terrano_trees/fir_t/fir_t_v0.dae"}
        own = {"name": "level_tree", "class": "TSForestItemData", "shapeFile": "/levels/lvl/art/x.dae"}
        with open(os.path.join(level, "art", "forest", "managedItemData.json"), "w") as f:
            json.dump({"fir_t_v0": stale, "level_tree": own}, f)
        proj = os.path.join(self.dir, "proj")
        lib.build_tree(proj, lib.new_tree("fir_t", "fir", variants=2))
        install_project_assets(proj, level)
        with open(os.path.join(level, "art", "forest", "managedItemData.json")) as f:
            data = json.load(f)
        self.assertEqual(data["fir_t_v0"]["windScale"], SPECIES["fir"].wind["windScale"])
        self.assertEqual(data["fir_t_v0"]["shapeFile"],
                         "/levels/lvl/art/terrano/shapes/terrano_trees/fir_t/fir_t_v0.dae")
        self.assertIn("fir_t_v1", data)
        self.assertEqual(data["level_tree"], own)
        self.assertTrue(os.path.exists(os.path.join(level, "art", "terrano", "shapes", "terrano_trees", "fir_t",
                                                    "fir_t_v1.dae")))
        self.assertFalse(os.path.exists(os.path.join(level, "art", "terrano", "trees")))


class TestTreeEditorDialog(unittest.TestCase):
    def test_dialog_edits_builds_and_assigns(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QUndoStack
        from PyQt6.QtWidgets import QApplication, QWidget
        _app = QApplication.instance() or QApplication([])
        from src.core.foliage_entity import FoliageEntity
        from src.trees import graph
        from src.ui.tree_editor import TreeEditorDialog
        d = tempfile.mkdtemp()
        fe = FoliageEntity()

        class FakeEditor(QWidget):
            """The editor attributes the dialog reads."""
            def __init__(self):
                super().__init__()
                self.project_manager = type("PM", (), {"current_project_path": d})()
                self.asset_service = None
                self.undo_stack = QUndoStack()

            def _entities_of_type(self, types, enabled_only):
                return [fe]

        try:
            lib.save_tree(d, lib.new_tree("alpha", "beech", variants=2, seed=1))
            ed = FakeEditor()
            dlg = TreeEditorDialog(ed)
            self.assertEqual(dlg.list.count(), 1)
            self.assertEqual(dlg.tree["name"], "alpha")
            dlg._regenerate(sync=True)
            self.assertIn("Triangles", dlg.stats.text())
            gens = {g["name"]: g for g in dlg.tree["generators"]}
            # The first generator under the root is selected; edit its Length through the property bar
            self.assertEqual(dlg.prop_bar.gid, gens["Trunk"]["id"])
            dlg.prop_bar.rows["Length"][1].setValue(9.0)
            self.assertEqual(graph.resolve(graph.by_id(dlg.tree)[gens["Trunk"]["id"]])["Length"].v, 9.0)
            self.assertTrue(dlg._dirty())
            dlg.undo.undo()
            self.assertNotEqual(graph.resolve(graph.by_id(dlg.tree)[gens["Trunk"]["id"]])["Length"].v, 9.0)
            self.assertEqual(dlg.prop_bar.rows["Length"][1].value(),
                             graph.resolve(graph.by_id(dlg.tree)[gens["Trunk"]["id"]])["Length"].v)
            dlg.undo.redo()
            self.assertEqual(graph.resolve(graph.by_id(dlg.tree)[gens["Trunk"]["id"]])["Length"].v, 9.0)
            # Add a generator, a force and a material slot; curves
            n = len(dlg.tree["generators"])
            dlg.gen_view.add("Knot", gens["Trunk"]["id"])
            self.assertEqual(len(dlg.tree["generators"]), n + 1)
            self.assertEqual(dlg.prop_bar.gen()["type"], "Knot")
            dlg.gen_view.add_force("Direction")
            self.assertEqual(len(dlg.tree["forces"]), 1)
            self.assertIs(dlg.props_stack.currentWidget(), dlg.force_panel)
            dlg.force_panel.strength.setValue(2.5)
            self.assertEqual(dlg.tree["forces"][0]["strength"], 2.5)
            boughs = gens["Boughs"]["id"]
            dlg.apply("curve", lambda doc: graph.set_value(graph.by_id(doc)[boughs], "Length %",
                                                           curve=[[0, 1], [1, 0.2]]), None)
            dlg._regenerate(sync=True)
            self.assertIn(boughs, dlg.model.counts)
            dlg.undo.undo()
            dlg.undo.undo()
            self.assertEqual(dlg.tree["forces"][0]["strength"], 1.0)
            # Unticking a generator applies after the click's signal returns (rebuilding the list inside
            # it crashed), and disabling everything still previews
            leaves_id = gens["Twig Leaves"]["id"]
            dlg.gen_view._items[leaves_id].setCheckState(0, Qt.CheckState.Unchecked)
            QApplication.processEvents()
            self.assertFalse(graph.by_id(dlg.tree)[leaves_id]["enabled"])
            dlg._regenerate(sync=True)
            self.assertNotIn(leaves_id, dlg.model.counts)
            dlg.undo.undo()
            self.assertTrue(graph.by_id(dlg.tree)[leaves_id]["enabled"])
            for mode in range(dlg.view_mode.count()):
                dlg.view_mode.setCurrentIndex(mode)
            # Scale references (stand-ins without the asset library)
            for i in range(dlg.reference.count()):
                dlg.reference.setCurrentIndex(i)
            human = dlg.preview.reference_triangles("human")
            self.assertAlmostEqual(float(np.ptp(human[:, 2])), 1.8, delta=0.15)
            dlg.reference.setCurrentIndex(0)
            # A Fruit generator gets its own plain material slot and grows meshes
            n = len(dlg.tree["generators"])
            dlg.gen_view.add("Fruit", gens["Boughs"]["id"])
            self.assertEqual(dlg.prop_bar.gen()["type"], "Fruit")
            self.assertEqual(dlg.tree["materials"]["fruit"]["kind"], "fruit")
            dlg._regenerate(sync=True)
            self.assertIn("fruit", [m.material for m in dlg.model.lods[0][1]])
            dlg.undo.undo()
            self.assertEqual(len(dlg.tree["generators"]), n)
            self.assertNotIn("fruit", dlg.tree["materials"])
            # Node mode: pick a bough, swing it, delete it, undo
            dlg.edit_mode.setCurrentIndex(dlg.edit_mode.findData("nodes"))
            self.assertTrue(dlg.preview.pick_mode)
            boughs_id = gens["Boughs"]["id"]
            key = next(k for k, gid, _p, _r in dlg.model.nodes if gid == boughs_id)
            dlg.preview.node_clicked.emit(key)
            self.assertEqual(dlg._selected, ("node", key))
            self.assertIs(dlg.props_stack.currentWidget(), dlg.node_panel)
            dlg.node_panel.fields["pitch"].setValue(-25.0)
            self.assertEqual(graph.node_edit(dlg.tree, key)["pitch"], -25.0)
            dlg._node_dragged(10.0, 0.0, False)                    # Shift + drag: yaw
            self.assertAlmostEqual(graph.node_edit(dlg.tree, key)["yaw"], 4.0)
            n_boughs = dlg.model.counts[boughs_id] if dlg.model else None
            dlg._regenerate(sync=True)
            n_boughs = dlg.model.counts[boughs_id]
            dlg._delete_key()
            dlg._regenerate(sync=True)
            self.assertEqual(dlg.model.counts[boughs_id], n_boughs - 1)
            self.assertEqual(dlg.node_panel.list.count(), 1)
            dlg.undo.undo()
            dlg._regenerate(sync=True)
            self.assertEqual(dlg.model.counts[boughs_id], n_boughs)
            dlg.node_panel.clear_btn.click()
            self.assertNotIn("edits", dlg.tree)
            dlg.edit_mode.setCurrentIndex(0)
            self.assertFalse(dlg.preview.pick_mode)
            self.assertTrue(dlg.build_current())
            self.assertFalse(dlg._dirty())
            self.assertEqual(lib.expand_types(("alpha",)), ("alpha_v0", "alpha_v1"))
            saved = lib.load_tree(d, "alpha")
            self.assertEqual(len(saved["forces"]), 1)
            dlg._assign(fe, "Canopy Item Types", append=False)
            self.assertEqual(fe.get_property("Canopy Item Types"), "alpha")
            ed.undo_stack.undo()
            self.assertNotEqual(fe.get_property("Canopy Item Types"), "alpha")
            dlg.saved = dlg.tree
            dlg.close()
        finally:
            lib.register_project(None)
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
