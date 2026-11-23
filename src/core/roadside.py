"""
Roadside objects along road networks: guardrails, utility poles, curve warning signs, speed
limit signs, junction lamps and delineator posts.

Everything is placed along the roads' resampled centrelines (from RoadNetworkEntity.network):
- lateral positions are measured from the centreline (left = +normal of the travel direction)
- guardrails go where the ground beyond the shoulder drops away (sampled from the carved
  heightmap), on the outside of tight curves with a drop, and along bridges. They are
  chained segments (yaw and pitch follow the road) at the road's height.
- signs face the traffic they are for: on the right of the travel direction, turned to face
  oncoming drivers.

Orientation convention (matches BeamNG, checked against stock guardrail chains): row 0 of
an object's rotation matrix is its local X axis in world space, so yaw = atan2(dy, dx) of
the travel direction lays a model's X axis along the road. Guardrail models have their beam
(the face traffic hits) on local -Y and the posts behind it (stock italy_guardrails_*), so each
rail is turned until -Y points at the road.
"""
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

from src.core.roads import ROAD_CLASSES, road_params
from src.core.road_carving import bridge_flags

CATEGORIES = ("Guardrails", "Poles", "Curve Signs", "Speed Signs", "Junction Lamps", "Delineators",
              "Highway Barriers", "Median Barrier", "Narrowing Signs", "Junction Signs")

LAMP_CLEARANCE = 0.5   # m a junction lamp keeps beyond every road's shoulder edge
LAMP_TRIES = 12        # 2 m steps away from the junction mouth before a lamp is dropped

CATEGORY_COLORS = {
    "Highway Barriers": (0.75, 0.8, 0.95, 1.0),
    "Median Barrier": (0.9, 0.9, 0.75, 1.0),
    "Narrowing Signs": (1.0, 0.6, 0.1, 1.0),
    "Junction Signs": (0.2, 0.6, 1.0, 1.0),
    "Guardrails": (0.85, 0.85, 0.9, 1.0),
    "Poles": (0.55, 0.35, 0.2, 1.0),
    "Curve Signs": (1.0, 0.85, 0.1, 1.0),
    "Speed Signs": (0.95, 0.2, 0.2, 1.0),
    "Junction Lamps": (1.0, 1.0, 0.6, 1.0),
    "Delineators": (0.95, 0.95, 0.95, 1.0),
}


@dataclass
class RoadsideParams:
    """Settings for one category (fields unused by a category are ignored)."""
    name: str
    enabled: bool = True
    classes: tuple = ("A", "B")
    spacing: float = 33.0          # poles, delineators, lamps along roads (0 = off)
    offset: float = 1.0            # beyond the shoulder edge (m)
    segment_length: float = 3.25   # guardrails
    min_drop: float = 2.0          # guardrails: ground this far below the road edge
    curve_radius: float = 80.0     # guardrails: outside of curves tighter than this; signs: warn radius
    min_run: float = 20.0          # guardrails
    advance: float = 40.0          # curve signs: distance before the bend
    repeat: float = 1000.0         # speed signs: repeat distance (m)
    count: int = 2                 # lamps per junction


@dataclass
class RoadsideItems:
    """Placed objects of one category (columnar)."""
    xz: np.ndarray = field(default_factory=lambda: np.zeros((0, 2), np.float64))
    z: np.ndarray = field(default_factory=lambda: np.zeros(0))       # NaN: sit on the terrain
    yaw: np.ndarray = field(default_factory=lambda: np.zeros(0))     # radians, travel/along direction
    pitch: np.ndarray = field(default_factory=lambda: np.zeros(0))
    variant: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int16))  # object slot
    length: np.ndarray = field(default_factory=lambda: np.zeros(0))  # guardrail segment length

    def __len__(self):
        return len(self.xz)

    @staticmethod
    def build(rows):
        """rows: list of (x, z, height or nan, yaw, pitch, variant, length)."""
        if not rows:
            return RoadsideItems()
        a = np.asarray(rows, dtype=np.float64)
        return RoadsideItems(a[:, 0:2].copy(), a[:, 2].copy(), a[:, 3].copy(), a[:, 4].copy(),
                             a[:, 5].astype(np.int16), a[:, 6].copy())


