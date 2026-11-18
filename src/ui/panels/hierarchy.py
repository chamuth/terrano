from PyQt6.QtWidgets import (QTreeWidget, QTreeWidgetItem, QMenu, QWidget, QVBoxLayout, 
                             QToolBar, QAbstractItemView)
from PyQt6.QtGui import QAction, QIcon, QBrush, QShortcut, QKeySequence, QPixmap, QPainter, QColor
from PyQt6.QtCore import Qt, QSize
from src.core.scene import TerrainEntity, FilterEntity, MaskEntity, GeneratorEntity, EntityType
from src.core.commands import AddEntityCommand, RemoveEntityCommand, MoveEntityCommand, RenameEntityCommand, PropertyChangeCommand
import os

class HierarchyPanel(QWidget):
    def __init__(self, root_entity, undo_stack, parent=None):
        super().__init__(parent)
        self.root_entity = root_entity
        self.undo_stack = undo_stack
        self.items_map = {} # Map Entity.id -> Item
        self.id_map = {} # Map Item -> Entity.id (Reverse lookup helper, or store in UserRole as string)
        self.entity_lookup = {} # Map Entity.id -> Entity Object (for retrieval)
        
        # Auto-refresh on structure change (Undo/Redo support)
        self.root_entity.structure_changed.connect(self.refresh_tree)

        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(0)
        
        # Toolbar
        self.toolbar = QToolBar()
        self.toolbar.setIconSize(QSize(20, 20))
        self.toolbar.setStyleSheet("""
            QToolBar {
                border: none;
                background: transparent;
            }
            QToolButton {
                background: transparent;
                border: 1px solid transparent;
                padding: 2px;
            }
            QToolButton:hover {
                background-color: #404040;
                border: 1px solid #505050;
            }
            QToolButton:pressed {
                background-color: #252525;
            }
            QToolButton:disabled {
                opacity: 0.05;
            }
        """)
        
        self.layout.addWidget(self.toolbar)
        
        assets_dir = os.path.join(os.getcwd(), "assets")
        
        # Generator
        gen_icon = QIcon(os.path.join(assets_dir, "new-generator.png"))
        self.add_gen_action = self.toolbar.addAction(gen_icon, "")
        self.add_gen_action.setToolTip("Add Generator")
        self.add_gen_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.GENERATOR))
        
        # Filter
        filter_icon = QIcon(os.path.join(assets_dir, "new-filter.png"))
        self.add_filter_action = self.toolbar.addAction(filter_icon, "")
        self.add_filter_action.setToolTip("Add Filter")
        self.add_filter_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.FILTER))
        
        # Mask
        mask_icon = QIcon(os.path.join(assets_dir, "new-mask.png"))
        self.add_mask_action = self.toolbar.addAction(mask_icon, "")
        self.add_mask_action.setToolTip("Add Mask")
        self.add_mask_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.MASK))
        
        # Road Network (no asset: painted icon)
        self.add_road_action = self.toolbar.addAction(self._road_icon(), "")
        self.add_road_action.setToolTip("Add Road Network")
        self.add_road_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.ROAD))

        # Foliage (no asset: painted icon)
        self.add_foliage_action = self.toolbar.addAction(self._foliage_icon(), "")
        self.add_foliage_action.setToolTip("Add Foliage")
        self.add_foliage_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.FOLIAGE))

        # Ground Cover (no asset: painted icon)
        self.add_ground_action = self.toolbar.addAction(self._ground_icon(), "")
        self.add_ground_action.setToolTip("Add Ground Cover")
        self.add_ground_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.GROUND_COVER))

        # Water (no asset: painted icon)
        self.add_water_action = self.toolbar.addAction(self._water_icon(), "")
        self.add_water_action.setToolTip("Add Water (place before Road Networks)")
        self.add_water_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.WATER))

        # Roadside objects (no asset: painted icon)
        self.add_roadside_action = self.toolbar.addAction(self._roadside_icon(), "")
        self.add_roadside_action.setToolTip("Add Roadside Objects (place after Road Networks)")
        self.add_roadside_action.triggered.connect(lambda: self.add_entity_to_selection(EntityType.ROADSIDE))
        
        # Tree
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Hierarchy")
        self.tree.itemClicked.connect(self.on_item_clicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.open_context_menu)
        
        # Drag & Drop Support
        self.tree.setDragEnabled(True)
        self.tree.setAcceptDrops(True)
        # We handle move logic manually via Commands. 
        # using DragDropMode.InternalMove makes QTreeWidget try to handle it too, which confuses things.
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        
        # Override dropEvent and dragMoveEvent
        self.tree.dropEvent = self.on_drop_event
        self.tree.dragMoveEvent = self.on_drag_move_event
        
        self.layout.addWidget(self.tree)
        self.setLayout(self.layout)
        
        # Delete Shortcut
        self.del_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.tree)
        self.del_shortcut.activated.connect(self.delete_selected_entity)
        
        self.refresh_tree()
        
    def refresh_tree(self):
        # Save expanded state
        expanded_ids = set()
        if hasattr(self, 'items_map'):
             for eid, item in list(self.items_map.items()):
                 try:
                     # Check validity before access
                     if item.treeWidget() and item.isExpanded():
                         expanded_ids.add(eid)
                 except RuntimeError:
                     pass

        self.tree.clear()
        self.items_map = {} 
        self.entity_lookup = {}
        
        self.add_node(self.root_entity, self.tree.invisibleRootItem())
        
        # Restore expansion
        for eid, item in self.items_map.items():
            if eid in expanded_ids:
                item.setExpanded(True)
            elif self.root_entity and eid == self.root_entity.id:
                item.setExpanded(True)
                
        # Update UI state (toolbar)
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
            # Only the root drives refresh_tree (structure changes bubble up to it)
            self.root_entity.structure_changed.connect(self.refresh_tree)
        self.refresh_tree()

    def add_node(self, entity, parent_item):
        item = QTreeWidgetItem([entity.name])
        # STORE ID STRING INSTEAD OF OBJECT to fix QVariant warning
        item.setData(0, Qt.ItemDataRole.UserRole, entity.id)
        
        # Register
        self.items_map[entity.id] = item
        self.entity_lookup[entity.id] = entity
        
        # Connect to changes
        # structure_changed is NOT connected per entity: it bubbles up to the root, which
        # alone triggers refresh_tree (connecting every level rebuilt the tree once per level).
        for signal, slot in ((entity.changed, self.on_entity_changed),
                             (entity.renamed, self.on_entity_renamed),
                             (entity.status_changed, self.on_entity_status_changed)):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass  # wasn't connected yet
            signal.connect(slot)
        
        parent_item.addChild(item)
        
        # Apply initial visual state
        self.update_item_style(item, entity)
        
        for child in entity.get_children():
            self.add_node(child, item)

    def update_item_style(self, item, entity):
        is_enabled = entity.get_property("Enabled")
        
        # Status Icon
        item.setIcon(0, self.get_status_icon(entity.is_dirty))
        
        if is_enabled:
            # Default color (None resets to theme default)
            item.setForeground(0, QBrush()) 
        else:
            # Grayed out
            item.setForeground(0, QBrush(Qt.GlobalColor.gray))

    def get_status_icon(self, is_dirty):
        pixmap = QPixmap(10, 10)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        color = QColor("yellow") if is_dirty else QColor("#00FF00") # Bright Green
        painter.setBrush(QBrush(color))
        painter.setPen(Qt.PenStyle.NoPen)
        # Draw small circle
        painter.drawEllipse(1, 1, 8, 8)
        painter.end()
        return QIcon(pixmap)

    def on_entity_status_changed(self, entity):
        if not entity: return
        
        if entity.id in self.items_map:
            item = self.items_map[entity.id]
            self.update_item_style(item, entity)

    def get_entity_from_item(self, item):
        if not item: return None
        eid = item.data(0, Qt.ItemDataRole.UserRole)
        return self.entity_lookup.get(eid)

    def on_item_clicked(self, item, column):
        entity = self.get_entity_from_item(item)
        self.update_ui_state()
        pass

    def on_entity_changed(self):
        """Called when properties change (enabled/params)"""
        entity = self.sender()
        if not entity: return
        
        if entity.id in self.items_map:
            item = self.items_map[entity.id]
            # Update Style (Enabled/Disabled)
            self.update_item_style(item, entity)
            
    def on_entity_renamed(self):
        """Called when name changes"""
        entity = self.sender()
        if not entity: return
        
        if entity.id in self.items_map:
            item = self.items_map[entity.id]
            # Update Text
            if item.text(0) != entity.name:
                item.setText(0, entity.name)

    def can_accept_child(self, parent_entity, child_type):
        """
        Constraints:
        - Terrain (ROOT) -> [Generator, Filter, Mask]
        - Mask -> [Generator, Filter, Mask]
        - Generator -> []
        - Filter -> []
        child_type: EntityType
        """
        if not parent_entity:
            return False
            
        pt = parent_entity.entity_type
        
        # Leaves
        if pt in (EntityType.GENERATOR, EntityType.FILTER, EntityType.ROAD, EntityType.FOLIAGE,
                  EntityType.GROUND_COVER, EntityType.WATER, EntityType.ROADSIDE):
            return False
            
        # Containers
        if pt == EntityType.ROOT or pt == EntityType.MASK:
            return True
            
        return False

    def on_drag_move_event(self, event):
        # Validate drop target
        # QTreeWidget logic tries to put it 'on', 'above', 'below'
        # We only really care about reparenting ('on').
        # If 'above'/'below', the parent is the target's parent.
        
        item = self.tree.itemAt(event.position().toPoint())
        if not item:
            event.ignore()
            return
            
        target_entity = self.get_entity_from_item(item)
        
        # Get source item (single selection)
        sel = self.tree.selectedItems()
        if not sel:
            event.ignore()
            return
            
        source_entity = self.get_entity_from_item(sel[0])
        
        # We need to know IF strict internal move logic considers this "re-parenting" (ON) or Reordering (Above/Below)
        # Visual cues in QTreeWidget are obscure to code access.
        # But generally:
        # If dropping ON a Generator/Filter -> Invalid (unless reordering siblings, but QTreeWidget might interpret ON as add child)
        # To simplify: We just allow QTreeWidget default, but then on DROP we check.
        # However, improved UX is to reject drag if hovering invalid parent.
        
        # Let's rely on QTreeWidget default mostly but verify logic:
        # If target can't accept children, we should ideally NOT highlight "ON" action.
        # But we can't easily detect the drop action type (On/Above/Below) in pure PyQt without complex calculations.
        
        # Compromise: Allow drag, but in dropEvent we validate.
        QTreeWidget.dragMoveEvent(self.tree, event)

    def on_drop_event(self, event):
        # Validate drop target
        # QTreeWidget drop behavior is complex. We want to intercept it and use our Command.
        
        # 1. Determine Target and Action
        # This is tricky because QTreeWidget handles the drop internally if we call super().
        # If we don't call super(), we have to calculate everything.
        
        # Strategy: Let QTreeWidget do the move VISUALLY? No, that bypasses Undo stack.
        # We must ignore super().dropEvent and calculate intent.
        
        target_item = self.tree.itemAt(event.position().toPoint())
        drop_indicator = self.tree.dropIndicatorPosition() 
        # OnItem, AboveItem, BelowItem, OnViewport
        
        if not target_item:
            event.ignore()
            return

        target_ent = self.get_entity_from_item(target_item)
        
        # Get Source
        source_items = self.tree.selectedItems()
        if not source_items: return
        source_ent = self.get_entity_from_item(source_items[0])
        
        if not source_ent or not target_ent: return
        if source_ent == target_ent: return
        
        new_parent = None
        new_index = -1 # Append
        
        if drop_indicator == QAbstractItemView.DropIndicatorPosition.OnItem:
            # Reparenting to Target
            if self.can_accept_child(target_ent, source_ent.entity_type):
                new_parent = target_ent
                new_index = len(target_ent.get_children())
            else:
                event.ignore()
                return
                
        elif drop_indicator == QAbstractItemView.DropIndicatorPosition.AboveItem:
            # Sibling - Insert Before
            new_parent = target_ent._parent
            if new_parent:
                try:
                    idx = new_parent.get_children().index(target_ent)
                    new_index = idx
                except:
                    new_index = 0
            else:
                 # Reordering roots? Not supported yet as root is fixed
                 event.ignore()
                 return
                 
        elif drop_indicator == QAbstractItemView.DropIndicatorPosition.BelowItem:
            # Sibling - Insert After
            new_parent = target_ent._parent
            if new_parent:
                 try:
                    idx = new_parent.get_children().index(target_ent)
                    new_index = idx + 1
                 except:
                    new_index = -1
            else:
                 event.ignore()
                 return
                 
        elif drop_indicator == QAbstractItemView.DropIndicatorPosition.OnViewport:
             # Reparent to Root?
             # If source is not already root child
             new_parent = self.root_entity
             new_index = len(self.root_entity.get_children())

        # Final Validation
        if new_parent and self.can_accept_child(new_parent, source_ent.entity_type):
             # Execute Command
             cmd = MoveEntityCommand(source_ent, new_parent, new_index)
             self.undo_stack.push(cmd)
             # Tree refresh happens via signal
             event.accept()
        else:
             event.ignore()

    def sync_hierarchy_from_visuals(self):
        # Rebuild hierarchy from visual tree
        # AND check constraints. Returns False if invalid.
        
        root_item = self.tree.invisibleRootItem()
        # The root item itself corresponds to... nothing? No, invisible root contains our Root Entity item.
        # Wait, simple add_node logic adds root_entity to invisibleRoot.
        # So invisibleRoot has 1 child: Terrain.
        
        if root_item.childCount() != 1:
            # User dragged Terrain to be a child of something? or deleted it?
            return False
            
        terrain_item = root_item.child(0)
        terrain_ent = self.get_entity_from_item(terrain_item)
        
        if not terrain_ent or terrain_ent.entity_type != EntityType.ROOT:
            return False
            
        return self._sync_recursive(terrain_item, terrain_ent)
        
    def _sync_recursive(self, parent_item, parent_entity):
        # 1. Clear children
        new_children = []
        
        count = parent_item.childCount()
        for i in range(count):
            child_item = parent_item.child(i)
            child_entity = self.get_entity_from_item(child_item)
            
            if not child_entity: return False
            
            # Constraint Check
            if not self.can_accept_child(parent_entity, child_entity.entity_type):
                return False
                
            child_entity._parent = parent_entity
            new_children.append(child_entity)
            
            # Recurse
            if not self._sync_recursive(child_item, child_entity):
                return False
                
        parent_entity._children = new_children
        return True

    def update_ui_state(self):
        # Enable/Disable toolbar based on selection
        items = self.tree.selectedItems()
        if not items:
            self.add_gen_action.setEnabled(False)
            self.add_filter_action.setEnabled(False)
            self.add_mask_action.setEnabled(False)
            self.add_road_action.setEnabled(False)
            self.add_foliage_action.setEnabled(False)
            self.add_ground_action.setEnabled(False)
            self.add_water_action.setEnabled(False)
            self.add_roadside_action.setEnabled(False)
            return
            
        ent = self.get_entity_from_item(items[0])
        # Can we add to this entity?
        # Check if it can accept Generic (Generator/Filter/Mask)
        # Since all our leaves (Gen/Filter) accept NOTHING, we disable all.
        
        can_add = self.can_accept_child(ent, EntityType.GENERATOR) # Generator is representative
        
        self.add_gen_action.setEnabled(can_add)
        self.add_filter_action.setEnabled(can_add)
        self.add_mask_action.setEnabled(can_add)
        self.add_road_action.setEnabled(can_add)
        self.add_foliage_action.setEnabled(can_add)
        self.add_ground_action.setEnabled(can_add)
        self.add_water_action.setEnabled(can_add)
        self.add_roadside_action.setEnabled(can_add)

    def add_entity_to_selection(self, e_type):
        items = self.tree.selectedItems()
        parent = self.root_entity
        if items:
            sel_ent = self.get_entity_from_item(items[0])
            if self.can_accept_child(sel_ent, e_type):
                parent = sel_ent
            else:
                # If selected is leaf, maybe add to its parent? (Sibling)
                # UX Choice: "Insert After" behavior?
                # For now, strict: Only add if container selected, OR fall back to Root.
                if self.can_accept_child(sel_ent._parent, e_type):
                   parent = sel_ent._parent
        
        # Final safety
        if not self.can_accept_child(parent, e_type):
            return
            
        new_ent = self.create_entity(e_type)
        if new_ent:
            # PUSH TO UNDO STACK
            cmd = AddEntityCommand(parent, new_ent)
            self.undo_stack.push(cmd)
            # The command execution will trigger structure_changed -> main window update
            # We also listen to structure_changed? No, the tree refresh usually happens manually
            # But the Command's signal emission should ideally trigger refresh.
            # Currently HierarchyPanel.refresh_tree is called explicitly.
            # BETTER: Connect structure_changed to refresh_tree permanently?
            # For now: We manually refresh here or let the command do it?
            # Command emits signal. Signal handled in EditorWindow -> calls schedule_update.
            # Does schedule_update refresh tree? No.
            # We should probably force refresh here or connect it.
            # But wait! If we undo, how do we refresh?
            # The signal must drive the refresh.
            self.refresh_tree()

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
        return None

    @staticmethod
    def _road_icon(size=32):
        """Toolbar icon for road networks (there is no asset): a curved road with a dashed centre line."""
        from PyQt6.QtGui import QPixmap, QPainter, QPen, QColor, QPainterPath
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.moveTo(size * 0.15, size * 0.9)
        path.cubicTo(size * 0.2, size * 0.45, size * 0.8, size * 0.6, size * 0.85, size * 0.1)
        painter.setPen(QPen(QColor("#c8c8c8"), size * 0.28))
        painter.drawPath(path)
        dash = QPen(QColor("#f0b429"), size * 0.06)
        dash.setDashPattern([2.0, 2.0])
        painter.setPen(dash)
        painter.drawPath(path)
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _foliage_icon(size=32):
        """Toolbar icon for foliage (there is no asset): two conifers."""
        from PyQt6.QtGui import QPixmap, QPainter, QColor, QPolygonF
        from PyQt6.QtCore import QPointF
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for cx, top, w, color in ((0.35, 0.08, 0.5, "#3f8f46"), (0.7, 0.3, 0.4, "#6cbf5a")):
            painter.setBrush(QColor("#7a5230"))
            painter.drawRect(int(size * (cx - 0.04)), int(size * 0.8), int(size * 0.08), int(size * 0.15))
            painter.setBrush(QColor(color))
            painter.drawPolygon(QPolygonF([QPointF(size * cx, size * top),
                                           QPointF(size * (cx - w / 2), size * 0.84),
                                           QPointF(size * (cx + w / 2), size * 0.84)]))
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _ground_icon(size=32):
        """Toolbar icon for ground cover (there is no asset): grass blades on a soil strip."""
        from PyQt6.QtGui import QPixmap, QPainter, QPen, QColor
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#8a6a44"))
        painter.drawRect(int(size * 0.08), int(size * 0.74), int(size * 0.84), int(size * 0.16))
        for i, (x, h, c) in enumerate(((0.2, 0.45, "#6cbf5a"), (0.35, 0.6, "#3f8f46"), (0.5, 0.5, "#8db35a"),
                                       (0.65, 0.62, "#3f8f46"), (0.8, 0.42, "#6cbf5a"))):
            painter.setPen(QPen(QColor(c), size * 0.08))
            lean = -0.06 if i % 2 else 0.06
            painter.drawLine(int(size * x), int(size * 0.76), int(size * (x + lean)), int(size * (0.76 - h)))
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _water_icon(size=32):
        """Toolbar icon for water (there is no asset): a drop above waves."""
        from PyQt6.QtGui import QPixmap, QPainter, QPen, QColor, QPainterPath
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#3d8fe0"))
        drop = QPainterPath()
        drop.moveTo(size * 0.5, size * 0.06)
        drop.cubicTo(size * 0.62, size * 0.25, size * 0.75, size * 0.38, size * 0.75, size * 0.5)
        drop.cubicTo(size * 0.75, size * 0.66, size * 0.25, size * 0.66, size * 0.25, size * 0.5)
        drop.cubicTo(size * 0.25, size * 0.38, size * 0.38, size * 0.25, size * 0.5, size * 0.06)
        painter.drawPath(drop)
        painter.setPen(QPen(QColor("#7fc0ff"), size * 0.07))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for y in (0.76, 0.9):
            wave = QPainterPath()
            wave.moveTo(size * 0.08, size * y)
            wave.cubicTo(size * 0.3, size * (y - 0.08), size * 0.4, size * (y + 0.08), size * 0.5, size * y)
            wave.cubicTo(size * 0.6, size * (y - 0.08), size * 0.7, size * (y + 0.08), size * 0.92, size * y)
            painter.drawPath(wave)
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _roadside_icon(size=32):
        """Toolbar icon for roadside objects (there is no asset): a warning sign and a guardrail."""
        from PyQt6.QtGui import QPixmap, QPainter, QPen, QColor, QPolygonF
        from PyQt6.QtCore import QPointF
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#9a9a9a"), size * 0.07))
        painter.drawLine(int(size * 0.5), int(size * 0.45), int(size * 0.5), int(size * 0.75))
        painter.setPen(QPen(QColor("#202020"), size * 0.04))
        painter.setBrush(QColor("#f0b429"))
        painter.drawPolygon(QPolygonF([QPointF(size * 0.5, size * 0.05), QPointF(size * 0.2, size * 0.5),
                                       QPointF(size * 0.8, size * 0.5)]))
        painter.setPen(QPen(QColor("#d0d0d8"), size * 0.09))
        painter.drawLine(int(size * 0.05), int(size * 0.8), int(size * 0.95), int(size * 0.8))
        painter.setPen(QPen(QColor("#8a8a90"), size * 0.06))
        for x in (0.15, 0.5, 0.85):
            painter.drawLine(int(size * x), int(size * 0.8), int(size * x), int(size * 0.96))
        painter.end()
        return QIcon(pixmap)

    def open_context_menu(self, position):
        item = self.tree.itemAt(position)
        if not item:
            return
            
        entity = self.get_entity_from_item(item)
        if not entity: return
        
        menu = QMenu()
        
        # Add actions only if valid
        if self.can_accept_child(entity, EntityType.GENERATOR):
            menu.addAction("Add Generator", lambda: self.safe_add(entity, EntityType.GENERATOR))
            menu.addAction("Add Filter", lambda: self.safe_add(entity, EntityType.FILTER))
            menu.addAction("Add Mask", lambda: self.safe_add(entity, EntityType.MASK))
            menu.addAction("Add Road Network", lambda: self.safe_add(entity, EntityType.ROAD))
            menu.addAction("Add Foliage", lambda: self.safe_add(entity, EntityType.FOLIAGE))
            menu.addAction("Add Ground Cover", lambda: self.safe_add(entity, EntityType.GROUND_COVER))
            menu.addAction("Add Water", lambda: self.safe_add(entity, EntityType.WATER))
            menu.addAction("Add Roadside Objects", lambda: self.safe_add(entity, EntityType.ROADSIDE))
            menu.addSeparator()
            
        # Toggle Enable
        is_enabled = entity.get_property("Enabled")
        toggle_text = "Disable" if is_enabled else "Enable"
        toggle_action = menu.addAction(toggle_text)
        
        menu.addSeparator()
        del_action = menu.addAction("Delete")
        
        action = menu.exec(self.tree.viewport().mapToGlobal(position))
        
        if action == toggle_action:
            new_state = not is_enabled
            cmd = PropertyChangeCommand(entity, "Enabled", new_state)
            self.undo_stack.push(cmd)
            # Visual update handled by on_entity_changed signal which PropertyChangeCommand triggers via set_property
        
        elif action == del_action:
            if entity != self.root_entity:
                cmd = RemoveEntityCommand(entity)
                self.undo_stack.push(cmd)
                self.refresh_tree()

    def safe_add(self, parent, e_type):
        new_ent = self.create_entity(e_type)
        if new_ent:
            cmd = AddEntityCommand(parent, new_ent)
            self.undo_stack.push(cmd)
            # self.refresh_tree() - Handled by signal

    def add_entity_descendant(self, parent, e_type):
        self.safe_add(parent, e_type)

    def delete_selected_entity(self):
        items = self.tree.selectedItems()
        if not items: return
        
        item = items[0]
        entity = self.get_entity_from_item(item)
        
        if entity and entity != self.root_entity:
            # Confirm deletion? Or just undoable?
            # Undoable is usually fine without confirm for simple entities
            cmd = RemoveEntityCommand(entity)
            self.undo_stack.push(cmd)
            # Structure change signal will refresh tree via connection -> No, refresh_tree needs to be called
            # OR parent structure_changed signal connected to refresh_tree
            # root_entity.structure_changed is connect to refresh_tree in Init.
            # RemoveEntityCommand affects parent structure.
            # So it should be fine.  
            
            # Explicit refresh to be safe or if signal missing
            # self.refresh_tree()


