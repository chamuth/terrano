"""
Procedural road network layout and vertical profiles.

Layout (2D):
  1. A coarse routing grid (Gaussian-prefiltered heightmap at `routing_res`).
  2. Per class, a directed graph over the grid. Edge cost = length * (1 + k*(grade/max)^2),
     x100 above the class's max grade (so switchbacks emerge on steep slopes), and x20
     outside the parent mask. Larger move sets (8/16/32 directions) allow straighter roads.
  3. Destinations: seeded Poisson-disk samples scored by terrain suitability, plus
     map-edge entries for A roads ("through roads") and manually pinned destinations.
  4. Hierarchical routing: manual roads seed the network; A destinations join the growing
     A network (Prim order); then each B, then each C destination joins the nearest point
     of the whole network. One multi-source Dijkstra per route, so a route ends at its
     first contact with the network: clean T-junctions, no crossings.
  5. Paths are smoothed (ends pinned) and the junction end snapped onto the parent road.

Profiles (heights): terrain sampled along each road, Gaussian-smoothed, clamped to the
class's max grade, with junction ends pinned to the parent road's height.
"""
from dataclasses import replace

import numpy as np
from scipy import ndimage as sp_ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from src.core.roads import (Road, Destination, RoadNetwork, Junction, world_to_pixel, pixel_to_world,
                            resample_polyline, spline_through, nearest_on_polyline,
                            value_at_param, road_params, ROAD_CLASSES, class_rank)

# Primitive move vectors (gcd 1) for each neighbourhood size
_OFFSETS_8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
_OFFSETS_16 = _OFFSETS_8 + [(dr, dc) for dr, dc in
                            [(1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)]]
_OFFSETS_32 = _OFFSETS_16 + [(sr * a, sc * b) for a, b in [(1, 3), (3, 1), (2, 3), (3, 2)]
                             for sr in (1, -1) for sc in (1, -1)]
OFFSETS = {8: _OFFSETS_8, 16: _OFFSETS_16, 32: _OFFSETS_32}

STEEP_PENALTY = 100.0
OUTSIDE_MASK_PENALTY = 20.0
MANUAL_ROAD_SPACING = 2.0  # metres between samples of manual road curves (layout stage)


def _noop():
    pass


class RoutingGrid:
    def __init__(self, heightmap, size, res, mask=None, water=None, water_cost=0.0):
        hm = np.asarray(heightmap, dtype=np.float64)
        n = hm.shape[0]
        res = int(min(res, n))
        factor = n / res
        if factor > 1:
            hm = sp_ndimage.gaussian_filter(hm, sigma=factor / 2.0)
        self.heights = sp_ndimage.zoom(hm, res / n, order=1) if res != n else hm
        self.res = self.heights.shape[0]
        self.size = float(size)
        self.cell = self.size / (self.res - 1)
        if mask is not None:
            m = np.asarray(mask, dtype=np.float64)
            self.mask = np.clip(sp_ndimage.zoom(m, self.res / m.shape[0], order=1), 0, 1) \
                if m.shape[0] != self.res else np.clip(m, 0, 1)
        else:
            self.mask = None
        # Water fraction per cell (0..1): routing pays `water_cost` x length to cross it
        self.water = None
        self.water_cost = float(water_cost)
        if water is not None and self.water_cost > 0:
            w = np.asarray(water, dtype=np.float64)
            w = sp_ndimage.zoom(w, self.res / w.shape[0], order=1) if w.shape[0] != self.res else w
            w = np.clip(w[:self.res, :self.res], 0, 1)
            self.water = w if w.any() else None

    def cell_to_world(self, rc):
        rc = np.asarray(rc, dtype=np.float64)
        # (row, col) -> (x, z)
        return pixel_to_world(rc[..., ::-1], self.size, self.res)

    def world_to_cell(self, xz):
        cr = world_to_pixel(xz, self.size, self.res)
        rc = np.rint(cr[..., ::-1]).astype(np.int64)
        return np.clip(rc, 0, self.res - 1)


MAX_CONTOUR_MOVE = 8


def contour_moves(grid, max_grade, neighborhood=32):
    """
    Extra shallow moves (1, k) for k = 4..K, so roads can climb steep slopes at their max
    grade (switchbacks). A move at angle a to the contour climbs slope*sin(a); with the
    32-direction set the shallowest non-flat move is 18.4 deg, too steep for e.g. a 6% road
    on a 30% slope. K is chosen from the terrain's 90th-percentile slope (0 on gentle terrain).
    """
    gy, gx = np.gradient(grid.heights, grid.cell)
    steep = float(np.percentile(np.hypot(gx, gy), 90))
    if steep <= max_grade:
        return []
    angle = np.arcsin(min(1.0, max_grade / steep))
    k_max = int(min(MAX_CONTOUR_MOVE, np.ceil(1.0 / max(np.tan(angle), 1e-6))))
    moves = []
    first_k = {8: 2, 16: 3, 32: 4}[neighborhood]  # shallowest (1, k) not in the base set
    for k in range(first_k, k_max + 1):
        for a, b in ((1, k), (k, 1)):
            moves += [(sa * a, sb * b) for sa in (1, -1) for sb in (1, -1)]
    return moves


BLOCKED_COST = 1e7      # per metre: cells a class may not enter (a highway it can't cross at grade)


