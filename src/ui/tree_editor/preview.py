"""
Tree Editor preview: a VisPy turntable of a generated TreeModel, lit (sun + sky ambient, the model's own
normals, so welded collars, flutes and bent leaf cards read) or unlit, textured (leaf opacity from the slot's
opacity map, colour tint applied), with overlays: the selected generator's spines and leaf points, the
selected node and its subtree, forces (arrows, magnets) and the shape-control envelope; wind colours and
wireframe modes; a see-through scale reference beside the tree (the game's 1.9 m human scale figure and a
covered car, or simple stand-ins without the asset library).

Node picking (`pick_mode`): a click selects the node whose spine passes nearest the cursor on screen
(`node_clicked`); Shift + drag with a node selected swings it (`node_dragged`, the camera stays still).
"""
import os

import numpy as np
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QVBoxLayout, QWidget
from vispy import scene
from vispy.geometry import MeshData
from vispy.gloo import Texture2D
from vispy.util import keys
from vispy.visuals.filters import TextureFilter, WireframeFilter

from src.trees import graph, materials
from src.ui.asset_preview import AlphaTestFilter, SafeSceneCanvas

HIGHLIGHT = (1.0, 0.78, 0.2, 1.0)
SUBTREE = (1.0, 0.9, 0.55, 0.6)
LIGHT_DIR = (-0.45, 0.35, -0.8)         # the sun (vispy's light direction points from the light)
PICK_PX = 9                             # click tolerance around a spine (pixels)
REFERENCE_COLOR = (0.92, 0.95, 1.0, 0.38)
# Game shapes used as scale references (italy's human scale figure is 1.90 m; the covered car 4.65 m)
REFERENCE_SHAPES = {"human": "levels/italy/art/shapes/buildings/human_scale_190.dae",
                    "car": "art/shapes/garage_and_dealership/deal_covered_car_sunburst_1.dae"}


