"""Properties panel: edits the selected node's properties through undoable commands."""
import os
import shutil

from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QFormLayout, QLineEdit, QCheckBox, QLabel, QScrollArea,
                             QToolButton, QHBoxLayout, QPushButton, QFileDialog, QComboBox, QMenu, QApplication,
                             QButtonGroup, QAbstractSpinBox, QAbstractSlider, QSizePolicy)
from PyQt6.QtCore import Qt, QSize, QObject, QEvent, QSettings, QCoreApplication
from PyQt6.QtGui import QKeySequence, QShortcut, QAction

from src.core.commands import PropertyChangeCommand, RenameEntityCommand, ApplyPresetCommand
from src.core.scene import EntityType
from src.ui import icons
from src.ui.theme import set_role, MODIFIED

SETTINGS = ("SleekSoft", "TerranoEditor")
_DEFAULTS = {}


def default_values(entity):
    """Property defaults of the entity's class (from a fresh instance; cached per class)."""
    cls = type(entity)
    if cls not in _DEFAULTS:
        try:
            fresh = cls()
            _DEFAULTS[cls] = {k: d["value"] for k, d in fresh.properties.items()}
        except Exception:
            _DEFAULTS[cls] = {}
    return _DEFAULTS[cls]


def same_value(a, b):
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)))
        except (TypeError, ValueError):
            return False
    return a == b


def format_value(v):
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v) if str(v) != "" else "(empty)"


class WheelGuard(QObject):
    """Unfocused spin boxes, sliders and combos pass the wheel to the scroll area instead of changing."""

    def __init__(self, scroll_area):
        super().__init__(scroll_area)
        self.scroll_area = scroll_area

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            QCoreApplication.sendEvent(self.scroll_area.verticalScrollBar(), event)
            return True
        return False

    def install(self, widget):
        targets = [widget] + widget.findChildren(QWidget)
        for w in targets:
            if isinstance(w, (QAbstractSpinBox, QAbstractSlider, QComboBox)):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                w.installEventFilter(self)


class CollapsibleGroup(QWidget):
    def __init__(self, title, expanded=True, on_toggle=None, parent=None):
        super().__init__(parent)
        self.title = title
        self._on_toggle = on_toggle
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toggle_button = QToolButton()
        self.toggle_button.setObjectName("groupHeader")
        self.toggle_button.setText(title)
        self.toggle_button.setCheckable(True)
        self.toggle_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle_button.setIconSize(QSize(14, 14))
        self.toggle_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.content_area = QWidget()
        self.content_layout = QFormLayout(self.content_area)
        self.content_layout.setContentsMargins(8, 4, 4, 8)
        self.content_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addWidget(self.toggle_button)
        layout.addWidget(self.content_area)
        self.rows = []   # (property name, row index)

        self.toggle_button.setChecked(expanded)
        self.on_toggle(expanded, notify=False)
        self.toggle_button.toggled.connect(self.on_toggle)   # after the initial state: only user toggles persist

    def on_toggle(self, checked, notify=True):
        self.toggle_button.setIcon(icons.icon("chevron_down" if checked else "chevron_right"))
        self.content_area.setVisible(checked)
        if notify and self._on_toggle is not None:
            self._on_toggle(self.title, checked)

    def set_expanded(self, expanded, notify=True):
        if self.toggle_button.isChecked() != expanded:
            self.toggle_button.blockSignals(True)
            self.toggle_button.setChecked(expanded)
            self.toggle_button.blockSignals(False)
        self.on_toggle(expanded, notify)

    def is_expanded(self):
        return self.toggle_button.isChecked()

    def add_row(self, label, widget, prop_name=None):
        self.content_layout.addRow(label, widget)
        self.rows.append((prop_name, self.content_layout.rowCount() - 1))

    def apply_filter(self, text):
        """Show rows whose name contains `text` (all rows when the group name matches). Returns any shown."""
        if not text:
            for _name, row in self.rows:
                self.content_layout.setRowVisible(row, True)
            return True
        whole = text in self.title.lower()
        shown = False
        for name, row in self.rows:
            ok = whole or (name is not None and text in name.lower())
            self.content_layout.setRowVisible(row, ok)
            shown |= ok
        return shown


