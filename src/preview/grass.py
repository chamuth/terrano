"""
Grass near the camera from GroundCover objects, the way BeamNG scatters them.

A GroundCover places billboards within `radius` of the camera on cells of `gridSize` metres, up to
`maxElements` in that disc, only on terrain painted with a type's `layer` material; each type has a
`probability`, `sizeMin..sizeMax` (billboard height, m) and an atlas rectangle (`billboardUVs`
x, y, w, h). Placement is deterministic per cell (seeded by the cell and the cover), so moving the
camera never reshuffles the grass in view.
"""
from dataclasses import dataclass

import numpy as np

MAX_BLADES = 400_000        # preview budget across all covers (density is scaled down past it)


@dataclass
class GrassBatch:
    """Billboards of one GroundCover (one atlas material)."""
    material: str
    level: str
    pos: np.ndarray             # (n, 3) base of each billboard
    size: np.ndarray            # (n, 2) width, height (m)
    uv: np.ndarray              # (n, 4) atlas rect x, y, w, h (image coords, v down)
    radius: float
    fade: float                 # start of the dissolve (m)


def _types(cover, materials):
    """[(material index, probability, size min, size max, uv rect, aspect)] for billboard types."""
    names = {m.name.lower(): i for i, m in enumerate(materials)}
    out = []
    for t in cover.get("Types") or []:
        if not isinstance(t, dict) or not t.get("billboardUVs"):
            continue
        layer = names.get(str(t.get("layer", "")).lower())
        p = float(t.get("probability") or 0.0)
        if layer is None or p <= 0:
            continue
        x, y, w, h = (float(v) for v in t["billboardUVs"][:4])
        lo = float(t.get("sizeMin") or 1.0)
        hi = float(t.get("sizeMax") or lo)
        out.append((layer, p, lo, max(hi, lo), (x, y, w, h), w / max(h, 1e-6)))
    return out


def density(cover):
    """Billboards per square metre the cover aims for."""
    r = float(cover.get("radius") or 50.0)
    return float(cover.get("maxElements") or 0) / (np.pi * r * r)


def _hash_uniform(*keys):
    """Uniform [0, 1) floats from integer arrays (a splitmix64-style hash): deterministic per key."""
    h = np.uint64(0x9E3779B97F4A7C15)
    with np.errstate(over="ignore"):
        for k in keys:
            h = h ^ (np.asarray(k).astype(np.int64).view(np.uint64) + np.uint64(0x9E3779B97F4A7C15)
                     + (h << np.uint64(6)) + (h >> np.uint64(2)))
            h = (h ^ (h >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
            h = (h ^ (h >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
            h = h ^ (h >> np.uint64(31))
    return (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def scatter(covers, terrain, eye, budget=MAX_BLADES, texture_aspect=None):
    """
    [GrassBatch] around `eye` (BeamNG x, y, z). texture_aspect(material) -> atlas width / height
    (billboard width = height x rect aspect x texture aspect). Vectorised over all cells; each
    element's random numbers come from a hash of (cover seed, cell, element, stream), so a cell
    always grows the same grass however the camera approaches it.
    """
    eye = np.asarray(eye, np.float64)
    plans = []
    for ci, cover in enumerate(covers):
        types = _types(cover, terrain.materials)
        if not types:
            continue
        plans.append((ci, cover, types, density(cover), float(cover.get("radius") or 50.0)))
    if not plans:
        return []
    want = sum(d * np.pi * r * r for _, _, _, d, r in plans)
    k = min(1.0, budget / max(want, 1.0))
    n = terrain.layers.shape[0]
    cell_m = terrain.size / (n - 1)
    out = []
    for ci, cover, types, dens, radius in plans:
        grid = float(cover.get("gridSize") or 8.0)
        gx = np.arange(int(np.floor((eye[0] - radius) / grid)), int(np.floor((eye[0] + radius) / grid)) + 1)
        gy = np.arange(int(np.floor((eye[1] - radius) / grid)), int(np.floor((eye[1] + radius) / grid)) + 1)
        GX, GY = (a.ravel() for a in np.meshgrid(gx, gy))
        near = np.hypot((GX + 0.5) * grid - eye[0], (GY + 0.5) * grid - eye[1]) <= radius + grid
        GX, GY = GX[near], GY[near]
        if len(GX) == 0:
            continue
        seed = int(cover.get("seed") or 1) * 7919 + ci * 104729
        per_cell = dens * k * grid * grid
        # elements per cell: the mean, jittered +-25% per cell
        count = np.floor(per_cell * (0.75 + 0.5 * _hash_uniform(seed, GX, GY, -1)) + _hash_uniform(seed, GX, GY, -2))
        count = count.astype(np.int64)
        m = int(count.max()) if len(count) else 0
        if m == 0:
            continue
        cell_idx, elem = np.nonzero(np.arange(m)[None, :] < count[:, None])
        cx, cy = GX[cell_idx], GY[cell_idx]
        x = (cx + _hash_uniform(seed, cx, cy, elem, 1)) * grid
        y = (cy + _hash_uniform(seed, cx, cy, elem, 2)) * grid
        keep = (np.hypot(x - eye[0], y - eye[1]) <= radius) & (x >= 0) & (y >= 0)             & (x <= terrain.size) & (y <= terrain.size)
        x, y, cx, cy, elem = x[keep], y[keep], cx[keep], cy[keep], elem[keep]
        probs = np.cumsum([t[1] for t in types])
        probs = probs / probs[-1]
        kind = np.searchsorted(probs, _hash_uniform(seed, cx, cy, elem, 3), side="right")
        kind = np.minimum(kind, len(types) - 1)
        col = np.clip(np.rint(x / cell_m).astype(np.intp), 0, n - 1)
        row = np.clip(np.rint(y / cell_m).astype(np.intp), 0, n - 1)
        layer_of = np.array([t[0] for t in types])
        ok = terrain.layers[row, col] == layer_of[kind]
        if not ok.any():
            continue
        x, y, kind = x[ok], y[ok], kind[ok]
        frac = _hash_uniform(seed, cx[ok], cy[ok], elem[ok], 4)
        lo = np.array([t[2] for t in types])[kind]
        hi = np.array([t[3] for t in types])[kind]
        h = lo + (hi - lo) * frac
        aspect = np.array([t[5] for t in types])[kind]
        size = np.column_stack([h * aspect, h])
        mat = cover.get("material", "")
        if texture_aspect is not None:
            size[:, 0] *= float(texture_aspect(mat) or 1.0)
        uv = np.array([t[4] for t in types], np.float64)[kind]
        dissolve = float(cover.get("dissolveRadius") or radius * 0.6)
        pos = np.column_stack([x, y, terrain.height_at(x, y)])
        out.append(GrassBatch(mat, cover.get("_level"), pos.astype(np.float32), size.astype(np.float32),
                              uv.astype(np.float32), radius, min(dissolve, radius)))
    return out
