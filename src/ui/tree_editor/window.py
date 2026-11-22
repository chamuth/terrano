"""
File > Tree Editor: the project's procedural trees as SpeedTree-like generator graphs (src/trees).

    left    the project's trees; the Generation view (generators, forces)
    centre  the preview (variant, detail level, lit / unlit / wind colours / wireframe; the selected
            generator or node, forces and envelopes drawn over it) and triangle counts per detail level
    right   Properties of the selected generator, force or node, Materials, Tree (template, variants, seed,
            wind)

Edit mode Generators: the Generation view picks what the Properties show. Edit mode Nodes: clicking a
branch in the preview picks that single node for hand edits (node_panel.py; Shift + drag swings it,
Delete removes it).

Every edit is a snapshot on the window's own undo stack (slider drags merge into one step). Build writes
the variants into the project's assets; a Foliage tier naming the tree scatters all of them.
"""
import copy
import os
import time

import numpy as np
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut, QUndoCommand, QUndoStack
from PyQt6.QtWidgets import (QComboBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout,
                             QInputDialog, QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
                             QScrollArea, QSplitter, QStackedWidget, QTabWidget, QToolButton,
                             QVBoxLayout, QWidget)
from src.ui.widgets.value_field import SpinBox, DoubleSpinBox

from src.trees import graph, library as lib
from src.trees.generator import WIND_PARAMS
from src.trees.mesh import build_model
from src.trees.species import SPECIES
from src.trees.templates import new_document
from src.ui import icons, theme
from src.ui.panels.inspector import WheelGuard
from src.ui.tree_editor.curve_editor import CurveDialog
from src.ui.tree_editor.generation_view import GenerationView
from src.ui.tree_editor.materials_panel import MaterialsPanel
from src.ui.tree_editor.node_panel import NodePanel
from src.ui.tree_editor.preview import TreePreview
from src.ui.tree_editor.property_bar import ForcePanel, PropertyBar

MERGE_SECONDS = 1.5
BUDGETS = (6000, 2000, 600)          # triangles per detail level beyond which the counts turn amber
REFERENCES = [("", "No scale reference"), ("human", "Human (1.9 m)"), ("car", "Car"),
              ("both", "Human and car")]
MODES = [("lit", "Lit"), ("real", "Real (as in game)"), ("textured", "Unlit"), ("wind", "Wind colours"),
         ("wireframe", "Wireframe")]
EDIT_MODES = [("generators", "Edit generators"), ("nodes", "Edit nodes")]
DRAG_DEG_PER_PX = 0.4


class _Snapshot(QUndoCommand):
    def __init__(self, win, before, after, text, key):
        super().__init__(text)
        self.win, self.before, self.after, self.key = win, before, after, key
        self.time = time.monotonic()
        self._first = True

    def id(self):
        return 7301 if self.key is not None else -1

    def mergeWith(self, other):
        if other.key != self.key or other.time - self.time > MERGE_SECONDS:
            return False
        self.after, self.time = other.after, other.time
        return True

    def redo(self):
        if self._first:                     # the edit is already applied
            self._first = False
            return
        self.win._restore(self.after)

    def undo(self):
        self.win._restore(self.before)


class _BuildJob(QThread):
    done = pyqtSignal(object, int)

    def __init__(self, doc, seed, token):
        super().__init__()
        self.doc, self.seed, self.token = doc, seed, token

    def run(self):
        try:
            model = build_model(self.doc, self.seed)
        except Exception as e:              # a bad document must not kill the editor
            model = e
        self.done.emit(model, self.token)


def _structure(doc):
    if not doc:
        return None
    return ([(g["id"], g.get("parent"), g["name"], g["type"], g.get("enabled", True))
             for g in doc.get("generators", [])],
            [(f["id"], f["name"], f.get("type")) for f in doc.get("forces", [])])


