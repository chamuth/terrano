"""
Property bar of the Tree Editor: the selected generator's properties, built from its type's schema
(src/trees/graph.py), in collapsible groups. Numbers get a +- random range field when the property
supports variance, and a curve button when it has a parent or profile curve. Labels of values that
differ from the type's default are bold; right-click a label to reset, copy or paste it.

Edits go through `apply(text, fn, merge_key)` (the window's undo stack); `refresh()` re-reads the
values after an undo without rebuilding the widgets.
"""
import json

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMenu, QSizePolicy, QToolButton, QVBoxLayout, QWidget)
from src.ui.widgets.value_field import SpinBox, DoubleSpinBox

from src.trees import graph
from src.ui import icons

# Fields shown only for some settings of another property
VISIBLE = {
    "Count": ("Mode", ("Absolute", "Proportional", "Phyllotaxy", "Flood", "Parent", "Tip")),
    "Steps": ("Mode", ("Steps",)),
    "Per Step": ("Mode", ("Steps",)),
    "Interval": ("Mode", ("Interval",)),
    "Azimuth": ("Mode", ("Absolute", "Proportional", "Interval", "Flood", "Parent", "Tip")),
    "Arrangement": ("Mode", ("Nodes",)),
    "Internode": ("Mode", ("Nodes",)),
    "Per Node": ("Mode", ("Nodes", "Interval")),
    "Sweep": ("Mode", ("Nodes", "Interval", "Absolute", "Proportional", "Flood", "Parent", "Tip")),
    "Spiral": ("Mode", ("Nodes", "Interval")),
    "Stagger": ("Mode", ("Nodes", "Interval")),
    "Kink Angle": ("Mode", ("Bifurcation",)),
    "Kink Spacing %": ("Mode", ("Bifurcation",)),
    "Kink Align": ("Mode", ("Bifurcation",)),
    "Position Jitter": ("Mode", ("Absolute", "Proportional", "Steps", "Phyllotaxy", "Nodes", "Interval")),
    "Envelope Size": ("Envelope", ("Clip", "Fill")),
    "Envelope Height %": ("Envelope", ("Clip", "Fill")),
    "Envelope Center %": ("Envelope", ("Clip", "Fill")),
    "Frond Width": ("Skin", ("Frond",)),
    "Frond Fold": ("Skin", ("Frond",)),
    "Frond Droop": ("Skin", ("Frond",)),
    **{k: ("Skin", ("Tube",)) for k in ("Weld", "Weld Length", "Weld Spread", "Weld Upper", "Weld Lower",
                                        "Lobes", "Lobe Depth", "Lobe Twist", "Buttress", "Buttress Depth",
                                        "Buttress Jitter", "Buttress Pinch", "Roughness", "Roughness Scale", "Burls",
                                        "Burl Size", "Burl Height", "Tile Width", "Tile Aspect", "UV Twist",
                                        "Random Offset")},
    "Sides": ("Skin", ("Tube",)), "Mid Sides": ("Skin", ("Tube",)), "Far Sides": ("Skin", ("Tube",)),
    "Taper": ("Skin", ("Tube",)), "Squash": ("Skin", ("Tube",)), "Flare": ("Skin", ("Tube",)),
    "Flare Height": ("Skin", ("Tube",)), "Min Radius": ("Skin", ("Tube",)),
}


VAR_W = 76          # +- range field
CURVE_W = 26        # curve button


def _spacer(width):
    w = QWidget()
    w.setFixedWidth(width)
    return w


def _decimals(d):
    return 3 if (d.hi or 0) <= 2 else 2


def _step(d):
    hi = d.hi or 1
    return 0.01 if hi <= 2 else 0.05 if hi <= 5 else 0.5 if hi <= 100 else 1.0


class _Section(QWidget):
    """A collapsible group: header button + form."""

    def __init__(self, title, collapsed, on_toggle):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 2)
        lay.setSpacing(2)
        self.head = QToolButton()
        self.head.setObjectName("groupHeader")
        self.head.setText(title)
        self.head.setCheckable(True)
        self.head.setChecked(not collapsed)
        self.head.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.head.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.body = QWidget()
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(6, 0, 0, 4)
        lay.addWidget(self.head)
        lay.addWidget(self.body)
        self.head.toggled.connect(self._toggle)
        self.head.toggled.connect(lambda on: on_toggle(title, not on))
        self._toggle(not collapsed)

    def _toggle(self, on):
        self.body.setVisible(on)
        self.head.setIcon(icons.icon("chevron_down" if on else "chevron_right"))


