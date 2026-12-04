from PyQt6.QtWidgets import QWidget, QVBoxLayout
from PyQt6.QtCore import pyqtSignal, QTimer
from vispy.geometry import MeshData
import vispy.scene
import vispy.scene.cameras
import vispy.scene.visuals as visuals
import vispy.gloo as gloo
import numpy as np
import time
from vispy.visuals.filters import ShadingFilter, TextureFilter

class TerrainViewport(QWidget):
    mesh_stats_changed = pyqtSignal(int, int)
    light_direction_changed = pyqtSignal(float, float, float)
    cursor_moved = pyqtSignal(object)   # (x, y, z) world point under the cursor, or None

    # The 3D preview mesh is capped at this grid size (VisPy uploads ~3 vertices per
    # triangle, so 4096^2 would be ~100M vertices). Exports always use full resolution.
    PREVIEW_MAX_RESOLUTION = 1024
    BASE_COLOR = (0.5, 0.5, 0.5, 1.0)
    MASK_UPDATE_INTERVAL = 0.05  # seconds; mask texture uploads are throttled to this
    # Camera flip
    CAMERA_FLIP = (False, False, True)

    _texcoord_faces_shape = None

    def __init__(self, terrain_data, on_click_callback=None, on_paint_callback=None, parent=None):
        super().__init__(parent)
        self.terrain_data = terrain_data
        self.mask_data = None # Store mask for visualization
        # Road editing: an object with begin_drag/drag/end_drag/click/double_click/key
        # (see src/ui/road_editor.py), or None
        self.road_edit = None
        self._edit_press = None      # (canvas pos, button) of a potential click
        self._edit_dragging = False
        self._edit_axis = False       # dragging a gizmo arrow (rays, not terrain picks)
        self._gizmo_origin = None     # editor-world origin of the translate gizmo, or None
        self._gizmo_length = None
        self._gizmo_hover = None
        self.on_click_callback = on_click_callback
        self.on_paint_callback = on_paint_callback
        
        
        # Layout
        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self.layout)
        
        self.setMinimumSize(0, 0)
        
        # Vispy Canvas
        # IMPORTANT: Do not set parent=self here immediately if we want to add to layout manually.
        # But SceneCanvas auto-creates a backend widget.
        # Recommended pattern for embedding:
        self.canvas = vispy.scene.SceneCanvas(keys='interactive', show=False, parent=None, bgcolor='#202020')
        
        # Add native widget to layout
        self.layout.addWidget(self.canvas.native)
        self.canvas.native.setParent(self)
        
        self.view = self.canvas.central_widget.add_view()
        
        # Camera Setup (Y-up for XZ terrain, 45-degree top-down view)
        # Distance increased to view 1km terrain
        # Camera Setup (Y-up for XZ terrain, 45-degree top-down view)
        # Default ISO view: 45 deg azimuth, 45 deg elevation
        self.view.camera = vispy.scene.cameras.TurntableCamera(up='+y', elevation=45, azimuth=45, fov=45, distance=1500, center=(0, 0, 0))
        # World z is BeamNG's north
        self.view.camera.flip = self.CAMERA_FLIP

        # ---------------------------------------------------------
        # Orientation Gizmo (Overlay)
        # ---------------------------------------------------------
        # We create a ViewBox that is NOT in the layout, but child of the canvas scene directly.
        # This allows absolute positioning (Overlay).
        self.gizmo_view = vispy.scene.widgets.ViewBox(parent=self.canvas.scene, bgcolor=None)
        
        # Gizmo camera: Fixed distance, syncs rotation only
        # Distance determines gizmo size relative to view
        # Increased scale to make it "zoomed out"
        # interactive=False prevents user from zooming the gizmo independently
        # center=(0, 1, 0) shifts the look-at point up, moving the gizmo down in view to show Y axis
        self.gizmo_view.camera = vispy.scene.cameras.TurntableCamera(up='+y', elevation=150, azimuth=-45, fov=0, distance=150.0, center=(0, 0.5, 0))
        self.gizmo_view.camera.interactive = False
        self.gizmo_view.camera.flip = self.CAMERA_FLIP
        
        # Add visual to gizmo view
        # We use separate lines for X, Y, Z to allow picking
        # Length 2.0 covers the view nicely at distance 4.0
        origin = np.array([[0,0,0]])
        self.gizmo_x = visuals.Line(pos=np.vstack([origin, [[1,0,0]]]), color='#ff4444', width=2, parent=self.gizmo_view.scene)
        self.gizmo_y = visuals.Line(pos=np.vstack([origin, [[0,1,0]]]), color='#44ff44', width=2, parent=self.gizmo_view.scene)
        self.gizmo_z = visuals.Line(pos=np.vstack([origin, [[0,0,1]]]), color='#4444ff', width=2, parent=self.gizmo_view.scene)
        
        # Add labels
        self.text_x = visuals.Text("X", pos=[1.2, 0, 0], color='#ff4444', font_size=10, bold=True, parent=self.gizmo_view.scene)
        self.text_y = visuals.Text("Y", pos=[0, 1.2, 0], color='#44ff44', font_size=10, bold=True, parent=self.gizmo_view.scene)
        self.text_z = visuals.Text("Z", pos=[0, 0, 1.2], color='#4444ff', font_size=10, bold=True, parent=self.gizmo_view.scene)

        # We hook into draw to sync camera rotation
        self.canvas.events.draw.connect(self.on_draw)
        
        # Events
        self.canvas.events.mouse_press.connect(self.on_mouse_press)
        
        
        # Layout is already set
        # self.layout = QVBoxLayout()
        # self.layout.addWidget(self.canvas.native)
        # self.setLayout(self.layout)
        
        # Visuals
        # Custom fading grid (1km terrain, 100m spacing, fades at 2km)
        from src.ui.fading_grid import FadingGrid
        self.grid = FadingGrid(size=1000, spacing=100, fade_distance=2000, parent=self.view.scene)
        # Grid is already in XZ plane, no rotation needed 
        
        # Terrain Mesh
        # Setting shading to smooth now that faces are fixed (Nx3)
        # Terrain Mesh
        # Setting shading to smooth now that faces are fixed (Nx3)
        # We use a ShadingFilter to control light direction
        # We use a ShadingFilter to control light direction
        # Default Light: Match Camera (Azimuth 45, Elevation 45)
        # Vector approx (10, 14, 10) -> Normalized roughly (0.5, 0.7, 0.5)
        # User requested opposite direction (keeping Y positive for overhead light)
        # z mirrored with the camera
        self.light_dir = (-8, -15, -10)
        self.shading_filter = ShadingFilter(shading='smooth', light_dir=self.light_dir)
        self.mesh = visuals.Mesh(color='gray', parent=self.view.scene)
        
        # Mask Texture Filter
        # self.mask_texture = visuals.Texture2D(data=np.ones((1024, 1024, 4), dtype=np.float32), interpolation='linear', wrapping='repeat')
        # Placeholder white texture (no tint)
        self.mask_texture = None 
        self.mask_filter = None
        
        # Road Visuals
        # Road overlay: centrelines (per-vertex class colours), destinations, edit handles
        self.road_lines = visuals.Line(pos=np.zeros((2, 3), np.float32), color=(0, 0, 0, 0), width=3,
                                       connect='segments', parent=self.view.scene, method='gl')
        self.road_dests = visuals.Markers(parent=self.view.scene)
        self.road_handle_lines = visuals.Line(pos=np.zeros((2, 3), np.float32), color=(0, 0, 0, 0), width=1,
                                              connect='segments', parent=self.view.scene, method='gl')
        self.road_handles = visuals.Markers(parent=self.view.scene)
        for v in (self.road_lines, self.road_dests, self.road_handle_lines, self.road_handles):
            v.visible = False
            v.set_gl_state('translucent', depth_test=False)  # draw on top of the terrain
        self.show_road_overlay = True

        # Translate gizmo of the selected prop (src/ui/gizmo.py): arrows X / Y / Z and a centre square
        self.gizmo_arrows = visuals.Arrow(pos=np.zeros((2, 3), np.float32), color=(0, 0, 0, 0), width=3,
                                          connect='segments', parent=self.view.scene, method='gl',
                                          arrow_size=14, arrow_type='triangle_30')
        self.gizmo_centre = visuals.Markers(parent=self.view.scene)
        for v in (self.gizmo_arrows, self.gizmo_centre):
            v.visible = False
            v.set_gl_state('translucent', depth_test=False)
            v.order = 10

        # Foliage overlay: one marker per instance. Drawn on top like the road overlay: the
        # scene's depth precision is too coarse for points sitting a metre above the ground.
        self.foliage_markers = visuals.Markers(parent=self.view.scene)
        self.foliage_markers.visible = False
        self.foliage_markers.set_gl_state('translucent', depth_test=False)
        self.show_foliage_overlay = True

        # Water overlay: translucent surface over lakes/sea/swamps, river centrelines on top.
        # Drawn without depth testing like the other overlays: the scene's depth precision is too
        # coarse for a surface this close to the ground (it z-fights into stripes).
        self.water_mesh = visuals.Mesh(parent=self.view.scene, color=(0.15, 0.45, 0.85, 0.6))
        self.water_mesh.visible = False
        self.water_mesh.set_gl_state('translucent', depth_test=False, cull_face=False)
        self.river_lines = visuals.Line(pos=np.zeros((2, 3), np.float32), color=(0, 0, 0, 0), width=3,
                                        connect='segments', parent=self.view.scene, method='gl')
        self.river_lines.visible = False
        self.river_lines.set_gl_state('translucent', depth_test=False)
        self.show_water_overlay = True

        # Roadside overlay: markers per object, guardrails as segments
        self.roadside_markers = visuals.Markers(parent=self.view.scene)
        self.roadside_lines = visuals.Line(pos=np.zeros((2, 3), np.float32), color=(0, 0, 0, 0), width=2,
                                           connect='segments', parent=self.view.scene, method='gl')
        for v in (self.roadside_markers, self.roadside_lines):
            v.visible = False
            v.set_gl_state('translucent', depth_test=False)
        self.show_roadside_overlay = True
        
        # Brush Cursor (Circle on terrain)
        self.brush_cursor = None
        self.brush_radius = 10.0
        self.brush_visible_override = False
        self.create_brush_cursor()
        
        # Brush state
        self.is_painting = False
        self.is_panning = False
        
        # Brush state
        self.is_painting = False
        self.is_panning = False
        self.is_rotating_light = False
        self.brush_position = None
        
        # Connect mouse events
        self.canvas.events.mouse_move.connect(self.on_mouse_move)
        self.canvas.events.mouse_release.connect(self.on_mouse_release)
        self.canvas.events.resize.connect(self.on_resize)
        self.canvas.events.mouse_double_click.connect(self.on_mouse_double_click)
        self.canvas.events.key_press.connect(self.on_key_press)
        
        # We need to filter camera events for panning
        # By default TurntableCamera handles interaction. We want to override it when Shift is pressed.
        # But Vispy camera interaction is hardcoded in its viewbox event handler usually.
        # So we just modify the camera center in our handler.
        
        self.last_pos = None

        self.update_mesh()
        self.mesh.attach(self.shading_filter)
        self.light_direction_changed.emit(*self.light_dir)
        
    def _ensure_mask_filter(self, texcoords=None):
        if self.mask_filter is None:
             # Define dummy data
             data = np.ones((2, 2, 4), dtype=np.float32)
             
             # Create explicit Texture2D for control
             self.mask_texture = gloo.Texture2D(data, interpolation='linear')
             
             # Initialize Filter with DUMMY data to satisfy constructor
             # It will create an internal texture we will immediately replace
             tc = texcoords if texcoords is not None else 'uv'
             self.mask_filter = TextureFilter(data, texcoords=tc)
             
             # OVERRIDE the filter's internal texture with our controllled object
             self.mask_filter.fshader['u_texture'] = self.mask_texture
             
             self.mesh.attach(self.mask_filter)
        elif texcoords is not None:
             # Update texcoords if provided
             self.mask_filter.texcoords = texcoords
        
    def set_data(self, terrain_data):
        """Update the terrain data reference"""
        self.terrain_data = terrain_data
        self.update_mesh()
        
    def set_brush_visible(self, visible):
        """Enable/Disable brush cursor (called by Editor)"""
        self.brush_visible_override = visible
        if not visible and self.brush_cursor:
            self.brush_cursor.visible = False

    def set_mask(self, mask_data):
        """Set mask data for visualization"""
        self.mask_data = mask_data
        # Optimization: Only update colors, not whole mesh
        self.update_colors()
        
    def force_mask_update(self):
        """Force update mask colors ignoring throttle"""
        self._last_color_update = 0
        self.update_colors()

    def reset_camera(self):
        """Reset camera to default view fitting the terrain"""
        self.view.camera.center = (0, 0, 0)
        self.view.camera.azimuth = 45
        self.view.camera.elevation = 45
        # Distance approx 1.5x physical scale if available, else 1500
        dist = 1500
        if hasattr(self.terrain_data, 'scale'):
            dist = self.terrain_data.scale * 1.5
        self.view.camera.distance = dist
        self.canvas.update()

    def on_resize(self, event):
        """Handle layout and overlay positioning"""
        try:
            w, h = event.size
            if w <= 0 or h <= 0: return
            
            # 1. Update Layout
            # We do NOT set central_widget.max_size as it crashes (widget is frozen)
            # self.canvas.central_widget.max_size = (w, h)
            
            # 2. Position Gizmo Overlay (Top-Right)
            gizmo_size = 150
            padding = 0
            
            # Set pos/size of the ViewBox widget directly
            self.gizmo_view.pos = (w - gizmo_size - padding, h - gizmo_size - padding)
            self.gizmo_view.size = (gizmo_size, gizmo_size)
        except Exception as e:
            # Swallow resize errors during docking transitions
            pass

    def on_draw(self, event):
        """Sync gizmo camera rotation with main camera"""
        if self._gizmo_origin is not None:          # keep the translate gizmo's size on screen
            length = self._gizmo_screen_length()
            if length is not None and (self._gizmo_length is None
                                       or abs(length / self._gizmo_length - 1.0) > 0.03):
                self._draw_gizmo()
        try:
            if hasattr(self.view.camera, 'azimuth'):
                # Directly copy rotation parameters
                self.gizmo_view.camera.azimuth = self.view.camera.azimuth
                self.gizmo_view.camera.elevation = self.view.camera.elevation
                self.gizmo_view.camera.roll = self.view.camera.roll
        except:
            pass

    def create_brush_cursor(self):
        """Create a circular cursor for the brush"""
        # Create circle vertices
        num_points = 32
        angles = np.linspace(0, 2*np.pi, num_points)
        x = np.cos(angles) * self.brush_radius
        z = np.sin(angles) * self.brush_radius
        y = np.ones(num_points) * 0.5  # Slightly above terrain
        
        pos = np.column_stack([x, y, z]).astype(np.float32)
        self.brush_cursor = visuals.Line(pos=pos, color='yellow', width=3, parent=self.view.scene, method='gl', connect='strip')
        self.brush_cursor.visible = False
    
    def update_brush_cursor(self, world_x, world_z):
        """Update brush cursor position"""
        if self.brush_cursor is None:
            return
            
        num_points = 32
        angles = np.linspace(0, 2*np.pi, num_points)
        x = world_x + np.cos(angles) * self.brush_radius
        z = world_z + np.sin(angles) * self.brush_radius
        y = np.ones(num_points) * 0.5
        
        pos = np.column_stack([x, y, z]).astype(np.float32)
        self.brush_cursor.set_data(pos=pos, connect='strip')
        self.brush_cursor.visible = True
        self.canvas.update()

    # --- Translate gizmo (props) ---------------------------------------------

    def project(self, points):
        """World points (n, 3) -> canvas pixels (n, 2); NaN for points behind the camera."""
        tr = self.mesh.get_transform(map_from='visual', map_to='canvas')
        m = np.atleast_2d(np.asarray(tr.map(np.asarray(points, np.float64)), np.float64))
        if m.shape[1] == 4:
            w = m[:, 3:4]
            xy = m[:, :2] / np.where(np.abs(w) < 1e-12, 1e-12, w)
            xy[w[:, 0] <= 0] = np.nan
            return xy
        return m[:, :2]

    def _gizmo_screen_length(self):
        from src.ui import gizmo
        try:
            return gizmo.screen_length(self.project, self._gizmo_origin)
        except Exception:
            return None

    def set_gizmo(self, origin, hover=None):
        """Show the translate gizmo at an editor-world point (None hides it)."""
        self._gizmo_origin = None if origin is None else np.asarray(origin, np.float64)
        self._gizmo_hover = hover
        self._draw_gizmo()

    def _draw_gizmo(self):
        from src.ui import gizmo
        o = self._gizmo_origin
        length = self._gizmo_screen_length() if o is not None else None
        self._gizmo_length = length
        if o is None or length is None:
            self.gizmo_arrows.visible = self.gizmo_centre.visible = False
            self.canvas.update()
            return
        tips = gizmo.tips(o, length)
        pos, col, arrows, acol = [], [], [], []
        for a, tip in tips.items():
            rgba = gizmo.HOVER if self._gizmo_hover == a else gizmo.COLORS[a]
            pos += [o, tip]
            col += [rgba, rgba]
            arrows.append(np.concatenate([o + (tip - o) * 0.9, tip]))
            acol.append(rgba)
        self.gizmo_arrows.set_data(pos=np.asarray(pos, np.float32), color=np.asarray(col, np.float32),
                                   connect='segments', arrows=np.asarray(arrows, np.float32))
        self.gizmo_arrows.arrow_color = np.asarray(acol, np.float32)
        self.gizmo_centre.set_data(pos=np.asarray([o], np.float32),
                                   face_color=[gizmo.HOVER if self._gizmo_hover == "C" else gizmo.COLORS["C"]],
                                   edge_color='black', size=12, symbol='square')
        self.gizmo_arrows.visible = self.gizmo_centre.visible = True
        self.canvas.update()

    def gizmo_pick(self, canvas_pos):
        from src.ui import gizmo
        if self._gizmo_origin is None or self._gizmo_length is None:
            return None
        return gizmo.pick(canvas_pos, self.project, self._gizmo_origin, self._gizmo_length)

    def _canvas_ray(self, canvas_pos):
        """(origin, direction) of the camera ray through a canvas position, in world space."""
        transform = self.mesh.get_transform(map_from='canvas', map_to='visual')
        x, y = canvas_pos
        p1 = np.array(transform.map([x, y, 0]), dtype=np.float64)
        p2 = np.array(transform.map([x, y, 1]), dtype=np.float64)
        if p1.shape[0] == 4: p1 = p1[:3] / p1[3]
        if p2.shape[0] == 4: p2 = p2[:3] / p2[3]
        return p1, p2 - p1

    def terrain_height(self, x, z):
        """Bilinear terrain height at world (x, z) from the displayed heightmap (arrays ok)."""
        from scipy.ndimage import map_coordinates
        hm = self.terrain_data.heightmap
        n = hm.shape[0]
        s = self.terrain_data.scale
        col = (np.asarray(x, dtype=np.float64) + s / 2) / s * (n - 1)
        row = (np.asarray(z, dtype=np.float64) + s / 2) / s * (n - 1)
        return map_coordinates(hm, [np.atleast_1d(row), np.atleast_1d(col)], order=1, mode='nearest')

    def pick_terrain(self, canvas_pos, samples=512):
        """World point (x, y, z) where the camera ray first hits the terrain, or None."""
        if self.terrain_data is None:
            return None
        try:
            origin, direction = self._canvas_ray(canvas_pos)
        except Exception:
            return None
        half = self.terrain_data.scale / 2
        hm = self.terrain_data.heightmap
        lo = np.array([-half, float(hm.min()) - 1.0, -half])
        hi = np.array([half, float(hm.max()) + 1.0, half])
        # Clip the ray to the terrain's bounding box (slab method)
        with np.errstate(divide='ignore', invalid='ignore'):
            t1 = (lo - origin) / direction
            t2 = (hi - origin) / direction
        t_near = np.nanmax(np.minimum(t1, t2))
        t_far = np.nanmin(np.maximum(t1, t2))
        if not np.isfinite(t_near) or not np.isfinite(t_far) or t_far < max(t_near, 0):
            return None
        t = np.linspace(max(t_near, 0.0), t_far, samples)
        pts = origin[None] + t[:, None] * direction[None]
        above = pts[:, 1] - self.terrain_height(pts[:, 0], pts[:, 2])
        hit = np.flatnonzero(above <= 0)
        if hit.size == 0:
            return None
        k = hit[0]
        if k == 0:
            return pts[0]
        a, b = t[k - 1], t[k]
        for _ in range(20):  # bisection refine
            m = 0.5 * (a + b)
            q = origin + m * direction
            if q[1] - self.terrain_height(q[0], q[2])[0] > 0:
                a = m
            else:
                b = m
        return origin + b * direction

    def pick_radius(self):
        """World-space radius for picking handles (scales with zoom)."""
        return float(getattr(self.view.camera, 'distance', 1000.0) or 1000.0) * 0.015

    def get_world_position(self, canvas_pos):
        """World position under the cursor: terrain hit, falling back to the Y=0 plane."""
        hit = self.pick_terrain(canvas_pos)
        if hit is not None:
            return hit
        return self._plane_position(canvas_pos)

    def _plane_position(self, canvas_pos):
        """Convert canvas position to Mesh Local position on Y=0 plane"""
        try:
            # 1. Get Transform from Canvas (pixels) DIRECTLY to Mesh Local Space
            # This accounts for camera, scaling, offsets, everything.
            transform = self.mesh.get_transform(map_from='canvas', map_to='visual')
            
            x, y = canvas_pos
            
            # 2. Map screen points to Near/Far in Mesh Space
            # Canvas is 2D, but we map to 3D.
            # Usually input is (x, y, z, w) or (x, y, z).
            # We map specific Z depths in the 'canvas' (screen) space... 
            # Actually, standard way is mapping a Ray.
            
            # Map start (Z=0, Near) and end (Z=1, Far) from Canvas Clip?
            # get_transform('canvas', ...) handles the unprojection if usage is correct.
            # Canvas coordinates [x, y] correspond to a ray.
            # 'canvas' system usually treats Z as depth [0, 1] or [-1, 1].
            
            p1 = transform.map([x, y, 0])
            p2 = transform.map([x, y, 1])
            
            # Convert to numpy and handle homogeneous
            p1 = np.array(p1)
            p2 = np.array(p2)
            
            if p1.shape[0] == 4: p1 = p1[:3] / p1[3]
            if p2.shape[0] == 4: p2 = p2[:3] / p2[3]
            
            # print(f"DEBUG: Canvas=({x}, {y})")
            # print(f"DEBUG: P1 (Mesh Local)={p1}")
            # print(f"DEBUG: P2 (Mesh Local)={p2}")

            # 4. Ray Intersection with Plane Y=0 (Mesh Local)
            vec = p2 - p1
            
            if abs(vec[1]) > 1e-6:
                t = -p1[1] / vec[1]
                intersection = p1 + t * vec
                
                # Verify bounds? (Optional, paint handles it)
                # print(f"DEBUG: Intersection={intersection}")
                return intersection
                 
        except Exception as e:
            # print(f"DEBUG: Raycast Error: {e}")
            pass
        return None

    def on_mouse_move(self, event):
        """Handle panning and brush cursor"""
        # Cursor readout (throttled; not while dragging the camera)
        now = time.monotonic()
        if not event.is_dragging and now - getattr(self, "_cursor_t", 0.0) > 0.05:
            self._cursor_t = now
            self.cursor_moved.emit(self.pick_terrain(event.pos, samples=256))
        if self._edit_dragging and self.road_edit is not None and self._edit_axis:
            self.road_edit.drag_axis(*self._canvas_ray(event.pos))
            event.handled = True
            return
        if (self.road_edit is not None and not event.is_dragging and self._gizmo_origin is not None
                and hasattr(self.road_edit, "begin_axis")):
            hover = self.gizmo_pick(event.pos)
            if hover != self._gizmo_hover:
                self._gizmo_hover = hover
                self._draw_gizmo()
        if self._edit_dragging and self.road_edit is not None:
            hit = self.pick_terrain(event.pos)
            if hit is not None:
                self.road_edit.drag((hit[0], hit[2]))
            event.handled = True
            return
        
        # 0. Always update brush cursor if not panning/rotating
        if not self.is_rotating_light and not self.is_panning:
             # Only update if visible
             if self.brush_visible_override:
                 world_pos = self.get_world_position(event.pos)
                 if world_pos is not None:
                     self.update_brush_cursor(world_pos[0], world_pos[2])
                 else:
                     if self.brush_cursor: self.brush_cursor.visible = False
             else:
                 # Ensure hidden if override is False
                 if self.brush_cursor and self.brush_cursor.visible:
                     self.brush_cursor.visible = False
        
        # 1. Painting (Drag)
        if self.is_painting:
             world_pos = self.get_world_position(event.pos)
             if world_pos is not None:
                 if hasattr(self, 'on_paint_callback') and self.on_paint_callback:
                     if self.on_paint_callback(world_pos[0], world_pos[2], self.brush_radius):
                         event.handled = True
                         self.last_pos = event.pos
                         return
             
             # If painting but off-terrain, still consume event to prevent camera spin
             event.handled = True
             return

        # Light Rotation (Alt + Left Drag)
        if self.is_rotating_light:
            if self.last_pos is not None:
                p1 = event.pos
                p2 = self.last_pos
                
                dx = p2[0] - p1[0]
                dy = p2[1] - p1[1] 
                
                # Sensitivity
                angle_speed = 0.01
                
                # Current light dir
                lx, ly, lz = self.light_dir
                
                # Convert to spherical coordinates
                # Radius
                r = np.sqrt(lx**2 + ly**2 + lz**2)
                if r < 1e-6: r = 1.0
                
                # Azimuth (Angle in XZ plane) -> atan2(x, z)
                azimuth = np.arctan2(lx, lz)
                
                # Elevation (Angle from XZ plane) -> asin(y / r)
                # Clip to safe range
                elevation = np.arcsin(np.clip(ly / r, -1.0, 1.0))
                
                # Update angles based on mouse delta
                # Drag Right (dx > 0) -> Increase Azimuth (Rotate Right)
                azimuth += dx * angle_speed * (-1.0 if self.CAMERA_FLIP[2] else 1.0)
                
                # Drag Down (dy > 0) -> Decrease Elevation (Sun goes down)
                # Drag Up (dy < 0) -> Increase Elevation (Sun goes up)
                elevation -= dy * angle_speed
                
                # Clamp elevation to prevent flipping (keep between -85 and 85 degrees)
                limit = np.radians(85)
                elevation = np.clip(elevation, -limit, limit)
                
                # Convert back to Cartesian
                # y = r * sin(elev)
                # h = r * cos(elev)
                # x = h * sin(azi)
                # z = h * cos(azi)
                
                new_ly = r * np.sin(elevation)
                h = r * np.cos(elevation)
                new_lx = h * np.sin(azimuth)
                new_lz = h * np.cos(azimuth)
                
                self.light_dir = (new_lx, new_ly, new_lz)
                self.shading_filter.light_dir = self.light_dir[:3] 
                self.light_direction_changed.emit(*self.light_dir)
                self.canvas.update()

            self.last_pos = event.pos
            event.handled = True
            return
        
        # Panning Logic (Shift + Left Drag OR Middle Mouse Drag)
        if self.is_panning:
            if self.last_pos is not None:
                # Calculate delta
                p1 = event.pos
                p2 = self.last_pos
                
                # Get viewport size
                w, h = self.canvas.size
                
                # Invert logic: Dragging Left means Pulling world Left -> Camera moves Right
                # p1(curr) < p2(last) -> dx < 0. We want Camera X > 0.
                # So we use (p2 - p1)
                
                dx_pixels = p2[0] - p1[0]
                dy_pixels = p2[1] - p1[1]
                
                # Scale
                scale = self.view.camera.distance * 2.0 / min(w, h)
                
                dx = dx_pixels * scale
                dy = dy_pixels * scale
                
                # We need to move relative to camera azimuth
                azimuth_rad = np.radians(self.view.camera.azimuth)
                
                # Move 'center'
                center = list(self.view.camera.center)
                
                # Right vector
                fl = -1.0 if self.CAMERA_FLIP[2] else 1.0
                cx = np.sin(azimuth_rad)
                cz = np.cos(azimuth_rad) * fl

                # Forward vector
                fx = -np.cos(azimuth_rad)
                fz = np.sin(azimuth_rad) * fl
                
                center[0] += dx * cx + dy * fx
                center[2] += dx * cz + dy * fz
                
                self.view.camera.center = tuple(center)
                self.canvas.update()
                
            # Update last_pos for next frame
            self.last_pos = event.pos
            event.handled = True
            return

    def on_mouse_release(self, event):
        if self.road_edit is not None:
            if self._edit_dragging:
                self._edit_dragging = False
                self._edit_axis = False
                self.road_edit.end_drag()
                self.view.camera.interactive = True
                event.handled = True
                return
            if self._edit_press is not None:
                pos, button = self._edit_press
                self._edit_press = None
                if np.hypot(event.pos[0] - pos[0], event.pos[1] - pos[1]) < 5:  # a click, not a drag
                    hit = self.pick_terrain(event.pos)
                    self.road_edit.click(None if hit is None else (hit[0], hit[2]), button, self.pick_radius())
        self.is_painting = False
        self.is_panning = False
        self.is_rotating_light = False
        self.last_pos = None
        
        # Re-enable camera interaction
        self.view.camera.interactive = True

    def on_mouse_press(self, event):
        # Road editing: a press on a handle drags it; otherwise remember it, and a release
        # without movement counts as a click (dragging still orbits/zooms the camera)
        if self.road_edit is not None and event.button in (1, 2) and not event.modifiers:
            if event.button == 1 and hasattr(self.road_edit, "begin_axis"):
                part = self.gizmo_pick(event.pos)
                if part in ("X", "Y", "Z") and self.road_edit.begin_axis(part, *self._canvas_ray(event.pos)):
                    self._edit_dragging = self._edit_axis = True
                elif part == "C" and self.road_edit.begin_drag(None, self.pick_radius()):
                    self._edit_dragging = True
                if self._edit_dragging:
                    self.view.camera.interactive = False
                    event.handled = True
                    return
            if event.button == 1:
                hit = self.pick_terrain(event.pos)
                if hit is not None and self.road_edit.begin_drag((hit[0], hit[2]), self.pick_radius()):
                    self._edit_dragging = True
                    self.view.camera.interactive = False
                    event.handled = True
                    return
            self._edit_press = (tuple(event.pos), event.button)

        # Middle mouse button = panning
        if event.button == 3:
            self.is_panning = True
            self.last_pos = None  # Reset to avoid initial jump
            event.handled = True
            return
        
        if event.button == 1:

            # Block Shift+LMB (prevents default Vispy camera interaction moving the view)
            if 'Shift' in event.modifiers:
                event.handled = True
                return

            # Light Rotation (Alt + LMB)
            if 'Alt' in event.modifiers:
                self.is_rotating_light = True
                self.last_pos = event.pos
                event.handled = True
                return

            # Start painting
            self.is_painting = True
            self.last_pos = event.pos
            
            # Get world position
            world_pos = self.get_world_position(event.pos)
            
            # Update Brush Cursor (always if not panning/rotating)
            # Update Brush Cursor (always if not panning/rotating)
            if self.brush_visible_override:
                if world_pos is not None:
                    self.brush_position = world_pos
                    self.update_brush_cursor(world_pos[0], world_pos[2])
                else:
                    if self.brush_cursor: self.brush_cursor.visible = False
            
            if self.is_painting:
                if world_pos is not None and hasattr(self, 'on_paint_callback') and self.on_paint_callback:
                    # Check if paint was handled (active drawing mode)
                    handled = self.on_paint_callback(world_pos[0], world_pos[2], self.brush_radius)
                    if handled:
                         self.view.camera.interactive = False # Force disable camera
                         event.handled = True
                         return # Added return here
                    else:
                         # Not in drawing mode, allow camera
                         self.is_painting = False
                else:
                     self.is_painting = False
        
            # Simple approach: Vispy Scene has a method to picking or mapping
            # transform = self.view.scene.transform
            # map_to_visual(visual, [x,y])
            
            # Let's try visual.transform.map(pos) inverse?
            # Actually, standard way is:
            tr = self.canvas.scene.node_transform(self.view.scene)
            # This gives transform from canvas to scene (world)
            
            # Vispy's event.pos is (x, y) in canvas pixels
            # We need to raycast.
            
            # Simplified: Use the Camera's transform
            # Ray direction
            # For now, let's implement a simplified planar intersection assuming Y=0 (or somewhat close)
            # This is complex in pure Vispy without helper functions.
            
            # Workaround:
            # We can use the camera internals.
            # But wait, if we are in "Road Mode", we want to pick.
            # Let's assume the user CLICKS on the grid.
            
            # Using the `scene.visuals.Plane` approach or `transform`.
            
            # Let's try to pass the event to a helper or just print for now?
            # No, user wants it to work.
            
            # Implementation of ray-plane intersection:
            # 1. NDC coordinates
            w, h = self.canvas.size
            x, y = event.pos
            ndc_x = 2.0 * x / w - 1.0
            ndc_y = 1.0 - 2.0 * y / h # Flip Y
            
            # 2. Inverse ViewProjection Matrix
            # self.view.camera.transform gives World -> Cam
            # We need the full projection.
            
            # Can we use `view.get_transform('canvas', 'scene')`?
            try:
                transform = self.view.get_transform('canvas', 'visual')
                # this maps generic canvas to visual local.
                # Let's map to the Grid (which is at 0,0,0 world)
                
                # Intersect ray with plane Y=0? 
                # transform.map([x, y]) often returns a point on the near plane or projected.
                
                p1 = transform.map([x, y, 0]) # Near
                p2 = transform.map([x, y, 1]) # Far
                
                # Ray: P = p1 + t * (p2 - p1)
                # We want P.y = 0
                # 0 = p1.y + t * (p2.y - p1.y)
                # t = -p1.y / (p2.y - p1.y)
                
                vec = p2 - p1
                if abs(vec[1]) > 1e-6:
                    t = -p1[1] / vec[1]
                    intersection = p1 + t * vec
                    
                    # Valid intersection?
                    if t >= 0:
                        self.on_click_callback(intersection[0], intersection[2])
            except Exception as e:
                print(f"Picking error: {e}")


    def update_mesh(self):
        """Rebuild the mesh geometry and mask texture"""
        if not self.terrain_data:
            return

        # 1. Geometry (decimated for preview; exports use the full-resolution heightmap)
        vertices, normals, faces = self.terrain_data.get_vertex_data(
            max_resolution=self.PREVIEW_MAX_RESOLUTION)

        # Hand VisPy our analytic normals: otherwise the ShadingFilter makes it compute
        # face + vertex normals on the CPU for every rebuild.
        if self.CAMERA_FLIP[2]:
            faces = np.ascontiguousarray(faces[:, ::-1])
        meshdata = MeshData(vertices=vertices, faces=faces)
        meshdata._vertex_normals = normals

        # Uniform gray base color (no per-vertex color array; VisPy de-indexes per face,
        # so per-vertex attributes cost 3x their size on upload)
        self.mesh.set_data(meshdata=meshdata, color=self.BASE_COLOR)

        # 2. UVs for the mask TextureFilter depend only on the grid size: (re)set on change
        if faces.shape != self._texcoord_faces_shape:
            # Map X/Z from [-scale/2, scale/2] to [0, 1]
            scale = getattr(self.terrain_data, 'scale', 1000.0)
            texcoords = ((vertices[:, [0, 2]] + scale / 2) / scale).astype(np.float32)
            if self.mask_filter is None:
                self._ensure_mask_filter(texcoords=texcoords)
            else:
                self.mask_filter.texcoords = texcoords
            self._texcoord_faces_shape = faces.shape

        self.force_mask_update()  # Updates the Texture
        self.mesh.update()

        self.mesh_stats_changed.emit(len(vertices), len(faces))

    def update_colors(self):
        """Update only mask texture"""
        if not hasattr(self, '_last_color_update'):
             self._last_color_update = 0

        now = time.time()
        wait = self.MASK_UPDATE_INTERVAL - (now - self._last_color_update)
        if wait > 0:
             # Throttled: defer instead of dropping, so the latest mask always lands
             if not hasattr(self, '_mask_update_timer'):
                 self._mask_update_timer = QTimer(self)
                 self._mask_update_timer.setSingleShot(True)
                 self._mask_update_timer.timeout.connect(self.update_colors)
             if not self._mask_update_timer.isActive():
                 self._mask_update_timer.start(int(wait * 1000) + 1)
             return
        self._last_color_update = now

        self._ensure_mask_filter()

        if self.mask_data is not None:
             from src.core.backend import to_cpu
             mask_cpu = to_cpu(self.mask_data)
             
             # Convert to Texture (RGBA)
             # Red Overlay:
             # Mask=0 -> White (1,1,1,1) (Multiplies to Gray)
             # Mask=1 -> Red (1,0,0,1) (Multiplies to Dark Red)
             
             # Optimized CPU conversion
             # texture = White
             # G, B = 1.0 - mask
             
             # (H, W) -> (H, W, 4)
             h, w = mask_cpu.shape[:2]
             texture_data = np.full((h, w, 4), 255, dtype=np.uint8)

             if mask_cpu.ndim == 3:
                 # Colour overlay (e.g. ground cover preview): RGB(A), float [0,1] or uint8
                 rgb = mask_cpu[:, :, :3]
                 if rgb.dtype != np.uint8:
                     rgb = np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8)
                 texture_data[:, :, :3] = rgb
             else:
                 # Red overlay: mask=0 -> white (terrain unchanged), mask=1 -> red
                 inv_mask_u8 = 255 - (mask_cpu * 255).astype(np.uint8)
                 texture_data[:, :, 1] = inv_mask_u8 # G
                 texture_data[:, :, 2] = inv_mask_u8 # B
             
             # Upload Texture
             # set_data is fast for textures
             # self.mask_texture.set_data(texture_data)
             
             # Upload Texture
             # set_data is fast for textures
             if self.mask_texture is not None:
                 self.mask_texture.set_data(texture_data)
                 
             # Access internal texture from filter
             # VisPy TextureFilter uses 'u_texture' uniform
             # if self.mask_filter and hasattr(self.mask_filter, 'texture'):
             #    self.mask_filter.texture.set_data(texture_data)
             
             self.mesh.update()
        else:
             # Reset to white if no mask
             # 1x1 white texture (255, 255, 255, 255)
             # We check if it's already 2x2 to avoid redundant updates
             # But self.mask_texture might be large from previous mask.
             # So we always reset if it's not the default size, or just force it.
             # Creating a small buffer is cheap.
             if self.mask_texture is not None:
                 # Check if we need to resize/reset
                 # We can just set a small 2x2 white texture.
                 # Note: gloo.Texture2D.set_data might error if size changes?
                 # No, set_data updates subregion if args provided, or whole if not.
                 # But if shape changes, we might need to resize.
                 # resize() exists on Texture2D.
                 
                 # Simplest: Update with 1x1 white pixel if we can't resize easily?
                 # Shaders use UVs. 1x1 white texture covers everything if UVs are 0..1.
                 
                 # Let's try resizing to 2x2 and setting white.
                 data = np.full((2, 2, 4), 255, dtype=np.uint8)
                 try:
                     self.mask_texture.set_data(data) # This might fail if size mismatch
                 except:
                     # If set_data fails due to size, we might need to resize first or Create new?
                     # Re-creating might break the filter binding?
                     # Wrapper 'Texture2D' might handle it?
                     # Native gloo texture: .resize(shape)
                     self.mask_texture.resize((2, 2, 4))
                     self.mask_texture.set_data(data)
                 
                 self.mesh.update()
        

        self.canvas.update()

    # --- Road editing / overlay ---------------------------------------------

    def on_mouse_double_click(self, event):
        if self.road_edit is not None:
            self.road_edit.double_click()
            event.handled = True

    def on_key_press(self, event):
        if self.road_edit is not None and event.key is not None:
            if self.road_edit.key(event.key.name):
                event.handled = True

    FOLIAGE_MAX_MARKERS = 200_000

    def set_foliage_overlay(self, points=None, colors=None, sizes=None):
        """points: (N, 3) xyz; colors: (N, 4) rgba; sizes: (N,) pixels. Subsampled beyond the cap."""
        if points is None or len(points) == 0 or not self.show_foliage_overlay:
            self.foliage_markers.visible = False
            self.canvas.update()
            return
        if len(points) > self.FOLIAGE_MAX_MARKERS:
            idx = np.linspace(0, len(points) - 1, self.FOLIAGE_MAX_MARKERS).astype(np.int64)
            points, colors, sizes = points[idx], colors[idx], sizes[idx]
        self.foliage_markers.set_data(pos=np.asarray(points, np.float32),
                                      face_color=np.asarray(colors, np.float32),
                                      edge_width=0, size=np.asarray(sizes, np.float32), symbol='disc')
        self.foliage_markers.visible = True
        self.canvas.update()

    WATER_MESH_MAX = 512

    def set_water_overlay(self, level_map=None, size=None, rivers=()):
        """
        level_map: (m, m) water surface heights over the terrain (NaN where dry).
        rivers: [(N, 3) xyz] centrelines drawn on top.
        """
        if not self.show_water_overlay:
            level_map, rivers = None, ()
        self.water_mesh.visible = False
        if level_map is not None and size is not None and np.isfinite(level_map).any():
            lv = np.asarray(level_map, np.float32)
            m = lv.shape[0]
            if m > self.WATER_MESH_MAX:
                pos = np.rint(np.linspace(0, m - 1, self.WATER_MESH_MAX)).astype(np.intp)
                lv = lv[np.ix_(pos, pos)]
                m = lv.shape[0]
            coords = np.linspace(-size / 2.0, size / 2.0, m, dtype=np.float32)
            X, Z = np.meshgrid(coords, coords)
            wet = np.isfinite(lv)
            quad = wet[:-1, :-1] & wet[1:, :-1] & wet[:-1, 1:] & wet[1:, 1:]
            if quad.any():
                verts = np.column_stack([X.ravel(), np.nan_to_num(lv).ravel() + 0.05, Z.ravel()])
                r, c = np.nonzero(quad)
                i0 = r * m + c
                i1, i2, i3 = i0 + 1, i0 + m, i0 + m + 1
                faces = np.vstack([np.column_stack([i0, i2, i1]), np.column_stack([i1, i2, i3])]).astype(np.uint32)
                self.water_mesh.set_data(vertices=verts.astype(np.float32), faces=faces,
                                         color=(0.15, 0.45, 0.85, 0.6))
                self.water_mesh.visible = True
        segs = []
        for pts in rivers:
            pts = np.asarray(pts, np.float32)
            if len(pts) >= 2:
                segs.append(np.repeat(pts, 2, axis=0)[1:-1])
        self.river_lines.visible = bool(segs)
        if segs:
            self.river_lines.set_data(pos=np.vstack(segs), color=(0.2, 0.55, 1.0, 1.0), connect='segments')
        self.canvas.update()

    def set_roadside_overlay(self, points=None, colors=None, segments=None, segment_colors=None):
        """points: (N, 3); colors: (N, 4); segments: (M, 2, 3) guardrail pieces."""
        show = self.show_roadside_overlay
        has_pts = show and points is not None and len(points) > 0
        self.roadside_markers.visible = has_pts
        if has_pts:
            self.roadside_markers.set_data(pos=np.asarray(points, np.float32), face_color=np.asarray(colors, np.float32),
                                           edge_width=0, size=7, symbol='disc')
        has_seg = show and segments is not None and len(segments) > 0
        self.roadside_lines.visible = has_seg
        if has_seg:
            seg = np.asarray(segments, np.float32).reshape(-1, 3)
            col = np.repeat(np.asarray(segment_colors, np.float32), 2, axis=0)
            self.roadside_lines.set_data(pos=seg, color=col, connect='segments')
        self.canvas.update()

    def set_road_overlay(self, lines=(), destinations=(), handles=(), handle_lines=()):
        """
        lines: [(rgba, (N, 3) xyz)] road centrelines
        destinations: [(rgba, (x, y, z))]
        handles: [(rgba, (x, y, z), size)] editable control points
        handle_lines: [(rgba, (N, 3) xyz)] control polygons
        """
        def segments(polylines):
            pos, col = [], []
            for rgba, pts in polylines:
                pts = np.asarray(pts, dtype=np.float32)
                if len(pts) < 2:
                    continue
                seg = np.repeat(pts, 2, axis=0)[1:-1]
                pos.append(seg)
                col.append(np.tile(np.asarray(rgba, np.float32), (len(seg), 1)))
            if not pos:
                return None, None
            return np.vstack(pos), np.vstack(col)

        visible = self.show_road_overlay
        pos, col = segments(lines)
        self.road_lines.visible = visible and pos is not None
        if pos is not None:
            self.road_lines.set_data(pos=pos, color=col, connect='segments')
        self.road_dests.visible = visible and len(destinations) > 0
        if destinations:
            self.road_dests.set_data(pos=np.array([d[1] for d in destinations], np.float32),
                                     face_color=np.array([d[0] for d in destinations], np.float32),
                                     edge_color='black', size=11, symbol='square')
        pos, col = segments(handle_lines)
        self.road_handle_lines.visible = pos is not None
        if pos is not None:
            self.road_handle_lines.set_data(pos=pos, color=col, connect='segments')
        self.road_handles.visible = len(handles) > 0
        if handles:
            self.road_handles.set_data(pos=np.array([h[1] for h in handles], np.float32),
                                       face_color=np.array([h[0] for h in handles], np.float32),
                                       edge_color='black', size=np.array([h[2] for h in handles], np.float32))
        self.canvas.update()
