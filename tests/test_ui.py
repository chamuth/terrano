"""UI: icon set, entity cloning, undo merging, hierarchy actions and the inspector (offscreen Qt)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import Qt, QPointF, QPoint, QEvent
from PyQt6.QtGui import QUndoStack, QWheelEvent
from PyQt6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])

from src.core.scene import TerrainEntity, GeneratorEntity, FilterEntity, MaskEntity, EntityType  # noqa: E402
from src.core.commands import PropertyChangeCommand  # noqa: E402
from src.core.serializer import SceneSerializer  # noqa: E402
from src.ui import icons  # noqa: E402
from src.ui.panels import inspector as inspector_mod  # noqa: E402

inspector_mod.SETTINGS = ("TerranoTests", "Inspector")   # don't touch the user's settings


def scene():
    root = TerrainEntity()
    gen = GeneratorEntity("Hills")
    mask = MaskEntity("Area")
    flt = FilterEntity("Smooth")
    root.add_child(gen)
    root.add_child(mask)
    mask.add_child(flt)
    return root, gen, mask, flt


class TestIcons(unittest.TestCase):
    def test_every_glyph_renders(self):
        for name in icons.GLYPHS:
            ic = icons.icon(name)
            for size in (16, 24, 32):
                img = ic.pixmap(size, size).toImage()
                self.assertFalse(img.isNull(), name)
                alpha = [img.pixelColor(x, y).alpha() for x in range(img.width()) for y in range(img.height())]
                self.assertGreater(max(alpha), 100, f"{name} draws something at {size}px")
            normal = ic.pixmap(24, 24, icons.QIcon.Mode.Normal).toImage()
            disabled = ic.pixmap(24, 24, icons.QIcon.Mode.Disabled).toImage()
            self.assertNotEqual(normal, disabled, f"{name} has a distinct disabled state")
        with self.assertRaises(KeyError):
            icons.icon("no_such_icon")

    def test_node_icons(self):
        for t in EntityType:
            glyph, color, label = icons.node_style(t)
            self.assertIn(glyph, icons.GLYPHS, t)
            self.assertNotEqual(glyph, "other", f"{t} has its own glyph")
            self.assertFalse(icons.node_icon_for_type(t).isNull())
        _root, gen, _mask, _flt = scene()
        self.assertEqual(icons.node_status(gen), "dirty")
        gen.set_property("Enabled", False)
        self.assertEqual(icons.node_status(gen), "disabled")
        self.assertTrue(icons.node_description(gen).startswith("Generator · "))


class TestCloneAndCommands(unittest.TestCase):
    def test_clone_entity(self):
        root, gen, mask, flt = scene()
        gen.set_property("Seed", 77)
        mask.set_property("Type", "Draw")
        mask.mask_data = np.ones((8, 8), np.float32)
        clone = SceneSerializer.clone_entity(mask)
        self.assertIsNot(clone, mask)
        self.assertNotEqual(clone.id, mask.id)
        self.assertEqual(clone.name, "Area")
        self.assertEqual(clone.get_property("Type"), "Draw")
        self.assertEqual(len(clone.get_children()), 1)
        self.assertNotEqual(clone.get_children()[0].id, flt.id)
        self.assertEqual(clone.get_children()[0].name, "Smooth")
        np.testing.assert_array_equal(clone.mask_data, mask.mask_data)
        clone.mask_data[0, 0] = 0
        self.assertEqual(mask.mask_data[0, 0], 1, "painted mask copied, not shared")
        g2 = SceneSerializer.clone_entity(gen)
        self.assertEqual(g2.get_property("Seed"), 77)

        from src.core.road_entity import RoadNetworkEntity
        roads = RoadNetworkEntity()
        roads.set_manual_data({"roads": [{"cls": "A", "points": [[0, 0], [10, 0]]}], "destinations": []})
        r2 = SceneSerializer.clone_entity(roads)
        self.assertEqual(r2.manual["roads"][0]["points"], [[0, 0], [10, 0]])

    def test_property_changes_merge_per_drag(self):
        _root, gen, _mask, _flt = scene()
        stack = QUndoStack()
        start = gen.get_property("Seed")
        for v in (2, 3, 4, 5):
            stack.push(PropertyChangeCommand(gen, "Seed", v))
        self.assertEqual(stack.count(), 1, "one drag, one undo step")
        stack.push(PropertyChangeCommand(gen, "Enabled", False))
        stack.push(PropertyChangeCommand(gen, "Seed", 9))
        self.assertEqual(stack.count(), 3, "different properties don't merge")
        stack.push(PropertyChangeCommand(gen, "Seed", 10, merge=False))
        self.assertEqual(stack.count(), 4)
        while stack.canUndo():
            stack.undo()
        self.assertEqual(gen.get_property("Seed"), start)
        self.assertTrue(gen.get_property("Enabled"))
        # Not across entities, and not after a pause
        other = GeneratorEntity("Other")
        stack.clear()
        stack.push(PropertyChangeCommand(gen, "Seed", 1))
        stack.push(PropertyChangeCommand(other, "Seed", 1))
        self.assertEqual(stack.count(), 2)
        late = PropertyChangeCommand(other, "Seed", 2)
        late.time += 10
        stack.push(late)
        self.assertEqual(stack.count(), 3)


class TestHierarchy(unittest.TestCase):
    def setUp(self):
        from src.ui.panels.hierarchy import HierarchyPanel
        self.root, self.gen, self.mask, self.flt = scene()
        self.stack = QUndoStack()
        self.panel = HierarchyPanel(self.root, self.stack)

    def selected(self):
        return self.panel.selected_entity()

    def test_tree_icons_and_selection_survives_rebuilds(self):
        item = self.panel.items_map[self.gen.id]
        self.assertFalse(item.icon(0).isNull())
        self.assertIn("Generator", item.toolTip(0))
        self.panel.select_entity(self.gen)
        self.panel.refresh_tree()
        self.assertIs(self.selected(), self.gen)

    def test_add_selects_new_node_and_inserts_after_leaf(self):
        self.panel.select_entity(self.gen)
        self.panel.add_entity_to_selection(EntityType.FILTER)
        new = self.selected()
        self.assertEqual(new.entity_type, EntityType.FILTER)
        self.assertEqual(self.root.get_children().index(new), 1, "after the selected generator")
        self.panel.select_entity(self.mask)
        self.panel.add_entity_to_selection(EntityType.GENERATOR)
        self.assertIs(self.selected()._parent, self.mask, "into the selected mask")

    def test_duplicate_copy_paste_move_toggle_delete(self):
        self.panel.select_entity(self.mask)
        self.panel.duplicate_selected()
        dup = self.selected()
        self.assertIsNot(dup, self.mask)
        self.assertEqual(self.root.get_children().index(dup), 2)
        self.assertEqual(len(dup.get_children()), 1)
        self.stack.undo()
        self.assertNotIn(dup, self.root.get_children())

        self.panel.select_entity(self.gen)
        self.panel.copy_selected()
        self.panel.select_entity(self.flt)
        self.panel.paste()
        pasted = self.selected()
        self.assertEqual(pasted.entity_type, EntityType.GENERATOR)
        self.assertIs(pasted._parent, self.mask)
        self.assertEqual(self.mask.get_children().index(pasted), 1)

        self.panel.select_entity(self.gen)
        self.panel.move_selected(1)
        self.assertEqual(self.root.get_children().index(self.gen), 1)
        self.assertIs(self.selected(), self.gen)
        self.panel.move_selected(-1)
        self.assertEqual(self.root.get_children().index(self.gen), 0)

        self.panel.toggle_selected()
        self.assertFalse(self.gen.get_property("Enabled"))
        self.stack.undo()
        self.assertTrue(self.gen.get_property("Enabled"))

        self.panel.delete_selected_entity()
        self.assertNotIn(self.gen, self.root.get_children())
        self.assertIs(self.selected(), self.root.get_children()[0], "a neighbour is selected")
        self.stack.undo()
        self.assertIn(self.gen, self.root.get_children())

    def test_rename_in_place_is_undoable(self):
        item = self.panel.items_map[self.gen.id]
        item.setText(0, "Mountains")
        self.assertEqual(self.gen.name, "Mountains")
        self.stack.undo()
        self.assertEqual(self.gen.name, "Hills")
        self.assertEqual(self.panel.items_map[self.gen.id].text(0), "Hills")


def GroundCoverEntity_fresh():
    from src.core.ground_cover_entity import GroundCoverEntity
    return GroundCoverEntity()


class TestInspector(unittest.TestCase):
    def setUp(self):
        from src.ui.panels.inspector import InspectorPanel
        from src.core.ground_cover_entity import GroundCoverEntity
        self.stack = QUndoStack()
        self.panel = InspectorPanel(self.stack)
        self.gc = GroundCoverEntity().ensure_layers()
        self.panel.set_entity(self.gc)

    def tearDown(self):
        self.panel.settings.clear()

    def test_filter_hides_rows_and_groups(self):
        self.gc.selected_layer = 1
        self.panel.build_ui()
        self.panel.apply_filter("grass density")
        shown = [t for t, g in self.panel.groups.items() if not g.isHidden()]
        self.assertTrue(shown)
        self.assertTrue(all(t.startswith("Layer") or t == "Underwater" for t in shown), shown)
        layer1 = self.panel.groups["Layer: Grass"]
        visible = [n for n, r in layer1.rows if layer1.content_layout.isRowVisible(r)]
        self.assertEqual(visible, ["Grass Density"])
        self.assertNotIn("Layer: Meadow", self.panel.groups, "only the selected layer's settings are shown")
        self.panel.apply_filter("underwater")       # a group name shows the whole group
        uw = self.panel.groups["Underwater"]
        self.assertTrue(all(uw.content_layout.isRowVisible(r) for _n, r in uw.rows))
        self.panel.apply_filter("")
        self.assertTrue(all(not g.isHidden() for g in self.panel.groups.values()))

    def test_reset_to_default_and_modified_labels(self):
        name = "L1 Coverage %"
        self.gc.selected_layer = 1
        self.panel.build_ui()
        self.assertFalse(self.panel.is_modified(name))
        self.panel.update_prop(name, 40.0)
        self.assertTrue(self.panel.is_modified(name))
        self.assertTrue(self.panel.property_labels[name].font().bold())
        self.panel.reset_property(name)
        self.assertEqual(self.gc.get_property(name), 100.0)
        self.assertFalse(self.panel.property_labels[name].font().bold())
        self.stack.undo()
        self.assertEqual(self.gc.get_property(name), 40.0)
        # Values are clamped and cast
        self.panel.update_prop(name, "250")
        self.assertEqual(self.gc.get_property(name), 100.0)
        self.panel.update_prop("Seed", "12.6")
        self.assertEqual(self.gc.get_property("Seed"), 13)
        # Added layers have their preset's defaults (Meadow covers 40 %)
        self.assertEqual(self.panel.default_of("L2 Coverage %"), 40.0)

    def test_wheel_never_changes_values(self):
        field = self.panel.property_widgets["Seed"]
        before = self.gc.get_property("Seed")
        ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        field.setFocus()
        QApplication.sendEvent(field, ev)
        self.assertEqual(self.gc.get_property("Seed"), before)
        self.assertFalse(ev.isAccepted(), "the wheel goes on to the scroll area")

    def test_drag_is_one_undo_step(self):
        from PyQt6.QtTest import QTest
        self.gc.selected_layer = 1
        self.panel.build_ui()
        field = self.panel.property_widgets["L1 Blend"]
        field.resize(200, 22)
        n = self.stack.count()
        QTest.mousePress(field, Qt.MouseButton.LeftButton, pos=QPoint(100, 10))
        for x in range(104, 180, 8):
            QTest.mouseMove(field, QPoint(x, 10))
        QTest.mouseRelease(field, Qt.MouseButton.LeftButton, pos=QPoint(180, 10))
        self.assertGreater(self.gc.get_property("L1 Blend"), 0.5)
        self.assertEqual(self.stack.count(), n + 1)
        self.stack.undo()
        self.assertAlmostEqual(self.gc.get_property("L1 Blend"), 0.5)

    def test_range_row(self):
        from src.ui.widgets.value_field import RangeField
        self.gc.selected_layer = 1
        self.panel.build_ui()
        end = self.panel.property_widgets["L1 Slope Min"]
        self.assertIsInstance(end.field, RangeField)
        self.assertIs(self.panel.property_widgets["L1 Slope Max"].field, end.field)
        end.field.setValues(10.0, 40.0)
        self.assertEqual((self.gc.get_property("L1 Slope Min"), self.gc.get_property("L1 Slope Max")), (10.0, 40.0))
        self.stack.undo()
        self.assertEqual((self.gc.get_property("L1 Slope Min"), self.gc.get_property("L1 Slope Max")), (0.0, 90.0))
        self.panel.update_range("L1 Slope Min", "L1 Slope Max", 60.0, 20.0)   # min never above max
        self.assertLessEqual(self.gc.get_property("L1 Slope Min"), self.gc.get_property("L1 Slope Max"))
        self.assertTrue(self.panel.property_labels["L1 Slope Min"].font().bold())

    def test_layer_list(self):
        from src.ui.widgets.ground_layer_list import GroundLayerList
        gc = GroundCoverEntity_fresh()
        self.panel.set_entity(gc)
        lst = self.panel._layer_list
        self.assertIsInstance(lst, GroundLayerList)
        self.assertEqual(lst.list.count(), 1)
        lst.add()
        self.assertEqual(len(gc.layers), 2)
        self.assertEqual(self.panel._layer_list.list.item(0).text(), "Meadow", "top layer first")
        lst = self.panel._layer_list
        gc.selected_layer = 1
        lst.fill()
        lst.move(1)
        self.assertEqual(gc.layer_ids(), [2, 1])
        self.stack.undo()
        self.assertEqual(gc.layer_ids(), [1, 2])
        self.stack.undo()
        self.assertEqual(gc.layer_ids(), [1])
        self.assertNotIn("L2 Coverage %", gc.properties)

    def test_enabled_toggle_in_header(self):
        self.panel.enabled_button.click()
        self.assertFalse(self.gc.get_property("Enabled"))
        self.stack.undo()
        self.assertTrue(self.gc.get_property("Enabled"))


if __name__ == "__main__":
    unittest.main()


class TestValueField(unittest.TestCase):
    def test_expressions(self):
        from src.ui.widgets.value_field import evaluate
        self.assertEqual(evaluate("2*5"), 10.0)
        self.assertEqual(evaluate("(1+2)/4"), 0.75)
        self.assertEqual(evaluate("1,5"), 1.5)
        self.assertIsNone(evaluate("__import__('os')"))
        self.assertIsNone(evaluate("1/0"))
        self.assertIsNone(evaluate(""))

    def test_click_types_and_clamps(self):
        from PyQt6.QtTest import QTest
        from src.ui.widgets.value_field import ValueField
        f = ValueField(3, 0, 10, is_float=False)
        f.resize(120, 22)
        got = []
        f.valueChanged.connect(got.append)
        QTest.mouseClick(f, Qt.MouseButton.LeftButton, pos=QPoint(60, 10))
        self.assertTrue(f.is_editing())
        f._editor.setText("4*3")
        QTest.keyClick(f._editor, Qt.Key.Key_Return)
        self.assertEqual(f.value(), 10)                      # clamped, int
        self.assertEqual(got, [10])
        self.assertIsInstance(got[0], int)
        f.setValue(5)
        f.edit()
        f._editor.setText("9")
        QTest.keyClick(f._editor, Qt.Key.Key_Escape)        # Esc cancels
        self.assertEqual(f.value(), 5)

    def test_spinbox_api(self):
        from src.ui.widgets.value_field import DoubleSpinBox
        f = DoubleSpinBox()
        f.setRange(0.0, 200.0)
        f.setSpecialValueText("Everywhere")
        f.setSuffix(" m")
        self.assertEqual(f._text(0.0), "Everywhere")
        self.assertEqual(f._text(2.5), "2.5 m")
        f.blockSignals(True)
        f.setValue(7.0)
        f.blockSignals(False)
        self.assertEqual(f.value(), 7.0)

    def test_range_handles(self):
        from PyQt6.QtTest import QTest
        from src.ui.widgets.value_field import RangeField
        r = RangeField(20.0, 60.0, 0.0, 100.0)
        r.resize(203, 22)
        QTest.mousePress(r, Qt.MouseButton.LeftButton, pos=QPoint(41, 10))     # on the min handle
        QTest.mouseMove(r, QPoint(161, 10))                                     # dragged past the max
        QTest.mouseRelease(r, Qt.MouseButton.LeftButton, pos=QPoint(161, 10))
        lo, hi = r.values()
        self.assertLessEqual(lo, hi)
        self.assertAlmostEqual(hi, 60.0)
        QTest.mousePress(r, Qt.MouseButton.LeftButton, pos=QPoint(110, 10))    # the span moves both
        r.setValues(20.0, 60.0)
        r._press = (110.0, 20.0, 60.0)
        r._grab = 2
        QTest.mouseMove(r, QPoint(130, 10))
        QTest.mouseRelease(r, Qt.MouseButton.LeftButton, pos=QPoint(130, 10))
        lo, hi = r.values()
        self.assertAlmostEqual(hi - lo, 40.0, places=3)
        self.assertGreater(lo, 20.0)


class TestExportProgress(unittest.TestCase):
    def test_job_result_progress_and_wait(self):
        from PyQt6.QtCore import QTimer
        from src.ui.dialogs.export_progress import ExportProgressDialog
        state = {"ready_calls": 0, "seen": []}

        def ready():                     # not ready on the first poll: the dialog waits
            state["ready_calls"] += 1
            return state["ready_calls"] > 1

        def job(progress):
            for i in range(5):
                progress(i / 4, f"Step {i}")
            return "done"

        dlg = ExportProgressDialog(None, "Test", "export", job, ready)
        dlg.bar.valueChanged.connect(lambda v: state["seen"].append(v))
        self.assertFalse(dlg.close())    # can't be closed while running (the close is ignored)
        self.assertEqual(dlg.run(), "done")
        self.assertGreaterEqual(state["ready_calls"], 2)
        self.assertEqual(dlg.bar.value(), 1000)
        self.assertEqual(state["seen"], sorted(state["seen"]))

    def test_job_error_is_reraised(self):
        from src.ui.dialogs.export_progress import run_with_progress

        def job(progress):
            progress(0.5, "Half")
            raise ValueError("boom")
        with self.assertRaises(ValueError):
            run_with_progress(None, "Test", "package", job)


class _StubService:
    """Just enough of AssetService for NewLevelDialog (no BeamNG install)."""
    def __init__(self):
        from PyQt6.QtCore import QObject, pyqtSignal

        class Signals(QObject):
            catalog_changed = pyqtSignal()
            thumbnail_ready = pyqtSignal(str)
        self._signals = Signals()
        self.catalog_changed = self._signals.catalog_changed
        self.thumbnail_ready = self._signals.thumbnail_ready
        self.user_dir = ""
        self.install_dir = ""
        self.scanned = True
        self.catalog = None

    def check_list(self, spec, text, multi):
        return []


class _StubEditor(__import__("PyQt6.QtWidgets", fromlist=["QWidget"]).QWidget):
    def __init__(self, root):
        from PyQt6.QtCore import QSettings
        super().__init__()
        self.asset_service = _StubService()
        self.settings = QSettings("TerranoTests", "NewLevel")
        self.root_terrain = root
        self.dirty = 0

        class PM:
            project_name = "Test_Project"
            current_project_path = ""
        self.project_manager = PM()

    def mark_dirty(self):
        self.dirty += 1

    def road_entities(self):
        return [object()]

    def water_entities(self):
        return []

    def roadside_entities(self):
        return []

    def foliage_entities(self):
        return []

    def ambience_entities(self):
        return []


class TestNewLevelSettings(unittest.TestCase):
    """File > Create BeamNG Level remembers its fields in the project."""

    def tearDown(self):
        _StubEditor(None).settings.clear()

    def test_fields_saved_with_project_and_restored(self):
        from src.ui.dialogs.new_level import NewLevelDialog
        root = TerrainEntity()
        ed = _StubEditor(root)
        dlg = NewLevelDialog(ed)
        dlg.title.setText("Alpine Pass")
        dlg.level_id.setText("alpine_pass_v2")
        dlg.level_id.textEdited.emit("alpine_pass_v2")
        dlg.description.setPlainText("Twisty mountain roads")
        dlg.authors.setText("Me")
        dlg.sky.setCurrentIndex(dlg.sky.count() - 1)
        dlg.levels_dir.setText("C:/levels")
        dlg.zip.setChecked(True)
        dlg.zip_path.setText("C:/out/alpine.zip")
        dlg.base.edit.setText("Rock")
        dlg.res.setCurrentText("2048")
        dlg.boxes["markings"].setChecked(False)
        dlg._save_to_project("C:/levels")
        self.assertEqual(ed.dirty, 1)
        dlg._save_to_project("C:/levels")
        self.assertEqual(ed.dirty, 1, "unchanged values don't dirty the project again")

        # Through the project file
        loaded = SceneSerializer.deserialize_tree(SceneSerializer.serialize_tree(root))
        self.assertEqual(loaded.beamng_level, root.beamng_level)
        self.assertEqual(loaded.beamng_level["content"]["markings"], False)

        dlg2 = NewLevelDialog(_StubEditor(loaded))
        self.assertEqual(dlg2.title.text(), "Alpine Pass")
        self.assertEqual(dlg2.level_id.text(), "alpine_pass_v2")
        self.assertTrue(dlg2._id_edited, "a hand-typed id survives title edits")
        self.assertEqual(dlg2.description.toPlainText(), "Twisty mountain roads")
        self.assertEqual(dlg2.authors.text(), "Me")
        self.assertEqual(dlg2.sky.currentText(), dlg.sky.currentText())
        self.assertEqual(dlg2.levels_dir.text(), "C:/levels")
        self.assertTrue(dlg2.zip.isChecked())
        self.assertEqual(dlg2.zip_path.text(), "C:/out/alpine.zip")
        self.assertEqual(dlg2.base.text(), "Rock")
        self.assertEqual(dlg2.res.currentText(), "2048")
        self.assertFalse(dlg2.boxes["markings"].isChecked())
        self.assertTrue(dlg2.boxes["bridges"].isChecked())

    def test_projects_without_settings_stay_clean(self):
        root = TerrainEntity()
        self.assertNotIn("data", SceneSerializer.serialize_tree(root))


class TestRealViewPicking(unittest.TestCase):
    def test_project_ray_and_ground_pick(self):
        import numpy as np
        from src.ui.real_viewport import RealViewport
        from src.preview import scene as ps
        S = 400.0
        c = np.linspace(-S / 2, S / 2, 201)
        X, _Z = np.meshgrid(c, c)
        rv = RealViewport()
        rv.resize(800, 600)
        rv.scene = ps.build_preview_scene((X * 0.1 + 50).astype(np.float32), S)
        rv.camera.center = (S / 2, S / 2, 50.0)
        rv.camera.distance = 300.0
        p = np.array([20.0, 52.0, -30.0])               # editor frame, on the ground
        px = rv.project(p[None])[0]
        o, d = rv.ray(*px)
        d = d / np.linalg.norm(d)
        self.assertLess(np.linalg.norm(o + np.dot(p - o, d) * d - p), 1e-6)
        np.testing.assert_allclose(rv.pick_ground(*px), p, atol=1e-3)


class TestSiteEditing(unittest.TestCase):
    def test_place_move_delete_undo(self):
        from src.core.settlement_entity import SettlementEntity
        from src.ui.site_editor import SiteEditController, TOOLS
        stack = QUndoStack()
        ent = SettlementEntity()
        calls = []
        ed = SiteEditController(stack, lambda: calls.append(1))
        ed.attach(ent)
        ed.click((100.0, -50.0), 1, 10.0)
        ed.click((400.0, 200.0), 1, 10.0)
        self.assertEqual([s["pos"] for s in ent.manual["sites"]], [[100.0, -50.0], [400.0, 200.0]])
        ed.set_tool(TOOLS[1])
        self.assertTrue(ed.begin_drag((101.0, -49.0), 5.0))
        ed.drag((120.0, -40.0))
        ed.end_drag()
        self.assertEqual(ent.manual["sites"][0]["pos"], [120.0, -40.0])
        self.assertTrue(ed.key("Delete"))
        self.assertEqual(len(ent.manual["sites"]), 1)
        stack.undo()
        stack.undo()
        self.assertEqual(ent.manual["sites"][0]["pos"], [100.0, -50.0])
        handles, lines = ed.overlay(lambda x, z: np.zeros(np.shape(x)))
        self.assertEqual(len(handles), 2)
        self.assertEqual(len(lines), 2)
        ed.detach()
        self.assertFalse(ed.active)


class TestAmbienceUI(unittest.TestCase):
    def tearDown(self):
        from PyQt6.QtCore import QSettings
        QSettings("Terrano", "Terrano").remove("inspector/collapsed/AMBIENCE")

    def test_add_inspect_and_sound_toggle(self):
        from src.ui.panels.hierarchy import HierarchyPanel
        from src.ui.panels.inspector import InspectorPanel
        from src.ui.widgets.resource_field import ResourceField
        root, gen, _mask, _flt = scene()
        panel = HierarchyPanel(root, QUndoStack())
        panel.select_entity(gen)
        panel.add_entity_to_selection(EntityType.AMBIENCE)
        amb = panel.selected_entity()
        self.assertEqual(amb.entity_type, EntityType.AMBIENCE)
        inspector = InspectorPanel(QUndoStack())
        inspector.set_entity(amb)                     # builds without an asset library
        field = ResourceField(_StubService(), "sound", value=amb.preview_sound("Forest"))
        self.assertTrue(field.is_sound and field.play is not None, "sound fields get a play button")
        self.assertTrue(field.thumb.isHidden())
        # Overlay before and after a placement
        self.assertIsNone(amb.preview())
        from src.core.backend import xp
        root.process(xp.zeros((64, 64), xp.float32), terrain_size=1000.0, input_version="ROOT")
        rgb = amb.preview(128)
        self.assertEqual(rgb.shape, (128, 128, 3))
