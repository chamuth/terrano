"""
Designed junctions of the road layout: diamond interchanges between a highway (A+) and the A road
crossing it, overpasses where two highways cross, (later) roundabouts.

Diamond interchange (right-hand traffic), built in the highway's own frame - arc length s along its
centreline and lateral offset (left of its direction positive):

    crossing road   a straight A road across the highway at s0, ±CROSS_HALF m, on a bridge over it: its
                    profile must clear the highway by `clearance` + the deck (height_floor), the span is
                    forced (forced_bridges); both its ends are open, the A network carries on from them
    off-ramp        leaves the outer edge of the carriageway approaching the junction: a taper (its width
                    grows 0 -> full, Road Architect's slip-junction section S2), a deceleration lane
                    alongside, the gore where it parts from the highway (S3: the separation widens), then
                    an S-curve into a T on the crossing road RAMP_REACH m beyond the highway's edge
    on-ramp         the mirror image after the crossing: from the crossing road through an S-curve and
                    the gore into an acceleration lane alongside, then a taper back into the carriageway
    the other side  the same, mirrored, for the opposite carriageway

Ramps are one-way roads (kind "ramp") whose points run in their direction of travel. Their highway end
joins the highway (start_join / join_road) without being snapped onto its centreline: the profile pins
their height there and lays them on the highway's surface where they run alongside it.
"""
from dataclasses import dataclass

import numpy as np

from src.core.roads import Road, Junction, resample_polyline

CROSS_HALF = 220.0          # m: the crossing road runs this far either side of the highway
RAMP_REACH = 60.0           # m beyond the highway's paved edge: where the ramps meet the crossing road
TAPER = 70.0                # m: ramp width 0 -> full beside the carriageway
DECEL = 100.0               # m: deceleration lane alongside before the gore
ACCEL = 200.0               # m: acceleration lane alongside after the gore
MERGE_TAPER = 80.0          # m: the acceleration lane narrows into the carriageway
GORE = 60.0                 # m: the ramp parts from the carriageway (separation 0 -> GORE_GAP)
GORE_GAP = 3.0              # m of separation at the gore's nose
# m (along the highway) of the S-curve between the gore and the crossing road: it climbs to the crossing
# road's bridge approach (~5-10 m above the highway) at the ramp grade; at 120 m the ramps couldn't
CURVE = 200.0
SITE_STEP = 100.0           # m between candidate sites
SITE_END_GAP = 700.0        # m: no interchange this close to a highway's end
MIN_SITE_RADIUS = 600.0     # m: the highway may not curve tighter than this around a site
MAX_SITE_GRADE = 0.03       # rise/run of the ground along the highway around a site
SITE_MAX_RELIEF = 8.0       # m the ground there may stray from that grade (the profile cuts and fills it)
SITE_SPAN = 560.0           # m either side of s0 the ramps need


@dataclass
class InterchangeParams:
    enabled: bool = True
    spacing: float = 3000.0      # m between interchanges along a highway
    clearance: float = 5.5       # m under the crossing road's deck
    deck_depth: float = 1.5      # m (BridgeParams.deck_depth)
    ramp_width: float = 4.5      # m: one lane and its paved shoulders
    ramp_grade: float = 0.07     # rise/run


class Frame:
    """A polyline's moving frame: points, tangents and left normals by arc length."""

    def __init__(self, points):
        self.pts = np.asarray(points, np.float64)
        seg = np.linalg.norm(np.diff(self.pts, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(seg)])
        t = np.gradient(self.pts, axis=0)
        self.t = t / np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        self.length = float(self.s[-1])

    def at(self, s):
        s = np.clip(np.asarray(s, np.float64), 0.0, self.length)
        p = np.column_stack([np.interp(s, self.s, self.pts[:, 0]), np.interp(s, self.s, self.pts[:, 1])])
        t = np.column_stack([np.interp(s, self.s, self.t[:, 0]), np.interp(s, self.s, self.t[:, 1])])
        t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        return p, t, np.column_stack([-t[:, 1], t[:, 0]])

    def world(self, s, lat):
        """World points at arc lengths s and lateral offsets lat (left positive)."""
        p, _t, n = self.at(s)
        return p + n * np.reshape(np.asarray(lat, np.float64), (-1, 1))

    def curvature(self, window=40.0):
        """|curvature| (1/m) per sample, measured over `window` m."""
        ang = np.unwrap(np.arctan2(self.t[:, 1], self.t[:, 0]))
        a = lambda q: np.interp(np.clip(q, 0.0, self.length), self.s, ang)  # noqa: E731
        return np.abs(a(self.s + window / 2) - a(self.s - window / 2)) / window


