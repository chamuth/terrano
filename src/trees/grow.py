"""
Grow a tree document's skeleton: every generator, parents first, places nodes on each node of its
parent (generation Mode, boundaries, azimuth, knockout, pruning), then shapes each node's spine
(start angle, gravity, rise, noise, curl, jink, forces, ground hugging, shape-control envelope, breaks)
and its radii (radius, % of parent, length compensation, taper, flare), then applies hand edits.

Every node has a stable `key` (its path of generator id : placement index, see graph.node_edit). A node
deleted by hand stays in the skeleton as `hidden` (with its subtree), so it keeps drawing its random
numbers and deleting it never reshuffles anything else; hidden nodes are neither meshed nor counted.

Random numbers: every generator draws from its own stream seeded by (variant seed, generator seed),
always in the same order whether a node is kept or not, so adding, removing or editing a generator never
reshuffles the others, and knocking out a node never moves its siblings.
"""
from dataclasses import dataclass, field

import numpy as np

from src.trees import curves, graph

Z = np.array([0.0, 0.0, 1.0])
X = np.array([1.0, 0.0, 0.0])
GOLDEN = np.radians(137.5)
PROPORTIONAL_FULL = 0.6       # Proportional: full Count on parents at least this share of the longest
STEP = 0.7                      # nominal spine step (m); shaping strengths are per step of this length
MIN_STEPS = 6                   # short nodes (palm fronds, twigs) still bend smoothly


def unit(v):
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-9)


def rotate(v, axis, angle):
    """Rodrigues rotation (rows of v around rows of axis, or one axis)."""
    axis = unit(axis)
    c, s = np.cos(angle), np.sin(angle)
    if np.ndim(v) == 1:
        return v * c + np.cross(axis, v) * s + axis * np.dot(axis, v) * (1 - c)
    c = np.asarray(c)[..., None] if np.ndim(c) else c
    s = np.asarray(s)[..., None] if np.ndim(s) else s
    return v * c + np.cross(axis, v) * s + axis * np.sum(axis * v, axis=-1, keepdims=True) * (1 - c)


def perp(d):
    """A unit vector perpendicular to d (rows)."""
    d = np.asarray(d, np.float64)
    if d.ndim == 1:
        ref = Z if abs(d[2]) < 0.9 else X
        return unit(np.cross(d, ref))
    ref = np.where(np.abs(d[:, 2:3]) < 0.9, Z, X)
    return unit(np.cross(d, ref))


@dataclass
class Node:
    gid: str
    points: np.ndarray                  # (n, 3)
    radii: np.ndarray                   # (n,)
    depth: int                          # generator depth: 1 for the Tree's children
    phase: float = 0.0                  # wind phase (green)
    bend0: float = 0.0                  # wind bending weight at the base (blue) ...
    bend1: float = 0.0                  # ... and at the tip
    parent: "Node" = None
    t: float = 0.0                      # position on the parent (arc fraction)
    skin: str = "Tube"
    material: str = "bark"
    squash: float = 1.0
    cap: tuple = None                   # (length x radius, rings, far) when a Cap generator closes it
    frond: tuple = None                 # (width Value, fold deg)
    lod: dict = field(default_factory=dict)   # sides/segments per level, min radius
    keep: tuple = (True, True, True)    # skinned at near / middle / far detail
    broken: bool = False
    key: str = ""                       # stable path "gid:index/gid:index" (hand edits)
    hidden: bool = False                # deleted by hand (kept for random-number stability)
    weld: tuple = None                  # (mode, length x radius, spread x radius)
    shape: dict = None                  # displacement settings (skin.py)
    uvp: dict = None                    # texture settings (skin.py)
    dseed: int = 0                      # seed of this node's displacement and texture offsets
    flare: tuple = (0.0, 1.0, 0.0)      # (flare, flare height, arc of the ground) for buttresses
    _arc: np.ndarray = None

    def arc(self):
        if self._arc is None:
            seg = np.linalg.norm(np.diff(self.points, axis=0), axis=1)
            self._arc = np.concatenate([[0.0], np.cumsum(seg)])
        return self._arc

    @property
    def length(self):
        return float(self.arc()[-1])

    def at(self, s):
        """(point, direction, radius, bend weight) at arc fraction s."""
        a = self.arc()
        L = max(a[-1], 1e-6)
        x = float(np.clip(s, 0, 1)) * L
        i = int(np.clip(np.searchsorted(a, x) - 1, 0, len(a) - 2))
        f = (x - a[i]) / max(a[i + 1] - a[i], 1e-9)
        p = self.points[i] * (1 - f) + self.points[i + 1] * f
        d = unit(self.points[i + 1] - self.points[i])
        r = self.radii[i] * (1 - f) + self.radii[i + 1] * f
        return p, d, r, self.bend0 + (self.bend1 - self.bend0) * float(np.clip(s, 0, 1))


@dataclass
class LeafSet:
    gid: str
    P: np.ndarray                       # (n, 3) attachment points
    D: np.ndarray                       # (n, 3) directions
    size: np.ndarray                    # (n,) card length (m)
    bend: np.ndarray                    # (n,) wind bending weight
    phase: np.ndarray                   # (n,) wind phase
    props: dict = None                  # resolved Leaf properties
    seed: int = 0                       # the generator's seed (card choices)
    O: np.ndarray = None                # (n, 3) outward from the parent branch at the attachment
    Dp: np.ndarray = None               # (n, 3) parent branch direction at the attachment
    A: np.ndarray = None                # (n, 3) puffiness anchor on the parent (Puff Anchor)
    u: np.ndarray = None                # (n,) position within the generator's boundaries (parent curves)


