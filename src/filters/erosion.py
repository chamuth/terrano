"""
Terrain erosion in three physically scaled stages (heights and lengths in metres, cell = size / (N - 1)):

1. Valleys (fluvial) - stream-power incision (E = K A^m S), solved implicitly like FastScape
   (Braun & Willett 2013) but over multiple-flow-direction routing, so valleys follow the terrain
   instead of the 8 grid directions. Carves the large-scale dendritic network with sharp ridges between
   valleys. Runs on a coarse working grid; only its height change is upsampled, so the input's detail
   is kept. Basins fill with flat sediment beds (`sediment_fill`); standing water never incises, so
   deeper basins stay lakes (their outlet rim can still be cut down).
2. Talus (thermal) - relaxation in true slope units over the 8 neighbours: loose material (up to
   `debris_depth`) above the talus angle slides down into debris aprons. Mass is conserved.
3. Gullies (hydraulic) - vectorised droplets (Beyer 2015 style): rills, gullies and sediment fans.
   All droplets move together; capacity grows with slope, speed and water, the droplets in one cell
   can't dig below its drop, and the erosion is re-laid over a brush every few steps (no pits).

Selective processing (Gaea's Erosion, Houdini's per-parameter masks): `hardness_source` gives the rock a
hardness (preceding Strata layers, height = caprock, or noise) that lowers the stream-power K, the droplet
erosion rate and steepens the talus angle, so hard bands stand as cliffs; `rain_source` (parent mask,
height, windward slopes, noise) weights the drainage area and the droplets' water, so dry ground erodes
less while the whole terrain is still processed. `base_level` (Gaea) is a height valleys can't cut below,
basins under it fill flat with alluvium; `inhibition` drops the sediment a channel can't carry where its
slope breaks, building alluvial fans instead of cutting further.

`erode()` returns the new heightmap and maps (0..1, CPU float32): flow, erosion, deposition, debris.
Everything random is drawn on the CPU from seeded RandomStates and GPU scatter-adds run in fixed
point, so a run is repeatable; CPU and GPU results agree closely (not bit for bit).
"""
import math
from dataclasses import dataclass

import numpy as np

from src.core.backend import xp, ndimage, to_cpu, to_device, HAS_CUPY

K_FLUVIAL = 1.0             # incision per unit Valley Strength (tuned on 2-8 km terrains)
_N8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
MAP_MAX_RES = 1024          # resolution of the stored erosion maps (masks resample them)


@dataclass
class ErosionParams:
    strength: float = 1.0
    seed: int = 1
    # Fluvial
    fluvial: bool = True
    channel_strength: float = 1.0
    drainage_exponent: float = 0.5
    fluvial_iterations: int = 12
    max_depth: float = 150.0          # m, soft limit on the valley depth
    sediment_fill: float = 20.0       # m: basins up to this deep fill with sediment (deeper ones stay lakes)
    softening: float = 0.1            # hillslope diffusion after each step (0..1)
    fluvial_resolution: int = 256
    # Hydraulic
    hydraulic: bool = True
    rain: float = 1.0                 # droplets per working cell
    lifetime: int = 64                # steps (cells) per droplet
    inertia: float = 0.3
    capacity: float = 0.3
    erosion_rate: float = 0.3
    deposition_rate: float = 0.1
    evaporation: float = 0.02
    min_slope: float = 0.01
    brush_radius: float = 2.0         # in working cells
    hydraulic_resolution: int = 1024
    # Thermal
    thermal: bool = True
    talus_angle: float = 35.0         # degrees
    thermal_iterations: int = 40
    thermal_strength: float = 0.5
    debris_depth: float = 4.0         # m of loose material a cell can shed (bedrock below stays steep)

    # Selective processing (see the module docstring)
    hardness_source: str = "None"     # HARDNESS_SOURCES
    hardness_influence: float = 0.6   # 0..1: how much hard rock resists
    hardness_scale: float = 300.0     # m, the Noise source's feature size
    rain_source: str = "Uniform"      # RAIN_SOURCES
    rain_contrast: float = 0.8        # 0..1: how dry the driest ground gets
    wind_azimuth: float = 250.0       # deg clockwise from north, the Windward source
    base_level: float = 0.0           # % of the height range valleys can't cut below (0 = off)
    inhibition: float = 0.0           # 0..1 share of over-capacity sediment dropped (alluvial fans)


