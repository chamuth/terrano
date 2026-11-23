"""BuildingsEntity: fills the settlements' lots along the final roads and grades their pads."""
import json
import os

import numpy as np

from src.core.backend import to_cpu, to_device
from src.core.scene import Entity, EntityType
from src.core.buildings import BuildingParams, LotSet, plan_buildings


class BuildingsEntity(Entity):
    """
    Pipeline node (place it after the Road Networks): lots for every preceding Settlement node, set
    back from and facing the carved streets, fuel stations and services along the main roads (Roadside
    Services nodes), with flat pads graded into the terrain. Results: `lots` (LotSet). Later Foliage,
    Roadside and Ground Cover decals keep off the pads (they count as Keep Out).
    """

    def __init__(self, name="Buildings"):
        super().__init__(name, entity_type=EntityType.BUILDINGS)
        d = BuildingParams()
        g = "General"
        self.define_property("Seed", int, d.seed, 0, 99999, group=g)
        # Keep the lots as they are (also when roads or terrain change) and save them with the project
        self.define_property("Lock Placement", bool, False, group=g)
        g = "Pads"
        self.define_property("Max Pad Cut/Fill", float, d.max_pad, 0.2, 30.0, group=g)
        self.define_property("Pad Fill Slope", float, d.fill_slope, 0.1, 3.0, group=g)
        self.define_property("Pad Cut Slope", float, d.cut_slope, 0.1, 5.0, group=g)
        self.define_property("Junction Gap", float, d.junction_gap, 0.0, 200.0, group=g)
        g = "Export"
        self.define_property("Driveway Width", float, d.driveway_width, 1.0, 20.0, group=g)
        self.define_property("Driveway Material", str, "m_dirt_variation_04_east_coast_usa", group=g,
                             affects_output=False, resource="decal_material")
        self.define_property("Paved Driveway Material", str, "road_asphalt_light", group=g, affects_output=False,
                             resource="decal_material")
        # Write each lot's objects as plain TSStatics instead of a Prefab per lot
        self.define_property("Expand Prefabs", bool, False, group=g, affects_output=False)

        self.lots = LotSet()
        self.terrain_size = 1000.0
        self._placement_key = None
        self._has_placement = False
        self.signature = ""

    def params(self):
        g = self.get_property
        return BuildingParams(seed=int(g("Seed")), max_pad=float(g("Max Pad Cut/Fill")),
                              fill_slope=float(g("Pad Fill Slope")), cut_slope=float(g("Pad Cut Slope")),
                              junction_gap=float(g("Junction Gap")), driveway_width=float(g("Driveway Width")))

    def settlement_nodes(self):
        return [e for e in self.preceding(EntityType.SETTLEMENT) if hasattr(e, "lot_config")]

    def cache_inputs(self):
        from src.core.foliage import keep_out_signature
        from src.assets import active
        # Lot slots are export-side on the Settlement nodes (they don't change their output): key on them here
        sig = tuple((e.id, e.signature, e.lot_config().signature()) for e in self.settlement_nodes())
        locked = bool(self.get_property("Lock Placement")) and self._has_placement
        return (keep_out_signature(self), sig, active.generation, locked)

    def on_process(self, heightmap, mask, terrain_size):
        from src.core.foliage import keep_out_field
        from src.core.water import merge_water
        from src.assets import active
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        n = hm.shape[0]
        if self.get_property("Lock Placement") and self._has_placement:
            graded = self._grade_only(hm, terrain_size)
            heightmap[:] = to_device(graded)
            return
        keep_out, _sig = keep_out_field(self, n)
        if mask is not None:
            m = np.asarray(to_cpu(mask), np.float32)
            outside = (m < 0.5).astype(np.float32)
            keep_out = outside if keep_out is None else np.maximum(keep_out, outside)
        _level, wet = merge_water(self.preceding(EntityType.WATER), min(n, 1024))
        configs = [(e.lot_config(), list(e.settlements)) for e in self.settlement_nodes()]
        lots, graded = plan_buildings(hm, terrain_size, self.params(), configs, self.preceding(EntityType.ROAD),
                                      wet=wet, keep_out=keep_out, catalog=active.get_catalog(),
                                      cancel=self.check_cancelled)
        heightmap[:] = to_device(graded)
        self.lots, self.terrain_size = lots, float(terrain_size)
        self._has_placement = True
        self.signature = str(hash(json.dumps(lots.to_dict(), sort_keys=True)))

    def _grade_only(self, hm, terrain_size):
        """Locked: re-grade the kept pads into the current terrain."""
        from src.core.buildings import _Planner
        planner = _Planner(hm, terrain_size, self.params(), self.preceding(EntityType.ROAD))
        return planner.grade(self.lots.lots)

    def footprint_field(self, n, size=None):
        return self.lots.footprint_field(n, size if size is not None else self.terrain_size)

    # --- Locked placement, saved with the project -----------------------------

    def _data_path(self, project_path):
        return os.path.join(project_path, "buildings", f"buildings_{self.id}.json")

    def save_data(self, project_path):
        path = self._data_path(project_path)
        if not (self.get_property("Lock Placement") and self._has_placement):
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"terrain_size": self.terrain_size, "lots": self.lots.to_dict()}, f)

    def load_data(self, project_path):
        path = self._data_path(project_path)
        if not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.lots = LotSet.from_dict(data.get("lots"))
            self.terrain_size = float(data.get("terrain_size", self.terrain_size))
            self._has_placement = True
            self.invalidate()
        except Exception as e:
            print(f"Failed to load the locked building placement: {e}")
