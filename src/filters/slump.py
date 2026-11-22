"""
Slump: sediment that slides off steep ground and settles below (after Houdini's Height Field Slump).

Unlike Talus (which relaxes each cell towards its neighbours), Slump *transports*: on every iteration
ground steeper than the `repose` angle inside the slope band (`slope_min`..`slope_max` deg, softened over
4 deg) sheds material (`entrainment` of its excess over the repose slope), which flows downhill over
multiple-flow-direction routing and settles where the ground flattens below the repose angle (all of it
in basins). So valleys and the gaps between erosion channels fill with sediment while the slopes above
are trimmed. Mass is conserved, except what flows off the map edge.

Granular mode quantises the deposit into steps of `quantization` m with hashed noise: a piled, scree-like
surface instead of smooth sediment.

Runs on a working grid of at most `resolution` cells; only the height change is upsampled.
Returns (new heights, {"deposition", "debris", "erosion"} maps 0..1).
"""
import math
from dataclasses import dataclass

import numpy as np

from src.core.backend import xp, to_cpu, to_device

MODES = ("Smooth", "Granular")
MAP_MAX_RES = 1024


@dataclass
class SlumpParams:
    repose: float = 32.0           # deg: material stays on flatter ground
    entrainment: float = 0.5       # 0..1 share of the excess shed per iteration
    iterations: int = 12
    slope_min: float = 0.0         # deg: only ground in this band sheds
    slope_max: float = 90.0
    mode: str = "Smooth"
    quantization: float = 1.0      # m, Granular
    strength: float = 1.0
    resolution: int = 512
    seed: int = 3


def _route(h, cell):
    """MFD routing (src/filters/erosion.mfd_routing) on the sink-filled working grid."""
    from src.core.hydrology import fill_sinks
    from src.filters.erosion import mfd_routing
    filled = np.asarray(to_cpu(fill_sinks(h)), np.float64)
    return mfd_routing(filled, cell, exponent=1.1)


def slump(heightmap, terrain_size, p, mask=None, cancel=lambda: None):
    from src.filters.erosion import _resample, _working_shape, _normalise
    src = xp.asarray(heightmap, xp.float32)
    n = src.shape[0]
    size = float(terrain_size)
    wn = _working_shape(n, max(int(p.resolution), 32))
    small = _resample(src, (wn, wn), order=1) if wn != n else src
    cell = size / (wn - 1)
    h = np.asarray(to_cpu(small), np.float64).copy()
    h0 = h.copy()
    tan_r = math.tan(math.radians(float(np.clip(p.repose, 1.0, 85.0))))
    lo, hi = math.radians(float(p.slope_min)), math.radians(float(p.slope_max))
    rate = float(np.clip(p.entrainment, 0.0, 1.0))
    removed = np.zeros_like(h)
    for _ in range(max(int(p.iterations), 1)):
        cancel()
        gy, gx = np.gradient(h, cell)
        slope = np.hypot(gx, gy)
        ang = np.arctan(slope)
        band = np.clip((ang - lo) / math.radians(4.0) + 0.5, 0, 1) * np.clip((hi - ang) / math.radians(4.0) + 0.5, 0, 1)
        shed = rate * np.maximum(slope - tan_r, 0.0) * cell * 0.5 * band     # m of height
        shed[0, :] = shed[-1, :] = shed[:, 0] = shed[:, -1] = 0.0
        if shed.max() <= 1e-9:
            break
        h -= shed
        removed += shed
        w, dists, offsets, waves = _route(h, cell)
        flux = shed.ravel().copy()                     # m (per cell area) of moving material
        dep = np.zeros(h.size)
        hf = h.ravel()
        out_slope = np.zeros(h.size)
        for k in range(8):
            out_slope = np.maximum(out_slope, np.where(w[k] > 0, (hf - np.roll(hf, -offsets[k])) / dists[k], 0.0))
        # Settle where the ground under the material is flatter than the repose angle
        keep = np.clip(1.0 - out_slope / tan_r, 0.0, 1.0)
        has_out = w.sum(axis=0) > 0
        keep[~has_out] = 1.0                           # basins keep everything
        edge = np.zeros(h.shape, bool)
        edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
        keep[edge.ravel()] = 0.0                       # ... and what reaches the map edge leaves it
        for wave in waves:
            q = flux[wave]
            d = q * keep[wave]
            dep[wave] += d
            q = q - d
            for k in range(8):
                wk = w[k, wave]
                sel = wk > 0
                if sel.any():
                    np.add.at(flux, wave[sel] + offsets[k], q[sel] * wk[sel])
            flux[wave] = 0.0
        dep[~edge.ravel()] += flux[~edge.ravel()]       # anything left (cells outside the waves)
        h += dep.reshape(h.shape)
        # The fresh deposit settles at the repose angle (a pit fed by a whole slope gets a cone, not a spike)
        from types import SimpleNamespace
        from src.filters.erosion import thermal
        settle = SimpleNamespace(talus_angle=float(p.repose), thermal_strength=1.0, thermal_iterations=40,
                                 debris_depth=0.0)
        hs, _deb = thermal(to_device(h.astype(np.float32)), cell, settle, cancel,
                           loose=to_device(dep.reshape(h.shape).astype(np.float32)))
        h = np.asarray(to_cpu(hs), np.float64)
    delta = h - h0
    if p.mode == "Granular" and p.quantization > 0:
        q = float(p.quantization)
        added = np.maximum(delta, 0.0)
        rng = np.random.RandomState(int(p.seed) & 0x7FFFFFFF)
        jitter = rng.uniform(0.0, 1.0, added.shape)
        stepped = np.floor(added / q + jitter) * q
        stepped *= added.sum() / max(stepped.sum(), 1e-9)          # keep the volume
        delta = np.where(delta > 0, stepped, delta)
    s = float(np.clip(p.strength, 0.0, 1.0))
    d = to_device((delta * s).astype(np.float32))
    full = _resample(d, src.shape, order=1) if wn != n else d
    if mask is not None:
        full = full * xp.clip(xp.asarray(mask, xp.float32), 0.0, 1.0)
    out = src + full
    m = min(n, MAP_MAX_RES)

    def as_map(a):
        a = np.asarray(a, np.float32)
        if a.shape[0] != m:
            from src.core.foliage import _resize
            a = _resize(a, m)
        return _normalise(a)
    maps = {"deposition": as_map(np.maximum(delta, 0.0)), "debris": as_map(np.maximum(delta, 0.0)),
            "erosion": as_map(removed)}
    return out.astype(xp.float32), maps
