"""Baked terrain lighting for the Real preview: sun shadows of the terrain on itself (all distances)."""
import math

import numpy as np
from scipy import ndimage

HORIZON_PX = 768
STEPS = 96


def horizon_shadow(heights, size, sun_dir, px=HORIZON_PX, steps=STEPS):
    """
    (px, px) float32 shadow heights, row = y index: the lowest z at each x/y that still sees the sun
    past the terrain (marched along the sun direction, up to `steps` samples out to the terrain size).
    A point is in the terrain's shadow when it is below this height, so bridges, tree crowns and
    water above a shadowed valley floor stay lit. Use sun_visibility() for a 0..1 map of the ground.
    """
    h = np.asarray(heights, np.float32)
    n = h.shape[0]
    if n != px:
        h = ndimage.zoom(h, px / n, order=1)[:px, :px]
        n = h.shape[0]
    sx, sy, sz = (float(v) for v in sun_dir)
    flat = math.hypot(sx, sy)
    if sz <= 0.0:
        return np.full((n, n), 1e6, np.float32)          # the sun is down: everything in shadow
    if flat < 1e-6:
        return h.copy()
    cell = size / (n - 1)
    dx, dy = sx / flat, sy / flat
    rise = sz / flat                          # height gained per metre along the ground
    rows, cols = np.mgrid[0:n, 0:n].astype(np.float32)
    need = h.copy()
    # Geometric sample spacing: fine near each cell (contact shadows), coarse far away
    dist = np.geomspace(cell, size, steps).astype(np.float32)
    top = h.max()
    for d in dist:
        c = cols + dx * d / cell
        r = rows + dy * d / cell
        inside = (c >= 0) & (c <= n - 1) & (r >= 0) & (r <= n - 1)
        if not inside.any() or (h + rise * d).min() > top:
            break
        hz = ndimage.map_coordinates(h, [np.clip(r, 0, n - 1), np.clip(c, 0, n - 1)], order=1, mode="nearest")
        need = np.maximum(need, np.where(inside, hz - rise * d, -np.inf))
    return ndimage.gaussian_filter(need, 0.7).astype(np.float32)


SOFT = 1.5     # m: shadow edge softness below the shadow height


def sun_visibility(shadow_z, z):
    """0..1 sunlight for points at heights z (same grid as shadow_z): 1 at or above the shadow height."""
    return np.clip((np.asarray(z, np.float32) - shadow_z) / SOFT + 1.0, 0.0, 1.0)


def terrain_normals(heights, size):
    """(n, n, 3) float32 unit normals (BeamNG frame), row = y index."""
    h = np.asarray(heights, np.float32)
    n = h.shape[0]
    cell = size / (n - 1)
    gy, gx = np.gradient(h, cell)
    nrm = np.dstack([-gx, -gy, np.ones_like(h)])
    nrm /= np.linalg.norm(nrm, axis=2, keepdims=True)
    return nrm.astype(np.float32)


AO_PX = 512
AO_DIRS = 8
AO_REACH = 300.0      # m: the farthest terrain that still shades the sky from a point


def terrain_ao(heights, size, px=AO_PX, dirs=AO_DIRS, reach=AO_REACH, steps=14):
    """
    (px, px) float32 0..1 sky visibility of the terrain from itself (large-scale ambient occlusion),
    row = y index: per azimuth, the highest horizon angle within `reach` m above the local slope (an
    open slope isn't occluded: the sky lighting already tilts with the normal), and the
    cosine-weighted visible part of that slice of sky, cos^2(angle). Valleys, gullies and cuttings
    darken over distances screen-space AO can't see; open ground, slopes and ridges stay near 1.
    """
    h = np.asarray(heights, np.float32)
    n = h.shape[0]
    if n != px:
        h = ndimage.zoom(h, px / n, order=1)[:px, :px]
        n = h.shape[0]
    cell = size / (n - 1)
    pad = int(math.ceil(reach / cell)) + 1
    hp = np.pad(h, pad, mode="edge")
    dist = np.unique(np.round(np.geomspace(cell, reach, steps) / cell).astype(int))
    dist = dist[dist >= 1]
    vis = np.zeros((n, n), np.float32)
    for k in range(dirs):
        a = 2 * math.pi * (k + 0.5) / dirs
        dx, dy = math.cos(a), math.sin(a)
        ox1, oy1 = int(round(dx * 2)), int(round(dy * 2))
        slope = (hp[pad + oy1:pad + oy1 + n, pad + ox1:pad + ox1 + n]
                 - hp[pad - oy1:pad - oy1 + n, pad - ox1:pad - ox1 + n]) / (2 * math.hypot(ox1, oy1) * cell)
        best = slope.copy()                                 # tan of the horizon: at least the slope
        for d in dist:
            ox, oy = int(round(dx * d)), int(round(dy * d))
            if ox == 0 and oy == 0:
                continue
            far = hp[pad + oy:pad + oy + n, pad + ox:pad + ox + n]
            best = np.maximum(best, (far - h) / (math.hypot(ox, oy) * cell))
        above = np.arctan(best) - np.arctan(slope)        # horizon above the tangent plane
        vis += np.cos(above) ** 2
    return ndimage.gaussian_filter(vis / dirs, 0.8).astype(np.float32)