HARDNESS_SOURCES = ("None", "Preceding Strata", "Height", "Noise")
RAIN_SOURCES = ("Uniform", "Parent Mask", "Height", "Windward", "Noise")
TRANSPORT = 8.0             # sediment a channel carries, in steps of its own incision (inhibition)


def selective_fields(h, size, p, mask=None, strata=None):
    """
    (erodibility, rain, hardness) at h's resolution (CPU float32, or None when uniform):
    erodibility = 1 - influence x hardness (>= 0.05); rain in [1 - contrast, 1].
    strata: the hardness map of preceding Strata filters (Preceding Strata source).
    """
    from src.core.foliage import fbm_noise, sun_facing, _resize
    h = np.asarray(to_cpu(h), np.float32)
    n = h.shape[0]
    lo, hi = float(h.min()), float(h.max())
    rel = (h - lo) / max(hi - lo, 1e-6)
    hard = None
    src = p.hardness_source
    if src == "Preceding Strata" and strata is not None:
        hard = np.clip(_resize(np.asarray(strata, np.float32), n), 0.0, 1.0)
    elif src == "Height":
        hard = np.clip(rel, 0.0, 1.0)
    elif src == "Noise":
        g = min(n, 512)
        noise = fbm_noise(g, size, max(float(p.hardness_scale), 1.0), int(p.seed) + 7)
        t = float(np.median(noise))
        hard = _resize(np.clip((noise - t) / max(float(noise.std()), 1e-6) + 0.5, 0.0, 1.0).astype(np.float32), n)
    erod = None
    if hard is not None:
        erod = np.clip(1.0 - float(np.clip(p.hardness_influence, 0.0, 1.0)) * hard, 0.05, 1.0).astype(np.float32)
    r = None
    src = p.rain_source
    if src == "Parent Mask" and mask is not None:
        r = np.clip(np.asarray(to_cpu(mask), np.float32), 0.0, 1.0)
    elif src == "Height":
        r = rel
    elif src == "Windward":
        r = 0.5 + 0.5 * sun_facing(h, size, float(p.wind_azimuth)) * 0.8 + 0.1 * (rel - 0.5)
    elif src == "Noise":
        g = min(n, 512)
        noise = fbm_noise(g, size, 600.0, int(p.seed) + 13)
        noise = (noise - noise.min()) / max(float(np.ptp(noise)), 1e-6)
        r = _resize(noise.astype(np.float32), n)
    rain = None
    if r is not None:
        c = float(np.clip(p.rain_contrast, 0.0, 1.0))
        rain = ((1.0 - c) + c * np.clip(r, 0.0, 1.0)).astype(np.float32)
    return erod, rain, hard


def _noop():
    return None


# ---------------------------------------------------------------------------
# Resampling helpers
# ---------------------------------------------------------------------------

def _resample(a, shape, order=1):
    if tuple(a.shape) == tuple(shape):
        return a
    zoom = (shape[0] / a.shape[0], shape[1] / a.shape[1])
    out = ndimage.zoom(a, zoom, order=order, mode="nearest", grid_mode=False)
    if out.shape != tuple(shape):       # zoom can be off by one
        out = out[:shape[0], :shape[1]]
        pad = (shape[0] - out.shape[0], shape[1] - out.shape[1])
        if pad[0] or pad[1]:
            out = xp.pad(out, ((0, pad[0]), (0, pad[1])), mode="edge")
    return out


def _working_shape(n, cap):
    return n if n <= cap else int(cap)


def _normalise(a):
    a = np.asarray(a, np.float32)
    hi = float(np.percentile(a, 99.5)) if a.size else 0.0
    if hi <= 1e-12:
        return np.zeros_like(a)
    return np.clip(a / hi, 0.0, 1.0).astype(np.float32)


# ---------------------------------------------------------------------------
# 1. Fluvial: implicit stream power over multiple-flow-direction (MFD) routing
# ---------------------------------------------------------------------------

MFD_EXPONENT = 1.5     # flow split ~ slope^p over the lower neighbours (Holmgren): 1 = diffuse, 8+ = D8-like