class PropertyLabel(QLabel):
    """Row label: highlights values changed from the default; right-click to reset or copy/paste."""

    def __init__(self, inspector, prop_name, text):
        super().__init__(text)
        self.inspector = inspector
        self.prop_name = prop_name
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def set_modified(self, modified):
        self.setStyleSheet(f"color: {MODIFIED};" if modified else "")
        f = self.font()
        f.setBold(modified)
        self.setFont(f)

    def mouseDoubleClickEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.inspector.reset_property(self.prop_name)

    def _menu(self, pos):
        ins = self.inspector
        menu = QMenu(self)
        default = ins.default_of(self.prop_name)
        reset = menu.addAction(icons.icon("reset"), f"Reset to Default ({format_value(default)})")
        reset.setEnabled(ins.is_modified(self.prop_name))
        reset.triggered.connect(lambda: ins.reset_property(self.prop_name))
        menu.addSeparator()
        copy = menu.addAction(icons.icon("copy"), "Copy Value")
        copy.triggered.connect(lambda: QApplication.clipboard().setText(
            str(ins.current_entity.get_property(self.prop_name))))
        paste = menu.addAction(icons.icon("paste"), "Paste Value")
        paste.setEnabled(bool(QApplication.clipboard().text()))
        paste.triggered.connect(lambda: ins.update_prop(self.prop_name, QApplication.clipboard().text().strip(),
                                                        merge=False))
        menu.addSeparator()
        reset_group = menu.addAction(icons.icon("reset"), "Reset Group to Defaults")
        reset_group.triggered.connect(lambda: ins.reset_group(self.prop_name))
        menu.exec(self.mapToGlobal(pos))