@dataclass
class FruitSet:
    gid: str
    stalk: np.ndarray                   # (n, 3) where each stalk leaves the parent
    P: np.ndarray                       # (n, 3) fruit tops (stalk ends)
    A: np.ndarray                       # (n, 3) fruit axes (top to bottom)
    length: np.ndarray                  # (n,) fruit length (m)
    bend: np.ndarray                    # (n,) wind bending weight
    phase: np.ndarray                   # (n,) wind phase
    side: np.ndarray                    # (n, 3) bend / drupe direction (perpendicular to A)
    props: dict = None
    seed: int = 0


@dataclass
class Skeleton:
    nodes: list                         # Node, parents first
    leaves: list                        # LeafSet per Leaf generator
    sink: float
    counts: dict                        # generator id -> nodes / cards / fruits placed
    tree: dict                          # resolved Tree properties
    fruits: list = field(default_factory=list)     # FruitSet per Fruit generator


# ---------------------------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------------------------

def _frame(D):
    """Two axes around a parent direction, fixed in the world so spirals look the same on every node."""
    e1 = X - D * float(np.dot(D, X))
    if np.linalg.norm(e1) < 1e-3:
        e1 = np.array([0.0, 1.0, 0.0]) - D * float(D[1])
    e1 = unit(e1)
    return e1, np.cross(D, e1)


ARRANGE_PAIRS = {"Opposite": (0.0, 0.5), "Decussate": (0.0, 0.5)}


def _node_placements(pv, pnode, first, last, rng):
    """Nodes mode (SpeedTree's phyllotaxy): a node every Internode metres, counted down from Last so the top
    node sits exactly there; each node jittered by Position Jitter x the internode; children arranged around
    it by Arrangement, the pattern turning by Spiral from node to node. Azimuths are in turns."""
    plen = pnode.length if pnode is not None else 0.0
    if plen <= 1e-6 or last <= first:
        return []
    arr = pv["Arrangement"].v
    jit = float(pv["Position Jitter"].v)
    rj = np.radians(pv["Rotation Jitter"].v) / (2 * np.pi)
    spiral = float(pv["Spiral"].v) / 360.0
    sweep = float(pv["Sweep"].v) / 360.0
    per = max(1, int(pv["Per Node"].v))
    stagger = bool(pv["Stagger"].v)
    rot = float(pv["Rotation"].v) / 360.0
    phase = float(rng.uniform())
    out = []
    t, i = last, 0
    while t >= first - 1e-9 and i < 4000:
        u = (t - first) / (last - first)
        step = max(float(pv["Internode"].at(u)), 0.01) / plen
        tj = float(np.clip(t + (rng.uniform() - 0.5) * jit * step, first, last))
        if arr == "Spiral":
            azs = [phase + i * (GOLDEN / (2 * np.pi))]
        elif arr == "Distichous":
            azs = [phase + 0.5 * (i % 2)]
        elif arr in ARRANGE_PAIRS:
            base = phase + (0.25 * (i % 2) if arr == "Decussate" else 0.0)
            azs = [base + d for d in ARRANGE_PAIRS[arr]]
        else:                                           # Whorled
            off = 0.5 / per * (i % 2) if stagger else 0.0
            azs = [phase + off + sweep * k / per for k in range(per)]
        ut = (tj - first) / (last - first)
        for a in azs:
            out.append((tj, ut, 2 * np.pi * (a + rot + rng.normal(0, 1) * rj), 0))
        phase += spiral
        t -= step
        i += 1
    return out


def _bend_profile(pnode, window):
    """Turn of a spine (radians) at each of its points, between the mean direction over `window` metres
    before and after it, and the direction it came from there (unit vectors)."""
    pts = pnode.points
    a = pnode.arc()
    seg = unit(np.diff(pts, axis=0))                    # (n-1, 3)
    mid = (a[1:] + a[:-1]) * 0.5
    bend = np.zeros(len(pts))
    d_in = np.repeat(seg[:1], len(pts), 0)
    for k in range(1, len(pts) - 1):
        # Weighted like SpeedTree's search: segments nearer the point count more ((1 - d/w)^5)
        w_in = np.clip(1.0 - (a[k] - mid) / window, 0, 1) ** 5 * (mid < a[k])
        w_out = np.clip(1.0 - (mid - a[k]) / window, 0, 1) ** 5 * (mid > a[k])
        if w_in.sum() <= 0 or w_out.sum() <= 0:
            continue
        di = unit((seg * w_in[:, None]).sum(0))
        do = unit((seg * w_out[:, None]).sum(0))
        bend[k] = np.arccos(np.clip(np.dot(di, do), -1, 1))
        d_in[k] = di
    return bend, d_in