def mfd_routing(z, cell, exponent=MFD_EXPONENT):
    """
    Multiple-flow-direction routing on a sink-free CPU grid (border cells are outlets).
    Returns (weights (8, n) to each of _N8, distances (8,), flat offsets (8,), waves) where every
    wave only receives flow from earlier waves (descending order).
    """
    rows, cols = z.shape
    n = rows * cols
    zf = z.ravel()
    inner = np.zeros((rows, cols), bool)
    inner[1:-1, 1:-1] = True
    inner = inner.ravel()
    idx = np.flatnonzero(inner)
    offsets = np.array([dr * cols + dc for dr, dc in _N8])
    dists = np.array([cell * math.hypot(dr, dc) for dr, dc in _N8])
    w = np.zeros((8, n))
    for k in range(8):
        drop = (zf[idx] - zf[idx + offsets[k]]) / dists[k]
        w[k, idx] = np.where(drop > 0, drop, 0.0) ** exponent
    total = w.sum(axis=0)
    has = total > 0
    w[:, has] /= total[has]
    # Donor counts: cells pass flow on only after all their donors are done
    pending = np.zeros(n, np.int64)
    for k in range(8):
        src = np.flatnonzero(w[k] > 0)
        np.add.at(pending, src + offsets[k], 1)
    waves = []
    frontier = np.flatnonzero(pending == 0)
    while frontier.size:
        waves.append(frontier)
        targets = []
        for k in range(8):
            f = frontier[w[k, frontier] > 0]
            if f.size:
                t = f + offsets[k]
                np.subtract.at(pending, t, 1)
                targets.append(t)
        if not targets:
            break
        t = np.unique(np.concatenate(targets))
        frontier = t[pending[t] == 0]
    return w, dists, offsets, waves


def mfd_area(w, offsets, waves, cell_area):
    """Drainage area; cell_area is a scalar or a per-cell array (rain-weighted area)."""
    if np.isscalar(cell_area):
        area = np.full(w.shape[1], cell_area, dtype=np.float64)
    else:
        area = np.asarray(cell_area, np.float64).ravel().copy()
    for wave in waves:
        a = area[wave]
        for k in range(8):
            wk = w[k, wave]
            sel = wk > 0
            if sel.any():
                np.add.at(area, wave[sel] + offsets[k], a[sel] * wk[sel])
    return area


def _transport(eroded, w, dists, offsets, waves, base, z, inhibition):
    """
    Sediment of one step (eroded, m per cell) carried downstream along the MFD weights; where the load
    exceeds the channel's capacity (TRANSPORT x its incision base x slope, so it drops at slope breaks and
    in lakes) `inhibition` of the excess settles. Returns the deposit (m per cell).
    """
    zf = z.ravel()
    slope = np.zeros(zf.size)
    for k in range(8):
        drop = np.where(w[k] > 0, (zf - np.roll(zf, -offsets[k])) / dists[k], 0.0)
        slope += w[k] * np.maximum(drop, 0.0)
    cap = TRANSPORT * base * slope
    flux = np.asarray(eroded, np.float64).ravel().copy()
    dep = np.zeros(zf.size)
    for wave in waves:
        q = flux[wave]
        d = inhibition * np.maximum(q - cap[wave], 0.0)
        dep[wave] += d
        q = q - d
        for k in range(8):
            wk = w[k, wave]
            sel = wk > 0
            if sel.any():
                np.add.at(flux, wave[sel] + offsets[k], q[sel] * wk[sel])
    return dep.reshape(np.shape(eroded))


