"""
Road detail decals: the wear BeamNG's stock levels add by hand, generated from a road network.

Measured on the stock levels (west_coast_usa, east_coast_usa, italy, small_island, derby, ...):
- Tyre marks are short DecalRoads along the lanes (`AsphaltRoad_track_skidmarks`, ~55 m long,
  `startEndFade`), here through the tight bends of paved roads, drifting wide at the exit.
- Cracks are short DecalRoads too (`m_asphalt_cracks_02`, `road_crack`: 5-30 m, 1-4 m wide,
  fade [1, 1]), here scattered along paved roads, half of them along an edge.
- Patches, potholes and dirt traces are DecalInstances: rows in the level's `main.decals.json`
  that name a DecalData (`art/decals/managedDecalData.json`: material, size, texture rectangles of
  an atlas) and give the rectangle, size, position, projection normal and tangent (the texture's
  u axis). Dirt traces go where an unpaved road joins a paved one, along the turning paths.
- Puddles (`puddles_decal`, italy) are decal instances too, here on unpaved roads where water would
  gather: in the dips of the profile (lowest point within +-12 m), fewer on flat stretches.

`plan_road_details` lays everything out in editor world x/z (deterministic per seed and road);
`detail_decal_roads` and `decal_instance_rows` turn it into BeamNG objects, and `write_decals`
merges the rows into a level's `main.decals.json` without losing the level's own decals.
"""
import json
import os
import shutil
import uuid
from dataclasses import dataclass, field

import numpy as np

from src.core.roads import RoadDetailParams  # noqa: F401  (re-exported)

DECALS_FILE = "main.decals.json"
DECALS_BACKUP = "main.decals.terrano_backup.json"
DECALS_HEADER = {
    "name": "DecalData File",
    "comments": "// Instances format: rectIdx, size, renderPriority, position.x, position.y, position.z, "
                "normal.x, normal.y, normal.z, tangent.x, tangent.y, tangent.z, uid, tiling.x, tiling.y",
    "version": 3,
}
# DecalRoad renderPriority (lower is drawn on top): tyre marks over the line markings (2), cracks
# under them, both over the wear overlay (5), edges (7) and surfaces (10-12)
PRIORITY = {"tyre": 1, "crack": 4}
_KIND_SEED = {"tyre": 1, "crack": 2, "patch": 3, "pothole": 4, "spill": 5, "puddle": 6}


@dataclass
class DetailStrip:
    """A DecalRoad: points (N, 2) world x/z in its direction, heights z (N,) of the road there."""
    kind: str
    material: str
    points: np.ndarray
    z: np.ndarray
    width: float
    fade: tuple
    road: int


@dataclass
class DetailDecal:
    """A decal instance: centre (x, z), road height there, heading of the texture's u axis (radians,
    in the x/z plane), size (m) and texture rectangle index."""
    kind: str
    decal: str
    xz: np.ndarray
    z: float
    yaw: float
    size: float
    rect: int
    road: int


@dataclass
class RoadDetails:
    strips: list = field(default_factory=list)
    decals: list = field(default_factory=list)


def _arclength(pts):
    return np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])


def _signed_curvature(pts, s, window=6.0):
    """Curvature (1/m, positive turning left) at each sample, from the change of heading over `window` m."""
    seg = np.diff(pts, axis=0)
    ok = np.linalg.norm(seg, axis=1) > 1e-9
    if ok.sum() < 2:
        return np.zeros(len(pts))
    heading = np.unwrap(np.arctan2(seg[ok, 1], seg[ok, 0]))
    mid = ((s[:-1] + s[1:]) / 2.0)[ok]
    h = lambda x: np.interp(x, mid, heading)  # noqa: E731
    half = window / 2.0
    lo, hi = np.maximum(s - half, 0.0), np.minimum(s + half, s[-1])
    return (h(hi) - h(lo)) / np.maximum(hi - lo, 1e-6)


