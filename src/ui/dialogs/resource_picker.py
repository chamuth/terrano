"""Dialog for choosing BeamNG assets for a resource field (filtered to the field's asset kinds)."""
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QDialogButtonBox, QLabel, QPushButton

from src.assets.catalog import KIND_LABELS, spec_kinds
from src.ui.asset_browser import AssetBrowser


class ResourcePicker(QDialog):
    def __init__(self, service, spec, multi=False, current="", parent=None):
        super().__init__(parent)
        kinds = spec_kinds(spec)
        self.setWindowTitle("Choose " + " / ".join(KIND_LABELS[k] for k in kinds))
        self.resize(1000, 620)
        self.multi = multi
        self.current = [v.strip() for v in str(current).split(",") if v.strip()] if multi else \
            ([str(current).strip()] if str(current).strip() else [])
        self._result = None

        lay = QVBoxLayout(self)
        self.browser = AssetBrowser(service, spec=spec, multi=multi)
        lay.addWidget(self.browser, 1)
        hint = QLabel("Double-click to choose." + (" Ctrl/Shift-click selects several; 'Add' keeps the current "
                                                   "items, 'Replace' swaps them." if multi else ""))
        hint.setStyleSheet("color: #a0a0a0;")
        lay.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        if multi:
            add = QPushButton("Add")
            add.clicked.connect(lambda: self._finish("add"))
            buttons.addButton(add, QDialogButtonBox.ButtonRole.AcceptRole)
            rep = QPushButton("Replace")
            rep.clicked.connect(lambda: self._finish("replace"))
            buttons.addButton(rep, QDialogButtonBox.ButtonRole.ActionRole)
        else:
            ok = QPushButton("Select")
            ok.setDefault(True)
            ok.clicked.connect(lambda: self._finish("replace"))
            buttons.addButton(ok, QDialogButtonBox.ButtonRole.AcceptRole)
            clear = QPushButton("Clear")
            clear.clicked.connect(self._clear)
            buttons.addButton(clear, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.browser.activated.connect(lambda _a: self._finish("add" if multi else "replace"))

    def _clear(self):
        self._result = ""
        self.accept()

    def _finish(self, mode):
        refs = [a.ref for a in self.browser.selected_assets() if a is not None]
        if not refs:
            a = self.browser.current_asset()
            refs = [a.ref] if a is not None else []
        if not refs:
            return
        if not self.multi:
            self._result = refs[0]
        elif mode == "add":
            out = list(self.current)
            out += [r for r in refs if r not in out]
            self._result = ", ".join(out)
        else:
            self._result = ", ".join(dict.fromkeys(refs))
        self.accept()

    def result_text(self):
        return self._result if self._result is not None else ", ".join(self.current)