def fluvial(h, cell, size, p, cancel=_noop, erodibility=None, rain=None):
    """
    Stream-power incision on a CPU float64 grid. Returns (eroded heights, drainage area in m^2,
    basin depth left (m), sediment filled into basins (m)).
    `channel_strength` sets the total incision "time", iterations only refine the solution.
    erodibility / rain: per-cell factors (selective_fields) on K and on the area each cell contributes.
    """
    from src.core.hydrology import fill_sinks
    rows, cols = h.shape
    h = h.astype(np.float64).copy()
    h0 = h.copy()
    rng = np.random.RandomState(int(p.seed) & 0x7FFFFFFF)
    iters = max(int(p.fluvial_iterations), 1)
    m = float(p.drainage_exponent)
    # F = K' L0 (A / L0^2)^m / dist: for m = 0.5 this is K' sqrt(A) / dist, independent of resolution.
    k_total = K_FLUVIAL * float(p.channel_strength)
    k_step = k_total / iters
    relief = max(float(h.max() - h.min()), 1e-6)
    area = None
    fill_step = max(float(p.sediment_fill), 0.0) / iters
    filled_in = np.zeros_like(h)
    src_area = cell * cell if rain is None else cell * cell * np.asarray(rain, np.float64)
    base_z = float(h0.min()) + float(p.base_level) / 100.0 * relief if p.base_level > 0 else None
    inhibition = float(np.clip(p.inhibition, 0.0, 1.0))
    for _ in range(iters):
        cancel()
        # Tiny jitter breaks ties on the flats that sink filling leaves
        jitter = rng.uniform(-1.0, 1.0, h.shape) * min(0.02 * cell, 1e-3 * relief)
        filled = to_cpu(fill_sinks(h + jitter)).astype(np.float64)
        # Sediment settles in basins as flat floors: each basin's floor rises by fill_step a step,
        # so shallow pits fill up and join the network, deep ones keep a lake above a flat bed
        if fill_step > 0:
            add = _basin_fill(h, filled - jitter, fill_step)
            h += add
            filled_in += add
        w, dists, offsets, waves = mfd_routing(filled, cell)
        area = mfd_area(w, offsets, waves, src_area)
        # Implicit update, receivers first (reverse of the flow order):
        #   z_i = (z_i + sum_j F_ij z_j) / (1 + sum_j F_ij),  F_ij = K A_i^m w_ij / d_ij
        base = k_step * size * (area / (size * size)) ** m
        if erodibility is not None:
            base = base * np.asarray(erodibility, np.float64).ravel()
        # Standing water doesn't incise: lake cells keep their level (only the outlet rim erodes,
        # which lowers the lake on later steps), so lake beds are never dug out
        lake = ((filled - jitter - h) > 0.5).ravel()
        base[lake] = 0.0
        z = filled.ravel().copy()
        for wave in reversed(waves):
            num = z[wave].copy()
            den = np.ones(wave.size)
            bw = base[wave]
            for k in range(8):
                wk = w[k, wave]
                sel = np.flatnonzero(wk > 0)          # border cells have no receivers
                if sel.size:
                    fk = bw[sel] * wk[sel] / dists[k]
                    num[sel] += fk * z[wave[sel] + offsets[k]]
                    den[sel] += fk
            z[wave] = np.minimum(z[wave], num / den)
        z = z.reshape(h.shape) - jitter
        # Lower the terrain to the eroded solution only: depressions stay as they are
        h_prev = h
        h = np.minimum(h, z)
        if base_z is not None:          # the base level: nothing cuts below it
            h = np.maximum(h, np.minimum(h_prev, base_z))
        if inhibition > 0:              # over-capacity sediment settles at slope breaks: fans
            dep = _transport(h_prev - h, w, dists, offsets, waves, base, filled, inhibition)
            h = h + dep
            filled_in += dep
        if p.softening > 0:
            # Hillslope diffusion (explicit, stable up to 0.25): rounds the valley sides
            h += 0.2 * min(float(p.softening), 1.0) * _laplace_cpu(h)
    if base_z is not None:              # basins below the base level fill flat with alluvium
        filled_end = to_cpu(fill_sinks(h)).astype(np.float64)
        add = np.where((filled_end > h + 1e-3) & (h < base_z), np.minimum(filled_end, base_z) - h, 0.0)
        add = np.maximum(add, 0.0)
        h = h + add
        filled_in += add
    # Soft depth limit: depth -> D tanh(depth / D); diffusion may also raise valley floors a little
    d = max(float(p.max_depth), 1e-3)
    lowered = np.maximum(h0 - h, 0.0)
    raised = np.maximum(h - h0, 0.0)
    basin = np.maximum(filled - jitter - h, 0.0)
    return h0 - d * np.tanh(lowered / d) + raised, area.reshape(rows, cols), basin, filled_in


def _basin_fill(h, filled, step):
    """Sediment for one step: every basin (filled above h) floods flat up to its lowest point + step."""
    from scipy import ndimage as sn
    depth = filled - h
    wet = depth > 1e-3
    if not wet.any():
        return np.zeros_like(h)
    labels, count = sn.label(wet, structure=np.ones((3, 3)))
    bottom = sn.minimum(h, labels, index=np.arange(1, count + 1))
    level = np.zeros(count + 1)
    level[1:] = np.asarray(bottom) + step
    target = np.minimum(filled, level[labels])
    return np.where(wet, np.maximum(target - h, 0.0), 0.0)


