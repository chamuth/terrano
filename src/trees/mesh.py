"""
Mesh a grown skeleton into a BeamNG-style TreeModel (see dae.py for the file layout):

- three detail levels; per level each Branch generator's nodes are skinned (skin.py: fused into their
  parent, displaced, UV mapped for tiling bark) with its sides/segments (fewer sides for thin nodes),
  only the share it keeps, and none below the Tree's min radius;
  Leaf generators keep a share of their cards (the kept ones grow so the crown keeps its volume) and
  switch to their far material at far detail. Then `bb_autobillboard25` (the game's imposter).
- caps close branch tips with a dome (other tips close in a short cone), fronds are V-folded ribbons carrying the whole texture (their
  outer half drooping), fruits are lathe meshes (sphere, ovoid, drupe, pear, pods) on 3-sided stalks.
- a convex collision prism around the first trunk.
- vertex colours = forest wind weights, as stock trees (R leaf edge flutter, G phase, B bending).
"""
from dataclasses import dataclass, field

import numpy as np

from src.trees.grow import Z, grow, perp, rotate, unit

BILLBOARD_PX = 25
EDGE = 0.06                     # target edge length around a tube (m): thin nodes get fewer sides


@dataclass
class MeshData:
    material: str                   # material slot
    positions: np.ndarray           # (n, 3) float32
    normals: np.ndarray             # (n, 3) float32
    uvs: np.ndarray                 # (n, 2) float32, Collada convention (v up)
    colors: np.ndarray              # (n, 4) float32 wind weights
    faces: np.ndarray               # (m, 3) int32

    @property
    def triangles(self):
        return len(self.faces)


@dataclass
class TreeModel:
    lods: list = field(default_factory=list)    # [(detail size px, [MeshData])], highest detail first
    collision: MeshData = None
    height: float = 0.0
    trunk_radius: float = 0.0
    crown_radius: float = 0.0
    billboard: int = BILLBOARD_PX
    counts: dict = field(default_factory=dict)  # generator id -> nodes / cards
    skeleton: list = field(default_factory=list)  # [(generator id, points)] for editor overlays
    leaf_points: dict = field(default_factory=dict)  # generator id -> (n, 3)
    nodes: list = field(default_factory=list)   # [(key, generator id, points, base radius)] for picking

    def triangles(self, lod=0):
        return sum(m.triangles for m in self.lods[lod][1])

    def bounds(self):
        allp = np.concatenate([m.positions for m in self.lods[0][1]]) if self.lods and self.lods[0][1] \
            else np.zeros((1, 3), np.float32)
        return allp.min(0), allp.max(0)


class _Builder:
    def __init__(self, material):
        self.material = material
        self.pos, self.nrm, self.uv, self.col, self.faces = [], [], [], [], []
        self.n = 0

    def add(self, pos, nrm, uv, col, faces):
        if len(pos) == 0:
            return
        self.pos.append(pos)
        self.nrm.append(nrm)
        self.uv.append(uv)
        self.col.append(col)
        self.faces.append(faces + self.n)
        self.n += len(pos)

    def mesh(self):
        if not self.pos:
            return None
        return MeshData(self.material, np.concatenate(self.pos).astype(np.float32),
                        unit(np.concatenate(self.nrm)).astype(np.float32),
                        np.concatenate(self.uv).astype(np.float32),
                        np.concatenate(self.col).astype(np.float32),
                        np.concatenate(self.faces).astype(np.int32))


def _frames(points):
    """Parallel-transport frames (tangent, normal, binormal) along a polyline."""
    n = len(points)
    tang = np.zeros_like(points)
    tang[1:-1] = points[2:] - points[:-2]
    tang[0] = points[1] - points[0]
    tang[-1] = points[-1] - points[-2]
    tang = unit(tang)
    N = np.zeros_like(points)
    N[0] = perp(tang[0])
    for i in range(1, n):
        v = N[i - 1] - tang[i] * np.dot(N[i - 1], tang[i])
        nv = np.linalg.norm(v)
        N[i] = v / nv if nv > 1e-6 else perp(tang[i])
    return tang, N, np.cross(tang, N)


