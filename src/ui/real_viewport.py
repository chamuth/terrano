"""
Real preview view: the level as BeamNG renders it (src/preview/), in a QOpenGLWidget + moderngl.

Orbit camera (left drag: rotate, right or middle drag / Shift+left: pan, wheel: zoom) and fly
camera (F toggles; right drag: look, WASD/QE: move, Shift: faster, wheel: speed; eye-height mode
keeps the camera 1.5 m above the ground like a driver).
"""
import time

from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import QSurfaceFormat
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import QLabel

from src.preview.camera import Camera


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

        self.overlay = QLabel(self)
        self.overlay.setObjectName("hint")
        self.overlay.setStyleSheet("background: rgba(20, 20, 20, 150); color: #ddd; padding: 3px 6px;"
                                   "border-radius: 3px;")
        self.overlay.move(8, 8)
        self.overlay.hide()

        self.timer = QTimer(self)               # redraws while assets load or the camera flies
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        self.rebuild_timer = QTimer(self)
        self.rebuild_timer.setSingleShot(True)
        self.rebuild_timer.setInterval(500)
        self.rebuild_timer.timeout.connect(self._start_build)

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

    def sync_from_editor(self, center_xz, distance, azimuth, elevation, size):
        """Match the editor's orbit camera (editor world -> BeamNG frame)."""
        self.camera.mode = "orbit"
        cx, cy, cz = center_xz
        self.camera.center = (cx + size / 2.0, cz + size / 2.0, cy)
        self.camera.distance = float(distance)
        self.camera.pitch = -float(abs(elevation))
        self.camera.yaw = float(azimuth) % 360.0
        self._camera_placed = True
        self.update()

    def mousePressEvent(self, e):
        self._last_mouse = e.position()
        self._buttons = e.buttons()
        self.setFocus()

    def mouseReleaseEvent(self, e):
        self._buttons = e.buttons()

    def mouseMoveEvent(self, e):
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
