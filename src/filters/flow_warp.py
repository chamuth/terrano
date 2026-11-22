"""
Flow Warp: feathered channel detail from a signed flow field, without an erosion simulation
(after Houdini's Height Field Flow Field + Distort by Layer).

Rain falls on a share (`rain_density`) of the cells of a working grid (`rain_amount` per wet cell, seeded),
smoothed at `feature_size` m, and is routed downhill over multiple-flow-direction routing. Every cell
gets a *signed flow vector*: the water through it times its mean outflow direction (opposite flows cancel),
blurred at `feature_size`. The heights are then advected along that field (semi-Lagrangian, `iterations`
steps covering `warp_distance` m in total; stronger flow moves further, on a log scale), which drags
ridges and spurs downstream into the branching, feathered look of eroded terrain in seconds.

Returns (new heights, {"flow": 0..1 water map}). It moves material along the surface, so the volume
stays about the same.
"""
import math
from dataclasses import dataclass

import numpy as np

from src.core.backend import xp, to_cpu, to_device

MAP_MAX_RES = 1024


@dataclass
class FlowWarpParams:
    rain_amount: float = 1.0       # water per wet cell
    rain_density: float = 0.6      # 0..1 share of cells that get rain
    feature_size: float = 30.0     # m: smoothing of the routed surface and of the flow field
    warp_distance: float = 25.0    # m the strongest flow drags the terrain
    iterations: int = 6
    strength: float = 1.0
    resolution: int = 512
    seed: int = 11


def flow_field(h, cell, p):
    """(vx, vy (cells, x = cols / y = rows), water) on a CPU working grid of heights h (m)."""
    from scipy import ndimage as sn
    from src.core.hydrology import fill_sinks
    from src.filters.erosion import mfd_routing, _N8
    sigma = max(float(p.feature_size) / cell / 2.0, 0.0)
    hs = sn.gaussian_filter(h, sigma, mode="nearest") if sigma > 0 else h
    filled = np.asarray(to_cpu(fill_sinks(hs)), np.float64)
    rng = np.random.RandomState(int(p.seed) & 0x7FFFFFFF)
    wet = rng.uniform(0.0, 1.0, h.shape) < float(np.clip(p.rain_density, 0.0, 1.0))
    rain = wet * max(float(p.rain_amount), 0.0)
    if sigma > 0:
        rain = sn.gaussian_filter(rain.astype(np.float64), max(sigma * 0.5, 0.5), mode="nearest")
    w, _dists, offsets, waves = mfd_routing(filled, cell, exponent=1.5)
    water = rain.ravel().astype(np.float64) * cell * cell
    for wave in waves:
        a = water[wave]
        for k in range(8):
            wk = w[k, wave]
            sel = wk > 0
            if sel.any():
                np.add.at(water, wave[sel] + offsets[k], a[sel] * wk[sel])
    # Mean outflow direction (unit steps) weighted by the split, times the water through the cell
    dx = np.zeros(h.size)
    dy = np.zeros(h.size)
    for k, (dr, dc) in enumerate(_N8):
        ln = math.hypot(dr, dc)
        dx += w[k] * dc / ln
        dy += w[k] * dr / ln
    strength = np.log1p(water / (cell * cell))
    vx = (dx * strength).reshape(h.shape)
    vy = (dy * strength).reshape(h.shape)
    if sigma > 0:
        vx = sn.gaussian_filter(vx, sigma, mode="nearest")
        vy = sn.gaussian_filter(vy, sigma, mode="nearest")
    return vx, vy, water.reshape(h.shape)


def flow_warp(heightmap, terrain_size, p, mask=None, cancel=lambda: None):
    from scipy import ndimage as sn
    from src.filters.erosion import _resample, _working_shape, _normalise
    src = xp.asarray(heightmap, xp.float32)
    n = src.shape[0]
    size = float(terrain_size)
    wn = _working_shape(n, max(int(p.resolution), 32))
    small = _resample(src, (wn, wn), order=1) if wn != n else src
    cell = size / (wn - 1)
    h0 = np.asarray(to_cpu(small), np.float64)
    vx, vy, water = flow_field(h0, cell, p)
    cancel()
    mag = np.hypot(vx, vy)
    top = float(np.percentile(mag, 99.5)) or 1.0
    scale = (max(float(p.warp_distance), 0.0) / cell) / top     # cells per unit of flow
    iters = max(int(p.iterations), 1)
    step = scale / iters
    rows, cols = np.mgrid[0:wn, 0:wn].astype(np.float64)
    # Only the detail above a smooth base moves: the large landforms (and the volume) stay
    base = sn.gaussian_filter(h0, max(2.0 * float(p.feature_size) / cell, 1.0), mode="nearest")
    detail = h0 - base
    d0 = detail.copy()
    for _ in range(iters):
        cancel()
        # Semi-Lagrangian: each cell takes the detail from upstream, so ridges and spurs drag downstream
        detail = sn.map_coordinates(detail, [rows - vy * step, cols - vx * step], order=1, mode="nearest")
    delta = detail - d0
    # Converging flow samples more ridge than valley: remove the local mean so the volume stays
    delta -= sn.gaussian_filter(delta, max(2.0 * float(p.feature_size) / cell, 1.0), mode="nearest")
    delta *= float(np.clip(p.strength, 0.0, 1.0))
    d = to_device(delta.astype(np.float32))
    full = _resample(d, src.shape, order=3) if wn != n else d
    if mask is not None:
        full = full * xp.clip(xp.asarray(mask, xp.float32), 0.0, 1.0)
    out = src + full
    flow = _normalise(np.log1p(water / (cell * cell)).astype(np.float32))
    m = min(n, MAP_MAX_RES)
    if flow.shape[0] != m:
        from src.core.foliage import _resize
        flow = np.clip(_resize(flow, m), 0, 1)
    return out.astype(xp.float32), {"flow": flow.astype(np.float32)}
