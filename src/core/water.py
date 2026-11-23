"""
Water: rivers, lakes, sea level and swamps, carved into the terrain and kept as vector data
for previews and exporters (BeamNG River / WaterBlock / WaterPlane).

Hydrology runs on a working grid (<= `resolution`, CPU):
- sink filling (Priority-Flood+eps) and D8 flow accumulation (src/core/hydrology.py)
- lakes: depressions of the filled DEM (filled - dem) deeper than `lake_min_depth` and larger
  than `lake_min_area`; the water level is the basin's spill height minus `shore_drop`
- sea: everything below `sea_level`
- rivers: cells draining at least `river_min_catchment` km2, traced down the D8 receiver tree
  and cut into segments at sources and confluences. Segments end in lakes, the sea or at the
  map edge. Width grows with sqrt(catchment); the water surface never rises downstream and a
  tributary meets its main river at the same level.
- swamps: wet (high flow accumulation), flat, concave ground, broken up by noise.

Carving runs at full resolution: river beds get a parabolic cross-section below the water
surface with banks rising at `bank_slope`; lakes can be deepened; swamps become shallow pans.
Carving only ever lowers the terrain.

Coordinates: world x/z in [-size/2, size/2] like roads; pixel col = (x + size/2)/size*(n-1).
BeamNG conventions (checked against shipped mods): a WaterBlock's position is the box centre
in x/y and the water surface in z, the box extending scale.z downwards; River node z is the
water surface and `depth` extends down from it.
"""
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

from src.core.backend import to_cpu
from src.core.hydrology import fill_sinks, compute_flow_accumulation, _d8_receivers
from src.core.foliage import _resize, fbm_noise, _smoothstep
from src.core.roads import resample_polyline, world_to_pixel, pixel_to_world
from src.core.road_carving import project_pixels

MAP_RES = 1024          # max resolution of the stored level/wet maps
MAX_SWAMP_BLOCKS = 3000


@dataclass
class WaterParams:
    resolution: int = 512             # hydrology working grid
    seed: int = 1
    # Rivers
    rivers: bool = True
    river_min_catchment: float = 0.5  # km2 drained before a channel starts
    source_width: float = 3.0         # m at the source
    max_width: float = 40.0
    depth_ratio: float = 0.12         # depth = ratio * width
    max_depth: float = 4.0
    bank_width: float = 15.0          # how far beyond the water edge banks are shaped (m)
    bank_slope: float = 0.5           # rise/run of the banks
    freeboard: float = 0.3            # water surface below the original ground
    # Lakes
    lakes: bool = True
    lake_min_depth: float = 2.0       # m (deepest point of the basin)
    lake_min_area: float = 2.0        # ha
    shore_drop: float = 0.3           # water level below the spill height (m)
    lake_deepen: float = 0.0          # extra depth towards the middle (m)
    # Sea
    sea: bool = False
    sea_level: float = 0.0
    # Swamps
    swamps: bool = False
    swamp_wetness: float = 0.75       # 0..1 flow-accumulation wetness threshold
    swamp_max_slope: float = 3.0      # degrees
    swamp_coverage: float = 50.0      # % of the suitable area
    swamp_scale: float = 120.0        # noise scale (m)
    swamp_depth: float = 0.4          # pan depth (m)
    # Export
    block_tile: float = 32.0          # WaterBlock tile size (m)


@dataclass
class River:
    points: np.ndarray        # (N, 2) world x/z, upstream -> downstream
    surface: np.ndarray       # (N,) water surface height
    width: np.ndarray         # (N,)
    depth: np.ndarray         # (N,)

    def length(self):
        return float(np.sum(np.linalg.norm(np.diff(self.points, axis=0), axis=1)))


@dataclass
class WaterBody:
    kind: str                  # "lake" | "swamp"
    level: float               # water surface height
    area: float                # wet area (m2)
    blocks: list = field(default_factory=list)  # [(x0, z0, x1, z1, bottom)] world rectangles