def build_graph(grid, params, blocked=None):
    """Directed routing graph for one road class (CSR, node = row*res + col). blocked: optional bool
    (res, res) grid of cells the route must not enter (crossing them costs BLOCKED_COST per metre, so a
    path through them is only found when there is no other, and callers reject it)."""
    H = grid.heights
    R = grid.res
    idx = np.arange(R * R).reshape(R, R)
    max_grade = max(params.max_grade, 1e-3)
    srcs, dsts, costs = [], [], []
    for dr, dc in OFFSETS[params.neighborhood] + contour_moves(grid, max_grade, params.neighborhood):
        r0, r1 = max(0, -dr), R - max(0, dr)
        c0, c1 = max(0, -dc), R - max(0, dc)
        if r1 <= r0 or c1 <= c0:
            continue
        src = idx[r0:r1, c0:c1]
        dst = idx[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
        length = grid.cell * float(np.hypot(dr, dc))
        steps = max(abs(dr), abs(dc))
        if steps > 1:
            # Long moves: check the grade at every cell step so they can't hop over ridges
            rr, cc = np.meshgrid(np.arange(r0, r1, dtype=np.float64),
                                 np.arange(c0, c1, dtype=np.float64), indexing="ij")
            prev = H[r0:r1, c0:c1]
            grade = np.zeros_like(prev)
            for s in range(1, steps + 1):
                if s == steps:
                    cur = H[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
                else:
                    cur = sp_ndimage.map_coordinates(H, [rr + dr * s / steps, cc + dc * s / steps], order=1)
                grade = np.maximum(grade, np.abs(cur - prev))
                prev = cur
            grade = grade / (length / steps)
        else:
            grade = np.abs(H[r0 + dr:r1 + dr, c0 + dc:c1 + dc] - H[r0:r1, c0:c1]) / length
        cost = length * (1.0 + params.grade_weight * (grade / max_grade) ** 2)
        cost = np.where(grade > max_grade, cost * STEEP_PENALTY, cost)
        if grid.mask is not None:
            m = 0.5 * (grid.mask[r0:r1, c0:c1] + grid.mask[r0 + dr:r1 + dr, c0 + dc:c1 + dc])
            cost = cost * (1.0 + (OUTSIDE_MASK_PENALTY - 1.0) * (1.0 - m))
        if grid.water is not None:
            w = np.maximum(grid.water[r0:r1, c0:c1], grid.water[r0 + dr:r1 + dr, c0 + dc:c1 + dc])
            cost = cost * (1.0 + grid.water_cost * w)
        if blocked is not None:
            hit = blocked[r0 + dr:r1 + dr, c0 + dc:c1 + dc] | blocked[r0:r1, c0:c1]
            if steps > 1:
                rr, cc = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing="ij")
                for s in range(1, steps):
                    hit = hit | blocked[np.rint(rr + dr * s / steps).astype(int), np.rint(cc + dc * s / steps).astype(int)]
            cost = np.where(hit, length * BLOCKED_COST, cost)
        srcs.append(src.ravel())
        dsts.append(dst.ravel())
        costs.append(cost.ravel())
    return csr_matrix((np.concatenate(costs), (np.concatenate(srcs), np.concatenate(dsts))),
                      shape=(R * R, R * R))


# ---------------------------------------------------------------------------
# Destinations
# ---------------------------------------------------------------------------

def _suitability(grid, cls):
    H = grid.heights
    gy, gx = np.gradient(H, grid.cell)
    slope = sp_ndimage.gaussian_filter(np.hypot(gx, gy), 1.5)
    hn = (H - H.min()) / max(float(np.ptp(H)), 1e-6)
    if cls in ("A+", "A"):
        score = np.exp(-slope / 0.05) * (1.2 - hn)
    elif cls == "B":
        score = np.exp(-slope / 0.10) * (1.1 - 0.5 * hn)
    else:  # C: remote/high spots are fine, cliffs are not
        score = np.exp(-slope / 0.40) * (0.3 + hn)
    if grid.mask is not None:
        score = score * (grid.mask > 0.5)
    if grid.water is not None:
        score = score * (grid.water < 0.05)  # no destinations in lakes or rivers
    return np.clip(score, 0.0, None)


def _poisson_pick(rng, cells_score, count, min_dist_cells, existing, max_candidates=4000):
    """Greedy weighted Poisson-disk selection. Returns list of (row, col)."""
    flat = cells_score.ravel()
    nz = np.flatnonzero(flat > 0)
    if count <= 0 or nz.size == 0:
        return []
    p = flat[nz] / flat[nz].sum()
    cand = rng.choice(nz, size=min(max_candidates, nz.size), replace=False, p=p)
    R = cells_score.shape[1]
    cand_rc = np.column_stack([cand // R, cand % R]).astype(np.float64)
    chosen = []
    taken = [np.asarray(e, dtype=np.float64) for e in existing]
    dist = min_dist_cells
    for _attempt in range(4):
        for rc in cand_rc:
            if len(chosen) >= count:
                break
            if taken and np.min(np.hypot(*(np.array(taken) - rc).T)) < dist:
                continue
            chosen.append((int(rc[0]), int(rc[1])))
            taken.append(rc)
        if len(chosen) >= count:
            break
        dist *= 0.7  # relax spacing if the terrain/mask can't fit them all
    return chosen


def sample_destinations(grid, classes, seed, existing_world=()):
    """Procedural destinations per class (+ map-edge entries for A)."""
    rng = np.random.RandomState(seed)
    R = grid.res
    margin = max(2, int(0.04 * R))
    total = sum(p.count for p in classes.values() if p.enabled)
    base = R / np.sqrt(total + 1.0)
    spacing = {"A+": 2.0, "A": 1.6, "B": 1.0, "C": 0.7}
    taken = [tuple(grid.world_to_cell(np.asarray(p))) for p in existing_world]
    out = []
    for cls in ROAD_CLASSES:
        params = classes.get(cls)
        if params is None or not params.enabled:
            continue
        if cls == "A+":
            # Highways come from their own edge-to-edge routes (highway_routes), drawn from their own
            # random stream so the other classes' destinations don't change when they're switched on
            continue
        score = _suitability(grid, cls)
        inner = np.zeros_like(score)
        inner[margin:-margin, margin:-margin] = score[margin:-margin, margin:-margin]
        picks = _poisson_pick(rng, inner, params.count, base * spacing.get(cls, 1.0), taken)
        if cls == "A" and params.through_roads > 0:
            edge = np.zeros_like(score)
            edge[0, :], edge[-1, :], edge[:, 0], edge[:, -1] = (
                score[0, :], score[-1, :], score[:, 0], score[:, -1])
            edge += 1e-6 * (edge == 0)  # allow any edge cell if all scores are zero
            edge[1:-1, 1:-1] = 0
            if grid.mask is not None:
                edge = edge * (grid.mask > 0.5)
            picks += _poisson_pick(rng, edge, params.through_roads, R * 0.3, taken + picks)
        taken += picks
        out += [Destination(cls, tuple(grid.cell_to_world(np.array(rc)))) for rc in picks]
    return out


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def _chaikin(points, iterations=3):
    """Chaikin corner cutting (endpoints kept). Rounds the corners of the routed path
    while staying within ~1/4 move length of it, so roads don't drift sideways onto
    steeper ground the way Gaussian smoothing does on side slopes."""
    pts = np.asarray(points, dtype=np.float64)
    for _ in range(iterations):
        if len(pts) < 3:
            break
        a, b = pts[:-1], pts[1:]
        q = 0.75 * a + 0.25 * b
        r = 0.25 * a + 0.75 * b
        mid = np.empty((2 * len(a), 2))
        mid[0::2], mid[1::2] = q, r
        pts = np.vstack([pts[:1], mid[1:-1], pts[-1:]])
    return pts


class _Network:
    """Routing-grid view of the roads built so far."""

    def __init__(self, grid):
        self.grid = grid
        self.owner = np.full((grid.res, grid.res), -1, dtype=np.int64)  # road index, -2 = seed
        self.roads = []
        self.junctions = []
        self.used_ends = set()      # (road index, "start"/"end") ends another road continues from
        self.blocked = None         # bool grid: cells lower classes may neither cross nor join (highways)
        self.crossroads_snap = 0.0  # m: a T this close to one on the other side of its road meets it there
        self.x_used = set()         # roads already part of a crossroads

    def cells(self):
        return np.flatnonzero(self.owner.ravel() != -1)

    def add_road(self, road):
        index = len(self.roads)
        self.roads.append(road)
        dense = resample_polyline(road.points, self.grid.cell * 0.5)
        rc = self.grid.world_to_cell(dense)
        self.owner[rc[:, 0], rc[:, 1]] = index
        return index

    def replace_road(self, index, road):
        self.roads[index] = road
        dense = resample_polyline(road.points, self.grid.cell * 0.5)
        rc = self.grid.world_to_cell(dense)
        self.owner[rc[:, 0], rc[:, 1]] = index

    def distance_field(self):
        net = self.owner != -1
        if not net.any():
            return None
        return sp_ndimage.distance_transform_edt(~net)

    def add_seed(self, xz):
        r, c = self.grid.world_to_cell(np.asarray(xz))
        if self.owner[r, c] == -1:
            self.owner[r, c] = -2

    def distance_to(self, xz):
        rc = self.grid.world_to_cell(np.asarray(xz))
        net = self.owner != -1
        if not net.any():
            return np.inf
        d = sp_ndimage.distance_transform_edt(~net)
        return float(d[rc[0], rc[1]])


def _path_cost(graph, cells, R):
    flat = cells[:, 0] * R + cells[:, 1]
    return float(np.asarray(graph[flat[:-1], flat[1:]]).sum())


def _group_switchbacks(rc, graph, R, leg_moves):
    """
    Turn sawtooth paths into switchbacks with real legs.

    Climbing a slope at max grade needs two shallow moves mirrored about the fall line,
    e.g. (1, 5) and (1, -5). Their order doesn't change the path cost, so Dijkstra
    alternates them every step (a ~20 m sawtooth that smoothing flattens straight up the
    hill). Within windows of 2*leg_moves moves made of exactly two such moves (> 60 deg
    apart), regroup them into two contiguous legs. Endpoints are unchanged (same moves),
    and a window is only regrouped if its cost stays within 10% of the original.
    """
    if leg_moves < 2 or len(rc) < 4:
        return rc
    moves = np.diff(rc, axis=0)
    out = moves.copy()
    window = 2 * leg_moves
    for i in range(0, len(moves), window):
        win = moves[i:i + window]
        uniq, first = np.unique(win, axis=0, return_index=True)
        if len(uniq) != 2:
            continue
        a, b = uniq[np.argsort(first)]
        cos = float(a @ b) / (np.linalg.norm(a) * np.linalg.norm(b))
        if cos > 0.5:  # near-parallel mix (not a zigzag): keep the straighter interleaving
            continue
        counts = {0: int(np.all(win == a, axis=1).sum())}
        counts[1] = len(win) - counts[0]
        start = rc[0] + out[:i].sum(axis=0)
        old_cells = np.vstack([start, start + np.cumsum(win, axis=0)])
        budget = 1.1 * _path_cost(graph, old_cells, R) + 1e-9
        best = None
        # Try both leg orders (one may run off the map, e.g. against an edge)
        for first, second, n_first in ((a, b, counts[0]), (b, a, counts[1])):
            new = np.vstack([np.repeat(first[None], n_first, axis=0),
                             np.repeat(second[None], len(win) - n_first, axis=0)])
            new_cells = np.vstack([start, start + np.cumsum(new, axis=0)])
            if new_cells.min() < 0 or new_cells.max() >= R:
                continue
            cost = _path_cost(graph, new_cells, R)
            if cost <= budget and (best is None or cost < best[0]):
                best = (cost, new)
        if best is not None:
            out[i:i + len(win)] = best[1]
    return np.vstack([rc[:1], rc[0] + np.cumsum(out, axis=0)])


def _search(graph, net, cancel):
    """Multi-source Dijkstra from the network: (dist, pred) over all cells, or None without a network.
    Cells in `net.blocked` (a highway's corridor, its ramps and interchange cores) are no sources."""
    sources = net.cells()
    if net.blocked is not None and sources.size:
        sources = sources[~net.blocked.ravel()[sources]]
    if sources.size == 0:
        return None
    cancel()
    dist, pred, _src = dijkstra(graph, directed=True, indices=sources, min_only=True,
                                return_predecessors=True)
    return dist, pred


def _target_cell(grid, pos):
    rc = grid.world_to_cell(np.asarray(pos))
    return int(rc[0] * grid.res + rc[1])


def _route(graph, net, dest, cls, params, cancel, search=None, finish=True):
    """Route destination `dest` to the network; returns a Road or None. search: a _search() result
    to reuse. finish=False returns the raw routed polyline (for _finish_geometry after merging)."""
    grid = net.grid
    R = grid.res
    target = _target_cell(grid, dest.pos)
    if net.owner.ravel()[target] != -1:
        return None
    search = search if search is not None else _search(graph, net, cancel)
    if search is None:
        return None
    dist, pred = search
    if not np.isfinite(dist[target]) or dist[target] >= 0.5 * BLOCKED_COST * grid.cell:
        return None     # unreachable, or only across a highway
    path = [target]
    while pred[path[-1]] >= 0:
        path.append(int(pred[path[-1]]))
    contact = path[-1]
    rc = np.column_stack([np.array(path) // R, np.array(path) % R])
    # Switchback legs: ~30 m for trails up to ~130 m for main roads
    move_len = float(np.mean(np.linalg.norm(np.diff(rc, axis=0), axis=1))) * grid.cell if len(rc) > 1 else grid.cell
    # Long legs: a hairpin between legs that diverge at ~20 deg needs ~5 x its radius of straight on each side
    rc = _group_switchbacks(rc, graph, R, int(round((60.0 + 200.0 * params.straightness) / max(move_len, 1e-6))))
    pts = grid.cell_to_world(rc)                       # dest ... contact
    pts[0] = np.asarray(dest.pos, dtype=np.float64)    # exact destination position

    owner = int(net.owner.ravel()[contact])
    join = None
    if owner >= 0:
        jp, _ = nearest_on_polyline(net.roads[owner].points, pts[-1])
        pts[-1] = jp
        join = owner
    if len(pts) < 2:
        return None
    return Road(cls, _finish_geometry(pts, params, grid) if finish else pts, source="auto", join_road=join)


def _finish_geometry(pts, params, grid):
    """Routed polyline -> road geometry: straights joined by arcs (corner radius grows with
    straightness; hairpins get at least r_min), densified, without loops or cusps. Classes with a
    `min_radius` (highways) get no hairpin loops: every corner is a fillet of at least that radius
    where the straights allow it."""
    r_min = max(hairpin_radius(params), float(getattr(params, "min_radius", 0.0) or 0.0))
    half = grid.size / 2.0
    pts, fixed = _round_corners(_merge_collinear(pts), r_min * (1.5 + 6.0 * params.straightness), r_min,
                                tol=grid.cell * (0.3 + 0.4 * params.straightness), half_size=half,
                                clearance=params.width + 2.0 * params.shoulder + 4.0,
                                bulbs=not getattr(params, "min_radius", 0.0))
    # Keep the limiter's fine spacing (r_min / 4): resampling coarser turns the arcs into polygons
    ds = float(np.clip(r_min / 4.0, 1.0, 8.0))
    pts = _densify(np.clip(pts, -half, half), fixed, ds)[0]
    # Safety net: no self-crossing loops, nothing tighter than half the minimum radius
    pts = _remove_cusps(_remove_loops(pts, 30.0 * r_min), 0.5 * r_min)
    return resample_polyline(pts, ds)


# ---------------------------------------------------------------------------
# Settlements: streets adopted into the network, connected through their gates
# ---------------------------------------------------------------------------

def _enabled_class(cls, enabled):
    """`cls` if enabled, else the nearest enabled class (by rank), else None. Never a divided class
    (settlement streets aren't highways)."""
    if cls in enabled:
        return cls
    ranked = sorted((c for c in enabled if not enabled[c].divided),
                    key=lambda c: (abs(class_rank(c) - class_rank(cls)), class_rank(c)))
    return ranked[0] if ranked else None


def _higher(a, b):
    return a if class_rank(a) <= class_rank(b) else b


class _Continuations:
    """Settlement main streets whose ends are open gates: a road arriving there continues the street
    (one through road) instead of a T-junction at its dead end. start: road indices whose first point
    is a gate; end: indices without a junction whose last point is a gate (the first settlement)."""

    def __init__(self):
        self.start, self.end = set(), set()


def _prefix(points, length):
    """Number of leading points covering `length` m of a polyline (at least 2)."""
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    return int(np.clip(np.searchsorted(s, length) + 1, 2, len(points)))


def _attach(net, road, cont, classes, free_start=False, source="auto"):
    """
    Add a raw routed `road` (geometry finished here); if it ends at an open gate of a settlement street,
    it continues that street (one road) instead of a T at its dead end: only the new part and the
    street's first ~3 corner radii are re-shaped. free_start: the road's first point is itself an
    open gate. Returns its index.
    """
    j = road.join_road
    reach = 2.5 * net.grid.cell
    if j is not None and j >= 0:
        owner = net.roads[j]
        cls = _higher(road.cls, owner.cls)
        params = road_params(Road(cls, road.points), classes)
        seam = 3.0 * hairpin_radius(params) * (1.5 + 6.0 * params.straightness)
        if j in cont.start and np.hypot(*(road.points[-1] - owner.points[0])) <= reach:
            k = _prefix(owner.points, seam)
            head = _finish_geometry(np.vstack([road.points[:-1], owner.points[:k]]), params, net.grid)
            pts = np.vstack([head, owner.points[k:]])
            # the far end keeps its junction, a continuation included (losing join_kind made it a T at
            # the dead end of the road it carries on: a flared mouth into empty ground)
            net.replace_road(j, Road(cls, pts, source="settlement", join_road=owner.join_road,
                                     join_kind=owner.join_kind))
            if not free_start:
                cont.start.discard(j)
            return j
        if j in cont.end and owner.join_road is None and \
                np.hypot(*(road.points[-1] - owner.points[-1])) <= reach:
            k = _prefix(owner.points[::-1], seam)
            tail = _finish_geometry(np.vstack([owner.points[len(owner.points) - k:], road.points[::-1][1:]]),
                                    params, net.grid)
            pts = np.vstack([owner.points[:len(owner.points) - k], tail])
            net.replace_road(j, Road(cls, pts, source="settlement", join_road=None,
                                     start_join=owner.start_join, start_kind=owner.start_kind))
            cont.end.discard(j)
            if free_start:
                cont.end.add(j)
            return j
    params = road_params(road, classes)
    if j is not None and j >= 0:
        end = _open_end(net, j, road.points[-1], reach, road.cls)
        if end is not None:
            # A route arriving at the open end of the next class up continues that road (a lane-drop
            # transition) instead of a T just short of its end
            owner = net.roads[j]
            q = owner.points[0] if end == "start" else owner.points[-1]
            inward = owner.points[min(2, len(owner.points) - 1)] - q if end == "start" else \
                owner.points[max(len(owner.points) - 3, 0)] - q
            out_dir = -_unit(inward)
            lead = 2.0 * net.grid.cell
            pts = road.points[np.hypot(*(road.points - q).T) > 1.5 * lead]
            pts = np.vstack([pts, q + out_dir * lead, q]) if len(pts) else np.vstack([q + out_dir * lead, q])
            if len(pts) >= 2:
                index = net.add_road(Road(road.cls, _finish_geometry(pts, params, net.grid), source=source,
                                          join_road=j, join_kind="continue"))
                net.used_ends.add((j, end))
                if free_start:
                    cont.start.add(index)
                return index
    pts = road.points
    other = _crossroads_partner(net, j, pts) if j is not None and j >= 0 else None
    if other is not None:
        # A crossroads: meet the T on the other side of the parent at the same point
        q = net.roads[other].points[-1]
        keep = np.hypot(*(pts - q).T) > net.crossroads_snap
        keep[0] = True
        pts = np.vstack([pts[keep], q[None]])
    index = net.add_road(Road(road.cls, _finish_geometry(pts, params, net.grid), source=source,
                              join_road=j))
    if other is not None:
        net.x_used.update({other, index})
        net.junctions.append(Junction("X", (float(q[0]), float(q[1])), [j, other, index]))
    if free_start:
        cont.start.add(index)
    return index


def _crossroads_partner(net, j, pts):
    """A road T-joining road j on the opposite side within net.crossroads_snap m of where `pts` (a raw
    route, ending on j) meets it, not yet part of a crossroads, else None."""
    if net.crossroads_snap <= 0 or len(pts) < 3:
        return None
    owner = net.roads[j]
    if owner.kind != "road" or owner.cls == "A+":
        return None
    q = pts[-1]
    _jp, param = nearest_on_polyline(owner.points, q)
    k = int(np.clip(np.floor(param), 0, len(owner.points) - 2))
    t = owner.points[k + 1] - owner.points[k]

    def side(p_from, p_end):
        v = p_from - p_end
        return np.sign(t[0] * v[1] - t[1] * v[0])
    back = pts[max(len(pts) - 4, 0)]
    mine = side(back, q)
    best, best_d = None, net.crossroads_snap
    for i, r in enumerate(net.roads):
        if r.join_road != j or r.join_kind != "T" or r.kind != "road" or i in net.x_used or len(r.points) < 3:
            continue
        d = float(np.hypot(*(r.points[-1] - q)))
        if d < best_d and side(r.points[max(len(r.points) - 4, 0)], r.points[-1]) == -mine:
            best, best_d = i, d
    return best


def _open_end(net, j, q, reach, cls):
    """"start"/"end" if road j has an open end (no junction there, not a settlement gate) within
    `reach` of q that a road of class `cls`, one class below it, may carry on from; else None."""
    owner = net.roads[j]
    # one class below; or the same class carrying on an interchange's crossing road or a spur's A road
    step = class_rank(cls) - class_rank(owner.cls)
    if owner.kind != "road" or owner.source == "settlement" or \
            not (step == 1 or (step == 0 and owner.source in ("interchange", "highway"))):
        return None
    edge = net.grid.size / 2.0 - 3.0 * net.grid.cell      # ends on the map edge lead off the map
    for end, joined, p in (("start", owner.start_join, owner.points[0]), ("end", owner.join_road, owner.points[-1])):
        if joined is None and (j, end) not in net.used_ends and np.hypot(*(np.asarray(q) - p)) <= reach \
                and np.abs(p).max() < edge:
            return end
    return None


def _add_streets(net, settlement, main_index, enabled):
    """Side streets of a settlement whose main street is network road `main_index`."""
    index_of = {}
    for k, st in enumerate(settlement.streets):
        if st.main:
            index_of[k] = main_index
    for k, st in enumerate(settlement.streets):
        if st.main or len(st.points) < 2:
            continue
        cls = _enabled_class(st.cls, enabled)
        if cls is None:
            continue
        parent = index_of.get(st.join)
        index_of[k] = net.add_road(Road(cls, np.asarray(st.points, np.float64).copy(), source="settlement",
                                        join_road=parent))


def _seed_settlement(net, settlement, cls, cont, enabled):
    main = settlement.main_street()
    if main is None or len(main.points) < 2:
        return
    index = net.add_road(Road(cls, np.asarray(main.points, np.float64).copy(), source="settlement"))
    if len(settlement.gates) > 1:
        cont.start.add(index)
    cont.end.add(index)
    _add_streets(net, settlement, index, enabled)


def _connect_settlement(graph, net, settlement, cls, params, cont, enabled, classes, cancel):
    """Route the settlement's best gate to the network and lay its main street + that road as one road.
    False if it can't be reached."""
    main = settlement.main_street()
    if main is None or len(main.points) < 2:
        return False
    search = _search(graph, net, cancel)
    if search is None:
        return False
    dist = search[0]
    gates = [np.asarray(g, np.float64) for g in settlement.gates
             if net.owner.ravel()[_target_cell(net.grid, g)] == -1]
    if not gates:
        return False
    pred = search[1]
    centre = np.asarray(settlement.center, np.float64)

    def cost(g):
        # Route cost, more when the road would arrive from behind the gate (a hook into the street)
        t = _target_cell(net.grid, g)
        if not np.isfinite(dist[t]):
            return np.inf
        k, cell = 0, t
        while k < 6 and pred[cell] >= 0:
            cell, k = int(pred[cell]), k + 1
        away = net.grid.cell_to_world(np.array(divmod(cell, net.grid.res), np.float64)) - g
        out = g - centre
        cos = float(away @ out) / max(np.hypot(*away) * np.hypot(*out), 1e-9)
        return dist[t] * (1.0 + 0.6 * (1.0 - cos))
    best = min(gates, key=cost)
    if not np.isfinite(cost(best)):
        return False
    road = _route(graph, net, Destination(cls, tuple(best)), cls, params, cancel, search, finish=False)
    if road is None:
        return False
    pts = np.asarray(main.points, np.float64)
    if np.hypot(*(pts[0] - best)) < np.hypot(*(pts[-1] - best)):
        pts = pts[::-1]                                  # the street ends at the chosen gate
    open_start = len(settlement.gates) > 1               # its other end is an open gate
    index = _attach(net, Road(cls, np.vstack([pts[:-1], road.points]), join_road=road.join_road), cont,
                    classes, free_start=open_start, source="settlement")
    _add_streets(net, settlement, index, enabled)
    return True


HIGHWAY_SEED = 7717      # the highways' own random stream (switching them on reshuffles nothing else)


def _edge_cells(R, margin=0):
    """(row, col) of the map border cells."""
    k = np.arange(R)
    rows = np.concatenate([np.zeros(R, int), np.full(R, R - 1), k, k])
    cols = np.concatenate([k, k, np.zeros(R, int), np.full(R, R - 1)])
    rc = np.unique(np.column_stack([rows, cols]), axis=0)
    return rc


def _side_of(rc, R):
    r, c = int(rc[0]), int(rc[1])
    return [s for s, hit in (("N", r == 0), ("S", r == R - 1), ("W", c == 0), ("E", c == R - 1)) if hit]


def _single_route(graph, grid, start, end):
    """Cheapest grid path start -> end ((row, col) cells) as world points, or None."""
    R = grid.res
    a, b = int(start[0] * R + start[1]), int(end[0] * R + end[1])
    dist, pred = dijkstra(graph, directed=True, indices=a, return_predecessors=True)
    if not np.isfinite(dist[b]):
        return None
    path = [b]
    while pred[path[-1]] >= 0:
        path.append(int(pred[path[-1]]))
    path = path[::-1]
    rc = np.column_stack([np.array(path) // R, np.array(path) % R])
    return grid.cell_to_world(rc)


def highway_routes(grid, params, count, seed, avoid=(), cancel=_noop):
    """
    Edge-to-edge highways (A+ Through Roads): each starts on a map edge where the ground suits a road
    and ends on another side, far away, by the cheapest path on the highway graph. Later ones keep
    their ends away from earlier ones' ends. Returns [points (N, 2)] (raw routed polylines).
    """
    if count <= 0:
        return []
    rng = np.random.RandomState((int(seed) * 7919 + HIGHWAY_SEED) % (2 ** 31))
    R = grid.res
    score = _suitability(grid, "A+")
    edges = _edge_cells(R)
    w = score[edges[:, 0], edges[:, 1]] + 1e-6
    graph = build_graph(grid, params)
    used = [np.asarray(grid.world_to_cell(np.asarray(p)), float) for p in avoid]
    out = []
    for _ in range(int(count)):
        cancel()
        ok = np.ones(len(edges), bool)
        for u in used:
            ok &= np.hypot(*(edges - u).T) > 0.3 * R
        if not ok.any():
            break
        p = w * ok
        start = edges[rng.choice(len(edges), p=p / p.sum())]
        sides = _side_of(start, R)
        d = np.hypot(*(edges - start).T)
        far = ok & (d > 0.75 * d.max()) & np.array([not set(_side_of(e, R)) & set(sides) for e in edges])
        if not far.any():
            far = ok & (d > 0.5 * d.max())
        if not far.any():
            break
        q = w * far * d
        end = edges[rng.choice(len(edges), p=q / q.sum())]
        pts = _single_route(graph, grid, start, end)
        used += [np.asarray(start, float), np.asarray(end, float)]
        if pts is None or len(pts) < 2:
            continue
        out.append(pts)
    return out


SPUR_TAIL = (300.0, 900.0)     # m: the last part of a spur (min, max) is an A road


SPUR_CLEARANCE = 600.0      # m: spur targets at least this far from existing highways
SPUR_MIN_INSET = 1200.0     # m: ... and this far inside the map edge (at most 30% of the map)


def _blocked_by(grid, roads, margin):
    """Bool grid: cells within `margin` m of the given roads' centrelines."""
    hit = np.zeros((grid.res, grid.res), bool)
    for r in roads:
        rc = grid.world_to_cell(resample_polyline(r.points, grid.cell * 0.5))
        hit[rc[:, 0], rc[:, 1]] = True
    if hit.any() and margin > 0:
        hit = sp_ndimage.distance_transform_edt(~hit) * grid.cell <= margin
    return hit


def highway_spurs(grid, params, count, seed, targets, avoid=(), cancel=_noop, highways=()):
    """
    A+ Spurs: highways from a map edge to a target inside the map (the most central A destinations at
    least SPUR_CLEARANCE from existing highways, which they never cross), ending SPUR_TAIL short of it:
    [(highway points, tail points, target index)]. The tail continues the highway as an A road (a
    transition) to the target.
    """
    if count <= 0 or not len(targets):
        return []
    rng = np.random.RandomState((int(seed) * 7919 + HIGHWAY_SEED * 3 + 1) % (2 ** 31))
    R = grid.res
    blocked = _blocked_by(grid, highways, params.width) if highways else None
    graph = build_graph(grid, params, blocked)
    far = _blocked_by(grid, highways, SPUR_CLEARANCE) if highways else None
    edges = _edge_cells(R)
    used = [np.asarray(grid.world_to_cell(np.asarray(p)), float) for p in avoid]
    half = grid.size / 2.0
    targets = list(targets)
    inset = min(SPUR_MIN_INSET, 0.3 * grid.size)
    # Without a destination far enough inside the map, the spur heads for the most central suitable spot
    # away from the highways (its A road then stays open there for the network to carry on from)
    if not any(half - np.abs(np.asarray(t)).max() >= inset for t in targets):
        score = _suitability(grid, "A")
        rr, cc = np.meshgrid(np.arange(R), np.arange(R), indexing="ij")
        xz = grid.cell_to_world(np.stack([rr, cc], axis=-1).astype(float))
        central = np.clip((half - np.abs(xz).max(axis=-1) - inset) / max(half - inset, 1.0), 0.0, 1.0)
        score = score * central * (1.0 if far is None else ~far)
        if score.max() > 0:
            k = int(np.argmax(score))
            targets.append(tuple(grid.cell_to_world(np.array([k // R, k % R], float))))
    # Most central targets first (a spur from the edge to a destination near the edge is pointless)
    order = sorted(range(len(targets)), key=lambda k: -(half - np.abs(np.asarray(targets[k])).max()))
    order = [k for k in order if half - np.abs(np.asarray(targets[k])).max() >= inset]
    if far is not None:
        order = [k for k in order if not far[tuple(grid.world_to_cell(np.asarray(targets[k])))]]
    out = []
    for k in order:
        if len(out) >= int(count):
            break
        cancel()
        t_rc = np.asarray(grid.world_to_cell(np.asarray(targets[k])), float)
        ok = np.ones(len(edges), bool)
        for u in used:
            ok &= np.hypot(*(edges - u).T) > 0.25 * R
        if blocked is not None:
            ok &= ~blocked[edges[:, 0], edges[:, 1]]
        if not ok.any():
            break
        d = np.hypot(*(edges - t_rc).T)
        near = ok & (d <= np.min(d[ok]) * 1.3 + 2)
        start = edges[rng.choice(np.flatnonzero(near))]
        pts = _single_route(graph, grid, start, t_rc.astype(int))
        if pts is None or len(pts) < 4:
            continue
        if blocked is not None and blocked[tuple(grid.world_to_cell(pts).T)].any():
            continue            # only reachable across a highway
        used.append(np.asarray(start, float))
        # One alignment for the highway and its tail (the tail carries on along it), split afterwards
        pts[-1] = np.asarray(targets[k], np.float64)
        pts = _finish_geometry(pts, params, grid)
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
        tail = float(np.clip(0.25 * s[-1], *SPUR_TAIL))
        if s[-1] - tail < 2 * SPUR_TAIL[0]:
            continue
        cut = int(np.searchsorted(s, s[-1] - tail))
        out.append((pts[:cut + 1], pts[cut:], k))
    return out


def generate_layout(heightmap, size, classes, seed=0, routing_res=256, manual_roads=(),
                    manual_destinations=(), procedural=True, mask=None, cancel=None, water=None,
                    water_cost=0.0, settlements=(), random_destinations=True, interchanges=None,
                    junctions=None):
    """
    Build the 2D road layout.

    classes: {"A"/"B"/"C": RoadClassParams}
    manual_roads: [{"cls": "A", "points": [[x, z], ...]}] (control points)
    manual_destinations: [{"cls": "B", "pos": [x, z]}]
    cancel: callable raising to abort (checked between routes)
    water: optional square grid of water fraction (0..1); crossing it costs `water_cost` x more
    settlements: Settlement records (src/core/settlement.py). Each is connected in its main street's
        class phase (Prim order with the destinations): the route to its best gate and its main street
        become one road, side streets T-join the main street, and a road arriving at another open gate
        continues the street. Pass their footprints in `mask` so routes enter through the gates.
    random_destinations: False keeps only A through roads from the procedural destinations.
    Returns RoadNetwork (roads without heights).
    """
    cancel = cancel or _noop
    grid = RoutingGrid(heightmap, size, routing_res, mask, water, water_cost)
    net = _Network(grid)
    if junctions is not None:
        net.crossroads_snap = float(junctions.crossroads_snap)

    enabled = {c: p for c, p in classes.items() if p.enabled}
    for mr in manual_roads:
        if mr["cls"] in enabled and len(mr["points"]) >= 2:
            pts = spline_through(mr["points"], MANUAL_ROAD_SPACING)
            if len(pts) >= 2:
                net.add_road(Road(mr["cls"], pts, source="manual"))

    dests = [Destination(d["cls"], tuple(d["pos"]), manual=True)
             for d in manual_destinations if d["cls"] in enabled]
    gates = []
    by_class = {}
    for s in settlements:
        cls = _enabled_class(s.cls, enabled)
        if cls is None or s.main_street() is None:
            continue
        by_class.setdefault(cls, []).append(s)
        gates += [Destination(cls, tuple(g), manual=True, settlement=s.id) for g in s.gates]
    if procedural:
        sample = enabled
        if not random_destinations:
            from dataclasses import replace
            sample = {c: replace(p, count=0) for c, p in enabled.items()}
        existing = [d.pos for d in dests] + [tuple(s.center) for s in settlements]
        dests += sample_destinations(grid, sample, seed, existing)

    cont = _Continuations()
    hw = enabled.get("A+")
    if hw is not None and procedural:
        ends = []
        for pts in highway_routes(grid, hw, hw.through_roads, seed, cancel=cancel):
            net.add_road(Road("A+", _finish_geometry(pts, hw, grid), source="highway"))
            ends += [tuple(pts[0]), tuple(pts[-1])]
        a = enabled.get("A")
        targets = [d for d in dests if d.cls == "A" and not d.manual]
        if a is not None and getattr(hw, "spurs", 0) > 0 and targets:
            served = set()
            for main, tail, k in highway_spurs(grid, hw, hw.spurs, seed, [d.pos for d in targets], ends, cancel,
                                               highways=[r for r in net.roads if r.cls == "A+"]):
                # main and tail are one finished alignment: the tail carries straight on from the highway
                j = net.add_road(Road("A+", main, source="highway"))
                net.add_road(Road("A", tail, source="highway", start_join=j, start_kind="continue"))
                net.used_ends.add((j, "end"))
                if k < len(targets):                    # not a spot of its own choosing
                    served.add(id(targets[k]))
            dests = [d for d in dests if id(d) not in served]
        _add_interchanges(net, grid, hw, enabled.get("A"), interchanges, dests + gates, cancel)

    for cls in ROAD_CLASSES:
        if cls not in enabled:
            continue
        params = enabled[cls]
        pending = [("d", d) for d in dests if d.cls == cls] + [("s", s) for s in by_class.get(cls, [])]
        if not pending:
            continue
        graph = build_graph(grid, params, net.blocked if cls != "A+" else None)
        if not net.cells().size:
            kind, first = pending.pop(next((i for i, it in enumerate(pending) if it[0] == "s"), 0))
            if kind == "s":
                _seed_settlement(net, first, cls, cont, enabled)
            else:
                net.add_seed(first.pos)
        while pending:
            cancel()
            # Prim order: connect the destination (or settlement gate) closest to the network first
            field = net.distance_field()

            def near(item, field=field):
                if field is None:
                    return 0.0
                pts = [item[1].pos] if item[0] == "d" else item[1].gates
                return min(field[tuple(grid.world_to_cell(np.asarray(p)))] for p in pts)
            pending.sort(key=near)
            kind, item = pending.pop(0)
            if kind == "s":
                if not _connect_settlement(graph, net, item, cls, params, cont, enabled, classes, cancel):
                    _seed_settlement(net, item, cls, cont, enabled)
                continue
            road = _route(graph, net, item, cls, params, cancel, finish=False)
            if road is not None:
                _attach(net, road, cont, classes)

    if junctions is not None and junctions.roundabout_share > 0:
        from src.core.road_junctions import roundabout_sites, build_roundabout
        rng = np.random.RandomState((int(seed) * 7919 + 4242) % (2 ** 31))
        for q, _j, kids in roundabout_sites(net.roads, net.junctions, grid, junctions, rng):
            j = net.roads[kids[0]].join_road         # an earlier roundabout may have split the parent
            jn = build_roundabout(net.roads, net.junctions, q, j, kids, junctions)
            if jn is not None:
                net.junctions.append(jn)
        net.junctions = [x for x in net.junctions if x.kind != "merged"]
    if hw is not None:
        _bridge_highway_crossings(net, hw, interchanges)
    return RoadNetwork(roads=net.roads, destinations=dests + gates, junctions=list(net.junctions))


def _bridge_highway_crossings(net, hw, ip):
    """Roads that still cross a highway (settlement streets are laid, not routed) bridge over it: an
    overpass without ramps."""
    from src.core.road_junctions import InterchangeParams, add_overpasses
    ip = ip or InterchangeParams()
    highways = [i for i, r in enumerate(net.roads) if r.cls == "A+"]
    for k, r in enumerate(net.roads):
        if r.cls == "A+" or r.kind != "road" or r.source == "interchange" or len(r.points) < 4:
            continue
        for i in highways:
            if i in (r.join_road, r.start_join):
                continue                # carries on from it (a spur's A road)
            add_overpasses(net.roads, k, i, hw.width, ip)


def _add_interchanges(net, grid, hw, a_params, ip, targets, cancel):
    """Diamond interchanges on every highway (and overpasses where highways cross): the crossing roads
    and ramps join the network before the A roads, which carry on from the crossing roads' ends. Once
    there is one, lower classes may neither cross nor join a highway (net.blocked)."""
    from src.core.road_junctions import Frame, site_scores, pick_sites, build_diamond, add_overpasses
    highways = [i for i, r in enumerate(net.roads) if r.cls == "A+"]
    if not highways or ip is None:
        return
    for a_i, i in enumerate(highways):
        for j in highways[a_i + 1:]:
            add_overpasses(net.roads, j, i, hw.width, ip)       # a later highway bridges an earlier one
    if a_params is None or not ip.enabled:
        return
    pos = [tuple(d.pos) for d in targets if d.cls in ("A", "B")]
    built = []
    for i in highways:
        cancel()
        r = net.roads[i]
        frame = Frame(r.points)
        count = max(1, int(frame.length // ip.spacing))
        for s0 in pick_sites(site_scores(frame, grid, pos, hw.width), ip.spacing, count):
            crossing, ramps, gaps, junction = build_diamond(i, r, s0, hw, a_params, ip)
            ci = net.add_road(crossing)
            junction.roads.append(ci)
            for ramp, direction in ramps:
                if direction == "off":
                    ramp.start_join, ramp.join_road = i, ci
                else:
                    ramp.start_join, ramp.join_road = ci, i
                junction.roads.append(net.add_road(ramp))
            r.barrier_gaps = list(r.barrier_gaps) + gaps
            net.junctions.append(junction)
            built.append((ci, junction))
    if not built:
        return
    # Blocked for lower classes: the highways' corridors, the ramps, and the crossing roads between
    # their ramp terminals (the A network joins them beyond, or carries on from their ends)
    from src.core.road_junctions import RAMP_REACH
    # (at least 1.5 cells: a one-cell line can be slipped through diagonally)
    blocked = _blocked_by(grid, [net.roads[i] for i in highways],
                          max(hw.width / 2.0 + hw.shoulder + 4.0, 1.5 * grid.cell))
    ramps = [net.roads[k] for _ci, jn in built for k in jn.roads[2:]]
    blocked |= _blocked_by(grid, ramps, ip.ramp_width + 2.0)
    for ci, jn in built:
        c = np.asarray(jn.pos)
        core = hw.width / 2.0 + RAMP_REACH + 25.0
        r = net.roads[ci]
        keep = np.hypot(*(r.points - c).T) <= core
        if keep.any():
            blocked |= _blocked_by(grid, [Road("A", r.points[keep])], 2.0)
    net.blocked = blocked


# ---------------------------------------------------------------------------
# Vertical profiles
# ---------------------------------------------------------------------------

def hairpin_radius(params):
    """Centreline radius of switchback turns: wide enough for trucks on main roads, ~7 m on trails."""
    return max(7.0, 1.5 * float(params.width))


def _unit(v):
    n = float(np.hypot(v[0], v[1]))
    return v / n if n > 1e-12 else v * 0.0


def _rotate(v, ang):
    c, s = np.cos(ang), np.sin(ang)
    return np.array([c * v[0] - s * v[1], s * v[0] + c * v[1]])


def _tangent_point(q, c, r, ccw, leaving):
    """Tangent point on circle (c, r) for a straight line through external point q. The road runs
    q -> T then around the circle (or around, then T -> q when leaving), counter-clockwise if ccw."""
    dv = c - q
    dist = float(np.hypot(dv[0], dv[1]))
    if dist <= r * 1.0001:
        return None
    alpha = np.arcsin(r / dist)
    # Moving counter-clockwise around c keeps the centre on the left of the direction of travel
    sign = -1.0 if ccw else 1.0
    if leaving:
        sign = -sign
    d = _rotate(dv / dist, sign * alpha)
    return q + d * np.sqrt(dist * dist - r * r)


def _arc(c, r, t1, t2, ccw, step):
    a1 = np.arctan2(t1[1] - c[1], t1[0] - c[0])
    a2 = np.arctan2(t2[1] - c[1], t2[0] - c[0])
    sweep = (a2 - a1) % (2 * np.pi) if ccw else -((a1 - a2) % (2 * np.pi))
    n = max(2, int(np.ceil(abs(sweep) * r / step)) + 1)
    ang = a1 + np.linspace(0.0, sweep, n)
    return np.column_stack([c[0] + r * np.cos(ang), c[1] + r * np.sin(ang)])


def _fillet_arc(p, u, v, r, step):
    """Arc of radius r rounding the corner at p between incoming direction u and outgoing v."""
    phi = np.pi - np.arccos(float(np.clip(u @ v, -1.0, 1.0)))     # interior angle
    t = r / np.tan(phi / 2.0)
    c = p + _unit(v - u) * (r / np.sin(phi / 2.0))
    ccw = (u[0] * v[1] - u[1] * v[0]) > 0
    return _arc(c, r, p - u * t, p + v * t, ccw, step)


def _bulb(a1, p, b1, radius, step):
    """'Light bulb' hairpin: a loop of `radius` centred beyond the apex p, reached by straight
    tangents from a1 (on the incoming leg) and left towards b1 (on the outgoing leg). This is how
    real switchbacks fit a tight turn between close legs. Returns the arc points or None."""
    u = _unit(p - a1)
    v = _unit(b1 - p)
    cross = u[0] * v[1] - u[1] * v[0]
    ccw = cross > 0 if abs(cross) > 1e-9 else True
    w = _unit(u - v)
    if not w.any():
        return None
    # Never shrink the loop (the curvature limiter would collapse an undersized one); with short
    # legs, move it further out instead so a1 and b1 stay outside the circle.
    r = radius
    legs = min(np.hypot(*(p - a1)), np.hypot(*(b1 - p)))
    c = p + w * max(0.5 * r, 1.25 * r - legs)
    t1 = _tangent_point(a1, c, r, ccw, leaving=False)
    t2 = _tangent_point(b1, c, r, ccw, leaving=True)
    if t1 is None or t2 is None:
        return None
    return _arc(c, r, t1, t2, ccw, step)


def _simplify(pts, tol):
    """Douglas-Peucker (iterative); keeps both ends."""
    pts = np.asarray(pts, dtype=np.float64)
    if len(pts) < 3:
        return pts
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = pts[i], pts[j]
        ab = b - a
        L = np.hypot(*ab)
        rel = pts[i + 1:j] - a
        if L < 1e-12:
            d = np.hypot(rel[:, 0], rel[:, 1])
        else:
            d = np.abs(ab[0] * rel[:, 1] - ab[1] * rel[:, 0]) / L
        k = int(np.argmax(d))
        if d[k] > tol:
            m = i + 1 + k
            keep[m] = True
            stack += [(i, m), (m, j)]
    return pts[keep]


def _drop_tight_corners(p, r_min, hairpin_deg):
    """Remove vertices of ordinary corners (not hairpins) whose straights are too short for a
    0.8 * r_min arc, tightest first: the serpentine wiggles grid routing leaves on steep ground.
    The road then cuts those little corners instead of wiggling through them."""
    p = [np.asarray(q, dtype=np.float64) for q in p]
    while len(p) > 3:
        worst, worst_r = None, 0.8 * r_min
        for i in range(1, len(p) - 1):
            a, b = p[i] - p[i - 1], p[i + 1] - p[i]
            la, lb = np.hypot(*a), np.hypot(*b)
            if la < 1e-9 or lb < 1e-9:
                worst, worst_r = i, -1.0
                break
            turn = np.arccos(float(np.clip((a @ b) / (la * lb), -1.0, 1.0)))
            if np.degrees(turn) > hairpin_deg or turn < 1e-3:
                continue
            room = min(la * (0.9 if i == 1 else 0.5), lb * (0.9 if i == len(p) - 2 else 0.5))
            r_fit = room * np.tan((np.pi - turn) / 2.0)
            if r_fit < worst_r:
                worst, worst_r = i, r_fit
        if worst is None:
            break
        del p[worst]
    return np.array(p)


def _seg_dist(pts, a, b):
    """Distance from each point to segment a-b."""
    ab = b - a
    t = np.clip(((pts - a) @ ab) / max(float(ab @ ab), 1e-12), 0.0, 1.0)
    d = pts - (a + t[:, None] * ab)
    return np.hypot(d[:, 0], d[:, 1])


def _round_corners(pts, r_pref, r_min, tol, hairpin_deg=120.0, step=2.0, half_size=None, bulbs=True,
                   clearance=0.0):
    """
    Road geometry from a routed grid path: simplify it (Douglas-Peucker, `tol`) into straights,
    then join them with circular arcs, as road design does. Each corner gets `r_pref` (shrunk only
    where the straights are too short for it); hairpins (turns sharper than hairpin_deg) that can't
    get at least `r_min` that way become light-bulb loops of `r_min` (see _bulb). The result has
    no cusps, so vehicles can drive it and offset lines (markings) stay clean.
    """
    p = _simplify(pts, tol)
    if len(p) < 3:
        return p, np.ones(len(p), bool)
    p = _drop_tight_corners(p, r_min, hairpin_deg)
    n = len(p)
    seg = np.hypot(*np.diff(p, axis=0).T)

    def room(k):        # length of segment k (p[k] -> p[k+1]) a corner at either end may use
        if k == 0 or k == n - 2:
            return 0.9 * seg[k]
        return 0.5 * seg[k]

    # Pass 1: hairpins, found and built over a stretch of road rather than one vertex (routed paths
    # often turn through a short stub of two corners). Each gets a fixed arc: a fillet of r_min where
    # the legs allow it, else a light bulb clear of the rest of the road, else the largest fillet
    # that fits.
    s_cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = s_cum[-1]
    probe = 2.0 * r_min
    cands = []
    for i in range(1, n - 1):
        if s_cum[i] < 1e-6 or total - s_cum[i] < 1e-6:
            continue
        u = _unit(p[i] - _point_at(p, s_cum, max(s_cum[i] - probe, 0.0)))
        v = _unit(_point_at(p, s_cum, min(s_cum[i] + probe, total)) - p[i])
        turn = np.degrees(np.arccos(float(np.clip(u @ v, -1.0, 1.0))))
        if turn > hairpin_deg:
            cands.append((i, turn))
    apexes = []                                     # strongest turn among candidates within `probe`
    for i, turn in cands:
        if apexes and s_cum[i] - s_cum[apexes[-1][0]] < probe:
            if turn > apexes[-1][1]:
                apexes[-1] = (i, turn)
            continue
        apexes.append((i, turn))
    turns = []                                      # (s0, s1, a1, arc, b1)
    placed = []
    for k, (i, _turn) in enumerate(apexes):
        s = s_cum[i]
        lo = 0.9 * s if k == 0 else 0.5 * (s - s_cum[apexes[k - 1][0]])
        hi = 0.9 * (total - s) if k == len(apexes) - 1 else 0.5 * (s_cum[apexes[k + 1][0]] - s)
        L = min(6.0 * r_min, lo, hi)
        if L < 0.5:
            continue
        a1, b1 = _point_at(p, s_cum, s - L), _point_at(p, s_cum, s + L)
        u, v = _unit(p[i] - a1), _unit(b1 - p[i])
        if not u.any() or not v.any():
            continue
        phi = np.pi - np.arccos(float(np.clip(u @ v, -1.0, 1.0)))
        legs = min(np.hypot(*(p[i] - a1)), np.hypot(*(b1 - p[i])))
        arc = None
        t_fillet = r_min / np.tan(phi / 2.0) if phi > 1e-3 else np.inf
        # A fillet on legs that meet at a narrow V cuts its tip off (t ~ 5 r at 20 deg), losing the
        # length the climb needs; a bulb keeps it. Short fillets are fine.
        if t_fillet <= min(2.5 * r_min, 0.95 * legs):
            arc = _fillet_arc(p[i], u, v, r_min, step)
        if arc is None and bulbs:
            arc = _bulb(a1, p[i], b1, r_min, step)
            if arc is not None and half_size is not None and np.abs(arc).max() > half_size:
                arc = None
            if arc is not None and clearance > 0:
                outside = [kk for kk in range(n - 1) if s_cum[kk + 1] < s - L or s_cum[kk] > s + L]
                d = [_seg_dist(arc, p[kk], p[kk + 1]).min() for kk in outside]
                d += [np.hypot(*(arc[:, None, :] - q[None, :, :]).transpose(2, 0, 1)).min() for q in placed]
                if d and min(d) < clearance:
                    arc = None
        if arc is None and phi > 1e-3:
            arc = _fillet_arc(p[i], u, v, max(min(r_min, 0.95 * legs * np.tan(phi / 2.0)), 0.05), step)
        if arc is None:
            continue
        placed.append(arc)
        turns.append((s - L, s + L, a1, arc, b1))
    verts = [(p[0], False)]
    for i in range(1, n - 1):
        if any(t[0] - 1e-9 <= s_cum[i] <= t[1] + 1e-9 for t in turns):
            continue
        # turns starting before this vertex go in first
        while turns and turns[0][0] < s_cum[i]:
            s0, s1, a1, arc, b1 = turns.pop(0)
            verts += [(a1, False)] + [(q, True) for q in arc] + [(b1, False)]
        verts.append((p[i], False))
    for s0, s1, a1, arc, b1 in turns:
        verts += [(a1, False)] + [(q, True) for q in arc] + [(b1, False)]
    verts.append((p[-1], False))

    # Pass 2: fillet every free interior vertex. Merge coincident points first (two bulbs on one
    # short leg share their join point), so each corner sees its real neighbours.
    merged = [verts[0]]
    for pt, fx in verts[1:]:
        if np.hypot(*(pt - merged[-1][0])) < 1e-6:
            merged[-1] = (merged[-1][0], merged[-1][1] and fx)
            continue
        merged.append((pt, fx))
    verts = merged
    q = np.array([v[0] for v in verts])
    fixed = [v[1] for v in verts]
    m = len(q)
    out, out_fixed = [q[0][None]], [[True]]

    def emit(points, is_fixed):
        out.append(points)
        out_fixed.append([is_fixed] * len(points))

    for j in range(1, m - 1):
        if fixed[j]:
            emit(q[j][None], True)
            continue
        lp = np.hypot(*(q[j] - q[j - 1]))
        ln = np.hypot(*(q[j + 1] - q[j]))
        if lp < 1e-9 or ln < 1e-9:
            continue
        u = (q[j] - q[j - 1]) / lp
        v = (q[j + 1] - q[j]) / ln
        turn = np.arccos(float(np.clip(u @ v, -1.0, 1.0)))
        if turn < np.radians(0.5):
            emit(q[j][None], False)
            continue
        share_p = 1.0 if fixed[j - 1] else (0.9 if j - 1 == 0 else 0.5)
        share_n = 1.0 if fixed[j + 1] else (0.9 if j + 1 == m - 1 else 0.5)
        phi = np.pi - turn
        # Gentle bends get the preferred radius; sharp ones r_min (a big radius there would cut the
        # corner deeply and lose the length a switchback needs for its grade)
        blend = float(np.clip((np.radians(hairpin_deg) - turn) / np.radians(90.0), 0.0, 1.0))
        r_target = r_min + (max(r_pref, r_min) - r_min) * blend
        t = min(r_target / max(np.tan(phi / 2.0), 1e-9), share_p * lp, share_n * ln)  # phi 0: full reversal
        r = t * np.tan(phi / 2.0)
        if r < 0.05:
            emit(q[j][None], False)
            continue
        # Arcs that already have r_min or more are final (the curvature limiter leaves them alone)
        emit(_fillet_arc(q[j], u, v, r, step), r >= r_min * 0.999)
    out.append(q[-1][None])
    out_fixed.append([True])
    pts_out, fx_out = np.vstack(out), np.concatenate(out_fixed).astype(bool)
    keep = np.concatenate([[True], np.hypot(*np.diff(pts_out, axis=0).T) > 1e-6])
    keep[-1] = True
    return pts_out[keep], fx_out[keep]


def _densify(pts, fixed, ds):
    """Subdivide segments longer than ds (new points are free); keeps every input point."""
    out, out_fixed = [pts[:1]], [fixed[:1]]
    for i in range(1, len(pts)):
        L = float(np.hypot(*(pts[i] - pts[i - 1])))
        k = int(np.ceil(L / ds))
        if k > 1:
            f = np.arange(1, k)[:, None] / k
            out.append(pts[i - 1] + (pts[i] - pts[i - 1]) * f)
            out_fixed.append(np.zeros(k - 1, bool))
        out.append(pts[i:i + 1])
        out_fixed.append(fixed[i:i + 1])
    return np.vstack(out), np.concatenate(out_fixed)


def _limit_curvature(pts, r_min, fixed=None, iters=3000):
    """Relax the points where the path turns tighter than r_min (Laplacian steps on the offending
    points and their neighbours; endpoints and `fixed` points never move, so finished arcs such as
    switchback loops can't shrink). Removes the short serpentine wiggles that grid routing leaves on
    steep ground, at the cost of a little length there."""
    ds = max(r_min / 4.0, 1.0)
    pts = np.asarray(pts, dtype=np.float64)
    if fixed is None:
        p = resample_polyline(pts, ds)
        movable = np.ones(len(p), bool)
    else:
        p, fx = _densify(pts, np.asarray(fixed, bool), ds)
        movable = ~fx
    if len(p) < 3:
        return p
    movable = movable[1:-1]
    kmax = 1.05 / r_min
    # Each point may move at most this far: enough to iron out a wiggle, never enough to pull a
    # whole stretch onto the chord between two fixed arcs (which would leave reversals there)
    p0 = p.copy()
    max_move = 0.75 * r_min
    for it in range(iters):
        d = np.diff(p, axis=0)
        L = np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)
        ang = np.abs(np.arctan2(d[1:, 0] * d[:-1, 1] - d[1:, 1] * d[:-1, 0], np.einsum("ij,ij->i", d[1:], d[:-1])))
        bad = ang / (0.5 * (L[1:] + L[:-1])) > kmax
        if not bad.any():
            break
        sel = bad.copy()
        sel[1:] |= bad[:-1]
        sel[:-1] |= bad[1:]
        sel &= movable
        if not sel.any():
            break
        mid = 0.5 * (p[:-2] + p[2:])
        inner = p[1:-1]
        inner[sel] += 0.5 * (mid[sel] - inner[sel])
        off = p - p0
        dist = np.hypot(off[:, 0], off[:, 1])
        far = dist > max_move
        if far.any():
            p[far] = p0[far] + off[far] * (max_move / dist[far])[:, None]
    return p


def _segments_cross(p1, p2, q1, q2):
    """Intersection point of segments p1-p2 and q1-q2, or None."""
    d1, d2 = p2 - p1, q2 - q1
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-12:
        return None
    w = q1 - p1
    t = (w[0] * d2[1] - w[1] * d2[0]) / den
    u = (w[0] * d1[1] - w[1] * d1[0]) / den
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return p1 + d1 * t
    return None


def _remove_loops(p, max_loop):
    """Cut out self-intersection loops shorter than max_loop (m): keep the crossing point."""
    from scipy.spatial import cKDTree
    for _ in range(50):
        if len(p) < 4:
            return p
        seg = np.hypot(*np.diff(p, axis=0).T)
        s_cum = np.concatenate([[0.0], np.cumsum(seg)])
        mid = 0.5 * (p[:-1] + p[1:])
        pairs = cKDTree(mid).query_pairs(float(seg.max()) * 1.01 + 1e-6, output_type="ndarray")
        best = None
        for i, j in pairs:
            i, j = (int(i), int(j)) if i < j else (int(j), int(i))
            if j - i < 2 or s_cum[j] - s_cum[i + 1] > max_loop:
                continue
            x = _segments_cross(p[i], p[i + 1], p[j], p[j + 1])
            if x is not None and (best is None or i < best[0]):
                best = (i, j, x)
        if best is None:
            return p
        i, j, x = best
        p = np.vstack([p[:i + 1], x[None], p[j + 1:]])
    return p


def _remove_cusps(p, r_limit):
    """Remove the sharpest vertex while any turns tighter than r_limit (the corner gets cut a little
    more each time). A last line of defence: real turns are built as arcs before this runs."""
    p = [q for q in np.asarray(p, dtype=np.float64)]
    k_max = 1.0 / r_limit
    while len(p) > 2:
        a = np.asarray(p)
        d = np.diff(a, axis=0)
        L = np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)
        ang = np.abs(np.arctan2(d[1:, 0] * d[:-1, 1] - d[1:, 1] * d[:-1, 0], np.einsum("ij,ij->i", d[1:], d[:-1])))
        k = ang / (0.5 * (L[1:] + L[:-1]))
        i = int(np.argmax(k))
        if k[i] <= k_max:
            break
        del p[i + 1]
    return np.asarray(p)


def _point_at(pts, s_cum, s):
    i = int(np.clip(np.searchsorted(s_cum, s) - 1, 0, len(pts) - 2))
    seg = s_cum[i + 1] - s_cum[i]
    f = 0.0 if seg <= 1e-12 else (s - s_cum[i]) / seg
    return pts[i] + (pts[i + 1] - pts[i]) * f


def _merge_collinear(pts):
    """Drop interior path nodes where the move direction doesn't change, so straight runs
    become single segments (Chaikin then only rounds the real corners)."""
    if len(pts) < 3:
        return pts
    d = np.diff(pts, axis=0)
    d = d / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-12)
    turn = np.abs(d[1:, 0] * d[:-1, 1] - d[1:, 1] * d[:-1, 0]) > 1e-6
    keep = np.concatenate([[True], turn, [True]])
    return pts[keep]


BENCH_SLOPE = 1.0      # side slope between two road benches (a 1:1 cut), for leg separation


def _separate_legs(road, params, others=(), iterations=80):
    """
    Push apart stretches of one road that fold back alongside each other (switchback legs) closer
    than two benches need: road widths and shoulders plus room for the slope between their
    heights (|dh| / BENCH_SLOPE). Narrow hairpins otherwise leave legs a few metres apart at very
    different heights; the second stamp then cuts a cliff into the first. Moves are smoothed along
    the road and fade to zero at both ends (destination, junction). Returns True if it moved.
    others: [(points, heights, params, is_parent)] of roads already profiled; this road also keeps
    bench room from them (they stay put), except its own junction approach to the parent.
    """
    from scipy.spatial import cKDTree
    pts = np.asarray(road.points, dtype=np.float64).copy()
    h = np.asarray(road.heights, dtype=np.float64)
    if len(pts) < 8 or len(h) != len(pts):
        return False
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    spacing = max(float(s[-1]) / (len(pts) - 1), 1e-6)
    base = params.width + 2.0 * params.shoulder + 1.0
    radius = min(base + float(h.max() - h.min()) / BENCH_SLOPE, base + 40.0)
    ends = np.clip(np.minimum(s, s[-1] - s) / (3.0 * base), 0.0, 1.0)[:, None]
    moved = False
    for _ in range(iterations):
        disp = np.zeros_like(pts)
        count = np.zeros(len(pts))
        pairs = cKDTree(pts).query_pairs(r=radius, output_type="ndarray")
        if len(pairs):
            i, j = pairs[:, 0], pairs[:, 1]
            diff = pts[i] - pts[j]
            d = np.linalg.norm(diff, axis=1)
            need = base + np.abs(h[i] - h[j]) / BENCH_SLOPE
            # Folded pairs only: far apart along the road but close in plan (not one straight stretch)
            bad = (d < need) & (d < 0.7 * np.abs(s[i] - s[j])) & (d > 1e-6)
            if bad.any():
                i, j, diff, d, need = i[bad], j[bad], diff[bad], d[bad], need[bad]
                # 0.75 of the shortfall each: the smoothing below damps it, this converges in ~20 steps
                push = diff / d[:, None] * (0.75 * (need - d))[:, None]
                np.add.at(disp, i, push)
                np.add.at(disp, j, -push)
                np.add.at(count, i, 1.0)
                np.add.at(count, j, 1.0)
        for opts, oh, op, link in others:
            # link: which end of this road joins that one (True / "end", "start", "both"), or False
            ob = params.width / 2.0 + params.shoulder + op.width / 2.0 + op.shoulder + 1.0
            r_o = min(ob + float(np.abs(h).max() + np.abs(oh).max()), ob + 40.0)
            hits = cKDTree(opts).query_ball_point(pts, r=r_o)
            at_end = link in (True, "end", "both")
            at_start = link in ("start", "both")
            for a, lst in enumerate(hits):
                if not lst or (at_end and s[-1] - s[a] < 3.0 * ob) or (at_start and s[a] < 3.0 * ob):
                    continue
                lst = np.asarray(lst)
                diff = pts[a] - opts[lst]
                d = np.linalg.norm(diff, axis=1)
                need = ob + np.abs(h[a] - oh[lst]) / BENCH_SLOPE
                bad = (d < need) & (d > 1e-6)
                if bad.any():
                    k = np.argmax(need[bad] - d[bad])
                    dd, dv, nd = d[bad][k], diff[bad][k], need[bad][k]
                    disp[a] += dv / dd * (nd - dd)       # only this road moves
                    count[a] += 1.0
        if not count.any():
            break
        disp /= np.maximum(count, 1.0)[:, None]
        disp = sp_ndimage.gaussian_filter1d(disp, max(base / spacing, 1.0), axis=0, mode="nearest")
        pts += disp * ends
        moved = True
    if moved:
        road.points = pts
    return moved


def _merge_junction(pts, h, parent, params, pparams, max_dh, px=0.0, sigma=0.0, spans=(), keep_first=False):
    """
    The last samples of a joining road that lie on its parent's surface (within its half width and
    shoulder) take the parent's height there, and the profile before them is grade-limited towards
    the first of them. Pinning only the very end left the junction mouth up to the grade limit
    times its length off the parent, which the parent's stamp then cut into a step.
    keep_first: the first sample is pinned too (the road's other end joins a road as well): the
    grade limit then works within both pins instead of moving the first one.
    """
    from scipy.spatial import cKDTree
    if parent.heights is None or len(parent.points) < 2 or len(pts) < 3:
        return h
    dense = resample_polyline(parent.points, 1.0)
    dist = cKDTree(dense).query(pts)[0]
    from src.core.road_carving import FLAT_PIXELS
    flat = max(pparams.shoulder, FLAT_PIXELS * px)      # the parent's flat strip (carve_roads)
    on = dist <= pparams.width / 2.0 + flat + params.width / 2.0
    if not on[-1]:
        return h
    t = len(pts) - 1
    while t > 0 and on[t - 1]:
        t -= 1
    if t >= len(pts) - 1:
        return h
    h = np.array(h, dtype=np.float64, copy=True)
    # Exact heights on the parent's centreline for the merged samples (few of them)
    merged = np.array([value_at_param(parent.heights, nearest_on_polyline(parent.points, q)[1])
                       for q in pts[t:]])
    # Ease the approach onto the parent's surface over ~3 smoothing lengths (a smoothstep, no
    # corner); the clamp only acts if that would be steeper than the max grade
    span = max(int(round(3.0 * sigma)), 3)
    first = float(h[0])
    if keep_first:
        span = max(min(span, t // 2), 1)      # the ease must not reach the other pinned end
    idx = np.arange(t + 1)
    x = np.clip((idx - (t - span)) / span, 0.0, 1.0)
    h[:t + 1] += (merged[0] - h[t]) * x * x * (3.0 - 2.0 * x)
    h[t:] = merged
    h[:t + 1] = _clamp_pins(h[:t + 1], max_dh[:t], pin_start=first if keep_first else None, pin_end=h[t])
    return h


def _trim_parallel_approach(road, parent, classes, px=0.0):
    """
    A joining road whose last stretch runs inside its parent's corridor (beside it, closer than
    their half widths plus shoulders) would share the parent's surface at another height: the
    parent's stamp then cuts a step into it. Cut such a tail where the road enters the corridor;
    compute_profiles snaps the new end onto the parent's centreline, a short straight link.
    A normal (steep-angle) approach is only ~one corridor width long and is left alone.
    """
    from scipy.spatial import cKDTree
    pts = np.asarray(road.points, dtype=np.float64)
    if len(pts) < 4 or parent is None or len(parent.points) < 2:
        return pts
    from src.core.road_carving import FLAT_PIXELS
    pp, cp = road_params(parent, classes), road_params(road, classes)
    # The parent's flat strip (carve_roads) plus this road's half width and shoulder
    clearance = (pp.width / 2.0 + max(pp.shoulder, FLAT_PIXELS * px) + cp.width / 2.0 + cp.shoulder + 1.0)
    dense = resample_polyline(parent.points, 1.0)
    dist = cKDTree(dense).query(pts)[0]
    outside = np.flatnonzero(dist > clearance)
    if outside.size == 0:
        return pts
    last_out = int(outside[-1])
    if last_out >= len(pts) - 2:
        return pts
    tail = np.linalg.norm(np.diff(pts[last_out:], axis=0), axis=1).sum()
    if tail <= 1.5 * clearance:
        return pts
    # Keep the first sample inside the corridor; its end is snapped onto the parent later
    return pts[:last_out + 2].copy()


def _clamp_grade(h, max_dh, pin_end=None):
    """Limit |h[i+1]-h[i]| <= max_dh[i] (per segment); forward then backward pass.
    The backward pass starts at the (optionally pinned) end, so the result satisfies
    every limit and keeps the pin."""
    h = h.tolist()
    max_dh = np.broadcast_to(np.asarray(max_dh, dtype=np.float64), (len(h) - 1,)).tolist()
    n = len(h)
    for i in range(1, n):
        lo, hi = h[i - 1] - max_dh[i - 1], h[i - 1] + max_dh[i - 1]
        if h[i] < lo:
            h[i] = lo
        elif h[i] > hi:
            h[i] = hi
    if pin_end is not None:
        h[-1] = pin_end
    for i in range(n - 2, -1, -1):
        lo, hi = h[i + 1] - max_dh[i], h[i + 1] + max_dh[i]
        if h[i] < lo:
            h[i] = lo
        elif h[i] > hi:
            h[i] = hi
    return np.asarray(h)


def _clamp_pins(h, max_dh, pin_start=None, pin_end=None):
    """_clamp_grade with optional pins at both ends: the profile is first kept inside the max-grade
    cones of both pins (so they can both be met), then grade-limited towards the end pin."""
    if pin_start is None:
        return _clamp_grade(h, max_dh, pin_end)
    h = np.array(h, dtype=np.float64, copy=True)
    md = np.broadcast_to(np.asarray(max_dh, dtype=np.float64), (len(h) - 1,))
    from_start = np.concatenate([[0.0], np.cumsum(md)])
    lo, hi = pin_start - from_start, pin_start + from_start
    if pin_end is not None:
        to_end = from_start[-1] - from_start
        lo, hi = np.maximum(lo, pin_end - to_end), np.minimum(hi, pin_end + to_end)
        hi = np.maximum(hi, lo)
    h = np.clip(h, lo, hi)
    h[0] = pin_start
    h = _clamp_grade(h, md, pin_end)
    h[0] = pin_start
    return h


def _vertical_curves(h, sigma, max_dh, pin=None, spans=(), env=None, pin_start=None):
    """Round the profile's crests and dips (the grade clamp leaves kinks there, which throw cars
    at speed): a Gaussian pass of `sigma` samples, which never steepens the profile past its
    max grade. The junction ends stay pinned and bridge decks stay above water. Decks are rounded
    too: kept straight, their ends made a sharp crest or dip at every abutment."""
    if sigma < 0.5 or len(h) < 3:
        return h
    w = ws = None
    if pin is not None:
        w = np.clip(1.0 - (len(h) - 1 - np.arange(len(h))) / max(3.0 * sigma, 1.0), 0.0, 1.0)
    if pin_start is not None:
        ws = np.clip(1.0 - np.arange(len(h)) / max(3.0 * sigma, 1.0), 0.0, 1.0)

    def smooth(x):
        x = sp_ndimage.gaussian_filter1d(np.asarray(x, dtype=np.float64), sigma, mode="nearest")
        if w is not None:
            x = x + (pin - x[-1]) * w
        if ws is not None:
            x = x + (pin_start - x[0]) * ws
        return x

    hs = smooth(h)
    if env is not None:
        # Lifting the deck to clear water with the bare envelope (max-grade ramps) leaves a sharp
        # hump; a smooth cover of it (max filter, then Gaussian: still >= env) alternated with the
        # smoothing lifts it in one long crest
        cover = sp_ndimage.gaussian_filter1d(
            sp_ndimage.maximum_filter1d(env, size=int(6.0 * sigma) + 1, mode="nearest"), sigma, mode="nearest")
        for _ in range(3):
            hs = smooth(np.maximum(hs, cover))
        hs = np.maximum(hs, env)
    # Deck ends, the junction blend and uneven sample spacing: back within max grade
    hs = _clamp_pins(hs, max_dh, pin_start, pin)
    if env is not None:
        hs = np.maximum(hs, env)
    return hs


def sample_spacing(size, n):
    """Centreline sample spacing used for profiles and carving."""
    px = size / (n - 1)
    return float(np.clip(px * 0.5, 0.1, 2.0))


def _runs(flags):
    """[(first, last)] inclusive index ranges where flags is True."""
    f = np.concatenate([[False], np.asarray(flags, bool), [False]])
    d = np.diff(f.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1))


def _lipschitz_envelope(m, max_dh):
    """Smallest profile >= m whose per-segment change stays within max_dh (two passes)."""
    out = np.array(m, dtype=np.float64)
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1] - max_dh[i - 1])
    for i in range(len(out) - 2, -1, -1):
        out[i] = max(out[i], out[i + 1] - max_dh[i])
    return out


def find_bridge_spans(pts, terrain, h_free, water, ds, bridge, join_end, join_start=False):
    """
    Bridge spans (inclusive sample ranges) where the grade-limited road would ride far above
    the ground or crosses water. Gaps under ~20 m between candidate runs are merged, each
    span is extended by the abutment length, and spans that are too long, touch the road's
    ends or sit within `junction_gap` of a junction end are rejected.
    """
    if bridge is None or not bridge.enabled or len(pts) < 4:
        return []
    start_gap = int(np.ceil(bridge.junction_gap / ds)) if join_start else 0
    cond = h_free - terrain > bridge.min_clearance
    if water is not None:
        cond |= water > terrain + 0.05
    runs = _runs(cond)
    if not runs:
        return []
    merge_gap = int(np.ceil(20.0 / ds))
    merged = [list(runs[0])]
    for a, b in runs[1:]:
        if a - merged[-1][1] <= merge_gap:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    ext = int(np.ceil(bridge.abutment / ds))
    last = len(pts) - 1
    end_gap = int(np.ceil(bridge.junction_gap / ds)) if join_end else 1
    spans = []
    for a, b in merged:
        a, b = a - ext, b + ext
        if a <= start_gap or b >= last - end_gap + 1 or b >= last:
            continue
        if (b - a) * ds > bridge.max_span:
            continue
        if spans and a <= spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], b)
        else:
            spans.append((int(a), int(b)))
    return spans


CAUSEWAY_CLEARANCE = 1.0  # m: road surface above water it crosses without a bridge


def _floor_value(spec, pts, network, classes):
    """Height of a height_floor entry: a number, or ("over", road index, clearance): the highest point
    of that road within its half width (+ 5 m) of `pts`, plus the clearance."""
    if not isinstance(spec, (tuple, list)):
        return float(spec)
    _kind, j, clearance = spec
    other = network.roads[int(j)] if 0 <= int(j) < len(network.roads) else None
    if other is None or other.heights is None or len(other.points) < 2:
        return -np.inf
    from scipy.spatial import cKDTree
    reach = road_params(other, classes).width / 2.0 + 5.0
    hits = cKDTree(other.points).query_ball_point(pts, reach)
    idx = sorted({k for lst in hits for k in lst})
    if not idx:
        return -np.inf
    return float(np.max(np.asarray(other.heights)[idx])) + float(clearance)


def _profile_one(road, network, hm, n, size, ds, classes, max_deviation, bridge, wl):
    """Resample one road and compute its heights and bridge spans (in place)."""
    params = road_params(road, classes)
    grade = (road.meta or {}).get("max_grade")
    if grade:               # designed roads with their own grade limit (interchange ramps)
        params = replace(params, max_grade=float(grade))
    if road.kind == "ring":
        # A roundabout: a closed loop on a level plateau (the approaches pin to it)
        pts = resample_polyline(road.points, ds)
        cr = world_to_pixel(pts, size, n)
        terrain = sp_ndimage.map_coordinates(hm, [cr[:, 1], cr[:, 0]], order=1, mode="nearest")
        road.points, road.bridges = pts, []
        road.heights = np.full(len(pts), float(np.median(terrain)))
        return
    designed = road.kind != "road" or road.source == "interchange"   # geometry laid out on purpose
    if road.join_road is not None and not designed:
        road.points = _trim_parallel_approach(road, network.roads[road.join_road], classes, size / (n - 1))
    pts = resample_polyline(road.points, ds)
    road.points = pts
    road.bridges = []
    cr = world_to_pixel(pts, size, n)
    terrain = sp_ndimage.map_coordinates(hm, [cr[:, 1], cr[:, 0]], order=1, mode="nearest")
    h = sp_ndimage.gaussian_filter1d(terrain, max(params.profile_smoothing / ds, 0.1),
                                     mode="nearest")
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    blend = max(2.0 * params.profile_smoothing, 10.0)
    pin = pin_start = None
    if road.join_road is not None and network.roads[road.join_road].heights is not None:
        parent = network.roads[road.join_road]
        # Parent was resampled for carving: re-snap onto its final centreline
        jp, param = nearest_on_polyline(parent.points, pts[-1])
        if road.kind == "road":         # ramps meet a carriageway's edge, not the centreline
            pts[-1] = jp
        road.join_param = param
        pin = value_at_param(parent.heights, param)
        w = np.clip(1.0 - (s[-1] - s) / blend, 0.0, 1.0)
        h = h + (pin - h[-1]) * w
    if road.start_join is not None and network.roads[road.start_join].heights is not None:
        parent = network.roads[road.start_join]
        jp, param = nearest_on_polyline(parent.points, pts[0])
        if road.kind == "road":
            pts[0] = jp
        road.start_param = param
        pin_start = value_at_param(parent.heights, param)
        w = np.clip(1.0 - s / blend, 0.0, 1.0)
        h = h + (pin_start - h[0]) * w
    max_dh = params.max_grade * np.linalg.norm(np.diff(pts, axis=0), axis=1)
    h = _clamp_pins(h, max_dh, pin_start, pin)

    water = None
    if wl is not None:
        wcr = world_to_pixel(pts, size, wl.shape[0])
        water = sp_ndimage.map_coordinates(wl, [wcr[:, 1], wcr[:, 0]], order=0, mode="nearest")
    # Fording classes never bridge water (gorges still get bridges by clearance)
    spans = find_bridge_spans(pts, terrain, h, None if params.fords else water, ds, bridge, road.join_road is not None,
                              road.start_join is not None)
    # Spans the layout asked for (overpasses), merged with the found ones
    for s0, s1 in getattr(road, "forced_bridges", None) or []:
        # the samples at or just outside [s0, s1] (tolerant of rounding in the arc lengths)
        a = int(np.searchsorted(s, s0 + 1e-6, side="right")) - 1
        b = int(np.searchsorted(s, s1 - 1e-6))
        a, b = max(1, a), min(len(pts) - 2, b)
        if b > a:
            spans.append((a, b))
    if spans:
        spans.sort()
        merged = [list(spans[0])]
        for a, b in spans[1:]:
            if a <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        spans = [(int(a), int(b)) for a, b in merged]
    # Water the road crosses without a bridge (too long, too near a junction, bridges off): a
    # causeway, an embankment CAUSEWAY_CLEARANCE above the water. Classes with Fords wade through
    # on the bed instead (off-road trails: snorkel-deep crossings).
    causeway = None
    if water is not None and not params.fords:
        causeway = water > terrain
        for a, b in spans:
            causeway[a:b + 1] = False
        causeway = causeway if causeway.any() else None
    floors = []
    for s0, s1, spec in getattr(road, "height_floor", None) or []:
        sel = (s >= s0) & (s <= s1)
        if sel.any():
            value = _floor_value(spec, pts[sel], network, classes)
            if np.isfinite(value):
                floors.append((sel, value))

    env = None
    if spans or causeway is not None or floors:
        # Straight deck between the span ends, clear of water
        h = h.copy()
        lift = np.full(len(h), -np.inf)
        dev = np.full(len(h), np.inf if max_deviation is None else float(max_deviation))
        if causeway is not None:
            lift[causeway] = water[causeway] + CAUSEWAY_CLEARANCE
            dev[causeway] = np.inf
        for a, b in spans:
            # Deck ends sit on the ground at the abutments (the smoothed profile dips
            # towards the gap), straight in between
            ha, hb = max(h[a], terrain[a]), max(h[b], terrain[b])
            h[a:b + 1] = np.linspace(ha, hb, b - a + 1)
            dev[a:b + 1] = np.inf
            if water is not None:
                wet = water[a:b + 1] > terrain[a:b + 1]
                lift[a:b + 1] = np.where(wet, water[a:b + 1] + bridge.water_clearance, -np.inf)
        for sel, value in floors:
            # Overpasses and plateaus: the profile rises at the max grade to clear them
            lift[sel] = np.maximum(lift[sel], value)
            dev[sel] = np.inf
        if floors:
            # The approaches too may leave the ground by the floor's height
            reach = _lipschitz_envelope(lift, max_dh) - terrain
            dev = np.where(np.isfinite(reach) & (reach > 0), np.maximum(dev, reach + 0.5), dev)
        env = _lipschitz_envelope(lift, max_dh) if np.isfinite(lift).any() else None
        if env is not None:
            h = np.maximum(h, env)
        if max_deviation is not None:
            for _ in range(3):
                h = _clamp_pins(np.clip(h, terrain - dev, terrain + dev), max_dh, pin_start, pin)
                if env is not None:
                    h = np.maximum(h, env)
        road.bridges = spans
    elif max_deviation is not None:
        for _ in range(3):
            h = _clamp_pins(np.clip(h, terrain - max_deviation, terrain + max_deviation),
                            max_dh, pin_start, pin)
    h = _vertical_curves(h, params.profile_smoothing / ds, max_dh, pin, road.bridges, env, pin_start)
    if road.join_road is not None and network.roads[road.join_road].heights is not None:
        h = _merge_junction(pts, h, network.roads[road.join_road], params, road_params(
            network.roads[road.join_road], classes), max_dh, size / (n - 1),
            params.profile_smoothing / ds, road.bridges,
            keep_first=road.start_join is not None and network.roads[road.start_join].heights is not None)
    if road.start_join is not None and network.roads[road.start_join].heights is not None:
        h = _merge_junction(pts[::-1], h[::-1], network.roads[road.start_join], params, road_params(
            network.roads[road.start_join], classes), max_dh[::-1], size / (n - 1),
            params.profile_smoothing / ds, road.bridges,
            keep_first=road.join_road is not None and network.roads[road.join_road].heights is not None)[::-1]
    road.heights = np.ascontiguousarray(h)


def profile_order(network):
    """Road indices with every road after the roads it joins (and the roads its height floors clear):
    index order where that holds already, as the layout builds parents first."""
    roads = network.roads
    deps = []
    for r in roads:
        d = {j for j in (r.join_road, r.start_join) if j is not None and 0 <= j < len(roads)}
        for _s0, _s1, spec in getattr(r, "height_floor", None) or []:
            if isinstance(spec, (tuple, list)) and 0 <= int(spec[1]) < len(roads):
                d.add(int(spec[1]))
        deps.append(d)
    order, state = [], [0] * len(roads)          # 0 new, 1 visiting, 2 done
    for root in range(len(roads)):
        if state[root]:
            continue
        stack = [(root, iter(sorted(deps[root])))]
        state[root] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                state[node] = 2
                order.append(node)
            elif state[nxt] == 0:
                state[nxt] = 1
                stack.append((nxt, iter(sorted(deps[nxt]))))
            # state 1: a cycle (shouldn't happen); its pin falls back to whatever is there
    return order


def compute_profiles(network, heightmap, size, classes, max_deviation=None, cancel=None, bridge=None,
                     water_level=None):
    """
    Resample each road for carving and compute its surface heights (in place).

    max_deviation: if set, the profile is kept within +-max_deviation metres of the terrain
        under the centreline (alternating with the grade clamp; the grade wins where the
        two conflict). Stops smoothing from producing huge cuttings and embankments.
    bridge: BridgeParams or None. Where the grade-limited (unclamped) profile rides more
        than `min_clearance` above the ground, or the road crosses water, the road becomes
        a bridge: the deck runs straight between the span ends, at least `water_clearance`
        above water, and the deviation clamp is lifted there. Spans are stored in
        `road.bridges` (sample index ranges) and left uncarved by carve_roads.
    water_level: optional square grid of water surface heights (NaN where dry).
    """
    cancel = cancel or _noop
    hm = np.asarray(heightmap, dtype=np.float64)
    n = hm.shape[0]
    ds = sample_spacing(size, n)
    wl = None
    if water_level is not None:
        wl = np.nan_to_num(np.asarray(water_level, dtype=np.float64), nan=-1e9)
    finished = []
    for index in profile_order(network):
        road = network.roads[index]
        cancel()
        _profile_one(road, network, hm, n, size, ds, classes, max_deviation, bridge, wl)
        finished.append(index)
        if road.kind != "road" or road.source == "interchange":
            continue        # laid out on purpose (ramps, rings, overpasses): never pushed around
        # Switchback legs that ended up side by side at different heights can't both be built:
        # push them apart until each pair has room for the slope between the two benches
        def link(k):
            e, s_ = road.join_road == k, road.start_join == k
            return "both" if e and s_ else "end" if e else "start" if s_ else False
        done = [(r.points, r.heights, road_params(r, classes), link(k))
                for k in finished[:-1] for r in [network.roads[k]]
                if r.heights is not None and len(r.points) > 1 and r.kind == "road"]
        for _round in range(3):
            moved = _separate_legs(road, road_params(road, classes), done)
            if not moved:
                break
            _profile_one(road, network, hm, n, size, ds, classes, max_deviation, bridge, wl)
    return network