class InspectorPanel(QWidget):
    def __init__(self, undo_stack, resource_manager=None, editor_window=None, parent=None):
        super().__init__(parent)
        self.undo_stack = undo_stack
        self.resource_manager = resource_manager
        self.editor_window = editor_window
        self.current_entity = None
        self.save_preset_callback = None
        self.property_widgets = {}
        self.property_labels = {}
        self.groups = {}
        self.settings = QSettings(*SETTINGS)

        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)

        # --- Header: icon, name, type, enabled, presets -------------------------------------------
        self.header_widget = QWidget()
        self.header_widget.setObjectName("panelHeader")
        hv = QVBoxLayout(self.header_widget)
        hv.setContentsMargins(8, 6, 8, 6)
        hv.setSpacing(4)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(24, 24)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Name")
        self.name_edit.editingFinished.connect(lambda: self.push_rename(self.name_edit.text()))
        self.enabled_button = QToolButton()
        self.enabled_button.setCheckable(True)
        self.enabled_button.setToolTip("Enabled: disabled nodes are skipped")
        self.enabled_button.clicked.connect(self._toggle_enabled)
        row.addWidget(self.icon_label)
        row.addWidget(self.name_edit, 1)
        row.addWidget(self.enabled_button)
        hv.addLayout(row)

        self.type_label = QLabel()
        self.type_label.setObjectName("hint")
        hv.addWidget(self.type_label)

        prow = QHBoxLayout()
        prow.setSpacing(4)
        self.preset_combo = QComboBox()
        self.preset_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.preset_combo.setPlaceholderText("Apply preset...")
        self.preset_combo.setToolTip("Apply a saved preset to this node")
        self.preset_combo.activated.connect(self.on_preset_selected)
        self.save_preset_button = QToolButton()
        self.save_preset_button.setIcon(icons.icon("preset"))
        self.save_preset_button.setToolTip("Save these settings as a new preset")
        self.save_preset_button.clicked.connect(self.on_save_preset)
        preset_icon = QLabel()
        preset_icon.setPixmap(icons.pixmap("preset", 16, icons.DISABLED))
        prow.addWidget(preset_icon)
        prow.addWidget(self.preset_combo, 1)
        prow.addWidget(self.save_preset_button)
        hv.addLayout(prow)

        # --- Filter row -----------------------------------------------------------------------------
        frow = QHBoxLayout()
        frow.setSpacing(2)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Search properties (Ctrl+F)")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.addAction(icons.icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.filter_edit.textChanged.connect(self.apply_filter)
        collapse = QToolButton()
        collapse.setIcon(icons.icon("collapse_all"))
        collapse.setToolTip("Collapse all groups")
        collapse.clicked.connect(lambda: self.set_all_expanded(False))
        expand = QToolButton()
        expand.setIcon(icons.icon("expand_all"))
        expand.setToolTip("Expand all groups")
        expand.clicked.connect(lambda: self.set_all_expanded(True))
        frow.addWidget(self.filter_edit, 1)
        frow.addWidget(collapse)
        frow.addWidget(expand)
        hv.addLayout(frow)
        main.addWidget(self.header_widget)

        find = QShortcut(QKeySequence.StandardKey.Find, self)
        find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find.activated.connect(lambda: (self.filter_edit.setFocus(), self.filter_edit.selectAll()))

        # --- Properties ---------------------------------------------------------------------------
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.content_widget = QWidget()
        self.scroll_layout = QVBoxLayout(self.content_widget)
        self.scroll_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll_layout.setContentsMargins(6, 4, 6, 6)
        self.scroll.setWidget(self.content_widget)
        main.addWidget(self.scroll)
        self.wheel_guard = WheelGuard(self.scroll)

        self.header_widget.hide()

    # ------------------------------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------------------------------
    def set_entity(self, entity):
        if self.current_entity is not None:
            for sig, slot in ((self.current_entity.changed, self.on_entity_changed),
                              (self.current_entity.renamed, self._refresh_header)):
                try:
                    sig.disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
        self.current_entity = entity

        self.preset_combo.clear()
        if entity is not None and self.resource_manager:
            for p in self.resource_manager.get_presets(entity.entity_type.name):
                self.preset_combo.addItem(icons.icon("preset"), p["name"], p)
        self.preset_combo.setCurrentIndex(-1)
        self.preset_combo.setEnabled(self.preset_combo.count() > 0)
        self.header_widget.setVisible(entity is not None)

        if entity is not None:
            entity.changed.connect(self.on_entity_changed)
            entity.renamed.connect(self._refresh_header)
        self.build_ui()

    def _refresh_header(self):
        ent = self.current_entity
        if ent is None:
            return
        self.icon_label.setPixmap(icons.node_icon_for_type(ent.entity_type).pixmap(24, 24))
        if not self.name_edit.hasFocus():
            self.name_edit.setText(ent.name)
        self.type_label.setText(icons.node_description(ent))
        is_root = ent.entity_type == EntityType.ROOT
        self.enabled_button.setVisible(not is_root)
        on = bool(ent.get_property("Enabled"))
        self.enabled_button.setChecked(on)
        self.enabled_button.setIcon(icons.icon("eye" if on else "eye_off"))
        self.enabled_button.setToolTip("Enabled (click to disable)" if on else "Disabled (click to enable)")

    def _toggle_enabled(self):
        ent = self.current_entity
        if ent is not None:
            self.undo_stack.push(PropertyChangeCommand(ent, "Enabled", not ent.get_property("Enabled"), merge=False))

    def on_preset_selected(self, index):
        if index < 0 or not self.current_entity or not self.resource_manager:
            return
        item_data = self.preset_combo.itemData(index)
        if not item_data:
            return
        properties, msg = self.resource_manager.read_preset_data(self.current_entity, item_data["path"])
        if properties is None:
            print(msg)
            return
        self.undo_stack.push(ApplyPresetCommand(self.current_entity, item_data.get("name", "Preset"), properties))

    def on_entity_changed(self):
        if not self.current_entity:
            self.build_ui()
            return
        visible = {n for n, d in self.current_entity.properties.items() if d.get("visible", True)}
        if visible == set(self.property_widgets.keys()):
            self.refresh_values()
        else:
            self.build_ui()
        self._refresh_header()

    def refresh_values(self):
        if not self.current_entity:
            return
        for prop_name, widget in self.property_widgets.items():
            if prop_name not in self.current_entity.properties:
                continue
            val = self.current_entity.properties[prop_name]["value"]
            if hasattr(widget, "value"):
                current = widget.value()
            elif hasattr(widget, "isChecked"):
                current = widget.isChecked()
            elif hasattr(widget, "currentText"):
                current = widget.currentText()
            elif hasattr(widget, "text"):
                current = widget.text()
            else:
                current = None
            if str(current) != str(val):
                was = widget.signalsBlocked()
                widget.blockSignals(True)
                try:
                    if hasattr(widget, "setValue"):
                        widget.setValue(val)
                    elif hasattr(widget, "setChecked"):
                        widget.setChecked(bool(val))
                    elif hasattr(widget, "findText"):
                        idx = widget.findText(str(val))
                        if idx >= 0:
                            widget.setCurrentIndex(idx)
                    elif hasattr(widget, "setText"):
                        widget.setText(str(val))
                except Exception:
                    pass
                widget.blockSignals(was)
            self._update_label(prop_name)

    # ------------------------------------------------------------------------------------------
    # Building
    # ------------------------------------------------------------------------------------------
    def _collapsed_key(self):
        return f"inspector/collapsed/{self.current_entity.entity_type.name}"

    def _collapsed_groups(self):
        v = self.settings.value(self._collapsed_key())
        if v is None:
            return None
        return set(v if isinstance(v, list) else [v] if v else [])

    def _on_group_toggled(self, title, expanded):
        if self.filter_edit.text():
            return   # temporary expansion while searching
        collapsed = {t for t, g in self.groups.items() if not g.is_expanded()}
        self.settings.setValue(self._collapsed_key(), sorted(collapsed))

    @staticmethod
    def _default_collapsed(title):
        return (title.startswith("Layer ") and title != "Layer 1") or title == "Export Settings"

    def build_ui(self):
        self.property_widgets = {}
        self.property_labels = {}
        self.groups = {}
        while self.scroll_layout.count():
            child = self.scroll_layout.takeAt(0)
            if child.widget():
                child.widget().hide()   # deleteLater runs later: don't let the old rows draw meanwhile
                child.widget().deleteLater()

        ent = self.current_entity
        if not ent:
            empty = QLabel("Select a node in the Component Browser to edit it.")
            empty.setObjectName("hint")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.scroll_layout.addWidget(empty)
            return
        self._refresh_header()

        if ent.entity_type == EntityType.MASK and ent.get_property("Type") == "Draw":
            self.scroll_layout.addWidget(self._build_draw_controls())
        if ent.entity_type == EntityType.ROAD and self.editor_window:
            self.scroll_layout.addWidget(self._build_road_edit_controls())
        if ent.entity_type == EntityType.SETTLEMENT and self.editor_window:
            self.scroll_layout.addWidget(self._build_site_edit_controls())
        if ent.entity_type == EntityType.PROPS and self.editor_window:
            self.scroll_layout.addWidget(self._build_prop_edit_controls())

        collapsed = self._collapsed_groups()
        defaults = default_values(ent)
        for prop_name, prop_data in ent.properties.items():
            if not prop_data.get("visible", True) or prop_name == "Enabled":
                if prop_name == "Enabled" and prop_data.get("visible", True):
                    self.property_widgets[prop_name] = self.enabled_button  # header toggle
                continue
            group_name = prop_data.get("group", "General")
            if group_name not in self.groups:
                expanded = (group_name not in collapsed) if collapsed is not None \
                    else not self._default_collapsed(group_name)
                self.groups[group_name] = CollapsibleGroup(group_name, expanded, self._on_group_toggled)
            widget = self._make_widget(prop_name, prop_data)
            if widget is None:
                continue
            label = PropertyLabel(self, prop_name, prop_name)
            tip = self._tooltip(prop_name, prop_data, defaults.get(prop_name))
            label.setToolTip(tip)
            widget.setToolTip(tip)
            self.groups[group_name].add_row(label, widget, prop_name)
            self.property_widgets[prop_name] = widget
            self.property_labels[prop_name] = label
            self._update_label(prop_name)
            self.wheel_guard.install(widget)

        for key in sorted(self.groups, key=lambda k: (0 if k == "General" else 1, k)):
            self.scroll_layout.addWidget(self.groups[key])
        self.scroll_layout.addStretch()
        self.apply_filter(self.filter_edit.text())

    def _make_widget(self, prop_name, prop_data):
        dtype, val, options = prop_data["type"], prop_data["value"], prop_data.get("options")
        if options is not None:
            w = QComboBox()
            w.addItems([str(o) for o in options])
            idx = w.findText(str(val))
            if idx >= 0:
                w.setCurrentIndex(idx)
            w.currentTextChanged.connect(lambda v, p=prop_name: self.update_prop(p, v, merge=False))
            return w
        if dtype in (int, float):
            from src.ui.widgets.numeric_slider import NumericSlider
            is_float = dtype == float
            lo = prop_data.get("min")
            hi = prop_data.get("max")
            w = NumericSlider(value=val, min_val=lo if lo is not None else (-999999.0 if is_float else -999999),
                              max_val=hi if hi is not None else (999999.0 if is_float else 999999),
                              is_float=is_float)
            w.valueChanged.connect(lambda v, p=prop_name: self.update_prop(p, v))
            return w
        if dtype == bool:
            w = QCheckBox()
            w.setChecked(bool(val))
            w.toggled.connect(lambda v, p=prop_name: self.update_prop(p, v, merge=False))
            return w
        if dtype == str and prop_data.get("resource") and self._asset_service() is not None:
            from src.ui.widgets.resource_field import ResourceField
            w = ResourceField(self._asset_service(), prop_data["resource"], prop_data.get("multi", False), val)
            w.valueEdited.connect(lambda v, p=prop_name: self.update_prop(p, v, merge=False))
            return w
        if dtype == str and prop_name == "Image Path":
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(2)
            edit = QLineEdit(str(val))
            edit.textChanged.connect(lambda v, p=prop_name: self.update_prop(p, v))
            browse = QToolButton()
            browse.setIcon(icons.icon("folder"))
            browse.setToolTip("Choose an image")
            browse.clicked.connect(lambda _c=False, le=edit, p=prop_name: self.browse_image(le, p))
            h.addWidget(edit)
            h.addWidget(browse)
            # refresh_values protocol
            w.text = edit.text
            w.setText = edit.setText
            return w
        if dtype == str:
            w = QLineEdit(str(val))
            w.textChanged.connect(lambda v, p=prop_name: self.update_prop(p, v))
            return w
        return None

    @staticmethod
    def _tooltip(name, data, default):
        parts = [f"<b>{name}</b>"]
        lo, hi = data.get("min"), data.get("max")
        if data["type"] in (int, float) and lo is not None and hi is not None:
            parts.append(f"Range {format_value(lo)} – {format_value(hi)}")
        if default is not None:
            parts.append(f"Default: {format_value(default)}")
        if not data.get("affects_output", True):
            parts.append("<i>Export only: doesn't regenerate the terrain</i>")
        parts.append("<span style='color:#9a9a9a'>Right-click the label to reset or copy</span>")
        return "<br>".join(parts)

    # ------------------------------------------------------------------------------------------
    # Defaults, filter, groups
    # ------------------------------------------------------------------------------------------
    def default_of(self, prop_name):
        return default_values(self.current_entity).get(prop_name) if self.current_entity else None

    def is_modified(self, prop_name):
        ent = self.current_entity
        if ent is None or prop_name not in ent.properties:
            return False
        d = default_values(ent)
        return prop_name in d and not same_value(ent.get_property(prop_name), d[prop_name])

    def _update_label(self, prop_name):
        label = self.property_labels.get(prop_name)
        if label is not None:
            label.set_modified(self.is_modified(prop_name))

    def reset_property(self, prop_name):
        if self.is_modified(prop_name):
            self.undo_stack.push(PropertyChangeCommand(self.current_entity, prop_name, self.default_of(prop_name),
                                                       merge=False))

    def reset_group(self, prop_name):
        ent = self.current_entity
        group = ent.properties[prop_name].get("group", "General")
        names = [n for n, d in ent.properties.items() if d.get("group", "General") == group and self.is_modified(n)]
        if not names:
            return
        self.undo_stack.beginMacro(f"Reset {group}")
        for n in names:
            self.undo_stack.push(PropertyChangeCommand(ent, n, self.default_of(n), merge=False))
        self.undo_stack.endMacro()

    def apply_filter(self, text):
        text = (text or "").strip().lower()
        for group in self.groups.values():
            shown = group.apply_filter(text)
            group.setVisible(shown)
            if text and shown:
                group.set_expanded(True, notify=False)
        if not text:
            collapsed = self._collapsed_groups() if self.current_entity else None
            for title, group in self.groups.items():
                exp = (title not in collapsed) if collapsed is not None else not self._default_collapsed(title)
                group.set_expanded(exp, notify=False)

    def set_all_expanded(self, expanded):
        for g in self.groups.values():
            g.set_expanded(expanded, notify=False)
        if self.current_entity is not None and not self.filter_edit.text():
            self.settings.setValue(self._collapsed_key(), [] if expanded else sorted(self.groups))

    # ------------------------------------------------------------------------------------------
    # Editing
    # ------------------------------------------------------------------------------------------
    def _asset_service(self):
        from src.ui.asset_service import AssetService
        return AssetService.instance()

    def browse_image(self, line_edit, prop_name):
        file_path, _ = QFileDialog.getOpenFileName(self, "Select Image", "", "Images (*.png *.jpg *.jpeg *.bmp)")
        if not file_path:
            return
        assets_dir = os.path.join(os.getcwd(), "assets")
        os.makedirs(assets_dir, exist_ok=True)
        dest = os.path.join(assets_dir, os.path.basename(file_path))
        try:
            shutil.copy2(file_path, dest)
            value = os.path.join("assets", os.path.basename(file_path))
        except Exception as e:
            print(f"Error copying image: {e}")
            value = file_path
        line_edit.setText(value)
        self.update_prop(prop_name, value, merge=False)

    def update_prop(self, name, value, merge=True):
        ent = self.current_entity
        if not ent or name not in ent.properties:
            return
        data = ent.properties[name]
        dtype = data["type"]
        try:
            if dtype == bool and isinstance(value, str):
                value = value.strip().lower() in ("1", "true", "on", "yes")
            elif dtype == int:
                value = int(round(float(value)))
            elif dtype == float:
                value = float(value)
        except (TypeError, ValueError):
            return
        if dtype in (int, float):
            if data.get("min") is not None:
                value = max(data["min"], value)
            if data.get("max") is not None:
                value = min(data["max"], value)
        if data.get("options") is not None and str(value) not in [str(o) for o in data["options"]]:
            return
        if ent.get_property(name) != value:
            self.undo_stack.push(PropertyChangeCommand(ent, name, value, merge=merge))
        if name == "Type":
            self.build_ui()

    def on_save_preset(self):
        if not self.current_entity or not self.save_preset_callback:
            return
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "Save Preset", "Preset name:", text=self.current_entity.name)
        if ok and name:
            self.save_preset_callback(self.current_entity, name)

    def push_rename(self, new_name):
        new_name = new_name.strip()
        if self.current_entity and new_name and self.current_entity.name != new_name:
            self.undo_stack.push(RenameEntityCommand(self.current_entity, new_name))
        elif self.current_entity:
            self.name_edit.setText(self.current_entity.name)

    # ------------------------------------------------------------------------------------------
    # Mode controls (mask drawing, road editing)
    # ------------------------------------------------------------------------------------------
    def _mode_button(self, active, start_text, stop_text, glyph, start, stop):
        btn = QPushButton(stop_text if active else start_text)
        btn.setIcon(icons.icon("stop" if active else glyph, "#ffffff"))
        set_role(btn, "danger" if active else "success")
        btn.clicked.connect(stop if active else start)
        return btn

    def _build_draw_controls(self):
        ew = self.editor_window
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 2, 0, 6)
        if ew is not None:
            drawing = getattr(ew, "is_drawing_mode", False)
            lay.addWidget(self._mode_button(drawing, "Start Drawing", "Stop Drawing", "brush",
                                            ew.start_drawing, ew.stop_drawing))
            hint = QLabel("Paint the mask in the 3D view with the left mouse button. Other panels are "
                          "locked while drawing." if drawing else
                          "Paint this mask by hand in the 3D view. Brush settings are below.")
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            lay.addWidget(hint)
        return box

    def _build_site_edit_controls(self):
        """Place / move hand-placed sites of a Settlement node (procedural sites fill around them)."""
        from src.ui.site_editor import TOOLS
        ew = self.editor_window
        editing = getattr(ew, "is_road_edit_mode", False) and getattr(ew, "active_editor", None) is ew.site_editor
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 2, 0, 6)
        layout.addWidget(self._mode_button(editing, "Place Sites", "Stop Placing Sites", "settlement",
                                           ew.start_road_edit, ew.stop_road_edit))
        summary = QLabel(f"Hand-placed: {len(self.current_entity.manual['sites'])} sites")
        summary.setObjectName("hint")
        layout.addWidget(summary)
        if editing:
            editor = ew.site_editor
            row = QHBoxLayout()
            row.setSpacing(2)
            group = QButtonGroup(box)
            group.setExclusive(True)
            for t in TOOLS:
                b = QToolButton()
                b.setIcon(icons.icon("settlement" if t == TOOLS[0] else "select"))
                b.setText(t)
                b.setToolTip(t)
                b.setCheckable(True)
                b.setChecked(t == editor.tool)
                b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                b.clicked.connect(lambda _c=False, tool=t: editor.set_tool(tool))
                group.addButton(b)
                row.addWidget(b)
            row.addStretch()
            layout.addLayout(row)
            hint = QLabel("Click the terrain to place a site of this node's Type. Drag a handle to move it; Del "
                          "deletes the selected site. Count adds procedural sites around the hand-placed ones.")
            hint.setWordWrap(True)
            hint.setObjectName("hint")
            layout.addWidget(hint)
            clear = QPushButton(icons.icon("delete"), "Clear Hand-placed")
            clear.clicked.connect(editor.clear_all)
            layout.addWidget(clear)
        return box

    def _build_prop_edit_controls(self):
        """Place / move / turn a Props node's hand-placed objects; edit the selected one."""
        from src.ui.prop_editor import TOOLS
        ew = self.editor_window
        editing = getattr(ew, "is_road_edit_mode", False) and getattr(ew, "active_editor", None) is ew.prop_editor
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 2, 0, 6)
        layout.addWidget(self._mode_button(editing, "Place Objects", "Stop Placing Objects", "props",
                                           ew.start_road_edit, ew.stop_road_edit))
        ent = self.current_entity
        summary = QLabel(f"Hand-placed: {len(ent.manual['props'])} objects")
        summary.setObjectName("hint")
        layout.addWidget(summary)
        for w in getattr(ent, "warnings", []):
            warn = QLabel(w)
            warn.setObjectName("hint")
            warn.setWordWrap(True)
            layout.addWidget(warn)
        if editing:
            editor = ew.prop_editor
            row = QHBoxLayout()
            row.setSpacing(2)
            group = QButtonGroup(box)
            group.setExclusive(True)
            for t in TOOLS:
                b = QToolButton()
                b.setIcon(icons.icon("props" if t == TOOLS[0] else "select"))
                b.setText(t)
                b.setToolTip(t)
                b.setCheckable(True)
                b.setChecked(t == editor.tool)
                b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                b.clicked.connect(lambda _c=False, tool=t: editor.set_tool(tool))
                group.addButton(b)
                row.addWidget(b)
            row.addStretch()
            layout.addLayout(row)
            hint = QLabel("Click the terrain to place the node's Asset (below). Drag a handle to move it, Q / E "
                          "turn the selected object by 15 deg, Del deletes it. The white arrow is its front.")
            hint.setWordWrap(True)
            hint.setObjectName("hint")
            layout.addWidget(hint)
            from src.ui.widgets.prop_panel import PropPanel
            layout.addWidget(PropPanel(editor, self._asset_service(), box))
            clear = QPushButton(icons.icon("delete"), "Clear All Objects")
            clear.clicked.connect(editor.clear_all)
            layout.addWidget(clear)
        return box

    def _build_road_edit_controls(self):
        """Edit toggle + tool/class pickers for hand-placed roads (RoadNetworkEntity)."""
        from src.ui.road_editor import TOOLS
        ew = self.editor_window
        editing = getattr(ew, "is_road_edit_mode", False) and getattr(ew, "active_editor", None) is ew.road_editor
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 2, 0, 6)
        layout.addWidget(self._mode_button(editing, "Edit Roads", "Stop Editing Roads", "edit_road",
                                           ew.start_road_edit, ew.stop_road_edit))
        manual = self.current_entity.manual
        summary = QLabel(f"Hand-placed: {len(manual['roads'])} roads, {len(manual['destinations'])} destinations")
        summary.setObjectName("hint")
        layout.addWidget(summary)

        if editing:
            editor = ew.road_editor
            row = QHBoxLayout()
            row.setSpacing(2)
            group = QButtonGroup(box)
            group.setExclusive(True)
            tool_icons = {"Draw Road": "edit_road", "Place Destination": "destination", "Select / Move": "select"}
            for t in TOOLS:
                b = QToolButton()
                b.setIcon(icons.icon(tool_icons.get(t, "select")))
                b.setText(t)
                b.setToolTip(t)
                b.setCheckable(True)
                b.setChecked(t == editor.tool)
                b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                b.clicked.connect(lambda _c=False, tool=t: editor.set_tool(tool))
                group.addButton(b)
                row.addWidget(b)
            row.addStretch()
            layout.addLayout(row)

            crow = QHBoxLayout()
            cls = QComboBox()
            cls.addItems(["A", "B", "C"])
            cls.setCurrentText(editor.road_class)
            cls.currentTextChanged.connect(editor.set_class)
            crow.addWidget(QLabel("Road class"))
            crow.addWidget(cls, 1)
            layout.addLayout(crow)

            hint = QLabel("Click the terrain to add points or destinations. Right-click, double-click or Enter "
                          "finishes a road. Drag a handle to move it; Del deletes the selected handle; "
                          "Backspace removes the last point. Procedural roads connect to hand-placed ones.")
            hint.setWordWrap(True)
            hint.setObjectName("hint")
            layout.addWidget(hint)

            brow = QHBoxLayout()
            finish = QPushButton(icons.icon("finish"), "Finish Road")
            finish.clicked.connect(editor.finish_road)
            clear = QPushButton(icons.icon("delete"), "Clear Hand-placed")
            clear.clicked.connect(editor.clear_all)
            brow.addWidget(finish)
            brow.addWidget(clear)
            layout.addLayout(brow)
        return box