class PropertyBar(QWidget):
    def __init__(self, apply, open_curve, parent=None):
        super().__init__(parent)
        self.apply = apply                  # apply(text, fn(doc), merge_key)
        self.open_curve = open_curve        # open_curve(gen_id, prop name)
        self.doc = None
        self.gid = None
        self.rows = {}                      # name -> (label, value widget, var widget, curve button, section)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(2)
        self.title = QLabel("")
        self.title.setObjectName("title")
        self._lay.addWidget(self.title)
        self._host = QWidget()
        self._host_lay = QVBoxLayout(self._host)
        self._host_lay.setContentsMargins(0, 0, 0, 0)
        self._lay.addWidget(self._host)
        self._lay.addStretch()
        self._settings = QSettings()

    # -- building --
    def gen(self):
        if self.doc is None or self.gid is None:
            return None
        return graph.by_id(self.doc).get(self.gid)

    def show_generator(self, doc, gid):
        self.doc, self.gid = doc, gid
        self._clear()
        g = self.gen()
        if g is None:
            self.title.setText("Select a generator")
            return
        self.title.setText(f"{g['name']}  ({g['type']})")
        sections = {}
        for d in graph.schema(g["type"]):
            if d.group not in sections:
                key = f"tree_editor/collapsed/{d.group}"
                collapsed = self._settings.value(key, d.group in ("Detail Levels", "Shape Control"), type=bool)
                sec = _Section(d.group, collapsed, self._remember)
                sections[d.group] = sec
                self._host_lay.addWidget(sec)
            self._add_row(sections[d.group], d)
        self.refresh()

    def _remember(self, group, collapsed):
        self._settings.setValue(f"tree_editor/collapsed/{group}", collapsed)

    def _clear(self):
        while self._host_lay.count():
            w = self._host_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.rows = {}

    def _add_row(self, sec, d):
        label = QLabel(d.name)
        label.setToolTip(d.tip)
        label.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        label.customContextMenuRequested.connect(lambda pos, n=d.name, lb=label: self._menu(n, lb, pos))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(3)
        w = self._value_widget(d)
        w.setToolTip(d.tip)
        w.setMinimumWidth(56)                   # below the spin boxes' range-based size hint
        h.addWidget(w, 1)
        var = None
        if d.var and d.kind == "float":
            var = DoubleSpinBox()
            var.setPrefix("± ")
            var.setRange(0.0, max(1.0, (d.hi or 1) - (d.lo or 0)))
            var.setDecimals(_decimals(d))
            var.setSingleStep(_step(d))
            var.setToolTip("Random range: each node draws a value within +- this.")
            var.setFixedWidth(VAR_W)
            var.valueChanged.connect(lambda v, n=d.name: self._set(n, var=v))
            h.addWidget(var)
        elif d.kind in ("float", "int"):
            h.addWidget(_spacer(VAR_W))             # keep the columns aligned
        cb = None
        if d.curve:
            cb = QToolButton()
            cb.setIcon(icons.icon("curve"))
            cb.setCheckable(True)
            cb.setToolTip(("Parent curve: the value along the parent (First..Last)" if d.curve == "parent"
                           else "Profile curve: the value along each node, base to tip") + ". Click to edit.")
            cb.clicked.connect(lambda _c=False, n=d.name: self.open_curve(self.gid, n))
            cb.setFixedWidth(CURVE_W)
            h.addWidget(cb)
        else:
            h.addWidget(_spacer(CURVE_W))
        sec.form.addRow(label, row)
        self.rows[d.name] = (label, w, var, cb, sec, row)

    def _value_widget(self, d):
        if d.kind == "float":
            w = DoubleSpinBox()
            w.setRange(d.lo if d.lo is not None else -1e6, d.hi if d.hi is not None else 1e6)
            w.setDecimals(_decimals(d))
            w.setSingleStep(_step(d))
            w.setKeyboardTracking(False)
            w.valueChanged.connect(lambda v, n=d.name: self._set(n, v=v))
        elif d.kind == "int":
            w = SpinBox()
            w.setRange(int(d.lo or 0), int(d.hi or 1000))
            w.setKeyboardTracking(False)
            w.valueChanged.connect(lambda v, n=d.name: self._set(n, v=v))
        elif d.kind == "enum":
            w = QComboBox()
            w.addItems(list(d.options))
            w.currentTextChanged.connect(lambda v, n=d.name: self._set(n, v=v, merge=False))
        elif d.kind == "bool":
            w = QCheckBox()
            w.toggled.connect(lambda v, n=d.name: self._set(n, v=v, merge=False))
        else:                               # material slot
            w = QComboBox()
            w.currentTextChanged.connect(lambda v, n=d.name: self._set(n, v=v, merge=False))
        return w

    # -- values --
    def refresh(self):
        g = self.gen()
        if g is None:
            return
        self.title.setText(f"{g['name']}  ({g['type']})")
        vals = graph.resolve(g)
        slots = [""] + list((self.doc.get("materials") or {}).keys())
        for name, (label, w, var, cb, _sec, row) in self.rows.items():
            v, rv, _c = graph.get_raw(g, name)
            for x in (w, var):
                if x is not None:
                    x.blockSignals(True)
            if isinstance(w, QComboBox) and graph.prop_defs(g["type"])[name].kind == "slot":
                w.clear()
                w.addItems(slots)
                w.setCurrentText(str(vals[name].v))
            elif isinstance(w, QComboBox):
                w.setCurrentText(str(vals[name].v))
            elif isinstance(w, QCheckBox):
                w.setChecked(bool(vals[name].v))
            else:
                w.setValue(vals[name].v)
            if var is not None:
                var.setValue(rv)
            for x in (w, var):
                if x is not None:
                    x.blockSignals(False)
            if cb is not None:
                d = graph.prop_defs(g["type"])[name]
                own = graph.get_raw(g, name)[2] is not None
                cb.setChecked(own)
                cb.setToolTip(cb.toolTip().split(" Now:")[0] + (" Now: own curve." if own else
                              " Now: default curve." if d.default_curve else " Now: flat."))
            f = QFont(label.font())
            f.setBold(not graph.is_default(g, name))
            label.setFont(f)
        self._update_visibility(vals)

    def _update_visibility(self, vals):
        for name, (label, _w, _v, _c, sec, row) in self.rows.items():
            rule = VISIBLE.get(name)
            show = True
            if rule and rule[0] in vals:
                show = vals[rule[0]].v in rule[1]
            sec.form.setRowVisible(row, show)

    def _set(self, name, v=None, var=None, merge=True):
        g = self.gen()
        if g is None:
            return
        gid = self.gid

        def fn(doc):
            graph.set_value(graph.by_id(doc)[gid], name, v=v, var=var)
        self.apply(f"Change {name}", fn, (gid, name) if merge else None)

    def _menu(self, name, label, pos):
        g = self.gen()
        if g is None:
            return
        gid = self.gid
        m = QMenu(self)
        reset = m.addAction(icons.icon("reset"), "Reset to default")
        reset.setEnabled(not graph.is_default(g, name))
        copy_ = m.addAction(icons.icon("copy"), "Copy")
        paste = m.addAction(icons.icon("paste"), "Paste")
        clip = QGuiApplication.clipboard().text()
        try:
            data = json.loads(clip)
            paste.setEnabled(isinstance(data, dict) and data.get("terrano_tree_value") is not None)
        except ValueError:
            data = None
            paste.setEnabled(False)
        a = m.exec(label.mapToGlobal(pos))
        if a is reset:
            self.apply(f"Reset {name}", lambda doc: graph.by_id(doc)[gid]["props"].pop(name, None), None)
        elif a is copy_:
            v, var, c = graph.get_raw(g, name)
            QGuiApplication.clipboard().setText(json.dumps({"terrano_tree_value": True, "v": v, "var": var,
                                                            "curve": c}))
        elif a is paste and data:
            def fn(doc):
                gg = graph.by_id(doc)[gid]
                graph.set_value(gg, name, v=data.get("v"), var=data.get("var") or 0.0,
                                curve=data.get("curve") if data.get("curve") else None)
            self.apply(f"Paste {name}", fn, None)