def _smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def _bezier(p0, p1, p2, p3, n):
    t = np.linspace(0.0, 1.0, n)[:, None]
    return (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3


def site_scores(frame, grid, targets, hw_width):
    """Candidate interchange sites along a highway: [(s0, score)] at SITE_STEP, where the highway is
    straight and gentle enough, away from its ends and water, with room for the crossing road inside
    the map. The score grows with the A destinations / settlement gates near the site."""
    if frame.length < 2 * SITE_END_GAP:
        return []
    curv = frame.curvature(SITE_SPAN)
    half = grid.size / 2.0
    out = []
    for s0 in np.arange(SITE_END_GAP, frame.length - SITE_END_GAP + 1e-6, SITE_STEP):
        sel = np.abs(frame.s - s0) <= SITE_SPAN
        if curv[sel].max() > 1.0 / MIN_SITE_RADIUS:
            continue
        c, _t, n = frame.at([s0])
        ends = np.vstack([c + n * CROSS_HALF, c - n * CROSS_HALF])
        if np.abs(ends).max() > half - 2.0 * grid.cell:
            continue
        # The ground along the span: its overall grade, and how far it strays from that line (the
        # highway's profile smooths the rest out with cuts and fills)
        u = np.linspace(-SITE_SPAN, SITE_SPAN, 25)
        span = frame.world(s0 + u, np.zeros(25))
        rc = grid.world_to_cell(span)
        h = grid.heights[rc[:, 0], rc[:, 1]]
        slope, icpt = np.polyfit(u, h, 1)
        if abs(slope) > MAX_SITE_GRADE or np.abs(h - (slope * u + icpt)).max() > SITE_MAX_RELIEF:
            continue
        across = np.vstack([c + n * d for d in np.linspace(-CROSS_HALF, CROSS_HALF, 15)])
        rc2 = grid.world_to_cell(np.vstack([span, across]))
        if grid.water is not None and grid.water[rc2[:, 0], rc2[:, 1]].max() > 0.3:
            continue            # ramps don't bridge: keep interchanges off rivers and lakes
        if grid.mask is not None and grid.mask[rc2[:, 0], rc2[:, 1]].min() < 0.5:
            continue
        score = 1e-3
        for q in targets:
            d = float(np.hypot(*(np.asarray(q) - c[0])))
            score += np.exp(-d / 800.0)
        out.append((float(s0), score))
    return out


def pick_sites(cands, spacing, count):
    """Greedy best-first picks at least `spacing` apart."""
    out = []
    for s0, _score in sorted(cands, key=lambda c: -c[1]):
        if len(out) >= count:
            break
        if all(abs(s0 - o) >= spacing for o in out):
            out.append(s0)
    return sorted(out)


def _ramp_path(frame, s0, sgn, direction, hw, ramp_w, step=2.0):
    """
    One ramp in world coordinates with its per-sample widths: sgn = -1 for the ramps on the highway's
    right (serving the carriageway that runs with the centreline), +1 on its left; direction "off" (from
    the carriageway to the crossing road) or "on". Returns (points in travel order, widths, info).
    """
    edge = hw.width / 2.0 - hw.hard_shoulder          # the outer lane's edge line, from the centreline
    d_term = hw.width / 2.0 + RAMP_REACH              # where the ramp meets the crossing road
    # Along the highway: u = distance from s0 towards the far end of the ramp (always positive);
    # the off-ramp of the forward carriageway (right side) lies before s0, i.e. s = s0 - u
    toward = -1.0 if (sgn < 0) == (direction == "off") else 1.0     # s = s0 + toward * u
    if direction == "off":
        alongside = TAPER + DECEL
        taper = TAPER
    else:
        alongside = MERGE_TAPER + ACCEL
        taper = MERGE_TAPER
    u_gore = CURVE                                    # gore ends (S-curve starts) here
    u_side = u_gore + GORE                            # alongside part ends / gore starts here
    u_far = u_side + alongside                        # the ramp leaves / joins the carriageway here
    # Alongside + gore: sample u from u_far down to u_gore
    u = np.arange(u_far, u_gore, -step)
    w = np.full(len(u), ramp_w)
    k = (u_far - u) / taper
    w = np.where(u > u_far - taper, ramp_w * _smooth(k), w)
    gap = GORE_GAP * _smooth((u_side - u) / GORE)
    lat = edge + w / 2.0 + gap
    side_pts = frame.world(s0 + toward * u, sgn * lat)
    # S-curve from the gore's nose to the crossing road, ending square to it
    p0 = frame.world([s0 + toward * u_gore], [sgn * (edge + ramp_w / 2.0 + GORE_GAP)])[0]
    p3 = frame.world([s0], [sgn * d_term])[0]
    _c, t0, _n = frame.at([s0 + toward * u_gore])
    _c, t3, _n = frame.at([s0])
    away = -toward                                    # direction of travel along the highway at the gore
    h = 0.45 * u_gore
    curve = _bezier(p0, p0 + t0[0] * away * h, p3 - t3[0] * away * h, p3, 40)[1:]
    pts = np.vstack([side_pts, curve])
    widths = np.concatenate([w, np.full(len(curve), ramp_w)])
    s_side = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(side_pts, axis=0), axis=1))])
    s_al = float(s_side[-1])
    s_gore = float(np.interp(-u_side, -u, s_side))         # where the gore starts along the side part
    total = float(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1)))
    if direction == "off":
        # alongside: [0, gore start]; gore: [gore start, alongside end] (separation 0 -> GORE_GAP)
        info = {"alongside": (0.0, s_gore), "gore": (s_gore, s_al), "taper": (0.0, taper)}
    else:
        pts, widths = pts[::-1], widths[::-1]
        info = {"alongside": (total - s_gore, total), "gore": (total - s_al, total - s_gore),
                "taper": (total - taper, total)}
    info.update(side=int(sgn), gore_gap=GORE_GAP)
    # Resample evenly (the profile resamples anyway), widths along
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    dense = resample_polyline(pts, step)
    sd = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(dense, axis=0), axis=1))])
    return dense, np.interp(sd, s, widths), info


