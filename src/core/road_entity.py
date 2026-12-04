"""RoadNetworkEntity: generates an A/B/C road network and carves it into the terrain."""
import copy

import numpy as np

from src.core.backend import to_cpu, to_device
from src.core.scene import Entity, EntityType
from src.core.roads import (ROAD_CLASSES, RoadClassParams, EarthworkParams, BridgeParams, RoadDetailParams,
                            BRIDGE_MATERIALS, RoadNetwork, Road, assign_widths, apply_tapers, set_transition_tapers,
                            set_junction_flares)
from src.core.road_generation import generate_layout, compute_profiles
from src.core.road_carving import carve_roads
from src.core.road_mud import plan_mud, mud_field

CLASS_LABELS = {"A+": "A+ Roads (Highway)", "A": "A Roads (Main)", "B": "B Roads (Back)",
                "C": "C Roads (Trails)"}

# Properties only ordinary (undivided) classes have
_UNDIVIDED_ONLY = ("Width", "Width Variation %", "Centre Line", "Unpaved", "Mud %", "Mud Length", "Rut Depth",
                   "Mud Puddles /km", "Fords")

CLASS_DEFAULTS = {
    # Highways: two one-way carriageways and a median, as BeamNG's Road Architect profile Hwy_2W_2L
    # (lanes 3.5 m, hard shoulder 3 m, central reservation 2 x 1.75 m). Off by default.
    "A+": dict(enabled=False, count=0, through=1, width=25.0, width_var=0.0, shoulder=1.5, grade=5.0,
               straightness=1.0, smoothing=150.0, ditch=0.6, decal="road_asphalt_2lane_west_coast_usa",
               overlay="AsphaltRoad_variation_01", grass_edge="ECA_road_edge_grass",
               dirt_edge="ECA_road_edge_dirt", edge_width=2.0, unpaved=False,
               terrain="Asphalt", lanes=2, centre="None", edges=True, speed=110.0, wear=0.3,
               min_radius=400.0, corner=0.0, taper=250.0, lane_width=3.5, hard=3.0, inner=0.75, median=3.5,
               median_material="road_asphalt_2lane_west_coast_usa"),
    # Surface decals are full-coverage textures; the overlays add lane wear / tyre tracks on top
    # (AsphaltRoad_variation_* alone are ~10% opaque overlays meant for terrain-painted asphalt).
    "A": dict(count=4, through=2, width=8.0, width_var=15.0, shoulder=1.5, grade=6.0, straightness=0.9,
              smoothing=80.0, ditch=0.6, decal="road_asphalt_2lane_west_coast_usa",
              overlay="AsphaltRoad_variation_two_way", grass_edge="ECA_road_edge_grass",
              dirt_edge="ECA_road_edge_dirt", edge_width=2.0, unpaved=False,
              terrain="Asphalt", lanes=2, centre="Double", edges=True, speed=80.0, wear=0.4,
              min_radius=0.0, corner=12.0, taper=60.0),
    "B": dict(count=8, through=0, width=5.5, width_var=15.0, shoulder=0.75, grade=10.0, straightness=0.5,
              smoothing=50.0, ditch=0.4, decal="road_asphalt_light", overlay="AsphaltRoad_variation_01",
              grass_edge="ECA_road_edge_grass", dirt_edge="ECA_road_edge_dirt", edge_width=1.6, unpaved=False,
              terrain="asphalt2", lanes=2, centre="Dashed", edges=True, speed=60.0, wear=1.0,
              min_radius=0.0, corner=9.0, taper=40.0),
    "C": dict(count=10, through=0, width=3.0, width_var=20.0, shoulder=0.3, grade=18.0, straightness=0.15,
              smoothing=4.0, ditch=0.0, decal="m_dirt_variation_04_east_coast_usa", overlay="dirt_tiretracks",
              grass_edge="dirt_road_edge_grassy_d", dirt_edge="", edge_width=1.2, unpaved=True,
              terrain="Dirt", lanes=0, centre="None", edges=False, speed=30.0, wear=1.0,
              min_radius=0.0, corner=5.0, taper=20.0),
}


def divided_width(lanes, lane_width, hard, inner, median):
    """Whole paved width of a divided road."""
    return 2.0 * (lanes * lane_width + hard + inner) + median

CENTRE_LINES = ["None", "Solid", "Dashed", "Double"]