def _blur_cpu(a, sigma):
    from scipy import ndimage as sn
    return sn.gaussian_filter(a, sigma, mode="nearest")


def _laplace_cpu(a):
    from scipy import ndimage as sn
    return sn.laplace(a, mode="nearest")


def channel_map(cells, basin=None):
    """0..1 channel strength from drainage area in cells: 0 below ~12 cells, 1 for the main rivers.
    Standing water in basins (still deeper than 0.5 m) is not a channel."""
    la = np.log(np.maximum(cells, 1.0))
    lo = math.log(12.0)
    hi = max(float(np.percentile(la, 99.8)), lo + 1.0)
    out = np.clip((la - lo) / (hi - lo), 0.0, 1.0)
    if basin is not None:
        out[basin > 0.5] = 0.0
    return out.astype(np.float32)


# ---------------------------------------------------------------------------
# 2. Hydraulic: vectorised droplets
# ---------------------------------------------------------------------------

DEPOSIT_SIGMA = 0.7     # cells: deposits are smoothed a little so fans don't speckle


FIXED_POINT = float(2 ** 32)     # GPU scatter-adds in integers: float atomics add in a random order


def _scatter_add(target_flat, idx, vals):
    if HAS_CUPY:
        # Float atomic adds land in a different order every run, and droplets amplify the rounding
        # into visibly different terrain. Integer adds are exact in any order: deterministic.
        import cupyx
        fixed = xp.rint(vals.astype(xp.float64) * FIXED_POINT).astype(xp.int64).view(xp.uint64)
        acc = xp.zeros(target_flat.size, xp.uint64)
        cupyx.scatter_add(acc, idx, fixed)
        target_flat += (acc.view(xp.int64).astype(xp.float64) / FIXED_POINT).astype(target_flat.dtype)
    else:
        target_flat += np.bincount(idx, weights=vals, minlength=target_flat.size).astype(target_flat.dtype)