def _kink_placements(pv, pnode, first, last, rng):
    """Bifurcation: a child at each kink of the parent's spine (a local peak of its turn above Kink Angle,
    Kink Spacing apart), growing out of the outside of the bend, i.e. on where the parent was heading before
    it turned (how oaks and other sympodial trees branch). Kink Align swings them towards alternating sides
    of one plane. Without kinks (a straight parent) no children grow."""
    if pnode is None or len(pnode.points) < 3 or pnode.length <= 1e-6:
        return []
    L = pnode.length
    spacing = max(float(pv["Kink Spacing %"].v) / 100.0, 0.005)
    bend, d_in = _bend_profile(pnode, spacing * L)
    s = pnode.arc() / L
    thresh = np.radians(float(pv["Kink Angle"].v))
    cand = [k for k in range(1, len(bend) - 1)
            if bend[k] >= thresh and bend[k] >= bend[k - 1] and bend[k] >= bend[k + 1] and first <= s[k] <= last]
    cand.sort(key=lambda k: -bend[k])                   # sharpest kinks first, then keep them apart
    chosen = []
    for k in cand:
        if all(abs(s[k] - s[j]) >= spacing for j in chosen):
            chosen.append(k)
    chosen.sort()
    align = float(np.clip(pv["Kink Align"].v, 0, 1))
    rj = np.radians(pv["Rotation Jitter"].v)
    rot = np.radians(pv["Rotation"].v)
    out = []
    for i, k in enumerate(chosen):
        t = float(min(s[k] + 1e-5, 1.0))                # just past the vertex: D is the new direction
        _p, D, _r, _b = pnode.at(t)
        side = d_in[k] - D * float(np.dot(d_in[k], D))
        if np.linalg.norm(side) < 1e-6:
            side = _frame(D)[0]
        e1, e2 = _frame(D)
        az = float(np.arctan2(np.dot(side, e2), np.dot(side, e1)))
        if align > 0:
            h = np.cross(D, Z)
            if np.linalg.norm(h) > 1e-3:
                h = unit(h) * (1 if i % 2 == 0 else -1)
                az_plane = float(np.arctan2(np.dot(h, e2), np.dot(h, e1)))
                az += float(np.angle(np.exp(1j * (az_plane - az)))) * align
        out.append((t, (t - first) / (last - first) if last > first else 0.0,
                    az + rot + rng.normal(0, 1) * rj, 0))
    return out


def _interval_groups(pv, pnode, first, last, rng):
    """Interval with Per Node > 1: groups of children every Interval metres, evenly over Sweep, every other
    group turned by half a slot (Stagger), the pattern turning by Spiral from group to group."""
    plen = pnode.length if pnode is not None else 0.0
    span = last - first
    n = int(plen * span / max(float(pv["Interval"].v), 1e-3) + 1e-6)
    per = max(1, int(pv["Per Node"].v))
    sweep = np.radians(pv["Sweep"].v)
    spiral = np.radians(pv["Spiral"].v)
    jit = float(pv["Position Jitter"].v)
    rj = np.radians(pv["Rotation Jitter"].v)
    rot = np.radians(pv["Rotation"].v)
    base = rng.uniform(0, 2 * np.pi)
    out = []
    for i in range(n):
        t = float(np.clip(first + span * (i + 0.5 + jit * (rng.uniform() - 0.5)) / max(n, 1), first, last))
        off = sweep / per * 0.5 * (i % 2) if pv["Stagger"].v else 0.0
        for k in range(per):
            az = base + i * spiral + off + sweep * k / per + rot + rng.normal(0, 1) * rj
            out.append((t, (t - first) / span if span > 1e-9 else 0.0, az, 0))
    return out


def _placements(pv, pnode, plen_max, rng):
    """[(t on parent, u in the boundaries, azimuth, alternate side or 0)] for one parent node."""
    mode = pv["Mode"].v
    first = float(np.clip(pv["First %"].v / 100.0, 0, 1))
    last = float(np.clip(pv["Last %"].v / 100.0, first, 1))
    span = last - first
    plen = pnode.length if pnode is not None else 0.0
    jit = float(pv["Position Jitter"].v)
    azm = pv["Azimuth"].v
    rot = np.radians(pv["Rotation"].v)
    rj = np.radians(pv["Rotation Jitter"].v)
    if mode == "Nodes":
        return _node_placements(pv, pnode, first, last, rng)
    if mode == "Bifurcation":
        return _kink_placements(pv, pnode, first, last, rng)
    if mode == "Interval" and int(pv["Per Node"].v) > 1:
        return _interval_groups(pv, pnode, first, last, rng)
    count = max(0.0, float(pv["Count"].at(None, rng)))
    ts = []
    if mode in ("Absolute", "Phyllotaxy"):
        n = int(round(count))
        ts = [first + span * (i + 0.5 + jit * (rng.uniform() - 0.5)) / max(n, 1) for i in range(n)]
    elif mode == "Proportional":
        n = int(round(count * (min(1.0, plen / (PROPORTIONAL_FULL * plen_max)) if plen_max > 1e-6 else 1.0)))
        ts = [first + span * (i + 0.5 + jit * (rng.uniform() - 0.5)) / max(n, 1) for i in range(n)]
    elif mode == "Interval":
        n = int(plen * span / max(float(pv["Interval"].v), 1e-3) + 1e-6)
        ts = [first + span * (i + 0.5 + jit * (rng.uniform() - 0.5)) / max(n, 1) for i in range(n)]
    elif mode == "Flood":
        n = int(round(count))
        ts = sorted(first + span * rng.uniform(size=n))
    elif mode == "Parent":
        ts = [first] * int(round(count))
    elif mode == "Tip":
        ts = [last] * int(round(count))
    out = []
    if mode == "Steps":
        steps, per = int(pv["Steps"].v), max(1, int(pv["Per Step"].v))
        base = rng.uniform(0, 2 * np.pi)
        for s in range(steps):
            t = first + span * (s + 0.5 + jit * (rng.uniform() - 0.5)) / max(steps, 1)
            for k in range(per):
                az = base + rot + 2 * np.pi * k / per + s * np.pi / per + rng.normal(0, 1) * rj * 0.5
                out.append((t, s, az, 0))
        return [(float(np.clip(t, first, last)), (t - first) / span if span > 1e-9 else 0.0, az, a)
                for t, _s, az, a in out]
    n = len(ts)
    az = rng.uniform(0, 2 * np.pi)
    for i, t in enumerate(ts):
        alt = 0
        if mode == "Phyllotaxy" or azm == "Golden":
            az += GOLDEN + (0.0 if mode == "Phyllotaxy" else rng.normal(0, 1) * rj)
            a = az
        elif azm == "Alternate":
            alt = 1 if i % 2 == 0 else -1
            a = rng.normal(0, 1) * rj
        elif azm == "Even":
            a = np.radians(pv["Sweep"].v) * i / max(n, 1) + rng.normal(0, 1) * rj
        else:
            a = rng.uniform(0, 2 * np.pi)
        tt = float(np.clip(t, first, last))
        out.append((tt, (tt - first) / span if span > 1e-9 else 0.0, a + rot, alt))
    return out


