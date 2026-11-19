"""Interactive placement of a SettlementEntity's hand-placed sites.

Same event interface as RoadEditController (the viewport forwards terrain-picked events through
TerrainViewport.road_edit): click, begin_drag / drag / end_drag, double_click, key, overlay.
Every finished operation is one EditSettlementDataCommand on the editor's undo stack.
"""
import copy

import numpy as np

from src.core.commands import EditSettlementDataCommand

TOOLS = ["Place Site", "Select / Move"]
SITE_COLOR = (0.88, 0.48, 0.37, 1.0)
SELECTED_COLOR = (1.0, 0.2, 0.9, 1.0)


class SiteEditController:
    def __init__(self, undo_stack, on_changed):
        self.undo_stack = undo_stack
        self.on_changed = on_changed
        self.entity = None
        self.tool = TOOLS[0]
        self.selected = None          # index into manual["sites"]
        self._drag_old = None
        self._drag_data = None
        self._moved = False

    # --- Lifecycle -----------------------------------------------------------

    def attach(self, entity):
        self.entity = entity
        self.selected = None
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

    def data(self):
        if self._drag_data is not None:
            return self._drag_data
        return self.entity.manual if self.entity else {"sites": []}

    def _commit(self, new_data, text):
        old = copy.deepcopy(self.entity.manual)
        self.undo_stack.push(EditSettlementDataCommand(self.entity, old, new_data, text))
        self.on_changed()

    def hit_test(self, xz, radius):
        best, best_d = None, radius
        p = np.asarray(xz, dtype=np.float64)
        for i, site in enumerate(self.data()["sites"]):
            d = float(np.hypot(*(p - site["pos"])))
            if d <= best_d:
                best, best_d = i, d
        return best

    # --- Events ------------------------------------------------------------------

    def click(self, xz, button, radius):
        if not self.active or xz is None or button != 1:
            return
        xz = [float(xz[0]), float(xz[1])]
        if self.tool == TOOLS[0]:
            data = copy.deepcopy(self.entity.manual)
            data["sites"].append({"pos": xz})
            self.selected = len(data["sites"]) - 1
            self._commit(data, f"Place {self.entity.get_property('Type')}")
        else:
            self.selected = self.hit_test(xz, radius)
            self.on_changed()

    def begin_drag(self, xz, radius):
        if not self.active:
            return False
        hit = self.hit_test(xz, max(radius, 10.0))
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
        self._drag_data["sites"][self.selected]["pos"] = [float(xz[0]), float(xz[1])]
        self._moved = True
        self.on_changed()

    def end_drag(self):
        if self._drag_data is None:
            return
        new, old = self._drag_data, self._drag_old
        self._drag_data = self._drag_old = None
        if self._moved:
            self.undo_stack.push(EditSettlementDataCommand(self.entity, old, new, "Move Site"))
        self.on_changed()

    def double_click(self):
        pass

    def key(self, name):
        if not self.active:
            return False
        if name == "Delete":
            self.delete_selected()
            return True
        return False

    def finish_road(self):          # the inspector's shared controls may call it
        pass

    def delete_selected(self):
        sites = self.entity.manual["sites"] if self.entity else []
        if self.selected is None or self.selected >= len(sites):
            return
        data = copy.deepcopy(self.entity.manual)
        data["sites"].pop(self.selected)
        self.selected = None
        self._commit(data, "Delete Site")

    def clear_all(self):
        self.selected = None
        self._commit({"sites": []}, "Clear Hand-placed Sites")

    # --- Overlay ---------------------------------------------------------------------

    def overlay(self, height_fn):
        """(handles, handle_lines) for TerrainViewport.set_road_overlay: a handle and the footprint
        circle (the node's Radius, or the site's own) per hand-placed site."""
        if not self.active:
            return [], []
        handles, lines = [], []
        default_r = float(self.entity.get_property("Radius"))
        ang = np.linspace(0.0, 2.0 * np.pi, 49)
        for i, site in enumerate(self.data()["sites"]):
            x, z = site["pos"]
            y = float(height_fn(np.array([x]), np.array([z]))[0]) + 2.0
            sel = self.selected == i
            handles.append((SELECTED_COLOR if sel else SITE_COLOR, (x, y, z), 18 if sel else 14))
            r = float(site.get("radius") or default_r)
            cx, cz = x + r * np.cos(ang), z + r * np.sin(ang)
            lines.append(((1.0, 1.0, 1.0, 0.6), np.column_stack([cx, height_fn(cx, cz) + 1.5, cz])))
        return handles, lines
