"""
Procedural foliage placement (CPU, NumPy/SciPy).

Five fixed tiers are placed in order -- canopy trees, small trees, shrubs, rocks, ground
clutter -- each later tier keeping clear of the trunks of the earlier ones. Placement is driven by:

- a forest-patch field: fBm value noise biased by site suitability (moisture, gentle slope,
  below the treeline), thresholded so `coverage` of the allowed area is forest, with a soft
  edge band. Tiers live inside patches ("Forest"), on their borders ("Edge"), outside them
  ("Open") or anywhere;
- per-tier slope, height-band, moisture and aspect (sun-facing / shaded) preferences, a global
  treeline, the parent mask;
- a cascade (as in Ghost Recon Wildlands): `seeding` makes a tier grow around the instances of the
  earlier vegetation tiers (small trees and shrubs at the foot of the canopy, copses in the open);
- clearance from roads (centrelines + width) of road networks earlier in the stack;
- for rocks, a "Rocky" habitat: steep slopes, talus at the foot of cliffs, scree above the
  treeline and noise outcrops, plus a light scatter. A tier with boulder_fraction > 0 places
  boulders (group 1, own spacing and item types) first, then stones around them.

Coordinates are terrain world x/z in [-size/2, size/2] (pixel column = x, row = z), as for
roads. Heights are not stored: they are sampled from the final heightmap when drawing or
exporting, so nodes after the foliage (e.g. erosion) stay consistent.
"""
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from src.core.roads import resample_polyline, road_params

TIERS = ("Canopy", "Small Trees", "Shrubs", "Rocks", "Clutter")
# Random streams are drawn in this order (Rocks came later), so adding it reshuffles nothing
SEED_ORDER = ("Canopy", "Small Trees", "Shrubs", "Clutter", "Rocks")

# Tiers whose instances seed the later tiers (the cascade); rocks and ground clutter seed nothing
VEGETATION_PARENTS = ("Canopy", "Small Trees", "Shrubs")

HABITATS = ["Forest", "Forest + Edge", "Edge", "Edge + Open", "Open", "Anywhere", "Rocky"]

# Overlay colours (RGBA) and base marker sizes (px) per tier
TIER_COLORS = {
    "Canopy": (0.13, 0.42, 0.18, 1.0),
    "Small Trees": (0.36, 0.68, 0.30, 1.0),
    "Shrubs": (0.62, 0.66, 0.25, 1.0),
    "Rocks": (0.58, 0.58, 0.60, 1.0),
    "Clutter": (0.45, 0.58, 0.32, 1.0),
}
TIER_MARKER_SIZE = {"Canopy": 7.0, "Small Trees": 5.0, "Shrubs": 4.0, "Rocks": 3.5, "Clutter": 3.0}

MAX_INSTANCES_PER_TIER = 500_000
_CHUNK_CELLS = 2_000_000  # candidate cells generated per batch


@dataclass
class FoliageTierParams:
    name: str
    enabled: bool = True
    density: float = 100.0         # instances per hectare where conditions are ideal
    spacing: float = 3.0           # minimum distance between instances of this tier (m)
    trunk_radius: float = 1.0      # later tiers keep this far (+ their own radius) away (m)
    scale_min: float = 0.8
    scale_max: float = 1.2
    habitat: str = "Forest"
    max_slope: float = 35.0        # degrees
    min_height: float = 0.0        # % of the terrain height range
    max_height: float = 100.0      # %
    moisture_preference: float = 0.0  # -1 dry .. +1 wet
    treeline: float = 1.0          # 1 = obeys the treeline, 0 = ignores it; shrubs use 0.5
    aspect_preference: float = 0.0  # -1 shaded slopes only .. +1 sun-facing slopes only (flat ground kept)
    seeding: float = 0.0           # 0..1: share of the tier that grows around earlier trees (cascade)
    seed_radius: float = 10.0      # m: how far around an earlier tree its seedlings grow
    ground_materials: tuple = ()   # only on these terrain materials of preceding Ground Covers (empty = any)
    material_types: dict = field(default_factory=dict)  # export: {terrain material: item types} under the tree
    item_types: tuple = ()         # BeamNG forest item names (export only)
    # Rocks (ignored by tiers with boulder_fraction 0 / another habitat)
    boulder_types: tuple = ()      # item names for boulders (export only; empty -> item_types)
    boulder_fraction: float = 0.0  # share of the density placed as boulders
    boulder_spacing: float = 6.0   # minimum distance between boulders (m)
    min_slope: float = 20.0        # Rocky habitat: slopes steeper than this (deg) are rocky
    cliff_reach: float = 25.0      # Rocky habitat: talus this far (m) around cliffs (> 45 deg)
    cluster_scale: float = 60.0    # Rocky habitat: size of outcrop clusters (m)
    clustering: float = 0.6        # 0 = even, 1 = only in clusters
    scatter: float = 0.05          # Rocky habitat everywhere else (0..1)
    sink: float = 0.0              # export: sink by this fraction of the model height
    # Rows along the contours (tea, vineyards on terraces): 0 = scattered. Instances sit within
    # row_width / 2 of rows about row_spacing apart, `spacing` apart along them, turned along the row
    row_spacing: float = 0.0
    row_width: float = 0.5
    align: float = 0.0             # export: tilt towards the terrain normal (0..1)

    def types(self):
        return [t for t in self.item_types if t]

    def types_on(self, material):
        """Item types for an instance standing on `material` (the tier's own types when not mapped)."""
        return [t for t in self.material_types.get(material, ()) if t] or self.types()

    def boulder_type_list(self):
        return [t for t in self.boulder_types if t] or self.types()


