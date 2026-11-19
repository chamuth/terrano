"""Inspector panel for the object selected in a Props node's edit mode (asset, yaw, scale, height)."""
from PyQt6.QtWidgets import QWidget, QFormLayout, QDoubleSpinBox, QHBoxLayout, QPushButton, QLabel

from src.ui import icons


class PropPanel(QWidget):
    FIELDS = [("yaw", "Yaw (deg)", -180.0, 180.0, 1.0, 1), ("scale", "Scale", 0.05, 20.0, 0.05, 2),
              ("z_offset", "Height Offset", -50.0, 50.0, 0.1, 2)]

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
        for key, label, lo, hi, step, dec in self.FIELDS:
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            sp.setSingleStep(step)
            sp.setDecimals(dec)
            sp.setKeyboardTracking(False)
            sp.valueChanged.connect(lambda v, k=key: self.editor.set_selected_value(k, float(v)))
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
        if editor.entity is not None:
            editor.entity.changed.connect(self.refresh)     # undo / redo of the selected object's values
        self.refresh()

    def refresh(self):
        prop = self.editor.selected_prop()
        self.setVisible(prop is not None)
        if prop is None:
            return
        self.title.setText(f"Selected object {self.editor.selected + 1}")
        if self.asset is not None and self.asset.text() != prop["asset"]:
            self.asset.setText(prop["asset"])
        for key, sp in self.spins.items():
            sp.blockSignals(True)
            sp.setValue(float(prop.get(key, 1.0 if key == "scale" else 0.0)))
            sp.blockSignals(False)