def _side(D, az, alt):
    if alt:
        h = np.cross(D, Z)
        if np.linalg.norm(h) < 1e-3:
            h = _frame(D)[0]
        return unit(h) * alt
    e1, e2 = _frame(D)
    return e1 * np.cos(az) + e2 * np.sin(az)


# ---------------------------------------------------------------------------------------------
# Spines
# ---------------------------------------------------------------------------------------------

def _force_dir(force, p, d, d0):
    """Change of direction a force asks for at point p (before strength)."""
    typ = force.get("type", "Direction")
    vec = unit(np.asarray(force.get("direction", [1, 0, 0]), np.float64))
    pos = np.asarray(force.get("position", [0, 0, 0]), np.float64)
    if typ == "Direction":
        return vec
    if typ == "Magnet":
        return unit(pos - p)
    if typ == "Gnarl":
        return np.cross(vec, d)
    if typ == "Curl":
        return np.cross(vec, d) * 0.5 + np.cross(d, np.cross(vec, d)) * 0.5
    if typ == "Return":
        return d0 - d
    if typ == "Planar":
        return -vec * float(np.dot(d, vec))
    return np.zeros(3)


def _attenuation(force, p):
    r = float(force.get("radius", 0.0) or 0.0)
    if r <= 0:
        return 1.0
    dist = float(np.linalg.norm(p - np.asarray(force.get("position", [0, 0, 0]), np.float64)))
    return float(np.clip(1.0 - dist / r, 0.0, 1.0))


def _spine(P0, d0, L, pv, rng, forces, bend=0.0, ground=0.0, nseed=0, fade_r=0.0):
    """Points of a spine of length L from P0 growing along d0 (`bend`: extra curl in degrees over the
    whole spine from a hand edit; `ground`: z of the ground surface; `nseed`: the node's seed for the
    early / late noise tables; `fade_r`: late noise fades in over 3 x this radius)."""
    m = int(np.clip(np.ceil(L / STEP), MIN_STEPS, 48))
    step = L / m
    f = step / STEP
    sig = 0.09 * np.sqrt(f)
    pts = [P0]
    d = d0.copy()
    dr = np.zeros(3)
    noise_v, grav_v, rise_v, fs = pv["Noise"], pv["Gravity"], pv["Rise"], pv["Force Strength"]
    grav = grav_v.at(None, rng)
    jink = float(pv["Jink"].v)
    noise_amp = 1.0 + (noise_v.var * rng.uniform(-1, 1) / max(noise_v.v, 1e-6) if noise_v.var else 0.0)
    smooth = float(np.clip(pv["Noise Smoothness"].v, 0.0, 0.95))
    # Curl: a steady turn around an axis across the spine, itself turning with Curl Twist
    curl_v = pv["Curl"]
    curl_amt = curl_v.v + curl_v.var * rng.uniform(-1, 1) if curl_v.var else curl_v.v
    curl_twist = np.radians(float(pv["Curl Twist"].v))
    curl_axis = np.cross(d0, Z)
    if np.linalg.norm(curl_axis) < 1e-3:
        curl_axis = perp(d0)
    curl_axis = unit(curl_axis)
    hug = float(pv["Ground Hug"].v)
    depth = float(pv["Ground Depth"].v)
    edit_turn = np.radians(bend) / m
    # SpeedTree's early noise (CBranchNode spine build): turning angles from two 1-D noise channels
    # build up step by step and are let out at once when they pass Early Threshold x 45 deg (kinks)
    early_v = pv["Early Noise"]
    early = early_v.v > 0 or early_v.var > 0
    if early:
        er = np.random.default_rng([int(nseed) & 0x7FFFFFFF, 6151])
        e_amp = max(0.0, early_v.v + (early_v.var * er.uniform(-1, 1) if early_v.var else 0.0))
        e_tabs = (_noise_table(er), _noise_table(er))
        e_turb = float(pv["Early Turbulence"].v)
        e_thresh = np.radians(float(pv["Early Threshold"].v) * 45.0)
        acc_x = 0.0
        e_side = perp(d0)
    for k in range(m):
        s = (k + 1) / m
        dr = smooth * dr + rng.normal(0, 1, 3) * noise_v.at(s) * noise_amp * sig * (1.0 - smooth + 0.35) / 0.7
        dr -= d * float(np.dot(dr, d))
        g = grav * (curves.evaluate(grav_v.curve, s) if grav_v.curve is not None else 1.0)
        delta = dr + Z * (rise_v.at(s) * f - g * 0.13 * f)
        if forces:
            strength = fs.at(s)
            for fc in forces:
                w = _attenuation(fc, pts[-1]) * float(fc.get("strength", 1.0)) * strength
                if w:
                    delta = delta + _force_dir(fc, pts[-1], d, d0) * w * 0.12 * f
        if jink and k % 3 == 2:
            delta = delta + rng.normal(0, 1, 3) * jink * 0.35
        d = unit(d + delta)
        turn = np.radians(curl_amt * (curves.evaluate(curl_v.curve, s) if curl_v.curve is not None else 1.0)) * step
        if turn or edit_turn:
            if curl_twist:
                curl_axis = rotate(curl_axis, d, curl_twist * step)
            ax = unit(curl_axis - d * float(np.dot(curl_axis, d)))
            d = unit(rotate(d, ax, turn + edit_turn))
        if early:
            # Per step: 10 x amount x curve(s) degrees x noise (per SpeedTree segment; scaled to our step)
            e_k = np.radians(10.0 * e_amp * (curves.evaluate(early_v.curve, s) if early_v.curve is not None
                                               else 1.0)) * f
            x = s * e_turb
            acc_x += _noise_sample(e_tabs[0], x) * e_k
            acc_y = _noise_sample(e_tabs[1], x) * e_k
            e_side = unit(e_side - d * float(np.dot(e_side, d))) if np.linalg.norm(
                e_side - d * float(np.dot(e_side, d))) > 1e-6 else perp(d)
            if abs(acc_x) + abs(acc_y) > e_thresh:
                d = unit(rotate(d, e_side, acc_x))
                d = unit(rotate(d, np.cross(d, e_side), acc_y))
                acc_x = 0.0
        nxt = pts[-1] + d * step
        if hug > 0:
            # Follow the ground: the spine is drawn to a floor that starts at the surface and sinks to
            # Ground Depth by the tip (roots run along the ground, then dive in)
            floor = ground - depth * s ** 1.5
            nxt[2] = nxt[2] + (floor - nxt[2]) * hug
            d = unit(nxt - pts[-1])
        pts.append(nxt)
    pts = np.array(pts)
    late_v = pv["Late Noise"]
    if late_v.v > 0 or late_v.var > 0:
        pts = _late_noise(pts, late_v, float(pv["Late Turbulence"].v), float(pv["Late Smooth"].v), L,
                          fade_r, nseed)
    return pts


