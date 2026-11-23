"""
The Ground Cover node's layer list in the Inspector: add, duplicate, delete, rename (double-click),
reorder (drag or the arrows), enable (checkbox), and isolate a layer for debugging (Solo: only its
painted pixels, or its own weight field). Shown top layer first, like an image editor's layers;
the node paints bottom to top. Selecting a layer shows its settings below.
"""
from PyQt6.QtCore import Qt, QTimer, QSize
from PyQt6.QtGui import QColor, QPixmap, QIcon
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                             QToolButton, QVBoxLayout, QWidget)

from src.core.commands import EditGroundLayersCommand, PropertyChangeCommand
from src.core.ground_cover_entity import PREVIEW_MODES
from src.ui import icons

ROW_ID = Qt.ItemDataRole.UserRole


def _swatch(color):
    pm = QPixmap(14, 14)
    pm.fill(QColor(color) if QColor(color).isValid() else QColor("#808080"))
    return QIcon(pm)


class GroundLayerList(QWidget):
    def __init__(self, inspector, entity, editor_window=None, parent=None):
        super().__init__(parent)
        self.inspector = inspector
        self.entity = entity
        self.editor = editor_window
        self._filling = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 6)
        lay.setSpacing(3)
        title = QLabel("Layers")
        title.setObjectName("hint")
        lay.addWidget(title)

        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                                  QAbstractItemView.EditTrigger.EditKeyPressed)
        self.list.setIconSize(QSize(14, 14))
        self.list.currentItemChanged.connect(self._selected)
        self.list.itemChanged.connect(self._item_changed)
        self.list.model().rowsMoved.connect(lambda *_a: QTimer.singleShot(0, self._dropped))
        lay.addWidget(self.list)

        row = QHBoxLayout()
        row.setSpacing(2)

        def tool(glyph, tip, slot):
            b = QToolButton()
            b.setIcon(icons.icon(glyph))
            b.setToolTip(tip)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        tool("add", "Add a layer above the selected one", self.add)
        tool("duplicate", "Duplicate the selected layer", self.duplicate)
        self.delete_btn = tool("delete", "Delete the selected layer", self.delete)
        tool("up", "Move up (paints later, over the layers below)", lambda: self.move(1))
        tool("down", "Move down", lambda: self.move(-1))
        row.addStretch()
        self.solo = QToolButton()
        self.solo.setCheckable(True)
        self.solo.setIcon(icons.icon("eye"))
        self.solo.setText("Solo")
        self.solo.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.solo.setToolTip("Isolate the selected layer in the viewports (debug view; changes nothing)")
        self.solo.toggled.connect(self._solo_changed)
        row.addWidget(self.solo)
        self.mode = QComboBox()
        self.mode.addItems(list(PREVIEW_MODES))
        self.mode.setToolTip("Painted: where the layer is painted (others dark grey, unpainted black).\n"
                             "Weight: the layer's own filters alone (white = full weight), before the layers "
                             "above paint over it.")
        self.mode.currentTextChanged.connect(lambda _t: self._solo_changed(self.solo.isChecked()))
        row.addWidget(self.mode)
        lay.addLayout(row)

        solo = self._solo_state()
        if solo is not None:
            self.solo.blockSignals(True)
            self.solo.setChecked(True)
            self.solo.blockSignals(False)
            self.mode.blockSignals(True)
            self.mode.setCurrentText(solo[1])
            self.mode.blockSignals(False)
        self.fill()

    # -- list -----------------------------------------------------------------------------------
    def fill(self):
        ent = self.entity
        self._filling = True
        self.list.clear()
        current = None
        for rec in reversed(ent.layers):      # top layer first
            lid = rec["id"]
            item = QListWidgetItem(_swatch(ent.get_property(ent.layer_prop(lid, "Preview Color"))), rec["name"])
            item.setData(ROW_ID, lid)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsUserCheckable |
                          Qt.ItemFlag.ItemIsDragEnabled)
            item.setCheckState(Qt.CheckState.Checked if ent.get_property(ent.layer_prop(lid, "Enabled"))
                               else Qt.CheckState.Unchecked)
            item.setToolTip(f"{rec['name']}: {ent.get_property(ent.layer_prop(lid, 'Material'))}")
            self.list.addItem(item)
            if lid == ent.selected_layer:
                current = item
        if current is not None:
            self.list.setCurrentItem(current)
        rows = max(len(ent.layers), 1)
        self.list.setFixedHeight(min(rows, 8) * 22 + 6)
        self.delete_btn.setEnabled(len(ent.layers) > 1)
        self._filling = False

    def selected_id(self):
        item = self.list.currentItem()
        return item.data(ROW_ID) if item is not None else self.entity.selected_layer

    def _selected(self, item, _prev):
        if self._filling or item is None:
            return
        lid = item.data(ROW_ID)
        if lid != self.entity.selected_layer:
            self.entity.selected_layer = lid
            if self._solo_state() is not None:
                self._solo_changed(True)
            QTimer.singleShot(0, self.inspector.build_ui)   # rebuilds this widget too: not from its own slot

    def _item_changed(self, item):
        if self._filling:
            return
        ent, lid = self.entity, item.data(ROW_ID)
        rec = ent.layer_record(lid)
        if rec is None:
            return
        on = item.checkState() == Qt.CheckState.Checked
        key = ent.layer_prop(lid, "Enabled")
        if on != bool(ent.get_property(key)):
            self.inspector.undo_stack.push(PropertyChangeCommand(ent, key, on, merge=False))
        name = item.text().strip()
        if name and name != rec["name"]:
            self._structural(f"Rename Layer to {name}", lambda: ent.rename_layer(lid, name), affects_output=False)

    def _dropped(self):
        """After a drag in the list: the new top-first order becomes the paint order."""
        if self._filling:
            return
        order = [self.list.item(i).data(ROW_ID) for i in range(self.list.count())][::-1]
        if order == self.entity.layer_ids():
            return

        def apply():
            recs = {r["id"]: r for r in self.entity.layers}
            self.entity.layers = [recs[i] for i in order]
        self._structural("Move Layer", apply)

    # -- edits ----------------------------------------------------------------------------------
    def _structural(self, label, fn, affects_output=True):
        ent = self.entity
        old = ent.layers_snapshot()
        fn()
        new = ent.layers_snapshot()
        ent.restore_layers(old, notify=False)
        self.inspector.undo_stack.push(EditGroundLayersCommand(ent, old, new, label, affects_output))

    def add(self):
        ent = self.entity
        pos = ent.layer_position(self.selected_id())
        self._structural("Add Layer", lambda: ent.add_layer(position=None if pos is None else pos + 1))

    def duplicate(self):
        lid = self.selected_id()
        if lid is not None:
            self._structural("Duplicate Layer", lambda: self.entity.duplicate_layer(lid))

    def delete(self):
        lid = self.selected_id()
        if lid is not None and len(self.entity.layers) > 1:
            self._structural("Delete Layer", lambda: self.entity.remove_layer(lid))

    def move(self, step):
        ent, lid = self.entity, self.selected_id()
        pos = ent.layer_position(lid)
        if pos is None or not 0 <= pos + step < len(ent.layers):
            return
        self._structural("Move Layer", lambda: ent.move_layer(lid, pos + step))

    # -- isolate --------------------------------------------------------------------------------
    def _solo_state(self):
        if self.editor is None:
            return None
        return getattr(self.editor, "ground_solo", {}).get(self.entity.id)

    def _solo_changed(self, on):
        if self.editor is None or not hasattr(self.editor, "ground_solo"):
            return
        if on and self.selected_id() is not None:
            self.editor.ground_solo[self.entity.id] = (self.selected_id(), self.mode.currentText())
        else:
            self.editor.ground_solo.pop(self.entity.id, None)
        if hasattr(self.editor, "schedule_mask_view"):
            self.editor.schedule_mask_view()
