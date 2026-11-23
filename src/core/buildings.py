"""
Buildings: lots along the final streets of preceding settlements, fuel stations and services on the main
roads, graded pads.

The Buildings node runs after the Road Networks, so lots face the carved roads as they are. Per
settlement, each road inside its footprint is walked on both sides: at every position a lot template is
drawn for the zone (core / houses / edge by distance from the centre, Settlement node's lot slots), its
footprint set back from the road edge, facing the road. A lot is rejected if it touches a road (surface +
shoulder), another lot, water, a Keep Out mask, leaves the footprint, sits by a junction or a bridge, or
needs more than `max_pad` m of cut or fill. Farmsteads put their yard template at the driveway's end;
Roadside Services nodes put fuel stations and services just outside town gates and every `spacing` m
along A roads.

Pads are flat at the road edge height of their frontage (clamped to the ground), with earthwork slopes
around them like road carving; road surfaces and shoulders are never touched. Driveways (export-only
DecalRoads) run from each lot's driveway positions to the road edge.

World x/z; a lot's frame: x right, y towards the road, origin at its pad centre. Yaw is the BeamNG one
(local x axis at angle yaw from +x towards +z / BeamNG +y).
"""
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from src.core.roads import road_params

ZONES = ("core", "house", "edge")
ROAD_CLEAR = 1.0          # m between a lot (pad margin included) and a road's shoulder


@dataclass
class LotConfig:
    """Lot settings of one Settlement node (its `Lots` group)."""
    kind: str = "Town"
    slots: dict = field(default_factory=dict)   # role -> [(ref, weight)]
    core_radius: float = 0.35                   # fraction of the radius
    edge_radius: float = 0.8
    fill: float = 0.85
    setback: float = 3.0
    gap: float = 3.0
    yaw_offset: float = 0.0                     # deg, for plain shapes / prefabs
    fuel_count: int = 0                         # fuel stations per settlement
    gate_distance: float = 150.0                # Roadside Services: from a town gate (m)
    spacing: float = 5000.0                     # Roadside Services: along A roads (m)

    def signature(self):
        return (self.kind, tuple(sorted((k, tuple(v)) for k, v in self.slots.items())), self.core_radius,
                self.edge_radius, self.fill, self.setback, self.gap, self.yaw_offset, self.fuel_count,
                self.gate_distance, self.spacing)


@dataclass
class BuildingParams:
    seed: int = 1
    max_pad: float = 3.0            # m of cut or fill a pad may need
    fill_slope: float = 0.5
    cut_slope: float = 1.0
    junction_gap: float = 12.0      # m between a lot's frontage and a junction
    driveway_width: float = 3.5


def parse_weighted(text):
    """'a, b*3, c' -> [('a', 1.0), ('b', 3.0), ('c', 1.0)]."""
    out = []
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        w = 1.0
        if "*" in part:
            name, _, ws = part.rpartition("*")
            try:
                w = float(ws)
                part = name.strip()
            except ValueError:
                pass
        if part and w > 0:
            out.append((part, w))
    return out


@dataclass
class Lot:
    template: str                 # the slot value: template name, prefab or shape path
    origin: np.ndarray            # (2,) world x/z
    yaw: float
    z: float                      # pad height
    footprint: tuple              # (x0, y0, x1, y1) lot frame
    margin: float
    settlement: str = ""
    zone: str = ""
    driveways: list = field(default_factory=list)   # [(points (k, 2), width, material)]
    yaw_offset: float = 0.0       # deg, the slot's turn for plain shapes / prefabs
    terrain_material: str = ""    # painted on the pad (export)
    scale: float = 1.0            # uniform scale of the whole lot (Props); footprint is already scaled
    z_offset: float = 0.0         # m, objects raised above the pad (Props)

    def corners(self, grow=0.0):
        x0, y0, x1, y1 = self.footprint
        c = np.array([[x0 - grow, y0 - grow], [x1 + grow, y0 - grow], [x1 + grow, y1 + grow],
                      [x0 - grow, y1 + grow]])
        return self.origin + c @ _rot(self.yaw).T