def build_diamond(hw_index, hw_road, s0, hw, a_params, ip):
    """(crossing Road, [ramp Roads], highway barrier gaps, Junction) of a diamond interchange at arc
    length s0 of highway road `hw_road` (class params `hw`). Indices of the crossing road and ramps are
    filled in by the caller (ramps join the crossing road, which is added first)."""
    frame = Frame(hw_road.points)
    c, _t, n = frame.at([s0])
    c, n = c[0], n[0]
    cross_pts = resample_polyline(np.vstack([c - n * CROSS_HALF, c + n * CROSS_HALF]), 2.0)
    # the deck reaches past the highway's shoulder by the abutment the carving lays under its ends
    # (road_carving.ABUTMENT) and a margin, so the highway's own surface never cuts into the abutments
    span = hw.width / 2.0 + hw.shoulder + 6.0
    crossing = Road("A", cross_pts, source="interchange")
    crossing.forced_bridges = [(CROSS_HALF - span, CROSS_HALF + span)]
    crossing.height_floor = [(CROSS_HALF - span, CROSS_HALF + span,
                              ("over", hw_index, ip.clearance + ip.deck_depth))]
    crossing.meta = {"interchange": True}
    ramps, gaps = [], []
    for sgn in (-1.0, 1.0):
        for direction in ("off", "on"):
            pts, widths, info = _ramp_path(frame, s0, sgn, direction, hw, ip.ramp_width)
            r = Road("A", pts, source="interchange", kind="ramp", one_way=True, lanes=1)
            r.width = float(ip.ramp_width)
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
            # widths by arc length (the profile resamples the points; apply_tapers maps it back)
            r.meta = dict(info, direction=direction, width_profile=(s.tolist(), np.asarray(widths).tolist()),
                          max_grade=float(ip.ramp_grade))
            # the barrier along the ramp starts once the ramp has its full width (over the taper the
            # highway's own barrier stays) and stops where it meets the crossing road
            end_len = float(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1)))
            t0, t1 = info["taper"]
            if direction == "off":
                r.barrier_gaps = [(t0 - 1.0, t1, 0), (end_len - 20.0, end_len + 1.0, 0)]
            else:
                r.barrier_gaps = [(-1.0, 20.0, 0), (t0, t1 + 1.0, 0)]
            ramps.append((r, direction))
            # the highway's barrier on that side opens beside the ramp's full-width lane and the gore
            toward = -1.0 if (sgn < 0) == (direction == "off") else 1.0
            taper = TAPER if direction == "off" else MERGE_TAPER
            u_far = CURVE + GORE + (TAPER + DECEL if direction == "off" else MERGE_TAPER + ACCEL) - taper
            a, b = sorted((s0 + toward * u_far, s0 + toward * CURVE))
            gaps.append((a, b, int(sgn)))
    junction = Junction("interchange", (float(c[0]), float(c[1])), [hw_index],
                        {"s0": float(s0), "normal": [float(n[0]), float(n[1])]})
    return crossing, ramps, gaps, junction


