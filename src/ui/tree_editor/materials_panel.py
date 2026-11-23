"""
Materials tab of the Tree Editor (SpeedTree's Materials Bar): the tree's material slots. Each slot takes
its textures from a stock set (common content, always in the game), a material of the asset library,
or images imported into the project; plus a tint and, for leaves, the cards cut from the atlas, which
can be measured from its opacity and corrected per spray (stem at the bottom, or skipped).
"""
import copy

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (QColorDialog, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
                             QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QStackedWidget, QTableWidget, QVBoxLayout, QWidget)
from src.ui.widgets.value_field import SpinBox, DoubleSpinBox

from src.trees import materials
from src.ui import icons

SOURCES = [("stock", "Stock texture set"), ("catalog", "Library material"), ("import", "Imported images")]
OVERRIDES = [("", "Auto"), ("bottom", "Stem at bottom"), ("skip", "Skip")]


class MaterialsPanel(QWidget):
    def __init__(self, apply, load_image, service, project_dir, parent=None):
        super().__init__(parent)
        self.apply = apply                  # apply(text, fn(doc), merge_key)
        self.load_image = load_image        # map path -> PIL image or None
        self.service = service
        self.project = project_dir
        self.doc = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.slots = QListWidget()
        self.slots.setMaximumHeight(110)
        self.slots.currentItemChanged.connect(lambda *_: self._show_slot())
        row.addWidget(self.slots, 1)
        col = QVBoxLayout()
        add = QPushButton(icons.icon("add"), "")
        add.setToolTip("Add a material slot (generators pick slots in their Material fields)")
        add.clicked.connect(self._add_slot)
        self.remove = QPushButton(icons.icon("delete"), "")
        self.remove.setToolTip("Remove the slot")
        self.remove.clicked.connect(self._remove_slot)
        col.addWidget(add)
        col.addWidget(self.remove)
        col.addStretch()
        row.addLayout(col)
        lay.addLayout(row)

        form = QFormLayout()
        lay.addLayout(form)
        self.kind = QComboBox()
        self.kind.addItem("Bark (opaque)", "bark")
        self.kind.addItem("Leaves (alpha tested, two-sided)", "leaf")
        self.kind.addItem("Fruit (opaque mesh)", "fruit")
        self.kind.activated.connect(lambda _i: self._set({"kind": self.kind.currentData()}))
        form.addRow("Kind", self.kind)
        self.source = QComboBox()
        for key, label in SOURCES:
            self.source.addItem(label, key)
        self.source.activated.connect(self._source_changed)
        form.addRow("Source", self.source)
        self.stack = QStackedWidget()
        form.addRow("", self.stack)
        # stock
        self.stock = QComboBox()
        self.stock.activated.connect(lambda _i: self._set({"set": self.stock.currentData()}, cards=True))
        self.stack.addWidget(self.stock)
        # catalog
        cat_w = QWidget()
        cl = QHBoxLayout(cat_w)
        cl.setContentsMargins(0, 0, 0, 0)
        if service is not None:
            from src.ui.widgets.resource_field import ResourceField
            self.catalog_field = ResourceField(service, "material")
            self.catalog_field.valueEdited.connect(self._pick_catalog)
            cl.addWidget(self.catalog_field)
        else:
            self.catalog_field = None
            cl.addWidget(QLabel("The asset library is not loaded."))
        self.stack.addWidget(cat_w)
        # import
        imp = QWidget()
        il = QVBoxLayout(imp)
        il.setContentsMargins(0, 0, 0, 0)
        self.import_btn = QPushButton(icons.icon("import"), "Import images...")
        self.import_btn.setToolTip("Pick a colour image (its alpha, or a separate opacity image, cuts the "
                                   "leaves) and optionally a normal map; they are copied into the project "
                                   "and into exported levels.")
        self.import_btn.clicked.connect(self._import)
        il.addWidget(self.import_btn)
        self.import_label = QLabel("")
        self.import_label.setObjectName("hint")
        self.import_label.setWordWrap(True)
        il.addWidget(self.import_label)
        self.stack.addWidget(imp)
        self.tint = QPushButton()
        self.tint.clicked.connect(self._pick_tint)
        form.addRow("Tint", self.tint)
        self.alpha = SpinBox()
        self.alpha.setRange(1, 254)
        self.alpha.setToolTip("Alpha test threshold (0-255): higher cuts more of the soft leaf edges.")
        self.alpha.setKeyboardTracking(False)
        self.alpha.valueChanged.connect(lambda v: self._set({"alphaRef": int(v)}, merge="alpha"))
        form.addRow("Alpha ref", self.alpha)
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setObjectName("hint")
        lay.addWidget(self.warning)

        # cards
        self.cards_box = QWidget()
        cb = QVBoxLayout(self.cards_box)
        cb.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        self.cards_label = QLabel("")
        head.addWidget(self.cards_label, 1)
        self.measure_btn = QPushButton(icons.icon("refresh"), "Measure cards")
        self.measure_btn.setToolTip("Find the sprays in the atlas from its opacity: each becomes a card, "
                                    "attached at its thinner end (the stem).")
        self.measure_btn.clicked.connect(self.measure)
        head.addWidget(self.measure_btn)
        cb.addLayout(head)
        self.atlas = QLabel()
        self.atlas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.atlas.setMinimumHeight(200)
        cb.addWidget(self.atlas)
        self.card_table = QTableWidget(0, 2)
        self.card_table.setHorizontalHeaderLabels(["Card", "Stem"])
        self.card_table.verticalHeader().setVisible(False)
        self.card_table.setMaximumHeight(150)
        cb.addWidget(self.card_table)
        lay.addWidget(self.cards_box, 1)

    # -- state --
    def set_doc(self, doc):
        self.doc = doc
        cur = self.current()
        self.slots.blockSignals(True)
        self.slots.clear()
        for name, slot in (doc or {}).get("materials", {}).items():
            it = QListWidgetItem(icons.icon("leaf" if slot.get("kind") == "leaf" else "branch"), name)
            it.setData(Qt.ItemDataRole.UserRole, name)
            self.slots.addItem(it)
        self.slots.blockSignals(False)
        names = [self.slots.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.slots.count())]
        self.slots.setCurrentRow(names.index(cur) if cur in names else (0 if names else -1))
        self._show_slot()

    def current(self):
        it = self.slots.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def slot(self):
        name = self.current()
        return (self.doc or {}).get("materials", {}).get(name) if name else None

    def _show_slot(self):
        s = self.slot()
        for w in (self.kind, self.source, self.stock, self.alpha):
            w.blockSignals(True)
        on = s is not None
        for w in (self.kind, self.source, self.stack, self.tint, self.alpha, self.cards_box):
            w.setEnabled(on)
        self.remove.setEnabled(on and self.current() != "bark")
        if not on:
            for w in (self.kind, self.source, self.stock, self.alpha):
                w.blockSignals(False)
            return
        kind = s.get("kind", "bark")
        self.kind.setCurrentIndex(self.kind.findData(kind))
        src = s.get("source", "stock")
        self.source.setCurrentIndex(self.source.findData(src))
        self.stack.setCurrentIndex([k for k, _l in SOURCES].index(src))
        self.stock.clear()
        for label, prefix, k in materials.stock_sets():
            if k == kind:
                self.stock.addItem(label, prefix)
        if s.get("set"):
            i = self.stock.findData(s["set"])
            if i < 0:
                self.stock.addItem(s["set"], s["set"])
                i = self.stock.count() - 1
            self.stock.setCurrentIndex(i)
        if self.catalog_field is not None:
            self.catalog_field.setText(s.get("material", ""))
        if src == "import":
            self.import_label.setText("\n".join(f"{k}: {v}" for k, v in materials.maps(s).items()) or
                                      "No images yet.")
        tint = s.get("tint", "#ffffff")
        c = QColor(tint)
        self.tint.setText(tint)
        self.tint.setStyleSheet(f"background-color: {tint}; color: {'#000' if c.lightness() > 128 else '#fff'};")
        self.alpha.setValue(int(s.get("alphaRef", 90)))
        self.alpha.setEnabled(kind == "leaf")
        for w in (self.kind, self.source, self.stock, self.alpha):
            w.blockSignals(False)
        if materials.is_common(s):
            self.warning.setText("")
        else:
            origin = s.get("origin") or "another level or mod"
            self.warning.setText(f"These textures come from {origin}: levels using this tree need it "
                                 "installed (Create BeamNG Level lists it as a dependency).")
        self.cards_box.setVisible(kind == "leaf")
        if kind == "leaf":
            self._show_cards()

    def _set(self, changes, cards=False, merge=None):
        name = self.current()
        if not name:
            return

        def fn(doc):
            slot = doc["materials"][name]
            slot.update(changes)
            if cards:
                slot.pop("cards", None)
                slot.pop("card_overrides", None)
        self.apply(f"Change material {name}", fn, (name, merge) if merge else None)

    # -- sources --
    def _source_changed(self, _i):
        src = self.source.currentData()
        s = self.slot()
        if s is None or src == s.get("source"):
            return
        self.stack.setCurrentIndex([k for k, _l in SOURCES].index(src))
        if src == "stock":
            sets = [p for _l, p, k in materials.stock_sets() if k == s.get("kind")]
            self._replace(dict(s, source="stock", set=sets[0] if sets else "", maps={}, material=""))
        elif src == "import":
            self._import()

    def _replace(self, slot):
        name = self.current()
        keep = {k: v for k, v in self.slot().items() if k in ("tint", "kind", "distant")}

        def fn(doc):
            new = dict(slot, **keep)
            for k in ("cards", "card_overrides"):
                new.pop(k, None)
            doc["materials"][name] = new
        self.apply(f"Change material {name}", fn, None)

    def _pick_catalog(self, value):
        if not value or self.service is None or self.service.catalog is None:
            return
        s = self.slot()
        slot = materials.from_catalog(self.service.catalog, value.strip(), s.get("kind", "leaf"))
        if slot is None:
            QMessageBox.warning(self, "Materials", f"'{value}' is not in the asset library.")
            return
        if not slot["maps"].get("baseColorMap"):
            QMessageBox.warning(self, "Materials", f"'{value}' has no colour map to use.")
            return
        self._replace(slot)
        if slot.get("kind") == "leaf":
            self.measure()

    def _import(self):
        s = self.slot()
        if s is None or not self.project:
            return
        color, _f = QFileDialog.getOpenFileName(self, "Colour image (alpha = leaf cut-out)", "",
                                                "Images (*.png *.dds *.tga *.jpg *.jpeg *.tif *.tiff)")
        if not color:
            self.source.setCurrentIndex(self.source.findData(s.get("source", "stock")))
            return
        files = {"baseColorMap": color}
        if s.get("kind") == "leaf":
            op, _f = QFileDialog.getOpenFileName(self, "Opacity image (optional: Cancel to use the colour "
                                                 "image's alpha)", "", "Images (*.png *.dds *.tga *.jpg *.tif)")
            files["opacityMap"] = op or color
        nm, _f = QFileDialog.getOpenFileName(self, "Normal map (optional)", "",
                                             "Images (*.png *.dds *.tga *.jpg *.tif)")
        if nm:
            files["normalMap"] = nm
        name = self.current()
        slot = materials.import_images(self.project, self.doc.get("name", "tree"), name, files, s.get("kind"))
        self._replace(slot)
        if slot.get("kind") == "leaf":
            self.measure()

    def _pick_tint(self):
        s = self.slot()
        if s is None:
            return
        c = QColorDialog.getColor(QColor(s.get("tint", "#ffffff")), self, "Tint")
        if c.isValid():
            self._set({"tint": c.name()})

    # -- slots --
    def _add_slot(self):
        if self.doc is None:
            return
        name, ok = QInputDialog.getText(self, "Add Material Slot", "Slot name (e.g. moss, fronds):")
        if not ok or not name.strip():
            return
        from src.assets.project_assets import safe_name
        name = safe_name(name).lower()
        if name in self.doc.get("materials", {}):
            return
        kind, ok = QInputDialog.getItem(self, "Add Material Slot", "Kind:", ["leaf", "bark"], 0, False)
        if not ok:
            return
        sets = [p for _l, p, k in materials.stock_sets() if k == kind]
        slot = {"source": "stock", "set": sets[0], "kind": kind, "tint": "#ffffff", "color": [1.0, 1.0, 1.0]}
        if kind == "leaf":
            slot["alphaRef"] = 90
        self.apply(f"Add material {name}", lambda doc: doc.setdefault("materials", {}).__setitem__(name, slot),
                   None)
        for i in range(self.slots.count()):
            if self.slots.item(i).data(Qt.ItemDataRole.UserRole) == name:
                self.slots.setCurrentRow(i)

    def _remove_slot(self):
        name = self.current()
        if not name or name == "bark":
            return
        self.apply(f"Remove material {name}", lambda doc: doc["materials"].pop(name, None), None)

    # -- cards --
    def _opacity_image(self, slot):
        maps = materials.maps(slot)
        img = self.load_image(maps.get("opacityMap")) if maps.get("opacityMap") else None
        if img is None:
            base = self.load_image(maps.get("baseColorMap"))
            if base is not None and base.mode in ("RGBA", "LA"):
                img = base.getchannel("A")
        return img

    def measure(self):
        s = self.slot()
        if s is None:
            return
        img = self._opacity_image(s)
        if img is None:
            QMessageBox.information(self, "Materials", "The atlas's opacity could not be read (load the "
                                    "asset library, or import an image with alpha).")
            return
        cards = materials.measure_cards(img, materials.card_overrides(s))
        if not cards:
            QMessageBox.information(self, "Materials", "No sprays found in the opacity.")
            return
        name = self.current()
        self.apply(f"Measure cards of {name}", lambda doc: doc["materials"][name].__setitem__("cards", cards),
                   None)

    def _show_cards(self):
        s = self.slot()
        cards = materials.cards_for(self.doc, self.current())
        own = bool(s.get("cards"))
        self.cards_label.setText(f"{len(cards)} card{'s' if len(cards) != 1 else ''}"
                                 + (" (measured)" if own else " (stock)" if s.get("source") == "stock"
                                    else " (whole texture: measure the atlas)"))
        self._draw_atlas(s, cards)
        self.card_table.blockSignals(True)
        self.card_table.setRowCount(0)
        overrides = materials.card_overrides(s)
        n = max([c.get("blob", i) for i, c in enumerate(cards)] + list(overrides), default=-1) + 1
        if own or s.get("source") != "stock":
            for i in range(n):
                self.card_table.insertRow(i)
                self.card_table.setCellWidget(i, 0, QLabel(f"  {i}"))
                combo = QComboBox()
                for key, label in OVERRIDES:
                    combo.addItem(label, key)
                combo.setCurrentIndex(max(0, combo.findData(overrides.get(i, ""))))
                combo.activated.connect(lambda _j, k=i, c=combo: self._override(k, c.currentData()))
                self.card_table.setCellWidget(i, 1, combo)
        self.card_table.setVisible(self.card_table.rowCount() > 0)
        self.card_table.blockSignals(False)

    def _override(self, index, value):
        name = self.current()
        s = copy.deepcopy(self.slot())
        ov = {str(k): v for k, v in (s.get("card_overrides") or {}).items()}
        if value:
            ov[str(index)] = value
        else:
            ov.pop(str(index), None)
        img = self._opacity_image(s)
        cards = materials.measure_cards(img, {int(k): v for k, v in ov.items()}) if img is not None else s.get("cards")

        def fn(doc):
            slot = doc["materials"][name]
            slot["card_overrides"] = ov
            if cards:
                slot["cards"] = cards
        self.apply(f"Card {index} of {name}", fn, None)

    def _draw_atlas(self, slot, cards):
        img = self.load_image(materials.maps(slot).get("baseColorMap"))
        if img is None:
            self.atlas.setText("(atlas preview needs the asset library)")
            self.atlas.setPixmap(QPixmap())
            return
        img = img.convert("RGBA")
        img.thumbnail((360, 360))
        qimg = QImage(img.tobytes(), img.width, img.height, 4 * img.width, QImage.Format.Format_RGBA8888)
        pm = QPixmap(img.width, img.height)
        pm.fill(QColor("#3a3a3a"))
        p = QPainter(pm)
        p.drawImage(0, 0, qimg)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, c in enumerate(cards):
            q = [QPointF(u * img.width, v * img.height) for u, v in c["quad"]]
            p.setPen(QPen(QColor("#ff40ff"), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)       # outline only (the stem dot below sets a brush)
            p.drawPolygon(QPolygonF(q))
            b = q[0] + (q[1] - q[0]) * c["stem"]
            p.setBrush(QColor("#40ff60"))
            p.drawEllipse(b, 3.5, 3.5)
            p.setPen(QPen(QColor("#ffffff")))
            p.drawText(q[3] + QPointF(3, 12), str(c.get("blob", i)))
        p.end()
        self.atlas.setPixmap(pm)
