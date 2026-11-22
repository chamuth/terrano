"""GroundCoverEntity: paints terrain materials (grass types, forest floor, dirt, rock) by rules."""
import copy
import re

import numpy as np

from src.core.backend import to_cpu
from src.core.scene import Entity, EntityType, ProcessCancelled
from src.core.ground_cover import (MAX_LAYERS, UNPAINTED, CURVATURE_OPTIONS, FOREST_OPTIONS, WATER_OPTIONS,
                                   ASPECT_OPTIONS, EROSION_OPTIONS, GroundLayerParams, GroundFields,
                                   paint_ground_cover, layer_weight, layer_seed, road_distance_field,
                                   parse_color, preview_rgb)
from src.core.foliage import moisture_field, preceding_erosion_maps, with_erosion_flow

# Defaults are TerrainMaterials of official levels (the template level, then italy / west_coast_usa);
# a new level copies their definitions. BeamNG's GroundCover objects grow grass on these layers.
# `grass`: GroundCover presets of official levels ("<level>/<name>"); the export copies them and grows
# them on the layer's material.
# A new node has one layer (preset 0); each added layer takes the next preset.
LAYER_DEFAULTS = [
    dict(name="Grass", material="Grass", color="#5f6b3a",                                 # base
         grass="italy/small_grass_green_close, italy/small_grass_green_distant"),
    dict(name="Meadow", material="Grass2", color="#6d7841", coverage=40.0, noise=150.0,   # meadow variant
         grass="italy/long_grass_green_distant, italy/flowers"),
    dict(name="Dry Grass", material="Grass3", color="#9a8a58", moisture_max=0.3, coverage=45.0,  # dry patches
         noise=300.0, blend=0.7,
         grass="italy/small_grass_dry_close, italy/long_dry_grass_distant"),
    dict(name="Forest Floor", material="forest_floor", color="#4c4030", forest="Under Forest",
         grass="east_coast_usa/fern1, east_coast_usa/Forest_weed",
         decals="nat_decals_fallen_leaves_01_decal", decal_rate=25.0, decal_size=4.0),
    dict(name="Road Verges", material="dirt_grass", color="#7c6e50", road_max=4.0, grass="italy/weed_02"),
    dict(name="Mud", material="Mud", color="#463b2c", moisture_min=0.85, slope_max=8.0,
         curvature=CURVATURE_OPTIONS[1], decals="dirty_ground", decal_rate=20.0, decal_size=8.0),
    dict(name="Rocky Dirt", material="RockyDirt", color="#7a7264", slope_min=30.0, grass="italy/weed_03",
         decals="nat_decals_rocks_01_decal", decal_rate=10.0, decal_size=6.0),
    dict(name="Rock", material="rock", color="#6d6a65", slope_min=45.0),
]

