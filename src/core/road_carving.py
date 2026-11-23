"""
Carve a road network into a heightmap.

Roads are stamped one at a time in priority order (C, then B, then A; parents after
their branches), each against the terrain as already modified by earlier stamps. So
where roads are close (switchback legs, junctions) their earthworks combine into
continuous banks instead of seams, and main roads win where they overlap.

Per road, pixels near it (tiles within reach of its centreline) are matched to the
nearest centreline sample with a KD-tree, refined by projecting onto the adjacent
segments. That gives the lateral distance d and the road surface height h_r. Cross-section:

    d <= w/2              road surface: h_r minus camber (crowned)
    w/2 < d <= w/2+sh     shoulder: flat at the surface-edge height
    beyond (e = d-edge)   earthworks: clip(current, edge - fill*e, edge + cut*e)
                          -> embankment where the road is above the ground (fill),
                             cutting where below (cut), plus a V-ditch in cuts
    near max_width        smooth fade back to the current terrain

In mud sections (`road.mud`, src/core/road_mud.py) the surface and shoulder get ruts, holes and
berms on top of that cross-section.

Pixels whose nearest sample lies in a bridge span (`road.bridges`) are left untouched:
the valley or river stays open under the deck and no road surface is painted there. The
abutments are the exception (`abutment_flags`): the first and last few metres of each span are
carved as road, so the ground under the deck's ends is the road surface, and the crown flattens
towards every span (`camber_factor`) to meet the flat deck without a step.

Everything runs on the CPU (scipy); callers move results to the compute device.
"""
import numpy as np
from scipy.ndimage import binary_dilation
from scipy.spatial import cKDTree

from src.core.roads import ROAD_CLASSES, world_to_pixel, road_params, class_rank
from src.core.road_mud import mud_envelope, mud_delta, _arclength

TILE = 32
# Pixels whose bilinear footprint reaches the road surface hold road height: a car on the surface
# interpolates between the 4 posts around it, so the flat strip must reach ~1.5 pixels past the
# edge. Narrower, a road crossing the grid diagonally rides a sawtooth of road and bank posts.
FLAT_PIXELS = 1.5
# Divided roads: medians at least this wide (m) are verge, painted with the ground around (narrower ones
# are paved, with a barrier down the middle)
WIDE_MEDIAN = 6.0
ISLAND_KERB = 0.15      # m: a roundabout's island above its ring
# Bridge abutments: the road is carved this far into each span (m, or pixels), under the deck's end
ABUTMENT = 3.0
ABUTMENT_PIXELS = 1.5
ABUTMENT_SHARE = 0.2    # of the span's length at most
UNDER_DECK = 2.5        # m the ground stays below a bridge deck's top (MeshRoad depth 1.5 m + 1 m)
CAMBER_FADE = 20.0     # m before a bridge over which the road's crown flattens to meet the flat deck


def _stamp_order(road):
    """Less important roads are stamped first (later stamps win where roads overlap); a roundabout
    ring goes after the roads it joins, ramps before their highway."""
    rank = class_rank(road.cls)
    if road.kind == "ring":
        rank -= 0.5
    return -rank


