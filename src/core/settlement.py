"""
Settlements: where towns, villages, hamlets, farmsteads and yards go, and their street plans.

A Settlement node (one per settlement *kind*) runs before the Road Networks. It picks sites by
terrain (flat ground over the footprint, a height band, near or away from water, valley floors),
keeps them apart, and places them relative to the settlements of earlier Settlement nodes (villages
a few km from towns, farms near villages: a central-place hierarchy). Each site gets a street plan
(main street through it, side streets T-joined to it) and its ground is relaxed towards a smoothed
surface (`Levelling`), as real towns sit on graded ground.

Road Networks after it adopt the streets and connect the settlements to each other through the
main street's ends (gates); the Buildings node after the roads fills lots along the final streets.

Coordinates: world x/z, pixel column = (x + size/2) / size * (N-1), row likewise from z.
"""
import hashlib
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from scipy import ndimage

from src.core.roads import resample_polyline

SETTLEMENT_TYPES = ["Town", "Village", "Hamlet", "Farmstead", "Industrial Yard", "Roadside Services"]
PATTERNS = ["Grid", "Crossroads", "Linear", "Driveway", "None"]
WATER_OPTIONS = ["Any", "Near Water", "Away from Water"]
CLASSES = ["A", "B", "C"]
STREET_SPACING = 4.0      # m between street samples
WORK_RESOLUTION = 512     # site selection grid (at most)

# Property defaults per Type (property name -> value). Values the user changed are kept when the
# Type changes (only values still equal to the old Type's preset follow the new one).
TYPE_PRESETS = {
    "Town": {"Tree Density %": 10.0, "Count": 2, "Radius": 320.0, "Radius Variation %": 20.0, "Spacing": 2500.0,
             "Near Min": 0.0, "Near Max": 0.0, "Max Slope": 6.0, "Water": "Near Water",
             "Valley Preference": 0.5, "Pattern": "Grid", "Main Street Class": "A",
             "Side Street Class": "C", "Block Size": 75.0, "Side Street Length": 170.0,
             "Levelling": 0.6, "Fields": 0},
    "Village": {"Tree Density %": 20.0, "Count": 4, "Radius": 150.0, "Radius Variation %": 20.0, "Spacing": 1200.0,
                "Near Min": 1200.0, "Near Max": 5000.0, "Max Slope": 9.0, "Water": "Any",
                "Valley Preference": 0.4, "Pattern": "Crossroads", "Main Street Class": "B",
                "Side Street Class": "C", "Block Size": 70.0, "Side Street Length": 120.0,
                "Levelling": 0.5, "Fields": 0},
    "Hamlet": {"Tree Density %": 35.0, "Count": 6, "Radius": 70.0, "Radius Variation %": 20.0, "Spacing": 600.0,
               "Near Min": 600.0, "Near Max": 3000.0, "Max Slope": 12.0, "Water": "Any",
               "Valley Preference": 0.2, "Pattern": "Linear", "Main Street Class": "C",
               "Side Street Class": "C", "Block Size": 60.0, "Side Street Length": 60.0,
               "Levelling": 0.4, "Fields": 0},
    "Farmstead": {"Tree Density %": 25.0, "Count": 8, "Radius": 45.0, "Radius Variation %": 15.0, "Spacing": 450.0,
                  "Near Min": 300.0, "Near Max": 2500.0, "Max Slope": 7.0, "Water": "Any",
                  "Valley Preference": 0.2, "Pattern": "Driveway", "Main Street Class": "C",
                  "Side Street Class": "C", "Block Size": 60.0, "Side Street Length": 60.0,
                  "Levelling": 0.7, "Fields": 3},
    "Industrial Yard": {"Tree Density %": 5.0, "Count": 1, "Radius": 90.0, "Radius Variation %": 10.0, "Spacing": 1500.0,
                        "Near Min": 400.0, "Near Max": 2500.0, "Max Slope": 5.0, "Water": "Any",
                        "Valley Preference": 0.3, "Pattern": "Driveway", "Main Street Class": "B",
                        "Side Street Class": "C", "Block Size": 60.0, "Side Street Length": 60.0,
                        "Levelling": 0.9, "Fields": 0},
    # No sites of its own: configures fuel stations and services along main roads (Buildings node)
    "Roadside Services": {"Tree Density %": 100.0, "Count": 0, "Radius": 40.0, "Radius Variation %": 0.0, "Spacing": 3000.0,
                          "Near Min": 0.0, "Near Max": 0.0, "Max Slope": 6.0, "Water": "Any",
                          "Valley Preference": 0.0, "Pattern": "None", "Main Street Class": "A",
                          "Side Street Class": "C", "Block Size": 60.0, "Side Street Length": 60.0,
                          "Levelling": 0.0, "Fields": 0},
}


