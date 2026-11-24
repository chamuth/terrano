"""
Ambient sound: where a level sounds like what (Qt-free).

BeamNG plays level ambience through four mechanisms (read from the stock levels and the game's
lua/ge/extensions/core/audioForest.lua and audioRibbon.lua), all reproduced here:
  - 2D zones: SFXSpace boxes whose `soundAmbience` names an SFXAmbience datablock. The datablocks are
    global (gameengine.zip art/datablocks/managedDatablocks.datablocks.json), so levels define none.
  - A reverb snapshot: one non-3D SFXEmitter playing `snapshot:>Reverb_...`.
  - Wind in the trees plus a roomtone bed: dynamicAudioEmitters/forestData.audioSFX.json (an event and
    a size class per forest shape; the game builds its emitter cloud from the level's Forest).
  - Rivers: dynamicAudioEmitters/ribbonData.audioSFX.json, ribbons of left/right bank node pairs.
  - Point sources (lake shores): 3D SFXEmitters with an FMOD event.

The Ambience node (ambience_entity.py) fills an AmbienceSet from the preceding nodes; the exporter
(src/exporters/ambience.py) writes it, and the Real preview mixes stand-in samples from it
(src/preview/ambience_mix.py). Coordinates are editor world x/z (centred on the map) throughout.
"""
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

ZONE_CLASSES = ("Field", "Forest", "Forest River", "Hill", "Mountain", "Coast", "Town")
# Editor preview colours
ZONE_COLORS = {"Field": (196, 184, 96), "Forest": (58, 130, 62), "Forest River": (52, 140, 120),
               "Hill": (150, 150, 92), "Mountain": (140, 128, 120), "Coast": (90, 160, 200), "Town": (200, 110, 90)}

# Global SFXAmbience datablocks with a sound (game 0.40); "" = no zone for that class
SFX_AMBIENCES = (
    "", "Amb_ATT_Generic", "Amb_ATT_Mountain", "Amb_CD_Field", "Amb_EC_Field", "Amb_EC_Forest_Coast",
    "Amb_EC_Forest_Main", "Amb_EC_Forest_River", "Amb_EC_Town", "Amb_IS_Field", "Amb_IS_Industrial",
    "Amb_IS_Port", "Amb_IT_Field_01", "Amb_IT_Field_02", "Amb_IT_Hill_01", "Amb_IT_Hill_02", "Amb_IT_Mountain",
    "Amb_IT_Ocean", "Amb_IT_Town", "Amb_JR_693", "Amb_JR_699", "Amb_JR_739", "Amb_JR_767", "Amb_JR_Amazon",
    "Amb_JR_Felix", "Amb_JV_Mountain", "Amb_Ocean_523", "Amb_SI_Field", "Amb_SI_Mountain", "Amb_UT_Roaring",
    "Amb_UT_Vegetation", "Amb_WC_Bridge", "Amb_WC_City", "Amb_WC_Empty", "Amb_WC_Field", "Amb_WC_Forest",
    "Amb_WC_Mountain", "Amb_WC_Town", "Amb_WC_Warehouse", "Amb_Water_Laps_Rock",
)

# Reverb snapshot datablock -> its track (one is misspelt in the game: "Reberb_IS_Open")
REVERB_SNAPSHOTS = {
    "": "", "Reverb_ATT_Forest": "snapshot:>Reverb_ATT_Forest", "Reverb_ATT_Mountains": "snapshot:>Reverb_ATT_Mountains",
    "Reverb_CL": "snapshot:>Reverb_CL", "Reverb_EC": "snapshot:>Reverb_EC", "Reverb_IS_Open": "snapshot:>Reberb_IS_Open",
    "Reverb_IT_Mountains": "snapshot:>Reverb_IT_Mountains", "Reverb_IT_Open": "snapshot:>Reverb_IT_Open",
    "Reverb_JR": "snapshot:>Reverb_JR", "Reverb_JV": "snapshot:>Reverb_JV", "Reverb_SI": "snapshot:>Reverb_SI",
    "Reverb_SI_Rocks": "snapshot:>Reverb_SI_Rocks", "Reverb_UT": "snapshot:>Reverb_UT",
    "Reverb_WC_Open": "snapshot:>Reverb_WC_Open", "Reverb_WC_City": "snapshot:>Reverb_WC_City",
}