# "Settlements + Manual": settlements, hand-placed roads and A through roads; no random destinations
MODES = ["Procedural + Manual", "Settlements + Manual", "Manual Only"]


class RoadNetworkEntity(Entity):
    """
    Pipeline node: takes the heightmap, lays out a road network (procedural and/or
    hand-placed), and carves it in. Results are also kept on the entity for the viewport
    overlay and exporters: `network` (RoadNetwork with 3D centrelines) and `road_masks`
    ({"A"/"B"/"C": uint8 coverage}).

    Under a Mask, the mask restricts where destinations and routes go (it doesn't
    blend the carving).
    """

    def __init__(self, name="Road Network"):
        super().__init__(name, entity_type=EntityType.ROAD)
        if name in ("Road Network", "New Road Network"):
            self.set_name_automatic("Road Network")

        self.define_property("Seed", int, 1, 0, 99999, group="General")
        self.define_property("Mode", str, MODES[0], options=MODES, group="General")
        self.define_property("Routing Resolution", str, "256", options=["128", "256", "512"],
                             group="General")
        self.define_property("Lock Layout", bool, False, group="General")
        # Routing cost multiplier for crossing water from preceding Water nodes
        self.define_property("Water Crossing Cost", float, 20.0, 0.0, 500.0, group="General")

        for c in ROAD_CLASSES:
            d, g = CLASS_DEFAULTS[c], CLASS_LABELS[c]
            divided = c == "A+"
            self.define_property(f"{c} Enabled", bool, d.get("enabled", True), group=g)
            self.define_property(f"{c} Count", int, d["count"], 0, 100, group=g)
            if c in ("A+", "A"):
                self.define_property(f"{c} Through Roads", int, d["through"], 0, 12, group=g)
            if divided:
                # Highways that run from the map edge to the largest town, where they continue as A roads
                self.define_property("A+ Spurs", int, 0, 0, 6, group=g)
                self.define_property("A+ Lanes", int, d["lanes"], 1, 4, group=g, label="Lanes per Direction")
                self.define_property("A+ Lane Width", float, d["lane_width"], 2.5, 5.0, group=g)
                self.define_property("A+ Hard Shoulder", float, d["hard"], 0.0, 5.0, group=g)
                self.define_property("A+ Inner Shoulder", float, d["inner"], 0.0, 3.0, group=g)
                self.define_property("A+ Median Width", float, d["median"], 0.5, 40.0, group=g)
            else:
                self.define_property(f"{c} Width", float, d["width"], 1.0, 30.0, group=g)
                # Each road's width is drawn within +- this % of the class width
                self.define_property(f"{c} Width Variation %", float, d["width_var"], 0.0, 50.0, group=g)
            self.define_property(f"{c} Shoulder", float, d["shoulder"], 0.0, 5.0, group=g)
            self.define_property(f"{c} Max Grade %", float, d["grade"], 1.0, 100.0, group=g)
            self.define_property(f"{c} Straightness", float, d["straightness"], 0.0, 1.0, group=g)
            self.define_property(f"{c} Profile Smoothing", float, d["smoothing"], 0.0, 300.0, group=g)
            self.define_property(f"{c} Ditch Depth", float, d["ditch"], 0.0, 3.0, group=g)
            if divided:
                self.define_property("A+ Min Curve Radius", float, d["min_radius"], 50.0, 3000.0, group=g)
            else:
                # Rounded corners where a road of this class joins another (0 = square mouth)
                self.define_property(f"{c} Corner Radius", float, d["corner"], 0.0, 40.0, group=g)
            # Where a road of this class continues as a narrower one: length of the lane-drop taper
            self.define_property(f"{c} Taper Length", float, d["taper"], 5.0, 1000.0, group=g)
            # Export-only (BeamNG)
            self.define_property(f"{c} Decal Material", str, d["decal"], group=g, affects_output=False,
                                 resource="decal_material")
            self.define_property(f"{c} Overlay Material", str, d["overlay"], group=g, affects_output=False,
                                 resource="decal_material")
            self.define_property(f"{c} Grass Edge Material", str, d["grass_edge"], group=g, affects_output=False,
                                 resource="decal_material")
            self.define_property(f"{c} Dirt Edge Material", str, d["dirt_edge"], group=g, affects_output=False,
                                 resource="decal_material")
            self.define_property(f"{c} Edge Decal Width", float, d["edge_width"], 0.2, 6.0, group=g,
                                 affects_output=False)
            if divided:
                # Decal over the median between the carriageways (empty: the terrain paint shows)
                self.define_property("A+ Median Material", str, d["median_material"], group=g,
                                     affects_output=False, resource="decal_material")
            else:
                self.define_property(f"{c} Unpaved", bool, d["unpaved"], group=g, affects_output=False)
            self.define_property(f"{c} Terrain Material", str, d["terrain"], group=g, affects_output=False,
                                 resource="terrain_material")
            if not divided:
                self.define_property(f"{c} Lanes", int, d["lanes"], 0, 8, group=g, affects_output=False)
            self.define_property(f"{c} Speed Limit", float, d["speed"], 0.0, 200.0, group=g, affects_output=False)
            if not divided:
                self.define_property(f"{c} Centre Line", str, d["centre"], options=CENTRE_LINES, group=g,
                                     affects_output=False)
            self.define_property(f"{c} Edge Lines", bool, d["edges"], group=g, affects_output=False)
            # Scales the Road Detail cracks, patches and potholes on this class's paved roads
            self.define_property(f"{c} Wear", float, d["wear"], 0.0, 5.0, group=g, affects_output=False)
            if divided:
                continue
            # Mud sections (src/core/road_mud.py): % of each road's length turned into rutted mud
            self.define_property(f"{c} Mud %", float, 0.0, 0.0, 100.0, group=g)
            self.define_property(f"{c} Mud Length", float, 40.0, 18.0, 400.0, group=g)
            self.define_property(f"{c} Rut Depth", float, 0.35, 0.0, 1.5, group=g)
            # Export-only: muddy water puddles scattered along the rest of the road
            self.define_property(f"{c} Mud Puddles /km", float, 0.0, 0.0, 200.0, group=g, affects_output=False)
            # Water crossed without a bridge: wade through on the bed (off-road fords) instead of a causeway
            self.define_property(f"{c} Fords", bool, False, group=g)

        # Export-only materials of the mud sections (BeamNG): the terrain material sets the ground model
        g = "Mud"
        self.define_property("Mud Terrain Material", str, "Mud", group=g, affects_output=False,
                             resource="terrain_material")
        self.define_property("Mud Decal Material", str, "mud_large", group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Rut Decal Material", str, "mud_furrows", group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Mud Puddle Material", str, "mud_water", group=g, affects_output=False,
                             resource="decal_material")

        # Diamond interchanges between highways (A+) and the A roads crossing them on a bridge
        from src.core.road_junctions import InterchangeParams
        ip, g = InterchangeParams(), "Interchanges"
        self.define_property("Interchanges", bool, ip.enabled, group=g)
        self.define_property("Interchange Spacing", float, ip.spacing, 800.0, 20000.0, group=g)
        self.define_property("Interchange Clearance", float, ip.clearance, 3.0, 15.0, group=g)
        self.define_property("Interchange Ramp Width", float, ip.ramp_width, 3.0, 8.0, group=g)

        # Junctions of the A/B network: crossroads where two side roads meet a road opposite each other,
        # roundabouts at some A/A and A/B junctions on level ground
        from src.core.road_junctions import JunctionParams
        jp, g = JunctionParams(), "Junctions"
        self.define_property("Crossroads Snap", float, jp.crossroads_snap, 0.0, 100.0, group=g)
        self.define_property("Roundabouts %", float, jp.roundabout_share * 100.0, 0.0, 100.0, group=g)
        self.define_property("Roundabout Radius", float, jp.roundabout_radius, 10.0, 40.0, group=g)
        self.define_property("Roundabout Width", float, jp.ring_width, 4.0, 12.0, group=g)

        self.define_property("Fill Slope", float, 0.5, 0.1, 3.0, group="Earthworks")
        self.define_property("Cut Slope", float, 1.0, 0.1, 5.0, group="Earthworks")
        self.define_property("Max Earthwork Width", float, 30.0, 2.0, 200.0, group="Earthworks")
        self.define_property("Camber %", float, 2.0, 0.0, 8.0, group="Earthworks")
        self.define_property("Max Cut/Fill", float, 8.0, 0.5, 100.0, group="Earthworks")

        b, g = BridgeParams(), "Bridges"
        self.define_property("Bridges", bool, b.enabled, group=g)
        self.define_property("Bridge Min Clearance", float, b.min_clearance, 1.0, 200.0, group=g)
        self.define_property("Bridge Max Span", float, b.max_span, 10.0, 5000.0, group=g)
        self.define_property("Bridge Abutment", float, b.abutment, 0.0, 100.0, group=g)
        self.define_property("Bridge Water Clearance", float, b.water_clearance, 0.0, 50.0, group=g)
        # Export-only (BeamNG MeshRoad deck)
        self.define_property("Bridge Deck Depth", float, b.deck_depth, 0.1, 10.0, group=g, affects_output=False)
        self.define_property("Bridge Top Material", str, BRIDGE_MATERIALS["top"], group=g, affects_output=False,
                             resource="material")
        self.define_property("Bridge Bottom Material", str, BRIDGE_MATERIALS["bottom"], group=g,
                             affects_output=False, resource="material")
        self.define_property("Bridge Side Material", str, BRIDGE_MATERIALS["side"], group=g,
                             affects_output=False, resource="material")
        # Export-only substructure, built in the Side / Bottom materials
        self.define_property("Bridge Supports", bool, b.supports, group=g, affects_output=False)
        self.define_property("Pier Spacing", float, b.pier_spacing, 10.0, 100.0, group=g, affects_output=False)
        self.define_property("Culvert Max Span", float, b.culvert_max_span, 0.0, 40.0, group=g,
                             affects_output=False)

        # Export-only (BeamNG DecalRoad line markings)
        g = "Markings"
        self.define_property("Centre Solid Material", str, "m_line_yellow", group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Centre Dashed Material", str, "m_line_white_discontinue", group=g,
                             affects_output=False, resource="decal_material")
        self.define_property("Edge Line Material", str, "m_line_white", group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Line Width", float, 0.15, 0.05, 1.0, group=g, affects_output=False)
        # A line across the approach lane where a marked road meets another (empty: none)
        self.define_property("Give-way Line Material", str, "m_line_white", group=g, affects_output=False,
                             resource="decal_material")
        # Chevron bars in the wedge where an interchange ramp parts from (or joins) the highway
        self.define_property("Gore Material", str, "m_line_white", group=g,
                             affects_output=False, resource="decal_material")
        # Dirt tracked onto paved roads where an unpaved road joins them
        self.define_property("Junction Dirt Material", str, "dirt_road_flows", group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Junction Dirt Length", float, 25.0, 0.0, 200.0, group=g, affects_output=False)

        # Export-only (BeamNG): wear generated from the network (src/exporters/road_details.py)
        g, dp = "Road Detail", RoadDetailParams()
        self.define_property("Road Detail", bool, dp.enabled, group=g, affects_output=False)
        self.define_property("Tyre Mark Material", str, dp.tyre_material, group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Tyre Marks %", float, dp.tyre_share * 100.0, 0.0, 100.0, group=g,
                             affects_output=False)
        self.define_property("Tyre Mark Bend Radius", float, dp.tyre_radius, 10.0, 300.0, group=g,
                             affects_output=False)
        self.define_property("Crack Material", str, dp.crack_material, group=g, affects_output=False,
                             resource="decal_material")
        self.define_property("Cracks /km", float, dp.cracks_per_km, 0.0, 200.0, group=g, affects_output=False)
        self.define_property("Patch Decal", str, dp.patch_decal, group=g, affects_output=False, resource="decal")
        self.define_property("Patches /km", float, dp.patches_per_km, 0.0, 200.0, group=g, affects_output=False)
        self.define_property("Patch Size", float, dp.patch_size, 0.3, 10.0, group=g, affects_output=False)
        self.define_property("Pothole Decal", str, dp.pothole_decal, group=g, affects_output=False,
                             resource="decal")
        self.define_property("Potholes /km", float, dp.potholes_per_km, 0.0, 200.0, group=g, affects_output=False)
        self.define_property("Pothole Size", float, dp.pothole_size, 0.2, 5.0, group=g, affects_output=False)
        self.define_property("Dirt Spill Decal", str, dp.spill_decal, group=g, affects_output=False,
                             resource="decal")
        self.define_property("Dirt Spills", int, dp.spill_count, 0, 20, group=g, affects_output=False)
        self.define_property("Dirt Spill Size", float, dp.spill_size, 0.5, 20.0, group=g, affects_output=False)
        self.define_property("Puddle Decal", str, dp.puddle_decal, group=g, affects_output=False, resource="decal")
        self.define_property("Puddles /km", float, dp.puddles_per_km, 0.0, 200.0, group=g, affects_output=False)
        self.define_property("Puddle Size", float, dp.puddle_size, 0.3, 10.0, group=g, affects_output=False)

        # Hand-placed data: control points in world x/z
        self.manual = {"roads": [], "destinations": []}
        self._manual_revision = 0

        # Results (replaced atomically by the worker thread)
        self.network = RoadNetwork()
        self.road_masks = {}
        self.mud_mask = None       # float (N, N) 0..1: soft mask of the mud sections (Mud Sections feature)
        self.terrain_size = 1000.0
        self.water_level = None    # preceding Water nodes' surface grid (NaN dry), for bridge supports
        self._layout_cache = None  # (key, RoadNetwork without heights)

    # --- Parameters -------------------------------------------------------

    def class_params(self):
        out = {}
        for c in ROAD_CLASSES:
            def p(k, default=None, c=c):
                name = f"{c} {k}"
                return self.get_property(name) if name in self.properties else default
            divided = c == "A+"
            kw = {}
            if divided:
                lanes, lw = int(p("Lanes")), float(p("Lane Width"))
                hard, inner, median = float(p("Hard Shoulder")), float(p("Inner Shoulder")), float(p("Median Width"))
                kw = dict(divided=True, spurs=int(p("Spurs", 0)),
                          lane_width=lw, hard_shoulder=hard, inner_shoulder=inner, median_width=median,
                          median_material=str(p("Median Material")), min_radius=float(p("Min Curve Radius")),
                          width=divided_width(lanes, lw, hard, inner, median), width_variation=0.0,
                          centre_line="None", unpaved=False)
            else:
                kw = dict(width=float(p("Width")), width_variation=float(p("Width Variation %")) / 100.0,
                          centre_line=str(p("Centre Line")), unpaved=bool(p("Unpaved")),
                          corner_radius=float(p("Corner Radius", 0.0)),
                          mud_share=float(p("Mud %")) / 100.0, mud_length=float(p("Mud Length")),
                          rut_depth=float(p("Rut Depth")), mud_puddles_per_km=float(p("Mud Puddles /km")),
                          fords=bool(p("Fords", False)))
            out[c] = RoadClassParams(
                name=c, enabled=bool(p("Enabled")), count=int(p("Count")),
                through_roads=int(p("Through Roads", 0)),
                shoulder=float(p("Shoulder")),
                max_grade=float(p("Max Grade %")) / 100.0, straightness=float(p("Straightness")),
                profile_smoothing=float(p("Profile Smoothing")), ditch_depth=float(p("Ditch Depth")),
                decal_material=str(p("Decal Material")), terrain_material=str(p("Terrain Material")),
                lanes=int(p("Lanes")), speed_limit=float(p("Speed Limit")), edge_lines=bool(p("Edge Lines")),
                overlay_material=str(p("Overlay Material")),
                grass_edge_material=str(p("Grass Edge Material")), dirt_edge_material=str(p("Dirt Edge Material")),
                edge_width=float(p("Edge Decal Width")), taper_length=float(p("Taper Length")),
                mud_terrain_material=str(self.get_property("Mud Terrain Material")),
                mud_material=str(self.get_property("Mud Decal Material")),
                rut_material=str(self.get_property("Rut Decal Material")),
                mud_puddle_material=str(self.get_property("Mud Puddle Material")), **kw)
        return out

    def bridge_params(self):
        g = self.get_property
        return BridgeParams(enabled=bool(g("Bridges")), min_clearance=float(g("Bridge Min Clearance")),
                            max_span=float(g("Bridge Max Span")), abutment=float(g("Bridge Abutment")),
                            water_clearance=float(g("Bridge Water Clearance")),
                            deck_depth=float(g("Bridge Deck Depth")), supports=bool(g("Bridge Supports")),
                            pier_spacing=float(g("Pier Spacing")),
                            culvert_max_span=float(g("Culvert Max Span")))

    def interchange_params(self):
        from src.core.road_junctions import InterchangeParams
        g = self.get_property
        return InterchangeParams(enabled=bool(g("Interchanges")), spacing=float(g("Interchange Spacing")),
                                 clearance=float(g("Interchange Clearance")),
                                 deck_depth=float(g("Bridge Deck Depth")),
                                 ramp_width=float(g("Interchange Ramp Width")))

    def junction_params(self):
        from src.core.road_junctions import JunctionParams
        g = self.get_property
        return JunctionParams(crossroads_snap=float(g("Crossroads Snap")),
                              roundabout_share=float(g("Roundabouts %")) / 100.0,
                              roundabout_radius=float(g("Roundabout Radius")),
                              ring_width=float(g("Roundabout Width")), seed=int(g("Seed")))

    def bridge_materials(self):
        return {k: str(self.get_property(f"Bridge {k.title()} Material")) for k in ("top", "bottom", "side")}

    def marking_materials(self):
        g = self.get_property
        return {"centre_solid": str(g("Centre Solid Material")), "centre_dashed": str(g("Centre Dashed Material")),
                "edge": str(g("Edge Line Material")), "width": float(g("Line Width")),
                "gore": str(g("Gore Material")), "give_way": str(g("Give-way Line Material")),
                "junction_dirt": str(g("Junction Dirt Material")),
                "junction_dirt_length": float(g("Junction Dirt Length"))}

    def cache_inputs(self):
        from src.core.foliage import keep_out_signature
        return keep_out_signature(self), self._settlement_signature()

    def preceding_settlements(self):
        """Settlement records of the Settlement nodes processed before this node."""
        out = []
        for e in self.preceding(EntityType.SETTLEMENT):
            out += list(getattr(e, "settlements", []) or [])
        return out

    def _settlement_signature(self):
        return tuple((e.id, getattr(e, "signature", "")) for e in self.preceding(EntityType.SETTLEMENT))

    def detail_params(self):
        g = self.get_property
        return RoadDetailParams(
            enabled=bool(g("Road Detail")), wear={c: float(g(f"{c} Wear")) for c in ROAD_CLASSES},
            tyre_material=str(g("Tyre Mark Material")), tyre_share=float(g("Tyre Marks %")) / 100.0,
            tyre_radius=float(g("Tyre Mark Bend Radius")),
            crack_material=str(g("Crack Material")), cracks_per_km=float(g("Cracks /km")),
            patch_decal=str(g("Patch Decal")), patches_per_km=float(g("Patches /km")),
            patch_size=float(g("Patch Size")),
            pothole_decal=str(g("Pothole Decal")), potholes_per_km=float(g("Potholes /km")),
            pothole_size=float(g("Pothole Size")),
            spill_decal=str(g("Dirt Spill Decal")), spill_count=int(g("Dirt Spills")),
            spill_size=float(g("Dirt Spill Size")),
            puddle_decal=str(g("Puddle Decal")), puddles_per_km=float(g("Puddles /km")),
            puddle_size=float(g("Puddle Size")))

    def earthwork_params(self):
        return EarthworkParams(fill_slope=float(self.get_property("Fill Slope")),
                               cut_slope=float(self.get_property("Cut Slope")),
                               max_width=float(self.get_property("Max Earthwork Width")),
                               camber=float(self.get_property("Camber %")) / 100.0,
                               max_depth=float(self.get_property("Max Cut/Fill")))

    def _routing_signature(self):
        names = ["Seed", "Mode", "Routing Resolution", "A Through Roads", "Water Crossing Cost",
                 "A+ Through Roads", "A+ Spurs", "A+ Min Curve Radius", "A+ Lanes", "A+ Lane Width",
                 "A+ Hard Shoulder", "A+ Inner Shoulder", "A+ Median Width", "Bridge Deck Depth"]
        names += [n for n in self.properties if n.startswith(("Interchange", "Roundabout", "Crossroads"))
                  and self.properties[n].get("affects_output", True)]
        for c in ROAD_CLASSES:
            names += [f"{c} Enabled", f"{c} Count", f"{c} Max Grade %", f"{c} Straightness", f"{c} Taper Length"]
            if c != "A+":
                names.append(f"{c} Corner Radius")
        return tuple(self.get_property(n) for n in names)

    # --- Manual data ------------------------------------------------------

    def get_extra_data(self):
        return copy.deepcopy(self.manual)

    def set_extra_data(self, data):
        self.set_manual_data(data)

    def set_manual_data(self, data):
        data = data or {}
        self.manual = {
            "roads": [{"cls": r["cls"], "points": [list(map(float, p)) for p in r["points"]]}
                      for r in data.get("roads", [])],
            "destinations": [{"cls": d["cls"], "pos": list(map(float, d["pos"]))}
                             for d in data.get("destinations", [])],
        }
        self._manual_revision += 1
        self.invalidate()

    # --- Processing -------------------------------------------------------

    def on_process(self, heightmap, mask, terrain_size):
        classes = self.class_params()
        hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
        mask_cpu = None if mask is None else np.asarray(to_cpu(mask), dtype=np.float32)
        # Keep Out masks: no destinations there, routes pay to cross (like outside a parent mask)
        from src.core.foliage import keep_out_field
        keep_out, keep_sig = keep_out_field(self, hm.shape[0])
        if keep_out is not None:
            mask_cpu = (1.0 - keep_out) if mask_cpu is None else mask_cpu * (1.0 - keep_out)
        # Settlements: their streets join the network and routes come in through their gates (the
        # footprints cost like outside the mask, so roads don't plough through the blocks)
        settlements = self.preceding_settlements()
        settle_sig = self._settlement_signature()
        if settlements:
            from src.core.settlement import footprint_field, fields_field
            # Fields cost a little too: roads run along their edges rather than across them
            inside = np.maximum(footprint_field(settlements, hm.shape[0], terrain_size, scale=0.95),
                                0.15 * fields_field(settlements, hm.shape[0], terrain_size))
            mask_cpu = (1.0 - inside) if mask_cpu is None else mask_cpu * (1.0 - inside)

        locked = bool(self.get_property("Lock Layout"))
        input_version = getattr(self, "_process_input_version", None)
        mask_version = getattr(self, "_process_mask_version", None)
        cacheable = (locked or input_version is not None) and (mask is None or mask_version is not None)
        waters = self.preceding(EntityType.WATER)
        water_sig = tuple((w.id, w._revision) for w in waters)
        key = (None if locked else input_version, mask_version, self._routing_signature(),
               self._manual_revision, hm.shape, float(terrain_size), water_sig, keep_sig, settle_sig)
        from src.core.water import merge_water
        level, wet = merge_water(waters, min(hm.shape[0], 1024))

        if cacheable and self._layout_cache is not None and self._layout_cache[0] == key:
            layout = self._layout_cache[1]
        else:
            layout = generate_layout(
                hm, terrain_size, classes, seed=int(self.get_property("Seed")),
                routing_res=int(self.get_property("Routing Resolution")),
                manual_roads=self.manual["roads"],
                manual_destinations=self.manual["destinations"],
                procedural=self.get_property("Mode") != MODES[2],
                random_destinations=self.get_property("Mode") == MODES[0],
                settlements=settlements,
                mask=mask_cpu, cancel=self.check_cancelled,
                water=None if wet is None else wet.astype(np.float32),
                water_cost=float(self.get_property("Water Crossing Cost")),
                interchanges=self.interchange_params(), junctions=self.junction_params())
            self._layout_cache = (key, layout) if cacheable else None

        # Profiles follow the current terrain even when the layout is locked/cached
        network = RoadNetwork(roads=[r.copy() for r in layout.roads], destinations=list(layout.destinations),
                              junctions=list(layout.junctions))
        for r in network.roads:
            r.heights, r.bridges, r.join_param, r.start_param, r.widths = None, [], None, None, None
            if r.kind == "road" and not classes.get(r.cls, RoadClassParams(r.cls)).divided:
                r.width = None
        assign_widths(network.roads, classes, int(self.get_property("Seed")))
        set_transition_tapers(network, classes)
        set_junction_flares(network, classes)
        earthworks = self.earthwork_params()
        compute_profiles(network, hm, terrain_size, classes, max_deviation=earthworks.max_depth,
                         cancel=self.check_cancelled, bridge=self.bridge_params(), water_level=level)
        apply_tapers(network, classes)
        plan_mud(network, classes, int(self.get_property("Seed")))
        self.check_cancelled()
        carved, masks = carve_roads(hm, terrain_size, network, classes, earthworks)

        heightmap[:] = to_device(carved)
        self.mud_mask = (mud_field(network, classes, terrain_size, hm.shape[0])
                         if any(r.mud for r in network.roads) else None)
        self.network, self.road_masks, self.terrain_size = network, masks, float(terrain_size)
        self.water_level = level        # preceding Water nodes' surface (NaN dry): bridge supports