@dataclass
class SettlementParams:
    kind: str = "Town"
    seed: int = 1
    count: int = 2
    radius: float = 320.0
    radius_variation: float = 0.2
    spacing: float = 2500.0          # m between sites of this node
    near_min: float = 0.0            # m from the sites of preceding Settlement nodes (0/0 = anywhere)
    near_max: float = 0.0
    max_slope: float = 6.0           # deg, mean over the footprint
    height_min: float = 0.0          # % of the terrain's height range
    height_max: float = 100.0
    water: str = "Any"
    shore_distance: float = 400.0    # m: how far "near water" reaches
    valley: float = 0.5              # 0..1 preference for valley floors
    edge_margin: float = 100.0       # m between the footprint and the map edge
    pattern: str = "Grid"
    main_class: str = "A"
    side_class: str = "C"
    block: float = 75.0              # m between side streets
    side_length: float = 170.0       # m, longest side street
    max_street_grade: float = 0.08
    levelling: float = 0.6
    levelling_scale: float = 40.0    # m (Gaussian sigma of the levelled surface)
    fields: int = 0                  # farm fields per farmstead
    field_size: float = 4.0          # ha


@dataclass
class Street:
    cls: str
    points: np.ndarray               # (N, 2) world x/z; the END joins `join` when set
    join: Optional[int] = None       # index of the street (same settlement) the end joins
    main: bool = False


@dataclass
class Settlement:
    id: str
    kind: str
    center: tuple
    radius: float
    cls: str                         # main street class (the class it is connected with)
    axis: float = 0.0                # main street direction (radians, from +x towards +z)
    streets: list = field(default_factory=list)
    gates: list = field(default_factory=list)    # main street ends where roads come in
    fields: list = field(default_factory=list)   # (4, 2) polygons
    manual: bool = False

    def main_street(self):
        return next((s for s in self.streets if s.main), None)

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "center": [float(v) for v in self.center],
                "radius": float(self.radius), "class": self.cls,
                "streets": [{"class": s.cls, "points": np.round(s.points, 3).tolist(), "join": s.join,
                             "main": s.main} for s in self.streets],
                "gates": [[float(g[0]), float(g[1])] for g in self.gates],
                "fields": [np.round(f, 3).tolist() for f in self.fields]}


def settlements_signature(settlements):
    """Short digest of sites and streets, for cache keys."""
    h = hashlib.sha1()
    for s in settlements:
        h.update(f"{s.id}|{s.kind}|{s.cls}|{s.radius:.3f}|{s.center[0]:.3f}|{s.center[1]:.3f}".encode())
        for st in s.streets:
            h.update(f"{st.cls}{st.join}{st.main}".encode())
            h.update(np.ascontiguousarray(np.round(st.points, 3)).tobytes())
    return h.hexdigest()[:16]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _resize(grid, n):
    grid = np.asarray(grid, np.float32)
    if grid.shape[0] == n:
        return grid
    return ndimage.zoom(grid, n / grid.shape[0], order=1, mode="nearest", grid_mode=False)[:n, :n]


def _world_grid(n, size):
    c = np.linspace(-size / 2.0, size / 2.0, n)
    return np.meshgrid(c, c)        # (x per column, z per row)


