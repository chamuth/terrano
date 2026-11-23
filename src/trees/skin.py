"""
Bark skins of branch nodes: grown, not floating cylinders.

    Surface      a node's skin as a function of (arc length, angle): its spine and parallel-transport
                 frames, radius (taper, flare, squash) and displacement:
                   lobes        ridges around the skin (fluted trunks), depth along the node by a profile
                                curve, spiralling with Lobe Twist
                   buttress     the root flare gathered into N buttresses
                   roughness    irregular bumps and hollows (a few periodic waves per node)
                   burls        gaussian swellings at random spots
    skin()       meshes a node:
                   weld         "Fused" nodes start on their parent's surface (each column of the skin
                                begins where it leaves the parent, found by intersecting the parent's
                                displaced surface) and flare into it with a collar; the first ring is snapped
                                onto the parent's surface, so branch and parent meet without a gap or a
                                hidden stump. Nodes at their parent's tip (forks) and "Floating" ones start
                                at the parent's axis as before.
                   tip          a dome when a Cap generator closes the node, else a short cone to a point
                   UVs          u around: `Tile Width` repeats at the node's girth (at least one); v along:
                                each repeat keeps the texture's `Tile Aspect`, so bark has the same shape on
                                thick and thin nodes; a random offset per node; `UV Twist` spirals it
                   normals      from the displaced grid (lobes and burls catch the light)
"""
import math

import numpy as np

from src.trees import curves
from src.trees.grow import perp, unit

FORK_T = 0.985          # nodes placed this close to their parent's tip are forks: no trimming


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


