"""Asset Browser dock: browse game / mod / project assets and assign them to the selected node's fields."""
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QMenu, QApplication

from src.assets.catalog import spec_kinds
from src.core.commands import PropertyChangeCommand
from src.ui.asset_browser import AssetBrowser
from src.ui import icons


class AssetBrowserPanel(QWidget):
    def __init__(self, service, editor_window=None, parent=None):
        super().__init__(parent)
        self.service = service
        self.editor_window = editor_window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.browser = AssetBrowser(service, multi=True)
        self.browser.set_scene_assets_provider(self.scene_assets)
        lay.addWidget(self.browser)
        view = self.browser.view
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(self._menu)

    # -- scene references ------------------------------------------------------------------------
    def resource_fields(self, entity):
        """[(property name, spec, multi)] of an entity's asset fields."""
        return [(name, d["resource"], d.get("multi", False)) for name, d in entity.properties.items()
                if d.get("resource")]

    def scene_assets(self):
        """Assets referenced by any node in the scene."""
        ew = self.editor_window
        out = set()
        if ew is None:
            return out
        stack = [ew.root_terrain]
        while stack:
            e = stack.pop()
            stack.extend(e.get_children())
            for name, spec, multi in self.resource_fields(e):
                for _v, _s, a in self.service.check_list(spec, e.get_property(name), multi):
                    if a is not None:
                        out.add(a)
        return out

    # -- context menu ----------------------------------------------------------------------------
    def _menu(self, pos):
        assets = [a for a in self.browser.selected_assets() if a is not None]
        if not assets:
            return
        menu = QMenu(self)
        entity = getattr(getattr(self.editor_window, "inspector", None), "current_entity", None)
        if entity is not None:
            fields = [(n, s, m) for n, s, m in self.resource_fields(entity)
                      if all(a.kind in spec_kinds(s) for a in assets) and entity.properties[n].get("visible", True)]
            if fields:
                sub = menu.addMenu(icons.node_icon_for_type(entity.entity_type), f"Assign to '{entity.name}'")
                for name, spec, multi in fields:
                    if multi:
                        act = QAction(f"{name} (add)", self)
                        act.triggered.connect(lambda _c=False, n=name: self.assign(entity, n, assets, True))
                        sub.addAction(act)
                        act = QAction(f"{name} (replace)", self)
                        act.triggered.connect(lambda _c=False, n=name: self.assign(entity, n, assets, False))
                        sub.addAction(act)
                    else:
                        act = QAction(name, self)
                        act.triggered.connect(lambda _c=False, n=name: self.assign(entity, n, assets[:1], False))
                        sub.addAction(act)
            else:
                act = menu.addAction(f"No matching fields on '{entity.name}'")
                act.setEnabled(False)
        menu.addSeparator()
        copy_ref = QAction(icons.icon("copy"), "Copy Reference", self)
        copy_ref.triggered.connect(lambda: QApplication.clipboard().setText(", ".join(a.ref for a in assets)))
        menu.addAction(copy_ref)
        copy_path = QAction(icons.icon("copy"), "Copy Definition Path", self)
        copy_path.triggered.connect(lambda: QApplication.clipboard().setText(
            "\n".join("/" + a.vpath for a in assets)))
        menu.addAction(copy_path)
        menu.exec(self.browser.view.viewport().mapToGlobal(pos))

    def assign(self, entity, name, assets, append):
        refs = [a.ref for a in assets]
        if append:
            cur = [v.strip() for v in str(entity.get_property(name)).split(",") if v.strip()]
            refs = cur + [r for r in refs if r not in cur]
        value = ", ".join(dict.fromkeys(refs))
        if value != entity.get_property(name) and self.editor_window is not None:
            self.editor_window.undo_stack.push(PropertyChangeCommand(entity, name, value, merge=False))
