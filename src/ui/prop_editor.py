"""Interactive placement of a PropsEntity's hand-placed objects.

Same event interface as RoadEditController / SiteEditController (the viewport forwards terrain-picked
events through TerrainViewport.road_edit). Every finished operation is one EditPropsDataCommand on the
editor's undo stack. Q / E turn the selected object by 15 deg; the inspector edits its exact values.
"""
import copy

import numpy as np

from src.core.commands import EditPropsDataCommand

TOOLS = ["Place Object", "Select / Move"]
PROP_COLOR = (0.37, 0.82, 0.75, 1.0)
SELECTED_COLOR = (1.0, 0.2, 0.9, 1.0)
TURN_STEP = 15.0


class PropEditController:
    def __init__(self, undo_stack, on_changed, on_selection=None):
        self.undo_stack = undo_stack
        self.on_changed = on_changed
        self.on_selection = on_selection      # called when the selected object changes (inspector panel)
        self.entity = None
        self.tool = TOOLS[0]
        self.selected = None          # index into manual["props"]
        self._drag_old = None
        self._drag_data = None
        self._moved = False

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

    # --- Edits of the selected object (inspector) ----------------------------------------

    def set_selected_value(self, key, value):
        """Change one field ("asset", "yaw", "scale", "z_offset") of the selected object."""
        prop = self.selected_prop()
        if prop is None or prop.get(key) == value:
            return
        data = copy.deepcopy(self.entity.manual)
        data["props"][self.selected][key] = value
        label = {"asset": "Asset", "yaw": "Yaw", "scale": "Scale", "z_offset": "Height Offset"}.get(key, key)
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
            asset = str(self.entity.get_property("Asset")).strip()
            data = copy.deepcopy(self.entity.manual)
            data["props"].append({"asset": asset, "pos": xz, "yaw": 0.0, "scale": 1.0, "z_offset": 0.0})
            self._commit(data, "Place Prop")
            self._select(len(data["props"]) - 1)
        else:
            self._select(self.hit_test(xz, radius))
            self.on_changed()

    def begin_drag(self, xz, radius):
        if not self.active:
            return False
        hit = self.hit_test(xz, max(radius, 3.0))
        if hit is None:
            return False
        self._select(hit)
        self._drag_old = copy.deepcopy(self.entity.manual)
        self._drag_data = copy.deepcopy(self.entity.manual)
        self._moved = False
        return True

    def drag(self, xz):
        if self._drag_data is None or self.selected is None:
            return
        self._drag_data["props"][self.selected]["pos"] = [float(xz[0]), float(xz[1])]
        self._moved = True
        self.on_changed()

    def end_drag(self):
        if self._drag_data is None:
            return
        new, old = self._drag_data, self._drag_old
        self._drag_data = self._drag_old = None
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
        handles, lines = [], []
        placed = {}
        lots = getattr(self.entity, "lots", None)
        if self._drag_data is None and lots is not None and len(lots) == len(self.data()["props"]):
            placed = {i: lot.yaw for i, lot in enumerate(lots.lots)}
        for i, prop in enumerate(self.data()["props"]):
            x, z = prop["pos"]
            y = float(height_fn(np.array([x]), np.array([z]))[0]) + 1.5
            sel = self.selected == i
            handles.append((SELECTED_COLOR if sel else PROP_COLOR, (x, y, z), 16 if sel else 12))
            yaw = placed.get(i, np.radians(prop.get("yaw", 0.0)))
            front = np.array([-np.sin(yaw), np.cos(yaw)])       # lot +y in world x/z (facing_yaw inverse)
            tip = np.array([x, z]) + front * 4.0
            lines.append(((1.0, 1.0, 1.0, 0.8), np.array([[x, y, z], [tip[0], y, tip[1]]])))
        return handles, lines
