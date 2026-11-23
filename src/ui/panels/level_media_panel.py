"""
Level Media panel: the pictures and spawn points File > Create BeamNG Level writes
(TerrainEntity.level_media, src/core/level_media.py).

Pictures are captured in the Real view (camera + snapshot; re-rendered from the camera at Create Level
unless "Re-render" is off) or imported from image files (fitted to 800x600). The first picture is the
level's default picture, the first spawn point the default spawn. Every edit is one
EditLevelMediaCommand on the editor's undo stack.
"""
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QPixmap, QIcon
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                             QToolButton, QGroupBox, QFormLayout, QLineEdit, QCheckBox, QFileDialog,
                             QMessageBox, QMenu, QAbstractItemView)

from src.core.commands import EditLevelMediaCommand
from src.core.level_media import Shot, Spawn, camera_to_dict, camera_from_dict, load_image_file
from src.ui import icons
from src.ui.widgets.value_field import DoubleSpinBox

THUMB = QSize(96, 72)
IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp *.dds)"


def _thumb(data, glyph):
    if data:
        pm = QPixmap()
        if pm.loadFromData(data):
            return QIcon(pm.scaled(THUMB, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation))
    return icons.icon(glyph)


def _describe(shot):
    if shot is None:
        return "automatic view at the spawn"
    if shot.camera is None:
        return "imported image"
    return "re-rendered at Create Level" if shot.rerender else "snapshot kept"