def _smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def _candidate_pixels(pts_px, reach_px, n):
    """Pixels in TILE x TILE tiles within reach of the samples -> (rows, cols)."""
    nt = (n + TILE - 1) // TILE
    rt = int(np.ceil(reach_px / TILE))
    tiles = np.zeros((nt, nt), dtype=bool)
    t = np.clip((pts_px // TILE).astype(np.int64), 0, nt - 1)
    tiles[t[:, 1], t[:, 0]] = True
    if rt > 0:
        tiles = binary_dilation(tiles, structure=np.ones((2 * rt + 1, 2 * rt + 1), dtype=bool))
    ty, tx = np.nonzero(tiles)
    off = np.arange(TILE)
    rows = (ty[:, None, None] * TILE + off[None, :, None]) * np.ones((1, 1, TILE), dtype=np.int64)
    cols = (tx[:, None, None] * TILE + off[None, None, :]) * np.ones((1, TILE, 1), dtype=np.int64)
    rows, cols = rows.ravel(), cols.ravel()
    inside = (rows < n) & (cols < n)
    return rows[inside], cols[inside]


def project_pixels(pts_px, values, reach_px, n):
    """
    Pixels within `reach_px` of a polyline (pixel coords (M, 2) as col/row), each projected
    onto the nearest point of the polyline. Returns (rows, cols, distance in pixels,
    nearest sample index, [each array of `values` interpolated at the projection]) or None.
    """
    pts_px = np.asarray(pts_px, dtype=np.float64)
    rows, cols = _candidate_pixels(pts_px, reach_px, n)
    q = np.column_stack([cols, rows]).astype(np.float64)
    dist, j = cKDTree(pts_px).query(q, distance_upper_bound=reach_px, workers=-1)
    near = np.isfinite(dist)
    rows, cols, q, j = rows[near], cols[near], q[near], j[near]
    if rows.size == 0:
        return None
    values = [np.asarray(v, dtype=np.float64) for v in values]
    best_d2 = np.full(len(q), np.inf)
    best_v = [np.zeros(len(q)) for _ in values]
    last = len(pts_px) - 1
    # Refine to the nearest point on the two segments adjacent to the nearest sample
    for j0, j1 in ((np.maximum(j - 1, 0), j), (j, np.minimum(j + 1, last))):
        a, b = pts_px[j0], pts_px[j1]
        ab = b - a
        denom = np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-12)
        t = np.clip(np.einsum("ij,ij->i", q - a, ab) / denom, 0.0, 1.0)
        diff = q - (a + ab * t[:, None])
        d2 = np.einsum("ij,ij->i", diff, diff)
        better = d2 < best_d2
        best_d2 = np.where(better, d2, best_d2)
        for k, v in enumerate(values):
            best_v[k] = np.where(better, v[j0] * (1.0 - t) + v[j1] * t, best_v[k])
    return rows, cols, np.sqrt(best_d2), j, best_v


def bridge_flags(road):
    """Bool per centreline sample: inside a bridge span (or None without bridges)."""
    spans = getattr(road, "bridges", None) or []
    if not spans:
        return None
    flags = np.zeros(len(road.points), dtype=bool)
    for a, b in spans:
        flags[a:b + 1] = True
    return flags


def _sample_arclength(road):
    pts = np.asarray(road.points, np.float64)
    return np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])


def abutment_flags(road, px):
    """
    Like bridge_flags, but each span shrunk by its abutments: the first and last
    max(ABUTMENT, ABUTMENT_PIXELS x px) m of the span (at most ABUTMENT_SHARE of it) are carved as road.
    The deck (MeshRoad) overlaps the road by ~1.5 m beyond the span ends; the ground under that overlap
    and the first metres under the deck must be the road surface itself, or the terrain drops away
    inside the cell at the deck's end and the wheels fall into a gap or hit the deck's edge.
    """
    spans = getattr(road, "bridges", None) or []
    if not spans:
        return None
    s = _sample_arclength(road)
    flags = np.zeros(len(road.points), dtype=bool)
    for a, b in spans:
        length = s[b] - s[a]
        ext = min(max(ABUTMENT, ABUTMENT_PIXELS * px), ABUTMENT_SHARE * length)
        flags[a:b + 1] = (s[a:b + 1] > s[a] + ext) & (s[a:b + 1] < s[b] - ext)
    return flags


