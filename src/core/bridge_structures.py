"""
Bridge substructure: what holds a bridge deck (MeshRoad) up, chosen by what lies under the span.

    overpass   another road passes under: piers just outside its shoulders, pier caps, girders
    water      wet ground under a long span: wall piers (across the road, so along the flow) in the
               water, none inside channels narrower than 0.6 x Pier Spacing
    culvert    a short span over water: a concrete box (walls down to the bed, an invert slab, lintels
               under the deck edges, wingwalls flared at 45 deg)
    viaduct    a dry gap: columns (a wall pier when tall) every Pier Spacing, none where the ground
               nearly touches the deck

Every kind gets abutments: a front wall where the ground falls away from under the deck, and
wingwalls running back along the deck edges into the embankment.

Planning is in the editor frame (world x/z, heights); `mesh_solids` converts to BeamNG's frame (x east,
y north, z up). Solids are hexahedra (8 corners: bottom four, then top four in the same order), so
piers can taper and wingwall tops can slope. Everything is built in the deck's materials: slot "side"
for walls, piers, caps and girders, "bottom" for the culvert invert.

The export writes one Collada shape + TSStatic per span (`beamng.bridge_support_objects`); the Real
preview draws the same meshes.
"""
from dataclasses import dataclass, field

import numpy as np

PIER_ROAD_CLEARANCE = 2.0    # m between a lower road's shoulder and a pier
ROAD_UNDER_MIN = 2.0         # a road counts as under the span this far below the deck bottom (m)
END_CLEAR = 4.0              # no pier this close to an abutment wall (m)
MIN_PIER_GAP = 6.0           # piers at least this far apart (m)
MIN_CLEAR_HEIGHT = 1.5       # no pier where the ground is this close under the girders (m)
FOOTING = 1.5                # walls and piers reach this far below the lowest ground under them (m)
ROAD_HEADROOM = 5.0          # girders never hang lower than this above a road under the span (m)
TALL_PIER = 20.0             # taller piers are walls rather than columns (m)
COLUMN = 1.2                 # square column side (m)
CAP_LENGTH, CAP_DEPTH = 1.6, 1.2
WALL_PIER_THICK = 1.5
GIRDER_WIDTH, GIRDER_SPACING = 0.4, 2.5
WALL_THICK = 1.0             # abutment front wall
WING_THICK = 0.5
LINTEL_DEPTH, LINTEL_THICK = 0.6, 0.5
SLAB_THICK = 0.5
WALL_DROP = 0.5              # the abutment wall stands where the ground is this far below the deck bottom
TEX_SCALE = 4.0              # metres per texture repeat

KINDS = ("overpass", "water", "culvert", "viaduct")


@dataclass
class Solid:
    corners: np.ndarray            # (8, 3) editor x, z, height: bottom 4 then top 4 (same order)
    slot: str = "side"
    caps: tuple = (True, True)     # draw the start / end faces (3,0,4,7) / (1,2,6,5): swept segments share them


@dataclass
class SpanSupports:
    road: int
    span: int
    kind: str
    solids: list = field(default_factory=list)
    stations: list = field(default_factory=list)       # pier arc lengths (from the span's first sample)
    walls: tuple = (0.0, 0.0)                          # abutment wall arc lengths
    corridors: list = field(default_factory=list)      # [(s0, s1)] lower roads


# -- span geometry -------------------------------------------------------------------------------
class _Span:
    """The centreline of one bridge span (samples a..b of a road), interpolated by arc length."""

    def __init__(self, road, a, b, widths, deck_depth):
        self.p = np.asarray(road.points[a:b + 1], np.float64)
        self.h = np.asarray(road.heights[a:b + 1], np.float64)
        self.w = np.asarray(widths[a:b + 1], np.float64)
        self.s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(self.p, axis=0), axis=1))])
        self.L = float(self.s[-1])
        self.depth = float(deck_depth)

    def at(self, s):
        """(centre xz, unit tangent, unit left, deck bottom z, width) at arc length s."""
        s = float(np.clip(s, 0.0, self.L))
        c = np.array([np.interp(s, self.s, self.p[:, 0]), np.interp(s, self.s, self.p[:, 1])])
        k = int(np.clip(np.searchsorted(self.s, s) - 1, 0, len(self.s) - 2))
        t = self.p[k + 1] - self.p[k]
        t = t / max(float(np.linalg.norm(t)), 1e-9)
        left = np.array([-t[1], t[0]])
        return c, t, left, float(np.interp(s, self.s, self.h)) - self.depth, float(np.interp(s, self.s, self.w))