def _runs(flags):
    f = np.concatenate([[False], np.asarray(flags, bool), [False]])
    d = np.diff(f.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1))


class _Road:
    """A road resampled every metre: points, unit tangents and left normals, heights, bridge flags."""

    def __init__(self, road, step=1.0):
        from src.core.road_carving import bridge_flags
        pts = np.asarray(road.points, np.float64)
        s0 = _arclength(pts)
        self.length = float(s0[-1])
        self.s = np.linspace(0.0, self.length, max(int(np.ceil(self.length / step)), 1) + 1)
        self.pts = np.column_stack([np.interp(self.s, s0, pts[:, 0]), np.interp(self.s, s0, pts[:, 1])])
        self.z = np.interp(self.s, s0, np.asarray(road.heights, np.float64))
        t = np.gradient(self.pts, axis=0)
        self.t = t / np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        self.left = np.column_stack([-self.t[:, 1], self.t[:, 0]])
        flags = bridge_flags(road)
        self.bridge = (np.interp(self.s, s0, flags.astype(np.float64)) > 0) if flags is not None \
            else np.zeros(len(self.s), bool)
        from src.core.road_mud import mud_envelope
        env = mud_envelope(road)
        self.mud = None if env is None else np.interp(self.s, s0, env) > 0

    def at(self, s):
        """(point, tangent, left normal, height) at arc length s (scalar or array)."""
        s = np.clip(s, 0.0, self.length)
        p = np.column_stack([np.interp(s, self.s, self.pts[:, 0]), np.interp(s, self.s, self.pts[:, 1])])
        t = np.column_stack([np.interp(s, self.s, self.t[:, 0]), np.interp(s, self.s, self.t[:, 1])])
        t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        return p, t, np.column_stack([-t[:, 1], t[:, 0]]), np.interp(s, self.s, self.z)

    def on_bridge(self, s0, s1, margin=4.0):
        sel = (self.s >= min(s0, s1) - margin) & (self.s <= max(s0, s1) + margin)
        return bool(self.bridge[sel].any())


def _rng(seed, road, kind):
    return np.random.default_rng([int(seed) & 0xFFFFFFFF, int(road), _KIND_SEED[kind]])


def _tyre_marks(r, i, p, params, rng):
    """Marks along each lane through bends tighter than params.tyre_radius, drifting wide at the exit."""
    out = []
    if not params.tyre_material or params.tyre_share <= 0 or r.length < 10.0:
        return out
    k = _signed_curvature(r.pts, r.s)
    tight = np.abs(k) > 1.0 / max(params.tyre_radius, 1.0)
    runs = _runs(tight)
    merged = []                       # bends closer than 8 m are one bend
    for a, b in runs:
        if merged and r.s[a] - r.s[merged[-1][1]] < 8.0:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    two_lanes = int(p.lanes) >= 2 and p.width >= 4.0
    lane_w = p.width / 2.0 if two_lanes else p.width * 0.6
    w = float(np.clip(lane_w * 0.85, 1.2, 3.0))
    for a, b in merged:
        sa, sb = float(r.s[a]), float(r.s[b])
        if sb - sa < 4.0:
            continue
        turn = float(np.sign(np.mean(k[a:b + 1])))           # +1 turning left along the road
        for d in ((1, -1) if two_lanes else (1,)):
            if rng.random() >= params.tyre_share:
                continue
            # In the direction of travel: from a little before the bend to past its exit
            if d > 0:
                s_in, s_out = max(sa - 3.0, 0.0), min(sb + 12.0, r.length)
            else:
                s_in, s_out = min(sb + 3.0, r.length), max(sa - 12.0, 0.0)
            length = abs(s_out - s_in)
            if length < 8.0 or r.on_bridge(s_in, s_out):
                continue
            s = np.linspace(s_in, s_out, max(int(length), 2) + 1)
            pts, _t, left, z = r.at(s)
            lane = -d * p.width / 4.0 if two_lanes else 0.0     # right-hand traffic
            # Drift towards the outside of the bend (away from its centre) over the second half
            u = np.clip((np.abs(s - s_in) / length - 0.4) / 0.6, 0.0, 1.0)
            drift = -turn * 0.18 * p.width * (u * u * (3 - 2 * u)) * rng.uniform(0.5, 1.0)
            lim = max(p.width / 2.0 - w / 2.0 - 0.1, 0.0)
            off = np.clip(lane + drift + rng.normal(0.0, 0.1), -lim, lim)
            out.append(DetailStrip("tyre", params.tyre_material, pts + left * off[:, None], z, round(w, 2),
                                   (round(min(6.0, length / 4), 1), round(min(10.0, length / 3), 1)), i))
    return out


