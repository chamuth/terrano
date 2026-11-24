import json

from PyQt6.QtWidgets import (QTreeWidget, QTreeWidgetItem, QMenu, QWidget, QVBoxLayout, QToolBar, QToolButton,
                             QAbstractItemView, QApplication)
from PyQt6.QtGui import QAction, QBrush, QKeySequence
from PyQt6.QtCore import Qt, QSize, QMimeData

from src.core.scene import FilterEntity, MaskEntity, GeneratorEntity, EntityType
from src.core.commands import AddEntityCommand, RemoveEntityCommand, MoveEntityCommand, RenameEntityCommand, \
    PropertyChangeCommand
from src.core.serializer import SceneSerializer
from src.ui import icons

CLIPBOARD_MIME = "application/x-terrano-entity"

LEAF_TYPES = (EntityType.GENERATOR, EntityType.FILTER, EntityType.ROAD, EntityType.FOLIAGE,
              EntityType.GROUND_COVER, EntityType.WATER, EntityType.ROADSIDE, EntityType.SETTLEMENT,
              EntityType.BUILDINGS, EntityType.PROPS, EntityType.AMBIENCE)

# Add menu: (section, [(type, hint)])
ADD_GROUPS = [
    ("Terrain", [(EntityType.GENERATOR, "Adds a heightmap layer"),
                 (EntityType.FILTER, "Erosion, smoothing, terracing and other filters"),
                 (EntityType.MASK, "Limits its children to an area")]),
    ("World", [(EntityType.WATER, "Rivers, lakes and sea - place before Road Networks"),
               (EntityType.SETTLEMENT, "Towns, villages and farms the roads connect - place after Water, "
                                       "before Road Networks"),
               (EntityType.ROAD, "Road network routed and carved into the terrain"),
               (EntityType.BUILDINGS, "Houses, shops, farms and fuel stations on the settlements' lots - "
                                      "place after Road Networks"),
               (EntityType.FOLIAGE, "Trees, shrubs and rocks - place after Road Networks"),
               (EntityType.GROUND_COVER, "Terrain materials and grass - place after Foliage and Roads"),
               (EntityType.ROADSIDE, "Guardrails, poles and signs - place after Road Networks"),
               (EntityType.PROPS, "Objects placed by hand: signs, flags, camp sites - place after Road "
                                  "Networks, before Foliage"),
               (EntityType.AMBIENCE, "Ambient sound: zones, wind in the trees, rivers and shores - place "
                                     "last")]),
]


def build_add_menu(menu, callback, enabled=True):
    """Fill `menu` with the node types grouped by section; callback(entity_type)."""
    for section, items in ADD_GROUPS:
        menu.addSection(section)
        for etype, hint in items:
            act = menu.addAction(icons.node_icon_for_type(etype), icons.node_label(etype))
            act.setToolTip(hint)
            act.setStatusTip(hint)
            act.setEnabled(enabled)
            act.triggered.connect(lambda _c=False, t=etype: callback(t))
    menu.setToolTipsVisible(True)
    return menu