def _box(centre, u, v, hu, hv, z_bot, z_top, slot="side", caps=(True, True)):
    """Hexahedron around `centre` (xz) with half sizes hu along unit u and hv along unit v; z_bot / z_top
    are scalars or 4 values (corner order -u-v, +u-v, +u+v, -u+v)."""
    c = np.asarray(centre, np.float64)
    xy = np.array([c - hu * u - hv * v, c + hu * u - hv * v, c + hu * u + hv * v, c - hu * u + hv * v])
    zb = np.broadcast_to(np.asarray(z_bot, np.float64), (4,))
    zt = np.broadcast_to(np.asarray(z_top, np.float64), (4,))
    corners = np.vstack([np.column_stack([xy, zb]), np.column_stack([xy, zt])])
    return Solid(corners, slot, caps)


def _quad(p0, p1, p2, p3, z_bot, z_top, slot="side", caps=(True, True)):
    """Hexahedron over the plan quad p0..p3 (xz), heights per corner."""
    xy = np.array([p0, p1, p2, p3], np.float64)
    zb = np.broadcast_to(np.asarray(z_bot, np.float64), (4,))
    zt = np.broadcast_to(np.asarray(z_top, np.float64), (4,))
    return Solid(np.vstack([np.column_stack([xy, zb]), np.column_stack([xy, zt])]), slot, caps)


def _ground_min(heights_fn, pts):
    return float(np.min(heights_fn(np.asarray(pts, np.float64).reshape(-1, 2))))


# -- what lies under a span ----------------------------------------------------------------------
def _seg_intersections(P, Q):
    """[(i, ti, j, tj)] crossings of polylines P (n, 2) and Q (m, 2): segment i at fraction ti, j at tj."""
    if len(P) < 2 or len(Q) < 2:
        return []
    a, b = P[:-1], P[1:]
    c, d = Q[:-1], Q[1:]
    # bounding box prefilter
    lo1, hi1 = np.minimum(a, b), np.maximum(a, b)
    lo2, hi2 = np.minimum(c, d), np.maximum(c, d)
    ok = ((lo1[:, None, 0] <= hi2[None, :, 0]) & (lo2[None, :, 0] <= hi1[:, None, 0])
          & (lo1[:, None, 1] <= hi2[None, :, 1]) & (lo2[None, :, 1] <= hi1[:, None, 1]))
    out = []
    for i, j in zip(*np.nonzero(ok)):
        r, s = b[i] - a[i], d[j] - c[j]
        den = r[0] * s[1] - r[1] * s[0]
        if abs(den) < 1e-12:
            continue
        q = c[j] - a[i]
        ti = (q[0] * s[1] - q[1] * s[0]) / den
        tj = (q[0] * r[1] - q[1] * r[0]) / den
        if 0.0 <= ti <= 1.0 and 0.0 <= tj <= 1.0:
            out.append((int(i), float(ti), int(j), float(tj)))
    return out


def _in_bridge(road, k):
    return any(a <= k <= b for a, b in (getattr(road, "bridges", None) or []))


def road_corridors(span, road_index, a, b, others):
    """([(s0, s1)] stretches of the span over other roads, smallest gap between the deck bottom and a
    road under it (inf without one)). `others`: [(network, classes, is_own)]."""
    from src.core.roads import road_params
    out, gap = [], np.inf
    for net, classes, own in others:
        for j, other in enumerate(net.roads):
            if other.heights is None or len(other.points) < 2:
                continue
            Q = np.asarray(other.points, np.float64)
            skip = None
            if own and j == road_index:
                # the road's own other legs (switchbacks under its bridge), not the span itself
                ds = other.length() / max(len(Q) - 1, 1)
                pad = int(np.ceil(30.0 / max(ds, 1e-6)))
                skip = (a - pad, b + pad)
            try:
                p = road_params(other, classes)
            except KeyError:
                continue
            for i, ti, k, tk in _seg_intersections(span.p, Q):
                if skip is not None and skip[0] <= k <= skip[1]:
                    continue
                if _in_bridge(other, k) or _in_bridge(other, k + 1):
                    continue
                s = span.s[i] + ti * (span.s[i + 1] - span.s[i])
                h = float(other.heights[k] + tk * (other.heights[k + 1] - other.heights[k]))
                _c, t, _l, bottom, _w = span.at(s)
                if h > bottom - ROAD_UNDER_MIN:
                    continue
                gap = min(gap, bottom - h)
                q = Q[k + 1] - Q[k]
                q = q / max(float(np.linalg.norm(q)), 1e-9)
                sine = max(abs(float(t[0] * q[1] - t[1] * q[0])), 0.25)
                w = getattr(other, "widths", None)
                width = float(w[k]) if w is not None and len(w) == len(Q) else float(p.width)
                half = (width / 2.0 + float(p.shoulder) + PIER_ROAD_CLEARANCE) / sine
                out.append((s - half, s + half))
    return _merge(out), gap