@dataclass
class FoliageParams:
    seed: int = 1
    coverage: float = 0.45          # fraction of the allowed area that is forest
    patch_scale: float = 300.0      # metres, size of forest patches
    edge_softness: float = 0.15     # width of the patch edge band (0..1)
    treeline: float = 85.0          # % of the terrain height range
    treeline_fade: float = 5.0      # %
    road_clearance: float = 3.0     # metres beyond road width + shoulder
    moisture_influence: float = 0.5  # 0..1
    sun_azimuth: float = 200.0      # degrees from north: the direction "sun-facing" slopes face


@dataclass
class FoliageTier:
    xz: np.ndarray = field(default_factory=lambda: np.zeros((0, 2), np.float32))
    yaw: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))
    scale: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))
    variant: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))  # [0,1): picks the item type
    group: np.ndarray = None       # uint8 per instance: 0 = normal / stone, 1 = boulder (None = all 0)

    def __post_init__(self):
        if self.group is None:
            self.group = np.zeros(len(self.xz), np.uint8)

    def __len__(self):
        return len(self.xz)

    def type_index(self, n_types):
        return np.minimum((self.variant * n_types).astype(np.int64), max(n_types - 1, 0))


@dataclass
class FoliageSet:
    tiers: dict = field(default_factory=dict)       # tier name -> FoliageTier
    density: dict = field(default_factory=dict)     # tier name -> float32 grid in [0,1] (preview/export)
    forest: np.ndarray = None                        # forest-patch field in [0,1]
    warnings: list = field(default_factory=list)

    def count(self):
        return sum(len(t) for t in self.tiers.values())

    def to_dict(self, params=None, heights_fn=None, size=None):
        """
        Columnar dict for JSON export: per tier, parallel lists x, y (height, when heights_fn
        is given), z, yaw (radians), scale and type (index into `types`).
        params: {tier: FoliageTierParams} to resolve item type names.
        """
        out = {"terrain_size": None if size is None else float(size), "tiers": []}
        for name, tier in self.tiers.items():
            types = params[name].types() if params and name in params else []
            boulders = params[name].boulder_type_list() if params and name in params else []
            entry = {"tier": name, "count": len(tier), "types": types,
                     "x": np.round(tier.xz[:, 0].astype(np.float64), 3).tolist(),
                     "z": np.round(tier.xz[:, 1].astype(np.float64), 3).tolist(),
                     "yaw": np.round(tier.yaw.astype(np.float64), 4).tolist(),
                     "scale": np.round(tier.scale.astype(np.float64), 4).tolist()}
            if heights_fn is not None:
                y = heights_fn(tier.xz) if len(tier) else np.zeros(0)
                entry["y"] = np.round(np.asarray(y, np.float64), 3).tolist()
            if tier.group.any():
                entry["group"] = tier.group.astype(int).tolist()
                entry["boulder_types"] = boulders
            if types:
                idx = tier.type_index(len(types))
                if tier.group.any() and boulders:
                    idx = np.where(tier.group == 1, tier.type_index(len(boulders)), idx)
                entry["type"] = idx.tolist()
            out["tiers"].append(entry)
        return out


# ---------------------------------------------------------------------------
# Fields
# ---------------------------------------------------------------------------

def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / max(e1 - e0, 1e-9), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def sample_grid(grid, xz, size, order=1):
    """Bilinear sample of a square grid covering the terrain at world x/z points."""
    n = grid.shape[0]
    xz = np.asarray(xz, dtype=np.float64)
    if len(xz) == 0:
        return np.zeros(0, dtype=np.float32)
    col = (xz[:, 0] + size / 2.0) / size * (n - 1)
    row = (xz[:, 1] + size / 2.0) / size * (n - 1)
    return ndimage.map_coordinates(grid, [row, col], order=order, mode="nearest").astype(np.float32)


def _resize(grid, n):
    if grid.shape[0] == n:
        return grid.astype(np.float32, copy=False)
    return ndimage.zoom(grid, n / grid.shape[0], order=1, mode="nearest", grid_mode=False)[:n, :n].astype(np.float32)