def _resample(node, segments):
    pts, radii = node.points, node.radii
    n = len(pts)
    if n - 1 <= segments:
        return pts, radii, np.linspace(0, 1, n)
    idx = np.unique(np.round(np.linspace(0, n - 1, segments + 1)).astype(int))
    return pts[idx], radii[idx], idx / (n - 1)


def _grid_faces(n_r, n_c):
    i = np.arange(n_r - 1)[:, None]
    j = np.arange(n_c - 1)[None, :]
    a = i * n_c + j
    b = a + n_c
    return np.stack([np.stack([a, a + 1, b + 1], -1), np.stack([a, b + 1, b], -1)], axis=2).reshape(-1, 3)


def _grid_normals(pos, up_hint):
    """Normals of a (rows, cols, 3) vertex grid, turned towards up_hint (rows, 3)."""
    dr = np.gradient(pos, axis=0)
    dc = np.gradient(pos, axis=1)
    n = unit(np.cross(dr, dc))
    flip = np.sum(n * up_hint[:, None, :], axis=-1) < 0
    n[flip] *= -1
    return n


FROND_COLS = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])


def _frond(builder, node, segments):
    """A ribbon along the spine, u across (0..1), v along (the whole texture): folded into a V by
    `Frond Fold`, its outer half bent down by `Frond Droop` (leaflets hanging from a palm's rachis)."""
    pts, _radii, s = _resample(node, max(segments, 2))
    T, N, _B = _frames(pts)
    side = np.cross(T, Z)
    bad = np.linalg.norm(side, axis=1) < 1e-3
    side[bad] = N[bad]
    side = unit(side)
    up = unit(np.cross(side, T))
    width_v, fold, droop = node.frond
    w = np.array([width_v.at(x) for x in s]) * 0.5
    f = np.radians(fold)
    c = FROND_COLS
    lat = c * np.cos(f)
    dip = np.abs(c) * np.sin(f) + droop * c * c
    pos = (pts[:, None, :] + side[:, None, :] * (w[:, None] * lat[None, :])[..., None]
           - up[:, None, :] * (w[:, None] * dip[None, :])[..., None])                  # (n, 5, 3)
    nrm = _grid_normals(pos, up)
    uv = np.stack(np.broadcast_arrays(((c + 1) / 2)[None, :], s[:, None]), -1)
    bend = node.bend0 + (node.bend1 - node.bend0) * s
    col = np.zeros((len(pts), len(c), 4))
    col[..., 0] = np.abs(c)[None, :] * s[:, None]
    col[..., 1] = node.phase
    col[..., 2] = bend[:, None]
    col[..., 3] = 1.0
    builder.add(pos.reshape(-1, 3), nrm.reshape(-1, 3), uv.reshape(-1, 2), col.reshape(-1, 4),
                _grid_faces(len(pts), len(c)))


def fruit_profile(shape, t):
    """Radius (x half the width) along a fruit, t = 0 at the stalk .. 1 at the far end."""
    t = np.asarray(t, np.float64)
    e = np.sqrt(np.clip(1.0 - (2.0 * t - 1.0) ** 2, 0, 1))
    if shape == "Ovoid":
        return e * (1.0 - 0.12 * (1.0 - 2.0 * t))
    if shape == "Drupe":
        return e * (1.0 + 0.1 * (2.0 * t - 1.0))
    if shape == "Pear":
        return e * (0.55 + 0.45 / (1.0 + np.exp(-(t - 0.45) * 12.0)))
    if shape == "Pod":
        return np.sqrt(np.clip(np.minimum(t, 1.0 - t) * 14.0, 0, 1))
    if shape == "Flat Pod":
        return np.sqrt(np.clip(np.minimum(t, 1.0 - t) * 6.0, 0, 1))
    return e