@dataclass
class RoadsideSet:
    categories: dict = field(default_factory=dict)   # name -> RoadsideItems
    size: float = 1000.0

    def count(self):
        return sum(len(v) for v in self.categories.values())


def rotation_matrix(yaw, pitch):
    """Row-major 3x3 per item: rows are the local X, Y, Z axes in world (BeamNG) space."""
    yaw = np.asarray(yaw, dtype=np.float64)
    pitch = np.asarray(pitch, dtype=np.float64)
    cy, sy, cp, sp = np.cos(yaw), np.sin(yaw), np.cos(pitch), np.sin(pitch)
    z = np.zeros_like(cy)
    return np.stack([cp * cy, cp * sy, sp, -sy, cy, z, -sp * cy, -sp * sy, cp], axis=-1)


# ---------------------------------------------------------------------------
# Road geometry helpers
# ---------------------------------------------------------------------------

class _RoadGeom:
    def __init__(self, road, params):
        self.road = road
        self.params = params
        self.cls = road.cls
        self.pts = np.asarray(road.points, dtype=np.float64)
        self.h = np.asarray(road.heights, dtype=np.float64)
        seg = np.linalg.norm(np.diff(self.pts, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(seg)])
        t = np.gradient(self.pts, axis=0)
        self.t = t / np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        self.n = np.column_stack([-self.t[:, 1], self.t[:, 0]])  # left of travel
        self.hw = params.width / 2.0
        self.edge = params.width / 2.0 + params.shoulder
        self.shoulder = params.shoulder
        self.divided = bool(getattr(params, "divided", False))
        widths = getattr(road, "widths", None)
        self.w = (np.asarray(widths, np.float64) if widths is not None and len(widths) == len(self.pts)
                  else np.full(len(self.pts), float(params.width)))
        # Divided roads: the median's width per sample (it narrows to nothing where the road continues
        # as an undivided one)
        self.median = None
        if self.divided:
            full = float(params.width)
            self.median = np.clip(params.median_width - (full - self.w), 0.0, params.median_width)
        flags = bridge_flags(road)
        self.bridge = flags if flags is not None else np.zeros(len(self.pts), bool)
        ds = max(float(np.median(seg)) if len(seg) else 1.0, 1e-3)
        self.ds = ds
        # Signed curvature (1/m, + = turning left), smoothed over ~20 m
        ang = np.unwrap(np.arctan2(self.t[:, 1], self.t[:, 0]))
        k = np.gradient(ang, self.s) if len(self.s) > 2 else np.zeros(len(self.s))
        self.k = ndimage.gaussian_filter1d(k, max(10.0 / ds, 1.0), mode="nearest")

    @property
    def length(self):
        return float(self.s[-1])

    def edge_at(self, s):
        """Surface edge + shoulder (m from the centreline) at arc lengths s (tapers included)."""
        return np.interp(np.clip(np.asarray(s, np.float64), 0.0, self.s[-1]), self.s, self.w) / 2.0 + self.shoulder

    def at(self, s):
        """(xz, tangent, normal, height, bridge) interpolated at arc lengths s."""
        s = np.clip(np.asarray(s, dtype=np.float64), 0.0, self.s[-1])
        x = np.interp(s, self.s, self.pts[:, 0])
        z = np.interp(s, self.s, self.pts[:, 1])
        tx = np.interp(s, self.s, self.t[:, 0])
        tz = np.interp(s, self.s, self.t[:, 1])
        nrm = np.maximum(np.hypot(tx, tz), 1e-12)
        tx, tz = tx / nrm, tz / nrm
        h = np.interp(s, self.s, self.h)
        idx = np.clip(np.searchsorted(self.s, s), 0, len(self.s) - 1)
        return (np.column_stack([x, z]), np.column_stack([tx, tz]), np.column_stack([-tz, tx]), h,
                self.bridge[idx])


def _sample(grid, xz, size):
    n = grid.shape[0]
    col = (xz[:, 0] + size / 2.0) / size * (n - 1)
    row = (xz[:, 1] + size / 2.0) / size * (n - 1)
    return ndimage.map_coordinates(grid, [row, col], order=1, mode="nearest")


def _runs(flags):
    f = np.concatenate([[False], np.asarray(flags, bool), [False]])
    d = np.diff(f.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1))