def fbm_noise(n, size, scale, seed, octaves=4):
    """Value-noise fBm on an n x n grid covering `size` metres, base wavelength `scale` metres."""
    rng = np.random.RandomState(seed)
    coords = np.linspace(0.0, 1.0, n)
    out = np.zeros((n, n), dtype=np.float64)
    amp, total = 1.0, 0.0
    for o in range(octaves):
        cells = max(size / scale * (2 ** o), 1.0)
        lattice = rng.rand(int(np.ceil(cells)) + 4, int(np.ceil(cells)) + 4)
        c = coords * cells + 1.5
        rr, cc = np.meshgrid(c, c, indexing="ij")
        out += amp * ndimage.map_coordinates(lattice, [rr, cc], order=3, mode="nearest")
        total += amp
        amp *= 0.5
    out /= total
    out -= out.mean()
    std = out.std()
    return (out / std if std > 0 else out).astype(np.float32)


def moisture_field(heightmap, n=256):
    """Wetness in [0,1] from D8 flow accumulation on a downsampled, sink-filled DEM."""
    from src.core.backend import to_cpu
    from src.core.hydrology import fill_sinks, compute_flow_accumulation
    dem = _resize(np.asarray(heightmap, dtype=np.float32), min(n, heightmap.shape[0]))
    filled = np.asarray(to_cpu(fill_sinks(dem)), dtype=np.float32)
    acc = np.asarray(to_cpu(compute_flow_accumulation(filled)), dtype=np.float64)
    w = np.log1p(np.maximum(acc, 0.0))
    w = ndimage.gaussian_filter(w, sigma=1.5)
    lo, hi = np.percentile(w, 2), np.percentile(w, 99.5)
    return np.clip((w - lo) / max(hi - lo, 1e-9), 0.0, 1.0).astype(np.float32)


def sun_facing(heightmap, size, azimuth, smooth=5.0):
    """
    How much the ground faces the sun's azimuth (degrees from north, clockwise), in [-1, 1]: the
    cosine between the downslope direction and the sun, faded out on flat ground (0 below ~3 deg,
    full above ~12 deg). Rows run north (+z), columns east (+x).
    """
    hm = np.asarray(heightmap, np.float32)
    cell = float(size) / max(hm.shape[0] - 1, 1)
    hs = ndimage.gaussian_filter(hm, max(smooth / cell, 0.5))
    gz, gx = np.gradient(hs, cell)
    g = np.hypot(gx, gz)
    a = np.radians(azimuth)
    facing = -(gx * np.sin(a) + gz * np.cos(a)) / np.maximum(g, 1e-9)
    slope = np.degrees(np.arctan(g))
    return (facing * _smoothstep(3.0, 12.0, slope)).astype(np.float32)


def preceding_erosion_maps(entity):
    """{"flow" | "erosion" | "deposition" | "debris": map} from the Erosion / Thermal filters processed
    before `entity` (maximum over them, at the resolution of the first; 0..1 float32 CPU), {} without."""
    from src.core.scene import EntityType
    out = {}
    for f in entity.preceding(EntityType.FILTER):
        for key, m in (getattr(f, "erosion_maps", None) or {}).items():
            m = np.asarray(m, np.float32)
            if key in out:
                m = _resize(m, out[key].shape[0]) if m.shape != out[key].shape else m
                out[key] = np.maximum(out[key], m)
            else:
                out[key] = m
    return out


def _keep_out_masks(entity):
    from src.core.scene import EntityType
    ancestors, e = set(), entity._parent
    while e is not None:
        ancestors.add(id(e))
        e = e._parent
    return [m for m in entity.preceding(EntityType.MASK)
            if getattr(m, "keep_out", None) is not None and id(m) not in ancestors]


def _building_nodes(entity):
    """Preceding Buildings nodes, and Props nodes with Clear Foliage, that have lots (their pads keep
    procedural content off)."""
    from src.core.scene import EntityType
    props = [p for p in entity.preceding(EntityType.PROPS) if p.get_property("Clear Foliage")]
    return [b for b in entity.preceding(EntityType.BUILDINGS) + props if len(getattr(b, "lots", ()) or ())]


def keep_out_signature(entity):
    """Cache-key part for the Keep Out masks `entity` avoids (and the building pads)."""
    return tuple((m.id, m.keep_out[1] if m.keep_out[1] is not None else (m._revision, id(m.keep_out[0])))
                 for m in _keep_out_masks(entity)) + \
        tuple((b.id, b.signature) for b in _building_nodes(entity))


def keep_out_field(entity, n):
    """
    (max of the Keep Out masks processed before `entity` (not its own ancestors) at n x n, 0..1 float32,
    or None; a signature of them for cache keys). Procedural nodes leave these areas to hand-made content.
    """
    from src.core.backend import to_cpu
    out = None
    for m in _keep_out_masks(entity):
        a = _resize(np.clip(np.asarray(to_cpu(m.keep_out[0]), np.float32), 0.0, 1.0), n)
        out = a if out is None else np.maximum(out, a)
    # Building pads of preceding Buildings nodes (procedural content keeps off them like off Keep Out areas)
    for b in _building_nodes(entity):
        a = b.footprint_field(n)
        out = a if out is None else np.maximum(out, a)
    return out, keep_out_signature(entity)


