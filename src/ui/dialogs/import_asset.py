"""File > Import Asset: bring your own models, terrain materials and forest items into the project."""
import os

from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QTabWidget, QWidget, QFormLayout, QLineEdit, QToolButton,
                             QHBoxLayout, QFileDialog, QDialogButtonBox, QMessageBox, QComboBox, QLabel)
from src.ui.widgets.value_field import SpinBox, DoubleSpinBox

from src.assets import project_assets as pa
from src.ui.widgets.resource_field import ResourceField
from src.ui import icons

GROUND_MODELS = ["GRASS", "DIRT", "ROCK", "ASPHALT", "SAND", "GRAVEL", "MUD", "SNOW", "CONCRETE", "FOREST"]
IMAGES = "Images (*.png *.jpg *.jpeg *.dds *.tga)"


class ImportAssetDialog(QDialog):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.service = editor.asset_service
        self.project = editor.project_manager.current_project_path
        self.setWindowTitle("Import Asset into Project")
        self.resize(620, 380)
        lay = QVBoxLayout(self)
        where = QLabel(f"Imported files go into {os.path.join(self.project, 'assets')}; a new BeamNG level "
                       "copies them into the level." if self.project else
                       "Save the project first: imported assets live in the project folder.")
        where.setWordWrap(True)
        where.setObjectName("hint")
        lay.addWidget(where)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)

        # Model
        w = QWidget()
        f = QFormLayout(w)
        self.dae = self._file_row(f, "Collada model (.dae)", "Collada (*.dae)")
        self.model_name = QLineEdit()
        self.model_name.setPlaceholderText("(file name)")
        f.addRow("Name", self.model_name)
        self.make_item = QComboBox()
        self.make_item.addItems(["Model only", "Also create a forest item (for Foliage / Roadside)"])
        f.addRow("", self.make_item)
        f.addRow(QLabel("Textures referenced by the model's materials are copied next to it, and a "
                        "main.materials.json is written."))
        self.tabs.addTab(w, "Model")

        # Terrain material
        w = QWidget()
        f = QFormLayout(w)
        self.tm_name = QLineEdit()
        f.addRow("Name", self.tm_name)
        self.tm_maps = {}
        for kind, label in (("baseColor", "Base colour *"), ("normal", "Normal"), ("roughness", "Roughness"),
                            ("ao", "Ambient occlusion"), ("height", "Height")):
            self.tm_maps[kind] = self._file_row(f, label, IMAGES)
        self.tm_base = ResourceField(self.service, "terrain_material", False, "Grass")
        f.addRow("Based on", self.tm_base)
        self.tm_ground = QComboBox()
        self.tm_ground.addItems(GROUND_MODELS)
        f.addRow("Ground model", self.tm_ground)
        f.addRow(QLabel("Maps you leave empty keep the 'based on' material's textures."))
        self.tabs.addTab(w, "Terrain Material")

        # Forest item
        w = QWidget()
        f = QFormLayout(w)
        self.fi_name = QLineEdit()
        f.addRow("Name", self.fi_name)
        self.fi_shape = ResourceField(self.service, "shape", False, "")
        f.addRow("Model", self.fi_shape)
        self.fi_radius = DoubleSpinBox()
        self.fi_radius.setRange(0.05, 20.0)
        self.fi_radius.setValue(0.5)
        self.fi_radius.setSuffix(" m")
        f.addRow("Collision radius", self.fi_radius)
        self.tabs.addTab(w, "Forest Item")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Import")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.project))
        buttons.accepted.connect(self._import)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _file_row(self, form, label, filt):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit()
        btn = QToolButton()
        btn.setIcon(icons.icon("folder"))
        btn.setToolTip("Browse")
        btn.clicked.connect(lambda: self._browse(edit, filt))
        h.addWidget(edit, 1)
        h.addWidget(btn)
        form.addRow(label, w)
        return edit

    def _browse(self, edit, filt):
        p, _ = QFileDialog.getOpenFileName(self, "Select File", edit.text(), filt)
        if p:
            edit.setText(p)

    def _import(self):
        try:
            tab = self.tabs.currentIndex()
            if tab == 0:
                path = self.dae.text().strip()
                if not os.path.isfile(path):
                    raise ValueError("Choose a .dae file.")
                shape, mats, warns = pa.import_model(self.project, path, self.model_name.text().strip() or None)
                msg = f"Imported {shape} with {len(mats)} material(s)."
                if self.make_item.currentIndex() == 1:
                    item = pa.add_forest_item(self.project, os.path.splitext(os.path.basename(shape))[0], shape)
                    msg += f"\nForest item '{item}' created."
                if warns:
                    msg += "\n\n" + "\n".join(warns)
            elif tab == 1:
                maps = {k: e.text().strip() for k, e in self.tm_maps.items() if e.text().strip()}
                for k, p in maps.items():
                    if not os.path.isfile(p):
                        raise ValueError(f"File not found: {p}")
                base = self.service.catalog.find("terrain_material", self.tm_base.text().strip())
                base_def = self.service.catalog.definition(base) if base is not None else None
                if base_def is None:
                    raise ValueError("Choose a 'based on' terrain material that exists (the index must be ready).")
                from src.exporters.beamng_level import _absolutize
                base_def = _absolutize(base_def, base.vpath)
                name = pa.import_terrain_material(self.project, self.tm_name.text().strip() or "my_terrain",
                                                  maps, base_def, self.tm_ground.currentText())
                msg = f"Terrain material '{name}' imported."
            else:
                shape = self.fi_shape.text().strip()
                if not shape:
                    raise ValueError("Choose a model.")
                name = pa.add_forest_item(self.project, self.fi_name.text().strip() or os.path.splitext(
                    os.path.basename(shape))[0], shape, self.fi_radius.value())
                msg = f"Forest item '{name}' created."
        except Exception as e:
            QMessageBox.critical(self, "Import Asset", str(e))
            return
        self.service.rescan()
        QMessageBox.information(self, "Import Asset", msg + "\n\nIt appears under Project in the Asset Browser.")