def _merge(intervals):
    out = []
    for s0, s1 in sorted(intervals):
        if out and s0 <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], s1))
        else:
            out.append((s0, s1))
    return out


def wet_intervals(span, heights_fn, water_level, size, step=1.0):
    """[(s0, s1)] stretches of the span over water (level above the ground)."""
    if water_level is None:
        return []
    from src.core.foliage import sample_grid
    n = max(int(np.ceil(span.L / step)), 1) + 1
    s = np.linspace(0.0, span.L, n)
    xz = np.column_stack([np.interp(s, span.s, span.p[:, 0]), np.interp(s, span.s, span.p[:, 1])])
    lv = sample_grid(np.nan_to_num(np.asarray(water_level, np.float32), nan=-1e9), xz, size, order=0)
    wet = lv > heights_fn(xz) + 0.05
    out, start = [], None
    for k in range(n):
        if wet[k] and start is None:
            start = s[k]
        if not wet[k] and start is not None:
            out.append((start, s[k - 1]))
            start = None
    if start is not None:
        out.append((start, s[-1]))
    return out


# -- planning ------------------------------------------------------------------------------------
def _wall_stations(span, heights_fn):
    """Arc lengths of the two abutment walls: where the ground under the deck first falls WALL_DROP
    below the deck bottom (the first metres of a span are carved as road), at most 30% in."""
    n = max(int(np.ceil(span.L / 0.5)), 1) + 1
    s = np.linspace(0.0, span.L, n)
    xz = np.column_stack([np.interp(s, span.s, span.p[:, 0]), np.interp(s, span.s, span.p[:, 1])])
    bottom = np.interp(s, span.s, span.h) - span.depth
    low = heights_fn(xz) < bottom - WALL_DROP
    lim = 0.3 * span.L
    k0 = int(np.argmax(low)) if low.any() else 0
    k1 = n - 1 - int(np.argmax(low[::-1])) if low.any() else n - 1
    s0 = min(float(s[k0]), lim)
    s1 = max(float(s[k1]), span.L - lim)
    if s1 - s0 < 2.0:
        s0, s1 = 0.0, span.L
    return s0, s1


def _forbidden(s, intervals):
    for a, b in intervals:
        if a <= s <= b:
            return (a, b)
    return None


def pier_stations(walls, corridors, no_piers, spacing):
    """Arc lengths of the piers between the abutment walls."""
    s0, s1 = walls
    spacing = max(float(spacing), 5.0)
    blocked = _merge(list(corridors) + list(no_piers) + [(s0 - 1e9, s0 + END_CLEAR), (s1 - END_CLEAR, s1 + 1e9)])
    half = CAP_LENGTH / 2.0
    mandatory = []
    for a, b in corridors:
        for s in (a - half, b + half):
            if s0 < s < s1 and _forbidden(s, blocked) is None:
                mandatory.append(s)
    fixed = sorted(set([s0, s1] + mandatory))
    cands = []
    for a, b in zip(fixed[:-1], fixed[1:]):
        gap = b - a
        k = int(np.ceil(gap / spacing - 1e-6)) - 1
        for m in range(1, k + 1):
            cands.append(a + gap * m / (k + 1))
    snapped = []
    for s in cands:
        f = _forbidden(s, blocked)
        if f is not None:
            opts = [x for x in (f[0] - half, f[1] + half) if _forbidden(x, blocked) is None and s0 < x < s1]
            if not opts:
                continue
            s = min(opts, key=lambda x: abs(x - s))
        snapped.append(s)
    out = sorted(mandatory)
    for s in sorted(snapped):
        if all(abs(s - o) >= MIN_PIER_GAP for o in out):
            out.append(s)
    return sorted(out)


