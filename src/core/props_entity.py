"""PropsEntity: hand-placed objects (signs, flags, camp sites...) at exact spots on the terrain."""
import copy
import json

import numpy as np

from src.core.backend import to_cpu, to_device
from src.core.scene import Entity, EntityType
from src.core.buildings import BuildingParams, Lot, LotSet, facing_yaw

LEVEL_MODES = ["Off", "Lot Templates", "All"]
DEFAULT_ASSET = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_warn_bend_l.dae"


def _bilinear(hm, size, x, z):
    n = hm.shape[0]
    px = (np.array([x, z]) + size / 2.0) / size * (n - 1)
    c = np.clip(px, 0.0, n - 1.000001)
    i = np.floor(c).astype(int)
    f = c - i
    h = hm[i[1]:i[1] + 2, i[0]:i[0] + 2].astype(np.float64)
    if h.shape != (2, 2):
        return float(hm[i[1], i[0]])
    return float((h[0, 0] * (1 - f[0]) + h[0, 1] * f[0]) * (1 - f[1]) + (h[1, 0] * (1 - f[0]) + h[1, 1] * f[0]) * f[1])


class PropsEntity(Entity):
    """
    Pipeline node (place it after the Road Networks, before Foliage): objects placed by hand at exact
    spots, each a shape (.dae), a prefab, a lot template (several objects with a pad) or a forest item.
    Placements live in `manual["props"]` ([{"asset", "pos": [x, z], "yaw" (deg), "scale", "z_offset"}],
    edited with PropEditController). Results: `lots` (LotSet, zone "prop"), exported and previewed like
    the Buildings node's lots. With `Face Nearest Road`, an object's front (+y, a template's street side)
    turns towards the closest road within `Face Road Within` m before its own yaw is added, so signs keep
    facing the road when the layout changes. `Level Ground` grades a flat pad under lot templates (or
    every object); `Clear Foliage` makes the pads Keep Out areas for later nodes.
    """
    EXPORT_STEM = "prop"

    def __init__(self, name="Props"):
        super().__init__(name, entity_type=EntityType.PROPS)
        if name in ("Props", "New Props"):
            self.set_name_automatic("Props")
        d = BuildingParams()
        g = "Placement"
        # The asset new placements use (each placed object keeps its own; edit it on the selected object)
        self.define_property("Asset", str, DEFAULT_ASSET, group=g, affects_output=False,
                             resource="lot|prefab|shape|forest_item")
        self.define_property("Face Nearest Road", bool, True, group=g)
        self.define_property("Face Road Within", float, 40.0, 0.0, 1000.0, group=g)
        g = "Ground"
        self.define_property("Level Ground", str, "Lot Templates", options=LEVEL_MODES, group=g)
        self.define_property("Max Pad Cut/Fill", float, d.max_pad, 0.2, 30.0, group=g)
        self.define_property("Pad Fill Slope", float, d.fill_slope, 0.1, 3.0, group=g)
        self.define_property("Pad Cut Slope", float, d.cut_slope, 0.1, 5.0, group=g)
        # Margin around single shapes / prefabs (lot templates bring their own pad margin)
        self.define_property("Pad Margin", float, 0.5, 0.0, 50.0, group=g)
        # Later Foliage, Roadside and Ground Cover decals keep off the pads (like Keep Out areas)
        self.define_property("Clear Foliage", bool, True, group=g)
        g = "Export"
        # Terrain material painted on every pad ("" = a lot template's own pad material, none for shapes)
        self.define_property("Pad Material", str, "", group=g, affects_output=False, resource="terrain_material")
        self.define_property("Expand Prefabs", bool, False, group=g, affects_output=False)

        self.manual = {"props": []}
        self.lots = LotSet()
        self.levelled = []          # indices into lots.lots graded into the terrain
        self.prop_lots = []         # per manual["props"] entry: its index in lots.lots (None: unknown asset)
        self.warnings = []
        self.terrain_size = 1000.0
        self.signature = ""

    # --- Hand-placed data ---------------------------------------------------------------

    def get_extra_data(self):
        return copy.deepcopy(self.manual) if self.manual["props"] else None

    def set_extra_data(self, data):
        self.set_manual_data(data)

    def set_manual_data(self, data):
        props = []
        for p in (data or {}).get("props", []):
            props.append({"asset": str(p.get("asset", "")), "pos": [float(v) for v in p["pos"]],
                          "yaw": float(p.get("yaw", 0.0)), "scale": float(p.get("scale", 1.0)),
                          "z_offset": float(p.get("z_offset", 0.0))})
        self.manual = {"props": props}
        self.invalidate()

    # --- Processing ---------------------------------------------------------------------

    def params(self):
        g = self.get_property
        return BuildingParams(max_pad=float(g("Max Pad Cut/Fill")), fill_slope=float(g("Pad Fill Slope")),
                              cut_slope=float(g("Pad Cut Slope")))

    def cache_inputs(self):
        from src.assets import active
        # Pad Material is export-only but lands in the lots (layer map paint): key on it here
        return (active.generation, str(self.get_property("Pad Material")))

    def process(self, input_heightmap, mask=None, terrain_size=1000.0, input_version=None,
                mask_version=None, cancel=None):
        """
        Like any node, but when no pad is levelled the heightmap is unchanged, so its version passes
        through (like Foliage): moving or turning an object then re-runs nothing downstream except the
        nodes that read the lots themselves (Keep Out, the Lot Pads mask: keyed on `signature`).
        """
        out, version = super().process(input_heightmap, mask, terrain_size, input_version, mask_version, cancel)
        if self.get_property("Enabled") and not self.levelled and not self._children:
            return input_heightmap, input_version
        return out, version

    def graded_lots(self):
        return [self.lots.lots[i] for i in self.levelled if i < len(self.lots.lots)]

    def footprint_field(self, n, size=None):
        return self.lots.footprint_field(n, size if size is not None else self.terrain_size)

    def on_process(self, heightmap, mask, terrain_size):
        from src.assets import active
        from src.core.buildings import _Planner
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        size = float(terrain_size)
        catalog = active.get_catalog()
        planner = _Planner(hm, size, self.params(), self.preceding(EntityType.ROAD), catalog=catalog)
        lots, levelled, warnings, self.prop_lots = self.plan(planner, hm, size, catalog, mapping=True)
        if levelled:
            heightmap[:] = to_device(planner.grade([lots[i] for i in levelled]))
        self.lots, self.levelled, self.warnings = LotSet(lots), levelled, warnings
        self.terrain_size = size
        self.signature = str(hash(json.dumps(self.lots.to_dict(), sort_keys=True)))

    def plan(self, planner, hm, size, catalog=None, mapping=False):
        """([Lot], [indices to level], [warnings]) for the hand-placed objects (+ the prop -> lot index
        list with mapping=True)."""
        from src.settlements.lots import resolve_lot, footprint
        g = self.get_property
        mode = str(g("Level Ground"))
        face = bool(g("Face Nearest Road"))
        reach = float(g("Face Road Within"))
        pad_mat = str(g("Pad Material")).strip()
        lots, levelled, unknown, prop_lots = [], [], [], []
        for p in self.manual["props"]:
            ref = p["asset"].strip()
            t = resolve_lot(ref, catalog, 0.0, forest_items=True) if ref else None
            if t is None:
                unknown.append(ref or "(empty)")
                prop_lots.append(None)
                continue
            prop_lots.append(len(lots))
            s = max(float(p.get("scale", 1.0)), 1e-3)
            rect = tuple(float(v) * s for v in footprint(t, catalog))
            origin = np.asarray(p["pos"], np.float64)
            yaw = np.radians(float(p.get("yaw", 0.0)))
            if face and reach > 0 and planner.roads:
                best = None
                for road in planner.roads:
                    d = np.hypot(*(road.pts - origin).T)
                    k = int(np.argmin(d))
                    if d[k] <= reach and d[k] > 1e-6 and (best is None or d[k] < best[0]):
                        best = (d[k], road.pts[k])
                if best is not None:
                    yaw += facing_yaw(best[1] - origin)
            template = bool(t.source) or len(t.objects) > 1
            margin = t.pad_margin if template else float(g("Pad Margin"))
            level = mode == "All" or (mode == "Lot Templates" and template)
            if level:
                pix = planner._pixels(origin, yaw, rect, margin)
                ground = hm[pix[0], pix[1]] if pix is not None and pix[0].size else None
                z = float(np.median(ground)) if ground is not None else _bilinear(hm, size, *origin)
            else:
                z = _bilinear(hm, size, *origin)
            material = pad_mat or (t.terrain_material if template else "")
            if level:
                levelled.append(len(lots))
            lots.append(Lot(ref, origin, float(yaw), z, rect, margin, zone="prop", terrain_material=material,
                            scale=s, z_offset=float(p.get("z_offset", 0.0))))
        warnings = [f"{self.name}: unknown assets (not a shape, prefab, lot template or forest item): "
                    + ", ".join(sorted(set(unknown)))] if unknown else []
        if mapping:
            return lots, levelled, warnings, prop_lots
        return lots, levelled, warnings