class LevelMediaPanel(QWidget):
    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.root = None
        self._group = None            # merge token while a value field is dragged
        self._updating = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("hint")
        lay.addWidget(self.hint)

        # -- pictures --
        pics = QGroupBox("Level pictures")
        pl = QVBoxLayout(pics)
        self.previews = self._list()
        self.previews.currentRowChanged.connect(lambda _r: self._update_controls())
        pl.addWidget(self.previews, 1)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.cap_btn = self._tool(row, "camera", "Capture the Real view as a level picture (inside the frame guide)",
                                  self.capture_preview)
        self.imp_btn = self._tool(row, "import", "Import an image as a level picture", self.import_preview)
        self.retake_btn = self._tool(row, "refresh", "Retake the selected picture from the current Real view",
                                     self.retake_preview)
        self.goto_btn = self._tool(row, "eye", "Show the selected picture's view in the Real view",
                                   self.goto_preview)
        row.addStretch(1)
        self.up_btn = self._tool(row, "up", "Move up (the first picture is the default one)",
                                 lambda: self._move_preview(-1))
        self.down_btn = self._tool(row, "down", "Move down", lambda: self._move_preview(1))
        self.del_btn = self._tool(row, "delete", "Delete the selected picture", self.delete_preview)
        pl.addLayout(row)
        self.prev_rerender = QCheckBox("Re-render from its camera at Create Level")
        self.prev_rerender.setToolTip("On: the picture is rendered again when the level is created, so it shows "
                                      "the latest terrain and content. Off: the snapshot is used as taken.")
        self.prev_rerender.toggled.connect(self._set_preview_rerender)
        pl.addWidget(self.prev_rerender)
        lay.addWidget(pics, 1)

        # -- spawns --
        sp = QGroupBox("Spawn points")
        sl = QVBoxLayout(sp)
        self.spawns = self._list()
        self.spawns.currentRowChanged.connect(lambda _r: self._update_controls())
        self.spawns.itemDoubleClicked.connect(lambda _i: (self.name_edit.setFocus(), self.name_edit.selectAll()))
        sl.addWidget(self.spawns, 1)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.add_spawn_btn = self._tool(row, "spawn", "Add a spawn point where the Real view's camera is (fly / "
                                        "eye height: at the camera, facing its heading; orbit: at the orbit "
                                        "centre). With eye height on, the view is its picture.", self.add_spawn)
        self.pic_btn = self._tool(row, "image", "Picture of the selected spawn point", None)
        menu = QMenu(self.pic_btn)
        menu.addAction(icons.icon("camera"), "Capture from the Real view", self.capture_spawn_picture)
        menu.addAction(icons.icon("import"), "Import image...", self.import_spawn_picture)
        menu.addAction(icons.icon("eye_height"), "Automatic (eye height at the spawn)", self.auto_spawn_picture)
        self.pic_btn.setMenu(menu)
        self.pic_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.sgoto_btn = self._tool(row, "eye", "Show the spawn point in the Real view (eye height, facing its "
                                    "heading)", self.goto_spawn)
        row.addStretch(1)
        self.sup_btn = self._tool(row, "up", "Move up (the first spawn point is the default one)",
                                  lambda: self._move_spawn(-1))
        self.sdown_btn = self._tool(row, "down", "Move down", lambda: self._move_spawn(1))
        self.sdel_btn = self._tool(row, "delete", "Delete the selected spawn point", self.delete_spawn)
        sl.addLayout(row)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setToolTip("Shown in the level selector's spawn point list")
        self.name_edit.editingFinished.connect(self._rename_spawn)
        form.addRow("Name", self.name_edit)
        self.x_field = self._field(form, "X (east)", " m")
        self.y_field = self._field(form, "Y (north)", " m")
        self.h_field = self._field(form, "Heading", " deg", 0.0, 360.0)
        self.spawn_rerender = QCheckBox("Re-render its picture at Create Level")
        self.spawn_rerender.toggled.connect(self._set_spawn_rerender)
        form.addRow(self.spawn_rerender)
        sl.addLayout(form)
        lay.addWidget(sp, 1)

        self.set_root(editor.root_terrain)

    # -- widgets -----------------------------------------------------------------------------------
    def _list(self):
        w = QListWidget()
        w.setIconSize(THUMB)
        w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        w.setMinimumHeight(THUMB.height() + 12)
        return w

    def _tool(self, row, glyph, tip, fn):
        b = QToolButton()
        b.setIcon(icons.icon(glyph))
        b.setToolTip(tip)
        b.setAutoRaise(True)
        if fn is not None:
            b.clicked.connect(lambda _c=False: fn())
        row.addWidget(b)
        return b

    def _field(self, form, label, suffix, lo=-1e6, hi=1e6):
        f = DoubleSpinBox()
        f.setRange(lo, hi)
        f.setDecimals(1)
        f.setSingleStep(1.0)
        f.setSuffix(suffix)
        f.dragStarted.connect(lambda: setattr(self, "_group", object()))
        f.dragFinished.connect(lambda: setattr(self, "_group", None))
        f.valueChanged.connect(lambda _v: self._spawn_values_changed())
        form.addRow(label, f)
        return f

    # -- model -------------------------------------------------------------------------------------
    @property
    def media(self):
        return self.root.level_media

    def set_root(self, root):
        if self.root is not None:
            try:
                self.root.media_changed.disconnect(self.refresh)
            except (TypeError, RuntimeError):
                pass
        self.root = root
        root.media_changed.connect(self.refresh)
        self.refresh()

    def _edit(self, label, fn, group=None):
        """Apply fn(media) as one undo step. Returns fn's result."""
        before = self.media.snapshot()
        out = fn(self.media)
        after = self.media.snapshot()
        if after != before:
            self.editor.undo_stack.push(EditLevelMediaCommand(self.root, before, after, label, group))
        return out

    def refresh(self):
        self._updating = True
        try:
            m = self.media
            pr, sr = self.previews.currentRow(), self.spawns.currentRow()
            self.previews.clear()
            for i, shot in enumerate(m.previews):
                it = QListWidgetItem(_thumb(m.images.get(shot.id), "camera"),
                                     ("Default picture" if i == 0 else f"Picture {i + 1}") + f"\n{_describe(shot)}")
                it.setData(Qt.ItemDataRole.UserRole, shot.id)
                self.previews.addItem(it)
            self.spawns.clear()
            for i, s in enumerate(m.spawns):
                data = m.images.get(s.shot.id) if s.shot is not None else None
                text = s.name + ("  (default)" if i == 0 else "") + f"\n{_describe(s.shot)}"
                it = QListWidgetItem(_thumb(data, "eye_height" if s.shot is None else "camera"), text)
                it.setData(Qt.ItemDataRole.UserRole, s.id)
                self.spawns.addItem(it)
            if m.previews:
                self.previews.setCurrentRow(min(max(pr, 0), len(m.previews) - 1))
            if m.spawns:
                self.spawns.setCurrentRow(min(max(sr, 0), len(m.spawns) - 1))
            if m.is_empty():
                self.hint.setText("Pictures and spawn points for File > Create BeamNG Level. Empty: the level "
                                  "gets automatic pictures and one spawn on the main road. Capture pictures in "
                                  "the Real view (Capture > Frame Guide shows what they contain) or import images.")
            else:
                self.hint.setText("The first picture is the level's default picture, the first spawn point the "
                                  "default spawn." + ("" if m.previews else " No pictures: automatic ones are "
                                                      "rendered.") + ("" if m.spawns else " No spawn points: one "
                                                                     "is placed on the main road."))
        finally:
            self._updating = False
        self._update_controls()

    def _current_preview(self):
        r = self.previews.currentRow()
        return self.media.previews[r] if 0 <= r < len(self.media.previews) else None

    def _current_spawn(self):
        r = self.spawns.currentRow()
        return self.media.spawns[r] if 0 <= r < len(self.media.spawns) else None

    def _update_controls(self):
        self._updating = True
        try:
            p = self._current_preview()
            n = len(self.media.previews)
            r = self.previews.currentRow()
            for b in (self.del_btn,):
                b.setEnabled(p is not None)
            self.retake_btn.setEnabled(p is not None)
            self.goto_btn.setEnabled(p is not None and p.camera is not None)
            self.up_btn.setEnabled(p is not None and r > 0)
            self.down_btn.setEnabled(p is not None and r < n - 1)
            self.prev_rerender.setEnabled(p is not None and p.camera is not None)
            self.prev_rerender.setChecked(bool(p is not None and p.camera is not None and p.rerender))
            s = self._current_spawn()
            n = len(self.media.spawns)
            r = self.spawns.currentRow()
            for w in (self.pic_btn, self.sgoto_btn, self.sdel_btn, self.name_edit, self.x_field, self.y_field,
                      self.h_field):
                w.setEnabled(s is not None)
            self.sup_btn.setEnabled(s is not None and r > 0)
            self.sdown_btn.setEnabled(s is not None and r < n - 1)
            has_cam = s is not None and s.shot is not None and s.shot.camera is not None
            self.spawn_rerender.setEnabled(has_cam)
            self.spawn_rerender.setChecked(bool(has_cam and s.shot.rerender))
            if s is not None:
                if not self.name_edit.hasFocus():
                    self.name_edit.setText(s.name)
                self.x_field.setValue(s.x)
                self.y_field.setValue(s.y)
                self.h_field.setValue(s.heading % 360.0)
            else:
                self.name_edit.clear()
        finally:
            self._updating = False

    # -- the Real view -----------------------------------------------------------------------------
    def _real_view(self):
        """The Real viewport with a scene, switching to it if needed; None (with a message) otherwise."""
        ed = self.editor
        if ed.view_mode != "real":
            if not ed.mode_real_btn.isEnabled():
                QMessageBox.information(self, "Level Media", "The Real preview isn't available on this system: "
                                        "import images instead.")
                return None
            ed.set_view_mode("real")
        rv = ed.real_viewport
        if rv is None or rv.scene is None or rv.renderer is None:
            QMessageBox.information(self, "Level Media", "The Real preview is still being built. Frame the view "
                                    "you want, then capture again.")
            return None
        return rv

    def _capture(self, shot=None):
        """A Shot (new, or `shot` updated) with the Real view's camera and a snapshot; None if unavailable."""
        rv = self._real_view()
        if rv is None:
            return None
        cam = rv.picture_camera()
        self.editor.status_label.setText("Capturing the picture...")
        img = rv.snapshot(cam)
        self.editor.status_label.setText("")
        if img is None:
            return None
        shot = shot if shot is not None else Shot()
        shot.camera = camera_to_dict(cam)
        return shot, img

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import Picture", "", IMAGE_FILTER)
        if not path:
            return None
        try:
            return load_image_file(path)
        except Exception as e:
            QMessageBox.warning(self, "Import Picture", f"Couldn't read {path}: {e}")
            return None

    # -- pictures ----------------------------------------------------------------------------------
    def capture_preview(self):
        got = self._capture()
        if got is None:
            return
        shot, img = got

        def fn(m):
            m.previews.append(shot)
            m.set_image(shot, img)
        self._edit("Capture Level Picture", fn)
        self.previews.setCurrentRow(len(self.media.previews) - 1)

    def import_preview(self, img=None):
        img = img if img is not None else self._import()
        if img is None:
            return
        shot = Shot(camera=None, rerender=False)

        def fn(m):
            m.previews.append(shot)
            m.set_image(shot, img)
        self._edit("Import Level Picture", fn)
        self.previews.setCurrentRow(len(self.media.previews) - 1)

    def retake_preview(self):
        p = self._current_preview()
        if p is None:
            return
        got = self._capture(Shot(id=p.id, camera=p.camera, rerender=p.rerender if p.camera else True))
        if got is None:
            return
        shot, img = got
        i = self.previews.currentRow()

        def fn(m):
            m.previews[i] = shot
            m.set_image(shot, img)
        self._edit("Retake Level Picture", fn)

    def goto_preview(self):
        p = self._current_preview()
        if p is None or p.camera is None:
            return
        rv = self._real_view() if self.editor.view_mode != "real" else self.editor.real_viewport
        if rv is not None:
            rv.set_camera(camera_from_dict(p.camera))

    def _move_preview(self, d):
        i = self.previews.currentRow()
        j = i + d
        if not (0 <= i < len(self.media.previews) and 0 <= j < len(self.media.previews)):
            return

        def fn(m):
            m.previews[i], m.previews[j] = m.previews[j], m.previews[i]
        self._edit("Reorder Level Pictures", fn)
        self.previews.setCurrentRow(j)

    def delete_preview(self):
        i = self.previews.currentRow()
        if not 0 <= i < len(self.media.previews):
            return

        def fn(m):
            m.previews.pop(i)
            m.prune()
        self._edit("Delete Level Picture", fn)

    def _set_preview_rerender(self, on):
        p = self._current_preview()
        if self._updating or p is None or p.camera is None:
            return
        i = self.previews.currentRow()
        self._edit("Re-render Level Picture", lambda m: setattr(m.previews[i], "rerender", bool(on)))

    # -- spawns ------------------------------------------------------------------------------------
    def add_spawn(self):
        rv = self._real_view()
        if rv is None:
            return
        cam = rv.camera
        x, y = (cam.eye()[:2] if cam.mode == "fly" else cam.center[:2])
        size = rv.scene.terrain.size
        sp = Spawn(name=f"Spawn {len(self.media.spawns) + 1}" if self.media.spawns else "Default",
                   x=float(min(max(x, 0.0), size)), y=float(min(max(y, 0.0), size)), heading=float(cam.yaw) % 360.0)
        img = None
        if cam.mode == "fly" and cam.eye_height:
            got = self._capture()
            if got is not None:
                sp.shot, img = got

        def fn(m):
            m.spawns.append(sp)
            if img is not None:
                m.set_image(sp.shot, img)
        self._edit("Add Spawn Point", fn)
        self.spawns.setCurrentRow(len(self.media.spawns) - 1)

    def add_spawn_at(self, x, y, heading, name=None):
        """Add a spawn point at BeamNG (x, y) facing `heading` (automatic picture)."""
        sp = Spawn(name=name or (f"Spawn {len(self.media.spawns) + 1}" if self.media.spawns else "Default"),
                   x=float(x), y=float(y), heading=float(heading) % 360.0)
        self._edit("Add Spawn Point", lambda m: m.spawns.append(sp))
        self.spawns.setCurrentRow(len(self.media.spawns) - 1)
        return sp

    def _set_spawn_shot(self, label, shot, img):
        i = self.spawns.currentRow()
        if not 0 <= i < len(self.media.spawns):
            return

        def fn(m):
            m.spawns[i].shot = shot
            if shot is not None and img is not None:
                m.set_image(shot, img)
            m.prune()
        self._edit(label, fn)

    def capture_spawn_picture(self):
        s = self._current_spawn()
        if s is None:
            return
        got = self._capture()
        if got is not None:
            self._set_spawn_shot("Capture Spawn Picture", *got)

    def import_spawn_picture(self, img=None):
        s = self._current_spawn()
        if s is None:
            return
        img = img if img is not None else self._import()
        if img is not None:
            self._set_spawn_shot("Import Spawn Picture", Shot(camera=None, rerender=False), img)

    def auto_spawn_picture(self):
        if self._current_spawn() is not None:
            self._set_spawn_shot("Automatic Spawn Picture", None, None)

    def goto_spawn(self):
        s = self._current_spawn()
        if s is None:
            return
        rv = self._real_view() if self.editor.view_mode != "real" else self.editor.real_viewport
        if rv is None:
            return
        if s.shot is not None and s.shot.camera is not None:
            rv.set_camera(camera_from_dict(s.shot.camera))
            return
        from src.preview.snapshot import spawn_eye
        import math
        a = math.radians(s.heading)
        rv.set_camera(spawn_eye(rv.scene, (s.x, s.y, 0.0), (math.sin(a), math.cos(a))))

    def _move_spawn(self, d):
        i = self.spawns.currentRow()
        j = i + d
        if not (0 <= i < len(self.media.spawns) and 0 <= j < len(self.media.spawns)):
            return

        def fn(m):
            m.spawns[i], m.spawns[j] = m.spawns[j], m.spawns[i]
        self._edit("Reorder Spawn Points", fn)
        self.spawns.setCurrentRow(j)

    def delete_spawn(self):
        i = self.spawns.currentRow()
        if not 0 <= i < len(self.media.spawns):
            return

        def fn(m):
            m.spawns.pop(i)
            m.prune()
        self._edit("Delete Spawn Point", fn)

    def _rename_spawn(self):
        s = self._current_spawn()
        name = self.name_edit.text().strip()
        if self._updating or s is None or not name or name == s.name:
            return
        i = self.spawns.currentRow()
        self._edit("Rename Spawn Point", lambda m: setattr(m.spawns[i], "name", name))

    def _spawn_values_changed(self):
        s = self._current_spawn()
        if self._updating or s is None:
            return
        i = self.spawns.currentRow()
        x, y, h = self.x_field.value(), self.y_field.value(), self.h_field.value() % 360.0

        def fn(m):
            sp = m.spawns[i]
            sp.x, sp.y, sp.heading = float(x), float(y), float(h)
        self._edit("Move Spawn Point", fn, group=self._group)

    def _set_spawn_rerender(self, on):
        s = self._current_spawn()
        if self._updating or s is None or s.shot is None or s.shot.camera is None:
            return
        i = self.spawns.currentRow()
        self._edit("Re-render Spawn Picture", lambda m: setattr(m.spawns[i].shot, "rerender", bool(on)))

    # -- summary -----------------------------------------------------------------------------------
    @staticmethod
    def summary(media):
        """One line for the Create Level dialog."""
        p, s = len(media.previews), len(media.spawns)
        if not p and not s:
            return "Automatic: rendered pictures, one spawn point on the main road"
        parts = [f"{p} picture{'s' if p != 1 else ''}" if p else "automatic pictures",
                 f"{s} spawn point{'s' if s != 1 else ''}" if s else "automatic spawn point"]
        return ", ".join(parts)
