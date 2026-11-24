"""FoliageEntity: procedurally places trees, shrubs and ground clutter on the terrain."""
import numpy as np

from src.core.backend import to_cpu
from src.core.scene import Entity, EntityType, ProcessCancelled
from src.core.foliage import (TIERS, HABITATS, FoliageTierParams, FoliageParams, FoliageSet,
                              FoliageTier, RoadClearance, place_foliage, moisture_field,
                              preceding_erosion_maps, with_erosion_flow, keep_out_field, keep_out_signature,
                              ground_material_map)

TIER_LABELS = {"Canopy": "Canopy Trees", "Small Trees": "Small Trees", "Shrubs": "Shrubs", "Rocks": "Rocks",
               "Clutter": "Ground Clutter"}

# Rocks: official italy models (2-3 m boulders, 0.2-1.2 m stones); a new level copies their datablocks
ROCK_STONES = ("italy_rockface_small_1, italy_rockface_small_2, italy_rockface_small_3, italy_rockface_small_4, "
               "italy_rockface_tiny_1, italy_rockface_tiny_2, italy_rockface_tiny_3")
ROCK_BOULDERS = ("italy_rockface_boulder_1, italy_rockface_boulder_2, italy_rockface_boulder_3, "
                 "italy_rockface_boulder_4")
# Rocks-only properties: {label: (attr, default, min, max, export_only)}
ROCK_FIELDS = {
    "Boulder %": ("boulder_fraction", 20.0, 0.0, 100.0, False),
    "Boulder Spacing": ("boulder_spacing", 6.0, 0.5, 100.0, False),
    "Min Slope": ("min_slope", 20.0, 0.0, 90.0, False),
    "Cliff Reach": ("cliff_reach", 25.0, 0.0, 500.0, False),
    "Cluster Scale": ("cluster_scale", 60.0, 5.0, 5000.0, False),
    "Clustering": ("clustering", 0.6, 0.0, 1.0, False),
    "Scatter %": ("scatter", 5.0, 0.0, 100.0, False),
    "Sink %": ("sink", 25.0, 0.0, 100.0, True),
    "Align to Slope": ("align", 0.7, 0.0, 1.0, True),
}

TIER_DEFAULTS = {
    "Canopy": dict(density=250.0, spacing=4.0, trunk=2.0, smin=0.8, smax=1.25, habitat="Forest",
                   slope=35.0, moisture=0.3, treeline=1.0, aspect=-0.3,
                   types="tree_douglasfir_large_a, tree_douglasfir_large_b, "
                         "tree_douglasfir_large_c, tree_douglasfir_large_d"),
    "Small Trees": dict(density=150.0, spacing=3.0, trunk=1.2, smin=0.7, smax=1.1,
                        habitat="Forest + Edge", slope=40.0, moisture=0.2, treeline=1.0,
                        types="tree_douglasfir_small_a, tree_douglasfir_small_b, "
                              "tree_douglasfir_small_c, tree_douglasfir_small_d"),
    "Shrubs": dict(density=300.0, spacing=1.5, trunk=0.6, smin=0.7, smax=1.2, habitat="Edge",
                   slope=45.0, moisture=0.0, treeline=0.5,
                   types="tree_beech_bush_a, tree_beech_bush_b, tree_beech_bush_c, tree_douglasfir_bush_a"),
    "Rocks": dict(density=30.0, spacing=1.5, trunk=0.6, smin=0.7, smax=1.5, habitat="Rocky",
                  slope=75.0, moisture=0.0, treeline=0.0, types=ROCK_STONES),
    "Clutter": dict(density=40.0, spacing=2.0, trunk=0.4, smin=0.7, smax=1.3, habitat="Forest + Edge",
                    slope=40.0, moisture=0.3, treeline=0.5,
                    types="lush_ferns_01_a, lush_ferns_01_b, lush_ferns_02_a, lush_ferns_02_b"),
}


# Cascade: later vegetation tiers grow around the earlier trees ({tier: (seeding, seed radius m)})
SEEDING_DEFAULTS = {"Small Trees": (0.5, 12.0), "Shrubs": (0.6, 8.0), "Clutter": (0.4, 6.0)}


def _parse_types(text):
    return tuple(t.strip() for t in str(text).replace(";", ",").split(",") if t.strip())


def _item_types(text):
    """Forest item names; a project tree's name stands for all its variants (src/trees/library.py)."""
    from src.trees.library import expand_types
    return expand_types(_parse_types(text))


