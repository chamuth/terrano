"""SettlementEntity: picks sites for one kind of settlement, plans their streets and levels their ground."""
import copy

import numpy as np

from src.core.backend import to_cpu, to_device
from src.core.scene import Entity, EntityType
from src.core.settlement import (SETTLEMENT_TYPES, PATTERNS, WATER_OPTIONS, CLASSES, TYPE_PRESETS,
                                 SettlementParams, plan_settlements, settlements_signature)

HOUSES = ("us_house_01, us_house_02, us_house_03, us_house_04, us_house_narrow_a, us_house_narrow_b, "
          "us_house_narrow_c, us_house_narrow_d, us_house_narrow_e, us_house_small_01, us_house_small_02")
SHOPS = "us_shop_a, us_shop_b, us_shop_c, us_shop_d, us_shop_e, us_shop_f"
# Lot slots per Type (export-side: editing them re-places buildings, never re-routes roads)
LOT_PRESETS = {
    "Town": {"Core Lots": SHOPS + ", us_grocery_store, us_church, us_inn", "Houses": HOUSES,
             "Edge Lots": "us_auto_repair, us_warehouse, us_house_small_01, us_house_small_02",
             "Farm Lots": "", "Fuel Stations": "us_fuel_station", "Services": "",
             "Fuel Station Count": 1, "Core Radius %": 35.0, "Edge Radius %": 80.0, "Lot Fill %": 85.0,
             "Setback": 3.0, "Lot Gap": 3.0},
    "Village": {"Core Lots": "us_shop_c, us_shop_d, us_shop_e, us_church, us_grocery_store", "Houses": HOUSES,
                "Edge Lots": "us_house_small_01, us_house_small_02, us_barn", "Farm Lots": "",
                "Fuel Stations": "us_fuel_station", "Services": "", "Fuel Station Count": 0,
                "Core Radius %": 25.0, "Edge Radius %": 75.0, "Lot Fill %": 75.0, "Setback": 5.0,
                "Lot Gap": 5.0},
    "Hamlet": {"Core Lots": "", "Houses": "us_house_small_01, us_house_small_02, us_house_03, us_house_04",
               "Edge Lots": "us_barn, us_house_small_01", "Farm Lots": "", "Fuel Stations": "", "Services": "",
               "Fuel Station Count": 0, "Core Radius %": 0.0, "Edge Radius %": 70.0, "Lot Fill %": 70.0,
               "Setback": 6.0, "Lot Gap": 8.0},
    "Farmstead": {"Core Lots": "", "Houses": "", "Edge Lots": "", "Farm Lots": "us_farmstead",
                  "Fuel Stations": "", "Services": "", "Fuel Station Count": 0, "Core Radius %": 0.0,
                  "Edge Radius %": 100.0, "Lot Fill %": 100.0, "Setback": 3.0, "Lot Gap": 3.0},
    "Industrial Yard": {"Core Lots": "", "Houses": "", "Edge Lots": "us_warehouse*2, us_auto_repair",
                        "Farm Lots": "", "Fuel Stations": "", "Services": "", "Fuel Station Count": 0,
                        "Core Radius %": 0.0, "Edge Radius %": 0.0, "Lot Fill %": 90.0, "Setback": 4.0,
                        "Lot Gap": 4.0},
    "Roadside Services": {"Core Lots": "", "Houses": "", "Edge Lots": "", "Farm Lots": "",
                          "Fuel Stations": "us_fuel_station", "Services": "us_inn, us_auto_repair",
                          "Fuel Station Count": 0, "Core Radius %": 0.0, "Edge Radius %": 100.0,
                          "Lot Fill %": 100.0, "Setback": 4.0, "Lot Gap": 3.0},
}
SLOT_ROLES = {"Core Lots": "core", "Houses": "house", "Edge Lots": "edge", "Farm Lots": "farm",
              "Fuel Stations": "fuel", "Services": "service"}

TYPE_NAMES = {"Town": "Towns", "Village": "Villages", "Hamlet": "Hamlets", "Farmstead": "Farmsteads",
              "Industrial Yard": "Industrial Yards", "Roadside Services": "Roadside Services"}