def _transport_frames(pts):
    """Parallel-transport normal and binormal along a polyline."""
    T = np.zeros_like(pts)
    T[1:-1] = pts[2:] - pts[:-2]
    T[0] = pts[1] - pts[0]
    T[-1] = pts[-1] - pts[-2]
    T = unit(T)
    N = np.zeros_like(pts)
    N[0] = perp(T[0])
    for i in range(1, len(pts)):
        v = N[i - 1] - T[i] * np.dot(N[i - 1], T[i])
        n = np.linalg.norm(v)
        N[i] = v / n if n > 1e-9 else perp(T[i])
    return N, np.cross(T, N)


NOISE_OCTAVES = (5, 10, 20, 40)         # SpeedTree's 1-D noise: lattice sizes per octave (amplitudes 1, 1/2, 1/4, 1/8)


def _noise_table(rng):
    """One noise channel: 4 periodic octaves of uniform [-1, 1] lattice values, halving in amplitude."""
    return [rng.uniform(-1, 1, n) * 0.5 ** i for i, n in enumerate(NOISE_OCTAVES)]


def _noise_sample(table, x):
    """SpeedTree's 1-D noise at x (any shape): periodic over 1, linear between lattice points, octaves summed."""
    f = np.mod(np.asarray(x, np.float64), 1.0)
    out = np.zeros_like(f)
    for vals, n in zip(table, NOISE_OCTAVES):
        u = f * n
        i = np.minimum(u.astype(int), n - 1)
        out = out + vals[i] + (vals[(i + 1) % n] - vals[i]) * (u - i)
    return out


def _late_noise(pts, value, turbulence, smooth, L, fade_r, nseed):
    """SpeedTree's late noise (applied to the finished spine): two noise channels at frac(s x Late
    Turbulence) shift each point along its frame's side axes by amount x length x 0.1 x the profile curve,
    faded in by a logistic over the first 3 x fade_r of the spine (a clean joint); each shift is blended
    with the previous one by sqrt(Late Smooth)."""
    rng = np.random.default_rng([int(nseed) & 0x7FFFFFFF, 7919])
    amp = max(0.0, value.v + (value.var * rng.uniform(-1, 1) if value.var else 0.0))
    tabs = (_noise_table(rng), _noise_table(rng))
    if amp <= 0 or len(pts) < 3:
        return pts
    n = len(pts)
    s = np.arange(n) / (n - 1)
    x = s * turbulence
    n1, n2 = _noise_sample(tabs[0], x), _noise_sample(tabs[1], x)
    a = np.asarray(curves.evaluate(value.curve, s) if value.curve is not None else np.ones(n), np.float64)
    if fade_r > 0:
        g = np.minimum(s * L / (3.0 * fade_r), 1.0)
        a = a / (1.0 + np.exp(-(g * 12.0 - 6.0)))
    N, B = _transport_frames(pts)
    disp = (N * n1[:, None] + B * n2[:, None]) * (amp * L * 0.1 * a)[:, None]
    k = float(np.sqrt(np.clip(smooth, 0, 1)))
    off = np.zeros(3)
    out = pts.copy()
    for i in range(n):
        off = (off - disp[i]) * k + disp[i]
        out[i] = pts[i] + off
    return out


def _envelope(points, center, rx, rz, mode):
    """Scale a spine about its start so its tip meets an ellipsoid (Clip: only when outside)."""
    scale = np.array([rx, rx, rz])

    def e(p):
        return float(np.linalg.norm((p - center) / scale))
    P0, tip = points[0], points[-1]
    if e(P0) >= 1.0:
        return points
    et = e(tip)
    if mode == "Clip" and et <= 1.0:
        return points
    lo, hi = 0.0, 1.0
    if et < 1.0:                            # Fill: stretch out to the surface
        hi = 1.0
        while e(P0 + (tip - P0) * hi) < 1.0 and hi < 16:
            hi *= 1.5
        lo = hi / 1.5 if hi > 1.0 else 0.0
    for _ in range(30):
        mid = (lo + hi) / 2
        if e(P0 + (tip - P0) * mid) < 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2
    return P0 + (points - P0) * k


# ---------------------------------------------------------------------------------------------
# Growth
# ---------------------------------------------------------------------------------------------