def heights_at(hm, size, xz):
    hm = np.asarray(hm)
    n = hm.shape[0]
    xz = np.asarray(xz, np.float64).reshape(-1, 2)
    col = (xz[:, 0] + size / 2.0) / size * (n - 1)
    row = (xz[:, 1] + size / 2.0) / size * (n - 1)
    return ndimage.map_coordinates(hm, [row, col], order=1, mode="nearest")


def max_grade(hm, size, pts, step=8.0):
    """Steepest grade along a polyline, sampled every `step` m."""
    pts = resample_polyline(np.asarray(pts, np.float64), step)
    if len(pts) < 2:
        return 0.0
    h = heights_at(hm, size, pts)
    d = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    return float(np.max(np.abs(np.diff(h)) / np.maximum(d, 1e-6)))


def mean_grade(hm, size, pts, step=8.0):
    """Mean grade along a polyline (fields and pastures follow the lie of the land)."""
    pts = resample_polyline(np.asarray(pts, np.float64), step)
    if len(pts) < 2:
        return 0.0
    h = heights_at(hm, size, pts)
    d = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    return float(np.sum(np.abs(np.diff(h))) / max(np.sum(d), 1e-6))


def fields_field(settlements, n, size):
    """1 inside the settlements' fields, 0 outside; n x n float32."""
    from PIL import Image, ImageDraw
    img = Image.new("L", (n, n), 0)
    draw = ImageDraw.Draw(img)
    for s in settlements:
        for f in s.fields:
            px = (np.asarray(f) + size / 2.0) / size * (n - 1)
            draw.polygon([tuple(map(float, q)) for q in px], fill=255)
    return np.asarray(img, np.float32) / 255.0


def vegetation_field(settlement_nodes, n, size):
    """Foliage density factor n x n (None without settlements): each node's `Tree Density %` inside its
    footprints (soft edge), 0 on farm fields."""
    out = None
    for e in settlement_nodes:
        sites = list(getattr(e, "settlements", []) or [])
        if not sites:
            continue
        dens = float(e.get_property("Tree Density %")) / 100.0
        # A clearing a little wider than the footprint (gardens, yards), fading into the woods
        inside = ndimage.gaussian_filter(footprint_field(sites, n, size, scale=1.3), max(20.0 / (size / (n - 1)), 0.5))
        f = 1.0 - (1.0 - dens) * np.clip(inside, 0.0, 1.0)
        fields = fields_field(sites, n, size)
        f = f * (1.0 - fields)
        out = f if out is None else out * f
    return None if out is None else out.astype(np.float32)


def footprint_field(settlements, n, size, scale=1.0):
    """1 inside the settlements' footprints (radius x scale), 0 outside; n x n float32."""
    out = np.zeros((n, n), np.float32)
    if not settlements:
        return out
    cell = size / (n - 1)
    for s in settlements:
        r = s.radius * scale
        cx = (s.center[0] + size / 2.0) / cell
        cz = (s.center[1] + size / 2.0) / cell
        rp = r / cell + 1
        c0, c1 = max(int(cx - rp), 0), min(int(cx + rp) + 2, n)
        r0, r1 = max(int(cz - rp), 0), min(int(cz + rp) + 2, n)
        if c1 <= c0 or r1 <= r0:
            continue
        cc, rr = np.meshgrid(np.arange(c0, c1), np.arange(r0, r1))
        d = np.hypot(cc - cx, rr - cz) * cell
        out[r0:r1, c0:c1] = np.maximum(out[r0:r1, c0:c1], (d <= r).astype(np.float32))
    return out


# ---------------------------------------------------------------------------
# Site selection
# ---------------------------------------------------------------------------

