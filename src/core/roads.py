"""
Road network data model.

Coordinates: roads live in terrain world space, x/z in [-size/2, size/2] (y is height),
matching TerrainData's mesh: pixel column = (x + size/2) / size * (N - 1).

Classes:
    A+ - highways: dual carriageways (two one-way roads with a median), very straight, gentle
    A  - main roads: wide, straight, gentle grades
    B  - back roads: narrower, curvier, steeper
    C  - trails: narrow, steep, hug the terrain
"""
from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np
from scipy.interpolate import splprep, splev

ROAD_CLASSES = ("A+", "A", "B", "C")
# 0 = most important. Unknown classes rank last.
CLASS_RANK = {"A+": 0, "A": 1, "B": 2, "C": 3}
# Seeds of the per-road width draw (ord() of the single-letter names, so existing widths don't change)
CLASS_SEED = {"A+": 72, "A": 65, "B": 66, "C": 67}

# Overlay colours (RGBA) per class
CLASS_COLORS = {
    "A+": (0.95, 0.25, 0.2, 1.0),
    "A": (1.0, 0.72, 0.15, 1.0),
    "B": (0.95, 0.95, 0.95, 1.0),
    "C": (0.62, 0.42, 0.25, 1.0),
}


def class_rank(cls):
    return CLASS_RANK.get(cls, len(CLASS_RANK))


def parse_classes(text):
    """Comma/space separated class list ("A+, A, B") -> tuple in ROAD_CLASSES order. A bare "A" never
    matches "A+" (the old substring test did)."""
    tokens = {t.strip().upper() for t in str(text or "").replace(";", ",").replace(" ", ",").split(",")}
    for t in list(tokens):
        if t and t not in ROAD_CLASSES and set(t) <= set("ABC"):
            tokens |= set(t)        # "ABC" written without separators
    return tuple(c for c in ROAD_CLASSES if c in tokens)


@dataclass
class RoadClassParams:
    """Settings for one road class (built from RoadNetworkEntity properties)."""
    name: str
    enabled: bool = True
    count: int = 4                 # procedural destinations
    through_roads: int = 0         # extra destinations on the map edge (A roads); A+: edge-to-edge highways
    spurs: int = 0                 # A+: highways from the map edge that continue as A roads inside it
    width: float = 6.0             # carriageway width (m); each road varies around it
    width_variation: float = 0.0   # +- fraction of `width` drawn per road
    shoulder: float = 1.0          # flat shoulder each side (m)
    max_grade: float = 0.08        # rise/run
    straightness: float = 0.5      # 0..1
    profile_smoothing: float = 20.0  # metres (vertical curve length scale)
    ditch_depth: float = 0.4       # metres, cut sections only
    decal_material: str = ""
    terrain_material: str = ""
    lanes: int = 2
    speed_limit: float = 0.0       # export: km/h on the AI road network (0 = let the game decide)
    centre_line: str = "None"      # export: None | Solid | Dashed | Double
    edge_lines: bool = False       # export: white lines along both edges
    # Export-only decals (BeamNG DecalRoads)
    unpaved: bool = False          # dirt/gravel: tracks dirt onto paved roads it joins
    overlay_material: str = ""     # wear/variation decal over the surface
    grass_edge_material: str = ""  # blend along the edges where the verge is grass
    dirt_edge_material: str = ""   # ... where it is bare ground (dry verges, cut banks)
    edge_width: float = 2.0        # edge blend decal width (m), centred on the surface edge
    # Mud sections (src/core/road_mud.py): rutted mud wallows on stretches of the class's roads
    mud_share: float = 0.0         # fraction of each road's length
    mud_length: float = 40.0       # mean section length (m)
    rut_depth: float = 0.35        # mean rut depth (m); holes reach 2x
    mud_terrain_material: str = "Mud"   # export: terrain material (MUD ground model) under the sections
    mud_material: str = "mud_large"     # export: mud surface decal
    rut_material: str = "mud_furrows"   # export: rut decal over it
    mud_puddle_material: str = "mud_water"  # export: muddy water in the holes and scattered puddles
    mud_puddles_per_km: float = 0.0     # export: scattered mud puddles outside the sections
    # Water crossed without a bridge: the road wades through on the bed (a ford) instead of a causeway
    fords: bool = False
    # Geometry: smallest corner radius (0 = from the width, hairpin_radius()); A+ never gets hairpins
    min_radius: float = 0.0
    # Junctions: the corners of a road's mouth on its parent are rounded with this radius (0 = square)
    corner_radius: float = 0.0
    # Lane-drop transition where a road of this class continues as a narrower one (m)
    taper_length: float = 60.0
    # Divided roads (A+): two one-way carriageways either side of a median. `width` is then the whole
    # paved width, 2 * (lanes * lane_width + hard_shoulder + inner_shoulder) + median_width, and `lanes`
    # counts the lanes of one carriageway.
    divided: bool = False
    lane_width: float = 3.5
    hard_shoulder: float = 3.0      # paved, right of travel
    inner_shoulder: float = 0.75    # paved, between the inner edge line and the median
    median_width: float = 3.5
    median_material: str = ""       # export: decal over the median (empty = the terrain paint shows)

    @property
    def carriageway_width(self):
        """Width of one carriageway of a divided road (lanes and both its paved shoulders)."""
        return self.lanes * self.lane_width + self.hard_shoulder + self.inner_shoulder

    @property
    def neighborhood(self):
        """Routing move set: more directions -> straighter possible paths."""
        if self.straightness >= 0.67:
            return 32
        if self.straightness >= 0.34:
            return 16
        return 8

    @property
    def grade_weight(self):
        """How strongly routing prefers gentle grades below max_grade."""
        return 1.0 + 4.0 * self.straightness