@dataclass
class LotSet:
    lots: list = field(default_factory=list)

    def __len__(self):
        return len(self.lots)

    def footprint_field(self, n, size, grow=None):
        """1 on every lot's pad (margin included, + grow m; default 1 m + a cell, so bilinear samples of it
        are 1 over the whole pad), n x n float32."""
        if grow is None:
            grow = 1.0 + float(size) / (n - 1)
        from PIL import Image, ImageDraw
        img = Image.new("L", (n, n), 0)
        d = ImageDraw.Draw(img)
        for lot in self.lots:
            px = (lot.corners(lot.margin + grow) + size / 2.0) / size * (n - 1)
            d.polygon([tuple(map(float, q)) for q in px], fill=255)
        return np.asarray(img, np.float32) / 255.0

    def to_dict(self):
        return [{"template": l.template, "origin": [float(v) for v in l.origin], "yaw": float(l.yaw),
                 "z": float(l.z), "footprint": [float(v) for v in l.footprint], "margin": float(l.margin),
                 "settlement": l.settlement, "zone": l.zone, "yaw_offset": float(l.yaw_offset),
                 "terrain_material": l.terrain_material, "scale": float(l.scale), "z_offset": float(l.z_offset),
                 "driveways": [{"points": np.round(p, 3).tolist(), "width": float(w), "material": m}
                               for p, w, m in l.driveways]} for l in self.lots]

    @classmethod
    def from_dict(cls, rows):
        lots = []
        for r in rows or []:
            lots.append(Lot(r["template"], np.asarray(r["origin"], np.float64), float(r["yaw"]), float(r["z"]),
                            tuple(r["footprint"]), float(r.get("margin", 2.0)), r.get("settlement", ""),
                            r.get("zone", ""), [(np.asarray(d["points"], np.float64), float(d["width"]),
                                                 d.get("material", "")) for d in r.get("driveways", [])],
                            float(r.get("yaw_offset", 0.0)), r.get("terrain_material", ""),
                            float(r.get("scale", 1.0)), float(r.get("z_offset", 0.0))))
        return cls(lots)


def _rot(yaw):
    c, s = np.cos(yaw), np.sin(yaw)
    return np.array([[c, -s], [s, c]])


def facing_yaw(v):
    """Yaw that turns a lot's +y (front) towards world direction v (x, z)."""
    return float(np.arctan2(-v[0], v[1]))


# ---------------------------------------------------------------------------
# Roads as frontage
# ---------------------------------------------------------------------------

class _Road:
    def __init__(self, road, params, px=0.0):
        self.road = road
        self.cls = road.cls
        self.pts = np.asarray(road.points, np.float64)
        self.h = np.asarray(road.heights, np.float64) if road.heights is not None else np.zeros(len(self.pts))
        seg = np.linalg.norm(np.diff(self.pts, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(seg)])
        t = np.gradient(self.pts, axis=0)
        self.t = t / np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        self.n = np.column_stack([-self.t[:, 1], self.t[:, 0]])      # left normal
        self.hw = params.width / 2.0
        # Surface + shoulder, or as far as the road's surface pixels reach on a coarse grid
        self.edge = max(self.hw + params.shoulder, self.hw + 0.75 * px)
        self.bridge = np.zeros(len(self.pts), bool)
        for a, b in getattr(road, "bridges", []) or []:
            self.bridge[a:b + 1] = True

    @property
    def length(self):
        return float(self.s[-1])

    def at(self, s):
        """(point, tangent, left normal, height, index) at arc length s."""
        s = float(np.clip(s, 0.0, self.s[-1]))
        i = int(np.clip(np.searchsorted(self.s, s) - 1, 0, len(self.pts) - 2))
        f = (s - self.s[i]) / max(self.s[i + 1] - self.s[i], 1e-9)
        p = self.pts[i] * (1 - f) + self.pts[i + 1] * f
        t = self.t[i] * (1 - f) + self.t[i + 1] * f
        t /= max(np.hypot(*t), 1e-12)
        h = self.h[i] * (1 - f) + self.h[i + 1] * f
        return p, t, np.array([-t[1], t[0]]), float(h), i

    def bridged(self, s0, s1, pad=10.0):
        a = np.searchsorted(self.s, s0 - pad)
        b = np.searchsorted(self.s, s1 + pad)
        return bool(self.bridge[max(a - 1, 0):min(b + 1, len(self.bridge))].any())

    def turn(self, s, half=30.0):
        """Heading change (rad) over s +- half."""
        _p0, t0, *_ = self.at(s - half)
        _p1, t1, *_ = self.at(s + half)
        return float(np.arccos(np.clip(t0 @ t1, -1.0, 1.0)))