def _cracks(r, i, p, params, wear, rng):
    out = []
    if not params.crack_material or params.cracks_per_km <= 0 or r.length < 8.0:
        return out
    for _ in range(rng.poisson(params.cracks_per_km * wear * r.length / 1000.0)):
        length = min(rng.uniform(6.0, 20.0), r.length - 1.0)
        s0 = rng.uniform(0.0, r.length - length)
        if r.on_bridge(s0, s0 + length):
            continue
        w = float(rng.uniform(1.5, 2.5))
        lim = p.width / 2.0 - w / 2.0 - 0.15
        if lim < 0:
            w, lim = p.width * 0.6, 0.0
        if rng.random() < 0.5:                                 # edge cracking along one side
            off = rng.choice((-1.0, 1.0)) * lim
        else:
            off = rng.uniform(-lim, lim)
        s = np.linspace(s0, s0 + length, max(int(length), 2) + 1)
        pts, _t, left, z = r.at(s)
        if rng.random() < 0.5:
            pts, z = pts[::-1], z[::-1]
            left = left[::-1]
        out.append(DetailStrip("crack", params.crack_material, pts + left * off, z, round(w, 2), (1, 1), i))
    return out


def _scatter(r, i, p, kind, decal, rate, size, wear, rng, rects, wheel_paths):
    """Patches (aligned with the road, anywhere on it) or potholes (random turn, in the wheel paths)."""
    out = []
    if not decal or rate <= 0 or r.length < 4.0:
        return out
    n_rects = max(int(rects(decal)), 1)
    two_lanes = int(p.lanes) >= 2 and p.width >= 4.0
    for _ in range(rng.poisson(rate * wear * r.length / 1000.0)):
        sz = round(float(min(size * rng.uniform(0.7, 1.4), p.width)), 2)
        s = rng.uniform(0.0, r.length)
        if r.on_bridge(s, s, margin=sz):
            continue
        lim = max(p.width / 2.0 - sz / 2.0, 0.0)
        if wheel_paths:
            lane = rng.choice((-1.0, 1.0)) * p.width / 4.0 if two_lanes else 0.0
            off = lane + rng.choice((-1.0, 1.0)) * 0.8 + rng.normal(0.0, 0.15)
        else:
            off = rng.uniform(-lim, lim)
        off = float(np.clip(off, -lim, lim))
        pt, t, left, z = r.at(np.array([s]))
        heading = float(np.arctan2(t[0, 1], t[0, 0]))
        yaw = rng.uniform(0.0, 2 * np.pi) if wheel_paths else \
            heading + rng.choice((0.0, np.pi / 2, np.pi, 1.5 * np.pi)) + rng.normal(0.0, 0.04)
        out.append(DetailDecal(kind, decal, pt[0] + left[0] * off, float(z[0]), float(yaw), sz,
                               int(rng.integers(n_rects)), i))
    return out


