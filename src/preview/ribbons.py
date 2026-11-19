"""
Geometry for road decals (DecalRoad) and bridge decks (MeshRoad), from their exported nodes.

DecalRoad: BeamNG runs a spline through the [x, y, z, width] nodes (`improvedSpline`) and projects
the decal onto the terrain below; the texture runs across the road (u) and repeats every
`textureLength` metres along it (v). `overObjects` decals (on bridge decks) keep the spline height.
Decal instances (main.decals.json): squares draped on the terrain (`decal_patch`).
MeshRoad: a box under the node line (top flush with the nodes, `depth` deep), top/side/bottom
materials.
"""
from dataclasses import dataclass

import numpy as np

DECAL_LIFT = 0.03          # m above the terrain (the GPU adds a depth offset too)
SAMPLE_STEP = 1.0          # m between cross-sections along the spline
ACROSS_STEP = 0.6          # m between columns across a draped decal (follows creases at bench edges)


@dataclass
class Ribbon:
    positions: np.ndarray       # (n, 3) float32
    uvs: np.ndarray             # (n, 2) float32
    alpha: np.ndarray           # (n,) float32 (start/end fades)
    indices: np.ndarray         # (m, 3) uint32


def catmull_rom(points, step=SAMPLE_STEP):
    """Centripetal Catmull-Rom through points (n, k): (samples (m, k), node index per sample)."""
    p = np.asarray(points, np.float64)
    if len(p) < 2:
        return p.copy(), np.zeros(len(p))
    ext = np.vstack([2 * p[0] - p[1], p, 2 * p[-1] - p[-2]])
    out, param = [], []
    for i in range(len(p) - 1):
        p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
        seg = float(np.linalg.norm(p2[:2] - p1[:2]))
        n = max(int(np.ceil(seg / step)), 1)

        def tj(ti, a, b):
            return ti + max(float(np.linalg.norm(b[:2] - a[:2])), 1e-6) ** 0.5
        t0 = 0.0
        t1 = tj(t0, p0, p1)
        t2 = tj(t1, p1, p2)
        t3 = tj(t2, p2, p3)
        t = np.linspace(t1, t2, n, endpoint=False)[:, None]
        a1 = (t1 - t) / (t1 - t0) * p0 + (t - t0) / (t1 - t0) * p1
        a2 = (t2 - t) / (t2 - t1) * p1 + (t - t1) / (t2 - t1) * p2
        a3 = (t3 - t) / (t3 - t2) * p2 + (t - t2) / (t3 - t2) * p3
        b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
        b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
        out.append((t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2)
        param.append(i + np.arange(n) / n)
    out.append(p[-1:])
    param.append(np.array([len(p) - 1.0]))
    return np.vstack(out), np.concatenate(param)


def _frame(xy):
    """Unit left normals of a polyline in the ground plane."""
    d = np.gradient(xy, axis=0)
    t = d / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-9)
    return np.column_stack([-t[:, 1], t[:, 0]])


def decal_ribbon(decal, height_fn=None, across=None):
    """
    Ribbon for one DecalRoad dict. height_fn(xy (n, 2)) -> terrain z drapes it (skipped for
    overObjects decals); `across` cross-section columns (default from the width, >= 2).
    """
    nodes = np.asarray(decal["nodes"], np.float64)
    if len(nodes) < 2:
        return None
    pts, _ = catmull_rom(nodes[:, :4])
    xy, z, w = pts[:, :2], pts[:, 2], np.maximum(pts[:, 3], 0.05)
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))])
    left = _frame(xy)
    cols = across or int(np.clip(np.ceil(float(w.max()) / ACROSS_STEP), 2, 24)) + 1
    f = np.linspace(-0.5, 0.5, cols)                      # right edge (-) to left edge (+)
    grid = xy[:, None, :] + left[:, None, :] * (w[:, None, None] * f[None, :, None])
    flat = grid.reshape(-1, 2)
    if decal.get("overObjects") or height_fn is None:
        zz = np.repeat(z, cols)
    else:
        zz = np.asarray(height_fn(flat), np.float64)
    pos = np.column_stack([flat, zz + DECAL_LIFT]).astype(np.float32)
    tl = float(decal.get("textureLength") or 5.0)
    u = np.tile(0.5 - f, len(xy))                         # BeamNG: u = 0 on the left of travel
    v = np.repeat(s / max(tl, 1e-3), cols)
    fade = decal.get("startEndFade") or [0, 0]
    alpha = np.ones(len(xy))
    if fade[0] > 0:
        alpha = np.minimum(alpha, s / fade[0])
    if fade[1] > 0:
        alpha = np.minimum(alpha, (s[-1] - s) / fade[1])
    alpha = np.repeat(np.clip(alpha, 0, 1), cols)
    r, c = np.meshgrid(np.arange(len(xy) - 1), np.arange(cols - 1), indexing="ij")
    i0 = (r * cols + c).ravel()
    i1, i2, i3 = i0 + 1, i0 + cols, i0 + cols + 1
    idx = np.vstack([np.column_stack([i0, i2, i1]), np.column_stack([i1, i2, i3])]).astype(np.uint32)
    return Ribbon(pos, np.column_stack([u, v]).astype(np.float32), alpha.astype(np.float32), idx)