def _fill_gaps(flags, max_gap):
    flags = np.asarray(flags, bool).copy()
    runs = _runs(flags)
    for (a0, b0), (a1, _b1) in zip(runs[:-1], runs[1:]):
        if a1 - b0 - 1 <= max_gap:
            flags[b0:a1] = True
    return flags


def _yaw(t):
    return np.arctan2(t[:, 1], t[:, 0])


class _Context:
    def __init__(self, heightmap, size, roads, mask=None, wet=None, road_distance=None):
        self.hm = np.asarray(heightmap, dtype=np.float32)
        self.size = float(size)
        self.mask = None if mask is None else np.asarray(mask, dtype=np.float32)
        self.wet = wet
        self.road_distance = road_distance
        self.roads = roads  # [(_RoadGeom, RoadNetwork index, network)]
        self.junctions = []  # (xz, parent _RoadGeom, s on parent)
        for geom, _i, network in roads:
            r = geom.road
            if r.join_road is not None and 0 <= r.join_road < len(network.roads) and r.join_kind == "T":
                parent = next((g for g, j, net in roads if net is network and j == r.join_road), None)
                if parent is not None:
                    jp = geom.pts[-1]
                    k = int(np.argmin(np.linalg.norm(parent.pts - jp, axis=1)))
                    self.junctions.append((jp, parent, float(parent.s[k]), geom))
            j = getattr(r, "start_join", None)
            if j is not None and 0 <= j < len(network.roads) and r.start_kind == "T" and r.kind == "road":
                # A road starting on another (the far side of a roundabout): seen from that junction, the
                # same road reversed
                parent = next((g for g, jj, net in roads if net is network and jj == j), None)
                if parent is not None:
                    rev = r.copy()
                    rev.points, rev.heights = r.points[::-1].copy(), np.asarray(r.heights)[::-1].copy()
                    rev.widths = None if r.widths is None else np.asarray(r.widths)[::-1].copy()
                    branch = _RoadGeom(rev, geom.params)
                    jp = branch.pts[-1]
                    k = int(np.argmin(np.linalg.norm(parent.pts - jp, axis=1)))
                    self.junctions.append((jp, parent, float(parent.s[k]), branch))
        self.junction_xz = np.array([j[0] for j in self.junctions]) if self.junctions else np.zeros((0, 2))

    def allowed(self, xz, clearance_from_roads=0.0, avoid_junctions=0.0):
        ok = np.ones(len(xz), bool)
        if len(xz) == 0:
            return ok
        half = self.size / 2.0
        ok &= (np.abs(xz[:, 0]) < half) & (np.abs(xz[:, 1]) < half)
        if self.mask is not None:
            ok &= _sample(self.mask, xz, self.size) > 0.5
        if self.wet is not None:
            ok &= _sample(self.wet.astype(np.float32), xz, self.size) < 0.5
        if clearance_from_roads > 0 and self.road_distance is not None:
            ok &= _sample(self.road_distance, xz, self.size) >= clearance_from_roads
        if avoid_junctions > 0 and len(self.junction_xz):
            d = np.min(np.linalg.norm(xz[:, None, :] - self.junction_xz[None, :, :], axis=2), axis=1)
            ok &= d >= avoid_junctions
        return ok

    def surface_clearance(self, xz):
        """Metres from each point to the nearest road's shoulder edge, by the roads' own per-sample
        widths (junction flares, tapers and ramps included; the road distance field is too coarse to
        see them). Negative = on a road."""
        xz = np.atleast_2d(np.asarray(xz, np.float64))
        best = np.full(len(xz), np.inf)
        for geom, _i, _net in self.roads:
            lo, hi = geom.pts.min(axis=0), geom.pts.max(axis=0)
            reach = float(geom.w.max()) / 2.0 + geom.shoulder + 1.0
            near = np.all((xz >= lo - reach) & (xz <= hi + reach), axis=1)
            if not near.any():
                continue
            a, b = geom.pts[:-1], geom.pts[1:]
            ab = b - a
            L2 = np.maximum(np.sum(ab * ab, axis=1), 1e-12)
            for q in np.flatnonzero(near):
                t = np.clip(np.sum((xz[q] - a) * ab, axis=1) / L2, 0.0, 1.0)
                d = np.linalg.norm(a + ab * t[:, None] - xz[q], axis=1)
                k = int(np.argmin(d))
                w = max(geom.w[k], geom.w[k + 1])     # conservative: a flare peaks sharply at a sample
                best[q] = min(best[q], d[k] - w / 2.0 - geom.shoulder)
        return best


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