def _junction_points(network):
    pts = []
    for r in network.roads:
        if r.join_road is not None and len(r.points):
            pts.append(np.asarray(r.points[-1], np.float64))
    return pts


# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------

class _Planner:
    def __init__(self, hm, size, params, road_entities, wet=None, keep_out=None, catalog=None, masks=None):
        self.hm = np.asarray(hm, np.float32)
        self.n = self.hm.shape[0]
        self.size = float(size)
        self.px = self.size / (self.n - 1)
        self.p = params
        self.catalog = catalog
        self.roads = []
        junctions = []
        any_road = np.zeros((self.n, self.n), bool)
        shoulder = 0.0
        for k, ent in enumerate(road_entities):
            net = getattr(ent, "network", None)
            if net is None:
                continue
            classes = ent.class_params()
            for r in net.roads:
                if r.heights is None or len(r.points) < 2:
                    continue
                rp = road_params(r, classes)
                self.roads.append(_Road(r, rp, self.px))
                shoulder = max(shoulder, rp.shoulder)
            junctions += _junction_points(net)
            own = masks[k] if masks is not None and k < len(masks) else getattr(ent, "road_masks", None)
            for m in (own or {}).values():
                if m is not None and m.shape[0] == self.n:
                    any_road |= m > 0
        # Road surface pixels: never built on, never graded (lots keep their distance from the road edge in
        # metres through their setback; a pixel dilation would be ~6 m at 512 px per 3 km)
        self.protected = any_road
        self.junctions = cKDTree(np.array(junctions)) if junctions else None
        self.occupied = np.zeros((self.n, self.n), bool)
        self.placed = []
        self.blocked = np.zeros((self.n, self.n), bool)
        if wet is not None:
            self.blocked |= _resize_bool(wet, self.n)
        if keep_out is not None:
            self.blocked |= _resize_bool(keep_out > 0.5, self.n)
        self._templates = {}

    # -- templates ---------------------------------------------------------------------------
    def template(self, ref, yaw_offset=0.0):
        key = (ref, yaw_offset)
        if key not in self._templates:
            from src.settlements.lots import resolve_lot, footprint
            t = resolve_lot(ref, self.catalog, yaw_offset)
            self._templates[key] = None if t is None else (t, footprint(t, self.catalog))
        return self._templates[key]

    # -- rasterising -------------------------------------------------------------------------
    def _pixels(self, origin, yaw, rect, grow):
        """(rows, cols, lot-frame x, y) of pixels inside the lot rectangle grown by `grow` m."""
        x0, y0, x1, y1 = rect
        c = np.array([[x0 - grow, y0 - grow], [x1 + grow, y0 - grow], [x1 + grow, y1 + grow],
                      [x0 - grow, y1 + grow]]) @ _rot(yaw).T + origin
        lo = np.floor((c.min(0) + self.size / 2) / self.px).astype(int)
        hi = np.ceil((c.max(0) + self.size / 2) / self.px).astype(int)
        lo = np.clip(lo, 0, self.n - 1)
        hi = np.clip(hi, 0, self.n - 1)
        if (hi < lo).any():
            return None
        cols, rows = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1))
        wx = cols * self.px - self.size / 2 - origin[0]
        wz = rows * self.px - self.size / 2 - origin[1]
        cs, sn = np.cos(yaw), np.sin(yaw)
        lx = wx * cs + wz * sn
        ly = -wx * sn + wz * cs
        inside = (lx >= x0 - grow) & (lx <= x1 + grow) & (ly >= y0 - grow) & (ly <= y1 + grow)
        return rows[inside], cols[inside], lx[inside], ly[inside]

    def try_lot(self, ref, origin, yaw, road_h, settlement="", zone="", yaw_offset=0.0, within=None,
                front=None):
        """Place a lot if it fits; returns the Lot or None. within: (centre, radius) it must stay in.
        front: (road, s, side) the lot faces (for driveways)."""
        tt = self.template(ref, yaw_offset)
        if tt is None:
            return None
        t, rect = tt
        pix = self._pixels(origin, yaw, rect, t.pad_margin)
        if pix is None or pix[0].size == 0:
            return None
        rows, cols, _lx, _ly = pix
        if rows.min() <= 0 or cols.min() <= 0 or rows.max() >= self.n - 1 or cols.max() >= self.n - 1:
            return None
        if self.protected[rows, cols].any() or self.occupied[rows, cols].any() or self.blocked[rows, cols].any():
            return None
        probe = Lot(ref, np.asarray(origin, np.float64), float(yaw), 0.0, rect, t.pad_margin)
        if within is not None:
            c, r = within
            if np.max(np.hypot(*(probe.corners() - np.asarray(c)).T)) > r:
                return None
        # Exact checks (pixels are coarse): other lots' pads and every road's surface and shoulder
        if self._hits_lots(probe) or self._hits_roads(probe):
            return None
        ground = self.hm[rows, cols]
        med = float(np.median(ground))
        z = float(np.clip(road_h + 0.1, med - self.p.max_pad, med + self.p.max_pad))
        if float(np.max(np.abs(ground - z))) > 1.6 * self.p.max_pad:
            return None
        lot = Lot(ref, np.asarray(origin, np.float64), float(yaw), z, rect, t.pad_margin, settlement, zone,
                  yaw_offset=float(yaw_offset), terrain_material=t.terrain_material)
        if front is not None:
            lot.driveways = self._driveways(t, lot, *front)
        self.occupied[rows, cols] = True
        self.placed.append(lot)
        return lot

    def _hits_lots(self, lot):
        reach = np.hypot(lot.footprint[2] - lot.footprint[0], lot.footprint[3] - lot.footprint[1]) + 60.0
        mine = lot.corners(lot.margin * 0.5)
        for other in self.placed:
            if np.hypot(*(other.origin - lot.origin)) < reach and \
                    _convex_overlap(mine, other.corners(other.margin * 0.5)):
                return True
        return False

    def _hits_roads(self, lot):
        """True if a road's surface + shoulder comes within the lot's pad margin."""
        x0, y0, x1, y1 = lot.footprint
        m = lot.margin
        c, s = np.cos(lot.yaw), np.sin(lot.yaw)
        radius = np.hypot(x1 - x0, y1 - y0) / 2 + m + 20.0
        centre = lot.origin + _rot(lot.yaw) @ np.array([(x0 + x1) / 2, (y0 + y1) / 2])
        for road in self.roads:
            near = np.hypot(*(road.pts - centre).T) < radius + road.edge
            if not near.any():
                continue
            d = road.pts[near] - lot.origin
            lx = d[:, 0] * c + d[:, 1] * s
            ly = -d[:, 0] * s + d[:, 1] * c
            dx = np.maximum(np.maximum(x0 - m - lx, lx - x1 - m), 0.0)
            dy = np.maximum(np.maximum(y0 - m - ly, ly - y1 - m), 0.0)
            if np.min(np.hypot(dx, dy)) < road.edge:
                return True
        return False

    def _driveways(self, t, lot, road, s, side):
        x0, y0, x1, y1 = lot.footprint
        out = []
        for d in t.driveways:
            w = float(d.get("width", self.p.driveway_width))
            x = d.get("x", 0.0)
            if x == "right":
                x = x1 - w / 2 - 1.0
            elif x == "left":
                x = x0 + w / 2 + 1.0
            x = float(x)
            R = _rot(lot.yaw)
            start = lot.origin + R @ np.array([x, y1 - min(5.0, 0.4 * (y1 - y0))])
            gate = lot.origin + R @ np.array([x, y1])
            # Straight on to the road surface edge
            v = R @ np.array([0.0, 1.0])
            p, _t, n, _h, _i = road.at(s)
            dist = float((gate - p) @ (n * side))
            end = gate + v * max(dist - road.hw + 0.3, 0.5)
            out.append((np.array([start, gate, end]), w, str(d.get("material", ""))))
        return out

    # -- frontage ----------------------------------------------------------------------------
    def frontage(self, road, side, s0, s1, choose, settlement="", within=None, setback=3.0, gap=3.0,
                 fill=1.0, rng=None, yaw_offset=0.0, max_lots=None):
        """Walk one side of `road` from s0 to s1 placing lots; choose(point) -> (ref, zone) or None."""
        lots = []
        s = s0 + gap
        while s < s1 - 5.0:
            if max_lots is not None and len(lots) >= max_lots:
                break
            p, _t, _n, _h, _i = road.at(s)
            pick = choose(p)
            if pick is None:
                s += 8.0
                continue
            ref, zone = pick
            tt = self.template(ref, yaw_offset)
            if tt is None:
                s += 8.0
                continue
            _t_, (x0, y0, x1, y1) = tt
            w = x1 - x0
            mid = s + w / 2.0
            if mid + w / 2.0 > s1 or road.bridged(s, s + w):
                s += 8.0
                continue
            if rng is not None and rng.rand() > fill:
                s += w + gap
                continue
            P, _t2, n, h, _i2 = road.at(mid)
            if self.junctions is not None:
                d, _k = self.junctions.query(P)
                if d < self.p.junction_gap + road.edge + w / 2.0:
                    s += 6.0
                    continue
            v = -side * n                                   # towards the road
            yaw = facing_yaw(v)
            xaxis = np.array([np.cos(yaw), np.sin(yaw)])
            xc = 0.5 * (x0 + x1)
            origin = P + side * n * (road.edge + ROAD_CLEAR + _t_.pad_margin + setback + y1) - xaxis * xc
            lot = self.try_lot(ref, origin, yaw, h - 0.02 * road.hw, settlement, zone, yaw_offset, within,
                               front=(road, mid, side))
            if lot is None:
                s += 6.0
                continue
            lots.append(lot)
            s += w + gap
        return lots

    # -- grading -----------------------------------------------------------------------------
    def grade(self, lots):
        """Earthwork slopes around every pad (never on road surfaces or another pad), then the pads."""
        out = self.hm.copy()
        reach_max = self.p.max_pad / max(min(self.p.fill_slope, self.p.cut_slope), 0.05) + 2.0
        pad = np.zeros((self.n, self.n), bool)
        pads = []
        # Margins first, then the buildings' own rectangles (never overwritten by a neighbour's margin)
        for grow in (1, 0):
            for lot in lots:
                pix = self._pixels(lot.origin, lot.yaw, lot.footprint, lot.margin * grow)
                if pix is not None:
                    pads.append((lot, pix[0], pix[1]))
                    pad[pix[0], pix[1]] = True
        for lot in lots:
            pix = self._pixels(lot.origin, lot.yaw, lot.footprint, lot.margin + reach_max)
            if pix is None:
                continue
            rows, cols, lx, ly = pix
            x0, y0, x1, y1 = lot.footprint
            margin = lot.margin
            dx = np.maximum(np.maximum(x0 - margin - lx, lx - x1 - margin), 0.0)
            dy = np.maximum(np.maximum(y0 - margin - ly, ly - y1 - margin), 0.0)
            e = np.hypot(dx, dy)
            cur = out[rows, cols].astype(np.float64)
            new = np.clip(cur, lot.z - self.p.fill_slope * e, lot.z + self.p.cut_slope * e)
            fade = np.clip((e - 0.75 * reach_max) / (0.25 * reach_max), 0.0, 1.0)
            new = new * (1 - fade) + cur * fade
            keep = self.protected[rows, cols] | pad[rows, cols]
            out[rows, cols] = np.where(keep, cur, new).astype(np.float32)
        for lot, rows, cols in pads:
            keep = self.protected[rows, cols]
            out[rows, cols] = np.where(keep, out[rows, cols], np.float32(lot.z))
        return out