def decal_patch(inst, height_fn=None, step=0.5):
    """
    Ribbon for a decal instance (a dict with BeamNG `position`, `normal`, `tangent`, `size` and the
    DecalData texture rectangle `uv` [u0, v0, du, dv]): a square of `size` centred on the position,
    the texture's u along the tangent, draped on the terrain (height_fn(xy)) like the game projects it.
    """
    return decal_patches([inst], height_fn, step)[0]


def decal_patches(insts, height_fn=None, step=0.5):
    """`decal_patch` for many instances at once (one height_fn call per grid size): a list of Ribbons."""
    out = [None] * len(insts)
    if not insts:
        return out
    size = np.array([float(d.get("size") or 1.0) for d in insts])
    ks = np.clip(np.ceil(size / step), 2, 8).astype(int) + 1        # at most 9 x 9 vertices
    for k in np.unique(ks):
        sel = np.flatnonzero(ks == k)
        c = np.array([insts[i]["position"] for i in sel], np.float64)
        nrm = np.array([insts[i].get("normal") or (0.0, 0.0, 1.0) for i in sel], np.float64)
        tan = np.array([insts[i].get("tangent") or (1.0, 0.0, 0.0) for i in sel], np.float64)
        fwd = np.cross(nrm, tan)
        a = np.linspace(-0.5, 0.5, k)
        ai, aj = (g.ravel() for g in np.meshgrid(a, a, indexing="xy"))   # ai along the tangent (u), aj along fwd
        sz = size[sel][:, None, None]
        pts = c[:, None, :] + (ai[None, :, None] * tan[:, None, :] + aj[None, :, None] * fwd[:, None, :]) * sz
        if height_fn is not None:
            flat = pts.reshape(-1, 3)
            flat[:, 2] = np.asarray(height_fn(flat[:, :2]), np.float64)
            pts = flat.reshape(pts.shape)
        pos = (pts + np.array([0.0, 0.0, DECAL_LIFT])).astype(np.float32)
        r, cc = np.meshgrid(np.arange(k - 1), np.arange(k - 1), indexing="ij")
        i0 = (r * k + cc).ravel()
        i1, i2, i3 = i0 + 1, i0 + k, i0 + k + 1
        idx = np.vstack([np.column_stack([i0, i2, i1]), np.column_stack([i1, i2, i3])]).astype(np.uint32)
        alpha = np.ones(k * k, np.float32)
        for j, i in enumerate(sel):
            u0, v0, du, dv = (list(insts[i].get("uv") or (0.0, 0.0, 1.0, 1.0)) + [1.0, 1.0])[:4]
            uv = np.column_stack([u0 + (ai + 0.5) * du, v0 + (0.5 - aj) * dv]).astype(np.float32)
            out[i] = Ribbon(pos[j], uv, alpha, idx)
    return out


@dataclass
class Box:
    """A MeshRoad as three surfaces: {"top"|"side"|"bottom": (positions, normals, uvs, indices)}."""
    surfaces: dict


def meshroad_box(obj, texture_length=5.0):
    nodes = np.asarray(obj["nodes"], np.float64)
    if len(nodes) < 2:
        return None
    pts, _ = catmull_rom(nodes[:, :5], step=2.0)
    xy, z, w, depth = pts[:, :2], pts[:, 2], pts[:, 3], pts[:, 4]
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))])
    left = _frame(xy)
    lt = np.column_stack([xy + left * (w / 2)[:, None], z])
    rt = np.column_stack([xy - left * (w / 2)[:, None], z])
    lb = lt - np.column_stack([np.zeros((len(z), 2)), depth])
    rb = rt - np.column_stack([np.zeros((len(z), 2)), depth])
    n = len(xy)
    v = s / texture_length

    def strip(a, b, normal, u0=0.0, u1=1.0):
        pos = np.empty((2 * n, 3))
        pos[0::2], pos[1::2] = a, b
        uv = np.empty((2 * n, 2))
        uv[0::2, 0], uv[1::2, 0] = u0, u1
        uv[0::2, 1] = uv[1::2, 1] = v
        k = np.arange(n - 1) * 2
        idx = np.vstack([np.column_stack([k, k + 1, k + 2]), np.column_stack([k + 1, k + 3, k + 2])])
        nrm = np.repeat(normal, 2, axis=0) if np.ndim(normal) == 2 else np.tile(normal, (2 * n, 1))
        # wind every triangle counter-clockwise around its normal (front faces; shaders flip back faces)
        t = pos[idx]
        facing = np.einsum("ij,ij->i", np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), nrm[idx[:, 0]])
        idx[facing < 0] = idx[facing < 0][:, [0, 2, 1]]
        return pos.astype(np.float32), nrm.astype(np.float32), uv.astype(np.float32), idx.astype(np.uint32)

    lnorm = np.column_stack([left, np.zeros(n)])

    def merge(*parts):
        off, P, N, U, I = 0, [], [], [], []
        for p, nn, u, i in parts:
            P.append(p), N.append(nn), U.append(u), I.append(i + off)
            off += len(p)
        return np.vstack(P), np.vstack(N), np.vstack(U), np.vstack(I)

    return Box({
        "top": strip(rt, lt, (0.0, 0.0, 1.0)),
        "bottom": strip(lb, rb, (0.0, 0.0, -1.0)),
        "side": merge(strip(lt, lb, lnorm), strip(rb, rt, -lnorm)),
    })