def _chain(ctx, geom, side, lat_extra, need, L, min_run, rows, caps=True, face_road=True):
    """
    Rows of a chained barrier along `geom` where `need` (per sample) holds: segments of length L at
    the road's edge (per sample, tapers included) + `lat_extra` on `side` (+1 left / -1 right of travel;
    0 = on the centreline), yaw and pitch along the road, at road height, with end caps (slot 1).
    face_road: right-side rails are turned round so their face (-Y) points at the road.
    """
    for a, b in _runs(need):
        s0, s1 = geom.s[a], geom.s[b]
        if s1 - s0 < min_run:
            continue
        k = int(np.floor((s1 - s0) / L))
        if k < 1:
            continue
        starts = s0 + np.arange(k) * L
        p0, _t0, n0, h0, _ = geom.at(starts)
        p1, _t1, n1, h1, _ = geom.at(starts + L)
        lat0 = side * (geom.edge_at(starts) + lat_extra) if side else 0.0
        lat1 = side * (geom.edge_at(starts + L) + lat_extra) if side else 0.0
        a0 = p0 + n0 * np.reshape(lat0, (-1, 1))
        a1 = p1 + n1 * np.reshape(lat1, (-1, 1))
        mid = 0.5 * (a0 + a1)
        d = a1 - a0
        horiz = np.maximum(np.linalg.norm(d, axis=1), 1e-9)
        yaw = np.arctan2(d[:, 1], d[:, 0])
        pitch = np.arctan2(h1 - h0, horiz)
        flip = side < 0 and face_road
        if flip:  # right side: turn the rail around so its face (-Y) points at the road
            yaw, pitch = yaw + np.pi, -pitch
        hm_mid = 0.5 * (h0 + h1)
        # Rails also run over water (bridges): only the mask limits them (both ends inside it)
        ok = np.ones(len(mid), bool) if ctx.mask is None else \
            (_sample(ctx.mask, a0, ctx.size) > 0.5) & (_sample(ctx.mask, a1, ctx.size) > 0.5)
        chord = np.hypot(horiz, h1 - h0)    # what the segment must span (longer outside curves)
        for m in np.flatnonzero(ok):
            rows.append((mid[m, 0], mid[m, 1], hm_mid[m], yaw[m], pitch[m], 0, chord[m]))
        if not caps:
            continue
        # end caps (slot 1) at both run ends
        for e_pt, e_t, e_h, turn in ((a0[0], d[0], h0[0], 0.0), (a1[-1], d[-1], h1[-1], np.pi)):
            if ctx.mask is not None and _sample(ctx.mask, e_pt[None], ctx.size)[0] <= 0.5:
                continue
            y = float(np.arctan2(e_t[1], e_t[0])) + turn + (np.pi if flip else 0.0)
            rows.append((e_pt[0], e_pt[1], e_h, y, 0.0, 1, 0.0))


def _gap_flags(geom, sides):
    """Per sample: inside one of the road's barrier gaps on any of `sides` (0 = gaps on both sides)."""
    out = np.zeros(len(geom.s), bool)
    for s0, s1, side in getattr(geom.road, "barrier_gaps", None) or []:
        if side in sides or (side == 0 and 2 not in sides):
            out |= (geom.s >= s0) & (geom.s <= s1)
    return out


def _guardrails(ctx, p):
    rows = []
    L = max(p.segment_length, 0.5)
    for geom, _i, _net in ctx.roads:
        if geom.cls not in p.classes or geom.length < L or geom.divided:
            continue        # highways have their own continuous barriers
        lat = geom.edge + p.offset
        for side in (-1.0, 1.0):  # right, left of travel
            # Lowest ground 2-6 m beyond the rail (the clear zone a car could run off into)
            ground = np.min([_sample(ctx.hm, geom.pts + geom.n * (side * (lat + d)), ctx.size)
                             for d in (2.0, 4.0, 6.0)], axis=0)
            drop = (geom.h - geom.hw * 0.02) - ground
            outside = (side * geom.k) < 0  # turning away from this side
            tight = np.abs(geom.k) > 1.0 / max(p.curve_radius, 1.0)
            need = geom.bridge | (drop > p.min_drop) | (outside & tight & (drop > 0.5 * p.min_drop))
            need = _fill_gaps(need, int(np.ceil(10.0 / geom.ds))) & ~_gap_flags(geom, (int(side),))
            _chain(ctx, geom, side, p.offset, need, L, p.min_run, rows)
    return RoadsideItems.build(rows)


