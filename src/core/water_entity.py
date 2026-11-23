"""WaterEntity: rivers, lakes, sea and swamps, carved into the terrain."""
import numpy as np

from src.core.backend import to_cpu, to_device
from src.core.scene import Entity, EntityType
from src.core.water import WaterParams, WaterSet, generate_water

LAKE_COLOR = "#2d6cab"   # BeamNG's stock water blue (WATER_TEMPLATE baseColor)


class WaterEntity(Entity):
    """
    Pipeline node: derives water from the terrain's drainage, carves river beds, lake
    bottoms and swamp pans, and keeps the result as `water` (WaterSet) for the preview,
    later nodes (roads bridge water, foliage avoids it, ground cover can filter by it) and
    exporters (BeamNG River / WaterBlock / WaterPlane).

    Place it before Road Networks. Under a Mask, water is only created inside the mask.
    """

    def __init__(self, name="Water"):
        super().__init__(name, entity_type=EntityType.WATER)
        if name in ("Water", "New Water"):
            self.set_name_automatic("Water")

        d = WaterParams()
        g = "General"
        self.define_property("Seed", int, d.seed, 0, 99999, group=g)
        self.define_property("Resolution", str, str(d.resolution), options=["256", "512", "1024"], group=g)

        g = "Rivers"
        self.define_property("Rivers", bool, d.rivers, group=g)
        self.define_property("Min Catchment (km2)", float, d.river_min_catchment, 0.01, 1000.0, group=g)
        self.define_property("Source Width", float, d.source_width, 0.5, 100.0, group=g)
        self.define_property("Max Width", float, d.max_width, 1.0, 500.0, group=g)
        self.define_property("Depth Ratio", float, d.depth_ratio, 0.01, 1.0, group=g)
        self.define_property("Max Depth", float, d.max_depth, 0.3, 30.0, group=g)
        self.define_property("Bank Width", float, d.bank_width, 1.0, 200.0, group=g)
        self.define_property("Bank Slope", float, d.bank_slope, 0.05, 3.0, group=g)
        self.define_property("Freeboard", float, d.freeboard, 0.0, 5.0, group=g)

        g = "Lakes"
        self.define_property("Lakes", bool, d.lakes, group=g)
        self.define_property("Lake Min Depth", float, d.lake_min_depth, 0.1, 100.0, group=g)
        self.define_property("Lake Min Area (ha)", float, d.lake_min_area, 0.01, 10000.0, group=g)
        self.define_property("Shore Drop", float, d.shore_drop, 0.0, 10.0, group=g)
        self.define_property("Lake Deepen", float, d.lake_deepen, 0.0, 50.0, group=g)

        g = "Sea"
        self.define_property("Sea", bool, d.sea, group=g)
        self.define_property("Sea Level", float, d.sea_level, -10000.0, 10000.0, group=g)

        g = "Swamps"
        self.define_property("Swamps", bool, d.swamps, group=g)
        self.define_property("Swamp Wetness", float, d.swamp_wetness, 0.0, 1.0, group=g)
        self.define_property("Swamp Max Slope", float, d.swamp_max_slope, 0.0, 30.0, group=g)
        self.define_property("Swamp Coverage %", float, d.swamp_coverage, 0.0, 100.0, group=g)
        self.define_property("Swamp Scale", float, d.swamp_scale, 5.0, 5000.0, group=g)
        self.define_property("Swamp Depth", float, d.swamp_depth, 0.05, 5.0, group=g)

        # Size of the BeamNG WaterBlock tiles covering lakes (blocks are built with the water)
        self.define_property("Block Tile", float, d.block_tile, 4.0, 512.0, group="Export")
        # Colour of the lakes' WaterBlocks (export-only; BeamNG's default blue, or e.g. muddy brown tanks)
        self.define_property("Lake Color", str, LAKE_COLOR, group="Export", affects_output=False)

        self.water = WaterSet()
        self.terrain_size = 1000.0

    def params(self):
        g = self.get_property
        return WaterParams(
            resolution=int(g("Resolution")), seed=int(g("Seed")),
            rivers=bool(g("Rivers")), river_min_catchment=float(g("Min Catchment (km2)")),
            source_width=float(g("Source Width")), max_width=float(g("Max Width")),
            depth_ratio=float(g("Depth Ratio")), max_depth=float(g("Max Depth")),
            bank_width=float(g("Bank Width")), bank_slope=float(g("Bank Slope")), freeboard=float(g("Freeboard")),
            lakes=bool(g("Lakes")), lake_min_depth=float(g("Lake Min Depth")),
            lake_min_area=float(g("Lake Min Area (ha)")), shore_drop=float(g("Shore Drop")),
            lake_deepen=float(g("Lake Deepen")),
            sea=bool(g("Sea")), sea_level=float(g("Sea Level")),
            swamps=bool(g("Swamps")), swamp_wetness=float(g("Swamp Wetness")),
            swamp_max_slope=float(g("Swamp Max Slope")), swamp_coverage=float(g("Swamp Coverage %")),
            swamp_scale=float(g("Swamp Scale")), swamp_depth=float(g("Swamp Depth")),
            block_tile=float(g("Block Tile")))

    def on_process(self, heightmap, mask, terrain_size):
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        mask_cpu = None if mask is None else np.asarray(to_cpu(mask), dtype=np.float32)
        out, water = generate_water(hm, terrain_size, self.params(), mask=mask_cpu, cancel=self.check_cancelled)
        heightmap[:] = to_device(out)
        # The terrain as this node left it (at most 1024²): exporters compare the final terrain with it to
        # warn when later nodes bury the rivers or lower their banks (beamng.river_mismatch_warnings)
        if out.shape[0] > 1024:
            from src.core.exporter import resample_array
            water.carved = np.asarray(resample_array(out, 1024), np.float32)
        else:
            water.carved = out
        self.water, self.terrain_size = water, float(terrain_size)