class TreeEditorDialog(QDialog):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.service = getattr(editor, "asset_service", None)
        self.project = editor.project_manager.current_project_path
        self.tree = None            # working document of the selected tree
        self.saved = None           # its state as last built / loaded
        self.model = None
        self._selected = None       # ("generator" | "force" | "node", id or node key)
        self._loading = False
        self._job = None
        self._pending = False
        self._token = 0
        self.undo = QUndoStack(self)
        self.setWindowTitle("Tree Editor")
        self.setWindowIcon(icons.icon("foliage"))
        self.resize(1400, 860)

        root = QVBoxLayout(self)
        hint = QLabel("Trees grow from a hierarchy of generators (like SpeedTree): each places nodes on its "
                      "parent and shapes them. Build writes them into the project's assets with the game's "
                      "stock textures or your own; put a tree's name in a Foliage tier's Item Types to "
                      "scatter all of its variants." if self.project else
                      "Save the project first: trees live in the project folder.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addLayout(self._toolbar())
        split = QSplitter()
        root.addWidget(split, 1)

        # -- left: trees + generation view --
        left = QSplitter(Qt.Orientation.Vertical)
        trees = QWidget()
        tl = QVBoxLayout(trees)
        tl.setContentsMargins(0, 0, 0, 0)
        t = QLabel("Trees")
        t.setObjectName("title")
        tl.addWidget(t)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_select)
        tl.addWidget(self.list, 1)
        row = QHBoxLayout()
        self._tree_buttons = []
        for text, icon, fn in (("New", "add", self.new_tree), ("Duplicate", "duplicate", self.duplicate_tree),
                               ("Delete", "delete", self.delete_tree)):
            b = QPushButton(icons.icon(icon), text)
            b.clicked.connect(fn)
            b.setEnabled(bool(self.project))
            row.addWidget(b)
            self._tree_buttons.append(b)
        tl.addLayout(row)
        left.addWidget(trees)
        self.gen_view = GenerationView(self.apply)
        self.gen_view.generator_selected.connect(self._generator_picked)
        self.gen_view.force_selected.connect(lambda fid: self._select(("force", fid)))
        left.addWidget(self.gen_view)
        left.setSizes([180, 520])
        split.addWidget(left)

        # -- centre: preview --
        centre = QWidget()
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(0, 0, 0, 0)
        self.preview = TreePreview(self.service, self.project)
        self.preview.node_clicked.connect(self._node_clicked)
        self.preview.node_dragged.connect(self._node_dragged)
        # Real view: the tree on a plot of ground in the level preview's renderer (shadows, sky light, AO,
        # TAA), made when first shown
        self.view_stack = QStackedWidget()
        self.view_stack.addWidget(self.preview)
        self.real_view = None
        self._real = {"ref": None, "model": None, "key": None, "serial": 0, "plot": None}
        cl.addWidget(self.view_stack, 1)
        self.stats = QLabel("")
        self.stats.setObjectName("hint")
        self.stats.setWordWrap(True)
        cl.addWidget(self.stats)
        split.addWidget(centre)

        # -- right: properties / materials / tree --
        self.tabs = QTabWidget()
        self.props_stack = QStackedWidget()
        self.prop_bar = PropertyBar(self.apply, self.open_curve)
        self.force_panel = ForcePanel(self.apply)
        self.node_panel = NodePanel(self.apply)
        self.node_panel.select_key.connect(lambda k: self._select(("node", k)))
        empty = QLabel("Select a generator or a force.")
        empty.setObjectName("hint")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for w in (empty, self.prop_bar, self.force_panel, self.node_panel):
            self.props_stack.addWidget(w)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.props_stack)
        self._guard = WheelGuard(scroll)
        self._guard.install(self.props_stack)
        self.tabs.addTab(scroll, icons.icon("properties"), "Properties")
        self.materials = MaterialsPanel(self.apply, self.preview._image, self.service, self.project)
        mscroll = QScrollArea()
        mscroll.setWidgetResizable(True)
        mscroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        mscroll.setWidget(self.materials)
        self.tabs.addTab(mscroll, icons.icon("image"), "Materials")
        self.tabs.addTab(self._tree_tab(), icons.icon("tree_root"), "Tree")
        self.tabs.setMinimumWidth(420)
        split.addWidget(self.tabs)
        split.setSizes([330, 600, 470])

        # -- buttons --
        brow = QHBoxLayout()
        self.status = QLabel("")
        self.status.setObjectName("hint")
        brow.addWidget(self.status, 1)
        self.use_btn = QPushButton(icons.icon("foliage"), "Use in Foliage")
        self.use_btn.clicked.connect(self._use_menu)
        brow.addWidget(self.use_btn)
        self.build_btn = QPushButton(icons.icon("save"), "Build")
        self.build_btn.setToolTip("Save the tree and write its variants into the project's assets")
        theme.set_role(self.build_btn, "primary")
        self.build_btn.clicked.connect(self.build_current)
        brow.addWidget(self.build_btn)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        brow.addWidget(close)
        root.addLayout(brow)

        for seq, fn in ((QKeySequence.StandardKey.Undo, self.undo.undo),
                        (QKeySequence.StandardKey.Redo, self.undo.redo),
                        (QKeySequence(Qt.Key.Key_Delete), self._delete_key)):
            sc = QShortcut(seq, self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._regenerate)
        self.refresh_list()
        self._update_enabled()

    # ------------------------------------------------------------------------------------------
    def _toolbar(self):
        row = QHBoxLayout()

        def tb(icon, tip, fn):
            b = QToolButton()
            b.setIcon(icons.icon(icon))
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
            return b
        self.undo_btn = tb("undo", "Undo (Ctrl+Z)", lambda: self.undo.undo())
        self.redo_btn = tb("redo", "Redo (Ctrl+Y)", lambda: self.undo.redo())
        self.undo.canUndoChanged.connect(self.undo_btn.setEnabled)
        self.undo.canRedoChanged.connect(self.redo_btn.setEnabled)
        self.undo_btn.setEnabled(False)
        self.redo_btn.setEnabled(False)
        self.random_btn = tb("dice", "Randomize: new seeds for the selected generator, or for the whole tree "
                             "when none is selected", self.randomize)
        row.addSpacing(12)
        row.addWidget(QLabel("Variant"))
        self.variant = SpinBox()
        self.variant.setRange(0, lib.MAX_VARIANTS - 1)
        self.variant.valueChanged.connect(lambda _v: self._schedule())
        row.addWidget(self.variant)
        self.lod = QComboBox()
        self.lod.addItems(["Near detail", "Middle detail", "Far detail"])
        self.lod.currentIndexChanged.connect(lambda _i: self._show())
        row.addWidget(self.lod)
        self.view_mode = QComboBox()
        for key, label in MODES:
            self.view_mode.addItem(label, key)
        self.view_mode.setToolTip("Wind colours: what BeamNG's forest wind reads (blue = branch bending, red = "
                                  "leaf flutter, green = phase)")
        from src.ui.real_viewport import available
        if available()[0] and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self.view_mode.setCurrentIndex(self.view_mode.findData("real"))     # as the game draws it
        self.view_mode.currentIndexChanged.connect(lambda _i: self._show())
        row.addWidget(self.view_mode)
        self.reference = QComboBox()
        for key, label in REFERENCES:
            self.reference.addItem(label, key)
        self.reference.setToolTip("A see-through figure beside the tree for scale (the game's own 1.9 m human "
                                  "scale figure and a covered car when the asset library is loaded)")
        self.reference.currentIndexChanged.connect(lambda _i: self._show())
        row.addWidget(self.reference)
        tb("fit", "Frame the tree", lambda: self._show(frame=True))
        row.addSpacing(12)
        self.edit_mode = QComboBox()
        for key, label in EDIT_MODES:
            self.edit_mode.addItem(label, key)
        self.edit_mode.setToolTip("Edit nodes: click a branch in the preview to edit that one branch by hand "
                                  "(swing, bend, scale, delete); Shift + drag swings it")
        self.edit_mode.currentIndexChanged.connect(self._edit_mode_changed)
        row.addWidget(self.edit_mode)
        row.addStretch()
        return row

    def _edit_mode_changed(self, _i=None):
        nodes = self.edit_mode.currentData() == "nodes"
        self.preview.pick_mode = nodes
        if nodes and self.view_mode.currentData() == "real":
            self.view_mode.setCurrentIndex(self.view_mode.findData("lit"))      # picking needs the editor view
        if nodes:
            self._select(("node", "") if not (self._selected and self._selected[0] == "node") else self._selected)
        elif self._selected and self._selected[0] == "node":
            self._select(None)

    def _node_clicked(self, key):
        if self.edit_mode.currentData() == "nodes":
            self._select(("node", key))

    def _node_dragged(self, dx, dy, finished):
        if finished or not (self._selected and self._selected[0] == "node" and self._selected[1]):
            return
        self.node_panel.nudge(pitch=-dy * DRAG_DEG_PER_PX, yaw=dx * DRAG_DEG_PER_PX)

    def _delete_key(self):
        if self._selected and self._selected[0] == "node" and self._selected[1]:
            self.node_panel.toggle_delete()

    def _tree_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()
        self.name_label = QLabel("")
        form.addRow("Name", self.name_label)
        trow = QHBoxLayout()
        self.template = QComboBox()
        for key, sp in SPECIES.items():
            self.template.addItem(f"{sp.label} ({sp.form})", key)
        trow.addWidget(self.template, 1)
        self.reset_template = QPushButton(icons.icon("reset"), "Reset")
        self.reset_template.setToolTip("Replace the generators, forces and materials with the template's")
        self.reset_template.clicked.connect(self._reset_to_template)
        trow.addWidget(self.reset_template)
        form.addRow("Template", trow)
        self.variants = SpinBox()
        self.variants.setRange(1, lib.MAX_VARIANTS)
        self.variants.setToolTip("Forest items built: <name>_v0 .. <name>_v<n-1>, each grown with its own seed.")
        self.variants.valueChanged.connect(lambda v: self.apply("Variants", lambda d: d.update(variants=int(v)),
                                                                "variants"))
        form.addRow("Variants", self.variants)
        srow = QHBoxLayout()
        self.seed = SpinBox()
        self.seed.setRange(0, 999999)
        self.seed.setKeyboardTracking(False)
        self.seed.valueChanged.connect(lambda v: self.apply("Seed", lambda d: d.update(seed=int(v)), "seed"))
        srow.addWidget(self.seed, 1)
        dice = QPushButton(icons.icon("dice"), "")
        dice.setToolTip("New random seed for every variant")
        dice.clicked.connect(lambda: self.seed.setValue(int(np.random.randint(0, 999999))))
        srow.addWidget(dice)
        form.addRow("Seed", srow)
        lay.addLayout(form)
        box = QGroupBox("Wind (forest item)")
        wf = QFormLayout(box)
        self.wind_fields = {}
        for key, lo, hi, tip in WIND_PARAMS:
            f = DoubleSpinBox()
            f.setRange(lo, hi)
            f.setDecimals(3)
            f.setSingleStep(0.01)
            f.setToolTip(tip)
            f.setKeyboardTracking(False)
            f.valueChanged.connect(lambda v, k=key: self._set_wind(k, v))
            wf.addRow(key, f)
            self.wind_fields[key] = f
        lay.addWidget(box)
        self.problems = QLabel("")
        self.problems.setWordWrap(True)
        lay.addWidget(self.problems)
        lay.addStretch()
        return w

    # -- editing ---------------------------------------------------------------------------------
    def apply(self, text, fn, merge_key, select=None, select_force=None):
        """Apply fn(doc) to the working tree as one undoable step."""
        if self.tree is None or self._loading:
            return
        before = copy.deepcopy(self.tree)
        fn(self.tree)
        if self.tree == before:
            return
        self.undo.push(_Snapshot(self, before, copy.deepcopy(self.tree), text, merge_key))
        sel = select() if callable(select) else select
        fsel = select_force() if callable(select_force) else select_force
        self._refresh(before, sel, fsel)

    def _restore(self, doc):
        before = self.tree
        self.tree = copy.deepcopy(doc)
        self._refresh(before)

    def _refresh(self, before=None, select=None, select_force=None):
        """Update the panels after the document changed (full rebuild only where the structure did)."""
        doc = self.tree
        if _structure(before) != _structure(doc) or select or select_force:
            self.gen_view.set_doc(doc, select=select)
            if select_force:
                for i in range(self.gen_view.forces.count()):
                    if self.gen_view.forces.item(i).data(Qt.ItemDataRole.UserRole) == select_force:
                        self.gen_view.forces.setCurrentRow(i)
            kind, sid = self._selected or (None, None)
            ids = graph.by_id(doc) if doc else {}
            if kind == "generator" and sid in ids and not select:
                self.prop_bar.show_generator(doc, sid)
            elif kind == "force" and doc and any(f["id"] == sid for f in doc.get("forces", [])):
                self.force_panel.show_force(doc, sid)
            elif kind == "node":
                self.node_panel.show_node(doc, sid)
            elif not select and not select_force:
                self._select(None)
        else:
            self.prop_bar.doc = doc
            self.force_panel.doc = doc
            if self._selected and self._selected[0] == "generator":
                self.prop_bar.refresh()
            elif self._selected and self._selected[0] == "force":
                self.force_panel.refresh()
            elif self._selected and self._selected[0] == "node":
                self.node_panel.show_node(doc, self._selected[1])
        if (before or {}).get("materials") != (doc or {}).get("materials"):
            self.preview.clear_cache()
        self.materials.set_doc(doc)
        self._fill_tree_tab()
        self._update_status()
        self._schedule()

    def _select(self, sel):
        self._selected = sel
        self.preview.can_drag = bool(sel and sel[0] == "node" and sel[1])
        if sel and sel[0] == "generator" and self.tree is not None:
            self.prop_bar.show_generator(self.tree, sel[1])
            self.props_stack.setCurrentWidget(self.prop_bar)
        elif sel and sel[0] == "force" and self.tree is not None:
            self.force_panel.show_force(self.tree, sel[1])
            self.props_stack.setCurrentWidget(self.force_panel)
        elif sel and sel[0] == "node" and self.tree is not None:
            self.node_panel.show_node(self.tree, sel[1])
            self.props_stack.setCurrentWidget(self.node_panel)
            self.preview.can_drag = bool(sel[1])
            if self.tabs.currentIndex() != 0:
                self.tabs.setCurrentIndex(0)
        else:
            self.props_stack.setCurrentIndex(0)
        self._show()

    def _generator_picked(self, gid):
        if self.edit_mode.currentData() == "nodes":
            self.edit_mode.setCurrentIndex(0)
        self._select(("generator", gid))

    def open_curve(self, gid, name):
        g = graph.by_id(self.tree).get(gid) if self.tree else None
        if g is None:
            return
        d = graph.prop_defs(g["type"])[name]
        dlg = CurveDialog(f"{g['name']}: {name}", graph.effective_curve(g, name), d.curve,
                          graph.get_raw(g, name)[0], self)

        def changed(pts):
            self.apply(f"Curve of {name}", lambda doc: graph.set_value(graph.by_id(doc)[gid], name, curve=pts),
                       (gid, name, "curve"))
        dlg.changed.connect(changed)
        dlg.exec()
        self.prop_bar.refresh()

    def randomize(self):
        if self.tree is None:
            return
        kind, sid = self._selected or (None, None)
        new = int(np.random.randint(0, 100000))
        if kind == "generator" and sid:
            self.apply("Randomize generator", lambda doc: graph.by_id(doc)[sid].update(seed=new), None)
        else:
            self.apply("Randomize tree", lambda doc: doc.update(seed=new), None)

    def _set_wind(self, key, value):
        sp = SPECIES.get(self.tree.get("species")) if self.tree else None
        if sp is None:
            return

        def fn(doc):
            w = dict(doc.get("wind", {}))
            if abs(value - sp.wind.get(key, 0.0)) > 1e-6:
                w[key] = round(value, 4)
            else:
                w.pop(key, None)
            doc["wind"] = w
        self.apply(f"Wind {key}", fn, ("wind", key))

    def _reset_to_template(self):
        if self.tree is None:
            return
        key = self.template.currentData()
        if QMessageBox.question(self, "Tree Editor", f"Replace the generators, forces and materials of "
                                f"'{self.tree['name']}' with the {SPECIES[key].label} template?") != \
                QMessageBox.StandardButton.Yes:
            return
        fresh = new_document(key)
        self.apply("Reset to template", lambda doc: doc.update(fresh, wind={}), None)

    # -- tree list -------------------------------------------------------------------------------
    def _update_enabled(self):
        on = self.tree is not None
        for w in [self.gen_view, self.tabs, self.build_btn, self.use_btn, self.random_btn, self.variant]:
            w.setEnabled(on)

    def refresh_list(self, select=None):
        self.list.blockSignals(True)
        self.list.clear()
        for t in lib.list_trees(self.project):
            it = QListWidgetItem(icons.icon("foliage"), t["name"])
            it.setData(Qt.ItemDataRole.UserRole, t["name"])
            it.setToolTip(lib.describe(t))
            self.list.addItem(it)
        self.list.blockSignals(False)
        names = [self.list.item(i).text() for i in range(self.list.count())]
        if select in names:
            self.list.setCurrentRow(names.index(select))
        elif names and self.tree is None:
            self.list.setCurrentRow(0)

    def _dirty(self):
        return self.tree is not None and (self.tree != self.saved or not self.tree.get("built"))

    def _confirm_discard(self):
        if self.tree is None or self.tree == self.saved:
            return True
        r = QMessageBox.question(self, "Tree Editor", f"Build the changes to '{self.tree['name']}' first?",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Cancel:
            return False
        if r == QMessageBox.StandardButton.Yes:
            return self.build_current()
        return True

    def _on_select(self, cur, prev):
        if prev is not None and not self._confirm_discard():
            self.list.blockSignals(True)
            self.list.setCurrentItem(prev)
            self.list.blockSignals(False)
            return
        name = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        self._load(lib.load_tree(self.project, name) if name else None)

    def _load(self, tree):
        self.tree = copy.deepcopy(tree) if tree else None
        self.saved = copy.deepcopy(tree) if tree else None
        self.undo.clear()
        self.model = None
        self._selected = None
        self.preview._cam_set = False
        self.preview.clear_cache()
        self._loading = True
        try:
            self.gen_view.set_doc(self.tree, {})
            self.materials.set_doc(self.tree)
            self._fill_tree_tab()
        finally:
            self._loading = False
        self.props_stack.setCurrentIndex(0)
        if self.tree:
            trunk = next((g for g in graph.ordered(self.tree) if g["type"] != "Tree"), None)
            if trunk:
                self.gen_view.select(trunk["id"])
        self._update_enabled()
        self._update_status()
        self._schedule()

    def _fill_tree_tab(self):
        t = self.tree
        widgets = [self.template, self.variants, self.seed] + list(self.wind_fields.values())
        for w in widgets:
            w.blockSignals(True)
        if t:
            self.name_label.setText(t["name"])
            self.template.setCurrentIndex(max(0, self.template.findData(t.get("species", "oak"))))
            self.variants.setValue(int(t.get("variants", 4)))
            self.seed.setValue(int(t.get("seed", 0)))
            sp = SPECIES.get(t.get("species")) or SPECIES["oak"]
            wind = dict(sp.wind, **t.get("wind", {}))
            for key, f in self.wind_fields.items():
                f.setValue(float(wind.get(key, 0.0)))
            probs = graph.validate(t)
            self.problems.setText("\n".join(probs))
        for w in widgets:
            w.blockSignals(False)

    def _update_status(self):
        if self.tree is None:
            self.status.setText("")
        elif self._dirty():
            self.status.setText("Not built yet" if not self.tree.get("built") else
                                "Changed: Build to update the project's assets")
        else:
            self.status.setText("Built: " + ", ".join(lib.item_names(self.tree)))

    # -- preview ---------------------------------------------------------------------------------
    def _schedule(self):
        self._timer.start()

    def _regenerate(self, sync=False):
        if self.tree is None:
            self.model = None
            self.preview.show_model(None, {})
            self.stats.setText("")
            return
        v = min(self.variant.value(), int(self.tree.get("variants", 1)) - 1)
        seed = lib.variant_seed(self.tree, v)
        self._token += 1
        if sync:
            self._on_built(build_model(copy.deepcopy(self.tree), seed), self._token)
            return
        if self._job is not None and self._job.isRunning():
            self._pending = True
            return
        # Finished jobs stay referenced until their thread has really ended (a QThread collected
        # while still winding down after `finished` crashes the app)
        self._old_jobs = [j for j in getattr(self, "_old_jobs", []) if j.isRunning()]
        if self._job is not None:
            self._old_jobs.append(self._job)
        self._job = _BuildJob(copy.deepcopy(self.tree), seed, self._token)
        self._job.done.connect(self._on_built)
        self._job.finished.connect(self._job_finished)
        self._job.start()

    def _job_finished(self):
        if self._pending:
            self._pending = False
            QTimer.singleShot(0, self._regenerate)

    def _on_built(self, model, _token):
        if isinstance(model, Exception):
            self.stats.setText(f"Could not grow the tree: {model}")
            return
        first = self.model is None
        self.model = model
        self.gen_view.update_counts(model.counts)
        self._show(frame=first)

    def _show(self, frame=False):
        model = self.model
        if model is None or self.tree is None:
            return
        lod = self.lod.currentIndex()
        if self.view_mode.currentData() == "real" and self._show_real(model, frame):
            pass
        else:
            self.view_stack.setCurrentWidget(self.preview)
            mode = self.view_mode.currentData()
            self.preview.show_model(model, self.tree, lod, "lit" if mode == "real" else mode, self._selected, frame,
                                    reference=self.reference.currentData())
        parts = []
        for i, (size, _m) in enumerate(model.lods):
            n = model.triangles(i)
            txt = f"{n}"
            if n > BUDGETS[i]:
                txt = f"<span style='color:#f0b040'>{n}</span>"
            parts.append(txt if i != lod else f"<b>{txt}</b>")
        sizes = " / ".join(str(s) for s, _m in model.lods)
        warn = ""
        if any(model.triangles(i) > BUDGETS[i] for i in range(len(model.lods))):
            warn = f" Amber: above a stock-like budget ({' / '.join(map(str, BUDGETS))})."
        self.stats.setText(f"Height {model.height:.1f} m, crown radius {model.crown_radius:.1f} m. "
                           f"Triangles {' / '.join(parts)} at {sizes} px, then a billboard below "
                           f"{model.billboard} px.{warn}")

    def _show_real(self, model, frame=False):
        """Show the model in the Real view (False when it can't run: no moderngl / OpenGL 3.3)."""
        from src.ui.real_viewport import available
        ok, reason = available()
        if not ok:
            self.stats.setText(reason)
            return False
        from src.preview import studio
        if self.real_view is None:
            from src.ui.real_viewport import RealViewport
            self.real_view = RealViewport()
            self.real_view.status_changed.connect(lambda text: text and self.status.setText(text))
            self.view_stack.addWidget(self.real_view)
        rv, st = self.real_view, self._real
        if rv.error:
            self.stats.setText(rv.error)
            return False
        cat = self.service.catalog if self.service is not None else None
        rv.set_catalog(cat)
        self.view_stack.setCurrentWidget(rv)
        ref_kind = self.reference.currentData()
        key = (id(model), ref_kind, id(cat))
        if key == st["key"] and not frame:
            return True
        old = st["ref"]
        if model is not st["model"] or old is None or id(cat) != (st["key"] or (0, 0, 0))[2]:
            st["serial"] += 1
            ref = f"tree-editor:{st['serial']}"
            doc = copy.deepcopy(self.tree)
            vfs = cat.vfs if cat is not None else None
            rv.shape_sources[ref] = lambda m=model, d=doc, r=ref: studio.tree_shape(m, d, vfs, r)
        else:
            ref = old
        if st["plot"] is None or st["plot"][0] != id(cat):
            st["plot"] = (id(cat), studio.plot_terrain(cat))
        terrain = st["plot"][1]
        human = model.crown_radius + 2.0 if ref_kind in ("human", "both") else None
        scene = studio.studio_scene(ref, terrain, human_at=human)
        first = st["model"] is None
        if frame or first:
            S = terrain.size
            h = max(model.height, 1.0)
            # Looking away from the sun (front-lit, a little from the side so the crown has modelling)
            sun = scene.sky.sun_dir
            rv.camera.yaw = (float(np.degrees(np.arctan2(-sun[0], -sun[1]))) + 35.0) % 360.0
            rv.camera.pitch = -3.0
            rv.camera.fov = 45.0
            rv.show_scene(scene, (S / 2, S / 2, h * 0.48), max(h, 2.0 * model.crown_radius) * 1.9)
        else:
            rv.show_scene(scene)
        if old is not None and old != ref:
            rv.drop_shape(old)
        st.update(ref=ref, model=model, key=key)
        return True

    # -- actions ---------------------------------------------------------------------------------
    def _ask_name(self, title, default):
        existing = {t["name"] for t in lib.list_trees(self.project)}
        name, ok = QInputDialog.getText(self, title, "Tree name (also the forest item prefix):", text=default)
        if not ok or not name.strip():
            return None
        from src.assets.project_assets import safe_name
        name = safe_name(name)
        if name in existing:
            QMessageBox.warning(self, "Tree Editor", f"A tree named '{name}' already exists.")
            return None
        return name

    def new_tree(self):
        if not self._confirm_discard():
            return
        labels = [f"{sp.label} ({sp.form})" for sp in SPECIES.values()]
        label, ok = QInputDialog.getItem(self, "New Tree", "Start from template:", labels, 0, False)
        if not ok:
            return
        species = list(SPECIES)[labels.index(label)]
        name = self._ask_name("New Tree", f"my_{species}")
        if not name:
            return
        lib.save_tree(self.project, lib.new_tree(name, species))
        self.tree = None
        self.refresh_list(select=name)

    def duplicate_tree(self):
        if self.tree is None or not self._confirm_discard():
            return
        name = self._ask_name("Duplicate Tree", self.tree["name"] + "_copy")
        if not name:
            return
        t = lib.new_tree(name, self.tree.get("species", "oak"))
        for k in ("variants", "seed", "generators", "forces", "materials", "wind"):
            if k in self.tree:
                t[k] = copy.deepcopy(self.tree[k])
        lib.save_tree(self.project, t)
        self.tree = None
        self.refresh_list(select=name)

    def delete_tree(self):
        if self.tree is None:
            return
        name = self.tree["name"]
        if QMessageBox.question(self, "Delete Tree", f"Delete '{name}' and its built shapes and forest items? "
                                "Foliage nodes naming it will no longer place it.") != \
                QMessageBox.StandardButton.Yes:
            return
        lib.delete_tree(self.project, name)
        self.tree = self.saved = None
        self.refresh_list()
        if self.list.count() == 0:
            self._load(None)
        self._after_build()

    def build_current(self):
        if self.tree is None:
            return False
        from PyQt6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            lib.build_tree(self.project, self.tree)
        except Exception as e:      # disk errors, invalid graphs
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Tree Editor", f"Could not build '{self.tree['name']}':\n{e}")
            return False
        QApplication.restoreOverrideCursor()
        self.saved = copy.deepcopy(self.tree)
        self._update_status()
        self._after_build()
        return True

    def _after_build(self):
        lib.register_project(self.project)
        if self.service is not None:
            self.service.rescan()           # the catalog (preview, validation, export) sees the new files
        foliage = getattr(self.editor, "on_trees_changed", None)
        if foliage:
            foliage()

    def _use_menu(self):
        if self.tree is None:
            return
        from src.core.scene import EntityType
        from src.core.foliage import TIERS
        nodes = self.editor._entities_of_type((EntityType.FOLIAGE,), False)
        menu = QMenu(self)
        if not nodes:
            a = menu.addAction("No Foliage nodes in the scene")
            a.setEnabled(False)
        for node in nodes:
            sub = menu.addMenu(icons.node_icon(node), node.name)
            for tier in TIERS:
                prop = f"{tier} Item Types"
                a = sub.addAction(f"{tier}: add to Item Types")
                a.triggered.connect(lambda _c=False, n=node, pr=prop: self._assign(n, pr, append=True))
                b = sub.addAction(f"{tier}: replace Item Types")
                b.triggered.connect(lambda _c=False, n=node, pr=prop: self._assign(n, pr, append=False))
                sub.addSeparator()
        menu.exec(self.use_btn.mapToGlobal(self.use_btn.rect().bottomLeft()))

    def _assign(self, node, prop, append):
        if self._dirty() and not self.build_current():
            return
        from src.core.commands import PropertyChangeCommand
        name = self.tree["name"]
        cur = [t.strip() for t in str(node.get_property(prop) or "").split(",") if t.strip()]
        value = ", ".join(([t for t in cur if t != name] if append else []) + [name])
        self.editor.undo_stack.push(PropertyChangeCommand(node, prop, value, merge=False))
        self.status.setText(f"'{name}' set in {node.name} / {prop}")

    def closeEvent(self, event):
        if not self._confirm_discard():
            event.ignore()
            return
        for job in [self._job] + getattr(self, "_old_jobs", []):
            if job is not None:
                job.wait(5000)
        super().closeEvent(event)