@dataclass
class EarthworkParams:
    fill_slope: float = 0.5        # embankment rise/run (0.5 = 1:2)
    cut_slope: float = 1.0         # cut rise/run
    max_width: float = 30.0        # max earthwork extent beyond the shoulder (m)
    camber: float = 0.02           # crown cross-fall (rise/run)
    max_depth: float = 8.0         # max cut/fill of the road profile vs. terrain (m)


@dataclass
class RoadDetailParams:
    """Export-only road wear decals (src/exporters/road_details.py)."""
    enabled: bool = True
    wear: dict = field(default_factory=lambda: {"A+": 0.3, "A": 0.4, "B": 1.0, "C": 1.0})  # per class, x the rates
    tyre_material: str = "AsphaltRoad_track_skidmarks"
    tyre_share: float = 0.35         # fraction of the lanes through tight bends that get marks
    tyre_radius: float = 40.0        # m: bends tighter than this
    crack_material: str = "m_asphalt_cracks_02"
    cracks_per_km: float = 10.0
    patch_decal: str = "m_asphalt_patches_01_decal"
    patches_per_km: float = 6.0
    patch_size: float = 2.5          # m
    pothole_decal: str = "Road_01_damage01"
    potholes_per_km: float = 3.0
    pothole_size: float = 1.2
    spill_decal: str = "road_01_tracks_large_decal_01d"
    spill_count: int = 3             # dirt traces per turning path at an unpaved junction
    spill_size: float = 5.0
    puddle_decal: str = "puddles_decal"
    puddles_per_km: float = 8.0      # on unpaved roads, gathered in the dips of the profile
    puddle_size: float = 2.5


# MeshRoad deck materials: opaque common-content mesh materials, always loaded. The engine's
# DefaultRoadMaterialTop/Other (the first defaults) render as "NO MATERIAL" in BeamNG 0.40, and the
# next ones (road1_concrete, concrete_plain) are translucent decal / alpha materials: see-through decks.
# Exports replace all of those with these.
BRIDGE_MATERIALS = {"top": "m_asphalt_new_01", "bottom": "ind_concrete", "side": "ind_concrete"}
LEGACY_BRIDGE_MATERIALS = ("defaultroadmaterialtop", "defaultroadmaterialother", "road1_concrete", "concrete_plain")


@dataclass
class BridgeParams:
    enabled: bool = True
    min_clearance: float = 6.0     # bridge where the ideal road is this far above the ground (m)
    max_span: float = 250.0        # longer gaps keep an embankment (m)
    abutment: float = 6.0          # span extension beyond the gap at each end (m)
    water_clearance: float = 3.0   # deck height above water (m)
    deck_depth: float = 1.5        # MeshRoad thickness (export)
    junction_gap: float = 30.0     # no bridge this close to a junction end (m)
    # Substructure (export / preview only, src/core/bridge_structures.py)
    supports: bool = True          # piers, girders, abutments and culverts under the deck
    pier_spacing: float = 30.0     # m between piers on viaducts and water crossings
    culvert_max_span: float = 15.0  # shorter spans over water become box culverts (m)