def hydraulic(h, cell, p, cancel=_noop, erodibility=None, rain=None):
    """
    Droplet erosion on an xp grid of heights in metres. Returns (new heights, water passage,
    eroded depth, deposited depth), all xp arrays of the grid's shape.
    erodibility / rain (CPU arrays of the grid's shape): erosion-rate factor per cell, and the water a
    droplet starts with where it lands.
    """
    rows, cols = h.shape
    H = (h / cell).astype(xp.float32).ravel().copy()       # heights in cells: slopes are dh/cell
    water_map = xp.zeros(rows * cols, xp.float32)
    eroded = xp.zeros(rows * cols, xp.float32)
    deposited = xp.zeros(rows * cols, xp.float32)
    n_cells = rows * cols
    total = int(round(max(float(p.rain), 0.0) * n_cells))
    if total == 0 or rows < 4 or cols < 4:
        return h, water_map.reshape(rows, cols), eroded.reshape(rows, cols), deposited.reshape(rows, cols)
    batch = max(min(n_cells, total), 1)      # all droplets of a "rain" move together
    rng = np.random.RandomState((int(p.seed) * 7919 + 17) & 0x7FFFFFFF)
    inertia = float(np.clip(p.inertia, 0.0, 0.99))
    k_cap, k_ero, k_dep = float(p.capacity), float(p.erosion_rate), float(p.deposition_rate)
    evap = float(np.clip(p.evaporation, 0.0, 0.99))
    min_slope = float(p.min_slope)
    gravity = 4.0
    sigma = max(float(p.brush_radius), 0.0) / 2.0
    W = cols
    spread_every = 4
    erod_d = None if erodibility is None else to_device(np.asarray(erodibility, np.float32).ravel())
    rain_d = None if rain is None else to_device(np.asarray(rain, np.float32).ravel())

    def sample(px, py):
        ix = xp.clip(xp.floor(px).astype(xp.int32), 0, cols - 2)
        iy = xp.clip(xp.floor(py).astype(xp.int32), 0, rows - 2)
        fx = px - ix.astype(xp.float32)      # stay in float32 (int32 operands promote to float64)
        fy = py - iy.astype(xp.float32)
        i00 = iy * W + ix
        h00, h10, h01, h11 = H[i00], H[i00 + 1], H[i00 + W], H[i00 + W + 1]
        gx = (h10 - h00) * (1 - fy) + (h11 - h01) * fy
        gy = (h01 - h00) * (1 - fx) + (h11 - h10) * fx
        hv = h00 * (1 - fx) * (1 - fy) + h10 * fx * (1 - fy) + h01 * (1 - fx) * fy + h11 * fx * fy
        return hv, gx, gy, i00, fx, fy

    def per_cell(idx, vals):
        out = xp.zeros(n_cells, xp.float32)
        _scatter_add(out, idx, vals.astype(xp.float32))
        return out

    def spread(buf, sig, sign):
        """Re-lay a buffer of point erosion (sign -1) or deposits (+1) over a brush: same volume,
        no single-cell pits or spikes."""
        nonlocal H
        target = eroded if sign < 0 else deposited
        target += buf
        if sig > 0:
            e2 = buf.reshape(rows, cols)
            H += sign * (ndimage.gaussian_filter(e2, sig, mode="nearest") - e2).ravel()
        buf[:] = 0

    done = 0
    while done < total:
        b = min(batch, total - done)
        done += b
        start = rng.uniform(0.0, 1.0, (2, b)).astype(np.float32)
        px = to_device(start[0] * (cols - 2))
        py = to_device(start[1] * (rows - 2))
        dx = xp.zeros(b, xp.float32)
        dy = xp.zeros(b, xp.float32)
        speed = xp.ones(b, xp.float32)
        water = xp.ones(b, xp.float32)
        if rain_d is not None:
            land = (xp.clip(xp.floor(py).astype(xp.int32), 0, rows - 1) * W
                    + xp.clip(xp.floor(px).astype(xp.int32), 0, cols - 1))
            water = rain_d[land].astype(xp.float32)
        sed = xp.zeros(b, xp.float32)
        alive = xp.ones(b, bool)
        pending = xp.zeros(n_cells, xp.float32)
        pending_dep = xp.zeros(n_cells, xp.float32)
        for step in range(int(p.lifetime)):
            if step % 8 == 0:
                cancel()
                if step:
                    # Drop finished droplets so later steps only process live ones
                    keep = xp.flatnonzero(alive)
                    if keep.size == 0:
                        break
                    px, py, dx, dy = px[keep], py[keep], dx[keep], dy[keep]
                    speed, water, sed, alive = speed[keep], water[keep], sed[keep], alive[keep]
            hv, gx, gy, i00, fx, fy = sample(px, py)
            dx = dx * inertia - gx * (1 - inertia)
            dy = dy * inertia - gy * (1 - inertia)
            ln = xp.sqrt(dx * dx + dy * dy)
            alive &= ln > 1e-6
            ln = xp.maximum(ln, 1e-6)
            dx /= ln
            dy /= ln
            nx, ny = px + dx, py + dy
            inside = (nx >= 0) & (nx <= cols - 1.001) & (ny >= 0) & (ny <= rows - 1.001)
            hn = sample(xp.clip(nx, 0, cols - 1.001), xp.clip(ny, 0, rows - 1.001))[0]
            dh = hn - hv
            cap = xp.maximum(-dh, min_slope) * speed * water * k_cap
            depositing = (sed > cap) | (dh > 0)
            dep = xp.where(dh > 0, xp.minimum(dh, sed), (sed - cap) * k_dep)
            dep = xp.where(depositing & alive, xp.maximum(dep, 0.0), 0.0)
            ero = xp.where(~depositing & alive, xp.minimum((cap - sed) * k_ero, -dh), 0.0)
            ero = xp.maximum(ero, 0.0)
            near = (xp.clip(xp.rint(py), 0, rows - 1).astype(xp.int32) * W
                    + xp.clip(xp.rint(px), 0, cols - 1).astype(xp.int32))
            if erod_d is not None:
                ero = ero * erod_d[near]
            # Many droplets share a cell in the same step: together they may not dig below the
            # cell's average drop (nor fill above its average rise), or channels run away
            live =alive.astype(xp.float32)
            count = xp.maximum(per_cell(near, live), 1.0)
            want_e = per_cell(near, ero)
            want_d = per_cell(near, xp.where(dh > 0, dep, 0.0))
            drop = per_cell(near, xp.maximum(-dh, 0.0) * live) / count
            rise = per_cell(near, xp.maximum(dh, 0.0) * live) / count
            ero = ero * xp.minimum(1.0, drop / xp.maximum(want_e, 1e-12))[near]
            dep = xp.where(dh > 0, dep * xp.minimum(1.0, rise / xp.maximum(want_d, 1e-12))[near], dep)
            sed = sed + ero - dep
            # Water passage (for the flow map) and the height changes, at the current position
            # Changes go to the nearest cell; spread() re-lays them over the brush every few steps
            _scatter_add(H, near, dep - ero)
            _scatter_add(pending, near, ero)
            _scatter_add(pending_dep, near, dep)
            _scatter_add(water_map, near, water * live)
            if step % spread_every == spread_every - 1:
                spread(pending, sigma, -1.0)
                spread(pending_dep, DEPOSIT_SIGMA, 1.0)
            # Leaving the map: the sediment goes with it
            alive &= inside
            speed = xp.sqrt(xp.clip(speed * speed - dh * gravity, 0.0, 400.0))
            water = water * (1.0 - evap)
            px, py = xp.where(alive, nx, px), xp.where(alive, ny, py)
        spread(pending, sigma, -1.0)
        spread(pending_dep, DEPOSIT_SIGMA, 1.0)
    hn = H.reshape(rows, cols) * cell
    return (hn.astype(h.dtype), water_map.reshape(rows, cols), (eroded * cell).reshape(rows, cols),
            (deposited * cell).reshape(rows, cols))


