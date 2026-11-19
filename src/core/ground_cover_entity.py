"""GroundCoverEntity: paints terrain materials (grass types, forest floor, dirt, rock) by rules."""
import numpy as np

from src.core.backend import to_cpu
from src.core.scene import Entity, EntityType, ProcessCancelled
from src.core.ground_cover import (MAX_LAYERS, UNPAINTED, CURVATURE_OPTIONS, FOREST_OPTIONS, WATER_OPTIONS,
                                   ASPECT_OPTIONS, EROSION_OPTIONS, GroundLayerParams, paint_ground_cover,
                                   road_distance_field, parse_color, preview_rgb)
from src.core.foliage import moisture_field, preceding_erosion_maps, with_erosion_flow

# Defaults are TerrainMaterials of official levels (the template level, then italy / west_coast_usa);
# a new level copies their definitions. BeamNG's GroundCover objects grow grass on these layers.
# `grass`: GroundCover presets of official levels ("<level>/<name>"); the export copies them and grows
# them on the layer's material.
LAYER_DEFAULTS = [
    dict(material="Grass", color="#5f6b3a",                                      # base
         grass="italy/small_grass_green_close, italy/small_grass_green_distant"),
    dict(material="Grass2", color="#6d7841", coverage=40.0, noise=150.0,         # meadow variant
         grass="italy/long_grass_green_distant, italy/flowers"),
    dict(material="Grass3", color="#9a8a58", moisture_max=0.3, coverage=45.0,     # dry grass: patches on
         noise=300.0, blend=0.7,                                                  # dry ground, any height
         grass="italy/small_grass_dry_close, italy/long_dry_grass_distant"),
    dict(material="forest_floor", color="#4c4030", forest="Under Forest",
         grass="east_coast_usa/fern1, east_coast_usa/Forest_weed",
         decals="nat_decals_fallen_leaves_01_decal", decal_rate=25.0, decal_size=4.0),
    dict(material="dirt_grass", color="#7c6e50", road_max=4.0, grass="italy/weed_02"),   # road verges
    dict(material="Mud", color="#463b2c", moisture_min=0.85, slope_max=8.0, curvature=CURVATURE_OPTIONS[1],
         decals="dirty_ground", decal_rate=20.0, decal_size=8.0),
    dict(material="RockyDirt", color="#7a7264", slope_min=30.0, grass="italy/weed_03",
         decals="nat_decals_rocks_01_decal", decal_rate=10.0, decal_size=6.0),
    dict(material="rock", color="#6d6a65", slope_min=45.0),
]


