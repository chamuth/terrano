"""AmbienceEntity: ambient sound zones, tree wind, river ribbons and shore emitters (see ambience.py)."""
import numpy as np

from src.core.backend import to_cpu
from src.core.scene import Entity, EntityType, ProcessCancelled
from src.core.ambience import (ZONE_CLASSES, ZONE_COLORS, SFX_AMBIENCES, REVERB_SNAPSHOTS, WIND_BIOMES, REGIONS, REGION_PRESETS,
                               TREE_CLASSES, TIER_CLASS_DEFAULTS, PREVIEW_SOUNDS, RIVER_EVENT, RIVER_FRONT_EVENT,
                               WATERFALL_EVENT, SHORE_EVENT, WORK_MAX, ZoneParams, AmbienceSet, classify_zones,
                               river_ribbons, river_field, standing_water, shore_points, forest_grid, forest_cover,
                               _resize)
from src.core.foliage import TIERS


class AmbienceEntity(Entity):
    """
    Leaf pipeline node (place it last). Passes the heightmap through unchanged (same version) and stores
    `ambience` (AmbienceSet): 2D ambience zones from the terrain and the preceding Water, Foliage and
    Settlement nodes, river ribbons, shore emitters and a forest density grid. Event and datablock names
    and preview sounds are export-only; the Region preset fills them like a stock level.
    """

    def __init__(self, name="Ambience"):
        super().__init__(name, entity_type=EntityType.AMBIENCE)
        if name in ("Ambience", "New Ambience"):
            self.set_name_automatic("Ambience")
        pre = REGION_PRESETS["East Coast"]
        x = dict(affects_output=False)

        g = "General"
        self.define_property("Region", str, "East Coast", options=list(REGIONS), group=g, **x)
        self.define_property("Seed", int, 1, 0, 99999, group=g)
        self.define_property("Reverb", str, pre["Reverb"], options=list(REVERB_SNAPSHOTS), group=g, **x)

        g = "Zones"
        self.define_property("Zones Enabled", bool, True, group=g)
        self.define_property("Zone Cell", float, 128.0, 16.0, 2000.0, group=g)
        self.define_property("Forest Cover %", float, 40.0, 1.0, 100.0, group=g)
        self.define_property("Town Cover %", float, 25.0, 1.0, 100.0, group=g)
        self.define_property("Coast Reach", float, 80.0, 0.0, 2000.0, group=g)
        self.define_property("River Reach", float, 100.0, 0.0, 2000.0, group=g)
        self.define_property("Hill Height %", float, 45.0, 0.0, 100.0, group=g)
        self.define_property("Mountain Height %", float, 75.0, 0.0, 100.0, group=g)
        self.define_property("Mountain Slope", float, 25.0, 0.0, 90.0, group=g)
        for cls in ZONE_CLASSES:
            self.define_property(f"{cls} Ambience", str, pre[f"{cls} Ambience"], options=list(SFX_AMBIENCES),
                                 group=g, label=f"{cls}", **x)
        for cls in ZONE_CLASSES:
            self.define_property(f"{cls} Preview Sound", str, PREVIEW_SOUNDS[cls], group="Preview Sounds",
                                 resource="sound", label=f"{cls}", **x)

        g = "Forest Wind"
        self.define_property("Forest Wind Enabled", bool, True, group=g)
        self.define_property("Wind Biome", str, pre["Wind Biome"], options=list(WIND_BIOMES), group=g, **x)
        self.define_property("Roomtone", bool, True, group=g, **x)
        for tier in TIERS:
            self.define_property(f"{tier} Sound Class", str, TIER_CLASS_DEFAULTS[tier], options=list(TREE_CLASSES),
                                 group=g, label=tier)

        g = "Rivers"
        self.define_property("Rivers Enabled", bool, True, group=g)
        self.define_property("Ribbon Spacing", float, 25.0, 5.0, 200.0, group=g)
        self.define_property("Waterfall Slope %", float, 8.0, 0.5, 100.0, group=g)
        self.define_property("River Speed", float, 1.0, 0.1, 5.0, group=g)
        self.define_property("River Event", str, RIVER_EVENT, group=g, **x)
        self.define_property("River Front Event", str, RIVER_FRONT_EVENT, group=g, **x)
        self.define_property("Waterfall Event", str, WATERFALL_EVENT, group=g, **x)

        g = "Shores"
        self.define_property("Shores Enabled", bool, True, group=g)
        self.define_property("Shore Spacing", float, 120.0, 10.0, 2000.0, group=g)
        self.define_property("Shore Event", str, SHORE_EVENT, group=g, **x)
        self.define_property("Shore Reference Distance", float, 15.0, 0.0, 500.0, group=g, label="Reference Distance",
                             **x)
        self.define_property("Shore Max Distance", float, 100.0, 1.0, 2000.0, group=g, label="Max Distance", **x)

        for key, label in (("Wind", "Tree Wind"), ("River", "River"), ("Shore", "Shore")):
            self.define_property(f"{key} Preview Sound", str, PREVIEW_SOUNDS[key], group="Preview Sounds",
                                 resource="sound", label=label, **x)

        self.ambience = AmbienceSet()
        self.terrain_size = 1000.0
        self._placement_key = None
        self._last_region = "East Coast"

    # --- Region presets -------------------------------------------------------------------------------

    def on_property_changed(self, name, value):
        if name == "Region" and value in REGION_PRESETS:
            old = REGION_PRESETS.get(self._last_region, {})
            for key, v in REGION_PRESETS[value].items():
                prop = self.properties.get(key)
                # Values the user changed stay; those still at the old Region's preset follow the new one
                if prop is not None and (key not in old or prop["value"] == old[key]):
                    prop["value"] = v
            self._last_region = value
            self.changed.emit()

    # --- Parameters -------------------------------------------------------------------------------------

    def zone_params(self):
        g = self.get_property
        return ZoneParams(cell=float(g("Zone Cell")), forest_cover=float(g("Forest Cover %")) / 100.0,
                          town_cover=float(g("Town Cover %")) / 100.0, coast_reach=float(g("Coast Reach")),
                          river_reach=float(g("River Reach")), hill_height=float(g("Hill Height %")),
                          mountain_height=float(g("Mountain Height %")), mountain_slope=float(g("Mountain Slope")))

    def tier_classes(self):
        return {t: str(self.get_property(f"{t} Sound Class")) for t in TIERS}

    def zone_ambience(self, cls):
        return str(self.get_property(f"{cls} Ambience") or "").strip()

    def wind_events(self):
        """(main event, roomtone event or "") of the Wind Biome."""
        main, room = WIND_BIOMES.get(str(self.get_property("Wind Biome")), ("", ""))
        return main, room if self.get_property("Roomtone") else ""

    def reverb_track(self):
        return REVERB_SNAPSHOTS.get(str(self.get_property("Reverb")), "")

    def preview_sound(self, key):
        """Stand-in sample (virtual path) for a zone class or "Wind" / "River" / "Shore"."""
        return str(self.get_property(f"{key} Preview Sound") or "").strip()

    # --- Pipeline ---------------------------------------------------------------------------------------

    def _upstream_signature(self):
        """Foliage nodes don't change the heightmap version: their placements are keyed explicitly."""
        return tuple((f.id, f._placement_key, f._revision) for f in self.preceding(EntityType.FOLIAGE))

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
        if not (cacheable and self._placement_key == key):
            self._cancel = cancel
            try:
                self._place(input_heightmap, mask, terrain_size)
            finally:
                self._cancel = None
            self._placement_key = key if cacheable else None
        self._set_clean(epoch)
        return input_heightmap, input_version

    def _place(self, heightmap, mask, size):
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        n = hm.shape[0]
        work = min(n, WORK_MAX)
        hm_w = _resize(hm, work)
        mask_w = None if mask is None else _resize(np.asarray(to_cpu(mask), np.float32), work)
        water = self.preceding(EntityType.WATER)
        foliage = self.preceding(EntityType.FOLIAGE)
        rivers = [r for e in water for r in getattr(getattr(e, "water", None), "rivers", [])]
        stand, level = standing_water(water, work)
        self.check_cancelled()

        out = AmbienceSet(size=float(size))
        if self.get_property("Zones Enabled"):
            from scipy import ndimage
            cell = size / (work - 1)
            coast = None
            if stand is not None and stand.any():
                coast = (ndimage.distance_transform_edt(~stand) * cell).astype(np.float32)
            from src.core.settlement import footprint_field
            sites = [s for e in self.preceding(EntityType.SETTLEMENT) for s in (getattr(e, "settlements", None) or [])]
            town = footprint_field(sites, work, size) if sites else None
            out.zones = classify_zones(hm_w, size, self.zone_params(), mask=mask_w, forest=forest_cover(foliage, work),
                                       town=town, coast_dist=coast, river_dist=river_field(rivers, work, size))
        self.check_cancelled()
        if self.get_property("Rivers Enabled"):
            out.ribbons = river_ribbons(rivers, spacing=float(self.get_property("Ribbon Spacing")),
                                        waterfall_slope=float(self.get_property("Waterfall Slope %")),
                                        speed=float(self.get_property("River Speed")))
        if self.get_property("Shores Enabled") and stand is not None:
            stand_m = stand if mask_w is None else stand & (mask_w >= 0.5)
            out.shores = shore_points(stand_m, level, size, float(self.get_property("Shore Spacing")),
                                      seed=int(self.get_property("Seed")))
        if self.get_property("Forest Wind Enabled"):
            out.forest_grid = forest_grid(foliage, size, self.tier_classes())
        self.ambience, self.terrain_size = out, float(size)

    # --- Editor preview ---------------------------------------------------------------------------------

    def preview(self, max_resolution=512):
        """RGB float preview (rows = z) of the zones in their class colours, river ribbons in blue and shore
        emitters as white dots; None before the first placement."""
        from PIL import Image, ImageDraw
        amb, size = self.ambience, float(self.terrain_size)
        if not (amb.zones or amb.ribbons or len(amb.shores)):
            return None
        n = int(max_resolution)
        img = Image.new("RGB", (n, n), (30, 30, 30))
        draw = ImageDraw.Draw(img)
        px = lambda x, z: ((x + size / 2) / size * (n - 1), (z + size / 2) / size * (n - 1))  # noqa: E731
        for cls, x0, z0, x1, z1 in amb.zones:
            c = ZONE_COLORS.get(cls, (128, 128, 128))
            if not self.zone_ambience(cls):
                c = tuple(v // 3 for v in c)          # no datablock: silent
            (a, b), (e, f) = px(x0, z0), px(x1, z1)
            draw.rectangle([a, b, e - 1, f - 1], fill=c, outline=tuple(min(255, v + 40) for v in c))
        for rb in amb.ribbons:
            pts = [px(*p) for p in rb.centre()]
            w = max(2, int(round(float(rb.widths().mean()) / size * n)))
            draw.line(pts, fill=(120, 220, 255) if rb.waterfall else (40, 120, 255), width=w)
        r = max(2, n // 200)
        for x, _lv, z in amb.shores:
            a, b = px(x, z)
            draw.ellipse([a - r, b - r, a + r, b + r], fill=(255, 255, 255))
        return np.asarray(img, np.float32) / 255.0