def site_suitability(hm, size, p, mask=None, wet=None, keep_out=None):
    """Suitability in [0, 1] of each cell as the centre of a settlement of radius p.radius."""
    hm = np.asarray(hm, np.float64)
    n = hm.shape[0]
    cell = size / (n - 1)
    r_px = max(p.radius / cell, 1.0)
    gz, gx = np.gradient(hm, cell)
    slope = np.degrees(np.arctan(np.hypot(gx, gz)))
    mean_slope = ndimage.gaussian_filter(slope, max(r_px * 0.5, 0.7))
    ms = max(p.max_slope, 0.1)
    score = np.exp(-(mean_slope / ms) ** 2) * (mean_slope <= 1.5 * ms)
    # Height band (% of the range)
    lo, hi = float(hm.min()), float(hm.max())
    hn = (hm - lo) / max(hi - lo, 1e-6) * 100.0
    if p.height_min > 0:
        score *= _smoothstep(p.height_min - 3.0, p.height_min + 3.0, hn)
    if p.height_max < 100:
        score *= 1.0 - _smoothstep(p.height_max - 3.0, p.height_max + 3.0, hn)
    # Valley floors: below the surrounding ~1 km
    if p.valley > 0:
        rel = hm - ndimage.gaussian_filter(hm, max(500.0 / cell, 2.0))
        s = float(np.std(rel)) + 1e-6
        valley = np.clip(0.5 - rel / (3.0 * s), 0.0, 1.0)
        score *= (1.0 - p.valley) + p.valley * valley
    # Water: the footprint stays dry; optionally close to (or away from) water
    if wet is not None and np.any(wet):
        w = _resize(wet.astype(np.float32), n) > 0.5
        d = ndimage.distance_transform_edt(~w) * cell
        score *= d > p.radius * 1.05 + cell
        if p.water == "Near Water":
            score *= np.exp(-np.maximum(d - p.radius, 0.0) / max(p.shore_distance, 1.0))
        elif p.water == "Away from Water":
            score *= 1.0 - np.exp(-d / max(p.shore_distance, 1.0))
    elif p.water == "Near Water":
        pass   # no water anywhere: suitability only
    # Parent mask (all of the footprint inside) and Keep Out (none of it)
    if mask is not None:
        m = ndimage.gaussian_filter(_resize(mask, n).astype(np.float64), r_px * 0.5)
        score *= _smoothstep(0.85, 0.97, m) * (_resize(mask, n) > 0.5)
    if keep_out is not None:
        k = _resize(keep_out, n) > 0.5
        if k.any():
            d = ndimage.distance_transform_edt(~k) * cell
            score *= d > p.radius + cell
    # Map edge
    x, z = _world_grid(n, size)
    reach = size / 2.0 - p.radius - p.edge_margin
    score *= (np.abs(x) <= reach) & (np.abs(z) <= reach)
    return np.clip(score, 0.0, 1.0).astype(np.float32)


def pick_sites(score, size, p, rng, fixed=(), others=()):
    """
    Site centres [(x, z)] for one node: weighted random picks (score^2), at least `spacing` apart and
    clear of `fixed` (manual sites of this node, already included by the caller) and `others`
    ([(centre, radius)] of preceding Settlement nodes), within near_min..near_max of the nearest other
    (when near_max > 0 and there are others).
    """
    n = score.shape[0]
    cell = size / (n - 1)
    x, z = _world_grid(n, size)
    w = np.asarray(score, np.float64) ** 2
    gap = max(0.25 * p.spacing, 40.0)
    if others:
        dmin = np.full((n, n), np.inf)
        for (cx, cz), r in others:
            d = np.hypot(x - cx, z - cz)
            w *= d >= r + p.radius + gap
            dmin = np.minimum(dmin, d)
        if p.near_max > 0:
            w *= (dmin >= p.near_min) & (dmin <= p.near_max)
    for cx, cz in fixed:
        w *= np.hypot(x - cx, z - cz) >= max(p.spacing, 2 * p.radius + gap)
    out = []
    flat = w.ravel()
    while len(out) + len(fixed) < p.count:
        total = flat.sum()
        if not np.isfinite(total) or total <= 0:
            break
        # Pick among the best cells first (deterministic per seed), with some randomness
        k = int(rng.choice(flat.size, p=flat / total))
        cz, cx = divmod(k, n)
        pos = (float(x[cz, cx]), float(z[cz, cx]))
        out.append(pos)
        reach = max(p.spacing, 2 * p.radius + gap)
        d = np.hypot(x - pos[0], z - pos[1])
        flat[(d < reach).ravel()] = 0.0
    return out