def _highway_barriers(ctx, p):
    """Continuous barriers on the outer edges of divided roads (both sides) and on the outer side of
    their ramps, stopping only at the road's barrier gaps (ramp tapers, junction mouths)."""
    rows = []
    L = max(p.segment_length, 0.5)
    for geom, _i, _net in ctx.roads:
        ramp = getattr(geom.road, "kind", "road") == "ramp"
        if not (ramp or (geom.cls in p.classes and geom.divided)) or geom.length < L:
            continue
        for side in ((-1.0,) if ramp else (-1.0, 1.0)):
            need = ~_gap_flags(geom, (int(side),))
            # Offset: beyond the paved edge (the verge shoulder isn't between the rail and the road)
            _chain(ctx, geom, side, p.offset - geom.shoulder, need, L, min(p.min_run, 10.0), rows)
    return RoadsideItems.build(rows)


def _median_barrier(ctx, p):
    """A barrier down the middle of divided roads' medians, ending where the median does."""
    rows = []
    L = max(p.segment_length, 0.5)
    for geom, _i, _net in ctx.roads:
        if not geom.divided or geom.cls not in p.classes or geom.length < L:
            continue
        need = ~_gap_flags(geom, (2,))
        if geom.median is not None:
            need &= geom.median >= p.min_drop     # Min Median: the narrowest median that still gets one
        _chain(ctx, geom, 0.0, 0.0, need, L, min(p.min_run, 10.0), rows, face_road=False)
    return RoadsideItems.build(rows)


def _along(ctx, p, side_fn, avoid_bridges=True, junction_gap=0.0, slot=0, road_clearance=0.0):
    """Objects every p.spacing along roads at edge + offset on the sides chosen by side_fn."""
    rows = []
    if p.spacing <= 0:
        return rows
    for ri, (geom, _i, _net) in enumerate(ctx.roads):
        if geom.cls not in p.classes or geom.length < p.spacing:
            continue
        s = np.arange(p.spacing / 2.0, geom.length, p.spacing)
        xz, t, nrm, _h, br = geom.at(s)
        for side in side_fn(ri):
            pos = xz + nrm * (side * (geom.edge + p.offset))
            ok = ctx.allowed(pos, clearance_from_roads=road_clearance, avoid_junctions=junction_gap)
            if avoid_bridges:
                ok &= ~br
            yaw = _yaw(t) + (0.0 if side < 0 else np.pi)
            for m in np.flatnonzero(ok):
                rows.append((pos[m, 0], pos[m, 1], np.nan, yaw[m], 0.0, slot, 0.0))
    return rows


def _poles(ctx, p, seed):
    rng = np.random.RandomState(seed)
    sides = [(-1.0 if rng.rand() < 0.5 else 1.0,) for _ in ctx.roads]
    return RoadsideItems.build(_along(ctx, p, lambda ri: sides[ri], junction_gap=15.0, road_clearance=1.5))


def _delineators(ctx, p):
    return RoadsideItems.build(_along(ctx, p, lambda ri: (-1.0, 1.0), road_clearance=0.3))


def _sign_rows(ctx, geom, s, forward, lateral, slot):
    """A sign at arc length s for traffic travelling forward (True) or backward along the road."""
    if s < 0 or s > geom.length:
        return None
    xz, t, nrm, _h, br = geom.at([s])
    if br[0]:
        return None
    side = -1.0 if forward else 1.0  # right-hand side of the travel direction
    pos = xz + nrm * (side * lateral)
    if not ctx.allowed(pos, clearance_from_roads=0.5)[0]:
        return None
    travel = _yaw(t)[0] + (0.0 if forward else np.pi)
    # Turned to face oncoming drivers; models differ in which local axis is their front, which
    # the category's Yaw Offset corrects at export
    return (pos[0, 0], pos[0, 1], np.nan, travel + np.pi, 0.0, slot, 0.0)


