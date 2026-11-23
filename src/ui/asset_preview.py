"""Interactive preview of a catalog asset: textured 3D model (shapes, forest items) or texture swatch."""
import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QCheckBox,
                             QStackedWidget, QSizePolicy)
from vispy import scene
from vispy.visuals.filters import TextureFilter, Filter

from src.ui.asset_service import model_for_shape, part_texture_path

_ALPHA_TEST = """
void alpha_test() {
    if (gl_FragColor.a < 0.45) discard;
    gl_FragColor.a = 1.0;
}
"""


MAX_ATTRIBS = 16


class SafeSceneCanvas(scene.SceneCanvas):
    """SceneCanvas that disables every vertex attribute array before drawing the scene.

    vispy enables each program's attributes but never disables them, and attribute slots are shared
    between programs: after a textured mesh is replaced, its texcoord slot stayed enabled pointing at
    the freed buffer, and the next program not using that slot made the driver read through it
    (access violation in glDrawArrays, also from the picking render on mouse presses)."""

    def _draw_scene(self, bgcolor=None):
        try:
            from vispy.gloo import gl
            for i in range(MAX_ATTRIBS):
                gl.glDisableVertexAttribArray(i)
        except Exception:
            pass
        super()._draw_scene(bgcolor=bgcolor)


class AlphaTestFilter(Filter):
    """Cut-out transparency for foliage textures (runs after the texture filter)."""

    def __init__(self):
        super().__init__(fcode=_ALPHA_TEST, fpos=9)


def _image_to_pixmap(img, size=None):
    img = img.convert("RGBA")
    if size:
        img = img.resize(size)
    data = img.tobytes("raw", "RGBA")
    q = QImage(data, img.width, img.height, 4 * img.width, QImage.Format.Format_RGBA8888).copy()
    return QPixmap.fromImage(q)


