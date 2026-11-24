"""File > Create BeamNG Level: build a complete level (skeleton + terrain + content + definitions)."""
import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QFormLayout, QLineEdit, QPlainTextEdit, QComboBox, QCheckBox, QWidget,
                             QHBoxLayout, QToolButton, QFileDialog, QDialogButtonBox, QLabel, QMessageBox,
                             QVBoxLayout, QGroupBox)

from src.exporters.beamng_level import SKY_PRESETS, slugify
from src.ui import icons


class NewLevelDialog(QDialog):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.service = editor.asset_service
        st = editor.settings
        # Settings saved in the project by the last Create (TerrainEntity.beamng_level) win over the
        # app-wide defaults in QSettings, which only seed projects that never created a level.
        saved = dict(getattr(editor.root_terrain, "beamng_level", None) or {})
        self.setWindowTitle("Create BeamNG Level")
        self.resize(640, 640)
        lay = QVBoxLayout(self)

        intro = QLabel("Builds a complete, drivable level: terrain, roads, bridges, water, forests, ground "
                       "cover and roadside objects, with sky, sun and a spawn point. Game and mod assets are "
                       "referenced (not copied); your project's assets/ folder is copied into the level.")
        intro.setWordWrap(True)
        intro.setObjectName("hint")
        lay.addWidget(intro)

        info = QGroupBox("Level")
        form = QFormLayout(info)
        project = editor.project_manager.project_name if editor.project_manager.current_project_path else ""
        self.title = QLineEdit(saved.get("title") or project.replace("_", " ") or "My Terrano Level")
        self.level_id = QLineEdit(saved.get("level_id") or slugify(self.title.text()))
        # A saved id that isn't the title's slug was typed by hand: keep it when the title changes
        self._id_edited = self.level_id.text() != slugify(self.title.text())
        self.level_id.textEdited.connect(lambda _t: setattr(self, "_id_edited", True))
        self.title.textChanged.connect(self._title_changed)
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Shown in the level selector")
        self.description.setFixedHeight(60)
        self.description.setPlainText(saved.get("description", ""))
        self.authors = QLineEdit(saved.get("authors", st.value("beamng/authors", "")))
        self.sky = QComboBox()
        self.sky.addItems(list(SKY_PRESETS))
        self.sky.setCurrentText(saved.get("sky") or st.value("beamng/sky", "Afternoon"))
        form.addRow("Title", self.title)
        form.addRow("Level id (folder)", self.level_id)
        form.addRow("Description", self.description)
        form.addRow("Authors", self.authors)
        form.addRow("Sky", self.sky)
        media_row = QWidget()
        mh = QHBoxLayout(media_row)
        mh.setContentsMargins(0, 0, 0, 0)
        from src.ui.panels.level_media_panel import LevelMediaPanel
        self.media_label = QLabel(LevelMediaPanel.summary(editor.root_terrain.level_media))
        self.media_label.setObjectName("hint")
        self.media_label.setWordWrap(True)
        media_btn = QToolButton()
        media_btn.setIcon(icons.icon("camera"))
        media_btn.setText("Edit...")
        media_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        media_btn.setToolTip("Pick the level's pictures and spawn points in the Level Media panel")
        media_btn.clicked.connect(self._edit_media)
        mh.addWidget(self.media_label, 1)
        mh.addWidget(media_btn)
        form.addRow("Pictures, spawns", media_row)
        lay.addWidget(info)

        out = QGroupBox("Output")
        oform = QFormLayout(out)
        user = self.service.user_dir
        default_levels = os.path.join(user, "levels") if user else ""
        self.levels_dir = self._path_row(oform, "Levels folder", saved.get("levels_dir")
                                         or st.value("beamng/new_levels_dir", "") or default_levels, directory=True)
        self.target = QLabel()
        self.target.setObjectName("hint")
        oform.addRow("", self.target)
        self.zip = QCheckBox("Also write a mod zip (to share or install in mods/)")
        self.zip.setChecked(bool(saved.get("zip", st.value("beamng/new_zip", "false") == "true")))
        proj = editor.project_manager.current_project_path
        self.zip_path = self._path_row(oform, "Zip file", saved.get("zip_path", ""), directory=False)
        self.zip_path.setPlaceholderText(os.path.join(proj or os.path.expanduser("~"), "<level id>.zip"))
        oform.addRow(self.zip)
        note = QLabel("Don't put the zip in mods/ while the unpacked level is in levels/: the game would find "
                      "the level twice.")
        note.setWordWrap(True)
        note.setObjectName("hint")
        oform.addRow(note)
        lay.addWidget(out)

        content = QGroupBox("Content")
        cform = QFormLayout(content)
        from src.ui.widgets.resource_field import ResourceField
        self.base = ResourceField(self.service, "terrain_material", False,
                                  saved.get("base_material") or st.value("beamng/base_material", "Grass"))
        self.res = QComboBox()
        self.res.addItems(["Auto", "512", "1024", "2048", "4096", "8192"])
        self.res.setCurrentText(str(saved.get("resolution", "Auto")))
        cform.addRow("Base terrain material", self.base)
        cform.addRow("Terrain resolution", self.res)
        self.boxes = {}
        for key, label, available in (
                ("markings", "Road line markings", bool(editor.road_entities())),
                ("ai_roads", "AI road network (traffic, AI drivers, navigation)", bool(editor.road_entities())),
                ("bridges", "Bridges (decks and supports)", bool(editor.road_entities())),
                ("water", "Water (rivers, lakes, swamps, sea)", bool(editor.water_entities())),
                ("roadside", "Roadside objects", bool(editor.roadside_entities())),
                ("ambience", "Ambient sound (zones, wind in the trees, rivers, shores)",
                 bool(editor.ambience_entities())),
                ("foliage", "Foliage (forest items)", bool(editor.foliage_entities())),
                ("color_map", "Terrain colour map (natural variation, like stock levels)", True),
                ("credit", "Credit Terrano (in the description and faintly on the colour map)", True)):
            box = QCheckBox(label)
            default = st.value(f"beamng/{key}", "true") == "true"
            box.setChecked(bool(saved.get("content", {}).get(key, default)) and available)
            box.setEnabled(available)
            cform.addRow(box)
            self.boxes[key] = box
        lay.addWidget(content)

        self.status = QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Create Level")
        self.buttons.accepted.connect(self._create)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

        self.level_id.textChanged.connect(lambda _t: self._update_target())
        self.levels_dir.textChanged.connect(lambda _t: self._update_target())
        self.service.catalog_changed.connect(self._update_status)
        self._update_target()
        self._update_status()

    def _save_to_project(self, levels_dir):
        """Keep this dialog's values in the project (saved with it), so the next Create starts from them."""
        root = self.editor.root_terrain
        old = dict(getattr(root, "beamng_level", None) or {})
        # Content boxes that are disabled (no such nodes now) keep their earlier choice
        content = dict(old.get("content", {}))
        content.update({k: b.isChecked() for k, b in self.boxes.items() if b.isEnabled()})
        new = {
            "title": self.title.text().strip(),
            "level_id": slugify(self.level_id.text()),
            "description": self.description.toPlainText().strip(),
            "authors": self.authors.text(),
            "sky": self.sky.currentText(),
            "levels_dir": levels_dir,
            "zip": self.zip.isChecked(),
            "zip_path": self.zip_path.text().strip(),
            "base_material": self.base.text().strip(),
            "resolution": self.res.currentText(),
            "content": content,
        }
        if new != old:
            root.beamng_level = new
            self.editor.mark_dirty()

    def _edit_media(self):
        """Close the dialog (keeping its values) and show the Level Media panel."""
        self._save_to_project(self.levels_dir.text().strip())
        ed = self.editor
        ed.dock_level_media.show()
        ed.dock_level_media.raise_()
        self.reject()

    def _path_row(self, form, label, value, directory):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(value)
        btn = QToolButton()
        btn.setIcon(icons.icon("folder"))
        btn.setToolTip("Browse")

        def browse():
            if directory:
                p = QFileDialog.getExistingDirectory(self, label, edit.text())
            else:
                p, _ = QFileDialog.getSaveFileName(self, label, edit.text() or edit.placeholderText(),
                                                   "Zip (*.zip)")
            if p:
                edit.setText(p)
        btn.clicked.connect(browse)
        h.addWidget(edit, 1)
        h.addWidget(btn)
        form.addRow(label, w)
        return edit

    def _title_changed(self, text):
        if not self._id_edited:
            self.level_id.setText(slugify(text))

    def _update_target(self):
        lid = slugify(self.level_id.text())
        d = self.levels_dir.text().strip()
        path = os.path.join(d, lid) if d else ""
        exists = bool(path) and os.path.exists(path)
        self.target.setText((path or "(choose a folder)") + ("   - exists, will be replaced" if exists else ""))

    def _update_status(self):
        ok = self.service.scanned
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)
        if not ok:
            self.status.setText("Waiting for the BeamNG asset index..." if self.service.install_dir else
                                "BeamNG install not found: set it in Edit > Preferences.")
            self.status.setStyleSheet("color: #f0ad4e;")
        else:
            self.status.setText("")

    def _create(self):
        from src.exporters.beamng import BeamNGExportOptions
        from src.exporters.beamng_level import NewLevelOptions, create_level
        ed = self.editor
        lid = slugify(self.level_id.text())
        levels_dir = self.levels_dir.text().strip()
        if not levels_dir:
            QMessageBox.warning(self, "Create Level", "Choose a levels folder.")
            return
        target = os.path.join(levels_dir, lid)
        overwrite = False
        if os.path.exists(target):
            if not os.path.exists(os.path.join(target, "info.json")):
                QMessageBox.critical(self, "Create Level", f"{target} exists and is not a level folder.")
                return
            if QMessageBox.question(self, "Create Level", f"{target} already exists. Replace it?") != \
                    QMessageBox.StandardButton.Yes:
                return
            overwrite = True
        zip_path = ""
        if self.zip.isChecked():
            zip_path = self.zip_path.text().strip() or os.path.join(
                ed.project_manager.current_project_path or os.path.expanduser("~"), f"{lid}.zip")

        st = ed.settings
        st.setValue("beamng/new_levels_dir", levels_dir)
        st.setValue("beamng/authors", self.authors.text())
        st.setValue("beamng/sky", self.sky.currentText())
        st.setValue("beamng/new_zip", "true" if self.zip.isChecked() else "false")
        st.setValue("beamng/base_material", self.base.text())
        for key, box in self.boxes.items():
            if box.isEnabled():
                st.setValue(f"beamng/{key}", "true" if box.isChecked() else "false")
        self._save_to_project(levels_dir)

        b = self.boxes
        eo = BeamNGExportOptions(
            resolution=0 if self.res.currentText() == "Auto" else int(self.res.currentText()),
            base_material=self.base.text().strip() or "Grass", markings=b["markings"].isChecked(),
            ai_roads=b["ai_roads"].isChecked(), bridges=b["bridges"].isChecked(), water=b["water"].isChecked(), roadside=b["roadside"].isChecked(),
            ambience=b["ambience"].isChecked(), foliage=b["foliage"].isChecked())
        opts = NewLevelOptions(level_id=lid, title=self.title.text().strip(),
                               description=self.description.toPlainText().strip(), authors=self.authors.text(),
                               levels_dir=levels_dir, zip_path=zip_path, sky=self.sky.currentText(),
                               overwrite=overwrite, project_dir=ed.project_manager.current_project_path,
                               color_map=b["color_map"].isChecked(),
                               credit=b["credit"].isChecked(),
                               media=ed.root_terrain.level_media.copy())
        catalog, size = self.service.catalog, ed.root_terrain.get_property("Size")

        def job(progress):
            return create_level(catalog, opts, ed.render_data.heightmap.copy(), size, ed.root_terrain,
                                ed.road_entities(), eo, ed.foliage_entities(), ed.ground_cover_entities(),
                                ed.water_entities(), ed.roadside_entities(), progress=progress,
                                building_entities=ed.building_entities(),
                                ambience_entities=ed.ambience_entities())

        self.hide()      # the progress dialog takes the focus
        try:
            ok, msg, level_dir = ed.run_export_job(f"Creating '{opts.title or lid}'", "package", job, parent=ed)
        except Exception as e:
            ok, msg, level_dir = False, f"Level creation failed: {e}", None
        if not ok:
            self.show()
            QMessageBox.critical(self, "Create Level", msg)
            return
        from src.ui.editor_window import show_done_dialog
        show_done_dialog(ed, "Create Level", msg, level_dir)
        self.accept()