def _girder_depth(stations, walls):
    pts = sorted([walls[0], walls[1]] + list(stations))
    bay = max(np.diff(pts)) if len(pts) > 1 else 10.0
    return float(np.clip(bay / 20.0, 0.8, 2.5))


def plan_span(road, road_index, span_index, a, b, widths, bridge, heights_fn, water_level, size, others):
    """SpanSupports for samples a..b of a road (a bridge span)."""
    span = _Span(road, a, b, widths, bridge.deck_depth)
    if span.L < 2.0:
        return None
    walls = _wall_stations(span, heights_fn)
    under, headroom = road_corridors(span, road_index, a, b, others)
    corridors = [(max(c0, walls[0]), min(c1, walls[1])) for c0, c1 in under if c1 > walls[0] and c0 < walls[1]]
    wet = [(w0, w1) for w0, w1 in wet_intervals(span, heights_fn, water_level, size)
           if w1 > walls[0] and w0 < walls[1]]
    spacing = float(getattr(bridge, "pier_spacing", 30.0))
    if wet and not corridors and walls[1] - walls[0] <= float(getattr(bridge, "culvert_max_span", 15.0)):
        kind = "culvert"
    elif corridors:
        kind = "overpass"
    elif wet:
        kind = "water"
    else:
        kind = "viaduct"
    out = SpanSupports(road_index, span_index, kind, walls=walls, corridors=corridors)
    if kind == "culvert":
        out.solids = _culvert(span, walls, heights_fn)
        return out
    narrow = [(w0 - 2.0, w1 + 2.0) for w0, w1 in wet if w1 - w0 < 0.6 * spacing]
    stations = pier_stations(walls, corridors, narrow, spacing)
    # girders keep the headroom over roads under the span (an interchange's deck sits 5.5 m above the
    # highway: deep girders would hang into the lorries' way); too little room -> the deck alone
    gd = min(_girder_depth(stations, walls), headroom - ROAD_HEADROOM)
    if gd < 0.3:
        gd = 0.0
    kept = []
    for s in stations:
        c, t, left, bottom, w = span.at(s)
        cap_bottom = bottom - gd - CAP_DEPTH
        ground = _ground_min(heights_fn, [c + left * w / 2, c - left * w / 2, c])
        if bottom - gd - ground < MIN_CLEAR_HEIGHT:
            continue
        in_water = any(w0 <= s <= w1 for w0, w1 in wet)
        out.solids += _pier(c, t, left, w, bottom - gd, cap_bottom, heights_fn, in_water)
        kept.append(s)
    out.stations = kept
    if gd > 0:
        out.solids += _girders(span, walls, gd)
    out.solids += _abutment(span, walls[0], +1, heights_fn)
    out.solids += _abutment(span, walls[1], -1, heights_fn)
    return out


# -- elements ------------------------------------------------------------------------------------
def _pier(c, t, left, w, cap_top, cap_bottom, heights_fn, wall):
    solids = [_box(c, t, left, CAP_LENGTH / 2, max(w / 2 - 0.25, 1.0), cap_bottom, cap_top)]
    height = cap_bottom - _ground_min(heights_fn, [c + left * w * 0.4, c - left * w * 0.4, c])
    if wall or height > TALL_PIER:
        hv = max(0.35 * w, 1.0)
        foot = [c + d * t * WALL_PIER_THICK + e * left * hv for d in (-1, 1) for e in (-1, 1)]
        base = _ground_min(heights_fn, foot + [c]) - FOOTING
        flare = 0.01 * max(cap_bottom - base, 0.0)
        # wider at the base: bottom corners pushed out, top at the cap's thickness
        bot = _box(c, t, left, WALL_PIER_THICK / 2 + flare, hv + flare, base, base).corners[:4]
        top = _box(c, t, left, WALL_PIER_THICK / 2, hv, cap_bottom, cap_bottom).corners[4:]
        solids.append(Solid(np.vstack([bot, top])))
        return solids
    count = max(1, int(round(w / 7.0)))
    offsets = [0.0] if count == 1 else np.linspace(-(0.4 * w - COLUMN / 2), 0.4 * w - COLUMN / 2, count)
    for o in offsets:
        cc = c + left * o
        h = COLUMN / 2
        base = _ground_min(heights_fn, [cc + d * t * h + e * left * h for d in (-1, 1) for e in (-1, 1)]) - FOOTING
        solids.append(_box(cc, t, left, h, h, base, cap_bottom))
    return solids