@dataclass
class Road:
    cls: str
    points: np.ndarray                     # (N, 2) world x/z, start -> end
    heights: Optional[np.ndarray] = None   # (N,) road surface height along points
    source: str = "auto"                   # "auto" | "manual"
    # If set, the END of this road joins road `join_road` at polyline parameter
    # `join_param` (segment index + fraction); its height is pinned there.
    join_road: Optional[int] = None
    join_param: Optional[float] = None
    # Bridge spans as inclusive (first, last) sample index ranges into points/heights.
    # The terrain is not carved there; exporters add a deck (MeshRoad).
    bridges: list = field(default_factory=list)
    # Carriageway width (m); None = the class width. Assigned per road from the class width
    # and its Width Variation.
    width: Optional[float] = None
    # Mud sections as inclusive (first, last) sample ranges (src/core/road_mud.py), and the seed of
    # their rut noise
    mud: list = field(default_factory=list)
    mud_seed: int = 0
    # If set, the START of this road joins road `start_join` (its height is pinned there too): ramps
    # leaving a carriageway, a road continuing another one (a transition), roundabout exits.
    start_join: Optional[int] = None
    start_param: Optional[float] = None
    # How each end meets its road: "T" (a junction on the side of it) or "continue" (the road carries
    # on as this one from that road's open end: a lane-drop transition, the wider road tapers)
    join_kind: str = "T"
    start_kind: str = "T"
    # "road" | "ramp" (one-way slip road of an interchange) | "ring" (roundabout, closed loop)
    kind: str = "road"
    one_way: bool = False                  # traffic runs start -> end only
    lanes: Optional[int] = None            # None = the class's lanes
    # Width changes along the road (set by the layout, resolved per sample by apply_tapers):
    # taper_start / taper_end = (width at that end (m), length (m)): the width eases (smoothstep) from
    # that value to the road's own over the length (lane drops, ramp tapers). flare_start / flare_end:
    # corner radius (m) of the junction mouth at that end (the surface fills the rounded corners).
    taper_start: Optional[tuple] = None
    taper_end: Optional[tuple] = None
    flare_start: float = 0.0
    flare_end: float = 0.0
    widths: Optional[np.ndarray] = None    # per-sample width (m), or None = constant `width`
    # Inclusive sample ranges where the profile must stay above a height: [(s0, s1, min height)] in
    # arc length (m) from the start (overpasses, roundabout plateaus); applied by compute_profiles.
    height_floor: list = field(default_factory=list)
    # Bridge spans forced by the layout (an overpass): [(s0, s1)] arc length (m) from the start
    forced_bridges: list = field(default_factory=list)
    # Arc-length ranges (m) where roadside barriers stop (ramp tapers, junction mouths): [(s0, s1, side)]
    # with side +1 left / -1 right of travel / 0 both / 2 the median
    barrier_gaps: list = field(default_factory=list)
    # Kind-specific layout data (ramps: where they run alongside their highway, the gore; rings: the
    # centre and radius)
    meta: dict = field(default_factory=dict)

    def length(self):
        return float(np.sum(np.linalg.norm(np.diff(self.points, axis=0), axis=1)))

    def copy(self):
        """A copy with its own arrays and lists (the layout cache hands out copies)."""
        import copy as _copy
        out = _copy.copy(self)
        for name in ("points", "heights", "widths"):
            v = getattr(self, name)
            setattr(out, name, None if v is None else np.array(v, copy=True))
        for name in ("bridges", "mud", "height_floor", "forced_bridges", "barrier_gaps"):
            setattr(out, name, list(getattr(self, name)))
        out.meta = dict(self.meta)
        return out


@dataclass
class Destination:
    cls: str
    pos: tuple                             # world (x, z)
    manual: bool = False
    settlement: Optional[str] = None       # id of the settlement whose gate this is