def _convex_overlap(a, b):
    from src.core.settlement import quads_overlap
    return quads_overlap(a, b)


def _resize_bool(m, n):
    m = np.asarray(m)
    if m.shape[0] == n:
        return m.astype(bool)
    return ndimage.zoom(m.astype(np.float32), n / m.shape[0], order=1)[:n, :n] > 0.5


# ---------------------------------------------------------------------------
# Per settlement kind
# ---------------------------------------------------------------------------

def _choice(rng, items):
    if not items:
        return None
    w = np.array([x[1] for x in items], np.float64)
    return items[int(rng.choice(len(items), p=w / w.sum()))][0]


def _roads_in(planner, settlement, reach=1.0):
    """(road, s0, s1) stretches of roads inside a settlement's footprint (x reach)."""
    c = np.asarray(settlement.center, np.float64)
    r = settlement.radius * reach
    out = []
    for road in planner.roads:
        if road.cls == "A+" or getattr(road.road, "kind", "road") != "road":
            continue        # no houses along highways or their ramps
        inside = np.hypot(*(road.pts - c).T) <= r
        if not inside.any():
            continue
        idx = np.flatnonzero(inside)
        # contiguous runs
        breaks = np.flatnonzero(np.diff(idx) > 1)
        starts = np.concatenate([[idx[0]], idx[breaks + 1]])
        ends = np.concatenate([idx[breaks], [idx[-1]]])
        for a, b in zip(starts, ends):
            if road.s[b] - road.s[a] > 20.0:
                out.append((road, float(road.s[a]), float(road.s[b])))
    return out


