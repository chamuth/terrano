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


class TestInspector(unittest.TestCase):
    def setUp(self):
        from src.ui.panels.inspector import InspectorPanel
        from src.core.ground_cover_entity import GroundCoverEntity
        self.stack = QUndoStack()
        self.panel = InspectorPanel(self.stack)
        self.gc = GroundCoverEntity()
        self.panel.set_entity(self.gc)

    def tearDown(self):
        self.panel.settings.clear()

    def test_filter_hides_rows_and_groups(self):
        self.panel.apply_filter("grass density")
        shown = [t for t, g in self.panel.groups.items() if not g.isHidden()]
        self.assertTrue(shown)
        self.assertTrue(all(t.startswith("Layer") or t == "Underwater" for t in shown), shown)
        layer1 = self.panel.groups["Layer 1"]
        visible = [n for n, r in layer1.rows if layer1.content_layout.isRowVisible(r)]
        self.assertEqual(visible, ["L1 Grass Density"])
        self.panel.apply_filter("underwater")       # a group name shows the whole group
        uw = self.panel.groups["Underwater"]
        self.assertTrue(all(uw.content_layout.isRowVisible(r) for _n, r in uw.rows))
        self.panel.apply_filter("")
        self.assertTrue(all(not g.isHidden() for g in self.panel.groups.values()))
        self.assertFalse(self.panel.groups["Layer 3"].is_expanded(), "later layers start collapsed")

    def test_reset_to_default_and_modified_labels(self):
        name = "L1 Coverage %"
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

    def test_wheel_ignored_unless_focused(self):
        slider = self.panel.property_widgets["Seed"]
        before = self.gc.get_property("Seed")
        ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(slider.spinbox, ev)
        QApplication.sendEvent(slider.slider, ev)
        self.assertEqual(self.gc.get_property("Seed"), before)

    def test_enabled_toggle_in_header(self):
        self.panel.enabled_button.click()
        self.assertFalse(self.gc.get_property("Enabled"))
        self.stack.undo()
        self.assertTrue(self.gc.get_property("Enabled"))


if __name__ == "__main__":
    unittest.main()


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
