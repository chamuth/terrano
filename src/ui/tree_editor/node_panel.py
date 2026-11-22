"""
Node panel of the Tree Editor (SpeedTree's Node mode): hand edits of one node picked in the preview.

    Pitch / Yaw     swing the node away from where its generator put it (deg); Shift + drag in the
                    preview does the same
    Bend            curls the whole node (deg over its length)
    Length / Radius scale the node (%)
    Delete          removes the node and everything growing on it (Restore brings it back)

Edits live in the document (`edits`, keyed by the node's path), are undoable, and survive regeneration as
long as the generators above the node keep their Count / Mode. The list below shows every edited node.
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QFormLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                             QPushButton, QVBoxLayout, QWidget)
from src.ui.widgets.value_field import SpinBox, DoubleSpinBox

from src.trees import graph
from src.ui import icons, theme

FIELDS = [("pitch", "Pitch", "°", "Swings the node up or down, away from its parent (deg)."),
          ("yaw", "Yaw", "°", "Turns the node around its parent (deg)."),
          ("bend", "Bend", "°", "Curls the node along its length (deg over the whole node)."),
          ("length", "Length", " %", "Scales the node's length (and everything growing on it moves along)."),
          ("radius", "Radius", " %", "Scales the node's thickness.")]


def node_label(doc, key):
    """'Trunk › Boughs 4 › Twigs 2' for a node key."""
    names = {g["id"]: g["name"] for g in (doc or {}).get("generators", [])}
    parts = []
    for part in key.split("/"):
        gid, _, idx = part.partition(":")
        name = names.get(gid, gid)
        parts.append(name if idx in ("", "0") and len(parts) == 0 else f"{name} {int(idx) + 1 if idx.isdigit() else idx}")
    return " › ".join(parts)


class NodePanel(QWidget):
    select_key = pyqtSignal(str)

    def __init__(self, apply, parent=None):
        super().__init__(parent)
        self.apply = apply
        self.doc = None
        self.key = None
        lay = QVBoxLayout(self)
        self.title = QLabel("")
        self.title.setObjectName("title")
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        hint = QLabel("Click a branch in the preview to pick it. Shift + drag swings it; Delete removes it with "
                      "everything growing on it.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        form = QFormLayout()
        self.fields = {}
        for key, label, suffix, tip in FIELDS:
            f = DoubleSpinBox()
            lo, hi = graph.EDIT_RANGES[key]
            f.setRange(lo, hi)
            f.setDecimals(1)
            f.setSingleStep(1.0 if suffix == "°" else 5.0)
            f.setSuffix(suffix)
            f.setToolTip(tip)
            f.setKeyboardTracking(False)
            f.valueChanged.connect(lambda v, k=key: self._set(k, v))
            form.addRow(label, f)
            self.fields[key] = f
        lay.addLayout(form)
        row = QHBoxLayout()
        self.delete_btn = QPushButton(icons.icon("delete"), "Delete branch")
        self.delete_btn.clicked.connect(self.toggle_delete)
        theme.set_role(self.delete_btn, "danger")
        row.addWidget(self.delete_btn)
        self.reset_btn = QPushButton(icons.icon("reset"), "Reset node")
        self.reset_btn.setToolTip("Forget this node's edits (and those of the nodes growing on it)")
        self.reset_btn.clicked.connect(self.reset_node)
        row.addWidget(self.reset_btn)
        lay.addLayout(row)
        t = QLabel("Edited nodes")
        t.setObjectName("title")
        lay.addWidget(t)
        self.list = QListWidget()
        self.list.itemClicked.connect(lambda it: self.select_key.emit(it.data(Qt.ItemDataRole.UserRole)))
        lay.addWidget(self.list, 1)
        self.clear_btn = QPushButton(icons.icon("reset"), "Clear all edits")
        self.clear_btn.clicked.connect(lambda: self.apply("Clear node edits", lambda d: graph.clear_node_edits(d),
                                                          None))
        lay.addWidget(self.clear_btn)

    def show_node(self, doc, key):
        self.doc, self.key = doc, key
        self.refresh()

    def refresh(self):
        doc, key = self.doc, self.key
        e = graph.node_edit(doc or {}, key) if key else dict(graph.EDIT_DEFAULTS)
        self.title.setText(node_label(doc, key) if key else "No node picked")
        for k, f in self.fields.items():
            f.blockSignals(True)
            f.setValue(float(e[k]))
            f.setEnabled(bool(key))
            f.blockSignals(False)
        self.delete_btn.setEnabled(bool(key))
        self.reset_btn.setEnabled(bool(key) and bool((doc or {}).get("edits")))
        self.delete_btn.setText("Restore branch" if e["deleted"] else "Delete branch")
        self.list.clear()
        for k, ed in sorted(((doc or {}).get("edits") or {}).items()):
            what = "deleted" if ed.get("deleted") else ", ".join(
                f"{n} {ed[n]:g}" for n in ("pitch", "yaw", "bend", "length", "radius") if n in ed)
            it = QListWidgetItem(icons.icon("delete" if ed.get("deleted") else "branch"),
                                 f"{node_label(doc, k)}  ({what})")
            it.setData(Qt.ItemDataRole.UserRole, k)
            self.list.addItem(it)
            if k == key:
                self.list.setCurrentItem(it)
        self.clear_btn.setEnabled(bool((doc or {}).get("edits")))

    def _set(self, field, value):
        key = self.key
        if not key:
            return
        self.apply(f"Edit node {field}", lambda d: graph.set_node_edit(d, key, **{field: value}),
                   ("node", key, field))

    def nudge(self, pitch=0.0, yaw=0.0):
        """Add to the node's pitch / yaw (Shift + drag in the preview)."""
        key = self.key
        if not key or self.doc is None:
            return
        e = graph.node_edit(self.doc, key)
        self.apply("Swing node", lambda d: graph.set_node_edit(d, key, pitch=e["pitch"] + pitch, yaw=e["yaw"] + yaw),
                   ("node", key, "swing"))

    def toggle_delete(self):
        key = self.key
        if not key or self.doc is None:
            return
        gone = graph.node_edit(self.doc, key)["deleted"]
        self.apply("Restore node" if gone else "Delete node",
                   lambda d: graph.set_node_edit(d, key, deleted=not gone), None)

    def reset_node(self):
        key = self.key
        if key:
            self.apply("Reset node", lambda d: graph.clear_node_edits(d, key), None)