@dataclass
class Junction:
    """A junction the layout built on purpose (T-junctions of ordinary joins aren't listed):
    kind "X" (crossroads), "transition" (a road continuing as another class), "interchange" (a
    diamond between an A+ and the road crossing it), "roundabout". `roads`: indices of the roads it
    joins; `pos`: world (x, z); `params`: kind-specific values."""
    kind: str
    pos: tuple
    roads: list = field(default_factory=list)
    params: dict = field(default_factory=dict)


@dataclass
class RoadNetwork:
    roads: list = field(default_factory=list)
    destinations: list = field(default_factory=list)
    junctions: list = field(default_factory=list)

    def to_dict(self, size=None):
        """JSON-friendly representation (used by spline export)."""
        roads = []
        for r in self.roads:
            h = r.heights if r.heights is not None else np.zeros(len(r.points))
            roads.append({
                "class": r.cls,
                "source": r.source,
                "points": np.column_stack([r.points[:, 0], h, r.points[:, 1]]).round(3).tolist(),
                "join_road": r.join_road,
                "width": None if r.width is None else round(float(r.width), 3),
                "bridges": [[int(a), int(b)] for a, b in r.bridges],
                "mud": [[int(a), int(b)] for a, b in r.mud],
                "start_join": r.start_join,
                "join_kind": r.join_kind,
                "start_kind": r.start_kind,
                "kind": r.kind,
                "one_way": bool(r.one_way),
                "widths": None if r.widths is None else np.round(np.asarray(r.widths), 3).tolist(),
            })
        dests = [{"class": d.cls, "pos": [float(d.pos[0]), float(d.pos[1])], "manual": d.manual}
                 for d in self.destinations]
        juncs = [{"kind": j.kind, "pos": [float(j.pos[0]), float(j.pos[1])], "roads": [int(k) for k in j.roads]}
                 for j in self.junctions]
        return {"terrain_size": size, "roads": roads, "destinations": dests, "junctions": juncs}


def road_params(road, classes):
    """Class params of a road with its own carriageway width."""
    p = classes[road.cls]
    w = getattr(road, "width", None)
    return p if w is None or w == p.width else replace(p, width=float(w))


def assign_widths(roads, classes, seed):
    """
    Per-road carriageway widths: the class width +- its Width Variation, drawn per road (stable for a
    seed and road order), rounded to 0.25 m. Roads of the same class differ, as real ones do.
    """
    counters = {}
    for road in roads:
        p = classes.get(road.cls)
        if p is None:
            continue
        k = counters.get(road.cls, 0)
        counters[road.cls] = k + 1
        if p.width_variation <= 0:
            road.width = float(p.width)
            continue
        if road.kind != "road" or p.divided:
            # Ramps and rings have the width the layout gave them; divided roads their lane layout
            if road.width is None:
                road.width = float(p.width)
            continue
        rng = np.random.RandomState((int(seed) * 7919 + CLASS_SEED.get(road.cls, 90) * 104729 + k * 31)
                                    % (2 ** 31))
        u = rng.uniform(-1.0, 1.0)
        w = p.width * (1.0 + p.width_variation * u)
        road.width = float(max(2.0, np.round(w * 4.0) / 4.0))


def _smooth01(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def flare_extra(d, radius):
    """Extra width (both sides together) of a junction mouth whose corners are rounded with `radius`,
    at distance `d` (m) back from where the mouth meets the parent's edge: the two fillet arcs."""
    if radius <= 0:
        return np.zeros_like(np.asarray(d, np.float64))
    d = np.clip(np.asarray(d, np.float64), 0.0, radius)
    return 2.0 * (radius - np.sqrt(np.maximum(radius * radius - (radius - d) ** 2, 0.0)))


def taper_widths(road, base, s=None):
    """Per-sample widths of a road from its tapers and flares (None when it has none). `base`: the
    road's own width; `s`: arc lengths of its samples (default from its points)."""
    if road.taper_start is None and road.taper_end is None and not road.flare_start and not road.flare_end:
        return None
    if s is None:
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(road.points, axis=0), axis=1))])
    s = np.asarray(s, np.float64)
    total = float(s[-1]) if len(s) else 0.0
    w = np.full(len(s), float(base))
    for spec, dist in ((road.taper_start, s), (road.taper_end, total - s)):
        if spec is None:
            continue
        w_end, length = float(spec[0]), max(float(spec[1]), 1e-6)
        k = _smooth01(dist / length)        # 0 at the end, 1 a taper length in
        w = np.where(dist < length, w_end + (w - w_end) * k, w)
    for spec, dist in ((road.flare_start, s), (road.flare_end, total - s)):
        # a radius, or (radius, inset): the mouth's corners start `inset` m back from the end (the end
        # lies on the parent's centreline; the corners round off at its edge)
        radius, inset = (spec if isinstance(spec, (tuple, list)) else (spec, 0.0)) if spec else (0.0, 0.0)
        if radius and radius > 0:
            extra = flare_extra(np.maximum(dist - float(inset), 0.0), float(radius))
            if inset > 0:
                # Inside the parent the corners close again towards its centreline: kept at full width
                # there, the mouth (and the round cap carving and paint end it with) reached metres past
                # the parent's far edge
                extra = extra * _smooth01(dist / float(inset))
            w = w + extra
    return np.maximum(w, 0.0)


