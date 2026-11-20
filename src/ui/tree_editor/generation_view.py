"""
Generation view of the Tree Editor (SpeedTree's Generation Editor): the generator hierarchy with node
counts, enable checkboxes, add / duplicate / delete / rename from the context menu, and drag and drop
to relink a generator (with its subtree) under another one. Below it, the scene's forces.
"""
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu,
                             QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QInputDialog)

from src.trees import graph, materials
from src.ui import icons
from src.ui.tree_editor.property_bar import _type_icon

ROLE = Qt.ItemDataRole.UserRole


class _Tree(QTreeWidget):
    """Drops relink through `on_drop(gid, new parent id, index)` instead of moving items itself."""

    def __init__(self, on_drop):
        super().__init__()
        self.on_drop = on_drop
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def dropEvent(self, e):
        src = self.currentItem()
        target = self.itemAt(e.position().toPoint())
        if src is None or target is None:
            e.ignore()
            return
        pos = self.dropIndicatorPosition()
        if pos == QAbstractItemView.DropIndicatorPosition.OnItem:
            parent, index = target, target.childCount()
        else:
            parent = target.parent()
            if parent is None:
                e.ignore()
                return
            index = parent.indexOfChild(target) + (1 if pos == QAbstractItemView.DropIndicatorPosition.BelowItem
                                                  else 0)
            if src.parent() is parent and parent.indexOfChild(src) < index:
                index -= 1
        e.setDropAction(Qt.DropAction.IgnoreAction)
        e.accept()
        self.on_drop(src.data(0, ROLE), parent.data(0, ROLE), index)


