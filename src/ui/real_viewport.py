"""
Real preview view: the level as BeamNG renders it (src/preview/), in a QOpenGLWidget + moderngl.

Orbit camera (left drag: rotate, right or middle drag / Shift+left: pan, wheel: zoom) and fly
camera (F toggles; right drag: look, WASD/QE: move, Shift: faster, wheel: speed; eye-height mode
keeps the camera 1.5 m above the ground like a driver).

Prop editing (`edit` = the PropEditController while a Props node is edited): a left click places or
selects, the selected object's gizmo arrows (src/ui/gizmo.py) and its handle drag it, left drag elsewhere
still orbits; Q / E turn and Del deletes in orbit mode. Drags move the object's instances in the renderer
(Renderer.move_lot) without rebuilding anything; the release commits one undo step.
"""
import time

import numpy as np

from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import QSurfaceFormat
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import QLabel

from src.preview.camera import Camera

# Flat 2D overlay (prop handles, gizmo) in NDC over the tone-mapped image
OVERLAY_VS = """#version 330
in vec2 in_pos; in vec4 in_col; out vec4 v_col;
void main() { gl_Position = vec4(in_pos, 0.0, 1.0); v_col = in_col; }
"""
OVERLAY_FS = """#version 330
in vec4 v_col; out vec4 f_col;
void main() { f_col = v_col; }
"""


def available():
    """(ok, reason): whether moderngl is installed (GL 3.3 is checked when the view starts)."""
    try:
        import moderngl  # noqa: F401
    except Exception as e:      # pragma: no cover - depends on the install
        return False, f"The Real preview needs the moderngl package (pip install moderngl): {e}"
    return True, ""


class SceneBuildThread(QThread):
    """Builds a PreviewScene off the UI thread."""
    built = pyqtSignal(object, int)
    progress = pyqtSignal(float, str)

    def __init__(self, args, kwargs, serial):
        super().__init__()
        self.args, self.kwargs, self.serial = args, kwargs, serial

    def run(self):
        from src.preview.scene import build_preview_scene
        try:
            scene = build_preview_scene(*self.args, progress=lambda f, label: self.progress.emit(f, label),
                                        **self.kwargs)
        except Exception as e:
            import traceback
            traceback.print_exc()
            scene = e
        self.built.emit(scene, self.serial)


PICTURE_ASPECT = 4.0 / 3.0       # level previews and spawn pictures (800x600)


def picture_rect(w, h, aspect=PICTURE_ASPECT):
    """(x, y, width, height) of the centred `aspect` rectangle a picture of a w x h view shows."""
    if w / max(h, 1) >= aspect:
        pw, ph = h * aspect, float(h)
    else:
        pw, ph = float(w), w / aspect
    return (w - pw) / 2.0, (h - ph) / 2.0, pw, ph


