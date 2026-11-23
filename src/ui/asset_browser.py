"""
Asset browser: source tree (project / game / user levels / mods), kind filter, search, thumbnail grid
and a live preview. Used by the Resources panel and by the resource picker dialog.
"""
from PyQt6.QtCore import Qt, QAbstractListModel, QModelIndex, QMimeData, QSize, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QComboBox, QCheckBox, QLabel,
                             QListView, QTreeWidget, QTreeWidgetItem, QSplitter, QToolButton, QAbstractItemView)

from src.assets.catalog import KIND_LABELS, spec_kinds
from src.ui.asset_service import placeholder_icon

ASSET_MIME = "application/x-terrano-asset"
MAX_RESULTS = 4000


class AssetListModel(QAbstractListModel):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.assets = []
        self._rows = {}
        service.thumbnail_ready.connect(self._on_thumb)

    def set_assets(self, assets):
        self.beginResetModel()
        self.assets = list(assets)
        self._rows = {self.service.thumb_key(a): i for i, a in enumerate(self.assets)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.assets)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.assets):
            return None
        a = self.assets[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return a.ref if a.kind == "groundcover" else a.name
        if role == Qt.ItemDataRole.DecorationRole:
            return self.service.thumbnail(a) or placeholder_icon()
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{a.name}\n{KIND_LABELS.get(a.kind, a.kind)} - {a.source_label}\n/{a.vpath}"
        if role == Qt.ItemDataRole.UserRole:
            return a
        return None

    def flags(self, index):
        f = super().flags(index)
        return f | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else f

    def mimeTypes(self):
        return [ASSET_MIME, "text/plain"]

    def mimeData(self, indexes):
        refs = [self.assets[i.row()].ref for i in indexes if i.isValid()]
        md = QMimeData()
        text = ", ".join(refs)
        md.setData(ASSET_MIME, text.encode("utf-8"))
        md.setText(text)
        return md

    def _on_thumb(self, key):
        row = self._rows.get(key)
        if row is not None:
            idx = self.index(row)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])