class GenerationView(QWidget):
    generator_selected = pyqtSignal(str)
    force_selected = pyqtSignal(str)

    def __init__(self, apply, parent=None):
        super().__init__(parent)
        self.apply = apply
        self.doc = None
        self.counts = {}
        self._filling = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        t = QLabel("Generators")
        t.setObjectName("title")
        head.addWidget(t)
        head.addStretch()
        self.add_btn = QPushButton(icons.icon("add"), "")
        self.add_btn.setToolTip("Add a generator under the selected one")
        self.add_btn.clicked.connect(self._add_menu)
        head.addWidget(self.add_btn)
        lay.addLayout(head)
        self.tree = _Tree(self._dropped)
        self.tree.setHeaderLabels(["Generator", "Nodes"])
        self.tree.setColumnWidth(0, 230)
        self.tree.setColumnWidth(1, 50)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context)
        self.tree.currentItemChanged.connect(self._current)
        self.tree.itemChanged.connect(self._item_changed)
        lay.addWidget(self.tree, 3)
        head = QHBoxLayout()
        t = QLabel("Forces")
        t.setObjectName("title")
        head.addWidget(t)
        head.addStretch()
        fadd = QPushButton(icons.icon("add"), "")
        fadd.setToolTip("Add a force")
        fadd.clicked.connect(self._add_force_menu)
        head.addWidget(fadd)
        self.fdel = QPushButton(icons.icon("delete"), "")
        self.fdel.setToolTip("Delete the selected force")
        self.fdel.clicked.connect(self._delete_force)
        head.addWidget(self.fdel)
        lay.addLayout(head)
        self.forces = QListWidget()
        self.forces.currentItemChanged.connect(self._force_current)
        lay.addWidget(self.forces, 1)

    # -- filling --
    def set_doc(self, doc, counts=None, select=None):
        self.doc = doc
        if counts is not None:
            self.counts = counts
        keep = select or self.current_id()
        fkeep = self.current_force()
        self._filling = True
        self.tree.clear()
        self.forces.clear()
        items = {}
        if doc:
            for g in graph.ordered(doc):
                parent = items.get(g.get("parent"))
                it = QTreeWidgetItem(parent if parent is not None else self.tree)
                it.setText(0, g["name"])
                it.setIcon(0, icons.icon(_type_icon(g["type"])))
                it.setData(0, ROLE, g["id"])
                it.setToolTip(0, f"{g['type']} generator. Drag onto another generator to grow on it; "
                                 "right-click for more.")
                flags = it.flags() | Qt.ItemFlag.ItemIsEditable
                if g["type"] != "Tree":
                    flags |= Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled
                    it.setCheckState(0, Qt.CheckState.Checked if g.get("enabled", True) else Qt.CheckState.Unchecked)
                else:
                    flags &= ~Qt.ItemFlag.ItemIsDragEnabled
                if not graph.CHILDREN.get(g["type"]):
                    flags &= ~Qt.ItemFlag.ItemIsDropEnabled
                it.setFlags(flags)
                items[g["id"]] = it
            for f in doc.get("forces", []):
                fi = QListWidgetItem(icons.icon("force"), f"{f['name']}  ({f.get('type')})")
                fi.setData(ROLE, f["id"])
                self.forces.addItem(fi)
        self.tree.expandAll()
        self._items = items
        self.update_counts(self.counts)
        if keep in items:
            self.tree.setCurrentItem(items[keep])
        elif fkeep:
            for i in range(self.forces.count()):
                if self.forces.item(i).data(ROLE) == fkeep:
                    self.forces.setCurrentRow(i)
        self._filling = False

    def update_counts(self, counts):
        self.counts = counts or {}
        for gid, it in getattr(self, "_items", {}).items():
            n = self.counts.get(gid)
            it.setText(1, "" if n is None else str(n))

    def current_id(self):
        it = self.tree.currentItem()
        return it.data(0, ROLE) if it is not None else None

    def current_force(self):
        it = self.forces.currentItem()
        return it.data(ROLE) if it is not None else None

    def select(self, gid):
        it = getattr(self, "_items", {}).get(gid)
        if it is not None:
            self.tree.setCurrentItem(it)

    # -- signals --
    def _current(self, cur, _prev):
        if cur is not None:
            self.forces.blockSignals(True)
            self.forces.setCurrentRow(-1)
            self.forces.blockSignals(False)
            self.generator_selected.emit(cur.data(0, ROLE))

    def _force_current(self, cur, _prev):
        if cur is not None:
            self.tree.blockSignals(True)
            self.tree.setCurrentItem(None)
            self.tree.blockSignals(False)
            self.force_selected.emit(cur.data(ROLE))

    def _item_changed(self, it, col):
        if self._filling or self.doc is None:
            return
        gid = it.data(0, ROLE)
        g = graph.by_id(self.doc).get(gid)
        if g is None:
            return
        name = it.text(0).strip() or g["name"]
        on = it.checkState(0) != Qt.CheckState.Unchecked if g["type"] != "Tree" else True
        # Applied after this signal returns: the edit rebuilds the tree widget, and deleting the item
        # Qt is still handling (mouse press / editor commit) crashes the app
        if name != g["name"]:
            self._later("Rename generator", lambda doc: graph.by_id(doc)[gid].update(name=name), None)
        elif on != g.get("enabled", True):
            self._later("Enable generator" if on else "Disable generator",
                        lambda doc: graph.by_id(doc)[gid].update(enabled=on), None)

    def _later(self, *args, **kw):
        QTimer.singleShot(0, lambda: self.apply(*args, **kw))

    def _dropped(self, gid, parent, index):
        if self.doc is None:
            return
        ids = graph.by_id(self.doc)
        g, p = ids.get(gid), ids.get(parent)
        if g is None or p is None or not graph.can_parent(p["type"], g["type"]):
            return
        self._later("Move generator", lambda doc: graph.move(doc, gid, parent, index), None, select=gid)

    # -- menus --
    def _add_menu(self):
        gid = self.current_id() or (graph.root(self.doc)["id"] if self.doc and graph.root(self.doc) else None)
        if gid is None:
            return
        m = self._add_actions(QMenu(self), gid)
        m.exec(self.add_btn.mapToGlobal(self.add_btn.rect().bottomLeft()))

    def _add_actions(self, menu, gid):
        g = graph.by_id(self.doc)[gid]
        kinds = graph.CHILDREN.get(g["type"], ())
        if not kinds:
            a = menu.addAction(f"A {g['type']} can't have children")
            a.setEnabled(False)
        for t in kinds:
            a = menu.addAction(icons.icon(_type_icon(t)), f"Add {t}")
            a.triggered.connect(lambda _c=False, tt=t, p=gid: self.add(tt, p))
        return menu

    def add(self, type_, parent):
        made = {}

        def fn(doc):
            g = graph.make_generator(doc, type_, parent, type_)
            if type_ == "Leaf":
                graph.set_value(g, "Mode", "Interval")
            if type_ == "Fruit":
                graph.set_value(g, "Mode", "Interval")
                graph.set_value(g, "Interval", 1.5)
                mats = doc.setdefault("materials", {})
                mat = graph.resolve(g)["Material"].v
                if mat not in mats:
                    mats[mat] = materials.plain_slot("fruit", (0.42, 0.55, 0.16))
            # Insert after the parent's subtree
            sub = [graph.by_id(doc)[parent]] + graph.descendants(doc, parent)
            at = max(doc["generators"].index(x) for x in sub) + 1
            doc["generators"].insert(at, g)
            made["id"] = g["id"]
        self.apply(f"Add {type_}", fn, None, select=lambda: made.get("id"))

    def _context(self, pos):
        it = self.tree.itemAt(pos)
        if it is None or self.doc is None:
            return
        gid = it.data(0, ROLE)
        g = graph.by_id(self.doc)[gid]
        m = QMenu(self)
        self._add_actions(m.addMenu(icons.icon("add"), "Add"), gid)
        m.addSeparator()
        ren = m.addAction(icons.icon("rename"), "Rename")
        dup = m.addAction(icons.icon("duplicate"), "Duplicate")
        dele = m.addAction(icons.icon("delete"), "Delete")
        for a in (dup, dele):
            a.setEnabled(g["type"] != "Tree")
        a = m.exec(self.tree.viewport().mapToGlobal(pos))
        if a is ren:
            self.tree.editItem(it, 0)
        elif a is dup:
            made = {}
            self.apply("Duplicate generator", lambda doc: made.update(id=graph.duplicate(doc, gid)["id"]), None,
                       select=lambda: made.get("id"))
        elif a is dele:
            self.apply("Delete generator", lambda doc: graph.remove(doc, gid), None)

    def _add_force_menu(self):
        if self.doc is None:
            return
        m = QMenu(self)
        for t in graph.FORCE_TYPES:
            a = m.addAction(icons.icon("force"), t)
            a.triggered.connect(lambda _c=False, tt=t: self.add_force(tt))
        m.exec(self.cursor().pos())

    def add_force(self, type_):
        made = {}

        def fn(doc):
            f = graph.new_force(doc, type_)
            doc.setdefault("forces", []).append(f)
            made["id"] = f["id"]
        self.apply(f"Add {type_} force", fn, None, select_force=lambda: made.get("id"))

    def _delete_force(self):
        fid = self.current_force()
        if fid:
            self.apply("Delete force", lambda doc: doc.__setitem__(
                "forces", [f for f in doc.get("forces", []) if f["id"] != fid]), None)