def _segment_crossings(a_pts, b_pts):
    """[(arc length on a, arc length on b, point)] where polylines a and b cross."""
    out = []
    sa = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(a_pts, axis=0), axis=1))])
    sb = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(b_pts, axis=0), axis=1))])
    from scipy.spatial import cKDTree
    mid_b = 0.5 * (b_pts[:-1] + b_pts[1:])
    seg_b = np.linalg.norm(np.diff(b_pts, axis=0), axis=1)
    tree = cKDTree(mid_b)
    reach = float(seg_b.max()) if len(seg_b) else 1.0
    for i in range(len(a_pts) - 1):
        p1, p2 = a_pts[i], a_pts[i + 1]
        for j in tree.query_ball_point(0.5 * (p1 + p2), reach + np.linalg.norm(p2 - p1)):
            q1, q2 = b_pts[j], b_pts[j + 1]
            d1, d2 = p2 - p1, q2 - q1
            den = d1[0] * d2[1] - d1[1] * d2[0]
            if abs(den) < 1e-12:
                continue
            w = q1 - p1
            t = (w[0] * d2[1] - w[1] * d2[0]) / den
            u = (w[0] * d1[1] - w[1] * d1[0]) / den
            if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
                out.append((sa[i] + t * (sa[i + 1] - sa[i]), sb[j] + u * (sb[j + 1] - sb[j]), p1 + d1 * t))
    return out


def add_overpasses(roads, over_index, under_index, under_width, ip):
    """Where road `over_index` crosses road `under_index` (two highways), the first bridges the second:
    a forced span and a height floor clearing it. Returns the number of crossings."""
    over, under = roads[over_index], roads[under_index]
    fo, fu = Frame(over.points), Frame(under.points)
    hits = _segment_crossings(np.asarray(over.points), np.asarray(under.points))
    for s_over, s_under, _p in hits:
        # clear of the lower road's surface and shoulder plus the abutments, measured across it: an
        # oblique crossing needs a longer span along the upper road
        sin_a = abs(float(np.cross(fo.at([s_over])[1][0], fu.at([s_under])[1][0])))
        half = (under_width / 2.0 + 7.5) / max(sin_a, 0.35)
        over.forced_bridges.append((s_over - half, s_over + half))
        over.height_floor.append((s_over - half, s_over + half, ("over", under_index, ip.clearance + ip.deck_depth)))
    return len(hits)


