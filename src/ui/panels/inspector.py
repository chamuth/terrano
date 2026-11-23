"""Properties panel: edits the selected node's properties through undoable commands."""
import os
import shutil

from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QFormLayout, QLineEdit, QCheckBox, QLabel, QScrollArea,
                             QToolButton, QHBoxLayout, QPushButton, QFileDialog, QComboBox, QMenu, QApplication,
                             QButtonGroup, QAbstractSpinBox, QAbstractSlider, QSizePolicy)
from PyQt6.QtCore import Qt, QSize, QObject, QEvent, QSettings, QCoreApplication
from PyQt6.QtGui import QKeySequence, QShortcut, QAction

from src.core.commands import (PropertyChangeCommand, PropertiesChangeCommand, RenameEntityCommand,
                               ApplyPresetCommand)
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
    """Unfocused combo boxes (and any Qt spin box or slider) pass the wheel to the scroll area instead of
    changing. Numeric fields are ValueFields, which ignore the wheel themselves."""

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
        self.toggle_button.setText(title.replace("&", "&&"))   # "Rock & Rain": no mnemonic underline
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

    def __init__(self, inspector, prop_name, text, names=None):
        super().__init__(text)
        self.inspector = inspector
        self.prop_name = prop_name
        self.names = list(names or [prop_name])   # a range row's label covers its Min and Max
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def set_modified(self, modified):
        self.setStyleSheet(f"color: {MODIFIED};" if modified else "")
        f = self.font()
        f.setBold(modified)
        self.setFont(f)

    def mouseDoubleClickEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.inspector.reset_properties(self.names)

    def _menu(self, pos):
        ins = self.inspector
        menu = QMenu(self)
        default = " .. ".join(format_value(ins.default_of(n)) for n in self.names)
        reset = menu.addAction(icons.icon("reset"), f"Reset to Default ({default})")
        reset.setEnabled(any(ins.is_modified(n) for n in self.names))
        reset.triggered.connect(lambda: ins.reset_properties(self.names))
        menu.addSeparator()
        copy = menu.addAction(icons.icon("copy"), "Copy Value")
        copy.triggered.connect(lambda: QApplication.clipboard().setText(
            ", ".join(str(ins.current_entity.get_property(n)) for n in self.names)))
        paste = menu.addAction(icons.icon("paste"), "Paste Value")
        paste.setEnabled(bool(QApplication.clipboard().text()))
        paste.triggered.connect(lambda: ins.paste_values(self.names, QApplication.clipboard().text()))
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
        self._drag_group = None      # token shared by the edits of one ValueField / RangeField drag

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
        self.undo_stack.push(ApplyPresetCommand(
            self.current_entity, item_data.get("name", "Preset"), properties,
            self.resource_manager.read_preset_extra(self.current_entity, item_data["path"])))

    def on_entity_changed(self):
        if not self.current_entity:
            self.build_ui()
            return
        if self._layout_signature() == getattr(self, "_built_signature", None):
            self.refresh_values()
        else:
            self.build_ui()
        self._refresh_header()

    def refresh_values(self):
        if not self.current_entity:
            return
        lst = getattr(self, "_layer_list", None)
        if lst is not None and lst.entity is self.current_entity:
            try:
                lst.fill()          # swatches and checkboxes follow colour / enabled edits and undo
            except RuntimeError:    # deleted with the previous rows
                self._layer_list = None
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
        return title == "Export Settings"

    def _layout_signature(self):
        """What the rows depend on: the shown properties and their groups (and a node's layer list)."""
        ent = self.current_entity
        if ent is None:
            return None
        shown = getattr(ent, "inspector_group_shown", None)
        props = tuple((n, d.get("group")) for n, d in ent.properties.items() if d.get("visible", True)
                      and (shown is None or n == "Enabled" or shown(d.get("group", "General"))))
        layers = tuple((l["id"], l["name"]) for l in getattr(ent, "layers", ()) or ())
        return ent.id, props, layers

    def build_ui(self):
        self._built_signature = self._layout_signature()
        self._layer_list = None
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

        if ent.entity_type == EntityType.GROUND_COVER:
            self.scroll_layout.addWidget(self._build_ground_layer_controls())

        collapsed = self._collapsed_groups()
        shown_group = getattr(ent, "inspector_group_shown", None)   # e.g. only the selected Ground Cover layer

        def visible(n):
            return n in ent.properties and ent.properties[n].get("visible", True)
        range_max = {hi for _l, lo, hi in ent.ranges.values() if visible(lo) and visible(hi)}
        for prop_name, prop_data in ent.properties.items():
            if not prop_data.get("visible", True) or prop_name == "Enabled":
                if prop_name == "Enabled" and prop_data.get("visible", True):
                    self.property_widgets[prop_name] = self.enabled_button  # header toggle
                continue
            if prop_name in range_max:
                continue    # drawn with its Min
            group_name = prop_data.get("group", "General")
            if shown_group is not None and not shown_group(group_name):
                continue
            if group_name not in self.groups:
                expanded = (group_name not in collapsed) if collapsed is not None \
                    else not self._default_collapsed(group_name)
                self.groups[group_name] = CollapsibleGroup(group_name, expanded, self._on_group_toggled)
            rng = ent.ranges.get(prop_name)
            if rng is not None and visible(rng[2]):
                self._add_range_row(rng, prop_data)
                continue
            widget = self._make_widget(prop_name, prop_data)
            if widget is None:
                continue
            text = prop_data.get("label") or prop_name
            label = PropertyLabel(self, prop_name, text)
            tip = self._tooltip(text, prop_data, self.default_of(prop_name))
            label.setToolTip(tip)
            widget.setToolTip(tip)
            self.groups[group_name].add_row(label, widget, text)
            self.property_widgets[prop_name] = widget
            self.property_labels[prop_name] = label
            self._update_label(prop_name)
            self.wheel_guard.install(widget)

        order = getattr(ent, "inspector_group_order", None)
        rank = order() if order is not None else {}
        for key in sorted(self.groups, key=lambda k: (0 if k == "General" else 1, rank.get(k, 0), k)):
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
            from src.ui.widgets.value_field import ValueField
            w = ValueField(val, prop_data.get("min"), prop_data.get("max"), is_float=dtype == float)
            w.valueChanged.connect(lambda v, p=prop_name: self.update_prop(p, v, group=self._drag_group))
            self._track_drag(w)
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

    def _track_drag(self, w):
        """One undo step per drag: the edits of a drag share a token (PropertyChangeCommand.group)."""
        def start():
            self._drag_group = object()

        def finish():
            self._drag_group = None
        w.dragStarted.connect(start)
        w.dragFinished.connect(finish)

    def _add_range_row(self, rng, lo_data):
        from src.ui.widgets.value_field import RangeField
        ent = self.current_entity
        label_text, lo_name, hi_name = rng
        w = RangeField(ent.get_property(lo_name), ent.get_property(hi_name), lo_data.get("min"),
                       lo_data.get("max"), is_float=lo_data["type"] == float)
        w.rangeChanged.connect(lambda lo, hi, a=lo_name, b=hi_name: self.update_range(a, b, lo, hi))
        self._track_drag(w)
        label = PropertyLabel(self, lo_name, label_text, names=[lo_name, hi_name])
        hi_data = ent.properties[hi_name]
        tip = "<br>".join([self._tooltip(lo_data.get("label") or lo_name, lo_data, self.default_of(lo_name)),
                           self._tooltip(hi_data.get("label") or hi_name, hi_data, self.default_of(hi_name))])
        label.setToolTip(tip)
        w.setToolTip(tip + "<br><span style='color:#9a9a9a'>Drag a handle or the span; click the left / "
                           "right half to type</span>")
        group = lo_data.get("group", "General")
        self.groups[group].add_row(label, w, f"{label_text} {lo_data.get('label') or lo_name} "
                                             f"{hi_data.get('label') or hi_name}")
        for i, n in enumerate((lo_name, hi_name)):
            self.property_widgets[n] = w.end(i)
            self.property_labels[n] = label
        self._update_label(lo_name)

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
        ent = self.current_entity
        if ent is None:
            return None
        d = default_values(ent)
        return d[prop_name] if prop_name in d else ent.property_default(prop_name)

    def is_modified(self, prop_name):
        ent = self.current_entity
        if ent is None or prop_name not in ent.properties:
            return False
        default = self.default_of(prop_name)
        return default is not None and not same_value(ent.get_property(prop_name), default)

    def _update_label(self, prop_name):
        label = self.property_labels.get(prop_name)
        if label is not None:
            label.set_modified(any(self.is_modified(n) for n in label.names))

    def reset_properties(self, names):
        names = [n for n in names if self.is_modified(n)]
        if len(names) == 1:
            self.reset_property(names[0])
        elif names:
            self.undo_stack.push(PropertiesChangeCommand(
                self.current_entity, {n: self.default_of(n) for n in names}, merge=False, label="Reset"))

    def paste_values(self, names, text):
        text = (text or "").strip()
        if len(names) == 1:
            self.update_prop(names[0], text, merge=False)
            return
        parts = [p.strip() for p in text.replace(";", ",").split(",")]
        if len(parts) == len(names):
            try:
                self.update_range(names[0], names[1], float(parts[0]), float(parts[1]), merge=False)
            except ValueError:
                pass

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

    def update_range(self, lo_name, hi_name, lo, hi, merge=True):
        """Set a Min .. Max pair as one undo step (merged per drag)."""
        ent = self.current_entity
        if not ent or lo_name not in ent.properties or hi_name not in ent.properties:
            return
        lo, hi = self._coerce(lo_name, lo), self._coerce(hi_name, hi)
        if lo is None or hi is None:
            return
        lo = min(lo, hi)
        values = {n: v for n, v in ((lo_name, lo), (hi_name, hi)) if ent.get_property(n) != v}
        if values:
            label = ent.ranges.get(lo_name, (lo_name,))[0]
            self.undo_stack.push(PropertiesChangeCommand(ent, values, merge=merge, group=self._drag_group,
                                                         label=label))

    def _coerce(self, name, value):
        """The value cast to the property's type and clamped to its range; None if it doesn't parse."""
        data = self.current_entity.properties[name]
        dtype = data["type"]
        try:
            if dtype == int:
                value = int(round(float(value)))
            elif dtype == float:
                value = float(value)
        except (TypeError, ValueError):
            return None
        if data.get("min") is not None:
            value = max(data["min"], value)
        if data.get("max") is not None:
            value = min(data["max"], value)
        return value

    def update_prop(self, name, value, merge=True, group=None):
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
            self.undo_stack.push(PropertyChangeCommand(ent, name, value, merge=merge, group=group))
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

    def _build_ground_layer_controls(self):
        from src.ui.widgets.ground_layer_list import GroundLayerList
        self._layer_list = GroundLayerList(self, self.current_entity, self.editor_window)
        return self._layer_list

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
            from src.core.roads import ROAD_CLASSES
            cls.addItems(list(ROAD_CLASSES))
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