def _puddles(r, i, p, params, wear, rng, rects):
    """Groups of 1-3 puddles in the wheel paths at the dips (and some flats) of an unpaved road."""
    out = []
    if not params.puddle_decal or params.puddles_per_km <= 0 or r.length < 20.0:
        return out
    from scipy import ndimage
    z = r.z
    grade = np.abs(np.gradient(z, r.s))
    dip = (z <= ndimage.minimum_filter1d(z, 25, mode="nearest") + 1e-3) & (grade < 0.06)
    flat = (grade < 0.015) & (z <= ndimage.uniform_filter1d(z, 25, mode="nearest") + 0.02)   # not on crests
    ok = (r.s > 6.0) & (r.s < r.length - 6.0) & ~r.bridge
    if r.mud is not None:
        ok &= ~r.mud        # mud sections have their own muddy water
    weight = np.where(dip, 1.0, np.where(flat, 0.15, 0.0)) * ok
    sites = int(rng.poisson(params.puddles_per_km * wear * r.length / 1000.0 / 2.0))
    if sites <= 0 or weight.sum() <= 0:
        return out
    n_rects = max(int(rects(params.puddle_decal)), 1)
    chosen = []
    for j in rng.choice(len(weight), size=min(sites * 4, int((weight > 0).sum())), replace=False,
                        p=weight / weight.sum()):
        if all(abs(r.s[j] - r.s[c]) > 15.0 for c in chosen):
            chosen.append(j)
        if len(chosen) >= sites:
            break
    track = min(0.9, p.width / 4.0)
    for j in chosen:
        for _ in range(int(rng.integers(1, 4))):
            sz = float(min(params.puddle_size * rng.uniform(0.7, 1.3), p.width * 0.8))
            s = float(r.s[j] + rng.normal(0.0, 2.0))
            if r.on_bridge(s, s, margin=sz):
                continue
            off = 0.0 if rng.random() < 0.3 else rng.choice((-1.0, 1.0)) * track
            off = float(np.clip(off + rng.normal(0.0, 0.25), -(p.width - sz) / 2.0, (p.width - sz) / 2.0))
            pt, t, left, zz = r.at(np.array([s]))
            yaw = float(np.arctan2(t[0, 1], t[0, 0])) + rng.normal(0.0, 0.3)
            out.append(DetailDecal("puddle", params.puddle_decal, pt[0] + left[0] * off, float(zz[0]), yaw,
                                   round(sz, 2), int(rng.integers(n_rects)), i))
    return out


def _spills(network, classes, params, seed, rects):
    """Dirt traces along the turning paths where unpaved roads join paved ones, larger near the mouth."""
    from src.exporters.beamng import junction_dirt_paths
    out = []
    if not params.spill_decal or params.spill_count <= 0:
        return out
    n_rects = max(int(rects(params.spill_decal)), 1)
    for i, d, pts, _w in junction_dirt_paths(network, classes, max(params.spill_size * params.spill_count, 8.0)):
        rng = np.random.default_rng([int(seed) & 0xFFFFFFFF, int(i), _KIND_SEED["spill"], 1 if d > 0 else 2])
        s = _arclength(pts)
        road, parent = network.roads[i], network.roads[network.roads[i].join_road]
        both = np.vstack([road.points, parent.points])
        hz = np.concatenate([road.heights, parent.heights])
        for k in range(int(params.spill_count)):
            # Path starts 4 m up the dirt road: traces from the mouth onwards, one size apart
            at = 4.0 + params.spill_size * (k + 0.5) * 0.8 + rng.normal(0.0, 0.5)
            if at >= s[-1]:
                break
            j = int(np.clip(np.searchsorted(s, at), 1, len(s) - 1))
            q = np.array([np.interp(at, s, pts[:, 0]), np.interp(at, s, pts[:, 1])])
            tv = pts[j] - pts[j - 1]
            q = q + np.array([-tv[1], tv[0]]) / max(np.linalg.norm(tv), 1e-9) * rng.normal(0.0, 0.3)
            z = float(hz[np.argmin(((both - q) ** 2).sum(1))])
            sz = params.spill_size * (1.0 - 0.45 * k / max(params.spill_count - 1, 1)) * rng.uniform(0.85, 1.15)
            yaw = float(np.arctan2(tv[1], tv[0])) + rng.normal(0.0, 0.15)
            out.append(DetailDecal("spill", params.spill_decal, q, z, yaw, round(float(sz), 2),
                                   int(rng.integers(n_rects)), i))
    return out