class RealViewport(QOpenGLWidget):
    status_changed = pyqtSignal(str)

    FLY_SPEED = 25.0        # m/s

    def __init__(self, parent=None):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
        fmt.setDepthBufferSize(24)          # no MSAA: the renderer resolves its own HDR targets with TAA
        self.setFormat(fmt)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(False)
        self.ctx = None
        self.renderer = None
        self.catalog = None
        self.camera = Camera()
        self.scene = None
        self._pending_scene = None
        self._build = None
        self._build_serial = 0
        self._rebuild_args = None
        self._last_mouse = None
        self._buttons = Qt.MouseButton.NoButton
        self._keys = set()
        self._fly_speed = self.FLY_SPEED
        self._last_tick = time.time()
        self._frame_times = []
        self.show_fps = False
        self.error = None
        self._camera_placed = False
        # Image settings (Renderer.settings): tone mapper, auto exposure, compensation, AO, TAA
        self.image_settings = {}
        self.edit = None              # PropEditController while editing a Props node here
        self.shape_sources = {}       # Renderer.shape_sources: shapes made in memory (the Tree Editor's tree)
        self._edit_mode = None        # None | "axis" | "move" | "orbit" during a left press
        self._press_pos = None
        self._overlay_prog = None

        self.overlay = QLabel(self)
        self.overlay.setObjectName("hint")
        self.overlay.setStyleSheet("background: rgba(20, 20, 20, 150); color: #ddd; padding: 3px 6px;"
                                   "border-radius: 3px;")
        self.overlay.move(8, 8)
        self.overlay.hide()
        self.frame_guide = False      # dim the view outside what a level picture contains
        self.show_axes = False        # the editor's XYZ gizmo in the corner

        self.timer = QTimer(self)               # redraws while assets load or the camera flies
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        self.rebuild_timer = QTimer(self)
        self.rebuild_timer.setSingleShot(True)
        self.rebuild_timer.setInterval(500)
        self.rebuild_timer.timeout.connect(self._start_build)

    def set_frame_guide(self, on):
        """Show the part of the view a captured picture contains (drawn in GL over the image: a Qt
        widget over a QOpenGLWidget washed the whole view out)."""
        self.frame_guide = bool(on)
        self.update()

    # -- pictures ------------------------------------------------------------------------------
    def picture_camera(self):
        """Copy of the camera framed as a 4:3 picture of what the frame guide shows (a view narrower
        than 4:3 gets the vertical field of view of the guide's rectangle)."""
        import copy
        import math
        cam = copy.deepcopy(self.camera)
        w, h = max(self.width(), 1), max(self.height(), 1)
        _x, _y, _pw, ph = picture_rect(w, h)
        if ph < h - 0.5:
            cam.fov = math.degrees(2.0 * math.atan(math.tan(math.radians(cam.fov) / 2.0) * ph / h))
        return cam

    def snapshot(self, camera=None, timeout=20.0):
        """PIL RGB 800x600 picture of the scene from `camera` (default: picture_camera()), rendered at
        2x with the loaded renderer and downsampled; None without a scene."""
        from PIL import Image
        from src.preview.snapshot import PREVIEW_SIZE, SUPERSAMPLE, render_still
        if self.renderer is None or self.ctx is None:
            return None
        if self._pending_scene is not None:        # a rebuilt scene not drawn yet: picture that one
            self.makeCurrent()
            try:
                self.renderer.set_scene(self._pending_scene)
                self.scene, self._pending_scene = self._pending_scene, None
            finally:
                self.doneCurrent()
        if self.scene is None:
            return None
        cam = camera if camera is not None else self.picture_camera()
        W, H = PREVIEW_SIZE[0] * SUPERSAMPLE, PREVIEW_SIZE[1] * SUPERSAMPLE
        self.makeCurrent()
        fbo = None
        try:
            fbo = self.ctx.framebuffer(self.ctx.renderbuffer((W, H), 4), self.ctx.depth_renderbuffer((W, H)))
            img, _now, _ok = render_still(self.renderer, self.ctx, cam, W, H, fbo, time.time(),
                                          time.time() + timeout)
        finally:
            if fbo is not None:
                for a in list(fbo.color_attachments) + [fbo.depth_attachment]:
                    if a is not None:
                        a.release()
                fbo.release()
            self.renderer._last_frame = None      # the stills ran on simulated time
            self.doneCurrent()
        self.update()
        return img.resize(PREVIEW_SIZE, Image.Resampling.LANCZOS)

    def set_camera(self, cam):
        """Show the view from a picture's camera (picture_camera framing: in a view narrower than 4:3
        the field of view is widened again, so the frame guide shows the picture)."""
        import copy
        import math
        self.camera = copy.deepcopy(cam)
        w, h = max(self.width(), 1), max(self.height(), 1)
        _x, _y, _pw, ph = picture_rect(w, h)
        if ph < h - 0.5:
            self.camera.fov = math.degrees(2.0 * math.atan(math.tan(math.radians(cam.fov) / 2.0) * h / ph))
        self._camera_placed = True
        self.fly_toggled(self.camera.mode == "fly")
        self.update()

    # -- scene ---------------------------------------------------------------------------------
    def schedule_rebuild(self, args, kwargs):
        """Rebuild the preview scene from editor state (debounced; runs on a thread)."""
        self._rebuild_args = (args, kwargs)
        if self.isVisible():
            self.rebuild_timer.start()

    def _start_build(self):
        if self._rebuild_args is None:
            return
        if self._build is not None and self._build.isRunning():
            self.rebuild_timer.start()          # one build at a time; try again shortly
            return
        args, kwargs = self._rebuild_args
        self._rebuild_args = None
        self._build_serial += 1
        kwargs = dict(kwargs, previous=self.scene if self._pending_scene is None else self._pending_scene)
        self._build = SceneBuildThread(args, kwargs, self._build_serial)
        self._build.built.connect(self._on_built)
        self._build.progress.connect(lambda f, label: self._status(f"Building preview: {label}"))
        self._build.start()

    def _on_built(self, scene, serial):
        if isinstance(scene, Exception):
            self._status(f"Preview failed: {scene}")
            return
        self._pending_scene = scene
        self._status("")
        self.update()
        if self._rebuild_args is not None:
            self.rebuild_timer.start()

    def show_scene(self, scene, center=None, distance=None):
        """Show a ready-made scene (a studio plot), optionally framing the camera on `center`."""
        self._pending_scene = scene
        if center is not None:
            self.camera.mode = "orbit"
            self.camera.center = tuple(float(v) for v in center)
            if distance is not None:
                self.camera.distance = float(distance)
            self._camera_placed = True
        self.update()

    def drop_shape(self, ref):
        """Forget a shape made in memory (and free its GPU resources)."""
        self.shape_sources.pop(ref, None)
        if self.renderer is not None and self.ctx is not None:
            self.makeCurrent()
            try:
                self.renderer.drop_shape(ref)
            finally:
                self.doneCurrent()

    def showEvent(self, event):
        super().showEvent(event)
        if self._rebuild_args is not None:
            self.rebuild_timer.start(50)
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def set_catalog(self, catalog):
        if catalog is self.catalog:
            return
        self.catalog = catalog
        if self.renderer is not None:            # textures and shapes come from the new catalog
            self.makeCurrent()
            self.renderer.release()
            self._make_renderer()
            if self.scene is not None:
                self._pending_scene = self._pending_scene or self.scene
            self.doneCurrent()

    # -- GL ------------------------------------------------------------------------------------
    def initializeGL(self):
        try:
            import moderngl
            self.ctx = moderngl.create_context(require=330)
            self._make_renderer()
        except Exception as e:
            self.error = f"OpenGL 3.3 is not available for the Real preview: {e}"
            self._status(self.error)

    def _make_renderer(self):
        from src.preview.render import Renderer
        self.renderer = Renderer(self.ctx, self.catalog)
        self.renderer.shape_sources = self.shape_sources
        self.renderer.settings.update(self.image_settings)
        self.scene = None

    def set_image_setting(self, key, value):
        """Tone mapper ("GT7" / "ACES" / "Neutral"), auto_exposure, ev (compensation), ao, taa."""
        self.image_settings[key] = value
        if self.renderer is not None:
            self.renderer.settings[key] = value
        self.update()

    def paintGL(self):
        if self.renderer is None:
            return
        if self._pending_scene is not None:
            scene, self._pending_scene = self._pending_scene, None
            try:
                self.renderer.set_scene(scene)
                self.scene = scene
                if not self._camera_placed:
                    self._place_camera()
            except Exception as e:
                import traceback
                traceback.print_exc()
                self._status(f"Preview failed: {e}")
        if self.scene is None:
            fbo = self.ctx.detect_framebuffer(self.defaultFramebufferObject())
            fbo.use()
            fbo.clear(0.13, 0.13, 0.13, 1.0)
            return
        dpr = self.devicePixelRatioF()
        w, h = max(int(self.width() * dpr), 1), max(int(self.height() * dpr), 1)
        fbo = self.ctx.detect_framebuffer(self.defaultFramebufferObject())
        t0 = time.time()
        try:
            self.renderer.render(self.camera, w, h, fbo)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._status(f"Render error: {e}")
            return
        self._frame_times = (self._frame_times + [time.time() - t0])[-30:]
        if self.frame_guide:
            self._draw_frame_guide(fbo, w, h)
        if self.show_axes:
            self._draw_axes(fbo, w, h)
        if self.edit is not None and self.edit.active:
            try:
                self._draw_edit_overlay(fbo, w, h)
            except Exception:
                import traceback
                traceback.print_exc()
        self._update_overlay()

    def _place_camera(self):
        t = self.scene.terrain
        if t is None:
            return
        s = t.size
        self.camera.center = (s / 2, s / 2, float(t.heights.mean()))
        self.camera.distance = s * 0.9
        self._camera_placed = True

    def height_at(self, x, y):
        """Ground under the camera: terrain, or a bridge deck (eye height drives over bridges)."""
        if self.scene is None or self.scene.terrain is None:
            return 0.0
        return self.scene.drive_height(x, y)

    # -- overlay / status ----------------------------------------------------------------------
    def _status(self, text):
        self._status_text = text
        self.status_changed.emit(text)
        self._update_overlay()

    def _update_overlay(self):
        lines = []
        st = getattr(self, "_status_text", "")
        if st:
            lines.append(st)
        r = self.renderer
        if r is not None and r.busy:
            pending = sum(1 for f in r._jobs.values() if not f.done())
            lines.append(f"Loading assets... ({pending} left)")
        if self.catalog is None and self.scene is not None:
            lines.append("No BeamNG asset library: set the game folder in Edit > Preferences "
                         "(showing preview colours)")
        if self.show_fps and self._frame_times and r is not None:
            ms = sorted(self._frame_times)[len(self._frame_times) // 2] * 1000
            s = r.stats
            lines.append(f"{ms:.1f} ms/frame (CPU) | {s.get('triangles', 0) / 1e6:.2f} M tris | "
                         f"{s.get('instances', 0):,} meshes, {s.get('impostors', 0):,} impostors, "
                         f"{s.get('grass', 0):,} grass")
        if self.camera.mode == "fly":
            lines.append("Fly: WASD/QE move, right-drag look, Shift faster, wheel speed "
                         f"({self._fly_speed:.0f} m/s), F orbit")
        if lines:
            self.overlay.setText("\n".join(lines))
            self.overlay.adjustSize()
            self.overlay.show()
        else:
            self.overlay.hide()

    # -- camera control --------------------------------------------------------------------------
    def set_fly(self, fly):
        if fly:
            self.camera.to_fly(self.height_at)
        else:
            self.camera.to_orbit(self.height_at)
        self.setFocus()
        self.update()

    def set_eye_height(self, on):
        self.camera.eye_height = bool(on)
        if on and self.camera.mode != "fly":
            self.camera.to_fly(self.height_at)
        self.camera.position = tuple(self.camera.clamp(self.camera.position, self.height_at))
        self.update()

    def sync_from_editor(self, center, distance, azimuth, elevation, size, fov=None, exact=False):
        """Put the camera where the editor's orbit camera is (editor world -> BeamNG frame)."""
        cx, cy, cz = center
        self.camera.mode = "orbit"
        self.camera.center = (cx + size / 2.0, cz + size / 2.0, cy)
        self.camera.distance = float(distance)
        self.camera.yaw = (90.0 - float(azimuth)) % 360.0
        pitch = -float(elevation)
        if exact and not -89.0 <= pitch <= -2.0:
            self.camera.pitch = pitch
            self.camera.position = tuple(float(v) for v in self.camera.eye())
            self.camera.pitch = float(np.clip(pitch, -89.9, 89.9))    # straight down loses the heading
            self.camera.mode = "fly"
            self.camera.eye_height = False
        else:
            self.camera.pitch = float(np.clip(pitch, -89.0, -2.0))
        if fov is not None and fov > 0:
            self.camera.fov = float(fov)
        self._camera_placed = True
        self.fly_toggled(self.camera.mode == "fly")
        self.update()

    def editor_camera(self, size):
        """(center, distance, azimuth, elevation) of the editor orbit camera matching this one"""
        import copy
        cam = self.camera
        if cam.mode == "fly":
            cam = copy.deepcopy(cam)
            cam.to_orbit(self.height_at)
        bx, by, bz = (float(v) for v in cam.center)
        center = (bx - size / 2.0, bz, by - size / 2.0)
        azimuth = (90.0 - cam.yaw + 180.0) % 360.0 - 180.0
        return center, float(cam.distance), azimuth, -float(cam.pitch)

    # -- picking (BeamNG frame <-> editor frame) ------------------------------------------------
    def _size(self):
        return self.scene.terrain.size if self.scene is not None and self.scene.terrain is not None else None

    def _vp(self):
        """(view-projection, width, height) as the renderer draws this frame (unjittered), logical pixels."""
        t = self.scene.terrain
        eye = self.camera.eye()
        w, h = max(self.width(), 1), max(self.height(), 1)
        P = self.camera.projection(w / h, float(t.height_at(eye[0], eye[1])), t.size)
        return P @ self.camera.view(), w, h

    def project(self, points):
        """Editor-world points (n, 3) -> widget pixels (n, 2); NaN behind the camera."""
        s = self._size()
        p = np.atleast_2d(np.asarray(points, np.float64))
        if s is None:
            return np.full((len(p), 2), np.nan)
        vp, w, h = self._vp()
        b = np.column_stack([p[:, 0] + s / 2, p[:, 2] + s / 2, p[:, 1], np.ones(len(p))])
        c = b @ vp.T
        cw = np.where(np.abs(c[:, 3]) < 1e-12, 1e-12, c[:, 3])
        out = np.column_stack([(c[:, 0] / cw * 0.5 + 0.5) * w, (0.5 - c[:, 1] / cw * 0.5) * h])
        out[c[:, 3] <= 1e-9] = np.nan
        return out

    def ray(self, px, py):
        """(origin, direction) of the camera ray through a widget pixel, in the editor's world frame."""
        s = self._size()
        vp, w, h = self._vp()
        inv = np.linalg.inv(vp)
        x, y = 2.0 * px / w - 1.0, 1.0 - 2.0 * py / h
        a = inv @ np.array([x, y, -1.0, 1.0])
        b = inv @ np.array([x, y, 1.0, 1.0])
        a, b = a[:3] / a[3], b[:3] / b[3]

        def to_ed(v):
            return np.array([v[0] - s / 2, v[2], v[1] - s / 2])
        o = to_ed(a)
        return o, to_ed(b) - o

    def pick_ground(self, px, py):
        """Editor-world (x, y, z) where the ray through a pixel hits the rendered terrain, or None."""
        if self._size() is None:
            return None
        t = self.scene.terrain
        s = t.size
        o, d = self.ray(px, py)
        length = np.linalg.norm(d)
        d = d / max(length, 1e-12)
        far = min(length, 6.0 * s)
        ts = np.linspace(0.0, far, 2048)
        pts = o[None, :] + ts[:, None] * d[None, :]
        inside = (np.abs(pts[:, 0]) <= s / 2) & (np.abs(pts[:, 2]) <= s / 2)
        g = t.height_at(pts[:, 0] + s / 2, pts[:, 2] + s / 2)
        below = inside & (pts[:, 1] <= g)
        k = int(np.argmax(below)) if below.any() else -1
        if k <= 0:
            return None
        lo, hi = ts[k - 1], ts[k]
        for _ in range(24):
            m = 0.5 * (lo + hi)
            p = o + m * d
            if p[1] <= float(t.height_at(p[0] + s / 2, p[2] + s / 2)):
                hi = m
            else:
                lo = m
        p = o + hi * d
        return np.array([p[0], float(t.height_at(p[0] + s / 2, p[2] + s / 2)), p[2]])

    def pick_radius(self):
        """Hit radius (m) for prop handles: about 12 px at the orbit distance."""
        d = self.camera.distance if self.camera.mode == "orbit" else 50.0
        return max(d * 0.015, 1.0)

    def move_lot(self, entity_id, lot_index, lot):
        """Move a lot's objects in the renderer (live prop drag): no rebuild."""
        if self.renderer is None or self.scene is None:
            return
        rows = self.scene.lot_rows.get((entity_id, lot_index))
        if rows:
            from src.exporters.buildings import lot_world
            pos, R = lot_world(lot, self.scene.terrain.size)
            self.renderer.move_lot(rows, pos, R, float(getattr(lot, "scale", 1.0)))
        self.update()

    def _gizmo(self):
        """(origin, length) of the selected prop's gizmo on screen, or (None, None)."""
        from src.ui import gizmo
        o = self.edit.gizmo_origin() if self.edit is not None and self._size() is not None else None
        if o is None:
            return None, None
        return o, gizmo.screen_length(self.project, o)

    def _draw_edit_overlay(self, fbo, w, h):
        """Prop handles and the selected prop's gizmo, flat on top of the tone-mapped image."""
        from src.ui import gizmo
        import moderngl
        xy, col = [], []
        handles, _lines = self.edit.overlay(None)
        if handles:
            pts = self.project(np.array([hd[1] for hd in handles]))
            for (rgba, _p, size), c in zip(handles, pts):
                if not np.all(np.isfinite(c)):
                    continue
                r = size * 0.35
                xy += [c + np.array(v) for v in ((-r, -r), (r, -r), (r, r), (-r, -r), (r, r), (-r, r))]
                col += [rgba] * 6
        o, length = self._gizmo()
        if o is not None and length is not None:
            gxy, gcol = gizmo.arrow_triangles(self.project, o, length, self.edit.hover_axis)
            xy += list(gxy)
            col += list(gcol)
        self._draw_triangles(fbo, w, h, xy, col)

    # Editor axes in the BeamNG frame
    AXES = (("X", (1.0, 0.0, 0.0), (0.95, 0.25, 0.25, 1.0)),
            ("Y", (0.0, 0.0, 1.0), (0.3, 0.85, 0.3, 1.0)),
            ("Z", (0.0, 1.0, 0.0), (0.3, 0.45, 1.0, 1.0)))
    LETTERS = {"X": (((-1, -1), (1, 1)), ((1, -1), (-1, 1))),
               "Y": (((-1, -1), (0, 0)), ((1, -1), (0, 0)), ((0, 0), (0, 1))),
               "Z": (((-1, -1), (1, -1)), ((1, -1), (-1, 1)), ((-1, 1), (1, 1)))}

    def _draw_axes(self, fbo, w, h):
        """The editor's XYZ axes gizmo in the bottom-right corner (orthographic, from the camera's
        rotation), labelled in editor axes so it compares with the editor view's gizmo."""
        lw, lh = max(self.width(), 1), max(self.height(), 1)
        o = np.array([lw - 70.0, lh - 60.0])
        length = 38.0
        V = self.camera.view()
        s, u, back = V[0, :3], V[1, :3], V[2, :3]
        xy, col = [], []

        def line(p0, p1, rgba, t):
            p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
            d = p1 - p0
            n = np.linalg.norm(d)
            if n < 1e-6:
                return
            q = np.array([-d[1], d[0]]) / n * (t / 2.0)
            xy.extend([p0 - q, p1 - q, p1 + q, p0 - q, p1 + q, p0 + q])
            col.extend([rgba] * 6)
        order = sorted(self.AXES, key=lambda a: float(np.dot(a[1], back)))     # far ones first
        for label, axis, rgba in order:
            a = np.asarray(axis)
            tip = o + np.array([np.dot(a, s), -np.dot(a, u)]) * length
            line(o, tip, rgba, 2.0)
            d = tip - o
            n = np.linalg.norm(d)
            c = tip + (d / n * 9.0 if n > 1e-3 else np.array([0.0, -9.0]))
            for p0, p1 in self.LETTERS[label]:
                line(c + np.array(p0) * 4.0, c + np.array(p1) * 4.0, rgba, 1.5)
        self._draw_triangles(fbo, w, h, xy, col)

    def _draw_frame_guide(self, fbo, w, h):
        """Darken the view outside the 4:3 picture rectangle; its border and thirds lines."""
        lw, lh = max(self.width(), 1), max(self.height(), 1)
        x, y, pw, ph = picture_rect(lw, lh)
        xy, col = [], []

        def rect(x0, y0, x1, y1, rgba):
            if x1 - x0 <= 0.0 or y1 - y0 <= 0.0:
                return
            xy.extend([(x0, y0), (x1, y0), (x1, y1), (x0, y0), (x1, y1), (x0, y1)])
            col.extend([rgba] * 6)
        shade = (0.0, 0.0, 0.0, 0.45)
        rect(0, 0, x, lh, shade)
        rect(x + pw, 0, lw, lh, shade)
        rect(x, 0, x + pw, y, shade)
        rect(x, y + ph, x + pw, lh, shade)
        edge, third = (1.0, 1.0, 1.0, 0.55), (1.0, 1.0, 1.0, 0.22)
        t = 1.0
        rect(x, y, x + pw, y + t, edge)
        rect(x, y + ph - t, x + pw, y + ph, edge)
        rect(x, y, x + t, y + ph, edge)
        rect(x + pw - t, y, x + pw, y + ph, edge)
        for k in (1, 2):
            rect(x + pw * k / 3 - 0.5, y, x + pw * k / 3 + 0.5, y + ph, third)
            rect(x, y + ph * k / 3 - 0.5, x + pw, y + ph * k / 3 + 0.5, third)
        self._draw_triangles(fbo, w, h, xy, col)

    def _draw_triangles(self, fbo, w, h, xy, col):
        """Flat 2D triangles (widget pixels, RGBA) blended over the tone-mapped image."""
        import moderngl
        if not xy:
            return
        lw, lh = max(self.width(), 1), max(self.height(), 1)
        p = np.asarray(xy, np.float32)
        ndc = np.column_stack([p[:, 0] / lw * 2.0 - 1.0, 1.0 - p[:, 1] / lh * 2.0])
        data = np.hstack([ndc, np.asarray(col, np.float32)]).astype("f4")
        ctx = self.ctx
        if self._overlay_prog is None:
            self._overlay_prog = ctx.program(
                vertex_shader=OVERLAY_VS, fragment_shader=OVERLAY_FS)
        vbo = ctx.buffer(data.tobytes())
        vao = ctx.vertex_array(self._overlay_prog, [(vbo, "2f 4f", "in_pos", "in_col")])
        fbo.use()
        ctx.viewport = (0, 0, w, h)
        ctx.disable(moderngl.DEPTH_TEST | moderngl.CULL_FACE)
        ctx.enable(moderngl.BLEND)
        ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA
        vao.render(moderngl.TRIANGLES)
        vao.release()
        vbo.release()

    # -- mouse -----------------------------------------------------------------------------------
    def _edit_active(self):
        return (self.edit is not None and self.edit.active and self.camera.mode != "fly"
                and self._size() is not None)

    def mousePressEvent(self, e):
        self._last_mouse = e.position()
        self._buttons = e.buttons()
        self.setFocus()
        self._edit_mode = None
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if e.button() == Qt.MouseButton.LeftButton and self._edit_active() and not shift:
            from src.ui import gizmo
            px, py = e.position().x(), e.position().y()
            self._press_pos = (px, py)
            o, length = self._gizmo()
            part = gizmo.pick((px, py), self.project, o, length) if o is not None else None
            r = self.pick_radius()
            if part in ("X", "Y", "Z") and self.edit.begin_axis(part, *self.ray(px, py)):
                self._edit_mode = "axis"
            elif part == "C" and self.edit.begin_drag(None, r):
                self._edit_mode = "move"
            else:
                hit = self.pick_ground(px, py)
                on_prop = hit is not None and self.edit.hit_test((hit[0], hit[2]), r) is not None
                if on_prop and self.edit.begin_drag((hit[0], hit[2]), r):
                    self._edit_mode = "move"
                else:
                    self._edit_mode = "orbit"
            self.update()

    def mouseReleaseEvent(self, e):
        self._buttons = e.buttons()
        if e.button() == Qt.MouseButton.LeftButton and self._edit_mode is not None and self.edit is not None:
            mode, self._edit_mode = self._edit_mode, None
            if mode in ("axis", "move"):
                self.edit.end_drag()
            elif mode == "orbit" and self._press_pos is not None:
                px, py = e.position().x(), e.position().y()
                if np.hypot(px - self._press_pos[0], py - self._press_pos[1]) < 5:     # a click
                    hit = self.pick_ground(px, py)
                    self.edit.click(None if hit is None else (hit[0], hit[2]), 1, self.pick_radius())
            self._press_pos = None
            self.update()

    def mouseMoveEvent(self, e):
        if self._edit_mode in ("axis", "move") and self.edit is not None:
            px, py = e.position().x(), e.position().y()
            if self._edit_mode == "axis":
                self.edit.drag_axis(*self.ray(px, py))
            else:
                hit = self.pick_ground(px, py)
                if hit is not None:
                    self.edit.drag((hit[0], hit[2]))
            self.update()
            return
        if not e.buttons() and self._edit_active():             # hover highlight of the gizmo arrows
            from src.ui import gizmo
            o, length = self._gizmo()
            part = None
            if o is not None:
                part = gizmo.pick((e.position().x(), e.position().y()), self.project, o, length)
            if part != self.edit.hover_axis:
                self.edit.hover_axis = part
                self.update()
            return
        if self._last_mouse is None:
            return
        d = e.position() - self._last_mouse
        self._last_mouse = e.position()
        b = e.buttons()
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        cam = self.camera
        if cam.mode == "fly":
            if b & (Qt.MouseButton.RightButton | Qt.MouseButton.LeftButton):
                cam.rotate(d.x() * 0.2, -d.y() * 0.2)
        else:
            if b & Qt.MouseButton.LeftButton and not shift:
                cam.rotate(d.x() * 0.3, -d.y() * 0.3)
            elif b & (Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton) or shift:
                k = 1.0 / max(self.height(), 1) * 1.2
                cam.pan(-d.x() * k, d.y() * k)
        self.update()

    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120.0
        if self.camera.mode == "fly":
            self._fly_speed = float(min(max(self._fly_speed * (1.25 ** steps), 1.0), 500.0))
            self._update_overlay()
        else:
            self.camera.zoom(0.85 ** steps)
        self.update()

    def keyPressEvent(self, e):
        k = e.key()
        if self._edit_active() and not e.isAutoRepeat():
            names = {Qt.Key.Key_Q: "Q", Qt.Key.Key_E: "E", Qt.Key.Key_Delete: "Delete"}
            if k in names and self.edit.key(names[k]):
                self.update()
                return
        if k == Qt.Key.Key_F and not e.isAutoRepeat():
            self.set_fly(self.camera.mode != "fly")
            self.fly_toggled(self.camera.mode == "fly")
            return
        if not e.isAutoRepeat():
            self._keys.add(k)
        self._last_tick = time.time()

    def keyReleaseEvent(self, e):
        if not e.isAutoRepeat():
            self._keys.discard(e.key())
        self._shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)

    def focusOutEvent(self, e):
        self._keys.clear()
        super().focusOutEvent(e)

    def fly_toggled(self, on):
        """Hook for the toolbar (EditorWindow replaces it to keep its button in sync)."""

    def _tick(self):
        now = time.time()
        dt = min(now - self._last_tick, 0.1)
        self._last_tick = now
        moving = False
        if self.camera.mode == "fly" and self._keys:
            K = Qt.Key
            f = (K.Key_W in self._keys) - (K.Key_S in self._keys)
            r = (K.Key_D in self._keys) - (K.Key_A in self._keys)
            u = (K.Key_E in self._keys) - (K.Key_Q in self._keys)
            if f or r or u:
                from PyQt6.QtWidgets import QApplication
                fast = 4.0 if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
                v = self._fly_speed * fast * dt
                self.camera.move(f * v, r * v, u * v, self.height_at)
                moving = True
        r = self.renderer
        animate = moving or (r is not None and (r.busy or r.settling)) or self._pending_scene is not None
        if animate:
            self.update()