def camber_factor(road):
    """Per sample 0..1: the crown's share. A bridge deck (MeshRoad) is flat across, so the crown fades
    out over CAMBER_FADE m before every span (a cambered road met the deck's end with a step of
    camber x half width, 25 cm on a highway)."""
    spans = getattr(road, "bridges", None) or []
    if not spans:
        return None
    s = _sample_arclength(road)
    dist = np.full(len(s), np.inf)
    for a, b in spans:
        inside = (s >= s[a]) & (s <= s[b])
        dist = np.minimum(dist, np.where(inside, 0.0, np.minimum(np.abs(s - s[a]), np.abs(s - s[b]))))
    return _smoothstep(dist / CAMBER_FADE)


def carve_roads(heightmap, size, network, classes, earthworks):
    """
    heightmap: (N, N) array (CPU). Not modified.
    network: RoadNetwork with points/heights from compute_profiles (and optional bridges).
    classes: {"A": RoadClassParams, ...}; earthworks: EarthworkParams.
    Returns (carved heightmap float32, {"A"/"B"/"C": uint8 surface coverage mask}).
    """
    out = np.array(heightmap, dtype=np.float32, copy=True)
    n = out.shape[0]
    masks = {c: np.zeros((n, n), dtype=np.uint8) for c in ROAD_CLASSES}
    surface = np.zeros((n, n), dtype=bool)      # road surface + flat strip of roads stamped so far
    px = size / (n - 1)  # metres per pixel

    order = sorted(
        (i for i, r in enumerate(network.roads)
         if r.heights is not None and len(r.points) >= 2 and r.cls in classes),
        key=lambda i: (_stamp_order(network.roads[i]), -i))

    for i in order:
        road = network.roads[i]
        p = road_params(road, classes)
        dd = p.ditch_depth
        widths = getattr(road, "widths", None)
        if widths is not None and len(widths) != len(road.points):
            widths = None
        w_max = float(np.max(widths)) if widths is not None else p.width
        hw = w_max / 2.0
        edge = max(hw + p.shoulder, hw + FLAT_PIXELS * px)
        reach = edge + earthworks.max_width

        pts = world_to_pixel(road.points, size, n)
        hts = np.asarray(road.heights, dtype=np.float64)
        env = mud_envelope(road) if p.rut_depth > 0 else None
        values = [hts] if env is None else [hts, _arclength(road.points), env]
        crown = camber_factor(road)
        crown_at = None
        if crown is not None:
            crown_at = len(values)
            values.append(crown)
        if widths is not None:
            values.append(np.asarray(widths, np.float64))
        proj = project_pixels(pts, values, reach / px + 1.5, n)
        if proj is None:
            continue
        rows, cols, d_px, j, vals = proj
        flags = abutment_flags(road, px)
        if flags is not None:
            span = flags[j]
            if span.any():
                # Under the deck: spans are extended past where the ground falls away, and a wide
                # road on a side slope has its uphill edge in the ground, so natural terrain rose
                # through the deck near its ends (bumps that wrecked cars). Keep the ground at least
                # UNDER_DECK below the deck across the deck and shoulders, rising beyond that at the
                # cut slope; other roads' surfaces are left alone
                hw_s = (vals[-1][span] / 2.0) if widths is not None else hw
                beyond = np.maximum(d_px[span] * px - (hw_s + p.shoulder + 1.0), 0.0)
                limit = vals[0][span] - UNDER_DECK + earthworks.cut_slope * beyond
                rs, cs = rows[span], cols[span]
                lowered = np.minimum(out[rs, cs], limit).astype(np.float32)
                free = ~surface[rs, cs]
                out[rs[free], cs[free]] = lowered[free]
            keep = ~span
            rows, cols, d_px, j = rows[keep], cols[keep], d_px[keep], j[keep]
            vals = [v[keep] for v in vals]
            if rows.size == 0:
                continue
        best_h = vals[0]
        if widths is not None:
            # Tapers and junction flares: the surface half width and the flat strip follow the road
            hw = vals[-1] / 2.0
            edge = np.maximum(hw + p.shoulder, hw + FLAT_PIXELS * px)

        d = d_px * px
        current = out[rows, cols].astype(np.float64)
        camber = earthworks.camber if crown_at is None else earthworks.camber * vals[crown_at]
        surface_edge = best_h - camber * hw
        e = np.maximum(d - edge, 0.0)

        new_h = np.where(d <= hw, best_h - camber * d, surface_edge)
        slope_h = np.clip(current, surface_edge - earthworks.fill_slope * e,
                          surface_edge + earthworks.cut_slope * e)
        if dd > 0:
            # V-ditch in cut sections: depth dd, side slopes 1:2, starting at the shoulder
            half = 2.0 * dd
            v = dd * np.clip(1.0 - np.abs(e - half) / half, 0.0, 1.0)
            slope_h = np.where(current > surface_edge,
                               np.minimum(slope_h, surface_edge + earthworks.cut_slope * e - v),
                               slope_h)
        new_h = np.where(d > edge, slope_h, new_h)
        if env is not None:
            # Mud sections: ruts, holes and berms in the surface and shoulder
            s_at, e_at = vals[1], vals[2]
            mud = (e_at > 0) & (d <= edge)
            if mud.any():
                last = len(pts) - 1
                jj = j[mud]
                tan = pts[np.minimum(jj + 1, last)] - pts[np.maximum(jj - 1, 0)]
                q = np.column_stack([cols[mud], rows[mud]]).astype(np.float64) - pts[jj]
                side = np.where(tan[:, 0] * q[:, 1] - tan[:, 1] * q[:, 0] >= 0, 1.0, -1.0)
                hw_m = hw[mud] if np.ndim(hw) else hw
                edge_m = edge[mud] if np.ndim(edge) else edge
                new_h[mud] += mud_delta(d[mud], side, s_at[mud], e_at[mud], hw_m, edge_m, p.rut_depth, px,
                                        getattr(road, "mud_seed", 0))

        # Fade back to the current terrain approaching the earthwork limit
        fade = _smoothstep((e - 0.75 * earthworks.max_width) / max(0.25 * earthworks.max_width, 1e-6))
        new_h = new_h * (1.0 - fade) + current * fade
        island = None
        if road.kind == "ring" and road.meta.get("centre") is not None:
            # A roundabout's central island: level, a kerb's height above the ring, not paved
            c = world_to_pixel(np.asarray(road.meta["centre"], np.float64), size, n)
            rad = np.hypot(cols - c[0], rows - c[1]) * px
            island = rad < float(road.meta.get("radius", 0.0)) - p.width / 2.0
            new_h = np.where(island, best_h + ISLAND_KERB, new_h)
        # Earthworks never cut into or bury a road stamped earlier (a road running beside a
        # bigger one); only this road's own surface and shoulder take precedence. The flat strip's
        # extra pixels beyond the shoulder (FLAT_PIXELS) don't either: on a coarse grid they reach
        # metres out and cut away the abutments of a bridge over this road
        paved = surface[rows, cols]
        new_h = np.where(paved & (d > hw + p.shoulder), current, new_h)
        out[rows, cols] = new_h.astype(np.float32)
        surface[rows, cols] |= (d <= edge) if island is None else ((d <= edge) | island)

        cover = np.clip((hw + 0.5 * px - d) / px, 0.0, 1.0)
        if island is not None:
            cover = np.where(island, 0.0, cover)
        if getattr(p, "divided", False) and p.median_width >= WIDE_MEDIAN:
            # A wide median is verge (grass), not paved: the surface mask leaves it out
            inner = p.median_width / 2.0
            if widths is not None:
                inner = inner * np.clip((2.0 * hw - 2.0 * p.carriageway_width) / max(p.median_width, 1e-6),
                                        0.0, 1.0)
            cover = np.minimum(cover, np.clip((d - inner + 0.5 * px) / px, 0.0, 1.0))
        cover = np.rint(cover * 255).astype(np.uint8)
        m = masks[road.cls]
        m[rows, cols] = np.maximum(m[rows, cols], cover)

    return out, masks