def plan_road_details(network, classes, params, seed=0, rects=None):
    """
    RoadDetails for a RoadNetwork (class params by name, RoadDetailParams). Tyre marks, cracks, patches
    and potholes go on paved roads, scaled by each class's wear; puddles on unpaved roads (also scaled by
    wear); dirt traces at unpaved junctions.
    rects(decal name) -> texture rectangle count of a DecalData (1 without the asset library).
    """
    from src.core.roads import road_params
    out = RoadDetails()
    if params is None or not params.enabled or network is None:
        return out
    rects = rects or (lambda name: 1)
    for i, road in enumerate(network.roads):
        if road.heights is None or len(road.points) < 2 or road.cls not in classes:
            continue
        p = road_params(road, classes)
        wear = float(params.wear.get(road.cls, 1.0))
        if p.unpaved:
            if wear > 0:
                out.decals += _puddles(_Road(road), i, p, params, wear, _rng(seed, i, "puddle"), rects)
            continue
        r = _Road(road)
        out.strips += _tyre_marks(r, i, p, params, _rng(seed, i, "tyre"))
        if wear <= 0:
            continue
        out.strips += _cracks(r, i, p, params, wear, _rng(seed, i, "crack"))
        out.decals += _scatter(r, i, p, "patch", params.patch_decal, params.patches_per_km, params.patch_size,
                               wear, _rng(seed, i, "patch"), rects, wheel_paths=False)
        out.decals += _scatter(r, i, p, "pothole", params.pothole_decal, params.potholes_per_km,
                               params.pothole_size, wear, _rng(seed, i, "pothole"), rects, wheel_paths=True)
    out.decals += _spills(network, classes, params, seed, rects)
    return out


# -- BeamNG objects ---------------------------------------------------------------------------------
def detail_decal_roads(details, size, group, catalog=None, heights_fn=None, tolerance=None, key=""):
    """DecalRoad dicts for the tyre marks and cracks (drivability -1, see PRIORITY)."""
    from src.exporters.beamng import _decal, _line_nodes, decal_texture_length
    out = []
    for k, st in enumerate(details.strips):
        z = np.asarray(heights_fn(st.points), np.float64) if heights_fn is not None else st.z
        nodes = _line_nodes(st.points, z, size, st.width, tolerance, lift=0.024)
        tl = decal_texture_length(catalog, st.material, st.width, 8 if st.kind == "crack" else 30)
        out.append(_decal(f"{group}_detail{key}_{st.kind}_{st.road}_{k}", group, st.material, nodes,
                          PRIORITY[st.kind], tl, drivability=-1, startEndFade=list(st.fade)))
    return out


def decal_rows(details, size, heights_fn=None, seed=0):
    """{DecalData name: [main.decals.json v3 rows]} for the decal instances."""
    from src.exporters.beamng import terrain_normals
    rows = {}
    if not details.decals:
        return rows
    xz = np.array([d.xz for d in details.decals], np.float64)
    if heights_fn is not None:
        z = np.asarray(heights_fn(xz), np.float64)
        nrm = terrain_normals(heights_fn, xz, 0.75)
    else:
        z = np.array([d.z for d in details.decals], np.float64)
        nrm = np.tile([0.0, 0.0, 1.0], (len(xz), 1))
    yaw = np.array([d.yaw for d in details.decals])
    t0 = np.column_stack([np.cos(yaw), np.sin(yaw), np.zeros(len(yaw))])
    tan = t0 - nrm * np.einsum("ij,ij->i", t0, nrm)[:, None]           # in the surface plane
    tan /= np.maximum(np.linalg.norm(tan, axis=1, keepdims=True), 1e-9)
    uids = np.random.default_rng([int(seed) & 0xFFFFFFFF, 7]).integers(1, 2 ** 32 - 1, len(xz), dtype=np.int64)
    for k, d in enumerate(details.decals):
        x, y = xz[k, 0] + size / 2.0, xz[k, 1] + size / 2.0
        r = lambda v: round(float(v), 6)  # noqa: E731
        rows.setdefault(d.decal, []).append(
            [int(d.rect), r(d.size), 0, r(x), r(y), r(z[k]), *(r(v) for v in nrm[k]), *(r(v) for v in tan[k]),
             int(uids[k]), 0, 0])
    return rows