def parse_material_types(text):
    """'forest_floor: tree_a, tree_b; Grass: tree_c' -> {'forest_floor': ('tree_a', 'tree_b'), 'Grass': ('tree_c',)}."""
    out = {}
    for part in str(text or "").split(";"):
        if ":" not in part:
            continue
        mat, types = part.split(":", 1)
        types = _item_types(types)
        if mat.strip() and types:
            out[mat.strip()] = types
    return out


class FoliageEntity(Entity):
    """
    Leaf pipeline node. It does not change the heightmap: it passes its input through
    unchanged (same version, so editing foliage never re-runs later nodes) and stores the
    placement as `foliage` (FoliageSet) for the overlay and exporters.

    Under a Mask, the mask scales density. Road networks earlier in the stack are kept clear.
    """

    def __init__(self, name="Foliage"):
        super().__init__(name, entity_type=EntityType.FOLIAGE)
        if name in ("Foliage", "New Foliage"):
            self.set_name_automatic("Foliage")

        g = "General"
        self.define_property("Seed", int, 1, 0, 99999, group=g)
        self.define_property("Forest Coverage %", float, 45.0, 0.0, 100.0, group=g)
        self.define_property("Patch Scale", float, 300.0, 20.0, 5000.0, group=g)
        self.define_property("Edge Softness", float, 0.15, 0.0, 1.0, group=g)
        self.define_property("Treeline (Height %)", float, 85.0, 0.0, 100.0, group=g)
        self.define_property("Treeline Fade %", float, 5.0, 0.0, 50.0, group=g)
        self.define_property("Road Clearance", float, 3.0, 0.0, 50.0, group=g)
        # Off: place on the road surfaces too (e.g. rock gardens on trails, under a Road Surface mask)
        self.define_property("Avoid Roads", bool, True, group=g)
        self.define_property("Moisture Influence", float, 0.5, 0.0, 1.0, group=g)
        self.define_property("Water Clearance", float, 2.0, 0.0, 100.0, group=g)
        self.define_property("Sun Azimuth", float, 200.0, 0.0, 360.0, group=g)
        # Keep the placement as it is (also when the terrain changes) and save it with the project,
        # e.g. before building hand-made content around it in BeamNG
        self.define_property("Lock Placement", bool, False, group=g)

        for t in TIERS:
            d, grp = TIER_DEFAULTS[t], TIER_LABELS[t]
            self.define_property(f"{t} Enabled", bool, True, group=grp)
            self.define_property(f"{t} Density /ha", float, d["density"], 0.0, 5000.0, group=grp)
            self.define_property(f"{t} Spacing", float, d["spacing"], 0.25, 50.0, group=grp)
            self.define_property(f"{t} Trunk Radius", float, d["trunk"], 0.0, 20.0, group=grp)
            self.define_property(f"{t} Scale Min", float, d["smin"], 0.05, 10.0, group=grp)
            self.define_property(f"{t} Scale Max", float, d["smax"], 0.05, 10.0, group=grp)
            self.define_property(f"{t} Habitat", str, d["habitat"], options=HABITATS, group=grp)
            self.define_property(f"{t} Max Slope", float, d["slope"], 0.0, 90.0, group=grp)
            self.define_property(f"{t} Min Height %", float, 0.0, 0.0, 100.0, group=grp)
            self.define_property(f"{t} Max Height %", float, 100.0, 0.0, 100.0, group=grp)
            self.define_range(f"{t} Scale", f"{t} Scale Min", f"{t} Scale Max")
            self.define_range(f"{t} Height %", f"{t} Min Height %", f"{t} Max Height %")
            self.define_property(f"{t} Moisture Preference", float, d["moisture"], -1.0, 1.0, group=grp)
            self.define_property(f"{t} Treeline Effect", float, d["treeline"], 0.0, 1.0, group=grp)
            self.define_property(f"{t} Aspect Preference", float, d.get("aspect", 0.0), -1.0, 1.0, group=grp)
            # Terrain materials of preceding Ground Cover nodes the tier grows on (empty = any)
            self.define_property(f"{t} Ground Materials", str, "", group=grp, resource="terrain_material", multi=True)
            # Export-only: species by the ground material under each instance ("material: types; ...")
            self.define_property(f"{t} Types by Material", str, "", group=grp, affects_output=False)
            if t in SEEDING_DEFAULTS:
                seeding, radius = SEEDING_DEFAULTS[t]
                self.define_property(f"{t} Seeding", float, seeding, 0.0, 1.0, group=grp)
                self.define_property(f"{t} Seed Radius", float, radius, 1.0, 100.0, group=grp)
            # Rows along the contours (tea bushes, terrace hedges): 0 = scattered
            self.define_property(f"{t} Row Spacing", float, 0.0, 0.0, 50.0, group=grp)
            self.define_property(f"{t} Row Width", float, 0.5, 0.05, 10.0, group=grp)
            # Export-only (BeamNG forest item names); changing them never re-places instances
            self.define_property(f"{t} Item Types", str, d["types"], group=grp, affects_output=False,
                                 resource="forest_item", multi=True)
            if t == "Rocks":
                for label, (_a, default, lo, hi, export_only) in ROCK_FIELDS.items():
                    self.define_property(f"Rocks {label}", float, default, lo, hi, group=grp,
                                         affects_output=not export_only)
                self.define_property("Rocks Boulder Types", str, ROCK_BOULDERS, group=grp, affects_output=False,
                                     resource="forest_item", multi=True)

        self.foliage = FoliageSet()
        self.terrain_size = 1000.0
        self._placement_key = None
        self._has_placement = False   # a placement exists (computed or loaded), kept while locked
        self._moisture_cache = None  # (input_version, shape, field)

    # --- Parameters -------------------------------------------------------

    def tier_params(self):
        out = {}
        for t in TIERS:
            p = lambda k: self.get_property(f"{t} {k}")
            smin, smax = float(p("Scale Min")), float(p("Scale Max"))
            out[t] = FoliageTierParams(
                name=t, enabled=bool(p("Enabled")), density=float(p("Density /ha")),
                spacing=float(p("Spacing")), trunk_radius=float(p("Trunk Radius")),
                scale_min=min(smin, smax), scale_max=max(smin, smax), habitat=str(p("Habitat")),
                max_slope=float(p("Max Slope")), min_height=float(p("Min Height %")),
                max_height=float(p("Max Height %")), moisture_preference=float(p("Moisture Preference")),
                treeline=float(p("Treeline Effect")), item_types=_item_types(p("Item Types")),
                aspect_preference=float(p("Aspect Preference")),
                ground_materials=_parse_types(p("Ground Materials")),
                material_types=parse_material_types(p("Types by Material")),
                row_spacing=float(p("Row Spacing")), row_width=float(p("Row Width")))
            if t in SEEDING_DEFAULTS:
                out[t].seeding, out[t].seed_radius = float(p("Seeding")), float(p("Seed Radius"))
            if t == "Rocks":
                tp = out[t]
                for label, (attr, *_rest) in ROCK_FIELDS.items():
                    v = float(p(label))
                    setattr(tp, attr, v / 100.0 if label.endswith("%") else v)
                tp.boulder_types = _item_types(p("Boulder Types"))
        return out

    def params(self):
        g = self.get_property
        return FoliageParams(seed=int(g("Seed")), coverage=float(g("Forest Coverage %")) / 100.0,
                             patch_scale=float(g("Patch Scale")), edge_softness=float(g("Edge Softness")),
                             treeline=float(g("Treeline (Height %)")), treeline_fade=float(g("Treeline Fade %")),
                             road_clearance=float(g("Road Clearance")),
                             moisture_influence=float(g("Moisture Influence")),
                             sun_azimuth=float(g("Sun Azimuth")))

    # --- Pipeline ---------------------------------------------------------

    def _upstream_signature(self):
        """Keep Out masks and, for tiers limited to ground materials, the preceding Ground Covers."""
        sig = keep_out_signature(self)
        # Settlements thin the trees inside them (their Tree Density %) and keep fields clear
        sig += tuple((e.id, getattr(e, "signature", ""), e.get_property("Tree Density %"))
                     for e in self.preceding(EntityType.SETTLEMENT))
        if any(tp.ground_materials for tp in self.tier_params().values() if tp.enabled):
            sig += tuple((g.id, g._paint_key, g._revision) for g in self.preceding(EntityType.GROUND_COVER))
        return sig

    def ground_materials(self):
        """ground_material_map() of every enabled Ground Cover in the project (the exported material
        layers), for `Types by Material`."""
        root = self
        while root._parent is not None:
            root = root._parent
        out = []

        def walk(e):
            if not e.get_property("Enabled"):
                return
            if e.entity_type == EntityType.GROUND_COVER:
                out.append(e)
            for c in e.get_children():
                walk(c)
        walk(root)
        return ground_material_map(out)

    def preceding_road_entities(self):
        """Enabled road networks processed before this node (pre-order walk from the root)."""
        return self.preceding(EntityType.ROAD)

    def process(self, input_heightmap, mask=None, terrain_size=1000.0, input_version=None,
                mask_version=None, cancel=None):
        if cancel is not None and cancel():
            raise ProcessCancelled()
        if not self.get_property("Enabled"):
            return input_heightmap, input_version
        if input_heightmap is None:
            return input_heightmap, input_version

        epoch = self._dirty_epoch
        if self.get_property("Lock Placement") and self._has_placement:
            self._set_clean(epoch)
            return input_heightmap, input_version
        key = (input_version, mask_version, self._revision, float(terrain_size), tuple(input_heightmap.shape),
               self._upstream_signature())
        cacheable = input_version is not None and (mask is None or mask_version is not None)
        if not (cacheable and self._placement_key == key):
            self._cancel = cancel
            try:
                self._place(input_heightmap, mask, terrain_size, input_version if cacheable else None)
            finally:
                self._cancel = None
            self._placement_key = key if cacheable else None
        self._set_clean(epoch)
        # Pass-through: the heightmap and its version are unchanged
        return input_heightmap, input_version

    def _place(self, heightmap, mask, terrain_size, input_version):
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        mask_cpu = None if mask is None else np.asarray(to_cpu(mask), dtype=np.float32)

        mc = self._moisture_cache
        if input_version is not None and mc is not None and mc[0] == input_version and mc[1] == hm.shape:
            moisture = mc[2]
        else:
            moisture = with_erosion_flow(moisture_field(hm, min(256, hm.shape[0])),
                                         preceding_erosion_maps(self).get("flow"))
            self._moisture_cache = (input_version, hm.shape, moisture) if input_version is not None else None
        self.check_cancelled()

        params = self.params()
        roads = (RoadClearance.from_road_entities(self.preceding_road_entities(), params.road_clearance)
                 if self.get_property("Avoid Roads") else None)

        # Keep out of the water of preceding Water nodes (plus a clearance)
        from src.core.water import water_distance
        wd = water_distance(self.preceding(EntityType.WATER), hm.shape[0], terrain_size)
        if wd is not None:
            # + 1.5 cells: the mask is sampled bilinearly, so its 0..1 ramp (including the
            # diagonal neighbours of water cells) must lie on dry ground
            cell = float(terrain_size) / (hm.shape[0] - 1)
            dry = (wd > float(self.get_property("Water Clearance")) + 1.5 * cell).astype(np.float32)
            mask_cpu = dry if mask_cpu is None else mask_cpu * dry
        keep_out, _sig = keep_out_field(self, hm.shape[0])
        if keep_out is not None:
            mask_cpu = (1.0 - keep_out) if mask_cpu is None else mask_cpu * (1.0 - keep_out)
        from src.core.settlement import vegetation_field
        veg = vegetation_field(self.preceding(EntityType.SETTLEMENT), hm.shape[0], terrain_size)
        if veg is not None:
            mask_cpu = veg if mask_cpu is None else mask_cpu * veg
        tiers = self.tier_params()
        materials = None
        if any(tp.ground_materials for tp in tiers.values() if tp.enabled):
            materials = ground_material_map(self.preceding(EntityType.GROUND_COVER), hm.shape[0])

        def cancel():
            self.check_cancelled()

        result = place_foliage(hm, terrain_size, tiers, params, mask=mask_cpu, roads=roads,
                               cancel=cancel, moisture=moisture, materials=materials)
        self.foliage, self.terrain_size = result, float(terrain_size)
        self._has_placement = True

    # --- Locked placement, saved with the project -----------------------------

    def _data_path(self, project_path):
        import os
        return os.path.join(project_path, "foliage", f"foliage_{self.id}.npz")

    def save_data(self, project_path):
        import os
        path = self._data_path(project_path)
        if not (self.get_property("Lock Placement") and self._has_placement):
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        arrays = {"terrain_size": np.array(self.terrain_size)}
        if self.foliage.forest is not None:
            arrays["forest"] = np.asarray(self.foliage.forest)
        for name, tier in self.foliage.tiers.items():
            for f in ("xz", "yaw", "scale", "variant", "group"):
                arrays[f"tier|{name}|{f}"] = getattr(tier, f)
        for name, d in self.foliage.density.items():
            arrays[f"density|{name}"] = np.asarray(d)
        np.savez_compressed(path, **arrays)

    def load_data(self, project_path):
        import os
        path = self._data_path(project_path)
        if not os.path.exists(path):
            return
        try:
            with np.load(path) as z:
                tiers, density = {}, {}
                for key in z.files:
                    parts = key.split("|")
                    if parts[0] == "tier":
                        tiers.setdefault(parts[1], {})[parts[2]] = z[key]
                    elif parts[0] == "density":
                        density[parts[1]] = z[key]
                self.foliage = FoliageSet(tiers={n: FoliageTier(**cols) for n, cols in tiers.items()},
                                          density=density, forest=z["forest"] if "forest" in z.files else None)
                self.terrain_size = float(z["terrain_size"])
            self._has_placement = True
        except Exception as e:
            print(f"Failed to load the locked foliage placement: {e}")