def ground_material_map(ground_entities, n=None):
    """(int16 id map (-1 = unpainted) at the first node's resolution or n, [material names]) painted by
    Ground Cover nodes in order (a later node paints over an earlier one), or (None, [])."""
    from src.core.ground_cover import UNPAINTED
    ids, names = None, []
    for g in ground_entities:
        idx = getattr(g, "index_map", None)
        if idx is None:
            continue
        if n is None:
            n = idx.shape[0]
        if idx.shape[0] != n:
            pick = np.minimum((np.arange(n) * idx.shape[0] / n).astype(np.int64), idx.shape[0] - 1)
            idx = idx[np.ix_(pick, pick)]
        if ids is None:
            ids = np.full((n, n), -1, np.int16)
        for i, layer in enumerate(g.layer_params()):
            on = idx == i
            if not on.any() or not layer.material:
                continue
            if layer.material not in names:
                names.append(layer.material)
            ids[on] = names.index(layer.material)
    return ids, names


def materials_at(ids, names, xz, size):
    """Terrain material name under each world x/z point ("" where unpainted)."""
    if ids is None or len(xz) == 0:
        return np.array([""] * len(xz), dtype=object)
    n = ids.shape[0]
    xz = np.asarray(xz, np.float64)
    col = np.clip(np.rint((xz[:, 0] + size / 2.0) / size * (n - 1)).astype(np.int64), 0, n - 1)
    row = np.clip(np.rint((xz[:, 1] + size / 2.0) / size * (n - 1)).astype(np.int64), 0, n - 1)
    lut = np.array(list(names) + [""], dtype=object)
    return lut[ids[row, col]]


def with_erosion_flow(moisture, flow):
    """
    Moisture raised along the channels of a preceding Erosion's flow map, at moisture's resolution.
    The flow map is a normalised log of the water, broad over whole slopes (median ~0.4), so only its
    strongest ~20% count: wet from the 80th percentile, fully wet at the 99.5th.
    """
    if flow is None:
        return moisture
    f = ndimage.gaussian_filter(_resize(np.asarray(flow, np.float32), moisture.shape[0]), 1.0)
    lo, hi = np.percentile(f, [80.0, 99.5])
    if hi <= lo:
        return moisture
    return np.maximum(moisture, _smoothstep(lo, hi, f)).astype(np.float32)