# ---------------------------------------------------------------------------
# Crossroads and roundabouts
# ---------------------------------------------------------------------------

@dataclass
class JunctionParams:
    crossroads_snap: float = 25.0     # m: a T this close to one on the other side of its road meets it there
    roundabout_share: float = 0.0     # 0..1 of the eligible junctions that become roundabouts
    roundabout_radius: float = 18.0   # m to the middle of the ring's lane
    ring_width: float = 6.0           # m: the ring's paved width (one wide lane)
    seed: int = 0


ROUNDABOUT_SPACING = 150.0     # m between a roundabout and any other junction
ROUNDABOUT_MAX_SLOPE = 0.08    # rise/run of the ground under it (the ring is carved level)


def _circle_cross(a, b, q, r):
    """Point where segment a (outside) -> b (inside) crosses the circle (q, r)."""
    d = b - a
    f = a - q
    A, B, C = float(d @ d), float(2 * f @ d), float(f @ f - r * r)
    disc = max(B * B - 4 * A * C, 0.0)
    t = (-B - np.sqrt(disc)) / (2 * A) if A > 1e-12 else 0.0
    return a + d * float(np.clip(t, 0.0, 1.0))


def _junction_points(roads):
    """Where roads meet: the joining ends of roads (T-junction mouths and continuations)."""
    out = []
    for r in roads:
        if r.join_road is not None and len(r.points):
            out.append(np.asarray(r.points[-1], np.float64))
        if r.start_join is not None and len(r.points):
            out.append(np.asarray(r.points[0], np.float64))
    return out


def roundabout_sites(roads, junctions, grid, jp, rng):
    """[(point, parent index, [child indices])] of the junctions turned into roundabouts: A/A and A/B
    T-junctions and crossroads on level ground, away from other junctions, the map edge and the
    parent's ends, each drawn with probability `roundabout_share`."""
    if jp.roundabout_share <= 0:
        return []
    R = jp.roundabout_radius
    cands, in_x = [], set()
    for jn in junctions:
        if jn.kind == "X":
            j, a, b = jn.roads[:3]
            in_x |= {a, b}
            cands.append((np.asarray(jn.pos, np.float64), j, [a, b]))
    for k, r in enumerate(roads):
        if k in in_x or r.join_road is None or r.join_kind != "T" or r.kind != "road":
            continue
        cands.append((np.asarray(r.points[-1], np.float64), r.join_road, [k]))
    others = _junction_points(roads)
    half = grid.size / 2.0
    out = []
    for q, j, kids in cands:
        parent = roads[j]
        if parent.kind != "road" or parent.source in ("interchange", "highway", "settlement") or \
                parent.cls not in ("A", "B"):
            continue
        if not all(roads[k].cls in ("A", "B") and roads[k].kind == "road" for k in kids):
            continue
        if "A" not in {parent.cls} | {roads[k].cls for k in kids}:
            continue                    # A/A or A/B junctions only
        if np.abs(q).max() > half - 4 * R:
            continue
        d_par = np.hypot(*(parent.points - q).T)
        if d_par[0] < 3 * R or d_par[-1] < 3 * R:
            continue
        if any(roads[k].length() < 4 * R for k in kids):
            continue
        if any(1.0 < np.hypot(*(p - q)) < ROUNDABOUT_SPACING for p in others):
            continue
        ring = np.vstack([q + 1.5 * R * np.array([np.cos(a), np.sin(a)])
                          for a in np.linspace(0, 2 * np.pi, 12, endpoint=False)] + [q])
        rc = grid.world_to_cell(ring)
        h = grid.heights[rc[:, 0], rc[:, 1]]
        if np.ptp(h) / (3.0 * R) > ROUNDABOUT_MAX_SLOPE:
            continue
        if any(np.hypot(*(q - o[0])) < ROUNDABOUT_SPACING for o in out):
            continue
        if rng.rand() >= jp.roundabout_share:
            continue
        out.append((q, j, kids))
    return out