# ---------------------------------------------------------------------------
# 3. Thermal: talus relaxation
# ---------------------------------------------------------------------------

def _shift(a, dr, dc):
    """a shifted so out[r, c] = a[r + dr, c + dc] (edges repeat)."""
    p = xp.pad(a, 1, mode="edge")
    r, c = a.shape
    return p[1 + dr:1 + dr + r, 1 + dc:1 + dc + c]


def thermal(h, cell, p, cancel=_noop, weight=None, hardness=None, loose=None):
    """
    Talus relaxation on an xp grid (metres). Returns (new heights, debris deposited).
    Only a loose layer moves: each cell can shed `debris_depth` plus whatever slid onto it, so
    cliffs keep their bedrock and grow aprons instead of every slope turning into a talus plane.
    """
    h = h.astype(xp.float32).copy()
    h_start = h.copy()
    if loose is None:
        loose = xp.full(h.shape, max(float(p.debris_depth), 0.0), xp.float32)
    else:                               # only this material may move (e.g. a fresh deposit)
        loose = xp.asarray(loose, xp.float32).copy()
    tan_t = math.tan(math.radians(float(np.clip(p.talus_angle, 1.0, 89.0))))
    limits = [tan_t * cell * math.hypot(dr, dc) for dr, dc in _N8]
    if hardness is not None:            # hard rock stands steeper (up to 2.5x the talus slope)
        f = 1.0 + 1.5 * float(np.clip(p.hardness_influence, 0.0, 1.0)) * to_device(
            np.asarray(hardness, np.float32))
        limits = [lim * f for lim in limits]
    rate = float(np.clip(p.thermal_strength, 0.0, 1.0)) * 0.5
    sources = [_inside(h.shape, -dr, -dc) for dr, dc in _N8]
    for _ in range(int(p.thermal_iterations)):
        cancel()
        excess = [xp.maximum(h - _shift(h, dr, dc) - lim, 0.0) for (dr, dc), lim in zip(_N8, limits)]
        total = sum(excess)
        biggest = excess[0]
        for e in excess[1:]:
            biggest = xp.maximum(biggest, e)
        move = xp.minimum(rate * biggest, loose)    # half the largest excess relaxes a 2-cell step
        if weight is not None:
            move = move * weight
        share = move / xp.maximum(total, 1e-12)
        change = -move
        for (dr, dc), e, src in zip(_N8, excess, sources):
            # what the neighbour at (r + dr, c + dc) receives from (r, c) arrives at (r, c) from (r - dr, c - dc)
            change = change + _shift(e * share, -dr, -dc) * src
        h += change
        loose = xp.maximum(loose + change, 0.0)
    debris = xp.maximum(h - h_start, 0.0)
    return h, debris