class _Fields:
    """Terrain-derived fields, sampled at arbitrary world points."""

    def __init__(self, heightmap, size, params, mask=None, grid=256, moisture=None, materials=None):
        hm = np.asarray(heightmap, dtype=np.float32)
        self.size = float(size)
        self.hm = hm
        self.n = hm.shape[0]
        self.hmin, self.hmax = float(hm.min()), float(hm.max())
        self.hrange = max(self.hmax - self.hmin, 1e-6)
        cell = self.size / (self.n - 1)
        gz, gx = np.gradient(hm, cell)
        self.slope = np.degrees(np.arctan(np.hypot(gx, gz))).astype(np.float32)
        self.mask = None if mask is None else np.asarray(mask, dtype=np.float32)
        self.params = params
        self.materials = materials if materials is not None else (None, [])   # ground_material_map()
        self._material_masks = {}

        g = min(grid, self.n)
        self.grid = g
        self.moisture = _resize(moisture, g) if moisture is not None else moisture_field(hm, g)
        self.facing = sun_facing(_resize(hm, g), self.size, params.sun_azimuth, smooth=0.0)

        # Forest-patch field: noise biased towards good sites, thresholded at the coverage quantile
        hm_g = _resize(hm, g)
        slope_g = _resize(self.slope, g)
        rel = (hm_g - self.hmin) / self.hrange * 100.0
        suit = (1.0 - _smoothstep(25.0, 45.0, slope_g)) * self.treeline_factor(rel)
        suit_m = params.moisture_influence * (self.moisture - 0.5)
        noise = fbm_noise(g, self.size, params.patch_scale, params.seed)
        score = noise + 1.5 * suit_m + 2.0 * (suit - 1.0)
        allowed = np.ones((g, g), bool) if self.mask is None else _resize(self.mask, g) > 0.01
        if params.coverage <= 0.0 or not allowed.any():
            self.forest = np.zeros((g, g), np.float32)
        elif params.coverage >= 1.0:
            self.forest = np.ones((g, g), np.float32)
        else:
            t = float(np.quantile(score[allowed], 1.0 - params.coverage))
            e = max(params.edge_softness, 0.01) * float(score[allowed].std())
            self.forest = _smoothstep(t - e, t + e, score).astype(np.float32)

    def treeline_factor(self, rel_height, strength=1.0):
        p = self.params
        if p.treeline >= 100.0 or strength <= 0.0:
            return np.ones_like(rel_height, dtype=np.float32)
        top = p.treeline + (1.0 - strength) * 2.0 * max(p.treeline_fade, 1.0)
        return (1.0 - _smoothstep(top - p.treeline_fade, top, rel_height)).astype(np.float32)

    def habitat(self, kind, p):
        edge = np.clip(4.0 * p * (1.0 - p), 0.0, 1.0)
        if kind == "Forest":
            return p
        if kind == "Forest + Edge":
            return np.maximum(p, edge)
        if kind == "Edge":
            return edge
        if kind == "Edge + Open":
            return np.maximum(edge, 1.0 - p)
        if kind == "Open":
            return 1.0 - p
        if kind == "Rocky":
            return None     # handled by density() (needs the tier's parameters)
        return np.ones_like(p)

    def rocky(self, tier):
        """Rocky habitat grid in [0,1] for a tier's rock parameters (cached)."""
        key = (tier.min_slope, tier.cliff_reach, tier.cluster_scale, tier.clustering, tier.scatter)
        cache = self.__dict__.setdefault("_rocky", {})
        if key in cache:
            return cache[key]
        g = self.grid
        cell = self.size / max(g - 1, 1)
        slope = _resize(self.slope, g)
        rel = (_resize(self.hm, g) - self.hmin) / self.hrange * 100.0
        steep = _smoothstep(tier.min_slope - 5.0, tier.min_slope + 5.0, slope)
        cliff = _smoothstep(40.0, 55.0, slope)
        talus = ndimage.gaussian_filter(cliff, max(tier.cliff_reach / cell, 0.5), mode="nearest")
        talus = np.clip(talus / max(float(talus.max()), 1e-6) * 3.0, 0.0, 1.0) if talus.max() > 0 else talus
        alpine = 1.0 - self.treeline_factor(rel)
        base = np.maximum.reduce([steep, talus, alpine, np.full_like(steep, tier.scatter)])
        if tier.clustering > 0.0:
            noise = fbm_noise(g, self.size, max(tier.cluster_scale, 1.0), self.params.seed + 7919, octaves=3)
            clusters = _smoothstep(-0.2, 0.8, noise)
            base = base * ((1.0 - tier.clustering) + tier.clustering * clusters)
        out = np.clip(base, 0.0, 1.0).astype(np.float32)
        cache[key] = out
        return out

    def density(self, tier, xz):
        """Relative density in [0,1] for `tier` at world points (no road clearance)."""
        s = self.size
        h = sample_grid(self.hm, xz, s)
        rel = (h - self.hmin) / self.hrange * 100.0
        if tier.habitat == "Rocky":
            d = sample_grid(self.rocky(tier), xz, s)
        else:
            d = self.habitat(tier.habitat, sample_grid(self.forest, xz, s))
        d = d * (1.0 - _smoothstep(tier.max_slope - 5.0, tier.max_slope, sample_grid(self.slope, xz, s)))
        d = d * _smoothstep(tier.min_height - 2.0, tier.min_height, rel)
        d = d * (1.0 - _smoothstep(tier.max_height, tier.max_height + 2.0, rel))
        d = d * self.treeline_factor(rel, tier.treeline)
        if tier.moisture_preference != 0.0 and self.params.moisture_influence > 0.0:
            m = sample_grid(self.moisture, xz, s)
            d = d * np.clip(1.0 + 2.0 * self.params.moisture_influence * tier.moisture_preference * (m - 0.5),
                            0.0, 2.0) / (1.0 + self.params.moisture_influence * abs(tier.moisture_preference))
        if tier.ground_materials:
            d = d * sample_grid(self.material_mask(tier.ground_materials), xz, s, order=0)
        if tier.aspect_preference != 0.0:
            f = sample_grid(self.facing, xz, s)
            d = d * np.clip(1.0 + tier.aspect_preference * f, 0.0, 1.0)
        if self.mask is not None:
            d = d * np.clip(sample_grid(self.mask, xz, s), 0.0, 1.0)
        return np.clip(d, 0.0, 1.0).astype(np.float32)

    def rows(self, tier):
        """(smoothed height, gradient x, gradient z) grids for contour rows (cached per smoothing)."""
        smooth = max(3.0 * tier.row_spacing, 6.0)
        cache = self.__dict__.setdefault("_rows", {})
        if smooth not in cache:
            cell = self.size / (self.n - 1)
            hs = ndimage.gaussian_filter(self.hm, smooth / cell / 2.0, mode="nearest")
            gz, gx = np.gradient(hs, cell)
            cache[smooth] = (hs.astype(np.float32), gx.astype(np.float32), gz.astype(np.float32))
        return cache[smooth]

    def row_offset(self, tier, xz):
        """(plan distance (m) from the nearest row, row direction yaw) at world points.

        Rows follow contours of the smoothed terrain. The height step between them is halved or
        doubled (powers of two of ROW_BASE_STEP) wherever that keeps their spacing in plan closest to
        `row_spacing`, so on steepening ground every other row ends and on flattening ground new rows
        start between them, as on tea estates."""
        hs, gx, gz = self.rows(tier)
        s = self.size
        h = sample_grid(hs, xz, s)
        ax, az = sample_grid(gx, xz, s), sample_grid(gz, xz, s)
        g = np.maximum(np.hypot(ax, az), np.tan(np.radians(2.0)))
        rs = max(tier.row_spacing, 0.1)
        k = np.round(np.log2(ROW_BASE_STEP / (g * rs)))
        step = ROW_BASE_STEP / np.exp2(k)
        off = h - np.round(h / step) * step
        return np.abs(off) / g, np.arctan2(ax, -az)

    def material_mask(self, materials):
        """1 where a preceding Ground Cover painted one of `materials` (0 everywhere without one)."""
        key = tuple(materials)
        if key not in self._material_masks:
            ids, names = self.materials
            if ids is None:
                m = np.zeros((2, 2), np.float32)
            else:
                want = [i for i, nm in enumerate(names) if nm in key]
                m = np.isin(ids, want).astype(np.float32)
            self._material_masks[key] = m
        return self._material_masks[key]

    def density_grid(self, tier, n=None):
        n = n or self.grid
        c = np.linspace(-self.size / 2.0, self.size / 2.0, n)
        xx, zz = np.meshgrid(c, c)
        return self.density(tier, np.column_stack([xx.ravel(), zz.ravel()])).reshape(n, n)