class Surface:
    """The skin of a node as a function of (arc, angle)."""

    def __init__(self, node):
        self.node = node
        pts = np.asarray(node.points, np.float64)
        seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
        self.arc = np.concatenate([[0.0], np.cumsum(seg)])
        self.L = max(float(self.arc[-1]), 1e-6)
        self.pts = pts
        self.T, self.N, self.B = _frames(pts)
        self.radii = np.asarray(node.radii, np.float64)
        self.squash = float(node.squash)
        rng = np.random.default_rng([int(node.dseed) & 0x7FFFFFFF, 31337])
        sh = node.shape or {}

        def val(k, d=0.0):
            v = sh.get(k)
            return d if v is None else v
        self.lobes = int(getattr(val("Lobes"), "v", 0) or 0)
        lv = val("Lobe Depth")
        self.lobe_depth = float(getattr(lv, "v", 0.0) or 0.0) if self.lobes else 0.0
        self.lobe_curve = getattr(lv, "curve", None)
        self.lobe_twist = math.radians(float(getattr(val("Lobe Twist"), "v", 0.0) or 0.0))
        self.lobe_phase = rng.uniform(0, 2 * np.pi)
        self.buttress = int(getattr(val("Buttress"), "v", 0) or 0)
        self.buttress_depth = float(getattr(val("Buttress Depth"), "v", 0.0) or 0.0)
        self.buttress_phase = rng.uniform(0, 2 * np.pi)
        flare, flare_h, ground = node.flare if node.flare else (0.0, 1.0, 0.0)
        self.flare, self.flare_h, self.ground = float(flare), max(float(flare_h), 0.02), float(ground)
        self.rough = float(getattr(val("Roughness"), "v", 0.0) or 0.0)
        scale = max(float(getattr(val("Roughness Scale"), "v", 0.5) or 0.5), 0.02)
        r_mean = float(np.mean(self.radii))
        # Roughness: a few waves periodic around the skin; their size follows Roughness Scale
        self.waves = []
        if self.rough > 0:
            m_max = max(1, int(round(2 * np.pi * r_mean / scale)))
            for _ in range(5):
                m = int(rng.integers(1, m_max + 2))
                q = 2 * np.pi / scale * rng.uniform(0.5, 1.4)
                self.waves.append((m, q, rng.uniform(0, 2 * np.pi), rng.uniform(0.5, 1.0)))
            self.wave_norm = math.sqrt(sum(a * a for *_x, a in self.waves) / 2.0)
        self.burls = []
        burls = float(getattr(val("Burls"), "v", 0.0) or 0.0)
        if burls > 0:
            n = int(rng.poisson(burls * self.L))
            size = float(getattr(val("Burl Size"), "v", 1.0) or 1.0)
            height = float(getattr(val("Burl Height"), "v", 0.25) or 0.0)
            for _ in range(n):
                self.burls.append((rng.uniform(0.05, 0.95) * self.L, rng.uniform(0, 2 * np.pi),
                                   size * rng.uniform(0.6, 1.4), height * rng.uniform(0.5, 1.2)))
        # Buttress shape: Pinch narrows the ridges; Jitter gives each buttress its own angle, size and reach
        # (drawn after everything above, and only when used, so other shapes keep their random numbers)
        self.buttress_pinch = float(getattr(val("Buttress Pinch"), "v", 3.0) or 3.0)
        jit = float(getattr(val("Buttress Jitter"), "v", 0.0) or 0.0)
        nb = self.buttress
        self.buttress_lobes = None
        if nb and jit > 0:
            slot = 2 * np.pi / nb
            self.buttress_lobes = [(-self.buttress_phase / nb + slot * i + jit * slot * rng.uniform(-0.45, 0.45),
                                    1.0 + jit * rng.uniform(-0.6, 0.4), 1.0 + jit * rng.uniform(-0.5, 0.8))
                                   for i in range(nb)]
        self.r_ref = float(np.interp(0.3 * self.L, self.arc, self.radii))
        self.r_ref = max(min(self.r_ref, float(self.radii.max())), 1e-3)
        # Bark relief: ridges, gnarls, fork swells and wrinkles (own random stream: older shapes keep theirs)
        rr = np.random.default_rng([int(node.dseed) & 0x7FFFFFFF, 4099])
        self.ridges = float(getattr(val("Ridges"), "v", 0.0) or 0.0)
        tw = math.radians(float(getattr(val("Ridge Twist"), "v", 0.0) or 0.0))
        # Equal spiral angle on thick and thin wood: the twist per metre grows as the radius shrinks
        self.twist = tw * float(np.clip(0.3 / self.r_ref, 0.25, 6.0))
        self.wander = float(getattr(val("Ridge Wander"), "v", 0.35) or 0.0)
        self.n_ridges = 0
        if self.ridges > 0:
            spacing = max(float(getattr(val("Ridge Spacing"), "v", 0.12) or 0.12), 0.01)
            self.n_ridges = int(max(3, round(2 * np.pi * self.r_ref / spacing)))
            cell = max(spacing * 4.0, self.r_ref * 1.5)
            self._warp = _Noise2(rr, max(3, self.n_ridges // 2), self.L, cell)
            self._depth = _Noise2(rr, max(3, self.n_ridges // 3), self.L, cell * 1.5)
        self.gnarl = float(getattr(val("Gnarl"), "v", 0.0) or 0.0)
        self.gnarl_cells = 0
        if self.gnarl > 0:
            gs = max(float(getattr(val("Gnarl Scale"), "v", 0.6) or 0.6), 0.02)
            self.gnarl_cells = int(max(3, round(2 * np.pi * self.r_ref / gs)))
            self._g1 = _Noise2(rr, self.gnarl_cells, self.L, gs)
            self._g2 = _Noise2(rr, self.gnarl_cells * 2, self.L, gs * 0.5)
        self.fork_swell = float(getattr(val("Fork Swell"), "v", 0.0) or 0.0)
        self.wrinkles = float(getattr(val("Wrinkles"), "v", 0.0) or 0.0)
        self.children = []                  # [(arc, angle, radius)] of child nodes leaving this skin

    # -- spine --
    def sample(self, a):
        """(points, T, N, B, radius) at arcs `a` (any shape)."""
        a = np.clip(np.asarray(a, np.float64), 0.0, self.L)
        shp = a.shape
        flat = a.ravel()

        def lerp(arr):
            return np.stack([np.interp(flat, self.arc, arr[:, c]) for c in range(3)], -1)
        P = lerp(self.pts)
        T = unit(lerp(self.T))
        N = lerp(self.N)
        N = unit(N - T * np.sum(N * T, axis=-1, keepdims=True))
        B = np.cross(T, N)
        r = np.interp(flat, self.arc, self.radii)
        return (P.reshape(shp + (3,)), T.reshape(shp + (3,)), N.reshape(shp + (3,)), B.reshape(shp + (3,)),
                r.reshape(shp))

    @property
    def wants_children(self):
        return self.fork_swell > 0 or self.wrinkles > 0

    def add_child(self, a, th, rc):
        self.children.append((float(a), float(th), float(max(rc, 1e-3))))

    def _relief(self, a, th, sides=None, fine=True):
        """Bark relief (relative radius change): spiral ridges with furrows, gnarls, swells and wrinkles
        around child nodes. `sides`: the mesh's sides, to fade out what it is too coarse to draw (None = all)."""
        d = np.zeros(a.shape)
        if self.n_ridges or self.gnarl_cells:
            ths = th - self.twist * a                  # spiral grain
        if self.n_ridges:
            k = 1.0 if sides is None else float(np.clip((sides / self.n_ridges - 1.5) / 1.0, 0.0, 1.0))
            if k > 0:
                n = self.n_ridges
                phase = n * ths + self.wander * 2.2 * self._warp(a, ths)
                fur = (0.5 - 0.5 * np.cos(phase)) ** 4             # narrow furrows between broad plates
                m = 70.0 / 256.0                                    # mean of sin^8
                depth = np.clip(1.0 + self.wander * 0.9 * self._depth(a, ths), 0.15, 1.8)
                d = d + k * self.ridges * depth * (m - fur) / (1.0 - m)
        if self.gnarl_cells:
            k = 1.0 if sides is None else float(np.clip((sides / self.gnarl_cells - 1.5) / 1.5, 0.0, 1.0))
            if k > 0:
                g = self._g1(a, ths)
                if sides is None or sides >= 3 * self.gnarl_cells:
                    g = g + 0.45 * self._g2(a, ths)
                d = d + k * self.gnarl * g
        if self.children:
            r = np.interp(np.clip(a, 0, self.L), self.arc, self.radii)
            for ca, cth, rc in self.children:
                da = a - ca
                if not np.any(np.abs(da) < 5.0 * rc):
                    continue
                ds = r * np.angle(np.exp(1j * (th - cth)))          # around, in metres
                if self.fork_swell > 0:
                    # The wood swells towards the child, reaching further below it (the collar) than above
                    sw = np.exp(-(da / (2.4 * rc)) ** 2 * np.where(da < 0, 0.6, 1.0) - (ds / (1.5 * rc)) ** 2)
                    d = d + self.fork_swell * (rc / np.maximum(r, 1e-4)) * sw
                if self.wrinkles > 0 and fine:
                    # Creases in rings around the base, strongest just above it (the branch bark ridge)
                    dist = np.sqrt(da * da + ds * ds)
                    win = np.exp(-((dist - 1.6 * rc) / (1.4 * rc)) ** 2) * (0.55 + 0.45 * np.tanh(da / rc))
                    d = d + self.wrinkles * win * np.cos(2 * np.pi * dist / (0.55 * rc))
        return d

    # -- displacement --
    def displacement(self, a, th, sides=None, fine=True):
        """Relative radius change at arcs a and angles th (broadcast)."""
        a, th = np.broadcast_arrays(np.asarray(a, np.float64), np.asarray(th, np.float64))
        d = self._relief(a, th, sides, fine)
        s = a / self.L
        if self.lobes and self.lobe_depth:
            k = curves.evaluate(self.lobe_curve, s) if self.lobe_curve is not None else 1.0
            d = d + self.lobe_depth * k * np.cos(self.lobes * (th - self.lobe_twist * a) + self.lobe_phase)
        if self.buttress and self.flare > 0 and self.buttress_depth > 0:
            h = np.clip(a - self.ground, 0, None)
            if self.buttress_lobes is None:
                F = self.flare * np.exp(-h / self.flare_h)
                frac = F / (1.0 + F)                     # share of the radius that is flare
                ridge = (0.5 + 0.5 * np.cos(self.buttress * th + self.buttress_phase)) ** self.buttress_pinch
                d = d + frac * self.buttress_depth * (ridge * 2.2 - 0.7)
            else:
                # Each buttress a single ridge in its own window (with no jitter the windows add up to the
                # regular ridges above), with its own size and reach up the trunk
                F0 = self.flare * np.exp(-h / self.flare_h)
                acc = np.zeros(np.broadcast(a, th).shape)
                for centre, size, reach in self.buttress_lobes:
                    dth = np.angle(np.exp(1j * (th - centre)))
                    x = np.clip(self.buttress * dth, -np.pi, np.pi)
                    F = self.flare * np.exp(-h / (self.flare_h * reach))
                    acc = acc + (F / (1.0 + F)) * size * (0.5 + 0.5 * np.cos(x)) ** self.buttress_pinch
                frac0 = F0 / (1.0 + F0)
                d = d + self.buttress_depth * (np.minimum(acc, 1.5 * frac0 + 1e-9) * 2.2 - 0.7 * frac0)
        if self.waves:
            w = np.zeros(a.shape)
            for m, q, ph, amp in self.waves:
                w = w + amp * np.sin(m * th + q * a + ph)
            d = d + self.rough * w / self.wave_norm * 0.5
        if self.burls:
            r = np.interp(a, self.arc, self.radii)
            for ba, bth, size, height in self.burls:
                dth = np.angle(np.exp(1j * (th - bth)))
                w = size * r
                d = d + height * np.exp(-((a - ba) ** 2 + (r * dth) ** 2) / np.maximum(w * w, 1e-9))
        return np.maximum(d, -0.7)

    def radius(self, a, th, sides=None, fine=True):
        r = np.interp(np.clip(a, 0, self.L), self.arc, self.radii)
        return r * (1.0 + self.displacement(a, th, sides, fine))

    def angle_of(self, x, a):
        """Angle of world points x around the spine at arcs a, and their radial vectors."""
        P, T, N, B, _r = self.sample(a)
        rel = x - P
        radial = rel - T * np.sum(rel * T, axis=-1, keepdims=True)
        return np.arctan2(np.sum(radial * B, -1), np.sum(radial * N, -1)), radial, P

    def snap(self, x, a):
        """Points x moved radially onto this surface (at arcs a)."""
        th, radial, P = self.angle_of(x, a)
        R = self.radius(a, th)
        _P, T, N, B, _r = self.sample(a)
        dirs = N * np.cos(th)[..., None] * self.squash + B * np.sin(th)[..., None]
        return P + dirs * R[..., None]


class _Noise2:
    """Smooth value noise in [-1, 1] over (arc, angle): periodic around (`around` cells), `cell` m along."""

    def __init__(self, rng, around, L, cell):
        self.nu = int(max(2, around))
        self.cell = float(cell)
        self.nv = int(L / self.cell) + 3
        self.g = rng.uniform(-1.0, 1.0, (self.nv, self.nu))

    def __call__(self, a, th):
        x = np.mod(th / (2 * np.pi), 1.0) * self.nu
        y = np.clip(np.asarray(a, np.float64) / self.cell, 0, self.nv - 1.001)
        i0 = np.floor(x).astype(np.intp)
        j0 = np.floor(y).astype(np.intp)
        fx, fy = x - i0, y - j0
        fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
        i0 %= self.nu
        i1 = (i0 + 1) % self.nu
        g = self.g
        top = g[j0, i0] * (1 - fx) + g[j0, i1] * fx
        bot = g[j0 + 1, i0] * (1 - fx) + g[j0 + 1, i1] * fx
        return (top * (1 - fy) + bot * fy) * 1.6


class Surfaces(dict):
    """Surface per node, built on demand."""

    def of(self, node):
        s = self.get(id(node))
        if s is None:
            s = self[id(node)] = Surface(node)
        return s


def _exits(S, Sp, t, th, spread):
    """Arc along the child where each skin column leaves the parent's surface."""
    a_p = t * Sp.L
    Pa, Ta, _Na, _Ba, rpa = Sp.sample(np.array(a_p))
    P0 = S.pts[0]
    r0 = S.radii[0]
    reach = min(S.L * 0.5, 2.5 * rpa + r0)
    Pc, _T, _N, _B, _r = S.sample(np.array(reach))
    Tc = unit(Pc - P0)
    dperp = Tc - Ta * np.dot(Tc, Ta)
    aa = float(np.dot(dperp, dperp))
    if aa < 0.02:                                       # nearly along the parent: nothing to trim
        return np.zeros(len(th))
    dirs0 = S.N[0][None, :] * np.cos(th)[:, None] * S.squash + S.B[0][None, :] * np.sin(th)[:, None]
    b = P0[None, :] + dirs0 * (r0 * (1.0 + np.broadcast_to(spread, th.shape)))[:, None]

    def solve(R):
        u = b - Pa
        up = u - Ta[None, :] * (u @ Ta)[:, None]
        bb = 2.0 * (up @ dperp)
        cc = np.sum(up * up, -1) - R * R
        disc = bb * bb - 4 * aa * cc
        t = np.maximum((-bb + np.sqrt(np.maximum(disc, 0.0))) / (2 * aa), 0.0)
        ok = disc >= 0
        if ok.any() and not ok.all():
            # Columns whose line misses the parent: take their neighbours' exits (no fold in the skin)
            idx = np.arange(len(t))
            t = np.interp(idx, idx[ok], t[ok], period=len(t))
        return t
    t1 = solve(np.full(len(th), rpa))
    x = b + Tc[None, :] * t1[:, None]
    off = (x - Pa) @ Ta
    th_p, _rad, _p = Sp.angle_of(x, a_p + off)
    t2 = solve(Sp.radius(a_p + off, th_p))
    return np.clip(t2, 0.0, 0.6 * S.L)


def _rows(S, e_max, segments, fine=True):
    """Fractions (0..1) of the span beyond the parent where rings go: evenly by length, plus where the
    radius changes fast (flares, buttresses, collars), so detail is spent where the shape is."""
    a = np.linspace(e_max, S.L, 64)
    r = np.interp(a, S.arc, S.radii)
    dr = np.abs(np.gradient(r, a)) / max(float(np.mean(r)), 1e-4)
    # Curvature: turning of the spine per metre (curls, kinks)
    T = np.stack([np.interp(a, S.arc, S.T[:, c]) for c in range(3)], -1)
    T /= np.maximum(np.linalg.norm(T, axis=1, keepdims=True), 1e-9)
    turn = np.arccos(np.clip(np.sum(T[1:] * T[:-1], 1), -1, 1)) / np.maximum(np.diff(a), 1e-9)
    turn = np.concatenate([turn[:1], turn])
    w = 1.0 + 0.6 * np.minimum(dr * (S.L - e_max), 12.0) + 0.5 * np.minimum(turn * (S.L - e_max) / np.pi, 12.0)
    if fine and (S.wrinkles > 0 or S.fork_swell > 0):
        # Rings where child nodes leave (the swell and the creases around them need them)
        for ca, _cth, rc in S.children:
            w = w + (8.0 if S.wrinkles > 0 else 2.0) * np.exp(-((a - ca) / (2.5 * rc)) ** 2)
    cdf = np.concatenate([[0.0], np.cumsum((w[1:] + w[:-1]) * 0.5 * np.diff(a))])
    cdf /= max(cdf[-1], 1e-9)
    q = np.linspace(0, 1, max(1, segments) + 1)
    return (np.interp(q, cdf, a) - e_max) / max(S.L - e_max, 1e-9)


def skin(builder, node, surfaces, sides, segments, cap_rings=0, weld_rows=2, aspect=4.0, fine=True):
    """Mesh one node's skin into builder (see the module docstring); `aspect` = the bark texture's
    height / width, used when the node's Tile Aspect is 0."""
    S = surfaces.of(node)
    L = S.L
    sides = max(3, int(sides))
    th = 2 * np.pi * np.arange(sides) / sides
    weld = (tuple(node.weld) + (0.0, 0.0))[:5] if node.weld else ("Floating", 0.0, 0.0, 0.0, 0.0)
    mode, weld_len, spread, upper, lower = weld
    fused = mode == "Fused" and node.parent is not None
    r0 = float(S.radii[0])
    e = np.zeros(sides)
    if fused and node.t < FORK_T:
        e = _exits(S, surfaces.of(node.parent), node.t, th, spread)
    elif not fused:
        spread = 0.0
    weld_m = max(weld_len * r0, 1e-4)
    # Rows along the node: the collar first (denser), then evenly to the tip
    span = max(L - float(e.max()), 1e-4)
    if sides <= 3:
        weld_rows = 0                   # twigs: trimmed and snapped, but no collar rows
    z = float(np.clip(weld_m / span, 0.02, 0.35)) if (np.max(spread) > 0 and weld_rows) else 0.0
    head = [0.0, z * 0.35, z][:weld_rows + 1] if z else [0.0]
    start = head[-1]
    body = _rows(S, float(e.max()), segments, fine)
    u = np.array(head + list(start + (1 - start) * body[1:]))
    A = e[None, :] + (L - e[None, :]) * u[:, None]                      # (rows, sides)
    P, T, N, B, _r = S.sample(A)
    if node.parent is None and S.flare > 0:
        # A trunk's root plate lies flat on the ground even when the trunk leans: within the flare the
        # rings turn level (their plane towards horizontal)
        h = np.clip(A - S.ground, 0, None)
        w = np.exp(-h / (1.5 * S.flare_h))[..., None]
        Tl = T * (1 - w) + np.array([0.0, 0.0, 1.0]) * w
        Tl /= np.maximum(np.linalg.norm(Tl, axis=-1, keepdims=True), 1e-9)
        N = N - Tl * np.sum(N * Tl, -1, keepdims=True)
        N /= np.maximum(np.linalg.norm(N, axis=-1, keepdims=True), 1e-9)
        B = np.cross(Tl, N)
    dirs = N * np.cos(th)[None, :, None] * S.squash + B * np.sin(th)[None, :, None]
    R = S.radius(A, th[None, :], sides, fine)
    if np.max(spread) > 0:
        R = R * (1.0 + spread * np.exp(-(A - e[None, :]) / weld_m))
    pos = P + dirs * R[..., None]
    if fused and node.t < FORK_T:
        Sp = surfaces.of(node.parent)
        a_p = node.t * Sp.L
        Pa, Ta, _n, _b, _rr = Sp.sample(np.array(a_p))
        off = (pos[0] - Pa) @ Ta
        pos[0] = Sp.snap(pos[0], np.clip(a_p + off, 0, Sp.L)) - dirs[0] * 0.002 * r0
        if upper > 0 or lower > 0:
            # SpeedTree's weld outline: columns facing the parent's tip are pushed up along it by
            # Upper x R x w^2, those facing its base down by Lower x R x w^2 (R = the weld radius,
            # w = how squarely the column faces that way), then put back on the parent's surface
            weld_r = (1.0 + spread) * r0
            w = dirs[0] @ Ta
            shift = (upper * np.clip(w, 0, 1) ** 2 - lower * np.clip(-w, 0, 1) ** 2) * weld_r
            moved = pos[0] + Ta[None, :] * shift[:, None]
            off2 = (moved - Pa) @ Ta
            pos[0] = Sp.snap(moved, np.clip(a_p + off2, 0, Sp.L)) - dirs[0] * 0.002 * r0
        if len(head) >= 3:
            # The first collar ring between the snapped base and the next ring: no fold over a rough parent
            pos[1] = pos[0] * 0.55 + pos[2] * 0.45
    # Tip: a dome (Cap) or a short cone to a point
    tipP, tipT = P[-1, 0], T[-1, 0]
    r_end = float(np.mean(R[-1]))
    if cap_rings and node.cap:
        a = np.arange(1, cap_rings + 1) / cap_rings * (np.pi / 2)
        extra = np.stack([P[-1] + tipT[None, :] * (r_end * node.cap[0] * np.sin(ang)) + (pos[-1] - P[-1]) * np.cos(ang)
                          for ang in a], 0)
        extra_arc = L + r_end * node.cap[0] * np.sin(a)
    elif sides > 3 and r_end > 0.006:
        extra = np.repeat((tipP + tipT * r_end * 0.6)[None, None, :], sides, axis=1)
        extra_arc = np.array([L + r_end * 0.6])
    else:                               # thin tips stay open (invisible, saves triangles)
        extra = np.zeros((0, sides, 3))
        extra_arc = np.zeros(0)
    grid = np.concatenate([pos, extra], 0)                              # (rows, sides, 3)
    A_all = np.concatenate([A, np.repeat(extra_arc[:, None], sides, axis=1)], 0)
    # Normals from the displaced grid (periodic around), outward
    dr = np.gradient(grid, axis=0)
    dc = np.roll(grid, -1, axis=1) - np.roll(grid, 1, axis=1)
    nrm = np.cross(dc, dr)
    axis_pts = np.concatenate([P, np.repeat(tipP[None, None, :], len(extra), 0) * np.ones((1, sides, 1))], 0)
    out = grid - axis_pts
    nl = np.linalg.norm(nrm, axis=-1, keepdims=True)
    nrm = np.where(nl > 1e-12, nrm / np.maximum(nl, 1e-12), 0.0)
    flip = np.sum(nrm * out, axis=-1) < 0
    nrm[flip] *= -1
    bad = nl[..., 0] <= 1e-12
    nrm[bad] = tipT
    if len(extra) and not (cap_rings and node.cap):
        nrm[-1] = unit(nrm[-1] + tipT[None, :] * 2.0)
    # UVs: Tile Width repeats around, Tile Aspect along, a random offset per node, UV Twist
    uvp = node.uvp or {"tile_w": 1.2, "aspect": 0.0, "twist": 0.0, "random": True}
    rep = max(1, int(round(2 * np.pi * S.r_ref / max(uvp["tile_w"], 1e-3))))
    tile_h = 2 * np.pi * S.r_ref / rep * (uvp["aspect"] if uvp.get("aspect", 0) > 0 else aspect)
    rng = np.random.default_rng([int(node.dseed) & 0x7FFFFFFF, 271828])
    u_off, v_off = (rng.uniform(0, 1), rng.uniform(0, 1)) if uvp.get("random", True) else (0.0, 0.0)
    twist = math.radians(uvp.get("twist", 0.0)) / (2 * np.pi) * rep
    cols = np.arange(sides + 1)
    U = cols[None, :] / sides * rep + u_off + twist * np.concatenate([A_all, A_all[:, :1]], 1)
    Vv = np.concatenate([A_all, A_all[:, :1]], 1) / tile_h + v_off
    # Close the seam: an extra column repeating the first with u + rep
    grid = np.concatenate([grid, grid[:, :1]], 1)
    nrm = np.concatenate([nrm, nrm[:, :1]], 1)
    bend = node.bend0 + (node.bend1 - node.bend0) * np.clip(np.concatenate([A_all, A_all[:, :1]], 1) / L, 0, 1)
    col = np.zeros(grid.shape[:2] + (4,))
    col[..., 1] = node.phase
    col[..., 2] = bend
    col[..., 3] = 1.0
    from src.trees.mesh import _grid_faces
    builder.add(grid.reshape(-1, 3), nrm.reshape(-1, 3), np.stack([U, Vv], -1).reshape(-1, 2), col.reshape(-1, 4),
                _grid_faces(*grid.shape[:2]))