# Wind-in-trees biomes of the stock forestData files: (main event, roomtone event)
WIND_BIOMES = {
    "Coniferous / Deciduous 1": ("event:>Ambient>Wind>Wind_ConiferousDeciduous_01",
                                 "event:>Ambient>Roomtones>Roomtone_ConiferousDeciduous_01"),
    "Coniferous / Deciduous 2": ("event:>Ambient>Wind>Wind_ConiferousDeciduous_02",
                                 "event:>Ambient>Roomtones>Roomtone_ConiferousDeciduous_02"),
    "Mediterranean 1": ("event:>Ambient>Wind>Wind_Mediterranean_01", "event:>Ambient>Roomtones>Roomtone_Mediterranean_01"),
    "Mediterranean 2": ("event:>Ambient>Wind>Wind_Mediterranean_02", "event:>Ambient>Roomtones>Roomtone_Mediterranean_02"),
    "Tropical": ("event:>Ambient>Wind>Wind_Tropical", "event:>Ambient>Roomtones>Roomtone_Tropical"),
    "Desert 1": ("event:>Ambient>Wind>Wind_Desert_01", "event:>Ambient>Roomtones>Roomtone_Desert_01"),
    "Desert 2": ("event:>Ambient>Wind>Wind_Desert_02", "event:>Ambient>Roomtones>Roomtone_Desert_02"),
}

RIVER_EVENT = "event:>Ambient>Water>River"
RIVER_FRONT_EVENT = "event:>Ambient>Rivers>front"
WATERFALL_EVENT = "event:>Ambient>Water>Waterfall"
SHORE_EVENT = "event:>Ambient>Maps>East Coast>Water QP04 419_Large"   # lake laps (the American Road mod's)

# Stand-in samples for the Real preview (FMOD events only play in the game): loops in the game's
# common content/art_sound.zip
S_AMB, S_BIRDS, S_WINDTREES = "/art/sound/environment/amb.ogg", "/art/sound/environment/amb_birds_01.ogg", \
    "/art/sound/environment/amb_windtrees_01.ogg"
S_RIVER, S_BEACH, S_BEACH2 = "/art/sound/environment/amb_river_crossing_01.ogg", \
    "/art/sound/environment/amb_beach_close_01.ogg", "/art/sound/environment/amb_beach_close_02.ogg"
S_WIND = "/art/sound/wind.ogg"
PREVIEW_SOUNDS = {"Field": S_AMB, "Forest": S_BIRDS, "Forest River": S_BIRDS, "Hill": S_AMB, "Mountain": S_WIND,
                  "Coast": S_BEACH, "Town": S_AMB, "Wind": S_WINDTREES, "River": S_RIVER, "Shore": S_BEACH2}