def _read_decals(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        inst = data.get("instances") if isinstance(data, dict) else None
        return inst if isinstance(inst, dict) else {}
    except (OSError, ValueError):
        return {}


def write_decals(level_dir, rows):
    """
    Write `rows` ({DecalData name: [rows]}) into the level's main.decals.json, after the level's own
    decals. The first export keeps the original file as main.decals.terrano_backup.json (an empty one if
    the level had none), and every export starts again from that backup, so re-exporting replaces our
    decals instead of adding them twice. Older version-2 rows (no tiling) get tiling 0, 0.
    Returns the written paths.
    """
    path = os.path.join(level_dir, DECALS_FILE)
    backup = os.path.join(level_dir, DECALS_BACKUP)
    if not os.path.exists(backup):
        if not rows:
            return []
        if os.path.exists(path):
            shutil.copy2(path, backup)
        else:
            with open(backup, "w", encoding="utf-8") as f:
                json.dump({"header": DECALS_HEADER, "instances": {}}, f, indent=2)
    instances = {}
    for name, items in _read_decals(backup).items():
        if isinstance(items, list):
            instances[name] = [list(r) + [0, 0] * (len(r) == 13) for r in items if isinstance(r, list)]
    used = {int(r[12]) for items in instances.values() for r in items if len(r) > 12}
    for name, items in rows.items():
        out = instances.setdefault(name, [])
        for r in items:
            r = list(r)
            while r[12] in used:                       # uids must be unique within the level
                r[12] = (r[12] * 1103515245 + 12345) % (2 ** 32 - 1) + 1
            used.add(r[12])
            out.append(r)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"header": DECALS_HEADER, "instances": instances}, f, indent=1)
    return [path]


def level_decal_data(level_dir):
    """{name: definition} of the level's art/decals/managedDecalData.json ({} without one)."""
    path = os.path.join(level_dir, "art", "decals", "managedDecalData.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ensure_decal_data(level_dir, names, catalog=None):
    """
    Add the DecalData the decal rows use to the level's art/decals/managedDecalData.json when it doesn't
    define them (copied from the asset library; existing entries are never changed). Returns
    (added names, names that could not be found, {name: material} of every name the level now defines).
    """
    have = level_decal_data(level_dir)
    by_lower = {}
    for k, v in have.items():
        if isinstance(v, dict):
            by_lower[str(k).lower()] = by_lower[str(v.get("name") or k).lower()] = v
    added, missing, materials = [], [], {}
    for name in sorted(set(names)):
        if name.lower() in by_lower:
            materials[name] = str(by_lower[name.lower()].get("material") or "")
            continue
        a = catalog.find("decal", name) if catalog is not None else None
        obj = catalog.definition(a) if a is not None else None
        if not isinstance(obj, dict):
            missing.append(name)
            continue
        obj = dict(obj, name=name, persistentId=str(uuid.uuid4()))
        obj.setdefault("class", "DecalData")
        have[name] = obj
        added.append(name)
        materials[name] = str(obj.get("material") or "")
    if added:
        path = os.path.join(level_dir, "art", "decals", "managedDecalData.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(have, f, indent=2)
    return added, missing, materials


def decal_data_rects(catalog):
    """rects(name) for plan_road_details from the asset library (1 when unknown)."""
    def fn(name):
        a = catalog.find("decal", name) if catalog is not None else None
        return int(a.meta.get("rects", 1)) if a is not None else 1
    return fn