# ---------------------------------------------------------------------------
# Roads
# ---------------------------------------------------------------------------

class RoadClearance:
    """Rejects points within width/2 + shoulder + clearance of road centrelines."""

    def __init__(self, roads, clearance):
        """roads: iterable of (points Nx2, half_width_plus_shoulder)."""
        pts, rad = [], []
        for points, half in roads:
            if points is None or len(points) < 2:
                continue
            p = resample_polyline(points, 1.0)
            pts.append(p)
            rad.append(np.full(len(p), half + clearance))
        self.tree = cKDTree(np.concatenate(pts)) if pts else None
        self.radius = np.concatenate(rad) if rad else None

    def keep(self, xz):
        if self.tree is None or len(xz) == 0:
            return np.ones(len(xz), bool)
        # Several neighbours: near junctions the nearest sample may belong to a narrower road
        rmax = float(self.radius.max())
        k = int(min(2 * np.ceil(rmax) + 2, len(self.radius)))
        d, i = self.tree.query(xz, k=k, distance_upper_bound=rmax + 0.5, workers=-1)
        d, i = d.reshape(len(xz), -1), i.reshape(len(xz), -1)
        hit = np.isfinite(d)
        radius = np.zeros_like(d)
        radius[hit] = self.radius[i[hit]]
        return ~(hit & (d < radius)).any(axis=1)

    @classmethod
    def from_road_entities(cls, entities, clearance):
        roads = []
        for ent in entities:
            classes = ent.class_params()
            for r in ent.network.roads:
                if r.cls in classes:
                    p = road_params(r, classes)
                    roads.append((r.points, p.width / 2.0 + p.shoulder))
        return cls(roads, clearance)


# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------

def _thin(xz, spacing, rng):
    """
    Keep a maximal subset with no two points closer than `spacing` (Luby's parallel maximal
    independent set with random priorities: each round accepts every point that outranks all
    its remaining neighbours and removes those neighbours). Equivalent to random sequential
    dart throwing, but vectorised.
    """
    n = len(xz)
    if n < 2:
        return np.ones(n, bool)
    pairs = cKDTree(xz).query_pairs(spacing, output_type="ndarray")
    if len(pairs) == 0:
        return np.ones(n, bool)
    i, j = pairs[:, 0], pairs[:, 1]
    prio = rng.rand(n)
    alive = np.ones(n, bool)
    accepted = np.zeros(n, bool)
    while alive.any():
        live = alive[i] & alive[j]
        i, j = i[live], j[live]
        nbmax = np.full(n, -1.0)
        np.maximum.at(nbmax, i, prio[j])
        np.maximum.at(nbmax, j, prio[i])
        win = alive & (prio > nbmax)
        accepted |= win
        alive &= ~win
        alive[j[win[i]]] = False
        alive[i[win[j]]] = False
    return accepted


# Dart-throwing response at spacing 1: candidate density (per spacing^2) -> accepted density,
# measured with _thin on Poisson candidates. Saturates near 0.58 (random sequential packing).
_THIN_C = np.array([0.0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.6, 0.8, 1.0, 1.3, 1.6, 2.0, 2.5, 3.0, 4.0, 5.0])
_THIN_R = np.array([0.0, 0.046, 0.0861, 0.1527, 0.2028, 0.2432, 0.3027, 0.3502, 0.3818, 0.4186,
                    0.4419, 0.4701, 0.4942, 0.5153, 0.5382, 0.5534])
MAX_FILL = 0.55  # highest achievable density, in instances per spacing^2
ROW_BASE_STEP = 1.0  # m: contour rows are this height apart times a power of two
ROW_FILL = 0.7    # instances per spacing along a full row (random sequential packing of 3 candidates)