def _town(planner, cfg, s, rng):
    lots = []
    c = np.asarray(s.center, np.float64)
    landmark = [False]

    def choose(p, roles=None):
        d = np.hypot(*(p - c)) / max(s.radius, 1.0)
        zone = "core" if d < cfg.core_radius else ("edge" if d > cfg.edge_radius else "house")
        items = cfg.slots.get(zone) or cfg.slots.get("house") or []
        for _try in range(4):
            ref = _choice(rng, items)
            if ref is None:
                return None
            tt = planner.template(ref, cfg.yaw_offset)
            if tt is not None and "landmark" in tt[0].roles:
                if landmark[0]:
                    continue
                landmark[0] = True
            return ref, zone
        return None

    stretches = _roads_in(planner, s)
    # Fuel stations first, on the main street towards the edge of town (or just outside it)
    fuel = cfg.slots.get("fuel") or []
    placed_fuel = 0
    if fuel and cfg.fuel_count > 0:
        main = sorted(_roads_in(planner, s, 1.4), key=lambda x: -_rank_cls(x[0].cls))
        for road, s0, s1 in main:
            for side in (1.0, -1.0):
                if placed_fuel >= cfg.fuel_count:
                    break
                got = planner.frontage(
                    road, side, s0, s1, lambda p: (_choice(rng, fuel), "fuel") if
                    np.hypot(*(p - c)) > cfg.edge_radius * s.radius * 0.9 and placed_fuel < cfg.fuel_count
                    else None, s.id, (c, s.radius * 1.45), cfg.setback, cfg.gap, 1.0, None, cfg.yaw_offset,
                    max_lots=cfg.fuel_count - placed_fuel)
                lots += got
                placed_fuel += len(got)
    for road, s0, s1 in sorted(stretches, key=lambda x: _rank_cls(x[0].cls), reverse=True):
        for side in (1.0, -1.0):
            lots += planner.frontage(road, side, s0, s1, choose, s.id, (c, s.radius * 1.02), cfg.setback,
                                     cfg.gap, cfg.fill, rng, cfg.yaw_offset)
    return lots


