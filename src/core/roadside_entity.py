"""RoadsideEntity: guardrails, poles, signs and lamps along the roads of earlier Road Networks."""
import numpy as np

from src.core.backend import to_cpu
from src.core.scene import Entity, EntityType, ProcessCancelled
from src.core.roadside import CATEGORIES, RoadsideParams, RoadsideSet, place_roadside

# Defaults: game-wide shapes (common content, available in every level); the lamp is a forest item from
# the official east_coast_usa level (a new level copies its datablock).
GUARDRAIL_SHAPE = "/art/shapes/objects/italy_guardrails_highway_bridge_heavy.dae"
POLE_SHAPE = "/assets/meshes/props/assembly_kit/ak_wood_pole_old_001/ak_root_wood_pole_old_001.dae"
BEND_LEFT_SHAPE = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_warn_bend_l.dae"
BEND_RIGHT_SHAPE = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_warn_bend_r.dae"
HIGHWAY_RAIL_SHAPE = "/art/shapes/objects/italy_guardrails_basic.dae"
NARROWS_SHAPE = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_warn_road_narrows.dae"
JUNCTION_LEFT_SHAPE = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_junction_left.dae"
JUNCTION_RIGHT_SHAPE = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_junction_right.dae"
ROUNDABOUT_SHAPE = "/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_roundabout.dae"
MEDIAN_SHAPE = "/art/shapes/objects/jerseybarrier_3m.dae"

# prefix, enabled, classes, numeric fields {attr: (label, default, min, max)}, object slots [(label, default)]
SPEC = {
    "Guardrails": ("Guardrail", True, "A,B", {
        "offset": ("Offset", 0.3, 0.0, 20.0),
        "segment_length": ("Segment Length", 3.25, 0.5, 50.0),
        "min_drop": ("Min Drop", 2.0, 0.1, 100.0),
        "curve_radius": ("Curve Radius", 80.0, 5.0, 2000.0),
        "min_run": ("Min Run", 20.0, 0.0, 1000.0),
    }, [("Object", GUARDRAIL_SHAPE), ("End Object", "")]),
    "Poles": ("Pole", True, "A,B", {
        "spacing": ("Spacing", 33.0, 0.0, 500.0),
        "offset": ("Offset", 3.0, 0.0, 50.0),
    }, [("Object", POLE_SHAPE)]),
    "Curve Signs": ("Curve Sign", True, "A,B", {
        "curve_radius": ("Warn Radius", 60.0, 5.0, 2000.0),
        "advance": ("Advance", 40.0, 5.0, 500.0),
        "offset": ("Offset", 1.0, 0.0, 20.0),
    }, [("Left Object", BEND_LEFT_SHAPE), ("Right Object", BEND_RIGHT_SHAPE)]),
    "Speed Signs": ("Speed Sign", False, "A,B", {
        "repeat": ("Repeat", 1000.0, 100.0, 20000.0),
        "offset": ("Offset", 1.0, 0.0, 20.0),
    }, [("A Object", ""), ("B Object", ""), ("C Object", ""), ("A+ Object", "")]),
    "Junction Lamps": ("Lamp", True, "A,B", {
        "count": ("Per Junction", 2, 0, 10),
        "spacing": ("Spacing", 0.0, 0.0, 500.0),
        "offset": ("Offset", 1.5, 0.0, 20.0),
    }, [("Object", "eca_lamppost")]),
    "Delineators": ("Delineator", False, "A,B", {
        "spacing": ("Spacing", 50.0, 0.0, 500.0),
        "offset": ("Offset", 0.5, 0.0, 20.0),
    }, [("Object", "")]),
    # Divided roads (A+): continuous crash barriers on both outer edges and along their ramps, as Road
    # Architect's highway profile (italy_guardrails_basic chained on every edge)
    "Highway Barriers": ("Highway Barrier", True, "A+", {
        "offset": ("Offset", 0.5, -2.0, 20.0),
        "segment_length": ("Segment Length", 3.0, 0.5, 50.0),
    }, [("Object", HIGHWAY_RAIL_SHAPE), ("End Object", "")]),
    # ... and down the middle of the median (jerseybarrier_3m lies along its Y axis: Yaw Offset 90)
    "Median Barrier": ("Median Barrier", True, "A+", {
        "segment_length": ("Segment Length", 3.0, 0.5, 50.0),
        "min_drop": ("Min Median", 0.5, 0.0, 40.0),
    }, [("Object", MEDIAN_SHAPE), ("End Object", "")]),
    # Where a wider road carries on as a narrower one (A+ -> A, A -> B): a warning before the taper
    "Narrowing Signs": ("Narrowing Sign", True, "A+,A,B", {
        "advance": ("Advance", 100.0, 5.0, 1000.0),
        "offset": ("Offset", 1.0, 0.0, 20.0),
    }, [("Object", NARROWS_SHAPE)]),
    # Warnings on main roads before side roads join them, give-way signs at the side roads' mouths, a
    # roundabout sign on each approach (Road Architect's junction signs)
    "Junction Signs": ("Junction Sign", True, "A", {
        "advance": ("Advance", 60.0, 5.0, 500.0),
        "offset": ("Offset", 1.0, 0.0, 20.0),
    }, [("Left Object", JUNCTION_LEFT_SHAPE), ("Right Object", JUNCTION_RIGHT_SHAPE), ("Give-way Object", ""),
        ("Roundabout Object", ROUNDABOUT_SHAPE)]),
}