def _candidate_density(target, spacing):
    """Candidate density (per m^2) whose thinning at `spacing` yields `target` (per m^2)."""
    s2 = spacing * spacing
    t = np.minimum(np.asarray(target, dtype=np.float64) * s2, MAX_FILL)
    return np.interp(t, _THIN_R, _THIN_C) / s2


def _seed_weight(parents, seeding, radius):
    """fn(xz) -> density multiplier: (1 - seeding) away from `parents`, up to 1 + seeding next to them
    (a Gaussian of `radius`), or None without seeding."""
    if parents is None or len(parents) == 0 or seeding <= 0.0:
        return None
    tree, r = cKDTree(parents), max(float(radius), 0.5)
    s = float(np.clip(seeding, 0.0, 1.0))

    def fn(xz):
        d, _ = tree.query(xz, distance_upper_bound=3.0 * r, workers=-1)
        near = np.where(np.isfinite(d), np.exp(-(np.minimum(d, 3.0 * r) / r) ** 2), 0.0)
        return (1.0 - s) + 2.0 * s * near
    fn.max = 1.0 + s
    return fn


def _place_points(tier, density, spacing, radius, fields, size, rng, clearance, placed, cancel, seed_fn=None):
    """
    (xz, quality, capped): points of `tier`'s habitat at `density` per ha and `spacing`, keeping
    clear of roads and of earlier instances (placed: [(xz, radius)]) by their radius + `radius`.
    seed_fn(xz): optional density multiplier (the cascade around earlier trees, `_seed_weight`).
    """
    spacing = max(spacing, 0.25)
    target = density / 10000.0                         # per m^2
    peak = seed_fn.max if seed_fn is not None else 1.0
    rows = tier.row_spacing > 0.0
    if rows:
        # Three candidates per spacing along each row; thinning leaves ~ROW_FILL per spacing, and the
        # density asks for a share of that
        width = min(max(tier.row_width, 0.05), tier.row_spacing)
        c_max = 3.0 / (spacing * width)
        fill = min(target / (ROW_FILL / (spacing * tier.row_spacing)), 1.0)
        cell = 1.0 / np.sqrt(c_max)
    else:
        c_max = float(_candidate_density(target * peak, spacing))
        cell = spacing / 2.5                            # up to 6.25/spacing^2 candidates per m^2
    n_cells = max(int(np.ceil(size / cell)), 1)
    base_p = min(c_max * cell * cell, 1.0)
    empty = np.zeros((0, 2)), np.zeros(0), False
    if base_p <= 0.0:
        return empty

    rows_per_chunk = max(1, _CHUNK_CELLS // n_cells)
    chunks = []
    for r0 in range(0, n_cells, rows_per_chunk):
        if cancel is not None:
            cancel()
        r1 = min(n_cells, r0 + rows_per_chunk)
        nr = r1 - r0
        u = rng.rand(nr, n_cells)
        rr, cc = np.nonzero(u < base_p)
        if len(rr) == 0:
            continue
        jitter = rng.rand(len(rr), 2)
        x = (cc + jitter[:, 0]) * cell - size / 2.0
        z = (rr + r0 + jitter[:, 1]) * cell - size / 2.0
        xz = np.column_stack([x, z])
        xz = xz[(np.abs(xz) <= size / 2.0).all(axis=1)]
        if rows:
            xz = xz[fields.row_offset(tier, xz)[0] <= width / 2.0]
        d = fields.density(tier, xz)
        if seed_fn is not None:
            d = d * seed_fn(xz)
        if rows:
            accept = np.clip(d * fill, 0.0, 1.0)
        else:
            # Local target = target * d; accept so the thinned result matches it
            accept = _candidate_density(target * d, spacing) / c_max
        keep = rng.rand(len(xz)) < accept
        chunks.append(np.column_stack([xz[keep], d[keep]]))
    if not chunks:
        return empty
    cand = np.concatenate(chunks)
    xz, quality = cand[:, :2], cand[:, 2]

    keep = clearance.keep(xz) if clearance is not None else np.ones(len(xz), bool)
    for prev_xz, prev_radius in placed:
        if len(prev_xz) == 0 or not keep.any():
            continue
        dist, _ = cKDTree(prev_xz).query(xz[keep], distance_upper_bound=prev_radius + radius, workers=-1)
        idx = np.nonzero(keep)[0]
        keep[idx[np.isfinite(dist)]] = False
    xz, quality = xz[keep], quality[keep]
    if cancel is not None:
        cancel()
    keep = _thin(xz, spacing, rng)
    xz, quality = xz[keep], quality[keep]

    capped = len(xz) > MAX_INSTANCES_PER_TIER
    if capped:
        sel = np.sort(rng.choice(len(xz), MAX_INSTANCES_PER_TIER, replace=False))
        xz, quality = xz[sel], quality[sel]
    return xz, quality, capped


def _place_tier(tier, fields, size, rng, clearance, placed, cancel, parents=None):
    """(FoliageTier, capped, [(xz, radius)] for later tiers to keep clear of). parents: xz of the earlier
    vegetation tiers (for `seeding`)."""
    rocks = tier.habitat == "Rocky" or tier.boulder_fraction > 0.0
    frac = float(np.clip(tier.boulder_fraction, 0.0, 1.0))
    parts, capped, blockers = [], False, []
    if frac > 0.0:
        b_rad = max(tier.boulder_spacing, 0.25) / 2.0
        xz, q, c = _place_points(tier, tier.density * frac, tier.boulder_spacing, b_rad, fields, size, rng,
                                 clearance, placed, cancel)
        parts.append((xz, q, 1))
        capped |= c
        blockers.append((xz, b_rad))
    if frac < 1.0:
        xz, q, c = _place_points(tier, tier.density * (1.0 - frac), tier.spacing, tier.trunk_radius, fields, size,
                                 rng, clearance, placed + blockers, cancel,
                                 _seed_weight(parents, tier.seeding, tier.seed_radius))
        parts.append((xz, q, 0))
        capped |= c
        blockers.append((xz, tier.trunk_radius))
    xz = np.concatenate([p[0] for p in parts]) if parts else np.zeros((0, 2))
    quality = np.concatenate([p[1] for p in parts]) if parts else np.zeros(0)
    group = np.concatenate([np.full(len(p[0]), p[2], np.uint8) for p in parts]) if parts else np.zeros(0, np.uint8)

    n = len(xz)
    r = rng.rand(n)
    # Rocks: many small, few large; vegetation: bigger where conditions are good
    t = r * r if rocks else np.clip(0.6 * r + 0.4 * np.minimum(quality, 1.0), 0.0, 1.0)
    yaw = rng.rand(n) * 2.0 * np.pi
    if tier.row_spacing > 0.0 and n:
        # Along the row (model +X), either way round, within a few degrees (no extra random draws)
        flip, jit = np.divmod(yaw, np.pi)
        yaw = fields.row_offset(tier, xz)[1] + flip * np.pi + (jit / np.pi - 0.5) * np.radians(8.0)
    return FoliageTier(
        xz=xz.astype(np.float32),
        yaw=np.mod(yaw, 2.0 * np.pi).astype(np.float32),
        scale=(tier.scale_min + (tier.scale_max - tier.scale_min) * t).astype(np.float32),
        variant=rng.rand(n).astype(np.float32),
        group=group,
    ), capped, blockers


def place_foliage(heightmap, size, tiers, params, mask=None, roads=None, cancel=None,
                  density_resolution=256, moisture=None, materials=None):
    """
    heightmap: 2D float array (CPU). size: terrain size (m).
    tiers: {tier name: FoliageTierParams}, placed in TIERS order.
    params: FoliageParams. mask: optional [0,1] array at heightmap resolution.
    roads: optional RoadClearance. cancel: optional callable that raises to abort.
    materials: ground_material_map() of preceding Ground Covers, for tiers with ground_materials.
    Returns a FoliageSet.
    """
    fields = _Fields(heightmap, size, params, mask=mask, grid=density_resolution, moisture=moisture,
                     materials=materials)
    rng = np.random.RandomState(int(params.seed) % (2 ** 31))
    # Each tier gets its own stream so editing one tier doesn't reshuffle the others
    seeds = {name: rng.randint(0, 2 ** 31 - 1) for name in SEED_ORDER}
    out = FoliageSet(forest=fields.forest)
    placed, parents = [], []
    for name in TIERS:
        tier = tiers.get(name)
        tier_rng = np.random.RandomState(seeds[name])
        if tier is None or not tier.enabled:
            out.tiers[name] = FoliageTier()
            continue
        result, capped, blockers = _place_tier(tier, fields, float(size), tier_rng, roads, placed, cancel,
                                               np.concatenate(parents) if parents else None)
        if capped:
            out.warnings.append(f"{name}: capped at {MAX_INSTANCES_PER_TIER:,} instances; "
                                "lower the density or raise the spacing.")
        out.tiers[name] = result
        out.density[name] = fields.density_grid(tier)
        placed += blockers
        if name in VEGETATION_PARENTS and len(result):
            parents.append(result.xz.astype(np.float64))
    return out


def bilinear_heights(heightmap, xz, size):
    """Terrain height at world x/z points (bilinear), for overlay and export."""
    return sample_grid(np.asarray(heightmap, dtype=np.float32), xz, size)


def yaw_rotation_matrix(yaw):
    """Row-major 3x3 rotation about Z as BeamNG forest files store it: [c, s, 0, -s, c, 0, 0, 0, 1]."""
    c, s = np.cos(yaw), np.sin(yaw)
    z, one = np.zeros_like(c), np.ones_like(c)
    return np.stack([c, s, z, -s, c, z, z, z, one], axis=-1)