# ---------------------------------------------------------------------------
# Street plans
# ---------------------------------------------------------------------------

def _line(c, u, a, b, step=STREET_SPACING):
    """Points c + u*t for t from a to b."""
    k = max(int(np.ceil(abs(b - a) / step)), 1) + 1
    t = np.linspace(a, b, k)
    return np.asarray(c)[None] + t[:, None] * np.asarray(u)[None]


# m of straight main street a road class needs beyond the footprint to turn into it (~ its corner radius)
GATE_STRAIGHT = {"A": 110.0, "B": 60.0, "C": 20.0}


def gate_approach(radius, cls="C"):
    """m of main street beyond the footprint edge, up to the gate."""
    return max(float(np.clip(0.2 * radius, 15.0, 50.0)), GATE_STRAIGHT.get(cls, 20.0))


def _class_or(cls, fallback):
    return cls if cls in CLASSES else fallback


def best_axis(hm, size, center, radius, p, toward=None, full_circle=False):
    """Main street direction: within the grade limit, along the line to `toward` (the nearest other
    settlement) where possible."""
    best, best_cost = 0.0, np.inf
    angles = np.radians(np.arange(0.0, 360.0 if full_circle else 180.0, 7.5))
    c = np.asarray(center, np.float64)
    dir_to = None
    if toward is not None:
        v = np.asarray(toward, np.float64) - c
        if np.hypot(*v) > 1e-6:
            dir_to = np.arctan2(v[1], v[0])
    for a in angles:
        u = np.array([np.cos(a), np.sin(a)])
        pts = _line(c, u, 0.0 if full_circle else -radius, radius, 8.0)
        g = max_grade(hm, size, pts) / max(p.max_street_grade, 1e-3)
        cost = g * g + (8.0 * (g - 1.0) if g > 1.0 else 0.0)
        if dir_to is not None:
            align = np.cos(a - dir_to)
            cost += 0.8 * (1.0 - (align if full_circle else abs(align)))
        if cost < best_cost:
            best, best_cost = float(a), cost
    return best