# Yaw Offset defaults that differ from 0 (models whose length runs along their Y axis)
YAW_DEFAULTS = {"Median Barrier": 90.0}


def _parse_classes(text):
    from src.core.roads import parse_classes
    return parse_classes(text)


class RoadsideEntity(Entity):
    """
    Leaf pipeline node. Passes the heightmap through unchanged (same version) and stores
    the placed objects as `roadside` (RoadsideSet) for the overlay and exporters. It dresses
    the roads of Road Network nodes earlier in the stack (place it after them, and after
    Water). Object names, scale and yaw/height offsets are export-only.

    An object string containing "/" (a .dae path) is exported as a TSStatic; a plain name
    is a forest item type (forest/<type>.forest4.json).
    """

    def __init__(self, name="Roadside"):
        super().__init__(name, entity_type=EntityType.ROADSIDE)
        if name in ("Roadside", "New Roadside"):
            self.set_name_automatic("Roadside")

        self.define_property("Seed", int, 1, 0, 99999, group="General")

        # Keep the placement as it is (also when roads or terrain change) and save it with the project

        self.define_property("Lock Placement", bool, False, group="General")
        for cat in CATEGORIES:
            prefix, enabled, classes, fields, slots = SPEC[cat]
            self.define_property(f"{cat} Enabled", bool, enabled, group=cat)
            self.define_property(f"{prefix} Classes", str, classes, group=cat)
            for attr, (label, default, lo, hi) in fields.items():
                dtype = int if isinstance(default, int) else float
                self.define_property(f"{prefix} {label}", dtype, default, lo, hi, group=cat)
            for label, default in slots:
                self.define_property(f"{prefix} {label}", str, default, group=cat, affects_output=False,
                                     resource="shape|forest_item")
            self.define_property(f"{prefix} Scale", float, 1.0, 0.05, 20.0, group=cat, affects_output=False)
            self.define_property(f"{prefix} Yaw Offset", float, YAW_DEFAULTS.get(cat, 0.0), -360.0, 360.0,
                                 group=cat, affects_output=False)
            self.define_property(f"{prefix} Height Offset", float, 0.0, -10.0, 10.0, group=cat,
                                 affects_output=False)

        self.roadside = RoadsideSet()
        self.terrain_size = 1000.0
        self._placement_key = None
        self._has_placement = False   # a placement exists (computed or loaded), kept while locked

    # --- Parameters -------------------------------------------------------

    def category_params(self):
        out = {}
        for cat in CATEGORIES:
            prefix, _e, _c, fields, _s = SPEC[cat]
            kw = {attr: self.get_property(f"{prefix} {label}") for attr, (label, *_r) in fields.items()}
            out[cat] = RoadsideParams(name=cat, enabled=bool(self.get_property(f"{cat} Enabled")),
                                      classes=_parse_classes(self.get_property(f"{prefix} Classes")), **kw)
        return out

    def export_settings(self, cat):
        """(object strings per slot, scale, yaw offset in radians, height offset) for a category."""
        prefix, _e, _c, _f, slots = SPEC[cat]
        g = self.get_property
        return ([str(g(f"{prefix} {label}")).strip() for label, _d in slots], float(g(f"{prefix} Scale")),
                np.radians(float(g(f"{prefix} Yaw Offset"))), float(g(f"{prefix} Height Offset")))

    # --- Pipeline ---------------------------------------------------------

    def process(self, input_heightmap, mask=None, terrain_size=1000.0, input_version=None,
                mask_version=None, cancel=None):
        if cancel is not None and cancel():
            raise ProcessCancelled()
        if not self.get_property("Enabled") or input_heightmap is None:
            return input_heightmap, input_version

        epoch = self._dirty_epoch
        if self.get_property("Lock Placement") and self._has_placement:
            self._set_clean(epoch)
            return input_heightmap, input_version
        from src.core.foliage import keep_out_signature
        roads = self.preceding(EntityType.ROAD)
        key = (input_version, mask_version, self._revision, float(terrain_size), tuple(input_heightmap.shape),
               tuple((r.id, r._revision) for r in roads), keep_out_signature(self))
        cacheable = input_version is not None and (mask is None or mask_version is not None)
        if not (cacheable and self._placement_key == key):
            self._cancel = cancel
            try:
                self._place(input_heightmap, mask, terrain_size, roads)
            finally:
                self._cancel = None
            self._placement_key = key if cacheable else None
        self._set_clean(epoch)
        return input_heightmap, input_version

    def _place(self, heightmap, mask, terrain_size, roads):
        from src.core.ground_cover import road_distance_field
        from src.core.water import merge_water
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        mask_cpu = None if mask is None else np.asarray(to_cpu(mask), dtype=np.float32)
        n = hm.shape[0]
        _level, wet = merge_water(self.preceding(EntityType.WATER), min(n, 1024))
        dist = road_distance_field(roads, n, terrain_size)
        from src.core.foliage import keep_out_field
        keep_out, _sig = keep_out_field(self, n)
        if keep_out is not None:
            mask_cpu = (1.0 - keep_out) if mask_cpu is None else mask_cpu * (1.0 - keep_out)
        self.check_cancelled()
        self.roadside = place_roadside(hm, terrain_size, roads, self.category_params(),
                                       seed=int(self.get_property("Seed")), mask=mask_cpu, wet=wet,
                                       road_distance=dist)
        self.terrain_size = float(terrain_size)
        self._has_placement = True

    # --- Locked placement, saved with the project -----------------------------

    def _data_path(self, project_path):
        import os
        return os.path.join(project_path, "roadside", f"roadside_{self.id}.npz")

    def save_data(self, project_path):
        import os
        from dataclasses import fields
        path = self._data_path(project_path)
        if not (self.get_property("Lock Placement") and self._has_placement):
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        arrays = {"terrain_size": np.array(self.terrain_size)}
        for cat, items in self.roadside.categories.items():
            for f in fields(items):
                v = getattr(items, f.name)
                if v is not None:
                    arrays[f"{cat}|{f.name}"] = np.asarray(v)
        np.savez_compressed(path, **arrays)

    def load_data(self, project_path):
        import os
        from src.core.roadside import RoadsideItems
        path = self._data_path(project_path)
        if not os.path.exists(path):
            return
        try:
            with np.load(path) as z:
                cats = {}
                for key in z.files:
                    if "|" in key:
                        cat, f = key.split("|", 1)
                        cats.setdefault(cat, {})[f] = z[key]
                self.roadside = RoadsideSet(categories={c: RoadsideItems(**cols) for c, cols in cats.items()},
                                           size=float(z["terrain_size"]))
                self.terrain_size = float(z["terrain_size"])
            self._has_placement = True
        except Exception as e:
            print(f"Failed to load the locked roadside placement: {e}")
