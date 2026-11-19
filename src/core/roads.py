"""
Road network data model.

Coordinates: roads live in terrain world space, x/z in [-size/2, size/2] (y is height),
matching TerrainData's mesh: pixel column = (x + size/2) / size * (N - 1).

Classes:
    A - main roads: wide, straight, gentle grades
    B - back roads: narrower, curvier, steeper
    C - trails: narrow, steep, hug the terrain
"""
from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np
from scipy.interpolate import splprep, splev

ROAD_CLASSES = ("A", "B", "C")

# Overlay colours (RGBA) per class
CLASS_COLORS = {
    "A": (1.0, 0.72, 0.15, 1.0),
    "B": (0.95, 0.95, 0.95, 1.0),
    "C": (0.62, 0.42, 0.25, 1.0),
}


@dataclass
class RoadClassParams:
    """Settings for one road class (built from RoadNetworkEntity properties)."""
    name: str
    enabled: bool = True
    count: int = 4                 # procedural destinations
    through_roads: int = 0         # extra destinations on the map edge (A roads)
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
    wear: dict = field(default_factory=lambda: {"A": 0.4, "B": 1.0, "C": 1.0})   # per class, x the rates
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


@dataclass
class BridgeParams:
    enabled: bool = True
    min_clearance: float = 6.0     # bridge where the ideal road is this far above the ground (m)
    max_span: float = 250.0        # longer gaps keep an embankment (m)
    abutment: float = 6.0          # span extension beyond the gap at each end (m)
    water_clearance: float = 3.0   # deck height above water (m)
    deck_depth: float = 1.5        # MeshRoad thickness (export)
    junction_gap: float = 30.0     # no bridge this close to a junction end (m)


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

    def length(self):
        return float(np.sum(np.linalg.norm(np.diff(self.points, axis=0), axis=1)))


@dataclass
class Destination:
    cls: str
    pos: tuple                             # world (x, z)
    manual: bool = False
    settlement: Optional[str] = None       # id of the settlement whose gate this is


@dataclass
class RoadNetwork:
    roads: list = field(default_factory=list)
    destinations: list = field(default_factory=list)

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
            })
        dests = [{"class": d.cls, "pos": [float(d.pos[0]), float(d.pos[1])], "manual": d.manual}
                 for d in self.destinations]
        return {"terrain_size": size, "roads": roads, "destinations": dests}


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
        rng = np.random.RandomState((int(seed) * 7919 + ord(road.cls) * 104729 + k * 31) % (2 ** 31))
        u = rng.uniform(-1.0, 1.0)
        w = p.width * (1.0 + p.width_variation * u)
        road.width = float(max(2.0, np.round(w * 4.0) / 4.0))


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