def build_roundabout(roads, junctions, q, j, kids, jp):
    """
    Turn the junction at q (children `kids` meeting road j) into a roundabout, in place: a ring road
    (kind "ring", one way, counter-clockwise for right-hand traffic) around q; road j is cut where it
    enters the ring and its far part becomes a new road starting on the ring; the children are cut
    back to the ring and join it. Joins onto road j's far part move to the new road. Returns the
    Junction, or None where the roads don't leave room for it.
    """
    from src.core.roads import nearest_on_polyline
    R, w = jp.roundabout_radius, jp.ring_width
    parent = roads[j]
    pts = np.asarray(parent.points, np.float64)
    inside = np.flatnonzero(np.hypot(*(pts - q).T) < R)
    if not len(inside) or inside[0] == 0 or inside[-1] >= len(pts) - 1:
        return None
    a, b = int(inside[0]), int(inside[-1])
    p1 = np.vstack([pts[:a], _circle_cross(pts[a - 1], pts[a], q, R)])
    p2 = np.vstack([_circle_cross(pts[b + 1], pts[b], q, R), pts[b + 1:]])
    arms = [p1[-1], p2[0]]
    cut_kids = []
    for k in kids:
        kp = np.asarray(roads[k].points, np.float64)
        out_idx = np.flatnonzero(np.hypot(*(kp - q).T) >= R)
        if not len(out_idx) or out_idx[-1] >= len(kp) - 1 or out_idx[-1] < 1:
            return None
        last = int(out_idx[-1])
        cut = np.vstack([kp[:last + 1], _circle_cross(kp[last], kp[last + 1], q, R)])
        cut_kids.append((k, cut))
        arms.append(cut[-1])
    # The loop's seam goes in the middle of the widest gap between the arms
    ang = np.sort(np.mod([np.arctan2(p[1] - q[1], p[0] - q[0]) for p in arms], 2 * np.pi))
    gaps = np.diff(np.concatenate([ang, [ang[0] + 2 * np.pi]]))
    a0 = ang[int(np.argmax(gaps))] + gaps.max() / 2.0
    n = max(24, int(np.ceil(2 * np.pi * R / 2.0)))
    th = a0 + np.linspace(0.0, 2 * np.pi, n + 1)            # counter-clockwise, closed
    ring_pts = q + R * np.column_stack([np.cos(th), np.sin(th)])
    ring_pts[-1] = ring_pts[0]
    ring = Road(parent.cls, ring_pts, source="roundabout", kind="ring", one_way=True, lanes=1)
    ring.width = float(w)
    ring.meta = {"centre": [float(q[0]), float(q[1])], "radius": float(R)}
    ri = len(roads)
    roads.append(ring)
    far = Road(parent.cls, p2, source=parent.source, join_road=parent.join_road, join_kind=parent.join_kind,
               start_join=ri, start_kind="T")
    far.width = parent.width
    pi2 = len(roads)
    roads.append(far)
    s_all = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    split_s = float(s_all[a])
    parent.points, parent.join_road, parent.join_kind = p1, ri, "T"
    for k, cut in cut_kids:
        roads[k].points, roads[k].join_road, roads[k].join_kind = cut, ri, "T"
    # Joins onto the parent beyond the roundabout now meet its far part
    for k, r in enumerate(roads):
        if k in (j, ri, pi2) or k in kids:
            continue
        for attr, end in (("join_road", -1), ("start_join", 0)):
            if getattr(r, attr) != j or not len(r.points):
                continue
            _p, param = nearest_on_polyline(pts, r.points[end])
            i0 = int(np.clip(np.floor(param), 0, len(pts) - 2))
            s_at = s_all[i0] + (param - i0) * (s_all[i0 + 1] - s_all[i0])
            if s_at > split_s:
                setattr(r, attr, pi2)
    for jn in junctions:
        if jn.kind == "X" and jn.roads[0] == j and set(jn.roads[1:3]) <= set(kids):
            jn.kind = "merged"
    return Junction("roundabout", (float(q[0]), float(q[1])), [ri, j, pi2] + list(kids), {"radius": float(R)})