def _fruits(fb, sb, fs, lod, rng):
    """Lathe meshes of a FruitSet (fruit slot builder fb, stalk slot builder sb). The keep share uses
    the same random priorities on every level, so lower levels keep a subset of the fruits."""
    n = len(fs.P)
    if n == 0:
        return
    pv = fs.props
    keep = (1.0, float(pv["Mid Keep %"].v) / 100.0, float(pv["Far Keep %"].v) / 100.0)[lod]
    pri = rng.uniform(size=n)
    if keep <= 0:
        return
    shape = pv["Shape"].v
    S0, R0 = int(pv["Fruit Sides"].v), int(pv["Fruit Rings"].v)
    sides = max(3, (S0, int(round(S0 * 2 / 3)), S0 // 2)[lod])
    rings = max(2, (R0, int(round(R0 * 2 / 3)), R0 // 2)[lod])
    wk = float(pv["Width %"].v) / 100.0
    bend_k = float(pv["Bend"].v)
    flat = 0.45 if shape == "Flat Pod" else (0.82 if shape == "Drupe" else 1.0)
    t = np.linspace(0, 1, rings + 1)
    prof = fruit_profile(shape, t)
    ang = np.linspace(0, 2 * np.pi, sides + 1)
    for i in np.nonzero(pri < keep)[0]:
        a, sd, L = fs.A[i], fs.side[i], fs.length[i]
        sd2 = np.cross(a, sd)
        r = prof * L * wk * 0.5
        # Axis: along a, bowed towards sd (pods curve, mango drupes are kidney shaped)
        bow = bend_k * L * 0.25 * np.sin(np.pi * t)
        if shape == "Drupe":
            bow = bow + 0.08 * L * np.sin(np.pi * t)
        axis = fs.P[i][None, :] + a[None, :] * (t * L)[:, None] + sd[None, :] * bow[:, None]
        ring = (np.cos(ang)[None, :, None] * sd[None, None, :] * flat
                + np.sin(ang)[None, :, None] * sd2[None, None, :])
        pos = axis[:, None, :] + ring * r[:, None, None]
        nrm = _grid_normals(pos, np.repeat(sd[None, :], len(t), 0))
        outward = pos - axis[:, None, :]
        flip = np.sum(nrm * outward, axis=-1) < 0
        nrm[flip] *= -1
        nrm[0, :] = -a
        nrm[-1, :] = a
        uv = np.stack(np.broadcast_arrays((ang / (2 * np.pi))[None, :], (1.0 - t)[:, None]), -1)
        col = np.zeros(pos.shape[:2] + (4,))
        col[..., 1] = fs.phase[i]
        col[..., 2] = fs.bend[i]
        col[..., 3] = 1.0
        fb.add(pos.reshape(-1, 3), nrm.reshape(-1, 3), uv.reshape(-1, 2), col.reshape(-1, 4),
               _grid_faces(*pos.shape[:2]))
        stalk = float(np.linalg.norm(fs.P[i] - fs.stalk[i]))
        if lod < 2 and stalk > 0.01:
            d = unit(fs.P[i] - fs.stalk[i])
            rs = max(0.004, L * wk * 0.04)
            e1 = perp(d)
            e2 = np.cross(d, e1)
            a3 = np.arange(4) * 2 * np.pi / 3
            ring3 = np.cos(a3)[:, None] * e1 + np.sin(a3)[:, None] * e2
            sp = np.stack([fs.stalk[i] + ring3 * rs, fs.P[i] + ring3 * rs * 0.7], 0)        # (2, 4, 3)
            sc = np.zeros((2, 4, 4))
            sc[..., 1] = fs.phase[i]
            sc[..., 2] = fs.bend[i]
            sc[..., 3] = 1.0
            suv = np.stack(np.broadcast_arrays(np.linspace(0, 0.2, 4)[None, :],
                                               np.array([0.0, stalk / 2.4])[:, None]), -1)
            sb.add(sp.reshape(-1, 3), np.repeat(ring3[None], 2, 0).reshape(-1, 3), suv.reshape(-1, 2),
                   sc.reshape(-1, 4), _grid_faces(2, 4))


def _per_leaf(value, u):
    """A Leaf property per card: its parent curve evaluated at each card's position in the boundaries."""
    if value.curve is None:
        return np.full(len(u), float(value.v))
    return np.array([value.at(x) for x in u], np.float64)


def _swing(a, b, k, *vecs):
    """Rotate the rows of vecs by k x the rotation that turns unit rows a onto b (k scalar or per row)."""
    a = np.asarray(a, np.float64)
    b = unit(np.asarray(b, np.float64))
    ax = np.cross(a, b)
    s = np.linalg.norm(ax, axis=1)
    c = np.sum(a * b, axis=1)
    ang = np.arctan2(s, c) * np.broadcast_to(np.asarray(k, np.float64), s.shape)
    ax = np.where(s[:, None] > 1e-8, ax / np.maximum(s, 1e-12)[:, None], perp(a))
    return [unit(rotate(v, ax, ang)) for v in vecs]


def _cards(builder, ls, card_list, keep, scale_up, flat_bias, rng, center, segments=1):
    """Cards of one Leaf generator (vectorised): flat quads, or bent / folded / twisted leaf meshes."""
    n = len(ls.P)
    if n == 0 or not card_list:
        return
    weights = np.array([c["area"] for c in card_list], np.float64)
    weights /= weights.sum()
    pri = rng.uniform(size=n)
    choice = rng.choice(len(card_list), size=n, p=weights)
    rolls = rng.uniform(-np.pi, np.pi, n)
    tilts = rng.normal(0, 1, (n, 3))
    idx = np.nonzero(pri < keep)[0]
    if len(idx) == 0:
        return
    P, D, size, bend, phase = ls.P[idx], ls.D[idx], ls.size[idx], ls.bend[idx], ls.phase[idx]
    choice, rolls, tilts = choice[idx], rolls[idx], tilts[idx]
    pv = ls.props
    spread = float(pv["Spread"].v)
    orient = pv["Orientation"].v
    outward = P - center
    outward[:, 2] *= 0.3
    on = np.linalg.norm(outward, axis=1, keepdims=True)
    outward = np.where(on > 1e-6, outward / np.maximum(on, 1e-9), perp(D))
    if orient == "Herringbone":
        sgn = np.where(idx % 2 == 0, 1.0, -1.0)
        up = rotate(D, np.broadcast_to(Z, D.shape), sgn * (0.35 + 0.3 * spread) + tilts[:, 0] * 0.1)
        up = unit(up + Z * 0.1 + tilts * 0.08 * spread)
        side = np.cross(up, Z)
        bad = np.linalg.norm(side, axis=1) < 0.03
        side[bad] = perp(up[bad]) if bad.any() else side[bad]
        side = unit(side)
        roll = sgn * (0.35 + 0.25 * np.abs(rolls) / np.pi) + np.where(idx % 3 == 2, np.pi / 2, 0.0)
        side = rotate(side, up, roll)
    elif orient == "Upright":
        up = unit(Z + D * 0.3 + tilts * 0.15 * spread)
        side = rotate(perp(up), up, rolls)
    else:
        up = unit(D * (1 - spread * 0.6) + outward * 0.5 + Z * 0.3 + tilts * 0.35 * spread)
        side = rotate(perp(up), up, rolls)
    hang = float(pv["Hang"].v)
    if hang > 0:
        # Hanging cards: their tip swings down (the stem stays at the attachment point)
        up = unit(up * (1.0 - hang) - Z * (hang * 1.4) + outward * 0.15 * hang)
        side = unit(side - up * np.sum(side * up, axis=1, keepdims=True))
    face_n = unit(np.cross(side, up))
    flip = np.sum(face_n * (outward + Z * 0.5), axis=1) < 0
    face_n[flip] *= -1
    # Orientation relative to the parent and the sky (SpeedTree's Local Orientation): whole card frames
    # turn, so the texture stays upright on the card
    O, Dp, A_pt, U = ls.O[idx], ls.Dp[idx], ls.A[idx], ls.u[idx]
    align = float(pv["Align"].v)
    if align > 0:
        up, side, face_n = _swing(up, Dp, align, up, side, face_n)
    face_k = _per_leaf(pv["Face Out"], U)
    if np.any(face_k > 0):
        up, side, face_n = _swing(face_n, O, face_k, up, side, face_n)
    sky_k = _per_leaf(pv["Sky Influence"], U)
    if np.any(sky_k > 0):
        up, side, face_n = _swing(face_n, np.broadcast_to(Z, face_n.shape), sky_k, up, side, face_n)
    aspect = np.array([c["aspect"] for c in card_list])[choice]
    stem = np.array([c["stem"] for c in card_list])[choice]
    quads = np.array([c["quad"] for c in card_list], np.float64)[choice]          # (k, 4, 2)
    L = size * scale_up
    W = L * aspect
    k = len(idx)
    # Leaf meshes: rows along the card (curvature, twist), 2 or 3 columns across (fold)
    rows = max(1, int(segments))
    curv = float(pv["Curvature"].v)
    fold = float(pv["Fold"].v)
    twist = np.radians(float(pv["Card Twist"].v))
    if rows == 1 and not fold:
        curv = twist = 0.0
    fx = np.array([0.0, 1.0]) if not fold else np.array([0.0, 0.5, 1.0])
    fy = np.linspace(0, 1, rows + 1)
    # Centre line: from the stem, bending towards the face by curvature, in rows steps
    phi = curv * 1.2 * fy                                                       # (r,)
    seg_len = L[:, None] / rows                                                 # (k, 1)
    dirs = (up[:, None, :] * np.cos(phi)[None, :, None] + face_n[:, None, :] * np.sin(phi)[None, :, None])
    steps = np.concatenate([np.zeros((k, 1, 3)), (dirs[:, :-1] + dirs[:, 1:]) * 0.5 * seg_len[..., None]], 1)
    base = P - up * (L * 0.04)[:, None]
    centre = base[:, None, :] + np.cumsum(steps, axis=1)                         # (k, r+1, 3)
    nrm_rows = face_n[:, None, :] * np.cos(phi)[None, :, None] - up[:, None, :] * np.sin(phi)[None, :, None]
    side_rows = np.repeat(side[:, None, :], rows + 1, 1)
    if twist:
        ang = twist * fy
        axis = dirs
        c_, s_ = np.cos(ang)[None, :, None], np.sin(ang)[None, :, None]
        side_rows = (side_rows * c_ + np.cross(axis, side_rows) * s_
                     + axis * np.sum(axis * side_rows, -1, keepdims=True) * (1 - c_))
        nrm_rows = unit(np.cross(side_rows, dirs))
        nrm_rows[np.sum(nrm_rows * face_n[:, None, :], -1) < 0] *= -1
    # Across: x from the stem (-stem .. 1-stem of the width); fold lifts the halves along the normal
    xs = (fx[None, :] - stem[:, None]) * W[:, None]                             # (k, c)
    lift = fold * 0.45 * np.abs(xs)
    pos = (centre[:, :, None, :] + side_rows[:, :, None, :] * xs[:, None, :, None]
           + nrm_rows[:, :, None, :] * lift[:, None, :, None])                  # (k, r+1, c, 3)
    wrinkle = float(pv["Wrinkle"].v)
    if wrinkle > 0:
        # Bumps along the card normal; the stem stays put (random numbers drawn last: the card choices,
        # rolls and tilts above stay the same with or without wrinkles)
        bumps = rng.normal(0, 1, (len(ls.P),) + pos.shape[1:3])[idx]
        pos = pos + nrm_rows[:, :, None, :] * (bumps * fy[None, :, None] * wrinkle * L[:, None, None])[..., None]
    # Cards never dip into the ground (low drooping boughs): lift them to it
    low = pos[..., 2].reshape(k, -1).min(1)
    lift_up = np.where((low < 0.0) & (P[:, 2] > -0.05), -low, 0.0)
    pos[..., 2] += lift_up[:, None, None]
    # UVs: bilinear in the card's quad (base-left, base-right, tip-right, tip-left)
    q = np.stack([quads[..., 0], 1.0 - quads[..., 1]], -1)
    FX, FY = fx[None, None, :, None], fy[None, :, None, None]
    uv = ((1 - FY) * ((1 - FX) * q[:, None, None, 0] + FX * q[:, None, None, 1])
          + FY * ((1 - FX) * q[:, None, None, 3] + FX * q[:, None, None, 2]))
    radial = unit(pos - center)
    fn = np.broadcast_to(nrm_rows[:, :, None, :], pos.shape).copy()
    if fold:
        tilt = np.sign(xs)[:, None, :, None] * fold * 0.4
        fn = unit(fn - side_rows[:, :, None, :] * tilt)
    if wrinkle > 0 and rows > 1:
        geo = unit(np.cross(np.gradient(pos, axis=2), np.gradient(pos, axis=1)))
        geo[np.sum(geo * fn, -1) < 0] *= -1
        fn = geo
    # Leaf lighting (SpeedTree's Lighting group): unify, per-card puffiness, parent puffiness
    unify = float(pv["Unify"].v)
    if unify > 0:
        avg = unit(fn.reshape(k, -1, 3).mean(1))
        fn = unit(fn * (1 - unify) + avg[:, None, None, :] * unify)
    puff = float(pv["Puffiness"].v)
    if puff > 0:
        c_back = pos.reshape(k, -1, 3).mean(1) - face_n * (0.5 * L)[:, None]
        fn = unit(fn * (1 - puff) + unit(pos - c_back[:, None, None, :]) * puff)
    ppuff = float(pv["Parent Puffiness"].v)
    if ppuff > 0:
        away = unit(pos - A_pt[:, None, None, :])
        away[np.sum(away * fn, -1) < -0.95] = fn[np.sum(away * fn, -1) < -0.95]   # no flip through the card
        fn = unit(fn * (1 - ppuff) + away * ppuff)
    nrm = unit(fn * (1 - flat_bias) + radial * flat_bias)
    col = np.zeros(pos.shape[:3] + (4,))
    col[..., 0] = fy[None, :, None]
    col[..., 1] = phase[:, None, None]
    b2 = np.minimum(1.0, bend + 0.35)
    col[..., 2] = bend[:, None, None] + (b2 - bend)[:, None, None] * fy[None, :, None]
    col[..., 3] = 1.0
    per = (rows + 1) * len(fx)
    faces = (_grid_faces(rows + 1, len(fx))[None, :, :] + per * np.arange(k)[:, None, None]).reshape(-1, 3)
    builder.add(pos.reshape(-1, 3), nrm.reshape(-1, 3), uv.reshape(-1, 2), col.reshape(-1, 4), faces)


def _collision(skel, tv):
    """Convex octagonal prism around the lower first trunk (vehicles hit the trunk, not the crown)."""
    trunks = [n for n in skel.nodes if n.depth == 1 and n.skin != "Spine Only"]
    if tv["Collision"].v == "None" or not trunks:
        return None
    trunk = trunks[0]
    rad = trunk_radius(trunk, skel.sink)
    r = max(0.05, rad * float(tv["Collision Radius %"].v) / 100.0)
    z0 = -skel.sink
    top_z = float(trunk.points[:, 2].max())
    top = max(z0 + 0.5, min(top_z * 0.5, float(tv["Collision Height"].v)))
    frac = np.clip((top - z0) / max(trunk.length, 1e-3), 0, 1)
    c = trunk.at(frac * 0.5)[0]
    ang = np.arange(8) * np.pi / 4
    ring = np.column_stack([np.cos(ang), np.sin(ang)]) * r
    bottom = np.column_stack([ring + c[:2], np.full(8, z0)])
    upper = np.column_stack([ring + c[:2], np.full(8, top)])
    pos = np.vstack([bottom, upper])
    faces = []
    for i in range(8):
        j = (i + 1) % 8
        faces += [[i, j, 8 + j], [i, 8 + j, 8 + i]]
    for i in range(1, 7):
        faces += [[0, i + 1, i], [8, 8 + i, 8 + i + 1]]
    nrm = unit(pos - np.array([c[0], c[1], (z0 + top) / 2]))
    return MeshData("bark", pos.astype(np.float32), nrm.astype(np.float32), np.zeros((16, 2), np.float32),
                    np.zeros((16, 4), np.float32), np.array(faces, np.int32))


def _bark_collision(model, slots):
    """Every wood surface of the middle detail level as one collision mesh (concave: BeamNG collides
    vehicles with static triangles), for root tangles, logs and stumps vehicles have to climb over."""
    lod = model.lods[min(1, len(model.lods) - 1)][1] if model.lods else []
    wood = [m for m in lod if (slots.get(m.material) or {}).get("kind", "bark") == "bark"
            or (not slots and m.material == "bark")]
    if not wood:
        return None
    pos, nrm, faces, k = [], [], [], 0
    for m in wood:
        pos.append(m.positions)
        nrm.append(m.normals)
        faces.append(m.faces + k)
        k += len(m.positions)
    n = k
    return MeshData("bark", np.concatenate(pos).astype(np.float32), np.concatenate(nrm).astype(np.float32),
                    np.zeros((n, 2), np.float32), np.zeros((n, 4), np.float32),
                    np.concatenate(faces).astype(np.int32))


def trunk_radius(trunk, sink):
    """Radius at breast height (1.3 m above the ground), flare excluded as far as possible."""
    a = trunk.arc()
    s = np.clip((sink + 1.3) / max(a[-1], 1e-3), 0, 1)
    return float(trunk.at(s)[2])


def detail_sizes(height, scale=1.0):
    """Pixel sizes of the three LODs, like stock trees (20 m beech: 1250/750/350; 6 m bush: 150/75/40)."""
    big = float(np.clip(height * 60 * scale, 120, 1400 * max(scale, 1.0)))
    return [int(round(big, -1)), int(round(big * 0.55, -1)), int(round(max(big * 0.27, 40), -1))]


def build_model(doc, seed, cards_for=None):
    """TreeModel of one variant of a tree document."""
    from src.trees import materials as mats
    if cards_for is None:
        def cards_for(slot):
            return mats.cards_for(doc, slot)
    skel = grow(doc, seed)
    tv = skel.tree
    slots = doc.get("materials") or {}
    tops = [float(n.points[:, 2].max()) for n in skel.nodes] + \
        [float((ls.P[:, 2] + ls.size).max()) for ls in skel.leaves if len(ls.P)]
    H = max(tops) if tops else 1.0
    trunks = [n for n in skel.nodes if n.depth == 1]
    allp = [n.points for n in skel.nodes] + [ls.P for ls in skel.leaves if len(ls.P)]
    xy = np.concatenate(allp)[:, :2] if allp else np.zeros((1, 2))
    model = TreeModel(height=H, trunk_radius=trunk_radius(trunks[0], skel.sink) if trunks else 0.1,
                      crown_radius=float(np.linalg.norm(xy, axis=1).max()), counts=dict(skel.counts))
    model.skeleton = [(n.gid, n.points) for n in skel.nodes]
    model.nodes = [(n.key, n.gid, n.points, float(n.radii[0])) for n in skel.nodes if n.skin != "Spine Only"]
    from src.trees.skin import Surfaces, skin
    surfaces = Surfaces()
    aspects = {}
    model.leaf_points = {ls.gid: ls.P for ls in skel.leaves}
    model.leaf_points.update({fs.gid: fs.P for fs in skel.fruits})
    leaf_pts = np.concatenate([ls.P for ls in skel.leaves if len(ls.P)]) if any(len(ls.P) for ls in skel.leaves) \
        else None
    center = leaf_pts.mean(0) if leaf_pts is not None else np.array([0.0, 0.0, H * 0.6])
    center[:2] = 0.0 if leaf_pts is None else center[:2]
    mid_min, far_min = float(tv["Mid Min Radius"].v), float(tv["Far Min Radius"].v)
    # Child nodes leaving a skin that swells or creases around them
    from src.trees.skin import FORK_T
    for n in skel.nodes:
        if n.parent is None or n.t >= FORK_T or n.skin == "Spine Only" or n.parent.skin != "Tube":
            continue
        Sp = surfaces.of(n.parent)
        if Sp.wants_children:
            a_c = n.t * Sp.L
            th_c = Sp.angle_of(np.asarray(n.points[min(1, len(n.points) - 1)], np.float64), np.array(a_c))[0]
            Sp.add_child(a_c, float(th_c), float(n.radii[0]))
    for lod, size in enumerate(detail_sizes(H, float(tv["Detail Scale %"].v) / 100.0)):
        builders = {}

        def b(slot):
            slot = slot if slot in slots or not slots else "bark"
            if slot not in builders:
                builders[slot] = _Builder(slot)
            return builders[slot]
        for node in skel.nodes:
            if node.skin == "Spine Only" or not node.keep[lod]:
                continue
            r = node.radii[0]
            if node.depth > 1 and r < (node.lod["min_radius"], mid_min, far_min)[lod] and node.skin == "Tube":
                continue
            segs = node.lod["segments"][lod]
            if node.skin == "Frond":
                _frond(b(node.material), node, segs)
                continue
            sides = max(3, min(node.lod["sides"][lod], int(np.ceil(2 * np.pi * r / EDGE))))
            rings = 0
            if node.cap:
                rings = (node.cap[1], max(1, node.cap[1] - 1), 1 if node.cap[2] else 0)[lod]
            skin(b(node.material), node, surfaces, sides, segs, rings, weld_rows=(2, 1, 0)[lod], fine=lod == 0,
                 aspect=aspects.setdefault(node.material, mats.slot_aspect(slots.get(node.material) or
                                                                          slots.get("bark") or {})))
        for ls in skel.leaves:
            pv = ls.props
            keep = (1.0, float(pv["Mid Keep %"].v) / 100.0, float(pv["Far Keep %"].v) / 100.0)[lod]
            if keep <= 0:
                continue
            slot = pv["Material"].v or "leaves"
            if lod == 2 and pv["Far Material"].v and pv["Far Material"].v in slots:
                slot = pv["Far Material"].v
            if slots and slot not in slots:
                continue
            grow_k = min(2.2, (1.0 / keep) ** 0.5) if pv["Grow Scale"].v else 1.0
            bias = min(1.0, float(pv["Normal Bend"].v) + (0.0 if lod == 0 else 0.15))
            rng = np.random.default_rng([int(seed) & 0x7FFFFFFF, 7919, ls.seed & 0x7FFFFFFF])
            # Same random choices on every level (the far level keeps a subset of the near cards)
            segs = int(pv["Card Segments"].v)
            segs = (segs, max(1, segs // 2), 1)[lod]
            _cards(b(slot), ls, cards_for(slot), keep, grow_k, bias, rng, center, segs)
        for fs in skel.fruits:
            fslot = fs.props["Material"].v or "fruit"
            sslot = fs.props["Stalk Material"].v or "bark"
            rng = np.random.default_rng([int(seed) & 0x7FFFFFFF, 104729, fs.seed & 0x7FFFFFFF])
            _fruits(b(fslot), b(sslot), fs, lod, rng)
        model.lods.append((size, [m for m in (bb.mesh() for bb in builders.values()) if m is not None]))
    model.collision = _bark_collision(model, slots) if tv["Collision"].v == "Bark Mesh" else _collision(skel, tv)
    return model