def plan_streets(hm, size, center, radius, p, rng, toward=None):
    """(streets, gates, axis) for one site."""
    c = np.asarray(center, np.float64)
    main_cls = _class_or(p.main_class, "C")
    side_cls = _class_or(p.side_class, "C")
    if p.pattern == "None":
        return [], [], 0.0
    # Gates sit a little outside the footprint, so the road coming in turns into the street out there
    reach = radius + gate_approach(radius, main_cls)
    if p.pattern == "Driveway":
        a = best_axis(hm, size, c, radius, p, toward, full_circle=True)
        u = np.array([np.cos(a), np.sin(a)])
        pts = _line(c, u, 0.0, reach)           # yard (dead end) -> gate beyond the footprint edge
        return [Street(main_cls, pts, None, True)], [tuple(pts[-1])], a
    a = best_axis(hm, size, c, radius, p, toward)
    u = np.array([np.cos(a), np.sin(a)])
    v = np.array([-u[1], u[0]])
    main = _line(c, u, -reach, reach)
    if p.pattern == "Linear":
        # A gentle bend so street villages don't look ruled
        bow = rng.uniform(-0.08, 0.08) * radius
        t = np.linspace(-1.0, 1.0, len(main))
        main = main + np.outer(bow * (1.0 - t * t), v)
    streets = [Street(main_cls, main, None, True)]
    gates = [tuple(main[0]), tuple(main[-1])]
    if p.pattern == "Crossroads":
        offsets = [0.0]
    elif p.pattern == "Grid":
        k = int((radius - 0.5 * p.block) // max(p.block, 10.0))
        offsets = [i * p.block for i in range(-k, k + 1)]
    else:
        offsets = []
    for s in offsets:
        base = c + u * s
        half_chord = np.sqrt(max(radius * radius - s * s, 0.0))
        for side in (1.0, -1.0):
            length = half_chord if p.pattern == "Crossroads" else min(p.side_length, half_chord - 15.0)
            length = min(length, half_chord)
            while length >= 40.0:
                pts = _line(base, v * side, length, 0.0)          # far end (dead end) -> main street
                if max_grade(hm, size, pts) <= p.max_street_grade * 1.3:
                    streets.append(Street(side_cls, pts, 0, False))
                    break
                length *= 0.65
    return streets, gates, a


def quads_overlap(a, b):
    """Separating-axis test for two convex polygons ((k, 2) arrays)."""
    for poly in (a, b):
        edges = np.roll(poly, -1, axis=0) - poly
        for e in edges:
            axis = np.array([-e[1], e[0]])
            pa, pb = a @ axis, b @ axis
            if pa.max() < pb.min() or pb.max() < pa.min():
                return False
    return True


def _circle_hits_quad(centre, r, poly):
    """True if a circle overlaps a convex polygon."""
    c = np.asarray(centre, np.float64)
    a, b = poly, np.roll(poly, -1, axis=0)
    ab = b - a
    side = ab[:, 0] * (c[1] - a[:, 1]) - ab[:, 1] * (c[0] - a[:, 0])
    if (side >= 0).all() or (side <= 0).all():
        return True
    t = np.clip(np.einsum("ij,ij->i", c - a, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-9), 0, 1)
    d = np.hypot(*(a + ab * t[:, None] - c).T)
    return bool(d.min() < r)


def plan_fields(hm, size, settlement, p, rng, wet=None, taken=(), sites=()):
    """sites: [(centre, radius)] of every settlement (fields stay out of their footprints)."""
    """Rectangular fields around a farmstead's yard, away from its driveway: [(4, 2) polygons]."""
    if p.fields <= 0:
        return []
    area = p.field_size * 10000.0
    long_side = np.sqrt(area * 1.6)
    short_side = area / long_side
    c = np.asarray(settlement.center, np.float64)
    out = []
    polys = list(taken)
    start = rng.uniform(0, 2 * np.pi)
    for i in range(12):
        if len(out) >= p.fields:
            break
        ang = start + ((i * 5) % 12) * (2 * np.pi / 12)        # spread around the yard
        if abs(np.angle(np.exp(1j * (ang - settlement.axis)))) < np.radians(35):
            continue                                       # keep the driveway clear
        u = np.array([np.cos(ang), np.sin(ang)])
        v = np.array([-u[1], u[0]])
        centre = c + u * (settlement.radius + 0.5 * long_side + 8.0)
        poly = np.array([centre + u * dl + v * dw for dl, dw in
                         ((-long_side / 2, -short_side / 2), (long_side / 2, -short_side / 2),
                          (long_side / 2, short_side / 2), (-long_side / 2, short_side / 2))])
        if np.abs(poly).max() > size / 2.0 - 10.0:
            continue
        pts = np.vstack([poly, centre[None]])
        if mean_grade(hm, size, poly[[0, 2]]) > 0.15 or mean_grade(hm, size, poly[[1, 3]]) > 0.15:
            continue
        if wet is not None and np.any(wet):
            n = wet.shape[0]
            cr = ((pts + size / 2.0) / size * (n - 1)).astype(int).clip(0, n - 1)
            if wet[cr[:, 1], cr[:, 0]].any():
                continue
        grown = centre + (poly - centre) * (1.0 + 12.0 / short_side)        # a hedge's width apart
        if any(quads_overlap(grown, q) for q in polys):
            continue
        if any(_circle_hits_quad(sc, sr + 5.0, poly) for sc, sr in sites):
            continue
        out.append(poly)
        polys.append(poly)
    return out


# ---------------------------------------------------------------------------
# Levelling
# ---------------------------------------------------------------------------

def level_terrain(hm, size, settlements, strength, scale):
    """Relax the ground inside each footprint towards a Gaussian-smoothed surface (in place on a copy)."""
    out = np.array(hm, dtype=np.float32, copy=True)
    if strength <= 0 or not settlements:
        return out
    n = out.shape[0]
    cell = size / (n - 1)
    sigma = max(scale / cell, 0.5)
    for s in settlements:
        r = s.radius * 1.2
        pad = r / cell + 3.0 * sigma + 2
        cx = (s.center[0] + size / 2.0) / cell
        cz = (s.center[1] + size / 2.0) / cell
        c0, c1 = max(int(cx - pad), 0), min(int(cx + pad) + 1, n)
        r0, r1 = max(int(cz - pad), 0), min(int(cz + pad) + 1, n)
        if c1 - c0 < 2 or r1 - r0 < 2:
            continue
        crop = out[r0:r1, c0:c1].astype(np.float64)
        smooth = ndimage.gaussian_filter(crop, sigma, mode="nearest")
        cc, rr = np.meshgrid(np.arange(c0, c1), np.arange(r0, r1))
        d = np.hypot(cc - cx, rr - cz) * cell
        w = strength * (1.0 - _smoothstep(s.radius * 0.9, s.radius * 1.2, d))
        out[r0:r1, c0:c1] = (crop + w * (smooth - crop)).astype(np.float32)
    return out


# ---------------------------------------------------------------------------
# Everything for one node
# ---------------------------------------------------------------------------

def plan_settlements(hm, size, p, node_id="s", mask=None, wet=None, keep_out=None, others=(),
                     manual_sites=(), cancel=None):
    """
    (settlements, levelled heightmap) for one Settlement node.
    others: Settlement records of preceding nodes (hierarchy, spacing, street orientation).
    manual_sites: [{"pos": [x, z], "radius": r (optional)}] placed first.
    """
    hm = np.asarray(hm, np.float32)
    size = float(size)
    if p.pattern == "None" or (p.count <= 0 and not manual_sites):
        return [], hm
    rng = np.random.RandomState((int(p.seed) * 9973 + 17) % (2 ** 31))
    work = _resize(hm, min(hm.shape[0], WORK_RESOLUTION))
    score = site_suitability(work, size, p, mask=mask, wet=wet, keep_out=keep_out)
    fixed = [tuple(map(float, m["pos"])) for m in manual_sites]
    other_sites = [(tuple(o.center), o.radius) for o in others]
    centres = [(c, True) for c in fixed] + [(c, False) for c in
                                            pick_sites(score, size, p, rng, fixed, other_sites)]
    out = []
    for k, (c, manual) in enumerate(centres):
        if cancel is not None:
            cancel()
        radius = p.radius * (1.0 + p.radius_variation * rng.uniform(-1.0, 1.0))
        if manual and k < len(manual_sites) and manual_sites[k].get("radius"):
            radius = float(manual_sites[k]["radius"])
        # Main street towards the nearest other settlement (of earlier nodes, or this one's)
        peers = [o.center for o in others] + [q for q, _m in centres if q != c]
        toward = min(peers, key=lambda q: np.hypot(q[0] - c[0], q[1] - c[1])) if peers else None
        s = Settlement(id=f"{node_id}:{k}", kind=p.kind, center=(float(c[0]), float(c[1])),
                       radius=float(radius), cls=_class_or(p.main_class, "C"), manual=manual)
        s.streets, s.gates, s.axis = plan_streets(hm, size, c, radius, p, rng, toward)
        out.append(s)
    levelled = level_terrain(hm, size, out, p.levelling, p.levelling_scale)
    taken = [f for o in others for f in o.fields]
    sites = [(o.center, o.radius) for o in list(others) + out]
    for s in out:
        s.fields = plan_fields(levelled, size, s, p, rng, wet=None if wet is None else _resize(
            wet.astype(np.float32), levelled.shape[0]) > 0.5, taken=taken, sites=sites)
        taken += s.fields
    return out, levelled