class AssetPreview(QWidget):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.asset = None
        self._visuals = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.stack = QStackedWidget()
        self.canvas = SafeSceneCanvas(keys=None, bgcolor="#2b2b2b", show=False)
        self.view = self.canvas.central_widget.add_view()
        self.view.camera = scene.TurntableCamera(fov=35, elevation=20, azimuth=35)
        self.canvas.native.setMinimumSize(160, 160)
        self.stack.addWidget(self.canvas.native)
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumSize(160, 160)
        self.image_label.setStyleSheet("background-color: #2b2b2b;")
        self.stack.addWidget(self.image_label)
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.stack, 1)

        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 4, 0)
        self.lod = QComboBox()
        self.lod.addItems(["Highest LOD", "Lowest LOD"])
        self.lod.currentIndexChanged.connect(lambda _i: self.show_asset(self.asset))
        self.textured = QCheckBox("Textures")
        self.textured.setChecked(True)
        self.textured.toggled.connect(lambda _v: self.show_asset(self.asset))
        row.addWidget(self.lod)
        row.addWidget(self.textured)
        row.addStretch()
        layout.addLayout(row)

        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setObjectName("hint")
        self.info.setContentsMargins(4, 2, 4, 2)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.info)

    # ------------------------------------------------------------------------------------------
    def clear(self):
        for v in self._visuals:
            v.parent = None
        self._visuals = []
        self.image_label.clear()
        self.info.setText("")

    def show_asset(self, asset):
        self.clear()
        self.asset = asset
        if asset is None:
            return
        cat = self.service.catalog
        if asset.kind in ("material", "terrain_material", "groundcover", "decal"):
            self._show_texture(asset)
            return
        if asset.kind == "texture_set":
            self.stack.setCurrentIndex(1)
            self.info.setText(f"Texture set '{asset.name}'\n{asset.source_label}\n/{asset.vpath}")
            return
        from src.ui.asset_service import display_shape
        shape = display_shape(cat, asset)
        if shape is None:
            self.stack.setCurrentIndex(1)
            self.image_label.setText("Shape not found")
            self.info.setText(f"{asset.name}: its shape '{asset.meta.get('shape', '')}' is not in the catalog.")
            return
        self.stack.setCurrentIndex(0)
        lod = "highest" if self.lod.currentIndex() == 0 else "lowest"
        model = model_for_shape(cat, shape, lod)
        if model is None or not model.parts:
            self.stack.setCurrentIndex(1)
            self.image_label.setText("No preview\n(compiled .cdae only)" if not shape.meta.get("dae") else
                                     "No geometry")
            self.info.setText(self._describe(asset, shape, None))
            return
        self._build_model(cat, shape, model)
        self.info.setText(self._describe(asset, shape, model))

    def _build_model(self, cat, shape, model):
        from src.assets.textures import texture_array
        mn, mx = model.bounds()
        for part in model.parts:
            faces = np.arange(len(part.positions), dtype=np.uint32).reshape(-1, 3)
            tex_path = part_texture_path(cat, shape, part) if self.textured.isChecked() else None
            tex = texture_array(cat.vfs, tex_path, 512) if tex_path else None
            mesh = scene.visuals.Mesh(vertices=part.positions, faces=faces, color=part.color[:3] + (1.0,),
                                      shading="flat", parent=self.view.scene)
            if tex is not None and part.uvs is not None:
                uv = part.uvs.copy()
                uv[:, 1] = 1.0 - uv[:, 1]           # Collada v=0 is the image bottom
                mesh.color = (1, 1, 1, 1)
                mesh.attach(TextureFilter(tex, uv))
                if tex.shape[2] == 4 and (tex[..., 3] < 128).mean() > 0.02:
                    mesh.attach(AlphaTestFilter())
            mesh.set_gl_state("opaque", depth_test=True, cull_face=False)
            self._visuals.append(mesh)
        # Ground grid for scale (1 m cells under small models, 10 m under big ones)
        ext = float(np.max(mx - mn))
        step = 1.0 if ext < 20 else 10.0
        half = max(ext, step * 2)
        n = int(np.ceil(half / step))
        lines = []
        for i in range(-n, n + 1):
            lines += [[i * step, -n * step, mn[2]], [i * step, n * step, mn[2]],
                      [-n * step, i * step, mn[2]], [n * step, i * step, mn[2]]]
        grid = scene.visuals.Line(np.array(lines, np.float32), connect="segments", color=(1, 1, 1, 0.12),
                                  parent=self.view.scene)
        self._visuals.append(grid)
        cam = self.view.camera
        cam.center = tuple(float(v) for v in (mn + mx) / 2)
        cam.distance = None
        cam.scale_factor = max(ext, 0.5) * 1.3
        cam.elevation, cam.azimuth = 20.0, 35.0
        self.canvas.update()

    def _show_texture(self, asset):
        from src.assets.textures import load_texture
        self.stack.setCurrentIndex(1)
        tex_path = self.service.catalog.preview_texture(asset)
        if asset.kind == "terrain_material":
            from src.assets.textures import terrain_preview
            img = terrain_preview(self.service.catalog.vfs, asset, 512)
        else:
            img = load_texture(self.service.catalog.vfs, tex_path, 512)
        if img is None:
            self.image_label.setText("No texture")
        else:
            if asset.kind == "terrain_material":       # show tiling: 2x2
                from PIL import Image
                tile = img.resize((128, 128))
                big = Image.new("RGBA", (256, 256))
                for x in (0, 128):
                    for y in (0, 128):
                        big.paste(tile, (x, y))
                img = big
            else:
                img = img.copy()
                img.thumbnail((256, 256))
            self.image_label.setPixmap(_image_to_pixmap(img))
        lines = [f"{asset.name}", asset.source_label, "/" + asset.vpath]
        if asset.kind == "groundcover":
            m = asset.meta
            lines.append(f"GroundCover: {m.get('types', 0)} plant types, up to {m.get('size', 1.0):.1f} m, "
                         f"material {m.get('material', '')}")
            if m.get("layers"):
                lines.append("grows on (in its level): " + ", ".join(m["layers"]))
            lines.append("Assign it to a Ground Cover layer's Grass field; it is placed on that layer.")
        if asset.kind == "decal":
            m = asset.meta
            lines.append(f"DecalData: material {m.get('material', '')}, {m.get('rects', 1)} texture rectangle(s)")
            lines.append("Assign it to a Road Network's Road Detail decal fields.")
        if tex_path:
            lines.append("texture: /" + tex_path.lstrip("/"))
        if asset.kind == "terrain_material" and asset.meta.get("groundmodel"):
            lines.append("ground model: " + asset.meta["groundmodel"])
        self.info.setText("\n".join(lines))

    def _describe(self, asset, shape, model):
        lines = [asset.name, asset.source_label]
        if asset.kind == "forest_item":
            lines.append("forest item -> /" + shape.vpath)
        else:
            lines.append("/" + shape.vpath)
        if model is not None:
            mn, mx = model.bounds()
            d = mx - mn
            lines.append(f"{d[0]:.2f} x {d[1]:.2f} x {d[2]:.2f} m, {model.triangles:,} triangles"
                         + (f", LOD {model.lod}" if model.lod is not None else ""))
            lines.append("materials: " + ", ".join(model.materials))
        return "\n".join(lines)