class AssetBrowser(QWidget):
    selection_changed = pyqtSignal(object)      # Asset or None
    activated = pyqtSignal(object)              # double-clicked Asset

    def __init__(self, service, spec=None, multi=False, show_preview=True, parent=None):
        super().__init__(parent)
        self.service = service
        self.fixed_kinds = spec_kinds(spec) if spec else None
        self.decal_spec = spec == "decal_material"
        self.scene_assets_provider = None       # callable -> set of Assets used by the scene

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        top = QHBoxLayout()
        top.setContentsMargins(4, 4, 4, 0)
        self.kind = QComboBox()
        kinds = self.fixed_kinds or tuple(KIND_LABELS)
        if len(kinds) > 1:
            self.kind.addItem("All Kinds", None)
        for k in kinds:
            self.kind.addItem(KIND_LABELS[k], k)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search name or path...")
        self.search.setClearButtonEnabled(True)
        from src.ui import icons
        self.search.addAction(icons.icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.decal_only = QCheckBox("Road/decal")
        self.decal_only.setToolTip("Only materials from road/decal folders or with line/road names")
        self.decal_only.setChecked(self.decal_spec)
        self.used_only = QCheckBox("Used in scene")
        self.used_only.setVisible(False)
        self.rescan_btn = QToolButton()
        self.rescan_btn.setIcon(icons.icon("refresh"))
        self.rescan_btn.setToolTip("Re-index the game, mods and project assets")
        self.rescan_btn.clicked.connect(service.rescan)
        top.addWidget(self.kind)
        top.addWidget(self.search, 1)
        top.addWidget(self.decal_only)
        top.addWidget(self.used_only)
        top.addWidget(self.rescan_btn)
        layout.addLayout(top)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.sources = QTreeWidget()
        self.sources.setHeaderHidden(True)
        self.sources.currentItemChanged.connect(lambda *_: self.refresh())
        self.splitter.addWidget(self.sources)

        self.model = AssetListModel(service, self)
        self.view = QListView()
        self.view.setModel(self.model)
        self.view.setViewMode(QListView.ViewMode.IconMode)
        self.view.setResizeMode(QListView.ResizeMode.Adjust)
        self.view.setMovement(QListView.Movement.Static)
        self.view.setIconSize(QSize(80, 80))
        self.view.setGridSize(QSize(104, 112))
        self.view.setUniformItemSizes(True)
        self.view.setWordWrap(True)
        self.view.setLayoutMode(QListView.LayoutMode.Batched)
        self.view.setBatchSize(200)
        self.view.setDragEnabled(True)
        self.view.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi
                                   else QAbstractItemView.SelectionMode.SingleSelection)
        self.view.selectionModel().currentChanged.connect(self._current_changed)
        self.view.doubleClicked.connect(lambda idx: self.activated.emit(idx.data(Qt.ItemDataRole.UserRole)))
        self.splitter.addWidget(self.view)

        self.preview = None
        if show_preview:
            from src.ui.asset_preview import AssetPreview
            self.preview = AssetPreview(service)
            self.splitter.addWidget(self.preview)
            self.splitter.setSizes([150, 420, 260])
        else:
            self.splitter.setSizes([150, 500])
        layout.addWidget(self.splitter, 1)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setContentsMargins(4, 0, 4, 2)
        layout.addWidget(self.status)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        self.decal_only.toggled.connect(lambda _v: self.refresh())
        self.used_only.toggled.connect(lambda _v: self.refresh())

        service.catalog_changed.connect(self.rebuild)
        service.scan_progress.connect(self._on_progress)
        self._kind_changed()
        self.rebuild()

    # -- sources ---------------------------------------------------------------------------------
    def set_scene_assets_provider(self, fn):
        self.scene_assets_provider = fn
        self.used_only.setHidden(fn is None)

    def rebuild(self):
        cur = self.sources.currentItem()
        cur_key = cur.data(0, Qt.ItemDataRole.UserRole) if cur else None
        self.sources.blockSignals(True)
        self.sources.clear()
        counts = {}
        kinds = self.fixed_kinds
        for a in self.service.catalog.assets:
            if kinds and a.kind not in kinds:
                continue
            counts[a.source_id] = counts.get(a.source_id, 0) + 1
        all_item = QTreeWidgetItem([f"All Sources ({sum(counts.values()):,})"])
        all_item.setData(0, Qt.ItemDataRole.UserRole, None)
        self.sources.addTopLevelItem(all_item)
        groups = {}
        for kind, label in (("project", "Project"), ("game", "Game"), ("user_level", "User Levels"),
                            ("mod", "Mods")):
            srcs = [s for s in self.service.catalog.vfs.sources if s.kind == kind and counts.get(s.id)]
            if not srcs:
                continue
            g = QTreeWidgetItem([f"{label} ({sum(counts[s.id] for s in srcs):,})"])
            g.setData(0, Qt.ItemDataRole.UserRole, ("kind", kind))
            self.sources.addTopLevelItem(g)
            groups[kind] = g
            if kind != "project":
                for s in sorted(srcs, key=lambda s: (s.id != "game:common", s.label.lower())):
                    it = QTreeWidgetItem([f"{s.label} ({counts[s.id]:,})"])
                    it.setData(0, Qt.ItemDataRole.UserRole, ("id", s.id))
                    g.addChild(it)
        for kind in ("project", "game"):
            if kind in groups:
                groups[kind].setExpanded(True)
        # restore selection
        target = all_item
        if cur_key is not None:
            it = self._find_source_item(cur_key)
            target = it or all_item
        self.sources.setCurrentItem(target)
        self.sources.blockSignals(False)
        self.refresh()

    def _find_source_item(self, key):
        for i in range(self.sources.topLevelItemCount()):
            top = self.sources.topLevelItem(i)
            if top.data(0, Qt.ItemDataRole.UserRole) == key:
                return top
            for j in range(top.childCount()):
                if top.child(j).data(0, Qt.ItemDataRole.UserRole) == key:
                    return top.child(j)
        return None

    def select_source(self, source_id):
        it = self._find_source_item(("id", source_id))
        if it is not None:
            self.sources.setCurrentItem(it)

    # -- filtering -------------------------------------------------------------------------------
    def _kind_changed(self):
        k = self.kind.currentData()
        kinds = (k,) if k else (self.fixed_kinds or tuple(KIND_LABELS))
        self.decal_only.setHidden("material" not in kinds)
        self.refresh()

    def current_kinds(self):
        k = self.kind.currentData()
        return (k,) if k else self.fixed_kinds

    def refresh(self):
        if not hasattr(self, "model"):
            return
        cat = self.service.catalog
        it = self.sources.currentItem()
        key = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        source_id = key[1] if key and key[0] == "id" else None
        source_kind = key[1] if key and key[0] == "kind" else None
        only = None
        if not self.used_only.isHidden() and self.used_only.isChecked() and self.scene_assets_provider:
            only = set(self.scene_assets_provider())
        decal = not self.decal_only.isHidden() and self.decal_only.isChecked()
        res = cat.query(self.current_kinds(), source_id=source_id, text=self.search.text(), decal_only=decal,
                        source_kind=source_kind, only=only)
        if source_id is None:
            # Many levels and mods ship copies of the same asset: show the one a level would use
            best = {}
            for a in res:
                k = (a.kind, a.ref.lower())     # GroundCover refs are level-qualified: all kept
                cur = best.get(k)
                if cur is None or cat.rank(a) < cat.rank(cur):
                    best[k] = a
            res = list(best.values())
        more = len(res) > MAX_RESULTS
        res = res[:MAX_RESULTS]
        res.sort(key=lambda a: a.name.lower())
        self.model.set_assets(res)
        if self.service.scanning and not self.service.scanned:
            self.status.setText("Indexing BeamNG content...")
        elif not self.service.install_dir:
            self.status.setText("BeamNG install not found - set it in Edit > Preferences.")
        else:
            self.status.setText(f"{len(res):,}{'+' if more else ''} assets"
                                + (" (refine the search to see more)" if more else ""))

    def _on_progress(self, i, n, label):
        if n:
            self.status.setText(f"Indexing BeamNG content... {i}/{n} {label}")

    # -- selection -------------------------------------------------------------------------------
    def _current_changed(self, cur, _prev):
        a = cur.data(Qt.ItemDataRole.UserRole) if cur.isValid() else None
        if self.preview is not None:
            self.preview.show_asset(a)
        self.selection_changed.emit(a)

    def selected_assets(self):
        return [i.data(Qt.ItemDataRole.UserRole) for i in self.view.selectionModel().selectedIndexes()]

    def current_asset(self):
        idx = self.view.currentIndex()
        return idx.data(Qt.ItemDataRole.UserRole) if idx.isValid() else None