class ForcePanel(QWidget):
    """Properties of the selected force."""

    def __init__(self, apply, parent=None):
        super().__init__(parent)
        self.apply = apply
        self.doc = None
        self.fid = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("")
        self.title.setObjectName("title")
        lay.addWidget(self.title)
        hint = QLabel("Forces bend the spines of the generators they affect while they grow (SpeedTree "
                      "style). Direction pushes along its arrow, Magnet pulls towards its position (negative "
                      "strength pushes away), Gnarl and Curl twist around the arrow, Return pulls back to "
                      "the start direction, Planar flattens growth onto the plane across the arrow.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        form = QFormLayout()
        lay.addLayout(form)
        self.name = QLineEdit()
        self.name.editingFinished.connect(lambda: self._set("name", self.name.text().strip() or "Force"))
        form.addRow("Name", self.name)
        self.type = QComboBox()
        self.type.addItems(graph.FORCE_TYPES)
        self.type.currentTextChanged.connect(lambda v: self._set("type", v, merge=False))
        form.addRow("Type", self.type)
        self.vec = {}
        for key, label in (("position", "Position (m)"), ("direction", "Direction")):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            boxes = []
            for i in range(3):
                b = DoubleSpinBox()
                b.setRange(-100, 100)
                b.setDecimals(2)
                b.setSingleStep(0.5 if key == "position" else 0.1)
                b.setKeyboardTracking(False)
                b.setPrefix("xyz"[i] + " ")
                b.setMinimumWidth(40)
                b.valueChanged.connect(lambda _v, k=key: self._set(k, [x.value() for x in self.vec[k]]))
                h.addWidget(b)
                boxes.append(b)
            self.vec[key] = boxes
            form.addRow(label, row)
        self.strength = DoubleSpinBox()
        self.strength.setRange(-10, 10)
        self.strength.setSingleStep(0.1)
        self.strength.setKeyboardTracking(False)
        self.strength.valueChanged.connect(lambda v: self._set("strength", v))
        form.addRow("Strength", self.strength)
        self.radius = DoubleSpinBox()
        self.radius.setRange(0, 200)
        self.radius.setSingleStep(0.5)
        self.radius.setSpecialValueText("Everywhere")
        self.radius.setToolTip("Attenuation: the force fades out this far from its position (0 = everywhere).")
        self.radius.setKeyboardTracking(False)
        self.radius.valueChanged.connect(lambda v: self._set("radius", v))
        form.addRow("Radius (m)", self.radius)
        lay.addWidget(QLabel("Affects (none ticked = every Branch generator):"))
        self.affects = QListWidget()
        self.affects.itemChanged.connect(self._affects_changed)
        lay.addWidget(self.affects, 1)

    def force(self):
        if self.doc is None:
            return None
        return next((f for f in self.doc.get("forces", []) if f["id"] == self.fid), None)

    def show_force(self, doc, fid):
        self.doc, self.fid = doc, fid
        self.refresh()

    def refresh(self):
        f = self.force()
        if f is None:
            return
        widgets = [self.name, self.type, self.strength, self.radius, self.affects] + sum(self.vec.values(), [])
        for w in widgets:
            w.blockSignals(True)
        self.title.setText(f"{f['name']}  (force)")
        self.name.setText(f["name"])
        self.type.setCurrentText(f.get("type", "Direction"))
        for key, boxes in self.vec.items():
            for b, v in zip(boxes, f.get(key, [0, 0, 0])):
                b.setValue(float(v))
        self.strength.setValue(float(f.get("strength", 1.0)))
        self.radius.setValue(float(f.get("radius", 0.0)))
        self.affects.clear()
        for g in graph.ordered(self.doc):
            if graph.base_type(g["type"]) != "Branch":
                continue
            it = QListWidgetItem(icons.icon(_type_icon(g["type"])), g["name"])
            it.setData(Qt.ItemDataRole.UserRole, g["id"])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if g["id"] in f.get("generators", [])
                             else Qt.CheckState.Unchecked)
            self.affects.addItem(it)
        for w in widgets:
            w.blockSignals(False)

    def _set(self, key, value, merge=True):
        fid = self.fid

        def fn(doc):
            for f in doc.get("forces", []):
                if f["id"] == fid:
                    f[key] = value
        self.apply(f"Change force {key}", fn, (fid, key) if merge else None)

    def _affects_changed(self, _item):
        ids = [self.affects.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.affects.count())
               if self.affects.item(i).checkState() == Qt.CheckState.Checked]
        self._set("generators", ids, merge=False)


def _type_icon(t):
    return {"Tree": "tree_root", "Branch": "branch", "Leaf": "leaf", "Frond": "frond", "Cap": "cap",
            "Knot": "knot", "Fruit": "fruit", "Roots": "roots"}.get(t, "generator")

