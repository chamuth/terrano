"""
Ground cover: procedural terrain-material painting (grass, forest floor, dirt, rock...).

BeamNG grows grass from GroundCover objects that spawn billboards on pixels painted with
particular terrain materials, so painting the terrain's material layer map *is* placing the
grass. Each layer has filters (height band, slope, moisture, curvature, aspect, erosion maps of
preceding Erosion filters, forest, distance to roads and water, noise coverage) that combine into
a weight in [0, 1] -- the slope / height / flow / deposition / curvature rules of Ghost Recon
Wildlands' terrain material sets. Layers are painted bottom to top:
a pixel takes a layer where its weight beats a per-pixel dither value, so soft filter edges
become natural speckled transitions rather than hard lines.

Output: an index map (uint8, layer index; UNPAINTED where no layer applies, e.g. outside a
mask) at heightmap resolution.
"""
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from src.core.foliage import fbm_noise, moisture_field, sun_facing, _smoothstep, _resize

MAX_LAYERS = 8        # layer slots of projects saved before layers became a list (ids 1..8)
UNPAINTED = 255       # so at most 254 layers + the underwater bed

CURVATURE_OPTIONS = ["Any", "Hollows (concave)", "Ridges (convex)", "Flat"]
FOREST_OPTIONS = ["Any", "Under Forest", "Outside Forest", "Forest Edge"]
WATER_OPTIONS = ["Any", "Underwater", "Shore", "Dry"]
ASPECT_OPTIONS = ["Any", "Sun-facing Slopes", "Shaded Slopes"]
# Erosion maps of preceding Erosion / Thermal filters (FilterEntity.erosion_maps keys)
EROSION_OPTIONS = {"Any": None, "Flow": "flow", "Wear": "erosion", "Deposition": "deposition", "Debris": "debris",
                   "Strata Hardness": "hardness"}


@dataclass
class GroundLayerParams:
    name: str
    enabled: bool = True
    material: str = "Grass"
    color: str = "#5f6b3a"          # preview colour
    coverage: float = 100.0         # % of the matching area painted (noise-broken)
    noise_scale: float = 100.0      # metres
    height_min: float = 0.0         # % of the terrain height range
    height_max: float = 100.0
    slope_min: float = 0.0          # degrees
    slope_max: float = 90.0
    moisture_min: float = 0.0       # 0 dry .. 1 wet
    moisture_max: float = 1.0
    curvature: str = "Any"
    forest: str = "Any"
    road_min: float = 0.0           # metres from the road surface edge
    road_max: float = 0.0           # 0 = no limit
    blend: float = 0.5              # softness of all filter edges (0 hard .. 1 very soft)
    seed_offset: int = 0            # the layer's stable id - 1: its noise doesn't change when layers move
    water: str = "Any"              # Any | Underwater | Shore | Dry (needs a preceding Water node)
    shore_width: float = 8.0        # metres from the water's edge counted as shore
    underwater_margin: float = 0.0  # "Underwater" also takes ground this close to the water (m)
    aspect: str = "Any"             # Any | Sun-facing Slopes | Shaded Slopes
    erosion: str = "Any"            # an EROSION_OPTIONS key: paint where that erosion map is in range
    erosion_min: float = 0.2        # 0..1
    erosion_max: float = 1.0
    decals: tuple = ()              # export: DecalData names scattered over the painted area
    decal_rate: float = 0.0         # per hectare of the layer
    decal_size: float = 4.0         # m


