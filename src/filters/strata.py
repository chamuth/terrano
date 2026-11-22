"""
Strata: layered rock (after Houdini 22's Height Field Strata and Gaea's stratify surfaces).

The terrain is cut into rock layers of `thickness` m (+- `variation`), tilted by a dip (`dip` deg towards
`dip_azimuth`, clockwise from north = editor +z) and bent by fBm warp (`warp` m at `warp_scale` m).
Each layer draws a hardness; hard layers (a share `hard_fraction`) hold up as ledges: within a hard
layer the height is pushed onto a step profile, a near-flat bench at its base and a steep face up to the
next layer (`contrast` sets how sharp), while soft layers keep their slope and recede. Only steep ground
is changed (faded in from `min_slope` deg), so plains and valley floors stay as they are.

Returns the new heights and the layer hardness map (0..1). Erosion reads that map ("Hardness Source:
Preceding Strata") so hard bands erode less and become cliffs; masks and Ground Cover read it as the
"hardness" erosion map (rock material on the hard bands).
"""
import math
from dataclasses import dataclass

import numpy as np

from src.core.backend import xp, ndimage, to_cpu, to_device

MAP_MAX_RES = 1024


@dataclass
class StrataParams:
    thickness: float = 12.0          # m per layer
    variation: float = 0.5           # 0..1: layer thickness +- this share
    dip: float = 8.0                 # deg
    dip_azimuth: float = 120.0       # deg clockwise from north (editor +z)
    warp: float = 6.0                # m of fBm displacement of the layers
    warp_scale: float = 400.0        # m
    hard_fraction: float = 0.45      # share of hard layers
    contrast: float = 0.7            # 0..1 how sharp hard layers' steps are
    strength: float = 1.0            # 0..1 blend
    min_slope: float = 12.0          # deg: flatter ground is left alone
    seed: int = 7


def _smoothstep(e0, e1, x):
    t = xp.clip((x - e0) / max(e1 - e0, 1e-9), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _layers(lo, hi, p, rng):
    """Layer boundaries covering [lo, hi] and each layer's hardness (0..1)."""
    t = max(float(p.thickness), 0.1)
    var = float(np.clip(p.variation, 0.0, 0.95))
    count = int(math.ceil((hi - lo) / (t * (1.0 - var)))) + 4
    count = min(count, 200000)
    th = t * (1.0 + var * (rng.uniform(-1.0, 1.0, count)))
    bounds = lo - 2.0 * t + np.concatenate([[0.0], np.cumsum(th)])
    roll = rng.uniform(0.0, 1.0, count)
    hard = np.where(roll < float(p.hard_fraction), 0.6 + 0.4 * rng.uniform(0.0, 1.0, count),
                    0.25 * rng.uniform(0.0, 1.0, count))
    return bounds, hard


def strata(heightmap, terrain_size, p, mask=None):
    """(new heights (xp float32), hardness map (CPU float32 0..1, at most MAP_MAX_RES))."""
    from src.core.foliage import fbm_noise, _resize
    h = xp.asarray(heightmap, xp.float32)
    n = h.shape[0]
    size = float(terrain_size)
    cell = size / (n - 1)
    rng = np.random.RandomState(int(p.seed) & 0x7FFFFFFF)

    c = xp.asarray(np.linspace(-size / 2, size / 2, n, dtype=np.float32))
    az = math.radians(float(p.dip_azimuth))
    tilt = math.tan(math.radians(float(np.clip(p.dip, 0.0, 80.0))))
    # Layer coordinate: constant along a layer, which descends towards the dip azimuth (editor x / z)
    plane = tilt * (math.sin(az) * c[None, :] + math.cos(az) * c[:, None])
    s = h + plane
    if p.warp > 0:
        g = min(n, 512)
        noise = fbm_noise(g, size, max(float(p.warp_scale), 1.0), int(p.seed) + 101)
        noise = (noise - noise.mean()) / max(float(noise.std()), 1e-6)
        s = s + float(p.warp) * to_device(_resize(noise.astype(np.float32), n))

    lo, hi = float(to_cpu(s.min())), float(to_cpu(s.max()))
    bounds, hard = _layers(lo, hi, p, rng)
    bounds_d, hard_d = to_device(bounds.astype(np.float64)), to_device(hard.astype(np.float32))
    k = xp.clip(xp.searchsorted(bounds_d, s.astype(xp.float64), side="right") - 1, 0, len(hard) - 1)
    b0 = bounds_d[k]
    th = bounds_d[k + 1] - b0
    f = ((s - b0) / th).astype(xp.float32)
    hk = hard_d[k]

    # Hard layers: bench then face (f^q; q grows with hardness and contrast); soft layers: unchanged
    q = 1.0 + 7.0 * float(np.clip(p.contrast, 0.0, 1.0)) * hk
    step = th.astype(xp.float32) * (xp.power(xp.clip(f, 0.0, 1.0), q) - f)

    gy, gx = xp.gradient(ndimage.gaussian_filter(h, max(1.5 / cell, 0.5)), cell)
    slope = xp.degrees(xp.arctan(xp.hypot(gx, gy)))
    w = _smoothstep(float(p.min_slope), float(p.min_slope) + 12.0, slope) * float(np.clip(p.strength, 0.0, 1.0))
    if mask is not None:
        w = w * xp.clip(xp.asarray(mask, xp.float32), 0.0, 1.0)
    out = h + step * w

    hardness = to_cpu(hk).astype(np.float32)
    if n > MAP_MAX_RES:
        hardness = _resize(hardness, MAP_MAX_RES)
    return out.astype(xp.float32), hardness