@dataclass
class WaterSet:
    rivers: list = field(default_factory=list)
    bodies: list = field(default_factory=list)
    sea_level: float = None
    level_map: np.ndarray = None   # (m, m) water surface height, NaN where dry
    wet_map: np.ndarray = None     # (m, m) bool: water above the (carved) ground
    size: float = 1000.0
    warnings: list = field(default_factory=list)
    carved: np.ndarray = None      # the terrain as the Water node left it (see WaterEntity.on_process)

    def is_empty(self):
        return not self.rivers and not self.bodies and self.sea_level is None

    def wet(self, n):
        """Wet mask resampled (nearest) to n x n, or None."""
        if self.wet_map is None:
            return None
        return _nearest(self.wet_map, n)

    def levels(self, n):
        if self.level_map is None:
            return None
        return _nearest(self.level_map, n)

    def to_dict(self):
        return {
            "terrain_size": self.size,
            "sea_level": self.sea_level,
            "rivers": [{"points": np.column_stack([r.points[:, 0], r.surface, r.points[:, 1]]).round(3).tolist(),
                        "width": np.round(r.width, 3).tolist(), "depth": np.round(r.depth, 3).tolist()}
                       for r in self.rivers],
            "bodies": [{"kind": b.kind, "level": round(b.level, 3), "area": round(b.area, 1),
                        "blocks": [[round(float(v), 3) for v in blk] for blk in b.blocks]}
                       for b in self.bodies],
        }


def _nearest(grid, n):
    if grid.shape[0] == n:
        return grid
    pos = np.rint(np.linspace(0, grid.shape[0] - 1, n)).astype(np.intp)
    return grid[np.ix_(pos, pos)]


def merge_water(entities, n):
    """(level map n x n with NaN where dry, wet bool n x n) over several Water nodes, or (None, None)."""
    level, wet = None, None
    for e in entities:
        ws = getattr(e, "water", None)
        if ws is None or ws.level_map is None:
            continue
        lv, wt = ws.levels(n), ws.wet(n)
        if level is None:
            level, wet = lv.copy(), wt.copy()
        else:
            level = np.fmax(level, lv)
            wet |= wt
    return level, wet


def water_distance(entities, n, size):
    """Metres from the nearest water (0 in water), or None without water."""
    _, wet = merge_water(entities, n)
    if wet is None or not wet.any():
        return None
    return (ndimage.distance_transform_edt(~wet) * (float(size) / (n - 1))).astype(np.float32)


# ---------------------------------------------------------------------------
# Rivers
# ---------------------------------------------------------------------------

# River sources taper over this many metres (at most) from SOURCE_TIP x their width
SOURCE_TAPER = 30.0
SOURCE_TIP = 0.15


def _trace_segments(channel, recv, indeg):
    """Cut the channel cells' receiver tree into paths between sources/confluences/outlets."""
    flat = channel.ravel()
    cells = np.flatnonzero(flat)
    starts = cells[(indeg[cells] == 0) | (indeg[cells] >= 2)]
    segments = []
    for s0 in starts.tolist():
        path = [s0]
        c = s0
        while True:
            r = int(recv[c])
            if r < 0:
                break
            path.append(r)
            if not flat[r] or indeg[r] >= 2:
                break
            c = r
        if len(path) >= 2:
            segments.append(path)
    return segments


def _chaikin(points, iterations=2):
    pts = np.asarray(points, dtype=np.float64)
    for _ in range(iterations):
        if len(pts) < 3:
            break
        a, b = pts[:-1], pts[1:]
        mid = np.empty((2 * len(a), 2))
        mid[0::2], mid[1::2] = 0.75 * a + 0.25 * b, 0.25 * a + 0.75 * b
        pts = np.vstack([pts[:1], mid[1:-1], pts[-1:]])
    return pts


def _along(points, values, new_points):
    """Re-map per-point values onto another polyline by normalised arc length."""
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    t = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(new_points, axis=0), axis=1))])
    s = s / max(s[-1], 1e-9)
    t = t / max(t[-1], 1e-9)
    return [np.interp(t, s, v) for v in values]