def parse_color(text, default=(0.5, 0.5, 0.5)):
    t = str(text).strip().lstrip("#")
    try:
        if len(t) == 6:
            return tuple(int(t[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        pass
    return default


def _band(x, lo, hi, soft, x_min=-np.inf, x_max=np.inf):
    """
    1 inside [lo, hi], smooth falloff of width `soft` outside. Returns None when the band
    covers the field's whole range [x_min, x_max] (no filtering needed).
    """
    use_lo, use_hi = lo > x_min, hi < x_max
    if not (use_lo or use_hi):
        return None
    if soft <= 0:
        w = np.ones(x.shape, bool)
        if use_lo:
            w &= x >= lo
        if use_hi:
            w &= x <= hi
        return w.astype(np.float32)
    w = None
    if use_lo:
        w = _smoothstep(lo - soft, lo, x)
    if use_hi:
        u = 1.0 - _smoothstep(hi, hi + soft, x)
        w = u if w is None else w * u
    return w


def _mul(w, term):
    return w if term is None else (term if w is None else w * term)


class GroundFields:
    """Terrain-derived fields at heightmap resolution."""

    def __init__(self, heightmap, size, moisture=None, forest=None, road_distance=None, water_distance=None,
                 erosion=None, sun_azimuth=200.0):
        hm = np.asarray(heightmap, dtype=np.float32)
        n = hm.shape[0]
        self.n, self.size = n, float(size)
        lo, hi = float(hm.min()), float(hm.max())
        self.rel_height = (hm - lo) / max(hi - lo, 1e-6) * 100.0
        cell = self.size / (n - 1)
        # Slope over a few metres: per-pixel slope is dominated by fine noise at high resolutions
        hs = ndimage.gaussian_filter(hm, max(2.0 / cell, 0.5))
        gz, gx = np.gradient(hs, cell)
        self.slope = np.degrees(np.arctan(np.hypot(gx, gz))).astype(np.float32)
        # Curvature: Laplacian of the smoothed surface at ~10 m, normalised by its spread
        sigma = max(10.0 / cell, 1.0)
        lap = ndimage.laplace(ndimage.gaussian_filter(hm, sigma)) / (cell * cell)
        spread = float(np.percentile(np.abs(lap), 90)) or 1.0
        self.curvature = np.clip(lap / spread, -1.0, 1.0).astype(np.float32)  # + hollow, - ridge
        m = moisture if moisture is not None else moisture_field(hm, min(256, n))
        self.moisture = _resize(m, n)
        self.forest = None if forest is None else _resize(forest, n)
        self.road_distance = road_distance  # metres from the nearest road surface, or None
        self.water_distance = water_distance  # metres from the nearest water (0 = in water), or None
        self._hm, self._sun_azimuth, self._facing = hm, float(sun_azimuth), None
        self._erosion_src, self._erosion = dict(erosion or {}), {}

    @property
    def facing(self):
        """Sun-facing in [-1, 1] (0 on flat ground), computed on first use."""
        if self._facing is None:
            self._facing = sun_facing(self._hm, self.size, self._sun_azimuth)
        return self._facing

    def erosion(self, key):
        """
        Erosion map `key` at heightmap resolution. Without a preceding Erosion filter, a stand-in
        derived from the terrain (erosion_proxy), so the rules still paint channels, worn slopes,
        sediment flats and scree.
        """
        if key not in self._erosion:
            m = self._erosion_src.get(key)
            self._erosion[key] = self.erosion_proxy(key) if m is None else _resize(m, self.n)
        return self._erosion[key]

    def erosion_proxy(self, key):
        """
        Terrain-derived stand-ins for the Erosion filter's maps (0..1):
        flow - strong drainage (moisture) on sloping ground; wear - steep ground and channels on
        slopes; deposition - wet or concave flats; debris - gentle ground at the foot of steep slopes.
        """
        slope, wet = self.slope, self.moisture
        flow = (np.clip((wet - 0.45) / 0.45, 0.0, 1.0) * _smoothstep(1.0, 5.0, slope)).astype(np.float32)
        if key == "flow":
            return flow
        if key == "erosion":
            w = 0.7 * _smoothstep(18.0, 42.0, slope) + 0.8 * flow * _smoothstep(4.0, 20.0, slope)
            return np.clip(w, 0.0, 1.0).astype(np.float32)
        if key == "deposition":
            flat = 1.0 - _smoothstep(2.0, 8.0, slope)
            return np.clip(flat * (0.6 * np.clip(self.curvature, 0.0, 1.0) + 0.8 * wet), 0.0, 1.0).astype(np.float32)
        if key == "debris":
            cell = self.size / max(self.n - 1, 1)
            steep = _smoothstep(30.0, 45.0, slope).astype(np.float32)
            reach = max(int(round(15.0 / cell)), 1)
            near = ndimage.gaussian_filter(ndimage.maximum_filter(steep, size=2 * reach + 1), reach / 2.0)
            return np.clip(near * (1.0 - _smoothstep(20.0, 35.0, slope)), 0.0, 1.0).astype(np.float32)
        return np.zeros((self.n, self.n), np.float32)


def layer_weight(layer, f, seed, mask=None):
    """Weight in [0,1] of `layer` at every pixel."""
    b = max(layer.blend, 0.0)
    w = None
    w = _mul(w, _band(f.rel_height, layer.height_min, layer.height_max, 5.0 * b, 0.0, 100.0))
    w = _mul(w, _band(f.slope, layer.slope_min, layer.slope_max, 5.0 * b, 0.0, 90.0))
    w = _mul(w, _band(f.moisture, layer.moisture_min, layer.moisture_max, 0.15 * b, 0.0, 1.0))
    edge = 0.1 + 0.4 * b + 0.05
    if layer.curvature.startswith("Hollows"):
        w = _mul(w, _smoothstep(0.1, edge, f.curvature))
    elif layer.curvature.startswith("Ridges"):
        w = _mul(w, _smoothstep(0.1, edge, -f.curvature))
    elif layer.curvature == "Flat":
        w = _mul(w, 1.0 - _smoothstep(0.1, edge, np.abs(f.curvature)))
    if layer.aspect != "Any":
        sign = 1.0 if layer.aspect.startswith("Sun") else -1.0
        w = _mul(w, _smoothstep(0.05, 0.1 + 0.5 * b, sign * f.facing))
    key = EROSION_OPTIONS.get(layer.erosion)
    if key is not None:
        w = _mul(w, _band(f.erosion(key), layer.erosion_min, layer.erosion_max, 0.1 * b, 0.0, 1.0))
    if layer.forest != "Any":
        p = f.forest if f.forest is not None else np.zeros((f.n, f.n), np.float32)
        if layer.forest == "Under Forest":
            w = _mul(w, p)
        elif layer.forest == "Outside Forest":
            w = _mul(w, 1.0 - p)
        else:
            w = _mul(w, np.clip(4.0 * p * (1.0 - p), 0.0, 1.0))
    if layer.road_min > 0.0 or layer.road_max > 0.0:
        d = f.road_distance
        if d is None:
            if layer.road_max > 0.0:
                return np.zeros((f.n, f.n), np.float32)  # "near roads" without roads matches nothing
        else:
            hi = layer.road_max if layer.road_max > 0.0 else np.inf
            w = _mul(w, _band(d, layer.road_min, hi, 3.0 * b, 0.0, np.inf))
    if layer.water != "Any":
        wd = f.water_distance
        if wd is None:
            if layer.water in ("Underwater", "Shore"):
                return np.zeros((f.n, f.n), np.float32)  # no water anywhere
        else:
            soft = 2.0 * b
            if layer.water == "Underwater":
                w = _mul(w, (wd <= layer.underwater_margin).astype(np.float32))
            elif layer.water == "Shore":
                band = _band(wd, 0.5, max(layer.shore_width, 0.5), soft, 0.0, np.inf)
                w = _mul(w, band if band is not None else (wd > 0).astype(np.float32))
            else:  # Dry
                w = _mul(w, (wd > 0.0).astype(np.float32))
    if layer.coverage <= 0.0:
        return np.zeros((f.n, f.n), np.float32)
    if layer.coverage < 100.0:
        g = min(f.n, 512)
        noise = fbm_noise(g, f.size, max(layer.noise_scale, 1.0), seed)
        t = float(np.quantile(noise, 1.0 - layer.coverage / 100.0))
        e = 0.05 + 0.5 * b
        w = _mul(w, _resize(_smoothstep(t - e, t + e, noise), f.n))
    if mask is not None:
        w = _mul(w, np.clip(mask, 0.0, 1.0))
    if w is None:
        return np.ones((f.n, f.n), np.float32)
    return np.clip(w, 0.0, 1.0).astype(np.float32, copy=False)


def paint_ground_cover(heightmap, size, layers, seed=1, mask=None, moisture=None, forest=None,
                       road_distance=None, cancel=None, water_distance=None, erosion=None, sun_azimuth=200.0,
                       fields=None):
    """
    Returns the index map (uint8 at heightmap resolution).
    Layers paint bottom (index 0) to top; UNPAINTED where nothing applies.
    fields: GroundFields built by the caller (kept for the layer weight view), else built here.
    """
    f = fields if fields is not None else GroundFields(
        heightmap, size, moisture=moisture, forest=forest, road_distance=road_distance,
        water_distance=water_distance, erosion=erosion, sun_azimuth=sun_azimuth)
    rng = np.random.RandomState(int(seed) % (2 ** 31))
    dither = rng.rand(f.n, f.n).astype(np.float32)
    index = np.full((f.n, f.n), UNPAINTED, dtype=np.uint8)
    mask_cpu = None if mask is None else np.asarray(mask, dtype=np.float32)
    for i, layer in enumerate(layers[:UNPAINTED]):  # the node's layers, then its underwater bed
        if cancel is not None:
            cancel()
        if not layer.enabled:
            continue
        w = layer_weight(layer, f, layer_seed(seed, layer), mask_cpu)
        index[w > dither] = i
        # Decorrelate the dither between layers so blends don't line up
        dither = np.roll(dither, (37, 91), axis=(0, 1))
    return index


def layer_seed(seed, layer):
    """Noise seed of a layer: from its stable id (seed_offset), not its position in the list."""
    return int(seed) * 7919 + 102 * int(layer.seed_offset)


def road_distance_field(road_entities, n, size):
    """Metres from the nearest road surface (any class), or None without roads."""
    union = None
    for ent in road_entities:
        for m in ent.road_masks.values():
            if m is None:
                continue
            mm = m >= 128
            if mm.shape[0] != n:
                mm = _resize(mm.astype(np.float32), n) >= 0.5
            union = mm if union is None else (union | mm)
    if union is None or not union.any():
        return None
    cell = float(size) / (n - 1)
    return (ndimage.distance_transform_edt(~union) * cell).astype(np.float32)


SOLO_OTHER = (0.22, 0.22, 0.22)    # isolate view: pixels of other layers
SOLO_NONE = (0.0, 0.0, 0.0)        # isolate view: unpainted pixels


def preview_rgb(index, colors, max_resolution=1024, solo=None):
    """
    RGB float image from an index map and per-layer colours; unpainted pixels are white.
    solo: a layer index to isolate: its pixels in its colour, other layers dark grey, unpainted black.
    """
    step = max(1, int(np.ceil(index.shape[0] / max_resolution)))
    idx = index[::step, ::step]
    if solo is None:
        lut = np.ones((256, 3), np.float32)
        for i, c in enumerate(colors):
            lut[i] = c
    else:
        lut = np.empty((256, 3), np.float32)
        lut[:] = SOLO_OTHER
        lut[UNPAINTED] = SOLO_NONE
        if 0 <= solo < len(colors):
            lut[solo] = colors[solo]
    return lut[idx]
