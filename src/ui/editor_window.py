import sys
import os
import numpy as np
from PyQt6.QtWidgets import (QApplication, QMainWindow, QDockWidget, QStatusBar, QLabel, QProgressBar, QWidget,
                             QMenuBar, QMenu, QInputDialog, QMessageBox, QDialog, QListWidget, QDialogButtonBox, QVBoxLayout, QPushButton,
                             QToolBar, QUndoView, QTreeWidget, QTreeWidgetItem, QSplitter)
from PyQt6.QtCore import Qt, QTimer, QSettings, QSize, QUrl
from PyQt6.QtGui import QAction, QActionGroup, QUndoStack, QKeySequence, QDesktopServices

from src.core.scene import TerrainEntity
from src.core.terrain_data import TerrainData
from src.ui.panels.hierarchy import HierarchyPanel
from src.ui.panels.inspector import InspectorPanel
from src.ui.panels.export import ExportPanel
from src.ui.viewport import TerrainViewport
from src.ui.heightmap_viewport import HeightmapViewport
from src.core.roads import CLASS_COLORS, resample_polyline
from src.ui.road_editor import RoadEditController
from src.ui.terrain_worker import TerrainWorker
from src.ui.panels.resources import ResourcesPanel
from src.ui import icons
from src.ui.widgets.progress_indicator import QProgressIndicator
from src.core.project import ProjectManager
from src.core.scene import EntityType
from PyQt6.QtWidgets import QFileDialog

class EditorWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Terrano")
        self.resize(1920, 900)
        # Enable Tabbed Docks (and keep nested/animated)
        self.setDockOptions(self.dockOptions() |
                            QMainWindow.DockOption.AllowNestedDocks |
                            QMainWindow.DockOption.AllowTabbedDocks |
                            QMainWindow.DockOption.AnimatedDocks)
        # Data Persistence
        self.settings = QSettings("SleekSoft", "TerranoEditor")

        # Data Model
        self.root_terrain = TerrainEntity()

        # We also need the raw TerrainData for the Viewport to render
        self.render_data = TerrainData(size=512)

        # Project Management
        self.project_manager = ProjectManager()

        # BeamNG asset library (game content, mods, project assets), indexed in the background
        from src.ui.asset_service import AssetService
        self.asset_service = AssetService(self.settings)

        # Undo Stack
        self.undo_stack = QUndoStack(self)

        # Threading: at most one worker runs at a time. A request made while one is running
        # cancels it and sets pending_update; the next run starts once it has exited.
        self.terrain_worker = None
        self.pending_update = False
        self.initial_fit_done = False

        # Debounce timer (wait for user to stop adjusting before regenerating)
        self.update_timer = QTimer()
        self.update_timer.setSingleShot(True)
        self.update_timer.timeout.connect(self.reprocess_terrain)

        # Mask preview is computed on the UI thread; coalesce bursts of change signals
        self.ground_solo = {}   # Ground Cover id -> (isolated layer id, "Painted" | "Weight"): debug view only
        self.mask_view_timer = QTimer()
        self.mask_view_timer.setSingleShot(True)
        self.mask_view_timer.timeout.connect(self.update_mask_view)

        # Draw Mode State
        self.is_drawing_mode = False
        self.is_road_edit_mode = False
        self.export_lock = False     # an export thread reads the entities: no regeneration meanwhile

        self.init_ui()

        # Connect Signals
        # Use itemSelectionChanged to capture programmatic changes (Undo/Redo) too
        self.hierarchy.tree.itemSelectionChanged.connect(self.on_selection_changed)

        # Listen to entity structure changes (add/remove/reorder)
        # We assume the HierarchyPanel emits structure_changed on the root for Drag/Drop
        # But we also need to catch additions/removals if they happen elsewhere?
        # For now, HierarchyPanel actions trigger root.structure_changed.
        self.root_terrain.structure_changed.connect(self.schedule_update)
        # Also mark project as dirty when structure changes
        self.root_terrain.structure_changed.connect(self.mark_dirty)

        self.root_terrain.changed.connect(self.schedule_update)
        # Also mark dirty on property changes
        self.root_terrain.changed.connect(self.mark_dirty)
        self.root_terrain.media_changed.connect(self.mark_dirty)

        # Also need to listen to undo stack for changes?
        # Undo/Redo modifies scene -> triggers signals -> marks dirty.
        # But we could also just mark dirty on any undo stack change if simpler.
        # Actually signals are safer.

        self.update_title()

        # Connect mesh stats
        self.viewport_3d.mesh_stats_changed.connect(self.update_mesh_stats)

        # Generate initial terrain
        self.reprocess_terrain()

        # Index BeamNG assets in the background (cached; only changed zips are re-read)
        self.asset_service.rescan()

    def init_ui(self):
        # 1. Dock Viewports (No Central Widget)
        # The viewports are the central widget (3D | 2D in a splitter); every other panel docks around them
        self.setDockNestingEnabled(True)
        # Side panels run the full window height; viewports and the asset browser sit between them
        for corner, area in ((Qt.Corner.TopLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea),
                             (Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea),
                             (Qt.Corner.TopRightCorner, Qt.DockWidgetArea.RightDockWidgetArea),
                             (Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)):
            self.setCorner(corner, area)

        # 3D Scene
        self.viewport_3d = TerrainViewport(self.render_data, on_paint_callback=self.on_paint)
        self.road_editor = RoadEditController(self.undo_stack, self.refresh_road_overlay)
        from src.ui.site_editor import SiteEditController
        self.site_editor = SiteEditController(self.undo_stack, self.refresh_road_overlay)
        from src.ui.prop_editor import PropEditController
        self.prop_editor = PropEditController(self.undo_stack, self.refresh_road_overlay,
                                              on_selection=lambda: self.inspector.build_ui(),
                                              on_live=self._prop_live)
        self.prop_editor.height_fn = self.viewport_3d.terrain_height
        self.active_editor = None         # road_editor, site_editor or prop_editor while editing
        # A mode toolbar over a stack: the editor view and the (lazily created) Real preview
        from PyQt6.QtWidgets import QStackedWidget
        self.view_stack = QStackedWidget()
        self.view_stack.addWidget(self.viewport_3d)
        self.real_viewport = None
        self.view_mode = "editor"
        scene_box = QWidget()
        scene_layout = QVBoxLayout(scene_box)
        scene_layout.setContentsMargins(0, 0, 0, 0)
        scene_layout.setSpacing(0)
        scene_layout.addWidget(self._build_view_toolbar())
        scene_layout.addWidget(self.view_stack, 1)
        self.scene_box = scene_box

        # 2D Heightmap
        try:
             self.viewport_2d = HeightmapViewport(self.render_data, on_paint_callback=self.on_paint)
        except TypeError:
             self.viewport_2d = HeightmapViewport(self.render_data)

        self.view_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.view_splitter.setObjectName("ViewSplitter")
        self.view_splitter.setChildrenCollapsible(False)
        for w in (scene_box, self.viewport_2d):
            w.setMinimumSize(120, 80)
            self.view_splitter.addWidget(w)
        self.view_splitter.setSizes([1000, 1000])
        self.setCentralWidget(self.view_splitter)
        # Window menu toggles for the two views (they aren't docks)
        self.act_show_3d = self._view_toggle("3D Scene", "viewport_3d", scene_box)
        self.act_show_2d = self._view_toggle("2D Heightmap", "viewport_2d", self.viewport_2d)

        # 2. Hierarchy (Dock Left)
        self.dock_hierarchy = QDockWidget("Component Browser", self)
        self.dock_hierarchy.setObjectName("Hierarchy")
        self.hierarchy = HierarchyPanel(self.root_terrain, self.undo_stack)
        self.dock_hierarchy.setWidget(self.hierarchy)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_hierarchy)

        # 3. Inspector (Dock Right)
        self.dock_inspector = QDockWidget("Properties", self)
        self.dock_inspector.setObjectName("Inspector")
        # Pass resource_manager and EDITOR reference
        self.inspector = InspectorPanel(self.undo_stack, resource_manager=self.project_manager.resource_manager, editor_window=self)
        self.inspector.save_preset_callback = self.on_save_preset # Callback
        self.dock_inspector.setWidget(self.inspector)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_inspector)

        # 3b. Export Panel (Dock Right, Tabbed with Inspector)
        self.dock_export = QDockWidget("Export", self)
        self.dock_export.setObjectName("Export")
        self.export_panel = ExportPanel(editor_window=self)
        self.dock_export.setWidget(self.export_panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_export)

        # Tabify Export with Inspector
        self.tabifyDockWidget(self.dock_inspector, self.dock_export)

        # 3b'. Level Media (Dock Right, tabbed with Export): pictures and spawn points for Create Level
        from src.ui.panels.level_media_panel import LevelMediaPanel
        self.dock_level_media = QDockWidget("Level Media", self)
        self.dock_level_media.setObjectName("LevelMedia")
        self.level_media_panel = LevelMediaPanel(self)
        self.dock_level_media.setWidget(self.level_media_panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_level_media)
        self.tabifyDockWidget(self.dock_export, self.dock_level_media)
        self.dock_inspector.raise_()

        # 3c. Resources (Dock Left, Tabbed with Hierarchy usually or Bottom)
        self.dock_resources = QDockWidget("Resources", self)
        self.dock_resources.setObjectName("Resources")
        # We need to access project_manager from editor
        self.resources_panel = ResourcesPanel(self.project_manager.resource_manager, self)
        self.dock_resources.setWidget(self.resources_panel)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_resources)

        # Refresh Inspector Presets when resources change
        self.project_manager.resource_manager.resources_changed.connect(lambda: self.inspector.set_entity(self.inspector.current_entity))

        # Tabify with Hierarchy
        self.tabifyDockWidget(self.dock_hierarchy, self.dock_resources)

        # 3d. Asset Browser (Dock Bottom): BeamNG game / mod / project assets
        from src.ui.panels.asset_browser_panel import AssetBrowserPanel
        self.dock_assets = QDockWidget("Asset Browser", self)
        self.dock_assets.setObjectName("AssetBrowser")
        self.asset_browser = AssetBrowserPanel(self.asset_service, self)
        self.dock_assets.setWidget(self.asset_browser)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.dock_assets)
        self.project_manager.resource_manager.resources_changed.connect(
            lambda: self.asset_service.set_project_dir(self.project_manager.current_project_path))
        self.project_manager.resource_manager.resources_changed.connect(self._register_trees)
        self.asset_service.scan_progress.connect(self._on_asset_scan_progress)
        self.asset_service.catalog_changed.connect(self._on_assets_indexed)

        # 3e. Undo history (tabbed with Resources)
        self.dock_history = QDockWidget("History", self)
        self.dock_history.setObjectName("History")
        self.history_view = QUndoView(self.undo_stack)
        self.history_view.setEmptyLabel("Opened project")
        self.history_view.setCleanIcon(icons.icon("save"))
        self.dock_history.setWidget(self.history_view)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_history)
        self.tabifyDockWidget(self.dock_resources, self.dock_history)
        self.dock_hierarchy.raise_()

        for dock, glyph in ((self.dock_hierarchy, "hierarchy"), (self.dock_inspector, "properties"),
                            (self.dock_export, "export"), (self.dock_level_media, "camera"),
                            (self.dock_resources, "preset"),
                            (self.dock_assets, "library"), (self.dock_history, "history")):
            dock.setWindowIcon(icons.icon(glyph))
            dock.toggleViewAction().setIcon(icons.icon(glyph))

        # 4. Status Bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        self.lbl_verts = QLabel("Verts: 0")
        self.lbl_faces = QLabel("Faces: 0")
        self.lbl_cursor = QLabel("")
        self.lbl_cursor.setMinimumWidth(240)
        self.lbl_cursor.setToolTip("World position and height under the cursor")
        self.status_bar.addWidget(self.lbl_verts)
        self.status_bar.addWidget(self.lbl_faces)
        self.status_bar.addWidget(self.lbl_cursor)
        self.viewport_3d.cursor_moved.connect(self._on_cursor_3d)
        self.viewport_2d.cursor_moved.connect(self._on_cursor_2d)

        self.lbl_unsaved = QLabel()
        self.lbl_unsaved.setToolTip("Unsaved changes")
        self.status_bar.addPermanentWidget(self.lbl_unsaved)

        self.status_label = QLabel("Ready")

        # Custom Spinner
        self.progress_indicator = QProgressIndicator()
        self.progress_indicator.hide()

        # Add to right side (Permanent widgets)
        # Order: Spinner then Label (Left to Right)
        self.status_bar.addPermanentWidget(self.progress_indicator)
        self.status_bar.addPermanentWidget(self.status_label)

        # Set initial dock sizes
        # self.dock_hierarchy.setMinimumWidth(300)
        # self.dock_inspector.setMinimumWidth(350)

        # 5. Menu Bar and toolbar
        self.create_menu_bar()
        self.resizeDocks([self.dock_hierarchy, self.dock_inspector], [300, 400], Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_assets], [280], Qt.Orientation.Vertical)
        self._default_state = self.saveState()
        self._default_views = self._views_state()

        # 6. Restore Session
        state = self.settings.value("window/state")
        geom = self.settings.value("window/geometry")
        if state and geom:
            self.restoreState(state)
            self.restoreGeometry(geom)
            self._place_new_docks(state)
            self._restore_views(self._load_views("window"))

    def _place_new_docks(self, state):
        """Docks added after a saved layout was made (missing from its state) go to their default
        place instead of wherever Qt leaves them."""
        try:
            raw = bytes(state)
        except TypeError:
            return
        if "LevelMedia".encode("utf-16-be") not in raw:
            self.dock_level_media.setFloating(False)
            self.tabifyDockWidget(self.dock_export, self.dock_level_media)
            self.dock_inspector.raise_()

    # --- Central views (3D Scene | 2D Heightmap splitter) ---

    def _view_toggle(self, text, glyph, widget):
        act = QAction(icons.icon(glyph), text, self)
        act.setCheckable(True)
        act.setChecked(True)
        act.toggled.connect(widget.setVisible)
        return act

    def _views_state(self):
        """(splitter sizes state, which views are shown) for layouts and Reset Layout."""
        return (self.view_splitter.saveState(),
                "".join("1" if a.isChecked() else "0" for a in (self.act_show_3d, self.act_show_2d)))

    def _restore_views(self, views):
        if not views:
            return
        splitter, shown = views
        if splitter:
            self.view_splitter.restoreState(splitter)
        if shown and len(shown) == 2:
            self.act_show_3d.setChecked(shown[0] == "1")
            self.act_show_2d.setChecked(shown[1] == "1")

    def _save_views(self, prefix):
        splitter, shown = self._views_state()
        self.settings.setValue(f"{prefix}/views", splitter)
        self.settings.setValue(f"{prefix}/views_shown", shown)

    def _load_views(self, prefix):
        splitter = self.settings.value(f"{prefix}/views")
        return (splitter, str(self.settings.value(f"{prefix}/views_shown", "11"))) if splitter else None

    def _action(self, text, glyph=None, slot=None, shortcut=None, tip=None, checkable=False):
        act = QAction(text, self)
        if glyph:
            act.setIcon(icons.icon(glyph))
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        if tip:
            act.setToolTip(tip)
            act.setStatusTip(tip)
        act.setCheckable(checkable)
        if slot is not None:
            (act.toggled if checkable else act.triggered).connect(slot)
        return act

    def create_menu_bar(self):
        menu_bar = self.menuBar()
        A = self._action

        # -- File --
        self.new_action = A("&New Project", "new", self.new_project, "Ctrl+N")
        self.open_action = A("&Open Project...", "open", self.open_project_dialog, "Ctrl+O")
        self.save_action = A("&Save", "save", self.save_project, "Ctrl+S")
        self.save_as_action = A("Save &As...", "save_as", self.save_project_as, "Ctrl+Shift+S")
        self.export_all_action = A("Export &All...", "export", self.export_all_dialog, "Ctrl+E",
                                   "Export the heightmap, masks, roads, foliage and ground cover")
        self.import_asset_action = A("&Import Asset...", "import", self.import_asset_dialog,
                                     tip="Import a model, terrain material or forest item into the project")
        self.tree_editor_action = A("&Tree Editor...", "foliage", self.tree_editor_dialog,
                                    tip="Design procedural trees and build them into the project's assets")
        self.new_level_action = A("Create BeamNG &Level...", "package", self.create_beamng_level_dialog,
                                  "Ctrl+Shift+B", "Build a complete BeamNG level from this project")
        self.beamng_action = A("Export into Existing &BeamNG Level...", "export", self.export_beamng_dialog,
                               tip="Write terrain, roads and objects into an existing level folder")
        file_menu = menu_bar.addMenu("&File")
        for act in (self.new_action, self.open_action, self.save_action, self.save_as_action):
            file_menu.addAction(act)
        file_menu.addSeparator()
        for act in (self.export_all_action, self.import_asset_action, self.tree_editor_action, self.new_level_action,
                    self.beamng_action):
            file_menu.addAction(act)
        file_menu.addSeparator()
        self.recent_menu = file_menu.addMenu(icons.icon("recent"), "Open &Recent")
        self.update_recent_menu()
        file_menu.addSeparator()
        file_menu.addAction(A("E&xit", "exit", self.close, "Ctrl+Q"))

        # -- Edit --
        edit_menu = menu_bar.addMenu("&Edit")
        self.undo_action = self.undo_stack.createUndoAction(self, "&Undo")
        self.undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self.undo_action.setIcon(icons.icon("undo"))
        self.redo_action = self.undo_stack.createRedoAction(self, "&Redo")
        self.redo_action.setShortcuts([QKeySequence(QKeySequence.StandardKey.Redo), QKeySequence("Ctrl+Shift+Z")])
        self.redo_action.setIcon(icons.icon("redo"))
        edit_menu.addAction(self.undo_action)
        edit_menu.addAction(self.redo_action)
        edit_menu.addSeparator()
        from src.ui.panels.hierarchy import build_add_menu
        add_menu = edit_menu.addMenu(icons.icon("add"), "Add &Node")
        build_add_menu(add_menu, self.hierarchy.add_entity_to_selection)
        h = self.hierarchy
        for act in (h.rename_action, h.duplicate_action, h.copy_action, h.paste_action, h.toggle_action,
                    h.up_action, h.down_action, h.delete_action):
            edit_menu.addAction(act)
        edit_menu.aboutToShow.connect(h.update_ui_state)
        edit_menu.addSeparator()
        edit_menu.addAction(A("Preferences...", "settings", self.show_preferences, "Ctrl+,"))
        edit_menu.addAction(A("Rescan BeamNG Assets", "refresh", self.asset_service.rescan,
                              tip="Re-index the game, mods and project assets"))

        # -- View --
        view_menu = menu_bar.addMenu("&View")
        self.fit_action = A("Fit to View", "fit", self.fit_to_view, "F", "Frame the terrain in both views")
        view_menu.addAction(self.fit_action)
        view_menu.addSeparator()
        self.road_overlay_action = A("Road Overlay", "overlay_road", self.set_road_overlay_visible, "1",
                                     "Show road centrelines, bridges and destinations", checkable=True)
        self.foliage_overlay_action = A("Foliage Overlay", "overlay_foliage", self.set_foliage_overlay_visible, "2",
                                        "Show trees, shrubs and rocks", checkable=True)
        self.water_overlay_action = A("Water", "overlay_water", self.set_water_overlay_visible, "3",
                                      "Show rivers, lakes and sea", checkable=True)
        self.roadside_overlay_action = A("Roadside Overlay", "overlay_roadside", self.set_roadside_overlay_visible,
                                         "4", "Show guardrails, poles and signs", checkable=True)
        for act in (self.road_overlay_action, self.foliage_overlay_action, self.water_overlay_action,
                    self.roadside_overlay_action):
            act.blockSignals(True)
            act.setChecked(True)
            act.blockSignals(False)
            view_menu.addAction(act)

        # -- Window --
        self.window_menu = menu_bar.addMenu("&Window")
        self.window_menu.aboutToShow.connect(self.update_window_menu)

        # -- Help --
        help_menu = menu_bar.addMenu("&Help")
        help_menu.addAction(A("&Keyboard Shortcuts", "keyboard", self.show_shortcuts, "F1"))
        help_menu.addAction(A("&About Terrano", "info", self.show_about))

        # -- Main toolbar (same actions as the menus) --
        tb = QToolBar("Main Toolbar", self)
        tb.setObjectName("MainToolbar")
        tb.setIconSize(QSize(18, 18))
        groups = ((self.new_action, self.open_action, self.save_action),
                  (self.undo_action, self.redo_action),
                  (self.fit_action, self.road_overlay_action, self.foliage_overlay_action,
                   self.water_overlay_action, self.roadside_overlay_action),
                  (self.export_all_action, self.new_level_action))
        for i, group in enumerate(groups):
            if i:
                tb.addSeparator()
            for act in group:
                tb.addAction(act)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self.main_toolbar = tb
        self.update_window_menu()
        self._update_tooltips()
        self.undo_stack.indexChanged.connect(lambda _i: self._update_tooltips())

    def _update_tooltips(self):
        """Toolbar tooltips: the action's text (undo/redo name the edit) plus its shortcut."""
        for act in self.main_toolbar.actions():
            if act.isSeparator():
                continue
            keys = act.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            text = act.text().replace("&", "")
            act.setToolTip(f"{text} ({keys})" if keys else text)

    def _docks(self):
        return (self.dock_hierarchy, self.dock_inspector,
                self.dock_export, self.dock_level_media, self.dock_resources, self.dock_history, self.dock_assets)

    def update_window_menu(self):
        self.window_menu.clear()
        self.window_menu.addAction(self.act_show_3d)
        self.window_menu.addAction(self.act_show_2d)
        for dock in self._docks():
            self.window_menu.addAction(dock.toggleViewAction())
        tb = self.main_toolbar.toggleViewAction()
        tb.setIcon(icons.icon("layout"))
        self.window_menu.addAction(tb)
        self.window_menu.addSeparator()
        self.window_menu.addAction(self._action("Save Layout As...", "save", self.save_layout_dialog))
        self.window_menu.addAction(self._action("Manage Layouts...", "settings", self.manage_layouts_dialog))
        self.window_menu.addAction(self._action("Reset Layout", "reset", self.reset_layout,
                                                tip="Restore the default panel arrangement"))
        layouts = self.settings.value("layouts/list", [], type=list)
        if isinstance(layouts, list) and layouts:
            self.window_menu.addSection("Layouts")
            for name in layouts:
                act = QAction(icons.icon("layout"), name, self)
                act.triggered.connect(lambda checked, n=name: self.load_layout(n))
                self.window_menu.addAction(act)

    def reset_layout(self):
        self.restoreState(self._default_state)
        for dock in self._docks():
            dock.show()
        self._restore_views(self._default_views)
        self.main_toolbar.show()
        self.dock_hierarchy.raise_()
        self.dock_inspector.raise_()
        self.status_label.setText("Layout reset.")

    def save_layout_dialog(self):
        name, ok = QInputDialog.getText(self, "Save Layout", "Layout Name:")
        if ok and name:
            self.save_layout(name)

    def save_layout(self, name):
        # 1. Update List
        layouts = self.settings.value("layouts/list", [], type=list)
        if not isinstance(layouts, list): layouts = []

        if name not in layouts:
            layouts.append(name)
            self.settings.setValue("layouts/list", layouts)

        # 2. Save State
        self.settings.setValue(f"layouts/{name}/state", self.saveState())
        self.settings.setValue(f"layouts/{name}/geometry", self.saveGeometry())
        self._save_views(f"layouts/{name}")

        self.status_label.setText(f"Layout '{name}' saved.")

    def load_layout(self, name):
        state = self.settings.value(f"layouts/{name}/state")
        geom = self.settings.value(f"layouts/{name}/geometry")

        if state and geom:
            self.restoreState(state)
            self.restoreGeometry(geom)
            self._place_new_docks(state)
            self._restore_views(self._load_views(f"layouts/{name}"))
            self.status_label.setText(f"Layout '{name}' loaded.")
        else:
            self.status_label.setText(f"Error loading layout '{name}'.")

    def manage_layouts_dialog(self):
        dialog = ManageLayoutsDialog(self.settings, self)
        dialog.exec()
        # Refresh menu handled by aboutToShow

    def show_about(self):
        import platform
        from PyQt6.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
        from src import version as v
        from src.core import backend
        if backend.HAS_CUPY:
            try:
                import cupy
                name = cupy.cuda.runtime.getDeviceProperties(0)["name"]
                name = name.decode() if isinstance(name, bytes) else name
                compute = f"GPU (CUDA) &middot; {name}"
            except Exception:
                compute = "GPU (CUDA)"
        else:
            compute = "CPU (NumPy)"

        def link(url, text):
            return f'<a href="{url}">{text}</a>'

        box = QMessageBox(self)
        box.setWindowTitle("About Terrano")
        box.setIconPixmap(icons.app_icon().pixmap(96, 96))
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            f"<h2 style='margin-bottom: 0'>Terrano</h2>"
            f"<p style='margin-top: 2px'>Version {v.__version__}</p>"
            "<p>Procedural terrain editor for BeamNG.drive: heightmaps, erosion, roads, rivers and lakes, "
            "settlements, foliage, procedural trees and ground cover, exported as ready-to-drive levels.</p>"
            f"<p>Created by <b>{v.AUTHOR}</b><br>"
            f"{link(v.GITHUB_URL, 'GitHub')} &nbsp;&middot;&nbsp; "
            f"{link(v.INSTAGRAM_URL, 'Instagram')} &nbsp;&middot;&nbsp; "
            f"{link(v.REPO_URL, 'Source code')}</p>")
        box.setInformativeText(
            f"<small>Compute: {compute}<br>"
            f"Python {platform.python_version()} &middot; Qt {QT_VERSION_STR} &middot; PyQt {PYQT_VERSION_STR}"
            f"<br>{platform.system()} {platform.release()}</small>")
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)   # opens links
        box.exec()

    def show_shortcuts(self):
        ShortcutsDialog(self).exec()

    # --- Status bar cursor readout -----------------------------------------------------------

    def _show_cursor(self, x, z, y=None):
        s = float(self.render_data.scale) / 2.0
        if not (-s <= x <= s and -s <= z <= s):
            self.lbl_cursor.setText("")
            return
        if y is None:
            y = float(self.viewport_3d.terrain_height([x], [z])[0])
        self.lbl_cursor.setText(f"x {x:,.1f}   z {z:,.1f}   height {y:,.1f} m")

    def _on_cursor_3d(self, hit):
        if hit is None:
            self.lbl_cursor.setText("")
        else:
            self._show_cursor(float(hit[0]), float(hit[2]), float(hit[1]))

    def _on_cursor_2d(self, pos):
        if pos is None or self.render_data is None or self.render_data.heightmap is None:
            self.lbl_cursor.setText("")
        else:
            self._show_cursor(float(pos[0]), float(pos[1]))

    def update_mesh_stats(self, v_count, f_count):
        self.lbl_verts.setText(f"Verts: {v_count:,}")
        self.lbl_faces.setText(f"Faces: {f_count:,}")


    # --- 3D scene modes: Editor | Real preview ---------------------------------------------

    def _build_view_toolbar(self):
        from PyQt6.QtWidgets import QToolButton, QButtonGroup, QHBoxLayout, QComboBox, QFrame
        from src.ui.real_viewport import available
        from src.exporters.beamng_level import SKY_PRESETS
        bar = QFrame()
        bar.setObjectName("viewToolbar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(4, 2, 4, 2)
        h.setSpacing(2)

        def tool(text, icon_name, tip, checkable=True):
            b = QToolButton()
            b.setText(text)
            b.setIcon(icons.icon(icon_name))
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.setAutoRaise(True)
            h.addWidget(b)
            return b

        self.mode_editor_btn = tool("Editor", "viewport_3d", "Editor view: heightmap with overlays, painting and "
                                    "road editing")
        self.mode_real_btn = tool("Real", "real", "Real preview: the level as BeamNG renders it (terrain "
                                  "materials, road decals, models, water, grass, sky)")
        group = QButtonGroup(bar)
        group.setExclusive(True)
        group.addButton(self.mode_editor_btn)
        group.addButton(self.mode_real_btn)
        self.mode_editor_btn.setChecked(True)
        ok, why = available()
        if not ok:
            self.mode_real_btn.setEnabled(False)
            self.mode_real_btn.setToolTip(why)
        self.mode_editor_btn.clicked.connect(lambda: self.set_view_mode("editor"))
        self.mode_real_btn.clicked.connect(lambda: self.set_view_mode("real"))

        self.real_controls = []
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        h.addWidget(sep)
        self.real_controls.append(sep)
        self.fly_btn = tool("Fly", "fly", "Fly camera (F): WASD/QE to move, right-drag to look, Shift for speed")
        self.fly_btn.toggled.connect(lambda on: self.real_viewport and self.real_viewport.set_fly(on))
        self.eye_btn = tool("Eye height", "eye_height", "Keep the fly camera 1.5 m above the ground, like a driver")
        self.eye_btn.toggled.connect(self._set_eye_height)
        match = tool("From Editor", "match_view", "Copy the editor view's camera exactly: position, rotation "
                     "and field of view",
                     checkable=False)
        match.clicked.connect(self._match_editor_camera)
        layers = tool("Layers", "eye", "Show or hide parts of the preview", checkable=False)
        layers.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(layers)
        self.real_layer_actions = {}
        for key, label in (("terrain", "Terrain"), ("roads", "Road decals"), ("objects", "Models (foliage, "
                           "roadside, bridges)"), ("water", "Water"), ("grass", "Grass"), ("shadows", "Shadows")):
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(True)
            act.toggled.connect(lambda on, k=key: self._set_real_layer(k, on))
            self.real_layer_actions[key] = act
        menu.addSeparator()
        stats = menu.addAction("Frame statistics")
        stats.setCheckable(True)
        stats.toggled.connect(self._set_real_stats)
        layers.setMenu(menu)
        image = tool("Image", "settings", "Tone mapping, exposure, ambient occlusion and anti-aliasing of the "
                     "preview", checkable=False)
        image.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        image.setMenu(self._build_image_menu(image))
        self.sound_btn = tool("Sound", "mute", "Ambient sound of the Ambience nodes (stand-in samples; the game "
                              "plays its own FMOD events). Click to toggle; the arrow sets the volume")
        self.sound_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.sound_btn.setMenu(self._build_sound_menu(self.sound_btn))
        self.sound_btn.toggled.connect(self._set_sound)
        self.sky_combo = QComboBox()
        self.sky_combo.addItems(list(SKY_PRESETS))
        self.sky_combo.setCurrentText("Afternoon")             # NewLevelOptions' default
        self.sky_combo.setToolTip("Sky preset for the preview (Create BeamNG Level uses the one chosen there)")
        self.sky_combo.currentTextChanged.connect(lambda _t: self.schedule_real_preview())
        h.addWidget(self.sky_combo)
        capture = tool("Capture", "camera", "Level pictures and spawn points for Create BeamNG Level (Level Media "
                       "panel)", checkable=False)
        capture.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        cmenu = QMenu(capture)
        cmenu.addAction(icons.icon("camera"), "Add Level Picture",
                        lambda: self._level_media_action("capture_preview"))
        cmenu.addAction(icons.icon("spawn"), "Add Spawn Point Here", lambda: self._level_media_action("add_spawn"))
        cmenu.addSeparator()
        cmenu.addAction(icons.icon("refresh"), "Retake Selected Level Picture",
                        lambda: self._level_media_action("retake_preview"))
        cmenu.addAction(icons.icon("image"), "Capture Selected Spawn Point's Picture",
                        lambda: self._level_media_action("capture_spawn_picture"))
        cmenu.addSeparator()
        guide = cmenu.addAction("Frame Guide")
        guide.setCheckable(True)
        guide.setChecked(self.settings.value("real/frame_guide", "false") == "true")
        guide.setToolTip("Dim the view outside what a level picture contains (4:3)")
        guide.toggled.connect(lambda on: (self.settings.setValue("real/frame_guide", "true" if on else "false"),
                                          self._update_frame_guide()))
        self.frame_guide_action = guide
        capture.setMenu(cmenu)
        self.real_controls += [self.fly_btn, self.eye_btn, match, layers, image, self.sound_btn, self.sky_combo, capture]
        h.addStretch(1)
        for w in self.real_controls:
            w.setVisible(False)
        return bar

    def _build_sound_menu(self, parent):
        from PyQt6.QtWidgets import QWidgetAction, QHBoxLayout
        from src.ui.widgets.value_field import ValueField
        menu = QMenu(parent)
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.addWidget(QLabel("Volume %"))
        field = ValueField(float(self.settings.value("real/volume", 70.0)), 0.0, 100.0, is_float=True, decimals=0,
                           step=5)
        field.setMinimumWidth(90)
        field.valueChanged.connect(self._set_sound_volume)
        lay.addWidget(field)
        act = QWidgetAction(menu)
        act.setDefaultWidget(box)
        menu.addAction(act)
        self.sound_volume_field = field
        return menu

    def _ambience_player(self):
        if getattr(self, "ambience_player", None) is None:
            from src.ui.ambience_player import AmbiencePlayer
            self.ambience_player = AmbiencePlayer(self, self.ambience_entities, self)
            self.ambience_player.set_volume(float(self.settings.value("real/volume", 70.0)) / 100.0)
        return self.ambience_player

    def _set_sound(self, on):
        self.sound_btn.setIcon(icons.icon("sound" if on else "mute"))
        player = self._ambience_player()
        if not player.set_enabled(on):
            self.sound_btn.blockSignals(True)
            self.sound_btn.setChecked(False)
            self.sound_btn.setIcon(icons.icon("mute"))
            self.sound_btn.blockSignals(False)
            self.status_label.setText(f"No audio output for the preview: {player.error or 'unavailable'}")
            return
        if on and not self.ambience_entities():
            self.status_label.setText("Add an Ambience node to hear the level's ambient sound")

    def _set_sound_volume(self, v):
        self.settings.setValue("real/volume", float(v))
        if getattr(self, "ambience_player", None) is not None:
            self.ambience_player.set_volume(float(v) / 100.0)

    # Real preview image settings: QSettings key, default, Renderer.settings key
    IMAGE_SETTINGS = (("real/tonemap", "GT7", "tonemap"), ("real/auto_exposure", True, "auto_exposure"),
                      ("real/ev", 0.0, "ev"), ("real/ao", True, "ao"), ("real/taa", True, "taa"))

    def _image_setting(self, key):
        qkey, default, _k = next(t for t in self.IMAGE_SETTINGS if t[2] == key)
        v = self.settings.value(qkey, default)
        if isinstance(default, bool):
            return v if isinstance(v, bool) else str(v).lower() in ("true", "1")
        if isinstance(default, float):
            try:
                return float(v)
            except (TypeError, ValueError):
                return default
        return str(v)

    def _set_image_setting(self, key, value):
        qkey = next(t[0] for t in self.IMAGE_SETTINGS if t[2] == key)
        self.settings.setValue(qkey, value)
        if self.real_viewport is not None:
            self.real_viewport.set_image_setting(key, value)

    def _build_image_menu(self, parent):
        from src.preview.post import TONEMAPPERS
        menu = QMenu(parent)
        tm = menu.addMenu("Tone mapping")
        group = QActionGroup(tm)
        tips = {"GT7": "Gran Turismo 7's tone mapper (BeamNG.drive uses it since 0.39)",
                "ACES": "ACES filmic fit (BeamNG.drive before 0.39)", "Neutral": "Plain luminance roll-off"}
        for name in TONEMAPPERS:
            act = tm.addAction(name)
            act.setCheckable(True)
            act.setToolTip(tips.get(name, ""))
            act.setChecked(self._image_setting("tonemap") == name)
            group.addAction(act)
            act.triggered.connect(lambda _c, n=name: self._set_image_setting("tonemap", n))
        tm.setToolTipsVisible(True)
        auto = menu.addAction("Auto exposure")
        auto.setCheckable(True)
        auto.setChecked(self._image_setting("auto_exposure"))
        auto.toggled.connect(lambda on: self._set_image_setting("auto_exposure", bool(on)))
        ev = menu.addMenu("Exposure compensation")
        evg = QActionGroup(ev)
        for step in (-2.0, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0):
            act = ev.addAction(f"{step:+.1f} EV" if step else "0 EV")
            act.setCheckable(True)
            act.setChecked(abs(self._image_setting("ev") - step) < 1e-3)
            evg.addAction(act)
            act.triggered.connect(lambda _c, v=step: self._set_image_setting("ev", v))
        menu.addSeparator()
        for key, label in (("ao", "Ambient occlusion"), ("taa", "Temporal anti-aliasing")):
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._image_setting(key))
            act.toggled.connect(lambda on, k=key: self._set_image_setting(k, bool(on)))
        return menu

    def set_view_mode(self, mode):
        """Switch the 3D scene between the editor view and the Real preview."""
        if mode == self.view_mode:
            return
        if mode == "real":
            if self.is_drawing_mode:
                self.stop_drawing()
            if self.active_editor is not self.prop_editor:     # props are edited in the Real view too
                self.stop_road_edit()
            if self.real_viewport is None:
                from src.ui.real_viewport import RealViewport
                self.real_viewport = RealViewport()
                self.real_viewport.status_changed.connect(
                    lambda text: text and self.status_label.setText(text))
                self.real_viewport.fly_toggled = self._on_real_fly_toggled
                self.real_viewport.show_axes = True
                for _q, _d, key in self.IMAGE_SETTINGS:
                    self.real_viewport.image_settings[key] = self._image_setting(key)
                self.view_stack.addWidget(self.real_viewport)
                self._update_frame_guide()
            self._sync_real_camera()
            sky = (getattr(self.root_terrain, "beamng_level", None) or {}).get("sky")
            if sky and not getattr(self, "_sky_from_project", False):
                self.sky_combo.blockSignals(True)
                self.sky_combo.setCurrentText(sky)
                self.sky_combo.blockSignals(False)
                self._sky_from_project = True
            self.real_viewport.set_catalog(self.asset_service.catalog if self.asset_service.scanned else None)
            self.view_stack.setCurrentWidget(self.real_viewport)
            self.view_mode = "real"
            self.schedule_real_preview()
            self.real_viewport.edit = self.prop_editor if self.active_editor is self.prop_editor else None
            self.real_viewport.setFocus()
        else:
            self._sync_editor_camera()
            self.view_stack.setCurrentWidget(self.viewport_3d)
            self.view_mode = "editor"
        for w in self.real_controls:
            w.setVisible(mode == "real")
        self.mode_real_btn.setChecked(mode == "real")
        self.mode_editor_btn.setChecked(mode != "real")

    def _level_media_action(self, name):
        """Run a Level Media panel action from the Real toolbar (and show the panel)."""
        self.dock_level_media.show()
        self.dock_level_media.raise_()
        getattr(self.level_media_panel, name)()

    def _update_frame_guide(self):
        rv = self.real_viewport
        if rv is None:
            return
        action = getattr(self, "frame_guide_action", None)
        rv.set_frame_guide(action is not None and action.isChecked())

    def _editor_camera_state(self):
        """(center, distance, azimuth, elevation, fov) of the editor's 3D view camera."""
        cam = self.viewport_3d.view.camera
        return (tuple(float(v) for v in cam.center), float(cam.distance or 1500.0), float(cam.azimuth),
                float(cam.elevation), float(cam.fov))

    def _sync_real_camera(self):
        """Editor -> Real"""
        try:
            state = self._editor_camera_state()
            if state == getattr(self, "_synced_camera", None):
                return
            *orbit, fov = state
            self.real_viewport.sync_from_editor(*orbit, float(self.render_data.scale), fov=fov)
            self._synced_camera = state
        except Exception:
            import traceback
            traceback.print_exc()

    def _match_editor_camera(self):
        """Real toolbar 'From Editor'"""
        rv = self.real_viewport
        if rv is None:
            return
        state = self._editor_camera_state()
        *orbit, fov = state
        rv.sync_from_editor(*orbit, float(self.render_data.scale), fov=fov, exact=True)
        self._synced_camera = state
        if not rv.camera.eye_height and self.eye_btn.isChecked():
            self.eye_btn.blockSignals(True)
            self.eye_btn.setChecked(False)
            self.eye_btn.blockSignals(False)
        rv.setFocus()

    def _sync_editor_camera(self):
        """Real -> editor when switching back to the editor view."""
        rv = self.real_viewport
        if rv is None:
            return
        try:
            center, distance, azimuth, elevation = rv.editor_camera(float(self.render_data.scale))
            cam = self.viewport_3d.view.camera
            cam.center = center
            cam.distance = distance
            cam.azimuth = azimuth
            cam.elevation = elevation
            cam.fov = float(rv.camera.fov)
            self.viewport_3d.canvas.update()
            self._synced_camera = self._editor_camera_state()
        except Exception:
            import traceback
            traceback.print_exc()

    def _on_real_fly_toggled(self, on):
        self.fly_btn.blockSignals(True)
        self.fly_btn.setChecked(on)
        self.fly_btn.blockSignals(False)

    def _set_eye_height(self, on):
        if self.real_viewport is None:
            return
        self.real_viewport.set_eye_height(on)
        if on:
            self._on_real_fly_toggled(True)

    def _set_real_layer(self, key, on):
        rv = self.real_viewport
        if rv is not None and rv.renderer is not None:
            rv.renderer.show[key] = bool(on)
            rv.update()

    def _set_real_stats(self, on):
        if self.real_viewport is not None:
            self.real_viewport.show_fps = bool(on)
            self.real_viewport.update()

    def schedule_real_preview(self):
        """Rebuild the Real preview from the current terrain and nodes (only while it is shown)."""
        rv = self.real_viewport
        if rv is None or self.view_mode != "real":
            return
        saved = getattr(self.root_terrain, "beamng_level", None) or {}
        base = saved.get("base_material") or self.settings.value("beamng/base_material", "Grass") or "Grass"
        args = (self.render_data.heightmap.copy(), float(self.render_data.scale), self.road_entities(),
                self.foliage_entities(), self.ground_cover_entities(), self.water_entities(),
                self.roadside_entities())
        kwargs = {"catalog": self.asset_service.catalog if self.asset_service.scanned else None,
                  "sky": self.sky_combo.currentText(), "base_material": base,
                  "building_entities": self.building_entities()}
        rv.schedule_rebuild(args, kwargs)

    def fit_to_view(self):
        """Reset cameras to fit content"""
        # Fit 3D
        if self.viewport_3d:
            self.viewport_3d.reset_camera()

        # Fit 2D
        if self.viewport_2d:
            self.viewport_2d.reset_camera()


    def on_selection_changed(self):
        # Get selected items
        items = self.hierarchy.tree.selectedItems()
        if not items:
            self.inspector.set_entity(None)
            self.export_panel.set_entity(None)
            self.viewport_2d.set_mask(None)
            if hasattr(self, 'viewport_3d'):
                self.viewport_3d.set_mask(None)
            return

        item = items[0]

        # The HierarchyPanel now stores IDs, not objects.
        # Use helper method to retrieve the entity.
        entity = self.hierarchy.get_entity_from_item(item)
        if not entity:
            self.inspector.set_entity(None)
            self.viewport_2d.set_mask(None)
            return

        self.inspector.set_entity(entity)
        self.export_panel.set_entity(entity)

        # We need to listen to changes on ANY selected entity to update the view
        try:
            entity.changed.disconnect(self.on_current_entity_changed)
        except:
             try:
                 # Try disconnecting old direct connection if it exists
                 entity.changed.disconnect(self.schedule_update)
             except:
                 pass

        entity.changed.connect(self.on_current_entity_changed)

        self.update_mask_view()

    def on_current_entity_changed(self):
        """Handle changes from the currently selected entity"""
        # If drawing, we handle updates manually in on_paint to avoid lag
        if self.is_drawing_mode:
            return

        self.schedule_update()  # also schedules the mask preview

    def schedule_mask_view(self, delay_ms=50):
        """Debounced update_mask_view (one change can emit several signals)"""
        if not self.mask_view_timer.isActive():
            self.mask_view_timer.start(delay_ms)

    def update_mask_view(self):
        """Check if selected entity is a mask and update 2D viewport"""
        entity = self.inspector.current_entity
        if entity and entity.entity_type == EntityType.GROUND_COVER:
            # Colour preview of the painted materials (recolours instantly; repaints after regeneration)
            solo, mode = self.ground_solo.get(entity.id, (None, "Painted"))
            rgb = entity.preview(max_resolution=1024, solo=solo, mode=mode)
            self.viewport_2d.set_mask(rgb)
            if hasattr(self, 'viewport_3d'):
                self.viewport_3d.set_mask(rgb)
        elif entity and entity.entity_type == EntityType.AMBIENCE:
            # Sound zones by class, river ribbons and shore emitters
            rgb = entity.preview(max_resolution=512)
            self.viewport_2d.set_mask(rgb)
            if hasattr(self, 'viewport_3d'):
                self.viewport_3d.set_mask(rgb)
        elif entity and entity.entity_type == EntityType.MASK:
            # Generate mask preview
            # We need the terrain size and resolution
            # Resolution comes from root terrain
            res = int(self.root_terrain.get_property("Resolution"))
            size = self.root_terrain.get_property("Size")

            # Pass heightmap for Feature masks
            if hasattr(self, 'render_data') and self.render_data.heightmap is not None:
                heightmap = self.render_data.heightmap
                mask = entity.generate_mask(heightmap, size)
            else:
                # Fallback
                mask = entity.generate_mask((res, res), size)

            self.viewport_2d.set_mask(mask)
            if hasattr(self, 'viewport_3d'):
                self.viewport_3d.set_mask(mask)
        else:
            self.viewport_2d.set_mask(None)
            if hasattr(self, 'viewport_3d'):
                self.viewport_3d.set_mask(None)

    def schedule_update(self):
        """Debounce terrain updates - wait 300ms after last change"""

        # Update Hierarchy Visuals
        if self.inspector.current_entity:
             ent = self.inspector.current_entity
             if ent.id in self.hierarchy.items_map:
                 item = self.hierarchy.items_map[ent.id]
                 self.hierarchy.update_item_style(item, ent)

        self.schedule_mask_view()

        # Pause update if drawing
        if self.is_drawing_mode:
            return

        self.update_timer.stop()
        self.update_timer.start(300)  # 300ms debounce

    def reprocess_terrain(self):
        """Generate terrain in background thread"""
        if self.export_lock:         # run once the export is done
            self.pending_update = True
            return
        # UI Feedback
        self.status_label.setText("Generating Terrain...")
        self.progress_indicator.startAnimation()

        # Never run two workers concurrently: they would compete for CPU/GPU and race on
        # the entity caches. Cancel the running one; _on_worker_finished starts the next.
        if self.terrain_worker is not None and self.terrain_worker.isRunning():
            self.terrain_worker.stop()
            self.pending_update = True
            return

        self._start_worker()

    def _start_worker(self):
        self.pending_update = False
        worker = TerrainWorker(self.root_terrain)
        worker.result_ready.connect(self.on_terrain_generated)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        self.terrain_worker = worker
        worker.start()

    def _on_worker_finished(self, worker):
        """QThread.finished: the thread has exited (completed, cancelled or failed)"""
        worker.deleteLater()
        if worker is self.terrain_worker:
            self.terrain_worker = None
        if self.pending_update:
            self._start_worker()
        else:
            self.progress_indicator.stopAnimation()

    def on_terrain_generated(self, heightmap, phys_size, elapsed_time=0.0):
        """Called when background terrain generation completes"""

        # Check if resolution or scale changed
        if self.render_data.heightmap.shape != heightmap.shape or self.render_data.scale != phys_size:
            # New container; set_data below rebuilds the viewports
            self.render_data = TerrainData(size=heightmap.shape[0], scale=phys_size)
            self.render_data.heightmap[:] = heightmap
            self.viewport_3d.set_data(self.render_data)
            self.viewport_2d.set_data(self.render_data)
        else:
            self.render_data.heightmap[:] = heightmap
            self.viewport_3d.update_mesh()
            self.viewport_2d.update_image()

        self.refresh_road_overlay()
        self.refresh_foliage_overlay()
        self.refresh_water_overlay()
        self.refresh_roadside_overlay()
        self.schedule_real_preview()

        # Feature masks depend on the heightmap: refresh the preview against the new one
        ent = self.inspector.current_entity
        if ent is not None and ent.entity_type == EntityType.MASK and ent.get_property("Type") == "Feature":
            self.schedule_mask_view()
        elif ent is not None and ent.entity_type in (EntityType.GROUND_COVER, EntityType.AMBIENCE):
            self.schedule_mask_view()  # repainted / re-placed: refresh the colour preview

        # UI Feedback
        self.status_label.setText(f"Ready ({elapsed_time*1000:.1f} ms)")
        if not self.pending_update:
            self.progress_indicator.stopAnimation()

        # Initial Fit
        if not self.initial_fit_done:
            self.fit_to_view()
            self.fit_to_view()  # second pass as before (one-time; may settle layout)
            self.initial_fit_done = True

    def start_drawing(self):
        if not self.inspector.current_entity: return
        ent = self.inspector.current_entity
        if ent.entity_type != EntityType.MASK or ent.get_property("Type") != "Draw":
            return

        self.set_view_mode("editor")
        self.is_drawing_mode = True
        self.status_label.setText("DRAW MODE: Left Click to Paint. Stop to exit.")

        # Sync Brush Size and Visibility
        if hasattr(self, 'viewport_3d'):
             self.viewport_3d.brush_radius = ent.get_property("Brush Size")
             self.viewport_3d.set_brush_visible(True)

        # Lock UI
        self.dock_hierarchy.setDisabled(True)
        self.dock_resources.setDisabled(True)

        # Refresh Inspector to show Stop button
        self.inspector.build_ui()

    def stop_drawing(self):
        self.is_drawing_mode = False
        self.status_label.setText("Ready")

        # Disable Brush Cursor
        if hasattr(self, 'viewport_3d'):
             self.viewport_3d.set_brush_visible(False)
             # Ensure final mask state is visible
             if hasattr(self.viewport_3d, 'force_mask_update'):
                 self.viewport_3d.force_mask_update()

        self.dock_hierarchy.setDisabled(False)
        self.dock_resources.setDisabled(False)

        # Create Undo Command?
        # Drawing operations modify the mask data directly.
        # We might want to snapshot the mask data before/after for undo?
        # For now, no undo for brush strokes (complex).

        self.inspector.build_ui()

        # Trigger terrain update
        self.schedule_update()
        # Force update
        self.reprocess_terrain()

    def on_paint(self, world_x, world_z, radius):
        if not self.is_drawing_mode: return False

        ent = self.inspector.current_entity
        if not ent: return False

        # DEBUG
        # print(f"Paint Event: pos=({world_x:.2f}, {world_z:.2f}), radius={radius}")

        # Get properties (Override radius with Brush Size)
        # Radius passed from viewport might be cursor size, but we trust the Property
        strength = ent.get_property("Brush Strength")
        opacity = ent.get_property("Brush Opacity")
        brush_size = ent.get_property("Brush Size")
        terrain_size = self.root_terrain.get_property("Size")

        # Sync Brush Size
        if hasattr(self, 'viewport_3d'):
             self.viewport_3d.brush_radius = brush_size

        ent.paint(world_x, world_z, brush_size, strength, opacity, terrain_size=terrain_size)

        # Update Preview (Optimized)
        if hasattr(self, 'viewport_3d'):
             # Direct update with raw data to avoid overhead
             self.viewport_3d.set_mask(ent.mask_data)

        # No need to call this explicitly; entity.changed signal triggers schedule_update -> update_mask_view
        # if hasattr(self, 'update_mask_view'):
        #    self.update_mask_view()

        return True


    # --- Roads -------------------------------------------------------------------

    def road_entities(self, enabled_only=True):
        return self._entities_of_type(EntityType.ROAD, enabled_only)

    def ground_cover_entities(self, enabled_only=True):
        return self._entities_of_type(EntityType.GROUND_COVER, enabled_only)

    def foliage_entities(self, enabled_only=True):
        return self._entities_of_type(EntityType.FOLIAGE, enabled_only)

    def water_entities(self, enabled_only=True):
        return self._entities_of_type(EntityType.WATER, enabled_only)

    def roadside_entities(self, enabled_only=True):
        return self._entities_of_type(EntityType.ROADSIDE, enabled_only)

    def ambience_entities(self, enabled_only=True):
        return self._entities_of_type(EntityType.AMBIENCE, enabled_only)

    def building_entities(self, enabled_only=True):
        """Buildings and Props nodes in pipeline order: both hold `lots`, exported and previewed alike."""
        return self._entities_of_type((EntityType.BUILDINGS, EntityType.PROPS), enabled_only)

    # --- Water / roadside overlays --------------------------------------------------

    def set_water_overlay_visible(self, visible):
        self.viewport_3d.show_water_overlay = visible
        self.refresh_water_overlay()

    def refresh_water_overlay(self):
        if not hasattr(self, 'viewport_3d'):
            return
        vp = self.viewport_3d
        waters = self.water_entities()
        if not waters or not vp.show_water_overlay:
            vp.set_water_overlay()
            return
        from src.core.water import merge_water
        m = max((w.water.level_map.shape[0] for w in waters if w.water.level_map is not None), default=0)
        level, _wet = merge_water(waters, m) if m else (None, None)
        if level is not None:
            # Rivers are drawn as lines; the surface mesh covers standing water
            level = level.copy()
        rivers = []
        for w in waters:
            for r in w.water.rivers:
                step = max(1, len(r.points) // 1500)
                rivers.append(np.column_stack([r.points[::step, 0], r.surface[::step] + 0.3, r.points[::step, 1]]))
        vp.set_water_overlay(level, self.root_terrain.get_property("Size"), rivers)

    def set_roadside_overlay_visible(self, visible):
        self.viewport_3d.show_roadside_overlay = visible
        self.refresh_roadside_overlay()

    def refresh_roadside_overlay(self):
        if not hasattr(self, 'viewport_3d'):
            return
        from src.core.roadside import CATEGORY_COLORS
        vp = self.viewport_3d
        pts, cols, segs, seg_cols = [], [], [], []
        for ent in self.roadside_entities():
            for cat, items in ent.roadside.categories.items():
                if len(items) == 0:
                    continue
                y = np.array(items.z, dtype=np.float64)
                ground = np.isnan(y)
                if ground.any():
                    y[ground] = vp.terrain_height(items.xz[ground, 0], items.xz[ground, 1])
                rgba = np.asarray(CATEGORY_COLORS[cat], np.float32)
                rail = items.length > 0
                if rail.any():
                    half = 0.5 * items.length[rail]
                    yaw, pitch = items.yaw[rail], items.pitch[rail]
                    d = np.column_stack([np.cos(yaw) * np.cos(pitch), np.sin(pitch), np.sin(yaw) * np.cos(pitch)])
                    c = np.column_stack([items.xz[rail, 0], y[rail] + 0.8, items.xz[rail, 1]])
                    segs.append(np.stack([c - d * half[:, None], c + d * half[:, None]], axis=1))
                    seg_cols.append(np.tile(rgba, (int(rail.sum()), 1)))
                other = ~rail
                if other.any():
                    pts.append(np.column_stack([items.xz[other, 0], y[other] + 2.0, items.xz[other, 1]]))
                    cols.append(np.tile(rgba, (int(other.sum()), 1)))
        vp.set_roadside_overlay(np.vstack(pts) if pts else None, np.vstack(cols) if cols else None,
                                np.vstack(segs) if segs else None, np.vstack(seg_cols) if seg_cols else None)

    def _entities_of_type(self, entity_type, enabled_only=True):
        """Entities of a type (or a tuple of types) in pipeline order."""
        types = entity_type if isinstance(entity_type, tuple) else (entity_type,)
        out = []
        def walk(e):
            if enabled_only and not e.get_property("Enabled"):
                return
            if e.entity_type in types:
                out.append(e)
            for c in e.get_children():
                walk(c)
        walk(self.root_terrain)
        return out

    # --- Foliage -----------------------------------------------------------------

    def set_foliage_overlay_visible(self, visible):
        self.viewport_3d.show_foliage_overlay = visible
        self.refresh_foliage_overlay()

    def refresh_foliage_overlay(self):
        if not hasattr(self, 'viewport_3d'):
            return
        from src.core.foliage import TIER_COLORS, TIER_MARKER_SIZE
        vp = self.viewport_3d
        if not vp.show_foliage_overlay or vp.terrain_data is None or vp.terrain_data.heightmap is None:
            vp.set_foliage_overlay()
            return
        pts, cols, sizes = [], [], []
        for ent in self.foliage_entities():
            for name, tier in ent.foliage.tiers.items():
                if len(tier) == 0:
                    continue
                y = vp.terrain_height(tier.xz[:, 0], tier.xz[:, 1])
                pts.append(np.column_stack([tier.xz[:, 0], y + 1.0 * tier.scale, tier.xz[:, 1]]))
                cols.append(np.tile(np.asarray(TIER_COLORS[name], np.float32), (len(tier), 1)))
                sizes.append(TIER_MARKER_SIZE[name] * tier.scale * np.where(tier.group == 1, 2.5, 1.0))  # boulders
        if not pts:
            vp.set_foliage_overlay()
            return
        vp.set_foliage_overlay(np.vstack(pts), np.vstack(cols), np.concatenate(sizes))

    def start_road_edit(self):
        """Edit a Road Network's hand-placed roads, a Settlement node's sites or a Props node's objects."""
        ent = self.inspector.current_entity
        editors = {EntityType.ROAD: self.road_editor, EntityType.SETTLEMENT: self.site_editor,
                   EntityType.PROPS: self.prop_editor}
        if ent is None or ent.entity_type not in editors:
            return
        if ent.entity_type != EntityType.PROPS:
            self.set_view_mode("editor")
        self.is_road_edit_mode = True
        self.active_editor = editors[ent.entity_type]
        self.active_editor.attach(ent)
        self.viewport_3d.road_edit = self.active_editor
        if self.real_viewport is not None:
            self.real_viewport.edit = self.prop_editor if self.active_editor is self.prop_editor else None
        if self.view_mode == "real" and self.real_viewport is not None:
            self.real_viewport.setFocus()
        else:
            self.viewport_3d.canvas.native.setFocus()
        self.dock_hierarchy.setDisabled(True)
        self.dock_resources.setDisabled(True)
        if ent.entity_type == EntityType.ROAD:
            self.status_label.setText("ROAD EDIT: click to add points, right-click/Enter to finish a road, "
                                      "drag a handle to move it, Del to delete, Backspace to undo a point")
        elif ent.entity_type == EntityType.PROPS:
            self.status_label.setText("PROP EDIT: click to place the node's Asset, drag a handle to move it, "
                                      "Q/E to turn, Del to delete")
        else:
            self.status_label.setText("SITE EDIT: click to place a site, drag a handle to move it, Del to delete")
        self.inspector.build_ui()

    def stop_road_edit(self):
        if not self.is_road_edit_mode:
            return
        self.is_road_edit_mode = False
        self.viewport_3d.road_edit = None
        self.viewport_3d.set_gizmo(None)
        if self.real_viewport is not None:
            self.real_viewport.edit = None
            self.real_viewport.update()
        (self.active_editor or self.road_editor).detach()
        self.active_editor = None
        self.dock_hierarchy.setDisabled(False)
        self.dock_resources.setDisabled(False)
        self.status_label.setText("Ready")
        self.inspector.build_ui()

    def set_road_overlay_visible(self, visible):
        self.viewport_3d.show_road_overlay = visible
        self.refresh_road_overlay()

    def refresh_road_overlay(self):
        if not hasattr(self, 'viewport_3d'):
            return
        vp = self.viewport_3d
        lines, dests = [], []
        for ent in self.road_entities():
            net = ent.network
            for road in net.roads:
                if road.heights is None or len(road.points) < 2:
                    continue
                step = max(1, len(road.points) // 1500)
                pts, h = road.points[::step], road.heights[::step]
                if len(pts) < 2:
                    continue
                lines.append((CLASS_COLORS[road.cls], np.column_stack([pts[:, 0], h + 0.6, pts[:, 1]])))
                for a, b in road.bridges:  # bridge decks in cyan
                    bp = road.points[a:b + 1]
                    lines.append(((0.2, 0.9, 1.0, 1.0),
                                  np.column_stack([bp[:, 0], road.heights[a:b + 1] + 0.9, bp[:, 1]])))
            for d in net.destinations:
                y = float(vp.terrain_height(np.array([d.pos[0]]), np.array([d.pos[1]]))[0]) + 2.0
                dests.append((CLASS_COLORS[d.cls], (d.pos[0], y, d.pos[1])))
        # Settlement footprints and farm fields, draped on the terrain
        for ent in self._entities_of_type(EntityType.SETTLEMENT):
            for s in getattr(ent, "settlements", []):
                ang = np.linspace(0.0, 2.0 * np.pi, 73)
                rings = [((0.88, 0.48, 0.37, 1.0), np.column_stack([s.center[0] + s.radius * np.cos(ang),
                                                                    s.center[1] + s.radius * np.sin(ang)]))]
                rings += [((0.55, 0.85, 0.4, 1.0), np.vstack([f, f[:1]])) for f in s.fields]
                for rgba, xz in rings:
                    xz = resample_polyline(xz, 10.0)
                    y = vp.terrain_height(xz[:, 0], xz[:, 1]) + 1.5
                    lines.append((rgba, np.column_stack([xz[:, 0], y, xz[:, 1]])))
        # Building lots (pads) of Buildings nodes and the footprints of Props
        for ent in self.building_entities():
            for lot in getattr(ent, "lots", None).lots if getattr(ent, "lots", None) is not None else []:
                xz = np.vstack([lot.corners(), lot.corners()[:1]])
                y = np.full(len(xz), lot.z + 0.8)
                rgba = (1.0, 0.62, 0.2, 1.0) if lot.zone in ("fuel", "service") else                     (0.37, 0.82, 0.75, 1.0) if lot.zone == "prop" else (0.95, 0.85, 0.6, 1.0)
                lines.append((rgba, np.column_stack([xz[:, 0], y, xz[:, 1]])))
        self._overlay_cache = (lines, dests)
        self.refresh_edit_handles()

    def refresh_edit_handles(self):
        """Edit handles and the prop gizmo over the cached road / lot lines (cheap: called per drag step)."""
        if not hasattr(self, 'viewport_3d'):
            return
        vp = self.viewport_3d
        lines, dests = getattr(self, "_overlay_cache", ([], []))
        editor = self.active_editor or self.road_editor
        handles, handle_lines = editor.overlay(vp.terrain_height)
        vp.set_road_overlay(lines, dests, handles, handle_lines)
        origin = editor.gizmo_origin() if hasattr(editor, "gizmo_origin") else None
        vp.set_gizmo(origin, getattr(editor, "hover_axis", None))
        if self.real_viewport is not None and self.view_mode == "real":
            self.real_viewport.update()

    def _prop_live(self, index):
        """A prop is being dragged: move its handle, gizmo and Real view instances; regenerate nothing."""
        self.refresh_edit_handles()
        rv = self.real_viewport
        if rv is not None and self.view_mode == "real":
            live = self.prop_editor.live_lot(index)
            if live is not None:
                rv.move_lot(self.prop_editor.entity.id, *live)

    def _register_trees(self):
        """Project trees become usable by name in Foliage item types (src/trees/library.py)."""
        from src.trees.library import register_project
        register_project(self.project_manager.current_project_path)

    def tree_editor_dialog(self):
        from src.ui.tree_editor import TreeEditorDialog
        if not self.project_manager.current_project_path:
            QMessageBox.information(self, "Tree Editor", "Save the project first: trees are stored in the "
                                    "project folder.")
            return
        dlg = getattr(self, "_tree_editor", None)
        if dlg is None or dlg.project != self.project_manager.current_project_path:
            if dlg is not None:
                dlg.deleteLater()
            dlg = self._tree_editor = TreeEditorDialog(self)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def on_trees_changed(self):
        """A tree was built or deleted: refresh what shows forest items (the asset rescan follows)."""
        if hasattr(self, "schedule_real_preview"):
            self.schedule_real_preview()

    def import_asset_dialog(self):
        from src.ui.dialogs.import_asset import ImportAssetDialog
        ImportAssetDialog(self).exec()

    def create_beamng_level_dialog(self):
        from src.ui.dialogs.new_level import NewLevelDialog
        if self.render_data is None or self.render_data.heightmap is None:
            return
        NewLevelDialog(self).exec()

    def export_beamng_dialog(self):
        from src.exporters.beamng import BeamNGExportOptions, export_level
        from PyQt6.QtWidgets import QFormLayout, QLineEdit, QComboBox, QCheckBox
        if self.render_data is None or self.render_data.heightmap is None:
            return
        start_dir = self.settings.value("beamng/last_level_dir", "")
        level_dir = QFileDialog.getExistingDirectory(
            self, "Select BeamNG level folder (e.g. a copy of a template level)", start_dir)
        if not level_dir:
            return
        self.settings.setValue("beamng/last_level_dir", level_dir)

        dialog = QDialog(self)
        dialog.setWindowTitle("Export to BeamNG")
        form = QFormLayout(dialog)
        from src.ui.widgets.resource_field import ResourceField
        base = ResourceField(self.asset_service, "terrain_material", False,
                             self.settings.value("beamng/base_material", "Grass"))
        res = QComboBox()
        res.addItems(["Auto", "512", "1024", "2048", "4096", "8192"])
        block = QCheckBox("Write TerrainBlock (uncheck to export roads only)")
        block.setChecked(True)
        markings = QCheckBox("Road line markings (per-class settings on the Road Network)")
        markings.setChecked(self.settings.value("beamng/markings", "true") == "true")
        ai_roads = QCheckBox("AI road network (invisible drivable roads for traffic and AI)")
        ai_roads.setChecked(self.settings.value("beamng/ai_roads", "true") == "true")
        bridges = QCheckBox("Bridges (decks and supports)")
        bridges.setChecked(self.settings.value("beamng/bridges", "true") == "true")
        water = QCheckBox("Export water (rivers, lakes, swamps, sea)")
        water.setChecked(self.settings.value("beamng/water", "true") == "true")
        water.setEnabled(bool(self.water_entities()))
        roadside = QCheckBox("Export roadside objects (guardrails, poles, signs, lamps)")
        roadside.setChecked(self.settings.value("beamng/roadside", "true") == "true")
        roadside.setEnabled(bool(self.roadside_entities()))
        buildings = QCheckBox("Export buildings (a Prefab per lot, driveways)")
        buildings.setChecked(self.settings.value("beamng/buildings", "true") == "true")
        buildings.setEnabled(bool(self.building_entities()))
        ambience = QCheckBox("Export ambient sound (zones, wind in the trees, rivers, shores)")
        ambience.setChecked(self.settings.value("beamng/ambience", "true") == "true")
        ambience.setEnabled(bool(self.ambience_entities()))
        foliage = QCheckBox("Export foliage (forest items)")
        foliage.setChecked(self.settings.value("beamng/foliage", "true") == "true")
        foliage.setEnabled(bool(self.foliage_entities()))
        forest_mode = QComboBox()
        forest_mode.addItems(["Replace level's forest (backed up)", "Keep level's forest and add"])
        forest_mode.setCurrentIndex(1 if self.settings.value("beamng/forest_mode", "replace") == "merge" else 0)
        form.addRow(QLabel(f"Level: {level_dir}\nTerrain, road, forest item and shape names must exist in this "
                           "level (or the game's common content)."))
        form.addRow("Base terrain material", base)
        form.addRow("Resolution", res)
        form.addRow(block)
        form.addRow(markings)
        form.addRow(ai_roads)
        form.addRow(bridges)
        form.addRow(water)
        form.addRow(roadside)
        form.addRow(buildings)
        form.addRow(ambience)
        form.addRow(foliage)
        form.addRow("Level forest", forest_mode)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.settings.setValue("beamng/base_material", base.text())
        mode = "merge" if forest_mode.currentIndex() == 1 else "replace"
        self.settings.setValue("beamng/foliage", "true" if foliage.isChecked() else "false")
        self.settings.setValue("beamng/forest_mode", mode)
        for key, box in (("markings", markings), ("ai_roads", ai_roads), ("bridges", bridges), ("water", water),
                         ("roadside", roadside), ("buildings", buildings), ("ambience", ambience)):
            self.settings.setValue(f"beamng/{key}", "true" if box.isChecked() else "false")

        options = BeamNGExportOptions(
            resolution=0 if res.currentText() == "Auto" else int(res.currentText()),
            base_material=base.text().strip() or "Grass",
            write_terrain_block=block.isChecked(), markings=markings.isChecked(), ai_roads=ai_roads.isChecked(),
            bridges=bridges.isChecked(),
            water=water.isChecked(), roadside=roadside.isChecked(), buildings=buildings.isChecked(),
            ambience=ambience.isChecked(), foliage=foliage.isChecked(), forest_mode=mode)
        if self.asset_service.scanned:
            options.catalog = self.asset_service.catalog
        size = self.root_terrain.get_property("Size")
        project_dir = self.project_manager.current_project_path

        def job(progress):
            from src.exporters.beamng_level import install_project_assets
            options.progress = lambda f, label: progress(0.95 * f, label)
            ok, msg, _files = export_level(level_dir, self.render_data.heightmap.copy(), size,
                                           self.road_entities(), options, self.foliage_entities(),
                                           self.ground_cover_entities(), self.water_entities(),
                                           self.roadside_entities(), self.building_entities(),
                                           ambience_entities=self.ambience_entities())
            if ok:
                progress(0.95, "Copying project assets")
                copied = install_project_assets(project_dir, level_dir)
                if copied:
                    msg += f"\n\nCopied {copied} project asset files into art/terrano/."
            return ok, msg

        try:
            ok, msg = self.run_export_job("Export to BeamNG", "export", job)
        except Exception as e:
            ok, msg = False, f"Export failed: {e}"
        if ok:
            show_done_dialog(self, "BeamNG Export", msg, level_dir)
        else:
            QMessageBox.critical(self, "BeamNG Export", msg)

    def is_generation_idle(self):
        return self.terrain_worker is None and not self.pending_update and not self.update_timer.isActive()

    def run_export_job(self, title, icon_name, fn, parent=None):
        """Run fn(progress) on a thread behind a modal progress dialog, once regeneration is idle (so the
        export sees the latest terrain), holding regeneration off until it finishes. Re-raises errors."""
        from src.ui.dialogs.export_progress import run_with_progress

        def ready():
            if self.is_generation_idle():
                self.export_lock = True
                return True
            return False
        try:
            return run_with_progress(parent or self, title, icon_name, fn, ready)
        finally:
            self.export_lock = False
            if self.pending_update and self.terrain_worker is None:
                self.reprocess_terrain()

    def show_preferences(self):
        from src.ui.dialogs.preferences import PreferencesDialog
        PreferencesDialog(self.asset_service, self).exec()

    def _on_asset_scan_progress(self, i, n, label):
        if n and i < n:
            self.status_label.setText(f"Indexing BeamNG assets {i}/{n}...")

    def _on_assets_indexed(self):
        # Lot footprints of prefabs and shapes come from the library: Buildings nodes place again
        if self.asset_service.scanned:
            for ent in self.building_entities():
                ent.invalidate()
        if self.real_viewport is not None and self.asset_service.scanned:
            self.real_viewport.set_catalog(self.asset_service.catalog)
            self.schedule_real_preview()
        st = self.asset_service.catalog.scan_stats
        if st:
            self.status_label.setText(f"Indexed {st.get('assets', 0):,} BeamNG assets")

    def closeEvent(self, event):
        if not self.check_unsaved_changes():
            event.ignore()
            return

        # Don't destroy a running QThread
        if self.terrain_worker is not None and self.terrain_worker.isRunning():
            self.pending_update = False
            self.terrain_worker.stop()
            self.terrain_worker.wait()

        self.asset_service.shutdown()
        if getattr(self, "ambience_player", None) is not None:
            self.ambience_player.shutdown()

        # Save Session State
        self.settings.setValue("window/state", self.saveState())
        self.settings.setValue("window/geometry", self.saveGeometry())
        self._save_views("window")
        event.accept()

    # --- Project Management Slots ---

    def update_title(self):
        dirty = "*" if self.project_manager.is_dirty else ""
        self.setWindowTitle(f"{self.project_manager.project_name}{dirty} - Terrano")
        if hasattr(self, "lbl_unsaved"):
            self.lbl_unsaved.setText("\u25cf Unsaved changes" if self.project_manager.is_dirty else "")
            if not self.project_manager.is_dirty:
                self.undo_stack.setClean()

    def mark_dirty(self):
        if not self.project_manager.is_dirty:
            self.project_manager.is_dirty = True
            self.update_title()

    def check_unsaved_changes(self):
        if self.project_manager.is_dirty:
            reply = QMessageBox.question(self, "Unsaved Changes",
                                         "You have unsaved changes. Save before continuing?",
                                         QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
            if reply == QMessageBox.StandardButton.Cancel:
                return False
            elif reply == QMessageBox.StandardButton.Yes:
                return self.save_project()
        return True

    def new_project(self):
        if not self.check_unsaved_changes(): return

        self.project_manager.new_project()

        # Reset Scene
        self.root_terrain = TerrainEntity()
        self.reload_scene(self.root_terrain)
        self.undo_stack.clear()

        self.update_title()
        self.status_label.setText("New project created.")

    def save_project(self):
        if not self.project_manager.current_project_path:
            return self.save_project_as()

        success, msg = self.project_manager.save_project(self.root_terrain, self.project_manager.current_project_path)
        if success:
             # Add file path to recent, not folder path
             project_name = self.project_manager.project_name
             fpath = os.path.join(self.project_manager.current_project_path, f"{project_name}.terrano")
             self.add_recent_project(fpath)

        self.status_label.setText(msg)
        self.update_title()
        return success

    def on_save_preset(self, entity, name):
        if not self.project_manager.resource_manager: return

        success, msg = self.project_manager.resource_manager.save_preset(entity, name)
        self.status_label.setText(msg)
        if not success:
             QMessageBox.critical(self, "Error", msg)

    def save_project_as(self):
        # Prompt for FOLDER
        folder = QFileDialog.getExistingDirectory(self, "Select Project Folder")
        if not folder: return False

        success, msg = self.project_manager.save_project(self.root_terrain, folder)
        if success:
             # Folder is project path? Project manager saves a file.
             # Wait, save_project ensures correct path in project_manager if successful.
             # but we need the exact file path.
             # Actually, project_manager tracks `current_project_path` as FOLDER.
             # So we construct path:
             project_name = self.project_manager.project_name
             import os
             fpath = os.path.join(folder, f"{project_name}.terrano")
             self.add_recent_project(fpath)

        self.status_label.setText(msg)
        self.update_title()
        return success

    def open_project_dialog(self):
        if not self.check_unsaved_changes(): return

        # Select JSON file
        # Filter: JSON files
        fpath, _ = QFileDialog.getOpenFileName(self, "Open Project", "", "Terrano Project (*.terrano)")
        if not fpath: return

        root, msg = self.project_manager.load_project(fpath)
        if root:
             # Manual Refresh after load? ProjectManager does it.
             # self.resources_panel.populate_tree() # listener should handle it
             pass

        if root:
            self.reload_scene(root)
            self.undo_stack.clear()
            self.update_title()
            self.status_label.setText(msg)
            self.add_recent_project(fpath)
        else:
            QMessageBox.critical(self, "Error", msg)

    def reload_scene(self, new_root):
        """Apply new root entity to the application state"""
        self.stop_road_edit()
        self._sky_from_project = False
        if self.real_viewport is not None:
            self.real_viewport._camera_placed = False
        self.root_terrain = new_root

        # Reconnect Global Signals
        try:
             # Disconnect old if possible? Reference is lost anyway, but signals?
             pass
        except: pass

        # Connect new
        self.root_terrain.structure_changed.connect(self.schedule_update)
        self.root_terrain.structure_changed.connect(self.mark_dirty)
        self.root_terrain.changed.connect(self.schedule_update)
        self.root_terrain.changed.connect(self.mark_dirty)
        self.root_terrain.media_changed.connect(self.mark_dirty)

        # Update Panels
        self.hierarchy.set_root(self.root_terrain)
        self.level_media_panel.set_root(self.root_terrain)
        self.inspector.set_entity(None) # Deselect

        # Reset Render Data
        # Read from new root properties
        size = self.root_terrain.get_property("Resolution")
        scale = self.root_terrain.get_property("Size")
        try:
            sz = int(size)
        except: sz = 512
        if not scale: scale = 1000.0

        self.render_data = TerrainData(size=sz, scale=scale)
        self.viewport_3d.set_data(self.render_data)
        self.viewport_2d.set_data(self.render_data)

        # Trigger Generation
        self.reprocess_terrain()

        # Reset View (Feature request from before)
        self.fit_to_view()

    def add_recent_project(self, path):
        recents = self.settings.value("recent_projects", [], type=list)
        if not isinstance(recents, list): recents = []

        # Remove if exists to move to top
        if path in recents:
            recents.remove(path)

        recents.insert(0, path)

        # Limit to 10
        if len(recents) > 10:
            recents = recents[:10]

        self.settings.setValue("recent_projects", recents)
        self.update_recent_menu()

    def update_recent_menu(self):
        self.recent_menu.clear()
        recents = self.settings.value("recent_projects", [], type=list)
        if not isinstance(recents, list): recents = []

        # Filter out folder paths (keep only .terrano files)
        valid_recents = [p for p in recents if isinstance(p, str) and p.endswith('.terrano')]
        if len(valid_recents) != len(recents):
            recents = valid_recents
            self.settings.setValue("recent_projects", recents)

        if not recents:
            action = QAction("No Recent Files", self)
            action.setEnabled(False)
            self.recent_menu.addAction(action)
            return

        for i, path in enumerate(recents):
            name = os.path.splitext(os.path.basename(path))[0]
            folder = os.path.dirname(os.path.dirname(path))
            label = f"&{i + 1}  {name}" if i < 9 else name
            action = QAction(icons.icon("terrain"), f"{label}    \u2014  {folder}", self)
            action.setToolTip(path)
            action.setEnabled(os.path.exists(path))
            action.triggered.connect(lambda checked, p=path: self.open_recent_project(p))
            self.recent_menu.addAction(action)

        self.recent_menu.addSeparator()
        clear_action = QAction(icons.icon("delete"), "Clear Recent List", self)
        clear_action.triggered.connect(self.clear_recent_projects)
        self.recent_menu.addAction(clear_action)

    def clear_recent_projects(self):
        self.settings.setValue("recent_projects", [])
        self.update_recent_menu()

    def open_recent_project(self, path):
        if not self.check_unsaved_changes(): return

        root, msg = self.project_manager.load_project(path)
        if root:
            self.reload_scene(root)
            self.undo_stack.clear()
            self.update_title()
            self.status_label.setText(msg)
            # Move to top again
            self.add_recent_project(path)
        else:
            QMessageBox.critical(self, "Error", msg)
            # Optionally remove from list if not found
            # self.remove_recent(path)

    def get_current_heightmap(self):
        """Return current terrain heightmap for export."""
        if hasattr(self, 'render_data') and self.render_data.heightmap is not None:
            return self.render_data.heightmap
        return None

    def export_all_dialog(self):
        """Show Export All dialog with progress tracking."""
        from PyQt6.QtWidgets import QProgressDialog
        from src.core.exporter import export_all

        # Default to project_folder/output if project is saved
        default_folder = ""
        if self.project_manager.current_project_path:
            default_folder = os.path.join(
                self.project_manager.current_project_path,
                "output"
            )

        # Prompt for output folder
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select Export Folder",
            default_folder,
            QFileDialog.Option.ShowDirsOnly
        )

        if not folder:
            return

        # Count exportable entities
        def count_exportable(entity):
            count = 0
            if entity.entity_type == EntityType.ROOT or entity.entity_type == EntityType.MASK:
                count = 1
            for child in entity.get_children():
                count += count_exportable(child)
            return count

        total_count = count_exportable(self.root_terrain)

        if total_count == 0:
            QMessageBox.information(self, "Export All", "No exportable entities found.")
            return

        # Create progress dialog
        progress = QProgressDialog("Exporting...", "Cancel", 0, total_count, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        # Progress callback
        def update_progress(entity_name, current, total):
            progress.setLabelText(f"Exporting: {entity_name}")
            progress.setValue(current)
            QApplication.processEvents()  # Keep UI responsive

            if progress.wasCanceled():
                return False
            return True

        # Perform export
        success, message, exported_files = export_all(
            self.root_terrain,
            self.render_data,
            folder,
            progress_callback=update_progress
        )

        progress.close()

        # Show result
        if success:
            self.status_label.setText(f"Exported {len(exported_files)} file(s)")
            show_done_dialog(self, "Export All Complete",
                             f"Exported {len(exported_files)} file(s) to:\n{folder}", folder)
        else:
            QMessageBox.critical(self, "Export All Failed", message)
            self.status_label.setText("Export failed")

class ManageLayoutsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Manage Layouts")
        self.settings = settings
        self.resize(300, 250)

        layout = QVBoxLayout()

        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget)

        self.refresh_list()

        # Buttons
        btn_rename = QPushButton("Rename")
        btn_rename.clicked.connect(self.rename_layout)
        layout.addWidget(btn_rename)

        btn_delete = QPushButton("Delete")
        btn_delete.clicked.connect(self.delete_layout)
        layout.addWidget(btn_delete)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close)

        self.setLayout(layout)

    def refresh_list(self):
        self.list_widget.clear()
        layouts = self.settings.value("layouts/list", [], type=list)
        if not isinstance(layouts, list): layouts = []
        self.list_widget.addItems(layouts)

    def delete_layout(self):
        item = self.list_widget.currentItem()
        if not item: return

        name = item.text()
        confirm = QMessageBox.question(self, "Confirm Delete", f"Delete layout '{name}'?",
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)

        if confirm == QMessageBox.StandardButton.Yes:
            # Remove from list
            layouts = self.settings.value("layouts/list", [], type=list)
            if not isinstance(layouts, list): layouts = []

            if name in layouts:
                layouts.remove(name)
                self.settings.setValue("layouts/list", layouts)

            # Remove keys (optional, but clean)
            self.settings.remove(f"layouts/{name}")

            self.refresh_list()

    def rename_layout(self):
        item = self.list_widget.currentItem()
        if not item: return

        old_name = item.text()
        new_name, ok = QInputDialog.getText(self, "Rename Layout", "New Name:", text=old_name)

        if ok and new_name and new_name != old_name:
            # Update List
            layouts = self.settings.value("layouts/list", [], type=list)
            if not isinstance(layouts, list): layouts = []

            if old_name in layouts:
                idx = layouts.index(old_name)
                layouts[idx] = new_name
                self.settings.setValue("layouts/list", layouts)

            # Move Data
            state = self.settings.value(f"layouts/{old_name}/state")
            geom = self.settings.value(f"layouts/{old_name}/geometry")

            self.settings.setValue(f"layouts/{new_name}/state", state)
            self.settings.setValue(f"layouts/{new_name}/geometry", geom)
            for key in ("views", "views_shown"):
                value = self.settings.value(f"layouts/{old_name}/{key}")
                if value is not None:
                    self.settings.setValue(f"layouts/{new_name}/{key}", value)

            self.settings.remove(f"layouts/{old_name}")

            self.refresh_list()


def show_done_dialog(parent, title, text, folder):
    """Information box with an Open Folder button."""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Information)
    box.setText(text)
    open_btn = box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
    open_btn.setIcon(icons.icon("folder"))
    box.addButton(QMessageBox.StandardButton.Ok)
    box.exec()
    if box.clickedButton() is open_btn and folder:
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