def _build_rivers(dem, filled, acc, cell, size, p, stop_level, allowed):
    """River polylines (world) from the working-grid hydrology."""
    g = dem.shape[0]
    area_km2 = acc.astype(np.float64) * cell * cell / 1e6
    stop = np.isfinite(stop_level)
    channel = (area_km2 >= p.river_min_catchment) & ~stop & allowed
    if not channel.any():
        return []
    recv = _d8_receivers(filled)
    flat = channel.ravel()
    cells = np.flatnonzero(flat)
    r = recv[cells]
    ok = (r >= 0)
    ok[ok] &= flat[r[ok]]
    indeg = np.bincount(r[ok], minlength=g * g)

    # Water surface per cell: ground minus freeboard, never rising downstream; cells where a
    # river enters a lake or the sea take that water level.
    surf = dem.ravel().astype(np.float64) - p.freeboard
    sl = stop_level.ravel()
    surf[stop.ravel()] = sl[stop.ravel()]
    order = cells[np.argsort(-filled.ravel()[cells], kind="stable")]  # upstream first
    for c in order.tolist():
        t = int(recv[c])
        if t >= 0 and flat[t] and surf[t] > surf[c]:
            surf[t] = surf[c]

    width = np.clip(p.source_width * np.sqrt(np.maximum(area_km2.ravel(), 1e-9) / max(p.river_min_catchment, 1e-9)),
                    p.source_width, max(p.max_width, p.source_width))
    depth = np.clip(p.depth_ratio * width, 0.3, max(p.max_depth, 0.3))

    rivers = []
    for path in _trace_segments(channel, recv, indeg):
        path = np.asarray(path)
        rc = np.column_stack([path // g, path % g]).astype(np.float64)
        raw = pixel_to_world(rc[:, ::-1], size, g)
        s_raw = np.minimum.accumulate(surf[path])
        pts = resample_polyline(_chaikin(raw), max(cell * 0.5, 1.0))
        if len(pts) < 2:
            continue
        sf, w, d = _along(raw, [s_raw, width[path], depth[path]], pts)
        # Smooth the surface without raising it, then keep it monotone downstream
        sf = np.minimum(sf, ndimage.gaussian_filter1d(sf, 2.0, mode="nearest"))
        sf = np.minimum.accumulate(sf)
        if indeg[path[0]] == 0:
            # A source: narrow and shallow to a point instead of starting square (bed and River object)
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
            taper = min(SOURCE_TAPER, 0.35 * s[-1], 8.0 * float(w[0]))
            if taper > 0:
                k = np.clip(s / taper, 0.0, 1.0)
                k = SOURCE_TIP + (1.0 - SOURCE_TIP) * k * k * (3.0 - 2.0 * k)
                w, d = w * k, d * (0.5 + 0.5 * k)
        rivers.append(River(pts, sf.astype(np.float64), w.astype(np.float64), d.astype(np.float64)))
    return rivers


def _carve_river(out, level_full, river, size, p):
    n = out.shape[0]
    px = size / (n - 1)
    reach = float(river.width.max()) / 2.0 + p.bank_width
    pts = world_to_pixel(river.points, size, n)
    proj = project_pixels(pts, [river.surface, river.width, river.depth], reach / px + 1.5, n)
    if proj is None:
        return
    rows, cols, d_px, _j, (sf, w, dp) = proj
    d = d_px * px
    half = np.maximum(w / 2.0, 0.5 * px)
    u = d / half
    target = np.where(d <= half, sf - dp * (1.0 - np.minimum(u, 1.0) ** 2), sf + p.bank_slope * (d - half))
    current = out[rows, cols].astype(np.float64)
    e = d - half
    fade = _smoothstep(0.0, 1.0, (e - 0.75 * p.bank_width) / max(0.25 * p.bank_width, 1e-6))
    new = current - (current - np.minimum(current, target)) * (1.0 - fade)
    out[rows, cols] = new.astype(np.float32)
    inside = d <= half
    rr, cc = rows[inside], cols[inside]
    level_full[rr, cc] = np.fmax(level_full[rr, cc], sf[inside].astype(np.float32))


# ---------------------------------------------------------------------------
# Water blocks (lakes, swamps)
# ---------------------------------------------------------------------------

def tile_blocks(region, level, carved, size, tile_m, min_px=2):
    """
    Cover `region` (full-res bool) with axis-aligned boxes whose water surface is `level`.
    A tile is used only if no terrain *outside* the region inside it lies below the level
    (that water would show in the wrong place); such tiles are split into quarters (twice)
    and otherwise skipped. Rows of equal tiles are merged. Returns [(x0, z0, x1, z1, bottom)].
    """
    n = carved.shape[0]
    px = float(size) / (n - 1)
    tp = max(min_px, int(round(tile_m / px)))
    rr, cc = np.nonzero(region)
    if rr.size == 0:
        return []
    r0, r1, c0, c1 = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
    spill = (carved < level) & ~region
    accepted = []  # (row0, col0, size)

    def visit(r, c, s, depth):
        rs, cs = slice(r, min(r + s, n)), slice(c, min(c + s, n))
        if not region[rs, cs].any():
            return
        if not spill[rs, cs].any():
            accepted.append((r, c, s))
            return
        if depth >= 2 or s // 2 < min_px:
            return
        h = (s + 1) // 2
        for dr in (0, h):
            for dc in (0, h):
                visit(r + dr, c + dc, h, depth + 1)

    for r in range(r0, r1, tp):
        for c in range(c0, c1, tp):
            visit(r, c, tp, 0)

    # Merge horizontally adjacent tiles of the same size and row
    accepted.sort()
    merged = []
    for r, c, s in accepted:
        if merged and merged[-1][0] == r and merged[-1][3] == s and merged[-1][2] == c:
            merged[-1][2] = c + s
        else:
            merged.append([r, c, c + s, s])
    out = []
    for r, ca, cb, s in merged:
        rb = min(r + s, n)
        cb = min(cb, n)
        bottom = float(carved[r:rb, ca:cb].min()) - 0.5
        x0, x1 = (ca - 0.5) * px - size / 2.0, (cb - 0.5) * px - size / 2.0
        z0, z1 = (r - 0.5) * px - size / 2.0, (rb - 0.5) * px - size / 2.0
        out.append((x0, z0, x1, z1, min(bottom, level - 0.5)))
    return out


# ---------------------------------------------------------------------------
# Main entry
# ---------------------------------------------------------------------------

def generate_water(heightmap, size, p, mask=None, cancel=None):
    """
    heightmap: (n, n) CPU array (not modified). Returns (carved float32 heightmap, WaterSet).
    Under a mask, water features are only created where mask > 0.5.
    """
    cancel = cancel or (lambda: None)
    hm = np.asarray(heightmap, dtype=np.float32)
    n = hm.shape[0]
    size = float(size)
    px = size / (n - 1)
    g = int(min(max(p.resolution, 64), n))
    cell = size / (g - 1)
    dem = _resize(hm, g).astype(np.float64)
    allowed_g = np.ones((g, g), bool) if mask is None else _resize(np.asarray(mask, np.float32), g) > 0.5
    allowed_full = None if mask is None else np.asarray(mask, np.float32) > 0.5

    out = hm.copy()
    level_full = np.full((n, n), np.nan, dtype=np.float32)
    ws = WaterSet(size=size)

    need_hydro = p.rivers or p.lakes or p.swamps
    filled = acc = None
    if need_hydro:
        filled = np.asarray(to_cpu(fill_sinks(dem, epsilon=1e-4)), dtype=np.float64)
        cancel()
        acc = np.asarray(to_cpu(compute_flow_accumulation(filled)), dtype=np.float64)
        cancel()

    # --- Lakes and sea (working grid) -----------------------------------------
    stop_level = np.full((g, g), np.nan)
    lakes = []  # (region_g, level)
    if p.lakes:
        depth = filled - dem
        lab, k = ndimage.label((depth > 0.05) & allowed_g)
        if k:
            ids = np.arange(1, k + 1)
            max_d = ndimage.maximum(depth, lab, ids)
            count = ndimage.sum(np.ones_like(depth), lab, ids)
            spill = ndimage.minimum(filled, lab, ids)
            min_cells = p.lake_min_area * 1e4 / (cell * cell)
            for i, md, cnt, sp in zip(ids, max_d, count, spill):
                if md < p.lake_min_depth or cnt < max(min_cells, 1):
                    continue
                level = float(sp) - p.shore_drop
                region = (lab == i) & (dem < level)
                if region.sum() < max(min_cells * 0.5, 1):
                    continue
                lakes.append((region, level))
                stop_level[region] = level
    sea = None
    if p.sea:
        sea = float(p.sea_level)
        under = (dem < sea) & allowed_g
        stop_level[under] = np.fmax(stop_level[under], sea)
        ws.sea_level = sea
    cancel()

    # --- Rivers -------------------------------------------------------------------
    if p.rivers:
        ws.rivers = _build_rivers(dem, filled, acc, cell, size, p, stop_level, allowed_g)
        for river in ws.rivers:
            cancel()
            _carve_river(out, level_full, river, size, p)

    # --- Lakes (full resolution) -------------------------------------------------
    for region_g, level in lakes:
        cancel()
        region = _nearest(region_g, n)
        region = ndimage.binary_dilation(region, iterations=max(1, int(np.ceil(cell / px))))
        if allowed_full is not None:
            region &= allowed_full
        if p.lake_deepen > 0:
            inner = ndimage.distance_transform_edt(region) * px
            bed = level - p.lake_deepen * _smoothstep(0.0, 40.0, inner)
            out = np.where(region, np.minimum(out, bed), out).astype(np.float32)
        wet = region & (out < level)
        if not wet.any():
            continue
        level_full[wet] = np.fmax(level_full[wet], level)
        body = WaterBody("lake", level, float(wet.sum()) * px * px)
        body.blocks = tile_blocks(wet, level, out, size, p.block_tile)
        ws.bodies.append(body)

    # --- Swamps -------------------------------------------------------------------
    if p.swamps:
        cancel()
        _swamps(out, level_full, ws, dem, acc, cell, size, p, stop_level, allowed_g, allowed_full)

    # --- Sea ------------------------------------------------------------------------
    if sea is not None:
        under = out < sea
        if allowed_full is not None:
            under &= allowed_full
        level_full[under] = np.fmax(level_full[under], sea)

    wet_full = np.isfinite(level_full) & (level_full > out + 0.01)
    m = min(n, MAP_RES)
    level = np.where(wet_full, level_full, np.nan).astype(np.float32)
    ws.level_map = _nearest(level, m)
    ws.wet_map = _nearest(wet_full, m)
    return out, ws


def _swamps(out, level_full, ws, dem, acc, cell, size, p, stop_level, allowed_g, allowed_full):
    g = dem.shape[0]
    n = out.shape[0]
    px = size / (n - 1)
    wetness = ndimage.gaussian_filter(np.log1p(np.maximum(acc, 0.0)), 1.5)
    lo, hi = np.percentile(wetness, 2), np.percentile(wetness, 99.5)
    wetness = np.clip((wetness - lo) / max(hi - lo, 1e-9), 0.0, 1.0)
    gz, gx = np.gradient(ndimage.gaussian_filter(dem, 1.0), cell)
    slope = np.degrees(np.arctan(np.hypot(gx, gz)))
    # Curvature with odd-reflection padding: it continues planes straight through the map
    # edge, so edge slopes don't read as hollows (plain reflection folds them into a valley)
    sigma = max(10.0 / cell, 1.0)
    pad = int(np.ceil(4 * sigma)) + 2
    padded = np.pad(dem, pad, mode="reflect", reflect_type="odd")
    curv = ndimage.laplace(ndimage.gaussian_filter(padded, sigma))[pad:-pad, pad:-pad] / (cell * cell)  # 1/m
    # Wet cores: drainage lines (high flow accumulation) on flat, concave ground. Planar slopes
    # have ~zero curvature, so require real concavity.
    # Hollows must curve noticeably: relative to the map's curvature spread, and at least
    # 2e-4 per metre (radius < 5 km), so float noise on planes never counts
    concave = curv > max(0.05 * float(np.percentile(np.abs(curv), 90)), 2e-4)
    flat = slope <= p.swamp_max_slope
    free = ~np.isfinite(stop_level) & allowed_g
    core = (wetness >= p.swamp_wetness) & flat & concave & free
    # Filters are unreliable at the map edge (padding makes slopes look concave)
    edge = 3
    core[:edge, :] = core[-edge:, :] = core[:, :edge] = core[:, -edge:] = False
    if not core.any():
        return
    # Swamps spread over the flat ground around the wet lines (~30 m), not just the lines
    grow = max(1, int(round(30.0 / cell)))
    cand = ndimage.binary_dilation(core, iterations=grow) & flat & free
    cand[:edge, :] = cand[-edge:, :] = cand[:, :edge] = cand[:, -edge:] = False
    if not cand.any():
        return
    if p.swamp_coverage < 100.0:
        noise = fbm_noise(g, size, max(p.swamp_scale, 1.0), p.seed * 7 + 3)
        t = float(np.quantile(noise[cand], 1.0 - np.clip(p.swamp_coverage, 0.0, 100.0) / 100.0))
        cand &= noise >= t
    lab, k = ndimage.label(cand)
    if not k:
        return
    sizes = ndimage.sum(np.ones_like(dem), lab, np.arange(1, k + 1))
    keep = np.concatenate([[False], sizes >= 6])
    cand = keep[lab]
    if not cand.any():
        return

    weight = np.clip(ndimage.gaussian_filter(_resize(cand.astype(np.float32), n), max(3.0 / px, 0.5)) * 1.6, 0, 1)
    if allowed_full is not None:
        weight = weight * allowed_full
    pre = out.copy()
    out -= (p.swamp_depth * weight).astype(np.float32)
    swamp = weight > 0.35

    # One block per tile, each at its own level (swamps sit on gently sloping ground)
    tp = max(2, int(round(max(p.block_tile / 2.0, 8.0) / px)))
    rr, cc = np.nonzero(swamp)
    tiles = np.unique(np.column_stack([rr // tp, cc // tp]), axis=0)
    blocks = []
    for tr, tc in tiles:
        rs, cs = slice(tr * tp, min((tr + 1) * tp, n)), slice(tc * tp, min((tc + 1) * tp, n))
        s = swamp[rs, cs]
        if s.sum() < 2:
            continue
        level = float(np.percentile(pre[rs, cs][s], 30)) - 0.05
        # Dry ground in the tile must stay above the water (rivers/lakes there are water anyway)
        others = out[rs, cs][~s & ~np.isfinite(level_full[rs, cs])]
        if others.size:
            level = min(level, float(others.min()) - 0.02)
        wet = s & (out[rs, cs] < level)
        if wet.sum() < 2:
            continue
        lf = level_full[rs, cs]
        lf[wet] = np.fmax(lf[wet], level)
        r0, c0 = tr * tp, tc * tp
        r1, c1 = min(r0 + tp, n), min(c0 + tp, n)
        bottom = float(out[rs, cs].min()) - 0.5
        blocks.append(((c0 - 0.5) * px - size / 2.0, (r0 - 0.5) * px - size / 2.0,
                       (c1 - 0.5) * px - size / 2.0, (r1 - 0.5) * px - size / 2.0, bottom, level,
                       float(wet.sum()) * px * px))
    if len(blocks) > MAX_SWAMP_BLOCKS:
        ws.warnings.append(f"{len(blocks)} swamp water blocks; keeping the {MAX_SWAMP_BLOCKS} largest.")
        blocks.sort(key=lambda b: -b[6])
        blocks = blocks[:MAX_SWAMP_BLOCKS]
    for b in blocks:
        body = WaterBody("swamp", b[5], b[6], [b[:5]])
        ws.bodies.append(body)