SERIES_GAP = 150.0  # bends closer than this form one series with a single warning sign


def _curve_signs(ctx, p):
    rows = []
    for geom, _i, _net in ctx.roads:
        if geom.cls not in p.classes or geom.length < 2 * p.advance:
            continue
        lateral = geom.edge + p.offset
        tight = np.abs(geom.k) > 1.0 / max(p.curve_radius, 1.0)
        tight = _fill_gaps(tight, int(np.ceil(15.0 / geom.ds)))
        bends = [(a, b) for a, b in _runs(tight) if geom.s[b] - geom.s[a] >= 10.0]
        if not bends:
            continue
        # Group consecutive bends (e.g. a run of switchbacks) into series
        series = [[bends[0]]]
        for bend in bends[1:]:
            if geom.s[bend[0]] - geom.s[series[-1][-1][1]] < SERIES_GAP:
                series[-1].append(bend)
            else:
                series.append([bend])
        for group in series:
            (a0, b0), (a1, b1) = group[0], group[-1]
            # Travelling forward: warn before the first bend, with its turn direction
            left = float(np.mean(geom.k[a0:b0 + 1])) > 0
            r = _sign_rows(ctx, geom, geom.s[a0] - p.advance, True, lateral, 0 if left else 1)
            if r:
                rows.append(r)
            # Travelling backward: the last bend comes first and turns the other way
            left = float(np.mean(geom.k[a1:b1 + 1])) > 0
            r = _sign_rows(ctx, geom, geom.s[b1] + p.advance, False, lateral, 1 if left else 0)
            if r:
                rows.append(r)
    return RoadsideItems.build(rows)


def _speed_signs(ctx, p):
    rows = []
    slot = {"A": 0, "B": 1, "C": 2, "A+": 3}     # the category's object slots (A+ added last)
    for geom, _i, _net in ctx.roads:
        if geom.cls not in p.classes or geom.length < 80.0 or geom.cls not in slot:
            continue
        lateral = geom.edge + p.offset
        rep = max(p.repeat, 100.0)
        for s in np.arange(30.0, geom.length - 30.0, rep):
            r = _sign_rows(ctx, geom, s, True, lateral, slot[geom.cls])
            if r:
                rows.append(r)
        for s in np.arange(geom.length - 30.0, 30.0, -rep):
            r = _sign_rows(ctx, geom, s, False, lateral, slot[geom.cls])
            if r:
                rows.append(r)
    return RoadsideItems.build(rows)


def _narrowing_signs(ctx, p):
    """'Road narrows' signs for traffic approaching a lane-drop taper (a wider road carrying on as a
    narrower one), `advance` m before it on the right."""
    rows = []
    for geom, _i, _net in ctx.roads:
        road = geom.road
        if geom.cls not in p.classes or getattr(road, "kind", "road") != "road":
            continue
        lateral = geom.edge + p.offset
        if road.taper_end is not None:
            r = _sign_rows(ctx, geom, geom.length - float(road.taper_end[1]) - p.advance, True, lateral, 0)
            if r:
                rows.append(r)
        if road.taper_start is not None:
            r = _sign_rows(ctx, geom, float(road.taper_start[1]) + p.advance, False, lateral, 0)
            if r:
                rows.append(r)
    return RoadsideItems.build(rows)


def _junction_signs(ctx, p):
    """Signs at T-junctions: on the major road `advance` m before each mouth, on the right, a junction
    warning for the side the minor road comes from (slot 0 left, 1 right); on the minor road just
    before the mouth a give-way sign (slot 2); approaching a roundabout a roundabout sign instead
    (slot 3, on the approach)."""
    rows = []
    for jp, parent, s_par, branch in ctx.junctions:
        ring = getattr(parent.road, "kind", "road") == "ring"
        if ring:
            if branch.cls in p.classes:
                r = _sign_rows(ctx, branch, branch.length - parent.hw - p.advance * 0.5, True,
                               branch.edge + p.offset, 3)
                if r:
                    rows.append(r)
            continue
        if parent.cls not in p.classes or getattr(branch.road, "kind", "road") != "road":
            continue
        _xz, t, _n, _h, _br = parent.at([s_par])
        come = branch.pts[max(len(branch.pts) - 6, 0)] - jp        # towards the minor road
        left = float(t[0, 0] * come[1] - t[0, 1] * come[0]) > 0
        lateral = parent.edge + p.offset
        for forward in (True, False):
            s = s_par - p.advance if forward else s_par + p.advance
            on_left = left if forward else not left
            r = _sign_rows(ctx, parent, s, forward, lateral, 0 if on_left else 1)
            if r:
                rows.append(r)
        r = _sign_rows(ctx, branch, branch.length - parent.edge - 3.0, True, branch.edge + p.offset, 2)
        if r:
            rows.append(r)
    return RoadsideItems.build(rows)