def _inside(shape, dr, dc):
    """1 where (r + dr, c + dc) is on the grid (material never comes from beyond the edge)."""
    m = xp.ones(shape, xp.float32)
    if dr < 0:
        m[:-dr, :] = 0
    elif dr > 0:
        m[-dr:, :] = 0
    if dc < 0:
        m[:, :-dc] = 0
    elif dc > 0:
        m[:, -dc:] = 0
    return m


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def erode(heightmap, mask, terrain_size, p, cancel=_noop, strata=None):
    """
    Run the enabled stages on `heightmap` (xp, metres). Returns (new heightmap, maps) where maps holds
    'flow', 'erosion', 'deposition' and 'debris' (CPU float32, 0..1, at most MAP_MAX_RES).
    The result is blended with the input by `strength` and the mask.
    strata: the hardness map of preceding Strata filters (Hardness Source "Preceding Strata").
    """
    src = xp.asarray(heightmap, dtype=xp.float32)
    n = src.shape[0]
    size = float(terrain_size)
    shape = src.shape
    h = src.copy()
    map_shape = (min(shape[0], MAP_MAX_RES), min(shape[1], MAP_MAX_RES))
    flow = xp.zeros(map_shape, xp.float32)
    eroded = xp.zeros(map_shape, xp.float32)
    deposited = xp.zeros(map_shape, xp.float32)
    debris = xp.zeros(map_shape, xp.float32)
    weight = None
    if mask is not None:
        weight = xp.clip(xp.asarray(mask, xp.float32), 0.0, 1.0)
    erod, rain, hard = selective_fields(h, size, p, mask, strata)
    if p.rain_source == "Parent Mask" and rain is not None:
        weight = None                   # the mask sets the rain; the whole terrain is processed

    def at(field, k):
        """A selective field on a k x k working grid (CPU)."""
        if field is None:
            return None
        from src.core.foliage import _resize
        return field if field.shape[0] == k else _resize(field, k)

    if p.fluvial and p.channel_strength > 0:
        wn = _working_shape(n, max(int(p.fluvial_resolution), 32))
        small = _resample(h, (wn, wn), order=1) if wn != n else h
        cell = size / (wn - 1)
        hf, area, basin, filled_in = fluvial(to_cpu(small).astype(np.float64), cell, size, p, cancel,
                                             erodibility=at(erod, wn), rain=at(rain, wn))
        # A slight blur turns the one-cell thalweg the solver converges to into a valley floor
        delta = to_device(_blur_cpu(hf - to_cpu(small), 0.8).astype(np.float32))
        delta_full = _resample(delta, shape, order=3) if wn != n else delta
        if weight is not None:
            delta_full = delta_full * weight
        h_before = h
        h = h + delta_full
        if p.base_level > 0:            # the upsampled change may not dip under the base level either
            base_z = float(to_cpu(src.min())) + float(p.base_level) / 100.0 * float(to_cpu(src.max() - src.min()))
            h = xp.maximum(h, xp.minimum(h_before, base_z))
        flow += _resample(to_device(channel_map(area / (cell * cell), basin)), map_shape, order=1)
        deposited += _resample(to_device(filled_in.astype(np.float32)), map_shape, order=1)
        eroded += _resample(xp.maximum(-delta_full, 0.0), map_shape, order=1)

    if p.thermal and p.thermal_iterations > 0 and p.thermal_strength > 0:
        cell = size / (n - 1)
        h, deb = thermal(h, cell, p, cancel, weight, hardness=hard)
        debris += _resample(deb, map_shape, order=1)

    if p.hydraulic and p.rain > 0:
        wn = _working_shape(n, max(int(p.hydraulic_resolution), 32))
        small = _resample(h, (wn, wn), order=1) if wn != n else h
        cell = size / (wn - 1)
        hh, water, ero, dep = hydraulic(small, cell, p, cancel, erodibility=at(erod, wn), rain=at(rain, wn))
        delta = hh - small
        delta_full = _resample(delta, shape, order=1) if wn != n else delta
        if weight is not None:
            delta_full = delta_full * weight
        h = h + delta_full
        wl = to_cpu(xp.log1p(water))
        flow = xp.maximum(flow, _resample(to_device(_normalise(wl)), map_shape, order=1))
        eroded += _resample(ero, map_shape, order=1)
        deposited += _resample(dep, map_shape, order=1)

    s = float(np.clip(p.strength, 0.0, 1.0))
    if s < 1.0:
        h = src + (h - src) * s
    maps = {"flow": to_cpu(flow).astype(np.float32),
            "erosion": _normalise(to_cpu(eroded)),
            "deposition": _normalise(to_cpu(deposited)),
            "debris": _normalise(to_cpu(debris))}
    maps["flow"] = np.clip(maps["flow"], 0, 1).astype(np.float32)
    return h.astype(xp.float32), maps