def _girders(span, walls, depth):
    s0, s1 = walls
    k = (span.s > s0) & (span.s < s1)
    s = np.concatenate([[s0], span.s[k], [s1]])
    if len(s) < 2:
        return []
    frames = [span.at(x) for x in s]
    w_min = min(f[4] for f in frames)
    n = max(2, int(round(w_min / GIRDER_SPACING)))
    out = []
    for f in np.linspace(-1.0, 1.0, n):
        for m in range(len(s) - 1):
            (c0, t0, l0, b0, w0), (c1, t1, l1, b1, w1) = frames[m], frames[m + 1]
            o0, o1 = f * (w0 / 2 - 0.8), f * (w1 / 2 - 0.8)
            g = GIRDER_WIDTH / 2
            p = [c0 + l0 * (o0 - g), c1 + l1 * (o1 - g), c1 + l1 * (o1 + g), c0 + l0 * (o0 + g)]
            zt = [b0, b1, b1, b0]
            zb = [b0 - depth, b1 - depth, b1 - depth, b0 - depth]
            out.append(_quad(*p, zb, zt, caps=(m == 0, m == len(s) - 2)))
    return out


def _abutment(span, s, inward, heights_fn):
    """Front wall at arc length s (inward = +1 at the start: the span lies towards +s) and wingwalls
    running back into the embankment along the deck edges."""
    c, t, left, bottom, w = span.at(s)
    hw = w / 2 + 0.3
    centre = c + t * inward * (WALL_THICK / 2)
    foot = [centre + d * t * WALL_THICK / 2 + e * left * hw for d in (-1, 1) for e in (-1, 1)]
    base = _ground_min(heights_fn, foot + [centre]) - FOOTING
    out = [_box(centre, t, left, WALL_THICK / 2, hw, base, bottom)]
    height = bottom - base
    length = max(3.0, 0.5 * height)
    for side in (-1, 1):
        a = c + left * side * (w / 2 - WING_THICK / 2)
        e = a - t * inward * length
        g_end = _ground_min(heights_fn, [e])
        top = [bottom, min(bottom, g_end), min(bottom, g_end), bottom]
        p = [a - left * WING_THICK / 2, e - left * WING_THICK / 2, e + left * WING_THICK / 2, a + left * WING_THICK / 2]
        wb = min(base, g_end - FOOTING)
        out.append(_quad(*p, wb, top))
    return out


def _culvert(span, walls, heights_fn):
    s0, s1 = walls
    n = max(int(np.ceil((s1 - s0) / 1.0)), 1) + 1
    pts = []
    for s in np.linspace(s0, s1, n):
        c, _t, left, _b, w = span.at(s)
        pts += [c, c + left * w / 2, c - left * w / 2]
    bed = _ground_min(heights_fn, pts)
    floor_top = bed + 0.2
    floor_bottom = floor_top - SLAB_THICK
    out = []
    for s, inward in ((s0, +1), (s1, -1)):
        c, t, left, bottom, w = span.at(s)
        centre = c - t * inward * (WALL_THICK / 2)     # the walls stand outside the opening
        out.append(_box(centre, t, left, WALL_THICK / 2, w / 2, floor_bottom, bottom))
        height = bottom - floor_bottom
        length = max(3.0, 0.6 * height)
        for side in (-1, 1):
            # flared 45 deg away from the opening and outwards
            a = c + left * side * (w / 2)
            d = (-t * inward + left * side) / np.sqrt(2.0)
            e = a + d * length
            nrm = np.array([-d[1], d[0]])
            g_end = _ground_min(heights_fn, [e])
            top = [bottom, max(min(bottom, g_end), floor_top), max(min(bottom, g_end), floor_top), bottom]
            p = [a - nrm * WING_THICK / 2, e - nrm * WING_THICK / 2, e + nrm * WING_THICK / 2, a + nrm * WING_THICK / 2]
            out.append(_quad(*p, floor_bottom, top))
    # invert slab and lintels between the walls
    k = (span.s > s0) & (span.s < s1)
    s = np.concatenate([[s0], span.s[k], [s1]])
    frames = [span.at(x) for x in s]
    for m in range(len(s) - 1):
        (c0, _t0, l0, b0, w0), (c1, _t1, l1, b1, w1) = frames[m], frames[m + 1]
        p = [c0 - l0 * w0 / 2, c1 - l1 * w1 / 2, c1 + l1 * w1 / 2, c0 + l0 * w0 / 2]
        caps = (m == 0, m == len(s) - 2)
        out.append(_quad(*p, floor_bottom, floor_top, slot="bottom", caps=caps))
        for side in (-1, 1):
            e0, e1 = side * (w0 / 2 - LINTEL_THICK / 2), side * (w1 / 2 - LINTEL_THICK / 2)
            g = LINTEL_THICK / 2
            p = [c0 + l0 * (e0 - g), c1 + l1 * (e1 - g), c1 + l1 * (e1 + g), c0 + l0 * (e0 + g)]
            out.append(_quad(*p, [b0 - LINTEL_DEPTH, b1 - LINTEL_DEPTH, b1 - LINTEL_DEPTH, b0 - LINTEL_DEPTH],
                             [b0, b1, b1, b0], caps=caps))
    return out