# Region presets (chosen by the datablocks' names; the stock levels they come from)
REGIONS = ("East Coast", "West Coast", "Italy", "Island", "Jungle", "Desert")
_REGION_TABLE = {
    #               Field              Forest                 Forest River           Hill
    #               Mountain           Coast                  Town                   biome, reverb
    "East Coast": ("Amb_EC_Field", "Amb_EC_Forest_Main", "Amb_EC_Forest_River", "Amb_EC_Field",
                   "Amb_WC_Mountain", "Amb_EC_Forest_Coast", "Amb_EC_Town", "Coniferous / Deciduous 1", "Reverb_EC"),
    "West Coast": ("Amb_WC_Field", "Amb_WC_Forest", "Amb_WC_Forest", "Amb_WC_Field",
                   "Amb_WC_Mountain", "Amb_Ocean_523", "Amb_WC_Town", "Coniferous / Deciduous 2", "Reverb_WC_Open"),
    "Italy": ("Amb_IT_Field_01", "Amb_IT_Hill_02", "Amb_IT_Hill_02", "Amb_IT_Hill_01",
              "Amb_IT_Mountain", "Amb_IT_Ocean", "Amb_IT_Town", "Mediterranean 1", "Reverb_IT_Open"),
    "Island": ("Amb_SI_Field", "Amb_SI_Field", "Amb_SI_Field", "Amb_SI_Field",
               "Amb_SI_Mountain", "Amb_Ocean_523", "Amb_IS_Port", "Mediterranean 2", "Reverb_SI"),
    "Jungle": ("Amb_JR_Felix", "Amb_JR_Amazon", "Amb_JR_693", "Amb_JR_739",
               "Amb_JR_767", "Amb_Ocean_523", "Amb_JR_699", "Tropical", "Reverb_JR"),
    "Desert": ("Amb_UT_Vegetation", "Amb_UT_Vegetation", "Amb_UT_Vegetation", "Amb_JV_Mountain",
               "Amb_UT_Roaring", "Amb_Water_Laps_Rock", "Amb_WC_Empty", "Desert 1", "Reverb_UT"),
}
REGION_PRESETS = {
    region: dict({f"{cls} Ambience": row[i] for i, cls in enumerate(ZONE_CLASSES)},
                 **{"Wind Biome": row[7], "Reverb": row[8]})
    for region, row in _REGION_TABLE.items()
}

# Forest audio size classes of the game (classSel): 1 small, 2 medium, 3 large
TREE_CLASSES = ("Off", "Small", "Medium", "Large")
TIER_CLASS_DEFAULTS = {"Canopy": "Large", "Small Trees": "Medium", "Shrubs": "Small", "Rocks": "Off",
                       "Clutter": "Off"}
CLASS_WEIGHT = {"Off": 0.0, "Small": 0.3, "Medium": 0.6, "Large": 1.0}

FOREST_GRID_CELL = 16.0     # m: forest density grid for the preview mixer
WORK_MAX = 512              # classification works on at most this grid


@dataclass
class ZoneParams:
    cell: float = 128.0              # m: zone tiles before merging
    forest_cover: float = 0.4        # share of a tile in forest to call it forest
    town_cover: float = 0.25
    coast_reach: float = 80.0        # m from lake or sea water
    river_reach: float = 100.0       # m from a river: Forest River
    hill_height: float = 45.0        # % of the height range
    mountain_height: float = 75.0
    mountain_slope: float = 25.0     # deg (mean over the tile)


@dataclass
class Ribbon:
    left: np.ndarray                 # (N, 2) world x/z of the left bank, N >= 2
    right: np.ndarray                # (N, 2)
    z: np.ndarray                    # (N,) water surface
    depth: np.ndarray                # (N,)
    waterfall: bool = False
    speed: float = 1.0
    name: str = ""

    def centre(self):
        return (self.left + self.right) * 0.5

    def widths(self):
        return np.linalg.norm(self.left - self.right, axis=1)


@dataclass
class AmbienceSet:
    zones: list = field(default_factory=list)       # [(class, x0, z0, x1, z1)] disjoint world rectangles
    ribbons: list = field(default_factory=list)     # [Ribbon]
    shores: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), np.float32))  # x, water z, z
    forest_grid: np.ndarray = None                   # (g, g) weighted tree count per FOREST_GRID_CELL^2
    size: float = 1000.0

    def count(self):
        return len(self.zones), len(self.ribbons), len(self.shores)


# --- Helpers ------------------------------------------------------------------------------------------