def _join_sine(road, parent, at_end=True):
    """|sin| of the angle at which `road` (its end, or its start) meets `parent`, at least 0.4."""
    pts = road.points if at_end else road.points[::-1]
    q = pts[-1]
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    back = pts[int(np.searchsorted(s, max(s[-1] - 8.0, 0.0)))]
    app = q - back
    app = app / max(np.linalg.norm(app), 1e-9)
    _jp, param = nearest_on_polyline(parent.points, q)
    k = int(np.clip(np.floor(param), 0, len(parent.points) - 2))
    t = parent.points[k + 1] - parent.points[k]
    t = t / max(np.linalg.norm(t), 1e-9)
    return max(abs(float(t[0] * app[1] - t[1] * app[0])), 0.4)


def set_junction_flares(network, classes):
    """Rounded corners at T-junction mouths: a road joining another (its end on the side of it) widens
    over its class's Corner Radius into fillets meeting the parent's edge. Not onto divided roads (only
    ramps meet them) nor for ramps and rings."""
    for road in network.roads:
        road.flare_start = road.flare_start if road.kind != "road" else 0.0
        road.flare_end = road.flare_end if road.kind != "road" else 0.0
    for road in network.roads:
        if road.kind != "road" or road.cls not in classes:
            continue
        r = float(getattr(classes[road.cls], "corner_radius", 0.0) or 0.0)
        if r <= 0:
            continue
        for attr, j, kind in (("flare_end", road.join_road, road.join_kind),
                              ("flare_start", road.start_join, road.start_kind)):
            if j is None or kind != "T" or not (0 <= j < len(network.roads)):
                continue
            parent = network.roads[j]
            if parent.cls not in classes or getattr(classes[parent.cls], "divided", False):
                continue
            pp = road_params(parent, classes)
            # no wider than the road is long; roundabout entries flare less (the ring curves away)
            length = road.length()
            rr = min(r, 0.3 * max(length - pp.width / 2.0, 0.0))
            if parent.kind == "ring":
                rr = min(rr, 0.35 * float(parent.meta.get("radius", 18.0)))
            if rr > 0.5:
                # the parent's edge lies half its width / sin(angle) back along an oblique road
                setattr(road, attr, (rr, pp.width / 2.0 / _join_sine(road, parent, attr == "flare_end")))


def road_widths(road, classes):
    """Width (m) at every sample of `road`: its per-sample widths, else its constant width."""
    if road.widths is not None and len(road.widths) == len(road.points):
        return np.asarray(road.widths, np.float64)
    return np.full(len(road.points), float(road_params(road, classes).width))


def continuations(network):
    """[(child index, child end, parent index, parent end)] of the network's transitions: a road whose
    end ("start"/"end") carries on from an end of another road. The parent end is the one nearer."""
    out = []
    for i, r in enumerate(network.roads):
        for end, j, kind in (("end", r.join_road, r.join_kind), ("start", r.start_join, r.start_kind)):
            if kind != "continue" or j is None or not (0 <= j < len(network.roads)):
                continue
            q = r.points[-1] if end == "end" else r.points[0]
            par = network.roads[j]
            pe = "start" if np.hypot(*(par.points[0] - q)) <= np.hypot(*(par.points[-1] - q)) else "end"
            out.append((i, end, j, pe))
    return out