class HierarchyPanel(QWidget):
    def __init__(self, root_entity, undo_stack, parent=None):
        super().__init__(parent)
        self.root_entity = root_entity
        self.undo_stack = undo_stack
        self.items_map = {}       # Entity.id -> item
        self.entity_lookup = {}   # Entity.id -> Entity

        self.root_entity.structure_changed.connect(self.refresh_tree)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # --- Tree --------------------------------------------------------------------------------
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.open_context_menu)
        self.tree.itemSelectionChanged.connect(self.update_ui_state)
        self.tree.itemChanged.connect(self._on_item_edited)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed |
                                  QAbstractItemView.EditTrigger.SelectedClicked)
        self.tree.setDragEnabled(True)
        self.tree.setAcceptDrops(True)
        # Moves go through MoveEntityCommand (undoable), not QTreeWidget's own model moves
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.tree.dropEvent = self.on_drop_event
        self.tree.dragMoveEvent = self.on_drag_move_event

        # --- Actions (shared with the Edit menu; shortcuts active while the tree has focus) -------
        def action(name, text, slot, shortcut=None, tip=None):
            a = QAction(icons.icon(name), text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
                a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            a.setToolTip(f"{tip or text} ({QKeySequence(shortcut).toString()})" if shortcut else (tip or text))
            a.triggered.connect(slot)
            self.addAction(a)
            return a

        self.rename_action = action("rename", "Rename", self.rename_selected, "F2")
        self.duplicate_action = action("duplicate", "Duplicate", self.duplicate_selected, "Ctrl+D")
        self.copy_action = action("copy", "Copy", self.copy_selected, QKeySequence.StandardKey.Copy)
        self.paste_action = action("paste", "Paste", self.paste, QKeySequence.StandardKey.Paste,
                                   "Paste into the selected node, or after it")
        self.delete_action = action("delete", "Delete", self.delete_selected_entity, QKeySequence.StandardKey.Delete)
        self.toggle_action = action("eye", "Enable / Disable", self.toggle_selected, "Space",
                                    "Turn the selected node on or off")
        self.up_action = action("up", "Move Up", lambda: self.move_selected(-1), "Ctrl+Up")
        self.down_action = action("down", "Move Down", lambda: self.move_selected(1), "Ctrl+Down")

        # --- Toolbar -----------------------------------------------------------------------------
        self.toolbar = QToolBar()
        self.toolbar.setIconSize(QSize(18, 18))
        self.add_menu = build_add_menu(QMenu(self), self.add_entity_to_selection)
        self.add_button = QToolButton()
        self.add_button.setIcon(icons.icon("add"))
        self.add_button.setText("Add")
        self.add_button.setToolTip("Add a node to the selected container")
        self.add_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add_button.setMenu(self.add_menu)
        self.toolbar.addWidget(self.add_button)
        self.toolbar.addSeparator()
        for a in (self.duplicate_action, self.delete_action):
            self.toolbar.addAction(a)
        self.toolbar.addSeparator()
        for a in (self.up_action, self.down_action, self.toggle_action):
            self.toolbar.addAction(a)

        layout.addWidget(self.toolbar)
        layout.addWidget(self.tree)
        self.refresh_tree()

    # ------------------------------------------------------------------------------------------
    # Tree building
    # ------------------------------------------------------------------------------------------
    def refresh_tree(self):
        """Rebuild from the entity tree, keeping expansion and the selection."""
        expanded = set()
        for eid, item in list(self.items_map.items()):
            try:
                if item.treeWidget() and item.isExpanded():
                    expanded.add(eid)
            except RuntimeError:
                pass
        selected = self.selected_entity()
        selected_id = selected.id if selected is not None else None

        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            self.items_map = {}
            self.entity_lookup = {}
            self.add_node(self.root_entity, self.tree.invisibleRootItem())
            for eid, item in self.items_map.items():
                if eid in expanded or (self.root_entity and eid == self.root_entity.id):
                    item.setExpanded(True)
            if selected_id in self.items_map:
                self.items_map[selected_id].setSelected(True)
                self.tree.setCurrentItem(self.items_map[selected_id])
        finally:
            self.tree.blockSignals(False)
        if selected_id is not None and selected_id not in self.items_map:
            self.tree.itemSelectionChanged.emit()   # the selected node is gone
        self.update_ui_state()

    def set_root(self, root_entity):
        """Replace the root entity and refresh"""
        if root_entity is not self.root_entity:
            if self.root_entity is not None:
                try:
                    self.root_entity.structure_changed.disconnect(self.refresh_tree)
                except TypeError:
                    pass
            self.root_entity = root_entity
            self.root_entity.structure_changed.connect(self.refresh_tree)
        self.refresh_tree()

    def add_node(self, entity, parent_item):
        item = QTreeWidgetItem([entity.name])
        item.setData(0, Qt.ItemDataRole.UserRole, entity.id)
        flags = item.flags() | Qt.ItemFlag.ItemIsEditable
        item.setFlags(flags)
        self.items_map[entity.id] = item
        self.entity_lookup[entity.id] = entity

        # structure_changed bubbles up to the root, which alone triggers refresh_tree
        for signal, slot in ((entity.changed, self.on_entity_changed),
                             (entity.renamed, self.on_entity_renamed),
                             (entity.status_changed, self.on_entity_status_changed)):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass
            signal.connect(slot)

        parent_item.addChild(item)
        self.update_item_style(item, entity)
        for child in entity.get_children():
            self.add_node(child, item)

    def update_item_style(self, item, entity):
        status = icons.node_status(entity)
        self.tree.blockSignals(True)
        item.setIcon(0, icons.node_icon(entity))
        item.setForeground(0, QBrush(Qt.GlobalColor.gray) if status == "disabled" else QBrush())
        state = {"disabled": "disabled", "dirty": "regenerating"}.get(status, "up to date")
        item.setToolTip(0, f"{icons.node_description(entity)} — {state}")
        self.tree.blockSignals(False)

    def on_entity_status_changed(self, entity):
        if entity and entity.id in self.items_map:
            self.update_item_style(self.items_map[entity.id], entity)

    def on_entity_changed(self):
        entity = self.sender()
        if entity and entity.id in self.items_map:
            self.update_item_style(self.items_map[entity.id], entity)
            if entity is self.selected_entity():
                self.update_ui_state()

    def on_entity_renamed(self):
        entity = self.sender()
        if entity and entity.id in self.items_map:
            item = self.items_map[entity.id]
            if item.text(0) != entity.name:
                self.tree.blockSignals(True)
                item.setText(0, entity.name)
                self.tree.blockSignals(False)

    # ------------------------------------------------------------------------------------------
    # Selection helpers
    # ------------------------------------------------------------------------------------------
    def get_entity_from_item(self, item):
        if not item:
            return None
        return self.entity_lookup.get(item.data(0, Qt.ItemDataRole.UserRole))

    def selected_entity(self):
        items = self.tree.selectedItems()
        return self.get_entity_from_item(items[0]) if items else None

    def select_entity(self, entity):
        item = self.items_map.get(getattr(entity, "id", None))
        if item is not None:
            self.tree.clearSelection()
            item.setSelected(True)
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)

    def can_accept_child(self, parent_entity, child_type):
        """Terrain (ROOT) and Masks hold nodes; every other node is a leaf."""
        if not parent_entity:
            return False
        return parent_entity.entity_type in (EntityType.ROOT, EntityType.MASK)

    def _insert_target(self, entity, e_type):
        """(parent, row) for a new node relative to `entity`: inside a container, else after it."""
        if entity is None:
            return self.root_entity, None
        if self.can_accept_child(entity, e_type):
            return entity, None
        parent = entity._parent
        if parent is not None and self.can_accept_child(parent, e_type):
            return parent, parent.get_children().index(entity) + 1
        return None, None

    def update_ui_state(self):
        ent = self.selected_entity()
        is_root = ent is None or ent is self.root_entity
        container = ent is not None and self.can_accept_child(ent, EntityType.GENERATOR)
        parent_ok = ent is not None and ent._parent is not None
        self.add_button.setEnabled(ent is None or container or parent_ok)
        for a in (self.duplicate_action, self.copy_action, self.delete_action):
            a.setEnabled(not is_root)
        self.rename_action.setEnabled(ent is not None)
        self.toggle_action.setEnabled(not is_root)
        if ent is not None and not is_root:
            on = bool(ent.get_property("Enabled"))
            self.toggle_action.setIcon(icons.icon("eye" if on else "eye_off"))
            self.toggle_action.setText("Disable" if on else "Enable")
        siblings = ent._parent.get_children() if parent_ok else []
        idx = siblings.index(ent) if ent in siblings else -1
        self.up_action.setEnabled(idx > 0)
        self.down_action.setEnabled(0 <= idx < len(siblings) - 1)
        self.paste_action.setEnabled(self._clipboard_data() is not None)

    # ------------------------------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------------------------------
    def create_entity(self, e_type):
        if e_type == EntityType.GENERATOR:
            return GeneratorEntity("New Generator")
        elif e_type == EntityType.FILTER:
            return FilterEntity("New Filter")
        elif e_type == EntityType.MASK:
            return MaskEntity("New Mask")
        elif e_type == EntityType.ROAD:
            from src.core.road_entity import RoadNetworkEntity
            return RoadNetworkEntity("New Road Network")
        elif e_type == EntityType.FOLIAGE:
            from src.core.foliage_entity import FoliageEntity
            return FoliageEntity("New Foliage")
        elif e_type == EntityType.GROUND_COVER:
            from src.core.ground_cover_entity import GroundCoverEntity
            return GroundCoverEntity("New Ground Cover")
        elif e_type == EntityType.WATER:
            from src.core.water_entity import WaterEntity
            return WaterEntity("New Water")
        elif e_type == EntityType.ROADSIDE:
            from src.core.roadside_entity import RoadsideEntity
            return RoadsideEntity("New Roadside")
        elif e_type == EntityType.SETTLEMENT:
            from src.core.settlement_entity import SettlementEntity
            return SettlementEntity("New Settlement")
        elif e_type == EntityType.BUILDINGS:
            from src.core.buildings_entity import BuildingsEntity
            return BuildingsEntity("Buildings")
        elif e_type == EntityType.PROPS:
            from src.core.props_entity import PropsEntity
            return PropsEntity("New Props")
        elif e_type == EntityType.AMBIENCE:
            from src.core.ambience_entity import AmbienceEntity
            return AmbienceEntity("New Ambience")
        return None

    def _push_add(self, parent, entity, row=None):
        self.undo_stack.push(AddEntityCommand(parent, entity, row))
        self.select_entity(entity)

    def add_entity_to_selection(self, e_type):
        parent, row = self._insert_target(self.selected_entity(), e_type)
        if parent is None:
            return
        new_ent = self.create_entity(e_type)
        if new_ent:
            self._push_add(parent, new_ent, row)

    def safe_add(self, parent, e_type):
        new_ent = self.create_entity(e_type)
        if new_ent and self.can_accept_child(parent, e_type):
            self._push_add(parent, new_ent)

    def add_entity_descendant(self, parent, e_type):
        self.safe_add(parent, e_type)

    def rename_selected(self):
        items = self.tree.selectedItems()
        if items:
            self.tree.editItem(items[0], 0)

    def _on_item_edited(self, item, column):
        entity = self.get_entity_from_item(item)
        name = item.text(0).strip()
        if entity is None:
            return
        if name and name != entity.name:
            self.undo_stack.push(RenameEntityCommand(entity, name))
        elif item.text(0) != entity.name:
            self.tree.blockSignals(True)
            item.setText(0, entity.name)
            self.tree.blockSignals(False)

    def duplicate_selected(self):
        ent = self.selected_entity()
        if ent is None or ent is self.root_entity or ent._parent is None:
            return
        clone = SceneSerializer.clone_entity(ent)
        parent = ent._parent
        self.undo_stack.beginMacro(f"Duplicate {ent.name}")
        self._push_add(parent, clone, parent.get_children().index(ent) + 1)
        self.undo_stack.endMacro()

    def copy_selected(self):
        ent = self.selected_entity()
        if ent is None or ent is self.root_entity:
            return
        data = SceneSerializer.serialize_entity(ent)

        def mark(d, e):
            d["custom_name"] = bool(getattr(e, "_has_custom_name", True))
            for cd, ce in zip(d.get("children", []), e.get_children()):
                mark(cd, ce)

        mark(data, ent)
        text = json.dumps(data)
        mime = QMimeData()
        mime.setData(CLIPBOARD_MIME, text.encode("utf-8"))
        mime.setText(text)
        QApplication.clipboard().setMimeData(mime)
        self.update_ui_state()

    @staticmethod
    def _clipboard_data():
        cb = QApplication.clipboard()
        mime = cb.mimeData() if cb is not None else None
        if mime is None:
            return None
        if mime.hasFormat(CLIPBOARD_MIME):
            raw = bytes(mime.data(CLIPBOARD_MIME)).decode("utf-8")
        elif mime.hasText() and mime.text().lstrip().startswith("{"):
            raw = mime.text()
        else:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict) or "type" not in data or "properties" not in data or data["type"] == "ROOT":
            return None
        return data

    def paste(self):
        data = self._clipboard_data()
        if data is None:
            return
        entity = SceneSerializer.entity_from_data(data)
        if entity is None:
            return
        parent, row = self._insert_target(self.selected_entity(), entity.entity_type)
        if parent is None:
            parent, row = self.root_entity, None
        self.undo_stack.beginMacro(f"Paste {entity.name}")
        self._push_add(parent, entity, row)
        self.undo_stack.endMacro()

    def toggle_selected(self):
        ent = self.selected_entity()
        if ent is None or ent is self.root_entity:
            return
        self.undo_stack.push(PropertyChangeCommand(ent, "Enabled", not ent.get_property("Enabled"), merge=False))
        self.update_ui_state()

    def move_selected(self, step):
        ent = self.selected_entity()
        if ent is None or ent._parent is None:
            return
        siblings = ent._parent.get_children()
        idx = siblings.index(ent) + step
        if 0 <= idx < len(siblings):
            self.undo_stack.push(MoveEntityCommand(ent, ent._parent, idx))
            self.select_entity(ent)

    def delete_selected_entity(self):
        ent = self.selected_entity()
        if ent is None or ent is self.root_entity:
            return
        parent = ent._parent
        siblings = parent.get_children() if parent is not None else []
        idx = siblings.index(ent) if ent in siblings else -1
        self.undo_stack.push(RemoveEntityCommand(ent))
        # Select a neighbour so keyboard deletes can continue
        rest = parent.get_children() if parent is not None else []
        nxt = rest[min(idx, len(rest) - 1)] if rest else parent
        if nxt is not None:
            self.select_entity(nxt)

    # ------------------------------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------------------------------
    def open_context_menu(self, position):
        item = self.tree.itemAt(position)
        if item is not None and not item.isSelected():
            self.tree.clearSelection()
            item.setSelected(True)
            self.tree.setCurrentItem(item)
        entity = self.get_entity_from_item(item)
        self.update_ui_state()
        menu = QMenu(self)
        target = entity if entity is not None else self.root_entity
        add = menu.addMenu(icons.icon("add"), "Add")
        build_add_menu(add, lambda t: self._add_from_menu(target, t))
        menu.addSeparator()
        if entity is not None:
            for a in (self.rename_action, self.duplicate_action, self.copy_action):
                menu.addAction(a)
        menu.addAction(self.paste_action)
        if entity is not None and entity is not self.root_entity:
            menu.addSeparator()
            for a in (self.toggle_action, self.up_action, self.down_action):
                menu.addAction(a)
            menu.addSeparator()
            menu.addAction(self.delete_action)
        menu.exec(self.tree.viewport().mapToGlobal(position))

    def _add_from_menu(self, target, e_type):
        parent, row = self._insert_target(target, e_type)
        if parent is not None:
            ent = self.create_entity(e_type)
            if ent:
                self._push_add(parent, ent, row)

    # ------------------------------------------------------------------------------------------
    # Drag and drop (moves go through MoveEntityCommand)
    # ------------------------------------------------------------------------------------------
    def on_drag_move_event(self, event):
        if self.tree.itemAt(event.position().toPoint()) is None or not self.tree.selectedItems():
            event.ignore()
            return
        QTreeWidget.dragMoveEvent(self.tree, event)

    def on_drop_event(self, event):
        target_item = self.tree.itemAt(event.position().toPoint())
        drop_indicator = self.tree.dropIndicatorPosition()
        if not target_item:
            event.ignore()
            return
        target_ent = self.get_entity_from_item(target_item)
        source_ent = self.selected_entity()
        if not source_ent or not target_ent or source_ent is target_ent or source_ent is self.root_entity:
            event.ignore()
            return
        # No dropping a node into its own subtree
        p = target_ent
        while p is not None:
            if p is source_ent:
                event.ignore()
                return
            p = p._parent

        P = QAbstractItemView.DropIndicatorPosition
        new_parent, new_index = None, -1
        if drop_indicator == P.OnItem:
            if not self.can_accept_child(target_ent, source_ent.entity_type):
                event.ignore()
                return
            new_parent, new_index = target_ent, len(target_ent.get_children())
        elif drop_indicator in (P.AboveItem, P.BelowItem):
            new_parent = target_ent._parent
            if new_parent is None:
                event.ignore()
                return
            new_index = new_parent.get_children().index(target_ent) + (drop_indicator == P.BelowItem)
            if source_ent._parent is new_parent and new_parent.get_children().index(source_ent) < new_index:
                new_index -= 1   # removing the source first shifts the later rows up
        elif drop_indicator == P.OnViewport:
            new_parent, new_index = self.root_entity, len(self.root_entity.get_children())

        if new_parent and self.can_accept_child(new_parent, source_ent.entity_type):
            self.undo_stack.push(MoveEntityCommand(source_ent, new_parent, new_index))
            self.select_entity(source_ent)
            event.accept()
        else:
            event.ignore()