class GroundCoverEntity(Entity):
    """
    Leaf pipeline node. Passes the heightmap through unchanged (same version) and stores the
    painted material index map as `index_map` (uint8, UNPAINTED = no layer) for the preview
    and exporters. Under a Mask, it only paints inside the mask (soft edges dithered).
    Forest filters use Foliage nodes earlier in the stack; road filters use earlier Road Networks.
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

        for i in range(MAX_LAYERS):
            d = LAYER_DEFAULTS[i]
            g = f"Layer {i + 1}"
            p = f"L{i + 1}"
            self.define_property(f"{p} Enabled", bool, True, group=g)
            self.define_property(f"{p} Material", str, d["material"], group=g, affects_output=False,
                                 resource="terrain_material")
            self.define_property(f"{p} Preview Color", str, d["color"], group=g, affects_output=False)
            self.define_property(f"{p} Grass", str, d.get("grass", ""), group=g, affects_output=False,
                                 resource="groundcover", multi=True)
            self.define_property(f"{p} Grass Density", float, 1.0, 0.0, 4.0, group=g, affects_output=False)
            self.define_property(f"{p} Coverage %", float, d.get("coverage", 100.0), 0.0, 100.0, group=g)
            self.define_property(f"{p} Noise Scale", float, d.get("noise", 100.0), 1.0, 5000.0, group=g)
            self.define_property(f"{p} Height Min %", float, d.get("height_min", 0.0), 0.0, 100.0, group=g)
            self.define_property(f"{p} Height Max %", float, d.get("height_max", 100.0), 0.0, 100.0, group=g)
            self.define_property(f"{p} Slope Min", float, d.get("slope_min", 0.0), 0.0, 90.0, group=g)
            self.define_property(f"{p} Slope Max", float, d.get("slope_max", 90.0), 0.0, 90.0, group=g)
            self.define_property(f"{p} Moisture Min", float, d.get("moisture_min", 0.0), 0.0, 1.0, group=g)
            self.define_property(f"{p} Moisture Max", float, d.get("moisture_max", 1.0), 0.0, 1.0, group=g)
            self.define_property(f"{p} Curvature", str, d.get("curvature", "Any"), options=CURVATURE_OPTIONS,
                                 group=g)
            self.define_property(f"{p} Forest", str, d.get("forest", "Any"), options=FOREST_OPTIONS, group=g)
            self.define_property(f"{p} Road Distance Min", float, d.get("road_min", 0.0), 0.0, 500.0, group=g)
            self.define_property(f"{p} Road Distance Max", float, d.get("road_max", 0.0), 0.0, 500.0, group=g)
            self.define_property(f"{p} Water", str, d.get("water", "Any"), options=WATER_OPTIONS, group=g)
            self.define_property(f"{p} Aspect", str, d.get("aspect", "Any"), options=ASPECT_OPTIONS, group=g)
            self.define_property(f"{p} Erosion Map", str, "Any", options=list(EROSION_OPTIONS), group=g)
            self.define_property(f"{p} Erosion Min", float, 0.2, 0.0, 1.0, group=g)
            self.define_property(f"{p} Erosion Max", float, 1.0, 0.0, 1.0, group=g)
            self.define_property(f"{p} Blend", float, d.get("blend", 0.5), 0.0, 1.0, group=g)
            # Export-only: DecalData scattered over the layer (src/exporters/ground_decals.py)
            self.define_property(f"{p} Decals", str, d.get("decals", ""), group=g, affects_output=False,
                                 resource="decal", multi=True)
            self.define_property(f"{p} Decals /ha", float, d.get("decal_rate", 0.0), 0.0, 1000.0, group=g,
                                 affects_output=False)
            self.define_property(f"{p} Decal Size", float, d.get("decal_size", 4.0), 0.2, 50.0, group=g,
                                 affects_output=False)

        self.index_map = None
        self.terrain_size = 1000.0
        self._paint_key = None
        self._moisture_cache = None

    # --- Parameters -------------------------------------------------------

    def grass_presets(self):
        """[(layer index, terrain material, [GroundCover refs], density)] for enabled layers with grass."""
        out = []
        for i in range(MAX_LAYERS + 1):
            p = self._layer_prop(i)
            refs = [r.strip() for r in str(p("Grass") or "").split(",") if r.strip()]
            mat = str(p("Material")).strip()
            on = p("Enabled") if i < MAX_LAYERS else p("Bed")
            if on and mat and refs and float(p("Grass Density")) > 0:
                out.append((i, mat, refs, float(p("Grass Density"))))
        return out

    def _layer_prop(self, i):
        prefix = f"L{i + 1}" if i < MAX_LAYERS else "Underwater"
        return lambda k: self.get_property(f"{prefix} {k}")

    def underwater_conflicts(self):
        """Grass layers sharing the underwater bed's material: their grass would grow under water too."""
        if not self.get_property("Underwater Bed"):
            return []
        bed = str(self.get_property("Underwater Material")).strip()
        return [i for i, mat, _refs, _d in self.grass_presets() if i < MAX_LAYERS and mat == bed]

    def layer_params(self):
        out = []
        for i in range(MAX_LAYERS):
            p = lambda k: self.get_property(f"L{i + 1} {k}")
            out.append(GroundLayerParams(
                name=f"Layer {i + 1}", enabled=bool(p("Enabled")), material=str(p("Material")).strip(),
                color=str(p("Preview Color")), coverage=float(p("Coverage %")), noise_scale=float(p("Noise Scale")),
                height_min=float(p("Height Min %")), height_max=float(p("Height Max %")),
                slope_min=float(p("Slope Min")), slope_max=float(p("Slope Max")),
                moisture_min=float(p("Moisture Min")), moisture_max=float(p("Moisture Max")),
                curvature=str(p("Curvature")), forest=str(p("Forest")),
                road_min=float(p("Road Distance Min")), road_max=float(p("Road Distance Max")),
                blend=float(p("Blend")), seed_offset=i, water=str(p("Water")),
                shore_width=float(self.get_property("Shore Width")), aspect=str(p("Aspect")),
                erosion=str(p("Erosion Map")), erosion_min=float(p("Erosion Min")),
                erosion_max=float(p("Erosion Max")),
                decals=tuple(t.strip() for t in str(p("Decals") or "").split(",") if t.strip()),
                decal_rate=float(p("Decals /ha")), decal_size=float(p("Decal Size"))))
        u = self._layer_prop(MAX_LAYERS)
        out.append(GroundLayerParams(
            name="Underwater", enabled=bool(u("Bed")), material=str(u("Material")).strip(),
            color=str(u("Preview Color")), blend=0.0, seed_offset=MAX_LAYERS, water="Underwater",
            underwater_margin=float(u("Margin"))))
        return out

    def layer_colors(self):
        return [parse_color(l.color) for l in self.layer_params()]

    def preview(self, max_resolution=1024):
        """RGB float preview of the last painting, or None."""
        if self.index_map is None:
            return None
        return preview_rgb(self.index_map, self.layer_colors(), max_resolution)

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

        self.index_map = paint_ground_cover(hm, terrain_size, self.layer_params(),
                                            seed=int(self.get_property("Seed")), mask=mask_cpu,
                                            moisture=moisture, forest=forest, road_distance=roads,
                                            cancel=lambda: self.check_cancelled(), water_distance=water,
                                            erosion=erosion, sun_azimuth=float(self.get_property("Sun Azimuth")))
        self.terrain_size = float(terrain_size)