def _resize(grid, n, order=1):
    grid = np.asarray(grid, np.float32)
    if grid.shape[0] == n:
        return grid
    return ndimage.zoom(grid, n / grid.shape[0], order=order, mode="nearest", grid_mode=False)[:n, :n].astype(np.float32)


def _tile_mean(grid, m):
    """Mean of an (n, n) grid over m x m equal tiles (resampled to a multiple of m first)."""
    k = max(2, int(np.ceil(64 / m)))
    g = _resize(grid, m * k)
    return g.reshape(m, k, m, k).mean(axis=(1, 3))


def merge_rectangles(labels):
    """Greedy cover of a (m, m) label grid (-1 = none) by disjoint same-label rectangles:
    [(label, r0, c0, r1, c1)] with r1/c1 exclusive."""
    m_r, m_c = labels.shape
    used = np.zeros(labels.shape, bool)
    out = []
    for r in range(m_r):
        for c in range(m_c):
            lab = labels[r, c]
            if used[r, c] or lab < 0:
                continue
            c1 = c + 1
            while c1 < m_c and labels[r, c1] == lab and not used[r, c1]:
                c1 += 1
            r1 = r + 1
            while r1 < m_r and np.all(labels[r1, c:c1] == lab) and not used[r1, c:c1].any():
                r1 += 1
            used[r:r1, c:c1] = True
            out.append((int(lab), r, c, r1, c1))
    return out


def river_field(rivers, n, size):
    """Metres from the nearest river centreline (n x n), or None without rivers."""
    if not rivers:
        return None
    from PIL import Image, ImageDraw
    img = Image.new("L", (n, n), 0)
    draw = ImageDraw.Draw(img)
    cell = size / (n - 1)
    for r in rivers:
        px = (np.asarray(r.points, np.float64) + size / 2.0) / cell
        w = max(1, int(round(float(np.mean(r.width)) / cell)))
        draw.line([tuple(map(float, p)) for p in px], fill=255, width=w)
    on = np.asarray(img) > 0
    if not on.any():
        return None
    return (ndimage.distance_transform_edt(~on) * cell).astype(np.float32)


def standing_water(water_nodes, n):
    """(standing water mask n x n: lakes, swamps and sea, not rivers; level map) over Water nodes."""
    from src.core.water import merge_water
    level, wet = merge_water(water_nodes, n)
    if wet is None:
        return None, None
    rivers = [r for e in water_nodes for r in getattr(getattr(e, "water", None), "rivers", [])]
    size = next((float(e.water.size) for e in water_nodes if getattr(e, "water", None) is not None), 1000.0)
    dist = river_field(rivers, n, size)
    stand = wet.copy()
    if dist is not None:
        # Drop the river corridors (a little wider than the widest channel)
        reach = max(float(np.max(r.width)) for r in rivers) * 0.75 + 1.5 * size / (n - 1)
        stand &= dist > reach
    # Rivers that run into a lake leave a thin tail: keep blobs of a few pixels and more only
    stand = ndimage.binary_opening(stand, iterations=1)
    return stand, level


# --- Zones --------------------------------------------------------------------------------------------