# Per-layer properties: (key, type, default from the preset, min, max, extra define_property kwargs).
# Stored as "L<id> <key>"; the Inspector shows only <key>.
LAYER_FIELDS = [
    ("Enabled", bool, lambda d: True, None, None, {}),
    ("Material", str, lambda d: d["material"], None, None,
     dict(affects_output=False, resource="terrain_material")),
    ("Preview Color", str, lambda d: d["color"], None, None, dict(affects_output=False)),
    ("Grass", str, lambda d: d.get("grass", ""), None, None,
     dict(affects_output=False, resource="groundcover", multi=True)),
    ("Grass Density", float, lambda d: 1.0, 0.0, 4.0, dict(affects_output=False)),
    ("Coverage %", float, lambda d: d.get("coverage", 100.0), 0.0, 100.0, {}),
    ("Noise Scale", float, lambda d: d.get("noise", 100.0), 1.0, 5000.0, {}),
    ("Height Min %", float, lambda d: d.get("height_min", 0.0), 0.0, 100.0, {}),
    ("Height Max %", float, lambda d: d.get("height_max", 100.0), 0.0, 100.0, {}),
    ("Slope Min", float, lambda d: d.get("slope_min", 0.0), 0.0, 90.0, {}),
    ("Slope Max", float, lambda d: d.get("slope_max", 90.0), 0.0, 90.0, {}),
    ("Moisture Min", float, lambda d: d.get("moisture_min", 0.0), 0.0, 1.0, {}),
    ("Moisture Max", float, lambda d: d.get("moisture_max", 1.0), 0.0, 1.0, {}),
    ("Curvature", str, lambda d: d.get("curvature", "Any"), None, None, dict(options=CURVATURE_OPTIONS)),
    ("Forest", str, lambda d: d.get("forest", "Any"), None, None, dict(options=FOREST_OPTIONS)),
    ("Road Distance Min", float, lambda d: d.get("road_min", 0.0), 0.0, 500.0, {}),
    ("Road Distance Max", float, lambda d: d.get("road_max", 0.0), 0.0, 500.0, {}),
    ("Water", str, lambda d: d.get("water", "Any"), None, None, dict(options=WATER_OPTIONS)),
    ("Aspect", str, lambda d: d.get("aspect", "Any"), None, None, dict(options=ASPECT_OPTIONS)),
    ("Erosion Map", str, lambda d: "Any", None, None, dict(options=list(EROSION_OPTIONS))),
    ("Erosion Min", float, lambda d: 0.2, 0.0, 1.0, {}),
    ("Erosion Max", float, lambda d: 1.0, 0.0, 1.0, {}),
    ("Blend", float, lambda d: d.get("blend", 0.5), 0.0, 1.0, {}),
    # Export-only: DecalData scattered over the layer (src/exporters/ground_decals.py)
    ("Decals", str, lambda d: d.get("decals", ""), None, None,
     dict(affects_output=False, resource="decal", multi=True)),
    ("Decals /ha", float, lambda d: d.get("decal_rate", 0.0), 0.0, 1000.0, dict(affects_output=False)),
    ("Decal Size", float, lambda d: d.get("decal_size", 4.0), 0.2, 50.0, dict(affects_output=False)),
]
LAYER_RANGES = [("Height %", "Height Min %", "Height Max %"), ("Slope", "Slope Min", "Slope Max"),
                ("Moisture", "Moisture Min", "Moisture Max"),
                ("Road Distance", "Road Distance Min", "Road Distance Max"),
                ("Erosion", "Erosion Min", "Erosion Max")]
LAYER_GROUP_PREFIX = "Layer: "
PREVIEW_MODES = ("Painted", "Weight")
_LAYER_KEY = re.compile(r"^L(\d+) (.+)$")