def _rng(seed, gen):
    return np.random.default_rng([int(seed) & 0x7FFFFFFF, int(gen.get("seed", 0)) & 0x7FFFFFFF])


def grow(doc, seed):
    """Skeleton of one variant."""
    gens = [g for g in graph.ordered(doc)]
    off = set()
    for g in gens:
        if not g.get("enabled", True) or g.get("parent") in off:
            off.add(g["id"])
    root = graph.root(doc)
    tv = graph.resolve(root) if root else graph.resolve({"type": "Tree"})
    sink = float(tv["Sink"].v)
    by_gen = {}                     # generator id -> [Node]
    nodes, leafsets, fruitsets, counts = [], [], [], {}
    forces_all = doc.get("forces", [])
    depth_of = {}
    for g in gens:
        if g["type"] == "Tree":
            depth_of[g["id"]] = 0
            continue
        depth_of[g["id"]] = depth_of.get(g.get("parent"), 0) + 1
        if g["id"] in off:
            continue
        parent_gen = graph.by_id(doc).get(g.get("parent"))
        if parent_gen is None:
            continue
        parents = [None] if parent_gen["type"] == "Tree" else by_gen.get(parent_gen["id"], [])
        if not parents:
            continue
        pv = graph.resolve(g)
        rng = _rng(seed, g)
        base = graph.base_type(g["type"])
        plen_max = max((p.length for p in parents if p is not None), default=0.0)
        if base == "Cap":
            for p in parents:
                p.cap = (float(pv["Cap Length"].v), int(pv["Rings"].v), bool(pv["Far Caps"].v))
            counts[g["id"]] = sum(1 for p in parents if p is not None and not p.hidden)
            continue
        if base == "Leaf":
            ls = _grow_leaves(g, pv, parents, plen_max, rng)
            leafsets.append(ls)
            counts[g["id"]] = len(ls.P)
            continue
        if base == "Fruit":
            fs = _grow_fruit(g, pv, parents, plen_max, rng)
            fruitsets.append(fs)
            counts[g["id"]] = len(fs.P)
            continue
        forces = [f for f in forces_all if not f.get("generators") or g["id"] in f["generators"]]
        made = _grow_branches(g, pv, parents, plen_max, rng, forces, depth_of[g["id"]], sink,
                              doc.get("edits") or {})
        by_gen[g["id"]] = made
        nodes.extend(made)
        counts[g["id"]] = sum(1 for n in made if not n.hidden)
    return Skeleton([n for n in nodes if not n.hidden], leafsets, sink, counts, tv, fruitsets)


def _start(pnode, t, sink):
    if pnode is None:
        return np.array([0.0, 0.0, -sink]), Z.copy(), 0.0, 0.0
    p, d, r, b = pnode.at(t)
    return p, d, r, b