def classify_zones(hm, size, p, mask=None, forest=None, town=None, coast_dist=None, river_dist=None):
    """
    Zone tiles of `p.cell` metres, merged into disjoint rectangles: [(class, x0, z0, x1, z1)].
    forest: forest field 0..1 (any size), town: settlement footprints 0..1, coast_dist / river_dist:
    metres from standing water / rivers (None when there is none). Tiles mostly outside `mask` get no zone.
    """
    hm = np.asarray(hm, np.float32)
    n = hm.shape[0]
    m = int(max(1, min(128, round(size / max(p.cell, 1.0)))))
    lo, hi = float(hm.min()), float(hm.max())
    rel = _tile_mean((hm - lo) / max(hi - lo, 1e-6) * 100.0, m)
    cell = size / (n - 1)
    gy, gx = np.gradient(hm, cell)
    slope = _tile_mean(np.degrees(np.arctan(np.hypot(gx, gy))), m)
    labels = np.full((m, m), ZONE_CLASSES.index("Field"), np.int32)
    labels[rel >= p.hill_height] = ZONE_CLASSES.index("Hill")
    labels[(rel >= p.mountain_height) | (slope >= p.mountain_slope)] = ZONE_CLASSES.index("Mountain")
    if forest is not None:
        fo = _tile_mean(forest, m) >= p.forest_cover
        labels[fo] = ZONE_CLASSES.index("Forest")
        if river_dist is not None:
            near = _tile_mean((river_dist <= p.river_reach).astype(np.float32), m) > 0.15
            labels[fo & near] = ZONE_CLASSES.index("Forest River")
    if coast_dist is not None:
        labels[_tile_mean((coast_dist <= p.coast_reach).astype(np.float32), m) > 0.3] = ZONE_CLASSES.index("Coast")
    if town is not None:
        labels[_tile_mean(town, m) >= p.town_cover] = ZONE_CLASSES.index("Town")
    if mask is not None:
        labels[_tile_mean(mask, m) < 0.5] = -1
    step = size / m
    out = []
    for lab, r0, c0, r1, c1 in merge_rectangles(labels):
        out.append((ZONE_CLASSES[lab], -size / 2 + c0 * step, -size / 2 + r0 * step,
                    -size / 2 + c1 * step, -size / 2 + r1 * step))
    return out


# --- Rivers ---------------------------------------------------------------------------------------------

def _resample(points, spacing):
    """Arc-length positions (s) of samples every `spacing` m along a polyline, ends included."""
    seg = np.linalg.norm(np.diff(points, axis=0), axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = s[-1]
    k = max(1, int(np.ceil(total / max(spacing, 1.0))))
    return s, np.linspace(0.0, total, k + 1)


def river_ribbons(rivers, spacing=25.0, waterfall_slope=8.0, speed=1.0, min_run=30.0):
    """
    Ribbons along rivers (water.River: points, surface, width, depth): bank pairs every `spacing` m.
    A river is split where its surface falls steeper than `waterfall_slope` % over at least `min_run` m;
    those runs are waterfall ribbons (faster).
    """
    out = []
    for ri, r in enumerate(rivers):
        pts = np.asarray(r.points, np.float64)
        if len(pts) < 2:
            continue
        s, si = _resample(pts, spacing)
        if s[-1] < 2.0:
            continue
        c = np.column_stack([np.interp(si, s, pts[:, 0]), np.interp(si, s, pts[:, 1])])
        z = np.interp(si, s, np.asarray(r.surface, np.float64))
        w = np.interp(si, s, np.asarray(r.width, np.float64))
        d = np.interp(si, s, np.asarray(r.depth, np.float64))
        t = np.gradient(c, axis=0)
        t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-9)
        nrm = np.column_stack([-t[:, 1], t[:, 0]])
        left, right = c + nrm * (w[:, None] / 2), c - nrm * (w[:, None] / 2)
        # Steep runs: per-gap grade of the surface
        grade = -np.diff(z) / np.maximum(np.diff(si), 1e-6) * 100.0
        steep = np.concatenate([grade >= waterfall_slope, [False]])
        if len(steep) > 1:
            steep[-1] = steep[-2]
        # Runs of equal steepness, short ones folded into their neighbours
        runs, a = [], 0
        for i in range(1, len(si) + 1):
            if i == len(si) or steep[i] != steep[a]:
                runs.append([a, i - 1, bool(steep[a])])
                a = i
        merged = []
        for run in runs:
            length = si[run[1]] - si[run[0]]
            if merged and (length < min_run or merged[-1][2] == run[2]):
                merged[-1][1] = run[1]
            else:
                merged.append(run)
        if len(merged) > 1 and si[merged[0][1]] - si[merged[0][0]] < min_run:
            merged[1][0] = merged[0][0]
            merged.pop(0)
        for k, (i0, i1, fall) in enumerate(merged):
            # Pieces share their end pair so the sound is continuous
            j1 = min(i1 + 1, len(si) - 1)
            if j1 - i0 < 1:
                continue
            sl = slice(i0, j1 + 1)
            out.append(Ribbon(left=left[sl].astype(np.float32), right=right[sl].astype(np.float32),
                              z=z[sl].astype(np.float32), depth=d[sl].astype(np.float32), waterfall=fall,
                              speed=float(speed) * (1.5 if fall else 1.0),
                              name=f"River {ri + 1}" + (f" {k + 1}" if len(merged) > 1 else "")))
    return out


