"""Preferences: BeamNG install and user folders used by the asset library and level export."""
from PyQt6.QtWidgets import (QDialog, QFormLayout, QLineEdit, QToolButton, QHBoxLayout, QWidget, QDialogButtonBox,
                             QFileDialog, QLabel, QVBoxLayout)

from src.assets.install import find_install, find_user_folder, is_install
from src.ui import icons


class PreferencesDialog(QDialog):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("Preferences")
        self.resize(640, 220)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        lay.addLayout(form)
        s = service.settings
        self.install = self._row(form, "BeamNG install folder", s.value("beamng/install_dir", "") if s else "",
                                 find_install() or "", "Folder containing BeamNG.drive.exe and content/")
        self.user = self._row(form, "BeamNG user folder", s.value("beamng/user_dir", "") if s else "",
                              find_user_folder() or "", "Folder containing mods/ and levels/")
        note = QLabel("Leave empty to detect automatically (placeholders show what was detected). Game content and "
                      "mods are indexed in the background; the index is cached, so only changed zips are re-read.")
        note.setWordWrap(True)
        note.setObjectName("hint")
        lay.addWidget(note)
        stats = service.catalog.scan_stats
        if stats:
            lay.addWidget(QLabel(f"Index: {stats.get('assets', 0):,} assets, {stats.get('files', 0):,} files in "
                                 f"{stats.get('containers', 0)} containers."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _row(self, form, label, value, detected, tip):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(str(value or ""))
        edit.setPlaceholderText(detected or "(not found)")
        edit.setToolTip(tip)
        btn = QToolButton()
        btn.setIcon(icons.icon("folder"))
        btn.setToolTip("Browse")
        btn.clicked.connect(lambda: self._browse(edit))
        h.addWidget(edit, 1)
        h.addWidget(btn)
        form.addRow(label, w)
        return edit

    def _browse(self, edit):
        d = QFileDialog.getExistingDirectory(self, "Select Folder", edit.text() or edit.placeholderText())
        if d:
            edit.setText(d)

    def _accept(self):
        inst = self.install.text().strip()
        if inst and not is_install(inst):
            self.install.setStyleSheet("border: 1px solid #d9534f;")
            self.install.setToolTip("No content/ folder here; this is not a BeamNG install.")
            return
        self.service.set_folders(inst, self.user.text().strip())
        self.accept()