def set_transition_tapers(network, classes):
    """At every transition the wider road narrows to the other's width over its class's Taper Length
    (lanes merge, a divided road's median closes): sets taper_start / taper_end. Call after
    assign_widths."""
    for road in network.roads:
        road.taper_start = road.taper_start if road.kind != "road" else None
        road.taper_end = road.taper_end if road.kind != "road" else None
    for i, ce, j, pe in continuations(network):
        child, parent = network.roads[i], network.roads[j]
        if child.cls not in classes or parent.cls not in classes:
            continue
        wc, wp = road_params(child, classes).width, road_params(parent, classes).width
        if abs(wc - wp) < 0.25:
            continue
        wide, wide_end, narrow_w = (parent, pe, wc) if wp > wc else (child, ce, wp)
        length = min(classes[wide.cls].taper_length, 0.45 * wide.length())
        if length < 1.0:
            continue
        if wide_end == "start":
            wide.taper_start = (narrow_w, length)
        else:
            wide.taper_end = (narrow_w, length)


def apply_tapers(network, classes):
    """Resolve every road's tapers and flares into per-sample `widths` (after compute_profiles, which
    resamples the points)."""
    for road in network.roads:
        if road.cls not in classes or len(road.points) < 2:
            road.widths = None
            continue
        prof = road.meta.get("width_profile") if road.meta else None
        if prof is not None:
            # widths the layout drew along the road (ramp tapers), by arc length
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(road.points, axis=0), axis=1))])
            road.widths = np.interp(s, np.asarray(prof[0]), np.asarray(prof[1]))
            continue
        road.widths = taper_widths(road, road_params(road, classes).width)


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def world_to_pixel(xz, size, n):
    """World (x, z) -> fractional pixel (col, row) on an n x n grid."""
    xz = np.asarray(xz, dtype=np.float64)
    return (xz + size / 2.0) / size * (n - 1)


def pixel_to_world(cr, size, n):
    cr = np.asarray(cr, dtype=np.float64)
    return cr / (n - 1) * size - size / 2.0


def resample_polyline(points, spacing):
    """Resample a polyline at (approximately) uniform arc-length spacing, keeping both ends."""
    points = np.asarray(points, dtype=np.float64)
    if len(points) < 2:
        return points.copy()
    seg = np.linalg.norm(np.diff(points, axis=0), axis=1)
    keep = np.concatenate([[True], seg > 1e-9])
    points = points[keep]
    if len(points) < 2:
        return points.copy()
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    n = max(2, int(np.ceil(s[-1] / spacing)) + 1)
    t = np.linspace(0.0, s[-1], n)
    return np.column_stack([np.interp(t, s, points[:, 0]), np.interp(t, s, points[:, 1])])


def spline_through(control_points, spacing):
    """Smooth curve through manual control points (cubic where possible), resampled."""
    pts = np.asarray(control_points, dtype=np.float64)
    # drop consecutive duplicates (splprep fails on them)
    if len(pts) > 1:
        keep = np.concatenate([[True], np.linalg.norm(np.diff(pts, axis=0), axis=1) > 1e-6])
        pts = pts[keep]
    if len(pts) < 2:
        return pts
    if len(pts) == 2:
        return resample_polyline(pts, spacing)
    k = min(3, len(pts) - 1)
    try:
        tck, _ = splprep([pts[:, 0], pts[:, 1]], s=0, k=k)
        length = np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1))
        u = np.linspace(0.0, 1.0, max(8, int(length / spacing) * 2))
        dense = np.column_stack(splev(u, tck))
        return resample_polyline(dense, spacing)
    except Exception:
        return resample_polyline(pts, spacing)


def nearest_on_polyline(points, p):
    """Closest point on polyline to p. Returns (point, param) with param = seg index + t."""
    a = points[:-1]
    b = points[1:]
    ab = b - a
    denom = np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-12)
    t = np.clip(np.einsum("ij,ij->i", np.asarray(p) - a, ab) / denom, 0.0, 1.0)
    proj = a + ab * t[:, None]
    i = int(np.argmin(np.einsum("ij,ij->i", proj - p, proj - p)))
    return proj[i], i + float(t[i])


def value_at_param(values, param):
    """Linear interpolation of per-point values at polyline parameter (seg index + t)."""
    i = int(np.clip(np.floor(param), 0, len(values) - 2))
    t = param - i
    return float(values[i] * (1.0 - t) + values[i + 1] * t)
