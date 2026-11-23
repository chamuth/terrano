"""Interactive editing of a RoadNetworkEntity's hand-placed roads and destinations.

The viewport forwards terrain-picked events here (see TerrainViewport.road_edit):
  click(xz, button, radius)   button 1 = left, 2 = right
  begin_drag(xz, radius) -> bool (True if a handle was grabbed), drag(xz), end_drag()
  double_click(), key(name) -> bool

Every finished operation is one EditRoadDataCommand on the editor's undo stack.
"""
import copy

import numpy as np

from src.core.commands import EditRoadDataCommand
from src.core.roads import CLASS_COLORS

TOOLS = ["Draw Road", "Place Destination", "Select / Move"]
SELECTED_COLOR = (1.0, 0.2, 0.9, 1.0)


class RoadEditController:
    def __init__(self, undo_stack, on_changed):
        self.undo_stack = undo_stack
        self.on_changed = on_changed  # called after any edit-state change (redraw overlay)
        self.entity = None
        self.tool = TOOLS[0]
        self.road_class = "A"
        self.active_road = None      # index into manual["roads"] being drawn
        self.selected = None         # ("point", road_i, point_j) | ("dest", i)
        self._drag_old = None
        self._drag_data = None

    # --- Lifecycle -----------------------------------------------------------

    def attach(self, entity):
        self.entity = entity
        self.active_road = None
        self.selected = None
        self.on_changed()

    def detach(self):
        self.finish_road()
        self.entity = None
        self.selected = None
        self.on_changed()

    @property
    def active(self):
        return self.entity is not None

    def set_tool(self, tool):
        if tool != TOOLS[0]:
            self.finish_road()
        self.tool = tool
        self.on_changed()

    def set_class(self, cls):
        self.road_class = cls

    # --- Data helpers ----------------------------------------------------------

    def data(self):
        """Current manual data (the in-progress copy while dragging)."""
        if self._drag_data is not None:
            return self._drag_data
        return self.entity.manual if self.entity else {"roads": [], "destinations": []}

    def _commit(self, new_data, text):
        old = self.entity.get_extra_data()
        self.undo_stack.push(EditRoadDataCommand(self.entity, old, new_data, text))
        self.on_changed()

    def _valid_active(self):
        roads = self.data()["roads"]
        if self.active_road is not None and self.active_road >= len(roads):
            self.active_road = None  # undone away
        return self.active_road

    def hit_test(self, xz, radius):
        """Nearest control point or destination within radius, as a selection tuple."""
        best, best_d = None, radius
        p = np.asarray(xz, dtype=np.float64)
        data = self.data()
        for i, road in enumerate(data["roads"]):
            for j, q in enumerate(road["points"]):
                d = float(np.hypot(*(p - q)))
                if d <= best_d:
                    best, best_d = ("point", i, j), d
        for i, dest in enumerate(data["destinations"]):
            d = float(np.hypot(*(p - dest["pos"])))
            if d <= best_d:
                best, best_d = ("dest", i), d
        return best

    # --- Events ------------------------------------------------------------------

    def click(self, xz, button, radius):
        if not self.active:
            return
        if button == 2:
            self.finish_road()
            return
        if xz is None:
            return
        xz = [float(xz[0]), float(xz[1])]
        data = copy.deepcopy(self.entity.manual)
        if self.tool == TOOLS[0]:
            i = self._valid_active()
            if i is None:
                data["roads"].append({"cls": self.road_class, "points": [xz]})
                self.active_road = len(data["roads"]) - 1
                self._commit(data, f"Start {self.road_class} Road")
            else:
                data["roads"][i]["points"].append(xz)
                self._commit(data, "Add Road Point")
        elif self.tool == TOOLS[1]:
            data["destinations"].append({"cls": self.road_class, "pos": xz})
            self._commit(data, f"Add {self.road_class} Destination")
        else:
            self.selected = self.hit_test(xz, radius)
            self.on_changed()

    def begin_drag(self, xz, radius):
        if not self.active:
            return False
        hit = self.hit_test(xz, radius)
        if hit is None:
            return False
        self.selected = hit
        self._drag_old = copy.deepcopy(self.entity.manual)
        self._drag_data = copy.deepcopy(self.entity.manual)
        self._moved = False
        return True

    def drag(self, xz):
        if self._drag_data is None or self.selected is None:
            return
        xz = [float(xz[0]), float(xz[1])]
        if self.selected[0] == "point":
            _, i, j = self.selected
            self._drag_data["roads"][i]["points"][j] = xz
        else:
            self._drag_data["destinations"][self.selected[1]]["pos"] = xz
        self._moved = True
        self.on_changed()  # live handle feedback; terrain regenerates on release

    def end_drag(self):
        if self._drag_data is None:
            return
        new, old = self._drag_data, self._drag_old
        self._drag_data = self._drag_old = None
        if self._moved:
            self.undo_stack.push(EditRoadDataCommand(self.entity, old, new, "Move Road Point"))
        self.on_changed()

    def double_click(self):
        self.finish_road()

    def key(self, name):
        if not self.active:
            return False
        if name in ("Enter", "Return", "Escape"):
            self.finish_road()
            return True
        if name in ("Delete",):
            self.delete_selected()
            return True
        if name == "Backspace":
            i = self._valid_active()
            if i is not None:
                data = copy.deepcopy(self.entity.manual)
                data["roads"][i]["points"].pop()
                if not data["roads"][i]["points"]:
                    data["roads"].pop(i)
                    self.active_road = None
                self._commit(data, "Remove Road Point")
            return True
        return False

    # --- Commands ------------------------------------------------------------------

    def finish_road(self):
        i = self._valid_active()
        self.active_road = None
        if i is not None and len(self.entity.manual["roads"][i]["points"]) < 2:
            data = copy.deepcopy(self.entity.manual)
            data["roads"].pop(i)
            self._commit(data, "Discard Road")
        else:
            self.on_changed()

    def delete_selected(self):
        if self.selected is None:
            return
        data = copy.deepcopy(self.entity.manual)
        if self.selected[0] == "point":
            _, i, j = self.selected
            if i < len(data["roads"]) and j < len(data["roads"][i]["points"]):
                data["roads"][i]["points"].pop(j)
                if len(data["roads"][i]["points"]) < 2:
                    data["roads"].pop(i)
                    if self.active_road == i:
                        self.active_road = None
        elif self.selected[1] < len(data["destinations"]):
            data["destinations"].pop(self.selected[1])
        self.selected = None
        self._commit(data, "Delete")

    def clear_all(self):
        self.active_road = None
        self.selected = None
        self._commit({"roads": [], "destinations": []}, "Clear Manual Roads")

    # --- Overlay ---------------------------------------------------------------------

    def overlay(self, height_fn):
        """(handles, handle_lines) for TerrainViewport.set_road_overlay."""
        if not self.active:
            return [], []
        data = self.data()
        handles, lines = [], []
        for i, road in enumerate(data["roads"]):
            pts = np.asarray(road["points"], dtype=np.float64).reshape(-1, 2)
            if len(pts) == 0:
                continue
            y = height_fn(pts[:, 0], pts[:, 1]) + 1.5
            xyz = np.column_stack([pts[:, 0], y, pts[:, 1]])
            color = CLASS_COLORS[road["cls"]]
            lines.append(((1.0, 1.0, 1.0, 0.6), xyz))
            for j, p in enumerate(xyz):
                sel = self.selected == ("point", i, j)
                size = 15 if sel else (12 if i == self.active_road else 9)
                handles.append((SELECTED_COLOR if sel else color, tuple(p), size))
        for i, dest in enumerate(data["destinations"]):
            x, z = dest["pos"]
            y = float(height_fn(np.array([x]), np.array([z]))[0]) + 2.0
            sel = self.selected == ("dest", i)
            handles.append((SELECTED_COLOR if sel else CLASS_COLORS[dest["cls"]], (x, y, z), 16 if sel else 13))
        return handles, lines