# -- meshing -------------------------------------------------------------------------------------
_FACES = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))


def mesh_solids(solids, size, origin=(0.0, 0.0, 0.0)):
    """{slot: (positions, normals, uvs, indices)} in BeamNG's frame (minus `origin`), flat shaded, every
    triangle wound counter-clockwise around its outward normal."""
    parts = {}
    off = np.asarray(origin, np.float64)
    for sol in solids:
        c = np.asarray(sol.corners, np.float64)
        P = np.column_stack([c[:, 0] + size / 2.0, c[:, 1] + size / 2.0, c[:, 2]]) - off
        centre = P.mean(axis=0)
        for f, face in enumerate(_FACES):
            if (f == 5 and not sol.caps[0]) or (f == 3 and not sol.caps[1]):
                continue
            q = P[list(face)]
            nrm = np.cross(q[2] - q[0], q[3] - q[1])
            ln = float(np.linalg.norm(nrm))
            if ln < 1e-9:
                continue
            nrm /= ln
            if float(nrm @ (q.mean(axis=0) - centre)) < 0:
                q, nrm = q[::-1], -nrm
            ax = int(np.argmax(np.abs(nrm)))
            if ax == 2:
                uv = q[:, :2]
            else:
                hz = np.array([-nrm[1], nrm[0], 0.0])
                hz /= max(float(np.linalg.norm(hz)), 1e-9)
                uv = np.column_stack([q @ hz, q[:, 2]])
            P_, N_, U_, I_ = parts.setdefault(sol.slot, ([], [], [], []))
            base = sum(len(x) for x in P_)
            P_.append(q)
            N_.append(np.tile(nrm, (4, 1)))
            U_.append(uv / TEX_SCALE)
            I_.append(np.array([[0, 1, 2], [0, 2, 3]]) + base)
    out = {}
    for slot, (P_, N_, U_, I_) in parts.items():
        out[slot] = (np.vstack(P_).astype(np.float32), np.vstack(N_).astype(np.float32),
                     np.vstack(U_).astype(np.float32), np.vstack(I_).astype(np.uint32))
    return out


# -- whole networks -------------------------------------------------------------------------------
def plan_network(network, size, classes, bridge, heights_fn, water_level=None, others=()):
    """[SpanSupports] for every bridge span of a RoadNetwork. `others`: the networks of other Road
    Network nodes as [(network, classes)], for roads passing under."""
    from src.core.roads import road_params
    from src.exporters.beamng import deck_widths
    lst = [(network, classes, True)] + [(n, c, False) for n, c in others if n is not network]
    out = []
    for i, road in enumerate(network.roads):
        spans = getattr(road, "bridges", None) or []
        if not spans or road.heights is None:
            continue
        W = deck_widths(road, road_params(road, classes))
        for k, (a, b) in enumerate(spans):
            sup = plan_span(road, i, k, a, min(b, len(road.points) - 1), W, bridge, heights_fn, water_level,
                            size, lst)
            if sup is not None and sup.solids:
                out.append(sup)
    return out