def _rank_cls(cls):
    return {"A": 3, "B": 2, "C": 1}.get(cls, 0)


def _farm(planner, cfg, s, rng):
    """The yard template at the driveway's dead end, its front towards the driveway."""
    items = cfg.slots.get("farm") or cfg.slots.get("house") or []
    ref = _choice(rng, items)
    if ref is None:
        return []
    tt = planner.template(ref, cfg.yaw_offset)
    if tt is None:
        return []
    t, (x0, y0, x1, y1) = tt
    c = np.asarray(s.center, np.float64)
    u = np.array([np.cos(s.axis), np.sin(s.axis)])           # driveway direction (yard -> gate)
    # The driveway's end on the final network (it may have been re-shaped)
    best = None
    for road in planner.roads:
        d = np.hypot(*(road.pts - c).T)
        k = int(np.argmin(d))
        if d[k] < s.radius and (best is None or d[k] < best[0]):
            best = (d[k], road, k)
    h = float(planner.hm[tuple(np.clip(np.rint((c[::-1] + planner.size / 2) / planner.px).astype(int), 0,
                                       planner.n - 1))])
    clear = 3.0
    if best is not None:
        _d, road, k = best
        first = np.hypot(*(road.pts[0] - c)) < np.hypot(*(road.pts[-1] - c))
        end, nxt = (road.pts[0], road.pts[min(3, len(road.pts) - 1)]) if first else \
            (road.pts[-1], road.pts[max(len(road.pts) - 4, 0)])
        u = (nxt - end) / max(np.hypot(*(nxt - end)), 1e-9)
        c = end
        h = float(road.h[0] if first else road.h[-1])
        clear = road.edge + 1.0
    for rot in (0.0, 0.5, -0.5, 1.0, -1.0):
        v = _rot(rot) @ u
        yaw = facing_yaw(v)
        xaxis = np.array([np.cos(yaw), np.sin(yaw)])
        origin = c - v * (y1 + t.pad_margin + clear) - xaxis * 0.5 * (x0 + x1)
        lot = planner.try_lot(ref, origin, yaw, h, s.id, "farm", cfg.yaw_offset)
        if lot is not None:
            return [lot]
    return []