# --- Shores ---------------------------------------------------------------------------------------------

def shore_points(standing, level, size, spacing, seed=1):
    """(k, 3) x, water level, z points on the edge of standing water, at least `spacing` m apart."""
    if standing is None or not standing.any():
        return np.zeros((0, 3), np.float32)
    n = standing.shape[0]
    cell = size / (n - 1)
    edge = standing & ~ndimage.binary_erosion(standing, iterations=1, border_value=1)
    rows, cols = np.nonzero(edge)
    if len(rows) == 0:
        return np.zeros((0, 3), np.float32)
    rng = np.random.RandomState(seed)
    order = rng.permutation(len(rows))
    rows, cols = rows[order], cols[order]
    xz = np.column_stack([cols * cell - size / 2, rows * cell - size / 2])
    # Greedy thinning on a hash grid of `spacing` cells
    keep, buckets = [], {}
    sp2 = spacing * spacing
    for i, (x, z) in enumerate(xz):
        key = (int(np.floor(x / spacing)), int(np.floor(z / spacing)))
        ok = True
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for j in buckets.get((key[0] + dx, key[1] + dz), ()):
                    if (xz[j, 0] - x) ** 2 + (xz[j, 1] - z) ** 2 < sp2:
                        ok = False
                        break
                if not ok:
                    break
            if not ok:
                break
        if ok:
            keep.append(i)
            buckets.setdefault(key, []).append(i)
    keep = np.array(sorted(keep, key=lambda i: (rows[i], cols[i])), np.intp)
    lv = level[rows[keep], cols[keep]] if level is not None else np.zeros(len(keep))
    return np.column_stack([xz[keep, 0], np.nan_to_num(lv), xz[keep, 1]]).astype(np.float32)


# --- Forest ---------------------------------------------------------------------------------------------

def forest_grid(foliage_nodes, size, tier_classes):
    """(g, g) weighted tree counts per FOREST_GRID_CELL^2 cell from Foliage nodes' instances, weighted by
    the tier's audio class (CLASS_WEIGHT); None without trees."""
    g = max(1, int(np.ceil(size / FOREST_GRID_CELL)))
    out = np.zeros((g, g), np.float32)
    any_tree = False
    for e in foliage_nodes:
        fs = getattr(e, "foliage", None)
        if fs is None:
            continue
        for name, tier in fs.tiers.items():
            w = CLASS_WEIGHT.get(tier_classes.get(name, "Off"), 0.0)
            if w <= 0.0 or len(tier) == 0:
                continue
            idx = np.clip(((np.asarray(tier.xz, np.float64) + size / 2) / FOREST_GRID_CELL).astype(np.intp), 0, g - 1)
            np.add.at(out, (idx[:, 1], idx[:, 0]), w)
            any_tree = True
    return out if any_tree else None


def forest_cover(foliage_nodes, n):
    """Max of the preceding Foliage nodes' forest-patch fields at n x n, or None."""
    out = None
    for e in foliage_nodes:
        f = getattr(getattr(e, "foliage", None), "forest", None)
        if f is None:
            continue
        f = _resize(f, n)
        out = f if out is None else np.maximum(out, f)
    return out