class GroundCoverEntity(Entity):
    """
    Leaf pipeline node. Passes the heightmap through unchanged (same version) and stores the
    painted material index map as `index_map` (uint8, UNPAINTED = no layer) for the preview
    and exporters. Under a Mask, it only paints inside the mask (soft edges dithered).
    Forest filters use Foliage nodes earlier in the stack; road filters use earlier Road Networks.

    Layers are a list (`layers`, bottom to top = paint order) of {"id", "name", "preset"}. Each
    layer's settings are ordinary properties "L<id> <key>" (LAYER_FIELDS), so undo, presets and the
    Inspector work as for any property; the list itself is extra data. A layer's noise comes from
    its id, so moving it doesn't reshuffle it. The underwater bed comes after the layers
    (index `bed_index`).
    """

    def __init__(self, name="Ground Cover"):
        super().__init__(name, entity_type=EntityType.GROUND_COVER)
        if name in ("Ground Cover", "New Ground Cover"):
            self.set_name_automatic("Ground Cover")

        self.define_property("Seed", int, 1, 0, 99999, group="General")
        self.define_property("Shore Width", float, 8.0, 0.5, 200.0, group="General")
        self.define_property("Sun Azimuth", float, 200.0, 0.0, 360.0, group="General")

        # Lake and river beds: painted over every layer under water, so the grass of the layers
        # (BeamNG grows it per terrain material, water or not) doesn't stand in the water.
        g = "Underwater"
        self.define_property("Underwater Bed", bool, True, group=g)
        self.define_property("Underwater Material", str, "Mud", group=g, affects_output=False,
                             resource="terrain_material")
        self.define_property("Underwater Preview Color", str, "#4f4a3c", group=g, affects_output=False)
        self.define_property("Underwater Margin", float, 1.0, 0.0, 20.0, group=g)
        self.define_property("Underwater Grass", str, "", group=g, affects_output=False,
                             resource="groundcover", multi=True)
        self.define_property("Underwater Grass Density", float, 1.0, 0.0, 4.0, group=g, affects_output=False)

        self.layers = []
        self.selected_layer = None   # UI only: the layer the Inspector shows
        self.add_layer(preset=0)

        self.index_map = None
        self.terrain_size = 1000.0
        self._paint_key = None
        self._moisture_cache = None
        self._fields = None          # (GroundFields, mask) of the last painting, for the layer weight view
        self._weight_cache = None

    # --- Layer list -------------------------------------------------------

    @property
    def bed_index(self):
        """Index of the underwater bed in layer_params() / index_map."""
        return len(self.layers)

    def layer_ids(self):
        return [l["id"] for l in self.layers]

    def layer_record(self, lid):
        return next((l for l in self.layers if l["id"] == lid), None)

    def layer_position(self, lid):
        return next((i for i, l in enumerate(self.layers) if l["id"] == lid), None)

    def layer_name(self, index):
        """Name of the layer at a layer_params() index."""
        return self.layers[index]["name"] if index < len(self.layers) else "Underwater"

    def layer_group(self, lid):
        rec = self.layer_record(lid)
        return LAYER_GROUP_PREFIX + rec["name"] if rec else None

    def layer_prop(self, lid, key):
        """Property name of a layer setting, e.g. layer_prop(3, "Coverage %") -> "L3 Coverage %"."""
        return f"L{lid} {key}"

    def _unique_name(self, name, skip=None):
        names = {l["name"] for l in self.layers if l["id"] != skip}
        base = (name or "").strip() or "Layer"
        out, k = base, 2
        while out in names:
            out, k = f"{base} {k}", k + 1
        return out

    def _define_layer(self, rec, values=None):
        lid, d = rec["id"], LAYER_DEFAULTS[rec.get("preset", 0) % len(LAYER_DEFAULTS)]
        g = LAYER_GROUP_PREFIX + rec["name"]
        for key, dtype, default, lo, hi, kw in LAYER_FIELDS:
            name = f"L{lid} {key}"
            self.define_property(name, dtype, default(d), lo, hi, group=g, label=key, **kw)
            if values and name in values:
                self.properties[name]["value"] = values[name]
        for label, lo, hi in LAYER_RANGES:
            self.define_range(label, f"L{lid} {lo}", f"L{lid} {hi}")

    def _undefine_layer(self, lid):
        for key, *_rest in LAYER_FIELDS:
            self.undefine_property(f"L{lid} {key}")

    def add_layer(self, preset=None, name=None, position=None, values=None, lid=None):
        """
        Add a layer on top (or at `position` in paint order) with the settings of LAYER_DEFAULTS[preset]
        (the next preset by default), overridden by `values` ({"L<id> <key>": value}). Returns its id.
        Structural edits don't notify: the caller invalidates (EditGroundLayersCommand).
        """
        if preset is None:
            preset = len(self.layers) % len(LAYER_DEFAULTS)
        if lid is None:
            lid = max(self.layer_ids(), default=0) + 1
        rec = {"id": int(lid), "name": self._unique_name(name or LAYER_DEFAULTS[preset]["name"]),
               "preset": int(preset)}
        self.layers.insert(len(self.layers) if position is None else int(position), rec)
        self._define_layer(rec, values)
        self.selected_layer = rec["id"]
        return rec["id"]

    def ensure_layers(self, count=len(LAYER_DEFAULTS)):
        """Add layers (next presets, on top) until there are `count`; returns the node. A fresh node with
        ensure_layers(8) has the layers "L1".."L8" of the fixed slots older versions had."""
        while len(self.layers) < count:
            self.add_layer()
        return self

    def duplicate_layer(self, lid):
        rec = self.layer_record(lid)
        if rec is None:
            return None
        new = max(self.layer_ids(), default=0) + 1
        values = {f"L{new} " + k[len(f"L{lid} "):]: copy.deepcopy(d["value"])
                  for k, d in self.properties.items() if k.startswith(f"L{lid} ")}
        return self.add_layer(rec.get("preset", 0), f"{rec['name']} copy", self.layer_position(lid) + 1,
                              values, lid=new)

    def remove_layer(self, lid):
        pos = self.layer_position(lid)
        if pos is None:
            return
        self._undefine_layer(lid)
        del self.layers[pos]
        if self.selected_layer == lid:
            self.selected_layer = self.layers[min(pos, len(self.layers) - 1)]["id"] if self.layers else None

    def move_layer(self, lid, position):
        """Move a layer to `position` in paint order (0 = bottom)."""
        pos = self.layer_position(lid)
        if pos is None:
            return
        rec = self.layers.pop(pos)
        self.layers.insert(max(0, min(int(position), len(self.layers))), rec)

    def rename_layer(self, lid, name):
        rec = self.layer_record(lid)
        if rec is None:
            return
        rec["name"] = self._unique_name(name, skip=lid)
        g = LAYER_GROUP_PREFIX + rec["name"]
        for key, *_rest in LAYER_FIELDS:
            self.properties[f"L{lid} {key}"]["group"] = g

    def layers_snapshot(self):
        """The layer list and every layer setting (for undo of structural edits)."""
        return {"layers": copy.deepcopy(self.layers),
                "values": {k: copy.deepcopy(d["value"]) for k, d in self.properties.items()
                           if _LAYER_KEY.match(k)},
                "selected": self.selected_layer}

    def restore_layers(self, snap, notify=True):
        for lid in self.layer_ids():
            self._undefine_layer(lid)
        self.layers = []
        for rec in snap["layers"]:
            rec = {"id": int(rec["id"]), "name": str(rec.get("name") or f"Layer {rec['id']}"),
                   "preset": int(rec.get("preset", 0))}
            self.layers.append(rec)
            self._define_layer(rec, snap.get("values"))
        sel = snap.get("selected")
        self.selected_layer = sel if self.layer_record(sel) else (self.layers[-1]["id"] if self.layers else None)
        if notify:
            self.invalidate()

    def property_default(self, name):
        m = _LAYER_KEY.match(name)
        rec = self.layer_record(int(m.group(1))) if m else None
        if rec is None:
            return None
        d = LAYER_DEFAULTS[rec.get("preset", 0) % len(LAYER_DEFAULTS)]
        for key, _t, default, *_rest in LAYER_FIELDS:
            if key == m.group(2):
                return default(d)
        return None

    # Inspector hooks: only the selected layer's group is shown, layers top first.
    def inspector_group_shown(self, group):
        if not group.startswith(LAYER_GROUP_PREFIX):
            return True
        return self.selected_layer is None or group == self.layer_group(self.selected_layer)

    def inspector_group_order(self):
        rank = {self.layer_group(l["id"]): len(self.layers) - i for i, l in enumerate(self.layers)}
        rank["Underwater"] = len(self.layers) + 1
        return rank

    # --- Persistence ------------------------------------------------------

    def get_extra_data(self):
        return {"layers": copy.deepcopy(self.layers)}

    def prepare_load(self, properties, data):
        """Define the saved layers before their "L<id> ..." values are set (SceneSerializer)."""
        layers = data.get("layers") if isinstance(data, dict) else None
        if layers is None:
            ids = sorted({int(m.group(1)) for k in (properties or {}) for m in [_LAYER_KEY.match(k)] if m})
            if not ids:
                return
            # Saved before layers became a list: the fixed slots "Layer 1".."Layer 8"
            layers = [{"id": i, "name": f"Layer {i}", "preset": (i - 1) % len(LAYER_DEFAULTS)} for i in ids]
        self.restore_layers({"layers": layers, "values": {}}, notify=False)

    def set_extra_data(self, data):
        if isinstance(data, dict) and data.get("layers") is not None and \
                [int(l["id"]) for l in data["layers"]] != self.layer_ids():
            values = {k: d["value"] for k, d in self.properties.items() if _LAYER_KEY.match(k)}
            self.restore_layers({"layers": data["layers"], "values": values}, notify=False)

    # --- Parameters -------------------------------------------------------

    def grass_presets(self):
        """[(layer index, terrain material, [GroundCover refs], density)] for enabled layers with grass."""
        out = []
        for i in range(len(self.layers) + 1):
            p = self._layer_prop(i)
            refs = [r.strip() for r in str(p("Grass") or "").split(",") if r.strip()]
            mat = str(p("Material")).strip()
            on = p("Enabled") if i < len(self.layers) else p("Bed")
            if on and mat and refs and float(p("Grass Density")) > 0:
                out.append((i, mat, refs, float(p("Grass Density"))))
        return out

    def _layer_prop(self, i):
        prefix = f"L{self.layers[i]['id']}" if i < len(self.layers) else "Underwater"
        return lambda k: self.get_property(f"{prefix} {k}")

    def underwater_conflicts(self):
        """Grass layers sharing the underwater bed's material: their grass would grow under water too."""
        if not self.get_property("Underwater Bed"):
            return []
        bed = str(self.get_property("Underwater Material")).strip()
        return [i for i, mat, _refs, _d in self.grass_presets() if i < len(self.layers) and mat == bed]

    def _params(self, rec):
        p = lambda k: self.get_property(f"L{rec['id']} {k}")
        return GroundLayerParams(
            name=rec["name"], enabled=bool(p("Enabled")), material=str(p("Material")).strip(),
            color=str(p("Preview Color")), coverage=float(p("Coverage %")), noise_scale=float(p("Noise Scale")),
            height_min=float(p("Height Min %")), height_max=float(p("Height Max %")),
            slope_min=float(p("Slope Min")), slope_max=float(p("Slope Max")),
            moisture_min=float(p("Moisture Min")), moisture_max=float(p("Moisture Max")),
            curvature=str(p("Curvature")), forest=str(p("Forest")),
            road_min=float(p("Road Distance Min")), road_max=float(p("Road Distance Max")),
            blend=float(p("Blend")), seed_offset=rec["id"] - 1, water=str(p("Water")),
            shore_width=float(self.get_property("Shore Width")), aspect=str(p("Aspect")),
            erosion=str(p("Erosion Map")), erosion_min=float(p("Erosion Min")),
            erosion_max=float(p("Erosion Max")),
            decals=tuple(t.strip() for t in str(p("Decals") or "").split(",") if t.strip()),
            decal_rate=float(p("Decals /ha")), decal_size=float(p("Decal Size")))

    def layer_params(self):
        """The layers bottom to top, then the underwater bed (index bed_index)."""
        out = [self._params(rec) for rec in self.layers]
        u = self._layer_prop(len(self.layers))
        out.append(GroundLayerParams(
            name="Underwater", enabled=bool(u("Bed")), material=str(u("Material")).strip(),
            color=str(u("Preview Color")), blend=0.0, seed_offset=MAX_LAYERS, water="Underwater",
            underwater_margin=float(u("Margin"))))
        return out

    def layer_colors(self):
        return [parse_color(l.color) for l in self.layer_params()]

    def preview(self, max_resolution=1024, solo=None, mode="Painted"):
        """
        RGB float preview of the last painting, or None.
        solo: a layer id to isolate (debug view). mode "Painted": that layer's painted pixels in its
        colour, other layers dark grey, unpainted black; "Weight": the layer's own weight (its filters
        alone, before the layers above paint over it) in grey.
        """
        if self.index_map is None:
            return None
        pos = self.layer_position(solo) if solo is not None else None
        if pos is None:
            return preview_rgb(self.index_map, self.layer_colors(), max_resolution)
        if mode == "Weight":
            w = self.layer_weight_map(solo)
            if w is not None:
                step = max(1, int(np.ceil(w.shape[0] / max_resolution)))
                return np.repeat(w[::step, ::step, None], 3, axis=2).astype(np.float32)
        return preview_rgb(self.index_map, self.layer_colors(), max_resolution, solo=pos)

    def layer_weight_map(self, lid):
        """The layer's weight field (0..1) on the last painting's terrain, or None before a painting."""
        rec = self.layer_record(lid)
        if rec is None or self._fields is None:
            return None
        params = self._params(rec)
        key = (self._paint_key, id(self._fields), repr(params), int(self.get_property("Seed")))
        if self._weight_cache is not None and self._weight_cache[0] == key:
            return self._weight_cache[1]
        fields, mask = self._fields
        w = layer_weight(params, fields, layer_seed(self.get_property("Seed"), params), mask)
        self._weight_cache = (key, w)
        return w

    # --- Pipeline ---------------------------------------------------------

    def _preceding(self, entity_type):
        return self.preceding(entity_type)

    def _upstream_signature(self):
        """Foliage nodes don't change the heightmap version, so their placement is keyed explicitly."""
        return tuple((f.id, f._placement_key, f._revision) for f in self._preceding(EntityType.FOLIAGE))

    def process(self, input_heightmap, mask=None, terrain_size=1000.0, input_version=None,
                mask_version=None, cancel=None):
        if cancel is not None and cancel():
            raise ProcessCancelled()
        if not self.get_property("Enabled") or input_heightmap is None:
            return input_heightmap, input_version

        epoch = self._dirty_epoch
        key = (input_version, mask_version, self._revision, float(terrain_size), tuple(input_heightmap.shape),
               self._upstream_signature())
        cacheable = input_version is not None and (mask is None or mask_version is not None)
        if not (cacheable and self._paint_key == key):
            self._cancel = cancel
            try:
                self._paint(input_heightmap, mask, terrain_size, input_version if cacheable else None)
            finally:
                self._cancel = None
            self._paint_key = key if cacheable else None
        self._set_clean(epoch)
        return input_heightmap, input_version

    def _paint(self, heightmap, mask, terrain_size, input_version):
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        mask_cpu = None if mask is None else np.asarray(to_cpu(mask), dtype=np.float32)
        n = hm.shape[0]

        mc = self._moisture_cache
        if input_version is not None and mc is not None and mc[0] == input_version and mc[1] == hm.shape:
            moisture = mc[2]
        else:
            moisture = moisture_field(hm, min(256, n))
            self._moisture_cache = (input_version, hm.shape, moisture) if input_version is not None else None
        self.check_cancelled()
        erosion = preceding_erosion_maps(self)
        moisture = with_erosion_flow(moisture, erosion.get("flow"))

        forest = None
        for f in self._preceding(EntityType.FOLIAGE):
            if f.foliage.forest is not None:
                forest = f.foliage.forest if forest is None else np.maximum(forest, f.foliage.forest)
        roads = road_distance_field(self._preceding(EntityType.ROAD), n, terrain_size)
        from src.core.water import water_distance
        water = water_distance(self._preceding(EntityType.WATER), n, terrain_size)

        fields = GroundFields(hm, terrain_size, moisture=moisture, forest=forest, road_distance=roads,
                              water_distance=water, erosion=erosion,
                              sun_azimuth=float(self.get_property("Sun Azimuth")))
        self.index_map = paint_ground_cover(hm, terrain_size, self.layer_params(),
                                            seed=int(self.get_property("Seed")), mask=mask_cpu,
                                            cancel=lambda: self.check_cancelled(), fields=fields)
        self._fields = (fields, mask_cpu)
        self._weight_cache = None
        self.terrain_size = float(terrain_size)