def _yard(planner, cfg, s, rng):
    """Industrial yards: edge lots along the driveway and at its end."""
    items = cfg.slots.get("edge") or cfg.slots.get("house") or []
    c = np.asarray(s.center, np.float64)
    lots = []
    for road, s0, s1 in _roads_in(planner, s, 1.1):
        for side in (1.0, -1.0):
            lots += planner.frontage(road, side, s0, s1, lambda p: (_choice(rng, items), "edge"), s.id,
                                     (c, s.radius * 1.15), cfg.setback, cfg.gap, max(cfg.fill, 0.9), rng,
                                     cfg.yaw_offset)
    return lots


def _services(planner, cfg, towns, rng, existing, all_sites=()):
    """Fuel stations / services just outside town gates and every `spacing` m along A roads."""
    lots = []
    fuel = cfg.slots.get("fuel") or []
    service = cfg.slots.get("service") or []
    if not fuel and not service:
        return lots
    placed = [l.origin for l in existing if l.zone in ("fuel", "service")]

    def pick(_p):
        items = fuel if (fuel and (not service or rng.rand() < 0.65)) else service
        return _choice(rng, items), "service"

    def far_from_placed(p, d):
        return all(np.hypot(*(p - q)) > d for q in placed)

    def try_at(road, s):
        # A few positions around s, both sides (a flat, straight stretch clear of junctions)
        sides = (1.0, -1.0) if rng.rand() < 0.5 else (-1.0, 1.0)
        for shift in (0.0, 50.0, -50.0, 100.0, -100.0):
            at = s + shift
            if at < 40.0 or at > road.length - 40.0 or road.turn(at) > np.radians(25):
                continue
            for side in sides:
                got = planner.frontage(road, side, at - 30.0, at + 70.0, pick, "", None, cfg.setback, 2.0, 1.0,
                                       None, cfg.yaw_offset, max_lots=1)
                if got:
                    return got
        return []

    # Outside town gates, on the road leaving through the gate
    for s in towns:
        c = np.asarray(s.center, np.float64)
        for g in s.gates:
            g = np.asarray(g, np.float64)
            best = None
            for road in planner.roads:
                d = np.hypot(*(road.pts - g).T)
                k = int(np.argmin(d))
                if d[k] < 15.0 and (best is None or d[k] < best[0]):
                    best = (d[k], road, k)
            if best is None:
                continue
            _d, road, k = best
            out = 1.0 if (np.hypot(*(road.at(road.s[k] + 10)[0] - c)) > np.hypot(*(g - c))) else -1.0
            at = road.s[k] + out * cfg.gate_distance
            if at < 40 or at > road.length - 40:
                continue
            p = road.at(at)[0]
            if not far_from_placed(p, 400.0):
                continue
            got = try_at(road, at)
            lots += got
            placed += [l.origin for l in got]
    # Along A roads, away from settlements
    if cfg.spacing > 0:
        for road in planner.roads:
            if road.cls != "A" or road.length < cfg.spacing * 0.5:
                continue
            for at in np.arange(cfg.spacing * 0.5, road.length - 50.0, cfg.spacing):
                for jitter in (0.0, 200.0, -200.0, 400.0, -400.0):
                    p = road.at(at + jitter)[0]
                    if not far_from_placed(p, cfg.spacing * 0.4):
                        continue
                    if any(np.hypot(*(p - np.asarray(t.center))) < t.radius + 300.0 for t in all_sites):
                        continue
                    got = try_at(road, at + jitter)
                    if got:
                        lots += got
                        placed += [l.origin for l in got]
                        break
    return lots


