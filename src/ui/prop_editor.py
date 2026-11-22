"""Interactive placement of a PropsEntity's hand-placed objects.

Same event interface as RoadEditController / SiteEditController (the editor viewport forwards
terrain-picked events through TerrainViewport.road_edit; the Real view forwards its own through
RealViewport.edit). Every finished operation is one EditPropsDataCommand on the editor's undo stack.
Q / E turn the selected object by 15 deg; the inspector edits its exact values.

The selected object has a translate gizmo (src/ui/gizmo.py): X / Y arrows move it over the ground,
Z changes its Height Offset, the centre square drags it freely. While dragging, only `on_live(index)`
is called (overlay handles, the Real view's instance transforms): nothing is regenerated until the
release commits the move.
"""
import copy
from dataclasses import replace

import numpy as np

from src.core.commands import EditPropsDataCommand
from src.ui import gizmo as gz

TOOLS = ["Place Object", "Select / Move"]
PROP_COLOR = (0.37, 0.82, 0.75, 1.0)
SELECTED_COLOR = (1.0, 0.2, 0.9, 1.0)
TURN_STEP = 15.0
MAX_AXIS_STEP = 2000.0      # m: an axis drag never jumps further (rays nearly along the axis)


class PropEditController:
    def __init__(self, undo_stack, on_changed, on_selection=None, on_live=None):
        self.undo_stack = undo_stack
        self.on_changed = on_changed
        self.on_selection = on_selection      # called when the selected object changes (inspector panel)
        self.on_live = on_live                # called with the prop index on every drag step
        self.height_fn = None                 # editor terrain height(x array, z array)
        self.entity = None
        self.tool = TOOLS[0]
        self.selected = None          # index into manual["props"]
        self.hover_axis = None
        self._drag_old = None
        self._drag_data = None
        self._moved = False
        self._axis = None             # gizmo.AxisDrag while dragging an arrow
        self._axis_start = None       # (pos, z_offset) of the prop when the arrow drag started

    # --- Lifecycle -----------------------------------------------------------

    def attach(self, entity):
        self.entity = entity
        self._select(None)
        self.on_changed()

    def detach(self):
        self.entity = None
        self.selected = None
        self.on_changed()

    @property
    def active(self):
        return self.entity is not None

    @property
    def dragging(self):
        return self._drag_data is not None

    def set_tool(self, tool):
        self.tool = tool
        self.on_changed()

    def _select(self, index):
        if index != self.selected:
            self.selected = index
            if self.on_selection is not None:
                self.on_selection()

    def data(self):
        if self._drag_data is not None:
            return self._drag_data
        return self.entity.manual if self.entity else {"props": []}

    def selected_prop(self):
        props = self.data()["props"]
        return props[self.selected] if self.selected is not None and self.selected < len(props) else None

    def _commit(self, new_data, text):
        old = copy.deepcopy(self.entity.manual)
        self.undo_stack.push(EditPropsDataCommand(self.entity, old, new_data, text))
        self.on_changed()

    def hit_test(self, xz, radius):
        best, best_d = None, radius
        p = np.asarray(xz, dtype=np.float64)
        for i, prop in enumerate(self.data()["props"]):
            d = float(np.hypot(*(p - prop["pos"])))
            if d <= best_d:
                best, best_d = i, d
        return best

    def _live(self):
        if self.on_live is not None and self.selected is not None:
            self.on_live(self.selected)
        else:
            self.on_changed()

    # --- Placed objects as lots (heights, live transforms) -----------------------------

    def lot_index(self, i):
        m = getattr(self.entity, "prop_lots", None) or []
        return m[i] if i < len(m) and len(m) == len(self.entity.manual["props"]) else None

    def _ground(self, x, z):
        if self.height_fn is None:
            return 0.0
        return float(np.asarray(self.height_fn(np.array([x]), np.array([z]))).ravel()[0])

    def base_height(self, i):
        """Height of the object's origin before its Height Offset: its pad as last processed when it
        hasn't moved since, else the terrain under it."""
        prop = self.data()["props"][i]
        li = self.lot_index(i)
        if li is not None:
            lot = self.entity.lots.lots[li]
            committed = self.entity.manual["props"][i]
            if np.allclose(lot.origin, prop["pos"]) and np.allclose(committed["pos"], prop["pos"]):
                return float(lot.z)
        return self._ground(*prop["pos"])

    def live_lot(self, i):
        """(lot index, the processed lot moved to the object's current (dragged) values), or None."""
        li = self.lot_index(i)
        if li is None:
            return None
        lot = self.entity.lots.lots[li]
        prop, committed = self.data()["props"][i], self.entity.manual["props"][i]
        turn = np.radians(float(prop.get("yaw", 0.0)) - float(committed.get("yaw", 0.0)))
        s = max(float(prop.get("scale", 1.0)), 1e-3)
        moved = not np.allclose(committed["pos"], prop["pos"])
        z = self._ground(*prop["pos"]) if moved else float(lot.z)
        return li, replace(lot, origin=np.asarray(prop["pos"], np.float64), yaw=float(lot.yaw) + turn, z=z,
                           scale=s, z_offset=float(prop.get("z_offset", 0.0)))

    def gizmo_origin(self):
        """Editor-world (x, y, z) of the selected object's gizmo, or None."""
        prop = self.selected_prop() if self.active else None
        if prop is None:
            return None
        x, z = prop["pos"]
        return np.array([x, self.base_height(self.selected) + float(prop.get("z_offset", 0.0)), z])

    # --- Edits of the selected object (inspector) ----------------------------------------

    def set_selected_value(self, key, value):
        """Change one field ("asset", "yaw", "scale", "z_offset", "pos") of the selected object."""
        prop = self.selected_prop()
        if prop is None or prop.get(key) == value:
            return
        data = copy.deepcopy(self.entity.manual)
        data["props"][self.selected][key] = value
        label = {"asset": "Asset", "yaw": "Yaw", "scale": "Scale", "z_offset": "Height Offset",
                 "pos": "Position"}.get(key, key)
        self._commit(data, f"Change Prop {label}")

    def turn_selected(self, degrees):
        prop = self.selected_prop()
        if prop is not None:
            self.set_selected_value("yaw", float((prop.get("yaw", 0.0) + degrees + 180.0) % 360.0 - 180.0))

    # --- Events ------------------------------------------------------------------

    def click(self, xz, button, radius):
        if not self.active or xz is None or button != 1:
            return
        xz = [float(xz[0]), float(xz[1])]
        if self.tool == TOOLS[0]:
            hit = self.hit_test(xz, radius)
            if hit is not None:             # clicking an object selects it (the gizmo appears on it)
                self._select(hit)
                self.on_changed()
                return
            asset = str(self.entity.get_property("Asset")).strip()
            data = copy.deepcopy(self.entity.manual)
            data["props"].append({"asset": asset, "pos": xz, "yaw": 0.0, "scale": 1.0, "z_offset": 0.0})
            self._commit(data, "Place Prop")
            self._select(len(data["props"]) - 1)
            self.on_changed()           # the new object's handle and gizmo
        else:
            self._select(self.hit_test(xz, radius))
            self.on_changed()

    def _start_drag(self):
        self._drag_old = copy.deepcopy(self.entity.manual)
        self._drag_data = copy.deepcopy(self.entity.manual)
        self._moved = False

    def begin_drag(self, xz, radius):
        """Free drag over the ground of the object under xz (or of the selected one: the gizmo's centre)."""
        if not self.active:
            return False
        hit = self.hit_test(xz, max(radius, 3.0)) if xz is not None else self.selected
        if hit is None:
            return False
        self._select(hit)
        self._start_drag()
        return True

    def drag(self, xz):
        if self._drag_data is None or self.selected is None:
            return
        self._drag_data["props"][self.selected]["pos"] = [float(xz[0]), float(xz[1])]
        self._moved = True
        self._live()

    def begin_value_drag(self):
        """A value of the selected object is being dragged in the inspector: preview it live."""
        if not self.active or self.selected_prop() is None or self.dragging:
            return False
        self._start_drag()
        return True

    def set_live_value(self, key, value):
        if self._drag_data is None or self.selected is None:
            return
        self._drag_data["props"][self.selected][key] = value
        self._moved = True
        self._live()

    def begin_axis(self, axis, ray_o, ray_d):
        """Start dragging the selected object along a gizmo arrow ("X" / "Y" / "Z")."""
        origin = self.gizmo_origin()
        if origin is None or axis not in gz.AXES:
            return False
        self._start_drag()
        prop = self._drag_data["props"][self.selected]
        self._axis = gz.AxisDrag(axis, origin, ray_o, ray_d)
        self._axis_start = (list(prop["pos"]), float(prop.get("z_offset", 0.0)))
        self.hover_axis = axis
        return True

    def drag_axis(self, ray_o, ray_d):
        if self._axis is None or self._drag_data is None:
            return
        d = round(self._axis.offset(ray_o, ray_d, MAX_AXIS_STEP), 4)     # 0.1 mm: no float noise in the data
        prop = self._drag_data["props"][self.selected]
        (x, z), z_off = self._axis_start
        if self._axis.axis == "X":
            prop["pos"] = [round(float(x + d), 4), float(z)]
        elif self._axis.axis == "Y":
            prop["pos"] = [float(x), round(float(z + d), 4)]
        else:
            prop["z_offset"] = round(float(np.clip(z_off + d, -50.0, 50.0)), 4)
        self._moved = True
        self._live()

    def end_drag(self):
        if self._drag_data is None:
            return
        new, old = self._drag_data, self._drag_old
        self._drag_data = self._drag_old = None
        self._axis = self._axis_start = None
        self.hover_axis = None
        if self._moved:
            self.undo_stack.push(EditPropsDataCommand(self.entity, old, new, "Move Prop"))
        self.on_changed()

    def double_click(self):
        pass

    def key(self, name):
        if not self.active:
            return False
        if name == "Delete":
            self.delete_selected()
            return True
        if name in ("Q", "E") and self.selected_prop() is not None:
            self.turn_selected(TURN_STEP if name == "Q" else -TURN_STEP)
            return True
        return False

    def finish_road(self):          # the inspector's shared controls may call it
        pass

    def delete_selected(self):
        props = self.entity.manual["props"] if self.entity else []
        if self.selected is None or self.selected >= len(props):
            return
        data = copy.deepcopy(self.entity.manual)
        data["props"].pop(self.selected)
        self._select(None)
        self._commit(data, "Delete Prop")

    def clear_all(self):
        self._select(None)
        self._commit({"props": []}, "Clear Props")

    # --- Overlay ---------------------------------------------------------------------

    def overlay(self, height_fn):
        """(handles, handle_lines) for TerrainViewport.set_road_overlay: a handle per object and an arrow
        along its front (+y) as placed (Face Nearest Road turns it further once processed)."""
        if not self.active:
            return [], []
        if height_fn is not None:
            self.height_fn = height_fn
        handles, lines = [], []
        for i, prop in enumerate(self.data()["props"]):
            x, z = prop["pos"]
            y = self.base_height(i) + float(prop.get("z_offset", 0.0)) + 1.5
            sel = self.selected == i
            handles.append((SELECTED_COLOR if sel else PROP_COLOR, (x, y, z), 16 if sel else 12))
            yaw = self.facing(i)
            front = np.array([-np.sin(yaw), np.cos(yaw)])       # lot +y in world x/z (facing_yaw inverse)
            tip = np.array([x, z]) + front * 4.0
            lines.append(((1.0, 1.0, 1.0, 0.8), np.array([[x, y, z], [tip[0], y, tip[1]]])))
        return handles, lines

    def facing(self, i):
        """Yaw (rad) the object faces: as processed (Face Nearest Road included) plus any turn since."""
        live = self.live_lot(i)
        if live is not None:
            return live[1].yaw
        return np.radians(self.data()["props"][i].get("yaw", 0.0))