def _junction_lamps(ctx, p):
    rows = []
    for jp, parent, s_par, branch in ctx.junctions:
        if parent.cls not in p.classes:
            continue
        count = max(int(p.count), 0)
        if count == 0:
            continue
        xz, t, nrm, _h, _br = parent.at([s_par])
        # Lamps on the far side of the parent road and either side of the junction mouth
        bdir = branch.pts[-2] - branch.pts[-1] if len(branch.pts) > 1 else nrm[0]
        far = -1.0 if float(np.dot(bdir, nrm[0])) > 0 else 1.0  # side opposite the branch
        lateral = parent.edge + p.offset
        offsets = [(0.0, far)] + [(d, -far) for d in (-(branch.edge + 6.0), branch.edge + 6.0)]
        offsets += [(sgn * 20.0 * (k // 2 + 1), far) for k, sgn in enumerate([1, -1] * 4)]
        for along, side in offsets[:count]:
            # Junction mouths flare and ramps start beside one another: a lamp that would stand on
            # any road surface moves away from the mouth (or out from the far edge) until it's clear
            step = np.sign(along)
            for k in range(LAMP_TRIES):
                a_k = along + step * 2.0 * k
                lat_k = lateral + (0.0 if step else 1.0 * k)
                q, tq, nq, _hq, br = parent.at([s_par + a_k])
                pos = q + nq * (side * lat_k)
                if ctx.surface_clearance(pos)[0] >= LAMP_CLEARANCE:
                    break
            else:
                continue
            if br[0] or not ctx.allowed(pos, clearance_from_roads=0.5)[0]:
                continue
            yaw = float(_yaw(tq)[0]) + (np.pi if side > 0 else 0.0)
            rows.append((pos[0, 0], pos[0, 1], np.nan, yaw, 0.0, 0, 0.0))
    # Optional lamps along roads
    if p.spacing > 0:
        rows += _along(ctx, p, lambda ri: (-1.0,), road_clearance=0.5)
    return RoadsideItems.build(rows)


def place_roadside(heightmap, size, road_entities, params, seed=1, mask=None, wet=None, road_distance=None):
    """
    heightmap: final (carved) heights, CPU (n, n). road_entities: RoadNetworkEntity-like objects
    with `network` and `class_params()`. params: {category: RoadsideParams}.
    """
    roads = []
    for ent in road_entities:
        classes = ent.class_params()
        for i, r in enumerate(ent.network.roads):
            if r.heights is None or len(r.points) < 3 or r.cls not in classes or not classes[r.cls].enabled:
                continue
            roads.append((_RoadGeom(r, road_params(r, classes)), i, ent.network))
    ctx = _Context(heightmap, size, roads, mask, wet, road_distance)
    out = RoadsideSet(size=float(size))
    builders = {
        "Guardrails": lambda p: _guardrails(ctx, p),
        "Poles": lambda p: _poles(ctx, p, seed),
        "Curve Signs": lambda p: _curve_signs(ctx, p),
        "Speed Signs": lambda p: _speed_signs(ctx, p),
        "Junction Lamps": lambda p: _junction_lamps(ctx, p),
        "Delineators": lambda p: _delineators(ctx, p),
        "Highway Barriers": lambda p: _highway_barriers(ctx, p),
        "Median Barrier": lambda p: _median_barrier(ctx, p),
        "Narrowing Signs": lambda p: _narrowing_signs(ctx, p),
        "Junction Signs": lambda p: _junction_signs(ctx, p),
    }
    for name in CATEGORIES:
        p = params.get(name)
        if p is None or not p.enabled:
            continue
        out.categories[name] = builders[name](p)
    return out