class SettlementEntity(Entity):
    """
    Pipeline node (place it after Water and before Road Networks): one kind of settlement (`Type`).
    Sites go on suitable ground, apart from each other and relative to the settlements of earlier
    Settlement nodes (`Near Min/Max`), each with a street plan; the ground inside each footprint is
    levelled. Road Networks after it adopt the streets and connect the settlements through their
    gates. Results: `settlements` ([Settlement]).
    """

    def __init__(self, name="Settlement"):
        super().__init__(name, entity_type=EntityType.SETTLEMENT)
        d = SettlementParams()
        pre = TYPE_PRESETS["Town"]
        g = "General"
        self.define_property("Type", str, "Town", options=SETTLEMENT_TYPES, group=g)
        self.define_property("Seed", int, 1, 0, 99999, group=g)
        self.define_property("Count", int, pre["Count"], 0, 200, group=g)

        g = "Sites"
        self.define_property("Radius", float, pre["Radius"], 10.0, 3000.0, group=g)
        self.define_property("Radius Variation %", float, pre["Radius Variation %"], 0.0, 80.0, group=g)
        self.define_property("Spacing", float, pre["Spacing"], 50.0, 50000.0, group=g)
        # Distance from the nearest settlement of earlier Settlement nodes (0 / 0 = anywhere)
        self.define_property("Near Min", float, pre["Near Min"], 0.0, 50000.0, group=g)
        self.define_property("Near Max", float, pre["Near Max"], 0.0, 50000.0, group=g)
        self.define_property("Max Slope", float, pre["Max Slope"], 0.5, 45.0, group=g)
        self.define_property("Height Min %", float, d.height_min, 0.0, 100.0, group=g)
        self.define_property("Height Max %", float, d.height_max, 0.0, 100.0, group=g)
        self.define_range("Near (m)", "Near Min", "Near Max")
        self.define_range("Height %", "Height Min %", "Height Max %")
        self.define_property("Water", str, pre["Water"], options=WATER_OPTIONS, group=g)
        self.define_property("Shore Distance", float, d.shore_distance, 10.0, 10000.0, group=g)
        self.define_property("Valley Preference", float, pre["Valley Preference"], 0.0, 1.0, group=g)
        self.define_property("Edge Margin", float, d.edge_margin, 0.0, 5000.0, group=g)

        g = "Streets"
        self.define_property("Pattern", str, pre["Pattern"], options=PATTERNS, group=g)
        self.define_property("Main Street Class", str, pre["Main Street Class"], options=CLASSES, group=g)
        self.define_property("Side Street Class", str, pre["Side Street Class"], options=CLASSES, group=g)
        self.define_property("Block Size", float, pre["Block Size"], 20.0, 500.0, group=g)
        self.define_property("Side Street Length", float, pre["Side Street Length"], 40.0, 2000.0, group=g)
        self.define_property("Max Street Grade %", float, d.max_street_grade * 100.0, 1.0, 40.0, group=g)

        g = "Ground"
        self.define_property("Levelling", float, pre["Levelling"], 0.0, 1.0, group=g)
        self.define_property("Levelling Scale", float, d.levelling_scale, 5.0, 500.0, group=g)
        # Trees left inside the footprints (later Foliage nodes); farm fields get none
        self.define_property("Tree Density %", float, pre["Tree Density %"], 0.0, 100.0, group=g,
                             affects_output=False)
        self.define_property("Fields", int, pre["Fields"], 0, 12, group=g)
        self.define_property("Field Size (ha)", float, d.field_size, 0.2, 100.0, group=g)

        # Lots: what the Buildings node places for these settlements (templates, prefabs or shapes;
        # "name*3" weights a choice). Export-side here: changes re-place buildings, never roads.
        g = "Lots"
        lp = LOT_PRESETS["Town"]
        for key in SLOT_ROLES:
            self.define_property(key, str, lp[key], group=g, affects_output=False, resource="lot|prefab|shape",
                                 multi=True)
        self.define_property("Fuel Station Count", int, lp["Fuel Station Count"], 0, 10, group=g,
                             affects_output=False)
        self.define_property("Core Radius %", float, lp["Core Radius %"], 0.0, 100.0, group=g, affects_output=False)
        self.define_property("Edge Radius %", float, lp["Edge Radius %"], 0.0, 100.0, group=g, affects_output=False)
        self.define_property("Lot Fill %", float, lp["Lot Fill %"], 0.0, 100.0, group=g, affects_output=False)
        self.define_property("Setback", float, lp["Setback"], 0.0, 50.0, group=g, affects_output=False)
        self.define_property("Lot Gap", float, lp["Lot Gap"], 0.0, 100.0, group=g, affects_output=False)
        # Turn (deg) for plain shapes / prefabs, which face the road with their +y (templates set their own)
        self.define_property("Yaw Offset", float, 0.0, -180.0, 180.0, group=g, affects_output=False)
        # Roadside Services: just outside town gates, and every Service Spacing m along A roads
        self.define_property("Gate Distance", float, 150.0, 0.0, 5000.0, group=g, affects_output=False)
        self.define_property("Service Spacing", float, 5000.0, 0.0, 100000.0, group=g, affects_output=False)

        self._last_type = "Town"
        if name in ("Settlement", "New Settlement"):
            self.set_name_automatic(TYPE_NAMES["Town"])

        # Hand-placed sites: [{"pos": [x, z], "radius": r?}]
        self.manual = {"sites": []}
        self.settlements = []
        self.signature = ""
        self.terrain_size = 1000.0
        self.update_visibility()

    # --- Type presets ---------------------------------------------------------

    def on_property_changed(self, name, value):
        if name == "Type" and value in TYPE_PRESETS:
            old = dict(TYPE_PRESETS.get(self._last_type, {}), **LOT_PRESETS.get(self._last_type, {}))
            for key, v in dict(TYPE_PRESETS[value], **LOT_PRESETS.get(value, {})).items():
                prop = self.properties.get(key)
                # Values the user changed stay; those still at the old Type's preset follow the new one
                if prop is not None and (key not in old or prop["value"] == old[key]):
                    prop["value"] = v
            self._last_type = value
            self.set_name_automatic(TYPE_NAMES.get(value, value))
            self.update_visibility()
            self.changed.emit()
        elif name == "Pattern":
            self.update_visibility()

    def update_visibility(self):
        pattern = self.get_property("Pattern")
        none = pattern == "None"
        grid = pattern in ("Grid", "Crossroads")
        for k in ("Side Street Class",):
            self.set_property_visible(k, grid)
        for k in ("Block Size", "Side Street Length"):
            self.set_property_visible(k, pattern == "Grid")
        for k in ("Fields", "Field Size (ha)"):
            self.set_property_visible(k, pattern == "Driveway")
        for k in ("Count", "Radius", "Radius Variation %", "Spacing", "Near Min", "Near Max", "Max Slope",
                  "Height Min %", "Height Max %", "Water", "Shore Distance", "Valley Preference", "Edge Margin",
                  "Main Street Class", "Max Street Grade %", "Levelling", "Levelling Scale"):
            self.set_property_visible(k, not none)
        services = self.get_property("Type") == "Roadside Services"
        for k in ("Gate Distance", "Service Spacing"):
            self.set_property_visible(k, services)
        for k in ("Core Lots", "Houses", "Core Radius %", "Edge Radius %", "Lot Fill %", "Fuel Station Count"):
            self.set_property_visible(k, not services and pattern != "Driveway")
        self.set_property_visible("Farm Lots", pattern == "Driveway")
        self.set_property_visible("Services", services)

    def params(self):
        g = self.get_property
        return SettlementParams(
            kind=str(g("Type")), seed=int(g("Seed")), count=int(g("Count")), radius=float(g("Radius")),
            radius_variation=float(g("Radius Variation %")) / 100.0, spacing=float(g("Spacing")),
            near_min=float(g("Near Min")), near_max=float(g("Near Max")), max_slope=float(g("Max Slope")),
            height_min=float(g("Height Min %")), height_max=float(g("Height Max %")), water=str(g("Water")),
            shore_distance=float(g("Shore Distance")), valley=float(g("Valley Preference")),
            edge_margin=float(g("Edge Margin")), pattern=str(g("Pattern")),
            main_class=str(g("Main Street Class")), side_class=str(g("Side Street Class")),
            block=float(g("Block Size")), side_length=float(g("Side Street Length")),
            max_street_grade=float(g("Max Street Grade %")) / 100.0, levelling=float(g("Levelling")),
            levelling_scale=float(g("Levelling Scale")), fields=int(g("Fields")),
            field_size=float(g("Field Size (ha)")))

    def lot_config(self):
        from src.core.buildings import LotConfig, parse_weighted
        g = self.get_property
        return LotConfig(
            kind=str(g("Type")), slots={role: parse_weighted(g(key)) for key, role in SLOT_ROLES.items()},
            core_radius=float(g("Core Radius %")) / 100.0, edge_radius=float(g("Edge Radius %")) / 100.0,
            fill=float(g("Lot Fill %")) / 100.0, setback=float(g("Setback")), gap=float(g("Lot Gap")),
            yaw_offset=float(g("Yaw Offset")), fuel_count=int(g("Fuel Station Count")),
            gate_distance=float(g("Gate Distance")), spacing=float(g("Service Spacing")))

    # --- Manual sites ------------------------------------------------------------

    def get_extra_data(self):
        return copy.deepcopy(self.manual) if self.manual["sites"] else None

    def set_extra_data(self, data):
        self.set_manual_data(data)

    def set_manual_data(self, data):
        data = data or {}
        sites = []
        for s in data.get("sites", []):
            site = {"pos": [float(v) for v in s["pos"]]}
            if s.get("radius"):
                site["radius"] = float(s["radius"])
            sites.append(site)
        self.manual = {"sites": sites}
        self.invalidate()

    # --- Processing ---------------------------------------------------------------

    def preceding_settlements(self):
        out = []
        for e in self.preceding(EntityType.SETTLEMENT):
            out += list(getattr(e, "settlements", []) or [])
        return out

    def cache_inputs(self):
        from src.core.foliage import keep_out_signature
        return (keep_out_signature(self),
                tuple((e.id, e.signature) for e in self.preceding(EntityType.SETTLEMENT)))

    def on_process(self, heightmap, mask, terrain_size):
        from src.core.foliage import keep_out_field
        from src.core.water import merge_water
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        work_n = min(hm.shape[0], 512)
        mask_cpu = None if mask is None else np.asarray(to_cpu(mask), dtype=np.float32)
        keep_out, _sig = keep_out_field(self, work_n)
        _level, wet = merge_water(self.preceding(EntityType.WATER), work_n)
        settlements, levelled = plan_settlements(
            hm, terrain_size, self.params(), node_id=self.id, mask=mask_cpu, wet=wet, keep_out=keep_out,
            others=self.preceding_settlements(), manual_sites=self.manual["sites"],
            cancel=self.check_cancelled)
        heightmap[:] = to_device(levelled)
        self.settlements, self.terrain_size = settlements, float(terrain_size)
        self.signature = settlements_signature(settlements)