# Keys handled by widgets rather than QActions, listed in the shortcuts dialog
EXTRA_SHORTCUTS = [
    ("Component Browser", [("F2 / Double-click", "Rename node"), ("Drag", "Move or reparent node")]),
    ("3D view", [("Left drag", "Orbit"), ("Right or middle drag", "Pan"), ("Wheel", "Zoom")]),
    ("Road editing", [("Click", "Add a point or destination"), ("Right-click / Double-click / Enter", "Finish road"),
                      ("Drag handle", "Move point"), ("Del", "Delete selected handle"),
                      ("Backspace", "Remove last point")]),
    ("Properties", [("Ctrl+F", "Search properties"), ("Right-click label", "Reset to default, copy or paste value"),
                    ("Ctrl+Double-click label", "Reset to default"), ("Drag a number", "Scrub it (Shift fine, Ctrl snaps)"),
                    ("Click a number", "Type a value or a sum like 2*5"),
                    ("Wheel", "Scrolls; never changes a value")]),
]


class ShortcutsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle("Keyboard Shortcuts")
        self.setWindowIcon(icons.icon("keyboard"))
        self.resize(560, 640)
        lay = QVBoxLayout(self)
        tree = QTreeWidget()
        tree.setColumnCount(2)
        tree.setHeaderLabels(["Action", "Shortcut"])
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        for menu_action in window.menuBar().actions():
            menu = menu_action.menu()
            if menu is None:
                continue
            rows = []
            for a in menu.actions():
                if a.isSeparator() or a.shortcut().isEmpty():
                    continue
                keys = ", ".join(k.toString(QKeySequence.SequenceFormat.NativeText) for k in a.shortcuts())
                text = a.text().replace("&", "")
                if a is self.hierarchy_toggle_action(window):
                    text = "Enable / Disable"
                elif text.split(" ")[0] in ("Undo", "Redo"):
                    text = text.split(" ")[0]
                rows.append((a.icon(), text, keys))
            if rows:
                self._section(tree, menu_action.text().replace("&", ""))
                for ic, text, keys in rows:
                    item = QTreeWidgetItem([text, keys])
                    item.setIcon(0, ic)
                    tree.addTopLevelItem(item)
        for title, rows in EXTRA_SHORTCUTS:
            self._section(tree, title)
            for keys, text in rows:
                tree.addTopLevelItem(QTreeWidgetItem([text, keys]))
        tree.resizeColumnToContents(0)
        lay.addWidget(tree)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    @staticmethod
    def hierarchy_toggle_action(window):
        return window.hierarchy.toggle_action

    @staticmethod
    def _section(tree, title):
        item = QTreeWidgetItem([title, ""])
        f = item.font(0)
        f.setBold(True)
        item.setFont(0, f)
        tree.addTopLevelItem(item)
        item.setFirstColumnSpanned(True)