def _box(lo, hi):
    """Triangles of an axis-aligned box (stand-in references)."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], np.float32)
    f = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                  [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])
    return v[f.reshape(-1)]


def stand_in(kind):
    """(n*3, 3) triangles of a simple human (1.8 m) or car (4.5 x 1.8 x 1.45 m) when no game shape loads."""
    if kind == "human":
        return np.concatenate([_box((-0.16, -0.1, 0.0), (0.16, 0.1, 0.85)),        # legs
                               _box((-0.22, -0.12, 0.85), (0.22, 0.12, 1.5)),      # body
                               _box((-0.1, -0.1, 1.55), (0.1, 0.12, 1.8))])        # head
    return np.concatenate([_box((-0.9, -2.25, 0.25), (0.9, 2.25, 0.85)),
                           _box((-0.8, -1.1, 0.85), (0.8, 1.2, 1.45))])


class TreePreview(QWidget):
    node_clicked = pyqtSignal(str)              # key of the picked node ("" = empty space)
    node_dragged = pyqtSignal(float, float, bool)   # dx, dy (pixels since the last event), finished

    def __init__(self, service, project=None, parent=None):
        super().__init__(parent)
        self.service = service
        self.project = project
        self._visuals = []
        self._retired = []
        self._tex = {}
        self._cam_set = False
        self._refs = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        # 4x MSAA: thin twigs and card edges crawl without it
        self.canvas = SafeSceneCanvas(keys=None, bgcolor="#8ea3b8", show=False, config={"samples": 4})
        self.view = self.canvas.central_widget.add_view()
        self.view.camera = scene.TurntableCamera(fov=35, elevation=12, azimuth=35)
        self.canvas.native.setMinimumSize(320, 360)
        lay.addWidget(self.canvas.native, 1)
        self.pick_mode = False
        self.can_drag = False
        self._nodes = []                # [(key, points)] of the shown model
        self._press = None
        self._drag = None
        self.canvas.events.mouse_press.connect(self._on_press)
        self.canvas.events.mouse_move.connect(self._on_move)
        self.canvas.events.mouse_release.connect(self._on_release)

    # -- textures --
    def _image(self, path):
        """PIL image of a material map path (game / mod files through the library, project files from disk)."""
        if not path:
            return None
        from PIL import Image
        p = str(path).lstrip("/")
        if p.lower().startswith("terrano_project/") and self.project:
            f = os.path.join(self.project, "assets", *p.split("/")[1:])
            try:
                return Image.open(f)
            except OSError:
                pass
        cat = self.service.catalog if self.service is not None else None
        if cat is None:
            return None
        from src.assets.textures import load_texture
        return load_texture(cat.vfs, p, 512)

    def _texture(self, slot):
        maps = materials.maps(slot)
        key = (maps.get("baseColorMap"), maps.get("opacityMap"))
        if key in self._tex:
            return self._tex[key]
        arr = None
        img = self._image(maps.get("baseColorMap"))
        if img is not None:
            img = img.convert("RGBA")
            img.thumbnail((512, 512))
            arr = np.array(img)
            if slot.get("kind") == "leaf" and maps.get("opacityMap"):
                op = self._image(maps.get("opacityMap"))
                if op is not None:
                    arr[..., 3] = np.asarray(op.convert("L").resize(img.size))
        self._tex[key] = arr
        return arr

    def clear_cache(self):
        self._tex = {}

    # -- scene --
    def reference_triangles(self, kind):
        """Triangles (n*3, 3) of a scale reference, standing on the ground at the origin."""
        if kind not in self._refs:
            tri = None
            cat = self.service.catalog if self.service is not None else None
            if cat is not None:
                try:
                    from src.assets.collada import parse_collada
                    m = parse_collada(cat.vfs.read(REFERENCE_SHAPES[kind]))
                    tri = np.concatenate([x.positions for x in m.parts]).astype(np.float32)
                    lo, hi = tri.min(0), tri.max(0)
                    tri -= np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]], np.float32)
                except Exception:
                    tri = None
            self._refs[kind] = tri if tri is not None and len(tri) else stand_in(kind)
        return self._refs[kind]

    def _reference(self, kind, crown_radius):
        kinds = ("human", "car") if kind == "both" else (kind,) if kind else ()
        x = max(crown_radius, 1.0) + 1.5
        for k in kinds:
            tri = self.reference_triangles(k)
            w = float(tri[:, 0].max() - tri[:, 0].min())
            pos = tri + np.array([x + w / 2, 0.0, 0.0], np.float32)
            x += w + 1.0
            mesh = scene.visuals.Mesh(vertices=pos, faces=np.arange(len(pos)).reshape(-1, 3), shading="smooth",
                                      color=REFERENCE_COLOR, parent=self.view.scene)
            mesh.set_gl_state("translucent", depth_test=True, cull_face=False)
            self._visuals.append(mesh)

    def show_model(self, model, doc, lod=0, mode="textured", selected=None, frame=False, reference=None):
        # Detached visuals are kept alive until the next rebuild: freeing their GL buffers while a draw
        # that still uses them is queued crashed the driver (access violation in glDrawArrays)
        for v in self._visuals:
            v.parent = None
        self._retired = self._visuals
        self._visuals = []
        if model is None or not model.lods:
            self.canvas.update()
            return
        slots = doc.get("materials") or {}
        size, meshes = model.lods[min(lod, len(model.lods) - 1)]
        lit = mode == "lit"
        self._nodes = [(key, pts) for key, _gid, pts, _r in getattr(model, "nodes", [])]
        for m in meshes:
            slot = slots.get(m.material, {})
            leaf = slot.get("kind") == "leaf"
            if lit:
                md = MeshData(vertices=m.positions, faces=m.faces)
                md._vertex_normals = np.asarray(m.normals, np.float32)
                mesh = scene.visuals.Mesh(meshdata=md, shading="smooth", parent=self.view.scene)
                sf = mesh.shading_filter
                sf.light_dir = LIGHT_DIR
                sf.ambient_light = (0.82, 0.88, 1.0, 0.42)
                sf.diffuse_light = (1.0, 0.97, 0.9, 0.78)
                sf.specular_light = (1, 1, 1, 0.0)
            else:
                mesh = scene.visuals.Mesh(vertices=m.positions, faces=m.faces, shading=None, parent=self.view.scene)
            tex = self._texture(slot) if mode in ("textured", "lit") and slot else None
            if mode == "wind":
                mesh.set_data(vertices=m.positions, faces=m.faces, vertex_colors=m.colors)
            elif tex is not None:
                factor = np.array(slot.get("color", (1, 1, 1))) * np.array(materials.tint(slot.get("tint")))
                tex = tex.copy()
                tex[..., :3] = np.clip(tex[..., :3] * factor, 0, 255).astype(np.uint8)
                uv = m.uvs.copy()
                uv[:, 1] = 1.0 - uv[:, 1]                       # Collada v up -> image rows
                mesh.color = (1, 1, 1, 1)
                tf = TextureFilter(tex, uv)
                # Repeat (bark UVs run over several tiles: clamped, they smeared into rings) and filter
                # linearly (nearest made leaf cards sparkle)
                tf.fshader["u_texture"] = Texture2D(tex, interpolation="linear", wrapping="repeat")
                mesh.attach(tf)
                if leaf:
                    mesh.attach(AlphaTestFilter())
            elif slot.get("kind") == "fruit" or (slot and not materials.maps(slot)):
                c = np.array(slot.get("color", (1, 1, 1))) * np.array(materials.tint(slot.get("tint")))
                mesh.color = tuple(np.clip(c, 0, 1)) + (1,)
            else:
                mesh.color = (0.35, 0.5, 0.25, 1) if leaf else (0.45, 0.38, 0.3, 1)
            if mode == "wireframe":
                mesh.color = (0.3, 0.42, 0.25, 1) if leaf else (0.42, 0.36, 0.3, 1)
                mesh.attach(WireframeFilter(color=(0.9, 0.95, 1.0, 0.6), width=0.6))
            mesh.set_gl_state("opaque", depth_test=True, cull_face=False)
            self._visuals.append(mesh)
        mn, mx = model.bounds()
        r = max(float(np.max(mx[:2] - mn[:2])), 2.0)
        lines = []
        for k in range(-2, 3):
            lines += [[k * r / 2, -r, 0], [k * r / 2, r, 0], [-r, k * r / 2, 0], [r, k * r / 2, 0]]
        self._line(np.array(lines, np.float32), (1, 1, 1, 0.25))
        self._overlays(model, doc, selected)
        if reference:
            self._reference(reference, model.crown_radius)
        if frame or not self._cam_set:
            cam = self.view.camera
            cam.center = (0.0, 0.0, float(mx[2]) * 0.5)
            cam.scale_factor = float(max(mx[2] - mn[2], r)) * 1.35
            self._cam_set = True
        self.canvas.update()

    # -- picking -------------------------------------------------------------------------------
    def to_screen(self, pts):
        """Canvas pixel positions (n, 2) and depths (n,) of scene points."""
        tr = self.view.scene.node_transform(self.canvas.scene)     # scene -> canvas pixels (y down)
        m = np.asarray(tr.map(np.asarray(pts, np.float64)), np.float64)
        w = np.where(np.abs(m[:, 3:4]) > 1e-12, m[:, 3:4], 1e-12)
        return m[:, :2] / w, m[:, 2] / w[:, 0]

    def pick(self, pos, tol=PICK_PX):
        """Key of the node whose spine passes nearest pos on screen (the front one when several do)."""
        if not self._nodes:
            return ""
        pts = np.concatenate([p for _k, p in self._nodes])
        owner = np.concatenate([np.full(len(p), i) for i, (_k, p) in enumerate(self._nodes)])
        xy, z = self.to_screen(pts)
        a, b = xy[:-1], xy[1:]
        same = owner[:-1] == owner[1:]
        ab = b - a
        t = np.clip(np.sum((np.asarray(pos, np.float64) - a) * ab, 1) / np.maximum(np.sum(ab * ab, 1), 1e-9), 0, 1)
        q = a + ab * t[:, None]
        d = np.linalg.norm(q - np.asarray(pos, np.float64), axis=1)
        d[~same] = np.inf
        ok = np.nonzero(d < tol)[0]
        if len(ok) == 0:
            return ""
        depth = z[:-1] * (1 - t) + z[1:] * t
        i = ok[np.argmin(depth[ok] + d[ok] * 1e-6)]
        return self._nodes[int(owner[i])][0]

    def _on_press(self, event):
        self._press = event.pos
        if self.pick_mode and self.can_drag and event.button == 1 and keys.SHIFT in (event.modifiers or ()):
            self._drag = tuple(event.pos)
            self.view.camera.interactive = False

    def _on_move(self, event):
        if self._drag is not None:
            dx, dy = event.pos[0] - self._drag[0], event.pos[1] - self._drag[1]
            self._drag = tuple(event.pos)
            if dx or dy:
                self.node_dragged.emit(float(dx), float(dy), False)

    def _on_release(self, event):
        if self._drag is not None:
            self._drag = None
            self.view.camera.interactive = True
            self.node_dragged.emit(0.0, 0.0, True)
            self._press = None
            return
        if self.pick_mode and self._press is not None and event.button == 1:
            moved = np.hypot(event.pos[0] - self._press[0], event.pos[1] - self._press[1])
            if moved < 4:
                self.node_clicked.emit(self.pick(event.pos))
        self._press = None

    def _line(self, segs, color, width=1.0):
        segs = np.asarray(segs, np.float32).reshape(-1, 3) if len(segs) else np.zeros((0, 3), np.float32)
        if len(segs) < 2 or not np.all(np.isfinite(segs)):
            return
        v = scene.visuals.Line(np.asarray(segs, np.float32), connect="segments", color=color, width=width,
                               parent=self.view.scene)
        v.set_gl_state("translucent", depth_test=False)
        self._visuals.append(v)

    def _markers(self, pts, color, size=6):
        pts = np.asarray(pts, np.float32).reshape(-1, 3) if len(pts) else np.zeros((0, 3), np.float32)
        if len(pts) == 0 or not np.all(np.isfinite(pts)):
            return
        v = scene.visuals.Markers(parent=self.view.scene)
        v.set_data(np.asarray(pts, np.float32), face_color=color, edge_width=0, size=size)
        v.set_gl_state("translucent", depth_test=False)
        self._visuals.append(v)

    def _overlays(self, model, doc, selected):
        kind, sid = selected if selected else (None, None)
        if kind == "node" and sid:
            own, sub = [], []
            for key, _gid, pts, _r in getattr(model, "nodes", []):
                if len(pts) < 2:
                    continue
                segs = np.repeat(pts, 2, axis=0)[1:-1]
                if key == sid:
                    own.extend(segs)
                elif key.startswith(sid + "/"):
                    sub.extend(segs)
            self._line(np.array(sub), SUBTREE, 1.5)
            self._line(np.array(own), HIGHLIGHT, 3.0)
        if kind == "generator" and sid:
            segs = []
            for gid, pts in model.skeleton:
                if gid == sid and len(pts) > 1:
                    segs.extend(np.repeat(pts, 2, axis=0)[1:-1])
            self._line(np.array(segs), HIGHLIGHT, 2.0)
            lp = model.leaf_points.get(sid)
            if lp is not None:
                self._markers(lp, HIGHLIGHT, 5)
            g = graph.by_id(doc).get(sid)
            if g is not None and graph.base_type(g["type"]) == "Branch":
                v = graph.resolve(g)
                if v["Envelope"].v != "None":
                    self._envelope(model, doc, g, v)
        for f in doc.get("forces", []):
            on = kind == "force" and sid == f["id"]
            col = HIGHLIGHT if on else (0.55, 0.85, 1.0, 0.9)
            p = np.array(f.get("position", [0, 0, 0]), np.float64)
            d = np.array(f.get("direction", [1, 0, 0]), np.float64)
            d = d / max(np.linalg.norm(d), 1e-9)
            L = max(model.height * 0.15, 1.0)
            if f.get("type") == "Magnet":
                self._markers([p], col, 14 if on else 10)
            else:
                tip = p + d * L
                side = np.cross(d, [0, 0, 1]) if abs(d[2]) < 0.95 else np.array([1.0, 0, 0])
                side = side / max(np.linalg.norm(side), 1e-9)
                head = [tip, tip - d * L * 0.25 + side * L * 0.12, tip, tip - d * L * 0.25 - side * L * 0.12]
                self._line(np.array([p, tip] + head), col, 3.0 if on else 2.0)
            rad = float(f.get("radius", 0) or 0)
            if rad > 0:
                self._ellipsoid(p, rad, rad, col)

    def _envelope(self, model, doc, g, v):
        parent = g.get("parent")
        centers = []
        for gid, pts in model.skeleton:
            if gid == parent and len(pts) > 1:
                seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
                arc = np.concatenate([[0.0], np.cumsum(seg)])
                x = arc[-1] * v["Envelope Center %"].v / 100.0
                centers.append(np.array([np.interp(x, arc, pts[:, i]) for i in range(3)]))
        rx = float(v["Envelope Size"].v)
        for c in centers[:6]:
            self._ellipsoid(c, rx, rx * v["Envelope Height %"].v / 100.0, (1.0, 0.6, 0.9, 0.7))

    def _ellipsoid(self, c, rx, rz, color):
        a = np.linspace(0, 2 * np.pi, 49)
        segs = []
        for ring in (np.column_stack([np.cos(a) * rx, np.sin(a) * rx, np.zeros_like(a)]),
                     np.column_stack([np.cos(a) * rx, np.zeros_like(a), np.sin(a) * rz]),
                     np.column_stack([np.zeros_like(a), np.cos(a) * rx, np.sin(a) * rz])):
            pts = ring + c
            segs.extend(np.repeat(pts, 2, axis=0)[1:-1])
        self._line(np.array(segs), color)
