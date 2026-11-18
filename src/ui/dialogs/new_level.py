"""File > Create BeamNG Level: build a complete level (skeleton + terrain + content + definitions)."""
import os

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QDialog, QFormLayout, QLineEdit, QPlainTextEdit, QComboBox, QCheckBox, QWidget,
                             QHBoxLayout, QToolButton, QFileDialog, QDialogButtonBox, QLabel, QMessageBox,
                             QApplication, QVBoxLayout, QGroupBox)

from src.exporters.beamng_level import SKY_PRESETS, slugify


class NewLevelDialog(QDialog):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.service = editor.asset_service
        st = editor.settings
        self.setWindowTitle("Create BeamNG Level")
        self.resize(640, 640)
        lay = QVBoxLayout(self)

        intro = QLabel("Builds a complete, drivable level: terrain, roads, bridges, water, forests, ground "
                       "cover and roadside objects, with sky, sun and a spawn point. Game and mod assets are "
                       "referenced (not copied); your project's assets/ folder is copied into the level.")
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #a0a0a0;")
        lay.addWidget(intro)

        info = QGroupBox("Level")
        form = QFormLayout(info)
        project = editor.project_manager.project_name if editor.project_manager.current_project_path else ""
        self.title = QLineEdit(project.replace("_", " ") or "My Terrano Level")
        self.level_id = QLineEdit(slugify(self.title.text()))
        self._id_edited = False
        self.level_id.textEdited.connect(lambda _t: setattr(self, "_id_edited", True))
        self.title.textChanged.connect(self._title_changed)
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Shown in the level selector")
        self.description.setFixedHeight(60)
        self.authors = QLineEdit(st.value("beamng/authors", ""))
        self.sky = QComboBox()
        self.sky.addItems(list(SKY_PRESETS))
        self.sky.setCurrentText(st.value("beamng/sky", "Afternoon"))
        form.addRow("Title", self.title)
        form.addRow("Level id (folder)", self.level_id)
        form.addRow("Description", self.description)
        form.addRow("Authors", self.authors)
        form.addRow("Sky", self.sky)
        lay.addWidget(info)

        out = QGroupBox("Output")
        oform = QFormLayout(out)
        user = self.service.user_dir
        default_levels = os.path.join(user, "levels") if user else ""
        self.levels_dir = self._path_row(oform, "Levels folder", st.value("beamng/new_levels_dir", "")
                                         or default_levels, directory=True)
        self.target = QLabel()
        self.target.setStyleSheet("color: #a0a0a0;")
        oform.addRow("", self.target)
        self.zip = QCheckBox("Also write a mod zip (to share or install in mods/)")
        self.zip.setChecked(st.value("beamng/new_zip", "false") == "true")
        proj = editor.project_manager.current_project_path
        self.zip_path = self._path_row(oform, "Zip file", "", directory=False)
        self.zip_path.setPlaceholderText(os.path.join(proj or os.path.expanduser("~"), "<level id>.zip"))
        oform.addRow(self.zip)
        note = QLabel("Don't put the zip in mods/ while the unpacked level is in levels/: the game would find "
                      "the level twice.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #a0a0a0; font-size: 11px;")
        oform.addRow(note)
        lay.addWidget(out)

        content = QGroupBox("Content")
        cform = QFormLayout(content)
        from src.ui.widgets.resource_field import ResourceField
        self.base = ResourceField(self.service, "terrain_material", False, st.value("beamng/base_material", "Grass"))
        self.res = QComboBox()
        self.res.addItems(["Auto", "512", "1024", "2048", "4096", "8192"])
        cform.addRow("Base terrain material", self.base)
        cform.addRow("Terrain resolution", self.res)
        self.boxes = {}
        for key, label, available in (
                ("markings", "Road line markings", bool(editor.road_entities())),
                ("bridges", "Bridge decks (MeshRoad)", bool(editor.road_entities())),
                ("water", "Water (rivers, lakes, swamps, sea)", bool(editor.water_entities())),
                ("roadside", "Roadside objects", bool(editor.roadside_entities())),
                ("foliage", "Foliage (forest items)", bool(editor.foliage_entities()))):
            box = QCheckBox(label)
            box.setChecked(st.value(f"beamng/{key}", "true") == "true" and available)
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

    def _path_row(self, form, label, value, directory):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(value)
        btn = QToolButton()
        btn.setText("...")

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

        b = self.boxes
        eo = BeamNGExportOptions(
            resolution=0 if self.res.currentText() == "Auto" else int(self.res.currentText()),
            base_material=self.base.text().strip() or "Grass", markings=b["markings"].isChecked(),
            bridges=b["bridges"].isChecked(), water=b["water"].isChecked(), roadside=b["roadside"].isChecked(),
            foliage=b["foliage"].isChecked())
        opts = NewLevelOptions(level_id=lid, title=self.title.text().strip(),
                               description=self.description.toPlainText().strip(), authors=self.authors.text(),
                               levels_dir=levels_dir, zip_path=zip_path, sky=self.sky.currentText(),
                               overwrite=overwrite, project_dir=ed.project_manager.current_project_path)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, msg, level_dir = create_level(
                self.service.catalog, opts, ed.render_data.heightmap, ed.root_terrain.get_property("Size"),
                ed.root_terrain, ed.road_entities(), eo, ed.foliage_entities(), ed.ground_cover_entities(),
                ed.water_entities(), ed.roadside_entities())
        except Exception as e:
            ok, msg, level_dir = False, f"Level creation failed: {e}", None
        finally:
            QApplication.restoreOverrideCursor()
        if not ok:
            QMessageBox.critical(self, "Create Level", msg)
            return
        box = QMessageBox(QMessageBox.Icon.Information, "Create Level", msg, parent=self)
        open_btn = box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() is open_btn and level_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(level_dir))
        self.accept()