def _grow_branches(g, pv, parents, plen_max, rng, forces, depth, sink, edits=None):
    cand = []
    edits = edits or {}
    for pnode in parents:
        for idx, (t, u, az, alt) in enumerate(_placements(pv, pnode, plen_max, rng)):
            # Fixed draw order per placement (kept or not)
            r_knock, r_len, r_pct, r_ang, r_scale, r_rad, r_radp, r_brk, r_brk_at, r_phase = rng.uniform(size=10)
            sub = np.random.default_rng(rng.integers(0, 2 ** 31))
            dseed = int(sub.integers(0, 2 ** 31))
            if r_knock * 100.0 < pv["Knockout %"].at(u):
                continue
            if pv["Pruning"].at(u) < 0.5:
                continue
            key = f"{pnode.key}/{g['id']}:{idx}" if pnode is not None else f"{g['id']}:{idx}"
            ed = edits.get(key) or {}
            P, D, rp, bend_p = _start(pnode, t, sink)
            plen = pnode.length if pnode is not None else 0.0
            scal = max(0.0, pv["Size Scalar"].at(u) + pv["Size Scalar"].var * (2 * r_scale - 1))
            L = (pv["Length"].at(u) + pv["Length"].var * (2 * r_len - 1)
                 + (pv["Length %"].at(u) + pv["Length %"].var * (2 * r_pct - 1)) / 100.0 * plen) * scal
            if L < 0.05:
                continue
            L_raw = L
            L = L * float(ed.get("length", 100.0)) / 100.0
            ang = np.radians(pv["Start Angle"].at(u) + pv["Start Angle"].var * (2 * r_ang - 1))
            if pnode is not None and pv["Weld"].v == "Fused" and t < 0.985:
                # A fused node's length counts from its parent's surface (stubs and knots stay visible)
                L += rp / max(abs(np.sin(ang)), 0.35)
            if pv["Ground Hug"].v > 0:
                # Ground-following nodes (roots) take their start angle from the vertical, not from a
                # leaning parent, so none sets off into the air
                D = Z.copy()
            side = _side(D, az, alt)
            d0 = unit(D * np.cos(ang) + side * np.sin(ang))
            if ed.get("yaw"):
                d0 = unit(rotate(d0, D, np.radians(float(ed["yaw"]))))
            if ed.get("pitch"):
                ax = np.cross(D, d0)
                ax = unit(ax) if np.linalg.norm(ax) > 1e-4 else perp(d0)
                d0 = unit(rotate(d0, ax, np.radians(float(ed["pitch"]))))
            pts = _spine(P, d0, L, pv, sub, forces, bend=float(ed.get("bend", 0.0)), ground=0.0, nseed=dseed,
                         fade_r=rp)
            env = pv["Envelope"].v
            if env != "None":
                if pnode is not None:
                    c = pnode.at(pv["Envelope Center %"].v / 100.0)[0]
                else:
                    c = np.array([0.0, 0.0, -sink + L * pv["Envelope Center %"].v / 100.0])
                rx = float(pv["Envelope Size"].v)
                pts = _envelope(pts, c, rx, rx * pv["Envelope Height %"].v / 100.0, env)
            broken = r_brk * 100.0 < pv["Break Chance %"].v
            if broken:
                keep = max(2, int(round(len(pts) * (0.4 + 0.45 * r_brk_at))))
                pts = pts[:keep]
            hidden = bool(ed.get("deleted")) or (pnode is not None and pnode.hidden)
            cand.append((pnode, t, u, pts, rp, bend_p, scal, r_rad, r_radp, r_phase, broken, key, hidden, dseed,
                         L_raw, float(ed.get("radius", 100.0)) / 100.0))
    if not cand:
        return []
    lengths = [float(np.linalg.norm(np.diff(c[3], axis=0), axis=1).sum()) for c in cand]
    # Length compensation against the generated (unedited) lengths, so editing one node's length
    # doesn't change its siblings' radii
    lmax = max(c[14] for c in cand)
    rbl = float(pv["Radius By Length"].v)
    taper = pv["Taper"]
    flare, flare_h = float(pv["Flare"].v), max(float(pv["Flare Height"].v), 0.02)
    skin = pv["Skin"].v
    lod = {"sides": (int(pv["Sides"].v), int(pv["Mid Sides"].v), int(pv["Far Sides"].v)),
           "segments": (int(pv["Segments"].v), int(pv["Mid Segments"].v), int(pv["Far Segments"].v)),
           "min_radius": float(pv["Min Radius"].v)}
    weld = (pv["Weld"].v, float(pv["Weld Length"].v), float(pv["Weld Spread"].v),
            float(pv["Weld Upper"].v), float(pv["Weld Lower"].v))
    shape = {k: pv[k] for k in ("Lobes", "Lobe Depth", "Lobe Twist", "Buttress", "Buttress Depth",
                                "Buttress Jitter", "Buttress Pinch", "Roughness",
                                "Roughness Scale", "Burls", "Burl Size", "Burl Height", "Ridges", "Ridge Spacing",
                                "Ridge Twist", "Ridge Wander", "Gnarl", "Gnarl Scale", "Fork Swell", "Wrinkles")}
    uvp = {"tile_w": float(pv["Tile Width"].v), "aspect": float(pv["Tile Aspect"].v),
           "twist": float(pv["UV Twist"].v), "random": bool(pv["Random Offset"].v)}
    out = []
    for (pnode, t, u, pts, rp, bend_p, scal, r_rad, r_radp, r_phase, broken, key, hidden, dseed, L_raw,
         r_edit), L in zip(cand, lengths):
        r0 = (pv["Radius"].v + pv["Radius"].var * (2 * r_rad - 1)
              + (pv["Radius %"].v + pv["Radius %"].var * (2 * r_radp - 1)) / 100.0 * rp)
        r0 *= (L_raw / max(lmax, 1e-6)) ** rbl * (scal if pv["Radius"].v > 0 else 1.0)
        if pnode is not None and rp > 0:
            r0 = min(r0, rp * 0.8)
        r0 = max(r0 * r_edit, 0.004)
        seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
        arc = np.concatenate([[0.0], np.cumsum(seg)])
        s = arc / max(arc[-1], 1e-6)
        if broken:
            s = s * 0.5                     # a broken node keeps its thickness to the break
        tap = np.array([taper.at(x) for x in s]) if taper.curve is not None else taper.v
        radii = r0 * np.clip(1.0 - tap * s, 0.02, None)
        if flare:
            h = np.clip(arc - (sink if pnode is None else 0.0), 0, None)
            radii = radii * (1.0 + flare * np.exp(-h / flare_h))
        radii = np.maximum(radii, 0.003)
        if depth <= 1:
            phase, b0, b1 = 0.0, 0.0, 0.0
        else:
            phase = 0.3 * r_phase if depth == 2 else pnode.phase
            b0 = min(1.0, bend_p + (0.08 if depth == 2 else 0.0))
            b1 = min(1.0, b0 + float(pv["Wind Weight"].v))
        node = Node(g["id"], pts, radii, depth, phase, b0, b1, pnode, t, skin, pv["Material"].v or "bark",
                    float(pv["Squash"].v), lod=dict(lod), broken=broken, key=key, hidden=hidden, weld=weld,
                    shape=shape, uvp=uvp, dseed=dseed,
                    flare=(flare, flare_h, sink if pnode is None else 0.0))
        if skin == "Frond":
            node.frond = (pv["Frond Width"], float(pv["Frond Fold"].v), float(pv["Frond Droop"].v))
        out.append(node)
    # Detail levels: keep the thickest share of this generator's (visible) nodes
    vis = [n for n in out if not n.hidden]
    for n_ in out:
        if n_.hidden:
            n_.keep = (False, False, False)
    out_all, out = out, vis
    order = np.argsort([-n.radii[0] for n in out])
    n = len(out)
    k_mid = int(np.ceil(n * float(pv["Mid Keep %"].v) / 100.0 - 1e-9))
    k_far = int(np.ceil(n * float(pv["Far Keep %"].v) / 100.0 - 1e-9))
    for rank, i in enumerate(order):
        out[i].keep = (True, rank < k_mid, rank < k_far)
    return out_all


PUFF_ANCHOR_T = {"Base": 0.0, "Middle": 0.5, "Tip": 1.0}


