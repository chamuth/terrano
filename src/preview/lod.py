"""
Level of detail and culling for instanced shapes, following BeamNG (Torque) shapes.

A shape's meshes end in a detail size (`tree_a250`): that detail is used while the shape covers at
least that many pixels, so the highest-detail mesh is used up close and coarser ones further away.
Trees also carry `bb_autobillboard25`: below 25 pixels the game draws a generated billboard
(imposter) instead. The pixel size is the shape's bounding radius projected to the screen.
"""
import math

import numpy as np

BILLBOARD = -1
CULLED = -2
MIN_PIXELS = 1.0        # below this nothing is drawn


def pixel_size(dist, radius, scale, viewport_h, fov_y_deg):
    """Projected bounding radius in pixels (dist and scale may be arrays)."""
    k = viewport_h / (2.0 * math.tan(math.radians(fov_y_deg) / 2.0))
    return np.asarray(radius) * np.asarray(scale) * k / np.maximum(np.asarray(dist, np.float64), 1e-3)


def choose_lod(px, sizes, billboard=None):
    """
    LOD index per instance for pixel sizes `px`, given the shape's detail sizes `sizes` (highest
    detail first; [None] for shapes without detail levels). BILLBOARD below the autobillboard size,
    CULLED below MIN_PIXELS.
    """
    px = np.asarray(px, np.float64)
    out = np.zeros(px.shape, np.int64)
    if sizes and sizes[0] is not None and len(sizes) > 1:
        d = np.asarray(sizes, np.float64)               # descending
        # first detail whose size <= px; smaller than every size -> the last (coarsest)
        idx = np.searchsorted(-d, -px, side="left")
        out = np.minimum(idx, len(d) - 1)
    if billboard:
        out = np.where(px < billboard, BILLBOARD, out)
    return np.where(px < MIN_PIXELS, CULLED, out)


def frustum_planes(view_proj):
    """Six (a, b, c, d) planes, normalised, inside where a*x + b*y + c*z + d >= 0."""
    m = np.asarray(view_proj, np.float64)
    planes = np.array([m[3] + m[0], m[3] - m[0], m[3] + m[1], m[3] - m[1], m[3] + m[2], m[3] - m[2]])
    planes /= np.linalg.norm(planes[:, :3], axis=1, keepdims=True)
    return planes


def visible(points, radii, planes):
    """Bool mask: spheres (points (n, 3), radii (n,) or scalar) at least partly inside the frustum."""
    p = np.asarray(points, np.float64)
    d = p @ planes[:, :3].T + planes[:, 3]
    return np.all(d >= -np.asarray(radii, np.float64).reshape(-1, 1), axis=1)


def bucket(points, scales, radius, sizes, billboard, eye, view_proj, viewport_h, fov_y_deg, centre=None):
    """
    {lod index or BILLBOARD: instance indices} for one shape's instances, frustum culled.
    centre: the bounding sphere's centre in model space (added along z, the instances' up).
    """
    p = np.asarray(points, np.float64)
    if len(p) == 0:
        return {}
    sc = np.asarray(scales, np.float64)
    sc1 = sc if sc.ndim == 1 else sc.max(axis=1)
    c = p.copy()
    if centre is not None:
        c[:, 2] += centre * sc1
    keep = visible(c, radius * sc1, frustum_planes(view_proj))
    idx = np.nonzero(keep)[0]
    if len(idx) == 0:
        return {}
    dist = np.linalg.norm(c[idx] - np.asarray(eye, np.float64), axis=1)
    lod = choose_lod(pixel_size(dist, radius, sc1[idx], viewport_h, fov_y_deg), sizes, billboard)
    out = {}
    for level in np.unique(lod):
        if level == CULLED:
            continue
        out[int(level)] = idx[lod == level]
    return out


def with_casters(seen, casters):
    """
    {level: (indices, n_seen)}: per LOD level the instances in view first (`seen`, from `bucket`
    with the camera's frustum), then those only in `casters` (`bucket` with the sun's shadow
    frustum). The main pass draws the first n_seen, the shadow pass all of them.
    """
    out = {}
    for level in set(seen) | set(casters):
        a = np.asarray(seen.get(level, ()), np.int64)
        b = np.setdiff1d(np.asarray(casters.get(level, ()), np.int64), a)
        out[level] = (np.concatenate([a, b]), len(a))
    return out
