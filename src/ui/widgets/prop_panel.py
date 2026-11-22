"""Inspector panel for the object selected in a Props node's edit mode (asset, position, yaw, scale, height).

Dragging a value previews it live (like the gizmo: nothing regenerates) and commits one undo step on
release; typing a value commits it at once.
"""
from PyQt6.QtWidgets import QWidget, QFormLayout, QHBoxLayout, QPushButton, QLabel

from src.ui import icons
from src.ui.widgets.value_field import ValueField


class PropPanel(QWidget):
    # (key, label, min, max, step, decimals); "x" / "y" are the BeamNG-frame position (editor x / z)
    FIELDS = [("x", "X (east)", -100000.0, 100000.0, 0.1, 2), ("y", "Y (north)", -100000.0, 100000.0, 0.1, 2),
              ("z_offset", "Height Offset", -50.0, 50.0, 0.1, 2), ("yaw", "Yaw (deg)", -180.0, 180.0, 1.0, 1),
              ("scale", "Scale", 0.05, 20.0, 0.05, 2)]

    def __init__(self, editor, asset_service=None, parent=None):
        super().__init__(parent)
        self.editor = editor
        form = QFormLayout(self)
        form.setContentsMargins(0, 4, 0, 4)
        self.title = QLabel()
        self.title.setObjectName("title")
        form.addRow(self.title)
        self.asset = None
        if asset_service is not None:
            from src.ui.widgets.resource_field import ResourceField
            self.asset = ResourceField(asset_service, "lot|prefab|shape|forest_item", False, "")
            self.asset.valueEdited.connect(lambda v: self.editor.set_selected_value("asset", str(v).strip()))
            form.addRow("Asset", self.asset)
        self.spins = {}
        self._dragging = False
        for key, label, lo, hi, step, dec in self.FIELDS:
            sp = ValueField(0.0, lo, hi, is_float=True, decimals=dec, step=step)
            sp.valueChanged.connect(lambda v, k=key: self._changed(k, float(v)))
            sp.dragStarted.connect(self._drag_start)
            sp.dragFinished.connect(self._drag_end)
            self.spins[key] = sp
            form.addRow(label, sp)
        row = QHBoxLayout()
        use = QPushButton(icons.icon("paste"), "Use Node Asset")
        use.setToolTip("Give the selected object the node's Asset")
        use.clicked.connect(lambda: self.editor.set_selected_value(
            "asset", str(self.editor.entity.get_property("Asset")).strip()))
        delete = QPushButton(icons.icon("delete"), "Delete")
        delete.clicked.connect(self.editor.delete_selected)
        row.addWidget(use)
        row.addWidget(delete)
        form.addRow(row)
        self._entity = editor.entity
        if self._entity is not None:
            self._entity.changed.connect(self.refresh)     # undo / redo of the selected object's values
        self.destroyed.connect(self._disconnect)
        self.refresh()

    def _disconnect(self, *_a):
        try:
            if self._entity is not None:
                self._entity.changed.disconnect(self.refresh)
        except (TypeError, RuntimeError):
            pass

    def _drag_start(self):
        self._dragging = self.editor.begin_value_drag()

    def _drag_end(self):
        if self._dragging:
            self._dragging = False
            self.editor.end_drag()

    def _changed(self, key, v):
        prop = self.editor.selected_prop()
        if prop is None:
            return
        if key in ("x", "y"):
            pos = list(prop["pos"])
            pos[0 if key == "x" else 1] = v
            key, v = "pos", [float(pos[0]), float(pos[1])]
        if self._dragging:
            self.editor.set_live_value(key, v)
        else:
            self.editor.set_selected_value(key, v)

    def refresh(self):
        try:
            prop = self.editor.selected_prop()
        except RuntimeError:
            return
        self.setVisible(prop is not None)
        if prop is None:
            return
        self.title.setText(f"Selected object {self.editor.selected + 1}")
        if self.asset is not None and self.asset.text() != prop["asset"]:
            self.asset.setText(prop["asset"])
        values = {"x": prop["pos"][0], "y": prop["pos"][1]}
        for key, sp in self.spins.items():
            sp.blockSignals(True)
            sp.setValue(float(values.get(key, prop.get(key, 1.0 if key == "scale" else 0.0))))
            sp.blockSignals(False)