def _grow_leaves(g, pv, parents, plen_max, rng):
    P, D, size, bend, phase, O, Dp, A, U = [], [], [], [], [], [], [], [], []
    anchor = pv["Puff Anchor"].v
    for pnode in parents:
        anchors = {}
        for t, u, az, alt in _placements(pv, pnode, plen_max, rng):
            r_knock, r_size, r_ang, r_scale = rng.uniform(size=4)
            if r_knock * 100.0 < pv["Knockout %"].at(u) or (pnode is not None and pnode.hidden):
                continue
            if pv["Pruning"].at(u) < 0.5:
                continue
            if pnode is None:
                p, d, b, ph = np.array([0.0, 0.0, 0.0]), Z.copy(), 0.0, 0.0
                a_pt = p
            else:
                p, d, _r, b = pnode.at(t)
                ph = pnode.phase
                if anchor == "Nearest":
                    a_pt = p
                else:
                    if anchor not in anchors:
                        anchors[anchor] = pnode.at(PUFF_ANCHOR_T.get(anchor, 0.5))[0]
                    a_pt = anchors[anchor]
            d_par = d
            out = _side(d, az, alt)
            ang = np.radians(pv["Start Angle"].at(u) + pv["Start Angle"].var * (2 * r_ang - 1))
            if ang:
                d = unit(d * np.cos(ang) + out * np.sin(ang))
            scal = max(0.0, pv["Size Scalar"].at(u) + pv["Size Scalar"].var * (2 * r_scale - 1))
            sz = (pv["Size"].at(u) + pv["Size"].var * (2 * r_size - 1)) * scal
            if sz < 0.02:
                continue
            P.append(p)
            D.append(d)
            size.append(sz)
            bend.append(b)
            phase.append(ph)
            O.append(out)
            Dp.append(d_par)
            A.append(a_pt)
            U.append(u)
    n = len(P)

    def arr(x):
        return np.array(x, np.float64).reshape(n, 3)
    ls = LeafSet(g["id"], arr(P), arr(D), np.array(size, np.float64), np.array(bend, np.float64),
                 np.array(phase, np.float64), pv, int(g.get("seed", 0)), arr(O), arr(Dp), arr(A),
                 np.array(U, np.float64))
    cull = float(pv["Overlap Cull %"].v) / 100.0
    if cull > 0 and n > 1:
        _cull_overlaps(ls, cull)
    return ls


def _cull_overlaps(ls, frac):
    """Drop cards whose centre lies within frac x (mean card length of the pair) of a card kept before
    them (placement order), like SpeedTree's leaf collision culling: thins clumps without random draws."""
    from scipy.spatial import cKDTree
    C = ls.P + ls.D * (ls.size * 0.5)[:, None]
    tree = cKDTree(C)
    keep = np.ones(len(C), bool)
    for i, nb in enumerate(tree.query_ball_point(C, r=frac * ls.size)):
        if not keep[i]:
            continue
        for j in nb:
            if j > i and keep[j]:
                if np.linalg.norm(C[j] - C[i]) < frac * 0.5 * (ls.size[i] + ls.size[j]):
                    keep[j] = False
    for f in ("P", "D", "size", "bend", "phase", "O", "Dp", "A", "u"):
        setattr(ls, f, getattr(ls, f)[keep])


def _grow_fruit(g, pv, parents, plen_max, rng):
    """Bunches of fruits: per placement `Cluster` fruits spread around the spot, each on a stalk, its
    axis between the branch direction and straight down (`Hang`)."""
    stalk, P, A, length, bend, phase, side = [], [], [], [], [], [], []
    n_cl = max(1, int(pv["Cluster"].v))
    spread = float(pv["Cluster Spread"].v)
    width_k = float(pv["Width %"].v) / 100.0
    hang = float(np.clip(pv["Hang"].v, 0, 1))
    stalk_len = float(pv["Stalk"].v)
    for pnode in parents:
        for t, u, az, alt in _placements(pv, pnode, plen_max, rng):
            r_knock, r_size, r_scale = rng.uniform(size=3)
            sub = np.random.default_rng(rng.integers(0, 2 ** 31))
            if r_knock * 100.0 < pv["Knockout %"].at(u) or pv["Pruning"].at(u) < 0.5:
                continue
            if pnode is not None and pnode.hidden:
                continue
            if pnode is None:
                p, d, b, ph = np.array([0.0, 0.0, 0.0]), Z.copy(), 0.0, 0.0
            else:
                p, d, _r, b = pnode.at(t)
                ph = pnode.phase
            scal = max(0.0, pv["Size Scalar"].at(u) + pv["Size Scalar"].var * (2 * r_scale - 1))
            L0 = (pv["Length"].at(u) + pv["Length"].var * (2 * r_size - 1)) * scal
            if L0 < 0.005:
                continue
            out_d = _side(d, az, alt)
            for k in range(n_cl):
                jit = sub.normal(0, 1, 3)
                ls = L0 * (1.0 + 0.08 * sub.normal())
                # Spread the bunch around the spot (more on the outside of the branch)
                off = unit(out_d + jit * 0.8) * spread * L0 * width_k * np.sqrt(sub.uniform()) if n_cl > 1                     else np.zeros(3)
                a = unit(d * (1.0 - hang) - Z * hang * 1.2 + out_d * 0.25 + jit * 0.12)
                if n_cl > 1:
                    a = unit(a + unit(off + 1e-9 * Z) * 0.35)
                s0 = p + off * 0.3
                top = s0 + a * stalk_len + off * 0.7
                sd = perp(a)
                sd = rotate(sd, a, sub.uniform(0, 2 * np.pi))
                stalk.append(s0)
                P.append(top)
                A.append(a)
                length.append(ls)
                bend.append(min(1.0, b + 0.2))
                phase.append(ph)
                side.append(sd)
    n = len(P)

    def arr(x):
        return np.array(x, np.float64).reshape(n, 3)
    return FruitSet(g["id"], arr(stalk), arr(P), arr(A), np.array(length, np.float64), np.array(bend, np.float64),
                    np.array(phase, np.float64), arr(side), pv, int(g.get("seed", 0)))
