"""
Inspector widget for properties that reference BeamNG assets (define_property(..., resource=...)).

Shows a thumbnail, the value (still editable as text; comma-separated for multi fields), a status
badge (found / needs a mod / missing) and a browse button opening the resource picker. Assets can be
dropped onto it from the Resources panel. Emits valueEdited(str) when the user commits a change.
"""
from PyQt6.QtCore import Qt, pyqtSignal, QSize
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QLineEdit, QToolButton, QLabel
from src.ui import icons

from src.ui.asset_browser import ASSET_MIME

STATUS = {
    "ok": ("✓", "#5cb85c"),
    "mod": ("⚠", "#f0ad4e"),
    "missing": ("✗", "#d9534f"),
    "empty": ("", "#a0a0a0"),
    "unscanned": ("…", "#a0a0a0"),
}
SEVERITY = {"missing": 3, "mod": 2, "unscanned": 1, "ok": 0, "empty": 0}


class ResourceField(QWidget):
    valueEdited = pyqtSignal(str)

    def __init__(self, service, spec, multi=False, value="", parent=None):
        super().__init__(parent)
        self.service = service
        self.spec = spec
        self.multi = multi
        self.setAcceptDrops(True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        self.thumb = QLabel()
        self.thumb.setFixedSize(22, 22)
        self.thumb.setStyleSheet("background-color: #333; border-radius: 3px;")
        self.edit = QLineEdit(str(value))
        self.edit.setCursorPosition(0)   # show the start of long lists
        self.edit.setPlaceholderText("(none)")
        self.edit.editingFinished.connect(self._commit)
        self.edit.textChanged.connect(lambda _t: self.validate())
        self.badge = QLabel()
        self.badge.setFixedWidth(14)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.browse = QToolButton()
        self.browse.setIcon(icons.icon("library"))
        self.browse.setToolTip("Browse BeamNG assets")
        self.browse.clicked.connect(self.open_picker)
        self.is_sound = "sound" in str(spec).split("|")
        if self.is_sound:
            # Sounds have no thumbnail: a play / stop button instead
            self.thumb.hide()
            self.play = QToolButton()
            self.play.setIcon(icons.icon("sound"))
            self.play.setToolTip("Listen to this sound (click again to stop)")
            self.play.clicked.connect(self._play)
            lay.addWidget(self.play)
        lay.addWidget(self.thumb)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.badge)
        lay.addWidget(self.browse)

        self._last = str(value)
        service.catalog_changed.connect(self.validate)
        service.thumbnail_ready.connect(self._thumb_ready)
        self._thumb_key = None
        self.validate()

    # Inspector refresh protocol (refresh_values uses text()/setText())
    def text(self):
        return self.edit.text()

    def setText(self, value):
        self.edit.blockSignals(True)
        self.edit.setText(str(value))
        self.edit.setCursorPosition(0)
        self.edit.blockSignals(False)
        self._last = str(value)
        self.validate()

    def _commit(self):
        text = self._normalise(self.edit.text())
        if text != self.edit.text():
            self.setText(text)
        if text != self._last:
            self._last = text
            self.valueEdited.emit(text)

    def _normalise(self, text):
        if not self.multi:
            return text.strip()
        return ", ".join(v.strip() for v in text.split(",") if v.strip())

    # -- validation ------------------------------------------------------------------------------
    def validate(self):
        results = self.service.check_list(self.spec, self.edit.text(), self.multi)
        worst = max((r[1] for r in results), key=lambda s: SEVERITY[s], default="empty")
        sym, color = STATUS[worst]
        glyph = {"ok": "check", "mod": "warning", "missing": "error"}.get(worst)
        if glyph:
            self.badge.setPixmap(icons.pixmap(glyph, 14, color, self.devicePixelRatioF()))
        else:
            self.badge.clear()
            self.badge.setText(sym)
            self.badge.setStyleSheet(f"color: {color}; font-weight: bold;")
        tips = []
        for value, status, asset in results:
            if status == "ok":
                tips.append(f"✓ {value}: {asset.source_label}")
            elif status == "mod":
                tips.append(f"⚠ {value}: {asset.source_label} (the level will need this mod)")
            elif status == "missing":
                tips.append(f"✗ {value}: not found in the game, mods or project")
            elif status == "unscanned":
                tips.append(f"{value}: asset index not ready")
        tip = "\n".join(tips) or "No asset set"
        self.badge.setToolTip(tip)
        self.edit.setToolTip(tip)
        first = next((a for _v, _s, a in results if a is not None), None)
        self._set_thumb(first)

    def _play(self):
        from src.ui.ambience_player import SamplePreview
        SamplePreview.instance().toggle(self.edit.text().strip())

    def _set_thumb(self, asset):
        if self.is_sound:
            return
        if asset is None:
            self._thumb_key = None
            self.thumb.clear()
            return
        self._thumb_key = self.service.thumb_key(asset)
        icon = self.service.thumbnail(asset)
        if icon is not None:
            self.thumb.setPixmap(icon.pixmap(QSize(22, 22)))
        else:
            self.thumb.clear()

    def _thumb_ready(self, key):
        if key == self._thumb_key:
            self.validate()

    # -- picking ---------------------------------------------------------------------------------
    def open_picker(self):
        from src.ui.dialogs.resource_picker import ResourcePicker
        dlg = ResourcePicker(self.service, self.spec, self.multi, self.edit.text(), self.window())
        if dlg.exec():
            self.edit.setText(dlg.result_text())
            self._commit()

    def _accepts(self, md):
        return md.hasFormat(ASSET_MIME)

    def dragEnterEvent(self, e):
        if self._accepts(e.mimeData()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        md = e.mimeData()
        if not self._accepts(md):
            return
        refs = bytes(md.data(ASSET_MIME)).decode("utf-8")
        if self.multi and self.edit.text().strip():
            current = [v.strip() for v in self.edit.text().split(",") if v.strip()]
            for r in (v.strip() for v in refs.split(",")):
                if r and r not in current:
                    current.append(r)
            self.edit.setText(", ".join(current))
        else:
            self.edit.setText(refs.split(",")[0].strip() if not self.multi else refs)
        self._commit()
        e.acceptProposedAction()