def plan_buildings(hm, size, params, configs, road_entities, wet=None, keep_out=None, catalog=None,
                   cancel=None):
    """
    (LotSet, graded heightmap). configs: [(LotConfig, [Settlement])] per preceding Settlement node.
    """
    planner = _Planner(hm, size, params, road_entities, wet, keep_out, catalog)
    lots = []
    towns = []
    for k, (cfg, settlements) in enumerate(configs):
        rng = np.random.RandomState((int(params.seed) * 7919 + k * 104729 + 13) % (2 ** 31))
        for s in settlements:
            if cancel is not None:
                cancel()
            if cfg.kind == "Farmstead":
                lots += _farm(planner, cfg, s, rng)
            elif cfg.kind == "Industrial Yard":
                lots += _yard(planner, cfg, s, rng)
            else:
                lots += _town(planner, cfg, s, rng)
            if cfg.kind in ("Town", "Village"):
                towns.append(s)
    all_sites = [s for _cfg, ss in configs for s in ss]
    for k, (cfg, settlements) in enumerate(configs):
        if cfg.kind == "Roadside Services":
            rng = np.random.RandomState((int(params.seed) * 31 + k * 977 + 5) % (2 ** 31))
            lots += _services(planner, cfg, towns or all_sites, rng, lots, all_sites)
    graded = planner.grade(lots)
    return LotSet(lots), graded
